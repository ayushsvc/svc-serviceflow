"use client";

import { Dispatch, SetStateAction, useCallback, useEffect, useMemo, useRef, useState } from "react";
import AttachmentDropzone from "./AttachmentDropzone";
import { AttachmentItem } from "../lib/attachments";
import { sanitizedEditorHTML } from "../lib/richtext";
import { formatTicketTypeLabel } from "../lib/ticketTypes";

type RequesterField = {
  key: string;
  label: string;
  type: string;
  options: Record<string, unknown>;
  required: boolean;
  editable: boolean;
  default_value: unknown;
};

type RequesterFormSchema = {
  ticket_type_id: number;
  name: string;
  pages: Record<string, RequesterField[]>;
};

type RequesterTicketType = {
  id: number;
  name: string;
  itil_class: string;
};

type RequesterTicketFormProps = {
  ticketTypes: RequesterTicketType[];
  ticketType: string;
  onTicketTypeChange: (ticketType: string) => void;
  schema: RequesterFormSchema | null;
  values: Record<string, unknown>;
  onValuesChange: (values: Record<string, unknown>) => void;
  items: AttachmentItem[];
  setItems: Dispatch<SetStateAction<AttachmentItem[]>>;
  headers: Record<string, string>;
  createdTicketId: number | null;
};

function RichTextEditor({
  value,
  required,
  onChange,
  label,
}: {
  value: string;
  required: boolean;
  onChange: (value: string) => void;
  label: string;
}) {
  const editorRef = useRef<HTMLDivElement>(null);
  const lastEmittedHtml = useRef<string | null>(null);
  const [formats, setFormats] = useState({ bold: false, italic: false, list: false });

  const configureEditorCommands = useCallback(() => {
    try {
      document.execCommand("defaultParagraphSeparator", false, "p");
      document.execCommand("styleWithCSS", false, "false");
    } catch {
      // Ignore browsers that reject command configuration
    }
  }, []);

  const syncFormats = useCallback(() => {
    const editor = editorRef.current;
    if (!editor) return;
    const selection = document.getSelection();
    if (!selection || !selection.anchorNode || !editor.contains(selection.anchorNode)) return;
    try {
      setFormats({
        bold: document.queryCommandState("bold"),
        italic: document.queryCommandState("italic"),
        list: document.queryCommandState("insertUnorderedList"),
      });
    } catch {
      // Ignore queryCommandState failures
    }
  }, []);

  useEffect(() => {
    configureEditorCommands();
    document.addEventListener("selectionchange", syncFormats);
    return () => document.removeEventListener("selectionchange", syncFormats);
  }, [configureEditorCommands, syncFormats]);

  useEffect(() => {
    const editor = editorRef.current;
    if (!editor) return;
    if (lastEmittedHtml.current === value) return;
    const safeHTML = sanitizedEditorHTML(value);
    if (editor.innerHTML !== safeHTML) {
      editor.innerHTML = safeHTML;
    }
    lastEmittedHtml.current = value;
  }, [value]);

  function emitChange() {
    const editor = editorRef.current;
    if (!editor) return;
    const cleaned = sanitizedEditorHTML(editor.innerHTML);
    lastEmittedHtml.current = cleaned;
    onChange(cleaned);
  }

  function format(command: "bold" | "italic" | "insertUnorderedList") {
    const editor = editorRef.current;
    if (!editor) return;
    editor.focus();
    configureEditorCommands();
    document.execCommand(command, false);
    emitChange();
    syncFormats();
  }

  return (
    <div className="requester-richtext">
      <div className="requester-richtext-toolbar" role="toolbar" aria-label={`${label} formatting`}>
        <button
          type="button"
          className={formats.bold ? "is-active" : undefined}
          aria-label="Bold"
          aria-pressed={formats.bold}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => format("bold")}
        >
          <strong>B</strong>
        </button>
        <button
          type="button"
          className={formats.italic ? "is-active" : undefined}
          aria-label="Italic"
          aria-pressed={formats.italic}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => format("italic")}
        >
          <em>I</em>
        </button>
        <button
          type="button"
          className={formats.list ? "is-active" : undefined}
          aria-label="Bulleted list"
          aria-pressed={formats.list}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => format("insertUnorderedList")}
        >
          • List
        </button>
      </div>
      <div
        ref={editorRef}
        className="requester-richtext-editor"
        contentEditable
        suppressContentEditableWarning
        role="textbox"
        aria-label={label}
        aria-multiline="true"
        aria-required={required}
        onFocus={configureEditorCommands}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.ctrlKey && !event.metaKey) {
            event.stopPropagation();
          }
        }}
        onKeyUp={syncFormats}
        onMouseUp={syncFormats}
        onInput={() => {
          emitChange();
          syncFormats();
        }}
      />
    </div>
  );
}

export default function RequesterTicketForm({
  ticketTypes,
  ticketType,
  onTicketTypeChange,
  schema,
  values,
  onValuesChange,
  items,
  setItems,
  headers,
  createdTicketId,
}: RequesterTicketFormProps) {
  const fields = useMemo(
    () => Object.values(schema?.pages ?? {}).flat().filter((field) => field.editable),
    [schema],
  );
  const currentValues: Record<string, unknown> = values;

  function setFieldValue(key: string, value: unknown) {
    onValuesChange({ ...values, [key]: value });
  }

  function renderField(field: RequesterField) {
    const value = currentValues[field.key] ?? "";
    const widget = field.options.widget;
    if (widget === "attachments") {
      return (
        <AttachmentDropzone
          key={`${field.key}-${schema?.ticket_type_id}`}
          label={field.label}
          items={items}
          setItems={setItems}
          headers={headers}
          ticketId={createdTicketId}
        />
      );
    }

    if (field.type === "richtext") {
      return (
        <div className="requester-field-block" key={`${field.key}-${schema?.ticket_type_id}`}>
          <span className="requester-field-label">{field.label}{field.required ? " *" : ""}</span>
          <RichTextEditor
            value={String(value)}
            required={field.required}
            label={field.label}
            onChange={(next) => setFieldValue(field.key, next)}
          />
        </div>
      );
    }

    if (field.type === "select") {
      const choices = Array.isArray(field.options.choices) ? field.options.choices as unknown[] : [];
      const choiceLabels = field.options.choice_labels as Record<string, string> | undefined;
      return (
        <label key={`${field.key}-${schema?.ticket_type_id}`}>
          {field.label}
          <select
            value={String(value)}
            required={field.required}
            onChange={(event) => setFieldValue(field.key, event.target.value)}
          >
            <option value="">Select {field.label.toLowerCase()}</option>
            {choices.map((choice) => (
              <option key={String(choice)} value={String(choice)}>
                {choiceLabels?.[String(choice)] ?? String(choice)}
              </option>
            ))}
          </select>
        </label>
      );
    }

    if (field.type === "textarea") {
      return (
        <label key={`${field.key}-${schema?.ticket_type_id}`}>
          {field.label}
          <textarea value={String(value)} required={field.required} onChange={(event) => setFieldValue(field.key, event.target.value)} />
        </label>
      );
    }

    return (
      <label key={`${field.key}-${schema?.ticket_type_id}`}>
        {field.label}
        <input
          type={field.type === "number" ? "number" : "text"}
          value={String(value)}
          required={field.required}
          onChange={(event) => setFieldValue(field.key, field.type === "number" ? Number(event.target.value) : event.target.value)}
        />
      </label>
    );
  }

  return (
    <>
      <label>
        What do you need?
        <select value={ticketType} onChange={(event) => onTicketTypeChange(event.target.value)} required>
          <option value="">Select a request type</option>
          {ticketTypes.map((type) => (
            <option key={type.id} value={type.id}>
              {formatTicketTypeLabel(type)}
            </option>
          ))}
        </select>
        <small className="form-help">
          Choose Incident for an outage/fault, Service Request for access or hardware, Problem for recurring issues, or Demand Request for new capabilities.
        </small>
      </label>
      {schema
        ? <div className="requester-ticket-fields">{fields.map(renderField)}</div>
        : <p className="form-help">Loading the selected ticket form…</p>}
    </>
  );
}
