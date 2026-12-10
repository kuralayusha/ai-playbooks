// Schedule editor: ready-made choices first ("every day at 08:00"), the raw cron expression under "Advanced", a preview of
// the next five runs from the server, and advice about AI jobs that bunch up. The advice never blocks saving.
import { html, t, api, useState, useEffect, useRef, Icon, Badge, fmtTime, describeCron } from "/static/js/lib.js";
import { runAction, errorText, ResultNote, useResult, announce } from "/static/js/controls.js";

const pad = (n) => String(n).padStart(2, "0");

// The preset a cron expression belongs to, so the form opens on what is in force.
export function readCron(cron) {
  const m = /^(\d{1,2}) (\d{1,2}) \* \* (\*|1-5)$/.exec((cron || "").trim());
  if (m) return { preset: m[3] === "*" ? "daily" : "weekdays", time: pad(m[2]) + ":" + pad(m[1]) };
  const e = /^\*\/(\d{1,2}) \* \* \* \*$/.exec((cron || "").trim());
  if (e && [5, 10, 15, 20, 30].includes(Number(e[1]))) return { preset: "every", every: e[1] };
  if (/^\* \* \* \* \*$/.test((cron || "").trim())) return { preset: "every", every: "1" };
  const h = /^(\d{1,2}) \* \* \* \*$/.exec((cron || "").trim());
  if (h) return { preset: "hourly", minute: h[1] };
  return { preset: "advanced" };
}

export function buildCron(f) {
  if (f.preset === "daily" || f.preset === "weekdays") {
    const [h, m] = (f.time || "08:00").split(":").map((x) => parseInt(x, 10));
    if (isNaN(h) || isNaN(m)) return "";
    return `${m} ${h} * * ${f.preset === "daily" ? "*" : "1-5"}`;
  }
  if (f.preset === "every") return f.every === "1" ? "* * * * *" : `*/${f.every} * * * *`;
  if (f.preset === "hourly") { const m = parseInt(f.minute, 10); return isNaN(m) ? "" : `${m} * * * *`; }
  return (f.cron || "").trim();
}

export function ScheduleEditor({ p, onChange }) {
  const sch = p.schedule;
  if (!sch.default_cron) return html`<p class="muted">${t("panel.ctl.sch.none")}</p>`;
  const init = readCron(sch.cron);
  const [f, setF] = useState({ preset: init.preset, time: init.time || "08:00", every: init.every || "15", minute: init.minute || "0", cron: sch.cron || "" });
  const [prev, setPrev] = useState(null); // {valid, next_runs, notes, message}
  const [checking, setChecking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [r, setR] = useResult();
  const gen = useRef(0);
  const cron = buildCron(f);
  const set = (k, v) => setF((o) => Object.assign({}, o, { [k]: v }));

  useEffect(() => {
    if (!cron) { setPrev({ valid: false, message: t("panel.ctl.sch.fill") }); return; }
    const mine = ++gen.current;
    setChecking(true);
    const timer = setTimeout(() => {
      api("/api/schedule/preview?id=" + encodeURIComponent(p.id) + "&cron=" + encodeURIComponent(cron)).then(
        (d) => { if (mine === gen.current) { setPrev(d); setChecking(false); } },
        () => { if (mine === gen.current) { setPrev({ valid: false, message: t("panel.error.generic") }); setChecking(false); } });
    }, 250);
    return () => clearTimeout(timer);
  }, [cron, p.id]);

  const save = async (params) => {
    setBusy(true);
    try {
      const d = await runAction("schedule.set", params);
      const text = t(params.reset ? "panel.ctl.sch.reset_done" : "panel.ctl.sch.saved", { cron: d.schedule.cron });
      setR({ ok: true, text, warnings: d.warnings, undo: d.undo });
      announce(text);
      if (params.reset) { const x = readCron(d.schedule.cron); setF((o) => Object.assign({}, o, { preset: x.preset, cron: d.schedule.cron || "" })); }
    } catch (x) { setR({ ok: false, text: x.body && x.body.detail ? x.body.detail : errorText(x) }); }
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
  const submit = (e) => { e.preventDefault(); save({ id: p.id, cron }); };
  const same = cron === sch.cron;
  const PRESETS = ["daily", "weekdays", "every", "hourly", "advanced"];
  return html`<form onSubmit=${submit} class="sch-form">
    <div class="field"><label for=${"sch-preset-" + p.id}>${t("panel.ctl.sch.preset")}</label>
      <select id=${"sch-preset-" + p.id} value=${f.preset} onChange=${(e) => { const v = e.target.value; setF((o) => Object.assign({}, o, { preset: v, cron: v === "advanced" && !o.cron ? sch.cron || "" : o.cron })); }}>
        ${PRESETS.map((k) => html`<option value=${k} selected=${f.preset === k}>${t("panel.ctl.sch.p_" + k)}</option>`)}</select></div>
    ${(f.preset === "daily" || f.preset === "weekdays") && html`<div class="field"><label for=${"sch-time-" + p.id}>${t("panel.ctl.sch.time")}</label>
      <input id=${"sch-time-" + p.id} type="time" value=${f.time} onInput=${(e) => set("time", e.target.value)} required /></div>`}
    ${f.preset === "every" && html`<div class="field"><label for=${"sch-every-" + p.id}>${t("panel.ctl.sch.every")}</label>
      <select id=${"sch-every-" + p.id} value=${f.every} onChange=${(e) => set("every", e.target.value)}>
        ${["1", "5", "10", "15", "20", "30"].map((n) => html`<option value=${n} selected=${f.every === n}>${t("panel.ctl.sch.n_min", { n })}</option>`)}</select></div>`}
    ${f.preset === "hourly" && html`<div class="field"><label for=${"sch-min-" + p.id}>${t("panel.ctl.sch.minute")}</label>
      <select id=${"sch-min-" + p.id} value=${f.minute} onChange=${(e) => set("minute", e.target.value)}>
        ${[0, 5, 10, 15, 20, 30, 45].map((n) => html`<option value=${String(n)} selected=${f.minute === String(n)}>${":" + pad(n)}</option>`)}</select></div>`}
    ${f.preset === "advanced" && html`<div class="field"><label for=${"sch-cron-" + p.id}>${t("panel.ctl.sch.cron")}<span class="hint">${t("panel.ctl.sch.cron_hint")}</span></label>
      <input id=${"sch-cron-" + p.id} type="text" value=${f.cron} spellcheck="false" autocomplete="off" autocapitalize="off" aria-describedby=${"sch-prev-" + p.id}
        onInput=${(e) => set("cron", e.target.value)} /></div>`}
    <div id=${"sch-prev-" + p.id} class="sch-preview" aria-live="polite">
      ${checking && !prev ? html`<p class="muted">${t("panel.ctl.sch.checking")}</p>` : null}
      ${prev && !prev.valid && html`<p class="field-error" role="alert">${prev.message}${prev.hint ? " " + prev.hint : ""}</p>`}
      ${prev && prev.valid && html`<div>
        <p><strong>${describeCron(prev.cron) || t("panel.pb.custom_schedule")}</strong> <code>${prev.cron}</code></p>
        <h3>${t("panel.ctl.sch.preview")}</h3><p class="muted small">${t("panel.ctl.sch.tz", { tz: prev.timezone })}</p>
        <ol class="plain">${prev.next_runs.map((x) => html`<li>${fmtTime(x, { dateStyle: "full", timeStyle: "short" })}</li>`)}</ol>
        ${prev.notes.length > 0 && html`<div class="note"><p><strong><${Icon} name="triangle-alert" /> ${t("panel.ctl.sch.warn_title")}</strong></p>
          <ul class="plain">${prev.notes.map((n) => html`<li class="break">${n.message}</li>`)}</ul>
          <p class="muted small">${t("panel.ctl.sch.warn_note")}</p></div>`}</div>`}
    </div>
    ${p.paused && html`<p class="muted small">${t("panel.ctl.sch.paused_note")}</p>`}
    <div class="row">
      <button type="submit" class="btn-primary" disabled=${busy || !prev || !prev.valid || checking || same}>${t("panel.ctl.sch.save")}</button>
      ${sch.source === "override" && html`<button type="button" disabled=${busy} onClick=${() => save({ id: p.id, reset: true })}>${t("panel.ctl.sch.reset")} <code>${sch.default_cron}</code></button>`}
    </div>
    <${ResultNote} r=${r} onUndo=${undo} busy=${busy} />
  </form>`;
}
