import re
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlsplit


MIN_DESCRIPTION_TEXT_LENGTH = 10
_TEXT_ALIGN_RE = re.compile(r"text-align\s*:\s*(left|center|right|justify)\b", re.IGNORECASE)
_LIST_STYLE_RE = re.compile(
    r"list-style-type\s*:\s*(disc|circle|square|decimal|lower-alpha|upper-alpha|lower-roman|upper-roman)\b",
    re.IGNORECASE,
)
_CODE_LANG_RE = re.compile(r"^language-[a-z0-9_-]{1,24}$", re.IGNORECASE)


def _is_safe_img_src(src: str) -> bool:
    trimmed = src.strip()
    if not trimmed:
        return False
    if trimmed.startswith("/api/v1/") and not trimmed.startswith("//"):
        return True
    parsed = urlsplit(trimmed)
    return parsed.scheme.lower() in {"http", "https"}


class _SafeHTML(HTMLParser):
    allowed_tags = {
        "p", "br", "strong", "b", "em", "i", "u", "s", "strike", "del",
        "h1", "h2", "h3", "h4", "ul", "ol", "li", "blockquote",
        "pre", "code", "hr", "table", "thead", "tbody", "tr", "th", "td",
        "img", "a",
    }
    void_tags = {"br", "hr", "img"}
    alignable_tags = {"p", "h1", "h2", "h3", "h4", "li", "blockquote", "th", "td"}
    suppressed_tags = {"embed", "iframe", "math", "noscript", "object", "script", "style", "svg", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.output: list[str] = []
        self.suppressed: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.suppressed:
            if tag in self.suppressed_tags:
                self.suppressed.append(tag)
            return
        if tag in self.suppressed_tags:
            self.suppressed.append(tag)
            return
        if tag == "div":
            tag = "p"
        if tag not in self.allowed_tags:
            return
        if tag in {"br", "hr"}:
            self.output.append(f"<{tag}>")
            return
        attr_map = {key.lower(): value for key, value in attrs if key}
        if tag == "a":
            href = attr_map.get("href")
            parsed = urlsplit((href or "").strip())
            if href and parsed.scheme.lower() in {"http", "https", "mailto"}:
                self.output.append(f'<a href="{escape(href.strip(), quote=True)}" rel="nofollow noopener">')
                return
            self.output.append("<a>")
            return
        if tag == "img":
            src = attr_map.get("src") or ""
            if not _is_safe_img_src(src):
                return
            alt = attr_map.get("alt") or ""
            self.output.append(f'<img src="{escape(src.strip(), quote=True)}" alt="{escape(alt, quote=True)}">')
            return

        rendered_attrs: list[str] = []
        style_parts: list[str] = []
        raw_style = attr_map.get("style") or ""
        if tag in self.alignable_tags and raw_style:
            align_match = _TEXT_ALIGN_RE.search(raw_style)
            if align_match:
                style_parts.append(f"text-align: {align_match.group(1).lower()}")
        if tag in {"ul", "ol"}:
            if raw_style:
                list_match = _LIST_STYLE_RE.search(raw_style)
                if list_match:
                    style_parts.append(f"list-style-type: {list_match.group(1).lower()}")
            list_type = (attr_map.get("type") or "").strip()
            if list_type in {"1", "a", "A", "i", "I"}:
                rendered_attrs.append(f'type="{escape(list_type, quote=True)}"')
        if style_parts:
            rendered_attrs.append(f'style="{"; ".join(style_parts)}"')
        if tag in {"td", "th"}:
            for span_attr in ("colspan", "rowspan"):
                raw_span = attr_map.get(span_attr)
                if raw_span and raw_span.isdigit():
                    span_val = int(raw_span)
                    if 1 <= span_val <= 20:
                        rendered_attrs.append(f'{span_attr}="{span_val}"')
        if tag == "code":
            for cls in (attr_map.get("class") or "").split():
                if _CODE_LANG_RE.match(cls):
                    rendered_attrs.append(f'class="{escape(cls, quote=True)}"')
                    break

        attr_str = f" {' '.join(rendered_attrs)}" if rendered_attrs else ""
        self.output.append(f"<{tag}{attr_str}>")

    def handle_endtag(self, tag: str) -> None:
        if self.suppressed:
            if tag in self.suppressed:
                index = len(self.suppressed) - 1 - self.suppressed[::-1].index(tag)
                del self.suppressed[index:]
            return
        if tag == "div":
            tag = "p"
        if tag in self.allowed_tags and tag not in self.void_tags:
            self.output.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self.suppressed:
            self.output.append(escape(data))


def sanitize_rich_text(value: str) -> str:
    parser = _SafeHTML()
    parser.feed(value)
    parser.close()
    return "".join(parser.output)


class _PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "hr", "li", "p", "h1", "h2", "h3", "h4", "blockquote", "pre", "tr", "th", "td"}:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"li", "p", "h1", "h2", "h3", "h4", "blockquote", "pre", "tr", "th", "td"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def rich_text_to_plain(value: str) -> str:
    parser = _PlainText()
    parser.feed(value)
    parser.close()
    return " ".join("".join(parser.parts).split())


def sanitize_ticket_description(value: str) -> str:
    sanitized = sanitize_rich_text(value)
    plain_text = rich_text_to_plain(sanitized)
    if len(plain_text) < MIN_DESCRIPTION_TEXT_LENGTH:
        raise ValueError(
            f"Description must contain at least {MIN_DESCRIPTION_TEXT_LENGTH} characters of text."
        )
    return sanitized


POLITE_PHRASES = [
    r"\bthanks?\b",
    r"\bthank you\b",
    r"\ball (?:sorted|good|working|resolved|fixed)\b",
    r"\b(?:issue|it'?s?)\s+(?:is\s+)?(?:resolved|fixed|working)\b",
    r"\bworking now\b",
    r"\bappreciate (?:it|your help)\b",
    r"\bcheers\b",
    r"\bperfect\b",
    r"\bgreat\b",
    r"\bmuch appreciated\b",
    r"\bokay\b",
    r"\bok\b",
]


def is_polite_acknowledgment(value: str) -> bool:
    """Return True if message is a courteous closing/thank-you note rather than a new issue."""
    import re
    plain = rich_text_to_plain(value).strip().lower()
    if not plain or len(plain) > 150:
        return False
    # If the user is reporting it's still broken, NOT a polite acknowledgment
    if re.search(r"\b(?:not|still|doesn't|didn't|cannot|can't|broken|failed|error|wrong|reopen)\b", plain):
        return False
    return any(re.search(phrase, plain) for phrase in POLITE_PHRASES)
