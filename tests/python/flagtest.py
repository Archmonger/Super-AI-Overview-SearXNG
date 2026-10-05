"""Host test for reasoning_request_body -- the request body behind the toggle.

Run against a copy of the plugin:

    python3 flagtest.py <path-to-ai_answers.py> [path-to-ai-answers.env]

Why this file was rewritten rather than left alone: it tested
strip_reasoning_suppression(), which the shipped code never called. Its 22
assertions stayed green the whole time the live path went untested, and the dead
function could only ever *enable* -- returning the body untouched when thinking
was off -- so the one behaviour the toggle actually needs, actively forcing
suppression, had no coverage at all.

The cache block region is extracted by line anchors so the real shipped function
is exercised, not a transcription of it.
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

DEFAULT_PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "ai_answers.py")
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


# Same namespace the cache test injects, so the block execs identically.
# re is in the plugin's real module scope, and the toggle helpers compile a
# pattern at module level, so the stub namespace has to carry it too.
ns = {"typing": typing, "json": json, "re": re, "logger": _Log(), "PLUGIN_NAME": "TEST",
      "sqlite3": sqlite3, "time": time, "hashlib": hashlib, "threading": threading,
      "CACHE_TTL_DAYS_DEFAULT": 3, "CACHE_MAX_ROWS_DEFAULT": 5000,
      "ERROR_MARKER": "⚠️"}
exec(compile("\n".join(lines[start:end]), "<blk>", "exec"), ns)
build = ns["reasoning_request_body"]

# Prove behaviour against what a deployment actually configures, not a
# transcription of it. The extra_body comes from the environment, or from an
# env-file passed as the second argument, so this still exercises the real JSON
# a gateway is sent. It refuses to run against an empty body: asserting that
# stripping keys nobody sent works would be a vacuous pass.
def _resolve_extra_body(argv):
    if len(argv) > 2:
        raw = re.search(r"^LLM_EXTRA_BODY=(.*)$", open(argv[2]).read(), re.M)
        if not raw:
            sys.exit("FAIL: %s has no LLM_EXTRA_BODY assignment" % argv[2])
        return json.loads(raw.group(1).strip().strip('"'))
    env = os.getenv("LLM_EXTRA_BODY", "").strip()
    if env:
        return json.loads(env)
    sys.exit("FAIL: no LLM_EXTRA_BODY to test against. Pass the deployment's env "
             "file as the second argument, or export LLM_EXTRA_BODY=<json>.")


REAL = _resolve_extra_body(sys.argv)
print("REAL LLM_EXTRA_BODY keys:", list(REAL.keys()))
assert REAL, "meaningless against an empty extra_body"

passes = 0
fails = []


def global_pass(c):
    global passes
    if c:
        passes += 1


def ck(name, cond):
    """Label first, like unit.py and thinktest.py; this file used to invert it."""
    print(('  PASS ' if cond else '  FAIL ') + name)
    global_pass(cond)
    if not cond:
        fails.append(name)


snapshot = json.dumps(REAL, sort_keys=True)

print("--- toggle ON: ask for reasoning ---")
on = build(REAL, True)
ck("reasoning_effort stripped", "reasoning_effort" not in on)
ck("enable_thinking stripped", "enable_thinking" not in on.get("chat_template_kwargs", {}))
ck("empty chat_template_kwargs dropped entirely", "chat_template_kwargs" not in on)
ck("INPUT NEVER MUTATED (shared instance, per-request call)",
   json.dumps(REAL, sort_keys=True) == snapshot)
ck("caller still sees enable_thinking after the call",
   REAL["chat_template_kwargs"]["enable_thinking"] is False)
ck("the on path actually changes something",
   json.dumps(REAL, sort_keys=True) != json.dumps(on, sort_keys=True))

print("--- toggle OFF: suppression is FORCED, not merely left alone ---")
# This is the direction the dead helper could not express. An upstream that
# thinks by default has to be told not to, or the toggle is one-way.
forced = build({}, False)
ck("an unsuppressed body gains reasoning_effort", forced.get("reasoning_effort") == "none")
ck("an unsuppressed body gains enable_thinking=False",
   forced.get("chat_template_kwargs") == {"enable_thinking": False})
ck("an already-suppressed real body is stable", build(REAL, False) == REAL)
override = {"reasoning_effort": "high",
            "chat_template_kwargs": {"enable_thinking": True, "do_sample": True}}
off = build(override, False)
ck("a route that thinks by default is overridden",
   off["reasoning_effort"] == "none" and off["chat_template_kwargs"]["enable_thinking"] is False)
ck("unrelated template keys survive the override",
   off["chat_template_kwargs"].get("do_sample") is True)
override_snapshot = json.dumps(override, sort_keys=True)
build(override, False)
ck("no mutation on the off path either", json.dumps(override, sort_keys=True) == override_snapshot)
ck("the two directions genuinely differ", build(REAL, True) != build(REAL, False))

print("--- unrelated keys survive ---")
mixed = {"reasoning_effort": "none",
         "chat_template_kwargs": {"enable_thinking": False, "do_sample": True},
         "top_p": 0.9, "stop": ["\n\n"], "response_format": {"type": "json_object"}}
m2 = build(mixed, True)
ck("top_p kept", m2.get("top_p") == 0.9)
ck("stop kept", m2.get("stop") == ["\n\n"])
ck("nested non-template dict kept", m2.get("response_format") == {"type": "json_object"})
ck("sibling template key kept (no empty-object delete)",
   m2.get("chat_template_kwargs") == {"do_sample": True})
ck("both targets gone",
   "reasoning_effort" not in m2 and "enable_thinking" not in m2.get("chat_template_kwargs", {}))

print("--- hostile / degenerate inputs ---")
ck("None -> {} on the on path", build(None, True) == {})
ck("None still gets suppression on the off path",
   build(None, False) == {"reasoning_effort": "none",
                          "chat_template_kwargs": {"enable_thinking": False}})
ck("list -> {} on the on path", build([], True) == {})
ck("str -> {} on the on path", build("nope", True) == {})
ck("empty dict -> {}", build({}, True) == {})
ck("non-dict chat_template_kwargs left alone, not crashed on",
   build({"chat_template_kwargs": "notadict"}, True) == {"chat_template_kwargs": "notadict"})
ck("only key stripped -> {} with no KeyError", build({"reasoning_effort": "none"}, True) == {})
ck("key match is case-sensitive (no accidental removal)",
   build({"REASONING_EFFORT": "x"}, True) == {"REASONING_EFFORT": "x"})
ck("off path keeps a string chat_template_kwargs alone",
   build({"chat_template_kwargs": "raw"}, False).get("chat_template_kwargs") == "raw")

# The whole point of the toggle: with it on, the request body the plugin sends
# must not suppress reasoning; with it off, it must.
print("--- end-to-end body shape ---")
body = {"model": "default", "stream": True, "max_tokens": 8192}
body.update(build(REAL, True))
ck("built body contains no reasoning-suppression key",
   "reasoning_effort" not in body
   and not any("enable_thinking" in v for v in body.values() if isinstance(v, dict)))
body_off = {"model": "default", "stream": True}
body_off.update(build(REAL, False))
ck("toggle off still suppresses (default unchanged)",
   body_off.get("reasoning_effort") == "none"
   and body_off["chat_template_kwargs"]["enable_thinking"] is False)

print("\nPASS %d  FAIL %d" % (passes, len(fails)))
sys.exit(1 if fails else 0)
