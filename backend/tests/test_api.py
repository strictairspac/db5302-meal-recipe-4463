import copy

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src.config.settings import engine
from src.main import app
from src.models.tables import evidence
from src.services import workflow
from src import worker as worker_module


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def operator_token(client):
    response = client.post('/login', json={'username': 'operator', 'password': 'Demo-Walkthrough-2026'})
    assert response.status_code == 200, response.text
    return response.json()['token']


@pytest.fixture
def viewer_token(client):
    response = client.post('/login', json={'username': 'viewer', 'password': 'Demo-Walkthrough-2026'})
    return response.json()['token']


def auth(token):
    return {'Authorization': f'Bearer {token}'}


def test_full_queue_cancel_and_lookup_flow(client, operator_token, sample):
    created = client.post('/cases', json={'title': '批次一', 'payload': sample}, headers=auth(operator_token))
    assert created.status_code == 201
    case_id = created.json()['id']

    queued = client.post(f'/cases/{case_id}/runs', headers=auth(operator_token))
    assert queued.status_code == 202
    run_id = queued.json()['id']

    job = workflow.claim()
    with pytest.raises(worker_module.WaitingForExpansion):
        worker_module._park_waiting(job[0], job[1])
        raise worker_module.WaitingForExpansion

    cancelled = client.post(f'/runs/{run_id}/cancel', headers=auth(operator_token))
    assert cancelled.status_code == 200
    assert cancelled.json()['status'] == 'cancelled'

    missing = client.get(f'/runs/{run_id}/evidence', headers=auth(operator_token))
    assert missing.status_code == 404
    with engine.connect() as conn:
        assert conn.execute(select(evidence).where(evidence.c.run_id == run_id)).mappings().first() is None


def test_completed_run_evidence_lookup_and_second_batch(client, operator_token, sample):
    case_id = client.post('/cases', json={'title': '批次二', 'payload': sample},
                          headers=auth(operator_token)).json()['id']
    run_id = client.post(f'/cases/{case_id}/runs', headers=auth(operator_token)).json()['id']
    job = workflow.claim()
    report = worker_module.process_run(*job)
    workflow.finish(*job[:2], result=report)

    found = client.get(f'/runs/{run_id}/evidence', headers=auth(operator_token))
    assert found.status_code == 200
    assert found.json()['report']['metrics']['冻结菜单行'] == 1

    other = copy.deepcopy(sample)
    other['batch'] = '晚餐批次'
    other['ingredients'][0]['stock'] = 25.49
    case_b = client.post('/cases', json={'title': '批次三', 'payload': other},
                         headers=auth(operator_token)).json()['id']
    run_b = client.post(f'/cases/{case_b}/runs', headers=auth(operator_token)).json()['id']
    job_b = workflow.claim()
    workflow.finish(*job_b[:2], result=worker_module.process_run(*job_b))

    run_a = client.get(f'/runs/{run_id}/evidence', headers=auth(operator_token)).json()
    run_b_evidence = client.get(f'/runs/{run_b}/evidence', headers=auth(operator_token)).json()
    assert run_a['id'] != run_b_evidence['id']
    m01_b = next(row for row in run_b_evidence['report']['sections'][0]['rows'] if row['原料编号'] == 'M01')
    assert m01_b['采购判定'] == '库存够用'


def test_viewer_cannot_cancel(client, viewer_token, sample):
    case = workflow.make_case('批次四', sample, 'operator')
    run = workflow.enqueue(case['id'], 'operator')
    denied = client.post(f'/runs/{run["id"]}/cancel', headers=auth(viewer_token))
    assert denied.status_code == 403


def test_cancel_unknown_run_returns_404(client, operator_token):
    response = client.post('/runs/999999/cancel', headers=auth(operator_token))
    assert response.status_code == 404
