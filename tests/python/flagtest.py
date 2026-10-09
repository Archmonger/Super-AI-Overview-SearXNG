"""Host test for the thinking effort model: the request body and the vocabulary.

Run against a copy of the plugin:

    python3 flagtest.py <path-to-super_ai_overview.py> [path-to-super-ai-overview.env]

Why this file keeps being rewritten rather than extended: it is the only thing
standing between a change to the thinking knobs and a silent production
regression. It began as a test of strip_reasoning_suppression(), which had no
callers -- 22 green assertions certifying a function nothing ran. It then tested
the boolean reasoning_request_body(), and the effort refactor makes every one of
those cases wrong, because there is no longer a boolean to pass.

What is asserted here is the MAPPING, exhaustively: five efforts, and for each one
exactly which keys appear in the upstream body. The env-driven default lives in
_load_config and is checked in-container by thinktest.py, which can boot the
plugin; this file execs the module region and so covers the pure functions.

The cache block region is extracted by line anchors so the real shipped functions
are exercised, not a transcription of them.
"""
import hashlib
import os
import json
import re
import sqlite3
import sys
import threading
import time
import typing

DEFAULT_PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "super_ai_overview.py")
path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PLUGIN
src = open(path).read()
lines = src.split("\n")
start = next(i for i, l in enumerate(lines) if l == "# Server-side answer cache")
end = next(i for i, l in enumerate(lines) if l.startswith("if typing.TYPE_CHECKING:"))


class _Log:
    def warning(self, *a):
        pass

    def info(self, *a):
        pass

    def error(self, *a):
        pass


# Same namespace the cache test injects, so the block execs identically. re is in
# the plugin's real module scope and the scrubber compiles a pattern there.
ns = {"typing": typing, "json": json, "re": re, "logger": _Log(), "PLUGIN_NAME": "TEST",
      "sqlite3": sqlite3, "time": time, "hashlib": hashlib, "threading": threading,
      "CACHE_TTL_DAYS_DEFAULT": 3, "CACHE_MAX_ROWS_DEFAULT": 5000,
      "ERROR_MARKER": "\u26a0\ufe0f"}
exec(compile("\n".join(lines[start:end]), "<blk>", "exec"), ns)


MISSING = '<<absent>>'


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
_raw_expected = need("reasoning_expected")
_raw_resolve = need("resolve_thinking_effort")


# Thin dispatchers so every call site stays readable while an absent helper turns
# into a failed assertion rather than a TypeError that ends the run.
def build(extra_body, effort):
    return call(_raw_build, extra_body, effort)


def expected(effort):
    return call(_raw_expected, effort)


def resolve(cookie_value, default):
    return call(_raw_resolve, cookie_value, default)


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
    except Exception as exc:
        return '<<raised %s>>' % type(exc).__name__


def is_absent(v):
    return isinstance(v, str) and (v == MISSING or v.startswith('<<'))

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
            text = open(argv[2], encoding='utf-8').read()
        except OSError as exc:
            sys.exit("FAIL: cannot read %s: %s" % (argv[2], exc))
        raw = re.search(r"^LLM_EXTRA_BODY=(.*)$", text, re.M)
        if raw:
            return json.loads(raw.group(1).strip().strip('"')), "deployment"
        print("NOTE: %s carries no LLM_EXTRA_BODY; testing suppression against a "
              "canonical body." % argv[2])
        return dict(CANONICAL_EXTRA_BODY), "canonical"
    env = os.getenv("LLM_EXTRA_BODY", "").strip()
    if env:
        return json.loads(env), "environment"
    print("NOTE: no LLM_EXTRA_BODY in the environment either; using the canonical "
          "suppression body. Pass the deployment's env file as the second argument "
          "to test against the value it really sends.")
    return dict(CANONICAL_EXTRA_BODY), "canonical"


REAL, REAL_SOURCE = _resolve_extra_body(sys.argv)
print("REAL LLM_EXTRA_BODY keys: %s (from %s)" % (list(REAL.keys()), REAL_SOURCE))
assert REAL, "meaningless against an empty extra_body"
assert "reasoning_effort" in REAL or "enable_thinking" in str(REAL), \
    "the configured extra_body suppresses nothing, so the effort mapping cannot be tested"

passes = 0
fails = []


def ck(name, cond, extra=''):
    global passes
    detail = ('  :: ' + str(extra)[:200]) if (not cond and extra != '') else ''
    print(('  PASS ' if cond else '  FAIL ') + name + detail)
    if cond:
        passes += 1
    else:
        fails.append(name)


snapshot = json.dumps(REAL, sort_keys=True)


def tpl_of(b):
    v = b.get("chat_template_kwargs")
    return v if isinstance(v, dict) else {}


print("--- the vocabulary itself ---")
ck("the five efforts are exactly none/unset/low/medium/high",
   list(EFFORTS) == ["none", "unset", "low", "medium", "high"], EFFORTS)
ck("the default is unset", DEFAULT == "unset", DEFAULT)
ck("every effort maps to a body without raising",
   all(isinstance(build(REAL, e), dict) for e in EFFORTS))
ck("an effort outside the vocabulary is treated as the default",
   build(REAL, "bogus") == build(REAL, DEFAULT), build(REAL, "bogus"))

print("--- unset: hands the operator's body over untouched ---")
unset = build(REAL, "unset")
ck("unset keeps the suppression keys",
   unset.get("reasoning_effort") == REAL.get("reasoning_effort")
   and tpl_of(unset).get("enable_thinking") == tpl_of(REAL).get("enable_thinking"), unset)
ck("unset is identical to the configured body", unset == REAL, unset)
ck("unset on an empty body stays empty", build({}, "unset") == {})
ck("unset does not invent a reasoning_effort", "reasoning_effort" not in build({}, "unset"))

print("--- none: the only way to stop thinking ---")
none_body = build({}, "none")
ck("none forces reasoning_effort=none", none_body.get("reasoning_effort") == "none", none_body)
ck("none forces enable_thinking=False", tpl_of(none_body).get("enable_thinking") is False, none_body)
forced = build({"reasoning_effort": "high",
                "chat_template_kwargs": {"enable_thinking": True, "do_sample": True}}, "none")
ck("none overrides a route that thinks by default",
   forced.get("reasoning_effort") == "none"
   and forced["chat_template_kwargs"]["enable_thinking"] is False, forced)
ck("none keeps unrelated template keys", forced["chat_template_kwargs"].get("do_sample") is True)
ck("none on the real body is stable", build(REAL, "none") == REAL, build(REAL, "none"))

print("--- low/medium/high: ask for thinking and forward the level ---")
for lvl in ("low", "medium", "high"):
    b = build(REAL, lvl)
    ck("%s sets reasoning_effort=%s" % (lvl, lvl), b.get("reasoning_effort") == lvl, b)
    ck("%s strips the operator's suppression" % lvl, tpl_of(b).get("enable_thinking") is not False, b)
    ck("%s asks for thinking in the chat-template dialect too" % lvl,
       tpl_of(b).get("enable_thinking") is True, b)
    ck("%s keeps unrelated keys" % lvl,
       all(k in b for k in REAL if k not in ("reasoning_effort", "chat_template_kwargs")), b)
    ck("%s is not the same body as none" % lvl, build(REAL, lvl) != build(REAL, "none"))
ck("the three levels are mutually distinct",
   len({json.dumps(build(REAL, l), sort_keys=True) for l in ("low", "medium", "high")}) == 3)
ck("an explicit effort differs from unset on the real body",
   build(REAL, "low") != build(REAL, "unset"), (build(REAL, "low"), build(REAL, "unset")))
ck("no effort ever leaves the operator body mutated", json.dumps(REAL, sort_keys=True) == snapshot)

# The returned mapping must be the caller's to own. The route does
# body.update(reasoning_request_body(...)), so a returned reference into the
# shared extra_body would let one request's edits land on every later one --
# the same class of leak as mutating the input, and invisible unless the
# result is written through.
for e in EFFORTS:
    b = build(REAL, e)
    ck("%s: the returned body is not the operator's own mapping" % e, b is not REAL)
    ck("%s: the nested template dict is not shared with the operator body" % e,
       not isinstance(REAL.get("chat_template_kwargs"), dict)
       or b.get("chat_template_kwargs") is not REAL.get("chat_template_kwargs"))
    b["polluted_top"] = True
    if isinstance(b.get("chat_template_kwargs"), dict):
        b["chat_template_kwargs"]["polluted_nested"] = True
    ck("%s: writing through does not reach the operator body" % e,
       json.dumps(REAL, sort_keys=True) == snapshot, list(REAL.keys()))

print("--- which answers may take part in the shared cache ---")
# reasoning_expected(effort) means "this visitor asked the model to think", and is
# fed to cache.get/put as the `thinking` argument, where True means REFUSE the
# store. So cacheable == not expected -- two negations that are easy to get
# backwards (this test had them inverted on first draft), hence asserting the
# predicate and the cache consequence separately for every value.
for e in EFFORTS + ("bogus",):
    asked = expected(e)
    ck("%s: asked=%s means cacheable=%s" % (e, asked, not asked),
       isinstance(asked, bool) and asked == (e in ("low", "medium", "high")))
ck("the default configuration never disables caching",
   expected(DEFAULT) is False, "if unset meant thinking, every answer would bypass the store")
ck("only an explicit effort bypasses the store",
   [e for e in EFFORTS if expected(e)] == ["low", "medium", "high"],
   [e for e in EFFORTS if expected(e)])

print("--- cookie resolution ---")
ck("a known cookie wins over the default", resolve("high", "none") == "high")
ck("the default is used when there is no cookie", resolve(None, "medium") == "medium")
ck("a stale on/off cookie from an older build falls back to the default",
   resolve("on", "unset") == "unset" and resolve("off", "low") == "low")
ck("case and padding are tolerated", resolve("  HIGH ", "none") == "high")
ck("a cookie cannot smuggle in an unknown value", resolve("ultra", "low") == "low")
ck("a broken deployment default cannot yield an unknown effort",
   resolve(None, "nonsense") == DEFAULT, resolve(None, "nonsense"))

print("--- unrelated keys and hostile inputs ---")
mixed = {"reasoning_effort": "none",
         "chat_template_kwargs": {"enable_thinking": False, "do_sample": True},
         "top_p": 0.9, "stop": ["\n\n"], "response_format": {"type": "json_object"}}
m2 = build(mixed, "high")
ck("top_p kept", m2.get("top_p") == 0.9)
ck("stop kept", m2.get("stop") == ["\n\n"])
ck("nested non-template dict kept", m2.get("response_format") == {"type": "json_object"})
ck("sibling template key kept",
   m2.get("chat_template_kwargs") == {"do_sample": True, "enable_thinking": True},
   m2.get("chat_template_kwargs"))
ck("None -> {} without raising", build(None, "unset") == {} and isinstance(build(None, "none"), dict))
ck("list -> {} on the unset path", build([], "unset") == {})
ck("str -> {} on the unset path", build("nope", "unset") == {})
ck("non-dict chat_template_kwargs is not crashed on",
   isinstance(build({"chat_template_kwargs": "notadict"}, "high"), dict))
ck("a string chat_template_kwargs survives the none path untouched",
   build({"chat_template_kwargs": "raw"}, "none").get("chat_template_kwargs") == "raw")
ck("key match is case-sensitive (no accidental removal)",
   build({"REASONING_EFFORT": "x"}, "none") == {"REASONING_EFFORT": "x",
                                                "reasoning_effort": "none",
                                                "chat_template_kwargs": {"enable_thinking": False}},
   build({"REASONING_EFFORT": "x"}, "none"))

print("\nPASS %d  FAIL %d" % (passes, len(fails)))
sys.exit(1 if fails else 0)
