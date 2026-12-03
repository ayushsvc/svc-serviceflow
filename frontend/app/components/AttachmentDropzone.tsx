"use client";

import { ChangeEvent, Dispatch, DragEvent, SetStateAction, useEffect, useId, useRef, useState } from "react";
import AttachmentPreviewModal, { PreviewTarget } from "./AttachmentPreviewModal";
import {
  ACCEPT,
  AttachmentItem,
  MAX_FILE_BYTES,
  MAX_FILES_PER_TICKET,
  TOO_MANY_FILES_MESSAGE,
  formatFileSize,
  getAttachmentBadge,
  getAttachmentPreviewKind,
  partitionIncomingFiles,
  removeRemote,
  revokePreview,
  unsentCount,
  uploadItems,
} from "../lib/attachments";
import { getImageFilesFromClipboard } from "../lib/clipboard";

type AttachmentDropzoneProps = {
  label?: string;
  items: AttachmentItem[];
  setItems: Dispatch<SetStateAction<AttachmentItem[]>>;
  headers: Record<string, string>;
  // When set, Retry uploads immediately and Remove also deletes the stored attachment.
  ticketId?: number | null;
  existingCount?: number;
  disabled?: boolean;
  // Extra form fields for every upload, for example { followup_id: "12" }.
  uploadFields?: Record<string, string>;
};

export default function AttachmentDropzone({ label = "Attachments", items, setItems, headers, ticketId = null, existingCount = 0, disabled = false, uploadFields }: AttachmentDropzoneProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const itemsRef = useRef(items);
  const dragDepthRef = useRef(0);
  const [notice, setNotice] = useState("");
  const [alertMessage, setAlertMessage] = useState("");
  const [dragging, setDragging] = useState(false);
  const [preview, setPreview] = useState<PreviewTarget | null>(null);
  const hintId = useId();
  itemsRef.current = items;

  const totalCount = existingCount + items.length;
  const remainingSlots = Math.max(0, MAX_FILES_PER_TICKET - totalCount);
  const limitReached = remainingSlots === 0;

  function addFiles(files: File[], pasted = false) {
    if (disabled || !files.length) return;
    if (limitReached) {
      setAlertMessage(TOO_MANY_FILES_MESSAGE);
      setNotice("");
      return;
    }
    const { accepted, errors } = partitionIncomingFiles(files, itemsRef.current, existingCount, pasted);
    if (accepted.length) {
      const next = [...itemsRef.current, ...accepted];
      itemsRef.current = next;
      setItems(next);
      setNotice(
        pasted
          ? `${accepted.length} screenshot${accepted.length === 1 ? "" : "s"} attached.`
          : `${accepted.length} file${accepted.length === 1 ? "" : "s"} added.`,
      );
    } else {
      setNotice("");
    }
    setAlertMessage(errors.join(" "));
  }

  useEffect(() => {
    const root = rootRef.current;
    if (!root) return undefined;
    const target: HTMLElement = root.closest("form") ?? root;
    function onPaste(event: ClipboardEvent) {
      const images = getImageFilesFromClipboard(event.clipboardData);
      if (!images.length) return;
      event.preventDefault();
      addFiles(images, true);
    }
    target.addEventListener("paste", onPaste);
    return () => target.removeEventListener("paste", onPaste);
    // addFiles reads current values through refs and props captured per render
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [disabled, existingCount, limitReached]);

  useEffect(() => {
    if (!unsentCount(items)) return undefined;
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [items]);

  async function removeItem(item: AttachmentItem) {
    if (item.status === "done" && item.remoteId && ticketId) {
      const ok = await removeRemote(ticketId, item.remoteId, headers);
      if (!ok) {
        setAlertMessage(`${item.name} could not be removed.`);
        return;
      }
    }
    revokePreview(item);
    const next = itemsRef.current.filter((candidate) => candidate.id !== item.id);
    itemsRef.current = next;
    setItems(next);
    setAlertMessage("");
    setNotice(`${item.name} removed.`);
  }

  async function retry(item: AttachmentItem) {
    if (item.size > MAX_FILE_BYTES) {
      setAlertMessage(`${item.name}: File exceeds the 10 MB limit.`);
      return;
    }
    if (!ticketId) {
      setItems((current) => current.map((candidate) => (candidate.id === item.id ? { ...candidate, status: "pending", error: undefined } : candidate)));
      return;
    }
    await uploadItems(ticketId, [item.id], itemsRef.current, setItems, headers, uploadFields);
  }

  function downloadLocalItem(item: AttachmentItem) {
    const url = item.previewUrl ?? URL.createObjectURL(item.file);
    const link = window.document.createElement("a");
    link.href = url;
    link.download = item.name;
    link.click();
    if (!item.previewUrl) URL.revokeObjectURL(url);
  }

  async function openLocalPreview(item: AttachmentItem) {
    const kind = getAttachmentPreviewKind(item.name, item.file.type);
    if (kind === "download") {
      downloadLocalItem(item);
      return;
    }
    if (kind === "text") {
      const textContent = await item.file.text();
      setPreview({
        name: item.name,
        kind: "text",
        textContent,
        onDownload: () => downloadLocalItem(item),
      });
      return;
    }
    const url = item.previewUrl ?? URL.createObjectURL(item.file);
    setPreview({
      name: item.name,
      kind,
      url,
      onDownload: () => downloadLocalItem(item),
    });
  }

  function triggerPicker() {
    if (disabled) return;
    if (limitReached) {
      setAlertMessage(TOO_MANY_FILES_MESSAGE);
      return;
    }
    inputRef.current?.click();
  }

  return (
    <div className="attachment-dropzone" ref={rootRef}>
      <span className="attachment-label">
        {label} <span>Optional · {totalCount}/{MAX_FILES_PER_TICKET} files</span>
      </span>
      <div
        className={`attachment-drop${dragging ? " is-dragging" : ""}${limitReached ? " is-disabled" : ""}`}
        onDragEnter={(event: DragEvent<HTMLDivElement>) => {
          event.preventDefault();
          event.stopPropagation();
          dragDepthRef.current += 1;
          if (!disabled && !limitReached) setDragging(true);
        }}
        onDragOver={(event: DragEvent<HTMLDivElement>) => {
          event.preventDefault();
          event.stopPropagation();
          if (!disabled && !limitReached) setDragging(true);
        }}
        onDragLeave={(event: DragEvent<HTMLDivElement>) => {
          event.preventDefault();
          event.stopPropagation();
          dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
          if (dragDepthRef.current === 0) setDragging(false);
        }}
        onDrop={(event: DragEvent<HTMLDivElement>) => {
          event.preventDefault();
          event.stopPropagation();
          dragDepthRef.current = 0;
          setDragging(false);
          addFiles(Array.from(event.dataTransfer.files));
        }}
      >
        <input
          ref={inputRef}
          className="sr-only-file-input"
          type="file"
          accept={ACCEPT}
          multiple
          disabled={disabled || limitReached}
          aria-label={`${label}: choose files`}
          aria-describedby={hintId}
          onChange={(event: ChangeEvent<HTMLInputElement>) => {
            addFiles(Array.from(event.target.files ?? []));
            event.target.value = "";
          }}
        />
        <button
          type="button"
          className="secondary-button"
          disabled={disabled || limitReached}
          onClick={triggerPicker}
        >
          {limitReached ? "Maximum 5 files attached" : "Choose files"}
        </button>
        <strong>{limitReached ? "Attachment limit reached (5/5)" : "Drop files here or click Choose files"}</strong>
        <small>PDF, PNG, JPG, TXT, CSV, LOG, DOCX or XLSX. Up to 10 MB per file, 5 files max.</small>
      </div>
      <small id={hintId} className="attachment-hint">Drag files here, choose files, or paste a screenshot with Ctrl+V</small>
      {alertMessage && <div className="attachment-alert" role="alert">{alertMessage}</div>}
      {notice && <div className="attachment-status-note" role="status" aria-live="polite">{notice}</div>}
      {items.length > 0 && (
        <ul className="attachment-list">
          {items.map((item, index) => {
            const kind = getAttachmentPreviewKind(item.name, item.file.type);
            const badge = getAttachmentBadge(item.name);
            return (
              <li key={item.id} className={`attachment-item attachment-status-${item.status}`}>
                <button
                  type="button"
                  className="attachment-thumb-btn"
                  onClick={() => void openLocalPreview(item)}
                  aria-label={`Open ${item.name}`}
                >
                  {kind === "image" && item.previewUrl
                    // eslint-disable-next-line @next/next/no-img-element
                    ? <img src={item.previewUrl} alt={`Preview of ${item.name}`} className="attachment-thumb" />
                    : <span className="attachment-thumb attachment-thumb-file" aria-hidden="true">{badge}</span>}
                </button>
                <span className="attachment-meta">
                  <button
                    type="button"
                    className="attachment-open-btn"
                    onClick={() => void openLocalPreview(item)}
                  >
                    <span className="attachment-seq-badge">#{existingCount + index + 1}</span>
                    <strong>{item.name}</strong>
                  </button>
                  <small>
                    {formatFileSize(item.size)}
                    {item.status === "uploading" && ` · Uploading ${item.progress}%`}
                    {item.status === "done" && " · Uploaded"}
                    {item.status === "pending" && " · Ready to send"}
                  </small>
                  {item.status === "uploading" && <progress max={100} value={item.progress} aria-label={`Uploading ${item.name}`} />}
                  {item.error && <small className="attachment-error" role="alert">{item.error}</small>}
                </span>
                <span className="attachment-actions">
                  <button
                    type="button"
                    className="secondary-button"
                    onClick={() => void openLocalPreview(item)}
                  >
                    {kind === "download" ? "Open" : "Preview"}
                  </button>
                  {item.status === "error" && !item.error?.includes("10 MB") && (
                    <button type="button" className="secondary-button" onClick={() => void retry(item)}>Retry</button>
                  )}
                  <button type="button" className="secondary-button" onClick={() => void removeItem(item)} aria-label={`Remove ${item.name}`}>Remove</button>
                </span>
              </li>
            );
          })}
        </ul>
      )}
      <AttachmentPreviewModal preview={preview} onClose={() => setPreview(null)} />
    </div>
  );
}
