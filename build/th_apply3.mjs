/* LLM_THINKING_EFFORT: the single thinking knob, plus the vocabulary that
   implements it.

   Ownership matters here. This layer installs the effort tuple, the request-body
   builder, the parse, AND a call site that is valid on its own -- so the artifact
   after this layer is a complete, runnable program. Keep that property: if this
   layer ever writes a call site naming an attribute only a later layer defines,
   then any failure downstream leaves a plugin that raises NameError at request
   time rather than at build time. */
import fs from 'fs';
const T = 'live.py';
let S = fs.readFileSync(T, 'utf8');
function sub(a, b, label, expected = 1) {
    const c = S.split(a).length - 1;
    if (c !== expected) { console.log('FAIL [' + label + '] matched ' + c + 'x'); process.exit(1); }
    S = S.split(a).join(b); console.log('ok ' + label);
}

/* 1. Effort vocabulary and body builder, placed before `if typing.TYPE_CHECKING:`
      so they sit inside the region the host unit tests extract and can be
      exercised without booting SearXNG. */
const FN = fs.readFileSync('thparts/py_flag.txt', 'utf8').replace(/\n+$/, '\n\n');
sub(`if typing.TYPE_CHECKING:`, FN + `if typing.TYPE_CHECKING:`, 'helper/definition');

/* 2. Constructor flag, next to its siblings.

   One knob, not two. Replaces LLM_SHOW_REASONING, which conflated "ask the model
   to think" with "draw the thinking", and the short-lived LLM_SHOW_THINKING_CONTENT
   that only hid the text. effort=none now does the disabling and there is no
   second decision left to make. */
sub(`        self.collapsed = os.getenv('LLM_COLLAPSED', 'true').lower().strip() in ('true', '1', 'yes', 'on')`,
`        # How much the model may think, for visitors who have not chosen. A
        # string, not a bool: "unset" means do not touch the operator's
        # LLM_EXTRA_BODY at all, which is the safe default for a route with no
        # notion of effort; "none" is now the explicit way to forbid thinking.
        # Rejecting an unknown value loudly matters: a typo like "med" would
        # otherwise silently mean "no thinking" and read as the router ignoring
        # the setting. (Python comments here, not /* */ -- compiled by CPython.)
        _effort_raw = os.getenv('LLM_THINKING_EFFORT', THINKING_EFFORT_DEFAULT).strip().lower()
        if _effort_raw not in THINKING_EFFORTS:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_THINKING_EFFORT value {_effort_raw!r}. Enforcing default ({THINKING_EFFORT_DEFAULT}).")
            _effort_raw = THINKING_EFFORT_DEFAULT
        self.thinking_effort = _effort_raw
        self.collapsed = os.getenv('LLM_COLLAPSED', 'true').lower().strip() in ('true', '1', 'yes', 'on')`, 'flag/parse');

/* 4. Apply it at the single upstream body build site, using the deployment
      default. Layer 4 rewrites this to the per-request value; until then the
      process default is the right answer, not a placeholder. */
sub(`                    body.update(self.extra_body)`,
`                    body.update(reasoning_request_body(self.extra_body, self.thinking_effort))`, 'flag/apply');

fs.writeFileSync(T, S);

const bad = [];
for (const [n, want] of [['def reasoning_request_body(', 1], ['THINKING_EFFORTS = (', 1],
                          ['THINKING_EFFORT_DEFAULT = ', 1],
                          ['REASONING_SUPPRESSION_KEYS = ', 1],
                          ['REASONING_SUPPRESSION_NESTED = ', 1]]) {
    const got = S.split(n).length - 1;
    if (got !== want) bad.push(n + ' -> ' + got + 'x (want ' + want + ')');
}
if (!S.includes("os.getenv('LLM_THINKING_EFFORT', THINKING_EFFORT_DEFAULT)")) bad.push('effort parse missing');
if (!S.includes('self.thinking_effort = _effort_raw')) bad.push('effort attribute not stored');
if (!S.includes('body.update(reasoning_request_body(self.extra_body, self.thinking_effort))')) bad.push('call site not effort-driven');
if (S.includes('body.update(self.extra_body)')) bad.push('raw extra_body still sent');

/* Scope lint for the fragment this layer installs.

   A fragment is a unit of Python that gets pasted into a module nobody reads
   until production, so a call to a name that does not exist is a NameError on the
   answer path and nothing less. This exact bug happened: the helper was defined as
   _detached_body and called as detached(), py_compile was happy, and the suites
   did not reach that line. Compilers do not check names; do it here. */
{
    const frag = fs.readFileSync('thparts/py_flag.txt', 'utf8');
    const defined = new Set([...frag.matchAll(/^def\s+(\w+)\(/gm)].map((m) => m[1]));
    for (const m of frag.matchAll(/^([A-Z_]{4,})\s*=/gm)) defined.add(m[1]);
    /* Provided by the surrounding module or by builtins. Anything outside this
       list that the fragment calls without defining is a bug. */
    const ALLOWED = new Set(['dict', 'isinstance', 'str', 'bool', 'int', 'float', 'len', 'list',
                             'set', 'tuple', 'frozenset', 'sorted', 'enumerate', 'range', 'any',
                             'all', 'map', 'filter', 'print', 'repr', 'min', 'max', 'abs',
                             'logger', 'PLUGIN_NAME', 'os', 're', 'json', 'typing', 'time',
                             'hashlib', 'sqlite3', 'threading']);
    const free = new Set();
    for (const m of frag.matchAll(/(?<![.\w])([A-Za-z_]\w*)\s*\(/g)) {
        const name = m[1];
        if (defined.has(name) || ALLOWED.has(name)) continue;
        if (/^(if|for|while|with|return|elif|and|or|not|in|is|def|lambda|print)$/.test(name)) continue;
        free.add(name);
    }
    const stillMissing = [...free].filter((n) => !new RegExp(`\\b(def|class)\\s+${n}\\b`).test(S)
        && !new RegExp(`\\b${n}\\s*=`).test(S));
    if (stillMissing.length) bad.push('fragment calls undefined name(s): ' + stillMissing.join(', '));
}
/* Nothing on the removed-boolean path may survive this layer: a leftover
   reference would only fail when a request happens to hit it.

   Matched as CALLS and READS, not as substrings. Prose that names a retired
   variable is the documentation that explains why this code is shaped the way it
   is, and a check that punishes it trains everyone to delete the explanation. */
for (const [re, label] of [
    [/def\s+strip_reasoning_suppression\b/, 'dead helper still defined'],
    [/\bstrip_reasoning_suppression\s*\(/, 'dead helper still called'],
    [/os\.getenv\(\s*['"]LLM_SHOW_REASONING/, 'old display flag still read'],
    [/os\.getenv\(\s*['"]LLM_SHOW_THINKING_CONTENT/, 'removed display flag still read'],
    [/\bself\.show_reasoning\b/, 'old boolean attribute still used'],
    [/\bshow_reasoning\s*=/, 'old boolean still bound anywhere'],
]) {
    const at = [...S.matchAll(new RegExp(re.source, 'g'))]
        .map((m) => S.slice(0, m.index).split('\n').length);
    if (at.length) bad.push(`${label} at line(s) ${at.join(',')}`);
}
/* Must sit inside the host-test region: after the cache banner, before TYPE_CHECKING. */
const banner = S.indexOf('# Server-side answer cache');
const tc = S.indexOf('if typing.TYPE_CHECKING:');
const def = S.indexOf('def reasoning_request_body(');
if (!(banner > 0 && def > banner && def < tc)) bad.push('effort surface is outside the host-test region');
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
