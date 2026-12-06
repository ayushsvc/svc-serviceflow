from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.deps import current_user, get_db
from app.main import app
from app.models import Entity, Group, GroupMember, Profile, Ticket, TicketActor, TicketTypeDefinition, User
from app.seed import seed_entity_defaults, seed_ticket_type_field_defaults
from app.services.content import sanitize_ticket_description


@pytest.fixture
async def tdd_http(monkeypatch):
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        db = AsyncSession(bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
        suffix = uuid4().hex
        requester_profile = Profile(
            name=f"TDD requester {suffix}",
            interface="self_service",
            rights={"ticket:own_only": True},
        )
        staff_profile = Profile(
            name=f"TDD staff {suffix}",
            interface="helpdesk",
            rights={"ticket:view_all": True, "ticket:update": True, "ticket:edit": True},
        )
        entity = Entity(name=f"TDD Entity {suffix}")
        db.add_all([requester_profile, staff_profile, entity])
        await db.flush()

        requester = User(
            email=f"tdd-req-{suffix}@example.test",
            password_hash="test-only",
            name="TDD Requester",
            profile=requester_profile,
            entity=entity,
        )
        staff = User(
            email=f"tdd-staff-{suffix}@example.test",
            password_hash="test-only",
            name="TDD Staff",
            profile=staff_profile,
            entity=entity,
        )
        db.add_all([requester, staff])
        await db.flush()

        await seed_ticket_type_field_defaults(db)
        await seed_entity_defaults(db, entity)
        await db.flush()

        state = {"user": requester}

        async def override_user() -> User:
            return state["user"]

        async def override_db():
            yield db

        monkeypatch.setattr("app.api.tickets.send_ticket_notification.delay", lambda *args, **kwargs: None)
        monkeypatch.setattr("app.api.tickets.dispatch_ticket_update_effects", lambda *args, **kwargs: None)
        app.dependency_overrides[current_user] = override_user
        app.dependency_overrides[get_db] = override_db
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
                yield {
                    "client": client,
                    "db": db,
                    "entity": entity,
                    "requester": requester,
                    "staff": staff,
                    "state": state,
                }
        finally:
            app.dependency_overrides.pop(current_user, None)
            app.dependency_overrides.pop(get_db, None)
            await db.close()
            if transaction.is_active:
                await transaction.rollback()
            await engine.dispose()


@pytest.mark.asyncio
async def test_problem_and_demand_request_available_for_staff_and_requester(tdd_http) -> None:
    client = tdd_http["client"]

    # Staff sees Incident, Service Request, Problem, Demand Request, Change
    tdd_http["state"]["user"] = tdd_http["staff"]
    staff_types_resp = await client.get("/api/v1/ticket-types")
    assert staff_types_resp.status_code == 200
    staff_by_name = {t["name"]: t for t in staff_types_resp.json()}
    assert "Problem" in staff_by_name
    assert "Demand Request" in staff_by_name
    assert staff_by_name["Problem"]["itil_class"] == "PROBLEM"
    assert staff_by_name["Demand Request"]["itil_class"] == "DEMAND"

    # Requester sees Incident, Service Request, Problem, Demand Request (Change stays staff-only)
    tdd_http["state"]["user"] = tdd_http["requester"]
    req_types_resp = await client.get("/api/v1/ticket-types")
    assert req_types_resp.status_code == 200
    req_by_name = {t["name"]: t for t in req_types_resp.json()}
    assert {"Incident", "Service Request", "Problem", "Demand Request"} <= set(req_by_name.keys())
    assert "Change" not in req_by_name

    # Requester can load forms and create tickets for Problem and Demand Request
    for type_name in ("Problem", "Demand Request"):
        ttype = req_by_name[type_name]
        form_resp = await client.get(f"/api/v1/ticket-types/{ttype['id']}/form")
        assert form_resp.status_code == 200, form_resp.text

        create_resp = await client.post(
            "/api/v1/tickets",
            json={
                "title": f"Requester {type_name} submission",
                "description": "<p>Detailed description for this request type.</p>",
                "type": ttype["itil_class"],
                "ticket_type_id": ttype["id"],
                "priority": "high",
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        assert create_resp.json()["type"] == ttype["itil_class"]


@pytest.mark.asyncio
async def test_requester_priority_has_no_medium_default(tdd_http) -> None:
    tdd_http["state"]["user"] = tdd_http["requester"]
    incident = await tdd_http["db"].scalar(
        select(TicketTypeDefinition).where(
            TicketTypeDefinition.itil_class == "INCIDENT",
            TicketTypeDefinition.is_active.is_(True),
        )
    )
    assert incident is not None
    form_resp = await tdd_http["client"].get(f"/api/v1/ticket-types/{incident.id}/form")
    assert form_resp.status_code == 200
    fields = [f for page in form_resp.json()["pages"].values() for f in page]
    priority_field = next(f for f in fields if f["key"] == "priority")
    assert priority_field["required"] is True
    assert priority_field["default_value"] is None


def test_rich_text_description_preserves_paragraphs_bold_and_italic() -> None:
    html = "<p>Line one <b>bold text</b></p><div>Line two <i>italic text</i></div>"
    cleaned = sanitize_ticket_description(html)
    assert "<b>bold text</b>" in cleaned
    assert "<i>italic text</i>" in cleaned
    assert "<p>Line one" in cleaned
    assert "<p>Line two" in cleaned


@pytest.mark.asyncio
async def test_queue_counts_do_not_double_count_tickets_assigned_to_both_user_and_team(tdd_http) -> None:
    db = tdd_http["db"]
    entity = tdd_http["entity"]
    requester = tdd_http["requester"]
    client = tdd_http["client"]

    tech_profile = Profile(
        name=f"TDD Tech {uuid4().hex}",
        interface="helpdesk",
        rights={"ticket:view_queue": True, "ticket:view_unassigned": False, "tickets:read": True, "tickets:update": True},
    )
    team = Group(name=f"Team Alpha {uuid4().hex}", entity_id=entity.id)
    db.add_all([tech_profile, team])
    await db.flush()

    tech = User(
        email=f"tdd-tech-{uuid4().hex}@example.test",
        password_hash="test-only",
        name="TDD Technician",
        profile=tech_profile,
        entity=entity,
    )
    db.add(tech)
    await db.flush()
    db.add(GroupMember(group_id=team.id, user_id=tech.id))

    incident_type = await db.scalar(
        select(TicketTypeDefinition).where(
            TicketTypeDefinition.itil_class == "INCIDENT",
            TicketTypeDefinition.is_active.is_(True),
        )
    )
    assert incident_type is not None

    t_mine_only = Ticket(
        title="Mine only ticket",
        description="Assigned to tech, no team",
        entity_id=entity.id,
        requester_id=requester.id,
        assignee_id=tech.id,
        ticket_type_id=incident_type.id,
    )
    t_team_only = Ticket(
        title="Team only ticket",
        description="Routed to team, unassigned",
        entity_id=entity.id,
        requester_id=requester.id,
        assignee_id=None,
        ticket_type_id=incident_type.id,
    )
    t_both = Ticket(
        title="Assigned to me AND my team",
        description="Must not be double-counted in My teams",
        entity_id=entity.id,
        requester_id=requester.id,
        assignee_id=tech.id,
        ticket_type_id=incident_type.id,
    )
    db.add_all([t_mine_only, t_team_only, t_both])
    await db.flush()
    db.add_all([
        TicketActor(ticket_id=t_team_only.id, actor_type="GROUP", actor_id=team.id, role="ASSIGNEE"),
        TicketActor(ticket_id=t_both.id, actor_type="GROUP", actor_id=team.id, role="ASSIGNEE"),
    ])
    await db.flush()

    tdd_http["state"]["user"] = tech
    counts_resp = await client.get("/api/v1/tickets/queue-counts")
    assert counts_resp.status_code == 200, counts_resp.text
    assert counts_resp.json() == {"all": 3, "mine": 2, "teams": 1, "unassigned": 0}


@pytest.mark.asyncio
async def test_rfc_change_ticket_visible_to_technician_creator_and_routed_to_team(tdd_http) -> None:
    db = tdd_http["db"]
    entity = tdd_http["entity"]
    client = tdd_http["client"]

    tech_profile = Profile(
        name=f"TDD RFC Tech {uuid4().hex}",
        interface="helpdesk",
        rights={"ticket:view_queue": True, "ticket:view_unassigned": False, "tickets:read": True, "tickets:update": True},
    )
    team = Group(name=f"CAB Team {uuid4().hex}", entity_id=entity.id)
    db.add_all([tech_profile, team])
    await db.flush()

    tech = User(
        email=f"tdd-rfc-tech-{uuid4().hex}@example.test",
        password_hash="test-only",
        name="RFC Technician",
        profile=tech_profile,
        entity=entity,
    )
    db.add(tech)
    await db.flush()
    db.add(GroupMember(group_id=team.id, user_id=tech.id))

    change_type = await db.scalar(
        select(TicketTypeDefinition).where(
            TicketTypeDefinition.itil_class == "CHANGE",
            TicketTypeDefinition.is_active.is_(True),
        )
    )
    assert change_type is not None
    await db.flush()

    # Requesters cannot specify team_id
    tdd_http["state"]["user"] = tdd_http["requester"]
    req_team_resp = await client.post(
        "/api/v1/tickets",
        json={
            "title": "Blocked team override",
            "description": "Requester cannot pick team",
            "type": "INCIDENT",
            "priority": "medium",
            "team_id": team.id,
        },
    )
    assert req_team_resp.status_code == 422

    # Technician creates an RFC without choosing assignee/team -> visible immediately & routed to team
    tdd_http["state"]["user"] = tech
    create_resp = await client.post(
        "/api/v1/tickets",
        json={
            "title": "Deploy the Invoice changes on PRD",
            "description": "<p>RFC rollout plan</p>",
            "type": "CHANGE",
            "ticket_type_id": change_type.id,
            "priority": 2,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    rfc_id = create_resp.json()["id"]

    # Visible in Technician ticket list, Change Calendar filter, and routed to team queue
    list_resp = await client.get(f"/api/v1/tickets?ticket_type_id={change_type.id}&page_size=100")
    assert list_resp.status_code == 200, list_resp.text
    listed = {row["id"]: row for row in list_resp.json()["items"]}
    assert rfc_id in listed
    assert listed[rfc_id]["team_id"] == team.id

    # Also verify a staff-requested ticket with NO team at all stays visible to its staff creator in All visible
    no_team_tech = User(
        email=f"tdd-solo-tech-{uuid4().hex}@example.test",
        password_hash="test-only",
        name="Solo Technician",
        profile=tech_profile,
        entity=entity,
    )
    other_entity = Entity(name=f"Isolated {uuid4().hex}")
    db.add_all([no_team_tech, other_entity])
    await db.flush()
    solo_ticket = Ticket(
        title="Unrouted RFC raised by tech",
        description="Should still be visible to the creator",
        type="CHANGE",
        entity_id=entity.id,
        requester_id=no_team_tech.id,
        assignee_id=None,
        ticket_type_id=change_type.id,
    )
    db.add(solo_ticket)
    await db.flush()

    tdd_http["state"]["user"] = no_team_tech
    solo_list = await client.get("/api/v1/tickets?page_size=100")
    assert solo_list.status_code == 200
    assert solo_ticket.id in {row["id"] for row in solo_list.json()["items"]}


@pytest.mark.asyncio
async def test_ticket_timeline_records_all_activities_with_actor_and_timestamps(tdd_http) -> None:
    db = tdd_http["db"]
    client = tdd_http["client"]
    staff = tdd_http["staff"]
    requester = tdd_http["requester"]

    tdd_http["state"]["user"] = requester
    created = await client.post(
        "/api/v1/tickets",
        json={
            "title": "Printer offline on 3rd floor",
            "description": "<p>Cannot print PDF invoices.</p>",
            "type": "INCIDENT",
            "priority": "medium",
        },
    )
    assert created.status_code == 201, created.text
    ticket_id = created.json()["id"]

    # Staff updates status, priority, assignee, proposes solution, and requester approves it
    tdd_http["state"]["user"] = staff
    patch_resp = await client.patch(
        f"/api/v1/tickets/{ticket_id}",
        json={"status": "ASSIGNED", "priority": 2, "assignee_id": staff.id},
    )
    assert patch_resp.status_code == 200, patch_resp.text

    sol_resp = await client.post(
        f"/api/v1/tickets/{ticket_id}/solutions",
        json={"body": "Restarted print spooler service.", "solution_type": "FIX"},
    )
    assert sol_resp.status_code == 201, sol_resp.text

    solve_resp = await client.patch(
        f"/api/v1/tickets/{ticket_id}",
        json={"status": "SOLVED"},
    )
    assert solve_resp.status_code == 200, solve_resp.text

    tdd_http["state"]["user"] = requester
    app_resp = await client.post(f"/api/v1/tickets/{ticket_id}/solutions/{sol_resp.json()['id']}/approve")
    assert app_resp.status_code == 200, app_resp.text

    timeline_resp = await client.get(f"/api/v1/tickets/{ticket_id}/timeline")
    assert timeline_resp.status_code == 200, timeline_resp.text
    events = timeline_resp.json()

    activity_bodies = [item["body"] for item in events if item["kind"] == "activity"]
    assert any("Created" in body or "Ticket created" in body for body in activity_bodies), events
    assert any("Status" in body or "Priority" in body or "Assignee" in body for body in activity_bodies), events
    assert any("approved" in body.lower() for body in activity_bodies), events
    for item in events:
        assert item.get("created_at"), f"Missing created_at timestamp on timeline item: {item}"
        if item["kind"] == "activity":
            assert item.get("actor_name"), f"Missing actor_name on activity item: {item}"


def test_build_celery_app_uses_dummy_for_memory_url_and_safely_noops() -> None:
    from app.workers.celery_app import DummyCeleryApp, build_celery_app

    app_mem = build_celery_app("memory://")
    assert isinstance(app_mem, DummyCeleryApp)
    assert app_mem.send_task("app.workers.tasks.send_ticket_notification", args=(1, "created")) is None

    @app_mem.task
    def _sample(x: int) -> int:
        return x

    assert _sample.delay(1) is None
    assert _sample.apply_async(args=(1,)) is None


@pytest.mark.asyncio
async def test_exclude_type_filter_separates_change_rfcs_from_main_ticket_queues(tdd_http) -> None:
    db = tdd_http["db"]
    entity = tdd_http["entity"]
    client = tdd_http["client"]
    requester = tdd_http["requester"]

    queue_profile = Profile(
        name=f"TDD Queue Staff {uuid4().hex}",
        interface="helpdesk",
        rights={"ticket:view_all": True, "ticket:view_queue": True, "ticket:edit": True},
    )
    db.add(queue_profile)
    await db.flush()
    staff = User(
        email=f"tdd-qstaff-{uuid4().hex}@example.test",
        password_hash="test-only",
        name="TDD Queue Staff",
        profile=queue_profile,
        entity=entity,
    )
    db.add(staff)
    team = Group(name=f"Filter Team {uuid4().hex}", entity_id=entity.id)
    db.add(team)
    await db.flush()

    incident_type = await db.scalar(
        select(TicketTypeDefinition).where(
            TicketTypeDefinition.itil_class == "INCIDENT",
            TicketTypeDefinition.is_active.is_(True),
        )
    )
    change_type = await db.scalar(
        select(TicketTypeDefinition).where(
            TicketTypeDefinition.itil_class == "CHANGE",
            TicketTypeDefinition.is_active.is_(True),
        )
    )
    assert incident_type is not None and change_type is not None

    incident = Ticket(
        title="Regular support incident",
        description="VPN disconnects every morning",
        type="INCIDENT",
        entity_id=entity.id,
        requester_id=requester.id,
        assignee_id=staff.id,
        status="ASSIGNED",
        ticket_type_id=incident_type.id,
    )
    change = Ticket(
        title="Production DB failover RFC",
        description="Planned weekend change window",
        type="CHANGE",
        entity_id=entity.id,
        requester_id=staff.id,
        assignee_id=staff.id,
        status="ASSIGNED",
        ticket_type_id=change_type.id,
    )
    db.add_all([incident, change])
    await db.flush()
    db.add_all([
        TicketActor(ticket_id=incident.id, actor_type="GROUP", actor_id=team.id, role="ASSIGNEE"),
        TicketActor(ticket_id=change.id, actor_type="GROUP", actor_id=team.id, role="ASSIGNEE"),
    ])
    await db.flush()

    tdd_http["state"]["user"] = staff
    # Excluding CHANGE keeps the main Tickets table and counts free of RFCs
    filtered_list = await client.get("/api/v1/tickets?exclude_type=CHANGE&page_size=100")
    assert filtered_list.status_code == 200, filtered_list.text
    filtered_ids = {row["id"] for row in filtered_list.json()["items"]}
    assert incident.id in filtered_ids
    assert change.id not in filtered_ids

    filtered_counts = await client.get("/api/v1/tickets/queue-counts?exclude_type=CHANGE")
    assert filtered_counts.status_code == 200, filtered_counts.text
    assert filtered_counts.json()["all"] == 1

    filtered_teams = await client.get("/api/v1/tickets/team-counts?exclude_type=CHANGE")
    assert filtered_teams.status_code == 200, filtered_teams.text
    assert sum(row["count"] for row in filtered_teams.json()) == 1

    # Querying explicitly for Change ticket type (Change Calendar / Type filter) still returns the RFC
    change_only = await client.get(f"/api/v1/tickets?ticket_type_id={change_type.id}&page_size=100")
    assert change_only.status_code == 200, change_only.text
    assert {row["id"] for row in change_only.json()["items"]} == {change.id}

    # Invalid exclude_type values are rejected with 422
    bad = await client.get("/api/v1/tickets?exclude_type=INVALID_CLASS")
    assert bad.status_code == 422
