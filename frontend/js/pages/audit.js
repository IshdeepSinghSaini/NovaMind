/*
 * audit.js - The audit log (administrators only, read-only).
 *
 * The security trail: who signed in, who uploaded or deleted a document, who was refused, which
 * questions and answers were stopped, who changed an account. Nothing on this page can edit or
 * delete an entry, and neither can any API: a log that can be changed is not evidence.
 * Entries never contain passwords or tokens.
 */

import { api, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, clear, debounce, el, emptyState, errorAlert, loadingBlock, openModal, pagination } from "/js/ui.js";
import { formatDate, timeAgo } from "/js/format.js";
import { icon } from "/js/icons.js";

const PAGE_SIZE = 25;
const { content } = await initPage({ title: "Audit log", adminOnly: true });
const state = { page: 1, action: "", user: "", from: "", to: "" };

// Plain-English names for the action codes, and how alarming each one is (bad = worth a look).
const ACTIONS = {
  LOGIN_SUCCESS: ["Signed in", ""],
  LOGIN_FAILED: ["Failed sign-in", "warn"],
  LOGIN_BLOCKED_INACTIVE: ["Sign-in blocked (account switched off)", "warn"],
  LOGOUT: ["Signed out", ""],
  ACCESS_DENIED: ["Access denied", "bad"],
  RATE_LIMITED: ["Too many requests", "warn"],
  DOCUMENT_UPLOADED: ["Document uploaded", "info"],
  DOCUMENT_UPLOAD_REJECTED: ["Upload rejected", "warn"],
  DOCUMENT_UPDATED: ["Document edited", "info"],
  DOCUMENT_REPROCESSED: ["Document processed again", "info"],
  DOCUMENT_REPLACED: ["Document file replaced", "info"],
  DOCUMENT_DELETED: ["Document deleted", "warn"],
  DOCUMENT_VIEWED: ["Document opened", ""],
  QUESTION_BLOCKED: ["Question blocked (attack)", "bad"],
  DOCUMENT_INJECTION_QUARANTINED: ["Poisoned document text left out", "bad"],
  ANSWER_FAILED: ["AI answer failed", "warn"],
  ANSWER_BLOCKED: ["AI answer discarded", "bad"],
  ANSWER_REDACTED: ["Secret removed from an answer", "warn"],
  FOLLOWUP_REWRITE_REJECTED: ["Unsafe follow-up rewrite thrown away", "bad"],
  USER_CREATED: ["User created", "info"],
  USER_UPDATED: ["User renamed", "info"],
  USER_ROLE_CHANGED: ["Role changed", "warn"],
  USER_DEACTIVATED: ["Account switched off", "warn"],
  USER_ACTIVATED: ["Account switched on", "info"],
  USER_PASSWORD_RESET: ["Password reset by an administrator", "warn"],
  PASSWORD_CHANGED: ["Password changed", "info"],
};
const describe = (code) => (ACTIONS[code] || [code.toLowerCase().replaceAll("_", " "), ""]);

// ------------------------------------------------------------------- toolbar --

const actionSelect = el("select", { class: "select", "aria-label": "Action" }, el("option", { value: "", text: "All actions" }));
actionSelect.addEventListener("change", () => { state.action = actionSelect.value; state.page = 1; load(); });

const userInput = el("input", { class: "input", type: "search", placeholder: "Person", "aria-label": "Person" });
userInput.addEventListener("input", debounce(() => { state.user = userInput.value.trim(); state.page = 1; load(); }, 300));

function dateBox(label, key) {
  const input = el("input", { class: "input", type: "date", "aria-label": label });
  input.addEventListener("change", () => { state[key] = input.value; state.page = 1; load(); });
  return el("label", { class: "inline" }, label, input);
}

const tableBox = el("div");
content.append(
  el("div", { class: "page-head" }, el("div", {}, el("h1", { text: "Audit log" }),
    el("p", { text: "Important actions and security events, newest first. This log is read-only. Dates are UTC days." }))),
  el("div", { class: "toolbar" }, actionSelect, el("div", { class: "grow" }, userInput), dateBox("From", "from"), dateBox("To", "to"),
    el("button", { type: "button", class: "btn", onclick: () => load() }, icon("refresh", 16), "Refresh")),
  tableBox);

let actionsLoaded = false;
function fillActions(actions) {
  if (actionsLoaded) return;
  actionsLoaded = true;
  for (const code of actions) actionSelect.append(el("option", { value: code, text: `${describe(code)[0]} (${code})` }));
}

// ---------------------------------------------------------------------- list --

async function load() {
  clear(tableBox).append(loadingBlock("Loading the audit log..."));
  try {
    const data = await api.get("/api/admin/audit" + query({ ...state, page_size: PAGE_SIZE }));
    if (!data.entries.length && state.page > 1) { state.page = Math.max(1, data.total_pages); return load(); }
    fillActions(data.actions);
    render(data);
  } catch (error) {
    clear(tableBox).append(errorAlert(error.message, load));
  }
}

function render(data) {
  clear(tableBox);
  if (!data.entries.length) {
    const filtered = state.action || state.user || state.from || state.to;
    tableBox.append(emptyState(filtered ? "No entries match" : "The audit log is empty", filtered ? "Try removing a filter." : "Entries appear as people use the system."));
    return;
  }
  tableBox.append(
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, ["When", "Person", "Action", "About", "From", ""].map((h) => el("th", { text: h })))),
      el("tbody", {}, data.entries.map(row)))),
    pagination(data, data.entries.length, "event", (page) => { state.page = page; load(); }));
}

const who = (entry) => (entry.user ? entry.user.full_name : "Not signed in / unknown");

function row(entry) {
  const [label, kind] = describe(entry.action);
  return el("tr", {},
    el("td", { class: "muted nowrap", title: formatDate(entry.created_at), text: timeAgo(entry.created_at) }),
    el("td", {}, entry.user
      ? el("div", {}, el("div", { class: "title", text: entry.user.full_name }), el("div", { class: "muted small", text: entry.user.role || "" }))
      : el("span", { class: "muted", text: "Not signed in / unknown" })),
    el("td", {}, badge(label, kind)),
    el("td", { class: "muted", text: entry.resource_type ? `${entry.resource_type}${entry.resource_id ? ` #${entry.resource_id}` : ""}` : "-" }),
    el("td", { class: "muted mono small", text: entry.ip_address || "-" }),
    el("td", { class: "actions-cell" }, el("button", { type: "button", class: "btn btn-sm", onclick: () => showEntry(entry) }, "Details")));
}

function showEntry(entry) {
  const [label] = describe(entry.action);
  const line = (name, value) => [el("dt", { text: name }), el("dd", {}, value)];
  const modal = openModal({
    title: label,
    wide: true,
    body: el("div", {},
      el("dl", { class: "details" },
        line("When", formatDate(entry.created_at)), line("Action code", el("span", { class: "mono", text: entry.action })),
        line("Person", who(entry) + (entry.user ? ` (@${entry.user.username}, ${entry.user.role || "no role"})` : "")),
        line("About", entry.resource_type ? `${entry.resource_type}${entry.resource_id ? ` #${entry.resource_id}` : ""}` : "-"),
        line("Address", entry.ip_address || "-")),
      el("h3", { text: "Details" }),
      entry.details ? el("pre", { class: "json", text: JSON.stringify(entry.details, null, 2) }) : el("p", { class: "muted", text: "No extra details." })),
    footer: [el("button", { type: "button", class: "btn btn-primary", onclick: () => modal.close() }, "Close")],
  });
}

load();
