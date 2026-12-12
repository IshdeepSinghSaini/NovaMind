/*
 * users.js - User management (administrators only).
 *
 * What this page can do: list and search accounts, add one, change a name or role, switch an account
 * off or on, and give someone a new temporary password.
 *
 * The page only ASKS. The backend decides and enforces the safety rules (you can not change your own
 * role or switch yourself off, the last administrator is protected, a password is shown only once).
 * The buttons are disabled in those cases just to save a click: the backend would refuse anyway.
 *
 * Accounts are never deleted, only switched off, so the audit log keeps pointing at a real person.
 */

import { api, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, busy, clear, confirmDialog, debounce, el, emptyState, errorAlert, iconButton, loadingBlock, openModal, pagination, toast } from "/js/ui.js";
import { timeAgo, formatDate } from "/js/format.js";
import { icon } from "/js/icons.js";

const PAGE_SIZE = 15;
const { user: me, content } = await initPage({ title: "Users", adminOnly: true });
const state = { page: 1, q: "", role: "", status: "" };

let roles;
try {
  roles = (await api.get("/api/users/options")).roles;
} catch (error) {
  content.append(errorAlert(error.message));
  throw error;
}

// ------------------------------------------------------------------- toolbar --

const searchInput = el("input", { class: "input", type: "search", placeholder: "Search name, email or username", "aria-label": "Search users" });
searchInput.addEventListener("input", debounce(() => { state.q = searchInput.value.trim(); state.page = 1; load(); }, 300));

function dropdown(label, options, onChange) {
  const select = el("select", { class: "select", "aria-label": label },
    options.map(([value, text]) => el("option", { value, text })));
  select.addEventListener("change", () => { onChange(select.value); state.page = 1; load(); });
  return select;
}

const tableBox = el("div");
const addButton = el("button", { type: "button", class: "btn btn-primary", onclick: () => addUser() }, icon("plus", 18), "Add user");

content.append(
  el("div", { class: "page-head" },
    el("div", {}, el("h1", { text: "Users" }), el("p", { text: "Add people, give them a role and switch accounts off. A role decides which documents someone can read." })),
    addButton),
  el("div", { class: "toolbar" },
    el("div", { class: "grow" }, searchInput),
    dropdown("Role", [["", "All roles"], ...roles.map((r) => [r.name, r.name])], (v) => { state.role = v; }),
    dropdown("Account status", [["", "All accounts"], ["active", "Active"], ["inactive", "Switched off"]], (v) => { state.status = v; }),
    el("button", { type: "button", class: "btn", onclick: () => load() }, icon("refresh", 16), "Refresh")),
  tableBox);

// ---------------------------------------------------------------------- list --

async function load() {
  clear(tableBox).append(loadingBlock("Loading users..."));
  try {
    const data = await api.get("/api/users" + query({ page: state.page, page_size: PAGE_SIZE, q: state.q, role: state.role, status: state.status }));
    if (!data.users.length && state.page > 1) { state.page = Math.max(1, data.total_pages); return load(); }
    render(data);
  } catch (error) {
    clear(tableBox).append(errorAlert(error.message, load));
  }
}

function render(data) {
  clear(tableBox);
  if (!data.users.length) {
    tableBox.append(emptyState("No users match", "Try removing a filter or changing the search."));
    return;
  }
  tableBox.append(
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, ["Person", "Email", "Role", "Account", "Last sign-in", ""].map((h) => el("th", { text: h })))),
      el("tbody", {}, data.users.map(row)))),
    pagination(data, data.users.length, "user", (page) => { state.page = page; load(); }));
}

function row(u) {
  const mine = u.id === me.id;
  return el("tr", {},
    el("td", {}, el("div", { class: "title" }, u.full_name, mine ? el("span", { class: "badge badge-info you", text: "you" }) : null), el("div", { class: "muted small", text: `@${u.username}` })),
    el("td", { class: "wrap", text: u.email }),
    el("td", {}, badge(u.role, u.role === "Admin" ? "primary" : "")),
    el("td", {}, u.is_active ? badge("Active", "ok") : badge("Switched off", "bad")),
    el("td", { class: "muted nowrap", title: formatDate(u.last_login_at), text: u.last_login_at ? timeAgo(u.last_login_at) : "Never" }),
    el("td", { class: "actions-cell" },
      iconButton("edit", `Edit ${u.full_name}`, () => editUser(u)),
      mine ? null : iconButton("key", `Reset password of ${u.full_name}`, () => resetPassword(u)),
      mine ? null : iconButton(u.is_active ? "power" : "check", u.is_active ? `Switch off ${u.full_name}` : `Switch on ${u.full_name}`, () => toggleActive(u))));
}

// --------------------------------------------------------------- add / edit --

const field = (label, control, hint) => el("div", { class: "field" }, el("label", { text: label }), control, hint ? el("div", { class: "hint", text: hint }) : null);

function roleSelect(current, disabled = false) {
  return el("select", { class: "select", disabled, "aria-label": "Role" },
    roles.map((r) => el("option", { value: r.name, selected: r.name === current ? true : null, text: r.name })));
}

const roleHint = (name) => (roles.find((r) => r.name === name) || {}).description || "";

function addUser() {
  const fullName = el("input", { class: "input", maxlength: "100", autocomplete: "off" });
  const email = el("input", { class: "input", type: "email", maxlength: "255", autocomplete: "off" });
  const role = roleSelect("Employee");
  const hint = el("div", { class: "hint", text: roleHint(role.value) });
  role.addEventListener("change", () => { hint.textContent = roleHint(role.value); });
  const problem = el("div", { class: "form-error", role: "alert" });
  const createButton = el("button", { type: "button", class: "btn btn-primary" }, "Create user");

  const create = async () => {
    problem.textContent = "";
    if (!fullName.value.trim()) { problem.textContent = "Please enter the person's full name."; fullName.focus(); return; }
    if (!email.value.trim()) { problem.textContent = "Please enter an email address."; email.focus(); return; }
    busy(createButton, true, "Creating...");
    try {
      const data = await api.post("/api/users", { full_name: fullName.value, email: email.value, role: role.value });
      modal.close();
      load();
      showPassword("Account created", data.user, data.temporary_password);
    } catch (error) {
      problem.textContent = error.message;
      busy(createButton, false);
    }
  };
  createButton.addEventListener("click", create);
  const modal = openModal({
    title: "Add a user",
    body: el("form", { onsubmit: (event) => { event.preventDefault(); create(); } },
      field("Full name", fullName), field("Email", email), field("Role", role, undefined), hint,
      el("p", { class: "hint", text: "NovaMind makes a temporary password and shows it to you once. The person signs in with it and then changes it on their Profile page." }),
      problem),
    footer: [el("button", { type: "button", class: "btn", onclick: () => modal.close() }, "Cancel"), createButton],
  });
}

function editUser(u) {
  const mine = u.id === me.id;
  const fullName = el("input", { class: "input", value: u.full_name, maxlength: "100" });
  const role = roleSelect(u.role, mine);
  const problem = el("div", { class: "form-error", role: "alert" });
  const warning = el("div", { class: "alert alert-warning", hidden: true }, "Changing the role changes right away which documents this person can find in search and chat.");
  role.addEventListener("change", () => { warning.hidden = role.value === u.role; });
  const saveButton = el("button", { type: "button", class: "btn btn-primary" }, "Save changes");

  const save = async () => {
    const changes = {};
    if (fullName.value.trim() !== u.full_name) changes.full_name = fullName.value;
    if (role.value !== u.role) changes.role = role.value;
    if (!Object.keys(changes).length) { modal.close(); return; }
    problem.textContent = "";
    busy(saveButton, true, "Saving...");
    try {
      await api.patch(`/api/users/${u.id}`, changes);
      modal.close();
      toast("User updated.", "success");
      load();
    } catch (error) {
      problem.textContent = error.message;
      busy(saveButton, false);
    }
  };
  saveButton.addEventListener("click", save);
  const modal = openModal({
    title: `Edit ${u.full_name}`,
    body: el("form", { onsubmit: (event) => { event.preventDefault(); save(); } },
      el("p", { class: "muted", text: `${u.email} · @${u.username}` }),
      field("Full name", fullName),
      field("Role", role, mine ? "You can not change your own role. Ask another administrator." : undefined),
      warning, problem),
    footer: [el("button", { type: "button", class: "btn", onclick: () => modal.close() }, "Cancel"), saveButton],
  });
}

// ------------------------------------------------------- switch on/off, reset --

async function toggleActive(u) {
  if (u.is_active) {
    const sure = await confirmDialog({
      title: `Switch off ${u.full_name}?`,
      message: "They are signed out at once and can not sign in until you switch the account on again. Their chats, the audit log and the question history are kept.",
      confirmText: "Switch off", danger: true,
    });
    if (!sure) return;
  }
  try {
    await api.patch(`/api/users/${u.id}`, { is_active: !u.is_active });
    toast(u.is_active ? "Account switched off." : "Account switched on.", "success");
    load();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function resetPassword(u) {
  const sure = await confirmDialog({
    title: `New password for ${u.full_name}?`,
    message: "Their current password stops working and every device they are signed in on is signed out. You will see the new temporary password once.",
    confirmText: "Create new password", danger: true,
  });
  if (!sure) return;
  try {
    const data = await api.post(`/api/users/${u.id}/reset-password`, {});
    showPassword("New temporary password", data.user, data.temporary_password);
  } catch (error) {
    toast(error.message, "error");
  }
}

/** The password is shown ONCE, in this dialog only. It is not stored anywhere on the page afterwards. */
function showPassword(title, u, password) {
  const box = el("input", { class: "input", readonly: true, value: password, "aria-label": "Temporary password", onfocus: (event) => event.target.select() });
  const modal = openModal({
    title,
    body: el("div", {},
      el("p", { text: `Give this password to ${u.full_name} (${u.email}).` }),
      el("div", { class: "secret" }, box,
        el("button", { type: "button", class: "btn", onclick: async () => {
          try { await navigator.clipboard.writeText(password); toast("Password copied.", "success"); } catch { box.select(); toast("Press Ctrl+C to copy.", "info"); }
        } }, icon("copy", 16), "Copy")),
      el("div", { class: "alert alert-warning" }, "This password is shown only now. It can not be looked up later. If it is lost, create a new one."),
      el("p", { class: "hint", text: "After signing in, the person should change it: Profile, then Change password." })),
    footer: [el("button", { type: "button", class: "btn btn-primary", onclick: () => modal.close() }, "I have saved it")],
  });
  box.focus();
}

load();
