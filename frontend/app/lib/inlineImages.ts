import { sanitizedEditorHTML } from "./richtext";

export type PendingInlineImageMap = Map<string, File>;

export function extractBlobImageUrls(html: string): string[] {
  if (!html || !html.includes("blob:") || typeof DOMParser === "undefined") return [];
  const doc = new DOMParser().parseFromString(html, "text/html");
  const seen = new Set<string>();
  const urls: string[] = [];
  doc.querySelectorAll<HTMLImageElement>('img[src^="blob:"]').forEach((img) => {
    const src = img.getAttribute("src") ?? "";
    if (src && !seen.has(src)) {
      seen.add(src);
      urls.push(src);
    }
  });
  return urls;
}

export function countBlobImages(html: string, pendingMap?: PendingInlineImageMap): number {
  const urls = extractBlobImageUrls(html);
  if (!pendingMap) return urls.length;
  return urls.filter((url) => pendingMap.has(url)).length;
}

export function stripBlobImages(html: string): string {
  if (!html || !html.includes("blob:") || typeof DOMParser === "undefined") return html;
  const doc = new DOMParser().parseFromString(html, "text/html");
  doc.querySelectorAll<HTMLImageElement>('img[src^="blob:"]').forEach((img) => img.remove());
  return sanitizedEditorHTML(doc.body.innerHTML);
}

export function revokePendingInlineBlobs(pendingMap: PendingInlineImageMap): void {
  for (const url of pendingMap.keys()) {
    URL.revokeObjectURL(url);
  }
  pendingMap.clear();
}

export async function resolveInlineImagesInHtml(
  html: string,
  ticketId: number,
  headers: Record<string, string>,
  pendingMap: PendingInlineImageMap,
  uploadedCache?: Map<string, string>,
): Promise<string> {
  if (!html || !html.includes("blob:")) return sanitizedEditorHTML(html);
  const doc = new DOMParser().parseFromString(html, "text/html");
  const imgs = Array.from(doc.querySelectorAll<HTMLImageElement>('img[src^="blob:"]'));
  for (const img of imgs) {
    const blobUrl = img.getAttribute("src") ?? "";
    const cachedUrl = uploadedCache?.get(blobUrl);
    if (cachedUrl) {
      img.setAttribute("src", cachedUrl);
      continue;
    }
    const file = pendingMap.get(blobUrl);
    if (!file) {
      img.remove();
      continue;
    }
    const formData = new FormData();
    formData.append("document", file);
    const res = await fetch(`/api/v1/tickets/${ticketId}/documents`, {
      method: "POST",
      headers,
      body: formData,
    });
    if (!res.ok) {
      let detail = `Could not upload inline image (${file.name}).`;
      try {
        const payload = (await res.json()) as { detail?: string };
        if (payload?.detail) detail = payload.detail;
      } catch {
        // ignore JSON parse errors
      }
      throw new Error(detail);
    }
    const uploaded = (await res.json()) as { id: number };
    const previewUrl = `/api/v1/tickets/${ticketId}/documents/${uploaded.id}/preview`;
    uploadedCache?.set(blobUrl, previewUrl);
    img.setAttribute("src", previewUrl);
  }
  return sanitizedEditorHTML(doc.body.innerHTML);
}
