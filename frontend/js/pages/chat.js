/*
 * chat.js - The chat page.
 *
 * How a question travels:
 *   you type -> POST /api/chat/ask {question, conversation_id?}
 *            -> the backend checks who you are, searches ONLY the documents your role may read,
 *               asks the AI, and sends back the answer + sources
 *            -> we draw the answer and its source cards.
 * The conversation list on the left comes from GET /api/chat/conversations. Opening one loads
 * GET /api/chat/conversations/<id>. All of it belongs to the logged-in user only.
 *
 * Every piece of text is inserted as TEXT (see ui.js), never as HTML.
 */

import { api, ApiError, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, clear, confirmDialog, debounce, el, emptyState, errorAlert, iconButton, loadingBlock, openModal, safeHref, toast } from "/js/ui.js";
import { plural, renderAnswer, timeAgo } from "/js/format.js";
import { icon } from "/js/icons.js";

const MAX_QUESTION = 1000;
const PAGE_SIZE = 40;
const ASK_TIMEOUT_MS = 180000;      // the first answer after a fresh start can take a couple of minutes
const SUGGESTIONS = [
  "How many paid leaves can I take in a year?",
  "How do I get my money back for a business trip?",
  "What is the company's work-from-home policy?",
  "How do I configure the company VPN?",
];

const { content } = await initPage({ title: "Ask NovaMind", flush: true });
const state = { conversations: [], total: 0, activeId: null, sending: false, search: "" };

// ------------------------------------------------------------------ layout --

const searchInput = el("input", { class: "input", type: "search", placeholder: "Search conversations", "aria-label": "Search conversations" });
const listBox = el("div", { class: "convo-list" });
const convos = el("aside", { class: "convos", "aria-label": "Conversations" },
  el("div", { class: "convos-head" },
    el("button", { type: "button", class: "btn btn-primary", onclick: () => startNewChat() }, icon("plus", 16), "New chat"),
    searchInput),
  listBox);

const titleBox = el("h2", { text: "New chat" });
const messagesBox = el("div", { class: "messages", "aria-live": "polite", "aria-label": "Conversation" });
const input = el("textarea", { class: "textarea", rows: "1", maxlength: String(MAX_QUESTION), placeholder: "Ask about company documents...", "aria-label": "Your question" });
const counter = el("span", { class: "hint counter" });
const composerError = el("div", { class: "form-error", role: "alert" });
const sendButton = el("button", { type: "button", class: "btn btn-primary", "aria-label": "Send question", onclick: submitQuestion }, icon("send", 18), "Ask");

const banner = el("div", { class: "banner" });
const narrowScreen = window.matchMedia("(max-width: 900px)");      // on a phone the chat list slides over the page; on a computer it is a column you can hide
const thread = el("section", { class: "thread" },
  el("div", { class: "thread-head" },
    el("button", { type: "button", class: "btn btn-sm show-convos", "aria-label": "Show or hide the chat list",
      onclick: () => (narrowScreen.matches ? convos.classList.toggle("open") : chatRoot.classList.toggle("collapsed")) }, icon("list", 16), "Chats"),
    titleBox),
  banner,
  messagesBox,
  el("div", { class: "composer" }, el("div", { class: "composer-inner" },
    el("div", { class: "composer-row" }, input, sendButton),
    el("div", { class: "composer-foot" }, composerError, counter))));

const chatRoot = el("div", { class: "chat" }, convos, thread);
content.append(chatRoot);

// -------------------------------------------------------- message building --

function scrollToEnd() {
  requestAnimationFrame(() => { messagesBox.scrollTop = messagesBox.scrollHeight; });
}

function userMessage(text) {
  return el("div", { class: "msg user" }, el("div", { class: "bubble", text }));
}

function locationText(c) {
  return [c.page_number ? `Page ${c.page_number}` : "", c.section_reference || ""].filter(Boolean).join(" · ");
}

function sourceCard(c) {
  const available = c.available !== false;           // a fresh answer has no "available" field: it is available
  const card = el("div", { class: "source" },
    el("div", { class: "source-head" },
      el("span", { class: "source-num", text: String(c.number) }),
      el("strong", { text: c.document_title }),
      c.doc_code ? badge(c.doc_code) : null,
      locationText(c) ? el("span", { class: "muted small", text: locationText(c) }) : null));
  if (!available) {
    card.append(el("p", { class: "hint", text: "You no longer have access to this source, so its text and link are hidden." }));
    return card;
  }
  if (c.excerpt) {
    card.append(el("details", {}, el("summary", { text: "Show the relevant text" }), el("p", { class: "excerpt", text: c.excerpt })));
  }
  if (c.file_url) {
    card.append(el("a", { class: "btn btn-sm", href: safeHref(c.file_url), target: "_blank", rel: "noopener noreferrer" }, icon("external", 14), "Open document"));
  }
  return card;
}

function howItWasFound(data) {
  const r = data.retrieval || {};
  const seconds = typeof data.response_time_ms === "number" ? `${(data.response_time_ms / 1000).toFixed(1)} s` : "";
  const items = [
    data.model ? `Written by ${data.model}` : "",
    seconds ? `Answered in ${seconds}` : "",
    r.chunks_sent_to_ai !== undefined ? `${plural(r.chunks_sent_to_ai, "passage")} from documents you can read were given to the AI` : "",
    r.relevance_gate ? `Relevance check: ${r.relevance_gate === "rerank" ? "second-opinion model" : "similarity score"}` : "",
  ].filter(Boolean);
  return el("div", { class: "meta" }, el("details", {}, el("summary", { text: "How was this answer found?" }),
    el("ul", {}, items.map((text) => el("li", { text })))));
}

function assistantMessage({ content: text, status, citations = [], fresh = null, onRetry = null }) {
  const kind = { no_context: "notfound", blocked: "blocked", error: "failed" }[status] || "";
  const bubble = el("div", { class: `bubble ${kind}`.trim() }, renderAnswer(text));

  // A short follow-up like "And for new joiners?" was turned into a full question before searching: show it,
  // so the person can see how it was understood (and rephrase if that is not what they meant).
  const standalone = fresh && fresh.followup && fresh.followup.standalone_question;
  if (standalone) {
    bubble.append(el("p", { class: "hint-line followup-note", text: `Understood as: "${standalone}"` }));
  }

  if (status === "no_context") {
    bubble.append(el("p", { class: "hint-line", text: "Try rephrasing your question, or ask about a topic covered by the company documents." }));
  }
  if (onRetry) {
    bubble.append(el("div", { class: "bubble-actions" }, el("button", { type: "button", class: "btn btn-sm", onclick: onRetry }, icon("refresh", 15), "Try again")));
  }
  if (citations.length) {
    bubble.append(el("div", { class: "sources" }, el("h3", { text: plural(citations.length, "source") }), citations.map(sourceCard)));
  }
  if (fresh) {
    const numbers = (fresh.grounding && fresh.grounding.unverified_numbers) || [];
    if (numbers.length) {
      bubble.append(el("div", { class: "warn-line", role: "note" },
        `Please double-check: the number(s) ${numbers.join(", ")} in this answer were not found in the sources. Open the source document to verify.`));
    }
    if (status === "answered") bubble.append(howItWasFound(fresh));
  }
  return el("div", { class: "msg assistant" }, bubble);
}

function typingMessage() {
  const label = el("span", { text: "Searching the documents..." });
  const node = el("div", { class: "msg assistant", role: "status" },
    el("div", { class: "bubble" }, el("div", { class: "typing" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), label)));
  const timer = setTimeout(() => { label.textContent = "Writing the answer..."; }, 1300);
  return { node, stop: () => clearTimeout(timer) };
}

function showEmptyChat() {
  clear(messagesBox).append(el("div", { class: "chat-empty" },
    el("img", { src: "/assets/logo.svg", alt: "" }),
    el("h2", { text: "What would you like to know?" }),
    el("p", { class: "muted", text: "I answer from TechNova company documents that you are allowed to read, and I show where each answer comes from." }),
    el("div", { class: "suggestions" }, SUGGESTIONS.map((text) =>
      el("button", { type: "button", class: "btn btn-sm", onclick: () => ask(text) }, text)))));
}

// ----------------------------------------------------------- asking a question --

function setSending(on) {
  state.sending = on;
  input.disabled = on;
  sendButton.disabled = on;
  if (!on) input.focus();
}

function updateCounter() {
  const length = input.value.length;
  counter.textContent = `${length}/${MAX_QUESTION}`;
  counter.className = "hint counter" + (length > MAX_QUESTION ? " over" : length > MAX_QUESTION * 0.9 ? " near" : "");
  input.style.height = "auto";
  const border = input.offsetHeight - input.clientHeight;          // the box includes its border, scrollHeight does not
  input.style.height = Math.min(input.scrollHeight + border, 180) + "px";
}

function submitQuestion() {
  composerError.textContent = "";
  const question = input.value.trim();
  if (!question) { composerError.textContent = "Please type a question."; input.focus(); return; }
  if (question.length > MAX_QUESTION) { composerError.textContent = `Please keep your question under ${MAX_QUESTION} characters.`; return; }
  ask(question);
}

async function ask(question, { repeat = false } = {}) {
  if (state.sending) return;
  if (!repeat) {
    if (!messagesBox.querySelector(".msg")) clear(messagesBox);
    messagesBox.append(userMessage(question));
    input.value = "";
    updateCounter();
  }
  const pending = typingMessage();
  messagesBox.append(pending.node);
  scrollToEnd();
  setSending(true);

  const controller = new AbortController();
  const giveUp = setTimeout(() => controller.abort(), ASK_TIMEOUT_MS);      // never wait forever
  try {
    const data = await api.post("/api/chat/ask", { question, conversation_id: state.activeId || undefined }, { signal: controller.signal });
    pending.node.replaceWith(assistantMessage({ content: data.answer, status: data.status, citations: data.citations || [], fresh: data }));
    if (data.conversation_id) {
      const isNew = data.conversation_id !== state.activeId;
      state.activeId = data.conversation_id;
      if (isNew) location.hash = `c=${state.activeId}`;
    }
    await refreshList();
    const current = state.conversations.find((c) => c.id === state.activeId);
    if (current) titleBox.textContent = current.title;                  // the chat now has its real title
  } catch (error) {
    const text = error.name === "AbortError" ? "This is taking too long. Please try again in a moment."
      : (error.data && error.data.answer) || error.message;
    if (error.status === 404 && state.activeId) {
      pending.node.remove();
      toast("That conversation no longer exists. Starting a new chat.", "error");
      startNewChat();
    } else {
      pending.node.replaceWith(assistantMessage({
        content: text, status: "error",
        onRetry: error.status === 400 || error.status === 409 ? null : () => { messagesBox.lastElementChild.remove(); ask(question, { repeat: true }); },
      }));
    }
  } finally {
    clearTimeout(giveUp);
    pending.stop();
    setSending(false);
    scrollToEnd();
  }
}

// ------------------------------------------------- "NovaMind is warming up" notice --

/** After the server starts, the AI models need a minute or two to load. Tell the user instead of looking stuck. */
async function watchStartup() {
  let health;
  try { health = await api.get("/api/health"); } catch { return; }
  if (health.search_models === "ready") return;

  banner.append(el("div", { class: "alert alert-info", role: "status" },
    "NovaMind is warming up. This only happens after the server starts and can take a minute or two. You can already ask a question, but the first answer may be slow."));
  const timer = setInterval(async () => {
    try {
      const now = await api.get("/api/health");
      if (now.search_models === "ready") { clearInterval(timer); clear(banner); toast("NovaMind is ready.", "success"); }
    } catch { /* keep waiting */ }
  }, 4000);
}

// ----------------------------------------------------------------- conversations --

function renderList() {
  clear(listBox);
  if (!state.conversations.length) {
    listBox.append(emptyState(state.search ? "No matching chats" : "No conversations yet", state.search ? "Try a different word." : "Ask a question to start one."));
    return;
  }
  for (const c of state.conversations) {
    const active = c.id === state.activeId;
    listBox.append(el("div", { class: `convo${active ? " active" : ""}` },
      el("a", { href: `#c=${c.id}`, "aria-current": active ? "true" : null, onclick: (event) => { event.preventDefault(); openConversation(c.id); } },
        el("div", { class: "title", text: c.title }),
        el("div", { class: "muted small", text: `${plural(c.message_count, "message")} · ${timeAgo(c.updated_at)}` })),
      el("div", { class: "tools" },
        iconButton("edit", "Rename conversation", () => renameConversation(c)),
        iconButton("trash", "Delete conversation", () => deleteConversation(c)))));
  }
  if (state.conversations.length < state.total) {
    listBox.append(el("button", { type: "button", class: "btn btn-sm load-more", onclick: () => refreshList({ more: true }) }, "Show more"));
  }
}

async function refreshList({ more = false } = {}) {
  try {
    const page = more ? Math.floor(state.conversations.length / PAGE_SIZE) + 1 : 1;
    const data = await api.get("/api/chat/conversations" + query({ page, page_size: PAGE_SIZE, q: state.search }));
    state.conversations = more ? state.conversations.concat(data.conversations) : data.conversations;
    state.total = data.total;
    renderList();
  } catch (error) {
    clear(listBox).append(errorAlert(error.message, () => refreshList()));
  }
}

async function openConversation(id) {
  if (state.sending) return;
  state.activeId = id;
  location.hash = `c=${id}`;
  convos.classList.remove("open");
  renderList();
  clear(messagesBox).append(loadingBlock("Opening conversation..."));
  try {
    const data = await api.get(`/api/chat/conversations/${id}`);
    titleBox.textContent = data.conversation.title;
    clear(messagesBox);
    for (const m of data.messages) {
      messagesBox.append(m.sender === "user" ? userMessage(m.content)
        : assistantMessage({ content: m.content, status: m.status, citations: m.citations }));
    }
    scrollToEnd();
  } catch (error) {
    if (error.status === 404) {
      toast("That conversation was not found.", "error");
      startNewChat();
    } else {
      clear(messagesBox).append(errorAlert(error.message, () => openConversation(id)));
    }
  }
}

function startNewChat() {
  if (state.sending) return;
  state.activeId = null;
  history.replaceState(null, "", location.pathname);
  titleBox.textContent = "New chat";
  convos.classList.remove("open");
  showEmptyChat();
  renderList();
  input.focus();
}

function renameConversation(c) {
  const field = el("input", { class: "input", type: "text", maxlength: "120", value: c.title, "aria-label": "Conversation title" });
  const problem = el("div", { class: "form-error", role: "alert" });
  const save = async () => {
    problem.textContent = "";
    try {
      const data = await api.patch(`/api/chat/conversations/${c.id}`, { title: field.value });
      if (c.id === state.activeId) titleBox.textContent = data.conversation.title;
      modal.close();
      await refreshList();
      toast("Conversation renamed.", "success");
    } catch (error) {
      problem.textContent = error.message;
    }
  };
  const form = el("form", { onsubmit: (event) => { event.preventDefault(); save(); } }, el("div", { class: "field" }, el("label", { text: "Title" }), field), problem);
  const modal = openModal({
    title: "Rename conversation", body: form,
    footer: [el("button", { type: "button", class: "btn", onclick: () => modal.close() }, "Cancel"), el("button", { type: "button", class: "btn btn-primary", onclick: save }, "Save")],
  });
  field.focus();
  field.select();
}

async function deleteConversation(c) {
  const sure = await confirmDialog({ title: "Delete this conversation?", message: `"${c.title}" and all its messages will be deleted. This cannot be undone.`, confirmText: "Delete", danger: true });
  if (!sure) return;
  try {
    await api.del(`/api/chat/conversations/${c.id}`);
    toast("Conversation deleted.", "success");
    if (c.id === state.activeId) startNewChat();
    await refreshList();
  } catch (error) {
    toast(error.message, "error");
  }
}

// ----------------------------------------------------------------------- start --

input.addEventListener("input", updateCounter);
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); submitQuestion(); }
});
searchInput.addEventListener("input", debounce(() => { state.search = searchInput.value.trim(); refreshList(); }, 300));
window.addEventListener("hashchange", () => {
  const match = location.hash.match(/^#c=(\d+)$/);
  if (match && Number(match[1]) !== state.activeId) openConversation(Number(match[1]));
});

updateCounter();
watchStartup();
await refreshList();
const wanted = location.hash.match(/^#c=(\d+)$/);
if (wanted) openConversation(Number(wanted[1]));
else { showEmptyChat(); input.focus(); }
