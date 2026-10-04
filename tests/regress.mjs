import { open, waitDone } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };
const near = (a, b, t = 0.15) => a !== null && Math.abs(a - b) < t;
const MIX = '# Section\n## Sub\nPara one.\nPara two.\n> quoted\n| A | B |\n| :--- | ---: |\n| 1 | 2 |\n```json\n{\n  "k": "v"\n}\n```\n- one\n1. first\n---\nClosing sentence long enough to overflow the collapsed max height so the show-more control stays visible.';
const SPACE = () => {
    const d = document.getElementById('sxng-stream-data');
    const blocks = [...d.children].filter(e => e.classList && e.classList.contains('sxng-md-blk'));
    const root = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const kind = (b) => { const c = b.firstElementChild; if (!c) return 'empty';
        if (c.classList.contains('sxng-md-h')) return ([...c.classList].find(x => /^sxng-md-h-\d$/.test(x)) || 'h').replace('sxng-md-', '');
        for (const k of ['code-wrap', 'table-wrap', 'pre', 'p', 'quote', 'list', 'hr']) if (c.classList.contains('sxng-md-' + k)) return (k === 'table-wrap' || k === 'code-wrap') ? 'code_table' : k;
        return c.tagName.toLowerCase(); };
    const rows = [];
    for (let i = 1; i < blocks.length; i++) rows.push({ pair: kind(blocks[i-1]) + '->' + kind(blocks[i]),
        gap: Math.round(blocks[i].firstElementChild.getBoundingClientRect().top - blocks[i-1].firstElementChild.getBoundingClientRect().bottom) });
    return { root, blkMb: parseFloat(getComputedStyle(blocks[0]).marginBottom),
        airMt: (() => { const e = blocks.find(b => b.previousElementSibling && b.querySelector(':scope > .sxng-md-h')); return e ? parseFloat(getComputedStyle(e).marginTop) : null; })(),
        rows };
};
for (const theme of ['light', 'dark']) {
    const { page, errors, close } = await open(theme, MIX, { every: 13, delay: 2 });
    ok(await waitDone(page, 25000, 50), theme + ': answer streamed');
    const s = await page.evaluate(SPACE);
    ok(near(s.blkMb, s.root * 0.3), theme + ': block margin-bottom = 0.3rem (last round holds)', s.blkMb + '');
    ok(near(s.airMt, s.root * 1.3), theme + ': heading air = 1.3rem (last round holds)', s.airMt + '');
    // Code block adjacency must still sit in the same rhythm band as everything else.
    const codePairs = s.rows.filter(r => /code_table/.test(r.pair));
    ok(codePairs.filter(r=>/code_table->code_table|code_table->(p|list|hr|quote|table)/.test(r.pair) || /(p|list|hr|quote|table)->code_table/.test(r.pair)).length >= 2, theme + ': code block has both neighbours measured', JSON.stringify(s.rows.map(r=>r.pair)));
    ok(codePairs.every(r => r.gap >= 0 && r.gap <= 40), theme + ': code-adjacent gaps in the same band as other blocks', JSON.stringify(codePairs.map(r=>r.gap)));
    ok(s.rows.every(r => r.gap >= 0 && r.gap <= 40), theme + ': every gap in sane range', JSON.stringify(s.rows.map(r=>r.gap)));
    ok(errors.length === 0, theme + ': no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
// Bubble + composer unchanged
for (const theme of ['light', 'dark']) {
    const { page, errors, close } = await open(theme, MIX, { every: 13, delay: 2 });
    await waitDone(page, 25000, 50);
    await page.evaluate(() => { const i = document.getElementById('sxng-action-input'); i.value = 'follow up please'; i.form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true })); });
    let seen = false; const t0 = Date.now();
    while (Date.now() - t0 < 25000) { seen = await page.evaluate(() => document.querySelectorAll('.sxng-user-msg').length >= 1).catch(() => false); if (seen) break; await new Promise(r => setTimeout(r, 250)); }
    await new Promise(r => setTimeout(r, 700));
    const b = await page.evaluate(() => { const um = document.querySelector('.sxng-user-msg'); const p = document.querySelector('.sxng-md-p');
        const cs = um ? getComputedStyle(um) : null; return { present: !!um, ufs: cs ? parseFloat(cs.fontSize) : null, bfs: p ? parseFloat(getComputedStyle(p).fontSize) : null, radii: cs ? [cs.borderTopLeftRadius,cs.borderTopRightRadius,cs.borderBottomRightRadius,cs.borderBottomLeftRadius].join('|') : '' }; });
    ok(b.present, theme + ': user bubble rendered');
    ok(b.ufs !== null && Math.abs(b.ufs - b.bfs) < 0.01, theme + ': bubble font == body font (last round holds)', 'u=' + b.ufs + ' b=' + b.bfs);
    ok(b.radii === '18px|3px|18px|18px', theme + ': bubble radii unchanged', b.radii);
    ok(errors.length === 0, theme + ': no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
