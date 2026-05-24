# 🔀 LLM-Router: Free DeepSeek-R1 & Gemini API Gateway

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white" />
  <img src="https://img.shields.io/badge/FastAPI-Framework-009688?style=for-the-badge&logo=fastapi&logoColor=white" />
  <img src="https://img.shields.io/badge/DeepSeek--R1-Hype-007A33?style=for-the-badge&logo=deepseek&logoColor=white" />
  <img src="https://img.shields.io/badge/Google--Gemini-API-4285F4?style=for-the-badge&logo=googlegemini&logoColor=white" />
</p>

[English](#english) | [Русский](#русский)

---

## English

A lightweight, production-ready, and resilient **FastAPI proxy** that exposes an **OpenAI-compatible API** (`/v1/chat/completions`) for any LLM provider. 

Designed specifically for AI Agents, Telegram/Discord/VK bots, administrative panels, and tools like **Cursor**, **Cline**, **Open Claw**, **Hermes**, and custom LLM applications.

### 🌟 Key Hype Features
* **Free Gemini Web UI Automation (`gemini_proxy.py`)**:
  * Bypasses paid API limits by automating the free Gemini Web UI using browser session cookies (`SECURE_1PSID`, `SECURE_1PSIDTS`).
  * Automatically filters out Google's internal/advisory system messages.
* **DeepSeek-R1 Thinking Token Stripper**:
  * Automatically detects and removes thinking tags (`<think>`, `<thinking>`, `<details>`) from models like DeepSeek-R1 on the fly. Keep your chat bot UI clean and save tokens!
* **Gemini API Key Pool with Smart Cooldown (`gemini_api_proxy.py`)**:
  * Rotate multiple free Gemini API keys using Round-Robin.
  * **Intelligent Cooldown**: Temporarily blocks keys hitting `429 (Rate Limit)` and locks dead/invalid keys, keeping the pipeline alive.
* **Universal Multi-Provider Gateway with Failover (`universal_proxy.py`)**:
  * Supports: **Groq**, **DeepSeek**, **Google AI Studio**, **Mistral**, **Cloudflare Workers AI**, **OpenRouter**, **HuggingFace**, **SambaNova**, **Cerebras**, and more.
  * **Automatic Fallback**: If one provider gets rate-limited or goes offline, the proxy instantly reroutes the request to a backup provider. Your bot never crashes!

### 🔌 Integration Example
Just change your bot's base URL and model settings:
* **API Base URL**: `http://127.0.0.1:8050/v1`
* **API Key**: Any dummy string (keys are stored safely inside the proxy)
* **Model**: Choose your model (e.g., `gemini-2.0-flash`, `llama-3.3-70b-versatile`, `deepseek-chat`)

---

## Русский

Легкий, готовый к продакшену и отказоустойчивый **FastAPI прокси-сервер**, предоставляющий **OpenAI-совместимый API** (`/v1/chat/completions`) для любых больших языковых моделей (LLM).

Разработан специально для AI-агентов, ботов в Telegram/Discord/VK, админок и интеграций с **Cursor**, **Cline**, **Open Claw**, **Hermes**, **Нейрокоммент** и другими ИИ-приложениями.

### 🌟 Главные фичи на хайпе
* **Бесплатный Gemini через куки веб-интерфейса (`gemini_proxy.py`)**:
  * Обходит лимиты платных API, отправляя запросы через веб-версию Gemini под вашими куками авторизации (`SECURE_1PSID`, `SECURE_1PSIDTS`).
  * Фильтрует мусорные и рекламные сообщения Google из ответов.
* **Очистка Thinking-токенов DeepSeek-R1**:
  * Автоматически вырезает теги рассуждений (`<think>`, `<thinking>`, `<details>`), которые возвращают модели вроде DeepSeek-R1. Бот получает только чистый ответ, а вы экономите токены на клиенте!
* **Официальный Gemini API с пулом ключей (`gemini_api_proxy.py`)**:
  * Ротация бесплатных ключей по алгоритму Round-Robin.
  * **Умный Cooldown**: временно блокирует ключи при ошибке `429 (Rate Limit)` и отправляет «умершие» ключи на долгую блокировку, продолжая крутить запросы через живые ключи.
* **Универсальный шлюз с автоматическим переключением провайдеров (`universal_proxy.py`)**:
  * Поддерживает: **Groq**, **DeepSeek**, **Google AI Studio**, **Mistral**, **Cloudflare Workers AI**, **OpenRouter**, **HuggingFace**, **SambaNova**, **Cerebras** и др.
  * **Автоматический Fallback**: если у выбранного провайдера закончились лимиты, прокси мгновенно перенаправит запрос на резервного провайдера. Бот не заметит сбоя!

### 🔌 Пример подключения к вашему боту
Просто укажите в настройках бота:
* **API Base URL**: `http://127.0.0.1:8050/v1` *(или порт другого запущенного прокси)*
* **API Key**: Любое значение (ключи хранятся внутри прокси)
* **Model**: Любая поддерживаемая модель (например, `gemini-2.0-flash`, `llama-3.3-70b-versatile`, `deepseek-chat`)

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
