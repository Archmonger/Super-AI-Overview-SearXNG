"""Server-side answer cache: one sqlite row per (query, language).

Only the answer text is stored, never citation URLs, and every entry point is
best-effort: a cache failure degrades to "no cached answer" rather than
breaking a search.
"""
import hashlib
import sqlite3
import threading
import time
import typing

from . import logger
from .constants import ERROR_MARKER, PLUGIN_NAME
from .reasoning import reasoning_is_storable

# ---------------------------------------------------------------------------
# Server-side answer cache
#
# Answers are stored server-side rather than handed to the browser to be
# re-embedded in the URL fragment as base64.  A fragment cannot carry more than a
# couple of kilobytes, leaks the answer into browser history, logs and Referer
# headers, and dies with the tab.  One row per (query, language), read back on
# page load, so a repeat search costs a sqlite lookup instead of a GPU generation.
#
# Scope is deliberately narrow.  Only the *initial* answer is ever written --
# follow-ups and "Continue" are excluded by the caller -- and "Regenerate" is
# just another initial response, so INSERT OR REPLACE makes the required
# overwrite fall out for free instead of needing a bespoke invalidation path.
#
# Only the answer *text* is stored, never the citation URL list.  The store is
# shared between users and the endpoints accept a caller-supplied query, so
# persisting caller-supplied URLs would let anyone holding a valid token poison
# what "[3]" links to for everybody else for the life of the entry.  A cache hit
# therefore supplies the prose while the reading user's own search supplies the
# sources: the citation numbers are the ones the answer was generated against,
# only their targets come from the current, server-derived result set.
#
# Every entry point is best-effort by contract: a cache failure must degrade to
# "no cached answer" and never break a search, so both get() and put() swallow
# exceptions and report through the return value.
# ---------------------------------------------------------------------------


class AnswerCache:
    """SQLite-backed store of generated answers, shared across threads and workers.

    Why it is shaped this way:

    * One connection per operation.  The store sees a handful of writes a day
      and roughly one read per page load, so a pooled long-lived connection
      buys nothing and would fight granian's blocking threads (sqlite refuses to
      share a connection across threads by default).
    * WAL keeps readers from queueing behind the occasional writer.  This lives
      on the SearXNG data path (local storage), which is what WAL requires --
      it is explicitly unsafe on NFS, so keep LLM_CACHE_DIR on local disk.
    * busy_timeout covers write/write races between threads and between worker
      processes, and ``CREATE TABLE IF NOT EXISTS`` is idempotent, so several
      processes racing to initialise the schema is harmless rather than a
      corrupt-half-table window.
    * Expiry is enforced in the read query, not only by the sweeper, so a row
      can never be served past its TTL even if eviction has not run yet.
    """

    _SCHEMA = """
        CREATE TABLE IF NOT EXISTS super_ai_overview (
            key          TEXT PRIMARY KEY,
            answer       TEXT    NOT NULL,
            created_at   REAL    NOT NULL,
            accessed_at  REAL    NOT NULL DEFAULT 0,
            hits         INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS ix_super_ai_overview_created ON super_ai_overview (created_at);
        CREATE INDEX IF NOT EXISTS ix_super_ai_overview_recent
            ON super_ai_overview ((COALESCE(NULLIF(accessed_at, 0), created_at)));
    """

    def __init__(self, path: str, ttl_sec: float, max_rows: int, enabled: bool = True):
        self.path = path
        self.ttl_sec = ttl_sec
        self.max_rows = max_rows
        self.enabled = enabled
        self._ready = False
        self._local = threading.local()

    # -- plumbing ---------------------------------------------------------

    def _connect(self):
        """One connection per calling thread, opened lazily and reused.

        A connection is cheap to make against a local file but sqlite will not
        let a connection started in one thread be used in another, and granian
        hands requests to a pool of blocking threads.  Thread-local storage gets
        one connection per thread with no locking and no per-request open cost.
        """
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(self.path, timeout=2.0, check_same_thread=False)
            con.row_factory = sqlite3.Row
            try:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.Error:
                # A filesystem that will not take WAL still works with the
                # default rollback journal; contention here is negligible.
                pass
            self._local.con = con
        return con

    def _ensure_schema(self):
        if self._ready:
            return
        con = self._connect()
        con.executescript(self._SCHEMA)
        con.commit()
        self._ready = True

    # -- api ------------------------------------------------------------

    def get(self, query: str, lang: str) -> typing.Optional[dict]:
        """Return the cached entry for this query/language, or None.

        Takes no reasoning preference, and that removal is the whole point of an
        earlier design being reverted.  What the store holds is answer *prose*:
        every writer strips the chain of thought before it can land here (see
        ``put``), so one row is the same text whoever generated it.  The previous
        gate refused to read that row for a visitor who had asked the model to
        think, which bought nothing -- the withheld row was already free of
        reasoning -- while costing that visitor a fresh GPU generation on every
        repeat of every question, forever.  A thinking visitor served a stored
        answer sees the prose without a thought disclosure; that is the trade, and
        it beats an ungoverned wait that no visitor asked for.

        Returns None on miss, on expiry, and on any storage failure -- the
        caller treats all three identically and just generates.
        """
        if not self.enabled:
            return None
        key = cache_key(query, lang)
        if not key:
            return None
        now = time.time()
        try:
            self._ensure_schema()
            con = self._connect()
            cur = con.execute(
                "SELECT answer, created_at FROM super_ai_overview "
                "WHERE key = ? AND created_at > ?",
                (key, now - self.ttl_sec),
            )
            row = cur.fetchone()
            if row is None:
                return None
            # Touch the row so the capacity sweeper keeps answers people are
            # actually reading and drops the ones nobody asked for again.
            con.execute(
                "UPDATE super_ai_overview SET accessed_at = ?, hits = hits + 1 WHERE key = ?",
                (now, key),
            )
            con.commit()
            return {
                "answer": row["answer"],
                "created_at": float(row["created_at"]),
                "age_sec": max(0.0, now - float(row["created_at"])),
            }
        except Exception as exc:  # noqa: BLE001 - cache must never break search
            logger.warning("%s: answer cache read failed, generating instead: %s", PLUGIN_NAME, exc)
            return None

    def put(self, query: str, lang: str, answer: str,
            finish_reason: typing.Optional[str] = None) -> bool:
        """Store (or overwrite) the initial answer.  Returns True when stored.

        Refuses anything that is not a real answer: empty text, an upstream
        error notice, or a response the provider cut short.  Caching any of
        those would pin a broken answer to the query for the whole TTL and
        hide the fact that it was ever broken.  `finish_reason` is the
        provider's own verdict on how the stream ended, gathered from the
        chunks as they arrived.

        Takes no reasoning preference either, mirroring get().  What arrives here
        has already been through :func:`strip_reasoning_spans`, so a thinking run
        and a plain run of the same question produce the same row; there is
        nothing for a per-preference veto to protect.  What must never be stored
        is a chain of thought, and that is enforced by content rather than by
        caller intent: anything still wearing reasoning markers is refused
        outright, which is a strictly stronger gate because it cannot be talked
        past by a cookie.  Text reaching this method with markers intact got past
        a bug at the writer, which is exactly when a redundant gate earns its keep.

        Stored columns: answer text plus timestamps only -- see the module
        header for why the citation URL list is deliberately not persisted.
        """
        if not self.enabled:
            return False
        if not is_storable(answer, finish_reason):
            return False
        if not reasoning_is_storable(answer):
            return False
        # Stored trimmed, for the reason the doors no longer take a preference: a
        # row is meant to be the one text any visitor gets for this question, and
        # the emitter yields the reasoning markers padded with newlines. Stripping
        # them leaves that padding behind, so a thinking-generated row would have
        # differed from a plain one by leading blank lines -- the same answer with
        # two spellings. The markdown renderer skips blank lines either way, so
        # this is about the invariant rather than about what anyone can see.
        answer = answer.strip()
        key = cache_key(query, lang)
        if not key:
            return False
        now = time.time()
        try:
            self._ensure_schema()
            con = self._connect()
            con.execute(
                "INSERT OR REPLACE INTO super_ai_overview "
                "(key, answer, created_at, accessed_at, hits) "
                "VALUES (?, ?, ?, 0, 0)",
                (key, answer, now),
            )
            self._sweep(con, now)
            con.commit()
            return True
        except Exception as exc:  # noqa: BLE001 - cache must never break search
            logger.warning("%s: answer cache write failed, answer still delivered: %s", PLUGIN_NAME, exc)
            return False

    def invalidate(self, query: str, lang: str) -> int:
        """Drop one entry. Used by regeneration for an explicit fresh start.

        No reasoning argument: the store holds one prose row per question whoever
        generated it, so there is exactly one row to drop.
        """
        if not self.enabled:
            return 0
        key = cache_key(query, lang)
        if not key:
            return 0
        try:
            self._ensure_schema()
            con = self._connect()
            n = con.execute("DELETE FROM super_ai_overview WHERE key = ?", (key,)).rowcount
            con.commit()
            return n
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s: answer cache invalidate failed: %s", PLUGIN_NAME, exc)
            return 0

    # -- eviction -------------------------------------------------------

    def _sweep(self, con, now: float) -> None:
        """Drop stale rows, then trim to the row cap, newest-first.

        Age is the requirement (default three days); the cap is a belt-and-
        braces guard so an unattended instance cannot grow the file forever.
        Trimming ranks by last activity rather than insertion so a frequently
        re-read answer outranks one generated long ago and never looked at.
        """
        expired = con.execute(
            "DELETE FROM super_ai_overview WHERE created_at <= ?", (now - self.ttl_sec,)
        ).rowcount
        trimmed = 0
        if self.max_rows > 0:
            trimmed = con.execute(
                "DELETE FROM super_ai_overview WHERE key NOT IN ("
                "  SELECT key FROM super_ai_overview "
                "  ORDER BY COALESCE(NULLIF(accessed_at, 0), created_at) DESC LIMIT ?"
                ")",
                (self.max_rows,),
            ).rowcount
        if expired or trimmed:
            logger.info(
                "%s: answer cache sweep dropped %d expired, %d over capacity (%d rows kept)",
                PLUGIN_NAME, expired, trimmed,
                con.execute("SELECT COUNT(*) FROM super_ai_overview").fetchone()[0],
            )

    def stats(self) -> dict:
        try:
            self._ensure_schema()
            con = self._connect()
            now = time.time()
            row = con.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(hits), 0) AS h, "
                "MIN(created_at) AS oldest, MAX(created_at) AS newest, "
                "SUM(CASE WHEN created_at <= ? THEN 1 ELSE 0 END) AS stale "
                "FROM super_ai_overview",
                (now - self.ttl_sec,),
            ).fetchone()
            return {
                "enabled": self.enabled,
                "path": self.path,
                "ttl_sec": self.ttl_sec,
                "max_rows": self.max_rows,
                "rows": row["n"] or 0,
                "hits": row["h"] or 0,
                "stale": row["stale"] or 0,
                "oldest": row["oldest"],
                "newest": row["newest"],
            }
        except Exception as exc:  # noqa: BLE001
            return {"enabled": self.enabled, "error": str(exc)}


def cache_key(query: str, lang: str) -> str:
    """Stable key for a query/language pair.

    Case and whitespace are folded away because they do not change what the model
    produces -- "Apple Pie", "apple  pie" and "APPLE PIE\r\n" are the same
    question and should not each burn a generation.  Nothing else is normalised:
    doing more (stemming, punctuation) risks answering a different question.

    Deliberately has no notion of the thinking toggle.  Every writer strips the
    chain of thought before it can be stored, so a row is answer prose and means
    the same thing to every visitor: one row per question is the honest shape, and
    keying by the reader's reasoning preference would only fragment the store into
    rows that differ by who happened to ask first.
    """
    if not isinstance(query, str):
        return ""
    folded = " ".join(query.split()).strip()
    if not folded:
        return ""
    lang_part = (lang or "all").strip().lower()
    digest = hashlib.sha256(f"{folded.casefold()}\x00{lang_part}".encode("utf-8")).hexdigest()
    return f"super_ai_overview:v1:{digest}"


# Provider finish reasons meaning "this answer was cut short or suppressed".
# A set so a new provider's spelling is a one-line addition here rather than a
# change to the caching logic.
TRUNCATED_FINISH_REASONS = frozenset({
    "length", "max_tokens", "content_filter", "safety", "recitation",
})


def is_storable(answer: typing.Any, finish_reason: typing.Optional[str] = None) -> bool:
    """True only for text worth caching for days.

    An empty answer, or one carrying the plugin's own upstream-error notice, is a
    transient failure.  Storing it would answer the query with an error until it
    expires, which is much worse than asking again.

    A finish reason saying the model was cut off also disqualifies the text: a
    half answer cached for three days looks authoritative and never gets
    regenerated.  A *missing* reason is accepted -- plenty of providers never
    send one -- because refusing to cache on silence would quietly disable the
    cache altogether.
    """
    if not isinstance(answer, str):
        return False
    text = answer.strip()
    if len(text) < 2:
        return False
    if ERROR_MARKER in text:
        return False
    if finish_reason and finish_reason.strip().lower() in TRUNCATED_FINISH_REASONS:
        return False
    return True
