"""Shared ticket activity formatting and associated-user notification helpers."""

from __future__ import annotations

from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AuditLog,
    Group,
    GroupMember,
    Ticket,
    TicketActor,
    TicketTypeDefinition,
    User,
    WorkflowApproval,
)
from app.services.ticket_filters import status_label

TICKET_AUDIT_ENTITIES = (
    "ticket",
    "ticket_document",
    "ticket_actor",
    "ticket_link",
    "ticket_solution",
    "workflow_approval",
)
_STAFF_ONLY_FIELDS = {"team_id", "sla_id", "flagged", "breach_code", "breach_reason"}


def audit_ticket_id(audit: AuditLog) -> int | None:
    """Resolve the associated ticket ID for an AuditLog row across ticket-scoped entities."""
    diff = audit.diff if isinstance(audit.diff, dict) else {}
    raw: Any = None
    if audit.entity == "ticket":
        raw = audit.entity_id
    elif audit.entity in {"ticket_document", "ticket_actor", "ticket_link", "ticket_solution", "ticket_task", "ticket_followup"}:
        raw = diff.get("ticket_id")
    elif audit.entity == "workflow_approval" and diff.get("record_type") == "ticket":
        raw = diff.get("record_id")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return None


def ticket_audit_filter(ticket_id: int):
    """SQL predicate matching all AuditLog rows belonging to a single ticket."""
    tid_str = str(ticket_id)
    return or_(
        (AuditLog.entity == "ticket") & (AuditLog.entity_id == ticket_id),
        AuditLog.entity.in_(("ticket_document", "ticket_actor", "ticket_link", "ticket_solution"))
        & (cast(AuditLog.diff["ticket_id"].astext, String) == tid_str),
        (AuditLog.entity == "workflow_approval")
        & (cast(AuditLog.diff["record_type"].astext, String) == "ticket")
        & (cast(AuditLog.diff["record_id"].astext, String) == tid_str),
    )


def user_associated_ticket_predicate(user: User, *, include_private: bool):
    """SQL predicate selecting tickets the user is associated with (excluding uninvolved admins)."""
    user_group_ids = (
        select(GroupMember.group_id)
        .join(Group, Group.id == GroupMember.group_id)
        .where(GroupMember.user_id == user.id, Group.entity_id == user.entity_id)
        .correlate(None)
    )
    user_actor_tickets = (
        select(TicketActor.ticket_id)
        .where(TicketActor.actor_type == "USER", TicketActor.actor_id == user.id)
        .correlate(None)
    )
    group_actor_tickets = (
        select(TicketActor.ticket_id)
        .where(TicketActor.actor_type == "GROUP", TicketActor.actor_id.in_(user_group_ids))
        .correlate(None)
    )
    routed_type_ids = (
        select(TicketTypeDefinition.id)
        .where(func.coalesce(TicketTypeDefinition.default_team_id, TicketTypeDefinition.group_id).in_(user_group_ids))
        .correlate(None)
    )
    predicates = [
        Ticket.requester_id == user.id,
        Ticket.assignee_id == user.id,
        Ticket.id.in_(user_actor_tickets),
        Ticket.id.in_(group_actor_tickets),
        Ticket.ticket_type_id.in_(routed_type_ids),
    ]
    if include_private:
        approver_tickets = (
            select(WorkflowApproval.record_id)
            .where(
                WorkflowApproval.record_type == "ticket",
                WorkflowApproval.entity_id == user.entity_id,
                or_(
                    WorkflowApproval.approver_user_id == user.id,
                    WorkflowApproval.approver_group_id.in_(user_group_ids),
                ),
            )
            .correlate(None)
        )
        predicates.append(Ticket.id.in_(approver_tickets))
    return or_(*predicates)


async def associated_ticket_user_ids(
    db: AsyncSession,
    ticket: Ticket,
    *,
    include_private: bool = True,
    exclude_user_id: int | None = None,
) -> set[int]:
    """Return active user IDs associated with a ticket within the ticket's entity."""
    candidate_ids: set[int] = set()
    if ticket.requester_id is not None:
        candidate_ids.add(ticket.requester_id)
    if ticket.assignee_id is not None:
        candidate_ids.add(ticket.assignee_id)

    actors = (
        await db.execute(
            select(TicketActor.actor_type, TicketActor.actor_id).where(TicketActor.ticket_id == ticket.id)
        )
    ).all()
    group_ids: set[int] = set()
    for actor_type, actor_id in actors:
        if actor_type == "USER":
            candidate_ids.add(actor_id)
        elif actor_type == "GROUP":
            group_ids.add(actor_id)

    if ticket.ticket_type_id is not None:
        default_team = await db.scalar(
            select(func.coalesce(TicketTypeDefinition.default_team_id, TicketTypeDefinition.group_id)).where(
                TicketTypeDefinition.id == ticket.ticket_type_id
            )
        )
        if default_team is not None:
            group_ids.add(default_team)

    if include_private:
        approvals = (
            await db.execute(
                select(WorkflowApproval.approver_user_id, WorkflowApproval.approver_group_id).where(
                    WorkflowApproval.record_type == "ticket",
                    WorkflowApproval.record_id == ticket.id,
                    WorkflowApproval.entity_id == ticket.entity_id,
                )
            )
        ).all()
        for app_user_id, app_group_id in approvals:
            if app_user_id is not None:
                candidate_ids.add(app_user_id)
            if app_group_id is not None:
                group_ids.add(app_group_id)

    if group_ids:
        member_ids = (
            await db.scalars(
                select(GroupMember.user_id)
                .join(Group, Group.id == GroupMember.group_id)
                .where(GroupMember.group_id.in_(group_ids), Group.entity_id == ticket.entity_id)
            )
        ).all()
        candidate_ids.update(member_ids)

    if exclude_user_id is not None:
        candidate_ids.discard(exclude_user_id)
    if not candidate_ids:
        return set()

    active_ids = (
        await db.scalars(
            select(User.id).where(
                User.id.in_(candidate_ids),
                User.entity_id == ticket.entity_id,
                User.is_active.is_(True),
            )
        )
    ).all()
    return set(active_ids)


def _format_user(value: Any, user_names: dict[int, str]) -> str:
    if value is None:
        return "Unassigned"
    if isinstance(value, int):
        return user_names.get(value, f"User #{value}")
    return str(value)


def _format_group(value: Any, group_names: dict[int, str]) -> str:
    if value is None:
        return "Unassigned"
    if isinstance(value, int):
        return group_names.get(value, f"Team #{value}")
    return str(value)


def _summarize_ticket_diff(
    action: str,
    diff: dict[str, Any],
    *,
    user_names: dict[int, str],
    group_names: dict[int, str],
    include_private: bool,
) -> tuple[str, str, str] | None:
    if action == "created":
        status_text = status_label(str(diff.get("status") or "NEW"))
        parts = [f"Created ticket (Status: {status_text}"]
        if diff.get("priority") is not None:
            parts[0] += f", Priority: P{diff['priority']}"
        parts[0] += ")"
        if include_private and diff.get("team_id") is not None:
            parts.append(f"Team: {_format_group(diff['team_id'], group_names)}")
        if diff.get("assignee_id") is not None:
            parts.append(f"Assignee: {_format_user(diff['assignee_id'], user_names)}")
        return "created", "Ticket created", " · ".join(parts)

    if action == "thank_you_acknowledged":
        return "activity", "Acknowledged", "Polite acknowledgment received; ticket kept solved."

    changes: list[str] = []
    has_status_change = False
    for field, record in diff.items():
        if not isinstance(record, dict) or ("old" not in record and "new" not in record):
            continue
        if not include_private and field in _STAFF_ONLY_FIELDS:
            continue
        old_val, new_val = record.get("old"), record.get("new")
        if field == "status":
            has_status_change = True
            changes.append(f"Status: {status_label(str(old_val))} -> {status_label(str(new_val))}")
        elif field == "priority":
            changes.append(f"Priority: P{old_val} -> P{new_val}")
        elif field == "assignee_id":
            changes.append(f"Assignee: {_format_user(old_val, user_names)} -> {_format_user(new_val, user_names)}")
        elif field == "team_id":
            changes.append(f"Team: {_format_group(old_val, group_names)} -> {_format_group(new_val, group_names)}")
        elif field == "title":
            changes.append(f"Title updated to \"{new_val}\"")
        elif field == "description":
            changes.append("Description updated")
        elif field == "flagged":
            changes.append("Flagged ticket" if new_val else "Removed flag")
        else:
            readable = field.replace("_", " ").capitalize()
            changes.append(f"{readable}: {old_val} -> {new_val}")

    if not changes:
        # Handle non-{old,new} diffs cleanly if all keys weren't internal-only
        visible_keys = [k for k in diff if include_private or k not in _STAFF_ONLY_FIELDS]
        if not visible_keys:
            return None
        action_title = action.replace("_", " ").capitalize()
        return ("assigned" if action in {"assigned", "claimed"} else "activity"), action_title, f"Ticket {action.replace('_', ' ')}"

    if action == "claimed":
        return "assigned", "Ticket claimed", " · ".join(changes)
    if action == "assigned":
        return "assigned", "Ticket assigned", " · ".join(changes)
    kind = "status" if has_status_change and len(changes) == 1 else "activity"
    return kind, "Status updated" if kind == "status" else "Ticket updated", " · ".join(changes)


def format_audit_event(
    audit: AuditLog,
    actor_name: str | None,
    *,
    user_names: dict[int, str],
    group_names: dict[int, str],
    private_followup_ids: set[int],
    include_private: bool,
) -> dict[str, Any] | None:
    """Format an AuditLog row for timeline or notification presentation."""
    diff = audit.diff if isinstance(audit.diff, dict) else {}
    resolved_actor = actor_name or "System"
    is_private = False

    if audit.entity == "ticket":
        if audit.action == "deleted":
            return None
        summarized = _summarize_ticket_diff(
            audit.action,
            diff,
            user_names=user_names,
            group_names=group_names,
            include_private=include_private,
        )
        if summarized is None:
            return None
        notif_kind, label, body = summarized
    elif audit.entity == "ticket_document":
        task_id = diff.get("task_id")
        followup_id = diff.get("followup_id")
        if task_id is not None or followup_id in private_followup_ids:
            if not include_private:
                return None
            is_private = True
        filename = str(diff.get("filename") or "attachment")
        if audit.action == "uploaded":
            notif_kind, label, body = "attachment", "Attachment added", f"Uploaded attachment: {filename}"
        elif audit.action == "removed":
            notif_kind, label, body = "attachment", "Attachment removed", f"Removed attachment: {filename}"
        else:
            notif_kind, label, body = "attachment", "Attachment update", f"{audit.action.capitalize()} attachment: {filename}"
    elif audit.entity == "ticket_solution":
        if audit.action == "approved":
            notif_kind, label, body = "solution", "Solution approved", "Approved solution and closed ticket."
        elif audit.action == "proposed":
            notif_kind, label, body = "solution", "Solution proposed", "Proposed a resolution for this ticket."
        else:
            notif_kind, label, body = "solution", "Solution update", f"Solution {audit.action}"
    elif audit.entity == "ticket_actor":
        if not include_private:
            return None
        is_private = True
        role = str(diff.get("role") or "actor").lower()
        notif_kind, label, body = "activity", "Collaborator added", f"Added {role} to ticket"
    elif audit.entity == "ticket_link":
        if not include_private:
            return None
        is_private = True
        if audit.action == "created":
            notif_kind, label, body = "activity", "Ticket linked", f"Linked ticket #{diff.get('linked_ticket_id')}"
        else:
            notif_kind, label, body = "activity", "Link removed", "Removed linked ticket"
    elif audit.entity == "workflow_approval":
        if not include_private:
            return None
        is_private = True
        if audit.action == "requested":
            notif_kind, label, body = "approval", "Approval requested", f"Requested approval to move to {diff.get('transition_to', '')}".strip()
        else:
            note = f": {diff['note']}" if diff.get("note") else ""
            notif_kind, label, body = "approval", f"Approval {audit.action}", f"Approval {audit.action}{note}"
    else:
        return None

    return {
        "audit_id": audit.id,
        "kind": "activity",
        "notif_kind": notif_kind,
        "label": label,
        "body": body,
        "actor_id": audit.actor_id,
        "actor_name": resolved_actor,
        "private": is_private,
        "created_at": audit.ts,
    }


def collect_diff_lookup_ids(audits: list[AuditLog]) -> tuple[set[int], set[int]]:
    """Collect user and group IDs referenced inside audit logs for batch name lookup."""
    user_ids: set[int] = set()
    group_ids: set[int] = set()
    for audit in audits:
        if audit.actor_id is not None:
            user_ids.add(audit.actor_id)
        diff = audit.diff if isinstance(audit.diff, dict) else {}
        for key in ("assignee_id",):
            val = diff.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                user_ids.add(val)
            elif isinstance(val, dict):
                for sub in ("old", "new"):
                    if isinstance(val.get(sub), int) and not isinstance(val.get(sub), bool):
                        user_ids.add(val[sub])
        team_val = diff.get("team_id")
        if isinstance(team_val, int) and not isinstance(team_val, bool):
            group_ids.add(team_val)
        elif isinstance(team_val, dict):
            for sub in ("old", "new"):
                if isinstance(team_val.get(sub), int) and not isinstance(team_val.get(sub), bool):
                    group_ids.add(team_val[sub])
    return user_ids, group_ids
