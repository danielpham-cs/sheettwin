// Re-shoot the screenshots in the README (docs/images/*.png), in English and the light theme.
//
//   1. npm run build                                   (the app must be served at /app/)
//   2. sheetir serve --data <an empty folder>          (the script adds the sample and a short history to it)
//   3. npm run readme-screenshots [-- http://127.0.0.1:8765]
//
// With a language model configured the chat shot asks it a question; without one it uses the built-in rules.
// Uses an installed Edge or Chrome; set SHEETTWIN_BROWSER to the executable to choose another.
import { existsSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const BASE = (process.argv[2] ?? process.env.SHEETIR_URL ?? "http://127.0.0.1:8765").replace(/\/$/, "");
const OUT = resolve(dirname(fileURLToPath(import.meta.url)), "../../docs/images");
const VIEWPORT = { width: 1440, height: 900 };
const QUESTION = "Which products have a margin below 18%? Show the margin of every product as a bar chart.";

const BROWSERS = [
  process.env.SHEETTWIN_BROWSER,
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
].filter(Boolean);
const executablePath = BROWSERS.find((p) => existsSync(p));
if (!executablePath) {
  console.error("No Edge/Chrome found; set SHEETTWIN_BROWSER to a Chromium-based browser executable.");
  process.exit(1);
}

async function call(method, path, body) {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: body ? { "content-type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${await res.text()}`);
  return res.json();
}

// The sample workbook, its twin check, and a short history: analyses, a correction that became version 2, and one
// waiting for approval, so the history tree has something to show.
const sample = await call("POST", "/api/workbooks/sample").catch(() => null);
if (!sample) {
  console.error(`Could not load the sample workbook from ${BASE}. Is "sheetir serve" running?`);
  process.exit(1);
}
const P = "/api/projects/default";
const v1 = sample.id;
const by = "Analyst";
await call("POST", `/api/workbooks/${v1}/twin`, {});
await call("POST", `${P}/scenarios`, { workbook: v1, changes: { "Inputs!B3": 340 }, note: "Copper price up 20%", by });
await call("POST", `${P}/sensitivity`, { workbook: v1, target: "Quote!J22", note: "What moves the total margin most?", by });
await call("POST", `${P}/goal-seek`, { workbook: v1, target: "Report!B3", goal: 0.15, changing: "Inputs!B3", note: "Highest copper price that keeps every product at a 15% margin", by });
const fix = await call("POST", `${P}/corrections`, { workbook: v1, edits: { "Quote!I13": "=H13*1.15+Inputs!$B$6" }, reason: "Cover plate uses markup 1.12; every other product uses 1.15", by });
const s1 = (await call("GET", `${P}/history?workbook=${v1}&kind=scenario`)).records.at(-1);
await call("POST", `${P}/scenarios`, { workbook: v1, parent: s1.ref, changes: { "Inputs!B5": 700 }, note: "...and labor rate 700", by });
const approved = await call("POST", `${P}/history/${fix.ref}/approve`, { by: "Reviewer", note: "Checked with sales: 1.15 is right" });
const v2 = approved.applied_as;
await call("POST", `/api/workbooks/${v2}/twin`, {});
await call("POST", `${P}/corrections`, { workbook: v2, edits: { "Quote!G17": "=E17*LaborRate" }, reason: "Labor cost was typed in as 3250; restore the column's formula", by });
await call("POST", `${P}/scenarios`, { workbook: v2, changes: { "Inputs!B3": 340 }, note: "Copper price up 20%, on the corrected file", by });
console.log(`sample ${v1}, corrected version ${v2}`);

const llm = await call("GET", "/api/llm").catch(() => null);
console.log(llm?.enabled ? `chat shot: asking ${llm.model}` : "chat shot: no language model, using the built-in rules");

mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch({ executablePath });
const ctx = await browser.newContext({ viewport: VIEWPORT });
await ctx.addInitScript(() => {
  localStorage.setItem("sheettwin.lang", "en");
  localStorage.setItem("sheettwin.theme", "light");
  localStorage.removeItem("sheettwin.chats");
  localStorage.removeItem("sheettwin.project");
});
const page = await ctx.newPage();
const rail = (name) => page.getByRole("button", { name: new RegExp(`^${name}`) }).first().click();
const tab = (name) => page.getByRole("tab", { name, exact: true }).click();
const save = async (name) => {
  await page.mouse.move(VIEWPORT.width - 5, VIEWPORT.height - 5); // no stray hover tooltips
  await page.evaluate(() => document.activeElement?.blur());
  await page.waitForTimeout(800);
  await page.screenshot({ path: resolve(OUT, `${name}.png`) });
  console.log(`  ${name}.png`);
};

// Version 1 (the sample as generated): its issues, dependency graph and sheet structure.
await page.goto(`${BASE}/app/?sample=1`);
await rail("Data analysis");
await page.locator("table").first().waitFor();
await save("issues");

await tab("Dependency graph");
await page.locator(".react-flow__node").first().waitFor();
await page.waitForTimeout(1500);
await save("graph");

await rail("Sheet structure");
await page.getByRole("button", { name: "Quote", exact: true }).click();
await page.locator('td[data-id="Quote!J13"]').click();
await page.waitForTimeout(1500);
await save("structure");

// The latest version (corrected): chat and the twin.
await page.goto(`${BASE}/app/`);
await rail("Chat");
if (llm?.enabled) {
  await page.locator("textarea").fill(QUESTION);
  await page.keyboard.press("Enter");
} else {
  await page.getByText("Find issues", { exact: true }).click();
}
await page.locator('[role="log"][aria-busy="false"] .md').first().waitFor({ timeout: 300_000 });
// A taller window, scrolled to the question, so the question and the whole answer fit.
await page.setViewportSize({ width: VIEWPORT.width, height: 1300 });
await page.waitForTimeout(1500);
await page.evaluate(() => { document.querySelector('[role="log"]').parentElement.scrollTop = 0; });
await save("chat");
await page.setViewportSize(VIEWPORT);

await rail("Twin & history");
await tab("What-if");
await page.getByPlaceholder("New value").first().fill("340");
await page.getByRole("button", { name: "Try it" }).click();
await page.waitForTimeout(2500);
await save("whatif");

await tab("Sensitivity");
const picker = page.getByPlaceholder("Pick a result cell");
await picker.click();
await picker.fill("J22");
await page.waitForTimeout(800);
await picker.press("Enter");
await page.getByRole("button", { name: "Analyze" }).click();
await page.waitForTimeout(2500);
await save("sensitivity");

await tab("History & corrections");
await page.getByText("C4", { exact: true }).first().click();
await page.waitForTimeout(1500);
await save("history");

await browser.close();
console.log(`saved to ${OUT}`);
