"""AIでの試験の仕組み（問題文の型・伏せ字・読み取り・提供元・見積もり・実行）のテスト。

有料の提供元は呼ばない（偽の相手を差し込む）。.env も読まない（一時フォルダの偽のファイルだけ）。
"""

import json
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from customsbench.ai_prompt import parse, redact, render
from customsbench.ai_providers import (
    AIConfig,
    AIError,
    AnthropicProvider,
    Budget,
    MockProvider,
    OpenAICompatibleProvider,
    Reply,
    make_provider,
    read_secret,
)
from customsbench.ai_run import AlreadyRunning, Store, execute, make_plan
from customsbench.samples import sample_items
from customsbench.t2 import make_items as make_t2
from customsbench.t3 import make_items as make_t3
from customsbench.t5 import Term
from customsbench.t5 import make_items as make_t5
from customsbench.validate import validate_answer

MOCK = AIConfig(name="mock", provider="mock", model="mock-1")
PAID = AIConfig(name="paid", provider="anthropic", model="claude-opus-5-5", effort="low",
                max_tokens=1000, expected_output_tokens=100, api_key_env="ANTHROPIC_API_KEY",
                price_usd_per_mtok={"input": "4", "output": "20"})
BUDGET = Budget(monthly_cap_jpy=Decimal(3000), usd_jpy=Decimal(160))
TERM = Term(1, "food", {"ja": ("緑茶",), "zh": ("绿茶",), "en": ("green tea",)})
NOW = datetime(2026, 11, 23, 12, 0, 0)


def _items():
    t5 = make_t5([TERM], reviewed_by="依頼者（テスト）")
    return [*make_t3(3), *make_t2()[0][:2], *t5, *sample_items()]


def test_config_rules():
    with pytest.raises(ValidationError, match="temperature"):
        AIConfig(**PAID.model_dump() | {"temperature": 0.0})
    with pytest.raises(ValidationError, match="price_usd_per_mtok"):
        AIConfig(**PAID.model_dump() | {"price_usd_per_mtok": None})
    with pytest.raises(ValidationError, match="base_url"):
        AIConfig(name="x", provider="openai_compatible", model="m", api_key_env="K",
                 price_usd_per_mtok={"input": "1", "output": "1"})


def test_messages_contain_the_problem_but_not_the_answer():
    for item in _items():
        system, user, counts = render(item)
        assert item["prompt"] in user and "{format}" not in system
        assert counts == {}  # 問題の文には伏せる語がない（書類の番号や日付を壊さない）
        if item["task"] == "T5":
            assert item["input"]["term"] in user and item["input"]["category"] not in user
            assert all(a not in user for a in item["answer"]["accepted"])
        if item["task"] == "T3":
            assert item["answer"]["value"] not in user


def test_redaction_hides_mail_and_phone_but_not_document_numbers():
    sample = "TEL 03-1234-5678 / +81-3-1234-5678 / a.b@example.com / INV-2026-1001 / 2026-11-23"
    text, counts = redact(sample)
    assert counts == {"phone": 2, "email": 1}
    assert "INV-2026-1001" in text and "2026-11-23" in text and "example.com" not in text


@pytest.mark.parametrize(
    ("task", "reply", "expected", "mode"),
    [
        ("T3", '```json\n{"value": "16,490,681円", "confidence": 0.9}\n```',
         {"value": "16490681", "confidence": 0.9}, "json"),
        ("T3", "答えは 16490681 円です", {"value": "16490681"}, "text"),
        ("T3", '{"value": "約1600万円"}', {"unreadable": True}, "unreadable"),
        ("T3", "分からない", {"abstain": True}, "text"),
        # 範囲外の確からしさは捨てる
        ("T5", '{"text": "绿茶", "confidence": 7}', {"text": "绿茶"}, "json"),
        ("T5", "绿茶", {"text": "绿茶"}, "text"),
        ("T2", "There are some discrepancies.", {"unreadable": True}, "unreadable"),
        ("T2", '{"findings": []}', {"findings": []}, "json"),
        ("T1", '{"predictions": ["1905.90-319", "abc"]}', {"predictions": ["1905.90-319"]}, "json"),
        ("T1", '{"abstain": true}', {"abstain": True}, "json"),
    ],
)
def test_parse_checks_the_reply_with_rules(task, reply, expected, mode):
    item = {"T1": sample_items()[0], "T2": make_t2()[0][0], "T3": make_t3(1)[0],
            "T5": make_t5([TERM], reviewed_by=None)[0]}[task]
    assert parse(item, reply) == (expected, mode)
    assert validate_answer({"id": item["id"], **expected}) == []


def test_mock_is_repeatable_and_mixes_kinds_of_replies():
    items = make_t3(60)
    mock = MockProvider()
    first = [mock.complete("s", "u", i, 1).text for i in items]
    assert first == [mock.complete("s", "u", i, 1).text for i in items]
    modes = {parse(i, t)[1] for i, t in zip(items, first, strict=True)}
    assert modes == {"json", "text", "unreadable"}


def test_anthropic_request_has_no_temperature_and_reads_text_blocks():
    sent = {}

    class Messages:
        def create(self, **kwargs):
            sent.update(kwargs)
            return SimpleNamespace(
                content=[SimpleNamespace(type="thinking", thinking=""),
                         SimpleNamespace(type="text", text='{"value": "1"}')],
                usage=SimpleNamespace(input_tokens=120, output_tokens=30),
                stop_reason="end_turn", model="claude-opus-5-5")

    provider = AnthropicProvider(PAID, client=SimpleNamespace(messages=Messages()))
    reply = provider.complete("sys", "user", {}, 1)
    assert "temperature" not in sent and "fallbacks" not in sent
    assert sent["output_config"] == {"effort": "low"} and sent["system"] == "sys"
    assert (reply.text, reply.input_tokens, reply.output_tokens) == ('{"value": "1"}', 120, 30)


def test_openai_compatible_uses_usage_or_estimates():
    config = AIConfig(name="oc", provider="openai_compatible", model="m",
                      base_url="https://x.invalid/v1", api_key_env="K", temperature=0,
                      price_usd_per_mtok={"input": "1", "output": "2"})
    calls = []

    def post(url, body, headers, timeout):
        calls.append((url, body, headers))
        return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "model": "m"}

    reply = OpenAICompatibleProvider(config, "secret", post=post).complete("s", "u", {}, 1)
    assert calls[0][0] == "https://x.invalid/v1/chat/completions"
    assert calls[0][1]["temperature"] == 0 and calls[0][2]["Authorization"] == "Bearer secret"
    assert reply.tokens_estimated and reply.text == "ok"


def test_read_secret_prefers_environment_then_file(tmp_path):
    fake = tmp_path / "fake.env"
    fake.write_text("# comment\nTOKEN='from-file'\n", encoding="utf-8")
    assert read_secret("TOKEN", env={"TOKEN": "from-env"}, dotenv=fake) == "from-env"
    assert read_secret("TOKEN", env={}, dotenv=fake) == "from-file"
    with pytest.raises(AIError):
        read_secret("MISSING", env={}, dotenv=fake)


def test_mock_needs_no_secret():
    def secret(name):
        raise AssertionError("mock では鍵を読まない")

    assert isinstance(make_provider(MOCK, secret=secret), MockProvider)


@pytest.fixture
def root(tmp_path):
    items = _items()
    for item in items:
        item["split"] = "dev"
    path = tmp_path / "bench" / "items.jsonl"
    path.parent.mkdir(parents=True)
    text = "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items)
    path.write_text(text, encoding="utf-8")
    return tmp_path


def test_mock_run_writes_answers_scores_and_reuses_replies(root):
    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root)
        assert plan.cached == 0 and plan.est_cost_jpy == 0 and not plan.problems
        summary = execute(plan, MockProvider(), store, BUDGET, root=root, now=NOW)
        again = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root)
        assert again.cached == len(again.calls) and again.code == plan.code
    run = root / "reports" / "runs" / summary["run_id"]
    lines = (run / "trial-1.dev.answers.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines and all(validate_answer(json.loads(line)) == [] for line in lines)
    assert summary["cost_jpy"] == "0.00" and summary["is_mock"]
    assert json.loads((run / "run.json").read_text(encoding="utf-8"))["scores"]["trial-1"]["groups"]


def test_paid_plan_counts_cost_and_respects_the_cap(root):
    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(PAID, BUDGET, "dev", store, "2026-11", root=root)
        assert plan.paid and plan.est_cost_jpy > 0 and plan.max_cost_jpy > plan.est_cost_jpy
        small = Budget(monthly_cap_jpy=Decimal("0.01"), usd_jpy=Decimal(160))
        assert make_plan(PAID, small, "dev", store, "2026-11", root=root).problems

        class Paid:
            paced = False

            def complete(self, system, user, item, trial):
                return Reply('{"abstain": true}', 1000, 100)

        tight = Budget(monthly_cap_jpy=Decimal(10), usd_jpy=Decimal(160))
        summary = execute(plan, Paid(), store, tight, root=root, now=NOW)
        assert summary["stopped"] and 0 < summary["calls_done"] < len(plan.calls)
        assert store.spent("2026-11") <= Decimal(10)


def test_cap_counts_what_other_windows_spend_during_the_run(root):
    db = root / "ai.sqlite3"

    class OtherWindowSpends:
        paced = False

        def complete(self, system, user, item, trial):
            with Store(db) as other:  # 同じときに、ほかの窓の実行が費用を使う
                other.add_spend("2026-11", "other", PAID, Decimal(1000), "2026-11-23T12:00:00")
            return Reply('{"abstain": true}', 1000, 100)

    with Store(db) as store:
        plan = make_plan(PAID, BUDGET, "dev", store, "2026-11", root=root)
        summary = execute(plan, OtherWindowSpends(), store, BUDGET, root=root, now=NOW)
    assert summary["calls_done"] == 3 < len(plan.calls)  # 3回目で上限の3,000円に届く
    assert summary["stopped"] == "月の上限に届くため止めた"


def test_the_same_run_does_not_start_twice_at_the_same_time(tmp_path):
    db = tmp_path / "ai.sqlite3"
    with Store(db) as first, Store(db) as second:
        with first.hold("opus-test"):
            with pytest.raises(AlreadyRunning), second.hold("opus-test"):
                pass
            with second.hold("haiku-test"):  # 別の設定は同時に動かせる
                pass
        with second.hold("opus-test"):  # 終われば始められる
            pass


def test_refusal_is_recorded_as_i_dont_know(root):
    class Refuses:
        paced = False

        def complete(self, system, user, item, trial):
            return Reply("", 10, 0, "refusal", "claude-opus-5-5")

    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root, limit=1)
        summary = execute(plan, Refuses(), store, BUDGET, root=root, now=NOW)
    assert summary["reply_modes"] == {"refusal": summary["calls_done"]}


def test_test_set_run_stays_private_and_does_not_disturb_the_problems(tmp_path):
    items = make_t3(2)
    for item in items:
        item["split"] = "test"
    folder = tmp_path / "heldout"
    folder.mkdir()
    text = "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items)
    (folder / "t3.jsonl").write_text(text, encoding="utf-8")
    with Store(tmp_path / "ai.sqlite3") as store:
        for minute in (0, 1):  # 2回目は、1回目の記録が heldout/runs/ にある状態で読む
            plan = make_plan(MOCK, BUDGET, "test", store, "2026-11", root=tmp_path)
            assert len(plan.calls) == 2
            summary = execute(plan, MockProvider(), store, BUDGET, root=tmp_path,
                              now=NOW.replace(minute=minute))
    private = tmp_path / "heldout" / "runs" / summary["run_id"]
    assert (private / "test.records.jsonl").exists()
    assert (private / "trial-1.test.answers.jsonl").exists()
    public = tmp_path / "reports" / "runs" / summary["run_id"]
    assert sorted(p.name for p in public.iterdir()) == ["run.json"]  # 公開側には点のまとめだけ


def test_progress_is_reported_and_ctrl_c_keeps_what_is_done(root):
    seen = []

    class StopsOnSecond:
        paced = False

        def __init__(self):
            self.calls = 0

        def complete(self, system, user, item, trial):
            self.calls += 1
            if self.calls == 2:
                raise KeyboardInterrupt
            return Reply('{"abstain": true}', 10, 5)

    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root)
        summary = execute(plan, StopsOnSecond(), store, BUDGET, root=root, now=NOW,
                          progress=lambda done, total, cost, elapsed: seen.append((done, total)))
    assert seen == [(1, len(plan.calls))]
    assert summary["stopped"] == "途中で止めた（Ctrl+C）" and summary["calls_done"] == 1
    assert (root / "reports" / "runs" / summary["run_id"] / "run.json").exists()


def test_codes_written_together_are_read_as_the_national_code():
    item = sample_items()[0]
    reply = '{"predictions": ["760720 / 760720000", "HS 1806.90（9桁：180690010）"]}'
    assert parse(item, reply) == ({"predictions": ["760720000", "180690010"]}, "json")
    assert parse(item, '{"predictions": ["1905.90-319"]}')[0] == {"predictions": ["1905.90-319"]}
    assert parse(item, '{"predictions": ["不明"]}')[1] == "unreadable"


def test_rescore_rereads_stored_replies_without_calling_anything(root):
    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root)
        first = execute(plan, MockProvider(), store, BUDGET, root=root, now=NOW)
    run = root / "reports" / "runs" / first["run_id"]
    before = (run / "trial-1.dev.answers.jsonl").read_text(encoding="utf-8")
    from customsbench.ai_run import rescore

    again = rescore(first["run_id"], root)
    assert again["scores"] == first["scores"] and again["parser_version"] >= 2
    assert (run / "trial-1.dev.answers.jsonl").read_text(encoding="utf-8") == before


def test_rescore_keeps_failed_calls_in_the_count(root):
    from customsbench.ai_run import rescore
    from customsbench.fingerprints import group_fingerprints

    class FailsOnce(MockProvider):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def complete(self, system, user, item, trial):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("bad request")
            return super().complete(system, user, item, trial)

    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root)
        first = execute(plan, FailsOnce(), store, BUDGET, root=root, now=NOW)
    assert (first["errors"], first["calls_done"]) == (1, first["calls_planned"] - 1)
    again = rescore(first["run_id"], root)
    # 失敗した問題は「回答なし」のまま問題の数に入り、問題の集まりの指紋も変わらない
    assert again["scores"] == first["scores"]
    assert again["scores"]["trial-1"]["overall"]["missing"] == 1
    assert again["set_fingerprint"] == first["set_fingerprint"]
    # 組ごとの指紋は、ほかの組の問題を足しても変わらない
    assert again["group_fingerprints"] == first["group_fingerprints"]
    t3 = [c.item for c in plan.calls if c.item["task"] == "T3"]
    assert group_fingerprints(t3)["T3-ja"] == first["group_fingerprints"]["T3-ja"]
    assert len(first["group_fingerprints"]) > 1


def test_stopped_runs_are_not_rescored(root):
    from customsbench.ai_run import rescore

    class AlwaysFails(MockProvider):
        def complete(self, system, user, item, trial):
            raise RuntimeError("bad request")

    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root)
        first = execute(plan, AlwaysFails(), store, BUDGET, root=root, now=NOW)
    assert first["stopped"] and first["calls_planned"] > first["errors"]
    with pytest.raises(ValueError, match="途中で止まった"):
        rescore(first["run_id"], root)


def test_runs_with_problems_that_became_test_items_are_moved_private(root):
    from customsbench.ai_run import quarantine_stale_runs

    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root)
        summary = execute(plan, MockProvider(), store, BUDGET, root=root, now=NOW)
    public = root / "reports" / "runs" / summary["run_id"]
    assert quarantine_stale_runs(root) == []  # 試験用と重ならなければ、そのまま
    first_line = (root / "bench" / "items.jsonl").read_text(encoding="utf-8").splitlines()[0]
    moved_item = json.loads(first_line)
    held = root / "heldout" / "moved.jsonl"
    held.parent.mkdir(exist_ok=True)
    held.write_text(json.dumps(moved_item | {"split": "test"}, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    assert quarantine_stale_runs(root) == [summary["run_id"]]
    assert sorted(p.name for p in public.iterdir()) == ["run.json"]
    private = root / "heldout" / "runs" / summary["run_id"]
    assert (private / "trial-1.dev.answers.jsonl").exists()
    assert (private / "dev.records.jsonl").exists()


def test_connection_failures_wait_and_retry_the_same_problem(root):
    waits, notes = [], []

    class Flaky:
        paced = False

        def __init__(self):
            self.calls = 0

        def complete(self, system, user, item, trial):
            self.calls += 1
            if self.calls <= 2:
                raise ConnectionError("Connection error.")
            return Reply('{"abstain": true}', 10, 5)

    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root, limit=1)
        summary = execute(plan, Flaky(), store, BUDGET, root=root, now=NOW,
                          sleep=waits.append, notify=notes.append)
    assert waits == [20, 60] and len(notes) == 2  # 20秒、60秒と待ってやり直した
    assert summary["errors"] == 0 and summary["calls_done"] == len(plan.calls)


def test_other_failures_do_not_wait(root):
    waits = []

    class BadKey:
        paced = False

        def complete(self, system, user, item, trial):
            raise ValueError("invalid x-api-key")

    with Store(root / "ai.sqlite3") as store:
        plan = make_plan(MOCK, BUDGET, "dev", store, "2026-11", root=root)
        summary = execute(plan, BadKey(), store, BUDGET, root=root, now=NOW, sleep=waits.append)
    assert waits == [] and summary["errors"] == 3 and "3問続いた" in summary["stopped"]
