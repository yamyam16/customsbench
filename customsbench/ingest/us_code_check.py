"""HS2017 の時期の米国の裁定について、番号がいまの版（HS2022）でも変わっていないかを確かめる。

2つの確かめを両方通ったものだけを「変わっていない」とする。迷うものは外す。
1. 6桁：HS2022 と HS2017 の対応表（変わった番号を並べた表。世界税関機構が作り、日本の税関が
   掲載しているもの）の、どこにも番号が出てこない。表の中で項（4桁）の名前だけが挙がっている
   もの（例：新しい項 85.24 への移り元）も、変わったものとして扱う
2. 国別の番号：米国の関税率表の公開 API（米国政府のデータカタログにパブリックドメインとして
   掲載）に、いまも同じ8桁の番号があり、裁定が引用した文言のいちばん下の段と同じ文言である
対応表は著作物なので、確かめにだけ使い、表の中身はプログラムにも公開物にも入れない
（data/raw/ に置き、git に入れない）。確かめた結果だけを data/reference/ に残す。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .. import ROOT

TABLE_URL = "https://www.customs.go.jp/roo/text/HS2022-HS2017.pdf"
TABLE_DIR = ROOT / "data" / "raw" / "hs_correlation"
HTS_URL = "https://hts.usitc.gov/reststop/search?keyword={code}"
HTS_DIR = ROOT / "data" / "raw" / "us_hts"
RESULT_FILE = ROOT / "data" / "reference" / "us_hs2017_check.json"
QUOTE_RE = re.compile(r"[“\"]([^”\"]{5,2000})[”\"]")


@dataclass(frozen=True)
class ChangedCodes:
    """対応表に出てくる番号（5桁・6桁）と、項の名前（4桁）。"""

    codes: frozenset[str]
    headings: frozenset[str]

    def unchanged(self, hs6: str) -> bool:
        return hs6[:4] not in self.headings and not any(hs6.startswith(c) for c in self.codes)


def read_table(text: str) -> ChangedCodes:
    codes = {a + b for a, b in re.findall(r"(?<!\d)(\d{4})\.(\d{1,2})(?!\d)", text)}
    headings = {a + b for a, b in re.findall(r"(?<![\d.])(\d{2})\.(\d{2})(?![\d.])", text)}
    if len(codes) < 100:  # 表を読めていないときに、すべて「変わっていない」としないため
        raise ValueError(f"対応表を読めていない（番号が {len(codes)}個しかない）")
    return ChangedCodes(frozenset(codes), frozenset(headings))


def table_text(folder: Path = TABLE_DIR) -> str:
    """取得済みの対応表の文字（一度取り出したものは .txt から読む）。"""
    cache = folder / "HS2022-HS2017.txt"
    if not cache.exists():
        import pdfplumber

        with pdfplumber.open(folder / "HS2022-HS2017.pdf") as pdf:
            text = "\n".join((page.extract_text() or "") for page in pdf.pages)
        cache.write_text(text, encoding="utf-8", newline="\n")
    return cache.read_text(encoding="utf-8")


def normalize(text: str) -> str:
    """文字と数字だけにする（角かっこの大文字小文字の直し、ハイフン、単位の印の違いをならす）。"""
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"<[^>]+>", "", text).lower())


def quoted_chain(holding: str) -> list[str]:
    """裁定が引用した関税率表の文言を、段ごとに分けたもの（上の段から下の段へ）。

    引用のうち、段の区切り（:）があるいちばん長いものを使う（品物の名前の引用を避けるため）。
    """
    quotes = [q for q in QUOTE_RE.findall(holding) if ":" in q]
    if not quotes:
        return []
    return [p.strip() for p in max(quotes, key=len).rstrip(" .,;:").split(":") if p.strip()]


def dotted8(code: str) -> str:
    return f"{code[:4]}.{code[4:6]}.{code[6:8]}"


def hts_lines(code: str, get: Callable[[str], bytes] | None, folder: Path = HTS_DIR,
              ) -> list[dict[str, Any]] | None:
    """いまの関税率表の、その8桁で始まる行。

    取得済みなら読み、なければ get で取る（get がなければ None）。
    """
    path = folder / f"{code[:8]}.json"
    if not path.exists():
        if get is None:
            return None
        data = get(HTS_URL.format(code=dotted8(code)))
        rows = json.loads(data.decode("utf-8"))
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8",
                        newline="\n")
    rows = json.loads(path.read_text(encoding="utf-8"))
    return [r for r in rows if digits(r.get("htsno")).startswith(code[:8])]


def digits(htsno: Any) -> str:
    return re.sub(r"\D", "", str(htsno or ""))


def check_code(code: str, holding: str, lines: Iterable[dict[str, Any]]) -> tuple[str, str | None]:
    """（判定, いまも使える番号）。判定は unchanged・number_gone・text_differs・no_quote。

    10桁の番号がいまの表になければ、8桁までを使う（統計の桁は毎年変わることがあるため）。
    """
    lines = list(lines)
    if not lines:
        return "number_gone", None
    parts = [normalize(p) for p in quoted_chain(holding)]
    if not parts:
        return "no_quote", None
    exact = [r for r in lines if digits(r["htsno"]) == code]
    eight = [r for r in lines if digits(r["htsno"]) in (code[:8], code[:8] + "00")]
    for rows, number in ((exact, code), (eight, code[:8])):
        if any(normalize(str(r.get("description", ""))) == parts[-1] for r in rows):
            return "unchanged", number
    # 10桁の段の文言だけが違うとき（統計の段は毎年変わることがある）は、8桁の文言が引用の中にあるか
    for row in eight:
        text = normalize(str(row.get("description", "")))
        if text in parts or (len(text) >= 10 and parts[-1].startswith(text)):
            return "unchanged", code[:8]
    return "text_differs", None


def run(rulings: dict[str, tuple[str, str, str]], get: Callable[[str], bytes] | None = None,
        out_file: Path = RESULT_FILE, today: date | None = None,
        progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
    """{裁定番号: (番号, HOLDING, 裁定の日)} を確かめて、結果のファイルを書く。結果を返す。"""
    table = read_table(table_text())
    results: dict[str, Any] = {}
    for n, (ruling_id, (code, holding, day)) in enumerate(sorted(rulings.items()), start=1):
        row: dict[str, Any] = {"code": code, "ruling_date": day}
        if not table.unchanged(code[:6]):
            row["result"] = "hs6_changed"
        else:
            lines = hts_lines(code, get)
            if lines is None:
                row["result"] = "not_checked"
            else:
                row["result"], usable = check_code(code, holding, lines)
                if usable:
                    row["usable_code"] = usable
        results[ruling_id] = row
        if progress is not None:
            progress(n, len(rulings))
    pdf = TABLE_DIR / "HS2022-HS2017.pdf"
    report = {
        "checked_on": (today or date.today()).isoformat(),
        "what": "HS2017 の時期の米国の裁定の番号が、いまの版（HS2022）でも変わっていないかの確かめ",
        "sources": [
            {"title": "HS2022・HS2017 対応表（世界税関機構が作成し、日本の税関が掲載。"
                      "確かめにだけ使う）",
             "url": TABLE_URL,
             "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest() if pdf.exists() else None},
            {"title": "Harmonized Tariff Schedule REST API（USITC、パブリックドメイン）",
             "url": HTS_URL.format(code="<番号>")},
        ],
        "rulings": results,
    }
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                        encoding="utf-8", newline="\n")
    return report


def load_results(path: Path = RESULT_FILE) -> dict[str, dict[str, Any]]:
    """{裁定番号: 結果}。結果のファイルがなければ空（古い版の裁定は使わない）。"""
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))["rulings"]
    return {k: v for k, v in rows.items() if v["result"] == "unchanged"}
