import { open, waitDone } from './harness.mjs';
import { JSDOM } from 'jsdom';
import { cardHtml } from './parts.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

console.log('--- CSS parses and declares the scrollbar rules ---');
{
    const styles = [...cardHtml({}).matchAll(/<style>([\s\S]*?)<\/style>/g)].map(x=>x[1]).join('\n');
    const dom = new JSDOM('<!doctype html><style>' + styles + '</style>');
    const sheets = dom.window.document.styleSheets;
    let rules = 0, found = [];
    try { for (const sh of sheets) { for (const r of sh.cssRules) { rules++; const t = r.cssText || ''; if (/scrollbar/.test(t)) found.push(t); } } } catch (e) { ok(false, 'CSS parse', e.message); }
    ok(rules > 60, 'CSS parses with rules intact', 'rules=' + rules);
    const blob = found.join('\n');
    ok(/\.sxng-md-pre::-webkit-scrollbar\b[^-]/.test(blob) || /\.sxng-md-pre::-webkit-scrollbar\s*\{/.test(blob), 'webkit scrollbar sized on the pre');
    ok(/scrollbar-width:\s*thin/.test(blob), 'Firefox scrollbar-width: thin');
    ok(/scrollbar-color:/.test(blob), 'Firefox scrollbar-color declared');
    ok(/scrollbar-thumb/.test(blob), 'thumb styled');
    ok(/scrollbar-track/.test(blob), 'track styled');
    ok(/scrollbar-corner/.test(blob), 'corner styled transparent');
}

console.log('\n--- overflow behaviour: long line scrolls, header stays pinned ---');
{
    const LONG = 'x'.repeat(400);
    const DOC = ['```javascript', LONG, 'short line', '```'].join('\n');
    const { page, errors, close } = await open('dark', DOC, { every: 13, delay: 1 });
    ok(await waitDone(page, 25000, 20), 'stream completed');
    const r = await page.evaluate(() => {
        const w = document.querySelector('.sxng-md-code-wrap');
        const head = w.querySelector('.sxng-md-code-head');
        const pre = w.querySelector('pre.sxng-md-pre');
        const btn = w.querySelector('button.sxng-code-copy');
        const ps = getComputedStyle(pre);
        /* Horizontal metrics on purpose: the scroll under test is a horizontal
           scrollLeft of the pre, and the regression this guards is a header that
           travels WITH the scrolling content. A `.top` delta measured across a
           horizontal scroll is 0 for every possible header position, so it can
           never fail; the `.left` delta can. */
        const b0 = {
            headLeft: head.getBoundingClientRect().left,
            codeLeft: pre.querySelector('code').getBoundingClientRect().left,
            btnLeft: btn.getBoundingClientRect().left,
        };
        pre.scrollLeft = 120;
        const b1 = {
            headLeft: head.getBoundingClientRect().left,
            codeLeft: pre.querySelector('code').getBoundingClientRect().left,
            btnLeft: btn.getBoundingClientRect().left,
        };
        return {
            canScroll: pre.scrollWidth > pre.clientWidth,
            scrollWidth: pre.scrollWidth,
            clientWidth: pre.clientWidth,
            scrollApplied: pre.scrollLeft,
            contentShift: Math.round(b0.codeLeft - b1.codeLeft),
            headDrift: Math.round(b1.headLeft - b0.headLeft),
            btnDrift: Math.round(b1.btnLeft - b0.btnLeft),
            overflowX: ps.overflowX,
            whiteSpace: getComputedStyle(pre.querySelector('code')).whiteSpace,
            wrapOverflow: getComputedStyle(w).overflow,
        };
    });
    ok(r.canScroll, 'long line makes the pre horizontally scrollable', r.scrollWidth + '/' + r.clientWidth);
    ok(r.contentShift === 120, 'code content shifted left by the scroll amount (element box itself does not move)', 'shift=' + r.contentShift);
    ok(r.scrollApplied === 120, 'scrollLeft took effect', String(r.scrollApplied));
    ok(r.headDrift === 0, 'header did NOT move horizontally when the code scrolled', 'drift=' + r.headDrift);
    ok(r.btnDrift === 0, 'copy button did not slide with the code scroll', 'drift=' + r.btnDrift);
    ok(r.overflowX === 'auto', 'pre overflow-x is auto', r.overflowX);
    ok(r.whiteSpace === 'pre', 'code still white-space:pre (no wrap)', r.whiteSpace);
    ok(r.wrapOverflow === 'hidden', 'wrapper clips (rounded corners preserved)', r.wrapOverflow);
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}

console.log('\n--- header/button position is stable across scroll (measured) ---');
{
    const DOC = ['```json', '{', '  "key": "' + 'y'.repeat(300) + '"', '}', '```'].join('\n');
    const { page, close } = await open('light', DOC, { every: 11, delay: 1 });
    await waitDone(page, 25000, 20);
    const m = await page.evaluate(() => {
        const w = document.querySelector('.sxng-md-code-wrap');
        const btn = w.querySelector('button.sxng-code-copy');
        const pre = w.querySelector('pre.sxng-md-pre');
        const b0 = btn.getBoundingClientRect();
        pre.scrollLeft = 200;
        const b1 = btn.getBoundingClientRect();
        return { dx: Math.round(b1.left - b0.left), dy: Math.round(b1.top - b0.top) };
    });
    ok(m.dx === 0 && m.dy === 0, 'copy button does not slide when code scrolls', 'dx=' + m.dx + ' dy=' + m.dy);
    await close();
}
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
