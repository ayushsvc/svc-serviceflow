"use client";

import { ChangeEvent, FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  EditorContent,
  Extension,
  useEditor,
} from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import Underline from "@tiptap/extension-underline";
import TextAlign from "@tiptap/extension-text-align";
import Link from "@tiptap/extension-link";
import Image from "@tiptap/extension-image";
import Table from "@tiptap/extension-table";
import TableRow from "@tiptap/extension-table-row";
import TableHeader from "@tiptap/extension-table-header";
import TableCell from "@tiptap/extension-table-cell";
import Placeholder from "@tiptap/extension-placeholder";
import AttachmentDropzone from "./AttachmentDropzone";
import {
  ACCEPT,
  AttachmentItem,
  MAX_FILE_BYTES,
  partitionIncomingFiles,
  revokePreview,
  uploadItems,
} from "../lib/attachments";
import { getImageFilesFromClipboard } from "../lib/clipboard";
import { htmlToPlainText, sanitizedEditorHTML } from "../lib/richtext";
import {
  AlignIcon,
  BulletListIcon,
  CANNED_MACROS,
  CaretDownIcon,
  ClearFormatIcon,
  CodeBlockIcon,
  DividerIcon,
  EmojiIcon,
  ExpandIcon,
  ImageIcon,
  LinkIcon,
  MacroPlusIcon,
  OrderedListIcon,
  PaperclipIcon,
  PlusIcon,
  QUICK_EMOJIS,
  QuoteIcon,
  TableIcon,
  TextFormatIcon,
} from "./ReplyToolbarIcons";

type ReplyComposerProps = {
  ticketId: number;
  headers: Record<string, string>;
  onSent: () => Promise<void> | void;
  staff?: boolean;
};

type MenuKey =
  | "text"
  | "align"
  | "bullet"
  | "ordered"
  | "quote"
  | "link"
  | "image"
  | "table"
  | "emoji"
  | "macros"
  | "quick"
  | null;

const ListStyleExtension = Extension.create({
  name: "listStyleExtension",
  addGlobalAttributes() {
    return [
      {
        types: ["bulletList", "orderedList"],
        attributes: {
          listStyleType: {
            default: null,
            parseHTML: (element) => element.style?.listStyleType || null,
            renderHTML: (attributes) => {
              if (!attributes.listStyleType) return {};
              return { style: `list-style-type: ${attributes.listStyleType}` };
            },
          },
        },
      },
    ];
  },
});

const ALLOWED_INLINE_IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/jpg"]);

export default function ReplyComposer({ ticketId, headers, onSent, staff = true }: ReplyComposerProps) {
  const [isPrivate, setIsPrivate] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [openMenu, setOpenMenu] = useState<MenuKey>(null);
  const [showDropzone, setShowDropzone] = useState(false);
  const [items, setItems] = useState<AttachmentItem[]>([]);
  const [existingCount, setExistingCount] = useState(0);
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const [hasContent, setHasContent] = useState(false);
  // Kept after a partial failure so a retry attaches to the same reply instead of creating another.
  const [followupId, setFollowupId] = useState<number | null>(null);

  // Popover inputs
  const [linkUrl, setLinkUrl] = useState("");
  const [linkText, setLinkText] = useState("");
  const [imageUrl, setImageUrl] = useState("");
  const [tableHover, setTableHover] = useState<{ rows: number; cols: number }>({ rows: 3, cols: 3 });

  const formRef = useRef<HTMLFormElement>(null);
  const toolbarRef = useRef<HTMLDivElement>(null);
  const paperclipInputRef = useRef<HTMLInputElement>(null);
  const inlineImageInputRef = useRef<HTMLInputElement>(null);
  const pendingInlineImagesRef = useRef<Map<string, File>>(new Map());
  const [, setRenderTick] = useState(0);

  const revokeAllInlineBlobs = useCallback(() => {
    for (const url of pendingInlineImagesRef.current.keys()) {
      URL.revokeObjectURL(url);
    }
    pendingInlineImagesRef.current.clear();
  }, []);

  const insertInlineImageFile = useCallback((file: File, targetEditor: ReturnType<typeof useEditor>) => {
    if (!targetEditor) return;
    const extLower = file.name.toLowerCase();
    const validType =
      ALLOWED_INLINE_IMAGE_TYPES.has(file.type.toLowerCase()) ||
      extLower.endsWith(".png") ||
      extLower.endsWith(".jpg") ||
      extLower.endsWith(".jpeg");
    if (!validType) {
      setError("Inline images must be PNG or JPG files.");
      return;
    }
    if (file.size <= 0 || file.size > MAX_FILE_BYTES) {
      setError("Inline image must be non-empty and under 10 MB.");
      return;
    }
    const blobUrl = URL.createObjectURL(file);
    pendingInlineImagesRef.current.set(blobUrl, file);
    targetEditor.chain().focus().setImage({ src: blobUrl, alt: file.name }).run();
    setError("");
  }, []);

  const editor = useEditor({
    immediatelyRender: false,
    extensions: [
      StarterKit.configure({
        heading: { levels: [1, 2, 3] },
      }),
      Underline,
      TextAlign.configure({
        types: ["heading", "paragraph"],
      }),
      Link.configure({
        openOnClick: false,
        HTMLAttributes: {
          rel: "nofollow noopener",
        },
        validate: (href) => /^(https?:|mailto:)/i.test(href.trim()),
      }),
      Image.configure({
        inline: false,
        allowBase64: false,
      }),
      Table.configure({
        resizable: false,
      }),
      TableRow,
      TableHeader,
      TableCell,
      ListStyleExtension,
      Placeholder.configure({
        placeholder: staff
          ? (isPrivate ? "Type your internal note…" : "Type your update/note…")
          : "Type your reply…",
      }),
    ],
    editorProps: {
      attributes: {
        class: "rich-editor-prosemirror",
        "aria-label": staff ? "Ticket update or note editor" : "Ticket reply editor",
      },
      handleKeyDown: (_view, event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
          event.preventDefault();
          formRef.current?.requestSubmit();
          return true;
        }
        return false;
      },
      handlePaste: (_view, event) => {
        const images = getImageFilesFromClipboard(event.clipboardData);
        if (!images.length) return false;
        event.preventDefault();
        event.stopPropagation();
        for (const img of images) {
          insertInlineImageFile(img, editor);
        }
        return true;
      },
    },
    onUpdate: ({ editor: activeEditor }) => {
      const html = activeEditor.getHTML();
      const meaningful = htmlToPlainText(html).length > 0 || html.includes("<img ");
      setHasContent(meaningful);
      setRenderTick((t) => (t + 1) % 10000);
    },
    onSelectionUpdate: () => {
      setRenderTick((t) => (t + 1) % 10000);
    },
  });

  // Update placeholder copy when staff switches Public reply / Internal note
  useEffect(() => {
    if (!editor) return;
    const placeholderExt = editor.extensionManager.extensions.find((ext) => ext.name === "placeholder");
    if (placeholderExt) {
      placeholderExt.options.placeholder = staff
        ? (isPrivate ? "Type your internal note…" : "Type your update/note…")
        : "Type your reply…";
      editor.view.dispatch(editor.state.tr);
    }
  }, [editor, isPrivate, staff]);

  // Reset composer when ticket changes
  useEffect(() => {
    editor?.commands.clearContent(true);
    revokeAllInlineBlobs();
    setItems((prev) => {
      prev.forEach(revokePreview);
      return [];
    });
    setError("");
    setFollowupId(null);
    setHasContent(false);
    setShowDropzone(false);
    setOpenMenu(null);
    setIsFullscreen(false);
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

  // Close open toolbar popovers on outside click / Esc; Esc also exits fullscreen
  useEffect(() => {
    function onPointerDown(event: PointerEvent) {
      if (openMenu && toolbarRef.current && !toolbarRef.current.contains(event.target as Node)) {
        setOpenMenu(null);
      }
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      if (openMenu) {
        setOpenMenu(null);
      } else if (isFullscreen) {
        setIsFullscreen(false);
      }
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [openMenu, isFullscreen]);

  function toggleMenu(menu: Exclude<MenuKey, null>) {
    if (menu === "link" && editor) {
      const currentHref = (editor.getAttributes("link").href as string | undefined) ?? "";
      setLinkUrl(currentHref || "https://");
      const { from, to } = editor.state.selection;
      setLinkText(from < to ? editor.state.doc.textBetween(from, to, " ") : "");
    }
    if (menu === "image") {
      setImageUrl("");
    }
    setOpenMenu((prev) => (prev === menu ? null : menu));
  }

  function applyBulletListStyle(style: "disc" | "circle" | "square" | "off") {
    if (!editor) return;
    if (style === "off") {
      if (editor.isActive("bulletList")) editor.chain().focus().toggleBulletList().run();
      setOpenMenu(null);
      return;
    }
    if (!editor.isActive("bulletList")) {
      editor.chain().focus().toggleBulletList().updateAttributes("bulletList", { listStyleType: style }).run();
    } else {
      editor.chain().focus().updateAttributes("bulletList", { listStyleType: style }).run();
    }
    setOpenMenu(null);
  }

  function applyOrderedListStyle(style: "decimal" | "lower-alpha" | "lower-roman" | "off") {
    if (!editor) return;
    if (style === "off") {
      if (editor.isActive("orderedList")) editor.chain().focus().toggleOrderedList().run();
      setOpenMenu(null);
      return;
    }
    if (!editor.isActive("orderedList")) {
      editor.chain().focus().toggleOrderedList().updateAttributes("orderedList", { listStyleType: style }).run();
    } else {
      editor.chain().focus().updateAttributes("orderedList", { listStyleType: style }).run();
    }
    setOpenMenu(null);
  }

  function applyLink(event: FormEvent) {
    event.preventDefault();
    if (!editor) return;
    const trimmed = linkUrl.trim();
    if (!trimmed || trimmed === "https://") {
      editor.chain().focus().unsetLink().run();
      setOpenMenu(null);
      return;
    }
    const normalized = /^(https?:|mailto:)/i.test(trimmed) ? trimmed : `https://${trimmed}`;
    const { from, to } = editor.state.selection;
    if (from === to && linkText.trim()) {
      editor
        .chain()
        .focus()
        .insertContent(`<a href="${normalized.replace(/"/g, "&quot;")}" rel="nofollow noopener">${linkText.trim()}</a>`)
        .run();
    } else {
      editor.chain().focus().extendMarkRange("link").setLink({ href: normalized }).run();
    }
    setOpenMenu(null);
  }

  function applyImageUrl(event: FormEvent) {
    event.preventDefault();
    if (!editor) return;
    const trimmed = imageUrl.trim();
    if (!/^https?:\/\//i.test(trimmed)) {
      setError("Image URL must start with http:// or https://");
      return;
    }
    editor.chain().focus().setImage({ src: trimmed, alt: "Embedded image" }).run();
    setError("");
    setOpenMenu(null);
  }

  function handleInlineImageFileChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || !editor) return;
    insertInlineImageFile(file, editor);
    setOpenMenu(null);
  }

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

  function insertMacroHtml(html: string) {
    if (!editor) return;
    editor.chain().focus().insertContent(html).run();
    setOpenMenu(null);
  }

  function insertQuickSnippet(kind: "timestamp" | "checklist" | "code" | "divider") {
    if (!editor) return;
    if (kind === "timestamp") {
      editor.chain().focus().insertContent(`<p><strong>Update (${new Date().toLocaleString()}):</strong> </p>`).run();
    } else if (kind === "checklist") {
      editor
        .chain()
        .focus()
        .insertContent("<ul><li>Root cause verified</li><li>Fix / workaround applied</li><li>Requester confirmation pending</li></ul>")
        .run();
    } else if (kind === "code") {
      editor.chain().focus().toggleCodeBlock().run();
    } else {
      editor.chain().focus().setHorizontalRule().run();
    }
    setOpenMenu(null);
  }

  function handleDiscard() {
    const html = editor?.getHTML() ?? "";
    const hasDraft = htmlToPlainText(html).length > 0 || html.includes("<img ") || items.length > 0;
    if (hasDraft && !window.confirm("Discard this update/note and clear queued attachments?")) {
      return;
    }
    editor?.commands.clearContent(true);
    revokeAllInlineBlobs();
    setItems((prev) => {
      prev.forEach(revokePreview);
      return [];
    });
    setFollowupId(null);
    setError("");
    setHasContent(false);
    setShowDropzone(false);
    setOpenMenu(null);
    setIsFullscreen(false);
  }

  async function resolveInlineImages(html: string): Promise<string> {
    if (!html.includes("blob:")) return html;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const imgs = Array.from(doc.querySelectorAll<HTMLImageElement>('img[src^="blob:"]'));
    for (const img of imgs) {
      const blobUrl = img.getAttribute("src") ?? "";
      const file = pendingInlineImagesRef.current.get(blobUrl);
      if (!file) continue;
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
          // ignore
        }
        throw new Error(detail);
      }
      const uploaded = (await res.json()) as { id: number };
      img.setAttribute("src", `/api/v1/tickets/${ticketId}/documents/${uploaded.id}/preview`);
      pendingInlineImagesRef.current.delete(blobUrl);
      URL.revokeObjectURL(blobUrl);
    }
    return doc.body.innerHTML;
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editor || sending) return;
    const unsent = items.filter((item) => item.status !== "done" && item.size <= MAX_FILE_BYTES);
    const rawHtml = editor.getHTML();
    const rawHasText = htmlToPlainText(rawHtml).length > 0;
    const rawHasImg = rawHtml.includes("<img ");
    if (followupId === null && !rawHasText && !rawHasImg && !unsent.length) return;

    setSending(true);
    setError("");

    let cleanHtml = "";
    try {
      const htmlWithUploadedImages = await resolveInlineImages(rawHtml);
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
      editor.commands.clearContent(true);
      setHasContent(false);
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
      setIsFullscreen(false);
    }
    await onSent();
  }

  const currentAlign: "left" | "center" | "right" | "justify" = editor?.isActive({ textAlign: "center" })
    ? "center"
    : editor?.isActive({ textAlign: "right" })
      ? "right"
      : editor?.isActive({ textAlign: "justify" })
        ? "justify"
        : "left";

  const canSend = hasContent || items.some((i) => i.status !== "done" && i.size <= MAX_FILE_BYTES) || followupId !== null;
  const insideTable = editor?.isActive("table") ?? false;

  const composerForm = (
    <form
      ref={formRef}
      className={`reply-box rich-composer${isPrivate && staff ? " is-private" : ""}${isFullscreen ? " is-fullscreen" : ""}`}
      onSubmit={send}
    >
      {staff && (
        <div className="reply-type rich-mode-bar">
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
      )}

      {/* 2-Row Rich Text Toolbar */}
      <div className="rich-toolbar" ref={toolbarRef} role="toolbar" aria-label="Formatting options">
        <div className="rich-toolbar-row">
          {/* Fullscreen */}
          <button
            type="button"
            className={`rich-tool-btn${isFullscreen ? " active" : ""}`}
            title={isFullscreen ? "Exit fullscreen (Esc)" : "Fullscreen editor"}
            aria-label={isFullscreen ? "Exit fullscreen" : "Fullscreen editor"}
            aria-pressed={isFullscreen}
            onClick={() => setIsFullscreen((v) => !v)}
          >
            <ExpandIcon active={isFullscreen} />
          </button>

          {/* A: Text format dropdown */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn${openMenu === "text" || editor?.isActive("bold") || editor?.isActive("italic") || editor?.isActive("underline") || editor?.isActive("heading") ? " active" : ""}`}
              title="Text style & formatting"
              aria-label="Text formatting"
              aria-expanded={openMenu === "text"}
              onClick={() => toggleMenu("text")}
            >
              <TextFormatIcon />
            </button>
            {openMenu === "text" && editor && (
              <div className="rich-popover rich-text-popover" role="menu">
                <div className="rich-popover-group">
                  <button
                    type="button"
                    role="menuitem"
                    className={!editor.isActive("heading") ? "active" : ""}
                    onClick={() => { editor.chain().focus().setParagraph().run(); setOpenMenu(null); }}
                  >
                    Normal text
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className={editor.isActive("heading", { level: 1 }) ? "active" : ""}
                    onClick={() => { editor.chain().focus().toggleHeading({ level: 1 }).run(); setOpenMenu(null); }}
                  >
                    <strong>Heading 1</strong>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className={editor.isActive("heading", { level: 2 }) ? "active" : ""}
                    onClick={() => { editor.chain().focus().toggleHeading({ level: 2 }).run(); setOpenMenu(null); }}
                  >
                    <strong>Heading 2</strong>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className={editor.isActive("heading", { level: 3 }) ? "active" : ""}
                    onClick={() => { editor.chain().focus().toggleHeading({ level: 3 }).run(); setOpenMenu(null); }}
                  >
                    <strong>Heading 3</strong>
                  </button>
                </div>
                <div className="rich-popover-divider" />
                <div className="rich-inline-marks">
                  <button
                    type="button"
                    title="Bold (Ctrl+B)"
                    className={editor.isActive("bold") ? "active" : ""}
                    onClick={() => editor.chain().focus().toggleBold().run()}
                  >
                    <strong>B</strong>
                  </button>
                  <button
                    type="button"
                    title="Italic (Ctrl+I)"
                    className={editor.isActive("italic") ? "active" : ""}
                    onClick={() => editor.chain().focus().toggleItalic().run()}
                  >
                    <em>I</em>
                  </button>
                  <button
                    type="button"
                    title="Underline (Ctrl+U)"
                    className={editor.isActive("underline") ? "active" : ""}
                    onClick={() => editor.chain().focus().toggleUnderline().run()}
                  >
                    <u>U</u>
                  </button>
                  <button
                    type="button"
                    title="Strikethrough"
                    className={editor.isActive("strike") ? "active" : ""}
                    onClick={() => editor.chain().focus().toggleStrike().run()}
                  >
                    <s>S</s>
                  </button>
                  <button
                    type="button"
                    title="Inline code"
                    className={editor.isActive("code") ? "active" : ""}
                    onClick={() => editor.chain().focus().toggleCode().run()}
                  >
                    <code>{"<>"}</code>
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* Alignment dropdown */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn has-caret${openMenu === "align" || currentAlign !== "left" ? " active" : ""}`}
              title="Text alignment"
              aria-label="Text alignment"
              aria-expanded={openMenu === "align"}
              onClick={() => toggleMenu("align")}
            >
              <AlignIcon mode={currentAlign} />
              <CaretDownIcon />
            </button>
            {openMenu === "align" && editor && (
              <div className="rich-popover rich-align-popover" role="menu">
                {(["left", "center", "right", "justify"] as const).map((mode) => (
                  <button
                    key={mode}
                    type="button"
                    role="menuitem"
                    title={`Align ${mode}`}
                    aria-label={`Align ${mode}`}
                    className={currentAlign === mode ? "active" : ""}
                    onClick={() => {
                      editor.chain().focus().setTextAlign(mode).run();
                      setOpenMenu(null);
                    }}
                  >
                    <AlignIcon mode={mode} />
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Bullet List dropdown */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn has-caret${openMenu === "bullet" || editor?.isActive("bulletList") ? " active" : ""}`}
              title="Bulleted list"
              aria-label="Bulleted list"
              aria-expanded={openMenu === "bullet"}
              onClick={() => toggleMenu("bullet")}
            >
              <BulletListIcon />
              <CaretDownIcon />
            </button>
            {openMenu === "bullet" && (
              <div className="rich-popover" role="menu">
                <button type="button" role="menuitem" onClick={() => applyBulletListStyle("disc")}>• Default bullets</button>
                <button type="button" role="menuitem" onClick={() => applyBulletListStyle("circle")}>◦ Circle</button>
                <button type="button" role="menuitem" onClick={() => applyBulletListStyle("square")}>▪ Square</button>
                {editor?.isActive("bulletList") && (
                  <button type="button" role="menuitem" onClick={() => applyBulletListStyle("off")}>Remove list</button>
                )}
              </div>
            )}
          </div>

          {/* Numbered List dropdown */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn has-caret${openMenu === "ordered" || editor?.isActive("orderedList") ? " active" : ""}`}
              title="Numbered list"
              aria-label="Numbered list"
              aria-expanded={openMenu === "ordered"}
              onClick={() => toggleMenu("ordered")}
            >
              <OrderedListIcon />
              <CaretDownIcon />
            </button>
            {openMenu === "ordered" && (
              <div className="rich-popover" role="menu">
                <button type="button" role="menuitem" onClick={() => applyOrderedListStyle("decimal")}>1, 2, 3 Numbers</button>
                <button type="button" role="menuitem" onClick={() => applyOrderedListStyle("lower-alpha")}>a, b, c Letters</button>
                <button type="button" role="menuitem" onClick={() => applyOrderedListStyle("lower-roman")}>i, ii, iii Roman</button>
                {editor?.isActive("orderedList") && (
                  <button type="button" role="menuitem" onClick={() => applyOrderedListStyle("off")}>Remove list</button>
                )}
              </div>
            )}
          </div>

          {/* Quote dropdown */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn has-caret${openMenu === "quote" || editor?.isActive("blockquote") ? " active" : ""}`}
              title="Blockquote"
              aria-label="Blockquote"
              aria-expanded={openMenu === "quote"}
              onClick={() => toggleMenu("quote")}
            >
              <QuoteIcon />
              <CaretDownIcon />
            </button>
            {openMenu === "quote" && editor && (
              <div className="rich-popover" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => { editor.chain().focus().toggleBlockquote().run(); setOpenMenu(null); }}
                >
                  {editor.isActive("blockquote") ? "Remove quote" : "Quote block"}
                </button>
              </div>
            )}
          </div>

          {/* Link */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn${openMenu === "link" || editor?.isActive("link") ? " active" : ""}`}
              title="Insert link"
              aria-label="Insert link"
              aria-expanded={openMenu === "link"}
              onClick={() => toggleMenu("link")}
            >
              <LinkIcon />
            </button>
            {openMenu === "link" && (
              <div className="rich-popover rich-form-popover" role="dialog" aria-label="Insert link">
                <label>
                  URL
                  <input
                    type="url"
                    value={linkUrl}
                    onChange={(e) => setLinkUrl(e.target.value)}
                    placeholder="https://example.com"
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        applyLink(e);
                      }
                    }}
                  />
                </label>
                <label>
                  Text (optional)
                  <input
                    type="text"
                    value={linkText}
                    onChange={(e) => setLinkText(e.target.value)}
                    placeholder="Display text"
                  />
                </label>
                <div className="rich-popover-actions">
                  {editor?.isActive("link") && (
                    <button
                      type="button"
                      className="secondary-button"
                      onClick={() => { editor.chain().focus().unsetLink().run(); setOpenMenu(null); }}
                    >
                      Unlink
                    </button>
                  )}
                  <button type="button" className="primary-button" onClick={applyLink}>Apply</button>
                </div>
              </div>
            )}
          </div>

          {/* Image */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn${openMenu === "image" ? " active" : ""}`}
              title="Insert image (or paste screenshot)"
              aria-label="Insert image"
              aria-expanded={openMenu === "image"}
              onClick={() => toggleMenu("image")}
            >
              <ImageIcon />
            </button>
            <input
              ref={inlineImageInputRef}
              type="file"
              accept=".png,.jpg,.jpeg,image/png,image/jpeg"
              className="sr-only-file-input"
              onChange={handleInlineImageFileChange}
            />
            {openMenu === "image" && (
              <div className="rich-popover rich-form-popover" role="dialog" aria-label="Insert image">
                <button
                  type="button"
                  className="secondary-button"
                  style={{ width: "100%" }}
                  onClick={() => inlineImageInputRef.current?.click()}
                >
                  Upload PNG / JPG image
                </button>
                <div className="rich-popover-divider" />
                <label>
                  Or image URL
                  <input
                    type="url"
                    value={imageUrl}
                    onChange={(e) => setImageUrl(e.target.value)}
                    placeholder="https://..."
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        applyImageUrl(e);
                      }
                    }}
                  />
                </label>
                <div className="rich-popover-actions">
                  <button type="button" className="primary-button" onClick={applyImageUrl}>Insert URL</button>
                </div>
              </div>
            )}
          </div>

          {/* Table */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn${openMenu === "table" || insideTable ? " active" : ""}`}
              title="Insert table"
              aria-label="Insert table"
              aria-expanded={openMenu === "table"}
              onClick={() => toggleMenu("table")}
            >
              <TableIcon />
            </button>
            {openMenu === "table" && editor && (
              <div className="rich-popover rich-table-popover" role="dialog" aria-label="Insert table">
                <div className="rich-table-label">Insert {tableHover.rows} × {tableHover.cols} table</div>
                <div className="rich-table-grid" onMouseLeave={() => setTableHover({ rows: 3, cols: 3 })}>
                  {Array.from({ length: 6 }).map((_, rIdx) =>
                    Array.from({ length: 6 }).map((__, cIdx) => {
                      const rows = rIdx + 1;
                      const cols = cIdx + 1;
                      const highlighted = rows <= tableHover.rows && cols <= tableHover.cols;
                      return (
                        <button
                          key={`${rows}-${cols}`}
                          type="button"
                          className={`rich-table-cell-pick${highlighted ? " active" : ""}`}
                          aria-label={`Insert ${rows} by ${cols} table`}
                          onMouseEnter={() => setTableHover({ rows, cols })}
                          onClick={() => {
                            editor.chain().focus().insertTable({ rows, cols, withHeaderRow: true }).run();
                            setOpenMenu(null);
                          }}
                        />
                      );
                    }),
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Emoji */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn${openMenu === "emoji" ? " active" : ""}`}
              title="Insert emoji"
              aria-label="Insert emoji"
              aria-expanded={openMenu === "emoji"}
              onClick={() => toggleMenu("emoji")}
            >
              <EmojiIcon />
            </button>
            {openMenu === "emoji" && editor && (
              <div className="rich-popover rich-emoji-popover" role="dialog" aria-label="Emoji picker">
                {QUICK_EMOJIS.map((emoji) => (
                  <button
                    key={emoji}
                    type="button"
                    className="rich-emoji-btn"
                    onClick={() => {
                      editor.chain().focus().insertContent(emoji).run();
                      setOpenMenu(null);
                    }}
                  >
                    {emoji}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Canned Macros (+:▾) */}
          {staff && (
            <div className="rich-menu-wrap">
              <button
                type="button"
                className={`rich-tool-btn has-caret${openMenu === "macros" ? " active" : ""}`}
                title="Insert canned macro"
                aria-label="Insert canned macro"
                aria-expanded={openMenu === "macros"}
                onClick={() => toggleMenu("macros")}
              >
                <MacroPlusIcon />
                <CaretDownIcon />
              </button>
              {openMenu === "macros" && (
                <div className="rich-popover rich-macros-popover" role="menu">
                  {CANNED_MACROS.map((macro) => (
                    <button key={macro.id} type="button" role="menuitem" onClick={() => insertMacroHtml(macro.html)}>
                      {macro.label}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Quick Insert (+) */}
          <div className="rich-menu-wrap">
            <button
              type="button"
              className={`rich-tool-btn${openMenu === "quick" ? " active" : ""}`}
              title="Quick insert"
              aria-label="Quick insert"
              aria-expanded={openMenu === "quick"}
              onClick={() => toggleMenu("quick")}
            >
              <PlusIcon />
            </button>
            {openMenu === "quick" && (
              <div className="rich-popover" role="menu">
                <button type="button" role="menuitem" onClick={() => insertQuickSnippet("timestamp")}>Timestamp header</button>
                <button type="button" role="menuitem" onClick={() => insertQuickSnippet("checklist")}>Verification checklist</button>
                <button type="button" role="menuitem" onClick={() => insertQuickSnippet("code")}>Code block</button>
                <button type="button" role="menuitem" onClick={() => insertQuickSnippet("divider")}>Horizontal divider</button>
              </div>
            )}
          </div>
        </div>

        {/* Row 2: Divider, Clear formatting, Code block */}
        <div className="rich-toolbar-row rich-toolbar-row-secondary">
          <button
            type="button"
            className="rich-tool-btn"
            title="Horizontal divider"
            aria-label="Horizontal divider"
            onClick={() => editor?.chain().focus().setHorizontalRule().run()}
          >
            <DividerIcon />
          </button>
          <button
            type="button"
            className="rich-tool-btn"
            title="Clear formatting"
            aria-label="Clear formatting"
            onClick={() => editor?.chain().focus().unsetAllMarks().clearNodes().run()}
          >
            <ClearFormatIcon />
          </button>
          <button
            type="button"
            className={`rich-tool-btn${editor?.isActive("codeBlock") ? " active" : ""}`}
            title="Code block"
            aria-label="Code block"
            onClick={() => editor?.chain().focus().toggleCodeBlock().run()}
          >
            <CodeBlockIcon />
          </button>
        </div>

        {/* Contextual Table Controls */}
        {insideTable && editor && (
          <div className="rich-table-context">
            <span>Table:</span>
            <button type="button" onClick={() => editor.chain().focus().addRowAfter().run()}>+ Row</button>
            <button type="button" onClick={() => editor.chain().focus().deleteRow().run()}>- Row</button>
            <button type="button" onClick={() => editor.chain().focus().addColumnAfter().run()}>+ Col</button>
            <button type="button" onClick={() => editor.chain().focus().deleteColumn().run()}>- Col</button>
            <button type="button" className="danger" onClick={() => editor.chain().focus().deleteTable().run()}>Delete table</button>
          </div>
        )}
      </div>

      {/* Rich Editor Body */}
      <div className="rich-editor-surface">
        <EditorContent editor={editor} />
      </div>

      {/* Attachments Tray (shown when toggled or files queued) */}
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

      {/* Hidden input for Paperclip quick attach */}
      <input
        ref={paperclipInputRef}
        type="file"
        multiple
        accept={ACCEPT}
        className="sr-only-file-input"
        onChange={handlePaperclipFiles}
      />

      {/* Bottom Action Bar: Send, Discard, Paperclip */}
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
          <b>Ctrl+Enter</b> to send{isFullscreen ? " · Esc to minimize" : ""}
        </span>
      </div>
    </form>
  );

  if (isFullscreen) {
    return (
      <div
        className="rich-fullscreen-backdrop"
        role="dialog"
        aria-modal="true"
        aria-label="Expanded update/note composer"
        onMouseDown={(e) => {
          if (e.target === e.currentTarget) setIsFullscreen(false);
        }}
      >
        <div className="rich-fullscreen-shell">{composerForm}</div>
      </div>
    );
  }

  return composerForm;
}
