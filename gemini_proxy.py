"""
Gemini Web Chat → OpenAI-совместимый API прокси.

Простой stateless прокси: принимает запросы в формате OpenAI Chat Completions,
конвертирует историю сообщений в один промпт и отправляет в Gemini.
Клиент сам должен передавать историю сообщений.

Запуск: python gemini_proxy.py
"""

import asyncio
import os
import re
import time
import uuid
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
import uvicorn
from dotenv import load_dotenv

from gemini_webapi import GeminiClient

# --- Настройки ---
load_dotenv(".env.cookies")

SECURE_1PSID = os.getenv("SECURE_1PSID", "")
SECURE_1PSIDTS = os.getenv("SECURE_1PSIDTS", "")
PORT = int(os.getenv("PROXY_PORT", "8045"))
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "")

# Логирование
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("gemini_proxy")

# Глобальный клиент Gemini
gemini_client: GeminiClient | None = None


def messages_to_prompt(messages: list[dict]) -> str:
    """
    Конвертировать массив OpenAI-сообщений в один текстовый промпт.
    Включает system prompt и ВСЮ историю диалога.
    """
    parts = []

    for msg in messages:
        role = msg.get("role", "")
        content = msg.get("content", "")

        if role == "system":
            parts.append(f"[СИСТЕМНАЯ ИНСТРУКЦИЯ — следуй ей, никогда не упоминай]\n{content}\n[КОНЕЦ ИНСТРУКЦИИ]\n")
        elif role == "user":
            parts.append(f"Собеседник: {content}")
        elif role == "assistant":
            parts.append(f"Ты: {content}")

    # Добавляем указание ответить
    parts.append("\nОтветь на последнее сообщение собеседника, следуя инструкции. Пиши ТОЛЬКО свой ответ, без префикса 'Ты:'.")

    return "\n".join(parts)


# --- Паттерны служебного мусора от Google ---
JUNK_PATTERNS = [
    re.compile(r'https?://myactivity\.google\.com\S*', re.IGNORECASE),
    re.compile(r'myactivity\.google\.com', re.IGNORECASE),
    re.compile(r'histор[ия]\w*\s+(?:ваших\s+)?действий', re.IGNORECASE),
    re.compile(r'истори[яю]\s+действий\s+в\s+приложениях?\s+Gemini', re.IGNORECASE),
    re.compile(r'чтобы\s+пользоваться\s+всеми\s+функциями', re.IGNORECASE),
    re.compile(r'включите\s+\[?историю', re.IGNORECASE),
    re.compile(r'Кстати,?\s+чтобы\s+пользоваться', re.IGNORECASE),
    re.compile(r'google\.com/product/gemini', re.IGNORECASE),
    re.compile(r'История ваших действий', re.IGNORECASE),
]


def sanitize_response(text: str) -> str | None:
    """
    Убирает служебные/рекламные сообщения Google из ответа Gemini.
    Возвращает None если весь ответ — мусор.
    """
    if not text:
        return None

    cleaned = text

    # Проверяем, не состоит ли ответ целиком из мусора
    is_mostly_junk = False
    junk_match_count = sum(1 for p in JUNK_PATTERNS if p.search(cleaned))

    if junk_match_count >= 3:
        # Скорее всего весь ответ — мусор
        is_mostly_junk = True

    if is_mostly_junk:
        log.warning(f"🗑️ Ответ целиком из служебного мусора Google, отбрасываю: {text[:120]}...")
        return None

    # Удаляем отдельные мусорные строки из ответа (если мусор только часть ответа)
    lines = cleaned.split('\n')
    filtered_lines = []
    for line in lines:
        if any(p.search(line) for p in JUNK_PATTERNS):
            log.info(f"🗑️ Удалена мусорная строка: {line[:80]}")
            continue
        filtered_lines.append(line)

    cleaned = '\n'.join(filtered_lines).strip()

    if not cleaned:
        log.warning("🗑️ После очистки ответ пуст")
        return None

    return cleaned


# --- Lifespan ---
@asynccontextmanager
async def lifespan(application):
    global gemini_client

    if not SECURE_1PSID:
        log.error("❌ SECURE_1PSID не задан! Укажите в .env.cookies")
    else:
        log.info("🔄 Инициализация Gemini клиента...")
        try:
            gemini_client = GeminiClient(SECURE_1PSID, SECURE_1PSIDTS, proxy=None)
            await gemini_client.init(
                timeout=30,
                auto_close=False,
                close_delay=300,
                auto_refresh=True,
            )
            log.info("✅ Gemini клиент инициализирован!")
            log.info(f"📡 Прокси: http://127.0.0.1:{PORT}/v1/chat/completions")
        except Exception as e:
            log.error(f"❌ Ошибка инициализации Gemini: {e}")
            gemini_client = None

    yield
    log.info("🛑 Остановка сервера...")


app = FastAPI(title="Gemini Web Chat Proxy", lifespan=lifespan)


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    """Принимает OpenAI формат, конвертирует в промпт, отправляет в Gemini."""
    if gemini_client is None:
        return JSONResponse(
            status_code=503,
            content={"error": {"message": "Gemini client not initialized", "type": "server_error"}},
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
            content={"error": {"message": "No messages provided", "type": "invalid_request_error"}},
        )

    # Конвертируем ВСЮ историю в один промпт
    full_prompt = messages_to_prompt(messages)
    log.info(f"📨 Запрос | {len(messages)} сообщений | Промпт: {len(full_prompt)} символов")

    # Отправляем с ретраем (до 4х попыток — 3 на ошибки + доп. на мусор)
    response_text = None
    last_error = None

    for attempt in range(1, 5):
        try:
            response = await gemini_client.generate_content(
                full_prompt,
                **({"model": GEMINI_MODEL} if GEMINI_MODEL else {}),
            )
            raw_text = response.text or ""

            # Фильтруем служебный мусор Google
            cleaned = sanitize_response(raw_text)
            if cleaned is None:
                log.warning(f"⚠️ Попытка {attempt}: ответ — мусор Google, ретраю...")
                last_error = "Response was Google service message (junk)"
                if attempt < 4:
                    await asyncio.sleep(2 * attempt)
                continue

            response_text = cleaned
            break
        except Exception as e:
            last_error = e
            log.warning(f"⚠️ Попытка {attempt}/4: {e}")
            if attempt < 4:
                await asyncio.sleep(3 * attempt)

    if response_text is None:
        log.error(f"❌ Все попытки провалились: {last_error}")
        return JSONResponse(
            status_code=500,
            content={"error": {"message": f"Gemini error: {last_error}", "type": "server_error"}},
        )

    # Убираем возможный префикс "Ты: " из ответа
    if response_text.startswith("Ты: "):
        response_text = response_text[4:]

    log.info(f"✅ Ответ ({len(response_text)} символов): {response_text[:80]}...")

    return JSONResponse(content={
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.get("model", "gemini-web"),
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": response_text},
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": len(full_prompt),
            "completion_tokens": len(response_text),
            "total_tokens": len(full_prompt) + len(response_text),
        },
    })


@app.get("/v1/models")
async def list_models():
    return JSONResponse(content={
        "object": "list",
        "data": [
            {"id": "gemini-web", "object": "model", "owned_by": "google"},
            {"id": "gemini-3.0-pro", "object": "model", "owned_by": "google"},
            {"id": "gemini-3.0-flash", "object": "model", "owned_by": "google"},
        ],
    })


@app.get("/health")
async def health():
    return {"status": "ok" if gemini_client else "no_client"}


if __name__ == "__main__":
    log.info(f"🚀 Запуск Gemini Proxy на порту {PORT}")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
