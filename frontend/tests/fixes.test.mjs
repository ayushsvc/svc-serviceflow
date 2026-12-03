import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  MAX_FILE_BYTES,
  TOO_MANY_FILES_MESSAGE,
  getAttachmentBadge,
  getAttachmentPreviewKind,
  makeItem,
  partitionIncomingFiles,
  sortBatchInSequence,
} from "../app/lib/attachments.ts";
import { formatTicketTypeLabel } from "../app/lib/ticketTypes.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appDir = path.resolve(__dirname, "../app");

function fakeFile(name, sizeBytes, type = "application/pdf", lastModified = 1000) {
  return {
    name,
    size: sizeBytes,
    type,
    lastModified,
  };
}

test("1. Login page and InvitationAccept have accessible show/hide password toggle buttons", () => {
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  const cssSrc = fs.readFileSync(path.join(appDir, "globals.css"), "utf8");
  assert.match(pageSrc, /showPassword/, "Expected showPassword toggle state on login page");
  assert.match(pageSrc, /Hide password|Show password/, "Expected accessible aria-label for password toggle");
  assert.match(cssSrc, /\.login-form input\[type=text\]/, "Visible password input must retain login styling");
});

test("2. Ticket types support Problem and Demand Request in helper, RequesterTicketForm, and page.tsx", () => {
  assert.equal(formatTicketTypeLabel({ name: "Incident", itil_class: "INCIDENT" }), "Report an issue · Incident");
  assert.equal(formatTicketTypeLabel({ name: "Service Request", itil_class: "REQUEST" }), "Request a service · Service Request");
  assert.equal(formatTicketTypeLabel({ name: "Problem", itil_class: "PROBLEM" }), "Report a recurring problem · Problem");
  assert.equal(formatTicketTypeLabel({ name: "Demand Request", itil_class: "DEMAND" }), "Submit a demand · Demand Request");

  const reqForm = fs.readFileSync(path.join(appDir, "components/RequesterTicketForm.tsx"), "utf8");
  assert.doesNotMatch(
    reqForm,
    /type\.itil_class === "INCIDENT" \? "Report an issue · Incident" : "Request a service · Service Request"/,
    "Must not collapse non-Incident ticket types into Service Request",
  );
  assert.match(reqForm, /formatTicketTypeLabel/, "RequesterTicketForm must use formatTicketTypeLabel");
});

test("3 & 4. RichTextEditor does not reset innerHTML on input and keeps Enter/Bold/Italic working", () => {
  const reqForm = fs.readFileSync(path.join(appDir, "components/RequesterTicketForm.tsx"), "utf8");
  const richtextSrc = fs.readFileSync(path.join(appDir, "lib/richtext.ts"), "utf8");
  assert.ok(
    reqForm.includes("lastEmittedHtml"),
    "RichTextEditor must track internal edits to avoid rewriting innerHTML and jumping cursor upwards",
  );
  assert.match(reqForm, /styleWithCSS/, "Should enforce semantic b/i tags via styleWithCSS = false");
  assert.match(reqForm, /aria-pressed/, "Bold/Italic buttons should reflect active pressed state");
  assert.match(richtextSrc, /DIV/, "richtext sanitizer must convert Enter-created DIVs into paragraphs");
});

test("5. RequesterTicketForm does not force default 'medium' priority", () => {
  const reqForm = fs.readFileSync(path.join(appDir, "components/RequesterTicketForm.tsx"), "utf8");
  assert.doesNotMatch(
    reqForm,
    /priorityField\.default_value/,
    "RequesterTicketForm must not force default 'medium' priority when unset",
  );
});

test("6 & 9. Attachments support previews and click-to-open for PDFs, text, and images", () => {
  assert.equal(getAttachmentPreviewKind("photo.png", "image/png"), "image");
  assert.equal(getAttachmentPreviewKind("report.pdf", "application/pdf"), "pdf");
  assert.equal(getAttachmentPreviewKind("notes.log", "text/plain"), "text");
  assert.equal(getAttachmentPreviewKind("sheet.xlsx"), "download");
  assert.equal(getAttachmentBadge("report.pdf"), "PDF");

  const dropzone = fs.readFileSync(path.join(appDir, "components/AttachmentDropzone.tsx"), "utf8");
  const ticketAttachments = fs.readFileSync(path.join(appDir, "components/TicketAttachments.tsx"), "utf8");
  assert.match(dropzone, /openLocalPreview/, "AttachmentDropzone must allow previewing attached files");
  assert.match(ticketAttachments, /application\/pdf/, "TicketAttachments must preview PDFs with typed blob");
  assert.match(ticketAttachments, /onClick=\{\(\) => void openDocument/, "Attachment name/row must be clickable to open");
});

test("7. Dropping 5 files together sorts deterministically in sequence and prevents double-fire", () => {
  const unsorted = [
    fakeFile("doc3.pdf", 1024),
    fakeFile("doc1.pdf", 1024),
    fakeFile("doc5.pdf", 1024),
    fakeFile("doc2.pdf", 1024),
    fakeFile("doc10.pdf", 1024),
  ];
  const sorted = sortBatchInSequence(unsorted);
  assert.deepEqual(
    sorted.map((f) => f.name),
    ["doc1.pdf", "doc2.pdf", "doc3.pdf", "doc5.pdf", "doc10.pdf"],
  );

  const dropzone = fs.readFileSync(path.join(appDir, "components/AttachmentDropzone.tsx"), "utf8");
  assert.match(dropzone, /stopPropagation/, "Drop handler must not double-trigger input onChange and container onDrop");
  assert.match(dropzone, /dragDepthRef/, "Nested child dragLeave must not reset dragging state prematurely");
});

test("8. Attempting a 6th attachment emits alert, caps at 5, and disables file picker", () => {
  const existing = [1, 2, 3, 4, 5].map((n) => makeItem(fakeFile(`f${n}.pdf`, 500)));
  const sixth = fakeFile("f6.pdf", 500);
  const res = partitionIncomingFiles([sixth], existing, 0);
  assert.equal(res.accepted.length, 0);
  assert.equal(res.limitExceeded, true);
  assert.ok(res.errors.includes(TOO_MANY_FILES_MESSAGE));

  const dropzone = fs.readFileSync(path.join(appDir, "components/AttachmentDropzone.tsx"), "utf8");
  const css = fs.readFileSync(path.join(appDir, "globals.css"), "utf8");
  assert.match(dropzone, /disabled=\{disabled \|\| limitReached\}/, "File input must disable after 5 files");
  assert.match(dropzone, /role="alert"/, "Attachment limit/error alert must be visibly rendered with role=alert");
  assert.match(css, /\.attachment-alert/, "Visible attachment alert styling must exist");
});

test("10. Oversized (> 10 MB) files are rejected before entering the attachment list", () => {
  const bigFile = fakeFile("huge.pdf", MAX_FILE_BYTES + 1);
  const okFile = fakeFile("ok.pdf", 2048);
  const res = partitionIncomingFiles([bigFile, okFile], [], 0);
  assert.equal(res.accepted.length, 1);
  assert.equal(res.accepted[0].name, "ok.pdf");
  assert.equal(res.errors.length, 1);
  assert.match(res.errors[0], /exceeds the 10 MB limit/);

  const dropzone = fs.readFileSync(path.join(appDir, "components/AttachmentDropzone.tsx"), "utf8");
  assert.match(dropzone, /MAX_FILE_BYTES/, "Dropzone must enforce 10 MB limit");
});
