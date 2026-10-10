/* Citation pill: shape, truncation, hover menu, XSS, copy contract.

   Real Chrome, because every assertion here is about layout or hover state --
   line-height budget, ellipsis, 2-line clamp, overlay escaping an
   overflow:hidden ancestor -- none of which jsdom computes. The answer is
   streamed, so the badges are built by the same code path a reader sees. */
import { spyClipboard, wrap } from './harness.mjs';

let pass = 0, fail = 0;
const check = (name, ok, detail = '') => {
    if (ok) { pass++; console.log('  PASS ' + name); }
    else { fail++; console.log('  FAIL ' + name + (detail ? ' :: ' + String(detail).slice(0, 400) : '')); }
};

const A = {
    urls: [
        'https://en.wikipedia.org/wiki/Paris',
        'https://www.france.fr/en/paris',
        'https://this-is-a-very-long-subdomain-name-for-truncation-testing.example-for-ellipsis.co.uk/deep/page?utm=1',
    ],
    sources: [
        { u: 'https://en.wikipedia.org/wiki/Paris', t: 'Paris - Wikipedia', s: 'Paris is the capital and most populous city in France, with 2.1 million residents in its city proper and 12.3 million in its metropolitan area, making it the fourth-most-populous city in the European Union.', f: '/favicon_proxy?authority=en.wikipedia.org&h=aaa' },
        { u: 'https://www.france.fr/en/paris', t: 'Paris | France.fr', s: 'The City of Light: monuments, museums and the banks of the Seine.', f: '/favicon_proxy?authority=france.fr&h=bbb' },
        { u: 'https://this-is-a-very-long-subdomain-name-for-truncation-testing.example-for-ellipsis.co.uk/deep/page?utm=1', t: '', s: '', f: '' },
    ],
};

const { cardHtml } = await import('./parts.mjs');

async function withCard(answer, theme = 'light', extra = {}) {
    /* Bypass harness.open(): it hardcodes cardHtml defaults, and these tests
       need control over the injected urls/sources to assert index parity. */
    const http = await import('http');
    const puppeteer = (await import('puppeteer')).default;
    const card = cardHtml({ context: 'ctx', urls: A.urls, sources: A.sources, ...(extra.card || {}) });
    /* Same shell as every other suite: a copy of the theme variables would let
       a token rename pass here and break in the real page. */
    const html = wrap(card, theme);
    const srv = http.createServer((req, res) => {
        if (req.url.startsWith('/super-ai-overview/stream')) {
            res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
            const n = extra.every || 17;
            for (let i = 0; i < answer.length; i += n) res.write(answer.slice(i, i + n));
            res.end(); return;
        }
        if (req.url.startsWith('/favicon_proxy')) {
            /* 1x1 gif, so naturalWidth is a real signal rather than 0-by-absence. */
            res.writeHead(200, { 'Content-Type': 'image/gif', 'Cache-Control': 'no-store' });
            res.write(Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64'));
            res.end(); return;
        }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(html);
    });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
    await page.setViewport({ width: 1100, height: extra.height || 900 });
    if (extra.reducedMotion) await page.emulateMediaFeatures([{ name: 'prefers-reduced-motion', value: 'reduce' }]);
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`, { waitUntil: 'domcontentloaded' });
    return { page, errors, close: async () => { await browser.close(); srv.close(); } };
}

const waitDone = async (page, ms = 20000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
        const st = await page.evaluate(() => ({
            streaming: typeof isStreaming !== 'undefined' ? isStreaming : false,
            text: (document.getElementById('sxng-stream-data') || {}).textContent || '',
        })).catch(() => ({ streaming: true, text: '' }));
        if (!st.streaming && st.text.trim().length > 1) return st.text;
        await new Promise(r => setTimeout(r, 60));
    }
    return null;
};

const pills = (page) => page.evaluate(() => [...document.querySelectorAll('.sxng-cite')].map(n => ({
    cls: n.className,
    label: (n.querySelector('.sxng-cite-label') || {}).textContent || '',
    more: (n.querySelector('.sxng-cite-more') || {}).textContent || '',
    aria: (n.querySelector('.sxng-cite-btn') || {}).getAttribute('aria-label') || '',
    hasMenuChild: !!n.querySelector('.sxng-cite-menu'),
    raw: n.__sxng_cite_text || null,
    picked: (n.__sxng_cite ? n.__sxng_cite.picked : []).map(p => p.n),
})));

/* ------------------------------------------------------------------ badge */
console.log('\n=== BADGE SHAPE ===');
{
    const t = await withCard('Paris is the capital of France [1].', 'light');
    try {
        await waitDone(t.page);
        const p = await pills(t.page);
        check('one badge for one citation', p.length === 1, JSON.stringify(p));
        check('badge shows the domain', p[0] && p[0].label === 'en.wikipedia.org', JSON.stringify(p[0]));
        check('a lone source shows no +N', p[0] && p[0].more === '', JSON.stringify(p[0]));
        check('badge renders no numeric marker', !/\.sxng-cite[^"]*>[^<]*\[\d/.test(await t.page.evaluate(() => document.getElementById('sxng-stream-data').innerHTML)));
        check('state class records the resolved index', p[0] && p[0].cls.includes('sxng-cite-1'), p[0] && p[0].cls);
        check('payload keeps the literal markers for copy', p[0] && p[0].raw === '[1]', JSON.stringify(p[0]));
        check('aria-label names the source', p[0] && /Source: en\.wikipedia\.org/.test(p[0].aria), p[0] && p[0].aria);
    } finally { await t.close(); }
}
{
    /* THE DEGRADED PAGE -- the case the user reported as "raw RAG markdown
       bleeding into the response". When the engines return nothing, the page
       has no urls and no sources, so EVERY marker is unresolvable. This used to
       print the answer as prose studded with [1][2] [5], [7]: measured at 4.7%
       of rendered characters across 31 of 36 real answers.

       The server now also injects why (post_search's _engine_failure_reason),
       which the browser cannot know on its own. Asserting it here through a
       real render is the only way to catch the reason being computed and then
       never reaching the page -- a substitution that silently stops happening
       still produces a valid page and a valid-looking pill. */
    const t = await withCard('Pricing averages $21,549 [5], [22] per year.', 'light', {
        card: { urls: [], sources: [], citeReason: 'wikipedia: HTTP 429, google: timeout' },
    });
    try {
        await waitDone(t.page);
        const txt = await t.page.evaluate(() => document.getElementById('sxng-stream-data').textContent);
        check('degraded page shows no raw markers at all', !/\[\d/.test(txt), JSON.stringify(txt));
        check('degraded page merges the comma pair into ONE placeholder pill',
              await t.page.evaluate(() => document.querySelectorAll('.sxng-cite-unresolved').length) === 1,
              'expected exactly 1 unresolved pill');
        check('the placeholder reads as unknown, not as a domain',
              await t.page.evaluate(() => ((document.querySelector('.sxng-cite-label') || {}).textContent || '')) === 'unknown',
              'label wrong');
        const btn = await t.page.$('.sxng-cite-unresolved .sxng-cite-btn');
        await btn.hover();
        await new Promise(r => setTimeout(r, 450));
        const menu = await t.page.evaluate(() => (document.querySelector('.sxng-cite-menu') || {}).textContent || '');
        check('the menu carries the server-supplied engine reason',
              /HTTP 429/.test(menu) && /timeout/.test(menu), JSON.stringify(menu.slice(0, 180)));
        check('the reason is attributed to the search, not to the model',
              /no source was returned for this search/.test(menu), JSON.stringify(menu.slice(0, 180)));
        check('the degraded pill offers no link to follow',
              await t.page.evaluate(() => {
                  const m = document.querySelector('.sxng-cite-menu');
                  return m ? m.querySelectorAll('a').length : -1;
              }) === 0, 'anchor present');
    } finally { await t.close(); }
}
{
    /* Same degraded shape with NO recorded engine failure -- an answer replayed
       from the cache has prose and no source list, and nothing actually failed.
       The pill must then admit it does not know rather than invent a cause:
       asserting the absence is what keeps the reason string from becoming a
       guess the plugin ships to every visitor. */
    const t = await withCard('An answer replayed from cache cites [3].', 'light', {
        card: { urls: [], sources: [] },
    });
    try {
        await waitDone(t.page);
        const btn = await t.page.$('.sxng-cite-unresolved .sxng-cite-btn');
        if (btn) { await btn.hover(); await new Promise(r => setTimeout(r, 450)); }
        const menu = await t.page.evaluate(() => (document.querySelector('.sxng-cite-menu') || {}).textContent || '');
        check('with no recorded failure the menu says no source was returned',
              /no source was returned for this search/.test(menu), JSON.stringify(menu.slice(0, 160)));
        check('and invents no HTTP status', !/HTTP \d|429|rate/i.test(menu), JSON.stringify(menu.slice(0, 160)));
        check('and the raw token never reaches the page', !/__CITE_REASON__/.test(menu), 'placeholder leaked');
    } finally { await t.close(); }
}
{
    const t = await withCard('Sentence [1, 2] and adjacent [1][2] apart [3].', 'light');
    try {
        await waitDone(t.page);
        const p = await pills(t.page);
        check('comma run [1, 2] is one badge', p.length === 3, JSON.stringify(p.map(x => x.raw)));
        check('[1, 2] shows +1', p[0] && p[0].more === '+1', JSON.stringify(p[0]));
        check('[1][2] adjacent collapse into one badge', p[1] && p[1].more === '+1', JSON.stringify(p[1]));
        check('two badges not one for the adjacent pair', p.length === 3, JSON.stringify(p.map(x => x.raw)));
        check('far-apart [3] is its own badge with no count', p[2] && p[2].more === '' && p[2].label.includes('example-for-ellipsis'), JSON.stringify(p[2]));
        check('same-domain pair still counts sources (+1)', p[0] && p[0].picked.join(',') === '1,2', JSON.stringify(p[0]));
    } finally { await t.close(); }
}
{
    /* Unresolvable markers no longer print as raw "[99]"/"[0]" text -- that raw
       markup was the "broken RAG source bleeding into the response" the pill
       replaces. Each becomes one placeholder pill whose menu names the real
       cause. The valid marker still gets a real badge, and the two kinds must
       not be confused with each other. */
    const t = await withCard('Valid [1] and bogus [99] and zero [0].', 'light');
    try {
        await waitDone(t.page);
        const p = await pills(t.page);
        const txt = await t.page.evaluate(() => document.getElementById('sxng-stream-data').textContent);
        check('no raw numeric markers survive in the answer', !/\[\d/.test(txt), JSON.stringify(txt));
        check('the valid one still became a real badge', p.length === 3 && p[0].cls === 'sxng-cite sxng-cite-1'
              && p[0].label === 'en.wikipedia.org', JSON.stringify(p));
        check('the two bogus markers became unresolved pills',
              p.slice(1).every(x => /sxng-cite-unresolved/.test(x.cls)) && p[1].label === 'unknown',
              JSON.stringify(p.slice(1)));
        check('an unresolved pill is not focusable as a source link',
              await t.page.evaluate(() => !document.querySelector('.sxng-cite-unresolved a')), 'has an anchor');
        /* Hover each and confirm the menu blames the right thing: [99] is the
           model's arithmetic, not the search engines. */
        const reasons = [];
        for (const sel of ['.sxng-cite-99 .sxng-cite-btn', '.sxng-cite-x .sxng-cite-btn']) {
            const h = await t.page.$(sel);
            if (!h) { reasons.push('MISSING ' + sel); continue; }
            await h.hover();
            await new Promise(r => setTimeout(r, 420));
            reasons.push(await t.page.evaluate(() => (document.querySelector('.sxng-cite-menu') || {}).textContent || ''));
        }
        check('an out-of-range marker is blamed on the model, not on the engines',
              /matches none of them/.test(reasons[0] || '') && !/429|rate|HTTP/.test(reasons[0] || ''),
              JSON.stringify(reasons[0]));
        check('a zero index is named as an invalid reference',
              /not a valid reference/.test(reasons[1] || ''), JSON.stringify(reasons[1]));
    } finally { await t.close(); }
}

/* -------------------------------------------------------------- line box */
console.log('\n=== ONE LINE-HEIGHT BUDGET ===');
{
    const t = await withCard('A sentence that cites [1, 2] then continues normally with several more words.', 'light');
    try {
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            const b = document.querySelector('.sxng-cite-btn');
            const p = b.closest('.sxng-md-p');
            const cs = getComputedStyle(p);
            /* The line box the paragraph gives one of its own lines. */
            const lineBox = parseFloat(cs.lineHeight);
            const bb = b.getBoundingClientRect();
            const r = document.createRange();
            r.selectNodeContents(p);
            const rects = [...r.getClientRects()].filter(x => x.height > 0);
            const tallest = Math.max(...rects.map(x => x.height));
            return { lineBox, badge: bb.height, tallest, top: bb.top, pTop: p.getBoundingClientRect().top };
        });
        check('badge fits within one line-height', m.badge <= m.lineBox + 0.5, JSON.stringify(m));
        check('the paragraph line did not grow past its line-height', m.tallest <= m.lineBox * 1.35, JSON.stringify(m));
    } finally { await t.close(); }
}

/* ------------------------------------------------------------ truncation */
console.log('\n=== TRUNCATION ===');
{
    const t = await withCard('Long domain [3].', 'light');
    try {
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            const l = document.querySelector('.sxng-cite-label');
            const cs = getComputedStyle(l);
            return {
                sw: l.scrollWidth, cw: l.clientWidth,
                overflow: cs.textOverflow, wrap: cs.whiteSpace, ov: cs.overflow,
                pillW: document.querySelector('.sxng-cite-btn').getBoundingClientRect().width,
            };
        });
        check('long domain is actually clipped', m.sw > m.cw, JSON.stringify(m));
        check('ellipsis is the truncation rule', m.overflow === 'ellipsis' && m.ov === 'hidden', JSON.stringify(m));
        check('label cannot wrap', m.wrap === 'nowrap', m.wrap);
        check('pill stays bounded', m.pillW <= 14 * 16 + 24, JSON.stringify(m));
    } finally { await t.close(); }
}

/* ------------------------------------------------------------ hover menu */
console.log('\n=== HOVER MENU ===');
{
    const t = await withCard('Hover me [1, 2].', 'light');
    try {
        await waitDone(t.page);
        await t.page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 400));
        const menu = await t.page.evaluate(() => {
            const el = document.querySelector('body > .sxng-cite-menu.sxng-cite-menu-open');
            if (!el) return null;
            const cs = getComputedStyle(el);
            const items = [...el.querySelectorAll('.sxng-cite-item')].map(a => {
                const snip = a.querySelector('.sxng-cite-snip');
                const scs = snip ? getComputedStyle(snip) : {};
                return {
                    href: a.href,
                    domain: (a.querySelector('.sxng-cite-domain') || {}).textContent || '',
                    snippet: snip ? snip.textContent : '',
                    clamp: scs.webkitLineClamp || scs['-webkit-line-clamp'] || '',
                    display: scs.display,
                    lines: snip ? Math.round(snip.getBoundingClientRect().height / (parseFloat(scs.fontSize) * 1.45)) : 0,
                    fav: !!a.querySelector('.sxng-cite-fav img'),
                };
            });
            return { visible: cs.visibility, opacity: cs.opacity, pos: cs.position, items, n: items.length };
        });
        check('menu opens on hover', !!menu && menu.visible === 'visible' && menu.opacity === '1', JSON.stringify(menu));
        check('menu is a body-level fixed overlay', !!menu && menu.pos === 'fixed', menu && menu.pos);
        check('menu lists every source', !!menu && menu.n === 2, JSON.stringify(menu));
        check('row shows the source title', !!menu && menu.items[0].domain === 'Paris - Wikipedia', JSON.stringify(menu.items[0]));
        check('row carries the snippet', !!menu && /most populous city/.test(menu.items[0].snippet), JSON.stringify(menu.items[0]));
        check('snippet clamped to two lines', !!menu && menu.items[0].clamp === '2', JSON.stringify(menu.items[0]));
        check('clamped snippet renders <= 2 lines', !!menu && menu.items[0].lines <= 2, JSON.stringify(menu.items[0]));
        check('row links to the source', !!menu && menu.items[0].href === A.urls[0], menu && menu.items[0].href);
        check('favicon is an img from the proxy', !!menu && menu.items[0].fav === true, JSON.stringify(menu.items[0]));
    } finally { await t.close(); }
}
{
    /* Title missing -> hostname fallback; no favicon -> letter avatar. */
    const t = await withCard('Bare source [3].', 'light');
    try {
        await waitDone(t.page);
        await t.page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 400));
        const r = await t.page.evaluate(() => {
            const a = document.querySelector('body > .sxng-cite-menu .sxng-cite-item');
            return a && {
                domain: (a.querySelector('.sxng-cite-domain') || {}).textContent || '',
                initial: (a.querySelector('.sxng-cite-fav-initial') || {}).textContent || '',
                img: !!a.querySelector('img'),
                snip: !!a.querySelector('.sxng-cite-snip'),
            };
        });
        check('missing title falls back to the hostname', r && /example-for-ellipsis/.test(r.domain), JSON.stringify(r));
        check('missing favicon renders a letter avatar', r && r.initial === 'T' && !r.img, JSON.stringify(r));
        check('empty snippet adds no row element', r && r.snip === false, JSON.stringify(r));
    } finally { await t.close(); }
}
{
    const t = await withCard('Dismiss [1].', 'light');
    try {
        await waitDone(t.page);
        await t.page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 350));
        check('opened before dismissal', await t.page.evaluate(() => !!document.querySelector('.sxng-cite-menu.sxng-cite-menu-open')));
        await t.page.keyboard.press('Escape');
        await new Promise(r => setTimeout(r, 250));
        check('Escape closes the menu', !(await t.page.evaluate(() => !!document.querySelector('.sxng-cite-menu.sxng-cite-menu-open'))));
        await t.page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 350));
        await t.page.mouse.click(5, 5);
        await new Promise(r => setTimeout(r, 250));
        check('a click elsewhere closes the menu', !(await t.page.evaluate(() => !!document.querySelector('.sxng-cite-menu.sxng-cite-menu-open'))));
        await t.page.focus('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 300));
        check('keyboard focus opens the menu', await t.page.evaluate(() => !!document.querySelector('.sxng-cite-menu.sxng-cite-menu-open')));
        const rows = await t.page.evaluate(() => [...document.querySelectorAll('.sxng-cite-menu a')].every(a => a.tabIndex >= 0));
        check('menu rows are reachable by Tab', rows);
    } finally { await t.close(); }
}

/* ------------------------------------------------- scrolling the menu itself

   A menu with many sources is taller than its max-height, so it gets its own
   scrollbar -- and scrolling it used to close it. The dismiss listener is bound
   on window in the capture phase, which is the only way to learn that a NESTED
   scroller moved (element scroll events do not bubble), and that same binding
   makes the menu's own scroll look like the page moved under it.

   Each assertion therefore checks the scroll really happened before judging
   whether the menu survived: asserting "still open" on a menu that never
   scrolled proves nothing, and asserting "scrolled" after a previous block
   already scrolled it proves nothing either. Scrollbar dragging is deliberately
   NOT covered: a positive control showed a CDP mouse drag cannot move a native
   scrollbar in headless Chrome at all (it leaves a plain overflow div at
   scrollTop 0), so such a test could only ever pass vacuously. Wheel and
   keyboard are the paths a reader actually uses, and both dispatch real scroll
   events. */
const MANY = { urls: [], sources: [] };
for (let i = 1; i <= 7; i++) {
    const u = `https://source-${i}.example.com/article/${i}`;
    MANY.urls.push(u);
    MANY.sources.push({
        u, t: `Source ${i}: a title long enough to wrap realistically`,
        s: `Snippet ${i}. Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore. `,
        f: `/favicon_proxy?authority=source-${i}.example.com&h=h${i}`,
    });
}
{
    const t = await withCard('Seven sources [1, 2, 3, 4, 5, 6, 7].', 'light', { card: MANY });
    try {
        await waitDone(t.page);
        const state = () => t.page.evaluate(() => {
            const el = document.querySelector('body > .sxng-cite-menu');
            if (!el) return { present: false };
            const rows = [...el.querySelectorAll('.sxng-cite-item, .sxng-cite-item-unknown')];
            const last = rows[rows.length - 1];
            const mr = el.getBoundingClientRect();
            const rr = last ? last.getBoundingClientRect() : null;
            return {
                open: el.classList.contains('sxng-cite-menu-open'),
                scrollTop: Math.round(el.scrollTop),
                /* Overflow available to the reader, measured not assumed: without
                   this a short menu would make every scroll assertion below pass
                   while being unscrollable. */
                scrollable: el.scrollHeight - el.clientHeight,
                rows: rows.length,
                lastVisible: rr ? (rr.top < mr.bottom - 1 && rr.bottom > mr.top + 1) : null,
            };
        });
        /* Re-zero between paths: inheriting a scrollTop from the previous path
           would make "it scrolled" true whatever the path under test did. */
        const rezero = () => t.page.evaluate(() => {
            const el = document.querySelector('.sxng-cite-menu');
            if (el) el.scrollTop = 0;
        });
        /* Park the pointer away before every hover: pointerover only fires when
           the pointer actually travels onto the badge, so hovering a badge that
           has not moved dispatches nothing and the menu silently never opens. */
        const park = async () => {
            await t.page.mouse.move(5, 5);
            await new Promise(r => setTimeout(r, 250));
        };
        const open7 = async () => {
            await park();
            await t.page.hover('.sxng-cite-btn');
            await new Promise(r => setTimeout(r, 350));
            await rezero();
            const st = await state();
            check('the 7-source menu opens', st.open === true, JSON.stringify(st));
            check('it lists all 7 sources', st.rows === 7, JSON.stringify(st));
            check('it overflows, so the scroll region is real', st.scrollable > 20, JSON.stringify(st));
            check('the last source starts out of view', st.lastVisible === false, JSON.stringify(st));
            return st;
        };

        /* --- wheel, the common path --- */
        await open7();
        const mid = await t.page.evaluate(() => {
            const r = document.querySelector('.sxng-cite-menu').getBoundingClientRect();
            return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        });
        await t.page.mouse.move(mid.x, mid.y);
        await new Promise(r => setTimeout(r, 120));
        await t.page.mouse.wheel({ deltaY: 45 });
        await new Promise(r => setTimeout(r, 400));
        let st = await state();
        check('the wheel really scrolled the menu', st.scrollTop > 0, 'scrollTop=' + st.scrollTop);
        check('scrolling the menu keeps it open', st.open === true, JSON.stringify(st));

        /* --- keyboard, which reaches the menu through the rows --- */
        await rezero();
        const focused = await t.page.evaluate(() => {
            const el = document.querySelector('.sxng-cite-menu');
            el.setAttribute('tabindex', '-1');
            el.focus();
            return document.activeElement === el;
        });
        check('the menu can take focus', focused === true, String(focused));
        await t.page.keyboard.press('PageDown');
        await new Promise(r => setTimeout(r, 400));
        st = await state();
        check('PageDown really scrolled the menu', st.scrollTop > 0, 'scrollTop=' + st.scrollTop);
        check('keyboard scrolling keeps it open', st.open === true, JSON.stringify(st));
        check('the last source becomes reachable', st.lastVisible === true, JSON.stringify(st));
    } finally { await t.close(); }
}
{
    /* The other half of the rule: the exemption is for the menu alone. Closing
       on scroll exists because the badge moves and the fixed overlay does not,
       so any OTHER scroller that moves must still dismiss it -- otherwise the
       fix would just be "never close", and the menu would sit detached from its
       pill in the middle of the page. */
    const t = await withCard('Scroll away [1, 2].', 'light', { card: MANY });
    try {
        await waitDone(t.page);
        await t.page.evaluate(() => {
            const d = document.createElement('div');
            d.style.height = '2400px';
            d.id = 'sxng-tall-page';
            document.body.appendChild(d);
            const w = document.createElement('div');
            w.id = 'sxng-other-scroller';
            w.style.cssText = 'height:120px;overflow-y:scroll;width:200px';
            w.innerHTML = '<div style="height:900px">tall</div>';
            document.body.appendChild(w);
        });
        const isOpen = () => t.page.evaluate(() => {
            const el = document.querySelector('body > .sxng-cite-menu');
            return !!el && el.classList.contains('sxng-cite-menu-open');
        });
        /* Same reason as open7 above: the pointer must travel for pointerover. */
        const park = async () => {
            await t.page.mouse.move(5, 5);
            await new Promise(r => setTimeout(r, 250));
        };
        await park();
        await t.page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 350));
        check('opened before the page scroll', await isOpen());
        await t.page.evaluate(() => window.scrollBy(0, 120));
        await new Promise(r => setTimeout(r, 300));
        check('scrolling the PAGE still closes the menu', !(await isOpen()));

        await t.page.evaluate(() => window.scrollTo(0, 0));
        await park();
        await t.page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 350));
        check('opened before the unrelated scroll', await isOpen());
        await t.page.evaluate(() => { document.getElementById('sxng-other-scroller').scrollTop = 200; });
        await new Promise(r => setTimeout(r, 300));
        check('an UNRELATED nested scroller still closes the menu', !(await isOpen()));
    } finally { await t.close(); }
}

/* ----------------------------------------------- overlay vs clipping box */
console.log('\n=== NOT CLIPPED BY THE COLLAPSED BOX ===');
{
    const long = Array.from({ length: 40 }, (_, i) => 'Filler sentence number ' + i + ' keeps the answer long [1].').join(' ');
    const t = await withCard(long, 'light');
    try {
        await waitDone(t.page);
        const f = await t.page.evaluate(() => {
            const w = document.getElementById('sxng-answer-wrap');
            return { collapsed: w.classList.contains('sxng-collapsed'), overflow: getComputedStyle(w).overflow, maxH: getComputedStyle(w).maxHeight };
        });
        check('the answer really is collapsed (overflow:hidden)', f.collapsed && f.overflow === 'hidden', JSON.stringify(f));
        /* Force a citation into the visible area, then require the whole menu
           to be on screen: if it were a child of the pill it would be cut. */
        await t.page.evaluate(() => {
            const w = document.getElementById('sxng-answer-wrap');
            w.classList.remove('sxng-collapsed');
            const el = [...document.querySelectorAll('.sxng-cite')].pop();
            if (el) el.scrollIntoView({ block: 'center' });
        });
        await new Promise(r => setTimeout(r, 250));
        /* Last badge in document order, addressed by index rather than
           :last-of-type -- that pseudo-class matches per parent, and each badge
           is the only .sxng-cite inside its own paragraph. */
        const lastIdx = (await t.page.evaluate(() => document.querySelectorAll('.sxng-cite').length)) - 1;
        check('the long answer really produced badges', lastIdx >= 0);
        await t.page.hover((await t.page.evaluate((i) => {
            const list = document.querySelectorAll('.sxng-cite');
            const el = list[i];
            el.setAttribute('data-cite-probe', '1');
            return '.sxng-cite[data-cite-probe="1"] .sxng-cite-btn';
        }, lastIdx)));
        await new Promise(r => setTimeout(r, 400));
        const vis = await t.page.evaluate(() => {
            const el = document.querySelector('.sxng-cite-menu.sxng-cite-menu-open');
            if (!el) return null;
            const b = el.getBoundingClientRect();
            return { top: b.top, bottom: b.bottom, h: b.height, vh: window.innerHeight, inBody: el.parentElement === document.body };
        });
        check('menu is a direct child of body', !!vis && vis.inBody, JSON.stringify(vis));
        check('menu fully inside the viewport', !!vis && vis.top >= 0 && vis.bottom <= vis.vh + 1 && vis.h > 40, JSON.stringify(vis));
    } finally { await t.close(); }
}
{
    /* Near the bottom of the viewport the menu must flip above. */
    const t = await withCard('Cite at the bottom [1, 2].', 'light', { height: 260 });
    try {
        await waitDone(t.page);
        await t.page.evaluate(() => {
            const el = document.querySelector('.sxng-cite');
            el.style.position = 'fixed'; el.style.bottom = '4px'; el.style.left = '10px'; el.style.top = 'auto';
        });
        await t.page.hover('.sxng-cite .sxng-cite-btn');
        await new Promise(r => setTimeout(r, 400));
        const r = await t.page.evaluate(() => {
            const el = document.querySelector('.sxng-cite-menu.sxng-cite-menu-open');
            if (!el) return null;
            const b = el.getBoundingClientRect(); const a = document.querySelector('.sxng-cite').getBoundingClientRect();
            return { menuBottom: b.bottom, menuTop: b.top, anchorTop: a.top, vh: window.innerHeight };
        });
        check('menu flips above when it would overflow the bottom', !!r && r.menuTop < r.anchorTop && r.menuBottom <= r.vh, JSON.stringify(r));
    } finally { await t.close(); }
}

/* ----------------------------------------------------------- XSS surface */
console.log('\n=== XSS ===');
{
    /* Metadata reaches the DOM as textContent, but prove it: no live handler,
       no injected element, no javascript: navigation. */
    const evil = [
        { u: 'https://evil.example/x', t: '<img src=x onerror=alert(1)>', s: '<script>alert(2)</script><svg onload=alert(3)>', f: 'javascript:alert(4)' },
        { u: 'javascript:alert(5)', t: 'j', s: 'j', f: '' },
    ];
    const http = await import('http');
    const puppeteer = (await import('puppeteer')).default;
    const card = cardHtml({ context: 'ctx', urls: [evil[0].u, evil[1].u], sources: evil });
    const html = wrap(card, 'light');
    const srv = http.createServer((req, res) => {
        if (req.url.startsWith('/super-ai-overview/stream')) { res.writeHead(200, { 'Content-Type': 'text/event-stream' }); res.write('Poison [1] and [2].'); res.end(); return; }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); res.end(html);
    });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    const fired = [];
    page.on('dialog', d => { fired.push(d.message()); d.dismiss(); });
    page.on('pageerror', e => fired.push('err:' + e.message));
    await page.setViewport({ width: 1100, height: 900 });
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`, { waitUntil: 'domcontentloaded' });
    try {
        await waitDone(page);
        await page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 450));
        check('no dialog fired from poisoned metadata', fired.length === 0, JSON.stringify(fired));
        const r = await page.evaluate(() => {
            const menu = document.querySelector('.sxng-cite-menu');
            const all = menu ? menu.innerHTML : '';
            return {
                realImg: menu ? menu.querySelectorAll('img').length : -1,
                realSvg: menu ? menu.querySelectorAll('svg').length : -1,
                jsHref: [...(menu ? menu.querySelectorAll('a') : [])].filter(a => /^javascript:/i.test(a.getAttribute('href'))).length,
                handlers: (all.match(/onerror=|onload=|onclick=/g) || []).length,
                textShown: menu ? menu.textContent : '',
            };
        });
        check('no injected img/svg', r.realImg === 0 && r.realSvg === 0, JSON.stringify(r));
        check('no javascript: href survives', r.jsHref === 0, JSON.stringify(r));
        check('markup renders as inert text', /<img src=x onerror=alert\(1\)>/.test(r.textShown), JSON.stringify(r.textShown.slice(0, 120)));
        /* A javascript: url as the *citation target* must never become a link. It
           now renders as an unresolved pill rather than literal "[2]" -- the
           security property is unchanged (still no href anywhere), and the reader
           is told the recorded address is not a web link instead of seeing markup.

           Hovering second is deliberate and load-bearing: the menu is ONE
           body-level overlay shared by every badge, so whoever hovered last owns
           its contents. Reading it after this hover would return the unresolved
           row and quietly drop every poisoned-metadata assertion above; reading it
           before would return the poison and drop the reason text. */
        const unresolvedBtn = await page.$('.sxng-cite-unresolved .sxng-cite-btn');
        if (unresolvedBtn) {
            await unresolvedBtn.hover();
            await new Promise(r => setTimeout(r, 450));
        }
        const jsPill = await page.evaluate(() => {
            const n = document.querySelector('.sxng-cite-unresolved');
            if (!n) return null;
            const menu = document.querySelector('.sxng-cite-menu');
            return { cls: n.className, text: document.getElementById('sxng-stream-data').textContent,
                     menuText: menu ? menu.textContent : '',
                     anchors: menu ? menu.querySelectorAll('a').length : -1,
                     raw: n.__sxng_cite_text };
        });
        check('the unresolvable javascript: index became an unresolved pill, not raw text',
              !!jsPill && !jsPill.text.includes('[2]') && /sxng-cite-unresolved/.test(jsPill.cls),
              JSON.stringify(jsPill));
        check('its menu says the recorded address is not a web link',
              !!jsPill && /is not a web link/.test(jsPill.menuText), JSON.stringify(jsPill && jsPill.menuText));
        check('its menu offers no anchor to follow', !!jsPill && jsPill.anchors === 0, JSON.stringify(jsPill));
        check('the javascript: marker still round-trips for copy',
              !!jsPill && jsPill.raw === '[2]', JSON.stringify(jsPill && jsPill.raw));
    } finally { await browser.close(); srv.close(); }
}

/* ---------------------------------------------------------- copy contract */
console.log('\n=== COPY ANSWER ===');
{
    const t = await withCard('Paris [1] is lovely and France [1, 2] too.', 'light');
    try {
        await waitDone(t.page);
        await spyClipboard(t.page);
        /* The card's copy control is #btn-copy (see the card markup); an earlier
           guess at a class selector failed to match and silently skipped the
           whole contract. */
        await t.page.click('#btn-copy');
        await new Promise(r => setTimeout(r, 400));
        const clip = await t.page.evaluate(() => window.__clip);
        const domText = 'clip=' + JSON.stringify(clip);
        check('clipboard holds the literal markers, not the badge', typeof clip === 'string' && clip.includes('[1]') && clip.includes('[1, 2]'), String(clip) + ' / ' + domText);
        check('clipboard has no chrome from the badge', typeof clip === 'string' && !/\+\d/.test(clip) && !/en\.wikipedia\.org/.test(clip), String(clip));
        check('clipboard keeps the prose intact', typeof clip === 'string' && clip.includes('Paris') && clip.includes('lovely'), String(clip));
    } finally { await t.close(); }
}

/* --------------------------------------------------------------- theming */
console.log('\n=== THEME TOKENS ===');
for (const theme of ['light', 'dark']) {
    const t = await withCard('Themed [1, 2].', theme);
    try {
        await waitDone(t.page);
        await t.page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 350));
        const c = await t.page.evaluate(() => {
            const b = document.querySelector('.sxng-cite-btn');
            const m = document.querySelector('.sxng-cite-menu.sxng-cite-menu-open');
            const cs = getComputedStyle(b), ms = getComputedStyle(m);
            return { bg: cs.backgroundColor, fg: cs.color, br: cs.borderRadius, menuBg: ms.backgroundColor, border: ms.borderColor, font: cs.fontFamily };
        });
        check(theme + ': badge is a real pill', /px$/.test(c.br) && parseFloat(c.br) >= 8, JSON.stringify(c));
        check(theme + ': badge has a distinct background', /rgba?\(/.test(c.bg) && c.bg !== 'rgba(0, 0, 0, 0)', JSON.stringify(c));
        check(theme + ': menu has its own surface', /rgba?\(/.test(c.menuBg), JSON.stringify(c));
        check(theme + ': menu border resolves', /rgba?\(/.test(c.border), JSON.stringify(c));
        check(theme + ': menu inherits the page font', !/monospace/.test(c.font), c.font);
    } finally { await t.close(); }
}
{
    /* Contrast: the badge must not be the same colour as the page. */
    const t = await withCard('Contrast [1].', 'dark');
    try {
        await waitDone(t.page);
        const r = await t.page.evaluate(() => {
            const b = getComputedStyle(document.querySelector('.sxng-cite-btn'));
            const p = getComputedStyle(document.querySelector('.sxng-md-p'));
            const m = getComputedStyle(document.querySelector('.sxng-cite-label'));
            return { badge: b.backgroundColor, label: m.color, page: getComputedStyle(document.body).backgroundColor, para: p.color };
        });
        check('dark: label is legible against the badge', r.label !== r.badge && r.label !== 'rgba(0, 0, 0, 0)', JSON.stringify(r));
        check('dark: badge differs from the page', r.badge !== r.page, JSON.stringify(r));
    } finally { await t.close(); }
}

/* ------------------------------------------------------- reduced motion */
console.log('\n=== REDUCED MOTION ===');
{
    const t = await withCard('Calm [1, 2].', 'light', { reducedMotion: true });
    try {
        await waitDone(t.page);
        await t.page.hover('.sxng-cite-btn');
        await new Promise(r => setTimeout(r, 350));
        const r = await t.page.evaluate(() => {
            const el = document.querySelector('.sxng-cite-menu.sxng-cite-menu-open');
            const b = document.querySelector('.sxng-cite-btn');
            return { open: !!el, vis: el ? getComputedStyle(el).visibility : 'none', btnAnim: getComputedStyle(b).animationName };
        });
        check('menu still opens with reduced motion', r.open && r.vis === 'visible', JSON.stringify(r));
        check('no animation runs', r.btnAnim === 'none', r.btnAnim);
    } finally { await t.close(); }
}

/* --------------------------------------------------- streaming integrity */
console.log('\n=== STREAMING ===');
{
    const answer = 'Paris [1] is the capital of France [1, 2] and a city [3] with history.';
    for (const every of [1, 5, 60]) {
        const t = await withCard(answer, 'light', { every });
        try {
            await waitDone(t.page);
            const r = await t.page.evaluate(() => ({
                text: document.getElementById('sxng-stream-data').textContent,
                pills: [...document.querySelectorAll('.sxng-cite')].map(n => n.__sxng_cite_text),
                dupes: document.querySelectorAll('.sxng-cite').length,
            }));
            check('chunk=' + every + ': every word survives', r.text.includes('capital of France') && r.text.includes('with history'), JSON.stringify(r.text));
            check('chunk=' + every + ': no doubled badge', r.dupes === 3, JSON.stringify(r.pills));
            check('chunk=' + every + ': markers preserved exactly', r.pills.join('|') === '[1]|[1, 2]|[3]', JSON.stringify(r.pills));
            check('chunk=' + every + ': no numeric leak into text', !/\[\d/.test(r.text), JSON.stringify(r.text));
            check('chunk=' + every + ': no page errors', t.errors.length === 0, JSON.stringify(t.errors));
        } finally { await t.close(); }
    }
}
{
    /* A marker split across chunk boundaries must not flash as literal text
       and must still land as one badge. */
    const t = await withCard('Boundary cite [1] end.', 'light', { every: 3 });
    try {
        const text = await waitDone(t.page);
        const r = await t.page.evaluate(() => ({
            pills: document.querySelectorAll('.sxng-cite').length,
            text: document.getElementById('sxng-stream-data').textContent,
        }));
        check('split marker becomes exactly one badge', r.pills === 1, JSON.stringify(r));
        check('split marker leaves no literal digits', !/\[\d/.test(r.text), JSON.stringify(r.text));
    } finally { await t.close(); }
}

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
