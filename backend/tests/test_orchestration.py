import copy

import pytest
from sqlalchemy import select

from src.config.settings import engine
from src.constants.workflow import ExpansionStatus, Status
from src.models.tables import cases, evidence, expansions, runs
from src.services import domain, expansions as expansion_service, workflow
from src import worker as worker_module
from src.utils.time import utc_time


def create_case(payload, title='case'):
    return workflow.make_case(title, payload, 'operator')


def enqueue(case_id):
    return workflow.enqueue(case_id, 'operator')


def fetch_run(run_id):
    with engine.connect() as conn:
        return dict(conn.execute(select(runs).where(runs.c.id == run_id)).mappings().first())


def fetch_expansion(expansion_id):
    with engine.connect() as conn:
        return dict(conn.execute(select(expansions).where(expansions.c.id == expansion_id)).mappings().first())


def test_identical_batches_share_one_expansion_and_get_own_evidence(sample):
    case_a = create_case(sample, '午餐 A')
    run_a = enqueue(case_a['id'])
    job_a = workflow.claim()
    assert job_a[0] == run_a['id']
    report_a = worker_module.process_run(*job_a)
    assert workflow.finish(*job_a[:2], result=report_a) is True

    other = copy.deepcopy(sample)
    other['batch'] = '砚街食堂 11月21日晚餐'
    other['ingredients'][0]['stock'] = 5
    case_b = create_case(other, '晚餐 B')
    run_b = enqueue(case_b['id'])
    job_b = workflow.claim()
    report_b = worker_module.process_run(*job_b)
    workflow.finish(*job_b[:2], result=report_b)

    row_a, row_b = fetch_run(run_a['id']), fetch_run(run_b['id'])
    assert row_a['status'] == Status.COMPLETE
    assert row_b['status'] == Status.COMPLETE
    assert row_a['expansion_id'] == row_b['expansion_id']
    assert fetch_expansion(row_a['expansion_id'])['status'] == ExpansionStatus.COMPLETE

    evidence_a = workflow.evidence_for_run(run_a['id'])
    evidence_b = workflow.evidence_for_run(run_b['id'])
    assert evidence_a['id'] != evidence_b['id']
    m01_a = next(row for row in evidence_a['report']['sections'][0]['rows'] if row['原料编号'] == 'M01')
    m01_b = next(row for row in evidence_b['report']['sections'][0]['rows'] if row['原料编号'] == 'M01')
    assert m01_a['可用库存'] == '15'
    assert m01_b['可用库存'] == '5'
    assert m01_a['需求量'] == m01_b['需求量'] == '25.49'


def test_changed_ratio_creates_a_separate_expansion(sample):
    first = create_case(sample)
    run_first = enqueue(first['id'])
    job_first = workflow.claim()
    workflow.finish(*job_first[:2], result=worker_module.process_run(*job_first))

    changed = copy.deepcopy(sample)
    changed['components'][0]['qty'] = 0.2
    second = create_case(changed)
    run_second = enqueue(second['id'])
    job_second = workflow.claim()
    workflow.finish(*job_second[:2], result=worker_module.process_run(*job_second))

    assert fetch_run(run_first['id'])['expansion_id'] != fetch_run(run_second['id'])['expansion_id']
    with engine.connect() as conn:
        assert conn.execute(select(expansions)).mappings().all().__len__() == 2


def test_waiting_run_keeps_queue_order_and_completes_after_shared_walk(sample):
    case_a = create_case(sample, 'A')
    run_a = enqueue(case_a['id'])
    case_b = create_case(copy.deepcopy(sample), 'B')
    run_b = enqueue(case_b['id'])

    job_a = workflow.claim()
    # Attach run A to a fresh expansion but keep the walk itself unfinished,
    # so run B deterministically observes an in-progress shared expansion.
    with engine.begin() as conn:
        expansion_id, state, token = expansion_service.attach_run(conn, run_a['id'])
    assert state == ExpansionStatus.RUNNING

    job_b = workflow.claim()
    with pytest.raises(worker_module.WaitingForExpansion):
        worker_module.process_run(*job_b)
    assert fetch_run(run_b['id'])['status'] == Status.WAITING
    assert fetch_run(run_b['id'])['expansion_id'] == expansion_id

    prepared = domain._prepare(sample)
    result = domain.expand_recipe_paths(prepared, engine)
    assert expansion_service.publish_expansion(expansion_id, token, result) is True
    workflow.finish(*job_a[:2], result=domain.assemble_report(sample, result))

    job_b_again = workflow.claim()
    assert job_b_again[0] == run_b['id']
    report_b = worker_module.process_run(*job_b_again)
    workflow.finish(*job_b_again[:2], result=report_b)
    assert fetch_run(run_b['id'])['status'] == Status.COMPLETE
    assert workflow.evidence_for_run(run_b['id'])['report']['summary'] == report_b['summary']


def test_cancelled_run_never_produces_evidence(sample):
    case = create_case(sample)
    run = enqueue(case['id'])
    job = workflow.claim()

    with pytest.raises(worker_module.WaitingForExpansion):
        # Simulate a parked waiting run, then withdraw it.
        worker_module._park_waiting(job[0], job[1])
        raise worker_module.WaitingForExpansion

    cancelled = expansion_service.cancel_run(run['id'], 'operator')
    assert cancelled['status'] == Status.CANCELLED

    with engine.connect() as conn:
        assert conn.execute(select(evidence).where(evidence.c.run_id == run['id'])).mappings().first() is None
    with pytest.raises(Exception):
        workflow.evidence_for_run(run['id'])

    # A late answer from the old attempt must be fenced off.
    assert workflow.finish(*job[:2], result={'late': True}) is False
    assert fetch_run(run['id'])['status'] == Status.CANCELLED
    with engine.connect() as conn:
        assert conn.execute(select(evidence).where(evidence.c.run_id == run['id'])).mappings().first() is None


def test_cancel_complete_run_is_rejected(sample):
    case = create_case(sample)
    run = enqueue(case['id'])
    job = workflow.claim()
    workflow.finish(*job[:2], result=worker_module.process_run(*job))
    with pytest.raises(Exception):
        expansion_service.cancel_run(run['id'], 'operator')


def test_interrupted_expansion_is_taken_over_and_stale_result_dropped(sample):
    case = create_case(sample)
    run = enqueue(case['id'])
    job = workflow.claim()

    prepared = domain._prepare(sample)
    with engine.begin() as conn:
        expansion_id, state, token = expansion_service.attach_run(conn, run['id'])
    assert state == ExpansionStatus.RUNNING

    # Simulate an interrupted worker: expansion stays RUNNING with an old timestamp.
    with engine.begin() as conn:
        conn.execute(expansions.update().where(expansions.c.id == expansion_id)
                     .values(started_at=utc_time(-900)))

    # A second run arrives, finds the stale walk and takes it over.
    case_b = create_case(copy.deepcopy(sample), 'takeover')
    run_b = enqueue(case_b['id'])
    job_b = workflow.claim()
    report_b = worker_module.process_run(*job_b)
    workflow.finish(*job_b[:2], result=report_b)

    record = fetch_expansion(expansion_id)
    assert record['status'] == ExpansionStatus.COMPLETE

    # The dead attempt's late result must not overwrite the completed walk.
    late = domain.expand_recipe_paths(prepared, engine)
    assert expansion_service.publish_expansion(expansion_id, token, late) is False
    assert fetch_expansion(expansion_id)['status'] == ExpansionStatus.COMPLETE
    assert fetch_run(run_b['id'])['status'] == Status.COMPLETE


def test_stale_running_run_is_reclaimed_with_new_token(sample):
    case = create_case(sample)
    run = enqueue(case['id'])
    first = workflow.claim()
    with engine.begin() as conn:
        conn.execute(runs.update().where(runs.c.id == run['id'])
                     .values(started_at=utc_time(-900)))
    second = workflow.claim()
    assert second[0] == run['id']
    assert second[1] != first[1]
    assert workflow.finish(*first[:2], result={'late': True}) is False
    workflow.finish(*second[:2], result=worker_module.process_run(*second))
    assert fetch_run(run['id'])['status'] == Status.COMPLETE


def test_failed_shared_expansion_fails_every_waiting_run(sample):
    case_a = create_case(sample)
    run_a = enqueue(case_a['id'])
    job_a = workflow.claim()
    with engine.begin() as conn:
        expansion_id, _, token = expansion_service.attach_run(conn, run_a['id'])
    expansion_service.fail_expansion(expansion_id, token, '配方展开超过 20000 条记录')

    case_b = create_case(copy.deepcopy(sample))
    run_b = enqueue(case_b['id'])
    job_b = workflow.claim()
    with pytest.raises(worker_module.ExpansionFailedFast):
        worker_module.process_run(*job_b)
    workflow.finish(*job_b[:2], error='共用展算失败，请修正配方后重新提交。')
    assert fetch_run(run_b['id'])['status'] == Status.FAILED


def test_queued_run_is_claimed_before_parked_waiting_run(sample):
    # A waiting run parked on an unfinished expansion must not cut ahead of a
    # freshly queued batch, otherwise it would spin and starve the queue.
    case_a = create_case(sample, 'A')
    run_a = enqueue(case_a['id'])
    job_a = workflow.claim()
    with engine.begin() as conn:
        expansion_id, _, token = expansion_service.attach_run(conn, run_a['id'])

    case_b = create_case(copy.deepcopy(sample), 'B')
    run_b = enqueue(case_b['id'])
    job_b = workflow.claim()
    with pytest.raises(worker_module.WaitingForExpansion):
        worker_module.process_run(*job_b)
    assert fetch_run(run_b['id'])['status'] == Status.WAITING

    case_c = create_case(copy.deepcopy(sample), 'C')
    run_c = enqueue(case_c['id'])
    next_job = workflow.claim()
    assert next_job[0] == run_c['id'], 'newly queued run must be served before the parked one'
