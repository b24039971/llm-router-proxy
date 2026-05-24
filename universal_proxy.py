"""
Universal AI Proxy — OpenAI-совместимый прокси с пулом провайдеров и ключей.

Схема: Provider → Model → N ключей
- Round-robin ротация ключей внутри провайдера
- Cooldown ключа при 429 (rate limit)
- Fallback на другого провайдера если все ключи одного лежат
- Все провайдеры используют OpenAI-совместимый /v1/chat/completions

Запуск: python universal_proxy.py
Конфиг: .env.universal
"""

import asyncio
import os
import re
import time
import uuid
import logging
from typing import Any, Optional
from dataclasses import dataclass, field

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
import uvicorn
from dotenv import load_dotenv

# --- Конфиг ---
load_dotenv(".env.universal")

PORT = int(os.getenv("PROXY_PORT", "8050"))
COOLDOWN_SEC = int(os.getenv("COOLDOWN_SEC", "65"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "5"))
ENABLE_FALLBACK = os.getenv("ENABLE_FALLBACK", "true").lower() == "true"
DEFAULT_PROVIDER = os.getenv("DEFAULT_PROVIDER", "groq")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("universal_proxy")

# --- Thinking-токены ---
THINKING_PATTERNS = [
    re.compile(r'<think>.*?</think>', re.DOTALL),
    re.compile(r'<thinking>.*?</thinking>', re.DOTALL),
    re.compile(r'<details>[\s\S]*?</details>', re.DOTALL),
]


def sanitize_response(text: str) -> str | None:
    if not text:
        return None
    cleaned = text
    for pattern in THINKING_PATTERNS:
        match = pattern.search(cleaned)
        if match:
            log.info(f"🧠 Stripped thinking tokens ({len(match.group())} chars)")
            cleaned = pattern.sub('', cleaned)
    cleaned = cleaned.strip()
    return cleaned or None


# ===========================================================================
# KeyPool — пул ключей для одного провайдера
# ===========================================================================

class KeyPool:
    def __init__(self, provider_name: str, keys: list[str], cooldown_sec: int = 65):
        self.provider = provider_name
        self._keys = list(keys)
        self._cooldown_sec = cooldown_sec
        self._cooldown_until: dict[str, float] = {}
        self._usage_count: dict[str, int] = {k: 0 for k in keys}
        self._lock = asyncio.Lock()
        self._index = 0

    async def acquire(self) -> Optional[str]:
        async with self._lock:
            now = time.time()
            n = len(self._keys)
            for _ in range(n):
                key = self._keys[self._index % n]
                self._index += 1
                if now >= self._cooldown_until.get(key, 0):
                    self._usage_count[key] = self._usage_count.get(key, 0) + 1
                    return key
            return None

    async def mark_rate_limited(self, key: str):
        async with self._lock:
            self._cooldown_until[key] = time.time() + self._cooldown_sec
            avail = sum(1 for k in self._keys if time.time() >= self._cooldown_until.get(k, 0))
            log.warning(
                f"⏳ [{self.provider}] Key {key[:8]}…{key[-4:]} → cooldown {self._cooldown_sec}s "
                f"(available: {avail}/{len(self._keys)})"
            )

    def available_count(self) -> int:
        now = time.time()
        return sum(1 for k in self._keys if now >= self._cooldown_until.get(k, 0))

    def stats(self) -> dict:
        now = time.time()
        avail = sum(1 for k in self._keys if now >= self._cooldown_until.get(k, 0))
        return {
            "total": len(self._keys),
            "available": avail,
            "on_cooldown": len(self._keys) - avail,
        }

    def detailed_keys(self) -> list[dict]:
        now = time.time()
        result = []
        for key in self._keys:
            cd_end = self._cooldown_until.get(key, 0)
            result.append({
                "key": f"{key[:8]}…{key[-4:]}",
                "status": "available" if now >= cd_end else "cooldown",
                "cooldown_remaining": max(0, round(cd_end - now)),
                "requests_served": self._usage_count.get(key, 0),
            })
        return result


# ===========================================================================
# Provider — описание провайдера
# ===========================================================================

@dataclass
class Provider:
    name: str
    base_url: str            # OpenAI-compatible base URL
    models: list[str]        # список поддерживаемых моделей
    default_model: str       # модель по умолчанию
    api_keys: list[str] = field(default_factory=list)
    cooldown_sec: int = 65
    extra_headers: dict = field(default_factory=dict)   # доп. заголовки
    adapter: str = "default"
    key_pool: Optional[KeyPool] = field(default=None, init=False)

    def init_pool(self):
        if self.api_keys:
            self.key_pool = KeyPool(self.name, self.api_keys, self.cooldown_sec)

    @property
    def active(self) -> bool:
        return bool(self.base_url) and bool(self.api_keys) and self.key_pool is not None


# ===========================================================================
# Реестр провайдеров — все известные провайдеры
# ===========================================================================

def _keys(env_var: str) -> list[str]:
    """Читает ключи из env переменной (через запятую)."""
    raw = os.getenv(env_var, "")
    return [k.strip() for k in raw.split(",") if k.strip()]


def _cloudflare_base_url() -> str:
    explicit = os.getenv("CLOUDFLARE_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")

    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    if account_id:
        return f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"

    return ""


def build_cloudflare_providers(cd: int) -> list[Provider]:
    urls = [u.strip().rstrip("/") for u in os.getenv("CLOUDFLARE_BASE_URLS", "").split(",") if u.strip()]
    keys = _keys("CLOUDFLARE_KEYS")

    if urls:
        providers: list[Provider] = []
        if len(urls) == 1:
            providers.append(
                Provider(
                    name="cloudflare",
                    base_url=urls[0],
                    models=[
                        "workers-ai/@cf/openai/gpt-oss-120b",
                        "workers-ai/@cf/openai/gpt-oss-20b",
                        "@cf/openai/gpt-oss-120b",
                        "@cf/openai/gpt-oss-20b",
                    ],
                    default_model="workers-ai/@cf/openai/gpt-oss-120b",
                    api_keys=keys,
                    cooldown_sec=cd,
                    adapter="default",
                )
            )
            return providers

        pair_count = min(len(urls), len(keys))
        for idx in range(pair_count):
            providers.append(
                Provider(
                    name=f"cloudflare-{idx + 1}",
                    base_url=urls[idx],
                    models=[
                        "workers-ai/@cf/openai/gpt-oss-120b",
                        "workers-ai/@cf/openai/gpt-oss-20b",
                        "@cf/openai/gpt-oss-120b",
                        "@cf/openai/gpt-oss-20b",
                    ],
                    default_model="workers-ai/@cf/openai/gpt-oss-120b",
                    api_keys=[keys[idx]],
                    cooldown_sec=cd,
                    adapter="default",
                )
            )

        if not providers and urls:
            log.warning("Cloudflare base URLs configured, but no matching CLOUDFLARE_KEYS found")
        elif len(urls) != len(keys):
            log.warning(
                "Cloudflare config mismatch: CLOUDFLARE_BASE_URLS=%s, CLOUDFLARE_KEYS=%s; using first %s pair(s)",
                len(urls),
                len(keys),
                pair_count,
            )
        return providers

    legacy_provider = Provider(
        name="cloudflare",
        base_url=_cloudflare_base_url(),
        models=[
            "workers-ai/@cf/openai/gpt-oss-120b",
            "workers-ai/@cf/openai/gpt-oss-20b",
            "@cf/openai/gpt-oss-120b",
            "@cf/openai/gpt-oss-20b",
        ],
        default_model="workers-ai/@cf/openai/gpt-oss-120b",
        api_keys=keys,
        cooldown_sec=cd,
        adapter="default",
    )
    return [legacy_provider]


def build_providers() -> list[Provider]:
    """Создаёт список всех поддерживаемых провайдеров."""
    cd = COOLDOWN_SEC

    providers = [
        # ---- Groq ----
        Provider(
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            models=[
                "llama-3.3-70b-versatile",
                "llama-3.2-1b-preview",
                "llama-3.2-3b-preview",
                "gemma2-9b-it",
                "qwen-qwq-32b",
            ],
            default_model="llama-3.3-70b-versatile",
            api_keys=_keys("GROQ_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- Google AI Studio (Gemini) ----
        Provider(
            name="google",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            models=[
                "gemini-2.0-flash",
                "gemini-2.0-flash-lite",
                "gemini-2.5-pro-preview-05-06",
                "gemini-2.5-flash-preview-04-17",
                "gemini-1.5-flash",
                "gemini-1.5-pro",
            ],
            default_model="gemini-2.0-flash",
            api_keys=_keys("GOOGLE_KEYS"),
            cooldown_sec=cd,
            adapter="google",
        ),

        # ---- DeepSeek ----
        Provider(
            name="deepseek",
            base_url="https://api.deepseek.com/v1",
            models=[
                "deepseek-chat",
                "deepseek-reasoner",
            ],
            default_model="deepseek-chat",
            api_keys=_keys("DEEPSEEK_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- Mistral ----
        Provider(
            name="mistral",
            base_url="https://api.mistral.ai/v1",
            models=[
                "mistral-small-latest",
                "mistral-medium-latest",
                "codestral-latest",
                "open-mistral-nemo",
                "open-mixtral-8x22b",
            ],
            default_model="mistral-small-latest",
            api_keys=_keys("MISTRAL_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- Cohere ----
        Provider(
            name="cohere",
            base_url="https://api.cohere.com/v2",
            models=[
                "command-r-plus",
                "command-r",
                "command-light",
            ],
            default_model="command-r-plus",
            api_keys=_keys("COHERE_KEYS"),
            cooldown_sec=cd,
            adapter="cohere",
        ),

        # ---- OpenRouter ----
        Provider(
            name="openrouter",
            base_url="https://openrouter.ai/api/v1",
            models=[
                "meta-llama/llama-3.3-70b-instruct:free",
                "google/gemma-2-9b-it:free",
                "qwen/qwen-2.5-72b-instruct:free",
                "deepseek/deepseek-r1:free",
            ],
            default_model="meta-llama/llama-3.3-70b-instruct:free",
            api_keys=_keys("OPENROUTER_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- HuggingFace Inference API ----
        Provider(
            name="huggingface",
            base_url="https://router.huggingface.co/v1",
            models=[
                "meta-llama/Llama-3.3-70B-Instruct",
                "Qwen/Qwen2.5-72B-Instruct",
            ],
            default_model="meta-llama/Llama-3.3-70B-Instruct",
            api_keys=_keys("HUGGINGFACE_KEYS"),
            cooldown_sec=cd,
            adapter="huggingface",
        ),

        # ---- Cerebras ----
        Provider(
            name="cerebras",
            base_url="https://api.cerebras.ai/v1",
            models=[
                "gpt-oss-120b",
            ],
            default_model="gpt-oss-120b",
            api_keys=_keys("CEREBRAS_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- SambaNova ----
        Provider(
            name="sambanova",
            base_url="https://api.sambanova.ai/v1",
            models=[
                "Meta-Llama-3.1-70B-Instruct",
                "Meta-Llama-3.3-70B-Instruct",
                "DeepSeek-R1",
                "Meta-Llama-3.1-405B-Instruct",
            ],
            default_model="Meta-Llama-3.3-70B-Instruct",
            api_keys=_keys("SAMBANOVA_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- GLM (Z.AI) ----
        Provider(
            name="glm",
            base_url="https://api.z.ai/api/paas/v4",
            models=[
                "glm-4.7-flash",
                "glm-4.5-flash",
                "glm-4.6v-flash",
            ],
            default_model="glm-4.7-flash",
            api_keys=_keys("GLM_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- Qwen (aikit.club) ----
        Provider(
            name="qwen",
            base_url=os.getenv("QWEN_BASE_URL", "https://qwen.aikit.club/v1"),
            models=[
                "qwen3-max",
            ],
            default_model="qwen3-max",
            api_keys=_keys("QWEN_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- Together AI ----
        Provider(
            name="together",
            base_url="https://api.together.xyz/v1",
            models=[
                "meta-llama/Llama-3.3-70B-Instruct-Turbo",
                "Qwen/Qwen2.5-72B-Instruct-Turbo",
            ],
            default_model="meta-llama/Llama-3.3-70B-Instruct-Turbo",
            api_keys=_keys("TOGETHER_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),

        # ---- Fireworks AI ----
        Provider(
            name="fireworks",
            base_url="https://api.fireworks.ai/inference/v1",
            models=[
                "accounts/fireworks/models/llama-v3p3-70b-instruct",
            ],
            default_model="accounts/fireworks/models/llama-v3p3-70b-instruct",
            api_keys=_keys("FIREWORKS_KEYS"),
            cooldown_sec=cd,
            adapter="default",
        ),
    ]

    providers.extend(build_cloudflare_providers(cd))

    # Инициализируем пулы ключей
    for p in providers:
        p.init_pool()

    return providers


# ===========================================================================
# Universal Proxy Engine
# ===========================================================================

class ProxyEngine:
    def __init__(self, providers: list[Provider]):
        self.providers = {p.name: p for p in providers}
        # model → provider names mapping
        self._model_map: dict[str, list[str]] = {}
        self._model_index: dict[str, int] = {}
        for p in providers:
            for m in p.models:
                self._model_map.setdefault(m, []).append(p.name)

        active = [p for p in providers if p.active]
        inactive = [p for p in providers if not p.active]
        log.info(f"✅ Active providers ({len(active)}): {', '.join(p.name for p in active)}")
        if inactive:
            log.info(f"⬚ Inactive (no keys): {', '.join(p.name for p in inactive)}")

        for p in active:
            log.info(f"   🔑 {p.name}: {len(p.api_keys)} keys, {len(p.models)} models, default={p.default_model}")

    def resolve_provider(self, model: str) -> Optional[Provider]:
        """По имени модели находит активного провайдера."""
        pnames = self._model_map.get(model, [])
        if pnames:
            start = self._model_index.get(model, 0)
            n = len(pnames)
            for offset in range(n):
                pname = pnames[(start + offset) % n]
                p = self.providers[pname]
                if p.active:
                    self._model_index[model] = (start + offset + 1) % n
                    return p
        return None

    def get_default_provider(self) -> Optional[Provider]:
        """Возвращает дефолтного провайдера."""
        p = self.providers.get(DEFAULT_PROVIDER)
        if p and p.active:
            return p
        # Если дефолтный не активен — берём первого активного
        for p in self.providers.values():
            if p.active:
                return p
        return None

    def get_fallback_providers(self, exclude: str) -> list[Provider]:
        """Возвращает список активных провайдеров для fallback (кроме exclude)."""
        return [p for p in self.providers.values() if p.active and p.name != exclude]

    def all_models(self) -> list[dict]:
        """Список всех моделей от всех активных провайдеров."""
        result = []
        for p in self.providers.values():
            if p.active:
                for m in p.models:
                    result.append({
                        "id": m,
                        "object": "model",
                        "owned_by": p.name,
                    })
        return result

    def all_stats(self) -> dict:
        """Статистика по всем провайдерам."""
        result = {}
        for p in self.providers.values():
            if p.active:
                result[p.name] = {
                    "keys": p.key_pool.stats(),
                    "models": p.models,
                    "default_model": p.default_model,
                }
        return result


class ProviderAdapter:
    def build_payload(
        self,
        provider: Provider,
        messages: list[dict],
        model: str,
        temperature: float | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        return payload

    def parse_response(self, provider: Provider, data: dict[str, Any]) -> tuple[str, dict]:
        choices = data.get("choices", [])
        if choices:
            first = choices[0]
            message = first.get("message", {})
            content = message.get("content")

            if isinstance(content, str):
                return content, self.extract_usage(data)

            if isinstance(content, list):
                parts: list[str] = []
                for item in content:
                    if isinstance(item, dict):
                        text = item.get("text")
                        if text:
                            parts.append(str(text))
                if parts:
                    return "\n".join(parts), self.extract_usage(data)

            text = first.get("text")
            if isinstance(text, str):
                return text, self.extract_usage(data)

        raise ValueError(f"No supported response content in response from {provider.name}")

    def extract_usage(self, data: dict[str, Any]) -> dict[str, int]:
        usage = data.get("usage", {})
        return {
            "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
            "total_tokens": int(usage.get("total_tokens", 0) or 0),
        }

    def extract_error(self, provider: Provider, response: httpx.Response) -> str:
        try:
            data = response.json()
        except Exception:
            return response.text[:300]

        error = data.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error)[:300]
        if isinstance(error, str):
            return error[:300]
        if "message" in data:
            return str(data["message"])[:300]
        return str(data)[:300]


class CohereAdapter(ProviderAdapter):
    def parse_response(self, provider: Provider, data: dict[str, Any]) -> tuple[str, dict]:
        message = data.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, list):
                parts: list[str] = []
                for item in content:
                    if isinstance(item, dict):
                        text = item.get("text")
                        if text:
                            parts.append(str(text))
                if parts:
                    return "\n".join(parts), self.extract_usage(data)
        return super().parse_response(provider, data)


class HuggingFaceAdapter(ProviderAdapter):
    def parse_response(self, provider: Provider, data: dict[str, Any]) -> tuple[str, dict]:
        generated = data.get("generated_text")
        if isinstance(generated, str) and generated.strip():
            return generated, self.extract_usage(data)
        return super().parse_response(provider, data)


class GoogleAdapter(ProviderAdapter):
    def parse_response(self, provider: Provider, data: dict[str, Any]) -> tuple[str, dict]:
        try:
            return super().parse_response(provider, data)
        except ValueError:
            candidates = data.get("candidates", [])
            if candidates:
                content = candidates[0].get("content", {})
                parts = content.get("parts", [])
                texts = [str(part.get("text")) for part in parts if isinstance(part, dict) and part.get("text")]
                if texts:
                    return "\n".join(texts), self.extract_usage(data)
            raise


ADAPTERS: dict[str, ProviderAdapter] = {
    "default": ProviderAdapter(),
    "cohere": CohereAdapter(),
    "huggingface": HuggingFaceAdapter(),
    "google": GoogleAdapter(),
}


def get_adapter(provider: Provider) -> ProviderAdapter:
    return ADAPTERS.get(provider.adapter, ADAPTERS["default"])


# ===========================================================================
# Глобальные объекты
# ===========================================================================

engine: Optional[ProxyEngine] = None
http_client: Optional[httpx.AsyncClient] = None


@asynccontextmanager
async def lifespan(application: FastAPI):
    global engine, http_client

    providers = build_providers()
    engine = ProxyEngine(providers)

    http_client = httpx.AsyncClient(
        http2=True,
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        timeout=90.0,
    )

    active_count = sum(1 for p in providers if p.active)
    total_keys = sum(len(p.api_keys) for p in providers if p.active)
    log.info(f"📡 Universal Proxy: http://127.0.0.1:{PORT}/v1/chat/completions")
    log.info(f"🔧 {active_count} providers, {total_keys} total keys, fallback={'ON' if ENABLE_FALLBACK else 'OFF'}")

    yield

    if http_client:
        await http_client.aclose()
    log.info("🛑 Server stopped")


app = FastAPI(title="Universal AI Proxy", lifespan=lifespan)


# ===========================================================================
# Вызов API провайдера
# ===========================================================================

async def call_provider(
    client: httpx.AsyncClient,
    provider: Provider,
    api_key: str,
    messages: list[dict],
    model: str,
    temperature: float | None = None,
) -> tuple[str, dict]:
    """
    Отправляет запрос в API провайдера.
    Возвращает (response_text, usage_dict).
    Бросает httpx.HTTPStatusError при ошибке.
    """
    url = f"{provider.base_url}/chat/completions"
    adapter = get_adapter(provider)
    payload = adapter.build_payload(provider, messages, model, temperature)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    # Доп. заголовки провайдера
    headers.update(provider.extra_headers)

    resp = await client.post(url, headers=headers, json=payload)
    resp.raise_for_status()

    data = resp.json()
    return adapter.parse_response(provider, data)


# ===========================================================================
# Попытка выполнить запрос через конкретного провайдера со всеми его ключами
# ===========================================================================

async def try_provider(
    provider: Provider,
    messages: list[dict],
    model: str,
    temperature: float | None,
    session_id: str,
) -> tuple[Optional[str], Optional[dict], str, int]:
    """
    Пробует отправить запрос через провайдера, перебирая ключи.
    Возвращает (text, usage, error_msg).
    text=None если все попытки провалились.
    """
    pool = provider.key_pool
    if not pool:
        return None, None, "No key pool", 503

    attempts = min(MAX_RETRIES, len(provider.api_keys))
    last_error = ""
    last_status = 502

    for attempt in range(1, attempts + 1):
        api_key = await pool.acquire()
        if api_key is None:
            last_error = f"All {len(provider.api_keys)} keys on cooldown"
            log.warning(f"🚫 [{session_id}] {provider.name}: {last_error}")
            last_status = 429
            break

        try:
            raw_text, usage = await call_provider(
                http_client, provider, api_key, messages, model, temperature
            )

            # Sanitize thinking tokens
            text = sanitize_response(raw_text)
            if text is None:
                log.warning(f"⚠️ [{session_id}] {provider.name}: empty after sanitization, retry {attempt}")
                last_error = "Empty after sanitization"
                if attempt < attempts:
                    await asyncio.sleep(1)
                continue

            log.info(
                f"✅ [{session_id}] {provider.name}/{model} | "
                f"key {api_key[:8]}… | {len(text)} chars | attempt {attempt}"
            )
            log.info(
                f"MODEL_SERVED session={session_id} provider={provider.name} model={model} attempt={attempt}"
            )
            return text, usage, "", 200

        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            adapter = get_adapter(provider)
            if status == 429:
                await pool.mark_rate_limited(api_key)
                last_error = f"429 rate limited"
                last_status = 429
                continue  # сразу следующий ключ
            elif status == 400:
                body = adapter.extract_error(provider, e.response)
                log.error(f"❌ [{session_id}] {provider.name}: 400 Bad Request: {body}")
                last_error = f"400: {body}"
                last_status = 400
                break  # бессмысленно ретраить
            else:
                body = adapter.extract_error(provider, e.response)
                log.warning(f"⚠️ [{session_id}] {provider.name}: HTTP {status} attempt {attempt}")
                last_error = f"HTTP {status}: {body}"
                last_status = status
                if attempt < attempts:
                    await asyncio.sleep(2 * attempt)

        except Exception as e:
            log.warning(f"⚠️ [{session_id}] {provider.name}: {type(e).__name__}: {e}")
            last_error = str(e)
            last_status = 502
            if attempt < attempts:
                await asyncio.sleep(2 * attempt)

    return None, None, last_error, last_status


# ===========================================================================
# POST /v1/chat/completions
# ===========================================================================

@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    if engine is None or http_client is None:
        return JSONResponse(status_code=503, content={"error": {"message": "Not initialized", "type": "server_error"}})

    session_id = request.headers.get("X-Session-ID", "anon")

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": {"message": "Invalid JSON", "type": "invalid_request_error"}})

    messages = body.get("messages", [])
    if not messages:
        return JSONResponse(status_code=400, content={"error": {"message": "No messages", "type": "invalid_request_error"}})

    requested_model = body.get("model", "")
    temperature = body.get("temperature")
    allow_fallback = request.headers.get("X-Allow-Fallback", "").lower() == "true"

    # 1. Находим провайдера по модели
    provider = engine.resolve_provider(requested_model)
    model = requested_model

    # 2. Если модель не найдена — fallback на дефолтного провайдера
    if not provider:
        provider = engine.get_default_provider()
        if not provider:
            return JSONResponse(status_code=503, content={"error": {"message": "No active providers", "type": "server_error"}})
        model = provider.default_model
        if requested_model:
            log.warning(f"⚠️ [{session_id}] Unknown model '{requested_model}' → fallback to {provider.name}/{model}")
        else:
            log.info(f"📎 [{session_id}] No model provided → {provider.name}/{model}")

    log.info(f"📨 [{session_id}] {provider.name}/{model} | {len(messages)} msgs")

    # 3. Пробуем основного провайдера
    log.info(
        f"MODEL_SELECTED session={session_id} provider={provider.name} model={model} messages={len(messages)}"
    )
    text, usage, error, error_status = await try_provider(provider, messages, model, temperature, session_id)
    served_provider = provider
    served_model = model
    fallback_used = False

    # 4. Fallback на другие провайдеры
    if text is None and ENABLE_FALLBACK and allow_fallback:
        fallbacks = engine.get_fallback_providers(provider.name)
        for fb in fallbacks:
            if fb.key_pool and fb.key_pool.available_count() > 0:
                fb_model = fb.default_model
                log.warning(f"🔄 [{session_id}] Fallback: {provider.name}/{model} → {fb.name}/{fb_model}")
                log.info(
                    f"MODEL_SELECTED session={session_id} provider={fb.name} model={fb_model} messages={len(messages)} fallback_from={provider.name}/{model}"
                )
                text, usage, error, error_status = await try_provider(fb, messages, fb_model, temperature, session_id)
                if text is not None:
                    served_model = fb_model
                    served_provider = fb
                    fallback_used = True
                    break

    # 5. Всё провалилось
    if text is None:
        log.error(f"❌ [{session_id}] All providers failed: {error}")
        return JSONResponse(
            status_code=error_status,
            content={
                "error": {
                    "message": f"Provider failed: {error}",
                    "type": "rate_limit_error" if error_status == 429 else "server_error",
                },
                "requested_model": requested_model or model,
                "served_model": None,
                "provider": provider.name,
                "fallback_allowed": allow_fallback,
                "fallback_used": False,
            },
        )

    # 6. Ответ в OpenAI формате
    return JSONResponse(content={
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": served_model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }],
        "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "provider": served_provider.name,
        "requested_model": requested_model or model,
        "served_model": served_model,
        "fallback_allowed": allow_fallback,
        "fallback_used": fallback_used,
    })


# ===========================================================================
# GET /v1/models
# ===========================================================================

@app.get("/v1/models")
async def list_models():
    if engine is None:
        return JSONResponse(status_code=503, content={"error": "Not initialized"})
    return JSONResponse(content={"object": "list", "data": engine.all_models()})


# ===========================================================================
# GET /health
# ===========================================================================

@app.get("/health")
async def health():
    if engine is None:
        return {"status": "not_initialized"}
    stats = engine.all_stats()
    total_avail = sum(s["keys"]["available"] for s in stats.values())
    return {
        "status": "ok" if total_avail > 0 else "all_rate_limited",
        "total_available_keys": total_avail,
        "fallback": ENABLE_FALLBACK,
        "providers": stats,
    }


# ===========================================================================
# GET /keys/status
# ===========================================================================

@app.get("/keys/status")
async def keys_status():
    if engine is None:
        return {"error": "not initialized"}
    result = {}
    for name, p in engine.providers.items():
        if p.active:
            result[name] = p.key_pool.detailed_keys()
    return {"providers": result}


# ===========================================================================
# main
# ===========================================================================

if __name__ == "__main__":
    log.info(f"🚀 Universal AI Proxy starting on port {PORT}")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
