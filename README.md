# VC Deal Sourcing Pipeline

An evidence-first data pipeline that discovers early-stage UK technology companies from public RSS/Atom news feeds, extracts structured company and funding information with an LLM, validates quoted evidence, and stores an auditable history in SQLite.

This project is a learning and portfolio project at the intersection of **Finance, AI application development, and Data Engineering**. It is a research-assistance workflow, not an automated investment decision system.

## What it does

1. **Ingest** public RSS 2.0 and Atom feeds, with per-feed error isolation and request timeouts.
2. **Normalize** article titles, summaries, publication dates, and URLs into a common schema.
3. **Filter and deduplicate** articles using funding-related keywords across both title and summary, then canonicalize URLs to remove tracking parameters.
4. **Extract** company name, sector, funding stage, headquarters, public/private status, description, investment signals, and follow-up questions with Claude.
5. **Verify evidence** by checking that each model-provided signal quote appears in the source title or RSS summary. Unverified claims do not contribute to the score.
6. **Score deterministically** in Python using eight positive and two negative signals. The model does not supply the final score or tier.
7. **Persist** articles, companies, analyses, and pipeline-run metrics in SQLite. Re-running the pipeline does not re-insert the same canonical article URL or re-analyse the same article with the same model/prompt version.

## Architecture

RSS / Atom feeds -> ingestion and normalization -> SQLite articles -> LLM extraction -> evidence verification and deterministic scoring -> SQLite companies and analyses -> CLI summary

### Investment signal framework

| Signal | Weight | Evidence standard |
|---|---:|---|
| Regulatory driver | +1 | Explicit regulation or compliance mandate driving demand |
| Structural demand | +1 | Explicit labour shortage, supply-chain risk, or structural problem |
| Process embedding | +1 | Explicit workflow embedding, switching costs, or multi-year contracts |
| Data flywheel | +1 | Explicit proprietary data or model improvement through use |
| Vertical specificity | +1 | Named sub-industry or specific use case |
| Named customers | +1 | Named organisations explicitly identified as customers |
| Strategic investor | +1 | Named specialist or strategic investor |
| Geography fit | +1 | Explicit Scotland / Northern England connection |
| Vague target | -1 | Explicitly broad value proposition without a clear segment |
| Undifferentiated | -1 | Explicitly generic, replaceable, or undifferentiated product |

The score is calculated from **verified evidence only**. A model claim without a quote present in the ingested title/summary is recorded as unverified and excluded from the score. This makes the score reproducible, but it also means the score is limited by the amount of text exposed by each RSS feed.

### Screening tiers

- priority: Pre-Seed, Seed, or Series A with a verified net score of 3 or more.
- watch: Pre-Seed, Seed, or Series A with a score of 1–2.
- pending: Pre-Seed, Seed, or Series A with a score of 0 or below.
- series_b: Series B companies, kept in a separate watch category regardless of score.
- review: eligibility information is incomplete or uncertain; manual review is needed.
- filtered: a hard exclusion is supported by the extracted information (for example, public company, non-UK headquarters, or later than Series B).

Signal Score is not the same as investment merit. It counts explicitly evidenced features in the article; a human still needs to validate the company, market, team, round, valuation, and fit with an investment thesis.

## Project structure

- app/config.py: environment-based settings.
- app/ingestion.py: RSS/Atom acquisition, cleanup, keyword filtering and URL deduplication.
- app/ai_analysis.py: LLM extraction, output normalization and eligibility screening.
- app/scoring.py: verbatim evidence verification and deterministic signal scoring.
- app/database.py: SQLite schema, idempotent persistence and run history.
- app/pipeline.py: end-to-end orchestration.
- app/models.py: shared typed data structures.
- main.py: command-line interface.
- deal_scout.py: backward-compatible launcher.
- tests/: offline unit tests.

## Getting started

Requires Python 3.10 or newer.

    git clone https://github.com/Xinru2026/vc-deal-sourcing-pipeline.git
    cd vc-deal-sourcing-pipeline
    python -m venv .venv

Activate the virtual environment, then install dependencies:

    # macOS / Linux
    source .venv/bin/activate

    # Windows PowerShell
    .\.venv\Scripts\Activate.ps1

    pip install -r requirements.txt

Copy .env.example to .env and set your Anthropic API key:

    # macOS / Linux
    cp .env.example .env

    # Windows PowerShell
    Copy-Item .env.example .env

Never commit a real API key.

## Run the pipeline

Fetch and persist news articles without making an LLM request:

    python main.py --dry-run

Run ingestion and AI analysis:

    python main.py

Limit a run to five articles (useful for development and API-cost control):

    python main.py --limit 5

The default database is data/deal_sourcing.db. Override it with DATABASE_PATH in .env or the process environment. The SQLite database and generated local data are ignored by Git.

## Run tests

The test suite uses Python's standard unittest framework and does not call external APIs or require a live RSS feed:

    python -m unittest discover -s tests -v

GitHub Actions runs this test suite on pushes and pull requests.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| ANTHROPIC_API_KEY | Empty | API key for analysis; required unless using --dry-run |
| ANTHROPIC_MODEL | claude-sonnet-4-6 | Anthropic model identifier |
| DATABASE_PATH | data/deal_sourcing.db | SQLite database path |
| RSS_FEEDS | Built-in UK technology feeds | Optional comma- or newline-separated feed list |
| MAX_ARTICLES | 40 | Maximum relevant unique articles per run |
| REQUEST_TIMEOUT_SECONDS | 15 | Per-feed network timeout |
| LOG_LEVEL | INFO | Python logging level |

## Data model

- articles: normalized source record, canonical URL, publisher, publication time, and ingestion time.
- companies: deduplicated company profile fields extracted from source articles.
- analyses: per-article model output, evidence, score, tier, decision, and prompt/model version.
- pipeline_runs: run status, timestamps, counts, and error summary.

The analyses table is versioned by model and prompt version. When the extraction prompt changes, a new prompt version allows the same article to be re-analysed without deleting previous results.

## Current scope and limitations

- The pipeline reads public RSS/Atom feeds; it does not crawl paywalled articles or fetch full article bodies.
- A missing RSS summary can mean a relevant signal is not visible to the model. review is preferable to filling gaps with guesses.
- Evidence verification checks exact quotes against the text actually ingested; it does not independently verify the publisher's claims.
- The system does not validate Companies House records, cap tables, financial statements, valuations, or funding rounds against primary sources yet.
- Company identity matching is currently normalized-name based. Mergers, subsidiaries, aliases, and similarly named companies require future entity-resolution work.
- The current Phase 1 release stores data in SQLite and provides a CLI. Interactive dashboard and historical trend views are planned for a later phase.

## Roadmap

- [x] Externalize configuration and remove machine-specific file paths.
- [x] Normalize RSS/Atom articles, filter on title + summary, and deduplicate URLs.
- [x] Add structured AI extraction, output validation, and quote verification.
- [x] Recompute scores deterministically and route uncertain cases to manual review.
- [x] Persist companies, articles, analyses, and pipeline runs in SQLite.
- [x] Add unit tests and continuous integration.
- [ ] Add a company-review dashboard and human review status.
- [ ] Add stronger entity resolution and primary-source enrichment.
- [ ] Add configurable investment theses and separate thesis-fit scoring.
- [ ] Add historical signal trends and CSV export.

## License

No open-source license has been added yet. Until a license is selected, normal copyright applies to the repository contents.
