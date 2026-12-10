// Browser tests for stage 5 (installing): catalog notice, form with dry-run preview and password, the test message,
// the copy-ready prompt and the update page; light desktop and dark 320px, each with axe.
// Usage: node e2e_install.mjs   with PANEL_URL, PANEL_LINK, PW_DIR, AXE_JS, SHOTS
import fs from "node:fs";
import path from "node:path";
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
const PASSWORD = "e2e correct horse battery";

async function ready(page) {
  await page.waitForSelector("h1", { timeout: 15000 });
  await page.waitForLoadState("networkidle");
  await page.waitForFunction(() => !document.body.innerText.includes("Loading..."), null, { timeout: 15000 });
}

async function axe(page, label) {
  await page.evaluate(axeSource);
  const res = await page.evaluate(async () => await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"] } }));
  for (const v of res.violations) fail(`axe ${label}: ${v.id} (${v.impact}) ${v.help} -> ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
  const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (wide > 1) fail(`${label}: horizontal scroll of ${wide}px`);
}

function watch(page, label) {
  page.on("console", (m) => {
    const t = m.text();
    if (/status of 40[039]/.test(t)) return; // refusals the scenario provokes on purpose
    if (m.type() === "error" || /Content Security Policy|violat/i.test(t)) fail(`console ${label}: ${t.slice(0, 200)}`);
  });
  page.on("pageerror", (e) => fail(`pageerror ${label}: ${String(e).slice(0, 200)}`));
  page.on("dialog", async (d) => { fail(`browser dialog on ${label}: ${d.message()}`); await d.dismiss(); });
}

async function signIn(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1000, height: 900 } });
  const page = await ctx.newPage();
  await page.goto(env.PANEL_LINK);
  await page.waitForSelector("button.btn-primary");
  await page.click("button.btn-primary");
  await page.waitForSelector("#su-pw");
  await page.fill("#su-pw", PASSWORD);
  await page.fill("#su-again", PASSWORD);
  await page.click("button[type=submit]");
  await page.waitForURL(BASE + "/");
  const state = await ctx.storageState();
  await ctx.close();
  return state;
}

async function open(browser, state, scheme, vp) {
  const ctx = await browser.newContext({ storageState: state, viewport: vp, colorScheme: scheme, permissions: ["clipboard-read", "clipboard-write"] });
  const page = await ctx.newPage();
  const tag = `${scheme}-${vp.width}`;
  watch(page, tag);
  const shot = (n) => page.screenshot({ path: path.join(SHOTS, `${tag}-${n}.png`), fullPage: true });
  return { ctx, page, tag, shot };
}

const focused = (page, id) => page.waitForFunction((i) => document.activeElement && document.activeElement.id === i, id, { timeout: 5000 }).then(() => true, () => false);

async function formInstall(page, tag, shot, id, name, fill) {
  await page.goto(BASE + "/catalog");
  await ready(page);
  await page.locator("summary", { hasText: name }).click();
  await axe(page, `${tag} catalog entry`);
  await shot(`catalog-${id}`);
  await page.getByRole("link", { name: `Set up ${name}` }).press("Enter");
  await page.getByRole("heading", { level: 1, name: `Set up ${name}` }).waitFor();
  await ready(page);
  await axe(page, `${tag} form`);
  await shot(`form-${id}`);
  await fill(page);
  await page.getByRole("button", { name: "Show what will change" }).press("Enter");
  await page.locator("#in-plan").waitFor();
  if (!(await focused(page, "in-plan"))) fail(`${tag}: focus did not go to the preview`);
  const text = await page.locator("section", { has: page.locator("#in-plan") }).innerText();
  for (const w of [`# ai-playbook:${id}`, `playbooks/${id}/code/`, "Network access", "Data it keeps", "Nothing has been changed yet."]) if (!text.includes(w)) fail(`${tag}: preview lacks "${w}"`);
  await axe(page, `${tag} preview`);
  await shot(`preview-${id}`);
  await page.getByRole("button", { name: `Install ${name}` }).click();
  const dlg = page.getByRole("dialog", { name: "Confirm with your password" });
  await dlg.waitFor();
  await page.fill("#reauth-pw", PASSWORD);
  await page.getByRole("button", { name: "Confirm", exact: true }).click();
  await page.locator("#in-done").waitFor();
  if (!(await focused(page, "in-done"))) fail(`${tag}: focus did not go to the result`);
  await axe(page, `${tag} installed`);
  await shot(`done-${id}`);
}

const browser = await chromium.launch({ args: ["--no-sandbox"] });
try {
  const state = await signIn(browser);

  // --- light, desktop: form with an error first, install, test message ---------------------------------------
  let s = await open(browser, state, "light", { width: 1000, height: 900 });
  await s.page.goto(BASE + "/catalog");
  await ready(s.page);
  await s.page.getByText("A newer version is available for 1 installed playbook(s)").waitFor();
  await formInstall(s.page, s.tag, s.shot, "uptime", "Uptime alerts", async (page) => {
    await page.getByRole("button", { name: "Show what will change" }).click();
    await page.locator("#in-errors").waitFor();
    if (!(await focused(page, "in-errors"))) fail(`${s.tag}: focus did not go to the form error`);
    if ((await page.locator("#in-TARGETS").getAttribute("aria-invalid")) !== "true") fail(`${s.tag}: TARGETS not marked invalid`);
    await axe(page, `${s.tag} form error`);
    await page.fill("#in-TARGETS", "https://example.test");
  });
  await s.page.getByRole("button", { name: "Send a test message: telegram" }).click();
  await s.page.locator("main").getByText(/Test message sent/).waitFor();
  await s.page.getByRole("link", { name: "Open the playbook" }).click();
  await s.page.waitForURL(BASE + "/playbooks/uptime");
  // the update page
  await s.page.goto(BASE + "/install/expiry-watch");
  await ready(s.page);
  const upd = await s.page.locator("#in-update-text").inputValue();
  if (!upd.includes("0.0.1") || !upd.includes("ask before")) fail(`${s.tag}: update prompt is wrong: ${upd}`);
  await axe(s.page, `${s.tag} update`);
  await s.shot("update");
  await s.ctx.close();

  // --- dark, 320px: the prompt, then a second form install ------------------------------------------------------
  s = await open(browser, state, "dark", { width: 320, height: 720 });
  await s.page.goto(BASE + "/install/ci-triage");
  await ready(s.page);
  await s.page.getByText("This one cannot be installed from here:").waitFor();
  if (await s.page.locator("input[type=password]").count()) fail(`${s.tag}: a secret field on the prompt page`);
  await s.page.fill("#in-REPOS", "me/app");
  await s.page.getByRole("button", { name: "Create the install request" }).click();
  await s.page.locator("#in-prompt-text").waitFor();
  const prompt = await s.page.locator("#in-prompt-text").inputValue();
  for (const w of ["REPOS=me/app", "aipb secret set ci-triage GITHUB_TOKEN", "github.com/kuralayusha/ai-playbooks"]) if (!prompt.includes(w)) fail(`${s.tag}: prompt lacks ${w}`);
  await s.page.getByRole("button", { name: "Copy" }).click();
  await s.page.locator("main").getByText(/^(Copied\.|The text is selected)/).waitFor();
  await axe(s.page, `${s.tag} prompt`);
  await s.shot("prompt");
  await formInstall(s.page, s.tag, s.shot, "reminders", "Reminders", async () => {});
  await s.ctx.close();
  notes.push("install scenario ran in light (desktop) and dark (320px)");
} catch (e) {
  fail("script error: " + String(e).slice(0, 600));
}
await browser.close();
console.log(JSON.stringify({ fails, notes }));
