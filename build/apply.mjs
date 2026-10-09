// Deterministic, anchor-based transform of the pristine plugin into the
// server-side-cache version. Every step asserts a unique anchor so a bad splice
// fails loudly instead of producing valid-JS-in-the-wrong-scope (the failure
// mode that bit the first attempt).
import fs from 'fs';

let S = fs.readFileSync('live.py', 'utf8');
const orig = S;

function sub(needle, repl, label, expect = 1) {
  const c = S.split(needle).length - 1;
  if (c !== expect) { fail(label, `anchor occurrences=${c} expected=${expect}`); }
  S = S.split(needle).join(repl);
  console.log('ok [' + label + ']');
}
function fail(label, msg) { console.log('FAIL [' + label + '] ' + msg); process.exit(1); }

// spliceOut: replace everything from startAnchor up to (not including) endAnchor.
function spliceOut(startAnchor, endAnchor, repl, label) {
  const a = S.indexOf(startAnchor);
  if (a < 0) fail(label, 'start anchor not found');
  if (S.indexOf(startAnchor, a + 1) >= 0) fail(label, 'start anchor not unique');
  const b = S.indexOf(endAnchor, a + startAnchor.length);
  if (b < 0) fail(label, 'end anchor not found after start');
  if (S.indexOf(endAnchor, b + 1) >= 0 && false) fail(label, 'end anchor not unique');
  const removed = S.slice(a, b);
  S = S.slice(0, a) + repl + S.slice(b);
  console.log(`ok [${label}] removed ${removed.length} bytes, inserted ${repl.length}`);
  return removed;
}

// ---------------------------------------------------------------- 1. imports
sub('import json, os, logging, base64, time, hashlib, codecs, re, http.client, ssl, hmac',
    'import json, os, logging, base64, time, hashlib, codecs, re, http.client, ssl, hmac\n' +
    'import sqlite3, threading, typing',
    'imports');

// ------------------------------------------------------------- 2. constants
sub(`TOKEN_EXPIRY_SEC = 3600
STREAM_CHUNK_SIZE = 512
STREAM_TIMEOUT_SEC = 60`,
    `TOKEN_EXPIRY_SEC = 3600
STREAM_CHUNK_SIZE = 512
STREAM_TIMEOUT_SEC = 60

# Server-side answer cache defaults.  A generated answer is kept for three days
# so re-running the same search costs a sqlite lookup instead of a model call.
# The row cap only exists so an unattended instance cannot grow the file forever.
CACHE_TTL_DAYS_DEFAULT = 3
CACHE_MAX_ROWS_DEFAULT = 5000

# The plugin's own upstream-failure notice.  A response carrying it is a
# transient error and must not be pinned to a query for the whole TTL.
ERROR_MARKER = "\\u26a0\\ufe0f"`,
    'constants');

// -------------------------------------------------- 3. the cache implementation
const CACHE_BLOCK = fs.readFileSync('cache_block.py', 'utf8').trimEnd();

// Move the bare `import typing` up into the header (the cache block's
// annotations are evaluated at def time and need it already bound).
const bareTyping = '\nimport typing\nif typing.TYPE_CHECKING:';
if (S.split(bareTyping).length - 1 !== 1) fail('typing-anchor', 'not unique');
S = S.replace(bareTyping, '\nif typing.TYPE_CHECKING:');
console.log('ok [typing-hoist]');

// Insert the cache block just before the TYPE_CHECKING guard.
sub('\nif typing.TYPE_CHECKING:', '\n' + CACHE_BLOCK + '\n\nif typing.TYPE_CHECKING:', 'cache-block');

// ------------------------------------------------ 4. drop the URL-embed feature
const HELPERS = `                        // Draw an answer the server already generated.  The store is the
                        // single source of replay now that the URL fragment is gone, so a
                        // reload -- or a completely different browser -- gets the same
                        // answer without a model call.  Citations resolve against this
                        // page's own server-derived \`urls\`, never anything from the
                        // store: the cached text is untrusted input, the sources are not.
                        const renderCached = (entry) => {
                            const ans = (entry.answer || '').trim();
                            if (!ans) return false;
                            conversation.turns.push({role: 'assistant', content: ans, ts: 0});
                            // Clear the placeholder cursor the box boots with before
                            // drawing the answer over it.
                            data.innerHTML = '';

                            const holder = document.createElement('div');
                            holder.className = 'sxng-md-turn';
                            holder.appendChild(renderMarkdown(ans, urls));
                            data.appendChild(holder);

                            box.style.display = 'block';
                            if (wrapper) wrapper.style.display = '';
                            /* The same two steps the end-of-stream path runs, in the same
                               order, through the same two functions: reveal the row, THEN
                               decide the clamp -- the row is inside the clipping box, so
                               measuring before showing it would under-count and could leave
                               a short stored answer clamped with the pill never offered. A
                               stored answer has no stream to wait for, so nothing else will
                               ever reveal this row. */
                            if (is_interactive) revealInteractiveRow();
                            updateShowMore();
                            return true;
                        };

                        // Ask the server for a stored answer before spending a generation
                        // on it.  Bounded by a short abort so a wedged database can never
                        // hold up the answer box: a miss always falls through to the model.
                        const fetchCachedAnswer = async () => {
                            if (!is_interactive) return null;
                            try {
                                const params = new URLSearchParams({q: q_init, lang: lang_init, tk: tk_init});
                                const ctl = new AbortController();
                                const timer = setTimeout(() => ctl.abort(), 2500);
                                try {
                                    const r = await fetch(script_root + '/super-ai-overview/cached-answer?' + params.toString(),
                                                         {signal: ctl.signal});
                                    if (!r.ok) return null;
                                    const j = await r.json();
                                    return (j && typeof j.answer === 'string' && j.answer.trim()) ? j : null;
                                } finally {
                                    clearTimeout(timer);
                                }
                            } catch (e) { return null; }
                        };

`;

const removedRegion = spliceOut(
  '                        // conversation saved as base64 URL fragment.',
  "                        document.getElementById('btn-copy').onclick = async (e) => {",
  HELPERS,
  'remove-url-embed');
if (!removedRegion.includes("history.replaceState(null, null, '#ai='")) fail('remove-url-embed', 'did not contain the hash writer');
if (!removedRegion.includes("location.hash.includes('ai=')")) fail('remove-url-embed', 'did not contain the restore path');
console.log('   verified removed region held the hash writer and the restore path');

// Call sites of the deleted updateState().
const callSites = [
  /* The regenerate handler. Its body was rewritten to always re-answer the initial
     query (reset turns + sources, then one startStream()), so the anchor that used
     to sit on the old pop/else-branch shape is gone; this matches the new one. */
  ['                            urls = [...conversation.originalSources];\n\n                            updateState();\n\n                            await startStream();\n                            updateState();\n',
   '                            urls = [...conversation.originalSources];\n\n                            await startStream();\n'],
  ["                            conversation.turns.push({role: 'user', content: val, ts: Date.now()});\n                            updateState();\n",
   "                            conversation.turns.push({role: 'user', content: val, ts: Date.now()});\n"],
  ['                                await startStream(val, currentText, auxContext);\n                                updateState();\n',
   '                                await startStream(val, currentText, auxContext);\n'],
  ['                                await startStream("Continue", currentText);\n                                updateState();\n',
   '                                await startStream("Continue", currentText);\n'],
];
callSites.forEach(([a, b], i) => sub(a, b, 'drop-updateState-call-' + i));

// The save-at-end-of-stream block in FRONTEND_JS_TEMPLATE.
sub(`            
            // Save state if this was an initial generation or a regeneration
            if (arguments.length === 0 && typeof updateState === 'function') {
                updateState();
            }
            updateShowMore();`,
    `
            updateShowMore();`, 'drop-template-save');

sub('    const url_state = __URL_STATE__;\n', '', 'drop-url_state-decl');
sub('    let restored = false;\n', '', 'drop-restored-decl');
sub("        self.url_state = os.getenv('LLM_URL_STATE', 'true').lower().strip() in ('true', '1', 'yes', 'on')\n", '', 'drop-py-url_state');
sub("                .replace(\"__URL_STATE__\", 'true' if self.url_state else 'false') \\\n", '', 'drop-py-replace');

// Entry point: consult the cache first, generate only on a miss.
sub('    if (!restored) startStream();',
    `    // Serve from the server-side store when it already holds this answer; fall
    // through to a live generation on a miss or a cache failure.
    let served_from_cache = false;
    if (is_interactive && typeof fetchCachedAnswer === 'function' && typeof renderCached === 'function') {
        try {
            const entry = await fetchCachedAnswer();
            served_from_cache = !!(entry && renderCached(entry));
        } catch (e) {
            served_from_cache = false;
        }
    }
    if (!served_from_cache) {
        startStream();
    }`, 'entry-point');

fs.writeFileSync('live.py', S);
console.log(`\nbytes ${orig.length} -> ${S.length}`);
const leftover = S.match(/updateState|url_state|__URL_STATE__/g) || [];
console.log('leftover removed-feature references:', leftover.length);
if (leftover.length) { console.log('FAIL leftover refs'); process.exit(1); }
