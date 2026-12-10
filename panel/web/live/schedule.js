import { html, t, useData, useState, PageHead, Data, Badge, Icon, Link, Empty, Table, Time, describeCron, fmtNum, store } from "/static/js/lib.js";
import { BarChart, Figure } from "/static/live/chart.js";

function dayName(date, opts) {
  try { return new Intl.DateTimeFormat(store.language, Object.assign({ timeZone: "UTC" }, opts)).format(new Date(date + "T12:00:00Z")); } catch (e) { return date; }
}

function noteText(n) {
  if (n.kind === "ai_overlap") return t("panel.sched.note.overlap", { a: n.playbook, b: n.other, time: n.time, minutes: n.minutes });
  if (n.kind === "night_crowded") return t("panel.sched.note.night", { ids: n.ids.join(", ") });
  if (n.kind === "over_limit") return t("panel.sched.note.over_limit", { runs: n.runs, limit: n.limit });
  return "";
}

function Notes({ d }) {
  const notes = d.notes.map((n) => ({ ...n, minutes: d.overlap_minutes }));
  return html`<section class="section" aria-labelledby="sn-h"><h2 id="sn-h">${t("panel.sched.notes")}</h2>
    ${notes.length === 0 ? html`<p><${Badge} state="ok" label=${t("panel.sched.no_notes_badge")} /> ${t("panel.sched.no_notes")}</p>`
      : html`<ul class="plain">${notes.map((n, i) => html`<li key=${i} class="row"><${Badge} state="warn" /><span class="break">${noteText(n)}</span></li>`)}</ul>`}
    <p class="muted small">${t("panel.sched.notes_info")}</p></section>`;
}

function Density({ d }) {
  const [day, setDay] = useState(0);
  const run = d.playbooks.filter((p) => p.days[day] > 0 && !p.paused);
  const hours = Array.from({ length: 24 }, (_, h) => ({ ai: 0, other: 0, h }));
  for (const p of run) p.per_hour.forEach((n, h) => { if (p.ai && !p.frequent) hours[h].ai += n; else hours[h].other += n; });
  const bars = hours.map((x) => ({ label: String(x.h).padStart(2, "0"), a: x.ai, b: x.other }));
  const total = (x) => x.ai + x.other;
  const busy = hours.reduce((m, x) => (total(x) > total(m) ? x : m), hours[0]);
  const nightAi = hours.slice(Math.floor(d.night[0] / 60), Math.floor(d.night[1] / 60)).reduce((s, x) => s + x.ai, 0);
  const label = dayName(d.dates[day], { weekday: "long", day: "numeric", month: "short" });
  const summary = total(busy) ? t("panel.sched.density_sum", { day: label, hour: String(busy.h).padStart(2, "0") + ":00", n: total(busy), night: nightAi }) : t("panel.sched.density_none", { day: label });
  return html`<section class="section" aria-labelledby="sd-h"><h2 id="sd-h">${t("panel.sched.density")}</h2>
    <div class="field inline"><label for="sd-day">${t("panel.sched.pick_day")}</label>
      <select id="sd-day" value=${String(day)} onChange=${(e) => setDay(Number(e.target.value))}>${d.dates.map((x, i) => html`<option value=${String(i)}>${dayName(x, { weekday: "long", day: "numeric", month: "short" })}</option>`)}</select></div>
    <${Figure} id="fg-density" title=${t("panel.sched.density_title", { day: label })} summary=${summary}
      chart=${html`<${BarChart} id="fg-density-svg" title=${t("panel.sched.density_title", { day: label })} desc=${summary} bars=${bars} fmtY=${(v) => fmtNum(Math.round(v * 10) / 10)}
        labelEvery=${3} aName=${t("panel.sched.key_ai")} bName=${t("panel.sched.key_other")} />`}
      table=${{ caption: t("panel.sched.density_title", { day: label }), rows: hours.filter((x) => total(x) > 0), cols: [{ label: t("panel.sched.col_hour"), render: (r) => String(r.h).padStart(2, "0") + ":00" },
        { label: t("panel.sched.key_ai"), num: true, render: (r) => fmtNum(r.ai) }, { label: t("panel.sched.key_other"), num: true, render: (r) => fmtNum(r.other) }] }} />
    </section>`;
}

function when(p) {
  if (!p.cron) return t("panel.pb.no_schedule");
  if (p.frequent) return describeCron(p.cron) || t("panel.sched.per_day", { n: p.runs_per_day });
  return p.times.slice(0, 6).join(", ") + (p.times.length > 6 ? " ..." : "");
}

function Week({ d }) {
  const rows = d.playbooks;
  if (!rows.length) return html`<${Empty}>${t("panel.sched.empty")}</${Empty}>`;
  const dayCols = d.dates.map((x, i) => ({ label: dayName(x, { weekday: "short", day: "numeric" }), num: true, render: (p) => (p.days[i] ? fmtNum(p.days[i]) : "-") }));
  return html`<${Table} caption=${t("panel.sched.week_caption", { tz: d.timezone || "" })} rows=${rows} rowKey=${(p) => p.id} cols=${[
    { label: t("panel.col.playbook"), render: (p) => html`<${Link} href=${"/playbooks/" + p.id}>${p.name}</${Link}>` },
    { label: t("panel.pb.schedule"), render: (p) => html`<span>${when(p)}</span>${p.cron && html` <code>${p.cron}</code>`}` },
    { label: t("panel.sched.col_ai"), render: (p) => (p.ai ? html`<span class="tag">${t("panel.sched.uses_ai")}</span>` : html`<span class="muted">-</span>`) },
    { label: t("panel.col.status"), render: (p) => (p.paused ? html`<${Badge} state="paused" />` : p.cron ? html`<${Badge} state="ok" />` : html`<span class="muted">-</span>`) },
    { label: t("panel.col.next_run"), render: (p) => html`<${Time} value=${p.next_run} />` }].concat(dayCols)} />
    <p class="muted small">${t("panel.sched.week_note")}</p>`;
}

export function Schedule() {
  const res = useData("/api/schedule");
  return html`<${PageHead} title=${t("panel.sched.title")} actions=${html`<button type="button" onClick=${res.reload}><${Icon} name="refresh-cw" />${t("panel.refresh")}</button>`} />
    <p class="muted">${t("panel.sched.intro")}</p>
    <${Data} res=${res}>${(d) => html`
      <p class="muted small">${t("panel.sched.tz", { tz: d.timezone || "?" })}</p>
      <${Notes} d=${d} />
      <${Density} d=${d} />
      <section class="section" aria-labelledby="sw-h"><h2 id="sw-h">${t("panel.sched.week")}</h2><${Week} d=${d} /></section>`}</${Data}>`;
}
