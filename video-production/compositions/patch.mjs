// Renders some frames again and puts them into a finished picture, when verify.mjs finds damaged ones.
//   node patch.mjs INPUT.mp4 OUTPUT.mp4 841-843 2183-2667 ...        frame numbers, both ends included
// Stretches that are already in assets/generated/patches (and newer than src/edit.json) are used again, and a later stretch
// covers an earlier one. So if a repaired frame is damaged too, run the same command again with that frame added at the end.
import { bundle } from '@remotion/bundler';
import { openBrowser, renderMedia, selectComposition } from '@remotion/renderer';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { chromiumPath } from './chromium.mjs';

const FFMPEG = process.env.FFMPEG ?? 'ffmpeg';
const [input, output, ...given] = process.argv.slice(2);
const ranges = given.map((r) => r.split('-').map(Number));
const options = { browserExecutable: chromiumPath(), chromeMode: 'chrome-for-testing', logLevel: 'error', chromiumOptions: { gl: 'angle' } };
const work = path.resolve(import.meta.dirname, '../assets/generated/patches');
fs.mkdirSync(work, { recursive: true });
const file = ([a, b]) => path.join(work, `${a}-${b}.mp4`), edited = fs.statSync(path.resolve(import.meta.dirname, 'src/edit.json')).mtimeMs;
const serveUrl = await bundle({ entryPoint: path.resolve(import.meta.dirname, 'src/index.ts') });
const browser = await openBrowser('chrome', options);
const composition = await selectComposition({ serveUrl, id: 'Demo', puppeteerInstance: browser, ...options });
for (const [a, b] of ranges) {
  if (fs.existsSync(file([a, b])) && fs.statSync(file([a, b])).mtimeMs > edited) continue;
  const from = Date.now();
  await renderMedia({ composition, serveUrl, codec: 'h264', crf: 12, imageFormat: 'jpeg', jpegQuality: 95, pixelFormat: 'yuv420p', colorSpace: 'bt709', muted: true, concurrency: 2,
    frameRange: [a, Math.min(b + 2, composition.durationInFrames - 1)], offthreadVideoCacheSizeInBytes: 300 * 1024 * 1024, timeoutInMilliseconds: 90_000, puppeteerInstance: browser, outputLocation: file([a, b]), ...options });
  console.log(`${a}-${b}: ${b - a + 1} frames in ${((Date.now() - from) / 1000).toFixed(0)} s`);
}
await browser.close({ silent: true });
fs.rmSync(serveUrl, { recursive: true, force: true });
const chain = ranges.map(([a, b], i) => `[${i + 1}:v]setpts=PTS-STARTPTS+${a}/30/TB[p${i}];[${i ? `v${i}` : '0:v'}][p${i}]overlay=enable='between(n,${a},${b})':eof_action=pass[v${i + 1}]`).join(';');
const r = spawnSync(FFMPEG, ['-hide_banner', '-v', 'error', '-y', '-i', input, ...ranges.flatMap((r) => ['-i', file(r)]), '-filter_complex', chain, '-map', `[v${ranges.length}]`,
  '-c:v', 'libx264', '-crf', '15', '-preset', 'medium', '-pix_fmt', 'yuv420p', '-r', '30', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv', '-movflags', '+faststart', output], { encoding: 'utf8' });
if (r.status !== 0) throw new Error(r.stderr.slice(-2000));
console.log(output);
process.exit(0);
