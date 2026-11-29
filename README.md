# DevPulse

Where did delivery slow down? DevPulse compares two equal-length cohorts of merged GitHub pull requests, separates the wait for a first review from the time afterward, and asks OpenAI to propose an explanation grounded in the measured changes.

## Run locally

Prerequisites are Python 3.12+, uv, Node 22.12+ and npm. Run these commands in the extracted DevPulse directory. The shell examples use Bash.

```sh
cp .env.example backend/.env
uv sync --locked
uv run uvicorn devpulse.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a second terminal, from the same directory:

```sh
cd frontend
npm ci
npm run dev
```

Open [the dashboard](http://127.0.0.1:5173) or [Swagger UI](http://127.0.0.1:8000/docs). SQLite tables and a clearly labeled synthetic dataset are created on first startup. The default fixture comparison is January 19 through February 1, 2026, against the preceding fourteen days. Expand the illustrative hypothesis to see an offline example. **Generate insight** makes an explicit live request over whichever dataset is on screen.

To use GitHub, set `GITHUB_REPO` (default `pallets/click`) and optionally a fine-grained read-only `GITHUB_TOKEN` with pull request read permission for the public repository. **Sync GitHub** replaces the active dataset after a successful fetch. `SYNC_DAYS` defaults to 28 complete UTC days ending at today's midnight. To return to demo data, start the backend with a fresh `DATABASE_PATH`. With a second database you can retain both datasets.

Choose an insight provider in `backend/.env`, then restart the backend.

- `AI_PROVIDER=api` is the default. Set `OPENAI_API_KEY` and optionally `OPENAI_MODEL` (defaults to `gpt-4.1-mini`). API access and billing are separate from ChatGPT subscriptions.
- `AI_PROVIDER=codex` uses the local Codex CLI for development. Run `codex login` under the same OS account that runs the backend. If `codex` is missing from the backend's PATH, set `CODEX_EXECUTABLE` to the full executable path. This mode uses Codex's default model and your Codex account usage allowance. It can take up to 90 seconds.

## HTTP walkthrough

On the initial fixture, run these commands from the repository root. After a live sync, choose dates within the coverage returned by `GET /health`.

```sh
api=http://127.0.0.1:8000
curl -fsS "$api/api/metrics?start=2026-01-19&end=2026-02-02" > metrics.json
uv run python -m json.tool metrics.json
uv run python -c 'import json; m=json.load(open("metrics.json")); print(json.dumps(dict(**m["period"],snapshot_id=m["snapshot_id"])))' |
  curl -sS -H 'Content-Type: application/json' --data-binary @- "$api/api/insights"
curl -sS -X POST "$api/api/sync"
curl -sS "$api/health"
```

Metrics return evidence rows with current and previous values, absolute deltas, units and both denominators. A stale snapshot or overlapping sync returns 409. Invalid or uncovered ranges return 422. Missing model credentials return 503. Every live failure leaves deterministic metrics available. Sync and insight requests are synchronous HTTP operations with time budgets of 120 and 32 seconds respectively for upstream work.

## Metric contract

Both periods use merge time in UTC, inclusive start and exclusive end. A qualifying external review is a submitted APPROVED, CHANGES_REQUESTED or COMMENTED event by a known non-bot reviewer other than the known author, between creation and merge inclusive. Dismissed/pending reviews and missing actors are excluded. Repeated submitted reviews count as separate events. All merged PRs, including bot-authored ones, enter the throughput cohort.

| Evidence ID | Measurement | Why inspect it |
|---|---|---|
| throughput | Merged PR count | Distinguishes timing changes from volume changes |
| cycle | Median hours from creation to merge | Overall elapsed time for delivered work |
| wait | Median hours from creation to first qualifying review | Flags delays before the first observed review |
| tail | Median hours from first qualifying review to merge | Flags time spent after initial feedback |
| concentration | Top two reviewers’ share of qualifying events, in percent | Shows how broadly review activity is distributed |
| coverage | Percent of merged PRs with a qualifying review | Indicates how representative the phase timings are |

Wait and tail use reviewed PRs only. Concentration uses events, coverage uses merged PRs. A valid empty cohort has zero throughput, null durations and null percentages. Rate deltas are percentage points. Medians need not add up. Draft time is included in wait. The cohort omits still-open work and cannot distinguish queue time from PR complexity or prove individual capacity.

## Implementation

FastAPI routes call a bounded async GitHub reader, SQLite/SQLAlchemy storage, a pure Python metrics module and an async OpenAI client. React reads the same REST API exposed in Swagger. The only data passed to the model are up to six aggregate evidence rows. Each factual observation has an ID and a direction checked against the snapshot. The model selects related observations, proposes a mechanism as a question (or abstains), and supplies a limitation and an investigation. Only checked observations can enter the factual narrative. The server renders factual directions and resolves numerical evidence. Structured parsing, a quantitative-language filter and a single corrective attempt catch common failures. Free-text plausibility still needs human review.

With fewer than three reviewed PRs in either cohort, the model compares only merged PR throughput and overall cycle time if both cohorts have at least three merged PRs. Without an OpenAI key or enough merged PRs for that comparison, the service returns a local assessment. Confidence is an ordinal evidence rubric. Abstention scores 0. A hypothesis based only on throughput and overall cycle time scores 0.25. A review hypothesis scores 0.25 if either cohort has fewer than ten reviewed PRs or under 60% review coverage, 0.50 when the phase deltas have opposite signs and the sample clears those floors, and 0.75 otherwise. The response explains its tier. These thresholds are engineering judgments. Sample adequacy does not establish effect size, statistical significance or the likelihood of a particular cause. A process-local cache holds up to 32 validated results keyed by snapshot, model and prompt/schema version. Refusals and upstream errors are never cached. Requests use `store=False`; provider retention policies still apply.

The synchronizer lists closed PRs by descending update time, stops beyond the historical boundary, filters by actual merge time, then paginates each selected PR's reviews. It uses serial requests, local page numbers, a 180-attempt budget, limited retries for transient errors and atomic dataset replacement. Rate limits end the run and establish a process-local cooldown using the retry/reset headers, with a 60-second fallback. The reader sorts each page locally. An ordering reversal across pages disables the historical cutoff, so the reader continues through the remaining pages within the same request budget. Repeated PR identities fail the refresh. Each process also admits only one uncached AI request at once. GitHub can change while paginating and review states reflect retrieval time. A refresh can revise history. Run one Uvicorn worker locally; the sync lock and insight cache are process-local.

API references: [GitHub pulls](https://docs.github.com/en/rest/pulls/pulls#list-pull-requests), [GitHub reviews](https://docs.github.com/en/rest/pulls/reviews#list-reviews-for-a-pull-request), [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs), [model capabilities](https://developers.openai.com/api/docs/models/gpt-4.1-mini).

## Verification

```sh
uv run pytest
uv run ruff check backend evaluation
uv run ruff format --check backend evaluation
uv run mypy
(cd frontend && npm test && npm run typecheck && npm run build)
```

The backend tests exercise the HTTP contract, numerical edge cases, pagination, rollback, SDK request serialization and parsing, failure mapping, evidence grounding, cache identity and stale snapshots. The frontend tests cover range selection and missing-value presentation. Tests use synthetic data and mocked upstream responses.

To evaluate **actual model output**, configure an API key and run the following opt-in command. It prints the authoritative packet and result for each scenario. The empty-cohort case should abstain locally.

```sh
PYTHONPATH=backend uv run python evaluation/run.py
```

For the concentration scenario, check that the hypothesis connects observed changes, acknowledges missing routing or availability data, and proposes an investigation that could falsify it. For opposing phase movements, check that it distinguishes a longer first wait from a shorter final phase. For each output check reference IDs, direction, absence of invented events, and whether the suggested investigation could distinguish the alternative explanation. Assess each criterion as pass/fail and record the actual model and snapshot with the judgment.
