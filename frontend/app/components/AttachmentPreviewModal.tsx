"use client";

import { useEffect } from "react";
import { AttachmentPreviewKind } from "../lib/attachments";

export type PreviewTarget = {
  name: string;
  kind: AttachmentPreviewKind;
  url?: string;
  textContent?: string;
  onDownload?: () => void;
};

export default function AttachmentPreviewModal({
  preview,
  onClose,
}: {
  preview: PreviewTarget | null;
  onClose: () => void;
}) {
  useEffect(() => {
    if (!preview) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [preview, onClose]);

  if (!preview) return null;

  return (
    <div
      className="lightbox"
      role="dialog"
      aria-modal="true"
      aria-label={`Preview of ${preview.name}`}
      onClick={onClose}
    >
      <div className="lightbox-body preview-modal-body" onClick={(event) => event.stopPropagation()}>
        <div className="preview-modal-header">
          <strong title={preview.name}>{preview.name}</strong>
          <div className="preview-modal-actions">
            {preview.url && (
              <a
                className="secondary-button"
                href={preview.url}
                target="_blank"
                rel="noopener noreferrer"
              >
                Open in new tab
              </a>
            )}
            {preview.onDownload && (
              <button type="button" className="secondary-button" onClick={preview.onDownload}>
                Download
              </button>
            )}
            <button type="button" className="secondary-button" autoFocus onClick={onClose}>
              Close
            </button>
          </div>
        </div>
        {preview.kind === "image" && preview.url && (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={preview.url} alt={preview.name} />
        )}
        {preview.kind === "pdf" && preview.url && (
          <iframe src={preview.url} title={preview.name} className="preview-pdf-frame" />
        )}
        {preview.kind === "text" && (
          <pre className="preview-text-content">{preview.textContent ?? ""}</pre>
        )}
      </div>
    </div>
  );
}
