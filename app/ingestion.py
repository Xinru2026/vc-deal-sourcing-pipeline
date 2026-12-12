"""RSS/Atom ingestion, normalization, lightweight filtering and deduplication.

The module deliberately uses only the Python standard library. RSS and Atom
feeds are parsed into one normalized Article shape before they enter storage.
"""

from __future__ import annotations

import hashlib
import html
import logging
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.models import Article, FetchMetrics

logger = logging.getLogger(__name__)

FUNDING_KEYWORDS = (
    "funding", "raises", "raised", "investment", "seed", "series a", "series b",
    "backed", "venture", "million", "£", "$m", "grant", "pre-seed", "fundraise",
    "investors", "capital", "round", "financing", "secured",
)
MAX_FEED_BYTES = 5 * 1024 * 1024
MAX_SUMMARY_LENGTH = 1_500


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._skip_depth:
            self._skip_depth -= 1
        elif tag.lower() in {"p", "div", "br", "li"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def clean_text(value: str | None) -> str:
    if not value:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(str(value))
        text = " ".join(parser.parts)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", str(value))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def canonicalize_url(url: str | None) -> str | None:
    """Remove fragments and common tracking parameters for stable identity."""
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return None
        hostname = parts.hostname.lower()
        if parts.port:
            netloc = f"{hostname}:{parts.port}"
        else:
            netloc = hostname
        if parts.username or parts.password:
            return None
        query_items = [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_")
            and key.lower() not in {"fbclid", "gclid", "mc_cid", "mc_eid", "ref_src"}
        ]
        query_items.sort()
        path = parts.path or "/"
        if path != "/":
            path = path.rstrip("/")
        return urlunsplit((parts.scheme.lower(), netloc, path, urlencode(query_items, doseq=True), ""))
    except (TypeError, ValueError):
        return None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element: ET.Element, names: set[str]) -> str:
    for child in list(element):
        if _local_name(child.tag) in names:
            if _local_name(child.tag) == "link":
                href = child.attrib.get("href")
                if href:
                    return href
            return "".join(child.itertext()).strip()
    return ""


def _entry_link(element: ET.Element) -> str:
    # RSS uses a text <link>; Atom commonly uses <link href="..."/>.
    for child in list(element):
        if _local_name(child.tag) == "link":
            href = child.attrib.get("href")
            rel = child.attrib.get("rel", "alternate")
            if href and rel in {"alternate", ""}:
                return href
            text = (child.text or "").strip()
            if text:
                return text
    return _child_text(element, {"guid", "id"})


def parse_feed(xml_bytes: bytes) -> tuple[str, list[dict[str, str]]]:
    """Parse a minimal but namespace-tolerant subset of RSS 2.0 and Atom."""
    root = ET.fromstring(xml_bytes)
    feed_title = ""
    entries: list[dict[str, str]] = []
    for element in root.iter():
        local = _local_name(element.tag)
        if local == "channel" and not feed_title:
            feed_title = _child_text(element, {"title"})
        elif local == "feed" and not feed_title:
            feed_title = _child_text(element, {"title"})
    for element in root.iter():
        if _local_name(element.tag) not in {"item", "entry"}:
            continue
        entries.append({
            "title": _child_text(element, {"title"}),
            "summary": _child_text(element, {"description", "summary", "content", "encoded"}),
            "link": _entry_link(element),
            "published": _child_text(element, {"pubdate", "published", "updated", "date"}),
        })
    return feed_title, entries


def _parse_published(value: str) -> str | None:
    if not value:
        return None
    try:
        from email.utils import parsedate_to_datetime

        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def _matches_keywords(title: str, summary: str) -> bool:
    haystack = f"{title} {summary}".casefold()
    return any(keyword.casefold() in haystack for keyword in FUNDING_KEYWORDS)


def fetch_articles(
    feeds: tuple[str, ...] | list[str],
    max_total: int = 40,
    timeout_seconds: int = 15,
) -> tuple[list[Article], FetchMetrics]:
    """Fetch keyword-relevant articles from RSS/Atom feeds.

    Each feed is isolated: one unavailable publisher does not stop the run.
    The total limit is applied after filtering and deduplication.
    """
    if max_total <= 0:
        raise ValueError("max_total must be greater than zero")
    metrics = FetchMetrics()
    articles: list[Article] = []
    seen_urls: set[str] = set()

    for feed_url in feeds:
        if len(articles) >= max_total:
            break
        metrics.feeds_attempted += 1
        try:
            request = urllib.request.Request(
                feed_url,
                headers={"User-Agent": "VCDealSourcingPipeline/0.2 (+https://github.com/Xinru2026/vc-deal-sourcing-pipeline)"},
            )
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                payload = response.read(MAX_FEED_BYTES + 1)
            if len(payload) > MAX_FEED_BYTES:
                raise ValueError(f"feed exceeded {MAX_FEED_BYTES} byte limit")
            feed_title, entries = parse_feed(payload)
            metrics.feeds_succeeded += 1
            source_name = clean_text(feed_title) or urlsplit(feed_url).hostname or feed_url

            for entry in entries:
                metrics.entries_seen += 1
                title = clean_text(entry.get("title"))
                summary = clean_text(entry.get("summary"))[:MAX_SUMMARY_LENGTH]
                canonical_url = canonicalize_url(entry.get("link"))
                if not title or not canonical_url:
                    metrics.invalid_entries_skipped += 1
                    continue
                if not _matches_keywords(title, summary):
                    continue
                metrics.keyword_matches += 1
                if canonical_url in seen_urls:
                    metrics.duplicates_skipped += 1
                    continue
                seen_urls.add(canonical_url)
                article_id = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()
                articles.append(Article(
                    article_id=article_id,
                    title=title,
                    summary=summary,
                    url=canonical_url,
                    source_name=source_name,
                    source_feed=feed_url,
                    published_at=_parse_published(entry.get("published", "")),
                ))
                if len(articles) >= max_total:
                    break
        except (urllib.error.URLError, TimeoutError, OSError, ET.ParseError, ValueError) as exc:
            message = f"{type(exc).__name__}: {exc}"
            logger.warning("Could not fetch %s: %s", feed_url, message)
            metrics.feed_errors.append({"feed": feed_url, "error": message})
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            logger.exception("Unexpected error while processing feed %s", feed_url)
            metrics.feed_errors.append({"feed": feed_url, "error": message})

    return articles, metrics
