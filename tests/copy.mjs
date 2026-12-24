import { open, waitDone, spyClipboard, breakSecureContext } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

const DOC = ['Intro paragraph.', '```json', '{', '  "agent": {', '    "default": "allow"   // keep [5] literal', '  }', '}', '```', 'Trailing text [5].'].join('\n');
const EXPECTED = '{\n  "agent": {\n    "default": "allow"   // keep [5] literal\n  }\n}';

const PROBE = () => {
    const wraps = [...document.querySelectorAll('.sxng-md-code-wrap')];
    return wraps.map(w => {
        const head = w.querySelector('.sxng-md-code-head');
        const btn = head ? head.querySelector('button.sxng-code-copy') : null;
        const pre = w.querySelector('pre.sxng-md-pre');
        const hs = head ? getComputedStyle(head) : null;
        const bs = btn ? getComputedStyle(btn) : null;
        const ps = pre ? getComputedStyle(pre) : null;
        return {
            hasHead: !!head, hasBtn: !!btn,
            btnType: btn ? btn.getAttribute('type') : null,
            btnLabel: btn ? (btn.getAttribute('aria-label') || '') : '',
            headLang: head ? (head.getAttribute('data-lang') || '') : '',
            wrapLang: w.getAttribute('data-lang') || '',
            // header must contain NO text nodes at all (label is generated content)
            headTextNodes: head ? [...head.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim()).length : -1,
            btnBeforePre: !!(head && pre && head.compareDocumentPosition(pre) & Node.DOCUMENT_POSITION_FOLLOWING),
            btnVisible: bs ? (bs.display !== 'none' && bs.visibility !== 'hidden') : false,
            btnBox: bs ? { w: Math.round(parseFloat(bs.width)), h: Math.round(parseFloat(bs.height)) } : null,
            headDisplay: hs ? hs.display : null,
            headBorderBottom: hs ? hs.borderBottomWidth : null,
            preOverflowX: ps ? ps.overflowX : null,
            wrapOverflow: ps ? null : null,
            preScrollbarWidth: ps ? ps.scrollbarWidth : null,
            preCanScroll: pre ? (pre.scrollWidth > pre.clientWidth) : false,
        };
    });
};

console.log('--- structure (streamed) ---');
{
    const { page, errors, close } = await open('dark', DOC, { every: 9, delay: 2 });
    ok(await waitDone(page, 25000, 20), 'stream completed');
    const r = await page.evaluate(PROBE);
    ok(r.length === 1, 'exactly one code card', 'n=' + r.length);
    const c = r[0] || {};
    ok(c.hasHead && c.hasBtn, 'header + copy button rendered');
    ok(c.btnType === 'button', 'button is type=button (cannot submit a host form)', String(c.btnType));
    ok(/copy/i.test(c.btnLabel), 'button has an accessible label', c.btnLabel);
    ok(c.headLang === 'json' && c.wrapLang === 'json', 'label carried on head and wrap', c.headLang + '/' + c.wrapLang);
    ok(c.headTextNodes === 0, 'header has NO DOM text nodes (label is generated content)', 'n=' + c.headTextNodes);
    ok(c.btnBeforePre, 'header sits above the pre');
    ok(c.btnVisible, 'button visible');
    ok(c.headDisplay === 'flex', 'header is flex', String(c.headDisplay));
    ok(c.headBorderBottom !== '0px', 'header has a separating border', String(c.headBorderBottom));
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}

console.log('\n--- copy correctness (async clipboard) ---');
{
    const { page, errors, close } = await open('light', DOC, { every: 9, delay: 2 });
    await waitDone(page, 25000, 20);
    await spyClipboard(page);
    const clicked = await page.evaluate(() => {
        const b = document.querySelector('.sxng-md-code-wrap button.sxng-code-copy');
        if (!b) return false; b.click(); return true;
    });
    ok(clicked, 'button found and clicked');
    await new Promise(r => setTimeout(r, 400));
    const got = await page.evaluate(() => window.__clip);
    ok(got === EXPECTED, 'clipboard got the code VERBATIM (indent + comment + literal [5])', JSON.stringify((got || '').slice(0, 90)));
    const icon = await page.evaluate(() => document.querySelector('.sxng-md-code-wrap button.sxng-code-copy').innerHTML);
    ok(/16\.17L4\.83/.test(icon), 'icon switched to the checkmark after copy');
    const cls = await page.evaluate(() => document.querySelector('.sxng-md-code-wrap button.sxng-code-copy').className);
    ok(/sxng-code-copy-done/.test(cls), 'done class applied', cls);
    // Wait out the reset and confirm the icon returns.
    await new Promise(r => setTimeout(r, 1900));
    const back = await page.evaluate(() => ({
        icon: document.querySelector('.sxng-md-code-wrap button.sxng-code-copy').innerHTML,
        cls: document.querySelector('.sxng-md-code-wrap button.sxng-code-copy').className,
    }));
    ok(/M16 1H4/.test(back.icon), 'icon resets to copy after the flash');
    ok(!/sxng-code-copy-done/.test(back.cls), 'done class cleared');
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}

console.log('\n--- http fallback (no secure context, no navigator.clipboard) ---');
{
    const { page, errors, close } = await open('light', DOC, { every: 9, delay: 2 });
    await waitDone(page, 25000, 20);
    await breakSecureContext(page);
    const sc = await page.evaluate(() => ({ sec: window.isSecureContext, cb: typeof navigator.clipboard }));
    ok(sc.sec === false && sc.cb === 'undefined', 'fallback conditions really are in place', JSON.stringify(sc));
    await page.evaluate(() => document.querySelector('.sxng-md-code-wrap button.sxng-code-copy').click());
    await new Promise(r => setTimeout(r, 400));
    const st = await page.evaluate(() => ({ n: window.__execCalls, txt: window.__execCopied }));
    ok(st.n >= 1, 'execCommand fallback was actually invoked', 'calls=' + st.n);
    ok(st.txt === EXPECTED, 'fallback copied the same verbatim text', JSON.stringify((st.txt || '').slice(0, 90)));
    /* legacyCopy() builds a throwaway <textarea> and must remove it. The composer
       is a textarea of its own now, so count only the throwaway: matching on the
       bare tag would report the composer as a leak, and the tempting "fix" --
       dropping the assertion -- would quietly retire the cleanup check. */
    const leftovers = await page.evaluate(() => [...document.querySelectorAll('textarea')]
        .filter(t => t.id !== 'sxng-action-input').length);
    ok(leftovers === 0, 'no throwaway textarea left behind by the copy fallback', 'n=' + leftovers);
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}

console.log('\n--- "Copy answer" must not leak header/button text ---');
{
    const { page, errors, close } = await open('light', DOC, { every: 9, delay: 2 });
    await waitDone(page, 25000, 20);
    await spyClipboard(page);
    await page.evaluate(() => document.getElementById('btn-copy').click());
    await new Promise(r => setTimeout(r, 400));
    const all = await page.evaluate(() => window.__clip || '');
    ok(!/\bjson\b/.test(all), 'copied answer contains no stray "json" label', JSON.stringify(all.slice(0, 160)));
    ok(!/Copy code/i.test(all), 'copied answer contains no button label text');
    ok(all.includes('"default": "allow"'), 'copied answer still includes the code body');
    ok(all.includes('Intro paragraph.'), 'copied answer includes the prose before');
    ok(all.includes('Trailing text'), 'copied answer includes the prose after');
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
