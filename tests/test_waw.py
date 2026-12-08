# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 whoisjayd
"""Offline tests for the parsing and filtering logic. No network."""

import sys
import unittest
from argparse import Namespace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "worth-a-watch" / "scripts"))

import report  # noqa: E402
import waw  # noqa: E402
import youtube  # noqa: E402


class VideoIdTest(unittest.TestCase):
    def test_url_shapes(self):
        for value in (
            "dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=30s",
            "youtu.be/dQw4w9WgXcQ?si=abc",
            "https://m.youtube.com/shorts/dQw4w9WgXcQ",
            "https://www.youtube.com/live/dQw4w9WgXcQ",
            "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ",
        ):
            self.assertEqual(youtube.video_id(value), "dQw4w9WgXcQ", value)

    def test_rejects_other_hosts(self):
        for value in (
            "https://evil.com/watch?v=dQw4w9WgXcQ",
            "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
            "https://notyoutube.com/watch?v=dQw4w9WgXcQ",
            "file:///etc/passwd",
        ):
            with self.assertRaises(youtube.YouTubeError, msg=value):
                youtube.video_id(value)

    def test_host_allow_list(self):
        self.assertTrue(youtube.host_allowed("https://i.ytimg.com/sb/x.jpg"))
        self.assertFalse(youtube.host_allowed("http://www.youtube.com/"))
        self.assertFalse(youtube.host_allowed("https://youtube.com.evil.com/"))


class ParsingTest(unittest.TestCase):
    def test_counts_and_times(self):
        self.assertEqual(youtube.parse_count("5.6K"), 5600)
        self.assertEqual(youtube.parse_count("9,774 Comments"), 9774)
        self.assertEqual(youtube.parse_count("8.82M subscribers"), 8820000)
        self.assertIsNone(youtube.parse_count(""))
        self.assertEqual(youtube.seconds_of("1:02:03"), 3723)
        self.assertEqual(youtube.clock(3723), "1:02:03")
        with self.assertRaises(ValueError):
            youtube.seconds_of("soon")

    def test_both_caption_formats(self):
        new = '<timedtext><body><p t="1000" d="500"><s>hello</s><s> there</s></p><p t="2000">\n</p></body></timedtext>'
        old = '<transcript><text start="1" dur="0.5">it&amp;#39;s here</text></transcript>'
        self.assertEqual(youtube.parse_caption_xml(new), [(1.0, 0.5, "hello there")])
        self.assertEqual(youtube.parse_caption_xml(old), [(1.0, 0.5, "it's here")])

    def test_captions_with_dtd_are_refused(self):
        with self.assertRaises(youtube.ET.ParseError):
            youtube.parse_caption_xml('<!DOCTYPE x [<!ENTITY a "b">]><transcript/>')

    def test_track_choice(self):
        auto_hi = {"languageCode": "hi", "kind": "asr"}
        human_hi = {"languageCode": "hi"}
        human_ar = {"languageCode": "ar"}
        tracks = [human_ar, auto_hi, human_hi]
        self.assertIs(youtube.pick_track(tracks), human_hi)
        self.assertIs(youtube.pick_track(tracks, "ar"), human_ar)
        self.assertIsNone(youtube.pick_track(tracks, "fr"))
        self.assertIsNone(youtube.pick_track([]))

    def test_storyboard(self):
        spec = "https://i.ytimg.com/sb/x/storyboard3_L$L/$N.jpg?a=1|48#27#100#10#10#0#default#s0|320#180#20#3#3#10000#M$M#s1"
        board = youtube.parse_storyboard(spec, 195)
        self.assertEqual(len(board["sheets"]), 3)
        self.assertEqual(board["sheets"][1]["url"], "https://i.ytimg.com/sb/x/storyboard3_L1/M1.jpg?a=1&sigh=s1")
        self.assertEqual((board["sheets"][2]["start"], board["sheets"][2]["end"]), (180.0, 195))
        self.assertIsNone(youtube.parse_storyboard("", 10))

    def test_heatmap_peaks_ignore_opening(self):
        heat = [(0, 1, 1.0), (50, 1, 0.9), (51, 1, 0.8), (80, 1, 0.7)]
        self.assertEqual([p[0] for p in youtube.heatmap_peaks(heat, 100)], [50, 80])

    def test_chapters_from_description(self):
        found = youtube.parse_chapters({}, "intro text\n0:00 Start\n1:30 - Setup")
        self.assertEqual(found, [(0.0, "Start"), (90.0, "Setup")])

    def test_comment_page(self):
        def payload(cid, text, likes):
            return {"commentEntityPayload": {
                "properties": {"commentId": cid, "content": {"content": text}},
                "author": {"isCreator": cid == "b"},
                "toolbar": {"likeCountNotliked": likes, "replyCount": "2"},
            }}

        def thread(cid, pinned=False, reply_token=None):
            view = {"commentId": cid}
            if pinned:
                view["pinnedText"] = "Pinned"
            node = {"commentViewModel": {"commentViewModel": view}}
            if reply_token:
                node["replies"] = {"x": {"token": reply_token}}
            return {"commentThreadRenderer": node}

        response = {
            "frameworkUpdates": [payload("a", "first", "1.2K"), payload("b", "second", "3")],
            "onResponseReceivedEndpoints": [{"reloadContinuationItemsCommand": {"continuationItems": [
                thread("a", pinned=True, reply_token="R"),
                thread("b"),
                {"continuationItemRenderer": {"x": {"token": "NEXT"}}},
            ]}}],
        }
        comments, token = youtube.parse_comment_page(response)
        self.assertEqual(token, "NEXT")
        self.assertEqual([c["likes"] for c in comments], [1200, 3])
        self.assertEqual((comments[0]["pinned"], comments[0]["reply_token"]), (True, "R"))
        self.assertTrue(comments[1]["by_creator"])


class FilterTest(unittest.TestCase):
    def comment(self, text, likes=0, **extra):
        base = {"text": text, "likes": likes, "replies": 0, "by_creator": False, "pinned": False}
        base.update(extra)
        return base

    def options(self, **changes):
        base = dict(grep=None, exclude=None, min_likes=0, creator=False, timestamps=False,
                    questions=False, order="youtube")
        base.update(changes)
        return Namespace(**base)

    def test_comment_filters(self):
        comments = [
            self.comment("broken at 2:30?", 5),
            self.comment("great", 50),
            self.comment("thanks", 1, thread=[self.comment("it is outdated", by_creator=True)]),
        ]

        def texts(**changes):
            return [c["text"] for c in waw.filter_comments(comments, self.options(**changes))]

        self.assertEqual(texts(grep="outdated|broken"), ["broken at 2:30?", "thanks"])
        self.assertEqual(texts(min_likes=5, order="likes"), ["great", "broken at 2:30?"])
        self.assertEqual(texts(timestamps=True, questions=True), ["broken at 2:30?"])
        self.assertEqual(texts(creator=True), ["thanks"])
        self.assertEqual(texts(exclude="great|thanks"), ["broken at 2:30?"])

    def test_invalid_regex_is_literal(self):
        self.assertTrue(waw.matcher("c++(").search("I love C++( ok"))

    def test_transcript_search_keeps_context(self):
        segments = [(0, 1, "a"), (10, 1, "needle"), (20, 1, "b"), (60, 1, "c")]
        self.assertEqual([s[2] for s in waw.search_segments(segments, "needle", 10)], ["a", "needle", "b"])

    def test_video_filters(self):
        videos = [
            {"title": "short", "duration": "0:45", "details": ["Chan", "2M views"]},
            {"title": "deep dive", "duration": "25:00", "details": ["12,000 views"]},
        ]
        options = Namespace(grep=None, exclude=None, min_length="5:00", max_length=None,
                            min_views=1000, order="views")
        self.assertEqual([v["title"] for v in waw.filter_videos(videos, options)], ["deep dive"])


class OutputTest(unittest.TestCase):
    def test_transcript_formats(self):
        segments = [(0.0, 2.0, "one"), (10.0, 2.0, "two"), (45.0, 1.5, "three")]
        self.assertEqual(waw.transcript_text(segments), "[0:00] one two\n[0:45] three\n")
        self.assertIn("00:00:45,000 --> 00:00:46,500\nthree", waw.transcript_srt(segments))

    def test_signals(self):
        video = {"id": "x", "views": 1000, "likes": 90, "published": "2026-01-01", "channel": "C",
                 "subscribers": None, "duration": 100}
        community = {"dislikes": 10, "segments": [(0, 25, "sponsor")], "better_title": None}
        text = "\n".join(waw.signals(video, community, [], today=date(2026, 1, 11)))
        self.assertIn("90% of votes are likes", text)
        self.assertIn("10 days ago, 100 views/day", text)
        self.assertIn("25% of the video", text)


class ReportTest(unittest.TestCase):
    DATA = {"id": "dQw4w9WgXcQ", "title": '<script>alert(1)</script> "x"', "channel": "C", "duration": 100.0,
            "views": 10, "likes": 1, "published": "2026-01-01", "chapters": [[0, "a"], [50, "<b>"]],
            "heatmap": [[0, 50, 1.0], [50, 50, 0.5]], "segments": [[10, 20, "sponsor"]],
            "sheets": [{"file": "../../secret.jpg", "start": 0, "end": 10}], "gaps": []}

    def verdict(self, **changes):
        raw = {"verdict": "skim", "score": 6, "summary": "ok <img src=x>",
               "watch": [{"from": "0:10", "to": "9:00", "note": '"><script>'}]}
        raw.update(changes)
        return report.check_verdict(raw, 100.0)

    def test_times_are_normalised_and_clamped(self):
        self.assertEqual(self.verdict()["watch"][0][:2], (10.0, 100.0))
        self.assertEqual(self.verdict()["verdict"], "SKIM")

    def test_bad_verdicts_are_explained(self):
        for changes in ({"verdict": "maybe"}, {"score": 11}, {"score": True}, {"summary": " "},
                        {"watch": [{"from": "1:00"}]}, {"skip": [{"from": "5:00", "to": "6:00"}]},
                        {"reasons": "one"}):
            with self.assertRaises(report.ReportError, msg=changes):
                self.verdict(**changes)

    def test_untrusted_text_is_escaped(self):
        page = report.page_html(self.DATA, self.verdict(), ".")
        self.assertNotIn("<script", page)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("default-src 'none'", page)
        self.assertNotIn("secret", page)

    def test_timeline_is_valid_svg_with_and_without_replay_data(self):
        for heatmap in (self.DATA["heatmap"], []):
            svg = report.timeline_svg(dict(self.DATA, heatmap=heatmap), self.verdict())
            youtube.ET.fromstring(svg)
            self.assertEqual("most replayed" in svg, bool(heatmap))
            self.assertIn("https://youtu.be/dQw4w9WgXcQ?t=10", svg)


class ReleaseTest(unittest.TestCase):
    def test_shorts_are_listed(self):
        page = {"shortsLockupViewModel": {
            "onTap": {"x": {"videoId": "dQw4w9WgXcQ"}},
            "overlayMetadata": {"primaryText": {"content": "hack"}, "secondaryText": {"content": "7M views"}}}}
        self.assertEqual(youtube.parse_listing(page, 5),
                         [{"id": "dQw4w9WgXcQ", "title": "hack", "duration": "Short", "details": ["7M views"]}])

    def test_description_links_and_disclosures(self):
        text = "Buy at https://a.example/x. Use code SAVE\nSponsored by Acme\nhttps://a.example/x\nhello"
        self.assertEqual(youtube.description_links(text), ["https://a.example/x"])
        self.assertEqual(youtube.disclosures(text), ["Buy at https://a.example/x. Use code SAVE", "Sponsored by Acme"])

    def test_redirects_stay_on_allowed_hosts(self):
        handler = youtube._SafeRedirects()
        with self.assertRaises(youtube.YouTubeError):
            handler.redirect_request(None, None, 302, "", {}, "https://www.google.com/sorry/index")

    def test_sampling_covers_start_and_end(self):
        segments = [(float(t), 1.0, str(t)) for t in range(0, 3601, 10)]
        starts = [s[0] for s in waw.sample_segments(segments, 3)]
        self.assertEqual((min(starts), max(starts)), (0.0, 3600.0))
        self.assertEqual(len(starts), 29)  # 10 + 9 + 10: the middle window starts between two lines
        self.assertEqual(waw.sample_segments([], 3), [])
        self.assertEqual(len(waw.sample_segments(segments, 1)), 10)

    def test_file_names_read_as_times(self):
        self.assertEqual(waw.stamp(920), "15m20s")
        self.assertEqual(waw.stamp(3723), "1h02m03s")

    def test_sheets_come_from_inside_the_video(self):
        self.assertEqual(waw.spread(list(range(46)), 4), [5, 17, 28, 40])
        self.assertEqual(waw.spread([1, 2], 6), [1, 2])

    def test_comment_search_drops_unrelated_replies(self):
        thread = [{"text": "lol", "likes": 0}, {"text": "this is outdated", "likes": 0}]
        parent = {"text": "1984 memories", "likes": 1, "replies": 2, "thread": thread}
        options = FilterTest().options(grep="outdated")
        kept = waw.filter_comments([parent], options)
        self.assertEqual([c["text"] for c in kept[0]["thread"]], ["this is outdated"])
        self.assertEqual(len(parent["thread"]), 2)

    def test_heads_up_is_shown_and_escaped(self):
        verdict = report.check_verdict(
            {"verdict": "watch", "score": 8, "summary": "s", "heads_up": ["use <main>"]}, 100.0)
        page = report.page_html(ReportTest.DATA, verdict, ".")
        self.assertIn("Before you follow along", page)
        self.assertIn("use &lt;main&gt;", page)

    def test_watch_time_counts_overlaps_once(self):
        verdict = {"watch": [(0, 60, ""), (30, 90, ""), (40, 50, ""), (120, 130, "")]}
        self.assertEqual(report.watch_seconds(verdict), 100)
        self.assertEqual(report.time_line({"duration": 200}, verdict),
                         "Worth your time: 1:40 of 3:20 (saves 1:40)")

    def test_compare_ranks_by_score(self):
        def entry(title, score):
            data = dict(ReportTest.DATA, title=title)
            return data, report.check_verdict({"verdict": "skim", "score": score, "summary": "s"}, 100.0)

        page = report.compare_html([entry("worse", 3), entry("better<i>", 8)])
        self.assertLess(page.index("better&lt;i&gt;"), page.index("worse"))
        self.assertNotIn("<script", page)


class SkillFileTest(unittest.TestCase):
    def test_frontmatter_follows_the_spec(self):
        folder = Path(__file__).resolve().parents[1] / "skills" / "worth-a-watch"
        head = (folder / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
        fields = dict(line.split(": ", 1) for line in head.strip().splitlines() if ": " in line)
        self.assertEqual(fields["name"], folder.name)
        self.assertLessEqual(len(fields["description"]), 1024)
        self.assertLessEqual(len(fields["compatibility"]), 500)
        self.assertNotIn(": ", fields["description"])  # would break YAML


if __name__ == "__main__":
    unittest.main()
