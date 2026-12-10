// The closed widget catalog (PANEL.md). The server has already read and shaped the data (server/widgets.py); this file
// only draws it, and every value becomes a text node. Loaded when a playbook page needs it.
import { html, t, store, useState, useEffect, useRef, Icon, Badge, Empty, Time, Table, fmtTime, fmtNum, resultLabel, resultState } from "/static/js/lib.js";
import { runAction, errorText, ResultNote, useResult, announce } from "/static/js/controls.js";
import { SettingsForm } from "/static/js/settings-form.js";
import { LineChart, Figure, bucketRows } from "/static/live/chart.js";
import { Extensions } from "/static/live/ext.js";

const NONE = "-";

function num(v) {
  if (typeof v === "number") return v;
  if (typeof v === "string" && v.trim() !== "" && isFinite(Number(v))) return Number(v);
  return null;
}

function unitNumber(n, unit) {
  try { return new Intl.NumberFormat(store.language, { style: "unit", unit, unitDisplay: "short", maximumFractionDigits: 0 }).format(n); }
  catch (e) { return fmtNum(n) + " " + unit; }
}

function duration(s) {
  if (s < 90) return unitNumber(Math.round(s), "second");
  if (s < 5400) return unitNumber(Math.round(s / 60), "minute");
  if (s < 172800) return unitNumber(Math.round(s / 360) / 10, "hour");
  return unitNumber(Math.round(s / 86400), "day");
}

function bytes(n) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
  return fmtNum(Math.round(n * 10) / 10) + " " + units[i];
}

// One value in one of the schema's formats. Everything renders as text.
export function plain(v, format, unit) {
  if (v === null || v === undefined || v === "") return NONE;
  if (v === true) return t("panel.w.yes");
  if (v === false) return t("panel.w.no");
  const n = num(v);
  const tail = unit ? " " + unit : "";
  if (n !== null) {
    if (format === "percent") return fmtNum(Math.round(n * 10) / 10) + "%";
    if (format === "bytes") return bytes(n);
    if (format === "duration") return unit ? fmtNum(Math.round(n)) + tail : duration(n);
    if (format === "number") return fmtNum(Math.round(n * 100) / 100) + tail;
    if (format === "time" || format === "relative_time") return n > 0 ? fmtTime(n) : NONE;
  }
  return String(v) + tail;
}

function Value({ v, format, unit }) {
  if (format === "status") return html`<${Badge} state=${String(v)} />`;
  if (format === "badge" && v !== null && v !== undefined && v !== "") return html`<span class="tag">${plain(v)}</span>`;
  if (format === "time" || format === "relative_time") {
    if (v === null || v === undefined || v === "" || v === 0) return html`<span class="muted">${NONE}</span>`;
    const d = new Date(typeof v === "number" ? v * 1000 : v);
    if (isNaN(d)) return html`<span class="break">${String(v)}</span>`;
    return format === "time" ? html`<time datetime=${d.toISOString()}>${fmtTime(v)}</time>` : html`<${Time} value=${v} />`;
  }
  return html`<span class="break">${plain(v, format, unit)}</span>`;
}

// The safe Markdown subset for author-written notes: paragraphs, "- " lists, **bold** and `code`. No links, images or HTML.
function inline(text) {
  return String(text).split(/(\*\*[^*]+\*\*|`[^`]+`)/).map((part) => {
    if (/^\*\*[^*]+\*\*$/.test(part)) return html`<strong>${part.slice(2, -2)}</strong>`;
    if (/^`[^`]+`$/.test(part)) return html`<code>${part.slice(1, -1)}</code>`;
    return part;
  });
}

export function Markdown({ text }) {
  return String(text).split(/\n\s*\n/).map((block) => {
    const lines = block.split("\n").filter((l) => l.trim() !== "");
    if (lines.length && lines.every((l) => /^\s*- /.test(l))) return html`<ul>${lines.map((l) => html`<li>${inline(l.replace(/^\s*- /, ""))}</li>`)}</ul>`;
    return html`<p>${inline(lines.join(" "))}</p>`;
  });
}

function Stat({ w }) {
  return html`<p class="big break"><${Value} v=${w.value} format=${w.format} unit=${w.unit} /></p>
    ${w.status && html`<p><${Badge} state=${w.status} /></p>`}`;
}

function Status({ w }) {
  return html`<p><${Badge} state=${w.status} /></p>${w.note && html`<p class="break muted">${w.note}</p>`}`;
}

function TableWidget({ w }) {
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(w.rows.length / w.page_size));
  const cur = Math.min(page, pages - 1);
  return html`<${Table} caption=${html`<span class="sr-only">${w.title}</span>`} rows=${w.rows.slice(cur * w.page_size, (cur + 1) * w.page_size)}
      rowKey=${(r, i) => cur + "-" + i}
      cols=${w.columns.map((c) => ({ label: c.label, num: c.align === "end", render: (r) => html`<${Value} v=${r[c.key]} format=${c.format} />` }))} />
    ${pages > 1 && html`<nav class="pager" aria-label=${t("panel.w.pages", { title: w.title })}>
      <button type="button" disabled=${cur === 0} onClick=${() => setPage(cur - 1)}><${Icon} name="chevron-left" />${t("panel.w.prev")}</button>
      <span class="muted small" role="status">${t("panel.w.page", { page: cur + 1, pages })}</span>
      <button type="button" disabled=${cur >= pages - 1} onClick=${() => setPage(cur + 1)}>${t("panel.w.next")}<${Icon} name="chevron-right" /></button></nav>`}
    ${w.total > w.rows.length && html`<p class="muted small">${t("panel.w.capped", { n: w.rows.length, total: w.total })}</p>`}`;
}

// A list field called `at` or `*_at` is a time; everything else is shown as it is.
function listFormat(name) { return /(^|_)at$/.test(name) ? "relative_time" : "text"; }

function ListWidget({ w }) {
  return html`<ul class="plain">${w.items.map((it) => html`<li class="row">
    ${it.status && html`<${Badge} state=${it.status} />`}<strong class="break"><${Value} v=${it.primary} format=${listFormat(w.primary)} /></strong>
    ${w.secondary && html`<span class="muted"><${Value} v=${it.secondary} format=${listFormat(w.secondary)} /></span>`}</li>`)}</ul>`;
}

function shortLabel(s) {
  const x = String(s).replace(/^[a-z]+:\/\//, "").replace(/\/$/, "");
  return x.length > 14 ? x.slice(0, 13) + "…" : x;
}

function Series({ w }) {
  const fmt = (v) => plain(v, w.format, w.unit);
  const axis = (v) => (w.format === "percent" ? plain(v, "percent") : w.format === "bytes" ? bytes(v) : fmtNum(Math.round(v * 10) / 10));
  const groups = [];
  for (let i = 0; i < w.series.length; i += 3) groups.push(w.series.slice(i, i + 3));
  return html`${groups.map((g, n) => {
    const series = g.map((s, i) => ({ key: "s" + (n * 3 + i), label: s.label ? shortLabel(s.label) : w.title.slice(0, 14), name: s.label || w.title, data: s.data, last: s.last, max: s.max }));
    const summary = series.map((s) => t("panel.w.series_summary", { name: s.name, last: fmt(s.last), max: fmt(s.max) })).join(" ");
    const id = "w" + w.i + "-fig" + n;
    const title = groups.length > 1 ? `${w.title} (${n + 1}/${groups.length})` : w.title;
    return html`<${Figure} key=${id} id=${id} title=${title} summary=${summary}
      chart=${html`<${LineChart} id=${id + "-c"} title=${title} desc=${summary} ts=${w.ts} series=${series} fmtY=${axis}
        yMax=${w.format === "percent" ? 100 : undefined} range=${w.window === "7d" || w.window === "30d" ? "7d" : "24h"} />`}
      table=${{ caption: title, cols: [{ label: t("panel.col.time"), render: (r) => fmtTime(r.ts) }].concat(series.map((s) => ({ label: s.name, num: true, render: (r) => plain(r[s.key], w.format, w.unit) }))), rows: bucketRows(w.ts, series, 24) }} />`;
  })}${w.more > 0 && html`<p class="muted small">${t("panel.w.more_series", { n: w.more })}</p>`}`;
}

function Bars({ w }) {
  return html`<ul class="plain">${w.items.map((it) => {
    const pct = w.max > 0 ? Math.max(0, Math.min(100, (it.value / w.max) * 100)) : 0;
    return html`<li><div class="row bar-row"><span class="break">${plain(it.label)}</span><strong>${plain(it.value, w.format)}</strong></div>
      <svg class="bar-line" viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true" focusable="false">
        <rect class="ch-bar-out" x="0" y="0" width="100" height="4" vector-effect="non-scaling-stroke" /><rect class="ch-bar" x="0" y="0" width=${pct} height="4" /></svg></li>`;
  })}</ul>`;
}

const LEVEL_STATE = { critical: "problem", warning: "warn", resolved: "ok" };

function FeedItem({ e }) {
  const state = e.result === "resolved" ? "ok" : LEVEL_STATE[e.level] || (e.result ? resultState(e.result) : "");
  const label = e.result === "resolved" ? t("panel.w.resolved") : e.level ? t("panel.w.level_" + e.level) : e.result ? resultLabel(e.result) : "";
  return html`<li><div class="row">${state && html`<${Badge} state=${state} label=${label} />`}${e.category && html`<span class="tag">${e.category}</span>`}
      <span class="break">${e.title || NONE}</span></div>
    <p class="muted small"><${Time} value=${e.at} />${e.duration_s ? " · " + duration(e.duration_s) : ""}${e.channel ? " · " + e.channel : ""}</p>
    ${e.detail && html`<p class="small break">${e.detail}</p>`}</li>`;
}

function Feed({ w }) {
  if (w.group_by !== "day") return html`<ul class="plain">${w.items.map((e) => html`<${FeedItem} e=${e} />`)}</ul>`;
  const days = [];
  for (const e of w.items) {
    const day = e.date || (e.at ? fmtTime(e.at, { dateStyle: "full", timeStyle: undefined }) : NONE);
    if (!days.length || days[days.length - 1].day !== day) days.push({ day, items: [] });
    days[days.length - 1].items.push(e);
  }
  return days.map((d) => html`<h3>${d.day}</h3><ul class="plain">${d.items.map((e) => html`<${FeedItem} e=${e} />`)}</ul>`);
}

function Kv({ w }) {
  return html`<dl class="kv">${w.items.map((it) => html`<dt>${it.label}</dt><dd><${Value} v=${it.value} format=${it.format} /></dd>`)}</dl>`;
}

function FormWidget({ w, p, onChange }) {
  const keys = new Set(w.keys);
  const settings = p.settings.filter((s) => keys.has(s.key) || s.key === "HISTORY");
  return html`<${SettingsForm} p=${Object.assign({}, p, { settings })} onChange=${onChange} />`;
}

const DRAW = { stat: Stat, status: Status, table: TableWidget, list: ListWidget, series: Series, bar: Bars, events: Feed, timeline: Feed,
  kv: Kv, markdown: ({ w }) => html`<${Markdown} text=${w.content} />`, form: FormWidget };

function Widget({ w, p, onChange }) {
  const id = "w-" + w.i;
  const Draw = DRAW[w.type];
  let body;
  if (w.state === "unsupported" || !Draw) body = html`<div class="empty">${t("panel.w.unsupported", { type: w.type })}</div>`;
  else if (w.state === "invalid") body = html`<div class="empty">${t("panel.w.invalid")} <code>aipb panel check ${p.id}</code></div>`;
  else if (w.state === "too_large") body = html`<div class="empty">${t("panel.w.too_large")}</div>`;
  else if (w.state === "history_off") body = html`<div class="empty">${w.empty_text || t("panel.w.history_off")}</div>`;
  else if (w.state === "empty") body = html`<div class="empty">${w.empty_text || t("panel.w.empty")}</div>`;
  else body = html`<${Draw} w=${w} p=${p} onChange=${onChange} />`;
  // a div, not a <section>: a widget may be titled like a section of the page, and two landmarks with one name confuse
  return html`<div class=${"card widget" + (w.span === 2 || w.type === "form" ? " span2" : "")} data-type=${w.type}>
    <h2 id=${id}>${w.title || w.type}</h2>${w.description && html`<p class="muted small">${w.description}</p>`}${body}</div>`;
}

// --- actions: the browser sends the playbook id and the action id, never a command --------------------------------

function Actions({ p, actions, onChange }) {
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(null);
  const [r, setR] = useResult();
  const yes = useRef(null);
  const opener = useRef(null);
  useEffect(() => { if (asking && yes.current) yes.current.focus(); }, [asking]);
  const close = () => { setAsking(null); if (opener.current) opener.current.focus(); };
  const run = async (a) => {
    setAsking(null); setBusy(true);
    try {
      const d = await runAction("action.run", { id: p.id, action: a.id, confirmed: true });
      const text = d.state === "running" ? t("panel.w.run_running", { label: a.label }) : d.rc === 0 ? t("panel.w.run_done", { label: a.label }) : t("panel.w.run_rc", { label: a.label, rc: d.rc });
      setR({ ok: d.state === "running" || d.rc === 0, text }); announce(text);
    } catch (x) { setR({ ok: false, text: errorText(x) }); }
    setBusy(false);
    if (opener.current) opener.current.focus();
    if (onChange) onChange();
  };
  return html`<div class="widget-actions">
    <div class="row">${actions.map((a) => html`<button type="button" disabled=${busy || p.paused} data-action=${a.id}
      onClick=${(e) => { opener.current = e.currentTarget; if (a.confirm) setAsking(a); else run(a); }}><${Icon} name="refresh-cw" />${a.label}</button>`)}
      ${p.paused && html`<span class="muted small">${t("panel.w.paused")}</span>`}</div>
    ${asking && html`<div class="note" role="group" aria-label=${asking.label}><p>${t("panel.w.confirm", { label: asking.label, name: p.name })}</p>
      <div class="row"><button type="button" ref=${yes} class="btn-primary" onClick=${() => run(asking)}>${asking.label}</button>
        <button type="button" onClick=${close}>${t("panel.ctl.reauth.cancel")}</button></div></div>`}
    <${ResultNote} r=${r} /></div>`;
}

export function PanelBlock({ p, view, onChange }) {
  return html`<div class="panel-block">
    ${view.problem && html`<p class="note">${t(view.problem === "version" ? "panel.w.block_version" : "panel.w.block_invalid")}</p>`}
    ${view.custom_block && html`<p><span class="tag">${t("panel.w.custom_block")}</span></p>`}
    ${view.reads.length > 0 && html`<p class="muted small">${t("panel.w.reads", { list: view.reads.join(", ") })}</p>`}
    ${view.actions.length > 0 && html`<${Actions} p=${p} actions=${view.actions} onChange=${onChange} />`}
    ${view.widgets.length > 0 && html`<div class="widgets">${view.widgets.map((w) => html`<${Widget} key=${w.i} w=${w} p=${p} onChange=${onChange} />`)}</div>`}
    ${view.extensions.length > 0 && html`<${Extensions} pid=${p.id} list=${view.extensions} />`}
  </div>`;
}
