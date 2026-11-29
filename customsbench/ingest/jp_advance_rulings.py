"""日本の税関の事前教示回答（品目分類）から、T1（品目分類）の問題の候補を作る。

取得は PoliteFetcher で間を空けて行い、原文は data/raw/ に置く（再配布しない）。
問題には、一般的品名・貨物概要・税番・処理年月日・登録番号と出典だけを入れる。
「分類理由」の文章は入れず、通則や項の番号だけを根拠として残す。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .. import ROOT
from .fetch import PoliteFetcher

TOOL = "customsbench.ingest.jp_advance_rulings 0.1.0"
FORM_URL = "https://www.customs.go.jp/searchsv/jitsv001.jsp"
RESULT_URL = "https://www.customs.go.jp/searchsv/Result"
PDL_URL = "https://www.digital.go.jp/resources/open_data/public_data_license_v1.0"
RAW_DIR = ROOT / "data" / "raw" / "jp_advance_rulings"
OUT_FILE = ROOT / "data" / "candidates" / "t1_ja_jp_advance_rulings.jsonl"

# 検索の条件：税番 01〜97 の全部を、処理年月日の新しい順に、100件ずつ
SEARCH_FIELDS = {
    "$Search_Radio_Target$": "30",
    "$Search_Text_Item_CstnoF$": "01",
    "$Search_Text_Item_CstnoT$": "97",
    "$Search_Internal_CstnoF$": "010000000",
    "$Search_Internal_CstnoT$": "979999999",
    "$Search_Text_Item_SortVal$": "30",
    "$Search_Combo_Refine_SortOpt$": "1",
    "$Search_Select_Item_Viewcnt$": "100",
}
DETAIL_RE = re.compile(
    r'href="(https://www\.customs\.go\.jp/tetsuzuki_search/bunrui/[A-Za-z0-9/]+\.htm)"'
)
CODE_RE = re.compile(r"^(\d{4})\.(\d{2})-(\d{3})$")
ANY_CODE_RE = re.compile(r"\d{4}\.\d{2}-\d{3}")
COMPANY_RE = re.compile(r"株式会社|有限会社|\(株\)|\(有\)|Co\., ?Ltd|Inc\.|Corporation", re.I)

HS2017_START = date(2017, 1, 1)
HS2022_START = date(2022, 1, 1)
HS2028_START = date(2028, 1, 1)
PROMPT = (
    "次の貨物について、HS の6桁と、日本の輸入統計品目番号（9桁）を答えてください。"
    "分からない場合は「分からない」と答えてください。"
)
VALIDITY_NOTE = (
    "有効期間は3年（カスタムスアンサー1202）。"
    "起算日は未確認のため、処理年月日から3年の前日まで、"
    "かつ HS 2028 の発効の前日（2027-12-31）までとした"
)


# ---------- HTML の読み取り ----------


def decode_html(raw: bytes) -> str:
    """meta の文字コード → UTF-8 → CP932 の順に試して文字にする。"""
    head = raw[:4096].decode("ascii", "ignore").lower()
    found = re.search(r"charset=[\"']?([\w-]+)", head)
    aliases = {"shift_jis": "cp932", "shift-jis": "cp932", "sjis": "cp932", "x-sjis": "cp932"}
    names = ([found.group(1)] if found else []) + ["utf-8", "cp932"]
    for name in names:
        try:
            return raw.decode(aliases.get(name, name))
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


class _DetailParser(HTMLParser):
    """詳細ページの表（th と td の組）を読む。閉じていない td にも耐える。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.fields: dict[str, str] = {}
        self._in_table = False
        self._cell: str | None = None
        self._label = ""
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = " ".join(v or "" for k, v in attrs if k == "class").split()
        if tag == "table" and "standard" in classes:
            self._in_table = True
        elif self._in_table and tag in ("th", "td"):
            self._cell, self._buf = tag, []
        elif self._in_table and tag == "br":
            self._buf.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            self._in_table = False
        elif self._in_table and tag == self._cell:
            text = " ".join("".join(self._buf).split())
            if tag == "th":
                self._label = text
            elif self._label:
                self.fields[self._label] = text
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._cell:
            self._buf.append(data)


def parse_detail(html: str) -> dict[str, str]:
    """詳細ページから「項目名 → 値」を取り出す。"""
    parser = _DetailParser()
    parser.feed(html)
    return parser.fields


class _FormParser(HTMLParser):
    """名前を指定したフォームの、送信される項目と既定の値を集める。"""

    def __init__(self, form_name: str) -> None:
        super().__init__(convert_charrefs=True)
        self.fields: dict[str, str] = {}
        self._form_name = form_name
        self._inside = False
        self._select: str | None = None
        self._options: list[tuple[str, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag == "form":
            self._inside = a.get("name") == self._form_name
        elif not self._inside:
            return
        elif tag == "input":
            kind = (a.get("type") or "text").lower()
            name = a.get("name")
            if not name or kind in ("button", "submit", "image", "reset"):
                return
            if kind in ("radio", "checkbox") and "checked" not in a:
                return
            self.fields[name] = a.get("value", "")
        elif tag == "select":
            self._select, self._options = a.get("name"), []
        elif tag == "option" and self._select:
            self._options.append((a.get("value", ""), "selected" in a))

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False
        elif tag == "select" and self._select:
            chosen = [v for v, selected in self._options if selected]
            first = [v for v, _ in self._options]
            self.fields[self._select] = (chosen or first or [""])[0]
            self._select = None


def parse_form(html: str, form_name: str) -> dict[str, str]:
    parser = _FormParser(form_name)
    parser.feed(html)
    return parser.fields


def detail_links(html: str) -> list[str]:
    """検索結果のページから、詳細ページの URL を出た順に（重複なしで）返す。"""
    return list(dict.fromkeys(DETAIL_RE.findall(html)))


# ---------- 問題の候補を組み立てる ----------


def _parse_date(text: str) -> date:
    digits = re.sub(r"\D", "", text)
    return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))


def _add_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 2月29日
        return day.replace(year=day.year + years, day=28)


def validity_for(processed: date, as_of: date) -> dict[str, Any]:
    """有効期限、HS の版、有効か失効かを決める。"""
    until = min(_add_years(processed, 3) - timedelta(days=1), HS2028_START - timedelta(days=1))
    if processed >= HS2022_START:
        version = "HS2022"
    elif processed >= HS2017_START:
        version = "HS2017"
    else:
        version = "HS2012"
    # 規則から言える「有効期間切れ」を、推定にすぎない「古い HS の版」より先に見る
    if until < as_of:
        status = "expired"
    elif version != "HS2022":
        status = "outdated"
    else:
        status = "active"
    note = VALIDITY_NOTE
    if version != "HS2022":
        note += "。HS の版は処理年月日から推定した"
    return {
        "valid_from": processed.isoformat(),
        "valid_until": until.isoformat(),
        "hs_version": version,
        "status": status,
        "note": note,
    }


def rationale_refs(text: str) -> list[str]:
    """分類理由から、通則と項の番号だけを取り出す（文章は使わない）。"""
    norm = unicodedata.normalize("NFKC", text)
    refs: list[str] = []
    for m in re.finditer(r"通則\s*(\d)(?:\s*\(\s*([a-z])\s*\))?", norm):
        refs.append(f"通則{m.group(1)}" + (f"({m.group(2)})" if m.group(2) else ""))
    for m in re.finditer(r"第\s*(\d{2})\.(\d{2})\s*項", norm):
        refs.append(f"第{m.group(1)}.{m.group(2)}項")
    return list(dict.fromkeys(refs))


def exclusion_reasons(fields: dict[str, str]) -> list[str]:
    """答えが1つに決まらない、または問題に向かない理由。"""
    reasons: list[str] = []
    code = fields.get("税番", "")
    reason_text = unicodedata.normalize("NFKC", fields.get("分類理由", ""))
    if "分離" in reason_text:
        reasons.append("分離課税（構成品ごとに番号が分かれる）")
    if {c for c in ANY_CODE_RE.findall(reason_text) if c != code}:
        reasons.append("分類理由にほかの番号も示されている")
    text = unicodedata.normalize("NFKC", fields.get("一般的品名", "") + fields.get("貨物概要", ""))
    if COMPANY_RE.search(text):
        reasons.append(COMPANY_REASON)
    return reasons


def _attribution(reg_no: str, url: str) -> str:
    """PDL1.0 に従った出典の表示（加工したことも書く）。"""
    title = f"「事前教示回答事例（品目分類関係）詳細」登録番号{reg_no}"
    return f"出典：税関ホームページ{title}（{url}）、PDL1.0（{PDL_URL}）を加工して作成"


@dataclass(frozen=True)
class Detail:
    """取得した詳細ページ1件。"""

    url: str
    retrieved_at: str
    fields: dict[str, str] = field(default_factory=dict)


# 会社名らしき語を含む候補は、除外の印と理由だけを残し、品名と記述は記録しない
COMPANY_REASON = "会社名らしき語を含む"
WITHHELD_NAME = "（記録しない）"
WITHHELD_TEXT = "（会社名らしき語を含むため、品名と記述を記録しない）"


def build_item(detail: Detail) -> dict[str, Any] | None:
    """詳細ページ1件から T1 の問題の候補を作る。読めなければ None。"""
    f = detail.fields
    reg_no = f.get("登録番号", "")
    code = CODE_RE.match(f.get("税番", ""))
    name = f.get("一般的品名", "")
    if not re.fullmatch(r"\d{9}", reg_no) or code is None or not name:
        return None
    try:
        processed = _parse_date(f.get("処理年月日", ""))
    except ValueError:
        return None
    digits = "".join(code.groups())
    reasons = exclusion_reasons(f)
    withheld = COMPANY_REASON in reasons
    office = f.get("税関", "")
    return {
        "schema_version": "0.1.0",
        "id": f"CB-T1-ja-JPAR-{reg_no}",
        "task": "T1",
        "lang": "ja",
        "split": "unassigned",
        "status": "excluded" if reasons else "candidate",
        "prompt": PROMPT,
        "input": {
            "item_name": WITHHELD_NAME if withheld else name,
            "description": WITHHELD_TEXT if withheld else f.get("貨物概要", ""),
            "jurisdiction": "JP",
            "code_system": "JP_IMPORT_9",
        },
        "answer": {"hs6": digits[:6], "national_code": digits, "code_system": "JP_IMPORT_9"},
        "answer_origin": "official_data",
        "rationale": {"summary": None, "refs": rationale_refs(f.get("分類理由", ""))},
        "sources": [
            {
                "publisher": "税関（財務省）",
                "title": f"事前教示回答事例（品目分類関係）詳細 登録番号{reg_no}",
                "source_id": reg_no,
                "url": detail.url,
                "retrieved_at": detail.retrieved_at,
                "terms": "PDL1.0",
                "terms_url": PDL_URL,
                "attribution": _attribution(reg_no, detail.url),
            }
        ],
        "validity": validity_for(processed, date.fromisoformat(detail.retrieved_at)),
        "difficulty": "unrated",
        "provenance": {
            "method": "ingested",
            "tool": TOOL,
            "reviewed_by": None,
            "note": f"税関：{office}、処理年月日：{processed.isoformat()}",
        },
        "notes": "；".join(reasons) or None,
    }


# ---------- 取得（ネットワーク） ----------


@dataclass
class RawStore:
    """取得した原文の置き場（data/raw/ の下。git に入れない）。"""

    root: Path = RAW_DIR

    @property
    def manifest_path(self) -> Path:
        return self.root / "manifest.json"

    def manifest(self) -> dict[str, dict[str, Any]]:
        if not self.manifest_path.exists():
            return {}
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}

    def save_manifest(self, manifest: dict[str, dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        text = json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        self.manifest_path.write_text(text, encoding="utf-8", newline="\n")

    def detail_path(self, url: str) -> Path:
        return self.root / "details" / (Path(url).stem + ".html")


def search_detail_urls(fetcher: PoliteFetcher, start: int, limit: int, store: RawStore,
                       today: str) -> tuple[list[str], int]:
    """検索して、start 番目から limit 件の詳細ページの URL を集める。（URL、全件数）を返す。"""
    form = parse_form(decode_html(fetcher.get(FORM_URL)), "jit001form1")
    form.update(SEARCH_FIELDS)
    html = decode_html(fetcher.post(RESULT_URL, form, referer=FORM_URL))
    total = 0
    urls: list[str] = []
    while True:
        found = re.search(r"(\d+)\s*件中", html)
        total = int(found.group(1)) if found else total
        page_form = parse_form(html, "jit001form2")
        first = int(page_form.get("$Search_StartRange$") or 1)
        last = int(page_form.get("$Search_EndRange$") or 0)
        search_dir = store.root / "search"
        search_dir.mkdir(parents=True, exist_ok=True)
        (search_dir / f"{today}-{first:05d}.html").write_text(html, encoding="utf-8")
        for position, url in enumerate(detail_links(html), start=first):
            if position >= start and url not in urls:
                urls.append(url)
        if len(urls) >= limit or last <= 0 or last >= total:
            return urls[:limit], total
        page_form["$Search_StartRange$"] = str(max(last + 1, start))
        html = decode_html(fetcher.post(RESULT_URL, page_form, referer=RESULT_URL))


def fetch_details(fetcher: PoliteFetcher, urls: list[str], store: RawStore,
                  today: str) -> Counter[str]:
    """詳細ページを取得して原文の置き場に入れる（取得済みのものは取り直さない）。"""
    manifest = store.manifest()
    counts: Counter[str] = Counter()
    for url in urls:
        path = store.detail_path(url)
        if path.exists() and path.stem in manifest:
            counts["cached"] += 1
            continue
        raw = fetcher.get(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        manifest[path.stem] = {
            "url": url,
            "retrieved_at": today,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        }
        store.save_manifest(manifest)
        counts["fetched"] += 1
    return counts


DUPLICATE_REASON = "同じ登録番号のページが複数あり、番号が1つに決まらない"


def mark_duplicate_registrations(items: list[dict[str, Any]]) -> None:
    """同じ登録番号のページが複数あるものは、すべて除外にし、IDにページ名を足して分ける。"""
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        groups.setdefault(item["sources"][0]["source_id"], []).append(item)
    for reg_no, group in groups.items():
        if len({g["sources"][0]["url"] for g in group}) < 2:
            continue
        for item in group:
            item["id"] = f"CB-T1-ja-JPAR-{reg_no}-{Path(item['sources'][0]['url']).stem}"
            item["status"] = "excluded"
            notes = [n for n in (item.get("notes") or "").split("；") if n]
            item["notes"] = "；".join([*notes, DUPLICATE_REASON])


def build_all(store: RawStore) -> tuple[list[dict[str, Any]], int]:
    """取得済みの原文すべてから候補を組み立て直す。（候補、読めなかった件数）を返す。"""
    items: list[dict[str, Any]] = []
    unreadable = 0
    manifest = store.manifest()
    for key in sorted(manifest):
        url, retrieved_at = str(manifest[key]["url"]), str(manifest[key]["retrieved_at"])
        raw = store.detail_path(url).read_bytes()
        item = build_item(Detail(url, retrieved_at, parse_detail(decode_html(raw))))
        if item is None:
            unreadable += 1
        else:
            items.append(item)
    mark_duplicate_registrations(items)
    return items, unreadable


def write_items(items: list[dict[str, Any]], out_file: Path = OUT_FILE) -> int:
    """ID順に1行1問で書く（同じ候補からは同じファイルになる）。件数を返す。"""
    ids = [item["id"] for item in items]
    if len(ids) != len(set(ids)):
        raise ValueError("問題IDが重複している")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(i, ensure_ascii=False) for i in sorted(items, key=lambda i: i["id"])]
    out_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return len(items)


def run(start: int, limit: int, today: str, interval: float = 5.5) -> dict[str, Any]:
    """検索 → 詳細ページの取得 → 取得済みの原文すべてから候補を書き出す。"""
    fetcher = PoliteFetcher(interval=interval)
    store = RawStore()
    urls: list[str] = []
    total = 0
    if limit > 0:
        urls, total = search_detail_urls(fetcher, start, limit, store, today)
    counts = fetch_details(fetcher, urls, store, today)
    items, unreadable = build_all(store)
    written = write_items(items)
    return {
        "total_in_search": total,
        "urls": len(urls),
        "fetched": counts["fetched"],
        "cached": counts["cached"],
        "unreadable": unreadable,
        "status": dict(Counter(i["status"] for i in items)),
        "validity": dict(Counter(i["validity"]["status"] for i in items)),
        "written_total": written,
        "requests": fetcher.requests,
    }
