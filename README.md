# 🔀 Multi-Agent AI Router Proxy (LLM-Gateway)

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white" />
  <img src="https://img.shields.io/badge/FastAPI-Framework-009688?style=for-the-badge&logo=fastapi&logoColor=white" />
  <img src="https://img.shields.io/badge/DeepSeek--R1-Hype-007A33?style=for-the-badge&logo=deepseek&logoColor=white" />
  <img src="https://img.shields.io/badge/Google--Gemini-API-4285F4?style=for-the-badge&logo=googlegemini&logoColor=white" />
</p>

[English](#english) | [Русский](#русский)

---

## English

### 🚀 Why do you need this?
If you are running advanced AI Agents like **Open Claw**, **Hermes**, or automated chat/comment bots (e.g., **Neurocomment**, **Admin bots**), you face three critical issues:
1. **API Costs**: Commercial APIs (OpenAI, Anthropic) eat up your budget fast when running agents.
2. **Free-Tier Limits**: Free API keys (like Google Gemini API) have strict Rate Limits (e.g., 15 RPM).
3. **DeepSeek-R1 Thinking Bloat**: DeepSeek-R1 outputting `<think>...</think>` tokens breaks standard bot UIs and blows up context windows in downstream tasks.

**LLM-Router solves all of this.** It is a stateless, production-ready gateway that routes, balances, and optimizes your LLM traffic.

```mermaid
graph TD
    A[Open Claw / Hermes / Bots / Cursor] -->|OpenAI SDK /v1| B(Multi-Agent AI Router)
    B -->|1. DeepSeek R1 Hype| C[Strip <think> tokens on the fly]
    B -->|2. Key Pool Rotation| D[Round-Robin Google/Groq Free Keys]
    B -->|3. Smart Cooldown| E[Put 429 keys on 65s cooldown]
    B -->|4. Gemini Cookie Hack| F[Free Gemini Web session via Cookies]
    B -->|5. Failover Fallback| G[Auto-route to backup provider if primary fails]
```

---

### 🔥 Core Features

* **🤖 DeepSeek-R1 Thinking Token Stripper**
  * Automatically intercepts responses, extracts, and strips out `<think>`, `<thinking>`, and `<details>` blocks in real-time.
  * Your bots get a clean, direct answer, avoiding token bloat and UI breakage.
* **🍪 Free Gemini Web UI Session Hack (`gemini_proxy.py`)**
  * Automates Gemini Web Chat via browser session cookies (`SECURE_1PSID`, `SECURE_1PSIDTS`).
  * Use the power of Gemini without paid API keys and rate limits.
* **🔑 API Key Pooling & Round-Robin (`gemini_api_proxy.py`)**
  * Pool multiple free API keys. The proxy rotates them per request.
  * If a key gets a `429 (Rate Limit)` error, it goes on a 65-second cooldown while the proxy continues using the others.
* **🛡️ Provider Failover & Fallback (`universal_proxy.py`)**
  * Configure multiple providers (Groq, Google, Mistral, cloudflare, SambaNova, Cerebras).
  * If a provider drops or runs out of limits, the router silently shifts the request to the next best provider. Your agents run 24/7 without interruption.

---

### 🔌 Hype Integration Guide

#### 1. Open Claw Setup
Open Claw is amazing for running Claude models, but it gets expensive. Route it through our proxy using free key pools:
Modify your Open Claw `.env` file:
```ini
OPENAI_API_BASE=http://127.0.0.1:8050/v1
OPENAI_API_KEY=dummy_key_since_proxy_handles_auth
# Use pool models:
OPENAI_MODEL=gemini-2.0-flash
```

#### 2. Hermes / Neurocomment Setup
For automated comment bots and chat administration:
```ini
API_BASE_URL=http://127.0.0.1:8045/v1  # For Gemini Web Cookie Proxy
# OR
API_BASE_URL=http://127.0.0.1:8050/v1  # For Universal API Proxy
API_KEY=any_string
MODEL=deepseek-chat
```

---

## Русский

### 🚀 Зачем тебе это нужно?
Если ты крутишь современных ИИ-агентов вроде **Open Claw**, **Hermes** или пишешь автоматических ботов для комментинга и администрирования чатов (**Нейрокоммент**, **Админ-боты**), ты постоянно сталкиваешься с тремя проблемами:
1. **Космические счета за API**: Запуск циклов агентов на платных API (OpenAI, Anthropic) сжирает баланс за пару часов.
2. **Лимиты бесплатных тарифов**: Бесплатные ключи (например, Google Gemini API) имеют жесткие лимиты на количество запросов в минуту (RPM).
3. **Мусор рассуждений DeepSeek-R1**: Теги рассуждений `<think>...</think>` ломают обычный интерфейс ботов и забивают контекст.

**LLM-Router решает эти проблемы раз и навсегда.** Это отказоустойчивый шлюз, который балансирует, очищает и оптимизирует твой трафик к нейросетям.

```mermaid
graph TD
    A[Open Claw / Hermes / Bots / Cursor] -->|OpenAI SDK /v1| B(Multi-Agent AI Router)
    B -->|1. Фильтрация DeepSeek R1| C[Вырезание тегов <think> на лету]
    B -->|2. Пул ключей| D[Ротация бесплатных ключей Google/Groq]
    B -->|3. Умный Cooldown| E[Отправка ключей с ошибкой 429 на паузу]
    B -->|4. Gemini через куки| F[Запросы в веб-интерфейс Gemini бесплатно]
    B -->|5. Авто-переключение| G[Резервный провайдер при падении основного]
```

---

### 🔥 Топовые хайп-фичи

* **🤖 Очистка мыслей DeepSeek-R1 (Thinking Stripper)**
  * Прокси на лету перехватывает ответ, вырезает блоки рассуждений `<think>`, `<thinking>` и `<details>`.
  * Твои боты получают чистый готовый текст. Больше никаких сломанных интерфейсов и перерасхода токенов!
* **🍪 Безлимитный хак Gemini Web UI (`gemini_proxy.py`)**
  * Прокси работает через сессию браузера под твоими куками (`SECURE_1PSID`, `SECURE_1PSIDTS`).
  * Полный обход ограничений платных API. Лимиты твоего личного аккаунта Gemini прямо в коде!
* **🔑 Ротация и пул бесплатных API-ключей (`gemini_api_proxy.py`)**
  * Собери в кучу пачку бесплатных ключей. Сервер будет по очереди распределять запросы между ними (Round-Robin).
  * Если какой-то ключ поймал `429 (Rate Limit)`, сервер вешает на него кулдаун на 65 секунд и продолжает слать запросы через другие.
* **🛡️ Резервные провайдеры (Failover/Fallback в `universal_proxy.py`)**
  * Настрой пулы для разных провайдеров (**Groq**, **Google**, **Mistral**, **SambaNova**, **Cerebras** и др.).
  * Если один провайдер лег или исчерпал лимиты, прокси автоматически и бесшумно перенаправит запрос на резервный API. Твои агенты будут работать 24/7.

---

### 🔌 Гайд по интеграции в Агентов

#### 1. Настройка в Open Claw
Open Claw идеален для запуска Claude-агентов, но дорог. Подключи его к бесплатному пулу ключей через наш прокси:
В файле `.env` проекта Open Claw укажи:
```ini
OPENAI_API_BASE=http://127.0.0.1:8050/v1
OPENAI_API_KEY=dummy_key_since_proxy_handles_auth
# Модель из пула:
OPENAI_MODEL=gemini-2.0-flash
```

#### 2. Настройка в Hermes / Нейрокомменте
Настройка для автоматических ботов комментинга и чатов:
```ini
API_BASE_URL=http://127.0.0.1:8045/v1  # Если юзаешь Gemini Web Cookie Proxy
# ИЛИ
API_BASE_URL=http://127.0.0.1:8050/v1  # Если юзаешь Universal API Proxy
API_KEY=any_string
MODEL=deepseek-chat
```

---

## 🛠️ Installation & Setup / Установка и Настройка

### 1. Install dependencies / Установите зависимости
```bash
pip install -r requirements.txt
```

### 2. Configure environment / Настройте окружение
* **Gemini Web Proxy**:
  ```bash
  cp .env.cookies.example .env.cookies
  # Fill in your browser cookies / Вставьте куки из браузера
  ```
* **Universal API Proxy**:
  ```bash
  cp .env.universal.example .env.universal
  # Fill in your API keys / Вставьте ваши API-ключи
  ```

### 3. Run the servers / Запустите серверы
Choose the proxy that fits your tasks / Выберите подходящий вариант:

* **Gemini Web Chat Proxy (Port: 8045)**:
  ```bash
  python gemini_proxy.py
  ```
* **Gemini API Key Pool Proxy (Port: 8047)**:
  ```bash
  python gemini_api_proxy.py
  ```
* **Universal Multi-Provider Proxy (Port: 8050)**:
  ```bash
  python universal_proxy.py
  ```

---

## 📄 License / Лицензия
MIT — Do whatever you want / Делайте всё, что хотите.
