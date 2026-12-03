export function sanitizedEditorHTML(value: string): string {
  if (!value) return "";
  const parsed = new DOMParser().parseFromString(value, "text/html");
  const allowedTags = new Set(["P", "BR", "STRONG", "B", "EM", "I", "U", "UL", "OL", "LI", "A"]);
  const suppressedTags = new Set(["SCRIPT", "STYLE", "SVG", "IFRAME", "OBJECT", "TEMPLATE"]);

  function copyNode(node: Node, parent: Node): void {
    if (node.nodeType === Node.TEXT_NODE) {
      parent.appendChild(document.createTextNode(node.textContent ?? ""));
      return;
    }
    if (!(node instanceof Element)) return;
    if (suppressedTags.has(node.tagName)) return;

    if (node.tagName === "DIV") {
      const paragraph = document.createElement("p");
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

    const safeElement = document.createElement(node.tagName.toLowerCase());
    if (node.tagName === "A") {
      const href = node.getAttribute("href")?.trim() ?? "";
      if (/^(https?:|mailto:)/i.test(href)) {
        safeElement.setAttribute("href", href);
        safeElement.setAttribute("rel", "nofollow noopener");
      }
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
