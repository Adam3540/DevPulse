from datetime import UTC, datetime, timedelta

import pytest
from devpulse import db
from devpulse.domain import Period, Pull, Review
from devpulse.fixture import demo
from devpulse.metrics import measure, summarize
from sqlalchemy.exc import IntegrityError

period = Period.model_validate({"start": "2026-01-19", "end": "2026-02-02"})


def test_qualifying_reviews_and_distinct_denominators():
    start = datetime(2026, 1, 19, tzinfo=UTC)

    def review(id, name, hours, state="APPROVED", bot=False):
        return Review(
            id=id, reviewer=name, submitted=start + timedelta(hours=hours), state=state, bot=bot
        )

    events = [
        review(1, "a", 1),
        review(2, "robot", 1, bot=True),
        review(3, "b", 1, "DISMISSED"),
        review(4, "Beta", 2),
        review(5, "beta", 3),
        review(6, "c", 9),
        review(7, "d", 10),
        review(8, "e", 30),
    ]
    p = Pull(
        number=1, author="A", created=start, merged=start + timedelta(hours=12), reviews=events
    )
    other = p.model_copy(update={"number": 2, "merged": start + timedelta(hours=20), "reviews": []})
    assert summarize([p, other]) == {
        "throughput": (2, 2),
        "cycle": (16, 2),
        "wait": (2, 1),
        "tail": (10, 1),
        "coverage": (50, 2),
        "concentration": (75, 4),
    }
    assert summarize([])["coverage"] == (None, 0)
    assert summarize([other])["wait"] == (None, 0)


def test_boundaries_and_empty_cohort():
    info, rows = demo()
    moments = ["2026-01-04", "2026-01-05", "2026-01-19", "2026-02-02"]
    data = [
        rows[0].model_copy(
            update={
                "merged": datetime.fromisoformat(d).replace(tzinfo=UTC),
                "created": datetime.fromisoformat(d).replace(tzinfo=UTC)
                - timedelta(hours=index + 1),
                "reviews": [],
            }
        )
        for index, d in enumerate(moments)
    ]
    e = measure(period, info, data).evidence[0]
    assert (e.current, e.previous) == (1, 1)
    cycle = measure(period, info, data).evidence[1]
    assert (cycle.current, cycle.previous) == (3, 2)
    assert measure(period, info, []).evidence[1].delta is None


def test_refresh_idempotent_and_transactional(tmp_path):
    engine = db.connect(str(tmp_path / "test.db"))
    info, rows = demo()
    for _ in range(2):
        db.replace(engine, info, rows)
    original = db.read(engine, period)
    assert len(original[1]) == len(rows)
    with pytest.raises(IntegrityError):
        db.replace(engine, info, rows + [rows[0]])
    assert db.read(engine, period) == original
    engine.dispose()
