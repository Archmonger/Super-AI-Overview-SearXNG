"""End-to-end tests for the thinking effort control and the env refactor.

Run against a copy of the plugin, on the container (the routes need a real
SearXNG app, engines and babel):

    docker exec -u searxng -e PYTHONPATH=/usr/local/searxng searxng \\
        /usr/local/searxng/.venv/bin/python3 /tmp/thinktest.py /tmp/cand.py

This suite boots the plugin itself, so it is the only place the environment
surface is checked: the defaults, the removals, and the fact that the effort
reaches the upstream body while the cache doors stay out of the decision
entirely. The pure mapping lives in flagtest.py, which execs the module region
without booting SearXNG; keep new pure-function cases there and route anything
needing a request, a cookie or the store here.

Marker literals are never written in this file. The emitter's pair is recovered
from the plugin's own syntax tree, so these tests cannot drift away from it and
cannot accidentally emit a control token into a terminal or a chat transcript.
"""

import ast
import hashlib
import hmac
import json
import os
import re
import shutil
import sys
import time
import types

sys.path.insert(0, "/usr/local/searxng")

CACHE_DIR = "/tmp/thinktest-cache-" + str(os.getpid())
BASE_ENV = {
    "LLM_PROVIDER": "openai",
    "LLM_URL": "http://litellm.invalid:4000/v1/chat/completions",
    "LLM_MODEL": "default",
    "LLM_KEY": "test-key-not-a-secret",
    "LLM_CACHE_ENABLED": "true",
    "LLM_CACHE_DIR": CACHE_DIR,
}
# Every variable this suite cares about, so a value inherited from the container
# environment cannot quietly assert the wrong thing.
CONTROLLED = (
    "LLM_THINKING_EFFORT",
    "LLM_TEMPERATURE",
    "LLM_MAX_RESPONSE_TOKENS",
    "LLM_EXTRA_BODY",
    "LLM_MAX_RESULTS_IN_CONTEXT",
    "LLM_CACHE_MAX",
    "LLM_SELF_WEB_SEARCH_TOOL",
    "LLM_SHOW_REASONING",
    "LLM_SHOW_THINKING_CONTENT",
    "LLM_INTERACTIVE",
    "LLM_REASONING_MAX_TOKENS",
    "LLM_CONTEXT_SHALLOW_COUNT",
    "LLM_CONTEXT_DEEP_COUNT",
    "LLM_OLLAMA_UNLOAD_AFTER",
    "LLM_SYSTEM_PROMPT",
    "LLM_CACHE_MAX_ROWS",
)
for _k in CONTROLLED:
    os.environ.pop(_k, None)
os.environ.update(BASE_ENV)

PKG_ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, PKG_ROOT)

# The plugin prints its banner on import; keep it out of the test transcript.
_stdout = sys.stdout
sys.stdout = types.SimpleNamespace(write=lambda *a, **k: None, flush=lambda: None)
try:
    import super_ai_overview as pkg
    import super_ai_overview.cache as cache_mod
    from super_ai_overview import constants, http, plugin, reasoning, research, routes
finally:
    sys.stdout = _stdout

# The package's modules, flattened for the token-expression evaluation below and
# for the read-only attribute access the assertions use.
NS = {"logger": pkg.logger}
for _mod in (constants, reasoning, research, http, cache_mod, routes, plugin):
    NS.update(vars(_mod))

PKG_DIR = os.path.join(PKG_ROOT, "super_ai_overview")
PKG_FILES = [
    "__init__.py",
    "constants.py",
    "http.py",
    "research.py",
    "cache.py",
    "reasoning.py",
    "config.py",
    "preferences.py",
    "routes.py",
    "search.py",
    "plugin.py",
    "assets/__init__.py",
]


def _read_package_file(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


PKG_SRC = "\n".join(_read_package_file(os.path.join(PKG_DIR, f)) for f in PKG_FILES)


class _M:
    """Read-only view over the package's merged namespace."""

    def __getattr__(self, name):
        try:
            return NS[name]
        except KeyError:
            raise AttributeError(name) from None


m = _M()


def set_conn(fn):
    """Install one fake upstream transport in every module that holds a binding.

    The route imported _get_streaming_connection by name and the probe reaches it
    through http._post_chat_completion, so a single assignment would leave half
    the plugin talking to the real network.
    """
    http._get_streaming_connection = fn
    routes._get_streaming_connection = fn


import searx

searx.init_settings()
import searx.search as SS

SS.initialize(searx.settings["engines"], check_network=False, enable_metrics=False)
from flask import Flask
from flask_babel import Babel

app = Flask(__name__)
app.config["BABEL_DEFAULT_LOCALE"] = "en"
Babel(app, locale_selector=lambda: "en")


@app.route("/preferences")
def _preferences_stub():
    """Stand in for SearXNG's preferences page.

    The injector is an after_request hook that anchors on the fieldset SearXNG
    renders for this plugin, so without a page carrying that anchor the hook finds
    nothing and the whole control silently renders nothing -- which is a pass for
    every assertion except the ones that matter. Deliberately includes a second
    fieldset after it: if the row landed after the wrong one, the position check
    in the dropdown block would catch it.
    """
    # make_response rather than a bare string for clarity, not necessity: Flask
    # finalises the return value into a Response before running after_request
    # hooks, so the plugin's guards on status_code/is_streamed/mimetype would see a
    # Response either way. Being explicit keeps the stub honest about what the hook
    # actually receives -- and if that ever stopped being true, the guard would
    # raise, the broad except would swallow it at debug level, and the control
    # would silently never appear.
    from flask import make_response

    return make_response(
        (
            "<html><body>"
            '<fieldset><legend id="plugin_labelledbysuper_ai_overview">Super AI Overview</legend>'
            '<div class="value">plugin toggle</div></fieldset>'
            '<fieldset><legend>Unrelated</legend><div class="value">other</div></fieldset>'
            "</body></html>"
        ),
        200,
        {"Content-Type": "text/html; charset=utf-8"},
    )


P = F = 0


def ck(name, cond, extra=""):
    global P, F
    if cond:
        P += 1
    else:
        F += 1
        print("  FAIL", name, (":: " + str(extra)[:220]) if extra != "" else "")


MISSING = "<<absent>>"


def attr_of(obj, name):
    """Read an attribute that a different build may not have.

    This suite is also pointed at older artifacts as an A/B control. Reading a
    missing attribute directly would abort the run, and a crashed control is worse
    than a failing one: `grep -c FAIL` on a traceback reports 0, which reads as
    "the assertions have no teeth" when the truth is the opposite. Report it as a
    failed assertion instead.
    """
    return getattr(obj, name, MISSING)


def mask(text):
    """Shape only, for failure output: a marker must never be echoed."""
    text = text or ""
    return f"<len={len(text)} codes={','.join(str(ord(c)) for c in text[:3] + text[-3:])}>"


def recover_emitter_pair():
    """The THINK_OPEN/THINK_CLOSE pair the provider generator actually yields.

    The generator yields the markers as expressions built from the module's own
    names, so each yielded expression is evaluated -- unfolded -- to the text the
    browser really receives. Recovering it from the emitter rather than writing it
    out here is the point: the contract under test is "the scrubber agrees with the
    emitter", not "the scrubber agrees with this test file".
    """
    tree = ast.parse(PKG_SRC)
    tag = re.compile(r"^<\s*/?\s*[A-Za-z][A-Za-z0-9]*\s*>")
    simple = (ast.Constant, ast.Name, ast.BinOp, ast.Add, ast.Load)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Yield) or node.value is None:
            continue
        if any(not isinstance(x, simple) for x in ast.walk(node.value)):
            continue  # anything with a call or a subscript is not a marker
        try:
            val = eval(compile(ast.Expression(node.value), "<yield>", "eval"), NS)
        except Exception:  # noqa: BLE001, S112 - malformed candidate expression is skipped
            continue
        if isinstance(val, str):
            hit = tag.match(val.strip())
            if hit:
                found.append(hit.group(0))
    uniq = list(dict.fromkeys(found))
    # ast.walk is breadth-first, not source order, so the pair has to be told
    # apart by shape: the closing marker is the one that carries a slash.
    opening = [t for t in uniq if "/" not in t]
    closing = [t for t in uniq if "/" in t]
    if len(opening) != 1 or len(closing) != 1:
        raise SystemExit(
            f"expected one emitted opening and one closing marker, got {len(opening)}/{len(closing)} from {PKG_ROOT}"
        )
    return opening[0], closing[0]


OPEN, CLOSE = recover_emitter_pair()


# --------------------------------------------------------------------- transport
class FakeResp:
    def __init__(self, lines):
        self._lines = list(lines)
        self.status = 200

    def readline(self):
        return (self._lines.pop(0) + "\n").encode() if self._lines else b""

    def read(self, n=0):
        return b""

    def close(self):
        pass


class FakeJson:
    """Non-streaming body that returns bounded chunks and then EOF."""

    def __init__(self, payload):
        self._p = payload
        self._offset = 0
        self.status = 200

    def read(self, n=0):
        if self._offset >= len(self._p):
            return b""
        end = len(self._p) if n <= 0 else min(len(self._p), self._offset + n)
        chunk = self._p[self._offset : end]
        self._offset = end
        return chunk

    def readline(self):
        return b""

    def close(self):
        pass


class FakeConn:
    """An http.client-shaped connection: request() records, getresponse() answers.

    Dispatch on the request's own stream flag, never on call count -- counting let
    a probe eat the streaming reply and made the loop look like it refused to
    iterate.
    """

    def __init__(self, rounds=None):
        self.rounds = list(rounds or [])
        self.requests = []
        self.last_stream = False

    def request(self, method, path, body=None, headers=None, *a, **k):
        payload = json.loads(body.decode() if isinstance(body, bytes) else body)
        self.requests.append(payload)
        self.last_stream = bool(payload.get("stream"))

    def getresponse(self):
        if not self.last_stream:
            return FakeJson(json.dumps({"choices": [{"message": {"role": "assistant", "content": "ok"}}]}).encode())
        return FakeResp(self.rounds.pop(0))

    def close(self):
        pass


def sse(delta, finish=None):
    choice = {"index": 0, "delta": delta}
    if finish:
        choice["finish_reason"] = finish
    return "data: " + json.dumps({"choices": [choice]})


def think_round(reasoning, answer):
    """Open, thought, close, answer -- the shape a reasoning model streams."""
    half = len(reasoning) // 2
    return [
        sse({"reasoning_content": reasoning[:half]}),
        sse({"reasoning_content": reasoning[half:]}),
        sse({"content": answer}),
        sse({}, "stop"),
        "data: [DONE]",
    ]


def plain_round(answer):
    """A route that declines to think: content only, no reasoning chunks."""
    return [sse({"content": answer}), sse({}, "stop"), "data: [DONE]"]


def sign():
    ts = str(time.time())
    return ts + "." + hmac.new(plg.secret.encode(), ts.encode(), hashlib.sha256).hexdigest()


def new_plugin(**env):
    """A plugin instance configured by exactly these variables.

    _load_config() reads os.environ on entry, so a fresh instance over a scrubbed
    environment is the only way to test a default: one variable left set by an
    earlier case would quietly assert the wrong thing.
    """
    for k in list(os.environ):
        if k.startswith("LLM_"):
            del os.environ[k]
    os.environ.update(BASE_ENV)
    for k, v in env.items():
        os.environ[k] = str(v)
    p = m.SXNGPlugin.__new__(m.SXNGPlugin)
    _o = sys.stdout
    sys.stdout = types.SimpleNamespace(write=lambda *a, **k: None, flush=lambda: None)
    try:
        p._load_config()
    finally:
        sys.stdout = _o
    p.secret = hashlib.sha256(f"super_ai_overview_{searx.settings['server']['secret_key']}".encode()).hexdigest()
    p.active = True
    p.log = m.logger
    return p


plg = new_plugin()
plg.init(app)

real_conn = routes._get_streaming_connection
Q = "does the thinking control work"
BASE = {"q": Q, "lang": "en-US", "context": "[1] old.example: stale notes", "urls": ["https://old.example/"]}
REASON = "First I should consider what the user is really asking about here."
ANSWER = "The visible answer text."
LANG = {"Accept-Language": "en-US,en;q=0.9"}
EXPLICIT = ("low", "medium", "high")


def make_client(cookie=None):
    """A test client whose cookie jar carries the thinking effort.

    Do not hand-set a Cookie header: the test client owns that header and
    overwrites it from its own jar, so the request silently arrives with no
    preference at all -- which reads as "the control does nothing", exactly as it
    did in production.
    """
    c = app.test_client()
    if cookie is not None:
        c.set_cookie(m.THINKING_COOKIE, cookie, domain="localhost")
    return c


def stream_post(client, payload):
    r = client.post("/super-ai-overview/stream", json=dict(payload, tk=sign()), headers=LANG)
    return r.status_code, b"".join(r.response).decode("utf-8", "replace")


def cached_get(client, query, lang):
    """Hit the read path. /super-ai-overview/stream never reads the store; this route does."""
    r = client.get(
        "/super-ai-overview/cached-answer", query_string={"q": query, "lang": lang, "tk": sign()}, headers=LANG
    )
    return r.status_code, r


def answer_of(query, lang):
    """Read the store directly, bypassing the HTTP route.

    Takes no reasoning preference: neither cache door accepts one any more.  A
    caller that still tries to hand one over is caught by doors_reject_preference,
    which asserts the signature rather than trusting the call to fail quietly --
    an extra positional argument on a method that grew a **kwargs would otherwise
    sail through.
    """
    try:
        entry = plg.cache.get(query, lang)
    except Exception:  # noqa: BLE001 - cache failures are asserted on, not raised
        return None
    return entry["answer"] if entry else None


def put_answer(query, lang, answer, finish_reason=None):
    try:
        return plg.cache.put(query, lang, answer, finish_reason) is True
    except Exception:  # noqa: BLE001 - cache failures are asserted on, not raised
        return False


def doors_reject_preference():
    """True when neither AnswerCache door can be handed a reasoning preference.

    The old veto was a `thinking: bool` parameter on get() and put(). Asserting
    the signature, not just behaviour: a behaviour test cannot tell "the veto is
    gone" from "the veto exists and this input happens not to trip it".
    """
    import inspect

    for name in ("get", "put"):
        try:
            params = inspect.signature(getattr(m.AnswerCache, name)).parameters
        except (TypeError, ValueError, AttributeError):
            return False
        if "thinking" in params:
            return False
    return True


def body_of(request):
    return {k: v for k, v in (request or {}).items() if k != "messages"}


# Each removed variable maps to the attribute it used to set. Asserting the pair
# rather than pattern-matching names: a check that guesses at attribute names
# passes for the wrong reason, which is the only kind of pass worth writing off.
REMOVED_ATTRS = {
    "LLM_INTERACTIVE": "interactive",
    "LLM_REASONING_MAX_TOKENS": "reasoning_max_tokens",
    "LLM_CONTEXT_SHALLOW_COUNT": "context_shallow_count",
    "LLM_CONTEXT_DEEP_COUNT": "context_deep_count",
    "LLM_OLLAMA_UNLOAD_AFTER": "ollama_unload_after",
    "LLM_SHOW_REASONING": "show_reasoning",
    "LLM_SHOW_THINKING_CONTENT": "show_thinking_content",
}

try:
    # ================================================= 1. the environment surface
    print("=== 1. defaults, and the variables that no longer exist ===")
    d = new_plugin()
    ck("temperature defaults to 1.0", attr_of(d, "temperature") == 1.0, attr_of(d, "temperature"))
    ck("max response tokens defaults to 8192", attr_of(d, "max_tokens") == 8192, attr_of(d, "max_tokens"))
    ck("extra_body defaults to empty JSON", attr_of(d, "extra_body") == {}, attr_of(d, "extra_body"))
    ck("self web search defaults to on", attr_of(d, "self_web_search") is True, attr_of(d, "self_web_search"))
    ck("context count defaults to 30", attr_of(d, "max_results_in_context") == 30, attr_of(d, "max_results_in_context"))
    ck("thinking effort defaults to low", attr_of(d, "thinking_effort") == "low", attr_of(d, "thinking_effort"))

    for var, attr in REMOVED_ATTRS.items():
        ck(f"{var} no longer sets .{attr}", attr_of(new_plugin(**{var: "true"}), attr) is MISSING)
        ck(f"nothing else sets .{attr} either", attr_of(d, attr) is MISSING)

    ck(
        "LLM_CACHE_MAX_ROWS is inert",
        new_plugin(LLM_CACHE_MAX_ROWS="7").cache.max_rows == new_plugin().cache.max_rows,
        (new_plugin(LLM_CACHE_MAX_ROWS="7").cache.max_rows, new_plugin().cache.max_rows),
    )
    ck(
        "LLM_CACHE_MAX is the name that works",
        new_plugin(LLM_CACHE_MAX="123").cache.max_rows == 123,
        new_plugin(LLM_CACHE_MAX="123").cache.max_rows,
    )
    ck("the prompt is not read from the environment", "os.getenv('LLM_SYSTEM_PROMPT'" not in PKG_SRC)

    ck("temperature still settable", attr_of(new_plugin(LLM_TEMPERATURE="0.3"), "temperature") == 0.3)
    ck(
        "a bad temperature falls back to the named default",
        attr_of(new_plugin(LLM_TEMPERATURE="warm"), "temperature") == 1.0,
        attr_of(new_plugin(LLM_TEMPERATURE="warm"), "temperature"),
    )
    ck("token cap still settable", attr_of(new_plugin(LLM_MAX_RESPONSE_TOKENS="1024"), "max_tokens") == 1024)
    ck(
        "a zero cap cannot disable itself",
        attr_of(new_plugin(LLM_MAX_RESPONSE_TOKENS="0"), "max_tokens") >= 1,
        attr_of(new_plugin(LLM_MAX_RESPONSE_TOKENS="0"), "max_tokens"),
    )
    ck("a negative cap cannot go below one", attr_of(new_plugin(LLM_MAX_RESPONSE_TOKENS="-5"), "max_tokens") >= 1)
    ck("extra_body still parsed", attr_of(new_plugin(LLM_EXTRA_BODY='{"top_p": 0.5}'), "extra_body") == {"top_p": 0.5})
    ck(
        "malformed extra_body degrades to empty rather than crashing",
        attr_of(new_plugin(LLM_EXTRA_BODY="{oops"), "extra_body") == {},
    )
    ck("an empty extra_body string is accepted", attr_of(new_plugin(LLM_EXTRA_BODY=""), "extra_body") == {})
    ck(
        "context count still settable",
        attr_of(new_plugin(LLM_MAX_RESULTS_IN_CONTEXT="5"), "max_results_in_context") == 5,
    )
    ck(
        "a negative context count cannot go below zero",
        attr_of(new_plugin(LLM_MAX_RESULTS_IN_CONTEXT="-4"), "max_results_in_context") == 0,
    )
    ck(
        "self web search still switchable",
        attr_of(new_plugin(LLM_SELF_WEB_SEARCH_TOOL="false"), "self_web_search") is False,
    )
    for lvl in ("none", "unset", "low", "medium", "high"):
        ck(
            f"effort {lvl} accepted from the environment",
            attr_of(new_plugin(LLM_THINKING_EFFORT=lvl), "thinking_effort") == lvl,
        )
    ck(
        "effort is case and padding tolerant",
        attr_of(new_plugin(LLM_THINKING_EFFORT="  HIGH "), "thinking_effort") == "high",
    )
    ck(
        "an unknown effort falls back to low",
        attr_of(new_plugin(LLM_THINKING_EFFORT="ultra"), "thinking_effort") == "low",
        attr_of(new_plugin(LLM_THINKING_EFFORT="ultra"), "thinking_effort"),
    )

    # =============================================== 2. the prompt is embedded
    print("=== 2. the system prompt is part of the program ===")
    # Tolerant reads throughout: this file is aimed at older artifacts as an A/B
    # control, and a control that dies at the first missing name cannot show that
    # the assertions further down also have teeth.
    prompt = attr_of(m, "SYSTEM_PROMPT")
    ck("a SYSTEM_PROMPT constant exists", isinstance(prompt, str), prompt)
    ck(
        "it is substantial prose, not a stub",
        isinstance(prompt, str) and len(prompt) > 400,
        len(prompt) if isinstance(prompt, str) else prompt,
    )
    ck("no attribute shadows it per instance", attr_of(d, "system_prompt") is MISSING)
    conn_p = FakeConn([plain_round("ok")])
    set_conn(lambda url: (conn_p, "/v1/chat/completions"))
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client() as c:
        stream_post(c, BASE)
    sent = conn_p.requests[-1]["messages"]
    sysmsg = next((msg["content"] for msg in sent if msg["role"] == "system"), "")
    ck("the system message carries the embedded prompt", isinstance(prompt, str) and prompt[:60] in sysmsg, sysmsg[:90])
    ck("and still gains today's date", "Today is" in sysmsg, sysmsg[-80:])

    # --------------------------- the prompt must not recommend section breaks
    # The renderer still supports <hr> (answers cached while the prompt DID ask
    # replay through it until their TTL expires), but the prompt must stop ASKING
    # for one between the first and second section: an HR there costs a line of
    # the collapsed clamp's budget for a divider the card already draws. Measured
    # on the live instance: 3 of 5 fresh answers carried such a break while the
    # ask was in place, 0 of 9 after it was removed.
    #
    # The obvious assertion -- "--" absent from the system message -- is wrong,
    # because the pipe-table clause legitimately ships "|---| separator row".
    # So ban the PROSE that recommends a thematic break, and separately pin that
    # the table clause survived: that is what makes the ban non-vacuous in both
    # directions. A guard that only checks for absence also passes when someone
    # deletes the whole format line.
    def _hr_reco(s):
        """Recommendation-shaped mentions of a thematic break, as opposed to the
        table delimiter. Returns the offending snippet, or '' when clean."""
        if not isinstance(s, str):
            return "not a string"
        for rx in (
            r"horizontal\s+(?:rule|line)",  # prose name of an <hr>
            r"`-{2,}`",  # `---` as its own item
            r"separat\w*\s+the\s+first\s+section",
        ):  # the deleted sentence
            m = re.search(rx, s, re.IGNORECASE)
            if m:
                return m.group(0)
        return ""

    ck("SYSTEM_PROMPT no longer recommends a markdown horizontal rule", _hr_reco(prompt) == "", _hr_reco(prompt))
    ck("the assembled system message carries no such recommendation either", _hr_reco(sysmsg) == "", _hr_reco(sysmsg))
    # Positive control for the two absences above: the pipe-table clause is the
    # one place a dash run legitimately remains. Without it, deleting the format
    # line outright would satisfy both bans and still report success.
    ck(
        "while the pipe-table delimiter clause is still asked for",
        "|---|" in sysmsg and "separator row" in sysmsg,
        (re.search(r"pipe tables[^,]*", sysmsg) or ["<absent>"])[0],
    )
    ck(
        "and the format line still asks for the rest of the subset",
        all(t in sysmsg for t in ("## headings", "quote blocks", "pipe tables", "numbered lists", "No raw HTML")),
        (re.search(r"Format: markdown subset[^\n]*", sysmsg) or ["<absent>"])[0][:200],
    )

    # =========================================== 3. the control reaches the body
    print("=== 3. the dropdown value decides what the upstream is asked for ===")
    plg.cache.enabled = True
    plg.extra_body = {"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False, "do_sample": True}}
    base_body = json.loads(json.dumps(plg.extra_body))

    def upstream_for(cookie, question=None):
        conn = FakeConn([plain_round(ANSWER)])
        set_conn(lambda url: (conn, "/v1/chat/completions"))
        m._TOOL_SUPPORT_CACHE.clear()
        with make_client(cookie) as c:
            code, raw = stream_post(c, dict(BASE, q=question or (f"q-{cookie}")))
        return body_of(conn.requests[-1]), code, raw

    b_none, _, _ = upstream_for("none")
    ck(
        "none suppresses reasoning upstream",
        b_none.get("reasoning_effort") == "none"
        and (b_none.get("chat_template_kwargs") or {}).get("enable_thinking") is False,
        b_none,
    )
    # The repo fallback is low, so name the deployment value explicitly before
    # testing the "unset deployment" path.
    plg.thinking_effort = "unset"
    b_unset, _, _ = upstream_for("unset")
    ck(
        "unset leaves the operator body in charge",
        b_unset.get("reasoning_effort") == "none"
        and b_unset.get("chat_template_kwargs") == base_body["chat_template_kwargs"],
        b_unset,
    )
    # The request body also carries model/messages/stream/max_tokens/temperature,
    # so the key sets cannot be compared directly. What "adds nothing" means here
    # is that no *thinking* key appeared that the operator did not already set.
    added = set(b_unset) - set(base_body)
    ck(
        "unset introduces no thinking key of its own",
        not [k for k in added if re.search(r"reasoning|thinking|effort", k, re.IGNORECASE)],
        sorted(added),
    )
    ck("unset leaves every operator key intact", all(b_unset.get(k) == v for k, v in base_body.items()), b_unset)
    # "Server default" is the dropdown's name for unset, and it has to mean the
    # same thing as an absent cookie. Test it against a deployment level that is
    # not unset, where "add nothing" and "inherit" are visibly different bodies.
    plg.thinking_effort = "low"
    b_inherit, _, _ = upstream_for("unset", question="inherit-same-q")
    b_fresh, _, _ = upstream_for(None, question="inherit-same-q")
    ck(
        "an explicit Server-default cookie inherits the deployment level",
        b_inherit.get("reasoning_effort") == "low"
        and (b_inherit.get("chat_template_kwargs") or {}).get("enable_thinking") is True,
        b_inherit,
    )
    ck("and sends exactly what a fresh browser sends", b_inherit == b_fresh, (b_inherit, b_fresh))
    plg.thinking_effort = "unset"
    for lvl in EXPLICIT:
        b, code, raw = upstream_for(lvl)
        ck(
            f"{lvl} asks the upstream for that effort",
            b.get("reasoning_effort") == lvl and (b.get("chat_template_kwargs") or {}).get("enable_thinking") is True,
            b,
        )
        ck(f"{lvl} keeps unrelated template keys", (b.get("chat_template_kwargs") or {}).get("do_sample") is True, b)
        ck(f"{lvl} delivers an answer", code == 200 and ANSWER in raw, (code, raw[:90]))
    b_junk, _, _ = upstream_for("bogus-value")
    ck("a hand-edited cookie cannot send an unknown effort upstream", b_junk.get("reasoning_effort") == "none", b_junk)
    ck("the plugin-wide body was not mutated by any request", plg.extra_body == base_body, plg.extra_body)

    # ======================================== 4. reasoning reaches the browser
    print("=== 4. when the model thinks, the answer still arrives clean ===")
    conn_t = FakeConn([think_round(REASON, ANSWER)])
    set_conn(lambda url: (conn_t, "/v1/chat/completions"))
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client("high") as c:
        code_t, raw_t = stream_post(c, dict(BASE, q="thinking-visible"))
    ck("the stream completes", code_t == 200 and ANSWER in raw_t, (code_t, raw_t[:90]))
    ck("the reasoning itself crossed the wire", REASON in raw_t, raw_t[:160])
    ck(
        "the markers that wrap it are present for the client scanner",
        m.REASONING_OPEN_TOKEN in raw_t and m.REASONING_CLOSE_TOKEN in raw_t,
        mask(raw_t),
    )
    conn_n = FakeConn([plain_round(ANSWER)])
    set_conn(lambda url: (conn_n, "/v1/chat/completions"))
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client("none") as c:
        code_n, raw_n = stream_post(c, dict(BASE, q="no-thinking"))
    ck("none still delivers an answer", code_n == 200 and ANSWER in raw_n, (code_n, raw_n[:90]))
    ck("and no markers appear when there was no reasoning", m.REASONING_OPEN_TOKEN not in raw_n, mask(raw_n))

    # ====================================== 5. the shared store and the effort
    # The regression this block exists to catch: an earlier build passed
    # reasoning_expected(effort) into AnswerCache.get/put as a veto, so a visitor
    # whose cookie asked the model to think was refused every row in the store --
    # rows that hold prose with the chain of thought already stripped. The control
    # then quietly cost that visitor a generation on every repeat of every
    # question. Both doors now take no preference at all, so the assertions here
    # are that a thinking run stores, and stores only prose.
    print("=== 5. an explicit thinking run stores prose, and only prose ===")
    ck("neither cache door takes a reasoning preference", doors_reject_preference())
    writes = []
    real_put = m.AnswerCache.put

    def spy_put(self, query, lang, answer, finish_reason=None, *rest, **kw):
        # rest/kw must stay empty: a caller that still hands over a preference is
        # the bug returning, and it has to show up as a failed assertion rather
        # than a TypeError that aborts the run before the verdict line prints.
        writes.append((query, lang, answer, list(rest) + sorted(kw)))
        return real_put(self, query, lang, answer, finish_reason)

    m.AnswerCache.put = spy_put
    try:
        conn_w = FakeConn([think_round(REASON, ANSWER)])
        set_conn(lambda url: (conn_w, "/v1/chat/completions"))
        m._TOOL_SUPPORT_CACHE.clear()
        with make_client("medium") as c:
            stream_post(c, dict(BASE, q="cached-check"))
    finally:
        m.AnswerCache.put = real_put
    ck("a thinking run reached the writer", any(w[0] == "cached-check" for w in writes), writes)
    ck("the writer was handed no reasoning preference", all(not w[3] for w in writes), [w[3] for w in writes])
    ck("and the store holds a row for it", answer_of("cached-check", "en-US") is not None)
    # Exact equality, deliberately NOT compared through strip(). The emitter yields
    # the markers with newlines around them and strip_reasoning_spans removes the
    # markers but not that padding, so a thinking-generated row used to differ from
    # a plain one by leading blank lines -- one answer, two spellings, in a store
    # whose whole premise is that a row is the same text whoever generated it.
    # put() trims for exactly this; a comparison through strip() could not tell.
    ck(
        "the stored row is the answer, not the chain of thought",
        answer_of("cached-check", "en-US") == ANSWER,
        mask(answer_of("cached-check", "en-US") or "")[:90],
    )
    ck(
        "a thinking row is stored byte-identical to a plain one",
        not (answer_of("cached-check", "en-US") or "").startswith("\n"),
        repr((answer_of("cached-check", "en-US") or "")[:12]),
    )
    ck(
        "no reasoning marker survives into the row",
        OPEN not in (answer_of("cached-check", "en-US") or "")
        and CLOSE not in (answer_of("cached-check", "en-US") or ""),
    )

    print("=== 6. every visitor reads the store, at any effort ===")
    ck("seeding the store works", put_answer(Q, "en-US", "CACHED PLAIN ANSWER") is True)
    code_hit, _ = cached_get(make_client(), Q, "en-US")
    ck("the row is readable with no cookie", code_hit == 200, code_hit)
    ck("and with the default cookie", cached_get(make_client("unset"), Q, "en-US")[0] == 200)
    ck("and with none", cached_get(make_client("none"), Q, "en-US")[0] == 200)
    for lvl in EXPLICIT:
        code_lvl, resp_lvl = cached_get(make_client(lvl), Q, "en-US")
        ck(
            f"an explicit {lvl} visitor IS served the row",
            code_lvl == 200,
            (code_lvl, resp_lvl.get_data(as_text=True)[:90]),
        )

    # A thinking run overwrites the row with the same prose any run of that
    # question produces. What must never happen is the chain of thought landing in
    # the shared store, because renderCached() draws text through the markdown
    # renderer, which knows nothing about the markers and would print them as
    # literal prose to whoever asks next. So the assertion is about content, not
    # about the row being left alone -- one row per question is the design.
    conn_x = FakeConn([think_round(REASON, "REPLACED BY A THINKING RUN")])
    set_conn(lambda url: (conn_x, "/v1/chat/completions"))
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client("low") as c:
        stream_post(c, BASE)
    after = answer_of(Q, "en-US") or ""
    ck("a thinking run overwrote the row with its own prose", after == "REPLACED BY A THINKING RUN", mask(after)[:90])
    ck("and still stored no chain of thought", REASON not in after and OPEN not in after, mask(after)[:90])
    ck(
        "the row a thinking visitor wrote is readable without the cookie",
        cached_get(make_client(), Q, "en-US")[0] == 200,
    )

    print("=== 7. a thinking answer never wears its markers into the store ===")
    streamed = OPEN + "\n" + REASON + "\n" + CLOSE + "\n\n" + ANSWER
    ck(
        "the scrubber removes the emitted span",
        m.strip_reasoning_spans(streamed).strip() == ANSWER,
        mask(m.strip_reasoning_spans(streamed)),
    )
    ck("the scrubber drops an unterminated span", m.strip_reasoning_spans(OPEN + "\n" + REASON) == "")
    ck("ordinary prose is untouched", m.strip_reasoning_spans("plain [1] answer") == "plain [1] answer")
    ck(
        "text still wearing markers is refused even on the plain path",
        put_answer("marker-door", "en-US", OPEN + REASON + CLOSE + ANSWER) is False
        and answer_of("marker-door", "en-US") is None,
    )

    # ============================================= 8. the preferences dropdown
    print("=== 8. the preferences control is a five-way dropdown ===")
    # A deployment level that is not unset, so "what the visitor chose" and "what
    # the deployment configured" are visibly different.
    plg.thinking_effort = "high"

    def prefs(cookie=None):
        with make_client(cookie) as c:
            r = c.get("/preferences", headers=LANG)
            return r.status_code, r.get_data(as_text=True)

    code_p, html_p = prefs()
    ck("the page renders", code_p == 200, code_p)
    ck("the control was injected", 'id="sxng-super-ai-overview-thinking"' in html_p, html_p[:120])
    region = (
        html_p[html_p.find('id="sxng-super-ai-overview-thinking"') :][:900]
        if "sxng-super-ai-overview-thinking" in html_p
        else ""
    )
    ck(
        "it is a select, not a checkbox",
        '<select id="sxng-super-ai-overview-thinking"' in html_p and "checkbox-onoff" not in region,
        region[:200],
    )
    for lvl in ("none", "unset", "low", "medium", "high"):
        ck(f"option {lvl} is offered", f'value="{lvl}"' in region, region[:400])
    ck("exactly one option is selected", region.count('selected="selected"') == 1, region.count('selected="selected"'))
    ck(
        "with no cookie Server default is selected even when the deployment sets a level",
        'value="unset" selected="selected"' in region,
        re.findall(r"<option[^>]*>", region),
    )
    for lvl in (*EXPLICIT, "none", "unset"):
        _c, html_l = prefs(lvl)
        reg_l = html_l[html_l.find('id="sxng-super-ai-overview-thinking"') :][:900]
        ck(
            f"cookie {lvl} selects its own option",
            f'value="{lvl}" selected="selected"' in reg_l,
            re.findall(r"<option[^>]*selected[^>]*>", reg_l),
        )
    _c, html_junk = prefs("not-a-real-effort")
    reg_j = html_junk[html_junk.find('id="sxng-super-ai-overview-thinking"') :][:900]
    ck(
        "a hand-edited cookie cannot leave the control with nothing selected",
        'value="unset" selected="selected"' in reg_j,
        re.findall(r"<option[^>]*selected[^>]*>", reg_j),
    )
    plg.thinking_effort = "none"
    _c, html_def = prefs()
    reg_d = html_def[html_def.find('id="sxng-super-ai-overview-thinking"') :][:900]
    ck(
        "the deployment setting does not masquerade as a visitor choice",
        'value="unset" selected="selected"' in reg_d,
        re.findall(r"<option[^>]*selected[^>]*>", reg_d),
    )
    ck(
        "while the deployment level is still offered as an option",
        'value="none"' in reg_d,
        re.findall(r"<option[^>]*>", reg_d),
    )
    plg.thinking_effort = "unset"
    _c, html_once = prefs("low")
    ck(
        "the control is injected once, not stacked",
        html_once.count('id="sxng-super-ai-overview-thinking"') == 1,
        html_once.count('id="sxng-super-ai-overview-thinking"'),
    )
    ck("the change handler writes the cookie", "sxng_ai_thinking=" in html_once and "addEventListener" in html_once)
    # The dropdown's own help text is a promise to the visitor. It used to say an
    # answer generated at an explicit level is never stored in the shared cache --
    # which described the veto, not a protection, and it taught readers that
    # turning the control off was how to get caching. Assert the copy no longer
    # makes it. Scoped to the description element itself: 'shared cache' appears
    # nowhere else on this page, so the old `split(...)[1]` slice reached into the
    # cookie script and the assertion could never have failed for the right reason.
    desc_at = html_p.find('id="desc_sxng_ai_thinking"')
    desc_text = html_p[desc_at : desc_at + 700] if desc_at != -1 else ""
    ck("the description element was found to check", desc_at != -1, html_p[:200])
    ck(
        "the help text makes no cache promise it cannot keep",
        "shared cache" not in desc_text and "never stored" not in desc_text,
        desc_text[:300],
    )
    ck("nothing from the request is interpolated into the markup", "not-a-real-effort" not in html_junk)
    # Position matters as much as presence: the row belongs under the plugin's own
    # fieldset, not floating at the end of the page or inside an unrelated group.
    anchor_at = html_p.find("plugin_labelledbysuper_ai_overview")
    insert_at = html_p.find('id="sxng-super-ai-overview-thinking"')
    unrelated_at = html_p.find("Unrelated")
    ck(
        "the control sits between the plugin row and the next fieldset",
        -1 < anchor_at < insert_at < unrelated_at,
        (anchor_at, insert_at, unrelated_at),
    )

    # ============================================ 9. the cache door itself
    # One door, one contract: the store holds prose, and the only thing that can
    # keep a row out is the content gate. An explicit effort is a request-time
    # property of the UPSTREAM call; it says nothing about the row.
    print("=== 9. content, not the reader's preference, decides what is stored ===")
    probe_q = "a question asked only by this block"
    ck("a plain answer stores", put_answer(probe_q, "en-US", ANSWER) is True)
    ck("and reads back for anyone", answer_of(probe_q, "en-US") == ANSWER)
    ck(
        "a thinking answer is refused for wearing its markers, not for its author",
        put_answer(probe_q, "en-US", OPEN + REASON + CLOSE + ANSWER) is False and answer_of(probe_q, "en-US") == ANSWER,
    )
    ck(
        "a stripped thinking answer stores like any other",
        put_answer(
            probe_q + " two",
            "en-US",
            m.strip_reasoning_spans(OPEN + "\n" + REASON + "\n" + CLOSE + "\n\n" + ANSWER).strip(),
        )
        is True
        and answer_of(probe_q + " two", "en-US") == ANSWER,
    )
    ck(
        "a truncated finish reason still refuses",
        put_answer(probe_q + " three", "en-US", ANSWER, "length") is False
        and answer_of(probe_q + " three", "en-US") is None,
    )

    # ======================= 10. malformed bodies, and the cache scrub order
    print("=== 10. the routes reject malformed bodies, and the cache scrubs in client order ===")
    # Regressions from the 2026-12 latent-bug review (tree-cc506eb6be8af96f):
    #  - /stream trusted the types of q/context/prev_answer: a non-string
    #    crashed the handler (slice / re.findall / strip) as an unhandled 500.
    #  - /auxiliary-search ran .strip() on the query OUTSIDE its try/log
    #    boundary, so a non-string escaped as a bare 500 with no JSON envelope
    #    and no plugin log line.
    #  - the cache scrub composed the reasoning machine BEFORE the research
    #    one, so a literal reasoning opener inside a research payload (a
    #    verbatim remote title/snippet) truncated the stored answer while the
    #    client saw it whole -- the cache row and the page diverged.
    #
    # The bundled frontend always sends strings, so every case below needs a
    # hand-crafted body; what is asserted is what the route owes such a
    # client: a 4xx it can act on, not a stack trace it cannot.
    conn_m = FakeConn([plain_round(ANSWER)])
    set_conn(lambda url: (conn_m, "/v1/chat/completions"))
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client() as c:
        for field, bad in (("q", 5), ("q", ["x"]), ("context", 5), ("prev_answer", 5)):
            code_bad, _ = stream_post(c, dict(BASE, **{field: bad}))
            ck(f"stream rejects a non-string {field} with a 4xx", 400 <= code_bad < 500, code_bad)
        # null is what an absent field looks like on the wire: it coerces to
        # empty and streams on, it is not a client error.
        code_null, raw_null = stream_post(c, dict(BASE, q="null-coercion", prev_answer=None, context=None))
        ck(
            "a null prev_answer/context streams like an absent one",
            code_null == 200 and ANSWER in raw_null,
            (code_null, raw_null[:90]),
        )

    # Pin the ORDER the route actually composes, not the two machines in
    # isolation: recorders wrap the functions the route imported by name, so
    # a swap back to reasoning-first fails here even though both machines
    # still work. The body must be consumed inside the recording window --
    # Flask buffers a streamed response lazily, and the collector only runs
    # once the client has read it all.
    order = []
    real_research = routes.strip_research_spans
    real_reasoning = routes.strip_reasoning_spans

    def _rec_research(text):
        order.append("research")
        return real_research(text)

    def _rec_reasoning(text):
        order.append("reasoning")
        return real_reasoning(text)

    routes.strip_research_spans = _rec_research
    routes.strip_reasoning_spans = _rec_reasoning
    try:
        conn_o = FakeConn([plain_round(ANSWER)])
        set_conn(lambda url: (conn_o, "/v1/chat/completions"))
        m._TOOL_SUPPORT_CACHE.clear()
        with make_client("none") as c:
            stream_post(c, dict(BASE, q="scrub-order-check"))
    finally:
        routes.strip_research_spans = real_research
        routes.strip_reasoning_spans = real_reasoning
    ck("the cache scrub composes research before reasoning, like the client", order == ["research", "reasoning"], order)

    # And the composed order really is the safe one. A research payload
    # carries verbatim remote strings, defanged only against the research
    # tokens, so a drifted reasoning opener inside one is exactly what a
    # hostile page can plant. Both directions are asserted: the check has
    # teeth in both, and a future swap of either machine shows up here.
    # Markers come from the recovered emitter pair and the research module
    # -- never written as literals in this file.
    _payload = (
        "PRE "
        + m.RESEARCH_OPEN_TOKEN
        + "capital of france\n"
        + json.dumps({"s": [{"t": "x " + OPEN + " y"}], "n": 1}, ensure_ascii=False)
        + m.RESEARCH_CLOSE_TOKEN
        + " POST"
    )
    research_first = m.strip_reasoning_spans(m.strip_research_spans(_payload))
    reasoning_first = m.strip_research_spans(m.strip_reasoning_spans(_payload))
    ck(
        "research-first scrub keeps the text after a drifted opener",
        "POST" in research_first,
        mask(research_first)[:90],
    )
    ck(
        "reasoning-first is the order that loses it (teeth in the other direction)",
        "POST" not in reasoning_first,
        mask(reasoning_first)[:90],
    )

    # /auxiliary-search: a non-string query must stay inside the route's
    # error boundary -- a 4xx in the route's own JSON envelope -- while the
    # documented blank-query path still answers 200 {'results': []}.
    if isinstance(attr_of(plg, "api_key"), str):
        with make_client() as c:
            r_bad = c.post("/super-ai-overview/auxiliary-search", json={"query": 5, "tk": sign()}, headers=LANG)
            ck(
                "auxiliary-search rejects a non-string query with a 4xx",
                400 <= r_bad.status_code < 500,
                r_bad.status_code,
            )
            ck(
                "and answers in its own JSON envelope",
                r_bad.is_json and isinstance(r_bad.get_json(), dict) and "results" in r_bad.get_json(),
                r_bad.get_data(as_text=True)[:120],
            )
            r_empty = c.post("/super-ai-overview/auxiliary-search", json={"query": "   ", "tk": sign()}, headers=LANG)
            ck(
                "a blank query still takes the documented 200 path",
                r_empty.status_code == 200 and r_empty.get_json() == {"results": []},
                (r_empty.status_code, r_empty.get_data(as_text=True)[:120]),
            )

finally:
    set_conn(real_conn)
    shutil.rmtree(CACHE_DIR, ignore_errors=True)

print(f"\nPASS {P}  FAIL {F}")
sys.exit(1 if F else 0)
