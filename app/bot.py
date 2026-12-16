"""Telegram update handling, shared by the webhook (Render) and long-polling (local) modes.

    python -m app.bot          # run locally with long polling
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections import deque

from . import agent, llm, telegram as tg
from .exporter import to_docx, to_pdf

log = logging.getLogger(__name__)
_seen = deque(maxlen=500)


def _buttons(chat_id, reply: agent.Reply) -> dict | None:
    if not reply.answers:
        return None
    rows = [[{"text": "📄 PDF", "callback_data": "x:pdf"}, {"text": "📝 Word", "callback_data": "x:docx"},
             {"text": "🔎 Sources", "callback_data": "x:src"}]]
    fups = []
    for a in reply.answers:
        fups += a.followups
    s = agent.session(chat_id)
    s.followups = list(dict.fromkeys(fups))[:2]
    for i, f in enumerate(s.followups):
        rows.append([{"text": f"➡️ {f[:60]}", "callback_data": f"f:{i}"}])
    return {"inline_keyboard": rows}


def _send_reply(chat_id, reply: agent.Reply):
    tg.send_text(chat_id, reply.text, reply_markup=_buttons(chat_id, reply) if not reply.export else None)
    if reply.export and reply.answers:
        _send_file(chat_id, reply.export)


def _send_file(chat_id, fmt: str):
    s = agent.session(chat_id)
    if not s.answers:
        tg.send_text(chat_id, "Ask a question first, then I can send it as a file.")
        return
    tg.send_typing(chat_id, "upload_document")
    path = (to_pdf if fmt == "pdf" else to_docx)(s.answers, s.question or s.answers[0].title)
    tg.send_document(chat_id, path, caption=f"{s.question or s.answers[0].title}")


def ask(chat_id, text: str):
    tg.send_typing(chat_id)
    t0 = time.time()
    reply = agent.handle(chat_id, text)
    log.info("chat=%s q=%r tool=%s provider=%s %.1fs", chat_id, text[:80], reply.meta.get("tool"),
             reply.meta.get("provider"), time.time() - t0)
    _send_reply(chat_id, reply)


def handle_update(u: dict):
    uid = u.get("update_id")
    if uid in _seen:
        return
    _seen.append(uid)
    try:
        if "callback_query" in u:
            cq = u["callback_query"]
            chat_id = cq["message"]["chat"]["id"]
            tg.answer_callback(cq["id"])
            data = cq.get("data", "")
            if data == "x:pdf":
                _send_file(chat_id, "pdf")
            elif data == "x:docx":
                _send_file(chat_id, "docx")
            elif data == "x:src":
                _send_reply(chat_id, agent.handle(chat_id, "/sources"))
            elif data.startswith("f:"):
                fups = getattr(agent.session(chat_id), "followups", [])
                i = int(data[2:])
                if i < len(fups):
                    tg.send_text(chat_id, f"<i>{fups[i]}</i>")
                    ask(chat_id, fups[i])
            return
        msg = u.get("message") or u.get("edited_message")
        if not msg:
            return
        chat_id = msg["chat"]["id"]
        if "voice" in msg or "audio" in msg:
            v = msg.get("voice") or msg.get("audio")
            tg.send_typing(chat_id, "typing")
            audio = tg.download_file(v["file_id"])
            text = llm.transcribe(audio)
            if not text:
                tg.send_text(chat_id, "Sorry, I couldn't make out that voice note. Could you type it?")
                return
            tg.send_text(chat_id, f"🎙️ <i>{text}</i>")
            ask(chat_id, text)
            return
        text = msg.get("text") or msg.get("caption") or ""
        if text:
            ask(chat_id, re.sub(r"@\w+bot\b", "", text, flags=re.I).strip())
    except Exception:
        log.exception("update failed")
        try:
            chat_id = (u.get("message") or u.get("callback_query", {}).get("message", {})).get("chat", {}).get("id")
            if chat_id:
                tg.send_text(chat_id, "Something went wrong on my side. Please try again in a moment.")
        except Exception:
            pass


def poll():
    """Long polling for local runs (no public URL needed)."""
    tg.call("deleteWebhook")
    me = tg.call("getMe")
    log.info("polling as @%s", me.get("result", {}).get("username"))
    offset = None
    while True:
        try:
            res = tg.call("getUpdates", http_timeout=45, timeout=30, offset=offset,
                          allowed_updates=["message", "callback_query"])
            for u in res.get("result", []):
                offset = u["update_id"] + 1
                handle_update(u)
        except Exception as e:
            log.warning("poll error %s", e)
            time.sleep(3)


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .data import load
    load()
    poll()
