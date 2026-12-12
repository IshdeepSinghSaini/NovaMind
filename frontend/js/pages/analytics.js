/*
 * analytics.js - The Analytics page (administrators only).
 *
 * All numbers come from ONE backend call: GET /api/admin/analytics?days=N. The backend counts the
 * real rows (question log, citations, audit log, documents) and checks that you are an Admin.
 * This page only DRAWS them: tiles, charts (Chart.js, our own copy in /vendor) and tables.
 *
 * Reading guide for the charts:
 *   - Outcome colors are always the same: blue = answered, orange = no answer found,
 *     aqua = blocked, yellow = error. A color never changes meaning.
 *   - Every chart can also be read as a table (the daily table below the first chart),
 *     and every bar has its number in the tooltip.
 */

import { api, query } from "/js/api.js";
import { initPage } from "/js/layout.js";
import { badge, busy, clear, el, emptyState, errorAlert, loadInto } from "/js/ui.js";
import { plural, timeAgo } from "/js/format.js";
import { icon } from "/js/icons.js";
import { currentTheme, onThemeChange } from "/js/theme.js";

const { content } = await initPage({ title: "Analytics", adminOnly: true });

// ------------------------------------------------------------------ colors --
// Validated colour-blind-safe set (see the Phase 12 notes). Light and dark are stepped separately.
const SERIES = {
  light: { answered: "#257de0", no_context: "#f47230", blocked: "#00b894", error: "#f2a600", single: "#257de0" },
  dark: { answered: "#338ced", no_context: "#e76624", blocked: "#00a888", error: "#d28e05", single: "#338ced" },
};
const OUTCOMES = [
  ["answered", "Answered"],
  ["no_context", "No answer found"],
  ["blocked", "Blocked"],
  ["error", "Error"],
];
const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");

function theme() {
  const css = getComputedStyle(document.documentElement);
  const read = (name) => css.getPropertyValue(name).trim();
  return { series: SERIES[currentTheme()], text: read("--text"), muted: read("--muted"), grid: read("--border"), surface: read("--surface") };
}

// ----------------------------------------------------------------- helpers --

const seconds = (ms) => (ms === null || ms === undefined ? "-" : `${(ms / 1000).toFixed(1)} s`);
const percent = (value) => (value === null || value === undefined ? "-" : `${value}%`);
const dayLabel = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
const shorten = (text, max) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);

let charts = [];
function destroyCharts() {
  for (const chart of charts) chart.destroy();
  charts = [];
}

/** Puts a canvas inside `parent` and draws the chart. `label` is what a screen reader hears. */
function drawChart(parent, label, config, height = 300) {
  const canvas = el("canvas", { role: "img", "aria-label": label });
  const box = el("div", { class: "chart-box" }, canvas);
  box.style.height = `${height}px`;
  parent.append(box);
  charts.push(new window.Chart(canvas, config));
}

function baseOptions(t) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: { duration: motionQuery.matches ? 0 : 350 },
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { labels: { color: t.text, usePointStyle: true, pointStyle: "rectRounded", boxWidth: 9, boxHeight: 9 } },
      tooltip: { padding: 10, boxPadding: 4 },
    },
  };
}

const axis = (t, extra = {}) => ({ ticks: { color: t.muted }, grid: { color: t.grid }, border: { color: t.grid }, ...extra });

// ------------------------------------------------------------------ charts --

function questionsPerDay(parent, data, t) {
  if (!data.overview.questions) { parent.append(emptyState("No questions in this period", "Charts appear as soon as people ask questions.")); return; }
  drawChart(parent, `Questions per day, split by outcome, from ${data.from} to ${data.to}`, {
    type: "bar",
    data: {
      labels: data.per_day.map((d) => dayLabel(d.date)),
      datasets: OUTCOMES.map(([key, name]) => ({
        label: name, data: data.per_day.map((d) => d[key]), backgroundColor: t.series[key],
        borderColor: t.surface, borderWidth: 2, borderSkipped: false,           // a 2px gap between the stacked pieces
        maxBarThickness: 34,
      })),
    },
    options: {
      ...baseOptions(t),
      plugins: {
        ...baseOptions(t).plugins,
        tooltip: { ...baseOptions(t).plugins.tooltip, callbacks: { footer: (items) => `Total: ${items.reduce((sum, i) => sum + i.parsed.y, 0)}` } },
      },
      scales: { x: axis(t, { stacked: true, ticks: { color: t.muted, maxTicksLimit: 12, autoSkip: true } }), y: axis(t, { stacked: true, beginAtZero: true, ticks: { color: t.muted, precision: 0 } }) },
    },
  });
}

function answerTime(parent, data, t) {
  if (!data.per_day.some((d) => d.avg_response_ms !== null)) { parent.append(emptyState("No answers yet", "The answer time appears after the first answered question.")); return; }
  drawChart(parent, "Average time to answer, per day, in seconds", {
    type: "line",
    data: {
      labels: data.per_day.map((d) => dayLabel(d.date)),
      datasets: [{
        label: "Average answer time (s)", data: data.per_day.map((d) => (d.avg_response_ms === null ? null : Math.round(d.avg_response_ms / 100) / 10)),
        borderColor: t.series.single, backgroundColor: t.series.single, borderWidth: 2, pointRadius: 4, pointHoverRadius: 6,
        pointBorderColor: t.surface, pointBorderWidth: 2, spanGaps: true, tension: 0.25,
      }],
    },
    options: {
      ...baseOptions(t),
      plugins: { ...baseOptions(t).plugins, legend: { display: false } },
      scales: { x: axis(t, { ticks: { color: t.muted, maxTicksLimit: 10, autoSkip: true } }), y: axis(t, { beginAtZero: true, title: { display: true, text: "seconds", color: t.muted } }) },
    },
  }, 260);
}

/** One horizontal bar per item, biggest first. One colour: the bars are all the same kind of thing. */
function rankedBars(parent, items, { name, value, unit, empty, label }, t) {
  if (!items.length) { parent.append(emptyState(empty[0], empty[1])); return; }
  drawChart(parent, `${label}: ${items.map((i) => `${i[name]} ${i[value]}`).join(", ")}`, {
    type: "bar",
    data: {
      labels: items.map((i) => shorten(i[name], 34)),
      datasets: [{ label: unit, data: items.map((i) => i[value]), backgroundColor: t.series.single, borderRadius: 4, maxBarThickness: 22 }],
    },
    options: {
      ...baseOptions(t),
      indexAxis: "y",
      interaction: { mode: "nearest", axis: "y", intersect: true },
      plugins: {
        ...baseOptions(t).plugins,
        legend: { display: false },
        tooltip: { ...baseOptions(t).plugins.tooltip, callbacks: { title: (rows) => items[rows[0].dataIndex][name], label: (row) => `${row.parsed.x} ${unit}` } },
      },
      scales: { x: axis(t, { beginAtZero: true, ticks: { color: t.muted, precision: 0 } }), y: axis(t, { grid: { display: false }, ticks: { color: t.text } }) },
    },
  }, Math.max(110, 46 + items.length * 34));
}

// ------------------------------------------------------------------- pieces --

function tile(label, value, hint) {
  return el("div", { class: "card" }, el("div", { class: "stat" },
    el("div", { class: "label", text: label }), el("div", { class: "value", text: String(value) }), hint ? el("div", { class: "hint", text: hint }) : null));
}

function card(title, note, ...children) {
  return el("div", { class: "card" }, el("div", { class: "card-title" }, el("h2", { text: title })), note ? el("p", { class: "hint", text: note }) : null, ...children);
}

function dailyTable(data) {
  const head = ["Day", "Questions", ...OUTCOMES.map(([, name]) => name), "Average answer time"];
  return el("details", { class: "table-view" }, el("summary", { text: "Show the daily numbers as a table" }),
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, head.map((h, i) => el("th", { class: i && i < head.length ? "num" : "", text: h })))),
      el("tbody", {}, [...data.per_day].reverse().map((d) => el("tr", {},
        el("td", { text: dayLabel(d.date) }), el("td", { class: "num", text: String(d.total) }),
        OUTCOMES.map(([key]) => el("td", { class: d[key] ? "num" : "num zero", text: String(d[key]) })),
        el("td", { class: "num", text: seconds(d.avg_response_ms) })))))));
}

function unansweredTable(items) {
  if (!items.length) return emptyState("Nothing here", "Every question in this period was answered or blocked.");
  return el("div", { class: "table-wrap" }, el("table", {},
    el("thead", {}, el("tr", {}, el("th", { text: "Question" }), el("th", { class: "num", text: "Times asked" }), el("th", { text: "Last asked" }))),
    el("tbody", {}, items.map((q) => el("tr", {}, el("td", { text: q.question }), el("td", { class: "num", text: String(q.times) }), el("td", { class: "muted", text: timeAgo(q.last_asked) }))))));
}

function securityTable(events) {
  return el("div", { class: "table-wrap" }, el("table", {},
    el("thead", {}, el("tr", {}, el("th", { text: "Event" }), el("th", { class: "num", text: "Count" }))),
    el("tbody", {}, events.map((e) => el("tr", {}, el("td", { text: e.label }),
      el("td", { class: "num" }, e.count ? badge(String(e.count), e.action === "LOGIN_FAILED" || e.action === "RATE_LIMITED" ? "warn" : "bad") : el("span", { class: "zero", text: "0" })))))));
}

// -------------------------------------------------------------------- page --

function render(box, data) {
  destroyCharts();
  clear(box);
  const t = theme();
  const o = data.overview, d = data.documents;

  const perDayBox = el("div");
  const timeBox = el("div");
  const rolesBox = el("div");
  const topBox = el("div");
  const deptBox = el("div");

  box.append(
    el("div", { class: "grid kpis" },
      tile("Questions asked", o.questions, `${o.answered} answered`),
      tile("Answer rate", percent(o.answer_rate), o.questions ? `No answer found: ${percent(o.no_answer_rate)}` : "No questions yet"),
      tile("Typical answer time", seconds(o.median_response_ms), `Slowest 1 in 20: ${seconds(o.p95_response_ms)}`),
      tile("People asking", o.active_users, `${o.blocked} blocked · ${o.error} failed`)),
    card("Questions per day", `${data.from} to ${data.to} (days are counted in UTC)`, perDayBox, dailyTable(data)),
    el("div", { class: "chart-grid" },
      card("How fast answers are", "Average time from question to answer, answered questions only", timeBox),
      card("Who is asking", "Questions per role", rolesBox)),
    el("div", { class: "chart-grid" },
      card("Most used documents", "How many answers were built from each document", topBox),
      card("What the knowledge base holds", `${plural(d.total, "document")} · ${plural(d.chunks, "passage")} for the AI search${d.failed ? ` · ${d.failed} failed` : ""}`, deptBox)),
    el("h2", { class: "section-title", text: "What needs attention" }),
    card("Questions nobody could answer", "The documents had nothing relevant. These show what is missing from the knowledge base.", unansweredTable(data.unanswered)),
    card("Security events", "Attacks that were stopped and access that was refused in this period.", securityTable(data.security)),
  );

  // charts are drawn after the boxes are in the page, so they can measure their size
  questionsPerDay(perDayBox, data, t);
  answerTime(timeBox, data, t);
  rankedBars(rolesBox, data.by_role, { name: "role", value: "questions", unit: "questions", label: "Questions per role", empty: ["No questions yet", "This fills in when people ask."] }, t);
  rankedBars(topBox, data.top_documents, { name: "title", value: "answers", unit: "answers", label: "Most used documents", empty: ["No sources used yet", "Answers that cite a document appear here."] }, t);
  rankedBars(deptBox, d.by_department, { name: "name", value: "count", unit: "documents", label: "Documents per department", empty: ["No documents", "Upload a document to see it here."] }, t);
}

// ------------------------------------------------------------------ the page --

if (typeof window.Chart === "undefined") {
  content.append(errorAlert("The chart library could not be loaded. Reload the page."));
  throw new Error("Chart.js is missing");
}
window.Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;

const period = el("select", { class: "select", "aria-label": "Time period" },
  [[7, "Last 7 days"], [30, "Last 30 days"], [90, "Last 90 days"]].map(([days, text]) => el("option", { value: String(days), text, selected: days === 30 })));
const refresh = el("button", { type: "button", class: "btn" }, icon("refresh", 16), "Refresh");
const body = el("div");

content.append(
  el("div", { class: "page-head" },
    el("div", {}, el("h1", { text: "Analytics" }), el("p", { text: "How NovaMind is used: questions, answers, speed, gaps in the knowledge base and security events." })),
    el("div", { class: "actions" }, period, refresh)),
  body);

let latest = null;

async function load() {
  if (refresh.disabled) return;                          // one load at a time
  busy(refresh, true, "Loading...");
  period.disabled = true;
  await loadInto(body, () => api.get("/api/admin/analytics" + query({ days: period.value })), (box, data) => {
    latest = { box, data };
    render(box, data);
  });
  period.disabled = false;
  busy(refresh, false);
  refresh.prepend(icon("refresh", 16));
}

period.addEventListener("change", load);
refresh.addEventListener("click", load);
onThemeChange(() => { if (latest && body.contains(latest.box)) render(latest.box, latest.data); });   // colours follow the theme button and the computer's light/dark setting

await load();
