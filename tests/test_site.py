"""静的な成績表とデータカードのテスト。一時フォルダの架空の記録だけを使う。"""

import json
import shutil
from datetime import date

from customsbench.fingerprints import group_fingerprints
from customsbench.i18n import notices
from customsbench.samples import sample_items
from customsbench.site import BY_DATE_FILE, build, date_bins, load_items, load_runs
from customsbench.t3 import make_items


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                    encoding="utf-8")


def _run(root, name, is_mock):
    group = {"accuracy": "0.5000", "score_penalized": "0.2000", "coverage": "0.8000"}
    run = {
        "is_mock": is_mock, "set": "test", "date": "2026-11-23", "cost_jpy": "12.34",
        "time": {"total_seconds": 5.0}, "stopped": None, "prompt_template": "v1",
        "prompt_template_hash": "abc123",
        "config": {"name": name, "provider": "anthropic", "model": "claude-opus-5-5",
                   "trials": 1, "effort": "medium", "temperature": None},
        "scores": {"trial-1": {"groups": {"T3-ja": group}}},
    }
    path = root / "reports" / "runs" / name / "run.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")


def test_pages_show_scores_counts_and_notices_but_not_mock(tmp_path):
    items = make_items(4)
    _write(tmp_path / "bench" / "t3.jsonl", items[:2])
    _write(tmp_path / "heldout" / "t3.jsonl", items[2:])
    _write(tmp_path / "heldout" / "runs" / "x" / "test.records.jsonl", [{"id": "noise"}])
    _run(tmp_path, "real-model-run", is_mock=False)
    _run(tmp_path, "mock-run", is_mock=True)
    baseline = {"groups": {"T3-ja": {"accuracy": "0.3333", "score_penalized": "-0.3333",
                                     "coverage": "1.0000"}}}
    path = tmp_path / "reports" / "m2" / "baselines" / "t3-naive.test.score.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(baseline), encoding="utf-8")

    written = build(tmp_path, tmp_path / "site", today=date(2026, 11, 23))
    index, card = (p.read_text(encoding="utf-8") for p in written)
    assert "real-model-run" in index and "mock-run" not in index
    assert "12.34円" in index and "t3-naive" in index and "0.5000" in index
    assert "合計 4問" in card and "T3-ja" in card
    assert "T4（確かめるべき手続）の内訳" not in index  # T4 の成績がなければ出さない
    for page in (index, card):
        assert all(line in page for line in notices())
        assert "2026-11-23" in page


def test_the_current_set_is_preferred_over_a_larger_old_set(tmp_path):
    items = make_items(6)
    _write(tmp_path / "heldout" / "t3.jsonl", items[:4])
    prints = group_fingerprints(items[:4])
    for name, accuracy, count, extra in (
        ("20261101-old", "0.9000", 5, {}),  # 前の集まり（問題が多い。指紋の記録がない）
        ("20261102-now", "0.4000", 4, {"group_fingerprints": prints}),
        ("20261103-other", "0.7000", 6, {"group_fingerprints": {"T3-ja": "0" * 16}}),
    ):
        _run(tmp_path, name, is_mock=False)
        path = tmp_path / "reports" / "runs" / name / "run.json"
        run = json.loads(path.read_text(encoding="utf-8")) | extra
        run["config"]["name"] = "same-setting"
        run["config"]["price_usd_per_mtok"] = {"input": "4", "output": "20"}
        run |= {"usd_jpy": "160", "tokens": {"input": 1000000, "output": 100000},
                "calls_done": 4}
        run["time"]["mean_latency_ms"] = 2500
        run["scores"]["trial-1"]["groups"]["T3-ja"] |= {"accuracy": accuracy, "items": count}
        path.write_text(json.dumps(run), encoding="utf-8")
    (row,) = load_runs(tmp_path, load_items(tmp_path))
    assert (row["cells"]["T3-ja"]["accuracy"], row["cells"]["T3-ja"]["count"]) == ("0.4000", "4")
    # 費用と時間は、載せた実行の分だけ（再利用した返事も含めた定価：(4 + 2) × 160円）
    assert (row["cost"], row["time"], row["note"]) == ("960.00円", "10秒", "")


def test_t4_breakdown_separates_missed_and_extra_laws(tmp_path):
    cell = {"accuracy": "0.7000", "score_penalized": "0.4000", "coverage": "1.0000",
            "items": 10, "partial": "0.8100", "covers_all": "0.9000", "no_extra": "0.7500"}
    old = {"accuracy": "0.6000", "score_penalized": "0.2000", "coverage": "1.0000", "items": 10}
    path = tmp_path / "reports" / "m2" / "baselines" / "t4-nearest.test.score.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"groups": {"T4-ja": cell}}), encoding="utf-8")
    path.with_name("t4-empty.test.score.json").write_text(
        json.dumps({"groups": {"T4-ja": old}}), encoding="utf-8")
    index = build(tmp_path, tmp_path / "site", today=date(2026, 11, 24))[0].read_text(
        encoding="utf-8")
    assert "T4（確かめるべき手続）の内訳" in index
    assert "0.9000" in index and "0.7500" in index and "0.8100" in index
    # 値を記録する前の成績は「-」
    dash = '<td class="num">-</td>'
    assert f'<td class="num">0.6000</td>{dash}{dash}{dash}' in index


def test_months_are_grouped_oldest_first_into_bins_of_ten_or_more():
    japan = ["2024-08"] + ["2026-06"] * 2 + ["2026-07"] * 32 + ["2026-08"] * 64 + ["2026-09"] * 9
    assert date_bins(japan) == [("2024-08", "2026-07"), ("2026-08", "2026-09")]  # 最後の9問は前へ
    spread = (["2022-01"] * 4 + ["2022-05"] * 7 + ["2023-02"] * 10 + ["2024-01"] * 3
              + ["2024-06"] * 2)
    assert date_bins(spread) == [("2022-01", "2022-05"), ("2023-02", "2024-06")]
    assert date_bins(["2025-01"] * 3) == [("2025-01", "2025-01")]  # 少なくても区切りは1つ
    assert date_bins([]) == []


def _dated_t1(n, month):
    item = json.loads(json.dumps(sample_items()[0]))
    item |= {"id": f"CB-T1-ja-JPAR-{n:09d}", "split": "test", "status": "accepted"}
    item["validity"]["valid_from"] = f"{month}-15"
    return item


def test_accuracy_by_ruling_date_is_shown_and_survives_without_the_test_set(tmp_path):
    items = [_dated_t1(n, "2026-08" if n < 12 else "2026-10") for n in range(24)]
    _write(tmp_path / "heldout" / "t1.jsonl", items)
    prints = group_fingerprints(items)
    for name, prints_now in (("20261124-1-now", prints), ("20261124-2-old", {"T1-ja": "0" * 16})):
        _run(tmp_path, name, is_mock=False)
        path = tmp_path / "reports" / "runs" / name / "run.json"
        run = json.loads(path.read_text(encoding="utf-8")) | {"group_fingerprints": prints_now}
        run["config"]["name"] = name
        run["scores"]["trial-1"]["groups"] = {"T1-ja": {
            "accuracy": "0.5000", "score_penalized": "0", "coverage": "1.0000", "items": 24}}
        path.write_text(json.dumps(run), encoding="utf-8")
        right = [{"id": i["id"], "predictions": ["999999"]} for i in items[:12]]  # 8月だけ正解
        _write(tmp_path / "heldout" / "runs" / name / "trial-1.test.answers.jsonl", right)
    index = build(tmp_path, tmp_path / "site")[0].read_text(encoding="utf-8")
    assert "正解の日付ごとの正解率" in index and "2026-08" in index and "12／12" in index
    assert "0／12" in index  # 10月は答えがない（正解ではないものとして数える）
    saved = json.loads((tmp_path / BY_DATE_FILE).read_text(encoding="utf-8"))
    assert [r["label"] for r in saved["T1-ja"]["rows"]] == ["20261124-1-now"]  # 前の集まりは除く
    assert not any(i["id"] in json.dumps(saved) for i in items)  # 問題IDは書かない
    # 公開用の写し（試験用の回答がない）でも、書いておいた数から同じ表が出る
    copy = tmp_path / "copy"
    shutil.copytree(tmp_path / "reports", copy / "reports")
    again = build(copy, copy / "site")[0].read_text(encoding="utf-8")
    assert "12／12" in again and "0／12" in again


def test_backup_zip_has_a_manifest_and_reads_back(tmp_path):
    from datetime import datetime

    from customsbench.backup import make_backup, verify_backup

    _write(tmp_path / "heldout" / "t3.jsonl", make_items(2))
    (tmp_path / "data" / "raw").mkdir(parents=True)
    (tmp_path / "data" / "raw" / "page.html").write_text("<p>原文</p>", encoding="utf-8")
    target, count = make_backup(tmp_path, tmp_path / "backups", now=datetime(2026, 11, 23, 9))
    assert target.name == "customsbench-heldout-20261123-090000.zip" and count == 2
    assert verify_backup(target) == []
