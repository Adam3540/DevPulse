from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    select,
)

from .domain import Coverage, Period, Problem, Pull, Review
from .metrics import midnight

meta = MetaData()
pulls = Table(
    "pulls",
    meta,
    Column("number", Integer, primary_key=True),
    Column("author", String),
    Column("created", Integer, nullable=False),
    Column("merged", Integer, nullable=False, index=True),
)
reviews = Table(
    "reviews",
    meta,
    Column("id", Integer, primary_key=True),
    Column("number", ForeignKey("pulls.number"), nullable=False, index=True),
    Column("reviewer", String),
    Column("bot", Integer),
    Column("state", String),
    Column("submitted", Integer),
)
dataset = Table(
    "dataset", meta, Column("id", Integer, primary_key=True), Column("coverage", String)
)


def connect(path: str) -> Engine:
    engine = create_engine("sqlite:///" + path)
    meta.create_all(engine)
    return engine


def replace(engine: Engine, info: Coverage, data: list[Pull], *, only_if_empty=False):
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        if only_if_empty and conn.execute(select(dataset.c.id)).first():
            return
        for table in (reviews, pulls, dataset):
            conn.execute(table.delete())
        if data:
            conn.execute(
                pulls.insert(),
                [
                    dict(
                        number=p.number,
                        author=p.author,
                        created=int(p.created.timestamp()),
                        merged=int(p.merged.timestamp()),
                    )
                    for p in data
                ],
            )
        rows = [
            dict(
                id=r.id,
                number=p.number,
                reviewer=r.reviewer,
                bot=r.bot,
                state=r.state,
                submitted=int(r.submitted.timestamp()) if r.submitted else None,
            )
            for p in data
            for r in p.reviews
        ]
        if rows:
            conn.execute(reviews.insert(), rows)
        conn.execute(dataset.insert().values(id=1, coverage=info.model_dump_json()))


def read(engine: Engine, period: Period | None = None) -> tuple[Coverage, list[Pull]]:
    with engine.connect() as conn:
        conn.exec_driver_sql("BEGIN")
        raw = conn.execute(select(dataset.c.coverage)).scalar_one_or_none()
        if not raw:
            raise Problem(503, "empty_store", "Initialize the dataset first.")
        info = Coverage.model_validate_json(raw)
        if period is None:
            return info, []
        bounds = (
            pulls.c.merged >= midnight(period.prior).timestamp(),
            pulls.c.merged < midnight(period.end).timestamp(),
        )
        records = {
            p.number: Pull(
                number=p.number,
                author=p.author,
                created=datetime.fromtimestamp(p.created, UTC),
                merged=datetime.fromtimestamp(p.merged, UTC),
                reviews=[],
            )
            for p in conn.execute(select(pulls).where(*bounds))
        }
        for r in conn.execute(select(reviews).join(pulls).where(*bounds)):
            records[r.number].reviews.append(
                Review(
                    id=r.id,
                    reviewer=r.reviewer,
                    bot=r.bot,
                    state=r.state,
                    submitted=datetime.fromtimestamp(r.submitted, UTC)
                    if r.submitted is not None
                    else None,
                )
            )
    return info, list(records.values())
