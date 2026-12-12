"""Orchestration for one reproducible deal-sourcing run."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

from app.ai_analysis import PROMPT_VERSION, analyze_articles
from app.config import Settings
from app.database import Database
from app.ingestion import fetch_articles

logger = logging.getLogger(__name__)


def run_pipeline(
    settings: Settings,
    *,
    dry_run: bool = False,
    limit: int | None = None,
    ai_client: Any | None = None,
) -> dict[str, Any]:
    """Run ingest -> persist -> analyse -> persist, recording success or failure."""
    effective_settings = replace(settings, max_articles=limit) if limit is not None else settings
    if effective_settings.max_articles <= 0:
        raise ValueError("Article limit must be greater than zero")

    database = Database(effective_settings.database_path)
    run_id = database.start_run()
    metrics: dict[str, Any] = {"run_id": run_id, "dry_run": dry_run}

    try:
        logger.info("Fetching up to %s relevant articles from %s feeds", effective_settings.max_articles, len(effective_settings.rss_feeds))
        articles, fetch_metrics = fetch_articles(
            effective_settings.rss_feeds,
            max_total=effective_settings.max_articles,
            timeout_seconds=effective_settings.request_timeout_seconds,
        )
        new_article_ids = database.save_articles(articles)
        pending = database.get_unanalysed_articles(
            effective_settings.anthropic_model,
            PROMPT_VERSION,
            limit=effective_settings.max_articles,
        )

        metrics.update(fetch_metrics.to_dict())
        metrics.update({
            "articles_matched": len(articles),
            "articles_new": len(new_article_ids),
            "articles_pending_analysis": len(pending),
        })

        if dry_run:
            database.finish_run(run_id, "dry_run", metrics)
            metrics.update(database.summary())
            return metrics

        if pending:
            if not effective_settings.anthropic_api_key and ai_client is None:
                raise ValueError("ANTHROPIC_API_KEY is required. Set it in your environment or use --dry-run.")
            logger.info("Analysing %s unprocessed articles with %s", len(pending), effective_settings.anthropic_model)
            results = analyze_articles(
                pending,
                api_key=effective_settings.anthropic_api_key,
                model=effective_settings.anthropic_model,
                client=ai_client,
            )
            for article, result in zip(pending, results):
                database.save_analysis(article.article_id, result, effective_settings.anthropic_model, PROMPT_VERSION)
            metrics["articles_analysed"] = len(results)
            metrics["companies_eligible_or_review"] = sum(1 for result in results if result["decision"] != "filtered")
            metrics["companies_priority"] = sum(1 for result in results if result["tier"] == "priority")
        else:
            metrics["articles_analysed"] = 0
            metrics["companies_eligible_or_review"] = 0
            metrics["companies_priority"] = 0

        database.finish_run(run_id, "success", metrics)
        metrics.update(database.summary())
        logger.info(
            "Run complete: %s new articles, %s analysed, %s priority deals",
            metrics.get("articles_new", 0), metrics.get("articles_analysed", 0), metrics.get("companies_priority", 0),
        )
        return metrics
    except Exception as exc:
        logger.exception("Pipeline run %s failed", run_id)
        database.finish_run(run_id, "failed", metrics, error_summary=f"{type(exc).__name__}: {exc}")
        raise
