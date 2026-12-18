// Render a figure page to PNG with a headless Edge or Chrome that is already installed.
//
//   node docs/images/src/render.mjs docs/images/src/agent-environment.html docs/images/agent-environment.png
//   node docs/images/src/render.mjs docs/images/src/results.html docs/images/results.png
//
// A third argument sets the scale (default 2: a 1280 px page gives a 2560 px image). playwright-core comes with the
// frontend's dependencies (cd frontend && npm install); it downloads no browser. The page draws into <svg id="fig">
// and sets window.__done when it has finished; whatever it reports with console.error fails the render.
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(here, '..', '..', '..', 'frontend', 'package.json'));
const { chromium } = require('playwright-core');

const [html, out, scale] = process.argv.slice(2);
if (!html || !out) {
  console.error('usage: node docs/images/src/render.mjs page.html out.png [scale]');
  process.exit(2);
}

let browser = null;
for (const channel of ['msedge', 'chrome']) {
  try {
    browser = await chromium.launch({ channel, headless: true });
    break;
  } catch {
    // not installed: try the next one
  }
}
if (!browser) {
  console.error('neither Edge nor Chrome could be started');
  process.exit(2);
}

const page = await browser.newPage({ viewport: { width: 2000, height: 1600 }, deviceScaleFactor: Number(scale || 2) });
const errors = [];
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
page.on('pageerror', (e) => errors.push(String(e)));
await page.goto(pathToFileURL(path.resolve(html)).href);
await page.waitForFunction(() => window.__done === true, null, { timeout: 30000 })
  .catch(() => errors.push('the page never set window.__done'));
if (errors.length) {
  await browser.close();
  console.error(errors.join('\n'));
  process.exit(1);
}
const fig = page.locator('#fig');
const size = await fig.boundingBox();
await fig.screenshot({ path: out });
await browser.close();
console.log(`saved ${out} (page ${size.width} x ${size.height}, scale ${scale || 2})`);
