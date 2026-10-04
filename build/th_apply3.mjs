/* LLM_SHOW_REASONING: opt-in so the reasoning region is reachable in prod. */
import fs from 'fs';
const T = 'live.py';
let S = fs.readFileSync(T, 'utf8');
function sub(a, b, label, expected = 1) {
    const c = S.split(a).length - 1;
    if (c !== expected) { console.log('FAIL [' + label + '] matched ' + c + 'x'); process.exit(1); }
    S = S.split(a).join(b); console.log('ok ' + label);
}

/* 1. Module-level helper, placed before `if typing.TYPE_CHECKING:` so it sits
      inside the region the host unit test extracts and can be exercised there. */
const FN = fs.readFileSync('thparts/py_flag.txt', 'utf8').replace(/\n+$/, '\n\n');
sub(`if typing.TYPE_CHECKING:`, FN + `if typing.TYPE_CHECKING:`, 'helper/definition');

/* 2. Constructor flag, next to its siblings. */
sub(`        self.collapsed = os.getenv('LLM_COLLAPSED', 'true').lower().strip() in ('true', '1', 'yes', 'on')`,
`        # Off by default, and deliberately NOT derived from extra_body: an operator
        # may leave the suppression keys out for other reasons, so the flag has to
        # say what this deployment wants rather than guess at it. (Python comments
        # here, not /* */ -- this file is compiled by CPython.)
        self.show_reasoning = os.getenv('LLM_SHOW_REASONING', 'false').lower().strip() in ('true', '1', 'yes', 'on')
        self.collapsed = os.getenv('LLM_COLLAPSED', 'true').lower().strip() in ('true', '1', 'yes', 'on')`, 'flag/parse');

/* 3. Apply it at the single upstream body build site. */
sub(`                    body.update(self.extra_body)`,
`                    body.update(strip_reasoning_suppression(self.extra_body, self.show_reasoning))`, 'flag/apply');

fs.writeFileSync(T, S);

const bad = [];
if ((S.match(/def strip_reasoning_suppression\(/g) || []).length !== 1) bad.push('helper definition count');
if (!S.includes("os.getenv('LLM_SHOW_REASONING', 'false')")) bad.push('flag parse missing');
if (S.includes('body.update(self.extra_body)')) bad.push('call site not migrated');
if (!/def strip_reasoning_suppression[\s\S]*?if not show_reasoning or not isinstance/.test(S)) bad.push('guard missing');
/* It must sit inside the host-test region: after the cache banner, before TYPE_CHECKING. */
const banner = S.indexOf('# Server-side answer cache');
const tc = S.indexOf('if typing.TYPE_CHECKING:');
const def = S.indexOf('def strip_reasoning_suppression(');
if (!(banner > 0 && def > banner && def < tc)) bad.push('helper is outside the host-test region');
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
