import hashlib
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path


def process(input_dir, work_dir, output_dir):
    input_dir = Path(input_dir).resolve()
    work_dir = Path(work_dir).resolve()
    output_dir = Path(output_dir).resolve()

    if len({input_dir, work_dir, output_dir}) != 3:
        raise ValueError("Diretorios devem ser distintos")

    for directory in (input_dir, work_dir, output_dir):
        if not directory.is_dir():
            raise ValueError("Diretorio ausente")

    source = input_dir / "synthetic.json"

    if source.is_symlink() or not source.is_file():
        raise ValueError("Entrada invalida")

    if source.stat().st_size > 1024 * 1024:
        raise ValueError("Entrada excede 1 MiB")

    raw = source.read_bytes()
    data = json.loads(raw)

    if (
        type(data) is not dict
        or set(data) != {"type", "records"}
        or data["type"] != "synthetic"
        or type(data["records"]) is not list
        or any(type(item) is not int for item in data["records"])
        or len(data["records"]) > 1000
    ):
        raise ValueError("Contrato sintetico invalido")

    run_id = uuid.uuid4().hex

    with tempfile.TemporaryDirectory(
        prefix="ibd-run-",
        dir=work_dir
    ) as temporary:
        stage = Path(temporary) / "result.json"

        result = {
            "version": 1,
            "mode": "synthetic",
            "run_id": run_id,
            "count": len(data["records"]),
            "sum": sum(data["records"]),
            "source_sha256": hashlib.sha256(raw).hexdigest()
        }

        stage.write_text(
            json.dumps(result, sort_keys=True),
            encoding="utf-8"
        )

        payload = stage.read_bytes()

        if json.loads(payload) != result:
            raise ValueError("Falha de integridade")

        destination = output_dir / f"{run_id}.json"

        # O arquivo temporário fica no destino para garantir o mesmo filesystem.
        fd, temporary_output = tempfile.mkstemp(
            prefix=f".{run_id}-",
            suffix=".tmp",
            dir=output_dir
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            # hard link publica o arquivo completo atomicamente e falha se existir.
            os.link(temporary_output, destination)
        finally:
            Path(temporary_output).unlink(missing_ok=True)

    return destination


if __name__ == "__main__":
    root = Path(__file__).resolve().parent

    try:
        result = process(
            root / "input",
            root / "work",
            root / "output"
        )
    except Exception as exc:
        print(f"WORKER=FAIL: {exc}", file=sys.stderr)
        sys.exit(1)

    print("WORKER=PASS")
    print(f"OUTPUT={result.name}")
