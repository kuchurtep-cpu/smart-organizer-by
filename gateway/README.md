# SmartLife Gateway — прокси до Gemini на Cloudflare Workers

Google Gemini API блокирует запросы из Беларуси по IP. Этот шлюз разворачивается на
серверах Cloudflare (бесплатно, 100 000 запросов/день, не засыпает) и пересылает
OpenAI-совместимые запросы в Gemini, подставляя свой ключ. Ключ Google хранится
в секретах воркера и никуда не светится.

После настройки бэкенд SmartLife (и любые другие проекты, даже OpenCode) ходят на
`https://<ваш-воркер>.workers.dev/v1` как на обычный OpenAI-совместимый API.

## Шаг 1. Аккаунт Cloudflare

1. Откройте https://dash.cloudflare.com/sign-up
2. Зарегистрируйтесь по email (подтвердите письмо).
   > Если страница выдачи 403 — напиши, разберёмся (есть запасной план).

## Шаг 2. Создать воркера

1. Слева: **Workers & Pages** (может называться **Compute**).
2. **Create** → **Create Worker**.
3. Имя: `smartlife-gateway` → кнопка **Deploy**.
4. Откройте созданного воркера → вкладка **Code** → **Edit code** (или Quick Edit).
5. Удалите заготовку и вставьте содержимое файла `worker.js` из этой папки.
6. **Deploy** (кнопка справа вверху редактора).

## Шаг 3. Секреты (ключи)

Воркер → вкладка **Settings** → **Variables and Secrets** (или просто Variables) →
**Add** (тип **Secret**, значение вводится как есть):

| Имя | Значение |
|---|---|
| `GEMINI_API_KEY` | ключ из Google AI Studio (`AQ.Ab8RN6...`) |
| `GATEWAY_TOKEN` | `slg-984394b6cde4ea84157000eb6208f6ec` |

После добавления — **Deploy / Save**.

## Шаг 4. Проверка

Открой в браузере или выполни:

```
curl -X POST "https://smartlife-gateway.<ТВОЙ_СУБДОМЕН>.workers.dev/v1/chat/completions" ^
  -H "Authorization: Bearer slg-984394b6cde4ea84157000eb6208f6ec" ^
  -H "Content-Type: application/json" ^
  -d "{\"model\":\"gemini-3.8-flash\",\"messages\":[{\"role\":\"user\",\"content\":\"Скажи OK\"}],\"max_tokens\":10}"
```

Ожидаемый ответ — JSON с `"content":"OK"`.

## Шаг 5. Подключение SmartLife

В `backend/.env`:

```
AI_BASE_URL=https://smartlife-gateway.<ТВОЙ_СУБДОМЕН>.workers.dev/v1
AI_API_KEY=slg-984394b6cde4ea84157000eb6208f6ec
AI_MODEL=gemini-3.8-flash
```

`AI_DISABLE_THINKING` закомментировать (это параметр для GLM, Gemini его не понимает).

Затем перезапустить бэкенд (`restart.bat`) и проверить http://localhost:8000/health
и разбор фразы через /parse.

## Где взять URL воркера

Workers & Pages → имя воркера → на карточке/вкладке Settings виден адрес вида
`https://smartlife-gateway.имя-аккаунта.workers.dev`.

## Замечания

- Бесплатный лимит: 100 000 запросов/день — для органайзера это миллионы разборов.
- Модель можно менять в `.env` (`AI_MODEL`): `gemini-3.8-flash`, `gemini-3.5-flash-lite` и др.
- Тот же URL подходит для других проектов (OpenCode, Open WebUI и т.п.) — это универсальный
  OpenAI-совместимый шлюз.