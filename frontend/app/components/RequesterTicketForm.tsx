"use client";

import { Dispatch, MutableRefObject, SetStateAction, useMemo } from "react";
import AttachmentDropzone from "./AttachmentDropzone";
import RichTextEditor from "./RichTextEditor";
import { AttachmentItem } from "../lib/attachments";
import { PendingInlineImageMap } from "../lib/inlineImages";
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
  inlineImagesRef?: MutableRefObject<PendingInlineImageMap>;
  inlineImageCount?: number;
  disabled?: boolean;
  onInlineError?: (message: string) => void;
};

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
  inlineImagesRef,
  inlineImageCount = 0,
  disabled = false,
  onInlineError,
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
          existingCount={inlineImageCount}
          disabled={disabled}
        />
      );
    }

    if (field.type === "richtext") {
      return (
        <div className="requester-field-block create-richtext-field" key={`${field.key}-${schema?.ticket_type_id}`}>
          <span className="requester-field-label">{field.label}{field.required ? " *" : ""}</span>
          <RichTextEditor
            value={String(value)}
            required={field.required}
            ariaLabel={field.label}
            placeholder="Describe the issue or service you need."
            showMacros={false}
            showQuickInsert
            disabled={disabled}
            inlineImagesRef={inlineImagesRef}
            onInlineError={onInlineError}
            fullscreenAriaLabel={`Expanded ${field.label.toLowerCase()} editor`}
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
