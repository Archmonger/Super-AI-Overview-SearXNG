import { open, waitDone } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

// Measure the rendered gap on each side of an artifact card. The preceding <p> owns a
// 0.9rem bottom margin, so "before" is larger than "after" for BOTH card kinds --
// the meaningful regression guard is that a code card sits in exactly the same
// rhythm as a table card, not that either gap is some absolute value.
const CODE = 'Para before.\n```json\n{\n  "a": 1\n}\n```\nPara after.';
const TBL = 'Para before.\n| A | B |\n| --- | --- |\n| 1 | 2 |\nPara after.';

// The theme MUST be passed through to open(): a hardcoded 'light' here once made
// every "[dark]"-labelled assertion grade a light page, hiding dark-only rhythm
// regressions (sibling suites regress.mjs / sec.mjs thread it the same way).
async function measure(doc, sel, theme) {
    const { page, errors, close } = await open(theme, doc, { every: 11, delay: 1 });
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
    const c = await measure(CODE.replace('Para before.', 'Para before ' + theme + '.'), '.sxng-md-code-wrap', theme);
    const t = await measure(TBL.replace('Para before.', 'Para before ' + theme + '.'), '.sxng-md-table-wrap', theme);
    console.log(`  [${theme}] code ${c.before}/${c.after}rem   table ${t.before}/${t.after}rem`);
    ok(c.cardMT === '0px' && c.cardMB === '0px', theme + ': code card declares no margins (wrapper owns block spacing)', c.cardMT + '/' + c.cardMB);
    ok(c.before === t.before && c.after === t.after, theme + ': code card rhythm == table card rhythm', `code ${c.before}/${c.after} vs table ${t.before}/${t.after}`);
    ok(c.before > 0.8 && c.before < 1.0, theme + ': gap before matches the paragraph-driven 0.9rem', c.before + 'rem');
    ok(c.after > 0.25 && c.after < 0.36, theme + ': gap after matches the 0.3rem block margin', c.after + 'rem');
    ok(c.errors.length === 0 && t.errors.length === 0, theme + ': no page errors');
}
// --- Dark-theme composer focus must be visible (WCAG 2.4.7) -------------------
// .sxng-input:focus removes the UA outline, so the field's border swap IS the
// focus indicator. The dark theme once defined --sxng-field-border and
// --sxng-field-border-focus identically (#464948/#464948), making keyboard
// focus invisible; the light theme worked via #ddd -> #000bbb.
console.log('\n--- dark composer focus indicator ---');
{
    // Non-empty answer: with an empty stream the footer is never shown and the
    // focus test would be vacuous.
    const { page, errors, close } = await open('dark', 'The answer is forty-two.', { every: 5, delay: 0 });
    ok(await waitDone(page, 20000, 5), 'dark: composer rendered');
    const readBorder = () => page.evaluate(() =>
        getComputedStyle(document.querySelector('.sxng-input-field')).borderTopColor);
    const before = await readBorder();
    await page.focus('#sxng-action-input');
    await page.evaluate(() => new Promise(r => setTimeout(r, 350))); // 0.2s border transition
    const focused = await page.evaluate(() =>
        document.activeElement && document.activeElement.id === 'sxng-action-input');
    ok(focused, 'dark: composer textarea took focus');
    const after = await readBorder();
    ok(before !== after, 'dark: composer focus visibly changes the field border', before + ' -> ' + after);
    ok(errors.length === 0, 'dark: no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}

// --- prefers-reduced-motion must gate the footer entrance ----------------------
console.log('\n--- reduced motion: footer entrance gated ---');
{
    const { page, errors, close } = await open('light', 'hello', { every: 5, delay: 0, reducedMotion: true });
    ok(await waitDone(page, 20000, 1), 'reduced-motion: stream completed');
    const r = await page.evaluate(() => {
        const cs = getComputedStyle(document.getElementById('sxng-footer'));
        return { name: cs.animationName, opacity: cs.opacity };
    });
    ok(r.name === 'none', 'reduced-motion: footer entrance animation is gated to none', r.name);
    // The base opacity: 0 exists only to be filled forward by the animation;
    // gating the animation without restoring opacity would strand the composer
    // invisible.
    ok(parseFloat(r.opacity) === 1, 'reduced-motion: footer stays visible with the animation disabled', r.opacity);
    ok(errors.length === 0, 'reduced-motion: no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}

// --- Reasoning end must not shift the header (documented invariant) -------------
// The live dot's box has to stay reserved in both states, and the dot has to
// sit at the HEAD of the row (ahead of the summary::before label), so nothing
// moves when .sxng-reasoning-live comes off at stream end.
console.log('\n--- reasoning end: no chevron shift ---');
{
    const { page, errors, close } = await open('light', 'hello', { every: 5, delay: 0 });
    // Build the pill exactly as assets/frontend.js pillEnsure() does.
    await page.evaluate(() => {
        const data = document.getElementById('sxng-stream-data');
        const d = document.createElement('details');
        d.className = 'sxng-reasoning sxng-reasoning-live';
        d.setAttribute('open', '');
        const sum = document.createElement('summary');
        sum.setAttribute('data-live-label', 'Searching the web');
        sum.setAttribute('data-thought-duration', '');
        const dot = document.createElement('span');
        dot.className = 'sxng-thought-dot';
        const chev = document.createElement('span');
        chev.className = 'sxng-thought-chev';
        sum.appendChild(dot);
        sum.appendChild(chev);
        d.appendChild(sum);
        data.appendChild(d);
    });
    const measureHeader = () => page.evaluate(() => {
        const sum = document.querySelector('.sxng-reasoning summary');
        const dot = sum.querySelector('.sxng-thought-dot');
        return {
            chevLeft: sum.querySelector('.sxng-thought-chev').getBoundingClientRect().left,
            // offsetWidth, not getBoundingClientRect: the pulse animation's
            // scale() transform would otherwise make the rect width/left dance
            // with the animation phase. The layout box is what must not move.
            dotLayoutWidth: dot.offsetWidth,
            dotOrder: getComputedStyle(dot).order,
        };
    });
    const live = await measureHeader();
    await page.evaluate(() => {
        document.querySelector('.sxng-reasoning').classList.remove('sxng-reasoning-live');
    });
    await new Promise(r => setTimeout(r, 400)); // settle chevron transform transition
    const ended = await measureHeader();
    const shift = ended.chevLeft - live.chevLeft;
    ok(Math.abs(shift) < 1, 'reasoning end: chevron does not shift', shift.toFixed(2) + 'px');
    ok(live.dotLayoutWidth > 0 && ended.dotLayoutWidth === live.dotLayoutWidth,
        'reasoning end: the live dot keeps its layout box in both states',
        live.dotLayoutWidth + 'px -> ' + ended.dotLayoutWidth + 'px');
    // "Head of the row" means ahead of the summary::before label, which
    // generates as the first child box: the dot needs order: -1.
    ok(live.dotOrder === '-1' && ended.dotOrder === '-1',
        'reasoning end: the dot is ordered ahead of the label pseudo (head of the row)',
        live.dotOrder + ' / ' + ended.dotOrder);
    ok(errors.length === 0, 'reasoning end: no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
