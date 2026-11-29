"""共通データ契約（暫定）の検証のテスト。"""

import copy
import json

from customsbench import ROOT
from customsbench.contract import check_digit, valid_container_number, validate_shipment

EXAMPLE = json.loads(
    (ROOT / "contracts" / "v0.1-provisional" / "example.shipment.json").read_text(encoding="utf-8")
)


def test_example_from_the_brief_is_valid():
    assert validate_shipment(EXAMPLE) == []


def test_check_digit_of_the_brief_example():
    assert check_digit("CSQU305438") == 3  # 指示書の例：CSQU3054383 は検査数字3
    assert valid_container_number("CSQU3054383")
    assert not valid_container_number("CSQU3054384")


def test_wrong_check_digit_is_an_error():
    ship = copy.deepcopy(EXAMPLE)
    ship["transport"]["containers"][0]["number"] = "CSQU3054384"
    ship["lines"][0]["container_number"] = "CSQU3054384"
    assert any("検査数字" in message for message in validate_shipment(ship))


def test_unknown_top_level_field_is_an_error():
    assert validate_shipment(EXAMPLE | {"unknown": 1})


def test_ext_can_hold_project_fields():
    assert validate_shipment(EXAMPLE | {"ext": {"customsbench": {"anything": [1, 2]}}}) == []


def test_ai_extraction_needs_confidence():
    ship = copy.deepcopy(EXAMPLE)
    del ship["documents"][0]["fields"]["totals.amount"]["confidence"]
    assert validate_shipment(ship)


def test_amount_needs_two_decimals_and_required_fields_cannot_be_null():
    ship = copy.deepcopy(EXAMPLE)
    ship["totals"]["amount"] = "22500"
    assert validate_shipment(ship)
    assert validate_shipment(EXAMPLE | {"shipment_id": None})
