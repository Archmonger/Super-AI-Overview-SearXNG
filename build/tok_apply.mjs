/* Rename LLM_MAX_TOKENS -> LLM_MAX_RESPONSE_TOKENS.

   The base name does not say what it caps, and reads as the model's context
   window. It is not: it is the ceiling on one generated response (it becomes the
   upstream max_tokens field), so a reader who assumed "context" would set it far
   too low and silently truncate answers. The longer name is the fix.

   No back-compat shim for the base name, and no warning if it is set: this
   plugin runs only on this host and its env file is the single source of truth,
   so the rename is complete in one step. A shim exists to protect operators who
   cannot edit their env file atomically, which is not a constraint here.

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

/* Same shape as the neighbouring numeric parses: one getenv with a default
   inside try/except, and the default named at module scope so the parse, the
   warning and the startup log cannot drift apart.

   Reasoning is billed out of this single budget -- nothing adds headroom back at
   the request site -- which is the whole reason the default is generous. */
const NEW = [
    '# LLM_MAX_RESPONSE_TOKENS caps one generated response -- it becomes',
    '# the upstream max_tokens field -- and is NOT the model context window.',
    '# It is the only token valve there is: reasoning is billed out of this same',
    '# budget, so turning thinking on shrinks the answer. That is why the default',
    '# is high and why there is no second knob adding headroom back -- one number',
    '# to reason about, measured effect documented above the reasoning helpers.',
    'try:',
    "    self.max_tokens = max(1, int(os.getenv('LLM_MAX_RESPONSE_TOKENS', MAX_RESPONSE_TOKENS_DEFAULT)))",
    'except ValueError:',
    '    logger.warning(f"{PLUGIN_NAME}: Invalid LLM_MAX_RESPONSE_TOKENS value. Enforcing default ({MAX_RESPONSE_TOKENS_DEFAULT}).")',
    '    self.max_tokens = MAX_RESPONSE_TOKENS_DEFAULT',
].map((l) => (l ? '        ' + l : l));

lines.splice(start, end - start + 1, ...NEW);
S = lines.join('\n');
console.log('ok env/rename (replaced lines ' + (start + 1) + '-' + (end + 1) + ')');

/* The startup summary names the flag the operator should recognise.

   The thinking effort rides along here because this layer owns the log line:
   th_apply3/4 run earlier and would break the anchor below if they rewrote it
   first. self.thinking_effort is guaranteed by th_apply3, which runs before this
   one, and the post-check asserts it rather than trusting the order. */
sub('f"max_tokens={self.max_tokens}"',
    'f"max_response_tokens={self.max_tokens} thinking_effort={self.thinking_effort}"', 'log/rename-field');

fs.writeFileSync(T, S);

/* ---- post-checks ---- */
const bad = [];
/* Nothing may still read the old name. LLM_MAX_TOKENS is not a substring of
   LLM_MAX_RESPONSE_TOKENS, so a plain count is a trustworthy check. */
const stale = [...S.matchAll(/LLM_MAX_TOKENS/g)]
    .map((m) => S.slice(0, m.index).split('\n').length);
if (stale.length) bad.push('old name survives at line(s) ' + stale.join(','));
if (!S.includes("os.getenv('LLM_MAX_RESPONSE_TOKENS', MAX_RESPONSE_TOKENS_DEFAULT)")) bad.push('new name not read with the named default');
if (/Invalid LLM_MAX_TOKENS value/.test(S)) bad.push('warning still names the old flag');
if (!/max_response_tokens=/.test(S)) bad.push('startup log not updated');
/* Cross-layer assertion: the log line interpolates this, and a missing attribute
   would only fail when the plugin is imported in production. */
if (!/self\.thinking_effort = _effort_raw/.test(S)) bad.push('startup log names an attribute th_apply3 does not define');
if (!/self\.max_tokens = max\(1, int\(os\.getenv\('LLM_MAX_RESPONSE_TOKENS', MAX_RESPONSE_TOKENS_DEFAULT\)\)\)/.test(S)) bad.push('parse shape wrong');
/* The default lives at module scope in base.py; if it were inlined here the two
   could drift, which is exactly the bug the named constant exists to prevent.
   The expected value is spelled out again on purpose: this is the tripwire that
   fires if someone edits the constant without telling the tests and the docs. */
if (!/^MAX_RESPONSE_TOKENS_DEFAULT = 8192$/m.test(S)) bad.push('8192 default constant missing from module scope');
if (/,\s*500\)\)/.test(S) && /LLM_MAX_RESPONSE_TOKENS', 500/.test(S)) bad.push('stale inline 500 default in the parse');
if (/raw_max_response_tokens|is deprecated/.test(S)) bad.push('shim leftovers present');
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
