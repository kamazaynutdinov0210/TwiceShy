"""A quiet bed for under the voice, made here from sine waves: four slow chords, a soft pulse, nothing sampled.
It is our own work, so there is no licence to clear on YouTube.

    .tools/voice-env/Scripts/python.exe scripts/music.py SECONDS"""
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 48000
seconds = float(sys.argv[1])
n = int(SR * seconds)
rng = np.random.default_rng(7)
out = np.zeros((n, 2), dtype=np.float32)
BAR = 8.0                                           # seconds per chord
CHORDS = [(45, 57, 60, 64, 71), (41, 53, 60, 64, 69), (48, 55, 60, 64, 67), (43, 55, 59, 62, 69)]   # Am9, Fmaj7, C, G9 without thirds on top


def hz(m):
    return 440 * 2 ** ((m - 69) / 12)


for k in range(int(seconds / BAR) + 1):
    a = int(k * BAR * SR)
    length = min(int((BAR + 3.5) * SR), n - a)
    if length <= 0:
        break
    t = np.arange(length, dtype=np.float32) / SR
    env = np.minimum(1, t / 2.6) * np.clip((BAR + 3.5 - t) / 3.5, 0, 1)
    env = env * env * (3 - 2 * env)
    for v, m in enumerate(CHORDS[k % 4]):
        f = hz(m)
        for side in (0, 1):
            wob = 1 + 0.0016 * np.sin(2 * np.pi * (0.11 + 0.03 * v) * t + side * 1.7 + v)
            phase = 2 * np.pi * f * np.cumsum(wob) / SR + rng.uniform(0, 6)
            tone = np.sin(phase) + 0.22 * np.sin(2 * phase) + 0.06 * np.sin(3 * phase)
            out[a:a + length, side] += (tone * env * (0.20 if v == 0 else 0.11)).astype(np.float32)
    for beat in range(8):                           # a soft tick on every second, an octave above the root
        b = a + int(beat * SR)
        m = min(int(0.9 * SR), n - b)
        if m <= 0:
            break
        tt = np.arange(m, dtype=np.float32) / SR
        note = hz(CHORDS[k % 4][1 + (beat * 2) % 4] + 12)
        pluck = np.sin(2 * np.pi * note * tt) * np.exp(-tt * 6.5) * np.minimum(1, tt / 0.008) * 0.05
        pan = 0.5 + 0.28 * np.sin(beat * 1.9 + k)
        out[b:b + m, 0] += pluck * (1 - pan) * 2
        out[b:b + m, 1] += pluck * pan * 2
fade = np.ones(n, dtype=np.float32)
fade[:int(1.5 * SR)] = np.linspace(0, 1, int(1.5 * SR))
fade[-int(4 * SR):] = np.linspace(1, 0, int(4 * SR)) ** 1.5
out *= fade[:, None]
out *= 0.5 / np.abs(out).max()
target = Path(__file__).resolve().parent.parent / "assets/generated/music.wav"
target.parent.mkdir(parents=True, exist_ok=True)
sf.write(target, out, SR, subtype="PCM_16")
print(target.name, f"{seconds:.1f} s")
