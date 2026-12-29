// Records the real app in headless Chromium: every changed frame, with its own time. Nothing is sped up or edited.
// The mouse pointer is drawn by this script, because a headless browser has none.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { chromiumPath } from './chromium.mjs';

export const APP = process.env.APP_URL ?? 'http://127.0.0.1:8031';
const OUT = path.resolve(import.meta.dirname, process.env.OUT ?? '../recordings');
fs.mkdirSync(OUT, { recursive: true });
const FFMPEG = process.env.FFMPEG ?? 'ffmpeg';
const SCALE = 2, W = 1280 * SCALE, H = 720 * SCALE;          // 2560 x 1440: close-ups in the video stay sharp

const POINTER = `(() => {
  const add = () => {
    if (document.getElementById('rec-pointer')) return;
    const p = document.createElement('div'); p.id = 'rec-pointer';
    p.innerHTML = '<svg width="26" height="26" viewBox="0 0 24 24"><path d="M5 3l14 8.2-6.3 1.5L9.4 19z" fill="#fff" stroke="#0B1020" stroke-width="1.4" stroke-linejoin="round"/></svg>';
    Object.assign(p.style, { position: 'fixed', left: '0', top: '0', zIndex: 2147483647, pointerEvents: 'none',
      filter: 'drop-shadow(0 2px 4px rgba(0,0,0,.55))' });
    document.documentElement.append(p);
    const at = JSON.parse(sessionStorage.getItem('rec-at') || '[640,360]');
    const put = (x, y) => { p.style.transform = 'translate(' + (x - 5) + 'px,' + (y - 3) + 'px)'; };
    put(...at);
    addEventListener('mousemove', (e) => { put(e.clientX, e.clientY); sessionStorage.setItem('rec-at', JSON.stringify([e.clientX, e.clientY])); }, true);
    addEventListener('mousedown', (e) => {
      const r = document.createElement('div');
      Object.assign(r.style, { position: 'fixed', left: e.clientX - 18 + 'px', top: e.clientY - 18 + 'px', width: '36px', height: '36px',
        borderRadius: '50%', border: '3px solid #4D8DFF', zIndex: 2147483646, pointerEvents: 'none' });
      document.documentElement.append(r);
      r.animate([{ transform: 'scale(.3)', opacity: 1 }, { transform: 'scale(1.5)', opacity: 0 }], { duration: 480 }).onfinish = () => r.remove();
    }, true);
  };
  if (document.documentElement) add(); 
  addEventListener('DOMContentLoaded', add);
})();`;

export async function open() {
  const browser = await chromium.launch({ executablePath: chromiumPath(), 
    // Without the forced scale the screencast is 1280 x 720, whatever deviceScaleFactor says.
    args: ['--hide-scrollbars', '--force-color-profile=srgb', `--force-device-scale-factor=${SCALE}`] });
  const ctx = await browser.newContext({ viewport: { width: W / SCALE, height: H / SCALE }, deviceScaleFactor: SCALE, colorScheme: 'dark' });
  await ctx.addInitScript(POINTER);
  const page = await ctx.newPage();
  page.setDefaultTimeout(60_000);
  return { browser, ctx, page };
}

export class Take {
  constructor(page, name) { this.page = page; this.name = name; this.frames = []; this.marks = []; this.dir = path.join(OUT, name + '.frames'); }

  async start() {
    fs.rmSync(this.dir, { recursive: true, force: true }); fs.mkdirSync(this.dir, { recursive: true });
    this.cdp = await this.page.context().newCDPSession(this.page);
    this.cdp.on('Page.screencastFrame', ({ data, metadata, sessionId }) => {
      const file = path.join(this.dir, String(this.frames.length).padStart(5, '0') + '.jpg');
      fs.writeFileSync(file, Buffer.from(data, 'base64'));
      this.frames.push({ file, t: metadata.timestamp });
      this.cdp.send('Page.screencastFrameAck', { sessionId }).catch(() => {});
    });
    await this.cdp.send('Page.startScreencast', { format: 'jpeg', quality: 92, maxWidth: W, maxHeight: H, everyNthFrame: 1 });
    this.t0 = Date.now() / 1000;
  }

  mark(label) { const t = +(Date.now() / 1000 - this.t0).toFixed(2); this.marks.push({ label, t }); console.log(`${this.name} ${t}s ${label}`); }
  wait(s) { return this.page.waitForTimeout(s * 1000); }

  // Move like a hand: about 0.6 s, eased, then stop on the target.
  async point(target, { dx = 0.5, dy = 0.5 } = {}) {
    const el = typeof target === 'string' ? this.page.locator(target).first() : target;
    await el.waitFor({ state: 'visible' });
    const b0 = await el.boundingBox();
    if (b0.y < 70 || b0.y + Math.min(b0.height, 200) > H / SCALE - 20) await this.scrollTo(el);
    const b = await el.boundingBox();
    const to = [b.x + b.width * dx, b.y + b.height * dy];
    const from = this.at ?? [640, 360];
    for (let i = 1; i <= 22; i++) {
      const k = i / 22, e = k < .5 ? 4 * k ** 3 : 1 - (-2 * k + 2) ** 3 / 2;
      await this.page.mouse.move(from[0] + (to[0] - from[0]) * e, from[1] + (to[1] - from[1]) * e);
      await this.page.waitForTimeout(24);
    }
    this.at = to;
  }
  async click(target, o) { await this.point(target, o); await this.wait(.25); await this.page.mouse.down(); await this.wait(.08); await this.page.mouse.up(); }
  async scrollTo(target, top = 110) {
    const el = typeof target === 'string' ? this.page.locator(target).first() : target;
    await el.evaluate((n, top) => new Promise((done) => {
      const from = scrollY, to = Math.max(0, Math.min(from + n.getBoundingClientRect().top - top, document.documentElement.scrollHeight - innerHeight));
      const t0 = performance.now(), ms = 850;
      const step = (t) => { const k = Math.min(1, (t - t0) / ms), e = k < .5 ? 4 * k ** 3 : 1 - (-2 * k + 2) ** 3 / 2;
        scrollTo({ top: from + (to - from) * e, behavior: 'instant' }); k < 1 ? requestAnimationFrame(step) : done(); };
      requestAnimationFrame(step);
    }), top);
    await this.wait(.15);
  }

  async stop() {
    const end = Date.now() / 1000;
    await this.cdp.send('Page.stopScreencast'); await this.cdp.detach();
    const jpeg = fs.readFileSync(this.frames.at(-1).file);
    for (let i = 2; i < jpeg.length; i += 2 + jpeg.readUInt16BE(i + 2)) {
      if (jpeg[i + 1] < 0xc0 || jpeg[i + 1] > 0xc2) continue;
      if (jpeg.readUInt16BE(i + 7) !== W) throw new Error(`frames are ${jpeg.readUInt16BE(i + 7)} wide, not ${W}`);
      break;
    }
    const list = this.frames.map((f, i) => {
      const next = this.frames[i + 1]?.t ?? Math.max(end, f.t + .1);
      return `file '${f.file.replaceAll('\\', '/')}'\nduration ${Math.max(.001, (i ? next - f.t : next - this.t0)).toFixed(4)}`;
    }).join('\n') + `\nfile '${this.frames.at(-1).file.replaceAll('\\', '/')}'\n`;
    fs.writeFileSync(path.join(this.dir, 'list.txt'), list);
    const mp4 = path.join(OUT, this.name + '.mp4');
    execFileSync(FFMPEG, ['-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', path.join(this.dir, 'list.txt'),
      '-vf', `fps=30,scale=${W}:${H}:flags=lanczos,format=yuv420p`, '-c:v', 'libx264', '-crf', '15', '-preset', 'veryfast', '-g', '30', mp4]);
    fs.writeFileSync(path.join(OUT, this.name + '.json'), JSON.stringify({ seconds: +(end - this.t0).toFixed(2), frames: this.frames.length, marks: this.marks }, null, 1));
    fs.rmSync(this.dir, { recursive: true, force: true });
    console.log(`${this.name}: ${this.frames.length} frames, ${(end - this.t0).toFixed(1)} s`);
  }
}
