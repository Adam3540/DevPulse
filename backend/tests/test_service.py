import asyncio
import json
import sys

import httpx
import pytest
from devpulse import db, github, insight
from devpulse.codex_cli import CodexCLI
from devpulse.config import Settings
from devpulse.domain import Period
from devpulse.fixture import demo
from devpulse.main import create_app
from devpulse.metrics import measure, midnight
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

DATES = {"start": "2026-01-19", "end": "2026-02-02"}


def test_codex_provider_uses_shared_validation(tmp_path, monkeypatch):
    calls = []

    async def run(self, instructions, packet, schema):
        calls.append(instructions)
        assert schema["additionalProperties"] is False
        if len(calls) == 1:
            return "{}"
        evidence = {item["id"]: item for item in json.loads(packet)}
        return json.dumps({
            "status": "insufficient_evidence",
            "observations": [
                {"id": key, "direction": insight.direction(insight.Evidence.model_validate(evidence[key]))}
                for key in ("cycle", "wait")
            ],
            "hypothesis": None,
            "limitation": "Cohort composition can vary.",
            "investigation": "Compare change types across cohorts.",
        })

    monkeypatch.setattr(CodexCLI, "run", run)
    app = create_app(Settings(
        _env_file=None,
        ai_provider="codex",
        codex_executable=sys.executable,
        openai_api_key=None,
        database_path=str(tmp_path / "codex.db"),
    ))
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/health").json()["ai_configured"] is True
        snap = client.get("/api/metrics", params=DATES).json()
        response = client.post("/api/insights", json={**DATES, "snapshot_id": snap["snapshot_id"]})
        assert response.status_code == 200, response.text
        assert response.json()["model"] == "codex"
        assert len(calls) == 2


@pytest.fixture
def api(tmp_path):
    app = create_app(
        Settings(
            _env_file=None,
            database_path=str(tmp_path / "api.db"),
            github_repo="pallets/click",
            github_token=None,
            openai_api_key=None,
            sync_days=28,
        )
    )
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def test_snapshot_contract(api):
    res = api.get("/api/metrics", params=DATES)
    assert res.status_code == 200
    body = {**DATES, "snapshot_id": res.json()["snapshot_id"]}
    assert api.post("/api/insights", json=body).json()["code"] == "missing_openai_key"
    assert api.get("/api/metrics", params=DATES).json() == res.json()
    info, rows = demo()
    db.replace(api.app.state.engine, info, rows[:-1])
    assert api.post("/api/insights", json=body).status_code == 409
    for row in rows:
        row.reviews = []
    db.replace(api.app.state.engine, info, rows)
    snap = api.get("/api/metrics", params=DATES).json()
    assessment = api.post("/api/insights", json={**DATES, "snapshot_id": snap["snapshot_id"]})
    assert assessment.status_code == 200
    assert assessment.json()["status"] == "insufficient_evidence"
    assert assessment.json()["model"] is None
    assert "0 of 28" in assessment.json()["narrative"]


@pytest.mark.parametrize(
    "params,code",
    [
        ({}, "invalid_request"),
        ({"start": "oops", "end": DATES["end"]}, "invalid_request"),
        ({"start": DATES["end"], "end": DATES["start"]}, "invalid_request"),
        ({"start": "2026-01-01", "end": "2026-01-11"}, "insufficient_data"),
    ],
)
def test_validation(api, params, code):
    r = api.get("/api/metrics", params=params)
    assert r.status_code == 422 and r.json()["code"] == code


def test_sync_rollback(api):
    previous = api.get("/api/metrics", params=DATES).json()
    calls = []

    def respond(req):
        calls.append(req.url.path)
        if req.url.path.endswith("/reviews"):
            return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"})
        from datetime import UTC, datetime, timedelta

        t = datetime.now(UTC) - timedelta(days=2)
        return httpx.Response(
            200,
            json=[
                {
                    "number": 1,
                    "user": None,
                    "created_at": t.isoformat(),
                    "updated_at": t.isoformat(),
                    "merged_at": t.isoformat(),
                }
            ],
        )

    api.app.state.gh = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(respond)
    )
    res = api.post("/api/sync")
    assert res.json()["code"] == "github_rate_limit" and res.headers["retry-after"] == "60"
    assert api.post("/api/sync").status_code == 503
    assert len(calls) == 2 and api.get("/api/metrics", params=DATES).json() == previous
    asyncio.run(api.app.state.gh.aclose())


def test_github_pagination():
    info, _ = demo()
    seen = []

    def respond(req):
        page = int(req.url.params["page"])
        seen.append((req.url.host, req.url.path, page))
        is_review = req.url.path.endswith("/reviews")
        stamp = "2026-01-12T00:00:00Z"
        item = {
            "number": page,
            "user": None,
            "created_at": stamp,
            "updated_at": stamp,
            "merged_at": stamp,
        }
        review = {
            "id": 10 * int(req.url.path.split("/")[-2]) + page if is_review else 0,
            "user": {"type": "Bot", "login": "app[bot]"},
            "state": "COMMENTED",
            "submitted_at": stamp,
        }
        return httpx.Response(
            200,
            json=[review if is_review else item],
            headers={"link": '<https://other.invalid/>; rel="next"'} if page == 1 else {},
        )

    async def run():
        async with httpx.AsyncClient(
            base_url="https://api.github.com", transport=httpx.MockTransport(respond)
        ) as c:
            return await github.fetch(c, "pallets/click", midnight(info.start), midnight(info.end))

    rows = asyncio.run(run())
    assert [p.number for p in rows] == [1, 2]
    assert all(len(p.reviews) == 2 and p.reviews[0].bot for p in rows)
    assert len(seen) == 6 and {host for host, _, _ in seen} == {"api.github.com"}


def snapshot():
    return measure(Period.model_validate(DATES), *demo())


def valid():
    return dict(
        status="hypothesis",
        observations=[
            {"id": "wait", "direction": "increased"},
            {"id": "concentration", "direction": "increased"},
        ],
        hypothesis="Could review routing delay feedback?",
        limitation="Draft time can affect observed wait.",
        investigation="Inspect draft transitions.",
    )


@pytest.mark.parametrize(
    "change",
    [
        {
            "observations": [
                {"id": "fake", "direction": "increased"},
                {"id": "wait", "direction": "increased"},
            ]
        },
        {
            "observations": [
                {"id": "wait", "direction": "decreased"},
                {"id": "cycle", "direction": "increased"},
            ]
        },
        {"synthesis": "Feedback took 44 hours."},
        {"hypothesis": "Could routing matter? The team fired its reviewers."},
        {"investigation": "Interview 44 reviewers."},
        {"status": "insufficient_evidence"},
    ],
)
def test_unsupported(change):
    with pytest.raises(ValueError):
        insight.resolve(snapshot(), insight.Reasoning.model_validate(valid() | change))


def test_strength_caps_and_server_evidence():
    from datetime import timedelta

    info, rows = demo()
    period = Period.model_validate(DATES)
    for row in rows:
        if row.merged >= midnight(period.start):
            for event in row.reviews:
                event.submitted = row.merged - timedelta(minutes=15)
    snap = measure(period, info, rows)
    r = insight.resolve(snap, insight.Reasoning.model_validate(valid()))
    assert r["confidence"] == 0.5 and "opposite" in r["confidence_basis"]
    assert r["evidence"] == [snap.evidence[2], snap.evidence[4]]


def test_small_sample_skips_model():
    info, _ = demo()
    r = asyncio.run(
        insight.generate(None, "model", measure(Period.model_validate(DATES), info, []))
    )
    assert r["hypothesis"] is None and r["confidence"] == 0


@pytest.mark.parametrize(
    "mode,code,count",
    [
        ("refused", "model_refusal", 1),
        ("partial", "model_incomplete", 1),
        ("missing", "invalid_insight", 2),
        ("malformed", "invalid_insight", 2),
    ],
)
def test_model_failures(api, mode, code, count):
    calls = []

    def reply(req):
        calls.append(req)
        partial = mode == "partial"
        content = (
            {"type": "refusal", "refusal": "Declined"}
            if mode == "refused"
            else {"type": "output_text", "text": "{", "annotations": []}
        )
        return httpx.Response(
            200,
            json={
                "id": "resp_test",
                "object": "response",
                "created_at": 1780000000,
                "model": "fixture",
                "status": "incomplete" if partial else "completed",
                "output": []
                if mode == "missing"
                else [
                    {
                        "id": "msg_test",
                        "type": "message",
                        "role": "assistant",
                        "status": "incomplete" if partial else "completed",
                        "content": [content],
                    }
                ],
            },
        )

    client = AsyncOpenAI(
        api_key="fixture",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply)),
    )
    api.app.state.ai = client
    try:
        res = api.post("/api/insights", json=DATES | {"snapshot_id": snapshot().snapshot_id})
        assert res.json()["code"] == code and len(calls) == count
    finally:
        asyncio.run(client.close())


@pytest.mark.parametrize(
    "status,code", [(401, "openai_auth"), (429, "openai_rate_limit"), (500, "openai_service")]
)
def test_real_sdk_error_mapping(api, status, code):
    def respond(req):
        return httpx.Response(status, json={"error": {"message": "test"}})

    client = AsyncOpenAI(
        api_key="fixture",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    api.app.state.ai = client
    res = api.post("/api/insights", json=DATES | {"snapshot_id": snapshot().snapshot_id})
    assert res.json()["code"] == code
    assert api.get("/api/metrics", params=DATES).status_code == 200
    asyncio.run(client.close())


@pytest.mark.parametrize("sparse_reviews", [False, True])
def test_sdk_success_cache_and_request_privacy(api, sparse_reviews):
    import json

    requests = []
    snap = snapshot()
    evidence = snap.evidence
    reply = valid()
    if sparse_reviews:
        info, rows = demo()
        for row in rows:
            row.reviews = []
        db.replace(api.app.state.engine, info, rows)
        snap = measure(Period.model_validate(DATES), info, rows)
        evidence = [e for e in snap.evidence if e.id in {"throughput", "cycle"}]
        reply = valid() | {
            "observations": [{"id": e.id, "direction": insight.direction(e)} for e in evidence],
            "hypothesis": "Could the mix of changes explain the shift in cycle time?",
            "limitation": "PR size is unavailable.",
            "investigation": "Compare PR sizes across periods.",
        }

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        return httpx.Response(
            200,
            json={
                "id": "resp_test",
                "object": "response",
                "created_at": 1780000000,
                "status": "completed",
                "model": "gpt-4.1-mini",
                "output": [
                    {
                        "id": "msg_test",
                        "type": "message",
                        "status": "completed",
                        "role": "assistant",
                        "content": [
                            {"type": "output_text", "text": json.dumps(reply), "annotations": []}
                        ],
                    }
                ],
                "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
            },
        )

    client = AsyncOpenAI(
        api_key="fixture",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    api.app.state.ai = client
    body = DATES | {"snapshot_id": snap.snapshot_id}
    for _ in range(2):
        r = api.post("/api/insights", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["snapshot_id"] == body["snapshot_id"]
        assert r.json()["usage"]["input_tokens"] == 100
        assert [item["id"] for item in r.json()["evidence"]] == [
            item["id"] for item in reply["observations"]
        ]
    assert len(requests) == 1
    payload = requests[0]
    assert payload["store"] is False and payload["text"]["format"]["strict"] is True
    assert json.loads(payload["input"]) == [e.model_dump() for e in evidence]
    asyncio.run(client.close())


def test_cross_origin_writes(api):
    assert api.post("/api/sync", headers={"Origin": "https://unrelated.example"}).status_code == 403


@pytest.mark.parametrize("path", ["/api/sync", "/api/insights"])
def test_concurrent_http_requests(api, path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    entered, release = Event(), Event()
    calls = []

    async def respond(req):
        calls.append(req.url.path)
        entered.set()
        assert await asyncio.to_thread(release.wait, 8)
        return (
            httpx.Response(200, json=[])
            if path == "/api/sync"
            else httpx.Response(429, json={"error": {"message": "limited"}})
        )

    transport = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(respond)
    )
    args = {}
    if path == "/api/sync":
        api.app.state.gh = transport
    else:
        api.app.state.ai = AsyncOpenAI(api_key="fixture", max_retries=0, http_client=transport)
        args = {"json": DATES | {"snapshot_id": snapshot().snapshot_id}}
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            first = worker.submit(api.post, path, **args)
            try:
                assert entered.wait(8)
                assert api.post(path, **args).status_code == 409
                assert api.get("/api/metrics", params=DATES).status_code == 200
            finally:
                release.set()
            assert first.result().status_code == (200 if path == "/api/sync" else 503)
            assert len(calls) == 1
    finally:
        asyncio.run(transport.aclose())


@pytest.mark.parametrize("out_of_order", [False, True])
def test_paged_sync_metrics_and_drift_rollback(api, out_of_order):
    from datetime import UTC, datetime, timedelta

    end = midnight(datetime.now(UTC).date())
    current = end - timedelta(days=2)
    old = end - timedelta(days=20)
    drift = False
    calls = []

    def pr(number, stamp, merged=True):
        return {
            "number": number,
            "user": {"login": "author", "type": "User"},
            "created_at": (stamp - timedelta(hours=8)).isoformat(),
            "updated_at": stamp.isoformat(),
            "merged_at": stamp.isoformat() if merged else None,
        }

    def respond(req):
        page = int(req.url.params["page"])
        calls.append((req.url.path, page))
        if req.url.path.endswith("/reviews"):
            assert req.url.path.endswith(("/10/reviews", "/12/reviews"))
            stamp = current if "/10/" in req.url.path else old
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 10 if "/10/" in req.url.path else 12,
                        "state": "APPROVED",
                        "submitted_at": (stamp - timedelta(hours=3)).isoformat(),
                        "user": {"login": "peer", "type": "User"},
                    }
                ],
            )
        assert dict(req.url.params)["sort"] == "updated" and req.url.params["direction"] == "desc"
        older = end - timedelta(days=100)
        if out_of_order and page == 3:
            return httpx.Response(200, json=[pr(12, old)])
        if page == 1:
            return httpx.Response(
                200,
                json=[pr(11, old, False), pr(10, current)]
                if out_of_order
                else [pr(10, current), pr(11, current, False)],
                headers={"link": '<https://api.github.com/next>; rel="next"'},
            )
        assert page == 2
        batch = (
            [pr(13, older), pr(9, current, False)] if out_of_order else [pr(12, old), pr(13, older)]
        )
        return httpx.Response(
            200,
            json=[pr(10, current)] if drift else batch,
            headers={"link": '<https://api.github.com/next>; rel="next"'},
        )

    api.app.state.gh = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(respond)
    )
    try:
        assert api.post("/api/sync").json()["source"] == "github"
        assert len(calls) == (5 if out_of_order else 4)
        params = {
            "start": (end - timedelta(days=14)).date().isoformat(),
            "end": end.date().isoformat(),
        }
        snap = api.get("/api/metrics", params=params).json()
        expected = {
            "throughput": 1,
            "cycle": 8,
            "wait": 5,
            "tail": 3,
            "coverage": 100,
            "concentration": 100,
        }
        assert {e["id"]: (e["current"], e["previous"]) for e in snap["evidence"]} == {
            key: (v, v) for key, v in expected.items()
        }
        drift = True
        assert api.post("/api/sync").json()["code"] == "github_page_drift"
        assert api.get("/api/metrics", params=params).json() == snap
    finally:
        asyncio.run(api.app.state.gh.aclose())


def test_many_merges_with_no_reviews_abstains():
    info, rows = demo()
    for row in rows:
        row.reviews = []
    snap = measure(Period.model_validate(DATES), info, rows)
    result = asyncio.run(insight.generate(None, "model", snap))
    assert result["status"] == "insufficient_evidence" and result["confidence"] == 0


def test_confirmed_facts_and_model_abstention():
    data = valid() | {"status": "insufficient_evidence", "hypothesis": None}
    result = insight.resolve(snapshot(), insight.Reasoning.model_validate(data))
    assert (
        result["narrative"]
        == "Median first-review wait increased. Reviewer concentration increased."
    )
    assert result["confidence"] == 0 and result["hypothesis"] is None


def test_sparse_review_coverage_lowers_evidence_strength():
    info, rows = demo()
    period = Period.model_validate(DATES)
    reviewed = 0
    for row in rows:
        if row.merged >= midnight(period.start) and row.reviews:
            reviewed += 1
            if reviewed > 4:
                row.reviews = []
    snap = measure(period, info, rows)
    data = valid() | {
        "observations": [
            {"id": "wait", "direction": "increased"},
            {"id": "coverage", "direction": "decreased"},
        ]
    }
    result = insight.resolve(snap, insight.Reasoning.model_validate(data))
    assert result["confidence"] == 0.25
    assert result["evidence"][0].current_n == 4


def test_demo_values_match_hand_count(api):
    rows = api.get("/api/metrics", params=DATES).json()["evidence"]
    expected = {
        "throughput": (28, 24),
        "cycle": (14.5, 25.5),
        "wait": (8, 19),
        "tail": (6.5, 7),
        "coverage": (100 * 24 / 28, 100 * 21 / 24),
        "concentration": (100 * 13 / 30, 100 * 18 / 26),
    }
    for e in rows:
        previous, current = expected[e["id"]]
        assert (e["previous"], e["current"], e["delta"]) == pytest.approx(
            (previous, current, current - previous)
        )
    assert len(rows) == len(expected)
