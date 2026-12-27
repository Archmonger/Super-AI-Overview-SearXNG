"""Self-directed web search: the native tool-call loop.

When the answer is thin the model may ask to search, and the search runs
through SearXNG itself rather than a third-party API. Tool calling is gated on
a probe against the configured endpoint, so a model that role-plays a tool
request is never trusted.
"""

import hashlib
import re

from . import logger
from .constants import PLUGIN_NAME
from .http import _post_chat_completion
from .reasoning import reasoning_request_body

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

WEB_SEARCH_TOOL_NAME = "web_search"

# Delimiters of a server-authored control span inside the answer stream. Built
# by concatenation, and matched by these same names on both sides, because a
# literal typed twice in two languages is a literal that drifts.
RESEARCH_OPEN_TOKEN = "[[" + "sxng_research" + "]]"
RESEARCH_CLOSE_TOKEN = "[[" + "/sxng_research" + "]]"
_RESEARCH_SPAN_RE = re.compile(
    re.escape(RESEARCH_OPEN_TOKEN) + r".*?" + re.escape(RESEARCH_CLOSE_TOKEN),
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
    f"TOOL: you may call `{WEB_SEARCH_TOOL_NAME}` to search this SearXNG instance. Use it "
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
    f"While `{WEB_SEARCH_TOOL_NAME}` is available, the reply 'Insufficient information to "
    "answer' is not permitted: search first, and only say what you could not "
    "establish after searching.\n"
    "Cite every claim with [n] using the numbers shown. Numbers continue across "
    "calls, so a source returned by a search is cited by the number it was "
    "given, not by restarting at 1."
)

# Appended as a final user turn when the loop runs out of rounds. Without it the
# last request is a transcript that ends with tool results and no instruction,
# which some routers read as an invitation to call the tool again -- and on the
# round that forbids the call, that leaves nothing to stream. Naming the limit in
# the sentence keeps the model from trying: it is told to answer from what it
# already has, not merely to answer.
FINAL_NUDGE = (
    "You have reached the search limit. Answer now, in full, from the "
    "sources already provided, citing each claim with its [n]. Do not "
    "call any tool."
)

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

    __slots__ = ("_request",)

    def __init__(self, request_obj):
        self._request = request_obj

    def _get_current_object(self):
        return self._request

    def __getattr__(self, name):
        # Reached only when normal lookup fails, including a lookup of _request
        # itself during construction or unpickling -- which would recurse forever.
        if name == "_request":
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
        return ""
    if RESEARCH_OPEN_TOKEN not in text and RESEARCH_CLOSE_TOKEN not in text:
        return text
    out = _RESEARCH_SPAN_RE.sub("", text)
    open_at = out.find(RESEARCH_OPEN_TOKEN)
    if open_at != -1:
        out = out[:open_at]
    return out.replace(RESEARCH_CLOSE_TOKEN, "")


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
    # No pass cap: excision can splice the characters around a removed token
    # into a fresh occurrence of it, so the number of passes a fixed point
    # needs is unbounded (a crafted title survives any fixed cap with a full
    # control token intact). Termination is still guaranteed -- every pass
    # that changes the string removes at least one token and so makes it
    # strictly shorter, and length is bounded below by zero.
    while True:
        cleaned = text.replace(RESEARCH_OPEN_TOKEN, "").replace(RESEARCH_CLOSE_TOKEN, "")
        if cleaned == text:
            return text
        text = cleaned


def _defang_sources(sources):
    """Same excision for the source rows, which carry remote strings."""
    clean = []
    for row in sources if isinstance(sources, list) else []:
        if not isinstance(row, dict):
            continue
        clean.append({k: defang_research_tokens(v) if isinstance(v, str) else v for k, v in row.items()})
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
    key = (
        plugin.endpoint_url,
        plugin.model,
        plugin.provider,
        hashlib.sha256((plugin.api_key or "").encode("utf-8")).hexdigest()[:16],
    )
    cached = _TOOL_SUPPORT_CACHE.get(key)
    if cached is not None:
        return cached

    supported = False
    try:
        payload = {
            "model": plugin.model,
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "What is the current population of Tokyo? You must "
                        "use the web_search tool to look it up before "
                        "answering; do not answer from memory."
                    ),
                }
            ],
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
    logger.info(f"{PLUGIN_NAME}: native tool calling {'supported' if supported else 'unavailable'} for {plugin.model}")
    return supported


def _normalise_search_query(raw):
    """Collapse whatever the model asked for into something worth searching.

    Models wrap queries in quotes, preface them with "Search for:", or hand back
    a whole sentence. None of that is a search query, and each variant costs an
    engine round-trip that will return nothing useful. Length is capped because
    an over-long query is a question, and questions are what got us here.
    """
    if not isinstance(raw, str):
        return ""
    query = raw.strip()
    for _ in range(2):
        query = query.strip()
        if len(query) >= 2 and query[0] == query[-1] and query[0] in ('"', "'", "`"):
            query = query[1:-1]
    # The separator after the prefix word is a colon or whitespace: the
    # docstring's own examples ("Search for:") are the colon form, and a
    # prefix that survives into the engine query costs a round-trip that
    # returns nothing useful.
    query = re.sub(
        r"^(?:please\s+)?(?:search(?:\s+the\s+web)?\s+for|look\s+up|find(?:\s+out)?(?:\s+about)?)(?:\s*:\s*|\s+)",
        "",
        query,
        flags=re.IGNORECASE,
    ).strip()
    query = re.sub(r"\s+", " ", query)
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
        from searx.query import RawTextQuery
        from searx.search import SearchWithPlugins
        from searx.search.models import SearchQuery
        from searx.webadapter import get_engineref_from_category_list

        preferences = getattr(request_obj, "preferences", None)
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
            category_list = ["general"] if "general" in engine_categories else sorted(engine_categories)[:1]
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
            lang=lang or "all",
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
            result_container = SearchWithPlugins(search_query, _CapturedRequest(request_obj), []).search()
            ordered = result_container.get_ordered_results()
            infoboxes_raw = getattr(result_container, "infoboxes", []) or []
            answers_raw = getattr(result_container, "answers", []) or []

        results, infoboxes, answers = plugin._parse_aux_results(ordered, infoboxes_raw, answers_raw)
    except Exception as exc:  # noqa: BLE001 -- a failed search is not a failed answer
        logger.warning(f"{PLUGIN_NAME}: self-search failed for {query!r}: {exc}")
        return None

    if exclude_urls:
        results = [r for r in results if (r.get("url") or "") not in exclude_urls]
    if not results:
        return None

    results = results[:WEB_SEARCH_RESULTS_PER_ROUND]
    context, urls = plugin._assemble_context(results, infoboxes, answers, offset)
    if not context or not urls:
        return None
    sources = plugin._citation_sources(results[: len(urls)])
    return context, sources, len(urls)
