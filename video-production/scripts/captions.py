"""When each written word is spoken, and the subtitle files.

whisper.cpp hears the finished narration and gives every word a time. Those times go to the words of narration.json,
so the subtitles keep our spelling (TwiceShy, PostgreSQL, "RM 32") whatever whisper wrote. A word that whisper heard
differently ("thirty-two ringgit") gets its share of the time between its neighbours.

    python scripts/captions.py            needs ffmpeg and .tools/whisper (documentation/TOOLS.md)"""
import difflib
import itertools
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
WORK = ROOT / "assets/generated/asr"
WORK.mkdir(parents=True, exist_ok=True)
timeline = json.loads((ROOT / "scripts/timeline.json").read_text(encoding="utf-8"))


def norm(word):
    return re.sub(r"[^a-z0-9]", "", word.lower())


def heard_words(section, file):
    heard = json.loads(file.read_text(encoding="utf-8"))["transcription"]
    return [(norm(h["text"]), section["start"] + h["offsets"]["from"] / 1000, section["start"] + h["offsets"]["to"] / 1000)
            for h in heard if norm(h["text"])]


def hear(section):
    base = WORK / section["id"]
    result = Path(f"{base}.json")
    wav = ROOT / "audio" / f"{section['id']}.wav"
    if result.exists() and result.stat().st_mtime > wav.stat().st_mtime:
        return heard_words(section, result)
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(wav), "-ar", "16000", "-ac", "1",
                    f"{base}.wav"], check=True)
    subprocess.run([str(ROOT / ".tools/whisper/Release/whisper-cli.exe"), "-m", str(ROOT / ".tools/models/ggml-small-q5_1.bin"),
                    "-f", f"{base}.wav", "-l", "en", "-t", "5", "-ml", "1", "-sow", "-oj", "-of", str(base)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return heard_words(section, result)


with ThreadPoolExecutor(3) as pool:
    heard_by_section = list(pool.map(hear, timeline["sections"]))

words, lines_out, matched = [], [], 0
for section, heard in zip(timeline["sections"], heard_by_section):
    for line in section["lines"]:
        shown, key = [], False
        for raw in line["show"].split():
            opens = raw.startswith("*") or key
            closes = re.search(r"\*\W*$", raw) and not (raw.startswith("*") and raw.count("*") == 1)
            shown.append((raw.replace("*", ""), bool(opens)))
            key = opens and not closes
        mine = [h for h in heard if line["start"] - 0.35 <= h[1] <= line["end"] + 0.2]
        want = [norm(w) for w, _ in shown]
        start = [None] * len(shown)
        for block in difflib.SequenceMatcher(None, want, [h[0] for h in mine], autojunk=False).get_matching_blocks():
            for k in range(block.size):
                start[block.a + k] = max(line["start"], min(mine[block.b + k][1], line["end"] - 0.05))
                matched += 1
        # Fill the gaps by word length, between the nearest known times; never run backwards.
        start[0] = line["start"]
        size = [len(w) + 2 for w in want]
        i = 1
        while i < len(start):
            if start[i] is None:
                j = i
                while j < len(start) and start[j] is None:
                    j += 1
                a, b = start[i - 1], start[j] if j < len(start) else line["end"]
                total = sum(size[i - 1:j])
                for k in range(i, j):
                    start[k] = a + (b - a) * sum(size[i - 1:k]) / total
                i = j
            else:
                i += 1
        for k in range(1, len(start)):
            start[k] = max(start[k], start[k - 1] + 0.04)
        out = [{"w": w, "key": k, "t": round(s, 3)} for (w, k), s in zip(shown, start)]
        words += out
        lines_out.append({"id": line["id"], "start": line["start"], "end": line["end"], "words": out})

# Screens of one line in the picture: split at punctuation, then into parts of about equal length. A split after a small
# word ("the", "of") or inside a key phrase costs extra, so it happens only when nothing else fits.
MAX = 39
SMALL = {"a", "an", "the", "of", "to", "in", "as", "and", "that", "with", "for", "is", "only", "its", "past", "has", "this", "one", "no", "next", "each"}
OPENERS = {"and", "or", "with", "through", "in", "for", "that", "of", "to", "before", "when"}


def text_of(ws):
    return " ".join(w["w"] for w in ws)


def balanced(ws):
    if len(text_of(ws)) <= MAX:
        return [ws]
    target = len(text_of(ws)) / -(-len(text_of(ws)) // MAX)
    best = {0: (0.0, [])}
    for end in range(1, len(ws) + 1):
        options = []
        for begin in range(end):
            part = ws[begin:end]
            if begin not in best or len(text_of(part)) > MAX:
                continue
            cost = abs(len(text_of(part)) - target) ** 1.5
            if end < len(ws):
                cost -= 25 * (norm(ws[end]["w"]) in OPENERS)
                cost += 60 * (norm(ws[end - 1]["w"]) in SMALL or norm(ws[end - 1]["w"]).isdigit()) + 90 * (ws[end - 1]["key"] and ws[end]["key"])
            options.append((best[begin][0] + cost, best[begin][1] + [part]))
        if options:
            best[end] = min(options, key=lambda o: o[0])
    return best[len(ws)][1]


cues = []
for line in lines_out:
    parts, part = [], []
    for w in line["words"]:
        part.append(w)
        if w["w"][-1] in ".?!:" or (w["w"][-1] == "," and len(text_of(part)) >= 12):
            parts.append(part); part = []
    if part:
        parts.append(part)
    merged = [parts[0]]
    for part in parts[1:]:                       # short halves of one sentence share a screen
        both = merged[-1] + part
        if (merged[-1][-1]["w"][-1] == "," or len(merged[-1]) == 1) and len(text_of(both)) <= MAX:   # nor does one word stand alone
            merged[-1] = both
        else:
            merged.append(part)
    screens = [s for part in merged for s in balanced(part)]
    for n, ws in enumerate(screens):
        cues.append({"line": line["id"], "start": ws[0]["t"], "words": ws,
                     "end": screens[n + 1][0]["t"] if n + 1 < len(screens) else line["end"] + 0.25})
for a, b in itertools.pairwise(cues):
    a["end"] = min(a["end"], b["start"])
for c in cues:
    c["end"] = round(c["end"], 3)

(ROOT / "subtitles/captions.json").write_text(json.dumps({"lines": lines_out, "cues": cues}, ensure_ascii=False), encoding="utf-8")


def stamp(t, sep):
    ms = round(t * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{sep}{ms % 1000:03d}"


# Files for a player: two screens to a cue where they belong to one sentence, so that they stay long enough to read.
pairs = []
for cue in cues:
    text = " ".join(w["w"] for w in cue["words"])
    if pairs and pairs[-1]["line"] == cue["line"] and len(pairs[-1]["rows"]) == 1:
        pairs[-1]["rows"].append(text); pairs[-1]["end"] = cue["end"]
    else:
        pairs.append({"line": cue["line"], "start": cue["start"], "end": cue["end"], "rows": [text]})
srt = "\n".join(f"{n}\n{stamp(p['start'], ',')} --> {stamp(p['end'], ',')}\n" + "\n".join(p["rows"]) + "\n" for n, p in enumerate(pairs, 1))
(ROOT / "subtitles/final.srt").write_text(srt, encoding="utf-8")
(ROOT / "subtitles/final.vtt").write_text("WEBVTT\n\n" + "\n".join(
    f"{stamp(p['start'], '.')} --> {stamp(p['end'], '.')}\n" + "\n".join(p["rows"]) + "\n" for p in pairs), encoding="utf-8")


def ass_time(t):
    cs = round(t * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


# ASS: the same screens as in the picture, word by word (karaoke), key words in blue (#4D8DFF is &HFF8D4D in ASS order).
head = """[Script Info]
Title: TwiceShy product demo
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Word,Space Grotesk,54,&H00FFF7F5,&H64FFF7F5,&H00110705,&H96110705,-1,0,0,0,100,100,0,0,1,3,1,2,160,160,48,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
rows = []
for cue in cues:
    text = ""
    for k, w in enumerate(cue["words"]):
        until = cue["words"][k + 1]["t"] if k + 1 < len(cue["words"]) else cue["end"]
        colour = r"\1c&HFF8D4D&" if w["key"] else r"\1c&HFFF7F5&"
        text += f"{{\\k{max(1, round((until - w['t']) * 100))}{colour}}}{w['w']} "
    rows.append(f"Dialogue: 0,{ass_time(cue['start'])},{ass_time(cue['end'])},Word,,0,0,0,,{text.strip()}")
(ROOT / "subtitles/final.ass").write_text(head + "\n".join(rows) + "\n", encoding="utf-8")
print(f"{len(words)} words, {matched} timed directly by whisper ({matched / len(words):.0%}); {len(cues)} screens, {len(pairs)} subtitle cues")
print("longest screen:", max((" ".join(w["w"] for w in c["words"]) for c in cues), key=len))
print("shortest screen:", min(round(c["end"] - c["start"], 2) for c in cues), "s")

# The script as a person reads it.
titles = {"01_intro": "Hook", "02_problem": "The problem", "03_architecture": "What it is", "04_live_demo": "Live demo", "05_security": "Safety",
          "06_rust_architecture": "Under the hood, with Rust", "07_conclusion": "Proof and close"}
md = ["# Narration script", "", "Made from [narration.json](narration.json) by `captions.py`; change the JSON, not this file. Bold words are the key words of the captions.",
      f"Voice: Kokoro `am_michael`, a stock voice (nobody's voice is cloned). {len(words)} written words, {timeline['seconds'] / 60:.2f} minutes.", ""]
for section in timeline["sections"]:
    clock = lambda t: f"{int(t // 60)}:{int(t % 60):02d}"
    md += [f"## {clock(section['start'])} to {clock(section['end'])}: {titles[section['id']]}", "", f"`audio/{section['id']}.wav`", ""]
    md += [" ".join(re.sub(r"\*([^*]+)\*", r"**\1**", line["show"]) for line in section["lines"]), ""]
(ROOT / "scripts/narration.md").write_text("\n".join(md), encoding="utf-8")
