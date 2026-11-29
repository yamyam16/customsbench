"""試験用セットの控え（zip）を作る。依頼者の回答：控えは USB などに手で写す。

zip に入れるもの：heldout/（試験用の問題と、試験用で試した回答・記録）、data/db/（返事の再利用と
月ごとの費用の記録）、data/raw/（取得した原文。作り直しに使う）、data/human/（人が解いた記録）。
中身の一覧と SHA-256 を MANIFEST.txt として zip に入れる。
zip は試験用の問題を含むので、人に渡さない。
"""

from __future__ import annotations

import hashlib
import zipfile
from datetime import datetime
from pathlib import Path

from . import ROOT

BACKUP_DIR = ROOT / "backups"
FOLDERS = ("heldout", "data/db", "data/raw", "data/human")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def make_backup(root: Path = ROOT, out_dir: Path = BACKUP_DIR,
                now: datetime | None = None) -> tuple[Path, int]:
    """zip を作り、（zip の場所, 入れたファイルの数）を返す。"""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"customsbench-heldout-{stamp}.zip"
    files = sorted(
        p for folder in FOLDERS if (root / folder).is_dir()
        for p in (root / folder).rglob("*") if p.is_file()
    )
    manifest = [f"{_sha256(p)}  {p.relative_to(root).as_posix()}" for p in files]
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.relative_to(root).as_posix())
        archive.writestr("MANIFEST.txt", "\n".join(manifest) + "\n")
    return target, len(files)


def verify_backup(path: Path) -> list[str]:
    """zip の中身が MANIFEST.txt と合っているか。合わないファイルの名前の一覧を返す。"""
    problems: list[str] = []
    with zipfile.ZipFile(path) as archive:
        for line in archive.read("MANIFEST.txt").decode("utf-8").splitlines():
            digest, name = line.split("  ", 1)
            if hashlib.sha256(archive.read(name)).hexdigest() != digest:
                problems.append(name)
    return problems
