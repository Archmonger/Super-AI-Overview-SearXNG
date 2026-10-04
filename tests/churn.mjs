import { open, waitDone, spyClipboard } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

const INSTR = () => {
    window.__removed = []; window.__added = 0; window.__btnAdds = 0;
    const d = document.getElementById('sxng-stream-data');
    new MutationObserver(rs => { for (const r of rs) {
        for (const n of r.addedNodes) {
            if (n.nodeType === 1 && n.classList && n.classList.contains('sxng-md-blk')) window.__added++;
            if (n.nodeType === 1 && n.classList && n.classList.contains('sxng-code-copy')) window.__btnAdds++;
            if (n.nodeType === 1 && n.querySelectorAll) window.__btnAdds += n.querySelectorAll('button.sxng-code-copy').length;
        }
        for (const n of r.removedNodes) if (n.nodeType === 1 && n.classList && n.classList.contains('sxng-md-blk')) window.__removed.push(n.textContent.slice(0, 24));
    }}).observe(d, { childList: true, subtree: true });
};
const CODE = 'Intro paragraph here.\n```json\n{\n  "a": 1\n}\n```\nAfter the block.\n- bullet one\n- bullet two\n| A | B |\n| --- | --- |\n| 1 | 2 |\nTail.';
for (const every of [3, 5, 13, 40]) {
    const { page, errors, close } = await open('light', CODE, { every, delay: 3 });
    await page.evaluate(INSTR);
    ok(await waitDone(page, 25000, 1), 'code+mix chunk=' + every + ': completed');
    const r = await page.evaluate(() => {
        const d = document.getElementById('sxng-stream-data');
        return { removed: window.__removed, added: window.__added, btnAdds: window.__btnAdds,
                 code: d.querySelectorAll('.sxng-md-code-wrap').length,
                 btns: d.querySelectorAll('button.sxng-code-copy').length,
                 lists: d.querySelectorAll('.sxng-md-list').length,
                 tables: d.querySelectorAll('table').length,
                 fences: /```/.test(d.textContent) };
    });
    ok(r.added > 0, 'code+mix chunk=' + every + ': observer saw commits (non-vacuous)', 'added=' + r.added);
    ok(r.removed.length === 0, 'code+mix chunk=' + every + ': no committed block removed', JSON.stringify(r.removed).slice(0, 120));
    ok(r.code === 1 && r.lists === 1 && r.tables === 1, 'code+mix chunk=' + every + ': one of each block, merged correctly', JSON.stringify({ c: r.code, l: r.lists, t: r.tables }));
    /* The card is committed once and then lines append into the <pre>, so exactly one
       copy button should ever be created. Anything higher means the card is being
       rebuilt per line, which is the flicker regression this file exists to prevent. */
    ok(r.btns === 1, 'code+mix chunk=' + every + ': exactly one copy button in the DOM', 'btns=' + r.btns);
    ok(r.btnAdds === 1, 'code+mix chunk=' + every + ': copy button created exactly once (no churn)', 'btnAdds=' + r.btnAdds);
    ok(!r.fences, 'code+mix chunk=' + every + ': no fence leak');
    ok(errors.length === 0, 'code+mix chunk=' + every + ': no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
console.log('\n--- multiple blocks: each button copies ITS OWN block ---');
{
    const TWO = '```json\n{"which": "ONE"}\n```\nprose between\n```python\nprint("TWO")\n```\nend';
    const { page, errors, close } = await open('light', TWO, { every: 9, delay: 2 });
    ok(await waitDone(page, 25000, 1), 'two-block case completed');
    await spyClipboard(page);
    await page.evaluate(() => document.querySelectorAll('.sxng-md-code-wrap button.sxng-code-copy')[0].click());
    await new Promise(r => setTimeout(r, 300));
    const one = await page.evaluate(() => window.__clip);
    ok(one === '{"which": "ONE"}', 'button 1 copies block 1 only', JSON.stringify(one));
    await page.evaluate(() => { window.__clip = null; document.querySelectorAll('.sxng-md-code-wrap button.sxng-code-copy')[1].click(); });
    await new Promise(r => setTimeout(r, 300));
    const two = await page.evaluate(() => window.__clip);
    ok(two === 'print("TWO")', 'button 2 copies block 2 only', JSON.stringify(two));
    const n = await page.evaluate(() => document.querySelectorAll('.sxng-md-code-wrap').length);
    ok(n === 2, 'two cards present', 'n=' + n);
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
