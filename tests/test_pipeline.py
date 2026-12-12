from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ai_analysis import analyze_articles, normalize_analysis_result, parse_json_response
from app.config import Settings
from app.database import Database
from app.ingestion import canonicalize_url, fetch_articles, parse_feed
from app.models import Article, FetchMetrics
from app.pipeline import run_pipeline
from app.scoring import calculate_signals, classify_tier


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, _size: int = -1) -> bytes:
        return self.payload


class FakeClient:
    def __init__(self, response_text: str) -> None:
        self.messages = self
        self.response_text = response_text

    def create(self, **_kwargs):
        return type("Response", (), {
            "content": [type("TextBlock", (), {"text": self.response_text})()]
        })()


def make_article(article_id: str = "a1") -> Article:
    return Article(
        article_id=article_id,
        title="Example raises seed funding",
        summary="The startup raised a seed round and owns a proprietary dataset.",
        url=f"https://example.com/{article_id}",
        source_name="Example News",
        source_feed="https://example.com/feed",
        published_at=None,
    )


class ConfigTests(unittest.TestCase):
    def test_environment_settings_and_validation(self):
        settings = Settings.from_env({
            "ANTHROPIC_API_KEY": " test-key ",
            "DATABASE_PATH": "tmp/deals.db",
            "RSS_FEEDS": "https://one.test/rss,\nhttps://two.test/rss",
            "MAX_ARTICLES": "12",
            "REQUEST_TIMEOUT_SECONDS": "8",
        })
        self.assertEqual(settings.anthropic_api_key, "test-key")
        self.assertEqual(settings.max_articles, 12)
        self.assertEqual(len(settings.rss_feeds), 2)
        with self.assertRaises(ValueError):
            Settings.from_env({"MAX_ARTICLES": "0"})


class IngestionTests(unittest.TestCase):
    def test_canonicalize_url_removes_tracking_and_fragment(self):
        self.assertEqual(
            canonicalize_url("HTTPS://Example.com/News/?utm_source=x&id=7#section"),
            "https://example.com/News?id=7",
        )
        self.assertIsNone(canonicalize_url("javascript:alert(1)"))

    def test_parse_rss_and_atom(self):
        rss = b"""<?xml version='1.0'?><rss version='2.0'><channel><title>Publisher</title>
        <item><title>Startup raises funding</title><description><![CDATA[<p>Raised a seed round.</p>]]></description>
        <link>https://example.com/story</link><pubDate>Mon, 01 Dec 2025 10:00:00 GMT</pubDate></item>
        </channel></rss>"""
        title, items = parse_feed(rss)
        self.assertEqual(title, "Publisher")
        self.assertEqual(items[0]["title"], "Startup raises funding")
        self.assertIn("seed round", items[0]["summary"])

        atom = b"""<?xml version='1.0'?><feed xmlns='http://www.w3.org/2005/Atom'><title>Atom Publisher</title>
        <entry><title>Company closes Series A</title><summary>Investment announced</summary>
        <link href='https://example.com/atom' rel='alternate'/><updated>2025-12-01T10:00:00Z</updated></entry></feed>"""
        title, items = parse_feed(atom)
        self.assertEqual(title, "Atom Publisher")
        self.assertEqual(items[0]["link"], "https://example.com/atom")

    def test_fetch_articles_checks_summary_deduplicates_and_isolates_feeds(self):
        rss = b"""<rss><channel><title>Test Source</title>
        <item><title>New company launches</title><description>Company raised a seed round.</description><link>https://example.com/one?utm_source=x</link></item>
        <item><title>Duplicate funding story</title><description>More funding.</description><link>https://example.com/one</link></item>
        <item><title>Opinion piece</title><description>General market commentary.</description><link>https://example.com/two</link></item>
        </channel></rss>"""
        with patch("app.ingestion.urllib.request.urlopen", side_effect=[FakeResponse(rss), OSError("offline")]):
            articles, metrics = fetch_articles(["https://feed.test/rss", "https://offline.test/rss"], max_total=10)
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0].source_name, "Test Source")
        self.assertEqual(metrics.duplicates_skipped, 1)
        self.assertEqual(len(metrics.feed_errors), 1)
        self.assertEqual(metrics.entries_seen, 3)


class ScoringTests(unittest.TestCase):
    def test_evidence_must_be_present_before_scoring(self):
        result = calculate_signals(
            [
                {"name": "data_flywheel", "evidence": "proprietary dataset improves with use"},
                {"name": "named_customers", "evidence": "Customers include Acme Bank"},
                {"name": "undifferentiated", "evidence": "a generic all-in-one platform"},
            ],
            "Startup raises seed funding",
            "The team owns a proprietary dataset improves with use and describes a generic all-in-one platform.",
        )
        self.assertEqual(result["net_score"], 0)
        self.assertEqual([item["name"] for item in result["signals_hit"]], ["data_flywheel", "undifferentiated"])
        self.assertEqual([item["name"] for item in result["signals_unverified"]], ["named_customers"])

    def test_tier_boundaries(self):
        self.assertEqual(classify_tier("Seed", 3), "priority")
        self.assertEqual(classify_tier("Series A", 2), "watch")
        self.assertEqual(classify_tier("Pre-Seed", 0), "pending")
        self.assertEqual(classify_tier("Series B", -4), "series_b")
        self.assertEqual(classify_tier(None, 2), "review")

    def test_non_uk_or_public_companies_are_filtered(self):
        article = make_article()
        outside = normalize_analysis_result(article, {
            "company_name": "Example", "stage": "Seed", "hq_country": "United States",
            "company_status": "private", "signals": [],
        })
        public = normalize_analysis_result(article, {
            "company_name": "Public Example", "stage": "Series A", "hq_country": "United Kingdom",
            "company_status": "public", "signals": [],
        })
        self.assertEqual(outside["decision"], "filtered")
        self.assertEqual(public["decision"], "filtered")

    def test_json_parser_accepts_fences_and_rejects_invalid_text(self):
        fence = chr(96) * 3
        self.assertEqual(parse_json_response(fence + 'json\n{"ok": true}\n' + fence), {"ok": True})
        with self.assertRaises(ValueError):
            parse_json_response("not json")


class DatabaseTests(unittest.TestCase):
    def test_article_deduplication_and_analysis_persistence(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "pipeline.db")
            article = make_article()
            self.assertEqual(database.save_articles([article]), ["a1"])
            self.assertEqual(database.save_articles([article]), [])
            result = {
                "company_name": "Example Ltd", "category": "AI", "stage": "Seed",
                "hq_city": "Edinburgh", "hq_country": "United Kingdom", "description": "AI company",
                "decision": "eligible", "tier": "priority", "net_score": 3, "confidence": 0.9,
                "filter_reason": None,
            }
            database.save_analysis("a1", result, "test-model", "test-prompt")
            self.assertEqual(
                database.summary(),
                {"articles": 1, "companies": 1, "analyses": 1, "priority_deals": 1},
            )
            self.assertEqual(database.get_unanalysed_articles("test-model", "test-prompt"), [])

    def test_run_records_failure_status(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "pipeline.db")
            run_id = database.start_run()
            database.finish_run(run_id, "failed", {"x": 1}, "test failure")
            with database._connection() as connection:
                row = connection.execute(
                    "SELECT status, error_summary FROM pipeline_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
            self.assertEqual(row["status"], "failed")
            self.assertEqual(row["error_summary"], "test failure")


class PipelineTests(unittest.TestCase):
    def test_dry_run_persists_articles_without_ai_call(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = Settings(
                anthropic_api_key="", anthropic_model="test-model",
                database_path=Path(temp_dir) / "pipeline.db", rss_feeds=("https://feed.test/rss",),
                max_articles=10, request_timeout_seconds=5,
            )
            with patch(
                "app.pipeline.fetch_articles",
                return_value=([make_article()], FetchMetrics(feeds_attempted=1, feeds_succeeded=1)),
            ):
                result = run_pipeline(settings, dry_run=True)
            self.assertEqual(result["articles_new"], 1)
            self.assertEqual(result["articles_pending_analysis"], 1)
            self.assertEqual(result["articles"], 1)
            self.assertEqual(result["analyses"], 0)

    def test_ai_batch_requires_one_result_per_article(self):
        payload = {"results": [{
            "article_index": 0, "company_name": "Example", "stage": "Seed",
            "hq_country": "United Kingdom", "company_status": "private", "signals": [],
            "confidence": 0.8,
        }]}
        results = analyze_articles([make_article()], "", client=FakeClient(json.dumps(payload)))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["decision"], "eligible")
        with self.assertRaises(ValueError):
            analyze_articles([make_article()], "", client=FakeClient('{"results": []}'))


if __name__ == "__main__":
    unittest.main()
