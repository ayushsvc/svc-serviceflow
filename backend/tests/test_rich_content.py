import pytest

from app.services.content import rich_text_to_plain, sanitize_rich_text
from test_release1_part2 import PNG, attachments_http, new_ticket, upload  # noqa: F401


def test_sanitize_preserves_rich_formatting_structures() -> None:
    raw = (
        '<h2 style="text-align: center; color: red;">Heading</h2>'
        '<p style="text-align: right;">Aligned <strong>bold</strong> and <s>strike</s></p>'
        '<ul style="list-style-type: square;"><li>Item 1</li></ul>'
        '<ol style="list-style-type: lower-alpha;"><li>Alpha</li></ol>'
        '<blockquote><p>Quoted text</p></blockquote>'
        '<hr>'
        '<pre><code class="language-python">print("ok")</code></pre>'
        '<table><thead><tr><th colspan="2">Summary</th></tr></thead>'
        '<tbody><tr><td>A</td><td>B</td></tr></tbody></table>'
        '<img src="/api/v1/tickets/10/documents/5/preview" alt="Shot" onerror="alert(1)">'
    )
    cleaned = sanitize_rich_text(raw)
    assert '<h2 style="text-align: center">Heading</h2>' in cleaned
    assert '<p style="text-align: right">Aligned <strong>bold</strong> and <s>strike</s></p>' in cleaned
    assert '<ul style="list-style-type: square"><li>Item 1</li></ul>' in cleaned
    assert '<ol style="list-style-type: lower-alpha"><li>Alpha</li></ol>' in cleaned
    assert "<blockquote><p>Quoted text</p></blockquote>" in cleaned
    assert "<hr>" in cleaned
    assert '<pre><code class="language-python">print(&quot;ok&quot;)</code></pre>' in cleaned
    assert '<th colspan="2">Summary</th>' in cleaned
    assert '<img src="/api/v1/tickets/10/documents/5/preview" alt="Shot">' in cleaned
    assert "color: red" not in cleaned
    assert "onerror" not in cleaned
    assert "</hr>" not in cleaned
    assert "</img>" not in cleaned


def test_sanitize_blocks_xss_and_unsafe_image_schemes() -> None:
    raw = (
        '<script>alert(1)</script>'
        '<iframe src="https://evil.test"></iframe>'
        '<p onclick="alert(1)">Hello <a href="javascript:alert(1)">bad</a></p>'
        '<img src="javascript:alert(1)" alt="bad">'
        '<img src="data:image/svg+xml,<svg></svg>">'
    )
    cleaned = sanitize_rich_text(raw)
    assert "script" not in cleaned.lower()
    assert "iframe" not in cleaned.lower()
    assert "onclick" not in cleaned.lower()
    assert "javascript:" not in cleaned.lower()
    assert "<img" not in cleaned
    assert "<p>Hello <a>bad</a></p>" == cleaned


def test_plain_text_extracts_table_and_heading_boundaries() -> None:
    html = "<h1>Title</h1><table><tr><td>Cell 1</td><td>Cell 2</td></tr></table>"
    assert rich_text_to_plain(html) == "Title Cell 1 Cell 2"


@pytest.mark.docker_integration
@pytest.mark.asyncio
async def test_requester_can_finalize_initial_description_with_inline_image(attachments_http) -> None:
    ticket_id = await new_ticket(attachments_http)
    img_res = await upload(attachments_http, ticket_id, "screenshot.png", PNG, user="A_requester", mime="image/png")
    assert img_res.status_code == 201
    doc_id = img_res.json()["id"]

    attachments_http["state"]["user"] = attachments_http["users"]["A_requester"]
    raw_html = (
        f'<p>Laptop fails on <strong>boot</strong> after BIOS update</p>'
        f'<img src="/api/v1/tickets/{ticket_id}/documents/{doc_id}/preview" alt="screenshot.png" onerror="alert(1)">'
        f'<script>alert(1)</script>'
    )
    res = await attachments_http["client"].post(
        f"/api/v1/tickets/{ticket_id}/initial-description",
        json={"description": raw_html},
    )
    assert res.status_code == 200
    body = res.json()
    assert f'/api/v1/tickets/{ticket_id}/documents/{doc_id}/preview' in body["description"]
    assert "<script" not in body["description"].lower()
    assert "onerror" not in body["description"].lower()
    assert body["custom_fields"]["details"] == body["description"]


@pytest.mark.docker_integration
@pytest.mark.asyncio
async def test_initial_description_rejects_short_text_and_locks_after_followup(attachments_http) -> None:
    ticket_id = await new_ticket(attachments_http)
    attachments_http["state"]["user"] = attachments_http["users"]["A_requester"]

    too_short = await attachments_http["client"].post(
        f"/api/v1/tickets/{ticket_id}/initial-description",
        json={"description": "<p>Short</p>"},
    )
    assert too_short.status_code == 422

    # Once a reply exists, requester cannot modify initial description retroactively
    attachments_http["state"]["user"] = attachments_http["users"]["A_staff"]
    reply = await attachments_http["client"].post(
        f"/api/v1/tickets/{ticket_id}/followups",
        json={"body": "Investigating this issue now."},
    )
    assert reply.status_code == 201

    attachments_http["state"]["user"] = attachments_http["users"]["A_requester"]
    locked = await attachments_http["client"].post(
        f"/api/v1/tickets/{ticket_id}/initial-description",
        json={"description": "<p>Updated description after reply exists</p>"},
    )
    assert locked.status_code == 409

    # Cross-tenant user cannot touch ticket
    attachments_http["state"]["user"] = attachments_http["users"]["B_requester"]
    cross_tenant = await attachments_http["client"].post(
        f"/api/v1/tickets/{ticket_id}/initial-description",
        json={"description": "<p>Cross tenant attempt with enough text</p>"},
    )
    assert cross_tenant.status_code == 404
