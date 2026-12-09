/*
 * profile.js - Who you are, and exactly what your role lets you read.
 * The list of access levels comes from the backend (the same rules the AI search uses), so this
 * page always shows the truth: a level you cannot read is also invisible to the AI for you.
 */

import { api, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, el, loadInto, levelBadge } from "/js/ui.js";
import { formatDate, plural } from "/js/format.js";
import { icon } from "/js/icons.js";

const { user, content } = await initPage({ title: "Profile" });
const line = (label, value) => [el("dt", { text: label }), el("dd", {}, value)];

content.append(
  el("div", { class: "page-head" }, el("div", {}, el("h1", { text: "Your profile" }), el("p", { text: "Your account and what you are allowed to read." }))),
  el("div", { class: "grid" },
    el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "Account" })),
      el("dl", { class: "details" },
        line("Name", user.full_name), line("Email", user.email), line("Username", user.username), line("Role", badge(user.role, "primary")),
        line("Member since", formatDate(user.created_at)), line("Last sign-in", formatDate(user.last_login_at)))),
    el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "Your activity" })), (() => {
      const box = el("div");
      loadInto(box, () => api.get("/api/chat/conversations" + query({ page_size: 1 })), (target, data) => {
        target.append(el("div", { class: "stat" }, el("div", { class: "value", text: String(data.total) }), el("div", { class: "muted", text: plural(data.total, "conversation") })),
          el("a", { href: "/chat.html", text: "Open your chats" }));
      });
      return box;
    })())),
);

const accessBox = el("div");
content.append(el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: "What you can read" })), accessBox));
loadInto(accessBox, () => api.get("/api/documents/options"), (box, options) => {
  box.append(
    el("p", { class: "hint", text: "Every document has an access level. You can read a document, and the AI can use it to answer you, only if its level is ticked here." }),
    el("ul", { class: "list" }, options.access_levels.map((level) => {
      const allowed = user.access_levels.includes(level.name);
      return el("li", {},
        el("div", {}, levelBadge(level.name), el("span", { class: "muted small", text: ` ${level.description || ""}` })),
        el("span", { class: allowed ? "badge badge-ok" : "badge badge-bad" }, icon(allowed ? "check" : "x", 14), allowed ? "You can read" : "Not allowed"));
    })));
});
