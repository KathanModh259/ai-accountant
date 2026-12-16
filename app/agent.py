"""The brain: turns a message into tool calls, keeps per-chat memory for follow-ups,
and writes a short direct answer on top whose numbers are verified against the tool output."""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

from . import llm, router, tools
from .answer import Answer
from .data import AS_OF, load

log = logging.getLogger(__name__)


@dataclass
class Session:
    history: list[dict] = field(default_factory=list)   # compact chat history for the LLM
    last: dict | None = None                            # {"tool", "args"} of the last call
    answers: list[Answer] = field(default_factory=list)  # answers to the last question (for PDF/Word)
    question: str = ""
    updated: float = field(default_factory=time.time)


SESSIONS: dict[str, Session] = {}


def session(chat_id) -> Session:
    s = SESSIONS.setdefault(str(chat_id), Session())
    s.updated = time.time()
    return s


@dataclass
class Reply:
    text: str                     # Telegram HTML
    answers: list[Answer] = field(default_factory=list)
    export: str | None = None     # "pdf" / "docx" when the user asked for a file
    meta: dict = field(default_factory=dict)


def system_prompt() -> str:
    d = load()
    return f"""You are the AI accountant for Namma Oota Kitchens, a chain of 8 restaurants in Bengaluru.
Owners and finance heads ask questions in chat; you answer with numbers from their books.

Data: Sep-Nov 2026, as of {AS_OF:%d %b %Y}. "Last month"/"this month" means Nov 2026. "This week" means 1-7 Dec 2026.
Outlets: {', '.join(d.outlet_names)} (codes BLR01-BLR08), plus a central kitchen and staff canteen.
Channels: Dine-in, Takeaway, Swiggy, Zomato, Catering. Money: INR.

Rules:
- NEVER state a number from your own knowledge or arithmetic. Every figure must come from a tool. Always call a tool for any question about the business.
- Pick the tool(s) that answer the question; call several if the question has several parts.
- Follow-ups ("what about Swiggy?", "and in September?", "only Indiranagar") reuse the previous tool and arguments with the change applied. Look at the conversation so far.
- Pass months and outlets as the user said them (e.g. month="October", outlet="Indiranagar").
- For "compare X for each outlet" questions, set by_outlet=true.
- If a question is outside the data (e.g. weather), say what you can answer instead. Keep replies short."""


SUMMARY_PROMPT = """Write the direct answer to the user's question in 1-3 short sentences, like a sharp finance head would say it
on WhatsApp. Lead with the answer itself (yes/no, the number, the name). Use ONLY numbers that appear in the tool
results below, copied exactly as written there (same ₹ formatting). Do not add numbers, do not round, do not compute.
No greetings, no markdown, no bullet points. If the tool results say something needs action, say what in a few words."""


# ---------------------------------------------------------------- export intents
EXPORT_RE = re.compile(r"\b(pdf|word|docx|document|report file|download|as a file|send (it|this|that) as)\b", re.I)


def wants_export(text: str) -> str | None:
    t = text.lower()
    if not EXPORT_RE.search(t):
        return None
    if re.search(r"word|docx|\bdoc\b", t):
        return "docx"
    return "pdf"


# ---------------------------------------------------------------- number guard
NUM_RE = re.compile(r"-?₹?\s?\d[\d,]*(?:\.\d+)?\s?%?")


def _nums(text: str) -> set[str]:
    out = set()
    for m in NUM_RE.findall(text):
        n = m.replace("₹", "").replace(",", "").replace(" ", "").replace("%", "")
        n = n.lstrip("-")
        try:
            f = float(n)
        except ValueError:
            continue
        out.add(f"{f:.2f}")
    return out


def guard(summary: str, answers: list[Answer]) -> bool:
    """True if every number in the LLM summary appears verbatim in the tool output."""
    allowed = set()
    for a in answers:
        allowed |= _nums(a.all_text())
        allowed |= _nums(json.dumps(a.data, default=str))
    bad = [n for n in _nums(summary) if n not in allowed and float(n) > 31 and not (2020 <= float(n) <= 2030)]
    if bad:
        log.info("number guard rejected %s", bad)
    return not bad


# ---------------------------------------------------------------- main entry
def handle(chat_id, text: str) -> Reply:
    s = session(chat_id)
    text = (text or "").strip()
    low = text.lower()

    if low in ("/start", "/help", "help", "hi", "hello", "hey"):
        return Reply(help_text())
    if low in ("/reset", "reset", "start over", "new question"):
        SESSIONS.pop(str(chat_id), None)
        return Reply("Cleared. Ask me anything about sales, payouts, vendors or cash.")
    if low in ("/checks", "/check"):
        text, low = "how do you check the numbers", "how do you check the numbers"
    if low in ("/sources", "sources", "where did that come from", "source?"):
        if not s.answers:
            return Reply("Ask a question first, then I can show where each number came from.")
        lines = []
        for a in s.answers:
            lines += [f"<b>{a.title}</b>"] + [f"• {x}" for x in a.sources] + [f"⚠️ {n}" for n in a.notes]
        return Reply("\n".join(lines))

    exp = wants_export(text)
    if exp and s.answers and len(text.split()) <= 8 and not router.route(text.replace("pdf", "").replace("word", ""), None):
        return Reply(f"Here's that as a {'PDF' if exp == 'pdf' else 'Word file'}.", s.answers, export=exp)

    answers, provider = [], None
    if llm.available():
        try:
            answers, calls, provider = _llm_route(s, text)
        except Exception as e:
            log.exception("LLM routing failed: %s", e)
            answers = []
        if provider and not answers and calls == "TEXT":
            pass
    if not answers:
        r = router.route(text, s.last)
        if r:
            name, args = r
            answers = [tools.run(name, args)]
            s.last = {"tool": name, "args": args}
            provider = provider or "rules"
    if not answers:
        if provider and isinstance(getattr(s, "_last_text", None), str):
            reply = s._last_text
        else:
            reply = ("I can answer questions about sales, Swiggy/Zomato payouts, vendors you owe, catering dues, "
                     "cash and the bank. Try: <i>How much did Zomato pay us in October?</i>")
        s.history += [{"role": "user", "content": text}, {"role": "assistant", "content": re.sub("<[^>]+>", "", reply)}]
        return Reply(reply)

    summary = _summarise(text, answers) if llm.available() else None
    s.answers, s.question = answers, text
    body = "\n\n━━━━━━━━━━\n\n".join(a.to_telegram() for a in answers)
    if summary:
        body = f"💬 {summary}\n\n{body}"
    s.history += [{"role": "user", "content": text},
                  {"role": "assistant", "content": (summary or "") + " | " + "; ".join(
                      f"{a.title}: {json.dumps(a.data, default=str)[:400]}" for a in answers)}]
    s.history = s.history[-12:]
    return Reply(body, answers, export=exp, meta={"provider": provider, "tool": s.last})


def _llm_route(s: Session, text: str):
    msgs = [{"role": "system", "content": system_prompt()}, *s.history[-10:], {"role": "user", "content": text}]
    msg = llm.chat(msgs, tools=tools.schemas())
    if not msg:
        return [], None, None
    calls = msg.get("tool_calls") or []
    if not calls:
        content = (msg.get("content") or "").strip()
        # the LLM answered in words: only allowed if it contains no figures
        if content and not _nums(content) - {f"{float(i):.2f}" for i in range(0, 32)}:
            s._last_text = content
            return [], "TEXT", msg.get("_provider")
        return [], None, msg.get("_provider")
    answers = []
    for c in calls[:3]:
        name = c["function"]["name"]
        if name not in tools.TOOLS:
            continue
        args = llm.parse_args(c)
        log.info("tool %s %s", name, args)
        answers.append(tools.run(name, args))
        s.last = {"tool": name, "args": args}
    return answers, [c["function"]["name"] for c in calls], msg.get("_provider")


def _summarise(question: str, answers: list[Answer]) -> str | None:
    payload = "\n\n".join(re.sub(r"<[^>]+>", "", "\n".join([a.title, *a.lines, *a.notes])) for a in answers)
    msg = llm.chat([{"role": "system", "content": SUMMARY_PROMPT},
                    {"role": "user", "content": f"Question: {question}\n\nTool results:\n{payload}"}], temperature=0.1)
    if not msg or not msg.get("content"):
        return None
    out = msg["content"].strip().replace("**", "")
    return out if guard(out, answers) else None


def help_text() -> str:
    return ("👋 I'm your AI accountant for <b>Namma Oota Kitchens</b> (8 outlets, Sep-Nov 2026).\n\n"
            "Ask by typing or a voice note, for example:\n"
            "• How much did Zomato pay us in October, and does it match our sales?\n"
            "• Which vendors haven't we paid, and how much do we owe them?\n"
            "• Which outlet did best last month?\n"
            "• Compare Zomato payouts to sales for each outlet in October. Which gap is biggest?\n"
            "• Which vendors are overdue, and what happens to cash if we pay them all this week?\n"
            "• Is any cash missing at the outlets?\n\n"
            "Follow-ups work (<i>what about Swiggy?</i>, <i>and September?</i>). "
            "Say <b>PDF</b> or <b>Word</b> to get the last answer as a file, <b>sources</b> to see where each number came from, "
            "/checks to see how I verify the numbers.")
