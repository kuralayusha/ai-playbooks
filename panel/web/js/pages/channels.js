import { ChannelControls } from "/static/js/controls.js";
import { SecretRow } from "/static/js/settings-form.js";
import { html, t, useData, useState, Data, PageHead, Badge, Icon, Link, Empty, Time, Table, Pager, CommandHint, resultState, resultLabel } from "/static/js/lib.js";

function channelState(c) {
  if (!c.configured) return { state: "unknown", label: t("panel.channel.not_set_up") };
  const n = c.notifications_7d;
  if (n.failed && !c.last_ok) return { state: "problem", label: t("panel.channel.failing") };
  if (n.failed && c.last_failed && (!c.last_ok || c.last_failed > c.last_ok)) return { state: "warn", label: t("panel.channel.last_failed") };
  return { state: "ok", label: t("panel.channel.set_up") };
}

function usedBy(c) {
  const parts = c.used_by.routes.map((r) => html`<span class="tag"><${Link} href=${"/playbooks/" + r}>${r}</${Link}></span>`);
  const bundles = c.used_by.bundles.map((b) => html`<span class="tag">${t("panel.channel.bundle")} ${b}</span>`);
  if (!parts.length && !bundles.length) return html`<span class="muted">${t("panel.channel.unused")}</span>`;
  return html`${parts}${bundles}`;
}

export function Channels() {
  const res = useData("/api/channels");
  return html`<${PageHead} title=${t("panel.channels.title")} />
    <p class="muted">${t("panel.channels.intro")}</p>
    <${Data} res=${res}>${(d) => {
      const none = !d.channels.some((c) => c.configured);
      return html`${none && html`<${Empty}>${t("panel.channels.empty")} <${CommandHint}>aipb channel add telegram</${CommandHint}></${Empty}>`}
        ${d.quiet.on && html`<p class="note">${t("panel.channels.quiet", { start: d.quiet.start, end: d.quiet.end, tz: d.quiet.tz })}${d.held ? " " + t("panel.overview.held", { n: d.held }) : ""}</p>`}
        <${Table} caption=${t("panel.channels.caption")} rowKey=${(c) => c.id} rows=${d.channels} cols=${[
          { label: t("panel.col.channel"), render: (c) => html`<${Link} href=${"/channels/" + c.id}>${c.name}</${Link}>` },
          { label: t("panel.col.status"), render: (c) => { const s = channelState(c); return html`<${Badge} state=${s.state} label=${s.label} />`; } },
          { label: t("panel.col.used_by"), render: usedBy },
          { label: t("panel.col.last7"), render: (c) => c.configured ? t("panel.channel.counts", c.notifications_7d) : html`<span class="muted">-</span>` },
          { label: t("panel.col.last_ok"), render: (c) => html`<${Time} value=${c.last_ok} />` }]} />`;
    }}</${Data}>`;
}

export function ChannelDetail({ id }) {
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState("");
  const res = useData(`/api/channels/${id}?limit=25&offset=${offset}` + (result ? `&result=${result}` : ""));
  const crumbs = html`<${Link} href="/channels">${t("panel.nav.channels")}</${Link}>`;
  return html`<${Data} res=${res}>${(d) => {
    const c = d.channel;
    const s = channelState(c);
    return html`<${PageHead} title=${c.name} crumbs=${crumbs} actions=${html`<${Badge} state=${s.state} label=${s.label} />`} />
      <section class="section" aria-labelledby="ch-info"><h2 id="ch-info">${t("panel.channel.details")}</h2>
        <dl class="kv">
          <dt>${t("panel.channel.id")}</dt><dd><code>${c.id}</code></dd>
          <dt>${t("panel.col.used_by")}</dt><dd>${usedBy(c)}</dd>
          <dt>${t("panel.channel.network")}</dt><dd>${c.network.length ? c.network.join(", ") : t("panel.channel.network_you")}</dd>
          <dt>${t("panel.col.last7")}</dt><dd>${c.configured ? t("panel.channel.counts", c.notifications_7d) : "-"}</dd>
          <dt>${t("panel.col.last_ok")}</dt><dd><${Time} value=${c.last_ok} /></dd>
          <dt>${t("panel.channel.last_failed")}</dt><dd><${Time} value=${c.last_failed} /></dd>
          <dt>${t("panel.channel.guide")}</dt><dd>${c.guide ? html`<code>${c.guide}</code>` : "-"}</dd>
        </dl></section>
      ${c.configured && html`<section class="section" aria-labelledby="ch-set"><h2 id="ch-set">${t("panel.settings.title")}</h2>
        <${Table} caption=${t("panel.settings.caption")} rows=${c.settings || []} rowKey=${(r) => r.key} cols=${[
          { label: t("panel.col.setting"), render: (r) => html`<code>${r.key}</code>` },
          { label: t("panel.col.value"), render: (r) => r.secret ? html`<span><${Icon} name="lock" /> ${r.set ? t("panel.settings.secret_set") : t("panel.settings.secret_missing")}</span>` : html`<span class="break">${r.value}</span>` }]} />
        <p class="muted small">${t("panel.settings.secret_note")}</p>
        <ul class="plain" aria-label=${t("panel.ctl.set.secrets")}>${(c.settings || []).filter((r) => r.secret).map((r) => html`<${SecretRow} key=${r.key} p=${{ id: c.id }} s=${r} scope="channel" onChange=${res.reload} />`)}</ul></section>`}
      <${ChannelControls} c=${c} onChange=${res.reload} />
      <section class="section" aria-labelledby="ch-hist"><h2 id="ch-hist">${t("panel.channel.history")}</h2>
        <div class="filters"><div class="field"><label for="f-result">${t("panel.filter.result")}</label>
          <select id="f-result" value=${result} onChange=${(e) => { setResult(e.target.value); setOffset(0); }}>
            <option value="">${t("panel.filter.all")}</option>${["ok", "held", "failed", "off"].map((r) => html`<option value=${r}>${resultLabel(r)}</option>`)}</select></div></div>
        ${d.events.length === 0 ? html`<${Empty}>${t("panel.channel.history_empty")}</${Empty}>` : html`
          <${Table} caption=${t("panel.channel.history_caption", { name: c.name })} rows=${d.events} rowKey=${(e, i) => e.ts + i} cols=${[
            { label: t("panel.col.time"), render: (e) => html`<${Time} value=${e.ts} />` },
            { label: t("panel.col.source"), render: (e) => e.source },
            { label: t("panel.col.level"), render: (e) => e.severity || "" },
            { label: t("panel.col.title"), render: (e) => html`<span class="break">${e.title || ""}</span>` },
            { label: t("panel.col.result"), render: (e) => html`<${Badge} state=${resultState(e.result)} label=${resultLabel(e.result)} />` }]} />
          <${Pager} offset=${d.offset} limit=${d.limit} hasMore=${d.has_more} onPage=${setOffset} />`}
      </section>`;
  }}</${Data}>`;
}
