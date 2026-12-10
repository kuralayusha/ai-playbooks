// The user's own widgets (panel-ext/<id>/), each in a sandboxed iframe with an opaque origin (server/extensions.py).
// This page is the only side that can fetch: it holds what the server resolved for the declared sources and hands
// exactly that over by postMessage. Messages are accepted only from the frame's own window.
import { html, t, api, useState, useEffect, useRef, currentTheme } from "/static/js/lib.js";

const NAME = /^[a-z][a-z0-9_]{0,39}$/;

function theme() {
  const v = currentTheme();
  return v === "auto" ? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light") : v;
}

function Frame({ pid, ext }) {
  const ref = useRef(null);
  const [data, setData] = useState(null);
  const [gone, setGone] = useState(false);
  const loads = useRef(0);
  useEffect(() => { api(`/api/playbooks/${pid}/ext/${ext.id}`).then((d) => setData(d.data), () => setGone(true)); }, [pid, ext.id]);
  useEffect(() => {
    const el = ref.current;
    if (!data || !el) return undefined;
    const post = (msg) => { if (el.contentWindow) el.contentWindow.postMessage(msg, "*"); };
    const onMessage = (e) => {
      if (e.source !== el.contentWindow || e.origin !== "null" || !e.data || typeof e.data !== "object") return;
      const m = e.data;
      if (m.type === "aipb:ready") post({ type: "aipb:data", data, theme: theme(), lang: document.documentElement.lang });
      else if (m.type === "aipb:get" && typeof m.name === "string" && NAME.test(m.name)) {
        post(Object.prototype.hasOwnProperty.call(data, m.name) ? { type: "aipb:reply", name: m.name, value: data[m.name] }
          : { type: "aipb:reply", name: m.name, error: "undeclared source" });
      } else if (m.type === "aipb:height" && typeof m.height === "number" && isFinite(m.height)) {
        el.setAttribute("height", String(Math.max(80, Math.min(800, Math.round(m.height)))));
      }
    };
    addEventListener("message", onMessage);
    const watch = new MutationObserver(() => post({ type: "aipb:theme", theme: theme() }));
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    el.src = `/ext/${ext.id}/frame`;
    return () => { removeEventListener("message", onMessage); watch.disconnect(); };
  }, [data]);
  // A widget that navigates its own frame gets nothing more: the frame is removed.
  const loaded = () => { if (ref.current && ref.current.getAttribute("src")) { loads.current += 1; if (loads.current > 1) setGone(true); } };
  if (gone) return html`<div class="empty">${t("panel.w.ext_stopped")}</div>`;
  return html`<iframe ref=${ref} class="ext-frame" sandbox="allow-scripts" referrerpolicy="no-referrer" title=${t("panel.w.ext_title", { title: ext.title })}
    height=${ext.height} onLoad=${loaded}></iframe>`;
}

export function Extensions({ pid, list }) {
  return html`<div class="widgets">${list.map((x) => html`<div class="card widget span2" key=${x.id} data-ext=${x.id}>
    <h2 id=${"ext-" + x.id}>${x.title} <span class="tag">${t("panel.w.custom")}</span></h2>
    ${x.problem ? html`<div class="empty">${t("panel.w.ext_broken", { id: x.id, problem: x.problem })}</div>`
      : html`<p class="muted small">${t("panel.w.ext_sources", { list: x.sources.join(", ") || "-" })}</p><${Frame} pid=${pid} ext=${x} />`}
  </div>`)}</div>`;
}
