"""画面を起動する。

使い方（PowerShell）：uv run python scripts\\run.py
ブラウザで http://127.0.0.1:8105 を開く。止めるときは Ctrl+C。
このパソコンの中（127.0.0.1）だけで動き、外からはつながらない。
"""

from __future__ import annotations

import uvicorn

from customsbench.i18n import notices
from customsbench.textio import use_utf8_stdout

HOST = "127.0.0.1"
PORT = 8105


def main() -> None:
    use_utf8_stdout()
    for line in notices():
        print(line)
    print(f"画面：http://{HOST}:{PORT} （止めるときは Ctrl+C）", flush=True)
    uvicorn.run("customsbench.web:app", host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
