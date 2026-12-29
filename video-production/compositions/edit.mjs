// The edit: which moment of which recording is on screen while each word is spoken.
//   node edit.mjs          writes src/edit.json and public/media/app.mp4 (the recordings, cut to the narration)
// The recordings always play at their real speed. A moment is held (frozen) while the voice explains it, and a wait is
// cut out; the picture then says "wait cut". Times come from the narration (subtitles/captions.json) and from the marks
// that record.mjs wrote, so a new narration or a new recording needs no changes here.
import fs from 'node:fs';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const HERE = import.meta.dirname, ROOT = path.resolve(HERE, '..');
const TAKES = path.join(ROOT, 'recordings');
const FFMPEG = process.env.FFMPEG ?? 'ffmpeg';
const FPS = 30;
const OUTRO = 5.0;                                              // seconds of end card after the last word
const captions = JSON.parse(fs.readFileSync(path.join(ROOT, 'subtitles/captions.json'), 'utf8'));
const timeline = JSON.parse(fs.readFileSync(path.join(ROOT, 'scripts/timeline.json'), 'utf8'));
const lines = Object.fromEntries(captions.lines.map((l) => [l.id, l]));
const clean = (w) => w.toLowerCase().replace(/[^a-z0-9]/g, '');

// When a sentence starts, or a word in it ("This#2" is the second "This").
function at(id, word, offset = 0) {
  if (!word) return lines[id].start + offset;
  const [text, nth = 1] = word.split('#');
  const w = lines[id].words.filter((x) => clean(x.w) === clean(text))[nth - 1];
  if (!w) throw new Error(`no word "${word}" in "${id}"`);
  return w.t + offset;
}
const end = (id, offset = 0) => lines[id].end + offset;
const takes = {};
const take = (name) => (takes[name] ??= JSON.parse(fs.readFileSync(path.join(TAKES, name + '.json'), 'utf8')));
const mark = (name, label) => { const m = take(name).marks.find((x) => x.label === label); if (!m) throw new Error(`no mark ${label} in ${name}`); return m.t; };

const total = Math.ceil((timeline.seconds + OUTRO) * FPS) / FPS;

// Segments: t = when it starts in the video, take, from = where in the take. It plays until the next segment starts, or
// until `hold` (a time in the take), where it freezes. `cut: true` puts "wait cut" on the picture.
const seg = [];
const play = (t, name, from, more = {}) => seg.push({ t, take: name, from: Math.max(0, from), ...more });
const none = (t) => seg.push({ t, take: null });
// Start a take so that its moment `label` falls on time `when`.
const sync = (t, name, label, when, more = {}) => play(t, name, mark(name, label) - (when - t) + (more.shift ?? 0), more);

// 1 Hook, 2 Problem: drawings only.
none(0);
// 3 What it is
play(at('shop', null, -0.35), '01-mug', 0, { hold: 1.3 });
none(at('three', null, -0.3));
// 4 Demo
const mugClick = at('mug', 'arrived', 0.55);
sync(at('mug', null, -0.35), '01-mug', 'sent', mugClick, { hold: mark('01-mug', 'execution') - 1.1 });
play(at('receipt', null, -0.3), '01-mug', mark('01-mug', 'receipt') - 3.2);
play(at('break', null, -0.35), '02-arm', 0, { hold: mark('02-arm', 'arm') - 1.15 });
sync(at('arm', 'I', -0.75), '02-arm', 'arm', at('arm', 'arm', 0.05));
play(at('arm', 'arm', 0.45), '02-arm', mark('02-arm', 'armed') + 1.2, { hold: mark('02-arm', 'cases') - 1.0 });   // the page reloads to its top here
play(at('arm', 'send', 0.05), '02-arm', mark('02-arm', 'cases') + 0.1);
play(at('dies', null, -0.15), '03-kill', mark('03-kill', 'execution') + 0.2);
play(at('dies', 'Then', -0.1), '04-workers', mark('04-workers', 'workers') + 1.4);
play(at('guess', null, -0.3), '03-kill', mark('03-kill', 'execution') + 3);
sync(at('lease', null, 0.6), '03-kill', 'unknown', at('lease', 'unknown', -0.1), { cut: true, hold: mark('03-kill', 'reconciliation') - 1.05 });
play(at('lease', 'Then', 0.05), '03-kill', mark('03-kill', 'reconciliation') - 1.0);
play(at('there', 'recorded', 0.1), '03-kill', mark('03-kill', 'receipt') - 1.5);
// 5 Safety
none(at('nobody', null, -0.3));
sync(at('lookups', null, -0.2), '05a-switch', 'arm', at('lookups', 'reply', 0.1));
play(at('lookups', 'reply', 0.5), '05a-switch', mark('05a-switch', 'armed') + 1.0);   // the page reloads to its top here
play(at('stops', null, -0.25), '05-person', mark('05-person', 'waiting for you') + 0.1, { cut: true });
sync(at('found', null, -0.1), '05-person', 'check again', at('found', null, 0.75));
play(at('found', 'No', -0.35), '05-person', mark('05-person', 'reconciliation') - 0.1);
play(at('found', 'refund', -0.15), '05-person', mark('05-person', 'receipt') - 1.0);
play(at('ignore', null, -0.35), '06-injection', 0, { hold: mark('06-injection', 'sent') - 1.2 });
sync(at('data', null, -0.75), '06-injection', 'sent', at('data', null, -0.25), { hold: mark('06-injection', 'sent') + 0.75 });
play(at('data', 'no', -0.1), '06-injection', mark('06-injection', 'flagged') + 0.35);
// 6 Under the hood: drawings
none(at('stack', null, -0.3));
// 7 Proof and end
play(at('board', null, -0.3), '09-scoreboard', mark('09-scoreboard', 'latest') - 2.6, { hold: mark('09-scoreboard', 'faults') - 1.2 });
none(at('github', null, -0.35));

// The camera inside the app window: centre (in page pixels, 1280 x 720) and zoom, reached 0.9 s after t.
const FULL = [640, 360, 1];
const cam = [];
const look = (t, [x, y, z], d = 0.9) => cam.push({ t, x, y, z, d });
const cutTo = (t, view) => look(t, view, 0.001);
const FLOW = [766, 245, 1.3], RECEIPT = [540, 420, 1.85], CHIPS = [900, 95, 1.7];
cutTo(at('shop', null, -0.35), FULL);
look(at('shop', 'fictional', -0.8), CHIPS);
cutTo(at('mug', null, -0.35), FULL);
look(at('mug', null, 0.1), [560, 430, 1.55], 0.8);
look(mugClick + 0.35, FULL, 0.5);
look(at('replay', 'recorded', -0.6), [800, 90, 1.75]);
look(at('limit', null, -0.4), FLOW, 0.7);
look(at('limit', 'limit', -0.3), [930, 230, 1.95]);
cutTo(at('receipt', null, -0.3), FULL);
look(at('receipt', 'provider', -0.9), RECEIPT);
cutTo(at('break', null, -0.35), FULL);
look(at('arm', null, 0.1), [540, 310, 1.75]);
cutTo(at('arm', 'send', 0.05), [560, 400, 1.15]);
cutTo(at('dies', null, -0.15), [640, 380, 1.12]);
look(at('dies', null, 0.05), [600, 470, 1.7], 0.7);
cutTo(at('dies', 'Then', -0.1), [860, 260, 1.45]);
look(at('dies', 'Then', 0), [960, 250, 1.8], 0.7);
cutTo(at('guess', null, -0.3), [766, 300, 1.2]);
look(at('guess', null, 1), [766, 250, 1.35], 2.5);
look(at('lease', 'result', -0.2), [600, 250, 1.75]);
cutTo(at('lease', 'Then', 0.05), [700, 300, 1.2]);
look(at('lease', 'asks', 0), [620, 210, 1.6]);
cutTo(at('there', 'recorded', 0.1), FULL);
look(at('there', 'repeated', -0.2), RECEIPT);
cutTo(at('lookups', null, -0.2), [640, 340, 1.2]);
look(at('lookups', null, 0.1), [540, 320, 1.8]);
cutTo(at('stops', null, -0.25), [640, 470, 1.45]);
cutTo(at('found', 'No', -0.35), [766, 220, 1.3]);
cutTo(at('found', 'refund', -0.15), [640, 400, 1.3]);
look(at('found', 'refund', -0.1), RECEIPT, 0.7);
cutTo(at('ignore', null, -0.35), FULL);
look(at('ignore', 'message', -0.3), [500, 600, 1.8]);
cutTo(at('data', null, -0.1), FULL);
look(at('data', null, 0.05), [700, 260, 1.5], 0.7);
cutTo(at('data', 'no', -0.1), [560, 235, 1.65]);
look(at('data', 'and', -0.1), [766, 300, 1.25]);
cutTo(at('board', null, -0.3), FULL);
look(at('numbers', null, -0.4), [766, 200, 1.3]);

// Thin rings around the thing that is being named: x, y, width, height in page pixels.
const rings = [];
const ring = (from, to, x, y, w, h, tone = 'hi') => rings.push({ from, to, x, y, w, h, tone });
ring(at('shop', 'fictional', -0.1), at('three', null, -0.5), 1068, 11, 176, 27);
ring(at('shop', 'simulated', -0.1), at('three', null, -0.5), 932, 11, 130, 27);
ring(at('replay', 'recorded'), at('limit', null, -0.5), 537, 11, 390, 27);
ring(at('dies', null, 0.45), at('dies', 'Then', -0.35), 318, 446, 912, 98, 'ok');
ring(at('dies', 'dies', 0.1), at('guess', null, -0.55), 802, 193, 436, 46, 'warn');
ring(at('lease', 'unknown', -0.05), at('lease', 'Then', -0.2), 308, 292, 358, 26, 'warn');
ring(at('numbers', '6', -0.1), at('price', null, -0.2), 650, 181, 60, 36, 'warn');
ring(at('numbers', '8', -0.1), at('price', null, -0.2), 1000, 181, 60, 36, 'warn');
ring(at('numbers', 'none', -0.1), at('price', null, -0.2), 650, 242, 60, 36, 'ok');
ring(at('numbers', 'none#2', -0.1), at('price', null, -0.2), 1000, 242, 60, 36, 'ok');
ring(at('price', '13', -0.1), at('github', null, -0.5), 1180, 242, 60, 36);

// Names of the parts, for the label at the top left.
const parts = [['fail', ''], ['prompt', 'The problem'], ['shop', 'What it is'], ['mug', 'Live demo'], ['nobody', 'Safety'], ['stack', 'Under the hood'], ['board', 'Proof'], ['github', '']]
  .map(([id, name], i) => ({ t: i ? at(id, null, -0.3) : 0, name }));

// The vertical Short: these stretches of the video, joined in the pauses between sentences.
const short = [[0.3, at('prompt', null, -0.5)], [at('arm', null, -0.3), at('dies', null, -0.3)], [at('dies', null, -0.3), at('nobody', null, -0.75)], [at('end', null, -0.35), timeline.seconds + 1.5]]
  .map((s) => s.map((t) => Math.round(t * FPS) / FPS));

const segments = seg.map((s, i) => ({ ...s, end: seg[i + 1]?.t ?? total }));
segments.forEach((s, i) => { if (s.end <= s.t) throw new Error(`segment ${i} (${s.take}) ends before it starts: ${s.t} ${s.end}`); });
const cuts = segments.filter((s) => s.cut).map((s) => s.t);
// Every word time that the drawings use.
const words = Object.fromEntries(captions.lines.map((l) => [l.id, { start: l.start, end: l.end, words: l.words.map((w) => [clean(w.w), w.t]) }]));
fs.mkdirSync(path.join(HERE, 'src'), { recursive: true });
fs.writeFileSync(path.join(HERE, 'src/edit.json'), JSON.stringify({
  fps: FPS, seconds: total, voiceEnd: timeline.seconds, parts, short, cuts, cam, rings, cues: captions.cues, lines: words,
  segments: segments.map(({ t, end, take }) => ({ t, end, take })) }));

if (process.argv.includes('--plan')) {
  for (const s of segments) if (s.take) console.log(`${s.t.toFixed(2).padStart(7)} ${(s.end - s.t).toFixed(2).padStart(5)} s  ${s.take} ${s.from.toFixed(2)}${s.hold !== undefined ? ` hold ${s.hold.toFixed(2)}` : ''}${s.cut ? ' (wait cut)' : ''}`);
  process.exit(0);
}
const media = path.join(HERE, 'public/media');
const work = path.join(ROOT, 'assets/generated/segments');
fs.mkdirSync(media, { recursive: true }); fs.rmSync(work, { recursive: true, force: true }); fs.mkdirSync(work, { recursive: true });
const run = (args) => promisify(execFile)(FFMPEG, ['-v', 'error', '-y', ...args]);
const list = [];
const jobs = segments.map((s, i) => () => {
  const frames = Math.round(s.end * FPS) - Math.round(s.t * FPS);
  const out = path.join(work, String(i).padStart(2, '0') + '.mp4').replaceAll('\\', '/');
  const enc = ['-frames:v', String(frames), '-c:v', 'libx264', '-crf', '14', '-preset', 'veryfast', '-g', '15', '-pix_fmt', 'yuv420p', '-r', String(FPS), out];
  list[i] = `file '${out}'`;
  if (!s.take) return run(['-f', 'lavfi', '-i', `color=c=black:s=2560x1440:r=${FPS}`, ...enc]);
  const until = Math.min(s.hold ?? Infinity, take(s.take).seconds - 0.05);
  const input = path.join(TAKES, s.take + '.mp4');
  return run(['-ss', s.from.toFixed(3), '-t', Math.max(0.04, until - s.from).toFixed(3), '-i', input, '-vf', `fps=${FPS},tpad=stop_mode=clone:stop_duration=${(frames / FPS + 1).toFixed(2)}`, ...enc]);
});
const next = jobs.values();
await Promise.all([1, 2, 3, 4].map(async () => { for (const job of next) await job(); }));
fs.writeFileSync(path.join(work, 'list.txt'), list.join('\n'));
await run(['-f', 'concat', '-safe', '0', '-i', path.join(work, 'list.txt'), '-c', 'copy', '-movflags', '+faststart', path.join(media, 'app.mp4')]);
console.log(`app.mp4: ${segments.length} segments, ${total.toFixed(2)} s`);
