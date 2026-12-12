/*
 * ui.js - Small building blocks used by every page.
 *
 * THE SAFETY RULE OF THIS WEBSITE: text from the server or from users (document titles, answers,
 * questions, names ...) is ALWAYS inserted with textContent / text nodes, never as HTML.
 * That makes "XSS" (injected scripts) impossible. This file therefore never uses innerHTML,
 * and an automated test fails if any page does.
 */

import { icon } from "/js/icons.js";

/**
 * el("button", { class: "btn", onclick: fn }, "Label", otherNode) -> a new element.
 * Attributes: class, text, dataset, onclick-style handlers, and any normal attribute.
 * Children can be strings (inserted as TEXT), nodes, arrays, or null/false (ignored).
 */
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2).toLowerCase(), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function clear(node) {
  node.replaceChildren();
  return node;
}

/** Only allow links that stay on our own site (blocks "javascript:" and other websites). */
export function safeHref(url) {
  return typeof url === "string" && url.startsWith("/") && !url.startsWith("//") ? url : "#";
}

export function debounce(fn, ms = 300) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

// ------------------------------------------------------------------ toasts --

let toastBox = null;

export function toast(message, kind = "info") {
  if (!toastBox) {
    toastBox = el("div", { class: "toasts", "aria-live": "polite" });
    document.body.append(toastBox);
  }
  const node = el("div", { class: `toast toast-${kind}`, role: kind === "error" ? "alert" : "status", text: message });
  toastBox.append(node);
  setTimeout(() => node.remove(), kind === "error" ? 7000 : 4000);
}

// ----------------------------------------------------------------- buttons --

/** Shows a spinner on a button and blocks double clicks while something is running. */
export function busy(button, isBusy, workingText) {
  if (isBusy) {
    button.dataset.label = button.textContent;
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    button.replaceChildren(el("span", { class: "spinner", "aria-hidden": "true" }), workingText || button.dataset.label);
  } else {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    button.replaceChildren(button.dataset.label || "");
  }
}

export function iconButton(name, label, onclick, extraClass = "") {
  return el("button", { type: "button", class: `btn btn-ghost btn-icon ${extraClass}`.trim(), title: label, "aria-label": label, onclick }, icon(name, 17));
}

// ------------------------------------------------------------------ badges --

export function badge(text, kind = "") {
  return el("span", { class: `badge${kind ? " badge-" + kind : ""}`, text });
}

const STATUS_KIND = { processed: "ok", failed: "bad", pending: "warn", processing: "warn", answered: "ok", no_context: "warn", blocked: "bad", error: "bad" };
export function statusBadge(status) {
  return badge(status, STATUS_KIND[status] || "");
}

const LEVEL_KIND = { Public: "info", Employee: "primary", HR: "warn", Finance: "warn", IT: "warn" };
export function levelBadge(level) {
  return badge(level, LEVEL_KIND[level] || "");
}

// ---------------------------------------------------------------- paging --

/**
 * "Showing 1-25 of 130 users   [Previous] Page 1 of 6 [Next]".
 * data = the page answer from the backend (page, page_size, total, total_pages); shown = how many rows are on this page;
 * noun = a regular singular word ("user"). (format.js imports this file, so it can not be imported here.)
 */
export function pagination(data, shown, noun, goTo) {
  const first = data.total ? (data.page - 1) * data.page_size + 1 : 0;
  return el("div", { class: "pagination" },
    el("span", { class: "muted", text: `Showing ${first}-${first + shown - (shown ? 1 : 0)} of ${data.total} ${noun}${data.total === 1 ? "" : "s"}` }),
    el("div", { class: "actions" },
      el("button", { type: "button", class: "btn btn-sm", disabled: data.page <= 1, onclick: () => goTo(data.page - 1) }, "Previous"),
      el("span", { class: "muted", text: `Page ${data.page} of ${data.total_pages}` }),
      el("button", { type: "button", class: "btn btn-sm", disabled: data.page >= data.total_pages, onclick: () => goTo(data.page + 1) }, "Next")));
}

// ------------------------------------------------------------ loading/empty --

export function emptyState(title, text, action) {
  return el("div", { class: "empty" }, el("h3", { text: title }), text ? el("p", { text }) : null, action || null);
}

export function skeletonRows(count = 4) {
  return el("div", { class: "grid", "aria-hidden": "true" },
    Array.from({ length: count }, () => el("div", { class: "skeleton" })));
}

export function loadingBlock(text = "Loading...") {
  return el("div", { class: "empty", role: "status" }, el("span", { class: "spinner" }), el("p", { text }));
}

export function errorAlert(message, retry) {
  return el("div", { class: "alert alert-error", role: "alert" },
    el("span", { text: message }), " ",
    retry ? el("button", { type: "button", class: "btn btn-sm", onclick: retry }, "Try again") : null);
}

/**
 * Fills a box with data from the server: spinner first, then render(box, data),
 * or an error message with a "Try again" button if loading fails.
 */
export async function loadInto(box, load, render) {
  clear(box).append(loadingBlock());
  try {
    const data = await load();
    clear(box);
    render(box, data);
  } catch (error) {
    clear(box).append(errorAlert(error.message || "Something went wrong.", () => loadInto(box, load, render)));
  }
}

// ----------------------------------------------------------------- dialogs --

let dialogCounter = 0;

/**
 * Opens a modal dialog (the browser's own <dialog>: keyboard focus stays inside, Esc closes it).
 * Returns { dialog, close }. body and footer are nodes (or arrays of nodes).
 */
export function openModal({ title, body, footer, wide = false }) {
  const titleId = `dialog-title-${++dialogCounter}`;
  const dialog = el("dialog", { class: wide ? "wide" : "", "aria-labelledby": titleId });
  const close = (value = "") => { if (dialog.open) dialog.close(value); };
  dialog.append(
    el("div", { class: "dialog-head" }, el("h2", { id: titleId, text: title }), iconButton("x", "Close", () => close())),
    el("div", { class: "dialog-body" }, body),
    ...(footer ? [el("div", { class: "dialog-foot" }, footer)] : []),       // NOT "footer ? ... : null": append(null) writes the word "null"
  );
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  return { dialog, close };
}

/** await confirmDialog({...}) -> true if the user confirmed. */
export function confirmDialog({ title, message, confirmText = "Confirm", danger = false }) {
  return new Promise((resolve) => {
    let answer = false;
    const { dialog, close } = openModal({
      title,
      body: el("p", { text: message }),
      footer: [
        el("button", { type: "button", class: "btn", onclick: () => close() }, "Cancel"),
        el("button", { type: "button", class: `btn ${danger ? "btn-danger" : "btn-primary"}`, onclick: () => { answer = true; close(); } }, confirmText),
      ],
    });
    dialog.addEventListener("close", () => resolve(answer));
  });
}
