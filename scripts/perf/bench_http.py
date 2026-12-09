"""Benchmark HTTP do painel com a baseline sintética (laboratório local, loopback, sem dados reais).

Modos (JSON em --out ou stdout):
  inproc  TestClient em processo; p50/p95 por rota e tamanho da resposta.
  closed  N conexões simultâneas em malha fechada contra um uvicorn local (vazão máxima).
  open    taxa de chegada fixa (malha aberta; latência medida desde o instante agendado, sem
          omissão coordenada) com sonda de loop lag e do tempo de carga do snapshot.

Compare duas árvores com --src (ex.: `git archive <commit> src | tar -x -C DIR`) e os mesmos dados:
  python scripts/perf/synthetic_baseline.py --out DADOS --snapshot-version 3
  python scripts/perf/bench_http.py --src DIR/src --data DADOS --label antes --mode open --out antes.json
  python scripts/perf/compare.py antes.json depois.json
"""

import argparse
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROBE_DIR = Path(__file__).resolve().parent
LOCAL = threading.local()


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))] if values else None


def stats(values):
    return {"n": len(values), "p50": round(pct(values, 50), 2) if values else None,
            "p95": round(pct(values, 95), 2) if values else None,
            "max": round(max(values), 2) if values else None}


def environment(args, work):
    meta = json.loads((args.data / "meta.json").read_text("utf-8"))
    shutil.copy(args.data / "panel.sqlite3", work / "panel.sqlite3")
    shutil.copy(args.data / "identity.sqlite3", work / "identity.sqlite3")
    env = {**os.environ, "PYTHONPATH": str(args.src), "IBD_WEB_ENV": "development", "IBD_WEB_DATA_MODE": "persistent",
           "IBD_SQLITE_PATH": str(work / "panel.sqlite3"), "IBD_WEB_AUTH_MODE": "individual",
           "IBD_IDENTITY_SQLITE_PATH": str(work / "identity.sqlite3"), "IBD_WEB_USER": "legacy",
           "IBD_WEB_PASSWORD": secrets.token_urlsafe(16), "IBD_WEB_SESSION_SECRET": secrets.token_urlsafe(48),
           "IBD_WEB_COMPANY_AUTHORIZATION": '{"bench-admin":[1]}',
           "IBD_ALLOW_SNAPSHOT_V3": "yes" if meta["snapshot_version"] == 3 else "no"}
    return env, meta


def inproc(args, env, meta):
    os.environ.update(env)
    sys.path.insert(0, str(args.src))
    from fastapi.testclient import TestClient

    from integracao_bd_dominio import web
    app = web.create_app()

    def client():
        return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    anon, auth = client(), client()
    token = re.search(r'name="csrf" value="([^"]+)"', auth.get("/login").text).group(1)
    assert auth.post("/login", data={"user": meta["login"], "password": meta["password"], "csrf": token},
                     follow_redirects=False).status_code == 303
    routes = [("/health", anon, 40), ("/login", anon, 40), ("/static/app.css", anon, 40),
              ("/static/fonts/InterVariable.woff2", anon, 40), ("/", auth, 40), ("/?company=6", auth, 40),
              ("/vacations", auth, 30), ("/vacations?company=6", auth, 40), ("/asos?company=6", auth, 40),
              ("/vacations.pdf", auth, 5), ("/asos.pdf?company=6", auth, 20)]
    result = {}
    for path, who, n in routes:
        first = who.get(path)
        times = []
        for _ in range(n):
            start = time.perf_counter()
            who.get(path)
            times.append((time.perf_counter() - start) * 1e3)
        result[path] = {**stats(times), "status": first.status_code, "bytes": len(first.content),
                        "cache_control": first.headers.get("cache-control")}
    return result


class Server:
    def __init__(self, args, env, probe=False):
        self.env, self.args, self.probe = dict(env), args, probe
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.stats_path = Path(tempfile.mkdtemp()) / "stats.json"
        if probe:
            self.env["IBD_PERF_STATS"] = str(self.stats_path)
            self.env["PYTHONPATH"] = os.pathsep.join((str(args.src), str(PROBE_DIR)))
        target = "server_probe:create_app" if probe else "integracao_bd_dominio.web:create_app"
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", target, "--factory", "--host", "127.0.0.1", "--port", str(self.port),
             "--no-access-log", "--log-level", "warning"], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(150):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("servidor não iniciou")

    def connection(self):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)

    def login(self, meta):
        conn = self.connection()
        conn.request("GET", "/login")
        response = conn.getresponse()
        body, cookie = response.read().decode(), response.getheader("set-cookie").split(";")[0]
        token = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
        form = f"user={meta['login']}&password={meta['password']}&csrf={token}"
        conn.request("POST", "/login", body=form, headers={"Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie})
        response = conn.getresponse()
        response.read()
        assert response.status == 303
        return response.getheader("set-cookie").split(";")[0]

    def assets(self, cookie):
        conn = self.connection()
        conn.request("GET", "/", headers={"Cookie": cookie})
        page = conn.getresponse().read().decode()
        urls = re.findall(r'(?:href|src)="http://127\.0\.0\.1:\d+(/static/[^"]+)"', page)
        css = next(u for u in urls if "app.css" in u)
        svg = next(u for u in urls if u.endswith(".svg") or ".svg?" in u)
        font = "/static/fonts/InterVariable.woff2"
        if "?v=" in css:  # candidata com versionamento: o CSS referencia a fonte versionada
            font += "?v=" + re.search(r"InterVariable\.woff2\?v=([0-9a-f]+)",
                                      self.fetch(css, cookie).decode()).group(1)
        return {"css": css, "font": font, "svg": svg}

    def fetch(self, path, cookie=None):
        conn = self.connection()
        conn.request("GET", path, headers={"Cookie": cookie} if cookie else {})
        return conn.getresponse().read()

    def close(self):
        self.process.terminate()
        self.process.wait(10)

    def probe_stats(self):
        for _ in range(10):  # o arquivo é regravado a cada 0,5 s; repete se a leitura pegar escrita parcial
            time.sleep(0.7)
            try:
                data = json.loads(self.stats_path.read_text("utf-8"))
                return {key: stats(values) for key, values in data.items()}
            except (OSError, ValueError):
                continue
        return {}


def request(server, path, cookie, results, errors, scheduled=None):
    c = getattr(LOCAL, "c", None) or server.connection()
    LOCAL.c = c
    try:
        c.request("GET", path, headers={"Cookie": cookie} if cookie else {})
        response = c.getresponse()
        body = response.read()
        if response.status != 200:
            errors.append((path, response.status))
        end = time.perf_counter()
        results.append((path.split("?")[0], (end - scheduled) * 1e3, len(body)))
    except Exception as error:  # noqa: BLE001
        errors.append((path, repr(error)))
        LOCAL.c = None


def summarize(results, errors, seconds, label_of):
    groups = {}
    for path, ms, _ in results:
        groups.setdefault(label_of(path), []).append(ms)
    return {"requests": len(results), "errors": len(errors), "seconds": round(seconds, 2),
            "rps": round(len(results) / seconds, 1), "bytes": sum(item[2] for item in results),
            "all": stats([item[1] for item in results]), "per_path": {key: stats(value) for key, value in groups.items()}}


def closed_worker(server, cookie, plan, n, results, errors):
    for i in range(n):
        path, secured = plan[i % len(plan)]
        request(server, path, cookie if secured else None, results, errors, scheduled=time.perf_counter())


def closed(args, env, meta):
    server = Server(args, env, probe=True)
    try:
        cookie = server.login(meta)
        assets = server.assets(cookie)
        dash, vac = ("/", True), ("/vacations?company=6", True)
        font, css, svg = (assets["font"], False), (assets["css"], False), (assets["svg"], False)
        scale = args.scale
        scenarios = {"static_font_8w": [([font], 150, 8)], "dashboard_8w": [([dash], 60, 8)],
                     "vacations_company6_8w": [([vac], 60, 8)],
                     "pagina_completa_8w": [([dash, css, font, svg], 120, 8)],
                     "misto_4dash_4static": [([dash], 50, 4), ([font, css], 150, 4)]}
        out = {}
        for name, groups in scenarios.items():
            results, errors, threads = [], [], []

            for plan, n, workers in groups:
                shared = (server, cookie, plan, max(2, round(n * scale)), results, errors)
                threads += [threading.Thread(target=closed_worker, args=shared) for _ in range(workers)]
            start = time.perf_counter()
            [t.start() for t in threads]
            [t.join() for t in threads]
            out[name] = summarize(results, errors, time.perf_counter() - start,
                                  lambda p: "static" if p.startswith("/static") else p)
        return out
    finally:
        server.close()


def open_worker(server, events, cursor, lock, t0, results, errors):
    while True:
        with lock:
            if cursor[0] >= len(events):
                return
            at, path, auth = events[cursor[0]]
            cursor[0] += 1
        wait = t0 + at - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        request(server, path, auth, results, errors, scheduled=t0 + at)


def open_loop(args, env, meta):
    out = {}
    rates = [tuple(float(x) for x in pair.split(":")) for pair in args.rates.split(",")]
    for dash_rate, static_rate in rates:
        name = f"{dash_rate:g}dash+{static_rate:g}static_por_s"
        server = Server(args, env, probe=True)
        try:
            cookie = server.login(meta)
            assets = server.assets(cookie)
            statics = [assets["css"], assets["font"], assets["svg"]]
            events = [(i / dash_rate, "/", cookie) for i in range(int(args.duration * dash_rate))]
            events += [(j / static_rate, statics[j % 3], None) for j in range(int(args.duration * static_rate))]
            events.sort(key=lambda e: e[0])
            results, errors, cursor, lock = [], [], [0], threading.Lock()
            t0 = time.perf_counter() + 0.5

            shared = (server, events, cursor, lock, t0, results, errors)
            threads = [threading.Thread(target=open_worker, args=shared) for _ in range(48)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            entry = summarize(results, errors, time.perf_counter() - t0,
                              lambda p: "static" if p.startswith("/static") else p)
            entry["offered_rps"] = dash_rate + static_rate
            entry["server_probe"] = server.probe_stats()
            out[name] = entry
        finally:
            server.close()
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--src", type=Path, default=ROOT / "src")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--mode", choices=("inproc", "closed", "open"), required=True)
    parser.add_argument("--rates", default="8:24,14:42,22:66",
                        help="modo open: pares dashboard:estáticos por segundo (um página ≈ 1 dashboard + 3 estáticos)")
    parser.add_argument("--scale", type=float, default=1.0, help="modo closed: fator sobre o número de requisições")
    parser.add_argument("--duration", type=float, default=15.0, help="segundos por taxa (modo open)")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    args.src, args.data = args.src.resolve(), args.data.resolve()
    with tempfile.TemporaryDirectory() as work:
        env, meta = environment(args, Path(work))
        result = {"label": args.label, "mode": args.mode, "snapshot_version": meta["snapshot_version"],
                  "counts": meta["counts"], "python": sys.version.split()[0],
                  "results": {"inproc": inproc, "closed": closed, "open": open_loop}[args.mode](args, env, meta)}
    text = json.dumps(result, ensure_ascii=False)
    if args.out:
        args.out.write_text(text, "utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
