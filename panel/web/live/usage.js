import { html, t, useData, PageHead, Data, Badge, Icon, Empty, Table, Time, fmtNum, fmtTime, store } from "/static/js/lib.js";
import { BarChart, Figure } from "/static/live/chart.js";

function compact(n) {
  try { return new Intl.NumberFormat(store.language, { notation: "compact", maximumFractionDigits: 1 }).format(n); } catch (e) { return String(n); }
}

function dayLabel(date, opts) {
  try { return new Intl.DateTimeFormat(store.language, Object.assign({ timeZone: "UTC" }, opts)).format(new Date(date + "T12:00:00Z")); } catch (e) { return date; }
}

function duration(sec) {
  if (!sec) return "";
  const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
  return h ? t("panel.usage.dur_hm", { h, m }) : t("panel.usage.dur_m", { m: Math.max(1, m) });
}

function Card({ id, icon, title, value, sub }) {
  return html`<section class="card" aria-labelledby=${id}><h2 id=${id}><${Icon} name=${icon} />${title}</h2><p class="big">${value}</p><p class="muted small">${sub}</p></section>`;
}

function Mine({ a }) {
  if (!a.enabled) return html`<${Empty}>${t("panel.usage.ai_off")}</${Empty}>`;
  const w = a.last_7d, by = Object.entries(w.by_source).map(([source, v]) => ({ source, ...v }));
  const lim = a.today.limit === null || a.today.limit === undefined ? t("panel.unlimited") : fmtNum(a.today.limit);
  return html`<div class="grid">
      <${Card} id="u-today" icon="server" title=${t("panel.usage.today")} value=${fmtNum(a.today.used)} sub=${t("panel.usage.today_of", { limit: lim })} />
      <${Card} id="u-7d" icon="history" title=${t("panel.usage.calls_7d")} value=${fmtNum(w.calls)} sub=${t("panel.usage.calls_7d_sub", { failed: w.failed })} />
      <${Card} id="u-stop" icon="triangle-alert" title=${t("panel.usage.stopped")} value=${fmtNum(w.budget_reached + w.limit_hits)}
        sub=${t("panel.usage.stopped_sub", { budget: w.budget_reached, limit: w.limit_hits })} />
    </div>
    ${by.length === 0 ? html`<${Empty}>${t("panel.usage.no_calls")}</${Empty}>` : html`
      <${Table} caption=${t("panel.usage.by_source_caption")} rows=${by} rowKey=${(r) => r.source} cols=${[
        { label: t("panel.col.playbook"), render: (r) => r.source },
        { label: t("panel.usage.col_calls"), num: true, render: (r) => fmtNum(r.calls) },
        { label: t("panel.col.failed"), num: true, render: (r) => fmtNum(r.failed) },
        { label: t("panel.usage.col_avg"), num: true, render: (r) => t("panel.usage.seconds", { s: fmtNum(r.avg_seconds) }) }]} />`}`;
}

function windowRow(label, w) {
  return { label, input: w.input_tokens, output: w.output_tokens, write: w.cache_creation_input_tokens, read: w.cache_read_input_tokens, total: w.total_tokens, messages: w.messages };
}

function Claude({ c }) {
  if (!c.available) return html`<${Empty}>${t("panel.usage.cc_none")}</${Empty}>`;
  const rows = [windowRow(t("panel.usage.last_5h"), c.last_5h), windowRow(t("panel.usage.last_7d"), c.last_7d)];
  const daily = c.daily || [];
  const bars = daily.map((d) => ({ label: dayLabel(d.date, { month: "numeric", day: "numeric" }), a: d.total_tokens }));
  const busiest = daily.reduce((m, d) => (m === null || d.total_tokens > m.total_tokens ? d : m), null);
  const summary = busiest ? t("panel.usage.daily_sum", { date: dayLabel(busiest.date, { dateStyle: "medium" }), tokens: fmtNum(busiest.total_tokens) }) : t("panel.usage.daily_none");
  const models = Object.entries(c.by_model || {}).map(([model, v]) => ({ model, ...v }));
  const cols = [{ label: t("panel.usage.col_input"), num: true, key: "input" }, { label: t("panel.usage.col_output"), num: true, key: "output" },
    { label: t("panel.usage.col_cache_write"), num: true, key: "write" }, { label: t("panel.usage.col_cache_read"), num: true, key: "read" }];
  return html`<div class="grid">
      <${Card} id="u-5h" icon="clock" title=${t("panel.usage.last_5h")} value=${compact(c.last_5h.total_tokens)} sub=${t("panel.usage.tokens_msgs", { n: fmtNum(c.last_5h.messages) })} />
      <${Card} id="u-w" icon="calendar-clock" title=${t("panel.usage.last_7d")} value=${compact(c.last_7d.total_tokens)} sub=${t("panel.usage.tokens_msgs", { n: fmtNum(c.last_7d.messages) })} />
    </div>
    <p class="muted small">${t("panel.usage.cc_note")}${c.truncated ? " " + t("panel.usage.cc_truncated") : ""}</p>
    <${Table} caption=${t("panel.usage.tokens_caption")} rows=${rows} rowKey=${(r) => r.label} cols=${[{ label: t("panel.usage.col_window"), render: (r) => r.label }]
      .concat(cols.map((c2) => ({ label: c2.label, num: true, render: (r) => fmtNum(r[c2.key]) }))).concat([{ label: t("panel.usage.col_total"), num: true, render: (r) => fmtNum(r.total) }])} />
    ${daily.length > 0 && html`<${Figure} id="fg-daily" title=${t("panel.usage.daily_title")} summary=${summary}
      chart=${html`<${BarChart} id="fg-daily-svg" title=${t("panel.usage.daily_title")} desc=${summary} bars=${bars} fmtY=${compact} aName=${t("panel.usage.col_total")} />`}
      table=${{ caption: t("panel.usage.daily_title"), rows: daily.slice().reverse(), cols: [{ label: t("panel.col.day"), render: (r) => r.date }, { label: t("panel.usage.col_total"), num: true, render: (r) => fmtNum(r.total_tokens) },
        { label: t("panel.usage.col_messages"), num: true, render: (r) => fmtNum(r.messages) }] }} />`}
    ${models.length > 0 && html`<${Table} caption=${t("panel.usage.models_caption")} rows=${models} rowKey=${(r) => r.model} cols=${[
      { label: t("panel.usage.col_model"), render: (r) => r.model }, { label: t("panel.usage.col_total"), num: true, render: (r) => fmtNum(r.total_tokens) },
      { label: t("panel.usage.col_messages"), num: true, render: (r) => fmtNum(r.messages) }]} />`}`;
}

function Limits({ events }) {
  if (!events.length) return html`<${Empty}>${t("panel.usage.no_limits")}</${Empty}>`;
  const last = events[0];
  return html`<p class="note">${t("panel.usage.last_limit", { when: fmtTime(last.ts), lasted: last.lasted_seconds ? t("panel.usage.lasted", { d: duration(last.lasted_seconds) }) : t("panel.usage.lasted_unknown") })}</p>
    <${Table} caption=${t("panel.usage.limits_caption")} rows=${events} rowKey=${(r, i) => r.ts + i} cols=${[
      { label: t("panel.col.time"), render: (r) => html`<${Time} value=${r.ts} />` },
      { label: t("panel.col.source"), render: (r) => (r.source === "aipb" ? t("panel.usage.src_aipb", { what: r.what }) : t("panel.usage.src_claude")) },
      { label: t("panel.usage.col_lasted"), render: (r) => (r.lasted_seconds ? duration(r.lasted_seconds) : t("panel.usage.lasted_unknown")) }]} />`;
}

function Providers({ list }) {
  const names = Object.keys(list || {});
  if (!names.length) return null;   // no provider answered: the card stays hidden
  return html`<section class="section" aria-labelledby="up-h"><h2 id="up-h">${t("panel.usage.providers")}</h2>
    ${names.map((name) => html`<section class="card" key=${name} aria-labelledby=${"up-" + name}><h3 id=${"up-" + name}>${name}</h3>
      <dl class="kv">${Object.entries(list[name]).filter(([, v]) => ["string", "number", "boolean"].includes(typeof v)).map(([k, v]) => html`<${KV} key=${k} k=${k} v=${String(v)} />`)}</dl></section>`)}</section>`;
}

function KV({ k, v }) { return html`<dt>${k}</dt><dd>${v}</dd>`; }

export function Usage() {
  const res = useData("/api/usage");
  return html`<${PageHead} title=${t("panel.usage.title")} actions=${html`<button type="button" onClick=${res.reload}><${Icon} name="refresh-cw" />${t("panel.refresh")}</button>`} />
    <p class="muted">${t("panel.usage.intro")}</p>
    <div class="note" id="usage-honest"><p><strong>${t("panel.usage.no_remaining_title")}</strong></p><p>${t("panel.usage.no_remaining")}</p></div>
    <${Data} res=${res}>${(u) => html`
      <section class="section" aria-labelledby="l1-h"><h2 id="l1-h">${t("panel.usage.l1_title")} <${Badge} state="ok" label=${t("panel.usage.exact")} /></h2>
        <p class="muted small">${t("panel.usage.l1_note")}</p><${Mine} a=${u.aipb} /></section>
      <section class="section" aria-labelledby="l2-h"><h2 id="l2-h">${t("panel.usage.l2_title")} <${Badge} state="unknown" label=${t("panel.usage.estimate")} /></h2>
        <${Claude} c=${u.claude_code} /></section>
      <section class="section" aria-labelledby="l3-h"><h2 id="l3-h">${t("panel.usage.l3_title")} <${Badge} state="ok" label=${t("panel.usage.exact")} /></h2>
        <p class="muted small">${t("panel.usage.l3_note")}</p><${Limits} events=${u.limit_events} /></section>
      <${Providers} list=${u.providers} />`}</${Data}>`;
}
