"""Typed data structures shared across the pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class Article:
    article_id: str
    title: str
    summary: str
    url: str
    source_name: str
    source_feed: str
    published_at: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FetchMetrics:
    feeds_attempted: int = 0
    feeds_succeeded: int = 0
    entries_seen: int = 0
    keyword_matches: int = 0
    duplicates_skipped: int = 0
    invalid_entries_skipped: int = 0
    feed_errors: list[dict[str, str]] | None = None

    def __post_init__(self) -> None:
        if self.feed_errors is None:
            self.feed_errors = []

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
