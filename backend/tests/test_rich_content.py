from app.services.content import rich_text_to_plain, sanitize_rich_text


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
