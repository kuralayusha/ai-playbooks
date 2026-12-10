// Hand-written SVG charts (stage 4). No library, no colours of their own: lines and bars use the design tokens only.
// Series are told apart by dash pattern, marker shape and a direct label at the line end, never by colour.
// Every chart is an <svg role="img"> with a title and a description, and sits in a <figure> with a summary sentence
// and a data table behind a "Show as table" disclosure (see Figure).
import { html, t, useRef, useState, useEffect, Table, fmtTime } from "/static/js/lib.js";

const DASH = ["", "7 4", "2 4"];
const MARKS = ["circle", "square", "triangle"];

function niceMax(v) {
  if (!(v > 0)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v * 1.04) return m * p;
  return 10 * p;
}

function useWidth() {
  const ref = useRef(null);
  const [w, setW] = useState(320);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const set = () => setW(Math.max(220, Math.floor(el.clientWidth || 320)));
    set();
    if (typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(set);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

function Marker({ shape, x, y, cls }) {
  if (shape === "square") return html`<rect class=${"ch-mark " + cls} x=${x - 3.5} y=${y - 3.5} width="7" height="7" />`;
  if (shape === "triangle") return html`<polygon class=${"ch-mark " + cls} points=${`${x},${y - 4.5} ${x + 4.5},${y + 3.5} ${x - 4.5},${y + 3.5}`} />`;
  return html`<circle class=${"ch-mark " + cls} cx=${x} cy=${y} r="3.5" />`;
}

function spreadLabels(items, top, bottom, gap) {
  items.sort((a, b) => a.y - b.y);
  for (let i = 1; i < items.length; i++) if (items[i].y - items[i - 1].y < gap) items[i].y = items[i - 1].y + gap;
  const over = items.length ? items[items.length - 1].y - bottom : 0;
  if (over > 0) for (const it of items) it.y -= over;
  for (const it of items) it.y = Math.max(top, it.y);
  return items;
}

// series: [{key, label, data: [number|null]}]; ts: seconds; refs: [{value, label}] drawn as dotted reference lines.
export function LineChart({ id, title, desc, ts, series, refs, fmtY, yMax, range }) {
  const [ref, w] = useWidth();
  const H = 200;
  const labelLen = Math.max(4, ...series.map((s) => s.label.length));
  const m = { l: 46, r: Math.min(96, 10 + labelLen * 6.6), t: 10, b: 24 };
  const pw = Math.max(80, w - m.l - m.r), ph = H - m.t - m.b;
  const n = ts.length;
  const vals = series.flatMap((s) => s.data.filter((v) => v !== null && v !== undefined));
  const top = yMax && yMax >= Math.max(0, ...vals) ? yMax : niceMax(Math.max(0, ...vals, ...(refs || []).map((r) => r.value)));
  const x0 = n ? ts[0] : 0, x1 = n ? ts[n - 1] : 1;
  const X = (v) => m.l + (x1 > x0 ? ((v - x0) / (x1 - x0)) * pw : pw / 2);
  const Y = (v) => m.t + ph - (Math.min(v, top) / top) * ph;
  const ticks = [0, top / 2, top];
  const fx = range === "7d" ? { dateStyle: undefined, timeStyle: undefined, weekday: "short", day: "numeric" } : { dateStyle: undefined, timeStyle: undefined, hour: "2-digit", minute: "2-digit" };
  const xt = n ? [[x0, "start"], [(x0 + x1) / 2, "middle"], [x1, "end"]] : [];
  const marks = Math.max(1, Math.ceil(n / 6));
  const ends = [];
  const lines = series.map((s, si) => {
    let d = "", pen = false;
    const pts = [];
    s.data.forEach((v, i) => {
      if (v === null || v === undefined) { pen = false; return; }
      const px = X(ts[i]).toFixed(1), py = Y(v).toFixed(1);
      d += (pen ? "L" : "M") + px + " " + py;
      pen = true;
      if (i % marks === 0 || i === n - 1) pts.push([X(ts[i]), Y(v)]);
    });
    const last = [...s.data].reverse().findIndex((v) => v !== null && v !== undefined);
    if (last >= 0) ends.push({ y: Y(s.data[n - 1 - last]) + 4, label: s.label, si });
    return html`<g key=${s.key}><path class=${"ch-line ch-s" + si} d=${d || "M0 0"} stroke-dasharray=${DASH[si % 3] || undefined} />
      ${pts.map(([px, py], k) => html`<${Marker} key=${k} shape=${MARKS[si % 3]} x=${px} y=${py} cls=${"ch-s" + si} />`)}</g>`;
  });
  spreadLabels(ends, m.t + 8, m.t + ph + 4, 14);
  const tid = id + "-t", did = id + "-d";
  return html`<div ref=${ref} class="chart-wrap">
    <svg class="chart" width=${w} height=${H} viewBox=${`0 0 ${w} ${H}`} role="img" aria-labelledby=${tid + " " + did}>
      <title id=${tid}>${title}</title><desc id=${did}>${desc}</desc>
      ${ticks.map((v, i) => html`<g key=${i}><line class=${i === 0 ? "ch-axis" : "ch-grid"} x1=${m.l} x2=${m.l + pw} y1=${Y(v)} y2=${Y(v)} />
        <text class="ch-text" x=${m.l - 6} y=${Y(v) + 4} text-anchor="end">${fmtY(v)}</text></g>`)}
      ${(refs || []).filter((r) => r.value <= top).map((r, i) => html`<g key=${"r" + i}><line class="ch-ref" x1=${m.l} x2=${m.l + pw} y1=${Y(r.value)} y2=${Y(r.value)} stroke-dasharray="1 4" />
        <text class="ch-text ch-reflabel" x=${m.l + 4} y=${Y(r.value) - 4}>${r.label}</text></g>`)}
      ${xt.map(([v, anchor], i) => html`<text key=${"x" + i} class="ch-text" x=${X(v)} y=${H - 6} text-anchor=${anchor}>${fmtTime(v, fx)}</text>`)}
      ${lines}
      ${ends.map((e) => html`<text key=${e.label} class=${"ch-label ch-s" + e.si} x=${m.l + pw + 8} y=${e.y}>${e.label}</text>`)}
    </svg></div>`;
}

// bars: [{label, a, b}]  a = the solid part, b = the outlined part drawn on top of it (total = a + b).
export function BarChart({ id, title, desc, bars, fmtY, labelEvery, aName, bName }) {
  const [ref, w] = useWidth();
  const H = 190;
  const m = { l: 46, r: 8, t: 10, b: 24 };
  const pw = Math.max(80, w - m.l - m.r), ph = H - m.t - m.b;
  const total = bars.map((x) => (x.a || 0) + (x.b || 0));
  const top = niceMax(Math.max(0, ...total));
  const Y = (v) => m.t + ph - (v / top) * ph;
  const slot = pw / Math.max(1, bars.length), bw = Math.max(2, Math.min(28, slot * 0.7));
  const ticks = [0, top / 2, top];
  const tid = id + "-t", did = id + "-d";
  return html`<div ref=${ref} class="chart-wrap">
    <svg class="chart" width=${w} height=${H} viewBox=${`0 0 ${w} ${H}`} role="img" aria-labelledby=${tid + " " + did}>
      <title id=${tid}>${title}</title><desc id=${did}>${desc}</desc>
      ${ticks.map((v, i) => html`<g key=${i}><line class=${i === 0 ? "ch-axis" : "ch-grid"} x1=${m.l} x2=${m.l + pw} y1=${Y(v)} y2=${Y(v)} />
        <text class="ch-text" x=${m.l - 6} y=${Y(v) + 4} text-anchor="end">${fmtY(v)}</text></g>`)}
      ${bars.map((b, i) => {
        const cx = m.l + slot * i + slot / 2, tot = total[i];
        return html`<g key=${i}>
          ${tot > 0 && html`<rect class="ch-bar-out" x=${cx - bw / 2} y=${Y(tot)} width=${bw} height=${Math.max(1, ph - (Y(tot) - m.t))} />`}
          ${b.a > 0 && html`<rect class="ch-bar" x=${cx - bw / 2} y=${Y(b.a)} width=${bw} height=${Math.max(1, ph - (Y(b.a) - m.t))} />`}
          ${i % (labelEvery || 1) === 0 && html`<text class="ch-text" x=${cx} y=${H - 6} text-anchor="middle">${b.label}</text>`}</g>`;
      })}
    </svg>
    ${(aName || bName) && html`<p class="ch-key small muted"><span class="ch-swatch ch-swatch-a" aria-hidden="true"></span>${aName}
      ${bName && html` <span class="ch-swatch ch-swatch-b" aria-hidden="true"></span>${bName}`}</p>`}</div>`;
}

// A figure: heading, chart, one summary sentence, and the same data as a real table. `table`: {caption, cols, rows}.
export function Figure({ id, title, summary, chart, table, children }) {
  return html`<figure class="figure" id=${id} aria-labelledby=${id + "-h"}>
    <figcaption><h3 id=${id + "-h"}>${title}</h3></figcaption>
    ${chart}
    <p class="fig-summary" id=${id + "-s"}>${summary}</p>
    ${children}
    ${table && html`<details class="fig-table"><summary>${t("panel.chart.show_table")}</summary>
      <${Table} caption=${table.caption} cols=${table.cols} rows=${table.rows} rowKey=${(r, i) => i} /></details>`}
  </figure>`;
}

// Roughly `n` evenly spread rows from parallel arrays (bucket average), for the table behind a line chart.
export function bucketRows(ts, series, n) {
  const out = [];
  const size = Math.max(1, Math.ceil(ts.length / n));
  for (let i = 0; i < ts.length; i += size) {
    const row = { ts: ts[Math.min(ts.length - 1, i + (size >> 1))] };
    for (const s of series) {
      const xs = s.data.slice(i, i + size).filter((v) => v !== null && v !== undefined);
      row[s.key] = xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
    }
    out.push(row);
  }
  return out.reverse();
}
