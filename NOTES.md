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

insight.py sends aggregate evidence to the official OpenAI SDK. A snapshot hash includes the selected periods, source, sync time and all evidence values. The model selects relevant changes and proposes an explanation. The application checks the evidence IDs and directions, imposes confidence caps, and owns the numerical evidence returned to the client. This permits alternative hypotheses without retrieving raw text or introducing an orchestration framework.

## 3. With another day

Capture ready-for-review and review-request timestamps for a small audited cohort. Inspect the longest waits against GitHub timelines to distinguish draft time from reviewer queue time. Run the opt-in evaluation with a reviewer and save examples of seemingly plausible but unsupported narratives as regression cases. If many repositories or workers became necessary, move synchronization into a job queue with a database-backed lock and graduate the store to PostgreSQL. Those additions are deferred for this single-repository local service.

## 4. AI assistance and verification

Codex authored the implementation, tests and documentation from the supplied assignment and implementation prompt, consulted the upstream documentation and exercised the code. The candidate should review the metric definitions and explain the trade-offs in their own words before submitting.

The build session passed 26 backend tests and two frontend tests, Ruff, mypy, TypeScript checking and the Vite production build. Starlette emitted a TestClient deprecation warning for HTTPX. A real anonymous GitHub sync encountered the shared rate limit and returned the expected 503, so successful live ingestion remains unverified. No OpenAI key was available. The SDK success case uses a mocked HTTP transport, and the live evaluation has no recorded results.

A Chromium smoke check loaded all six metric cards, changed the date range, triggered the missing-key error, and checked a 390-pixel viewport for horizontal overflow.
