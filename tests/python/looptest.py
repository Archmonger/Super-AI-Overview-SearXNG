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

import hashlib
import hmac
import json
import os
import sys
import time
import traceback

sys.path.insert(0, "/usr/local/searxng")
os.environ["LLM_SELF_WEB_SEARCH_TOOL"] = "true"
os.environ["LLM_MAX_CONSECUTIVE_TOOL_CALLS"] = "3"
os.environ["LLM_CACHE_ENABLED"] = "false"  # a cached answer would skip the loop

PKG_ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, PKG_ROOT)

import super_ai_overview as pkg
from super_ai_overview import http, plugin, research, routes

NS = {"logger": pkg.logger}
for _mod in (research, http, routes, plugin):
    NS.update(vars(_mod))


class _M:
    """Read-only view over the package's merged namespace."""

    def __getattr__(self, name):
        try:
            return NS[name]
        except KeyError:
            raise AttributeError(name) from None


m = _M()


def set_conn(fn):
    """Install one fake upstream transport in every module that holds a binding.

    The route imported _get_streaming_connection by name and the probe reaches it
    through http._post_chat_completion, so a single assignment would leave half
    the plugin talking to the real network.
    """
    http._get_streaming_connection = fn
    routes._get_streaming_connection = fn


import searx

searx.init_settings()
import searx.search as SS

SS.initialize(searx.settings["engines"], check_network=False, enable_metrics=False)
from flask import Flask
from flask_babel import Babel

app = Flask(__name__)
app.config["BABEL_DEFAULT_LOCALE"] = "en"
Babel(app, locale_selector=lambda: "en")

P = F = 0


def ck(name, cond, extra=""):
    global P, F
    if cond:
        P += 1
    else:
        F += 1
        print("  FAIL", name, (":: " + str(extra)[:200]) if extra != "" else "")


plg = m.SXNGPlugin.__new__(m.SXNGPlugin)
plg._load_config()
plg.secret = hashlib.sha256(f"super_ai_overview_{searx.settings['server']['secret_key']}".encode()).hexdigest()
plg.active = True
plg.log = m.logger
plg.init(app)


# ---------------------------------------------------------------- fake transport
class FakeResp:
    """SSE body, one line at a time, as the streaming parser reads it."""

    def __init__(self, lines):
        self._lines = list(lines)
        self.status = 200

    def readline(self):
        return (self._lines.pop(0) + "\n").encode() if self._lines else b""

    def read(self, n=0):
        return b""

    def close(self):
        pass


class FakeJson:
    """Non-streaming body that returns bounded chunks and then EOF."""

    def __init__(self, payload):
        self._p = payload
        self._offset = 0
        self.status = 200

    def read(self, n=0):
        if self._offset >= len(self._p):
            return b""
        end = len(self._p) if n <= 0 else min(len(self._p), self._offset + n)
        chunk = self._p[self._offset : end]
        self._offset = end
        return chunk

    def readline(self):
        return b""

    def close(self):
        pass


def sse(delta, finish=None):
    choice = {"index": 0, "delta": delta}
    if finish:
        choice["finish_reason"] = finish
    return "data: " + json.dumps({"choices": [choice]})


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
        self.last_stream = bool(d.get("stream"))
        if self.last_stream:
            self.stream_n += 1

    def getresponse(self):
        if not self.last_stream:
            # The probe has to report a tool call, or the loop is skipped by design
            # and every assertion below quietly measures the wrong path.
            if not self.probe_ok:
                body = {"choices": [{"message": {"role": "assistant", "content": "no tools here"}}]}
                return FakeJson(json.dumps(body).encode())
            call = {
                "id": "probe-1",
                "type": "function",
                "function": {"name": "web_search", "arguments": json.dumps({"query": "probe"})},
            }
            body = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}
            return FakeJson(json.dumps(body).encode())

        if self.stream_n > len(self.rounds):
            # Ran past the script: answer plainly rather than hang the suite.
            return FakeResp([sse({"content": "OUT OF SCRIPT"}), sse({}, "stop"), "data: [DONE]"])
        return FakeResp(self.rounds[self.stream_n - 1])

    def close(self):
        pass


def tool_call_delta(index, cid, name, arguments):
    tc = {"index": index, "function": {}}
    if cid is not None:
        tc["id"] = cid
    if name is not None:
        tc["function"]["name"] = name
    if arguments is not None:
        tc["function"]["arguments"] = arguments
    return sse({"tool_calls": [tc]})


def search_round(pairs):
    """A round ending in tool_calls: pairs is [(index, id, name, [arg fragments])]."""
    lines = [sse({"role": "assistant", "content": ""})]
    for index, cid, name, frags in pairs:
        for i, frag in enumerate(frags):
            lines.append(tool_call_delta(index, cid if i == 0 else None, name if i == 0 else None, frag))
    lines.append(sse({}, "tool_calls"))
    lines.append("data: [DONE]")
    return lines


def answer_round(text):
    return [sse({"content": text}), sse({}, "stop"), "data: [DONE]"]


def q(text):
    return json.dumps({"query": text})


# ------------------------------------------------------------- fake local search
search_calls = []


def make_search(rows_per_call=2):
    def fake_search(plugin, query, request_obj, app_obj, lang, offset, exclude_urls):
        search_calls.append({"query": query, "offset": offset, "exclude": list(exclude_urls or [])})
        n = offset + 1
        rows = [
            {
                "u": f"https://src{n}{i}.example/p{i}",
                "t": f"Title {n}-{i}",
                "s": f"snippet {n}-{i}",
                "f": "",
            }
            for i in range(rows_per_call)
        ]
        ctx = "\n".join(f"[{n + i}] {r['t']}: {r['s']}" for i, r in enumerate(rows))
        return ctx, rows, len(rows)

    return fake_search


def run_post(client_payload):
    ts = str(time.time())
    tok = ts + "." + hmac.new(plg.secret.encode(), ts.encode(), hashlib.sha256).hexdigest()
    with app.test_client() as c:
        r = c.post("/super-ai-overview/stream", json=dict(client_payload, tk=tok))
        return r.status_code, b"".join(r.response).decode("utf-8", "replace")


def tool_msgs_of(conn, req_index):
    try:
        return [msg for msg in (conn.requests[req_index].get("messages") or []) if msg.get("role") == "tool"]
    except IndexError:
        return []


real_conn = http._get_streaming_connection
real_search = routes._run_self_search
O, C = m.RESEARCH_OPEN_TOKEN, m.RESEARCH_CLOSE_TOKEN
BASE = {
    "q": "what is the latest stable python release",
    "lang": "en-US",
    "context": "[1] old.example: stale notes",
    "urls": ["https://old.example/"],
}

try:
    # ---------------------------------------------------------------- case 1
    print("=== two fragmented calls in one round, then an answer ===")
    search_calls.clear()
    conn = FakeConn(
        rounds=[
            search_round(
                [
                    (0, "call_a", "web_search", ['{"qu', 'ery": "python release"}']),
                    (1, "call_b", "web_search", [q("changelog")]),
                ]
            ),
            answer_round("Python 3.14 [2] is current; details [3]."),
        ]
    )
    set_conn(lambda url: (conn, "/v1/chat/completions"))
    routes._run_self_search = make_search()
    research._TOOL_SUPPORT_CACHE.clear()
    code, raw = run_post(BASE)

    ck("status 200", code == 200, code)
    ck("answer text delivered", "Python 3.14" in raw and "details" in raw, raw[:80])
    ck(
        "probe ran first and non-streaming",
        len(conn.requests) >= 3 and conn.requests[0].get("stream") is False and bool(conn.requests[0].get("tools")),
        [r.get("stream") for r in conn.requests],
    )
    ck("two streaming completions", conn.stream_n == 2, conn.stream_n)

    first = conn.requests[1] if len(conn.requests) > 1 else {}
    second = conn.requests[2] if len(conn.requests) > 2 else {}
    ck("round 1 offers the tool", bool(first.get("tools")), sorted(first))
    ck("round 1 advertises web_search", (first.get("tools") or [{}])[0].get("function", {}).get("name") == "web_search")
    ck("round 1 tool_choice auto", first.get("tool_choice") == "auto")
    ck("tool note reaches the system prompt", "web_search" in (first.get("messages") or [{}])[0].get("content", ""))

    roles = [msg.get("role") for msg in (second.get("messages") or [])]
    ck("round 2 continues the transcript", "assistant" in roles and "tool" in roles, roles)
    tms = tool_msgs_of(conn, 2)
    ck("one tool reply per call", len(tms) == 2, len(tms))
    ck(
        "tool replies carry their call id",
        sorted(msg.get("tool_call_id") for msg in tms) == ["call_a", "call_b"],
        [msg.get("tool_call_id") for msg in tms],
    )
    ck(
        "tool replies are protocol-minimal",
        all(sorted(msg) == ["content", "role", "tool_call_id"] for msg in tms),
        [sorted(msg) for msg in tms],
    )
    asst = [msg for msg in (second.get("messages") or []) if msg.get("tool_calls")]
    ck("assistant message carries both calls", bool(asst) and len(asst[0]["tool_calls"]) == 2, asst[:1])
    if asst:
        calls = asst[0]["tool_calls"]
        ck(
            "call ids preserved from the stream",
            {c["id"] for c in calls} == {"call_a", "call_b"},
            [c["id"] for c in calls],
        )
        ck(
            "fragmented arguments reassembled into valid JSON",
            all(json.loads(c["function"]["arguments"]).get("query") for c in calls),
            [c["function"]["arguments"] for c in calls],
        )
        ck("call order follows index", [c["id"] for c in calls] == ["call_a", "call_b"], [c["id"] for c in calls])
    ck("both searches ran", len(search_calls) == 2, search_calls)

    print("\n--- what the page received ---")
    ck("spans opened and closed evenly", raw.count(O) == raw.count(C) == 2, (raw.count(O), raw.count(C)))
    segs = raw.split(O)[1:]
    labels = [s.split("\n", 1)[0] for s in segs]
    ck(
        "each span labelled with its query",
        all(l.strip() for l in labels) and any("python release" in l for l in labels),
        labels,
    )
    payloads = []
    for seg in segs:
        tail = seg.split(C, 1)[0]
        try:
            payloads.append(json.loads(tail.split("\n", 1)[1]))
        except Exception as exc:  # noqa: BLE001 - malformed payload is reported to the test
            payloads.append({"ERR": str(exc)})
    ck("payloads parse", all("ERR" not in p for p in payloads), payloads)
    if all("ERR" not in p for p in payloads):
        ck(
            "numbering continues across rounds",
            [p.get("n") for p in payloads] == [2, 4],
            [p.get("n") for p in payloads],
        )
        ck(
            "sources carry url and title",
            all(r.get("u") and r.get("t") for p in payloads for r in p["s"]),
            [p["s"][0] for p in payloads],
        )
    ck(
        "already-cited url excluded from searching",
        any("https://old.example/" in sc["exclude"] for sc in search_calls),
        search_calls,
    )
    ck(
        "second search offsets past the first",
        len(search_calls) == 2 and search_calls[1]["offset"] >= 2,
        [sc["offset"] for sc in search_calls],
    )

    # ---------------------------------------------------------------- case 2
    print("\n=== no tool call: ordinary answer, no research furniture ===")
    plain = FakeConn(rounds=[answer_round("Paris is the capital of France.")])
    set_conn(lambda url: (plain, "/v1/chat/completions"))
    research._TOOL_SUPPORT_CACHE.clear()
    code2, raw2 = run_post({"q": "capital of france", "lang": "en-US", "context": "[1] x.example: france", "urls": []})
    ck("plain answer delivered", "Paris" in raw2, raw2[:60])
    ck("no research span without a tool call", O not in raw2 and C not in raw2, raw2[:60])
    ck("single completion issued", plain.stream_n == 1, plain.stream_n)

    # ---------------------------------------------------------------- case 3
    print("\n=== capability probe says no: feature stays off ===")
    search_calls.clear()
    blocked = FakeConn(rounds=[answer_round("Just the answer, no searching.")], probe_ok=False)
    set_conn(lambda url: (blocked, "/v1/chat/completions"))
    routes._run_self_search = make_search()
    research._TOOL_SUPPORT_CACHE.clear()
    code3, raw3 = run_post(BASE)
    ck("answer still delivered", "Just the answer" in raw3, raw3[:60])
    ck("no research span", O not in raw3, raw3[:60])
    ck("no search performed", len(search_calls) == 0, search_calls)
    ck(
        "tools never offered on a streaming call",
        all(not r.get("tools") for r in blocked.requests if r.get("stream")),
        [bool(r.get("tools")) for r in blocked.requests if r.get("stream")],
    )

    # ---------------------------------------------------------------- case 4
    print("\n=== unknown tool name is refused, not executed ===")
    search_calls.clear()
    weird = FakeConn(
        rounds=[
            search_round([(0, "call_x", "delete_everything", ["{}"])]),
            answer_round("Recovered and answered."),
        ]
    )
    set_conn(lambda url: (weird, "/v1/chat/completions"))
    routes._run_self_search = make_search()
    research._TOOL_SUPPORT_CACHE.clear()
    code4, raw4 = run_post(BASE)
    ck("answer delivered after the refusal", "Recovered" in raw4, raw4[:60])
    ck("unknown tool never reached the search path", len(search_calls) == 0, search_calls)
    ck("no research span for the refused call", O not in raw4, raw4[:60])
    wt = tool_msgs_of(weird, 2)
    ck(
        "model told the tool was unknown",
        any("Unknown tool" in (msg.get("content") or "") for msg in wt),
        [msg.get("content") for msg in wt],
    )

    # ---------------------------------------------------------------- case 5
    print("\n=== search returns nothing: span still closes cleanly ===")
    search_calls.clear()

    def none_search(plugin, query, request_obj, app_obj, lang, offset, exclude_urls):
        search_calls.append(query)

    empty = FakeConn(
        rounds=[
            search_round([(0, "call_n", "web_search", [q("obscure thing")])]),
            answer_round("Answered without the search."),
        ]
    )
    set_conn(lambda url: (empty, "/v1/chat/completions"))
    routes._run_self_search = none_search
    research._TOOL_SUPPORT_CACHE.clear()
    code5, raw5 = run_post(BASE)
    ck("answer delivered", "Answered without" in raw5, raw5[:60])
    ck("span closed even with no results", raw5.count(O) == raw5.count(C) == 1, (raw5.count(O), raw5.count(C)))
    ck(
        "no orphan payload between the markers",
        C in raw5 and raw5.split(O, 1)[1].split(C, 1)[0].strip() != "",
        raw5[:80],
    )
    nt = tool_msgs_of(empty, 2)
    ck(
        "model told there were no results",
        any("No results" in (msg.get("content") or "") for msg in nt),
        [msg.get("content") for msg in nt],
    )

    # ---------------------------------------------------------------- case 6
    print("\n=== same query twice: the second is refused, not re-run ===")
    search_calls.clear()
    rep = FakeConn(
        rounds=[
            search_round(
                [(0, "call_1", "web_search", [q("python release")]), (1, "call_2", "web_search", [q("PYTHON Release")])]
            ),
            answer_round("Answered once."),
        ]
    )
    set_conn(lambda url: (rep, "/v1/chat/completions"))
    routes._run_self_search = make_search()
    research._TOOL_SUPPORT_CACHE.clear()
    code6, raw6 = run_post(BASE)
    ck("only one engine hit for the repeated query", len(search_calls) == 1, search_calls)
    # Exactly one span, not two: the refused duplicate searched nothing, so there
    # is nothing to disclose, and emitting an empty "Researched:" row would claim
    # a fetch that never happened.
    ck("one span for the query that actually ran", raw6.count(O) == raw6.count(C) == 1, (raw6.count(O), raw6.count(C)))
    rt = tool_msgs_of(rep, 2)
    ck("both calls still get a tool reply", len(rt) == 2, len(rt))
    ck(
        "duplicate told to use the earlier results",
        sum(1 for msg in rt if "Already searched" in (msg.get("content") or "")) == 1,
        [msg.get("content") for msg in rt],
    )
    # ---------------------------------------------------------------- case 7
    print("\n=== round cap: final request forbids the tool and asks for an answer ===")
    search_calls.clear()
    real_max = plg.max_search_calls
    plg.max_search_calls = 1
    capped = FakeConn(
        rounds=[
            search_round([(0, "call_a", "web_search", [q("first query")])]),
            answer_round("Answered after the cap."),
        ]
    )
    set_conn(lambda url: (capped, "/v1/chat/completions"))
    routes._run_self_search = make_search()
    research._TOOL_SUPPORT_CACHE.clear()
    code7, raw7 = run_post(BASE)
    plg.max_search_calls = real_max
    ck("answer delivered after the cap", "Answered after the cap" in raw7, raw7[:60])
    ck("no completion beyond the cap", capped.stream_n == 2, capped.stream_n)
    final7 = capped.requests[-1] if len(capped.requests) > 1 else {}
    fin_msgs = final7.get("messages") or []
    # The two properties the cap path was missing. Both were measured against the
    # live router: a final request that omits the tools field from a transcript
    # still holding tool results came back with zero content, which the page shows
    # as "No response received" after the searches were already paid for.
    ck("final request still declares the tool", bool(final7.get("tools")), sorted(final7))
    ck("final request forbids calling it", final7.get("tool_choice") == "none", final7.get("tool_choice"))
    ck(
        "final request asks for an answer",
        bool(fin_msgs)
        and fin_msgs[-1].get("role") == "user"
        and "search limit" in (fin_msgs[-1].get("content") or "").lower(),
        fin_msgs[-1] if fin_msgs else None,
    )
    ck(
        "the nudge is not left behind in the transcript",
        sum(1 for x in fin_msgs if "search limit" in (x.get("content") or "").lower()) == 1,
        len(fin_msgs),
    )
    ck("one span for the one search that ran", raw7.count(O) == raw7.count(C) == 1, (raw7.count(O), raw7.count(C)))

    # ---------------------------------------------------------------- case 8
    print("\n=== wall-clock deadline: same final shape as the cap ===")
    search_calls.clear()
    # A negative budget trips the deadline on the first round, reaching an exit a
    # fast search never visits.
    real_budget = routes.WEB_SEARCH_BUDGET_SEC
    routes.WEB_SEARCH_BUDGET_SEC = -1.0
    timed = FakeConn(
        rounds=[
            search_round([(0, "call_a", "web_search", [q("never searched")])]),
            answer_round("Answered after the deadline."),
        ]
    )
    set_conn(lambda url: (timed, "/v1/chat/completions"))
    routes._run_self_search = make_search()
    research._TOOL_SUPPORT_CACHE.clear()
    code8, raw8 = run_post(BASE)
    routes.WEB_SEARCH_BUDGET_SEC = real_budget
    ck("answer delivered after the deadline", "Answered after the deadline" in raw8, raw8[:60])
    ck("no engine hit once the budget was gone", len(search_calls) == 0, search_calls)
    ck("no span for a search that never ran", O not in raw8, raw8[:60])
    fin8 = timed.requests[-1] if len(timed.requests) > 1 else {}
    ck(
        "deadline exit matches the cap's request shape",
        bool(fin8.get("tools")) and fin8.get("tool_choice") == "none",
        (bool(fin8.get("tools")), fin8.get("tool_choice")),
    )
    msgs8 = fin8.get("messages") or []
    ck(
        "deadline exit also asks for an answer",
        bool(msgs8) and "search limit" in (msgs8[-1].get("content") or "").lower(),
        msgs8[-1:],
    )

    # ---------------------------------------------------------------- case 8b
    print("\n=== wall-clock deadline AFTER searches have run (the common exit) ===")
    # Case 8 above reaches the deadline with a negative budget, so it only ever
    # exercises the zero-search path. Now that the default call budget is 5, the
    # realistic way an answer runs out of time is several searches landing and the
    # clock crossing mid-round -- a DIFFERENT branch, with a different tool reply
    # ("Search unavailable." per call, versus the cap's "budget reached") and a
    # different refusal count. Untested branches are where empty completions hide,
    # so this pins the one the raised default actually walks into.
    #
    # The clock is shimmed on the plugin module rather than slept on: a real
    # 25-second wait is neither deterministic nor affordable, and patching the
    # stdlib module globally would leak into every later case. Forwarding
    # everything except monotonic() keeps the route's own time.time() token checks
    # honest.
    search_calls.clear()
    real_time_mod = routes.time

    class _Clock:
        """monotonic() advances STEP seconds per call; all else passes through."""

        STEP = 10.0

        def __init__(self):
            self.n = 0

        def monotonic(self):
            v = self.n * self.STEP
            self.n += 1
            return v

        def __getattr__(self, name):
            return getattr(real_time_mod, name)

    clock = _Clock()
    routes.time = clock
    try:
        five = FakeConn(
            rounds=[
                search_round(
                    [
                        (0, "c0", "web_search", [q("first query")]),
                        (1, "c1", "web_search", [q("second query")]),
                        (2, "c2", "web_search", [q("third query")]),
                    ]
                ),
                answer_round("Answered after the clock ran out."),
            ]
        )
        set_conn(lambda url: (five, "/v1/chat/completions"))
        routes._run_self_search = make_search()
        research._TOOL_SUPPORT_CACHE.clear()
        # The knob must NOT be the thing that stops this round, or the case below
        # silently tests the cap again. The cap is 6 and three calls are asked for,
        # so the only ceiling that can bite here is the clock.
        ambient_calls = plg.max_search_calls
        plg.max_search_calls = m.WEB_SEARCH_MAX_CALLS_CAP
        code8b, raw8b = run_post(BASE)
        plg.max_search_calls = ambient_calls
    finally:
        routes.time = real_time_mod
    # Two of the three land: monotonic is consulted once for the deadline and once
    # per call, so at STEP=10 the third call reads 30.0 against a 25.0 deadline.
    ck("the clock shim was actually consulted", clock.n >= 4, clock.n)
    ck("some searches ran before the clock ran out", len(search_calls) > 0, [s["query"] for s in search_calls])
    ck("but not all of them -- the per-call deadline fired", len(search_calls) == 2, [s["query"] for s in search_calls])
    ck("answer still delivered after the deadline mid-round", "Answered after the clock ran out" in raw8b, raw8b[:60])
    ck(
        "one disclosure per search that actually ran",
        raw8b.count(O) == 2 and raw8b.count(C) == 2,
        (raw8b.count(O), raw8b.count(C)),
    )
    msgs8b = (five.requests[-1] if len(five.requests) > 1 else {}).get("messages") or []
    replies8b = [x for x in msgs8b if x.get("role") == "tool"]
    ck(
        "every call still got a tool reply",
        sorted(x.get("tool_call_id") for x in replies8b) == ["c0", "c1", "c2"],
        [x.get("tool_call_id") for x in replies8b],
    )
    # The distinguishing assertion: this is the DEADLINE branch, not the call-cap
    # branch. Their tool replies differ by wording, and only this one is reached by
    # the raised default.
    refused8b = [x for x in replies8b if "unavailable" in (x.get("content") or "").lower()]
    ck(
        "the refused call cites the clock, not the call cap",
        len(refused8b) == 1 and refused8b[0].get("tool_call_id") == "c2",
        [(x.get("tool_call_id"), (x.get("content") or "")[:30]) for x in replies8b],
    )
    ck(
        "the cap wording is absent, so this is not case 9 in disguise",
        not any("budget reached" in (x.get("content") or "").lower() for x in replies8b),
        [(x.get("tool_call_id"), (x.get("content") or "")[:24]) for x in replies8b],
    )
    fin8b = five.requests[-1] if len(five.requests) > 1 else {}
    ck(
        "deadline-mid-round exit uses the same final request shape",
        bool(fin8b.get("tools")) and fin8b.get("tool_choice") == "none",
        (bool(fin8b.get("tools")), fin8b.get("tool_choice")),
    )

    # ---------------------------------------------------------------- case 9
    print("\n=== call budget: ONE round asking for four searches at once ===")
    # The reported fault exactly: LLM_MAX_CONSECUTIVE_TOOL_CALLS=2 followed by four
    # "Researched:" disclosures. No sequence of single-call rounds reproduces it --
    # the counter advanced per round, so one round returning four parallel calls
    # spent four searches on a budget of two. That is the shape this case pins.
    search_calls.clear()
    # Named for what it bounds, because the counter used to live on a rounds
    # attribute -- which is precisely what made the knob lie about parallel calls.
    ck(
        "the knob is named for searches, not rounds",
        hasattr(plg, "max_search_calls"),
        [n for n in dir(plg) if "search" in n or "tool" in n or "round" in n],
    )
    real_calls = plg.max_search_calls
    plg.max_search_calls = 2
    quad = FakeConn(
        rounds=[
            search_round(
                [
                    (0, "q0", "web_search", [q("query zero")]),
                    (1, "q1", "web_search", [q("query one")]),
                    (2, "q2", "web_search", [q("query two")]),
                    (3, "q3", "web_search", [q("query three")]),
                ]
            ),
            answer_round("Answered after the budget ran out."),
        ]
    )
    set_conn(lambda url: (quad, "/v1/chat/completions"))
    routes._run_self_search = make_search()
    research._TOOL_SUPPORT_CACHE.clear()
    code9, raw9 = run_post(BASE)
    plg.max_search_calls = real_calls
    ck("at most max_search_calls searches executed", len(search_calls) == 2, [s["query"] for s in search_calls])
    ck("exactly two disclosures, not four", raw9.count(O) == 2 and raw9.count(C) == 2, (raw9.count(O), raw9.count(C)))
    ck("the budget stopped it, not the answer", quad.stream_n == 2, quad.stream_n)
    ck("answer still delivered", "Answered after the budget" in raw9, raw9[:60])
    # The constraint that makes this fix non-trivial: every tool call in the
    # assistant turn needs a reply, and an unanswered call makes the next request
    # protocol-invalid -- which this router answers with an empty completion. So the
    # refused calls must be answered, not dropped.
    fin9 = quad.requests[-1] if len(quad.requests) > 1 else {}
    msgs9 = fin9.get("messages") or []
    asst9 = [x for x in msgs9 if x.get("tool_calls")]
    ck(
        "assistant turn still lists all four calls",
        bool(asst9) and len(asst9[0]["tool_calls"]) == 4,
        [len(a["tool_calls"]) for a in asst9],
    )
    replies9 = [x for x in msgs9 if x.get("role") == "tool"]
    ids_replied = sorted(x.get("tool_call_id") for x in replies9)
    ck("every call received a tool reply", ids_replied == ["q0", "q1", "q2", "q3"], ids_replied)
    ck(
        "the two refused calls were refused explicitly",
        sum(1 for x in replies9 if "budget reached" in (x.get("content") or "").lower()) == 2,
        [(x.get("tool_call_id"), (x.get("content") or "")[:28]) for x in replies9],
    )
    # Executed replies carry source rows; refused ones carry the budget notice.
    # Asserted by content rather than by the number a row starts with, because
    # numbering continues across calls and asserting [2]/[3] here would just be
    # restating one particular fake result.
    ck(
        "the two executed calls carried sources",
        sum(
            1
            for x in replies9
            if "Title" in (x.get("content") or "") and "budget" not in (x.get("content") or "").lower()
        )
        == 2,
        [(x.get("tool_call_id"), (x.get("content") or "")[:28]) for x in replies9],
    )
    ck(
        "source numbering continued across the two executed calls",
        any("[2]" in (x.get("content") or "") for x in replies9)
        and any("[4]" in (x.get("content") or "") for x in replies9),
        [(x.get("tool_call_id"), (x.get("content") or "")[:14]) for x in replies9],
    )
    # One disclosure per executed search, and only the queries that really ran are
    # named -- an empty "Researched:" row would advertise a fetch that never
    # happened, which is the failure the no-results case already guards.
    ck("one disclosure per executed search", raw9.count(O) == len(search_calls), (raw9.count(O), len(search_calls)))
    labelled9 = [seg.split(chr(10))[0] for seg in raw9.split(O)[1:]]
    ck(
        "only the two executed queries are disclosed",
        len(labelled9) == 2 and "query zero" in labelled9[0] and "query one" in labelled9[1],
        labelled9,
    )

    # ---------------------------------------------------------------- case 10
    print("\n=== knob parsing: clamp, invalid value, absent value ===")
    # Driven through the shipped _load_config, not by asserting the constants:
    # constants stay green while a parser that ignores them keeps shipping.
    import os as _os

    _KEY = "LLM_MAX_CONSECUTIVE_TOOL_CALLS"
    real_env = _os.environ.get(_KEY)
    try:
        # Expectations come from the module's own constants rather than literals.
        # Hardcoding them here let the sweep keep asserting the OLD default after
        # the default moved: the parser was fine and the test was stale, which is
        # the worst combination because it reads as a passing contract. None means
        # "key absent", which is the default path rather than a value.
        _DEFAULT = m.WEB_SEARCH_MAX_CALLS_DEFAULT
        _CAP = m.WEB_SEARCH_MAX_CALLS_CAP
        # _DEFAULT and _CAP must be DISTINCT from the low bound of 1, or the
        # "clamped up" rows and the "falls back to the default" rows all expect 1
        # and the sweep passes without distinguishing a clamp from a fallback --
        # coverage lost silently, so it is refused here rather than noticed later.
        ck(
            "the default is distinct from the low bound, so the sweep can tell a clamp from a fallback",
            _DEFAULT > 1,
            (_DEFAULT, _CAP),
        )
        ck("the cap is distinct from the low bound, so the clamp is observable", _CAP > 1, (_DEFAULT, _CAP))
        ck("the cap is above the default, so the default is reachable", _CAP >= _DEFAULT, (_DEFAULT, _CAP))
        for _val, _want, _why in [
            ("1", 1, "low bound honoured"),
            # Deliberately NOT _DEFAULT and NOT _CAP: a row that asks for the
            # default and expects the default is satisfied by a parser that
            # ignores the environment entirely, which is the very bug this sweep
            # exists to catch. A value distinct from both proves the env is read.
            (str(1 + (_CAP // 2)), 1 + (_CAP // 2), "value inside the range used as given (distinct from the default)"),
            ("0", 1, "zero clamped up -- a zero budget would never search at all"),
            ("-5", 1, "negative clamped up"),
            (str(_CAP + 93), _CAP, "clamped to the cap, since this multiplies engine hits per request"),
            ("nonsense", _DEFAULT, "unparseable falls back to the default"),
            ("", _DEFAULT, "empty string falls back to the default"),
            (None, _DEFAULT, "absent falls back to the default"),
        ]:
            if _val is None:
                _os.environ.pop(_KEY, None)
            else:
                _os.environ[_KEY] = _val
            plg._load_config()
            ck(f"env {_val!r} -> {_want} ({_why})", plg.max_search_calls == _want, plg.max_search_calls)
    finally:
        if real_env is None:
            _os.environ.pop(_KEY, None)
        else:
            _os.environ[_KEY] = real_env
        plg._load_config()
    # Restoring matters beyond hygiene: every later case in this file runs with the
    # ambient setting, and a leaked clamp would silently change what they measure.
    # The expected side is clamped too: max_search_calls is always clamped, so
    # comparing it against a raw int(real_env) would report a false failure for an
    # ambient value that is out of range to begin with.
    ck(
        "ambient value restored after the sweep",
        plg.max_search_calls == (max(1, min(_CAP, int(real_env))) if real_env else _DEFAULT),
        plg.max_search_calls,
    )

except Exception:  # noqa: BLE001 - the harness reports any failure and keeps teardown
    traceback.print_exc()
    F += 1
finally:
    set_conn(real_conn)
    routes._run_self_search = real_search

print(f"\nPASS {P}  FAIL {F}")
sys.exit(1 if F else 0)
