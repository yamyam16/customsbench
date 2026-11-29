"""AIの提供元と設定（configs/*.json）。提供元は設定で切り替える。

- mock（既定）：仕組みの確認用。AIではなく、問題ごとに決まった割合で正解・誤り・
  「分からない」・形の違う返事・読めない返事を返す。鍵も通信も要らない
- anthropic：公式の SDK（anthropic）で Messages API を呼ぶ。SDK は、依頼者が有料の試験を
  承認するまで入れない（入っていなければ、入れ方を伝えて止まる）
- openai_compatible：OpenAI 互換の /chat/completions を呼ぶ（標準の urllib を使う）
- cloudflare_workers_ai：Cloudflare Workers AI の OpenAI 互換の窓口を呼ぶ
鍵は、有料の提供元を承認のうえ動かすときだけ、環境変数か .env から読む。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import ROOT
from .pages import encoded_pages, page_tokens

PAID = frozenset({"anthropic", "openai_compatible", "cloudflare_workers_ai"})
CONFIG_DIR = ROOT / "configs"
CLOUDFLARE_URL = "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"
RETRY_WAITS = (10, 30)  # 混雑（429）やサーバーの不調（5xx）のときに待つ秒数


class AIError(RuntimeError):
    """AIの呼び出しの準備や実行ができない。"""


class Price(BaseModel):
    """100万トークンあたりの米ドル。"""

    model_config = ConfigDict(extra="forbid")
    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)
    checked_on: str | None = None
    source: str | None = None


class AIConfig(BaseModel):
    """1つの試験の設定。成績表には、この設定をそのまま記録する。"""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,40}$")
    provider: Literal["mock", "anthropic", "openai_compatible", "cloudflare_workers_ai"]
    model: str = Field(min_length=1)
    prompt_template: Literal["v1"] = "v1"
    temperature: float | None = Field(default=None, ge=0, le=2)
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    max_tokens: int = Field(default=16000, ge=16, le=128000)
    expected_output_tokens: int = Field(default=1500, ge=1)
    trials: int = Field(default=1, ge=1, le=5)
    timeout_seconds: float = Field(default=120, gt=0)
    requests_per_minute: int = Field(default=30, ge=1, le=600)
    max_calls_per_run: int = Field(default=400, ge=1)
    base_url: str | None = None
    api_key_env: str | None = None
    account_id_env: str | None = None
    price_usd_per_mtok: Price | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _check(self) -> AIConfig:
        if self.provider == "mock":
            return self
        if self.price_usd_per_mtok is None:
            raise ValueError(
                "有料の提供元には price_usd_per_mtok（100万トークンあたりの米ドル）が要る"
            )
        if not self.api_key_env:
            raise ValueError("api_key_env（鍵を入れる環境変数の名前）が要る")
        if self.provider == "anthropic" and self.temperature is not None:
            raise ValueError(
                "anthropic の現行のモデルは temperature を受け付けないので null にする"
            )
        if self.provider != "anthropic" and self.effort is not None:
            raise ValueError("effort は anthropic だけで使う")
        if self.provider == "openai_compatible" and not self.base_url:
            raise ValueError("openai_compatible には base_url が要る")
        if self.provider == "cloudflare_workers_ai" and not self.account_id_env:
            raise ValueError("cloudflare_workers_ai には account_id_env が要る")
        return self


class Budget(BaseModel):
    """月の上限（依頼者の回答：月3,000円まで）と、円に直す相場。"""

    model_config = ConfigDict(extra="forbid")
    monthly_cap_jpy: Decimal = Field(gt=0)
    usd_jpy: Decimal = Field(gt=0)
    note: str | None = None


def load_config(path: str | Path) -> AIConfig:
    return AIConfig.model_validate_json(Path(path).read_text(encoding="utf-8"))


def load_budget(path: Path = CONFIG_DIR / "budget.json") -> Budget:
    return Budget.model_validate_json(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Reply:
    """AIの返事1つ。"""

    text: str
    input_tokens: int
    output_tokens: int
    stop_reason: str | None = None
    model: str | None = None
    tokens_estimated: bool = False


class Provider(Protocol):
    paced: bool  # 呼び出しの間を空けるか（mock は空けない）

    def complete(self, system: str, user: str, item: dict[str, Any], trial: int) -> Reply: ...


def estimate_tokens(text: str) -> int:
    """トークン数のおおまかな見積もり（多めに出す）。日本語・中国語は1文字1.5、ほかは3文字で1。"""
    wide = sum(1 for ch in text if ord(ch) >= 0x2E80)
    return (wide * 3 + 1) // 2 + (len(text) - wide + 2) // 3


def cost_usd(config: AIConfig, input_tokens: int, output_tokens: int) -> Decimal:
    price = config.price_usd_per_mtok
    if config.provider not in PAID or price is None:
        return Decimal(0)
    return (price.input * input_tokens + price.output * output_tokens) / Decimal(1_000_000)


def read_secret(name: str, env: Mapping[str, str] | None = None, dotenv: Path | None = None) -> str:
    """鍵を環境変数から、なければ .env から読む。有料の提供元を承認のうえ動かすときだけ呼ぶ。"""
    env = os.environ if env is None else env
    if env.get(name):
        return env[name]
    path = ROOT / ".env" if dotenv is None else dotenv
    if path.is_file():
        for raw in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = raw.strip().partition("=")
            if sep and not key.startswith("#") and key.strip() == name:
                value = value.strip().strip('"').strip("'")
                if value:
                    return value
    raise AIError(f"{name} が見つかりません（.env か環境変数に入れてください）")


class MockProvider:
    """仕組みの確認用（AIではない）。問題IDと回数から決まる割合で返事の種類を変える。"""

    paced = False

    def complete(self, system: str, user: str, item: dict[str, Any], trial: int) -> Reply:
        digest = hashlib.sha256(f"{item['id']}|{trial}".encode()).hexdigest()
        text = _mock_text(item, int(digest[:8], 16) % 100)
        tokens_in, tokens_out = estimate_tokens(system + user), estimate_tokens(text)
        return Reply(text, tokens_in, tokens_out, "end_turn", "mock-1")


def _mock_text(item: dict[str, Any], bucket: int) -> str:
    task, truth = item["task"], item["answer"]
    if task == "T1":
        right: dict[str, Any] = {"predictions": [truth.get("national_code") or truth["hs6"]]}
        wrong: dict[str, Any] = {"predictions": [str((int(truth["hs6"]) + 1) % 10**6).zfill(6)]}
        plain = f"答えは {right['predictions'][0]} です"
    elif task == "T2":
        right = {"findings": truth["discrepancies"]}
        first = item["input"]["categories"][0]["type"]
        extra = [{"type": first, "field": "lines[0].quantity"}]
        wrong = {"findings": [] if truth["discrepancies"] else extra}
        plain = "There are some discrepancies."
    elif task == "T3":
        right = {"value": truth["value"]}
        wrong = {"value": str(int(truth["value"]) + 1000)}
        plain = f"{truth['value']} 円"
    elif task == "T4":
        right = {"checks": truth["checks"]}
        first = item["input"]["candidates"][0]["code"]
        wrong = {"checks": [] if truth["checks"] else [first]}
        plain = "、".join(truth["checks"]) or "なし"
    else:
        right = {"text": truth["accepted"][0]}
        wrong = {"text": "（誤）" + truth["accepted"][0]}
        plain = truth["accepted"][0]
    if bucket < 50:
        return json.dumps(right | {"confidence": 0.8}, ensure_ascii=False)
    if bucket < 65:
        return json.dumps(wrong | {"confidence": 0.6}, ensure_ascii=False)
    if bucket < 85:
        return '{"abstain": true}'
    if bucket < 95:
        return plain
    return "（mock：読み取れない返事）"


class AnthropicProvider:
    """公式の SDK で Messages API を呼ぶ。温度は送らない。思考は既定（adaptive）のまま、
    深さは effort で決める。

    成績が別のモデルの答えで混ざらないように、断られたときの別モデルへの切り替え（fallbacks）は使わない。
    """

    paced = True

    def __init__(self, config: AIConfig, api_key: str | None = None, client: Any = None) -> None:
        self.config = config
        if client is None:
            try:
                import anthropic  # type: ignore[import-not-found]
            except ImportError as exc:
                raise AIError(
                    "anthropic の SDK が入っていません。"
                    "依頼者の承認を得てから `uv add anthropic` で入れてください"
                ) from exc
            client = anthropic.Anthropic(
                api_key=api_key, timeout=config.timeout_seconds, max_retries=2
            )
        self.client = client

    def complete(self, system: str, user: str, item: dict[str, Any], trial: int) -> Reply:
        content: Any = user
        images = encoded_pages(item)
        if images:  # 画像を問題文の前に置く
            content = [
                *({"type": "image",
                   "source": {"type": "base64", "media_type": kind, "data": data}}
                  for kind, data in images),
                {"type": "text", "text": user},
            ]
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self.config.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": content}],
        }
        if self.config.effort:
            kwargs["output_config"] = {"effort": self.config.effort}
        response = self.client.messages.create(**kwargs)
        text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
        usage = response.usage
        return Reply(text, usage.input_tokens, usage.output_tokens, response.stop_reason,
                     response.model)


def post_json(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float) -> Any:
    """JSON を POST して JSON を受け取る。429 と 5xx は間を空けて2回まで試し直す。"""
    data = json.dumps(body).encode("utf-8")
    for attempt in range(len(RETRY_WAITS) + 1):
        request = urllib.request.Request(
            url, data=data, method="POST", headers={"Content-Type": "application/json", **headers}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500 or attempt == len(RETRY_WAITS):
                raise AIError(f"提供元がエラーを返しました（HTTP {exc.code}）") from exc
        time.sleep(RETRY_WAITS[attempt])
    raise AIError("呼び出しに失敗しました")


class OpenAICompatibleProvider:
    """OpenAI 互換の /chat/completions。usage がなければトークン数を見積もり、その印を付ける。"""

    paced = True

    def __init__(self, config: AIConfig, api_key: str, base_url: str | None = None,
                 post: Callable[..., Any] = post_json) -> None:
        self.config, self.api_key, self.post = config, api_key, post
        self.url = (base_url or config.base_url or "").rstrip("/") + "/chat/completions"

    def complete(self, system: str, user: str, item: dict[str, Any], trial: int) -> Reply:
        content: Any = user
        images = encoded_pages(item)
        if images:
            content = [
                *({"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}}
                  for kind, data in images),
                {"type": "text", "text": user},
            ]
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": content}],
            "max_tokens": self.config.max_tokens,
        }
        if self.config.temperature is not None:
            body["temperature"] = self.config.temperature
        data = self.post(self.url, body, {"Authorization": f"Bearer {self.api_key}"},
                         self.config.timeout_seconds)
        choice = data["choices"][0]
        text = choice.get("message", {}).get("content") or ""
        usage = data.get("usage") or {}
        if "prompt_tokens" in usage:
            tokens = (int(usage["prompt_tokens"]), int(usage.get("completion_tokens", 0)), False)
        else:
            tokens = (estimate_tokens(system + user) + page_tokens(item),
                      estimate_tokens(text), True)
        return Reply(text, tokens[0], tokens[1], choice.get("finish_reason"), data.get("model"),
                     tokens[2])


def make_provider(config: AIConfig, secret: Callable[[str], str] = read_secret) -> Provider:
    """設定から提供元を作る。有料の提供元では、ここで初めて鍵を読む。"""
    if config.provider == "mock":
        return MockProvider()
    key = secret(str(config.api_key_env))
    if config.provider == "anthropic":
        return AnthropicProvider(config, api_key=key)
    if config.provider == "openai_compatible":
        return OpenAICompatibleProvider(config, key)
    account = secret(str(config.account_id_env))
    return OpenAICompatibleProvider(config, key, base_url=CLOUDFLARE_URL.format(account_id=account))
