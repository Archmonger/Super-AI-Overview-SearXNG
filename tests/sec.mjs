import { open, waitDone } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };
const DANGER = /<(script|img|iframe|svg|object|embed)\b|<[a-z][^>]*\s(onerror|onload|onclick)\s*=/i;
const PROBE = () => {
    const d = document.getElementById('sxng-stream-data');
    const all = [d, ...d.querySelectorAll('*')];
    /* The pill's favicon and the copy button's icon are AUTHORED chrome, so they
       are excluded from the pattern-matching the same way -- and, crucially, the
       exclusion is not allowed to be silent: the probe returns how many of each
       it found and the caller asserts those counts. Without that, "zero
       dangerous elements" passes just as happily when the allowlist swallowed
       every image on the page as when an injected image was correctly refused. */
    const authoredIcon = (e) => !!e.closest('button.sxng-code-copy')
        || (e.tagName === 'IMG' && !!e.closest('.sxng-cite-icon'));
    return {
        html: (function(){ const c = d.cloneNode(true);
            c.querySelectorAll('button.sxng-code-copy').forEach(b => b.remove());
            c.querySelectorAll('.sxng-cite-icon').forEach(b => b.remove());
            return c.innerHTML; })(),
        text: d.textContent,
        code: d.querySelectorAll('.sxng-md-code-wrap').length,
        codeText: [...d.querySelectorAll('code.sxng-md-codeblock')].map(c => c.textContent).join('\n'),
        handlers: all.flatMap(e => [...e.attributes].filter(a => /^on[a-z]/i.test(a.name)).map(a => a.name + '=' + a.value)).slice(0, 8),
        badHref: [...d.querySelectorAll('a')].map(a => a.getAttribute('href') || '').filter(h => /^\s*(javascript|vbscript|data:text\/html)/i.test(h)),
        elDanger: [...d.querySelectorAll('script,iframe,img,svg,object,embed')].filter(e => !authoredIcon(e)).length,
        /* Positive controls, so the allowlist above is shown to be narrow. */
        allImgs: [...d.querySelectorAll('img')].map(i => i.getAttribute('src') || ''),
        pillImgs: [...d.querySelectorAll('.sxng-cite-icon img')].map(i => i.getAttribute('src') || ''),
        pills: d.querySelectorAll('.sxng-cite').length,
    };
};
/* The payloads, plus a real citation: an answer that cites AND is attacked is
   the shape the boundary actually has to hold. Without the [1] no pill is
   rendered inside the answer region at all, and every assertion below about
   images would be a test of nothing. */
const XSS = '## Head\n```\n<script>alert(1)<\/script>\n<img src=x onerror=alert(2)>\n[evil](javascript:alert(3))\n<svg onload=alert(4)>\n<iframe src="https://e"></iframe>\n```\nafter [1]';
for (const theme of ['light', 'dark']) {
    const { page, errors, close } = await open(theme, XSS, { every: 7, delay: 3, favicons: true });
    ok(await waitDone(page, 25000, 1), theme + ' xss fence: completed');
    const r = await page.evaluate(PROBE);
    ok(r.code === 1, theme + ' xss fence: block built', 'code=' + r.code);
    /* The control first: if the pill never rendered, "no dangerous elements"
       would be true only because the region was empty. */
    ok(r.pills === 1, theme + ' xss fence: the citation pill really rendered inside the answer region', 'pills=' + r.pills);
    ok(r.pillImgs.length === 1 && /^\/favicon_proxy\?/.test(r.pillImgs[0]),
       theme + ' xss fence: the pill shows the source favicon from the signed proxy route', JSON.stringify(r.pillImgs));
    /* The only image in the whole answer region is the one we authored. That is
       what makes the elDanger exclusion above safe rather than convenient. */
    ok(r.allImgs.length === 1, theme + ' xss fence: exactly one img in the answer region, and it is ours', JSON.stringify(r.allImgs));
    ok(r.elDanger === 0, theme + ' xss fence: zero dangerous elements rendered outside the authored chrome', 'n=' + r.elDanger);
    ok(r.handlers.length === 0, theme + ' xss fence: zero handler attributes anywhere', JSON.stringify(r.handlers));
    ok(r.badHref.length === 0, theme + ' xss fence: zero dangerous hrefs', JSON.stringify(r.badHref));
    ok(!DANGER.test(r.html), theme + ' xss fence: no unescaped dangerous markup in innerHTML');
    ok(r.codeText.includes('alert(1)') && r.codeText.includes('onerror=alert(2)'), theme + ' xss fence: payloads inert as literal text');
    ok(r.codeText.includes('[evil](javascript:alert(3))'), theme + ' xss fence: javascript: link kept as literal text');
    ok(errors.length === 0, theme + ' xss fence: no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
console.log('\n--- copy button must not be reachable as an XSS vector ---');
{
    const INJ = ['```svg', '<button onclick="alert(1)">evil</button>', '```'].join('\n');
    const { page, errors, close } = await open('light', INJ, { every: 5, delay: 1 });
    ok(await waitDone(page, 20000, 1), 'injected-button case completed');
    const r = await page.evaluate(() => {
        // Whole document: the footer's copy/regen buttons are siblings of the
        // answer container, not inside #sxng-stream-data.
        const btns = [...document.querySelectorAll('button')];
        const codeBtns = btns.filter(b => b.classList.contains('sxng-code-copy'));
        return { btnCount: btns.length,
                 withHandler: btns.filter(b => b.hasAttribute('onclick')).length,
                 codeText: [...document.querySelectorAll('code.sxng-md-codeblock')].map(c => c.textContent).join(''),
                 codeCopyBtns: codeBtns.length,
                 insideCode: btns.filter(b => b.closest('code')).length,
                 unknown: btns.filter(b => !(b.classList.contains('sxng-code-copy')
                     || b.classList.contains('sxng-btn')
                     || b.classList.contains('sxng-show-more-btn')
                     || b.classList.contains('sxng-input-submit')
                     /* The edit pencil. Recognised chrome, and it does NOT carry
                        sxng-btn -- that class brings the action row's icon size,
                        background tint and lift, none of which this control has.
                        Leaving it out here meant this suite would report the
                        pencil as an "unknown" button the moment a fixture ever
                        rendered a user bubble. */
                     || b.classList.contains('sxng-user-msg-edit'))).map(b => b.className) };
    });
    ok(r.withHandler === 0, 'no button with an inline handler made it into the DOM', 'n=' + r.withHandler);
    /* Total is asserted against the recognised chrome classes rather than a magic
       number: the show-more control appears only when the answer overflows, so a raw
       count would be fixture-dependent. Anything unrecognised would be the
       injected button escaping the code block as a live element. */
    ok(r.unknown.length === 0, 'every button on the page is known chrome; the injected one never became an element', JSON.stringify(r.unknown));
    ok(r.insideCode === 0, 'no button rendered inside a code block', 'n=' + r.insideCode);
    ok(r.codeText.includes('<button onclick="alert(1)">evil</button>'), 'injection survives as inert literal text in the code block');
    ok(r.codeCopyBtns === 1, 'exactly one code-copy button, none leaked into the code body', 'n=' + r.codeCopyBtns);
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
