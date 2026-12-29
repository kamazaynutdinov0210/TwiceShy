// Look before rendering: single frames as JPEG.   node stills.mjs OUT_DIR [composition] 3.2 17 45.5 ...
import { bundle } from '@remotion/bundler';
import { openBrowser, renderStill, selectComposition } from '@remotion/renderer';
import fs from 'node:fs';
import path from 'node:path';
import { chromiumPath } from './chromium.mjs';

const [dir, ...rest] = process.argv.slice(2);
const id = Number.isNaN(Number(rest[0])) ? rest.shift() : 'Demo';
const options = { browserExecutable: chromiumPath(), chromeMode: 'chrome-for-testing', logLevel: 'error' };
fs.mkdirSync(dir, { recursive: true });
const serveUrl = await bundle({ entryPoint: path.resolve('src/index.ts') });
const browser = await openBrowser('chrome', options);
const composition = await selectComposition({ serveUrl, id, puppeteerInstance: browser, ...options });
const times = rest.length ? rest.map(Number) : [0];
const next = times[Symbol.iterator]();
await Promise.all([1, 2].map(async () => {
  for (const t of next) {
    const output = path.join(dir, `${id}-${t.toFixed(2).padStart(6, '0')}.jpg`);
    await renderStill({ composition, serveUrl, frame: Math.min(Math.round(t * composition.fps), composition.durationInFrames - 1), output, imageFormat: 'jpeg', jpegQuality: 88, puppeteerInstance: browser, timeoutInMilliseconds: 60000, ...options })
      .catch((e) => console.log(t, String(e.message).split('\n')[0]));
  }
}));
await browser.close({ silent: true });
console.log(`${times.length} stills in ${dir}`);
fs.rmSync(serveUrl, { recursive: true, force: true });
process.exit(0);
