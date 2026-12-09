# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 whoisjayd
"""Small YouTube client using only the Python standard library.

Reads the public watch page and the InnerTube endpoints that youtube.com itself calls.
The approach follows NoteWise (https://github.com/whoisjayd/notewise) by whoisjayd;
the comment, heatmap and storyboard layouts follow what yt-dlp documents in its source.
No API key, no login, no third-party packages.
"""

import gzip
import hashlib
import html
import http.cookiejar
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0 Safari/537.36"
)
# InnerTube app clients. Their caption and stream URLs need no proof-of-origin token.
# If captions or video frames stop working, bump these versions first.
CLIENTS = {
    "ANDROID_VR": {
        "id": "28",
        "version": "1.65.10",
        "agent": "com.google.android.apps.youtube.vr.oculus/1.65.10 (Linux; U; Android 12L; "
        "eureka-user Build/SQ3A.220605.009.A1) gzip",
        "device": {"deviceMake": "Oculus", "deviceModel": "Quest 3", "androidSdkVersion": 32,
                   "osName": "Android", "osVersion": "12L"},
    },
    "ANDROID": {
        "id": "3",
        "version": "20.10.38",
        "agent": "com.google.android.youtube/20.10.38 (Linux; U; Android 11) gzip",
        "device": {"androidSdkVersion": 30, "osName": "Android", "osVersion": "11"},
    },
}
API = "https://www.youtube.com/youtubei/v1/"
ALLOWED_HOSTS = ("youtube.com", "ytimg.com", "googlevideo.com")
COMMUNITY_HOSTS = ("sponsor.ajay.app", "returnyoutubedislikeapi.com")
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


class YouTubeError(Exception):
    """A failure with a message that is safe to show to the user."""


# ---------------------------------------------------------------- small helpers


def walk(obj, key):
    """Yield every value stored under `key`, anywhere in nested JSON."""
    stack = [obj]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if key in node:
                yield node[key]
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))


def first(obj, key, default=None):
    return next(walk(obj, key), default)


def text_of(node):
    """Flatten YouTube's several text shapes into a string."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if "simpleText" in node:
        return node["simpleText"]
    if "content" in node:
        return node["content"]
    return "".join(run.get("text", "") for run in node.get("runs", []))


def parse_count(value):
    """'5.6K' -> 5600, '9,774 Comments' -> 9774, unknown -> None."""
    match = re.search(r"([\d][\d,.]*)\s*([KMB])?", str(value or ""), re.I)
    if not match:
        return None
    number, suffix = match.group(1).replace(",", ""), (match.group(2) or "").upper()
    try:
        return int(float(number) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[suffix])
    except ValueError:
        return None


def clock(seconds):
    seconds = int(max(0, seconds or 0))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return "%d:%02d:%02d" % (hours, minutes, secs) if hours else "%d:%02d" % (minutes, secs)


def seconds_of(value):
    """'90', '1:30' or '1:02:03' -> seconds."""
    parts = str(value).strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError("bad time: %r" % value)
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)
    return total


def video_id(value):
    """Return the 11-character id from a YouTube URL or a bare id."""
    value = value.strip()
    if VIDEO_ID.match(value):
        return value
    url = urllib.parse.urlsplit(value if "//" in value else "https://" + value)
    host = (url.hostname or "").lower()
    candidate = ""
    if host == "youtu.be":
        candidate = url.path.strip("/").split("/")[0]
    elif host == "youtube.com" or host.endswith((".youtube.com", ".youtube-nocookie.com")):
        parts = url.path.strip("/").split("/")
        if parts[0] in ("shorts", "live", "embed", "v") and len(parts) > 1:
            candidate = parts[1]
        else:
            candidate = urllib.parse.parse_qs(url.query).get("v", [""])[0]
    if VIDEO_ID.match(candidate):
        return candidate
    raise YouTubeError("Not a YouTube video URL or id: %r" % value)


def host_allowed(url, hosts=ALLOWED_HOSTS):
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host == h or host.endswith("." + h) for h in hosts)


AI_LABEL = re.compile(
    r"altered or synthetic|synthetically generated|made with ai|ai[- ]generated|content credentials|c2pa", re.I)


def ai_disclosure(*blobs, limit=3):
    """Visible strings in the page data that look like YouTube's 'made with AI' label."""
    found = []
    stack = list(blobs)
    while stack and len(found) < limit:
        node = stack.pop()
        if isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, str) and len(node) < 220 and AI_LABEL.search(node):
            text = " ".join(node.split())
            if text not in found:
                found.append(text)
    return found


def embedded_json(html, marker):
    match = re.search(marker + r"(?=\{)", html)
    if not match:
        return None
    try:
        return json.JSONDecoder().raw_decode(html, match.end())[0]
    except ValueError:
        return None


# ---------------------------------------------------------------- parsers


def parse_caption_xml(body):
    """Both caption formats YouTube serves -> [(start, duration, text)]."""
    raw = body.encode() if isinstance(body, str) else body
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:  # captions never need a DTD
        raise ET.ParseError("unexpected DTD in caption file")
    root = ET.fromstring(body)
    segments = []
    for node in root.iter():
        if node.tag == "p":
            start, duration, scale = node.get("t"), node.get("d"), 1000.0
        elif node.tag == "text":
            start, duration, scale = node.get("start"), node.get("dur"), 1.0
        else:
            continue
        text = " ".join("".join(node.itertext()).split())
        if text and start is not None:
            text = html.unescape(text)  # captions are sometimes escaped twice
            segments.append((float(start) / scale, float(duration or 0) / scale, text))
    return segments


def pick_track(tracks, lang=None):
    """Prefer human captions in the spoken language, then auto captions."""
    if not tracks:
        return None

    def base(track):
        return track.get("languageCode", "").split("-")[0].lower()

    def best(code):
        matches = [t for t in tracks if base(t) == code]
        matches.sort(key=lambda t: t.get("kind") == "asr")
        return matches[0] if matches else None

    if lang:
        return best(lang.split("-")[0].lower())
    spoken = [base(t) for t in tracks if t.get("kind") == "asr"]
    if spoken:
        return best("en" if "en" in spoken else spoken[0])
    return best("en") or tracks[0]


def parse_storyboard(spec, duration):
    """Storyboard spec -> highest-resolution sheet list with each sheet's start time."""
    parts = (spec or "").split("|")
    if len(parts) < 2:
        return None
    level = len(parts) - 2
    fields = parts[-1].split("#")
    if len(fields) < 8:
        return None
    width, height, count, cols, rows, interval_ms = (int(x) for x in fields[:6])
    name, sigh = fields[6], fields[7]
    if count <= 0 or cols <= 0 or rows <= 0:
        return None
    interval = interval_ms / 1000.0 or duration / float(count)
    per_sheet = cols * rows
    sheets = []
    for index in range(int(math.ceil(count / float(per_sheet)))):
        url = parts[0].replace("$L", str(level)).replace("$N", name.replace("$M", str(index)))
        sheets.append(
            {
                "url": url + "&sigh=" + sigh,
                "start": index * per_sheet * interval,
                "end": min(duration, (index + 1) * per_sheet * interval),
            }
        )
    return {
        "width": width,
        "height": height,
        "cols": cols,
        "rows": rows,
        "interval": interval,
        "sheets": [s for s in sheets if s["start"] < duration or not duration],
    }


def parse_heatmap(data):
    for entity in walk(data, "macroMarkersListEntity"):
        markers = entity.get("markersList", {})
        if markers.get("markerType") != "MARKER_TYPE_HEATMAP":
            continue
        return [
            (
                int(m.get("startMillis", 0)) / 1000.0,
                int(m.get("durationMillis", 0)) / 1000.0,
                float(m.get("intensityScoreNormalized", 0)),
            )
            for m in markers.get("markers", [])
        ]
    return []


def heatmap_peaks(heatmap, duration, limit=5):
    """Most replayed moments, ignoring the opening spike every video has."""
    gap = duration * 0.05
    chosen = []
    candidates = sorted((m for m in heatmap if m[0] >= gap), key=lambda m: -m[2])
    for start, length, value in candidates:
        if all(abs(start - other[0]) > gap for other in chosen):
            chosen.append((start, length, value))
        if len(chosen) == limit:
            break
    return sorted(chosen)


def description_links(description, limit=15):
    links = []
    for link in re.findall(r"https?://[^\s<>()\"']+", description or ""):
        link = link.rstrip(".,;:!")
        if link not in links:
            links.append(link)
    return links[:limit]


def disclosures(description, limit=6):
    """Description lines that reveal a commercial interest."""
    pattern = re.compile(r"sponsor|affiliate|paid partnership|#ad\b|promo code|\buse (my )?code\b|"
                         r"discount|commission", re.I)
    found = [" ".join(line.split()) for line in (description or "").splitlines() if pattern.search(line)]
    return [line[:200] for line in found][:limit]


def parse_chapters(data, description):
    chapters = []
    for item in walk(data, "chapterRenderer"):
        start = int(item.get("timeRangeStartMillis", 0)) / 1000.0
        chapters.append((start, text_of(item.get("title"))))
    if chapters:
        return sorted(set(chapters))
    for line in (description or "").splitlines():
        match = re.match(r"\s*\(?((?:\d+:)?\d{1,2}:\d{2})\)?\s*[-:|]?\s*(.+)", line)
        if match:
            chapters.append((seconds_of(match.group(1)), match.group(2).strip()))
    return chapters if len(chapters) >= 2 else []


def comment_panel(data):
    """-> (newest-first token, total comment count) from the watch page."""
    newest, total = None, None
    for panel in walk(data, "engagementPanelSectionListRenderer"):
        ident = str(panel.get("panelIdentifier") or panel.get("targetId") or "")
        if "comments" not in ident:
            continue
        header = panel.get("header", {})
        items = first(header, "sortFilterSubMenuRenderer", {}).get("subMenuItems", [])
        if len(items) > 1:
            newest = first(items[1], "token")
        total = parse_count(text_of(first(header, "contextualInfo"))) or total
    return newest, total


def parse_comment_page(response):
    """One /next response -> (comments, next page token)."""
    payloads = {}
    for payload in walk(response, "commentEntityPayload"):
        payloads[payload.get("properties", {}).get("commentId")] = payload
    pinned, reply_tokens = set(), {}
    items = []
    for endpoint in response.get("onResponseReceivedEndpoints", []):
        for command in endpoint.values():
            if isinstance(command, dict):
                items.extend(command.get("continuationItems", []))
    next_token = None
    for item in items:
        if "continuationItemRenderer" in item:
            next_token = first(item, "token", next_token)
            continue
        thread = item.get("commentThreadRenderer")
        if not thread:
            continue
        view = first(thread.get("commentViewModel", {}), "commentId")
        if view and first(thread.get("commentViewModel", {}), "pinnedText"):
            pinned.add(view)
        token = first(thread.get("replies", {}), "token")
        if view and token:
            reply_tokens[view] = token
    comments = []
    for cid, payload in payloads.items():
        props, author = payload.get("properties", {}), payload.get("author", {})
        toolbar = payload.get("toolbar", {})
        comments.append(
            {
                "id": cid,
                "text": text_of(props.get("content")),
                "published": props.get("publishedTime", ""),
                "likes": parse_count(toolbar.get("likeCountNotliked")) or 0,
                "replies": parse_count(toolbar.get("replyCount")) or 0,
                "is_reply": bool(props.get("replyLevel")),
                "by_creator": bool(author.get("isCreator")),
                "pinned": cid in pinned,
                "reply_token": reply_tokens.get(cid),
            }
        )
    return comments, next_token


def parse_listing(data, limit):
    """Videos from a search, playlist or channel page."""
    videos, seen = [], set()

    def add(vid, title, duration, details):
        if vid and VIDEO_ID.match(vid) and vid not in seen:
            seen.add(vid)
            videos.append({"id": vid, "title": title, "duration": duration, "details": details})

    stack = [data]
    while stack and len(videos) < limit:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        renderer = node.get("videoRenderer") or node.get("playlistVideoRenderer")
        lockup = node.get("lockupViewModel")
        short = node.get("shortsLockupViewModel")
        if short:
            overlay = short.get("overlayMetadata", {})
            add(
                first(short.get("onTap", {}), "videoId"),
                text_of(overlay.get("primaryText")),
                "Short",
                [t for t in text_of(overlay.get("secondaryText")).split(" · ") if t],
            )
        elif renderer:
            details = [
                text_of(renderer.get(key))
                for key in ("ownerText", "shortBylineText", "viewCountText", "publishedTimeText", "videoInfo")
                if renderer.get(key)
            ]
            add(
                renderer.get("videoId"),
                text_of(renderer.get("title")),
                text_of(renderer.get("lengthText")),
                list(dict.fromkeys(details)),
            )
        elif lockup and lockup.get("contentType") == "LOCKUP_CONTENT_TYPE_VIDEO":
            body = {k: v for k, v in lockup.items() if k != "rendererContext"}
            texts = [text_of(t) for t in walk(body, "text")]
            durations = [t for t in texts if re.match(r"^(\d+:)?\d{1,2}:\d{2}$", t)]
            title = first(body.get("metadata", {}), "title")
            add(
                lockup.get("contentId"),
                text_of(title),
                durations[0] if durations else "",
                [t for t in texts if t and t not in durations][:4],
            )
        else:
            stack.extend(reversed(list(node.values())))
    return videos


# ---------------------------------------------------------------- client


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    """The host allow-list must also hold after a redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not host_allowed(newurl, ALLOWED_HOSTS + COMMUNITY_HOSTS):
            raise YouTubeError("Redirected to an unexpected host (usually a bot check): %s"
                               % (urllib.parse.urlsplit(newurl).hostname or "unknown"))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Client:
    def __init__(self, cookie_file=None, timeout=30):
        self.timeout = timeout
        jar = http.cookiejar.MozillaCookieJar()
        if cookie_file:
            try:
                jar.load(cookie_file, ignore_discard=True, ignore_expires=True)
            except (OSError, http.cookiejar.LoadError) as error:
                raise YouTubeError("Cannot read cookie file: %s" % error)
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _SafeRedirects())
        self.has_cookies = bool(cookie_file)
        self.api_key = None
        self.context = None
        self.visitor = None

    def fetch(self, url, body=None, headers=None, hosts=ALLOWED_HOSTS, retries=3):
        if not host_allowed(url, hosts):
            raise YouTubeError("Refusing to request unexpected host: %s" % url[:80])
        merged = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip"}
        if not self.has_cookies and host_allowed(url, ("youtube.com",)):
            merged["Cookie"] = "SOCS=CAI"  # skips the EU consent interstitial
        merged.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            merged["Content-Type"] = "application/json"
        for attempt in range(retries):
            try:
                request = urllib.request.Request(url, data, merged)
                with self.opener.open(request, timeout=self.timeout) as response:
                    raw = response.read()
                    if response.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return raw
            except urllib.error.HTTPError as error:
                if error.code not in (429, 500, 502, 503) or attempt == retries - 1:
                    hint = " (rate limited; wait, or pass --cookies)" if error.code == 429 else ""
                    raise YouTubeError("HTTP %d%s" % (error.code, hint))
            except (urllib.error.URLError, OSError) as error:
                if attempt == retries - 1:
                    raise YouTubeError("Network error: %s" % getattr(error, "reason", error))
            time.sleep(2 ** (attempt + 1))

    def page(self, path):
        """Fetch a youtube.com page -> (html, ytInitialData). Also learns the API context."""
        separator = "&" if "?" in path else "?"
        for attempt in range(3):
            html = self.fetch("https://www.youtube.com" + path + separator + "hl=en").decode("utf-8", "replace")
            data = embedded_json(html, r"ytInitialData\s*=\s*")
            if data is not None:
                break
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
        config = embedded_json(html, r"ytcfg\.set\(\s*") or {}
        self.api_key = config.get("INNERTUBE_API_KEY", self.api_key)
        self.context = config.get("INNERTUBE_CONTEXT", self.context)
        self.visitor = config.get("VISITOR_DATA", self.visitor)
        if data is None:
            raise YouTubeError("YouTube returned a page without data (bot check or layout change).")
        return html, data

    def next_page(self, token):
        url = API + "next?prettyPrint=false" + ("&key=" + self.api_key if self.api_key else "")
        return json.loads(self.fetch(url, {"context": self.context, "continuation": token}))

    def player(self, vid, name, with_visitor=True):
        spec = CLIENTS[name]
        client = {"clientName": name, "clientVersion": spec["version"], "hl": "en",
                  "userAgent": spec["agent"]}
        client.update(spec["device"])
        headers = {"User-Agent": spec["agent"], "X-YouTube-Client-Name": spec["id"],
                   "X-YouTube-Client-Version": spec["version"]}
        if self.visitor and with_visitor:
            client["visitorData"] = headers["X-Goog-Visitor-Id"] = self.visitor
        body = {"context": {"client": client}, "videoId": vid}
        return json.loads(self.fetch(API + "player?prettyPrint=false", body, headers))

    def app_player(self, vid):
        """-> (player response with captions if any client offers them, its user agent)."""
        fallback = ({}, BROWSER_UA)
        for name in CLIENTS:
            try:
                response = self.player(vid, name)
            except (YouTubeError, ValueError):
                continue
            if response.get("captions"):
                return response, CLIENTS[name]["agent"]
            if response.get("videoDetails"):
                fallback = (response, CLIENTS[name]["agent"])
        return fallback

    def video(self, value):
        """Everything available from the watch page for one video."""
        vid = video_id(value)
        page, data = self.page("/watch?v=" + vid)
        player = embedded_json(page, r"ytInitialPlayerResponse\s*=\s*") or {}
        alternate, caption_agent = self.app_player(vid)
        details = player.get("videoDetails") or alternate.get("videoDetails")
        if not details:
            status = player.get("playabilityStatus", {})
            reason = status.get("reason") or status.get("status") or "no video data"
            raise YouTubeError("Video %s is unavailable: %s" % (vid, reason))
        micro = player.get("microformat", {}).get("playerMicroformatRenderer", {})
        duration = float(details.get("lengthSeconds") or 0)
        captions = (alternate.get("captions") or player.get("captions") or {}).get(
            "playerCaptionsTracklistRenderer", {}
        )
        description = details.get("shortDescription", "")
        spec = first(player.get("storyboards", {}), "spec") or first(alternate.get("storyboards", {}), "spec")
        comment_token = None
        for section in walk(data, "itemSectionRenderer"):
            if section.get("sectionIdentifier") == "comment-item-section":
                comment_token = first(section, "token")
        newest_token, comment_count = comment_panel(data)
        status = player.get("playabilityStatus", {})
        broadcast = micro.get("liveBroadcastDetails", {})
        # A finished endless stream reports its whole broadcast time as the length.
        if details.get("isLiveContent") and duration > 12 * 3600:
            duration = 0.0
        return {
            "id": vid,
            "url": "https://www.youtube.com/watch?v=" + vid,
            "title": details.get("title", ""),
            "channel": details.get("author", ""),
            "channel_id": details.get("channelId", ""),
            "subscribers": parse_count(text_of(first(data, "subscriberCountText"))),
            "duration": duration,
            "views": int(details.get("viewCount") or 0),
            "likes": int(micro["likeCount"]) if micro.get("likeCount") else None,
            "published": (micro.get("publishDate") or "")[:10],
            "category": micro.get("category", ""),
            "keywords": details.get("keywords", []),
            "is_live": bool(details.get("isLive") or details.get("isUpcoming") or broadcast.get("isLiveNow")),
            "unplayable": "" if status.get("status", "OK") == "OK" else (status.get("reason") or status["status"]),
            "paid_promotion": bool(player.get("paidContentOverlay")),
            "ai_labels": ai_disclosure(data, player.get("microformat", {})),
            "description": description,
            "chapters": parse_chapters(data, description),
            "heatmap": parse_heatmap(data),
            "tracks": captions.get("captionTracks", []),
            "translations": [x.get("languageCode") for x in captions.get("translationLanguages", [])],
            "storyboard": parse_storyboard(spec, duration),
            "comment_token": comment_token,
            "newest_token": newest_token,
            "comment_count": comment_count,
            "caption_agent": caption_agent,
        }

    def transcript(self, video, lang=None, translate=None):
        """-> (segments, description of the track) or ([], reason)."""
        track = pick_track(video["tracks"], lang)
        if not track:
            available = sorted({t.get("languageCode") for t in video["tracks"]})
            if available:
                return [], "no %s captions; available: %s" % (lang, ", ".join(available))
            return [], "this video has no captions"
        url = urllib.parse.urlsplit(track["baseUrl"])
        query = [(k, v) for k, v in urllib.parse.parse_qsl(url.query, keep_blank_values=True) if k != "tlang"]
        if translate:
            query.append(("tlang", translate))
        try:
            body = self.fetch(
                urllib.parse.urlunsplit(url._replace(query=urllib.parse.urlencode(query))),
                headers={"User-Agent": video["caption_agent"]},
            )
        except YouTubeError as error:
            if translate:
                raise YouTubeError("%s; YouTube heavily rate-limits translated captions" % error)
            raise
        if not body.strip():
            return [], "YouTube returned an empty caption file"
        kind = "auto-generated" if track.get("kind") == "asr" else "uploaded"
        label = "%s %s captions" % (track.get("languageCode"), kind)
        if translate:
            label += ", machine-translated to " + translate
        try:
            return parse_caption_xml(body), label
        except ET.ParseError:
            return [], "caption file could not be parsed"

    def comments(self, video, limit=60, sort="top", reply_threads=0):
        """-> (comments, total comment count or None). Raises if comments are unavailable."""
        token = video["newest_token" if sort == "new" else "comment_token"]
        if not token:
            if video["comment_token"]:
                raise YouTubeError("newest-first sorting is unavailable")
            raise YouTubeError("comments are turned off or not exposed for this video")
        response = self.next_page(token)
        header = first(response, "commentsHeaderRenderer", {})
        total = video["comment_count"] or parse_count(text_of(header.get("countText")))
        collected, seen = [], set()
        while len(collected) < limit:
            page, token = parse_comment_page(response)
            fresh = [c for c in page if c["id"] not in seen and not c["is_reply"]]
            seen.update(c["id"] for c in fresh)
            collected.extend(fresh)
            if not token or not fresh or len(collected) >= limit:
                break
            response = self.next_page(token)
        collected = collected[:limit]
        threads = sorted((c for c in collected if c["reply_token"]), key=lambda c: -c["replies"])
        for comment in threads[:reply_threads]:
            try:
                replies, _ = parse_comment_page(self.next_page(comment["reply_token"]))
            except (YouTubeError, ValueError):
                continue
            comment["thread"] = [r for r in replies if r["id"] != comment["id"]][:8]
        return collected, total

    def community(self, vid):
        """Crowd-sourced signals. Only a hash prefix is sent to the SponsorBlock server."""
        result = {"dislikes": None, "segments": [], "better_title": None, "errors": []}
        prefix = hashlib.sha256(vid.encode()).hexdigest()[:4]

        def get(url):
            try:
                return json.loads(self.fetch(url, hosts=COMMUNITY_HOSTS, retries=1))
            except (YouTubeError, ValueError) as error:
                if "HTTP 404" not in str(error):  # 404 means nobody has submitted anything
                    result["errors"].append("%s: %s" % (urllib.parse.urlsplit(url).hostname, error))
                return None

        votes = get("https://returnyoutubedislikeapi.com/votes?videoId=" + vid)
        if votes:
            result["dislikes"] = votes.get("dislikes")
        categories = urllib.parse.quote(json.dumps(["sponsor", "selfpromo", "interaction", "intro", "outro", "filler"]))
        found = get("https://sponsor.ajay.app/api/skipSegments/%s?categories=%s" % (prefix, categories))
        for entry in found or []:
            if entry.get("videoID") == vid:
                result["segments"] = sorted(
                    (s["segment"][0], s["segment"][1], s["category"]) for s in entry.get("segments", [])
                )
        branding = get("https://sponsor.ajay.app/api/branding/" + prefix)
        for title in ((branding or {}).get(vid) or {}).get("titles", []):
            if not title.get("original") and (title.get("votes", 0) >= 0 or title.get("locked")):
                result["better_title"] = title.get("title")
                break
        return result

    def channel_videos(self, channel_id, limit=30):
        _, data = self.page("/channel/%s/videos" % urllib.parse.quote(channel_id))
        return parse_listing(data, limit)

    def search(self, query, limit=10):
        _, data = self.page("/results?search_query=" + urllib.parse.quote_plus(query))
        return parse_listing(data, limit)

    def listing(self, value, limit=50):
        """A playlist URL/id, a channel URL, or an @handle."""
        value = value.strip()
        url = urllib.parse.urlsplit(value if "//" in value else "https://" + value)
        playlist = urllib.parse.parse_qs(url.query).get("list", [""])[0]
        if not playlist and re.match(r"^(PL|UU|OL|FL)[A-Za-z0-9_-]{10,}$", value):
            playlist = value
        if playlist:
            _, data = self.page("/playlist?list=" + urllib.parse.quote(playlist))
        else:
            if value.startswith("@"):
                path = "/" + value
            elif (url.hostname or "").endswith("youtube.com"):
                path = url.path.rstrip("/")
            else:
                raise YouTubeError("Give a playlist URL, a channel URL or an @handle.")
            path = re.sub(r"/(videos|featured)$", "", path)
            _, data = self.page(urllib.parse.quote(path, safe="/@%") + "/videos")
        return parse_listing(data, limit)

    def stream(self, vid):
        """-> (url, user agent, height) of a seekable video file, or None.

        Only the combined audio+video file (usually 360p) can be read from any position
        without a proof-of-origin token; sharper streams answer 403.
        """
        usable = []
        for attempt in range(8):  # YouTube includes this file in only some replies
            try:
                response = self.player(vid, "ANDROID", with_visitor=attempt % 2 == 0)
            except (YouTubeError, ValueError):
                response = {}
            usable = [f for f in response.get("streamingData", {}).get("formats", []) if f.get("url")]
            if usable:
                break
            if attempt < 7:
                time.sleep(1)
        if not usable:
            return None
        best = max(usable, key=lambda f: f.get("height", 0))
        return best["url"], CLIENTS["ANDROID"]["agent"], best.get("height", 0)

    def download(self, stream, path, chunk=256 * 1024, workers=8):
        """Save an audio-only stream using small closed byte ranges; googlevideo refuses open or large ones."""
        from concurrent.futures import ThreadPoolExecutor

        def part(start, end):
            return self.fetch(stream["url"], headers={"User-Agent": stream["agent"],
                                                      "Range": "bytes=%d-%d" % (start, end)}, hosts=("googlevideo.com",))

        size = parse_count(urllib.parse.parse_qs(urllib.parse.urlsplit(stream["url"]).query).get("clen", [""])[0])
        with open(path, "wb") as out:
            if size:
                spans = [(a, min(a + chunk, size) - 1) for a in range(0, size, chunk)]
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for body in pool.map(lambda span: part(*span), spans):
                        out.write(body)
                return
            offset = 0
            while True:  # size unknown: read until a short or refused range
                try:
                    body = part(offset, offset + chunk - 1)
                except YouTubeError:
                    if offset:
                        return
                    raise
                out.write(body)
                offset += len(body)
                if len(body) < chunk:
                    return

    def readable(self, url, agent):
        """True if the CDN serves this URL past its first 256 KiB; many URLs 403 beyond that."""
        size = parse_count(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("clen", [""])[0]) or 0
        if 0 < size <= 262144:
            return True
        offset = min(524288, max(size - 2048, 0) // 2) if size else 524288
        try:
            self.fetch(url, headers={"User-Agent": agent, "Range": "bytes=%d-%d" % (offset, offset + 1023)},
                       hosts=("googlevideo.com",), retries=1)
            return True
        except YouTubeError:
            return False

    def audio_stream(self, vid):
        """-> {url, agent, mime, bitrate, audio_only} for reading the soundtrack, or None.

        The combined audio+video file is tried first: ffmpeg can read it from any position, which
        is not true of the audio-only files (googlevideo refuses them past the first 256 KiB from
        many addresses). An audio-only file is the fallback, saved with small closed ranges.
        """
        found = self.stream(vid)
        if found:
            return {"url": found[0], "agent": found[1], "audio_only": False, "mime": "video/mp4", "bitrate": 0}
        if not self.visitor:  # ANDROID_VR answers LOGIN_REQUIRED without a visitor id
            try:
                self.page("/watch?v=" + vid)
            except YouTubeError:
                pass
        for name in ("ANDROID_VR", "ANDROID"):
            try:
                response = self.player(vid, name)
            except (YouTubeError, ValueError):
                continue
            formats = response.get("streamingData", {}).get("adaptiveFormats", [])
            audio = [f for f in formats if f.get("url") and str(f.get("mimeType", "")).startswith("audio/mp4")
                     and f.get("audioTrack", {}).get("audioIsDefault", True)]  # not a dubbed track
            audio.sort(key=lambda f: f.get("bitrate", 0))
            for pick in audio[:2]:
                if self.readable(pick["url"], CLIENTS[name]["agent"]):
                    return {"url": pick["url"], "agent": CLIENTS[name]["agent"], "audio_only": True,
                            "mime": "audio/mp4", "bitrate": int(pick.get("bitrate", 0))}
        return None
