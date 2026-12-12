"""Environment-based application configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

DEFAULT_RSS_FEEDS = (
    "https://www.uktech.news/feed",
    "https://sifted.eu/feed",
    "https://www.beauhurst.com/blog/feed/",
    "https://www.businesscloud.co.uk/feed/",
    "https://techcrunch.com/feed/",
    "https://www.eu-startups.com/feed/",
    "https://www.finsmes.com/feed/",
    "https://www.insider.co.uk/feed/",
    "https://www.prolificnorth.co.uk/feed/",
    "https://technation.io/feed/",
    "https://www.scotsman.com/business/feed",
)


def _positive_int(name: str, value: str, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a positive integer; got {value!r}") from None
    if parsed <= 0:
        raise ValueError(f"{name} must be greater than zero; got {parsed}")
    return parsed


def _parse_feeds(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return DEFAULT_RSS_FEEDS
    feeds = tuple(item.strip() for item in raw.replace("\n", ",").split(",") if item.strip())
    if not feeds:
        raise ValueError("RSS_FEEDS was set but did not contain any feed URLs")
    return feeds


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str
    anthropic_model: str
    database_path: Path
    rss_feeds: tuple[str, ...]
    max_articles: int
    request_timeout_seconds: int
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        values = os.environ if env is None else env
        return cls(
            anthropic_api_key=values.get("ANTHROPIC_API_KEY", "").strip(),
            anthropic_model=values.get("ANTHROPIC_MODEL", "claude-sonnet-4-6").strip(),
            database_path=Path(values.get("DATABASE_PATH", "data/deal_sourcing.db")).expanduser(),
            rss_feeds=_parse_feeds(values.get("RSS_FEEDS")),
            max_articles=_positive_int("MAX_ARTICLES", values.get("MAX_ARTICLES", "40"), 40),
            request_timeout_seconds=_positive_int(
                "REQUEST_TIMEOUT_SECONDS", values.get("REQUEST_TIMEOUT_SECONDS", "15"), 15
            ),
            log_level=values.get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        )
