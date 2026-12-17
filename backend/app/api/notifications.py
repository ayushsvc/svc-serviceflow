from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Query
from sqlalchemy import or_, select

from app.api.tickets import ticket_visibility_scope
from app.deps import CurrentUser, DbSession
from app.models import AuditLog, Group, Ticket, TicketFollowup, User
from app.services.activity import (
    TICKET_AUDIT_ENTITIES,
    audit_ticket_id,
    collect_diff_lookup_ids,
    format_audit_event,
    user_associated_ticket_predicate,
)
from app.services.attachments import can_see_private_items, live_followup_filter
from app.services.content import rich_text_to_plain

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("")
async def list_notifications(
    user: CurrentUser,
    db: DbSession,
    days: int = Query(14, ge=1, le=60),
    limit: int = Query(30, ge=1, le=100),
) -> list[dict[str, object]]:
    """In-app activity feed for all users associated with visible tickets.

    Includes replies, creation, status/priority/assignment updates, attachments,
    solutions, and approvals performed by other users. Uninvolved admins are
    excluded unless explicitly added as ticket actors, and private items remain
    restricted to helpdesk staff.
    """
    since = datetime.now(UTC) - timedelta(days=days)
    staff = can_see_private_items(user)
    associated = user_associated_ticket_predicate(user, include_private=staff)

    followup_query = (
        select(TicketFollowup, Ticket, User.name)
        .join(Ticket, Ticket.id == TicketFollowup.ticket_id)
        .join(User, User.id == TicketFollowup.author_id)
        .where(
            Ticket.entity_id == user.entity_id,
            Ticket.deleted_at.is_(None),
            ticket_visibility_scope(user),
            associated,
            TicketFollowup.author_id != user.id,
            TicketFollowup.created_at >= since,
            live_followup_filter(),
        )
        .order_by(TicketFollowup.created_at.desc())
        .limit(limit)
    )
    if not staff:
        followup_query = followup_query.where(TicketFollowup.is_private.is_(False))
    followup_rows = (await db.execute(followup_query)).all()

    items: list[dict[str, object]] = []
    for followup, ticket, author_name in followup_rows:
        # Synthetic update notes stored by bulk_tickets are surfaced cleanly via AuditLog.
        if followup.is_private and (
            followup.body.startswith("<p>Ticket updated (") or followup.body.startswith("Ticket updated (")
        ):
            continue
        plain_body = rich_text_to_plain(followup.body or "")
        summary = plain_body or ("Embedded image" if followup.body and "<img " in followup.body else "Attached files")
        items.append({
            "id": f"followup-{followup.id}",
            "ticket_id": ticket.id,
            "ticket_title": ticket.title,
            "kind": "internal" if followup.is_private else "reply",
            "actor_name": author_name,
            "summary": summary[:200],
            "created_at": followup.created_at,
        })

    visible_ticket_rows = (
        await db.execute(
            select(Ticket.id, Ticket.title).where(
                Ticket.entity_id == user.entity_id,
                Ticket.deleted_at.is_(None),
                ticket_visibility_scope(user),
                associated,
            )
        )
    ).all()
    visible_tickets = {ticket_id: ticket_title for ticket_id, ticket_title in visible_ticket_rows}

    if visible_tickets:
        audit_rows = list(
            (
                await db.scalars(
                    select(AuditLog)
                    .where(
                        AuditLog.entity.in_(TICKET_AUDIT_ENTITIES),
                        AuditLog.ts >= since,
                        or_(AuditLog.actor_id.is_(None), AuditLog.actor_id != user.id),
                    )
                    .order_by(AuditLog.ts.desc())
                    .limit(limit * 4)
                )
            ).all()
        )
        scoped_audits = [row for row in audit_rows if audit_ticket_id(row) in visible_tickets]
        if scoped_audits:
            user_ids, group_ids = collect_diff_lookup_ids(scoped_audits)
            user_names = (
                dict((await db.execute(select(User.id, User.name).where(User.id.in_(user_ids)))).all())
                if user_ids
                else {}
            )
            group_names = (
                dict((await db.execute(select(Group.id, Group.name).where(Group.id.in_(group_ids)))).all())
                if group_ids
                else {}
            )
            followup_ids = {
                int(row.diff["followup_id"])
                for row in scoped_audits
                if row.entity == "ticket_document"
                and isinstance(row.diff, dict)
                and isinstance(row.diff.get("followup_id"), int)
            }
            private_followup_ids = (
                set(
                    await db.scalars(
                        select(TicketFollowup.id).where(
                            TicketFollowup.id.in_(followup_ids),
                            TicketFollowup.is_private.is_(True),
                        )
                    )
                )
                if followup_ids
                else set()
            )
            for row in scoped_audits:
                tid = audit_ticket_id(row)
                if tid is None:
                    continue
                formatted = format_audit_event(
                    row,
                    user_names.get(row.actor_id) if row.actor_id is not None else None,
                    user_names=user_names,
                    group_names=group_names,
                    private_followup_ids=private_followup_ids,
                    include_private=staff,
                )
                if formatted is None:
                    continue
                items.append({
                    "id": f"audit-{row.id}",
                    "ticket_id": tid,
                    "ticket_title": visible_tickets[tid],
                    "kind": formatted["notif_kind"],
                    "actor_name": formatted["actor_name"],
                    "summary": rich_text_to_plain(str(formatted["body"] or ""))[:200],
                    "created_at": formatted["created_at"],
                })

    items.sort(key=lambda item: item["created_at"], reverse=True)
    return items[:limit]
