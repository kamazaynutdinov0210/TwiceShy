import React from 'react';
import { OffthreadVideo, staticFile } from 'remotion';
import { at, Background, C, camera, Captions, clamp, DISPLAY, edit, Mark, MONO, rise, useT } from './lib';
import { Agents, End, Hood, Hook, Nobody, Problem } from './scenes';

export const WIN = { x: 208, y: 86, w: 1504, h: 846 };

// The real app: one video, cut to the narration by edit.mjs. The camera only moves and enlarges the picture.
export const AppWindow: React.FC<{ x: number; y: number; w: number; h: number; start?: number; wide?: number }> = ({ x, y, w, h, start = 0, wide = 1 }) => {
  const t = useT();
  const on = edit.segments.filter((s) => s.take);
  const now = on.find((s) => t >= s.t && t < s.end);
  if (!now) return null;
  let i = on.indexOf(now), a = now.t, b = now.end;
  for (let k = i; k > 0 && on[k - 1].end === on[k].t; k--) a = on[k - 1].t;
  for (let k = i; k < on.length - 1 && on[k].end === on[k + 1].t; k++) b = on[k + 1].end;
  const k = rise(t, a, 0.5), gone = clamp((t - (b - 0.25)) / 0.25);
  const [cx, cy, z0] = camera(t);
  const s = Math.max(w / 1280, h / 720), z = Math.max(1, z0 * wide) * s;
  // In the narrow picture of the Short, a shot that shows the page's main column starts at that column's edge.
  const column = wide < 1 && cx - 640 / z0 < 310 ? 276 * z : Infinity;
  const left = clamp(Math.min(cx * z - w / 2, column), 0, 1280 * z - w), top = clamp(cy * z - h / 2, 0, 720 * z - h);
  const cut = edit.cuts.find((c) => t >= c && t < c + 2.4);
  return (
    <div style={{ position: 'absolute', left: x, top: y, width: w, height: h, borderRadius: 18, overflow: 'hidden', border: `2px solid ${C.blue}66`, boxShadow: `0 0 70px ${C.blue}33`, background: '#0B090E',
      opacity: k * (1 - gone), transform: `translateY(${34 * (1 - k)}px) scale(${0.97 + 0.03 * k})` }}>
      <div style={{ position: 'absolute', left: -left, top: -top, width: 1280 * z, height: 720 * z }}>
        <OffthreadVideo src={staticFile('media/app.mp4')} muted trimBefore={Math.round(start * edit.fps)} style={{ width: '100%', height: '100%', display: 'block' }} />
        {edit.rings.filter((r) => t >= r.from && t < r.to + 0.2).map((r, n) => {
          const tone = r.tone === 'ok' ? C.ok : r.tone === 'warn' ? C.warn : C.hi, k = rise(t, r.from, 0.35), pad = 7 + 10 * (1 - k);
          return <div key={n} style={{ position: 'absolute', left: (r.x - pad) * z, top: (r.y - pad) * z, width: (r.w + 2 * pad) * z, height: (r.h + 2 * pad) * z, boxSizing: 'border-box',
            border: `4px solid ${tone}`, borderRadius: 16, opacity: k * clamp((r.to + 0.2 - t) / 0.2) }} />;
        })}
      </div>
      {cut !== undefined && <div style={{ position: 'absolute', right: 22, bottom: 20, opacity: Math.min(rise(t, cut, 0.3), clamp((cut + 2.4 - t) / 0.3)), fontFamily: MONO, fontWeight: 500, fontSize: 24, color: C.white, background: `${C.bg}e6`, border: `2px solid ${C.line}`, borderRadius: 10, padding: '8px 18px' }}>wait cut from the recording</div>}
    </div>
  );
};

const Header: React.FC = () => {
  const t = useT();
  const part = [...edit.parts].reverse().find((p) => t >= p.t)!;
  const live = edit.segments.some((s) => s.take && t >= s.t && t < s.end);
  if (!part.name) return null;
  const k = rise(t, part.t);
  return (
    <>
      <div style={{ position: 'absolute', left: WIN.x, top: 26, display: 'flex', gap: 22, alignItems: 'center', opacity: k, fontFamily: MONO, fontWeight: 500, fontSize: 24 }}>
        <span style={{ color: C.white, border: `2px solid ${C.line}`, borderBottomColor: C.blue, background: C.panel, borderRadius: 8, padding: '4px 16px' }}>{part.name}</span>
        {live && <span style={{ color: C.muted }}>recorded from the running app</span>}
      </div>
      <div style={{ position: 'absolute', right: 1920 - WIN.x - WIN.w, top: 24, display: 'flex', gap: 14, alignItems: 'center' }}><Mark size={46} /><span style={{ fontFamily: DISPLAY, fontWeight: 700, fontSize: 30, color: C.white }}>TwiceShy</span></div>
    </>
  );
};

export const Demo: React.FC = () => {
  const t = useT();
  return (
    <div style={{ position: 'absolute', inset: 0, overflow: 'hidden', background: C.bg }}>
      <Background />
      <Header />
      {t < at('prompt') && <Hook />}
      {t > at('fail') && t < at('three') && <Problem />}
      {t > at('shop') && t < at('mug') && <Agents />}
      <Nobody /><Hood /><End />
      <AppWindow {...WIN} />
      {t < at('end', undefined, -0.05) && <Captions y={1005} size={56} width={1700} />}
      <div style={{ position: 'absolute', inset: 0, background: C.bg, opacity: clamp((t - (edit.seconds - 0.7)) / 0.7) }} />
    </div>
  );
};
