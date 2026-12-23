# -*- coding: utf-8 -*-
"""Parsers, filters and signing of the overseas node (no network)."""
import hashlib
import hmac
import json
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

import collect

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Blog</title>
<item><title>Meta &amp; more: &lt;b&gt;new models&lt;/b&gt;</title><link>https://ai.meta.com/blog/xyz/</link><pubDate>Mon, 22 Dec 2026 10:00:00 GMT</pubDate>
<description><![CDATA[<p>First para</p><p>Second</p>]]></description><dc:creator xmlns:dc="http://purl.org/dc/elements/1.1/">Meta AI</dc:creator></item>
<item><title></title><link>https://ai.meta.com/blog/empty/</link></item></channel></rss>"""
ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Videos</title>
<entry><title>Introducing Gemini Live</title><link rel="alternate" href="https://www.youtube.com/watch?v=abc"/><link rel="self" href="https://x/self"/>
<published>2026-12-23T08:00:00.000-08:00</published><author><name>Google DeepMind</name></author><summary>Live conversation</summary></entry></feed>"""
REDDIT = json.dumps({"data": {"children": [
    {"kind": "t3", "data": {"title": "New open weights model beats GPT", "url": "https://blog.example/new-model", "permalink": "/r/LocalLLaMA/comments/abc/new_open/", "created_utc": 1798000000,
                            "score": 240, "num_comments": 31, "author": "u1", "selftext": "", "link_flair_text": "Release"}},
    {"kind": "t3", "data": {"title": "My self post about agents", "url": "https://www.reddit.com/r/LocalLLaMA/comments/def/my_self/", "permalink": "/r/LocalLLaMA/comments/def/my_self/",
                            "created_utc": 1798000100, "score": 3, "num_comments": 0, "author": "u2", "selftext": "Long text", "is_self": True}},
    {"kind": "t3", "data": {"title": "Stickied rules", "url": "https://www.reddit.com/r/LocalLLaMA/", "permalink": "/r/x", "created_utc": 1, "score": 5, "stickied:": False, "stickied": True}}]}}).encode()
HF = json.dumps([{"paper": {"id": "2612.12345", "title": "Scaling test-time compute", "summary": "We study  how\ncompute scales.", "upvotes": 42, "publishedAt": "2026-12-23T00:00:00.000Z",
                           "authors": [{"name": "A"}, {"name": "B"}, {"name": "C"}, {"name": "D"}]}, "num_comments": 7, "trending": ["Test Time"]},
                 {"paper": {"id": "2612.00001", "title": "Low", "summary": "", "upvotes": 2, "authors": []}}]).encode()
HTML = b"""<html><head><title>Models &amp; pricing</title><script>var skip = "script text here";</script></head><body>
<nav><a href="/">Home</a></nav><h2>Latest</h2><p>This paragraph is long enough to be compared and relayed.</p>
<a href="/news/alpha">Alpha model announced today</a> <a href="/docs/other">Docs</a> <a href="https://x.test/news/beta">Beta release notes</a> <a href="/news/short">Go</a></body></html>"""


class FeedTests(unittest.TestCase):
    def test_rss_and_atom(self):
        items = collect.parse_feed(RSS)
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["title"], items[0]["url"], items[0]["author"]), ("Meta & more: new models", "https://ai.meta.com/blog/xyz/", "Meta AI"))
        self.assertEqual((items[0]["published_at"], items[0]["snippet"]), ("2026-12-22T10:00:00Z", "First para\nSecond"))
        items = collect.parse_feed(ATOM)
        self.assertEqual((items[0]["url"], items[0]["title"], items[0]["published_at"], items[0]["author"]), ("https://www.youtube.com/watch?v=abc", "Introducing Gemini Live", "2026-12-23T16:00:00Z", "Google DeepMind"))

    def test_time_formats(self):
        for value, expected in (("1766100000", "2025-12-18T23:20:00Z"), ("2026-12-22T18:30:00Z", "2026-12-22T18:30:00Z"), ("2026-12-22 18:30:00", "2026-12-22T18:30:00Z")):
            self.assertEqual(collect.parse_time(value), expected, value)
        self.assertIsNone(collect.parse_time("not a date"))
        self.assertIsNone(collect.parse_time(None))


class RedditAndPapersTests(unittest.TestCase):
    def test_outward_links_keep_the_article_url_and_low_scores_are_filtered(self):
        items = collect.parse_reddit(REDDIT)
        self.assertEqual([i["url"] for i in items], ["https://blog.example/new-model", "https://www.reddit.com/r/LocalLLaMA/comments/def/my_self/"])
        self.assertEqual((items[0]["score"], items[0]["comments"], items[0]["flair"], items[0]["discussion"]), (240, 31, "Release", "https://www.reddit.com/r/LocalLLaMA/comments/abc/new_open/"))
        source = {"id": "r", "type": "reddit", "url": "https://www.reddit.com/r/x/top.json", "min_score": 20}
        kept = collect.apply_filters(source, items)
        self.assertEqual([i["title"] for i in kept], ["New open weights model beats GPT"])

    def test_reddit_falls_back_to_rss_when_the_json_is_refused(self):
        source = {"id": "r", "type": "reddit", "url": "https://www.reddit.com/r/LocalLLaMA/top.json?t=day&limit=60"}
        answers = {"https://www.reddit.com/r/LocalLLaMA/top/.rss?t=day": (429, b"slow down"), "https://old.reddit.com/r/LocalLLaMA/top/.rss?t=day": (200, RSS)}
        with mock.patch.object(collect, "http", lambda url, **kw: answers.get(url, (403, b"blocked"))):
            with mock.patch.object(collect.time, "sleep"):
                items = collect.fetch_source(source)
                self.assertEqual(items[0]["url"], "https://ai.meta.com/blog/xyz/")
                self.assertEqual(items[0]["score"], 0)                        # RSS carries no score
                source["url"] = "https://www.reddit.com/r/none/top.json"
                with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                    collect.fetch_source(source)

    def test_a_channel_handle_resolves_to_the_video_feed(self):
        page = b'<link rel="canonical" href="https://www.youtube.com/channel/UCbfYPyKQkL3_zq0kzBKHzCg"><script>{"channelId":"UCbfYPyKQkL3_zq0kzBKHzCg"}</script>'
        calls = []
        def fake_http(url, **kwargs):
            calls.append((url, kwargs.get("browser", False)))
            return (200, page) if "youtube.com/@" in url else (200, ATOM)
        with mock.patch.object(collect, "http", fake_http):
            found = collect.fetch_source({"id": "yt", "type": "youtube", "url": "https://www.youtube.com/@TwoMinutePapers"})
        self.assertEqual(calls[0], ("https://www.youtube.com/@TwoMinutePapers", True))
        self.assertEqual(calls[1][0], "https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyKQkL3_zq0kzBKHzCg")
        self.assertEqual(found[0]["title"], "Introducing Gemini Live")
        with mock.patch.object(collect, "http", lambda url, **kw: (200, b"<html>no id here</html>")):
            with self.assertRaisesRegex(RuntimeError, "no channel id"):
                collect.fetch_source({"id": "yt", "type": "youtube", "url": "https://www.youtube.com/@nobody"})

    def test_broken_feeds_are_repaired_before_parsing(self):
        broken = b'<?xml version="1.0"?><rss><channel><item><title>Research &amp; engineering: Q&amp;A &lt;b&gt;news&lt;/b&gt;</title><link>https://meta.test/a</link>' \
                 b'<description>five < 6 and a \x01 control char</description></item></channel></rss>'
        with self.assertRaises(ET.ParseError):
            ET.fromstring(broken)
        items = collect.parse_feed(broken)
        self.assertEqual((items[0]["title"], items[0]["url"]), ("Research & engineering: Q&A news", "https://meta.test/a"))

    def test_hf_papers(self):
        items = collect.parse_hf_papers(HF)
        self.assertEqual(len(items), 2)
        self.assertEqual((items[0]["url"], items[0]["author"], items[0]["score"], items[0]["snippet"]), ("https://huggingface.co/papers/2612.12345", "A, B, C et al.", 42, "We study how compute scales."))


class PageAndLinkTests(unittest.TestCase):
    def test_page_is_relayed_with_text_and_links(self):
        title, lines, links = collect.parse_page(HTML, "https://docs.test/en/models")
        self.assertEqual(title, "Models & pricing")
        self.assertNotIn("script text here", "".join(lines))
        self.assertIn("This paragraph is long enough to be compared and relayed.", lines)
        self.assertIn(("https://docs.test/news/alpha", "Alpha model announced today"), links)
        found = collect.parse_links(HTML, "https://x.test/news", "/news/")
        self.assertEqual([(i["url"], i["title"]) for i in found], [("https://x.test/news/alpha", "Alpha model announced today"), ("https://x.test/news/beta", "Beta release notes")])

    def test_pages_become_page_items_regardless_of_age(self):
        source = {"id": "anthropic_models", "name": "Docs", "type": "page", "url": "https://docs.test/en/models", "mode": "text", "tier": 1}
        with mock.patch.object(collect, "http", lambda url, **kw: (200, HTML)):
            found = collect.fetch_source(source)
        self.assertEqual(collect.apply_filters(dict(source, max_age_hours=1), found), found)
        item = collect.make_items(source, found)[0]
        self.assertEqual((item["source"], item["url"], item["title"]), ("anthropic_models", "https://docs.test/en/models", "Models & pricing"))
        self.assertEqual((item["extra"]["kind"], item["extra"]["mode"], item["extra"]["include"]), ("page", "text", None))
        self.assertTrue(item["extra"]["text"])
        self.assertEqual(item["extra"]["links"][0], ["https://docs.test/", "Home"])


class CollectAndPushTests(unittest.TestCase):
    def test_health_and_signature(self):
        config = {"sources": [{"id": "ok_feed", "name": "OK", "type": "feed", "url": "https://a.test/rss", "tier": 3, "max_age_hours": 0},
                              {"id": "down", "name": "Down", "type": "feed", "url": "https://b.test/rss", "tier": 1}],
                  "search": {"queries": ["q"], "source_id": "bing_global", "name": "Bing global", "at_utc_hours": [2]}}

        def fake_http(url, **kwargs):
            if "format=rss" in url:
                return 200, RSS
            return (200, RSS) if "a.test" in url else (503, b"down")
        with mock.patch.object(collect, "http", fake_http):
            no_search = collect.collect(config, now_hour=3)
            with_search = collect.collect(config, now_hour=2)
        self.assertEqual([h["id"] for h in no_search["health"]], ["ok_feed", "down"])
        self.assertEqual((no_search["health"][0]["ok"], no_search["health"][0]["count"], no_search["health"][0]["name"]), (True, 1, "OK"))
        self.assertEqual((no_search["health"][1]["ok"], no_search["health"][1]["error"]), (False, "RuntimeError: HTTP 503 from b.test"))
        self.assertEqual(len(no_search["items"]), 1)
        self.assertEqual(len(with_search["items"]), 2)                  # plus the search results, tagged with the query
        self.assertEqual((with_search["items"][1]["extra"]["query"], with_search["items"][1]["extra"]["engine"]), ("q", "bing-global"))
        self.assertIn("| down | FAILED |", collect.summary_markdown(no_search))

        body = json.dumps(no_search, ensure_ascii=False).encode("utf-8")
        timestamp = "1798042554"
        signature = collect.sign("secret", timestamp, body)
        self.assertEqual(signature, hmac.new(b"secret", b"1798042554." + body, hashlib.sha256).hexdigest())   # what the server's verify_ingest computes
        with mock.patch("urllib.request.urlopen", side_effect=OSError("unreachable")):
            with mock.patch.object(collect.time, "sleep"):
                with self.assertRaisesRegex(RuntimeError, "drop-box rejected"):
                    collect.push("http://server/ui/ingest/overseas", "secret", no_search, attempts=2)


if __name__ == "__main__":
    unittest.main()
