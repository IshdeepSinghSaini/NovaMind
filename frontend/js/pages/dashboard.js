/*
 * dashboard.js - The home page after login.
 *
 * Everyone sees: a greeting with quick buttons, a few real numbers, what their role may read, and their
 * recent conversations. Admins also see usage numbers for the last 30 days and a system overview.
 *
 * Every number comes from a real API (documents, chat history, and for Admins the analytics API).
 * A number that cannot be loaded is left out; the page never shows an invented value.
 */

import { api, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, el, emptyState, levelBadge, loadInto, statusBadge } from "/js/ui.js";
import { formatDate, plural, timeAgo } from "/js/format.js";
import { icon } from "/js/icons.js";

const { user, content } = await initPage({ title: "Dashboard" });
const isAdmin = user.role === "Admin";
const firstName = (user.full_name || "").split(" ")[0] || "there";
const hour = new Date().getHours();
const greeting = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";

// ---------- greeting and quick buttons ----------
content.append(
  el("div", { class: "card hero" },
    el("div", { class: "hero-top" },
      el("div", {},
        el("h1", { text: `${greeting}, ${firstName}` }),
        el("p", { class: "muted", text: "Ask a question and NovaMind will answer from the company documents you are allowed to read." })),
      badge(user.role, "primary")),
    el("div", { class: "actions hero-actions" },
      el("a", { class: "btn btn-primary", href: "/chat.html" }, icon("chat", 18), "Ask a question"),
      el("a", { class: "btn", href: "/documents.html" }, icon("file", 18), "Browse documents"),
      isAdmin ? el("a", { class: "btn", href: "/upload.html" }, icon("upload", 18), "Upload document") : null)));

// ---------- the numbers ----------
const statRow = el("div", { class: "stat-row" });
content.append(statRow);

function tile(label, value, hint) {
  return el("div", { class: "stat-tile" },
    el("div", { class: "value", text: String(value) }), el("div", { class: "label", text: label }), hint ? el("div", { class: "muted small", text: hint }) : null);
}

(async () => {
  const seconds = (ms) => (ms === null || ms === undefined ? "-" : `${(ms / 1000).toFixed(1)} s`);
  const requests = [
    api.get("/api/documents" + query({ page_size: 1 })),
    api.get("/api/chat/conversations" + query({ page_size: 1 })),
    isAdmin ? api.get("/api/admin/analytics" + query({ days: 30 })) : Promise.resolve(null),
  ];
  const [documents, chats, usage] = await Promise.allSettled(requests);
  if (documents.status === "fulfilled") statRow.append(tile("Documents you can read", documents.value.total));
  if (chats.status === "fulfilled") statRow.append(tile("Your conversations", chats.value.total));
  if (usage.status === "fulfilled" && usage.value) {
    const o = usage.value.overview;
    statRow.append(
      tile("Questions asked", o.questions, "last 30 days"),
      tile("Answer rate", o.answer_rate === null ? "-" : `${o.answer_rate}%`, "questions that got an answer"),
      tile("Typical answer time", seconds(o.median_response_ms), "answered questions"));
  }
})();

// ---------- access and recent conversations ----------
const recent = el("div");
content.append(el("div", { class: "grid two" },
  el("div", { class: "card" },
    el("div", { class: "card-title" }, el("h2", { text: "Your access" })),
    el("div", { class: "chips" }, user.access_levels.map((level) => levelBadge(level))),
    el("p", { class: "hint", text: "You can read documents labelled with these access levels. Everything else stays hidden from you and from the AI." }),
    el("p", { class: "hint", text: user.last_login_at ? `Last sign-in: ${formatDate(user.last_login_at)}` : "" })),
  el("div", { class: "card" },
    el("div", { class: "card-title" }, el("h2", { text: "Recent conversations" }), el("a", { href: "/chat.html", text: "Open chat" })),
    recent)));

loadInto(recent, () => api.get("/api/chat/conversations" + query({ page_size: 5 })), (box, data) => {
  if (!data.conversations.length) {
    box.append(emptyState("No conversations yet", "Your questions and answers will appear here.",
      el("a", { class: "btn btn-primary", href: "/chat.html" }, "Ask your first question")));
    return;
  }
  box.append(el("ul", { class: "list" }, data.conversations.map((c) =>
    el("li", {}, el("a", { href: `/chat.html#c=${c.id}`, text: c.title }),
      el("span", { class: "muted small", text: `${plural(c.message_count, "message")} · ${timeAgo(c.updated_at)}` })))));
});

// ---------- administrators only: a real overview from the documents API ----------
if (isAdmin) {
  const overview = el("div");
  const uploads = el("div");
  content.append(
    el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "System overview" }),
      el("span", { class: "actions" }, el("a", { href: "/analytics.html", text: "Open analytics" }), el("a", { href: "/documents.html", text: "Manage documents" }))), overview),
    el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "Recent uploads" }), el("a", { class: "btn btn-sm", href: "/upload.html" }, icon("upload", 15), "Upload")), uploads),
  );

  loadInto(overview, async () => {
    const count = (status) => api.get("/api/documents" + query({ status, page_size: 1 })).then((d) => d.total);
    const [all, processed, failed, pending] = await Promise.all([count(""), count("processed"), count("failed"), count("pending")]);
    return { all, processed, failed, pending };
  }, (box, s) => {
    const stat = (label, value, kind) => el("div", { class: "stat" }, el("div", { class: "value", text: String(value) }), badge(label, kind));
    box.append(el("div", { class: "grid" }, stat("documents", s.all, "primary"), stat("processed", s.processed, "ok"),
      stat("failed", s.failed, s.failed ? "bad" : ""), stat("pending", s.pending, s.pending ? "warn" : "")));
    if (s.failed) {
      box.append(el("div", { class: "alert alert-error" }, `${plural(s.failed, "document")} failed to process. `,
        el("a", { href: "/documents.html?status=failed", text: "Review failed documents" })));
    }
  });

  loadInto(uploads, () => api.get("/api/documents" + query({ page_size: 5 })), (box, data) => {
    if (!data.documents.length) { box.append(emptyState("No documents yet", "Upload the first document to get started.")); return; }
    box.append(el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, ["Title", "Department", "Access", "Status", "Uploaded by", "When"].map((h) => el("th", { text: h })))),
      el("tbody", {}, data.documents.map((d) => el("tr", {},
        el("td", {}, el("div", { class: "title", text: d.title })), el("td", { text: d.department }), el("td", {}, levelBadge(d.access_level)),
        el("td", {}, statusBadge(d.processing_status)), el("td", { text: d.uploaded_by || "-" }), el("td", { class: "muted", text: timeAgo(d.created_at) })))))));
  });
}
