import { html, t, useData, useState, Data, PageHead, Badge, Icon, Empty, Link } from "/static/js/lib.js";

function Requirements({ r }) {
  if (!r) return html`<p class="muted">${t("panel.catalog.no_requires")}</p>`;
  const ch = r.channels;
  return html`<dl class="kv">
    <dt>${t("panel.catalog.needs_channel")}</dt><dd>${ch && ch.min ? t("panel.catalog.channel_min", { n: ch.min }) + (ch.types && ch.types.length ? " (" + ch.types.join(", ") + ")" : "") : t("panel.catalog.none")}${ch && ch.buttons ? " · " + t("panel.catalog.buttons") : ""}</dd>
    <dt>${t("panel.catalog.secrets")}</dt><dd>${r.secrets && r.secrets.length ? html`<ul class="plain">${r.secrets.map((s) => html`<li><${Icon} name="lock" /> ${s.label}</li>`)}</ul>` : t("panel.catalog.none")}</dd>
    <dt>${t("panel.catalog.human_steps")}</dt><dd>${r.human_steps && r.human_steps.length ? html`<ul class="plain">${r.human_steps.map((s) => html`<li>${s.summary}</li>`)}</ul>` : t("panel.catalog.none")}</dd>
    <dt>${t("panel.catalog.agent")}</dt><dd>${r.agent_needed ? t("panel.catalog.agent_yes") + (r.agent_reason ? ": " + r.agent_reason : "") : t("panel.catalog.agent_no")}</dd>
    ${r.untrusted_input && r.untrusted_input.length ? html`<dt>${t("panel.catalog.reads")}</dt><dd>${r.untrusted_input.join(", ")} · ${t("panel.catalog.reads_note")}</dd>` : ""}
  </dl>`;
}

function Entry({ p }) {
  return html`<details><summary><span>${p.name}</span> <span class="muted small">${p.version}</span>
      <${Badge} state=${p.installed ? "ok" : "unknown"} label=${p.installed ? t("panel.catalog.installed") : t("panel.catalog.available")} />
      ${p.update_available && html` <${Badge} state="warn" label=${t("panel.catalog.update_badge")} />`}</summary>
    <p>${p.summary}</p>
    ${p.update_available && html`<p class="note">${t("panel.catalog.update", { new: p.version, old: p.installed_version })} <${Link} href=${"/install/" + p.id} class="btn">${t("panel.catalog.update_how")}<span class="sr-only"> ${p.name}</span></${Link}></p>`}
    ${!p.installed && html`<p><${Link} href=${"/install/" + p.id} class="btn">${t("panel.catalog.set_up")}<span class="sr-only"> ${p.name}</span></${Link}></p>`}
    ${p.pitch && p.pitch !== p.summary && html`<h2>${t("panel.catalog.how")}</h2><p>${p.pitch}</p>`}
    <h2>${t("panel.catalog.requirements")}</h2><${Requirements} r=${p.requires} />
    ${p.customize && p.customize.length > 0 && html`<h2>${t("panel.catalog.customize")}</h2><ul>${p.customize.map((c) => html`<li class="break">${c}</li>`)}</ul>`}
    <p class="muted small">${t("panel.catalog.core_min", { v: p.core_min || "-" })}${p.panel ? " · " + t("panel.catalog.panel_block", { w: (p.panel.widgets || []).length }) : ""}</p>
  </details>`;
}

export function Catalog() {
  const res = useData("/api/catalog");
  const [cat, setCat] = useState("");
  return html`<${PageHead} title=${t("panel.catalog.title")} />
    <p class="muted">${t("panel.catalog.intro")}</p>
    <${Data} res=${res}>${(d) => {
      const cats = [...new Set(d.playbooks.map((p) => p.category))].sort();
      const rows = d.playbooks.filter((p) => !cat || p.category === cat);
      const updates = d.playbooks.filter((p) => p.update_available);
      return html`${updates.length > 0 && html`<p class="note">${t("panel.catalog.updates", { n: updates.length, names: updates.map((p) => p.name).join(", ") })}</p>`}<div class="filters"><div class="field"><label for="f-cat">${t("panel.catalog.category")}</label>
        <select id="f-cat" value=${cat} onChange=${(e) => setCat(e.target.value)}><option value="">${t("panel.filter.all")}</option>${cats.map((c) => html`<option value=${c}>${c}</option>`)}</select></div></div>
        ${rows.length === 0 ? html`<${Empty}>${t("panel.catalog.empty")}</${Empty}>` : rows.map((p) => html`<${Entry} p=${p} key=${p.id} />`)}`;
    }}</${Data}>`;
}
