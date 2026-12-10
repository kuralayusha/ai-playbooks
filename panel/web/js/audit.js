// The change log: what was changed from the panel (and who signed in), newest first. Values are masked on the server;
// a secret is never in it, only the fact that one was written.
import { html, t, store, useData, useState, Data, Empty, Table, Pager, Badge, Time } from "/static/js/lib.js";

function actionLabel(e) {
  const key = "panel.ctl.act." + e.action;
  return store.messages[key] !== undefined ? t(key) : e.action;
}

function resultCell(e) {
  if (e.kind === "auth") return e.result ? html`<span class="break">${e.result}</span>` : "";
  if (e.ok) return html`<${Badge} state="ok" label=${t("panel.ctl.audit.done")} />`;
  const key = "panel.ctl.err." + e.result;
  return html`<${Badge} state="warn" label=${store.messages[key] !== undefined ? t(key, { n: "", detail: "", users: "" }) : t("panel.ctl.audit.refused")} />`;
}

function changesCell(e) {
  if (!e.changes.length) return html`<span class="muted">-</span>`;
  return html`<ul class="plain">${e.changes.map((c) => html`<li class="break"><code>${c.what}</code>: ${c.before ? html`<span>${c.before}</span> → ` : ""}<span>${c.after}</span></li>`)}</ul>`;
}

export function AuditLog({ refresh }) {
  const [offset, setOffset] = useState(0);
  const res = useData("/api/audit?limit=15&offset=" + offset, [refresh]);
  return html`<${Data} res=${res}>${(d) => d.entries.length === 0 ? html`<${Empty}>${t("panel.ctl.audit.empty")}</${Empty}>` : html`
    <${Table} caption=${t("panel.ctl.audit.caption")} rows=${d.entries} rowKey=${(e, i) => e.ts + ":" + i} cols=${[
      { label: t("panel.col.time"), render: (e) => html`<${Time} value=${e.ts} />` },
      { label: t("panel.ctl.audit.action"), render: (e) => html`<span>${actionLabel(e)}${e.critical ? html` <span class="tag">${t("panel.ctl.audit.critical")}</span>` : ""}</span>` },
      { label: t("panel.ctl.audit.target"), render: (e) => html`<span class="break">${e.target}</span>` },
      { label: t("panel.ctl.audit.changes"), render: changesCell },
      { label: t("panel.col.ip"), render: (e) => html`<span>${e.ip}${e.mine ? html` <span class="tag">${t("panel.account.this_session")}</span>` : ""}</span>` },
      { label: t("panel.col.result"), render: resultCell }]} />
    <${Pager} offset=${d.offset} limit=${d.limit} hasMore=${d.has_more} onPage=${setOffset} />`}</${Data}>`;
}
