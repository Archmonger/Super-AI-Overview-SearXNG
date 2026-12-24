/* Cached-render parity for the citation pill, deterministic (no live engines).

   Why this exists: a cache hit paints the stored prose through renderCached(),
   a different entry point from the streamed path. It wraps each block in its
   own div.sxng-md-blk and resolves citations against the PAGE's sources rather
   than anything stored (the cache keeps prose only -- persisting caller-
   supplied URLs would let any tk holder poison what [3] links to for everyone).
   A divergence there is invisible to every other suite: it shows up as badges
   vanishing, or domains changing, only after an answer has been generated once.

   The live equivalent (warmcheck.mjs) depends on search engines not being
   rate-limited, which they routinely are, so parity is asserted here instead. */
import http from 'http';
import puppeteer from 'puppeteer';
import { cardHtml } from './parts.mjs';
import { wrap, spyClipboard } from './harness.mjs';

let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + ' :: ' + String(e).slice(0, 400)); } };

const URLS = [
    'https://en.wikipedia.org/wiki/Aurora',
    'https://science.nasa.gov/aurora',
    'https://www.solarstorms.org/aurora.html',
];
const SOURCES = [
    { u: URLS[0], t: 'Aurora - Wikipedia', s: 'An aurora is a natural light display in the sky, predominantly seen in high-latitude regions around the Arctic and Antarctic.', f: '/favicon_proxy?authority=en.wikipedia.org&h=aa' },
    { u: URLS[1], t: 'Auroras - NASA Science', s: 'Auroras are the result of collisions between gaseous particles in Earth\'s atmosphere with charged particles.', f: '/favicon_proxy?authority=science.nasa.gov&h=bb' },
    { u: URLS[2], t: '', s: '', f: '' },   /* no title, no snippet, no favicon */
];

/* One of each shape the pill has to survive on the cached path: single marker,
   comma run, adjacent run, out-of-range, and a provenance marker. */
const CACHED = 'Solar wind excites atmospheric gases [1]. Displays cluster near the poles [1, 2][3]. '
    + 'The colours depend on altitude and gas [2]. Unverified claim [99] and general knowledge [*].';

/* Distinguishable fallback answer served by /stream when cacheBroken is set,
   so a fall-through page can be told apart from a cached paint. */
const FALLBACK_TEXT = 'This fallback answer is served after the cache route failed.';

/* Live mutation flag, mirroring cachee2e.mjs: flipping it to `true` 500s the
   cached-answer route and the frontend must fall through to generation (the
   CACHE OUTAGE FALL-THROUGH section below pins that). It used to be a dead
   declaration with zero references -- flipping it changed nothing, which is a
   false-green mechanism for any mutation campaign keyed on it. */
let cacheBroken = false;
const srv = http.createServer(async (req, res) => {
    const u = new URL(req.url, 'http://x');
    if (u.pathname === '/super-ai-overview/cached-answer') {
        if (cacheBroken) { res.writeHead(500, { 'Content-Type': 'text/plain' }); res.end('boom'); return; }
        res.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify({ answer: CACHED, created_at: 1, age_sec: 1.0 }));
        return;
    }
    if (u.pathname === '/super-ai-overview/stream') {
        /* A healthy run must never reach here: a cache hit spends no
           generation. With cacheBroken the cached route 500s and the
           frontend falls through to generation, so this serves the
           distinguishable fallback answer instead. */
        res.writeHead(200, { 'Content-Type': 'text/event-stream' });
        res.end(cacheBroken ? FALLBACK_TEXT : 'STREAM_SHOULD_NOT_BE_CALLED');
        return;
    }
    if (u.pathname === '/favicon_proxy') {
        res.writeHead(200, { 'Content-Type': 'image/gif' });
        res.end(Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64'));
        return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
    res.end(wrap(cardHtml({ context: 'ctx', urls: URLS, sources: SOURCES }), 'light'));
});
await new Promise(r => srv.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${srv.address().port}`;

const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
const page = await browser.newPage();
const errors = [], reqs = [];
page.on('pageerror', e => errors.push(String(e)));
page.on('request', r => reqs.push(r.url()));
page.on('console', m => { if (m.type() === 'error' && !/super-ai-overview\/cached-answer|404 \(Not Found\)/.test(m.text())) errors.push('console: ' + m.text()); });
await page.setViewport({ width: 1100, height: 900 });
await page.goto(`${base}/search?q=aurora&n=${Math.random()}`, { waitUntil: 'domcontentloaded' });

/* Wait for the cached paint: cursor gone and text stable. */
const t0 = Date.now();
let st = null, stable = 0, len0 = -1;
while (Date.now() - t0 < 20000) {
    st = await page.evaluate(() => {
        const box = document.getElementById('sxng-stream-box');
        const data = document.getElementById('sxng-stream-data');
        if (!box || !data) return { shown: false, done: false, len: 0 };
        return { shown: box.style.display !== 'none', done: !data.querySelector('.sxng-cursor'),
                 len: data.textContent.trim().length };
    }).catch(() => null);
    if (st && st.shown && st.done && st.len > 40) {
        stable = (st.len === len0) ? stable + 1 : 0; len0 = st.len;
        if (stable >= 2) break;
    } else { stable = 0; len0 = -1; }
    await new Promise(r => setTimeout(r, 150));
}

console.log('\n=== CACHE HIT PATH ===');
ok(reqs.some(u => u.includes('/super-ai-overview/cached-answer')), 'asked the cache first');
ok(!reqs.some(u => u.includes('/super-ai-overview/stream')), 'did NOT spend a generation on a cache hit');
ok(st && st.shown && st.len > 40, 'cached answer painted', JSON.stringify(st));

const badges = await page.evaluate(() => [...document.querySelectorAll('.sxng-cite')].map(n => ({
    cls: n.className,
    label: (n.querySelector('.sxng-cite-label') || {}).textContent || '',
    more: (n.querySelector('.sxng-cite-more') || {}).textContent || '',
    raw: n.__sxng_cite_text || '',
    picked: (n.__sxng_cite ? n.__sxng_cite.picked : []).map(p => p.n),
    h: Math.round(n.querySelector('.sxng-cite-btn').getBoundingClientRect().height),
    lh: parseFloat(getComputedStyle(n.closest('.sxng-md-p') || n).lineHeight) || 0,
})));
console.log('  (badges: ' + JSON.stringify(badges.map(b => b.raw + '=' + b.label + b.more)) + ')');

/* Three resolved badges -- [1], the adjacent run [1, 2][3], and [2] -- plus one
   placeholder pill for [99]. The placeholder is a badge too: an unresolvable
   marker is still rendered, just not as raw "[99]" text. [*] is dropped. */
const resolved = badges.filter(b => !/sxng-cite-unresolved/.test(b.cls));
const unresolved = badges.filter(b => /sxng-cite-unresolved/.test(b.cls));
ok(resolved.length === 3, 'three resolved badges from the cached text', JSON.stringify(badges.map(b => b.raw)));
ok(resolved.map(b => b.raw).join('|') === '[1]|[1, 2][3]|[2]', 'each badge keeps the literal markers it replaced',
   JSON.stringify(resolved.map(b => b.raw)));
ok(resolved[0].label === 'en.wikipedia.org' && resolved[0].more === '', 'single source: domain, no count', JSON.stringify(resolved[0]));
ok(resolved[1].label === 'en.wikipedia.org' && resolved[1].more === '+2',
   'adjacent run collapses with the right extra count', JSON.stringify(resolved[1]));
ok(unresolved.length === 1 && unresolved[0].raw === '[99]' && unresolved[0].label === 'unknown',
   'the out-of-range marker became one placeholder pill, not raw text', JSON.stringify(unresolved));
ok(badges.length === 4, 'four badge nodes total (3 resolved + 1 placeholder)', JSON.stringify(badges.map(b => b.cls)));
ok(resolved.every(b => b.picked.every(n => n >= 1 && n <= URLS.length)), 'resolved indices in range', JSON.stringify(resolved.map(b => b.picked)));
ok(badges.every(b => b.h <= b.lh + 1 || b.lh === 0), 'badge fits one line-height', JSON.stringify(badges.map(b => [b.h, b.lh])));
const text = await page.evaluate(() => document.getElementById('sxng-stream-data').textContent);
/* THE CENTRAL ASSERTION OF THE PLACEHOLDER PILL: no marker text at all survives
   on the cached path. An earlier build left the unresolvable "[99]" as literal
   prose, which is the raw-RAG-source bleed the pill exists to remove -- and the
   cached path was the worst offender, since a replayed answer has prose whose
   indices were assigned by a run that is long gone. */
ok(!/\[\d{1,2}(?:\s*,\s*\d{1,2})*\]/.test(text), 'no numeric marker text leaks on the cached path',
   (text.match(/\[\d[^\]]*\]/g) || []).join(','));
ok(!text.includes('[*]'), 'provenance marker dropped on the cached path');
ok(text.includes('Unverified claim') && text.includes('unknown'),
   'the unresolvable claim keeps an affordance instead of raw markup',
   JSON.stringify(text.slice(text.indexOf('Unverified'), text.indexOf('Unverified') + 46)));
/* The copy contract still pastes what the model wrote, markers included. */
ok(unresolved[0].raw === '[99]', 'the placeholder still hands its marker to the copy walker',
   JSON.stringify(unresolved[0].raw));

/* Block wrappers: the cached path must wrap per block, or a reloaded answer
   lays out differently from a streamed one (headings lose their top air). */
const wrapped = await page.evaluate(() => {
    const data = document.getElementById('sxng-stream-data');
    const kids = [...data.children];
    return { n: kids.length, allBlk: kids.every(k => k.classList.contains('sxng-md-blk')) };
});
ok(wrapped.n >= 1 && wrapped.allBlk, 'every cached block is wrapped in div.sxng-md-blk', JSON.stringify(wrapped));

console.log('\n=== HOVER MENU ON THE CACHED PATH ===');
const collapsedIdx = badges.findIndex(b => b.raw === '[1, 2][3]');
ok(collapsedIdx >= 0, 'the adjacent run collapsed into one badge', JSON.stringify(badges.map(b => b.raw)));
await page.evaluate((i) => {
    const all = document.querySelectorAll('.sxng-cite');
    all[i].setAttribute('data-probe', '1');
}, collapsedIdx);
await page.hover('.sxng-cite[data-probe="1"] .sxng-cite-btn');
await new Promise(r => setTimeout(r, 900));
const menu = await page.evaluate(() => {
    const el = document.querySelector('body > .sxng-cite-menu.sxng-cite-menu-open');
    if (!el) return null;
    const cs = getComputedStyle(el), box = el.getBoundingClientRect();
    return { pos: cs.position, vis: cs.visibility,
             onscreen: box.top >= 0 && box.bottom <= innerHeight + 1 && box.left >= 0 && box.right <= innerWidth + 1,
             rows: [...el.querySelectorAll('.sxng-cite-item')].map(a => ({
                 href: a.href,
                 label: (a.querySelector('.sxng-cite-domain') || {}).textContent || '',
                 snip: (a.querySelector('.sxng-cite-snip') || {}).textContent || '',
                 clamp: (a.querySelector('.sxng-cite-snip') ? getComputedStyle(a.querySelector('.sxng-cite-snip')).webkitLineClamp : ''),
                 icon: (() => { const i = a.querySelector('.sxng-cite-fav img'); return !!i && i.complete && i.naturalWidth > 0; })(),
                 letter: !!a.querySelector('.sxng-cite-fav-initial'),
                 rel: a.getAttribute('rel'), target: a.getAttribute('target'),
             })) };
});
ok(!!menu && menu.pos === 'fixed' && menu.vis === 'visible', 'menu opens from a cached badge', JSON.stringify(menu && [menu.pos, menu.vis]));
if (menu) {
    ok(menu.rows.length === 3, 'collapsed run lists all three sources', menu.rows.length);
    const row = (i) => menu.rows[i] || {};
    ok(row(0).label === 'Aurora - Wikipedia', 'row shows the stored title', row(0).label);
    ok(/collisions between gaseous/.test(row(1).snip || ''), 'row shows the stored snippet', (row(1).snip || '').slice(0, 40));
    ok(menu.rows.filter(r => r.snip).every(r => r.clamp === '2'),
       'rows with a snippet clamp to two lines', JSON.stringify(menu.rows.map(r => [r.snip ? 'has' : 'none', r.clamp])));
    ok(row(2).label === 'solarstorms.org', 'missing title falls back to hostname', row(2).label);
    ok(row(2).letter && !row(2).icon, 'missing favicon falls back to a letter', JSON.stringify(row(2)));
    ok(!row(2).snip, 'empty snippet adds no line', JSON.stringify(row(2)));
    ok(menu.rows.every(r => r.rel === 'noopener noreferrer' && r.target === '_blank'), 'links hardened', JSON.stringify(menu.rows.map(r => [r.rel, r.target])));
    ok(menu.onscreen, 'menu fully on screen');
    ok(reqs.filter(u => u.includes('/favicon_proxy')).length >= 1, 'icons fetched through the proxy route');
}

/* Copy must yield what the model wrote, on the cached path too. */
{
    await spyClipboard(page);
    await page.evaluate(() => document.getElementById('btn-copy').click());
    await new Promise(r => setTimeout(r, 400));
    const clip = await page.evaluate(() => window.__clip);
    ok(typeof clip === 'string' && clip.includes('[1, 2][3]'), 'copy pastes the literal markers', String(clip).slice(0, 120));
    ok(typeof clip === 'string' && !/\+\d/.test(clip) && !clip.includes('wikipedia.org'), 'copy carries no badge chrome', String(clip).slice(0, 120));
}

ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 3)));

/* ---- CACHE OUTAGE FALL-THROUGH: makes cacheBroken a LIVE mutation point ----
   cachee2e.mjs gates the same flag over a 500 on the cached-answer route and
   asserts the frontend falls through to generation. Wired here too, so
   flipping the flag to `true` actually breaks the cached route and this
   section turns red if the fall-through path regresses. */
console.log('\n=== CACHE OUTAGE FALL-THROUGH (cacheBroken coverage) ===');
{
    cacheBroken = true;
    const p2 = await browser.newPage();
    const p2errors = [], p2reqs = [];
    p2.on('pageerror', e => p2errors.push(String(e)));
    p2.on('console', m => { if (m.type() === 'error') p2errors.push('console: ' + m.text()); });
    p2.on('request', r => p2reqs.push(r.url()));
    await p2.setViewport({ width: 1100, height: 900 });
    await p2.goto(`${base}/search?q=aurora&n=${Math.random()}`, { waitUntil: 'domcontentloaded' });
    let st2 = null, stable2 = 0, len2 = -1;
    const t2 = Date.now();
    while (Date.now() - t2 < 20000) {
        st2 = await p2.evaluate(() => {
            const box = document.getElementById('sxng-stream-box');
            const data = document.getElementById('sxng-stream-data');
            if (!box || !data) return { shown: false, done: false, len: 0 };
            return { shown: box.style.display !== 'none', done: !data.querySelector('.sxng-cursor'),
                     len: data.textContent.trim().length };
        }).catch(() => null);
        if (st2 && st2.shown && st2.done && st2.len > 20) {
            stable2 = (st2.len === len2) ? stable2 + 1 : 0; len2 = st2.len;
            if (stable2 >= 2) break;
        } else { stable2 = 0; len2 = -1; }
        await new Promise(r => setTimeout(r, 150));
    }
    ok(p2reqs.some(x => x.includes('/super-ai-overview/cached-answer')), 'outage: the cache was asked first', JSON.stringify(p2reqs.slice(0, 4)));
    ok(p2reqs.some(x => x.includes('/super-ai-overview/stream')), 'outage: fell through to generation', JSON.stringify(p2reqs.slice(0, 6)));
    const txt2 = await p2.evaluate(() => (document.getElementById('sxng-stream-data') || {}).textContent || '');
    ok(txt2.includes(FALLBACK_TEXT), 'outage: the fallback answer rendered', JSON.stringify(txt2.slice(0, 120)));
    ok(!p2errors.some(e => !/500|Failed to load resource/.test(e)), 'outage: only the expected cache 500 surfaced', JSON.stringify(p2errors.slice(0, 3)));
    await p2.close();
    cacheBroken = false;
}

await browser.close();
srv.close();
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
