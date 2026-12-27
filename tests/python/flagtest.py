"""Host test for the thinking effort model: the request body and the vocabulary.

Run against the package:

    python3 flagtest.py [import-root] [path-to-super-ai-overview.env]

``import-root`` defaults to the repository root; pass another checkout's root to
test a candidate package. The optional env file supplies ``LLM_EXTRA_BODY``.

Why this file keeps being rewritten rather than extended: it is the only thing
standing between a change to the thinking knobs and a silent production
regression. It began as a test of strip_reasoning_suppression(), which had no
callers -- 22 green assertions certifying a function nothing ran. It then tested
the boolean reasoning_request_body(), and the effort refactor makes every one of
those cases wrong, because there is no longer a boolean to pass.

What is asserted here is the MAPPING, exhaustively: five efforts, and for each one
exactly which keys appear in the upstream body. The env-driven default lives in
_load_config and is checked in-container by thinktest.py, which can boot the
plugin; this file imports the pure reasoning and cache modules.
"""

import json
import os
import pathlib
import re
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
IMPORT_ROOT = sys.argv[1] if len(sys.argv) > 1 else REPO_ROOT
sys.path.insert(0, IMPORT_ROOT)

from super_ai_overview import cache as _cache_mod
from super_ai_overview import reasoning as _reasoning_mod

# The whole package as one text, for the "nothing in the shipped source" checks.
_PKG_DIR = pathlib.Path(IMPORT_ROOT) / "super_ai_overview"
src = "\n".join(p.read_text(encoding="utf-8") for p in sorted(_PKG_DIR.rglob("*.py")))

# One namespace for the lookup helpers below, built from the real modules so the
# sentinel/`need` control keeps working when a candidate lacks a helper.
ns = {}
ns.update(vars(_reasoning_mod))
ns.update(vars(_cache_mod))


MISSING = "<<absent>>"


def need(name):
    """Fetch a required helper, or a sentinel that makes every assertion on it fail.

    This file is also aimed at older artifacts as an A/B control. Letting the
    module-level lookup raise means the control dies before it can print a single
    verdict, and a run with no verdict is worse than a run with fifty failures:
    `grep -c FAIL` on a traceback reads as zero failures, which looks like the
    assertions have no teeth when the opposite is true.
    """
    return ns.get(name, MISSING)


_raw_build = need("reasoning_request_body")
_raw_resolve = need("resolve_thinking_effort")
_raw_cache = need("AnswerCache")


# Thin dispatchers so every call site stays readable while an absent helper turns
# into a failed assertion rather than a TypeError that ends the run.
def build(extra_body, effort):
    return call(_raw_build, extra_body, effort)


def resolve(cookie_value, default):
    return call(_raw_resolve, cookie_value, default)


def door_params(name):
    """Parameter names of AnswerCache.get/put, or MISSING when the class is absent.

    Used to assert the doors take no reasoning preference. Signature rather than
    behaviour: calling get() with an extra positional argument cannot distinguish
    "the veto is gone" from "the veto exists and this input did not trip it", and a
    method that later grew **kwargs would make such a test pass while broken.
    """
    import inspect

    if _raw_cache is MISSING:
        return MISSING
    try:
        return list(inspect.signature(getattr(_raw_cache, name)).parameters)
    except (TypeError, ValueError, AttributeError):
        return MISSING


def mk_cache():
    """A throwaway AnswerCache on its own temp database.

    A fresh file per assertion, not one shared store: rows are keyed by
    (query, lang), so a shared database lets one assertion's write satisfy
    another's read and report a pass for the wrong reason.
    """
    if _raw_cache is MISSING:
        return MISSING
    import tempfile

    d = tempfile.mkdtemp(prefix="sxng-flag-")
    return _raw_cache(os.path.join(d, "answers.sqlite3"), ttl_sec=3 * 86400.0, max_rows=5000, enabled=True)


def cache_put(answer, finish_reason=None, query="k", lang="en"):
    """Store through a fresh cache and report what put() returned, never raise."""
    con = mk_cache()
    if con is MISSING or _raw_cache is MISSING:
        return MISSING
    try:
        return _raw_cache.put(con, query, lang, answer, finish_reason)
    except Exception as exc:  # noqa: BLE001 - helper turns failures into a result
        return f"<<raised {type(exc).__name__}>>"


EFFORTS = ns.get("THINKING_EFFORTS", ())
DEFAULT = ns.get("THINKING_EFFORT_DEFAULT", MISSING)
if EFFORTS == MISSING:
    EFFORTS = ()


def call(fn, *a, **k):
    """Invoke a helper that may be absent, failing the assertion instead of the run."""
    if fn is MISSING:
        return MISSING
    try:
        return fn(*a, **k)
    except Exception as exc:  # noqa: BLE001 - helper turns failures into a result
        return f"<<raised {type(exc).__name__}>>"


def is_absent(v):
    return isinstance(v, str) and (v == MISSING or v.startswith("<<"))


# Prove behaviour against what a deployment actually configures, not a
# transcription of it. The suppression keys come from the environment, or from an
# env-file passed as the second argument, so the mapping is tested against the
# real JSON a gateway is sent. It refuses to run against a body with nothing to
# suppress: stripping keys nobody sent would pass every assertion while proving
# nothing.
#
# A deployment that keeps the thinking switches in LLM_THINKING_EFFORT has no
# blob at all, which is the recommended configuration and must not kill the
# suite. Reading the real value guards against transcribing it wrongly, not
# against it being absent, so fall back to a canonical body -- and say which was
# used, since a truncated env file and a deliberate one look identical here.
CANONICAL_EXTRA_BODY = {
    "reasoning_effort": "none",
    "chat_template_kwargs": {"enable_thinking": False},
    "top_p": 0.95,
}


def _resolve_extra_body(argv):
    if len(argv) > 2:
        try:
            with open(argv[2], encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            sys.exit(f"FAIL: cannot read {argv[2]}: {exc}")
        raw = re.search(r"^LLM_EXTRA_BODY=(.*)$", text, re.MULTILINE)
        if raw:
            return json.loads(raw.group(1).strip().strip('"')), "deployment"
        print(f"NOTE: {argv[2]} carries no LLM_EXTRA_BODY; testing suppression against a canonical body.")
        return dict(CANONICAL_EXTRA_BODY), "canonical"
    env = os.getenv("LLM_EXTRA_BODY", "").strip()
    if env:
        return json.loads(env), "environment"
    print(
        "NOTE: no LLM_EXTRA_BODY in the environment either; using the canonical "
        "suppression body. Pass the deployment's env file as the second argument "
        "to test against the value it really sends."
    )
    return dict(CANONICAL_EXTRA_BODY), "canonical"


REAL, REAL_SOURCE = _resolve_extra_body(sys.argv)
print(f"REAL LLM_EXTRA_BODY keys: {list(REAL.keys())} (from {REAL_SOURCE})")
assert REAL, "meaningless against an empty extra_body"
assert "reasoning_effort" in REAL or "enable_thinking" in str(REAL), (
    "the configured extra_body suppresses nothing, so the effort mapping cannot be tested"
)

passes = 0
fails = []


def ck(name, cond, extra=""):
    global passes
    detail = ("  :: " + str(extra)[:200]) if (not cond and extra != "") else ""
    print(("  PASS " if cond else "  FAIL ") + name + detail)
    if cond:
        passes += 1
    else:
        fails.append(name)


snapshot = json.dumps(REAL, sort_keys=True)


def tpl_of(b):
    v = b.get("chat_template_kwargs")
    return v if isinstance(v, dict) else {}


print("--- the vocabulary itself ---")
ck(
    "the five efforts are exactly unset/none/low/medium/high",
    list(EFFORTS) == ["unset", "none", "low", "medium", "high"],
    EFFORTS,
)
ck("the deployment fallback is low", DEFAULT == "low", DEFAULT)
ck("every effort maps to a body without raising", all(isinstance(build(REAL, e), dict) for e in EFFORTS))
ck(
    "an effort outside the vocabulary is treated as unset",
    build(REAL, "bogus") == build(REAL, "unset"),
    build(REAL, "bogus"),
)

print("--- unset: hands the operator's body over untouched ---")
unset = build(REAL, "unset")
ck(
    "unset keeps the suppression keys",
    unset.get("reasoning_effort") == REAL.get("reasoning_effort")
    and tpl_of(unset).get("enable_thinking") == tpl_of(REAL).get("enable_thinking"),
    unset,
)
ck("unset is identical to the configured body", unset == REAL, unset)
ck("unset on an empty body stays empty", build({}, "unset") == {})
ck("unset does not invent a reasoning_effort", "reasoning_effort" not in build({}, "unset"))

print("--- none: the only way to stop thinking ---")
none_body = build({}, "none")
ck("none forces reasoning_effort=none", none_body.get("reasoning_effort") == "none", none_body)
ck("none forces enable_thinking=False", tpl_of(none_body).get("enable_thinking") is False, none_body)
forced = build(
    {"reasoning_effort": "high", "chat_template_kwargs": {"enable_thinking": True, "do_sample": True}}, "none"
)
ck(
    "none overrides a route that thinks by default",
    forced.get("reasoning_effort") == "none" and forced["chat_template_kwargs"]["enable_thinking"] is False,
    forced,
)
ck("none keeps unrelated template keys", forced["chat_template_kwargs"].get("do_sample") is True)
ck("none on the real body is stable", build(REAL, "none") == REAL, build(REAL, "none"))

print("--- low/medium/high: ask for thinking and forward the level ---")
for lvl in ("low", "medium", "high"):
    b = build(REAL, lvl)
    ck(f"{lvl} sets reasoning_effort={lvl}", b.get("reasoning_effort") == lvl, b)
    ck(f"{lvl} strips the operator's suppression", tpl_of(b).get("enable_thinking") is not False, b)
    ck(f"{lvl} asks for thinking in the chat-template dialect too", tpl_of(b).get("enable_thinking") is True, b)
    ck(
        f"{lvl} keeps unrelated keys",
        all(k in b for k in REAL if k not in ("reasoning_effort", "chat_template_kwargs")),
        b,
    )
    ck(f"{lvl} is not the same body as none", build(REAL, lvl) != build(REAL, "none"))
ck(
    "the three levels are mutually distinct",
    len({json.dumps(build(REAL, l), sort_keys=True) for l in ("low", "medium", "high")}) == 3,
)
ck(
    "an explicit effort differs from unset on the real body",
    build(REAL, "low") != build(REAL, "unset"),
    (build(REAL, "low"), build(REAL, "unset")),
)
ck("no effort ever leaves the operator body mutated", json.dumps(REAL, sort_keys=True) == snapshot)

# The returned mapping must be the caller's to own. The route does
# body.update(reasoning_request_body(...)), so a returned reference into the
# shared extra_body would let one request's edits land on every later one --
# the same class of leak as mutating the input, and invisible unless the
# result is written through.
for e in EFFORTS:
    b = build(REAL, e)
    ck(f"{e}: the returned body is not the operator's own mapping", b is not REAL)
    ck(
        f"{e}: the nested template dict is not shared with the operator body",
        not isinstance(REAL.get("chat_template_kwargs"), dict)
        or b.get("chat_template_kwargs") is not REAL.get("chat_template_kwargs"),
    )
    b["polluted_top"] = True
    if isinstance(b.get("chat_template_kwargs"), dict):
        b["chat_template_kwargs"]["polluted_nested"] = True
    ck(
        f"{e}: writing through does not reach the operator body",
        json.dumps(REAL, sort_keys=True) == snapshot,
        list(REAL.keys()),
    )

print("--- the cache doors take no reasoning preference ---")
# The veto these assertions replaced was the bug: get()/put() refused a visitor
# whose cookie asked the model to think, so turning the control on silently
# disabled the cache for that visitor's every future question -- while the rows it
# withheld held prose, the chain of thought having been stripped at the writer.
# Asserted as signatures, not behaviour, for the reason in door_params().
for door in ("get", "put"):
    params = door_params(door)
    ck(f"{door}() exists and takes no thinking argument", isinstance(params, list) and "thinking" not in params, params)
ck(
    "the veto's predicate is gone, so it cannot be reattached by one call site",
    ns.get("reasoning_expected") is None,
    sorted(k for k in ns if "expected" in k),
)
ck(
    "nothing in the shipped source asks the effort whether to cache",
    "thinking_expected" not in src and not re.search(r"self\.cache\.get\(q, lang,\s*reasoning_expected", src),
    "a cache door is still handed the effort",
)
# Content, not the reader, is what keeps a row out. These are the only refusals
# that remain, and each is load-bearing.
ck("an empty answer is refused", cache_put("") is False)
ck("an upstream error notice is refused", cache_put("\u26a0\ufe0f API error 500") is False)
ck("a truncated finish reason is refused", cache_put("a real answer", "length") is False)
ck("the same text with no finish reason is stored", cache_put("a real answer") is True)

print("--- cookie resolution ---")
ck("a known cookie wins over the default", resolve("high", "none") == "high")
ck("the default is used when there is no cookie", resolve(None, "medium") == "medium")
ck(
    "a stale on/off cookie from an older build falls back to the default",
    resolve("on", "unset") == "unset" and resolve("off", "low") == "low",
)
ck("case and padding are tolerated", resolve("  HIGH ", "none") == "high")
ck("a cookie cannot smuggle in an unknown value", resolve("ultra", "low") == "low")
ck(
    "a broken deployment default cannot yield an unknown effort",
    resolve(None, "nonsense") == DEFAULT,
    resolve(None, "nonsense"),
)
ck("Server default is the first option, so an unselected control still reads it", EFFORTS[:1] == ("unset",), EFFORTS)
ck("the declared deployment fallback is low", DEFAULT == "low", DEFAULT)
ck(
    "an explicit Server-default cookie inherits the deployment level",
    resolve("unset", "none") == "none" and resolve("unset", "high") == "high",
)
ck("an explicit unset deployment stays unset", resolve("unset", "unset") == "unset")
ck("case and padding around Server default are tolerated", resolve("  UNSET ", "low") == "low")

print("--- display selection ---")
display = ns.get("thinking_display_effort", MISSING)
ck(
    "a fresh browser is shown Server default, not the deployment level",
    call(display, None) == "unset",
    call(display, None),
)
ck("a known cookie is shown as itself", call(display, "high") == "high", call(display, "high"))
ck(
    "an explicit Server-default cookie is shown as Server default",
    call(display, "unset") == "unset",
    call(display, "unset"),
)
ck(
    "a stale or hand-edited cookie still shows Server default",
    call(display, "on") == "unset" and call(display, "ultra") == "unset",
    (call(display, "on"), call(display, "ultra")),
)
ck("display tolerates case and padding", call(display, "  HIGH ") == "high", call(display, "  HIGH "))

print("--- unrelated keys and hostile inputs ---")
mixed = {
    "reasoning_effort": "none",
    "chat_template_kwargs": {"enable_thinking": False, "do_sample": True},
    "top_p": 0.9,
    "stop": ["\n\n"],
    "response_format": {"type": "json_object"},
}
m2 = build(mixed, "high")
ck("top_p kept", m2.get("top_p") == 0.9)
ck("stop kept", m2.get("stop") == ["\n\n"])
ck("nested non-template dict kept", m2.get("response_format") == {"type": "json_object"})
ck(
    "sibling template key kept",
    m2.get("chat_template_kwargs") == {"do_sample": True, "enable_thinking": True},
    m2.get("chat_template_kwargs"),
)
ck("None -> {} without raising", build(None, "unset") == {} and isinstance(build(None, "none"), dict))
ck("list -> {} on the unset path", build([], "unset") == {})
ck("str -> {} on the unset path", build("nope", "unset") == {})
ck(
    "non-dict chat_template_kwargs is not crashed on",
    isinstance(build({"chat_template_kwargs": "notadict"}, "high"), dict),
)
ck(
    "a string chat_template_kwargs survives the none path untouched",
    build({"chat_template_kwargs": "raw"}, "none").get("chat_template_kwargs") == "raw",
)
ck(
    "key match is case-sensitive (no accidental removal)",
    build({"REASONING_EFFORT": "x"}, "none")
    == {"REASONING_EFFORT": "x", "reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False}},
    build({"REASONING_EFFORT": "x"}, "none"),
)

print(f"\nPASS {passes}  FAIL {len(fails)}")
sys.exit(1 if fails else 0)
