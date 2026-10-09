import re, importlib.util, sys, types, os
# Load the plugin module the way the other host suites do: import the file as a
# module and reach the functions, without needing a SearXNG app.
spec = importlib.util.spec_from_file_location("super_ai_overview_mod", sys.argv[1])
m = importlib.util.module_from_spec(spec)
sys.modules["super_ai_overview_mod"] = m
spec.loader.exec_module(m)

P, F = 0, 0
def ck(name, cond):
    global P, F
    if cond: P += 1
    else:
        F += 1
        print("  FAIL", name)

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
ck("norm strips search-for", n('Search for the aurora borealis') == "the aurora borealis")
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
    cap.no_such_attribute
    ck("captured missing attr raises", False)
except AttributeError:
    ck("captured missing attr raises", True)

ck("budget positive", m.WEB_SEARCH_BUDGET_SEC > 0)
ck("call budget sane", 1 <= m.WEB_SEARCH_MAX_CALLS_DEFAULT <= m.WEB_SEARCH_MAX_CALLS_CAP <= 8)
ck("round backstop still bounds rounds", 1 <= m.WEB_SEARCH_MAX_ROUNDS_CAP <= 8)
ck("schema names tool", m.WEB_SEARCH_TOOL_SCHEMA["function"]["name"] == m.WEB_SEARCH_TOOL_NAME)
ck("schema requires query", m.WEB_SEARCH_TOOL_SCHEMA["function"]["parameters"]["required"] == ["query"])

print(f"\nPASS {P}  FAIL {F}")
sys.exit(1 if F else 0)
