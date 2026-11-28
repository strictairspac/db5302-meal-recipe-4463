"""Durable sharing of path expansions across concurrent batches.

A ``recipe_expansions`` row is the single source of truth for one fingerprint.
Runs either join an existing expansion or create one, and wait (without
blocking a worker thread) until a shared walk finishes. Attempt tokens fence
off late results from a crashed predecessor so withdrawn or retried runs never
receive an evidence row.
"""

import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.config.settings import cache, engine
from src.constants.workflow import ExpansionStatus, Status
from src.models.tables import audit, cases, expansions, runs
from src.services import domain
from src.utils.time import utc_time


def _wake_worker():
    try:
        cache.lpush('worker:wake', 'queued')
        cache.ltrim('worker:wake', 0, 99)
    except Exception:
        # The database queue is polled even if Redis is unavailable.
        pass

# A walk that has not refreshed its started_at within this window is treated
# as interrupted and may be claimed again by another worker.
STALE_SECONDS = 600


def _fingerprint_for_case(case_row):
    prepared = domain._prepare(case_row["payload"])
    return domain.expansion_fingerprint(prepared)


def attach_run(conn, run_id):
    """Point a run at the expansion matching its case, creating it if needed.

    Returns ``(expansion_id, status, token)``. A non-null token means this run
    created the expansion and is responsible for running the shared walk; a
    null token means it joined an existing (running, complete or failed) one.
    """
    run = conn.execute(select(runs).where(runs.c.id == run_id)).mappings().first()
    case_row = conn.execute(
        select(cases).where(cases.c.id == run.case_id)
    ).mappings().first()
    fingerprint = _fingerprint_for_case(case_row)

    existing = conn.execute(
        select(expansions).where(expansions.c.fingerprint == fingerprint)
    ).mappings().first()
    if existing is not None:
        conn.execute(runs.update().where(runs.c.id == run_id)
                     .values(expansion_id=existing.id))
        return existing.id, existing.status, None

    token = str(uuid.uuid4())
    now = utc_time()
    try:
        expansion_id = conn.execute(
            expansions.insert().values(fingerprint=fingerprint,
                                       status=ExpansionStatus.RUNNING,
                                       attempt_token=token, started_at=now)
        ).inserted_primary_key[0]
    except IntegrityError:
        # A concurrent worker won the unique-fingerprint race: join its row.
        existing = conn.execute(
            select(expansions).where(expansions.c.fingerprint == fingerprint)
        ).mappings().first()
        conn.execute(runs.update().where(runs.c.id == run_id)
                     .values(expansion_id=existing.id))
        return existing.id, existing.status, None
    conn.execute(runs.update().where(runs.c.id == run_id)
                 .values(expansion_id=expansion_id))
    return expansion_id, ExpansionStatus.RUNNING, token


def claim_stale_expansion(conn, expansion_id):
    """Take over an interrupted expansion; return an attempt token or None."""
    row = conn.execute(
        select(expansions).where(expansions.c.id == expansion_id,
                                 expansions.c.status == ExpansionStatus.RUNNING)
        .with_for_update(skip_locked=True)
    ).mappings().first()
    if row is None or row["started_at"] >= utc_time(-STALE_SECONDS):
        return None
    token = str(uuid.uuid4())
    conn.execute(expansions.update().where(expansions.c.id == expansion_id)
                 .values(attempt_token=token, started_at=utc_time()))
    return token


def publish_expansion(expansion_id, token, result):
    """Store a finished walk. Late tokens from a dead attempt are ignored."""
    with engine.begin() as conn:
        count = conn.execute(
            expansions.update().where(
                expansions.c.id == expansion_id,
                expansions.c.attempt_token == token,
                expansions.c.status == ExpansionStatus.RUNNING,
            ).values(status=ExpansionStatus.COMPLETE, finished_at=utc_time(),
                     result=result, error=None)
        ).rowcount
    if count:
        _wake_worker()
    return bool(count)


def fail_expansion(expansion_id, token, message):
    with engine.begin() as conn:
        count = conn.execute(
            expansions.update().where(
                expansions.c.id == expansion_id,
                expansions.c.attempt_token == token,
                expansions.c.status == ExpansionStatus.RUNNING,
            ).values(status=ExpansionStatus.FAILED, finished_at=utc_time(),
                     error=message[:500])
        ).rowcount
    if count:
        _wake_worker()


def get_expansion(expansion_id):
    with engine.connect() as conn:
        row = conn.execute(select(expansions).where(
            expansions.c.id == expansion_id)).mappings().first()
        return dict(row) if row is not None else None


def cancel_run(run_id, actor):
    """撤回 a batch that has not produced evidence yet."""
    with engine.begin() as conn:
        run = conn.execute(select(runs).where(runs.c.id == run_id)
                           .with_for_update()).mappings().first()
        if run is None:
            raise HTTPException(404, '找不到该记录')
        if run["status"] in (Status.COMPLETE, Status.CANCELLED):
            raise HTTPException(409, '该批次已结束，不能撤回。')
        conn.execute(runs.update().where(runs.c.id == run_id).values(
            status=Status.CANCELLED, finished_at=utc_time(), attempt_token=None))
        conn.execute(audit.insert().values(actor=actor, action='cancel',
                                           reference=str(run_id), created_at=utc_time()))
        return dict(conn.execute(select(runs).where(runs.c.id == run_id)).mappings().first())
