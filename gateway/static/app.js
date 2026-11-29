// EdgeMind dashboard: plain JavaScript, no framework.
//
// Live data comes over MQTT (WebSocket) straight from the edge broker:
//   telemetry/#              sensor readings     -> room cards
//   alarms/+                 alarms              -> alarm list
//   results/+                job results         -> alarm explanations, summaries, job table
//   workers/+/status         worker heartbeats   -> workers table
//   gateway/status           scheduler snapshot  -> scheduler table
//   cloud/results/report/+   building report     -> report panel
// Operator questions go over REST (POST /ask) to the gateway.
// Incoming messages only update `state`; render() redraws the page twice a second.

"use strict";

const state = {
  building: null,          // from GET /building
  rooms: {},               // room -> { motes: {mote: {sensor: value}}, summary, alarmUntil }
  alarms: [],              // newest first
  alarmById: {},
  jobs: [],                // newest first: finished / rejected results
  workers: {},
  gateway: null,
  report: null,
  datasetTs: 0,
};
const MAX_ALARMS = 30;
const MAX_JOBS = 40;
const TASK_LABEL = {
  alarm_explanation: "alarm", operator_question: "question", room_summary: "summary",
  gap_fill: "gap fill", json_export: "export", building_report: "report",
};

// ---------- helpers ----------

// Build a DOM element; text is always inserted as text (never as HTML).
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else node.setAttribute(k, v);
  }
  for (const c of children) node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return node;
}
const $ = (id) => document.getElementById(id);
const fmtTime = (unix) => new Date(unix * 1000).toLocaleTimeString();
const fmtNum = (v, d = 1) => (v === undefined || v === null ? "–" : Number(v).toFixed(d));

function token() { return localStorage.getItem("edgemind-token") || ""; }

async function api(path, options = {}) {
  const headers = { "content-type": "application/json", ...(options.headers || {}) };
  if (token()) headers.authorization = "Bearer " + token();
  return fetch(path, { ...options, headers });
}

// ---------- MQTT ----------

function connectMqtt(cfg) {
  // Same host as the page; TLS (wss) when the page itself came over HTTPS.
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const url = cfg.mqtt_url || `${scheme}://${location.hostname}:9001`;
  const client = mqtt.connect(url, {
    clientId: "dashboard-" + Math.random().toString(16).slice(2, 8),
    username: cfg.mqtt_username || undefined,
    password: cfg.mqtt_password || undefined,
    reconnectPeriod: 2000,
  });
  client.on("connect", () => {
    setConn(true, url);
    client.subscribe(["telemetry/#", "alarms/+", "results/+", "workers/+/status",
                      "gateway/status", "cloud/results/report/+"]);
  });
  client.on("close", () => setConn(false, url));
  client.on("error", (err) => console.warn("mqtt error", err));
  client.on("message", (topic, payload) => {
    let msg;
    try { msg = JSON.parse(payload.toString()); } catch { return; }
    onMessage(topic, msg);
  });
}

function setConn(ok, url) {
  const c = $("conn");
  c.textContent = ok ? `MQTT: connected (${url})` : "MQTT: disconnected";
  c.className = "pill " + (ok ? "on" : "off");
}

function onMessage(topic, msg) {
  const [root] = topic.split("/");
  if (root === "telemetry") {
    const room = state.rooms[msg.room];
    if (!room) return;
    (room.motes[msg.mote] ||= {})[msg.sensor] = msg.value;
    state.datasetTs = Math.max(state.datasetTs, msg.ts);
  } else if (root === "alarms") {
    const alarm = { ...msg, explanation: null, status: "waiting" };
    state.alarms.unshift(alarm);
    state.alarms.length = Math.min(state.alarms.length, MAX_ALARMS);
    state.alarmById[msg.alarm_id] = alarm;
    if (state.rooms[msg.room]) state.rooms[msg.room].alarmUntil = Date.now() + 15000;
  } else if (root === "results") {
    onResult(msg);
  } else if (root === "workers") {
    state.workers[msg.worker_id] = msg;
  } else if (topic === "gateway/status") {
    state.gateway = msg;
  } else if (root === "cloud") {
    state.report = msg;
  }
}

function onResult(r) {
  const alarm = r.meta && r.meta.alarm_id && state.alarmById[r.meta.alarm_id];
  if (alarm) {
    alarm.status = r.status;
    if (r.status === "done") alarm.explanation = r.output;
    if (r.status === "accepted") alarm.worker = r.worker_id;
    else alarm.worker = r.worker_id || alarm.worker;
    alarm.latency = r.finished_at - r.created_at;
  }
  if (r.status === "accepted") return;
  if (r.task === "room_summary" && r.status === "done" && state.rooms[r.meta.room]) {
    state.rooms[r.meta.room].summary = r.output;
  }
  state.jobs.unshift(r);
  state.jobs.length = Math.min(state.jobs.length, MAX_JOBS);
}

// ---------- rendering ----------

function render() {
  renderScheduler();
  renderWorkers();
  renderRooms();
  renderAlarms();
  renderJobs();
  renderReport();
  if (state.datasetTs) {
    $("dataset-time").textContent =
      "dataset time " + new Date(state.datasetTs * 1000).toISOString().slice(0, 16).replace("T", " ");
  }
}

function renderScheduler() {
  const g = state.gateway;
  const body = $("sched").tBodies[0];
  if (!g) return;
  const inflight = Object.values(g.inflight).reduce((a, b) => a + b, 0);
  $("capacity").textContent = `in-flight ${inflight} / capacity ${g.capacity} slots`;
  body.replaceChildren(...["high", "medium", "low"].map((c) =>
    el("tr", {},
      el("td", { class: "cls-" + c }, c),
      el("td", { class: "num" }, g.queued[c]),
      el("td", { class: "num" }, g.inflight[c]),
      el("td", { class: "num" }, g.done[c]),
      el("td", { class: "num" + (g.rejected[c] ? " st-rejected" : "") }, g.rejected[c]))));
}

function renderWorkers() {
  const rows = Object.values(state.workers).sort((a, b) => a.worker_id.localeCompare(b.worker_id));
  $("workers").tBodies[0].replaceChildren(...rows.map((w) =>
    el("tr", {},
      el("td", {}, w.worker_id),
      el("td", { class: "state-" + w.state }, w.state),
      el("td", { class: "num" }, w.state === "online" ? `${w.busy}/${w.slots}` : "–"),
      el("td", { class: "num" }, w.jobs_done),
      el("td", {}, w.model || ""),
      el("td", {}, w.device || ""))));
}

function roomMean(room, sensor) {
  const values = Object.values(room.motes).map((m) => m[sensor])
    .filter((v) => v !== null && v !== undefined && plausible(sensor, v));
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
}
function plausible(sensor, v) {
  if (sensor === "temperature") return v > -10 && v < 60;
  if (sensor === "humidity") return v >= 0 && v <= 100;
  return true;
}

function renderRooms() {
  if (!state.building) return;
  $("rooms").replaceChildren(...state.building.rooms.map((info) => {
    const room = state.rooms[info.id];
    const hot = room.alarmUntil && room.alarmUntil > Date.now();
    return el("div", { class: "room" + (hot ? " alarm" : "") },
      el("h3", {}, `${info.id} ${info.name}`),
      el("div", { class: "values" },
        `${fmtNum(roomMean(room, "temperature"))} °C · ${fmtNum(roomMean(room, "humidity"))} % · ` +
        `${fmtNum(roomMean(room, "light"), 0)} lux`),
      el("div", { class: "summary" }, room.summary || "no summary yet"));
  }));
}

function renderAlarms() {
  $("alarms").replaceChildren(...state.alarms.map((a) => {
    const info = el("div", {},
      el("strong", {}, `${fmtTime(a.raised_at)} ${a.room}`),
      ` ${a.sensor} ${fmtNum(a.value, 2)} (${a.direction} ${a.threshold}) mote ${a.mote}`);
    let expl;
    if (a.explanation) {
      expl = el("div", { class: "expl" }, a.explanation,
        el("span", { class: "muted" }, ` — ${a.worker}, ${fmtNum(a.latency, 2)} s`));
    } else {
      expl = el("div", { class: "expl muted" + (a.status === "rejected" ? " st-rejected" : "") },
        a.status === "accepted" ? `running on ${a.worker}…` : a.status + "…");
    }
    return el("li", {}, info, expl);
  }));
}

function renderJobs() {
  $("jobs").tBodies[0].replaceChildren(...state.jobs.map((r) =>
    el("tr", {},
      el("td", {}, fmtTime(r.finished_at)),
      el("td", {}, TASK_LABEL[r.task] || r.task),
      el("td", { class: "cls-" + r.priority }, r.priority),
      el("td", { class: "st-" + r.status }, r.status + (r.reason ? ` (${r.reason})` : "")),
      el("td", {}, r.worker_id || "–"),
      el("td", { class: "num" }, r.status === "done" ? fmtNum(r.finished_at - r.created_at, 2) + " s" : ""))));
}

function renderReport() {
  const r = state.report;
  if (!r) return;
  const box = $("report");
  box.className = "";
  const floors = Object.entries(r.floor_summaries || {}).map(([f, s]) =>
    el("li", {}, el("strong", {}, `Floor ${f}: `), s));
  box.replaceChildren(
    el("p", {}, el("strong", {}, `${r.date} (${r.status})`), " ", r.summary || r.reason || ""),
    el("ul", {}, ...floors));
}

// ---------- operator question (REST) ----------

async function ask(event) {
  event.preventDefault();
  const button = event.target.querySelector("button");
  const box = $("answer");
  button.disabled = true;
  box.className = "answer muted";
  box.textContent = "waiting for an edge worker…";
  try {
    const res = await api("/ask", { method: "POST", body: JSON.stringify({ question: $("question").value }) });
    const body = await res.json();
    if (res.status === 429) {
      box.className = "answer rejected";
      box.textContent = `rejected: busy (retry after ${res.headers.get("Retry-After")} s)`;
    } else if (!res.ok) {
      box.className = "answer rejected";
      box.textContent = `error ${res.status}: ${body.detail}`;
    } else {
      box.className = "answer";
      box.textContent = `${body.answer}\n— ${body.worker_id}, ${body.latency_s.toFixed(2)} s`;
    }
  } catch (err) {
    box.className = "answer rejected";
    box.textContent = "request failed: " + err;
  } finally {
    button.disabled = false;
  }
}

// ---------- start ----------

async function init() {
  $("token").value = token();
  $("token").addEventListener("change", (e) => {
    localStorage.setItem("edgemind-token", e.target.value);
    location.reload();
  });
  $("ask-form").addEventListener("submit", ask);

  const [cfgRes, buildingRes] = await Promise.all([api("/config"), api("/building")]);
  if (!cfgRes.ok || !buildingRes.ok) {
    $("conn").textContent = `gateway: HTTP ${cfgRes.status} (enter the API token)`;
    return;
  }
  state.building = await buildingRes.json();
  for (const room of state.building.rooms) state.rooms[room.id] = { motes: {}, summary: null };
  // Summaries are produced once a minute: show the latest ones right away.
  const latest = await api("/latest?task=room_summary");
  if (latest.ok) {
    for (const r of await latest.json()) {
      if (state.rooms[r.meta.room]) state.rooms[r.meta.room].summary = r.output;
    }
  }
  connectMqtt(await cfgRes.json());
  setInterval(render, 500);
}

init();
