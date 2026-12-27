"""Thinking-effort mapping and the reasoning-span scrubber.

One knob, ``LLM_THINKING_EFFORT``; the visitor's cookie can override it per
request. The scrubber keeps reasoning markers out of the answer text and out
of the shared cache.
"""

import re

# The thinking model (2026-10-05).
#
# There is ONE knob: LLM_THINKING_EFFORT. An earlier build had a second one,
# LLM_SHOW_REASONING, which conflated "ask the model to think" with "draw the
# thinking", and a short-lived LLM_SHOW_THINKING_CONTENT that only hid the text.
# Two valves for one behaviour let a request be told to think and forbidden from
# showing it in the same breath; effort=none does the disabling, and with nothing
# emitted there is no second decision left to make.
#
# Why low is the fallback: reasoning tokens are billed out of the SAME
# LLM_MAX_RESPONSE_TOKENS budget as the answer, so enabling thinking measurably
# shrank answers (3.2-3.8k chars down to 0.4-2.2k in A/B against the live router)
# and a truncated answer ends finish_reason=length, which the cache refuses to
# store. Low asks for a bounded amount of reasoning rather than leaving the
# router's own default in charge; a deployment that values answer length can set
# LLM_THINKING_EFFORT=none, and "Server default" inherits whichever level is
# configured. A visitor picking low/medium/high strips the suppression keys per
# request, which makes the reasoning region reachable without anyone hand-editing
# a JSON blob and accidentally dropping an unrelated key.

#: The five values the effort control accepts, in the order the dropdown lists
#: them. One list at module scope so the parse, the dropdown, the cache gate and
#: the tests all read the same values -- the class of bug where a UI offers an
#: option the server silently rejects, or accepts one the UI never shows.
#:
#:   unset  -- "Server default": add nothing of the visitor's own, so the
#:             deployment's LLM_THINKING_EFFORT decides. Listed first because it
#:             is what a visitor who has never chosen sees, and because a browser
#:             falls back to the first option if the selected attribute is ever
#:             lost. The dropdown default.
#:   none   -- explicitly stop the model thinking, by applying the suppression
#:             keys below. This is the only way for a visitor to disable thinking
#:             when the deployment default is not already none.
#:   low/medium/high -- forward to the upstream under its documented key names.
#:
#: "unset" is a real value rather than an absence: the operator can configure it
#: as the deployment default -- leaving the body untouched -- and the visitor can
#: select it to inherit that deployment default. Both are the same request; the
#: dropdown still needs the value to show "Server default" rather than whichever
#: level the deployment happens to be configured for.
THINKING_EFFORTS = ("unset", "none", "low", "medium", "high")

#: The effort used when LLM_THINKING_EFFORT is absent or invalid. This is not
#: the same thing as the dropdown's first option: "Server default" is the unset
#: value, which means "inherit this fallback", and a fresh browser still displays
#: it even though the request asks for low.
THINKING_EFFORT_DEFAULT = "low"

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
    tpl = body.get("chat_template_kwargs")
    if isinstance(tpl, dict):
        body = dict(body)
        body["chat_template_kwargs"] = dict(tpl)
    return body


def reasoning_request_body(extra_body, effort):
    """Return the extra_body to send upstream for one request.

    ``effort`` is one of THINKING_EFFORTS and drives the thinking knobs:

      * ``unset``  -> the operator's body, unchanged. Nothing is added and
        nothing is removed, so a route with no concept of effort is left exactly
        as configured. A request reaches this path only when the deployment
        default is itself unset; "Server default" otherwise resolves to the
        configured level before this function is called.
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
    if effort not in THINKING_EFFORTS or effort == "unset":
        return _detached_body(extra_body)

    if effort == "none":
        # Copy first, then apply suppression without disturbing unrelated keys.
        body = dict(extra_body)
        for key in REASONING_SUPPRESSION_KEYS:
            body[key] = "none"
        tpl = body.get("chat_template_kwargs")
        if isinstance(tpl, dict):
            merged = {k: v for k, v in tpl.items() if k not in REASONING_SUPPRESSION_NESTED}
            merged["enable_thinking"] = False
            body["chat_template_kwargs"] = merged
        else:
            # A non-dict value here is operator-supplied and none of our business.
            if not isinstance(tpl, str):
                body["chat_template_kwargs"] = {"enable_thinking": False}
        return body

    # An explicit effort: clear any suppression the operator left in place, or
    # the request would ask for thinking and forbid it in the same breath.
    body = {k: v for k, v in extra_body.items() if k not in REASONING_SUPPRESSION_KEYS}
    body["reasoning_effort"] = effort
    tpl = body.get("chat_template_kwargs")
    merged = {}
    if isinstance(tpl, dict):
        merged = {k: v for k, v in tpl.items() if k not in REASONING_SUPPRESSION_NESTED}
    merged["enable_thinking"] = True
    body["chat_template_kwargs"] = merged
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

THINKING_COOKIE = "sxng_ai_thinking"

# The markers the provider generator wraps upstream reasoning in, and the ones
# the cache scrubber removes.  ONE definition, shared by both sides, and it has to
# stay that way: if the generator emits one pair while the scrubber matches
# another, the scrub silently matches nothing, every thinking answer stores its
# chain of thought verbatim, and the next cache hit replays it as answer prose.
# Nothing renders wrongly, so nothing looks broken -- which is why the pairing is
# asserted by tests/python/flagtest.py rather than left to review.
# Keep the generator building its literals from these names (routes.py).
#
# Assembled by concatenation for the same reason RESEARCH_OPEN_TOKEN is: these are
# turn-control tokens, and keeping them built from parts keeps the literals out of
# transcripts, logs, and diff noise.
REASONING_OPEN_TOKEN = "<" + "think" + ">"
REASONING_CLOSE_TOKEN = "<" + "/think" + ">"
_REASONING_SPAN_RE = re.compile(
    re.escape(REASONING_OPEN_TOKEN) + r".*?" + re.escape(REASONING_CLOSE_TOKEN),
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
        return ""
    if REASONING_OPEN_TOKEN not in text and REASONING_CLOSE_TOKEN not in text:
        return text
    out = _REASONING_SPAN_RE.sub("", text)
    open_at = out.find(REASONING_OPEN_TOKEN)
    if open_at != -1:
        out = out[:open_at]
    return out.replace(REASONING_CLOSE_TOKEN, "")


def resolve_thinking_effort(cookie_value, default):
    """Decide how much this request should ask the model to think.

    Returns one of THINKING_EFFORTS. A cookie naming a level is authoritative.
    The cookie value "unset" is the dropdown's "Server default": it means the
    visitor has not overridden the deployment, so it resolves to ``default``
    exactly as an absent cookie does. Both have to agree, or a fresh browser and
    a visitor who picks "Server default" would send different requests while the
    control showed them the same option.

    Anything unrecognised -- absent, stale, hand-edited, or left behind by an
    older build that stored "on"/"off" -- also falls back to ``default``, so a
    visitor can never reach a state the operator did not offer.

    A string, not a bool: "the deployment configured nothing" (``unset``) and
    "the visitor asked for no thinking" (``none``) mean different things upstream
    and must survive the round trip apart.
    """
    if cookie_value is not None:
        value = str(cookie_value).strip().lower()
        if value in THINKING_EFFORTS and value != "unset":
            return value
    return default if default in THINKING_EFFORTS else THINKING_EFFORT_DEFAULT


def thinking_display_effort(cookie_value):
    """The option the preferences dropdown should mark selected.

    A visitor with no cookie, or one this build cannot parse, has made no choice:
    show "Server default" rather than the level the deployment happens to be
    configured for. Showing the deployment level made a fresh browser look as if
    it had chosen that level, and moving back to "Server default" then changed
    the request -- see resolve_thinking_effort for the effective decision.
    """
    if cookie_value is not None:
        value = str(cookie_value).strip().lower()
        if value in THINKING_EFFORTS:
            return value
    return "unset"
