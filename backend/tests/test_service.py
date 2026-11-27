import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from devpulse import db, github, insight
from devpulse.config import Settings
from devpulse.domain import Period
from devpulse.fixture import demo
from devpulse.main import create_app
from devpulse.metrics import measure, midnight
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

DATES = {"start": "2026-01-19", "end": "2026-02-02"}


@pytest.fixture
def api(tmp_path):
    app = create_app(
        Settings(database_path=str(tmp_path / "api.db"), openai_api_key=None, github_token=None)
    )
    with TestClient(app) as client:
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
    assert api.post("/api/sync").json()["code"] == "github_rate_limit"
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
            "id": page,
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
        synthesis="Review activity became more concentrated as feedback slowed.",
        hypothesis="Review routing may delay feedback.",
        confidence=0.95,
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
        {"confidence": 1.1},
        {"status": "insufficient_evidence"},
    ],
)
def test_unsupported(change):
    with pytest.raises(ValueError):
        insight.resolve(snapshot(), insight.Reasoning.model_validate(valid() | change))


def test_strength_caps_and_server_evidence():
    snap = snapshot()
    snap.evidence[3].delta = -1
    r = insight.resolve(snap, insight.Reasoning.model_validate(valid()))
    assert r["confidence"] <= 0.5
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
    response = SimpleNamespace(
        status="incomplete" if mode == "partial" else "completed",
        output_parsed=None,
        output=[SimpleNamespace(type="message", content=[SimpleNamespace(type="refusal")])]
        if mode == "refused"
        else [],
    )
    parse = AsyncMock(
        return_value=response, side_effect=ValueError() if mode == "malformed" else None
    )
    api.app.state.ai = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    res = api.post("/api/insights", json=DATES | {"snapshot_id": snapshot().snapshot_id})
    assert res.json()["code"] == code and parse.await_count == count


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


def test_sdk_success_cache_and_request_privacy(api):
    import json

    requests = []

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
                            {"type": "output_text", "text": json.dumps(valid()), "annotations": []}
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
    body = DATES | {"snapshot_id": snapshot().snapshot_id}
    for _ in range(2):
        r = api.post("/api/insights", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["snapshot_id"] == body["snapshot_id"]
        assert r.json()["usage"]["input_tokens"] == 100
        assert r.json()["evidence"][0]["current"] == snapshot().evidence[2].current
    assert len(requests) == 1
    payload = requests[0]
    assert payload["store"] is False and payload["text"]["format"]["strict"] is True
    assert json.loads(payload["input"]) == [e.model_dump() for e in snapshot().evidence]
    asyncio.run(client.close())


def test_cross_origin_writes_and_overlapping_sync(api):
    assert api.post("/api/sync", headers={"Origin": "https://unrelated.example"}).status_code == 403
    asyncio.run(api.app.state.lock.acquire())
    try:
        assert api.post("/api/sync").status_code == 409
    finally:
        api.app.state.lock.release()
