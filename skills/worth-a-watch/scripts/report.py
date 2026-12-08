# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 whoisjayd
"""Turn the agent's verdict plus the collected data into a timeline SVG and an HTML page.

Every string here can originate from strangers (titles, quoted comments), so all of it is
escaped, the page carries no script, and links are built only from the video id.
"""

import base64
import html
from pathlib import Path

from youtube import VIDEO_ID, clock, seconds_of

VERDICTS = ("WATCH", "SKIM", "SKIP")
BANDS = ("watch", "maybe", "skip")

TIMELINE_CSS = """
.tl text{font:12px ui-monospace,SFMono-Regular,Consolas,monospace;fill:#1f2328}
.tl .dim{fill:#656d76}
.tl .area{fill:#1f2328;fill-opacity:.07}
.tl .line{fill:none;stroke:#1f2328;stroke-width:1.5;stroke-linejoin:round}
.tl .axis{stroke:#656d76;stroke-opacity:.45}
.tl .track{fill:#656d76;fill-opacity:.15}
.tl .watch{fill:#1a7f37} .tl .maybe{fill:#bf8700} .tl .skip{fill:#cf222e}
.tl .ad{fill:#656d76;fill-opacity:.55}
@media (prefers-color-scheme:dark){
.tl text{fill:#e6edf3} .tl .dim{fill:#8d96a0}
.tl .area{fill:#e6edf3;fill-opacity:.09} .tl .line{stroke:#e6edf3}
.tl .watch{fill:#3fb950} .tl .maybe{fill:#d29922} .tl .skip{fill:#ff7b72}}
"""

PAGE_CSS = """
:root{color-scheme:light dark;--text:#1f2328;--dim:#656d76;--bg:#fff;--rule:#d1d9e0;
--watch:#1a7f37;--skim:#9a6700;--skip:#cf222e}
@media (prefers-color-scheme:dark){:root{--text:#e6edf3;--dim:#8d96a0;--bg:#0d1117;--rule:#30363d;
--watch:#3fb950;--skim:#d29922;--skip:#ff7b72}}
body{margin:0 auto;max-width:880px;padding:32px 20px 64px;background:var(--bg);color:var(--text);
font:16px/1.6 system-ui,-apple-system,Segoe UI,sans-serif}
a{color:inherit} h1{font-size:22px;line-height:1.35;margin:0 0 4px} h2{font-size:15px;margin:32px 0 8px}
.dim{color:var(--dim);font-size:14px}
.verdict{border-top:1px solid var(--rule);border-bottom:1px solid var(--rule);padding:16px 0;margin:20px 0}
.verdict b{font-size:28px;margin-right:12px}
.WATCH b{color:var(--watch)} .SKIM b{color:var(--skim)} .SKIP b{color:var(--skip)}
.verdict p{margin:6px 0 0;font-size:18px}
table{border-collapse:collapse;width:100%}
td{padding:5px 12px 5px 0;border-bottom:1px solid var(--rule);vertical-align:top}
td.k{white-space:nowrap;color:var(--dim);width:1%} td.t{white-space:nowrap;width:1%;font-variant-numeric:tabular-nums}
svg{width:100%;min-width:640px;height:auto;display:block} figure{margin:0} .chart{overflow-x:auto} figcaption{color:var(--dim);font-size:13px}
img{width:100%;height:auto;display:block;margin:4px 0 0}
details{margin-top:28px} summary{cursor:pointer}
"""


class ReportError(ValueError):
    """The verdict file is not usable; the message says what to fix."""


def esc(value):
    return html.escape(str(value), quote=True)


def check_verdict(raw, duration):
    """Validate the agent's JSON and normalise times to seconds."""
    if not isinstance(raw, dict):
        raise ReportError("verdict file must hold a JSON object")
    verdict = str(raw.get("verdict", "")).upper()
    if verdict not in VERDICTS:
        raise ReportError('"verdict" must be one of %s' % ", ".join(VERDICTS))
    score = raw.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 10:
        raise ReportError('"score" must be a number from 0 to 10')
    if not str(raw.get("summary", "")).strip():
        raise ReportError('"summary" is required: one plain sentence')
    clean = {"verdict": verdict, "score": score, "summary": str(raw["summary"]).strip()}
    for band in BANDS:
        clean[band] = []
        for item in raw.get(band) or []:
            try:
                start, end = seconds_of(item["from"]), seconds_of(item["to"])
            except (KeyError, TypeError, ValueError):
                raise ReportError('each "%s" entry needs "from" and "to" times like "4:10"' % band)
            if duration:
                end = min(end, duration)
            if not 0 <= start < end:
                raise ReportError('"%s" range %s-%s is empty or outside the video (%s long)'
                                  % (band, item["from"], item["to"], clock(duration)))
            clean[band].append((start, end, str(item.get("note", ""))))
        clean[band].sort()
    reasons = raw.get("reasons") or []
    if not isinstance(reasons, list):
        raise ReportError('"reasons" must be a list of sentences')
    clean["reasons"] = [str(r) for r in reasons]
    heads_up = raw.get("heads_up") or []
    if not isinstance(heads_up, list):
        raise ReportError('"heads_up" must be a list of sentences')
    clean["heads_up"] = [str(h) for h in heads_up]
    for key in ("viewers", "good_for", "not_for", "confidence", "goal"):
        clean[key] = str(raw.get(key) or "").strip()
    return clean


def watch_seconds(verdict):
    """Total length of the ranges marked watch, counting overlaps once."""
    total, reached = 0.0, 0.0
    for start, end, _ in verdict["watch"]:
        if end > reached:
            total += end - max(start, reached)
            reached = end
    return total


def time_line(data, verdict):
    needed = watch_seconds(verdict)
    if not needed or not data["duration"]:
        return ""
    saved = data["duration"] - needed
    text = "Worth your time: %s of %s" % (clock(needed), clock(data["duration"]))
    return text + (" (saves %s)" % clock(saved) if saved >= 30 else "")


def timeline_svg(data, verdict):
    """Replay curve (when YouTube has one) above a strip of watch / maybe / skip ranges."""
    total = data["duration"]
    vid = data["id"]
    if not total or not VIDEO_ID.match(vid):
        return ""
    left, right, width = 8, 872, 880
    curve = data.get("heatmap") or []
    top, base = (34, 120) if curve else (10, 10)
    strip = base + 8

    def x(moment):
        return left + (right - left) * min(max(moment, 0), total) / float(total)

    def link(start, body):
        return '<a href="https://youtu.be/%s?t=%d">%s</a>' % (vid, start, body)

    parts = []
    if curve:
        points = [(x(s + d / 2.0), base - (base - top) * v) for s, d, v in curve]
        line = " ".join("%.1f,%.1f" % p for p in points)
        parts.append('<polygon class="area" points="%.1f,%d %s %.1f,%d"/>'
                     % (points[0][0], base, line, points[-1][0], base))
        parts.append('<polyline class="line" points="%s"/>' % line)
        later = [m for m in curve if m[0] >= total * 0.05]
        if later:
            peak = max(later, key=lambda m: m[2])
            px, py = x(peak[0] + peak[1] / 2.0), base - (base - top) * peak[2]
            anchor = "start" if px < 90 else "end" if px > width - 90 else "middle"
            parts.append('<circle class="line" cx="%.1f" cy="%.1f" r="3.5"/>' % (px, py))
            parts.append(link(peak[0], '<text x="%.1f" y="18" text-anchor="%s">%s most replayed</text>'
                              % (px, anchor, clock(peak[0]))))
        parts.append('<line class="axis" x1="%d" x2="%d" y1="%d" y2="%d"/>' % (left, right, base, base))

    parts.append('<rect class="track" x="%d" y="%d" width="%d" height="14"/>' % (left, strip, right - left))
    for band in BANDS:
        for start, end, note in verdict[band]:
            label = "%s %s-%s %s" % (band, clock(start), clock(end), note)
            parts.append(link(start, '<rect class="%s" x="%.1f" y="%d" width="%.1f" height="14"><title>%s</title></rect>'
                              % (band, x(start), strip, max(x(end) - x(start), 2), esc(label.strip()))))
    for start, end, category in data.get("segments") or []:
        if start < total:
            parts.append('<rect class="ad" x="%.1f" y="%d" width="%.1f" height="3"><title>%s</title></rect>'
                         % (x(start), strip + 16, max(x(end) - x(start), 2),
                            esc("viewer-marked %s %s-%s" % (category, clock(start), clock(end)))))
    for start, title in data.get("chapters") or []:
        if 0 < start < total:
            parts.append('<line class="axis" x1="%.1f" x2="%.1f" y1="%d" y2="%d"><title>%s</title></line>'
                         % (x(start), x(start), strip - 5, strip, esc("%s %s" % (clock(start), title))))

    labels_y = strip + 36
    for index in range(5):
        moment = total * index / 4.0
        anchor = "start" if index == 0 else "end" if index == 4 else "middle"
        parts.append('<text class="dim" x="%.1f" y="%d" text-anchor="%s">%s</text>'
                     % (x(moment), labels_y, anchor, clock(moment)))
    key_x = left
    for band in BANDS:
        if verdict[band]:
            parts.append('<rect class="%s" x="%d" y="%d" width="10" height="10"/>' % (band, key_x, labels_y + 12))
            parts.append('<text class="dim" x="%d" y="%d">%s</text>' % (key_x + 15, labels_y + 21, band))
            key_x += 80
    if data.get("segments"):
        parts.append('<rect class="ad" x="%d" y="%d" width="10" height="3"/>' % (key_x, labels_y + 16))
        parts.append('<text class="dim" x="%d" y="%d">sponsor, intro or filler marked by viewers</text>'
                     % (key_x + 15, labels_y + 21))

    height = labels_y + 30
    alt = "Timeline of the video: parts to watch and skip" + (" under the replay curve" if curve else "")
    return ('<svg xmlns="http://www.w3.org/2000/svg" class="tl" width="%d" height="%d" viewBox="0 0 %d %d" '
            'role="img" aria-label="%s">\n<style>%s</style>\n%s\n</svg>\n'
            % (width, height, width, height, alt, TIMELINE_CSS, "\n".join(parts)))


def facts_rows(data):
    rows = [("Channel", data.get("channel") or "unknown"), ("Length", clock(data["duration"]))]
    if data.get("published"):
        rows.append(("Published", data["published"]))
    views, likes = data.get("views"), data.get("likes")
    if views is not None:
        rows.append(("Views", "{:,}".format(views)))
    if likes is not None:
        rows.append(("Likes", "{:,}".format(likes)))
    if data.get("dislikes") is not None:
        rows.append(("Dislikes (estimate)", "{:,}".format(data["dislikes"])))
    if data.get("comment_count") is not None:
        rows.append(("Comments", "{:,}".format(data["comment_count"])))
    if data.get("paid_promotion"):
        rows.append(("Paid promotion", "declared by the uploader"))
    if data.get("transcript"):
        rows.append(("Transcript", data["transcript"]))
    return rows


def head(title):
    return "\n".join([
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:\">",
        "<title>%s</title>" % esc(title),
        "<style>%s</style>\n</head>\n<body>" % PAGE_CSS,
    ])


def compare_html(entries):
    """entries: [(data, verdict)] -> one page, best score first."""
    order = {"WATCH": 0, "SKIM": 1, "SKIP": 2}
    ranked = sorted(entries, key=lambda e: (-e[1]["score"], order[e[1]["verdict"]], watch_seconds(e[1])))
    out = [head("Compared: %d videos" % len(ranked)), "<h1>%d videos, best first</h1>" % len(ranked)]
    for place, (data, verdict) in enumerate(ranked, 1):
        if not VIDEO_ID.match(data["id"]):
            raise ReportError("saved data has an invalid video id")
        out.append('<div class="verdict %s"><h1>%d. <a href="https://youtu.be/%s">%s</a></h1>'
                   % (verdict["verdict"], place, data["id"], esc(data["title"])))
        details = [esc(data.get("channel", "")), clock(data["duration"]), time_line(data, verdict)]
        out.append('<div class="dim">%s</div>' % ", ".join(d for d in details if d))
        out.append("<p><b>%s</b>%g/10</p><p>%s</p>"
                   % (verdict["verdict"], verdict["score"], esc(verdict["summary"])))
        out.append('<div class="chart">%s</div></div>' % timeline_svg(data, verdict))
    out.append("</body>\n</html>\n")
    return "\n".join(out)


def page_html(data, verdict, folder):
    vid = data["id"]
    if not VIDEO_ID.match(vid):
        raise ReportError("saved data has an invalid video id")
    url = "https://youtu.be/" + vid
    out = [
        head("%s: %s" % (verdict["verdict"], data["title"])),
        '<h1><a href="%s">%s</a></h1>' % (url, esc(data["title"])),
        '<div class="dim">%s, %s</div>' % (esc(data.get("channel", "")), clock(data["duration"])),
        '<div class="verdict %s"><b>%s</b>%g/10<p>%s</p>%s%s</div>'
        % (verdict["verdict"], verdict["verdict"], verdict["score"], esc(verdict["summary"]),
           '<div class="dim">%s</div>' % time_line(data, verdict) if time_line(data, verdict) else "",
           '<div class="dim">Judged for: %s</div>' % esc(verdict["goal"]) if verdict["goal"] else ""),
    ]
    graphic = timeline_svg(data, verdict)
    if graphic:
        caption = "Click a coloured range to open the video there."
        if data.get("heatmap"):
            caption = "The curve shows what viewers replayed. " + caption
        out.append('<figure><div class="chart">%s</div><figcaption>%s</figcaption></figure>' % (graphic, caption))

    rows = []
    ranges = sorted((start, end, band, note) for band in BANDS for start, end, note in verdict[band])
    for start, end, band, note in ranges:
        rows.append('<tr><td class="k">%s</td><td class="t"><a href="%s?t=%d">%s-%s</a></td><td>%s</td></tr>'
                    % (band.title(), url, start, clock(start), clock(end), esc(note)))
    if rows:
        out.append("<h2>Where to spend your time</h2><table>%s</table>" % "".join(rows))
    if verdict["heads_up"]:
        out.append("<h2>Before you follow along</h2><ul>%s</ul>"
                   % "".join("<li>%s</li>" % esc(h) for h in verdict["heads_up"]))
    if verdict["reasons"]:
        out.append("<h2>Why</h2><ul>%s</ul>" % "".join("<li>%s</li>" % esc(r) for r in verdict["reasons"]))
    for key, heading in (("viewers", "What viewers say"), ("good_for", "Good for"),
                         ("not_for", "Not for"), ("confidence", "Confidence")):
        if verdict[key]:
            out.append("<h2>%s</h2><p>%s</p>" % (heading, esc(verdict[key])))
    if data.get("gaps"):
        out.append("<h2>Missing evidence</h2><ul>%s</ul>" % "".join("<li>%s</li>" % esc(g) for g in data["gaps"]))

    out.append("<h2>Numbers</h2><table>%s</table>"
               % "".join('<tr><td class="k">%s</td><td>%s</td></tr>' % (esc(k), esc(v)) for k, v in facts_rows(data)))

    pictures = []
    for sheet in data.get("sheets") or []:
        path = Path(folder) / Path(sheet["file"]).name  # never read outside the video's folder
        if path.is_file():
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            span = "%s-%s" % (clock(sheet["start"]), clock(sheet["end"]))
            pictures.append('<figure><img alt="Frames from %s" src="data:image/jpeg;base64,%s">'
                            "<figcaption>%s</figcaption></figure>" % (span, encoded, span))
    if pictures:
        out.append("<details><summary>Frames sampled from the video</summary>%s</details>" % "".join(pictures))
    out.append("</body>\n</html>\n")
    return "\n".join(out)
