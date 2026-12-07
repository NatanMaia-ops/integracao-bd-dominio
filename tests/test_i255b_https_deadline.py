import multiprocessing
import os
import time

import pytest

from integracao_bd_dominio import https_client


def worker_ok(conn):
    conn.send_bytes(b'published')
    conn.close()


def worker_block(conn):
    time.sleep(10)
    conn.send_bytes(b'published')


def worker_crash(conn):
    os._exit(7)


def test_spawn_result():
    assert https_client._supervise(worker_ok, (), 5) == 'published'


def test_spawn_timeout_and_no_residual_child():
    before = {p.pid for p in multiprocessing.active_children()}
    start = time.monotonic()
    with pytest.raises(https_client.DeliveryError):
        https_client._supervise(worker_block, (), 0.5)
    elapsed = time.monotonic() - start
    print(f' prazo=0.5s observado={elapsed:.3f}s')
    assert elapsed < 5
    assert {p.pid for p in multiprocessing.active_children()} <= before


def test_spawn_crash_sanitized():
    with pytest.raises(https_client.DeliveryError, match='não confirmada'):
        https_client._supervise(worker_crash, (), 5)


@pytest.mark.parametrize('value', [True, 0, -1, float('inf'), float('nan'), 301, '1'])
def test_global_deadline_validation(value):
    with pytest.raises(ValueError):
        https_client.send(None, url='', sender_id='', key_id='', secret=b'', global_timeout=value)


def worker_invalid(conn):
    conn.send_bytes(b'private details')


def worker_empty(conn):
    conn.close()


@pytest.mark.parametrize('worker', [worker_invalid, worker_empty])
def test_missing_or_invalid_result_is_sanitized(worker):
    with pytest.raises(https_client.DeliveryError) as error:
        https_client._supervise(worker, (), 5)
    assert 'private details' not in str(error.value)
