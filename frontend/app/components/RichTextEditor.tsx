"use client";

import {
  ChangeEvent,
  FormEvent,
  MutableRefObject,
  ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { Editor, EditorContent, Extension, useEditor } from "@tiptap/react";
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
import { MAX_FILE_BYTES } from "../lib/attachments";
import { getImageFilesFromClipboard } from "../lib/clipboard";
import { PendingInlineImageMap, revokePendingInlineBlobs } from "../lib/inlineImages";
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
  PlusIcon,
  QUICK_EMOJIS,
  QuoteIcon,
  TableIcon,
  TextFormatIcon,
} from "./ReplyToolbarIcons";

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

export type RichTextEditorProps = {
  value: string;
  onChange: (html: string) => void;
  placeholder?: string;
  ariaLabel?: string;
  className?: string;
  isPrivate?: boolean;
  showMacros?: boolean;
  showQuickInsert?: boolean;
  disabled?: boolean;
  required?: boolean;
  onSubmitShortcut?: () => void;
  inlineImagesRef?: MutableRefObject<PendingInlineImageMap>;
  onInlineError?: (message: string) => void;
  fullscreenAriaLabel?: string;
  topSlot?: ReactNode;
  bottomSlot?: ReactNode;
};

export default function RichTextEditor({
  value,
  onChange,
  placeholder = "Write details…",
  ariaLabel = "Rich text editor",
  className = "",
  isPrivate = false,
  showMacros = false,
  showQuickInsert = true,
  disabled = false,
  required = false,
  onSubmitShortcut,
  inlineImagesRef,
  onInlineError,
  fullscreenAriaLabel = "Expanded rich text editor",
  topSlot,
  bottomSlot,
}: RichTextEditorProps) {
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [openMenu, setOpenMenu] = useState<MenuKey>(null);
  const [inlineError, setInlineError] = useState("");
  const [linkUrl, setLinkUrl] = useState("");
  const [linkText, setLinkText] = useState("");
  const [imageUrl, setImageUrl] = useState("");
  const [tableHover, setTableHover] = useState<{ rows: number; cols: number }>({ rows: 3, cols: 3 });
  const [, setRenderTick] = useState(0);

  const toolbarRef = useRef<HTMLDivElement>(null);
  const inlineImageInputRef = useRef<HTMLInputElement>(null);
  const localInlineImagesRef = useRef<PendingInlineImageMap>(new Map());
  const pendingMapRef = inlineImagesRef ?? localInlineImagesRef;
  const editorRef = useRef<Editor | null>(null);
  const lastEmittedHtmlRef = useRef<string | null>(null);
  const onChangeRef = useRef(onChange);
  const onSubmitShortcutRef = useRef(onSubmitShortcut);
  const onInlineErrorRef = useRef(onInlineError);

  onChangeRef.current = onChange;
  onSubmitShortcutRef.current = onSubmitShortcut;
  onInlineErrorRef.current = onInlineError;

  const reportError = useCallback((msg: string) => {
    setInlineError(msg);
    onInlineErrorRef.current?.(msg);
  }, []);

  const insertInlineImageFile = useCallback(
    (file: File, targetEditor: Editor | null) => {
      if (!targetEditor || disabled) return;
      const extLower = file.name.toLowerCase();
      const validType =
        ALLOWED_INLINE_IMAGE_TYPES.has(file.type.toLowerCase()) ||
        extLower.endsWith(".png") ||
        extLower.endsWith(".jpg") ||
        extLower.endsWith(".jpeg");
      if (!validType) {
        reportError("Inline images must be PNG or JPG files.");
        return;
      }
      if (file.size <= 0 || file.size > MAX_FILE_BYTES) {
        reportError("Inline image must be non-empty and under 10 MB.");
        return;
      }
      const blobUrl = URL.createObjectURL(file);
      pendingMapRef.current.set(blobUrl, file);
      targetEditor.chain().focus().setImage({ src: blobUrl, alt: file.name }).run();
      reportError("");
    },
    [disabled, pendingMapRef, reportError],
  );

  const editor = useEditor({
    immediatelyRender: false,
    editable: !disabled,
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
        placeholder,
      }),
    ],
    editorProps: {
      attributes: {
        class: "rich-editor-prosemirror",
        "aria-label": ariaLabel,
        "aria-required": required ? "true" : "false",
      },
      handleKeyDown: (_view, event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
          if (onSubmitShortcutRef.current) {
            event.preventDefault();
            onSubmitShortcutRef.current();
            return true;
          }
          return false;
        }
        return false;
      },
      handlePaste: (_view, event) => {
        const images = getImageFilesFromClipboard(event.clipboardData);
        if (!images.length) return false;
        event.preventDefault();
        event.stopPropagation();
        for (const img of images) {
          insertInlineImageFile(img, editorRef.current);
        }
        return true;
      },
    },
    onUpdate: ({ editor: activeEditor }) => {
      const rawHtml = activeEditor.getHTML();
      const hasMeaningful = htmlToPlainText(rawHtml).length > 0 || rawHtml.includes("<img ");
      const cleaned = hasMeaningful ? sanitizedEditorHTML(rawHtml) : "";
      lastEmittedHtmlRef.current = cleaned;
      onChangeRef.current(cleaned);
      setRenderTick((t) => (t + 1) % 10000);
    },
    onSelectionUpdate: () => {
      setRenderTick((t) => (t + 1) % 10000);
    },
  });

  editorRef.current = editor;

  useEffect(() => {
    if (!editor) return;
    editor.setEditable(!disabled);
  }, [editor, disabled]);

  useEffect(() => {
    if (!editor) return;
    const placeholderExt = editor.extensionManager.extensions.find((ext) => ext.name === "placeholder");
    if (placeholderExt && placeholderExt.options.placeholder !== placeholder) {
      placeholderExt.options.placeholder = placeholder;
      editor.view.dispatch(editor.state.tr);
    }
  }, [editor, placeholder]);

  useEffect(() => {
    if (!editor) return;
    if (lastEmittedHtmlRef.current === value) return;
    const safeHtml = sanitizedEditorHTML(value);
    const incomingEmpty = !safeHtml || safeHtml === "<p></p>";
    if (incomingEmpty && editor.isEmpty) {
      lastEmittedHtmlRef.current = value;
      return;
    }
    if (editor.getHTML() !== safeHtml) {
      editor.commands.setContent(incomingEmpty ? "" : safeHtml, false);
    }
    lastEmittedHtmlRef.current = value;
  }, [editor, value]);

  // Clean up component-owned blob URLs on unmount if parent did not supply inlineImagesRef
  useEffect(() => {
    if (inlineImagesRef) return undefined;
    const localMap = localInlineImagesRef.current;
    return () => revokePendingInlineBlobs(localMap);
  }, [inlineImagesRef]);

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
        event.stopPropagation();
        setOpenMenu(null);
      } else if (isFullscreen) {
        event.stopPropagation();
        setIsFullscreen(false);
      }
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown, true);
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
    event.stopPropagation();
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
    event.stopPropagation();
    if (!editor) return;
    const trimmed = imageUrl.trim();
    if (!/^https?:\/\//i.test(trimmed)) {
      reportError("Image URL must start with http:// or https://");
      return;
    }
    editor.chain().focus().setImage({ src: trimmed, alt: "Embedded image" }).run();
    reportError("");
    setOpenMenu(null);
  }

  function handleInlineImageFileChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || !editor) return;
    insertInlineImageFile(file, editor);
    setOpenMenu(null);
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

  const currentAlign: "left" | "center" | "right" | "justify" = editor?.isActive({ textAlign: "center" })
    ? "center"
    : editor?.isActive({ textAlign: "right" })
      ? "right"
      : editor?.isActive({ textAlign: "justify" })
        ? "justify"
        : "left";

  const insideTable = editor?.isActive("table") ?? false;

  const editorBox = (
    <div
      className={`reply-box rich-composer${isPrivate ? " is-private" : ""}${isFullscreen ? " is-fullscreen" : ""}${className ? ` ${className}` : ""}`}
    >
      {topSlot}

      {/* 2-Row Rich Text Toolbar */}
      <div className="rich-toolbar" ref={toolbarRef} role="toolbar" aria-label="Formatting options">
        <div className="rich-toolbar-row">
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

          {/* Alignment */}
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

          {/* Bullet List */}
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

          {/* Numbered List */}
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

          {/* Quote */}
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
                        e.stopPropagation();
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
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        e.stopPropagation();
                        applyLink(e);
                      }
                    }}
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
                        e.stopPropagation();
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

          {/* Canned Macros */}
          {showMacros && (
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

          {/* Quick Insert */}
          {showQuickInsert && (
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
                  {showMacros && (
                    <>
                      <button type="button" role="menuitem" onClick={() => insertQuickSnippet("timestamp")}>Timestamp header</button>
                      <button type="button" role="menuitem" onClick={() => insertQuickSnippet("checklist")}>Verification checklist</button>
                    </>
                  )}
                  <button type="button" role="menuitem" onClick={() => insertQuickSnippet("code")}>Code block</button>
                  <button type="button" role="menuitem" onClick={() => insertQuickSnippet("divider")}>Horizontal divider</button>
                </div>
              )}
            </div>
          )}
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

      {!onInlineError && inlineError && <p className="error rich-composer-error" role="alert">{inlineError}</p>}
      {bottomSlot}
    </div>
  );

  if (isFullscreen) {
    return (
      <div
        className="rich-fullscreen-backdrop"
        role="dialog"
        aria-modal="true"
        aria-label={fullscreenAriaLabel}
        onMouseDown={(e) => {
          if (e.target === e.currentTarget) setIsFullscreen(false);
        }}
      >
        <div className="rich-fullscreen-shell">{editorBox}</div>
      </div>
    );
  }

  return editorBox;
}
