"""日本の事前教示回答の取り込み（通信しない部分）のテスト。架空のページだけを使う。"""

import json
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import pytest

from customsbench.ingest.fetch import MIN_INTERVAL, FetchError, PoliteFetcher
from customsbench.ingest.jp_advance_rulings import (
    Detail,
    build_item,
    decode_html,
    detail_links,
    exclusion_reasons,
    mark_duplicate_registrations,
    parse_detail,
    parse_form,
    rationale_refs,
    validity_for,
    write_items,
)
from customsbench.validate import validate_item

FIXTURES = Path(__file__).parent / "fixtures"
DETAIL_URL = "https://www.customs.go.jp/tetsuzuki_search/bunrui/J9/26/J92600001.htm"


def _fields() -> dict[str, str]:
    raw = (FIXTURES / "jp_detail_fictional.html").read_bytes()
    return parse_detail(decode_html(raw))


def _item(fields: dict[str, str] | None = None) -> dict | None:
    return build_item(Detail(DETAIL_URL, "2026-11-23", fields or _fields()))


def test_parse_detail_reads_rows_even_with_unclosed_cell():
    fields = _fields()
    assert fields["登録番号"] == "999000001"
    assert fields["税番"] == "9999.99-999"
    assert fields["貨物概要"] == "テスト用の架空の貨物 材質：架空の木材"
    assert "分類理由" in fields


def test_build_item_is_valid():
    item = _item()
    assert item is not None
    assert validate_item(item) == []
    assert item["id"] == "CB-T1-ja-JPAR-999000001"
    assert item["answer"]["hs6"] == "999999"
    assert item["answer"]["national_code"] == "999999999"
    assert item["status"] == "candidate"
    assert item["answer_origin"] == "official_data"


def test_build_item_keeps_only_needed_facts():
    item = _item()
    assert item is not None
    text = json.dumps(item, ensure_ascii=False)
    assert "本品は架空の見本であり" not in text  # 分類理由の文章は入れない
    assert item["rationale"]["refs"] == ["通則1", "第99.99項"]
    assert "PDL1.0" in item["sources"][0]["attribution"]
    assert "加工して作成" in item["sources"][0]["attribution"]


def test_validity_is_capped_before_hs2028():
    item = _item()
    assert item is not None
    assert item["validity"]["valid_until"] == "2027-12-31"
    assert item["validity"]["status"] == "active"


def test_validity_three_years_then_expired():
    v = validity_for(date(2022, 5, 10), as_of=date(2026, 11, 23))
    assert (v["valid_until"], v["hs_version"], v["status"]) == ("2025-05-09", "HS2022", "expired")


def test_validity_expiry_comes_before_old_hs_version():
    v = validity_for(date(2021, 12, 10), as_of=date(2026, 11, 23))
    assert (v["hs_version"], v["status"]) == ("HS2017", "expired")
    assert "推定" in v["note"]


def test_validity_old_hs_version_is_outdated_while_still_valid():
    v = validity_for(date(2021, 3, 1), as_of=date(2022, 6, 1))
    assert (v["valid_until"], v["status"]) == ("2024-02-29", "outdated")


def test_validity_leap_day():
    assert validity_for(date(2020, 2, 29), as_of=date(2020, 3, 1))["valid_until"] == "2023-02-27"


def test_split_classification_is_excluded_but_valid():
    fields = _fields() | {"分類理由": "本品は分離課税とする。（参考）③シール：3919.90-090"}
    reasons = exclusion_reasons(fields)
    assert any("分離" in r for r in reasons)
    assert any("ほかの番号" in r for r in reasons)
    item = _item(fields)
    assert item is not None
    assert item["status"] == "excluded"
    assert item["notes"]
    assert validate_item(item) == []


def test_company_name_is_excluded():
    fields = _fields() | {"貨物概要": "架空の見本 製造者：テスト株式会社"}
    assert "会社名らしき語を含む" in exclusion_reasons(fields)
    item = _item(fields)
    assert item is not None and item["status"] == "excluded"
    assert "テスト株式会社" not in json.dumps(item, ensure_ascii=False)  # 品名と記述は記録しない
    assert validate_item(item) == []


def test_unreadable_code_is_skipped():
    assert _item(_fields() | {"税番": "9999.99"}) is None


def test_rationale_refs_normalizes_full_width():
    refs = rationale_refs("通則３（ｂ）解説（Ⅹ）及び同表第３９．２６項")
    assert refs == ["通則3(b)", "第39.26項"]


def test_result_page_links_and_paging_fields():
    html = decode_html((FIXTURES / "jp_result_fictional.html").read_bytes())
    assert len(detail_links(html)) == 3  # 重複は1つにまとめる
    form = parse_form(html, "jit001form2")
    assert (form["$Search_StartRange$"], form["$Search_EndRange$"]) == ("1", "3")
    assert "次へ" not in form.values()  # ボタンは送らない


def test_pages_sharing_a_registration_number_are_excluded_with_unique_ids():
    a = _item()
    other_url = DETAIL_URL.replace("J92600001", "J92600002")
    b = build_item(Detail(other_url, "2026-11-23", _fields() | {"税番": "8888.88-888"}))
    single = build_item(Detail(DETAIL_URL, "2026-11-23", _fields() | {"登録番号": "999000009"}))
    assert a and b and single
    mark_duplicate_registrations([a, b, single])
    assert a["id"] != b["id"]
    assert a["id"].endswith("-J92600001")
    assert (a["status"], b["status"], single["status"]) == ("excluded", "excluded", "candidate")
    assert "同じ登録番号" in a["notes"]
    assert validate_item(a) == [] and validate_item(b) == []


def test_write_items_is_sorted_and_repeatable(tmp_path):
    out = tmp_path / "c.jsonl"
    a = _item()
    b = _item(_fields() | {"登録番号": "999000000"})
    assert a and b
    write_items([a, b], out)
    first = out.read_bytes()
    write_items([b, a], out)
    assert out.read_bytes() == first
    assert json.loads(first.decode("utf-8").splitlines()[0])["id"].endswith("999000000")
    with pytest.raises(ValueError):
        write_items([a, a], out)


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _flaky_fetcher(monkeypatch, failures: int) -> tuple[PoliteFetcher, list[float], list[str]]:
    slept: list[float] = []
    calls: list[str] = []
    fetcher = PoliteFetcher(clock=lambda: 0.0, sleep=slept.append, retry_waits=(7.0, 9.0))

    def fake_open(request: urllib.request.Request, timeout: float) -> _FakeResponse:
        calls.append(request.full_url)
        if len(calls) <= failures:
            raise urllib.error.URLError("一時的な切断")
        return _FakeResponse(b"ok")

    monkeypatch.setattr(fetcher._opener, "open", fake_open)
    return fetcher, slept, calls


def test_fetcher_retries_after_connection_error(monkeypatch):
    fetcher, slept, calls = _flaky_fetcher(monkeypatch, failures=1)
    assert fetcher._open(urllib.request.Request("https://example.invalid/a")) == b"ok"
    assert len(calls) == 2
    assert 7.0 in slept


def test_fetcher_gives_up_after_retries(monkeypatch):
    fetcher, _, calls = _flaky_fetcher(monkeypatch, failures=5)
    with pytest.raises(FetchError):
        fetcher._open(urllib.request.Request("https://example.invalid/a"))
    assert len(calls) == 3  # 最初の1回と、試し直し2回


def test_fetcher_waits_at_least_min_interval():
    now = [100.0]
    slept: list[float] = []
    fetcher = PoliteFetcher(interval=1.0, clock=lambda: now[0], sleep=slept.append)
    assert fetcher.interval == MIN_INTERVAL  # 5秒より短くはできない
    fetcher.wait_for("example.invalid")
    now[0] += 2.0
    fetcher.wait_for("example.invalid")
    assert slept == [MIN_INTERVAL - 2.0]
