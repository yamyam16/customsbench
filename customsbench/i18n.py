"""画面と出力の文言（locales/ja.json）を読む。"""

from __future__ import annotations

from functools import cache

from . import ROOT
from .textio import read_json


@cache
def messages() -> dict[str, str]:
    """文言の一覧。"""
    data = read_json(ROOT / "locales" / "ja.json")
    if not isinstance(data, dict):
        raise ValueError("locales/ja.json の形が正しくない")
    return data


def t(key: str) -> str:
    """キーから文言を返す。"""
    return messages()[key]


def notices() -> list[str]:
    """画面と出力に必ず出す2つの文。"""
    return [t("notice.benchmark"), t("notice.judgement")]
