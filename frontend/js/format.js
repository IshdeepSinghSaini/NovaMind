/*
 * format.js - Turning data into readable text: dates, sizes, and the AI's answer text.
 */

import { el } from "/js/ui.js";

export function formatDate(iso) {
  if (!iso) return "-";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "-" : date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

/** "5 minutes ago", "yesterday", or the date for older things. */
export function timeAgo(iso) {
  if (!iso) return "";
  const seconds = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (Number.isNaN(seconds)) return "";
  if (seconds < 45) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
  if (seconds < 172800) return "yesterday";
  if (seconds < 7 * 86400) return `${Math.round(seconds / 86400)} days ago`;
  return new Date(iso).toLocaleDateString([], { dateStyle: "medium" });
}

export function formatBytes(bytes) {
  if (bytes === null || bytes === undefined) return "-";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** **bold** -> <strong>, everything else stays plain text. */
function inline(text) {
  return text.split(/(\*\*[^*]+\*\*)/).filter(Boolean).map((part) =>
    part.startsWith("**") && part.endsWith("**") ? el("strong", { text: part.slice(2, -2) }) : part);
}

// A dash, star or bullet that starts a list item in the MIDDLE of a line:
// "follow these steps: - Submit your claim. - Attach receipts."  (the model often writes lists like this)
// It only counts right after : . ; ! ? and before a capital letter or digit, so "INR 22,00,000 - 32,00,000" stays whole.
const INLINE_BULLET = /(?<=[:.;!?])[ \t]+[-*•][ \t]+(?=[A-Z0-9(])|[ \t]+•[ \t]+/;

/**
 * Turns the AI's answer text into paragraphs and bullet lists.
 * Built from DOM nodes with TEXT only, so even a malicious answer cannot inject HTML.
 */
export function renderAnswer(text) {
  const box = document.createDocumentFragment();
  let list = null;

  const addLine = (raw, forceBullet) => {
    const line = raw.trim();
    if (!line) { list = null; return; }
    const bullet = line.match(/^(?:[-*•]|\d+[.)])\s+(.*)$/);
    if (bullet || forceBullet) {
      if (!list) { list = el("ul"); box.append(list); }
      list.append(el("li", {}, inline(bullet ? bullet[1] : line)));
    } else {
      list = null;
      box.append(el("p", {}, inline(line)));
    }
  };

  for (const raw of String(text || "").split(/\r?\n/)) {
    const [first, ...items] = raw.split(INLINE_BULLET);
    addLine(first, false);
    for (const item of items) addLine(item, true);
  }
  return box;
}
