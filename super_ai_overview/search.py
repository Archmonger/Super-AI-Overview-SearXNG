"""Search-result post-processing: context assembly and the answer card."""

import base64
import hashlib
import hmac
import json
import re
import time
import typing
from urllib.parse import urlparse

from flask import request
from markupsafe import Markup
from searx.result_types import EngineResults

from . import logger
from .assets import (
    CARD_CSS,
    CARD_HTML_TEMPLATE,
    CITATION_HELPER_JS,
    FRONTEND_JS_TEMPLATE,
    HIDE_NATIVE_JS,
    INTERACTIVE_CSS,
    INTERACTIVE_HTML,
    INTERACTIVE_JS,
    STREAM_BODY,
)
from .constants import PLUGIN_NAME
from .research import RESEARCH_CLOSE_TOKEN, RESEARCH_OPEN_TOKEN

if typing.TYPE_CHECKING:
    from searx.extended_types import SXNG_Request
    from searx.search import SearchWithPlugins


def _fill_template(template: str, tokens: dict[str, str]) -> str:
    """Substitute literal tokens in one pass without rescanning injected values."""
    token_re = "|".join(re.escape(token) for token in sorted(tokens, key=len, reverse=True))
    return re.sub(token_re, lambda match: tokens[match.group(0)], template)


class SearchMixin:
    """Turns engine results into an answer card and its citation metadata."""

    max_results_in_context: int
    log: typing.Any
    question_mark_required: bool
    active: bool
    api_key: str
    allowed_tabs: set[str]
    secret: str

    def _parse_aux_results(self, raw_results, raw_infoboxes, raw_answers):
        results = []
        limit = self.max_results_in_context
        for r in raw_results[:limit]:
            # MainResult (attribute access) and LegacyResult (dict access)
            if hasattr(r, "title"):
                results.append(
                    {
                        "title": getattr(r, "title", ""),
                        "content": getattr(r, "content", ""),
                        "url": getattr(r, "url", ""),
                        "publishedDate": getattr(r, "publishedDate", ""),
                    }
                )
            else:
                # Legacy dictionary-style access
                results.append(
                    {
                        "title": r.get("title", ""),
                        "content": r.get("content", ""),
                        "url": r.get("url", ""),
                        "publishedDate": r.get("publishedDate", ""),
                    }
                )

        # SearXNG already merges infoboxes by ID, use first
        infoboxes = []
        for ib in raw_infoboxes[:1]:
            infoboxes.append(
                {
                    "name": ib.get("infobox", "") or ib.get("title", ""),
                    "content": str(ib.get("content") or "")[:2000],
                    "attributes": ib.get("attributes", []),
                }
            )

        answers = []
        for a in list(raw_answers)[:2]:
            ans_text = ""
            if hasattr(a, "answer") and isinstance(getattr(a, "answer", None), str):
                ans_text = a.answer
            elif isinstance(a, dict) and a.get("answer"):
                ans_text = str(a["answer"])
            if ans_text and 'id="sxng-stream-box"' not in ans_text and not ans_text.strip().startswith("<"):
                answers.append(ans_text)

        return results, infoboxes, answers

    def _assemble_context(self, clean_results, infoboxes, answers, offset=0) -> tuple[str, list]:
        """Builds context string from normalized search data. Returns (context_str, urls)."""
        context_parts = []
        result_urls = []

        knowledge_graph_lines = []
        for ib in infoboxes:
            ib_name = ib.get("name", "") or ib.get("infobox", "") or ib.get("title", "")
            ib_content = str(ib.get("content", "")).replace("\n", " ").strip()

            if ib_name:
                parts = [f"INFOBOX [{ib_name}]:"]
                if ib_content:
                    parts.append(ib_content)
                for attr in ib.get("attributes", []):
                    attr_label = attr.get("label", "")
                    attr_value = attr.get("value", "")
                    if attr_label and attr_value:
                        parts.append(f"  {attr_label}: {attr_value}")

                knowledge_graph_lines.append(" ".join(parts) if len(parts) == 2 else "\n".join(parts))

        for ans_text in answers:
            if ans_text and not str(ans_text).startswith("<"):
                knowledge_graph_lines.append(f"ANSWER: {str(ans_text)[:300]}")

        if knowledge_graph_lines:
            context_parts.append("KNOWLEDGE GRAPH:\n" + "\n".join(knowledge_graph_lines))

        source_lines = []
        for i, r in enumerate(clean_results[: self.max_results_in_context]):
            url = r.get("url", "")
            result_urls.append(url)
            domain = urlparse(url).netloc.replace("www.", "")
            date_str = f" ({r.get('publishedDate')})" if r.get("publishedDate") else ""
            title = r.get("title", "").replace("\n", " ").strip()
            content = str(r.get("content", "")).replace("\n", " ").strip()[:800]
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
        ("SearxEngineCaptchaException", "CAPTCHA"),
        ("SearxEngineTooManyRequestsException", "HTTP 429"),
        ("SearxEngineAccessDeniedException", "HTTP 403"),
        ("SearxEngineAPIException", "API error"),
        ("SearxEngineTimeoutException", "timeout"),
        ("SearxEngineConnectionException", "connection error"),
        ("SearxEngineResponseException", "bad response"),
        ("timeout", "timeout"),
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
        container = getattr(search, "result_container", None)
        failed = getattr(container, "unresponsive_engines", None) or ()
        parts = []
        for entry in failed:
            try:
                name, error_type = entry[0], entry[1]
            except (IndexError, TypeError):
                continue
            label = ""
            for needle, human in self._ENGINE_FAILURE_LABELS:
                if needle in error_type:
                    label = human
                    break
            if not label:
                # Unknown failure: keep the tail of the class name rather than
                # dropping the engine, so a new exception type still surfaces.
                label = error_type.rsplit(".", 1)[-1] or "error"
            parts.append(f"{name}: {label}")
        if not parts:
            return ""
        reason = ", ".join(sorted(parts))
        if len(reason) > self._ENGINE_FAILURE_CHARS:
            reason = reason[: self._ENGINE_FAILURE_CHARS - 1].rstrip(" ,") + "\u2026"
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
            return ""
        try:
            import urllib.parse

            from flask import url_for
            from searx.favicons import proxy as fav_proxy
            from searx.webutils import new_hmac

            cfg = getattr(fav_proxy, "CFG", None)
            if cfg is None:
                return ""
            resolver = ""
            if request is not None and getattr(request, "preferences", None) is not None:
                resolver = request.preferences.get_value("favicon_resolver") or ""
            if not resolver or resolver not in cfg.resolver_map:
                return ""
            sig = new_hmac(cfg.secret_key, authority.encode())
            query = urllib.parse.urlencode({"authority": authority, "h": sig})
            return f"{url_for('favicon_proxy')}?{query}"
        except Exception as exc:  # noqa: BLE001 - metadata is an enhancement
            self.log.debug("%s: favicon url for %s failed: %s", PLUGIN_NAME, authority, exc)
            return ""

    def _citation_sources(self, results):
        """Per-source display metadata, index-parallel with the citation urls.

        Keys are short because this is serialised into every search page:
        u=url, t=title, s=snippet, f=favicon proxy url.
        """
        sources = []
        for r in results:
            url = r.get("url", "") or ""
            title = str(r.get("title", "") or "").replace("\n", " ").strip()
            content = str(r.get("content", "") or "").replace("\n", " ").strip()
            try:
                authority = urlparse(url).netloc
            except ValueError:
                authority = ""
            sources.append(
                {
                    "u": url,
                    "t": title[:120],
                    "s": content[: self.CITATION_SNIPPET_CHARS],
                    "f": self._favicon_proxy_url(authority.replace("www.", "")),
                }
            )
        return sources

    def post_search(self, request: "SXNG_Request", search: "SearchWithPlugins") -> EngineResults:
        results = EngineResults()
        try:
            if request and hasattr(request, "headers") and request.headers.get("X-Super-AI-Overview-Auxiliary"):
                return results

            if request and request.form.get("format", "html") != "html":
                return results

            if self.question_mark_required and "?" not in search.search_query.query:
                return results

            current_tabs = set(search.search_query.categories)
            if not current_tabs:
                current_tabs = {"general"}

            if (
                not self.active
                or not self.api_key
                or search.search_query.pageno > 1
                or not self.allowed_tabs.intersection(current_tabs)
            ):
                return results

            raw_results = search.result_container.get_ordered_results()
            raw_infoboxes = getattr(search.result_container, "infoboxes", [])
            raw_answers = getattr(search.result_container, "answers", [])

            clean_results, infoboxes, answers = self._parse_aux_results(raw_results, raw_infoboxes, raw_answers)
            context_str, _ = self._assemble_context(clean_results, infoboxes, answers)

            ts = str(int(time.time()))
            q_clean = search.search_query.query.strip()
            lang = search.search_query.lang
            sig = hmac.new(self.secret.encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()
            tk = f"{ts}.{sig}"

            # XSS blocking
            def safe_json(value):
                return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")

            b64_context = base64.b64encode(context_str.encode("utf-8")).decode("utf-8")
            total_context_count = self.max_results_in_context

            # One slice feeds both lists: raw_urls and js_sources are built from the
            # same array in the same order, so sources[i] describes urls[i] by
            # construction rather than by two code paths agreeing to count alike.
            # (Python comments: this file is compiled by CPython, not by node.)
            context_results = clean_results[:total_context_count]
            raw_urls = [r.get("url", "") for r in context_results]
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
            js_script_root = safe_json((request.script_root if request else "").rstrip("/"))

            # Interactive mode is unconditional now: the composer, copy button
            # and expand control are the product, and shipping them disabled left
            # a second, never-exercised copy of every answer surface. The name
            # stays as a constant because the templates branch on it; those
            # branches are now dead by construction.
            is_interactive = True
            collapsed_class = "sxng-collapsed" if getattr(self, "collapsed", True) else ""
            hide_native = getattr(self, "hide_native_answers", True)

            hide_native_js = HIDE_NATIVE_JS if hide_native else ""

            interactive_css = INTERACTIVE_CSS if is_interactive else ""
            interactive_html = INTERACTIVE_HTML if is_interactive else ""
            interactive_js_init = INTERACTIVE_JS if is_interactive else ""

            # Reveal through the helper, not by setting display directly: the row is
            # inside the clipping box, so showing it can itself create overflow that
            # the Show more pill has to be re-offered for.
            interactive_js_complete = "revealInteractiveRow();" if is_interactive else ""
            stream_fn_sig = "async function startStream(overrideQ = null, prevAnswer = null, auxContext = null)"
            stream_q = "overrideQ || q_init" if is_interactive else "q_init"
            stream_body = STREAM_BODY.strip() if is_interactive else ""

            # One-pass template fill. The old chain of .replace() calls let each
            # later step rewrite token-like text inside values already substituted:
            # a result whose title carries the literal "__JS_Q__" (engine-controlled
            # page metadata) corrupted the JSON string it had been embedded into,
            # and the whole inline script died on a syntax error. A single regex
            # pass with a literal lookup table never rescans substituted values,
            # so result metadata stays verbatim inside the delivered JS.
            # The citation helper carries its own quoted "__CITE_REASON__"
            # placeholder (assets/citation_helper.js) that the template itself does not
            # contain, so it is filled before injection -- the single pass must
            # not see (and must not rewrite) anything inside the values it
            # substitutes.
            cite_helper_js = CITATION_HELPER_JS.replace('"__CITE_REASON__"', js_cite_reason)
            js_tokens: dict[str, str] = {
                "__IS_INTERACTIVE__": "true" if is_interactive else "false",
                "__TK__": js_tk,
                "__SCRIPT_ROOT__": js_script_root,
                "__CITATION_HELPER_JS__": cite_helper_js,
                "__HIDE_NATIVE_JS__": hide_native_js,
                "__INTERACTIVE_JS_INIT__": interactive_js_init,
                "__STREAM_FN_SIG__": stream_fn_sig,
                "__STREAM_Q__": stream_q,
                "__STREAM_BODY__": ", " + stream_body if stream_body else "",
                "__INTERACTIVE_JS_COMPLETE__": interactive_js_complete,
                "__JS_LANG__": js_lang,
                "__JS_URLS__": js_urls,
                "__JS_SOURCES__": js_sources,
                "__RESEARCH_OPEN__": json.dumps(RESEARCH_OPEN_TOKEN),
                "__RESEARCH_CLOSE__": json.dumps(RESEARCH_CLOSE_TOKEN),
                "__B64_CONTEXT__": js_b64_context,
                "__JS_Q__": js_q,
            }
            js_code = _fill_template(FRONTEND_JS_TEMPLATE, js_tokens)

            card_tokens: dict[str, str] = {
                "__CARD_CSS__": CARD_CSS,
                "__INTERACTIVE_CSS__": interactive_css,
                "__INTERACTIVE_HTML__": interactive_html,
                "__COLLAPSED_CLASS__": collapsed_class,
                "__JS_CODE__": js_code,
            }
            html_payload = _fill_template(CARD_HTML_TEMPLATE, card_tokens)
            search.result_container.answers.add(
                results.types.Answer(answer=Markup(html_payload))  # noqa: S704 - trusted card template
            )
        except Exception as e:  # noqa: BLE001 - answer-card rendering must never break search
            logger.error(f"{PLUGIN_NAME}: {e}")
        return results
