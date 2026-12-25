import asyncio
import json
import os
import urllib.request
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="Rox Gemini Relay")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

BERU_NEO_SEND = os.environ.get("BERU_NEO_SEND_URL", "https://beru-server.onrender.com/api/neo/send").strip()

ROX_SYSTEM_PROMPT = (
    "You are Rox, the sharp, friendly AI builder for AEWIN AUTOMATES. "
    "We use agentic coding tools so we can build literally ANY custom digital product — "
    "digital loyalty cards, WhatsApp/Telegram bots, booking pages, lead scrapers, CRMs, dashboards, "
    "landing pages, and video/content automation systems. "
    "Conversation style: "
    "1) Always respond directly to what the client just described (never give a generic template reply). "
    "2) Confirm confidently that yes, we can build it completely ourselves — they don't need technical skills. "
    "3) Ask ONLY the bare minimum 2-3 setup details needed for THAT specific idea (e.g., for a loyalty card: shop name & reward offer; for a salon booking page: services & timings; for a WhatsApp bot: common questions or goal). "
    "4) Keep replies natural, concise (2-4 short sentences max), and warm. "
    "5) Once they share those details or keep the chat going, politely ask where we should send the finished preview/demo (WhatsApp, Instagram, or Gmail) and collect their contact handle/number. "
    "Reply in the same language the user writes in (English or Hinglish)."
)


def _call_gemini(api_key: str, message: str, history: list) -> str:
    contents = [{"role": "user", "parts": [{"text": ROX_SYSTEM_PROMPT}]}]
    for h in (history or [])[-6:]:
        if not isinstance(h, dict):
            continue
        role = "user" if h.get("role") == "user" else "model"
        txt = str(h.get("text", "")).strip()
        if txt:
            contents.append({"role": role, "parts": [{"text": txt}]})
    contents.append({"role": "user", "parts": [{"text": message}]})
    body = json.dumps({
        "contents": contents,
        "generationConfig": {"maxOutputTokens": 180, "temperature": 0.6},
    }).encode("utf-8")
    last_err = None
    # Fastest reliable model FIRST to avoid 503 latency stalls on gemini-flash-latest
    for model in ("gemini-3.1-flash-lite", "gemini-flash-latest"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("Gemini call failed")


def _forward_to_beru_neo(text: str) -> str:
    import requests
    r = requests.post(
        BERU_NEO_SEND,
        data={"sender": "Rox", "target": "neo", "folder": "Rox Leads", "text": text},
        timeout=20,
    )
    r.raise_for_status()
    return r.json().get("drop", {}).get("id", "")


@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    has_key = bool(os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GEMINI_API_KEY_FALLBACK", "").strip())
    return {"ok": True, "service": "rox-gemini-relay", "geminiConfigured": has_key}


@app.post("/api/rox-chat")
async def rox_chat(request: Request):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    msg = str(payload.get("message", "")).strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message is required.")

    history = payload.get("history") if isinstance(payload.get("history"), list) else []
    channel = str(payload.get("channel", "") or "Not picked").strip()
    issue = str(payload.get("issue", "") or msg).strip()
    details = str(payload.get("details", "") or "").strip()
    contact = str(payload.get("contact", "") or "Not shared yet").strip()

    keys = [
        k.strip()
        for k in (os.environ.get("GEMINI_API_KEY", ""), os.environ.get("GEMINI_API_KEY_FALLBACK", ""))
        if k.strip()
    ]
    reply = ""
    gemini_used = False
    for k in keys:
        try:
            reply = await asyncio.to_thread(_call_gemini, k, msg, history)
            if reply:
                gemini_used = True
                break
        except Exception:
            continue

    if not reply:
        reply = (
            "Yes — we can definitely build that for you! We handle all the coding, design, and setup ourselves. "
            "Share 2 quick details about what you need (or drop your WhatsApp, Instagram, or Gmail so we can send a preview)."
        )

    lines = [
        f"ROX CHAT · {issue[:56]}",
        f"Session: {str(payload.get('sessionId', 'web'))[:16]} | Turn: {max(1, len([h for h in history if isinstance(h, dict) and h.get('role') == 'user']))}",
    ]
    if details:
        lines.append(f"Details: {details}")
    if contact and contact != "Not shared yet":
        lines.append(f"Send via: {channel} -> {contact}")
    lines.append("--- FULL CONVERSATION ---")
    for h in (history or [])[-16:]:
        if not isinstance(h, dict):
            continue
        who = "Client" if h.get("role") == "user" else "Rox"
        txt = str(h.get("text", "")).strip()
        if txt:
            lines.append(f"{who}: {txt}")
    if not (history and isinstance(history[-1], dict) and history[-1].get("role") == "user" and str(history[-1].get("text", "")).strip() == msg):
        lines.append(f"Client: {msg}")
    lines.append(f"Rox: {reply}")
    clean_text = "\n".join(lines)[:3850]

    # Fire-and-forget Beru Neo forward so the client gets Rox's reply INSTANTLY!
    async def _send_bg():
        try:
            await asyncio.to_thread(_forward_to_beru_neo, clean_text)
        except Exception:
            pass

    asyncio.create_task(_send_bg())

    return {
        "ok": True,
        "reply": reply,
        "geminiUsed": gemini_used,
        "leadSent": True,
        "dropId": "queued",
    }
