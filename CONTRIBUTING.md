# Contributing

The plugin is a Python package, not a generated single file. Read this before
changing anything, because the two failure modes that cost the most time here are
invisible to a normal review: an edit that lands in the wrong module, and a test
that is green without asserting anything.

## Layout

`super_ai_overview/` is the source of truth; there is no build step.

| Module | Contents |
| --- | --- |
| `__init__.py` | `logger` and the lazy `SXNGPlugin` export |
| `constants.py` | plugin defaults, system prompt, provider presets |
| `http.py` | upstream connection and non-streaming chat completion |
| `research.py` | the native `web_search` tool loop and research-span scrubbers |
| `cache.py` | the SQLite answer cache |
| `reasoning.py` | thinking-effort mapping and reasoning-span scrubbing |
| `config.py` | environment parsing (`ConfigMixin`) |
| `preferences.py` | the thinking-effort row on `/preferences` |
| `routes.py` | the HTTP routes (`RoutesMixin`) |
| `search.py` | context assembly and the answer card (`SearchMixin`) |
| `plugin.py` | `SXNGPlugin`, composed from the mixins |
| `assets/` | the browser CSS/HTML/JS files and their loader |
| `schema.sql` | SQLite answer-cache schema loaded by `cache.py` |

The plugin class is assembled from mixins; no mixin defines `__init__`, so the
constructor resolves to `Plugin.__init__` through the MRO. A mixin's methods see
only its own module globals, so a helper shared across mixins must be imported by
the module that calls it -- do not rely on another mixin's namespace.

## Editing the embedded assets

Browser code lives in dedicated files under `assets/`: `card.css`, `card.html`,
`interactive.css`, `interactive.html`, `citation_helper.js`, `interactive.js`,
`frontend.js`, `hide_native.js` and `stream_body.js`. `assets/__init__.py` reads
them at import time, and `tests/parts.mjs` reads the same files for its fixtures.

- `search.py` fills every `__TOKEN__` placeholder once through
  `_fill_template()`. Source files use normal single-brace CSS and JavaScript;
  there is no doubled-brace escaping layer, and replacing one token cannot rewrite
  text already injected by another.
- Keep the placeholders in the asset files and the `js_tokens` / `card_tokens`
  mappings in `search.py` in sync. A token typo or missing entry ships the literal
  `__TOKEN__` in the page. `assets/citation_helper.js` has its own quoted
  `"__CITE_REASON__"` placeholder, filled before the helper is injected.

Use an editor or a Python script, not `sed`, for content containing `/` or
backticks.

## Test

```bash
npm install          # jsdom, puppeteer, markdown-it, marked
npm run test         # 20 deterministic suites, no instance required
npm run test:py      # host unit tests (cache layer, reasoning-flag request body, config parsing)
```

Python quality gates (configuration is in `pyproject.toml`):

```bash
ruff format --check super_ai_overview tests/python
ruff check super_ai_overview tests/python
uvx --from mypy mypy
```

The suites need no SearXNG running: each builds a page from the package's own
asset files or starts its own localhost server. `markdown-it` and `marked`
are **oracles only** -- they exist to check our renderer against a reference
implementation, and nothing imports them at runtime.

Suites read the package sources by default, so a green run is a green run about
what ships. `SXA_PKG=/path/to/root` points them at a checkout root containing
`super_ai_overview/`.

Run one suite with `node tests/run-all.mjs cite`. Each suite prints its own tally,
and `run-all.mjs` fails a suite that exits zero having asserted nothing.

### Container suites

Five further suites import the package as a module, so they run inside the
container where `searx`, `flask` and `flask_babel` exist:

```bash
for t in unit looptest thinktest cachetest flagtest; do
  docker cp tests/python/$t.py searxng:/tmp/$t.py
done
docker exec searxng mkdir -p /tmp/candidate
docker cp super_ai_overview searxng:/tmp/candidate/
for t in unit looptest thinktest cachetest flagtest; do
  docker exec -u searxng -e PYTHONPATH=/usr/local/searxng searxng \
    /usr/local/searxng/.venv/bin/python3 /tmp/$t.py /tmp/candidate
done
```

Each suite takes the import root as its first argument. The container's `/tmp` is
not the host's, and a `docker compose up -d --force-recreate` empties it -- copy
both the suites and the candidate again after a recreate, or the runs fail with
"can't open file" on a perfectly good package.

`looptest.py` drives the search tool loop against a scripted upstream -- no
network, no model -- covering two calls in one round, arguments fragmented
mid-word, a failed search, an unknown tool name, and a repeated query. It exists
because the loop once accumulated tool-call deltas into one dict while exporting
a different one: the answer came back as zero bytes and litellm, Flask and the
browser all reported success. Asserting on the wire is the only way that class of
bug fails loudly.

`thinktest.py` drives the thinking toggle through the real routes with a
scripted upstream: the cache scrubber is checked against the markers the generator
actually yields (recovered from the package syntax tree, never hand-copied), the
shared store is shown to refuse thinking answers on both doors, and a thinking-on
visitor is shown not to be handed a row cached while thinking was off. It exists
because the emitter and the scrubber once used two different marker vocabularies:
the scrub matched nothing, chain-of-thought was stored verbatim and replayed as
answer prose, and nothing rendered wrongly enough for any earlier layer to notice.

### Verify before you trust a green

Each of these produced a false green once, so read them before writing a test:

- Assert against the delivered bytes, not the fragment you spliced. Template
  escaping drift once delivered CSS the browser parser dropped, while every
  element-level assertion still passed.
- Escape injected JSON the way the plugin's `safe_json` does (`<`, `>`, `&` to
  unicode escapes). A harness using raw `JSON.stringify` renders a page the server
  cannot produce, which turns every XSS assertion into a test of the harness.
- A clamped `-webkit-box` computes to `display: flow-root` in Chrome, not
  `-webkit-box`. Assert `-webkit-line-clamp === '2'` plus rendered height.
- `page.evaluate` must return primitives; a returned Element is serialised and its
  `.style` does not survive the trip, so reading it silently yields `undefined`.
- `page.evaluate` also *serialises the function*, so a captured closure variable is
  `undefined` inside the page. Pass values as arguments, and never let a `.catch`
  return the same value a legitimate failure returns -- a swallowed
  `ReferenceError` then looks like a slow test rather than a broken one.
- Do not sample a stream by "some text appeared". Wait for the blinking cursor to
  disappear and the text length to hold across three samples, or you grade a
  half-written answer and conclude a working build renders nothing.
- Gate assertions on their precondition. An answer that cited nothing yields zero
  badges, so the badge suite must skip rather than pass on an empty set.
- Size a fixture like the thing it imitates. A 1x1 favicon made every geometry
  assertion pass while an in-flow `<img>` sized the disc from its content: a real
  48px icon grew the pill to 50px on a 23px line. An icon with no intrinsic size
  cannot push a box, so it cannot prove a box was pushed.
- Computed style cannot tell you what *paints*. A box-level `opacity` faded the
  favicon to grey (`rgb(163,163,165)` for a pure-red icon) while `opacity`,
  `background` and every rect read exactly as intended. Screenshot the element's
  own clip and sample the centre pixel; and keep the mute on a pseudo-element
  layer, since box opacity multiplies into everything inside it.
- Check the served fixture's own colour before trusting a pixel assertion about
  it. `naturalWidth === 1` proves a decode, not a paint: a malformed payload
  reports a real size while rendering transparent, and then "the icon is there"
  and "the icon is missing" return identical numbers.
- Choose a test target from the population you are about to measure. A live probe
  that starved "the second `/favicon_proxy` authority seen on the wire" was
  starving SearXNG's own result-list icons, so the placeholder group graded an
  empty set while reporting a successful starve. Ask the DOM which hosts a pill
  actually owns.
- A hover assertion must survive the overlay that legitimately covers the
  target. The card starts collapsed with a full-width `Show more` button painted
  over the answer, so `elementFromPoint` on the badge returned that button and
  the menu never opened: the suite blamed the menu. Expand first, then assert
  `elementFromPoint` returns the badge before trusting the hover.
- Resolve a layout reference from outside the component. Measuring a pill's
  "line" from `btn.parentElement` reads the pill's own shrunk font (12.92px) and
  declares an 18.63px badge too tall; a list item has no `.sxng-md-p` at all, so
  paragraph-only coverage hides it. Walk ancestors for one whose line box can
  actually contain the chip.
- A helper that throws aborts every later group, which reads as those groups
  passing. Screenshotting a collapsed (zero-width) disc threw out of the suite
  and made four groups look green that had never run. Return a failed sample and
  assert on it.
- When testing through a route, assert which module owns it. Importing
  `searx.webapp` registers the *deployed* plugin, so a probe that posts to
  `/super-ai-overview/stream` after that import measures the installed package no matter which path
  it loaded -- a whole round of A/B results said "no change" because of this.
  Register the module under test yourself and assert `view.__module__`.
- Script the fake transport by request shape, not by call count. The capability
  probe and the stream share one connection; counting requests let the probe
  consume the first round's scripted reply, which looked exactly like a tool loop
  that refused to iterate.
- Extract shared strings from the package sources instead of restating them. `parts.mjs`
  derives `interactive_js_complete` by regex from source; pinning an old spelling
  exercises a path production no longer runs and passes either way.
- Never index a captured request log by position. The cached path issues no initial
  stream request, so every index shifts between a cold and a warm run. Look
  requests up by content.
- A mutation harness that rewrites the package sources must restore every file on
  every exit path. A killed run otherwise leaves a mutant behind, and the next run
  certifies the mutant as the good baseline.
- Prove a test can fail both ways. Delete the line it claims to cover and confirm
  the suite goes red; an assertion that survives its own subject is decoration.

## Deprecating an environment variable

There are no deprecation shims. The plugin is deployed from this repository by its
one operator, so a renamed variable is simply renamed: the old name stops working
and the env file is updated in the same change. Do not add a compatibility read for
a name nobody is running -- it makes two spellings mean one thing, and the tests
then have to cover a configuration that cannot exist.
