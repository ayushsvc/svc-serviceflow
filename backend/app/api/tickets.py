import json
import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import String, and_, desc, false, func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import ColumnElement
from app.deps import CurrentUser, DbSession, require_admin, require_helpdesk
from app.models import AuditLog, BusinessRule, Category, Entity, Group, GroupMember, ListProfile, PriorityMatrix, Profile, SLA, Ticket, TicketActor, TicketDocument, TicketFollowup, TicketLink, TicketSolution, TicketTask, TicketTypeDefinition, TicketWorkflow, User, WorkflowApproval
from app.schemas_tickets import ActorCreate, ActorRead, AssignableUserRead, CascadeResolvePayload, CascadeResolveResult, CategoryCreate, CategoryRead, FollowupCreate, FollowupRead, GroupRead, KedbEntry, LinkCreate, LinkRead, ListProfileCreate, ListProfileRead, ListProfileUpdate, RequesterRead, SolutionCreate, SolutionRead, TaskCreate, TaskRead, TicketAssignRequest, TicketAssignResult, TicketBulkResult, TicketBulkUpdate, TicketCreate, TicketInitialDescriptionUpdate, TicketListResponse, TicketRead, TicketUpdate
from app.services.automation import conditions_match
from app.services.tickets import calculate_priority, priority_label, priority_options, priority_urgency_impact, requester_priority_value, transition_status
from app.workers.tasks import send_associated_notifications, send_ticket_notification
from app.services.activity import collect_diff_lookup_ids, format_audit_event, ticket_audit_filter
from app.services.audit import record_audit
from app.services.field_engine import REQUESTER_FORM_FIELDS, field_role_for_user, get_type_fields, store_field_values, validate_custom_fields
from app.services.content import is_polite_acknowledgment, rich_text_to_plain, sanitize_rich_text, sanitize_ticket_description
from app.services.attachments import can_see_private_items, live_followup_filter, visible_document_filter
from app.services.bulk_tickets import apply_ticket_update, bulk_update_tickets as run_bulk_ticket_update, dispatch_ticket_update_effects
from app.services.sla_service import build_ticket_sla_state, evaluate_ticket_live, evaluate_tickets_batch
from app.services.ticket_filters import (
    TicketFilters,
    all_filters,
    coerce_filters,
    escape_like as escape_ticket_search,
    extra_filters,
    priority_filter_options,
    status_label,
    status_options,
    ticket_filter_conditions,
    validate_filter_profile,
)

router = APIRouter(tags=["tickets"])
PROFILE_FILTER_KEYS = {
    "search", "status", "priority", "sort", "direction", "page_size",
    "assignee_id", "requester_id", "ticket_type_id", "category_id",
    "created_from", "created_to", "updated_from", "updated_to",
}
PROFILE_SORT_FIELDS = {"id", "opened_at", "priority", "status", "title"}
PROFILE_COLUMNS = {"id", "title", "status", "priority", "opened_at", "requester_name", "requester_active", "requester_vip", "flagged", "assignee_id", "ttr_due_at"}
PROFILE_STATUSES = {"NEW", "ASSIGNED", "PLANNED", "PENDING", "SOLVED", "CLOSED"}


def has_profile_right(user: User, right: str) -> bool:
    rights = getattr(user.profile, "rights", None) or {}
    return rights.get("*") is True or rights.get(right) is True


def can_assign_tickets(user: User) -> bool:
    return any(
        has_profile_right(user, right)
        for right in ("ticket:assign_any", "ticket:bulk_edit", "ticket:edit", "ticket:update", "ticket:assign")
    )


def can_update_tickets(user: User) -> bool:
    return any(
        has_profile_right(user, right)
        for right in ("ticket:edit", "ticket:update", "tickets:update", "ticket:bulk_edit")
    )


def ticket_route_team_id():
    assigned_group = (
        select(TicketActor.actor_id)
        .where(
            TicketActor.ticket_id == Ticket.id,
            TicketActor.actor_type == "GROUP",
            TicketActor.role == "ASSIGNEE",
        )
        .order_by(TicketActor.id)
        .limit(1)
        .correlate(Ticket)
        .scalar_subquery()
    )
    ticket_type_group = (
        select(func.coalesce(TicketTypeDefinition.default_team_id, TicketTypeDefinition.group_id))
        .where(TicketTypeDefinition.id == Ticket.ticket_type_id)
        .correlate(Ticket)
        .scalar_subquery()
    )
    return func.coalesce(assigned_group, ticket_type_group)


def unassigned_predicate() -> ColumnElement[bool]:
    return and_(Ticket.assignee_id.is_(None), ticket_route_team_id().is_(None))


def ticket_visibility_scope(user: User, queue: str | None = None) -> ColumnElement[bool]:
    if has_profile_right(user, "ticket:view_all"):
        return unassigned_predicate() if queue == "unassigned" else true()
    if has_profile_right(user, "ticket:own_only"):
        return Ticket.requester_id == user.id
    if not has_profile_right(user, "ticket:view_queue"):
        return false()

    user_group_ids = (
        select(GroupMember.group_id)
        .join(Group, Group.id == GroupMember.group_id)
        .where(GroupMember.user_id == user.id, Group.entity_id == user.entity_id)
        .correlate(None)
    )
    explicit_user_ticket_ids = (
        select(TicketActor.ticket_id)
        .where(TicketActor.actor_type == "USER", TicketActor.actor_id == user.id)
        .correlate(None)
    )
    route_team_id = ticket_route_team_id()
    assigned_to_team = route_team_id.in_(user_group_ids)
    assigned_to_user = Ticket.assignee_id == user.id
    requester_or_actor = or_(
        Ticket.requester_id == user.id,
        Ticket.id.in_(explicit_user_ticket_ids),
    )
    unassigned = unassigned_predicate() if has_profile_right(user, "ticket:view_unassigned") else false()
    if queue == "mine":
        return and_(assigned_to_user, or_(route_team_id.is_(None), assigned_to_team))
    if queue == "teams":
        return and_(assigned_to_team, or_(Ticket.assignee_id.is_(None), Ticket.assignee_id != user.id))
    if queue == "unassigned":
        return unassigned
    return or_(
        and_(assigned_to_user, or_(route_team_id.is_(None), assigned_to_team)),
        assigned_to_team,
        unassigned,
        requester_or_actor,
    )


async def get_scoped_ticket(ticket_id: int, user: User, db: DbSession) -> Ticket | None:
    return await db.scalar(
        select(Ticket).where(
            Ticket.id == ticket_id,
            Ticket.entity_id == user.entity_id,
            Ticket.deleted_at.is_(None),
            ticket_visibility_scope(user),
        )
    )


def ticket_response_data(ticket: Ticket, user: User, eval_res: dict[str, Any] | None = None) -> dict[str, Any]:
    from datetime import UTC, datetime
    from app.services.sla_engine import CLOSED_STATUSES, HOLD_STATUSES, as_utc

    data = {
        field: getattr(ticket, field)
        for field in TicketRead.model_fields
        if field != "priority_label" and hasattr(ticket, field)
    }
    data["description"] = sanitize_rich_text(ticket.description or "")
    data["status_label"] = status_label(ticket.status)
    data["priority_label"] = priority_label(
        ticket.priority,
        requester=field_role_for_user(user) == "Requester",
    )
    if eval_res is not None:
        sla_state = build_ticket_sla_state(ticket, eval_res)
        data["sla_paused"] = bool(sla_state["is_paused"])
        data["priority_code"] = sla_state["priority_code"]
        data["sla_state"] = sla_state
        return data

    now = datetime.now(UTC)
    is_paused = (ticket.status or "").lower() in HOLD_STATUSES
    is_closed = (ticket.status or "").upper() in CLOSED_STATUSES
    tto_utc = as_utc(ticket.tto_due_at)
    ttr_utc = as_utc(ticket.ttr_due_at)
    res_breached = bool(ticket.breach_triggered or (ttr_utc and not is_closed and now > ttr_utc))
    resp_breached = bool(ticket.response_breach_triggered or (tto_utc and not ticket.first_responded_at and not is_closed and now > tto_utc))

    if is_closed:
        health = "breached" if (res_breached or resp_breached) else "met"
    elif is_paused:
        health = "breached" if res_breached else "paused"
    elif res_breached:
        health = "breached"
    elif ticket.warn2_triggered:
        health = "warning_2"
    elif ticket.warn1_triggered:
        health = "warning_1"
    else:
        health = "on_track"

    data["sla_paused"] = is_paused
    data["priority_code"] = ticket.priority_code or f"P{ticket.priority}"
    data["sla_state"] = {
        "health": health,
        "is_paused": is_paused,
        "is_closed": is_closed,
        "priority_code": ticket.priority_code or f"P{ticket.priority}",
        "matched_tier": ticket.sla_matched_tier or "SITE_DEFAULT",
        "matched_reason": ticket.sla_matched_reason,
        "first_responded_at": ticket.first_responded_at.isoformat() if ticket.first_responded_at else None,
        "response_breached": resp_breached,
        "resolution_breached": res_breached,
        "warn1_triggered": bool(ticket.warn1_triggered),
        "warn2_triggered": bool(ticket.warn2_triggered),
        "breach_triggered": res_breached,
        "breach_code": ticket.breach_code,
        "breach_reason": ticket.breach_reason,
    }
    return data


def validate_profile_config(kind: str, config: dict) -> dict:
    if kind not in {"filter", "column"} or not isinstance(config, dict):
        raise HTTPException(status_code=422, detail="Invalid profile configuration")
    try:
        encoded_config = json.dumps(config, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Profile config must contain valid JSON values") from exc
    if len(encoded_config) > 8192:
        raise HTTPException(status_code=422, detail="Profile config must not exceed 8 KB")

    def validate_values(value: object, depth: int = 1) -> None:
        if isinstance(value, dict):
            if depth > 3 or any(not isinstance(key, str) for key in value):
                raise HTTPException(status_code=422, detail="Profile config nesting must not exceed 3 levels")
            for nested in value.values():
                validate_values(nested, depth + 1)
        elif isinstance(value, list):
            if depth > 3:
                raise HTTPException(status_code=422, detail="Profile config nesting must not exceed 3 levels")
            for nested in value:
                validate_values(nested, depth + 1)
        elif type(value) not in {str, int, float, bool} or (type(value) is float and not math.isfinite(value)):
            raise HTTPException(status_code=422, detail="Profile config values must be strings, numbers, or booleans")

    validate_values(config)
    allowed = PROFILE_FILTER_KEYS if kind == "filter" else {"columns"}
    unknown = set(config) - allowed
    if unknown:
        raise HTTPException(status_code=422, detail="Unsupported profile config key")
    if kind == "column":
        columns = config.get("columns")
        if not isinstance(columns, list) or not columns or any(not isinstance(column, str) or column not in PROFILE_COLUMNS for column in columns):
            raise HTTPException(status_code=422, detail="Column profile must contain allowed columns")
        if len(columns) != len(set(columns)):
            raise HTTPException(status_code=422, detail="Column profile contains duplicate columns")
    if kind == "filter":
        if "search" in config and (not isinstance(config["search"], str) or len(config["search"]) > 160):
            raise HTTPException(status_code=422, detail="Filter search must be a string of at most 160 characters")
        validate_filter_profile(config)
        if "page_size" in config and (type(config["page_size"]) is not int or not 1 <= config["page_size"] <= 100):
            raise HTTPException(status_code=422, detail="Filter page_size must be between 1 and 100")
        if "direction" in config and (not isinstance(config["direction"], str) or config["direction"] not in {"asc", "desc"}):
            raise HTTPException(status_code=422, detail="Filter direction must be asc or desc")
        if "sort" in config and (not isinstance(config["sort"], str) or config["sort"] not in PROFILE_SORT_FIELDS):
            raise HTTPException(status_code=422, detail="Unsupported filter sort")
    return config


async def lock_profile_owner(db: DbSession, user: CurrentUser) -> None:
    await db.scalar(
        select(User.id)
        .where(User.id == user.id, User.entity_id == user.entity_id)
        .with_for_update()
    )


async def ensure_profile_name_available(
    db: DbSession,
    *,
    user: CurrentUser,
    kind: str,
    name: str,
    exclude_id: int | None = None,
) -> None:
    query = select(ListProfile.id).where(
        ListProfile.user_id == user.id,
        ListProfile.kind == kind,
        ListProfile.name == name,
    )
    if exclude_id is not None:
        query = query.where(ListProfile.id != exclude_id)
    if await db.scalar(query) is not None:
        raise HTTPException(status_code=409, detail="A profile with this name already exists")


async def commit_profile_mutation(db: DbSession) -> None:
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if "uq_list_profiles_user_kind_name" in str(exc.orig):
            raise HTTPException(status_code=409, detail="A profile with this name already exists") from exc
        raise


@router.get("/categories", response_model=list[CategoryRead])
async def categories(user: CurrentUser, db: DbSession) -> list[Category]:
    return list((await db.scalars(select(Category).where(Category.entity_id == user.entity_id).order_by(Category.name))).all())


@router.post("/categories", response_model=CategoryRead, status_code=status.HTTP_201_CREATED)
async def create_category(payload: CategoryCreate, user: CurrentUser, db: DbSession) -> Category:
    require_helpdesk(user)
    parent = await db.scalar(select(Category).where(Category.id == payload.parent_id, Category.entity_id == user.entity_id)) if payload.parent_id is not None else None
    if payload.parent_id is not None and parent is None:
        raise HTTPException(status_code=422, detail="Parent category is outside your entity")
    level = (parent.level + 1) if parent else 1
    if level > 4:
        raise HTTPException(status_code=422, detail="Category hierarchy cannot exceed four levels")
    category = Category(name=payload.name, parent_id=payload.parent_id, entity_id=user.entity_id, level=level)
    db.add(category)
    await db.commit()
    await db.refresh(category)
    return category


@router.get("/groups", response_model=list[GroupRead])
async def groups(user: CurrentUser, db: DbSession) -> list[Group]:
    return list((await db.scalars(select(Group).where(Group.entity_id == user.entity_id).order_by(Group.name))).all())


@router.get("/requesters", response_model=list[RequesterRead])
async def requesters(user: CurrentUser, db: DbSession, search: str | None = Query(default=None, min_length=1, max_length=160)) -> list[User]:
    require_helpdesk(user)
    query = select(User).join(User.profile).where(
        User.entity_id == user.entity_id,
        User.is_active.is_(True),
        User.profile.has(interface="self_service"),
    ).order_by(User.name).limit(50)
    if search:
        query = query.where((User.name.ilike(f"%{search}%")) | (User.email.ilike(f"%{search}%")))
    return list((await db.scalars(query)).all())


@router.get("/agents", response_model=list[AssignableUserRead])
async def agents(user: CurrentUser, db: DbSession) -> list[AssignableUserRead]:
    page = await assignable_users(user, db, ticket_id=None, team_id=None, q=None, limit=50, offset=0)
    return page["items"]


@router.get("/users/assignable", response_model=dict)
async def assignable_users(
    user: CurrentUser,
    db: DbSession,
    ticket_id: int | None = Query(default=None, gt=0),
    team_id: int | None = Query(default=None, gt=0),
    q: str | None = Query(default=None, max_length=160),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
) -> dict:
    if not can_assign_tickets(user):
        raise HTTPException(status_code=403, detail="Ticket assignment permission required")

    ticket = None
    if ticket_id is not None:
        ticket = await get_scoped_ticket(ticket_id, user, db)
        if ticket is None:
            raise HTTPException(status_code=404, detail="Ticket not found")
    if team_id is not None and await db.scalar(
        select(Group.id).where(Group.id == team_id, Group.entity_id == user.entity_id)
    ) is None:
        raise HTTPException(status_code=422, detail="Team is outside your entity")

    candidate_right = or_(
        Profile.rights["ticket:view_queue"].as_boolean().is_(True),
        Profile.rights["ticket:view_all"].as_boolean().is_(True),
        Profile.rights["*"].as_boolean().is_(True),
    )
    query = (
        select(User)
        .join(Profile, Profile.id == User.profile_id)
        .where(User.entity_id == user.entity_id, User.is_active.is_(True), candidate_right)
    )
    own_groups = select(GroupMember.group_id).where(GroupMember.user_id == user.id)
    if not has_profile_right(user, "ticket:assign_any"):
        query = query.where(
            or_(
                User.id == user.id,
                User.id.in_(select(GroupMember.user_id).where(GroupMember.group_id.in_(own_groups))),
            )
        )
    if team_id is not None:
        query = query.where(
            User.id.in_(select(GroupMember.user_id).where(GroupMember.group_id == team_id))
        )
    if ticket is not None:
        route_team_id = team_id
        if route_team_id is None:
            route_team_id = await db.scalar(select(ticket_route_team_id()).where(Ticket.id == ticket.id))
        can_see_all = or_(
            Profile.rights["ticket:view_all"].as_boolean().is_(True),
            Profile.rights["*"].as_boolean().is_(True),
        )
        can_see_queue = Profile.rights["ticket:view_queue"].as_boolean().is_(True)
        route_membership = (
            select(GroupMember.group_id)
            .join(Group, Group.id == GroupMember.group_id)
            .where(
                GroupMember.user_id == User.id,
                GroupMember.group_id == route_team_id,
                Group.entity_id == user.entity_id,
            )
            .exists()
            if route_team_id is not None
            else true()
        )
        query = query.where(or_(can_see_all, and_(can_see_queue, route_membership)))
    if q:
        escaped = escape_ticket_search(q.strip())
        pattern = f"%{escaped}%"
        query = query.where(or_(User.name.ilike(pattern, escape="\\"), User.email.ilike(pattern, escape="\\")))

    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    candidates = list(
        (
            await db.scalars(query.order_by(User.name, User.id).offset(offset).limit(limit))
        ).all()
    )
    candidate_ids = [candidate.id for candidate in candidates]
    if not candidate_ids:
        return {"items": [], "total": total, "limit": limit, "offset": offset}

    team_rows = await db.execute(
        select(GroupMember.user_id, Group.name)
        .join(Group, Group.id == GroupMember.group_id)
        .where(GroupMember.user_id.in_(candidate_ids), Group.entity_id == user.entity_id)
        .order_by(Group.name)
    )
    teams_by_user: dict[int, list[str]] = {candidate_id: [] for candidate_id in candidate_ids}
    for candidate_id, team_name in team_rows.all():
        teams_by_user[candidate_id].append(team_name)

    open_counts = await db.execute(
        select(Ticket.assignee_id, func.count(Ticket.id))
        .where(
            Ticket.entity_id == user.entity_id,
            Ticket.assignee_id.in_(candidate_ids),
            Ticket.deleted_at.is_(None),
            Ticket.status.not_in(("SOLVED", "CLOSED")),
        )
        .group_by(Ticket.assignee_id)
    )
    counts_by_user = {assignee_id: count for assignee_id, count in open_counts.all()}
    items = [
        {
            "id": candidate.id,
            "name": candidate.name,
            "email": candidate.email,
            "teams": teams_by_user[candidate.id],
            "open_ticket_count": counts_by_user.get(candidate.id, 0),
            "agent_status": None,
        }
        for candidate in candidates
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/tickets", response_model=TicketListResponse, response_model_exclude_none=True)
async def list_tickets(
    user: CurrentUser,
    db: DbSession,
    ticket_status: list[str] | None = Query(default=None, alias="status"),
    priority: list[str] | None = Query(default=None),
    search: str | None = Query(default=None, max_length=160),
    sort: str = Query(default="opened_at"),
    direction: str = Query(default="desc", pattern="^(asc|desc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    queue: str | None = Query(default=None, pattern="^(mine|teams|unassigned)$"),
    extra: TicketFilters | None = Depends(extra_filters),
) -> dict:
    sort_columns = {
        "id": Ticket.id,
        "opened_at": Ticket.opened_at,
        "priority": Ticket.priority,
        "status": Ticket.status,
        "title": Ticket.title,
    }
    if sort not in sort_columns:
        raise HTTPException(status_code=422, detail="Unsupported ticket sort")
    if queue is not None and not has_profile_right(user, "ticket:view_queue"):
        raise HTTPException(status_code=403, detail="Ticket queue access required")
    conditions = [Ticket.entity_id == user.entity_id, Ticket.deleted_at.is_(None)]
    conditions.append(ticket_visibility_scope(user, queue))
    filters = coerce_filters(extra).with_basics(ticket_status, priority, search)
    conditions.extend(await ticket_filter_conditions(db, user, filters))
    base = select(Ticket, User, ticket_route_team_id().label("route_team_id")).join(User, User.id == Ticket.requester_id).where(*conditions)
    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
    order_column = sort_columns[sort]
    order_expression = order_column.asc() if direction == "asc" else desc(order_column)
    result = await db.execute(base.order_by(order_expression, Ticket.id.desc()).offset((page - 1) * page_size).limit(page_size))
    fetched = result.all()
    evals_by_ticket = await evaluate_tickets_batch([ticket for ticket, _, _ in fetched], db, entity_id=user.entity_id)
    rows = []
    for ticket, requester, route_team_id in fetched:
        eval_res = evals_by_ticket.get(ticket.id)
        sla_state = build_ticket_sla_state(ticket, eval_res) if eval_res is not None else None
        rows.append(
            {
                **{column: getattr(ticket, column) for column in TicketRead.model_fields if hasattr(ticket, column)},
                "description": sanitize_rich_text(ticket.description or ""),
                "status_label": status_label(ticket.status),
                "team_id": route_team_id if user.profile.interface != "self_service" else None,
                "requester_name": requester.name if user.profile.interface != "self_service" else None,
                "requester_active": requester.is_active if user.profile.interface != "self_service" else None,
                "requester_vip": False if user.profile.interface != "self_service" else None,
                "flagged": ticket.flagged if user.profile.interface != "self_service" else None,
                "priority_label": priority_label(
                    ticket.priority,
                    requester=field_role_for_user(user) == "Requester",
                ),
                "sla_paused": bool(sla_state["is_paused"]) if sla_state else ticket.sla_paused,
                "priority_code": (sla_state["priority_code"] if sla_state else ticket.priority_code) or f"P{ticket.priority}",
                "sla_state": sla_state,
            }
        )
    return {
        "items": rows,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": max(1, (total + page_size - 1) // page_size),
        "priority_options": priority_options(
            requester=field_role_for_user(user) == "Requester",
        ),
    }


@router.get("/tickets/team-counts")
async def ticket_team_counts(
    user: CurrentUser,
    db: DbSession,
    filters: TicketFilters | None = Depends(all_filters),
) -> list[dict[str, int | str | None]]:
    filter_conditions = await ticket_filter_conditions(db, user, coerce_filters(filters))
    conditions = [Ticket.entity_id == user.entity_id, Ticket.deleted_at.is_(None), ticket_visibility_scope(user), *filter_conditions]
    route_team_id = ticket_route_team_id()
    rows = await db.execute(
        select(Group.id, Group.name, func.count(Ticket.id))
        .join(Group, and_(Group.id == route_team_id, Group.entity_id == user.entity_id))
        .where(*conditions)
        .group_by(Group.id, Group.name)
    )
    result = [
        {"team_id": team_id, "team_name": team_name, "count": count}
        for team_id, team_name, count in rows.all()
    ]
    unassigned = await db.scalar(
        select(func.count(Ticket.id)).where(
            Ticket.entity_id == user.entity_id,
            Ticket.deleted_at.is_(None),
            unassigned_predicate(),
            ticket_visibility_scope(user, "unassigned") if has_profile_right(user, "ticket:view_queue") or has_profile_right(user, "ticket:view_all") else ticket_visibility_scope(user),
            *filter_conditions,
        )
    ) or 0
    result.append({"team_id": None, "team_name": "Unassigned", "count": unassigned})
    return result


@router.get("/tickets/queue-counts")
async def ticket_queue_counts(
    user: CurrentUser,
    db: DbSession,
    filters: TicketFilters | None = Depends(all_filters),
) -> dict[str, int]:
    if not has_profile_right(user, "ticket:view_queue"):
        raise HTTPException(status_code=403, detail="Ticket queue access required")
    filter_conditions = await ticket_filter_conditions(db, user, coerce_filters(filters))
    counts = {
        "all": await db.scalar(
            select(func.count(Ticket.id)).where(
                Ticket.entity_id == user.entity_id,
                Ticket.deleted_at.is_(None),
                ticket_visibility_scope(user),
                *filter_conditions,
            )
        ) or 0
    }
    for queue in ("mine", "teams", "unassigned"):
        counts[queue] = await db.scalar(
            select(func.count(Ticket.id)).where(
                Ticket.entity_id == user.entity_id,
                Ticket.deleted_at.is_(None),
                ticket_visibility_scope(user, queue),
                *filter_conditions,
            )
        ) or 0
    return counts


@router.get("/tickets/analytics/overview")
async def ticket_analytics_overview(
    user: CurrentUser,
    db: DbSession,
) -> dict[str, Any]:
    """Return database-wide aggregate analytics for workspace overview and reports."""
    scope = (Ticket.entity_id == user.entity_id, Ticket.deleted_at.is_(None), ticket_visibility_scope(user))
    
    total_count = (await db.scalar(select(func.count(Ticket.id)).where(*scope))) or 0
    
    status_rows = (await db.execute(
        select(Ticket.status, func.count(Ticket.id)).where(*scope).group_by(Ticket.status)
    )).all()
    status_counts = {st: count for st, count in status_rows}

    priority_rows = (await db.execute(
        select(Ticket.priority, func.count(Ticket.id)).where(*scope).group_by(Ticket.priority)
    )).all()
    priority_counts = {int(p): count for p, count in priority_rows}

    open_count = sum(count for st, count in status_counts.items() if st not in ("SOLVED", "CLOSED"))
    resolved_count = sum(count for st, count in status_counts.items() if st in ("SOLVED", "CLOSED"))
    high_priority_count = priority_counts.get(1, 0) + priority_counts.get(2, 0)

    unassigned_count = (await db.scalar(
        select(func.count(Ticket.id)).where(*scope, Ticket.assignee_id.is_(None))
    )) or 0

    sla_due_count = (await db.scalar(
        select(func.count(Ticket.id)).where(*scope, Ticket.ttr_due_at.is_not(None))
    )) or 0

    return {
        "total_tickets": total_count,
        "open_tickets": open_count,
        "resolved_tickets": resolved_count,
        "high_priority_tickets": high_priority_count,
        "unassigned_tickets": unassigned_count,
        "sla_due_tickets": sla_due_count,
        "status_counts": status_counts,
        "priority_counts": priority_counts,
    }


@router.get("/tickets/filter-options")
async def ticket_filter_options(user: CurrentUser, db: DbSession) -> dict[str, Any]:
    options: dict[str, Any] = {
        "statuses": status_options(),
        "priorities": priority_filter_options(),
        "date_fields": ["created"],
    }
    if user.profile.interface == "self_service":
        return options
    visible = (Ticket.entity_id == user.entity_id, Ticket.deleted_at.is_(None), ticket_visibility_scope(user))

    async def people(column: Any) -> list[dict[str, Any]]:
        rows = await db.execute(
            select(User.id, User.name, User.is_active)
            .where(User.entity_id == user.entity_id, User.id.in_(select(column).where(*visible, column.is_not(None))))
            .order_by(User.name, User.id)
            .limit(200)
        )
        return [{"id": row.id, "name": row.name, "is_active": row.is_active} for row in rows.all()]

    categories_rows = await db.execute(select(Category.id, Category.name).where(Category.entity_id == user.entity_id).order_by(Category.name))
    types_rows = await db.execute(
        select(TicketTypeDefinition.id, TicketTypeDefinition.name)
        .where(
            TicketTypeDefinition.is_active.is_(True),
            or_(TicketTypeDefinition.entity_id.is_(None), TicketTypeDefinition.entity_id == user.entity_id),
        )
        .order_by(TicketTypeDefinition.name)
    )
    options.update(
        {
            "date_fields": ["created", "updated"],
            "assignees": await people(Ticket.assignee_id),
            "requesters": await people(Ticket.requester_id),
            "ticket_types": [{"id": row.id, "name": row.name} for row in types_rows.all()],
            "categories": [{"id": row.id, "name": row.name} for row in categories_rows.all()],
        }
    )
    return options


@router.get("/tickets/list-profiles", response_model=list[ListProfileRead])
async def list_profiles(user: CurrentUser, db: DbSession) -> list[ListProfile]:
    result = await db.scalars(
        select(ListProfile)
        .where(ListProfile.user_id == user.id, ListProfile.entity_id == user.entity_id)
        .order_by(ListProfile.kind, ListProfile.name)
    )
    return list(result.all())


@router.get("/tickets/list-profiles/{profile_id}", response_model=ListProfileRead)
async def get_list_profile(profile_id: int, user: CurrentUser, db: DbSession) -> ListProfile:
    profile = await db.scalar(
        select(ListProfile).where(
            ListProfile.id == profile_id,
            ListProfile.user_id == user.id,
            ListProfile.entity_id == user.entity_id,
        )
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="List profile not found")
    return profile


@router.post("/tickets/list-profiles", response_model=ListProfileRead, status_code=status.HTTP_201_CREATED)
async def create_list_profile(payload: ListProfileCreate, user: CurrentUser, db: DbSession) -> ListProfile:
    config = validate_profile_config(payload.kind, payload.config)
    await lock_profile_owner(db, user)
    await ensure_profile_name_available(db, user=user, kind=payload.kind, name=payload.name)
    if payload.is_default:
        await db.execute(
            update(ListProfile)
            .where(ListProfile.user_id == user.id, ListProfile.entity_id == user.entity_id, ListProfile.kind == payload.kind)
            .values(is_default=False)
        )
    profile = ListProfile(
        user_id=user.id,
        entity_id=user.entity_id,
        kind=payload.kind,
        name=payload.name,
        config=config,
        is_default=payload.is_default,
    )
    db.add(profile)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if "uq_list_profiles_user_kind_name" in str(exc.orig):
            raise HTTPException(status_code=409, detail="A profile with this name already exists") from exc
        raise
    await record_audit(db, entity="list_profile", entity_id=profile.id, action="created", actor_id=user.id, diff=payload.model_dump())
    await commit_profile_mutation(db)
    await db.refresh(profile)
    return profile


@router.patch("/tickets/list-profiles/{profile_id}", response_model=ListProfileRead)
async def update_list_profile(profile_id: int, payload: ListProfileUpdate, user: CurrentUser, db: DbSession) -> ListProfile:
    await lock_profile_owner(db, user)
    profile = await db.scalar(
        select(ListProfile).where(
            ListProfile.id == profile_id,
            ListProfile.user_id == user.id,
            ListProfile.entity_id == user.entity_id,
        )
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="List profile not found")
    changes = payload.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is None:
        raise HTTPException(status_code=422, detail="Profile name cannot be null")
    if "config" in changes:
        if changes["config"] is None:
            raise HTTPException(status_code=422, detail="Profile config cannot be null")
        changes["config"] = validate_profile_config(profile.kind, changes["config"])
    if "name" in changes:
        await ensure_profile_name_available(
            db,
            user=user,
            kind=profile.kind,
            name=changes["name"],
            exclude_id=profile.id,
        )
    for key, value in changes.items():
        setattr(profile, key, value)
    await record_audit(db, entity="list_profile", entity_id=profile.id, action="updated", actor_id=user.id, diff=changes)
    await commit_profile_mutation(db)
    await db.refresh(profile)
    return profile


@router.post("/tickets/list-profiles/{profile_id}/set-default", response_model=ListProfileRead)
async def set_default_list_profile(profile_id: int, user: CurrentUser, db: DbSession) -> ListProfile:
    await lock_profile_owner(db, user)
    profile = await db.scalar(
        select(ListProfile).where(
            ListProfile.id == profile_id,
            ListProfile.user_id == user.id,
            ListProfile.entity_id == user.entity_id,
        )
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="List profile not found")
    await db.execute(
        update(ListProfile)
        .where(
            ListProfile.user_id == user.id,
            ListProfile.entity_id == user.entity_id,
            ListProfile.kind == profile.kind,
            ListProfile.id != profile.id,
        )
        .values(is_default=False)
    )
    profile.is_default = True
    await record_audit(
        db,
        entity="list_profile",
        entity_id=profile.id,
        action="set_default",
        actor_id=user.id,
        diff={"kind": profile.kind, "is_default": True},
    )
    await commit_profile_mutation(db)
    await db.refresh(profile)
    return profile


@router.delete("/tickets/list-profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_list_profile(profile_id: int, user: CurrentUser, db: DbSession) -> None:
    await lock_profile_owner(db, user)
    profile = await db.scalar(
        select(ListProfile).where(
            ListProfile.id == profile_id,
            ListProfile.user_id == user.id,
            ListProfile.entity_id == user.entity_id,
        )
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="List profile not found")
    await record_audit(db, entity="list_profile", entity_id=profile.id, action="deleted", actor_id=user.id, diff={})
    await db.delete(profile)
    await commit_profile_mutation(db)


@router.get("/tickets/{ticket_id}", response_model=TicketRead)
async def get_ticket(ticket_id: int, user: CurrentUser, db: DbSession) -> dict:
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    assigned_name = await db.scalar(select(User.name).where(User.id == ticket.assignee_id)) if ticket.assignee_id else None
    requester_name = await db.scalar(select(User.name).where(User.id == ticket.requester_id))
    routed_team_id = await db.scalar(select(ticket_route_team_id()).where(Ticket.id == ticket.id))
    routed_team_name = await db.scalar(select(Group.name).where(Group.id == routed_team_id)) if routed_team_id else None
    eval_res = await evaluate_ticket_live(ticket, db)
    detail = {
        **ticket_response_data(ticket, user, eval_res),
        "requester_name": requester_name,
        "assignee_name": assigned_name,
        "team_id": routed_team_id,
        "team_name": routed_team_name,
    }
    if field_role_for_user(user) == "Requester":
        for internal in ("team_id", "team_name", "flagged", "requester_vip", "requester_active", "sla_id"):
            detail[internal] = None
    return detail


@router.post("/tickets", response_model=TicketRead, status_code=status.HTTP_201_CREATED)
async def create_ticket(payload: TicketCreate, user: CurrentUser, db: DbSession) -> Ticket:
    is_requester = field_role_for_user(user) == "Requester"
    field_values = dict(payload.custom_fields)
    trusted_field_values: dict[str, object] = {}
    if is_requester:
        if {"urgency", "impact"} & payload.model_fields_set or {"urgency", "impact"} & set(field_values):
            raise HTTPException(status_code=422, detail="Requesters cannot set urgency or impact")
        try:
            selected_priority = requester_priority_value(payload.priority if payload.priority is not None else "medium")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Choose a valid priority") from exc
        field_values.pop("user", None)
        field_values.pop("organisation", None)
        disallowed_fields = set(field_values) - REQUESTER_FORM_FIELDS
        if disallowed_fields:
            raise HTTPException(
                status_code=422,
                detail=f"Fields are not editable by Requesters: {', '.join(sorted(disallowed_fields))}",
            )
        if payload.category_id is not None:
            raise HTTPException(status_code=422, detail="Requesters cannot set a category")
        if payload.team_id is not None:
            raise HTTPException(status_code=422, detail="Requesters cannot set a team")
        field_values["priority"] = selected_priority
        trusted_field_values = {"user": user.id, "organisation": user.entity_id}
    elif payload.priority is not None:
        if type(payload.priority) is not int or not 1 <= payload.priority <= 5:
            raise HTTPException(status_code=422, detail="Staff priority must be a numeric level from 1 to 5")
        selected_priority = payload.priority
    else:
        selected_priority = None
    field_values["summary"] = payload.title
    field_values["details"] = payload.description
    try:
        payload.description = sanitize_ticket_description(payload.description)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    ticket_type = (
        await db.scalar(
            select(TicketTypeDefinition).where(
                TicketTypeDefinition.id == payload.ticket_type_id,
                (TicketTypeDefinition.entity_id == user.entity_id) | (TicketTypeDefinition.entity_id.is_(None)),
                TicketTypeDefinition.is_active.is_(True),
            )
        )
        if payload.ticket_type_id
        else await db.scalar(
            select(TicketTypeDefinition).where(
                TicketTypeDefinition.itil_class == (
                    payload.type if payload.type in {"INCIDENT", "REQUEST", "PROBLEM", "CHANGE", "DEMAND"} else "REQUEST"
                ),
                (TicketTypeDefinition.entity_id == user.entity_id) | (TicketTypeDefinition.entity_id.is_(None)),
                TicketTypeDefinition.is_active.is_(True),
            )
        )
    )
    if ticket_type is None:
        raise HTTPException(status_code=422, detail="A valid ticket type is required")
    ticket_type_id = ticket_type.id
    if is_requester:
        if payload.type not in {"INCIDENT", "REQUEST", "PROBLEM", "DEMAND"}:
            raise HTTPException(status_code=422, detail="Requesters cannot create this ticket type")
        if ticket_type.itil_class != payload.type:
            raise HTTPException(status_code=422, detail="Ticket type is not available in the self-service portal")
    requester_id = user.id
    requester_obj: User | None = user if is_requester else None
    if not is_requester and payload.requester_id is not None:
        requested_user = await db.scalar(select(User).where(
            User.id == payload.requester_id,
            User.entity_id == user.entity_id,
            User.is_active.is_(True),
        ))
        if requested_user is None:
            raise HTTPException(status_code=422, detail="Requester is outside your entity or inactive")
        requester_id = requested_user.id
        requester_obj = requested_user
    if "sla" in field_values and not has_profile_right(user, "override_sla"):
        raise HTTPException(status_code=403, detail="SLA override permission required")
    trusted_field_values = {"user": requester_id, "organisation": user.entity_id}
    field_values = await validate_custom_fields(
        db,
        ticket_type_id,
        user.entity_id,
        field_role_for_user(user),
        field_values,
        trusted_values=trusted_field_values,
    )
    if payload.category_id is not None and await db.scalar(select(Category).where(Category.id == payload.category_id, Category.entity_id == user.entity_id)) is None:
        raise HTTPException(status_code=422, detail="Category is outside your entity")
    requested_sla_id = payload.sla_id
    if requested_sla_id is not None and not has_profile_right(user, "override_sla"):
        raise HTTPException(status_code=403, detail="SLA override permission required")
    if payload.assignee_id is not None and await db.scalar(select(User).where(User.id == payload.assignee_id, User.entity_id == user.entity_id, User.is_active.is_(True))) is None:
        raise HTTPException(status_code=422, detail="Assignee is outside your entity or inactive")
    if payload.team_id is not None and await db.scalar(select(Group).where(Group.id == payload.team_id, Group.entity_id == user.entity_id)) is None:
        raise HTTPException(status_code=422, detail="Team is outside your entity")
    urgency = payload.urgency if payload.urgency is not None else 3
    impact = payload.impact if payload.impact is not None else 3
    if selected_priority is not None:
        urgency, impact = priority_urgency_impact(selected_priority)
        priority = selected_priority
    else:
        matrix = await db.scalar(select(PriorityMatrix).where(PriorityMatrix.entity_id == user.entity_id))
        if matrix is not None and isinstance(matrix.matrix, list) and len(matrix.matrix) >= urgency and isinstance(matrix.matrix[urgency - 1], list) and len(matrix.matrix[urgency - 1]) >= impact:
            priority = matrix.matrix[urgency - 1][impact - 1]
        else:
            priority = calculate_priority(urgency, impact)
    ticket = Ticket(
        **payload.model_dump(
            exclude={"type", "sla_id", "requester_id", "ticket_type_id", "team_id", "custom_fields", "priority", "urgency", "impact"}
        ),
        type=payload.type,
        urgency=urgency,
        impact=impact,
        ticket_type_id=ticket_type_id,
        custom_fields=field_values,
        priority=priority,
        entity_id=user.entity_id,
        requester_id=requester_id,
    )
    if ticket.assignee_id:
        ticket.status = "ASSIGNED"
    db.add(ticket)
    await db.flush()
    candidate_default_sla_id: int | None = None
    if requested_sla_id:
        sla = await db.scalar(
            select(SLA).where(
                SLA.id == requested_sla_id,
                SLA.entity_id == user.entity_id,
                SLA.is_active.is_(True),
            )
        )
        if sla is None:
            raise HTTPException(status_code=422, detail="SLA is outside your entity or inactive")
    else:
        if ticket_type.default_sla_id:
            type_sla = await db.scalar(
                select(SLA).where(
                    SLA.id == ticket_type.default_sla_id,
                    SLA.entity_id == user.entity_id,
                    SLA.is_active.is_(True),
                )
            )
            if type_sla is not None:
                candidate_default_sla_id = type_sla.id
        if candidate_default_sla_id is None:
            entity_name = await db.scalar(select(Entity.name).where(Entity.id == user.entity_id))
            priority_sla = await db.scalar(
                select(SLA).where(
                    SLA.entity_id == user.entity_id,
                    SLA.name == f"{entity_name} Priority {priority} SLA",
                    SLA.is_active.is_(True),
                )
            )
            if priority_sla is not None:
                candidate_default_sla_id = priority_sla.id
    from app.services.sla_service import apply_initial_sla, recalculate_ticket_sla

    await apply_initial_sla(
        ticket,
        db,
        requester_user=requester_obj,
        explicit_sla_id=requested_sla_id,
        default_sla_id=candidate_default_sla_id,
        override_priority=selected_priority,
    )
    rules = await db.scalars(select(BusinessRule).where(BusinessRule.entity_id == user.entity_id, BusinessRule.trigger == "ON_CREATE", BusinessRule.is_active.is_(True)).order_by(BusinessRule.order))
    assigned_group_id: int | None = None
    rule_set_sla = False
    for rule in rules:
        if conditions_match(ticket, rule.conditions):
            actions = rule.actions
            rule_priority_changed = False
            rule_sla_changed = False
            if "set_priority" in actions:
                ticket.priority = int(actions["set_priority"])
                rule_priority_changed = True
            if "set_category" in actions:
                category = await db.scalar(select(Category).where(Category.id == int(actions["set_category"]), Category.entity_id == user.entity_id))
                if category:
                    ticket.category_id = category.id
            if "set_assignee" in actions:
                assignee = await db.scalar(select(User).where(User.id == int(actions["set_assignee"]), User.entity_id == user.entity_id, User.is_active.is_(True)))
                if assignee:
                    ticket.assignee_id = assignee.id
                    ticket.status = "ASSIGNED"
            if "set_team" in actions:
                group = await db.scalar(
                    select(Group).where(
                        Group.id == int(actions["set_team"]),
                        Group.entity_id == user.entity_id,
                    )
                )
                if group:
                    assigned_group_id = group.id
            if "set_sla" in actions:
                rule_sla = await db.scalar(select(SLA).where(SLA.id == int(actions["set_sla"]), SLA.entity_id == user.entity_id, SLA.is_active.is_(True)))
                if rule_sla:
                    rule_sla_changed = True
                    rule_set_sla = True
                    await recalculate_ticket_sla(
                        ticket,
                        db,
                        policy=rule_sla,
                        matched_tier="Ticket Rule / Automation",
                        matched_reason=f'Matched Ticket Rule "{rule.name}"',
                    )
            if rule_priority_changed and not rule_sla_changed:
                await recalculate_ticket_sla(ticket, db)
    if selected_priority is not None and not requested_sla_id and not rule_set_sla:
        ticket.priority = selected_priority
        ticket.urgency, ticket.impact = priority_urgency_impact(selected_priority)
        entity_name = await db.scalar(select(Entity.name).where(Entity.id == user.entity_id))
        priority_sla = await db.scalar(
            select(SLA).where(
                SLA.entity_id == user.entity_id,
                SLA.name == f"{entity_name} Priority {selected_priority} SLA",
                SLA.is_active.is_(True),
            )
        )
        await recalculate_ticket_sla(ticket, db, policy=priority_sla)
    if assigned_group_id is None and payload.team_id is not None:
        assigned_group_id = payload.team_id
    if assigned_group_id is None and (ticket_type.default_team_id or ticket_type.group_id):
        candidate_group_id = ticket_type.default_team_id or ticket_type.group_id
        if candidate_group_id is not None and await db.scalar(
            select(Group.id).where(Group.id == candidate_group_id, Group.entity_id == user.entity_id)
        ) is not None:
            assigned_group_id = candidate_group_id
    if assigned_group_id is None and ticket.type == "CHANGE" and ticket.assignee_id is None:
        assigned_group_id = await db.scalar(
            select(GroupMember.group_id)
            .join(Group, Group.id == GroupMember.group_id)
            .where(GroupMember.user_id == user.id, Group.entity_id == user.entity_id)
            .order_by(Group.id)
            .limit(1)
        )
        if assigned_group_id is None:
            assigned_group_id = await db.scalar(
                select(Group.id).where(Group.entity_id == user.entity_id).order_by(Group.id).limit(1)
            )
    db.add(TicketActor(ticket_id=ticket.id, actor_type="USER", actor_id=requester_id, role="REQUESTER"))
    if assigned_group_id is not None:
        db.add(TicketActor(ticket_id=ticket.id, actor_type="GROUP", actor_id=assigned_group_id, role="ASSIGNEE"))
    await store_field_values(db, ticket, field_values)
    await db.commit()
    await db.refresh(ticket)
    await record_audit(
        db,
        entity="ticket",
        entity_id=ticket.id,
        action="created",
        actor_id=user.id,
        diff={
            "status": ticket.status,
            "type": ticket.type,
            "priority": ticket.priority,
            "assignee_id": ticket.assignee_id,
            "team_id": assigned_group_id,
        },
    )
    await db.commit()
    send_ticket_notification.delay(ticket.id, "created")
    send_associated_notifications.delay(ticket.id, user.id, "created", include_private=False)
    if ticket.assignee_id is not None:
        send_ticket_notification.delay(ticket.id, "assigned")
    eval_res = await evaluate_ticket_live(ticket, db)
    result = ticket_response_data(ticket, user, eval_res)
    if not is_requester:
        result["team_id"] = assigned_group_id
    return result


@router.post("/tickets/{ticket_id}/claim", response_model=TicketRead)
async def claim_ticket(ticket_id: int, user: CurrentUser, db: DbSession) -> Ticket:
    if not has_profile_right(user, "ticket:self_claim") or not has_profile_right(user, "ticket:view_queue"):
        raise HTTPException(status_code=403, detail="Ticket claim permission required")
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    effects = await apply_ticket_update(
        db,
        ticket,
        user,
        {"assignee_id": user.id},
        audit_action="claimed",
        visibility_scope=ticket_visibility_scope(user),
        expected_unassigned=True,
        visibility_scope_factory=ticket_visibility_scope,
    )
    await db.commit()
    await db.refresh(ticket)
    dispatch_ticket_update_effects(ticket.id, effects)
    return ticket_response_data(ticket, user, await evaluate_ticket_live(ticket, db))


@router.post("/tickets/{ticket_id}/initial-description", response_model=TicketRead)
async def update_initial_ticket_description(
    ticket_id: int,
    payload: TicketInitialDescriptionUpdate,
    user: CurrentUser,
    db: DbSession,
) -> dict[str, Any]:
    """Finalize rich-text description and richtext fields right after ticket creation once inline images are uploaded."""
    ticket = await scoped_ticket(ticket_id, user, db)
    if not can_update_tickets(user) and ticket.requester_id != user.id:
        raise HTTPException(status_code=403, detail="Ticket description update permission required")
    if not can_update_tickets(user):
        if ticket.solved_at is not None or ticket.closed_at is not None or ticket.status not in {"NEW", "ASSIGNED"}:
            raise HTTPException(status_code=409, detail="Initial description can no longer be modified for this ticket")
        followup_count = await db.scalar(
            select(func.count(TicketFollowup.id)).where(
                TicketFollowup.ticket_id == ticket.id,
                live_followup_filter(),
            )
        )
        if followup_count:
            raise HTTPException(status_code=409, detail="Initial description can only be finalized before replies are added")
    try:
        clean_description = sanitize_ticket_description(payload.description)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    merged_fields = dict(ticket.custom_fields or {})
    merged_fields["details"] = clean_description
    if payload.custom_fields:
        role = field_role_for_user(user)
        if ticket.ticket_type_id is not None:
            _, type_fields = await get_type_fields(db, ticket.ticket_type_id, user.entity_id)
            allowed_rich = {
                definition.key
                for definition, mapping in type_fields
                if definition.type == "richtext"
                and role in mapping.editable_by_roles
                and (role != "Requester" or (mapping.show_on_portal and definition.key in REQUESTER_FORM_FIELDS))
            }
        else:
            allowed_rich = set()
        for key, raw_val in payload.custom_fields.items():
            if key == "details":
                continue
            if key not in allowed_rich:
                raise HTTPException(status_code=422, detail=f"Field '{key}' cannot be updated via initial description")
            merged_fields[key] = sanitize_rich_text(raw_val)

    ticket.description = clean_description
    ticket.custom_fields = merged_fields
    await store_field_values(db, ticket, merged_fields)
    await record_audit(
        db,
        entity="ticket",
        entity_id=ticket.id,
        action="initial_description_updated",
        actor_id=user.id,
        diff={"description_updated": True},
    )
    await db.commit()
    await db.refresh(ticket)
    return ticket_response_data(ticket, user, await evaluate_ticket_live(ticket, db))


@router.post("/tickets/{ticket_id}/assign", response_model=TicketAssignResult)
async def assign_ticket(
    ticket_id: int,
    payload: TicketAssignRequest,
    user: CurrentUser,
    db: DbSession,
) -> dict:
    if not can_assign_tickets(user):
        raise HTTPException(status_code=403, detail="Ticket assignment permission required")
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    values: dict[str, Any] = {"assignee_id": payload.assignee_id}
    if "team_id" in payload.model_fields_set:
        values["team_id"] = payload.team_id
    effects = await apply_ticket_update(
        db,
        ticket,
        user,
        values,
        audit_action="assigned",
        visibility_scope=ticket_visibility_scope(user),
        visibility_scope_factory=ticket_visibility_scope,
    )
    await db.commit()
    await db.refresh(ticket)
    dispatch_ticket_update_effects(ticket.id, effects)
    return {
        "ticket": await get_ticket(ticket.id, user, db),
        "ok": True,
        "reason": None if effects.changed else "unchanged",
    }


@router.patch("/tickets/{ticket_id}", response_model=TicketRead)
async def update_ticket(ticket_id: int, payload: TicketUpdate, user: CurrentUser, db: DbSession) -> Ticket:
    if not can_update_tickets(user):
        raise HTTPException(status_code=403, detail="Ticket update permission required")
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    values = payload.model_dump(exclude_unset=True)
    if any(values.get(key) is None for key in ("priority", "ticket_type_id") if key in values):
        raise HTTPException(status_code=422, detail="Priority and ticket type cannot be null")
    if any(key in values for key in ("assignee_id", "team_id")) and not can_assign_tickets(user):
        raise HTTPException(status_code=403, detail="Ticket assignment permission required")
    effects = await apply_ticket_update(
        db,
        ticket,
        user,
        values,
        visibility_scope=ticket_visibility_scope(user),
        visibility_scope_factory=ticket_visibility_scope,
    )
    await db.commit()
    await db.refresh(ticket)
    dispatch_ticket_update_effects(ticket.id, effects)
    return ticket_response_data(ticket, user, await evaluate_ticket_live(ticket, db))


@router.post("/tickets/{ticket_id}/initial-description", response_model=TicketRead)
async def update_initial_ticket_description(
    ticket_id: int,
    payload: TicketInitialDescriptionUpdate,
    user: CurrentUser,
    db: DbSession,
) -> dict[str, Any]:
    """Finalize rich-text description and richtext fields right after ticket creation once inline images are uploaded."""
    ticket = await scoped_ticket(ticket_id, user, db)
    if not can_update_tickets(user) and ticket.requester_id != user.id:
        raise HTTPException(status_code=403, detail="Ticket description update permission required")
    if not can_update_tickets(user):
        if ticket.solved_at is not None or ticket.closed_at is not None or ticket.status not in {"NEW", "ASSIGNED"}:
            raise HTTPException(status_code=409, detail="Initial description can no longer be modified for this ticket")
        followup_count = await db.scalar(
            select(func.count(TicketFollowup.id)).where(
                TicketFollowup.ticket_id == ticket.id,
                live_followup_filter(),
            )
        )
        if followup_count:
            raise HTTPException(status_code=409, detail="Initial description can only be finalized before replies are added")
    try:
        clean_description = sanitize_ticket_description(payload.description)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    merged_fields = dict(ticket.custom_fields or {})
    merged_fields["details"] = clean_description
    if payload.custom_fields:
        role = field_role_for_user(user)
        if ticket.ticket_type_id is not None:
            _, type_fields = await get_type_fields(db, ticket.ticket_type_id, user.entity_id)
            allowed_rich = {
                definition.key
                for definition, mapping in type_fields
                if definition.type == "richtext"
                and role in mapping.editable_by_roles
                and (role != "Requester" or (mapping.show_on_portal and definition.key in REQUESTER_FORM_FIELDS))
            }
        else:
            allowed_rich = set()
        for key, raw_val in payload.custom_fields.items():
            if key == "details":
                continue
            if key not in allowed_rich:
                raise HTTPException(status_code=422, detail=f"Field '{key}' cannot be updated via initial description")
            merged_fields[key] = sanitize_rich_text(raw_val)

    ticket.description = clean_description
    ticket.custom_fields = merged_fields
    await store_field_values(db, ticket, merged_fields)
    await record_audit(
        db,
        entity="ticket",
        entity_id=ticket.id,
        action="initial_description_updated",
        actor_id=user.id,
        diff={"description_updated": True},
    )
    await db.commit()
    await db.refresh(ticket)
    return ticket_response_data(ticket, user, await evaluate_ticket_live(ticket, db))


@router.post("/tickets/bulk", response_model=TicketBulkResult)
async def bulk_ticket_update(
    payload: TicketBulkUpdate,
    user: CurrentUser,
    db: DbSession,
) -> dict:
    return await run_bulk_ticket_update(
        db,
        user,
        payload,
        ticket_visibility_scope(user),
        visibility_scope_factory=ticket_visibility_scope,
    )


@router.delete("/tickets/{ticket_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ticket(ticket_id: int, user: CurrentUser, db: DbSession) -> None:
    require_admin(user)
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    from datetime import UTC, datetime
    ticket.deleted_at = datetime.now(UTC)
    await record_audit(db, entity="ticket", entity_id=ticket.id, action="deleted", actor_id=user.id, diff={"deleted_at": ticket.deleted_at.isoformat()})
    await db.commit()


@router.get("/tickets/{ticket_id}/actors", response_model=list[ActorRead])
async def actors(ticket_id: int, user: CurrentUser, db: DbSession) -> list[TicketActor]:
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return list((await db.scalars(select(TicketActor).where(TicketActor.ticket_id == ticket_id).order_by(TicketActor.id))).all())


@router.post("/tickets/{ticket_id}/actors", response_model=ActorRead, status_code=status.HTTP_201_CREATED)
async def add_actor(ticket_id: int, payload: ActorCreate, user: CurrentUser, db: DbSession) -> TicketActor:
    require_helpdesk(user)
    if payload.role == "ASSIGNEE" and not can_assign_tickets(user):
        raise HTTPException(status_code=403, detail="Ticket assignment permission required")
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if payload.actor_type == "USER":
        valid = await db.scalar(select(User).where(User.id == payload.actor_id, User.entity_id == user.entity_id, User.is_active.is_(True)))
    else:
        valid = await db.scalar(select(Group).where(Group.id == payload.actor_id, Group.entity_id == user.entity_id))
    if valid is None:
        raise HTTPException(status_code=422, detail="Actor is outside your entity or inactive")
    actor = TicketActor(ticket_id=ticket_id, **payload.model_dump())
    db.add(actor)
    if payload.role == "ASSIGNEE" and payload.actor_type == "USER":
        ticket.assignee_id = payload.actor_id
        if ticket.status == "NEW":
            ticket.status = "ASSIGNED"
    await db.commit()
    await db.refresh(actor)
    await record_audit(db, entity="ticket_actor", entity_id=actor.id, action="created", actor_id=user.id, diff={"ticket_id": ticket.id, "role": actor.role})
    await db.commit()
    send_associated_notifications.delay(ticket.id, user.id, "assigned", include_private=True)
    return actor


@router.get("/tickets/{ticket_id}/followups", response_model=list[FollowupRead])
async def followups(ticket_id: int, user: CurrentUser, db: DbSession) -> list[TicketFollowup]:
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    query = select(TicketFollowup).where(TicketFollowup.ticket_id == ticket_id, live_followup_filter())
    if not can_see_private_items(user):
        query = query.where(TicketFollowup.is_private.is_(False))
    return list((await db.scalars(query.order_by(TicketFollowup.created_at))).all())


@router.post("/tickets/{ticket_id}/followups", response_model=FollowupRead, status_code=status.HTTP_201_CREATED)
async def add_followup(ticket_id: int, payload: FollowupCreate, user: CurrentUser, db: DbSession) -> TicketFollowup:
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if payload.is_private:
        require_helpdesk(user)
    body = sanitize_rich_text(payload.body)
    if not rich_text_to_plain(body) and "<img " not in body:
        if not payload.expects_attachments:
            raise HTTPException(status_code=422, detail="A reply needs text or at least one attachment")
        body = ""
    followup = TicketFollowup(ticket_id=ticket_id, author_id=user.id, body=body, is_private=payload.is_private)
    db.add(followup)

    from app.services.sla_service import handle_first_response, handle_requester_reply_resume
    if not payload.is_private:
        resumed = await handle_requester_reply_resume(ticket, user, db)
        if not resumed and user.id != ticket.requester_id:
            await handle_first_response(ticket, user, db, is_private=payload.is_private)

    # HaloITSM smart status behavior on customer reply
    if not payload.is_private and ticket.status in ("SOLVED", "CLOSED"):
        if is_polite_acknowledgment(body):
            await record_audit(
                db,
                entity="ticket",
                entity_id=ticket.id,
                action="thank_you_acknowledged",
                actor_id=user.id,
                diff={"status": ticket.status, "note": "Polite acknowledgment received; ticket kept solved"},
            )
        else:
            old_status = ticket.status
            ticket.status = "ASSIGNED"
            ticket.solved_at = None
            ticket.closed_at = None
            await record_audit(
                db,
                entity="ticket",
                entity_id=ticket.id,
                action="reopened",
                actor_id=user.id,
                diff={"status": ("ASSIGNED", old_status)},
            )

    await db.commit()
    await db.refresh(followup)
    await record_audit(db, entity="ticket_followup", entity_id=followup.id, action="created", actor_id=user.id, diff={"ticket_id": ticket.id, "is_private": followup.is_private})
    await db.commit()
    # An attachment-only reply notifies after its first attachment is stored (see api/attachments.py).
    if not followup.is_private and followup.body:
        send_ticket_notification.delay(ticket.id, "public_reply")
        send_associated_notifications.delay(ticket.id, user.id, "public_reply", include_private=False)
    elif followup.is_private and followup.body:
        send_associated_notifications.delay(ticket.id, user.id, "updated", include_private=True)
    return followup


async def scoped_ticket(ticket_id: int, user: CurrentUser, db: DbSession) -> Ticket:
    ticket = await get_scoped_ticket(ticket_id, user, db)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket


@router.get("/tickets/{ticket_id}/tasks", response_model=list[TaskRead])
async def list_tasks(ticket_id: int, user: CurrentUser, db: DbSession) -> list[TicketTask]:
    require_helpdesk(user)
    await scoped_ticket(ticket_id, user, db)
    return list((await db.scalars(select(TicketTask).where(TicketTask.ticket_id == ticket_id).order_by(TicketTask.created_at))).all())


@router.post("/tickets/{ticket_id}/tasks", response_model=TaskRead, status_code=status.HTTP_201_CREATED)
async def create_task(ticket_id: int, payload: TaskCreate, user: CurrentUser, db: DbSession) -> TicketTask:
    require_helpdesk(user)
    await scoped_ticket(ticket_id, user, db)
    if payload.assignee_id is not None and await db.scalar(select(User).where(User.id == payload.assignee_id, User.entity_id == user.entity_id, User.is_active.is_(True))) is None:
        raise HTTPException(status_code=422, detail="Task assignee is outside your entity")
    values = payload.model_dump()
    values["body"] = sanitize_rich_text(values["body"])
    task = TicketTask(ticket_id=ticket_id, **values)
    db.add(task)
    await db.commit()
    await db.refresh(task)
    await record_audit(db, entity="ticket_task", entity_id=task.id, action="created", actor_id=user.id, diff={"ticket_id": ticket_id, "state": task.state})
    await db.commit()
    return task


@router.get("/tickets/{ticket_id}/solutions", response_model=list[SolutionRead])
async def list_solutions(ticket_id: int, user: CurrentUser, db: DbSession) -> list[TicketSolution]:
    await scoped_ticket(ticket_id, user, db)
    return list((await db.scalars(select(TicketSolution).where(TicketSolution.ticket_id == ticket_id).order_by(TicketSolution.created_at))).all())


@router.post("/tickets/{ticket_id}/solutions", response_model=SolutionRead, status_code=status.HTTP_201_CREATED)
async def propose_solution(ticket_id: int, payload: SolutionCreate, user: CurrentUser, db: DbSession) -> TicketSolution:
    require_helpdesk(user)
    await scoped_ticket(ticket_id, user, db)
    values = payload.model_dump()
    values["body"] = sanitize_rich_text(values["body"])
    solution = TicketSolution(ticket_id=ticket_id, author_id=user.id, **values)
    db.add(solution)
    await db.commit()
    await db.refresh(solution)
    await record_audit(db, entity="ticket_solution", entity_id=solution.id, action="proposed", actor_id=user.id, diff={"ticket_id": ticket_id, "status": solution.status})
    await db.commit()
    send_associated_notifications.delay(ticket_id, user.id, "updated", include_private=False)
    return solution


@router.post("/tickets/{ticket_id}/solutions/{solution_id}/approve", response_model=SolutionRead)
async def approve_solution(ticket_id: int, solution_id: int, user: CurrentUser, db: DbSession) -> TicketSolution:
    ticket = await scoped_ticket(ticket_id, user, db)
    solution = await db.scalar(select(TicketSolution).where(TicketSolution.id == solution_id, TicketSolution.ticket_id == ticket.id))
    if solution is None:
        raise HTTPException(status_code=404, detail="Solution not found")
    if user.profile.interface == "self_service" and ticket.requester_id != user.id:
        raise HTTPException(status_code=403, detail="Only the requester can approve a solution")
    solution.status = "APPROVED"
    updates = transition_status(ticket.status, "CLOSED", has_assignee=ticket.assignee_id is not None)
    ticket.status = updates["status"]
    ticket.closed_at = updates["closed_at"]
    if not ticket.solved_at:
        ticket.solved_at = updates["closed_at"]
    await db.commit()
    await db.refresh(solution)
    await record_audit(db, entity="ticket_solution", entity_id=solution.id, action="approved", actor_id=user.id, diff={"ticket_id": ticket.id, "status": solution.status})
    await db.commit()
    send_associated_notifications.delay(ticket.id, user.id, "solved", include_private=False)
    return solution


@router.get("/tickets/{ticket_id}/links", response_model=list[LinkRead])
async def list_links(ticket_id: int, user: CurrentUser, db: DbSession) -> list[dict[str, Any]]:
    await scoped_ticket(ticket_id, user, db)
    links = list((await db.scalars(select(TicketLink).where(TicketLink.ticket_id == ticket_id).order_by(TicketLink.created_at))).all())
    results = []
    for link in links:
        linked_ticket = await db.scalar(select(Ticket).where(Ticket.id == link.linked_ticket_id))
        results.append({
            "id": link.id,
            "ticket_id": link.ticket_id,
            "linked_ticket_id": link.linked_ticket_id,
            "link_type": link.link_type,
            "created_at": link.created_at,
            "linked_ticket_title": linked_ticket.title if linked_ticket else None,
            "linked_ticket_status": linked_ticket.status if linked_ticket else None,
        })
    return results


@router.delete("/tickets/{ticket_id}/links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_link(ticket_id: int, link_id: int, user: CurrentUser, db: DbSession) -> None:
    require_helpdesk(user)
    await scoped_ticket(ticket_id, user, db)
    link = await db.scalar(select(TicketLink).where(TicketLink.id == link_id, TicketLink.ticket_id == ticket_id))
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    await db.delete(link)
    await record_audit(db, entity="ticket_link", entity_id=link_id, action="deleted", actor_id=user.id, diff={"ticket_id": ticket_id})
    await db.commit()


@router.post("/tickets/{ticket_id}/cascade-resolve", response_model=CascadeResolveResult)
async def cascade_resolve_children(
    ticket_id: int,
    payload: CascadeResolvePayload,
    user: CurrentUser,
    db: DbSession,
) -> dict[str, Any]:
    require_helpdesk(user)
    parent = await scoped_ticket(ticket_id, user, db)
    links_from_parent = list((await db.scalars(
        select(TicketLink).where(
            TicketLink.ticket_id == parent.id,
            TicketLink.link_type.in_(("CHILD", "PARENT")),
        )
    )).all())
    links_to_parent = list((await db.scalars(
        select(TicketLink).where(
            TicketLink.linked_ticket_id == parent.id,
            TicketLink.link_type.in_(("CHILD", "PARENT")),
        )
    )).all())
    child_ids = (set([link.linked_ticket_id for link in links_from_parent] + [link.ticket_id for link in links_to_parent])) - {parent.id}
    resolved_ids: list[int] = []
    from datetime import UTC, datetime
    now = datetime.now(UTC)

    for cid in child_ids:
        child = await get_scoped_ticket(cid, user, db)
        if child and child.status not in ("SOLVED", "CLOSED"):
            child.status = "SOLVED"
            child.solved_at = child.solved_at or now
            note_text = payload.note or f"Resolved via linked master Problem #{parent.id}."
            db.add(TicketFollowup(ticket_id=child.id, author_id=user.id, body=f"✓ Cascade resolution: {note_text}", is_private=False))
            await record_audit(db, entity="ticket", entity_id=child.id, action="cascade_resolved", actor_id=user.id, diff={"status": "SOLVED", "parent_id": parent.id})
            resolved_ids.append(child.id)

    await db.commit()
    return {"resolved_count": len(resolved_ids), "child_ticket_ids": resolved_ids}


@router.get("/kedb", response_model=list[KedbEntry])
async def search_kedb(
    user: CurrentUser,
    db: DbSession,
    q: str | None = Query(default=None, max_length=100),
    solution_type: str | None = Query(default=None, max_length=40),
) -> list[dict[str, Any]]:
    require_helpdesk(user)
    query = (
        select(TicketSolution, Ticket.title)
        .join(Ticket, Ticket.id == TicketSolution.ticket_id)
        .where(
            Ticket.entity_id == user.entity_id,
            Ticket.deleted_at.is_(None),
            ticket_visibility_scope(user),
            TicketSolution.status == "APPROVED",
        )
        .order_by(TicketSolution.created_at.desc())
    )
    if solution_type:
        query = query.where(TicketSolution.solution_type == solution_type)
    if q:
        query = query.where(
            TicketSolution.body.ilike(f"%{q}%") | Ticket.title.ilike(f"%{q}%")
        )
    rows = (await db.execute(query.limit(50))).all()
    return [
        {
            "id": sol.id,
            "ticket_id": sol.ticket_id,
            "ticket_title": title,
            "solution_type": sol.solution_type,
            "body": sol.body,
            "status": sol.status,
            "created_at": sol.created_at,
        }
        for sol, title in rows
    ]


@router.post("/tickets/{ticket_id}/links", response_model=LinkRead, status_code=status.HTTP_201_CREATED)
async def link_ticket(ticket_id: int, payload: LinkCreate, user: CurrentUser, db: DbSession) -> TicketLink:
    require_helpdesk(user)
    ticket = await scoped_ticket(ticket_id, user, db)
    linked = await db.scalar(select(Ticket).where(
        Ticket.id == payload.linked_ticket_id,
        Ticket.entity_id == user.entity_id,
        Ticket.deleted_at.is_(None),
        ticket_visibility_scope(user),
    ))
    if linked is None or linked.id == ticket.id:
        raise HTTPException(status_code=422, detail="Linked ticket is invalid")
    link = TicketLink(ticket_id=ticket.id, **payload.model_dump())
    db.add(link)
    await db.commit()
    await db.refresh(link)
    await record_audit(db, entity="ticket_link", entity_id=link.id, action="created", actor_id=user.id, diff={"ticket_id": ticket.id, "linked_ticket_id": linked.id})
    await db.commit()
    return link


@router.get("/tickets/{ticket_id}/timeline")
async def timeline(ticket_id: int, user: CurrentUser, db: DbSession) -> list[dict[str, object]]:
    ticket = await scoped_ticket(ticket_id, user, db)
    staff = can_see_private_items(user)
    followups = list(
        (
            await db.scalars(
                select(TicketFollowup)
                .where(TicketFollowup.ticket_id == ticket_id, live_followup_filter())
                .order_by(TicketFollowup.created_at)
            )
        ).all()
    )
    tasks = list(
        (
            await db.scalars(
                select(TicketTask).where(TicketTask.ticket_id == ticket_id).order_by(TicketTask.created_at)
            )
        ).all()
    ) if staff else []
    solutions = list(
        (
            await db.scalars(
                select(TicketSolution).where(TicketSolution.ticket_id == ticket_id).order_by(TicketSolution.created_at)
            )
        ).all()
    )
    audits = list(
        (
            await db.scalars(
                select(AuditLog).where(ticket_audit_filter(ticket_id)).order_by(AuditLog.ts, AuditLog.id)
            )
        ).all()
    )
    attached = dict((await db.execute(
        select(TicketDocument.followup_id, func.count(TicketDocument.id))
        .where(TicketDocument.ticket_id == ticket_id, TicketDocument.removed_at.is_(None), TicketDocument.followup_id.is_not(None), visible_document_filter(user))
        .group_by(TicketDocument.followup_id)
    )).all())

    user_ids, group_ids = collect_diff_lookup_ids(audits)
    user_ids.add(ticket.requester_id)
    user_ids.update(item.author_id for item in followups if item.author_id)
    user_ids.update(item.assignee_id for item in tasks if item.assignee_id)
    user_ids.update(item.author_id for item in solutions if item.author_id)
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
    private_followup_ids = {item.id for item in followups if item.is_private}

    has_audit_updates = any(audit.entity == "ticket" and audit.action != "created" for audit in audits)
    events: list[dict[str, object]] = []
    for item in followups:
        if item.is_private and not staff:
            continue
        if (
            has_audit_updates
            and item.is_private
            and (item.body.startswith("<p>Ticket updated (") or item.body.startswith("Ticket updated ("))
        ):
            continue
        attach_count = attached.get(item.id, 0)
        if not (item.body or attach_count):
            continue
        events.append({
            "kind": "followup",
            "id": item.id,
            "label": "Internal note" if item.is_private else "Reply",
            "body": item.body or f"Attached {attach_count} file{'' if attach_count == 1 else 's'}",
            "author_id": item.author_id,
            "actor_name": user_names.get(item.author_id, "Unknown"),
            "private": item.is_private,
            "created_at": item.created_at,
        })

    for item in tasks:
        events.append({
            "kind": "task",
            "id": item.id,
            "label": f"Task ({item.state})",
            "body": item.body,
            "state": item.state,
            "actor_name": user_names.get(item.assignee_id) if item.assignee_id else None,
            "private": True,
            "created_at": item.created_at,
        })

    for item in solutions:
        events.append({
            "kind": "solution",
            "id": item.id,
            "label": f"Solution ({item.status.title()})",
            "body": item.body,
            "state": item.status,
            "author_id": item.author_id,
            "actor_name": user_names.get(item.author_id, "Support Team"),
            "private": False,
            "created_at": item.created_at,
        })

    has_created_audit = False
    for audit in audits:
        if audit.entity == "ticket" and audit.action == "created":
            has_created_audit = True
        formatted = format_audit_event(
            audit,
            user_names.get(audit.actor_id) if audit.actor_id is not None else None,
            user_names=user_names,
            group_names=group_names,
            private_followup_ids=private_followup_ids,
            include_private=staff,
        )
        if formatted is not None:
            events.append(formatted)

    if not has_created_audit:
        events.append({
            "kind": "activity",
            "label": "Ticket created",
            "body": f"Created ticket (Status: {status_label(ticket.status)}, Priority: P{ticket.priority})",
            "actor_id": ticket.requester_id,
            "actor_name": user_names.get(ticket.requester_id, "Requester"),
            "private": False,
            "created_at": ticket.opened_at,
        })

    return sorted(events, key=lambda event: event["created_at"])
