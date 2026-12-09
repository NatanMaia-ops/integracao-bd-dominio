"""Sonda opcional para medir o servidor sob carga (somente laboratório sintético).

Envolve `web.create_app()` sem alterá-lo: mede o atraso do event loop (amostra de 10 ms) e o tempo de
carga do snapshot (execução em `StoredSource.for_request` e total aguardado por `load_pinned`, o que
inclui fila do lock e troca de thread). Grava JSON em $IBD_PERF_STATS a cada 0,5 s.

Uso: uvicorn --factory --app-dir scripts/perf server_probe:create_app
"""

import asyncio
import json
import os
import threading
import time

from integracao_bd_dominio import stored_data, web

STATS = {"loop_lag_ms": [], "load_run_ms": [], "load_total_ms": []}
_started = threading.Event()
_original_for_request = stored_data.StoredSource.for_request
_original_threadpool = web.run_in_threadpool


def _timed_for_request(self):
    start = time.perf_counter()
    try:
        return _original_for_request(self)
    finally:
        STATS["load_run_ms"].append((time.perf_counter() - start) * 1e3)


async def _timed_threadpool(function, *args, **kwargs):
    if getattr(function, "__name__", "") != "load_pinned":
        return await _original_threadpool(function, *args, **kwargs)
    start = time.perf_counter()
    try:
        return await _original_threadpool(function, *args, **kwargs)
    finally:
        STATS["load_total_ms"].append((time.perf_counter() - start) * 1e3)


async def _sample_loop():
    while True:
        start = time.perf_counter()
        await asyncio.sleep(0.01)
        STATS["loop_lag_ms"].append(max(0.0, (time.perf_counter() - start - 0.01) * 1e3))


def _dump(path):
    while True:
        time.sleep(0.5)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({key: list(value) for key, value in STATS.items()}, handle)


def create_app():
    stored_data.StoredSource.for_request = _timed_for_request
    web.run_in_threadpool = _timed_threadpool
    app = web.create_app()
    path = os.environ.get("IBD_PERF_STATS")
    if path:
        threading.Thread(target=_dump, args=(path,), daemon=True).start()

    async def probe(scope, receive, send):
        if not _started.is_set():
            _started.set()
            asyncio.get_running_loop().create_task(_sample_loop())
        await app(scope, receive, send)

    return probe
