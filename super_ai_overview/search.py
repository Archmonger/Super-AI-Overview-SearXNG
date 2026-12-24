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
    CITATION_HELPER_JS,
    FRONTEND_JS_TEMPLATE,
    INTERACTIVE_CSS,
    INTERACTIVE_HTML,
    INTERACTIVE_JS,
)
from .constants import PLUGIN_NAME
from .research import RESEARCH_CLOSE_TOKEN, RESEARCH_OPEN_TOKEN

if typing.TYPE_CHECKING:
    from searx.extended_types import SXNG_Request
    from searx.search import SearchWithPlugins

class SearchMixin:
    """Turns engine results into an answer card and its citation metadata."""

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
            
            # One-pass template fill. The old chain of .replace() calls let each
            # later step rewrite token-like text inside values already substituted:
            # a result whose title carries the literal "__JS_Q__" (engine-controlled
            # page metadata) corrupted the JSON string it had been embedded into,
            # and the whole inline script died on a syntax error. A single regex
            # pass with a literal lookup table never rescans substituted values,
            # so result metadata stays verbatim inside the delivered JS.
            # The citation helper carries its own quoted "__CITE_REASON__"
            # placeholder (citation_helper.py) that the template itself does not
            # contain, so it is filled before injection -- the single pass must
            # not see (and must not rewrite) anything inside the values it
            # substitutes.
            cite_helper_js = CITATION_HELPER_JS.replace('"__CITE_REASON__"', js_cite_reason)
            js_tokens = {
                "__IS_INTERACTIVE__": 'true' if is_interactive else 'false',
                "__TK__": js_tk,
                "__SCRIPT_ROOT__": js_script_root,
                "__CITATION_HELPER_JS__": cite_helper_js,
                "__HIDE_NATIVE_JS__": hide_native_js,
                "__INTERACTIVE_JS_INIT__": interactive_js_init,
                "__STREAM_FN_SIG__": stream_fn_sig,
                "__STREAM_Q__": stream_q,
                "__STREAM_BODY__": ', ' + stream_body if stream_body else '',
                "__INTERACTIVE_JS_COMPLETE__": interactive_js_complete,
                "__JS_LANG__": js_lang,
                "__JS_URLS__": js_urls,
                "__JS_SOURCES__": js_sources,
                "__RESEARCH_OPEN__": json.dumps(RESEARCH_OPEN_TOKEN),
                "__RESEARCH_CLOSE__": json.dumps(RESEARCH_CLOSE_TOKEN),
                "__B64_CONTEXT__": js_b64_context,
                "__JS_Q__": js_q,
            }
            js_code = re.sub(
                '|'.join(re.escape(t) for t in sorted(js_tokens, key=len, reverse=True)),
                lambda m: js_tokens[m.group(0)],
                FRONTEND_JS_TEMPLATE,
            )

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
                            /* Must be visibly different from --sxng-field-border:
                               .sxng-input:focus removes the UA outline, so this
                               border swap IS the focus indicator (WCAG 2.4.7 --
                               identical values once made dark-theme keyboard
                               focus invisible). Same accent blue the title icon
                               and the reasoning dot use. */
                            --sxng-field-border-focus: #7aacff;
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
                                /* Differs from the resting border on purpose: this
                                   swap is the dark-theme focus indicator (WCAG
                                   2.4.7), matching the theme-dark block above. */
                                --sxng-field-border-focus: #7aacff;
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
