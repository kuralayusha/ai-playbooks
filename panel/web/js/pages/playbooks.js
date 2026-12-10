import { PauseControl, RemoveHint, RouteEditor } from "/static/js/controls.js";
import { ScheduleEditor } from "/static/js/schedule-editor.js";
import { SettingsForm } from "/static/js/settings-form.js";
import { html, t, useData, Data, PageHead, Badge, Icon, Link, Empty, Time, Table, CommandHint, describeCron, fmtTime, playbookState, resultState, resultLabel, eventSummary, eventResult, useState, useEffect } from "/static/js/lib.js";

function Tags({ p }) {
  return html`${p.custom && html`<span class="tag">${t("panel.pb.custom")}</span>`}${p.tuned && !p.custom && html`<span class="tag">${t("panel.pb.tuned")}</span>`}`;
}

function stateLabel(p) {
  return t("panel.state." + playbookState(p));
}

function scheduleText(s) {
  if (!s || !s.cron) return html`<span class="muted">${t("panel.pb.no_schedule")}</span>`;
  const words = describeCron(s.cron);
  return html`<span>${words || t("panel.pb.custom_schedule")}</span> <code>${s.cron}</code>`;
}

function routeText(p) {
  if (!p.route) return html`<span class="muted">-</span>`;
  return p.route.mode === "on" ? (p.route.channels.join(", ") || "-") : t("panel.route." + p.route.mode);
}

export function Playbooks() {
  const res = useData("/api/playbooks");
  return html`<${PageHead} title=${t("panel.playbooks.title")} />
    <${Data} res=${res}>${(d) => d.playbooks.length === 0
      ? html`<${Empty}>${t("panel.playbooks.empty")} <${Link} href="/catalog">${t("panel.nav.catalog")}</${Link}></${Empty}>`
      : html`<${Table} caption=${t("panel.playbooks.caption")} rowKey=${(p) => p.id} rows=${d.playbooks} cols=${[
        { label: t("panel.col.playbook"), render: (p) => html`<div><${Link} href=${"/playbooks/" + p.id}>${p.name}</${Link}> <span class="muted small">${p.version}</span> <${Tags} p=${p} />
          ${p.summary && html`<div class="small muted break">${p.summary.line}</div>`}</div>` },
        { label: t("panel.col.status"), render: (p) => html`<div class="stack"><${Badge} state=${playbookState(p)} label=${stateLabel(p)} /><${PauseControl} p=${p} compact=${true} onChange=${res.reload} /></div>` },
        { label: t("panel.col.last_run"), render: (p) => html`<${Time} value=${p.last_run} />` },
        { label: t("panel.col.next_run"), render: (p) => p.paused ? html`<span class="muted">${t("panel.pb.skipped")}</span>` : p.schedule.next_run ? html`<${Time} value=${p.schedule.next_run} />` : html`<span class="muted">-</span>` },
        { label: t("panel.col.incidents"), num: true, render: (p) => String(p.open_incidents) },
        { label: t("panel.col.route"), render: routeText }]} />`}
    </${Data}>`;
}

function RouteSection({ p, onChange }) {
  const res = useData("/api/channels");
  return html`<${Data} res=${res}>${(d) => html`<${RouteEditor} p=${p} channels=${d.channels} onChange=${onChange} />`}</${Data}>`;
}

// The `panel` block: drawn by a module that is loaded only here. Without a block (or if it cannot load) the page below stands on its own.
function Block({ p, res, onChange }) {
  const [mod, setMod] = useState(null);
  useEffect(() => { import("/static/live/widgets.js").then(setMod, () => {}); }, []);
  const v = res.data;
  if (!v || !(v.block || v.problem || v.extensions.length)) return null;
  return mod ? html`<${mod.PanelBlock} p=${p} view=${v} onChange=${onChange} />` : html`<p class="muted" role="status">${t("panel.loading")}</p>`;
}

// Questions that no `form` widget of the block shows stay editable below it.
function OtherSettings({ p, res, onChange }) {
  if (res.loading && !res.data) return null;
  const forms = res.data ? res.data.widgets.filter((w) => w.type === "form" && w.state === "ok") : [];
  const shown = new Set(forms.reduce((all, w) => all.concat(w.keys), []));
  const rest = forms.length ? p.settings.filter((s) => !shown.has(s.key) && s.key !== "HISTORY") : p.settings;
  if (forms.length && rest.length === 0) return null;
  return html`<section class="section" aria-labelledby="pb-set"><h2 id="pb-set">${t(forms.length ? "panel.w.other_settings" : "panel.settings.title")}</h2>
    <${SettingsForm} p=${Object.assign({}, p, { settings: rest })} suffix=${forms.length ? "-other" : ""} onChange=${onChange} /></section>`;
}

export function PlaybookDetail({ id }) {
  const res = useData("/api/playbooks/" + id);
  const view = useData("/api/playbooks/" + id + "/panel");
  const reload = () => { res.reload(); view.reload(); };
  const crumbs = html`<${Link} href="/playbooks">${t("panel.nav.playbooks")}</${Link}>`;
  return html`<${Data} res=${res}>${(p) => {
    const st = playbookState(p);
    return html`<${PageHead} title=${p.name} crumbs=${crumbs} actions=${html`<${Badge} state=${st} label=${stateLabel(p)} /><${PauseControl} p=${p} onChange=${reload} />`} />
      <p class="muted">${p.description || p.pitch} <span class="small">v${p.version}</span> <${Tags} p=${p} /></p>
      ${p.paused && html`<p class="note"><strong>${t("panel.state.paused")}:</strong> ${t("panel.pb.paused_note")}</p>`}
      <${Block} p=${p} res=${view} onChange=${reload} />
      <div class="grid">
        <section class="card" aria-labelledby="pb-sum"><h2 id="pb-sum">${t("panel.pb.summary")}</h2>
          ${p.summary ? html`<p class="break">${p.summary.line}</p><p class="muted small"><${Time} value=${p.summary.updated} />${p.summary.stale ? " · " + t("panel.state.unknown") : ""}</p>` : html`<p class="muted">${t("panel.pb.no_summary")}</p>`}</section>
        <section class="card" aria-labelledby="pb-run"><h2 id="pb-run">${t("panel.pb.last_run")}</h2>
          <p><${Time} value=${p.last_run} /></p><p class="muted small">${p.last_rc === null || p.last_rc === undefined ? "" : t("panel.pb.exit", { rc: p.last_rc })}</p></section>
      </div>
      <section class="section" aria-labelledby="pb-sch"><h2 id="pb-sch">${t("panel.pb.schedule")}</h2>
        <dl class="kv">
          <dt>${t("panel.pb.runs")}</dt><dd>${scheduleText(p.schedule)}</dd>
          <dt>${t("panel.pb.schedule_source")}</dt><dd>${t("panel.pb.source_" + p.schedule.source)}${p.schedule.source === "override" ? html` (<code>${p.schedule.default_cron}</code>)` : ""}</dd>
          <dt>${t("panel.pb.timezone")}</dt><dd>${p.schedule.timezone}</dd>
          <dt>${t("panel.pb.next_runs")}</dt><dd>${p.paused ? t("panel.pb.skipped") : p.schedule.next_runs.length ? html`<ol class="plain">${p.schedule.next_runs.map((r) => html`<li>${fmtTime(r)}</li>`)}</ol>` : "-"}</dd>
          <dt>${t("panel.pb.route")}</dt><dd>${routeText(p)}</dd>
        </dl>
        <h3>${t("panel.ctl.sch.title")}</h3>
        <${ScheduleEditor} p=${p} onChange=${res.reload} />
      </section>
      <${RouteSection} p=${p} onChange=${res.reload} />
      ${p.incidents.length > 0 && html`<section class="section" aria-labelledby="pb-inc"><h2 id="pb-inc">${t("panel.pb.open_incidents")}</h2>
        <ul class="plain">${p.incidents.map((i) => html`<li class="row"><${Badge} state=${i.severity === "critical" ? "problem" : "warn"} /><span class="break"><strong>${i.title}</strong> ${i.detail}</span><${Time} value=${i.opened_at} /></li>`)}</ul></section>`}
      <${OtherSettings} p=${p} res=${view} onChange=${reload} />
      <section class="section" aria-labelledby="pb-info"><h2 id="pb-info">${t("panel.pb.how")}</h2>
        <dl class="kv">
          <dt>${t("panel.pb.network")}</dt><dd>${p.network.length ? p.network.join(", ") : t("panel.pb.network_none")}</dd>
          <dt>${t("panel.pb.ai")}</dt><dd>${p.ai ? t("panel.pb.ai_yes") : t("panel.pb.ai_no")}</dd>
          <dt>${t("panel.pb.autonomy")}</dt><dd>${p.autonomy_max}</dd>
          <dt>${t("panel.pb.history")}</dt><dd>${p.history}${p.data && p.data.retention_days ? " · " + t("panel.pb.retention", { days: p.data.retention_days }) : ""}</dd>
        </dl></section>
      <section class="section" aria-labelledby="pb-ev"><h2 id="pb-ev">${t("panel.pb.recent")}</h2>
        ${p.events.length === 0 ? html`<${Empty}>${t("panel.history.empty")}</${Empty}>` : html`
        <${Table} caption=${t("panel.pb.recent_caption")} rows=${p.events} rowKey=${(e, i) => e.ts + i} cols=${[
          { label: t("panel.col.time"), render: (e) => html`<${Time} value=${e.ts} />` },
          { label: t("panel.col.kind"), render: (e) => t("panel.kind." + e.kind) },
          { label: t("panel.col.what"), render: (e) => html`<span class="break">${eventSummary(e)}</span>` },
          { label: t("panel.col.result"), render: (e) => { const r = eventResult(e); return r ? html`<${Badge} state=${resultState(r)} label=${resultLabel(r)} />` : ""; } }]} />
        <p><${Link} href=${"/history?source=" + p.id}>${t("panel.pb.all_history")}</${Link}></p>`}</section>
      <${RemoveHint} id=${p.id} />`;
  }}</${Data}>`;
}
