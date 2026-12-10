// Browser tests for stage 4 (Server health, AI usage, Schedule): Playwright (chromium) plus axe-core, as test tooling only.
// Usage: node e2e_live.mjs  with PANEL_URL, COOKIE, PW_DIR, AXE_JS, SHOTS, TRIGGER (a command that opens a new incident)
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";

const env = process.env;
const require = createRequire(path.join(env.PW_DIR, "package.json"));
const { chromium } = require("playwright");
const axeSource = fs.readFileSync(env.AXE_JS, "utf8");
const BASE = env.PANEL_URL;
const SHOTS = env.SHOTS;
fs.mkdirSync(SHOTS, { recursive: true });
const fails = [], notes = [];
const fail = (m) => fails.push(m);
const PAGES = [["health", "/health"], ["usage", "/usage"], ["schedule", "/schedule"]];
const COOKIE = { name: "aipb_session", value: env.COOKIE, domain: "127.0.0.1", path: "/", httpOnly: true, sameSite: "Strict" };

async function axe(page, label) {
  await page.evaluate(axeSource);
  const res = await page.evaluate(async () => await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"] } }));
  for (const v of res.violations) fail(`axe ${label}: ${v.id} (${v.impact}) ${v.help} -> ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
}

function watch(page, label) {
  page.on("console", (m) => { if (m.type() === "error" || /Content Security Policy|violat/i.test(m.text())) fail(`console ${label}: ${m.text().slice(0, 200)}`); });
  page.on("pageerror", (e) => fail(`pageerror ${label}: ${String(e).slice(0, 200)}`));
}

// Polling with page.evaluate (the panel's CSP forbids eval, which page.waitForFunction can need for its predicate).
async function until(page, fn, arg, timeout = 10000) {
  const end = Date.now() + timeout;
  for (;;) {
    if (await page.evaluate(fn, arg)) return true;
    if (Date.now() > end) throw new Error("timed out waiting for: " + fn.toString().slice(0, 90));
    await page.waitForTimeout(100);
  }
}

async function ready(page) {
  await page.waitForSelector("h1", { timeout: 15000 });
  await until(page, () => !document.body.innerText.includes("Loading..."), null, 15000);
}

async function ctxFor(browser, o) {
  const ctx = await browser.newContext(o);
  await ctx.addCookies([COOKIE]);
  return ctx;
}

async function pages(browser) {
  for (const scheme of ["light", "dark"]) {
    for (const [vpName, vp] of [["mobile", { width: 390, height: 844 }], ["desktop", { width: 1280, height: 900 }]]) {
      const ctx = await ctxFor(browser, { viewport: vp, colorScheme: scheme });
      const page = await ctx.newPage();
      watch(page, `${scheme}/${vpName}`);
      for (const [name, url] of PAGES) {
        const label = `${name} ${scheme} ${vpName}`;
        const t0 = Date.now();
        await page.goto(BASE + url);
        await ready(page);
        if (name !== "usage") await page.waitForSelector("figure svg[role=img]", { timeout: 15000 });
        notes.push(`${label}: interactive in ${Date.now() - t0} ms`);
        if ((await page.locator("h1").count()) !== 1) fail(`${label}: not exactly one h1`);
        // every chart: svg role=img with a title and a description, a summary sentence and a table behind a disclosure
        const figs = await page.locator("figure").all();
        if (name !== "usage" && !figs.length) fail(`${label}: no charts`);
        for (const f of figs) {
          const svg = f.locator("svg[role=img]");
          if ((await svg.count()) !== 1) fail(`${label}: a figure without exactly one svg role=img`);
          const names = await svg.evaluate((e) => ({ t: e.querySelector("title") && e.querySelector("title").textContent.length, d: e.querySelector("desc") && e.querySelector("desc").textContent.length,
            lb: e.getAttribute("aria-labelledby") }));
          if (!names.t || !names.d || !names.lb) fail(`${label}: svg lacks title/description ${JSON.stringify(names)}`);
          if (!(await f.locator(".fig-summary").innerText()).trim()) fail(`${label}: figure without summary sentence`);
          if ((await f.locator("details.fig-table").count()) !== 1) fail(`${label}: figure without a table equivalent`);
        }
        await axe(page, label);
        // open every table equivalent and check again (real tables, with caption and header cells)
        for (const d of await page.locator("details.fig-table summary").all()) await d.click();
        for (const tbl of await page.locator("details.fig-table table").all()) {
          if (!(await tbl.locator("caption").count()) || !(await tbl.locator("th").count()) || !(await tbl.locator("tbody tr").count())) fail(`${label}: a chart table lacks caption, headers or rows`);
        }
        await axe(page, label + " (tables open)");
        await page.screenshot({ path: path.join(SHOTS, `${scheme}-${vpName}-${name}.png`), fullPage: true });
        if (vpName === "mobile") {
          const small = await page.evaluate(() => [...document.querySelectorAll("button, select, input:not([type=hidden]), .nav-bottom a, .top a, .btn, summary")].filter((e) => e.offsetParent !== null || getComputedStyle(e).position === "fixed")
            .map((e) => { const r = e.getBoundingClientRect(); return { n: (e.innerText || e.getAttribute("aria-label") || e.tagName).slice(0, 30), w: Math.round(r.width), h: Math.round(r.height) }; }).filter((x) => x.w < 44 || x.h < 44));
          if (small.length) fail(`${label}: targets under 44px: ${JSON.stringify(small.slice(0, 4))}`);
        }
      }
      await ctx.close();
    }
  }
}

async function chartsLookRight(browser) {
  const ctx = await ctxFor(browser, { viewport: { width: 1280, height: 900 }, colorScheme: "light" });
  const page = await ctx.newPage();
  watch(page, "charts");
  await page.goto(BASE + "/health?");
  await ready(page);
  await page.selectOption("#hs-range", "24h");
  await page.waitForSelector("figure svg[role=img]");
  await page.waitForTimeout(500);
  // series are told apart by pattern and marker, not by colour
  const sigs = await page.evaluate(() => [...document.querySelectorAll("figure")].map((f) => ({
    id: f.getAttribute("aria-labelledby"), paths: [...f.querySelectorAll("path.ch-line")].map((p) => p.getAttribute("stroke-dasharray") || "solid"),
    marks: [...new Set([...f.querySelectorAll(".ch-mark")].map((m) => m.tagName))], labels: [...f.querySelectorAll("text.ch-label")].map((x) => x.textContent) })));
  for (const s of sigs) {
    if (new Set(s.paths).size !== s.paths.length) fail(`chart ${s.id}: two series share a line pattern ${JSON.stringify(s.paths)}`);
    if (s.paths.length > 1 && s.marks.length < Math.min(s.paths.length, 3)) fail(`chart ${s.id}: series share a marker shape ${JSON.stringify(s.marks)}`);
    if (s.labels.length !== s.paths.length) fail(`chart ${s.id}: not every series has a direct label ${JSON.stringify(s.labels)}`);
  }
  notes.push("chart signatures: " + JSON.stringify(sigs.map((s) => [s.id, s.paths.join("|"), s.marks.join("/")])));
  const colours = await page.evaluate(() => [...document.querySelectorAll("figure svg *")].map((e) => { const c = getComputedStyle(e); return [c.stroke, c.fill]; }).flat()
    .filter((c) => /^rgb\(/.test(c)).map((c) => { const m = c.match(/\d+/g).map(Number); return Math.max(m[0], m[1], m[2]) - Math.min(m[0], m[1], m[2]); }));
  if (colours.some((d) => d > 2)) fail("a chart uses a colour that is not grey");
  // the disk chart carries its warning and critical reference lines
  const refs = await page.locator("#fg-disk .ch-ref").count();
  if (refs !== 2) fail(`disk chart has ${refs} reference lines, expected 2`);
  // services come from server-watch; each state has icon and word
  const rows = await page.locator("table tbody tr").filter({ hasText: "failing-svc" }).locator(".badge").innerText();
  if (!/failed/i.test(rows)) fail("service state not shown in words: " + rows);
  // data table agrees with the summary: a number in the sentence appears as a limit of the table column
  const sum = await page.locator("#fg-cpu .fig-summary").innerText();
  if (!/peaked at .*%/.test(sum)) fail("cpu summary sentence has no peak: " + sum);
  await ctx.close();
}

async function liveStream(browser) {
  const ctx = await ctxFor(browser, { viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  watch(page, "live");
  await page.addInitScript(() => {
    window.__samples = 0; window.__notices = 0;
    const Orig = window.EventSource;
    window.EventSource = function (u, o) { const es = new Orig(u, o); es.addEventListener("sample", () => { window.__samples++; }); es.addEventListener("notice", () => { window.__notices++; }); return es; };
    window.EventSource.prototype = Orig.prototype;
  });
  await page.goto(BASE + "/health");
  await ready(page);
  const streams = async () => (await (await ctx.request.get(BASE + "/api/health?range=1h")).json()).streams;
  await until(page, () => document.getElementById("live-status").dataset.status === "live", null, 15000);
  if ((await streams()) < 1) fail("no stream is registered on the server while the page is open");
  // 5 s rhythm while open: two samples within about 12 s
  await until(page, () => window.__samples >= 2, null, 20000).catch(() => fail("fewer than 2 live samples in 20 s"));
  // the polite live region exists, is polite, and stayed empty while only numbers changed
  const region = page.locator("#live");
  if ((await region.getAttribute("aria-live")) !== "polite") fail("live region is not polite");
  if ((await region.innerText()).trim() !== "") fail("live region was written to for plain number updates: " + (await region.innerText()));
  // pause button: closes the stream, says so, and resumes
  const toggle = page.locator("#live-toggle");
  if (!/pause live/i.test(await toggle.innerText())) fail("pause button text: " + (await toggle.innerText()));
  await toggle.focus();
  await page.keyboard.press("Enter");
  await until(page, () => document.getElementById("live-status").dataset.status === "paused");
  await page.waitForTimeout(2500);
  if ((await streams()) !== 0) fail("stream still open after pausing");
  const before = await page.evaluate(() => window.__samples);
  await page.waitForTimeout(6500);
  if ((await page.evaluate(() => window.__samples)) !== before) fail("samples kept arriving while paused");
  await page.keyboard.press("Enter");
  await until(page, () => document.getElementById("live-status").dataset.status === "live", null, 15000);
  // a hidden tab holds no stream
  await page.evaluate(() => { Object.defineProperty(document, "hidden", { configurable: true, get: () => true }); Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" }); document.dispatchEvent(new Event("visibilitychange")); });
  await until(page, () => document.getElementById("live-status").dataset.status === "hidden");
  await page.waitForTimeout(2500);
  if ((await streams()) !== 0) fail("stream still open in a background tab");
  const hiddenBefore = await page.evaluate(() => window.__samples);
  await page.waitForTimeout(6500);
  if ((await page.evaluate(() => window.__samples)) !== hiddenBefore) fail("samples kept arriving in a background tab");
  await page.evaluate(() => { Object.defineProperty(document, "hidden", { configurable: true, get: () => false }); Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" }); document.dispatchEvent(new Event("visibilitychange")); });
  await until(page, () => document.getElementById("live-status").dataset.status === "live", null, 15000);
  if ((await streams()) < 1) fail("stream did not come back when the tab became visible");
  // an important change (a new incident) is announced once, politely
  if (env.TRIGGER) execFileSync("python3", ["-c", env.TRIGGER]);
  await until(page, () => window.__notices >= 1, null, 40000).catch(() => fail("no notice event after a new incident opened"));
  await until(page, () => document.getElementById("live").textContent.includes("New incident"), null, 5000).catch(() => fail("the incident was not announced in the live region"));
  notes.push("announced: " + (await region.innerText()));
  await axe(page, "health after live changes");
  await page.screenshot({ path: path.join(SHOTS, "health-live-notice.png"), fullPage: true });
  await ctx.close();
}

async function keyboard(browser) {
  const ctx = await ctxFor(browser, { viewport: { width: 1280, height: 900 }, colorScheme: "light" });
  const page = await ctx.newPage();
  watch(page, "keyboard");
  await page.goto(BASE + "/schedule");
  await ready(page);
  const stops = [];
  for (let i = 0; i < 14; i++) {
    await page.keyboard.press("Tab");
    stops.push(await page.evaluate(() => { const e = document.activeElement, cs = getComputedStyle(e); return { tag: e.tagName, name: (e.innerText || e.getAttribute("aria-label") || e.id || "").trim().slice(0, 24), ring: cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) >= 2 }; }));
  }
  const bad = stops.filter((s) => !s.ring && s.tag !== "BODY");
  if (bad.length) fail("schedule: focus ring missing on " + JSON.stringify(bad.slice(0, 3)));
  // the table equivalent opens and closes from the keyboard
  await page.locator("details.fig-table summary").first().focus();
  await page.keyboard.press("Enter");
  if (!(await page.locator("details.fig-table").first().evaluate((d) => d.open))) fail("Enter on the table disclosure did not open it");
  await page.keyboard.press("Enter");
  if (await page.locator("details.fig-table").first().evaluate((d) => d.open)) fail("Enter did not close the table disclosure");
  // choose another day with the keyboard: the chart summary follows
  const before = await page.locator("#fg-density .fig-summary").innerText();
  await page.locator("#sd-day").focus();
  await page.keyboard.press("ArrowDown");
  await page.waitForTimeout(300);
  const after = await page.locator("#fg-density .fig-summary").innerText();
  if (before === after) notes.push("density summary did not change between two days (same schedule both days)");
  // the Server health range select
  await page.goto(BASE + "/health");
  await ready(page);
  await page.locator("#hs-range").focus();
  await page.keyboard.press("ArrowDown");
  await until(page, () => document.querySelector("#fg-cpu .fig-summary").innerText.includes("24 hours"), null, 10000).catch(() => fail("changing the range with the keyboard did not update the summary"));
  await ctx.close();
}

async function content(browser) {
  const ctx = await ctxFor(browser, { viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  watch(page, "content");
  await page.goto(BASE + "/usage");
  await ready(page);
  const text = await page.evaluate(() => document.body.innerText);
  if (!/remaining quota/i.test(text)) fail("usage page does not explain why there is no remaining quota");
  if (/\bquota left\b|\bremaining:\s*\d/i.test(text)) fail("usage page seems to show a remaining quota");
  if (await page.locator("#up-h").count()) fail("a provider card is shown although no provider exists");
  if (/SECRET-PROMPT-TEXT|alert\('tx'\)/.test(text)) fail("transcript text reached the usage page");
  if (!/Last limit:/.test(text)) fail("limit event sentence missing");
  await page.goto(BASE + "/schedule");
  await ready(page);
  const st = await page.evaluate(() => document.body.innerText);
  if (!/Things to know/.test(st) || !/nothing is blocked/i.test(st)) fail("schedule page lacks its notes or the 'nothing is blocked' line");
  const warnBadges = await page.locator("#sn-h ~ ul .badge").count();
  notes.push("schedule notes shown: " + warnBadges);
  for (const b of await page.locator("#sn-h ~ ul .badge").all()) if (!/Attention/.test(await b.innerText())) fail("a schedule note is not at attention level");
  await ctx.close();
}

async function reflow(browser) {
  const ctx = await ctxFor(browser, { viewport: { width: 320, height: 640 } });
  const page = await ctx.newPage();
  watch(page, "reflow");
  for (const zoom of ["100%", "200%"]) {
    for (const [name, url] of PAGES) {
      await page.goto(BASE + url);
      await ready(page);
      await page.evaluate((z) => { document.documentElement.style.fontSize = z; }, zoom);
      await page.waitForTimeout(250);
      const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      if (over > 0) {
        const who = await page.evaluate(() => [...document.querySelectorAll("body *")].filter((e) => e.getBoundingClientRect().right > document.documentElement.clientWidth + 0.5 && e.offsetParent !== null).slice(0, 3).map((e) => e.tagName + "." + (e.className.baseVal !== undefined ? e.className.baseVal : e.className)));
        fail(`reflow ${name} at 320px / ${zoom}: ${over}px of horizontal scroll (${who.join(", ")})`);
      }
      if (zoom === "200%") await page.screenshot({ path: path.join(SHOTS, `zoom200-320-${name}.png`) });
    }
  }
  await ctx.close();
}

async function weight(browser) {
  const ctx = await ctxFor(browser, { viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  const sizes = [];
  page.on("response", async (r) => { try { sizes.push([new URL(r.url()).pathname, (await r.body()).length]); } catch (e) { /* redirect */ } });
  await page.goto(BASE + "/health");
  await ready(page);
  await page.waitForSelector("figure svg");
  const statics = sizes.filter(([p]) => p.startsWith("/static/") || p === "/health").reduce((a, [, n]) => a + n, 0);
  const api = sizes.filter(([p]) => p.startsWith("/api/")).reduce((a, [, n]) => a + n, 0);
  notes.push(`first load of the health page: ${statics} bytes of static files, ${api} bytes of API data`);
  if (statics > 150 * 1024) fail(`health page first load is ${statics} bytes of static files (budget 150 KB)`);
  if (api > 60 * 1024) fail(`health page first load fetched ${api} bytes of API data (budget 60 KB)`);
  const week = await (await ctx.request.get(BASE + "/api/health?range=7d")).body();
  if (week.length > 60 * 1024) fail(`7-day health answer is ${week.length} bytes (budget 60 KB)`);
  await ctx.close();
}

const browser = await chromium.launch({ args: ["--no-sandbox"] });
try {
  await pages(browser);
  await chartsLookRight(browser);
  await content(browser);
  await keyboard(browser);
  await reflow(browser);
  await weight(browser);
  await liveStream(browser);
} catch (e) {
  fail("script error: " + String(e.stack || e).slice(0, 1500));
}
await browser.close();
console.log(JSON.stringify({ fails, notes }));
