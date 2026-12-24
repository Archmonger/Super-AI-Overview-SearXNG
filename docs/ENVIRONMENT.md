# Environment reference

Every user-facing variable the plugin reads, with defaults taken from
`_load_config()`.
Values are strings; booleans accept `true`, `1`, `yes`, `on` (case-insensitive).
Anything unparseable falls back to the documented default with a warning rather
than failing to start -- an answer box that disappears over a typo is a worse
outcome than one that runs on defaults.

## Required

There is no strictly required variable, but with neither `LLM_PROVIDER` nor
`LLM_URL` set the plugin stays inactive, and without `LLM_KEY` it declines to
answer (except for the local providers, which assume no key). In practice you set
`LLM_PROVIDER` + `LLM_URL` + `LLM_MODEL` + `LLM_KEY`.

## Connection

### `LLM_PROVIDER`
Default empty (unset). Selects a preset URL and model; inferred from `LLM_URL`
when omitted. An unrecognised value logs a warning and falls back to `openai`.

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
`api-key` header, and `gemini`, which uses a `key=` query parameter. For `ollama`,
`localai` and `lmstudio` an empty key is normal and is filled with a placeholder.

## Generation

### `LLM_MAX_RESPONSE_TOKENS`
Default `8192`, floored at 1. **This caps one generated response** -- on
OpenAI-compatible endpoints it becomes the upstream `max_tokens` field; Gemini
sets `maxOutputTokens = min(value * 4, 8192)`. It is *not* a context window, and
the name is deliberate: reading it as "context" leads people to set it far too
low and silently truncate answers.

On OpenAI-compatible endpoints it is the **only** token valve: nothing else adds
budget back for reasoning, so thinking is billed out of this same number. That is
why the default is high -- see the interaction note under
[`LLM_THINKING_EFFORT`](#llm_thinking_effort).

Non-numeric input logs a warning and uses `8192`.

### `LLM_TEMPERATURE`
Default `1.0`. Unparseable logs a warning and falls back to `1.0`.

### `LLM_EXTRA_BODY`
Default `{}`. JSON object merged into each OpenAI-compatible request body (not
Gemini). Use it for provider-specific knobs the plugin does not model, e.g.

```
LLM_EXTRA_BODY={"top_p":0.95,"repetition_penalty":1.1}
```

Do not put the thinking switches here: `LLM_THINKING_EFFORT` owns
`reasoning_effort` and `chat_template_kwargs.enable_thinking`, and an explicit
level removes them from the request regardless of what you write here. Leaving
them in this blob is how thinking silently switches back on after someone edits
the JSON for an unrelated reason.

Malformed JSON is logged and ignored rather than crashing startup, and an unset
variable is treated as `{}` rather than as an empty string to parse.

`LLM_THINKING_EFFORT` interacts with this blob: `unset` leaves it exactly as you
wrote it, while an explicit effort rewrites the two thinking keys for that one
request. Keys you add for other reasons are left alone.

## Interface

The interactive answer surface -- follow-up composer, copy button, expand control
-- is always on; there is no switch for it.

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
Default `30`, floored at 0. How many search results are put into the prompt; each
result contributes its title/domain/date and up to 800 characters of its snippet.
Raising it buys coverage and costs prompt tokens; the citation payload grows with
it too, which is why titles and snippets are capped server-side.

There is one tier deliberately: every result the model is given is rendered at
that same 800-character snippet length. A second tier of titles-only sources
raises the number of sources the model can see without raising what it can
actually cite, and makes "how much context does this question get?" a sum of two
numbers.

## Thinking

### `LLM_THINKING_EFFORT`
Default `low`. One of:

| Value | Upstream body |
| --- | --- |
| `none` | `reasoning_effort="none"` and `chat_template_kwargs.enable_thinking=false` |
| `unset` | untouched -- `LLM_EXTRA_BODY` is in charge |
| `low` / `medium` / `high` | suppression keys removed, `reasoning_effort` set to the level, `enable_thinking=true` |

This is the **only** dedicated thinking switch. `none` applies the suppression
keys; `unset` deliberately adds nothing, because a route with no concept of effort
should be left exactly as the operator configured it. Unrecognised values log a
warning and fall back to `low`; a value that somehow reaches the request anyway is
treated as `unset` rather than forwarded, since a strict router answers an unknown
effort with a 400.

Both spellings are sent because the ecosystems disagree: vLLM-family routers read a
top-level `reasoning_effort`, chat-template routers read `enable_thinking` inside
`chat_template_kwargs`.

OpenAI-compatible endpoints only. Under `gemini` this has no effect: the streaming
envelope differs and support is deliberately not claimed.

**Visitors can override it.** The preferences page carries a dropdown with these
five values, stored in a `sxng_ai_thinking` cookie. A browser with no cookie shows
**Server default**, and selecting it stores `unset`; both resolve to
`LLM_THINKING_EFFORT` before the request body is built. The dropdown deliberately
does not show the deployment's level as if the visitor had chosen it -- moving from
that displayed level back to Server default would then change the request. With the
default above, a fresh browser asks for `low` while the control still reads
**Server default**.
Consequences worth knowing:

- **The chain of thought is never stored; the answer is.** Stored rows hold answer
  prose only: the writer strips reasoning spans and `AnswerCache.put()` refuses
  anything still wearing the markers, because the replay path draws text through
  the markdown renderer, which knows nothing about them -- a stored chain of
  thought would be replayed as literal prose into somebody else's answer.
  Choosing a level here does **not** opt a visitor out of the cache. An earlier
  build refused both cache doors whenever an explicit level was in the cookie, so
  turning thinking on silently disabled caching for that visitor's every future
  question -- while the rows it withheld held no reasoning at all. A replayed
  answer simply arrives without a thought disclosure.
- **Reasoning is billed out of `LLM_MAX_RESPONSE_TOKENS`.** With thinking on, it
  competes with the answer for the same budget. Measured against a live router:
  ~3.2-3.8k characters down to 0.4-2.2k. A truncated answer ends
  `finish_reason=length`, which the cache also refuses to store, so every reload
  pays the generation again. This is why the token default is `8192`.

The answer instructions are the `SYSTEM_PROMPT` constant in the source, deliberately
not an environment variable: they decide answer quality, so they belong somewhere a
diff can show who changed them and when, and where a typo cannot corrupt them at
startup.

## Self-directed web search

Lets the model search this SearXNG instance itself, through native tool calling,
instead of answering only from the context the page happened to supply. On by
default.

### `LLM_SELF_WEB_SEARCH_TOOL`
Default `true`. When on, the answer request advertises a single `web_search` tool
and the plugin executes any call the model makes. This applies to the
OpenAI-compatible path only; Gemini's streaming path has no tool loop.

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

The search runs through the same `SearchWithPlugins` path as a normal page view,
using the visitor's enabled engines and SearXNG's rate limits, with categories
drawn from `LLM_TABS`, intersected with the instance's available engine
categories, rather than the current tab -- the tool cannot reach an engine the
instance itself would not use. Each round is bounded by a wall-clock budget; the
loop lives inside the response generator, and a stream is served from one of a
handful of blocking threads, so a model that will not stop searching holds a
worker for the whole visit.

What the visitor sees is a rung on the answer's single action pill, reading
**`Researching: <query>`** while the search runs and **`Researched: <query>`** when
sources land, with the added hosts listed in its body. The search and the model's
reasoning share one pill rather than each drawing a disclosure of their own; the
README's "What the action pill shows" covers the title lifecycle and the
open/collapse rule. The search rung reuses the reasoning card's markup on purpose:
that class is already excluded from the copy walker and from what is stored in
conversation history, so research furniture cannot leak into either.

SearXNG's own limiter and the upstream engines' rate limits apply to these searches
exactly as they do to page views. A burst of self-searches can therefore get an
engine suspended for the query you were actually trying to answer; on an instance
that also serves the public internet, weigh that before enabling.

### `LLM_MAX_CONSECUTIVE_TOOL_CALLS`
Default `5`, clamped to `1..6`. How many **searches** one answer may execute.

It counts searches, not rounds, which matters because the two are not the same: a
model may answer one round with several searches at once. Counting rounds here let
a setting of `2` run 4 searches, so the knob did not do what its name says.

Each search costs a completion plus an engine hit, so this is the multiplier on
upstream cost and on rate-limited engines. The default sits one below the cap on
purpose: a model that has to triangulate a date, a version and a name usually needs
more than two lookups, and cutting it short produces a worse answer rather than an
error. On an instance that serves the public internet, or behind a router that
bills per completion, LOWER it -- a burst of self-searches can get an upstream engine
rate-limited or suspended for the query you were actually trying to answer.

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
forever.

What keeps a row out is its content, never who asked for it. The store refuses any
text still carrying reasoning markers regardless of who generated it, and refuses
empty text, an upstream error notice, or a response the provider cut short. See the
thinking section for why markers matter: the cache is shared between visitors and
the replay path renders plain markdown, so a stored chain of thought would arrive
as literal markup in someone else's answer. Choosing an
`LLM_THINKING_EFFORT` does not opt a visitor out of the store.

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
  `/super-ai-overview/stream`, `/super-ai-overview/cached-answer` and
  `/super-ai-overview/auxiliary-search`.
- `STREAM_TIMEOUT_SEC` (60), `STREAM_CHUNK_SIZE` (512).
- `CITATION_SNIPPET_CHARS` (220) and the 120-character title cap, which bound the
  citation payload on every search page.

## A worked configuration

Self-hosted behind a gateway, thinking forbidden, cache on:

```bash
LLM_PROVIDER=openai
LLM_URL=http://gateway.internal:4000/v1/chat/completions
LLM_MODEL=default
LLM_KEY=***
LLM_MAX_RESPONSE_TOKENS=8192
LLM_TEMPERATURE=1.0
LLM_THINKING_EFFORT=none
LLM_EXTRA_BODY={"top_p":0.95}
LLM_CACHE_ENABLED=true
LLM_CACHE_TTL_DAYS=3
LLM_CACHE_MAX=5000
```

`LLM_THINKING_EFFORT=none` is the way to forbid reasoning: it applies the
suppression keys itself, which keeps `LLM_EXTRA_BODY` free for genuinely
provider-specific knobs and means an unrelated edit there cannot switch thinking
back on. Setting `LLM_THINKING_EFFORT=unset` is how you hand those keys back to
`LLM_EXTRA_BODY` and let the gateway decide.

The plugin's fallback is `low`, so omitting the variable asks for low reasoning;
set `none` explicitly when you want it forbidden.

Keep the file `0600`, owned by root, and load it with compose `env_file` so the
key never lands in `docker-compose.yml` or in shell history.
