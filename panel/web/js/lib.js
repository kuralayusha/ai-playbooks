// Shared helpers and small components. Every value that came from the server is rendered as a text node by Preact,
// never parsed as markup: the panel has no code path that turns a string into HTML (tests/test_security.py checks).
import { h, render, Fragment } from "/static/vendor/preact.js";
import { useState, useEffect, useRef, useCallback } from "/static/vendor/hooks.js";
import htm from "/static/vendor/htm.js";

export const html = htm.bind(h);
export { h, render, Fragment, useState, useEffect, useRef, useCallback };

export const store = { messages: {}, language: "en", timezone: "", session: null, csrf: "" };

export function t(key, vars) {
  let s = store.messages[key];
  if (s === undefined) s = key;
  if (vars) s = s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
  return s;
}

// --- talking to the server ---------------------------------------------------------------------

export class ApiError extends Error {
  constructor(status, body) { super(body && body.error ? body.error : "http_" + status); this.status = status; this.body = body || {}; }
}

export async function api(path, opts) {
  const o = Object.assign({ method: "GET" }, opts || {});
  const headers = { Accept: "application/json" };
  if (o.method !== "GET") {
    headers["Content-Type"] = "application/json";
    headers["X-CSRF-Token"] = store.csrf;
  }
  let res;
  try {
    res = await fetch(path, { method: o.method, headers, credentials: "same-origin", body: o.body === undefined ? undefined : JSON.stringify(o.body) });
  } catch (e) {
    throw new ApiError(0, { error: "network" });
  }
  let body = null;
  try { body = await res.json(); } catch (e) { /* empty or not JSON */ }
  if (res.status === 401 && !location.pathname.startsWith("/login")) { location.replace("/login"); }
  if (!res.ok) throw new ApiError(res.status, body);
  return body;
}

export function useData(path, deps) {
  const [state, set] = useState({ data: null, error: null, loading: true });
  const gen = useRef(0);
  const load = useCallback(() => {
    const mine = ++gen.current;
    api(path).then((data) => { if (mine === gen.current) set({ data, error: null, loading: false }); },
      (error) => { if (mine === gen.current) set({ data: null, error, loading: false }); });
  }, [path]);
  useEffect(() => { set((s) => ({ data: s.data, error: null, loading: true })); load(); }, [path].concat(deps || []));
  return Object.assign({ reload: load }, state);
}

// --- formatting --------------------------------------------------------------------------------

function parse(iso) {
  if (!iso) return null;
  const d = new Date(typeof iso === "number" ? iso * 1000 : iso);
  return isNaN(d) ? null : d;
}

export function fmtTime(iso, opts) {
  const d = parse(iso);
  if (!d) return "";
  const o = Object.assign({ dateStyle: "medium", timeStyle: "short" }, opts || {});
  if (store.timezone) o.timeZone = store.timezone;
  try { return new Intl.DateTimeFormat(store.language, o).format(d); } catch (e) { return d.toISOString(); }
}

export function relTime(iso) {
  const d = parse(iso);
  if (!d) return "";
  const secs = Math.round((d.getTime() - Date.now()) / 1000);
  const units = [["day", 86400], ["hour", 3600], ["minute", 60]];
  let rtf;
  try { rtf = new Intl.RelativeTimeFormat(store.language, { numeric: "auto" }); } catch (e) { return fmtTime(iso); }
  for (const [u, n] of units) if (Math.abs(secs) >= n) return rtf.format(Math.round(secs / n), u);
  return rtf.format(secs, "second");
}

export function fmtNum(n) {
  if (typeof n !== "number") return String(n === undefined || n === null ? "" : n);
  try { return new Intl.NumberFormat(store.language).format(n); } catch (e) { return String(n); }
}

export function fmtBytes(n) {
  if (typeof n !== "number") return "";
  if (n < 1024) return fmtNum(n) + " B";
  if (n < 1048576) return fmtNum(Math.round(n / 102.4) / 10) + " KB";
  return fmtNum(Math.round(n / 104857.6) / 10) + " MB";
}

// A few common cron shapes in plain words; anything else is shown as the raw expression.
export function describeCron(cron) {
  if (!cron) return "";
  const p = cron.trim().split(/\s+/);
  if (p.length !== 5) return "";
  const [mi, hr, dom, mon, dow] = p;
  const pad = (x) => String(x).padStart(2, "0");
  if (cron.trim() === "* * * * *") return t("panel.cron.every_minute");
  let m = /^\*\/(\d+)$/.exec(mi);
  if (m && hr === "*" && dom === "*" && mon === "*" && dow === "*") return t("panel.cron.every_n_min", { n: m[1] });
  if (/^\d+$/.test(mi) && /^\d+$/.test(hr) && dom === "*" && mon === "*") {
    const at = pad(hr) + ":" + pad(mi);
    if (dow === "*") return t("panel.cron.daily_at", { time: at });
    if (dow === "1-5") return t("panel.cron.weekdays_at", { time: at });
    return t("panel.cron.on_days_at", { days: dow, time: at });
  }
  if (/^\d+$/.test(mi) && hr === "*" && dom === "*" && mon === "*" && dow === "*") return t("panel.cron.hourly_at", { min: pad(mi) });
  return "";
}

// --- components --------------------------------------------------------------------------------

export function Icon({ name }) {
  return html`<svg class="icon" aria-hidden="true" focusable="false"><use href=${"/static/sprite.svg#i-" + name}></use></svg>`;
}

const STATE_ICON = { ok: "circle-check", paused: "circle-pause", warn: "triangle-alert", problem: "octagon-alert", unknown: "circle-help" };

export function Badge({ state, label }) {
  const s = STATE_ICON[state] ? state : "unknown";
  return html`<span class=${"badge st-" + s}><${Icon} name=${STATE_ICON[s]} /><span>${label || t("panel.state." + s)}</span></span>`;
}

export function Time({ value }) {
  if (!value) return html`<span class="muted">${t("panel.never")}</span>`;
  const d = parse(value);
  if (!d) return html`<span>${String(value)}</span>`;
  return html`<time datetime=${d.toISOString()} title=${fmtTime(value, { dateStyle: "full", timeStyle: "long" })}>${relTime(value)}</time>`;
}

export function Loading() { return html`<p class="muted" role="status">${t("panel.loading")}</p>`; }

export function ErrorBox({ error, retry }) {
  const key = error && error.status === 404 ? "panel.error.not_found" : "panel.error.generic";
  return html`<div class="error-box" role="alert"><p><strong>${t(key)}</strong></p>
    ${retry && html`<button type="button" onClick=${retry}><${Icon} name="refresh-cw" />${t("panel.retry")}</button>`}</div>`;
}

export function Empty({ children }) { return html`<div class="empty">${children}</div>`; }

export function Data({ res, children }) {
  if (res.loading && !res.data) return html`<${Loading} />`;
  if (res.error) return html`<${ErrorBox} error=${res.error} retry=${res.reload} />`;
  return children(res.data);
}

// A real table that turns into cards on small screens. cols: [{key, label, num, render(row)}]
export function Table({ caption, cols, rows, rowKey }) {
  return html`<div class="table-wrap"><table class="rt" role="table">
    <caption>${caption}</caption>
    <thead role="rowgroup"><tr role="row">${cols.map((c) => html`<th scope="col" role="columnheader" class=${c.num ? "num" : ""}>${c.label}</th>`)}</tr></thead>
    <tbody role="rowgroup">${rows.map((r, i) => html`<tr role="row" key=${rowKey ? rowKey(r, i) : i}>
      ${cols.map((c) => html`<td role="cell" data-label=${c.label} class=${c.num ? "num" : ""}>${c.render ? c.render(r) : String(r[c.key] === undefined ? "" : r[c.key])}</td>`)}</tr>`)}</tbody>
  </table></div>`;
}

export function Pager({ offset, limit, hasMore, onPage }) {
  if (!offset && !hasMore) return null;
  return html`<nav class="pager" aria-label=${t("panel.pager.label")}>
    <button type="button" disabled=${!offset} onClick=${() => onPage(Math.max(0, offset - limit))}><${Icon} name="chevron-left" />${t("panel.pager.newer")}</button>
    <span class="muted small">${t("panel.pager.range", { from: offset + 1, to: offset + limit })}</span>
    <button type="button" disabled=${!hasMore} onClick=${() => onPage(offset + limit)}>${t("panel.pager.older")}<${Icon} name="chevron-right" /></button>
  </nav>`;
}

// SPA links: keep the page, move focus to the new heading (see app.js).
export function Link({ href, children, class: cls, ...rest }) {
  const go = (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    navigate(href);
  };
  return html`<a href=${href} class=${cls} onClick=${go} ...${rest}>${children}</a>`;
}

export const routeListeners = new Set();
export function navigate(href, replace) {
  if (replace) history.replaceState(null, "", href); else history.pushState(null, "", href);
  routeListeners.forEach((fn) => fn(location.pathname));
}

export function PageHead({ title, crumbs, actions, id }) {
  return html`<div>${crumbs && html`<nav class="crumbs" aria-label=${t("panel.crumbs")}>${crumbs}</nav>`}
    <div class="page-head"><h1 id=${id || "page-title"} tabindex="-1">${title}</h1>${actions && html`<div class="actions">${actions}</div>`}</div></div>`;
}

export function CommandHint({ children }) { return html`<code>${children}</code>`; }

// Playbook and run status in one vocabulary: ok | paused | warn | problem | unknown
export function playbookState(p) {
  if (p.paused) return "paused";
  if (p.open_incidents > 0) return "problem";
  const s = p.summary;
  if (s && s.status === "problem") return "problem";
  if (p.last_rc !== null && p.last_rc !== undefined && p.last_rc !== 0) return "warn";
  if (s && s.status === "warn") return "warn";
  if (s && s.stale) return "unknown";
  if (!p.last_run && !s) return "unknown";
  return "ok";
}

export function resultState(r) {
  return { ok: "ok", resumed: "ok", failed: "problem", timeout: "problem", held: "paused", paused: "paused", skipped: "paused", off: "unknown" }[r] || "unknown";
}

export function eventSummary(e) {
  if (e.kind === "notification") return e.title || "";
  if (e.kind === "run") return [e.summary, e.rc !== undefined ? "rc " + e.rc : ""].filter(Boolean).join(" · ");
  if (e.kind === "incident") return [e.action, e.title].filter(Boolean).join(": ");
  if (e.kind === "ai") return [e.ok ? t("panel.result.ok") : t("panel.result.failed"), e.duration !== undefined ? e.duration + " s" : "", e.reason].filter(Boolean).join(" · ");
  if (e.kind === "text") return (e.text || "").split("\n")[0].slice(0, 200);
  return "";
}

export function eventResult(e) {
  if (e.kind === "notification") return e.result || "";
  if (e.kind === "run") return e.status || "";
  if (e.kind === "ai") return e.ok ? "ok" : "failed";
  return "";
}

export function resultLabel(r) {
  const key = "panel.result." + r;
  return store.messages[key] !== undefined ? t(key) : r;
}

export function setTheme(v) {
  try { if (v === "auto") localStorage.removeItem("aipb-theme"); else localStorage.setItem("aipb-theme", v); } catch (e) { /* storage blocked */ }
  if (v === "light" || v === "dark") document.documentElement.setAttribute("data-theme", v); else document.documentElement.removeAttribute("data-theme");
}

export function currentTheme() {
  const a = document.documentElement.getAttribute("data-theme");
  return a === "light" || a === "dark" ? a : "auto";
}
