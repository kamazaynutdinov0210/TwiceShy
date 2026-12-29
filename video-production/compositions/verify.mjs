// Checks a finished video and prints what it measured.   node verify.mjs FILE [WIDTH HEIGHT MIN_SECONDS MAX_SECONDS]
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';

const FFMPEG = process.env.FFMPEG ?? 'ffmpeg', FFPROBE = FFMPEG.replace(/ffmpeg(\.exe)?$/, 'ffprobe$1');
const [file, w = 1920, h = 1080, min = 170, max = 180] = process.argv.slice(2);
const bad = [];
const check = (ok, text) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${text}`); if (!ok) bad.push(text); };
const probe = JSON.parse(spawnSync(FFPROBE, ['-v', 'error', '-show_format', '-show_streams', '-of', 'json', file], { encoding: 'utf8' }).stdout);
const v = probe.streams.find((s) => s.codec_type === 'video'), a = probe.streams.find((s) => s.codec_type === 'audio');
const seconds = Number(probe.format.duration);
check(fs.statSync(file).size > 1e6, `file: ${(fs.statSync(file).size / 1e6).toFixed(1)} MB`);
check(seconds >= +min && seconds <= +max, `length: ${Math.floor(seconds / 60)}:${(seconds % 60).toFixed(1).padStart(4, '0')}`);
check(v?.codec_name === 'h264' && v.width === +w && v.height === +h && v.pix_fmt === 'yuv420p', `picture: ${v?.codec_name} ${v?.width}x${v?.height} ${v?.pix_fmt}`);
check(v?.avg_frame_rate === '30/1', `frames per second: ${v?.avg_frame_rate}`);
check(a?.codec_name === 'aac' && a.channels === 2 && a.sample_rate === '48000', `sound: ${a?.codec_name} ${a?.sample_rate} Hz, ${a?.channels} channels`);
check(Math.abs(Number(v?.duration) - Number(a?.duration)) < 0.1, `picture ${Number(v?.duration).toFixed(2)} s, sound ${Number(a?.duration).toFixed(2)} s`);
const run = (args) => spawnSync(FFMPEG, ['-hide_banner', '-nostats', '-i', file, ...args, '-f', 'null', '-'], { encoding: 'utf8', maxBuffer: 1 << 28 }).stderr;
const picture = run(['-an', '-vf', 'scale=480:-2,blackdetect=d=0.2:pix_th=0.03:pic_th=0.995,freezedetect=n=0.0003:d=12']);
const black = [...picture.matchAll(/black_start:([\d.]+) black_end:([\d.]+)/g)].map((m) => [+m[1], +m[2]]);
check(black.every(([from]) => from > seconds - 1.2), `black pictures: ${black.length ? black.map((b) => b.join('-')).join(', ') : 'none'} (the fade at the very end is meant)`);
const freeze = [...picture.matchAll(/freeze_start: ([\d.]+)/g)].map((m) => +m[1]);
check(freeze.length === 0, `picture frozen for 12 s or more: ${freeze.length ? freeze.join(', ') : 'never'}`);
// A graphics card that runs out of memory repeats one tile of the page over the whole frame. Such a frame equals itself moved sideways or down.
const portrait = +h > +w, W = portrait ? 90 : 160, H = portrait ? 160 : 90;
const grey = spawnSync(FFMPEG, ['-v', 'error', '-i', file, '-an', '-vf', `scale=${W}:${H}:flags=area,format=gray`, '-f', 'rawvideo', '-'], { maxBuffer: 1 << 30 }).stdout;
const frames = Math.floor(grey.length / (W * H)), tiled = [];
function repeats(f, dx, dy) {                                          // difference between the frame and its moved copy, compared with its contrast
  let n = 0, sum = 0, square = 0, diff = 0;
  for (let y = 0; y + dy < H; y += 3) for (let x = 0; x + dx < W; x += 3) { const a = f[y * W + x], b = f[(y + dy) * W + x + dx]; n += 2; sum += a + b; square += a * a + b * b; diff += Math.abs(a - b); }
  const contrast = Math.sqrt(Math.max(0, square / n - (sum / n) ** 2));
  return contrast > 2 && diff / (n / 2) < 0.2 * contrast;
}
for (let k = 0; k < frames; k++) {
  const f = grey.subarray(k * W * H, (k + 1) * W * H);
  let hit = false;
  for (let s = Math.floor(W * 0.15); !hit && s < W * 0.62; s++) hit = repeats(f, s, 0);
  for (let s = Math.floor(H * 0.15); !hit && s < H * 0.62; s++) hit = repeats(f, 0, s);
  if (hit) tiled.push(k);
}
check(frames > 0 && tiled.length === 0, `damaged frames (one tile repeated): ${tiled.length ? `${tiled.length} of ${frames}: ${tiled.slice(0, 40).join(', ')}` : `none of ${frames}`}`);
const sound = run(['-vn', '-af', 'silencedetect=n=-45dB:d=2.5,ebur128=peak=true']);
const last = (re) => Number([...sound.matchAll(re)].at(-1)?.[1]);
const loud = last(/I:\s+(-?[\d.]+) LUFS/g), peak = last(/Peak:\s+(-?[\d.]+) dBFS/g);
check(loud > -15 && loud < -13, `loudness: ${loud} LUFS`);
check(peak <= -1, `true peak: ${peak} dBFS`);
const silent = [...sound.matchAll(/silence_start: ([\d.]+)/g)].map((m) => +m[1]);
check(silent.every((t) => t > seconds - 5), `silence over 2.5 s: ${silent.length ? silent.join(', ') : 'none'}`);
console.log(bad.length ? `${bad.length} check(s) failed` : 'all checks passed');
process.exit(bad.length ? 1 : 0);
