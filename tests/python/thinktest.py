"""Tests for the per-visitor "thinking" toggle, end to end.

Run against a copy of the plugin, on the container (the routes need a real
SearXNG app, engines, and babel):

    docker exec -u searxng -e PYTHONPATH=/usr/local/searxng searxng \\
        /usr/local/searxng/.venv/bin/python3 /tmp/thinktest.py /tmp/cand.py

Why a second suite instead of more cases in looptest.py: that file pins the tool
loop and boots with the cache OFF on purpose -- a cached answer skips the loop, so
there a stale row is a feature. The toggle's defects all live in the interaction
between the request body, the markers, and the cache, so this suite boots with the
cache ON and drives the real routes through a fake transport.

Three defects, each of which presented to a user as "the toggle does nothing"
while every layer above reported success:

  1. The provider generator wraps reasoning in the THINK_OPEN/THINK_CLOSE pair,
     but the cache scrubber matched a different, ChatML-shaped pair, so the scrub
     was a no-op: the whole chain of thought went into SQLite and came back as
     answer prose on a cache hit.
  2. cache_key() did not know about the toggle, so whoever asked a question first
     decided its shape for everybody.
  3. The read path (/ai-cached-answer -- /ai-stream never reads the store) had no
     notion of the toggle, so a visitor who turned thinking on was handed back a
     row that had been generated with thinking off. That is the symptom.

Marker literals are never written in this file. The emitter's pair is recovered
from the plugin's own syntax tree, so these tests cannot drift away from it and
cannot accidentally emit a control token into a terminal or a chat transcript.
"""
import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import sys
import time
import types

sys.path.insert(0, '/usr/local/searxng')

# Set before the import: _load_config() reads the environment at construction
# time, and this suite is specifically about cache interactions.
os.environ['LLM_PROVIDER'] = 'openai'
os.environ['LLM_URL'] = 'http://litellm.invalid:4000/v1/chat/completions'
os.environ['LLM_MODEL'] = 'default'
os.environ['LLM_KEY'] = 'test-key-not-a-secret'
os.environ['LLM_SELF_WEB_SEARCH_TOOL'] = 'false'
os.environ['LLM_CACHE_ENABLED'] = 'true'
os.environ['LLM_CACHE_DIR'] = '/tmp/thinktest-cache-' + str(os.getpid())
os.environ.pop('LLM_SHOW_REASONING', None)

PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'ai_answers.py')
spec = importlib.util.spec_from_file_location("think_plg", PATH)
m = importlib.util.module_from_spec(spec)
sys.modules["think_plg"] = m
# The plugin prints its banner on import; keep it out of the test transcript.
_stdout = sys.stdout
sys.stdout = types.SimpleNamespace(write=lambda *a, **k: None, flush=lambda: None)
try:
    spec.loader.exec_module(m)
finally:
    sys.stdout = _stdout

import ast
import searx
searx.init_settings()
import searx.search as SS
SS.initialize(searx.settings['engines'], check_network=False, enable_metrics=False)
from flask import Flask
from flask_babel import Babel

app = Flask(__name__)
app.config['BABEL_DEFAULT_LOCALE'] = 'en'
Babel(app, locale_selector=lambda: 'en')

P = F = 0
def ck(name, cond, extra=''):
    global P, F
    if cond:
        P += 1
    else:
        F += 1
        print("  FAIL", name, (':: ' + str(extra)[:220]) if extra != '' else '')


def mask(text):
    """Shape only, for failure output: a marker must never be echoed."""
    text = text or ''
    return "<len=%d codes=%s>" % (len(text), ",".join(str(ord(c)) for c in text[:3] + text[-3:]))


SIMPLE = (ast.Constant, ast.Name, ast.BinOp, ast.Add, ast.Load)


def recover_emitter_pair():
    """The THINK_OPEN/THINK_CLOSE pair the provider generator actually yields.

    The generator yields the markers as expressions built from the module's own
    names (``yield REASONING_OPEN_TOKEN + "\\n"``), so each yielded expression is
    evaluated -- in this file's terms, unfolded -- to the text the browser really
    receives. Recovering it from the emitter rather than writing it out here is
    the point: the contract under test is "the scrubber agrees with the emitter",
    not "the scrubber agrees with this test file", and neither literal ever has
    to be typed, echoed, or kept in sync by hand.
    """
    tree = ast.parse(open(PATH, encoding='utf-8').read())
    tag = re.compile(r"^<\s*/?\s*[A-Za-z][A-Za-z0-9]*\s*>")
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Yield) or node.value is None:
            continue
        if any(not isinstance(sub, SIMPLE) for sub in ast.walk(node.value)):
            continue          # anything with a call or a subscript is not a marker
        try:
            val = eval(compile(ast.Expression(node.value), '<yield>', 'eval'), dict(m.__dict__))
        except Exception:
            continue
        if isinstance(val, str):
            hit = tag.match(val.strip())
            if hit:
                found.append(hit.group(0))
    uniq = list(dict.fromkeys(found))
    # ast.walk is breadth-first, not source order, so the pair has to be told
    # apart by shape: the closing marker is the one that carries a slash.
    opening = [t for t in uniq if '/' not in t]
    closing = [t for t in uniq if '/' in t]
    if len(opening) != 1 or len(closing) != 1:
        raise SystemExit("expected one emitted opening and one closing marker, got %d/%d from %s"
                         % (len(opening), len(closing), PATH))
    return opening[0], closing[0]


OPEN, CLOSE = recover_emitter_pair()

# --------------------------------------------------------------------- transport
class FakeResp:
    def __init__(self, lines):
        self._lines = list(lines)
        self.status = 200
    def readline(self):
        return (self._lines.pop(0) + '\n').encode() if self._lines else b''
    def read(self, n=0):
        return b''
    def close(self):
        pass


class FakeJson:
    """Non-streaming body, read in one piece, as the probe reads it."""
    def __init__(self, payload):
        self._p = payload
        self.status = 200
    def read(self, n=0):
        return self._p
    def readline(self):
        return b''
    def close(self):
        pass


class FakeConn:
    """An http.client-shaped connection: request() records, getresponse() answers.

    Dispatch on the request's own stream flag, never on call count -- counting
    let a probe eat the streaming reply and made the loop look like it refused to
    iterate.
    """
    def __init__(self, rounds=None):
        self.rounds = list(rounds or [])
        self.requests = []
        self.last_stream = False

    def request(self, method, path, body=None, headers=None, *a, **k):
        payload = json.loads(body.decode() if isinstance(body, bytes) else body)
        self.requests.append(payload)
        self.last_stream = bool(payload.get('stream'))

    def getresponse(self):
        if not self.last_stream:
            return FakeJson(json.dumps(
                {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}).encode())
        return FakeResp(self.rounds.pop(0))

    def close(self):
        pass


def sse(delta, finish=None):
    choice = {"index": 0, "delta": delta}
    if finish:
        choice["finish_reason"] = finish
    return 'data: ' + json.dumps({"choices": [choice]})


def think_round(reasoning, answer):
    """Open, thought, close, answer -- the shape a reasoning model streams."""
    half = len(reasoning) // 2
    return [
        sse({"reasoning_content": reasoning[:half]}),
        sse({"reasoning_content": reasoning[half:]}),
        sse({"content": answer}),
        sse({}, "stop"),
        'data: [DONE]',
    ]


def sign():
    ts = str(time.time())
    return ts + '.' + hmac.new(plg.secret.encode(), ts.encode(), hashlib.sha256).hexdigest()


def body_of(request):
    """The upstream body minus the messages, for readable failure output."""
    return {k: v for k, v in (request or {}).items() if k != 'messages'}


plg = m.SXNGPlugin.__new__(m.SXNGPlugin)
plg._load_config()
plg.secret = hashlib.sha256(
    f"ai_answers_{searx.settings['server']['secret_key']}".encode()).hexdigest()
plg.active = True
plg.log = m.logger
plg.init(app)

real_conn = m._get_streaming_connection
Q = "does the thinking toggle work"
BASE = {"q": Q, "lang": "en-US", "context": "[1] old.example: stale notes",
        "urls": ["https://old.example/"]}
REASON = "First I should consider what the user is really asking about here."
ANSWER = "The visible answer text."


def make_client(cookie=None):
    """A test client whose cookie jar carries the thinking preference.

    Do not hand-set a Cookie header: the test client owns that header and
    overwrites it from its own jar, so the request silently arrives with no
    preference at all -- which read as "the toggle does nothing" here, exactly as
    it did in production.
    """
    c = app.test_client()
    if cookie is not None:
        c.set_cookie(m.THINKING_COOKIE, cookie, domain='localhost')
    return c


LANG = {'Accept-Language': 'en-US,en;q=0.9'}


def stream_post(client, payload):
    r = client.post('/ai-stream', json=dict(payload, tk=sign()), headers=LANG)
    return r.status_code, b''.join(r.response).decode('utf-8', 'replace')


def cached_get(client, query, lang):
    """Hit the read path. /ai-stream never reads the store; this route does."""
    r = client.get('/ai-cached-answer',
                   query_string={'q': query, 'lang': lang, 'tk': sign()},
                   headers=LANG)
    return r.status_code, r


def stored(query, lang, thinking=False):
    return answer_of(query, lang, thinking)


def answer_of(query, lang, thinking=False):
    """The stored answer for a triple, or None.

    Exceptions are reported as a failed read instead of crashing the run: when
    this suite is aimed at an older artifact, several contracts are missing at
    once, and dying on the first one hides the rest of the matrix.
    """
    try:
        entry = plg.cache.get(query, lang, thinking)
    except TypeError:
        try:
            entry = plg.cache.get(query, lang)
        except Exception:
            return None
    except Exception:
        return None
    return entry['answer'] if entry else None


def put_answer(query, lang, answer, finish_reason=None, thinking=False):
    """True when the cache accepted it; False on refusal, or on a signature too
    narrow to express the preference at all."""
    try:
        return plg.cache.put(query, lang, answer, finish_reason, thinking) is True
    except TypeError:
        pass
    try:
        return plg.cache.put(query, lang, answer, finish_reason) is True
    except Exception:
        return False


def has_reasoning_gate():
    gate = getattr(m, 'reasoning_is_storable', None)
    if not callable(gate):
        return False
    try:
        return (gate(ANSWER) is True and gate(OPEN + REASON) is False
                and gate(REASON + CLOSE) is False and gate('') is True
                and gate(None) is True)
    except Exception:
        return False


try:
    # ============================================================ 1. vocabulary
    print("=== 1. the cache scrubber matches what the emitter emits ===")
    streamed = OPEN + "\n" + REASON + "\n" + CLOSE + "\n\n" + ANSWER
    ck("emitter pair recovered as two distinct markers", OPEN != CLOSE, (mask(OPEN), mask(CLOSE)))
    ck("scrubber removes the emitted span",
       m.strip_reasoning_spans(streamed).strip() == ANSWER,
       mask(m.strip_reasoning_spans(streamed)))
    ck("scrubber drops an unterminated span",
       m.strip_reasoning_spans(OPEN + "\n" + REASON) == '',
       mask(m.strip_reasoning_spans(OPEN + "\n" + REASON)))
    ck("scrubber leaves ordinary prose alone",
       m.strip_reasoning_spans("plain [1] answer") == "plain [1] answer")
    ck("scrubber is idempotent",
       m.strip_reasoning_spans(m.strip_reasoning_spans(streamed))
       == m.strip_reasoning_spans(streamed))

    # ============================================ 2. the store takes no part in
    print("=== 2. the shared store refuses thinking answers on both doors ===")
    # The replay path draws answer text through the markdown renderer, which has
    # no idea what the markers mean, so a stored chain of thought would have come
    # back as literal markup in somebody else's answer. Both doors stay shut.
    probe_q = "a question asked only by this block"
    ck("a plain answer stores", put_answer(probe_q, "en-US", ANSWER) is True)
    ck("the same question with thinking on reads nothing back",
       answer_of(probe_q, "en-US", True) is None)
    ck("and still reads normally with thinking off",
       answer_of(probe_q, "en-US", False) == ANSWER)
    ck("a thinking answer is never written",
       put_answer(probe_q, "en-US", REASON + ANSWER, None, True) is False
       and answer_of(probe_q, "en-US", False) == ANSWER)
    ck("text still wearing markers is refused even on the plain path",
       put_answer("markers here", "en-US", OPEN + REASON + CLOSE + ANSWER) is False)
    ck("that refusal is not a silent half-write",
       answer_of("markers here", "en-US", False) is None)
    ck("the store gate knows the emitter markers by name", has_reasoning_gate())
    ck("key still folds case and spacing",
       m.cache_key("  Apple  PIE\r\n", "en-US") == m.cache_key("apple pie", "en-US"))
    ck("language still separates keys", m.cache_key(Q, "en-US") != m.cache_key(Q, "de"))

    # ============================================ 3. live route, thinking off
    print("=== 3. thinking off: nothing chain-of-thought shaped is stored ===")
    plg.cache.enabled = True
    conn = FakeConn([think_round(REASON, ANSWER)])
    m._get_streaming_connection = lambda url: (conn, '/v1/chat/completions')
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client('off') as c:
        code, raw = stream_post(c, BASE)
    ck("stream delivered", code == 200 and ANSWER in raw, (code, raw[:120]))
    row_off = stored(Q, "en-US", False)
    ck("an answer was stored", row_off is not None)
    ck("stored text carries no chain of thought",
       row_off is not None and REASON not in row_off, (row_off or '')[:160])
    ck("stored text carries no emitter marker",
       row_off is not None and OPEN not in row_off and CLOSE not in row_off,
       mask(row_off or ''))
    ck("a thinking-off request suppresses reasoning upstream",
       body_of(conn.requests[-1]).get('chat_template_kwargs', {}).get('enable_thinking') is False
       and body_of(conn.requests[-1]).get('reasoning_effort') == 'none',
       body_of(conn.requests[-1]))

    # =========================================== 4. live route, thinking on
    print("=== 4. thinking on: the request asks for reasoning ===")
    conn2 = FakeConn([think_round(REASON, ANSWER)])
    m._get_streaming_connection = lambda url: (conn2, '/v1/chat/completions')
    m._TOOL_SUPPORT_CACHE.clear()
    # Watch the writer directly. Comparing stored text alone cannot catch a
    # wrongful thinking write: the collector strips reasoning before storing, so
    # a stray write would have stored text identical to the plain row and every
    # text comparison would still pass.
    writes = []
    real_put = m.AnswerCache.put
    def spy_put(self, query, lang, answer, finish_reason=None, *rest, **kw):
        # Record the preference the CALLER expressed, not what landed in the row:
        # the refusal happens inside put(), so a passing test must show the
        # writer was told this was a thinking run. On an artifact whose put() has
        # no such argument the preference simply was not expressed, which is the
        # bug, and is recorded as such rather than defaulting to False.
        if rest:
            thinking = bool(rest[0])
        elif 'thinking' in kw:
            thinking = bool(kw['thinking'])
        else:
            thinking = False
        writes.append((query, lang, thinking))
        return real_put(self, query, lang, answer, finish_reason, *rest, **kw)
    m.AnswerCache.put = spy_put
    try:
        with make_client('on') as c:
            code2, raw2 = stream_post(c, BASE)
    finally:
        m.AnswerCache.put = real_put
    ck("stream delivered", code2 == 200 and ANSWER in raw2, (code2, raw2[:120]))
    last2 = body_of(conn2.requests[-1])
    ck("suppression keys removed from the upstream body",
       'reasoning_effort' not in last2
       and 'enable_thinking' not in (last2.get('chat_template_kwargs') or {}), last2)
    ck("reasoning reached the browser", REASON in raw2, raw2[:160])
    # get(thinking=True) is always None, so asserting that alone would pass even
    # with the write path wide open. Assert instead that the writer was told this
    # was a thinking run and refused it, and that the plain row is untouched.
    ck("the writer was told this was a thinking run",
       any(t for (_q, _l, t) in writes), writes)
    ck("and nothing was stored under the plain key by that run",
       not [w for w in writes if not w[2]], writes)
    ck("the plain row from the earlier run is untouched",
       stored(Q, "en-US", False) == row_off, (stored(Q, "en-US", False) or '')[:160])
    ck("and holds no chain of thought",
       REASON not in (stored(Q, "en-US", False) or ''))

    # ============================ 5. a thinking-on visitor is not served a row
    print("=== 5. thinking on never replays the shared row ===")
    ck("seeding the store works", put_answer(Q, "en-US", "CACHED PLAIN ANSWER") is True)
    code_hit, _ = cached_get(make_client('off'), Q, "en-US")
    ck("the shared row is readable with thinking off", code_hit == 200, code_hit)
    code_on, resp_on = cached_get(make_client('on'), Q, "en-US")
    ck("a thinking-on request is not served the shared row",
       code_on == 404, (code_on, resp_on.get_data(as_text=True)[:160]))

    # =========================== 6. thinking off still hits, and stays private
    print("=== 6. thinking off still replays from the store ===")
    conn3 = FakeConn([think_round(REASON, ANSWER)])
    m._get_streaming_connection = lambda url: (conn3, '/v1/chat/completions')
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client('off') as c:
        code3, raw3 = stream_post(c, BASE)
    ck("stream still works after a stored row exists",
       code3 == 200 and ANSWER in raw3, (code3, raw3[:120]))
    row_after = stored(Q, "en-US", False)
    ck("the regenerated row still carries no chain of thought",
       row_after is not None and REASON not in row_after, (row_after or '')[:160])

finally:
    m._get_streaming_connection = real_conn
    shutil.rmtree(os.environ['LLM_CACHE_DIR'], ignore_errors=True)

print("\nPASS %d  FAIL %d" % (P, F))
sys.exit(1 if F else 0)
