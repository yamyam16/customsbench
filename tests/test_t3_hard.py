"""T3 の難しい版（課税価格に加える・加えない・除くの見分け）のテスト。"""

import json
import re

import pytest

from customsbench import t3_hard
from customsbench.scoring import group_of, score_file
from customsbench.splits import is_usable
from customsbench.t3 import ADJUSTMENTS, compute
from customsbench.t3 import make_items as make_easy
from customsbench.t3_hard import make_items, render_translations
from customsbench.validate import validate_item

BASE = {"direction": "import", "incoterm": "CIF", "currency": "USD", "invoice_amount": "1000.00",
        "freight": "50.00", "insurance": "2.00", "exchange_rate": "100.00", "rounding": "floor_yen"}
EXPECTED = {"add": "105000", "none": "100000", "subtract": "95000"}


@pytest.mark.parametrize("kind", sorted(ADJUSTMENTS))
def test_each_kind_follows_its_rule(kind):
    effect = ADJUSTMENTS[kind][0]
    given = BASE | {"adjustments": [{"kind": kind, "amount": "50.00", "currency": "USD"}]}
    assert compute(given) == EXPECTED[effect]


def test_yen_amounts_are_added_after_conversion():
    rows = [{"kind": "assist_material", "amount": "30000", "currency": "JPY"},
            {"kind": "assist_transport", "amount": "2000", "currency": "JPY"},
            {"kind": "inland_separate", "amount": "9000", "currency": "JPY"}]
    # 100000 + 30000 + 2000（別払いの国内運賃は加えない）
    assert compute(BASE | {"adjustments": rows}) == "132000"
    fob = BASE | {"incoterm": "FOB", "adjustments": rows[:1]}
    assert compute(fob) == "135200"  # （1000 + 50 + 2）× 100 + 30000


def test_items_are_valid_and_mix_additions_with_traps():
    items = make_items(40)
    assert items == make_items(40)
    for item in items:
        assert validate_item(item) == []
        assert (item["subset"], group_of(item)) == ("T3H", "T3H-ja")
        given = item["input"]
        kinds = [row["kind"] for row in given["adjustments"]]
        effects = {ADJUSTMENTS[k][0] for k in kinds}
        assert "add" in effects and effects & {"none", "subtract"}  # ひっかけが必ず入る
        assert all(row["amount"] in given["scenario"] for row in given["adjustments"])
        assert not {"inland_included", "inland_separate"} <= set(kinds)
        assert ("assist_material" in kinds) == ("assist_transport" in kinds)
        if "duties_included" in kinds:
            assert given["incoterm"] == "DDP" and "inland_included" in kinds
        elif "inland_included" in kinds:
            assert given["incoterm"] == "DAP"
        else:
            assert given["incoterm"] in ("FOB", "CFR", "CIF")
        assert item["rationale"]["refs"][0] == "関税定率法第4条第1項第1号"


def test_private_seed_changes_only_the_rear_half():
    public, private = make_items(8), make_items(8, private_seed=4242)
    assert public[:4] == private[:4]
    assert [i["answer"] for i in public[4:]] != [i["answer"] for i in private[4:]]


def test_validator_recomputes_hard_answers():
    item = make_items(1)[0]
    item["answer"]["value"] = str(int(item["answer"]["value"]) + 1)
    assert any("計算の結果" in message for message in validate_item(item))


def test_hard_items_are_scored_as_their_own_group(tmp_path):
    items = [*make_easy(2), *make_items(2)]
    path = tmp_path / "bench" / "t3.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items),
                    encoding="utf-8")
    rows = [{"id": i["id"], "value": i["answer"]["value"]} for i in items[:3]]
    rows.append({"id": items[3]["id"], "value": "1"})
    answers = tmp_path / "t3.answers.jsonl"
    answers.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    result = score_file(answers, "dev", tmp_path)
    assert sorted(result["groups"]) == ["T3-ja", "T3H-ja"]
    assert result["groups"]["T3H-ja"]["accuracy"] == "0.5000"
    assert "within_1pct" in result["groups"]["T3H-ja"] and "within_1pct" in result["overall"]


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_translations_share_numbers_and_wait_for_review(lang, monkeypatch):
    monkeypatch.setitem(t3_hard.REVIEWED_BY, lang, None)  # 確かめる前の状態
    for ja, item in zip(make_items(12), make_items(12, lang=lang), strict=True):
        assert validate_item(item) == []
        assert item["id"] == ja["id"].replace("-ja-", f"-{lang}-")
        assert (item["lang"], group_of(item)) == (lang, f"T3H-{lang}")
        assert item["answer"] == ja["answer"]  # 数字も正解も日本語版と同じ
        numbers = {k: v for k, v in item["input"].items() if k != "scenario"}
        assert numbers == {k: v for k, v in ja["input"].items() if k != "scenario"}
        text = item["input"]["scenario"]
        assert "{" not in text
        assert all(row["amount"] in text for row in item["input"]["adjustments"])
        assert not re.search("[ぁ-んァ-ヶ]", text + item["prompt"])  # かなが混ざっていない
        # 訳は、依頼者が確かめるまで振り分けない
        assert item["provenance"]["method"] == "translated" and not is_usable(item)
        assert is_usable(ja)
    monkeypatch.setitem(t3_hard.REVIEWED_BY, lang, "確かめた人（架空）")
    assert is_usable(make_items(1, lang=lang)[0])


def test_translation_review_lists_every_kind_in_three_languages():
    text = render_translations(8)
    for lang in ("ja", "zh", "en"):
        assert text.count(f"- {lang}：") == len(ADJUSTMENTS) + 2  # 問題文・説明の型・各事情
        assert f"CB-T3-{lang}-CALH-0001" in text
