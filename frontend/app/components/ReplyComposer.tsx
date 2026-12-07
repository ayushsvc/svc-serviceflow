"use client";

import { ChangeEvent, FormEvent, useCallback, useEffect, useRef, useState } from "react";
import AttachmentDropzone from "./AttachmentDropzone";
import RichTextEditor from "./RichTextEditor";
import { PaperclipIcon } from "./ReplyToolbarIcons";
import {
  ACCEPT,
  AttachmentItem,
  MAX_FILE_BYTES,
  partitionIncomingFiles,
  revokePreview,
  uploadItems,
} from "../lib/attachments";
import {
  PendingInlineImageMap,
  resolveInlineImagesInHtml,
  revokePendingInlineBlobs,
} from "../lib/inlineImages";
import { htmlToPlainText, sanitizedEditorHTML } from "../lib/richtext";

type ReplyComposerProps = {
  ticketId: number;
  headers: Record<string, string>;
  onSent: () => Promise<void> | void;
  staff?: boolean;
};

export default function ReplyComposer({ ticketId, headers, onSent, staff = true }: ReplyComposerProps) {
  const [isPrivate, setIsPrivate] = useState(false);
  const [bodyHtml, setBodyHtml] = useState("");
  const [showDropzone, setShowDropzone] = useState(false);
  const [items, setItems] = useState<AttachmentItem[]>([]);
  const [existingCount, setExistingCount] = useState(0);
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  // Kept after a partial failure so a retry attaches to the same reply instead of creating another.
  const [followupId, setFollowupId] = useState<number | null>(null);

  const formRef = useRef<HTMLFormElement>(null);
  const paperclipInputRef = useRef<HTMLInputElement>(null);
  const pendingInlineImagesRef = useRef<PendingInlineImageMap>(new Map());
  const uploadedInlineCacheRef = useRef<Map<string, string>>(new Map());

  const revokeAllInlineBlobs = useCallback(() => {
    revokePendingInlineBlobs(pendingInlineImagesRef.current);
    uploadedInlineCacheRef.current.clear();
  }, []);

  // Reset composer when ticket changes
  useEffect(() => {
    setBodyHtml("");
    revokeAllInlineBlobs();
    setItems((prev) => {
      prev.forEach(revokePreview);
      return [];
    });
    setError("");
    setFollowupId(null);
    setShowDropzone(false);
    let cancelled = false;
    void fetch(`/api/v1/tickets/${ticketId}/documents`, { headers })
      .then((response) => (response.ok ? response.json() : []))
      .then((documents: unknown) => {
        if (!cancelled && Array.isArray(documents)) setExistingCount(documents.length);
      });
    return () => {
      cancelled = true;
    };
    // headers is rebuilt on every parent render; the ticket id is the real trigger
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticketId]);

  useEffect(() => revokeAllInlineBlobs, [revokeAllInlineBlobs]);

  function handlePaperclipFiles(event: ChangeEvent<HTMLInputElement>) {
    const picked = event.target.files ? Array.from(event.target.files) : [];
    event.target.value = "";
    if (!picked.length) return;
    const { accepted, errors } = partitionIncomingFiles(picked, items, existingCount, false);
    if (accepted.length) {
      setItems((prev) => [...prev, ...accepted]);
      setShowDropzone(true);
    }
    if (errors.length) setError(errors.join(" "));
    else setError("");
  }

  function handleDiscard() {
    const hasDraft = htmlToPlainText(bodyHtml).length > 0 || bodyHtml.includes("<img ") || items.length > 0;
    if (hasDraft && !window.confirm("Discard this update/note and clear queued attachments?")) {
      return;
    }
    setBodyHtml("");
    revokeAllInlineBlobs();
    setItems((prev) => {
      prev.forEach(revokePreview);
      return [];
    });
    setFollowupId(null);
    setError("");
    setShowDropzone(false);
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sending) return;
    const unsent = items.filter((item) => item.status !== "done" && item.size <= MAX_FILE_BYTES);
    const rawHasText = htmlToPlainText(bodyHtml).length > 0;
    const rawHasImg = bodyHtml.includes("<img ");
    if (followupId === null && !rawHasText && !rawHasImg && !unsent.length) return;

    setSending(true);
    setError("");

    let cleanHtml = "";
    try {
      const htmlWithUploadedImages = await resolveInlineImagesInHtml(
        bodyHtml,
        ticketId,
        headers,
        pendingInlineImagesRef.current,
        uploadedInlineCacheRef.current,
      );
      cleanHtml = sanitizedEditorHTML(htmlWithUploadedImages);
    } catch (err) {
      setSending(false);
      setError(err instanceof Error ? err.message : "Could not upload inline image.");
      return;
    }

    const finalHasText = htmlToPlainText(cleanHtml).length > 0;
    const finalHasImg = cleanHtml.includes("<img ");
    let replyId = followupId;

    if (replyId === null) {
      const response = await fetch(`/api/v1/tickets/${ticketId}/followups`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...headers },
        body: JSON.stringify({
          body: cleanHtml,
          is_private: staff ? isPrivate : false,
          expects_attachments: !finalHasText && !finalHasImg && unsent.length > 0,
        }),
      });
      if (!response.ok) {
        setSending(false);
        setError("The reply could not be sent. Your text and files are kept.");
        return;
      }
      replyId = ((await response.json()) as { id: number }).id;
      setBodyHtml("");
      revokeAllInlineBlobs();
      if (unsent.length) setFollowupId(replyId);
    }

    const failed = unsent.length
      ? await uploadItems(ticketId, unsent.map((item) => item.id), items, setItems, headers, {
          followup_id: String(replyId),
        })
      : 0;

    setSending(false);
    if (failed) {
      setError(`${failed} attachment${failed === 1 ? "" : "s"} could not be uploaded. Retry or remove them below.`);
    } else {
      setItems([]);
      setFollowupId(null);
      setShowDropzone(false);
    }
    await onSent();
  }

  const hasContent = htmlToPlainText(bodyHtml).length > 0 || bodyHtml.includes("<img ");
  const canSend = hasContent || items.some((i) => i.status !== "done" && i.size <= MAX_FILE_BYTES) || followupId !== null;

  return (
    <form ref={formRef} onSubmit={send}>
      <RichTextEditor
        value={bodyHtml}
        onChange={setBodyHtml}
        placeholder={staff ? (isPrivate ? "Type your internal note…" : "Type your update/note…") : "Type your reply…"}
        ariaLabel={staff ? "Ticket update or note editor" : "Ticket reply editor"}
        isPrivate={isPrivate && staff}
        showMacros={staff}
        showQuickInsert
        disabled={sending}
        onSubmitShortcut={() => formRef.current?.requestSubmit()}
        inlineImagesRef={pendingInlineImagesRef}
        onInlineError={setError}
        fullscreenAriaLabel="Expanded update/note composer"
        topSlot={
          staff ? (
            <div className="reply-type">
              <div className="rich-mode-tabs" role="tablist" aria-label="Update visibility">
                <button
                  type="button"
                  role="tab"
                  aria-selected={!isPrivate}
                  className={`rich-mode-tab${!isPrivate ? " active" : ""}`}
                  onClick={() => setIsPrivate(false)}
                >
                  Public reply
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={isPrivate}
                  className={`rich-mode-tab is-note${isPrivate ? " active" : ""}`}
                  onClick={() => setIsPrivate(true)}
                >
                  Internal note
                </button>
              </div>
              <span className="rich-visibility-hint">
                {isPrivate ? "Private · Staff only" : "Visible to requester"}
              </span>
            </div>
          ) : null
        }
        bottomSlot={
          <>
            {(showDropzone || items.length > 0) && (
              <div className="rich-attachments-wrap">
                <AttachmentDropzone
                  items={items}
                  setItems={setItems}
                  headers={headers}
                  ticketId={ticketId}
                  existingCount={existingCount}
                  disabled={sending}
                  uploadFields={followupId !== null ? { followup_id: String(followupId) } : undefined}
                />
              </div>
            )}

            {error && <p className="error rich-composer-error" role="alert">{error}</p>}

            <input
              ref={paperclipInputRef}
              type="file"
              multiple
              accept={ACCEPT}
              className="sr-only-file-input"
              onChange={handlePaperclipFiles}
            />

            <div className="reply-actions rich-composer-footer">
              <div className="rich-footer-buttons">
                <button
                  className={`primary-button rich-send-btn${isPrivate && staff ? " is-note" : ""}`}
                  type="submit"
                  disabled={sending || !canSend}
                >
                  {sending ? "Sending…" : "Send"}
                </button>
                <button
                  type="button"
                  className="secondary-button rich-discard-btn"
                  disabled={sending}
                  onClick={handleDiscard}
                >
                  Discard
                </button>
                <button
                  type="button"
                  className={`rich-paperclip-btn${showDropzone || items.length > 0 ? " active" : ""}`}
                  title="Attach files (or toggle dropzone)"
                  aria-label="Attach files"
                  disabled={sending}
                  onClick={() => {
                    setShowDropzone(true);
                    paperclipInputRef.current?.click();
                  }}
                >
                  <PaperclipIcon />
                  {items.length > 0 && <span className="rich-attach-count">{items.length}</span>}
                </button>
              </div>
              <span className="rich-shortcut-hint">
                <b>Ctrl+Enter</b> to send · Esc to minimize
              </span>
            </div>
          </>
        }
      />
    </form>
  );
}
