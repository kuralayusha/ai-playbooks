// Settings form, drawn from the playbook's questions[] (the `settings` of GET /api/playbooks/<id>).
// Plain settings are sent only when changed. Secrets are write-only: the page knows only "set" or "not set", never a value,
// and writing one asks for the password again.
import { html, t, useState, useEffect, useRef, Icon, Table } from "/static/js/lib.js";
import { runAction, errorText, ResultNote, useResult, useReauth, announce } from "/static/js/controls.js";

function fieldError(e) {
  return e ? t("panel.ctl.err." + e) : "";
}

export function SecretRow({ p, s, onChange, scope }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [r, setR] = useResult();
  const reauth = useReauth();
  const input = useRef(null);
  const btn = useRef(null);
  useEffect(() => { if (open && input.current) input.current.focus(); }, [open]);
  const save = async (e) => {
    e.preventDefault();
    const value = input.current.value;
    if (!value) return;
    const pw = await reauth.request(t("panel.ctl.set.secret_what", { key: s.key }));
    if (pw === null) return;
    setBusy(true);
    try {
      await runAction("secret.set", { scope: scope || "playbook", id: p.id, key: s.key, value }, pw);
      input.current.value = "";
      setOpen(false);
      const text = t("panel.ctl.set.secret_saved", { key: s.key });
      setR({ ok: true, text }); announce(text);
    } catch (x) { setR({ ok: false, text: errorText(x) }); }
    setBusy(false);
    if (onChange) onChange();
    if (btn.current) btn.current.focus();
  };
  return html`<li><div class="row"><code>${s.key}</code>
      <span><${Icon} name="lock" /> ${s.set ? t("panel.settings.secret_set") : t("panel.settings.secret_missing")}</span>
      ${!open && html`<button type="button" ref=${btn} onClick=${() => setOpen(true)}>${t(s.set ? "panel.ctl.set.secret_change" : "panel.ctl.set.secret_add")}<span class="sr-only"> ${s.key}</span></button>`}</div>
    ${s.prompt && html`<p class="small muted break">${s.prompt}</p>`}
    ${open && html`<form onSubmit=${save}>
      <div class="field"><label for=${"sec-" + p.id + "-" + s.key}>${t("panel.ctl.set.secret_value")}<span class="hint">${t("panel.ctl.set.secret_hint")}</span></label>
        <input id=${"sec-" + p.id + "-" + s.key} ref=${input} type="password" autocomplete="off" spellcheck="false" required /></div>
      <div class="row"><button type="submit" class="btn-primary" disabled=${busy}><${Icon} name="lock" />${t("panel.ctl.set.secret_save")}</button>
        <button type="button" onClick=${() => setOpen(false)}>${t("panel.ctl.reauth.cancel")}</button></div></form>`}
    <${ResultNote} r=${r} />${reauth.dialog}</li>`;
}

export function SettingsForm({ p, onChange, suffix = "" }) {  // suffix keeps ids unique when a page has two forms
  const plain = p.settings.filter((s) => !s.secret && s.key !== "HISTORY");
  const secrets = p.settings.filter((s) => s.secret);
  const fixed = p.settings.filter((s) => s.key === "HISTORY");
  const initial = {};
  plain.forEach((s) => { initial[s.key] = String(s.value === undefined ? "" : s.value); });
  const [vals, setVals] = useState(initial);
  const [errs, setErrs] = useState({});
  const [busy, setBusy] = useState(false);
  const [r, setR] = useResult();
  const errBox = useRef(null);
  const baseline = useRef(initial);
  // After a save (or a reload) the new values are the baseline.
  useEffect(() => { baseline.current = initial; setVals(initial); }, [JSON.stringify(initial)]);
  const changed = plain.filter((s) => vals[s.key] !== baseline.current[s.key]).map((s) => s.key);
  useEffect(() => { if (Object.keys(errs).length && errBox.current) errBox.current.focus(); }, [errs]);

  const send = async (values, wording) => {
    setBusy(true); setErrs({});
    let ok = false;
    try {
      const d = await runAction("settings.set", { id: p.id, values });
      const text = t(wording || "panel.ctl.set.saved", { n: d.changed.length });
      setR({ ok: true, text, undo: d.undo }); announce(text); ok = true;
    } catch (x) {
      if (x.body && x.body.error === "invalid_settings") { setErrs(x.body.fields || {}); setR(null); }
      else setR({ ok: false, text: errorText(x) });
    }
    setBusy(false);
    if (ok && onChange) onChange();  // a failed save keeps what was typed
  };
  const submit = (e) => {
    e.preventDefault();
    const values = {};
    changed.forEach((k) => { values[k] = vals[k]; });
    if (!changed.length) { setR({ ok: true, text: t("panel.ctl.set.nothing") }); return; }
    send(values);
  };
  const undo = (u) => send(u.params.values, "panel.ctl.set.undone");
  const errKeys = Object.keys(errs);
  return html`<div>
    <form onSubmit=${submit} noValidate>
      <p class="muted small">${t("panel.ctl.set.help")}</p>
      ${errKeys.length > 0 && html`<div class="field-error" role="alert" tabindex="-1" ref=${errBox} id=${"set-err-" + p.id + suffix}>
        <p><strong>${t("panel.ctl.set.fix")}</strong></p><ul class="plain">${errKeys.map((k) => html`<li><code>${k}</code>: ${fieldError(errs[k])}</li>`)}</ul></div>`}
      ${plain.map((s) => {
        const id = `set-${p.id}-${s.key}`;
        const bad = errs[s.key];
        const common = { id, "aria-invalid": bad ? "true" : undefined, "aria-describedby": bad ? "set-err-" + p.id + suffix : undefined };
        return html`<div class="field"><label for=${id}>${s.key}${s.required ? " *" : ""}${s.prompt && html`<span class="hint break">${s.prompt}</span>`}</label>
          ${s.choices ? html`<select ...${common} value=${vals[s.key]} onChange=${(e) => setVals((o) => Object.assign({}, o, { [s.key]: e.target.value }))}>
              ${s.choices.map((c) => html`<option value=${c} selected=${vals[s.key] === c}>${c}</option>`)}</select>`
            : html`<input ...${common} type="text" value=${vals[s.key]} autocomplete="off" spellcheck="false" onInput=${(e) => setVals((o) => Object.assign({}, o, { [s.key]: e.target.value }))} />`}</div>`;
      })}
      ${plain.length === 0 ? html`<p class="muted">${t("panel.ctl.set.none")}</p>` : html`<div class="row"><button type="submit" class="btn-primary" disabled=${busy || !changed.length}>${t("panel.ctl.set.save")}</button>
        ${changed.length > 0 && html`<span class="muted small">${t("panel.ctl.set.pending", { n: changed.length })}</span>`}</div>`}
      <${ResultNote} r=${r} onUndo=${undo} busy=${busy} />
    </form>
    ${fixed.length > 0 && html`<p class="muted small">${t("panel.ctl.set.history_ro")}: <code>${fixed[0].value}</code></p>`}
    ${secrets.length > 0 && html`<h3 id=${"sec-h-" + p.id + suffix}>${t("panel.ctl.set.secrets")}</h3><ul class="plain" aria-labelledby=${"sec-h-" + p.id + suffix}>${secrets.map((s) => html`<${SecretRow} key=${s.key} p=${p} s=${s} onChange=${onChange} />`)}</ul>`}
  </div>`;
}
