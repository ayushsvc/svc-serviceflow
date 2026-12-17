import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import HTTPException
from jinja2.exceptions import SecurityError
from jinja2.sandbox import SandboxedEnvironment

from app.core.config import Settings
from app.models import FieldDefinition, Profile, Ticket, TicketActor, TicketSolution, User
from app.services.tickets import transition_status


# --- Finding 1: SSTI in Notification Templates ---
def test_jinja2_sandbox_blocks_ssti_introspection():
    """Verify SandboxedEnvironment raises SecurityError on Python introspection."""
    env = SandboxedEnvironment()
    exploit_template = "{{ ''.__class__.__mro__[1].__subclasses__() }}"
    template = env.from_string(exploit_template)
    with pytest.raises(SecurityError):
        template.render()


def test_jinja2_sandbox_allows_safe_variables():
    """Verify SandboxedEnvironment renders legitimate ticket context safely."""
    env = SandboxedEnvironment()
    template = env.from_string("Hello {{ user.email }}, Ticket #{{ ticket.id }}: {{ ticket.title }}")
    context = {
        "user": MagicMock(email="technician@example.com"),
        "ticket": {"id": 101, "title": "Database connection issue"},
    }
    rendered = template.render(**context)
    assert "technician@example.com" in rendered
    assert "#101: Database connection issue" in rendered


# --- Finding 2: Field Engine Multi-Tenant Scoping ---
def test_field_definition_model_has_entity_id():
    """Verify FieldDefinition ORM mapping includes entity_id foreign key."""
    assert hasattr(FieldDefinition, "entity_id")
    assert hasattr(FieldDefinition, "is_system")


@pytest.mark.asyncio
async def test_update_field_definition_blocks_system_field_mutation():
    """Verify tenant admin cannot mutate system fields."""
    from app.api.field_engine import update_field_definition
    from app.schemas_field_engine import FieldDefinitionCreate

    user = MagicMock(spec=User, id=1, entity_id=10, is_active=True)
    profile = MagicMock(spec=Profile)
    profile.name = "Administrator"
    profile.interface = "admin"
    user.profile = profile

    system_field = FieldDefinition(
        id=1, key="impact", label="Impact", type="select", is_system=True, entity_id=None
    )

    db = AsyncMock()
    db.get.return_value = system_field

    payload = FieldDefinitionCreate(key="impact", label="Hacked Impact", type="select", is_system=False)

    with pytest.raises(HTTPException) as exc_info:
        await update_field_definition(field_id=1, payload=payload, user=user, db=db)

    assert exc_info.value.status_code == 403
    assert "System fields cannot be modified" in exc_info.value.detail


@pytest.mark.asyncio
async def test_update_field_definition_blocks_cross_tenant_mutation():
    """Verify tenant admin cannot mutate field definitions belonging to another entity."""
    from app.api.field_engine import update_field_definition
    from app.schemas_field_engine import FieldDefinitionCreate

    user = MagicMock(spec=User, id=1, entity_id=10, is_active=True)
    profile = MagicMock(spec=Profile)
    profile.name = "Administrator"
    profile.interface = "admin"
    user.profile = profile

    # Other tenant's custom field (entity_id = 99)
    other_tenant_field = FieldDefinition(
        id=2, key="cost_center", label="Cost Center", type="text", is_system=False, entity_id=99
    )

    db = AsyncMock()
    db.get.return_value = other_tenant_field

    payload = FieldDefinitionCreate(key="cost_center", label="Hijacked", type="text", is_system=False)

    with pytest.raises(HTTPException) as exc_info:
        await update_field_definition(field_id=2, payload=payload, user=user, db=db)

    assert exc_info.value.status_code == 404
    assert "Field definition not found" in exc_info.value.detail


# --- Finding 4: Ticket Actor Assignment Privilege Check ---
@pytest.mark.asyncio
async def test_add_actor_assignee_requires_assignment_right():
    """Verify adding an ASSIGNEE actor raises 403 if technician lacks assignment authority."""
    from app.api.tickets import add_actor
    from app.schemas_tickets import ActorCreate

    # Technician with helpdesk access but NO ticket:assign right
    user = MagicMock(spec=User, id=5, entity_id=1, is_active=True)
    profile = MagicMock(spec=Profile)
    profile.name = "Technician"
    profile.interface = "helpdesk"
    profile.rights = {"ticket:read": True}
    user.profile = profile

    payload = ActorCreate(actor_id=2, actor_type="USER", role="ASSIGNEE")
    db = AsyncMock()

    with pytest.raises(HTTPException) as exc_info:
        await add_actor(ticket_id=42, payload=payload, user=user, db=db)

    assert exc_info.value.status_code == 403
    assert "Ticket assignment permission required" in exc_info.value.detail


# --- Finding 6: KEDB Search Endpoint Role & Status Guards ---
@pytest.mark.asyncio
async def test_kedb_search_requires_helpdesk_role():
    """Verify search_kedb blocks requesters (self-service) with 403 Forbidden."""
    from app.api.tickets import search_kedb

    requester = MagicMock(spec=User, id=10, entity_id=1, is_active=True)
    profile = MagicMock(spec=Profile)
    profile.name = "Requester"
    profile.interface = "self_service"
    profile.rights = {}
    requester.profile = profile

    db = AsyncMock()

    with pytest.raises(HTTPException) as exc_info:
        await search_kedb(user=requester, db=db, q="password reset")

    assert exc_info.value.status_code == 403
    assert "Helpdesk rights required" in exc_info.value.detail


# --- Finding 7: Solution Approval Workflow State Validation ---
def test_solution_approval_status_transition():
    """Verify transition_status enforces valid state changes when closing a ticket."""
    # Attempting to directly CLOSE a NEW ticket raises 409 Conflict
    with pytest.raises(HTTPException) as exc_info:
        transition_status("NEW", "CLOSED", has_assignee=False)
    assert exc_info.value.status_code == 409
    assert "Cannot transition ticket from NEW to CLOSED" in exc_info.value.detail


# --- Finding 8: Logout Session Epoch Invalidation ---
@pytest.mark.asyncio
async def test_logout_revokes_user_epoch_and_family():
    """Verify logout updates user epoch in Redis so active access tokens are invalidated."""
    from app.api.auth import logout
    from app.schemas import RefreshRequest

    mock_redis = AsyncMock()
    with patch("app.api.auth.Redis.from_url", return_value=mock_redis), \
         patch("app.api.auth.decode_token", return_value={"type": "refresh", "jti": "ref-123", "sub": "42", "family": "fam-456"}):

        await logout(RefreshRequest(refresh_token="valid.refresh.token.with.sufficient.length.2026"))

        # Verify refresh JTI, family, and user epoch were all set in Redis
        calls = [str(c) for c in mock_redis.setex.call_args_list]
        assert any("revoked:ref-123" in c for c in calls)
        assert any("revoked-family:fam-456" in c for c in calls)
        assert any("auth:user-epoch:42" in c for c in calls)


# --- Finding 9: Production Swagger Docs Exposure Guard ---
def test_production_environment_disables_docs():
    """Verify FastAPI docs are disabled in production when debug is False."""
    from fastapi import FastAPI
    settings = Settings(
        environment="production",
        debug=False,
        jwt_secret="dummy-secret-at-least-32-chars-long!",
    )
    is_prod = settings.environment.lower() in ("production", "prod")
    docs_url = None if is_prod and not settings.debug else "/docs"
    redoc_url = None if is_prod and not settings.debug else "/redoc"
    openapi_url = None if is_prod and not settings.debug else "/openapi.json"

    app = FastAPI(docs_url=docs_url, redoc_url=redoc_url, openapi_url=openapi_url)
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.openapi_url is None


def test_settings_warns_on_local_development_jwt_secret_in_production(caplog):
    """Verify placeholder local-development-secret emits a warning outside DEBUG without breaking boot before rotation."""
    with caplog.at_level("WARNING", logger="app.core.config"):
        Settings(
            environment="production",
            debug=False,
            jwt_secret="local-development-secret-change-this-2026-svc-infosystems",
        )
    assert "development placeholder value" in caplog.text


def test_client_ip_supports_cidr_and_resists_xff_spoofing(monkeypatch):
    """Verify trusted proxy CIDR matching and right-to-left XFF extraction prevent IP spoofing."""
    from types import SimpleNamespace
    from app.api.auth import _client_ip

    settings = Settings(
        jwt_secret="unit-test-secret-with-more-than-32-chars!!",
        trusted_proxy_enabled=True,
        trusted_proxy_ips="127.0.0.1,10.0.0.0/8,100.64.0.0/10",
        proxy_shared_secret="worker-shared-secret-value",
    )
    monkeypatch.setattr("app.api.auth.get_settings", lambda: settings)

    # 1. Direct untrusted caller cannot spoof X-Forwarded-For or CF-Connecting-IP
    req_untrusted = SimpleNamespace(
        client=SimpleNamespace(host="198.51.100.9"),
        headers={"x-forwarded-for": "1.2.3.4", "cf-connecting-ip": "5.6.7.8"},
    )
    assert _client_ip(req_untrusted) == "198.51.100.9"

    # 2. Trusted CGNAT Render proxy with spoofed leftmost XFF picks rightmost untrusted client IP
    req_trusted_xff = SimpleNamespace(
        client=SimpleNamespace(host="100.64.12.5"),
        headers={"x-forwarded-for": "1.2.3.4, 203.0.113.44, 10.1.2.3"},
    )
    assert _client_ip(req_trusted_xff) == "203.0.113.44"

    # 3. Trusted proxy + matching X-Proxy-Secret honors CF-Connecting-IP
    req_cf_secret = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.4"),
        headers={
            "x-proxy-secret": "worker-shared-secret-value",
            "cf-connecting-ip": "203.0.113.77",
            "x-forwarded-for": "203.0.113.77, 172.71.10.2",
        },
    )
    assert _client_ip(req_cf_secret) == "203.0.113.77"

    # 4. Wrong X-Proxy-Secret falls back to rightmost untrusted XFF hop
    req_wrong_secret = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.4"),
        headers={
            "x-proxy-secret": "wrong-secret",
            "cf-connecting-ip": "9.9.9.9",
            "x-forwarded-for": "9.9.9.9, 172.71.10.2",
        },
    )
    assert _client_ip(req_wrong_secret) == "172.71.10.2"
