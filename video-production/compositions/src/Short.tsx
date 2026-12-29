import React from 'react';
import { Sequence, useCurrentFrame } from 'remotion';
import { AppWindow } from './Demo';
import { at, Background, C, Captions, Check, clamp, Clock, Cross, DISPLAY, edit, In, Mark, MONO, rise, TEXT, useT } from './lib';

// The Short, 1080 x 1920: parts of the same narration and the same recordings, in a layout for a phone.
const parts = edit.short as unknown as [number, number][];
export const shortSeconds = parts.reduce((s, [a, b]) => s + b - a, 0);
const W = 1080;

const Big: React.FC<{ y: number; size?: number; children: React.ReactNode }> = ({ y, size = 104, children }) => (
  <div style={{ position: 'absolute', left: 50, right: 50, top: y, textAlign: 'center', fontFamily: DISPLAY, fontWeight: 700, fontSize: size, lineHeight: 1.08, letterSpacing: -2.5, color: C.white }}>{children}</div>
);
const Slip: React.FC<{ y: number; from: number; tone: string; name: string; note: string; bad?: boolean }> = ({ y, from, tone, name, note, bad }) => (
  <In from={from} y={40} style={{ position: 'absolute', left: 110, top: y }}>
    <div style={{ width: 860, height: 170, boxSizing: 'border-box', borderRadius: 24, border: `3px solid ${tone}`, background: C.panel, boxShadow: `0 0 40px ${tone}33`, display: 'flex', alignItems: 'center', gap: 34, padding: '0 40px' }}>
      {bad ? <Cross size={76} /> : <Check size={76} color={tone} />}
      <div><div style={{ fontFamily: DISPLAY, fontWeight: 700, fontSize: 54, color: C.white }}>{name}</div><div style={{ fontFamily: TEXT, fontWeight: 500, fontSize: 34, color: C.muted }}>{note}</div></div>
    </div>
  </In>
);

const Open: React.FC = () => {
  const swap = at('this-is', undefined, -0.35);
  const t = useT();
  return (
    <>
      <In from={-0.5} to={swap} y={0} style={{ position: 'absolute', inset: 0 }}>
        <Big y={260}>AI agents<br />call tools.</Big>
        <In from={at('fail', 'and')} style={{ position: 'absolute', inset: 0 }}><Big y={500}><span style={{ color: C.warn }}>Tools fail.</span></Big></In>
        <Slip y={720} from={at('lost', 'goes')} tone={C.ok} name="Refund paid" note="RM 32.00" />
        <Slip y={920} from={at('lost', 'the#2')} tone={C.warn} name="Reply lost" note="The agent never hears back" bad />
        <Slip y={1120} from={at('twice', 'tries')} tone={C.warn} name="Refund paid, again" note="RM 32.00" />
      </In>
      <In from={swap + 0.25} y={0} style={{ position: 'absolute', inset: 0 }}>
        <div style={{ position: 'absolute', left: 0, right: 0, top: 420, display: 'flex', justifyContent: 'center' }}><Mark size={300} draw={rise(t, swap + 0.25, 1.1)} /></div>
        <Big y={720} size={176}>TwiceShy</Big>
        <In from={at('this-is', 'refund')} style={{ position: 'absolute', inset: 0 }}><Big y={960} size={62}>Built so that money moves <span style={{ color: C.ok }}>once</span></Big></In>
      </In>
    </>
  );
};
const Close: React.FC = () => {
  const t = useT();
  return (
    <>
      <div style={{ position: 'absolute', left: 0, right: 0, top: 380, display: 'flex', justifyContent: 'center' }}><Mark size={300} /></div>
      <Big y={690} size={176}>TwiceShy</Big>
      <Big y={980} size={86}>AI agents retry.<br /><span style={{ color: t > at('end', 'money') - 0.05 ? C.ok : 'transparent' }}>Money should not.</span></Big>
      <In from={at('end', 'money', 0.6)} style={{ position: 'absolute', left: 0, right: 0, top: 1270, textAlign: 'center' }}><span style={{ display: 'inline-block', fontFamily: MONO, fontWeight: 500, fontSize: 34, color: C.white, border: `3px solid ${C.blue}`, background: `${C.blue}24`, borderRadius: 16, padding: '20px 26px' }}>github.com/kamazaynutdinov0210/TwiceShy</span></In>
      <In from={at('end', 'money', 0.9)} style={{ position: 'absolute', left: 90, right: 90, top: 1410, textAlign: 'center', fontFamily: TEXT, fontWeight: 500, fontSize: 30, lineHeight: 1.45, color: C.muted }}>Recorded from the running app: fictional shop, simulated payments, replayed model answers.</In>
    </>
  );
};
const Live: React.FC<{ start: number }> = ({ start }) => {
  const t = useT();
  const title = t < at('dies', undefined, -0.3) ? <>Kill the worker<br />mid-refund</> : t < at('there', undefined, -0.1) ? <>Paid. Not saved.<br /><span style={{ color: C.warn }}>Now what?</span></> : <>Found, not repeated.<br /><span style={{ color: C.ok }}>One refund.</span></>;
  return (
    <>
      <Big y={250} size={92}>{title}</Big>
      <AppWindow x={40} y={510} w={1000} h={900} start={start} wide={0.78} />
      <div style={{ position: 'absolute', left: 0, right: 0, top: 1432, textAlign: 'center', fontFamily: MONO, fontWeight: 500, fontSize: 28, color: C.muted }}>recorded from the running app</div>
    </>
  );
};
const Part: React.FC<{ start: number; n: number }> = ({ start, n }) => {
  const t = start + useCurrentFrame() / edit.fps;
  return (
    <Clock.Provider value={t}>
      {n === 0 ? <Open /> : n === parts.length - 1 ? <Close /> : <Live start={start} />}
      {n < parts.length - 1 && <Captions y={1590} size={68} width={W - 110} />}
    </Clock.Provider>
  );
};
export const Short: React.FC = () => {
  const now = useCurrentFrame() / edit.fps;
  let from = 0;
  return (
    <div style={{ position: 'absolute', inset: 0, overflow: 'hidden', background: C.bg }}>
      <Background />
      {parts.map(([a, b], n) => {
        const len = Math.round((b - a) * edit.fps), at0 = from; from += len;
        return <Sequence key={n} from={at0} durationInFrames={len}><Part start={a} n={n} /></Sequence>;
      })}
      <div style={{ position: 'absolute', inset: 0, background: C.bg, opacity: clamp((now - (shortSeconds - 0.5)) / 0.5) }} />
    </div>
  );
};
