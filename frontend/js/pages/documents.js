/*
 * documents.js - The documents page.
 *
 * Everybody: browse, search and open the documents their role may read. The list comes from
 * GET /api/documents, which ALREADY contains only permitted documents (the backend filters).
 * Admins also get: details with the processing history, the chunks, edit, reprocess, replace
 * with a new version, and delete. Those buttons are only a convenience: every one of those
 * APIs checks for the Admin role in the backend.
 */

import { api, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, busy, clear, confirmDialog, debounce, el, emptyState, errorAlert, iconButton, levelBadge, loadingBlock, openModal, safeHref, statusBadge, toast } from "/js/ui.js";
import { formatBytes, formatDate, plural, timeAgo } from "/js/format.js";
import { icon } from "/js/icons.js";

const PAGE_SIZE = 12;
const { user, content } = await initPage({ title: "Documents" });
const isAdmin = user.role === "Admin";
const params = new URLSearchParams(location.search);
const state = {
  page: 1,
  q: "",
  department: params.get("department") || "",
  access_level: params.get("access_level") || "",
  status: isAdmin ? params.get("status") || "" : "",
};

let options;
try {
  options = await api.get("/api/documents/options");
} catch (error) {
  content.append(errorAlert(error.message));
  throw error;
}
const levelNames = options.access_levels.map((level) => level.name);

// ------------------------------------------------------------------- toolbar --

function dropdown(label, values, current, onChange, plural = `${label.toLowerCase()}s`) {
  const select = el("select", { class: "select", "aria-label": label },
    el("option", { value: "", text: `All ${plural}` }),
    values.map((value) => el("option", { value, selected: value === current ? true : null, text: value })));
  select.addEventListener("change", () => { onChange(select.value); state.page = 1; load(); });
  return select;
}

const searchInput = el("input", { class: "input", type: "search", placeholder: "Search title or code", "aria-label": "Search documents" });
searchInput.addEventListener("input", debounce(() => { state.q = searchInput.value.trim(); state.page = 1; load(); }, 300));

const tableBox = el("div");
content.append(
  el("div", { class: "page-head" },
    el("div", {}, el("h1", { text: "Documents" }),
      el("p", { text: isAdmin ? "Everything in the knowledge base, including failed uploads." : "The company documents your role is allowed to read." })),
    isAdmin ? el("a", { class: "btn btn-primary", href: "/upload.html" }, icon("upload", 18), "Upload document") : null),
  el("div", { class: "toolbar" },
    searchInput,
    dropdown("Department", options.departments, state.department, (v) => { state.department = v; }),
    dropdown("Access level", levelNames, state.access_level, (v) => { state.access_level = v; }),
    isAdmin ? dropdown("Status", ["processed", "failed", "pending", "processing"], state.status, (v) => { state.status = v; }, "statuses") : null,
    el("button", { type: "button", class: "btn", onclick: () => load() }, icon("refresh", 16), "Refresh")),
  tableBox,
);

// --------------------------------------------------------------------- table --

async function load() {
  clear(tableBox).append(loadingBlock("Loading documents..."));
  try {
    const data = await api.get("/api/documents" + query({
      page: state.page, page_size: PAGE_SIZE, q: state.q, department: state.department,
      access_level: state.access_level, status: state.status,
    }));
    if (!data.documents.length && state.page > 1) { state.page = Math.max(1, data.total_pages); return load(); }
    render(data);
  } catch (error) {
    clear(tableBox).append(errorAlert(error.message, load));
  }
}

function render(data) {
  clear(tableBox);
  if (!data.documents.length) {
    const filtered = state.q || state.department || state.access_level || state.status;
    tableBox.append(emptyState(filtered ? "No documents match" : "No documents yet",
      filtered ? "Try removing a filter." : (isAdmin ? "Upload the first document to get started." : "Nothing has been shared with your role yet.")));
    return;
  }

  const heads = ["Document", "Department", "Access", "Type", "Status", ...(isAdmin ? ["Chunks"] : []), "Updated", ""];
  tableBox.append(
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, heads.map((h) => el("th", { text: h })))),
      el("tbody", {}, data.documents.map(row)))),
    el("div", { class: "pagination" },
      el("span", { class: "muted", text: `Showing ${(data.page - 1) * data.page_size + 1}-${(data.page - 1) * data.page_size + data.documents.length} of ${plural(data.total, "document")}` }),
      el("div", { class: "actions" },
        el("button", { type: "button", class: "btn btn-sm", disabled: data.page <= 1, onclick: () => { state.page -= 1; load(); } }, "Previous"),
        el("span", { class: "muted", text: `Page ${data.page} of ${data.total_pages}` }),
        el("button", { type: "button", class: "btn btn-sm", disabled: data.page >= data.total_pages, onclick: () => { state.page += 1; load(); } }, "Next"))));
}

function row(d) {
  return el("tr", {},
    el("td", {}, el("div", { class: "title", text: d.title }), el("div", { class: "muted small", text: `${d.doc_code || "no code"} · ${d.file_type.toUpperCase()}` })),
    el("td", { text: d.department }),
    el("td", {}, levelBadge(d.access_level)),
    el("td", { text: [d.document_type, d.version ? `v${d.version}` : ""].filter(Boolean).join(" ") || "-" }),
    el("td", {}, statusBadge(d.processing_status)),
    isAdmin ? el("td", { text: String(d.chunk_count) }) : null,
    el("td", { class: "muted", title: formatDate(d.updated_at), text: timeAgo(d.updated_at) }),
    el("td", { class: "actions-cell" }, actions(d)));
}

function actions(d) {
  const buttons = [
    el("a", { class: "btn btn-ghost btn-icon", href: safeHref(`/api/documents/${d.id}/file`), target: "_blank", rel: "noopener noreferrer", title: "Open the file", "aria-label": `Open ${d.title}` }, icon("external", 17)),
    iconButton("info", "Details", () => showDetails(d.id)),
  ];
  if (isAdmin) {
    buttons.push(
      iconButton("edit", "Edit details", () => editDocument(d)),
      iconButton("refresh", "Process again", (event) => reprocess(d, event.currentTarget)),
      iconButton("replace", "Upload a new version", () => replaceFile(d)),
      iconButton("trash", "Delete", () => deleteDocument(d)));
  }
  return buttons;
}

// ------------------------------------------------------------------- details --

async function showDetails(id) {
  const body = el("div", {}, loadingBlock());
  const footer = el("div", { class: "actions" });
  const modal = openModal({ title: "Document details", body, footer, wide: true });
  try {
    const { document: d } = await api.get(`/api/documents/${id}`);
    const line = (label, value) => [el("dt", { text: label }), el("dd", {}, value)];
    clear(body).append(el("div", {},
      d.error ? el("div", { class: "alert alert-error", role: "alert" }, `Processing failed: ${d.error}`) : null,
      el("dl", { class: "details" },
        line("Title", d.title), line("Document code", d.doc_code || "-"), line("File", `${d.filename} (${d.file_type.toUpperCase()}, ${formatBytes(d.file_size)})`),
        line("Department", d.department), line("Access level", levelBadge(d.access_level)), line("Type and version", `${d.document_type || "-"} · ${d.version}`),
        line("Status", statusBadge(d.processing_status)), line("Passages (chunks)", String(d.chunk_count)),
        line("Created", formatDate(d.created_at)), line("Last updated", formatDate(d.updated_at)),
        ...(isAdmin ? [line("Uploaded by", d.uploaded_by || "-"), line("Search entries", d.vector_count === d.chunk_count || d.processing_status !== "processed" ? String(d.vector_count) : `${d.vector_count} (should be ${d.chunk_count}: process again)`)] : [])),
      isAdmin && d.processing_logs && d.processing_logs.length
        ? el("div", {}, el("h3", { text: "Processing history" }), el("div", { class: "table-wrap" }, el("table", {},
          el("thead", {}, el("tr", {}, ["When", "Result", "Chunks", "Time", "Message"].map((h) => el("th", { text: h })))),
          el("tbody", {}, d.processing_logs.map((log) => el("tr", {},
            el("td", { text: formatDate(log.created_at) }), el("td", {}, statusBadge(log.status)), el("td", { text: String(log.chunk_count) }),
            el("td", { text: log.processing_time_ms === null ? "-" : `${log.processing_time_ms} ms` }), el("td", { text: log.error_message || "" })))))))
        : null));
    footer.append(...[
      isAdmin ? el("button", { type: "button", class: "btn", onclick: () => showChunks(d) }, icon("list", 16), "View chunks") : null,
      el("a", { class: "btn btn-primary", href: safeHref(`/api/documents/${d.id}/file`), target: "_blank", rel: "noopener noreferrer" }, icon("external", 16), "Open the file"),
    ].filter(Boolean));
  } catch (error) {
    clear(body).append(errorAlert(error.message));
  }
}

async function showChunks(d) {
  const body = el("div", {}, loadingBlock());
  openModal({ title: `Chunks of "${d.title}"`, body, wide: true });
  try {
    const data = await api.get(`/api/documents/${d.id}/chunks`);
    clear(body).append(
      el("p", { class: "hint", text: "These are the passages the AI search works with. Each one is saved with its page or section for citations." }),
      ...(data.chunks.length ? data.chunks.map((c) => el("div", { class: "card" },       // spread: append(array) would write "[object HTMLDivElement]"
        el("div", { class: "card-title" }, el("strong", { text: `#${c.chunk_index + 1} · ${c.section_reference || "-"}` }),
          el("span", { class: "muted small", text: [c.page_number ? `Page ${c.page_number}` : "", `${c.char_count} characters`].filter(Boolean).join(" · ") })),
        el("p", { text: c.content }))) : [emptyState("No chunks", "This document has not been processed successfully.")]));
  } catch (error) {
    clear(body).append(errorAlert(error.message));
  }
}

// ------------------------------------------------------------- admin actions --

function selectFrom(values, current) {
  return el("select", { class: "select" }, values.map((v) => el("option", { value: v, selected: v === current ? true : null, text: v })));
}

function editDocument(d) {
  const title = el("input", { class: "input", value: d.title, maxlength: "255" });
  const version = el("input", { class: "input", value: d.version, maxlength: "20" });
  const type = el("input", { class: "input", value: d.document_type || "", maxlength: "50" });
  const department = selectFrom(options.departments, d.department);
  const level = selectFrom(levelNames, d.access_level);
  const problem = el("div", { class: "form-error", role: "alert" });
  const warning = el("div", { class: "alert alert-warning", hidden: true }, "Changing the access level changes right away who can find this document in search and chat.");
  level.addEventListener("change", () => { warning.hidden = level.value === d.access_level; });

  const saveButton = el("button", { type: "button", class: "btn btn-primary" }, "Save changes");
  const save = async () => {
    const changes = {};
    if (title.value.trim() !== d.title) changes.title = title.value;
    if (version.value.trim() !== d.version) changes.version = version.value;
    if (type.value.trim() !== (d.document_type || "")) changes.document_type = type.value;
    if (department.value !== d.department) changes.department = department.value;
    if (level.value !== d.access_level) changes.access_level = level.value;
    if (!Object.keys(changes).length) { modal.close(); return; }
    problem.textContent = "";
    busy(saveButton, true, "Saving...");
    try {
      await api.patch(`/api/documents/${d.id}`, changes);
      modal.close();
      toast("Document updated.", "success");
      load();
    } catch (error) {
      problem.textContent = error.message;
      busy(saveButton, false);
    }
  };
  saveButton.addEventListener("click", save);
  const field = (label, control) => el("div", { class: "field" }, el("label", { text: label }), control);
  const modal = openModal({
    title: "Edit document",
    body: el("form", { onsubmit: (event) => { event.preventDefault(); save(); } },
      field("Title", title), el("div", { class: "row" }, field("Department", department), field("Access level", level)),
      el("div", { class: "row" }, field("Version", version), field("Document type", type)), warning, problem),
    footer: [el("button", { type: "button", class: "btn", onclick: () => modal.close() }, "Cancel"), saveButton],
  });
}

async function reprocess(d, button) {
  button.disabled = true;
  try {
    const data = await api.post(`/api/documents/${d.id}/reprocess`, {});
    const done = data.document.processing_status === "processed";
    toast(done ? `Processed again: ${plural(data.document.chunk_count, "chunk")}.` : `Processing failed: ${data.document.error || "unknown reason"}`, done ? "success" : "error");
    await load();
  } catch (error) {
    toast(error.message, "error");
    button.disabled = false;
  }
}

function replaceFile(d) {
  const file = el("input", { class: "input", type: "file", accept: options.allowed_extensions.map((e) => "." + e).join(","), "aria-label": "New file" });
  const version = el("input", { class: "input", maxlength: "20", placeholder: `Current: ${d.version}` });
  const problem = el("div", { class: "form-error", role: "alert" });
  const uploadButton = el("button", { type: "button", class: "btn btn-primary" }, "Upload new version");
  const send = async () => {
    problem.textContent = "";
    if (!file.files.length) { problem.textContent = "Please choose a file."; return; }
    if (file.files[0].size > options.max_upload_mb * 1024 * 1024) { problem.textContent = `The file is larger than ${options.max_upload_mb} MB.`; return; }
    const form = new FormData();
    form.append("file", file.files[0]);
    if (version.value.trim()) form.append("version", version.value.trim());
    busy(uploadButton, true, "Uploading...");
    try {
      const data = await api.postForm(`/api/documents/${d.id}/replace`, form);
      modal.close();
      const ok = data.document.processing_status === "processed";
      toast(ok ? "New version uploaded and processed." : `New version uploaded, but processing failed: ${data.document.error || ""}`, ok ? "success" : "error");
      load();
    } catch (error) {
      problem.textContent = error.message;
      busy(uploadButton, false);
    }
  };
  uploadButton.addEventListener("click", send);
  const modal = openModal({
    title: `New version of "${d.title}"`,
    body: el("div", {},
      el("p", { class: "hint", text: "The old file is replaced and the document is processed again. Its title, department and access level stay as they are." }),
      el("div", { class: "field" }, el("label", { text: "File" }), file),
      el("div", { class: "field" }, el("label", { text: "New version number (optional)" }), version), problem),
    footer: [el("button", { type: "button", class: "btn", onclick: () => modal.close() }, "Cancel"), uploadButton],
  });
}

async function deleteDocument(d) {
  const sure = await confirmDialog({
    title: "Delete this document?",
    message: `"${d.title}" will be deleted with its ${plural(d.chunk_count, "chunk")}, its search entries and the stored file. Old chat answers keep their text but lose the link to it. This cannot be undone.`,
    confirmText: "Delete document", danger: true,
  });
  if (!sure) return;
  try {
    await api.del(`/api/documents/${d.id}`);
    toast("Document deleted.", "success");
    load();
  } catch (error) {
    toast(error.message, "error");
  }
}

load();
