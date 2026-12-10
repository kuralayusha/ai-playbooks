// Stage 3 controls: the one way the browser changes anything is POST /api/actions/<name> with fixed parameters.
// Nothing here builds a command; the server only accepts the names it registered (panel/server/actions.py).
import { html, t, api, store, useState, useEffect, useRef, Icon, ApiError, Badge, Empty, CommandHint } from "/static/js/lib.js";

export function announce(text) {
  const live = document.getElementById("live");
  if (live) { live.textContent = ""; setTimeout(() => { live.textContent = text; }, 50); }
}

export function runAction(name, params, password) {
  const body = { params: params || {} };
  if (password !== undefined) body.password = password;
  return api("/api/actions/" + name, { method: "POST", body });
}

// Plain-language text for a refusal. `x` is the ApiError from `api()`.
export function errorText(x) {
  const b = (x && x.body) || {};
  const code = b.error || (x && x.status === 0 ? "network" : "generic");
  const key = "panel.ctl.err." + code;
  if (store.messages[key] === undefined) return t("panel.error.generic");
  return t(key, { n: b.retry_after, detail: b.detail || "", users: (b.users || []).join(", ") });
}

// --- the password again, for critical actions (DESIGN.md 26.4) ---------------------------------------------------

export function useReauth() {
  const [ask, setAsk] = useState(null); // { what, resolve }
  const request = (what) => new Promise((resolve) => setAsk({ what, resolve }));
  const done = (pw) => { const a = ask; setAsk(null); if (a) a.resolve(pw); };
  return { request, dialog: ask ? html`<${ReauthDialog} what=${ask.what} onDone=${done} />` : null };
}

function ReauthDialog({ what, onDone }) {
  const dlg = useRef(null);
  const input = useRef(null);
  const opener = useRef(document.activeElement);
  useEffect(() => {
    const d = dlg.current;
    if (d && !d.open) d.showModal();
    if (input.current) input.current.focus();
    return () => {
      // The dialog is still in the top layer while this runs: close it, then give focus back once it is gone.
      try { if (d && d.open) d.close(); } catch (e) { /* already closed */ }
      setTimeout(() => { try { if (opener.current && opener.current.focus && document.contains(opener.current)) opener.current.focus(); } catch (e) { /* gone */ } }, 0);
    };
  }, []);
  const submit = (e) => { e.preventDefault(); onDone(input.current.value || ""); };
  return html`<dialog ref=${dlg} class="reauth" aria-labelledby="reauth-title" onCancel=${(e) => { e.preventDefault(); onDone(null); }}>
    <form onSubmit=${submit}>
      <h2 id="reauth-title">${t("panel.ctl.reauth.title")}</h2>
      <p>${t("panel.ctl.reauth.body", { what })}</p>
      <div class="field"><label for="reauth-pw">${t("panel.ctl.reauth.password")}</label>
        <input id="reauth-pw" ref=${input} type="password" autocomplete="current-password" required /></div>
      <div class="row"><button type="submit" class="btn-primary">${t("panel.ctl.reauth.confirm")}</button>
        <button type="button" onClick=${() => onDone(null)}>${t("panel.ctl.reauth.cancel")}</button></div>
    </form></dialog>`;
}

// --- a small result line with an optional "Undo" ------------------------------------------------------------------

export function useResult() {
  const [r, set] = useState(null); // { ok, text, undo, warnings }
  return [r, set];
}

export function ResultNote({ r, onUndo, busy }) {
  if (!r) return null;
  return html`<div class=${r.ok ? "note" : "field-error"} role=${r.ok ? "status" : "alert"}>
    <span class="break">${r.text}</span>
    ${r.warnings && r.warnings.length > 0 && html`<ul class="plain">${r.warnings.map((w) => html`<li class="row"><${Badge} state="warn" /><span class="break">${w}</span></li>`)}</ul>`}
    ${r.ok && r.undo && onUndo && html` <button type="button" disabled=${busy} onClick=${() => onUndo(r.undo)}><${Icon} name="history" />${t("panel.ctl.undo")}</button>`}</div>`;
}

// --- pause and resume (free: no password) ----------------------------------------------------------------------------

export function PauseControl({ p, onChange, compact }) {
  const [busy, setBusy] = useState(false);
  const [r, setR] = useResult();
  const go = async (name, params) => {
    setBusy(true);
    try {
      const d = await runAction(name, params || { id: p.id });
      const text = t(d.paused ? "panel.ctl.paused_done" : "panel.ctl.resumed_done", { name: p.name });
      setR({ ok: true, text, undo: d.undo });
      announce(text);
    } catch (x) {
      setR({ ok: false, text: errorText(x) });
    }
    setBusy(false);
    if (onChange) onChange();
  };
  const undo = async (u) => {
    setBusy(true);
    try { await runAction(u.action, u.params); setR({ ok: true, text: t("panel.ctl.undone") }); announce(t("panel.ctl.undone")); }
    catch (x) { setR({ ok: false, text: errorText(x) }); }
    setBusy(false);
    if (onChange) onChange();
  };
  const label = p.paused ? t("panel.ctl.resume") : t("panel.ctl.pause");
  const aria = compact ? t(p.paused ? "panel.ctl.resume_named" : "panel.ctl.pause_named", { name: p.name }) : undefined;
  return html`<div class="pause-ctl"><button type="button" disabled=${busy} aria-label=${aria} onClick=${() => go(p.paused ? "playbook.resume" : "playbook.pause")}>
      <${Icon} name=${p.paused ? "check" : "pause"} />${label}</button>
    ${!compact && html`<${ResultNote} r=${r} onUndo=${undo} busy=${busy} />`}</div>`;
}

// --- removing is never done from the panel -----------------------------------------------------------------------------

export function RemoveHint({ id }) {
  return html`<section class="section" aria-labelledby="pb-rm"><h2 id="pb-rm">${t("panel.ctl.remove_title")}</h2>
    <p class="muted">${t("panel.ctl.remove_hint")}</p><p><${CommandHint}>${"aipb uninstall " + id}</${CommandHint}></p></section>`;
}

// --- where notifications go (delivery.route_set) ------------------------------------------------------------------------

export function RouteEditor({ p, channels, onChange }) {
  const cur = p.route || { mode: "ask", channels: [], kind: p.delivery_kind || "alert" };
  const have = channels.filter((c) => c.configured);
  const [mode, setMode] = useState(cur.mode);
  const [chosen, setChosen] = useState(cur.channels);
  const [busy, setBusy] = useState(false);
  const [r, setR] = useResult();
  useEffect(() => { setMode(cur.mode); setChosen(cur.channels); }, [JSON.stringify(p.route)]);
  const toggle = (id) => setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.concat([id])));
  const save = async (params, wording) => {
    setBusy(true);
    try {
      const d = await runAction("route.set", params);
      setR({ ok: true, text: t(wording || "panel.ctl.route.saved"), warnings: d.warnings, undo: d.undo });
      announce(t(wording || "panel.ctl.route.saved"));
    } catch (x) { setR({ ok: false, text: errorText(x) }); }
    setBusy(false);
    if (onChange) onChange();
  };
  const submit = (e) => {
    e.preventDefault();
    const params = { id: p.id, mode };
    if (mode === "on") params.channels = chosen;
    save(params);
  };
  const undo = async (u) => {
    setBusy(true);
    try { await runAction(u.action, u.params); setR({ ok: true, text: t("panel.ctl.undone") }); setMode(u.params.mode); setChosen(u.params.channels || []); }
    catch (x) { setR({ ok: false, text: errorText(x) }); }
    setBusy(false);
    if (onChange) onChange();
  };
  const needChannel = mode === "on" && chosen.length === 0;
  return html`<section class="section" aria-labelledby="pb-route"><h2 id="pb-route">${t("panel.ctl.route.title")}</h2>
    <form onSubmit=${submit}>
      <fieldset><legend>${t("panel.ctl.route.legend")}</legend>
        ${["on", "ask", "off"].map((m) => html`<label class="choice"><input type="radio" name=${"route-" + p.id} value=${m} checked=${mode === m} onChange=${() => setMode(m)} />${t("panel.ctl.route." + m)}</label>`)}
        ${mode === "off" && (p.delivery_kind || "alert") === "alert" && html`<p class="note">${t("panel.ctl.route.off_warn")}</p>`}
      </fieldset>
      ${mode === "on" && html`<fieldset><legend>${t("panel.ctl.route.channels")}</legend>
        ${have.length === 0 ? html`<p class="muted">${t("panel.ctl.route.none_configured")} <${CommandHint}>aipb channel add telegram</${CommandHint}></p>`
          : have.map((c) => html`<label class="choice"><input type="checkbox" checked=${chosen.includes(c.id)} onChange=${() => toggle(c.id)} />${c.name}</label>`)}
        ${needChannel && have.length > 0 && html`<p class="muted small">${t("panel.ctl.route.need_one")}</p>`}</fieldset>`}
      <button type="submit" class="btn-primary" disabled=${busy || needChannel}>${t("panel.ctl.route.save")}</button>
    </form>
    <${ResultNote} r=${r} onUndo=${undo} busy=${busy} /></section>`;
}

// --- channel: test message and removal ----------------------------------------------------------------------------------

export function ChannelControls({ c, onChange }) {
  const [busy, setBusy] = useState(false);
  const [r, setR] = useResult();
  const [confirm, setConfirm] = useState(false);
  const reauth = useReauth();
  const removeBtn = useRef(null);
  const users = c.used_by.routes.concat(c.used_by.bundles);
  const test = async () => {
    setBusy(true);
    try { await runAction("channel.test", { id: c.id }); const text = t("panel.ctl.ch.test_sent", { name: c.name }); setR({ ok: true, text }); announce(text); }
    catch (x) { setR({ ok: false, text: errorText(x) }); }
    setBusy(false);
    if (onChange) onChange();
  };
  const remove = async () => {
    const pw = await reauth.request(t("panel.ctl.ch.remove_what", { name: c.name }));
    if (pw === null) return;
    setBusy(true);
    try {
      await runAction("channel.remove", users.length ? { id: c.id, detach: true } : { id: c.id }, pw);
      const text = t("panel.ctl.ch.removed", { name: c.name });
      setConfirm(false); setR({ ok: true, text }); announce(text);
    } catch (x) { setR({ ok: false, text: errorText(x) }); }
    setBusy(false);
    if (onChange) onChange();
  };
  if (!c.configured) return null;
  return html`<section class="section" aria-labelledby="ch-test"><h2 id="ch-test">${t("panel.channel.test_title")}</h2>
      <p>${t("panel.ctl.ch.test_text")}</p>
      <button type="button" disabled=${busy} onClick=${test}><${Icon} name="send" />${t("panel.ctl.ch.test")}</button>
      <${ResultNote} r=${r} />
    </section>
    <section class="section" aria-labelledby="ch-rm"><h2 id="ch-rm">${t("panel.ctl.ch.remove_title")}</h2>
      ${!confirm ? html`<button type="button" ref=${removeBtn} onClick=${() => setConfirm(true)}>${t("panel.ctl.ch.remove")}</button>`
        : html`<div class="note"><p>${users.length ? t("panel.ctl.ch.impact", { n: users.length, users: users.join(", ") }) : t("panel.ctl.ch.impact_none")}</p>
          <p class="muted small">${t("panel.ctl.ch.impact_note")}</p>
          <div class="row"><button type="button" class="btn-primary" disabled=${busy} onClick=${remove}><${Icon} name="lock" />${t("panel.ctl.ch.remove_confirm", { name: c.name })}</button>
          <button type="button" onClick=${() => setConfirm(false)}>${t("panel.ctl.reauth.cancel")}</button></div></div>`}
      ${reauth.dialog}</section>`;
}
