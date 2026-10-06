# Super AI Overview for SearXNG

A single-file SearXNG plugin that renders an AI answer card on search results: a
streamed answer from an OpenAI-compatible endpoint, a self-contained markdown
renderer, citation pills that collapse `[1][5]` into `(domain +1)`, a
server-side answer cache, a collapsible reasoning region, and an optional tool
loop that lets the model search the instance itself when the page's results fall
short.

The plugin is one Python file with no dependencies beyond SearXNG itself. Drop it
in, point two environment variables at your gateway, and it registers its own
routes.

```
plugins/ai_answers.py  ->  /usr/local/searxng/searx/plugins/ai_answers.py   (ro)
```

## Quick start

```yaml
# docker-compose.yml
services:
  searxng:
    volumes:
      - ./plugins/ai_answers.py:/usr/local/searxng/searx/plugins/ai_answers.py:ro
    env_file:
      - ./ai-answers.env        # 0600; holds the gateway key
```

```bash
# ai-answers.env
LLM_PROVIDER=openai
LLM_URL=https://your-gateway/v1/chat/completions
LLM_MODEL=your-model
LLM_KEY=***
LLM_MAX_RESPONSE_TOKENS=8096
```

Recreate the container (`docker compose up -d --force-recreate searxng`). The
plugin registers `after_request` and three routes at import time, so a restart is
not optional.

Confirm it is actually loaded rather than trusting the volume mount -- the
plugin's own row appearing on `/preferences` is the only reliable signal:

```bash
curl -s localhost:8080/preferences | grep -c plugin_ai_answers   # -> 1
```

`settings.yml` may well use `use_default_settings: true` and never mention the
plugin; the row's presence is the proof.

## How it works

The answer is generated from the results of the search the reader already ran.
`post_search` takes one slice of the ordered results and derives both the URL
list and the per-source citation metadata from that same slice, so `sources[i]`
describes `urls[i]` by construction rather than by two code paths agreeing to
keep them in step.

The answer streams as plain text over `POST /ai-stream`. The browser renders it
incrementally: `renderMarkdown` is a small block+inline parser, and the streaming
path commits one line at a time while holding open constructs (a fence, a table
header) until they settle.

`GET /ai-cached-answer` serves a stored answer so a repeated question costs a
SQLite lookup instead of a model call.

### When the results are not enough

With `LLM_SELF_WEB_SEARCH_TOOL=true`, the answer request advertises one
`web_search` tool. If the model calls it, the plugin runs the search through
SearXNG's own `SearchWithPlugins` path -- the same engines, tabs and rate limits a
normal page view honours -- appends the results as tool replies, and asks again.
Citation numbering continues across rounds, so a fetched source becomes `[12]`
rather than a second `[3]`, and URLs the page already cites are excluded from the
results.

While it works, the card shows a disclosure reading `Researching: <query>`, which
becomes `Researched: <query>` with the added hosts once sources arrive. The span
opens *before* the search, not after: a spinner that does not say what it is
looking for is indistinguishable from a hang.

Native tool calling is required and verified, not assumed. A probe asks the
endpoint to make a call and only counts a real `tool_calls` array as support;
otherwise the feature stays off. There is no prompt-engineered fallback on
purpose -- a model that was never trained to emit tool requests will hallucinate
them, and the sources it then "found" were never fetched.

### Security posture

SearXNG ships **no Content-Security-Policy** on its search pages, so the inline
renderer *is* the XSS boundary -- there is no second layer behind it. Two rules
hold there:

- Answer content never touches `innerHTML`. Nodes are built with
  `createElement` and populated through `textContent`.
- Link targets pass an allow-list (`SAFE_HREF`: `https?://` and `mailto:`).
  Anything else renders as literal text, including citation links whose URLs came
  from a search engine.

Favicons are signed `/favicon_proxy?authority=...&h=...` URLs minted server-side.
They are not base64 data URLs: SearXNG's cache holds icon blobs up to 40 KB each,
so inlining twenty cited sources would add hundreds of kilobytes to every search
page. A tampered signature is refused by the proxy route.

## Environment

Booleans accept `true/1/yes/on`. See [`docs/ENVIRONMENT.md`](docs/ENVIRONMENT.md)
for the full reference with defaults and interactions.

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `openai` | Selects a URL/model preset: `openai`, `openrouter`, `ollama`, `localai`, `lmstudio`, `gemini`, `azure`, `huggingface` |
| `LLM_URL` | preset | Full chat-completions URL |
| `LLM_MODEL` | preset | Model name |
| `LLM_KEY` | `""` | Gateway key (sent as `Authorization: Bearer`; `api-key` header for Azure) |
| `LLM_MAX_RESPONSE_TOKENS` | `8096` | Cap on **one generated response** (upstream `max_tokens`). Not a context window, and the only token valve there is |
| `LLM_TEMPERATURE` | `1.0` | Sampling temperature |
| `LLM_EXTRA_BODY` | `{}` | JSON merged into every request body |
| `LLM_QUESTION_MARK_REQUIRED` | `false` | Only answer questions |
| `LLM_HIDE_NATIVE_ANSWERS` | `true` | Hide SearXNG's own answer box |
| `LLM_COLLAPSED` | `true` | Start the card collapsed |
| `LLM_TABS` | `general,science,it,news` | Tabs the card appears on |
| `LLM_MAX_RESULTS_IN_CONTEXT` | `30` | Search results put into the prompt, in full |
| `LLM_THINKING_EFFORT` | `unset` | How much the model may reason: `none`, `unset`, `low`, `medium`, `high` |
| `LLM_CACHE_ENABLED` | `true` | Server-side answer cache |
| `LLM_CACHE_TTL_DAYS` | `3` | Entry lifetime |
| `LLM_CACHE_MAX` | `5000` | Row cap, so an unattended instance cannot grow the file forever |
| `LLM_CACHE_DIR` | data path | Override the cache directory |
| `LLM_SELF_WEB_SEARCH_TOOL` | `true` | Let the model search this instance via native tool calling |
| `LLM_MAX_CONSECUTIVE_TOOL_CALLS` | `2` | Searches one answer may execute (clamped 1-6) |

Three interactions worth knowing before you tune anything:

- **Reasoning is billed out of `LLM_MAX_RESPONSE_TOKENS`, which is why that
  default is generous.** There is no second knob adding headroom back: thinking
  competes with the answer for the same budget. Measured against a live router,
  enabling it dropped answer length from ~3.5k characters to as low as 0.4k, and a
  truncated answer ends `finish_reason=length` -- which the cache then refuses to
  store, so you pay for the truncation on every reload.
- **`LLM_THINKING_EFFORT` is the only thinking valve.** `none` sends
  `reasoning_effort=none` plus `chat_template_kwargs.enable_thinking=false`;
  `low`/`medium`/`high` strip those keys and forward the level under both spellings
  routers use; `unset` touches nothing, leaving `LLM_EXTRA_BODY` in charge. Visitors
  can override it per browser from the preferences page, which is why an answer
  generated at an explicit level is never written to the shared cache -- one
  visitor's chain of thought must not be replayed into another's answer.
- Thinking is only claimed for OpenAI-compatible endpoints. Gemini's streaming
  envelope is a different shape and is deliberately not covered.

Removed, with no replacement: `LLM_SYSTEM_PROMPT` (the prompt is a constant in the
source now, where a diff can show who changed the answer style and when),
`LLM_INTERACTIVE` (interactive mode is simply on), `LLM_OLLAMA_UNLOAD_AFTER` (off
in every deployment), `LLM_REASONING_MAX_TOKENS`, `LLM_SHOW_REASONING`, and
`LLM_CONTEXT_SHALLOW_COUNT` (there is one context tier now). Renamed:
`LLM_CONTEXT_DEEP_COUNT` to `LLM_MAX_RESULTS_IN_CONTEXT`, and `LLM_CACHE_MAX_ROWS`
to `LLM_CACHE_MAX`. A removed or renamed-away variable is inert -- nothing warns,
so re-check your env file after upgrading.

## Build

The artifact is generated, not hand-edited:

```bash
node tools/build.mjs           # rebuild ai_answers.py from build/base.py
node tools/build.mjs --verify  # fail if the committed artifact drifted
```

Each feature lands as an applier under `build/` doing anchor-asserted string
substitution. Every anchor must match exactly once or the applier exits non-zero.
This matters more than it looks: the plugin embeds large JavaScript and CSS
templates inside Python strings, and a splice that lands in the wrong scope still
produces valid Python *and* valid JavaScript. It fails only at runtime, in a
browser. The anchors are what turn that into a build failure.

The same file also carries the doubled-vs-single brace hazard: `INTERACTIVE_CSS`
is a plain string needing single braces, while the theme palette blocks live
inside an f-string needing doubled ones. Brace counting that merely balances will
not catch a mistake here -- check the CSS as actually delivered to a browser.

## Test

```bash
npm install          # jsdom, puppeteer, markdown-it, marked
npm run test         # 16 deterministic suites, no instance required
npm run test:py      # host unit tests (cache layer, reasoning-flag request body)
```

The suites need no SearXNG running: each builds a page from the plugin's own
embedded assets or starts its own localhost server. `markdown-it` and `marked`
are **oracles only** -- they exist to check our renderer against a reference
implementation, and nothing imports them at runtime.

Two further suites import the plugin as a module, so they run inside the
container where `searx`, `flask` and `flask_babel` exist:

```bash
docker cp tests/python/unit.py      searxng:/tmp/unit.py
docker cp tests/python/looptest.py  searxng:/tmp/looptest.py
docker cp tests/python/thinktest.py searxng:/tmp/thinktest.py
docker cp ai_answers.py             searxng:/tmp/candidate.py
for t in unit looptest thinktest; do
  docker exec -u searxng -e PYTHONPATH=/usr/local/searxng searxng \
    /usr/local/searxng/.venv/bin/python3 /tmp/$t.py /tmp/candidate.py
done
```

`looptest.py` drives the search tool loop against a scripted upstream -- no
network, no model -- covering two calls in one round, arguments fragmented
mid-word, a failed search, an unknown tool name, and a repeated query. It exists
because the loop once accumulated tool-call deltas into one dict while exporting
a different one: the answer came back as zero bytes and litellm, Flask and the
browser all reported success. Asserting on the wire is the only way that class of
bug fails loudly.

`thinktest.py` drives the thinking toggle through the real routes with a
scripted upstream: the cache scrubber is checked against the markers the generator
actually yields (recovered from the syntax tree, never hand-copied), the shared store
is shown to refuse thinking answers on both doors, and a thinking-on visitor is shown
not to be handed a row cached while thinking was off. It exists because the emitter
and the scrubber once used two different marker vocabularies: the scrub matched
nothing, chain-of-thought was stored verbatim and replayed as answer prose, and
nothing rendered wrongly enough for any earlier layer to notice.

Suites read the committed `ai_answers.py` by default, so a green run is a green
run about what ships. `SXA_PLUGIN=/path/to/candidate.py` points them at a build
you have not promoted yet.

Worth reading before you write a new test, because each of these produced a
false green once:

- Assert against the delivered bytes, not the fragment you spliced. Doubled braces
  in a single-brace string delivered CSS the parser dropped, while every
  element-level assertion still passed.
- Escape injected JSON the way the plugin's `safe_json` does (`<`, `>`, `&` to
  unicode escapes). A harness using raw `JSON.stringify` renders a page the server
  cannot produce, which turns every XSS assertion into a test of the harness.
- A clamped `-webkit-box` computes to `display: flow-root` in Chrome, not
  `-webkit-box`. Assert `-webkit-line-clamp === '2'` plus rendered height.
- `page.evaluate` must return primitives; a returned Element is serialised and its
  `.style` does not survive the trip, so reading it silently yields `undefined`.
- Do not sample a stream by "some text appeared". Wait for the blinking cursor to
  disappear and the text length to hold across three samples, or you grade a
  half-written answer and conclude a working build renders nothing.
- Gate assertions on their precondition. An answer that cited nothing yields zero
  badges, so the badge suite must skip rather than pass on an empty set.
- When testing through a route, assert which module owns it. Importing
  `searx.webapp` registers the *deployed* plugin, so a probe that posts to
  `/ai-stream` after that import measures the installed file no matter which path
  it loaded -- a whole round of A/B results said "no change" because of this.
  Register the module under test yourself and assert `view.__module__`.
- Script the fake transport by request shape, not by call count. The capability
  probe and the stream share one connection; counting requests let the probe
  consume the first round's scripted reply, which looked exactly like a tool loop
  that refused to iterate.

## Limitations

- The answer is grounded only on results the reader's search returned. The plugin
  does not currently let the model search for itself.
- Cached rows hold answer **text only**. Citation URLs are resolved from the live
  page each time, deliberately: persisting caller-supplied URLs would let anyone
  with a valid token poison what `[3]` links to for every later reader.
- `/ai-stream` and `/ai-auxiliary-search` require an HMAC token minted from
  `server.secret_key`. A leave `server.secret_key` at the default
  `ultrasecretkey` and the plugin logs a warning -- tokens are then forgeable.
- Engine availability is a real dependency. Rate-limited engines return pages with
  no organic results, which the card handles by degrading to plain prose with
  literal `[n]` markers -- correct, but visibly different from a normal page.
