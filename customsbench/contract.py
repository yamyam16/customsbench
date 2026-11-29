"""共通データ契約 v0.1（shipment.json）の検証。

正本（案27の contracts/v0.1/）があればそれを、なければ暫定の contracts/v0.1-provisional/ を使う。
スキーマで書けない決まり（コンテナ番号の検査数字など）はここで調べる。
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from . import ROOT

CONTRACT_DIRS = (ROOT / "contracts" / "v0.1", ROOT / "contracts" / "v0.1-provisional")
# ISO 6346：文字の値（11 の倍数は飛ばす）
LETTER_VALUES = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", [
    10, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 34, 35,
    36, 37, 38,
], strict=True))


def contract_dir() -> Path:
    """使う契約のフォルダ（正本があれば正本）。"""
    for folder in CONTRACT_DIRS:
        if (folder / "shipment.schema.json").exists():
            return folder
    raise FileNotFoundError("共通データ契約のスキーマが見つからない")


def is_provisional() -> bool:
    return contract_dir().name.endswith("provisional")


@cache
def _validator() -> Draft202012Validator:
    schema = json.loads((contract_dir() / "shipment.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


def check_digit(owner_and_serial: str) -> int:
    """ISO 6346 の検査数字（コンテナ番号の最初の10文字から計算する）。"""
    total = 0
    for position, char in enumerate(owner_and_serial[:10]):
        value = LETTER_VALUES[char] if char.isalpha() else int(char)
        total += value * (2**position)
    return total % 11 % 10


def valid_container_number(number: str) -> bool:
    return len(number) == 11 and number[10].isdigit() and check_digit(number) == int(number[10])


def validate_shipment(obj: Any) -> list[str]:
    """shipment.json を検証し、誤りの説明の一覧を返す（空なら正しい）。"""
    if not isinstance(obj, dict):
        return ["shipment が JSON のオブジェクトではない"]
    found = sorted(_validator().iter_errors(obj), key=lambda e: [str(p) for p in e.absolute_path])
    errors = [
        f"{'/'.join(str(p) for p in e.absolute_path) or '(全体)'}: {e.message}" for e in found
    ]
    numbers = [c.get("number") for c in obj.get("transport", {}).get("containers", []) or []]
    numbers += [line.get("container_number") for line in obj.get("lines", []) or []]
    for number in numbers:
        if isinstance(number, str) and len(number) == 11 and not valid_container_number(number):
            errors.append(f"コンテナ番号の検査数字が合わない：{number}")
    return errors
