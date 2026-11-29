"""米国 CBP の週報からの取り込み（通信しない部分）のテスト。架空の週報の文字だけを使う。"""

import json
from pathlib import Path

import pytest

from customsbench.ingest.fetch import FetchError
from customsbench.ingest.us_bulletins import (
    LISTING_URL,
    BulletinStore,
    build_item,
    bulletin_label,
    choose_pdf,
    description_from_facts,
    download,
    find_rulings,
    gri_refs,
    holding_problem,
    tariff_digits,
    year_of,
)
from customsbench.ingest.us_code_check import check_code, quoted_chain, read_table
from customsbench.validate import validate_item

TEXT = (Path(__file__).parent / "fixtures" / "us_bulletin_fictional.txt").read_text(
    encoding="utf-8"
)
DOC = "https://www.cbp.gov/document/bulletins/customs-bulletin-weekly-vol-99-january-7-2026-no-1"
ENTRY = {
    "url": "https://www.cbp.gov/x/fictional.pdf",
    "doc_page": DOC,
    "retrieved_at": "2026-11-23",
}


def test_find_rulings_tells_final_from_proposed():
    final, proposed = find_rulings(TEXT)
    assert (final.ruling_id, final.final, final.codes) == ("H999001", True, ("97979797",))
    assert final.title == "FICTIONAL WIDGETS"
    assert final.revoked == ("N999000",)
    assert (proposed.ruling_id, proposed.final) == ("H999002", False)
    assert proposed.codes == ("88888888", "7777777700")


def test_description_drops_hints_and_page_heads():
    final = find_rulings(TEXT)[0]
    assert final.description.startswith("The fictional widget is a small hand-held device")
    assert "purposes only" in final.description  # 行末のハイフンをつないだ
    assert "1111.11.11" not in final.description  # 古い分類の手がかりは落とす
    assert "N999000" not in final.description
    assert "CUSTOMS BULLETIN" not in final.description
    assert "EXAMPLE TRADING" not in final.description  # 宛先の会社名は入らない


def test_build_item_is_valid_and_cites_the_bulletin():
    item, reason = build_item(find_rulings(TEXT)[0], ENTRY)
    assert reason == "candidate"
    assert item is not None
    assert validate_item(item) == []
    assert item["id"] == "CB-T1-en-USHQ-H999001"
    assert item["answer"]["hs6"] == "979797"
    assert item["answer"]["national_code"] == "97979797"
    assert item["rationale"]["refs"] == ["GRI 1", "GRI 3(b)", "GRI 6"]
    assert "Vol. 99, No. 1" in item["sources"][0]["title"]
    assert item["sources"][0]["terms"] == "U.S. Government Work"
    assert item["validity"]["status"] == "active"
    assert "N999000" in item["notes"]


def test_proposed_and_multi_code_rulings_are_not_used():
    proposed = find_rulings(TEXT)[1]
    assert build_item(proposed, ENTRY) == (None, "proposed")


def test_company_names_in_description_are_excluded():
    final = find_rulings(TEXT)[0]
    fields = {**final.__dict__, "description": final.description + " Made by Acme Inc."}
    changed = type(final)(**fields)
    item, reason = build_item(changed, ENTRY)
    assert reason == "excluded"
    assert item is not None and item["status"] == "excluded"
    assert "Acme" not in json.dumps(item)  # 品名と記述は記録しない
    assert validate_item(item) == []


def test_chapter_98_99_codes_are_not_used():
    final = find_rulings(TEXT)[0]
    fields = {**final.__dict__, "codes": ("99038815",)}
    assert build_item(type(final)(**fields), ENTRY) == (None, "chapter_98_99")


def test_title_comes_from_the_rulings_own_notice():
    # 2つ目の通知の題名が読めないときに、1つ目の通知の題名を借りない
    second = (
        "\nREVOCATION OF ONE RULING LETTER\nAGENCY: U.S. Customs and Border Protection.\n"
        "ACTION: Notice of revocation of one ruling letter.\nAttachment\n"
        "HQ H999003\nMay 5, 2025\nOT:RR:CTF:TEST H999003 ABC\nCATEGORY: Classification\n"
        "TARIFF NO.: 5555.55.55\nRE: Revocation of NY N999009; tariff classification of a potty "
        "chair\nFACTS:\nThe potty chair is a small seat made of molded plastic with a removable "
        "bowl, a splash guard and four legs, intended for toddlers.\nISSUE:\nX\nHOLDING:\nY\n"
    )
    rulings = find_rulings(TEXT.split("PROPOSED REVOCATION")[0] + second)
    assert [r.title for r in rulings] == ["FICTIONAL WIDGETS", "potty chair"]


def test_lead_in_variants_are_removed():
    facts = (
        "The facts, as stated in NY N123456, are as follows: The bag is made of cotton. "
        "HQ 965246 describes the bag as follows: It has two handles. "
        "NY K82923 described the item, as follows: It is blue."
    )
    expected = "The bag is made of cotton. It has two handles. It is blue."
    assert description_from_facts(facts) == expected


class _FakeFetcher:
    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def get(self, url: str) -> bytes:
        self.calls.append(url)
        return self.pages[url]


def test_download_refetches_issues_that_only_have_an_index(tmp_path):
    store = BulletinStore(tmp_path)
    doc = "/document/bulletins/customs-bulletin-weekly-vol-53-may-1-2019-no-17"
    old = {"url": "https://www.cbp.gov/a/Vol_53_Index.pdf", "doc_page": "https://www.cbp.gov" + doc}
    store.save_manifest({"Vol_53_Index": old | {"retrieved_at": "2026-11-23"}})
    pages = {
        LISTING_URL: f'<a href="{doc}">x</a>'.encode(),
        "https://www.cbp.gov" + doc: b'<a href="/a/Vol_53_Index.pdf">i</a>'
        b'<a href="/a/Vol_53_complete.pdf">c</a>',
        "https://www.cbp.gov/a/Vol_53_complete.pdf": b"%PDF-fictional",
    }
    counts = download(_FakeFetcher(pages), range(2019, 2020), store, "2026-11-23")
    assert counts["fetched"] == 1
    assert "Vol_53_complete" in store.manifest()


class _BrokenFetcher(_FakeFetcher):
    def get(self, url: str) -> bytes:
        if url == LISTING_URL:
            return super().get(url)
        self.calls.append(url)
        raise FetchError("一時的な切断")


def test_download_skips_failed_issues_and_stops_after_three(tmp_path):
    base = "/document/bulletins/customs-bulletin-weekly-vol-53-may"
    docs = [f"{base}-{d}-2019-no-{d}" for d in range(1, 6)]
    listing = "".join(f'<a href="{d}">x</a>' for d in docs).encode()
    fetcher = _BrokenFetcher({LISTING_URL: listing})
    counts = download(fetcher, range(2019, 2020), BulletinStore(tmp_path), "2026-11-23")
    assert counts["failed"] == 3
    assert counts["stopped_after_failures"] == 1
    assert len(fetcher.calls) == 1 + 3  # 一覧と、失敗した3号だけ


def test_small_helpers():
    assert tariff_digits("9619.00.61; 9619.00.6400 and 9619.00.74") == [
        "96190061", "9619006400", "96190074",
    ]
    assert description_from_facts("Item is red. It is classified in 1234.56.78.") == "Item is red."
    assert gri_refs("By application of GRI 1 and 6, the item is classified") == ["GRI 1", "GRI 6"]
    assert bulletin_label(DOC) == "Customs Bulletin and Decisions, Vol. 99, No. 1 (January 7, 2026)"
    assert year_of("/document/bulletins/customs-bulletin-weekly-vol-59-may-1-2025-no-17") == 2025
    assert choose_pdf(["/a/Vol_53_Index.pdf", "/a/Vol_53_complete.pdf"]) == "/a/Vol_53_complete.pdf"
    assert choose_pdf(["/a/index.pdf", "/a/b.pdf"]) == "/a/b.pdf"


def test_names_and_model_numbers_are_masked_but_ordinary_words_stay():
    from customsbench.ingest.us_bulletins import mask_names, mask_title

    text = ("The items, parts # 545033 and 545034, are designed for Examplecorp automobiles. "
            "Fictiva’s PlayBox 3 uses Bluetooth and USB. "
            "It weighs 12000 grams and is made in China.")
    masked, count = mask_names(text)
    assert "Examplecorp" not in masked and "Fictiva" not in masked and "PlayBox" not in masked
    assert "545033" not in masked and "545034" not in masked and count >= 5
    assert "Bluetooth and USB" in masked and "12000 grams" in masked and "China" in masked
    assert mask_names(masked) == (masked, 0)  # 伏せた後に、伏せるものは残らない
    title, n = mask_title("The Fictiva Zoneplayer And Automotive Fuel Pump")
    assert (title, n) == ("The [name] And Automotive Fuel Pump", 2)


def test_built_items_have_no_unchecked_capitalized_words():
    from customsbench.ingest.us_bulletins import mask_names

    final = find_rulings(TEXT)[0]
    fields = {**final.__dict__, "description": final.description + " It fits Examplecorp cars."}
    item, _ = build_item(type(final)(**fields), ENTRY)
    assert item is not None and "Examplecorp" not in json.dumps(item)
    assert mask_names(item["input"]["description"])[1] == 0
    assert "置き換えた" in item["notes"]


def test_heading_number_must_agree_with_the_holding():
    good = "are classified in subheading 9797.97.97, HTSUS, which provides for “Widgets: Other.”"
    assert holding_problem("97979797", good) is None
    assert holding_problem("9797979700", good) is None  # 見出しが10桁でも、8桁が合えばよい
    # 見出しの誤植、結論に番号がない
    assert "違う" in holding_problem("97797997", good)
    assert "違う" in holding_problem("97979797", "The widgets are classified as widgets.")
    # 品物が2つ以上ある（番号が分かれる）
    two = good + " The boxed widgets are classified in subheading 4819.20.00, HTSUS."
    assert "別の番号" in holding_problem("97979797", two)
    # 引用した文言の中の番号と、第98・99類（追加関税など）は数えない
    quoted = good.replace("Widgets", "Widgets, other than those of subheading 4819.20.00")
    assert holding_problem("97979797", quoted) is None
    assert holding_problem("97979797", good + " See heading 9903.88.03, HTSUS.") is None


def test_items_with_a_problem_in_the_holding_are_excluded_with_the_reason():
    final = find_rulings(TEXT)[0]
    fields = {f: getattr(final, f) for f in final.__dataclass_fields__}
    fields["holding"] = "The widgets are classified in subheading 1234.56.78, HTSUS."
    item, reason = build_item(type(final)(**fields), ENTRY)
    assert (reason, item["status"]) == ("excluded", "excluded")
    assert "見出しの番号が結論の番号と違う" in item["notes"]
    assert item["input"]["description"] == final.description  # 名前の問題ではないので記録する


def test_old_rulings_become_active_only_when_checked():
    final = find_rulings(TEXT)[0]
    fields = {f: getattr(final, f) for f in final.__dataclass_fields__}
    fields["ruling_date"] = "March 2, 2020"
    old = type(final)(**fields)
    assert build_item(old, ENTRY)[0]["validity"]["status"] == "outdated"
    checked = {final.ruling_id: {"result": "unchanged", "usable_code": "97979797"}}
    item = build_item(old, ENTRY, checked)[0]
    assert (item["validity"]["status"], item["validity"]["hs_version"]) == ("active", "HS2022")
    assert item["validity"]["valid_from"] == "2020-03-02"
    assert "HS2017 の時期" in item["validity"]["note"] and validate_item(item) == []


TABLE = "0208.90 ex 0208.90 scope\nnew heading 85.24 such as 84.13 and 90.13\n0403.2 0403.10\n"


def test_changed_codes_include_headings_named_without_a_subheading():
    table = read_table(TABLE + " ".join(f"{n}.10" for n in range(1000, 1200)))
    assert not table.unchanged("020890") and not table.unchanged("040320")
    assert not table.unchanged("901380")  # 項（90.13）だけが挙がっている
    assert table.unchanged("392690")
    with pytest.raises(ValueError, match="読めていない"):
        read_table(TABLE)  # 表を読めていないのに「変わっていない」としない


HOLDING = ("The “Lucky Cat” bank is classified in subheading 3924.90.56, HTSUS, which provides for "
           "“Tableware, of plastics: [o]ther: Of man-made fibers: Other.” The 2019 rate is 3.4%.")


def _line(number, text):
    return {"htsno": number, "description": text}


def test_code_check_needs_the_same_number_and_the_same_wording():
    assert quoted_chain(HOLDING)[-1] == "Other"  # 品物の名前の引用は使わない
    lines = [_line("3924.90.56", "Other"), _line("3924.90.56.10", "Gates"),
             _line("3924.90.56.50", "Other")]
    assert check_code("39249056", HOLDING, lines) == ("unchanged", "39249056")
    assert check_code("3924905650", HOLDING, lines) == ("unchanged", "3924905650")
    # 10桁がいまの表になければ、8桁までを使う
    assert check_code("3924905699", HOLDING, lines) == ("unchanged", "39249056")
    assert check_code("39249056", HOLDING, []) == ("number_gone", None)
    changed = [_line("3924.90.56", "Gates for confining children")]
    assert check_code("39249056", HOLDING, changed) == ("text_differs", None)
    assert check_code("39249056", "classified in 3924.90.56.", lines) == ("no_quote", None)
    # 表記の違い（角かっこ、ハイフン、単位の印）はならす
    same = HOLDING.replace("man-made fibers: Other", "manmade fibers")
    assert check_code("42029231", same, [_line("4202.92.31", "Of <il>man-made</il> fibers")]
                      ) == ("unchanged", "42029231")


def test_rulings_revoked_later_are_marked(tmp_path):
    from customsbench.ingest import us_bulletins as us

    store = BulletinStore(tmp_path)
    first = TEXT.replace("H999001", "H999003")
    second = TEXT.replace("N999000", "H999003")  # 後の裁定が H999003 を取り消す
    manifest = {}
    for n, text in ((1, first), (2, second)):
        url = f"https://www.cbp.gov/x/fictional-{n}.pdf"
        manifest[url] = ENTRY | {"url": url, "doc_page": DOC.replace("no-1", f"no-{n}")}
        path = store.text_path(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    store.save_manifest(manifest)
    items = {i["id"].rsplit("-", 1)[1]: i for i in us.build_all(store)[0]}
    assert items["H999003"]["validity"]["status"] == "revoked"
    assert "HQ H999001" in items["H999003"]["notes"]
    assert items["H999001"]["validity"]["status"] == "active"
