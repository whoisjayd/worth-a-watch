# Changelog

## 1.1.0

- `audio --clips N` saves short speech clips for an audio-capable model or a voice-fake detector
- Voice check: natural, unclear or synthetic-leaning from pause regularity, digital silence between words, missing breaths and flat loudness; feeds the AI-made verdict

- AI-content check: YouTube's "made with AI" label, stock script phrases, speech pace, upload cadence, comments and tags, reported as LIKELY, POSSIBLE or UNLIKELY with the evidence
- Soundtrack verdict (CLEAN, OK, ROUGH) from loudness, clipping, noise, silence and pauses, measured with ffmpeg on windows spread across the video
- `audio` command: measure the soundtrack, or save it as m4a, 16 kHz mono wav or mp3, optionally a time range
- Provisional first-take score from the numbers alone, for the agent to confirm or overrule
- `analyze` fetches everything concurrently
- Prompt-injection hardening: hidden characters removed, links defanged, stranger-written text fenced in per-run delimiters, comments aimed at AI readers flagged and counted
- Report page shows the AI and soundtrack findings; verdict file accepts `ai_content` and `audio`

## 1.0.0

First release.

- Evidence collection: transcript, comments, storyboard frames, audience and community signals
- WATCH / SKIM / SKIP verdict with timestamps, judged against the viewer's goal
- HTML report with a timeline, and a ranked comparison page for several videos
- Transcript, comment, search, playlist and channel tools with filters
- Sampling for very long videos; falls back to the original captions when translation is refused
- `doctor` command to check what still works
- Python standard library only
- Licensed under AGPL-3.0-only
