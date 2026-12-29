# Tools used for the video

Checked on 29 December 2026 on Windows 11 (16 logical processors, 16 GB of memory, 27 GB free on C:). The request
expected FFmpeg and whisper.cpp to be installed already. They were not, so they were added. Nothing was installed into the
TwiceShy environment (`.venv`): everything lives in this folder, except FFmpeg.

| Tool | Version | Where from | Licence | Where it is |
|---|---|---|---|---|
| FFmpeg, ffprobe | 9.1 essentials | winget `Gyan.FFmpeg.Essentials` | GPL-3.0 | For the user, by winget |
| whisper.cpp | build b5907, CPU | GitHub release of ggml-org/whisper.cpp | MIT | `.tools/whisper` |
| Whisper model | small, q5_1 | Hugging Face `ggerganov/whisper.cpp` | MIT | `.tools/models/ggml-small-q5_1.bin` |
| Kokoro voice | 82M, v1.0, voice `am_michael` | GitHub release of thewh1teagle/kokoro-onnx | Apache-2.0 | `.tools/models/kokoro-v1.0.onnx`, `voices-v1.0.bin` |
| kokoro-onnx | 0.7.0 | PyPI, in its own Python environment | MIT (it uses espeak-ng, GPL-3.0, to find the pronunciation) | `.tools/voice-env` |
| Remotion | 4.0.552 | npm | Remotion License: free for individuals and for companies of up to three people | `compositions/node_modules` |
| playwright-core | 1.66.1 | npm | Apache-2.0 | `compositions/node_modules` |
| Chromium | Playwright build 1248 | Was already on the computer | BSD-3-Clause | `%LOCALAPPDATA%/ms-playwright` |
| Space Grotesk, Inter, JetBrains Mono | from @fontsource | npm | SIL Open Font License 1.1 | `compositions/node_modules` |

SHA-256 of the two large downloads, first 8 characters: `ggml-small-q5_1.bin` ae85e4a9, `kokoro-v1.0.onnx` 7d5df8ec.

## Not used, and why

| Tool | Reason |
|---|---|
| OBS Studio | The app is recorded straight from the browser engine at 2560 × 1440. That gives no desktop, no notifications and no private windows in the picture, and the same take can be recorded again with one command |
| OpenVoice | It copies a voice. The speaker of the reference video is a third party and has given no permission, so a stock voice is used |
| Stock music and footage | The music is made by `scripts/music.py` from sine waves, so there is no licence to clear. No footage is used |

The newer Playwright Chromium copies on this computer (1254, 1255) lack their data file `icudtl.dat` and do not start.
`chromium.mjs` looks for the newest complete copy.
