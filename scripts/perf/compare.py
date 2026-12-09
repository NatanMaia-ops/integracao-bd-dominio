"""Compara dois resultados de bench_http.py (antes depois). Uso: compare.py antes.json depois.json"""

import json
import sys
from pathlib import Path


def main(before_path, after_path):
    before, after = (json.loads(Path(path).read_text("utf-8")) for path in (before_path, after_path))
    print(f"modo={before['mode']} snapshot v{before['snapshot_version']}  {before['label']} -> {after['label']}")
    for key, old in before["results"].items():
        new = after["results"][key]
        if before["mode"] == "inproc":
            print(f"{key:36s} {old['status']} {old['bytes']:>7}B->{new['bytes']:>7}B  p50 {old['p50']:7.1f}->{new['p50']:7.1f}  "
                  f"p95 {old['p95']:7.1f}->{new['p95']:7.1f}  cache-control: {old['cache_control']} -> {new['cache_control']}")
            continue
        print(f"{key:24s} req {old['requests']}/{new['requests']} erros {old['errors']}/{new['errors']} "
              f"rps {old['rps']}->{new['rps']}  p50 {old['all']['p50']}->{new['all']['p50']}  p95 {old['all']['p95']}->{new['all']['p95']}")
        for path, value in old["per_path"].items():
            other = new["per_path"].get(path)
            if other:
                print(f"    {path[:30]:30s} p50 {value['p50']}->{other['p50']}  p95 {value['p95']}->{other['p95']}  max {value['max']}->{other['max']}")
        for probe, value in old.get("server_probe", {}).items():
            other = new.get("server_probe", {}).get(probe, {})
            print(f"    sonda {probe:14s} n {value['n']}->{other.get('n')}  p50 {value['p50']}->{other.get('p50')}  "
                  f"p95 {value['p95']}->{other.get('p95')}  max {value['max']}->{other.get('max')}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
