import '@fontsource/space-grotesk/latin-500.css';
import '@fontsource/space-grotesk/latin-700.css';
import '@fontsource/inter/latin-400.css';
import '@fontsource/inter/latin-500.css';
import '@fontsource/inter/latin-600.css';
import '@fontsource/jetbrains-mono/latin-500.css';
import React from 'react';
import { continueRender, delayRender, useCurrentFrame, useVideoConfig } from 'remotion';
import edit from './edit.json';

export const C = { bg: '#050711', panel: '#0B1020', line: '#1C2742', blue: '#246BFD', hi: '#4D8DFF', white: '#F5F7FF', muted: '#8793AA', ok: '#29D391', warn: '#FFB84D' };
export const DISPLAY = '"Space Grotesk", sans-serif', TEXT = 'Inter, sans-serif', MONO = '"JetBrains Mono", monospace';

const wait = delayRender('fonts');
Promise.all(['700 40px "Space Grotesk"', '500 40px "Space Grotesk"', '400 20px Inter', '500 20px Inter', '600 20px Inter', '500 20px "JetBrains Mono"']
  .map((f) => document.fonts.load(f))).then(() => continueRender(wait));

export { edit };
type Lines = Record<string, { start: number; end: number; words: [string, number][] }>;
const lines = edit.lines as unknown as Lines;
// When a sentence starts, or a word in it ("this#2" is the second "this"). Same rule as edit.mjs.
export function at(id: string, word?: string, offset = 0): number {
  if (!word) return lines[id].start + offset;
  const [text, nth = '1'] = word.toLowerCase().split('#');
  const hit = lines[id].words.filter(([w]) => w === text)[Number(nth) - 1];
  if (!hit) throw new Error(`no word "${word}" in "${id}"`);
  return hit[1] + offset;
}

export const Clock = React.createContext<number | null>(null);         // the Short sets its own time
export const useT = () => { const own = React.useContext(Clock); const f = useCurrentFrame(); const { fps } = useVideoConfig(); return own ?? f / fps; };
export const clamp = (x: number, a = 0, b = 1) => Math.min(b, Math.max(a, x));
export const out = (k: number) => 1 - (1 - clamp(k)) ** 3;
export const inOut = (k: number) => { const x = clamp(k); return x < 0.5 ? 4 * x ** 3 : 1 - (-2 * x + 2) ** 3 / 2; };
export const mix = (a: number, b: number, k: number) => a + (b - a) * k;
export const rise = (t: number, t0: number, d = 0.45) => out((t - t0) / d);     // 0 before t0, then eases to 1

// Slides up and fades in at `from`; fades out at `to`.
export const In: React.FC<{ from: number; to?: number; y?: number; x?: number; d?: number; style?: React.CSSProperties; children?: React.ReactNode }> =
  ({ from, to = Infinity, y = 22, x = 0, d = 0.45, style, children }) => {
    const t = useT();
    if (t < from - 0.02 || t > to + 0.3) return null;
    const k = rise(t, from, d), gone = clamp((t - to) / 0.25);
    return <div style={{ opacity: k * (1 - gone), transform: `translate(${x * (1 - k)}px, ${y * (1 - k)}px)`, ...style }}>{children}</div>;
  };

export const Box: React.FC<{ x: number; y: number; w: number; h?: number; lit?: number; tone?: string; style?: React.CSSProperties; children?: React.ReactNode }> =
  ({ x, y, w, h, lit = 0, tone = C.blue, style, children }) => (
    <div style={{ position: 'absolute', left: x, top: y, width: w, height: h, boxSizing: 'border-box', borderRadius: 18, padding: '24px 26px',
      background: `linear-gradient(180deg, ${C.panel}, #080C19)`, border: `2px solid ${lit > 0.02 ? mixHex(C.line, tone, lit) : C.line}`,
      boxShadow: lit > 0.02 ? `0 0 ${46 * lit}px ${tone}44` : 'none', ...style }}>{children}</div>
  );

export function mixHex(a: string, b: string, k: number) {
  const p = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const [x, y] = [p(a), p(b)];
  return `rgb(${x.map((v, i) => Math.round(mix(v, y[i], clamp(k)))).join(',')})`;
}

export const Background: React.FC = () => (
  <div style={{ position: 'absolute', inset: 0, backgroundColor: C.bg,
    backgroundImage: 'radial-gradient(1100px 720px at 50% 38%, rgba(36,107,253,.20), rgba(36,107,253,.05) 55%, transparent 75%), radial-gradient(700px 480px at 88% 100%, rgba(36,107,253,.10), transparent 70%)' }}>
    <div style={{ position: 'absolute', inset: 0, opacity: 0.5,
      backgroundImage: `radial-gradient(${C.line} 1.6px, transparent 1.7px)`, backgroundSize: '48px 48px',
      WebkitMaskImage: 'radial-gradient(900px 600px at 50% 42%, transparent 30%, #000)' }} />
  </div>
);

// The product's own logo (twiceshy/web/static/mark.svg). `draw` runs from 0 to 1.
export const Mark: React.FC<{ size: number; draw?: number }> = ({ size, draw = 1 }) => {
  const id = React.useId().replace(/[^a-z0-9]/gi, '');
  return (
    <svg width={size} height={size} viewBox="2 4 30 26">
      <defs><linearGradient id={id} x1="0" y1="0" x2="1" y2="1"><stop offset="0" stopColor="#FF4FC8" /><stop offset="1" stopColor="#A65BDF" /></linearGradient></defs>
      <circle cx="21.5" cy="17" r="9" fill="none" stroke="#C69AFF" strokeOpacity={0.62 * clamp(draw * 2 - 1)} strokeWidth="1.5" strokeDasharray="2.4 3.1" />
      <circle cx="13" cy="17" r="9" fill="none" stroke={`url(#${id})`} strokeWidth="2.6" strokeDasharray={56.6} strokeDashoffset={56.6 * (1 - clamp(draw * 1.6))} transform="rotate(-90 13 17)" />
    </svg>
  );
};

const RISK = new Set(['fail', 'lost', 'twice', 'failure', 'again', 'neverarrives', 'dies', 'unknown', 'rm5000', 'notguess', 'threelookups', '6', '8', 'nobody']);
const GOOD = new Set(['once', 'exactlyonce', 'alreadythere', 'onerefund', 'found', 'nomoneymoves', 'none', 'approves', '2033', 'moneyshouldnot']);
type Word = { w: string; key: boolean; t: number };
type Cue = { line: string; start: number; end: number; words: Word[] };

// Words appear with the voice. Words that belong together as a key phrase share one box.
export const Captions: React.FC<{ y: number; size: number; width: number }> = ({ y, size, width }) => {
  const t = useT();
  const cue = (edit.cues as Cue[]).find((c) => t >= c.start - 0.04 && t < c.end);
  if (!cue) return null;
  const groups: Word[][] = [];
  cue.words.forEach((w, i) => { if (i && w.key && cue.words[i - 1].key) groups[groups.length - 1].push(w); else groups.push([w]); });
  const show = (w: Word) => { const k = clamp((t - w.t + 0.05) / 0.16); return { opacity: k, clipPath: `inset(-20% ${100 - 100 * k}% -20% 0)` }; };
  return (
    <div style={{ position: 'absolute', left: '50%', top: y, width, marginLeft: -width / 2, transform: 'translateY(-50%)', textAlign: 'center',
      fontFamily: DISPLAY, fontWeight: 700, fontSize: size, lineHeight: 1.32, color: C.white, letterSpacing: -0.5 }}>
      {groups.map((g, i) => {
        if (!g[0].key) return <span key={i} style={{ display: 'inline-block', marginRight: size * 0.26, ...show(g[0]) }}>{g[0].w}</span>;
        const name = g.map((w) => w.w).join('').toLowerCase().replace(/[^a-z0-9]/g, '');
        const tone = RISK.has(name) ? C.warn : GOOD.has(name) ? C.ok : C.blue;
        const k = clamp((t - g[0].t + 0.05) / 0.16);
        const len = g.map((w) => w.w.length + 1), all = len.reduce((a, b) => a + b, 0);
        const said = g.reduce((a, w, j) => a + len[j] * clamp((t - w.t + 0.05) / 0.16), 0) / all;       // the box grows with its words
        const dot = { position: 'absolute' as const, width: size * 0.15, height: size * 0.15, borderRadius: '50%', background: tone, border: `2px solid ${C.bg}` };
        return (
          <span key={i} style={{ position: 'relative', display: 'inline-block', padding: `0 ${size * 0.2}px`, marginRight: size * 0.26, borderRadius: size * 0.1, opacity: k,
            clipPath: said < 1 ? `inset(-30% ${100 - 100 * said}% -30% -30%)` : undefined, background: tone, color: tone === C.blue ? C.white : C.bg }}>
            {g.map((w, j) => <span key={j} style={{ display: 'inline-block', marginRight: j < g.length - 1 ? size * 0.24 : 0, ...show(w) }}>{w.w}</span>)}
            <i style={{ ...dot, left: -size * 0.09, top: -size * 0.09 }} /><i style={{ ...dot, right: -size * 0.09, bottom: -size * 0.09 }} />
          </span>
        );
      })}
    </div>
  );
};

type Cam = { t: number; x: number; y: number; z: number; d: number };
export function camera(t: number): [number, number, number] {
  const list = edit.cam as Cam[];
  let now: [number, number, number] = [640, 360, 1];
  for (const c of list) {
    if (c.t > t) break;
    const k = inOut((t - c.t) / c.d);
    now = [mix(now[0], c.x, k), mix(now[1], c.y, k), mix(now[2], c.z, k)];
  }
  return now;
}

export const Check: React.FC<{ size?: number; color?: string }> = ({ size = 34, color = C.ok }) => (
  <svg width={size} height={size} viewBox="0 0 24 24"><circle cx="12" cy="12" r="11" fill={color} fillOpacity=".16" stroke={color} strokeWidth="1.6" /><path d="M7 12.4l3.4 3.4L17 9" fill="none" stroke={color} strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
);
export const Cross: React.FC<{ size?: number; color?: string }> = ({ size = 34, color = C.warn }) => (
  <svg width={size} height={size} viewBox="0 0 24 24"><circle cx="12" cy="12" r="11" fill={color} fillOpacity=".16" stroke={color} strokeWidth="1.6" /><path d="M8 8l8 8M16 8l-8 8" stroke={color} strokeWidth="2.4" strokeLinecap="round" /></svg>
);
