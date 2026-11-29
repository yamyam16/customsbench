"""文字コードの決まり（UTF-8・BOM なし・改行 LF）をまとめる。"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def use_utf8_stdout() -> None:
    """標準出力と標準エラーを UTF-8・改行 LF にする。

    この PC の既定は CP932 で、そのままでは中国語の文字を出せないため。
    改行も LF にそろえ、ファイルに書き出したときに CRLF にならないようにする。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace", newline="\n")


def read_json(path: Path) -> Any:
    """JSON ファイルを UTF-8 で読む。"""
    return json.loads(path.read_text(encoding="utf-8"))


def iter_jsonl(path: Path) -> Iterator[tuple[int, str]]:
    """JSON Lines を1行ずつ返す（行番号は1から）。空行は飛ばす。"""
    with path.open(encoding="utf-8", newline="") as stream:
        for line_no, line in enumerate(stream, start=1):
            if line.strip():
                yield line_no, line
