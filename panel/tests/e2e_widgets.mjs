// Browser tests for stage 6: playbook `panel` blocks and sandboxed widget extensions. Playwright (chromium) plus axe-core,
// as test tooling only. Usage: node e2e_widgets.mjs  with PANEL_URL, COOKIE, PW_DIR, AXE_JS, SHOTS, IDS (comma separated)
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const env = process.env;
const require = createRequire(path.join(env.PW_DIR, "package.json"));
const { chromium } = require("playwright");
const axeSource = fs.readFileSync(env.AXE_JS, "utf8");
const BASE = env.PANEL_URL;
const SHOTS = env.SHOTS;
const IDS = env.IDS.split(",");
fs.mkdirSync(SHOTS, { recursive: true });
const fails = [], notes = [];
const fail = (m) => fails.push(m);
const COOKIE = { name: "aipb_session", value: env.COOKIE, domain: "127.0.0.1", path: "/", httpOnly: true, sameSite: "Strict" };
const SHOOT = new Set(["uptime", "server-watch", "bills-deadlines", "disk-janitor", "diary", "reminders", "weekly-review"]);

async function until(page, fn, arg, timeout = 15000) {
  const end = Date.now() + timeout;
  for (;;) {
    if (await page.evaluate(fn, arg)) return true;
    if (Date.now() > end) throw new Error("timed out waiting for: " + fn.toString().slice(0, 90));
    await page.waitForTimeout(100);
  }
}

async function axe(page, label) {
  await page.evaluate(axeSource);
  const res = await page.evaluate(async () => await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"] } }));
  for (const v of res.violations) fail(`axe ${label}: ${v.id} (${v.impact}) ${v.help} -> ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
}

function watch(page, label) {
  // The hostile extension's blocked attempts are reported by the browser as CSP errors: expected, counted apart.
  page.on("console", (m) => {
    const text = m.text();
    if (/Refused to frame|exfil|api\/overview|Content Security Policy.*(data:|connect|img)|sandbox|XMLHttpRequest|sendBeacon/i.test(text)) return;
    if (m.type() === "error" || /Content Security Policy|violat/i.test(text)) fail(`console ${label}: ${text.slice(0, 250)}`);
  });
  page.on("pageerror", (e) => { if (!/exfil/.test(String(e))) fail(`pageerror ${label}: ${String(e).slice(0, 200)}`); });
  page.on("dialog", async (d) => { fail(`a script dialog opened on ${label}: ${d.message()}`); await d.dismiss(); });
}

async function open(page, id) {
  await page.goto(`${BASE}/playbooks/${id}`);
  await page.waitForSelector("h1", { timeout: 15000 });
  await page.waitForSelector(".panel-block .widget", { timeout: 15000 });
  await page.waitForSelector("#pb-info", { timeout: 15000 });
  await until(page, () => !document.body.innerText.includes("Loading..."), null);
}

async function noSideScroll(page, label) {
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (over <= 1) return;
  const who = await page.evaluate(() => [...document.querySelectorAll("main *")].filter((e) => !e.closest("table.rt thead, .sr-only")).filter((e) => e.getBoundingClientRect().right > document.documentElement.clientWidth + 1 || e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 0)
    .slice(0, 6).map((e) => e.tagName + "." + e.getAttribute("class") + " " + Math.round(e.getBoundingClientRect().width) + " in " + (e.closest("[data-type]") ? e.closest("[data-type]").dataset.type : e.closest("section") ? e.closest("section").getAttribute("aria-labelledby") : "?")));
  fail(`${label}: ${over}px horizontal scroll: ${who.join(" | ")}`);
}

async function everyBlock(browser) {
  for (const scheme of ["light", "dark"]) {
    for (const [vpName, viewport] of [["mobile", { width: 390, height: 844 }], ["desktop", { width: 1280, height: 900 }]]) {
      const ctx = await browser.newContext({ viewport, colorScheme: scheme });
      await ctx.addCookies([COOKIE]);
      const page = await ctx.newPage();
      watch(page, `${scheme}/${vpName}`);
      for (const id of IDS) {
        const label = `${id} ${scheme} ${vpName}`;
        await open(page, id);
        if ((await page.locator("h1").count()) !== 1) fail(`${label}: not exactly one h1`);
        const dup = await page.evaluate(() => { const ids = [...document.querySelectorAll("[id]")].map((e) => e.id); return ids.filter((x, i) => ids.indexOf(x) !== i); });
        if (dup.length) fail(`${label}: duplicate ids ${dup.slice(0, 5)}`);
        if (await page.locator(".panel-block img, .panel-block script").count()) fail(`${label}: hostile markup became elements`);
        if (id === "uptime") await page.waitForTimeout(2500);   // the extension frame
        await noSideScroll(page, label);
        await axe(page, label);
        if (SHOOT.has(id)) await page.screenshot({ path: path.join(SHOTS, `widgets-${id}-${scheme}-${vpName}.png`), fullPage: true });
      }
      await ctx.close();
    }
  }
}

async function behaviour(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: "light" });
  await ctx.addCookies([COOKIE]);
  const page = await ctx.newPage();
  watch(page, "behaviour");

  await open(page, "reminders");
  const text = await page.locator(".panel-block").innerText();
  if (!text.includes("does not support the widget type")) fail("unknown widget type is not shown as unsupported");

  await open(page, "uptime");
  if (!(await page.locator('[data-type="series"] svg[role=img]').count())) fail("uptime: no response time chart");
  if (!(await page.locator('[data-type="series"] details.fig-table').count())) fail("uptime: chart without a table");
  const table = await page.locator('[data-type="table"]').innerText();
  if (/hunter2pass|abcd1234/.test(table)) fail("uptime: a password or token from a target address is shown");

  // the extension: no way out, only the declared source, badge, sandbox
  const frameEl = page.locator('[data-ext="my-view"] iframe');
  await frameEl.scrollIntoViewIfNeeded();
  if ((await frameEl.getAttribute("sandbox")) !== "allow-scripts") fail("extension frame sandbox is not exactly allow-scripts");
  if (!(await page.locator('[data-ext="my-view"] .tag').count())) fail("extension has no custom badge");
  const inner = page.frameLocator('[data-ext="my-view"] iframe').locator("#root");
  let said = "";
  const end = Date.now() + 8000;
  while (Date.now() < end) {
    said = await inner.textContent({ timeout: 1000 }).catch(() => said);
    if (/undeclared=/.test(said) && /data=/.test(said) && /fetch=/.test(said) && /api=/.test(said) && /img=/.test(said)) break;
    await page.waitForTimeout(100);
  }
  notes.push("extension reported: " + said);
  for (const want of ["parentdom=blocked", "topdom=blocked", "cookie=blocked", "storage=blocked", "origin=null", "fetch=blocked", "api=blocked", "img=blocked", "xhr=blocked", "data=targets", "rows=yes", "undeclared=blocked"])
    if (!said.includes(want)) fail(`extension: expected ${want}`);
  if (/REACHED/.test(said)) fail("extension reached something it must not");
  await page.waitForTimeout(2500);   // its attempt to navigate away
  const frames = page.frames().map((f) => f.url());
  if (frames.some((u) => u.includes("exfil"))) fail("extension navigated its frame outside: " + frames);
  if (!page.url().startsWith(BASE)) fail("extension moved the panel page");

  // keyboard: run an action that needs no confirmation
  const check = page.locator('button[data-action="check-now"]');
  await check.focus();
  await page.keyboard.press("Enter");
  await page.waitForSelector(".widget-actions [role=status], .widget-actions [role=alert]", { timeout: 20000 });
  const result = await page.locator(".widget-actions").innerText();
  if (!/finished/.test(result)) fail("check now: " + result);

  // an action with confirmation: focus goes to the confirm button, cancel gives it back
  await open(page, "server-watch");
  await open(page, "security-digest");
  const run = page.locator('button[data-action="check-now"]');
  await run.focus();
  await page.keyboard.press("Enter");
  const confirmBox = page.locator(".widget-actions [role=group]");
  await confirmBox.waitFor({ timeout: 5000 });
  // the focus moves in an effect, one frame after the box is drawn
  await until(page, () => !!document.activeElement.closest(".widget-actions [role=group]"), null, 3000).catch(() => fail("confirm: focus did not move into the confirmation"));
  await axe(page, "confirm box");
  await page.screenshot({ path: path.join(SHOTS, "widgets-confirm.png") });
  await confirmBox.getByRole("button", { name: "Cancel" }).click();
  if (!(await page.evaluate(() => document.activeElement.getAttribute("data-action") === "check-now"))) fail("confirm: focus not returned after cancel");
  await ctx.close();

  // 320 px and 200% text
  const small = await browser.newContext({ viewport: { width: 320, height: 700 } });
  await small.addCookies([COOKIE]);
  const p2 = await small.newPage();
  watch(p2, "320px");
  for (const id of ["uptime", "bills-deadlines", "server-watch", "weekly-review", "page-watch"]) {
    await open(p2, id);
    await noSideScroll(p2, `${id} 320px`);
    await p2.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    await p2.waitForTimeout(200);
    await noSideScroll(p2, `${id} 320px 200%`);
  }
  await small.close();

}

const browser = await chromium.launch();
try {
  await everyBlock(browser);
  await behaviour(browser);
} catch (e) {
  fail("exception: " + (e && e.stack || e));
}
await browser.close();
console.log(JSON.stringify({ fails, notes }));
