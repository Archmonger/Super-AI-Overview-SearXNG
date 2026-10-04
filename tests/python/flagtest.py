"""Host test for strip_reasoning_suppression (LLM_SHOW_REASONING).

Run against a copy of the plugin:

    python3 flagtest.py <path-to-ai_answers.py>

The cache block region is extracted by line anchors so the real shipped
function is exercised, not a transcription of it.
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
      "ERROR_MARKER": "\u26a0\ufe0f"}
exec(compile("\n".join(lines[start:end]), "<blk>", "exec"), ns)
strip = ns["strip_reasoning_suppression"]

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


def ck(c, m):
    print(('  PASS ' if c else '  FAIL ') + m)
    global_pass(c)
    if not c:
        fails.append(m)


print("--- flag OFF: must be identical to today's behavior ---")
ck(strip(REAL, False) == REAL, "returns the mapping unchanged")
snapshot = json.dumps(REAL, sort_keys=True)
strip(REAL, False)
ck(json.dumps(REAL, sort_keys=True) == snapshot, "no mutation on the off path")

print("--- flag ON ---")
on = strip(REAL, True)
ck("reasoning_effort" not in on, "reasoning_effort stripped")
ck("enable_thinking" not in on.get("chat_template_kwargs", {}), "enable_thinking stripped")
ck("chat_template_kwargs" not in on, "empty chat_template_kwargs dropped entirely")
ck(json.dumps(REAL, sort_keys=True) == snapshot, "INPUT NEVER MUTATED (shared instance, per-request call)")
ck(REAL["chat_template_kwargs"]["enable_thinking"] is False, "caller still sees enable_thinking after the call")

print("--- unrelated keys survive ---")
mixed = {"reasoning_effort": "none",
         "chat_template_kwargs": {"enable_thinking": False, "do_sample": True},
         "top_p": 0.9, "stop": ["\n\n"], "response_format": {"type": "json_object"}}
m2 = strip(mixed, True)
ck(m2.get("top_p") == 0.9, "top_p kept")
ck(m2.get("stop") == ["\n\n"], "stop kept")
ck(m2.get("response_format") == {"type": "json_object"}, "nested non-template dict kept")
ck(m2.get("chat_template_kwargs") == {"do_sample": True}, "sibling template key kept (no empty-object delete)")
ck("reasoning_effort" not in m2 and "enable_thinking" not in m2.get("chat_template_kwargs", {}), "both targets gone")
ck(json.dumps(mixed, sort_keys=True) != json.dumps(m2, sort_keys=True), "the on path actually changes something")

print("--- hostile / degenerate inputs ---")
ck(strip(None, True) == {}, "None -> {}")
ck(strip([], True) == {}, "list -> {}")
ck(strip("nope", True) == {}, "str -> {}")
ck(strip({}, True) == {}, "empty dict -> {}")
ck(strip({"chat_template_kwargs": "notadict"}, True) == {"chat_template_kwargs": "notadict"},
   "non-dict chat_template_kwargs left alone, not crashed on")
ck(strip({"reasoning_effort": "none"}, True) == {}, "only key stripped -> {} with no KeyError")
ck(strip({"REASONING_EFFORT": "x"}, True) == {"REASONING_EFFORT": "x"},
   "key match is case-sensitive (no accidental removal)")

# The whole point of the flag: with it on, the request body the plugin sends
# must not suppress reasoning.
print("--- end-to-end body shape ---")
body = {"model": "default", "stream": True, "max_tokens": 8192}
body.update(strip(REAL, True))
ck("reasoning_effort" not in body
   and not any("enable_thinking" in v for v in body.values() if isinstance(v, dict)),
   "built body contains no reasoning-suppression key")
body_off = {"model": "default", "stream": True}
body_off.update(strip(REAL, False))
ck(body_off.get("reasoning_effort") == "none", "flag off still suppresses (default unchanged)")

print("\nPASS %d  FAIL %d" % (passes, len(fails)))
sys.exit(1 if fails else 0)
