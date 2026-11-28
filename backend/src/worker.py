import logging
from pathlib import Path
from threading import Event, Thread
from time import sleep

from sqlalchemy import update

from src.config.settings import ARTIFACTS, cache, engine
from src.constants.workflow import ExpansionStatus, Status
from src.models.tables import runs
from src.services import domain, expansions as expansion_service
from src.services.workflow import claim, finish
from src.utils.time import utc_time

# Backoff after parking a run on an in-progress shared expansion. The publish
# step pushes a Redis wake, this only guards against a missed wake signal.
PARK_BACKOFF_SECONDS = 1

HEARTBEAT = Path(ARTIFACTS) / 'worker-heartbeat'
Path(ARTIFACTS).mkdir(parents=True, exist_ok=True)


class WaitingForExpansion(Exception):
    """The run's shared path expansion is still running in another worker."""


class ExpansionFailedFast(Exception):
    """A shared expansion already failed deterministically; fail this run."""


def heartbeat(stop):
    while not stop.is_set():
        HEARTBEAT.touch()
        stop.wait(2)


def _park_waiting(run_id, token):
    """Release the worker slot while the shared walk is still in progress.

    The token-guarded update means a run that was withdrawn in the meantime
    stays cancelled instead of being moved back to WAITING.
    """
    with engine.begin() as conn:
        conn.execute(update(runs).where(runs.c.id == run_id,
                                        runs.c.attempt_token == token,
                                        runs.c.status == Status.RUNNING)
                     .values(status=Status.WAITING))


def process_run(run_id, token, payload):
    """Resolve the shared expansion, then assemble this batch's own 备料单."""
    prepared = domain._prepare(payload)

    with engine.begin() as conn:
        attach = expansion_service.attach_run(conn, run_id)
    expansion_id, state, expansion_token = attach

    if expansion_token is not None:
        # This run created the expansion and is responsible for the walk.
        try:
            result = domain.expand_recipe_paths(prepared, engine)
            if not expansion_service.publish_expansion(expansion_id, expansion_token, result):
                # A takeover already happened; this attempt's walk is stale.
                raise WaitingForExpansion
        except (ValueError, KeyError, TypeError):
            expansion_service.fail_expansion(expansion_id, expansion_token,
                                             '共用展算失败，请修正配方后重新提交。')
            raise
        expansion = result
    else:
        record = expansion_service.get_expansion(expansion_id)
        if record["status"] == ExpansionStatus.FAILED:
            raise ExpansionFailedFast(record["error"] or '共用展算失败，请修正配方后重新提交。')
        if record["status"] == ExpansionStatus.RUNNING:
            takeover = None
            if record["started_at"] < utc_time(-expansion_service.STALE_SECONDS):
                with engine.begin() as conn:
                    takeover = expansion_service.claim_stale_expansion(conn, expansion_id)
            if takeover is None:
                _park_waiting(run_id, token)
                # No immediate wake: parked runs are reclaimed only after the
                # shared walk publishes (which pushes a wake) or on poll timeout.
                raise WaitingForExpansion
            try:
                result = domain.expand_recipe_paths(prepared, engine)
                if not expansion_service.publish_expansion(expansion_id, takeover, result):
                    raise WaitingForExpansion
            except (ValueError, KeyError, TypeError) as exc:
                expansion_service.fail_expansion(expansion_id, takeover, str(exc))
                raise
            expansion = result
        else:
            expansion = record["result"]

    # Each batch keeps its own stock, packaging and therefore its own 备料单.
    return domain.assemble_report(payload, expansion)


def work():
    HEARTBEAT.unlink(missing_ok=True)
    while True:
        try:
            job = claim()
            HEARTBEAT.touch()
            if not job:
                cache.brpop('worker:wake', timeout=1)
                continue
            run_id, token, payload = job
            stop = Event()
            thread = Thread(target=heartbeat, args=(stop,), daemon=True)
            thread.start()
            try:
                try:
                    result = process_run(run_id, token, payload)
                except WaitingForExpansion:
                    sleep(PARK_BACKOFF_SECONDS)
                    continue
                except ExpansionFailedFast as exc:
                    finish(run_id, token, error=str(exc)[:500])
                    continue
                finish(run_id, token, result=result)
            except (ValueError, KeyError, TypeError) as exc:
                finish(run_id, token, error=str(exc)[:500])
            except Exception:
                logging.exception('Domain run failed: %s', run_id)
                finish(run_id, token, error='后台执行失败，请检查输入或查看 worker 日志。')
            finally:
                stop.set()
                thread.join()
        except Exception:
            logging.exception('Worker loop failure')


if __name__ == '__main__':
    work()
