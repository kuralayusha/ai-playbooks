import { html, t, api, store, useState, useRef, useEffect, Icon, ApiError } from "/static/js/lib.js";

// Sign in with the password, or with a one-time link from `aipb panel login-link` (then set a password).
export function Login({ session }) {
  const m = /^\/login-link\/([A-Za-z0-9_-]+)$/.exec(location.pathname);
  const token = useRef(m ? m[1] : "");
  const [mode, setMode] = useState(m ? "link" : "password");
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const errRef = useRef(null);
  const form = useRef(null);
  useEffect(() => { if (m) history.replaceState(null, "", "/login"); }, []);  // the token must not stay in the address bar or history
  useEffect(() => { if (err && errRef.current) errRef.current.focus(); }, [err]);
  const fail = (x, field) => {
    const wait = x.body && x.body.retry_after;
    setErr({ field, text: x.status === 429 ? t("panel.auth.wait", { n: wait }) : x.status === 401 && mode === "link" ? t("panel.auth.link_invalid") : x.status === 401 ? t("panel.auth.login_failed") : x.body && x.body.message_key ? t(x.body.message_key) : t("panel.error.generic") });
  };
  const useLink = async () => {
    setBusy(true);
    try {
      const r = await api("/api/auth/link", { method: "POST", body: { token: token.current } });
      token.current = "";
      const s = await api("/api/session");
      store.csrf = s.csrf;
      if (r.setup_needed) { setMode("setup"); setErr(null); } else location.replace("/");
    } catch (x) { fail(x, "token"); }
    setBusy(false);
  };
  const submit = async (e) => {
    e.preventDefault();
    const f = new FormData(form.current);
    setBusy(true);
    try {
      if (mode === "setup") {
        if (f.get("password") !== f.get("again")) { setErr({ field: "again", text: t("panel.account.pw_mismatch") }); setBusy(false); return; }
        await api("/api/auth/password", { method: "POST", body: { password: f.get("password") } });
        location.replace("/");
      } else {
        await api("/api/auth/login", { method: "POST", body: { password: f.get("password") } });
        location.replace("/");
      }
    } catch (x) { fail(x, "password"); }
    setBusy(false);
  };
  const desc = (f) => (err && err.field === f ? "login-err" : undefined);
  return html`<main class="auth" id="main"><div class="card">
    <h1 id="page-title" tabindex="-1"><${Icon} name="lock" /> ${t("panel.title")}</h1>
    ${mode === "link" && html`<p>${t("panel.auth.link_intro")}</p>
      ${err && html`<div class="field-error" id="login-err" role="alert" tabindex="-1" ref=${errRef}>${err.text}</div>`}
      <p><button type="button" class="btn-primary" onClick=${useLink} disabled=${busy}>${t("panel.auth.continue")}</button></p>`}
    ${mode === "password" && html`<form ref=${form} onSubmit=${submit} noValidate>
      <p>${t("panel.auth.intro")}</p>
      ${session.setup_needed && html`<p class="note">${t("panel.auth.no_password")} <code>aipb panel login-link</code></p>`}
      <div class="field"><label for="login-pw">${t("panel.auth.password")}</label>
        <input id="login-pw" name="password" type="password" autocomplete="current-password" required autofocus aria-describedby=${desc("password")} aria-invalid=${err ? "true" : undefined} /></div>
      ${err && html`<div class="field-error" id="login-err" role="alert" tabindex="-1" ref=${errRef}>${err.text}</div>`}
      <button type="submit" class="btn-primary" disabled=${busy}>${t("panel.auth.sign_in")}</button></form>`}
    ${mode === "setup" && html`<form ref=${form} onSubmit=${submit} noValidate>
      <p>${t("panel.auth.setup_intro")}</p>
      <div class="field"><label for="su-pw">${t("panel.account.pw_new")}<span class="hint">${t("panel.account.pw_rules")}</span></label>
        <input id="su-pw" name="password" type="password" autocomplete="new-password" required aria-describedby=${desc("password")} aria-invalid=${err && err.field === "password" ? "true" : undefined} /></div>
      <div class="field"><label for="su-again">${t("panel.account.pw_again")}</label>
        <input id="su-again" name="again" type="password" autocomplete="new-password" required aria-describedby=${desc("again")} aria-invalid=${err && err.field === "again" ? "true" : undefined} /></div>
      ${err && html`<div class="field-error" id="login-err" role="alert" tabindex="-1" ref=${errRef}>${err.text}</div>`}
      <button type="submit" class="btn-primary" disabled=${busy}>${t("panel.auth.set_password")}</button></form>`}
  </div></main>`;
}
