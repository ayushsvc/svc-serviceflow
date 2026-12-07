import asyncio
import os
import sys
from dotenv import load_dotenv

load_dotenv("../.env")
load_dotenv(".env")

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models import (
    BusinessRule,
    Category,
    Entity,
    FieldDefinition,
    Group,
    GroupMember,
    NotificationTemplate,
    PriorityMatrix,
    Profile,
    ProfileInterface,
    SLA,
    SLABreachCode,
    TicketTypeDefinition,
    TicketTypeField,
    User,
    WorkdayCalendar,
)

SLA_TARGETS = {
    1: (15, 240),
    2: (30, 480),
    3: (60, 1440),
    4: (240, 2880),
    5: (480, 5760),
}
BUSINESS_HOURS = {
    "timezone": "Asia/Kolkata",
    "working_days": [1, 2, 3, 4, 5],
    "start": "09:00",
    "end": "17:00",
}
NOTIFICATION_TEMPLATES = [
    ("created", "Ticket {{ ticket.id }} created: {{ ticket.title }}", "Hello {{ user.name }}, ticket {{ ticket.id }} has been created."),
    ("assigned", "Ticket {{ ticket.id }} assigned", "Ticket {{ ticket.id }} has been assigned to the service team."),
    ("public_reply", "New reply on ticket {{ ticket.id }}", "There is a new public reply on ticket {{ ticket.id }}."),
    ("solved", "Ticket {{ ticket.id }} solved", "Ticket {{ ticket.id }} has been solved."),
    ("sla_breach", "SLA target breached for ticket {{ ticket.id }}", "An SLA target has been breached for ticket {{ ticket.id }}."),
]
ALL_ROLES = ["Administrator", "Technician", "Requester"]
HELPDESK_ROLES = ["Administrator", "Technician"]
PORTAL_ITIL_CLASSES = {"INCIDENT", "REQUEST", "PROBLEM", "DEMAND"}
PORTAL_EDITABLE_FIELDS = {"summary", "details", "attachments", "priority"}
SERVER_DERIVED_FIELDS = {"user", "organisation"}
ADMIN_TECHNICIAN_FIELDS = {
    "priority", "team", "agent", "source", "asset", "sla", "due_date", "start_date",
    "followup_date", "time_estimate", "tags", "cc", "parent_ticket", "related_tickets", "flag",
    "urgency", "impact", "category",
}


async def seed_entity_defaults(db: AsyncSession, entity: Entity) -> None:
    team_name = f"{entity.name} Service Desk"
    team = await db.scalar(select(Group).where(Group.entity_id == entity.id, Group.name == team_name))
    if team is None:
        team = Group(name=team_name, entity_id=entity.id)
        db.add(team)
        await db.flush()

    calendar_name = f"{entity.name} Business Hours"
    calendar = await db.scalar(select(WorkdayCalendar).where(WorkdayCalendar.name == calendar_name))
    if calendar is None:
        calendar = WorkdayCalendar(
            name=calendar_name,
            timezone="Asia/Kolkata",
            is_24_7=False,
            workdays=[1, 2, 3, 4, 5],
            start_time="09:00",
            end_time="17:00",
            breaks=[{"name": "Lunch", "start": "13:00", "end": "14:00"}],
            holidays=[],
            entity_id=entity.id,
            is_active=True,
        )
        db.add(calendar)
        await db.flush()

    default_priorities_config = {
        f"P{p}": {
            "response_mins": tto,
            "resolution_mins": ttr,
            "ola_mins": max(1, int(ttr * 0.6)),
        }
        for p, (tto, ttr) in SLA_TARGETS.items()
        if p <= 4
    }
    for priority, (tto_minutes, ttr_minutes) in SLA_TARGETS.items():
        name = f"{entity.name} Priority {priority} SLA"
        existing = await db.scalar(select(SLA).where(SLA.entity_id == entity.id, SLA.name == name))
        tier_key = f"P{min(priority, 4)}"
        row_config = {
            **default_priorities_config,
            tier_key: {
                "response_mins": tto_minutes,
                "resolution_mins": ttr_minutes,
                "ola_mins": max(1, int(ttr_minutes * 0.6)),
            },
        }
        if existing is None:
            db.add(
                SLA(
                    name=name,
                    entity_id=entity.id,
                    tto_minutes=tto_minutes,
                    ttr_minutes=ttr_minutes,
                    priorities_config=row_config,
                    is_default=(priority == 3),
                    calendar_id=calendar.id,
                    calendar=BUSINESS_HOURS,
                )
            )
        elif not existing.priorities_config:
            existing.priorities_config = row_config

    standard_breach_codes = [
        ("VENDOR_DELAY", "Vendor Delay", "3rd party hardware supplier or vendor delayed shipment/support."),
        ("USER_DELAY", "User Awaiting Response", "User/Requester did not provide necessary information in time."),
        ("PARTS_AWAITING", "Parts Awaiting", "Required replacement hardware or spare parts currently unavailable."),
        ("COMPLEXITY_ESCALATION", "Complexity Escalation", "Issue root cause investigation required multi-team escalation."),
        ("RESOURCE_CONSTRAINTS", "Capacity / Staffing Surge", "Incident volume surge exceeded operational capacity."),
    ]
    for b_code, b_label, b_desc in standard_breach_codes:
        existing_bc = await db.scalar(select(SLABreachCode).where(SLABreachCode.code == b_code))
        if existing_bc is None:
            db.add(SLABreachCode(code=b_code, label=b_label, description=b_desc, is_active=True))

    existing_pm = await db.scalar(select(PriorityMatrix).where(PriorityMatrix.entity_id == entity.id))
    if existing_pm is None:
        default_matrix = [
            [1, 1, 2, 2, 3],
            [1, 2, 2, 3, 3],
            [2, 2, 3, 3, 4],
            [2, 3, 3, 4, 5],
            [3, 3, 4, 5, 5],
        ]
        db.add(PriorityMatrix(entity_id=entity.id, matrix=default_matrix, is_active=True))

    for event, subject, body in NOTIFICATION_TEMPLATES:
        existing = await db.scalar(
            select(NotificationTemplate).where(
                NotificationTemplate.entity_id == entity.id,
                NotificationTemplate.event == event,
            )
        )
        if existing is None:
            db.add(
                NotificationTemplate(
                    entity_id=entity.id,
                    event=event,
                    subject=subject,
                    body_jinja=body,
                )
            )

    for cat_name in ["Hardware", "Software", "Network", "General Inquiry"]:
        cat = await db.scalar(select(Category).where(Category.entity_id == entity.id, Category.name == cat_name))
        if cat is None:
            db.add(Category(name=cat_name, entity_id=entity.id, level=1))

    rule_name = f"{entity.name} Priority 1 Default Team"
    rule = await db.scalar(
        select(BusinessRule).where(BusinessRule.entity_id == entity.id, BusinessRule.name == rule_name)
    )
    if rule is None:
        db.add(
            BusinessRule(
                entity_id=entity.id,
                name=rule_name,
                trigger="ON_CREATE",
                conditions={"field": "priority", "op": "eq", "value": 1},
                actions={"set_team": team.id},
                order=0,
            )
        )

    source = await db.scalar(select(FieldDefinition).where(FieldDefinition.key == "source"))
    if source is not None and not (source.options or {}).get("choices"):
        source.options = {"choices": ["PORTAL", "EMAIL", "PHONE", "API", "RECURRING"]}


async def seed_profile_rights(profiles: dict[str, Profile]) -> list[str]:
    required_rights = {
        "Requester": {"ticket:own_only": True},
        "Technician": {
            "ticket:view_queue": True,
            "ticket:claim": True,
            "ticket:bulk_edit": True,
            "ticket:self_claim": False,
            "ticket:view_unassigned": False,
        },
        "Administrator": {
            "ticket:view_all": True,
            "ticket:claim": True,
            "ticket:bulk_edit": True,
            "ticket:assign_any": True,
            "ticket:self_claim": True,
            "ticket:view_unassigned": True,
        },
    }
    changed = []
    for name, rights_to_add in required_rights.items():
        profile = profiles[name]
        rights = dict(profile.rights or {})
        missing = {key: value for key, value in rights_to_add.items() if key not in rights}
        if missing:
            rights.update(missing)
            profile.rights = rights
            changed.append(f"{name}: {', '.join(sorted(missing))}")
    return changed


BASE_FIELD_DEFINITIONS = [
    ("summary", "Summary", "text"),
    ("details", "Details", "textarea"),
    ("user", "User", "user"),
    ("organisation", "Organisation", "text"),
    ("category", "Category", "category"),
    ("urgency", "Urgency", "number"),
    ("impact", "Impact", "number"),
    ("priority", "Priority", "number"),
    ("team", "Team", "team"),
    ("agent", "Agent", "agent"),
    ("source", "Source", "select"),
    ("asset", "Asset", "asset"),
    ("sla", "SLA", "number"),
    ("due_date", "Due date", "datetime"),
    ("start_date", "Start date", "datetime"),
    ("followup_date", "Follow-up date", "datetime"),
    ("time_estimate", "Time estimate", "number"),
    ("tags", "Tags", "multiselect"),
    ("cc", "CC", "multiselect"),
    ("parent_ticket", "Parent ticket", "number"),
    ("related_tickets", "Related tickets", "multiselect"),
    ("flag", "Flag", "checkbox"),
    ("attachments", "Attachments", "text"),
]

BASE_TYPE_FIELDS = {
    "Incident": ["summary", "details", "user", "organisation", "category", "urgency", "impact", "priority", "team", "agent", "source", "asset", "sla", "due_date", "start_date", "followup_date", "time_estimate", "tags", "cc", "parent_ticket", "related_tickets", "flag", "attachments"],
    "Service Request": ["summary", "details", "user", "organisation", "category", "urgency", "impact", "priority", "team", "agent", "source", "asset", "sla", "due_date", "start_date", "followup_date", "time_estimate", "tags", "cc", "parent_ticket", "related_tickets", "flag", "attachments"],
    "Problem": ["summary", "details", "user", "organisation", "category", "urgency", "impact", "priority", "team", "agent", "source", "asset", "sla", "due_date", "start_date", "followup_date", "tags", "related_tickets", "flag", "attachments"],
    "Demand Request": ["summary", "details", "user", "organisation", "category", "urgency", "impact", "priority", "team", "agent", "source", "asset", "sla", "due_date", "start_date", "followup_date", "time_estimate", "tags", "cc", "parent_ticket", "related_tickets", "flag", "attachments"],
    "Change": ["summary", "details", "user", "organisation", "category", "urgency", "impact", "priority", "team", "agent", "source", "asset", "sla", "due_date", "start_date", "followup_date", "time_estimate", "tags", "cc", "parent_ticket", "related_tickets", "flag", "attachments"],
}


async def seed_initial_ticket_types_and_fields(db: AsyncSession, entity: Entity) -> None:
    field_map: dict[str, FieldDefinition] = {}
    for key, label, ftype in BASE_FIELD_DEFINITIONS:
        field = await db.scalar(select(FieldDefinition).where(FieldDefinition.key == key))
        if field is None:
            field = FieldDefinition(
                key=key,
                label=label,
                type=ftype,
                options={"widget": "attachments"} if key == "attachments" else {},
                is_system=True,
            )
            db.add(field)
            await db.flush()
        field_map[key] = field

    for name, itil_class, color in [
        ("Incident", "INCIDENT", "#4f46e5"),
        ("Service Request", "REQUEST", "#0f766e"),
        ("Problem", "PROBLEM", "#b45309"),
        ("Demand Request", "DEMAND", "#0284c7"),
        ("Change", "CHANGE", "#7c3aed"),
    ]:
        ttype = await db.scalar(select(TicketTypeDefinition).where(TicketTypeDefinition.name == name))
        if ttype is None:
            ttype = TicketTypeDefinition(
                name=name,
                itil_class=itil_class,
                default_priority=3,
                icon="ticket",
                color=color,
                is_active=True,
                entity_id=entity.id,
            )
            db.add(ttype)
            await db.flush()

        keys = BASE_TYPE_FIELDS.get(name, [])
        portal_fields = PORTAL_EDITABLE_FIELDS if itil_class in PORTAL_ITIL_CLASSES else set()
        for pos, key in enumerate(keys, start=1):
            fdef = field_map.get(key)
            if not fdef:
                continue
            mapping = await db.get(TicketTypeField, (ttype.id, fdef.id))
            if mapping is None:
                db.add(
                    TicketTypeField(
                        ticket_type_id=ttype.id,
                        field_definition_id=fdef.id,
                        order=pos,
                        page="details",
                        required=key in {"summary", "details", "user"},
                        visible_to_roles=ALL_ROLES if key in portal_fields else HELPDESK_ROLES,
                        editable_by_roles=ALL_ROLES if key in portal_fields else HELPDESK_ROLES,
                        show_on_portal=key in portal_fields,
                    )
                )
    await db.flush()


async def seed_ticket_type_field_defaults(db: AsyncSession) -> list[str]:
    changed: list[str] = []
    field_map = {
        f.key: f
        for f in (await db.scalars(select(FieldDefinition))).all()
    }
    for key, label, ftype in BASE_FIELD_DEFINITIONS:
        if key not in field_map:
            created_field = FieldDefinition(
                key=key,
                label=label,
                type=ftype,
                options={"widget": "attachments"} if key == "attachments" else {},
                is_system=True,
            )
            db.add(created_field)
            await db.flush()
            field_map[key] = created_field

    attachments = field_map["attachments"]

    demand_type = await db.scalar(select(TicketTypeDefinition).where(TicketTypeDefinition.name == "Demand Request"))
    if demand_type is None:
        demand_type = TicketTypeDefinition(
            name="Demand Request",
            itil_class="DEMAND",
            default_priority=3,
            icon="ticket",
            color="#0284c7",
            is_active=True,
            entity_id=None,
        )
        db.add(demand_type)
        await db.flush()
        for pos, key in enumerate(BASE_TYPE_FIELDS.get("Demand Request", []), start=1):
            fdef = field_map.get(key)
            if not fdef:
                continue
            db.add(
                TicketTypeField(
                    ticket_type_id=demand_type.id,
                    field_definition_id=fdef.id,
                    order=pos,
                    page="details",
                    required=key in {"summary", "details", "user"},
                    visible_to_roles=ALL_ROLES if key in PORTAL_EDITABLE_FIELDS else HELPDESK_ROLES,
                    editable_by_roles=ALL_ROLES if key in PORTAL_EDITABLE_FIELDS else HELPDESK_ROLES,
                    show_on_portal=key in PORTAL_EDITABLE_FIELDS,
                )
            )
        changed.append("Demand Request (added)")

    ticket_types = list(
        (
            await db.scalars(
                select(TicketTypeDefinition).where(
                    TicketTypeDefinition.is_active.is_(True),
                    TicketTypeDefinition.itil_class.in_(tuple(PORTAL_ITIL_CLASSES)),
                )
            )
        ).all()
    )
    for ticket_type in ticket_types:
        mapping = await db.get(TicketTypeField, (ticket_type.id, attachments.id))
        if mapping is None:
            db.add(
                TicketTypeField(
                    ticket_type_id=ticket_type.id,
                    field_definition_id=attachments.id,
                    order=1000,
                    page="details",
                    required=False,
                    visible_to_roles=ALL_ROLES,
                    editable_by_roles=ALL_ROLES,
                    show_on_portal=True,
                )
            )
            changed.append(f"{ticket_type.name}.attachments (added)")

    rows = (
        await db.execute(
            select(TicketTypeDefinition, TicketTypeField, FieldDefinition)
            .join(TicketTypeField, TicketTypeField.ticket_type_id == TicketTypeDefinition.id)
            .join(FieldDefinition, FieldDefinition.id == TicketTypeField.field_definition_id)
            .where(TicketTypeDefinition.is_active.is_(True))
        )
    ).all()
    migration_default = (tuple(ALL_ROLES), tuple(HELPDESK_ROLES), True)
    helpdesk_only_default = (tuple(HELPDESK_ROLES), tuple(HELPDESK_ROLES), False)
    previously_seeded_defaults = {
        "summary": (tuple(ALL_ROLES), tuple(ALL_ROLES), True),
        "details": (tuple(ALL_ROLES), tuple(ALL_ROLES), True),
        "category": (tuple(ALL_ROLES), tuple(ALL_ROLES), True),
        "urgency": (tuple(ALL_ROLES), tuple(ALL_ROLES), True),
        "impact": (tuple(ALL_ROLES), tuple(ALL_ROLES), True),
        "priority": (tuple(ALL_ROLES), tuple(HELPDESK_ROLES), False),
        "user": (tuple(HELPDESK_ROLES), tuple(HELPDESK_ROLES), False),
        "organisation": (tuple(HELPDESK_ROLES), tuple(HELPDESK_ROLES), False),
    }
    for ticket_type, mapping, definition in rows:
        key = definition.key
        if key not in (PORTAL_EDITABLE_FIELDS | SERVER_DERIVED_FIELDS | ADMIN_TECHNICIAN_FIELDS):
            continue
        portal_fields = PORTAL_EDITABLE_FIELDS if ticket_type.itil_class in PORTAL_ITIL_CLASSES else set()
        visible_to_roles = ALL_ROLES if key in portal_fields else HELPDESK_ROLES
        editable_by_roles = ALL_ROLES if key in portal_fields else HELPDESK_ROLES
        show_on_portal = key in portal_fields
        current = (
            tuple(mapping.visible_to_roles),
            tuple(mapping.editable_by_roles),
            mapping.show_on_portal,
        )
        target = (tuple(visible_to_roles), tuple(editable_by_roles), show_on_portal)
        if current == target:
            continue
        legacy_defaults = {migration_default, helpdesk_only_default}
        if key in previously_seeded_defaults:
            legacy_defaults.add(previously_seeded_defaults[key])
        if current not in legacy_defaults:
            continue
        mapping.visible_to_roles = visible_to_roles
        mapping.editable_by_roles = editable_by_roles
        mapping.show_on_portal = show_on_portal
        changed.append(f"{ticket_type.name}.{key}")
    return changed


def _configured_users(*, production: bool) -> list[tuple[str, str, str, str]]:
    if production:
        try:
            email = str(TypeAdapter(EmailStr).validate_python(os.environ["SEED_ADMIN_EMAIL"])).lower()
        except (KeyError, ValidationError) as exc:
            raise RuntimeError("SEED_ADMIN_EMAIL must be a valid administrator email") from exc
        name = os.environ.get("SEED_ADMIN_NAME", "").strip()
        password = os.environ.get("SEED_ADMIN_PASSWORD", "")
        if not name or len(name) > 160:
            raise RuntimeError("SEED_ADMIN_NAME must contain 1 to 160 characters")
        if len(password) < 16 or len(password.encode("utf-8")) > 72:
            raise RuntimeError("SEED_ADMIN_PASSWORD must contain at least 16 and at most 72 UTF-8 bytes")
        return [(email, name, "Administrator", password)]

    return [
        ("admin@svcinfosys.in", "SVC Administrator", "Administrator", os.environ["SEED_ADMIN_PASSWORD"]),
        ("aarav@svcinfosys.in", "Aarav Sharma", "Technician", os.environ["SEED_TECHNICIAN_PASSWORD"]),
        ("priya@svcinfosys.in", "Priya Nair", "Requester", os.environ["SEED_REQUESTER_PASSWORD"]),
    ]


async def seed(*, production: bool = False) -> None:
    users = _configured_users(production=production)
    from app.models import Base
    from app.core.db import engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with SessionLocal() as db:
        entity = await db.scalar(select(Entity).where(Entity.name == "SVC Infosystems"))
        if entity is None:
            entity = Entity(name="SVC Infosystems")
            db.add(entity)
            await db.flush()
        profiles: dict[str, Profile] = {}
        for name, interface, rights in [
            ("Requester", ProfileInterface.SELF_SERVICE.value, {"tickets:create": True, "tickets:read_own": True, "ticket:own_only": True}),
            ("Technician", ProfileInterface.HELPDESK.value, {"tickets:read": True, "tickets:update": True, "tickets:comment": True, "ticket:view_queue": True, "ticket:claim": True}),
            ("Administrator", ProfileInterface.HELPDESK.value, {"*": True, "ticket:view_all": True, "ticket:claim": True}),
        ]:
            profile = await db.scalar(select(Profile).where(Profile.name == name))
            if profile is None:
                profile = Profile(name=name, interface=interface, rights=rights)
                db.add(profile)
                await db.flush()
            profiles[name] = profile
        updated_profile_rights = await seed_profile_rights(profiles)
        await seed_initial_ticket_types_and_fields(db, entity)
        updated_form_fields = await seed_ticket_type_field_defaults(db)
        for email, name, profile_name, password in users:
            existing = await db.scalar(select(User).where(User.email == email))
            if existing is None:
                db.add(User(email=email, name=name, profile_id=profiles[profile_name].id, entity_id=entity.id, password_hash=hash_password(password)))
        await seed_entity_defaults(db, entity)
        service_desk = await db.scalar(
            select(Group).where(
                Group.entity_id == entity.id,
                Group.name == f"{entity.name} Service Desk",
            )
        )
        if not production:
            technicians = await db.scalars(
                select(User).where(
                    User.entity_id == entity.id,
                    User.profile_id == profiles["Technician"].id,
                    User.is_active.is_(True),
                )
            )
            if service_desk is not None:
                for technician in technicians:
                    membership = await db.get(GroupMember, (service_desk.id, technician.id))
                    if membership is None:
                        db.add(GroupMember(group_id=service_desk.id, user_id=technician.id))
        await db.commit()
        if updated_profile_rights:
            print("Added seeded profile rights: " + "; ".join(updated_profile_rights))
        if updated_form_fields:
            print("Updated default form visibility: " + ", ".join(updated_form_fields))


if __name__ == "__main__":
    asyncio.run(seed(production="--production" in sys.argv[1:]))
