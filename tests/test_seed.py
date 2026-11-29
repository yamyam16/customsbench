"""架空の見本の入れ直し（scripts/seed.py）のテスト。"""

from customsbench.samples import (
    ANSWERS_FILE,
    SAMPLES_FILE,
    render,
    render_answers,
    write,
    write_answers,
)
from customsbench.validate import validate_paths


def test_samples_file_matches_seed():
    assert SAMPLES_FILE.read_text(encoding="utf-8") == render()


def test_sample_answers_file_matches_seed():
    assert ANSWERS_FILE.read_text(encoding="utf-8") == render_answers()


def test_write_makes_valid_samples_and_answers(tmp_path):
    folder = tmp_path / "samples"
    assert write(folder / "t1.jsonl") == 3
    assert write_answers(folder / "t1.answers.jsonl") == 3
    report = validate_paths([folder])
    assert report.errors == []
    assert report.items == 6
