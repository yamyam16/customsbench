"""必ず表示する文が、指示書と一字も違わないことを確かめる。"""

from customsbench.__main__ import main
from customsbench.i18n import notices, t

BENCHMARK_NOTICE = (
    "CustomsBenchの問題と正解は、公開資料から作成した研究用のものです。"
    "実際の品目分類や手続の判断には使えません。正解は作成時点の資料にもとづきます。"
)
JUDGEMENT_NOTICE = "判断するのは利用者です。このツールは下調べと記録を担います"


def test_benchmark_notice_matches_brief():
    assert t("notice.benchmark") == BENCHMARK_NOTICE


def test_judgement_notice_matches_brief():
    assert t("notice.judgement") == JUDGEMENT_NOTICE


def test_notices_has_both_in_order():
    assert notices() == [BENCHMARK_NOTICE, JUDGEMENT_NOTICE]


def test_command_output_shows_notices(capsys):
    assert main(["validate", "samples"]) == 0
    out = capsys.readouterr().out
    assert BENCHMARK_NOTICE in out
    assert JUDGEMENT_NOTICE in out
