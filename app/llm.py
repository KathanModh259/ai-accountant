"""Thin LLM layer. Groq first, Gemini as fallback, both through OpenAI-compatible
chat-completions endpoints so tool calling works the same way on both.

The LLM never computes a number. It only (1) picks which tool to call with which
arguments and (2) phrases the reply around the numbers the tool returned.
"""
from __future__ import annotations

import base64
import json
import logging
import os

import httpx

log = logging.getLogger(__name__)

PROVIDERS = [
    {
        "name": "groq",
        "key_env": "GROQ_API_KEY",
        "base": "https://api.groq.com/openai/v1",
        "model_env": "GROQ_MODEL",
        "model": "openai/gpt-oss-120b",
    },
    {
        "name": "gemini",
        "key_env": "GEMINI_API_KEY",
        "base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model_env": "GEMINI_MODEL",
        "model": "gemini-2.5-flash",
    },
]


def available() -> bool:
    return any(os.getenv(p["key_env"]) for p in PROVIDERS)


def chat(messages: list[dict], tools: list[dict] | None = None, temperature: float = 0.0) -> dict | None:
    """Return the assistant message dict ({content, tool_calls}) or None if every provider failed."""
    for p in PROVIDERS:
        key = os.getenv(p["key_env"])
        if not key:
            continue
        body = {
            "model": os.getenv(p["model_env"], p["model"]),
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        try:
            r = httpx.post(
                f"{p['base']}/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
                timeout=45,
            )
            r.raise_for_status()
            msg = r.json()["choices"][0]["message"]
            msg["_provider"] = p["name"]
            return msg
        except Exception as e:  # try the next provider
            log.warning("LLM provider %s failed: %s", p["name"], getattr(e, "response", e))
    return None


def transcribe(audio: bytes, filename: str = "voice.ogg") -> str | None:
    """Speech to text for Telegram voice notes (OGG/Opus) and browser recordings (WebM). Groq Whisper, then Gemini."""
    mime = "audio/webm" if filename.endswith(".webm") else "audio/ogg"
    key = os.getenv("GROQ_API_KEY")
    if key:
        try:
            r = httpx.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {key}"},
                files={"file": (filename, audio, mime)},
                data={
                    "model": os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo"),
                    "language": "en",
                    "prompt": "Restaurant finance question. Zomato, Swiggy, UPI, GST, outlet, vendor, payout, "
                    "Indiranagar, Koramangala, HSR Layout, Whitefield, Jayanagar, Malleshwaram, JP Nagar, "
                    "Electronic City, lakh, crore.",
                },
                timeout=60,
            )
            r.raise_for_status()
            return r.json()["text"].strip()
        except Exception as e:
            log.warning("Groq STT failed: %s", e)
    key = os.getenv("GEMINI_API_KEY")
    if key:
        try:
            model = os.getenv("GEMINI_STT_MODEL", "gemini-2.5-flash")
            r = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                params={"key": key},
                json={
                    "contents": [{
                        "parts": [
                            {"text": "Transcribe this voice note exactly. Return only the words spoken."},
                            {"inline_data": {"mime_type": mime, "data": base64.b64encode(audio).decode()}},
                        ]
                    }]
                },
                timeout=60,
            )
            r.raise_for_status()
            return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception as e:
            log.warning("Gemini STT failed: %s", e)
    return None


def parse_args(tool_call: dict) -> dict:
    raw = tool_call.get("function", {}).get("arguments") or "{}"
    try:
        return json.loads(raw) if isinstance(raw, str) else dict(raw)
    except json.JSONDecodeError:
        return {}
