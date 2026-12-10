import { html, t, useData, Data, PageHead, Badge, Icon, Link, Empty, Time, fmtNum, fmtBytes, store, useEffect } from "/static/js/lib.js";

// What needs attention, in plain words, and where to look. `kind` values come from `aipb api overview`.
function attentionRow(a) {
  const pb = a.playbook ? html`<${Link} href=${"/playbooks/" + a.playbook}>${a.playbook}</${Link}>` : null;
  switch (a.kind) {
    case "incident": return { state: a.severity === "critical" ? "problem" : "warn", text: html`${pb}: ${a.title}` };
    case "summary_problem": return { state: "problem", text: html`${pb}: ${a.title}` };
    case "summary_warn": return { state: "warn", text: html`${pb}: ${a.title}` };
    case "summary_stale": return { state: "unknown", text: html`${pb}: ${t("panel.attention.stale")} ${a.title}` };
    case "run_failed": return { state: "warn", text: html`${pb}: ${t("panel.attention.run_failed", { rc: a.rc })}` };
    case "no_channel": return { state: "warn", text: html`${t("panel.attention.no_channel")} <${Link} href="/channels">${t("panel.nav.channels")}</${Link}>` };
    case "channel_failing": return { state: "problem", text: html`<${Link} href=${"/channels/" + a.channel}>${a.channel}</${Link}>: ${t("panel.attention.channel_failing")}` };
    case "doctor": return { state: "warn", text: html`${t("panel.attention.doctor")} ${a.title}` };
    default: return { state: "warn", text: html`${a.kind} ${a.title || ""}` };
  }
}

export function Overview() {
  const res = useData("/api/overview");
  useEffect(() => {
    const onVis = () => { if (!document.hidden) res.reload(); };
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, [res.reload]);
  return html`<${PageHead} title=${t("panel.overview.title")} actions=${html`<button type="button" onClick=${res.reload}><${Icon} name="refresh-cw" />${t("panel.refresh")}</button>`} />
    <${Data} res=${res}>${(o) => html`<${OverviewBody} o=${o} />`}</${Data}>`;
}

function OverviewBody({ o }) {
  const rows = o.attention.map(attentionRow);
  const worst = rows.some((r) => r.state === "problem") ? "problem" : rows.length ? "warn" : "ok";
  const sentence = o.attention.length ? t("panel.overview.attention", { n: o.attention.length }) : t("panel.overview.ok");
  const n24 = o.last_24h;
  return html`
    <div class=${"answer is-" + worst} role="status">
      <${Badge} state=${worst} label=${worst === "ok" ? t("panel.state.ok") : worst === "warn" ? t("panel.state.warn") : t("panel.state.problem")} />
      <span>${sentence}</span>
    </div>
    ${rows.length > 0 && html`<section class="section" aria-labelledby="att-h"><h2 id="att-h">${t("panel.overview.look_first")}</h2>
      <ul class="plain">${rows.map((r) => html`<li class="row"><${Badge} state=${r.state} /><span class="break">${r.text}</span></li>`)}</ul></section>`}
    <div class="grid">
      <section class="card" aria-labelledby="c-pb"><h2 id="c-pb"><${Icon} name="layers" />${t("panel.nav.playbooks")}</h2>
        <p class="big">${fmtNum(o.playbooks.total)}</p>
        <p class="muted small">${t("panel.overview.pb_detail", { paused: o.playbooks.paused, custom: o.playbooks.customized })}</p>
        <p><${Link} href="/playbooks">${t("panel.overview.see_playbooks")}</${Link}></p></section>
      <section class="card" aria-labelledby="c-ch"><h2 id="c-ch"><${Icon} name="bell" />${t("panel.nav.channels")}</h2>
        <p class="big">${fmtNum(o.channels.configured.length)}</p>
        <p class="muted small">${o.channels.configured.length ? o.channels.configured.join(", ") : t("panel.overview.no_channels")}${o.channels.held ? " · " + t("panel.overview.held", { n: o.channels.held }) : ""}</p>
        <p><${Link} href="/channels">${t("panel.overview.see_channels")}</${Link}></p></section>
      <section class="card" aria-labelledby="c-nt"><h2 id="c-nt"><${Icon} name="send" />${t("panel.overview.notifications_24h")}</h2>
        <p class="big">${fmtNum(n24.notifications.total)}</p>
        <p class="muted small">${t("panel.overview.failed_n", { n: (n24.notifications.by_result.failed || 0) })}</p></section>
      <section class="card" aria-labelledby="c-rn"><h2 id="c-rn"><${Icon} name="refresh-cw" />${t("panel.overview.runs_24h")}</h2>
        <p class="big">${fmtNum(n24.runs.total)}</p>
        <p class="muted small">${t("panel.overview.failed_n", { n: n24.runs.failed })}</p></section>
      <section class="card" aria-labelledby="c-in"><h2 id="c-in"><${Icon} name="triangle-alert" />${t("panel.overview.incidents")}</h2>
        <p class="big">${fmtNum(o.incidents_open.length)}</p>
        <p class="muted small">${t("panel.overview.incidents_24h", { opened: n24.incidents.opened, resolved: n24.incidents.resolved })}</p></section>
      <section class="card" aria-labelledby="c-ai"><h2 id="c-ai"><${Icon} name="server" />${t("panel.overview.ai_today")}</h2>
        ${o.ai.enabled ? html`<p class="big">${fmtNum(o.ai.today.used)}</p>
          <p class="muted small">${t("panel.overview.ai_of", { limit: o.ai.today.limit === null || o.ai.today.limit === undefined ? t("panel.unlimited") : fmtNum(o.ai.today.limit) })}</p>`
          : html`<p class="muted">${t("panel.overview.ai_off")}</p>`}</section>
    </div>
    <section class="section" aria-labelledby="abt-h"><h2 id="abt-h">${t("panel.overview.about")}</h2>
      <dl class="kv">
        <dt>${t("panel.overview.core")}</dt><dd>${o.core_version}</dd>
        <dt>${t("panel.overview.install_kind")}</dt><dd>${o.scope || ""}</dd>
        <dt>${t("panel.overview.history_size")}</dt><dd>${fmtBytes(o.events.bytes)} · ${t("panel.overview.history_days", { days: o.events.settings.detail_days })}</dd>
        <dt>${t("panel.overview.updated")}</dt><dd><${Time} value=${o.generated} /></dd>
      </dl></section>`;
}
