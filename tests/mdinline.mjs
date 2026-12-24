/* Inline fidelity: the plugin's renderInline vs the `marked` reference parser.

   Runs the REAL CITATION_HELPER_JS as shipped (no splicing) in jsdom and
   diffs each construct against marked.parseInline, with both outputs normalised
   to the same shape so only structural differences show.

   Four citation cases are marked EXPECTED: marked has no citation concept, so
   its output for "[1]" is meaningless here -- the plugin's linkified citation
   is the intended behaviour, not a divergence. The no-nested-anchor link-label
   case is also deliberate (see mdLinkEl). Every annotated case also PINS the
   plugin's exact output, so a citation regression -- even the exact one its
   note names -- fails the suite instead of passing on the note alone. */
import { JSDOM } from 'jsdom';
import { marked } from 'marked';
import { HELPER } from './parts.mjs';

const dom = new JSDOM('<!doctype html><body></body>');
const { renderInline, renderMarkdown } =
  new Function('document', 'window', HELPER + '\nreturn { renderInline, renderMarkdown };')(dom.window.document, dom.window);

const U = ['https://ex.com/a', 'https://ex.com/b', 'https://ex.com/c'];
const wrap = (frag) => { const b = dom.window.document.createElement('div'); b.appendChild(frag); return b.innerHTML; };
const norm = (h) => h
  .replace(/ style="[^"]*"/g, '')
  .replace(/ class="sxng-chunk"/g, '')
  .replace(/ class="sxng-md-a"/g, '')
  .replace(/ class="sxng-md-code"/g, '')
  .replace(/ target="_blank"/g, '')
  .replace(/ rel="[^"']*"/g, '')
  .replace(/<span>([^<]*)<\/span>/g, '$1');

const render = (md) => norm(wrap(renderInline(md, U)));
const oracle = (s) => { try { return norm(marked.parseInline(s)); } catch (e) { return 'ORACLE_ERR'; } };

let pass = 0, fail = 0;
const known = [];
const show = (e) => (e === undefined || e === '' ? '' : ' :: ' + String(e).slice(0, 400));
/* Annotated cases document a known divergence from marked, but they pin the
   plugin's exact expected output (`want`) instead of passing on the note:
   an annotated case that merely "documents" can never fail, so citation
   regressions would be invisible. The pin is compared directly against the
   render, oracle-agnostic: a regression that made the plugin match marked
   (losing its citation feature) fails too, because it no longer matches the
   pin. */
function eq(s, want, note) {
  const got = render(s), ref = oracle(s);
  if (want !== undefined) {
    if (got === want) { pass++; known.push({ s, got, note }); console.log('  KNOWN ' + JSON.stringify(s) + '  (' + note + ')'); return; }
    fail++;
    console.log('  FAIL ' + JSON.stringify(s) + '\n     got    : ' + got + '\n     pinned : ' + want + '\n     marked : ' + ref);
    return;
  }
  if (got === ref) { pass++; console.log('  PASS ' + JSON.stringify(s)); return; }
  fail++;
  console.log('  FAIL ' + JSON.stringify(s) + '\n     got : ' + got + '\n     want: ' + ref);
}

console.log('=== emphasis / flanking ===');
eq('a **b** c *d* e');
eq('**bold**');
eq('__bold__');
eq('*em*');
eq('_em_');
eq('***x***');
eq('**a**b**');
eq('**bold *and em***');
eq('*em **and strong***');
eq('**a `co*de` b**');

console.log('=== intraword underscores (the identifier bug) ===');
eq('snake_case_word');
eq('LLM_CACHE_TTL_DAYS=x');
eq('self._sweep() runs per write');
eq('COALESCE(NULLIF(accessed_at, 0), created_at)');
eq('SCREAMING_SNAKE and camelCase');
eq('a_b_c');
eq('accessed_at is bumped on hit');
eq('env LLM_CACHE_ENABLED=true and LLM_URL_STATE removed');

console.log('=== backslash escapes ===');
eq('a \\*lit\\* b');
eq('\\_not em\\_');
eq('\\# not a heading');
eq('\\`not code\\`');
eq('path C:\\Users\\me');
eq('escaped \\[1\\] stays literal');

console.log('=== code spans ===');
eq('`code`');
eq('``a ` b``');
eq('```a `` b```');
eq('`a **b** c`');
eq('`*lit*`');
eq('`[1]` stays literal');
eq('unterminated ` backtick');

console.log('=== strikethrough (GFM) ===');
eq('~~gone~~');
eq('a~~b~~c');
eq('~~**bold**~~');
eq('**~~s~~**');
eq('~~unclosed');

console.log('=== links / autolinks ===');
eq('[label](https://example.com)');
eq('[q](https://e.com/a?b=1&c=2)');
eq('<https://ex.com>');
eq('<mailto:a@b.com>');
eq('a <b@ex.com> c');

console.log('=== citations: plugin-specific (marked has no such concept) ===');
/* The pins below are the plugin's EXACT normalised output. marked renders
   "[1]" as literal text, so these cases can never match the oracle; the pin
   is what makes them assertable instead of note-excused. */
const CITE_PILL_1 = '<span class="sxng-cite sxng-cite-1"><button type="button" class="sxng-cite-btn" aria-label="Source: ex.com" aria-haspopup="menu"><span class="sxng-cite-icon sxng-cite-icon-plain" aria-hidden="true"></span><span class="sxng-cite-label">ex.com</span></button></span>';
const CITE_PILL_12 = '<span class="sxng-cite sxng-cite-1-2"><button type="button" class="sxng-cite-btn" aria-label="2 sources: ex.com, ex.com" aria-haspopup="menu"><span class="sxng-cite-icon sxng-cite-icon-plain" aria-hidden="true"></span><span class="sxng-cite-label">ex.com</span><span class="sxng-cite-more">+1</span></button></span>';
eq('bold [1]', 'bold ' + CITE_PILL_1, 'citations are the plugin feature marked lacks');
eq('x [1, 2] y', 'x ' + CITE_PILL_12 + ' y', 'citations are the plugin feature marked lacks');
eq('**bold [1]**', '<strong>bold ' + CITE_PILL_1 + '</strong>', 'citation inside emphasis is now possible (was impossible before)');
eq('[1] leading', CITE_PILL_1 + ' leading', 'citations are the plugin feature marked lacks');

console.log('=== link label: deliberately NOT inline-rendered ===');
eq('[a *b* c](https://ex.com)', '<a href="https://ex.com">a *b* c</a>', 'mdLinkEl uses textContent so a label can never nest <a> inside <a>');

console.log('\nPASS ' + pass + '  FAIL ' + fail);
if (known.length) {
  console.log('\n' + known.length + ' deliberate divergences from marked:');
  known.forEach(k => console.log('  - ' + JSON.stringify(k.s) + ': ' + k.note));
}
process.exit(fail ? 1 : 0);
