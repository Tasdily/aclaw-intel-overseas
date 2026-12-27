# -*- coding: utf-8 -*-
"""Parsers, filters and signing of the overseas node (no network)."""
import hashlib
import hmac
import json
import os
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from unittest import mock

import collect

NOW = datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc).timestamp()   # the sample feeds are dated 2026-12-20..23


class _PinnedNow(unittest.TestCase):
    """With the clock pinned the sample feeds stay within the age filter (72 h) for good, whatever day the suite runs on."""

    def setUp(self):
        patcher = mock.patch.object(collect, "now_ts", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)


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


class FeedTests(_PinnedNow):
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


class RedditAndPapersTests(_PinnedNow):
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
                self.assertIsNone(items[0]["score"])                        # RSS carries no score, so the score filter steps aside
                self.assertEqual(collect.apply_filters({"min_score": 25}, items), items)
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

    def test_an_error_status_reports_what_the_page_says(self):
        page = (b"<html><head><title>Error</title><style>html, body { color: #333; font-family: 'Tahoma' }</style>"
                b"<script>window.x = 1 < 2;</script></head><body><h1>Bad request</h1><p>This feed moved to\n /blog/feed.xml</p></body></html>")
        self.assertEqual(collect.page_text(page), "Error Bad request This feed moved to /blog/feed.xml")
        self.assertEqual(collect.page_text(b""), "")
        with mock.patch.object(collect, "http", lambda url, **kw: (400, page)):
            with self.assertRaisesRegex(RuntimeError, r"HTTP 400 from b\.test: Error Bad request This feed moved to /blog/feed\.xml"):
                collect.fetch_source({"id": "meta", "type": "feed", "url": "https://b.test/rss"})
        with mock.patch.object(collect, "http", lambda url, **kw: (403, b"")):
            with self.assertRaisesRegex(RuntimeError, "HTTP 403 from b\.test$"):
                collect.fetch_source({"id": "meta", "type": "feed", "url": "https://b.test/rss"})

    def test_broken_feeds_are_repaired_before_parsing(self):
        broken = b'<?xml version="1.0"?><rss><channel><item><title>Research &amp; engineering: Q&amp;A &lt;b&gt;news&lt;/b&gt;</title><link>https://meta.test/a</link>' \
                 b'<description>five < 6 and a \x01 control char</description></item></channel></rss>'
        with self.assertRaises(ET.ParseError):
            ET.fromstring(broken)
        items = collect.parse_feed(broken)
        self.assertEqual((items[0]["title"], items[0]["url"]), ("Research & engineering: Q&A news", "https://meta.test/a"))

    def test_substack_archive_and_feeds_no_parser_accepts(self):
        posts = [{"title": "Import AI #400", "canonical_url": "https://importai.substack.com/p/import-ai-400", "subtitle": "The most interesting <b>AI</b> news",
                  "post_date": "2026-12-21T10:00:00.000Z", "audience": "everyone", "bylines": [{"name": "Jack Clark"}]},
                 {"title": "Paid only", "canonical_url": "https://importai.substack.com/p/paid", "audience": "only_paid", "post_date": "2026-12-20T10:00:00.000Z"}]
        items = collect.parse_substack(json.dumps(posts).encode())
        self.assertEqual([(i["title"], i["author"], i["snippet"], i["published_at"]) for i in items],
                         [("Import AI #400", "Jack Clark", "The most interesting AI news", "2026-12-21T10:00:00Z")])   # paid-only posts stay out
        ugly = (b'<rss xmlns:media="http://search.yahoo.com/mrss/"><channel><item><title>Meta &amp; more</title><foo:bar x="<">oops</foo:bar>'
                b'<link>https://ai.meta.com/blog/one/</link><pubDate>Tue, 22 Dec 2026 09:00:00 GMT</pubDate><media:content url="x" />'
                b'<description>First look</description></item></channel></rss>')
        with self.assertRaises(ET.ParseError):
            ET.fromstring(ugly)
        items = collect.parse_feed(ugly)
        self.assertEqual([(i["title"], i["url"], i["snippet"], i["published_at"]) for i in items],
                         [("Meta & more", "https://ai.meta.com/blog/one/", "First look", "2026-12-22T09:00:00Z")])
        with self.assertRaisesRegex(ValueError, "none could be parsed"):          # reported in health instead of "ok, 0 items"
            collect.parse_feed(b'<rss><channel><item><link>https://x/1</link><x:title>unbound prefix, no plain title</x:title></item></channel></rss>')

    def test_titled_noise_and_shorts_are_dropped(self):
        source = {"id": "yt", "exclude": "How to with Lyria", "max_age_hours": 0}
        items = [{"url": "https://www.youtube.com/watch?v=1", "title": "Swap genres | How to with Lyria 4"},
                 {"url": "https://www.youtube.com/shorts/abc", "title": "What UFC Fans Missed"},
                 {"url": "https://www.youtube.com/watch?v=2", "title": "Proving quantum memory with Gemini 4"}]
        self.assertEqual([i["title"] for i in collect.apply_filters(source, items)], ["Proving quantum memory with Gemini 4"])

    def test_reddit_uses_the_app_token_when_it_has_one(self):
        source = {"id": "r", "type": "reddit", "url": "https://www.reddit.com/r/LocalLLaMA/top.json?t=day&limit=60"}
        calls = []

        def fake_http(url, **kwargs):
            calls.append((url, kwargs.get("headers")))
            return (200, REDDIT) if url == source["url"] else (403, b"blocked")
        collect._REDDIT_TOKEN[:] = ["tok"]
        try:
            with mock.patch.object(collect, "http", fake_http):
                items = collect.fetch_source(source)
        finally:
            collect._REDDIT_TOKEN.clear()
        self.assertEqual(calls, [(source["url"], {"Authorization": "bearer tok"})])
        self.assertEqual((items[0]["score"], items[0]["comments"]), (240, 31))

    def test_hf_papers(self):
        items = collect.parse_hf_papers(HF)
        self.assertEqual(len(items), 2)
        self.assertEqual((items[0]["url"], items[0]["author"], items[0]["score"], items[0]["snippet"]), ("https://huggingface.co/papers/2612.12345", "A, B, C et al.", 42, "We study how compute scales."))


class PageAndLinkTests(_PinnedNow):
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


class CollectAndPushTests(_PinnedNow):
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
        self.assertEqual([h["id"] for h in no_search["health"]], ["ok_feed", "down", "bing_global"])    # outside its hour the search is named, not run
        skipped = no_search["health"][2]
        self.assertEqual((skipped["ok"], skipped["count"], "not its hour" in skipped["skipped"]), (True, 0, True))
        self.assertEqual([h["id"] for h in with_search["health"]], ["ok_feed", "down", "bing_global"])
        self.assertIn("| bing_global | skipped |", collect.summary_markdown(no_search))
        self.assertEqual((no_search["health"][0]["ok"], no_search["health"][0]["count"], no_search["health"][0]["name"]), (True, 1, "OK"))
        self.assertEqual((no_search["health"][1]["ok"], no_search["health"][1]["error"]), (False, "RuntimeError: HTTP 503 from b.test: down"))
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



class AgentReachTests(_PinnedNow):
    ANSWER = {"ok": True, "backend": "bili-cli", "items": [
        {"title": "GPT-6.3 发布解读", "url": "https://www.bilibili.com/video/BV1", "author": "u", "published_at": "", "text": " first\n para ", "raw": {"x": 1}},
        {"title": "No url", "url": None},
        {"title": "ab", "url": "https://www.bilibili.com/video/BV3"},
        {"title": "GPT-6.3 发布解读", "url": "https://www.bilibili.com/video/BV1"},
        {"title": "A V2EX thread", "url": "https://www.v2ex.com/t/1", "author": "v", "published_at": "2026-12-23T05:42:51Z", "text": "body"}]}

    def test_items_come_from_the_json_answer_and_search_results_arrive_undated(self):
        with mock.patch.object(collect, "reach", return_value=self.ANSWER) as call:
            found = collect.fetch_agent_reach({"id": "s", "channel": "bilibili", "action": "search", "queries": ["大模型"]})
        call.assert_called_once_with("bilibili", "search", "大模型")
        self.assertEqual([(f["url"], f["published_at"], f["engine"], f["query"]) for f in found],
                         [("https://www.bilibili.com/video/BV1", None, "agent-reach/bili-cli", "大模型"), ("https://www.v2ex.com/t/1", "2026-12-23T05:42:51Z", "agent-reach/bili-cli", "大模型")])
        self.assertEqual(found[0]["snippet"], "first para")                         # the raw field never travels
        self.assertNotIn("raw", found[0])

    def test_one_call_per_query_and_a_refusal_names_the_channel(self):
        with mock.patch.object(collect, "reach", return_value={"ok": True, "items": []}) as call, mock.patch.object(collect.time, "sleep"):
            collect.fetch_agent_reach({"id": "v", "channel": "v2ex", "queries": []})
            self.assertEqual(call.call_args_list, [mock.call("v2ex", "search")])     # no action given: search
            collect.fetch_agent_reach({"id": "v", "channel": "v2ex", "action": "hot"})
            self.assertEqual(call.call_args_list[-1], mock.call("v2ex", "hot"))
        refused = {"ok": False, "error": {"code": "UPSTREAM_BROKEN", "message": "the Agent Reach browser did not open"},
                   "meta": {"attempts": [{"backend": "opencli", "result": "UPSTREAM_BROKEN"}]}}
        with mock.patch.object(collect, "reach", return_value=refused):
            with self.assertRaises(RuntimeError) as caught:
                collect.fetch_agent_reach({"id": "r", "channel": "twitter", "action": "search", "queries": ["LLM"]})
        self.assertEqual(str(caught.exception), "agent-reach twitter search LLM: the Agent Reach browser did not open")

    def test_the_tool_output_is_parsed_and_a_missing_tool_is_named(self):
        with mock.patch.object(collect.subprocess, "run", return_value=mock.Mock(stdout="noise\n{\"ok\": true, \"items\": []}\n", stderr="")) as run:
            self.assertEqual(collect.reach("youtube", "search", "LLM"), {"ok": True, "items": []})
            run.assert_called_once_with(["agent-reach", "youtube", "search", "LLM"], capture_output=True, text=True, encoding="utf-8", timeout=120)
        with mock.patch.object(collect.subprocess, "run", return_value=mock.Mock(stdout="", stderr="usage: ...")):
            with self.assertRaisesRegex(RuntimeError, "printed no JSON: usage"):
                collect.reach("v2ex", "hot")
        with mock.patch.object(collect.subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(RuntimeError, "not installed on this node"):
                collect.reach("v2ex", "hot")
        with mock.patch.object(collect.subprocess, "run", side_effect=collect.subprocess.TimeoutExpired("agent-reach", 120)):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                collect.reach("v2ex", "hot")

    def test_filters_and_the_batch_shape(self):
        source = {"id": "bilibili_search", "name": "B 站", "type": "agent_reach", "channel": "bilibili", "url": "https://search.bilibili.com/", "tier": 4,
                  "queries": ["大模型"], "limit": 1, "keywords": ["模型"], "exclude": "教程|训练营"}
        items = [{"url": "https://www.bilibili.com/video/BV1", "title": "大模型发布解读", "text": "", "query": "大模型", "engine": "agent-reach/bili-cli"},
                 {"url": "https://www.bilibili.com/video/BV2", "title": "大模型训练营", "text": "", "query": "大模型"},
                 {"url": "https://www.bilibili.com/video/BV3", "title": "周末去哪玩", "text": "", "query": "大模型"}]
        kept = collect.apply_filters(source, items)
        self.assertEqual([i["url"] for i in kept], ["https://www.bilibili.com/video/BV1"])
        batch = collect.make_items(source, kept)[0]
        self.assertEqual((batch["source"], batch["source_url"], batch["tier"], batch["extra"]),
                         ("bilibili_search", "https://search.bilibili.com/", 4, {"kind": "agent_reach", "query": "大模型", "engine": "agent-reach/bili-cli"}))

    def test_a_failing_agent_reach_source_only_fails_its_own_row(self):
        config = {"sources": [
            {"id": "v2ex_hot", "name": "V2EX", "type": "agent_reach", "channel": "v2ex", "action": "hot", "url": "https://www.v2ex.com/", "tier": 4},
            {"id": "ok_feed", "name": "Feed", "type": "feed", "url": "https://x.test/feed", "tier": 1}]}
        with mock.patch.object(collect, "reach", side_effect=RuntimeError("agent-reach is not installed on this node")), mock.patch.object(collect, "http", return_value=(200, RSS)):
            result = collect.collect(config, now_hour=0)                                  # the real dispatch: the tool is missing, the feed is served
        self.assertEqual([h["id"] for h in result["health"]], ["v2ex_hot", "ok_feed"])
        self.assertEqual((result["health"][0]["ok"], result["health"][0]["error"]), (False, "RuntimeError: agent-reach is not installed on this node"))
        self.assertEqual((result["health"][1]["ok"], len(result["items"])), (True, 1))

    def test_the_three_sources_are_declared_with_filters(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sources.json"), encoding="utf-8") as handle:
            sources = {s["id"]: s for s in json.load(handle)["sources"]}
        for name, channel in (("bilibili_search", "bilibili"), ("youtube_search", "youtube"), ("v2ex_hot", "v2ex")):
            self.assertEqual((sources[name]["type"], sources[name]["channel"], sources[name]["tier"]), ("agent_reach", channel, 4))
            self.assertTrue(sources[name]["keywords"])
            self.assertLessEqual(sources[name]["limit"], 6)
        self.assertEqual(sources["v2ex_hot"]["action"], "hot")
        self.assertTrue(all(sources[name].get("queries") and sources[name].get("exclude") for name in ("bilibili_search", "youtube_search")))

if __name__ == "__main__":
    unittest.main()
