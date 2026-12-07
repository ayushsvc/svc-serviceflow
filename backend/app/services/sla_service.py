from datetime import UTC, datetime
from typing import Any
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import AuditLog, SLA, SLABreachCode, SLAHoldInterval, Ticket, User, WorkdayCalendar
from app.services.sla_engine import (
    CLOSED_STATUSES,
    HOLD_STATUSES,
    NUMERIC_TO_PRIORITY,
    add_working_minutes,
    as_utc,
    calculate_itil_priority,
    calculate_working_minutes_between,
    evaluate_ticket_sla,
    get_effective_sla_start,
    resolve_priority_targets,
    resolve_sla_policy,
)


async def get_ticket_policy_and_calendar(ticket: Ticket, db: AsyncSession) -> tuple[SLA | None, WorkdayCalendar | None]:
    policy: SLA | None = None
    if ticket.sla_id:
        policy = await db.scalar(
            select(SLA)
            .options(selectinload(SLA.calendar_rel))
            .where(SLA.id == ticket.sla_id)
        )
    if not policy:
        # Fallback to entity default SLA
        policy = await db.scalar(
            select(SLA)
            .options(selectinload(SLA.calendar_rel))
            .where(SLA.entity_id == ticket.entity_id, SLA.is_active.is_(True))
            .order_by(SLA.id.asc())
            .limit(1)
        )
    calendar: WorkdayCalendar | None = None
    if policy:
        if policy.calendar_rel:
            calendar = policy.calendar_rel
        elif policy.calendar_id:
            calendar = await db.scalar(
                select(WorkdayCalendar).where(WorkdayCalendar.id == policy.calendar_id)
            )
    if not calendar:
        # Fallback to default calendar
        calendar = await db.scalar(
            select(WorkdayCalendar)
            .where(WorkdayCalendar.entity_id == ticket.entity_id, WorkdayCalendar.is_active.is_(True))
            .order_by(WorkdayCalendar.id.asc())
            .limit(1)
        )
    return policy, calendar


async def recalculate_ticket_sla(
    ticket: Ticket,
    db: AsyncSession,
    *,
    policy: SLA | None = None,
    matched_tier: str | None = None,
    matched_reason: str | None = None,
    recompute_effective_start: bool = False,
) -> None:
    """Recompute tto_due_at / ttr_due_at consistently using WorkdayCalendar and hold history."""
    if policy is None:
        policy, calendar = await get_ticket_policy_and_calendar(ticket, db)
    else:
        calendar = policy.calendar_rel
        if not calendar and policy.calendar_id:
            calendar = await db.scalar(select(WorkdayCalendar).where(WorkdayCalendar.id == policy.calendar_id))
        if not calendar:
            calendar = await db.scalar(
                select(WorkdayCalendar)
                .where(WorkdayCalendar.entity_id == ticket.entity_id, WorkdayCalendar.is_active.is_(True))
                .order_by(WorkdayCalendar.id.asc())
                .limit(1)
            )
    if not policy:
        return

    ticket.sla_id = policy.id
    if matched_tier is not None:
        ticket.sla_matched_tier = matched_tier
    if matched_reason is not None:
        ticket.sla_matched_reason = matched_reason

    ticket.priority_code = NUMERIC_TO_PRIORITY.get(ticket.priority or 3, "P3")

    opened_at = ticket.opened_at or datetime.now(UTC)
    if recompute_effective_start or ticket.sla_effective_start_at is None:
        ticket.sla_effective_start_at = get_effective_sla_start(opened_at, calendar)
    effective_start = ticket.sla_effective_start_at

    response_mins, resolution_mins, _ = resolve_priority_targets(policy, ticket.priority_code)

    closed_holds = list(await db.scalars(
        select(SLAHoldInterval)
        .where(SLAHoldInterval.ticket_id == ticket.id, SLAHoldInterval.end_time.is_not(None))
    ))
    hold_working_mins = sum(
        calculate_working_minutes_between(h.start_time, h.end_time, calendar)
        for h in closed_holds
        if h.end_time
    )

    extend_eod = bool(policy.extend_to_eod)
    tto_due = add_working_minutes(effective_start, response_mins, calendar)
    ttr_due = add_working_minutes(effective_start, resolution_mins, calendar, extend_to_eod=extend_eod)
    if hold_working_mins > 0:
        if ticket.first_responded_at is None:
            tto_due = add_working_minutes(tto_due, hold_working_mins, calendar)
        ttr_due = add_working_minutes(ttr_due, hold_working_mins, calendar, extend_to_eod=extend_eod)

    ticket.tto_due_at = tto_due
    ticket.ttr_due_at = ttr_due


async def apply_initial_sla(
    ticket: Ticket,
    db: AsyncSession,
    requester_user: User | None = None,
    *,
    explicit_sla_id: int | None = None,
    default_sla_id: int | None = None,
    override_priority: int | None = None,
) -> None:
    is_vip = False
    if requester_user:
        is_vip = bool(getattr(requester_user, "is_vip", False) or getattr(requester_user, "requester_vip", False))
    elif ticket.requester_id:
        req = await db.scalar(select(User).where(User.id == ticket.requester_id))
        if req:
            is_vip = bool(getattr(req, "is_vip", False) or getattr(req, "requester_vip", False))

    if override_priority is not None:
        base_code = NUMERIC_TO_PRIORITY.get(override_priority, "P3")
        if is_vip:
            priority_code = calculate_itil_priority(override_priority, override_priority, True)
        else:
            priority_code = base_code
    elif ticket.priority is not None and (ticket.impact is None or ticket.urgency is None):
        priority_code = NUMERIC_TO_PRIORITY.get(ticket.priority, "P3")
    else:
        priority_code = calculate_itil_priority(ticket.impact or 3, ticket.urgency or 3, is_vip)
    ticket.priority_code = priority_code

    asset_id = ticket.custom_fields.get("asset_id") if isinstance(ticket.custom_fields, dict) else None
    contract_id = ticket.custom_fields.get("contract_id") if isinstance(ticket.custom_fields, dict) else None

    # Load active SLAs for this entity
    entity_slas = list(await db.scalars(
        select(SLA)
        .options(selectinload(SLA.calendar_rel))
        .where(SLA.entity_id == ticket.entity_id, SLA.is_active.is_(True))
        .order_by(SLA.id.asc())
    ))
    slas_by_id = {s.id: s for s in entity_slas}

    resolved = resolve_sla_policy(
        global_override_sla_id=explicit_sla_id or (ticket.sla_id if ticket.sla_id and is_vip else None),
        asset={"sla_id": int(asset_id)} if asset_id and str(asset_id).isdigit() else None,
        contract={"sla_id": int(contract_id)} if contract_id and str(contract_id).isdigit() else None,
        ticket_type_default_sla_id=default_sla_id or ticket.sla_id,
        slas_by_id=slas_by_id,
    )

    policy = resolved.get("sla")
    tier_name = resolved.get("matched_tier", "Site / Ticket Type Default")
    reason_name = resolved.get("matched_reason", "Entity default SLA policy applied")

    if not policy and entity_slas:
        policy = next((s for s in entity_slas if getattr(s, "is_default", False)), entity_slas[0])

    if policy:
        ticket.sla_id = policy.id
        ticket.sla_matched_tier = tier_name
        ticket.sla_matched_reason = reason_name

        calendar = policy.calendar_rel
        if not calendar and policy.calendar_id:
            calendar = await db.scalar(select(WorkdayCalendar).where(WorkdayCalendar.id == policy.calendar_id))
        if not calendar:
            calendar = await db.scalar(select(WorkdayCalendar).where(WorkdayCalendar.entity_id == ticket.entity_id, WorkdayCalendar.is_active.is_(True)).order_by(WorkdayCalendar.id.asc()).limit(1))

        opened_at = ticket.opened_at or datetime.now(UTC)
        effective_start = get_effective_sla_start(opened_at, calendar)
        ticket.sla_effective_start_at = effective_start

        response_mins, resolution_mins, _ = resolve_priority_targets(policy, priority_code)

        ticket.tto_due_at = add_working_minutes(effective_start, response_mins, calendar)
        ticket.ttr_due_at = add_working_minutes(effective_start, resolution_mins, calendar, extend_to_eod=bool(policy.extend_to_eod))


async def handle_status_sla_transition(
    ticket: Ticket,
    old_status: str,
    new_status: str,
    user_id: int | None,
    db: AsyncSession,
    hold_reason: str | None = None,
) -> None:
    old_norm = (old_status or "").lower()
    new_norm = (new_status or "").lower()

    old_is_hold = old_norm in HOLD_STATUSES
    new_is_hold = new_norm in HOLD_STATUSES

    # Case 1: Entering hold/pause status
    if not old_is_hold and new_is_hold:
        interval = SLAHoldInterval(
            ticket_id=ticket.id,
            reason=hold_reason or new_norm,
            start_time=datetime.now(UTC),
            created_by_id=user_id,
        )
        db.add(interval)
        db.add(
            AuditLog(
                entity="sla",
                entity_id=ticket.id,
                action="sla_paused",
                diff={"status": new_status, "reason": interval.reason},
                actor_id=user_id,
            )
        )

    # Case 2: Exiting hold/pause status
    elif old_is_hold and not new_is_hold:
        active_intervals = list(await db.scalars(
            select(SLAHoldInterval)
            .where(SLAHoldInterval.ticket_id == ticket.id, SLAHoldInterval.end_time.is_(None))
            .order_by(SLAHoldInterval.start_time.desc())
        ))
        now = datetime.now(UTC)
        for interval in active_intervals:
            interval.end_time = now

        policy, calendar = await get_ticket_policy_and_calendar(ticket, db)
        
        # Calculate working minutes elapsed during hold and push remaining deadlines forward
        total_hold_working_mins = 0
        for interval in active_intervals:
            working_mins = calculate_working_minutes_between(interval.start_time, now, calendar)
            total_hold_working_mins += working_mins

        if total_hold_working_mins > 0:
            if ticket.tto_due_at and ticket.first_responded_at is None:
                ticket.tto_due_at = add_working_minutes(ticket.tto_due_at, total_hold_working_mins, calendar)
            if ticket.ttr_due_at and (ticket.status or "").upper() not in CLOSED_STATUSES:
                extend_eod = bool(getattr(policy, "extend_to_eod", False)) if policy else False
                ticket.ttr_due_at = add_working_minutes(ticket.ttr_due_at, total_hold_working_mins, calendar, extend_to_eod=extend_eod)

        db.add(
            AuditLog(
                entity="sla",
                entity_id=ticket.id,
                action="sla_resumed",
                diff={
                    "status": new_status,
                    "hold_working_mins_compensated": total_hold_working_mins,
                },
                actor_id=user_id,
            )
        )


async def handle_requester_reply_resume(ticket: Ticket, user: User, db: AsyncSession) -> bool:
    if ticket.requester_id and user.id == ticket.requester_id:
        current_status = (ticket.status or "").lower()
        if current_status in HOLD_STATUSES:
            resumed_status = "ASSIGNED" if ticket.assignee_id else "NEW"
            await handle_status_sla_transition(ticket, ticket.status, resumed_status, user.id, db)
            ticket.status = resumed_status

            policy, calendar = await get_ticket_policy_and_calendar(ticket, db)
            if policy and policy.reset_response_on_user_reply:
                ticket.first_responded_at = None
                ticket.response_breach_triggered = False
                resp_mins, _, _ = resolve_priority_targets(policy, ticket.priority_code or "P3")
                ticket.tto_due_at = add_working_minutes(datetime.now(UTC), resp_mins, calendar)

            return True
    return False


async def handle_first_response(
    ticket: Ticket,
    author: User,
    db: AsyncSession,
    is_private: bool = False,
) -> None:
    if is_private:
        return
    if ticket.first_responded_at is None and author.id != ticket.requester_id:
        now = datetime.now(UTC)
        ticket.first_responded_at = now
        if ticket.tto_due_at and now > ticket.tto_due_at:
            ticket.response_breach_triggered = True
        db.add(
            AuditLog(
                entity="sla",
                entity_id=ticket.id,
                action="sla_first_response",
                diff={
                    "first_responded_at": now.isoformat(),
                    "response_breached": bool(ticket.response_breach_triggered),
                },
                actor_id=author.id,
            )
        )


async def validate_breach_resolution(
    ticket: Ticket,
    new_status: str,
    breach_code: str | None,
    breach_reason: str | None,
    db: AsyncSession,
) -> None:
    if (new_status or "").upper() in CLOSED_STATUSES or (new_status or "").lower() in CLOSED_STATUSES:
        state = await evaluate_ticket_live(ticket, db)
        is_breached = bool(state.get("resolution", {}).get("breached") or (ticket.ttr_due_at and datetime.now(UTC) > as_utc(ticket.ttr_due_at)))
        
        policy, _ = await get_ticket_policy_and_calendar(ticket, db)
        require_code = getattr(policy, "require_breach_code", True) if policy else True

        if is_breached:
            ticket.breach_triggered = True
            if require_code:
                if not breach_code or not breach_code.strip():
                    raise HTTPException(
                        status_code=400,
                        detail="Resolution SLA breached. A valid breach justification code and rationale are mandatory to solve or close this ticket.",
                    )
                code_obj = await db.scalar(
                    select(SLABreachCode).where(
                        SLABreachCode.code == breach_code.strip(),
                        SLABreachCode.is_active.is_(True),
                    )
                )
                if not code_obj:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Breach justification code '{breach_code}' is not recognized or is inactive.",
                    )
                ticket.breach_code = breach_code.strip()
                ticket.breach_reason = (breach_reason or "").strip()
        else:
            ticket.breach_code = None
            ticket.breach_reason = None


async def evaluate_ticket_live(ticket: Ticket, db: AsyncSession) -> dict[str, Any]:
    policy, calendar = await get_ticket_policy_and_calendar(ticket, db)
    intervals = list(await db.scalars(
        select(SLAHoldInterval)
        .where(SLAHoldInterval.ticket_id == ticket.id)
        .order_by(SLAHoldInterval.start_time.asc())
    ))
    return evaluate_ticket_sla(ticket, policy, calendar, intervals)


def build_ticket_sla_state(ticket: Ticket, eval_res: dict[str, Any]) -> dict[str, Any]:
    """Build unified ticket.sla_state payload from evaluate_ticket_sla output."""
    resp = eval_res.get("response", {})
    res = eval_res.get("resolution", {})
    resp_due = resp.get("due_at")
    res_due = res.get("due_at")
    resp_breached = bool(resp.get("breached") or ticket.response_breach_triggered)
    res_breached = bool(res.get("breached") or ticket.breach_triggered)
    return {
        "health": eval_res.get("health", "on_track"),
        "is_paused": bool(eval_res.get("is_on_hold")),
        "is_closed": bool(eval_res.get("is_closed")),
        "priority_code": ticket.priority_code or NUMERIC_TO_PRIORITY.get(ticket.priority or 3, "P3"),
        "matched_tier": ticket.sla_matched_tier or "SITE_DEFAULT",
        "matched_reason": ticket.sla_matched_reason,
        "first_responded_at": ticket.first_responded_at.isoformat() if ticket.first_responded_at else None,
        "response_breached": resp_breached,
        "resolution_breached": res_breached,
        "response_remaining_minutes": resp.get("remaining_minutes"),
        "resolution_remaining_minutes": res.get("remaining_minutes"),
        "response_target_minutes": resp.get("target_minutes"),
        "resolution_target_minutes": res.get("target_minutes"),
        "response_due_at": resp_due.isoformat() if hasattr(resp_due, "isoformat") else resp_due,
        "resolution_due_at": res_due.isoformat() if hasattr(res_due, "isoformat") else res_due,
        "warn1_triggered": bool(ticket.warn1_triggered),
        "warn2_triggered": bool(ticket.warn2_triggered),
        "breach_triggered": res_breached,
        "breach_code": ticket.breach_code,
        "breach_reason": ticket.breach_reason,
    }


async def evaluate_tickets_batch(
    tickets: list[Ticket],
    db: AsyncSession,
    *,
    entity_id: int | None = None,
    now_dt: datetime | None = None,
) -> dict[int, dict[str, Any]]:
    """Batch-evaluate live SLA states for a list of tickets without N+1 queries."""
    if not tickets:
        return {}

    target_entity_id = entity_id if entity_id is not None else tickets[0].entity_id
    sla_ids = {t.sla_id for t in tickets if t.sla_id is not None}

    entity_slas = list(await db.scalars(
        select(SLA)
        .options(selectinload(SLA.calendar_rel))
        .where(
            (SLA.entity_id == target_entity_id) | (SLA.id.in_(sla_ids) if sla_ids else SLA.id == -1)
        )
        .order_by(SLA.id.asc())
    ))
    slas_by_id = {s.id: s for s in entity_slas}
    default_sla = next((s for s in entity_slas if s.is_active and getattr(s, "is_default", False)), None)
    if default_sla is None:
        default_sla = next((s for s in entity_slas if s.is_active), entity_slas[0] if entity_slas else None)

    calendars = list(await db.scalars(
        select(WorkdayCalendar)
        .where(WorkdayCalendar.entity_id == target_entity_id)
        .order_by(WorkdayCalendar.id.asc())
    ))
    calendars_by_id = {c.id: c for c in calendars}
    default_calendar = next((c for c in calendars if c.is_active), calendars[0] if calendars else None)

    ticket_ids = [t.id for t in tickets if t.id is not None]
    holds_by_ticket: dict[int, list[SLAHoldInterval]] = {}
    if ticket_ids:
        all_holds = list(await db.scalars(
            select(SLAHoldInterval)
            .where(SLAHoldInterval.ticket_id.in_(ticket_ids))
            .order_by(SLAHoldInterval.start_time.asc())
        ))
        for h in all_holds:
            holds_by_ticket.setdefault(h.ticket_id, []).append(h)

    results: dict[int, dict[str, Any]] = {}
    for ticket in tickets:
        policy = slas_by_id.get(ticket.sla_id) if ticket.sla_id else None
        if policy is None:
            policy = default_sla
        calendar = None
        if policy is not None:
            calendar = policy.calendar_rel or (calendars_by_id.get(policy.calendar_id) if policy.calendar_id else None)
        if calendar is None:
            calendar = default_calendar
        results[ticket.id] = evaluate_ticket_sla(
            ticket,
            policy,
            calendar,
            holds_by_ticket.get(ticket.id, []),
            now_dt=now_dt,
        )
    return results
