// The sound: narration, with the music bed lowered while the voice speaks, brought to -14 LUFS (YouTube's own level).
//   node mix.mjs                              writes ../audio/final_mix.wav
//   node mix.mjs PICTURE.mp4 OUTPUT.mp4       also joins it with a rendered picture
//   node mix.mjs PICTURE.mp4 OUTPUT.mp4 short the same for the vertical Short
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import edit from './src/edit.json' with { type: 'json' };

const FFMPEG = process.env.FFMPEG ?? 'ffmpeg';
const audio = path.resolve(import.meta.dirname, '../audio'), music = path.resolve(import.meta.dirname, '../assets/generated/music.wav');
const run = (args) => { const r = spawnSync(FFMPEG, ['-hide_banner', '-y', ...args], { encoding: 'utf8', maxBuffer: 1 << 28 }); if (r.status !== 0) throw new Error(r.stderr.slice(-2000)); return r.stderr; };
const [picture, output, kind] = process.argv.slice(2);
const parts = kind === 'short' ? edit.short : [[0, edit.seconds]];
const seconds = parts.reduce((sum, [a, b]) => sum + b - a, 0);
const mixed = path.join(audio, kind === 'short' ? 'short_mix.wav' : 'final_mix.wav');
const cut = `[0:a]apad=pad_dur=20,asplit=${parts.length}${parts.map((_, i) => `[i${i}]`).join('')};` + parts.map(([a, b], i) => `[i${i}]atrim=${a}:${b},asetpts=PTS-STARTPTS[p${i}];`).join('')
  + `${parts.map((_, i) => `[p${i}]`).join('')}concat=n=${parts.length}:v=0:a=1[voice];`;
const graph = `${cut}[voice]aresample=48000,highpass=f=70,equalizer=f=220:t=q:w=1.1:g=-1.5,equalizer=f=4200:t=q:w=1.2:g=1.5,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=140:makeup=1.6,pan=stereo|c0=c0|c1=c0,apad,atrim=0:${seconds},asplit[v][key];`
  + `[1:a]atrim=0:${seconds},afade=t=out:st=${seconds - 2.5}:d=2.5,volume=-15dB[m];[m][key]sidechaincompress=threshold=0.02:ratio=5:attack=60:release=700[bed];[v][bed]amix=inputs=2:normalize=0`;
const measure = run(['-i', path.join(audio, 'final_voiceover.wav'), '-i', music, '-filter_complex', `${graph},loudnorm=I=-14:TP=-2.5:LRA=7:print_format=json[a]`, '-map', '[a]', '-f', 'null', '-']);
const m = JSON.parse(measure.slice(measure.lastIndexOf('{'), measure.lastIndexOf('}') + 1));
run(['-i', path.join(audio, 'final_voiceover.wav'), '-i', music, '-filter_complex',
  `${graph},loudnorm=I=-14:TP=-2.5:LRA=7:measured_I=${m.input_i}:measured_TP=${m.input_tp}:measured_LRA=${m.input_lra}:measured_thresh=${m.input_thresh}:offset=${m.target_offset}[a]`,
  '-map', '[a]', '-ar', '48000', '-c:a', 'pcm_s16le', mixed]);
console.log(`${path.basename(mixed)}: ${seconds.toFixed(2)} s, ${m.input_i} LUFS before levelling`);
if (picture) {
  run(['-i', picture, '-i', mixed, '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-shortest', '-movflags', '+faststart',
    '-metadata', 'title=TwiceShy product demo', output]);
  console.log(output);
}
