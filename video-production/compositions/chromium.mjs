import fs from 'node:fs';
import path from 'node:path';

// The newest complete Chromium that Playwright has on this computer: an interrupted install leaves copies without
// their data files. CHROMIUM names another one.
export function chromiumPath() {
  if (process.env.CHROMIUM) return process.env.CHROMIUM;
  const base = path.join(process.env.LOCALAPPDATA, 'ms-playwright');
  for (const dir of fs.readdirSync(base).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()) {
    for (const sub of fs.readdirSync(path.join(base, dir)).filter((d) => d.startsWith('chrome'))) {
      const inner = path.join(base, dir, sub);
      if (fs.existsSync(path.join(inner, 'chrome.exe')) && fs.existsSync(path.join(inner, 'icudtl.dat'))) return path.join(inner, 'chrome.exe');
    }
  }
  throw new Error('no complete Chromium found: set CHROMIUM to one');
}
