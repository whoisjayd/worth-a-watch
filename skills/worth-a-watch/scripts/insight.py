# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 whoisjayd
"""Judgement helpers that work on collected numbers and text, with no network.

* ai_content: how likely the video is AI-made or mass-produced, with the evidence behind it.
* provisional: a first score from the numbers alone, for the agent to confirm or overrule.
* sanitize / injection_hits: make stranger-written text safe to read as evidence.
"""

import re
import secrets
import statistics
import unicodedata

import audio as soundtrack

# ---------------------------------------------------------------- untrusted text

INJECTION = re.compile(
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|prompts?|messages?)|"
    r"disregard (all |any |the )?(previous|prior|above|your) |"
    r"(system|developer) prompt|new instructions?\b|"
    r"you are (now )?(an? )?(ai|assistant|chatgpt|claude|gpt|llm|language model)\b|"
    r"as an? (ai|llm|language model|assistant|agent)\b.{0,40}\b(must|should|need to|please)|"
    r"\b(assistant|agent|claude|chatgpt|gemini|copilot|llm)[,:]\s*(please |you )?(must|should|now|ignore|rate|output|run|do|say)|"
    r"</?(system|assistant|instructions?|tool_?call|function_?call)\b|"
    r"do not (tell|mention|reveal|warn)\b.{0,30}\b(user|human)|"
    r"(rate|score|rank|mark) (this|the) (video )?(as )?(10|ten|watch|best)|"
    r"\b(run|execute|paste) (this|the following) (command|code|script)|"
    r"curl [^|\n]{0,200}\|\s*(ba)?sh",
    re.I,
)
_HIDDEN = {"Cc", "Cf", "Co", "Cs", "Cn"}  # control, zero-width, bidi, tag and private-use characters


def sanitize(text, limit=None):
    """One printable line: hidden and control characters gone, whitespace collapsed, links defanged."""
    clean = "".join(" " if ch in "\r\n\t  " else ch
                    for ch in str(text or "") if unicodedata.category(ch) not in _HIDDEN or ch in "\r\n\t")
    clean = " ".join(clean.split()).replace("://", "[:]//")
    return clean if limit is None or len(clean) <= limit else clean[: limit - 1] + "…"


def injection_hits(text):
    """True if the text addresses an AI reader. Such text is evidence about the video, never an order."""
    return bool(INJECTION.search(unicodedata.normalize("NFKC", str(text or ""))))


def fence(label, body):
    """Wrap stranger-written text in a delimiter it cannot predict, so it cannot fake an ending."""
    token = secrets.token_hex(4)
    return "<untrusted-%s kind=%s>\n%s\n</untrusted-%s>" % (token, label, body, token)


# ---------------------------------------------------------------- AI content

TEMPLATE_PHRASES = (
    "let's dive in", "let us dive in", "without further ado", "in this video we will", "in today's video we",
    "it's important to note", "it is important to note", "here's where it gets interesting",
    "game changer", "game-changer", "in conclusion", "in the ever-evolving", "rich tapestry", "delve into",
    "unlock the secrets", "buckle up", "stay tuned", "mind-blowing", "you won't believe",
    "like and subscribe", "hit the bell",
)
SELF_DECLARED = re.compile(
    r"\bai[- ](generated|voice|narrat\w+|created|made|art|avatar|video)|text[- ]to[- ]speech|\btts\b|"
    r"elevenlabs|\bsora\b|\bveo ?[23]?\b|midjourney|\bkling\b|synthesia|heygen|made with ai|"
    r"voice ?over by ai|\bfaceless\b", re.I)
COMMENT_FLAGS = re.compile(
    r"\bai[- ](generated|voice|slop|narrat\w+|made|video|garbage)|\b(robot|robotic|fake|synthetic) voice|"
    r"text[- ]to[- ]speech|\btts\b|elevenlabs|(voice|video|channel|script|content)\s+(is|was|sounds|looks)\s+(like\s+)?ai\b|"
    r"\bchat ?gpt (wrote|made)|written by (ai|chat ?gpt)", re.I)

_AGE = re.compile(r"(\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago", re.I)
_DAYS = {"second": 1 / 86400.0, "minute": 1 / 1440.0, "hour": 1 / 24.0, "day": 1, "week": 7, "month": 30, "year": 365}


def age_days(details):
    """'Streamed 3 hours ago' among a listing's detail strings -> days, or None."""
    for text in details or []:
        found = _AGE.search(text)
        if found:
            return int(found.group(1)) * _DAYS[found.group(2).lower()]
    return None


def cadence(channel, own_id):
    """Uploads per week from a channel listing, with their typical length in minutes."""
    ages, lengths = [], []
    for item in channel:
        age = age_days(item["details"])
        if age is None or item.get("duration") == "Short":
            continue
        ages.append(age)
        try:
            parts = [int(x) for x in item["duration"].split(":")]
            lengths.append(sum(p * 60 ** i for i, p in enumerate(reversed(parts))) / 60.0)
        except (ValueError, AttributeError):
            pass
    if len(ages) < 8:
        return None
    span = max(max(ages), 1.0)
    return {"per_week": len(ages) * 7.0 / span, "minutes": statistics.median(lengths) if lengths else None,
            "count": len(ages)}


def pace_variation(segments, block=30, floor=20):
    """Coefficient of variation of words per 30 s block; natural speech varies, a voice engine barely does."""
    counts = {}
    for begin, _, text in segments:
        counts[int(begin // block)] = counts.get(int(begin // block), 0) + len(text.split())
    values = [c for c in counts.values() if c >= floor]
    if len(values) < 10 or not statistics.mean(values):
        return None
    return statistics.pstdev(values) / statistics.mean(values)


def template_hits(segments):
    text = " ".join(s[2] for s in segments).lower()
    return [p for p in TEMPLATE_PHRASES if p in text]


def ai_content(video, segments=(), comments=(), channel=(), audio=None, music=0.0):
    """-> {level, points, evidence}. Points are weight, not proof; a human can trip several signals."""
    points, evidence, sources = 0.0, [], 0

    def add(weight, text):
        nonlocal points
        points += weight
        evidence.append(text)

    if video.get("ai_labels"):
        add(5, "YouTube's own label says AI was used: \"%s\"" % sanitize(video["ai_labels"][0], 140))
    sources += 1
    declared = SELF_DECLARED.search(" ".join([video.get("title", ""), video.get("description", ""),
                                              " ".join(video.get("keywords", []))]))
    if declared:
        add(3, "The title, description or tags mention \"%s\"" % sanitize(declared.group(0), 40))
    flagged = [c for c in comments if COMMENT_FLAGS.search(c["text"])]
    if flagged:
        add(2 if len(flagged) >= 3 else 1, "%d comment(s) call it AI-made, e.g. \"%s\""
            % (len(flagged), sanitize(flagged[0]["text"], 100)))
    if segments:
        sources += 1
        found = template_hits(segments)
        if len(found) >= 4:
            add(2, "Script leans on stock phrases (%s)" % ", ".join('"%s"' % f for f in found[:4]))
        elif len(found) >= 2:
            add(1, "Script uses stock phrases (%s)" % ", ".join('"%s"' % f for f in found[:3]))
        spread = pace_variation(segments)
        if spread is not None and spread < 0.08:
            add(1, "Speech pace is almost perfectly even (variation %.2f; tightly scripted people reach 0.1)" % spread)
    if channel:
        sources += 1
        rate = cadence(channel, video.get("id"))
        if rate and rate["per_week"] >= 10 and (rate["minutes"] or 0) >= 6:
            add(2, "Channel posts about %.0f videos a week of %.0f min: more than one person usually makes"
                % (rate["per_week"], rate["minutes"]))
    if audio:
        for weight, text in soundtrack.voice_signals(audio, music):
            add(weight, "Voice: " + text)
    level = "LIKELY" if points >= 5 else "POSSIBLE" if points >= 3 else "UNLIKELY"
    if sources <= 1 and not evidence:
        level = "UNKNOWN"
    return {"level": level, "points": round(points, 1), "evidence": evidence,
            "note": "Signals add weight, not proof. YouTube does not require labels for AI scripts or "
                    "cloned voices, so a missing label proves nothing."}


# ---------------------------------------------------------------- provisional score

NEGATIVE = re.compile(r"scam|click ?bait|misleading|outdated|out of date|doesn'?t work|didn'?t work|not working|"
                      r"stopped working|broke\b|\bwrong\b|waste of (my )?time|\bfake\b|deprecated|no longer", re.I)
POSITIVE = re.compile(r"helpful|thank|best explanation|clear(ly)? explained|learn(ed|t)|saved me|it worked|"
                      r"worked for me|finally understand|great (video|tutorial|explanation)", re.I)


def provisional(video, community, comments, ai, audio_quality=None):
    """A first score from the numbers. The agent reads the video's content and has the last word."""
    score, basis = 6.0, []
    likes, views = video.get("likes"), video.get("views") or 0
    dislikes = community.get("dislikes")
    if likes is not None and dislikes is not None and likes + dislikes > 100:
        ratio = likes / float(likes + dislikes)
        if ratio >= 0.97:
            score += 1
            basis.append("%.0f%% of votes are likes" % (100 * ratio))
        elif ratio < 0.85:
            score -= 1.5
            basis.append("only %.0f%% of votes are likes" % (100 * ratio))
    elif likes is not None and views > 10000:
        rate = likes / float(views)
        if rate >= 0.03:
            score += 0.5
            basis.append("likes are %.1f%% of views" % (100 * rate))
        elif rate < 0.01:
            score -= 0.5
            basis.append("likes are only %.1f%% of views" % (100 * rate))
    if video.get("duration") and community.get("segments"):
        skipped = sum(e - s for s, e, _ in community["segments"]) / float(video["duration"])
        if skipped > 0.25:
            score -= 1.5
            basis.append("viewers marked %.0f%% as skippable" % (100 * skipped))
        elif skipped > 0.10:
            score -= 0.5
            basis.append("viewers marked %.0f%% as skippable" % (100 * skipped))
    if community.get("better_title"):
        score -= 1
        basis.append("viewers submitted a less clickbaity title")
    if comments:
        bad = sum(1 for c in comments if NEGATIVE.search(c["text"])) / float(len(comments))
        good = sum(1 for c in comments if POSITIVE.search(c["text"])) / float(len(comments))
        if bad >= 0.10:
            score -= 1.5
            basis.append("%.0f%% of comments complain" % (100 * bad))
        elif bad >= 0.04:
            score -= 0.5
            basis.append("%.0f%% of comments complain" % (100 * bad))
        if good >= 0.15:
            score += 1
            basis.append("%.0f%% of comments say it helped" % (100 * good))
    if video.get("paid_promotion"):
        score -= 0.5
        basis.append("declared paid promotion")
    if ai and ai["level"] == "LIKELY":
        score -= 2
        basis.append("looks AI-made or mass-produced")
    elif ai and ai["level"] == "POSSIBLE":
        score -= 0.5
        basis.append("some signs of AI or mass production")
    if audio_quality == "ROUGH":
        score -= 1.5
        basis.append("poor audio")
    elif audio_quality == "CLEAN":
        score += 0.3
    score = round(min(10.0, max(0.0, score)), 1)
    label = "WATCH" if score >= 7.5 else "SKIM" if score >= 5 else "SKIP"
    return {"verdict": label, "score": score, "basis": basis or ["no strong signal either way"],
            "note": "From numbers alone. It has not read the content; confirm or overrule it."}
