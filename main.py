"""Command-line entry point for the VC deal sourcing pipeline."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from app.config import Settings
from app.pipeline import run_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Discover and analyse early-stage UK technology companies from RSS news feeds.")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and persist articles without calling the Anthropic API.")
    parser.add_argument("--limit", type=int, default=None, help="Override MAX_ARTICLES for this run.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass  # Environment variables can also be supplied by the shell or CI.
        settings = Settings.from_env()
        logging.basicConfig(
            level=getattr(logging, settings.log_level, logging.INFO),
            format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        )
        result = run_pipeline(settings, dry_run=args.dry_run, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, RuntimeError) as exc:
        logging.error("Pipeline could not complete: %s", exc)
        return 2
    except Exception:
        logging.exception("Unexpected pipeline failure")
        return 1


if __name__ == "__main__":
    sys.exit(main())
