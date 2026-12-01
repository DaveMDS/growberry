"use strict";

const $ = (sel) => document.querySelector(sel);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

const UNITS = { temperature: "°C", humidity: "%", pressure: "hPa", vpd: "kPa", lux: "lx", cpu: "%", ram: "%", disk: "%", wifi: "dBm", rpm: "rpm", speed: "%" };
const DIGITS = { temperature: 1, humidity: 0, pressure: 0, vpd: 2, lux: 0, cpu: 0, ram: 0, disk: 0, wifi: 0, rpm: 0, speed: 0 };
// the system card: metric, label
const SYSTEM = [["cpu", "CPU"], ["ram", "RAM"], ["disk", "disk"], ["temperature", "CPU temp"], ["wifi", "Wi-Fi"]];
// x axis ticks: whole minutes and up, labels are HH:MM
const TIME_INCRS = [60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800];

let info = null;
let hours = 24;
let booted = null; // the Pi, epoch seconds
// history in uPlot column layout: ts[] plus one aligned array per key
let hist = { ts: [], series: {} };
const charts = [];

// of the values there, null if none
function mean(values) {
  const v = values.filter((x) => x != null);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
}

// vapour pressure deficit of the air, kPa, from °C and % (Tetens)
function vpd(t, rh) {
  if (t == null || rh == null) return null;
  return 0.6108 * Math.exp((17.27 * t) / (t + 237.3)) * (1 - rh / 100);
}

function fmt(value, metric) {
  return value == null ? "–" : value.toFixed(DIGITS[metric] ?? 1);
}

function fmtTime(ts, withDate) {
  const opts = { hour: "2-digit", minute: "2-digit", hour12: false };
  if (withDate) Object.assign(opts, { day: "2-digit", month: "2-digit" });
  return new Date(ts * 1000).toLocaleString([], opts);
}

// x axis labels: the date at midnight (days apart on long ranges), else HH:MM
function fmtTick(ts) {
  const d = new Date(ts * 1000);
  if (d.getHours() || d.getMinutes()) return fmtTime(ts);
  return d.toLocaleDateString([], { day: "2-digit", month: "2-digit" });
}

function metricValue(name, metric, small) {
  return `<span class="value${small ? " small" : ""}" id="${name}-${metric}" data-key="${name}.${metric}">–</span><span class="unit">${UNITS[metric]}</span>`;
}

function metricRow(name, metric, small, label = metric) {
  return `<div class="metric" data-sensor="${name}"><span id="${name}-${metric}-label">${label}</span>
    <span>${metricValue(name, metric, small)}</span></div>`;
}

function fmtOffset(value) {
  return `${value < 0 ? "−" : "+"}${Math.abs(value).toFixed(2)}`;
}

// the calibration offset from the config
function offsetText(name, metric) {
  const v = info.offsets[name]?.[metric];
  return v === undefined ? "no offset" : `offset ${fmtOffset(v)}`;
}

// the climate card: the mean of the sensors; each of them, with its
// offset, in a tooltip (hover, or tap on touch screens)
const CLIMATE = [["temperature", false], ["humidity", false], ["pressure", true]];

function climateCard() {
  const rows = CLIMATE.map(([metric, small]) => {
    const sensors = info.climate.map((name) => `<span>${name}</span>
      <span class="tip-value" data-key="${name}.${metric}">–</span>
      <span class="tip-offset">${offsetText(name, metric)}</span>`).join("");
    return `<div class="metric tipped" tabindex="0" data-climate="${metric}" aria-describedby="tip-${metric}">
      <span>${metric}</span><span>${metricValue("climate", metric, small)}</span>
      <div class="tip" role="tooltip" id="tip-${metric}">${sensors}</div>
    </div>`;
  });
  return `<h2>Climate</h2>${rows.join("")}`;
}

function showClimate(values) {
  for (const row of document.querySelectorAll("[data-climate]")) {
    const metric = row.dataset.climate;
    const avg = mean(info.climate.map((name) => values[`${name}.${metric}`]));
    row.classList.toggle("na", avg == null);
    row.querySelector(".value").textContent = avg == null ? "N/A" : fmt(avg, metric);
    for (const el of row.querySelectorAll(".tip-value")) {
      const v = values[el.dataset.key];
      el.textContent = v == null ? "N/A" : `${v.toFixed(DIGITS[metric] + 1)} ${UNITS[metric]}`;
    }
  }
}

// tooltips open on hover (CSS), and on click or tap, closed by another one
function setupTips() {
  document.addEventListener("click", (e) => {
    const tipped = e.target.closest(".tipped");
    for (const el of document.querySelectorAll(".tipped.open")) if (el !== tipped) el.classList.remove("open");
    tipped?.classList.toggle("open");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") for (const el of document.querySelectorAll(".tipped.open")) el.classList.remove("open");
  });
}

function buildCards() {
  $("#climate").innerHTML = climateCard();
  $("#light").innerHTML = info.light.map((name) => metricRow(name, "lux", false, "")).join("");
  $("#system").innerHTML = SYSTEM.map(([metric, label]) => metricRow("system", metric, true, label)).join("");
  $("#fan").innerHTML = metricRow("fan", "rpm", false, "");
  $("#fan-card").hidden = !info.fan;
  $("#heater-card").hidden = !info.heater;
  $("#fake").hidden = !info.fake;
}

// ---- live state ---------------------------------------------------------

// a sensor that does not answer sends nothing: N/A on all its metrics
function showReadings({ values }) {
  const present = new Set(Object.keys(values).map((key) => key.split(".")[0]));
  for (const row of document.querySelectorAll(".metric[data-sensor]")) {
    const el = row.querySelector(".value");
    const missing = !present.has(row.dataset.sensor);
    row.classList.toggle("na", missing);
    el.textContent = missing ? "N/A" : fmt(values[el.dataset.key], el.dataset.key.split(".")[1]);
  }
  showClimate(values);
}

function showLamp(lamp) {
  $("#lamp-bulb").classList.toggle("on", lamp.on);
  $("#lamp-label").textContent = lamp.on ? "On" : "Off";
  for (const b of document.querySelectorAll(".lamp .modes button")) {
    b.classList.toggle("active", b.dataset.mode === lamp.mode);
  }
  $("#lamp-schedule").textContent = `Light period ${lamp.schedule.on} → ${lamp.schedule.off}`;
}

// on, off, or held off by the safety limit while it should heat
function showHeater(heater) {
  const held = Boolean(heater.blocked) && heater.mode !== "off" && !heater.on;
  $("#heater-bulb").classList.toggle("on", heater.on);
  $("#heater-label").textContent = heater.on ? "On" : held ? "Held off" : "Off";
  $("#heater-label").classList.toggle("held", held);
  for (const b of document.querySelectorAll(".heater .modes button")) {
    b.classList.toggle("active", b.dataset.mode === heater.mode);
  }
  // in auto, both targets, the one in use in bold
  const target = (label, value, used) => used ? `<b>${label} ${value} °C</b>` : `${label} ${value} °C`;
  $("#heater-note").innerHTML = held ? `Held off: ${esc(heater.blocked)}`
    : heater.mode === "auto" ? `${target("Light", heater.day, heater.light)} · ${target("dark", heater.night, !heater.light)}`
    : `Safety: off over ${heater.max_temperature} °C`;
  $("#heater-note").title = `light ${heater.day} °C, dark ${heater.night} °C; safety: off over ${heater.max_temperature} °C`;
}

async function setHeaterMode(mode) {
  const r = await fetch("/api/heater", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode }),
  });
  if (r.ok) showHeater(await r.json());
}

function fmtFanSpeed(speed) {
  return speed ? `${speed}%` : "Off";
}

// the slider sets the speed in mode on, shown only then; not updated while
// dragging it
function showFan(fan) {
  for (const b of document.querySelectorAll(".fan .modes button")) {
    b.classList.toggle("active", b.dataset.mode === fan.mode);
  }
  $("#fan-bulb").classList.toggle("on", fan.speed > 0);
  $("#fan-label").textContent = fan.speed ? "On" : "Off";
  const slider = $("#fan-speed");
  $("#fan-speed-row").hidden = fan.mode !== "on";
  if (!slider.matches(":active")) {
    slider.value = fan.speed;
    $("#fan-speed-label").textContent = fmtFanSpeed(fan.speed);
  }
  // the whole auto rule in the tooltip
  $("#fan-note").textContent = fan.blocked ? `Stopped: ${fan.blocked}` : `Fan ${fan.auto_speed}% over ${fan.humidity}% RH`;
  $("#fan-note").title = `auto: ${fan.auto_speed}% at or over ${fan.humidity}% RH, off at or under ${fan.humidity - fan.hysteresis}%`;
  $("#fan-note").classList.toggle("held", Boolean(fan.blocked));
}

// mode, or the speed in mode on
async function setFan(settings) {
  const r = await fetch("/api/fan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(settings),
  });
  if (r.ok) showFan(await r.json());
}

function apply(msg) {
  if (msg.readings) showReadings(msg.readings);
  if (msg.sample) appendHistory(msg.sample.ts, msg.sample.values);  // the stored averages
  if (msg.lamp) showLamp(msg.lamp);
  if (msg.heater) showHeater(msg.heater);
  if (msg.fan) showFan(msg.fan);
  if (msg.snapshot) addFrame(msg.snapshot);
  if (msg.pots) showPots(msg.pots);
  if (msg.status) showStatus(msg.status);
  if (msg.system) showSystem(msg.system);
}

function showSystem(system) {
  booted = system.booted;
  showUptime();
  $("#system-wifi-label").textContent = system.network ?? "Wi-Fi";
}

function showUptime() {
  if (!booted) return;
  const minutes = Math.floor((Date.now() / 1000 - booted) / 60);
  const [d, h, m] = [Math.floor(minutes / 1440), Math.floor(minutes / 60) % 24, minutes % 60];
  $("#uptime").textContent = "up " + (d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`);
}

function connect() {
  const es = new EventSource("/api/events");
  es.onopen = () => {
    $("#conn").classList.add("ok");
    if (!$("#notice").classList.contains("error")) $("#notice").hidden = true;  // back after a restart
  };
  es.onerror = () => $("#conn").classList.remove("ok");
  es.onmessage = (e) => apply(JSON.parse(e.data));
}

async function setLampMode(mode) {
  const r = await fetch("/api/lamp", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode }),
  });
  if (r.ok) showLamp(await r.json());
}

// ---- status and system menu --------------------------------------------

const LEVELS = { ok: "OK", warning: "Warning", error: "Error" };

const ACTIONS = {
  restart: {
    ask: "Restart the Growberry service?",
    done: "Restarting the service: back in a few seconds.",
  },
  reboot: {
    ask: "Reboot the Raspberry Pi?",
    done: "Rebooting: back in about a minute.",
  },
  poweroff: {
    ask: "Shut down the Raspberry Pi? It stays off until its power is cut and restored.",
    done: "Shutting down: safe to unplug when the green LED on the Pi stops blinking, in about 20 seconds.",
  },
};

function showStatus(status) {
  $("#status").className = `status ${status.level}`;
  $("#status").textContent = LEVELS[status.level];
  $("#menu-problems").innerHTML = status.problems.length
    ? status.problems.map((p) => `<li class="${p.level}">${esc(p.text)}</li>`).join("")
    : `<li class="ok">All good</li>`;
}

function notice(text, error = false) {
  $("#notice").textContent = text;
  $("#notice").classList.toggle("error", error);
  $("#notice").hidden = false;
}

function setMenu(open) {
  $("#menu").hidden = !open;
  $("#menu-btn").setAttribute("aria-expanded", open);
}

async function systemAction(action) {
  setMenu(false);
  const { ask, done } = ACTIONS[action];
  if (!confirm(ask)) return;
  try {
    await api("POST", `/api/system/${action}`);
  } catch (err) {
    // a network error is fine: the service may go down before answering
    if (!(err instanceof TypeError)) return notice(err.message, true);
  }
  notice(done);
}

function setupMenu() {
  const toggle = () => setMenu($("#menu").hidden);
  $("#status").onclick = toggle;
  $("#menu-btn").onclick = toggle;
  document.addEventListener("click", (e) => { if (!e.target.closest(".menu-wrap")) setMenu(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") setMenu(false); });
  for (const b of document.querySelectorAll("#menu [data-action]")) {
    b.onclick = () => systemAction(b.dataset.action);
  }
  $("#menu-logs").onclick = () => { setMenu(false); openLogs(); };
  // µStreamer's own page, on the host of the stream
  if (info.stream_url) {
    $("#menu-ustreamer").href = new URL("/", info.stream_url.replace("{host}", location.hostname));
    $("#menu-ustreamer").hidden = false;
  }
  $("#menu-ustreamer").onclick = () => setMenu(false);
}

// ---- logs ---------------------------------------------------------------

const LOG_PAGE = 200;
// the live tail and its last line, the oldest line shown
const logs = { es: null, retry: null, last: null, oldest: null };

function logParams(extra = {}) {
  const p = new URLSearchParams(extra);
  if ($("#logs-unit").value) p.set("unit", $("#logs-unit").value);
  if ($("#logs-warnings").checked) p.set("warnings", "true");
  return p;
}

// syslog priorities: 3 error, 4 warning, 6 info, 7 debug
function logLevel(priority) {
  if (priority <= 3) return "error";
  if (priority === 4) return "warning";
  return priority >= 7 ? "debug" : "";
}

function logLine(e) {
  const d = new Date(e.ts * 1000);
  const today = d.toDateString() === new Date().toDateString();
  const time = (today ? "" : d.toLocaleDateString([], { day: "2-digit", month: "2-digit" }) + " ") +
    d.toLocaleTimeString([], { hour12: false });
  const unit = $("#logs-unit").value ? "" : `<span class="l-unit">${esc(e.unit)}</span>`;
  const source = e.source !== e.unit ? `<span class="l-src">${esc(e.source)}</span> ` : "";
  return `<li class="${logLevel(e.priority)}"><time>${time}</time>${unit}<span class="l-msg">${source}${esc(e.message)}</span></li>`;
}

function addLogs(entries, older = false) {
  const box = $("#logs");
  const html = entries.map(logLine).join("");
  if (older) {
    const height = box.scrollHeight;
    $("#logs-lines").insertAdjacentHTML("afterbegin", html);
    box.scrollTop += box.scrollHeight - height; // keep the view still
  } else {
    const follow = box.scrollHeight - box.scrollTop - box.clientHeight < 40; // at the bottom
    $("#logs-lines").insertAdjacentHTML("beforeend", html);
    if (follow) box.scrollTop = box.scrollHeight;
  }
}

async function loadLogs(older = false) {
  if (!older) stopLogs();
  const extra = older ? { before: logs.oldest } : {};
  try {
    $("#logs-error").hidden = true;
    const { units, entries } = await api("GET", `/api/logs?${logParams(extra)}`);
    if ($("#logs-unit").options.length === 1) {
      $("#logs-unit").insertAdjacentHTML("beforeend", units.map((u) => `<option>${u}</option>`).join(""));
    }
    if (!older) {
      $("#logs-lines").innerHTML = "";
      logs.last = entries.at(-1)?.cursor ?? null;
    }
    if (entries.length) logs.oldest = entries[0].ts;
    $("#logs-older").hidden = entries.length < LOG_PAGE;
    addLogs(entries, older);
    if (!older) {
      $("#logs").scrollTop = $("#logs").scrollHeight;
      followLogs();
    }
  } catch (err) {
    $("#logs-error").textContent = err.message;
    $("#logs-error").hidden = false;
  }
}

function followLogs() {
  stopLogs();
  const es = new EventSource(`/api/logs/follow?${logParams(logs.last ? { after: logs.last } : {})}`);
  es.onmessage = (m) => {
    const entry = JSON.parse(m.data);
    logs.last = entry.cursor;
    addLogs([entry]);
  };
  // the stream ended, e.g. the service restarted: again from the last line
  es.onerror = () => {
    stopLogs();
    logs.retry = setTimeout(followLogs, 3000);
  };
  logs.es = es;
}

function stopLogs() {
  logs.es?.close();
  logs.es = null;
  clearTimeout(logs.retry);
}

function openLogs() {
  $("#logs-dialog").showModal();
  loadLogs();
}

function setupLogs() {
  $("#logs-close").onclick = () => $("#logs-dialog").close();
  $("#logs-dialog").addEventListener("close", stopLogs);
  $("#logs-unit").onchange = () => loadLogs();
  $("#logs-warnings").onchange = () => loadLogs();
  $("#logs-older").onclick = () => loadLogs(true);
}

// ---- charts -------------------------------------------------------------

const STRIP = 5; // css px, at the bottom of the temperature and humidity charts

// the spans of time a series was on (a relay state, a fan speed), as [x0, x1]
// in canvas pixels
function onSpans(u, key) {
  const on = key && hist.series[key];
  const spans = [];
  if (!on) return spans;
  let start = null;
  for (let i = 0; i <= hist.ts.length; i++) {
    const lit = i < hist.ts.length && on[i] >= 0.5;
    if (lit && start === null) start = i;
    if (!lit && start !== null) {
      const x0 = u.valToPos(hist.ts[start], "x", true);
      const x1 = u.valToPos(hist.ts[Math.min(i, hist.ts.length - 1)], "x", true);
      spans.push([x0, Math.max(x1 - x0, 1)]);
      start = null;
    }
  }
  return spans;
}

// paint the light periods behind the series
function lampBands(u) {
  const { ctx, bbox } = u;
  ctx.save();
  ctx.fillStyle = css("--lamp-band");
  for (const [x, w] of onSpans(u, `${info.lamp_relay}.on`)) ctx.fillRect(x, bbox.top, w, bbox.height);
  ctx.restore();
}

// when something was on, as a strip along the bottom of a chart, e.g. the
// heater: its series key, color (a css variable), label and value in the
// legend
const STRIPS = {
  heater: () => ({ key: `${info.heater_relay}.on`, color: "--heat", label: "heater",
                   value: (v) => (v == null ? "–" : v >= 0.5 ? "on" : "off") }),
  fan: () => ({ key: "fan.speed", color: "--fan", label: "fan",
                value: (v) => (v == null ? "–" : v >= 0.5 ? `${fmt(v, "speed")} %` : "off") }),
};

// more of them stacked, the first one lowest, `row` 0
function drawStrip(u, strip, row) {
  const { ctx, bbox } = u;
  const h = STRIP * uPlot.pxRatio;
  const y = bbox.top + bbox.height - (row + 1) * h - row * uPlot.pxRatio; // 1 css px apart
  ctx.save();
  ctx.fillStyle = css(strip.color);
  for (const [x, w] of onSpans(u, strip.key)) ctx.fillRect(x, y, w, h);
  ctx.restore();
}

// a stored series, or one derived from them: mean.<metric> over the
// climate sensors, mean.vpd from the mean temperature and humidity
function seriesOf(key) {
  if (hist.series[key]) return hist.series[key];
  const [kind, metric] = key.split(".");
  if (kind !== "mean") return hist.ts.map(() => null);
  if (metric === "vpd") {
    const [t, rh] = [seriesOf("mean.temperature"), seriesOf("mean.humidity")];
    return t.map((v, i) => vpd(v, rh[i]));
  }
  const columns = info.climate.map((name) => hist.series[`${name}.${metric}`] ?? []);
  return hist.ts.map((_, i) => mean(columns.map((c) => c[i])));
}

// label: of a series, from its key; range: of the y axis, by default the one
// of the metric in RANGES, else fit the data; color: a css variable for the
// series, else the next of --s1, --s2, --s3; right: more series on their own
// scale, axis on the right, { metric, keys, label, range, color }: then each
// axis takes the color of its first series; strips: drawn along the bottom,
// see STRIPS, each one also a series that draws nothing, for its legend entry
// (a click there hides the strip)
function makeChart(el, title, metric, keys, { label = (key) => key.split(".")[0], range = RANGES[metric], strips = [],
                                               right, color, height = 220 } = {}) {
  const colors = [css("--s1"), css("--s2"), css("--s3")];
  const axis = { stroke: css("--muted"), grid: { stroke: css("--grid") }, ticks: { stroke: css("--grid") } };
  const sides = [{ scale: "y", metric, keys, label, range, color }];
  if (right) sides.push({ label, range: RANGES[right.metric], ...right, scale: "right" });
  let n = 0; // series so far, for the colors
  const series = sides.flatMap((side) => side.keys.map((key) => ({
    label: side.label(key),
    scale: side.scale,
    stroke: side.color ? css(side.color) : colors[n++ % colors.length],
    width: 2,
    spanGaps: true,
    value: (u, v) => `${fmt(v, side.metric)} ${UNITS[side.metric]}`,
  })));
  const first = 1 + series.length; // index of the first strip series
  for (const s of strips) {
    // fill: a solid square in the legend, like the strip
    series.push({ label: s.label, scale: "strip", stroke: css(s.color), fill: css(s.color), width: 2, paths: () => null,
                  points: { show: false, size: 0 }, // no dot on the cursor either
                  value: (u, v) => s.value(v) });
  }
  const opts = {
    title,
    width: el.clientWidth,
    height,
    cursor: { sync: { key: "growberry" } },
    // always the whole range chosen, data or not
    scales: {
      x: { time: true, range: () => { const now = Date.now() / 1000; return [now - hours * 3600, now]; } },
      strip: { range: [0, 1] }, // no axis, nothing drawn on it
      ...Object.fromEntries(sides.filter((s) => s.range).map((s) => [s.scale, { range: s.range }])),
    },
    axes: [
      { ...axis, incrs: TIME_INCRS, space: 70, values: (u, ticks) => ticks.map(fmtTick) },
      ...sides.map((side, i) => ({
        ...axis,
        scale: side.scale,
        side: i ? 1 : 3,
        size: 56,
        ...(right && { stroke: series.find((s) => s.scale === side.scale).stroke }),
        ...(i && { grid: { show: false } }), // the left one is enough
        values: (u, ticks) => ticks.map((v) => fmt(v, side.metric)),
      })),
      // no right scale: as wide anyway, so the times line up across charts
      ...(right ? [] : [{ scale: "y", side: 1, size: 56, stroke: "transparent", grid: { show: false },
        ticks: { show: false } }]),
    ],
    series: [{ value: (u, t) => (t == null ? "–" : fmtTime(t, true)) }, ...series],
    hooks: {
      drawClear: [lampBands, (u) => {
        let row = 0; // the strips shown close up
        strips.forEach((s, i) => { if (u.series[first + i].show) drawStrip(u, s, row++); });
      }],
    },
  };
  const all = [...sides.flatMap((s) => s.keys), ...strips.map((s) => s.key)];
  const chart = new uPlot(opts, chartData(all), el);
  chart.keys = all;
  new ResizeObserver(() => chart.setSize({ width: el.clientWidth, height })).observe(el);
  charts.push(chart);
}

function chartData(keys) {
  return [hist.ts, ...keys.map(seriesOf)];
}

function redraw() {
  for (const c of charts) c.setData(chartData(c.keys));
}

// a fixed y range, easier to read and compare than one fit to the data;
// wider only if a value goes out of it
const fixed = (lo, hi) => (u, min, max) => [
  Number.isFinite(min) ? Math.min(lo, min) : lo,
  Number.isFinite(max) ? Math.max(hi, max) : hi,
];

// by metric, the default of every chart (November-December 2026 data)
const RANGES = {
  temperature: fixed(16, 28), // °C in the box
  humidity: fixed(40, 100),
  pressure: fixed(980, 1030),
  vpd: fixed(0, 2), // kPa, the useful band for plants
  lux: fixed(0, 6000), // the lamp at full power: ~5100 lx at the sensor
  speed: fixed(0, 100), // fan, %
  rpm: fixed(0, 2000), // fan, 1770 at full speed
  cpu: fixed(0, 100), // %, RAM and disk too
  wifi: fixed(-90, -30), // dBm
};
const CPU_TEMPERATURE = fixed(30, 80); // °C, the Pi slows down at 80

function buildCharts() {
  const heater = info.heater_relay ? [STRIPS.heater()] : [];
  const fan = info.fan ? [STRIPS.fan()] : [];
  const lux = info.light.map((n) => `${n}.lux`);
  makeChart($("#chart-mean-climate"), "Temperature and humidity", "temperature", ["mean.temperature"], {
    label: (key) => key.split(".")[1], strips: [...heater, ...fan], height: 300, color: "--temperature",
    right: { metric: "humidity", keys: ["mean.humidity"], color: "--humidity" },
  });
  makeChart($("#chart-vpd"), "VPD, vapour pressure deficit", "vpd", ["mean.vpd"], { label: () => "VPD" });
  makeChart($("#chart-mean-light"), info.fan ? "Light and fan" : "Light", "lux", lux, info.fan ? {
    right: { metric: "speed", keys: ["fan.speed"], label: () => "fan" },
  } : {});
  makeChart($("#chart-temperature"), "Temperature", "temperature", info.climate.map((n) => `${n}.temperature`), { strips: heater });
  makeChart($("#chart-humidity"), "Humidity", "humidity", info.climate.map((n) => `${n}.humidity`), { strips: fan });
  makeChart($("#chart-pressure"), "Pressure", "pressure", info.climate.map((n) => `${n}.pressure`));
  makeChart($("#chart-light"), "Light", "lux", lux);
  if (info.fan) {
    $("#chart-fan").hidden = false;
    makeChart($("#chart-fan"), "Fan", "rpm", ["fan.rpm"]);
  }
  const label = (key) => Object.fromEntries(SYSTEM)[key.split(".")[1]];
  makeChart($("#chart-load"), "CPU, RAM, disk", "cpu", ["system.cpu", "system.ram", "system.disk"], { label });
  makeChart($("#chart-cpu-temperature"), "CPU temperature", "temperature", ["system.temperature"], { label, range: CPU_TEMPERATURE });
  makeChart($("#chart-wifi"), "Wi-Fi signal", "wifi", ["system.wifi"], { label });
}

// overview, growbox or system charts, remembered by the browser
function showChartSet(set) {
  for (const el of document.querySelectorAll(".charts [data-set]")) {
    if (el.tagName === "BUTTON") el.classList.toggle("active", el.dataset.set === set);
    else el.hidden = el.dataset.set !== set;
  }
  try { localStorage.setItem("chart-set", set); } catch { /* private mode */ }
}

async function loadHistory() {
  for (const b of document.querySelectorAll("#ranges button")) {
    b.classList.toggle("active", Number(b.dataset.hours) === hours);
  }
  hist = await (await fetch(`/api/history?hours=${hours}`)).json();
  redraw();
}

function appendHistory(ts, values) {
  if (hist.ts.length && ts <= hist.ts[hist.ts.length - 1]) return;
  const n = hist.ts.length;
  hist.ts.push(ts);
  for (const key of Object.keys(values)) {
    hist.series[key] ??= new Array(n).fill(null);
  }
  for (const [key, arr] of Object.entries(hist.series)) arr.push(values[key] ?? null);
  // drop what scrolled out of the range
  const start = ts - hours * 3600;
  let drop = 0;
  while (drop < hist.ts.length && hist.ts[drop] < start) drop++;
  if (drop) {
    hist.ts.splice(0, drop);
    for (const arr of Object.values(hist.series)) arr.splice(0, drop);
  }
  redraw();
}

// ---- camera: live stream or timelapse -----------------------------------

const PRELOAD = 20; // frames fetched ahead of the one shown
// view: "live" or "timelapse"; frames of the selected day, their preloaded
// images, the one shown; `playing` is a token: replacing it stops the
// running playback; lastShot: time of the newest frame
const tl = { view: null, day: null, frames: [], images: [], index: 0, fps: 10, playing: null, lastShot: null };

function fmtDay(day) {
  return new Date(`${day}T12:00`).toLocaleDateString([], { weekday: "short", day: "2-digit", month: "2-digit" });
}

function layoutCamera() {
  const live = tl.view === "live";
  const frames = tl.frames.length > 0;
  $("#camera-card").hidden = !info.stream_url && !frames;
  $("#player").hidden = !live && !frames;
  $("#player").classList.toggle("live", live);
  $("#tl-day").value = live ? "live" : tl.day;
  $("#last-shot").textContent = tl.lastShot
    ? `Last timelapse frame: ${new Date(tl.lastShot * 1000).toLocaleString()}`
    : "No timelapse frames yet";
}

function setView(view) {
  if (view === tl.view) return;
  tl.view = view;
  if (view === "live") {
    stopPlayback();
    $("#camera").src = info.stream_url.replace("{host}", location.hostname);
  } else {
    $("#camera").removeAttribute("src"); // closes the MJPEG stream
  }
  layoutCamera();
}

async function loadDays() {
  const { days } = await (await fetch("/api/frames")).json();
  $("#tl-day").innerHTML = (info.stream_url ? `<option value="live">Live</option>` : "") +
    days.map((d) => `<option value="${d.day}">${fmtDay(d.day)} · ${d.count} frames</option>`).join("");
  const day = days.some((d) => d.day === tl.day) ? tl.day : days[0]?.day;
  if (day && day !== tl.day) await loadDay(day);
  layoutCamera();
}

async function loadDay(day) {
  stopPlayback();
  const { frames } = await (await fetch(`/api/frames/${day}`)).json();
  Object.assign(tl, { day, frames, images: [] });
  $("#tl-slider").max = frames.length - 1;
  showFrame(frames.length - 1);
}

function image(i) {
  return (tl.images[i] ??= Object.assign(new Image(), { src: tl.frames[i].url }));
}

function showFrame(i) {
  const frame = tl.frames[i];
  if (!frame) return;
  tl.index = i;
  $("#tl-slider").value = i;
  $("#tl-frame").src = frame.url;
  $("#tl-time").textContent = `${fmtTime(frame.ts)} · ${i + 1}/${tl.frames.length}`;
  for (let j = i + 1; j <= Math.min(i + PRELOAD, tl.frames.length - 1); j++) image(j);
}

function stopPlayback() {
  tl.playing = null;
  $("#player").classList.add("paused");
  $("#tl-play").textContent = "▶";
  $("#tl-play").ariaLabel = "play";
}

async function play() {
  const token = (tl.playing = {});
  $("#player").classList.remove("paused");
  $("#tl-play").textContent = "❚❚";
  $("#tl-play").ariaLabel = "pause";
  if (tl.index >= tl.frames.length - 1) showFrame(0);
  while (tl.playing === token && tl.index < tl.frames.length - 1) {
    const next = tl.index + 1;
    const due = performance.now() + 1000 / tl.fps;
    try { await image(next).decode(); } catch { /* broken frame: show it anyway */ }
    const wait = due - performance.now();
    if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
    if (tl.playing !== token) return;
    showFrame(next);
  }
  if (tl.playing === token) stopPlayback();
}

const SPEEDS = [5, 10, 20]; // fps, the speed button goes round them

function setFps(fps) {
  tl.fps = fps;
  $("#tl-speed").textContent = `${fps} fps`;
}

// a new frame was shot: append it to the day on screen, follow it if we
// were showing the last one
function addFrame(snap) {
  tl.lastShot = Math.max(tl.lastShot ?? 0, snap.ts);
  layoutCamera();
  const day = snap.url.split("/").at(-2);
  if (day !== tl.day) {
    if (!tl.frames.length || day > tl.day) loadDays();
    return;
  }
  if (tl.frames.length && snap.ts <= tl.frames.at(-1).ts) return;
  const atEnd = tl.index === tl.frames.length - 1;
  tl.frames.push(snap);
  $("#tl-slider").max = tl.frames.length - 1;
  const option = $(`#tl-day option[value="${day}"]`);
  if (option) option.textContent = `${fmtDay(day)} · ${tl.frames.length} frames`;
  if (atEnd && !tl.playing) showFrame(tl.frames.length - 1);
  else showFrame(tl.index); // refresh the counter
}

// full screen, or the whole window where there is none (iPhone)
function toggleFullCamera() {
  const player = $("#player");
  if (document.fullscreenElement) document.exitFullscreen();
  else if (player.classList.contains("full")) player.classList.remove("full");
  else if (player.requestFullscreen) player.requestFullscreen();
  else player.classList.add("full");
}

// the controls show while the mouse moves on the player, a bit after
let idle = null;
function wake() {
  $("#player").classList.add("active");
  clearTimeout(idle);
  idle = setTimeout(() => $("#player").classList.remove("active"), 2500);
}

async function setupCamera() {
  $("#tl-day").onchange = async (e) => {
    const value = e.target.value;
    if (value === "live") return setView("live");
    await loadDay(value);
    setView("timelapse");
  };
  $("#tl-slider").oninput = (e) => { stopPlayback(); showFrame(Number(e.target.value)); };
  $("#tl-play").onclick = () => (tl.playing ? stopPlayback() : play());
  $("#tl-speed").onclick = () => setFps(SPEEDS[(SPEEDS.indexOf(tl.fps) + 1) % SPEEDS.length]);
  setFps(tl.fps);
  $("#camera-full").onclick = toggleFullCamera;
  for (const img of document.querySelectorAll("#player img")) img.ondblclick = toggleFullCamera;
  $("#player").onpointermove = wake;
  $("#player").onpointerleave = () => { clearTimeout(idle); $("#player").classList.remove("active"); };
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#player").classList.remove("full"); });
  await loadDays();
  // no stream (fake hardware): the timelapse, on its newest frame
  setView(info.stream_url ? "live" : "timelapse");
}

// ---- plants -------------------------------------------------------------

let pots = [];
// the dialog: its pot, the id of the plant shown (null: new plant), its tab
const pd = { pot: null, id: null, tab: "events" };

function esc(text) {
  return String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

// local date as YYYY-MM-DD, like the dates of the plants
function isoDay(d = new Date()) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

// whole days from a to b, both YYYY-MM-DD (parsed as UTC: no DST surprises)
function daysBetween(a, b) {
  return Math.round((Date.parse(b) - Date.parse(a)) / 86400000);
}

function ago(day) {
  const n = daysBetween(day, isoDay());
  return n === 0 ? "today" : n === 1 ? "yesterday" : `${n} d ago`;
}

function age(plant) {
  return daysBetween(plant.sown, isoDay());
}

function ageText(plant) {
  const n = age(plant);
  return n < 0 ? `sowing in ${-n} d` : n === 0 ? "sown today" : `day ${n}`;
}

function harvest(plant) {
  if (!plant.days_to_harvest) return null;
  const left = plant.days_to_harvest - age(plant);
  const text = left > 0 ? `harvest in ~${left} d` : left === 0 ? "harvest due today" : `harvest due ${-left} d ago`;
  return { text, pct: Math.min(100, Math.max(0, (100 * age(plant)) / plant.days_to_harvest)) };
}

function lastEvent(plant, kind) {
  return plant.events.findLast((e) => e.kind === kind);
}

// the plant color for CSS, as --c
function colorVar(plant) {
  return `--c: var(--plant-${plant.color})`;
}

function plantIn(pot) {
  return pots.find((p) => p.pot === pot)?.plant ?? null;
}

function potTile({ pot, plant }) {
  if (!plant) {
    return `<button class="pot empty" data-pot="${pot}"><span class="pot-n">${pot}</span><span class="pot-add">+ plant</span></button>`;
  }
  const h = harvest(plant);
  const care = ["watered", "fed"]
    .map((kind) => { const e = lastEvent(plant, kind); return e && `${kind} ${ago(e.day)}`; })
    .filter(Boolean).join(" · ");
  return `<button class="pot" data-pot="${pot}" style="${colorVar(plant)}">
    <span class="pot-n">${pot}</span>
    <span class="pot-name">${esc(plant.name)}</span>
    <span class="pot-variety">${esc(plant.variety)}</span>
    <span class="pot-age">${ageText(plant)}</span>
    ${h ? `<span class="bar"><span style="width:${h.pct}%"></span></span><span class="pot-small">${h.text}</span>` : ""}
    ${care ? `<span class="pot-small">${care}</span>` : ""}
  </button>`;
}

function renderPots() {
  $("#pots").innerHTML = pots.map(potTile).join("");
}

function showPots(list) {
  pots = list;
  renderPots();
  loadSeason(); // every change of a plant shows up in the pots
  if (!$("#plant-dialog").open || pd.id === null) return;
  const plant = plantIn(pd.pot);
  if (plant?.id === pd.id) renderDialog(plant);
  else $("#plant-dialog").close(); // ended or moved elsewhere
}

// ---- plants: the year at a glance --------------------------------------

// plants alive in the year shown, ended ones too; year: null for this one
const season = { year: null, plants: [] };

function seasonYear() {
  return season.year ?? new Date().getFullYear();
}

// a date with its year, for plants that cross a new year
function fmtDate(day) {
  return new Date(`${day}T12:00`).toLocaleDateString([], { day: "2-digit", month: "2-digit", year: "numeric" });
}

function addDays(day, n) {
  return new Date(Date.parse(day) + n * 86400000).toISOString().slice(0, 10);
}

async function loadSeason() {
  const year = seasonYear();
  const plants = await api("GET", `/api/plants?year=${year}`);
  if (year !== seasonYear()) return; // moved to another year meanwhile
  season.plants = plants;
  renderSeason();
}

function setSeasonYear(year) {
  const now = new Date().getFullYear();
  year = Math.min(year, now + 1); // next year: harvests expected after New Year
  season.year = year === now ? null : year;
  season.plants = [];
  renderSeason(); // the new year's empty frame right away, its plants follow
  loadSeason();
}

function renderSeason() {
  const year = seasonYear();
  const first = `${year}-01-01`;
  const length = daysBetween(first, `${year + 1}-01-01`);
  const pct = (day) => (100 * Math.min(length, Math.max(0, daysBetween(first, day)))) / length;
  // from the start of `from` to the end of `to`, clipped to the year
  const bar = (plant, from, to, cls, title) => {
    const left = pct(from);
    const width = pct(addDays(to, 1)) - left;
    const style = `left:${left}%;width:${width}%;${colorVar(plant)}`;
    return width > 0 ? `<span class="${cls}" style="${style}" title="${esc(title)}"></span>` : "";
  };
  const today = isoDay();
  const now = today.startsWith(String(year)) ? `<span class="today" style="left:${pct(today)}%"></span>` : "";

  const rows = pots.map(({ pot }) => {
    const bars = season.plants.filter((p) => p.pot === pot).map((p) => {
      const name = `${p.name} ${p.variety}`.trim();
      if (p.ended) {
        return bar(p, p.sown, p.ended, "ended", `${name} · ${fmtDate(p.sown)} → ${fmtDate(p.ended)} · ${p.outcome}`);
      }
      let html = bar(p, p.sown, today, "growing", `${name} · sown ${fmtDate(p.sown)} · ${ageText(p)}`);
      const due = p.days_to_harvest && addDays(p.sown, p.days_to_harvest);
      if (due > today) html += bar(p, addDays(today, 1), due, "expected", `${name} · harvest expected ${fmtDate(due)}`);
      return html;
    });
    return `<div class="season-row"><span class="season-pot">${pot}</span><div class="season-track">${bars.join("")}${now}</div></div>`;
  });
  const months = Array.from({ length: 12 }, (_, m) => {
    const day = `${year}-${String(m + 1).padStart(2, "0")}-01`;
    const label = new Date(year, m, 1).toLocaleDateString([], { month: "short" });
    return `<span style="left:${pct(day)}%">${label}</span>`;
  });
  $("#season-year").textContent = `Calendar ${year}`;
  $("#season-next").disabled = year > new Date().getFullYear();
  $("#season").innerHTML = rows.join("") +
    `<div class="season-row"><span class="season-pot"></span><div class="season-months">${months.join("")}</div></div>`;
}

async function api(method, url, body) {
  const r = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body && JSON.stringify(body),
  });
  if (!r.ok) {
    let msg = r.statusText;
    try {
      const { detail } = await r.json();
      msg = typeof detail === "string" ? detail : detail.map((d) => `${d.loc.at(-1)}: ${d.msg}`).join(", ");
    } catch { /* not JSON */ }
    throw new Error(msg);
  }
  return r.status === 204 ? null : r.json();
}

function showError(err) {
  $("#pd-error").hidden = !err;
  $("#pd-error").textContent = err ? err.message : "";
}

// run a dialog action, showing its error; then reload the pots, in case
// the live connection is down
async function act(action) {
  try {
    showError(null);
    await action();
  } catch (err) {
    showError(err);
  }
  showPots(await api("GET", "/api/pots"));
}

function diaryItem(plant, e) {
  const note = e.note ? ` <span class="d-note">${esc(e.note)}</span>` : "";
  const del = e.id ? `<button class="d-del" data-event="${e.id}" aria-label="delete">✕</button>` : "";
  return `<li><span class="d-day">${fmtDay(e.day)} · day ${daysBetween(plant.sown, e.day)}</span>
    <span><b>${e.kind}</b>${note}</span>${del}</li>`;
}

function renderDialog(plant) {
  const pot = `Pot ${pd.pot}`;
  if (!plant) {
    $("#pd-title").textContent = `${pot} · new plant`;
    $("#pd-diary").innerHTML = "";
    return;
  }
  $("#pd-title").textContent = `${pot} · ${plant.name} ${plant.variety}`.trim();
  // newest first
  const diary = [{ day: plant.sown, kind: "sown", note: "" }, ...plant.events].reverse();
  $("#pd-diary").innerHTML = diary.map((e) => diaryItem(plant, e)).join("");
}

// the other pots saved together with this plant: those whose plant lists
// this pot back (an ended or replaced plant no longer does)
function linkedPots(plant) {
  return plant.linked_pots.filter((n) => n !== plant.pot && plantIn(n)?.linked_pots.includes(plant.pot));
}

function fillForm(plant) {
  const f = $("#pd-form");
  f.name.value = plant?.name ?? "";
  f.variety.value = plant?.variety ?? "";
  f.sown.value = plant?.sown ?? isoDay();
  f.days_to_harvest.value = plant?.days_to_harvest ?? "";
  f.notes.value = plant?.notes ?? "";
  // a new plant gets a color the other pots don't use
  const used = pots.filter((p) => p.plant && p.pot !== pd.pot).map((p) => p.plant.color);
  f.color.value = plant?.color ?? info.plants.colors.find((c) => !used.includes(c)) ?? info.plants.colors[0];
  // the pots to save to: always this one, plus the linked ones
  const linked = new Set(plant ? linkedPots(plant) : []);
  $("#pd-pots").innerHTML = pots.map((p) => {
    const here = p.pot === pd.pot;
    const title = here ? "this pot" : p.plant ? `also save to ${p.plant.name}` : "also plant here";
    return `<label class="pick" title="${esc(title)}"><input type="checkbox" name="pot" value="${p.pot}"
      ${here || linked.has(p.pot) ? "checked" : ""} ${here ? "disabled" : ""}><span>${p.pot}</span></label>`;
  }).join("");
}

function showTab(tab) {
  pd.tab = tab;
  for (const b of document.querySelectorAll("#pd-tabs button")) {
    b.classList.toggle("active", b.dataset.tab === tab);
    b.setAttribute("aria-selected", b.dataset.tab === tab);
  }
  for (const panel of document.querySelectorAll(".pd-panel")) panel.hidden = panel.dataset.tab !== tab;
}

// a new plant only has the form; a growing one opens on its diary
function openPot(pot, tab = "events") {
  const plant = plantIn(pot);
  Object.assign(pd, { pot, id: plant?.id ?? null });
  fillForm(plant);
  $("#pd-tabs").hidden = !plant;
  showTab(plant ? tab : "edit");
  $("#pd-event").kind.value = "watered";
  $("#pd-event").day.value = isoDay();
  $("#pd-event").note.value = "";
  $("#pd-end").day.value = isoDay();
  showError(null);
  renderDialog(plant);
  if (!$("#plant-dialog").open) $("#plant-dialog").showModal();
}

function setupPlants() {
  const options = (values) => values.map((v) => `<option value="${v}">${v}</option>`).join("");
  $("#pd-event").kind.innerHTML = options(info.plants.events);
  $("#pd-end").outcome.innerHTML = options(info.plants.outcomes);
  $("#pd-colors").innerHTML = info.plants.colors.map((c) => `<label class="swatch" title="${c}">
    <input type="radio" name="color" value="${c}" aria-label="${c}" style="--c: var(--plant-${c})"></label>`).join("");

  $("#pots").onclick = (e) => {
    const tile = e.target.closest(".pot");
    if (tile) openPot(Number(tile.dataset.pot));
  };
  $("#pd-close").onclick = () => $("#plant-dialog").close();
  for (const b of document.querySelectorAll("#pd-tabs button")) {
    b.onclick = () => { showError(null); showTab(b.dataset.tab); };
  }

  $("#pd-form").onsubmit = (e) => {
    e.preventDefault();
    const f = e.target;
    // saved to every ticked pot: its plant is updated, an empty pot gets a
    // new one. Plants stay separate, each with its own diary
    const chosen = [...f.querySelectorAll("[name=pot]:checked")].map((i) => Number(i.value));
    const others = chosen.filter((n) => n !== pd.pot);
    // linked before, unticked now: they go their own way
    const current = plantIn(pd.pot);
    const dropped = current && pd.id === current.id ? linkedPots(current).filter((n) => !others.includes(n)) : [];
    const data = {
      name: f.name.value,
      variety: f.variety.value,
      sown: f.sown.value,
      days_to_harvest: f.days_to_harvest.value ? Number(f.days_to_harvest.value) : null,
      notes: f.notes.value,
      color: f.color.value,
      linked_pots: others.length ? chosen : [],
    };
    const replaced = others.map(plantIn).filter((p) => p && p.name !== data.name.trim());
    if (replaced.length) {
      const list = replaced.map((p) => `${p.name} in pot ${p.pot}`).join(", ");
      if (!confirm(`Overwrite ${list} with ${data.name.trim()}?`)) return;
    }
    act(async () => {
      const added = pd.id === null;
      const plant = added
        ? await api("POST", "/api/plants", { ...data, pot: pd.pot })
        : await api("PATCH", `/api/plants/${pd.id}`, data);
      pd.id = plant.id;
      for (const pot of others) {
        const other = plantIn(pot);
        if (other) await api("PATCH", `/api/plants/${other.id}`, data);
        else await api("POST", "/api/plants", { ...data, pot });
      }
      for (const pot of dropped) {
        await api("PATCH", `/api/plants/${plantIn(pot).id}`, { linked_pots: [] });
      }
      showPots(await api("GET", "/api/pots"));
      openPot(plant.pot, added ? "events" : "edit");
    });
  };

  $("#pd-event").onsubmit = (e) => {
    e.preventDefault();
    const f = e.target;
    act(async () => {
      await api("POST", `/api/plants/${pd.id}/events`, { kind: f.kind.value, day: f.day.value, note: f.note.value });
      f.note.value = "";
    });
  };

  $("#pd-diary").onclick = (e) => {
    const del = e.target.closest(".d-del");
    if (del) act(() => api("DELETE", `/api/plants/${pd.id}/events/${del.dataset.event}`));
  };

  $("#pd-end").onsubmit = (e) => {
    e.preventDefault();
    const f = e.target;
    act(async () => {
      await api("POST", `/api/plants/${pd.id}/end`, { outcome: f.outcome.value, day: f.day.value });
      $("#plant-dialog").close();
    });
  };

  $("#pd-delete").onclick = () => {
    if (!confirm("Delete this plant and its diary? This cannot be undone.")) return;
    act(async () => {
      await api("DELETE", `/api/plants/${pd.id}`);
      $("#plant-dialog").close();
    });
  };

  $("#season-prev").onclick = () => setSeasonYear(seasonYear() - 1);
  $("#season-next").onclick = () => setSeasonYear(seasonYear() + 1);

  // ages, "days ago" and today's line move on at midnight
  setInterval(() => { renderPots(); loadSeason(); }, 3600 * 1000);
}

// ---- boot ---------------------------------------------------------------

async function main() {
  info = await (await fetch("/api/info")).json();
  buildCards();
  buildCharts();
  setupPlants();
  setupMenu();
  setupLogs();
  setupTips();
  for (const b of document.querySelectorAll(".lamp .modes button")) {
    b.onclick = () => setLampMode(b.dataset.mode);
  }
  for (const b of document.querySelectorAll(".heater .modes button")) {
    b.onclick = () => setHeaterMode(b.dataset.mode);
  }
  const fanSlider = $("#fan-speed");
  fanSlider.oninput = () => { $("#fan-speed-label").textContent = fmtFanSpeed(Number(fanSlider.value)); };
  fanSlider.onchange = () => setFan({ speed: Number(fanSlider.value) });
  for (const b of document.querySelectorAll(".fan .modes button")) {
    b.onclick = () => setFan({ mode: b.dataset.mode });
  }
  for (const b of document.querySelectorAll("#ranges button")) {
    b.onclick = () => { hours = Number(b.dataset.hours); loadHistory(); };
  }
  for (const b of document.querySelectorAll("#chart-sets button")) b.onclick = () => showChartSet(b.dataset.set);
  let set = "overview";
  try { set = localStorage.getItem("chart-set") ?? set; } catch { /* private mode */ }
  showChartSet(set);
  setInterval(showUptime, 60 * 1000);
  await Promise.all([loadHistory(), setupCamera()]);
  connect();
}

main();
