"""候補を見る最小限の画面（読むだけ）と、人の基準の画面（/human）。

手元の 127.0.0.1:8105 で動かす。書くのは、人の基準の記録（data/human/）だけ。
"""

from __future__ import annotations

import json
import random
import secrets
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import ROOT
from .human_web import add_routes
from .i18n import notices, t
from .pages import PageError, load_pages
from .textio import iter_jsonl
from .validate import is_problem_file

# 候補と見本を出す。開発用 bench/ は候補から振り分けた写しなので出さない。
# 試験用 heldout/ も出さない。
DATA_DIRS = ("data/candidates", "samples")
MAX_ROWS = 500
DEFAULT_SEED = "m1-check"
STALE_DAYS = 180
HOSTS = ["127.0.0.1", "localhost", "testserver"]  # この名前で開いたときだけ答える
ORIGIN_CLASS = {
    "official_data": "official",
    "rule_calculation": "rule",
    "ai_guess": "ai",
    "human_checked": "human",
    "human_made": "human",
}


def load_items(root: Path) -> list[dict[str, Any]]:
    """問題ファイルを読み込む。どのファイルから来たかを _file に入れる。"""
    items: list[dict[str, Any]] = []
    for name in DATA_DIRS:
        folder = root / name
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.jsonl")):
            if not is_problem_file(path):  # 回答ファイルと AI の試験の記録は問題ではない
                continue
            for _, line in iter_jsonl(path):
                item = json.loads(line)
                item["_file"] = path.relative_to(root).as_posix()
                items.append(item)
    return items


def _jurisdiction(item: dict[str, Any]) -> str:
    return str(item.get("input", {}).get("jurisdiction", "-"))


def pick_spot_check(
    items: list[dict[str, Any]], seed: str, per_group: int = 5
) -> list[dict[str, Any]]:
    """取り込んだ有効な候補から、国ごとに per_group 件を無作為に選ぶ（同じ seed なら同じ）。"""
    rng = random.Random(seed)
    pool = [
        i
        for i in items
        if i.get("status") == "candidate"
        and i.get("validity", {}).get("status") == "active"
        and i.get("provenance", {}).get("method") == "ingested"
    ]
    chosen: list[dict[str, Any]] = []
    for jurisdiction in ("JP", "US"):
        group = sorted((i for i in pool if _jurisdiction(i) == jurisdiction), key=lambda i: i["id"])
        chosen.extend(rng.sample(group, min(per_group, len(group))))
    return chosen


def is_stale(retrieved_at: str, today: date | None = None) -> bool:
    """取得から180日を超えたか。"""
    return date.fromisoformat(retrieved_at) < (today or date.today()) - timedelta(days=STALE_DAYS)


def _matches(item: dict[str, Any], filters: dict[str, str]) -> bool:
    if filters["status"] and item.get("status") != filters["status"]:
        return False
    if filters["jurisdiction"] and _jurisdiction(item) != filters["jurisdiction"]:
        return False
    if filters["validity"] and item.get("validity", {}).get("status") != filters["validity"]:
        return False
    query = filters["q"].strip().lower()
    if query:
        given = item.get("input", {})
        keys = ("item_name", "description", "term")  # T5 は訳す品名でも探せる
        parts = [item["id"], *(given.get(k, "") for k in keys)]
        return query in " ".join(str(p) for p in parts).lower()
    return True


def create_app(root: Path = ROOT) -> FastAPI:
    """画面のアプリを作る。root はデータを読むフォルダ（テストでは一時フォルダ）。"""
    app = FastAPI(title="CustomsBench", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)
    templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
    templates.env.globals.update(
        t=t, notices=notices(), origin_class=ORIGIN_CLASS, is_stale=is_stale
    )

    @app.exception_handler(StarletteHTTPException)
    async def error_page(request: Request, exc: StarletteHTTPException) -> HTMLResponse:
        """見つからないときなども、注意書きのある画面で返す。"""
        message = exc.detail if exc.detail != "Not Found" else t("error.not_found")
        context = {"message": message, "status": exc.status_code}
        return templates.TemplateResponse(
            request, "error.html", context, status_code=exc.status_code
        )

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        items = load_items(root)
        tables = [
            (t("home.by_file"), Counter(i["_file"] for i in items).most_common()),
            (t("home.by_jurisdiction"), Counter(_jurisdiction(i) for i in items).most_common()),
            (t("home.by_lang"), Counter(i["lang"] for i in items).most_common()),
            (t("home.by_status"), Counter(t(f"status.{i['status']}") for i in items).most_common()),
            (
                t("home.by_validity"),
                Counter(t(f"validity.{i['validity']['status']}") for i in items).most_common(),
            ),
        ]
        context = {"total": len(items), "tables": tables}
        return templates.TemplateResponse(request, "index.html", context)

    @app.get("/items", response_class=HTMLResponse)
    def item_list(
        request: Request, status: str = "", jurisdiction: str = "", validity: str = "", q: str = ""
    ) -> HTMLResponse:
        filters = {"status": status, "jurisdiction": jurisdiction, "validity": validity, "q": q}
        found = [i for i in load_items(root) if _matches(i, filters)]
        context = {"rows": found[:MAX_ROWS], "count": len(found), "filters": filters,
                   "truncated": len(found) > MAX_ROWS}
        return templates.TemplateResponse(request, "items.html", context)

    @app.get("/items/{item_id}", response_class=HTMLResponse)
    def item_detail(request: Request, item_id: str) -> HTMLResponse:
        for item in load_items(root):
            if item["id"] == item_id:
                return templates.TemplateResponse(request, "item.html", {"item": item})
        raise HTTPException(status_code=404, detail=t("item.not_found"))

    @app.get("/pages/{item_id}/{number}")
    def item_page(item_id: str, number: int) -> Response:
        """T2 のスキャン版の書類の画像（候補のものだけ）。"""
        for item in load_items(root):
            if item["id"] == item_id and number >= 1:
                try:
                    kind, data = load_pages(item, root)[number - 1]
                except (PageError, IndexError):
                    break
                return Response(data, media_type=kind)
        raise HTTPException(status_code=404, detail=t("item.not_found"))

    @app.get("/spot-check", response_class=HTMLResponse)
    def spot_check(request: Request, seed: str = DEFAULT_SEED) -> HTMLResponse:
        chosen = pick_spot_check(load_items(root), seed)
        context = {"rows": chosen, "seed": seed, "next_seed": secrets.token_hex(4)}
        return templates.TemplateResponse(request, "spot_check.html", context)

    add_routes(app, templates, root)
    return app


app = create_app()
