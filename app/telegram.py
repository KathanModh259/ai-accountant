"""Minimal Telegram Bot API client (no framework, so it runs the same under webhook or polling)."""
from __future__ import annotations

import logging
import os

import httpx

log = logging.getLogger(__name__)


def _url(method: str) -> str:
    return f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"


def call(method: str, http_timeout: float = 30, **params):
    files = params.pop("files", None)
    r = httpx.post(_url(method), data=params if files else None, json=None if files else params,
                   files=files, timeout=http_timeout)
    if r.status_code != 200:
        log.warning("telegram %s -> %s %s", method, r.status_code, r.text[:300])
    return r.json()


def send_text(chat_id: int, text: str, reply_markup: dict | None = None):
    # Telegram caps a message at 4096 chars; split on line breaks.
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    chunks.append(cur)
    for i, c in enumerate(chunks):
        params = {"chat_id": chat_id, "text": c, "parse_mode": "HTML", "disable_web_page_preview": True}
        if reply_markup and i == len(chunks) - 1:
            params["reply_markup"] = reply_markup
        res = call("sendMessage", **params)
        if not res.get("ok"):  # fall back to plain text if HTML parsing failed
            params.pop("parse_mode")
            call("sendMessage", **params)


def send_typing(chat_id: int, action: str = "typing"):
    call("sendChatAction", chat_id=chat_id, action=action)


def send_document(chat_id: int, path: str, caption: str = ""):
    with open(path, "rb") as f:
        call("sendDocument", http_timeout=60, chat_id=str(chat_id), caption=caption[:1000],
             files={"document": (os.path.basename(path), f)})


def download_file(file_id: str) -> bytes:
    info = call("getFile", file_id=file_id)
    fp = info["result"]["file_path"]
    r = httpx.get(f"https://api.telegram.org/file/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{fp}", timeout=60)
    r.raise_for_status()
    return r.content


def answer_callback(callback_id: str):
    call("answerCallbackQuery", callback_query_id=callback_id)
