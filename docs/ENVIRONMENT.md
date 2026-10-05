# Environment reference

Every variable the plugin reads, with defaults taken from `_load_config()`.
Values are strings; booleans accept `true`, `1`, `yes`, `on` (case-insensitive).
Anything unparseable falls back to the documented default with a warning rather
than failing to start -- an answer box that disappears over a typo is a worse
outcome than one that runs on defaults.

## Required

There is no strictly required variable: without `LLM_KEY` the plugin declines to
answer (except for the local providers, which assume no key). In practice you set
`LLM_PROVIDER` + `LLM_URL` + `LLM_MODEL` + `LLM_KEY`.

## Connection

### `LLM_PROVIDER`
Default `openai`. Selects a preset URL and model; an unrecognised value logs a
warning and falls back to `openai`.

| Preset | URL | Default model |
| --- | --- | --- |
| `openai` | `https://api.openai.com/v1/chat/completions` | `gpt-4o-mini` |
| `openrouter` | `https://openrouter.ai/api/v1/chat/completions` | `google/gemma-3-27b-it:free` |
| `ollama` | `http://localhost:11434/v1/chat/completions` | `llama3.2` |
| `localai` | `http://localhost:8080/v1/chat/completions` | `gpt-4` |
| `lmstudio` | `http://localhost:1234/v1/chat/completions` | `local-model` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent` | `gemma-3-27b-it` |
| `azure` | (none -- set `LLM_URL`) | `azure-deployment` |
| `huggingface` | `https://api-inference.huggingface.co/models/{model}/v1/chat/completions` | `meta-llama/Meta-Llama-3-8B-Instruct` |

`{model}` in a preset URL is substituted with `LLM_MODEL`.

### `LLM_URL`
Default: the preset's URL. Set it explicitly whenever you front the model with a
gateway or router -- a gateway URL plus `LLM_MODEL=default` is the usual
self-hosted shape.

### `LLM_MODEL`
Default: the preset's model.

### `LLM_KEY`
Default `""`. Sent as `Authorization: Bearer <key>`, except `azure`, which uses an
`api-key` header. For `ollama`, `localai` and `lmstudio` an empty key is normal
and is filled with a placeholder.

## Generation

### `LLM_MAX_RESPONSE_TOKENS`
Default `500`, floored at 1. **This caps one generated response** -- it becomes
the upstream `max_tokens` field. It is *not* a context window, and the name is
deliberate: reading it as "context" leads people to set it far too low and
silently truncate answers.

Non-numeric input logs a warning and uses 500.

### `LLM_REASONING_MAX_TOKENS`
Default `0`, floored at 0. Added to `LLM_MAX_RESPONSE_TOKENS` at the request site,
so reasoning gets its own budget instead of eating the answer's. See the
interaction note below.

### `LLM_TEMPERATURE`
Default `0.2`. Unparseable falls back to `0.2`.

### `LLM_SYSTEM_PROMPT`
Default: a built-in instruction set. Leaving it unset is the right choice unless
you have a specific reason; the built-in already covers citation numbering, which
is what keeps `[n]` markers resolvable.

### `LLM_EXTRA_BODY`
Default `""`. JSON object merged into every request body. Use it for
provider-specific knobs the plugin does not model, e.g.

```
LLM_EXTRA_BODY={"chat_template_kwargs":{"enable_thinking":false},"reasoning_effort":"none"}
```

Malformed JSON is logged and ignored rather than crashing startup.

## Interface

### `LLM_INTERACTIVE`
Default `true`. Adds the follow-up composer, copy button and expand controls.

### `LLM_QUESTION_MARK_REQUIRED`
Default `false`. When true, the card only answers questions.

### `LLM_HIDE_NATIVE_ANSWERS`
Default `true`. Hides SearXNG's own answer box so the two do not compete.

### `LLM_COLLAPSED`
Default `true`. The card starts collapsed. Note that the collapsed wrapper uses
`max-height` with `overflow: hidden`, which is why the citation hover menu is a
body-level fixed overlay rather than a child of the pill it belongs to.

### `LLM_TABS`
Default `general,science,it,news`. Comma-separated tabs the card renders on.

### `LLM_CONTEXT_DEEP_COUNT` / `LLM_CONTEXT_SHALLOW_COUNT`
Defaults `5` / `15`. How many results are rendered in full, and how many more are
rendered briefly, when assembling the context the model is given. Both floored at
0. Raising them buys coverage and costs prompt tokens; the citation payload grows
with them too, which is why titles and snippets are capped server-side.

## Reasoning

### `LLM_SHOW_REASONING`
Default `false`. Renders upstream `reasoning_content` in the collapsible thinking
region.

OpenAI-compatible endpoints only. Under `gemini` this has no effect: the streaming
envelope differs and support is deliberately not claimed.

Deployments typically disable reasoning at the gateway (`LLM_EXTRA_BODY` above).
When this flag is on, the plugin strips just those two suppression keys for the
request rather than asking you to hand-edit the JSON -- a hand-edited blob is how
unrelated keys get dropped by accident.

**Interaction that bites:** reasoning tokens are billed out of
`LLM_MAX_RESPONSE_TOKENS`. With thinking enabled and no extra
`LLM_REASONING_MAX_TOKENS`, answers shrink measurably (measured against a live
router: ~3.2-3.8k characters down to 0.4-2.2k). A truncated answer ends
`finish_reason=length`, and the cache refuses to store truncated or error answers,
so every reload pays the generation again.

### `LLM_OLLAMA_UNLOAD_AFTER`
Default `false`. Asks Ollama to unload the model when a stream finishes -- useful
on a shared GPU, harmful for latency if the card is used repeatedly.

## Self-directed web search

Lets the model search this SearXNG instance itself, through native tool calling,
instead of answering only from the context the page happened to supply. Off by
default.

### `LLM_SELF_WEB_SEARCH_TOOL`
Default `false`. When on, the answer request advertises a single `web_search` tool
and the plugin executes any call the model makes.

**Native tool calling is required, and asserted rather than assumed.** On the
first answer of a process, the plugin asks the endpoint to make a tool call. Only
a response that actually contains a `tool_calls` array counts as support; a 400, a
200 that ignores the field and writes prose, or a timeout all mean the feature
stays off for that process. There is deliberately no prompt-engineered fallback: a
model that was never trained to emit tool requests will happily *hallucinate*
them, and the results it then "found" were never fetched -- which is worse than an
instance that cannot search, because it looks like an instance that can.

The probe costs one completion, so its verdict is cached per process against
endpoint, model, provider and a hash of the key. Change any of those four in a
running container and the next answer re-probes.

The search runs through the same `SearchWithPlugins` path as a normal page view, so
engines, tabs, rate limits and `LLM_TABS` all still apply -- the tool cannot reach
an engine the instance itself would not use. Each round is bounded by a wall-clock
budget; the loop lives inside the response generator, and a stream is served from
one of a handful of blocking threads, so a model that will not stop searching holds
a worker for the whole visit.

What the visitor sees is a disclosure that reads **`Researching: <query>`** while
the search runs and **`Researched: <query>`** when sources land, listing the hosts
it added. It reuses the thinking region's markup on purpose: that class is already
excluded from the copy walker and from what is stored in conversation history, so
research furniture cannot leak into either.

SearXNG's own limiter and the upstream engines' rate limits apply to these searches
exactly as they do to page views. A burst of self-searches can therefore get an
engine suspended for the query you were actually trying to answer; on an instance
that also serves the public internet, weigh that before enabling.

### `LLM_MAX_CONSECUTIVE_TOOL_CALLS`
Default `2`, clamped to `1..6`. How many **searches** one answer may execute.

It counts searches, not rounds, which matters because the two are not the same: a
model may answer one round with several searches at once. Counting rounds here let
a setting of `2` run 4 searches, so the knob did not do what its name says.

Each search costs a completion plus an engine hit, so this is the multiplier on
upstream cost and on rate-limited engines. Raise it only for a private instance
with a router that bills nothing.

Rounds get a separate, higher ceiling (`WEB_SEARCH_MAX_ROUNDS_CAP` in the source,
not an environment variable), because searches alone cannot bound the loop: a model
that keeps repeating an already-searched query executes nothing and so never
exhausts a search budget. That backstop is what stops such a model holding a serving
thread indefinitely.

A repeated query is answered from the earlier results rather than searched again,
and URLs the page already cites are excluded from the results so a source does not
appear twice under two different numbers.

## Cache

### `LLM_CACHE_ENABLED`
Default `true`. Stores generated answers in SQLite so a repeated question is a
lookup.

### `LLM_CACHE_TTL_DAYS`
Default `3`.

### `LLM_CACHE_MAX_ROWS`
Default `5000`. A row cap only so an unattended instance cannot grow the file
forever.

### `LLM_CACHE_DIR`
Default: resolved from the deployment, not from this repo. Override order is
`LLM_CACHE_DIR`, then the SearXNG data path, then the packaged default. Check the
resolved path on your own instance before writing rules about it.

Only **answer text** is stored, never citation URLs: the live page supplies them
each render, so a stale or hostile URL cannot be persisted against a query. Rows
are keyed on normalised query plus language, so the cache is per-language.

Answers that are truncated, flagged, too short, or carry the plugin's own
upstream-failure notice are not stored -- pinning a transient failure to a query
for the whole TTL is the failure mode this gate prevents.

## Not exposed as variables

- `TOKEN_EXPIRY_SEC` (3600) -- lifetime of the HMAC token required by
  `/ai-stream` and `/ai-auxiliary-search`.
- `STREAM_TIMEOUT_SEC` (60), `STREAM_CHUNK_SIZE` (512).
- `CITATION_SNIPPET_CHARS` (220) and the 120-character title cap, which bound the
  citation payload on every search page.

## A worked configuration

Self-hosted behind a gateway, reasoning suppressed at the router, cache on:

```bash
LLM_PROVIDER=openai
LLM_URL=http://gateway.internal:4000/v1/chat/completions
LLM_MODEL=default
LLM_KEY=***
LLM_MAX_RESPONSE_TOKENS=8192
LLM_TEMPERATURE=1.0
LLM_EXTRA_BODY={"chat_template_kwargs":{"enable_thinking":false},"reasoning_effort":"none"}
LLM_CACHE_ENABLED=true
LLM_CACHE_TTL_DAYS=3
LLM_CACHE_MAX_ROWS=5000
```

Keep the file `0600`, owned by root, and load it with compose `env_file` so the
key never lands in `docker-compose.yml` or in shell history.
