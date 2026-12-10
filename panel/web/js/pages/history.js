import { html, t, useData, useState, Data, PageHead, Badge, Link, Empty, Time, Table, Pager, fmtNum, resultState, resultLabel, eventSummary, eventResult, navigate } from "/static/js/lib.js";

const KINDS = ["notification", "run", "incident", "text", "ai"];

function initial() {
  const q = new URLSearchParams(location.search);
  return { since: q.get("since") || "7d", kind: q.get("kind") || "", source: q.get("source") || "", result: q.get("result") || "" };
}

function Rollups({ list }) {
  const rows = [];
  for (const m of list) {
    if (m.days && Object.keys(m.days).length) {
      for (const [day, s] of Object.entries(m.days)) rows.push({ key: day, n: s.notifications.total, failed: (s.notifications.by_result || {}).failed || 0, runs: s.runs.total, runs_failed: s.runs.failed, inc: s.incidents.opened });
    } else if (m.totals) {
      rows.push({ key: m.month, n: m.totals.notifications, failed: (m.totals.by_result || {}).failed || 0, runs: m.totals.runs, runs_failed: m.totals.runs_failed, inc: m.totals.incidents_opened });
    }
  }
  rows.sort((a, b) => (a.key < b.key ? 1 : -1));
  if (!rows.length) return html`<${Empty}>${t("panel.history.no_rollups")}</${Empty}>`;
  return html`<${Table} caption=${t("panel.history.rollups_caption")} rows=${rows.slice(0, 60)} rowKey=${(r) => r.key} cols=${[
    { label: t("panel.col.day"), render: (r) => r.key },
    { label: t("panel.col.notifications"), num: true, render: (r) => fmtNum(r.n) },
    { label: t("panel.col.failed"), num: true, render: (r) => fmtNum(r.failed) },
    { label: t("panel.col.runs"), num: true, render: (r) => fmtNum(r.runs) },
    { label: t("panel.col.runs_failed"), num: true, render: (r) => fmtNum(r.runs_failed) },
    { label: t("panel.col.incidents"), num: true, render: (r) => fmtNum(r.inc) }]} />`;
}

export function History() {
  const [f, setF] = useState(initial());
  const [offset, setOffset] = useState(0);
  const qs = new URLSearchParams({ limit: "25", offset: String(offset), since: f.since });
  for (const k of ["kind", "source", "result"]) if (f[k]) qs.set(k, f[k]);
  const res = useData("/api/history?" + qs.toString());
  const set = (k) => (e) => { setF({ ...f, [k]: e.target.value }); setOffset(0); };
  return html`<${PageHead} title=${t("panel.history.title")} />
    <p class="muted">${t("panel.history.intro")}</p>
    <form class="filters" role="search" aria-label=${t("panel.history.filters")} onSubmit=${(e) => e.preventDefault()}>
      <div class="field"><label for="h-since">${t("panel.filter.range")}</label><select id="h-since" value=${f.since} onChange=${set("since")}>
        ${[["24h", "panel.range.24h"], ["7d", "panel.range.7d"], ["30d", "panel.range.30d"]].map(([v, k]) => html`<option value=${v}>${t(k)}</option>`)}</select></div>
      <div class="field"><label for="h-kind">${t("panel.filter.kind")}</label><select id="h-kind" value=${f.kind} onChange=${set("kind")}>
        <option value="">${t("panel.filter.all")}</option>${KINDS.map((k) => html`<option value=${k}>${t("panel.kind." + k)}</option>`)}</select></div>
      <div class="field"><label for="h-source">${t("panel.filter.source")}</label><select id="h-source" value=${f.source} onChange=${set("source")}>
        <option value="">${t("panel.filter.all")}</option>${((res.data && res.data.sources) || []).concat(f.source && !((res.data && res.data.sources) || []).includes(f.source) ? [f.source] : []).map((s) => html`<option value=${s}>${s}</option>`)}</select></div>
      <div class="field"><label for="h-result">${t("panel.filter.result")}</label><select id="h-result" value=${f.result} onChange=${set("result")}>
        <option value="">${t("panel.filter.all")}</option>${["ok", "held", "failed", "off"].map((r) => html`<option value=${r}>${resultLabel(r)}</option>`)}</select></div>
    </form>
    <${Data} res=${res}>${(d) => html`
      ${d.events.length === 0 ? html`<${Empty}>${t("panel.history.empty")}</${Empty}>` : html`
        <${Table} caption=${t("panel.history.caption")} rows=${d.events} rowKey=${(e, i) => e.ts + e.kind + i} cols=${[
          { label: t("panel.col.time"), render: (e) => html`<${Time} value=${e.ts} />` },
          { label: t("panel.col.kind"), render: (e) => t("panel.kind." + e.kind) },
          { label: t("panel.col.source"), render: (e) => e.source },
          { label: t("panel.col.what"), render: (e) => html`<span class="break">${eventSummary(e)}</span>` },
          { label: t("panel.col.result"), render: (e) => { const r = eventResult(e); return r ? html`<${Badge} state=${resultState(r)} label=${resultLabel(r)} />` : html`<span class="muted">-</span>`; } }]} />
        <${Pager} offset=${d.offset} limit=${d.limit} hasMore=${d.has_more} onPage=${setOffset} />`}
      ${d.rollups && html`<section class="section" aria-labelledby="h-roll"><h2 id="h-roll">${t("panel.history.older")}</h2>
        <p class="muted small">${t("panel.history.older_note", { days: d.settings.detail_days })}</p><${Rollups} list=${d.rollups} /></section>`}`}
    </${Data}>`;
}
