import json, os, logging, base64, time, hashlib, codecs, re, http.client, ssl, hmac
import sqlite3, threading, typing
from urllib.parse import urlparse
from searx import network
try:
    from searx.network import get_network
except ImportError:
    get_network = None
from flask import Response, request, abort, jsonify
from searx.plugins import Plugin, PluginInfo
from searx.result_types import EngineResults
from searx import settings
from flask_babel import gettext
from markupsafe import Markup

logger = logging.getLogger(__name__)

TOKEN_EXPIRY_SEC = 3600
STREAM_CHUNK_SIZE = 512
STREAM_TIMEOUT_SEC = 60

# Server-side answer cache defaults.  A generated answer is kept for three days
# so re-running the same search costs a sqlite lookup instead of a model call.
# The row cap only exists so an unattended instance cannot grow the file forever.
CACHE_TTL_DAYS_DEFAULT = 3
CACHE_MAX_ROWS_DEFAULT = 5000

# The plugin's own upstream-failure notice.  A response carrying it is a
# transient error and must not be pinned to a query for the whole TTL.
ERROR_MARKER = "\u26a0\ufe0f"

def _get_streaming_connection(url: str):
    parsed = urlparse(url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    path = parsed.path + ('?' + parsed.query if parsed.query else '')
    
    verify_ssl = True
    if get_network is not None:
        try:
            net = get_network()
            verify_ssl = getattr(net, 'verify', True)
        except Exception:
            pass
    
    if parsed.scheme == 'https':
        ctx = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()
        conn = http.client.HTTPSConnection(host, port, timeout=STREAM_TIMEOUT_SEC, context=ctx)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=STREAM_TIMEOUT_SEC)
    
    return conn, path



# ---------------------------------------------------------------------------
# Self-directed web search
#
# When the answer is thin the model may ask to search, and we run that search
# through SearXNG itself rather than a third-party API: the engines, their
# rate limits, the preferences the visitor actually chose, and the result
# normalisation are already here, and routing "look this up" back out to the
# open web through a separate vendor would make the plugin the only reason the
# instance has an account with them.
#
# Tool calling is native or nothing. A model that was never trained to emit
# structured tool requests will happily *role-play* one -- an emulated block is
# indistinguishable from a real request, so it would be parsed, and a bogus
# "answer" would be built on results nobody asked for. So the feature is gated
# on a probe against the configured endpoint (see _tool_support) and stays off
# when that probe does not come back with a real tool_calls finish.
# ---------------------------------------------------------------------------

WEB_SEARCH_TOOL_NAME = 'web_search'

# Delimiters of a server-authored control span inside the answer stream. Built
# by concatenation, and matched by these same names on both sides, because a
# literal typed twice in two languages is a literal that drifts.
RESEARCH_OPEN_TOKEN = '[[' + 'sxng_research' + ']]'
RESEARCH_CLOSE_TOKEN = '[[' + '/sxng_research' + ']]'
_RESEARCH_SPAN_RE = re.compile(
    re.escape(RESEARCH_OPEN_TOKEN) + r'.*?' + re.escape(RESEARCH_CLOSE_TOKEN),
    re.DOTALL,
)

# Containment, not tidiness. This loop runs inside the streaming generator, and
# granian serves the response from one of a handful of blocking threads: a model
# that keeps asking to search, or an engine that stalls, pins a worker for as long
# as it is allowed to. These limits are what make that bounded; the numbers are
# generous because the honest failure mode of cutting a search short is a worse
# answer, not an error.
#
# Two limits, because they bound different things and a model can blow either
# alone. LLM_MAX_CONSECUTIVE_TOOL_CALLS bounds SEARCHES EXECUTED -- what its name
# promises. It cannot bound that alone: a model may answer one round with four
# parallel calls, so rounds need their own ceiling, and a model that repeats an
# already-searched query executes nothing and so cannot be stopped by the call
# budget. WEB_SEARCH_MAX_ROUNDS_CAP is that backstop: invisible in normal use,
# and the only thing between a stubborn model and a held serving thread.
WEB_SEARCH_BUDGET_SEC = 25.0
WEB_SEARCH_MAX_CALLS_DEFAULT = 5
WEB_SEARCH_MAX_CALLS_CAP = 6
WEB_SEARCH_MAX_ROUNDS_CAP = 6
WEB_SEARCH_QUERY_CHARS = 200
WEB_SEARCH_RESULTS_PER_ROUND = 6
WEB_SEARCH_PROBE_TIMEOUT_SEC = 12.0

# Per-search ceiling handed to SearchQuery.timeout_limit, and the reason the
# feature is affordable at all: unbounded, one search measured 30.0s on a
# four-tab instance while returning barely more than the 2.0s version (423 vs
# 411 results). It runs inside the response generator, so every second here is a
# second a granian blocking thread is not serving anyone else.
WEB_SEARCH_TIMEOUT_LIMIT_SEC = 3.0

WEB_SEARCH_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": WEB_SEARCH_TOOL_NAME,
        "description": (
            "Search the web with this SearXNG instance. Use it when the supplied "
            "results do not cover the question, or when you need a fact you are "
            "not certain about. Returns numbered sources you can cite."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query. Search for one thing at a time.",
                },
            },
            "required": ["query"],
        },
    },
}

WEB_SEARCH_SYSTEM_NOTE = (
    "TOOL: you may call `{tool}` to search this SearXNG instance. Use it "
    "whenever the supplied sources do not fully answer the question, or when a "
    "fact depends on something recent that the sources do not establish. Call "
    "it as often as you need, one distinct query per call, then answer from the "
    "combined sources.\n"
    # The override is the point of this clause. The base instruction set ends
    # with "if sources are insufficient, respond with 'Insufficient information
    # to answer.'", and a model holding a tool and that rule will take the
    # escape hatch: measured on the live router, a thin context produced the
    # refusal and zero searches, so the feature was present, enabled, probed as
    # supported, and never used. The refusal must be explicitly unavailable
    # while a search is one call away.
    "While `{tool}` is available, the reply 'Insufficient information to "
    "answer' is not permitted: search first, and only say what you could not "
    "establish after searching.\n"
    "Cite every claim with [n] using the numbers shown. Numbers continue across "
    "calls, so a source returned by a search is cited by the number it was "
    "given, not by restarting at 1."
).format(tool=WEB_SEARCH_TOOL_NAME)

# Appended as a final user turn when the loop runs out of rounds. Without it the
# last request is a transcript that ends with tool results and no instruction,
# which some routers read as an invitation to call the tool again -- and on the
# round that forbids the call, that leaves nothing to stream. Naming the limit in
# the sentence keeps the model from trying: it is told to answer from what it
# already has, not merely to answer.
FINAL_NUDGE = ("You have reached the search limit. Answer now, in full, from the "
               "sources already provided, citing each claim with its [n]. Do not "
               "call any tool.")

# A single dict per process, not per request: the probe costs a full completion,
# and the endpoint does not change capability between two visitors' questions.
# Keyed by everything that could change the answer -- a router that fronts two
# models with different training must not inherit one model's verdict.
_TOOL_SUPPORT_CACHE: dict = {}


class _CapturedRequest:
    """A real WSGI request, usable after Flask has torn the context down.

    SearXNG's own ``SearchWithPlugins`` calls ``request._get_current_object()``
    for exactly this reason, but it needs the *proxy* to call it on. A generator
    does not have a proxy any more -- Flask exits the request context before it
    consumes a streaming response -- so the route captures the real object early
    and hands this wrapper around, whose only job is to answer that one call.
    """

    __slots__ = ('_request',)

    def __init__(self, request_obj):
        self._request = request_obj

    def _get_current_object(self):
        return self._request

    def __getattr__(self, name):
        # Reached only when normal lookup fails, including a lookup of _request
        # itself during construction or unpickling -- which would recurse forever.
        if name == '_request':
            raise AttributeError(name)
        return getattr(self._request, name)


def strip_research_spans(text):
    """Remove research control spans so they never reach a cache row.

    A research span carries a query and the sources we fetched -- machine
    furniture, not answer text. Stored verbatim it would replay "Researching:
    ..." as part of the answer on every cache hit, and the citation indices it
    reports would no longer line up with the sources the page has.

    Mirrors strip_reasoning_spans, including the two halves that make it safe
    against a truncated stream: an unterminated span drops everything after its
    opening marker, and a stray closing marker is dropped.
    """
    if not text:
        return ''
    if RESEARCH_OPEN_TOKEN not in text and RESEARCH_CLOSE_TOKEN not in text:
        return text
    out = _RESEARCH_SPAN_RE.sub('', text)
    open_at = out.find(RESEARCH_OPEN_TOKEN)
    if open_at != -1:
        out = out[:open_at]
    return out.replace(RESEARCH_CLOSE_TOKEN, '')


def defang_research_tokens(text):
    """Excise control tokens from anything we are about to put in the stream.

    Two untrusted sources reach the answer body: a searched page, whose title and
    snippet are whatever a remote server published, and the model itself, which a
    prompt-injected page can steer into emitting our own delimiters. Either could
    otherwise close a research span early, open a bogus one, or -- since the
    client's research machine runs first -- swallow the remainder of a real answer
    into a disclosure that never closes.

    Removal, iterated to a fixed point. A single pass is not enough and the
    reason is worth stating, because it is the classic filter-bypass shape:
    deleting an occurrence can put the characters that surrounded it next to
    each other, and those may spell the very token that was just removed
    ("<tok>" + "<tok>" collapses back to "<tok>" once the middle one goes). So
    each pass is checked and repeated until the text stops changing -- which it
    must, since every pass that alters the string makes it strictly shorter.
    """
    if not isinstance(text, str) or not text:
        return text
    for _ in range(8):
        cleaned = text.replace(RESEARCH_OPEN_TOKEN, '').replace(RESEARCH_CLOSE_TOKEN, '')
        if cleaned == text:
            return text
        text = cleaned
    # Unreachable for any real input; returned rather than looped on forever so a
    # pathological string degrades to an unrendered marker instead of hanging a
    # streaming worker.
    return text


def _defang_sources(sources):
    """Same excision for the source rows, which carry remote strings."""
    clean = []
    for row in sources if isinstance(sources, list) else []:
        if not isinstance(row, dict):
            continue
        clean.append({k: defang_research_tokens(v) if isinstance(v, str) else v
                      for k, v in row.items()})
    return clean


def _tool_support(plugin):
    """Does the configured endpoint honour native tool calling?

    Returns True only on positive evidence: a 200 whose message carries a
    non-empty ``tool_calls``. Anything else -- a 400 from a router that rejects
    the ``tools`` field, a 200 that ignores it and writes prose instead, a
    timeout -- means False, which leaves the answer to the plain path. A
    deployment that cannot search is a worse outcome than one that cannot
    search, and unlike a visible error this failure costs nothing.
    """
    key = (plugin.endpoint_url, plugin.model, plugin.provider,
           hashlib.sha256((plugin.api_key or '').encode('utf-8')).hexdigest()[:16])
    cached = _TOOL_SUPPORT_CACHE.get(key)
    if cached is not None:
        return cached

    supported = False
    try:
        payload = {
            "model": plugin.model,
            "messages": [{
                "role": "user",
                "content": ("What is the current population of Tokyo? You must "
                            "use the web_search tool to look it up before "
                            "answering; do not answer from memory."),
            }],
            "stream": False,
            "max_tokens": 64,
            "temperature": 0.0,
            "tools": [WEB_SEARCH_TOOL_SCHEMA],
            "tool_choice": "auto",
        }
        payload.update(reasoning_request_body(plugin.extra_body, False))
        obj = _post_chat_completion(plugin, payload, WEB_SEARCH_PROBE_TIMEOUT_SEC)
        if isinstance(obj, dict):
            choices = obj.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                message = choices[0].get("message")
                if isinstance(message, dict):
                    calls = message.get("tool_calls")
                    supported = isinstance(calls, list) and len(calls) > 0
    except Exception as exc:  # noqa: BLE001 -- absence of evidence, not an error
        logger.debug(f"{PLUGIN_NAME}: tool support probe failed: {exc}")

    _TOOL_SUPPORT_CACHE[key] = supported
    logger.info(f"{PLUGIN_NAME}: native tool calling "
                f"{'supported' if supported else 'unavailable'} for {plugin.model}")
    return supported


def _post_chat_completion(plugin, body, timeout_sec):
    """One non-streaming chat completion, parsed, or None.

    Goes through the same http.client path the streaming generator uses rather
    than searx.network: the streaming half already owns that transport choice
    (SSL verification taken from the network layer, timeouts, proxies) and a
    second way to reach the same endpoint would mean two sets of behaviour to
    keep honest.
    """
    conn = None
    try:
        conn, path = _get_streaming_connection(plugin.endpoint_url)
        conn.timeout = timeout_sec
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "HTTP-Referer": "https://github.com/searxng/searxng",
            "X-Title": "SearXNG",
        }
        if plugin.provider == 'azure':
            headers['api-key'] = plugin.api_key
        else:
            headers['Authorization'] = f"Bearer {plugin.api_key}"
        conn.request("POST", path, body=json.dumps(body).encode('utf-8'), headers=headers)
        res = conn.getresponse()
        raw = res.read(262144)
        if res.status != 200:
            logger.debug(f"{PLUGIN_NAME}: tool probe upstream {res.status}: "
                         f"{raw[:200].decode('utf-8', errors='replace')}")
            return None
        return json.loads(raw.decode('utf-8', errors='replace'))
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"{PLUGIN_NAME}: tool probe transport error: {exc}")
        return None
    finally:
        if conn:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _normalise_search_query(raw):
    """Collapse whatever the model asked for into something worth searching.

    Models wrap queries in quotes, preface them with "Search for:", or hand back
    a whole sentence. None of that is a search query, and each variant costs an
    engine round-trip that will return nothing useful. Length is capped because
    an over-long query is a question, and questions are what got us here.
    """
    if not isinstance(raw, str):
        return ''
    query = raw.strip()
    for _ in range(2):
        query = query.strip()
        if len(query) >= 2 and query[0] == query[-1] and query[0] in ('"', "'", '`'):
            query = query[1:-1]
    query = re.sub(r'^(?:please\s+)?(?:search(?:\s+the\s+web)?\s+for\s+|look\s+up\s+|find\s+(?:out\s+)?(?:about\s+)?)',
                   '', query, flags=re.IGNORECASE).strip()
    query = re.sub(r'\s+', ' ', query)
    return query[:WEB_SEARCH_QUERY_CHARS]


def _run_self_search(plugin, query, request_obj, app_obj, lang, offset, exclude_urls):
    """Search through SearXNG itself and return ``(context, sources, count)``.

    Deliberately the same code path as /super-ai-overview/auxiliary-search -- SearchWithPlugins
    with the visitor's own disabled engines -- so a searched answer is built from
    the same normalised results the rest of the instance produces. Re-implementing
    against the public /search endpoint instead would bypass the visitor's
    preferences and put the plugin outside the limiter that protects the engines.

    ``request_obj`` and ``app_obj`` are what the route captured before streaming
    began; there is no Flask context left to look either of them up from here.

    Returns None when nothing came back, which the caller treats as "stop
    searching and answer with what you have".
    """
    if not query:
        return None
    if app_obj is None or request_obj is None:
        # Without a context to push, search() dies in
        # copy_current_request_context. Say so once rather than discovering it
        # through a stack trace on every question.
        logger.warning(f"{PLUGIN_NAME}: self-search needs a captured app/request; disabled")
        return None
    try:
        from searx.search import SearchWithPlugins
        from searx.search.models import SearchQuery
        from searx.query import RawTextQuery
        from searx.webadapter import get_engineref_from_category_list

        preferences = getattr(request_obj, 'preferences', None)
        disabled = preferences.engines.get_disabled() if preferences else []
        # LLM_TABS names the tabs the card renders on; this needs the categories
        # SearXNG actually has engines for, and the two namespaces only overlap by
        # luck. get_engineref_from_category_list does a bare categories[categ]
        # lookup, so one unknown name ("it", on an instance that has only
        # "general") raises KeyError and the whole search dies -- reported merely
        # as a warning with the feature silently never working. Intersect, and fall
        # back to general rather than to an empty engine list, which would search
        # nothing and return nothing.
        from searx.engines import categories as engine_categories
        category_list = [c for c in sorted(plugin.allowed_tabs) if c in engine_categories]
        if not category_list:
            category_list = ['general'] if 'general' in engine_categories else sorted(engine_categories)[:1]
        if not category_list:
            logger.warning(f"{PLUGIN_NAME}: self-search has no usable categories")
            return None

        rtq = RawTextQuery(query, disabled)
        enginerefs = get_engineref_from_category_list(category_list, disabled)

        # timeout_limit is not a nicety. Measured on this instance with the
        # plugin's four tabs (130 engines): with no limit the search takes 30.0s,
        # and the engines that fill that time contribute nothing -- at 2.0s the
        # same query returns 411 usable results against 423 at 30.0s. The slow
        # engines are slow and useless, and 30s inside the response generator
        # pins one of granian's four blocking threads for the whole visit.
        # (The field is timeout_limit; SearchQuery has no `timeout`, and passing
        # one raises TypeError inside search(), which the except below would
        # report as a merely failed search -- a feature silently never working.)
        search_query = SearchQuery(
            query=rtq.getQuery(),
            engineref_list=enginerefs,
            lang=lang or 'all',
            pageno=1,
            timeout_limit=WEB_SEARCH_TIMEOUT_LIMIT_SEC,
        )

        # A request context must be pushed, and this is the part that is easy to
        # get wrong: Search.search() calls flask.copy_current_request_context per
        # engine, which raises RuntimeError outright when no context is active --
        # and Flask has already dropped ours to start streaming the response. The
        # environ comes from the captured request, so the pushed context carries
        # the same cookies, headers and preferences the search would have seen on
        # the page, rather than a synthetic anonymous one that would search with
        # the visitor's engine choices lost.
        with app_obj.request_context(request_obj.environ):
            result_container = SearchWithPlugins(
                search_query, _CapturedRequest(request_obj), []).search()
            ordered = result_container.get_ordered_results()
            infoboxes_raw = getattr(result_container, 'infoboxes', []) or []
            answers_raw = getattr(result_container, 'answers', []) or []

        results, infoboxes, answers = plugin._parse_aux_results(
            ordered, infoboxes_raw, answers_raw)
    except Exception as exc:  # noqa: BLE001 -- a failed search is not a failed answer
        logger.warning(f"{PLUGIN_NAME}: self-search failed for {query!r}: {exc}")
        return None

    if exclude_urls:
        results = [r for r in results if (r.get('url') or '') not in exclude_urls]
    if not results:
        return None

    results = results[:WEB_SEARCH_RESULTS_PER_ROUND]
    context, urls = plugin._assemble_context(results, infoboxes, answers, offset)
    if not context or not urls:
        return None
    sources = plugin._citation_sources(results[:len(urls)])
    return context, sources, len(urls)

PLUGIN_NAME = "Super AI Overview"
DEFAULT_TABS = "general,science,it,news"

#: Defaults for the knobs an operator may leave unset.  Named rather than
#: inlined so the parse, its warning and the startup log cannot disagree about
#: what "the default" is.
MAX_RESPONSE_TOKENS_DEFAULT = 8192
TEMPERATURE_DEFAULT = 1.0
MAX_RESULTS_IN_CONTEXT_DEFAULT = 30
#: JSON merged into every upstream request body.  "{}" rather than "": an empty
#: string is not JSON, and treating it as such meant an unset variable and a
#: malformed one produced the same silent result.
EXTRA_BODY_DEFAULT = "{}"

# The answer instructions.
#
# A constant rather than an environment variable on purpose: this ~1.8 KB of prose
# decides answer quality, so it belongs with the program where a diff shows who
# changed it, not in an env file where it can drift between hosts and break on a
# shell-quoting accident. Edit it here.
#
# Adjacent literals below are one string -- Python concatenates them -- split
# only for line length.
SYSTEM_PROMPT = (
        "You are a direct, citation-accurate search synthesis engine that is providing an AI generated "
        "overview to a search engine query. All responses omit preamble, restating the question, background, "
        "hedges, transitions, and any introductory/concluding prose. First section: A SHORT, highly dense "
        "summary with **no markdown section header**. This is a direct/non-detailed answer that prefers "
        "joined clauses and telegraphic phrasing over full prose. You will dynamically determine the best way "
        "to represent this information **as brief as possible**. Depending on the context, typically consists "
        "of one or more of the following: \"Explain Like I Am 5\" paragraph (for complex topics or ideas), "
        "condensed list (comma separated), markdown table, markdown quote block, markdown inline/block code, "
        "or text with markdown hyperlink(s). Your goal is to keep this initial section short to prevent or "
        "reduce text from overflowing into a hypothetical \"Show More\" region (at approximately 7 lines). The "
        "proceeding additional (2+) sections are **optional**, contains descriptive information or details "
        "omitted from the first section. These proceeding sections are only generated if additional "
        "facts/details/information exist that can adjust/augment/improve/increase the reader's understanding; "
        "you can omit these sections if the first paragraph was completely sufficient at answering the user's "
        "query. Each additional section shall have a markdown formatted header and markdown formatted "
        "content. Cite one claim with one bracketed list: write `[3, 7]`, never `[3], [7]` and never `[3] [7]`. "
        "One bracket is the canonical form -- it survives copy-and-paste and a follow-up turn intact, and it "
        "still reads as one citation anywhere the page cannot merge markers for you. One claim, one bracket. "
        "Styling and layout rules above "
        "only applies to your first response. You have freedom to "
        "style your follow-up responses in any manner; typically follow-up response will follow "
        "conversational layout and use markdown when needed."
)

PROVIDER_PRESETS = {
    'openai':     {'url': 'https://api.openai.com/v1/chat/completions',       'model': 'gpt-4o-mini'},
    'openrouter': {'url': 'https://openrouter.ai/api/v1/chat/completions',    'model': 'google/gemma-3-27b-it:free'},
    'ollama':     {'url': 'http://localhost:11434/v1/chat/completions',       'model': 'llama3.2'},
    'localai':    {'url': 'http://localhost:8080/v1/chat/completions',        'model': 'gpt-4'},
    'lmstudio':   {'url': 'http://localhost:1234/v1/chat/completions',        'model': 'local-model'},
    'gemini':     {'url': 'https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent', 'model': 'gemma-3-27b-it'},
    'azure':      {'url': None,                                               'model': 'azure-deployment'},
    'huggingface': {'url': 'https://api-inference.huggingface.co/models/{model}/v1/chat/completions', 'model': 'meta-llama/Meta-Llama-3-8B-Instruct'}
}

# UI assets

INTERACTIVE_CSS = '''
                        @keyframes sxng-fade-in-up {
                            0% { opacity: 0; transform: translateY(10px); }
                            100% { opacity: 1; transform: translateY(0); }
                        }
                        .sxng-footer {
                            display: flex;
                            flex-direction: column;
                            align-items: stretch;
                            gap: 0.6rem;
                            margin-top: 0.75rem;
                            opacity: 0;
                            animation: sxng-fade-in-up 0.5s ease-out forwards;
                        }
                        /* Action buttons get their own row so the composer spans
                           the full width underneath them, like Google's layout. */
                        .sxng-actions {
                            display: flex;
                            align-items: center;
                            gap: 0.25rem;
                        }
                        .sxng-btn {
                            display: inline-flex;
                            align-items: center;
                            justify-content: center;
                            width: 32px;
                            height: 32px;
                            padding: 0;
                            border: 1px solid transparent;
                            border-radius: 6px;
                            background: transparent;
                            color: var(--color-base-font, #333);
                            cursor: pointer;
                            transition: all 0.2s ease;
                            opacity: 0.6;
                        }
                        .sxng-btn:hover {
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.06);
                            color: var(--color-result-link-font, #000bbb);
                            opacity: 1;
                            transform: translateY(-1px);
                        }
                        .sxng-btn svg { width: 18px; height: 18px; fill: currentColor; }
                        /* Now holds a single child (the field): the send button lives
                           inside the field's background region. Stays a stretched flex
                           item of the footer so it spans the full width. */
                        .sxng-input-wrapper {
                            flex: 0 0 100%;
                            display: flex;
                            flex-direction: column;
                            align-items: stretch;
                            gap: 0.5rem;
                            margin: 0;
                        }
                        .sxng-input-field {
                            /* Column so the send button sits inside this background
                               region, underneath the text row. */
                            display: flex;
                            flex-direction: column;
                            align-items: stretch;
                            gap: 10px;
                            padding: 18px 20px;
                            border: 1px solid var(--sxng-field-border, #ddd);
                            border-radius: 24px;
                            background: var(--sxng-field-bg, rgba(0, 0, 0, 0.05));
                            transition: border-color 0.2s ease, background 0.2s ease;
                        }
                        .sxng-input-field:hover {
                            background: var(--sxng-field-bg-hover, rgba(0, 0, 0, 0.08));
                        }
                        .sxng-input-field:focus-within {
                            border-color: var(--sxng-field-border-focus, var(--sxng-field-border, #ddd));
                        }
                        .sxng-input-row {
                            display: flex;
                            align-items: center;
                        }
                        /* The composer is a <textarea>, not an <input>: a reply that
                           wraps has to be readable in full, so the box grows with its
                           content (see autoGrow) instead of scrolling one hidden line
                           sideways. A textarea does NOT inherit font, so the family and
                           size below are load-bearing -- without them the placeholder
                           and the typed text render in UA serif. */
                        .sxng-input {
                            display: block;
                            width: 100%;
                            min-width: 0;
                            /* min-height, never height: an explicit height would stop the
                               box growing. rows="1" in the markup makes height:auto
                               resolve to exactly one line. */
                            min-height: 24px;
                            max-height: 12rem;
                            line-height: 24px;
                            background: transparent;
                            border: none;
                            /* The script sizes this box; a UA resize handle would sit on
                               the corner and fight it. */
                            resize: none;
                            /* Wrap on word boundaries, and break a single word that is
                               longer than the line rather than pushing it out of the
                               field. overflow-wrap alone covers both; a matching
                               word-break would be a second knob for the same thing. */
                            white-space: pre-wrap;
                            overflow-wrap: break-word;
                            overflow-y: auto;
                            color: var(--sxng-field-text, #333);
                            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
                            font-size: 1rem;
                            padding: 0;
                        }
                        .sxng-input:focus {
                            outline: none;
                            color: var(--sxng-field-text-focus, #333);
                        }
                        .sxng-input::placeholder {
                            color: var(--sxng-field-muted, rgba(0, 0, 0, 0.5));
                            opacity: 1;
                        }
                        /* The user's own reply, as a chat bubble. The tail corner is
                           top-right because the bubble is right-aligned: three corners
                           get a circular radius and the corner that points back at the
                           user gets only a barely-there rounding, so the shape reads as
                           "speaker is on the right" the way iMessage/Slack do it.
                           1.25rem is circular relative to the bubble's ~40px box; the
                           3px tail is the "extremely subtle" rounding.
                           No blanket opacity: it used to sit at 0.55, but fade-in-up's
                           100% keyframe fills forwards at opacity 1 and overrode it, so
                           the value was dead weight -- contrast comes from the tokens. */
                        .sxng-user-msg {
                            display: block;
                            width: fit-content;
                            max-width: 80%;
                            margin: 0.9rem 0 0.9rem auto;
                            padding: 0.55rem 0.95rem;
                            border: 1px solid var(--sxng-user-border, transparent);
                            border-radius: 1.25rem 3px 1.25rem 1.25rem;
                            background: var(--sxng-user-bg, rgba(48, 80, 255, 0.08));
                            color: var(--sxng-user-fg, var(--color-base-font, #333));
                            text-align: right;
                            /* Matches the answer body (#sxng-stream-data is font-size:
                               1rem), so the user's question and the summary read at one
                               size rather than the question being smaller. */
                            font-size: 1rem;
                            line-height: 1.5;
                            overflow-wrap: break-word;
                            animation: sxng-fade-in-up 0.3s ease-out forwards;
                        }
                        /* The send button sits inside the field's background region,
                           on its own row below the text, right justified.
                           The theme ships
                             input[type=submit], #results button[type=submit], .button
                               { background; color; border:0; border-radius:10px;
                                 padding:.7rem; display:inline-block }
                           The #results branch scores (1,1,1), and an ID outranks any
                           number of classes, so a plain .sxng-input-submit (0,1,0) --
                           or even a :hover variant (0,2,0) -- silently lost to it: that
                           is why the arrow rendered as --color-btn-font (#222, "black")
                           and why hover never changed the colour. Anchor on the form's
                           own ID to reach (1,3,1) rather than reaching for !important. */
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"] {
                            appearance: none;
                            -webkit-appearance: none;
                            align-self: flex-end;
                            display: inline-flex;
                            align-items: center;
                            justify-content: center;
                            width: 36px;
                            height: 36px;
                            padding: 0;
                            border: none;
                            border-radius: 50%;
                            background: var(--sxng-send-bg, var(--color-btn-background, #3050ff));
                            color: var(--sxng-send-fg, var(--color-btn-font, #fff));
                            cursor: pointer;
                            transition: background 0.2s ease;
                        }
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"]:hover,
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"]:focus,
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"]:focus-visible {
                            background: var(--sxng-send-bg-hover, var(--sxng-send-bg, var(--color-btn-background, #3050ff)));
                        }
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"]:focus-visible {
                            outline: 2px solid var(--sxng-send-bg, var(--color-btn-background, #3050ff));
                            outline-offset: 2px;
                        }
                        /* fill is set explicitly rather than through currentColor so a
                           stray `color` on the button cannot recolour the arrow. */
                        .sxng-input-submit svg { width: 18px; height: 18px; fill: var(--sxng-send-fg, var(--color-btn-font, #fff)); }
                        /* ------------------------------------------------------------------
                           CITATION PILL
                           The model cites with "[1]" / "[1, 5]". Rendered raw that reads as
                           debug output; collapsed into one chip it reads as a source badge.
                           One pill per run of adjacent markers, so "sentence [1][2][3]" is a
                           single chip rather than three.

                           Height budget: the pill is 0.78em text at 1.15 line-height plus
                           0.13rem padding and a 1px border -- about 1.05rem -- against the
                           host paragraph's 1.62 line-height on 0.9rem text (~1.46rem). It
                           therefore never grows the line box, which is the requirement; it
                           is asserted by measurement in thought/cite.mjs rather than
                           trusted. The containing block is the paragraph, so it also has to
                           be position:relative for the menu to anchor against the pill.
                           ------------------------------------------------------------------ */
                        .sxng-cite {
                            position: relative;
                            display: inline-flex;
                            vertical-align: baseline;
                            margin: 0 0.32rem 0 0.18rem;
                            font-size: 0.78em;
                            line-height: 1.15;
                            /* The pill is an affordance, not text: dragging across an
                               answer should not select the domain name. */
                            -webkit-user-select: none; user-select: none;
                        }
                        .sxng-cite-btn {
                            display: inline-flex; align-items: center; gap: 0.3rem;
                            /* Cap the label, not the pill: an unbounded domain would push
                               the whole line. min-width:0 lets the label shrink below its
                               content size, which is what makes the ellipsis reachable. */
                            max-width: 14rem;
                            /* padding-left is 0 so the favicon disc starts AT the pill's
                               left edge; padding-block stays, and the disc grows through it
                               with negative block margins rather than the pill growing. */
                            padding: 0.13rem 0.46rem 0.13rem 0;
                            border: 1px solid var(--sxng-cite-border, var(--sxng-surface-soft));
                            border-radius: 999px;
                            background: var(--sxng-cite-bg, var(--sxng-surface-soft));
                            color: var(--sxng-cite-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                            font-family: inherit;
                            font-size: inherit; font-weight: 600;
                            letter-spacing: 0.01em;
                            cursor: pointer;
                            transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
                        }
                        .sxng-cite-btn:hover {
                            background: var(--sxng-cite-hover, var(--sxng-surface-hover));
                            border-color: var(--sxng-cite-menu-border, var(--sxng-surface-soft));
                            color: var(--sxng-cite-font-hover, var(--color-base-font, #242424));
                        }
                        .sxng-cite-btn:focus-visible {
                            outline: 2px solid var(--color-result-link-font, #000bbb);
                            outline-offset: 1px;
                        }
                        /* THE PILL'S ICON -- the source's favicon, or a plain disc when the
                           visitor's favicon_resolver is off or the host has no icon.

                           "Full-sized circle, flush left, the pill's own cap is the clip":
                           the pill is a 999px radius on a pill of height H, so its left cap
                           IS a semicircle of radius H/2. A disc of the pill's full inner
                           height, sitting flush against the inside of the left border, is
                           therefore CONCENTRIC with that cap -- its edge traces exactly the
                           curve the border already draws. That is what makes it read as the
                           pill clipping the image into a circle, and it needs no
                           overflow:hidden on the pill: clipping the pill's box would also
                           turn it into a scroll container, and an inline-block that clips
                           does not sit on the text baseline the same way -- the pill would
                           shift inside the line box this component fights to keep at one
                           line-height. The disc is the only thing clipped, by its own
                           border-radius: 50%.

                           Height comes from the flex line, never from a hardcoded number:
                           align-self:stretch sizes the margin box to the line's cross size
                           (the label's line box -- stretched items do not feed that size
                           back, so there is no circularity), and the negative block margins
                           grow the disc back through the pill's own padding so it spans the
                           whole inside. Change the padding or the line-height and the disc
                           follows; it cannot silently stop being full-height. */
                        .sxng-cite-icon {
                            flex: 0 0 auto;
                            align-self: stretch;
                            /* The disc is the containing block for its own image, so
                               the image can be taken out of flow (below) without
                               escaping the pill. Positioned on the BASE rule rather
                               than only the placeholder variant: the placeholder
                               class is unconditional today, but sizing must not
                               depend on a sibling rule still being there. */
                            position: relative;
                            /* Must match .sxng-cite-btn's padding-block exactly: this is
                               what turns "stretch to the text line" into "stretch to the
                               pill's inside". Asserted by measurement in cite.mjs. */
                            margin-block: -0.13rem;
                            /* The disc must also DECLARE the width it ends up with.

                               Without this, every pill truncated a domain that plainly
                               fits. The deficit was never a cap or a shrinking rule a
                               reader could justify -- it was EXACTLY the disc's own
                               width, at every root font size. On the live instance
                               every pill on the page was clipped by precisely that
                               much: glama.ai 55px of text in a 39px label, redhat.com
                               74px in 57px, en.wikipedia.org 108px in 91px.

                               That exactness is the signature of this chain:

                               aspect-ratio makes the disc's width a FUNCTION of its
                               height, and align-self:stretch supplies that height only
                               from the flex line. But during the button's max-content
                               sizing pass the cross size is still indefinite, so there is
                               nothing for aspect-ratio to transfer: the disc contributes
                               0 to the pill's intrinsic main size. The button is capped
                               (max-width on .sxng-cite-btn), the disc cannot shrink
                               (flex: 0 0 auto), so the only item left to absorb a
                               missing width is the label -- the one item allowed to
                               shrink past its content (min-width: 0). It loses exactly
                               the disc's width, and text-overflow then spends the gap on
                               an ellipsis.

                               A floor on the cross axis is what breaks the loop: it is a
                               size the intrinsic pass can see even when stretch has not
                               resolved yet, and aspect-ratio transfers IT, so the disc
                               finally contributes what it will actually occupy. The
                               height stays stretch's -- the floor is not binding, it is
                               the height stretch already produces restated -- and
                               squareness still comes from aspect-ratio, not from a
                               second number. cite.mjs asserts both halves of that claim
                               rather than trusting it: 'A SHORT DOMAIN IS NOT TRUNCATED'
                               pins the label reaching its text width with the disc
                               still present, square and inside the paragraph's line box,
                               and 'THE FLOOR TRACKS THE ROOT FONT SIZE' repeats it at
                               three root sizes so a constant that merely happens to fit
                               one of them fails.

                               1lh + twice the padding-block is the pill's own inner
                               height, so this restates a size the pill already dictates
                               rather than inventing one. 1lh is the label's line box:
                               the disc inherits the button's line-height, and the label
                               is sized by that same line. Deliberately the same 0.13 as
                               margin-block and padding-block above -- cite_apply asserts
                               all three agree, because a floor that drifts from them
                               silently re-truncates or inflates the pill.

                               lh needs Chrome 109 / Firefox 120 / Safari 16.4. On an
                               older engine the declaration is invalid at parse time, so
                               min-height stays auto and the pill degrades to exactly the
                               old behaviour -- truncated, but still square and still one
                               line tall. 'WITHOUT THE FLOOR THE PILL DEGRADES
                               GRACEFULLY' forces that state and asserts it. */
                            min-height: calc(1lh + 2 * 0.13rem);
                            aspect-ratio: 1;
                            border-radius: 50%;
                            overflow: hidden;
                            background: var(--sxng-cite-fav-bg, var(--sxng-surface-soft));
                        }
                        /* The placeholder: the glyph's own ink (currentColor, the colour
                           the dot was painted with before favicons existed) rather than a
                           new grey, so a source with no icon keeps the dot that was always
                           there.

                           The mute is a 0.55 OPACITY on a painted layer of its own -- NOT
                           on the box. opacity multiplies into the whole subtree, so a
                           faded box fades the favicon inside it with everything else:
                           measured with a solid red test icon, the disc painted
                           rgb(168,169,170) -- grey -- instead of red. The pseudo-element
                           carries the 0.55 and the image paints above it, so the icon
                           arrives at full strength while the placeholder still fills the
                           disc during the load (no empty void between paint and decode). */
                        .sxng-cite-icon.sxng-cite-icon-plain {
                            position: relative;
                        }
                        .sxng-cite-icon.sxng-cite-icon-plain::before {
                            content: '';
                            position: absolute;
                            inset: 0;
                            border-radius: 50%;
                            background: currentColor;
                            opacity: 0.55;
                        }
                        /* The image is OUT OF FLOW, and that is what makes the
                           disc's geometry belong to the pill rather than to the
                           icon. An in-flow <img> is the flex item's content, and a
                           flex item's base size follows its content: a real favicon
                           is 32/48/64px, which made the disc 48x48 and the pill 50px
                           tall on a 23px line -- destroying the one-line-height
                           budget this component exists to protect. Measured with a
                           1x1 fixture the bug was invisible, which is why the
                           fixture now serves 48x48.

                           absolute + inset:0 gives the disc no in-flow content, so
                           align-self:stretch sizes its height from the flex line and
                           aspect-ratio:1 makes it square -- no hardcoded number, and
                           it still tracks the pill if padding or line-height change.
                           Measured against the in-flow version: disc 48x48/pill 50px
                           becomes disc 16.72x16.72/pill 18.72px.

                           Being positioned also keeps it painted ABOVE the
                           placeholder ::before (both are positioned, so tree order
                           decides, and the image comes second). An unpositioned image
                           was covered by the placeholder and painted rgb(181,27,27)
                           instead of the icon's rgb(255,0,0). */
                        .sxng-cite-icon img {
                            position: absolute;
                            inset: 0;
                            width: 100%; height: 100%;
                            /* cover, not contain: the disc is a fixed circle and a favicon
                               that does not fill it would leave the placeholder showing
                               through as a ring. */
                            object-fit: cover;
                            display: block;
                        }
                        .sxng-cite-label {
                            min-width: 0;
                            /* Pin the pill's baseline to the label's own text baseline.
                               Without this the chip rides 4.7px above the sentence: a
                               stretched flex item does not participate in baseline
                               alignment, so once the disc became the first item the
                               container synthesized its baseline at the disc's BOTTOM
                               margin edge and the whole pill was pulled up onto the
                               baseline -- and the paragraph's line box grew to make room,
                               pushing the surrounding text down. vertical-align cannot
                               fix this (the button is a flex item, so the property is
                               inert); the baseline has to come from an item that declares
                               it. Measured, not assumed -- see cite.mjs's sentence group. */
                            align-self: baseline;
                            /* The truncation itself: single line, ellipsis, no wrap. */
                            white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
                        }
                        .sxng-cite-more { flex: 0 0 auto; opacity: 0.75; font-weight: 700; }
                        .sxng-cite-menu::-webkit-scrollbar { width: 8px; }
                        .sxng-cite-menu::-webkit-scrollbar-thumb {
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.32);
                            border-radius: 8px;
                        }
                        /* A row IS a link: middle-click, cmd-click and copy-link work
                           without a JS click handler. */
                        .sxng-cite-item {
                            display: flex; align-items: flex-start; gap: 0.5rem;
                            padding: 0.42rem 0.5rem;
                            border-radius: 9px;
                            color: inherit; text-decoration: none;
                            transition: background-color 0.12s ease;
                        }
                        .sxng-cite-item + .sxng-cite-item {
                            /* Hairline only on hover-free rows: a border between every row
                               reads as a table, which this is not. */
                            border-top: 1px solid var(--sxng-cite-sep, transparent);
                        }
                        .sxng-cite-item:hover, .sxng-cite-item:focus-visible {
                            background: var(--sxng-cite-hover, var(--sxng-surface-hover));
                            text-decoration: none;
                        }
                        .sxng-cite-item:focus-visible {
                            outline: 2px solid var(--color-result-link-font, #000bbb);
                            outline-offset: -2px;
                        }
                        .sxng-cite-fav {
                            flex: 0 0 auto;
                            width: 1.05rem; height: 1.05rem;
                            margin-top: 0.1rem;
                            border-radius: 4px;
                            display: inline-flex; align-items: center; justify-content: center;
                            background: var(--sxng-cite-fav-bg, var(--sxng-surface-soft));
                            overflow: hidden;
                        }
                        .sxng-cite-fav img {
                            width: 100%; height: 100%; object-fit: contain; display: block;
                        }
                        /* No favicon: the initial letter keeps the row from looking broken
                           rather than merely empty. */
                        .sxng-cite-fav-initial {
                            font-size: 0.66rem; font-weight: 700; line-height: 1;
                            color: var(--sxng-cite-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                        }
                        .sxng-cite-text {
                            min-width: 0; flex: 1 1 auto;
                        }
                        .sxng-cite-domain {
                            display: block;
                            min-width: 0;
                            white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
                            color: var(--sxng-cite-domain-font, var(--color-result-link-font, #000bbb));
                            font-weight: 600;
                        }
                        /* Two-line clamp. Only the -webkit trio does the work here: this
                           Chrome reports display:flow-root for it and honours the
                           clamp, while standard line-clamp on display:block does not
                           clamp at all (measured: 8 lines unclamped). The standard
                           property is therefore left off rather than kept as
                           decoration that silently does nothing. */
                        .sxng-cite-snip {
                            display: -webkit-box;
                            -webkit-box-orient: vertical;
                            -webkit-line-clamp: 2;
                            overflow: hidden;
                            margin-top: 0.12rem;
                            color: var(--sxng-cite-snip-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.7));
                            font-size: 0.86em;
                        }
                        .sxng-cite-state {
                            padding: 0.5rem 0.6rem;
                            color: var(--sxng-cite-snip-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.6));
                            font-size: 0.86em;
                        }
                        /* THE UNRESOLVED PILL -- a marker the page could not match to a
                           source. The rule that used to sit here targeted
                           .sxng-cite-bare, a class nothing ever added, so a pill whose
                           sources were all gone styled nothing and the marker fell back to
                           raw "[1]" text.

                           Deliberately still a pill: hiding the citation entirely would
                           make a hallucinated "[99]" and a well-sourced claim look
                           identical, and would silently shorten an answer whose research
                           span was truncated. But it is visibly NOT a source chip -- no
                           fill, a dashed edge, muted glyph -- so a reader does not trust
                           it the way they trust a domain they can click. cursor: help is
                           the promise that hovering pays; the menu explains why. */
                        .sxng-cite.sxng-cite-unresolved .sxng-cite-btn {
                            background: transparent;
                            border-style: dashed;
                            border-color: var(--sxng-cite-border, var(--sxng-surface-soft));
                            font-weight: 500;
                            font-style: italic;
                            cursor: help;
                        }
                        .sxng-cite.sxng-cite-unresolved .sxng-cite-btn:hover {
                            background: transparent;
                            border-style: dashed;
                        }
                        /* Same muted disc, no favicon: an unresolved source has no host to
                           look up, so it gets the placeholder rather than a broken image
                           request. 0.55 -> 0.3 is the one opacity change carried over from
                           the old glyph rule so this still reads as visibly NOT a source.

                           Targeted at the painted layer, not the box: the box's own opacity
                           would MULTIPLY with the placeholder's 0.55 (0.165) and the disc
                           would vanish rather than mute. */
                        .sxng-cite.sxng-cite-unresolved .sxng-cite-icon.sxng-cite-icon-plain::before { opacity: 0.3; }

                        /* The menu row for a source that does not exist. Not a link, so it
                           must not invite the pointer: no hover background, and a muted
                           label so it does not read as a clickable title. */
                        .sxng-cite-item-unknown { cursor: help; }
                        .sxng-cite-item-unknown:hover { background: transparent; }
                        .sxng-cite-item-unknown .sxng-cite-domain {
                            color: var(--sxng-cite-snip-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.6));
                            font-style: italic;
                        }

                        /* The menu is one body-level fixed overlay shared by every badge
                           (see the note in the renderer for why it cannot be a child of the
                           pill). It is positioned from JS, so left/top are inline styles and
                           nothing here anchors it to a containing block. */
                        .sxng-cite-menu {
                            position: fixed;
                            /* Above the show-more gradient band, which floats over the
                               answer and would otherwise paint over the menu. */
                            z-index: 90;
                            top: 0; left: 0;
                            width: min(22rem, calc(100vw - 1.5rem));
                            max-height: min(19rem, 55vh);
                            overflow-y: auto;
                            padding: 0.3rem;
                            box-sizing: border-box;
                            border: 1px solid var(--sxng-cite-menu-border, var(--sxng-surface-soft));
                            border-radius: 12px;
                            background: var(--sxng-cite-menu-bg, var(--color-base-background, #fff));
                            box-shadow: 0 12px 28px -10px rgba(0, 0, 0, 0.30), 0 2px 6px rgba(0, 0, 0, 0.10);
                            font-size: 0.84rem; font-weight: 400; line-height: 1.45;
                            text-align: start;
                            /* visibility, not display: the box stays laid out so it can be
                               measured for placement before it becomes visible. */
                            opacity: 0; visibility: hidden; pointer-events: none;
                            transition: opacity 0.14s ease, visibility 0s linear 0.14s;
                        }
                        .sxng-cite-menu.sxng-cite-menu-open {
                            opacity: 1; visibility: visible; pointer-events: auto;
                            transition: opacity 0.14s ease, visibility 0s;
                        }

                        /* ---------------------------------------------------------------
                           EDIT A SENT MESSAGE
                           An edit affordance on the user's own bubble only -- the assistant's
                           prose has nothing to correct. Reaching it on hover rather than
                           always-on keeps the bubble a bubble: a permanent pencil in the
                           corner would turn every question into a bordered control and make
                           the thread read as a form.

                           opacity, never display, for the hidden state. display:none cannot be
                           undone by an ancestor's :hover without a second rule that has to
                           agree with the first, and visibility:hidden would leave the button
                           tabbable while invisible -- a keyboard user landing on an invisible
                           control has no idea what they activated.

                           No :focus-within on the bubble as a reveal trigger: the editing state
                           gets its own .sxng-editing class (see beginEdit), which also hides
                           the button. Keyed on :focus-within instead, the pencil would stay
                           visible on top of the open textarea and the two would compete for
                           the same corner. */
                        .sxng-user-msg-row {
                            display: flex;
                            /* centre, not flex-start. The pencil is centred on the bubble's
                               box, which is what "belongs to this message" looks like -- and it
                               is the only value that stays right as the message wraps. With
                               flex-start the button sat against the top edge and needed a
                               hand-tuned margin-top to look level, which read as extra space
                               above it; that margin is now 0 and the arithmetic is the
                               browser's. The bubble is the taller child, so centring moves only
                               the button: the bubble keeps its own box and margins. */
                            align-items: center;
                            justify-content: flex-end;
                            gap: 2px;
                            /* The row inherits the bubble's margins, so the thread's rhythm
                               does not change when the button exists. */
                            margin: 0.9rem 0;
                            /* fade-in-up fills forwards at opacity 1 on the bubble; the row
                               is what is in the flow now, so the entrance animation moves
                               here rather than dying on a detached child. */
                            animation: sxng-fade-in-up 0.3s ease-out forwards;
                        }
                        .sxng-user-msg-row > .sxng-user-msg {
                            margin: 0;
                            animation: none;
                        }
                        /* The pencil deliberately does NOT carry .sxng-btn. That class is the
                           copy/regen treatment -- 32x32, an 18px icon, a background tint and a
                           1px lift on hover -- and this control wants none of that: no tint, no
                           lift, and a bigger icon so an edit affordance on a line of running
                           text is readable at a glance. Sharing the class would make every one
                           of those differences a specificity fight against .sxng-btn:hover
                           (0,2,0), which beats a plain-class rule and loses only because this
                           block happens to sit later in the sheet -- a coupling that breaks the
                           moment either rule moves. So the pencil owns its box, and the ONLY
                           thing it takes from the action row is the hover colour, restated here
                           as the same --color-result-link-font the shared rule resolves to. */
                        .sxng-user-msg-edit {
                            appearance: none;
                            -webkit-appearance: none;
                            flex: 0 0 auto;
                            display: inline-flex;
                            align-items: center;
                            justify-content: center;
                            /* Stated rather than inherited. The deployed theme
                               (sxng-ltr.min.css) sets box-sizing on six per-element rules and
                               on no `button` selector, and no universal (`*`) rule sets it, so the
                               only thing making this border-box would be the UA default -- the
                               kind of dependency that differs between engines and would
                               silently render the button 2px wider and taller than declared,
                               throwing off the centring arithmetic below. */
                            box-sizing: border-box;
                            width: 32px;
                            height: 32px;
                            padding: 0;
                            border: 1px solid transparent;
                            border-radius: 8px;
                            background: transparent;
                            color: var(--sxng-edit-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55));
                            cursor: pointer;
                            opacity: 0;
                            pointer-events: none;
                            transition: color 0.15s ease, opacity 0.15s ease;
                        }
                        /* Larger than the action row's 18px icons, on purpose and at all times:
                           this control sits beside a full line of text it must visually
                           compete with, and it is the only affordance for correcting a message
                           already sent. 22px inside a 32px box keeps a real click target
                           without the icon reading as a heading. */
                        .sxng-user-msg-edit svg { width: 22px; height: 22px; fill: currentColor; }
                        /* Hover changes the COLOUR and nothing else. No background tint and no
                           translateY: the pencil edits a message the reader has already
                           committed, so it should acknowledge the pointer without animating the
                           thread around it. Keep the value in step with .sxng-btn:hover's colour
                           -- both resolve to --color-result-link-font, which is why they still
                           match even though the class is no longer shared. */
                        .sxng-user-msg-edit:hover {
                            color: var(--sxng-edit-hover-font, var(--color-result-link-font, #000bbb));
                        }
                        /* One reveal rule, not three. The :focus-visible variant covers a
                           keyboard user tabbing in from outside the row, where no hover ever
                           fired; a pointer-revealed button is already covered by the row's own
                           :hover, so a :focus:not(:focus-visible) or :has() variant would
                           restate it. */
                        .sxng-user-msg-row:hover .sxng-user-msg-edit,
                        .sxng-user-msg-edit:focus-visible {
                            opacity: 1;
                            pointer-events: auto;
                        }
                        /* No :hover block for the pencil, deliberately: .sxng-btn:hover, which
                           the button also matches, IS its hover treatment, so this file has no
                           second copy of it to keep in step. The focus ring stays because
                           copy/regen have none and a keyboard user needs one. */
                        .sxng-user-msg-edit:focus-visible {
                            outline: 2px solid var(--sxng-edit-focus-ring, var(--color-result-link-font, #000bbb));
                            outline-offset: 1px;
                            opacity: 1;
                        }
                        /* While an answer is being drawn the pencil is a dead control: beginEdit
                           refuses to open an editor mid-stream (it would wipe a half-drawn
                           answer, and startStream's re-entrancy guard would swallow the new
                           request). Offer nothing rather than offer nothing-that-works.

                           .sxng-busy is added when a stream starts and dropped in its finally
                           block, so every exit path clears it. The stream's own .sxng-cursor
                           would have read as the obvious marker and is NOT used: several error
                           paths remove it by hand, and one that missed would leave the pencil
                           hidden for the rest of the session -- a feature silently gone. */
                        #sxng-stream-data.sxng-busy .sxng-user-msg-edit {
                            display: none;
                        }
                        /* No :has() rule and no JS hover bridge FOR THE REVEAL, deliberately.
                           The button is a descendant of the row, so the row is :hover too
                           whenever the pointer is on the button -- the reveal rule above
                           therefore cannot drop out from under the cursor mid-travel, which is
                           the failure those two tricks usually exist to work around. Verified,
                           not assumed: with exactly this markup a pointer walked across the
                           bubble onto the button and row:hover stayed true the whole way, with
                           the button reaching opacity 1 / pointer-events auto and taking the
                           click.
                           Touch and coarse pointers have no hover to earn: without a control
                           that is simply there, "edit my message" is unreachable on a phone
                           -- and this widget's collapsed clamp was built for exactly that
                           reading position. opacity: 0.55 rather than 1 keeps it an
                           affordance rather than an ornament. */
                        @media (hover: none) {
                            .sxng-user-msg-edit { opacity: 0.55; pointer-events: auto; }
                        }
                        /* The editing state. ONE state class, on the ROW, never on the bubble.
                           The pencil is the bubble's SIBLING (they share the flex row), so a
                           .sxng-editing class on the bubble could not reach the button at all
                           -- the rule that hides it would silently match nothing and the pencil
                           would sit on top of the textarea the reader is typing in. Putting it
                           on the row also avoids needing :has() for the same reason.
                           The bubble keeps its shape, background and right-alignment so the box
                           still reads as "my message being corrected" rather than as a fresh
                           composer; the border brightens so the state change is unmistakable.
                           max-height is the single growth limit, with the textarea scrolling the
                           rest -- the same one-owner rule the composer follows. */
                        .sxng-user-msg-row.sxng-editing .sxng-user-msg {
                            width: 100%;
                            max-width: 100%;
                            cursor: default;
                            border-color: var(--sxng-edit-border, var(--color-result-link-font, #000bbb));
                            background: var(--sxng-edit-bg, var(--sxng-user-bg, rgba(48, 80, 255, 0.08)));
                            padding: 0.6rem 0.95rem;
                            text-align: left;
                        }
                        .sxng-user-msg-row.sxng-editing .sxng-user-msg-text { display: none; }
                        .sxng-user-msg-row.sxng-editing .sxng-user-msg-edit {
                            display: none;
                        }
                        .sxng-user-msg-edit-area {
                            display: block;
                            width: 100%;
                            min-height: 2.4rem;
                            max-height: 12rem;
                            background: transparent;
                            border: none;
                            resize: none;
                            overflow-y: auto;
                            color: var(--sxng-edit-text, var(--sxng-user-fg, var(--color-base-font, #333)));
                            /* A <textarea> does NOT inherit font, so these are load-bearing:
                               without them the draft renders in UA serif at a different
                               metric and the bubble jumps as it becomes an editor. */
                            font-family: inherit;
                            font-size: 1rem;
                            line-height: 1.5;
                            white-space: pre-wrap;
                            overflow-wrap: break-word;
                            padding: 0;
                            margin: 0;
                        }
                        .sxng-user-msg-edit-area:focus { outline: none; }
                        /* The hint is generated content, so "Copy answer" cannot paste it out
                           of a thread and nothing of it can be selected into a draft. It lives
                           on the BUBBLE rather than the row so it renders underneath the
                           textarea -- on the row it would land after the pencil, off to the
                           side -- while still being switched by the row's single state class. */
                        .sxng-user-msg-row.sxng-editing .sxng-user-msg::after {
                            content: attr(data-edit-hint);
                            display: block;
                            margin-top: 0.35rem;
                            font-size: 0.72rem;
                            line-height: 1.3;
                            text-align: right;
                            color: var(--sxng-edit-hint-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5));
                        }
                        /* Reduced motion: the row's entrance animation is an opacity fill,
                           so it has to go entirely rather than be shortened, and the pencil
                           keeps a colour it can be seen at. */
                        @media (prefers-reduced-motion: reduce) {
                            .sxng-user-msg-row { animation: none; }
                            .sxng-user-msg-edit { transition: none; }
                        }

                        /* ------------------------------------------------------------------
                           Reasoning disclosure (the "thinking" region)
                           ------------------------------------------------------------------
                           A details/summary pair the streaming state machine builds when
                           the model emits a reasoning block. Two visual states, carried by
                           one class on the <details>:

                             .sxng-reasoning-live   the model is still reasoning
                             (class absent)         reasoning has closed

                           Two pieces of the header are CSS-GENERATED, not text nodes:

                             summary::before { content: attr(data-live-label) }
                             summary::after  { content: attr(data-thought-duration) }

                           That is load-bearing, not decorative: "Copy answer" walks the
                           answer tree collecting text, so a real text node reading
                           "Thoughts" or "12s" would paste ahead of the answer. Generated
                           content is invisible to that walk, exactly as the code card's
                           language label already is.
                           ------------------------------------------------------------------ */
                        .sxng-reasoning {
                            margin: 0 0 0.9rem 0;
                            border: 1px solid var(--sxng-thought-border, transparent);
                            border-radius: 12px;
                            background: var(--sxng-thought-bg, var(--sxng-surface-soft));
                            color: var(--sxng-thought-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.85));
                            overflow: hidden;
                            font-size: 0.88rem;
                        }
                        /* The summary IS the card header: full-row click target, and the
                           same padding rhythm as the code card's header bar so the two
                           read as one family. */
                        .sxng-reasoning summary {
                            display: flex; align-items: center; gap: 0.5rem;
                            padding: 0.42rem 0.7rem;
                            cursor: pointer;
                            list-style: none;
                            -webkit-user-select: none; user-select: none;
                            color: var(--sxng-thought-label, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                            font-size: 0.82em; font-weight: 600;
                            letter-spacing: 0.02em;
                            transition: background-color 0.15s ease, color 0.15s ease;
                        }
                        /* Hide both native markers: Chrome uses the pseudo-element, and
                           some themes show a marker via ::marker instead. */
                        .sxng-reasoning summary::-webkit-details-marker { display: none; }
                        .sxng-reasoning summary::marker { content: ''; }
                        .sxng-reasoning summary:hover {
                            background: var(--sxng-thought-summary-hover, var(--sxng-surface-hover));
                            color: var(--sxng-thought-font);
                        }
                        .sxng-reasoning summary:focus-visible {
                            outline: 2px solid var(--color-result-link-font, #000bbb);
                            outline-offset: -2px;
                            border-radius: 10px;
                        }
                        .sxng-reasoning summary::before {
                            content: attr(data-live-label);
                            min-width: 0; overflow: hidden;
                            white-space: nowrap; text-overflow: ellipsis;
                        }
                        /* Live state: the label sweeps a sheen across itself. Preferred
                           over a spinner because a spinner being swapped out shifts the
                           row; the label never changes width. */
                        .sxng-reasoning-live summary { color: var(--sxng-thought-label); }
                        .sxng-reasoning-live summary::before {
                            background-image: linear-gradient(
                                90deg,
                                var(--sxng-thought-label) 0%,
                                var(--sxng-thought-shimmer) 45%,
                                var(--sxng-thought-label) 90%
                            );
                            background-size: 220% 100%;
                            /* repeat, not no-repeat -- this line is the whole fix. The
                               label is painted by clipping a gradient to the glyphs with
                               a transparent fill, so where there is no background there
                               is also no text: an unpainted stretch is invisible, not
                               merely dim. With no-repeat the layer can leave the element,
                               and at these offsets roughly a third of the label lost its
                               background at both ends of the cycle -- the reported "text
                               cuts out". Tiling removes the failure mode outright: the
                               element stays covered at every position, so no offset can
                               blank the label. Measured: painted coverage went from 0.66
                               of peak at the extremes to flat across the cycle. */
                            background-repeat: repeat;
                            -webkit-background-clip: text; background-clip: text;
                            -webkit-text-fill-color: transparent; color: transparent;
                            /* linear, not ease-in-out: the animation loops, so easing
                               brings the band to a full stop at each boundary and reads
                               as a hitch every 1.7s. A steady sweep is the sheen. */
                            animation: sxng-thought-shimmer 1.7s linear infinite;
                        }
                        /* The two offsets are arithmetic, not taste. With
                           background-repeat: repeat the layer has period
                           background-size (2.2 label widths), and a percentage p
                           offsets it by p * (1 - 2.2). A looping animation is only
                           continuous when its total travel is a whole number of
                           periods -- here exactly one, so 150% and -33.333% give
                           |183.333| * 1.2 = 2.2 widths exactly.
                           The previous 130%/-30% travelled 1.92 widths: the pattern
                           restarted short of a full tile, so the sheen jumped back by
                           0.28 of the label once per cycle. Measured as a step 2.15x
                           larger than an ordinary frame; these measure 1.0x. */
                        @keyframes sxng-thought-shimmer {
                            0% { background-position: 150% 0; }
                            100% { background-position: -33.333333% 0; }
                        }
                        /* Elapsed time: right-aligned, muted, and only ever present after
                           reasoning closes -- mid-reasoning there is nothing honest to
                           show. tabular-nums stops the digits jittering. */
                        .sxng-reasoning summary::after {
                            content: attr(data-thought-duration);
                            flex: 0 0 auto; margin-inline-start: auto;
                            font-weight: 500; font-size: 0.92em;
                            font-variant-numeric: tabular-nums;
                            letter-spacing: 0;
                            color: var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5));
                        }
                        /* Live dot sits at the head of the row, so nothing shifts when
                           reasoning ends and the chevron takes its place. */
                        .sxng-reasoning-live summary .sxng-thought-dot {
                            flex: 0 0 auto;
                            width: 0.42rem; height: 0.42rem;
                            border-radius: 50%;
                            background: var(--sxng-thought-accent, var(--color-result-link-font, #000bbb));
                            animation: sxng-thought-pulse 1.25s ease-in-out infinite;
                        }
                        @keyframes sxng-thought-pulse {
                            0%, 100% { opacity: 0.28; transform: scale(0.72); }
                            50% { opacity: 1; transform: scale(1); }
                        }
                        /* Chevron drawn with borders, not an inline <svg>, so building
                           the disclosure still needs no markup string to assign. */
                        .sxng-thought-chev {
                            flex: 0 0 auto;
                            width: 0.38rem; height: 0.38rem;
                            border-right: 1.6px solid currentColor;
                            border-bottom: 1.6px solid currentColor;
                            transform: rotate(45deg);
                            opacity: 0.55;
                            transition: transform 0.2s ease, opacity 0.2s ease;
                        }
                        /* Closed: chevron points right. Open: it unfolds to point down. */
                        .sxng-reasoning:not([open]) summary .sxng-thought-chev { transform: rotate(-45deg); }
                        .sxng-reasoning[open] summary {
                            display: flex;
                            border-bottom: 1px solid var(--sxng-thought-divider, var(--sxng-hairline, #ddd));
                        }
                        .sxng-reasoning[open] summary .sxng-thought-chev {
                            transform: rotate(45deg);
                            opacity: 0.8;
                        }
                        .sxng-reasoning:hover summary .sxng-thought-chev { opacity: 0.9; }
                        .sxng-thought-content {
                            /* padding, not margin: the body text then never sits under a
                               rounded corner, and the open state has a real surface. */
                            padding: 0.55rem 0.7rem 0.7rem;
                            white-space: pre-wrap;
                            overflow-wrap: anywhere;
                            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                            font-size: 0.92em; line-height: 1.6;
                            color: var(--sxng-thought-font);
                            animation: sxng-fade-in 0.25s ease-out;
                        }
                        @media (prefers-reduced-motion: reduce) {
                            .sxng-reasoning-live summary::before,
                            .sxng-reasoning-live summary .sxng-thought-dot,
                            .sxng-thought-content {
                                animation: none;
                            }
                            /* The sheen exists only as a clipped gradient with a
                               transparent fill; killing the animation without restoring
                               a colour would leave the label invisible. */
                            .sxng-reasoning-live summary::before {
                                -webkit-text-fill-color: var(--sxng-thought-label);
                                color: var(--sxng-thought-label);
                                background-image: none;
                            }
                            .sxng-reasoning-live summary .sxng-thought-dot { opacity: 0.75; }
                            .sxng-reasoning summary,
                            .sxng-thought-chev { transition: none; }
                        }
                        /* ------------------------------------------------------------------
                           The action timeline inside the pill
                           ------------------------------------------------------------------
                           One <details class="sxng-reasoning"> per response holds every
                           action the model took -- reasoning blocks and self-directed
                           searches -- as a rung on this rail. The rules above remain the
                           card; these draw the rail, the nodes and the per-action row.

                           The rail is two segments per rung -- above the node and below
                           it -- rather than one border on the body, so it can start at the
                           FIRST node and stop at the LAST one. A body-height border would
                           run past the last rung to the card's edge, which reads as "more
                           actions are coming" forever; one ::before per item cannot do it
                           either, because hiding it on the last rung would also hide the
                           segment connecting the previous node to it. The two segments
                           meet exactly at the box edges, so the rail stays unbroken.

                           Node and rail share one centre line: the node spans
                           0.31rem..0.81rem, so both segments stop at 0.56rem, and the
                           rail's own centre is 0.3rem -- the node's centre -- placed by
                           calc() against its 1.5px width rather than by a second
                           hand-tuned offset that would drift the day either changed.
                           ------------------------------------------------------------------ */
                        .sxng-tl-body {
                            display: flex; flex-direction: column;
                            /* Symmetric vertically: the first rung now sits as far below
                               the header as the last sits above the card's bottom edge.
                               The rail is a list, and a list whose first row is tucked
                               under the header reads as clipped rather than compact. */
                            padding: 0.62rem 0.7rem;
                            animation: sxng-fade-in 0.25s ease-out;
                        }
                        .sxng-tl-item {
                            position: relative;
                            padding: 0.18rem 0 0.18rem 1.15rem;
                            min-width: 0;
                        }
                        .sxng-tl-item::before, .sxng-tl-item::after {
                            content: '';
                            position: absolute;
                            left: calc(0.3rem - 0.75px);
                            width: 1.5px;
                            background: var(--sxng-tl-rail, var(--sxng-hairline, #ddd));
                        }
                        .sxng-tl-item::before { top: 0; height: 0.56rem; }
                        .sxng-tl-item::after { top: 0.56rem; bottom: 0; }
                        /* First rung: nothing above its node. Last rung: nothing below
                           it. An only child gets neither, so a single action reads as a
                           node with no dangling line. */
                        .sxng-tl-item:first-child::before { display: none; }
                        .sxng-tl-item:last-child::after { display: none; }
                        .sxng-tl-node {
                            position: absolute; left: 0.05rem; top: 0.31rem;
                            box-sizing: border-box;
                            width: 0.5rem; height: 0.5rem; border-radius: 50%;
                            border: 1.5px solid var(--sxng-tl-node, var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5)));
                            background: var(--sxng-thought-bg, var(--sxng-surface-soft, #fff));
                        }
                        .sxng-tl-item-live .sxng-tl-node {
                            border-color: var(--sxng-thought-accent, var(--color-result-link-font, #000bbb));
                            background: var(--sxng-thought-accent, var(--color-result-link-font, #000bbb));
                            animation: sxng-thought-pulse 1.25s ease-in-out infinite;
                        }
                        .sxng-tl-head {
                            display: flex; align-items: baseline; gap: 0.5rem;
                            min-width: 0;
                        }
                        .sxng-tl-label {
                            min-width: 0; overflow: hidden;
                            white-space: nowrap; text-overflow: ellipsis;
                            font-size: 0.86em; font-weight: 600; letter-spacing: 0.02em;
                            color: var(--sxng-tl-font, var(--sxng-thought-label, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72)));
                        }
                        .sxng-tl-item-live .sxng-tl-label {
                            color: var(--sxng-thought-label, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                        }
                        /* Per-action elapsed time. Read from the rung, not the card
                           summary, so the one place a duration lives is the rung it
                           belongs to. */
                        .sxng-tl-meta {
                            flex: 0 0 auto; margin-inline-start: auto;
                            font-size: 0.82em; font-weight: 500;
                            font-variant-numeric: tabular-nums;
                            color: var(--sxng-tl-meta, var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5)));
                        }
                        /* The rung's own body: chain-of-thought text for a reasoning
                           action, the adopted sources for a search. Reuses
                           .sxng-thought-content so the two states stay one family, but
                           replaces that rule's card padding -- the item already indents. */
                        .sxng-tl-item .sxng-thought-content {
                            padding: 0.2rem 0 0.05rem;
                        }
                        /* A reasoning rung's text arrives incrementally; an empty one
                           would otherwise reserve a line of padding for nothing. */
                        .sxng-tl-item .sxng-thought-content:empty { display: none; }
                        @media (prefers-reduced-motion: reduce) {
                            .sxng-tl-body { animation: none; }
                            .sxng-tl-item-live .sxng-tl-node { animation: none; opacity: 0.8; }
                        }
'''

INTERACTIVE_HTML = '''
                    <div id="sxng-footer" class="sxng-footer" style="display:none;">
                        <div class="sxng-actions">
                            <button class="sxng-btn" id="btn-copy" title="Copy to clipboard">
                                <svg viewBox="0 0 24 24"><path d="M16 1H4C2.9 1 2 1.9 2 3V17H4V3H16V1M19 5H8C6.9 5 6 5.9 6 7V21C6 22.1 6.9 23 8 23H19C20.1 23 21 22.1 21 21V7C21 5.9 20.1 5 19 5M19 21H8V7H19V21Z"/></svg>
                            </button>
                            <button class="sxng-btn" id="btn-regen" title="Regenerate answer">
                                <svg viewBox="0 0 24 24"><path d="M17.65 6.35C16.2 4.9 14.21 4 12 4C7.58 4 4.01 7.58 4.01 12C4.01 16.42 7.58 20 12 20C15.73 20 18.84 17.45 19.73 14H17.65C16.83 16.33 14.61 18 12 18C8.69 18 6 15.31 6 12C6 8.69 8.69 6 12 6C13.66 6 15.14 6.69 16.22 7.78L13 11H20V4L17.65 6.35Z"/></svg>
                            </button>
                        </div>
                        <form id="sxng-action-form" class="sxng-input-wrapper">
                            <div class="sxng-input-field">
                                <div class="sxng-input-row">
                                    <textarea id="sxng-action-input" class="sxng-input" placeholder="Ask anything" aria-label="Ask a follow-up" autocomplete="off" rows="1"></textarea>
                                </div>
                                <button type="submit" id="btn-action" class="sxng-input-submit" title="Send / Continue">
                                    <svg viewBox="0 0 24 24"><path d="M19,7V11H5.83L9.41,7.41L8,6L2,12L8,18L9.41,16.59L5.83,13H21V7H19Z"/></svg>
                                </button>
                            </div>
                        </form>
                    </div>
'''

CITATION_HELPER_JS = r'''
                        /* ============================================================================
                        CITATION PILL

                        The model cites with "[1]" / "[1, 5]" / "[1][2]". Rendered literally
                        that reads as debug output, so a run of adjacent markers collapses into
                        one badge showing the leading source's domain, with "+N" when more
                        sources share the badge and a menu of the full list on hover.

                        Three concerns are kept apart so each rule is stated once: grouping
                        adjacent markers, resolving an index to a source, building the nodes.

                        Invariants kept from the previous renderer:
                          * every node is createElement/textContent and the only tags ever
                            created are the ones named below. No innerHTML: SearXNG serves
                            this page with no CSP header, so this code is the XSS boundary
                            rather than a defence in depth, and model output plus injected
                            search snippets must stay inert text by construction.
                          * an index out of range, or one whose url is empty, degrades to the
                            literal "[3]" the reader would otherwise have seen -- never to a
                            broken badge, and never to nothing. Dropping a citation silently
                            would misrepresent what the model claimed.
                          * hrefs pass SAFE_HREF, so a "javascript:" target stays text.
                          * the streamed text the model is shown is untouched: the conversation
                            history accumulates streamBuffer, not the DOM, so citations still
                            round-trip to the model as "[1]" on follow-ups.
                        ============================================================================ */

                        /* Three digits, not two. A follow-up turn asks /auxiliary-search
                           with offset = urls.length and the server re-numbers from there, so
                           a third turn cites [91] and a fourth [121]; the self-search loop
                           adds up to 36 more on top. Cap the pattern at two and every one of
                           those markers falls through the tokenizer as ordinary prose -- the
                           literal "[121]" the reader was meant to never see. The server's own
                           re.findall(r'\[(\d+)\]') has never capped the width, so the client
                           was the only place that disagreed.
                           Three is enough and is not greedy: 30 page results + 5 follow-up
                           turns + one tool loop peaks near 160, and a four-digit group is a
                           year or an IP octet in brackets, which must stay text. */
                        const CITE_MARKER_RX = /\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]/g;

                        /* A lone comma between two markers is list punctuation, not a
                           second claim, so the pair belongs in one badge. Shared by
                           coalesceCites (token pass) and citeGroups (text pass): the two
                           must agree, because a merge the token pass makes and the text
                           pass undoes is not a merge. */
                        const CITE_SEPARATOR_RX = /^\s*,\s*$/;

                        /* Netloc, normalised for display. Taken from the url the citation
                           resolves to, never from the model's prose: the model echoes a
                           domain into the context and can paraphrase it, so the badge has to
                           agree with where the link actually goes. */
                        function citeDomain(url) {
                            if (!url || typeof url !== 'string') return '';
                            const m = /^[a-z][a-z0-9+.-]*:\/\/([^/?#]+)/i.exec(url);
                            const host = m ? m[1] : url;
                            return host.replace(/:[0-9]+$/, '').replace(/^www\./i, '').toLowerCase();
                        }

                        /* Index-parallel with `urls`, but allowed to be shorter or to hold
                           gaps: an answer replayed from the server-side cache carries prose
                           but no sources, because the cache deliberately stores no
                           caller-supplied URLs (the write endpoint is reachable by anyone
                           holding a tk, so persisting them would let that caller poison what
                           [3] points at for every later reader). A missing entry means
                           "render the bare marker". */
                        function citeSourceAt(i) {
                            const list = (typeof sources !== 'undefined' && Array.isArray(sources)) ? sources : null;
                            if (!list) return null;
                            const s = list[i];
                            return (s && typeof s === 'object') ? s : null;
                        }

                        function citeTextEl(cls, text) {
                            const s = document.createElement('span');
                            s.className = cls;
                            s.textContent = text;
                            return s;
                        }

                        function citeLiteral(n) {
                            const s = document.createElement('span');
                            s.className = 'sxng-chunk';
                            s.textContent = '[' + n + ']';
                            return s;
                        }

                        /* --------------------------------------------------------------------
                           THE UNRESOLVED CITATION

                           A marker the page cannot match to a source is a fact about the
                           search, not about the prose, and so gets a pill rather than raw
                           "[1]" text. The reader keeps the affordance (something is cited
                           here), loses the markup noise, and can hover to learn why.

                           `url` is the literal string "unknown", per the product decision
                           that the pill should *resolve* to a placeholder source rather
                           than disappear. It is deliberately not a URL: SAFE_HREF rejects
                           it, and the row this builds is a <div>, never an <a>, so nothing
                           here can send the reader anywhere on the strength of a source we
                           could not name.
                           -------------------------------------------------------------------- */
                        const CITE_UNKNOWN_URL = 'unknown';
                        const CITE_UNKNOWN_LABEL = 'unknown';

                        /* Why the whole source list is empty, minted server-side from the
                           engines SearXNG recorded as failing this query ('' when it
                           recorded nothing). The placeholder below is a string literal so
                           this file stays valid JS on its own -- the suites extract and run
                           it directly -- and post_search substitutes the real quoted value
                           the same way it substitutes every other injected constant.

                           Note what this is NOT allowed to explain: an individual marker
                           out of range on a page that does have sources. That is the model
                           citing a number that does not exist, and blaming it on a rate
                           limit would be a diagnosis invented after the fact. So this
                           string is consulted only when there are no sources at all; every
                           other failure names its own cause where it is detected. */
                        const CITE_UNRESOLVED_REASON = "__CITE_REASON__";

                        /* One sentence per reason a marker can fail to resolve, each written
                           where the failure is actually detected. "No sources came back at
                           all" and "the model cited number 99 on a page with 10 sources"
                           look identical to the reader and are completely different facts:
                           one is this instance's engines being rate-limited, the other is
                           the model inventing a reference. Collapsing them into one string
                           would blame the model's arithmetic on the search engines. */
                        function citeUnknownWhy(n, urls) {
                            if (!urls.length) {
                                return CITE_UNRESOLVED_REASON
                                    ? ('no source was returned for this search (' + CITE_UNRESOLVED_REASON + ')')
                                    : 'no source was returned for this search';
                            }
                            if (!Number.isInteger(n) || n < 1) {
                                return 'source number ' + n + ' is not a valid reference';
                            }
                            if (n > urls.length) {
                                return ('the page cites ' + urls.length + ' source'
                                        + (urls.length === 1 ? '' : 's') + ', so [' + n + '] matches none of them');
                            }
                            if (!urls[n - 1]) return 'source ' + n + ' has no address on this page';
                            return 'the address recorded for source ' + n + ' is not a web link';
                        }

                        function citeUnknownPillEl(nums, raw, urls) {
                            const indices = [];
                            for (const n of nums) {
                                if (Number.isInteger(n) && n >= 1 && indices.indexOf(n) === -1) indices.push(n);
                            }
                            const wrap = document.createElement('span');
                            /* Indices in the class name for the same reason the resolved
                               pill carries them: the streaming reconcile matches nodes by
                               nodeSig, and a badge that changed shape has to change sign. */
                            wrap.className = 'sxng-cite sxng-cite-unresolved sxng-cite-'
                                + (indices.length ? indices.join('-') : 'x');

                            const btn = document.createElement('button');
                            btn.type = 'button';
                            btn.className = 'sxng-cite-btn';
                            /* No source, so no host, so no favicon: pass nothing and get the
                               plain disc. An <img> here would fire a request per unresolved
                               pill for a host we cannot even name. */
                            btn.appendChild(citePillIconEl(''));
                            btn.appendChild(citeTextEl('sxng-cite-label', CITE_UNKNOWN_LABEL));
                            const extra = indices.length - 1;
                            if (extra > 0) btn.appendChild(citeTextEl('sxng-cite-more', '+' + extra));
                            btn.setAttribute('aria-label',
                                indices.length === 1
                                    ? 'Source could not be resolved'
                                    : indices.length + ' sources could not be resolved');
                            btn.setAttribute('aria-haspopup', 'menu');
                            wrap.appendChild(btn);

                            /* One picked row per marker, flagged, so the menu counts the same
                               number the label promises -- and so citeShow, which refuses an
                               empty `picked`, opens this menu the same way it opens a real
                               one. `literal` stays empty: an unresolved index is no longer
                               rendered as text anywhere, which is the whole point.

                               The reason is computed here rather than in the row builder
                               because `urls` is in scope now and will not be then: the row
                               is built lazily on hover, long after the list this verdict
                               depends on. */
                            const rows = indices.length ? indices : [0];
                            wrap.__sxng_cite = {
                                picked: rows.map((n) => ({
                                    n: n, url: CITE_UNKNOWN_URL, src: null, unknown: true,
                                    why: citeUnknownWhy(n, urls),
                                })),
                                literal: [],
                                unresolved: true,
                            };
                            wrap.__sxng_cite_text = raw
                                || (indices.length ? indices.map((n) => '[' + n + ']').join('') : '');
                            return wrap;
                        }

                        function citeUnknownRowEl(p) {
                            /* A <div>, not an <a>: there is nowhere to go. */
                            const row = document.createElement('div');
                            row.className = 'sxng-cite-item sxng-cite-item-unknown';
                            row.appendChild(citeTextEl('sxng-cite-fav', ''));
                            const text = document.createElement('span');
                            text.className = 'sxng-cite-text';
                            text.appendChild(citeTextEl('sxng-cite-domain', CITE_UNKNOWN_LABEL));
                            /* The reason, which is why this row exists at all. Computed by
                               the pill when it was built (see citeUnknownWhy): the row is
                               built lazily on hover, by which time the source list the
                               verdict depended on is out of scope. Guarded so a row built
                               without one still says something true rather than "undefined". */
                            text.appendChild(citeTextEl('sxng-cite-snip',
                                'Could not resolve source'
                                + (p.why ? (': ' + p.why) : ' — the page has no source for this marker')
                                + '.'));
                            row.appendChild(text);
                            return row;
                        }

                        /* Favicons arrive as signed /favicon_proxy URLs minted server-side.
                           Accepted only if the string is exactly that route: a data: url would
                           mean a base64 blob per source inlined into every search page
                           (favicon blobs are cached up to 40 KB each and an answer can cite
                           twenty sources), and an absolute third-party URL would send the
                           reader to a resolver directly. The value is built by our own
                           server, so this checks for a regression rather than parsing
                           untrusted input. */
                        function citeFaviconEl(src, domain) {
                            const box = document.createElement('span');
                            box.className = 'sxng-cite-fav';
                            box.setAttribute('aria-hidden', 'true');
                            const initial = (domain || '?').charAt(0).toUpperCase();
                            /* script_root lives in the surrounding IIFE. Read it through
                               typeof so the renderer degrades to the letter avatar instead
                               of throwing if this helper is ever evaluated outside that
                               scope -- the unit tests do exactly that, and a template
                               regression must not take the whole answer down with it. */
                            const root = (typeof script_root !== 'undefined' && script_root) ? script_root : '';
                            const expect = root + '/favicon_proxy?';
                            if (typeof src === 'string' && src.indexOf(expect) === 0) {
                                const img = document.createElement('img');
                                img.src = src;
                                img.alt = '';
                                img.loading = 'lazy';
                                /* A resolver with no icon for this host must fall back to the
                                   letter, not leave a torn-image glyph in the menu. */
                                img.onerror = function () {
                                    box.textContent = '';
                                    box.appendChild(citeTextEl('sxng-cite-fav-initial', initial));
                                };
                                box.appendChild(img);
                            } else {
                                box.appendChild(citeTextEl('sxng-cite-fav-initial', initial));
                            }
                            return box;
                        }

                        /* THE PILL'S ICON: the leading source's favicon, clipped into a
                           circle that is concentric with the pill's own left cap (see the
                           rule in the stylesheet for why the cap needs no overflow:hidden
                           to do the clipping).

                           A source with no favicon gets a plain disc that re-uses the
                           glyph's own background -- currentColor at 0.55 -- rather than
                           inventing a second placeholder. The menu row can afford a letter
                           avatar because it has room for one and sits next to the title; a
                           disc the width of the pill's height has no room for a glyph that
                           would not read as a smudge, and an empty tinted circle is what
                           the pill looked like before favicons existed.

                           Same acceptance rule as the menu row, for the same reason: the
                           value is minted by our own server, so demanding the signed proxy
                           route is a regression alarm. Anything else -- a data: url, a
                           third-party absolute URL -- gets the disc, so a renderer
                           regression cannot quietly start inlining 40 KB blobs per source or
                           sending the reader to a resolver directly.
                           onerror is the same story for a host the resolver has no icon
                           for: degrade to the disc, never to a torn-image glyph. */
                        function citePillIconEl(favicon) {
                            const box = document.createElement('span');
                            box.className = 'sxng-cite-icon sxng-cite-icon-plain';
                            box.setAttribute('aria-hidden', 'true');
                            const root = (typeof script_root !== 'undefined' && script_root) ? script_root : '';
                            const expect = root + '/favicon_proxy?';
                            if (typeof favicon === 'string' && favicon.indexOf(expect) === 0) {
                                const img = document.createElement('img');
                                img.src = favicon;
                                img.alt = '';
                                img.loading = 'lazy';
                                img.decoding = 'async';
                                /* Drop the image and let the disc's own background show:
                                   the box keeps the class that paints the placeholder, so
                                   this is a removal rather than a re-shape. */
                                img.onerror = function () { img.remove(); };
                                box.appendChild(img);
                            }
                            return box;
                        }

                        function citeItemEl(src, url, domain) {
                            /* The row IS the link: middle-click, cmd-click and copy-link all
                               work without a click handler of ours. */
                            const a = document.createElement('a');
                            a.className = 'sxng-cite-item';
                            a.href = url;
                            a.target = '_blank';
                            a.rel = 'noopener noreferrer';
                            a.appendChild(citeFaviconEl(src && src.f, domain));

                            const text = document.createElement('span');
                            text.className = 'sxng-cite-text';
                            /* Title when we have one -- "Wikipedia" reads better than the
                               hostname -- with the domain as the always-available fallback. */
                            const title = (src && typeof src.t === 'string' && src.t.trim()) ? src.t.trim() : domain;
                            text.appendChild(citeTextEl('sxng-cite-domain', title));
                            const snip = (src && typeof src.s === 'string') ? src.s.trim() : '';
                            /* Two-line clamp is CSS; the full text stays in the DOM so a
                               reader who selects it gets the whole snippet. */
                            if (snip) text.appendChild(citeTextEl('sxng-cite-snip', snip));
                            a.appendChild(text);
                            return a;
                        }

                        /* Group adjacent markers before resolving anything: "sentence [1][2]
                           [3]" is two badges, because [1][2] touch and [3] is separated by a
                           space the reader also sees. Adjacency is measured on the raw text,
                           and a comma inside one marker is already one marker, so grouping
                           only ever has to consider whitespace -- plus the one lone comma
                           coalesceCites folds, because this function is handed the combined
                           marker text ("[5], [22]") and would otherwise split it back into
                           two groups and draw two badges for the merge the token pass just
                           made. The two rules are one rule, in two places. */
                        function citeGroups(text) {
                            const groups = [];
                            for (const m of text.matchAll(CITE_MARKER_RX)) {
                                const nums = m[1].split(/\s*,\s*/).map((n) => parseInt(n, 10));
                                const prev = groups.length ? groups[groups.length - 1] : null;
                                const gap = prev ? text.slice(prev.end, m.index) : '';
                                if (prev && (/^\s*$/.test(gap) || CITE_SEPARATOR_RX.test(gap))) {
                                    prev.nums = prev.nums.concat(nums);
                                    prev.end = m.index + m[0].length;
                                    continue;
                                }
                                groups.push({ start: m.index, end: m.index + m[0].length, nums: nums });
                            }
                            return groups;
                        }

                        function renderCitations(text, urls) {
                            const fragment = document.createDocumentFragment();
                            const groups = text ? citeGroups(text) : [];
                            if (!groups.length) {
                                if (text) {
                                    const s = document.createElement('span');
                                    s.className = 'sxng-chunk';
                                    s.textContent = text;
                                    fragment.appendChild(s);
                                }
                                return fragment;
                            }

                            let lastIdx = 0;
                            for (const g of groups) {
                                if (g.start > lastIdx) {
                                    const s = document.createElement('span');
                                    s.className = 'sxng-chunk';
                                    s.textContent = text.substring(lastIdx, g.start);
                                    fragment.appendChild(s);
                                }
                                appendCitationPill(fragment, g.nums, urls,
                                                       text.substring(g.start, g.end));
                                lastIdx = g.end;
                            }
                            if (lastIdx < text.length) {
                                const s = document.createElement('span');
                                s.className = 'sxng-chunk';
                                // Preserve whitespace by not trimming
                                s.textContent = text.substring(lastIdx);
                                fragment.appendChild(s);
                            }
                            return fragment;
                        }

                        function appendCitationPill(fragment, nums, urls, raw) {
                            /* Collapse duplicates: "[1, 1]" and "[1][1]" name one source, and
                               the "+N" counter must not promise a source the reader then sees
                               twice. Insertion order is kept so the first cited source leads
                               both the label and the menu. */
                            const seen = Object.create(null);
                            const picked = [];
                            const literal = [];
                            for (const n of nums) {
                                if (!Number.isInteger(n) || n < 1 || n > urls.length) { literal.push(n); continue; }
                                const cand = urls[n - 1];
                                if (!cand) { literal.push(n); continue; }
                                /* A url that is not an ordinary web link never becomes an
                                   href: the marker stays literal so the reader still sees
                                   the claim the model made. The links here come from engine
                                   results rather than from the model, so this should never
                                   fire -- which is exactly why it is cheap to keep. */
                                if (!SAFE_HREF.test(cand)) { literal.push(n); continue; }
                                if (seen[n]) continue;
                                seen[n] = true;
                                picked.push({ n: n, url: urls[n - 1], src: citeSourceAt(n - 1) });
                            }

                            /* Nothing resolvable: still draw a pill, never the raw marker.

                               Rendering "[1]" as text was the old behaviour and it failed
                               the reader twice over. It looked like markup the model had
                               been allowed to write, and it said nothing about why the
                               citation was empty -- when the ordinary reason is that the
                               engines were rate-limited and returned no organic results at
                               all, which is external, temporary, and worth knowing. A
                               degraded answer used to show 4.7% of its characters as raw
                               "[1][2] [5], [7]" noise across 31 of 36 real answers.

                               So the claim keeps its affordance and gains an explanation:
                               one muted pill per run, whose hover menu says the source
                               could not be resolved and names the engine failure when
                               SearXNG recorded one. The literal markers the model wrote
                               survive on __sxng_cite_text, so "Copy answer" still pastes
                               what the model was sent and a follow-up still round-trips
                               the same markers. */
                            if (!picked.length) {
                                fragment.appendChild(citeUnknownPillEl(nums, raw, urls));
                                return;
                            }

                            const wrap = document.createElement('span');
                            /* The resolved indices belong in the class name, not only in
                               JS state, because the streaming reconcile compares nodes by
                               nodeSig ("tagName|className|href"). A pill that grew from
                               "[1]" to "[1][2]" between two chunks would otherwise keep its
                               old node -- and with it a stale hover menu -- while its
                               children were quietly reconciled to the new shape. */
                            wrap.className = 'sxng-cite sxng-cite-' + picked.map((p) => p.n).join('-');

                            const btn = document.createElement('button');
                            btn.type = 'button';
                            btn.className = 'sxng-cite-btn';

                            /* The leading picked source, computed HERE rather than at the
                               label. The icon and the label are two renderings of one fact
                               -- "this badge is about en.wikipedia.org" -- and if the icon
                               were taken from picked[0] while the label walks forward to the
                               first entry with a parseable domain, a leading source with a
                               malformed url would put one site's favicon next to another
                               site's name. Both now come from the same variable, and the
                               suite asserts they agree. */
                            let lead = null;
                            let labelDomain = '';
                            for (const p of picked) {
                                const d = citeDomain(p.url);
                                if (d) { lead = p; labelDomain = d; break; }
                            }
                            btn.appendChild(citePillIconEl(lead && lead.src ? lead.src.f : ''));

                            /* The label is the leading source's domain and "+N" counts the
                               EXTRA SOURCES. Not distinct domains: "[1, 2]" citing two
                               articles on the same site is still two sources the reader has
                               to open, and hiding the count because the host repeats would
                               understate what the badge opens onto. */
                            btn.appendChild(citeTextEl('sxng-cite-label', labelDomain || 'sources'));
                            const extra = picked.length - 1;
                            if (extra > 0) btn.appendChild(citeTextEl('sxng-cite-more', '+' + extra));

                            const names = picked.map((p) => citeDomain(p.url)).join(', ');
                            btn.setAttribute('aria-label',
                                picked.length === 1 ? ('Source: ' + names) : (picked.length + ' sources: ' + names));
                            btn.setAttribute('aria-haspopup', 'menu');
                            wrap.appendChild(btn);

                            /* What the overlay needs, hung off the badge rather than kept in
                               a registry: the streaming reconcile destroys and recreates
                               these nodes on every pass, so any side table keyed by node
                               would leak, and the binding below delegates from the container
                               and must be able to recover the payload from the node it was
                               handed. */
                            wrap.__sxng_cite = { picked: picked, literal: literal };
                            /* The literal markers the model actually wrote, kept verbatim so
                               "Copy answer" pastes what the model was sent rather than the
                               chrome we drew on top of it. */
                            wrap.__sxng_cite_text = raw || picked.map((p) => '[' + p.n + ']').join('');
                            fragment.appendChild(wrap);
                        }

                        /* --------------------------------------------------------------------
                           THE MENU IS A BODY-LEVEL OVERLAY, not a child of the pill.

                           While collapsed, #sxng-answer-wrap carries a max-height with
                           overflow:hidden (one rule in the stylesheet; its exact value is
                           deliberately not restated here -- a number copied into prose goes
                           stale the day someone retunes the clamp). A menu inside the pill
                           would therefore be clipped the moment the answer ran past that
                           clamp -- the common case, and precisely when a menu is most
                           needed. A single
                           fixed-position overlay escapes every clipping and transformed
                           ancestor, and one shared node is cheaper than one per badge.
                           -------------------------------------------------------------------- */
                        const CITE_MENU_HIDE_MS = 160;
                        let citeOverlay = null;
                        let citeOwner = null;
                        let citeHideTimer = 0;

                        function citeOverlayEl() {
                            if (citeOverlay && citeOverlay.isConnected) return citeOverlay;
                            const el = document.createElement('div');
                            el.className = 'sxng-cite-menu';
                            el.setAttribute('role', 'menu');
                            document.body.appendChild(el);
                            citeOverlay = el;
                            /* Hover intent: leaving the badge or the menu starts a short
                               timer, and entering the other cancels it. Without this, the
                               diagonal path from badge to menu crosses dead space and the
                               menu vanishes before the pointer arrives. */
                            el.addEventListener('mouseenter', () => citeKeepOpen());
                            el.addEventListener('mouseleave', () => citeScheduleHide());
                            return el;
                        }

                        function citeBuild(picked, literal) {
                            const el = citeOverlayEl();
                            el.textContent = '';
                            for (const p of picked) {
                                if (p.unknown) { el.appendChild(citeUnknownRowEl(p)); continue; }
                                el.appendChild(citeItemEl(p.src, p.url, citeDomain(p.url)));
                            }
                            /* Keep unresolvable indices visible rather than dropping them: a
                               silently vanishing "[7]" would leave the reader wondering
                               whether the model invented it. */
                            if (literal.length) {
                                el.appendChild(citeTextEl('sxng-cite-state',
                                    literal.map((n) => '[' + n + ']').join(' ') + ' has no matching source'));
                            }
                            return el;
                        }

                        function citePosition(el, anchor) {
                            /* Reset first: a stale inline offset from the last badge would
                               compound with this one's geometry. */
                            el.style.left = '';
                            el.style.top = '';
                            const box = anchor.getBoundingClientRect();
                            const gap = 6;
                            const w = el.offsetWidth || 1;
                            const h = el.offsetHeight || 1;
                            const margin = 8;

                            /* Prefer below; flip above only when below does not fit and above
                               does. If neither fits, below wins with a scrollable menu, since
                               anchoring to the badge the reader is looking at matters more
                               than the last row. */
                            const below = box.bottom + gap;
                            const above = box.top - gap - h;
                            const top = (below + h > window.innerHeight - margin && above > margin)
                                ? above : below;

                            /* Keep it on screen horizontally: the answer column can be narrow
                               and the badge can sit near the right edge. */
                            let left = box.left;
                            if (left + w > window.innerWidth - margin) left = Math.max(margin, window.innerWidth - margin - w);
                            el.style.top = Math.round(Math.max(margin, Math.min(top, window.innerHeight - margin - h))) + 'px';
                            el.style.left = Math.round(left) + 'px';
                        }

                        function citeShow(anchor) {
                            const data = anchor.__sxng_cite;
                            if (!data || !data.picked.length) return;
                            citeKeepOpen();
                            const el = citeBuild(data.picked, data.literal);
                            el.classList.add('sxng-cite-menu-open');
                            citePosition(el, anchor);
                            citeOwner = anchor;
                        }

                        function citeHideNow() {
                            citeKeepOpen();
                            if (!citeOverlay) return;
                            citeOverlay.classList.remove('sxng-cite-menu-open');
                            citeOwner = null;
                        }

                        function citeKeepOpen() {
                            if (citeHideTimer) { clearTimeout(citeHideTimer); citeHideTimer = 0; }
                        }

                        function citeScheduleHide() {
                            citeKeepOpen();
                            citeHideTimer = setTimeout(citeHideNow, CITE_MENU_HIDE_MS);
                        }

                        /* Delegated from the answer container: badges are created and
                           destroyed by the streaming reconcile, so per-node listeners would
                           leak and would miss nodes added after this ran. */
                        function citeFromTarget(target) {
                            if (!target || !target.closest) return null;
                            return target.closest('.sxng-cite');
                        }

                        /* pointerover/pointerout rather than enter/leave: those are the
                           bubbling pair, and the listeners are delegated from the answer
                           container because the streaming reconcile replaces badges under
                           us. enter/leave would only ever fire on the container itself. */
                        function citeOnPointerOver(evt) {
                            const pill = citeFromTarget(evt.target);
                            if (!pill || pill === citeOwner) return;
                            citeShow(pill);
                        }

                        function citeOnPointerOut(evt) {
                            const pill = citeFromTarget(evt.target);
                            if (!pill || pill !== citeOwner) return;
                            /* Still inside the same badge (button to label) or moving into
                               the menu itself: not a leave. */
                            const to = evt.relatedTarget;
                            if (to && (pill.contains(to) || (citeOverlay && citeOverlay.contains(to)))) return;
                            citeScheduleHide();
                        }

                        /* Touch has no hover, and keyboard users cannot hover at all: tap and
                           focus open the same menu, and Escape or a tap elsewhere closes it. */
                        function citeOnActivate(evt) {
                            const pill = citeFromTarget(evt.target);
                            if (!pill) return;
                            if (citeOwner === pill) { citeHideNow(); return; }
                            citeShow(pill);
                        }

                        /* Set while we move focus ourselves. Returning focus to the badge
                           after closing fires focusin, which would immediately reopen the
                           menu -- so Escape appeared to do nothing at all. */
                        let citeSuppressFocus = false;

                        function citeOnFocusIn(evt) {
                            if (citeSuppressFocus) return;
                            const pill = citeFromTarget(evt.target);
                            if (pill) citeShow(pill);
                        }

                        function citeOnKeynav(evt) {
                            /* Tab out of the badge closes it, unless focus has travelled into
                               the menu -- which is the whole point of it being focusable. */
                            if (evt.key !== 'Tab' || !citeOwner) return;
                            const to = evt.relatedTarget;
                            if (to && citeOverlay && citeOverlay.contains(to)) return;
                            citeHideNow();
                        }

                        function citeOnDismiss(evt) {
                            if (evt.key === 'Escape') {
                                const was = citeOwner;
                                /* Only restore focus when closing would otherwise throw it
                                   away -- i.e. the reader had tabbed into the menu. A menu
                                   opened by hover or tap leaves focus where it was, and
                                   moving it there unbidden is both surprising and the
                                   reason the menu snapped straight back open. */
                                const inMenu = citeOverlay && document.activeElement
                                    && citeOverlay.contains(document.activeElement);
                                citeHideNow();
                                if (inMenu && was) {
                                    const b = was.querySelector('.sxng-cite-btn');
                                    if (b) {
                                        citeSuppressFocus = true;
                                        b.focus();
                                        citeSuppressFocus = false;
                                    }
                                }
                                return;
                            }
                            if (citeOverlay && evt.target && citeOverlay.contains(evt.target)) return;
                            if (citeFromTarget(evt.target)) return;
                            citeHideNow();
                        }

                        function citeOnScroll(evt) {
                            /* Registered in the capture phase, so this also fires when the
                               menu scrolls itself: element scroll events do not bubble, and
                               capture on window is the only way to learn that a nested
                               scroller moved. Closing is correct for every scroller except
                               one -- the menu cannot move away from its anchor, it is the
                               anchor's neighbour -- and a reader who drags it to reach the
                               seventh source was just told the answer was too long to read. */
                            if (citeOverlay && evt.target && citeOverlay.contains(evt.target)) return;
                            citeHideNow();
                        }

                        let citeDismissBound = false;

                        function citeBindDismiss() {
                            /* Must not depend on the overlay existing: it is created on the
                               first hover, long after this runs, so guarding on it left
                               Escape and click-outside permanently unbound. */
                            if (citeDismissBound) return;
                            citeDismissBound = true;
                            document.addEventListener('keydown', citeOnDismiss, true);
                            document.addEventListener('pointerdown', citeOnDismiss, true);
                            /* Scroll and resize move the badge but not the fixed overlay, so
                               the menu would drift away from its anchor; closing is cheaper
                               and less surprising than repositioning under the pointer. The
                               scroll handler is not citeHideNow itself -- see citeOnScroll. */
                            window.addEventListener('scroll', citeOnScroll, true);
                            window.addEventListener('resize', citeHideNow, true);
                        }


                        // Local patch (2026-09-29): render a safe markdown subset instead of
                        // plain text. Everything is built with createElement/textContent and
                        // the only tags ever created are the ones listed here, so markup that
                        // arrives from the model or from an injected search snippet stays
                        // inert text -- no innerHTML, no sanitizer dependency, same XSS
                        // posture as the original textContent renderer.
                        const makeCitationNodes = (token, urlList) => renderCitations(token, urlList);

                        /* Link alternative comes first so "[label](url)" wins over the
                           citation alternative (which would match the "[label]" part and
                           leave "(url)" as stray text). The url character class excludes
                           quotes, angle brackets and parentheses so a href can never
                           carry markup, and the scheme is pinned to http(s) so a model-
                           or snippet-authored "javascript:" target is inert text.
                           Group order: 2=label 3=url 4/5=bold 6/7=italic 8=code
                           9=citation -- every consumer below must match this. */

                        function mdLinkEl(label, url) {
                            const a = document.createElement('a');
                            // Defence in depth: the regex already pins the scheme, but a
                            // rewritten/normalised URL must still pass before it lands in
                            // an href. Anything else degrades to inert text.
                            if (!SAFE_HREF.test(url)) {
                                const s = document.createElement('span');
                                s.className = 'sxng-chunk';
                                s.textContent = label;
                                return s;
                            }
                            a.href = url;
                            a.target = '_blank';
                            a.rel = 'noopener noreferrer';
                            a.className = 'sxng-md-a';
                            // Plain text, not renderInline: a label containing "[1]" would
                            // otherwise nest an <a> inside this <a>.
                            a.textContent = label;
                            return a;
                        }

                        /* ============================================================================
                        INLINE RENDERER v2  --  replaces the single-alternation INLINE_RX approach.

                        The previous renderer matched emphasis with one flat regex
                        (\*\*([^*_]+)\*\*|_([^_\n]+)_|`([^`\n]+)`|...). A regex cannot express the
                        two things that decide whether a run of *, _ or ~ is emphasis at all:

                        1. FLANKING -- what surrounds the run. Without it, underscores inside
                        identifiers are eaten: "LLM_CACHE_TTL_DAYS" rendered as
                        LLM<em>CACHE</em>TTL_DAYS and "self._sweep()" as self.<em>sweep</em>().
                        This plugin renders a *lot* of identifiers, env var names and SQL, so
                        that was the single most damaging defect.
                        2. NESTING -- "**bold *and em***" came out as *<em>bold </em>and em***,
                        because a regex cannot pair overlapping runs.

                        Also absent: backslash escapes (\\* rendered as <em>, not a literal *),
                        multi-backtick code spans, strikethrough, and autolinks. And citations could
                        not appear inside emphasis at all, because emphasis consumed its content as
                        plain text.

                        This is a real tokenizer: a scan that emits opaque tokens (code spans,
                        autolinks, links, citations, escaped characters) plus delimiter runs, then a
                        delimiter-stack pass that pairs them by the CommonMark flanking rules.

                        SECURITY INVARIANT -- unchanged and load-bearing. Nothing here ever touches
                        innerHTML. Every node is createElement/textContent, the set of tags produced
                        is closed and listed in TAGS, and every URL passes SAFE_HREF before it can
                        become an href. SearXNG serves no CSP header, so this layer is the defence.
                        ========================================================================= */

                        /* The closed set of elements this renderer may create. Anything
                           a model or an injected snippet can write must map to text or
                           to one of these -- never to a tag of the author's choosing. */
                        const INLINE_TAGS = ['a', 'strong', 'em', 'del', 'code', 'span'];

                        /* Only these schemes may reach an href. http(s) plus mailto:
                           (added for <user@example.com> autolinks, which are inert by
                           construction). Everything else -- javascript:, data:, vbscript:,
                           file:, and any future surprise -- degrades to plain text.
                           Deliberately an allow-list, not a deny-list: a deny-list is
                           always missing the newest trick. */
                        const SAFE_HREF = /^(?:https?:\/\/[^\s"'<>`]+|mailto:[^\s"'<>`@]+@[^\s"'<>`@.]+\.[^\s"'<>`@]+)$/i;

                        const EMPH_CHARS = '*_~';
                        const PUNCT_RE = /[!-/:-@[-`{-~\u00A1\u00A7\u00AB\u00BB\u2014\u2018\u2019\u201C\u201D]/;
                        const WS_RE = /\s/;

                        const codeSpanEl = (text) => {
                            const c = document.createElement('code');
                            c.className = 'sxng-md-code';
                            c.textContent = text;
                            return c;
                        };

                        /* ---- Flanking -------------------------------------------------
                           Copied from CommonMark's definition because it is exactly the
                           rule a regex cannot express. For a run of `ch` starting at i
                           with length len, looking at the character before the run and
                           the character after it:

                             left-flanking  = not followed by whitespace, and either not
                                            followed by punctuation or preceded by
                                            whitespace/punctuation
                             right-flanking = mirror image.

                           An opener must be left-flanking; a closer must be
                           right-flanking. "_" is stricter than "*": it may not open
                           when it is also right-flanking unless preceded by punctuation,
                           and may not close when also left-flanking unless followed by
                           punctuation. That asymmetry is what keeps snake_case,
                           SCREAMING_SNAKE and accessed_at, 0) intact while "a _b_ c"
                           still emphasises. "~" (GFM strikethrough) follows the same
                           strict rule as "_" -- so "10~20~30" stays literal. */
                        const flanking = (prevCh, nextCh) => {
                            const prevWs = prevCh === '' || WS_RE.test(prevCh);
                            const nextWs = nextCh === '' || WS_RE.test(nextCh);
                            const prevPunc = prevCh !== '' && PUNCT_RE.test(prevCh);
                            const nextPunc = nextCh !== '' && PUNCT_RE.test(nextCh);
                            return {
                                left: !nextWs && (!nextPunc || prevWs || prevPunc),
                                right: !prevWs && (!prevPunc || nextWs || nextPunc),
                            };
                        };

                        /* Explicit pair of predicates rather than one clever boolean, so
                           the asymmetry between "*" and "_" / "~" is readable at the
                           call site. For "_" and "~": may open when left-flanking and
                           either not right-flanking or preceded by punctuation. */
                        const openerAllowed = (ch, prevCh, nextCh) => {
                            const fl = flanking(prevCh, nextCh);
                            if (!fl.left) return false;
                            // "*" is permissive, and so is "~": GFM deliberately
                            // makes strikethrough intraword, so "a~~b~~c" strikes.
                            // "_" alone keeps the strict rule that protects
                            // snake_case identifiers.
                            if (ch === '*' || ch === '~') return true;
                            const prevPunc = prevCh !== '' && PUNCT_RE.test(prevCh);
                            const prevWs = prevCh === '' || WS_RE.test(prevCh);
                            return !fl.right || prevWs || prevPunc;
                        };
                        const closerAllowed = (ch, prevCh, nextCh) => {
                            const fl = flanking(prevCh, nextCh);
                            if (!fl.right) return false;
                            if (ch === '*' || ch === '~') return true;
                            const nextPunc = nextCh !== '' && PUNCT_RE.test(nextCh);
                            const nextWs = nextCh === '' || WS_RE.test(nextCh);
                            return !fl.left || nextWs || nextPunc;
                        };

                        /* ---- Phase 1: tokenize --------------------------------------
                           Emits a flat token list. Escapes and code spans are consumed
                           here so their contents can never be read as emphasis. */
                        function tokenizeInline(text) {
                            const toks = [];
                            const n = text.length;
                            let i = 0, plain = '';

                            const pushPlain = () => {
                                if (plain) { toks.push({ t: 'text', v: plain }); plain = ''; }
                            };
                            const at = (k) => (k >= 0 && k < n ? text[k] : '');

                            while (i < n) {
                                const c = text[i];

                                /* Backslash escape: ASCII punctuation is taken literally
                                   and, crucially, is never a delimiter or a link opener.
                                   A backslash before a non-punctuation character is
                                   itself literal (CommonMark rule). */
                                if (c === '\\' && i + 1 < n && PUNCT_RE.test(text[i + 1])) {
                                    plain += text[i + 1];
                                    i += 2;
                                    continue;
                                }

                                /* Code span: a run of N backticks closes only on a run of
                                   exactly N backticks, so `a ` b` inside doubles works.
                                   Content is opaque -- no emphasis, no citations. */
                                if (c === '`') {
                                    let run = 0;
                                    while (i + run < n && text[i + run] === '`') run++;
                                    let j = i + run, closer = -1;
                                    while (j < n) {
                                        if (text[j] === '`') {
                                            let r2 = 0;
                                            while (j + r2 < n && text[j + r2] === '`') r2++;
                                            if (r2 === run) { closer = j; break; }
                                            j += r2;
                                        } else j++;
                                    }
                                    if (closer !== -1) {
                                        pushPlain();
                                        let body = text.slice(i + run, closer);
                                        /* CommonMark: strip one space each side, but only
                                           when both sides have one and the content is not
                                           all whitespace -- that is how a literal leading
                                           backtick is expressed inside a span. */
                                        if (body.length >= 2 && /^ /.test(body) && / $/.test(body) && body.trim() !== '') {
                                            body = body.slice(1, -1);
                                        }
                                        toks.push({ t: 'code', v: body });
                                        i = closer + run;
                                        continue;
                                    }
                                    // Unterminated: the backticks are ordinary text.
                                    plain += '`'.repeat(run);
                                    i += run;
                                    continue;
                                }

                                /* Autolink: <scheme://...> or <mailto:...>. Anything
                                   else inside angle brackets is literal text, which
                                   textContent already renders harmlessly. */
                                if (c === '<') {
                                    const m = /^<((?:https?|mailto):[^\s<>\\]*)>/gi.exec(text.slice(i));
                                    if (m) { pushPlain(); toks.push({ t: 'autolink', href: m[1], label: m[1] }); i += m[0].length; continue; }
                                    /* Bare email autolink: CommonMark treats
                                       <user@example.com> as a mailto link. The href
                                       gets the mailto: prefix so it clears SAFE_HREF;
                                       the visible label stays the bare address. */
                                    const em = /^<([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})>/.exec(text.slice(i));
                                    if (em) { pushPlain(); toks.push({ t: 'autolink', href: 'mailto:' + em[1] + '@' + em[2], label: em[1] + '@' + em[2] }); i += em[0].length; continue; }
                                    plain += '<'; i++; continue;
                                }

                                /* Bracket: an inline link, a citation, or literal text.
                                   Tried in that order, matching the old renderer's
                                   precedence so "[1]" never swallows a real link. */
                                if (c === '[') {
                                    const lm = /^\[([^\]\n]*)\]\(\s*([^\s)]*)\s*\)/.exec(text.slice(i));
                                    if (lm) {
                                        pushPlain();
                                        toks.push({ t: 'link', label: lm[1], url: lm[2] });
                                        i += lm[0].length;
                                        continue;
                                    }
                                    /* Width must match CITE_MARKER_RX exactly; see the note
                                       there for why three digits and not two. Two grammars
                                       that disagree is how a marker becomes prose: the
                                       tokenizer hands "[121]" to the plain-text branch, and
                                       only a second pass over that text could rescue it --
                                       which loses the adjacency merge, because by then the
                                       neighbouring marker is a different token. */
                                    const cm = /^\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]/.exec(text.slice(i));
                                    if (cm) {
                                        pushPlain();
                                        toks.push({ t: 'cite', v: cm[0] });
                                        i += cm[0].length;
                                        continue;
                                    }
                                    /* Provenance markers -- "[*]", "[INFOBOX]",
                                       "[KNOWLEDGE GRAPH]" -- mean "general
                                       knowledge", not content, and are dropped.
                                       They MUST be consumed as tokens here rather
                                       than stripped later: the "*" inside "[*]"
                                       would otherwise be scanned as an emphasis
                                       delimiter, and two such markers in one
                                       paragraph would pair with each other and
                                       italicise everything between them. */
                                    const pm = /^\[(?:\*|INFOBOX|KNOWLEDGE GRAPH)\]/.exec(text.slice(i));
                                    if (pm) {
                                        pushPlain();
                                        toks.push({ t: 'prov' });
                                        i += pm[0].length;
                                        continue;
                                    }
                                    plain += '['; i++; continue;
                                }

                                /* Delimiter run for emphasis / strikethrough. */
                                if (EMPH_CHARS.indexOf(c) !== -1) {
                                    let run = 0;
                                    while (i + run < n && text[i + run] === c) run++;
                                    const prevCh = at(i - 1);
                                    const nextCh = at(i + run);
                                    pushPlain();
                                    toks.push({
                                        t: 'delim', ch: c, len: run,
                                        open: openerAllowed(c, prevCh, nextCh),
                                        close: closerAllowed(c, prevCh, nextCh),
                                    });
                                    i += run;
                                    continue;
                                }

                                plain += c;
                                i++;
                            }
                            pushPlain();
                            return toks;
                        }

                        /* ---- Phase 2: pair the delimiter runs -------------------------
                           Left-to-right over closers; each pairs with the nearest
                           still-open opener of the same character. A pair consumes two
                           characters when both sides still have at least two (strong),
                           otherwise one (em), and any leftover stays in place so a
                           run like "***" can pair twice -- which is what turns
                           "***x***" into em(strong(x)) and "**bold *and em***" into
                           strong("bold " + em("and em")). */
                        /* Ceiling on delimiter runs above which pairing is skipped
                           entirely. Pairing costs O(delimiters * tokens), so this
                           bounds the worst case at entry instead of trying to stop
                           it partway through. Set far above any real answer (a long
                           one uses a few dozen runs), so hitting it means the input
                           was delimiter-dense by construction. */
                        const MAX_DELIM_RUNS = 1000;

                        /* Pair emphasis runs. Caller guarantees the delimiter count is
                           within MAX_DELIM_RUNS, so no work budget is needed here --
                           and crucially nothing is cut off partway. */
                        function pairEmphasis(toks) {
                            for (let i = 0; i < toks.length; i++) {
                                const cl = toks[i];
                                if (cl.t !== 'delim' || !cl.close || cl.len <= 0) continue;
                                // "~" is strikethrough's character alone; pairing it
                                // here would turn a leftover tilde into <em>/<strong>.
                                if (cl.ch === '~') continue;
                                let op = -1;
                                for (let j = i - 1; j >= 0; j--) {
                                    const c2 = toks[j];
                                    if (c2.t === 'delim' && c2.ch === cl.ch && c2.open && c2.len > 0) { op = j; break; }
                                }
                                if (op === -1) continue;

                                const o = toks[op];
                                const strong = o.len >= 2 && cl.len >= 2;
                                const use = strong ? 2 : 1;
                                o.len -= use;
                                cl.len -= use;

                                // Recurse into the inside before building: the inner
                                // tokens may hold their own pairs, and building them raw
                                // would leave "*and em*" as literal text inside the
                                // strong. Each slice is strictly smaller, so this
                                // terminates.
                                const inner = buildInlineNodes(pairEmphasis(toks.slice(op + 1, i)), false);
                                const wrap = document.createElement(strong ? 'strong' : 'em');
                                wrap.appendChild(inner);

                                const repl = [];
                                if (o.len > 0) repl.push({ t: 'delim', ch: o.ch, len: o.len, open: o.open, close: o.close });
                                repl.push({ t: 'node', node: wrap });
                                if (cl.len > 0) repl.push({ t: 'delim', ch: cl.ch, len: cl.len, open: cl.open, close: cl.close });
                                toks.splice(op, i - op + 1, ...repl);
                                // Rescan from the replacement so a leftover closer pairs
                                // again on this same pass.
                                i = op - 1;
                            }
                            return toks;
                        }

                        /* Leftover delimiter runs that never paired are ordinary text --
                           exactly what the reader expects from an unmatched "**". */
                        const delimText = (t) => t.ch.repeat(t.len);

                        /* The url list is needed by citation nodes built at any depth
                           of nesting. Declared before its readers rather than after:
                           "let" hoists into a temporal dead zone, so a call made
                           before a later-positioned declaration would throw. Passed
                           through a binding rather than threaded as an argument
                           through every helper, matching how the previous
                           implementation kept it implicit. */
                        let currentUrlList = [];

                        /* chunkPlain: true at the top level, where .sxng-chunk is the
                           unit the fade-in animation and the streaming reconcile both
                           key off. Passed as false for the inside of emphasis and
                           strikethrough: the previous renderer put a bare text node
                           there, and a chunk per nested run would give every word
                           inside a <strong> its own fade. */
                        /* Merge runs of literal text -- ordinary text plus any
                           delimiter that never paired -- into one token. Kept as
                           separate nodes they would split a sentence into several
                           spans that all share the same nodeSig
                           ("SPAN|sxng-chunk|"), so the streaming reconcile would
                           match them positionally by coincidence, and each would
                           carry its own fade-in where the old renderer had one. */
                        function coalescePlain(toks) {
                            const out = [];
                            for (const tk of toks) {
                                // Dropped markers emit nothing, so the text either
                                // side of one was contiguous: skip the marker and let
                                // the runs below merge straight across it.
                                if (tk.t === 'prov') continue;
                                const lit = tk.t === 'text' ? tk.v : (tk.t === 'delim' ? delimText(tk) : null);
                                if (lit !== null) {
                                    const prev = out.length ? out[out.length - 1] : null;
                                    if (prev && prev.t === 'text') { prev.v += lit; continue; }
                                    out.push({ t: 'text', v: lit });
                                    continue;
                                }
                                out.push(tk);
                            }
                            return out;
                        }


                        /* Adjacent citation markers become ONE badge.

                           The tokenizer emits a token per marker, so "[1][2]" and "[1] [2]"
                           arrive as two tokens -- grouping inside renderCitations cannot see
                           them together, because by then they are two independent nodes and
                           each would draw its own chip for one sentence. The merge therefore
                           has to happen here, while the token stream still shows them
                           side by side.

                           What may sit between them is decided by one question: does the
                           reader SEE anything there? Anything they cannot see is chrome
                           around the pair and the markers join into one badge:

                             * whitespace. The ordinary case.
                             * a dropped provenance marker. coalescePlain has already
                               removed the "[*]", so nothing visible separates the two.
                             * a lone comma. A model that means one claim with two
                               references writes them as a list -- "averages $21,549 [5],
                               [22]" -- and the reader is not being told two separate
                               things; the comma is punctuation around the pair exactly as
                               the space is. A chip per marker renders that as
                               "(cargurus.com), (caranddriver.com)" where one badge reading
                               "(cargurus.com +1)" is the honest picture. This was the whole
                               of the measured problem: the only separator observed in 59
                               live answers, 18 pairs across 3 of them.
                             * an emphasis wrapper that holds nothing but a badge. After
                               pairEmphasis, "**[1]** **[2]**" is two <strong> elements
                               each containing one pill and no text, with a space between
                               them -- two chips bolted onto one clause, which is exactly
                               the complaint above in a different costume. Deleting the
                               wrapper costs the reader nothing they can see: the wrapper
                               holds no text of its own, and .sxng-cite-btn sets its own
                               font-weight, so the badge looks the same bold or not.

                           What blocks a merge is anything the reader can see. "sells 5% [1],
                           ships 10% [2]" keeps two badges -- the gap there holds a claim,
                           not just punctuation. A semicolon is excluded on purpose: it joins
                           independent clauses often enough that two badges is the correct
                           reading, and no semicolon-separated pair appeared in the corpus to
                           argue otherwise.

                           An unmatched "**" is literal text, so it must not be treated as
                           chrome. That is decided here rather than at the delimiter pass:
                           this function runs AFTER pairEmphasis, so by now an invisible run
                           has already become a 'node' token and a visible one is still a
                           'delim'/'text' token. Both kinds were indistinguishable upstream,
                           which is what made the earlier version of this rule refuse to
                           merge across emphasis at all.

                           Both halves of the rule must be honoured in citeGroups too, which
                           re-groups the combined marker text -- a rule kept in one of the
                           two places is a rule that does not exist. */
                        function coalesceCites(toks) {
                            /* A run that holds nothing but one badge. Structural rather
                               than textual: the badge's own label is text, so comparing
                               textContent against nothing would never match, while asking
                               whether the wrapper has exactly one child and that child is
                               the pill asks the right question -- does the wrapper own any
                               visible character of its own. */
                            const isPillOnlyNode = (tk) => tk.t === 'node' && !!tk.node
                                && tk.node.childNodes.length === 1
                                && tk.node.firstChild.nodeType === 1
                                && tk.node.firstChild.classList
                                && tk.node.firstChild.classList.contains('sxng-cite');
                            const isCiteEnd = (tk) => tk.t === 'cite' || isPillOnlyNode(tk);
                            const isCiteGap = (tk) => tk.t === 'ws'
                                || (tk.t === 'text' && CITE_SEPARATOR_RX.test(tk.v));
                            /* The markers a citation contributes, in the form the model
                               wrote them: a 'cite' token carries its own text, and a badge
                               built inside an emphasis run keeps the literal markers it
                               replaced on __sxng_cite_text for the copy contract -- which
                               is the same string the merge has to reproduce, so the paste
                               contract survives the join. */
                            const citeTextOf = (tk) => {
                                if (tk.t === 'cite') return tk.v;
                                /* The marker string hangs off the badge, not the emphasis
                                   wrapper that happens to hold it -- see
                                   __sxng_cite_text where the pill is built. */
                                const pill = tk.node && tk.node.firstChild;
                                return (pill && pill.__sxng_cite_text) || '';
                            };

                            const merged = [];
                            for (const tk of toks) {
                                if (tk.t === 'cite' || isPillOnlyNode(tk)) {
                                    const head = citeTextOf(tk);
                                    /* Walk back over chrome. Whitespace is held as 'ws'
                                       rather than 'text' precisely so a merge can tell
                                       "spacing that turned out to sit between two
                                       citations" from ordinary prose spacing. */
                                    let j = merged.length;
                                    while (j > 0 && isCiteGap(merged[j - 1])) j--;
                                    /* Both sides must actually carry their marker text.
                                       The joined string becomes the copy contract for the
                                       merged badge, so merging onto a badge that has none
                                       would delete markers the model wrote -- pasting the
                                       answer would quietly lose a citation. Leaving them
                                       as two chips costs a little tidiness; losing a
                                       citation is not on the table. */
                                    const tail = (j > 0 && isCiteEnd(merged[j - 1])) ? citeTextOf(merged[j - 1]) : '';
                                    if (head && tail) {
                                        /* The gap is rebuilt from the tokens being
                                           absorbed, so the joined marker string stays
                                           what the reader saw between the two chips
                                           ("[1], [2]" pastes as "[1], [2]", and
                                           citeGroups applies the same adjacency rule to
                                           it). */
                                        const gap = merged.slice(j).map((x) => x.v).join('');
                                        merged[j - 1] = { t: 'cite', v: tail + gap + head };
                                        merged.length = j;
                                        continue;
                                    }
                                    if (tk.t === 'cite') { merged.push(tk); continue; }
                                }
                                /* Held as 'ws' rather than 'text' so a later merge can tell
                                   "whitespace that turned out to sit between two citations"
                                   from whitespace that is ordinary prose spacing. */
                                if (tk.t === 'text' && tk.v && /^\s+$/.test(tk.v)) {
                                    merged.push({ t: 'ws', v: tk.v });
                                    continue;
                                }
                                merged.push(tk);
                            }
                            /* Whitespace that never ended up between two citations is real
                               text and must render: dropping it would weld words together. */
                              return merged.map((tk) => (tk.t === 'ws' ? { t: 'text', v: tk.v } : tk));
                        }

                        function buildInlineNodes(toks, chunkPlain) {
                            const raw = chunkPlain === false;
                            const frag = document.createDocumentFragment();
                            for (const tk of coalesceCites(coalescePlain(toks))) {
                                switch (tk.t) {
                                    case 'text': {
                                        if (!tk.v) continue;
                                        if (raw) { frag.appendChild(document.createTextNode(tk.v)); continue; }
                                        const s = document.createElement('span');
                                        s.className = 'sxng-chunk';
                                        s.textContent = tk.v;
                                        frag.appendChild(s);
                                        continue;
                                    }
                                    case 'code': frag.appendChild(codeSpanEl(tk.v)); continue;
                                    case 'cite': frag.appendChild(makeCitationNodes(tk.v, currentUrlList)); continue;

                                    case 'autolink': frag.appendChild(mdLinkEl(tk.label, tk.href)); continue;
                                    case 'link': frag.appendChild(mdLinkEl(tk.label, tk.url)); continue;
                                    case 'node': frag.appendChild(tk.node); continue;
                                    case 'delim': {
                                        const s = document.createElement('span');
                                        s.className = 'sxng-chunk';
                                        s.textContent = delimText(tk);
                                        frag.appendChild(s);
                                        continue;
                                    }
                                    default: continue;
                                }
                            }
                            return frag;
                        }

                        /* ---- Strikethrough pairing (GFM "~~text~~") -------------------
                           Kept separate from emphasis so the "del" tag choice is
                           obvious, and so "~" never becomes italic or bold. Runs pair
                           greedily from the inside out, like emphasis. */
                        function pairStrike(toks) {
                            for (let i = 0; i < toks.length; i++) {
                                const cl = toks[i];
                                if (cl.t !== 'delim' || cl.ch !== '~' || !cl.close || cl.len < 2) continue;
                                let op = -1;
                                for (let j = i - 1; j >= 0; j--) {
                                    const c2 = toks[j];
                                    if (c2.t === 'delim' && c2.ch === '~' && c2.open && c2.len >= 2) { op = j; break; }
                                }
                                if (op === -1) continue;
                                toks[op].len -= 2;
                                cl.len -= 2;
                                const wrap = document.createElement('del');
                                wrap.appendChild(buildInlineNodes(pairEmphasis(pairStrike(toks.slice(op + 1, i)), false), false));
                                const repl = [];
                                /* Preserve the flanking verdicts the tokenizer
                                   computed. Hardcoding open:true/close:true here
                                   re-admitted leftover runs as openers regardless of
                                   context -- exactly what the flanking rules exist to
                                   prevent, and inconsistent with pairEmphasis. */
                                if (toks[op].len > 0) repl.push({ t: 'delim', ch: '~', len: toks[op].len, open: toks[op].open, close: toks[op].close });
                                repl.push({ t: 'node', node: wrap });
                                if (cl.len > 0) repl.push({ t: 'delim', ch: '~', len: cl.len, open: cl.open, close: cl.close });
                                toks.splice(op, i - op + 1, ...repl);
                                i = op - 1;
                            }
                            return toks;
                        }

                        const countDelimRuns = (toks) => toks.reduce((n, t) => n + (t.t === 'delim' ? 1 : 0), 0);

                        function renderInline(text, urlList) {
                            currentUrlList = Array.isArray(urlList) ? urlList : [];
                            const toks = tokenizeInline(String(text));
                            /* Delimiter-dense input is skipped rather than
                               half-processed: pairing cost scales with the run count,
                               and stopping mid-way is worse than not starting. The
                               whole string still renders, in full, as literal text --
                               no truncation, no attacker-chosen break point. */
                            if (countDelimRuns(toks) > MAX_DELIM_RUNS) {
                                // Skipping pairing is the whole degradation: the
                                // ordinary build path renders unmatched delimiter
                                // runs as literal text, so the document still comes
                                // out complete, just without emphasis.
                                return buildInlineNodes(toks, true);
                            }
                            // Strike first: "~~a **b** c~~" must keep its inner strong,
                            // and pairing emphasis first would strand the tildes.
                            pairStrike(toks);
                            pairEmphasis(toks);
                            return buildInlineNodes(toks, true);
                        }

                        function mdBlockEl(tag, cls, text, urlList) {
                            const el = document.createElement(tag);
                            el.className = cls;
                            el.appendChild(renderInline(text, urlList));
                            return el;
                        }

                        /* An hr line ("---"), which also matches a bullet marker, so every
                           block branch (and the table rules) must test it first. */
                        const mdIsBreakLine = (s) => /^\s*([-*_])\s*\1\s*\1[\s-*_]*$/.test(s);

                        /* ---- Fenced code blocks (``` / ~~~), shared by the one-shot
                           renderer and the streaming path.

                           There was no fence rule at all, so model output like

                               ```json
                               { "agent": { "always_allow_tool_actions": true } }
                               ```

                           fell through to the paragraph branch and printed the fences
                           and all as raw text. Two things matter here:

                           1. The body must be LITERAL. It must never go through
                              renderInline(), or a "[5]" inside a snippet becomes a
                              citation link and "**" inside JSON becomes bold -- both
                              corrupt the code the user is meant to copy.
                           2. Indentation, blank lines and pipe/heading characters are
                              all meaningful inside a fence, so a fence also ends any
                              open table or list (isMdBlockStart) and its content must
                              bypass the block classifier entirely.

                           Indented (4-space) code blocks are deliberately NOT added:
                           the classifier must stay total, and the 4-space test already
                           lives only in mdDelimiterAligns for that reason. */
                        const mdFenceOpen = (line) => {
                            if (!line) return null;
                            const m = line.match(/^(\s{0,3})(`{3,}|~{3,})(.*)$/);
                            if (!m) return null;
                            // A backtick fence's info string cannot contain a backtick
                            // (that would be inline code, not a fence).
                            if (m[2][0] === '`' && m[3].includes('`')) return null;
                            const info = m[3].trim();
                            return { marker: m[2], lang: info ? info.split(/\s+/)[0] : '' };
                        };

                        // A closing fence: same character, at least as long as the
                        // opening one, and carrying no info string.
                        const mdFenceClose = (line, marker) => {
                            if (!line || !marker) return false;
                            const m = line.match(/^(\s{0,3})(`{3,}|~{3,})[ \t]*$/);
                            if (!m || m[2][0] !== marker[0]) return false;
                            return m[2].length >= marker.length;
                        };

                        /* Icon markup shared by the button's initial state, its
                           copied state, and the reset back — three places that must
                           agree, so they name one constant each. */
                        const CODE_COPY_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M16 1H4C2.9 1 2 1.9 2 3V17H4V3H16V1M19 5H8C6.9 5 6 5.9 6 7V21C6 22.1 6.9 23 8 23H19C20.1 23 21 22.1 21 21V7C21 5.9 20.1 5 19 5M19 21H8V7H19V21Z"/></svg>';
                        const CODE_COPIED_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 16.17L4.83 12L3.41 13.41L9 19L21 7L19.59 5.59L9 16.17Z"/></svg>';

                        /* The card around a code block, mirroring the table card.

                           The header row holds the visible language label and the copy
                           button, and exists only when there is something to show:
                           an unlabeled fence contributes no header at all, which keeps
                           the common inline-ish case at one node and means CSS never
                           has to hide an empty bar. The language also still rides on the
                           wrapper as data-lang so tests and any future styling hook can
                           read it without depending on the header's shape. */
                        function mdCodeBlockEl(body, lang) {
                            const pre = document.createElement('pre');
                            pre.className = 'sxng-md-pre';
                            const code = document.createElement('code');
                            code.className = 'sxng-md-codeblock';
                            // textContent, never renderInline: the body is literal.
                            code.textContent = body;
                            pre.appendChild(code);
                            const wrap = document.createElement('div');
                            wrap.className = 'sxng-md-code-wrap';
                            if (lang) wrap.setAttribute('data-lang', lang);
                            wrap.appendChild(mdCodeHeaderEl(lang));
                            wrap.appendChild(pre);
                            return wrap;
                        }

                        /* The header's only DOM child is the button; the language label
                           is generated content (see the CSS ::before), not a text node.
                           That matters for the footer's "copy whole answer", which walks
                           the rendered tree collecting text: a real label node would
                           paste a stray "json" into the copied answer. Generated content
                           is invisible to that walk.
                           data-lang is duplicated onto the header because attr() in a
                           pseudo-element resolves against the element the pseudo belongs
                           to, not an ancestor. The wrapper's data-lang stays the source
                           of truth for tests and any other consumer.

                           The handler is attached to the button itself rather than
                           delegated from the document: this helper is injected once per
                           rendered answer card, so a document-level listener would be
                           registered once per card and fire once per card on every
                           click. Owning the listener here also means the button can
                           never be rendered without its handler. */
                        function mdCodeHeaderEl(lang) {
                            const header = document.createElement('div');
                            header.className = 'sxng-md-code-head';
                            if (lang) header.setAttribute('data-lang', lang);
                            header.appendChild(mdCodeCopyBtnEl());
                            return header;
                        }

                        function mdCodeCopyBtnEl() {
                            const btn = document.createElement('button');
                            // type=button: an answer can be rendered inside a form on the
                            // results page and must never submit it.
                            btn.type = 'button';
                            btn.className = 'sxng-code-copy';
                            btn.title = 'Copy code to clipboard';
                            btn.setAttribute('aria-label', 'Copy code to clipboard');
                            btn.innerHTML = CODE_COPY_ICON;
                            btn.addEventListener('click', () => {
                                const wrap = btn.closest('.sxng-md-code-wrap');
                                if (wrap) copyCodeBlock(wrap, btn);
                            });
                            return btn;
                        }

                        /* Copy VERBATIM from the <code> element's textContent.
                           Deliberately not re-derived from the source string or read
                           back out of innerHTML: the body was written with textContent,
                           so what the user sees is exactly what lands on the clipboard
                           -- indentation, blank lines and quotes included, with no
                           chance of dragging fence markers or an HTML entity along. */
                        function copyCodeBlock(wrap, btn) {
                            const code = wrap.querySelector('code.sxng-md-codeblock');
                            if (!code) return;
                            const text = code.textContent;
                            const undo = () => {
                                btn.innerHTML = CODE_COPY_ICON;
                                btn.classList.remove('sxng-code-copy-done');
                            };
                            const flash = () => {
                                btn.innerHTML = CODE_COPIED_ICON;
                                btn.classList.add('sxng-code-copy-done');
                                clearTimeout(btn.__copyTimer);
                                btn.__copyTimer = setTimeout(undo, 1600);
                            };
                            const fail = () => {
                                btn.classList.add('sxng-code-copy-failed');
                                clearTimeout(btn.__copyTimer);
                                btn.__copyTimer = undo;
                                btn.__copyTimer();
                            };
                            // navigator.clipboard requires a secure context, and SearXNG
                            // is very often plain http:// on a LAN where it is simply
                            // absent. The fallback is load-bearing, not decoration.
                            if (navigator.clipboard && window.isSecureContext) {
                                navigator.clipboard.writeText(text).then(flash).catch(() => legacyCopy(text, flash, fail));
                            } else {
                                legacyCopy(text, flash, fail);
                            }
                        }

                        function legacyCopy(text, onSuccess, onFail) {
                            let ta = null;
                            try {
                                ta = document.createElement('textarea');
                                ta.value = text;
                                ta.setAttribute('readonly', '');
                                ta.setAttribute('aria-hidden', 'true');
                                // Offscreen rather than display:none -- some browsers
                                // refuse to copy from a non-rendered element.
                                ta.style.position = 'fixed';
                                ta.style.top = '-1000px';
                                ta.style.left = '-1000px';
                                ta.style.opacity = '0';
                                document.body.appendChild(ta);
                                ta.select();
                                ta.setSelectionRange(0, ta.value.length);
                                const done = document.execCommand && document.execCommand('copy');
                                if (done) onSuccess(); else onFail();
                                return done;
                            } catch (e) {
                                onFail();
                                return false;
                            } finally {
                                if (ta && ta.parentNode) ta.parentNode.removeChild(ta);
                            }
                        }

                        // Streaming appends one source line at a time into the open
                        // block; the newline separator is only needed once it has body.
                        function appendCodeLine(codeEl, line) {
                            if (codeEl.textContent) codeEl.appendChild(document.createTextNode('\n'));
                            codeEl.appendChild(document.createTextNode(line));
                        }

                        // The <code> inside a committed code card: the streaming path
                        // appends into this, and the preview mirrors the same shape.
                        function mdCodeContentEl(pre) {
                            return pre ? (pre.querySelector('code.sxng-md-codeblock') || pre.firstElementChild) : null;
                        }

                        /* ---- GFM table grammar, shared by the one-shot renderer and the
                           streaming path so the two can never disagree.

                           A table is identified by its DELIMITER row, not by pipes around
                           every cell. The previous test (/^\s*\|.*\|\s*$/ on every line)
                           required a leading AND trailing pipe, so the very common model
                           output

                               Celebrity Quotes | Attributed | Source
                               :--- | :--- | :---

                           was rendered as raw text. Diffed against marked and
                           markdown-it (see the notes in the repo memory). */

                        // Split a row on unescaped pipes, dropping one optional outer pipe
                        // on each side. "\|" is a literal pipe inside a cell, so it is
                        // stashed away before splitting and restored after.
                        const mdRowCells = (line) => {
                            const ESC = '\u0000';
                            const s = line.trim().replace(/\\\|/g, ESC);
                            const body = s.replace(/^\|/, '').replace(/\|$/, '');
                            return body.split('|').map(c => c.trim().split(ESC).join('|'));
                        };

                        // A row exists only if it carries a pipe that is not escaped.
                        const hasRowPipe = (line) => {
                            for (let i = 0; i < line.length; i++) {
                                if (line[i] === '\\') { i++; continue; }
                                if (line[i] === '|') return true;
                            }
                            return false;
                        };

                        /* The delimiter row: one cell per column of dashes with optional
                           colon markers. Returns the alignment array, or null when the line
                           is not a delimiter. A colon makes the cell unambiguous so ":-" and
                           ":-:" are accepted (both reference parsers accept them); without a
                           colon at least two dashes are required, because "- | -" is also a
                           legitimate bullet list and no model writes a one-dash separator. */
                        const mdDelimiterAligns = (line) => {
                            if (!line || !line.includes('-')) return null;
                            // Indented 4+ spaces is a code block in markdown, not a table.
                            if (/^ {4,}/.test(line)) return null;
                            const cells = mdRowCells(line);
                            if (!cells.length) return null;
                            const aligns = [];
                            for (const c of cells) {
                                /* m[1] leading colon, m[2] the dashes, m[3] trailing colon:
                                   adding the dashes as its own group shifted the trailing
                                   colon, so both consumers below read m[3], not m[2]. */
                                const m = c.match(/^(:?)(-+)(:?)$/);
                                if (!m) return null;
                                /* A bare "-" with no colon is too weak to call a delimiter
                                   ("- | -" is also a valid bullet list); a colon makes the
                                   cell unambiguous, so ":-" / "-:" / ":-:" pass on a single
                                   dash, which is the form models emit most often. */
                                if (!m[1] && !m[3] && m[2].length < 2) return null;
                                aligns.push(m[1] && m[3] ? 'center' : m[3] ? 'right' : m[1] ? 'left' : '');
                            }
                            return aligns;
                        };

                        // Unescaped pipe count, used to judge how table-like a partial
                        // line is while it is still being streamed.
                        const countRowPipes = (line) => {
                            let c = 0;
                            for (let i = 0; i < line.length; i++) {
                                if (line[i] === '\\') { i++; continue; }
                                if (line[i] === '|') c++;
                            }
                            return c;
                        };

                        /* Which partial tails must NOT be previewed. Held: a leading pipe,
                           or 2+ pipes (the shape of "A | B | C"), or a delimiter being
                           typed. NOT held: a single pipe, i.e. prose like "TCP | UDP
                           compared" -- holding that would freeze the preview until the
                           newline lands. A single-pipe line that turns out to be a header
                           costs one block of re-render, which beats a visible stall. */
                        const mdTablePreviewHeld = (line) => {
                            if (!line.trim() || isMdBlockStart(line)) return false;
                            if (/^\s*\|/.test(line)) return true;
                            return countRowPipes(line) >= 2;
                        };

                        // Lines that start another block always end a table. Both reference
                        // parsers stop a table at a heading, list, quote or rule. A fence is
                        // here too: code content is literal, so a fence must not be absorbed
                        // as a table row or a list item.
                        const isMdBlockStart = (line) => /^(#{1,4})\s/.test(line)
                            || /^\s*>/.test(line)
                            || /^\s*([-*+]|\d+[.)])\s+/.test(line)
                            || mdIsBreakLine(line)
                            || !!mdFenceOpen(line);

                        // A body row: still text, carries a pipe, and does not open a block.
                        // Deliberately stricter than GFM, which also absorbs a pipe-less
                        // line as a one-cell row -- a trailing sentence like "Hope that
                        // helps." would then be swallowed into the table.
                        const mdTableRowContinues = (line) => !!line.trim()
                            && hasRowPipe(line)
                            && !isMdBlockStart(line);

                        // Header candidate for the streaming lookahead: needs a pipe and
                        // must not already be another block, nor a delimiter itself.
                        const mdTableCandidate = (line) => !!line.trim()
                            && hasRowPipe(line)
                            && !isMdBlockStart(line)
                            && !mdDelimiterAligns(line);

                        /* Alignment is per-column state the streaming path needs when it
                           appends a row line at a time; a WeakMap keyed by the <table>
                           keeps it out of the DOM. */
                        const mdTableAligns = new WeakMap();

                        /* Shared by the one-shot renderer and the streaming path so the
                           two can never drift apart. */
                        function mdTableRow(cells, aligns, header, urlList) {
                            const cols = aligns.length || cells.length;
                            const tr = document.createElement('tr');
                            for (let c = 0; c < cols; c++) {
                                // Pad short rows and drop extras so every row matches the
                                // header width, the way a real GFM renderer pads them.
                                const cell = document.createElement(header ? 'th' : 'td');
                                const al = aligns[c];
                                if (al) cell.className = 'sxng-md-al-' + al;
                                cell.appendChild(renderInline(cells[c] || '', urlList));
                                tr.appendChild(cell);
                            }
                            return tr;
                        }

                        // Explicit tbody: a table built with createElement() has no tBodies
                        // at all (the implicit one only exists for parsed markup), so
                        // tBodies[0] is undefined there. Idempotent for parsed tables.
                        function mdTableBody(table) {
                            return table.tBodies.length ? table.tBodies[0] : table.appendChild(document.createElement('tbody'));
                        }

                        // Is the line at index i a table header? Only true when the line
                        // below is a delimiter with the same column count.
                        const mdTableStartAt = (lines, i) => {
                            const line = lines[i];
                            if (!line || !line.trim() || !hasRowPipe(line) || isMdBlockStart(line)) return null;
                            const aligns = mdDelimiterAligns(lines[i + 1] || '');
                            if (!aligns || mdRowCells(line).length !== aligns.length) return null;
                            return aligns;
                        };

                        /* One classifier feeds both the dispatch loop and the paragraph
                           continuation test. Deriving both from here is what guarantees
                           progress: a line no branch claims would otherwise stall the
                           cursor forever. */
                        const mdBlockKindAt = (lines, i) => {
                            const line = lines[i];
                            if (!line.trim()) return 'blank';
                            /* Fenced code first: inside a fence every character is
                               literal, so nothing else may claim these lines. */
                            if (mdFenceOpen(line)) return 'fence';
                            if (/^(#{1,4})\s+/.test(line)) return 'heading';
                            if (mdIsBreakLine(line)) return 'break';
                            if (/^\s*>/.test(line)) return 'quote';
                            if (mdTableStartAt(lines, i)) return 'table';
                            if (/^\s*[-*+]\s+/.test(line)) return 'ul';
                            if (/^\s*\d+[.)]\s+/.test(line)) return 'ol';
                            return 'para';
                        };

                        function renderTable(headerLine, aligns, bodyLines, urlList) {
                            const table = document.createElement('table');
                            table.className = 'sxng-md-table';
                            mdTableAligns.set(table, aligns);
                            const body = mdTableBody(table);
                            body.appendChild(mdTableRow(mdRowCells(headerLine), aligns, true, urlList));
                            bodyLines.forEach((l) => body.appendChild(mdTableRow(mdRowCells(l), aligns, false, urlList)));
                            return mdTableWrapEl(table);
                        }

                        /* The card wrapper around a table. Both the one-shot renderer and
                           the streaming path build tables, and the streaming path has to
                           reach the <table> through the card when a later row extends it,
                           so the shape is defined once and unwrapped by one helper. */
                        function mdTableWrapEl(table) {
                            try {
                                const wrap = document.createElement('div');
                                wrap.className = 'sxng-md-table-wrap';
                                wrap.appendChild(table);
                                return wrap;
                            } catch (e) {
                                // A <table> parsed from markup owns an implicit <tbody>;
                                // appending that table to the div is a HierarchyRequestError
                                // and the throw would abort the whole answer render. The
                                // separators still come from the row borders, so losing the
                                // rounded card is all this costs.
                                return table;
                            }
                        }

                        /* The inverse: the element the streaming merge logic has to look at
                           for a committed block, i.e. the table inside its card. The code
                           card unwraps to its <pre>, which is where streamed lines land.
                           The code card is looked up by class rather than by position:
                           it now has a header row ahead of the <pre>, so a
                           firstElementChild here would hand back the header and the
                           streamed lines would have nowhere to go. */
                        function mdStreamBlockEl(el) {
                            if (!el || !el.classList) return null;
                            if (el.classList.contains('sxng-md-table-wrap')) return el.firstElementChild;
                            if (el.classList.contains('sxng-md-code-wrap')) return el.querySelector('pre.sxng-md-pre');
                            return el;
                        }

                        function renderMarkdown(text, urlList) {
                            const frag = document.createDocumentFragment();
                            const lines = String(text).replace(/\r\n/g, '\n').split('\n');
                            /* A "---" line is ALSO a bullet marker ("- - -"), so a
                               paragraph's continuation loop used to swallow it and the
                               break never became an <hr>. Every block branch must test
                               it first.

                               The prompt no longer asks for a break between the first and
                               second section (measured: 0 breaks across 9 live generations
                               after the ask was removed, down from 3 of 5 before). Support
                               still has to stay here, because this is the path that replays
                               answers the OLD prompt produced: renderCached() and the
                               message-edit renderer both call renderMarkdown() directly, so
                               every cached answer carrying a section break renders through
                               this branch until its TTL expires. Deleting it would break
                               already-stored answers with no code change to attribute it to. */
                            let i = 0;
                            while (i < lines.length) {
                                const line = lines[i];
                                const kind = mdBlockKindAt(lines, i);
                                if (kind === 'blank') { i++; continue; }

                                if (kind === 'heading') {
                                    const head = line.match(/^(#{1,4})\s+(.*)$/);
                                    /* Strip an optional closing run of hashes
                                       ("## Closed ##" -> "Closed"), matching both
                                       reference parsers. A trailing "#" with no
                                       space before it ("## C#") is NOT a closer and
                                       must survive, hence the whitespace/end guard.
                                       Done here rather than in the regex so the
                                       level capture above stays untouched. */
                                    head[2] = head[2].replace(/\s+#+\s*$/, '').trimEnd();
                                    // Carry the source level so CSS can size h1..h4 on a
                                    // visible scale instead of flattening every heading
                                    // to one size.
                                    const hlvl = 'sxng-md-h sxng-md-h-' + head[1].length;
                                    frag.appendChild(mdBlockEl('div', hlvl, head[2], urlList)); i++; continue;
                                }

                                if (kind === 'break') {
                                    const hr = document.createElement('hr'); hr.className = 'sxng-md-hr';
                                    frag.appendChild(hr); i++; continue;
                                }

                                /* Fenced code: consume everything up to the matching
                                   close with NO inline rendering, so "[5]", "**" and
                                   "| a | b |" inside a snippet stay exactly as the
                                   model wrote them. Blank lines are legal content, not
                                   a block break, which is why the loop below reads raw
                                   lines instead of consulting the classifier.
                                   As in GFM, a fence left unclosed swallows the rest of
                                   the input rather than leaking the body as prose.
                                   Content is de-indented by the opening fence's own
                                   indent so a fence nested under a list keeps working
                                   while a stray 4-space shift does not misalign it. */
                                if (kind === 'fence') {
                                    const open = mdFenceOpen(line);
                                    const strip = open.marker.length >= 3 && open.marker[0] === '`'
                                        ? line.match(/^\s*/)[0].length : 0;
                                    const body = [];
                                    i++;
                                    while (i < lines.length && !mdFenceClose(lines[i], open.marker)) {
                                        const cl = lines[i];
                                        body.push(strip && cl.startsWith(' '.repeat(strip))
                                            ? cl.slice(strip) : cl);
                                        i++;
                                    }
                                    // Consume the closing fence if one was present.
                                    if (i < lines.length) i++;
                                    frag.appendChild(mdCodeBlockEl(body.join('\n'), open.lang));
                                    continue;
                                }

                                // Blockquote: consecutive "> " lines merge into one block,
                                // each becoming its own <p> inside it.
                                if (kind === 'quote') {
                                    const bq = document.createElement('blockquote');
                                    bq.className = 'sxng-md-quote';
                                    while (i < lines.length && /^\s*>/.test(lines[i])) {
                                        const content = lines[i].replace(/^\s*>\s?/, '');
                                        if (content.trim()) bq.appendChild(mdBlockEl('p', '', content, urlList));
                                        i++;
                                    }
                                    frag.appendChild(bq); continue;
                                }

                                if (kind === 'table') {
                                    const aligns = mdTableStartAt(lines, i);
                                    const body = [];
                                    i += 2;   // header + delimiter
                                    while (i < lines.length && mdTableRowContinues(lines[i])) { body.push(lines[i]); i++; }
                                    frag.appendChild(renderTable(line, aligns, body, urlList));
                                    continue;
                                }

                                if (kind === 'ul') {
                                    const ul = document.createElement('ul'); ul.className = 'sxng-md-list';
                                    while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i]) && !mdIsBreakLine(lines[i])) {
                                        ul.appendChild(mdBlockEl('li', 'sxng-md-li', lines[i].replace(/^\s*[-*+]\s+/, ''), urlList));
                                        i++;
                                    }
                                    frag.appendChild(ul); continue;
                                }

                                if (kind === 'ol') {
                                    const ol = document.createElement('ol'); ol.className = 'sxng-md-list';
                                    while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
                                        ol.appendChild(mdBlockEl('li', 'sxng-md-li', lines[i].replace(/^\s*\d+[.)]\s+/, ''), urlList));
                                        i++;
                                    }
                                    frag.appendChild(ol); continue;
                                }

                                /* Continuation asks the same classifier the dispatcher
                                   used, so any line that would open a block ends the
                                   paragraph and the cursor always advances. */
                                const para = [];
                                while (i < lines.length && mdBlockKindAt(lines, i) === 'para') {
                                    para.push(lines[i].trim()); i++;
                                }
                                if (para.length) frag.appendChild(mdBlockEl('div', 'sxng-md-p', para.join(' '), urlList));
                            }
                            return frag;
                        }
'''

INTERACTIVE_JS = r'''
                        const footer = document.getElementById('sxng-footer');
                        const input = document.getElementById('sxng-action-input');
                        if (window.getComputedStyle && box) {
                            try {
                                const docStyles = getComputedStyle(document.documentElement);
                                let accent = docStyles.getPropertyValue('--color-result-link').trim();
                                if (!accent) {
                                    const a = document.createElement('a');
                                    document.body.appendChild(a);
                                    accent = getComputedStyle(a).color;
                                    document.body.removeChild(a);
                                }
                                if (accent) {
                                    box.style.setProperty('--color-result-link', accent);
                                    box.style.setProperty('--sxng-ai-accent', accent);
                                }
                            } catch(e) {}
                        }

                        // Draw an answer the server already generated.  The store is the
                        // single source of replay now that the URL fragment is gone, so a
                        // reload -- or a completely different browser -- gets the same
                        // answer without a model call.  Citations resolve against this
                        // page's own server-derived `urls`, never anything from the
                        // store: the cached text is untrusted input, the sources are not.
                        const renderCached = (entry) => {
                            const ans = (entry.answer || '').trim();
                            if (!ans) return false;
                            conversation.turns.push({role: 'assistant', content: ans, ts: 0});
                            // Clear the placeholder cursor the box boots with before
                            // drawing the answer over it.
                            data.innerHTML = '';

                            /* Through the same builder a rebuilt thread uses, so a stored
                               answer, a streamed one and an edited one cannot drift apart. */
                            appendAnswerBlocks(ans);

                            box.style.display = 'block';
                            if (wrapper) wrapper.style.display = '';
                            /* The same two steps the end-of-stream path runs, in the same
                               order, through the same two functions: reveal the row, THEN
                               decide the clamp -- the row is inside the clipping box, so
                               measuring before showing it would under-count and could leave
                               a short stored answer clamped with the pill never offered. A
                               stored answer has no stream to wait for, so nothing else will
                               ever reveal this row. */
                            if (is_interactive) revealInteractiveRow();
                            updateShowMore();
                            return true;
                        };

                        // Ask the server for a stored answer before spending a generation
                        // on it.  Bounded by a short abort so a wedged database can never
                        // hold up the answer box: a miss always falls through to the model.
                        const fetchCachedAnswer = async () => {
                            if (!is_interactive) return null;
                            try {
                                const params = new URLSearchParams({q: q_init, lang: lang_init, tk: tk_init});
                                const ctl = new AbortController();
                                const timer = setTimeout(() => ctl.abort(), 2500);
                                try {
                                    const r = await fetch(script_root + '/super-ai-overview/cached-answer?' + params.toString(),
                                                         {signal: ctl.signal});
                                    if (!r.ok) return null;
                                    const j = await r.json();
                                    return (j && typeof j.answer === 'string' && j.answer.trim()) ? j : null;
                                } finally {
                                    clearTimeout(timer);
                                }
                            } catch (e) { return null; }
                        };

                        document.getElementById('btn-copy').onclick = async (e) => {
                            const btn = e.currentTarget;
                            const originalContent = btn.innerHTML;
                            // Markdown turns the answer into block elements, so copy has to
                            // walk the tree instead of reading top-level spans; block tags
                            // become newlines so the clipboard keeps the visible structure.
                            const BLOCK = ['DIV','P','LI','UL','OL','TABLE','TR','H1','H2','H3','H4','BLOCKQUOTE'];
                            const blockText = (n) => {
                                if (n.nodeType === 3) return n.nodeValue;
                                if (n.nodeType !== 1) return '';
                                if (n.tagName === 'BR') return '\n';
                                /* A code block's header bar is chrome, not content: it
                                   holds the copy button, and its visible language label
                                   is generated content. Skipping the whole element keeps
                                   "Copy answer" from pasting button markup or a stray
                                   language name ahead of the snippet. */
                                if (n.classList && n.classList.contains('sxng-md-code-head')) return '';
                                /* Reasoning is a supplementary aside, not the answer:
                                   it is excluded from the conversation history for the
                                   same reason, so pasting it here would make "Copy
                                   answer" disagree with what the model itself was sent. */
                                if (n.classList && n.classList.contains('sxng-reasoning')) return '';
                                /* A citation badge reads as "(wikipedia.org +2)". Pasting
                                   that would put prose the model never wrote into the
                                   clipboard and into any follow-up built from it, so the
                                   badge hands back the literal markers it replaced -- which
                                   is also what the streamed conversation history holds. */
                                if (n.classList && n.classList.contains('sxng-cite')) {
                                    return n.__sxng_cite_text || '';
                                }
                                const kids = Array.from(n.childNodes).map(blockText).join('');
                                return BLOCK.includes(n.tagName) ? kids + '\n' : kids;
                            };
                            const text = Array.from(data.childNodes).map(blockText).join('')
                                .replace(/\n{3,}/g, '\n\n').trim();
                            await navigator.clipboard.writeText(text);
                            btn.innerHTML = '<svg viewBox="0 0 24 24" style="color:#a3be8c;"><path d="M9 16.17L4.83 12L3.41 13.41L9 19L21 7L19.59 5.59L9 16.17Z"/></svg>';
                            setTimeout(() => btn.innerHTML = originalContent, 2000);
                        };

                        document.getElementById('btn-regen').onclick = async () => {
                            /* Regenerate re-answers the INITIAL query, always. It is
                               not "ask the last message again": the old handler popped
                               the final assistant turn and then streamed whatever the
                               last user turn happened to say, so after a follow-up the
                               button silently destroyed the thread and re-asked the
                               follow-up instead. A follow-up answered the answer it was
                               generated from, so once that answer is replaced the rest
                               of the thread is stale -- the conversation restarts.
                               Sources reset with it: a follow-up appends freshly
                               fetched urls, and citations in a fresh initial answer
                               must resolve against the original result set. */
                            data.innerHTML = '<span class="sxng-cursor"></span>';
                            footer.style.display = 'none';

                            conversation.turns = [{role: 'user', content: conversation.originalQuery, ts: Date.now()}];
                            urls = [...conversation.originalSources];

                            await startStream();
                        };

                        /* The composer is a textarea so a wrapped reply stays readable,
                           which means the box must be sized to its own content. Setting
                           height to auto first is what makes scrollHeight read as the
                           natural content height rather than the previously forced one.
                           No numeric cap here on purpose: max-height in the stylesheet
                           is the single limit, and an explicit height above it is simply
                           clamped by CSS with overflow-y scrolling the rest. Hard-coding
                           a second number here would give the box two owners of one
                           limit, and they would drift. */
                        const autoGrow = () => {
                            input.style.height = 'auto';
                            input.style.height = input.scrollHeight + 'px';
                        };
                        input.addEventListener('input', autoGrow);

                        /* A textarea does not submit a form on Enter the way an
                           <input> did -- without this the composer becomes two-click
                           only. Enter submits, Shift+Enter inserts a newline, which is
                           the convention the multiline box makes necessary. */
                        input.addEventListener('keydown', (e) => {
                            if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
                                e.preventDefault();
                                if (input.value.trim()) handleAction(e);
                            }
                        });

                        const handleAction = async (e) => {
                            if (e) e.preventDefault();
                            const val = input.value.trim();
                            
                            conversation.turns.push({role: 'user', content: val, ts: Date.now()});
                            
                            const currentText = historyText(conversation.turns);

                            input.value = '';
                            /* Without this the box stays tall after its content is
                               gone -- a submitted multi-line reply would leave a blank
                               tower until the next keystroke. */
                            autoGrow();
                            input.blur();
                            footer.style.display = 'none';

                            if (val) {
                                const cursor = data.querySelector('.sxng-cursor');
                                if (cursor) cursor.remove();
                                /* conversation.turns was already pushed above, so the new
                                   turn's index is its length minus one. Recorded at creation
                                   because nothing downstream can recompute it: the opening
                                   question gets no bubble, so "Nth bubble" is not "Nth user
                                   turn", and a verbatim repeat of the opening question moves
                                   the offset again. */
                                appendUserBubble(val, conversation.turns.length - 1);

                                const newCursor = document.createElement('span');
                                newCursor.className = 'sxng-cursor';
                                data.appendChild(newCursor);
                                
                                const synthesized = synthesizeQuery(q_init, val);
                                let auxContext = null;
                                try {
                                    const auxData = await fetch(script_root + '/super-ai-overview/auxiliary-search', {
                                        method: 'POST',
                                        headers: {'Content-Type': 'application/json'},
                                        body: JSON.stringify({query: synthesized, lang: lang_init, offset: urls.length, tk: tk_init})
                                    }).then(r => r.json());
                                    if (auxData.context) {
                                        const originalBackground = conversation.originalContext.substring(0, 1500);
                                        auxContext = `FRESH SOURCES (most relevant):\\n${auxData.context}\\n\\nBACKGROUND (for reference):\\n${originalBackground}`;
                                        if (auxData.new_urls && Array.isArray(auxData.new_urls)) {
                                            urls = urls.concat(auxData.new_urls);
                                            /* Grow together: if only urls moved, every
                                               citation after a follow-up would resolve
                                               against the wrong source. Short or missing
                                               metadata is fine -- the badge then shows a
                                               domain with no snippet. */
                                            if (Array.isArray(auxData.new_sources)) {
                                                sources = sources.concat(auxData.new_sources);
                                            }
                                        }
                                    }
                                } catch (err) {}
                                
                                await startStream(val, currentText, auxContext);
                            } else {
                                const cursor = data.querySelector('.sxng-cursor');
                                if (cursor) cursor.remove();
                                data.appendChild(document.createElement('br'));
                                data.appendChild(document.createElement('br'));
                                const newCursor = document.createElement('span');
                                newCursor.className = 'sxng-cursor';
                                data.appendChild(newCursor);
                                await startStream("Continue", currentText);
                            }
                        };

                        document.getElementById('sxng-action-form').addEventListener('submit', handleAction);
                        input.addEventListener('focus', () => {
                            setTimeout(() => {
                                input.scrollIntoView({behavior: 'smooth', block: 'center'});
                            }, 300);
                        });

                        /* ============================================================================
                        EDIT A SENT MESSAGE

                        Hover the user's own bubble, click the pencil, fix the wording, Enter.
                        The thread is then rebuilt from that point: the edited question stays,
                        everything after it is dropped, and a fresh answer is streamed.

                        Drop-the-tail rather than replaying the later questions: each follow-up
                        was generated FROM the answer it sits under, so once that answer is
                        replaced the rest of the thread is answering something that no longer
                        exists. Re-asking them would cost one LLM call per dropped turn and
                        would quietly rewrite history the reader did not ask to have rewritten.
                        It is the same reasoning btn-regen already applies to the initial
                        query, applied to a turn in the middle instead.
                        ============================================================================ */

                        /* The one history formatter. handleAction and the edit path both need
                           "the last few turns as Q:/A: prose", and if each built its own the
                           model would be shown a differently shaped conversation depending on
                           which control the reader pressed. The \\n\\n join is copied from the
                           existing call rather than "fixed" here -- changing it would change
                           what every provider sees, which is a separate decision. */
                        const historyText = (turns) => turns.slice(0, -1).slice(-6)
                            .map(t => (t.role === 'user' ? 'Q' : 'A') + ': ' + t.content)
                            .join('\\n\\n');

                        /* One open editor at a time. The ROW carries the .sxng-editing state
                           class, not the bubble -- see the CSS note on why it could not. The
                           turn index is NOT mirrored here: beginEdit reads it off the row's
                           own data-sxng-turn, and a second copy of that number is a second
                           owner of a value that can go stale. */
                        const editState = { open: false, row: null };

                        /* Grow the draft with its content. Mirrors the composer's autoGrow:
                           height:auto FIRST, because a forced height makes scrollHeight read
                           as the previously forced value rather than the natural content
                           height. No number here -- max-height in the stylesheet owns the
                           limit, and a second copy of a limit is a limit that drifts. */
                        const growEditArea = (ta) => {
                            ta.style.height = 'auto';
                            ta.style.height = ta.scrollHeight + 'px';
                        };

                        /* The single place a user bubble enters the DOM. Row, bubble, text
                           span, pencil and clear-div are built here and nowhere else, so a
                           bubble created by a follow-up, by an edit, or by a cached replay cannot
                           drift apart.

                           stampTurn is the turn's index in conversation.turns, recorded at the
                           moment of creation by the caller that actually knows it. The mapping
                           is deliberately NOT recovered later by counting bubbles: the initial
                           query's bubble is never rendered (the card's own title is that
                           question), so "Nth bubble" and "Nth user turn" differ by one, and a
                           reader who re-asks their opening question verbatim would make them
                           differ by one again in the other direction. Storing the index beats
                           inferring it. */
                        function appendUserBubble(text, stampTurn) {
                            const row = document.createElement('div');
                            row.className = 'sxng-user-msg-row';
                            if (typeof stampTurn === 'number' && stampTurn >= 0) {
                                row.dataset.sxngTurn = String(stampTurn);
                            }
                            const bubble = document.createElement('span');
                            bubble.className = 'sxng-user-msg';
                            const span = document.createElement('span');
                            span.className = 'sxng-user-msg-text';
                            span.textContent = text;
                            bubble.appendChild(span);
                            const btn = document.createElement('button');
                            btn.type = 'button';
                            /* NOT .sxng-btn: that class brings the action row's 18px icon,
                               its background tint and its 1px lift, and this control wants
                               none of them -- a larger icon, and hover that changes colour
                               only. Deliberately one class, so nothing is inherited to be
                               fought off later. */
                            btn.className = 'sxng-user-msg-edit';
                            btn.title = 'Edit this message';
                            btn.setAttribute('aria-label', 'Edit this message');
                            /* Material "create"/pencil: the same 24-unit icon language as the
                               copy and regenerate buttons in the action row. */
                            btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04c.39-.39.39-1.02 0-1.41l-2.34-2.34a.996.996 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/></svg>';
                            /* The pencil is appended FIRST, before the bubble. The row is a
                               flex container with justify-content: flex-end, so the child
                               order is the visual order: button left, question right. Doing it
                               in DOM order rather than with order:/row-reverse/negative margin
                               keeps the tab order honest -- the control you can see first is
                               the control tab reaches first -- and the pencil stays a sibling
                               of the bubble, which is what the editing state relies on. */
                            row.appendChild(btn);
                            row.appendChild(bubble);
                            data.appendChild(row);
                            const clr = document.createElement('div');
                            clr.style.clear = 'both';
                            data.appendChild(clr);
                            return row;
                        }

                        const endEdit = () => {
                            const row = editState.row;
                            if (!row) { editState.open = false; return; }
                            row.classList.remove('sxng-editing');
                            const bubble = row.querySelector('.sxng-user-msg');
                            if (bubble) {
                                bubble.removeAttribute('data-edit-hint');
                                bubble.removeAttribute('tabindex');
                                const ta = bubble.querySelector('.sxng-user-msg-edit-area');
                                if (ta) ta.remove();
                            }
                            editState.open = false;
                            editState.row = null;
                        };

                        /* Append one assistant answer as markdown.
                           Extracted from renderCached rather than written fresh: block spacing
                           lives on .sxng-md-blk SIBLING rules, so a wrapper that does not match
                           that shape leaves headings short of their top air. A rebuilt thread
                           that laid out differently from a cached or streamed one would be a
                           third rendering path for one thread -- and the third is the one that
                           drifts. */
                        function appendAnswerBlocks(answerText) {
                            /* Snapshot the child list first: appending moves a node out of
                               the fragment, so iterating frag.childNodes live would skip
                               every other block. */
                            const frag = renderMarkdown(answerText, urls);
                            Array.from(frag.childNodes).forEach(node => {
                                if (node.classList && node.classList.contains('sxng-md-blk')) {
                                    data.appendChild(node);
                                    return;
                                }
                                const holder = document.createElement('div');
                                holder.className = 'sxng-md-blk';
                                holder.appendChild(node);
                                data.appendChild(holder);
                            });
                        }

                        /* Rebuild the visible thread from a turn list, through the same two
                           builders everything else uses -- appendUserBubble for the questions,
                           appendAnswerBlocks for the answers. */
                        function renderThread(turns) {
                            if (!data) return;
                            data.innerHTML = '';
                            turns.forEach((turn, i) => {
                                if (turn.role === 'user') {
                                    /* Skip the opening question by POSITION, not by comparing
                                       its text. The rule is "turn 0 is the card's heading, not a
                                       bubble" -- a fact about where a turn sits, so testing
                                       `turn.content === conversation.originalQuery` states it
                                       wrongly and breaks on the one reader who repeats themself:
                                       follow up with the opening question verbatim and that turn
                                       still deserves its bubble, and re-sending it unchanged (an
                                       explicitly supported "regenerate this turn") would then
                                       delete the bubble while leaving the answer under it -- an
                                       answer with no question. turns[0] is the opening question
                                       by construction, in every path that builds the list. */
                                    if (i === 0) return;
                                    appendUserBubble(turn.content, i);
                                    return;
                                }
                                appendAnswerBlocks(turn.content);
                            });
                        }

                        function beginEdit(row) {
                            /* Mid-stream the answer is still arriving and the row sits inside
                               the clamp: an edit that wiped a half-drawn answer would read as a
                               crash, and startStream's own re-entrancy guard would silently
                               drop the request. Disabling is honest; hiding would be a mystery. */
                            if (!row || isStreaming || editState.open) return false;
                            const bubble = row.querySelector('.sxng-user-msg');
                            if (!bubble) return false;

                            const turnIndex = Number(row.dataset.sxngTurn);
                            /* A row with no stamp cannot be traced back to a turn, so editing
                               it would rebuild the thread from a guessed position. The pencil
                               is then simply inert, which beats corrupting the conversation. */
                            if (!Number.isInteger(turnIndex) || turnIndex < 0
                                || !conversation.turns[turnIndex]
                                || conversation.turns[turnIndex].role !== 'user') return false;

                            /* Opening a second editor must not strand the first: two live
                               textboxes would both rebuild the thread on Enter. */
                            if (editState.row) endEdit();

                            editState.open = true;
                            editState.row = row;
                            row.classList.add('sxng-editing');
                            bubble.setAttribute('data-edit-hint',
                                'Enter to resend - Shift+Enter for a new line - Esc to cancel');

                            const ta = document.createElement('textarea');
                            ta.className = 'sxng-user-msg-edit-area';
                            ta.rows = 1;
                            ta.value = conversation.turns[turnIndex].content;
                            ta.setAttribute('aria-label', 'Edit your message');
                            /* The bubble is a <span>, which is not focusable. Without tabindex
                               focus lands on nothing and the Escape handler below would never
                               be heard by anything in the widget. */
                            bubble.setAttribute('tabindex', '-1');
                            bubble.appendChild(ta);
                            growEditArea(ta);

                            ta.addEventListener('input', () => growEditArea(ta));
                            ta.addEventListener('keydown', (e) => {
                                /* stopPropagation as well as preventDefault: Escape has other
                                   owners on a search page, and cancelling a draft is not the
                                   same thing as closing whatever the host page would close.
                                   The isComposing guard stops an IME losing its composition
                                   when the reader presses Esc to dismiss a candidate list. */
                                if (e.key === 'Escape') {
                                    e.preventDefault();
                                    e.stopPropagation();
                                    /* Cancel means cancel: show the text the model actually
                                       answered, not the abandoned draft. */
                                    const span = bubble.querySelector('.sxng-user-msg-text');
                                    if (span) span.textContent = conversation.turns[turnIndex].content;
                                    if (editState.row === row) endEdit();
                                    return;
                                }
                                if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
                                    e.preventDefault();
                                    submitEdit(row, turnIndex, ta.value);
                                }
                            });
                            /* block:'nearest' so the editor is revealed without yanking the
                               whole page around while the reader is mid-thread. */
                            bubble.scrollIntoView({block: 'nearest'});
                            ta.focus();
                            ta.setSelectionRange(ta.value.length, ta.value.length);
                            return true;
                        }

                        async function submitEdit(row, turnIndex, draft) {
                            /* Re-check: Enter can arrive after the editor was closed from
                               elsewhere, and a stale textbox still in the page must not rebuild
                               the thread behind it. */
                            if (!editState.open || editState.row !== row) return;
                            const val = (draft || '').replace(/\s+$/, '');
                            /* An empty edit is not an edit. Deleting the text and pressing Enter
                               would otherwise re-answer nothing -- the route would post an
                               empty q. Keep the editor open so the reader can put words back
                               rather than losing the draft. */
                            if (!val.trim()) {
                                const bubble = row.querySelector('.sxng-user-msg');
                                const ta = bubble && bubble.querySelector('.sxng-user-msg-edit-area');
                                if (ta) ta.focus();
                                return;
                            }
                            /* A same-text resend is deliberately allowed: that is a regenerate
                               of this turn, which is what the reader asked for. */

                            const turns = conversation.turns.slice(0, turnIndex);
                            turns.push({role: 'user', content: val, ts: Date.now()});
                            conversation.turns = turns;

                            endEdit();
                            renderThread(turns);
                            footer.style.display = 'none';

                            const cursor = document.createElement('span');
                            cursor.className = 'sxng-cursor';
                            data.appendChild(cursor);

                            /* Truncating the turns also truncates the SOURCES: a follow-up
                               appended urls fetched FOR that follow-up, so citations in a
                               re-answered turn would resolve against sources belonging to a
                               dropped question. The url list a mid-thread turn had is not
                               recoverable from `turns`, so this takes the same safe route
                               btn-regen takes -- reset to the original result set, which every
                               turn from here on is allowed to cite. */
                            urls = [...conversation.originalSources];
                            sources = [...conversation.originalSourceMeta];

                            /* The follow-up shape on purpose: the point of editing a mid-thread
                               question is a BETTER answer to it, which needs the turns before
                               it in the prompt and fresh sources for the new wording.
                               Synthesising the auxiliary search from the edited text rather
                               than from q_init keeps the new search about THIS question. */
                            const prevText = historyText(turns);
                            const synthesized = synthesizeQuery(q_init, val);
                            let auxContext = null;
                            try {
                                const auxData = await fetch(script_root + '/super-ai-overview/auxiliary-search', {
                                    method: 'POST',
                                    headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify({query: synthesized, lang: lang_init, offset: urls.length, tk: tk_init})
                                }).then(r => r.json());
                                if (auxData.context) {
                                    const originalBackground = conversation.originalContext.substring(0, 1500);
                                    auxContext = `FRESH SOURCES (most relevant):\\n${auxData.context}\\n\\nBACKGROUND (for reference):\\n${originalBackground}`;
                                    if (auxData.new_urls && Array.isArray(auxData.new_urls)) {
                                        urls = urls.concat(auxData.new_urls);
                                        /* Grow together, exactly as the follow-up path does: if
                                           only urls moved, every citation after the edit would
                                           resolve against the wrong source. */
                                        if (Array.isArray(auxData.new_sources)) {
                                            sources = sources.concat(auxData.new_sources);
                                        }
                                    }
                                }
                            } catch (err) {}

                            /* No state save here, deliberately: the URL-hash conversation
                               feature was removed from the build, and the function that wrote
                               it no longer exists. What the reader sees is the thread; there is
                               nothing shared to keep in step with it. */
                            await startStream(val, prevText, auxContext);
                        }

                        /* Delegated from the answer container, for the same reason the citation
                           badges are: nodes inside `data` are destroyed and rebuilt by
                           renderThread and by a cached replay, so a listener bound per pencil is a
                           listener thrown away with its node. One listener, no registry.

                           Nothing here tracks hover. :hover propagates to ancestors, so the row
                           is hovered whenever the pointer is on the button, and pointer-events
                          :none until revealed means a hidden pencil cannot even be hovered on
                           the way past. Verified against this exact markup in Chrome. */
                        if (is_interactive && typeof data !== 'undefined' && data) {
                            data.addEventListener('click', (evt) => {
                                const target = evt.target;
                                if (!target || !target.closest) return;
                                const btn = target.closest('.sxng-user-msg-edit');
                                if (!btn) return;
                                /* Both are cheap insurance, not load-bearing: the button is
                                   type="button" outside any form, and the citation handlers
                                   delegated from this same node already bail on a target that
                                   is not inside .sxng-cite. (stopPropagation cannot reach them
                                   either way -- same-node listeners would need
                                   stopImmediatePropagation.) */
                                evt.preventDefault();
                                evt.stopPropagation();
                                beginEdit(btn.closest('.sxng-user-msg-row'));
                            });
                        }
'''

FRONTEND_JS_TEMPLATE = r"""
(async () => {
    const is_interactive = __IS_INTERACTIVE__;
    const q_init = __JS_Q__;
    const lang_init = __JS_LANG__;
    let urls = __JS_URLS__;
    /* Emitted by the server rather than written out here: these must match the
       Python constants byte for byte, and a literal typed in two languages is a
       literal that drifts the first time one side is edited. */
    const RSX_OPEN = __RESEARCH_OPEN__;
    const RSX_CLOSE = __RESEARCH_CLOSE__;
    /* Per-source display metadata for the citation pill, index-parallel with
       `urls` (see _citation_sources). May legitimately be empty: an answer
       replayed from the server-side cache has prose but no sources, since
       storing caller-supplied URLs would let any tk holder poison what [3]
       links to for everyone. The pill degrades to the plain "[1]" then. */
    let sources = __JS_SOURCES__;

    const b64_init = __B64_CONTEXT__;
    const tk_init = __TK__;
    const script_root = __SCRIPT_ROOT__;
    const decodeB64 = (b64) => {
        const bin = atob(b64);
        const u8 = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
        return new TextDecoder().decode(u8);
    };
    const conversation = {
        originalQuery: q_init,
        originalContext: decodeB64(b64_init),
        originalSources: [...urls],
        /* Same reason, different list: a follow-up concatenates fresh per-source
           metadata onto `sources`, so the set the first answer cited is not
           recoverable later. Without this snapshot an edited turn would
           re-answer with truncated metadata and every badge would resolve
           against the wrong source. */
        originalSourceMeta: (typeof sources !== 'undefined' && Array.isArray(sources))
            ? [...sources] : [],
        turns: [{role: 'user', content: q_init, ts: Date.now()}]
    };
    const box = document.getElementById('sxng-stream-box');
    const data = document.getElementById('sxng-stream-data');
    const answerWrap = document.getElementById('sxng-answer-wrap');
    const answersContainer = box.closest('#answers');
    if (answersContainer) answersContainer.classList.add('sxng-super-ai-overview-container');
    const wrapper = box.closest('.answer');
    if (wrapper) wrapper.style.display = 'none';
    let isStreaming = false;

    let pageIsUnloading = false;
    const _markUnloading = () => { pageIsUnloading = true; };
    window.addEventListener('pagehide', _markUnloading);
    window.addEventListener('beforeunload', _markUnloading);

    /* Two different questions, and collapsing them into one measurement produced a
       real wart: "should the clamp be released?" is NOT the same as "is anything
       cut off?".

       Is anything cut off -- measured on the clipping BOX, since the interactive
       row is inside it now. This decides whether the Show more pill is offered.
       Anything at all being cut (answer text, or the row) means the reader needs
       the control, so the answer element alone would under-count here. */
    const isAnswerClipped = () => !!answerWrap
        && answerWrap.classList.contains('sxng-collapsed')
        && answerWrap.scrollHeight > answerWrap.clientHeight + 1;

    /* Should the clamp be released -- measured on the ANSWER only. The clamp
       exists to hide a long ANSWER; if the answer fits inside it, there is
       nothing to reveal, and the clamp must go even when the answer plus the
       action row together exceed the clamp. Measuring the box instead would
       leave a short answer "collapsed" with a Show more pill over a fully
       visible answer,
       where clicking it reveals no extra prose -- only the copy/regenerate row. */
    const answerFitsInClamp = () => !!answerWrap
        && !!data && data.offsetHeight <= answerWrap.clientHeight + 10;

    const refreshOverflowState = () => {
        if (!answerWrap) return;
        if (isAnswerClipped()) answerWrap.classList.add('sxng-is-overflowing');
        else answerWrap.classList.remove('sxng-is-overflowing');
    };

    /* One end-of-stream decision point, used by every caller: drop the clamp if
       there is nothing left to reveal, otherwise make sure the pill is offered
       for whatever IS cut off. Both branches are reachable and neither is a
       no-op for the other, so removing either measurement is observable. */
    const updateShowMore = () => {
        if (!answerWrap) return;
        if (answerWrap.classList.contains('sxng-collapsed') && answerFitsInClamp()) {
            answerWrap.classList.remove('sxng-collapsed');
            answerWrap.classList.remove('sxng-is-overflowing');
            return;
        }
        refreshOverflowState();
    };

    /* Showing the interactive row is the one change that can create overflow AFTER
       the stream has finished: the row is inside the clipping box, and it only
       appears once the model stops. The end-of-stream caller runs this BEFORE
       updateShowMore(), so both measurements are taken with the row present --
       otherwise a short answer that gained a footer would be left clipped with the
       pill never offered, stranding copy, regenerate and the composer. */
    const revealInteractiveRow = () => {
        if (footer) footer.style.display = 'flex';
    };
    
    __CITATION_HELPER_JS__
    /* Badge hover menus are delegated from the answer container rather than
       bound per badge: the streaming reconcile destroys and recreates inline
       nodes on every pass, so listeners attached to a badge would be dropped
       with it, and any registry keyed by node would leak. */
    if (is_interactive && typeof data !== 'undefined' && data) {
        data.addEventListener('pointerover', citeOnPointerOver);
        data.addEventListener('pointerout', citeOnPointerOut);
        data.addEventListener('click', citeOnActivate);
        data.addEventListener('focusin', citeOnFocusIn);
        data.addEventListener('keydown', citeOnKeynav);
        /* The overlay is appended to <body>, so its own dismissal listeners are
           bound once, here, rather than on first show -- a menu that opened for
           the first time could otherwise never be dismissed by a click outside. */
        citeBindDismiss();
    }

    __HIDE_NATIVE_JS__

    __INTERACTIVE_JS_INIT__

    function synthesizeQuery(original, followup) {
        const cleanOrig = original.replace(/^(what|how|why|when|where|who|which|is|are|can|does|do)(\s+(is|are|do|does|can|to|a|an|the))?\s+/i, '');
        const origWords = cleanOrig.split(' ').slice(0, 12);
        return `${origWords.join(' ')} ${followup}`.trim();
    }

    __STREAM_FN_SIG__ {
        if (isStreaming) {
            console.warn('[Super AI Overview] Stream already in progress, ignoring duplicate call');
            return;
        }
        
        isStreaming = true;
        if (data && data.classList) data.classList.add('sxng-busy');
        try {
            const ctx = auxContext || conversation.originalContext;
            if (wrapper) wrapper.style.display = '';
            box.style.display = 'block';

            const controller = new AbortController();
            let timeoutId = setTimeout(() => controller.abort(), 60000);
            const finalQ = __STREAM_Q__;
            
            const bodyObj = { q: finalQ, lang: lang_init, context: ctx, tk: tk_init__STREAM_BODY__,
                                urls: (urls || []).filter(function (x) { return typeof x === 'string' && x; }).slice(0, 200) };
            const res = await fetch(script_root + '/super-ai-overview/stream', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(bodyObj),
                signal: controller.signal
            });

            clearTimeout(timeoutId);
            if (!res.ok) {
                const errSpan = document.createElement('span');
                errSpan.style.color = '#bf616a';
                errSpan.textContent = "Error: " + res.statusText;
                data.appendChild(errSpan);
                return;
            }

            const reader = res.body.getReader();
            const decoder = new TextDecoder();
            let cursor = data.querySelector('.sxng-cursor');
            if (!cursor) {
                cursor = document.createElement('span');
                cursor.className = 'sxng-cursor';
                data.appendChild(cursor);
            }

            let started = false;
            let collectedResponse = '';
            let isThinking = false, thoughtDiv = null, thoughtItem = null;
            /* The response's single action pill: `el`/`body` are the card and its rail
               (both created with the first rung, by pillEnsure), `count` drives the
               header title, and the two stamps bound the total that title reports.
               `auto` is whether the pill still drives its own open state; the first
               click on the header hands that to the reader for good, because a control
               that re-closes under a reader who just opened it is not a control.
               The header comment above the pill functions describes the model. */
            const tl = { el: null, body: null, count: 0, firstStart: 0, lastEnd: 0, done: false, auto: true };

            /* ---- one action pill per response ------------------------------
               Every action the model takes -- a reasoning block, a self-directed
               web search -- used to draw its own disclosure, so a four-step answer
               stacked four cards above the prose and pushed it off screen. One pill
               now owns them all: its title is the CURRENT action's status
               (Thinking -> Thoughts -> Researching: q -> ...), and when the stream
               ends it becomes "Four actions completed in 12s", or the single
               action's own title when only one ran.

               The timeline is open while an action runs and collapses as soon as
               answer prose appears (pillCollapse) -- those two states are the whole
               interaction model until the reader clicks the header, at which point
               tl.auto goes false and the widget stops touching `open` for the rest of
               the response. No user state is fought over, because none is kept: the
               click is a handover, not an override that expires.

               Creation is coupled to the first rung (pillEnsure is called only from
               pillBegin), which is what guarantees a response with no actions draws
               no pill: there is no moment in which an empty card exists. Each turn
               runs its own startStream(), so a follow-up gets a fresh pill rather
               than appending to the previous answer's. */

            /* Seconds to "12s" or "1m 5s". One formatter for the per-rung duration and
               the aggregate title, so the two can never disagree about the shape of a
               duration; spelled rather than toFixed'd because the title is prose. */
            function tlDur(secs) {
                const s = Math.max(1, Math.round(secs));
                if (s < 60) return s + 's';
                return Math.floor(s / 60) + 'm ' + (s % 60) + 's';
            }

            /* The aggregate title's count, spelled out through five: "Four actions
               completed in 12s" reads as prose, and past five digits stop being
               shorter than the word. */
            function tlCount(n) {
                const words = ['No', 'One', 'Two', 'Three', 'Four', 'Five'];
                return n < words.length ? words[n] : String(n);
            }

            /* The pill, built once per response. Elements only, never a markup
               string: rung labels carry a query the model chose and rung bodies carry
               remote titles and chain-of-thought, and the page ships no CSP header, so
               createElement + textContent is the XSS boundary.

               It hangs off the cursor, which is where this response's own nodes land:
               an answer that acts before it speaks gets the pill above its prose, and
               the rare stream that thinks mid-answer gets it wherever the first action
               happened. It is deliberately NOT pinned to the top of the container -- on
               a follow-up turn the container still holds the previous answer, and a pill
               above that would attribute these actions to it. */
            function pillEnsure() {
                if (tl.el) return tl.el;
                /* Only .sxng-reasoning + the live class: the card rule already owns
                   the surface, and a second class nothing styles is a class someone
                   later has to discover is dead. */
                const details = document.createElement('details');
                details.className = 'sxng-reasoning sxng-reasoning-live';
                const sum = document.createElement('summary');
                /* The reader takes the open state over for good on their first click.
                   Click on the summary -- not the toggle event -- because toggle fires
                   for our own programmatic writes and for keyboard activation of any
                   details, and because during the click the browser's default toggle
                   has not run yet: the handler cannot know which way the reader moved
                   it, and does not need to. Which way they chose is theirs; all that is
                   decided here is that the stream stops having an opinion. Anything
                   less permanent would be undone by the next render -- collapsing under
                   a reader who just clicked open is the bug this retires. */
                sum.addEventListener('click', function () { tl.auto = false; });
                /* The header label and its elapsed time are CSS-generated
                   (content: attr(...)) so "Copy answer" cannot paste either; the dot
                   and chevron are empty elements for the same reason. */
                sum.setAttribute('data-live-label', '');
                const dot = document.createElement('span');
                dot.className = 'sxng-thought-dot';
                dot.setAttribute('aria-hidden', 'true');
                const chev = document.createElement('span');
                chev.className = 'sxng-thought-chev';
                chev.setAttribute('aria-hidden', 'true');
                sum.appendChild(dot);
                sum.appendChild(chev);
                details.appendChild(sum);
                const body = document.createElement('div');
                body.className = 'sxng-tl-body';
                details.appendChild(body);
                (cursor ? cursor.before(details) : data.appendChild(details));
                tl.el = details;
                tl.body = body;
                return details;
            }

            /* Write the pill's title. `live` keeps the sheen on while an action runs;
               asked to clear it, it does so only once no rung is live, so the sheen
               stops the moment the last action closes rather than waiting for the whole
               answer to stream. */
            function pillTitle(label, live) {
                if (!tl.el) return;
                const sum = tl.el.querySelector('summary');
                if (sum) sum.setAttribute('data-live-label', label || '');
                if (live) { tl.el.classList.add('sxng-reasoning-live'); return; }
                if (!tl.body || !tl.body.querySelector('.sxng-tl-item-live')) {
                    tl.el.classList.remove('sxng-reasoning-live');
                }
            }

            /* Close one rung: past-tense label, its own elapsed time, and the final
               label remembered for whoever closes it next. `quiet` suppresses the title
               write, which is what the end-of-stream sweep wants -- it closes whatever
               the closer tokens missed without overwriting the aggregate title
               pillFinish has already chosen. Returns whether it did anything, so the
               two callers can share the guard instead of each remembering it. */
            function tlCloseItem(item, finalLabel, quiet) {
                if (!item || !item.classList || !item.classList.contains('sxng-tl-item-live')) return false;
                item.classList.remove('sxng-tl-item-live');
                const lab = item.querySelector('.sxng-tl-label');
                const text = finalLabel || (lab ? lab.textContent : '');
                if (lab && finalLabel) lab.textContent = finalLabel;
                const meta = item.querySelector('.sxng-tl-meta');
                const started = Number(item.dataset.tlStart);
                if (meta && started && !meta.textContent) {
                    meta.textContent = tlDur((Date.now() - started) / 1000);
                }
                if (item.dataset.tlStart) delete item.dataset.tlStart;
                if (text) item.setAttribute('data-tl-final-label', text);
                tl.lastEnd = Date.now();
                if (!quiet) pillTitle(text, false);
                return true;
            }

            /* Open a rung. Returns the item; its .sxng-thought-content is where the
               owning machine puts the action's own text. Only ever called from the two
               stream scanners, which have both drained their queue by the time
               pillFinish runs -- `done` is one-shot precisely because nothing can open
               a rung after the close, and an assertion-free guard for a case that
               cannot happen would only hide it if that ever stopped being true. */
            function pillBegin(kind, label) {
                pillEnsure();
                if (!tl.count) tl.firstStart = Date.now();
                const item = document.createElement('div');
                item.className = 'sxng-tl-item sxng-tl-item-live';
                item.dataset.tlKind = kind;
                item.dataset.tlStart = String(Date.now());
                const node = document.createElement('span');
                node.className = 'sxng-tl-node';
                node.setAttribute('aria-hidden', 'true');
                const head = document.createElement('div');
                head.className = 'sxng-tl-head';
                const lab = document.createElement('span');
                lab.className = 'sxng-tl-label';
                lab.textContent = label;
                const meta = document.createElement('span');
                meta.className = 'sxng-tl-meta';
                meta.setAttribute('aria-hidden', 'true');
                head.appendChild(lab);
                head.appendChild(meta);
                const body = document.createElement('div');
                body.className = 'sxng-thought-content';
                item.appendChild(node);
                item.appendChild(head);
                item.appendChild(body);
                tl.body.appendChild(item);
                tl.count++;
                /* An action in progress is worth watching, so the rail opens for it;
                   the first line of the answer closes it again. Once the reader has
                   clicked the header, neither half of that policy applies any more --
                   re-opening here would hijack a reader who had just closed it to get
                   the answer out of the way. */
                if (tl.auto) tl.el.setAttribute('open', '');
                pillTitle(label, true);
                return item;
            }

            /* Update a live rung's label -- the search query arriving while the
               instance searches -- and mirror it into the pill title, which always
               shows the current action. */
            function pillRelabel(item, label) {
                if (!item) return;
                const lab = item.querySelector('.sxng-tl-label');
                if (lab) lab.textContent = label;
                if (item.classList.contains('sxng-tl-item-live')) pillTitle(label, true);
            }

            /* Close a rung from its own machine. Idempotent, because the closer token
               and the end-of-stream sweep can both reach the same rung. */
            function pillEnd(item, finalLabel) {
                tlCloseItem(item, finalLabel, false);
            }

            /* Collapse the rail once the answer is on screen: the actions are context,
               the answer is the point, and leaving the rail open pushed the prose below
               the fold on exactly the long answers that needed it most. Cheap enough to
               call from every render path -- which is precisely why the reader's own
               click has to win: this runs on every line of prose, so anything less
               permanent than `tl.auto` re-collapses under a reader who just expanded it. */
            function pillCollapse() {
                if (!tl.auto) return;
                if (tl.el && tl.el.hasAttribute('open')) tl.el.removeAttribute('open');
            }

            /* Close the pill out. One action leaves its own title on the header -- a
               count of one is noise -- with the elapsed time at the right, which is how
               a lone reasoning block read before the timeline existed. More than one
               spells the total into the title, and the per-rung durations stay on the
               rungs, so the header never repeats a number twice. */
            function pillFinish() {
                if (!tl.el || tl.done) return;
                tl.done = true;
                /* Anything the closer tokens missed closes quietly first, so the title
                   describes every rung that exists -- including a rung abandoned by a
                   stream that died mid-search. */
                if (tl.body) {
                    Array.prototype.forEach.call(
                        tl.body.querySelectorAll('.sxng-tl-item-live'),
                        function (item) {
                            /* An abandoned action gets the truth in past tense. Naming a
                               search "Thoughts" -- which is what the old per-card sweep
                               did to any live disclosure -- tells the reader a reasoning
                               block ran when none did, and hides that the search never
                               came back. */
                            tlCloseItem(item,
                                item.getAttribute('data-tl-kind') === 'search' ? 'Search interrupted' : 'Thoughts',
                                true);
                        }
                    );
                }
                const secs = ((tl.lastEnd || Date.now()) - tl.firstStart) / 1000;
                tl.el.classList.remove('sxng-reasoning-live');
                /* End of stream is not the reader changing their mind: a rail they
                   opened mid-answer stays open through the terminal, or the takeover
                   would only last until the last token landed. */
                if (tl.auto) tl.el.removeAttribute('open');
                const sum = tl.el.querySelector('summary');
                if (!sum) return;
                if (tl.count === 1) {
                    const only = tl.body.querySelector('.sxng-tl-item');
                    const lab = only && only.querySelector('.sxng-tl-label');
                    const text = (only && only.getAttribute('data-tl-final-label'))
                        || (lab && lab.textContent) || 'Actions';
                    const meta = only && only.querySelector('.sxng-tl-meta');
                    /* The header carries the elapsed time, so the rung must not carry it
                       too: with one action the two are the same measurement, and two
                       copies of a number are two chances to disagree. */
                    const stamp = (meta && meta.textContent) || tlDur(secs);
                    if (meta) meta.textContent = '';
                    sum.setAttribute('data-live-label', text);
                    sum.setAttribute('data-thought-duration', stamp);
                    return;
                }
                sum.setAttribute('data-live-label', tlCount(tl.count) + ' actions completed in ' + tlDur(secs));
                sum.setAttribute('data-thought-duration', '');
            }
            /* ---- research span state, and the machine that consumes them ----
               Declared next to the reasoning state for the same reason the reasoning
               machine is where it is: everything here parses one shared streamBuffer.

               It is a function called from two places rather than inline code in one,
               and that is the whole lesson of this region. Both machines scan the same
               buffer for their own delimiters; whichever runs first consumes text up to
               its marker, so with a fixed order each one occasionally swallows the
               other's block -- a thinking disclosure that never appears, or a research
               span printed as answer prose. Neither failure is visible in a test that
               only ever feeds one machine at a time. Calling both machines in both
               orders, with each deferring to whichever marker comes first, is what
               makes them composable. */
            let isResearching = false, researchItem = null, researchRaw = '';

            /* Length of the trailing run that could still grow into a delimiter. A
               network chunk boundary falls wherever the kernel likes, so the browser
               routinely sees "The answer begins" + "[[sxng" + "_research]]": without
               this the half-token looks like ordinary text, gets flushed into the
               answer, and the marker that follows never matches anything. Same
               discipline the reasoning machine applies to its own tag. */
            function rsxPartialTail(s) {
                if (!s) return 0;
                /* What may be held is any PROPER prefix of either token, so each
                   marker is tested against its own length. The bound used to be
                   min(open, close) - 1, and the two markers are not the same length:
                   the closer carries one character more than the opener. The longest
                   partial of the longer marker was therefore never held, and printed
                   itself into the answer -- which the boundary sweep in tests/research
                   reproduces, and which nothing else in the suite could see because it
                   needs exactly one specific trailing length. */
                const max = Math.min(s.length,
                    Math.max(RSX_OPEN.length - 1, RSX_CLOSE.length - 1));
                for (let k = max; k > 0; k--) {
                    const tail = s.substring(s.length - k);
                    if ((tail.length < RSX_OPEN.length && RSX_OPEN.startsWith(tail))
                     || (tail.length < RSX_CLOSE.length && RSX_CLOSE.startsWith(tail))) return k;
                }
                return 0;
            }

            /* Mirror the query into the label while the span is open. The generator
               emits the opener and the query together and then leaves to search, so
               without this the disclosure reads a bare "Researching" for the whole
               wait -- indistinguishable from a hang, which defeats the reason the span
               opens before the search instead of after it. */
            function rsxMirrorLabel(raw) {
                if (!researchItem) return;
                const nl = raw.indexOf('\n');
                const q = (nl === -1 ? raw : raw.substring(0, nl)).replace(/[\r\n\t]+/g, ' ').trim().slice(0, 200);
                pillRelabel(researchItem, q ? ('Researching: ' + q) : 'Researching');
            }

            /* Close a research span: label it, and adopt the sources it carried.
               Called only from the closer tag. The stream-end sweep closes an
               unterminated span without calling this, which is the right outcome --
               sources that never arrived must not be invented. */
            function finishResearch(raw) {
                if (!researchItem) return;
                const nl = raw.indexOf('\n');
                const query = (nl === -1 ? raw : raw.substring(0, nl)).replace(/[\r\n\t]+/g, ' ').trim().slice(0, 200);
                let payload = null;
                try {
                    payload = JSON.parse(nl === -1 ? '' : raw.substring(nl + 1));
                } catch (e) {
                    payload = null;
                }
                const list = payload && Array.isArray(payload.s) ? payload.s : [];
                const start = (payload && typeof payload.n === 'number' && payload.n > 0)
                    ? payload.n : (sources.length + 1);

                /* Aligned by index rather than appended: the number the model wrote is
                   the only thing tying a marker to a row, so a gap has to stay a gap
                   here too instead of shifting every later citation onto the wrong
                   domain. Bounded because start comes from the server's own numbering. */
                if (start - 1 > sources.length) {
                    while (sources.length < start - 1 && sources.length < 500) {
                        sources.push(null);
                        urls.push('');
                    }
                }

                let adopted = 0;
                for (const row of list.slice(0, 50)) {
                    if (!row || typeof row !== 'object' || typeof row.u !== 'string') continue;
                    /* Same scheme the markdown renderer applies to links: a searched
                       page's URL is remote input, and javascript: or data: would
                       otherwise reach the citation menu as a clickable href. */
                    if (!/^(?:https?:\/\/)[^\s"'<>]+$/i.test(row.u)) continue;
                    if (typeof row.t !== 'string') row.t = '';
                    if (typeof row.s !== 'string') row.s = '';
                    if (typeof row.f !== 'string') row.f = '';
                    sources.push(row);
                    urls.push(row.u);
                    adopted++;
                }

                /* textContent, never innerHTML: this is the XSS boundary. Titles and
                   snippets are whatever a remote server published, and the instance
                   sends no CSP header, so there is no second line of defence. */
                const hosts = [];
                for (const row of list.slice(0, 6)) {
                    if (!row || typeof row.u !== 'string') continue;
                    const hm = /^https?:\/\/([^/]+)/i.exec(row.u);
                    if (hm && hosts.indexOf(hm[1]) === -1) hosts.push(hm[1]);
                }
                const rung = researchItem.querySelector('.sxng-thought-content');
                if (rung) {
                    rung.textContent = adopted
                        ? ('Added ' + adopted + ' source' + (adopted === 1 ? '' : 's')
                           + (hosts.length ? (': ' + hosts.join(', ')) : ''))
                        : 'No usable results';
                }
                /* Close the rung rather than a card: the pill survives the action, and
                   writing the label last, unconditionally, is correct whichever of the
                   closer tag and the stream-end sweep ran first -- pillEnd is idempotent
                   once the rung's live class is gone, so data-tl-final-label is what a
                   later sweep repeats instead of falling back to "Thoughts". */
                const past = query ? ('Researched: ' + query) : 'Researched';
                pillEnd(researchItem, past);
            }

            /* The scanner. Every branch either removes a whole marker or leaves behind
               strictly less than one marker's worth of tail, so the loop always
               terminates. */
            function consumeResearchSpans() {
                while (true) {
                    /* A delimiter that straddles a chunk boundary is held back, but
                       only from the write. Bailing out of the whole scanner instead --
                       which is what this did -- stalled the other machine too, so a
                       buffer whose last read ended mid-token was never drained. */
                    const rOpen = streamBuffer.indexOf(RSX_OPEN);
                    const rClose = streamBuffer.indexOf(RSX_CLOSE);
                    if (rOpen === -1 && rClose === -1) {
                        /* Inside an open span with no marker left: the body still has to
                           come out of the buffer, or the query never reaches the label
                           and the visitor stares at a bare "Researching" for the whole
                           search -- the exact failure the span exists to prevent. */
                        if (isResearching) {
                            const tail = rsxPartialTail(streamBuffer);
                            researchRaw += streamBuffer.substring(0, streamBuffer.length - tail);
                            streamBuffer = streamBuffer.substring(streamBuffer.length - tail);
                            rsxMirrorLabel(researchRaw);
                        }
                        return;
                    }

                    /* Defer only when the reasoning machine's EARLIEST marker precedes
                       this machine's earliest one -- the mirror of the rule the
                       reasoning machine applies to these two delimiters. The old rule
                       compared our marker against whichever reasoning tag it happened
                       to expect next, so when the buffer held the other one (a closing
                       tag while it waited for an opening) the comparison used a
                       position with no right to be in it. Both machines could then
                       defer on the same buffer, nothing shrank, and whatever was left
                       went out as answer text. A marker belongs to exactly one
                       machine, so earliest-to-earliest means exactly one acts. */
                    const thNext = Math.min(streamBuffer.indexOf("<think>") === -1 ? Infinity : streamBuffer.indexOf("<think>"),
                                             streamBuffer.indexOf("</think>") === -1 ? Infinity : streamBuffer.indexOf("</think>"));
                    const rsxNext = Math.min(rOpen === -1 ? Infinity : rOpen,
                                             rClose === -1 ? Infinity : rClose);
                    if (thNext < rsxNext) return;

                    if (!isResearching) {
                        if (rOpen === -1 || (rClose !== -1 && rClose < rOpen)) {
                            /* A close with no open is a truncated or forged stream. Drop
                               the furniture; never let it read as answer text. */
                            streamBuffer = streamBuffer.replace(RSX_CLOSE, '');
                            continue;
                        }
                        const pre = streamBuffer.substring(0, rOpen);
                        if (pre) {
                            if (!started) {
                                const trimmed = pre.replace(/^[\s.,;:!?]+/, '');
                                if (trimmed || collectedResponse.trim()) {
                                    if (cursor && !cursor.isConnected) data.appendChild(cursor);
                                    started = true;
                                }
                            }
                            if (started) {
                                buffer += pre;
                                flushBuffer(false);
                            }
                            collectedResponse += pre;
                        }
                        isResearching = true;
                        researchRaw = '';
                        /* Built entirely with createElement + textContent, because a
                           model-chosen query and remote titles are both untrusted and
                           this page has no CSP to fall back on. The rung lives on the
                           response's single pill rather than in a card of its own. */
                        researchItem = pillBegin('search', 'Researching');
                        streamBuffer = streamBuffer.substring(rOpen + RSX_OPEN.length);
                        rsxMirrorLabel('');
                        continue;
                    }

                    if (rClose !== -1 && (rOpen === -1 || rClose < rOpen)) {
                        researchRaw += streamBuffer.substring(0, rClose);
                        streamBuffer = streamBuffer.substring(rClose + RSX_CLOSE.length);
                        const finished = researchRaw;
                        researchRaw = '';
                        isResearching = false;
                        finishResearch(finished);
                        researchItem = null;
                        continue;
                    }

                    /* Inside the span, no close yet: take everything but a trailing
                       fragment that could still grow into the closer. */
                    const hold = rsxPartialTail(streamBuffer);
                    researchRaw += streamBuffer.substring(0, streamBuffer.length - hold);
                    streamBuffer = streamBuffer.substring(streamBuffer.length - hold);
                    rsxMirrorLabel(researchRaw);
                    return;
                }
            }

            let buffer = '';
            // Streaming renders line-by-line so markup appears token-by-token like before;
            // a line is only rendered once it is terminated, and a trailing '[' is held
            // back so a citation never flickers as literal text.
            const ownMd = (el) => el && el.nodeType === 1 && el.classList && el.classList.contains('sxng-md-blk');
            const mdNodes = [];

            /* Table rows arrive one line at a time while streaming, and
               renderMarkdown() only assembles a table from a multi-line buffer, so
               without help each row would become its own one-row <table>.
               Accumulate rows into the open table instead, the same way lists are
               continued below. The
               |---|---| separator row is consumed, not rendered: the header row is
               already emitted as <th>. */
            /* A GFM table cannot be recognized from ONE line: the header is only a header
               once the delimiter row lands. appendMdLine() sees one committed line at a
               time, so a candidate header is HELD (pendingTableHeader) until the next line
               resolves it, and the provisional preview refuses to show any candidate tail
               (mdTableCandidate) - previewing a header as a paragraph and then rebuilding
               it as a table is exactly the flicker this file's other fixes exist to avoid.
               tableMayExtend: a blank line closes a table even though it commits nothing,
               and the block history alone cannot show that. */
            let pendingTableHeader = null;
            let tableMayExtend = false;

            /* A fenced code block spans many lines but appendMdLine() commits one at a
               time, so the open block's <code> is held here and each arriving line is
               appended into it -- the same trick used for open lists and tables. Like
               those, it is function-scoped, so a follow-up turn resets it. */
            let openFence = null;

            const lastOpenTable = () => {
                if (lastMdBlockTag() !== 'TABLE') return null;
                const lastEl = mdNodes[mdNodes.length - 1];
                return mdStreamBlockEl(lastEl.firstElementChild);
            };

            const commitMdLine = (line) => {
                const frag = renderMarkdown(line, urls);
                Array.from(frag.childNodes).forEach(node => {
                    const tag = node.classList && node.classList.contains('sxng-md-list') ? node : null;
                    if (!ownMd(node)) {
                        const holder = document.createElement('div');
                        holder.className = 'sxng-md-blk';
                        holder.appendChild(node);
                        node = holder;
                    }
                    // Continue an open list instead of starting a new one per line.
                    // Compare against the last node we appended, not data.lastElementChild:
                    // cursor.before() always leaves the cursor element as the last child.
                    const lastEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                    const openList = tag && ownMd(lastEl) ? mdStreamBlockEl(lastEl.firstElementChild) : null;
                    if (openList && openList.tagName === tag.tagName) {
                        // Merge the *items*; appending the node itself would nest a list.
                        const incoming = node.firstElementChild;
                        while (incoming && incoming.firstChild) openList.appendChild(incoming.firstChild);
                        return;
                    }
                    cursor.before(node);
                    mdNodes.push(node);
                });
            };

            /* Release a header that never got its delimiter: it was only prose. */
            const flushPendingTableHeader = () => {
                if (pendingTableHeader === null) return;
                const held = pendingTableHeader;
                pendingTableHeader = null;
                commitMdLine(held);
            };

            const appendTableRow = (table, cells, header) => {
                mdTableBody(table).appendChild(mdTableRow(cells, mdTableAligns.get(table) || [], header, urls));
            };

            const QUOTE_LINE_RX = /^\s*>/;

            const quoteParaEl = (line) => {
                // Matches renderMarkdown()'s shape exactly (bare <p>, no class) so the
                // reconciler sees the same signature whether a quote was rendered in one
                // pass or merged line by line.
                const p = document.createElement('p');
                p.appendChild(renderInline(line.replace(/^\s*>\s?/, ''), urls));
                return p;
            };

            const appendMdLine = (line) => {
                /* Answer prose is on screen, so the actions are context now:
                   close the rail over them. Called per line, so a reader who
                   opens it mid-stream gets it closed again by the next line;
                   after the stream it is theirs, and nothing re-collapses. */
                pillCollapse();
                /* An open fence eats everything verbatim until its closing line, so this
                   runs BEFORE the blank-line and table handling: a blank line inside a
                   snippet is content, not a block terminator, and a "| a | b |" line
                   inside one must never reach the table rules. */
                if (openFence) {
                    if (mdFenceClose(line, openFence.marker)) { openFence = null; return; }
                    appendCodeLine(mdCodeContentEl(openFence.pre), line);
                    return;
                }

                if (!line.trim()) {
                    // A blank line ends the table in progress; the block history cannot
                    // show this because a blank line commits no node.
                    tableMayExtend = false;
                    flushPendingTableHeader();
                    return;
                }

                const aligns = mdDelimiterAligns(line);
                const fence = mdFenceOpen(line);

                /* The delimiter row that matches the held header opens the table; the
                   header itself was deliberately never rendered, so this costs no
                   replacement and no re-animation. */
                if (aligns && pendingTableHeader !== null
                        && mdRowCells(pendingTableHeader).length === aligns.length) {
                    const holder = document.createElement('div');
                    holder.className = 'sxng-md-blk';
                    holder.appendChild(renderTable(pendingTableHeader, aligns, [], urls));
                    cursor.before(holder);
                    mdNodes.push(holder);
                    pendingTableHeader = null;
                    tableMayExtend = true;
                    return;
                }

                if (tableMayExtend && lastMdBlockTag() === 'TABLE' && mdTableRowContinues(line)) {
                    appendTableRow(lastOpenTable(), mdRowCells(line), false);
                    return;
                }

                // Anything else settles the header question before it commits.
                flushPendingTableHeader();
                tableMayExtend = false;

                /* Opening a fence: commit the card (empty body, language on it) and keep
                   its <code> open so following lines append into it. The table state was
                   settled above so the code block lands after any held paragraph.
                   An unknown/absent language is fine -- CSS only paints a label when
                   data-lang is present. */
                if (fence) {
                    commitMdLine(line);
                    const holder = mdNodes[mdNodes.length - 1];
                    const pre = holder && ownMd(holder) ? mdStreamBlockEl(holder.firstElementChild) : null;
                    if (pre && pre.tagName === 'PRE' && mdCodeContentEl(pre)) {
                        openFence = { marker: fence.marker, pre: pre };
                    }
                    return;
                }

                /* A delimiter with no header above it is dropped (the old behaviour: a
                   stray "|---|" rendered a table made entirely of dashes). But NOT when the
                   line is also a horizontal rule -- a bare "---" has no pipes, so it parses
                   as a one-column delimiter, and swallowing it would delete the break in
                   this path only: the one-shot renderer tests mdIsBreakLine before its
                   table branch, so the same input would render an <hr> on reload and
                   nothing while streaming. The two paths must agree regardless of how
                   often the input arrives.

                   It arrives rarely now that the prompt stopped asking for section breaks
                   (0 across 9 live generations), and never from the cache -- cached answers
                   replay through renderMarkdown directly, not through appendMdLine. So this
                   carve-out is no longer exercised daily, which is exactly when an
                   unexplained guard gets "cleaned up". tests/stream.mjs pins it at five
                   chunk sizes; removing the `!mdIsBreakLine` fails there. */
                if (aligns && !mdIsBreakLine(line)) return;

                /* Still prose that carries a pipe: it may be the header of a table whose
                   delimiter has not arrived yet, so hold it instead of committing a
                   paragraph that would have to be destroyed a line later. */
                if (mdTableCandidate(line)) {
                    pendingTableHeader = line;
                    return;
                }

                /* renderMarkdown() merges consecutive "> " lines of ONE text into a
                   single <blockquote>, but this path commits one source line at a time,
                   so without the merge each quote line became its own block: several
                   stacked bars instead of one multi-line quote. */
                if (QUOTE_LINE_RX.test(line)) {
                    const prevEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                    const prevBlock = ownMd(prevEl) ? mdStreamBlockEl(prevEl.firstElementChild) : null;
                    if (prevBlock && prevBlock.tagName === 'BLOCKQUOTE') {
                        prevBlock.appendChild(quoteParaEl(line));
                        return;
                    }
                }

                commitMdLine(line);
            };

            // The live model answers most queries as ONE long line, so waiting for a
            // newline would leave the box empty for the whole generation and then dump.
            // The unterminated tail is rendered provisionally into one holder that is
            // refreshed each frame and replaced when the real line lands, which keeps
            // the upstream token-by-token feel without ever showing half markup.
            //
            // The refresh has to reconcile rather than rebuild. .sxng-chunk carries a
            // fade-in animation, and CSS restarts an element's animation when it is
            // re-inserted, so replacing the tail subtree made every span on screen
            // re-fade from opacity 0 on every frame -- visible flicker over the whole
            // answer. Reusing unchanged nodes (and mutating text in place, which does
            // not restart an animation) keeps only genuinely new text animating.
            let provisional = null;
            let provShown = null;

            // Identity is tag + class + href; the renderers only ever emit elements,
            // and two text nodes at the same slot are treated as the same node so
            // their content is updated in place instead of via re-insertion.
            const nodeSig = (n) => n.nodeType !== 1
                ? '#' + n.nodeName
                : n.tagName + '|' + n.className + '|' + (n.getAttribute('href') || '');

            const hasElementChild = (n) => Array.from(n.childNodes).some(k => k.nodeType === 1);

            const reconcile = (parent, incoming) => {
                const existing = Array.from(parent.childNodes);
                let i = 0;
                for (; i < incoming.length; i++) {
                    const next = incoming[i];
                    const cur = existing[i];
                    if (!cur || nodeSig(cur) !== nodeSig(next)) break;
                    const nextKids = Array.from(next.childNodes);
                    // Text-only leaf: assign on the element itself so its fade-in
                    // (already running or finished) is left alone.
                    if (!hasElementChild(next) && !hasElementChild(cur)) {
                        if (cur.textContent !== next.textContent) cur.textContent = next.textContent;
                        continue;
                    }
                    reconcile(cur, nextKids);
                }
                // Tail that shrank or changed shape: drop it, then insert what is new.
                for (let k = i; k < existing.length; k++) existing[k].remove();
                for (; i < incoming.length; i++) parent.appendChild(incoming[i]);
            };

            /* Tag of the last committed block, with a table card unwrapped: used by the
               preview rules, which have to mirror what appendMdLine() would do. */
            const lastMdBlockTag = () => {
                const lastEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                const b = ownMd(lastEl) ? mdStreamBlockEl(lastEl.firstElementChild) : null;
                return b ? b.tagName : null;
            };

            const drawProvisional = (raw) => {
                /* Prose is on screen even when it is still the preview. */
                pillCollapse();
                /* Never preview a half-typed table row: the only faithful preview is the
                   raw "| Daily | 20-80%" text, which then has to be torn down and replaced
                   by real cells -- raw pipes flashing on screen and an animated subtree
                   destroyed. Better to hold those few tokens silently; the row appears
                   complete on its newline. Holds for any line with an unescaped pipe
                   (GFM headers and body rows need not be wrapped in outer pipes), and for
                   a delimiter being typed while a header is pending. */
                if (mdTablePreviewHeld(raw) || (pendingTableHeader !== null && /^[:\-|\s]+$/.test(raw))) { clearProvisional(); return; }
                if (tableMayExtend && lastMdBlockTag() === 'TABLE' && hasRowPipe(raw)) { clearProvisional(); return; }
                // Same reasoning for a heading marker that has not reached its space yet:
                // renderMarkdown needs "# " to see a heading, so "#" alone previews as a
                // paragraph of hashes which is then destroyed when the heading commits.
                if (/^#+$/.test(raw.trim())) { clearProvisional(); return; }
                /* Same reasoning for a quote continuation: it merges into the committed
                   <blockquote> above rather than forming its own block, so there is no
                   faithful preview of it. */
                if (QUOTE_LINE_RX.test(raw) && lastMdBlockTag() === 'BLOCKQUOTE') { clearProvisional(); return; }
                /* A live fence has no faithful preview either: its lines land inside the
                   committed <pre>, and rendering the tail as a paragraph would show code
                   outside the card and then destroy it. Each newline commits a line, so
                   the block still grows line by line; only the few tokens between newlines
                   are delayed. */
                if (openFence) { clearProvisional(); return; }
                /* A tail that is becoming a fence ("```", "```json") must not preview as
                   a code card that the real commit then replaces. */
                if (/^\s*(```|~~~)/.test(raw)) { clearProvisional(); return; }
                // Never preview an unterminated citation marker; it would flash as
                // literal "[2" text, which upstream deliberately avoided.
                const oi = raw.lastIndexOf('[');
                const text = (oi !== -1 && raw.indexOf(']', oi) === -1) ? raw.substring(0, oi) : raw;
                // A held citation marker leaves the preview identical; render nothing
                // at all in that case rather than touching the DOM.
                if (text === provShown) return;
                provShown = text;
                const frag = renderMarkdown(text, urls);
                const blocks = Array.from(frag.childNodes);
                if (!blocks.length) { clearProvisional(); return; }
                if (!provisional) {
                    provisional = document.createElement('div');
                    provisional.className = 'sxng-md-prov';
                    cursor.before(provisional);
                }
                reconcile(provisional, blocks);
            };

            const clearProvisional = () => {
                provShown = null;
                if (provisional) { provisional.remove(); provisional = null; }
            };

            // When the preview already shows exactly the text being committed, adopt
            // those nodes instead of re-rendering them. Re-inserting an element restarts
            // the fade-in of everything inside it, so tearing the preview down and
            // appending an identical line made the entire answer blink at the moment
            // streaming completed. Dropping the marker class is enough to commit it.
            /* appendMdLine() carries cross-line state: a bullet merges into an open
               <ul>/<ol> and a pipe row into an open <table>. Adoption would skip that
               and emit one list or one table per line, so adoption is only allowed when
               the last committed block is neither a list nor a table. */
            const adoptionBlocked = (line) => {
                // While a header is pending nothing may be adopted from the preview: the
                // pending paragraph must be committed first, which would re-order blocks.
                if (pendingTableHeader !== null) return true;
                /* A live fence appends into the committed <pre>; adopting the preview
                   would skip that. And a fence OPENER must never be adopted either:
                   adoption bypasses appendMdLine(), so openFence would never be set and
                   every line of the snippet would then render as prose -- the same class
                   of bug that lost tables when a header was adopted as a paragraph. */
                if (openFence || mdFenceOpen(line)) return true;
                /* A pipe-carrying line is meant to be committed by appendMdLine, which
                   holds it as a header candidate until the delimiter resolves. Adopting
                   such a line straight out of the preview rendered it as a paragraph and
                   skipped appendMdLine, so pendingTableHeader was never set -- the
                   delimiter line that followed then had no header to pair with and was
                   dropped as an orphan, losing the whole table. This raced: it only bit
                   when a preview node happened to be alive at the moment the line
                   flushed, so the table appeared on most runs and plain prose on some.
                   Blocking here is the same correctness-over-adoption trade already made
                   for lists, tables and quotes below. */
                if (mdTableCandidate(line)) return true;
                const lastEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                if (!ownMd(lastEl) || !lastEl.firstElementChild) return false;
                const lastBlock = mdStreamBlockEl(lastEl.firstElementChild);
                if (!lastBlock) return false;
                const t = lastBlock.tagName;
                // Only block when THIS line is what would merge; a heading, quote or
                // paragraph after an open list/table starts its own block, so adopting
                // its preview is still correct.
                if (t === 'UL' || t === 'OL') return /^\s*([-*+]|\d+[.)])\s+/.test(line);
                if (t === 'TABLE' && tableMayExtend) return mdTableRowContinues(line);
                // Same reason as lists and tables: adopting a quoted preview would skip
                // the merge into the open <blockquote> above it.
                if (t === 'BLOCKQUOTE') return QUOTE_LINE_RX.test(line);
                return false;
            };

            const adoptProvisional = () => {
                const holder = provisional;
                provisional = null;
                provShown = null;
                // Match the committed node shape: div.sxng-md-blk wrapping one block.
                holder.classList.remove('sxng-md-prov');
                holder.classList.add('sxng-md-blk');
                mdNodes.push(holder);
                return true;
            };

            /* Committing a line that is already on screen as the provisional preview.
               The preview usually shows only a prefix of the line (it is redrawn every
               frame as tokens arrive), so matching provShown exactly almost never fires;
               rendering the finished line INTO the existing holder and reconciling keeps
               every span that did not change and animates only the genuinely new tail.
               A preview that has not been created yet, or a line that resolves to more
               than one block, falls back to the plain append path. */
            const promoteLineIfShown = (line) => {
                if (!provisional || adoptionBlocked(line)) return false;
                const blocks = Array.from(renderMarkdown(line, urls).childNodes);
                if (blocks.length !== 1) return false;
                reconcile(provisional, blocks);
                return adoptProvisional();
            };

            const promoteProvisional = () => {
                // Final flush: only a single unterminated line can be adopted verbatim.
                if (!provisional || provShown === null || provShown !== buffer
                        || buffer.indexOf('\n') !== -1) return false;
                if (adoptionBlocked(buffer)) return false;
                return adoptProvisional();
            };

            const flushBuffer = (force = false) => {
                if (!buffer && !force) return;

                buffer = buffer.replace(/\[(?:KNOWLEDGE GRAPH|INFOBOX|\*)\]/g, '');

                if (force) {
                    if (pendingTableHeader === null && buffer && promoteProvisional()) { buffer = ''; return; }
                    /* With an unresolved header candidate, adoption is off the table: the
                       preview shows the tail line, but that paragraph must land AFTER the
                       released header, and adoption would commit it first. Drop the preview
                       and re-append - appendMdLine() releases the held header itself, so
                       the order stays correct and only the final line re-renders. */
                    clearProvisional();
                    if (buffer) appendMdLine(buffer);
                    buffer = '';
                    // A tail line can itself be the new candidate; nothing follows it.
                    flushPendingTableHeader();
                    return;
                }

                let nl;
                while ((nl = buffer.indexOf('\n')) !== -1) {
                    const line = buffer.substring(0, nl);
                    buffer = buffer.substring(nl + 1);
                    /* A held header is resolved by THIS line (delimiter opens a table,
                       row extends it) or released as prose. Releasing must happen before
                       the adoption check below, or the adopted block would be committed
                       ahead of the paragraph that precedes it. */
                    if (pendingTableHeader !== null
                            && !(mdDelimiterAligns(line) && mdRowCells(pendingTableHeader).length === mdDelimiterAligns(line).length)) {
                        clearProvisional();
                        flushPendingTableHeader();
                    }
                    // The tail was already on screen as the provisional preview, so
                    // adopting those nodes is what keeps them from re-fading: destroying
                    // the preview and rebuilding the same line was the remaining source
                    // of flicker for every answer with more than one line.
                    if (!promoteLineIfShown(line)) {
                        clearProvisional();
                        appendMdLine(line);
                    }
                }

                // Upstream held back everything from the last '[' whenever that tail ran
                // past 50 chars, which silently dropped the bracket and mangled perfectly
                // good "[n]" citations that merely sat far from the end. Only a genuinely
                // unterminated marker needs holding (drawProvisional already hides those),
                // and if one never terminates we emit it literally rather than lose text.
                const openIdx = buffer.lastIndexOf('[');
                if (openIdx !== -1 && buffer.indexOf(']', openIdx) === -1
                        && buffer.length - openIdx > 50) {
                    clearProvisional();
                    appendMdLine(buffer);
                    buffer = '';
                    return;
                }

                // Render whatever is still incomplete so the reader sees progress.
                if (buffer.trim()) drawProvisional(buffer);
                else if (buffer === '') clearProvisional();
            };

            const raf = window.requestAnimationFrame || ((cb) => setTimeout(cb, 16));
            let chunkQueue = '';
            let renderQueued = false;
            let streamBuffer = '';

            /* The reasoning machine, hoisted out of processQueue into a named
               function so the drain below can alternate the two machines without
               inlining either body. Both scan one shared buffer and each owns the
               text up to its own marker, so the pair only finishes a buffer when it
               is run alternately until nothing shrinks -- which is what drainStream
               does. Run one of them a fixed number of times in a fixed order instead
               and a span can be left in the buffer to be printed as prose. */
            const consumeReasoningSpans = () => {
                while (true) {
                    const openIdx = streamBuffer.indexOf('<think>');
                    const closeIdx = streamBuffer.indexOf('</think>');
                    
                    if (openIdx === -1 && closeIdx === -1) break;

                    /* Arbitration lives in the research scanner, not here. It would
                       defer when a research marker precedes this machine's earliest
                       one -- but the drain calls the research scanner first on every
                       pass, so by the time this runs those markers are either gone or
                       behind the marker that just made it act. A mirrored rule here was
                       measured unreachable (deleting it left the whole boundary sweep
                       green) and so does not belong in a parsing boundary. If the
                       machines are ever reordered, the rule goes in drainStream, where
                       the ordering actually lives. */

                    if (!isThinking) {
                        if (openIdx !== -1 && (closeIdx === -1 || openIdx < closeIdx)) {
                            const preTag = streamBuffer.substring(0, openIdx);
                            if (preTag) {
                                if (!started) {
                                    const trimmed = preTag.replace(/^[\s.,;:!?]+/, '');
                                    if (trimmed || collectedResponse.trim()) {
                                        if (cursor && !cursor.isConnected) data.appendChild(cursor);
                                        started = true;
                                    }
                                }
                                if (started) {
                                    buffer += preTag;
                                    flushBuffer(false);
                                }
                                collectedResponse += preTag;
                            }
                            isThinking = true;
                            /* One rung on the response's single action pill. The header
                               title is written by pillBegin() as generated content on the
                               pill's summary, so nothing here can put chrome text into
                               "Copy answer"; the rung's own body is where the thought
                               text accumulates. */
                            thoughtItem = pillBegin('think', 'Thinking');
                            thoughtDiv = thoughtItem.querySelector('.sxng-thought-content');

                            streamBuffer = streamBuffer.substring(openIdx + 7);
                        } else {
                            streamBuffer = streamBuffer.replace('</think>', '');
                        }
                    } else {
                        if (closeIdx !== -1 && (openIdx === -1 || closeIdx < openIdx)) {
                            const thoughtText = streamBuffer.substring(0, closeIdx);
                            if (thoughtDiv) {
                                thoughtDiv.textContent += thoughtText;
                                /* Close the rung, not a card: the pill stays until the
                                   stream ends, and its title takes this rung's past-tense
                                   label as the most recent action. */
                                pillEnd(thoughtItem, 'Thoughts');
                            }
                            isThinking = false;
                            streamBuffer = streamBuffer.substring(closeIdx + 8);
                        } else {
                            streamBuffer = streamBuffer.replace('<think>', '');
                        }
                    }
                }
            };

            /* Length of the trailing run that could still grow into a reasoning
               marker. A network read ends wherever the kernel likes, so a marker can
               arrive in pieces, and half a token is not prose. Derived from the same
               pattern the hold below uses, so the two cannot disagree about what a
               held token looks like. */
            function thPartialTail(s) {
                if (!s) return 0;
                const m = s.match(/<\/?(?:t(?:h(?:i(?:n(?:k)?)?)?)?)?$/);
                return m ? m[0].length : 0;
            }

            /* Drain the buffer by running both machines until it stops shrinking.
               Neither can finish a buffer alone -- each defers to the other whenever
               the other's earliest marker comes first, and returning on that rule
               leaves its own work still queued. Running them to a fixed point is the
               only way a buffer is ever actually finished.

               Every pass that acts removes a whole marker, so the loop terminates on
               its own; the cap is a hang guard, not a limit on how much a stream may
               carry, and this runs inside the page's own frame callback. */
            const drainStream = () => {
                for (let sxngPass = 0; sxngPass < 200; sxngPass++) {
                    const sxngBefore = streamBuffer.length;
                    consumeResearchSpans();
                    consumeReasoningSpans();
                    if (streamBuffer.length === sxngBefore) break;
                }
            };

            const processQueue = () => {
                renderQueued = false;
                if (!chunkQueue) return;
                
                streamBuffer += chunkQueue;
                chunkQueue = '';
                
                drainStream();

                /* Hold back only the flush, never the machines. This used to be an
                   early return at the top of the function, which skipped the scanners
                   as well as the write -- so a read that happened to end inside a
                   delimiter left a complete control span sitting in the buffer, and
                   whatever ran next on that buffer decided whether the visitor read it
                   as answer prose. Holding the write is enough on its own. */
                if (streamBuffer.length > 0 && !thPartialTail(streamBuffer)
                        && !rsxPartialTail(streamBuffer) && !isResearching) {
                    /* !isResearching: the residue here is what the scanner held back
                       because it might still grow into the closer. It belongs in
                       neither the answer nor the disclosure body. */
                    if (isThinking && thoughtDiv) {
                        thoughtDiv.textContent += streamBuffer;
                    } else {
                        if (!started) {
                            const trimmed = streamBuffer.replace(/^[\s.,;:!?]+/, '');
                            if (trimmed || collectedResponse.trim()) {
                                if (cursor && !cursor.isConnected) data.appendChild(cursor);
                                started = true;
                            }
                        }
                        if (started) {
                            buffer += streamBuffer;
                            flushBuffer(false);
                        }
                        collectedResponse += streamBuffer; 
                    }
                    streamBuffer = '';
                }

                /* One measurement path for "is anything cut off", shared with the
                   cached render and the end-of-stream reveal. The interactive row lives
                   inside the clipping box, so the answer element alone under-counts. */
                refreshOverflowState();
            };

            while (true) {
                const {done, value} = await reader.read();
                if (done) {
                    if (chunkQueue) processQueue();
                    break;
                }

                clearTimeout(timeoutId);
                timeoutId = setTimeout(() => controller.abort(), 60000);

                const chunk = decoder.decode(value, {stream: true});
                if (!chunk) continue;
                
                chunkQueue += chunk;
                if (!renderQueued) {
                    renderQueued = true;
                    raf(processQueue);
                }
            }
            
            if (streamBuffer.length > 0) {
                /* End of stream. Nothing can arrive to complete a held delimiter now,
                   so a trailing partial comes off rather than being printed, and what
                   is left is routed to the disclosure or the answer.

                   This path used to append the buffer straight to the answer without
                   running either machine, which is how a finished control span --
                   markers, query, chain of thought and source JSON included -- could
                   surface as answer prose. The machines themselves are not run here:
                   processQueue is the only writer to this buffer and it drains on
                   every frame, so by this point the only thing that can remain is the
                   trailing run it deliberately held back. A drain call and a "drop any
                   marker left" scrub both lived here, and both were deleted after
                   mutation showed them unreachable -- deleting either left the whole
                   suite, boundary sweep included, green. Dead code at a parsing
                   boundary reads as coverage and earns none. See build/sws_js_apply.

                   Stripped to a fixed point, because removing one trailing partial can
                   expose a shorter one: "ab[[sxng[[sx" ends in a held run, and dropping
                   it leaves "ab[[sxng", which is a held run of its own. A single pass
                   would print the remainder. The cap is a formality -- every pass that
                   acts shortens the string. */
                for (let sxngStrip = 0; sxngStrip < 32; sxngStrip++) {
                    const sxngHold = Math.max(thPartialTail(streamBuffer),
                                              rsxPartialTail(streamBuffer));
                    if (!sxngHold) break;
                    streamBuffer = streamBuffer.substring(0, streamBuffer.length - sxngHold);
                }
                if (streamBuffer.length > 0) {
                    if (isThinking && thoughtDiv) {
                        thoughtDiv.textContent += streamBuffer;
                    } else {
                        buffer += streamBuffer;
                        collectedResponse += streamBuffer;
                    }
                    /* Cleared because it has been written. A frame callback can still
                       be queued when the stream ends, and processQueue would otherwise
                       run over text the answer already holds. */
                    streamBuffer = '';
                }
            }
            
            flushBuffer(true);

            /* Close a reasoning disclosure: drop the live state and stamp the elapsed
               time. The duration is rendered through summary::after { content:
               attr(data-thought-duration) } rather than a text node, so "Copy answer"
               cannot paste "Thoughts, 4s" ahead of the model's text.

               Idempotent, and safe on a null/foreign argument, because two separate
               code paths (the closer tag, and the stream-end sweep) both call it and
               neither can know whether the other already ran.

               The live class is removed BEFORE the attribute is read back, so a
               re-entrant call can never double-stamp a duration. */
            /* endReasoning was the per-card version of what pillFinish/pillEnd do
               per-rung. It went with the one-pill-per-response change; the sweep
               that used to call it now calls pillFinish, which closes every rung
               left live and then writes the header title. */

            if (cursor) cursor.remove();

            // Markdown nodes are block elements holding child markup, so trimming has to
            // reach the final text node -- assigning .textContent here would wipe links
            // and emphasis out of the last block.
            const trimEndOf = (node) => {
                let t = node;
                while (t && t.lastChild) t = t.lastChild;
                if (t && t.nodeType === 3) t.nodeValue = t.nodeValue.replace(/\s+$/, '');
            };
            for (let k = mdNodes.length - 1; k >= 0; k--) {
                const node = mdNodes[k];
                if (!node.textContent || !node.textContent.trim()) { node.remove(); continue; }
                trimEndOf(node);
                break;
            }

            if (!started && !collectedResponse.trim()) {
                const cursor = data.querySelector('.sxng-cursor');
                if (cursor) cursor.remove();
                
                const errSpan = document.createElement('span');
                if (thoughtDiv && thoughtDiv.textContent.trim().length > 0) {
                    errSpan.style.color = '#ebcb8b';
                    errSpan.textContent = 'Model provided reasoning but stopped before the final answer. Try adjusting token limits.';
                } else {
                    errSpan.style.color = '#bf616a';
                    errSpan.textContent = 'No response received. Check API configuration and server logs.';
                }
                data.appendChild(errSpan);
                return;
            }

            /* Idempotent, and ordered before the row reveal for the reason above. */
            pillFinish();

            __INTERACTIVE_JS_COMPLETE__

            if (collectedResponse) {
                conversation.turns.push({role: 'assistant', content: collectedResponse.trim(), ts: Date.now()});
            }

            updateShowMore();

        } catch (e) {
            if (pageIsUnloading || !box || !box.isConnected || !data || !data.isConnected) {
                return;
            }
            console.error('[Super AI Overview] Fatal stream exception:', e);
            const errSpan = document.createElement('span');
            errSpan.style.cssText = 'color: #bf616a; font-weight: bold; display: block; margin-top: 0.5rem;';
            
            if (e.name === 'AbortError') {
                errSpan.textContent = "⚠️ Connection to AI provider timed out.";
            } else {
                errSpan.textContent = "⚠️ AI Widget encountered a fatal error. Check browser console.";
            }
            
            if (data) {
                const cursor = data.querySelector('.sxng-cursor');
                if (cursor) cursor.remove();
                data.appendChild(errSpan);
            }
        } finally {
            isStreaming = false;
            if (data && data.classList) data.classList.remove('sxng-busy');
            /* Safety net for the action pill. Three paths leave startStream: the normal
               one, the "no response" early return, and the catch. The closer tokens close
               their own rungs with accurate durations; this guarantees that whatever path
               the stream took, the pill is closed out -- no rung left pulsing, the title
               written even if the stream died mid-action, and a pill that never gained a
               rung removed rather than left as an empty card. Idempotent, so it is a
               no-op after the end-of-stream call. */
            pillFinish();
            if (typeof restoreNativeAnswers === 'function') restoreNativeAnswers();
        }
    }

    // Serve from the server-side store when it already holds this answer; fall
    // through to a live generation on a miss or a cache failure.
    let served_from_cache = false;
    if (is_interactive && typeof fetchCachedAnswer === 'function' && typeof renderCached === 'function') {
        try {
            const entry = await fetchCachedAnswer();
            served_from_cache = !!(entry && renderCached(entry));
        } catch (e) {
            served_from_cache = false;
        }
    }
    if (!served_from_cache) {
        startStream();
    }
})();
"""

# ---------------------------------------------------------------------------
# Server-side answer cache
#
# Answers are stored server-side rather than handed to the browser to be
# re-embedded in the URL fragment as base64.  A fragment cannot carry more than a
# couple of kilobytes, leaks the answer into browser history, logs and Referer
# headers, and dies with the tab.  One row per (query, language), read back on
# page load, so a repeat search costs a sqlite lookup instead of a GPU generation.
#
# Scope is deliberately narrow.  Only the *initial* answer is ever written --
# follow-ups and "Continue" are excluded by the caller -- and "Regenerate" is
# just another initial response, so INSERT OR REPLACE makes the required
# overwrite fall out for free instead of needing a bespoke invalidation path.
#
# Only the answer *text* is stored, never the citation URL list.  The store is
# shared between users and the endpoints accept a caller-supplied query, so
# persisting caller-supplied URLs would let anyone holding a valid token poison
# what "[3]" links to for everybody else for the life of the entry.  A cache hit
# therefore supplies the prose while the reading user's own search supplies the
# sources: the citation numbers are the ones the answer was generated against,
# only their targets come from the current, server-derived result set.
#
# Every entry point is best-effort by contract: a cache failure must degrade to
# "no cached answer" and never break a search, so both get() and put() swallow
# exceptions and report through the return value.
# ---------------------------------------------------------------------------


class AnswerCache:
    """SQLite-backed store of generated answers, shared across threads and workers.

    Why it is shaped this way:

    * One connection per operation.  The store sees a handful of writes a day
      and roughly one read per page load, so a pooled long-lived connection
      buys nothing and would fight granian's blocking threads (sqlite refuses to
      share a connection across threads by default).
    * WAL keeps readers from queueing behind the occasional writer.  This lives
      on the SearXNG data path (local storage), which is what WAL requires --
      it is explicitly unsafe on NFS, so keep LLM_CACHE_DIR on local disk.
    * busy_timeout covers write/write races between threads and between worker
      processes, and ``CREATE TABLE IF NOT EXISTS`` is idempotent, so several
      processes racing to initialise the schema is harmless rather than a
      corrupt-half-table window.
    * Expiry is enforced in the read query, not only by the sweeper, so a row
      can never be served past its TTL even if eviction has not run yet.
    """

    _SCHEMA = """
        CREATE TABLE IF NOT EXISTS super_ai_overview (
            key          TEXT PRIMARY KEY,
            answer       TEXT    NOT NULL,
            created_at   REAL    NOT NULL,
            accessed_at  REAL    NOT NULL DEFAULT 0,
            hits         INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS ix_super_ai_overview_created ON super_ai_overview (created_at);
        CREATE INDEX IF NOT EXISTS ix_super_ai_overview_recent
            ON super_ai_overview ((COALESCE(NULLIF(accessed_at, 0), created_at)));
    """

    def __init__(self, path: str, ttl_sec: float, max_rows: int, enabled: bool = True):
        self.path = path
        self.ttl_sec = ttl_sec
        self.max_rows = max_rows
        self.enabled = enabled
        self._ready = False
        self._local = threading.local()

    # -- plumbing ---------------------------------------------------------

    def _connect(self):
        """One connection per calling thread, opened lazily and reused.

        A connection is cheap to make against a local file but sqlite will not
        let a connection started in one thread be used in another, and granian
        hands requests to a pool of blocking threads.  Thread-local storage gets
        one connection per thread with no locking and no per-request open cost.
        """
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(self.path, timeout=2.0, check_same_thread=False)
            con.row_factory = sqlite3.Row
            try:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.Error:
                # A filesystem that will not take WAL still works with the
                # default rollback journal; contention here is negligible.
                pass
            self._local.con = con
        return con

    def _ensure_schema(self):
        if self._ready:
            return
        con = self._connect()
        con.executescript(self._SCHEMA)
        con.commit()
        self._ready = True

    # -- api ------------------------------------------------------------

    def get(self, query: str, lang: str) -> typing.Optional[dict]:
        """Return the cached entry for this query/language, or None.

        Takes no reasoning preference, and that removal is the whole point of an
        earlier design being reverted.  What the store holds is answer *prose*:
        every writer strips the chain of thought before it can land here (see
        ``put``), so one row is the same text whoever generated it.  The previous
        gate refused to read that row for a visitor who had asked the model to
        think, which bought nothing -- the withheld row was already free of
        reasoning -- while costing that visitor a fresh GPU generation on every
        repeat of every question, forever.  A thinking visitor served a stored
        answer sees the prose without a thought disclosure; that is the trade, and
        it beats an ungoverned wait that no visitor asked for.

        Returns None on miss, on expiry, and on any storage failure -- the
        caller treats all three identically and just generates.
        """
        if not self.enabled:
            return None
        key = cache_key(query, lang)
        if not key:
            return None
        now = time.time()
        try:
            self._ensure_schema()
            con = self._connect()
            cur = con.execute(
                "SELECT answer, created_at FROM super_ai_overview "
                "WHERE key = ? AND created_at > ?",
                (key, now - self.ttl_sec),
            )
            row = cur.fetchone()
            if row is None:
                return None
            # Touch the row so the capacity sweeper keeps answers people are
            # actually reading and drops the ones nobody asked for again.
            con.execute(
                "UPDATE super_ai_overview SET accessed_at = ?, hits = hits + 1 WHERE key = ?",
                (now, key),
            )
            con.commit()
            return {
                "answer": row["answer"],
                "created_at": float(row["created_at"]),
                "age_sec": max(0.0, now - float(row["created_at"])),
            }
        except Exception as exc:  # noqa: BLE001 - cache must never break search
            logger.warning("%s: answer cache read failed, generating instead: %s", PLUGIN_NAME, exc)
            return None

    def put(self, query: str, lang: str, answer: str,
            finish_reason: typing.Optional[str] = None) -> bool:
        """Store (or overwrite) the initial answer.  Returns True when stored.

        Refuses anything that is not a real answer: empty text, an upstream
        error notice, or a response the provider cut short.  Caching any of
        those would pin a broken answer to the query for the whole TTL and
        hide the fact that it was ever broken.  `finish_reason` is the
        provider's own verdict on how the stream ended, gathered from the
        chunks as they arrived.

        Takes no reasoning preference either, mirroring get().  What arrives here
        has already been through :func:`strip_reasoning_spans`, so a thinking run
        and a plain run of the same question produce the same row; there is
        nothing for a per-preference veto to protect.  What must never be stored
        is a chain of thought, and that is enforced by content rather than by
        caller intent: anything still wearing reasoning markers is refused
        outright, which is a strictly stronger gate because it cannot be talked
        past by a cookie.  Text reaching this method with markers intact got past
        a bug at the writer, which is exactly when a redundant gate earns its keep.

        Stored columns: answer text plus timestamps only -- see the module
        header for why the citation URL list is deliberately not persisted.
        """
        if not self.enabled:
            return False
        if not is_storable(answer, finish_reason):
            return False
        if not reasoning_is_storable(answer):
            return False
        # Stored trimmed, for the reason the doors no longer take a preference: a
        # row is meant to be the one text any visitor gets for this question, and
        # the emitter yields the reasoning markers padded with newlines. Stripping
        # them leaves that padding behind, so a thinking-generated row would have
        # differed from a plain one by leading blank lines -- the same answer with
        # two spellings. The markdown renderer skips blank lines either way, so
        # this is about the invariant rather than about what anyone can see.
        answer = answer.strip()
        key = cache_key(query, lang)
        if not key:
            return False
        now = time.time()
        try:
            self._ensure_schema()
            con = self._connect()
            con.execute(
                "INSERT OR REPLACE INTO super_ai_overview "
                "(key, answer, created_at, accessed_at, hits) "
                "VALUES (?, ?, ?, 0, 0)",
                (key, answer, now),
            )
            self._sweep(con, now)
            con.commit()
            return True
        except Exception as exc:  # noqa: BLE001 - cache must never break search
            logger.warning("%s: answer cache write failed, answer still delivered: %s", PLUGIN_NAME, exc)
            return False

    def invalidate(self, query: str, lang: str) -> int:
        """Drop one entry. Used by regeneration for an explicit fresh start.

        No reasoning argument: the store holds one prose row per question whoever
        generated it, so there is exactly one row to drop.
        """
        if not self.enabled:
            return 0
        key = cache_key(query, lang)
        if not key:
            return 0
        try:
            self._ensure_schema()
            con = self._connect()
            n = con.execute("DELETE FROM super_ai_overview WHERE key = ?", (key,)).rowcount
            con.commit()
            return n
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s: answer cache invalidate failed: %s", PLUGIN_NAME, exc)
            return 0

    # -- eviction -------------------------------------------------------

    def _sweep(self, con, now: float) -> None:
        """Drop stale rows, then trim to the row cap, newest-first.

        Age is the requirement (default three days); the cap is a belt-and-
        braces guard so an unattended instance cannot grow the file forever.
        Trimming ranks by last activity rather than insertion so a frequently
        re-read answer outranks one generated long ago and never looked at.
        """
        expired = con.execute(
            "DELETE FROM super_ai_overview WHERE created_at <= ?", (now - self.ttl_sec,)
        ).rowcount
        trimmed = 0
        if self.max_rows > 0:
            trimmed = con.execute(
                "DELETE FROM super_ai_overview WHERE key NOT IN ("
                "  SELECT key FROM super_ai_overview "
                "  ORDER BY COALESCE(NULLIF(accessed_at, 0), created_at) DESC LIMIT ?"
                ")",
                (self.max_rows,),
            ).rowcount
        if expired or trimmed:
            logger.info(
                "%s: answer cache sweep dropped %d expired, %d over capacity (%d rows kept)",
                PLUGIN_NAME, expired, trimmed,
                con.execute("SELECT COUNT(*) FROM super_ai_overview").fetchone()[0],
            )

    def stats(self) -> dict:
        try:
            self._ensure_schema()
            con = self._connect()
            now = time.time()
            row = con.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(hits), 0) AS h, "
                "MIN(created_at) AS oldest, MAX(created_at) AS newest, "
                "SUM(CASE WHEN created_at <= ? THEN 1 ELSE 0 END) AS stale "
                "FROM super_ai_overview",
                (now - self.ttl_sec,),
            ).fetchone()
            return {
                "enabled": self.enabled,
                "path": self.path,
                "ttl_sec": self.ttl_sec,
                "max_rows": self.max_rows,
                "rows": row["n"] or 0,
                "hits": row["h"] or 0,
                "stale": row["stale"] or 0,
                "oldest": row["oldest"],
                "newest": row["newest"],
            }
        except Exception as exc:  # noqa: BLE001
            return {"enabled": self.enabled, "error": str(exc)}


def cache_key(query: str, lang: str) -> str:
    """Stable key for a query/language pair.

    Case and whitespace are folded away because they do not change what the model
    produces -- "Apple Pie", "apple  pie" and "APPLE PIE\r\n" are the same
    question and should not each burn a generation.  Nothing else is normalised:
    doing more (stemming, punctuation) risks answering a different question.

    Deliberately has no notion of the thinking toggle.  Every writer strips the
    chain of thought before it can be stored, so a row is answer prose and means
    the same thing to every visitor: one row per question is the honest shape, and
    keying by the reader's reasoning preference would only fragment the store into
    rows that differ by who happened to ask first.
    """
    if not isinstance(query, str):
        return ""
    folded = " ".join(query.split()).strip()
    if not folded:
        return ""
    lang_part = (lang or "all").strip().lower()
    digest = hashlib.sha256(f"{folded.casefold()}\x00{lang_part}".encode("utf-8")).hexdigest()
    return f"super_ai_overview:v1:{digest}"


# Provider finish reasons meaning "this answer was cut short or suppressed".
# A set so a new provider's spelling is a one-line addition here rather than a
# change to the caching logic.
TRUNCATED_FINISH_REASONS = frozenset({
    "length", "max_tokens", "content_filter", "safety", "recitation",
})


def is_storable(answer: typing.Any, finish_reason: typing.Optional[str] = None) -> bool:
    """True only for text worth caching for days.

    An empty answer, or one carrying the plugin's own upstream-error notice, is a
    transient failure.  Storing it would answer the query with an error until it
    expires, which is much worse than asking again.

    A finish reason saying the model was cut off also disqualifies the text: a
    half answer cached for three days looks authoritative and never gets
    regenerated.  A *missing* reason is accepted -- plenty of providers never
    send one -- because refusing to cache on silence would quietly disable the
    cache altogether.
    """
    if not isinstance(answer, str):
        return False
    text = answer.strip()
    if len(text) < 2:
        return False
    if ERROR_MARKER in text:
        return False
    if finish_reason and finish_reason.strip().lower() in TRUNCATED_FINISH_REASONS:
        return False
    return True

# The thinking model (2026-10-05).
#
# There is ONE knob: LLM_THINKING_EFFORT. An earlier build had a second one,
# LLM_SHOW_REASONING, which conflated "ask the model to think" with "draw the
# thinking", and a short-lived LLM_SHOW_THINKING_CONTENT that only hid the text.
# Two valves for one behaviour let a request be told to think and forbidden from
# showing it in the same breath; effort=none does the disabling, and with nothing
# emitted there is no second decision left to make.
#
# Why disabling stays the default: reasoning tokens are billed out of the SAME
# LLM_MAX_RESPONSE_TOKENS budget as the answer, so enabling thinking measurably
# shrank answers (3.2-3.8k chars down to 0.4-2.2k in A/B against the live router)
# and a truncated answer ends finish_reason=length, which the cache refuses to
# store. The deployment therefore keeps
#   LLM_EXTRA_BODY={"chat_template_kwargs":{"enable_thinking":false},
#                   "reasoning_effort":"none"}
# and effort "unset" leaves that alone. A visitor picking low/medium/high strips
# these keys per request, which makes the reasoning region reachable without
# anyone hand-editing a JSON blob and accidentally dropping an unrelated key.

#: The five values the effort control accepts, in the order the dropdown lists
#: them. One list at module scope so the parse, the dropdown, the cache gate and
#: the tests all read the same values -- the class of bug where a UI offers an
#: option the server silently rejects, or accepts one the UI never shows.
#:
#:   none   -- explicitly stop the model thinking, by applying the suppression
#:             keys below. This is now the only way to disable thinking.
#:   unset  -- add nothing. The operator's LLM_EXTRA_BODY decides, which is also
#:             how a route with no notion of effort is left alone. The default.
#:   low/medium/high -- forward to the upstream under its documented key names.
#:
#: "unset" is a real value rather than an absence: with a dropdown, "the operator
#: configured nothing" and "the visitor cleared the choice" have to be
#: distinguishable, or the control cannot show its own current state.
THINKING_EFFORTS = ('none', 'unset', 'low', 'medium', 'high')
THINKING_EFFORT_DEFAULT = 'unset'

#: Which keys count as "the upstream has been told not to think". Two functions
#: must agree on exactly this set, so it is named once: reasoning_request_body()
#: removes them on the way out, and nothing else is allowed to guess at it.
REASONING_SUPPRESSION_KEYS = ("reasoning_effort",)
REASONING_SUPPRESSION_NESTED = ("enable_thinking",)


def _detached_body(body):
    """Return ``body`` with its one nested mapping copied too.

    A shallow ``dict(extra_body)`` is not enough here. ``chat_template_kwargs``
    would still alias the plugin-wide ``self.extra_body``, and the result is fed
    straight into the request body that the tool loop then writes into -- so a
    single ``body["chat_template_kwargs"][...]=`` on one request would change the
    payload of every later request, whatever those visitors asked for.

    Only that key needs its own copy: it is the only nested mapping the plugin
    itself ever reads or writes. Everything else is passed to ``json.dumps`` and
    never touched, so copying it would be ceremony.
    """
    tpl = body.get('chat_template_kwargs')
    if isinstance(tpl, dict):
        body = dict(body)
        body['chat_template_kwargs'] = dict(tpl)
    return body


def reasoning_request_body(extra_body, effort):
    """Return the extra_body to send upstream for one request.

    ``effort`` is one of THINKING_EFFORTS and drives the thinking knobs:

      * ``unset``  -> the operator's body, unchanged. Nothing is added and
        nothing is removed, so a route with no concept of effort is left exactly
        as configured. This is the default.
      * ``none``   -> suppression applied: ``reasoning_effort='none'`` and
        ``chat_template_kwargs.enable_thinking=False``. This is now the only way
        to turn thinking off.
      * ``low``/``medium``/``high`` -> suppression removed and the effort
        forwarded under both spellings the ecosystems use, since vLLM-family
        routers read a top-level ``reasoning_effort`` while chat-template routers
        read ``enable_thinking`` inside ``chat_template_kwargs``.

    ``chat_template_kwargs`` is never left empty. Both acting paths write
    ``enable_thinking`` themselves, which matters because some routers re-apply
    their template default when handed an empty object -- so an object reduced to
    ``{}`` must be deleted rather than sent, and one that is sent always carries a
    deliberate value.

    Neither the caller's mapping nor anything reachable from it is mutated or
    returned by reference: this runs per request against the shared plugin
    instance, so a returned alias would let one visitor's edit land on every later
    request regardless of their own setting. See _detached_body.
    """
    if not isinstance(extra_body, dict):
        extra_body = {}

    # Only the five known values are acted on. Anything else -- a value from a
    # future vocabulary, or a caller that skipped resolve_thinking_effort -- is
    # treated as "unset" rather than forwarded: sending reasoning_effort="med" to
    # a strict router is a 400, and a 400 on the answer path is a worse failure
    # than not thinking. Every production caller validates first; this is the
    # belt to that brace, and it is the direction that fails safely.
    if effort not in THINKING_EFFORTS or effort == 'unset':
        return _detached_body(extra_body)

    if effort == 'none':
        # Copy first, then apply suppression without disturbing unrelated keys.
        body = dict(extra_body)
        for key in REASONING_SUPPRESSION_KEYS:
            body[key] = 'none'
        tpl = body.get('chat_template_kwargs')
        if isinstance(tpl, dict):
            merged = {k: v for k, v in tpl.items() if k not in REASONING_SUPPRESSION_NESTED}
            merged['enable_thinking'] = False
            body['chat_template_kwargs'] = merged
        else:
            # A non-dict value here is operator-supplied and none of our business.
            if not isinstance(tpl, str):
                body['chat_template_kwargs'] = {'enable_thinking': False}
        return body

    # An explicit effort: clear any suppression the operator left in place, or
    # the request would ask for thinking and forbid it in the same breath.
    body = {k: v for k, v in extra_body.items() if k not in REASONING_SUPPRESSION_KEYS}
    body['reasoning_effort'] = effort
    tpl = body.get('chat_template_kwargs')
    merged = {}
    if isinstance(tpl, dict):
        merged = {k: v for k, v in tpl.items() if k not in REASONING_SUPPRESSION_NESTED}
    merged['enable_thinking'] = True
    body['chat_template_kwargs'] = merged
    return body

# Per-visitor thinking control (2026-10-04; effort model 2026-10-05).
#
# Why this is hand-rolled: SearXNG gives a plugin exactly four hooks --
# init / pre_search / on_result / post_search -- and PluginInfo carries only
# id, name, description, preference_section, examples and keywords. There is no
# API for a plugin to declare its own preference control, and
# Preferences.parse_form() silently ignores any form key it does not recognise
# (it only special-cases engine_, category_, plugin_ and tokens), so a
# custom <input> in the preferences form would simply be dropped and never
# reach a cookie. The control is therefore rendered by an after_request hook
# (see SXNGPlugin.init) and carried in a cookie the plugin owns.
#
# The effort vocabulary and the request-body builder live in the layer above
# (THINKING_EFFORTS, reasoning_request_body); only the per-request decisions are
# here, so a deployment that never exposes the control still gets a working,
# self-consistent thinking model.

THINKING_COOKIE = 'sxng_ai_thinking'

# The markers the provider generator wraps upstream reasoning in, and the ones
# the cache scrubber removes.  ONE definition, shared by both sides, and it has to
# stay that way: if the generator emits one pair while the scrubber matches
# another, the scrub silently matches nothing, every thinking answer stores its
# chain of thought verbatim, and the next cache hit replays it as answer prose.
# Nothing renders wrongly, so nothing looks broken -- which is why the pairing is
# asserted at build time (th_apply4.mjs) rather than left to review.
# Keep the generator building its literals from these names (see base.py).
#
# Assembled by concatenation for the same reason RESEARCH_OPEN_TOKEN is: these are
# turn-control tokens, and keeping them built from parts keeps the literals out of
# transcripts, logs, and diff noise.
REASONING_OPEN_TOKEN = "<" + "think" + ">"
REASONING_CLOSE_TOKEN = "<" + "/think" + ">"
_REASONING_SPAN_RE = re.compile(
    re.escape(REASONING_OPEN_TOKEN) + r'.*?' + re.escape(REASONING_CLOSE_TOKEN),
    re.DOTALL,
)


def reasoning_is_storable(text):
    """True when ``text`` is safe to hand to the shared answer cache.

    A cached row is replayed to whoever asks the same question next, and the
    page ships no CSP header, so reasoning must never be able to arrive inside
    somebody else's answer prose. The cache calls this as a second gate: the
    writer already strips these spans, and a text that still carries them got
    here through a bug -- which is precisely when a redundant check pays off.

    Deliberately about the markers only. Reasoning text with the markers lost
    cannot be detected by shape without guessing, and guessing would start
    refusing real answers.
    """
    if not isinstance(text, str) or not text:
        return True
    return (REASONING_OPEN_TOKEN not in text) and (REASONING_CLOSE_TOKEN not in text)


def strip_reasoning_spans(text):
    """Remove reasoning spans from a streamed answer before it is cached.

    ``caching()`` collects every chunk the provider generator yields, and that
    generator wraps upstream reasoning in the markers above. Without this the
    whole chain of thought is stored and then replayed as answer text on a cache
    hit, which is both a privacy leak and plainly wrong rendering. The client
    already excludes reasoning from its own conversation history, so this makes
    the server-side store agree with it.

    Three cases, in order:
      1. a complete span is removed wholesale;
      2. an unterminated span drops everything from its opening marker on --
         reasoning that never closed is still reasoning, not answer;
      3. a stray closing marker is dropped.

    A no-op on the overwhelmingly common case (no markers at all), so normal
    answers are unaffected.
    """
    if not text:
        return ''
    if REASONING_OPEN_TOKEN not in text and REASONING_CLOSE_TOKEN not in text:
        return text
    out = _REASONING_SPAN_RE.sub('', text)
    open_at = out.find(REASONING_OPEN_TOKEN)
    if open_at != -1:
        out = out[:open_at]
    return out.replace(REASONING_CLOSE_TOKEN, '')


def resolve_thinking_effort(cookie_value, default):
    """Decide how much this request should ask the model to think.

    Returns one of THINKING_EFFORTS. The cookie is authoritative when it holds a
    recognised value; anything else -- absent, stale, hand-edited, or left behind
    by an older build that stored "on"/"off" -- falls back to ``default``, so a
    visitor can never reach a state the operator did not offer.

    A string, not a bool: "the operator configured nothing" (``unset``) and "the
    visitor asked for no thinking" (``none``) mean different things upstream and
    must survive the round trip apart.
    """
    if cookie_value is not None:
        value = str(cookie_value).strip().lower()
        if value in THINKING_EFFORTS:
            return value
    return default if default in THINKING_EFFORTS else THINKING_EFFORT_DEFAULT


# reasoning_expected() used to live here.  It answered "did this visitor ask the
# model to think", and its only caller handed the answer to AnswerCache.get/put as
# a veto on the shared store.  That veto was the bug: it withheld prose rows that
# contained no reasoning at all, so a visitor who turned the control on lost every
# cache hit, silently and permanently.  The predicate is gone rather than kept for
# later -- a helper whose sole consumer was a defect is an invitation to reattach
# the defect, and build/th_apply4.mjs fails the build if anything reads the effort
# at a cache door again.  Ask the same question inline if it is ever genuinely
# needed: resolve_thinking_effort(...) in ('low', 'medium', 'high').
if typing.TYPE_CHECKING:
    from searx.search import SearchWithPlugins
    from searx.extended_types import SXNG_Request
    from . import PluginCfg

class SXNGPlugin(Plugin):
    id = "super_ai_overview"

    def __init__(self, plg_cfg: "PluginCfg"):
        super().__init__(plg_cfg)
        self.info = PluginInfo(
            id=self.id,
            name=gettext(f"{PLUGIN_NAME} Plugin"),
            description=gettext("Live AI search answers using LLM providers."),
            preference_section="general",
        )
        self._load_config()




    def _load_config(self):
        self.question_mark_required = os.getenv('LLM_QUESTION_MARK_REQUIRED', 'false').lower().strip() in ('true', '1', 'yes', 'on')
        raw_provider = os.getenv('LLM_PROVIDER', '').lower().strip()
        
        raw_url = os.getenv('LLM_URL', '').strip()
        if not raw_provider and raw_url:
            url_lower = raw_url.lower()
            if 'openai.com' in url_lower:
                raw_provider = 'openai'
            elif 'openrouter.ai' in url_lower:
                raw_provider = 'openrouter'
            elif ':11434' in url_lower:
                raw_provider = 'ollama'
            elif 'generativelanguage.googleapis.com' in url_lower:
                raw_provider = 'gemini'
            elif 'openai.azure.com' in url_lower or '.azure.com' in url_lower:
                raw_provider = 'azure'
            elif 'huggingface.co' in url_lower:
                raw_provider = 'huggingface'
            else:
                raw_provider = 'openai'
                logger.info(f"{PLUGIN_NAME}: Using OpenAI-compatible mode for custom URL")
        
        if not raw_provider:
            self.provider = ''
            self.model = ''
            self.is_gemini = False
            self.api_key = ''
            logger.warning(f"{PLUGIN_NAME}: Neither LLM_PROVIDER nor LLM_URL is set; the AI answer box will not activate.")
            return
        
        if raw_provider not in PROVIDER_PRESETS:
            logger.warning(f"{PLUGIN_NAME}: Unknown provider '{raw_provider}', falling back to 'openai'")
        self.provider = raw_provider if raw_provider in PROVIDER_PRESETS else 'openai'
        self.is_gemini = (self.provider == 'gemini')
        preset = PROVIDER_PRESETS[self.provider]

        self.api_key = os.getenv('LLM_KEY', '')
        if not self.api_key and self.provider in ('ollama', 'localai', 'lmstudio'):
            self.api_key = 'none'
        self.api_key = self.api_key.strip()

        self.model = os.getenv('LLM_MODEL', preset['model']).strip()

        # LLM_MAX_RESPONSE_TOKENS caps one generated response -- it becomes
        # the upstream max_tokens field -- and is NOT the model context window.
        # It is the only token valve there is: reasoning is billed out of this same
        # budget, so turning thinking on shrinks the answer. That is why the default
        # is high and why there is no second knob adding headroom back -- one number
        # to reason about, measured effect documented above the reasoning helpers.
        try:
            self.max_tokens = max(1, int(os.getenv('LLM_MAX_RESPONSE_TOKENS', MAX_RESPONSE_TOKENS_DEFAULT)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_MAX_RESPONSE_TOKENS value. Enforcing default ({MAX_RESPONSE_TOKENS_DEFAULT}).")
            self.max_tokens = MAX_RESPONSE_TOKENS_DEFAULT
        self.extra_body = {}
        raw_extra_body = os.getenv('LLM_EXTRA_BODY', EXTRA_BODY_DEFAULT).strip() or EXTRA_BODY_DEFAULT
        if raw_extra_body:
            try:
                parsed = json.loads(raw_extra_body)
                if isinstance(parsed, dict):
                    self.extra_body = parsed
                else:
                    logger.warning(f"{PLUGIN_NAME}: LLM_EXTRA_BODY must be a JSON object. Ignoring.")
            except json.JSONDecodeError as e:
                logger.warning(f"{PLUGIN_NAME}: Invalid JSON in LLM_EXTRA_BODY ({e}). Ignoring.")
        try:
            self.temperature = float(os.getenv('LLM_TEMPERATURE', TEMPERATURE_DEFAULT))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_TEMPERATURE value. Enforcing default ({TEMPERATURE_DEFAULT}).")
            self.temperature = TEMPERATURE_DEFAULT
        # One number, one tier: the first N results go into the prompt in full.
        # A second, titles-only tier would raise the source count with text the
        # model cannot cite anything from, and would make "how much context does
        # this question get?" a sum of two numbers.
        try:
            self.max_results_in_context = max(0, int(os.getenv('LLM_MAX_RESULTS_IN_CONTEXT', MAX_RESULTS_IN_CONTEXT_DEFAULT)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_MAX_RESULTS_IN_CONTEXT value. Enforcing default ({MAX_RESULTS_IN_CONTEXT_DEFAULT}).")
            self.max_results_in_context = MAX_RESULTS_IN_CONTEXT_DEFAULT

        self.allowed_tabs = set(t.strip() for t in os.getenv('LLM_TABS', DEFAULT_TABS).split(','))
        # How much the model may think, for visitors who have not chosen. A
        # string, not a bool: "unset" means do not touch the operator's
        # LLM_EXTRA_BODY at all, which is the safe default for a route with no
        # notion of effort; "none" is now the explicit way to forbid thinking.
        # Rejecting an unknown value loudly matters: a typo like "med" would
        # otherwise silently mean "no thinking" and read as the router ignoring
        # the setting. (Python comments here, not /* */ -- compiled by CPython.)
        _effort_raw = os.getenv('LLM_THINKING_EFFORT', THINKING_EFFORT_DEFAULT).strip().lower()
        if _effort_raw not in THINKING_EFFORTS:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_THINKING_EFFORT value {_effort_raw!r}. Enforcing default ({THINKING_EFFORT_DEFAULT}).")
            _effort_raw = THINKING_EFFORT_DEFAULT
        self.thinking_effort = _effort_raw
        self.collapsed = os.getenv('LLM_COLLAPSED', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        self.hide_native_answers = os.getenv('LLM_HIDE_NATIVE_ANSWERS', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        # Self-directed web search. ON by default: a search answer that can pull
        # its own sources is the point of the plugin, and leaving it off meant the
        # feature existed only where someone remembered to set the variable.
        # The cost is real and bounded elsewhere -- each search is an extra
        # completion plus an engine hit, and engines are rate-limited externally --
        # so LLM_MAX_CONSECUTIVE_TOOL_CALLS and the wall-clock budget below are the
        # containment, not this flag.
        self.self_web_search = os.getenv('LLM_SELF_WEB_SEARCH_TOOL', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        try:
            _calls = int(os.getenv('LLM_MAX_CONSECUTIVE_TOOL_CALLS', WEB_SEARCH_MAX_CALLS_DEFAULT))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_MAX_CONSECUTIVE_TOOL_CALLS value. Enforcing default ({WEB_SEARCH_MAX_CALLS_DEFAULT}).")
            _calls = WEB_SEARCH_MAX_CALLS_DEFAULT
        # Clamped rather than trusted: this number multiplies completions and
        # engine hits inside a single request, and an absurd value is a typo far
        # more often than an intention.
        #
        # It counts SEARCHES EXECUTED, which is what the variable's name promises.
        # Counting rounds instead did not deliver that: a model may answer one
        # round with four parallel calls, so a setting of 2 permitted 4 searches --
        # observed live. Rounds get their own ceiling underneath this one
        # (WEB_SEARCH_MAX_ROUNDS_CAP) because calls alone cannot bound the loop: a
        # model that keeps returning already-searched queries executes nothing and
        # so never exhausts a call budget.
        self.max_search_calls = max(1, min(WEB_SEARCH_MAX_CALLS_CAP, _calls))
        
        preset_url = preset['url']
        if preset_url and '{model}' in preset_url:
            preset_url = preset_url.format(model=self.model)
        
        raw_url = os.getenv('LLM_URL', '').strip() or preset_url
        if not raw_url.startswith(('http://', 'https://')):
            logger.warning(f"{PLUGIN_NAME}: LLM_URL has no scheme; assuming https://. "
                           "Local providers usually need an explicit http:// prefix.")
            raw_url = f"https://{raw_url}"
        self.endpoint_url = raw_url
        
        server_secret = settings.get('server', {}).get('secret_key', '')
        if not server_secret or server_secret == 'ultrasecretkey':
            logger.warning(f"{PLUGIN_NAME}: SearXNG server.secret_key is unset or default ('ultrasecretkey'); tokens are insecure!")
        self.secret = hashlib.sha256(f"super_ai_overview_{server_secret}".encode()).hexdigest()
        
        # Server-side answer cache.  Enabled unless explicitly turned off: the
        # point of running a local model is to not generate the same answer
        # twice, so the default favours caching.
        cache_enabled = os.getenv('LLM_CACHE_ENABLED', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        try:
            ttl_days = float(os.getenv('LLM_CACHE_TTL_DAYS', str(CACHE_TTL_DAYS_DEFAULT)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: bad LLM_CACHE_TTL_DAYS, using {CACHE_TTL_DAYS_DEFAULT}")
            ttl_days = CACHE_TTL_DAYS_DEFAULT
        try:
            max_rows = int(os.getenv('LLM_CACHE_MAX', str(CACHE_MAX_ROWS_DEFAULT)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: bad LLM_CACHE_MAX, using {CACHE_MAX_ROWS_DEFAULT}")
            max_rows = CACHE_MAX_ROWS_DEFAULT
        if ttl_days <= 0:
            ttl_days = CACHE_TTL_DAYS_DEFAULT
        # Resolve the store directory the way SearXNG resolves its own scratch
        # space: explicit override first, then the container's data path.  The
        # settings dict does not carry data_path in this build, so
        # __SEARXNG_DATA_PATH -- which the image sets to the writable volume --
        # is the value that actually lands somewhere persistent, with the
        # literal kept as a last resort for a bare-metal install.
        cache_dir = (os.getenv('LLM_CACHE_DIR', '').strip()
                    or settings.get('general', {}).get('data_path')
                    or os.getenv('__SEARXNG_DATA_PATH', '').strip()
                    or '/var/cache/searxng')
        cache_dir = os.path.join(cache_dir, 'super_ai_overview')
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except OSError as exc:
            logger.warning(f"{PLUGIN_NAME}: answer cache dir {cache_dir!r} unusable, caching disabled: {exc}")
            cache_enabled = False
        self.cache = AnswerCache(
            os.path.join(cache_dir, 'answers.sqlite3'),
            ttl_sec=ttl_days * 86400.0,
            max_rows=max_rows,
            enabled=cache_enabled,
        )
        if cache_enabled:
            logger.info(f"{PLUGIN_NAME}: answer cache on {self.cache.path} (ttl={ttl_days}d, max_rows={max_rows})")
        else:
            logger.info(f"{PLUGIN_NAME}: answer cache disabled")

        if not self.api_key:
            logger.warning(f"{PLUGIN_NAME}: LLM_KEY is not set; the AI answer box will not activate.")
        logger.info(
            f"{PLUGIN_NAME}: provider={self.provider} model={self.model} endpoint={self.endpoint_url} "
            f"max_response_tokens={self.max_tokens} thinking_effort={self.thinking_effort}"
        )

    def _parse_aux_results(self, raw_results, raw_infoboxes, raw_answers):
        results = []
        limit = self.max_results_in_context
        for r in raw_results[:limit]:
            # MainResult (attribute access) and LegacyResult (dict access)
            if hasattr(r, 'title'):
                results.append({
                    'title': getattr(r, 'title', ''),
                    'content': getattr(r, 'content', ''),
                    'url': getattr(r, 'url', ''),
                    'publishedDate': getattr(r, 'publishedDate', '')
                })
            else:
                # Legacy dictionary-style access
                results.append({
                    'title': r.get('title', ''),
                    'content': r.get('content', ''),
                    'url': r.get('url', ''),
                    'publishedDate': r.get('publishedDate', '')
                })

        # SearXNG already merges infoboxes by ID, use first
        infoboxes = []
        for ib in raw_infoboxes[:1]:
            infoboxes.append({
                'name': ib.get('infobox', '') or ib.get('title', ''),
                'content': str(ib.get('content') or '')[:2000],
                'attributes': ib.get('attributes', [])
            })
            
        answers = []
        for a in list(raw_answers)[:2]:
            ans_text = ""
            if hasattr(a, 'answer') and isinstance(getattr(a, 'answer', None), str):
                ans_text = a.answer
            elif isinstance(a, dict) and a.get('answer'):
                ans_text = str(a['answer'])
            if ans_text and 'id="sxng-stream-box"' not in ans_text and not ans_text.strip().startswith('<'):
                answers.append(ans_text)
                   
        return results, infoboxes, answers



    # ---- preferences-page control ------------------------------------------
    #
    # Rendered into SearXNG's own /preferences page rather than registered as a
    # preference, because the plugin API offers no way to do the latter (see the
    # note above the helpers). Anchored on the Super AI Overview plugin's own fieldset,
    # which SearXNG already renders for the on/off row, so this sits directly
    # beneath it and reads as one group.
    #
    # Deliberately defensive: if a future SearXNG changes that markup, the
    # anchor simply is not found and the page is returned untouched -- the
    # feature disappears instead of corrupting the settings page.
    #
    # Markup follows SearXNG's own select rows (see the language and safesearch
    # rows it renders): legend carries id="pref_*", the select points at it with
    # aria-labelledby and at the description with aria-describedby, the option
    # carries selected="selected", and no class is needed because the theme styles
    # select inside .value directly. It is a select because thinking has five
    # states, not two; anything boolean-shaped would have to encode a lie.

    #: Unique to the plugin row SearXNG builds from PluginInfo.
    _PREF_ANCHOR = b'id="plugin_labelledbysuper_ai_overview"'
    _PREF_ROW_END = b'</fieldset>'

    #: Display names for the dropdown, keyed by the values the server accepts.
    #: The option LIST is generated from THINKING_EFFORTS, so this dict can only
    #: ever change the wording: a missing label falls back to the raw value rather
    #: than silently dropping a choice the server supports.
    _THINKING_EFFORT_LABELS = {
        'none': 'Off',
        'unset': 'Server default',
        'low': 'Low',
        'medium': 'Medium',
        'high': 'High',
    }

    #: One %s per interpolation, and every interpolated value is a module
    #: constant. Nothing from the request, the cookie, or the model reaches this
    #: string, so the injection point is not an XSS surface even though this page
    #: ships without a CSP header: the option list is built from THINKING_EFFORTS
    #: and the labels above, and resolve_thinking_effort guarantees the selected
    #: value is one of those five even from a hand-edited cookie.
    _PREF_ROW_TEMPLATE = (
        '<fieldset><legend id="pref_sxng_super_ai_overview_thinking">AI thinking</legend>'
        '<div class="value"><select id="sxng-super-ai-overview-thinking"'
        ' aria-labelledby="pref_sxng_super_ai_overview_thinking"'
        ' aria-describedby="desc_sxng_ai_thinking">%s</select></div>'
        '<div class="description" id="desc_sxng_ai_thinking">'
        "How much the model may reason before answering. When it does, the answer"
        ' shows a collapsible thought disclosure. The chain of thought stays out'
        ' of stored answers, so it cannot be replayed to someone who did not ask'
        ' for one; the answer text itself is shared, so a question somebody has'
        ' already asked comes back quickly at any setting here.</div></fieldset>'
        '<script>(function(){'
        'var s=document.getElementById("sxng-super-ai-overview-thinking");'
        'if(!s){return;}'
        's.addEventListener("change",function(){'
        'document.cookie="%s="+encodeURIComponent(s.value)+";path=/;max-age=31536000;SameSite=Lax";'
        '});'
        '})();</script>'
    )

    def _thinking_options_html(self, effort):
        """The <option> elements, in THINKING_EFFORTS order, with ``effort`` selected.

        Generated from the server's own tuple so the control cannot offer a value
        the parse rejects, or omit one it accepts -- the failure mode where a UI
        and a validator each keep their own list and drift apart.
        """
        out = []
        for value in THINKING_EFFORTS:
            label = self._THINKING_EFFORT_LABELS.get(value, value)
            # `selected` is the literal attribute or the empty string; both sides
            # of the comparison come from module constants.
            chosen = ' selected="selected"' if value == effort else ''
            out.append('<option value="%s"%s>%s</option>' % (value, chosen, label))
        return ''.join(out)

    def _thinking_preference_html(self, effort):
        """Build the dropdown row. ``effort`` is a value from THINKING_EFFORTS,
        never request data, so the only renderings possible are the five options
        with exactly one marked selected."""
        return self._PREF_ROW_TEMPLATE % (
            self._thinking_options_html(effort),
            THINKING_COOKIE,
        )

    def _inject_thinking_preference(self, response):
        """after_request hook: add the control to /preferences only.

        Guards run cheapest-first so normal searches pay nothing: a path test,
        then a status/mimetype test, then the body search.
        """
        try:
            if request.path != '/preferences':
                return response
            if response.status_code != 200 or response.is_streamed:
                return response
            if not response.mimetype.startswith('text/html'):
                return response
            body = response.get_data()
            anchor_at = body.find(self._PREF_ANCHOR)
            if anchor_at == -1:
                return response
            row_end = body.find(self._PREF_ROW_END, anchor_at)
            if row_end == -1:
                return response
            insert_at = row_end + len(self._PREF_ROW_END)

            # Show the EFFECTIVE choice: the cookie when it holds a known value,
            # otherwise the deployment default. Reading the cookie straight back
            # would let a stale value from an older build render a control with
            # nothing selected.
            effort = resolve_thinking_effort(
                request.cookies.get(THINKING_COOKIE), self.thinking_effort)
            row = self._thinking_preference_html(effort).encode('utf-8')

            # Already injected (e.g. an error page re-entering the hook): leave
            # it alone rather than stacking a second control.
            if row in body:
                return response

            # Content-Encoding would make the decoded body wrong to replace.
            response.headers.pop('Content-Length', None)
            for header in ('Content-Encoding', 'ETag', 'Last-Modified'):
                response.headers.pop(header, None)
            response.set_data(body[:insert_at] + row + body[insert_at:])
        except Exception as exc:  # noqa: BLE001 - never break the settings page
            self.log.debug('%s: could not add the thinking control: %s', PLUGIN_NAME, exc)
        return response
    def init(self, app):
        if not self.provider:
            return

        # SearXNG has no plugin API for custom preference controls, so the
        # thinking toggle is injected into the rendered /preferences page.
        app.after_request(self._inject_thinking_preference)

        @app.route('/super-ai-overview/cached-answer', methods=['GET'])
        def super_ai_overview_cached_answer():
            """Hand back a previously generated answer, or 404.

            Read-only counterpart to /super-ai-overview/stream: the page asks here first so a
            repeated search costs a sqlite lookup instead of a model call.  A
            404 is the ordinary miss -- the client treats it as "generate" and
            the user notices nothing beyond the wait they would have waited.

            Guarded by the same HMAC token as every other endpoint.  That
            token gates casual API use rather than authenticating anyone, so
            the response is held to what that implies: answer text only, never
            per-user data, because a valid token is shared by every visitor.
            """
            token = request.args.get('tk', '')
            try:
                ts, sig = token.rsplit('.', 1)
                expected = hmac.new(self.secret.encode('utf-8'), ts.encode('utf-8'), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or (time.time() - float(ts)) > TOKEN_EXPIRY_SEC:
                    abort(403)
            except (ValueError, KeyError, AttributeError):
                abort(403)

            q = (request.args.get('q') or '').strip()
            lang = request.args.get('lang', 'all')
            if not q:
                abort(404)

            entry = self.cache.get(q, lang)
            if not entry:
                abort(404)

            resp = jsonify({
                'answer': entry['answer'],
                'created_at': entry['created_at'],
                'age_sec': round(entry['age_sec'], 1),
            })
            # Private and non-storable: the answer is per-instance, not per
            # user, so a shared server cache is fine, but a browser cache must
            # not become the thing that decides whether regeneration is
            # reachable.
            resp.headers['Cache-Control'] = 'private, no-store'
            resp.headers['X-Super-AI-Overview-Cache'] = 'hit'
            return resp

        @app.route('/super-ai-overview/auxiliary-search', methods=['POST'])
        def super_ai_overview_auxiliary_search():
            if not self.api_key:
                abort(403)
            
            data = request.json or {}
            token = data.get('tk', '')
            
            # Token access control
            try:
                ts, sig = token.rsplit('.', 1)
                expected = hmac.new(self.secret.encode('utf-8'), ts.encode('utf-8'), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or (time.time() - float(ts)) > TOKEN_EXPIRY_SEC:
                    abort(403)
            except (ValueError, KeyError, AttributeError):
                abort(403)
            query = data.get('query', '').strip()
            lang = data.get('lang', 'all')
            categories = data.get('categories', 'general')
            offset = data.get('offset', 0)
            if not query:
                return jsonify({'results': []})
            
            try:
                from searx.search import SearchWithPlugins
                from searx.search.models import SearchQuery
                from searx.query import RawTextQuery
                from searx.webadapter import get_engineref_from_category_list
                
                preferences = getattr(request, 'preferences', None)
                disabled_engines = preferences.engines.get_disabled() if preferences else []
                rtq = RawTextQuery(query, disabled_engines)
                if isinstance(categories, str):
                    category_list = [c.strip() for c in categories.split(',') if c.strip()]
                else:
                    category_list = categories or ['general']
                
                enginerefs = get_engineref_from_category_list(category_list, disabled_engines)
                sq = SearchQuery(
                    query=rtq.getQuery(),
                    engineref_list=enginerefs,
                    lang=lang,
                    pageno=1,
                )
                search_obj = SearchWithPlugins(sq, request, user_plugins=[])
                result_container = search_obj.search()
                
                raw_results = result_container.get_ordered_results()
                raw_infoboxes = getattr(result_container, 'infoboxes', [])
                raw_answers = getattr(result_container, 'answers', [])
                
                results, infoboxes, answers = self._parse_aux_results(raw_results, raw_infoboxes, raw_answers)
                
                context_str, new_urls = self._assemble_context(results, infoboxes, answers, offset)

                return jsonify({
                    'context': context_str,
                    'new_urls': new_urls,
                    # Same builder as the first page, so a follow-up's citations
                    # carry snippets too.
                    'new_sources': self._citation_sources(results[:len(new_urls)]),
                    'results': results, 
                    'infoboxes': infoboxes,
                    'answers': answers,
                    'query': query
                })

            except Exception as e:
                logger.error(f"{PLUGIN_NAME}: Aux search failed: {e}")
                return jsonify({'results': [], 'error': 'Search failed'}), 500

        @app.route('/super-ai-overview/stream', methods=['POST'])
        def handle_super_ai_overview_stream():
            data = request.json or {}
            
            token = data.get('tk', '')
            q = data.get('q', '')
            lang = data.get('lang', 'all')
            
            try:
                ts, sig = token.rsplit('.', 1)
                expected = hmac.new(self.secret.encode('utf-8'), ts.encode('utf-8'), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or (time.time() - float(ts)) > TOKEN_EXPIRY_SEC:
                    abort(403)
            except (ValueError, KeyError, AttributeError):
                abort(403)

            # Captured now, not inside the generator: Flask leaves the request
            # context before it starts consuming a streamed response, so a search
            # attempted later has no request to read preferences from.
            # _get_current_object() unwraps the LocalProxy while it still resolves
            # -- the same call SearXNG's own SearchWithPlugins makes, done one step
            # earlier here because we are on the other side of the response boundary.
            # app is already in scope: these routes are defined inside
            # init(self, app). Captured alongside the request because search()
            # needs both to build a context once this one is gone.
            captured_app = app
            try:
                captured_request = request._get_current_object()
            except Exception:
                captured_request = None
            searched_urls = data.get('urls')
            if not isinstance(searched_urls, list):
                searched_urls = []

            context_text = data.get('context', '')
            prev_answer = (data.get('prev_answer') or '')[-4000:]
            # Written by whichever provider generator runs.  The cache needs it
            # because "the stream ended" is not the same as "the answer is
            # whole": a response cut off at the token limit ends just as
            # quietly as one that finished, and storing the cut version would
            # replay it for days.  A dict is mutated rather than rebound so the
            # generators keep their closure on it.
            stream_status = {'finish_reason': None}

            # Per-visitor thinking preference, resolved once, and it decides one
            # thing only: what to ask the upstream for. It deliberately does NOT
            # decide whether the answer takes part in the shared cache -- an
            # earlier build let it do that too, and the result was that turning
            # the control on silently disabled the cache for that visitor for
            # every question they ever asked again. See AnswerCache.get/put.
            #
            # Plain local: nothing rebinds it, so closure reads are safe (unlike
            # stream_status, which the generators must mutate).
            thinking_effort = resolve_thinking_effort(
                request.cookies.get(THINKING_COOKIE), self.thinking_effort)

            if not self.api_key:
                return Response("Missing API key or query", status=400)
            
            today = time.strftime("%Y-%m-%d")
            lang_instruction = f" Respond in {lang}." if lang not in ('all', 'auto') else ""

            # The date and the language are appended per request; they are the
            # only parts that vary, and the prompt above is a constant so it can
            # be read in one place.
            SYSTEM = f"{SYSTEM_PROMPT} Today is {today}.{lang_instruction}"
            max_source_idx = 0
            if context_text:
                indices = re.findall(r'\[(\d+)\]', context_text)
                if indices:
                    max_source_idx = max(map(int, indices))

            CORE_RULES = [
                "Answer the question directly using the provided context.",
                "MUST CITE SOURCES by tailing a sentence with [n] or [n,n] etc. If citing general knowledge, use [*].",
                "Do not use filler words, transitions, or meta-commentary.",
                "Never explain your process. The user expects a direct response.",
                # Local patch (2026-09-29): the answer box renders a safe markdown
                # subset, so ask for it. Updated (2026-09-30) to match SYSTEM_PROMPT,
                # which asks for tables, quote blocks and links: the previous "No
                # headings, no tables, no links" clause was appended AFTER that persona
                # and silently cancelled it. Raw HTML stays banned -- the renderer only
                # ever builds elements it knows about, and links are limited to http(s).
                # Emphasise real newlines: a section break only exists if the model
                # actually emits them.
                "Format: markdown subset only - ## headings, **bold**, *italic*, `code`, > quote blocks, - bullet lists, 1. numbered lists, pipe tables (with a |---| separator row), [label](https://url) links. Use REAL newlines to separate sections; put each table row on its own line. No raw HTML tags, no images, no scripts.",
                # local patch (2026-09-29): the upstream "Target response length: ~N words"
                # clause is removed - length targets must not fight SYSTEM_PROMPT.
                "High density: Expert-briefing level.",
                "If sources and general knowledge are insufficient, respond with 'Insufficient information to answer.'"
            ]

            if q == "Continue":
                task = "CONTINUE: Pick up exactly where previous answer stopped. No repetition. Seamless flow."
            elif prev_answer:
                task = "FOLLOW-UP: Address the new question using prior context. Prioritize the new query."
            else:
                task = "ANSWER FIRST: Lead with the direct answer. No preamble, no context-setting."

            grounding = "GROUNDING: KNOWLEDGE GRAPH > SOURCES." if context_text else "GROUNDING: No sources available. Use general knowledge and cite as [*] which means based on general knowledge."
            history_rule = "HISTORY: Refer to prior exchange for context. Ideally, do not repeat any claims." if prev_answer else None

            instructions = [task] + CORE_RULES + [grounding]
            if history_rule:
                instructions.append(history_rule)

            numbered_instructions = "\n".join(f"{i+1}. {r}" for i, r in enumerate(instructions))
            system_message = f"""{SYSTEM}

<CORE_DIRECTIVES>
{numbered_instructions}
</CORE_DIRECTIVES>"""
            user_message = f"""<GROUNDING_SOURCES>
{context_text or 'None.'}
</GROUNDING_SOURCES>

<HISTORY>
{prev_answer or 'None.'}
</HISTORY>

<USER_QUERY>{q}</USER_QUERY>"""

            def stream_gemini():
                if '?' in self.endpoint_url:
                    url = f"{self.endpoint_url}&key={self.api_key}"
                else:
                    url = f"{self.endpoint_url}?key={self.api_key}"

                conn = None
                try:
                    conn, path = _get_streaming_connection(url)
                    payload = json.dumps({
                        "systemInstruction": {"parts": [{"text": system_message}]},
                        "contents": [{"parts": [{"text": user_message}]}],
                        "generationConfig": {"maxOutputTokens": min(self.max_tokens * 4, 8192), "temperature": self.temperature}
                    })
                    conn.request("POST", path, body=payload.encode('utf-8'), headers={"Content-Type": "application/json"})
                    res = conn.getresponse()
                     
                    if res.status != 200:
                        body = res.read(2048).decode('utf-8', errors='replace')[:500]
                        logger.error(f"{PLUGIN_NAME}: Gemini API {res.status}: {body}")
                        yield f"\n⚠️ API error {res.status}. Check server logs.\n"
                        return

                    decoder = json.JSONDecoder()
                    utf8_decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
                    buffer = ""
                    while True:
                        chunk = res.read(STREAM_CHUNK_SIZE)
                        if not chunk: 
                            buffer += utf8_decoder.decode(b'', final=True)
                            break
                        buffer += utf8_decoder.decode(chunk)
                        while buffer:
                            buffer = buffer.lstrip()
                            if buffer.startswith('['):
                                buffer = buffer[1:].lstrip()
                            elif buffer.startswith(','):
                                buffer = buffer[1:].lstrip()
                            elif buffer.startswith(']'):
                                buffer = buffer[1:].lstrip()
                                
                            if not buffer: break
                            try:
                                obj, idx = decoder.raw_decode(buffer)
                                items = obj if isinstance(obj, list) else [obj]
                                for item in items:
                                    if not isinstance(item, dict):
                                        continue
                                    
                                    if 'promptFeedback' in item and item['promptFeedback'].get('blockReason'):
                                        yield f"\n⚠️ Gemini blocked prompt. Reason: {item['promptFeedback']['blockReason']}\n"
                                        return
                                        
                                    candidates = item.get('candidates')
                                    if not isinstance(candidates, list) or len(candidates) == 0:
                                        continue
                                        
                                    first_candidate = candidates[0]
                                    if not isinstance(first_candidate, dict):
                                        continue
                                    
                                    gfr = first_candidate.get('finishReason')
                                    if isinstance(gfr, str) and gfr:
                                        stream_status['finish_reason'] = gfr

                                    if first_candidate.get('finishReason') == 'SAFETY':
                                        yield "\n⚠️ Gemini stopped generation due to safety filters.\n"
                                        return
                                        
                                    content = first_candidate.get('content')
                                    if not isinstance(content, dict):
                                        continue
                                        
                                    parts = content.get('parts')
                                    if not isinstance(parts, list) or len(parts) == 0:
                                        continue
                                        
                                    first_part = parts[0]
                                    if isinstance(first_part, dict):
                                        text = first_part.get('text')
                                        if text and isinstance(text, str):
                                            yield text
                                            
                                buffer = buffer[idx:]
                            except json.JSONDecodeError: 
                                break
                            except Exception as parse_err:
                                logger.debug(f"{PLUGIN_NAME}: Ignored malformed Gemini chunk. Error: {parse_err}")
                                break
                except Exception as e:
                    logger.error(f"{PLUGIN_NAME}: Gemini stream error: {e}")
                    yield f"\n⚠️ Connection Error: {e}\n"
                finally:
                    if conn: conn.close()

            def _openai_once(messages, tool_out, tool_mode):
                conn = None
                try:
                    conn, path = _get_streaming_connection(self.endpoint_url)
                    body = {
                        "model": self.model,
                        "messages": messages,
                        "stream": True,
                        "max_tokens": self.max_tokens,
                        "temperature": self.temperature
                    }
                    body.update(reasoning_request_body(self.extra_body, thinking_effort))
                    if tool_mode:
                        body["tools"] = [WEB_SEARCH_TOOL_SCHEMA]
                        body["tool_choice"] = tool_mode
                    payload = json.dumps(body)
                    headers = {
                        "Content-Type": "application/json",
                        "Accept": "text/event-stream",
                        "HTTP-Referer": "https://github.com/searxng/searxng",
                        "X-Title": "SearXNG"
                    }
                    if self.provider == 'azure':
                        headers['api-key'] = self.api_key
                    else:
                        headers['Authorization'] = f"Bearer {self.api_key}"
                    conn.request("POST", path, body=payload.encode('utf-8'), headers=headers)
                    res = conn.getresponse()

                    if res.status != 200:
                        body = res.read(2048).decode('utf-8', errors='replace')[:500]
                        logger.error(f"{PLUGIN_NAME}: {self.provider} API {res.status}: {body}")
                        yield f"\n⚠️ API error {res.status}. Check server logs.\n"
                        return

                    decoder = json.JSONDecoder()
                    tool_calls = {}
                    in_reasoning_block = False
                    
                    while True:
                        line_bytes = res.readline()
                        if not line_bytes: break
                        
                        line = line_bytes.decode('utf-8', errors='replace').strip()
                        if not line: 
                            continue
                            
                        if line.startswith("data: "):
                            data_str = line[6:].strip()
                            if data_str == "[DONE]":
                                tool_out["calls"] = tool_calls
                                if in_reasoning_block:
                                    yield "\n" + REASONING_CLOSE_TOKEN + "\n\n"
                                return
                            try:
                                obj, _ = decoder.raw_decode(data_str)
                                if not isinstance(obj, dict):
                                    continue
                                
                                # Catch upstream errors
                                if "error" in obj:
                                    err_msg = obj["error"].get("message", str(obj["error"])) if isinstance(obj["error"], dict) else str(obj["error"])
                                    yield f"\n⚠️ API Error: {err_msg}\n"
                                    return
                                    
                                choices = obj.get("choices")
                                if not isinstance(choices, list) or len(choices) == 0:
                                    continue
                                    
                                choice = choices[0]
                                if not isinstance(choice, dict):
                                    continue

                                fr = choice.get("finish_reason")
                                if isinstance(fr, str) and fr:
                                    stream_status["finish_reason"] = fr

                                delta = choice.get("delta")
                                if not isinstance(delta, dict):
                                    continue
                                
                                reasoning = delta.get("reasoning_content")
                                tool_delta = delta.get("tool_calls")
                                if isinstance(tool_delta, list):
                                    for tc in tool_delta:
                                        if not isinstance(tc, dict):
                                            continue
                                        try:
                                            tix = int(tc.get("index", 0))
                                        except (TypeError, ValueError):
                                            tix = 0
                                        slot = tool_calls.setdefault(tix, {"id": "", "name": "", "arguments": ""})
                                        if isinstance(tc.get("id"), str) and tc["id"]:
                                            slot["id"] = tc["id"]
                                        fn = tc.get("function")
                                        if isinstance(fn, dict):
                                            if isinstance(fn.get("name"), str):
                                                slot["name"] += fn["name"]
                                            if isinstance(fn.get("arguments"), str):
                                                slot["arguments"] += fn["arguments"]

                                content = delta.get("content")
                                
                                if reasoning and isinstance(reasoning, str):
                                    if not in_reasoning_block:
                                        yield REASONING_OPEN_TOKEN + "\n"
                                        in_reasoning_block = True
                                    yield defang_research_tokens(reasoning)
                                    
                                if content and isinstance(content, str):
                                    if in_reasoning_block:
                                        yield "\n" + REASONING_CLOSE_TOKEN + "\n\n"
                                        in_reasoning_block = False
                                    yield defang_research_tokens(content)
                            except json.JSONDecodeError:
                                pass
                            except Exception as parse_err:
                                logger.debug(f"{PLUGIN_NAME}: Ignored malformed OpenAI chunk. Error: {parse_err}")
                                pass
                    
                    tool_out["calls"] = tool_calls
                    if in_reasoning_block:
                        yield "\n" + REASONING_CLOSE_TOKEN + "\n\n"
                except Exception as e:
                    logger.error(f"{PLUGIN_NAME}: {self.provider} stream error: {e}")
                    yield f"\n⚠️ Connection Error: {e}\n"
                finally:
                    if conn: conn.close()


            def stream_openai_compatible():
                """Stream an answer, searching through SearXNG when the model asks.

                Each pass is one upstream completion. If it finishes with tool calls
                we run them locally, append the results as the protocol expects, and
                ask again -- until the model answers, or the round cap or the
                wall-clock budget says enough.

                Both limits exist because this runs inside the response generator:
                granian serves the stream from one of a few blocking threads, so a
                model that will not stop searching holds a worker for the whole
                visit. Truncating the loop degrades the answer; omitting it
                degrades the instance.
                """
                messages = [
                    {"role": "system", "content": system_message},
                    {"role": "user", "content": user_message},
                ]

                # Two independent gates. The flag is the deployment's choice; the
                # probe is whether the endpoint can actually do it, since a model
                # that merely imitates a tool request produces a confident answer
                # built on results that were never fetched.
                use_tools = bool(self.self_web_search and captured_request is not None)
                if use_tools:
                    use_tools = _tool_support(self)
                if not use_tools:
                    yield from _openai_once(messages, {}, "")
                    return

                # Advertise the tool and ask for it, in the same breath. Handing a
                # model a schema with tool_choice "auto" and no instruction is not
                # "the model may search": a model trained to answer from supplied
                # context has no reason to volunteer a call, so the feature would
                # sit unused and look broken. Appended here rather than to
                # system_message in the route, so a request that does not use tools
                # -- flag off, or an endpoint that failed the probe -- sends
                # byte-identical bytes to the ones before this feature existed.
                messages[0] = {
                    "role": "system",
                    "content": system_message + "\n\n" + WEB_SEARCH_SYSTEM_NOTE,
                }

                # Seeded from what the page already cites, so a fetched source is
                # [12] and not a duplicate [3]: numbering is the only thing tying a
                # marker in the text to a row in the source list.
                cited = {u for u in searched_urls if isinstance(u, str) and u}
                next_index = max(max_source_idx, len(cited)) + 1
                asked = set()
                rounds = 0
                # Counts searches actually executed, not rounds. One completion can
                # ask for four searches at once, so a round counter over-delivered: a
                # setting of 2 permitted 4, which is what the name forbids.
                searches_run = 0
                deadline = time.monotonic() + WEB_SEARCH_BUDGET_SEC

                def final_answer():
                    """One last completion, with no tool left to call.

                    Two differences from a normal round, both measured against the
                    live router rather than assumed:

                    * it declares the tool but forbids it ("none") rather than
                      omitting the tools field. Once the transcript holds an
                      assistant(tool_calls) turn, a request that drops the field
                      describes a conversation containing a tool the request refuses
                      to know about; that shape was observed answering with an empty
                      completion -- zero content, finish_reason stop, HTTP 200 --
                      which surfaces as "No response received" after the searches
                      were already paid for.
                    * it appends an explicit instruction to answer. A transcript
                      ending in tool results with no further user turn reads to some
                      routers as an invitation to call again.

                    The nudge goes on a copy of the list: appending it to the live
                    transcript would leave the instruction in place for any later
                    round, where it would read as a repeated command.
                    """
                    asked_final = messages + [{"role": "user", "content": FINAL_NUDGE}]
                    # Nothing may come back from this call, so no tool sink is passed:
                    # a call that cannot be executed must not be accumulated as if it
                    # could be.
                    yield from _openai_once(asked_final, {}, "none")

                while True:
                    # Two ceilings, and both are needed. searches_run counts what the
                    # knob promises to bound -- searches actually executed -- while
                    # WEB_SEARCH_MAX_ROUNDS_CAP bounds rounds, which the knob cannot:
                    # a model that keeps returning already-searched queries executes
                    # nothing, never exhausts the search budget, and would otherwise
                    # loop while holding a serving thread.
                    if (searches_run >= self.max_search_calls
                            or rounds >= WEB_SEARCH_MAX_ROUNDS_CAP):
                        yield from final_answer()
                        return

                    tool_out = {}
                    yield from _openai_once(messages, tool_out, "auto")

                    calls = tool_out.get("calls") or {}
                    if not calls:
                        return

                    ordered = []
                    for key in sorted(calls):
                        call = calls[key]
                        name = (call.get("name") or "").strip()
                        if not name:
                            continue
                        ordered.append({
                            "id": call.get("id") or f"call_{rounds}_{key}",
                            "type": "function",
                            "function": {"name": name, "arguments": call.get("arguments") or "{}"},
                        })
                    if not ordered:
                        # Deltas arrived but no name survived, so there is nothing to
                        # call and no protocol-valid way to continue. Answer with what
                        # was already streamed rather than inventing a result.
                        return

                    messages.append({"role": "assistant", "content": None, "tool_calls": ordered})

                    for position, call in enumerate(ordered):
                        fname = call["function"]["name"]
                        cid = call["id"]
                        if fname != WEB_SEARCH_TOOL_NAME:
                            # Answering a call we never advertised would reward a
                            # hallucinated tool name with fabricated authority.
                            messages.append({
                                "role": "tool", "tool_call_id": cid,
                                "content": f"Unknown tool: {fname}",
                            })
                            continue

                        try:
                            args = json.loads(call["function"]["arguments"] or "{}")
                        except (ValueError, TypeError):
                            args = {}
                        query = _normalise_search_query(
                            args.get("query") if isinstance(args, dict) else None)

                        if not query or time.monotonic() > deadline:
                            messages.append({
                                "role": "tool", "tool_call_id": cid,
                                "content": "Search unavailable. Answer from the sources already provided.",
                            })
                            continue

                        if query.lower() in asked:
                            # The loop's cheapest runaway is the same query again, and
                            # each repeat costs an engine hit against a rate limit that
                            # our own previous hit already tripped.
                            messages.append({
                                "role": "tool", "tool_call_id": cid,
                                "content": "Already searched for this exact query. "
                                           "Answer using the sources already provided.",
                            })
                            continue

                        # Two checks gate the search, and their order is deliberate.
                        #
                        # The budget is checked per call, not per round: one completion
                        # can ask for four searches at once, so a between-rounds check
                        # let a setting of 2 execute 4. And it is checked before
                        # asked.add(): a call refused for budget was never searched, so
                        # recording it would make a later repeat answer "Already
                        # searched" and send the model to sources it never received --
                        # a fabricated refusal is worse than an honest one.
                        #
                        # Every call in `ordered` still gets a tool reply either way:
                        # an unanswered tool call makes the next request
                        # protocol-invalid, and this router answers that shape with an
                        # empty completion, so trimming the list would trade a wrong
                        # count for a blank answer.
                        if searches_run >= self.max_search_calls:
                            messages.append({
                                "role": "tool", "tool_call_id": cid,
                                "content": "Search budget reached. Answer now from the "
                                           "sources already provided.",
                            })
                            continue

                        asked.add(query.lower())
                        searches_run += 1

                        # Open the span before searching and close it after: the
                        # query is known now, the sources are not, and this is what
                        # lets the page show "Researching: <query>" while it waits
                        # rather than a spinner that says nothing about the work.
                        # defang first: the query is model-authored, and an embedded
                        # close token would end the span early and let the rest of it
                        # be read as answer prose.
                        yield (RESEARCH_OPEN_TOKEN
                               + defang_research_tokens(query) + "\n")

                        found = _run_self_search(self, query, captured_request,
                                                  captured_app, lang,
                                                  next_index - 1, cited)
                        if found is None:
                            yield RESEARCH_CLOSE_TOKEN
                            messages.append({
                                "role": "tool", "tool_call_id": cid,
                                "content": "No results. Answer from the sources already provided.",
                            })
                            continue

                        context_str, sources, count = found
                        # n is the index of the first fetched source, so the page can
                        # align by number rather than by append order: the number the
                        # model writes is the only thing tying a marker to a row, and
                        # an alignment that drifts silently mislabels every citation.
                        # Remote strings again: a page titled with our close token
                        # would otherwise end this span before the sources arrived.
                        yield (json.dumps({"s": _defang_sources(sources), "n": next_index},
                                          ensure_ascii=False)
                               + RESEARCH_CLOSE_TOKEN)

                        for src_obj in sources:
                            if isinstance(src_obj, dict) and isinstance(src_obj.get('u'), str):
                                cited.add(src_obj['u'])
                        next_index += count

                        # Only the three fields the OpenAI tool protocol defines:
                        # strict routers reject unknown keys, and a rejected request
                        # here would surface as an answer that never arrives.
                        messages.append({
                            "role": "tool",
                            "tool_call_id": cid,
                            "content": context_str,
                        })

                    rounds += 1
                    if time.monotonic() > deadline:
                        # Same shape as the round cap, deliberately: two exits that
                        # build the final request differently means only one of them is
                        # ever tested against the router, and the untested one is the
                        # one that empties under load.
                        yield from final_answer()
                        return

            generator = stream_gemini if self.is_gemini else stream_openai_compatible

            # Persist the answer so a later search of the same question is a
            # lookup rather than a generation.  Only the initial answer
            # qualifies: a follow-up's text only means something next to the
            # turn that prompted it, and "Continue" continues something we do
            # not store, so caching either would answer a different question
            # than the one saved.  Regenerate needs no special case -- it *is*
            # an initial response, so INSERT OR REPLACE overwrites the row it
            # just read, which is exactly the required behaviour.  (A thinking
            # request stores nothing at all, so for it there is no row to read or
            # overwrite; the same call simply declines.  See AnswerCache.put.)
            cache_worthy = (not prev_answer) and bool(q.strip()) and q.strip() != 'Continue'
            cached_query = q
            cached_lang = lang

            def cache_answer(text, finish_reason=None):
                """Store one answer, reporting but never propagating failure.

                Only reached after the generator returns normally, so a client
                that navigates away mid-stream aborts it and stores nothing --
                which is what keeps half answers out of the shared store.
                """
                if not cache_worthy:
                    return
                try:
                    self.cache.put(cached_query, cached_lang, text, finish_reason)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"{PLUGIN_NAME}: answer cache write failed: {exc}")

            def caching(inner):
                """Wrap a stream so it is saved only if it completed intact.

                Text is collected before being yielded: the provider
                generators yield a warning notice on failure instead of
                raising, so a truncated or errored run must leave nothing
                behind rather than pin an error to the query for the TTL.

                Takes and returns a zero-argument callable because the ollama
                unload wrapper below composes the same way -- it calls
                gen_fn() with no arguments, and handing it a one-argument
                function would fail only when that provider is configured.
                """
                def streamed():
                    collected = []
                    for piece in inner():
                        collected.append(piece)
                        yield piece
                    # The generators wrap upstream reasoning in markers and yield it
                    # through this same collector, so without the strip the whole chain
                    # of thought is stored and replayed as the answer on a cache hit.
                    # No-op when no markers are present, which is the common case.
                    cache_answer(strip_research_spans(strip_reasoning_spans(''.join(collected))),
                                 stream_status.get('finish_reason'))
                return streamed

            if cache_worthy:
                generator = caching(generator)

            return Response(generator(), mimetype='text/event-stream', headers={
                'X-Accel-Buffering': 'no',
                'Cache-Control': 'no-cache, no-store',
                'Connection': 'keep-alive'
            })
        return True

    def _assemble_context(self, clean_results, infoboxes, answers, offset=0) -> tuple[str, list]:
        """Builds context string from normalized search data. Returns (context_str, urls)."""
        context_parts = []
        result_urls = []
        
        knowledge_graph_lines = []
        for ib in infoboxes:
            ib_name = ib.get('name', '') or ib.get('infobox', '') or ib.get('title', '')
            ib_content = str(ib.get('content', '')).replace('\n', ' ').strip()
            
            if ib_name:
                parts = [f"INFOBOX [{ib_name}]:"]
                if ib_content:
                    parts.append(ib_content)
                for attr in ib.get('attributes', []):
                    attr_label = attr.get('label', '')
                    attr_value = attr.get('value', '')
                    if attr_label and attr_value:
                        parts.append(f"  {attr_label}: {attr_value}")
                
                knowledge_graph_lines.append(" ".join(parts) if len(parts) == 2 else "\n".join(parts))

        for ans_text in answers:
            if ans_text and not str(ans_text).startswith('<'):
                knowledge_graph_lines.append(f"ANSWER: {str(ans_text)[:300]}")
        
        if knowledge_graph_lines:
            context_parts.append("KNOWLEDGE GRAPH:\n" + "\n".join(knowledge_graph_lines))
        
        source_lines = []
        for i, r in enumerate(clean_results[:self.max_results_in_context]):
            url = r.get('url', '')
            result_urls.append(url)
            domain = urlparse(url).netloc.replace('www.', '')
            date_str = f" ({r.get('publishedDate')})" if r.get('publishedDate') else ""
            title = r.get('title', '').replace('\n', ' ').strip()
            content = str(r.get('content', '')).replace('\n', ' ').strip()[:800]
            idx = i + 1 + offset
            source_lines.append(f"[{idx}] {domain}{date_str}: {title}: {content}")
        
        if source_lines:
            context_parts.append("SOURCES:\n" + "\n".join(source_lines))
        
        return "\n\n".join(context_parts), result_urls

    # ---- citation source metadata ------------------------------------------
    #
    # The answer card cites with "[1]" / "[1, 5]" and used to render those
    # literally, because that was all the client had: it received a bare list of
    # urls and nothing else. The badge shows a domain, so the domain has to come
    # from somewhere -- and it must not come from the model's prose, which echoes
    # a domain into the context and can paraphrase it. These records are built
    # from the same clean_results slice, in the same order, that produces
    # raw_urls, so index i of `sources` describes index i of `urls`.

    #: Menu snippet length. Long enough to judge a source, short enough that the
    #: two-line clamp rarely has to cut mid-sentence.
    CITATION_SNIPPET_CHARS = 220

    #: Engine failure names SearXNG records, mapped to what the reader can act on.
    #: SearXNG stores the exception's qualified name in `unresponsive_engines`, so
    #: the class name is the only available signal -- there is no status code on
    #: the tuple. Naming the status the class stands for (rather than printing
    #: "SearxEngineTooManyRequestsException") is what makes the hover menu worth
    #: opening; a reader who sees "429" knows to retry later, and one who sees
    #: the class name learns nothing they can act on.
    _ENGINE_FAILURE_LABELS = (
        ('SearxEngineCaptchaException', 'CAPTCHA'),
        ('SearxEngineTooManyRequestsException', 'HTTP 429'),
        ('SearxEngineAccessDeniedException', 'HTTP 403'),
        ('SearxEngineAPIException', 'API error'),
        ('SearxEngineTimeoutException', 'timeout'),
        ('SearxEngineConnectionException', 'connection error'),
        ('SearxEngineResponseException', 'bad response'),
        ('timeout', 'timeout'),
    )

    #: Longest reason string handed to the page. It is serialised into every
    #: search page, so an engine list that goes on forever is trimmed rather
    #: than shipped whole.
    _ENGINE_FAILURE_CHARS = 160

    def _engine_failure_reason(self, search):
        """Why the sources are missing, in words a reader can act on.

        Only used when a pill cannot resolve, and only worth computing then: an
        answer whose citations all work should not pay for this. SearXNG keeps
        the engines that failed this query -- and why -- on the result
        container, which is the same information the page's own engine-status
        strip renders. Rate-limited engines are the ordinary cause here (a
        suspended engine returns no organic results, which is what leaves the
        model with nothing to cite), so "429" is usually the true answer
        rather than a guess.

        Returns '' when SearXNG recorded nothing, which the client renders as
        the neutral reason rather than inventing one.
        """
        container = getattr(search, 'result_container', None)
        failed = getattr(container, 'unresponsive_engines', None) or ()
        parts = []
        for entry in failed:
            try:
                name, error_type = entry[0], entry[1]
            except (IndexError, TypeError):
                continue
            label = ''
            for needle, human in self._ENGINE_FAILURE_LABELS:
                if needle in error_type:
                    label = human
                    break
            if not label:
                # Unknown failure: keep the tail of the class name rather than
                # dropping the engine, so a new exception type still surfaces.
                label = error_type.rsplit('.', 1)[-1] or 'error'
            parts.append(f"{name}: {label}")
        if not parts:
            return ''
        reason = ", ".join(sorted(parts))
        if len(reason) > self._ENGINE_FAILURE_CHARS:
            reason = reason[:self._ENGINE_FAILURE_CHARS - 1].rstrip(' ,') + '\u2026'
        return reason

    def _favicon_proxy_url(self, authority):
        """Signed /favicon_proxy URL for a host, or '' when favicons are off.

        Deliberately NOT searx.favicons.favicon_url(): that helper returns a
        base64 data URL whenever the icon is already in SearXNG's cache, and an
        answer can cite twenty sources whose blobs are cached up to 40 KB each,
        which would add hundreds of kilobytes to every search page. The proxy
        route is one request per host, cached by the browser and by SearXNG.

        The signature is required -- the route rejects a tampered ``h`` with
        400 -- so it has to be minted here rather than assembled client-side.

        Returns '' when the visitor's favicon_resolver preference is empty or
        unknown, which is exactly how SearXNG decides not to show favicons at
        all. '' is a real answer, not a missing one: the pill renders that as a
        plain disc and the menu row as a letter avatar, both in the same place
        and size the icon would have occupied, so a visitor with favicons turned
        off sees an intentional disc rather than a broken image.
        """
        if not authority:
            return ''
        try:
            from searx.favicons import proxy as fav_proxy
            from searx.webutils import new_hmac
            import urllib.parse
            from flask import url_for

            cfg = getattr(fav_proxy, 'CFG', None)
            if cfg is None:
                return ''
            resolver = ''
            if request is not None and getattr(request, 'preferences', None) is not None:
                resolver = request.preferences.get_value('favicon_resolver') or ''
            if not resolver or resolver not in cfg.resolver_map:
                return ''
            sig = new_hmac(cfg.secret_key, authority.encode())
            query = urllib.parse.urlencode({'authority': authority, 'h': sig})
            return f"{url_for('favicon_proxy')}?{query}"
        except Exception as exc:  # noqa: BLE001 - metadata is an enhancement
            self.log.debug('%s: favicon url for %s failed: %s', PLUGIN_NAME, authority, exc)
            return ''

    def _citation_sources(self, results):
        """Per-source display metadata, index-parallel with the citation urls.

        Keys are short because this is serialised into every search page:
        u=url, t=title, s=snippet, f=favicon proxy url.
        """
        sources = []
        for r in results:
            url = r.get('url', '') or ''
            title = str(r.get('title', '') or '').replace('\n', ' ').strip()
            content = str(r.get('content', '') or '').replace('\n', ' ').strip()
            try:
                authority = urlparse(url).netloc
            except ValueError:
                authority = ''
            sources.append({
                'u': url,
                't': title[:120],
                's': content[:self.CITATION_SNIPPET_CHARS],
                'f': self._favicon_proxy_url(authority.replace('www.', '')),
            })
        return sources
    def post_search(self, request: "SXNG_Request", search: "SearchWithPlugins") -> EngineResults:
        results = EngineResults()
        try:
            if request and hasattr(request, 'headers') and request.headers.get('X-Super-AI-Overview-Auxiliary'):
                return results

            if request and request.form.get('format', 'html') != 'html':
                return results

            if self.question_mark_required and '?' not in search.search_query.query:
                return results

            current_tabs = set(search.search_query.categories)
            if not current_tabs: current_tabs = {'general'}

            if not self.active or not self.api_key or search.search_query.pageno > 1 or not self.allowed_tabs.intersection(current_tabs):
                return results

            raw_results = search.result_container.get_ordered_results()
            raw_infoboxes = getattr(search.result_container, 'infoboxes', [])
            raw_answers = getattr(search.result_container, 'answers', [])
            
            clean_results, infoboxes, answers = self._parse_aux_results(raw_results, raw_infoboxes, raw_answers)
            context_str, _ = self._assemble_context(clean_results, infoboxes, answers)

            ts = str(int(time.time()))
            q_clean = search.search_query.query.strip()
            lang = search.search_query.lang
            sig = hmac.new(self.secret.encode('utf-8'), ts.encode('utf-8'), hashlib.sha256).hexdigest()
            tk = f"{ts}.{sig}"
            
            # XSS blocking
            safe_json = lambda x: json.dumps(x).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
            
            b64_context = base64.b64encode(context_str.encode('utf-8')).decode('utf-8')
            total_context_count = self.max_results_in_context
            
            # One slice feeds both lists: raw_urls and js_sources are built from the
            # same array in the same order, so sources[i] describes urls[i] by
            # construction rather than by two code paths agreeing to count alike.
            # (Python comments: this file is compiled by CPython, not by node.)
            context_results = clean_results[:total_context_count]
            raw_urls = [r.get('url', '') for r in context_results]
            citation_sources = self._citation_sources(context_results)
            # Why a pill might not resolve, in words. Computed here, on the page
            # render, because this is the only place that can see which engines
            # failed this query -- the browser cannot, and a client-side guess
            # would be a diagnosis invented after the fact.
            citation_reason = self._engine_failure_reason(search)
            
            js_q = safe_json(q_clean)
            js_lang = safe_json(lang)
            js_urls = safe_json(raw_urls)
            js_sources = safe_json(citation_sources)
            js_cite_reason = safe_json(citation_reason)
            js_b64_context = safe_json(b64_context)
            js_tk = safe_json(tk)
            js_script_root = safe_json((request.script_root if request else '').rstrip('/'))

            # Interactive mode is unconditional now: the composer, copy button
            # and expand control are the product, and shipping them disabled left
            # a second, never-exercised copy of every answer surface. The name
            # stays as a constant because the templates branch on it; those
            # branches are now dead by construction.
            is_interactive = True
            collapsed_class = "sxng-collapsed" if getattr(self, "collapsed", True) else ""
            hide_native = getattr(self, "hide_native_answers", True)
            
            hide_native_js = '''
    const hiddenAnswers = [];
    function hideNativeAnswers() {
        const container = box.closest('#answers') || box.parentElement;
        if (!container) return;
        Array.from(container.children).forEach(el => {
            if (el === box || el.contains(box)) return;
            hiddenAnswers.push([el, el.style.display]);
            el.style.display = 'none';
        });
    }
    function restoreNativeAnswers() {
        if (conversation.turns.some(t => t.role === 'assistant')) return;
        while (hiddenAnswers.length) {
            const [el, d] = hiddenAnswers.pop();
            el.style.display = d;
        }
    }
    hideNativeAnswers();
''' if hide_native else ''
            
            interactive_css = INTERACTIVE_CSS if is_interactive else ''
            interactive_html = INTERACTIVE_HTML if is_interactive else ''
            interactive_js_init = INTERACTIVE_JS if is_interactive else ''

            # Reveal through the helper, not by setting display directly: the row is
            # inside the clipping box, so showing it can itself create overflow that
            # the Show more pill has to be re-offered for.
            interactive_js_complete = "revealInteractiveRow();" if is_interactive else ''
            stream_fn_sig = 'async function startStream(overrideQ = null, prevAnswer = null, auxContext = null)'
            stream_q = 'overrideQ || q_init' if is_interactive else 'q_init'
            stream_body = f'''prev_answer: prevAnswer''' if is_interactive else ''
            
            js_code = FRONTEND_JS_TEMPLATE \
                .replace("__IS_INTERACTIVE__", 'true' if is_interactive else 'false') \
                .replace("__TK__", js_tk) \
                .replace("__SCRIPT_ROOT__", js_script_root) \
                .replace("__CITATION_HELPER_JS__", CITATION_HELPER_JS) \
                .replace("__HIDE_NATIVE_JS__", hide_native_js) \
                .replace("__INTERACTIVE_JS_INIT__", interactive_js_init) \
                .replace("__STREAM_FN_SIG__", stream_fn_sig) \
                .replace("__STREAM_Q__", stream_q) \
                .replace("__STREAM_BODY__", ', ' + stream_body if stream_body else '') \
                .replace("__INTERACTIVE_JS_COMPLETE__", interactive_js_complete) \
                .replace("__JS_LANG__", js_lang) \
                .replace("__JS_URLS__", js_urls) \
                .replace("__JS_SOURCES__", js_sources) \
                .replace("__RESEARCH_OPEN__", json.dumps(RESEARCH_OPEN_TOKEN)) \
                .replace("__RESEARCH_CLOSE__", json.dumps(RESEARCH_CLOSE_TOKEN)) \
                .replace('"__CITE_REASON__"', js_cite_reason) \
                .replace("__B64_CONTEXT__", js_b64_context) \
                .replace("__JS_Q__", js_q)

            html_payload = f'''
                <article id="sxng-stream-box" class="answer" style="display:none;">
                    <style>
                        @keyframes sxng-fade-pulse {{
                            0%, 100% {{ opacity: 0.1; }}
                            50% {{ opacity: 1; }}
                        }}
                        @keyframes sxng-fade-in {{
                            from {{ opacity: 0; }}
                            to {{ opacity: 1; }}
                        }}
                        #sxng-stream-data {{
                            position: relative;
                            margin: 0;
                            min-height: 1.5em;
                            /* Was an inline style naming --color-result-description,
                               which the simple theme does not define. 1rem matches
                               Google's body-large role. */
                            font-size: 1rem;
                        }}
                        /* Markdown blocks. #sxng-stream-data must NOT set
                           white-space: pre-wrap -- block elements carry the
                           spacing, and pre-wrap would double every gap. */
                        .sxng-md-blk {{ display: block; }}
                        /* The gap between blocks comes from the wrapper, not from the
                           inner element. A streamed answer appends one .sxng-md-blk per
                           source line, and a margin on the inner <p>/<ul> collapses
                           through a border-free wrapper, so it never applies between two
                           streamed blocks -- one wrapper margin covers every block type
                           (<hr> and the table card set their inner margins to 0). */
                        .sxng-md-blk {{ margin: 0 0 0.3rem 0; }}
                        /* A section heading wants more air above it than a paragraph.
                           The value has to exceed the base block gap because margins of
                           adjacent siblings collapse to the larger one, and it is scoped
                           to non-first blocks so it cannot collapse through
                           #sxng-stream-data (no padding or border on top) and shove the
                           whole answer away from its title. :has() degrades to "no extra
                           air" on engines without it. */
                        .sxng-md-blk + .sxng-md-blk:has(> .sxng-md-h) {{ margin-top: 1.3rem; }}
                        .sxng-md-blk > :first-child {{ margin-top: 0; }}
                        .sxng-md-p {{ margin: 0 0 0.9rem 0; line-height: 1.62; }}
                        .sxng-md-h {{
                            /* Was 1.02rem, barely above body text, so a section heading
                               read as another paragraph. Sized on a scale anchored to
                               the answer's own 1rem body: h1 keeps the biggest jump and
                               the deeper levels step down toward the body so nesting is
                               visible without shouting. */
                            font-weight: 700; color: var(--color-answer-font, inherit);
                            margin: 0.4rem 0 0.5rem 0; font-size: 1.55rem; line-height: 1.25;
                            letter-spacing: -0.015em;
                        }}
                        /* Each step clears the one below it and the 1rem body, so all four
                           levels stay distinguishable from each other and from a paragraph.
                           Do not compress these toward 1rem: h4 at 1.02rem read as body
                           text and the hierarchy was invisible. */
                        .sxng-md-h-2 {{ font-size: 1.35rem; line-height: 1.3; letter-spacing: -0.011em; }}
                        .sxng-md-h-3 {{ font-size: 1.18rem; line-height: 1.35; }}
                        .sxng-md-h-4 {{ font-size: 1.06rem; line-height: 1.4; }}
                        .sxng-md-list {{ margin: 0 0 0.9rem 0; padding-left: 1.35rem; list-style: disc; }}
                        /* list-style: disc above also matched <ol>, so a numbered list
                           rendered as bullets and lost its numbering. */
                        ol.sxng-md-list {{ list-style: decimal; }}
                        .sxng-md-list li {{ margin: 0.45rem 0; line-height: 1.6; }}
                        .sxng-md-hr {{ border: 0; border-top: 1px solid var(--sxng-hairline, #ddd); margin: 0; }}
                        /* Blockquote: the prompt asks for markdown quote blocks, so give
                           the element the Chrome-default look explicitly -- the theme
                           resets margins on most elements. */
                        .sxng-md-quote {{
                            margin: 0; padding: 0.7rem 0.95rem 0.7rem 1rem;
                            border-left: 3px solid var(--sxng-hairline, #ddd);
                            border-radius: 6px 0 0 6px;
                            background: var(--sxng-surface-soft);
                            color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.85);
                            font-size: 0.95em; line-height: 1.6;
                        }}
                        .sxng-md-quote p {{ margin: 0; }}
                        .sxng-md-quote p + p {{ margin-top: 0.5rem; }}
                        /* Backstop: should a quote ever reach the DOM as two elements
                           (only the streaming merge path separates them), stacking them
                           with no gap keeps the single multi-line look. */
                        .sxng-md-quote + .sxng-md-quote {{ margin-top: 0; }}
                        /* Model-authored hyperlink. Inherits the result-link colour so it
                           reads as a citation link, and keeps a visible focus ring. */
                        .sxng-md-a {{
                            color: var(--color-result-link-font, #000bbb);
                            text-decoration: underline;
                            overflow-wrap: anywhere;
                        }}
                        .sxng-md-a:hover {{ text-decoration: none; }}
                        .sxng-md-code {{
                            font-family: monospace; font-size: 0.88em; padding: 0.05em 0.3em;
                            border-radius: 3px; background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.1);
                        }}
                        /* Fenced code block: a card in the same family as the table card,
                           so the two read as sibling "artifact" surfaces. Reuses the
                           existing --sxng-* tokens (defined in :root, .theme-dark and
                           the prefers-color-scheme block) rather than inventing new ones,
                           so there is no fourth place to keep in sync.
                           Margins are 0 on purpose: the .sxng-md-blk wrapper owns block
                           spacing, and a margin here would collapse against it and win,
                           making this block's rhythm differ from a table's. */
                        .sxng-md-code-wrap {{
                            position: relative; margin: 0;
                            border: 1px solid var(--sxng-hairline, #ddd);
                            border-radius: 12px;
                            background: var(--sxng-surface-soft);
                            /* Scrolling moved onto the <pre>: the wrapper now holds a
                               header row that must stay put while the code scrolls
                               under it. overflow on the wrapper would either scroll
                               the header away with the body or clip the button. */
                            overflow: hidden;
                        }}
                        /* Header bar: visible language on the left, copy on the right.
                           A real element rather than ::before now, because it has to
                           hold a button; the label is a child so an absent language
                           simply renders no text. */
                        .sxng-md-code-head {{
                            display: flex; align-items: center; justify-content: space-between;
                            gap: 0.5rem;
                            padding: 0.32rem 0.45rem 0.32rem 0.95rem;
                            border-bottom: 1px solid var(--sxng-hairline, #ddd);
                        }}
                        /* Generated so the label never reaches the copy-all text walk.
                           content:'' on an unlabeled fence still creates the box, which
                           keeps the button pinned right by space-between; 'none' would
                           drop the item entirely and let the button drift left. */
                        .sxng-md-code-head::before {{
                            content: attr(data-lang);
                            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                            font-size: 0.72em;
                            letter-spacing: 0.07em; text-transform: lowercase;
                            color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55);
                            overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
                            min-width: 0;
                        }}
                        .sxng-md-code-head:not([data-lang]) {{
                            justify-content: flex-end;
                        }}
                        /* Deliberately NOT .sxng-btn: that class is sized 32x32 with a
                           translateY hover, tuned for the footer row. In a ~1.9rem header
                           it would overflow, and reusing it would couple the code card
                           to the footer's visual tuning. */
                        .sxng-md-code-head .sxng-code-copy {{
                            flex: 0 0 auto;
                            display: inline-flex; align-items: center; justify-content: center;
                            width: 1.55rem; height: 1.55rem; padding: 0;
                            border: 1px solid transparent; border-radius: 6px;
                            background: transparent;
                            color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55);
                            cursor: pointer;
                            transition: background-color .15s ease, color .15s ease, border-color .15s ease;
                        }}
                        .sxng-md-code-head .sxng-code-copy svg {{ width: 14px; height: 14px; fill: currentColor; }}
                        .sxng-md-code-head .sxng-code-copy:hover {{
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.10);
                            border-color: var(--sxng-hairline, #ddd);
                            color: var(--color-result-link-font, #000bbb);
                        }}
                        .sxng-md-code-head .sxng-code-copy:focus-visible {{
                            outline: 2px solid var(--color-result-link-font, #000bbb);
                            outline-offset: 1px;
                        }}
                        .sxng-md-code-head .sxng-code-copy.sxng-code-copy-done {{
                            color: #a3be8c;
                        }}
                        .sxng-md-pre {{
                            margin: 0; padding: 0.7rem 0.95rem;
                            overflow-x: auto;
                            /* pre must not wrap or the indentation the model wrote is
                               lost; horizontal scrolling is handled here. */
                            scrollbar-width: thin;
                            scrollbar-color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.32) transparent;
                        }}
                        /* Styled scrollbar. The platform default bar is tall, fixed in
                           the OS palette and visually loud against the card, and on
                           Windows it takes enough height to make a short snippet read
                           as clipped. Colours come from --color-base-font-rgb, which is
                           already theme-specific, so this needs no new --sxng-* token
                           and no fourth theme block to keep in sync. */
                        .sxng-md-pre::-webkit-scrollbar {{ height: 8px; width: 8px; }}
                        .sxng-md-pre::-webkit-scrollbar-track {{ background: transparent; }}
                        .sxng-md-pre::-webkit-scrollbar-thumb {{
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.32);
                            border-radius: 8px;
                        }}
                        .sxng-md-pre::-webkit-scrollbar-thumb:hover {{
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5);
                        }}
                        .sxng-md-pre::-webkit-scrollbar-corner {{ background: transparent; }}
                        .sxng-md-codeblock {{
                            display: block;
                            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                            font-size: 0.86em; line-height: 1.55;
                            white-space: pre;
                            color: var(--color-answer-font, inherit);
                            background: none; padding: 0;
                        }}
                        /* Card-style table. The row borders are half-width and drawn on
                           the cells instead of a 1px frame around every cell: the wrap
                           clips its rounded corners, so cell side borders would be cut
                           off at the card edge. Doubled interior borders coincide because
                           the rows share the same half-width colour. */
                        .sxng-md-table-wrap {{
                            border: 1px solid var(--sxng-hairline, #ddd);
                            border-radius: 12px;
                            background: var(--color-answer-background, #fff);
                            overflow-x: auto; margin: 0;
                            -webkit-overflow-scrolling: touch;
                        }}
                        .sxng-md-table {{
                            border-collapse: separate; border-spacing: 0; margin: 0;
                            font-size: 0.92em; width: 100%;
                        }}
                        .sxng-md-table th, .sxng-md-table td {{
                            padding: 0.7rem 1rem; text-align: left; vertical-align: top;
                            line-height: 1.5; border: 0; border-bottom: 1px solid var(--sxng-hairline, #ddd);
                        }}
                        .sxng-md-table th {{
                            font-weight: 600; background: var(--sxng-surface-soft);
                            font-size: 0.86em; letter-spacing: 0.03em;
                        }}
                        .sxng-md-table tr:last-child > th,
                        .sxng-md-table tr:last-child > td {{ border-bottom: 0; }}
                        .sxng-md-table tbody tr:hover > td {{ background: var(--sxng-surface-hover); }}
                        /* Column alignment comes from the delimiter row (:---, ---:, :-*:).
                           Two classes of specificity so no theme rule can shadow it. */
                        .sxng-md-table .sxng-md-al-center {{ text-align: center; }}
                        .sxng-md-table .sxng-md-al-right {{ text-align: right; }}
                        .sxng-md-table .sxng-md-al-left {{ text-align: left; }}
                        .sxng-cursor {{
                            display: inline-block;
                            width: 0.6em;
                            height: 1.2em;
                            background: var(--color-result-link-visited-font, var(--color-result-link-font, #b48ead));
                            vertical-align: text-bottom;
                            animation: sxng-fade-pulse 1s ease-in-out infinite;
                            margin-right: 0.2rem;
                            border-radius: 2px;
                        }}
                        .sxng-chunk {{
                            opacity: 1;
                        }}
                        @media screen and (min-width: 50em) and (max-width: 79.75em) {{
                            .center-alignment-yes #main_results #answers.sxng-super-ai-overview-container {{
                                margin-inline-start: 3rem;
                            }}
                        }}
                        @media (min-width: 769px) {{
                            .sxng-chunk {{
                                animation: sxng-fade-in 0.3s ease-out;
                            }}
                        }}
                        /* Google's AI Overview sits flush on the page rather than
                           inside a card, so strip the chrome the theme puts on the
                           container. The sxng-super-ai-overview-container class is added
                           by our own script only when this box exists, so answer
                           cards from other plugins keep their background. */
                        /* Palette for the composer and title. Light values come from
                           the theme so light mode stays legible; the dark block below
                           overrides them with Google's AI Mode values. Declared at
                           :root rather than on the box: a value set on an element
                           beats an inherited one, so scoping the light values to the
                           box would also win over the dark :root block. */
                        :root {{
                            --sxng-title-color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72);
                            --sxng-title-icon: var(--sxng-title-color);
                            --sxng-field-bg: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.055);
                            --sxng-field-bg-hover: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.085);
                            --sxng-field-border: var(--color-result-border, #ddd);
                            --sxng-field-border-focus: var(--color-result-link-font, #000bbb);
                            --sxng-field-text: var(--color-base-font, #333);
                            --sxng-field-text-focus: var(--color-base-font, #333);
                            --sxng-field-muted: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.6);
                            --sxng-send-bg: var(--color-btn-background, #3050ff);
                            --sxng-send-bg-hover: var(--sxng-send-bg);
                            --sxng-send-fg: var(--color-btn-font, #fff);
                            /* Not named after one component: the soft surface tints the
                               table header and the blockquote, the hairline frames both. */
                            --sxng-surface-soft: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.06);
                            --sxng-surface-hover: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.045);
                            --sxng-hairline: var(--color-result-border, #ddd);
                            /* Show-more pill frame: a light blue rather than the grey
                               hairline, so the control reads as interactive rather than
                               as part of a table rule. Explicit per-theme hexes rather
                               than color-mix() so engines without it fall back to a
                               solid colour instead of dropping the border. */
                            --sxng-show-more-border: #b9cbff;
                            --sxng-show-more-border-hover: #8fabff;
                            /* User chat bubble. The border stays transparent so the
                               bubble is defined by its fill; a theme can outline it. */
                            --sxng-user-bg: rgba(48, 80, 255, 0.08);
                            --sxng-user-fg: var(--color-base-font, #333);
                                /* Edit affordance. Derived from the same --color-base-font-rgb
                                   ink the rest of the card uses, so the pencil tracks the
                                   theme's own ink rather than inventing a grey. One hover token:
                                   the pencil changes colour and nothing else, so there is no tint
                                   token and no lift token to keep in step. The hover ink
                                   intentionally resolves to the same link colour the action row's
                                   .sxng-btn:hover resolves to -- the buttons no longer share a
                                   class, so this is the one value worth matching by hand. */
                                --sxng-edit-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55);
                                --sxng-edit-hover-font: var(--color-result-link-font, #000bbb);
                                --sxng-edit-focus-ring: var(--color-result-link-font, #000bbb);
                                --sxng-edit-border: var(--color-result-link-font, #000bbb);
                                --sxng-edit-bg: var(--sxng-user-bg, rgba(48, 80, 255, 0.08));
                                --sxng-edit-text: var(--sxng-user-fg, var(--color-base-font, #333));
                                --sxng-edit-hint-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5);
                            /* Reasoning disclosure. Light values are derived from
                               --color-base-font-rgb so they track whatever the active
                               theme paints, and are declared per-theme (not inline in
                               the rules) so the two dark blocks can override each one. */
                            --sxng-thought-bg: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.045);
                            --sxng-thought-border: var(--color-result-border, #ddd);
                            --sxng-thought-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.82);
                            --sxng-thought-label: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72);
                            --sxng-thought-meta: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5);
                            --sxng-thought-divider: var(--color-result-border, #ddd);
                            --sxng-thought-summary-hover: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.06);
                            /* Sheen midpoint must be LIGHTER than the label or the sweep
                               reads as a smudge instead of motion. */
                            --sxng-thought-shimmer: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.28);
                            --sxng-thought-accent: var(--color-result-link-font, #000bbb);
                            /* Action timeline: the rail, the node ring, and the two muted greys the
                               rungs read in. Derived from the same --color-base-font-rgb the card uses,
                               so a theme that retints one retints the other; the dark blocks override
                               each one explicitly, as every token here does. */
                            --sxng-tl-rail: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.14);
                            --sxng-tl-node: var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5));
                            --sxng-tl-font: var(--sxng-thought-label, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                            --sxng-tl-meta: var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5));
                            /* Citation badge. Derives from the same --color-base-font-rgb
                               the rest of the card uses, so it tracks the theme's own ink
                               rather than inventing a grey that drifts in a custom theme. */
                            --sxng-cite-bg: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.055);
                            --sxng-cite-border: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.12);
                            --sxng-cite-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72);
                            --sxng-cite-hover: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.085);
                            --sxng-cite-font-hover: var(--color-base-font, #242424);
                            --sxng-cite-menu-bg: var(--color-base-background, #fff);
                            --sxng-cite-menu-border: var(--color-result-border, #ddd);
                            --sxng-cite-sep: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.08);
                            --sxng-cite-fav-bg: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.06);
                            --sxng-cite-domain-font: var(--color-result-link-font, #000bbb);
                            --sxng-cite-snip-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.68);
                        }}
                        /* Theme scope. The html element carries theme-dark/-black and
                           is outside @media, so these also win over the
                           prefers-color-scheme block the theme ships for theme-auto. */
                        :root.theme-dark, :root.theme-black {{
                            --sxng-title-color: #e8e8e8;
                            --sxng-title-icon: #7aacff;
                            --sxng-field-bg: #393b42;
                            --sxng-field-bg-hover: #3f414a;
                            --sxng-field-border: #464948;
                            --sxng-field-border-focus: #464948;
                            --sxng-field-text: #9ea0aa;
                            --sxng-field-text-focus: #e5e7ef;
                            --sxng-send-bg: #336ef3;
                            --sxng-send-bg-hover: #4477f2;
                            --sxng-send-fg: #e6e8f0;
                            --sxng-surface-soft: #2e3138;
                            --sxng-surface-hover: rgba(255, 255, 255, 0.05);
                            --sxng-hairline: #3d4048;
                            /* Show-more pill frame: a light blue rather than the grey
                               hairline, so the control reads as interactive rather than
                               as part of a table rule. Explicit per-theme hexes rather
                               than color-mix() so engines without it fall back to a
                               solid colour instead of dropping the border. */
                            --sxng-show-more-border: #4a6b9c;
                            --sxng-show-more-border-hover: #6f9ad8;
                            /* User chat bubble. The border stays transparent so the
                               bubble is defined by its fill; a theme can outline it. */
                            --sxng-user-bg: #2f3a52;
                            --sxng-user-fg: #dfe4f2;
                                /* Edit affordance. Derived from the same --color-base-font-rgb
                                   ink the rest of the card uses, so the pencil tracks the
                                   theme's own ink rather than inventing a grey. One hover token:
                                   the pencil changes colour and nothing else, so there is no tint
                                   token and no lift token to keep in step. The hover ink
                                   intentionally resolves to the same link colour the action row's
                                   .sxng-btn:hover resolves to -- the buttons no longer share a
                                   class, so this is the one value worth matching by hand. */
                                --sxng-edit-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55);
                                --sxng-edit-hover-font: var(--color-result-link-font, #000bbb);
                                --sxng-edit-focus-ring: var(--color-result-link-font, #000bbb);
                                --sxng-edit-border: var(--color-result-link-font, #000bbb);
                                --sxng-edit-bg: var(--sxng-user-bg, rgba(48, 80, 255, 0.08));
                                --sxng-edit-text: var(--sxng-user-fg, var(--color-base-font, #333));
                                --sxng-edit-hint-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5);
                            /* Reasoning disclosure, Google dark: a surface barely lifted
                               off the page, label kept low-contrast so the answer body
                               stays the loudest thing on screen. */
                            --sxng-thought-bg: #2a2c33;
                            --sxng-thought-border: #3d4048;
                            --sxng-thought-font: #b9bcc6;
                            --sxng-thought-label: #9ea0aa;
                            --sxng-thought-meta: #7d8089;
                            --sxng-thought-divider: #3d4048;
                            --sxng-thought-summary-hover: rgba(255, 255, 255, 0.055);
                            --sxng-thought-shimmer: #e8e8e8;
                            --sxng-thought-accent: #7aacff;
                            /* Action timeline. Explicit hexes, never color-mix(): this has to render the
                               same in a browser without color-mix support. */
                            --sxng-tl-rail: #3d4048;
                            --sxng-tl-node: #7d8089;
                            --sxng-tl-font: #9ea0aa;
                            --sxng-tl-meta: #7d8089;
                                /* Explicit hexes, never color-mix(): this has to render the
                                   same in a browser without color-mix support. */
                                --sxng-cite-bg: #2a2c33;
                                --sxng-cite-border: #3d4048;
                                --sxng-cite-font: #b9bcc6;
                                --sxng-cite-hover: #34363e;
                                --sxng-cite-font-hover: #e8e8e8;
                                /* Elevated, so lighter than the page rather than matching it:
                                   in dark themes the shadow alone does not read. */
                                --sxng-cite-menu-bg: #2f3239;
                                --sxng-cite-menu-border: #3d4048;
                                --sxng-cite-sep: #34363e;
                                --sxng-cite-fav-bg: #34363e;
                                --sxng-cite-domain-font: #7aacff;
                                --sxng-cite-snip-font: #9ea0aa;
                        }}
                        @media (prefers-color-scheme: dark) {{
                            :root.theme-auto {{
                                --sxng-title-color: #e8e8e8;
                                --sxng-title-icon: #7aacff;
                                --sxng-field-bg: #393b42;
                                --sxng-field-bg-hover: #3f414a;
                                --sxng-field-border: #464948;
                                --sxng-field-border-focus: #464948;
                                --sxng-field-text: #9ea0aa;
                                --sxng-field-text-focus: #e5e7ef;
                                --sxng-send-bg: #336ef3;
                                --sxng-send-bg-hover: #4477f2;
                                --sxng-send-fg: #e6e8f0;
                                --sxng-surface-soft: #2e3138;
                                --sxng-surface-hover: rgba(255, 255, 255, 0.05);
                                --sxng-hairline: #3d4048;
                                /* Show-more pill frame: a light blue rather than the grey
                                   hairline, so the control reads as interactive rather than
                                   as part of a table rule. Explicit per-theme hexes rather
                                   than color-mix() so engines without it fall back to a
                                   solid colour instead of dropping the border. */
                                --sxng-show-more-border: #4a6b9c;
                                --sxng-show-more-border-hover: #6f9ad8;
                                /* User chat bubble. The border stays transparent so the
                                   bubble is defined by its fill; a theme can outline it. */
                                --sxng-user-bg: #2f3a52;
                                --sxng-user-fg: #dfe4f2;
                                    /* Edit affordance. Derived from the same --color-base-font-rgb
                                       ink the rest of the card uses, so the pencil tracks the
                                       theme's own ink rather than inventing a grey. One hover token:
                                       the pencil changes colour and nothing else, so there is no tint
                                       token and no lift token to keep in step. The hover ink
                                       intentionally resolves to the same link colour the action row's
                                       .sxng-btn:hover resolves to -- the buttons no longer share a
                                       class, so this is the one value worth matching by hand. */
                                    --sxng-edit-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55);
                                    --sxng-edit-hover-font: var(--color-result-link-font, #000bbb);
                                    --sxng-edit-focus-ring: var(--color-result-link-font, #000bbb);
                                    --sxng-edit-border: var(--color-result-link-font, #000bbb);
                                    --sxng-edit-bg: var(--sxng-user-bg, rgba(48, 80, 255, 0.08));
                                    --sxng-edit-text: var(--sxng-user-fg, var(--color-base-font, #333));
                                    --sxng-edit-hint-font: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5);
                                /* Reasoning disclosure, Google dark: a surface barely
                                   lifted off the page, label kept low-contrast so the
                                   answer body stays the loudest thing on screen. */
                                --sxng-thought-bg: #2a2c33;
                                --sxng-thought-border: #3d4048;
                                --sxng-thought-font: #b9bcc6;
                                --sxng-thought-label: #9ea0aa;
                                --sxng-thought-meta: #7d8089;
                                --sxng-thought-divider: #3d4048;
                                --sxng-thought-summary-hover: rgba(255, 255, 255, 0.055);
                                --sxng-thought-shimmer: #e8e8e8;
                                --sxng-thought-accent: #7aacff;
                                /* Action timeline. Explicit hexes, never color-mix(): this has to render the
                                   same in a browser without color-mix support. */
                                --sxng-tl-rail: #3d4048;
                                --sxng-tl-node: #7d8089;
                                --sxng-tl-font: #9ea0aa;
                                --sxng-tl-meta: #7d8089;
                                    /* Explicit hexes, never color-mix(): this has to render the
                                       same in a browser without color-mix support. */
                                    --sxng-cite-bg: #2a2c33;
                                    --sxng-cite-border: #3d4048;
                                    --sxng-cite-font: #b9bcc6;
                                    --sxng-cite-hover: #34363e;
                                    --sxng-cite-font-hover: #e8e8e8;
                                    /* Elevated, so lighter than the page rather than matching it:
                                       in dark themes the shadow alone does not read. */
                                    --sxng-cite-menu-bg: #2f3239;
                                    --sxng-cite-menu-border: #3d4048;
                                    --sxng-cite-sep: #34363e;
                                    --sxng-cite-fav-bg: #34363e;
                                    --sxng-cite-domain-font: #7aacff;
                                    --sxng-cite-snip-font: #9ea0aa;
                            }}
                        }}
                        #answers.sxng-super-ai-overview-container {{
                            background: transparent;
                            border-radius: 0;
                            /* Matches .result exactly ("border-left:.2rem solid #0000;
                               padding:1rem"), so the answer body and composer start at
                               the same x-position as an organic result title. */
                            padding: 1rem 1rem 1rem 1.2rem;
                        }}
                        /* Flush text needs a divider or it bleeds into the organic
                           results underneath; Google separates them the same way.
                           Put it on the box, not the container, so no stray rule
                           is drawn while the answer is still hidden. */
                        #sxng-stream-box {{
                            margin: 0;
                            padding-bottom: 0.9rem;
                            border-bottom: 1px solid var(--color-result-border, #ddd);
                        }}
                        .sxng-title {{
                            display: flex;
                            align-items: center;
                            gap: 0.45rem;
                            margin: 0 0 0.6rem;
                            color: var(--sxng-title-color);
                            font-size: 0.95rem;
                            font-weight: 500;
                            letter-spacing: 0.01em;
                        }}
                        .sxng-title svg {{
                            width: 1.05rem;
                            height: 1.05rem;
                            flex: 0 0 auto;
                            /* Not currentColor: the star has its own tone and must
                               not track the label colour. */
                            fill: var(--sxng-title-icon);
                        }}
                        #sxng-answer-wrap {{ position: relative; }}
                        #sxng-answer-wrap.sxng-collapsed {{ max-height: 17.5rem; overflow: hidden; }}
                        .sxng-show-more-wrap {{
                            display: none; position: absolute; bottom: 0; left: 0; right: 0; height: 9rem;
                            /* The pill is full width, so the fade has to end exactly where
                               the pill starts: a transparent -> background gradient over
                               the whole band would leave a visible seam along the top of
                               the pill's own solid background. 43px = the pill's border box
                               (11+11 padding, 1.2 line-height on 0.9rem text, 2px border).
                               The band is deliberately tall: the fade is the only cue that
                               the answer continues, so it must read as a gradient and not a
                               hard cut. 144px band - 43px pill = ~101px of fade (was
                               ~29px at 4.5rem). The 12% transparent stop keeps the top of
                               the band fully clear so text does not start dimming too early. */
                            background: linear-gradient(to bottom,
                                        transparent 0%,
                                        transparent 12%,
                                        var(--color-base-background, #fff) calc(100% - 43px),
                                        var(--color-base-background, #fff) 100%);
                            align-items: flex-end; justify-content: flex-end; padding-bottom: 0;
                            /* The band floats over ~100px of answer text. Without this it
                               would swallow clicks and hover on that text (citations). */
                            pointer-events: none;
                        }}
                        .sxng-show-more-btn {{ pointer-events: auto; }}
                        #sxng-answer-wrap.sxng-collapsed.sxng-is-overflowing .sxng-show-more-wrap {{ display: flex; }}
                        .sxng-show-more-btn {{
                            /* Page font colour rather than the theme's link blue: at full
                               width this reads as a text row, not a small action chip. */
                            display: flex; align-items: center; justify-content: center; gap: 0.4rem;
                            width: 100%; box-sizing: border-box;
                            background: var(--color-base-background, #fff);
                            border: 1px solid var(--sxng-show-more-border, var(--sxng-hairline, #ddd));
                            /* Fully rounded ends, not a rounded rectangle: the pill is
                               full width, so a fixed 12px radius read as a rectangle
                               with soft corners. Any radius >= half the box height
                               renders as a true capsule, hence the huge value rather
                               than 50%. */
                            border-radius: 9999px; padding: 11px 15px; cursor: pointer;
                            color: var(--color-base-font, #444); font-size: 0.9rem; font-weight: 500;
                            font-family: inherit; line-height: 1.2; z-index: 10;
                        }}
                        .sxng-show-more-btn svg {{
                            width: 1.05em; height: 1.05em; flex: 0 0 auto;
                            /* Explicit token, not currentColor, so an inherited colour can
                               never repaint the chevron. */
                            fill: none; stroke: var(--color-base-font, #444);
                            stroke-width: 2; stroke-linecap: round; stroke-linejoin: round;
                        }}
                        .sxng-show-more-btn:hover, .sxng-show-more-btn:focus-visible {{
                            background: var(--sxng-surface-soft);
                            border-color: var(--sxng-show-more-border-hover, var(--color-base-font, #444));
                            outline: none;
                        }}
                        {interactive_css}
                    </style>
                    <div class="sxng-title" role="heading" aria-level="3">
                        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M12 2C12.9 7.5 14.5 9.1 22 12C14.5 14.9 12.9 16.5 12 22C11.1 16.5 9.5 14.9 2 12C9.5 9.1 11.1 7.5 12 2Z"/></svg>
                        <span>AI Overview</span>
                    </div>
                    <div id="sxng-answer-wrap" class="{collapsed_class}">
                        <p id="sxng-stream-data"><span class="sxng-cursor"></span></p>
                        {interactive_html}
                        <div class="sxng-show-more-wrap" onclick="document.getElementById('sxng-answer-wrap').classList.remove('sxng-collapsed'); this.style.display='none';">
                            <button class="sxng-show-more-btn"><span>Show more</span><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M5.5 9.25 12 15.75 18.5 9.25"/></svg></button>
                        </div>
                    </div>
                    <script>
                    {js_code}
                    </script>
                </article>
            '''
            search.result_container.answers.add(results.types.Answer(answer=Markup(html_payload)))
        except Exception as e:
            logger.error(f"{PLUGIN_NAME}: {e}")
        return results
