// Installing from the panel (DESIGN.md 26.9). Layer A: a form, a dry-run preview, then the named action `install.form`
// (password again). Layer B: a copy-ready request for the user's own assistant. Secrets are never typed on this page.
import { html, t, api, store, useData, useState, useEffect, useRef, Data, PageHead, Icon, Link, Badge } from "/static/js/lib.js";
import { runAction, errorText, ResultNote, useResult, useReauth, announce } from "/static/js/controls.js";

function CopyBox({ id, label, text }) {
  const box = useRef(null);
  const [said, setSaid] = useState("");
  const copy = async () => {
    let msg = "panel.install.copied";
    try { await navigator.clipboard.writeText(text); }
    catch (e) { if (box.current) { box.current.focus(); box.current.select(); } msg = "panel.install.copy_by_hand"; }
    setSaid(t(msg)); announce(t(msg));
  };
  return html`<div class="field"><label for=${id}>${label}</label>
    <textarea id=${id} class="prompt-text" ref=${box} readonly rows="12" spellcheck="false" value=${text}></textarea>
    <div class="row"><button type="button" onClick=${copy}><${Icon} name="copy" />${t("panel.install.copy")}</button>
      <span class="muted small">${said}</span></div></div>`;
}

function initial(spec) {
  const v = {};
  spec.questions.forEach((q) => { v[q.key] = String(q.default === undefined || q.default === null ? "" : q.default); });
  v.HISTORY = spec.history_default;
  return v;
}

// Only what the user chose: values that differ from the playbook's own default.
function chosenAnswers(spec, vals) {
  const base = initial(spec);
  const out = {};
  Object.keys(vals).forEach((k) => { if (vals[k] !== base[k]) out[k] = vals[k]; });
  return out;
}

function Field({ spec, q, vals, set, errs, form }) {
  const id = "in-" + q.key;
  const bad = errs[q.key];
  const common = { id, "aria-invalid": bad ? "true" : undefined, "aria-describedby": bad ? "in-errors" : undefined };
  return html`<div class="field"><label for=${id}>${q.key}${q.required && form ? " *" : ""}${q.prompt && html`<span class="hint break">${q.prompt}</span>`}</label>
    ${q.choices ? html`<select ...${common} value=${vals[q.key]} onChange=${(e) => set(q.key, e.target.value)}>
        ${(q.choices.includes(vals[q.key]) ? q.choices : [vals[q.key]].concat(q.choices)).map((c) => html`<option value=${c} selected=${vals[q.key] === c}>${c || t("panel.install.default_choice")}</option>`)}</select>`
      : html`<input ...${common} type="text" value=${vals[q.key]} autocomplete="off" spellcheck="false" onInput=${(e) => set(q.key, e.target.value)} />`}</div>`;
}

function Channels({ spec, picked, setPicked }) {
  if (!spec.delivery) return null;
  const toggle = (id) => setPicked(picked.includes(id) ? picked.filter((x) => x !== id) : picked.concat([id]));
  return html`<fieldset><legend>${t("panel.install.channels")}</legend>
    ${spec.channels.length === 0 ? html`<p class="muted">${t("panel.ctl.route.none_configured")} <code>aipb channel add telegram</code></p>`
      : spec.channels.map((c) => html`<label class="choice"><input type="checkbox" checked=${picked.includes(c.id)} onChange=${() => toggle(c.id)} />${c.name}</label>`)}</fieldset>`;
}

function List({ items }) {
  return html`<ul>${items.map((x) => html`<li class="break">${x}</li>`)}</ul>`;
}

function Preview({ plan }) {
  const d = plan.data;
  return html`<dl class="kv">
    <dt>${t("panel.install.p.schedule")}</dt><dd>${plan.cron_line ? html`<code class="break">${plan.cron_line}</code>` : t("panel.install.p.no_schedule")}</dd>
    ${plan.core_jobs.length > 0 && html`<dt>${t("panel.install.p.core_jobs")}</dt><dd>${plan.core_jobs.map((j) => html`<code class="break">${j}</code>`)}</dd>`}
    <dt>${t("panel.install.p.files")}</dt><dd><ul>${plan.files.map((f) => html`<li class="break"><code>${f.path}</code> ${t("panel.install.file." + f.what, { n: f.count })}</li>`)}</ul></dd>
    <dt>${t("panel.install.p.network")}</dt><dd>${plan.network.length ? html`<${List} items=${plan.network} />` : t("panel.catalog.none")}</dd>
    ${plan.ai && html`<dt>${t("panel.install.p.ai")}</dt><dd class="break">${[plan.ai.when, plan.ai.sends].filter(Boolean).join(" · ")}</dd>`}
    <dt>${t("panel.install.p.data")}</dt><dd class="break">${t("panel.install.history." + d.history)}${d.contents ? " · " + d.contents : ""}${d.retention_days ? " · " + t("panel.install.p.retention", { days: d.retention_days, mb: d.max_mb }) : ""}${d.outside.length ? " · " + t("panel.install.p.outside", { files: d.outside.join(", ") }) : ""}</dd>
    <dt>${t("panel.install.p.settings")}</dt><dd>${plan.settings.length ? html`<ul class="plain">${plan.settings.map((s) => html`<li class="break"><code>${s.key}</code>: ${s.value || t("panel.install.empty_value")}${s.chosen ? html` <span class="tag">${t("panel.install.p.chosen")}</span>` : ""}</li>`)}</ul>` : t("panel.catalog.none")}</dd>
    ${plan.later_secrets.length > 0 && html`<dt>${t("panel.catalog.secrets")}</dt><dd class="break">${t("panel.install.p.later_secrets", { keys: plan.later_secrets.join(", ") })}</dd>`}
    <dt>${t("panel.install.channels")}</dt><dd>${plan.route ? plan.route.channels.join(", ") : t("panel.install.p.no_messages")}</dd>
    ${plan.approvals && html`<dt>${t("panel.install.p.approvals")}</dt><dd>${t("panel.install.p.approvals_yes")}</dd>`}
  </dl>`;
}

function Installed({ spec, done }) {
  const [busy, setBusy] = useState(false);
  const [r, setR] = useResult();
  const head = useRef(null);
  useEffect(() => { if (head.current) head.current.focus(); }, []);
  const test = async (c) => {
    setBusy(true);
    try { await runAction("channel.test", { id: c }); const text = t("panel.ctl.ch.test_sent", { name: c }); setR({ ok: true, text }); announce(text); }
    catch (x) { setR({ ok: false, text: errorText(x) }); }
    setBusy(false);
  };
  return html`<section class="section" aria-labelledby="in-done"><h2 id="in-done" tabindex="-1" ref=${head}>${t("panel.install.done", { name: spec.name })}</h2>
    ${done.warnings && done.warnings.length > 0 && html`<ul class="plain">${done.warnings.map((w) => html`<li class="row"><${Badge} state="warn" /><span class="break">${w}</span></li>`)}</ul>`}
    ${done.channels.length > 0 && html`<p>${t("panel.install.test_offer")}</p>
      <div class="row">${done.channels.map((c) => html`<button type="button" key=${c} disabled=${busy} onClick=${() => test(c)}><${Icon} name="send" />${t("panel.install.test", { name: c })}</button>`)}</div>`}
    <${ResultNote} r=${r} />
    <p><${Link} href=${"/playbooks/" + spec.id} class="btn">${t("panel.install.open")}</${Link}></p>
    <p class="muted small">${t("panel.ctl.remove_hint")} <code>${"aipb uninstall " + spec.id}</code></p></section>`;
}

function Setup({ spec }) {
  const form = spec.mode === "form";
  const [vals, setVals] = useState(initial(spec));
  const [picked, setPicked] = useState(spec.channels.length === 1 && spec.delivery ? [spec.channels[0].id] : []);
  const [errs, setErrs] = useState({});
  const [busy, setBusy] = useState(false);
  const [plan, setPlan] = useState(null);
  const [prompt, setPrompt] = useState("");
  const [done, setDone] = useState(null);
  const [r, setR] = useResult();
  const reauth = useReauth();
  const errBox = useRef(null);
  const planHead = useRef(null);
  const promptBox = useRef(null);
  // A changed answer makes an earlier preview or prompt untrue: drop it.
  const set = (k, v) => { setVals((o) => Object.assign({}, o, { [k]: v })); setPlan(null); setPrompt(""); };
  const pick = (v) => { setPicked(v); setPlan(null); setPrompt(""); };
  useEffect(() => { if (Object.keys(errs).length && errBox.current) errBox.current.focus(); }, [errs]);
  useEffect(() => { if (plan && planHead.current) planHead.current.focus(); }, [plan && plan.token]);
  useEffect(() => { if (prompt && promptBox.current) promptBox.current.focus(); }, [prompt]);

  const fail = (x) => {
    if (x.body && x.body.error === "invalid_settings") { setErrs(x.body.fields || {}); setR(null); }
    else setR({ ok: false, text: errorText(x) });
  };
  const ask = async (what, apply) => {
    setBusy(true); setErrs({}); setR(null);
    try {
      apply(await api("/api/install/" + spec.id + "/" + what, { method: "POST", body: { answers: chosenAnswers(spec, vals), channels: spec.delivery ? picked : [] } }));
    } catch (x) { fail(x); }
    setBusy(false);
  };
  const submit = (e) => {
    e.preventDefault();
    if (form) ask("preview", setPlan);
    else ask("prompt", (d) => setPrompt(d.prompt));
  };
  const confirm = async () => {
    const pw = await reauth.request(t("panel.install.what", { name: spec.name }));
    if (pw === null) return;
    setBusy(true);
    try {
      const d = await runAction("install.form", { id: spec.id, answers: chosenAnswers(spec, vals), channels: spec.delivery ? picked : [], preview: plan.token }, pw);
      announce(t("panel.install.done", { name: spec.name }));
      setDone(d);
    } catch (x) {
      if (x.body && x.body.error === "preview_stale") setPlan(null);
      fail(x);
    }
    setBusy(false);
  };

  if (done) return html`<${Installed} spec=${spec} done=${done} />`;
  const errKeys = Object.keys(errs);
  return html`<div>
    ${!form && html`<div class="note"><p><strong>${t("panel.install.prompt_why")}</strong></p>
      <ul>${spec.reasons.map((x) => html`<li>${t("panel.install.reason." + x)}</li>`)}</ul>
      <p>${t("panel.install.prompt_how")}</p></div>`}
    ${spec.secrets.length > 0 && html`<p class="note"><${Icon} name="lock" /> ${t("panel.install.secrets_note", { keys: spec.secrets.map((s) => s.key).join(", ") })}</p>`}
    <form onSubmit=${submit} noValidate>
      ${errKeys.length > 0 && html`<div class="field-error" role="alert" tabindex="-1" ref=${errBox} id="in-errors">
        <p><strong>${t("panel.ctl.set.fix")}</strong></p><ul class="plain">${errKeys.map((k) => html`<li><code>${k}</code>: ${t("panel.ctl.err." + errs[k])}</li>`)}</ul></div>`}
      ${spec.questions.map((q) => html`<${Field} key=${q.key} spec=${spec} q=${q} vals=${vals} set=${set} errs=${errs} form=${form} />`)}
      <${Channels} spec=${spec} picked=${picked} setPicked=${pick} />
      <div class="field"><label for="in-HISTORY">${t("panel.install.history_label")}<span class="hint break">${spec.history_contents}</span></label>
        <select id="in-HISTORY" value=${vals.HISTORY} onChange=${(e) => set("HISTORY", e.target.value)}>
          ${["none", "summary", "full"].map((h) => html`<option value=${h} selected=${vals.HISTORY === h}>${t("panel.install.history." + h)}</option>`)}</select></div>
      <button type="submit" class="btn-primary" disabled=${busy}>${t(form ? "panel.install.preview" : "panel.install.make_prompt")}</button>
    </form>
    <${ResultNote} r=${r} />
    ${plan && html`<section class="section" aria-labelledby="in-plan"><h2 id="in-plan" tabindex="-1" ref=${planHead}>${t("panel.install.preview_title")}</h2>
      <p class="muted">${t("panel.install.preview_note")}</p>
      <${Preview} plan=${plan} />
      <div class="row"><button type="button" class="btn-primary" disabled=${busy} onClick=${confirm}><${Icon} name="lock" />${t("panel.install.confirm", { name: spec.name })}</button>
        <button type="button" onClick=${() => setPlan(null)}>${t("panel.ctl.reauth.cancel")}</button></div></section>`}
    ${prompt && html`<section class="section" aria-labelledby="in-prompt"><h2 id="in-prompt" tabindex="-1" ref=${promptBox}>${t("panel.install.prompt_title")}</h2>
      <${CopyBox} id="in-prompt-text" label=${t("panel.install.prompt_label")} text=${prompt} /></section>`}
    ${reauth.dialog}</div>`;
}

function Update({ spec }) {
  return html`<p><${Badge} state="ok" label=${t("panel.catalog.installed")} /> ${spec.installed_version} <${Link} href=${"/playbooks/" + spec.id} class="btn">${t("panel.install.open")}</${Link}></p>
    ${spec.update_available ? html`<div class="note"><p><strong>${t("panel.catalog.update", { new: spec.version, old: spec.installed_version })}</strong></p>
        <p>${t("panel.install.update_how")}</p></div>
        <${CopyBox} id="in-update-text" label=${t("panel.install.prompt_label")} text=${spec.update_prompt} />
        <p><a class="btn" href=${spec.releases_url} rel="noreferrer noopener" target="_blank">${t("panel.install.changes")}</a></p>`
      : html`<p class="muted">${t("panel.install.up_to_date")}</p>`}`;
}

export function Install({ id }) {
  const res = useData("/api/install/" + id);
  const crumbs = html`<${Link} href="/catalog">${t("panel.nav.catalog")}</${Link}>`;
  const d = res.data;
  const title = d ? t(d.installed ? "panel.install.title_update" : "panel.install.title", { name: d.name }) : t("panel.nav.catalog");
  // The heading is there before the data, so the focus move after a route change always finds it.
  return html`<${PageHead} title=${title} crumbs=${crumbs} />
    <${Data} res=${res}>${(s) => html`<p>${s.summary}</p>
      ${s.mode === "installed" ? html`<${Update} spec=${s} />` : html`<${Setup} spec=${s} key=${s.id} />`}`}</${Data}>`;
}
