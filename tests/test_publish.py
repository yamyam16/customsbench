"""公開前の検査と、公開用の書き出しのテスト。一時フォルダの架空のファイルだけを使う。"""

import json
import subprocess

import pytest

from customsbench import CANARY, DATASET_VERSION, PUBLIC_SITE_URL
from customsbench.publish import (
    PublishError,
    export,
    precheck,
    public_files,
    render_readmes,
    scan_text,
)
from customsbench.t3 import make_items


def _project(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    items = make_items(4)
    (tmp_path / "bench").mkdir()
    (tmp_path / "heldout").mkdir()
    (tmp_path / "bench" / "t3.jsonl").write_text(
        "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items[:2]), encoding="utf-8")
    (tmp_path / "heldout" / "t3.jsonl").write_text(
        "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items[2:]), encoding="utf-8")
    (tmp_path / "LICENSE").write_text("license text\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('readme = "README.ja.md"\n', encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "BRIEF.md").write_text("依頼者の記録\n", encoding="utf-8")
    return tmp_path, items


def test_only_listed_files_are_public(tmp_path):
    root, _ = _project(tmp_path)
    # docs/BRIEF.md と heldout/ は入らない
    assert public_files(root) == ["LICENSE", "bench/t3.jsonl", "pyproject.toml"]


def test_scan_finds_secrets_mail_paths_phones_companies_and_test_items():
    user_path = "C:" + "\\" + "Users" + "\\" + "someone" + "\\" + "file.txt"
    text = "\n".join([
        "key = 'sk-ant-" + "a" * 20 + "'",
        "連絡先 " + "person" + "@" + "company.co.jp" + " と maintainers@customsbench.invalid",
        "保存先 " + user_path,
        "電話 03-1234-5678",
        "Example Holdings Inc. と Sample Trading (Shanghai) Co., Ltd.",
        "CB-T3-ja-CALC-0003 を参照",
    ])
    kinds = sorted(f.kind for f in scan_text("docs/x.md", text, ids={"CB-T3-ja-CALC-0003"}))
    assert kinds == sorted(["鍵（Anthropic）", "メールアドレス", "利用者のフォルダ名", "電話番号",
                            "会社名らしき語", "試験用の問題ID"])


def test_precheck_catches_a_copied_test_item(tmp_path):
    root, items = _project(tmp_path)
    assert precheck(root) == []
    leak = root / "bench" / "leak.jsonl"
    leak.write_text(json.dumps(items[3], ensure_ascii=False) + "\n", encoding="utf-8")
    kinds = {f.kind for f in precheck(root)}
    assert {"試験用の問題ID", "試験用の問題の本文"} <= kinds


def test_readmes_in_three_languages_share_the_same_numbers(tmp_path):
    root, _ = _project(tmp_path)
    readmes = render_readmes(root)
    assert sorted(readmes) == ["README.en.md", "README.md", "README.zh.md"]
    for text in readmes.values():
        assert "| T3-ja | 2 | 2 |" in text and f"**{DATASET_VERSION}**" in text
        # 画面と同じ2つの文（日本語の原文）を、どの言語の説明にも出す
        assert "実際の品目分類や手続の判断には使えません" in text
        assert "判断するのは利用者です" in text
    # 試験用の問題のIDや本文は入らない（数だけ）
    assert precheck(root, files=[], extra=readmes) == []


def test_export_makes_a_new_history_without_remote(tmp_path):
    root, _ = _project(tmp_path / "project")
    out = tmp_path / "public"
    result = export(out, root)
    # LICENSE、bench、pyproject と、README（日本語・英語・中国語）
    assert result["remotes"] == "" and result["files"] == 6
    assert 'readme = "README.md"' in (out / "pyproject.toml").read_text(encoding="utf-8")
    assert not (out / "heldout").exists()
    for name in ("README.md", "README.en.md", "README.zh.md"):
        text = (out / name).read_text(encoding="utf-8")
        # 版・問題の数・汚染対策の印が入り、埋めていない欄は残らない
        assert "{{" not in text and DATASET_VERSION in text and CANARY in text
        assert PUBLIC_SITE_URL in text  # 成績表のページの場所
        assert "| T3-ja | 2 | 2 |" in text
    log = subprocess.run(["git", "-C", str(out), "log", "--format=%an <%ae>|%cn <%ce>|%ai|%ci"],
                         capture_output=True, text=True, check=True).stdout.strip()
    who, committer, authored, committed = log.split("|")
    assert who == committer == "CustomsBench maintainers <maintainers@customsbench.invalid>"
    # 手元の時間帯を残さない（世界標準時）
    assert authored.endswith(" +0000") and committed.endswith(" +0000")
    with pytest.raises(PublishError, match="空ではありません"):
        export(out, root)  # 上書きはしない


def test_issue_templates_are_published_and_warn_against_keys_and_documents():
    from customsbench import ROOT

    files = [f for f in public_files(ROOT) if f.startswith(".github/ISSUE_TEMPLATE/")]
    assert sorted(files) == [".github/ISSUE_TEMPLATE/config.yml",
                             ".github/ISSUE_TEMPLATE/correction.yml",
                             ".github/ISSUE_TEMPLATE/submission.yml"]
    for name in ("submission.yml", "correction.yml"):
        text = (ROOT / ".github" / "ISSUE_TEMPLATE" / name).read_text(encoding="utf-8")
        assert text.startswith("name: ") and "\ndescription: " in text and "\nbody:\n" in text
        assert "\t" not in text  # YAML の字下げはタブにしない
        assert "個人の情報" in text and "required: true" in text
    submission = (ROOT / ".github" / "ISSUE_TEMPLATE" / "submission.yml").read_text(
        encoding="utf-8")
    assert "鍵" in submission and "docs/SUBMISSIONS.md" in submission


def _git_out(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


def _published(tmp_path):
    """書き出して、手元の空の送り先（bare）に送った状態を作る（通信しない）。"""
    root, items = _project(tmp_path / "project")
    (root / ".gitignore").write_text(".venv/\n", encoding="utf-8")  # 手元だけのものは無視する
    repo = tmp_path / "public"
    export(repo, root)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--quiet", "--bare", "--initial-branch=main", str(remote)],
                   check=True)
    _git_out(repo, "remote", "add", "origin", str(remote))
    _git_out(repo, "push", "--quiet", "origin", "main")
    _git_out(repo, "fetch", "--quiet", "origin")
    return root, items, repo, remote


def test_update_adds_one_commit_and_keeps_the_published_history(tmp_path):
    from customsbench.publish import update_public

    root, items, repo, _ = _published(tmp_path)
    first = _git_out(repo, "rev-parse", "HEAD")
    (repo / ".venv").mkdir()
    (repo / ".venv" / "keep.txt").write_text("手元だけ\n", encoding="utf-8")  # 無視されるもの
    (root / "bench" / "t3.jsonl").write_text(
        json.dumps(items[0], ensure_ascii=False) + "\n", encoding="utf-8")  # 変えた
    (root / "samples").mkdir()
    (root / "samples" / "new.jsonl").write_text("{}\n", encoding="utf-8")  # 足した
    (root / "pyproject.toml").unlink()  # 消した
    result = update_public(repo, root)
    # 開発用の問題が2問から1問になったので、README の問題の数も変わる
    assert (result["added"], result["modified"], result["deleted"]) == (
        ["samples/new.jsonl"],
        ["README.en.md", "README.md", "README.zh.md", "bench/t3.jsonl"], ["pyproject.toml"])
    assert result["unpushed"] == 1 and result["commit"]
    log = _git_out(repo, "log", "--format=%H|%an <%ae>|%ci|%s").splitlines()
    assert len(log) == 2 and log[1].split("|")[0] == first  # 前の記録はそのまま
    _, who, when, title = log[0].split("|")
    assert who == "CustomsBench maintainers <maintainers@customsbench.invalid>"
    assert when.endswith(" +0000") and "足した 1、変えた 4、消した 1" in title
    assert not (repo / "pyproject.toml").exists() and (repo / ".venv" / "keep.txt").exists()
    assert _git_out(repo, "status", "--porcelain") == ""
    again = update_public(repo, root)
    assert again["commit"] is None and again["unpushed"] == 1  # 変わらなければ記録を作らない


def test_update_refuses_when_unsafe(tmp_path):
    from customsbench.publish import update_public

    root, items, repo, remote = _published(tmp_path)
    with pytest.raises(PublishError, match="作業フォルダ"):
        update_public(root, root)
    (repo / "stray.txt").write_text("書きかけ\n", encoding="utf-8")
    with pytest.raises(PublishError, match="書きかけ"):
        update_public(repo, root)
    (repo / "stray.txt").unlink()
    # GitHub 側にだけある記録（ウェブの画面で直した場合など）があれば、取り込むまで止める
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "--quiet", str(remote), str(other)], check=True)
    (other / "LICENSE").write_text("web edit\n", encoding="utf-8")
    _git_out(other, "-c", "user.name=x", "-c", "user.email=x@example.invalid", "commit",
             "--quiet", "-am", "web edit")
    _git_out(other, "push", "--quiet", "origin", "main")
    with pytest.raises(PublishError, match="GitHub 側にだけある記録が 1件"):
        update_public(repo, root)
    _git_out(repo, "merge", "--quiet", "--ff-only", "origin/main")  # 依頼者が取り込んだ後
    # 公開前の検査で見つかれば、写しを変えない
    held = (root / "heldout" / "t3.jsonl").read_text(encoding="utf-8")
    (root / "bench" / "t3.jsonl").write_text(held, encoding="utf-8")
    before = _git_out(repo, "rev-parse", "HEAD")
    with pytest.raises(PublishError, match="公開前の検査"):
        update_public(repo, root)
    assert _git_out(repo, "rev-parse", "HEAD") == before
    assert _git_out(repo, "status", "--porcelain") == ""  # 写しは変えていない
    no_origin = tmp_path / "no-origin"
    export(no_origin, _project(tmp_path / "project2")[0])
    with pytest.raises(PublishError, match="送り先"):
        update_public(no_origin, root)


def test_workflows_are_published_pinned_and_read_only_by_default():
    import re

    from customsbench import ROOT

    names = sorted(p.name for p in (ROOT / ".github" / "workflows").glob("*.yml"))
    assert names == ["check.yml", "pages.yml"]
    for name in names:
        assert f".github/workflows/{name}" in public_files(ROOT)
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        uses = re.findall(r"uses: ([\w./-]+)@(\S+)", text)
        assert uses and all(re.fullmatch(r"[0-9a-f]{40}", ref) for _, ref in uses)  # 番号で固定
        assert "\npermissions:\n  contents: read\n" in text  # 全体は読むだけ
        assert "persist-credentials: false" in text and "secrets." not in text
        assert "\t" not in text  # YAML の字下げはタブにしない
    check = (ROOT / ".github" / "workflows" / "check.yml").read_text(encoding="utf-8")
    assert "uv sync --locked" in check and "scripts/check.py" in check
    assert "pages: write" not in check
    pages = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    # 出すのは site/ だけ。書き込みの権限は、ページに出す仕事だけに付ける
    assert "path: site\n" in pages and pages.count("pages: write") == 1
    assert pages.index("pages: write") > pages.index("\n  deploy:\n")
