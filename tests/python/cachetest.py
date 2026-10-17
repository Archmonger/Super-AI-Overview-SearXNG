"""Standalone functional test of the AnswerCache layer, run on the host.

Extracts the cache block from the plugin source by line anchors (so it tests the
real shipped code, not a transcription), stubs the two module-level names the
block references (logger, PLUGIN_NAME), and exercises the behaviours that matter:
roundtrip, key normalisation, TTL expiry, capacity eviction, the storable gate,
and thread safety.
"""
import json, os, re, sqlite3, sys, tempfile, threading, time, hashlib, typing

# Test the file under test, not a scratch copy of it: an ad-hoc copy drifts
# silently and can certify code that is no longer deployed. Default to the real
# plugin path; accept a path argument for CI or a local checkout.
DEFAULT_PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "super_ai_overview.py")
src = open(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PLUGIN).read()
lines = src.split("\n")
start = next(i for i, l in enumerate(lines) if l == "# Server-side answer cache")
end = next(i for i, l in enumerate(lines) if l.startswith("if typing.TYPE_CHECKING:"))
block = "\n".join(lines[start:end])

class _Log:
    def __init__(self): self.msgs = []
    def warning(self, *a): self.msgs.append(("warn", a))
    def info(self, *a): self.msgs.append(("info", a))
    def error(self, *a): self.msgs.append(("err", a))

log = _Log()
# re is in the real module scope (import re at the top of the plugin). The
# reasoning-toggle helpers compile a pattern at module level, so the stub
# namespace has to carry it or the extraction test fails for the wrong reason.
ns = {"logger": log, "PLUGIN_NAME": "TEST", "re": re, "json": json, "sqlite3": sqlite3,
      "time": time, "hashlib": hashlib, "typing": typing, "threading": threading,
      "CACHE_TTL_DAYS_DEFAULT": 3, "CACHE_MAX_ROWS_DEFAULT": 5000,
      "ERROR_MARKER": "\u26a0\ufe0f"}
exec(compile(block, "<cache-block>", "exec"), ns)

AnswerCache = ns["AnswerCache"]
cache_key = ns["cache_key"]
is_storable = ns["is_storable"]

ok = 0
fails = []
def check(label, cond, extra=""):
    global ok
    if cond: ok += 1
    else:
        fails.append(label + (" :: " + str(extra) if extra else ""))
        print("  FAIL:", label, extra)

tmp = tempfile.mkdtemp(prefix="aicache-")
db = os.path.join(tmp, "answers.sqlite3")

# --- key normalisation ------------------------------------------------
k1 = cache_key("Apple Pie Recipe", "all")
k2 = cache_key("  apple   pie   recipe  ", "ALL")
k3 = cache_key("apple pie recipe", "de")
k4 = cache_key("apple pie recipe", "all")
check("case+whitespace fold", k1 == k2, (k1, k2))
check("lang is significant", k1 != k3)
check("identical input stable", k1 == k4)
check("blank key empty", cache_key("   ", "all") == "")
check("non-str key empty", cache_key(None, "all") == "")

# --- roundtrip --------------------------------------------------------
c = AnswerCache(db, ttl_sec=3 * 86400, max_rows=5000, enabled=True)
check("empty get is None", c.get("anything", "all") is None)
check("put returns True", c.put("quantum tunnelling", "all", "Quantum tunnelling is **barrier penetration**.") is True)
e = c.get("quantum tunnelling", "all")
check("get returns dict", isinstance(e, dict), type(e))
check("answer verbatim", e["answer"] == "Quantum tunnelling is **barrier penetration**.", e)
check("age near zero", e["age_sec"] < 5, e["age_sec"])
check("created_at numeric", isinstance(e["created_at"], float))
check("normalised hit", c.get("  Quantum   TUNNELLING ", "all") is not None)
check("other lang misses", c.get("quantum tunnelling", "de") is None)
check("hits counted", c.get("quantum tunnelling", "all")["age_sec"] >= 0)

st = c.stats()
check("stats rows", st["rows"] == 1, st)
check("stats hits >= 2", st["hits"] >= 2, st)

# --- storable gate ----------------------------------------------------
check("refuse empty", c.put("q1", "all", "") is False)
check("refuse whitespace", c.put("q1", "all", "   ") is False)
check("refuse single char", c.put("q1", "all", "x") is False)
check("refuse error marker", c.put("q2", "all", "here\n\u26a0\ufe0f API error 500. Check server logs.") is False)
check("refuse non-str", c.put("q3", "all", None) is False)
check("refuse length-truncated", c.put("q4", "all", "a real looking answer", "length") is False)
check("refuse content_filter", c.put("q4", "all", "a real looking answer", "content_filter") is False)
check("refuse SAFETY case-insensitive", c.put("q4", "all", "answer", "SAFETY") is False)
check("accept stop", c.put("q4", "all", "a completed answer", "stop") is True)
check("accept missing reason", c.put("q5", "all", "no reason given", None) is True)
check("refused keys really absent", c.get("q2", "all") is None and c.get("q3", "all") is None)

# --- stored text is trimmed ------------------------------------------
# One row per question is shared by every visitor, so it has to be the same text
# whoever generated it. The stream emits reasoning markers padded with newlines
# and the scrubber leaves that padding, so an untrimmed thinking row would differ
# from a plain one by leading blank lines. Trimming happens after the gates, so
# "refuse whitespace" above still has to refuse.
check("padded answer stores trimmed",
      c.put("pad q", "all", "\n\n\n  real answer  \n\n") is True
      and c.get("pad q", "all")["answer"] == "real answer",
      repr(c.get("pad q", "all")["answer"]))
check("whitespace-only is still refused, not stored as empty",
      c.put("pad empty", "all", "\n\t \n") is False and c.get("pad empty", "all") is None)
check("internal blank lines survive, only the edges are trimmed",
      c.put("pad mid", "all", "  first\n\nsecond  ") is True
      and c.get("pad mid", "all")["answer"] == "first\n\nsecond",
      repr(c.get("pad mid", "all")["answer"]))

# --- overwrite (regeneration) ----------------------------------------
c.put("regen q", "all", "FIRST answer")
c.put("regen q", "all", "SECOND answer after regenerate")
check("regenerate overwrites", c.get("regen q", "all")["answer"] == "SECOND answer after regenerate",
      c.get("regen q", "all"))
rows = sqlite3.connect(db).execute("SELECT COUNT(*) FROM super_ai_overview WHERE key=?", (cache_key("regen q", "all"),)).fetchone()[0]
check("overwrite is one row not two", rows == 1, rows)

# --- invalidate ------------------------------------------------------
check("invalidate returns 1", c.invalidate("regen q", "all") == 1)
check("gone after invalidate", c.get("regen q", "all") is None)
check("invalidate missing = 0", c.invalidate("never stored", "all") == 0)

# --- TTL expiry -------------------------------------------------------
c.put("stale q", "all", "old answer")
con = sqlite3.connect(db)
stale_ts = time.time() - (4 * 86400)   # 4 days ago, past the 3-day TTL
con.execute("UPDATE super_ai_overview SET created_at=? WHERE key=?", (stale_ts, cache_key("stale q", "all")))
con.commit(); con.close()
check("expired entry not served", c.get("stale q", "all") is None, "TTL read guard failed")
fresh = c.put("fresh q", "all", "new answer")
check("fresh still served", c.get("fresh q", "all")["answer"] == "new answer", fresh)
# boundary: 2 days is inside the window
con = sqlite3.connect(db)
con.execute("UPDATE super_ai_overview SET created_at=? WHERE key=?",
            (time.time() - 2 * 86400, cache_key("fresh q", "all")))
con.commit(); con.close()
check("2 days is inside TTL", c.get("fresh q", "all") is not None)

# --- capacity eviction -----------------------------------------------
db2 = os.path.join(tmp, "cap.sqlite3")
c2 = AnswerCache(db2, ttl_sec=86400, max_rows=5, enabled=True)
for i in range(9):
    c2.put(f"capq {i}", "all", f"answer {i}")
n = sqlite3.connect(db2).execute("SELECT COUNT(*) FROM super_ai_overview").fetchone()[0]
check("row cap enforced", n == 5, n)
newest = c2.get("capq 8", "all")
oldest = c2.get("capq 0", "all")
check("newest survives cap", newest is not None and newest["answer"] == "answer 8")
check("oldest evicted by cap", oldest is None)
# LRU-on-access.  Nine inserts left only capq 4..8 (cap 5), so capq 4 is the
# *oldest* survivor.  Touching it should outrank its newer-but-untouched
# neighbours and keep it alive while they get pushed out.
check("capq 4 alive before touch", c2.get("capq 4", "all") is not None)
time.sleep(0.01)
c2.get("capq 4", "all")          # bumps accessed_at to now
time.sleep(0.01)
c2.put("capq 9",  "all", "nine")
c2.put("capq 10", "all", "ten")
check("touched oldest row survives", c2.get("capq 4", "all") is not None,
      {i: (c2.get(f"capq {i}", "all") is not None) for i in range(11)})
check("accessed_at actually bumped",
      sqlite3.connect(db2).execute(
          "SELECT accessed_at > created_at FROM super_ai_overview WHERE key=?",
          (cache_key("capq 4", "all"),)).fetchone()[0] == 1)
kept_after = [i for i in range(11) if c2.get(f"capq {i}", "all") is not None]
check("cap still exactly 5", len(kept_after) == 5, kept_after)

# --- disabled switch --------------------------------------------------
db3 = os.path.join(tmp, "off.sqlite3")
c3 = AnswerCache(db3, ttl_sec=3600, max_rows=10, enabled=False)
check("disabled put no-ops", c3.put("offq", "all", "answer") is False)
check("disabled get None", c3.get("offq", "all") is None)
check("disabled creates nothing", not os.path.exists(db3), os.listdir(tmp))

# --- corrupt / unwritable storage degrades to a miss ------------------
bad_dir = os.path.join(tmp, "nodir", "deep")
c4 = AnswerCache(os.path.join(bad_dir, "x.sqlite3"), ttl_sec=3600, max_rows=10, enabled=True)
try:
    r1 = c4.get("whatever", "all")
    check("unwritable get degrades to None", r1 is None, r1)
    r2 = c4.put("whatever", "all", "answer")
    check("unwritable put returns False, no raise", r2 is False, r2)
except Exception as ex:
    check("unwritable storage must not raise", False, repr(ex))

# unreadable file
locked = os.path.join(tmp, "locked.sqlite3")
open(locked, "w").write("this is not a database")
c5 = AnswerCache(locked, ttl_sec=3600, max_rows=10, enabled=True)
try:
    check("corrupt db get -> None", c5.get("z", "all") is None)
    check("corrupt db put -> False", c5.put("z", "all", "answer") is False)
except Exception as ex:
    check("corrupt db must not raise", False, repr(ex))

# --- thread safety ----------------------------------------------------
db6 = os.path.join(tmp, "threads.sqlite3")
c6 = AnswerCache(db6, ttl_sec=3600, max_rows=500, enabled=True)
errs = []
def worker(tid):
    try:
        for i in range(40):
            q = f"t{tid % 5} shared q {i % 12}"
            c6.put(q, "all", f"a{tid}-{i}")
            c6.get(q, "all")
    except Exception as ex:
        errs.append(repr(ex))
ts = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
[t.start() for t in ts]; [t.join() for t in ts]
check("no thread errors", not errs, errs[:3])
n6 = sqlite3.connect(db6).execute("SELECT COUNT(*) FROM super_ai_overview").fetchone()[0]
# 5 query-groups x 12 distinct queries = 60 distinct keys; the point of the
# check is that concurrent writers neither crash nor lose/duplicate rows.
check("threaded writes all landed", n6 == 60, n6)
dupes = sqlite3.connect(db6).execute(
    "SELECT key, COUNT(*) c FROM super_ai_overview GROUP BY key HAVING c > 1").fetchall()
check("no duplicate rows under contention", dupes == [], dupes[:3])
check("threaded read still sane", c6.get("t0 shared q 0", "all") is not None)

print(f"\nPASS {ok}  FAIL {len(fails)}")
if fails:
    for f in fails: print("  -", f)
    sys.exit(1)
