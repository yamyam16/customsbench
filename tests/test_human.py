"""人の基準（問題の選び方・解答の画面・採点・AIとの比べ）のテスト。架空の問題だけを使う。"""

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from customsbench import DATASET_VERSION, ROOT, human
from customsbench.ai_providers import AIConfig, Budget
from customsbench.ai_run import Store, make_plan
from customsbench.human import HumanError, make_sets, read_form
from customsbench.i18n import messages, notices
from customsbench.samples import sample_items
from customsbench.scoring import group_of, load_set
from customsbench.t3_hard import make_items as make_t3h
from customsbench.t4 import CODES
from customsbench.textio import read_json
from customsbench.web import create_app

NOW = datetime(2026, 11, 24, 20, 0, 0)
NAMES = {code: f"架空の法令{n}" for n, code in enumerate(sorted(CODES), start=1)}


def _dev_items(count: int) -> list[dict]:
    """T1・T4（同じ回答書から1問ずつ）と T3H を count 問ずつ。"""
    items = []
    for n in range(1, count + 1):
        t1 = json.loads(json.dumps(sample_items()[0]))
        t1 |= {"id": f"CB-T1-ja-JPAR-{n:09d}", "split": "dev", "status": "accepted"}
        t1["answer"] = {"hs6": "190590", "national_code": "190590319", "code_system": "JP_IMPORT_9"}
        t4 = json.loads(json.dumps(t1))
        t4 |= {"id": f"CB-T4-ja-JPAR-{n:09d}", "task": "T4",
               "answer": {"checks": ["FD"] if n % 2 else []}}
        t4["input"]["candidates"] = [{"code": c, "name": NAMES[c]} for c in sorted(CODES)]
        items += [t1, t4]
    for item in make_t3h(count):
        items.append(item | {"split": "dev", "status": "accepted"})
    return items


def _write(path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(human, "PER_GROUP", 2)
    monkeypatch.setattr(human, "SET_COUNT", 2)
    _write(tmp_path / "bench" / "dev.jsonl", _dev_items(8))
    human.write_sets(tmp_path)
    return tmp_path


@pytest.fixture
def client(root):
    return TestClient(create_app(root), follow_redirects=False)


def _start(client, participant="P1", number="1", condition="closed") -> str:
    form = {"participant": participant, "background": "studying", "condition": condition,
            "set": number}
    response = client.post("/human/start", data=form)
    assert response.status_code == 303, response.text
    return response.headers["location"].split("/")[2]


def _right(item) -> dict:
    """正解を書いたときの、画面の欄。"""
    if item["task"] == "T1":
        return {"p1": item["answer"]["hs6"]}
    if item["task"] == "T3":
        return {"value": item["answer"]["value"]}
    checks = item["answer"]["checks"]
    return {"checks": checks} if checks else {"none": "1"}


def test_sets_are_fixed_and_do_not_share_rulings():
    items = {i["id"]: i for i in _dev_items(70)}
    sets = make_sets(items)
    assert sets == make_sets(dict(reversed(items.items())))  # 並びが違っても同じ
    ids = [i for s in sets.values() for i in s]
    assert len(ids) == len(set(ids)) == 90
    for chosen in sets.values():
        groups = [group_of(items[i]) for i in chosen]
        assert groups == ["T1-ja"] * 10 + ["T3H-ja"] * 10 + ["T4-ja"] * 10
    t1, t4 = ({i.rsplit("-", 1)[1] for i in ids if f"-{x}-" in i} for x in ("T1", "T4"))
    assert len(t1) == len(t4) == 30 and not t1 & t4  # 同じ回答書を2回見せない
    with pytest.raises(HumanError, match="足りない"):
        make_sets({i["id"]: i for i in _dev_items(40)})


def test_the_real_sets_use_dev_questions_only():
    items = load_set("dev", ROOT)
    data = read_json(ROOT / human.SETS_FILE)
    assert all(i in items for ids in data["sets"].values() for i in ids)
    if data["dataset_version"] == DATASET_VERSION:
        assert data["sets"] == make_sets(items)  # 記録した選び方で作り直しても同じ


def test_sets_are_never_rewritten(root):
    with pytest.raises(HumanError, match="もうある"):
        human.write_sets(root)


T1 = {"id": "CB-T1-ja-JPAR-000000001", "task": "T1", "input": {}}
T3 = {"id": "CB-T3-ja-CALH-0001", "task": "T3", "input": {}}
T4 = {"id": "CB-T4-ja-JPAR-000000001", "task": "T4",
      "input": {"candidates": [{"code": "FD", "name": "架空1"}, {"code": "PL", "name": "架空2"}]}}


def test_form_is_read_the_same_way_as_ai_answers():
    form = {"p1": ["１９０５．９０ー３１９"], "p2": ["19"], "p3": [""], "confidence": ["0.75"]}
    assert read_form(T1, form) == {
        "id": T1["id"], "predictions": ["190590319", "190000"], "confidence": 0.75}
    assert read_form(T1, {"p1": ["1905"]})["predictions"] == ["190500"]  # 部分点だけ付く
    assert read_form(T3, {"value": ["６６，４９７，３３６円"]})["value"] == "66497336"
    assert read_form(T4, {"checks": ["PL", "FD", "ZZ"]})["checks"] == ["PL", "FD"]  # 一覧だけ
    assert read_form(T4, {"none": ["1"]})["checks"] == []
    assert read_form(T4, {"action": ["abstain"], "checks": ["FD"]}) == {
        "id": T4["id"], "abstain": True}


@pytest.mark.parametrize(("item", "form"), [
    (T1, {"p1": [""], "p2": ["190590"]}), (T1, {"p1": ["190"]}), (T1, {"p1": ["パン"]}),
    (T3, {"value": [""]}), (T3, {"value": ["約100"]}), (T3, {"value": ["-5"]}),
    (T4, {}), (T4, {"checks": ["FD"], "none": ["1"]}), (T4, {"checks": ["ZZ"]}),
])
def test_unclear_forms_are_not_saved(item, form):
    with pytest.raises(HumanError):
        read_form(item, form)


def test_question_pages_show_no_answer_and_no_way_to_it(client, root):
    session = _start(client)
    items = load_set("dev", root)
    for number, item_id in enumerate(human.load(root, session)["ids"], start=1):
        text = client.get(f"/human/{session}/{number}").text
        item = items[item_id]
        assert all(line in text for line in notices())
        assert item_id not in text and item_id.rsplit("-", 1)[1] not in text.replace(session, "")
        assert "/items" not in text and "/spot-check" not in text  # 正解のある画面への入り口
        for source in item["sources"]:
            assert source["url"] not in text
        if item["task"] == "T1":
            assert item["answer"]["hs6"] not in text and "19059" not in text
        elif item["task"] == "T3":
            assert item["answer"]["value"] not in text
        else:
            assert " checked" not in text and 'value="FD"' in text  # 選択肢はあるが印はない
        assert "rationale" not in text and (item["rationale"] or {}).get("summary", "@") not in text


def test_answers_are_saved_resumed_and_scored_like_ai(client, root):
    session = _start(client)
    items = load_set("dev", root)
    ids = human.load(root, session)["ids"]
    first = client.post(f"/human/{session}/1", data={"p1": "1234"} | {"seconds": "12.5"})
    assert first.status_code == 303 and first.headers["location"].endswith("/2")
    client.post(f"/human/{session}/1", data=_right(items[ids[0]]) | {"seconds": "7.5", "seen": "1"})
    row = human.load(root, session)["rows"][ids[0]]
    assert (row["seconds"], row["visits"], row["seen"]) == (20.0, 2, True)  # 書き直すと足す
    assert 'value="190590"' in client.get(f"/human/{session}/1").text  # 続きから直せる
    client.post(f"/human/{session}/2", data={"action": "abstain"})
    for number, item_id in enumerate(ids[2:5], start=3):
        client.post(f"/human/{session}/{number}", data=_right(items[item_id]))
    review = client.get(f"/human/{session}").text
    assert "まだ答えていない問題が 1問" in review and items[ids[0]]["answer"]["hs6"] not in review
    assert client.get(f"/human/{session}/result").status_code == 303  # 採点の前は見られない
    early = client.post(f"/human/{session}/finish")
    assert early.status_code == 400 and "1問" in early.text  # 途中のまま確定させない
    assert client.post(f"/human/{session}/finish", data={"confirm": "1"}).status_code == 303
    found = human.results(root, human.load(root, session))
    t1, t4 = found["groups"]["T1-ja"], found["groups"]["T4-ja"]
    assert (t1["correct"], t1["abstained"], t1["score_penalized"]) == (1, 1, "0.5000")
    assert (t1["seen"], t1["correct_unseen"]) == (1, 0)  # 前に見た問題を除いた点も出す
    assert (t4["correct"], t4["missing"], t4["items"]) == (1, 1, 2)
    assert found["groups"]["T3H-ja"]["correct"] == 2
    page = client.get(f"/human/{session}/result").text
    assert all(line in page for line in notices()) and "190590319" in page
    late = client.post(f"/human/{session}/6", data=_right(items[ids[5]]))
    assert late.status_code == 409  # 採点した後は変えられない


def test_result_waits_while_someone_is_solving_the_same_set(client, root):
    done, _ = _start(client), _start(client, "P2")
    client.post(f"/human/{done}/2", data={"action": "abstain"})
    client.post(f"/human/{done}/finish", data={"confirm": "1"})
    page = client.get(f"/human/{done}/result")
    assert page.status_code == 409 and all(line in page.text for line in notices())


def test_the_same_person_solves_a_set_once(client):
    _start(client)
    again = client.post("/human/start", data={"participant": "P1", "background": "studying",
                                              "condition": "open", "set": "1"})
    assert again.status_code == 400 and "1回だけ" in again.text
    _start(client, "P1", "2")  # 別の組は解ける


@pytest.mark.parametrize("form", [
    {"participant": "山田", "background": "studying", "condition": "closed", "set": "1"},
    {"participant": "P1", "background": "studying", "condition": "closed", "set": "9"},
    {"participant": "P1", "background": "x", "condition": "closed", "set": "1"}, {},
])
def test_wrong_starts_are_refused_and_write_nothing(client, root, form):
    assert client.post("/human/start", data=form).status_code == 400
    assert human.sessions(root) == []


def test_bad_input_shows_the_reason_and_keeps_the_text(client):
    session = _start(client)
    response = client.post(f"/human/{session}/1", data={"p1": "パン", "seconds": "41.5"})
    assert response.status_code == 400 and "パン" in response.text and "数字" in response.text
    assert 'id="seconds" value="41.5"' in response.text  # それまでの時間も失わない
    assert 'id="seconds" value="0"' in client.get(f"/human/{session}/1").text
    nan = client.post(f"/human/{session}/1", data={"p1": "190590", "seconds": "nan"})
    assert nan.status_code == 303


@pytest.mark.parametrize("path", ["/human/../secret", "/human/P1-set1-closed-20260101-000000",
                                  "/human/..%2F..%2Fheldout", "/human/x/1"])
def test_unknown_sessions_are_not_found(client, path):
    assert client.get(path).status_code == 404


def test_other_sites_cannot_send_or_open(client, root):
    form = {"participant": "P1", "background": "studying", "condition": "closed", "set": "1"}
    bad = client.post("/human/start", data=form, headers={"origin": "https://evil.invalid"})
    assert bad.status_code == 403 and human.sessions(root) == []
    assert client.get("/human", headers={"host": "evil.invalid"}).status_code == 400
    same = client.post("/human/start", data=form, headers={"origin": "http://testserver"})
    assert same.status_code == 303


def test_ai_answers_to_the_same_questions_are_compared(root):
    session = human.start(root, "P1", "studying", "closed", 1, NOW)
    items = load_set("dev", root)
    for number, item_id in enumerate(session["ids"], start=1):
        form = {k: v if isinstance(v, list) else [v] for k, v in _right(items[item_id]).items()}
        human.record(root, session, number, read_form(items[item_id], form), 30)
    human.finish(root, session, NOW)
    folder = root / "reports" / "runs" / "20261124-210000-x-dev"
    run = {"run_id": folder.name, "set": "dev", "is_mock": False, "config": {"name": "x"}}
    _write(folder / "trial-1.dev.answers.jsonl",
           [{"id": i, "abstain": True} for i in session["ids"]])
    (folder / "run.json").write_text(json.dumps(run), encoding="utf-8")
    found = human.results(root, session)
    assert [(r.group, r.only_a, r.only_b) for r in found["ai"][0]["rows"]] == [
        ("T1-ja", 2, 0), ("T3H-ja", 2, 0), ("T4-ja", 2, 0)]
    text = human.render(session, found)
    assert "人だけ 2" in text and "2／2" in text and session["ids"][0] not in text
    short = [{"id": i, "abstain": True} for i in session["ids"][1:]]
    _write(folder / "trial-1.dev.answers.jsonl", short)  # 1問でも欠けていれば比べない
    assert human.results(root, session)["ai"] == []


def test_results_are_published_only_as_counts(root):
    from customsbench.site import build

    session = human.start(root, "P1", "studying", "closed", 1, NOW)
    items = load_set("dev", root)
    for number, item_id in enumerate(session["ids"][:3], start=1):
        form = {k: v if isinstance(v, list) else [v] for k, v in _right(items[item_id]).items()}
        human.record(root, session, number, read_form(items[item_id], form), 30, seen=number == 1)
    with pytest.raises(HumanError, match="まだ採点"):
        human.publish(root, session["session"])  # 採点の前は載せない
    human.finish(root, session, NOW)
    folder = root / "reports" / "runs" / "20261124-210000-x-dev"
    _write(folder / "trial-1.dev.answers.jsonl",
           [{"id": i, "abstain": True} for i in session["ids"]])
    (folder / "run.json").write_text(json.dumps(
        {"run_id": folder.name, "set": "dev", "is_mock": False, "config": {"name": "x"}}),
        encoding="utf-8")
    path = human.publish(root, session["session"])
    text = path.read_text(encoding="utf-8")
    assert path.name == "P1-set1-closed.json"
    for secret in (*session["ids"], session["session"], "20:00", "2026-11-24T"):
        assert secret not in text  # 問題ID・記録の名前・時刻は書かない
    data = json.loads(text)
    t1 = data["groups"]["T1-ja"]
    assert (t1["correct"], t1["items"], t1["seen"], t1["correct_unseen"]) == (2, 2, 1, 1)
    assert data["groups"]["T4-ja"]["missing"] == 2 and data["date"] == "2026-11-24"
    assert data["ai"][0]["groups"]["T1-ja"]["correct"] == 0
    assert data["ai"][0]["versus"][0] == {
        "group": "T1-ja", "both": 0, "only_human": 2, "only_ai": 0, "neither": 0,
        "p_holm": 1.0, "verdict": "差があるとは言えない"}
    with pytest.raises(HumanError, match="もうある"):
        human.publish(root, session["session"])
    index = build(root, root / "site")[0].read_text(encoding="utf-8")
    assert "P1（人）" in index and "通関士試験の勉強中" in index and "2／2" in index
    assert session["ids"][0] not in index


def test_ai_run_can_be_limited_to_the_same_questions(root):
    mock = AIConfig(name="mock", provider="mock", model="mock-1")
    budget = Budget(monthly_cap_jpy=3000, usd_jpy=160)
    ids = set(human.set_ids(1, root))
    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(mock, budget, "dev", store, "2026-11", root=root, only_ids=ids)
    assert {c.item["id"] for c in plan.calls} == ids and len(plan.calls) == 6


def test_sets_with_missing_questions_are_refused(root):
    _write(root / "bench" / "dev.jsonl", _dev_items(1))
    with pytest.raises(HumanError, match="振り分け"):
        human.set_ids(1, root)


def test_every_text_the_pages_use_exists():
    keys = messages()
    for name in ("background", "condition", "task"):
        values = {"background": human.BACKGROUNDS, "condition": human.CONDITIONS,
                  "task": ("T1", "T3", "T4")}[name]
        assert all(f"human.{name}.{v}" in keys for v in values)
    assert all(f"human.confidence.{c}" in keys for c in human.CONFIDENCES)
