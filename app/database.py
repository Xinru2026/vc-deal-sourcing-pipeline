"""SQLite persistence for ingestion, companies, analyses and pipeline runs."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.models import Article

SCHEMA_VERSION = 1


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def company_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.casefold())


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    status TEXT NOT NULL,
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    error_summary TEXT
                );

                CREATE TABLE IF NOT EXISTS companies (
                    company_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company_key TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    category TEXT,
                    stage TEXT,
                    hq_city TEXT,
                    hq_country TEXT,
                    description TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS articles (
                    article_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL UNIQUE,
                    source_name TEXT NOT NULL,
                    source_feed TEXT NOT NULL,
                    published_at TEXT,
                    ingested_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS analyses (
                    analysis_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    article_id TEXT NOT NULL REFERENCES articles(article_id) ON DELETE CASCADE,
                    company_id INTEGER REFERENCES companies(company_id) ON DELETE SET NULL,
                    model TEXT NOT NULL,
                    prompt_version TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    net_score INTEGER NOT NULL,
                    confidence REAL NOT NULL,
                    filter_reason TEXT,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(article_id, model, prompt_version)
                );

                CREATE INDEX IF NOT EXISTS idx_articles_published_at ON articles(published_at);
                CREATE INDEX IF NOT EXISTS idx_analyses_company_id ON analyses(company_id);
                CREATE INDEX IF NOT EXISTS idx_analyses_tier ON analyses(tier);
                PRAGMA user_version = 1;
                """
            )

    def start_run(self) -> str:
        run_id = str(uuid.uuid4())
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO pipeline_runs(run_id, started_at, status) VALUES (?, ?, ?)",
                (run_id, utc_now(), "running"),
            )
        return run_id

    def finish_run(
        self,
        run_id: str,
        status: str,
        metrics: dict[str, Any],
        error_summary: str | None = None,
    ) -> None:
        with self._connection() as connection:
            connection.execute(
                """UPDATE pipeline_runs
                   SET completed_at = ?, status = ?, metrics_json = ?, error_summary = ?
                   WHERE run_id = ?""",
                (utc_now(), status, json.dumps(metrics, ensure_ascii=False), error_summary, run_id),
            )

    def save_articles(self, articles: list[Article]) -> list[str]:
        """Insert source records once and return IDs that were newly inserted."""
        inserted: list[str] = []
        timestamp = utc_now()
        with self._connection() as connection:
            for article in articles:
                cursor = connection.execute(
                    """INSERT OR IGNORE INTO articles(
                           article_id, title, summary, url, source_name, source_feed,
                           published_at, ingested_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        article.article_id, article.title, article.summary, article.url,
                        article.source_name, article.source_feed, article.published_at, timestamp,
                    ),
                )
                if cursor.rowcount == 1:
                    inserted.append(article.article_id)
        return inserted

    def get_unanalysed_articles(
        self,
        model: str,
        prompt_version: str,
        limit: int | None = None,
    ) -> list[Article]:
        query = """SELECT a.* FROM articles a
                   WHERE NOT EXISTS (
                       SELECT 1 FROM analyses x
                       WHERE x.article_id = a.article_id AND x.model = ? AND x.prompt_version = ?
                   )
                   ORDER BY a.ingested_at, a.article_id"""
        params: list[Any] = [model, prompt_version]
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        with self._connection() as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            Article(
                article_id=row["article_id"],
                title=row["title"],
                summary=row["summary"],
                url=row["url"],
                source_name=row["source_name"],
                source_feed=row["source_feed"],
                published_at=row["published_at"],
            )
            for row in rows
        ]

    def _upsert_company(self, connection: sqlite3.Connection, result: dict[str, Any]) -> int | None:
        name = result.get("company_name")
        if not name or result.get("decision") == "filtered":
            return None
        key = company_key(name)
        if not key:
            return None
        now = utc_now()
        connection.execute(
            """INSERT INTO companies(
                   company_key, name, category, stage, hq_city, hq_country,
                   description, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(company_key) DO UPDATE SET
                   name = excluded.name,
                   category = CASE WHEN excluded.category = 'Other'
                                   THEN companies.category ELSE excluded.category END,
                   stage = COALESCE(excluded.stage, companies.stage),
                   hq_city = COALESCE(excluded.hq_city, companies.hq_city),
                   hq_country = COALESCE(excluded.hq_country, companies.hq_country),
                   description = COALESCE(excluded.description, companies.description),
                   updated_at = excluded.updated_at""",
            (
                key, name, result.get("category"), result.get("stage"),
                result.get("hq_city"), result.get("hq_country"), result.get("description"), now, now,
            ),
        )
        row = connection.execute("SELECT company_id FROM companies WHERE company_key = ?", (key,)).fetchone()
        return int(row["company_id"])

    def save_analysis(
        self,
        article_id: str,
        result: dict[str, Any],
        model: str,
        prompt_version: str,
    ) -> None:
        with self._connection() as connection:
            company_id = self._upsert_company(connection, result)
            connection.execute(
                """INSERT INTO analyses(
                       article_id, company_id, model, prompt_version, decision, tier,
                       net_score, confidence, filter_reason, result_json, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(article_id, model, prompt_version) DO UPDATE SET
                       company_id = excluded.company_id,
                       decision = excluded.decision,
                       tier = excluded.tier,
                       net_score = excluded.net_score,
                       confidence = excluded.confidence,
                       filter_reason = excluded.filter_reason,
                       result_json = excluded.result_json,
                       created_at = excluded.created_at""",
                (
                    article_id, company_id, model, prompt_version,
                    result.get("decision", "review"), result.get("tier", "review"),
                    int(result.get("net_score", 0)), float(result.get("confidence", 0.0)),
                    result.get("filter_reason"), json.dumps(result, ensure_ascii=False), utc_now(),
                ),
            )

    def summary(self) -> dict[str, int]:
        with self._connection() as connection:
            counts = {}
            for table, label in (("articles", "articles"), ("companies", "companies"), ("analyses", "analyses")):
                counts[label] = int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            counts["priority_deals"] = int(
                connection.execute("SELECT COUNT(*) FROM analyses WHERE tier = 'priority'").fetchone()[0]
            )
        return counts
