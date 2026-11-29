"""検査：Ruff → pytest → 見本の検証 を順に実行する。

最後に「CHECK OK」か「CHECK NG」を1行で出す。
使い方（PowerShell）：uv run python scripts\\check.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


# 一緒に検証するフォルダの組。組の中では問題IDの重複を許さない
# （候補と、そこから振り分けた開発用・試験用は同じIDを持つので、別の組にする。
#   開発用と試験用は同じ組にして、同じ問題が両方に入っていないことを確かめる）
VALIDATION_GROUPS = [["samples"], ["data/candidates"], ["bench", "heldout"]]


SHIPMENT_TARGETS = [
    "contracts/v0.1/example.shipment.json",
    "contracts/v0.1-provisional/example.shipment.json",
    "data/candidates/t2_shipments",
]


def _validation_steps(python: str) -> list[tuple[str, list[str]]]:
    steps: list[tuple[str, list[str]]] = []
    for group in VALIDATION_GROUPS:
        existing = [name for name in group if (ROOT / name).exists()]
        if existing:
            title = f"見本の検証（{'・'.join(existing)}）"
            steps.append((title, [python, "-m", "customsbench", "validate", *existing]))
    shipments = [name for name in SHIPMENT_TARGETS if (ROOT / name).exists()]
    if shipments:
        command = [python, "-m", "customsbench", "validate-shipments", *shipments]
        steps.append(("共通データ契約の検証（shipment.json）", command))
    return steps


def _run(title: str, command: list[str]) -> bool:
    print(f"== {title}", flush=True)
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    result = subprocess.run(command, cwd=ROOT, env=env, check=False)
    ok = result.returncode == 0
    print(f"== {title}：{'OK' if ok else 'NG'}", flush=True)
    return ok


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    python = sys.executable
    steps = [
        ("Ruff", [python, "-m", "ruff", "check", "."]),
        ("pytest", [python, "-m", "pytest"]),
        *_validation_steps(python),
    ]
    results = [_run(title, command) for title, command in steps]
    ok = all(results)
    print("CHECK OK" if ok else "CHECK NG", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
