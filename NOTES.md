# Loop submission notes

## 1. Run the service

From the extracted DevPulse directory with Python 3.12+, uv, Node 22.12+ and npm:

```bash
cp .env.example .env
uv sync --locked
uv run uvicorn devpulse.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

From another terminal in DevPulse:

```bash
cd frontend
npm ci
npm run dev
```

Open http://127.0.0.1:5173. The fixture loads immediately. Inspect first-review wait versus review-to-merge, then expand the illustrative hypothesis. Add your OpenAI API key to the backend environment and restart to generate a live explanation. A public GitHub sync uses the configured public repo and benefits from a read-only token. See README.md for curl calls and the evaluation command.

## 2. Architecture tour

Start with backend/devpulse/metrics.py. The cohort is anchored on merge time so the phases describe the same delivered work. github.py fetches a bounded history manually, and db.py swaps both normalized tables and their coverage record in one short transaction. Readers see one committed dataset. SQLite and one backend process keep this take-home easy to run. The dashboard and curl use identical endpoints.

insight.py sends aggregate evidence to the official OpenAI SDK. A snapshot hash includes the selected periods, source, sync time and all evidence values. The model selects relevant changes and proposes an explanation. The application checks the evidence IDs and directions, computes an explained ordinal evidence score, and owns the numerical evidence returned to the client. This permits alternative hypotheses without retrieving raw text or introducing an orchestration framework.

## 3. With another day

Capture ready-for-review and review-request timestamps for a small audited cohort. Inspect the longest waits against GitHub timelines to distinguish draft time from reviewer queue time. Run the opt-in evaluation with a reviewer and save examples of seemingly plausible but unsupported narratives as regression cases. If many repositories or workers became necessary, move synchronization into a job queue with a database-backed lock and graduate the store to PostgreSQL. Those additions are deferred for this single-repository local service.

## 4. AI assistance and verification

Codex authored the implementation, tests and documentation from the supplied assignment and implementation prompt, consulted the upstream documentation and exercised the code. The candidate should review the metric definitions and explain the trade-offs in their own words before submitting.

The reviewed revision passed 34 backend tests, two frontend tests, Ruff lint and format checks, mypy, TypeScript checking, and the Vite production build. A clean npm install and audit completed with zero reported advisories. Starlette emitted one TestClient deprecation warning. An anonymous sync of pallets/click returned HTTP 200 and persisted 19 merges for October 31 through November 27, 2026 UTC. A subsequent run after the pagination change hit GitHub's rate limit and returned 503. The final pagination implementation was verified with recorded-shape synthetic responses and a real database. No credentialed OpenAI run was performed. See REVIEW.md for findings and limits.

The original build included a Chromium smoke check of the cards, date range, missing-key error and 390-pixel layout. The review reran frontend unit tests, type checking and the production build.
