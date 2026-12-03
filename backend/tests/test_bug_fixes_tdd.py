from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.deps import current_user, get_db
from app.main import app
from app.models import Entity, Profile, TicketTypeDefinition, User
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
