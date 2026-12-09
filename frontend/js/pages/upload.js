/*
 * upload.js - Upload a new document (administrators only).
 *
 * The browser checks the obvious things first (file type, size, required choices) to save time,
 * but the BACKEND checks everything again and is the one that decides: it looks at the real
 * content of the file, not its name, rejects duplicates, and only lets an Admin upload.
 *
 * The access level is never guessed: the administrator must choose it on purpose, because it
 * decides who can read the document.
 */

import { api, ApiError } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, busy, clear, el, errorAlert, levelBadge } from "/js/ui.js";
import { formatBytes, plural } from "/js/format.js";
import { icon } from "/js/icons.js";

const { content } = await initPage({ title: "Upload document", adminOnly: true });

let options;
try {
  options = await api.get("/api/documents/options");
} catch (error) {
  content.append(errorAlert(error.message));
  throw error;
}

const allowed = options.allowed_extensions;
const maxBytes = options.max_upload_mb * 1024 * 1024;
let chosenFile = null;

// -------------------------------------------------------------------- form --

const fileInput = el("input", { type: "file", hidden: true, accept: allowed.map((e) => "." + e).join(","), "aria-label": "Document file" });
const dropText = el("p", { text: "Drag a file here, or click to choose one" });
const dropzone = el("div", { class: "dropzone", tabindex: "0", role: "button", "aria-label": "Choose a file to upload" },
  icon("upload", 28), dropText, el("p", { class: "hint", text: `PDF, Word (.docx) or text (.txt) · up to ${options.max_upload_mb} MB` }));

const department = el("select", { class: "select", required: true },
  el("option", { value: "", text: "Choose a department..." }), options.departments.map((d) => el("option", { value: d, text: d })));
const level = el("select", { class: "select", required: true },
  el("option", { value: "", text: "Choose who may read it..." }), options.access_levels.map((l) => el("option", { value: l.name, text: l.name })));
const levelHint = el("div", { class: "hint", text: "The access level decides who can read this document and who can find it through the AI." });
const title = el("input", { class: "input", maxlength: "255", placeholder: "Taken from the document if left empty" });
const version = el("input", { class: "input", maxlength: "20", placeholder: "Taken from the document if left empty" });
const docType = el("input", { class: "input", maxlength: "50", placeholder: "For example Policy, Guide, Manual" });
const docCode = el("input", { class: "input", maxlength: "30", placeholder: "For example HR-010 (optional)" });
const problem = el("div", { class: "form-error", role: "alert" });
const bar = el("div");
const progress = el("div", { class: "progress", role: "progressbar", "aria-label": "Upload progress", "aria-valuemin": "0", "aria-valuemax": "100", hidden: true }, bar);
const progressText = el("div", { class: "hint", role: "status", hidden: true });
const submit = el("button", { type: "submit", class: "btn btn-primary" }, icon("upload", 17), "Upload and process");
const resultBox = el("div", { class: "stack-top" });

const field = (label, control, hint) => el("div", { class: "field" }, el("label", { text: label }), control, hint || null);

const form = el("form", { class: "card", novalidate: true },
  field("File", dropzone), fileInput,
  el("div", { class: "row" }, field("Department", department), field("Access level", level, levelHint)),
  field("Title (optional)", title),
  el("div", { class: "row" }, field("Version (optional)", version), field("Document type (optional)", docType), field("Document code (optional)", docCode)),
  problem, progress, progressText,
  el("div", { class: "actions" }, submit));

content.append(
  el("div", { class: "page-head" }, el("div", {}, el("h1", { text: "Upload a document" }),
    el("p", { text: "The document is checked, read, cut into passages and added to the AI search. This usually takes a few seconds." }))),
  form, resultBox);

// ------------------------------------------------------------ choosing a file --

function chooseFile(file) {
  problem.textContent = "";
  chosenFile = null;
  const extension = (file.name.split(".").pop() || "").toLowerCase();
  if (!allowed.includes(extension)) { problem.textContent = `This file type is not supported. Please choose one of: ${allowed.map((e) => "." + e).join(", ")}.`; return; }
  if (file.size === 0) { problem.textContent = "This file is empty."; return; }
  if (file.size > maxBytes) { problem.textContent = `This file is too large. The maximum size is ${options.max_upload_mb} MB.`; return; }
  chosenFile = file;
  dropText.textContent = `${file.name} (${formatBytes(file.size)}). Click to choose a different file.`;
}

dropzone.addEventListener("click", () => fileInput.click());
dropzone.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); fileInput.click(); } });
fileInput.addEventListener("change", () => { if (fileInput.files.length) chooseFile(fileInput.files[0]); });
for (const name of ["dragenter", "dragover"]) dropzone.addEventListener(name, (event) => { event.preventDefault(); dropzone.classList.add("over"); });
for (const name of ["dragleave", "drop"]) dropzone.addEventListener(name, (event) => { event.preventDefault(); dropzone.classList.remove("over"); });
dropzone.addEventListener("drop", (event) => { if (event.dataTransfer.files.length) chooseFile(event.dataTransfer.files[0]); });
level.addEventListener("change", () => {
  const info = options.access_levels.find((l) => l.name === level.value);
  levelHint.textContent = info && info.description ? `${info.name}: ${info.description}` : "The access level decides who can read this document and who can find it through the AI.";
});

// -------------------------------------------------------------------- sending --

function reset() {
  form.reset();
  chosenFile = null;
  fileInput.value = "";
  dropText.textContent = "Drag a file here, or click to choose one";
  clear(resultBox);
  problem.textContent = "";
  progress.hidden = true;
  progressText.hidden = true;
  bar.style.width = "0%";
}

function showResult(document) {
  clear(resultBox);
  const ok = document.processing_status === "processed";
  const line = (label, value) => [el("dt", { text: label }), el("dd", {}, value)];
  resultBox.append(el("div", { class: "card" },
    el("div", { class: `alert ${ok ? "alert-success" : "alert-error"}`, role: "alert" },
      ok ? `Done! "${document.title}" was added with ${plural(document.chunk_count, "passage")} for the AI search.`
        : `The file was saved, but it could not be processed: ${document.error || "unknown reason"}.`),
    el("dl", { class: "details" }, line("Title", document.title), line("Department", document.department),
      line("Access level", levelBadge(document.access_level)), line("Version", document.version), line("Status", badge(document.processing_status, ok ? "ok" : "bad"))),
    el("div", { class: "actions" },
      el("a", { class: "btn btn-primary", href: ok ? "/documents.html" : "/documents.html?status=failed" }, ok ? "See all documents" : "Review failed documents"),
      el("button", { type: "button", class: "btn", onclick: reset }, "Upload another"))));
  resultBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  problem.textContent = "";
  clear(resultBox);

  if (!chosenFile) { problem.textContent = "Please choose a file first."; return; }
  if (!department.value) { problem.textContent = "Please choose a department."; department.focus(); return; }
  if (!level.value) { problem.textContent = "Please choose the access level: it decides who can read this document."; level.focus(); return; }

  const data = new FormData();
  data.append("file", chosenFile);
  data.append("department", department.value);
  data.append("access_level", level.value);
  for (const [name, control] of [["title", title], ["version", version], ["document_type", docType], ["doc_code", docCode]]) {
    if (control.value.trim()) data.append(name, control.value.trim());
  }

  busy(submit, true, "Uploading...");
  bar.style.width = "0%";
  progress.hidden = false;
  progressText.hidden = false;
  progressText.textContent = "Uploading...";
  try {
    const answer = await api.upload("/api/documents/upload", data, (fraction) => {
      bar.style.width = `${Math.round(fraction * 100)}%`;
      progress.setAttribute("aria-valuenow", String(Math.round(fraction * 100)));
      if (fraction >= 1) progressText.textContent = "Processing: reading the text, cutting it into passages, creating the search data...";
    });
    showResult(answer.document);
    progress.hidden = true;
    progressText.hidden = true;
  } catch (error) {
    problem.textContent = error instanceof ApiError ? error.message : "Something went wrong. Please try again.";
    progress.hidden = true;
    progressText.hidden = true;
  } finally {
    busy(submit, false);
    submit.prepend(icon("upload", 17));
  }
});
