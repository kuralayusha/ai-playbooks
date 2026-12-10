// Browser tests for stage 3 (controls): pause/undo, schedule editor, route, settings form, write-only secrets, the password
// dialog, channel test/removal, and the change log. Playwright and axe-core are test tooling only.
// Usage: node e2e_controls.mjs   with PANEL_URL, PANEL_LINK, PW_DIR, AXE_JS, SHOTS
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
const SECRET = "e2e-brand-new-secret-8123";

async function ready(page) {
  await page.waitForSelector("h1", { timeout: 15000 });
  await page.waitForLoadState("networkidle");
  await page.waitForFunction(() => !document.body.innerText.includes("Loading..."), null, { timeout: 15000 });
}

async function axe(page, label) {
  await page.evaluate(axeSource);
  const res = await page.evaluate(async () => await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"] } }));
  for (const v of res.violations) fail(`axe ${label}: ${v.id} (${v.impact}) ${v.help} -> ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
}

function watch(page, label) {
  page.on("console", (m) => {
    const t = m.text();
    // the one wrong password on purpose answers 403; nothing else may be an error
    if (/status of 40[039]/.test(t) || /status of 429/.test(t)) return;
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

async function live(page) { return (await page.locator("#live").innerText()).trim(); }

async function scenario(browser, state, scheme, vp, first) {
  const tag = `${scheme}-${vp.width}`;
  const ctx = await browser.newContext({ storageState: state, viewport: vp, colorScheme: scheme });
  const page = await ctx.newPage();
  watch(page, tag);
  const shot = (n) => page.screenshot({ path: path.join(SHOTS, `${tag}-${n}.png`), fullPage: true });

  // --- pause with the keyboard, then undo ---------------------------------------------------------------
  await page.goto(BASE + "/playbooks/hello");
  await ready(page);
  const pause = page.getByRole("button", { name: "Pause", exact: true });
  await pause.focus();
  await page.keyboard.press("Enter");
  await page.locator("main").getByText("is paused. Runs are skipped").waitFor();
  await page.getByRole("button", { name: "Resume", exact: true }).waitFor({ timeout: 5000 }).catch(() => fail(`${tag}: the Pause button did not become Resume`));
  await page.locator(".badge", { hasText: "Paused" }).first().waitFor({ timeout: 5000 }).catch(() => fail(`${tag}: no Paused badge after pausing`));
  await axe(page, `${tag} paused`);
  await shot("paused");
  await page.locator(".pause-ctl").getByRole("button", { name: "Undo" }).click();
  await page.locator(".pause-ctl").getByText("Undone.").waitFor();
  await page.getByRole("button", { name: "Pause", exact: true }).waitFor();

  // --- schedule editor ------------------------------------------------------------------------------------
  await page.getByLabel("How often").selectOption("weekdays");
  await page.getByLabel("Time (server time)").fill("08:30");
  await page.locator(".sch-preview code", { hasText: "30 8 * * 1-5" }).waitFor({ timeout: 5000 }).catch(() => fail(`${tag}: preview does not show the cron expression`));
  const runs = await page.locator(".sch-preview ol li").count();
  if (runs !== 5) fail(`${tag}: the preview shows ${runs} runs, not 5`);
  await axe(page, `${tag} schedule preview`);
  await shot("schedule-preview");
  await page.getByRole("button", { name: "Save schedule" }).click();
  await page.locator("main").getByText("Schedule saved: 30 8 * * 1-5").waitFor();
  // advanced + a bad expression: a reason, and saving is not possible
  await page.getByLabel("How often").selectOption("advanced");
  await page.getByLabel("Cron expression").fill("61 * * * *");
  await page.locator(".sch-preview [role=alert]").waitFor();
  if (!(await page.getByRole("button", { name: "Save schedule" }).isDisabled())) fail(`${tag}: a bad cron can be saved`);
  if ((await page.getByLabel("Cron expression").getAttribute("aria-describedby")) !== "sch-prev-hello") fail(`${tag}: cron field not tied to its preview`);
  await axe(page, `${tag} schedule error`);
  await shot("schedule-error");
  await page.getByRole("button", { name: /Back to the playbook's own schedule/ }).click();
  await page.locator("main").getByText(/Back to the playbook's own schedule: \*\/15/).first().waitFor();
  await page.locator("main").getByText("Schedule saved").waitFor({ state: "detached" }).catch(() => {});

  // --- route -------------------------------------------------------------------------------------------------
  await page.getByLabel("Never notify me").check();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await page.locator("main").getByText("Notification setting saved.").waitFor();
  await axe(page, `${tag} route off`);
  await shot("route-off");
  const route = page.locator("section", { has: page.locator("#pb-route") });
  await route.getByRole("button", { name: "Undo" }).click();
  await route.getByText("Undone.").waitFor();

  // --- settings form --------------------------------------------------------------------------------------------
  const greeting = page.getByLabel("GREETING");
  const old = await greeting.inputValue();
  await greeting.fill("x".repeat(501));
  await page.getByRole("button", { name: "Save settings" }).click();
  const box = page.locator("#set-err-hello");
  await box.waitFor();
  if (!(await page.evaluate(() => document.activeElement && document.activeElement.id === "set-err-hello"))) fail(`${tag}: focus did not go to the settings error`);
  if ((await greeting.getAttribute("aria-describedby")) !== "set-err-hello" || (await greeting.getAttribute("aria-invalid")) !== "true") fail(`${tag}: invalid field not tied to the error`);
  await axe(page, `${tag} settings error`);
  await shot("settings-error");
  await greeting.fill(old + " there");
  await page.getByRole("button", { name: "Save settings" }).click();
  await page.locator("main").getByText(/Settings saved \(1 changed\)/).waitFor();
  await page.locator("section", { has: page.locator("#pb-set") }).getByRole("button", { name: "Undo" }).click();
  await page.locator("main").getByText("Settings put back.").waitFor();

  // --- a secret: write-only, behind the password dialog --------------------------------------------------------------
  await page.getByRole("button", { name: "Replace TOKEN" }).click();
  await page.getByLabel(/New value/).fill(SECRET);
  const opener = page.getByRole("button", { name: "Save secret" });
  await opener.click();
  const dlg = page.getByRole("dialog", { name: "Confirm with your password" });
  await dlg.waitFor();
  if (!(await page.evaluate(() => document.activeElement && document.activeElement.id === "reauth-pw"))) fail(`${tag}: focus is not in the password field of the dialog`);
  await axe(page, `${tag} password dialog`);
  await shot("reauth-dialog");
  await page.keyboard.press("Escape");
  await dlg.waitFor({ state: "detached" });
  if (await page.locator("main").getByText("TOKEN saved.").count()) fail(`${tag}: cancelling the dialog saved the secret`);
  await page.getByRole("button", { name: "Save secret" }).click();
  await dlg.waitFor();
  await page.fill("#reauth-pw", "not the password at all");
  await page.getByRole("button", { name: "Confirm", exact: true }).click();
  await page.locator("main").getByText("The password was not right. Nothing was changed.").waitFor();
  await page.getByRole("button", { name: "Save secret" }).click();
  await dlg.waitFor();
  await page.fill("#reauth-pw", PASSWORD);
  await page.getByRole("button", { name: "Confirm", exact: true }).click();
  await page.locator("main").getByText("TOKEN saved.").waitFor();
  const body = await page.evaluate(() => document.body.innerText + document.documentElement.innerHTML);
  if (body.includes(SECRET)) fail(`${tag}: the secret is visible on the page after saving`);
  if (await page.locator("input[type=password]").count()) fail(`${tag}: a password field is left open after saving the secret`);
  await shot("secret-saved");

  // --- channel: test message, removal impact -----------------------------------------------------------------------------
  await page.goto(BASE + "/channels/telegram");
  await ready(page);
  if (first) {
    await page.getByRole("button", { name: "Send a test message" }).click();
    await page.locator("main").getByText(/Test message sent on Telegram/).waitFor();
    await page.waitForFunction(() => document.getElementById("live").innerText.includes("Test message sent"), null, { timeout: 3000 }).catch(() => fail(`${tag}: the result was not announced`));
  }
  await page.getByRole("button", { name: "Remove channel..." }).click();
  await page.locator("main").getByText(/route\(s\) or bundle\(s\) use this channel/).waitFor();
  await axe(page, `${tag} channel removal impact`);
  await shot("channel-remove");
  await page.getByRole("button", { name: "Remove Telegram" }).click();
  await page.getByRole("dialog").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("dialog").waitFor({ state: "detached" });
  if (!(await page.getByRole("button", { name: "Remove Telegram" }).count())) fail(`${tag}: focus/buttons lost after cancelling the removal`);
  if (await page.evaluate(() => document.activeElement && document.activeElement.tagName === "BODY")) fail(`${tag}: focus fell to the page body after closing the dialog`);

  // --- the change log ------------------------------------------------------------------------------------------------------
  await page.goto(BASE + "/account");
  await ready(page);
  const rows = await page.locator("table").last().locator("tbody tr").count();
  if (rows < 5) fail(`${tag}: the change log has only ${rows} rows`);
  const text = await page.evaluate(() => document.body.innerText);
  for (const w of ["Paused a playbook", "Changed a schedule", "Wrote a secret"]) if (!text.includes(w)) fail(`${tag}: change log lacks "${w}"`);
  if (text.includes(SECRET)) fail(`${tag}: the secret is in the change log`);
  await axe(page, `${tag} account change log`);
  await shot("audit");
  await ctx.close();
}

const browser = await chromium.launch({ args: ["--no-sandbox"] });
try {
  const state = await signIn(browser);
  await scenario(browser, state, "light", { width: 1000, height: 900 }, true);
  await scenario(browser, state, "dark", { width: 390, height: 844 }, false);
  notes.push("controls scenario ran in light (desktop) and dark (mobile 390px)");
} catch (e) {
  fail("script error: " + String(e).slice(0, 600));
}
await browser.close();
console.log(JSON.stringify({ fails, notes }));
