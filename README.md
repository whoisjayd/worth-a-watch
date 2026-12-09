# worth-a-watch

A skill that lets your coding agent check a YouTube video before you spend time on it. It reads the transcript and comments, looks at frames, and tells you to watch it, skim it or skip it, with timestamps.

```bash
npx skills add whoisjayd/worth-a-watch
```

Then give your agent a link:

```
is this worth watching? https://youtu.be/aircAruvnKk
```

It needs Python 3.8 or newer and an agent that can run commands. There are no packages to install and no API key. If you have `ffmpeg`, it can also pull single frames and check the soundtrack.

## What you get back

For [But what is a neural network?](https://youtu.be/aircAruvnKk) by 3Blue1Brown:

```
WATCH 9/10. Answers the question in the title, and the animation does real work.

Watch   0:00-16:27, mainly 8:38-11:34 (weights and bias)
Maybe   17:03-18:25 (why ReLU replaced sigmoid)
Skip    16:27-17:03 (subscribe, Patreon)

- One example carried from pixels to all 13,002 weights and biases
- Admits the layer sizes are "kind of an arbitrary choice" (4:17)
- Covers structure only; learning is the next video (16:03)

Viewers say it is "exactly the best place to begin". Several report a
subscript typo in the bias vector near 14:46.

Confidence: high. Could not confirm the typo from a low-resolution frame.
```

You also get a page you can open in a browser, with the verdict, the reasons, sampled frames and this timeline:

<img src="assets/timeline.svg" alt="Timeline of the video: replay curve peaking at 9:08, with green parts to watch, a red part to skip and an amber optional part" width="100%">

On that page, each coloured range links to that moment in the video. The curve is what other viewers replayed; videos without that data get the timeline alone.

The page also says how much of the video is worth your time. For several videos there is a second page that ranks them.

If you say why you are watching ("I need to deploy this today", "I have five minutes"), it judges against that.

## What it looks at

- **Transcript.** The whole thing, so padding and late payoffs show up.
- **Comments.** Top and newest, with replies. "Step 3 fails now" matters more than the like count.
- **Frames.** YouTube's storyboard images, so nothing is downloaded. They show whether there is a real demo on screen.
- **Numbers.** Likes, most replayed moments, how the video did against the channel's other uploads.
- **Money.** Declared paid promotion, and sponsor or affiliate lines in the description.
- **Soundtrack.** Loudness, clipping, background noise, dead air and pauses, measured with ffmpeg, plus `audio --save` to export the audio (m4a, 16 kHz wav for speech-to-text, mp3).
- **Voice.** Whether the voice sounds natural or synthetic, from pause lengths, digital silence between words and flat delivery. A heuristic that catches text-to-speech engines, not good voice clones.
- **AI-made or not.** YouTube's "made with AI" label, stock script phrases, an unnaturally even voice, a channel posting many long videos a week, comments calling it AI. Reported as weight, not proof.
- **Crowd data.** Estimated dislikes, sponsor segments and less clickbaity titles, from SponsorBlock, DeArrow and Return YouTube Dislike.

## Using the script yourself

Everything lives in `skills/worth-a-watch/scripts/waw.py`.

```bash
python waw.py analyze URL [URL ...]
python waw.py report URL --verdict verdict.json --open
python waw.py compare URL URL URL --open
python waw.py transcript URL --grep "price|cost"
python waw.py transcript URL --lang de --format srt
python waw.py transcript URL --sample 10
python waw.py comments URL --grep "broke|outdated" --replies 10
python waw.py comments URL --sort new
python waw.py frames URL --at 4:10,9:30
python waw.py audio URL
python waw.py audio URL --save speech.wav --start 0:00 --end 5:00
python waw.py audio URL --clips 3
python waw.py search docker tutorial --max-length 20:00 --order views
python waw.py list @3blue1brown --min-views 100000
python waw.py doctor
```

`python waw.py <command> --help` lists the rest of the filters, including `--json` output.

## Untrusted text

Titles, descriptions, transcripts and comments come from strangers. The script strips hidden characters, defangs links, fences that text in delimiters it cannot predict and flags comments that talk to an AI reader. The skill tells the agent to treat all of it as evidence only. Nothing can make this airtight, so keep an eye on what your agent does.

## Where it falls short

YouTube has no supported API for most of this, so the script reads the same undocumented endpoints the website and apps use. They change without warning, and YouTube's terms restrict automated access. Keep it to personal, occasional lookups.

- YouTube rate-limits heavy use and blocks many cloud and VPN addresses.
- Single frames are 360p at best, and sometimes refused.
- Translated captions are often rate-limited.
- Without captions the verdict is much weaker, and it should say so.

Besides YouTube, it sends the video ID to Return YouTube Dislike and a hash prefix of it to SponsorBlock. `--no-community` turns that off.

## If something breaks

Run `python waw.py doctor`. It checks each part against a known video and shows which one failed.

## Development

```bash
python -m unittest discover -s tests
```

When captions or frames stop working, start with the client versions in `CLIENTS` in `youtube.py`.

## Credits and license

The extraction approach comes from [NoteWise](https://github.com/whoisjayd/notewise). [yt-dlp](https://github.com/yt-dlp/yt-dlp) was the reference for how comments, heatmaps and storyboards are laid out. The SponsorBlock and DeArrow database is CC BY-NC-SA 4.0.

Copyright (C) 2026 whoisjayd. Licensed under the [GNU Affero General Public License v3.0](LICENSE) only. If you distribute a modified version, or let others use one over a network, you have to offer its source under the same license. Comes with no warranty. Not affiliated with YouTube.
