"""Standalone host test of the environment parsing (config.py) and the
non-streaming HTTP body read (http.py).

    python3 configtest.py [import-root]

``import-root`` defaults to the repository root; pass another checkout's root
to test a candidate package (same convention as cachetest.py).

Covers the regressions that the old guards missed:

* ``LLM_CACHE_TTL_DAYS`` / ``LLM_TEMPERATURE`` accept ``nan``/``inf`` through
  ``float()`` without raising; NaN then slipped past the ``<= 0`` TTL guard
  (silently killing the cache) and serialised as the bare token ``NaN`` in
  request bodies (invalid JSON per RFC 8259). Both must fall back to their
  defaults with a warning.
* ``LLM_PROVIDER=azure`` without ``LLM_URL`` used to crash ``_load_config``
  on ``None.startswith(...)``; it must degrade gracefully like every other
  misconfiguration path.
* ``_post_chat_completion`` used a single ``res.read(262144)``, silently
  discarding any valid response larger than 256 KiB. It must read the full
  body (bounded by an explicit safety ceiling) and parse it.

The searx stub follows cachetest.py's pattern: config.py does
``from searx import settings`` at import time, and the package ``__init__``
is lazy so no SearXNG install is needed.
"""
import json
import logging
import math
import os
import sys
import tempfile
import types

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else REPO_ROOT)

# Minimal searx stub (must exist before super_ai_overview.config is imported).
if 'searx' not in sys.modules:
    _sx = types.ModuleType('searx')
    _sx.settings = {'server': {'secret_key': 'configtest-secret'}, 'general': {}}
    sys.modules['searx'] = _sx

from super_ai_overview.config import ConfigMixin  # noqa: E402
from super_ai_overview import http as http_mod  # noqa: E402

ok = 0
fails = []
def check(label, cond, extra=""):
    global ok
    if cond: ok += 1
    else:
        fails.append(label + (" :: " + str(extra) if extra else ""))
        print("  FAIL:", label, extra)

def _clean_env():
    for k in [k for k in os.environ if k.startswith('LLM_') or k == '__SEARXNG_DATA_PATH']:
        del os.environ[k]

class _Cfg(ConfigMixin):
    pass

def load_config(overrides):
    """Run _load_config with a hermetic environment.

    ``overrides`` values replace the base env; a value of ``None`` removes the
    variable entirely. The process environment is restored afterwards so the
    scenarios cannot leak into each other.
    """
    saved = {k: v for k, v in os.environ.items()
             if k.startswith('LLM_') or k == '__SEARXNG_DATA_PATH'}
    _clean_env()
    os.environ.update({
        'LLM_PROVIDER': 'openai',
        'LLM_KEY': 'configtest-key',
        'LLM_URL': 'https://example.invalid/v1/chat/completions',
        'LLM_CACHE_DIR': tempfile.mkdtemp(prefix='saio-configtest-'),
    })
    for k, v in overrides.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = str(v)
    try:
        cfg = _Cfg()
        cfg._load_config()
        return cfg
    finally:
        _clean_env()
        os.environ.update(saved)

# --- WARNING capture ---------------------------------------------------
# config.py logs through the package logger (logging.getLogger
# ("super_ai_overview")); attach a collector to prove misconfigurations warn.
class _Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []
    def emit(self, record):
        self.messages.append(record.getMessage())

_collector = _Collect()
_pkg_logger = logging.getLogger('super_ai_overview')
_pkg_logger.addHandler(_collector)

def _warned(substring):
    return any(substring in m for m in _collector.messages)

# --- BUG-17 regression: non-finite cache TTL ----------------------------
for bad in ('nan', 'inf', '-inf', 'abc'):
    _collector.messages.clear()
    cfg = load_config({'LLM_CACHE_TTL_DAYS': bad})
    check(f"bad TTL {bad!r} falls back to 3-day default",
          cfg.cache.ttl_sec == 3 * 86400.0, cfg.cache.ttl_sec)
    if bad != 'abc':  # 'abc' takes the ValueError path, which already warned
        check(f"bad TTL {bad!r} warns", _warned('LLM_CACHE_TTL_DAYS'))
check("valid TTL 2 passes through",
      load_config({'LLM_CACHE_TTL_DAYS': '2'}).cache.ttl_sec == 2 * 86400.0)
check("zero/negative TTL still falls back",
      load_config({'LLM_CACHE_TTL_DAYS': '-1'}).cache.ttl_sec == 3 * 86400.0)
# The point of the TTL: a stored answer must actually be served on repeat.
cfg = load_config({'LLM_CACHE_TTL_DAYS': 'nan'})
cfg.cache.put('capital of France', 'all', 'Paris.')
check("nan-TTL cache still serves (default TTL enforced)",
      cfg.cache.get('capital of France', 'all') is not None)

# --- BUG-20 regression: non-finite temperature --------------------------
for bad in ('nan', 'inf', '-inf', 'abc'):
    _collector.messages.clear()
    cfg = load_config({'LLM_TEMPERATURE': bad})
    check(f"bad temperature {bad!r} falls back to default",
          cfg.temperature == 1.0, cfg.temperature)
    check(f"bad temperature {bad!r} warns", _warned('LLM_TEMPERATURE'))
check("valid temperature 0.5 passes through",
      load_config({'LLM_TEMPERATURE': '0.5'}).temperature == 0.5)
# Downstream contract: whatever temperature survives must serialise to valid
# strict JSON (json.dumps emits bare NaN/Infinity tokens otherwise).
cfg = load_config({'LLM_TEMPERATURE': 'nan'})
serialized = json.dumps({"temperature": cfg.temperature})
try:
    json.loads(serialized, parse_constant=lambda c: (_ for _ in ()).throw(
        ValueError(f"invalid JSON constant: {c}")))
    strict_ok = True
except ValueError:
    strict_ok = False
check("request payload stays strict-JSON with nan input", strict_ok, serialized)

# --- BUG-18 regression: azure without LLM_URL ---------------------------
_collector.messages.clear()
crashed = False
crash_repr = ""
try:
    cfg = load_config({'LLM_PROVIDER': 'azure', 'LLM_MODEL': 'my-deployment',
                       'LLM_URL': None})
except Exception as exc:  # any crash here is the bug
    crashed = True
    crash_repr = repr(exc)
    cfg = None
check("azure without LLM_URL does not crash", not crashed, crash_repr)
if not crashed:
    check("azure without LLM_URL degrades to inactive provider",
          cfg.provider == '' and cfg.model == '' and cfg.api_key == '',
          (cfg.provider, cfg.model, cfg.api_key))
    check("azure without LLM_URL leaves no endpoint_url",
          getattr(cfg, 'endpoint_url', None) is None,
          getattr(cfg, 'endpoint_url', '<missing>'))
    check("azure without LLM_URL warns about the endpoint URL",
          _warned('endpoint URL'), _collector.messages[-3:])
# Control: azure WITH a deployment URL still configures normally.
cfg = load_config({'LLM_PROVIDER': 'azure', 'LLM_MODEL': 'my-deployment',
                   'LLM_URL': 'https://x.openai.azure.com/openai/deployments/my-deployment/chat/completions'})
check("azure with LLM_URL keeps provider and endpoint",
      cfg.provider == 'azure' and cfg.endpoint_url.startswith('https://'),
      (cfg.provider, cfg.endpoint_url))

# --- BUG-19 regression: full non-streaming response read ----------------
# Fake transport: _get_streaming_connection is replaced with canned
# conn/response objects, so the read loop under test is the real one.
class _FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self._pos = 0
        self.status = status
    def read(self, amt=-1):
        if amt is None or amt < 0:
            amt = len(self._payload) - self._pos
        chunk = self._payload[self._pos:self._pos + amt]
        self._pos += len(chunk)
        return chunk

class _FakeConn:
    def __init__(self, response):
        self._response = response
        self.timeout = None
        self.closed = False
        self.last_request = None
    def request(self, method, path, body=None, headers=None):
        self.last_request = (method, path, body, headers)
    def getresponse(self):
        return self._response
    def close(self):
        self.closed = True

class _Plugin:
    endpoint_url = 'http://127.0.0.1:1/v1/chat/completions'
    provider = 'openai'
    api_key = 'configtest-key'

_real_get_conn = http_mod._get_streaming_connection

def _with_fake_response(response, fn):
    conn = _FakeConn(response)
    http_mod._get_streaming_connection = lambda url: (conn, '/v1/chat/completions')
    try:
        return fn(), conn
    finally:
        http_mod._get_streaming_connection = _real_get_conn

BODY = {"model": "configtest-model",
        "messages": [{"role": "user", "content": "hi"}]}

# A valid completion larger than the old 256 KiB single-read cap.
BIG = {"id": "chatcmpl-configtest", "object": "chat.completion",
       "choices": [{"index": 0,
                    "message": {"role": "assistant", "content": "x" * 300_000},
                    "finish_reason": "stop"}]}
BIG_BYTES = json.dumps(BIG).encode('utf-8')
assert len(BIG_BYTES) > 262144, len(BIG_BYTES)

result, conn = _with_fake_response(_FakeResponse(BIG_BYTES),
                                   lambda: http_mod._post_chat_completion(_Plugin(), BODY, 10))
check("large valid completion parsed in full", result == BIG,
      type(result).__name__ if result is not None else None)
check("connection closed after success", conn.closed)

# Small payload still works (regression control).
SMALL = {"id": "s", "choices": [{"message": {"role": "assistant", "content": "ok"}}]}
SMALL_BYTES = json.dumps(SMALL).encode('utf-8')
result, _ = _with_fake_response(_FakeResponse(SMALL_BYTES),
                               lambda: http_mod._post_chat_completion(_Plugin(), BODY, 10))
check("small completion still parsed", result == SMALL)

# Safety ceiling: a body past the explicit cap is a logged hard failure, not
# a silent truncation.
_real_cap = http_mod.MAX_NONSTREAM_RESPONSE_BYTES
try:
    http_mod.MAX_NONSTREAM_RESPONSE_BYTES = 1024
    _collector.messages.clear()
    result, _ = _with_fake_response(_FakeResponse(b'{"a": "' + b'x' * 4096),
                                   lambda: http_mod._post_chat_completion(_Plugin(), BODY, 10))
    check("oversized body rejected, not truncated", result is None)
    check("oversized body logs a warning", _warned('exceeds'), _collector.messages[-3:])
finally:
    http_mod.MAX_NONSTREAM_RESPONSE_BYTES = _real_cap

# Non-200 stays None (error path reads only a bounded head).
result, _ = _with_fake_response(_FakeResponse(b'{"error": "boom"}', status=500),
                               lambda: http_mod._post_chat_completion(_Plugin(), BODY, 10))
check("non-200 returns None", result is None)

_pkg_logger.removeHandler(_collector)

print(f"\nPASS {ok}  FAIL {len(fails)}")
if fails:
    for f in fails: print("  -", f)
    sys.exit(1)
