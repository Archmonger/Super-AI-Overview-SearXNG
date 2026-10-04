/* Thinking-region restyle.
   Every splice is anchor-asserted: a wrong or ambiguous anchor aborts rather than
   landing code in a wrong scope (valid JS, silently dead -- the failure mode that
   has bitten this harness before). Fragments live in thparts/ so CSS braces and
   JS backticks never have to survive a template literal.

   BRACE DISCIPLINE: INTERACTIVE_CSS is a plain ''' string => SINGLE braces.
   The palette blocks live inside the html_payload f-string => DOUBLED braces. */
import fs from 'fs';
const T = 'live.py';
const F = (n) => fs.readFileSync('thparts/' + n, 'utf8').replace(/\n$/, '');
let S = fs.readFileSync(T, 'utf8');
function sub(a, b, label, expected = 1) {
    const c = S.split(a).length - 1;
    if (c !== expected) { console.log('FAIL [' + label + '] anchor matched ' + c + 'x, expected ' + expected); process.exit(1); }
    S = S.split(a).join(b);
    console.log('ok ' + label);
}

/* ---- 1. INTERACTIVE_CSS: replace the whole reasoning block ---- */
const OLD_CSS = `                        .sxng-reasoning {
                            margin: 0.5rem 0; padding: 0.5rem;
                            border-left: 2px solid var(--color-result-link-font, #000bbb);
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.04);
                            font-size: 0.85rem; opacity: 0.7; transition: opacity 0.2s;
                        }
                        .sxng-reasoning:hover { opacity: 1; }
                        .sxng-reasoning summary { cursor: pointer; font-weight: bold; color: var(--color-result-link-font, #000bbb); }
                        .sxng-thought-content { margin-top: 0.5rem; white-space: pre-wrap; font-family: monospace; }`;
sub(OLD_CSS, F('css.txt'), 'css/reasoning-block');

/* ---- 2. Palette in all three theme blocks (plugin rule: every --sxng-*
        token must be declared in :root, .theme-dark/-black, and the
        prefers-color-scheme block, or one theme renders it wrong). ---- */
sub(`                            --sxng-user-bg: rgba(48, 80, 255, 0.08);
                            --sxng-user-fg: var(--color-base-font, #333);
                        }}`, F('pal_light.txt'), 'palette/:root');
sub(`                            --sxng-user-bg: #2f3a52;
                            --sxng-user-fg: #dfe4f2;
                        }}`, F('pal_dark.txt'), 'palette/.theme-dark');
sub(`                                --sxng-user-bg: #2f3a52;
                                --sxng-user-fg: #dfe4f2;
                            }}`, F('pal_auto.txt'), 'palette/prefers-color-scheme');

/* ---- 3. JS: build the disclosure from elements (no markup string), mark it
        live, and remember when reasoning started. ---- */
sub(`                            isThinking = true;
                            const details = document.createElement('details');
                            details.className = 'sxng-reasoning';
                            details.innerHTML = '<summary>Thought Process</summary>';
                            thoughtDiv = document.createElement('div');
                            thoughtDiv.className = 'sxng-thought-content';
                            details.appendChild(thoughtDiv);
                            (cursor ? cursor.before(details) : data.appendChild(details));`,
    F('js_create.txt'), 'js/create');

/* ---- 4. Stamp elapsed + drop the live state at the closing tag.
        NOT at the mid-stream buffer flush: that branch runs on every chunk
        boundary while reasoning is open, so closing there would end the
        indicator halfway through a thought. ---- */
sub(`                            const thoughtText = streamBuffer.substring(0, closeIdx);
                            if (thoughtDiv) thoughtDiv.textContent += thoughtText;
                            isThinking = false;`,
    F('js_close.txt'), 'js/closing-tag');

/* ---- 5. finally: one sweep covers all three exits from startStream (normal,
        the no-response early return, and the catch) so the indicator can never
        be left pulsing on a finished answer. ---- */
sub(`        } finally {
            isStreaming = false;`, F('js_finally.txt'), 'js/finally-sweep');

/* ---- 6. The helper, at startStream scope beside its call sites. A function
        declaration, so hoisting makes its position relative to processQueue
        irrelevant -- but it must be inside startStream, since only startStream
        calls it. Anchor on the unique flushBuffer(true) rather than line
        arithmetic. ---- */
/* The blank line between those two statements carries trailing spaces, so
   anchor on the unique flushBuffer(true) statement rather than reproducing
   whitespace-by-hand. It occurs exactly once in the file. */
sub('            flushBuffer(true);',
    '            flushBuffer(true);\n\n' + F('js_helper.txt'), 'js/helper');

fs.writeFileSync(T, S);

/* ---- post-checks: fail loudly instead of shipping a silent no-op ---- */
const bad = [];
if (/\.sxng-reasoning \{\{/.test(S)) bad.push('doubled braces leaked into INTERACTIVE_CSS');
if (S.includes('details.innerHTML')) bad.push('innerHTML still used on the details element');
if (!S.includes("sum.setAttribute('data-live-label', 'Thoughts')")) bad.push('label switch missing');
for (const t of ['sxng-thought-border','sxng-thought-bg','sxng-thought-font','sxng-thought-label',
                 'sxng-thought-meta','sxng-thought-divider','sxng-thought-summary-hover',
                 'sxng-thought-shimmer','sxng-thought-accent']) {
    const n = (S.match(new RegExp('--' + t + ':', 'g')) || []).length;
    if (n !== 3) bad.push('--' + t + ' declared ' + n + 'x, expected 3');
}
/* The finally sweep passes endReasoning as a BARE reference to forEach, so it
   never appears with a paren -- count the identifier, not call syntax. */
const calls = (S.match(/endReasoning\b/g) || []).length;
if (calls !== 3) bad.push('endReasoning appears ' + calls + 'x (want def + closing-tag call + bare forEach ref)');
/* Pull the finally block itself and assert both halves live inside it --
   a cross-line regex over the whole file is fragile whitespace trivia. */
{
    const fi = S.indexOf('        } finally {\n            isStreaming = false;');
    const blk = fi < 0 ? '' : S.slice(fi, S.indexOf('restoreNativeAnswers()', fi));
    if (!blk.includes("querySelectorAll('.sxng-reasoning-live')")) bad.push('finally sweep lacks the live selector');
    if (!/\n\s*endReasoning\s*\n/.test(blk)) bad.push('finally sweep does not pass endReasoning bare');
}
if (/endReasoning\(thoughtDiv\.parentElement\)[\s\S]{0,400}?if \(!started\) \{/.test(S)) bad.push('endReasoning landed in the per-chunk mid-stream branch (would close the indicator prematurely)');
if (!/function endReasoning\(detailsEl\)/.test(S)) bad.push('endReasoning definition missing');
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
process.exit(bad.length ? 1 : 0);
