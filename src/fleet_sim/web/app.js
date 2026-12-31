"use strict";

// All text from the database goes through textContent, never through HTML.
// So a station called "<script>" is shown as text and never runs.

const REFRESH_TIME = 2000; // milliseconds

const STATUSES = [
  ["NEW", "Waiting"],
  ["ASSIGNED", "Running"],
  ["COMPLETE", "Complete"],
  ["HELD", "Held"],
  ["FAILED", "Failed"],
];

function element(tag, text, className) {
  const item = document.createElement(tag);
  item.textContent = text ?? "–";
  if (className) item.className = className;
  return item;
}

// columns: [title, key, options]
function fillTable(id, columns, rows, emptyText) {
  const table = document.getElementById(id);
  const head = document.createElement("tr");
  for (const [title, , options] of columns) {
    const cell = element("th", title, options?.number ? "number" : "");
    cell.scope = "col";
    head.append(cell);
  }
  const lines = rows.map((row) => {
    const line = document.createElement("tr");
    for (const [, key, options] of columns) {
      const text = options?.time ? localTime(row[key]) : row[key];
      const color = options?.colored ? row[key] : "";
      line.append(element("td", text, options?.number ? "number" : color));
    }
    return line;
  });
  if (rows.length === 0) {
    const cell = element("td", emptyText, "empty");
    cell.colSpan = columns.length;
    const line = document.createElement("tr");
    line.append(cell);
    lines.push(line);
  }
  table.replaceChildren(head, ...lines);
}

function localTime(utc) {
  return new Date(utc).toLocaleTimeString();
}

function show(status) {
  const counts = STATUSES.map(([key, title]) => {
    const box = document.createElement("div");
    const count = status.counts[key] ?? 0;
    const color = count > 0 && (key === "HELD" || key === "FAILED") ? key : "";
    box.append(element("dt", title), element("dd", count, color));
    return box;
  });
  const actions = document.createElement("div");
  actions.append(
    element("dt", "Operator actions"),
    element("dd", status.operator_actions),
  );
  document.getElementById("counts").replaceChildren(...counts, actions);

  document.getElementById("held-section").hidden = status.held.length === 0;
  fillTable("held", [
    ["Order", "order_id"],
    ["Parts", "quantity", { number: true }],
    ["Station", "station"],
    ["Robot", "robot"],
    ["Reason", "failure_reason"],
  ], status.held, "");
  fillTable("stations", [
    ["Station", "station"],
    ["Waiting", "waiting", { number: true }],
    ["Running", "running", { number: true }],
    ["Complete", "complete", { number: true }],
    ["Held", "held", { number: true }],
    ["Failed", "failed", { number: true }],
  ], status.stations, "No orders yet.");
  fillTable("orders", [
    ["Order", "order_id"],
    ["Parts", "quantity", { number: true }],
    ["Station", "station"],
    ["Robot", "robot"],
    ["Status", "status", { colored: true }],
    ["Delivered", "delivered", { colored: true }],
  ], status.orders, "No orders yet. Add one with add-order.");
  fillTable("problems", [
    ["Time", "ended_at", { time: true }],
    ["Order", "order_id"],
    ["Try", "attempt_no", { number: true }],
    ["Robot", "robot"],
    ["Delivered", "delivered", { colored: true }],
    ["Problem", "problem"],
  ], status.problems, "No problems.");
}

let lastRead = null;

async function refresh() {
  const line = document.getElementById("connection");
  try {
    const reply = await fetch("/api/status", {
      signal: AbortSignal.timeout(5000),
    });
    const status = await reply.json();
    if (!reply.ok) throw new Error(status.error);
    show(status);
    lastRead = localTime(status.read_at);
    line.textContent = `Updated ${lastRead}`;
    line.className = "";
  } catch (error) {
    // Never show old numbers as if they were new.
    line.textContent = lastRead
      ? `Connection lost. This is from ${lastRead}.`
      : `No data yet: ${error.message}`;
    line.className = "lost";
  }
  setTimeout(refresh, REFRESH_TIME);
}

refresh();
