import sys
from pathlib import Path

from worker import process


if __name__ == "__main__":
    output = process("/data/input", "/data/work", "/data/output")
    print("WORKER=PASS")
    print(f"OUTPUT={output.name}")
