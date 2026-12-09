/*
 * dashboard.js - The home page after login.
 * Everyone sees: a shortcut to the chat, what they may read, their recent conversations.
 * Admins also see a small system overview built from the real documents API
 * (full charts and analytics come with the Analytics page).
 */

import { api, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, el, emptyState, levelBadge, loadInto, statusBadge } from "/js/ui.js";
import { formatDate, plural, timeAgo } from "/js/format.js";
import { icon } from "/js/icons.js";

const { user, content } = await initPage({ title: "Dashboard" });
const firstName = (user.full_name || "").split(" ")[0] || "there";

content.append(
  el("div", { class: "page-head" },
    el("div", {}, el("h1", { text: `Welcome, ${firstName}` }), el("p", { text: "Ask a question and NovaMind will answer from the company documents you are allowed to read." })),
    el("a", { class: "btn btn-primary", href: "/chat.html" }, icon("chat", 18), "Ask NovaMind")),
);

// ---------- the three small cards ----------
const documentsCount = el("div", { class: "stat" });
content.append(el("div", { class: "grid" },
  el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "Your access" })),
    el("div", { class: "chips" }, user.access_levels.map((level) => levelBadge(level))),
    el("p", { class: "hint", text: "You can read documents labelled with these access levels. Everything else stays hidden from you and from the AI." })),
  el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "Documents you can read" })), documentsCount,
    el("a", { href: "/documents.html", text: "Browse documents" })),
  el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "Role" })),
    el("div", {}, badge(user.role, "primary")),
    el("p", { class: "hint", text: user.last_login_at ? `Last sign-in: ${formatDate(user.last_login_at)}` : "" })),
));

loadInto(documentsCount, () => api.get("/api/documents" + query({ page_size: 1 })), (box, data) => {
  box.append(el("div", { class: "value", text: String(data.total) }), el("div", { class: "muted", text: plural(data.total, "document") }));
});

// ---------- recent conversations ----------
const recent = el("div");
content.append(el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "Recent conversations" }),
  el("a", { href: "/chat.html", text: "Open chat" })), recent));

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
if (user.role === "Admin") {
  const overview = el("div");
  const uploads = el("div");
  content.append(
    el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "System overview" }), el("a", { href: "/documents.html", text: "Manage documents" })), overview),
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
