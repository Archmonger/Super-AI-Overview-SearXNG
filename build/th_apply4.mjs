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

/* 2. The control must decide per REQUEST, not per process. */
sub(`            stream_status = {'finish_reason': None}
            
            if not self.api_key:`,
`            stream_status = {'finish_reason': None}

            # Per-visitor thinking preference, resolved once. Two locals because
            # two things are decided apart: what to ask the upstream for
            # (thinking_effort) and whether this answer may take part in the
            # shared cache (thinking_expected).
            #
            # Both read the same cookie with the same function as the cache route
            # below -- two readings of the preference that could disagree is
            # exactly how the original toggle bug hid. Plain locals: nothing
            # rebinds them, so closure reads are safe (unlike stream_status, which
            # the generators must mutate).
            thinking_effort = resolve_thinking_effort(
                request.cookies.get(THINKING_COOKIE), self.thinking_effort)
            thinking_expected = reasoning_expected(thinking_effort)

            if not self.api_key:`, 'wire/per-request-flag');

/* 3. Point the one upstream body build at the REQUEST rather than the process.
       Layer 3 already made this call site valid using the deployment default;
       here it becomes per-visitor. The distinction is load-bearing: a plugin
       instance is shared by every request, so reading self.thinking_effort from
       inside the route would make one visitor's dropdown choice leak into the
       next visitor's request. */
sub(`                    body.update(reasoning_request_body(self.extra_body, self.thinking_effort))`,
`                    body.update(reasoning_request_body(self.extra_body, thinking_effort))`, 'wire/body');

/* 4. The cache must never store the chain of thought. */
sub(CACHE_OLD, CACHE_NEW, 'wire/cache-strip');

/* 4b. The preference has to reach the cache on both sides.
       The read route decided the answer's shape without consulting the visitor's
       preference, so the first person to ask a question fixed its shape for
       everyone: a row generated with no thinking came back for a visitor who had
       asked for it, and a missing thought panel reads as a dead control.
       get() and put() now refuse an explicit-thinking request outright -- the
       store is a plain-text cache and renderCached() draws markdown, which knows
       nothing about the markers. "unset" stays cacheable: see reasoning_expected. */
sub(`            entry = self.cache.get(q, lang)`,
`            # Same cookie, same default, same function as the stream path: two
            # readings of the preference that could disagree is how this bug hid.
            entry = self.cache.get(q, lang, reasoning_expected(
                resolve_thinking_effort(
                    request.cookies.get(THINKING_COOKIE), self.thinking_effort)))`, 'wire/cache-read');

sub(`                    self.cache.put(cached_query, cached_lang, text, finish_reason)`,
`                    self.cache.put(cached_query, cached_lang, text, finish_reason,
                                   thinking_expected)`, 'wire/cache-write');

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
for (const [n, want] of [['def resolve_thinking_effort(', 1], ['def strip_reasoning_spans(', 1],
                          ['def reasoning_request_body(', 1], ['def reasoning_expected(', 1],
                          ['THINKING_COOKIE = ', 1],
                          ['THINKING_EFFORTS = (', 1], ['THINKING_EFFORT_DEFAULT = ', 1],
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
/* The effort model replaced a boolean; a leftover CALL means a call site was
   missed, and Python would raise at request time rather than at import -- exactly
   the class of failure a build-time check exists for.

   Matched as calls/reads, never as substrings: the fragments deliberately name the
   retired variables in prose to explain why the code is shaped this way, and a
   check that punishes documentation gets the documentation deleted. */
for (const [re, label] of [
    [/\bresolve_thinking\s*\(/, 'the boolean resolver is still called'],
    [/\breasoning_is_displayed\s*\(/, 'the removed display predicate is still called'],
    [/\bshow_reasoning\b/, 'the old boolean is still referenced'],
    [/os\.getenv\(\s*['"]LLM_SHOW_REASONING/, 'the old display flag is still read'],
    [/os\.getenv\(\s*['"]LLM_SHOW_THINKING_CONTENT/, 'the removed display flag is still read'],
]) {
    const at = [...S.matchAll(new RegExp(re.source, 'g'))]
        .map((m) => S.slice(0, m.index).split('\n').length);
    if (at.length) bad.push(`${label} at line(s) ${at.join(',')}`);
}
/* The preference must reach both cache doors, and the body build must be told the
   effort rather than a boolean. */
if (!/self\.cache\.get\(q, lang, reasoning_expected\(/.test(S)) bad.push('cache read ignores the effort');
if (!/self\.cache\.put\(cached_query, cached_lang, text, finish_reason,\s*\n\s*thinking_expected\)/.test(S)) bad.push('cache write ignores the effort');
if (!/reasoning_request_body\(self\.extra_body, thinking_effort\)/.test(S)) bad.push('body build not effort-driven');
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
if (/[^\s]\/\*[^\s]/.test(S.match(/^\s{20}.*$/gm).join('\n'))) bad.push('JS comment leaked into python body');
const banner = S.indexOf('# Server-side answer cache');
const tc = S.indexOf('if typing.TYPE_CHECKING:');
/* Every helper here must land inside the region the host tests exec into a bare
   namespace: cache_block.put() calls reasoning_is_storable(), and the effort
   functions are exercised without booting SearXNG. */
for (const f of ['def resolve_thinking_effort(', 'def reasoning_expected(',
                 'def strip_reasoning_spans(', 'def reasoning_is_storable(',
                 'def reasoning_request_body(',
                 'THINKING_EFFORTS = (', 'REASONING_SUPPRESSION_KEYS = ']) {
    const i = S.indexOf(f);
    if (!(i > banner && i < tc)) bad.push(f + ' outside the host-test region');
}
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
