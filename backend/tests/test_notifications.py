from app.models import TicketFollowup, TicketTask
from tests.test_release1_part4 import act_as, make, part4  # noqa: F401


async def _reply(ctx, ticket_id: int, author: str, body: str, private: bool = False) -> None:
    ctx["db"].add(TicketFollowup(ticket_id=ticket_id, author_id=ctx["users"][author].id, body=body, is_private=private))
    await ctx["db"].flush()


async def test_notifications_show_others_replies_on_my_tickets(part4):
    ticket_id = await make(part4, status="ASSIGNED", assignee="A_tech")
    await _reply(part4, ticket_id, "A_tech", "Public reply from tech")
    await _reply(part4, ticket_id, "A_tech", "Internal change note", private=True)
    await _reply(part4, ticket_id, "A_requester", "My own reply")

    act_as(part4, "A_requester")
    items = (await part4["client"].get("/api/v1/notifications")).json()
    assert [item["summary"] for item in items] == ["Public reply from tech"]
    assert items[0]["ticket_id"] == ticket_id and items[0]["actor_name"] == "Name A_tech"

    act_as(part4, "A_tech")
    items = (await part4["client"].get("/api/v1/notifications")).json()
    assert {item["summary"] for item in items} == {"My own reply"}


async def test_notifications_staff_see_internal_and_other_entities_never(part4):
    ticket_id = await make(part4, status="ASSIGNED", assignee="A_tech")
    await _reply(part4, ticket_id, "A_admin", "Internal from admin", private=True)
    foreign = await make(part4, entity="B", status="ASSIGNED", assignee="B_tech")
    await _reply(part4, foreign, "B_admin", "Foreign reply")

    act_as(part4, "A_tech")
    items = (await part4["client"].get("/api/v1/notifications")).json()
    assert [item["summary"] for item in items] == ["Internal from admin"]
    assert items[0]["kind"] == "internal"

    act_as(part4, "A_requester")
    assert (await part4["client"].get("/api/v1/notifications")).json() == []
    act_as(part4, "B_requester")
    assert [item["summary"] for item in (await part4["client"].get("/api/v1/notifications")).json()] == ["Foreign reply"]


async def test_requester_notifications_exclude_private_tasks_other_entities_and_own_actions(part4):
    ticket_id = await make(part4, status="ASSIGNED", assignee="A_tech")
    await _reply(part4, ticket_id, "A_tech", "Visible public reply")
    await _reply(part4, ticket_id, "A_tech", "Private staff-only followup secret", private=True)
    await _reply(part4, ticket_id, "A_requester", "Requester own action secret")
    part4["db"].add(
        TicketTask(
            ticket_id=ticket_id,
            assignee_id=part4["users"]["A_tech"].id,
            body="Staff-only task secret",
        )
    )
    foreign_ticket = await make(part4, entity="B", status="ASSIGNED", assignee="B_tech")
    await _reply(part4, foreign_ticket, "B_tech", "Other entity secret")
    await part4["db"].flush()

    act_as(part4, "A_requester")
    response = await part4["client"].get("/api/v1/notifications")

    assert response.status_code == 200
    items = response.json()
    assert [item["summary"] for item in items] == ["Visible public reply"]
    assert items[0]["ticket_id"] == ticket_id
    assert not any(
        secret in response.text
        for secret in (
            "Private staff-only followup secret",
            "Staff-only task secret",
            "Requester own action secret",
            "Other entity secret",
        )
    )


async def test_notifications_reach_all_associated_users_excluding_uninvolved_admins(part4, monkeypatch):
    from app.models import Group, GroupMember, TicketActor

    monkeypatch.setattr("app.api.tickets.send_ticket_notification.delay", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.api.tickets.send_associated_notifications.delay", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.services.bulk_tickets.send_ticket_notification.delay", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.services.bulk_tickets.send_user_ticket_notification.delay", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.services.bulk_tickets.send_associated_notifications.delay", lambda *args, **kwargs: None)

    db = part4["db"]
    entity = part4["entities"]["A"]
    users = part4["users"]

    team = Group(name="CAB Team Notify", entity_id=entity.id)
    db.add(team)
    await db.flush()
    db.add(GroupMember(group_id=team.id, user_id=users["A_tech"].id))
    await db.flush()

    # Admin creates a ticket routed to team with requester=A_requester; A_tech is in team, A_admin is NOT in team/actor/assignee
    act_as(part4, "A_admin")
    created = await part4["client"].post(
        "/api/v1/tickets",
        json={
            "title": "Database cluster maintenance",
            "description": "<p>Scheduled maintenance RFC</p>",
            "type": "CHANGE",
            "requester_id": users["A_requester"].id,
            "team_id": team.id,
            "priority": 2,
        },
    )
    assert created.status_code == 201, created.text
    ticket_id = created.json()["id"]

    # Update priority as A_tech, then reply
    act_as(part4, "A_tech")
    upd = await part4["client"].patch(f"/api/v1/tickets/{ticket_id}", json={"priority": 1})
    assert upd.status_code == 200, upd.text
    rep = await part4["client"].post(
        f"/api/v1/tickets/{ticket_id}/followups",
        json={"body": "Maintenance window confirmed", "is_private": False},
    )
    assert rep.status_code == 201, rep.text

    # Requester receives creation (from A_admin), status update & reply (from A_tech)
    act_as(part4, "A_requester")
    req_notifs = (await part4["client"].get("/api/v1/notifications")).json()
    req_tickets = {item["ticket_id"] for item in req_notifs}
    assert ticket_id in req_tickets
    assert any("Maintenance window confirmed" in item["summary"] for item in req_notifs)
    assert any(item["kind"] != "reply" for item in req_notifs)

    # Team member (A_tech) receives creation notification (from A_admin)
    act_as(part4, "A_tech")
    tech_notifs = (await part4["client"].get("/api/v1/notifications")).json()
    assert any(item["ticket_id"] == ticket_id and item["actor_name"] == "Name A_admin" for item in tech_notifs)

    # Now requester replies -> uninvolved A_admin must NOT receive notification if not requester/assignee/team/actor
    act_as(part4, "A_requester")
    req_rep = await part4["client"].post(
        f"/api/v1/tickets/{ticket_id}/followups",
        json={"body": "Approved from business owner", "is_private": False},
    )
    assert req_rep.status_code == 201, req_rep.text

    act_as(part4, "A_admin")
    admin_notifs_before = (await part4["client"].get("/api/v1/notifications")).json()
    assert not any(
        item["ticket_id"] == ticket_id and "Approved from business owner" in item["summary"]
        for item in admin_notifs_before
    )

    # Explicitly add A_admin as an OBSERVER actor -> now A_admin DOES receive subsequent notifications
    db.add(TicketActor(ticket_id=ticket_id, actor_type="USER", actor_id=users["A_admin"].id, role="OBSERVER"))
    await db.flush()

    act_as(part4, "A_requester")
    req_rep2 = await part4["client"].post(
        f"/api/v1/tickets/{ticket_id}/followups",
        json={"body": "Update for observer admin", "is_private": False},
    )
    assert req_rep2.status_code == 201, req_rep2.text

    act_as(part4, "A_admin")
    admin_notifs_after = (await part4["client"].get("/api/v1/notifications")).json()
    assert any(
        item["ticket_id"] == ticket_id and "Update for observer admin" in item["summary"]
        for item in admin_notifs_after
    )


async def test_notifications_strip_rich_html_and_label_image_only_replies(part4):
    ticket_id = await make(part4, status="ASSIGNED", assignee="A_tech")
    long_html = "<p><strong>Important:</strong> " + ("review details " * 20) + "</p>"
    await _reply(part4, ticket_id, "A_tech", long_html)
    await _reply(part4, ticket_id, "A_tech", '<p><img src="/api/v1/tickets/1/documents/2/preview" alt="shot"></p>')

    act_as(part4, "A_requester")
    items = (await part4["client"].get("/api/v1/notifications")).json()
    summaries = [item["summary"] for item in items]
    assert all("<" not in s and ">" not in s for s in summaries)
    assert any(s.startswith("Important: review details") for s in summaries)
    assert "Embedded image" in summaries
