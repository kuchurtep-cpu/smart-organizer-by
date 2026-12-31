/**
 * SmartLife Gateway — лёгкий OpenAI-совместимый прокси до Google Gemini на Cloudflare Workers.
 *
 * Зачем: Google Gemini API блокирует запросы из Беларуси по IP. Этот шлюз живёт на серверах
 * Cloudflare (США/ЕС), подставляет свой GEMINI_API_KEY и прозрачно пересылает запросы.
 * Ключ Google не светится ни клиенту, ни в репозитории — он лежит в секретах воркера.
 *
 * Эндпоинты:
 *   POST /v1/chat/completions  — разбор фраз/чеков (OpenAI-формат, как ждёт openai-библиотека)
 *   GET  /v1/models            — список моделей
 *
 * Защита: каждый запрос должен нести заголовок  Authorization: Bearer <GATEWAY_TOKEN>.
 * GATEWAY_TOKEN задаётся в секретах воркера (Settings → Variables), в коде его нет.
 */

const GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai";

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Authorization, Content-Type",
};

function json(body, status) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...CORS_HEADERS },
  });
}

export default {
  async fetch(request, env) {
    // Preflight для браузерных клиентов (Open WebUI и т.п.)
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    // --- Проверка нашего токена ---
    const auth = request.headers.get("Authorization") || "";
    const token = auth.replace(/^Bearer\s+/i, "").trim();
    if (!env.GATEWAY_TOKEN || token !== env.GATEWAY_TOKEN) {
      return json(
        { error: { message: "Неверный токен шлюза.", type: "authentication_error" } },
        401
      );
    }

    // --- Маршрутизация на Gemini (OpenAI-совместимый endpoint) ---
    const { pathname } = new URL(request.url);

    if (request.method === "GET" && (pathname === "/v1/models" || pathname === "/models")) {
      return proxy(request, env, `${GEMINI_URL}/models`, "GET");
    }

    if (request.method === "POST" && (pathname === "/v1/chat/completions" || pathname === "/chat/completions")) {
      return proxy(request, env, `${GEMINI_URL}/chat/completions`, "POST");
    }

    return json({ error: { message: `Неизвестный путь: ${pathname}`, type: "invalid_request_error" } }, 404);
  },
};

async function proxy(request, env, target, method) {
  const init = {
    method,
    headers: {
      Authorization: `Bearer ${env.GEMINI_API_KEY}`,
      "Content-Type": "application/json",
    },
  };
  if (method === "POST") {
    init.body = await request.text();
  }

  let resp;
  try {
    resp = await fetch(target, init);
  } catch (e) {
    return json(
      { error: { message: `Шлюз не смог достучаться до Gemini: ${e.message}`, type: "server_error" } },
      502
    );
  }

  const text = await resp.text();
  return new Response(text, {
    status: resp.status,
    headers: { "Content-Type": "application/json", ...CORS_HEADERS },
  });
}