// Browser tests for the panel: Playwright (chromium) plus axe-core, used as test tooling only (never part of the panel).
// Usage: node e2e.mjs   with PANEL_URL, PANEL_LINK, PW_DIR (folder holding node_modules/playwright), AXE_JS, SHOTS, MODE
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const env = process.env;
const require = createRequire(path.join(env.PW_DIR, "package.json"));
const { chromium } = require("playwright");
const axeSource = fs.readFileSync(env.AXE_JS, "utf8");
const BASE = env.PANEL_URL;
const SHOTS = env.SHOTS;
const MODE = env.MODE || "full";
fs.mkdirSync(SHOTS, { recursive: true });

const fails = [], notes = [], shots = [];
const fail = (m) => fails.push(m);
const PASSWORD = "e2e correct horse battery";
const ROUTES = [["overview", "/"], ["channels", "/channels"], ["channel-telegram", "/channels/telegram"], ["playbooks", "/playbooks"],
  ["playbook-hello", "/playbooks/hello"], ["playbook-approver", "/playbooks/approver"], ["catalog", "/catalog"], ["history", "/history?since=30d"], ["account", "/account"]];
const iconRefs = new Set();

async function ready(page) {
  await page.waitForSelector("h1", { timeout: 15000 });
  await page.waitForLoadState("networkidle");
  await page.waitForFunction(() => !document.body.innerText.includes("Loading...") && !document.body.innerText.includes("Yükleniyor"), null, { timeout: 15000 });
}

async function axe(page, label) {
  await page.evaluate(axeSource);
  const res = await page.evaluate(async () => await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"] } }));
  for (const v of res.violations) fail(`axe ${label}: ${v.id} (${v.impact}) ${v.help} -> ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
  return res;
}

function watch(page, label) {
  page.on("console", (m) => {
    const t = m.text();
    if (m.type() === "error" || /Content Security Policy|violat/i.test(t)) {
      if (/status of 40[13]/.test(t) && label.includes("login")) return;  // the login screens ask for a session first
      fail(`console ${label}: ${t.slice(0, 200)}`);
    }
  });
  page.on("pageerror", (e) => fail(`pageerror ${label}: ${String(e).slice(0, 200)}`));
  page.on("dialog", async (d) => { fail(`dialog opened on ${label}: ${d.message()}`); await d.dismiss(); });
}

async function login(browser) {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, colorScheme: "light" });
  const page = await ctx.newPage();
  watch(page, "login-flow");
  await page.goto(env.PANEL_LINK);
  await page.waitForSelector("button.btn-primary");
  if (new URL(page.url()).pathname !== "/login") fail("the one-time token stays in the address bar: " + page.url());
  await axe(page, "login-link page");
  await page.screenshot({ path: path.join(SHOTS, "login-link.png") });
  await page.click("button.btn-primary");
  await page.waitForSelector("#su-pw");
  await axe(page, "set-password page");
  await page.fill("#su-pw", PASSWORD);
  await page.fill("#su-again", PASSWORD + "x");
  await page.click("button[type=submit]");
  const err = page.locator("#login-err");
  await err.waitFor();
  if ((await err.getAttribute("role")) !== "alert") fail("error box has no role=alert");
  if (!(await page.evaluate(() => document.activeElement && document.activeElement.id === "login-err"))) fail("focus did not move to the first error");
  if ((await page.getAttribute("#su-again", "aria-describedby")) !== "login-err") fail("field not tied to its error with aria-describedby");
  await page.screenshot({ path: path.join(SHOTS, "set-password-error.png") });
  await page.fill("#su-again", PASSWORD);
  await page.click("button[type=submit]");
  await page.waitForURL(BASE + "/");
  await ready(page);
  const state = await ctx.storageState();
  await ctx.close();
  return state;
}

async function loginPageAgain(browser) {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const page = await ctx.newPage();
  watch(page, "login-password");
  await page.goto(BASE + "/");
  await page.waitForURL(BASE + "/login");
  await page.waitForSelector("#login-pw");
  await axe(page, "login page");
  await page.fill("#login-pw", "wrong password here");
  await page.click("button[type=submit]");
  await page.locator("#login-err").waitFor();
  await page.screenshot({ path: path.join(SHOTS, "login-wrong.png") });
  await page.fill("#login-pw", PASSWORD);
  await page.click("button[type=submit]");
  await page.waitForURL(BASE + "/", { timeout: 15000 }).catch(() => fail("password sign-in did not reach the overview (back-off?)"));
  await ctx.close();
}

async function pages(browser, state) {
  for (const scheme of ["light", "dark"]) {
    for (const [vpName, vp] of [["mobile", { width: 390, height: 844 }], ["desktop", { width: 1280, height: 800 }]]) {
      const ctx = await browser.newContext({ storageState: state, viewport: vp, colorScheme: scheme, locale: env.LOCALE || "en-US" });
      const page = await ctx.newPage();
      watch(page, `${scheme}/${vpName}`);
      for (const [name, url] of ROUTES) {
        await page.goto(BASE + url);
        await ready(page);
        const label = `${name} ${scheme} ${vpName}`;
        const hs = await page.locator("h1").count();
        if (hs !== 1) fail(`${label}: ${hs} h1 elements`);
        for (const l of ["banner", "main", "navigation"]) if ((await page.getByRole(l).count()) < 1) fail(`${label}: no ${l} landmark`);
        const lang = await page.evaluate(() => document.documentElement.lang);
        if (lang !== (env.EXPECT_LANG || "en")) fail(`${label}: html lang is ${lang}`);
        await axe(page, label);
        const file = path.join(SHOTS, `${scheme}-${vpName}-${name}.png`);
        await page.screenshot({ path: file, fullPage: true });
        shots.push(file);
        for (const b of await page.locator(".badge").all()) {
          if (!(await b.locator("svg").count()) || !(await b.innerText()).trim()) fail(`${label}: a status badge lacks its icon or its word`);
        }
        (await page.evaluate(() => [...document.querySelectorAll("use")].map((u) => u.getAttribute("href")))).forEach((h) => iconRefs.add(h));
        if (vpName === "mobile") {
          const small = await page.evaluate(() => [...document.querySelectorAll("button, select, input:not([type=hidden]), .nav-bottom a, .top a, .btn")].filter((e) => e.offsetParent !== null || getComputedStyle(e).position === "fixed")
            .map((e) => { const r = (e.type === "radio" || e.type === "checkbox") && e.closest("label") ? e.closest("label").getBoundingClientRect() : e.getBoundingClientRect(); return { n: (e.innerText || e.getAttribute("aria-label") || e.tagName).slice(0, 30), w: Math.round(r.width), h: Math.round(r.height) }; })
            .filter((x) => x.w < 44 || x.h < 44));
          if (small.length) fail(`${label}: targets under 44px: ${JSON.stringify(small.slice(0, 4))}`);
        }
      }
      await ctx.close();
    }
  }
}

async function reflow(browser, state) {
  const ctx = await browser.newContext({ storageState: state, viewport: { width: 320, height: 640 } });
  const page = await ctx.newPage();
  watch(page, "reflow");
  for (const zoom of ["100%", "200%"]) {
    for (const [name, url] of ROUTES) {
      await page.goto(BASE + url);
      await ready(page);
      await page.evaluate((z) => { document.documentElement.style.fontSize = z; }, zoom);
      const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      if (over > 0) {
        const who = await page.evaluate(() => [...document.querySelectorAll("body *")].filter((e) => e.getBoundingClientRect().right > document.documentElement.clientWidth + 0.5 && e.offsetParent !== null).slice(0, 3).map((e) => e.tagName + "." + e.className));
        fail(`reflow ${name} at 320px / ${zoom} text: ${over}px of horizontal scroll (${who.join(", ")})`);
      }
      if (zoom === "200%") await page.screenshot({ path: path.join(SHOTS, `zoom200-320-${name}.png`) });
    }
  }
  await ctx.close();
}

async function hostile(browser, state) {
  const ctx = await browser.newContext({ storageState: state, viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  watch(page, "hostile");
  await page.addInitScript(() => { window.__pwned = 0; });
  for (const url of ["/history?since=30d", "/channels/telegram", "/playbooks", "/playbooks/hello", "/", "/history?since=30d&kind=notification"]) {
    await page.goto(BASE + url);
    await ready(page);
    const text = await page.evaluate(() => document.body.innerText);
    if (!text.includes("<script>alert") && !text.includes("<img src=x onerror")) fail(`hostile ${url}: the payload text is not visible as text`);
    const created = await page.evaluate(() => ({ img: document.querySelectorAll("main img").length, svgOnload: document.querySelectorAll("main svg[onload]").length,
      scripts: [...document.querySelectorAll("main script")].length, handlers: [...document.querySelectorAll("main *")].filter((e) => [...e.attributes].some((a) => /^on/i.test(a.name))).length,
      anchors: [...document.querySelectorAll("main a")].filter((a) => /^javascript:/i.test(a.getAttribute("href") || "")).length }));
    if (created.img || created.svgOnload || created.scripts || created.handlers || created.anchors) fail(`hostile ${url}: markup was created from text ${JSON.stringify(created)}`);
    if (await page.evaluate(() => window.__pwned)) fail(`hostile ${url}: script ran`);
  }
  const text = await page.evaluate(() => document.body.innerText);
  if (/‮/.test(text)) fail("bidi override character reached the page");
  await ctx.close();
}

async function keyboard(browser, state) {
  const ctx = await browser.newContext({ storageState: state, viewport: { width: 1280, height: 800 }, colorScheme: "light" });
  const page = await ctx.newPage();
  watch(page, "keyboard");
  await page.goto(BASE + "/");
  await ready(page);
  await page.keyboard.press("Tab");
  const first = await page.evaluate(() => ({ cls: document.activeElement.className, top: Math.round(document.activeElement.getBoundingClientRect().top) }));
  if (!first.cls.includes("skip-link")) fail("first Tab stop is not the skip link: " + JSON.stringify(first));
  if (first.top < 0) fail("skip link is not visible when focused");
  await page.keyboard.press("Enter");
  if (!(await page.evaluate(() => document.activeElement.id === "main"))) fail("skip link did not move focus to main");
  // walk the page with Tab: every stop must show a visible focus ring
  await page.goto(BASE + "/");
  await ready(page);
  const stops = [];
  for (let i = 0; i < 18; i++) {
    await page.keyboard.press("Tab");
    stops.push(await page.evaluate(() => {
      const e = document.activeElement, cs = getComputedStyle(e);
      return { tag: e.tagName, name: (e.innerText || e.getAttribute("aria-label") || e.getAttribute("title") || "").trim().slice(0, 24), ring: cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) >= 2 };
    }));
  }
  const bad = stops.filter((s) => !s.ring && s.tag !== "BODY");
  if (bad.length) fail("focus ring missing on: " + JSON.stringify(bad.slice(0, 3)));
  notes.push("tab order: " + stops.slice(0, 10).map((s) => s.name || s.tag).join(" > "));
  // navigate with the keyboard: focus lands on the new page heading
  await page.goto(BASE + "/");
  await ready(page);
  await page.getByRole("navigation", { name: /main/i }).first().getByRole("link", { name: /channels/i }).focus();
  await page.keyboard.press("Enter");
  await page.waitForURL(BASE + "/channels");
  await ready(page);
  if (!(await page.evaluate(() => document.activeElement.id === "page-title"))) fail("focus did not move to the heading after navigation");
  if ((await page.title()).indexOf("Channels") < 0) fail("document title not updated: " + (await page.title()));
  // theme switch: keyboard only, saved across a reload
  const toggle = page.getByRole("button", { name: /dark theme/i });
  await toggle.focus();
  const before = await toggle.getAttribute("aria-pressed");
  await page.keyboard.press("Enter");
  const after = await toggle.getAttribute("aria-pressed");
  if (before === after) fail("theme toggle did not change aria-pressed");
  const saved = await page.evaluate(() => document.documentElement.getAttribute("data-theme"));
  await page.reload();
  await ready(page);
  if ((await page.evaluate(() => document.documentElement.getAttribute("data-theme"))) !== saved) fail("theme choice not kept after reload");
  await axe(page, "after theme switch");
  // history: change a filter with the keyboard, and page forward
  await page.goto(BASE + "/history?since=30d");
  await ready(page);
  await page.locator("#h-kind").focus();
  await page.keyboard.press("ArrowDown");
  await page.waitForTimeout(400);
  await ready(page);
  const rows = await page.locator("table tbody tr").count();
  notes.push("history rows after choosing a kind with the keyboard: " + rows);
  await ctx.close();
}

async function signOutAndRevoke(browser, state) {
  const ctx = await browser.newContext({ storageState: state, viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  watch(page, "account");
  await page.goto(BASE + "/account");
  await ready(page);
  await page.getByRole("button", { name: /sign out/i }).first().click();
  await page.waitForURL(BASE + "/login");
  await page.goto(BASE + "/channels");
  await page.waitForURL(BASE + "/login");
  await ctx.close();
}

async function spriteCheck(browser, state) {
  const ctx = await browser.newContext({ storageState: state });
  const r = await ctx.request.get(BASE + "/static/sprite.svg");
  const text = await r.text();
  for (const h of iconRefs) {
    const id = h.split("#")[1];
    if (!text.includes(`id="${id}"`)) fail(`icon ${id} is used but not in the sprite`);
  }
  notes.push(`${iconRefs.size} distinct icons used, all in the sprite`);
  await ctx.close();
}

async function passwordState(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const p = await ctx.newPage();
  await p.goto(BASE + "/login");
  await p.fill("#login-pw", PASSWORD);
  await p.click("button[type=submit]");
  await p.waitForURL(BASE + "/", { timeout: 15000 });
  const st = await ctx.storageState();
  await ctx.close();
  return st;
}

const browser = await chromium.launch({ args: ["--no-sandbox"] });
try {
  if (MODE === "full") {
    const first = await login(browser);
    await loginPageAgain(browser);
    const state = await passwordState(browser);
    await pages(browser, state);
    await reflow(browser, state);
    await hostile(browser, state);
    await keyboard(browser, state);
    await spriteCheck(browser, state);
    await signOutAndRevoke(browser, first);
  } else if (MODE === "lang") {
    await pages(browser, await passwordState(browser));
  }
} catch (e) {
  fail("script error: " + String(e).slice(0, 400));
}
await browser.close();
console.log(JSON.stringify({ fails, notes, shots }));
