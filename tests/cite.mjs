/* Citation pill: shape, truncation, hover menu, XSS, copy contract.

   Real Chrome, because every assertion here is about layout or hover state --
   line-height budget, ellipsis, 2-line clamp, overlay escaping an
   overflow:hidden ancestor -- none of which jsdom computes. The answer is
   streamed, so the badges are built by the same code path a reader sees. */
import { spyClipboard, wrap } from './harness.mjs';
import { JSDOM } from 'jsdom';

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

const { cardHtml, ICSS, HELPER } = await import('./parts.mjs');

async function withCard(answer, theme = 'light', extra = {}) {
    /* Bypass harness.open(): it hardcodes cardHtml defaults, and these tests
       need control over the injected urls/sources to assert index parity. */
    const http = await import('http');
    const puppeteer = (await import('puppeteer')).default;
    const card = cardHtml({ context: 'ctx', urls: A.urls, sources: A.sources, ...(extra.card || {}) });
    /* Same shell as every other suite: a copy of the theme variables would let
       a token rename pass here and break in the real page. */
    const html = wrap(card, theme);
    /* Every request the page makes, so a test can assert an icon was NOT
       requested. A pill whose source has no host must not fire a proxy lookup
       per marker, and asserting "no <img> element" alone would not catch code
       that sets src and lets the request die at the server. */
    const reqs = [];
    const srv = http.createServer((req, res) => {
        reqs.push(req.url);
        if (req.url.startsWith('/super-ai-overview/stream')) {
            res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
            const n = extra.every || 17;
            for (let i = 0; i < answer.length; i += n) res.write(answer.slice(i, i + n));
            res.end(); return;
        }
        if (req.url.startsWith('/favicon_proxy')) {
            /* A 48x48 RED icon, and the size matters as much as the colour.

               Colour: naturalWidth 1 only proves an image decoded. A probe that
               trusted that reported "the image is present" while a malformed
               payload rendered transparent and the disc showed the placeholder
               instead -- so the suite samples the disc and asserts the icon's own
               colour arrived, which is what caught opacity fading favicons grey.

               Size: the first version served 1x1 and every geometry assertion
               passed, because an icon with no intrinsic size cannot push the box.
               Real favicons are 32/48/64, and the in-flow <img> gave the disc a
               content width of 48, aspect-ratio made it square, and the PILL grew
               to 50px on a 23px line -- the exact defect the component exists not
               to have. A fixture smaller than the thing it imitates is not a
               fixture, it is an alibi. */
            res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'no-store' });
            res.end('<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48">'
                  + '<rect width="48" height="48" fill="#ff0000"/></svg>');
            return;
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
    return { page, errors, reqs, close: async () => { await browser.close(); srv.close(); } };
}

/* Read the colour a disc actually paints, by screenshotting its own clip and
   letting the page decode that PNG on a canvas. No new dependency, and it is
   the colour a human sees -- which is the only thing that ever caught the
   opacity bug, since every computed-style reading looked perfectly correct.

   Two traps this is written around:

   * The pill must NOT be hovered while its disc is sampled. :hover re-tints the
     pill background, and under a semi-transparent placeholder that tint moves
     the sample enough that "red icon" and "no icon" came back identical.
   * naturalWidth is not proof an icon painted. A malformed image decodes to
     nothing at all (or, with hand-written GIF bytes, to a transparent pixel
     index outside the colour table) while still reporting naturalWidth 1 -- so
     sampleIcon() checks the served icon's own colour first and refuses to
     continue if the fixture itself is broken. */
const sampleDisc = async (page, nth) => {
    const box = await page.evaluate((k) => {
        const el = [...document.querySelectorAll('.sxng-cite-icon')][k];
        if (!el) return null;
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        return { x: r.x, y: r.y, width: r.width, height: r.height, opacity: cs.opacity };
    }, nth);
    if (!box) return null;
    /* A degenerate box is a FAILURE, not a crash. page.screenshot throws
       "'width' in 'clip' must be positive" on a zero-size clip, which aborts the
       whole suite before the groups below it ever run -- so a mutant that
       collapses the disc (align-self:flex-start leaves aspect-ratio with no
       height basis) reported as a Node stack trace instead of a FAIL line, and
       every later group looked green when it had simply never executed. */
    if (!(box.width > 0 && box.height > 0)) return { centre: null, ...box };
    const shot = await page.screenshot({ clip: box, type: 'png' });
    const centre = await page.evaluate(async (b64) => {
        const img = new Image();
        await new Promise((res, rej) => { img.onload = res; img.onerror = rej; img.src = 'data:image/png;base64,' + b64; });
        const c = document.createElement('canvas');
        c.width = img.width; c.height = img.height;
        const ctx = c.getContext('2d', { willReadFrequently: true });
        ctx.drawImage(img, 0, 0);
        /* Centre, away from the antialiased circle edge. */
        const d = ctx.getImageData(Math.floor(img.width / 2), Math.floor(img.height / 2), 1, 1).data;
        return [d[0], d[1], d[2]];
    }, Buffer.from(shot).toString('base64'));
    return { centre, ...box };
};

/* What the fixture serves must BE red, or the assertions below are measuring
   the placeholder and calling it an icon. */
const assertIconIsRed = (page) => page.evaluate(async () => {
    const img = document.querySelector('.sxng-cite-icon img');
    if (!img) return { ok: false, why: 'no img element' };
    if (!img.complete || !img.currentSrc) return { ok: false, why: 'not loaded', src: img.getAttribute('src') };
    const probe = new Image();
    await new Promise((res, rej) => { probe.onload = res; probe.onerror = rej; probe.src = img.currentSrc; });
    const c = document.createElement('canvas');
    c.width = 1; c.height = 1;
    const ctx = c.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(probe, 0, 0, 1, 1);
    const d = ctx.getImageData(0, 0, 1, 1).data;
    return { ok: d[0] > 200 && d[1] < 60 && d[2] < 60 && d[3] > 200, painted: [d[0], d[1], d[2], d[3]] };
});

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

/* ------------------------------------------------- THE FAVICON DISC
   The design: the pill's own left cap is the clip. A 999px radius on a pill of
   height H IS a semicircle of radius H/2, so a disc of the pill's full inner
   height, flush against the inside of the left border, is CONCENTRIC with that
   cap -- which is what makes it read as the pill clipping the image into a
   circle. Every number below is that claim, measured rather than eyeballed.

   Tolerances are 0.1px, not 1px, because these are exact equalities by
   construction (stretch + a margin that cancels the padding), not approximations
   a browser might miss by a hair. The padding box is computed from the float
   border widths, NOT clientHeight: that rounds to an integer (17 where the true
   value is 16.72), which would let a 0.3px geometry error pass and then fail
   confusingly on someone else's display scale. */
console.log('\n=== FAVICON DISC: THE PILL CAP IS THE CLIP ===');
{
    const t = await withCard('Paris is the capital of France [1].', 'light');
    try {
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            const btn = document.querySelector('.sxng-cite-btn');
            const icon = btn.querySelector('.sxng-cite-icon');
            const p = btn.closest('.sxng-md-p') || btn.parentElement;
            const br = btn.getBoundingClientRect();
            const bcs = getComputedStyle(btn);
            const bw = parseFloat(bcs.borderLeftWidth), bt = parseFloat(bcs.borderTopWidth);
            const out = {
                hasIcon: !!icon,
                padBoxH: +(br.height - 2 * bt).toFixed(2),
                padBoxLeft: +(br.left + bw).toFixed(2),
                pillRight: +(br.left + br.width - bw).toFixed(2),
                pillBottom: +(br.top + br.height - bt).toFixed(2),
                pillOverflow: bcs.overflow,
                lineBox: parseFloat(getComputedStyle(p).lineHeight),
                pillH: +br.height.toFixed(2),
            };
            if (icon) {
                const ir = icon.getBoundingClientRect();
                const ics = getComputedStyle(icon);
                const img = icon.querySelector('img');
                Object.assign(out, {
                    w: +ir.width.toFixed(2), h: +ir.height.toFixed(2),
                    insetLeft: +(ir.left - (br.left + bw)).toFixed(2),
                    insetTop: +(ir.top - (br.top + bt)).toFixed(2),
                    insetRight: +((br.left + br.width - bw) - (ir.left + ir.width)).toFixed(2),
                    insetBottom: +((br.top + br.height - bt) - (ir.top + ir.height)).toFixed(2),
                    radius: ics.borderRadius, iconOverflow: ics.overflow,
                    alignSelf: ics.alignSelf, aspect: ics.aspectRatio,
                    img: !!img, natural: img ? img.naturalWidth : -1,
                    /* The disc must sit BESIDE the label, not under it. */
                    gapToLabel: +(btn.querySelector('.sxng-cite-label').getBoundingClientRect().left - ir.right).toFixed(2),
                });
            }
            return out;
        });
        console.log('    measured: ' + JSON.stringify(m));
        check('the pill has a favicon disc', m.hasIcon);
        check('disc spans the pill\'s full inner height', Math.abs(m.h - m.padBoxH) <= 0.1, `disc=${m.h} padBox=${m.padBoxH}`);
        check('disc starts at the left border', Math.abs(m.insetLeft) <= 0.1, JSON.stringify(m));
        check('disc is flush with the top and bottom of the padding box',
              Math.abs(m.insetTop) <= 0.1 && Math.abs(m.insetBottom) <= 0.1, JSON.stringify(m));
        check('disc is a square, so its 50% radius is a circle', Math.abs(m.w - m.h) <= 0.1, `w=${m.w} h=${m.h}`);
        check('disc clips its own image', m.iconOverflow === 'hidden' && /50%/.test(m.radius), JSON.stringify(m));
        check('the disc is sized by the pill, not by a hardcoded number',
              m.alignSelf === 'stretch' && /^1(\s*\/\s*1)?$/.test(m.aspect), JSON.stringify(m));
        /* naturalWidth is the fixture's own size (48), NOT 1: it must be a REAL
           icon size or the assertion below cannot see the bug it exists for --
           an in-flow <img> sizes the disc from its content, and a 1x1 fixture
           hides that completely. */
        check('a real image decoded from the signed proxy route', m.img === true && m.natural === 48, JSON.stringify(m));
        check('the PILL is not a scroll container (that would move it in the line box)',
              m.pillOverflow === 'visible', m.pillOverflow);
        check('disc does not overlap the label', m.gapToLabel >= 0, 'gap=' + m.gapToLabel);
        check('still one line-height tall', m.pillH <= m.lineBox + 0.5, JSON.stringify(m));
    } finally { await t.close(); }
}
{
    /* NO FAVICON -- the placeholder. Must re-use the glyph's own background
       rather than invent a colour, and must keep the same geometry: an empty
       tinted circle in exactly the place the icon goes is what the pill looked
       like before favicons, and it is what makes a missing icon look intentional
       rather than broken. */
    const t = await withCard('A source with no icon [3].', 'light');
    try {
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            const btn = document.querySelector('.sxng-cite-btn');
            const icon = btn.querySelector('.sxng-cite-icon');
            const br = btn.getBoundingClientRect();
            const bcs = getComputedStyle(btn);
            const bt = parseFloat(bcs.borderTopWidth), bw = parseFloat(bcs.borderLeftWidth);
            const ir = icon.getBoundingClientRect();
            /* The mute lives on the placeholder LAYER, so that is what has to be
               read. Asserting it on the box is what let the first version pass:
               box opacity also multiplies into the favicon and fades it to grey. */
            const layer = getComputedStyle(icon, '::before');
            return {
                cls: icon.className,
                img: !!icon.querySelector('img'),
                w: +ir.width.toFixed(2), h: +ir.height.toFixed(2),
                padBoxH: +(br.height - 2 * bt).toFixed(2),
                insetLeft: +(ir.left - (br.left + bw)).toFixed(2),
                boxOpacity: getComputedStyle(icon).opacity,
                layerBg: layer.backgroundColor, layerOpacity: layer.opacity,
                layerRadius: layer.borderRadius,
            };
        });
        console.log('    measured: ' + JSON.stringify(m));
        check('no favicon -> the plain disc, not a broken image', m.cls.includes('sxng-cite-icon-plain') && !m.img, m.cls);
        check('placeholder is the same full-height circle', Math.abs(m.h - m.padBoxH) <= 0.1 && Math.abs(m.w - m.h) <= 0.1, JSON.stringify(m));
        check('placeholder sits flush left like the icon does', Math.abs(m.insetLeft) <= 0.1, JSON.stringify(m));
        /* currentColor resolves against the pill's own ink, so the assertion is
           on the RESOLVED colour -- which is what proves the token is inherited
           rather than a grey that will drift from a custom theme. */
        check('the placeholder layer re-uses the glyph ink (currentColor at 0.55)',
              m.layerOpacity === '0.55' && m.layerBg === 'rgba(68, 68, 68, 0.72)',
              JSON.stringify(m));
        check('the placeholder layer is itself a circle', /50%/.test(m.layerRadius), m.layerRadius);
        check('the BOX stays opaque, so a real favicon is never faded with it',
              m.boxOpacity === '1', 'boxOpacity=' + m.boxOpacity);
    } finally { await t.close(); }
}
{
    /* A resolver that has no icon for the host: the image must degrade to the
       disc, never to a torn-image glyph. 404 is served by failing the request. */
    const t = await withCard('Broken icon [1].', 'light');
    try {
        await waitDone(t.page);
        /* Force the failure after the fact: the fixture serves a valid gif, so
           fire onerror the way a dead resolver would. */
        const m = await t.page.evaluate(async () => {
            const btn = document.querySelector('.sxng-cite-btn');
            const icon = btn.querySelector('.sxng-cite-icon');
            const img = icon.querySelector('img');
            if (img) img.dispatchEvent(new Event('error'));
            await new Promise(r => setTimeout(r, 30));
            const ir = icon.getBoundingClientRect();
            const ics = getComputedStyle(icon);
            return { img: !!icon.querySelector('img'), cls: icon.className,
                     w: +ir.width.toFixed(2), h: +ir.height.toFixed(2), bg: ics.backgroundColor };
        });
        check('a failed icon falls back to the plain disc', !m.img && m.cls.includes('sxng-cite-icon-plain'), JSON.stringify(m));
        check('the disc keeps its geometry after the image is dropped', Math.abs(m.w - m.h) <= 0.1 && m.w > 8, JSON.stringify(m));
        check('the placeholder paints behind it', m.bg !== 'rgba(0, 0, 0, 0)', m.bg);
    } finally { await t.close(); }
}
{
    /* THE UNRESOLVED PILL gets the disc and requests NOTHING. It has no host,
       so an <img> here would fire a signed-proxy lookup per unresolvable marker
       -- a request storm on a page whose engines returned nothing. */
    const t = await withCard('No sources at all [5], [22].', 'light', { card: { urls: [], sources: [] } });
    try {
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            const icon = document.querySelector('.sxng-cite-icon');
            const ics = icon ? getComputedStyle(icon) : {};
            const layer = icon ? getComputedStyle(icon, '::before') : {};
            return { n: document.querySelectorAll('.sxng-cite-icon').length,
                     imgs: document.querySelectorAll('.sxng-cite-icon img').length,
                     plain: icon ? icon.className.includes('sxng-cite-icon-plain') : null,
                     /* Read the LAYER, not the box: the box must stay at 1 so a
                        real favicon is never faded, and a 0.3 on the box would
                        multiply with the layer's 0.55 into 0.165. */
                     boxOpacity: ics.opacity, layerOpacity: layer.opacity };
        });
        const proxied = (t.reqs || []).filter(u => u.startsWith('/favicon_proxy')).length;
        check('unresolved pills draw a disc each', m.n === 1 && m.plain === true, JSON.stringify(m));
        check('unresolved pills create no image element', m.imgs === 0, 'imgs=' + m.imgs);
        check('unresolved pills request no favicon at all', proxied === 0, 'requests=' + proxied);
        check('the unresolved disc stays muted (0.3 on the placeholder layer)', m.layerOpacity === '0.3', JSON.stringify(m));
        check('and its box stays opaque', m.boxOpacity === '1', 'boxOpacity=' + m.boxOpacity);
    } finally { await t.close(); }
}
{
    /* The icon and the label must name the SAME source. Asserted against a
       fixture whose FIRST source has a domain the label cannot use, so a
       renderer that took the icon from picked[0] while the label walked forward
       would put one site's icon beside another site's name. */
    const http = await import('http');
    const puppeteer = (await import('puppeteer')).default;
    const urls = ['https://en.wikipedia.org/wiki/Paris', 'https://france.fr/x'];
    const sources = [
        { u: urls[0], t: 'Paris', s: 'x', f: '/favicon_proxy?authority=en.wikipedia.org&h=aaa' },
        { u: urls[1], t: 'France', s: 'y', f: '/favicon_proxy?authority=france.fr&h=bbb' },
    ];
    const card = cardHtml({ context: 'ctx', urls, sources });
    const html = wrap(card, 'light');
    const srv = http.createServer((req, res) => {
        if (req.url.startsWith('/super-ai-overview/stream')) {
            res.writeHead(200, { 'Content-Type': 'text/event-stream' }); res.write('Two [1, 2].'); res.end(); return;
        }
        if (req.url.startsWith('/favicon_proxy')) {
            res.writeHead(200, { 'Content-Type': 'image/gif' });
            res.write(Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64'));
            return res.end();
        }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); res.end(html);
    });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    await page.setViewport({ width: 1100, height: 900 });
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`, { waitUntil: 'domcontentloaded' });
    try {
        await waitDone(page);
        const m = await page.evaluate(() => {
            const btn = document.querySelector('.sxng-cite-btn');
            return { label: btn.querySelector('.sxng-cite-label').textContent,
                     src: (btn.querySelector('.sxng-cite-icon img') || {}).src || '' };
        });
        check('a multi-source pill labels the leading source', m.label === 'en.wikipedia.org', m.label);
        check('and shows the LEADING source\'s favicon', /authority=en\.wikipedia\.org/.test(m.src), m.src);
    } finally { await browser.close(); srv.close(); }
}
{
    /* A poisoned or regressed metadata field must not be able to create an
       <img> in the pill. The value is minted by our own server, so this is a
       regression alarm rather than input parsing -- but the alarm has to work. */
    const http = await import('http');
    const puppeteer = (await import('puppeteer')).default;
    const evil = [
        { u: 'https://x.example/a', t: 'X', s: 's', f: 'data:image/svg+xml;base64,AAAA' },
        { u: 'https://y.example/b', t: 'Y', s: 's', f: 'https://evil.example/i.png' },
        { u: 'https://z.example/c', t: 'Z', s: 's', f: 'javascript:alert(9)' },
    ];
    const fired = [];
    const card = cardHtml({ context: 'ctx', urls: evil.map(e => e.u), sources: evil });
    const html = wrap(card, 'light');
    const srv = http.createServer((req, res) => {
        if (req.url.startsWith('/super-ai-overview/stream')) {
            /* Three SEPARATE sentences: "[1] [2] [3]" would coalesce into one
               badge (a whitespace gap is one run), and then one disc is the
               correct answer while three is a broken expectation. */
            res.writeHead(200, { 'Content-Type': 'text/event-stream' }); res.write('Poison [1]. Also [2]. Also [3].'); res.end(); return;
        }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); res.end(html);
    });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    page.on('dialog', d => { fired.push(d.message()); d.dismiss(); });
    await page.setViewport({ width: 1100, height: 900 });
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`, { waitUntil: 'domcontentloaded' });
    try {
        await waitDone(page);
        const m = await page.evaluate(() => ({
            imgs: document.querySelectorAll('.sxng-cite-icon img').length,
            discs: document.querySelectorAll('.sxng-cite-icon-plain').length,
            /* No off-origin request either: an absolute third-party URL would
               send the reader's browser to a resolver directly. */
            srcs: [...document.querySelectorAll('.sxng-cite-icon img')].map(i => i.src),
        }));
        check('a non-proxy favicon url creates no img in the pill', m.imgs === 0, JSON.stringify(m));
        check('every poisoned source still gets the placeholder disc', m.discs === 3, JSON.stringify(m));
        check('no dialog fired from a poisoned icon field', fired.length === 0, JSON.stringify(fired));
    } finally { await browser.close(); srv.close(); }
}

{
    /* WHAT THE DISC ACTUALLY PAINTS. Every computed-style reading in the group
       above was green while the favicon rendered GREY: the mute was a box-level
       `opacity: .55`, and opacity multiplies into the whole subtree, so it faded
       the image with the placeholder. A pure-red icon painted rgb(163,163,165).
       No stylesheet reading, no diff, and no screenshot-by-eye catches that
       reliably; sampling the disc's own pixels does.

       Nothing is hovered here on purpose -- see sampleDisc's note. */
    const t = await withCard('Paris is the capital of France [1].', 'light');
    try {
        await waitDone(t.page);
        const dec = await assertIconIsRed(t.page);
        check('the fixture icon really paints red (otherwise every pixel below is a lie)',
              dec.ok, JSON.stringify(dec));
        const d = await sampleDisc(t.page, 0);
        console.log('    sampled: ' + JSON.stringify(d));
        /* A collapsed disc has no pixels to sample, which is itself the failure
           -- so guard rather than destructure, or the group dies with a TypeError
           and the suites after it never run. */
        const [r, g, b] = d && d.centre ? d.centre : [-1, -1, -1];
        check('the disc is fully opaque, so a favicon is not washed out', parseFloat(d.opacity) === 1, 'opacity=' + d.opacity);
        check('the favicon paints its OWN red, at full strength', !!d.centre && r >= 200 && g <= 80 && b <= 80,
              'centre=' + JSON.stringify(d.centre) + ' size=' + d.width + 'x' + d.height);
    } finally { await t.close(); }
}
{
    /* The placeholder must PAINT -- a disc that is present, correctly sized and
       transparent is worse than no disc at all, and a box-only assertion cannot
       tell the two apart. Measured against the same pill fill: the muted glyph
       ink over --sxng-cite-bg has to land as a visible grey. */
    const t = await withCard('A source with no icon [3].', 'light');
    try {
        await waitDone(t.page);
        const d = await sampleDisc(t.page, 0);
        console.log('    sampled: ' + JSON.stringify(d));
        const [r, g, b] = d && d.centre ? d.centre : [-1, -1, -1];
        check('the placeholder disc has an area at all', !!d && d.width > 4 && d.height > 4,
              'size=' + (d && d.width) + 'x' + (d && d.height));
        check('the placeholder paints something (not an empty hole)', !!d.centre && !(r > 248 && g > 248 && b > 248), 'centre=' + JSON.stringify(d.centre));
        check('it reads as GREY -- glyph ink over the pill, no colour of its own',
              !!d.centre && Math.abs(r - g) <= 12 && Math.abs(g - b) <= 12, 'centre=' + JSON.stringify(d.centre));
        check('it is muted rather than full-strength ink', !!d.centre && r >= 110 && r <= 220, 'centre=' + JSON.stringify(d.centre));
    } finally { await t.close(); }
}
{
    /* Unresolved muting, measured rather than read off a stylesheet. The bug it
       guards: putting the 0.3 on the BOX multiplies with the placeholder's 0.55
       to 0.165 -- the disc does not mute, it disappears. */
    let ordinary = null;
    {
        const t = await withCard('Baseline placeholder [3].', 'light');
        try { await waitDone(t.page); const s = await sampleDisc(t.page, 0); ordinary = s && s.centre; }
        finally { await t.close(); }
    }
    const t = await withCard('Unresolved marker [99].', 'light', { card: { urls: [], sources: [] } });
    try {
        await waitDone(t.page);
        const d = await sampleDisc(t.page, 0);
        console.log('    unresolved=' + JSON.stringify(d && d.centre) + '  ordinary=' + JSON.stringify(ordinary));
        /* Both samples must exist before they can be compared: an unguarded
           index into a null sample throws and forfeits every later group. */
        check('both discs were large enough to sample', !!d.centre && !!ordinary,
              'unresolved=' + JSON.stringify(d && [d.width, d.height]) + ' ordinary=' + JSON.stringify(ordinary));
        check('the unresolved disc is LIGHTER than an ordinary placeholder',
              !!d.centre && !!ordinary && d.centre[0] > ordinary[0] + 6,
              `${JSON.stringify(d.centre)} vs ${JSON.stringify(ordinary)}`);
        check('and still visible, not multiplied into the background', !!d.centre && d.centre[0] < 250, 'centre=' + JSON.stringify(d.centre));
    } finally { await t.close(); }
}

/* --------------------------------------------------- RIDING THE SENTENCE
   The claim that a screenshot cannot make and that a per-element check MISSED
   during development: the chip's own domain text must sit on the same baseline
   as the sentence around it. A stretched flex item does not participate in
   baseline alignment, so once the full-height disc became the first item the
   container synthesized its baseline at the disc's BOTTOM margin edge -- the
   chip rode 4.7px above the sentence and the paragraph's line box grew to make
   room, pushing the surrounding text down. Every in-pill measurement stayed
   perfect, so only a comparison against the surrounding text catches it.

   Comparing text runs, not boxes: an element rect includes leading, so two runs
   on the same baseline can have different element bottoms. The range rect is
   the ink. Measured reference points: fixed 0.00 / 0.14, the pre-favicon dot
   1.06 / -1.2, the unfixed disc -4.85 / +4.71. */
console.log('\n=== THE CHIP RIDES THE SENTENCE\'S BASELINE ===');
{
    const t = await withCard('Paris is the capital of France [1] and the sentence keeps going here.', 'light');
    try {
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            const btn = document.querySelector('.sxng-cite-btn');
            const p = btn.closest('.sxng-md-p') || btn.parentElement;
            const runRect = (el) => {
                const r = document.createRange();
                r.selectNodeContents(el);
                const rects = [...r.getClientRects()].filter(x => x.height > 0);
                const bottom = rects.reduce((a, x) => Math.max(a, x.bottom), -1e9);
                const top = rects.reduce((a, x) => Math.min(a, x.top), 1e9);
                return { top, bottom };
            };
            const sent = runRect(p.querySelector('.sxng-chunk'));
            const lab = runRect(btn.querySelector('.sxng-cite-label'));
            const br = btn.getBoundingClientRect();
            return {
                labelVsSentenceBottom: +(lab.bottom - sent.bottom).toFixed(2),
                labelVsSentenceTop: +(lab.top - sent.top).toFixed(2),
                overhangAbove: +(sent.top - br.top).toFixed(2),
                overhangBelow: +(br.bottom - sent.bottom).toFixed(2),
            };
        });
        console.log('    measured: ' + JSON.stringify(m));
        check('the domain text sits on the sentence\'s baseline',
              Math.abs(m.labelVsSentenceBottom) <= 1.5, 'delta=' + m.labelVsSentenceBottom);
        check('the domain reads at the sentence\'s x-height',
              m.labelVsSentenceTop >= 2 && m.labelVsSentenceTop <= 5, 'delta=' + m.labelVsSentenceTop);
        check('the chip does not ride above the sentence text',
              m.overhangAbove <= 0.5, 'overhang=' + m.overhangAbove);
        check('the chip hangs below the baseline, as a badge should',
              m.overhangBelow >= 1.5, 'overhang=' + m.overhangBelow);
    } finally { await t.close(); }
}

/* ------------------------------------------- THE SAME PILL INSIDE A LIST
   Everything above cites from a paragraph, where `.sxng-md-p` exists and the
   line box is easy to name. A citation inside a list item has NO `.sxng-md-p`
   ancestor at all, and that difference is where a whole class of bug hides: the
   first live probe graded list-embedded pills against `btn.parentElement`, which
   is the pill's own span -- whose computed line-height is the button's shrunk
   0.78em value (12.92px) rather than the item's 23.04px. "The pill fits one
   line-height" then compared an 18.63px pill to 12.92px and failed 7/7 on a
   correct build, while the baseline check found no prose under the pill and
   measured nothing at all.

   So this group asserts what the paragraph group asserts, with the reference
   resolved by an ancestor walk that starts OUTSIDE the pill and requires a line
   box at least as tall as the chip. If the walk ever regresses to the pill's own
   font, `onLineFound` goes false and the group fails loudly instead of silently
   grading an empty set. */
console.log('\n=== THE SAME PILL INSIDE A LIST ITEM ===');
{
    const t = await withCard('- Transistor invented in 1947 [1]\n- Bardeen and Brattain built it [2]\n', 'light');
    try {
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            const pills = [...document.querySelectorAll('.sxng-cite')].map((w) => {
                const btn = w.querySelector('.sxng-cite-btn');
                const label = btn.querySelector('.sxng-cite-label');
                const icon = btn.querySelector('.sxng-cite-icon');
                const br = btn.getBoundingClientRect();
                const bcs = getComputedStyle(btn);
                const bt = parseFloat(bcs.borderTopWidth), bw = parseFloat(bcs.borderLeftWidth);
                const li = btn.closest('li.sxng-md-li');
                /* Nearest ancestor that could actually hold the chip. Start at the
                   wrapper span's parent, never at the button: the pill and its
                   button carry the shrunk font, and their line-height is not the
                   line the reader reads on. */
                let p = btn.closest('.sxng-md-p');
                if (!p) {
                    for (let e = w.parentElement; e && !p; e = e.parentElement) {
                        const lh = parseFloat(getComputedStyle(e).lineHeight);
                        if (Number.isFinite(lh) && lh >= br.height) p = e;
                    }
                }
                const prose = (root) => {
                    const out = [];
                    const tw = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
                        acceptNode: (n) => (n.parentElement && n.parentElement.closest('.sxng-cite'))
                            ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
                    });
                    let n;
                    while ((n = tw.nextNode())) {
                        if (!(n.textContent || '').trim()) continue;
                        const r = document.createRange(); r.selectNodeContents(n);
                        for (const x of r.getClientRects()) if (x.height > 0) out.push(x);
                    }
                    return out;
                };
                const lines = p ? prose(p) : [];
                const centre = (br.top + br.bottom) / 2;
                const line = lines.length
                    ? lines.reduce((a, x) => (Math.abs((x.top + x.bottom) / 2 - centre)
                                            < Math.abs((a.top + a.bottom) / 2 - centre) ? x : a), lines[0])
                    : null;
                const lr = document.createRange(); lr.selectNodeContents(label);
                const labRects = [...lr.getClientRects()].filter((x) => x.height > 0);
                const labBottom = labRects.length ? Math.max(...labRects.map((x) => x.bottom)) : NaN;
                const ir = icon.getBoundingClientRect();
                return {
                    inList: !!li,
                    lineBox: p ? +parseFloat(getComputedStyle(p).lineHeight).toFixed(2) : null,
                    onLineFound: !!line,
                    pillH: +br.height.toFixed(2),
                    /* The padding box, and the DISC's own height -- the two that
                       must be equal. Comparing pillH to padH instead compares the
                       pill to its own padding and can never pass. */
                    padH: +(br.height - 2 * bt).toFixed(2),
                    discH: +ir.height.toFixed(2),
                    discW: +ir.width.toFixed(2),
                    insetLeft: +(ir.left - (br.left + bw)).toFixed(2),
                    insetTop: +(ir.top - (br.top + bt)).toFixed(2),
                    square: +(ir.width - ir.height).toFixed(2),
                    labelVsLineBottom: line ? +(labBottom - line.bottom).toFixed(2) : null,
                    /* A line-height read from the pill's own font is the tell: it is
                       smaller than the chip, which no real line can be. */
                    lineIsTallerThanPill: !!line && parseFloat(getComputedStyle(p).lineHeight) >= br.height,
                };
            });
            return { n: pills.length, pills };
        });
        console.log('    measured: ' + JSON.stringify(m));
        check('both list citations rendered', m.n === 2, 'pills=' + m.n);
        check('they are really inside <li> elements', m.pills.every((p) => p.inList), JSON.stringify(m.pills.map((p) => p.inList)));
        check('the list item\'s own line box is found, not the pill\'s font',
              m.pills.every((p) => p.onLineFound && p.lineIsTallerThanPill),
              JSON.stringify(m.pills.map((p) => [p.onLineFound, p.lineIsTallerThanPill, p.lineBox, p.pillH])));
        check('the pill stays within the list item\'s line-height',
              m.pills.every((p) => p.pillH <= p.lineBox + 0.5),
              JSON.stringify(m.pills.map((p) => [p.pillH, p.lineBox])));
        check('the disc is still the pill\'s full inner height inside a list',
              m.pills.every((p) => Math.abs(p.discH - p.padH) <= 0.1 && Math.abs(p.square) <= 0.1
                                   && Math.abs(p.discW - p.discH) <= 0.1),
              JSON.stringify(m.pills.map((p) => [p.discH, p.padH, p.square, p.discW])));
        check('and still starts at the left border',
              m.pills.every((p) => Math.abs(p.insetLeft) <= 0.1 && Math.abs(p.insetTop) <= 0.1),
              JSON.stringify(m.pills.map((p) => [p.insetLeft, p.insetTop])));
        check('the domain text rides the list item\'s baseline',
              m.pills.every((p) => p.onLineFound && Math.abs(p.labelVsLineBottom) <= 1.5),
              JSON.stringify(m.pills.map((p) => p.labelVsLineBottom)));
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

/* ---------------------------------------------- the domain that plainly fits */
/* The truncation above is the intended behaviour. This is the bug it was
   hiding: a SHORT domain was clipped too, so aggressively that only three
   characters survived. On the live instance every pill on the page was
   clipped -- glama.ai 55px of text inside a 39px label, redhat.com 74px
   inside 57px, en.wikipedia.org 108px inside 91px -- and never by a cap.

   The deficit was EXACTLY the width of the favicon disc. aspect-ratio makes
   the disc's width a function of a height that align-self:stretch only supplies
   from the flex line, so during the button's max-content pass -- cross size
   still indefinite -- the disc contributes 0 to the pill's intrinsic width. The
   button is capped and the disc cannot shrink, so the label, the one item
   allowed below its content size, absorbs the whole difference and spends it on
   an ellipsis.

   The assertions are deliberately written so the disc cannot cheat them:
   "not clipped" reads scrollWidth/clientWidth, which needs no measurement of
   the disc at all, and the disc's own geometry is asserted separately. A fix
   that hid the disc would satisfy the first and fail the second; a fix that
   hardcoded the disc's width would satisfy those but fail the cap check and the
   root-size group, where a constant stops tracking the disc at a large root. */
console.log('\n=== A SHORT DOMAIN IS NOT TRUNCATED ===');
{
    const SHORT = {
        urls: ['https://glama.ai/models', 'https://en.wikipedia.org/wiki/Paris',
               'https://this-is-a-very-long-subdomain-name-for-truncation-testing.example-for-ellipsis.co.uk/deep/page?utm=1'],
        sources: [
            { u: 'https://glama.ai/models', t: 'GLMA', s: 'The model directory.', f: '/favicon_proxy?authority=glama.ai&h=aaa' },
            { u: 'https://en.wikipedia.org/wiki/Paris', t: 'Paris - Wikipedia', s: 'Paris is the capital of France.', f: '' },
            A.sources[2],
        ],
    };
    /* Four shapes of the same pill, all four drawn by this one answer: a single
       source, two sources (so +N competes for the same width), an unresolved
       marker whose label is the word "unknown", and a genuinely long domain --
       which MUST still truncate. Without that fourth pill the group would only
       prove "nothing ever truncates", which is as broken as the bug. */
    const t = await withCard('Models on glama [1], also [1, 2], nothing [9], long [3].', 'light', { card: SHORT });
    try {
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            return [...document.querySelectorAll('.sxng-cite-btn')].map((b) => {
                const l = b.querySelector('.sxng-cite-label');
                const i = b.querySelector('.sxng-cite-icon');
                /* Two INDEPENDENT measurements of the text's own width. They agree
                   only if both are sound, so neither can be a restatement of the
                   other and neither needs a magic floor like "natural > 40" to be
                   trusted.

                   (1) a clone taken out of the flex line at width:max-content;
                   (2) canvas measureText, which never consults any layout box.

                   A Range over the label is NOT usable here and that is worth the
                   note: on an overflowing nowrap text node Chrome emits one rect
                   per layout fragment, so the long domain's 550px text reported
                   550 + 154 = 704 and the sum double-counts. */
                const cs = getComputedStyle(l);
                const probe = l.cloneNode(true);
                /* width:max-content is load-bearing. A bare absolutely positioned
                   clone is shrink-to-fit, and shrink-to-fit CAPS at the available
                   width -- so the long domain's clone would report the pill's own
                   550px rather than the text's width. */
                probe.style.cssText = 'position:absolute;visibility:hidden;top:0;left:0;'
                    + 'max-width:none;overflow:visible;width:max-content;white-space:nowrap';
                probe.style.font = cs.font;
                probe.style.letterSpacing = cs.letterSpacing;
                document.body.appendChild(probe);
                const cloneW = probe.getBoundingClientRect().width;
                probe.remove();
                const ctx = document.createElement('canvas').getContext('2d');
                /* The shorthand carries weight, size and family; letterSpacing is
                   set separately because it is not part of the shorthand. If a
                   browser ever ignores it the two measurements diverge by 0.01em
                   per character -- ~9px across the long fixture -- so the agreement
                   check below fails loudly rather than silently. */
                ctx.font = cs.font;
                if ('letterSpacing' in ctx) ctx.letterSpacing = cs.letterSpacing;
                const canvasW = ctx.measureText(l.textContent).width;
                const ir = i.getBoundingClientRect();
                const lr = l.getBoundingClientRect();
                /* .sxng-md-p is the host paragraph whose 1.62 line-height is the
                   budget the pill must stay inside -- the same anchor the
                   one-line-height group uses. closest('p') is NOT a substitute:
                   the whole answer sits inside a template <p> whose own
                   line-height resolves to `normal`, so it reports the wrong box
                   and the check below would grade a number the design never
                   promises. */
                const host = l.closest('.sxng-md-p') || l.closest('p');
                /* Read from the cascade rather than recomputed here. A tolerance
                   built from 2 * 0.13rem + border is a derived constant: retune
                   the stylesheet and it grades the OLD geometry, so the check
                   would still pass against code that grew the pill. */
                const lineBox = host ? parseFloat(getComputedStyle(host).lineHeight) : NaN;
                return {
                    text: l.textContent,
                    cloneW: +cloneW.toFixed(2), canvasW: +canvasW.toFixed(2),
                    labelW: +lr.width.toFixed(2),
                    sw: l.scrollWidth, cw: l.clientWidth,
                    clipped: l.scrollWidth > l.clientWidth + 1,
                    discW: +ir.width.toFixed(2), discH: +ir.height.toFixed(2),
                    offSquare: +Math.abs(ir.width - ir.height).toFixed(2),
                    discVisible: getComputedStyle(i).display !== 'none' && ir.width > 0,
                    btnW: +b.getBoundingClientRect().width.toFixed(2),
                    btnH: +b.getBoundingClientRect().height.toFixed(2),
                    labelH: +lr.height.toFixed(2),
                    lineBox: +lineBox.toFixed(2),
                    cap: +parseFloat(getComputedStyle(b).maxWidth).toFixed(2),
                    hasImg: !!i.querySelector('img'),
                };
            });
        });

        const LONG = 'this-is-a-very-long-subdomain-name-for-truncation-testing.example-for-ellipsis.co.uk';
        check('all four pills rendered', m.length === 4, JSON.stringify(m.map(x => x.text)));
        check('the pills are the four intended shapes', m.length === 4
              && m[0].text === 'glama.ai' && m[1].text === 'glama.ai'
              && m[2].text === 'unknown' && m[3].text === LONG,
              JSON.stringify(m.map(x => x.text.slice(0, 20))));
        /* The two width measurements must agree before any of them can be used
           as a reference. This is the guard that lets the checks below avoid a
           hardcoded minimum. */
        check('the two text-width measurements agree', m.length === 4
              && m.every(x => Math.abs(x.cloneW - x.canvasW) <= 1.5),
              JSON.stringify(m.map(x => [x.cloneW, x.canvasW])));
        /* The bug, stated directly -- scrollWidth vs clientWidth needs no
           measurement of the disc, so no disc cheat can satisfy it. */
        check('the short domain is not clipped', m[0] && !m[0].clipped, JSON.stringify(m[0]));
        check('the +N pill is not clipped either', m[1] && !m[1].clipped, JSON.stringify(m[1]));
        check('the unresolved pill is not clipped', m[2] && !m[2].clipped, JSON.stringify(m[2]));
        /* The label gets the width its own text measures, from both sources. */
        check('label width matches its text (clone)', m.length === 4
              && m.slice(0, 3).every(x => Math.abs(x.labelW - x.cloneW) <= 1),
              JSON.stringify(m.slice(0, 3).map(x => [x.cloneW, x.labelW])));
        check('label width matches its text (canvas)', m.length === 4
              && m.slice(0, 3).every(x => Math.abs(x.labelW - x.canvasW) <= 1),
              JSON.stringify(m.slice(0, 3).map(x => [x.canvasW, x.labelW])));
        /* And the long domain must STILL truncate: the fix widened the pill by
           the disc, it did not remove the cap or the ellipsis. */
        check('a genuinely long domain still truncates', m[3] && m[3].clipped === true, JSON.stringify(m[3]));
        check('the long pill stays under the cap', m[3] && m[3].btnW <= m[3].cap + 0.5, JSON.stringify([m[3] && m[3].btnW, m[3] && m[3].cap]));
        /* The fix must not have bought the width by deleting, inflating or
           de-squareing the disc. */
        check('the disc is still there', m.length === 4 && m.every(x => x.discVisible), JSON.stringify(m.map(x => [x.discW, x.discH])));
        check('the disc is still square', m.length === 4 && m.every(x => x.offSquare <= 0.2), JSON.stringify(m.map(x => [x.discW, x.discH])));
        check('the disc still carries the favicon', m.length === 4 && m[0].hasImg === true, JSON.stringify(m[0]));
        check('every pill still fits one line box', m.length === 4
              && m.every(x => Number.isFinite(x.lineBox) && x.lineBox > 0 && x.btnH <= x.lineBox + 0.5),
              JSON.stringify(m.map(x => [x.btnH, x.lineBox])));
    } finally { await t.close(); }
}

/* The floor's other promise: an engine without the `lh` unit (Chrome < 109,
   Firefox < 120, Safari < 16.4) drops the whole declaration at parse time, so
   min-height falls back to auto. That must degrade to the OLD pill -- truncated
   but otherwise intact -- not to a broken one. Forcing `auto` is exactly what
   such a browser ends up with, so the same invariants are asserted in the
   degraded state: the disc stays square and the pill stays one line tall even
   while the label is short by a disc's width. */
console.log('\n=== WITHOUT THE FLOOR THE PILL DEGRADES GRACEFULLY ===');
{
    const t = await withCard('Models on glama [1].', 'light', {
        card: {
            urls: ['https://glama.ai/models'],
            sources: [{ u: 'https://glama.ai/models', t: 'GLMA', s: 'The model directory.', f: '' }],
        },
    });
    try {
        await t.page.addStyleTag({ content: '.sxng-cite-icon{min-height:auto !important}' });
        await waitDone(t.page);
        const m = await t.page.evaluate(() => {
            const b = document.querySelector('.sxng-cite-btn');
            const l = b.querySelector('.sxng-cite-label');
            const i = b.querySelector('.sxng-cite-icon');
            const ir = i.getBoundingClientRect();
            const host = l.closest('.sxng-md-p') || l.closest('p');
            return {
                minH: getComputedStyle(i).minHeight,
                clipped: l.scrollWidth > l.clientWidth + 1,
                offSquare: +Math.abs(ir.width - ir.height).toFixed(2),
                discPositive: ir.width > 0 && ir.height > 0,
                btnH: +b.getBoundingClientRect().height.toFixed(2),
                lineBox: +parseFloat(getComputedStyle(host).lineHeight).toFixed(2),
            };
        });
        check('the floor really is gone', m.minH === 'auto', m.minH);
        /* Proof the page is genuinely in the degraded state, so the three checks
           after it cannot pass vacuously on fixed code. */
        check('the label truncates again', m.clipped === true, JSON.stringify(m));
        check('the disc stays square', m.offSquare <= 0.2, JSON.stringify(m));
        check('the disc keeps a size', m.discPositive === true, JSON.stringify(m));
        check('the pill stays one line tall', m.btnH <= m.lineBox + 0.5, JSON.stringify(m));
    } finally { await t.close(); }
}

/* The floor must TRACK the pill, not be a lucky constant. Every number in it
   (1lh, 2 * 0.13rem) is derived, so doubling the page's root font size has to
   double the disc AND still leave the short domain un-clipped. A hardcoded
   pixel floor would either stop covering the disc at a large root (re-
   truncating) or start inflating the pill at a small one -- both caught here.
   This is the check the prose in cite_css.txt leans on, so it is asserted
   rather than claimed. */
console.log('\n=== THE FLOOR TRACKS THE ROOT FONT SIZE ===');
{
    /* Collect the resolved floor at three root sizes, then assert the RATIO
       min-height / root is constant. Comparing the runs to each other is what
       keeps this free of a hardcoded expected pixel value -- the number the
       engine resolves is never itself the standard. */
    const seen = [];
    for (const rootPx of [12, 16, 24]) {
        const t = await withCard('Models on glama [1].', 'light', {
            card: {
                urls: ['https://glama.ai/models'],
                sources: [{ u: 'https://glama.ai/models', t: 'GLMA', s: 'The model directory.', f: '' }],
            },
        });
        try {
            await t.page.evaluate((px) => { document.documentElement.style.fontSize = px + 'px'; }, rootPx);
            await waitDone(t.page);
            await new Promise(r => setTimeout(r, 120));
            const m = await t.page.evaluate(() => {
                const b = document.querySelector('.sxng-cite-btn');
                const l = b.querySelector('.sxng-cite-label');
                const i = b.querySelector('.sxng-cite-icon');
                const cs = getComputedStyle(l);
                const ctx = document.createElement('canvas').getContext('2d');
                ctx.font = cs.font;
                if ('letterSpacing' in ctx) ctx.letterSpacing = cs.letterSpacing;
                const ir = i.getBoundingClientRect();
                const host = l.closest('.sxng-md-p') || l.closest('p');
                return {
                    textW: +ctx.measureText(l.textContent).width.toFixed(2),
                    labelW: +l.getBoundingClientRect().width.toFixed(2),
                    discW: +ir.width.toFixed(2), offSquare: +Math.abs(ir.width - ir.height).toFixed(2),
                    btnH: +b.getBoundingClientRect().height.toFixed(2),
                    lineBox: +parseFloat(getComputedStyle(host).lineHeight).toFixed(2),
                    minH: +parseFloat(getComputedStyle(i).minHeight).toFixed(2),
                };
            });
            const label = 'root ' + rootPx + 'px';
            check(label + ': the short domain is not clipped', m.labelW >= m.textW - 1, JSON.stringify(m));
            check(label + ': the disc is still square', m.offSquare <= 0.2, JSON.stringify(m));
            check(label + ': the pill fits one line box', m.btnH <= m.lineBox + 0.5, JSON.stringify(m));
            seen.push({ rootPx, minH: m.minH, discW: m.discW });
        } finally { await t.close(); }
    }
    const ratios = seen.map(s => s.minH / s.rootPx);
    /* Guard the guard: if the engine ever reports a non-numeric floor, NaN
       comparisons are false and every Math.max/min below silently passes -- the
       exact unreachable-pass shape this suite exists to catch. Fail loudly. */
    const finite = seen.length === 3 && seen.every(s => Number.isFinite(s.minH) && s.minH > 0);
    check('the floor resolved to a real length at every root', finite, JSON.stringify(seen));
    const spread = finite ? Math.max(...ratios) - Math.min(...ratios) : Infinity;
    /* The rem term scales exactly with the root and the lh term scales with the
       label's line box, which itself resolves to whole pixels -- so the ratio is
       near-constant, and only a derived floor can be. A hardcoded px floor would
       make this spread enormous (a 20px floor gives ratios 1.67 / 1.25 / 0.83). */
    check('the resolved floor scales with the root font size', finite && spread <= 0.12,
          JSON.stringify(seen) + ' ratios=' + ratios.map(r => Number.isFinite(r) ? r.toFixed(3) : String(r)).join(','));
    check('the disc itself scaled too', seen.length === 3
          && seen.every(s => Number.isFinite(s.discW))
          && seen[2].discW > seen[0].discW * 1.5, JSON.stringify(seen.map(s => s.discW)));
}

/* The floor is one declaration in a generated stylesheet, and the suite that
   measures its effect would still pass if a rebuild silently dropped it (the
   declaration is invalid-at-parse-time on an engine without `lh`, which is the
   same geometry). Pin the shipped bytes too, so npm test -- not only the build
   post-checks -- catches it going missing. */
console.log('\n=== THE DISC FLOOR IS IN THE SHIPPED CSS ===');
{
    const floor = /\.sxng-cite-icon\s*\{[^}]*min-height:\s*calc\(\s*1lh\s*\+\s*2\s*\*\s*0\.13rem\s*\)\s*;/m.exec(ICSS);
    check('the shipped CSS declares the disc floor', !!floor,
          'no min-height: calc(1lh + 2 * 0.13rem) in .sxng-cite-icon');
    const pad = /\.sxng-cite-btn\s*\{[^}]*padding:\s*0\.13rem\s+[\d.]+rem\s+0\.13rem\s+0\s*;/m.exec(ICSS);
    check('and it still matches the pill padding-block it is derived from', !!pad,
          'pill padding-block changed without the floor following it');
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

/* ------------------------------------------- markdown renderer regressions
   BUG-27..32 (pinned HEAD 23c84e0): link-destination parens, ordered-list
   start numbers, streaming fence leading blank line, fence de-indent (both
   markers), closing-hash-only headings. Evaluated against the REAL shipped
   CITATION_HELPER_JS in jsdom -- same extraction as mdcoverage.mjs, so these
   pin the code that deploys, not a transcription. */
console.log('\n=== MARKDOWN REGRESSIONS (BUG-27..32) ===');
{
    const dom = new JSDOM('<!doctype html><body></body>');
    const doc = dom.window.document;
    const api = new Function('document', 'window', 'sources', 'script_root',
        HELPER + '\nreturn { renderMarkdown, renderInline, mdStreamBlockEl, mdCodeContentEl, appendCodeLine, mdFenceDedent };')(
        doc, dom.window, [], '/');

    const oneShotCodeText = (text) => {
        const box = doc.createElement('div');
        box.appendChild(api.renderMarkdown(text, []));
        const code = box.querySelector('code.sxng-md-codeblock');
        return code ? code.textContent : null;
    };
    const headingText = (text) => {
        const box = doc.createElement('div');
        box.appendChild(api.renderMarkdown(text, []));
        const h = box.querySelector('.sxng-md-h');
        return h ? h.textContent : null;
    };
    /* Mirror of the frontend streaming commit path (assets/frontend.js
       appendMdLine/openFence): opener via renderMarkdown, body lines via
       appendCodeLine. `strip` applies mdFenceDedent exactly as the fixed
       caller must (record the opener indent, dedent before appending). */
    const streamFenceCodeText = (openerLine, bodyLines, strip) => {
        const frag = api.renderMarkdown(openerLine, []);
        const holder = doc.createElement('div');
        holder.className = 'sxng-md-blk';
        Array.from(frag.childNodes).forEach(n => holder.appendChild(n));
        const pre = api.mdStreamBlockEl(holder.firstElementChild);
        if (!pre || pre.tagName !== 'PRE') throw new Error('streaming: opener did not open a fence card');
        const codeEl = api.mdCodeContentEl(pre);
        for (const line of bodyLines) {
            api.appendCodeLine(codeEl, strip === undefined ? line : api.mdFenceDedent(line, strip));
        }
        return codeEl.textContent;
    };

    /* BUG-27: balanced parens belong to the destination; unbalanced stays literal. */
    {
        const box = doc.createElement('div');
        box.appendChild(api.renderInline('[x](https://en.wikipedia.org/wiki/Foo_(bar))', []));
        const anchors = box.querySelectorAll('a');
        check('BUG-27: balanced-paren link keeps the FULL destination',
            anchors.length === 1
            && anchors[0].getAttribute('href') === 'https://en.wikipedia.org/wiki/Foo_(bar)',
            box.innerHTML);
        check('BUG-27: no stray ")" text outside the link', box.textContent === 'x', box.textContent);
        const box2 = doc.createElement('div');
        box2.appendChild(api.renderInline('[y](https://ex.com/Foo_(bar)', []));
        const href2 = box2.querySelector('a') && box2.querySelector('a').getAttribute('href');
        check('BUG-27: unbalanced destination never yields a truncated href',
            !(href2 && href2 !== 'https://ex.com/Foo_(bar)'), 'href=' + JSON.stringify(href2));
        const box3 = doc.createElement('div');
        box3.appendChild(api.renderInline('plain [1] link', []));
        check('BUG-27: citation markers still tokenize after the parser change',
            box3.querySelectorAll('.sxng-cite').length === 1, box3.innerHTML);
    }

    /* BUG-28: ordered lists keep their first ordinal; both marker forms. */
    {
        const olOf = (text) => {
            const box = doc.createElement('div');
            box.appendChild(api.renderMarkdown(text, []));
            return box.querySelector('ol');
        };
        check('BUG-28: "3." list carries start="3"',
            !!olOf('3. third\n4. fourth') && olOf('3. third\n4. fourth').getAttribute('start') === '3');
        check('BUG-28: "2)" list carries start="2"',
            !!olOf('2) second\n3) third') && olOf('2) second\n3) third').getAttribute('start') === '2');
        check('BUG-28: a list starting at 1 carries no start attribute',
            olOf('1. a\n2. b').hasAttribute('start') === false);
    }

    /* BUG-29: a leading blank line inside a streamed fence survives. */
    {
        const oneShot = oneShotCodeText('```js\n\nconst x = 1;\n```');
        const streamed = streamFenceCodeText('```js', ['', 'const x = 1;']);
        check('BUG-29: one-shot keeps the blank first line as content',
            oneShot === '\nconst x = 1;', JSON.stringify(oneShot));
        check('BUG-29: streamed fence body equals the one-shot fence body',
            streamed === oneShot, 'streamed=' + JSON.stringify(streamed));
        const plain = streamFenceCodeText('```js', ['a', '', 'b']);
        check('BUG-29: interior blank lines keep their separators too',
            plain === 'a\n\nb', JSON.stringify(plain));
    }

    /* BUG-30: the shared dedent helper the streaming caller uses. The
       assets/frontend.js openFence caller now records the opener indent
       (openFence.strip) and runs body lines through mdFenceDedent before
       appendCodeLine; end-to-end parity is pinned in tests/stream.mjs
       (real-browser, chunk sizes 1/5/200). This block pins the helper API
       itself: dedent stays at the caller, NOT inside appendCodeLine,
       because a second dedent pass there would double-strip a body line
       that already carries extra indent ("    x" with strip=2 must end
       as "  x", exactly as the one-shot join produces). */
    {
        check('BUG-30: mdFenceDedent strips exactly the opener indent',
            api.mdFenceDedent('  code', 2) === 'code'
            && api.mdFenceDedent('    deeper', 2) === '  deeper'
            && api.mdFenceDedent('code', 2) === 'code'
            && api.mdFenceDedent('  code', 0) === '  code');
        const oneShot = oneShotCodeText('  ```\n  code\n  ```');
        const strip = '  ```'.match(/^\s*/)[0].length;
        const streamed = streamFenceCodeText('  ```', ['  code'], strip);
        check('BUG-30: one-shot de-indents by the opening fence indent',
            oneShot === 'code', JSON.stringify(oneShot));
        check('BUG-30: caller applying mdFenceDedent matches the one-shot body',
            streamed === oneShot, 'streamed=' + JSON.stringify(streamed));
    }

    /* BUG-31: indented tilde fences de-indent like backtick fences. */
    {
        check('BUG-31: indented ~~~ fence content is de-indented',
            oneShotCodeText('  ~~~\n  code\n  ~~~') === 'code');
        check('BUG-31: indented ``` fence content still de-indents',
            oneShotCodeText('  ```\n  code\n  ```') === 'code');
    }

    /* BUG-32: closing-hash-only headings are empty; real closers still strip. */
    {
        check('BUG-32: "## ##" renders an empty heading', headingText('## ##') === '');
        check('BUG-32: "## Closed ##" still strips to "Closed"', headingText('## Closed ##') === 'Closed');
        check('BUG-32: "## C#" keeps the trailing hash (not a closer)', headingText('## C#') === 'C#');
        check('BUG-32: "## Keep#hash" keeps its hashes', headingText('## Keep#hash') === 'Keep#hash');
    }
}

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
