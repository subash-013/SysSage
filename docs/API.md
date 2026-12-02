# HTTP and streaming API

For developers integrating a client with SysSage. For normal website usage, start with the
[README](../README.md) and [question guide](QUESTIONS.md).

Base path: `/api/v1`. The default origin is `http://127.0.0.1:9701`; the actual bind/public address
comes from the installed configuration. Interactive OpenAPI documentation is at `/docs`.

## Sessions and chat

| Method and path | Request | Response |
|---|---|---|
| `POST /sessions` | No body required | `201` session object |
| `GET /sessions?limit=50` | `limit`: 1-200, default 50 | Session list, newest `last_active` first |
| `PATCH /sessions/{id}` | `{"title":"New name"}` | `200` renamed session |
| `DELETE /sessions/{id}` | No body required | `204`, no body; also deletes that session's messages |
| `GET /sessions/{id}/messages` | No body required | Messages, oldest first |
| `POST /sessions/{id}/chat` | `{"message":"Question"}` | `200 text/event-stream` after initial validation |
| `GET /health` | No body required | Health object below |

Session objects contain `id`, `title`, `created_at`, and `last_active`. Messages contain `id`,
`role`, `content`, `ts`, and nullable `meta`. These timestamps are UTC epoch **milliseconds**.
Stored metadata varies by route: historical answers can contain a window/topics/event IDs; live
answers store `scope: "current"` with no historical window.

Rename titles must be nonblank and 1-100 characters; whitespace is normalized. Chat trims the
message and rejects empty text or text above `[backend].max_message_chars` (default 2000).
The backend sets a first-message title automatically; explicit rename is also supported.

## Health

```bash
curl -fsS http://127.0.0.1:9701/api/v1/health
```

Fields: `status`, `events_db`, `last_metric_ts`, `ollama`, and `server_time`.
`last_metric_ts` is nullable UTC epoch **seconds**, the latest stored minute timestamp.
`server_time` is UTC epoch seconds. Ollama reports `ok`, `model_missing`, or `unreachable`.

`status` is `ok` only when events access and Ollama report `ok`; otherwise it is `degraded`.
This is **not** a collector-freshness guarantee: an old readable database can still report `ok`.
Compare the metric timestamp to server time and check daemon status separately. The endpoint
returns a JSON health report rather than using a non-2xx response for every degraded dependency;
`curl -f` alone therefore does not prove readiness.

## SSE

Chat uses a POST request and a streamed response, not the browser `EventSource` GET API.

| Event | JSON data | Client action |
|---|---|---|
| `status` | `stage`, `message` | Show diagnostic progress |
| `meta` | `window: {start,end,assumed}`, `topics` | Historical context; not emitted on every route |
| `token` | `text` | Append answer text |
| `reset` | `{}` | Discard answer text streamed so far |
| `done` | `message_id`, `event_ids` | Completed, persisted assistant message |
| `error` | `code`, `message` | Terminal failure |

Window boundaries are ISO 8601 strings with timezone offsets. A completed connected stream ends
with exactly one `done` or `error`. Client disconnection/Stop can interrupt delivery before that
terminal event; cancellation is propagated to stream production. A partial client-side answer is
not guaranteed to be stored as an assistant message.

Idle heartbeat comments are `: ping`, every `[backend].heartbeat_s` (default 15 seconds).
Headers disable caching/proxy buffering (`Cache-Control: no-cache`, `X-Accel-Buffering: no`).
Once streaming has begun, failures use SSE `error`, not a replacement HTTP error status.

## HTTP errors and access

Before streaming, errors use `{"error":{"code":"...","message":"..."}}`.

| Code | HTTP status |
|---|---|
| `validation_error` | 422 |
| `session_not_found`, `not_found` | 404 |
| `method_not_allowed` | 405 |
| `llm_unavailable`, `db_unavailable` | 503 |
| `llm_timeout` | 504 |
| `internal_error` | 500 |

There is no application authentication. CORS is not authentication; use a trusted network or
an authenticated access layer. The default bind `0.0.0.0` accepts connections on all interfaces.
See the [routes](../backend/app/api/v1/), [schemas](../backend/app/schemas/), and
[stream framing](../backend/app/api/sse.py) for the executable contract.
