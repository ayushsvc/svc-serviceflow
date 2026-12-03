"use client";

import { useCallback, useEffect, useState } from "react";
import AttachmentPreviewModal, { PreviewTarget } from "./AttachmentPreviewModal";
import { getAttachmentBadge, getAttachmentPreviewKind } from "../lib/attachments";

type DocumentRow = {
  id: number;
  filename: string;
  content_type: string | null;
  size_bytes: number | null;
  uploaded_by_name: string | null;
  created_at: string;
  previewable: boolean;
  file_missing: boolean;
};

function formatSize(bytes: number | null) {
  if (bytes === null || bytes === undefined) return "Unknown size";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function TicketAttachments({ ticketId, headers, refreshKey }: { ticketId: number; headers: Record<string, string>; refreshKey?: number }) {
  const [documents, setDocuments] = useState<DocumentRow[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [message, setMessage] = useState("");
  const [preview, setPreview] = useState<PreviewTarget | null>(null);

  const load = useCallback(async () => {
    const response = await fetch(`/api/v1/tickets/${ticketId}/documents`, { headers });
    if (response.ok) setDocuments((await response.json()) as DocumentRow[]);
    else setDocuments([]);
    setLoaded(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticketId, headers.Authorization]);

  useEffect(() => { setLoaded(false); setMessage(""); void load(); }, [load, refreshKey]);
  useEffect(() => () => { if (preview?.url) URL.revokeObjectURL(preview.url); }, [preview]);

  async function fetchBlob(document: DocumentRow, suffix: string) {
    const response = await fetch(`/api/v1/tickets/${ticketId}/documents/${document.id}${suffix}`, { headers });
    if (!response.ok) { setMessage("This file is not available."); void load(); return null; }
    return response.blob();
  }

  async function download(document: DocumentRow) {
    const blob = await fetchBlob(document, "");
    if (!blob) return;
    const url = URL.createObjectURL(blob);
    const link = window.document.createElement("a");
    link.href = url;
    link.download = document.filename;
    link.click();
    URL.revokeObjectURL(url);
    setMessage("");
  }

  async function openDocument(document: DocumentRow) {
    if (document.file_missing) {
      setMessage("This file is not available.");
      return;
    }
    const kind = getAttachmentPreviewKind(document.filename, document.content_type);
    if (kind === "download") {
      await download(document);
      return;
    }
    const suffix = kind === "image" && document.previewable ? "/preview" : "";
    const rawBlob = await fetchBlob(document, suffix);
    if (!rawBlob) return;
    setMessage("");

    if (kind === "text") {
      const textContent = await rawBlob.text();
      setPreview({
        name: document.filename,
        kind: "text",
        textContent,
        onDownload: () => void download(document),
      });
      return;
    }

    const mime = kind === "pdf"
      ? "application/pdf"
      : (document.content_type || rawBlob.type || "application/octet-stream");
    const typedBlob = rawBlob.type === mime ? rawBlob : new Blob([rawBlob], { type: mime });
    const url = URL.createObjectURL(typedBlob);
    setPreview({
      name: document.filename,
      kind,
      url,
      onDownload: () => void download(document),
    });
  }

  return (
    <section className="drawer-section ticket-attachments" aria-label="Attachments">
      <h3>Attachments {loaded && <span className="muted">({documents.length})</span>}</h3>
      {message && <p className="form-error" role="alert">{message}</p>}
      {loaded && !documents.length && <p className="muted">No attachments.</p>}
      <ul className="attachment-list">
        {documents.map((document) => {
          const kind = getAttachmentPreviewKind(document.filename, document.content_type);
          const badge = getAttachmentBadge(document.filename);
          return (
            <li key={document.id} className="attachment-row">
              <div className="attachment-meta">
                {!document.file_missing ? (
                  <button
                    type="button"
                    className="attachment-open-btn"
                    onClick={() => void openDocument(document)}
                  >
                    <span className="attachment-seq-badge">{badge}</span>
                    <strong>{document.filename}</strong>
                  </button>
                ) : (
                  <strong>{document.filename}</strong>
                )}
                <span>{document.content_type ?? "Unknown type"} · {document.file_missing ? "size unavailable" : formatSize(document.size_bytes)}</span>
                <span>{document.uploaded_by_name ?? "Unknown user"} · {new Date(document.created_at).toLocaleString()}</span>
                {document.file_missing && <span className="status-badge file-missing">File missing</span>}
              </div>
              {!document.file_missing && (
                <div className="attachment-actions">
                  <button type="button" className="secondary-button" onClick={() => void openDocument(document)}>
                    {kind === "download" ? "Open" : "Preview"}
                  </button>
                  <button type="button" className="secondary-button" onClick={() => void download(document)}>Download</button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <AttachmentPreviewModal preview={preview} onClose={() => setPreview(null)} />
    </section>
  );
}
