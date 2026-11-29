"""画面のテスト。一時フォルダに置いた見本だけを読む。"""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from customsbench.i18n import notices
from customsbench.samples import sample_items
from customsbench.web import create_app, is_stale, load_items, pick_spot_check


def _ingested_items() -> list[dict]:
    items = []
    base_jp, base_us = sample_items()[0], sample_items()[1]
    for n, base in enumerate([base_jp] * 6 + [base_us] * 6):
        item = json.loads(json.dumps(base))
        item["id"] = f"CB-T1-{item['lang']}-TEST-{n:04d}"
        item["provenance"]["method"] = "ingested"
        item["answer_origin"] = "official_data"
        items.append(item)
    return items


def _write(path, items) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(i, ensure_ascii=False) for i in items) + "\n"
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    _write(tmp_path / "data" / "candidates" / "test.jsonl", _ingested_items())
    _write(tmp_path / "samples" / "s.jsonl", sample_items()[:1])
    held = sample_items()[0] | {"id": "CB-T1-ja-HELD-0001"}
    _write(tmp_path / "heldout" / "h.jsonl", [held])
    return tmp_path


@pytest.fixture
def client(root):
    return TestClient(create_app(root))


@pytest.mark.parametrize("path", ["/", "/items", "/spot-check", "/items/CB-T1-ja-TEST-0000"])
def test_every_page_shows_both_notices(client, path):
    response = client.get(path)
    assert response.status_code == 200
    for line in notices():
        assert line in response.text


def test_home_counts_everything_but_heldout(client):
    assert "<strong>13</strong>" in client.get("/").text


def test_heldout_is_never_shown(client):
    assert "CB-T1-ja-HELD-0001" not in client.get("/items").text
    assert client.get("/items/CB-T1-ja-HELD-0001").status_code == 404


@pytest.mark.parametrize("path", ["/items/CB-T1-ja-NONE-0001", "/no-such-page"])
def test_not_found_pages_also_show_notices(client, path):
    response = client.get(path)
    assert response.status_code == 404
    for line in notices():
        assert line in response.text


def test_filter_by_jurisdiction(client):
    assert "<strong>6</strong>" in client.get("/items?jurisdiction=US").text


def test_detail_shows_origin_and_source(client):
    text = client.get("/items/CB-T1-ja-TEST-0000").text
    assert "公式データ" in text
    assert "https://example.invalid/customsbench/samples/0001" in text


def test_spot_check_takes_five_per_country_and_repeats(root):
    items = load_items(root)
    first = pick_spot_check(items, "seed-a")
    assert [i["input"]["jurisdiction"] for i in first].count("JP") == 5
    assert [i["input"]["jurisdiction"] for i in first].count("US") == 5
    assert [i["id"] for i in pick_spot_check(items, "seed-a")] == [i["id"] for i in first]


def test_is_stale_after_180_days():
    assert is_stale("2026-01-01", today=date(2026, 11, 23))
    assert not is_stale("2026-11-01", today=date(2026, 11, 23))


def test_t5_item_shows_direction_and_accepted_terms(tmp_path):
    from customsbench.t5 import Term, make_items

    term = Term(1, "food", {"ja": ("緑茶",), "zh": ("绿茶",), "en": ("green tea",)})
    _write(tmp_path / "data" / "candidates" / "t5.jsonl", make_items([term], reviewed_by=None))
    client = TestClient(create_app(tmp_path))
    page = client.get("/items/CB-T5-zh-GLOS-0001").text
    assert "日本語 → 中国語" in page and "緑茶" in page and "绿茶" in page
    assert "AIの推測" in page and all(line in page for line in notices())
    assert 'href="/items/CB-T5-en-GLOS-0001"' in client.get("/items", params={"q": "绿茶"}).text
