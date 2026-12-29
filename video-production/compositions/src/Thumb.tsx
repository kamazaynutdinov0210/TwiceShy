import React from 'react';
import { Img, staticFile } from 'remotion';
import { Background, C, DISPLAY, Mark } from './lib';

// 1280 x 720. One idea: the receipt from the running app that says a refund happened once.
export const Thumb: React.FC = () => (
  <div style={{ position: 'absolute', inset: 0, overflow: 'hidden' }}>
    <Background />
    <div style={{ position: 'absolute', left: 64, top: 52, display: 'flex', gap: 18, alignItems: 'center' }}><Mark size={82} /><span style={{ fontFamily: DISPLAY, fontWeight: 700, fontSize: 64, letterSpacing: -1.5, color: C.white }}>TwiceShy</span></div>
    <div style={{ position: 'absolute', left: 64, top: 190, width: 560, fontFamily: DISPLAY, fontWeight: 700, fontSize: 92, lineHeight: 1.04, letterSpacing: -3, color: C.white }}>Building <span style={{ color: C.hi }}>Controlled</span> AI Agents</div>
    <div style={{ position: 'absolute', left: 64, top: 590, fontFamily: DISPLAY, fontWeight: 700, fontSize: 36, color: C.white }}><span style={{ background: C.blue, borderRadius: 8, padding: '8px 20px' }}>Killed mid-refund. Paid once.</span></div>
    <div style={{ position: 'absolute', left: 660, top: 118, width: 680, height: 478, borderRadius: 22, overflow: 'hidden', border: `4px solid ${C.blue}`, boxShadow: `0 0 90px ${C.blue}77`, transform: 'rotate(-2deg)' }}>
      <Img src={staticFile('media/receipt.png')} style={{ width: '100%', height: '100%', objectFit: 'cover', objectPosition: 'left bottom' }} />
    </div>
  </div>
);
