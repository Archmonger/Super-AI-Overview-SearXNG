/* Per-user thinking toggle: cookie-backed default from env, rendered into
   SearXNG's own /preferences page, plus the cache-strip fix it makes safe. */
import fs from 'fs';
const T = 'live.py';
const F = (n) => fs.readFileSync('thparts/' + n, 'utf8').replace(/\s+$/, '\n');
let S = fs.readFileSync(T, 'utf8');
function sub(a, b, label, expected = 1) {
    const c = S.split(a).length - 1;
    if (c !== expected) { console.log('FAIL [' + label + '] matched ' + c + 'x, expected ' + expected); process.exit(1); }
    S = S.split(a).join(b); console.log('ok ' + label);
}

const CACHE_OLD = "                    cache_answer(''.join(collected), stream_status.get('finish_reason'))";
const CACHE_NEW = [
    '                    # The generators wrap upstream reasoning in markers and yield it',
    '                    # through this same collector, so without the strip the whole chain',
    '                    # of thought is stored and replayed as the answer on a cache hit.',
    '                    # No-op when no markers are present, which is the common case.',
    "                    cache_answer(strip_reasoning_spans(''.join(collected)),",
    '                                 stream_status.get(\'finish_reason\'))',
].join('\n');

/* 1. Pure helpers: module level, inside the region the host unit test extracts. */
sub(`if typing.TYPE_CHECKING:`, F('py_think.txt') + `if typing.TYPE_CHECKING:`, 'helpers/module-level');

/* 2. The toggle must decide per REQUEST, not per process. */
sub(`            stream_status = {'finish_reason': None}
            
            if not self.api_key:`,
`            stream_status = {'finish_reason': None}

            # Per-visitor reasoning preference. Read once here and closed over by
            # both the request-body build below and the cache wrapper, so a single
            # stream cannot disagree with itself about whether it was thinking.
            # A plain local: nothing rebinds it, so closure reads are safe (unlike
            # stream_status, which the generators must mutate).
            show_reasoning = resolve_thinking(
                request.cookies.get(THINKING_COOKIE), self.show_reasoning)

            if not self.api_key:`, 'wire/per-request-flag');

/* 3. Symmetric body build replaces the strip-only helper -- and then retires it.
       Once the call site moves, strip_reasoning_suppression() has no callers
       left, and leaving it in place is worse than harmless: flagtest.py was
       exercising it, so 22 green assertions certified a function nothing runs
       while the live path went untested. The text to delete is taken from the
       same fragment layer 3 installed it from, never hand-transcribed. */
sub(`                    body.update(strip_reasoning_suppression(self.extra_body, self.show_reasoning))`,
`                    body.update(reasoning_request_body(self.extra_body, show_reasoning))`, 'wire/body');

{
    const flag = fs.readFileSync('thparts/py_flag.txt', 'utf8');
    const at = flag.indexOf('def strip_reasoning_suppression(');
    if (at < 0) { console.log('FAIL [retire-helper] no helper in py_flag.txt'); process.exit(1); }
    const dead = flag.slice(at).replace(/\s+$/, '\n\n');
    if (S.split(dead).length - 1 !== 1) {
        console.log('FAIL [retire-helper] dead helper did not match exactly once');
        process.exit(1);
    }
    S = S.split(dead).join('');
    console.log('ok retire-helper');
}

/* 4. The cache must never store the chain of thought. */
sub(CACHE_OLD, CACHE_NEW, 'wire/cache-strip');

/* 4b. The toggle has to reach the cache on both sides.
       The read route decided the answer's shape without consulting the visitor's
       preference, so the first person to ask a question fixed its shape for
       everyone: a row generated with thinking off came back for a visitor who
       had turned it on, and a missing thought panel reads as a dead checkbox.
       get() and put() now refuse thinking requests outright -- the store is a
       plain-text cache and renderCached() draws markdown, which knows nothing
       about the markers. */
sub(`            entry = self.cache.get(q, lang)`,
`            # Same cookie, same default, same function as the stream path: two
            # readings of the preference that could disagree is how this bug hid.
            entry = self.cache.get(q, lang, resolve_thinking(
                request.cookies.get(THINKING_COOKIE), self.show_reasoning))`, 'wire/cache-read');

sub(`                    self.cache.put(cached_query, cached_lang, text, finish_reason)`,
`                    self.cache.put(cached_query, cached_lang, text, finish_reason,
                                   show_reasoning)`, 'wire/cache-write');

/* 5. Preferences-page injector: method + registration inside init(). */
sub(`    def init(self, app):
        if not self.provider:
            return`,
F('py_row.txt').replace(/\n+$/, '\n') + `    def init(self, app):
        if not self.provider:
            return

        # SearXNG has no plugin API for custom preference controls, so the
        # thinking toggle is injected into the rendered /preferences page.
        app.after_request(self._inject_thinking_preference)`, 'wire/pref-injector');

fs.writeFileSync(T, S);

const bad = [];
for (const [n, want] of [['def resolve_thinking(', 1], ['def strip_reasoning_spans(', 1],
                          ['def reasoning_request_body(', 1], ['THINKING_COOKIE = ', 1],
                          ['def _inject_thinking_preference(self, response):', 1],
                          ['app.after_request(self._inject_thinking_preference)', 1],
                          // stream path + the preferences row + the cache read route.
                          ['request.cookies.get(THINKING_COOKIE)', 3],
                          // One marker vocabulary: the generator builds its literals
                          // from the scrubber's names, so the two cannot drift again.
                          ['yield REASONING_OPEN_TOKEN + "\\n"', 1],
                          ['yield "\\n" + REASONING_CLOSE_TOKEN + "\\n\\n"', 3],
                          ['def reasoning_is_storable(', 1]]) {
    const got = S.split(n).length - 1;
    if (got !== want) bad.push(n + ' -> ' + got + 'x (want ' + want + ')');
}
if (S.includes('strip_reasoning_suppression(self.extra_body')) bad.push('body build not migrated');
if (S.includes('def strip_reasoning_suppression(')) bad.push('dead helper still shipped');
if (!/cache_answer\(strip_reasoning_spans\(/.test(S)) bad.push('cache does not strip reasoning');
/* The client indexes the same pair the emitter yields. Built here by
   concatenation so the literal stays out of this file's own text. */
const TH_O = "<" + "think" + ">", TH_C = "<" + "/think" + ">";
if (!S.includes("indexOf('" + TH_O + "')") || !S.includes("indexOf('" + TH_C + "')"))
    bad.push('client scanner markers disagree with the emitter');
/* The client's scanner consumes a marker by slicing past it at a hardcoded
   offset. The offsets are correct only while they equal the marker lengths, so
   tie them to the same names the server emits: change the vocabulary and the
   build fails here instead of the browser silently keeping part of a marker in
   the answer text. */
if (!S.includes('substring(openIdx + ' + TH_O.length + ')'))
    bad.push('client open-marker offset is not ' + TH_O.length);
if (!S.includes('substring(closeIdx + ' + TH_C.length + ')'))
    bad.push('client close-marker offset is not ' + TH_C.length);
if (!/self\.cache\.get\(q, lang, resolve_thinking\(/.test(S)) bad.push('cache read ignores the toggle');
if (!/self\.cache\.put\(cached_query, cached_lang, text, finish_reason,\s*\n\s*show_reasoning\)/.test(S)) bad.push('cache write ignores the toggle');
if (/[^\s]\/\*[^\s]/.test(S.match(/^\s{20}.*$/gm).join('\n'))) bad.push('JS comment leaked into python body');
const banner = S.indexOf('# Server-side answer cache');
const tc = S.indexOf('if typing.TYPE_CHECKING:');
for (const f of ['def resolve_thinking(', 'def strip_reasoning_spans(', 'def reasoning_request_body(',
                 // cache_block.put() calls it, and the host cache tests exec this
                 // region into a bare namespace, so it has to live inside it.
                 'def reasoning_is_storable(']) {
    const i = S.indexOf(f);
    if (!(i > banner && i < tc)) bad.push(f + ' outside the host-test region');
}
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
