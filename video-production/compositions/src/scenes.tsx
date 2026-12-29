import React from 'react';
import { at, Box, C, Check, clamp, Cross, DISPLAY, In, Mark, mix, mixHex, MONO, out, rise, TEXT, useT, edit } from './lib';

const Title: React.FC<{ y: number; size?: number; children: React.ReactNode }> = ({ y, size = 92, children }) => (
  <div style={{ position: 'absolute', left: 0, right: 0, top: y, textAlign: 'center', fontFamily: DISPLAY, fontWeight: 700, fontSize: size, lineHeight: 1.1, letterSpacing: -2, color: C.white }}>{children}</div>
);
const Kind: React.FC<{ color?: string; children: React.ReactNode }> = ({ color = C.hi, children }) => (
  <div style={{ fontFamily: MONO, fontWeight: 500, fontSize: 19, letterSpacing: 0.5, color, textTransform: 'uppercase' }}>{children}</div>
);
const Name: React.FC<{ size?: number; children: React.ReactNode }> = ({ size = 34, children }) => (
  <div style={{ fontFamily: DISPLAY, fontWeight: 700, fontSize: size, lineHeight: 1.2, color: C.white, letterSpacing: -0.5 }}>{children}</div>
);
const Small: React.FC<{ color?: string; size?: number; children: React.ReactNode }> = ({ color = C.muted, size = 24, children }) => (
  <div style={{ fontFamily: TEXT, fontWeight: 500, fontSize: size, lineHeight: 1.4, color }}>{children}</div>
);

// 1 ---------------------------------------------------------------------------------------------------------------
export const Hook: React.FC = () => {
  const t = useT();
  const swap = at('this-is', undefined, -0.35);
  const call = 'refund(order: "ORD-1006", amount: "RM 32.00")';
  const typed = call.slice(0, Math.floor(call.length * clamp((t - 0.5) / 1.5)));
  const failed = rise(t, at('fail', 'fail')), twice = rise(t, at('twice', 'twice'));
  const card = (x: number, from: number, body: React.ReactNode, lit = 0, tone = C.ok) => (
    <In from={from} y={40} style={{ position: 'absolute', left: x, top: 520 }}><Box x={0} y={0} w={500} h={210} lit={lit} tone={tone}>{body}</Box></In>
  );
  return (
    <>
      <In from={-0.5} to={swap} style={{ position: 'absolute', inset: 0 }}>
        <Title y={150}>AI agents call tools.</Title>
        <In from={at('fail', 'and')} style={{ position: 'absolute', inset: 0 }}><Title y={256}><span style={{ color: C.warn }}>Tools fail.</span></Title></In>
        <div style={{ position: 'absolute', left: 430, width: 1060, top: 400, height: 76, borderRadius: 14, boxSizing: 'border-box', border: `2px solid ${mixHex(C.line, C.warn, failed)}`, background: '#070B17',
          display: 'flex', alignItems: 'center', padding: '0 28px', fontFamily: MONO, fontWeight: 500, fontSize: 30, color: C.white }}>
          <span style={{ color: C.hi, marginRight: 18 }}>agent ›</span>{typed}<span style={{ opacity: t % 0.9 < 0.45 ? 1 : 0, color: C.hi }}>▏</span>
        </div>
        {card(170, at('lost', 'goes'), <><Kind color={C.ok}>Payment provider</Kind><Name size={40}>Refund paid</Name><div style={{ display: 'flex', gap: 14, alignItems: 'center', marginTop: 16 }}><Check /><Small color={C.white} size={28}>RM 32.00</Small></div></>, 0.5)}
        {card(710, at('lost', 'the#2'), <><Kind color={C.warn}>Reply to the agent</Kind><Name size={40}>Connection dropped</Name><div style={{ display: 'flex', gap: 14, alignItems: 'center', marginTop: 16 }}><Cross /><Small color={C.white} size={28}>never arrives</Small></div></>, 0.5, C.warn)}
        {card(1250, at('twice', 'tries'), <><Kind color={C.warn}>Payment provider</Kind><Name size={40}>Refund paid, again</Name><div style={{ display: 'flex', gap: 14, alignItems: 'center', marginTop: 16 }}><Check color={C.warn} /><Small color={C.white} size={28}>RM 32.00</Small></div></>, 0.35 + 0.65 * twice, C.warn)}
        <In from={at('twice', 'customer')} style={{ position: 'absolute', left: 0, right: 0, top: 786, textAlign: 'center' }}><Small size={34} color={C.white}>One broken mug. <b style={{ color: C.warn }}>RM 64.00</b> refunded.</Small></In>
      </In>
      <In from={swap + 0.25} to={at('prompt', undefined, -0.45)} y={0} style={{ position: 'absolute', inset: 0 }}>
        <div style={{ position: 'absolute', left: 0, right: 0, top: 190, display: 'flex', justifyContent: 'center', transform: `scale(${mix(0.9, 1, rise(t, swap + 0.2, 0.9))})` }}><Mark size={230} draw={rise(t, swap + 0.25, 1.1)} /></div>
        <Title y={430} size={150}>TwiceShy</Title>
        <In from={at('this-is', 'refund')} style={{ position: 'absolute', left: 0, right: 0, top: 622, textAlign: 'center' }}><Small size={42} color={C.white}>A refund agent built so that money moves <b style={{ color: C.ok }}>once</b>.</Small></In>
        <div style={{ position: 'absolute', left: 0, right: 0, top: 730, display: 'flex', gap: 22, justifyContent: 'center' }}>
          {([['crashes', 'crashes'], ['times', 'time-outs'], ['retries', 'retries']] as const).map(([word, label]) => (
            <In key={word} from={at('this-is', word)}><div style={{ fontFamily: MONO, fontWeight: 500, fontSize: 30, color: C.white, border: `2px solid ${C.blue}`, background: `${C.blue}22`, borderRadius: 12, padding: '12px 26px' }}>{label}</div></In>
          ))}
        </div>
      </In>
    </>
  );
};

// 2 ---------------------------------------------------------------------------------------------------------------
export const Problem: React.FC = () => {
  const t = useT();
  const steps: [string, string, string][] = [['really', '1', 'Write down the intent before the call'], ['that', '2', 'Send it with a key the provider knows'], ['part', '3', 'No answer? Ask the provider first']];
  return (
    <In from={at('prompt', undefined, -0.3)} to={at('shop', undefined, -0.6)} y={0} style={{ position: 'absolute', inset: 0 }}>
      <div style={{ position: 'absolute', left: 0, right: 0, top: 190, textAlign: 'center' }}>
        <span style={{ position: 'relative', fontFamily: DISPLAY, fontWeight: 700, fontSize: 84, color: C.muted, letterSpacing: -2 }}>A better prompt
          <i style={{ position: 'absolute', left: -10, top: '54%', height: 8, borderRadius: 4, background: C.warn, width: `${102 * out((t - at('prompt', 'not')) / 0.5)}%` }} /></span>
      </div>
      <In from={at('system')} style={{ position: 'absolute', left: 0, right: 0, top: 310, textAlign: 'center' }}><span style={{ fontFamily: DISPLAY, fontWeight: 700, fontSize: 84, letterSpacing: -2, color: C.white }}>A system that <span style={{ color: C.hi }}>knows what happened</span></span></In>
      {steps.map(([word, n, text], i) => (
        <In key={n} from={at('system', word)} style={{ position: 'absolute', left: 510, top: 480 + i * 122 }}>
          <Box x={0} y={0} w={900} h={102} lit={0.45} style={{ display: 'flex', alignItems: 'center', gap: 26, padding: '0 30px' }}><span style={{ fontFamily: MONO, fontWeight: 500, fontSize: 34, color: C.hi }}>{n}</span><Name size={36}>{text}</Name></Box>
        </In>
      ))}
    </In>
  );
};

// 3 ---------------------------------------------------------------------------------------------------------------
export const Agents: React.FC = () => {
  const t = useT();
  const nodes = [
    { kind: 'AI agent', name: 'Intake', sub: 'Reads the message', t: at('three', 'read'), tone: C.hi },
    { kind: 'AI · read only', name: 'Investigator', sub: 'Order, shipment, past refunds', t: at('three', 'look'), tone: C.hi },
    { kind: 'AI · fresh eyes', name: 'Reviewer', sub: 'Checks each refund proposal', t: at('three', 'check'), tone: C.hi },
    { kind: 'Code', name: 'Policy', sub: 'Limits and evidence rules', t: at('propose', 'policy', -0.2), tone: C.white },
    { kind: 'Code', name: 'Executor', sub: 'The only part that moves money', t: at('executor', 'one', -0.1), tone: C.ok }];
  const W = 312, G = 32, X = (1920 - 5 * W - 4 * G) / 2;
  const zones = [{ label: 'AI proposes', a: 0, b: 2, t: at('propose', 'propose'), tone: C.hi }, { label: 'Code decides', a: 3, b: 3, t: at('propose', 'decides'), tone: C.white }, { label: 'The executor acts', a: 4, b: 4, t: at('executor', 'move'), tone: C.ok }];
  return (
    <In from={at('three', undefined, -0.3)} to={at('mug', undefined, -0.6)} y={0} style={{ position: 'absolute', inset: 0 }}>
      <Title y={150} size={76}>{t < at('propose', undefined, -0.1) ? 'Three AI agents' : t < at('executor', undefined, -0.1) ? 'Agents only propose' : 'Who may do what'}</Title>
      <svg width={1920} height={1080} style={{ position: 'absolute', inset: 0 }}>
        {nodes.slice(1).map((n, i) => { const x = X + (i + 1) * (W + G) - G; return <line key={i} x1={x} y1={485} x2={x + G * rise(t, n.t)} y2={485} stroke={n.tone} strokeWidth={4} />; })}
      </svg>
      {nodes.map((n, i) => {
        const k = rise(t, n.t), base = i < 3 ? rise(t, at('three') + i * 0.18) : rise(t, at('propose', undefined, -0.1) + (i - 3) * 0.18);
        return (
          <div key={n.name} style={{ opacity: base * (0.45 + 0.55 * k), transform: `translateY(${24 * (1 - base)}px)` }}>
            <Box x={X + i * (W + G)} y={350} w={W} h={270} lit={k} tone={n.tone === C.white ? C.blue : n.tone}>
              <Kind color={n.tone === C.white ? C.muted : n.tone}>{n.kind}</Kind><div style={{ height: 12 }} /><Name size={40}>{n.name}</Name><div style={{ height: 12 }} /><Small size={25}>{n.sub}</Small>
            </Box>
          </div>
        );
      })}
      {zones.map((z) => (
        <In key={z.label} from={z.t} style={{ position: 'absolute', left: X + z.a * (W + G), width: (z.b - z.a + 1) * W + (z.b - z.a) * G, top: 680, textAlign: 'center' }}>
          <div style={{ height: 6, borderRadius: 3, background: z.tone, marginBottom: 24 }} /><Name size={z.a === 0 ? 56 : 38}><span style={{ color: z.tone }}>{z.label}</span></Name>
        </In>
      ))}
    </In>
  );
};

// 5 ---------------------------------------------------------------------------------------------------------------
export const Nobody: React.FC = () => (
  <In from={at('nobody', undefined, -0.3)} to={at('lookups', undefined, -0.45)} y={0} style={{ position: 'absolute', inset: 0 }}>
    <Title y={330} size={120}>What if <span style={{ color: C.warn }}>nobody</span><br />can tell?</Title>
    <div style={{ position: 'absolute', left: 0, right: 0, top: 640, textAlign: 'center' }}><Small size={36}>The reply is lost, and the provider cannot be asked.</Small></div>
  </In>
);

// 6 ---------------------------------------------------------------------------------------------------------------
const Row: React.FC<{ left: string; right?: string; tone?: string; lit?: boolean }> = ({ left, right, tone = C.muted, lit }) => (
  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '17px 22px', borderRadius: 12, border: `2px solid ${lit ? C.blue : C.line}`, background: lit ? `${C.blue}1c` : '#080C19', marginBottom: 14 }}>
    <Name size={32}>{left}</Name>{right && <span style={{ fontFamily: MONO, fontWeight: 500, fontSize: 22, color: tone }}>{right}</span>}
  </div>
);
const Panel: React.FC<{ from: number; to: number; title: string; children: React.ReactNode }> = ({ from, to, title, children }) => (
  <In from={from} to={to - 0.28} x={30} y={0} style={{ position: 'absolute', left: 1010, top: 150, width: 800 }}>
    <div style={{ fontFamily: DISPLAY, fontWeight: 700, fontSize: 54, letterSpacing: -1.2, color: C.white, marginBottom: 30 }}>{title}</div>{children}
  </In>
);
export const Hood: React.FC = () => {
  const t = useT(), end = at('board', undefined, -0.3);
  const now = ['stack', 'key', 'rust'].filter((id) => t >= at(id, undefined, -0.15)).pop() ?? 'stack';
  const on = (...ids: string[]) => (ids.includes(now) ? rise(t, at(now, undefined, -0.15)) : 0);
  const node = (x: number, y: number, w: number, h: number, kind: string, name: string, lit: number, order: number, tone = C.blue, note = '') => (
    <div style={{ opacity: rise(t, at('stack') + order * 0.22) }}><Box x={x} y={y} w={w} h={h} lit={lit} tone={tone} style={{ padding: '18px 22px' }}><Kind color={lit > 0.1 ? (tone === C.blue ? C.hi : tone) : C.muted}>{kind}</Kind><Name size={name.length > 16 ? 28 : 32}>{name}</Name>{note && <Small size={24}>{note}</Small>}</Box></div>
  );
  const twin = rise(t, at('key', 'accepts'));
  const same = Math.round(2033 * out((t - at('rust', 'same')) / 2.2));
  return (
    <In from={at('stack', undefined, -0.3)} to={end - 0.3} y={0} style={{ position: 'absolute', inset: 0 }}>
      <svg width={1920} height={1080} style={{ position: 'absolute', inset: 0, opacity: rise(t, at('stack') + 0.6) }}>
        {([[500, 270, 500, 380], [330, 520, 330, 620], [670, 520, 670, 620], [330, 730, 330, 800], [670, 730, 670, 800]] as const).map((l, i) => <line key={i} x1={l[0]} y1={l[1]} x2={l[2]} y2={l[3]} stroke={C.line} strokeWidth={4} />)}
      </svg>
      {node(300, 160, 400, 110, 'Web app', 'Python · FastAPI', on('stack'), 0)}
      {node(150, 380, 700, 140, 'Single source of truth', 'PostgreSQL', on('stack', 'key'), 1, C.blue, 'cases, refunds, jobs, leases, event log')}
      {node(170, 620, 320, 110, now === 'rust' ? 'Refund rules' : 'Worker process 1', now === 'rust' ? 'Policy code' : 'Agents + executor', on('rust'), 2)}
      {node(510, 620, 320, 110, 'Worker process 2', 'Agents + executor', 0, 2)}
      {node(170, 800, 320, 100, 'Provider', 'AI model', 0, 3)}
      {node(510, 800, 320, 100, 'Provider', 'Payments', on('key'), 3, C.ok)}

      <Panel from={at('stack', 'python', -0.2)} to={at('key', undefined, -0.1)} title="One web service">
        <Row left="Python + FastAPI" right="pages, live updates" /><Row left="PostgreSQL" right="state, jobs, event log" lit={t > at('stack', 'postgresql')} /><Row left="2 workers + a supervisor" right="real processes" />
      </Panel>
      <Panel from={at('key')} to={at('rust', undefined, -0.1)} title="One key per refund">
        <div style={{ fontFamily: MONO, fontWeight: 500, fontSize: 28, lineHeight: 1.6, color: C.white, background: '#070B17', border: `2px solid ${C.line}`, borderRadius: 14, padding: '20px 24px', marginBottom: 24 }}>
          <span style={{ color: C.hi }}>intent_key</span> text not null<br /><span style={{ color: C.hi }}>unique</span> (intent_key)
        </div>
        <div style={{ opacity: twin }}><Row left="Same refund, first time" right="saved" tone={C.ok} /><Row left="Same refund, second time" right="refused" tone={C.warn} /></div>
        <In from={at('key', 'once')}><Row left="Payment provider" right="gets it as the idempotency key" tone={C.hi} lit /></In>
      </Panel>
      <Panel from={at('rust')} to={end - 0.02} title="Optional Rust rules">
        <div style={{ position: 'relative', height: 200 }}><Box x={0} y={0} w={385} h={160} lit={0.6}><Kind>Default</Kind><Name size={40}>Python</Name></Box><In from={at('rust', 'rust', -0.15)}><Box x={415} y={0} w={385} h={160} lit={0.4} tone={C.warn}><Kind color={C.warn}>{t > at('rust', 'off') ? 'Off by default' : 'Optional'}</Kind><Name size={40}>Rust</Name></Box></In></div>
        <In from={at('rust', 'same', -0.2)} style={{ textAlign: 'center' }}><div style={{ fontFamily: DISPLAY, fontWeight: 700, fontSize: 118, letterSpacing: -3, color: C.ok }}>{same.toLocaleString('en-US')}</div><Small size={30} color={C.white}>of 2,033 recorded cases: same answer</Small></In>
        <In from={at('rust', 'off')} style={{ marginTop: 34, textAlign: 'center', fontFamily: MONO, fontWeight: 500, fontSize: 26, color: C.muted }}>RULES_ENGINE = <span style={{ color: C.hi }}>python</span> | shadow | rust</In>
      </Panel>
    </In>
  );
};

// 7 ---------------------------------------------------------------------------------------------------------------
export const End: React.FC = () => {
  const t = useT(), card = at('github', undefined, -0.3);
  return (
    <>
      <In from={card + 0.1} y={0} style={{ position: 'absolute', inset: 0 }}>
        <div style={{ position: 'absolute', left: 0, right: 0, top: 130, display: 'flex', justifyContent: 'center' }}><Mark size={190} draw={rise(t, card, 1.1)} /></div>
        <Title y={325} size={132}>TwiceShy</Title>
        <In from={at('github', 'github', -0.2)} style={{ position: 'absolute', left: 0, right: 0, top: 510, textAlign: 'center' }}>
          <span style={{ display: 'inline-block', fontFamily: MONO, fontWeight: 500, fontSize: 40, color: C.white, border: `2px solid ${C.blue}`, background: `${C.blue}24`, borderRadius: 16, padding: '20px 40px' }}>github.com/kamazaynutdinov0210/TwiceShy</span>
        </In>
        <div style={{ position: 'absolute', left: 0, right: 0, top: 640, display: 'flex', gap: 60, justifyContent: 'center' }}>
          {([['read', 'Read the code'], ['break', 'Break it yourself']] as const).map(([w, s]) => <In key={w} from={at('github', w)}><Small size={32} color={C.white}>{s}</Small></In>)}
        </div>
        <In from={at('end')} style={{ position: 'absolute', inset: 0 }}><Title y={760} size={76}>AI agents retry. <span style={{ color: t > at('end', 'money') - 0.05 ? C.ok : 'transparent' }}>Money should not.</span></Title></In>
        <In from={edit.voiceEnd - 0.6} style={{ position: 'absolute', left: 0, right: 0, top: 960, textAlign: 'center' }}><Small size={24}>Recorded from the running app: fictional shop, simulated payments, replayed model answers. Not proven with live Stripe money.</Small></In>
      </In>
    </>
  );
};
