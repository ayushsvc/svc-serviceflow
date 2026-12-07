const ALLOWED_ALIGNMENTS = new Set(["left", "center", "right", "justify"]);
const ALLOWED_LIST_STYLES = new Set([
  "disc",
  "circle",
  "square",
  "decimal",
  "lower-alpha",
  "upper-alpha",
  "lower-roman",
  "upper-roman",
]);
const ALIGNABLE_TAGS = new Set(["P", "H1", "H2", "H3", "H4", "LI", "BLOCKQUOTE", "TH", "TD"]);
const TEXT_ALIGN_RE = /text-align\s*:\s*(left|center|right|justify)\b/i;
const LIST_STYLE_RE = /list-style-type\s*:\s*(disc|circle|square|decimal|lower-alpha|upper-alpha|lower-roman|upper-roman)\b/i;

function extractStyleProp(node: Element, pattern: RegExp): string | null {
  const raw = node.getAttribute("style");
  if (!raw) return null;
  const match = pattern.exec(raw);
  return match ? match[1].toLowerCase() : null;
}

function isSafeImageSrc(src: string): boolean {
  const trimmed = src.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith("/api/v1/") && !trimmed.startsWith("//")) return true;
  if (trimmed.startsWith("blob:")) return true;
  return /^https?:\/\//i.test(trimmed);
}

export function sanitizedEditorHTML(value: string): string {
  if (!value) return "";
  const parsed = new DOMParser().parseFromString(value, "text/html");
  const allowedTags = new Set([
    "P", "BR", "STRONG", "B", "EM", "I", "U", "S", "STRIKE", "DEL",
    "H1", "H2", "H3", "H4", "UL", "OL", "LI", "BLOCKQUOTE",
    "PRE", "CODE", "HR", "TABLE", "THEAD", "TBODY", "TR", "TH", "TD",
    "IMG", "A",
  ]);
  const suppressedTags = new Set(["SCRIPT", "STYLE", "SVG", "IFRAME", "OBJECT", "TEMPLATE", "EMBED", "NOSCRIPT"]);

  function copyNode(node: Node, parent: Node): void {
    if (node.nodeType === Node.TEXT_NODE) {
      parent.appendChild(document.createTextNode(node.textContent ?? ""));
      return;
    }
    if (!(node instanceof Element)) return;
    if (suppressedTags.has(node.tagName)) return;

    if (node.tagName === "DIV") {
      const paragraph = document.createElement("p");
      const align = extractStyleProp(node, TEXT_ALIGN_RE);
      if (align && ALLOWED_ALIGNMENTS.has(align)) {
        paragraph.style.textAlign = align;
      }
      parent.appendChild(paragraph);
      node.childNodes.forEach((child) => copyNode(child, paragraph));
      return;
    }

    if (node.tagName === "SPAN") {
      const style = node.getAttribute("style")?.toLowerCase() ?? "";
      const isBold = /font-weight:\s*(bold|[6-9]00)/.test(style);
      const isItalic = /font-style:\s*italic/.test(style);
      let target: Node = parent;
      if (isBold) {
        const strong = document.createElement("strong");
        target.appendChild(strong);
        target = strong;
      }
      if (isItalic) {
        const em = document.createElement("em");
        target.appendChild(em);
        target = em;
      }
      node.childNodes.forEach((child) => copyNode(child, target));
      return;
    }

    if (!allowedTags.has(node.tagName)) {
      node.childNodes.forEach((child) => copyNode(child, parent));
      return;
    }

    if (node.tagName === "IMG") {
      const src = node.getAttribute("src") ?? "";
      if (!isSafeImageSrc(src)) return;
      const img = document.createElement("img");
      img.setAttribute("src", src.trim());
      const alt = node.getAttribute("alt");
      if (alt) img.setAttribute("alt", alt);
      parent.appendChild(img);
      return;
    }

    const safeElement = document.createElement(node.tagName.toLowerCase());
    if (node.tagName === "A") {
      const href = node.getAttribute("href")?.trim() ?? "";
      if (/^(https?:|mailto:)/i.test(href)) {
        safeElement.setAttribute("href", href);
        safeElement.setAttribute("rel", "nofollow noopener");
      }
    }
    if (ALIGNABLE_TAGS.has(node.tagName)) {
      const align = extractStyleProp(node, TEXT_ALIGN_RE);
      if (align && ALLOWED_ALIGNMENTS.has(align)) {
        safeElement.style.textAlign = align;
      }
    }
    if (node.tagName === "UL" || node.tagName === "OL") {
      const listStyle = extractStyleProp(node, LIST_STYLE_RE);
      if (listStyle && ALLOWED_LIST_STYLES.has(listStyle)) {
        safeElement.style.listStyleType = listStyle;
      }
      const listType = node.getAttribute("type")?.trim() ?? "";
      if (["1", "a", "A", "i", "I"].includes(listType)) {
        safeElement.setAttribute("type", listType);
      }
    }
    if (node.tagName === "TH" || node.tagName === "TD") {
      const colspan = Number(node.getAttribute("colspan"));
      if (Number.isInteger(colspan) && colspan >= 1 && colspan <= 20) {
        safeElement.setAttribute("colspan", String(colspan));
      }
      const rowspan = Number(node.getAttribute("rowspan"));
      if (Number.isInteger(rowspan) && rowspan >= 1 && rowspan <= 20) {
        safeElement.setAttribute("rowspan", String(rowspan));
      }
    }
    if (node.tagName === "CODE") {
      const langClass = (node.getAttribute("class") ?? "").split(/\s+/).find((c) => /^language-[a-z0-9_-]{1,24}$/i.test(c));
      if (langClass) safeElement.setAttribute("class", langClass);
    }

    parent.appendChild(safeElement);
    node.childNodes.forEach((child) => copyNode(child, safeElement));
  }

  const output = document.createElement("div");
  parsed.body.childNodes.forEach((node) => copyNode(node, output));
  return output.innerHTML;
}

const ENTITY_MAP: Record<string, string> = {
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  "#39": "'",
  apos: "'",
  nbsp: " ",
};

/**
 * Strip rich-text HTML markup and normalize whitespace for list/calendar plain-text snippets.
 */
export function htmlToPlainText(value: string): string {
  if (!value) return "";
  if (typeof DOMParser !== "undefined") {
    const parsed = new DOMParser().parseFromString(value, "text/html");
    return (parsed.body.textContent ?? "").replace(/\s+/g, " ").trim();
  }
  return value
    .replace(/<\s*(br|\/p|\/div|\/li)\s*\/?>/gi, " ")
    .replace(/<[^>]*>/g, "")
    .replace(/&(amp|lt|gt|quot|#39|apos|nbsp);/gi, (match, key: string) => ENTITY_MAP[key.toLowerCase()] ?? match)
    .replace(/\s+/g, " ")
    .trim();
}
