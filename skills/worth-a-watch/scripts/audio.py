# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 whoisjayd
"""Soundtrack evidence: extract the audio and measure it with ffmpeg.

ffmpeg is the only dependency and it is optional. Long videos are measured in short windows
spread from start to end, read in parallel, so the cost stays flat however long the video is.
"""

import re
import statistics
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from youtube import host_allowed

WINDOW = 90  # seconds per measured window
FULL_LIMIT = 20 * 60  # videos up to this long are measured whole
WINDOWS = 8
WORKERS = 4
PROTOCOLS = "https,tls,tcp,crypto"
FILTERS = "silencedetect@s35=noise=-35dB:d=0.3,silencedetect@s70=noise=-70dB:d=0.3,ebur128=peak=true:framelog=quiet,astats=measure_perchannel=none"
FORMATS = ("m4a", "wav", "mp3")


class AudioError(Exception):
    """Audio could not be read; the message is safe to show."""


def plan_windows(duration, window=WINDOW, count=WINDOWS, limit=FULL_LIMIT):
    """[(start, length)] covering the whole video, or evenly spaced windows for a long one."""
    if duration <= limit:
        return [(0.0, duration)]
    span = duration - window
    return [(span * i / float(count - 1), float(window)) for i in range(count)]


def source_flags(stream):
    """Input options for ffmpeg: network limits for a URL, nothing for a downloaded file."""
    if stream.get("path"):
        return ["-i", stream["path"]]
    return ["-protocol_whitelist", PROTOCOLS, "-user_agent", stream["agent"], "-i", stream["url"]]


def _read_command(ffmpeg, stream, start, length):
    flags = source_flags(stream)
    head = flags[:-2]  # everything except "-i <source>"
    return [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info"] + head + [
        "-ss", "%.2f" % start, "-t", "%.2f" % length] + flags[-2:]


def fetch_local(client, stream, folder):
    """Audio-only streams only read with closed byte ranges, so save them first, then use the file."""
    if not stream.get("audio_only"):
        return stream
    path = Path(folder) / "audio-source.bin"
    try:
        client.download(stream, path)
    except Exception as error:  # whatever the network throws, say so and let the caller report a gap
        raise AudioError("could not download the audio: %s" % error)
    return dict(stream, path=str(path))


def _to_float(text):
    try:
        return float(text)
    except ValueError:
        return None


def parse_measurements(log, length):
    """ffmpeg's stderr for one window -> numbers. Missing figures stay None."""
    def spans(label):
        pick = r"\[silencedetect(?:@%s)? @[^\]]*\] silence_%%s: (-?[\d.]+)" % label
        starts = [float(x) for x in re.findall(pick % "start", log)]
        ends = [float(x) for x in re.findall(pick % "end", log)]
        return [max(0.0, min(ends[i] if i < len(ends) else length, length) - max(begin, 0.0))
                for i, begin in enumerate(starts)]

    pauses, deep = spans("s35"), spans("s70")  # quiet pauses, and pauses with no sound at all
    summary = log[log.rfind("Summary:"):] if "Summary:" in log else ""
    loudness = re.search(r"\bI:\s+(-?[\d.]+) LUFS", summary)
    lra = re.search(r"\bLRA:\s+([\d.]+) LU", summary)
    peak = re.search(r"True peak:\s+Peak:\s+(-?[\d.]+|-?inf) dBFS", summary)
    overall = log[log.rfind("Overall"):] if "Overall" in log else ""

    def stat(label):
        found = re.search(r"%s:\s+(-?[\d.]+|-?inf)" % label, overall)
        return _to_float(found.group(1)) if found else None

    return {
        "length": length,
        "pauses": pauses,
        "deep_pauses": deep,
        "loudness": _to_float(loudness.group(1)) if loudness else None,
        "range": _to_float(lra.group(1)) if lra else None,
        "true_peak": _to_float(peak.group(1)) if peak else None,
        "noise_floor": stat("Noise floor dB"),
        "flat_factor": stat("Flat factor"),
        "rms": stat("RMS level dB"),
    }


def _measure_window(ffmpeg, stream, start, length):
    command = _read_command(ffmpeg, stream, start, length) + ["-vn", "-af", FILTERS, "-f", "null", "-"]
    try:
        done = subprocess.run(command, timeout=120, capture_output=True, text=True, errors="replace")
    except (subprocess.SubprocessError, OSError):
        return None
    result = parse_measurements(done.stderr, length)
    return result if result["loudness"] is not None else None


def combine(windows):
    """Merge per-window numbers into one summary of the whole soundtrack."""
    heard = [w for w in windows if w["loudness"] is not None and w["loudness"] > -70]
    seconds = sum(w["length"] for w in windows) or 1.0
    pauses = [p for w in windows for p in w["pauses"]]
    deep = [p for w in windows for p in w.get("deep_pauses", [])]

    def middle(key):
        values = [w[key] for w in heard if w[key] is not None and abs(w[key]) != float("inf")]
        return statistics.median(values) if values else None

    levels = [w["loudness"] for w in heard]
    return {
        "windows": len(windows),
        "seconds": seconds,
        "loudness": middle("loudness"),
        "loudness_spread": (max(levels) - min(levels)) if len(levels) > 1 else 0.0,
        "range": middle("range"),
        "true_peak": max((w["true_peak"] for w in heard if w["true_peak"] is not None), default=None),
        "noise_floor": middle("noise_floor"),
        "flat_factor": max((w["flat_factor"] for w in heard if w["flat_factor"] is not None), default=0.0),
        "silence_ratio": min(1.0, sum(pauses) / seconds),
        "pauses_per_min": len(pauses) * 60.0 / seconds,
        "longest_pause": max(pauses, default=0.0),
        "pause_count": len(pauses),
        "pause_cv": (statistics.pstdev(pauses) / statistics.mean(pauses)) if len(pauses) >= 8 else None,
        "digital_share": (min(1.0, sum(deep) / sum(pauses)) if len(pauses) >= 5 and sum(pauses) else None),
    }


def measure(ffmpeg, stream, duration, workers=WORKERS):
    """-> summary dict. Raises AudioError if no window could be read."""
    # A combined audio+video file has to be read in full, so sample sooner.
    plan = plan_windows(duration, limit=FULL_LIMIT if stream.get("audio_only") else 300)
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(plan)))) as pool:
        results = list(pool.map(lambda w: _measure_window(ffmpeg, stream, *w), plan))
    good = [r for r in results if r]
    if not good:
        raise AudioError("ffmpeg could not read the audio stream")
    summary = combine(good)
    summary["windows_failed"] = len(results) - len(good)
    summary["sampled"] = len(plan) > 1
    return summary


def music_share(segments, duration):
    """Share of the video whose captions are only a [Music]-style tag."""
    if not segments or not duration:
        return 0.0
    tag = re.compile(r"^\s*[\[(♪]\s*(music|applause|singing|instrumental)?[^\])]*[\])♪]?\s*$", re.I)
    total = 0.0
    for begin, length, text in segments:
        if "♪" in text or tag.match(text):
            total += length
    return min(1.0, total / float(duration))


def voice_signals(stats, music=0.0):
    """-> [(weight, sentence)] measured from the soundtrack that lean towards a synthetic voice.

    A heuristic: noise-gated mics, heavy editing and tightly scripted people trip these too.
    """
    if not stats or music >= 0.3:
        return []
    found = []
    if stats.get("pauses_per_min", 99) < 3 and stats.get("silence_ratio", 1) < 0.03:
        found.append((1.5, "Speech runs on with almost no pauses or breaths (%.1f per minute)"
                      % stats["pauses_per_min"]))
    if stats.get("digital_share") is not None and stats["digital_share"] >= 0.8:
        found.append((2.0, "Pauses are digital silence (%.0f%% of them hold no room tone at all)"
                      % (100 * stats["digital_share"])))
    if stats.get("pause_cv") is not None and stats["pause_cv"] < 0.25:
        found.append((1.5, "Pause lengths are almost identical (variation %.2f; speakers vary 0.5 or more)"
                      % stats["pause_cv"]))
    if stats.get("range") is not None and stats["range"] < 2.0:
        found.append((1.0, "Loudness hardly moves (range %.1f LU), so the delivery is flat" % stats["range"]))
    return found


def voice_verdict(stats, music=0.0):
    """NATURAL, UNCLEAR or SYNTHETIC-LEANING, with the signals behind it."""
    if not stats or stats.get("loudness") is None:
        return {"label": "UNKNOWN", "points": 0.0, "signals": []}
    if music >= 0.3:
        return {"label": "UNKNOWN", "points": 0.0, "signals": ["Mostly music, so the voice could not be judged."]}
    found = voice_signals(stats, music)
    points = sum(w for w, _ in found)
    label = "SYNTHETIC-LEANING" if points >= 3.5 else "UNCLEAR" if points >= 1.5 else "NATURAL"
    return {"label": label, "points": round(points, 1), "signals": [t for _, t in found]}


def verdict(stats, music=0.0):
    """Judge the measured soundtrack. Pure function: numbers in, plain sentences out."""
    if not stats or stats.get("loudness") is None:
        return {"quality": "UNKNOWN", "score": None, "findings": ["The soundtrack could not be measured."]}
    score, findings = 10.0, []
    loud, peak, noise = stats["loudness"], stats["true_peak"], stats["noise_floor"]
    if loud < -28:
        score -= 2
        findings.append("Very quiet (%.0f LUFS); viewers will need to turn it up." % loud)
    elif loud < -24:
        score -= 1
        findings.append("Quiet (%.0f LUFS)." % loud)
    elif loud > -9:
        score -= 1.5
        findings.append("Very loud and heavily compressed (%.0f LUFS)." % loud)
    if (peak is not None and peak >= -0.1) or stats["flat_factor"] > 1:
        score -= 2
        findings.append("Clipping: the sound hits the ceiling and distorts.")
    if noise is not None and noise > -45 and music < 0.5:
        score -= 1.5
        findings.append("Audible background noise (floor %.0f dB)." % noise)
    if stats["loudness_spread"] > 6:
        score -= 1
        findings.append("Volume jumps by %.0f LU between parts." % stats["loudness_spread"])
    if music < 0.3 and stats["silence_ratio"] > 0.4:
        score -= 1
        findings.append("%.0f%% of the audio is silence." % (100 * stats["silence_ratio"]))
    if music >= 0.3:
        findings.append("About %.0f%% of the video is music or sound effects, not speech." % (100 * music))
    if music < 0.3 and stats["range"] is not None and stats["range"] < 2.5:
        findings.append("Very flat delivery (loudness range %.1f LU)." % stats["range"])
    score = max(0.0, score)
    quality = "CLEAN" if score >= 8 else "OK" if score >= 6 else "ROUGH"
    if not findings:
        findings.append("Level, noise and pacing all look normal.")
    return {"quality": quality, "score": round(score, 1), "findings": findings,
            "voice": voice_verdict(stats, music)}


def describe(stats):
    """One line of raw figures for the report."""
    bits = ["%.0f LUFS" % stats["loudness"]] if stats.get("loudness") is not None else []
    if stats.get("true_peak") is not None:
        bits.append("peak %.1f dBFS" % stats["true_peak"])
    if stats.get("noise_floor") is not None:
        bits.append("noise floor %.0f dB" % stats["noise_floor"])
    bits.append("%.0f%% silence, %.1f pauses/min" % (100 * stats["silence_ratio"], stats["pauses_per_min"]))
    where = "%d sampled windows" % stats["windows"] if stats.get("sampled") else "whole video"
    return "%s (%s)" % (", ".join(bits), where)


def extract(ffmpeg, stream, out_path, fmt="m4a", start=None, end=None):
    """Save the soundtrack (or part of it) to `out_path`. Returns the path."""
    if fmt not in FORMATS:
        raise AudioError("format must be one of %s" % ", ".join(FORMATS))
    if not stream.get("path") and not host_allowed(stream["url"]):
        raise AudioError("refusing to read from an unexpected host")
    flags = source_flags(stream)
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"] + flags[:-2]
    if start:
        command += ["-ss", "%.2f" % start]
    command += flags[-2:]
    if end:
        command += ["-t", "%.2f" % (end - (start or 0))]
    command += ["-vn"]
    if fmt == "wav":  # what speech-to-text tools expect
        command += ["-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le"]
    elif fmt == "mp3":
        command += ["-c:a", "libmp3lame", "-q:a", "4"]
    elif stream["mime"] == "audio/mp4":
        command += ["-c:a", "copy"]
    else:
        command += ["-c:a", "aac", "-b:a", "128k"]
    path = Path(out_path)
    command.append(str(path))
    try:
        subprocess.run(command, check=True, timeout=900, capture_output=True)
    except subprocess.CalledProcessError as error:
        tail = (error.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:]
        raise AudioError("ffmpeg failed: %s" % (tail[0] if tail else "unknown error"))
    except (subprocess.SubprocessError, OSError) as error:
        raise AudioError("ffmpeg could not run: %s" % error)
    if not path.exists() or path.stat().st_size == 0:
        raise AudioError("ffmpeg produced no audio")
    return path
