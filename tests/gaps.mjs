import { open, waitDone } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

// Measure the rendered gap on each side of an artifact card. The preceding <p> owns a
// 0.9rem bottom margin, so "before" is larger than "after" for BOTH card kinds --
// the meaningful regression guard is that a code card sits in exactly the same
// rhythm as a table card, not that either gap is some absolute value.
const CODE = 'Para before.\n```json\n{\n  "a": 1\n}\n```\nPara after.';
const TBL = 'Para before.\n| A | B |\n| --- | --- |\n| 1 | 2 |\nPara after.';

async function measure(doc, sel) {
    const { page, errors, close } = await open('light', doc, { every: 11, delay: 1 });
    await waitDone(page, 20000, 20);
    const r = await page.evaluate((s) => {
        const card = document.querySelector(s);
        const ps = [...document.querySelectorAll('.sxng-md-p')];
        const root = parseFloat(getComputedStyle(document.documentElement).fontSize);
        const cs = getComputedStyle(card);
        return {
            before: Math.round(((card.getBoundingClientRect().top - ps[0].getBoundingClientRect().bottom) / root) * 100) / 100,
            after: Math.round(((ps[1].getBoundingClientRect().top - card.getBoundingClientRect().bottom) / root) * 100) / 100,
            cardMT: cs.marginTop, cardMB: cs.marginBottom,
            wrapOverflow: cs.overflow,
        };
    }, sel);
    await close();
    return { ...r, errors };
}

for (const theme of ['light', 'dark']) {
    const c = await measure(CODE.replace('Para before.', 'Para before ' + theme + '.'), '.sxng-md-code-wrap');
    const t = await measure(TBL.replace('Para before.', 'Para before ' + theme + '.'), '.sxng-md-table-wrap');
    console.log(`  [${theme}] code ${c.before}/${c.after}rem   table ${t.before}/${t.after}rem`);
    ok(c.cardMT === '0px' && c.cardMB === '0px', theme + ': code card declares no margins (wrapper owns block spacing)', c.cardMT + '/' + c.cardMB);
    ok(c.before === t.before && c.after === t.after, theme + ': code card rhythm == table card rhythm', `code ${c.before}/${c.after} vs table ${t.before}/${t.after}`);
    ok(c.before > 0.8 && c.before < 1.0, theme + ': gap before matches the paragraph-driven 0.9rem', c.before + 'rem');
    ok(c.after > 0.25 && c.after < 0.36, theme + ': gap after matches the 0.3rem block margin', c.after + 'rem');
    ok(c.errors.length === 0 && t.errors.length === 0, theme + ': no page errors');
}
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
