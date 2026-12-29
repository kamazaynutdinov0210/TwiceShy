# TwiceShy demo video: how it is made

A three-minute product demo, made from recordings of the real app. Nothing here is part of TwiceShy itself: the app does
not need this folder, and the Docker image leaves it out.

| Result | File | In Git |
|---|---|---|
| Video, 1920 × 1080, 30 fps, H.264 and AAC, 2:59 | `renders/twice-shy-demo-1080p.mp4` | No, too large. Watch it on [YouTube](https://youtu.be/nizUnZEwEDc) |
| Vertical version for Shorts, 1080 × 1920 | `renders/twice-shy-shorts-vertical.mp4` | No |
| Thumbnail, 1280 × 720 | [thumbnails/twiceshy-demo-thumbnail.png](thumbnails/twiceshy-demo-thumbnail.png) | Yes |
| Subtitles | [final.srt](subtitles/final.srt), [final.vtt](subtitles/final.vtt), [final.ass](subtitles/final.ass) | Yes |
| Script and storyboard | [scripts/narration.md](scripts/narration.md), [scripts/storyboard.md](scripts/storyboard.md) | Yes |
| Narration, one file per section, and the final mix | `audio/*.wav` | No, made by the commands below |

Tools, versions and licences: [documentation/TOOLS.md](documentation/TOOLS.md). What was learnt from the reference video:
[reference/reference_analysis.md](reference/reference_analysis.md) and [reference/visual_style_notes.md](reference/visual_style_notes.md).

## Make it again

Run these in PowerShell, in this folder. `$env:FFMPEG` is only needed when `ffmpeg` is not on the PATH.

1. **Tools**, once. Put whisper.cpp and the models where [TOOLS.md](documentation/TOOLS.md) says, then:

   ```powershell
   uv venv --python 3.12 .tools/voice-env
   uv pip install --python .tools/voice-env/Scripts/python.exe kokoro-onnx==0.7.0 soundfile numpy
   npm --prefix compositions ci
   ```

2. **Voice, captions and music.** Change the words in `scripts/narration.json` first, if needed.

   ```powershell
   .tools/voice-env/Scripts/python.exe scripts/voice.py
   ../.venv/Scripts/python.exe scripts/captions.py
   .tools/voice-env/Scripts/python.exe scripts/music.py 179
   ```

3. **Recordings.** Start TwiceShy on port 8031 with its own empty database, with `LLM_PROVIDER=replay` and
   `PAYMENTS_PROVIDER=sim`, and run the scoreboard once on that database
   (`python -m twiceshy.scoreboard --cases 36 --seed 7`), so that the numbers in the video are on the page. Then:

   ```powershell
   node compositions/record.mjs
   ```

4. **Edit, look, render.** The low-resolution preview comes first; `mix.mjs` makes the sound and joins it to the picture.

   ```powershell
   cd compositions
   node edit.mjs
   node stills.mjs ../renders/stills 10 60 110 170
   npx remotion render src/index.ts Demo ../renders/preview-picture.mp4 --scale=0.5 --crf=24
   npx remotion render src/index.ts Demo ../renders/picture.mp4
   node mix.mjs ../renders/picture.mp4 ../renders/twice-shy-demo-1080p.mp4
   npx remotion render src/index.ts Short ../renders/short-picture.mp4
   node mix.mjs ../renders/short-picture.mp4 ../renders/twice-shy-shorts-vertical.mp4 short
   npx remotion still src/index.ts Thumbnail ../thumbnails/twiceshy-demo-thumbnail.png
   ```

   `node edit.mjs` prints the cut list with `--plan`. The full render takes 15 to 45 minutes on this computer, depending on free memory.
   Each render leaves a copy of the footage (about 275 MB) in `%TEMP%`, in folders named `remotion-*`. Delete them when
   you are done.

5. **Check** the finished files (length, size, frame rate, sound level, black, frozen or damaged picture, silence):

   ```powershell
   node verify.mjs ../renders/twice-shy-demo-1080p.mp4
   node verify.mjs ../renders/twice-shy-shorts-vertical.mp4 1080 1920 50 60
   ```

   A computer that runs out of memory during a render can produce damaged frames. `verify.mjs` lists them. `patch.mjs`
   renders only those again; then run `mix.mjs` and `verify.mjs` once more. Close other programs before a render.

## Publish it

Published on 29 December 2026: <https://youtu.be/nizUnZEwEDc>. For a new version:

1. Upload `renders/twice-shy-demo-1080p.mp4` to YouTube, with the thumbnail and `subtitles/final.srt`.
2. YouTube gives every upload a new address. Replace the old one in the main `README.md`, in `docs/DEVPOST.md` and here.

## What the video does and does not show

It shows the app as it runs on a laptop: a fictional shop, simulated payments, and model answers replayed from a recorded
run of a local model (Qwen 3.5 4B). It does not show real Stripe money, and it does not claim that OpenRouter or Claude
were run live. The scoreboard compares both sides with scripted agent answers; the page says so too.
