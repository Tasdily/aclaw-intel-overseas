#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Overseas collector node for the aClaw tech-intel platform.

Runs on GitHub Actions (outside the mainland firewall), fetches the sources the server cannot reach, and posts
one signed batch to the dashboard's drop-box:

    POST <INGEST_URL>    X-Intel-Timestamp: <unix seconds>
                         X-Intel-Signature: hex(HMAC-SHA256(secret, "<timestamp>." + body))

Standard library only, so the workflow needs nothing but Python. A broken feed is reported in the batch
("health") and in the job summary; it never stops the other feeds.

    python collect.py [--dry-run] [--config sources.json]
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser

UA = "aclaw-intel-overseas/1.0 (tech-intel collector on GitHub Actions)"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/126.0.0.0 Safari/537.36")
NS = {"atom": "http://www.w3.org/2005/Atom", "dc": "http://purl.org/dc/elements/1.1/", "content": "http://purl.org/rss/1.0/modules/content/"}
MAX_BODY = 8_000_000


# ------------------------------------------------------------------ plumbing
def http(url: str, timeout: int = 25, accept: str = "*/*", browser: bool = False, headers: dict | None = None) -> tuple[int, bytes]:
    base = {"User-Agent": BROWSER_UA if browser else UA, "Accept": accept, "Accept-Language": "en-US,en;q=0.9"}
    base.update(headers or {})
    request = urllib.request.Request(url, headers=base)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(MAX_BODY)
    except urllib.error.HTTPError as exc:                 # the body of an error page is still useful for the health line
        return exc.code, exc.read(200_000)


def clean_xml(body: bytes) -> bytes:
    """What broken feeds get wrong: control characters XML forbids, bare ampersands and a "<" that is not a tag."""
    text = body.decode("utf-8", "replace")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#[0-9]+|#x[0-9a-fA-F]+);)", "&amp;", text)
    text = re.sub(r"<(?![A-Za-z/!?])", "&lt;", text)
    return text.encode("utf-8")


def iso_utc(moment: datetime) -> str:
    if moment.tzinfo is None:                           # a timestamp without a zone is UTC on the runners; do not trust the local clock's zone
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value) -> str | None:
    """RFC 822, ISO 8601 or a unix timestamp -> ISO 8601 in UTC, else None."""
    from email.utils import parsedate_to_datetime

    if value in (None, ""):
        return None
    text = str(value).strip()
    if re.fullmatch(r"\d{9,13}(\.\d+)?", text):           # unix seconds (or milliseconds)
        return iso_utc(datetime.fromtimestamp(float(text) / (1000 if len(text.split(".")[0]) >= 13 else 1), timezone.utc))
    try:
        return iso_utc(parsedate_to_datetime(text))
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        return iso_utc(datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text))
    except ValueError:
        return None


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        elif tag in ("p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "blockquote"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def text_of(markup: str) -> str:
    """Visible text of an HTML fragment: tags dropped, entities resolved, whitespace collapsed."""
    if not markup:
        return ""
    if "<" not in markup:
        return re.sub(r"\s+", " ", unescape(markup)).strip()
    parser = _Text()
    try:
        parser.feed(markup)
        parser.close()
    except (ValueError, RecursionError):
        return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", markup))).strip()
    return re.sub(r"[ \t\r\f\v]+", " ", "".join(parser.parts)).strip()


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._text = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, re.sub(r"\s+", " ", " ".join(self._text)).strip()))
            self._href = None


def links_of(markup: str) -> list[tuple[str, str]]:
    parser = _Links()
    try:
        parser.feed(markup)
        parser.close()
    except (ValueError, RecursionError):
        return []
    return parser.links


# ------------------------------------------------------------------ parsers
def parse_feed(body: bytes) -> list[dict]:
    """RSS 2.0, RSS 1.0 or Atom -> items with url / title / snippet / author / published_at."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        text = clean_xml(body).decode("utf-8")
        try:
            root = ET.fromstring(text.encode("utf-8"))
        except ET.ParseError:
            items = parse_feed_lenient(text)
            if not items:
                if re.search(r"<(item|entry)\b", text):
                    raise ValueError("the feed has items but none could be parsed") from None   # shows up in health instead of "ok, 0 items"
                if re.search(r"<html\b", text, re.I):
                    raise ValueError("not a feed: an HTML page came back (blocked?)") from None
            return items
    items = []
    for node in root.iter("item"):
        summary = node.findtext("description") or node.findtext("content:encoded", namespaces=NS) or ""
        items.append({"url": (node.findtext("link") or "").strip(), "title": text_of(node.findtext("title") or ""),
                      "snippet": text_of(summary)[:700], "author": node.findtext("dc:creator", namespaces=NS) or node.findtext("author"),
                      "published_at": parse_time(node.findtext("pubDate"))})
    for entry in root.findall("atom:entry", NS):
        link = next((l.get("href") for l in entry.findall("atom:link", NS) if l.get("rel") in (None, "alternate")), "")
        body_text = entry.findtext("atom:content", default="", namespaces=NS) or entry.findtext("atom:summary", default="", namespaces=NS)
        items.append({"url": (link or "").strip(), "title": text_of(entry.findtext("atom:title", default="", namespaces=NS)),
                      "snippet": text_of(body_text)[:700], "author": entry.findtext("atom:author/atom:name", default=None, namespaces=NS),
                      "published_at": parse_time(entry.findtext("atom:published", default=None, namespaces=NS)
                                                 or entry.findtext("atom:updated", default=None, namespaces=NS))})
    return [item for item in items if item["url"] and item["title"]]


def parse_reddit(body: bytes, base: str = "https://www.reddit.com") -> list[dict]:
    """A listing endpoint: a post linking outward keeps the outward URL (so it merges with the article it points at)."""
    rows = json.loads(body)
    children = rows.get("data", {}).get("children", []) if isinstance(rows, dict) else []
    items = []
    for child in children:
        post = child.get("data") or {}
        if post.get("kind", "t3") != "t3" or post.get("stickied") or post.get("is_created_from_ads_ui"):
            continue
        permalink = urllib.parse.urljoin(base + "/", post.get("permalink") or "")
        outward = post.get("url") or ""
        if post.get("is_self") or not outward.startswith("http") or "reddit.com" in urllib.parse.urlsplit(outward).netloc:
            outward = permalink
        items.append({"url": outward, "title": text_of(post.get("title") or ""), "snippet": text_of(post.get("selftext") or "")[:700] or permalink,
                      "author": post.get("author"), "published_at": parse_time(post.get("created_utc")), "score": post.get("score") or 0,
                      "comments": post.get("num_comments") or 0, "flair": post.get("link_flair_text"), "discussion": permalink})
    return items


def parse_hf_papers(body: bytes) -> list[dict]:
    items = []
    for row in json.loads(body):
        paper = row.get("paper") or {}
        if not paper.get("id") or not paper.get("title"):
            continue
        authors = [a.get("name") for a in paper.get("authors") or [] if a.get("name")]
        items.append({"url": f"https://huggingface.co/papers/{paper['id']}", "title": text_of(paper["title"]),
                      "snippet": re.sub(r"\s+", " ", paper.get("summary") or "")[:700],
                      "author": ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""), "published_at": parse_time(paper.get("publishedAt")),
                      "score": paper.get("upvotes") or 0, "comments": row.get("num_comments") or 0, "flair": (row.get("trending") or [None])[0] if isinstance(row.get("trending"), list) else None})
    return items


LINK_NOISE = re.compile(r"^(?:read (?:post|more|article)|learn more|see all|view all|details)\s*[:：]?\s*", re.I)


def parse_links(body: bytes, base_url: str, include: str | None) -> list[dict]:
    """News-index pages: one item per link under the include pattern (title = the link text)."""
    pattern = re.compile(include) if include else None
    seen, items = set(), []
    for href, text in links_of(body.decode("utf-8", "replace")):
        url = urllib.parse.urljoin(base_url, href or "").split("#")[0]
        text = LINK_NOISE.sub("", text).strip()
        if not url.startswith("http") or url in seen or len(text) < 6 or (pattern and not pattern.search(url)):
            continue
        if not (re.search(r"[A-Za-z]{3}", text) or re.search(r"[\u4e00-\u9fff]{2}", text)) or re.fullmatch(r"[\d\W]+", text):
            continue                                        # counters, dates and icons are not headlines
        seen.add(url)
        items.append({"url": url, "title": text[:300], "snippet": "", "author": None, "published_at": None})
    return items


def parse_feed_lenient(text: str) -> list[dict]:
    """Feeds no XML parser accepts (undeclared namespaces, stray tags): pull the fields out with regular expressions."""
    items = []
    for block in re.findall(r"<item\b.*?</item>", text, re.S | re.I) or re.findall(r"<entry\b.*?</entry>", text, re.S | re.I):
        def field(name: str) -> str:
            found = re.search(rf"<{re.escape(name)}\b[^>]*>(.*?)</{re.escape(name)}>", block, re.S | re.I)
            return found.group(1) if found else ""
        link = field("link").strip()
        if not link:
            href = re.search(r"""<link\b[^>]*href=["']([^"']+)""", block)
            link = href.group(1) if href else ""
        title = text_of(field("title"))
        description = next((value for value in (field("description"), field("summary"), field("content:encoded"), field("content")) if value), "")
        if link and title:
            items.append({"url": link, "title": title, "snippet": text_of(description)[:700], "author": None,
                          "published_at": parse_time(field("pubDate") or field("published") or field("updated"))})
    return items


def parse_substack(body: bytes) -> list[dict]:
    """A publication's public archive (what its own page loads): free posts only, newest first."""
    posts = json.loads(body)
    items = []
    for post in posts if isinstance(posts, list) else []:
        if post.get("audience") not in (None, "everyone") or not post.get("canonical_url"):
            continue
        bylines = post.get("bylines") or [{}]
        items.append({"url": post["canonical_url"], "title": text_of(post.get("title") or ""), "snippet": text_of(post.get("subtitle") or "")[:700],
                      "author": bylines[0].get("name") if isinstance(bylines[0], dict) else None, "published_at": parse_time(post.get("post_date"))})
    return [item for item in items if item["title"]]


_REDDIT_TOKEN: list = []


def reddit_headers() -> dict:
    """Reddit only serves shared cloud IPs with an app token (REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET, a free "script" app)."""
    client_id, secret = os.environ.get("REDDIT_CLIENT_ID", ""), os.environ.get("REDDIT_CLIENT_SECRET", "")
    if not (client_id and secret) or _REDDIT_TOKEN:
        return {"Authorization": f"bearer {_REDDIT_TOKEN[0]}"} if _REDDIT_TOKEN else {}
    import base64
    request = urllib.request.Request("https://www.reddit.com/api/v1/access_token", data=b"grant_type=client_credentials",
                                     headers={"Authorization": "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode("ascii"), "User-Agent": UA})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            _REDDIT_TOKEN.append(json.loads(response.read().decode("utf-8")).get("access_token") or "")
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        _REDDIT_TOKEN.append("")
    return {"Authorization": f"bearer {_REDDIT_TOKEN[0]}"} if _REDDIT_TOKEN[0] else {}


def channel_feed(handle_url: str) -> str:
    """A channel page (by handle) -> the channel's video feed URL."""
    status, body = http(handle_url, browser=True)
    if status != 200:
        raise RuntimeError(f"HTTP {status} from www.youtube.com resolving {handle_url}")
    html = body.decode("utf-8", "replace")
    found = re.search(r'"channelId":"(UC[\w-]{22})"', html) or re.search(r"youtube\.com/channel/(UC[\w-]{22})", html)
    if not found:
        raise RuntimeError(f"no channel id on {handle_url}")
    return f"https://www.youtube.com/feeds/videos.xml?channel_id={found.group(1)}"


# ------------------------------------------------------------------ sources
def page_text(body: bytes) -> str:
    """The start of what an HTML page says, without its style sheet or scripts (for an error line)."""
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", body.decode("utf-8", "replace"), flags=re.S | re.I)
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())[:90]


def fetch_source(source: dict) -> list[dict]:
    kind = source.get("type", "feed")
    if kind == "agent_reach":                              # a CLI on the node answers instead of a URL
        return fetch_agent_reach(source)
    attempts = [source["url"]]
    if kind == "youtube":
        attempts = [channel_feed(source["url"])]
    if kind == "reddit":                                    # the listing API is the strictest about datacenter IPs: RSS first
        base = source["url"].split("/top")[0].rstrip("/")
        old = base.replace("://www.reddit.com", "://old.reddit.com")
        attempts = [f"{base}/top/.rss?t=day", f"{old}/top/.rss?t=day", source["url"], source["url"].replace("://www.reddit.com", "://old.reddit.com")]
    if kind == "substack":                                 # the RSS of a Substack publication turns datacenter IPs away; its archive API may not
        base = source["url"].rstrip("/").removesuffix("/feed")
        attempts = [f"{base}/api/v1/archive?sort=new&limit=10", f"{base}/feed"]
    last = "no attempt"
    accept = "application/json" if kind in ("hf_papers", "substack") else "*/*"
    headers = reddit_headers() if kind == "reddit" else {}
    if kind == "reddit" and headers:                       # with an app token the listing API is the better source (scores, comments)
        attempts = [source["url"], *attempts]
    for index, url in enumerate(attempts):
        if index:
            time.sleep(2)
        status, body = http(url, accept=accept, headers=headers)
        if status in (403, 429):                            # many sites turn an unknown agent away but serve a browser
            status, body = http(url, accept=accept, browser=True, headers=headers)
        if status != 200:
            last = f"HTTP {status} from {urllib.parse.urlsplit(url).netloc}"
            hint = page_text(body)                          # the error page often says why
            last += f": {hint}" if hint else ""
            continue
        try:
            if kind in ("feed", "youtube"):
                return parse_feed(body)
            if kind == "substack":
                return parse_substack(body) if "/api/" in url else parse_feed(body)
            if kind == "reddit":
                if ".json" in url:
                    return parse_reddit(body, base=urllib.parse.urlsplit(url).scheme + "://" + urllib.parse.urlsplit(url).netloc)
                return [dict(item, score=None) for item in parse_feed(body)]       # RSS carries no score: the score filter steps aside
            if kind == "hf_papers":
                return parse_hf_papers(body)
            if kind == "links":
                return parse_links(body, source["url"], source.get("include"))
            if kind == "page":                        # relayed to the server's page-change sentinel, which keeps the snapshots
                title, lines, links = parse_page(body, source["url"])
                return [{"url": source["url"], "title": title or source.get("name", source["id"]), "snippet": "", "author": None, "published_at": None,
                         "text": "\n".join(line for line in lines if len(line) >= 12)[:60_000], "links": [[url, text[:300]] for url, text in links[:2500]]}]
            raise ValueError(f"unknown source type {kind}")
        except (ValueError, KeyError, ET.ParseError) as exc:
            last = f"cannot parse ({type(exc).__name__}: {str(exc)[:80]})"
    raise RuntimeError(last)


# ------------------------------------------------------------------ Agent Reach (reads only, channels that need no login)
REACH = "agent-reach"


def reach(channel: str, *args: str, timeout: int = 120) -> dict:
    """One Agent Reach command and the JSON object it prints (one per call). The tool searches and reads; it never posts."""
    label = f"{REACH} {channel} {' '.join(args)[:40]}".rstrip()
    try:
        done = subprocess.run([REACH, channel, *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except FileNotFoundError:
        raise RuntimeError(f"{REACH} is not installed on this node") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{label} timed out") from None
    start = done.stdout.find("{")
    if start < 0:
        raise RuntimeError(f"{label} printed no JSON: {' '.join(done.stderr.split())[:120]}")
    return json.loads(done.stdout[start:])


def fetch_agent_reach(source: dict) -> list[dict]:
    """Channel + action from sources.json: bilibili / youtube `search` over `queries`, or v2ex `hot`.
    Bilibili and YouTube search results carry no publish date, so they arrive undated (first seen = now)."""
    channel, action = source["channel"], source.get("action", "search")
    found, seen = [], set()
    for query in source.get("queries") or [None]:
        answer = reach(channel, action, *([query] if query else []))
        if not answer.get("ok"):
            attempts = " / ".join(f"{step.get('backend')}: {step.get('result')}" for step in (answer.get("meta") or {}).get("attempts") or [])
            reason = (answer.get("error") or {}).get("message") or attempts or "no answer"
            raise RuntimeError(f"{REACH} {channel} {action}{(' ' + query) if query else ''}: {reason}"[:200])
        for raw in answer.get("items") or []:
            url, title = str(raw.get("url") or ""), " ".join(str(raw.get("title") or "").split())
            if not url.startswith("http") or len(title) < 4 or url in seen:
                continue
            seen.add(url)
            stamp = raw.get("published_at") or raw.get("published")
            found.append({"url": url, "title": title[:300], "snippet": " ".join(str(raw.get("text") or "").split())[:700], "author": raw.get("author"),
                          "published_at": parse_time(stamp) if stamp else None, "query": query, "engine": f"{REACH}/{answer.get('backend')}"})
        time.sleep(1)                                                   # one call after another, never in parallel
    return found


def parse_page(body: bytes, base_url: str) -> tuple[str, list[str], list[tuple[str, str]]]:
    """Title, visible text lines and absolute links of an HTML page."""
    html = body.decode("utf-8", "replace")
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    text_parser, link_parser = _Text(), _Links()
    for parser in (text_parser, link_parser):
        try:
            parser.feed(html)
            parser.close()
        except (ValueError, RecursionError):
            pass
    lines = [re.sub(r"[ \t\r\f\v\u00a0]+", " ", line).strip() for line in "".join(text_parser.parts).split("\n")]
    links, seen = [], set()
    for href, text in link_parser.links:
        url = urllib.parse.urljoin(base_url, href or "").split("#")[0]
        if url.startswith("http") and url not in seen:
            seen.add(url)
            links.append((url, text))
    return re.sub(r"\s+", " ", unescape(title.group(1))).strip()[:200] if title else "", [line for line in lines if line], links


def now_ts() -> float:
    """Seconds since the epoch. Tests pin it, so sample feeds dated December 2026 never grow too old for the age filter."""
    return time.time()


def apply_filters(source: dict, items: list[dict]) -> list[dict]:
    keywords = [str(k).lower() for k in source.get("keywords") or []]
    exclude = re.compile(source["exclude"], re.I) if source.get("exclude") else None
    max_age = float(source.get("max_age_hours") or 72) * 3600
    now = now_ts()
    kept = []
    for item in items:
        text = f"{item['title']} {item.get('snippet') or ''}".lower()
        if keywords and not any(k in text for k in keywords):
            continue
        score = item.get("score")
        if score is not None and int(score) < int(source.get("min_score") or 0):
            continue
        if "/shorts/" in item["url"] or (exclude and exclude.search(f"{item['title']} {item.get('snippet') or ''}")):
            continue                                                   # YouTube Shorts and titled noise are not intelligence
        stamp = item.get("published_at")
        if stamp and max_age:
            moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            if now - moment > max_age:
                continue
        kept.append(item)
    return kept


def make_items(source: dict, found: list[dict]) -> list[dict]:
    out = []
    for item in found[: int(source.get("limit") or 25)]:
        extra = {"kind": "feed" if source.get("type") == "youtube" else source.get("type", "feed")}
        for key in ("score", "comments", "flair", "discussion", "query", "engine"):
            if item.get(key) not in (None, ""):
                extra[key] = item[key]
        if extra["kind"] == "page":
            extra.update(mode=source.get("mode", "text"), include=source.get("include"), text=item.get("text", ""), links=item.get("links", []), title=item.get("title"))
        out.append({"source": source["id"], "source_name": source.get("name", source["id"]), "source_url": source["url"], "tier": int(source.get("tier") or 3),
                    "url": item["url"], "title": item["title"][:500], "snippet": (item.get("snippet") or "")[:700],
                    "author": item.get("author"), "published_at": item.get("published_at"), "extra": extra})
    return out


def collect(config: dict, now_hour: int | None = None) -> dict:
    items, health = [], []
    for source in config.get("sources", []):
        started = time.time()
        base = {"id": source["id"], "name": source.get("name", source["id"]), "url": source["url"], "tier": source.get("tier", 3), "type": source.get("type", "feed")}
        try:
            found = apply_filters(source, fetch_source(source))
            items.extend(make_items(source, found))
            health.append(dict(base, ok=True, count=len(found), seconds=round(time.time() - started, 1)))
        except Exception as exc:  # noqa: BLE001 - one broken feed must not stop the batch
            health.append(dict(base, ok=False, error=f"{type(exc).__name__}: {str(exc)[:160]}"[:200]))
    search = config.get("search") or {}
    hours = search.get("at_utc_hours") or [2]
    if search.get("queries") and (now_hour is None or now_hour in hours):
        for query in search["queries"]:
            source = {"id": search.get("source_id", "bing_global"), "name": search.get("name", "Bing（国际版）主动搜索"), "url": "", "tier": search.get("tier", 4),
                      "type": "feed", "limit": search.get("per_query", 6), "max_age_hours": 0}
            try:
                status, body = http("https://www.bing.com/search?" + urllib.parse.urlencode({"q": query, "format": "rss"}))
                if status != 200:
                    raise RuntimeError(f"HTTP {status} from www.bing.com")
                found = parse_feed(body)
                for item in found:
                    item.update(query=query, engine="bing-global")
                items.extend(make_items(source, apply_filters(source, found)))
                health.append({"id": source["id"], "name": source["name"], "url": "", "tier": source["tier"], "ok": True, "count": len(found), "query": query})
            except Exception as exc:  # noqa: BLE001
                health.append({"id": source["id"], "name": source["name"], "url": "", "tier": source["tier"], "ok": False, "query": query,
                               "error": f"{type(exc).__name__}: {str(exc)[:160]}"[:200]})
    elif search.get("queries"):
        # not its hour: the batch still names the search, or the server takes it for dropped and switches it off until the next run
        health.append({"id": search.get("source_id", "bing_global"), "name": search.get("name", "Bing（国际版）主动搜索"), "url": "", "tier": search.get("tier", 4),
                       "type": "feed", "ok": True, "count": 0, "skipped": "not its hour (runs at %s UTC)" % "/".join(str(h) for h in hours)})
    return {"meta": {"node": "github-actions", "run_at": iso_utc(datetime.now(timezone.utc)), "sources": len(health)},
            "items": items, "health": health}


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode("ascii") + body, hashlib.sha256).hexdigest()


def push(url: str, secret: str, payload: dict, attempts: int = 5) -> dict:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    last = "no attempt"
    for attempt in range(1, attempts + 1):
        timestamp = str(int(time.time()))
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "User-Agent": UA, "Content-Type": "application/json", "X-Intel-Timestamp": timestamp, "X-Intel-Signature": sign(secret, timestamp, body)})
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                return json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:120]}"
            if exc.code in (400, 401, 403, 404, 413):      # our request is wrong, retrying will not help
                break
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last = f"{type(exc).__name__}: {str(exc)[:120]}"
        if attempt < attempts:
            time.sleep(5 * attempt)
    raise RuntimeError(f"drop-box rejected the batch ({last})")


def summary_markdown(result: dict) -> str:
    lines = [f"# overseas collect {result['meta']['run_at']}", "", f"{len(result['items'])} items from {len(result['health'])} sources", "",
             "| source | status | items | note |", "|---|---|---|---|"]
    for row in result["health"]:
        note = row.get("error") or row.get("skipped") or (f"{row['seconds']}s" if "seconds" in row else "") or ""
        query = f" `{row['query']}`" if row.get("query") else ""
        ran = "skipped" if row.get("skipped") else "ok"
        lines.append(f"| {row['id']}{query} | {ran if row['ok'] else 'FAILED'} | {row.get('count', '') if row['ok'] and not row.get('skipped') else ''} | {note.replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="collect")
    parser.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "sources.json"))
    parser.add_argument("--dry-run", action="store_true", help="fetch and write batch.json locally, do not push")
    args = parser.parse_args(argv)
    with open(args.config, encoding="utf-8") as handle:
        config = json.load(handle)
    result = collect(config, now_hour=None if args.dry_run else datetime.now(timezone.utc).hour)
    print(summary_markdown(result), end="")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(summary_markdown(result))
    if args.dry_run:
        with open("batch.json", "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=1)
        return 0
    url, secret = os.environ.get("INGEST_URL", ""), os.environ.get("INGEST_SECRET", "")
    if not url or not secret:
        print("INGEST_URL / INGEST_SECRET are not set", file=sys.stderr)
        return 2
    try:
        answer = push(url, secret, result)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"pushed {len(result['items'])} items: {answer}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
