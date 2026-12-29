"""Narration: one WAV per section and final_voiceover.wav, from narration.json. Also writes timeline.json (when each
sentence starts and ends). The voice is Kokoro-82M (Apache-2.0), a stock voice: nobody's voice is cloned.

    .tools/voice-env/Scripts/python.exe scripts/voice.py"""
import hashlib
import json
from pathlib import Path

import numpy as np
import soundfile as sf
from kokoro_onnx import Kokoro

ROOT = Path(__file__).resolve().parent.parent
script = json.loads((ROOT / "scripts/narration.json").read_text(encoding="utf-8"))
SR = 24000
engine = None


def trim(x, sr, level=0.004, keep=0.04):
    loud = np.flatnonzero(np.abs(x) > level)
    pad = int(keep * sr)
    return x[max(0, loud[0] - pad): loud[-1] + pad]


def speak(text, speed):
    """One sentence. Unchanged sentences come from audio/.cache, so a correction takes seconds."""
    global engine
    key = hashlib.sha256(f"{script['voice']}|{speed}|{text}".encode()).hexdigest()[:20]
    file = ROOT / "audio/.cache" / f"{key}.npy"
    if not file.exists():
        engine = engine or Kokoro(str(ROOT / ".tools/models/kokoro-v1.0.onnx"), str(ROOT / ".tools/models/voices-v1.0.bin"))
        x, sr = engine.create(text, voice=script["voice"], speed=speed, lang="en-us")
        assert sr == SR
        file.parent.mkdir(exist_ok=True)
        np.save(file, trim(np.asarray(x, dtype=np.float32), sr))
    return np.load(file)


def silence(seconds):
    return np.zeros(int(seconds * SR), dtype=np.float32)


timeline, whole, at = [], [], 0.0
for section in script["sections"]:
    parts, lines = [silence(section["lead"])], []
    for line in section["lines"]:
        start = at + sum(map(len, parts)) / SR
        x = speak(line.get("say") or line["show"].replace("*", ""), line.get("speed", script["speed"]))
        lines.append({"id": line["id"], "show": line["show"], "start": round(start, 3), "end": round(start + len(x) / SR, 3)})
        parts += [x, silence(line["gap"])]
    audio = np.concatenate(parts)
    sf.write(ROOT / "audio" / f"{section['id']}.wav", audio, SR)
    whole.append(audio)
    timeline.append({"id": section["id"], "start": round(at, 3), "end": round(at + len(audio) / SR, 3), "lines": lines})
    at += len(audio) / SR
    print(f"{section['id']:22s} {len(audio) / SR:6.1f} s   ends at {int(at // 60)}:{at % 60:04.1f}", flush=True)
sf.write(ROOT / "audio/final_voiceover.wav", np.concatenate(whole), SR)
(ROOT / "scripts/timeline.json").write_text(json.dumps({"seconds": round(at, 3), "sections": timeline}, indent=1, ensure_ascii=False),
                                           encoding="utf-8")
