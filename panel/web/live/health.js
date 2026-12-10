import { html, t, useData, useState, useEffect, useRef, useCallback, PageHead, Badge, Icon, Empty, Table, Data, Time, fmtNum, fmtBytes, fmtTime, store } from "/static/js/lib.js";
import { LineChart, Figure, bucketRows } from "/static/live/chart.js";

const RANGES = ["1h", "24h", "7d"];
const LIVE_FIELDS = ["ts", "cpu", "mem", "swap", "load1", "load5", "load15", "disk", "rx", "tx", "uptime", "mem_available"];
const SERIES_KEYS = ["cpu", "mem", "swap", "load1", "load5", "load15", "disk", "rx", "tx"];
const WINDOW = { "1h": 3600, "24h": 86400, "7d": 604800 };

const pct = (v) => (v === null || v === undefined ? "-" : fmtNum(Math.round(v * 10) / 10) + "%");
const num1 = (v) => (v === null || v === undefined ? "-" : fmtNum(Math.round(v * 100) / 100));
const rate = (v) => (v === null || v === undefined ? "-" : fmtBytes(v) + "/s");

function uptimeText(sec) {
  if (sec === null || sec === undefined) return "-";
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return t("panel.health.up_dh", { d, h });
  if (h) return t("panel.health.up_hm", { h, m });
  return t("panel.health.up_m", { m });
}

// Same rules as server/health.py `evaluate`: ok | warn | problem. The panel shows; it never alerts.
function evalStates(c, th) {
  const out = {};
  if (c.disk !== null && c.disk !== undefined) out.disk = c.disk >= th.disk_crit ? "problem" : c.disk >= th.disk_warn ? "warn" : "ok";
  if (c.mem !== null && c.mem !== undefined) out.mem = c.mem > 100 - th.mem_avail_warn ? "warn" : "ok";
  if (c.load5 !== null && c.load5 !== undefined) out.load = c.load5 >= th.load_factor * Math.max(1, c.cores || 1) ? "warn" : "ok";
  return out;
}

function mergeSeries(base, extra, range) {
  const out = { ts: base.ts.slice() };
  SERIES_KEYS.forEach((k) => { out[k] = base[k].slice(); });
  const last = out.ts.length ? out.ts[out.ts.length - 1] : 0;
  for (const s of extra) {
    if (s.ts <= last) continue;
    out.ts.push(s.ts);
    SERIES_KEYS.forEach((k) => out[k].push(s[k] === undefined ? null : s[k]));
  }
  const cut = out.ts.length ? out.ts[out.ts.length - 1] - WINDOW[range] : 0;
  let i = 0;
  while (i < out.ts.length - 1 && out.ts[i] < cut) i++;
  if (i) { out.ts = out.ts.slice(i); SERIES_KEYS.forEach((k) => { out[k] = out[k].slice(i); }); }
  return out;
}

function statOf(ts, data) {
  let max = null, at = null, sum = 0, n = 0;
  data.forEach((v, i) => { if (v === null || v === undefined) return; sum += v; n++; if (max === null || v > max) { max = v; at = ts[i]; } });
  return n ? { max, max_ts: at, avg: sum / n } : null;
}

function useLive(enabled, onSample, onNotice) {
  const [status, setStatus] = useState("connecting");
  const cb = useRef({});
  cb.current = { onSample, onNotice };
  useEffect(() => {
    let es = null;
    const close = () => { if (es) { es.close(); es = null; } };
    const open = () => {
      close();
      if (!enabled) { setStatus("paused"); return; }
      if (document.hidden) { setStatus("hidden"); return; }   // a background tab holds no stream
      setStatus("connecting");
      es = new EventSource("/api/live");
      es.onopen = () => setStatus("live");
      es.addEventListener("sample", (e) => { try { cb.current.onSample(JSON.parse(e.data)); } catch (x) { /* ignore a bad line */ } });
      es.addEventListener("notice", (e) => { try { cb.current.onNotice(JSON.parse(e.data)); } catch (x) { /* ignore a bad line */ } });
      es.onerror = () => { if (es && es.readyState === 2) { close(); setStatus("failed"); } else setStatus("connecting"); };
    };
    const vis = () => { if (document.hidden) { close(); setStatus(enabled ? "hidden" : "paused"); } else open(); };
    document.addEventListener("visibilitychange", vis);
    addEventListener("pagehide", close);
    open();
    return () => { document.removeEventListener("visibilitychange", vis); removeEventListener("pagehide", close); close(); };
  }, [enabled]);
  return status;
}

function noticeText(n) {
  if (n.kind === "threshold") return t("panel.live.threshold", { metric: t("panel.health.m." + n.metric), state: t("panel.health.state." + n.state) });
  if (n.kind === "recovered") return t("panel.live.recovered", { metric: t("panel.health.m." + n.metric) });
  if (n.kind === "service") return t("panel.live.service", { unit: n.unit, state: t("panel.health.svc." + n.state) });
  if (n.kind === "incident") return t("panel.live.incident", { playbook: n.playbook, title: n.title });
  return "";
}

// The one polite live region lives in the shell (app.js, #live). Only important changes are written to it.
function announce(text) {
  const el = document.getElementById("live");
  if (!el || !text) return;
  el.textContent = "";
  setTimeout(() => { el.textContent = text; }, 60);
}

function Stat({ id, icon, title, value, sub, state }) {
  return html`<section class="card" aria-labelledby=${id}><h2 id=${id}><${Icon} name=${icon} />${title}</h2>
    <p class="big">${value}</p>
    ${state && html`<p><${Badge} state=${state} label=${t("panel.health.state." + state)} /></p>`}
    <p class="muted small">${sub}</p></section>`;
}

export function Health() {
  const [range, setRange] = useState("1h");
  const [paused, setPaused] = useState(false);
  const res = useData("/api/health?range=" + range);
  const [live, setLive] = useState({ cur: null, extra: [] });
  const [notices, setNotices] = useState([]);
  const reload = res.reload;
  useEffect(() => { setLive({ cur: null, extra: [] }); }, [res.data]);
  const onSample = useCallback((s) => setLive((l) => ({ cur: s, extra: l.extra.concat([s]).slice(-120) })), []);
  const onNotice = useCallback((n) => {
    const text = noticeText(n);
    announce(text);
    setNotices((l) => [{ text, at: Date.now() / 1000 }].concat(l).slice(0, 5));
  }, []);
  const status = useLive(!paused, onSample, onNotice);
  useEffect(() => {
    const vis = () => { if (!document.hidden) reload(); };
    document.addEventListener("visibilitychange", vis);
    const timer = setInterval(() => { if (!document.hidden && !paused) reload(); }, 60000);
    return () => { document.removeEventListener("visibilitychange", vis); clearInterval(timer); };
  }, [reload, paused]);
  const actions = html`
    <div class="field inline"><label for="hs-range">${t("panel.filter.range")}</label>
      <select id="hs-range" value=${range} onChange=${(e) => setRange(e.target.value)}>${RANGES.map((r) => html`<option value=${r}>${t("panel.health.range_opt." + r)}</option>`)}</select></div>
    <button type="button" id="live-toggle" onClick=${() => setPaused(!paused)}><${Icon} name=${paused ? "refresh-cw" : "pause"} />${paused ? t("panel.health.live_resume") : t("panel.health.live_pause")}</button>
    <button type="button" onClick=${reload}><${Icon} name="refresh-cw" />${t("panel.refresh")}</button>`;
  return html`<${PageHead} title=${t("panel.health.title")} actions=${actions} />
    <p class="muted" id="live-status" data-status=${status}>${t("panel.health.live." + status)}</p>
    <${Data} res=${res}>${(d) => html`<${HealthBody} d=${d} live=${live} range=${range} notices=${notices} />`}</${Data}>`;
}

function HealthBody({ d, live, range, notices }) {
  const cur = live.cur ? Object.assign({}, d.current, ...[Object.fromEntries(LIVE_FIELDS.filter((k) => live.cur[k] !== undefined).map((k) => [k, live.cur[k]]))]) : d.current;
  const services = live.cur && live.cur.services ? Object.entries(live.cur.services).sort().map(([unit, state]) => ({ unit, state })) : d.services;
  const th = d.thresholds;
  const st = evalStates(cur, th);
  const S = range === "1h" && live.extra.length ? mergeSeries(d.series, live.extra, range) : d.series;
  const rangeName = t("panel.health.range." + range);
  const L = d.limits;
  const mk = (key, label) => ({ key, label, data: S[key] });
  const stat = (key) => (range === "1h" ? statOf(S.ts, S[key]) : d.stats[key] || null);
  const when = (ts) => fmtTime(ts, range === "7d" ? { weekday: "short", day: "numeric", hour: "2-digit", minute: "2-digit", dateStyle: undefined, timeStyle: undefined }
    : { hour: "2-digit", minute: "2-digit", dateStyle: undefined, timeStyle: undefined });
  const sentence = (name, key, f) => {
    const s = stat(key);
    return s ? t("panel.health.sum.peak", { range: rangeName, name, max: f(s.max), time: when(s.max_ts), avg: f(s.avg) }) : t("panel.health.sum.none", { name, range: rangeName });
  };
  const chart = (id, title, series, f, extra) => {
    const main = series[0];
    const summary = sentence(main.name || main.label, main.key, f);
    const cols = [{ label: t("panel.col.time"), render: (r) => when(r.ts) }].concat(series.map((s) => ({ label: s.name || s.label, num: true, render: (r) => f(r[s.key]) })));
    return html`<${Figure} id=${id} title=${title} summary=${summary}
      chart=${html`<${LineChart} id=${id + "-svg"} title=${title} desc=${summary} ts=${S.ts} series=${series} fmtY=${f} range=${range} ...${extra || {}} />`}
      table=${{ caption: title, cols, rows: bucketRows(S.ts, series, 24) }} />`;
  };
  const cpuS = [{ ...mk("cpu", t("panel.health.l.cpu")), name: t("panel.health.m.cpu") }];
  const memS = [{ ...mk("mem", t("panel.health.l.mem")), name: t("panel.health.m.mem") }, { ...mk("swap", t("panel.health.l.swap")), name: t("panel.health.m.swap") }];
  const loadS = [{ ...mk("load5", t("panel.health.l.load5")), name: t("panel.health.l.load5") }, { ...mk("load1", t("panel.health.l.load1")), name: t("panel.health.l.load1") },
    { ...mk("load15", t("panel.health.l.load15")), name: t("panel.health.l.load15") }];
  const diskS = [{ ...mk("disk", t("panel.health.l.disk")), name: t("panel.health.m.disk") }];
  const netS = [{ ...mk("rx", t("panel.health.l.rx")), name: t("panel.health.l.rx") }, { ...mk("tx", t("panel.health.l.tx")), name: t("panel.health.l.tx") }];
  return html`
    ${th.monitored ? html`<p class="note">${t("panel.health.monitored", { disk_warn: th.disk_warn, disk_crit: th.disk_crit, mem: th.mem_avail_warn, load: th.load_factor })}${th.paused ? " " + t("panel.health.monitor_paused") : ""}</p>`
      : html`<p class="note"><${Badge} state="unknown" label=${t("panel.health.not_monitored_badge")} /> ${t("panel.health.not_monitored")}</p>`}
    <p class="muted small">${t("panel.health.shows_not_alerts")}</p>
    <div class="grid">
      <${Stat} id="hc-cpu" icon="server" title=${t("panel.health.m.cpu")} value=${pct(cur.cpu)} sub=${t("panel.health.cpu_sub", { cores: cur.cores })} />
      <${Stat} id="hc-mem" icon="layers" title=${t("panel.health.m.mem")} value=${pct(cur.mem)} state=${st.mem}
        sub=${t("panel.health.mem_sub", { avail: fmtBytes(cur.mem_available), total: fmtBytes(cur.mem_total) })} />
      <${Stat} id="hc-load" icon="history" title=${t("panel.health.m.load")} value=${num1(cur.load5)} state=${st.load}
        sub=${t("panel.health.load_sub", { l1: num1(cur.load1), l15: num1(cur.load15), cores: cur.cores })} />
      <${Stat} id="hc-disk" icon="server" title=${t("panel.health.m.disk")} value=${pct(cur.disk)} state=${st.disk}
        sub=${t("panel.health.disk_sub", { total: fmtBytes(cur.disk_total) })} />
      <${Stat} id="hc-net" icon="send" title=${t("panel.health.m.net")} value=${rate(cur.rx)}
        sub=${t("panel.health.net_sub", { tx: rate(cur.tx) })} />
      <${Stat} id="hc-up" icon="clock" title=${t("panel.health.m.uptime")} value=${uptimeText(cur.uptime)} sub=${t("panel.health.uptime_sub")} />
    </div>
    ${notices.length > 0 && html`<section class="section" aria-labelledby="hn-h"><h2 id="hn-h">${t("panel.health.notices")}</h2>
      <ul class="plain">${notices.map((n, i) => html`<li key=${i}><${Time} value=${n.at} /> <span class="break">${n.text}</span></li>`)}</ul></section>`}
    <section class="section" aria-labelledby="hs-h"><h2 id="hs-h">${t("panel.health.services")}</h2>
      ${services.length === 0 ? html`<${Empty}>${t("panel.health.no_services")}</${Empty}>` : html`
        <${Table} caption=${t("panel.health.services_caption")} rows=${services} rowKey=${(r) => r.unit} cols=${[
          { label: t("panel.col.service"), render: (r) => html`<code>${r.unit}</code>` },
          { label: t("panel.col.status"), render: (r) => html`<${Badge} state=${{ active: "ok", failed: "problem", inactive: "warn", activating: "warn", deactivating: "warn", reloading: "warn" }[r.state] || "unknown"} label=${t("panel.health.svc." + r.state)} />` }]} />`}
    </section>
    <section class="section" aria-labelledby="hg-h"><h2 id="hg-h">${t("panel.health.charts")}</h2>
      <p class="muted small">${t("panel.health.charts_note")}</p>
      <div class="figures">
        ${chart("fg-cpu", t("panel.health.chart.cpu"), cpuS, pct, { yMax: 100 })}
        ${chart("fg-mem", t("panel.health.chart.mem"), memS, pct, { yMax: 100, refs: [{ value: L.mem.warn, label: t("panel.health.ref_warn", { v: pct(L.mem.warn) }) }] })}
        ${chart("fg-load", t("panel.health.chart.load"), loadS, num1, { refs: [{ value: L.load.warn, label: t("panel.health.ref_warn", { v: num1(L.load.warn) }) }] })}
        ${chart("fg-disk", t("panel.health.chart.disk"), diskS, pct, { yMax: 100, refs: [{ value: L.disk.warn, label: t("panel.health.ref_warn", { v: pct(L.disk.warn) }) }, { value: L.disk.crit, label: t("panel.health.ref_crit", { v: pct(L.disk.crit) }) }] })}
        ${chart("fg-net", t("panel.health.chart.net"), netS, rate)}
      </div></section>`;
}
