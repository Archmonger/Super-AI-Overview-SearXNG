import importlib
import os
import sys
import types

# Import the package's pure modules plus the plugin class, without booting a
# SearXNG app. Run this in the container: search.py/plugin.py import Flask and
# searx.plugins, which only the container has.
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else REPO_ROOT)
# The SearXNG install root, not the venv: searx is a source tree next to the
# venv, so importing it needs /usr/local/searxng on the path explicitly.
if os.path.isdir("/usr/local/searxng"):
    sys.path.insert(0, "/usr/local/searxng")

research = importlib.import_module("super_ai_overview.research")
search = importlib.import_module("super_ai_overview.search")
plugin = importlib.import_module("super_ai_overview.plugin")


class _Namespace:
    pass


# One flat namespace so every assertion below keeps reading `m.NAME`; the split
# moved names between modules but not their identity.
m = _Namespace()
for _mod in (research, search, plugin):
    for _k, _v in vars(_mod).items():
        if not _k.startswith("__"):
            setattr(m, _k, _v)

P, F = 0, 0


def ck(name, cond, extra=""):
    # `extra` matches thinktest.py's signature: the citation-reason cases need
    # to print the value that came back, and a suite that can only name the
    # assertion leaves you guessing which of the engine mappings misfired.
    global P, F
    if cond:
        P += 1
    else:
        F += 1
        print("  FAIL", name, (":: " + str(extra)[:220]) if extra != "" else "")


OPEN, CLOSE = m.RESEARCH_OPEN_TOKEN, m.RESEARCH_CLOSE_TOKEN

ck("tokens distinct", OPEN != CLOSE)
ck("tokens non-empty", bool(OPEN) and bool(CLOSE))
ck("strip removes whole span", m.strip_research_spans("a" + OPEN + "q\n{}" + CLOSE + "b") == "ab")
ck("strip drops unterminated tail", m.strip_research_spans("a" + OPEN + "q") == "a")
ck("strip drops stray close", m.strip_research_spans("a" + CLOSE + "b") == "ab")
ck("strip no-op on plain", m.strip_research_spans("plain answer [1]") == "plain answer [1]")
ck("strip empty", m.strip_research_spans("") == "")
ck("strip nested keeps outer text", m.strip_research_spans("x" + OPEN + OPEN + "y" + CLOSE + "z") == "xz")

ck("defang removes open", m.defang_research_tokens("hi" + OPEN + "there") == "hithere")
ck("defang removes close", m.defang_research_tokens("hi" + CLOSE) == "hi")
ck("defang leaves ordinary text", m.defang_research_tokens("a [b] c") == "a [b] c")
ck("defang non-str passthrough", m.defang_research_tokens(None) is None)
ck("defang idempotent", m.defang_research_tokens(m.defang_research_tokens(OPEN + OPEN + "z")) == "z")
# The hazard that motivated defang: reassembly of two halves must not re-form a token.
half = m.defang_research_tokens(OPEN[:3] + OPEN + OPEN[3:])
ck("defang blocks reassembly", OPEN not in half)

ds = m._defang_sources([{"u": "http://x/" + CLOSE, "t": "T" + OPEN, "s": "ok", "f": ""}, "junk", None])
ck("defang_sources drops junk", len(ds) == 1)
ck("defang_sources cleans url", CLOSE not in ds[0]["u"])
ck("defang_sources cleans title", OPEN not in ds[0]["t"])
ck("defang_sources keeps safe field", ds[0]["s"] == "ok")
ck("defang_sources non-list", m._defang_sources(None) == [])

n = m._normalise_search_query
ck("norm plain", n("  aurora borealis ") == "aurora borealis")
ck("norm strips quotes", n('"aurora borealis"') == "aurora borealis")
ck("norm strips search-for", n("Search for the aurora borealis") == "the aurora borealis")
ck("norm strips look up", n("look up   aurora   borealis") == "aurora borealis")
ck("norm collapses ws", n("a  b\tc") == "a b c")
ck("norm non-str", n(None) == "" and n(5) == "")
ck("norm caps length", len(n("x" * 900)) == m.WEB_SEARCH_QUERY_CHARS)
ck("norm empty-ish", n("''") == "")

# SimpleNamespace, not a dict: the shim forwards by attribute, which is what a
# real Werkzeug request is. A dict here would only prove that dicts are dicts.
cap = m._CapturedRequest(types.SimpleNamespace(preferences="P", headers="H"))
ck("captured passthrough", cap.preferences == "P" and cap.headers == "H")
ck("captured unwrap", cap._get_current_object().preferences == "P")
ck("captured unwrap identity", cap._get_current_object() is cap._request)
try:
    _ = cap.no_such_attribute
    ck("captured missing attr raises", False)
except AttributeError:
    ck("captured missing attr raises", True)


# ---- why a citation could not resolve ------------------------------------
#
# The hover text on an unresolved pill is the only thing that tells a reader
# their engines were rate-limited rather than the model being wrong, so the
# mapping from SearXNG's exception names to human labels is worth asserting on
# its own. Nothing else covers it: the browser suites inject the reason string
# through the harness and never run the server that produces it, so a mutation
# that stopped computing it left every browser suite green.
#
# __new__ rather than the constructor: _load_config reads the environment and
# opens the answer cache, none of which this pure mapping depends on.
class _Search:
    def __init__(self, entries):
        self.result_container = types.SimpleNamespace(unresponsive_engines=list(entries))


EFR = m.SXNGPlugin._engine_failure_reason
blank = object.__new__(m.SXNGPlugin)

ck("no engines recorded yields no reason", EFR(blank, _Search([])) == "", repr(EFR(blank, _Search([]))))
ck("a missing result container is not an error", EFR(blank, types.SimpleNamespace(result_container=None)) == "")
ck("no result container attribute at all is not an error", EFR(blank, object()) == "")
ck(
    "a rate limit is named as an HTTP status",
    EFR(blank, _Search([("google", "searx.exceptions.SearxEngineTooManyRequestsException", False)]))
    == "google: HTTP 429",
    EFR(blank, _Search([("google", "searx.exceptions.SearxEngineTooManyRequestsException", False)])),
)
ck(
    "a captcha is named as a captcha, not as a bare status",
    "CAPTCHA" in EFR(blank, _Search([("google", "searx.exceptions.SearxEngineCaptchaException", True)])),
)
ck(
    "access denied reads as HTTP 403",
    EFR(blank, _Search([("ddg", "searx.exceptions.SearxEngineAccessDeniedException", False)])) == "ddg: HTTP 403",
)
ck("a bare timeout string maps too", EFR(blank, _Search([("bing", "timeout", False)])) == "bing: timeout")
ck(
    "an unknown exception keeps its class tail rather than vanishing",
    EFR(blank, _Search([("x", "searx.exceptions.SearxEngineXPathException", False)])) == "x: SearxEngineXPathException",
    EFR(blank, _Search([("x", "searx.exceptions.SearxEngineXPathException", False)])),
)
ck(
    "an empty error type still names the engine",
    EFR(blank, _Search([("y", "", False)])) == "y: error",
    repr(EFR(blank, _Search([("y", "", False)]))),
)
ck(
    "several engines are joined deterministically",
    EFR(blank, _Search([("zeta", "timeout", False), ("alpha", "timeout", False)])) == "alpha: timeout, zeta: timeout",
    EFR(blank, _Search([("zeta", "timeout", False), ("alpha", "timeout", False)])),
)

many = EFR(
    blank,
    _Search([(f"engine{i:02d}", "searx.exceptions.SearxEngineTooManyRequestsException", False) for i in range(40)]),
)
ck(
    "the reason is bounded so it cannot bloat every search page",
    len(many) <= m.SXNGPlugin._ENGINE_FAILURE_CHARS,
    f"{len(many)} > {m.SXNGPlugin._ENGINE_FAILURE_CHARS}",
)
ck(
    "a trimmed reason ends cleanly, not on a dangling separator",
    many.endswith("\u2026") and not many.endswith(" \u2026") and not many.endswith(","),
    repr(many[-12:]),
)
# SearXNG appends "(suspended_time=86400)" to these messages, so the label has
# to survive the suffix rather than match the class name exactly.
ck(
    "a suspended_time suffix does not defeat the label",
    EFR(blank, _Search([("g", ("searx.exceptions.SearxEngineTooManyRequestsException (suspended_time=3660)"), True)]))
    == "g: HTTP 429",
    EFR(blank, _Search([("g", ("searx.exceptions.SearxEngineTooManyRequestsException (suspended_time=3660)"), True)])),
)
ck(
    "a malformed entry is skipped, and the good ones survive",
    EFR(blank, _Search([("ok", "timeout", False), ("broken",), None])) == "ok: timeout",
    repr(EFR(blank, _Search([("ok", "timeout", False), ("broken",), None]))),
)

ck("budget positive", m.WEB_SEARCH_BUDGET_SEC > 0)
ck("call budget sane", 1 <= m.WEB_SEARCH_MAX_CALLS_DEFAULT <= m.WEB_SEARCH_MAX_CALLS_CAP <= 8)
ck("round backstop still bounds rounds", 1 <= m.WEB_SEARCH_MAX_ROUNDS_CAP <= 8)
ck("schema names tool", m.WEB_SEARCH_TOOL_SCHEMA["function"]["name"] == m.WEB_SEARCH_TOOL_NAME)
ck("schema requires query", m.WEB_SEARCH_TOOL_SCHEMA["function"]["parameters"]["required"] == ["query"])

print(f"\nPASS {P}  FAIL {F}")
sys.exit(1 if F else 0)
