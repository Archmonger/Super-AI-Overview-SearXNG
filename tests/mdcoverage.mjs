/* Markdown syntax coverage suite.

   Purpose: establish, and keep established, how the renderer handles each
   construct in the CommonMark + GFM standard. Every construct gets an explicit
   verdict so a future change cannot silently alter one.

   Verdicts are assigned by comparison against the `marked` reference parser
   run in the same test, then classified:

     MATCH     our output equals the reference after normalisation
     DELIBERATE  we differ on purpose (documented reason AND asserted below)
     GAP       we differ because support is absent -- reported, not hidden

   markdown-it is deliberately NOT consulted: the two parsers genuinely
   diverge on this corpus (e.g. '~~gone~~' -> '<del>gone</del>' in marked vs
   '<s>gone</s>' in markdown-it), so a "two reference parsers" claim would
   hide that divergence axis rather than adjudicate it. Every verdict here is
   a plugin-vs-marked comparison. */

/* Runs against the REAL shipped CITATION_HELPER_JS in jsdom: no splicing, no
   transcription, so this tests the code that deploys. */
import { JSDOM } from 'jsdom';
import { marked } from 'marked';
import { HELPER } from './parts.mjs';

const dom = new JSDOM('<!doctype html><body></body>');
const doc = dom.window.document;
const U = ['https://ex.com/a', 'https://ex.com/b', 'https://ex.com/c', 'https://ex.com/d', 'https://ex.com/e'];
/* Same shape as the server's _citation_sources: index i describes U[i]. */
const SRC = U.map((u, i) => ({
    u: u,
    t: i === 0 ? 'Paris - Wikipedia' : 'Page ' + (i + 1),
    s: i === 0 ? 'Paris is the capital and most populous city in France.' : 'Snippet for source ' + (i + 1) + '.',
    f: '/favicon_proxy?authority=ex.com&h=' + i,
}));

const api = new Function('document', 'window', 'sources',
    HELPER + '\nreturn { renderMarkdown, renderInline, citeBuild };')(doc, dom.window, SRC);
const { renderMarkdown, renderInline, citeBuild } = api;

const wrap = (frag) => { const b = doc.createElement('div'); b.appendChild(frag); return b.innerHTML; };
const one = (md) => wrap(renderMarkdown(md, U));

/* Badges carry their resolved sources on the node (see __sxng_cite); the menu
   is built on demand by the hover path. Reconstruct it here so citation
   assertions cover the links a reader actually reaches, not just the chip. */
const pills = (md) => { const d = doc.createElement('div'); d.appendChild(renderMarkdown(md, U)); return [...d.querySelectorAll('.sxng-cite')]; };
const pillHtml = (md, i = 0) => { const p = pills(md)[i]; if (!p) return ''; return wrap(citeBuild(p.__sxng_cite.picked, p.__sxng_cite.literal)); };

/* Normalise away presentation-only differences so structural agreement is what
   is compared: the plugin's own class names, our link attributes, and the
   spans the plugin wraps plain text in. */
const norm = (h) => h
  .replace(/ style="[^"]*"/g, '')
  .replace(/ class="[^"]*"/g, '')
  .replace(/ target="_blank"/g, '')
  .replace(/ rel="[^"']*"/g, '')
  .replace(/<span>([^<]*)<\/span>/g, '$1');

const refMarked = (s) => { try { return norm(marked.parseInline(s)); } catch (e) { return 'ORACLE_ERR'; } };

let pass = 0;
const fails = [];
const verdicts = [];
const show = (e) => (e === undefined || e === '' ? '' : ' :: ' + String(e).slice(0, 300));

/* record(construct, category, ok, detail) */
function check(construct, category, cond, detail) {
  if (cond) { pass++; verdicts.push({ construct, category, v: 'PASS' }); console.log('  PASS [' + category + '] ' + JSON.stringify(construct)); }
  else { fails.push({ construct, category, detail }); console.log('  FAIL [' + category + '] ' + JSON.stringify(construct) + show(detail)); }
}

/* Assert equality with the reference parser. Deliberate divergences are NOT
   excused in here: they are asserted against pinned expectations in the
   DELIBERATE DIVERGENCES block below. (An earlier 'deliberate' branch of this
   function passed unconditionally -- exactly the vacuity this suite exists to
   prevent -- and its only caller rendered through renderInline, which is
   structurally blind to block-level behaviour.)

   Compared inline-to-inline: renderInline against marked.parseInline. Feeding
   renderMarkdown instead would wrap the result in our block <p> and every
   inline construct would "differ" purely from the wrapper. */
function vsRef(construct, kind) {
  const got = norm(wrap(renderInline(construct, U)));
  const want = refMarked(construct);
  if (got === want) { pass++; verdicts.push({ construct, category: kind, v: 'MATCH' }); console.log('  PASS [' + kind + '] ' + JSON.stringify(construct) + ' == marked'); return; }
  fails.push({ construct, category: kind, detail: 'got ' + got.slice(0, 120) + ' | want ' + want.slice(0, 120) });
  console.log('  FAIL [' + kind + '] ' + JSON.stringify(construct) + '\n     got : ' + got.slice(0, 200) + '\n     want: ' + want.slice(0, 200));
}

/* ======================= BLOCK LEVEL ======================= */
console.log('\n=== ATX headings ===');
for (const [lvl, s] of [[1, '# One'], [2, '## Two'], [3, '### Three'], [4, '#### Four']]) {
  check(s, 'atx', one(s).includes('sxng-md-h-' + lvl), one(s).slice(0, 120));
}
check('h5 and h6 are out of the supported range and degrade to prose', 'atx-range',
  one('##### Five').includes('sxng-md-p') && !one('##### Five').includes('sxng-md-h'), one('##### Five'));
/* The closing-hash strip lives ONLY in the block heading renderer, so this
   verdict must render through the block path: renderInline returns the
   literal '## Closed ##' and matches marked whether or not the strip works
   (the old vsRef here was structurally blind to the feature it named).
   The heading-level class differs from <h2> by design -- asserted here. */
{
  const o = one('## Closed ##');
  check('ATX closing hashes are stripped at block level', 'atx-closing-strip',
    o.includes('sxng-md-h-2') && !o.includes('##') && o.includes('>Closed<'), o.slice(0, 160));
}
check('closing-hash strip keeps inner hashes', 'atx-closing',
  one('## C#').includes('C#') && one('## Keep#hash').includes('Keep#hash'), one('## C#'));
check('#Nospace is not a heading', 'atx-nospace', one('#Nospace').includes('sxng-md-p'), one('#Nospace'));

console.log('\n=== Thematic break ===');
for (const s of ['---', '***', '___', '- - -', '-----', '*** ***']) {
  check(s, 'hr', one(s).includes('sxng-md-hr'), one(s).slice(0, 80));
}

console.log('\n=== Fenced code ===');
for (const [s, lang] of [['```\nx\n```', null], ['```python\nx=1\n```', 'python'], ['~~~\nx\n~~~', null], ['~~~js\nx=1\n~~~', 'js']]) {
  const o = one(s);
  check(s, 'fence', o.includes('sxng-md-code-wrap') && o.includes('<pre'), o.slice(0, 80));
  if (lang) check('lang recorded for ' + JSON.stringify(s), 'fence-lang', o.includes('data-lang="' + lang + '"'), o.slice(0, 120));
}
const fenceLit = one('```\n[5] **x** | a | b | `y`\n```');
check('fence body is LITERAL (no inline rendering)', 'fence-literal',
  fenceLit.includes('[5] **x** | a | b | `y`'), fenceLit);
check('unclosed fence swallows the rest as content (GFM)', 'fence-unclosed',
  one('```\na\nb\nc').includes('a\nb\nc') && one('```\na\nb\nc').includes('sxng-md-code-wrap'), one('```\na\nb\nc').slice(0, 80));
check('4-backtick fence holds inner backticks', 'fence-nesting',
  one('````\n`` in\n````').includes('`` in'), one('````\n`` in\n````'));
check('empty fence yields an empty code block, not a crash', 'fence-empty',
  one('```\n```').includes('sxng-md-code-wrap'), one('```\n```').slice(0, 80));

console.log('\n=== Blockquote ===');
check('> merges consecutive lines', 'quote',
  (one('> a\n> b').match(/sxng-md-quote/g) || []).length === 1, one('> a\n> b'));
check('> renders inline content inside the quote', 'quote-inline',
  one('> a **b** `c`').includes('<strong>') && one('> a `c`').includes('<code class="sxng-md-code"'), one('> a **b** `c`'));
check('>nospace still quotes', 'quote-tight', one('>nospace').includes('sxng-md-quote'), one('>nospace'));

console.log('\n=== Lists ===');
check('- / * / + all produce <ul>', 'ul',
  one('- a\n- b').includes('<ul') && one('* a\n* b').includes('<ul') && one('+ a\n+ b').includes('<ul'), '');
check('1. and 1) both produce <ol>', 'ol',
  one('1. a').includes('<ol') && one('1) a').includes('<ol'), '');
check('list items render inline content', 'list-inline',
  one('- **a** `b` [1]').includes('<strong>') && one('- `b`').includes('<code class="sxng-md-code"'), one('- **a** `b` [1]'));
check('empty list item is tolerated', 'list-empty', one('- ').includes('<li'), one('- '));

console.log('\n=== Tables (GFM) ===');
check('basic table builds th/td', 'table',
  one('| a | b |\n|---|---|\n| 1 | 2 |').includes('<th') && one('| a | b |\n|---|---|\n| 1 | 2 |').includes('<td'), '');
const al = one('| l | c | r |\n|:--|:-:|--:|\n| 1 | 2 | 3 |');
check('per-column alignment classes', 'table-align',
  al.includes('al-left') && al.includes('al-center') && al.includes('al-right'), al.slice(0, 160));
check('escaped pipe stays in the cell', 'table-escape',
  one('| a \\| b | c |\n|---|---|\n| x | y |').includes('a | b'), '');
check('short rows padded to the header width', 'table-pad',
  (one('| a | b | c |\n|---|---|---|\n| 1 |').match(/<td/g) || []).length === 3, '');
check('delimiter column-count mismatch is NOT a table', 'table-strict',
  !one('| a | b |\n|---|---|---|\n| 1 | 2 |').includes('<table'), '');
{
  const cell = one('| **b** | `c` |\n|---|---|\n| 1 | 2 |');
  check('inline content renders inside cells', 'table-inline',
    cell.includes('<strong>') && cell.includes('<code class="sxng-md-code"'), cell.slice(0, 200));
}

/* ======================= INLINE LEVEL ======================= */
console.log('\n=== Inline emphasis ===');
vsRef('a **b** c *d* e', 'inline');
vsRef('**bold**', 'inline');
vsRef('__bold__', 'inline');
vsRef('*em*', 'inline');
vsRef('_em_', 'inline');
vsRef('***x***', 'inline');
vsRef('**a**b**', 'inline');
vsRef('**bold *and em***', 'inline');
vsRef('*em **and strong***', 'inline');
vsRef('**a `co*de` b**', 'inline');

console.log('\n=== Intraword underscores (identifier safety) ===');
/* These were actively corrupted before the flanking rules: LLM_CACHE_TTL_DAYS
   rendered as LLM<em>CACHE</em>TTL_DAYS. This is the single most important
   group in this file because the plugin's own answers are full of identifiers. */
for (const s of ['snake_case_word', 'LLM_CACHE_TTL_DAYS=x', 'self._sweep() runs',
                'COALESCE(NULLIF(accessed_at, 0), created_at)', 'SCREAMING_SNAKE and camelCase',
                'a_b_c', 'env LLM_URL_STATE was removed', 'check_same_thread=False']) {
  check(s, 'intraword', !norm(one(s)).includes('<em>'), norm(one(s)).slice(0, 160));
}
check('a _b_ c still emphasises (spaces present)', 'intraword-contrast',
  norm(one('a _b_ c')).includes('<em>b</em>'), norm(one('a _b_ c')));

console.log('\n=== Backslash escapes ===');
vsRef('a \\*lit\\* b', 'escape');
vsRef('\\_not em\\_', 'escape');
vsRef('\\# not a heading', 'escape');
vsRef('\\`not code\\`', 'escape');
check('escaped asterisk does not emphasise', 'escape-effect',
  !norm(one('\\*nope\\*')).includes('<em>'), norm(one('\\*nope\\*')));
check('escaped bracket is not a citation', 'escape-cite',
  !one('\\[1\\]').includes('<a href="https://ex.com/a"'), one('\\[1\\]'));

console.log('\n=== Code spans ===');
vsRef('`code`', 'code');
vsRef('``a ` b``', 'code');
vsRef('```a `` b```', 'code');
vsRef('`a **b** c`', 'code');
vsRef('`*lit*`', 'code');
check('code span is opaque to citations', 'code-opaque',
  one('`[1]`').includes('[1]') && !one('`[1]`').includes('<a href="https://ex.com/a"'), one('`[1]`'));
check('unterminated backtick degrades to text', 'code-unterminated',
  !one('odd ` count').includes('<code class="sxng-md-code"'), one('odd ` count'));

console.log('\n=== Strikethrough (GFM, newly supported) ===');
/* marked renders ~~x~~ as <del>; markdown-it would render <s>. We follow
   marked -- the suite's single reference parser -- and pin the choice here
   rather than lean on a two-parser claim that was never true. */
vsRef('~~gone~~', 'strike');
vsRef('a~~b~~c', 'strike');
vsRef('~~**bold**~~', 'strike');
vsRef('**~~s~~**', 'strike');
check('~~ produces <del>, never <em>/<strong>', 'strike-tag',
  norm(one('~~x~~')).includes('<del>') && !norm(one('~~x~~')).includes('<em>'), norm(one('~~x~~')));
check('single ~ stays literal', 'strike-single',
  !one('~one~').includes('<del>'), one('~one~'));
check('unclosed ~~ stays literal', 'strike-unclosed',
  !one('~~open').includes('<del>'), one('~~open'));

console.log('\n=== Links and autolinks ===');
vsRef('[label](https://example.com)', 'link');
vsRef('[q](https://e.com/a?b=1&c=2)', 'link');
vsRef('<https://ex.com>', 'autolink');
vsRef('<mailto:a@b.com>', 'autolink');
vsRef('a <b@ex.com> c', 'autolink');
check('links carry noopener/noreferrer + target=_blank', 'link-rel', (() => {
  const h = one('[x](https://ex.com)');
  return /rel="noopener noreferrer"/.test(h) && /target="_blank"/.test(h);
})(), one('[x](https://ex.com)'));

/* ---------- SECURITY: the inline layer is the XSS boundary ---------- */
console.log('\n=== SECURITY (inline layer is the XSS boundary: no CSP header on this app) ===');
const DANGER = /<(script|img|iframe|object|embed|svg|style|link|meta|form|input|body|html)\b/i;
/* Only look for handler ATTRIBUTES on real elements. Matching the raw string
   would flag "&lt;img src=x onerror=alert(1)&gt;" -- escaped literal text,
   which is the safe result we want -- as a failure. */
function handlerAttrs(html) {
  const d = doc.createElement('div');
  d.innerHTML = html;
  return [...d.querySelectorAll('*')]
    .flatMap(e => [...e.attributes])
    .filter(a => /^on[a-z]+$/i.test(a.name) || /^(javascript|data):/i.test(a.value))
    .map(a => e_tag(e) + '@' + a.name);
}
const e_tag = (e) => e.tagName.toLowerCase();
const HANDLER_COUNT = (html) => handlerAttrs(html).length;

for (const payload of [
  '<img src=x onerror=alert(1)>',
  '<script>alert(1)</script>',
  '<svg onload=alert(1)>',
  '<iframe src="javascript:alert(1)">',
  '<a href="javascript:alert(1)">x</a>',
  '<body onload=alert(1)>',
  '<form action=x><input name=q></form>',
  '<style>body{display:none}</style>',
  '<object data=x>',
  '<embed src=x>',
]) {
  const o = one(payload);
  check('no live element from: ' + payload, 'sec-inert', !DANGER.test(o), o.slice(0, 140));
  check('no handler attribute from: ' + payload, 'sec-handler', HANDLER_COUNT(o) === 0, o.slice(0, 140));
}
for (const bad of ['[x](javascript:alert(1))', '[x](data:text/html,<b>)', '[x](vbscript:x)',
                  '[x](file:///etc/passwd)', '<javascript:alert(1)>', '<x-iframe>']) {
  const o = one(bad);
  check('no href from non-allowlisted scheme: ' + bad, 'sec-scheme', !/href=/.test(o), o.slice(0, 160));
}
check('mailto: IS allowed through the scheme allow-list', 'sec-mailto',
  one('<mailto:a@b.com>').includes('href="mailto:a@b.com"'), one('<mailto:a@b.com>'));
/* The claim has to be precise. innerHTML does appear in the file, but only for
   the code-copy button swapping its own static icon constant -- never with
   model- or snippet-derived content. The property worth defending is that the
   markdown renderer builds nodes rather than parsing HTML strings. */
check('the markdown/inline renderer itself never uses innerHTML', 'sec-no-innerhtml', (() => {
  const start = HELPER.indexOf('function tokenizeInline');
  const end = HELPER.indexOf('function mdBlockEl');
  const rendererBody = HELPER.slice(start, end > start ? end : HELPER.length);
  return !/innerHTML/.test(rendererBody);
})(), 'innerHTML found inside the renderer body');
check('every innerHTML use is a static constant, never model content', 'sec-innerhtml-static', (() => {
  const uses = (HELPER.match( /.innerHTML\s*=[^\n]*/g) || []);
  // Allowed RHS: our own ICON constants or an empty-string clear.
  return uses.every(u => /innerHTML\s*=\s*(CODE_COPY_ICON|CODE_COPIED_ICON|'')/.test(u));
})(), (HELPER.match(/\.innerHTML\s*=[^\n]*/g) || []).join(' | '));
/* Every element the renderer may create is declared; assert nothing else appears
   for an adversarial input that tries to introduce one. */
check('adversarial markup yields only known tags', 'sec-closed-set', (() => {
  const d = doc.createElement('div');
  d.innerHTML = one('# H <bad onmouseover=1>\n\n- [x](javascript:1) <img src=q onerror=1>\n\n`<script>`');
  const allowed = new Set(['DIV', 'P', 'UL', 'OL', 'LI', 'STRONG', 'EM', 'DEL', 'CODE', 'A', 'HR', 'BLOCKQUOTE', 'PRE', 'TABLE', 'TBODY', 'TR', 'TH', 'TD', 'SPAN', 'BUTTON', 'SVG', 'PATH', 'BR']);
  const bad = [...d.querySelectorAll('*')].filter(e => !allowed.has(e.tagName)).map(e => e.tagName);
  return bad.length === 0 ? true : (console.log('     unexpected tags: ' + bad.join(',')), false);
})(), '');

console.log('\n=== CITATIONS (plugin-specific) ===');
check('[n] collapses to one badge labelled with the source domain', 'cite',
  one('c [1]').includes('class="sxng-cite sxng-cite-1"')
  && one('c [1]').includes('class="sxng-cite-label">ex.com<')
  && !one('c [1]').includes('[1]'), one('c [1]'));
check('the badge menu links to the n-th source', 'cite-menu',
  pillHtml('c [1]').includes('href="https://ex.com/a"'), pillHtml('c [1]'));
check('[1, 2] is one badge, +1, and two menu links', 'cite-multi',
  pills('c [1, 2]').length === 1
  && one('c [1, 2]').includes('+1')
  && pillHtml('c [1, 2]').includes('ex.com/a') && pillHtml('c [1, 2]').includes('ex.com/b'),
  one('c [1, 2]') + ' || ' + pillHtml('c [1, 2]'));
check('adjacent [1][2] collapse into a single badge', 'cite-adjacent',
  pills('c [1][2]').length === 1 && one('c [1][2]').includes('+1'), one('c [1][2]'));
check('[1] [2] separated by a space collapse into a single badge', 'cite-adjacent-space',
  pills('c [1] [2]').length === 1 && one('c [1] [2]').includes('+1'), one('c [1] [2]'));

/* Three digits. A follow-up turn re-numbers from urls.length, so the third turn
   cites [91] and the fourth [121]; cap the grammar at two and the tokenizer hands
   those markers to the plain-text branch, which is the raw "[121]" prose the pill
   exists to remove. Both grammars (the tokenizer's and CITE_MARKER_RX) must agree
   or the marker survives on one path and not the other, so the assertion is about
   the rendered result rather than either pattern. */
check('a three-digit marker becomes a pill, not raw text', 'cite-3digit',
  pills('c [121]').length === 1 && !one('c [121]').includes('[121]'), one('c [121]'));
check('three-digit markers merge on adjacency like any other', 'cite-3digit-adjacent',
  pills('c [121][122]').length === 1 && pills('c [121], [122]').length === 1,
  one('c [121][122]') + ' || ' + one('c [121], [122]'));
check('a four-digit group is a year or an octet and stays text', 'cite-4digit-literal',
  pills('c [2026]').length === 0 && one('c [2026]').includes('[2026]'), one('c [2026]'));

/* The comma merge -- the shape that actually shipped broken. "averages $21,549
   [5], [22]" is one claim with two references, and two chips rendered it as
   "(cargurus.com), (caranddriver.com)". Asserted here at three levels because
   the merge lives in two places that must agree (coalesceCites folds the
   tokens, citeGroups re-groups the combined text): a rule honoured in only one
   of them is a rule that does not exist, and a mutant removing either was
   caught by nothing until these existed. */
check('a comma between two markers merges into one badge', 'cite-comma',
  pills('c [1], [2]').length === 1 && one('c [1], [2]').includes('+1'), one('c [1], [2]'));
check('a comma with no space merges too', 'cite-comma-nospace',
  pills('c [1],[2]').length === 1 && one('c [1],[2]').includes('+1'), one('c [1],[2]'));
check('the merged comma leaves no stray punctuation in the prose', 'cite-comma-no-chrome',
  !/,/.test(one('c [1], [2]').replace(/class="[^"]*"/g, '').replace(/<[^>]*>/g, ' ')),
  one('c [1], [2]'));
check('the merged pair counts BOTH sources in the menu', 'cite-comma-menu',
  pillHtml('c [1], [2]').includes('ex.com/a') && pillHtml('c [1], [2]').includes('ex.com/b'),
  pillHtml('c [1], [2]'));
check('the merged pair hands both literal markers to the copy contract', 'cite-comma-copy',
  (pills('c [1], [2]')[0] || {}).__sxng_cite_text === '[1], [2]',
  JSON.stringify((pills('c [1], [2]')[0] || {}).__sxng_cite_text));
/* The guard rail: a comma that carries a second claim must NOT merge, or the
   badge would silently merge two unrelated citations into one. */
check('a comma followed by more prose does not merge', 'cite-comma-not-merge',
  pills('c [1], sells 5% [2]').length === 2, one('c [1], sells 5% [2]'));
check('a semicolon keeps two badges (independent clauses)', 'cite-semicolon',
  pills('c [1]; [2]').length === 2, one('c [1]; [2]'));
check('words between two markers keep two badges', 'cite-words-apart',
  pills('c [1] and then [2]').length === 2, one('c [1] and then [2]'));
/* Emphasis is chrome, not content, when the wrapper holds nothing but a badge.
   pairEmphasis has already run by the time the merge looks, so an invisible "**"
   is a node token and a literal "**" is still text -- the distinction the earlier
   version of this rule could not make, which is why it refused to merge here at
   all and left "…best practices **[1]** **[2]**" as two chips bolted onto one
   clause. Merging is safe exactly because the wrapper owns no visible character:
   .sxng-cite-btn sets its own font-weight, so nothing the reader sees is lost. */
check('emphasis wrappers around two markers merge into one badge', 'cite-emphasis-merge',
  pills('c **[1]** **[2]**').length === 1 && one('c **[1]** **[2]**').includes('+1'),
  one('c **[1]** **[2]**'));
/* The gap is rebuilt from the tokens being absorbed, so what pastes is what the
   model wrote -- space included, not the canonicalised "[1][2]". A copy contract
   that rewrites the source is a copy contract that lies. */
check('the merged emphasis pair hands both literal markers to the copy contract', 'cite-emphasis-copy',
  (pills('c **[1]** **[2]**')[0] || {}).__sxng_cite_text === '[1] [2]',
  JSON.stringify((pills('c **[1]** **[2]**')[0] || {}).__sxng_cite_text));
check('emphasis merge keeps both sources in the menu', 'cite-emphasis-menu',
  pillHtml('c **[1]** **[2]**').includes('ex.com/a') && pillHtml('c **[1]** **[2]**').includes('ex.com/b'),
  pillHtml('c **[1]** **[2]**'));
check('italic and strikethrough wrappers merge too', 'cite-emphasis-marks',
  pills('c *[1]* *[2]*').length === 1 && pills('c ~~[1]~~ ~~[2]~~').length === 1,
  one('c *[1]* *[2]*') + ' || ' + one('c ~~[1]~~ ~~[2]~~'));
/* The limit of the rule: a wrapper carrying prose is content, and content blocks
   a merge. Regress this and the badge starts deleting words the reader can see. */
check('emphasis holding prose keeps two badges', 'cite-emphasis-with-text',
  pills('c **[1] note** **[2]**').length === 2, one('c **[1] note** **[2]**'));
check('an unmatched ** is visible text and keeps two badges', 'cite-emphasis-unmatched',
  pills('c [1]** **[2]').length === 2 && one('c [1]** **[2]').includes('**'),
  one('c [1]** **[2]'));
check('a lone source shows no count', 'cite-single-nocount',
  !one('c [1]').includes('sxng-cite-more'), one('c [1]'));
check('the menu carries title and snippet', 'cite-menu-content',
  pillHtml('c [1]').includes('Paris - Wikipedia') && pillHtml('c [1]').includes('most populous city'),
  pillHtml('c [1]'));
check('[*] is dropped (general-knowledge marker)', 'cite-star',
  !one('c [*]').includes('[*]'), one('c [*]'));
check('[INFOBOX] is dropped', 'cite-infobox', !one('c [INFOBOX]').includes('INFOBOX'), one('c [INFOBOX]'));
/* An unresolvable marker no longer renders as literal "[99]" -- raw marker text
   was precisely the "broken RAG source bleeding through" the pill replaces. It
   becomes an unresolved placeholder: no numeric text in the answer, no link,
   because there is nowhere honest to send the reader. */
check('out-of-range citation renders as an unresolved pill, not literal text', 'cite-oob',
  !one('c [99]').includes('[99]')
  && !one('c [99]').includes('href="https://ex.com/z"')
  && one('c [99]').includes('sxng-cite-unresolved')
  && pills('c [99]').length === 1, one('c [99]'));
check('the unresolved pill names the real cause', 'cite-oob-why',
  pillHtml('c [99]').includes('Could not resolve source')
  && pillHtml('c [99]').includes('matches none of them'), pillHtml('c [99]'));
check('the unresolved pill is not a link', 'cite-oob-nolink',
  !/<a\b/.test(pillHtml('c [99]')), pillHtml('c [99]'));
/* The copy contract survives the pill: what the model wrote is what pastes. */
check('an unresolved pill still hands back the literal marker for copy', 'cite-oob-copy',
  (pills('c [99]')[0] || {}).__sxng_cite_text === '[99]',
  JSON.stringify((pills('c [99]')[0] || {}).__sxng_cite_text));
check('citation works INSIDE emphasis (was impossible before)', 'cite-nested',
  norm(one('**bold [1]**')).includes('<strong>') && pills('**bold [1]**').length === 1, norm(one('**bold [1]**')));
check('citation works inside a table cell', 'cite-table',
  pills('| a |\n|---|\n| x [1] |').length === 1
  && pillHtml('| a |\n|---|\n| x [1] |').includes('href="https://ex.com/a"'), one('| a |\n|---|\n| x [1] |'));

/* ---- Provenance markers must be inert, not emphasis fuel ----
   Found live, not by the unit matrix: the model emits "[*]" as its
   general-knowledge citation, and the "*" inside it was scanned as an emphasis
   delimiter. Two markers in one paragraph paired with each other and italicised
   everything between them:

     "first [*] middle [*] last" -> first [<em>] middle [</em>] last

   The old renderer had the same defect; fixing the identifier-underscore bug
   made delimiter pairing real, which is what surfaced it. The markers are now
   consumed as opaque tokens before any delimiter scan, so their "*" never
   enters the emphasis pool. */
/* The invariant is not "no emphasis may appear" -- explicit **bold** next to a
   marker is still bold. The invariant is that a marker contributes NOTHING:
   removing the markers from the source must render byte-identical output. That
   catches the real defect (a marker's "*" pairing with another marker's "*" and
   italicising the span between them) without forbidding legitimate emphasis. */
const PROV_DOCS = ['first [*] middle [*] last', 'a [*] b [*] c', 'x [INFOBOX] y [INFOBOX] z',
                  'a [*] **b** c [*] d', 'a [KNOWLEDGE GRAPH] b [*] c'];
const stripMarkers = (s) => s.replace(/\[(?:\*|INFOBOX|KNOWLEDGE GRAPH)\]/g, '');
for (const s of PROV_DOCS) {
  const withM = norm(one(s));
  const without = norm(one(stripMarkers(s)));
  check('marker contributes nothing to the render: ' + JSON.stringify(s).slice(0, 42), 'prov-inert',
    withM === without, '\n     with:    ' + withM.slice(0, 150) + '\n     without: ' + without.slice(0, 150));
  check('no stray emphasis brackets left by a marker: ' + JSON.stringify(s).slice(0, 42), 'prov-dropped',
    !withM.includes('INFOBOX') && !withM.includes('KNOWLEDGE GRAPH') && !/\[\*\]/.test(withM), withM.slice(0, 150));
}
check('[*] stays verbatim inside a code span', 'prov-code',
  one('see `[*]` here').includes('<code class="sxng-md-code">[*]</code>'), one('see `[*]` here'));
check('an escaped \\[*] renders literally (escape beats marker)', 'prov-escaped',
  one('x \\[*] y').includes('[*]'), one('x \\[*] y'));
check('citations still resolve around a provenance marker', 'prov-cite-coexist',
  pills('a [1] b [*] c').length === 1
  && pillHtml('a [1] b [*] c').includes('href="https://ex.com/a"')
  && !norm(one('a [1] b [*] c')).includes('<em>'),
  one('a [1] b [*] c'));

/* ================= SECURITY: found by review, locked down here =================
   All three were found by adversarial review of the new inline layer and are
   reproduced with numbers before the fix, so these assertions are receipts for
   real defects rather than theoretical ones. */
console.log('\n=== SEC: pairing cannot truncate or blow up ===');

/* DEFECT (measured before fix): the work budget was EMPHASIS_LIMIT=200,
   incremented only on a SUCCESSFUL pair. At 200 pairs the loop simply stopped,
   so a 260-pair answer rendered 200 <strong> and 120 literal "**" -- the
   attacker chose where the answer visually broke. The old regex renderer always
   rendered the whole input, so this was a regression. */
{
  const N = 260;
  const many = Array.from({ length: N }, (_, i) => `**b${i}**`).join(' ');
  const o = norm(one(many));
  const strongs = (o.match(/<strong>/g) || []).length;
  const literalStars = (o.match(/\*\*/g) || []).length;
  check(`all ${N} emphasis pairs render (no truncation)`, 'sec-truncate',
    strongs === N && literalStars === 0, `strong=${strongs} literal=**${literalStars}`);
}

/* DEFECT (measured before fix): that same guard never incremented for input with
   many closers and no openers, so the backward scan ran unbounded. Measured
   clean quadratic with attacker-sized input ("a* " repeated -- every "*"
   right-flanking, none left-flanking):
       2000 closers ->  23ms     8000 ->  183ms
       4000 closers ->  60ms    16000 ->  961ms */
{
  const s = 'a* '.repeat(8000);
  const t0 = Date.now();
  one(s);
  const dt = Date.now() - t0;
  check('closer-heavy input stays bounded (was 183ms at this size)', 'sec-quadratic',
    dt < 120, dt + 'ms');
  const s2 = 'a~~ '.repeat(4000);
  const t1 = Date.now();
  one(s2);
  const dt2 = Date.now() - t1;
  check('tilde closer-heavy input stays bounded', 'sec-quadratic', dt2 < 120, dt2 + 'ms');
}

/* DEFECT: pairEmphasis matched on "same character" without asking WHICH
   character, so a "~" run left over after strikethrough pairing went on to
   pair as EMPHASIS -- "~~~a~~~" rendered <em><del>a</del></em>. Neither
   reference parser ever produces <em> from tildes. Now matches markdown-it. */
/* Exercised through renderInline, not the block renderer: a line starting with
   "~~~" is a legitimate FENCE opener, so block-level tests of tilde pairing
   would measure the fence grammar instead of the inline grammar. */
for (const s of ['~~~a~~~', '~~a~~~', '~~~a~~', '~~~~a~~~', 'x ~~a~~ y']) {
  const o = norm(wrap(renderInline(s, U)));
  check('tilde never becomes <em>: ' + JSON.stringify(s), 'sec-tilde-em',
    o.includes('<del>') && !o.includes('<em>') && !o.includes('<strong>'), o.slice(0, 160));
}

/* No amount of anything turns attacker text into a live tag or a live href. */
const nasty = [
  '**' + '<script>alert(1)</script>'.repeat(300) + '**',
  ('~~a~~'.repeat(600)) + '[javascript:alert(1)]',
  ('*'.repeat(4000)) + '<img src=x onerror=alert(1)>',
  ('[_](javascript:alert(1))'.repeat(500)),
  ('a_'.repeat(3000)) + '<svg onload=alert(1)>',
].map(s => s.slice(0, 40000));
for (const s of nasty) {
  const o = one(s);
  check('adversarial dense input stays inert: ' + JSON.stringify(s).slice(0, 34) + '...', 'sec-dense',
    !DANGER.test(o) && HANDLER_COUNT(o) === 0 && !/href="(?!https?:|mailto:)/i.test(o),
    o.slice(0, 160));
}

console.log('\n=== DELIBERATE DIVERGENCES (asserted, documented) ===');
/* "Asserted, not excused": each claimed divergence below is a real assertion
   against the rendered output, so a regression in any of them turns the suite
   red. (This block used to be five unconditional pass++ statements that
   asserted nothing -- a regression in any claim could not fail the suite.) */
{
  /* Headings are <div class="sxng-md-h-N">, not <hN>: a results page must not
     repopulate the document outline or break anchor navigation. */
  const h = one('# H');
  check('DELIB: headings are div.sxng-md-h-N, not <hN> (no document-outline pollution)', 'delib-heading-tag',
    h.includes('sxng-md-h-1') && !/<h[1-6]\b/.test(h), h.slice(0, 160));
  /* [1]-style citations linkify; a reference parser has no such concept.
     Citations are this plugin's core feature. */
  check('DELIB: [1] citations linkify to a badge (no reference parser has this concept)', 'delib-cite-linkify',
    one('c [1]').includes('sxng-cite') && !one('c [1]').includes('[1]'), one('c [1]').slice(0, 160));
  /* Link labels are textContent, never inline-rendered: prevents <a> nested
     inside <a>, which is invalid markup. */
  const lbl = one('[a *b* c](https://ex.com)');
  check('DELIB: link labels are textContent, never inline-rendered (no nested <a>)', 'delib-link-label',
    lbl.includes('>a *b* c</a>') && !lbl.includes('<em>'), lbl.slice(0, 200));
  /* A pipe-less line is NOT absorbed into a table body: otherwise "Hope that
     helps." after a table would be swallowed into it. */
  const tbl = one('| a | b |\n|---|---|\n| 1 | 2 |\nHope that helps.');
  check('DELIB: a pipe-less line is not absorbed into a table body', 'delib-table-boundary',
    tbl.includes('Hope that helps.') && (tbl.match(/<td/g) || []).length === 2
    && tbl.indexOf('Hope that helps.') > tbl.indexOf('</table>'), tbl.slice(0, 240));
  /* A bare single-dash delimiter is rejected: in GFM this protects "- | -"
     from being read as a table delimiter row. */
  const dash = one('a | b\n- | -');
  check('DELIB: a bare single-dash delimiter is rejected ("- | -" is not a table row)', 'delib-single-dash',
    !dash.includes('<table'), dash.slice(0, 200));
}

console.log('\n=== KNOWN GAPS (unsupported syntax, reported) ===');
const GAPS = [
  ['Setext headings ("Title" + "=====")',
   'Needs lookahead the per-line streaming model cannot supply without holding every paragraph line one line behind. Prompt asks for "## headings".'],
  ['Nested blockquotes ("> a" / "> > b")',
   'The quote merge loop treats the inner ">" as content. Rendered as literal text -- inert, not wrong-shaped.'],
  ['Nested lists ("- a" / "  - b")',
   'Indented children become sibling items, not a nested <ul>.'],
  ['Loose lists ("- a" blank "- b") split into two <ul>s',
   'Reference wraps each item in <p>; we start a fresh list. Visually similar, not identical.'],
  ['4-space indented code blocks',
   'Folded into the surrounding paragraph instead of a <pre>. Deliberate: the plugin\'s own list/fence indentation uses 2 spaces and a 4-space rule would fight it.'],
  ['[ref]-style reference links',
   'Definitions are not collected, so [foo] stays literal.'],
  ['Reference-style / titled links ("[t](url \\"title\\")")',
   'Title attribute is not parsed; such a link falls back to literal text.'],
  ['Hard line break (two trailing spaces)',
   'Collapsed with the paragraph join, like a soft break.'],
];
GAPS.forEach(([g, why], i) => { console.log('  GAP [' + (i + 1) + '/' + GAPS.length + '] ' + g + '\n         ' + why); });

/* The gaps must be SAFE, not merely absent: each must render as inert text. */
for (const g of ['Title\n=====', '> outer\n> > inner', '- a\n  - b', '    indented code',
                '[foo]: https://e.com\n\nsee [foo]', '[t](https://e.com "ttl")', 'line  \next']) {
  const o = one(g);
  check('gap construct renders inert: ' + JSON.stringify(g).slice(0, 40), 'gap-inert',
    !DANGER.test(o) && HANDLER_COUNT(o) === 0, o.slice(0, 120));
}

console.log('\n' + (fails.length ? pass + ' passed, ' + fails.length + ' FAILED' : pass + ' passed, 0 failed'));
if (fails.length) { fails.forEach(f => console.log('  - [' + f.category + '] ' + f.construct + ' :: ' + String(f.detail).slice(0, 160))); process.exit(1); }
process.exit(0);
