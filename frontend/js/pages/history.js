/*
 * history.js - Question history (administrators only, read-only).
 *
 * Every question anyone asked, with who asked it, how it ended and how long it took. It is how you find
 * out what people need, which questions the documents can not answer, and who tried to attack the
 * assistant. It shows QUESTIONS only: never the AI's answers, and the chats themselves stay private.
 */

import { api, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, clear, debounce, el, emptyState, errorAlert, loadingBlock, pagination } from "/js/ui.js";
import { formatDate, timeAgo } from "/js/format.js";
import { icon } from "/js/icons.js";

const PAGE_SIZE = 20;
const { content } = await initPage({ title: "Question history", adminOnly: true });
const state = { page: 1, q: "", user: "", status: "", role: "", from: "", to: "" };

const OUTCOME = {
  answered: ["Answered", "ok"],
  no_context: ["No answer found", "warn"],
  blocked: ["Blocked", "bad"],
  error: ["Error", "bad"],
};

let roleNames;
try {
  roleNames = (await api.get("/api/users/options")).roles.map((r) => r.name);
} catch (error) {
  content.append(errorAlert(error.message));
  throw error;
}

// ------------------------------------------------------------------- toolbar --

function textBox(label, placeholder, key) {
  const input = el("input", { class: "input", type: "search", placeholder, "aria-label": label });
  input.addEventListener("input", debounce(() => { state[key] = input.value.trim(); state.page = 1; load(); }, 300));
  return input;
}

function dropdown(label, options, key) {
  const select = el("select", { class: "select", "aria-label": label }, options.map(([value, text]) => el("option", { value, text })));
  select.addEventListener("change", () => { state[key] = select.value; state.page = 1; load(); });
  return select;
}

function dateBox(label, key) {
  const input = el("input", { class: "input", type: "date", "aria-label": label });
  input.addEventListener("change", () => { state[key] = input.value; state.page = 1; load(); });
  return el("label", { class: "inline" }, label, input);
}

const filters = el("div", { class: "toolbar" },
  el("div", { class: "grow" }, textBox("Search the question text", "Search the question text", "q")),
  textBox("Person", "Person", "user"),
  dropdown("Outcome", [["", "All outcomes"], ...Object.entries(OUTCOME).map(([value, [text]]) => [value, text])], "status"),
  dropdown("Role", [["", "All roles"], ...roleNames.map((r) => [r, r])], "role"),
  dateBox("From", "from"), dateBox("To", "to"),
  el("button", { type: "button", class: "btn", onclick: () => load() }, icon("refresh", 16), "Refresh"));

const tableBox = el("div");
content.append(
  el("div", { class: "page-head" }, el("div", {}, el("h1", { text: "Question history" }),
    el("p", { text: "Every question that was asked, newest first. Only the questions are shown, never the answers. Dates are UTC days." }))),
  filters, tableBox);

// ---------------------------------------------------------------------- list --

async function load() {
  clear(tableBox).append(loadingBlock("Loading questions..."));
  try {
    const data = await api.get("/api/admin/queries" + query({ ...state, page_size: PAGE_SIZE }));
    if (!data.queries.length && state.page > 1) { state.page = Math.max(1, data.total_pages); return load(); }
    render(data);
  } catch (error) {
    clear(tableBox).append(errorAlert(error.message, load));
  }
}

function render(data) {
  clear(tableBox);
  if (!data.queries.length) {
    const filtered = state.q || state.user || state.status || state.role || state.from || state.to;
    tableBox.append(emptyState(filtered ? "No questions match" : "No questions yet", filtered ? "Try removing a filter." : "Questions appear here as soon as people use the chat."));
    return;
  }
  const heads = [["When", ""], ["Person", ""], ["Question", ""], ["Outcome", ""], ["Passages", "num"], ["Answer time", "num"]];
  tableBox.append(
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, heads.map(([h, cls]) => el("th", { class: cls, text: h })))),
      el("tbody", {}, data.queries.map(row)))),
    pagination(data, data.queries.length, "question", (page) => { state.page = page; load(); }));
}

function row(q) {
  const [label, kind] = OUTCOME[q.status] || [q.status, ""];
  return el("tr", {},
    el("td", { class: "muted nowrap", title: formatDate(q.created_at), text: timeAgo(q.created_at) }),
    el("td", {}, q.user
      ? el("div", {}, el("div", { class: "title", text: q.user.full_name }), badge(q.user.role || "no role", ""))
      : el("span", { class: "muted", text: "Deleted account" })),
    el("td", { class: "wrap" }, q.question,
      q.searched_as ? el("div", { class: "muted small", text: `Searched as: ${q.searched_as}` }) : null),
    el("td", {}, badge(label, kind)),
    el("td", { class: "num", text: String(q.chunks_found) }),
    el("td", { class: "num muted", text: q.response_time_ms === null ? "-" : q.response_time_ms >= 1000 ? `${(q.response_time_ms / 1000).toFixed(1)} s` : `${q.response_time_ms} ms` }));
}

load();
