"use strict";
const $ = id => document.getElementById(id);
const token = new URLSearchParams(location.hash.slice(1)).get("token");
history.replaceState(null, "", "/");
let session = null, view = "tasks", cursor = null, sessionCursor = null, detailNext = null, generation = 0;
const notice = text => { $("notice").textContent = text; };
async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST", credentials: "omit", redirect: "error",
    headers: {"Authorization": `Bearer ${token}`, ...(body === undefined ? {} : {"Content-Type": "application/json"})},
    ...(body === undefined ? {} : {body: JSON.stringify(body)}),
  });
  const data = await response.json();
  if (!response.ok) {
    const messages = {workspace_access_denied: "Reopen the complete workspace link from the terminal.",
      writer_busy: "Another run owns the writer lock. Retry after it finishes.",
      database_unavailable: "Database temporarily unavailable. Retry shortly.",
      invalid_request: "Request rejected. Check the session, task state and model configuration."};
    throw new Error(messages[data.error] || "The workspace request failed.");
  }
  return data;
}
async function guard(action) { try { await action(); } catch (error) { notice(error.message); } }
function button(text, action) {
  const element = document.createElement("button");
  element.textContent = text; element.addEventListener("click", () => guard(action)); return element;
}
async function status() {
  const data = await api("/api/status"), value = data.overview;
  $("health").replaceChildren();
  for (const [label, metric] of [["Sessions", value.sessions], ["Artifacts", value.artifacts],
    ["Queued / running", `${value.tasks.queued || 0} / ${value.tasks.running || 0}`],
    ["Due tasks", value.due_tasks], ["Worker", data.worker.status], ["Recorded risk alerts", value.alerts],
    ["Known tokens / last 100 runs", value.recent_usage.total_tokens]]) {
    const box = document.createElement("div"); box.className = "metric";
    const strong = document.createElement("strong"), caption = document.createElement("span");
    strong.textContent = String(metric); caption.textContent = label; box.append(strong, caption);
    $("health").append(box);
  }
  $("backend").options[0].disabled = !data.configured_provider;
  if (!data.configured_provider) $("backend").value = "demo";
}
async function sessions(older = false) {
  const data = await api("/api/sessions" + (older && sessionCursor ? `?before=${sessionCursor}` : ""));
  if (!older) $("sessions").replaceChildren();
  for (const item of data.items) {
    $("sessions").append(button(item.title || item.id, async () => {
      session = item.id; generation++; cursor = null; detailNext = null;
      $("selected").textContent = item.title; $("detail").textContent = "Select a record to inspect it.";
      $("more-detail").hidden = true; await records();
    }));
  }
  sessionCursor = data.next_before; $("more-sessions").disabled = !sessionCursor;
}
async function inspect(path, query, append = false) {
  const expected = generation, data = await api(path + "?" + new URLSearchParams(query));
  if (expected !== generation) return;
  const text = data.text === undefined ? JSON.stringify(data, null, 2) : data.text;
  $("detail").textContent = append ? $("detail").textContent + text : text;
  detailNext = data.next_offset == null ? null : {path, query: {...query, offset: data.next_offset}};
  $("more-detail").hidden = !detailNext;
}
async function taskAction(action, id) {
  const sid = session;
  await api(`/api/tasks/${action}`, {session: sid, task_id: id});
  notice(action === "cancel" ? "Cancellation requested." : "Explicit retry queued.");
  if (session === sid) await records();
  await status();
}
async function records(older = false) {
  $("filter-label").hidden = view !== "artifacts";
  if (!session) return;
  const expected = generation, requestedView = view;
  const query = {session};
  if (older && cursor) query[view === "artifacts" ? "cursor" : "before"] = cursor;
  if (view === "artifacts" && $("filter").value) query.tool = $("filter").value;
  const data = await api(`/api/${view}?` + new URLSearchParams(query));
  if (generation !== expected || view !== requestedView) return;
  if (!older) $("items").replaceChildren();
  for (const item of data.items) {
    const row = document.createElement("div"); row.className = "record";
    const label = document.createElement("div");
    label.textContent = [item.tool || item.kind || item.rule || item.key || item.id, item.status || item.state || "",
      item.at || item.created_at || ""].filter(Boolean).join(" · ");
    row.append(label);
    if (view === "tasks") {
      row.append(button("Inspect", () => inspect("/api/task", {session, id: item.id})));
      if (["queued", "running"].includes(item.state)) row.append(button("Cancel", () => taskAction("cancel", item.id)));
      if (["failed", "halted", "cancelled", "interrupted"].includes(item.state)) row.append(button("Retry", () => taskAction("retry", item.id)));
    } else if (view === "artifacts") row.append(button("Read", () => inspect("/api/artifact", {session, id: item.artifact_id})));
    else if (view === "turns") row.append(button("Read", () => inspect("/api/turn", {session, id: item.id})));
    else row.append(button("Inspect", async () => {
      $("detail").textContent = JSON.stringify(item, null, 2); detailNext = null; $("more-detail").hidden = true;
    }));
    if (view === "alerts") row.append(button("Report", () => inspect("/api/artifact", {session, id: item.report_id})));
    $("items").append(row);
  }
  if (!data.items.length && !older) $("items").textContent = "No records in this view.";
  cursor = data.next_before ?? null; $("more").disabled = !cursor;
}
document.querySelectorAll("[data-view]").forEach(element => {
  element.addEventListener("click", () => guard(async () => {
    view = element.dataset.view; generation++; cursor = null;
    document.querySelectorAll("[data-view]").forEach(b => b.classList.toggle("active", b === element));
    await records();
  }));
});
$("refresh").addEventListener("click", () => guard(async () => { await status(); await sessions(); await records(); }));
$("more-sessions").addEventListener("click", () => guard(() => sessions(true)));
$("more").addEventListener("click", () => guard(() => records(true)));
$("filter").addEventListener("change", () => guard(() => records()));
$("more-detail").addEventListener("click", () => guard(async () => {
  if (detailNext) await inspect(detailNext.path, detailNext.query, true);
}));
$("create-session").addEventListener("submit", event => {
  event.preventDefault(); guard(async () => {
    const result = await api("/api/sessions", {title: $("title").value});
    session = result.session_id; generation++; $("selected").textContent = $("title").value;
    $("title").value = ""; await sessions(); await records(); await status();
  });
});
$("enqueue").addEventListener("submit", event => {
  event.preventDefault(); guard(async () => {
    if (!session) throw new Error("Select or create a session first.");
    $("submit-task").disabled = true;
    try {
      const max_runs = Number($("cycles").value);
      await api("/api/tasks", {session, prompt: $("prompt").value, demo: $("backend").value === "demo",
        mode: $("mode").value, max_runs, ...(max_runs > 1 ? {interval_seconds: Number($("interval").value)} : {})});
      notice("Task queued. Its progress appears in Tasks and Runs."); $("prompt").value = "";
      await records(); await status();
    } finally { $("submit-task").disabled = false; }
  });
});
$("more-detail").hidden = true; $("filter-label").hidden = true;
if (token) {
  guard(async () => { await status(); await sessions(); });
  setInterval(() => { if (!document.hidden) guard(status); }, 5000);
} else notice("Open the complete workspace link printed by agent workspace.");
