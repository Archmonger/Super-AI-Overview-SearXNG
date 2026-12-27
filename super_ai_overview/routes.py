"""The plugin's HTTP routes, registered from ``init``."""

import codecs
import hashlib
import hmac
import json
import re
import time
import typing

from flask import Response, abort, jsonify, request

from . import logger
from .cache import AnswerCache
from .constants import (
    PLUGIN_NAME,
    STREAM_CHUNK_SIZE,
    SYSTEM_PROMPT,
    TOKEN_EXPIRY_SEC,
)
from .http import _get_streaming_connection
from .reasoning import (
    REASONING_CLOSE_TOKEN,
    REASONING_OPEN_TOKEN,
    THINKING_COOKIE,
    reasoning_request_body,
    resolve_thinking_effort,
    strip_reasoning_spans,
)
from .research import (
    FINAL_NUDGE,
    RESEARCH_CLOSE_TOKEN,
    RESEARCH_OPEN_TOKEN,
    WEB_SEARCH_BUDGET_SEC,
    WEB_SEARCH_MAX_ROUNDS_CAP,
    WEB_SEARCH_SYSTEM_NOTE,
    WEB_SEARCH_TOOL_NAME,
    WEB_SEARCH_TOOL_SCHEMA,
    _defang_sources,
    _normalise_search_query,
    _run_self_search,
    _tool_support,
    defang_research_tokens,
    strip_research_spans,
)


class RoutesMixin:
    """Registers the answer, stream, cache and auxiliary-search routes."""

    provider: str
    endpoint_url: str
    secret: str
    api_key: str
    cache: AnswerCache
    model: str
    max_tokens: int
    temperature: float
    extra_body: dict[str, typing.Any]
    self_web_search: bool
    max_search_calls: int
    thinking_effort: str
    is_gemini: bool
    _inject_thinking_preference: typing.Callable[..., typing.Any]
    _parse_aux_results: typing.Callable[..., typing.Any]
    _assemble_context: typing.Callable[..., typing.Any]
    _citation_sources: typing.Callable[..., typing.Any]

    def init(self, app):
        if not self.provider:
            return None

        # SearXNG has no plugin API for custom preference controls, so the
        # thinking toggle is injected into the rendered /preferences page.
        app.after_request(self._inject_thinking_preference)

        @app.route("/super-ai-overview/cached-answer", methods=["GET"])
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
            token = request.args.get("tk", "")
            try:
                ts, sig = token.rsplit(".", 1)
                expected = hmac.new(self.secret.encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or (time.time() - float(ts)) > TOKEN_EXPIRY_SEC:
                    abort(403)
            except (ValueError, KeyError, AttributeError):
                abort(403)

            q = (request.args.get("q") or "").strip()
            lang = request.args.get("lang", "all")
            if not q:
                abort(404)

            entry = self.cache.get(q, lang)
            if not entry:
                abort(404)
            entry = typing.cast(dict[str, typing.Any], entry)

            resp = jsonify(
                {
                    "answer": entry["answer"],
                    "created_at": entry["created_at"],
                    "age_sec": round(entry["age_sec"], 1),
                }
            )
            # Private and non-storable: the answer is per-instance, not per
            # user, so a shared server cache is fine, but a browser cache must
            # not become the thing that decides whether regeneration is
            # reachable.
            resp.headers["Cache-Control"] = "private, no-store"
            resp.headers["X-Super-AI-Overview-Cache"] = "hit"
            return resp

        @app.route("/super-ai-overview/auxiliary-search", methods=["POST"])
        def super_ai_overview_auxiliary_search():
            if not self.api_key:
                abort(403)

            data = request.json or {}
            token = data.get("tk", "")

            # Token access control
            try:
                ts, sig = token.rsplit(".", 1)
                expected = hmac.new(self.secret.encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or (time.time() - float(ts)) > TOKEN_EXPIRY_SEC:
                    abort(403)
            except (ValueError, KeyError, AttributeError):
                abort(403)
            try:
                # The .strip() used to run OUTSIDE this try, so a non-string
                # query escaped as a generic 500 with no JSON envelope and no
                # log line. The bundled frontend always synthesizes a string,
                # so this only fires for malformed clients: validate first and
                # reject as a client error in the route's own envelope shape,
                # inside the try/log boundary like every other failure mode.
                raw_query = data.get("query", "")
                if not isinstance(raw_query, str):
                    logger.error(
                        f"{PLUGIN_NAME}: Aux search failed: query must be a string, got {type(raw_query).__name__}"
                    )
                    return jsonify({"results": [], "error": "Search failed"}), 400
                query = raw_query.strip()
                lang = data.get("lang", "all")
                categories = data.get("categories", "general")
                offset = data.get("offset", 0)
                if not query:
                    return jsonify({"results": []})

                from searx.query import RawTextQuery
                from searx.search import SearchWithPlugins
                from searx.search.models import SearchQuery
                from searx.webadapter import get_engineref_from_category_list

                preferences = getattr(request, "preferences", None)
                disabled_engines = preferences.engines.get_disabled() if preferences else []
                rtq = RawTextQuery(query, disabled_engines)
                if isinstance(categories, str):
                    category_list = [c.strip() for c in categories.split(",") if c.strip()]
                else:
                    category_list = categories or ["general"]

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
                raw_infoboxes = getattr(result_container, "infoboxes", [])
                raw_answers = getattr(result_container, "answers", [])

                results, infoboxes, answers = self._parse_aux_results(raw_results, raw_infoboxes, raw_answers)

                context_str, new_urls = self._assemble_context(results, infoboxes, answers, offset)

                return jsonify(
                    {
                        "context": context_str,
                        "new_urls": new_urls,
                        # Same builder as the first page, so a follow-up's citations
                        # carry snippets too.
                        "new_sources": self._citation_sources(results[: len(new_urls)]),
                        "results": results,
                        "infoboxes": infoboxes,
                        "answers": answers,
                        "query": query,
                    }
                )

            except Exception as e:  # noqa: BLE001 - auxiliary search reports its own boundary
                logger.error(f"{PLUGIN_NAME}: Aux search failed: {e}")
                return jsonify({"results": [], "error": "Search failed"}), 500

        @app.route("/super-ai-overview/stream", methods=["POST"])
        def handle_super_ai_overview_stream():
            data = request.json or {}

            token = data.get("tk", "")
            q = data.get("q", "")
            lang = data.get("lang", "all")

            try:
                ts, sig = token.rsplit(".", 1)
                expected = hmac.new(self.secret.encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()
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
            except Exception:  # noqa: BLE001 - fall back when no request context exists
                captured_request = None
            searched_urls = data.get("urls")
            if not isinstance(searched_urls, list):
                searched_urls = []

            # The token check above validates tk only. Everything below treats
            # q/context/prev_answer as strings (slice, re.findall, strip), so a
            # hand-crafted body carrying another type would crash the handler as
            # an unhandled 500. The bundled frontend always sends strings or
            # omits the fields; null is coerced to '' for context/prev_answer
            # (a null q is rejected), so this only fires for malformed clients:
            # reject as a client error in the same plain-400 shape as the
            # missing-key response below.
            context_text = data.get("context")
            prev_answer = data.get("prev_answer")
            if context_text is None:
                context_text = ""
            if prev_answer is None:
                prev_answer = ""
            for _field, _value in (("q", q), ("context", context_text), ("prev_answer", prev_answer)):
                if not isinstance(_value, str):
                    logger.warning(f"{PLUGIN_NAME}: stream rejected non-string field: {_field}")
                    return Response(f"Invalid request: {_field} must be a string", status=400)
            prev_answer = prev_answer[-4000:]
            # Written by whichever provider generator runs.  The cache needs it
            # because "the stream ended" is not the same as "the answer is
            # whole": a response cut off at the token limit ends just as
            # quietly as one that finished, and storing the cut version would
            # replay it for days.  A dict is mutated rather than rebound so the
            # generators keep their closure on it.
            stream_status: dict[str, str | None] = {"finish_reason": None}

            # Per-visitor thinking preference, resolved once, and it decides one
            # thing only: what to ask the upstream for. It deliberately does NOT
            # decide whether the answer takes part in the shared cache -- an
            # earlier build let it do that too, and the result was that turning
            # the control on silently disabled the cache for that visitor for
            # every question they ever asked again. See AnswerCache.get/put.
            #
            # Plain local: nothing rebinds it, so closure reads are safe (unlike
            # stream_status, which the generators must mutate).
            thinking_effort = resolve_thinking_effort(request.cookies.get(THINKING_COOKIE), self.thinking_effort)

            if not self.api_key:
                return Response("Missing API key or query", status=400)

            today = time.strftime("%Y-%m-%d")
            lang_instruction = f" Respond in {lang}." if lang not in ("all", "auto") else ""

            # The date and the language are appended per request; they are the
            # only parts that vary, and the prompt above is a constant so it can
            # be read in one place.
            SYSTEM = f"{SYSTEM_PROMPT} Today is {today}.{lang_instruction}"
            max_source_idx = 0
            if context_text:
                indices = re.findall(r"\[(\d+)\]", context_text)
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
                "If sources and general knowledge are insufficient, respond with 'Insufficient information to answer.'",
            ]

            if q == "Continue":
                task = "CONTINUE: Pick up exactly where previous answer stopped. No repetition. Seamless flow."
            elif prev_answer:
                task = "FOLLOW-UP: Address the new question using prior context. Prioritize the new query."
            else:
                task = "ANSWER FIRST: Lead with the direct answer. No preamble, no context-setting."

            grounding = (
                "GROUNDING: KNOWLEDGE GRAPH > SOURCES."
                if context_text
                else "GROUNDING: No sources available. Use general knowledge and cite as [*] which means based on general knowledge."
            )
            history_rule = (
                "HISTORY: Refer to prior exchange for context. Ideally, do not repeat any claims."
                if prev_answer
                else None
            )

            instructions = [task, *CORE_RULES, grounding]
            if history_rule:
                instructions.append(history_rule)

            numbered_instructions = "\n".join(f"{i + 1}. {r}" for i, r in enumerate(instructions))
            system_message = f"""{SYSTEM}

<CORE_DIRECTIVES>
{numbered_instructions}
</CORE_DIRECTIVES>"""
            user_message = f"""<GROUNDING_SOURCES>
{context_text or "None."}
</GROUNDING_SOURCES>

<HISTORY>
{prev_answer or "None."}
</HISTORY>

<USER_QUERY>{q}</USER_QUERY>"""

            def stream_gemini():
                if "?" in self.endpoint_url:
                    url = f"{self.endpoint_url}&key={self.api_key}"
                else:
                    url = f"{self.endpoint_url}?key={self.api_key}"

                conn = None
                try:
                    conn, path = _get_streaming_connection(url)
                    payload = json.dumps(
                        {
                            "systemInstruction": {"parts": [{"text": system_message}]},
                            "contents": [{"parts": [{"text": user_message}]}],
                            "generationConfig": {
                                "maxOutputTokens": min(self.max_tokens * 4, 8192),
                                "temperature": self.temperature,
                            },
                        }
                    )
                    conn.request(
                        "POST", path, body=payload.encode("utf-8"), headers={"Content-Type": "application/json"}
                    )
                    res = conn.getresponse()

                    if res.status != 200:
                        body = res.read(2048).decode("utf-8", errors="replace")[:500]
                        logger.error(f"{PLUGIN_NAME}: Gemini API {res.status}: {body}")
                        yield f"\n⚠️ API error {res.status}. Check server logs.\n"
                        return

                    decoder = json.JSONDecoder()
                    utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                    buffer = ""
                    while True:
                        chunk = res.read(STREAM_CHUNK_SIZE)
                        if not chunk:
                            buffer += utf8_decoder.decode(b"", final=True)
                            break
                        buffer += utf8_decoder.decode(chunk)
                        while buffer:
                            buffer = buffer.lstrip()
                            if buffer.startswith(("[", ",", "]")):
                                buffer = buffer[1:].lstrip()

                            if not buffer:
                                break
                            try:
                                obj, idx = decoder.raw_decode(buffer)
                                items = obj if isinstance(obj, list) else [obj]
                                for item in items:
                                    if not isinstance(item, dict):
                                        continue

                                    if "promptFeedback" in item and item["promptFeedback"].get("blockReason"):
                                        yield f"\n⚠️ Gemini blocked prompt. Reason: {item['promptFeedback']['blockReason']}\n"
                                        return

                                    candidates = item.get("candidates")
                                    if not isinstance(candidates, list) or len(candidates) == 0:
                                        continue

                                    first_candidate = candidates[0]
                                    if not isinstance(first_candidate, dict):
                                        continue

                                    gfr = first_candidate.get("finishReason")
                                    if isinstance(gfr, str) and gfr:
                                        stream_status["finish_reason"] = gfr

                                    if first_candidate.get("finishReason") == "SAFETY":
                                        yield "\n⚠️ Gemini stopped generation due to safety filters.\n"
                                        return

                                    content = first_candidate.get("content")
                                    if not isinstance(content, dict):
                                        continue

                                    parts = content.get("parts")
                                    if not isinstance(parts, list) or len(parts) == 0:
                                        continue

                                    first_part = parts[0]
                                    if isinstance(first_part, dict):
                                        text = first_part.get("text")
                                        if text and isinstance(text, str):
                                            yield text

                                buffer = buffer[idx:]
                            except json.JSONDecodeError:
                                break
                            except Exception as parse_err:  # noqa: BLE001 - skip one malformed chunk
                                logger.debug(f"{PLUGIN_NAME}: Ignored malformed Gemini chunk. Error: {parse_err}")
                                break
                except Exception as e:  # noqa: BLE001 - stream boundary reports the failure
                    logger.error(f"{PLUGIN_NAME}: Gemini stream error: {e}")
                    yield f"\n⚠️ Connection Error: {e}\n"
                finally:
                    if conn:
                        conn.close()

            def _openai_once(messages, tool_out, tool_mode):
                conn = None
                try:
                    conn, path = _get_streaming_connection(self.endpoint_url)
                    body = {
                        "model": self.model,
                        "messages": messages,
                        "stream": True,
                        "max_tokens": self.max_tokens,
                        "temperature": self.temperature,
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
                        "X-Title": "SearXNG",
                    }
                    if self.provider == "azure":
                        headers["api-key"] = self.api_key
                    else:
                        headers["Authorization"] = f"Bearer {self.api_key}"
                    conn.request("POST", path, body=payload.encode("utf-8"), headers=headers)
                    res = conn.getresponse()

                    if res.status != 200:
                        error_body = res.read(2048).decode("utf-8", errors="replace")[:500]
                        logger.error(f"{PLUGIN_NAME}: {self.provider} API {res.status}: {error_body}")
                        yield f"\n⚠️ API error {res.status}. Check server logs.\n"
                        return

                    decoder = json.JSONDecoder()
                    tool_calls: dict[int, dict[str, str]] = {}
                    in_reasoning_block = False

                    while True:
                        line_bytes = res.readline()
                        if not line_bytes:
                            break

                        line = line_bytes.decode("utf-8", errors="replace").strip()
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
                                    err_msg = (
                                        obj["error"].get("message", str(obj["error"]))
                                        if isinstance(obj["error"], dict)
                                        else str(obj["error"])
                                    )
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
                            except Exception as parse_err:  # noqa: BLE001 - skip one malformed chunk
                                logger.debug(f"{PLUGIN_NAME}: Ignored malformed OpenAI chunk. Error: {parse_err}")

                    tool_out["calls"] = tool_calls
                    if in_reasoning_block:
                        yield "\n" + REASONING_CLOSE_TOKEN + "\n\n"
                except Exception as e:  # noqa: BLE001 - stream boundary reports the failure
                    logger.error(f"{PLUGIN_NAME}: {self.provider} stream error: {e}")
                    yield f"\n⚠️ Connection Error: {e}\n"
                finally:
                    if conn:
                        conn.close()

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
                messages: list[dict[str, typing.Any]] = [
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
                    asked_final = [*messages, {"role": "user", "content": FINAL_NUDGE}]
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
                    if searches_run >= self.max_search_calls or rounds >= WEB_SEARCH_MAX_ROUNDS_CAP:
                        yield from final_answer()
                        return

                    tool_out: dict[str, typing.Any] = {}
                    yield from _openai_once(messages, tool_out, "auto")

                    calls = tool_out.get("calls") or {}
                    if not calls:
                        return

                    ordered: list[dict[str, typing.Any]] = []
                    for key in sorted(calls):
                        call = calls[key]
                        name = (call.get("name") or "").strip()
                        if not name:
                            continue
                        ordered.append(
                            {
                                "id": call.get("id") or f"call_{rounds}_{key}",
                                "type": "function",
                                "function": {"name": name, "arguments": call.get("arguments") or "{}"},
                            }
                        )
                    if not ordered:
                        # Deltas arrived but no name survived, so there is nothing to
                        # call and no protocol-valid way to continue. Answer with what
                        # was already streamed rather than inventing a result.
                        return

                    messages.append({"role": "assistant", "content": None, "tool_calls": ordered})

                    for call in ordered:
                        fname = call["function"]["name"]
                        cid = call["id"]
                        if fname != WEB_SEARCH_TOOL_NAME:
                            # Answering a call we never advertised would reward a
                            # hallucinated tool name with fabricated authority.
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": cid,
                                    "content": f"Unknown tool: {fname}",
                                }
                            )
                            continue

                        try:
                            args = json.loads(call["function"]["arguments"] or "{}")
                        except (ValueError, TypeError):
                            args = {}
                        query = _normalise_search_query(args.get("query") if isinstance(args, dict) else None)

                        if not query or time.monotonic() > deadline:
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": cid,
                                    "content": "Search unavailable. Answer from the sources already provided.",
                                }
                            )
                            continue

                        if query.lower() in asked:
                            # The loop's cheapest runaway is the same query again, and
                            # each repeat costs an engine hit against a rate limit that
                            # our own previous hit already tripped.
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": cid,
                                    "content": "Already searched for this exact query. "
                                    "Answer using the sources already provided.",
                                }
                            )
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
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": cid,
                                    "content": "Search budget reached. Answer now from the sources already provided.",
                                }
                            )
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
                        yield (RESEARCH_OPEN_TOKEN + defang_research_tokens(query) + "\n")

                        found = _run_self_search(
                            self, query, captured_request, captured_app, lang, next_index - 1, cited
                        )
                        if found is None:
                            yield RESEARCH_CLOSE_TOKEN
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": cid,
                                    "content": "No results. Answer from the sources already provided.",
                                }
                            )
                            continue

                        context_str, sources, count = found
                        # n is the index of the first fetched source, so the page can
                        # align by number rather than by append order: the number the
                        # model writes is the only thing tying a marker to a row, and
                        # an alignment that drifts silently mislabels every citation.
                        # Remote strings again: a page titled with our close token
                        # would otherwise end this span before the sources arrived.
                        yield (
                            json.dumps({"s": _defang_sources(sources), "n": next_index}, ensure_ascii=False)
                            + RESEARCH_CLOSE_TOKEN
                        )

                        for src_obj in sources:
                            if isinstance(src_obj, dict) and isinstance(src_obj.get("u"), str):
                                cited.add(src_obj["u"])
                        next_index += count

                        # Only the three fields the OpenAI tool protocol defines:
                        # strict routers reject unknown keys, and a rejected request
                        # here would surface as an answer that never arrives.
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": cid,
                                "content": context_str,
                            }
                        )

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
            cache_worthy = (not prev_answer) and bool(q.strip()) and q.strip() != "Continue"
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
                    # Research spans are stripped FIRST, matching the order the client's
                    # machine runs them in: a research payload carries verbatim remote
                    # titles and snippets, and a literal reasoning opener inside one
                    # would otherwise make the reasoning scrubber truncate everything
                    # after it -- the client saw the full answer, the cache row lost it.
                    cache_answer(
                        strip_reasoning_spans(strip_research_spans("".join(collected))),
                        stream_status.get("finish_reason"),
                    )

                return streamed

            if cache_worthy:
                generator = caching(generator)

            return Response(
                generator(),
                mimetype="text/event-stream",
                headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache, no-store", "Connection": "keep-alive"},
            )

        return True
