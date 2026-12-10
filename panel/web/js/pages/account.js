import { AuditLog } from "/static/js/audit.js";
import { html, t, api, store, useData, useState, useRef, useEffect, Data, PageHead, Badge, Icon, Table, Time, setTheme, currentTheme, ApiError } from "/static/js/lib.js";

function announce(text) {
  const live = document.getElementById("live");
  if (live) { live.textContent = ""; setTimeout(() => { live.textContent = text; }, 50); }
}

function PasswordForm() {
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const errRef = useRef(null);
  const form = useRef(null);
  useEffect(() => { if (err && errRef.current) errRef.current.focus(); }, [err]);
  const submit = async (e) => {
    e.preventDefault();
    const f = new FormData(form.current);
    const cur = f.get("current"), pw = f.get("password"), again = f.get("again");
    if (pw !== again) { setErr({ field: "again", text: t("panel.account.pw_mismatch") }); return; }
    setBusy(true);
    try {
      await api("/api/auth/password", { method: "POST", body: { current: cur, password: pw } });
      setErr(null); form.current.reset(); announce(t("panel.account.pw_changed"));
      const s = await api("/api/session"); store.csrf = s.csrf;
      setErr({ ok: true, text: t("panel.account.pw_changed") });
    } catch (x) {
      const key = x instanceof ApiError && x.status === 403 ? "panel.account.pw_wrong_current" : x.body && x.body.message_key ? x.body.message_key : x.status === 429 ? "panel.auth.wait" : "panel.error.generic";
      setErr({ field: x.status === 403 ? "current" : "password", text: t(key, { n: x.body && x.body.retry_after }) });
    }
    setBusy(false);
  };
  return html`<form ref=${form} onSubmit=${submit} noValidate>
    <div class="field"><label for="pw-cur">${t("panel.account.pw_current")}</label><input id="pw-cur" name="current" type="password" autocomplete="current-password" required aria-describedby=${err && err.field === "current" ? "pw-err" : undefined} aria-invalid=${err && err.field === "current" ? "true" : undefined} /></div>
    <div class="field"><label for="pw-new">${t("panel.account.pw_new")}<span class="hint">${t("panel.account.pw_rules")}</span></label><input id="pw-new" name="password" type="password" autocomplete="new-password" required aria-describedby=${err && err.field === "password" ? "pw-err" : undefined} aria-invalid=${err && err.field === "password" ? "true" : undefined} /></div>
    <div class="field"><label for="pw-again">${t("panel.account.pw_again")}</label><input id="pw-again" name="again" type="password" autocomplete="new-password" required aria-describedby=${err && err.field === "again" ? "pw-err" : undefined} aria-invalid=${err && err.field === "again" ? "true" : undefined} /></div>
    ${err && html`<div class=${err.ok ? "note" : "field-error"} id="pw-err" tabindex="-1" ref=${errRef} role=${err.ok ? "status" : "alert"}>${err.text}</div>`}
    <button type="submit" class="btn-primary" disabled=${busy}>${t("panel.account.pw_save")}</button>
  </form>`;
}

export function Account() {
  const res = useData("/api/sessions");
  const [theme, setT] = useState(currentTheme());
  const pick = (v) => { setTheme(v); setT(v); };
  const revoke = async (id) => { try { await api("/api/sessions/revoke", { method: "POST", body: { id } }); announce(t("panel.account.revoked")); } catch (e) { /* already gone */ } res.reload(); };
  const revokeOthers = async () => { await api("/api/sessions/revoke-others", { method: "POST", body: {} }); announce(t("panel.account.revoked")); res.reload(); };
  const logout = async () => { try { await api("/api/auth/logout", { method: "POST", body: {} }); } catch (e) { /* ignore */ } location.replace("/login"); };
  return html`<${PageHead} title=${t("panel.account.title")} actions=${html`<button type="button" onClick=${logout}><${Icon} name="log-out" />${t("panel.account.logout")}</button>`} />
    <section class="section" aria-labelledby="ac-theme"><fieldset><legend id="ac-theme">${t("panel.account.theme")}</legend>
      ${["auto", "light", "dark"].map((v) => html`<label class="choice"><input type="radio" name="theme" value=${v} checked=${theme === v} onChange=${() => pick(v)} />${t("panel.theme." + v)}</label>`)}</fieldset>
      <p class="muted small">${t("panel.account.language_note")}</p></section>
    <section class="section" aria-labelledby="ac-ses"><h2 id="ac-ses">${t("panel.account.sessions")}</h2>
      <${Data} res=${res}>${(d) => html`<${Table} caption=${t("panel.account.sessions_caption")} rows=${d.sessions} rowKey=${(s) => s.id} cols=${[
        { label: t("panel.col.device"), render: (s) => html`<span class="break">${s.agent || "-"}</span>` },
        { label: t("panel.col.ip"), render: (s) => s.ip },
        { label: t("panel.col.started"), render: (s) => html`<${Time} value=${s.created} />` },
        { label: t("panel.col.last_used"), render: (s) => html`<${Time} value=${s.last_seen} />` },
        { label: t("panel.col.status"), render: (s) => s.current ? html`<${Badge} state="ok" label=${t("panel.account.this_session")} />` : html`<button type="button" onClick=${() => revoke(s.id)}>${t("panel.account.revoke")}</button>` }]} />
        ${d.sessions.length > 1 && html`<button type="button" onClick=${revokeOthers}>${t("panel.account.revoke_others")}</button>`}`}</${Data}></section>
    <section class="section" aria-labelledby="ac-pw"><h2 id="ac-pw">${t("panel.account.password")}</h2><${PasswordForm} /></section>
    <section class="section" aria-labelledby="ac-audit"><h2 id="ac-audit">${t("panel.ctl.audit.title")}</h2><p class="muted small">${t("panel.ctl.audit.intro")}</p><${AuditLog} /></section>
    <section class="section" aria-labelledby="ac-risk"><h2 id="ac-risk">${t("panel.account.risk_title")}</h2><p>${t("panel.account.risk")}</p>
      <p class="muted small">${t("panel.account.version", { v: store.session && store.session.core_version })}</p></section>`;
}
