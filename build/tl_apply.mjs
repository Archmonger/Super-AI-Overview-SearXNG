/* One action pill per response, holding a timeline of the actions taken.

   Before this, every action drew its own card: a reasoning block built a
   <details class="sxng-reasoning">, and so did each self-directed search, so a
   four-step answer stacked four cards above the prose and pushed the answer below
   the fold. Now a stream builds at most one pill, the rungs live inside it, and
   the header title is whichever action is current -- Thinking, then Thoughts, then
   Researching: <query>, ... -- collapsing to "Four actions completed in 12s", or to
   the single action's own title when only one ran.

   The pill reuses .sxng-reasoning as its card for the same reason the research
   disclosure did: that class is already excluded from the "Copy answer" walker and
   from conversation history, so chain-of-thought and fetched titles cannot leak
   into either through the new markup, and the sheen/dot/chevron come along free.

   BRACE DISCIPLINE: INTERACTIVE_CSS is a plain ''' string => SINGLE braces. The
   palette blocks live inside the html_payload f-string => DOUBLED braces.
   Anchors are the text earlier appliers installed, read out of anchors/ so the
   build fails loudly if any of them move rather than landing JS in a wrong scope. */
import fs from 'fs';

const T = 'live.py';
const D = (n) => fs.readFileSync('tlparts/' + n, 'utf8').replace(/\n+$/, '');
const A = (n) => fs.readFileSync('tlparts/anchors/' + n, 'utf8').replace(/\n+$/, '');
let S = fs.readFileSync(T, 'utf8');

function sub(a, b, label, expected = 1) {
    const c = S.split(a).length - 1;
    if (c !== expected) {
        console.log('FAIL [' + label + '] anchor matched ' + c + 'x, expected ' + expected);
        process.exit(1);
    }
    S = S.split(a).join(b);
    console.log('ok ' + label);
}

/* ---- 1. the pill's own CSS, after the reasoning card's reduced-motion block ---- */
sub(A('anchor_css_live_block.txt'),
    A('anchor_css_live_block.txt') + '\n' + D('tl_css.txt'), 'css/timeline');

/* ---- 2. palette tokens in all three theme blocks ----
   The light and .theme-dark blocks are indented 28 spaces, the
   prefers-color-scheme block 32, and the palette lines in two blocks are otherwise
   identical -- so the anchors carry their preceding line to stay unique, and the
   fragments are spelled at each indentation rather than re-indented by hand. */
const TL_BODY = [
    '/* Action timeline: the rail, the node ring, and the two muted greys the',
    '   rungs read in. Derived from the same --color-base-font-rgb the card uses,',
    '   so a theme that retints one retints the other; the dark blocks override',
    '   each one explicitly, as every token here does. */',
    '--sxng-tl-rail: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.14);',
    '--sxng-tl-node: var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5));',
    '--sxng-tl-font: var(--sxng-thought-label, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));',
    '--sxng-tl-meta: var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5));',
].join('\n');
const TL_DARK_BODY = [
    '/* Action timeline. Explicit hexes, never color-mix(): this has to render the',
    '   same in a browser without color-mix support. */',
    '--sxng-tl-rail: #3d4048;',
    '--sxng-tl-node: #7d8089;',
    '--sxng-tl-font: #9ea0aa;',
    '--sxng-tl-meta: #7d8089;',
].join('\n');
const indent = (text, spaces) => text.split('\n').map((l) => ' '.repeat(spaces) + l).join('\n');
sub('                            --sxng-thought-accent: var(--color-result-link-font, #000bbb);',
    '                            --sxng-thought-accent: var(--color-result-link-font, #000bbb);\n'
    + indent(TL_BODY, 28), 'palette/:root');
sub('                            --sxng-thought-shimmer: #e8e8e8;\n                            --sxng-thought-accent: #7aacff;',
    '                            --sxng-thought-shimmer: #e8e8e8;\n                            --sxng-thought-accent: #7aacff;\n'
    + indent(TL_DARK_BODY, 28), 'palette/.theme-dark');
sub('                                --sxng-thought-shimmer: #e8e8e8;\n                                --sxng-thought-accent: #7aacff;',
    '                                --sxng-thought-shimmer: #e8e8e8;\n                                --sxng-thought-accent: #7aacff;\n'
    + indent(TL_DARK_BODY, 32), 'palette/prefers-color-scheme');

/* ---- 3. the pill API, at startStream scope where both machines can reach it ---- */
/* Installed where the state it owns used to be declared: one place that holds the
   pill, its rungs and the two machines that fill them. Function declarations
   hoist, so position relative to processQueue stays irrelevant. */
sub(A('anchor_tl_state_decl.txt'), D('tl_state.txt') + '\n\n' + D('tl_api.txt'),
    'js/pill-api');

/* ---- 4. the reasoning machine builds a rung instead of a card ---- */
sub(A('anchor_thinking_open.txt'), D('th_open.txt'), 'js/thinking-open');
sub(A('anchor_thinking_close.txt'), D('th_close.txt'), 'js/thinking-close');

/* ---- 5. the research machine does the same ---- */
sub(A('anchor_rsx_decl.txt'), D('rsx_decl.txt'), 'js/research-state');
sub(A('anchor_rsx_mirror.txt'), D('rsx_mirror.txt'), 'js/research-mirror');
sub(A('anchor_rfx_guard.txt'), D('rsx_guard.txt'), 'js/research-guard');
sub(A('anchor_rfx_body.txt'), D('rsx_body.txt'), 'js/research-body');
sub(A('anchor_rsx_finish_tail.txt'), D('rsx_finish_tail.txt'), 'js/research-finish');
sub(A('anchor_rfx_create.txt'), D('rsx_create.txt'), 'js/research-open');
sub(A('anchor_rfx_closer2.txt'), D('rsx_closer.txt'), 'js/research-closer');

/* ---- 6. the timeline collapses when answer prose appears ----
   Called from the two paths that put answer content on screen -- a committed line
   and the provisional preview. Both are reachable on a normal answer, and hooking
   only the committed path would leave the rail open through every answer whose
   first line is still being typed. */
sub('            const appendMdLine = (line) => {\n',
    '            const appendMdLine = (line) => {\n'
    + '                /* Answer prose is on screen, so the actions are context now:\n'
    + '                   close the rail over them. Called per line, so a reader who\n'
    + '                   opens it mid-stream gets it closed again by the next line;\n'
    + '                   after the stream it is theirs, and nothing re-collapses. */\n'
    + '                pillCollapse();\n', 'js/collapse-on-prose');
/* The preview path needs its own hook: a line still being typed never reaches
   appendMdLine(), so without this the rail stayed open through the whole of the
   answer's first line -- which is the line a reader is waiting to read. */
sub('            const drawProvisional = (raw) => {\n',
    '            const drawProvisional = (raw) => {\n'
    + '                /* Prose is on screen even when it is still the preview. */\n'
    + '                pillCollapse();\n', 'js/collapse-on-preview');

/* ---- 7. close the pill out ----
   Once at end of stream, BEFORE the interactive row is revealed and the clamp
   measured, because collapsing the rail changes the answer's height and the clamp
   decision has to be taken against the final geometry. Again in finally, so the
   early-return and catch paths cannot leave a rung pulsing or an empty pill behind. */
sub('            __INTERACTIVE_JS_COMPLETE__',
    '            /* Idempotent, and ordered before the row reveal for the reason above. */\n'
    + '            pillFinish();\n\n'
    + '            __INTERACTIVE_JS_COMPLETE__', 'js/finish-at-eof');
sub(A('anchor_finally.txt'), D('js_finally.txt'), 'js/finally');

/* ---- 8. the per-card closer helper is gone; the pill owns closing now ---- */
sub(A('anchor_del_endreasoning.txt'),
    '            /* endReasoning was the per-card version of what pillFinish/pillEnd do\n'
    + '               per-rung. It went with the one-pill-per-response change; the sweep\n'
    + '               that used to call it now calls pillFinish, which closes every rung\n'
    + '               left live and then writes the header title. */\n\n'
    + '            if (cursor) cursor.remove();', 'js/drop-endReasoning');

fs.writeFileSync(T, S);

/* ---- post-checks: a splice that lands in the wrong scope is valid JS that never
        runs, so assert the shape rather than trusting the anchors. ---- */
const bad = [];
const count = (re) => (S.match(re) || []).length;

/* The pill is the only card-builder left. Naming the live card class is legal only
   inside pillEnsure, so count the declarations and prove the lone one sits in the
   builder -- a machine that quietly re-adopted its own card would otherwise be
   valid JS that simply draws a second pill. */
const liveCards = (S.match(/className = 'sxng-reasoning\b[^']*'/g) || []);
if (liveCards.length !== 1) {
    bad.push('the live card class is assigned ' + liveCards.length + 'x, expected once (in pillEnsure)');
}
const ensureBody = (S.split('function pillEnsure()')[1] || '').split('function pillTitle')[0];
if (!ensureBody.includes("className = 'sxng-reasoning sxng-reasoning-live'")) {
    bad.push('the lone live-card class assignment is not inside pillEnsure');
}
if (!ensureBody.includes("document.createElement('details')")) {
    bad.push('pillEnsure no longer builds the details element');
}
if (count(/document\.createElement\('details'\)/g) !== 1) {
    bad.push('details built ' + count(/document\.createElement\('details'\)/g) + 'x, expected only in pillEnsure');
}
if (count(/=\s*pillBegin\(/g) !== 2) bad.push('pillBegin call sites ' + count(/=\s*pillBegin\(/g) + 'x, expected 2 (thinking + research)');
if (!/function pillBegin\(kind, label\)/.test(S)) bad.push('pillBegin definition missing');
if (count(/^\s*pillEnd\(/gm) !== 2) bad.push('pillEnd call sites ' + count(/^\s*pillEnd\(/gm) + 'x, expected 2');
if (!/function pillEnd\(item, finalLabel\)/.test(S)) bad.push('pillEnd definition missing');
if (count(/^\s*pillFinish\(\);/gm) !== 2) bad.push('pillFinish call sites ' + count(/^\s*pillFinish\(\);/gm) + 'x, expected 2 (end of stream + finally)');
if (count(/^\s*pillCollapse\(\);/gm) !== 2) bad.push('pillCollapse call sites ' + count(/^\s*pillCollapse\(\);/gm) + 'x, expected 2 (committed line + preview)');

/* The reader owns the open state once they click it. pillCollapse runs from BOTH
   renderers -- i.e. once per line of prose -- so an unguarded collapse is invisible
   in a finished-answer test and unforgivable in a live one: it re-collapses under a
   reader who just expanded the rail. Every write of `open` must therefore be
   reachable only while tl.auto still holds. Three writers exist: pillBegin opens,
   pillCollapse and pillFinish close. */
if (count(/tl\.auto = false/g) !== 1) {
    bad.push('tl.auto cleared ' + count(/tl\.auto = false/g) + 'x, expected exactly once (the summary click handler)');
}
if (!/sum\.addEventListener\('click', function \(\) \{ tl\.auto = false; \}\);/.test(S)) {
    bad.push('the summary no longer hands the open state to the reader on click');
}
if (count(/if \(tl\.auto\)/g) !== 2) {
    bad.push('guarded `open` writes ' + count(/if \(tl\.auto\)/g) + 'x, expected 2 (pillBegin open + pillFinish close)');
}
if (!/function pillCollapse\(\) \{\n\s*if \(!tl\.auto\) return;/.test(S)) {
    bad.push('pillCollapse does not return early once the reader has taken over');
}
/* Guarded writers (2) + the pillCollapse early return (1) must account for every
   write of `open`. A fourth writer added elsewhere would slip past the count above. */
{
    const writers = count(/setAttribute\('open'/g) + count(/removeAttribute\('open'\)/g);
    if (writers !== 3) bad.push('open is written ' + writers + 'x, expected 3 (open + two closes)');
}
/* The per-card closer is gone; only the prose explaining its removal may name it. */
if (/endReasoning\s*\(/.test(S) || /function endReasoning/.test(S)) {
    bad.push('endReasoning is still called or defined after the pill took over');
}
if (/\bresearchEl\b|\bresearchBody\b/.test(S)) bad.push('a research variable still names a removed card element');

/* The collapse hooks have to sit inside the two renderers, not merely exist. */
for (const fn of ['appendMdLine', 'drawProvisional']) {
    const at = S.indexOf('const ' + fn + ' = (');
    const head = at < 0 ? '' : S.slice(at, at + 400);
    if (!head.includes('pillCollapse();')) bad.push(fn + ' does not collapse the rail');
}
/* The end-of-stream call must precede the row reveal, or the clamp is measured
   against a geometry that is about to change. */
{
    const f = S.indexOf('pillFinish();\n\n            __INTERACTIVE_JS_COMPLETE__');
    if (f < 0) bad.push('pillFinish is not called before __INTERACTIVE_JS_COMPLETE__');
}
if (S.indexOf('pillFinish();', S.indexOf('} finally {')) < 0) bad.push('finally does not close the pill out');

/* CSS: the rail must terminate on the last rung, and every new token needs all
   three theme blocks or one palette renders it wrong. */
for (const t of ['sxng-tl-rail', 'sxng-tl-node', 'sxng-tl-font', 'sxng-tl-meta']) {
    const n = count(new RegExp('--' + t + ':', 'g'));
    if (n !== 3) bad.push('--' + t + ' declared ' + n + 'x, expected 3');
}
if (!/\.sxng-tl-item:last-child::after \{ display: none; \}/.test(S)) {
    bad.push('the rail does not stop at the last rung');
}
if (!/\.sxng-tl-item:first-child::before \{ display: none; \}/.test(S)) {
    bad.push('the rail does not start at the first rung');
}
if (!/@media \(prefers-reduced-motion: reduce\)[\s\S]*\.sxng-tl-item-live \.sxng-tl-node \{ animation: none/.test(S)) {
    bad.push('reduced motion does not stop the node pulse');
}
if (/\.sxng-reasoning \{\{/.test(S)) bad.push('doubled braces leaked into INTERACTIVE_CSS');

console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
