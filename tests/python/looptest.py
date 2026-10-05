"""Drive the tool loop with scripted upstream responses -- no network, no model.

Why this exists: the loop accumulated tool-call deltas into one dict while
exporting a different one, so tool_out["calls"] was always empty, the loop saw no
calls, and the answer came back as zero bytes. Every layer above reported success
-- litellm 200, Flask 200, browser with no errors -- so only driving the loop end
to end caught it, and only after it had cost a deployment cycle. Scripting the
upstream turns that failure into a test failure in seconds, and covers cases a
live model will not reproduce on demand: two calls in one round, arguments
fragmented mid-word, a search that fails, an unknown tool, a repeated query.

Requests and replies are built as dicts, never as JSON literals with escaped
quotes: the argument fragments contain quote characters that fight Python's own
string syntax, and a dict is what the real serializer receives anyway.
"""
import sys, os, json, time, hmac, hashlib, importlib.util
sys.path.insert(0, '/usr/local/searxng')
os.environ['LLM_SELF_WEB_SEARCH_TOOL'] = 'true'
os.environ['LLM_MAX_CONSECUTIVE_TOOL_CALLS'] = '3'
os.environ['LLM_CACHE_ENABLED'] = 'false'   # a cached answer would skip the loop

spec = importlib.util.spec_from_file_location("plg_under_test", sys.argv[1])
m = importlib.util.module_from_spec(spec); sys.modules["plg_under_test"] = m
spec.loader.exec_module(m)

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
    if cond: P += 1
    else: F += 1; print("  FAIL", name, (':: ' + str(extra)[:200]) if extra != '' else '')

plg = m.SXNGPlugin.__new__(m.SXNGPlugin)
plg._load_config()
plg.secret = hashlib.sha256(f"ai_answers_{searx.settings['server']['secret_key']}".encode()).hexdigest()
plg.active = True
plg.log = m.logger
plg.init(app)


# ---------------------------------------------------------------- fake transport
class FakeResp:
    """SSE body, one line at a time, as the streaming parser reads it."""
    def __init__(self, lines): self._lines = list(lines); self.status = 200
    def readline(self):
        return (self._lines.pop(0) + '\n').encode() if self._lines else b''
    def read(self, n=0): return b''
    def close(self): pass


class FakeJson:
    """Non-streaming body, read in one piece, as _post_chat_completion reads it."""
    def __init__(self, payload): self._p = payload; self.status = 200
    def read(self, n=0): return self._p
    def readline(self): return b''
    def close(self): pass


def sse(delta, finish=None):
    choice = {"index": 0, "delta": delta}
    if finish: choice["finish_reason"] = finish
    return 'data: ' + json.dumps({"choices": [choice]})


class FakeConn:
    """Two request shapes share one connection.

    The capability probe is a non-streaming JSON completion; the loop's rounds are
    SSE. Dispatching on the request's own 'stream' flag is what keeps them from
    taking each other's reply -- counting requests instead let the probe eat round
    one's response, which looked exactly like a loop that refused to iterate.
    """
    def __init__(self, rounds=None, probe_ok=True):
        self.requests = []
        self.stream_n = 0
        self.last_stream = True
        self.probe_ok = probe_ok
        self.rounds = rounds if rounds is not None else []

    def request(self, method, path, body=None, headers=None, *a, **k):
        d = json.loads(body.decode() if isinstance(body, bytes) else body)
        self.requests.append(d)
        self.last_stream = bool(d.get('stream'))
        if self.last_stream: self.stream_n += 1

    def getresponse(self):
        if not self.last_stream:
            # The probe has to report a tool call, or the loop is skipped by design
            # and every assertion below quietly measures the wrong path.
            if not self.probe_ok:
                body = {"choices": [{"message": {"role": "assistant",
                                                 "content": "no tools here"}}]}
                return FakeJson(json.dumps(body).encode())
            call = {"id": "probe-1", "type": "function",
                    "function": {"name": "web_search",
                                 "arguments": json.dumps({"query": "probe"})}}
            body = {"choices": [{"message": {"role": "assistant", "content": None,
                                             "tool_calls": [call]}}]}
            return FakeJson(json.dumps(body).encode())

        if self.stream_n > len(self.rounds):
            # Ran past the script: answer plainly rather than hang the suite.
            return FakeResp([sse({"content": "OUT OF SCRIPT"}), sse({}, "stop"), 'data: [DONE]'])
        return FakeResp(self.rounds[self.stream_n - 1])

    def close(self): pass


def tool_call_delta(index, cid, name, arguments):
    tc = {"index": index, "function": {}}
    if cid is not None: tc["id"] = cid
    if name is not None: tc["function"]["name"] = name
    if arguments is not None: tc["function"]["arguments"] = arguments
    return sse({"tool_calls": [tc]})


def search_round(pairs):
    """A round ending in tool_calls: pairs is [(index, id, name, [arg fragments])]."""
    lines = [sse({"role": "assistant", "content": ""})]
    for index, cid, name, frags in pairs:
        for i, frag in enumerate(frags):
            lines.append(tool_call_delta(index, cid if i == 0 else None,
                                         name if i == 0 else None, frag))
    lines.append(sse({}, "tool_calls"))
    lines.append('data: [DONE]')
    return lines


def answer_round(text):
    return [sse({"content": text}), sse({}, "stop"), 'data: [DONE]']


def q(text):
    return json.dumps({"query": text})


# ------------------------------------------------------------- fake local search
search_calls = []

def make_search(rows_per_call=2):
    def fake_search(plugin, query, request_obj, app_obj, lang, offset, exclude_urls):
        search_calls.append({'query': query, 'offset': offset, 'exclude': list(exclude_urls or [])})
        n = offset + 1
        rows = [{"u": "https://src%d%d.example/p%d" % (n, i, i), "t": "Title %d-%d" % (n, i),
                 "s": "snippet %d-%d" % (n, i), "f": ""} for i in range(rows_per_call)]
        ctx = "\n".join("[%d] %s: %s" % (n + i, r['t'], r['s']) for i, r in enumerate(rows))
        return ctx, rows, len(rows)
    return fake_search


def run_post(client_payload):
    ts = str(time.time())
    tok = ts + '.' + hmac.new(plg.secret.encode(), ts.encode(), hashlib.sha256).hexdigest()
    with app.test_client() as c:
        r = c.post('/ai-stream', json=dict(client_payload, tk=tok))
        return r.status_code, b''.join(r.response).decode('utf-8', 'replace')


def tool_msgs_of(conn, req_index):
    try:
        return [msg for msg in (conn.requests[req_index].get('messages') or [])
                if msg.get('role') == 'tool']
    except IndexError:
        return []


real_conn = m._get_streaming_connection
real_search = m._run_self_search
O, C = m.RESEARCH_OPEN_TOKEN, m.RESEARCH_CLOSE_TOKEN
BASE = {"q": "what is the latest stable python release", "lang": "en-US",
        "context": "[1] old.example: stale notes", "urls": ["https://old.example/"]}

try:
    # ---------------------------------------------------------------- case 1
    print("=== two fragmented calls in one round, then an answer ===")
    search_calls.clear()
    conn = FakeConn(rounds=[
        search_round([
            (0, "call_a", "web_search", ['{"qu', 'ery": "python release"}']),
            (1, "call_b", "web_search", [q("changelog")]),
        ]),
        answer_round("Python 3.14 [2] is current; details [3]."),
    ])
    m._get_streaming_connection = lambda url: (conn, '/v1/chat/completions')
    m._run_self_search = make_search()
    m._TOOL_SUPPORT_CACHE.clear()
    code, raw = run_post(BASE)

    ck("status 200", code == 200, code)
    ck("answer text delivered", "Python 3.14" in raw and "details" in raw, raw[:80])
    ck("probe ran first and non-streaming",
       len(conn.requests) >= 3 and conn.requests[0].get('stream') is False
       and bool(conn.requests[0].get('tools')), [r.get('stream') for r in conn.requests])
    ck("two streaming completions", conn.stream_n == 2, conn.stream_n)

    first = conn.requests[1] if len(conn.requests) > 1 else {}
    second = conn.requests[2] if len(conn.requests) > 2 else {}
    ck("round 1 offers the tool", bool(first.get('tools')), sorted(first))
    ck("round 1 advertises web_search",
       (first.get('tools') or [{}])[0].get('function', {}).get('name') == 'web_search')
    ck("round 1 tool_choice auto", first.get('tool_choice') == 'auto')
    ck("tool note reaches the system prompt",
       'web_search' in (first.get('messages') or [{}])[0].get('content', ''))

    roles = [msg.get('role') for msg in (second.get('messages') or [])]
    ck("round 2 continues the transcript", 'assistant' in roles and 'tool' in roles, roles)
    tms = tool_msgs_of(conn, 2)
    ck("one tool reply per call", len(tms) == 2, len(tms))
    ck("tool replies carry their call id",
       sorted(msg.get('tool_call_id') for msg in tms) == ['call_a', 'call_b'],
       [msg.get('tool_call_id') for msg in tms])
    ck("tool replies are protocol-minimal",
       all(sorted(msg) == ['content', 'role', 'tool_call_id'] for msg in tms),
       [sorted(msg) for msg in tms])
    asst = [msg for msg in (second.get('messages') or []) if msg.get('tool_calls')]
    ck("assistant message carries both calls", bool(asst) and len(asst[0]['tool_calls']) == 2, asst[:1])
    if asst:
        calls = asst[0]['tool_calls']
        ck("call ids preserved from the stream", {c['id'] for c in calls} == {'call_a', 'call_b'},
           [c['id'] for c in calls])
        ck("fragmented arguments reassembled into valid JSON",
           all(json.loads(c['function']['arguments']).get('query') for c in calls),
           [c['function']['arguments'] for c in calls])
        ck("call order follows index", [c['id'] for c in calls] == ['call_a', 'call_b'],
           [c['id'] for c in calls])
    ck("both searches ran", len(search_calls) == 2, search_calls)

    print("\n--- what the page received ---")
    ck("spans opened and closed evenly", raw.count(O) == raw.count(C) == 2, (raw.count(O), raw.count(C)))
    segs = raw.split(O)[1:]
    labels = [s.split('\n', 1)[0] for s in segs]
    ck("each span labelled with its query",
       all(l.strip() for l in labels) and any('python release' in l for l in labels), labels)
    payloads = []
    for seg in segs:
        tail = seg.split(C, 1)[0]
        try: payloads.append(json.loads(tail.split('\n', 1)[1]))
        except Exception as exc: payloads.append({'ERR': str(exc)})
    ck("payloads parse", all('ERR' not in p for p in payloads), payloads)
    if all('ERR' not in p for p in payloads):
        ck("numbering continues across rounds", [p.get('n') for p in payloads] == [2, 4],
           [p.get('n') for p in payloads])
        ck("sources carry url and title",
           all(r.get('u') and r.get('t') for p in payloads for r in p['s']),
           [p['s'][0] for p in payloads])
    ck("already-cited url excluded from searching",
       any('https://old.example/' in sc['exclude'] for sc in search_calls), search_calls)
    ck("second search offsets past the first",
       len(search_calls) == 2 and search_calls[1]['offset'] >= 2,
       [sc['offset'] for sc in search_calls])

    # ---------------------------------------------------------------- case 2
    print("\n=== no tool call: ordinary answer, no research furniture ===")
    plain = FakeConn(rounds=[answer_round("Paris is the capital of France.")])
    m._get_streaming_connection = lambda url: (plain, '/v1/chat/completions')
    m._TOOL_SUPPORT_CACHE.clear()
    code2, raw2 = run_post({"q": "capital of france", "lang": "en-US",
                            "context": "[1] x.example: france", "urls": []})
    ck("plain answer delivered", "Paris" in raw2, raw2[:60])
    ck("no research span without a tool call", O not in raw2 and C not in raw2, raw2[:60])
    ck("single completion issued", plain.stream_n == 1, plain.stream_n)

    # ---------------------------------------------------------------- case 3
    print("\n=== capability probe says no: feature stays off ===")
    search_calls.clear()
    blocked = FakeConn(rounds=[answer_round("Just the answer, no searching.")], probe_ok=False)
    m._get_streaming_connection = lambda url: (blocked, '/v1/chat/completions')
    m._run_self_search = make_search()
    m._TOOL_SUPPORT_CACHE.clear()
    code3, raw3 = run_post(BASE)
    ck("answer still delivered", "Just the answer" in raw3, raw3[:60])
    ck("no research span", O not in raw3, raw3[:60])
    ck("no search performed", len(search_calls) == 0, search_calls)
    ck("tools never offered on a streaming call",
       all(not r.get('tools') for r in blocked.requests if r.get('stream')),
       [bool(r.get('tools')) for r in blocked.requests if r.get('stream')])

    # ---------------------------------------------------------------- case 4
    print("\n=== unknown tool name is refused, not executed ===")
    search_calls.clear()
    weird = FakeConn(rounds=[
        search_round([(0, "call_x", "delete_everything", ['{}'])]),
        answer_round("Recovered and answered."),
    ])
    m._get_streaming_connection = lambda url: (weird, '/v1/chat/completions')
    m._run_self_search = make_search()
    m._TOOL_SUPPORT_CACHE.clear()
    code4, raw4 = run_post(BASE)
    ck("answer delivered after the refusal", "Recovered" in raw4, raw4[:60])
    ck("unknown tool never reached the search path", len(search_calls) == 0, search_calls)
    ck("no research span for the refused call", O not in raw4, raw4[:60])
    wt = tool_msgs_of(weird, 2)
    ck("model told the tool was unknown",
       any('Unknown tool' in (msg.get('content') or '') for msg in wt),
       [msg.get('content') for msg in wt])

    # ---------------------------------------------------------------- case 5
    print("\n=== search returns nothing: span still closes cleanly ===")
    search_calls.clear()
    def none_search(plugin, query, request_obj, app_obj, lang, offset, exclude_urls):
        search_calls.append(query)
        return None
    empty = FakeConn(rounds=[
        search_round([(0, "call_n", "web_search", [q("obscure thing")])]),
        answer_round("Answered without the search."),
    ])
    m._get_streaming_connection = lambda url: (empty, '/v1/chat/completions')
    m._run_self_search = none_search
    m._TOOL_SUPPORT_CACHE.clear()
    code5, raw5 = run_post(BASE)
    ck("answer delivered", "Answered without" in raw5, raw5[:60])
    ck("span closed even with no results", raw5.count(O) == raw5.count(C) == 1,
       (raw5.count(O), raw5.count(C)))
    ck("no orphan payload between the markers",
       C in raw5 and raw5.split(O, 1)[1].split(C, 1)[0].strip() != '', raw5[:80])
    nt = tool_msgs_of(empty, 2)
    ck("model told there were no results",
       any('No results' in (msg.get('content') or '') for msg in nt),
       [msg.get('content') for msg in nt])

    # ---------------------------------------------------------------- case 6
    print("\n=== same query twice: the second is refused, not re-run ===")
    search_calls.clear()
    rep = FakeConn(rounds=[
        search_round([(0, "call_1", "web_search", [q("python release")]),
                      (1, "call_2", "web_search", [q("PYTHON Release")])]),
        answer_round("Answered once."),
    ])
    m._get_streaming_connection = lambda url: (rep, '/v1/chat/completions')
    m._run_self_search = make_search()
    m._TOOL_SUPPORT_CACHE.clear()
    code6, raw6 = run_post(BASE)
    ck("only one engine hit for the repeated query", len(search_calls) == 1, search_calls)
    # Exactly one span, not two: the refused duplicate searched nothing, so there
    # is nothing to disclose, and emitting an empty "Researched:" row would claim
    # a fetch that never happened.
    ck("one span for the query that actually ran", raw6.count(O) == raw6.count(C) == 1,
       (raw6.count(O), raw6.count(C)))
    rt = tool_msgs_of(rep, 2)
    ck("both calls still get a tool reply", len(rt) == 2, len(rt))
    ck("duplicate told to use the earlier results",
       sum(1 for msg in rt if 'Already searched' in (msg.get('content') or '')) == 1,
       [msg.get('content') for msg in rt])
    # ---------------------------------------------------------------- case 7
    print("\n=== round cap: final request forbids the tool and asks for an answer ===")
    search_calls.clear()
    real_max = plg.max_consecutive_tool_calls
    plg.max_consecutive_tool_calls = 1
    capped = FakeConn(rounds=[
        search_round([(0, "call_a", "web_search", [q("first query")])]),
        answer_round("Answered after the cap."),
    ])
    m._get_streaming_connection = lambda url: (capped, '/v1/chat/completions')
    m._run_self_search = make_search()
    m._TOOL_SUPPORT_CACHE.clear()
    code7, raw7 = run_post(BASE)
    plg.max_consecutive_tool_calls = real_max
    ck("answer delivered after the cap", "Answered after the cap" in raw7, raw7[:60])
    ck("no completion beyond the cap", capped.stream_n == 2, capped.stream_n)
    final7 = capped.requests[-1] if len(capped.requests) > 1 else {}
    fin_msgs = final7.get('messages') or []
    # The two properties the cap path was missing. Both were measured against the
    # live router: a final request that omits the tools field from a transcript
    # still holding tool results came back with zero content, which the page shows
    # as "No response received" after the searches were already paid for.
    ck("final request still declares the tool", bool(final7.get('tools')), sorted(final7))
    ck("final request forbids calling it", final7.get('tool_choice') == 'none', final7.get('tool_choice'))
    ck("final request asks for an answer",
       bool(fin_msgs) and fin_msgs[-1].get('role') == 'user'
       and 'search limit' in (fin_msgs[-1].get('content') or '').lower(),
       fin_msgs[-1] if fin_msgs else None)
    ck("the nudge is not left behind in the transcript",
       sum(1 for x in fin_msgs if 'search limit' in (x.get('content') or '').lower()) == 1,
       len(fin_msgs))
    ck("one span for the one search that ran", raw7.count(O) == raw7.count(C) == 1,
       (raw7.count(O), raw7.count(C)))

    # ---------------------------------------------------------------- case 8
    print("\n=== wall-clock deadline: same final shape as the cap ===")
    search_calls.clear()
    # A negative budget trips the deadline on the first round, reaching an exit a
    # fast search never visits.
    real_budget = m.WEB_SEARCH_BUDGET_SEC
    m.WEB_SEARCH_BUDGET_SEC = -1.0
    timed = FakeConn(rounds=[
        search_round([(0, "call_a", "web_search", [q("never searched")])]),
        answer_round("Answered after the deadline."),
    ])
    m._get_streaming_connection = lambda url: (timed, '/v1/chat/completions')
    m._run_self_search = make_search()
    m._TOOL_SUPPORT_CACHE.clear()
    code8, raw8 = run_post(BASE)
    m.WEB_SEARCH_BUDGET_SEC = real_budget
    ck("answer delivered after the deadline", "Answered after the deadline" in raw8, raw8[:60])
    ck("no engine hit once the budget was gone", len(search_calls) == 0, search_calls)
    ck("no span for a search that never ran", O not in raw8, raw8[:60])
    fin8 = timed.requests[-1] if len(timed.requests) > 1 else {}
    ck("deadline exit matches the cap's request shape",
       bool(fin8.get('tools')) and fin8.get('tool_choice') == 'none',
       (bool(fin8.get('tools')), fin8.get('tool_choice')))
    msgs8 = fin8.get('messages') or []
    ck("deadline exit also asks for an answer",
       bool(msgs8) and 'search limit' in (msgs8[-1].get('content') or '').lower(), msgs8[-1:])

except Exception:
    import traceback; traceback.print_exc(); F += 1
finally:
    m._get_streaming_connection = real_conn
    m._run_self_search = real_search

print("\nPASS %d  FAIL %d" % (P, F))
sys.exit(1 if F else 0)
