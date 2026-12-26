# Super AI Overview for SearXNG

A SearXNG plugin package that renders an AI answer card on search results: a streamed answer from an OpenAI-compatible endpoint or Google Gemini, a self-contained markdown renderer, citation pills that collapse `[1][5]` into a leading favicon, the source's domain and a `+N` count, a server-side answer cache, one action pill per answer that folds the model's reasoning and self-directed searches into a single timeline, and an optional tool loop that lets the model search the instance itself when the page's results fall short.

The plugin is a Python package with no dependencies beyond SearXNG itself. Drop the directory in, register the package in SearXNG's `settings.yml`, point the environment variables at your gateway, and it registers its own routes. `super_ai_overview/` is the source of truth; there is no build step.

<p align="center">
  <img src="docs/desktop-collapsed.png" width="49%" alt="Desktop: AI Overview collapsed with a Show more button">
  <img src="docs/desktop-expanded.png" width="49%" alt="Desktop: AI Overview expanded with one user response and one LLM reply">
</p>
<p align="center">
  <img src="docs/mobile-collapsed.png" width="32%" alt="Mobile: AI Overview collapsed with a Show more button">
  <img src="docs/mobile-expanded.png" width="32%" alt="Mobile: AI Overview expanded with one user response and one LLM reply">
</p>

```
plugins/super_ai_overview/  ->  /usr/local/searxng/searx/plugins/super_ai_overview/   (ro)
```

## Quick start

Mount the package and register it in your SearXNG `settings.yml`:

```yaml
# docker-compose.yml
services:
    searxng:
        volumes:
            - ./plugins/super_ai_overview:/usr/local/searxng/searx/plugins/super_ai_overview:ro
        env_file:
            - ./super-ai-overview.env # 0600; holds the gateway key
```

```yaml
# settings.yml: add this to your existing SearXNG settings
plugins:
    searx.plugins.super_ai_overview.SXNGPlugin:
        active: true
```

If your configuration uses `use_default_settings: true`, a top-level `plugins:` key still replaces SearXNG's default plugin map; keep any built-in plugins you rely on in that map.

```bash
# super-ai-overview.env
LLM_PROVIDER=openai
LLM_URL=https://your-gateway/v1/chat/completions
LLM_MODEL=your-model
LLM_KEY=***
LLM_MAX_RESPONSE_TOKENS=8192
```

Recreate the container (`docker compose up -d --force-recreate searxng`). The plugin registers its `after_request` hook and three routes during SearXNG's startup initialization, so a restart is not optional.

Confirm it is actually loaded rather than trusting the volume mount -- the plugin's own row appearing on `/preferences` is the only reliable signal:

```bash
curl -s localhost:8080/preferences | grep -c plugin_labelledbysuper_ai_overview   # -> 1
```

`use_default_settings: true` does not exempt a custom plugin from the `plugins:` list above; without that entry the plugin is never imported and the row never appears.

## How it works

The answer is generated from the results of the search the reader already ran. `post_search` takes one slice of the ordered results and derives both the URL list and the per-source citation metadata from that same slice, so `sources[i]` describes `urls[i]` by construction rather than by two code paths agreeing to keep them in step.

The answer streams as plain-text chunks over `POST /super-ai-overview/stream`, served with `text/event-stream` headers and no SSE `data:` framing. The browser renders it incrementally: `renderMarkdown` is a small block+inline parser, and the streaming path commits one line at a time while holding open constructs (a fence, a table header) until they settle.

`GET /super-ai-overview/cached-answer` serves a stored answer so a repeated question costs a SQLite lookup instead of a model call.

### What a citation pill shows

A pill is the leading source's favicon, then its domain, then `+N` for the extra sources behind the badge. The favicon is a full-height disc flush against the pill's left border: because the pill rounds to `999px`, its left cap _is_ a semicircle of half the pill's height, so a disc of that height sitting at the inside of the border is concentric with the cap and reads as the pill clipping the icon into a circle. The disc takes its height from the pill's own line (`align-self: stretch` plus a block margin that cancels the pill's padding) rather than from the image's intrinsic size, so a 48px favicon cannot grow the pill past one line-height, and the icon is absolutely positioned so it never contributes size at all.

A source with no favicon -- resolver unset, unknown host, or a failed request -- gets a plain disc in exactly the same place, painted with the ink the old numeric dot used, so a missing icon looks intentional rather than broken. The unresolved badge (`unknown`, nothing to cite) mutes that disc further and fires no request: it has no host to look up, and an `<img>` there would be one signed-proxy lookup per marker on a page whose engines returned nothing.

### When the results are not enough

On the OpenAI-compatible path, with `LLM_SELF_WEB_SEARCH_TOOL=true`, the answer request advertises one `web_search` tool. If the model calls it, the plugin runs the search through SearXNG's own `SearchWithPlugins` path using the visitor's enabled engines, SearXNG's rate limits, and categories drawn from `LLM_TABS`, intersected with the instance's available engine categories, rather than the current tab. It appends the results as tool replies and asks again. Citation numbering continues across rounds, so a fetched source becomes `[12]` rather than a second `[3]`, and URLs the page already cites are excluded from the results. Gemini's streaming path does not use this tool loop.

While it works, the card shows a rung reading `Researching: <query>`, which becomes `Researched: <query>` once sources arrive and lists the added hosts in its body. The span opens _before_ the search, not after: a spinner that does not say what it is looking for is indistinguishable from a hang.

### What the action pill shows

Every action one answer takes -- each reasoning block, each self-directed search -- is a rung on ONE pill above that answer, not a card of its own. Four actions used to stack four disclosures and push the prose below the fold; they now occupy one line.

The header is the current action's status, so a stream reads `Thinking` -> `Thoughts` -> `Researching: <query>` -> ... and finishes as `Four actions completed in 12s`. One action leaves its own title there instead (`Thoughts`, with the elapsed time at the right) because a count of one is noise. Counts are spelled through five and numeric after that, which keeps the title prose rather than a counter.

The rail is open while an action runs -- the point is to watch it work -- and closes when the answer's first line appears. Expanding it shows one node per action, its own label and duration, and its body: the chain of thought for a reasoning rung, the adopted hosts for a search. A search a stream abandoned mid-flight closes as `Search interrupted` rather than inheriting `Thoughts`, which would report a reasoning block that never ran and hide a search that never returned.

That open/close behaviour is the widget's opinion, and it retires the moment you click the header. Clicking mid-answer -- to watch a search you are waiting on, or to shut a rail the answer has already made irrelevant -- is honoured both ways and for good: the rail stays as you left it through the rest of the stream and through its end. Before this, the collapse ran once per line of prose, so expanding the pill while the model typed had it snap shut again on the next token.

Like the code card's language label, the header's title and elapsed time are CSS generated content, and the whole pill is skipped by the copy walker, so none of it can be pasted with the answer.

Native tool calling is required and verified, not assumed. A probe asks the endpoint to make a call and only counts a real `tool_calls` array as support; otherwise the feature stays off. There is no prompt-engineered fallback on purpose -- a model that was never trained to emit tool requests will hallucinate them, and the sources it then "found" were never fetched.

### Security posture

SearXNG ships **no Content-Security-Policy** on its search pages, so the inline renderer _is_ the XSS boundary -- there is no second layer behind it. Two rules hold there:

- Answer content never touches `innerHTML`. Nodes are built with `createElement` and populated through `textContent`.
- Link targets pass an allow-list (`SAFE_HREF`: `https?://` and `mailto:`). Anything else renders as literal text, including citation links whose URLs came from a search engine.

Favicons are signed `/favicon_proxy?authority=...&h=...` URLs minted server-side. They are not base64 data URLs: SearXNG's cache holds icon blobs up to 40 KB each, so inlining twenty cited sources would add hundreds of kilobytes to every search page. A tampered signature is refused by the proxy route.

## Environment

Booleans accept `true/1/yes/on`. See [`docs/ENVIRONMENT.md`](docs/ENVIRONMENT.md) for the full reference with defaults and interactions.

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `(unset)` | Selects a URL/model preset: `openai`, `openrouter`, `ollama`, `localai`, `lmstudio`, `gemini`, `azure`, `huggingface`; inferred from `LLM_URL` when omitted. Unset with no URL leaves the plugin inactive. |
| `LLM_URL` | preset | Full endpoint URL (overrides the provider's preset; `azure` has none) |
| `LLM_MODEL` | preset | Model name |
| `LLM_KEY` | `""` | Gateway key (sent as `Authorization: Bearer`; `api-key` header for Azure; `key=` query parameter for Gemini) |
| `LLM_MAX_RESPONSE_TOKENS` | `8192` | Cap on **one generated response**: `max_tokens` on OpenAI-compatible endpoints; Gemini uses `maxOutputTokens = min(4 × value, 8192)`. Not a context window |
| `LLM_TEMPERATURE` | `1.0` | Sampling temperature |
| `LLM_EXTRA_BODY` | `{}` | JSON merged into each OpenAI-compatible request body (not Gemini) |
| `LLM_QUESTION_MARK_REQUIRED` | `false` | Only answer questions |
| `LLM_HIDE_NATIVE_ANSWERS` | `true` | Hide SearXNG's own answer box |
| `LLM_COLLAPSED` | `true` | Start the card collapsed |
| `LLM_TABS` | `general,science,it,news` | Tabs the card appears on |
| `LLM_MAX_RESULTS_IN_CONTEXT` | `30` | Search results put into the prompt (each snippet capped at 800 characters) |
| `LLM_THINKING_EFFORT` | `low` | How much the model may reason: `unset`, `none`, `low`, `medium`, `high` |
| `LLM_CACHE_ENABLED` | `true` | Server-side answer cache |
| `LLM_CACHE_TTL_DAYS` | `3` | Entry lifetime |
| `LLM_CACHE_MAX` | `5000` | Row cap, so an unattended instance cannot grow the file forever |
| `LLM_CACHE_DIR` | data path | Override the cache directory |
| `LLM_SELF_WEB_SEARCH_TOOL` | `true` | Let the model search this instance via native tool calling (OpenAI-compatible path only) |
| `LLM_MAX_CONSECUTIVE_TOOL_CALLS` | `5` | Searches one answer may execute (clamped 1-6) |

Three interactions worth knowing before you tune anything:

- **On the OpenAI-compatible path, reasoning is billed out of `LLM_MAX_RESPONSE_TOKENS`, which is why that default is generous.** It is the only token budget there is, so thinking competes with the answer for the same pool. Measured against a live router, enabling it dropped answer length from ~3.5k characters to as low as 0.4k, and a truncated answer ends `finish_reason=length` -- which the cache then refuses to store, so you pay for the truncation on every reload.
- **`LLM_THINKING_EFFORT` is the only dedicated thinking switch.** `none` sends `reasoning_effort=none` plus `chat_template_kwargs.enable_thinking=false`; `low`/`medium`/`high` strip those keys, set `reasoning_effort` to the level, and set `chat_template_kwargs.enable_thinking=true`; `unset` touches nothing, leaving `LLM_EXTRA_BODY` in charge. Visitors can override it per browser from the preferences page: a fresh browser shows **Server default** and inherits this value, while an explicit level changes only what the upstream is asked for. Reasoning spans are stripped before anything is stored, so one visitor's chain of thought cannot be replayed into another's answer, and picking a level costs nobody their cache hits.
- Thinking is only claimed for OpenAI-compatible endpoints. Gemini's streaming envelope is a different shape and is deliberately not covered.

## Contributing

`super_ai_overview/` is the package source and is edited directly; there is no generated artifact and no build step. The test suites run without a SearXNG instance. The module map, the container test drivers, and the list of harness traps that each produced a false green once live in [`CONTRIBUTING.md`](CONTRIBUTING.md).

```bash
npm install && npm run test     # 20 deterministic suites
npm run test:py                 # host unit tests
```

## Screenshots

`docs/*.png` are generated from synthetic data (a fake answer route, a fake streamed follow-up, and generated placeholder favicons; never a live instance). After card or styling changes, regenerate them:

```bash
npm run screenshots
```

The harness uses Puppeteer and the repo's installed browser; run `npx puppeteer browsers install chrome` if it is missing.

## Limitations

- Cached rows hold answer **text only**. Citation URLs are resolved from the live page each time, deliberately: persisting caller-supplied URLs would let anyone with a valid token poison what `[3]` links to for every later reader. The consequence is that a replayed answer can cite indices the page no longer has, and those render as placeholder pills rather than links.
- The `/super-ai-overview/stream`, `/super-ai-overview/cached-answer`, and `/super-ai-overview/auxiliary-search` endpoints require an HMAC token minted from `server.secret_key`. Leave `server.secret_key` at the default `ultrasecretkey` and the plugin logs a warning -- tokens are then forgeable.
- Engine availability is a real dependency. When rate limits leave a page with no organic results, the model has nothing to cite. Those markers are no longer printed as raw `[1][2]` text: each becomes a muted placeholder pill reading `unknown` whose hover menu says the search returned no source, and names the engine failure when SearXNG recorded one (`wikipedia: HTTP 429`). The claim keeps its affordance; the markup noise is gone.
- Two citation shapes stay unmerged on purpose, because merging them would delete characters the reader can see: markers separated by prose (`sells 5% [1], ships 10% [2]`), and markers separated by a semicolon, an em dash, or parentheses. Everything a reader cannot see is chrome and does merge -- whitespace, a lone comma (`[5], [22]`), and emphasis wrappers holding nothing but a badge (`**[1]** **[2]**`). Across 59 real answers the comma was the only separator that occurred at all, and it accounted for every back-to-back pair the old build produced. A bold pair renders as `(a.com) (b.com)` because the badge is itself pill-shaped, so that is the likely source of the doubled-parenthesis shape; it does not appear in the corpus, so it is inferred rather than seen.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
