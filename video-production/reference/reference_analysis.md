# Reference video: measurements

File analysed: a vertical clip of 71.9 s (576 × 1024, 30 fps, H.264, AAC 44.1 kHz stereo) from the owner's downloads. No
file was attached to the request, so the newest clip that fits the written description was used. The original was only
read. Its audio and its transcript stay on this computer (git-ignored), because they are someone else's work.

| Property | Measured | How |
|---|---|---|
| Language | Russian, one narrator | whisper.cpp, small model |
| Speech | 179 words in 71 s: 151 words per minute, pauses included | whisper.cpp segments |
| Pauses over 150 ms | 28, median 0.41 s, longest 0.86 s, 11.8 s in total | level below −32 dB |
| Pitch | median 124 Hz, 10th to 90th percentile 100 to 182 Hz: lively, not flat | autocorrelation |
| Loudness | −17.2 LUFS, range 2.2 LU, true peak −2.6 dBFS: heavily levelled | EBU R128 |
| Quietest level | about −40 dB: a quiet bed under the voice, no obvious room noise | 2nd percentile of the level |
| Hard cuts | 4 in 72 s; most changes are animated in place | scene score over 0.18 |

## What the narration does

Short sentences, one idea each, spoken directly to "you". A claim first, then "here is how it works", then steps. The key
word is stressed and lands at the end of a phrase, followed by a pause of about 0.4 s.

## What was taken over

Pace (about 150 words per minute), the short pauses after a point, the level (−16 LUFS here, a common target for speech on
YouTube) and the order: claim, how it works, steps, invitation.

## What was not taken over

**The voice is not cloned.** The speaker is a third party and there is no permission on file. The narration uses a stock
voice of Kokoro-82M (Apache-2.0). No text, logo, mascot or artwork of the reference is used.
