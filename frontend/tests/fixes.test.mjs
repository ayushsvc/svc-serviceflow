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

test("3 & 4. RichTextEditor preserves cursor on edit via Tiptap lastEmittedHtmlRef and sanitizes HTML", () => {
  const reqForm = fs.readFileSync(path.join(appDir, "components/RequesterTicketForm.tsx"), "utf8");
  const rteSrc = fs.readFileSync(path.join(appDir, "components/RichTextEditor.tsx"), "utf8");
  const richtextSrc = fs.readFileSync(path.join(appDir, "lib/richtext.ts"), "utf8");
  assert.match(reqForm, /<RichTextEditor/, "RequesterTicketForm must use RichTextEditor");
  assert.ok(
    rteSrc.includes("lastEmittedHtmlRef"),
    "RichTextEditor must track lastEmittedHtmlRef to avoid overwriting editor content on user input",
  );
  assert.match(rteSrc, /aria-pressed/, "Formatting controls in RichTextEditor must expose aria-pressed");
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

test("11. Workspace switcher does not duplicate Overview with 'Workspace overview'", () => {
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  assert.doesNotMatch(
    pageSrc,
    /<span>Workspace overview<\/span>/,
    "Duplicate Workspace overview menuitem must be removed",
  );
});

test("12. Change Calendar is excluded from Requester navigation and route rendering", () => {
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  assert.match(
    pageSrc,
    /!requesterAccess[\s\S]*label:\s*"Change Calendar"/,
    "Change Calendar nav entry must be gated behind !requesterAccess",
  );
  assert.match(
    pageSrc,
    /!requesterAccess && activeNav === "Change Calendar"/,
    "Change Calendar panel render must be gated behind !requesterAccess",
  );
});

test("13. Unsaved attachment confirmation uses exact requested wording", () => {
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  assert.ok(
    pageSrc.includes("Some attachments are not saved. Are you sure you want to leave without saving them?"),
    "closeCreate must show exact unsaved attachments prompt",
  );
});

test("14. ReplyComposer hides staff-only macros and requester labels on the requester side", () => {
  const composerSrc = fs.readFileSync(path.join(appDir, "components/ReplyComposer.tsx"), "utf8");
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  assert.match(composerSrc, /staff\??:\s*boolean/, "ReplyComposer must accept staff prop");
  assert.match(composerSrc, /showMacros=\{staff\}/, "ReplyComposer must pass showMacros={staff}");
  assert.match(composerSrc, /topSlot=\{\s*staff \? \(\s*<div className="reply-type"/, "ReplyComposer must only render staff reply-type bar when staff is true");
  assert.match(pageSrc, /<ReplyComposer[^>]*staff=\{!requesterAccess\}/, "page.tsx must pass staff={!requesterAccess} to ReplyComposer");
});

test("15. Ticket list and calendar descriptions strip HTML tags cleanly", async () => {
  const richtextModule = await import("../app/lib/richtext.ts");
  assert.equal(typeof richtextModule.htmlToPlainText, "function", "richtext.ts must export htmlToPlainText");
  assert.equal(
    richtextModule.htmlToPlainText("<p><i><b>While creating</b> the purchase &amp; invoice</i></p>"),
    "While creating the purchase & invoice",
  );
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  const calendarSrc = fs.readFileSync(path.join(appDir, "components/ChangeCalendarPanel.tsx"), "utf8");
  assert.match(pageSrc, /htmlToPlainText\(ticket\.description\)/, "Ticket list must strip HTML via htmlToPlainText");
  assert.match(calendarSrc, /htmlToPlainText\(t\.description/, "ChangeCalendarPanel must strip HTML via htmlToPlainText");
});

test("16. ChangeCalendarPanel defaults to current date and supports team/assignee selection for RFCs", () => {
  const calendarSrc = fs.readFileSync(path.join(appDir, "components/ChangeCalendarPanel.tsx"), "utf8");
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  assert.doesNotMatch(calendarSrc, /new Date\(2026,\s*10,\s*25\)/, "ChangeCalendarPanel must not hardcode November 2026");
  assert.doesNotMatch(calendarSrc, /useState\("2026-11-26"\)/, "ChangeCalendarPanel must not hardcode 2026-11-26 schedule date");
  assert.match(calendarSrc, /teams\??:\s*Array/, "ChangeCalendarPanel should accept teams prop for RFC routing");
  assert.match(pageSrc, /<ChangeCalendarPanel[^>]*teams=\{groups\}/, "page.tsx should pass groups to ChangeCalendarPanel");
});

test("17. Activity timeline displays actor names and full date-time stamps, and NotificationBell supports activity kinds", () => {
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  const bellSrc = fs.readFileSync(path.join(appDir, "components/NotificationBell.tsx"), "utf8");
  assert.doesNotMatch(
    pageSrc,
    /<dt>Opened<\/dt><dd>\{new Date\(selected\.opened_at\)\.toLocaleDateString\(\)\}<\/dd>/,
    "Opened metadata must include time via toLocaleString(), not date-only toLocaleDateString()",
  );
  assert.match(pageSrc, /item\.actor_name/, "Timeline entries should display actor_name");
  assert.match(bellSrc, /"created"|case "assigned"|case "activity"/, "NotificationBell must handle activity notification kinds");
});

test("18. ChangeCalendarPanel documents 10-char description minimum and handles array validation details", () => {
  const calendarSrc = fs.readFileSync(path.join(appDir, "components/ChangeCalendarPanel.tsx"), "utf8");
  assert.match(calendarSrc, /10 characters/i, "ChangeCalendarPanel must show 10-character minimum hint when scope is filled");
  assert.match(calendarSrc, /Array\.isArray\(errData\??\.detail\)/, "ChangeCalendarPanel must cleanly format array 422 details");
});

test("19. Main Tickets view excludes CHANGE RFCs by default unless explicitly filtered by type", () => {
  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  assert.match(
    pageSrc,
    /!requesterAccess && activeFilters\.type\.length === 0[\s\S]*filterParams\.append\("exclude_type",\s*"CHANGE"\)/,
    "loadTickets must pass exclude_type=CHANGE when no Type filter is active",
  );
  assert.match(
    pageSrc,
    /loaded\.type === "CHANGE" && !requesterAccess \? "Change Calendar" : "Tickets"/,
    "Opening a CHANGE ticket notification should route staff to Change Calendar",
  );
});

test("20. Ticket table SLA cell uses real solved/closed timestamp, working remainingMinutes, and quickUpdateStatus wires SLAModal", async () => {
  const { formatTimeRemaining } = await import("../app/lib/slaFormat.ts");
  // Solved ticket with valid solved timestamp before due date must report Met
  assert.deepEqual(
    formatTimeRemaining("2026-06-01T17:00:00Z", "2026-06-01T10:00:00Z", false, true),
    { text: "Met", status: "met" },
  );
  // Solved ticket without solved timestamp must still report Met rather than NaN-Breached
  assert.deepEqual(
    formatTimeRemaining("2026-06-01T17:00:00Z", undefined, false, true),
    { text: "Met", status: "met" },
  );
  // Working-minutes remaining overrides wall-clock math cleanly
  assert.deepEqual(
    formatTimeRemaining("2026-06-05T17:00:00Z", undefined, false, false, 150, "on_track"),
    { text: "2h 30m left", status: "on_track" },
  );

  const pageSrc = fs.readFileSync(path.join(appDir, "page.tsx"), "utf8");
  const detailsSrc = fs.readFileSync(path.join(appDir, "components/TicketDetailsTab.tsx"), "utf8");
  assert.doesNotMatch(pageSrc, /solvedAt=\{[^\}]*"resolved"/, "Must never pass literal 'resolved' into solvedAt");
  assert.match(pageSrc, /setQuickBreachTarget/, "quickUpdateStatus must open SLAModal on breach-code 400");
  assert.match(detailsSrc, /slaState\(ticket\.ttr_due_at,\s*ticket\.solved_at \?\? ticket\.closed_at,\s*ticket\.sla_paused\)/);
});

test("21. Cloudflare Worker sets edge security headers and avoids 24/7 keep-alive cron burn", async () => {
  const wranglerSrc = fs.readFileSync(path.resolve(__dirname, "../wrangler.toml"), "utf8");
  const edgeHeadersSrc = fs.readFileSync(path.resolve(__dirname, "../public/_headers"), "utf8");
  const workerMod = await import("../worker.js");
  assert.doesNotMatch(
    wranglerSrc,
    /^\s*crons\s*=\s*\[\s*"\*\/10\b/m,
    "wrangler.toml must not run a 10-minute 24/7 keep-alive cron that burns serverless DB quota",
  );
  assert.match(edgeHeadersSrc, /X-Content-Type-Options:\s*nosniff/);
  assert.match(edgeHeadersSrc, /X-Frame-Options:\s*DENY/);
  assert.match(edgeHeadersSrc, /Content-Security-Policy:\s*frame-ancestors 'none'/);
  const res = await workerMod.default.fetch(
    new Request("https://svc-serviceflow.ayush-8a3.workers.dev/"),
    {
      ASSETS: {
        fetch: async () => new Response("<html>ok</html>", { status: 200, headers: { "Content-Type": "text/html" } }),
      },
    },
  );
  assert.equal(res.headers.get("X-Content-Type-Options"), "nosniff");
  assert.equal(res.headers.get("X-Frame-Options"), "DENY");
  assert.match(res.headers.get("Content-Security-Policy") ?? "", /frame-ancestors 'none'/);
  assert.match(res.headers.get("Strict-Transport-Security") ?? "", /max-age=/);
});
