"""同じ問題どうしの比べのテスト。一時フォルダの架空の記録だけを使う。"""

import json

import pytest

from customsbench.compare import CompareError, compare, holm, render, sign_test
from customsbench.t3 import make_items


def test_sign_test_is_exact():
    assert sign_test(0, 0) == 1.0 and sign_test(5, 5) == 1.0
    assert sign_test(5, 0) == pytest.approx(2 / 2**5)  # 5問とも A だけ：0.0625
    assert sign_test(10, 0) == sign_test(0, 10) == pytest.approx(2 / 2**10)
    assert sign_test(6, 3) == pytest.approx(2 * (1 + 9 + 36 + 84) / 2**9)


def test_holm_makes_probabilities_larger_and_keeps_the_order():
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert holm([0.5, 0.9]) == pytest.approx([1.0, 1.0]) and holm([]) == []


def _run(root, name, items, wrong, skipped=(), set_name="dev"):
    folder = root / "reports" / "runs" / name
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"set": set_name}), encoding="utf-8")
    rows = []
    for n, item in enumerate(items):
        if n in skipped:
            continue
        value = item["answer"]["value"]
        rows.append({"id": item["id"], "value": str(int(value) + 1) if n in wrong else value})
    (folder / f"trial-1.{set_name}.answers.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    items = make_items(20)
    (tmp_path / "bench").mkdir()
    (tmp_path / "bench" / "t3.jsonl").write_text(
        "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")
    _run(tmp_path, "a", items, wrong={0})
    _run(tmp_path, "b", items, wrong=set(range(1, 12)), skipped={19})  # 19番は呼び出しの失敗
    _run(tmp_path, "held", items, wrong=set(), set_name="test")
    return tmp_path


def test_compare_counts_only_shared_problems(root):
    (row,) = compare("a", "b", root)
    assert (row.group, row.items) == ("T3-ja", 19)  # 片方に答えのない問題は使わない
    assert (row.both, row.only_a, row.only_b, row.neither) == (7, 11, 1, 0)
    assert row.p == pytest.approx(sign_test(11, 1)) and row.verdict == "Aが高い"
    assert compare("b", "a", root)[0].verdict == "Bが高い"
    assert compare("a", "a", root)[0].verdict == "差があるとは言えない"
    assert "| T3-ja | 19 | 7 | 11 | 1 | 0 |" in render([row])


def test_compare_refuses_runs_it_cannot_match(root):
    with pytest.raises(CompareError, match="開発用と試験用"):
        compare("a", "held", root)
    with pytest.raises(CompareError, match="見つからない"):
        compare("a", "none", root)
    (root / "bench" / "t3.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(CompareError, match="いまの集まりにない"):
        compare("a", "b", root)
