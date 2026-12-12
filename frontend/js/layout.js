/*
 * layout.js - The frame around every page: sidebar menu, top bar on phones, user card.
 *
 * Every page calls initPage(). It:
 *   1. asks the backend "who am I?" (GET /api/auth/me). Not logged in -> the API client sends the
 *      user to the login page.
 *   2. builds the menu for the user's ROLE. NOTE: hiding a menu item is only for convenience.
 *      Every API still checks the role in the backend, so typing an admin address does nothing.
 *   3. returns { user, content } so the page can fill in its own part.
 */

import { api, ApiError } from "/js/api.js";
import { badge, clear, el, errorAlert, toast } from "/js/ui.js";
import { icon } from "/js/icons.js";
import { themeButton } from "/js/theme.js";

// Only pages that really exist and have a working backend are listed here.
const MENU = [
  { href: "/dashboard.html", label: "Dashboard", icon: "home" },
  { href: "/chat.html", label: "Ask NovaMind", icon: "chat" },
  { href: "/documents.html", label: "Documents", icon: "file" },
  { href: "/upload.html", label: "Upload", icon: "upload", roles: ["Admin"] },
  { href: "/analytics.html", label: "Analytics", icon: "chart", roles: ["Admin"] },
  { href: "/users.html", label: "Users", icon: "users", roles: ["Admin"] },
  { href: "/history.html", label: "Question history", icon: "history", roles: ["Admin"] },
  { href: "/audit.html", label: "Audit log", icon: "shield", roles: ["Admin"] },
  { href: "/profile.html", label: "Profile", icon: "user" },
];

export async function initPage({ title, adminOnly = false, flush = false }) {
  const app = document.getElementById("app");
  document.title = `${title} - NovaMind`;

  let user;
  try {
    user = (await api.get("/api/auth/me")).user;
  } catch (error) {
    clear(app).append(el("div", { class: "boot" }, errorAlert(error instanceof ApiError ? error.message : "Something went wrong.")));
    return new Promise(() => {});      // stop here quietly: the page cannot work without knowing who you are
  }

  if (adminOnly && user.role !== "Admin") {
    clear(app).append(el("div", { class: "boot" },
      el("h1", { text: "Administrators only" }),
      el("p", { text: "You do not have access to this page." }),
      el("a", { class: "btn btn-primary", href: "/dashboard.html" }, "Back to the dashboard")));
    return new Promise(() => {});      // never continue: the rest of the page must not run for this user
  }

  const here = location.pathname;
  const sidebar = el("aside", { class: "sidebar", id: "sidebar", "aria-label": "Main menu" },
    el("a", { class: "brand", href: "/dashboard.html" }, el("img", { src: "/assets/logo.svg", alt: "" }), "NovaMind"),
    el("nav", { class: "nav" }, MENU.filter((item) => !item.roles || item.roles.includes(user.role)).map((item) =>
      el("a", { href: item.href, "aria-current": here === item.href ? "page" : null }, icon(item.icon), item.label))),
    el("div", { class: "user-card" },
      el("div", {}, el("div", { class: "name", text: user.full_name }), el("div", { class: "muted small", text: user.email })),
      el("div", {}, badge(user.role, "primary")),
      el("div", { class: "user-actions" },
        el("button", { type: "button", class: "btn btn-sm", onclick: signOut }, icon("logout", 16), "Sign out"),
        themeButton())),
  );

  const scrim = el("div", { class: "scrim" });
  const toggle = (open) => { sidebar.classList.toggle("open", open); scrim.classList.toggle("show", open); };
  scrim.addEventListener("click", () => toggle(false));
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") toggle(false); });

  const content = el("div", { class: flush ? "content flush" : "content", id: "content" });
  const topbar = el("header", { class: "topbar" },
    el("button", { type: "button", class: "btn btn-ghost btn-icon", "aria-label": "Open the menu", onclick: () => toggle(true) }, icon("menu", 20)),
    el("span", { text: title, class: "grow" }),
    themeButton({ label: false, extraClass: "btn-ghost btn-icon" }));

  clear(app).append(el("div", { class: "app" }, sidebar, el("div", { class: "main" }, topbar, el("main", {}, content))), scrim);
  return { user, content };
}

async function signOut() {
  try {
    await api.post("/api/auth/logout", {}, { stayOn401: true });
  } catch {
    toast("Could not sign out cleanly, but you are being sent to the login page.", "error");
  }
  location.href = "/login.html";
}
