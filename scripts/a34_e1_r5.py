"""A3.4-E1-R5. Proposed one-shot sender. Run only after operator approval."""

import argparse
import base64
import csv
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path

HOST = "192.168.56.20"
PORT = 22
USER = "ibd-a34-e1"
TAG = "a34-p1-20261122-7e2f41c9"
REMOTE = "/incoming"
INBOX = "/srv/ibd-a34-e1/incoming"
FINGERPRINT = "SHA256:c05IMAYVglf3sVMieIn7IoTuciB9FiR52cNUKHCgfuI"
ACCOUNT = r"NATANZINHO\ibd-lab-runner"
BASE = Path(r"C:\IBD-C-Approved")
APP = BASE / "app"
RUNTIME = BASE / "python" / "python.exe"
INSTALL = BASE / "a34-e1.py"
STATE = BASE / "state-a34-e1-20261122-7e2f41c9"
LOCK = "a34-e1"
CONSOLE_SECONDS = 180


class Stop(RuntimeError):
    pass


class Pending(Stop):
    pass


def require(ok, reason):
    if not ok:
        raise Stop(reason)


def verify_pin(known_hosts, lab):
    # This run accepts only one dedicated ED25519 pin. Never fetch a host key.
    lines = [
        line.strip()
        for line in lab._read_private(known_hosts, 16384).splitlines()
        if line.strip() and not line.lstrip().startswith(b"#")
    ]
    require(len(lines) == 1, "known_hosts must contain one dedicated entry")
    fields = lines[0].split()
    require(
        len(fields) >= 3 and fields[1] == b"ssh-ed25519", "unexpected host-key format"
    )
    token, _, encoded = fields[:3]
    host = HOST.encode("ascii")
    if token.startswith(b"|1|"):
        version = token.split(b"|")
        require(len(version) == 4, "invalid hashed hostname")
        salt = base64.b64decode(version[2], validate=True)
        digest = base64.b64decode(version[3], validate=True)
        require(
            len(salt) == len(digest) == 20
            and hmac.compare_digest(hmac.digest(salt, host, "sha1"), digest),
            "historical key does not match the destination",
        )
    else:
        require(token == host, "historical key does not match the destination")
    blob = base64.b64decode(encoded, validate=True)
    require(
        len(blob) == 51 and blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"),
        "invalid ED25519 public key",
    )
    actual = "SHA256:" + base64.b64encode(
        hashlib.sha256(blob).digest()
    ).decode().rstrip("=")
    require(hmac.compare_digest(actual, FINGERPRINT), "historical fingerprint differs")


def runner_sid(lab):
    system = lab._windows_system_directory()
    whoami = system / "whoami.exe"
    for path in (*whoami.parents, whoami):
        lab._verify_windows_system_acl(path)
    result = subprocess.run(
        [str(whoami), "/user", "/fo", "csv", "/nh"],
        cwd=system,
        env={"SystemRoot": str(system.parent)},
        capture_output=True,
        check=True,
        text=True,
        timeout=5,
        shell=False,
    )
    rows = list(csv.reader(result.stdout.splitlines()))
    require(
        len(rows) == 1
        and len(rows[0]) == 2
        and rows[0][0].casefold() == ACCOUNT.casefold()
        and re.fullmatch(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", rows[0][1]),
        "use the approved Windows runner identity",
    )
    return rows[0][1]


def check_acls(lab, paths, runner, writable=(), private=()):
    # Conservative ACL check. The operator also reviews effective rights.
    trusted = lab._WINDOWS_SERVICING_SIDS
    for target in sorted({p for path in paths for p in (*path.parents, path)}):
        lab._windows_local_path(target)
        owner, grants = lab._windows_acl(target)
        allowed = trusted | ({runner} if target in writable else set())
        mutation = lab._MUTATING_ACCESS
        if target == Path(target.anchor):
            mutation &= (
                ~0x04
            )  # Creating a sibling directory does not replace this tree.
        require(owner in allowed, "unapproved owner on a protected path")
        require(
            all(sid in allowed or not mask & mutation for sid, mask in grants),
            "unapproved write or replacement rights",
        )
        if target in private:
            require(
                all(not mask or sid in trusted | {runner} for sid, mask in grants),
                "unapproved access to SSH material",
            )


def check_inbox():
    token = secrets.token_hex(12)
    print(
        "On the existing Ubuntu console, run this READ-ONLY line. "
        "Keep the inbox exclusive through the send, then paste only the READY line:",
        flush=True,
    )
    print(
        f"""test "$(hostname)" = ibd-119-lnx && test ! -L '{INBOX}' && """
        f"""test "$(LC_ALL=C stat -c '%F:%U:%G:%a' -- '{INBOX}')" = 'directory:labadmin:ibd-a34-e1:3770' && """
        f"""marks=$(find '{INBOX}' -mindepth 1 -maxdepth 1 -printf .) && """
        f"""test -z "$marks" && printf 'READY {token} %s\\n' "$(date +%F)" """,
        flush=True,
    )
    deadline = time.monotonic() + CONSOLE_SECONDS
    fields = input("READY line: ").split()
    require(
        time.monotonic() <= deadline
        and len(fields) == 3
        and fields[:2] == ["READY", token],
        "fresh Ubuntu console precheck required",
    )
    reference = date.fromisoformat(fields[2])
    require(abs((date.today() - reference).days) <= 1, "unexpected Ubuntu local date")
    return reference, token, deadline


def check_received(record):
    token = secrets.token_hex(12)
    source = INBOX + "/" + record["snapshot_id"] + ".snapshot.json"
    print(
        "On the same Ubuntu console, run this READ-ONLY line; paste only REMOTE:",
        flush=True,
    )
    print(
        f"""test "$(hostname)" = ibd-119-lnx && test ! -L '{INBOX}' && """
        f"""marks=$(find '{INBOX}' -mindepth 1 -maxdepth 1 -printf .) && """
        f"""test "$marks" = . && test ! -L '{source}' && """
        f"""test "$(LC_ALL=C stat -c '%F:%U:%G:%a:%h' -- '{source}')" = 'regular file:ibd-a34-e1:ibd-a34-e1:640:1' && """
        f"""result=$(sha256sum -- '{source}') && """
        f"""printf 'REMOTE {token} {record["snapshot_id"]} %s ibd-a34-e1 ibd-a34-e1 0640\\n' "\u0024{{result%% *}}" """,
        flush=True,
    )
    fields = input("REMOTE line (Enter if unavailable): ").split()
    if not fields:
        return "PENDING", "remote console proof unavailable"
    expected = [
        "REMOTE",
        token,
        record["snapshot_id"],
        record["sha256"],
        "ibd-a34-e1",
        "ibd-a34-e1",
        "0640",
    ]
    if fields != expected:
        return "FAIL", "remote evidence differs from the attempt"
    return "PASS", "one regular final file; matching UUID and SHA-256; no part"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh-sha256", required=True)
    parser.add_argument("--sftp-sha256", required=True)
    parser.add_argument(
        "--reviewed",
        action="store_true",
        help="Operator approved code, ACLs, keys, route and exclusivity",
    )
    args = parser.parse_args()
    require(
        os.name == "nt"
        and sys.flags.isolated
        and sys.flags.no_site
        and sys.dont_write_bytecode,
        "use the approved Windows Python with -I -S -B",
    )
    require(
        Path(sys.executable) == RUNTIME and Path(__file__).absolute() == INSTALL,
        "run only from the reviewed protected installation",
    )
    require(
        args.reviewed and sys.stdin.isatty(),
        "operator review and interactive supervision required",
    )
    require(
        not any(name.upper().startswith("IBD_DB_") for name in os.environ),
        "database variables present",
    )

    sys.path[:0] = [str(APP / "src"), str(APP)]
    from integracao_bd_dominio.extractor import write_snapshot
    from integracao_bd_dominio.snapshots import validate_snapshot
    from integracao_bd_dominio.sync import (
        SFTPTransport,
        SFTPTransportError,
        exclusive_run,
    )
    from scripts import lab_sender as lab

    runner = runner_sid(lab)
    lab._require_windows_acl(args.reviewed)
    root = lab._lab_paths(STATE)
    out, evidence = root / "out", root / "evidence"
    ssh_dir = root / "ssh"
    key = ssh_dir / "id_ed25519"
    known = ssh_dir / "known_hosts"
    protected = (
        INSTALL,
        RUNTIME,
        APP / "src",
        APP / "scripts",
        root / "ssh",
        key,
        known,
        out,
        evidence,
    )
    check_acls(lab, protected, runner, writable=(out, evidence), private=(key, known))
    lab._check_entry(key)
    lab._check_entry(known)
    sftp = lab._windows_openssh_client(args.ssh_sha256, args.sftp_sha256)

    with exclusive_run(out, LOCK, recover_stale=False):
        require(
            {p.name for p in out.iterdir()} == {f".{LOCK}.lock"}
            and not any(evidence.iterdir()),
            "attempt already prepared or state not empty",
        )
        with ExitStack() as held:
            for path in (known, key):
                held.enter_context(lab._protect_upload(path))
            verify_pin(known, lab)
            transport = SFTPTransport(
                host=HOST,
                port=PORT,
                user=USER,
                remote_directory=REMOTE,
                key_file=key,
                known_hosts=known,
                executable=sftp,
                isolated_ssh=True,
            )
            reference, challenge, deadline = check_inbox()
            snapshot = lab._synthetic_snapshot("B")
            for entity in ("companies", "employees", "vacations", "certificates"):
                require(
                    len(snapshot[entity]) == 1, "fixture must contain all four entities"
                )
                snapshot[entity][0]["codi_emp"] = 91003
            snapshot["companies"][0]["nome_emp"] = "EMPRESA FICTICIA C"
            snapshot["employees"][0]["nome"] = "PESSOA FICTICIA C"
            require(
                snapshot["employees"][0]["situacao_funcional"] == "afastado",
                "fixture employee must be afastado",
            )
            snapshot["certificates"][0]["data_vencimento"] = (
                reference - timedelta(days=1)
            ).isoformat()
            validate_snapshot(snapshot)
            snapshot_path = write_snapshot(snapshot, out)

            with lab._protect_upload(snapshot_path):
                expected = json.dumps(
                    snapshot, ensure_ascii=False, allow_nan=False
                ).encode("utf-8")
                data = lab._read_private(snapshot_path, len(expected))
                require(
                    data == expected, "staged bytes differ from the validated fixture"
                )
                require(
                    time.monotonic() <= deadline,
                    "inbox approval expired before the attempt",
                )
                record = {
                    "snapshot_id": snapshot["snapshot_id"],
                    "generated_at": snapshot["generated_at"],
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "destination": {
                        "host": HOST,
                        "port": PORT,
                        "user": USER,
                        "directory": REMOTE,
                    },
                    "ubuntu_local_date": reference.isoformat(),
                    "console_challenge": challenge,
                    "status": "PENDING_RECONCILIATION",
                }
                lab._publish_evidence(evidence / "attempt.json", record)
                print(json.dumps(record), flush=True)
                require(
                    time.monotonic() <= deadline,
                    "inbox approval expired; keep the attempt",
                )
                try:
                    transport.send(snapshot_path, record["snapshot_id"])
                except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 - preserve ambiguous attempt
                    outcome = {"status": "PENDING_RECONCILIATION"}
                    if isinstance(exc, SFTPTransportError):
                        outcome.update(stage=exc.stage, code=exc.code)
                    try:
                        lab._publish_evidence(evidence / "transport.json", outcome)
                    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - sanitize and preserve evidence
                        raise Pending(
                            "transport outcome unavailable; keep attempt.json"
                        ) from None
                    raise Pending(
                        "transport interrupted or unconfirmed; keep attempt.json"
                    ) from None
                try:
                    lab._publish_evidence(
                        evidence / "transport.json", {"status": "PASS", "exit_code": 0}
                    )
                except (Exception, KeyboardInterrupt):  # noqa: BLE001 - sanitize and preserve evidence
                    raise Pending(
                        "transport evidence could not be recorded; keep attempt.json"
                    ) from None

        try:
            verdict, detail = check_received(record)
        except (Exception, KeyboardInterrupt):  # noqa: BLE001 - sanitize and preserve evidence
            verdict, detail = "PENDING", "remote console proof unavailable"
        proof = {
            "status": verdict,
            "detail": detail,
            "snapshot_id": record["snapshot_id"],
        }
        if verdict == "PASS":
            proof.update(
                sha256=record["sha256"],
                owner=USER,
                group=USER,
                mode="0640",
                final_count=1,
                part_count=0,
            )
        try:
            lab._publish_evidence(evidence / "remote.json", proof)
        except (Exception, KeyboardInterrupt):  # noqa: BLE001 - sanitize and preserve evidence
            raise Pending(
                "remote evidence could not be recorded; keep attempt.json"
            ) from None
        print(verdict, detail, flush=True)
        return {"PASS": 0, "PENDING": 2, "FAIL": 1}[verdict]


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Pending as exc:
        print("PENDING:", exc, file=sys.stderr)
        raise SystemExit(2) from None
    except Stop as exc:
        print("NO-GO:", exc, file=sys.stderr)
        raise SystemExit(1) from None
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - sanitize and preserve evidence
        print(
            "NO-GO: local check or evidence failed; preserve state and inspect the attempt",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
