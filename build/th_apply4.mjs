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

/* 3. Symmetric body build replaces the strip-only helper. */
sub(`                    body.update(strip_reasoning_suppression(self.extra_body, self.show_reasoning))`,
`                    body.update(reasoning_request_body(self.extra_body, show_reasoning))`, 'wire/body');

/* 4. The cache must never store the chain of thought. */
sub(CACHE_OLD, CACHE_NEW, 'wire/cache-strip');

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
                          ['request.cookies.get(THINKING_COOKIE)', 2]]) {
    const got = S.split(n).length - 1;
    if (got !== want) bad.push(n + ' -> ' + got + 'x (want ' + want + ')');
}
if (S.includes('strip_reasoning_suppression(self.extra_body')) bad.push('body build not migrated');
if (!/cache_answer\(strip_reasoning_spans\(/.test(S)) bad.push('cache does not strip reasoning');
if (/[^\s]\/\*[^\s]/.test(S.match(/^\s{20}.*$/gm).join('\n'))) bad.push('JS comment leaked into python body');
const banner = S.indexOf('# Server-side answer cache');
const tc = S.indexOf('if typing.TYPE_CHECKING:');
for (const f of ['def resolve_thinking(', 'def strip_reasoning_spans(', 'def reasoning_request_body(']) {
    const i = S.indexOf(f);
    if (!(i > banner && i < tc)) bad.push(f + ' outside the host-test region');
}
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
