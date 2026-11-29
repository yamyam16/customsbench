"""相手のサイトに負担をかけない取得（間隔を空ける、robots.txt に従う、cookie を保つ）。"""

from __future__ import annotations

import http.cookiejar
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from collections.abc import Callable

USER_AGENT = "research-fetcher/0.1 (polite crawler; non-commercial research)"
MIN_INTERVAL = 5.0  # 秒。設定でこれより短くはできない
RETRY_WAITS = (20.0, 60.0)  # 秒。つながらないときは、さらに間を空けて2回まで試し直す
RETRY_STATUS = (429, 500, 502, 503, 504)


class FetchError(RuntimeError):
    """取得に失敗した。status は HTTP の番号（分からなければ None）。"""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class PoliteFetcher:
    """同じ相手への要求の間を空け、robots.txt に従って取得する。"""

    def __init__(
        self,
        interval: float = 5.5,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 60.0,
        retry_waits: tuple[float, ...] = RETRY_WAITS,
    ) -> None:
        self.interval = max(interval, MIN_INTERVAL)
        self.retry_waits = retry_waits
        self.requests = 0
        self._clock = clock
        self._sleep = sleep
        self._timeout = timeout
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        self._opener.addheaders = [("User-Agent", USER_AGENT)]

    def wait_for(self, host: str) -> None:
        """前回の要求から interval 秒たつまで待つ。"""
        last = self._last.get(host)
        if last is not None:
            remaining = self.interval - (self._clock() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last[host] = self._clock()

    def _open(self, request: urllib.request.Request) -> bytes:
        host = urllib.parse.urlsplit(request.full_url).netloc
        attempts = len(self.retry_waits) + 1
        for attempt in range(attempts):
            last_try = attempt == attempts - 1
            self.wait_for(host)
            self.requests += 1
            try:
                with self._opener.open(request, timeout=self._timeout) as response:
                    return response.read()
            except urllib.error.HTTPError as exc:
                if exc.code not in RETRY_STATUS or last_try:
                    raise FetchError(f"HTTP {exc.code}：{request.full_url}", exc.code) from exc
            except OSError as exc:  # 切断、時間切れ、暗号化通信の失敗など
                if last_try:
                    raise FetchError(f"接続できない：{request.full_url}（{exc}）") from exc
            self._sleep(self.retry_waits[attempt])
        raise FetchError(f"接続できない：{request.full_url}")

    def allowed(self, url: str) -> bool:
        """robots.txt で取得が認められているか。"""
        parts = urllib.parse.urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        parser = self._robots.get(base)
        if parser is None:
            parser = urllib.robotparser.RobotFileParser()
            try:
                text = self._open(urllib.request.Request(base + "/robots.txt"))
                parser.parse(text.decode("utf-8", "replace").splitlines())
            except FetchError as exc:
                # 標準ライブラリと同じ扱い：401・403 は禁止、ほかの 4xx（ない）は制限なし
                if exc.status in (401, 403):
                    parser.disallow_all = True
                elif exc.status is not None and 400 <= exc.status < 500:
                    parser.allow_all = True
                else:
                    raise
            self._robots[base] = parser
        return parser.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> bytes:
        if not self.allowed(url):
            raise FetchError(f"robots.txt で禁止されている：{url}")
        return self._open(urllib.request.Request(url))

    def post(self, url: str, fields: dict[str, str], referer: str) -> bytes:
        if not self.allowed(url):
            raise FetchError(f"robots.txt で禁止されている：{url}")
        body = urllib.parse.urlencode(fields, encoding="utf-8").encode("ascii")
        headers = {"Referer": referer, "Content-Type": "application/x-www-form-urlencoded"}
        return self._open(urllib.request.Request(url, data=body, headers=headers))
