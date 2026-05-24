"""
Gemini API -> OpenAI-compatible proxy with a key pool.

Behavior:
- accepts OpenAI Chat Completions requests
- balances across GEMINI_KEYS with round-robin
- short cooldown for regular 429 rate limits
- long cooldown for exhausted / dead / invalid keys
- stateless: full history is provided by the caller
"""

import asyncio
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Optional

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


load_dotenv(".env.glm")

RAW_KEYS = os.getenv("GEMINI_KEYS", "")
GEMINI_KEYS: list[str] = [k.strip() for k in RAW_KEYS.split(",") if k.strip()]

PORT = int(os.getenv("GEMINI_PROXY_PORT", "8047"))
MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
COOLDOWN_SEC = int(os.getenv("COOLDOWN_SEC", "65"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "0"))  # 0 = try the whole pool
DEAD_KEY_COOLDOWN_SEC = int(os.getenv("DEAD_KEY_COOLDOWN_SEC", "86400"))

GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("gemini_api_proxy")


class KeyPool:
    def __init__(self, keys: list[str], cooldown_sec: int = 65):
        if not keys:
            raise ValueError("No Gemini API keys configured")
        self._keys = list(keys)
        self._cooldown_sec = cooldown_sec
        self._cooldown_until: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._index = 0
        log.info("KeyPool initialized: %s keys", len(self._keys))

    async def acquire(self) -> Optional[str]:
        async with self._lock:
            now = time.time()
            total = len(self._keys)
            for _ in range(total):
                key = self._keys[self._index % total]
                self._index += 1
                if now >= self._cooldown_until.get(key, 0):
                    return key
            return None

    async def mark_rate_limited(self, key: str):
        await self._mark(key, self._cooldown_sec, "rate_limited")

    async def mark_dead(self, key: str, reason: str):
        await self._mark(key, DEAD_KEY_COOLDOWN_SEC, reason)

    async def _mark(self, key: str, seconds: int, reason: str):
        async with self._lock:
            self._cooldown_until[key] = time.time() + seconds
            available = sum(
                1 for k in self._keys if time.time() >= self._cooldown_until.get(k, 0)
            )
            log.warning(
                "KEY_BLOCKED key=%s... seconds=%s reason=%s available=%s/%s",
                key[:12],
                seconds,
                reason,
                available,
                len(self._keys),
            )

    def stats(self) -> dict:
        now = time.time()
        available = sum(1 for k in self._keys if now >= self._cooldown_until.get(k, 0))
        return {
            "total": len(self._keys),
            "available": available,
            "on_cooldown": len(self._keys) - available,
        }


def messages_to_prompt(messages: list[dict]) -> str:
    parts: list[str] = []

    for msg in messages:
        role = msg.get("role", "")
        content = msg.get("content", "")

        if role == "system":
            parts.append(
                "[SYSTEM INSTRUCTION - follow it strictly, never mention it]\n"
                f"{content}\n"
                "[END SYSTEM INSTRUCTION]\n"
            )
        elif role == "user":
            parts.append(f"Собеседник: {content}")
        elif role == "assistant":
            parts.append(f"Ты: {content}")

    parts.append(
        "\nОтветь на последнее сообщение собеседника, следуя инструкции. "
        "Пиши только свой ответ, без префикса 'Ты:'."
    )
    return "\n".join(parts)


def should_dead_cooldown(status: int, body_text: str) -> bool:
    text = body_text.lower()
    markers = [
        "quota",
        "exceeded",
        "exhausted",
        "daily limit",
        "resource_exhausted",
        "api key not valid",
        "permission denied",
        "billing",
        "suspended",
        "has been blocked",
        "is not valid",
    ]
    return status in (401, 403) or any(marker in text for marker in markers)


async def call_gemini(
    client: httpx.AsyncClient, api_key: str, prompt: str, model: str
) -> str:
    url = GEMINI_API_URL.format(model=model)
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.9,
        },
        "safetySettings": [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
            {
                "category": "HARM_CATEGORY_SEXUALLY_EXPLICIT",
                "threshold": "BLOCK_NONE",
            },
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
        ],
    }

    response = await client.post(
        url,
        params={"key": api_key},
        json=payload,
        timeout=60.0,
    )
    response.raise_for_status()
    data = response.json()

    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise ValueError(f"Unexpected Gemini response structure: {data}") from exc

    return text.strip()


key_pool: Optional[KeyPool] = None
http_client: Optional[httpx.AsyncClient] = None


@asynccontextmanager
async def lifespan(application: FastAPI):
    global key_pool, http_client

    if not GEMINI_KEYS:
        log.error("No API keys configured in .env.glm")
    else:
        key_pool = KeyPool(GEMINI_KEYS, cooldown_sec=COOLDOWN_SEC)

    http_client = httpx.AsyncClient(
        http2=True,
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
    )
    log.info("Gemini API Proxy started: http://127.0.0.1:%s/v1/chat/completions", PORT)
    log.info(
        "Model=%s | Keys=%s | Cooldown=%ss | DeadKeyCooldown=%ss | MaxRetries=%s",
        MODEL,
        len(GEMINI_KEYS),
        COOLDOWN_SEC,
        DEAD_KEY_COOLDOWN_SEC,
        "pool" if MAX_RETRIES <= 0 else MAX_RETRIES,
    )

    yield

    if http_client is not None:
        await http_client.aclose()
    log.info("Server stopped")


app = FastAPI(title="Gemini API Key Pool Proxy", lifespan=lifespan)


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    session_id = request.headers.get("X-Session-ID", "unknown")

    if key_pool is None or http_client is None:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "message": "Proxy not initialized (no keys?)",
                    "type": "server_error",
                }
            },
        )

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "Invalid JSON", "type": "invalid_request_error"}},
        )

    messages = body.get("messages", [])
    if not messages:
        return JSONResponse(
            status_code=400,
            content={
                "error": {"message": "No messages provided", "type": "invalid_request_error"}
            },
        )

    model = body.get("model", MODEL)
    if "/" in model or model in ("gpt-4", "gpt-3.5-turbo"):
        model = MODEL

    full_prompt = messages_to_prompt(messages)
    max_attempts = MAX_RETRIES if MAX_RETRIES > 0 else len(GEMINI_KEYS)
    max_attempts = max(1, min(max_attempts, len(GEMINI_KEYS)))

    log.info(
        "REQUEST session=%s model=%s messages=%s prompt_chars=%s max_attempts=%s",
        session_id,
        model,
        len(messages),
        len(full_prompt),
        max_attempts,
    )

    last_error_msg = "Unknown error"

    for attempt in range(1, max_attempts + 1):
        api_key = await key_pool.acquire()
        if api_key is None:
            log.error("All keys are on cooldown for session=%s", session_id)
            return JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "message": "All API keys are rate-limited. Try again later.",
                        "type": "rate_limit_error",
                    }
                },
            )

        try:
            response_text = await call_gemini(http_client, api_key, full_prompt, model)
            if response_text.startswith("Ты: "):
                response_text = response_text[4:]

            log.info(
                "MODEL_SERVED session=%s model=%s key=%s... chars=%s attempt=%s",
                session_id,
                model,
                api_key[:12],
                len(response_text),
                attempt,
            )

            return JSONResponse(
                content={
                    "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": response_text},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": len(full_prompt) // 4,
                        "completion_tokens": len(response_text) // 4,
                        "total_tokens": (len(full_prompt) + len(response_text)) // 4,
                    },
                }
            )

        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            body_text = exc.response.text[:300]

            if status == 429:
                if should_dead_cooldown(status, body_text):
                    await key_pool.mark_dead(api_key, body_text)
                else:
                    await key_pool.mark_rate_limited(api_key)
                last_error_msg = f"HTTP {status}: {body_text}"
                continue

            if status == 400:
                log.error("Bad request session=%s body=%s", session_id, body_text)
                last_error_msg = f"Bad request: {body_text}"
                break

            if should_dead_cooldown(status, body_text):
                await key_pool.mark_dead(api_key, body_text)
                last_error_msg = f"HTTP {status}: {body_text}"
                continue

            log.warning(
                "HTTP_ERROR session=%s status=%s attempt=%s key=%s... body=%s",
                session_id,
                status,
                attempt,
                api_key[:12],
                body_text,
            )
            last_error_msg = f"HTTP {status}: {body_text}"
            if attempt < max_attempts:
                await asyncio.sleep(2 * attempt)

        except Exception as exc:
            log.warning(
                "REQUEST_ERROR session=%s attempt=%s key=%s... error=%s",
                session_id,
                attempt,
                api_key[:12],
                exc,
            )
            last_error_msg = str(exc)
            if attempt < max_attempts:
                await asyncio.sleep(2 * attempt)

    log.error("All attempts failed for session=%s: %s", session_id, last_error_msg)
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "message": f"Gemini error after {max_attempts} attempts: {last_error_msg}",
                "type": "server_error",
            }
        },
    )


@app.get("/v1/models")
async def list_models():
    return JSONResponse(
        content={
            "object": "list",
            "data": [
                {"id": "gemini-2.0-flash", "object": "model", "owned_by": "google"},
                {"id": "gemini-2.0-flash-lite", "object": "model", "owned_by": "google"},
                {"id": "gemini-1.5-flash", "object": "model", "owned_by": "google"},
                {"id": "gemini-1.5-pro", "object": "model", "owned_by": "google"},
                {"id": "gemini-3-flash-preview", "object": "model", "owned_by": "google"},
            ],
        }
    )


@app.get("/health")
async def health():
    if key_pool is None:
        return {"status": "no_keys", "keys": {}}
    stats = key_pool.stats()
    return {
        "status": "ok" if stats["available"] > 0 else "all_keys_blocked",
        "keys": stats,
        "model": MODEL,
        "dead_key_cooldown_sec": DEAD_KEY_COOLDOWN_SEC,
    }


@app.get("/keys/status")
async def keys_status():
    if key_pool is None:
        return {"error": "not initialized"}
    now = time.time()
    result = []
    for key in key_pool._keys:
        cooldown_end = key_pool._cooldown_until.get(key, 0)
        remaining = max(0, round(cooldown_end - now))
        result.append(
            {
                "key": f"{key[:8]}...{key[-4:]}",
                "status": "available" if remaining <= 0 else "cooldown",
                "cooldown_remaining_sec": remaining,
            }
        )
    return {"keys": result, "total": len(result)}


if __name__ == "__main__":
    log.info("Starting Gemini API Proxy on port %s", PORT)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
