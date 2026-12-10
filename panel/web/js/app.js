import { html, render, store, t, api, useState, useEffect, Icon, Link, routeListeners, setTheme, currentTheme } from "/static/js/lib.js";
import { Overview } from "/static/js/pages/overview.js";
import { Channels, ChannelDetail } from "/static/js/pages/channels.js";
import { Playbooks, PlaybookDetail } from "/static/js/pages/playbooks.js";
import { Catalog } from "/static/js/pages/catalog.js";
import { History } from "/static/js/pages/history.js";
import { Account } from "/static/js/pages/account.js";
import { Login } from "/static/js/pages/login.js";

// Stage 4 pages (charts, live stream) are loaded when first opened, so they stay out of the first load.
function lazy(src, name) {
  return function LazyPage(props) {
    const [C, setC] = useState(null);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
      import(src).then((m) => {
        setC(() => m[name]);
        // the shell moved focus to a heading that did not exist yet: do it now (not on the very first load)
        if (store.navigated) setTimeout(() => { const h = document.getElementById("page-title"); if (h) h.focus(); }, 0);
      }, () => setFailed(true));
    }, []);
    if (failed) return html`<div class="error-box" role="alert"><p><strong>${t("panel.error.generic")}</strong></p></div>`;
    return C ? html`<${C} ...${props} />` : html`<p class="muted" role="status">${t("panel.loading")}</p>`;
  };
}
const Health = lazy("/static/live/health.js", "Health");
const Usage = lazy("/static/live/usage.js", "Usage");
const Schedule = lazy("/static/live/schedule.js", "Schedule");
const Install = lazy("/static/js/pages/install.js", "Install");

const NAV = [
  ["/", "overview", "layout-dashboard"],
  ["/channels", "channels", "bell"],
  ["/playbooks", "playbooks", "layers"],
  ["/catalog", "catalog", "library"],
  ["/history", "history", "history"],
  ["/health", "health", "server"],
  ["/usage", "usage", "monitor"],
  ["/schedule", "schedule", "calendar-clock"],
];

function matchRoute(path) {
  let m;
  if (path === "/") return { page: "overview", Page: Overview };
  if (path === "/channels") return { page: "channels", Page: Channels };
  if ((m = /^\/channels\/([a-z0-9-]+)$/.exec(path))) return { page: "channels", Page: ChannelDetail, id: m[1] };
  if (path === "/playbooks") return { page: "playbooks", Page: Playbooks };
  if ((m = /^\/playbooks\/([a-z0-9-]+)$/.exec(path))) return { page: "playbooks", Page: PlaybookDetail, id: m[1] };
  if (path === "/catalog") return { page: "catalog", Page: Catalog };
  if ((m = /^\/install\/([a-z0-9-]+)$/.exec(path))) return { page: "catalog", Page: Install, id: m[1] };
  if (path === "/history") return { page: "history", Page: History };
  if (path === "/health") return { page: "health", Page: Health };
  if (path === "/usage") return { page: "usage", Page: Usage };
  if (path === "/schedule") return { page: "schedule", Page: Schedule };
  if (path === "/account") return { page: "account", Page: Account };
  return { page: "", Page: NotFound };
}

function NotFound() {
  return html`<h1 id="page-title" tabindex="-1">${t("panel.error.not_found")}</h1><p><${Link} href="/">${t("panel.nav.overview")}</${Link}></p>`;
}

function Nav({ page, wide }) {
  const items = NAV.map(([href, key, icon]) => html`<li><${Link} href=${href} aria-current=${page === key ? "page" : undefined}>
    <${Icon} name=${icon} /><span>${t("panel.nav." + key)}</span></${Link}></li>`);
  return wide ? html`<nav class="nav-wide" aria-label=${t("panel.nav.label")}><ul>${items}</ul></nav>`
    : html`<nav class="nav-bottom" aria-label=${t("panel.nav.label_bottom")}><ul>${items}</ul></nav>`;
}

function ThemeButton() {
  const [, bump] = useState(0);
  const dark = () => (currentTheme() === "dark") || (currentTheme() === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
  const flip = () => { setTheme(dark() ? "light" : "dark"); bump((n) => n + 1); };
  const d = dark();
  return html`<button type="button" class="btn-icon" aria-pressed=${d ? "true" : "false"} onClick=${flip} title=${t("panel.theme.toggle")}>
    <${Icon} name=${d ? "moon" : "sun"} /><span class="sr-only">${t("panel.theme.dark")}</span></button>`;
}

function Shell() {
  const [path, setPath] = useState(location.pathname);
  useEffect(() => {
    const fn = (p) => setPath(p);
    routeListeners.add(fn);
    const pop = () => setPath(location.pathname);
    addEventListener("popstate", pop);
    return () => { routeListeners.delete(fn); removeEventListener("popstate", pop); };
  }, []);
  const r = matchRoute(path);
  const first = useState({ done: false })[0];
  useEffect(() => {
    // After a route change, move focus to the new page heading so keyboard and screen reader users start there.
    if (!first.done) { first.done = true; return; }
    store.navigated = true;
    const h1 = document.getElementById("page-title");
    if (h1) h1.focus();
    window.scrollTo(0, 0);
  }, [path]);
  useEffect(() => { const cur = document.querySelector('.nav-bottom [aria-current="page"]'); if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: "nearest", inline: "center" }); }, [path]);
  useEffect(() => { document.title = (r.page ? t("panel.nav." + r.page) + " - " : "") + t("panel.title"); }, [path]);
  return html`<a class="skip-link" href="#main" onClick=${(e) => { e.preventDefault(); const m = document.getElementById("main"); m.focus(); }}>${t("panel.skip")}</a>
    <header class="top">
      <${Link} href="/" class="brand"><${Icon} name="radio" /><span>${t("panel.title")}</span></${Link}>
      <${Nav} page=${r.page} wide=${true} />
      <div class="tools">
        <${ThemeButton} />
        <${Link} href="/account" class="btn btn-icon" aria-current=${r.page === "account" ? "page" : undefined} title=${t("panel.nav.account")}>
          <${Icon} name="circle-user" /><span class="sr-only">${t("panel.nav.account")}</span></${Link}>
      </div>
    </header>
    <main id="main" tabindex="-1"><${r.Page} id=${r.id} key=${path} /></main>
    <${Nav} page=${r.page} wide=${false} />
    <div id="live" class="sr-only" role="status" aria-live="polite"></div>`;
}

async function boot() {
  const root = document.getElementById("app");
  let session, msgs;
  try {
    [session, msgs] = await Promise.all([api("/api/session"), api("/api/i18n")]);
  } catch (e) {
    root.textContent = "The panel could not load its first data. Reload the page; if it keeps failing, run `aipb panel status` on the server.";
    return;
  }
  store.messages = msgs.messages;
  store.language = msgs.language.split("-")[0];
  document.documentElement.lang = store.language;
  document.title = t("panel.title");
  store.session = session;
  const path = location.pathname;
  if (!session.authenticated) {
    if (!path.startsWith("/login")) { location.replace("/login"); return; }
    render(html`<${Login} session=${session} />`, root);
    return;
  }
  if (path.startsWith("/login")) { history.replaceState(null, "", "/"); }
  store.csrf = session.csrf;
  store.timezone = session.timezone;
  render(html`<${Shell} />`, root);
}

boot();
