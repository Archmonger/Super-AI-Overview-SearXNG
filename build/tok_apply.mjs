/* Rename LLM_MAX_TOKENS -> LLM_MAX_RESPONSE_TOKENS.

   The old name did not say what it capped, and it read as the model's context
   window. It is not: it is the ceiling on one generated response (it becomes
   the upstream max_tokens field), and it is summed with
   LLM_REASONING_MAX_TOKENS at the request site, so a reader who assumed
   "context" would set it far too low and silently truncate answers.

   No back-compat shim for the old name: this plugin runs only on this host and
   its env file is the single source of truth, so the rename is complete in one
   step. (An earlier version honoured the old name with a deprecation warning;
   that guard exists to protect operators who cannot edit their env file
   atomically, which is not a constraint here.)

   The block is located from the file rather than matched as a literal, so a
   shift in surrounding line numbers cannot make the edit silently no-op. */
import fs from 'fs';
const T = 'live.py';
let S = fs.readFileSync(T, 'utf8');
function sub(a, b, label, expected = 1) {
    const c = S.split(a).length - 1;
    if (c !== expected) { console.log('FAIL [' + label + '] matched ' + c + 'x, expected ' + expected); process.exit(1); }
    S = S.split(a).join(b); console.log('ok ' + label);
}

const ANCHOR = "self.max_tokens = max(1, int(os.getenv('LLM_MAX_TOKENS', 500)))";
const lines = S.split('\n');
const at = lines.findIndex((l) => l.includes(ANCHOR));
if (at < 0) { console.log('FAIL: anchor line not found'); process.exit(1); }
if (!/^\s*try:\s*$/.test(lines[at - 1])) { console.log('FAIL: expected try: above, got ' + JSON.stringify(lines[at - 1])); process.exit(1); }
if (!/^\s*except ValueError:/.test(lines[at + 1])) { console.log('FAIL: expected except below, got ' + JSON.stringify(lines[at + 1])); process.exit(1); }
const start = at - 1;
const end = at + 3;
if (!lines[end].includes('self.max_tokens = 500')) { console.log('FAIL: except body not here: ' + JSON.stringify(lines[end])); process.exit(1); }

/* Same shape as the LLM_REASONING_MAX_TOKENS parse directly below: one getenv
   with a default inside try/except. Mirroring the neighbour is what keeps the
   two budget flags obviously alike to whoever reads this next. */
const NEW = [
    '# LLM_MAX_RESPONSE_TOKENS caps one generated response -- it becomes',
    '# the upstream max_tokens field -- and is NOT the model context window.',
    '# Reasoning is billed out of the same budget and is added back',
    '# separately at the request site; see the note above the reasoning',
    '# helpers for the measured effect of getting that wrong.',
    "try:",
    "    self.max_tokens = max(1, int(os.getenv('LLM_MAX_RESPONSE_TOKENS', 500)))",
    'except ValueError:',
    '    logger.warning(f"{PLUGIN_NAME}: Invalid LLM_MAX_RESPONSE_TOKENS value. Enforcing default (500).")',
    '    self.max_tokens = 500',
].map((l) => (l ? '        ' + l : l));

lines.splice(start, end - start + 1, ...NEW);
S = lines.join('\n');
console.log('ok env/rename (replaced lines ' + (start + 1) + '-' + (end + 1) + ')');

/* The startup summary names the flag the operator should recognise. */
sub('f"max_tokens={self.max_tokens}"',
    'f"max_response_tokens={self.max_tokens}"', 'log/rename-field');

fs.writeFileSync(T, S);

/* ---- post-checks ---- */
const bad = [];
/* Nothing may still read the old name. LLM_MAX_TOKENS is not a substring of
   LLM_MAX_RESPONSE_TOKENS, so a plain count is a trustworthy check. */
const stale = [...S.matchAll(/LLM_MAX_TOKENS/g)]
    .map((m) => S.slice(0, m.index).split('\n').length);
if (stale.length) bad.push('old name survives at line(s) ' + stale.join(','));
if (!S.includes("os.getenv('LLM_MAX_RESPONSE_TOKENS', 500)")) bad.push('new name not read with the default');
if (/Invalid LLM_MAX_TOKENS value/.test(S)) bad.push('warning still names the old flag');
if (!/max_response_tokens=/.test(S)) bad.push('startup log not updated');
if (!/self\.max_tokens = max\(1, int\(os\.getenv\('LLM_MAX_RESPONSE_TOKENS', 500\)\)\)/.test(S)) bad.push('parse shape wrong');
if (/raw_max_response_tokens|is deprecated/.test(S)) bad.push('shim leftovers present');
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
