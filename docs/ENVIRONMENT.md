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
Default `8096`, floored at 1. **This caps one generated response** -- it becomes
the upstream `max_tokens` field. It is *not* a context window, and the name is
deliberate: reading it as "context" leads people to set it far too low and
silently truncate answers.

It is the **only** token valve. There used to be a second one,
`LLM_REASONING_MAX_TOKENS`, that added headroom back for reasoning; removing it
means one number to reason about, and it is why this default is high rather than
the 500 it used to be -- see the interaction note under
[`LLM_THINKING_EFFORT`](#llm_thinking_effort).

Non-numeric input logs a warning and uses `8096`.

### `LLM_TEMPERATURE`
Default `1.0`. Unparseable logs a warning and falls back to `1.0`.

### `LLM_EXTRA_BODY`
Default `{}`. JSON object merged into every request body. Use it for
provider-specific knobs the plugin does not model, e.g.

```
LLM_EXTRA_BODY={"chat_template_kwargs":{"enable_thinking":false},"reasoning_effort":"none"}
```

Malformed JSON is logged and ignored rather than crashing startup, and an unset
variable is treated as `{}` rather than as an empty string to parse.

Note the interaction with `LLM_THINKING_EFFORT`: `unset` leaves this blob exactly
as you wrote it, while an explicit effort *removes* `reasoning_effort` and
`enable_thinking` for that one request. Keys you add for other reasons are left
alone.

## Interface

The interactive answer surface -- follow-up composer, copy button, expand control
-- is always on. `LLM_INTERACTIVE` used to switch it off, which left a second
never-exercised copy of every answer surface shipping to production.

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

### `LLM_MAX_RESULTS_IN_CONTEXT`
Default `30`, floored at 0. How many search results are put into the prompt, in
full. Raising it buys coverage and costs prompt tokens; the citation payload grows
with it too, which is why titles and snippets are capped server-side.

There used to be two knobs here -- a "deep" count rendered in full and a "shallow"
count rendered as titles only. The second tier doubled the number of sources the
model could see with text it could not cite anything from, and answering "how much
context does this question get?" required adding two numbers together. One tier,
one number.

## Thinking

### `LLM_THINKING_EFFORT`
Default `unset`. One of:

| Value | Upstream body |
| --- | --- |
| `none` | `reasoning_effort="none"` and `chat_template_kwargs.enable_thinking=false` |
| `unset` | untouched -- `LLM_EXTRA_BODY` is in charge |
| `low` / `medium` / `high` | suppression keys removed, `reasoning_effort` set to the level, `enable_thinking=true` |

This is the **only** way to disable thinking. `none` applies the suppression keys;
`unset` deliberately adds nothing, because a route with no concept of effort should
be left exactly as the operator configured it. Unrecognised values log a warning
and fall back to `unset`; a value that somehow reaches the request anyway is
treated as `unset` rather than forwarded, since a strict router answers an unknown
effort with a 400.

Both spellings are sent because the ecosystems disagree: vLLM-family routers read a
top-level `reasoning_effort`, chat-template routers read `enable_thinking` inside
`chat_template_kwargs`.

OpenAI-compatible endpoints only. Under `gemini` this has no effect: the streaming
envelope differs and support is deliberately not claimed.

**Visitors can override it.** The preferences page carries a dropdown with these
five values, defaulting to this variable, stored in a `sxng_ai_thinking` cookie.
Consequences worth knowing:

- **An answer generated at an explicit level is never written to the shared
  cache.** The cache is shared across visitors and the replay path draws text
  through the markdown renderer, which knows nothing about the reasoning markers --
  a stored chain of thought would be replayed as literal prose into somebody
  else's answer. `unset` and `none` stay fully cacheable, so the default
  configuration is unaffected.
- **Reasoning is billed out of `LLM_MAX_RESPONSE_TOKENS`.** With thinking on, it
  competes with the answer for the same budget. Measured against a live router:
  ~3.2-3.8k characters down to 0.4-2.2k. A truncated answer ends
  `finish_reason=length`, which the cache also refuses to store, so every reload
  pays the generation again. This is why the token default is `8096`.

The answer instructions themselves are a constant in the source
(`SYSTEM_PROMPT`), not an environment variable. They decide answer quality, so they
belong where a diff can show who changed them and when; as an env value they lived
outside review and drifted between hosts.

## Self-directed web search

Lets the model search this SearXNG instance itself, through native tool calling,
instead of answering only from the context the page happened to supply. On by
default.

### `LLM_SELF_WEB_SEARCH_TOOL`
Default `true`. When on, the answer request advertises a single `web_search` tool
and the plugin executes any call the model makes.

The default is on because a search answer that can pull its own sources is the
point of the plugin, and requiring a variable meant the feature existed only where
someone remembered to set it. The cost is real -- each search is an extra
completion plus a hit on externally rate-limited engines -- but it is bounded by
`LLM_MAX_CONSECUTIVE_TOOL_CALLS` and a wall-clock budget rather than by this flag,
so turning it off is not the only way to contain it.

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

### `LLM_CACHE_MAX`
Default `5000`. A row cap only so an unattended instance cannot grow the file
forever. (Was `LLM_CACHE_MAX_ROWS`; the old name is now inert, so re-check your env
file after upgrading -- a silently ignored cap is the worst failure mode here.)

The store refuses any answer generated at an explicit `LLM_THINKING_EFFORT` level,
on read as well as on write, and refuses any text still carrying reasoning markers
regardless of who asked. See the thinking section for why: the cache is shared
between visitors and the replay path renders plain markdown, so a stored chain of
thought would arrive as literal markup in someone else's answer.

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
LLM_MAX_RESPONSE_TOKENS=8096
LLM_TEMPERATURE=1.0
LLM_THINKING_EFFORT=none
LLM_EXTRA_BODY={"top_p":0.95}
LLM_CACHE_ENABLED=true
LLM_CACHE_TTL_DAYS=3
LLM_CACHE_MAX=5000
```

`LLM_THINKING_EFFORT=none` is the explicit way to forbid reasoning. Note that the
suppression keys no longer need to live in `LLM_EXTRA_BODY`: `none` applies them
itself, which leaves the blob free for genuinely provider-specific knobs and stops
an accidental edit there from switching thinking back on. Leaving
`LLM_THINKING_EFFORT` unset is how you hand those keys back to `LLM_EXTRA_BODY`.

Keep the file `0600`, owned by root, and load it with compose `env_file` so the
key never lands in `docker-compose.yml` or in shell history.
