"""Web server for Render: Telegram webhook + a small web chat (a second live link for reviewers).

    uvicorn app.main:app --port 8000
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import threading

from fastapi import BackgroundTasks, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from . import agent, bot, llm, telegram as tg
from .checks import run_checks
from .data import load
from .exporter import to_docx, to_pdf

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")
app = FastAPI(title="AI Accountant")
SECRET = re.sub(r"[^A-Za-z0-9_-]", "", os.getenv("TELEGRAM_WEBHOOK_SECRET") or "") or secrets.token_hex(16)
CHECKS: list = []


@app.on_event("startup")
def startup():
    load()
    CHECKS[:] = run_checks()
    log.info("data loaded; checks %d/%d pass", sum(c[1] for c in CHECKS), len(CHECKS))
    base = os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if os.getenv("TELEGRAM_BOT_TOKEN") and base:
        res = tg.call("setWebhook", url=f"{base.rstrip('/')}/telegram", secret_token=SECRET,
                      allowed_updates=["message", "callback_query"], drop_pending_updates=False)
        log.info("setWebhook -> %s", res)
        tg.call("setMyCommands", commands=[
            {"command": "help", "description": "What I can answer"},
            {"command": "checks", "description": "How every number is verified"},
            {"command": "sources", "description": "Where the last answer's numbers came from"},
            {"command": "reset", "description": "Forget the conversation"}])


@app.get("/health")
def health():
    return {"ok": True, "checks_passed": int(sum(bool(c[1]) for c in CHECKS)), "checks": len(CHECKS), "llm": llm.available()}


@app.post("/telegram")
async def telegram_webhook(request: Request, background: BackgroundTasks,
                           x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if x_telegram_bot_api_secret_token != SECRET:
        raise HTTPException(403)
    update = await request.json()
    background.add_task(bot.handle_update, update)  # answer Telegram fast, work in the background
    return {"ok": True}


# ------------------------------------------------------------------ web chat
@app.post("/api/ask")
def api_ask(q: str = Form(...), sid: str = Form(...)):
    r = agent.handle(f"web:{sid}", q)
    fups = []
    for a in r.answers:
        fups += a.followups
    return {"html": r.text, "export": r.export, "has_answer": bool(r.answers), "followups": list(dict.fromkeys(fups))[:2],
            "provider": r.meta.get("provider")}


@app.post("/api/voice")
async def api_voice(sid: str = Form(...), audio: UploadFile = File(...)):
    data = await audio.read()
    text = llm.transcribe(data, filename=audio.filename or "voice.webm")
    if not text:
        return JSONResponse({"error": "Couldn't transcribe that. Please type it."}, status_code=422)
    r = agent.handle(f"web:{sid}", text)
    return {"q": text, "html": r.text, "has_answer": bool(r.answers)}


@app.get("/api/export/{sid}/{fmt}")
def api_export(sid: str, fmt: str):
    s = agent.session(f"web:{sid}")
    if not s.answers:
        raise HTTPException(404, "Ask a question first")
    path = (to_pdf if fmt == "pdf" else to_docx)(s.answers, s.question or s.answers[0].title)
    return FileResponse(path, filename=os.path.basename(path))


@app.get("/", response_class=HTMLResponse)
def home():
    with open(os.path.join(os.path.dirname(__file__), "web.html"), encoding="utf-8") as f:
        page = f.read()
    return page.replace("{{BOT}}", os.getenv("TELEGRAM_BOT_USERNAME", ""))
