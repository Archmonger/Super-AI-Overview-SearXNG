"""End-to-end tests for the thinking effort control and the env refactor.

Run against a copy of the plugin, on the container (the routes need a real
SearXNG app, engines and babel):

    docker exec -u searxng -e PYTHONPATH=/usr/local/searxng searxng \\
        /usr/local/searxng/.venv/bin/python3 /tmp/thinktest.py /tmp/cand.py

This suite boots the plugin itself, so it is the only place the environment
surface is checked: the defaults, the removals, and the fact that the two cache
doors and the upstream body all agree about what a visitor asked for. The pure
mapping lives in flagtest.py, which execs the module region without booting
SearXNG; keep new pure-function cases there and route anything needing a request,
a cookie or the store here.

Marker literals are never written in this file. The emitter's pair is recovered
from the plugin's own syntax tree, so these tests cannot drift away from it and
cannot accidentally emit a control token into a terminal or a chat transcript.
"""
import ast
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

CACHE_DIR = '/tmp/thinktest-cache-' + str(os.getpid())
BASE_ENV = {
    'LLM_PROVIDER': 'openai',
    'LLM_URL': 'http://litellm.invalid:4000/v1/chat/completions',
    'LLM_MODEL': 'default',
    'LLM_KEY': 'test-key-not-a-secret',
    'LLM_CACHE_ENABLED': 'true',
    'LLM_CACHE_DIR': CACHE_DIR,
}
# Every variable this suite cares about, so a value inherited from the container
# environment cannot quietly assert the wrong thing.
CONTROLLED = ('LLM_THINKING_EFFORT', 'LLM_TEMPERATURE', 'LLM_MAX_RESPONSE_TOKENS',
              'LLM_EXTRA_BODY', 'LLM_MAX_RESULTS_IN_CONTEXT', 'LLM_CACHE_MAX',
              'LLM_SELF_WEB_SEARCH_TOOL', 'LLM_SHOW_REASONING',
              'LLM_SHOW_THINKING_CONTENT', 'LLM_INTERACTIVE',
              'LLM_REASONING_MAX_TOKENS', 'LLM_CONTEXT_SHALLOW_COUNT',
              'LLM_CONTEXT_DEEP_COUNT', 'LLM_OLLAMA_UNLOAD_AFTER',
              'LLM_SYSTEM_PROMPT', 'LLM_CACHE_MAX_ROWS')
for _k in CONTROLLED:
    os.environ.pop(_k, None)
os.environ.update(BASE_ENV)

PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'super_ai_overview.py')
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

import searx
searx.init_settings()
import searx.search as SS
SS.initialize(searx.settings['engines'], check_network=False, enable_metrics=False)
from flask import Flask
from flask_babel import Babel

app = Flask(__name__)
app.config['BABEL_DEFAULT_LOCALE'] = 'en'
Babel(app, locale_selector=lambda: 'en')


@app.route('/preferences')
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
    return make_response(('<html><body>'
                          '<fieldset><legend id="plugin_labelledbysuper_ai_overview">Super AI Overview</legend>'
                          '<div class="value">plugin toggle</div></fieldset>'
                          '<fieldset><legend>Unrelated</legend><div class="value">other</div></fieldset>'
                          '</body></html>'), 200, {'Content-Type': 'text/html; charset=utf-8'})

P = F = 0
def ck(name, cond, extra=''):
    global P, F
    if cond:
        P += 1
    else:
        F += 1
        print("  FAIL", name, (':: ' + str(extra)[:220]) if extra != '' else '')


MISSING = '<<absent>>'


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
    text = text or ''
    return "<len=%d codes=%s>" % (len(text), ",".join(str(ord(c)) for c in text[:3] + text[-3:]))


def recover_emitter_pair():
    """The THINK_OPEN/THINK_CLOSE pair the provider generator actually yields.

    The generator yields the markers as expressions built from the module's own
    names, so each yielded expression is evaluated -- unfolded -- to the text the
    browser really receives. Recovering it from the emitter rather than writing it
    out here is the point: the contract under test is "the scrubber agrees with the
    emitter", not "the scrubber agrees with this test file".
    """
    tree = ast.parse(open(PATH, encoding='utf-8').read())
    tag = re.compile(r"^<\s*/?\s*[A-Za-z][A-Za-z0-9]*\s*>")
    simple = (ast.Constant, ast.Name, ast.BinOp, ast.Add, ast.Load)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Yield) or node.value is None:
            continue
        if any(not isinstance(x, simple) for x in ast.walk(node.value)):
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


def plain_round(answer):
    """A route that declines to think: content only, no reasoning chunks."""
    return [sse({"content": answer}), sse({}, "stop"), 'data: [DONE]']


def sign():
    ts = str(time.time())
    return ts + '.' + hmac.new(plg.secret.encode(), ts.encode(), hashlib.sha256).hexdigest()


def new_plugin(**env):
    """A plugin instance configured by exactly these variables.

    _load_config() reads os.environ on entry, so a fresh instance over a scrubbed
    environment is the only way to test a default: one variable left set by an
    earlier case would quietly assert the wrong thing.
    """
    for k in list(os.environ):
        if k.startswith('LLM_'):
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
    p.secret = hashlib.sha256(
        f"super_ai_overview_{searx.settings['server']['secret_key']}".encode()).hexdigest()
    p.active = True
    p.log = m.logger
    return p


plg = new_plugin()
plg.init(app)

real_conn = m._get_streaming_connection
Q = "does the thinking control work"
BASE = {"q": Q, "lang": "en-US", "context": "[1] old.example: stale notes",
        "urls": ["https://old.example/"]}
REASON = "First I should consider what the user is really asking about here."
ANSWER = "The visible answer text."
LANG = {'Accept-Language': 'en-US,en;q=0.9'}
EXPLICIT = ('low', 'medium', 'high')


def make_client(cookie=None):
    """A test client whose cookie jar carries the thinking effort.

    Do not hand-set a Cookie header: the test client owns that header and
    overwrites it from its own jar, so the request silently arrives with no
    preference at all -- which reads as "the control does nothing", exactly as it
    did in production.
    """
    c = app.test_client()
    if cookie is not None:
        c.set_cookie(m.THINKING_COOKIE, cookie, domain='localhost')
    return c


def stream_post(client, payload):
    r = client.post('/super-ai-overview/stream', json=dict(payload, tk=sign()), headers=LANG)
    return r.status_code, b''.join(r.response).decode('utf-8', 'replace')


def cached_get(client, query, lang):
    """Hit the read path. /super-ai-overview/stream never reads the store; this route does."""
    r = client.get('/super-ai-overview/cached-answer',
                   query_string={'q': query, 'lang': lang, 'tk': sign()},
                   headers=LANG)
    return r.status_code, r


def answer_of(query, lang, thinking=False):
    try:
        entry = plg.cache.get(query, lang, thinking)
    except Exception:
        return None
    return entry['answer'] if entry else None


def put_answer(query, lang, answer, finish_reason=None, thinking=False):
    try:
        return plg.cache.put(query, lang, answer, finish_reason, thinking) is True
    except Exception:
        return False


def body_of(request):
    return {k: v for k, v in (request or {}).items() if k != 'messages'}


# Each removed variable maps to the attribute it used to set. Asserting the pair
# rather than pattern-matching names: a check that guesses at attribute names
# passes for the wrong reason, which is the only kind of pass worth writing off.
REMOVED_ATTRS = {
    'LLM_INTERACTIVE': 'interactive',
    'LLM_REASONING_MAX_TOKENS': 'reasoning_max_tokens',
    'LLM_CONTEXT_SHALLOW_COUNT': 'context_shallow_count',
    'LLM_CONTEXT_DEEP_COUNT': 'context_deep_count',
    'LLM_OLLAMA_UNLOAD_AFTER': 'ollama_unload_after',
    'LLM_SHOW_REASONING': 'show_reasoning',
    'LLM_SHOW_THINKING_CONTENT': 'show_thinking_content',
}

try:
    # ================================================= 1. the environment surface
    print("=== 1. defaults, and the variables that no longer exist ===")
    d = new_plugin()
    ck("temperature defaults to 1.0", attr_of(d, 'temperature') == 1.0, attr_of(d, 'temperature'))
    ck("max response tokens defaults to 8192",
       attr_of(d, 'max_tokens') == 8192, attr_of(d, 'max_tokens'))
    ck("extra_body defaults to empty JSON", attr_of(d, 'extra_body') == {}, attr_of(d, 'extra_body'))
    ck("self web search defaults to on",
       attr_of(d, 'self_web_search') is True, attr_of(d, 'self_web_search'))
    ck("context count defaults to 30",
       attr_of(d, 'max_results_in_context') == 30, attr_of(d, 'max_results_in_context'))
    ck("thinking effort defaults to unset",
       attr_of(d, 'thinking_effort') == 'unset', attr_of(d, 'thinking_effort'))

    for var, attr in REMOVED_ATTRS.items():
        ck("%s no longer sets .%s" % (var, attr),
           attr_of(new_plugin(**{var: 'true'}), attr) is MISSING)
        ck("nothing else sets .%s either" % attr, attr_of(d, attr) is MISSING)

    ck("LLM_CACHE_MAX_ROWS is inert",
       new_plugin(LLM_CACHE_MAX_ROWS='7').cache.max_rows == new_plugin().cache.max_rows,
       (new_plugin(LLM_CACHE_MAX_ROWS='7').cache.max_rows, new_plugin().cache.max_rows))
    ck("LLM_CACHE_MAX is the name that works",
       new_plugin(LLM_CACHE_MAX='123').cache.max_rows == 123,
       new_plugin(LLM_CACHE_MAX='123').cache.max_rows)
    ck("the prompt is not read from the environment",
       "os.getenv('LLM_SYSTEM_PROMPT'" not in open(PATH, encoding='utf-8').read())

    ck("temperature still settable",
       attr_of(new_plugin(LLM_TEMPERATURE='0.3'), 'temperature') == 0.3)
    ck("a bad temperature falls back to the named default",
       attr_of(new_plugin(LLM_TEMPERATURE='warm'), 'temperature') == 1.0,
       attr_of(new_plugin(LLM_TEMPERATURE='warm'), 'temperature'))
    ck("token cap still settable",
       attr_of(new_plugin(LLM_MAX_RESPONSE_TOKENS='1024'), 'max_tokens') == 1024)
    ck("a zero cap cannot disable itself",
       attr_of(new_plugin(LLM_MAX_RESPONSE_TOKENS='0'), 'max_tokens') >= 1,
       attr_of(new_plugin(LLM_MAX_RESPONSE_TOKENS='0'), 'max_tokens'))
    ck("a negative cap cannot go below one",
       attr_of(new_plugin(LLM_MAX_RESPONSE_TOKENS='-5'), 'max_tokens') >= 1)
    ck("extra_body still parsed",
       attr_of(new_plugin(LLM_EXTRA_BODY='{"top_p": 0.5}'), 'extra_body') == {"top_p": 0.5})
    ck("malformed extra_body degrades to empty rather than crashing",
       attr_of(new_plugin(LLM_EXTRA_BODY='{oops'), 'extra_body') == {})
    ck("an empty extra_body string is accepted",
       attr_of(new_plugin(LLM_EXTRA_BODY=''), 'extra_body') == {})
    ck("context count still settable",
       attr_of(new_plugin(LLM_MAX_RESULTS_IN_CONTEXT='5'), 'max_results_in_context') == 5)
    ck("a negative context count cannot go below zero",
       attr_of(new_plugin(LLM_MAX_RESULTS_IN_CONTEXT='-4'), 'max_results_in_context') == 0)
    ck("self web search still switchable",
       attr_of(new_plugin(LLM_SELF_WEB_SEARCH_TOOL='false'), 'self_web_search') is False)
    for lvl in ('none', 'unset', 'low', 'medium', 'high'):
        ck("effort %s accepted from the environment" % lvl,
           attr_of(new_plugin(LLM_THINKING_EFFORT=lvl), 'thinking_effort') == lvl)
    ck("effort is case and padding tolerant",
       attr_of(new_plugin(LLM_THINKING_EFFORT='  HIGH '), 'thinking_effort') == 'high')
    ck("an unknown effort falls back to unset",
       attr_of(new_plugin(LLM_THINKING_EFFORT='ultra'), 'thinking_effort') == 'unset',
       attr_of(new_plugin(LLM_THINKING_EFFORT='ultra'), 'thinking_effort'))

    # =============================================== 2. the prompt is embedded
    print("=== 2. the system prompt is part of the program ===")
    # Tolerant reads throughout: this file is aimed at older artifacts as an A/B
    # control, and a control that dies at the first missing name cannot show that
    # the assertions further down also have teeth.
    prompt = attr_of(m, 'SYSTEM_PROMPT')
    ck("a SYSTEM_PROMPT constant exists", isinstance(prompt, str), prompt)
    ck("it is substantial prose, not a stub",
       isinstance(prompt, str) and len(prompt) > 400,
       len(prompt) if isinstance(prompt, str) else prompt)
    ck("no attribute shadows it per instance", attr_of(d, 'system_prompt') is MISSING)
    conn_p = FakeConn([plain_round("ok")])
    m._get_streaming_connection = lambda url: (conn_p, '/v1/chat/completions')
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client() as c:
        stream_post(c, BASE)
    sent = conn_p.requests[-1]['messages']
    sysmsg = next((msg['content'] for msg in sent if msg['role'] == 'system'), '')
    ck("the system message carries the embedded prompt",
       isinstance(prompt, str) and prompt[:60] in sysmsg, sysmsg[:90])
    ck("and still gains today's date", 'Today is' in sysmsg, sysmsg[-80:])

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
            return 'not a string'
        for rx in (r'horizontal\s+(?:rule|line)',          # prose name of an <hr>
                   r'`-{2,}`',                             # `---` as its own item
                   r'separat\w*\s+the\s+first\s+section'):  # the deleted sentence
            m = re.search(rx, s, re.I)
            if m:
                return m.group(0)
        return ''

    ck("SYSTEM_PROMPT no longer recommends a markdown horizontal rule",
       _hr_reco(prompt) == '', _hr_reco(prompt))
    ck("the assembled system message carries no such recommendation either",
       _hr_reco(sysmsg) == '', _hr_reco(sysmsg))
    # Positive control for the two absences above: the pipe-table clause is the
    # one place a dash run legitimately remains. Without it, deleting the format
    # line outright would satisfy both bans and still report success.
    ck("while the pipe-table delimiter clause is still asked for",
       '|---|' in sysmsg and 'separator row' in sysmsg,
       (re.search(r'pipe tables[^,]*', sysmsg) or ['<absent>'])[0])
    ck("and the format line still asks for the rest of the subset",
       all(t in sysmsg for t in ('## headings', 'quote blocks', 'pipe tables',
                                 'numbered lists', 'No raw HTML')),
       (re.search(r'Format: markdown subset[^\n]*', sysmsg) or ['<absent>'])[0][:200])

    # =========================================== 3. the control reaches the body
    print("=== 3. the dropdown value decides what the upstream is asked for ===")
    plg.cache.enabled = True
    plg.extra_body = {"reasoning_effort": "none",
                      "chat_template_kwargs": {"enable_thinking": False, "do_sample": True}}
    base_body = json.loads(json.dumps(plg.extra_body))

    def upstream_for(cookie, question=None):
        conn = FakeConn([plain_round(ANSWER)])
        m._get_streaming_connection = lambda url: (conn, '/v1/chat/completions')
        m._TOOL_SUPPORT_CACHE.clear()
        with make_client(cookie) as c:
            code, raw = stream_post(c, dict(BASE, q=question or ("q-%s" % cookie)))
        return body_of(conn.requests[-1]), code, raw

    b_none, _, _ = upstream_for('none')
    ck("none suppresses reasoning upstream",
       b_none.get('reasoning_effort') == 'none'
       and (b_none.get('chat_template_kwargs') or {}).get('enable_thinking') is False, b_none)
    b_unset, _, _ = upstream_for('unset')
    ck("unset leaves the operator body in charge",
       b_unset.get('reasoning_effort') == 'none'
       and b_unset.get('chat_template_kwargs') == base_body['chat_template_kwargs'], b_unset)
    # The request body also carries model/messages/stream/max_tokens/temperature,
    # so the key sets cannot be compared directly. What "adds nothing" means here
    # is that no *thinking* key appeared that the operator did not already set.
    added = set(b_unset) - set(base_body)
    ck("unset introduces no thinking key of its own",
       not [k for k in added if re.search(r'reasoning|thinking|effort', k, re.I)],
       sorted(added))
    ck("unset leaves every operator key intact",
       all(b_unset.get(k) == v for k, v in base_body.items()), b_unset)
    for lvl in EXPLICIT:
        b, code, raw = upstream_for(lvl)
        ck("%s asks the upstream for that effort" % lvl,
           b.get('reasoning_effort') == lvl
           and (b.get('chat_template_kwargs') or {}).get('enable_thinking') is True, b)
        ck("%s keeps unrelated template keys" % lvl,
           (b.get('chat_template_kwargs') or {}).get('do_sample') is True, b)
        ck("%s delivers an answer" % lvl, code == 200 and ANSWER in raw, (code, raw[:90]))
    b_junk, _, _ = upstream_for('bogus-value')
    ck("a hand-edited cookie cannot send an unknown effort upstream",
       b_junk.get('reasoning_effort') == 'none', b_junk)
    ck("the plugin-wide body was not mutated by any request",
       plg.extra_body == base_body, plg.extra_body)

    # ======================================== 4. reasoning reaches the browser
    print("=== 4. when the model thinks, the answer still arrives clean ===")
    conn_t = FakeConn([think_round(REASON, ANSWER)])
    m._get_streaming_connection = lambda url: (conn_t, '/v1/chat/completions')
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client('high') as c:
        code_t, raw_t = stream_post(c, dict(BASE, q="thinking-visible"))
    ck("the stream completes", code_t == 200 and ANSWER in raw_t, (code_t, raw_t[:90]))
    ck("the reasoning itself crossed the wire", REASON in raw_t, raw_t[:160])
    ck("the markers that wrap it are present for the client scanner",
       m.REASONING_OPEN_TOKEN in raw_t and m.REASONING_CLOSE_TOKEN in raw_t, mask(raw_t))
    conn_n = FakeConn([plain_round(ANSWER)])
    m._get_streaming_connection = lambda url: (conn_n, '/v1/chat/completions')
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client('none') as c:
        code_n, raw_n = stream_post(c, dict(BASE, q="no-thinking"))
    ck("none still delivers an answer", code_n == 200 and ANSWER in raw_n, (code_n, raw_n[:90]))
    ck("and no markers appear when there was no reasoning",
       m.REASONING_OPEN_TOKEN not in raw_n, mask(raw_n))

    # ====================================== 5. the shared store and the effort
    print("=== 5. an explicit thinking answer never enters the shared cache ===")
    writes = []
    real_put = m.AnswerCache.put
    def spy_put(self, query, lang, answer, finish_reason=None, *rest, **kw):
        # Record the preference the CALLER expressed, not what landed in the row:
        # the refusal happens inside put(), so a passing test must show the writer
        # was told this was a thinking run.
        thinking = bool(rest[0]) if rest else bool(kw.get('thinking', False))
        writes.append((query, lang, thinking))
        return real_put(self, query, lang, answer, finish_reason, *rest, **kw)
    m.AnswerCache.put = spy_put
    try:
        conn_w = FakeConn([think_round(REASON, ANSWER)])
        m._get_streaming_connection = lambda url: (conn_w, '/v1/chat/completions')
        m._TOOL_SUPPORT_CACHE.clear()
        with make_client('medium') as c:
            stream_post(c, dict(BASE, q="cached-check"))
    finally:
        m.AnswerCache.put = real_put
    ck("the writer was told this was a thinking run",
       any(t for (_q, _l, t) in writes), writes)
    ck("nothing was stored by that run", not [w for w in writes if not w[2]], writes)
    ck("and the store holds no row for it",
       answer_of("cached-check", "en-US", False) is None)
    ck("nor one under the thinking door", answer_of("cached-check", "en-US", True) is None)

    print("=== 6. the default path still caches and replays ===")
    ck("seeding the store works", put_answer(Q, "en-US", "CACHED PLAIN ANSWER") is True)
    code_hit, _ = cached_get(make_client(), Q, "en-US")
    ck("the row is readable with no cookie", code_hit == 200, code_hit)
    ck("and with the default cookie", cached_get(make_client('unset'), Q, "en-US")[0] == 200)
    ck("and with none", cached_get(make_client('none'), Q, "en-US")[0] == 200)
    for lvl in EXPLICIT:
        code_lvl, resp_lvl = cached_get(make_client(lvl), Q, "en-US")
        ck("an explicit %s visitor is not served the plain row" % lvl,
           code_lvl == 404, (code_lvl, resp_lvl.get_data(as_text=True)[:90]))

    # A thinking run must not overwrite the plain row behind it. Comparing stored
    # text cannot prove this -- the collector strips reasoning before storing, so a
    # wrongful write would store text identical to the plain row and every text
    # comparison would still pass. The spy above is what makes it visible.
    before = answer_of(Q, "en-US", False)
    conn_x = FakeConn([think_round(REASON, ANSWER)])
    m._get_streaming_connection = lambda url: (conn_x, '/v1/chat/completions')
    m._TOOL_SUPPORT_CACHE.clear()
    with make_client('low') as c:
        stream_post(c, BASE)
    ck("a thinking run left the shared row untouched",
       answer_of(Q, "en-US", False) == before, (answer_of(Q, "en-US", False) or '')[:90])

    print("=== 7. a thinking answer never wears its markers into the store ===")
    streamed = OPEN + "\n" + REASON + "\n" + CLOSE + "\n\n" + ANSWER
    ck("the scrubber removes the emitted span",
       m.strip_reasoning_spans(streamed).strip() == ANSWER,
       mask(m.strip_reasoning_spans(streamed)))
    ck("the scrubber drops an unterminated span",
       m.strip_reasoning_spans(OPEN + "\n" + REASON) == '')
    ck("ordinary prose is untouched", m.strip_reasoning_spans("plain [1] answer") == "plain [1] answer")
    ck("text still wearing markers is refused even on the plain path",
       put_answer("marker-door", "en-US", OPEN + REASON + CLOSE + ANSWER) is False
       and answer_of("marker-door", "en-US", False) is None)

    # ============================================= 8. the preferences dropdown
    print("=== 8. the preferences control is a five-way dropdown ===")
    plg.thinking_effort = 'unset'

    def prefs(cookie=None):
        with make_client(cookie) as c:
            r = c.get('/preferences', headers=LANG)
            return r.status_code, r.get_data(as_text=True)

    code_p, html_p = prefs()
    ck("the page renders", code_p == 200, code_p)
    ck("the control was injected", 'id="sxng-super-ai-overview-thinking"' in html_p, html_p[:120])
    region = html_p[html_p.find('id="sxng-super-ai-overview-thinking"'):][:900] if 'sxng-super-ai-overview-thinking' in html_p else ''
    ck("it is a select, not a checkbox",
       '<select id="sxng-super-ai-overview-thinking"' in html_p and 'checkbox-onoff' not in region, region[:200])
    for lvl in ('none', 'unset', 'low', 'medium', 'high'):
        ck("option %s is offered" % lvl, 'value="%s"' % lvl in region, region[:400])
    ck("exactly one option is selected",
       region.count('selected="selected"') == 1, region.count('selected="selected"'))
    ck("with no cookie the deployment default is selected",
       'value="unset" selected="selected"' in region, re.findall(r'<option[^>]*>', region))
    for lvl in EXPLICIT + ('none',):
        _c, html_l = prefs(lvl)
        reg_l = html_l[html_l.find('id="sxng-super-ai-overview-thinking"'):][:900]
        ck("cookie %s selects its own option" % lvl,
           'value="%s" selected="selected"' % lvl in reg_l,
           re.findall(r'<option[^>]*selected[^>]*>', reg_l))
    _c, html_junk = prefs('not-a-real-effort')
    reg_j = html_junk[html_junk.find('id="sxng-super-ai-overview-thinking"'):][:900]
    ck("a hand-edited cookie cannot leave the control with nothing selected",
       'value="unset" selected="selected"' in reg_j,
       re.findall(r'<option[^>]*selected[^>]*>', reg_j))
    plg.thinking_effort = 'high'
    _c, html_def = prefs()
    reg_d = html_def[html_def.find('id="sxng-super-ai-overview-thinking"'):][:900]
    ck("the control reflects a non-default deployment setting",
       'value="high" selected="selected"' in reg_d,
       re.findall(r'<option[^>]*selected[^>]*>', reg_d))
    plg.thinking_effort = 'unset'
    _c, html_once = prefs('low')
    ck("the control is injected once, not stacked",
       html_once.count('id="sxng-super-ai-overview-thinking"') == 1, html_once.count('id="sxng-super-ai-overview-thinking"'))
    ck("the change handler writes the cookie",
       'sxng_ai_thinking=' in html_once and 'addEventListener' in html_once)
    ck("nothing from the request is interpolated into the markup",
       'not-a-real-effort' not in html_junk)
    # Position matters as much as presence: the row belongs under the plugin's own
    # fieldset, not floating at the end of the page or inside an unrelated group.
    anchor_at = html_p.find('plugin_labelledbysuper_ai_overview')
    insert_at = html_p.find('id="sxng-super-ai-overview-thinking"')
    unrelated_at = html_p.find('Unrelated')
    ck("the control sits between the plugin row and the next fieldset",
       -1 < anchor_at < insert_at < unrelated_at, (anchor_at, insert_at, unrelated_at))

    # ============================================ 9. the cache door itself
    print("=== 9. the store refuses on both doors for an explicit effort ===")
    probe_q = "a question asked only by this block"
    ck("a plain answer stores", put_answer(probe_q, "en-US", ANSWER) is True)
    ck("the same question at medium reads nothing back",
       answer_of(probe_q, "en-US", True) is None)
    ck("and still reads normally at unset", answer_of(probe_q, "en-US", False) == ANSWER)
    ck("a thinking answer is never written",
       put_answer(probe_q, "en-US", REASON + ANSWER, None, True) is False
       and answer_of(probe_q, "en-US", False) == ANSWER)

finally:
    m._get_streaming_connection = real_conn
    shutil.rmtree(CACHE_DIR, ignore_errors=True)

print("\nPASS %d  FAIL %d" % (P, F))
sys.exit(1 if F else 0)
