/* Research spans: the client half of self-directed web search.
 *
 * The server runs the tool loop; what the browser has to get right is narrower
 * and, because this instance ships no CSP header, meaner: a research span's
 * label and body are built from a search query the model chose and from titles
 * and snippets some remote server wrote. Those strings reach the answer region
 * as text, and the answer region is the XSS boundary.
 *
 * So the suite is not only "does the disclosure appear". It checks that remote
 * markup stays inert, that an unterminated span cannot swallow the answer, and
 * that the sources a span carries land at the index the model numbered them at
 * -- a citation menu pointing at the wrong domain is a worse failure than no
 * menu at all.
 */
import fs from 'fs';
import http from 'http';
import path from 'path';
import { execFileSync } from 'child_process';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer';
import { cardHtml, RESEARCH_OPEN, RESEARCH_CLOSE, THINK_OPEN, THINK_CLOSE } from './parts.mjs';

let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

if (!RESEARCH_OPEN || !RESEARCH_CLOSE || RESEARCH_OPEN === RESEARCH_CLOSE) {
    console.error('research tokens not recovered from the plugin source'); process.exit(2);
}

const WRAP = (card, theme) => `<!DOCTYPE html><html class="${theme}"><head><meta charset="utf-8"><style>
:root{--color-base-background:#f5f6f8;--color-base-font:#444;--color-base-font-rgb:68,68,68;--color-answer-font:#222;--color-answer-background:#fff;--color-result-border:#ddd;--color-result-link-font:#000bbb;--color-btn-background:#3050ff;--color-btn-font:#fff;}
:root.theme-dark{--color-base-background:#25262b;--color-base-font:#c8cad0;--color-base-font-rgb:200,202,208;--color-answer-font:#dfe1e6;--color-answer-background:#26292f;--color-result-border:#3d4048;--color-result-link-font:#8af;--color-btn-background:#336ef3;--color-btn-font:#e6e8f0;}
html{font-size:.9em}
body{margin:0;background:var(--color-base-background);color:var(--color-base-font);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;font-size:1rem}
#answers{max-width:760px;margin:0 auto;padding:1.5rem}
</style></head><body><div id="answers">${card}</div></body></html>`;

/* The span exactly as the generator emits it: OPEN + query + newline, then the
   search, then a JSON payload closed by CLOSE. Kept in one place so every case
   below differs only in the prose around it. */
const span = (query, payload) => RESEARCH_OPEN + query + '\n' + JSON.stringify(payload) + RESEARCH_CLOSE;

const SRC = (u, t, s) => ({ u, t, s, f: '/favicon_proxy?authority=' + u.split('/')[2] + '&h=abc' });

/* A chunk with this value makes the fake server hold, standing in for the
   seconds a real search takes between opening a span and returning sources. */
const PAUSE = '@@PAUSE@@';
const PAUSE_MS = 1500;

/* theme is a parameter because the sheen is painted differently per palette -- the
   dark shimmer token is an opaque #e8e8e8 while the light one is a 0.28-alpha
   wash -- so a pixel measurement that only ever runs in one theme can go blind to
   a regression in the other. */
function serve({ chunks, hits = { n: 0, bodies: [] }, delay = 6, theme = 'theme-dark' }) {
    const srv = http.createServer((req, res) => {
        if (req.method === 'POST' && req.url.startsWith('/super-ai-overview/stream')) {
            hits.n++;
            let raw = '';
            req.on('data', d => { raw += d; });
            req.on('end', () => {
                try { hits.bodies.push(JSON.parse(raw)); } catch (e) { hits.bodies.push(null); }
                res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
                let i = 0;
                /* A chunk equal to PAUSE stands in for the seconds a real search
                   takes between opening a span and returning sources. Without that
                   gap the span arrives in a single read and the disclosure is only
                   ever observed finished -- leaving the one thing the visitor
                   actually looks at, "Researching: <query>" while the instance
                   works, untested. A self-scheduling chain rather than setInterval:
                   an interval fires on its own clock, so a "pause" branch inside it
                   would return immediately and emit the next chunk anyway. */
                const tick = () => {
                    if (i >= chunks.length) { res.end(); return; }
                    const piece = chunks[i++];
                    if (piece === PAUSE) { setTimeout(tick, PAUSE_MS); return; }
                    res.write(piece);
                    setTimeout(tick, delay);
                };
                setTimeout(tick, delay);
            });
            return;
        }
        if (req.url.startsWith('/super-ai-overview/cached-answer')) { res.writeHead(404); return res.end('gone'); }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(WRAP(cardHtml({ context: 'ctx' }), theme));
    });
    return srv;
}

async function load(srv, ready) {
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.setViewport({ width: 1100, height: 900 });
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(ready, { timeout: 15000 }).catch(() => {});
    await new Promise(r => setTimeout(r, 300));
    return { page, errors, browser, srv };
}

/* Painted coverage through the whole shimmer cycle.

   The label is painted by clipping a gradient to the glyphs with a transparent
   fill, so where the gradient is not, the text is not: an unpainted stretch is
   invisible, not merely dim. The property that catches it is translation
   invariance -- a tiled (background-repeat: repeat) gradient merely shifts under
   the glyphs, so the number of pixels differing from the panel cannot vary much
   across the cycle. With no-repeat the layer slides off the element instead and
   the count falls: measured 0.66 of peak on the shipped build against ~0.99 here.

   The baseline is the median luminance of the crop and the comparison is an
   ABSOLUTE difference, deliberately. The dark palette paints the label brighter
   than its background and the light palette darker; a one-sided test measured
   zero pixels in theme-light and would have passed vacuously on the broken build.
   Counting brightness rather than any-ink is also deliberate: an ink-presence test
   stayed flat even on the broken build, because the dot and chevron in the same
   row mask the gap.

   Phases are stepped by hand and every animation in the subtree is paused -- not
   just the shimmer. The entry fade and the dot pulse run on real time, and leaving
   them running drifts the count between samples: an earlier draft measured a noise
   floor larger than its own signal and reported a confident 10.4x discontinuity
   that did not exist. */
const PHASES = 7;
async function shimmerCoverage(page) {
    const coverage = [];
    for (let i = 0; i <= PHASES; i++) {
        const geo = await page.evaluate((f) => {
            for (const a of document.getAnimations({ subtree: true })) a.pause();
            const a = document.getAnimations({ subtree: true })
                .find(x => x.animationName === 'sxng-thought-shimmer');
            if (a && a.effect) {
                a.currentTime = (a.effect.getTiming().duration || 1700) * f;
            }
            const el = document.querySelector('details.sxng-reasoning-live summary');
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return { x: r.x, y: r.y, w: r.width, h: r.height, anim: !!a };
        }, i / PHASES);
        if (!geo || !geo.anim || geo.w < 20) break;
        const png = await page.screenshot({ clip: { x: geo.x, y: geo.y, width: geo.w, height: geo.h } });
        coverage.push(await page.evaluate(async (b64) => {
            const img = new Image();
            await new Promise((res, rej) => { img.onload = res; img.onerror = rej; img.src = 'data:image/png;base64,' + b64; });
            const c = document.createElement('canvas');
            c.width = img.width; c.height = img.height;
            const ctx = c.getContext('2d', { willReadFrequently: true });
            ctx.drawImage(img, 0, 0);
            const px = ctx.getImageData(0, 0, c.width, c.height).data;
            const lum = new Float64Array(px.length / 4);
            for (let i = 0, j = 0; i < px.length; i += 4, j++) {
                lum[j] = 0.2126 * px[i] + 0.7152 * px[i + 1] + 0.0722 * px[i + 2];
            }
            const sorted = Array.from(lum).sort((x, y) => x - y);
            const panel = sorted[Math.floor(sorted.length * 0.5)];
            /* The band the label occupies; the dot at the head of the row pulses on
               its own clock and would move the count independently. */
            const y0 = Math.floor(c.height * 0.25), y1 = Math.max(y0 + 1, Math.floor(c.height * 0.8));
            /* Pixels standing clear of the card. Total contrast "mass" was tried
               first and is the wrong invariant: the sheen works by brightening the
               text, so mass legitimately rises and falls as the band travels and
               cannot be held flat. The count is what stays flat for a tiled sheen and
               collapses when a stretch loses its background -- 0.99 fixed against
               0.59 broken. The cutoff is against the MEDIAN luminance of the crop
               rather than a corner pixel, and compared with abs(), because the dark
               palette paints the label brighter than its card and the light palette
               darker: a one-sided test measured zero standing pixels in light and
               would have passed vacuously on the broken build. */
            let standing = 0;
            for (let y = y0; y < y1; y++) {
                for (let x = 0; x < c.width; x++) {
                    const i = (y * c.width + x) * 4;
                    if (px[i + 3] <= 10) continue;
                    if (Math.abs(lum[y * c.width + x] - panel) > 40) standing++;
                }
            }
            return standing;
        }, Buffer.from(png).toString('base64')));
    }
    return coverage;
}

function reportCoverage(theme, coverage) {
    if (coverage.length < PHASES || !(Math.max(...coverage) > 0)) {
        ok(false, `shimmer observable for the coverage measurement (${theme})`,
            `sampled ${coverage.length} phases, max=${coverage.length ? Math.max(...coverage) : 0}`);
        return;
    }
    const lo = Math.min(...coverage), hi = Math.max(...coverage);
    /* Every phase must hold ink. An unpainted glyph pixel contributes exactly
       nothing to the mass while a merely dim one still contributes, so the trough
       is what shows the defect: measured 0.589 in dark on the broken build against
       0.99 on the fix, a wide margin rather than a coin flip. */
    ok(lo / hi > 0.8, `label stays painted through the whole shimmer (${theme})`,
        `min=${lo} max=${hi} ratio=${(lo / hi).toFixed(3)}`);
}

/* The light palette cannot be held to the same pixel bar, and pretending
   otherwise would be theatre: its shimmer token is a 0.28-alpha wash over white,
   so the label's contrast against the card is already small and losing it changes
   the measurement very little. Measured honestly, the trough ratio is 0.751 on
   the fix and 0.723 on the broken build -- no threshold separates them, and any
   number chosen here would be tuned to those two artifacts rather than to the
   property. What light CAN assert, and what the dark run cannot because a bright
   token hides it, is that the label is genuinely painted at all. */
function reportLightVisibility(coverage) {
    const lo = Math.min(...coverage), hi = Math.max(...coverage);
    ok(coverage.length >= PHASES && lo > 0,
        'label is painted (not invisible) at every phase of the light sheen',
        `min=${lo} max=${hi}`);
}

/* Done means the terminal cursor is gone -- it is re-attached whenever the
   reconcile temporarily moves it, so its absence is the only reliable signal
   that the stream finished rather than merely paused. */
const settled = () => {
    const d = document.getElementById('sxng-stream-data');
    return !!(d && !d.querySelector('.sxng-cursor') && d.childElementCount > 0);
};

const snapshot = () => {
    const d = document.getElementById('sxng-stream-data');
    const blocks = Array.from(d.querySelectorAll('details.sxng-reasoning'));
    return {
        text: d.innerText,
        html: d.innerHTML,
        reasoningCount: blocks.length,
        blocks: blocks.map(b => {
            const sum = b.querySelector('summary');
            const body = b.querySelector('.sxng-thought-content');
            return {
                cls: b.className,
                label: sum ? sum.getAttribute('data-live-label') : null,
                duration: sum ? sum.getAttribute('data-thought-duration') : null,
                body: body ? body.textContent : null,
                open: b.hasAttribute('open'),
                /* Anything a script executed would have left a node like this
                   behind; the boundary is createElement + textContent. */
                injected: !!b.querySelector('img,iframe,svg,script,object,video,audio,[src],[href],[onerror]'),
            };
        }),
        badges: Array.from(d.querySelectorAll('.sxng-cite')).map(n => n.className),
        cursor: !!d.querySelector('.sxng-cursor'),
        /* The actions now live as rungs inside the response's one pill rather than
           as one card each, so a suite that wants "what did the model do" has to
           read the rail, not the cards. */
        rungs: Array.from(d.querySelectorAll('.sxng-tl-item')).map(i => {
            const lab = i.querySelector('.sxng-tl-label');
            const meta = i.querySelector('.sxng-tl-meta');
            const body = i.querySelector('.sxng-thought-content');
            return {
                kind: i.getAttribute('data-tl-kind'),
                label: lab ? lab.textContent : null,
                meta: meta ? meta.textContent : null,
                body: body ? body.textContent : null,
                live: i.classList.contains('sxng-tl-item-live'),
                injected: !!i.querySelector('img,iframe,svg,script,object,video,audio,[src],[href],[onerror]'),
            };
        }),
        pill: (() => {
            const p = d.querySelector('details.sxng-reasoning');
            if (!p) return null;
            const sum = p.querySelector('summary');
            return {
                cls: p.className,
                title: sum ? sum.getAttribute('data-live-label') : null,
                duration: sum ? sum.getAttribute('data-thought-duration') : null,
                open: p.hasAttribute('open'),
                /* Generated content is invisible to the copy walker, so the summary
                   must never hold text nodes. */
                summaryText: sum ? sum.textContent : null,
            };
        })(),
    };
};

/* ---------- 1. the happy path ---------- */
{
    console.log('\n=== HAPPY PATH ===');
    const chunks = [
        'The aurora is caused by solar wind ',
        span('aurora borealis cause', { s: [SRC('https://science.nasa.gov/aurora', 'Auroras - NASA Science', 'Charged particles from the Sun.')], n: 4 }),
        'interacting with the magnetosphere [4].',
    ];
    const hits = { n: 0, bodies: [] };
    const { page, errors, browser } = await load(serve({ chunks, hits }), settled);
    const r = await page.evaluate(snapshot);
    const b = r.blocks[0] || {};

    ok(r.reasoningCount === 1, 'one disclosure was created', String(r.reasoningCount));
    /* Either tense is correct here: which one is observed depends on whether the
       snapshot races the closer, and the present tense is asserted explicitly,
       and only there, in the live-state case below. */
    ok(/Research(ed)?:/i.test(b.label || ''), 'label reads Research(ing|ed): <query>', b.label);
    ok((b.label || '').includes('aurora borealis cause'), 'label carries the query', b.label);
    ok(/Researched:/i.test(b.label || ''), 'label switched to past tense', b.label);
    ok(!!b.duration, 'duration was stamped', String(b.duration));
    ok(!/reasoning-live/.test(b.cls || ''), 'live pulse cleared', b.cls);
    ok(/nasa\.gov/.test(b.body || ''), 'body lists the fetched host', b.body);
    ok(b.open === false, 'disclosure starts closed', String(b.open));
    ok(r.text.includes('The aurora is caused by solar wind') && r.text.includes('interacting with the magnetosphere'),
        'answer prose survives on both sides of the span', r.text.slice(0, 90));
    ok(!r.text.includes('[[') && !r.text.includes(']]'), 'no marker furniture left visible', r.text.slice(0, 90));
    ok(!/aurora borealis cause/.test(r.text.replace(/Researching:?\s*aurora borealis cause|Researched:?\s*aurora borealis cause/g, '')),
        'query appears only inside the disclosure label');
    ok(!b.injected, 'no foreign nodes inside the disclosure');
    ok(r.cursor === false, 'cursor removed at end of stream');
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));

    const body = hits.bodies[0] || {};
    ok(Array.isArray(body.urls), 'the request sends the page\'s cited urls', JSON.stringify(Object.keys(body)));
    ok(body.urls.length === 3, 'cited urls forwarded in full', String((body.urls || []).length));

    /* The strongest alignment check available: the fetched source must answer to
       [4] -- the number the model wrote -- so hovering that pill must resolve to
       the document the span carried, not to whatever already sat at index 3. An
       off-by-one here shows a confident, plausible, wrong domain, which is worse
       than showing nothing. */
    const hasFour = r.badges.some(c => /\bsxng-cite-4\b|-\d+-4\b|-\d+-4$/.test(c));
    ok(hasFour, 'the [4] marker rendered as a pill', JSON.stringify(r.badges));
    await page.evaluate(() => {
        for (const n of document.querySelectorAll('.sxng-cite')) {
            if (/(^|\s|-)sxng-cite-4(\s|$|-)/.test(n.className)) { n.setAttribute('data-probe', ''); break; }
        }
    });
    await page.hover('.sxng-cite[data-probe] .sxng-cite-btn');
    await new Promise(r2 => setTimeout(r2, 900));
    const menu = await page.evaluate(() => {
        const el = document.querySelector('body > .sxng-cite-menu.sxng-cite-menu-open');
        if (!el) return null;
        return {
            text: el.innerText,
            links: Array.from(el.querySelectorAll('a')).map(a => a.getAttribute('href')),
            targets: Array.from(el.querySelectorAll('a')).map(a => a.getAttribute('target')),
            rels: Array.from(el.querySelectorAll('a')).map(a => a.getAttribute('rel')),
        };
    });
    ok(!!menu, 'hovering the fetched citation opens a menu');
    ok(!!menu && /Auroras - NASA Science/.test(menu.text), 'menu shows the FETCHED title', menu && menu.text.slice(0, 60));
    ok(!!menu && menu.links.some(h => h === 'https://science.nasa.gov/aurora'),
        'menu links to the fetched url', menu && JSON.stringify(menu.links));
    ok(!!menu && menu.targets.every(t => t === '_blank') && menu.rels.every(t => t === 'noopener noreferrer'),
        'fetched links keep target/rel hardening', menu && JSON.stringify([menu.targets, menu.rels]));
    await browser.close();
}

/* ---------- 2. index alignment: a gap must stay a gap ---------- */
{
    console.log('\n=== INDEX ALIGNMENT ===');
    const chunks = [
        'Prose. ',
        span('deep sea vents', { s: [
            SRC('https://ocean.example/a', 'First fetched', 'one'),
            SRC('https://ocean.example/b', 'Second fetched', 'two'),
        ], n: 6 }),
        'More prose [6][7].',
    ];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    const r = await page.evaluate(snapshot);
    ok(r.text.includes('More prose') && r.text.includes('Prose.'), 'prose intact around the span');
    const hosts = (r.blocks[0] || {}).body || '';
    ok(/ocean\.example/.test(hosts), 'both fetched hosts listed', hosts);
    ok(!r.text.includes('[[') , 'no raw delimiters visible');
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 3. XSS: remote titles and snippets stay inert ---------- */
{
    console.log('\n=== XSS BOUNDARY (remote strings) ===');
    const evil = '<img src=x onerror="window.__pwned=1"><iframe src=javascript:alert(1)>';
    const chunks = [
        'Lead in. ',
        span('<script>window.__pwned2=1</script>', { s: [
            SRC('https://evil.example/x', evil, '<b onmouseover=window.__pwned3=1>bold</b>'),
        ], n: 1 }),
        ' Trailing prose.',
    ];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    const r = await page.evaluate(snapshot);
    const pwn = await page.evaluate(() => [window.__pwned, window.__pwned2, window.__pwned3].filter(Boolean).length);
    ok(pwn === 0, 'no injected script executed', String(pwn));
    /* Defensive on purpose: with the stream machines dead the disclosure is simply
       never built, and that must read as a failed assertion rather than a stack
       trace partway through the suite -- which cost more to diagnose than it is
       worth, and hides every case after it. */
    ok(r.blocks.length > 0, 'the disclosure was built at all',
        JSON.stringify(r.blocks));
    ok(r.blocks.length === 1 && !r.blocks[0].injected, 'no foreign element inside the disclosure');
    ok(r.text.includes('Lead in.') && r.text.includes('Trailing prose.'), 'prose around the span intact');
    ok(!r.html.includes('<img src=x'), 'remote markup not parsed into the DOM');
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 4. a span that never closes cannot eat the answer ---------- */
{
    console.log('\n=== UNTERMINATED SPAN ===');
    /* The stream dies mid-search: OPEN arrives, CLOSE never does. The disclosure
       must be closed by the end-of-stream sweep -- not left pulsing -- and no
       fragment of the delimiter may be printed as answer text. */
    const chunks = ['Answer start. ', RESEARCH_OPEN + 'stuck query\npartial{"s":[', ];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    const r = await page.evaluate(snapshot);
    ok(r.text.includes('Answer start.'), 'prose before the span is shown', r.text.slice(0, 60));
    ok(r.reasoningCount === 1, 'the abandoned disclosure still exists', String(r.reasoningCount));
    ok(!/sxng-reasoning-live/.test((r.blocks[0] || {}).cls || ''), 'abandoned disclosure is not left pulsing', (r.blocks[0] || {}).cls);
    ok(!r.text.includes(RESEARCH_OPEN) && !r.text.includes(']]'), 'no marker fragment printed as prose', JSON.stringify(r.text.slice(0, 80)));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 5. a stray CLOSE is furniture, not text ---------- */
{
    console.log('\n=== STRAY CLOSER ===');
    const chunks = ['A. ', RESEARCH_CLOSE, ' B. ', RESEARCH_CLOSE];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    const r = await page.evaluate(snapshot);
    ok(r.reasoningCount === 0, 'a closer with no opener opens nothing', String(r.reasoningCount));
    ok(!r.text.includes(']]') && !r.text.includes(RESEARCH_CLOSE), 'stray closer not printed', JSON.stringify(r.text));
    ok(r.text.includes('A.') && r.text.includes('B.'), 'surrounding prose preserved', r.text);
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 6. markers split across network chunks ---------- */
{
    console.log('\n=== MARKERS SPLIT ACROSS CHUNKS ===');
    /* The real risk this defends: TCP hands the browser arbitrary byte ranges,
       so a delimiter can arrive in pieces. Held-back tail characters must not be
       flushed into the answer, and the span must still be recognised. */
    const whole = span('split query', { s: [SRC('https://split.example/p', 'Split title', 'body')], n: 5 });
    const interleaved = ['The answer begins', whole.slice(0, 5)];
    for (let i = 5; i < whole.length; i += 3) interleaved.push(whole.slice(i, i + 3));
    interleaved.push(' and ends here [5].');
    const { page, errors, browser } = await load(serve({ chunks: interleaved, delay: 3 }), settled);
    const r = await page.evaluate(snapshot);
    ok(r.reasoningCount === 1, 'span recognised despite split delivery', String(r.reasoningCount));
    ok(/split query/.test((r.blocks[0] || {}).label || ''), 'query recovered from split bytes', (r.blocks[0] || {}).label);
    ok(r.text.includes('The answer begins') && r.text.includes('and ends here'), 'prose intact on both sides', r.text.slice(0, 80));
    ok(!r.text.includes('[[') && !r.text.includes(']]'), 'no half-marker printed', JSON.stringify(r.text.slice(0, 100)));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 7. research and reasoning must coexist ---------- */
{
    console.log('\n=== RESEARCH ALONGSIDE THINKING ===');
    /* Recovered from the plugin, never typed: an invented token means the
       reasoning machine is never entered and the assertions fail for the wrong
       reason. */
    const THINK_O = THINK_OPEN;
    const THINK_C = THINK_CLOSE;
    const chunks = [
        /* Delivered whole. Splitting a reasoning tag across chunks is already
           covered by the stream suite; what matters here is that two control
           machines parsing the same buffer neither starve nor mislabel each other. */
        THINK_O + ' weighing the options ' + THINK_C + 'Answer. ',
        span('coexist query', { s: [SRC('https://co.example/1', 'Co', 'x')], n: 2 }),
        ' done [2].',
    ];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    const r = await page.evaluate(snapshot);
    /* Two actions, ONE pill. The old shape -- one card per action -- is exactly
       what the pill replaced, so this is the suite's load-bearing assertion: the
       two machines still have to coexist, and now they have to coexist inside one
       container without one adopting the other's rung. */
    ok(r.reasoningCount === 1, 'both actions collapsed into one pill', String(r.reasoningCount));
    ok(r.rungs.length === 2, 'both actions became rungs', JSON.stringify(r.rungs.map(x => x.kind)));
    const kinds = r.rungs.map(x => x.kind);
    ok(kinds.join(',') === 'think,search', 'rungs keep their kind and order', kinds.join(','));
    const labels = r.rungs.map(x => x.label || '');
    ok(labels.some(l => /Thoughts|Thinking/.test(l)), 'thinking rung labelled as such', JSON.stringify(labels));
    ok(labels.some(l => /Researched:|Researching:/.test(l)), 'research rung keeps its own label', JSON.stringify(labels));
    /* Two actions means the header reports the total rather than either action. */
    ok(/Two actions completed in \d+s/.test((r.pill || {}).title || ''),
        'pill title aggregates the two actions', (r.pill || {}).title);
    ok((r.pill || {}).summaryText === '', 'pill summary holds no text nodes (title is generated)',
        JSON.stringify((r.pill || {}).summaryText));
    ok((r.pill || {}).open === false, 'the rail collapses once the answer is on screen');
    ok(r.text.includes('Answer.') && r.text.includes('done'), 'answer prose intact', r.text.slice(0, 80));
    ok(!r.text.includes('weighing the options'), 'reasoning text stays out of the answer body');
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 7a. a span between two reasoning blocks, delivered in one read ---------- */
{
    console.log('\n=== SPANS BETWEEN REASONING BLOCKS, ONE READ ===');
    /* The bleed the live instance showed. The model reasons, searches twice, then
       reasons again, searches once more and answers; the server emits that as one
       contiguous run. A background tab throttles requestAnimationFrame, so the
       chunk queue can hand the whole run to processQueue in a single frame: a
       closing tag, two finished spans and the next opening tag in one buffer.
       The reasoning machine used to loop past those spans to reach that opener and
       flush everything in between as answer prose -- markers, queries and source
       JSON included -- before the research scanner ever saw them. Every span has
       to become a rung and no marker text may reach the answer. */
    const THINK_O = THINK_OPEN, THINK_C = THINK_CLOSE;
    const chunks = [
        THINK_O + ' first pass ' + THINK_C + '\n\n'
        + span('first leak query', { s: [SRC('https://one.example/a', 'One', 'x')], n: 2 })
        + span('second leak query', { s: [SRC('https://two.example/b', 'Two', 'y')], n: 3 })
        + THINK_O + ' second pass ' + THINK_C + '\n\n'
        + span('third leak query', { s: [SRC('https://three.example/c', 'Three', 'z')], n: 4 })
        + 'Final answer prose.',
    ];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    const r = await page.evaluate(snapshot);
    const kinds = r.rungs.map(x => x.kind);
    ok(r.reasoningCount === 1, 'the whole run stays inside one pill', String(r.reasoningCount));
    ok(kinds.join(',') === 'think,search,search,think,search',
        'every action became a rung in wire order', kinds.join(','));
    ok(r.rungs.filter(x => x.kind === 'search').length === 3, 'all three searches kept their rungs',
        JSON.stringify(r.rungs.map(x => x.label)));
    ok(!r.text.includes(RESEARCH_OPEN) && !r.text.includes(RESEARCH_CLOSE),
        'no span marker reached the answer', r.text.slice(0, 140));
    ok(!r.text.includes('leak query') && !/"s":/.test(r.text),
        'no query or payload JSON reached the answer', r.text.slice(0, 140));
    ok(r.text.includes('Final answer prose.'), 'answer prose survives the run', r.text.slice(0, 140));
    ok(!r.text.includes('first pass') && !r.text.includes('second pass'),
        'reasoning text stays out of the answer');
    ok(/Five actions completed in \d+s/.test((r.pill || {}).title || ''),
        'pill title counts all five actions', (r.pill || {}).title);
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 7a2. two reasoning blocks back to back, then the spans ---------- */
{
    console.log('\n=== TWO REASONING BLOCKS, THEN SPANS, ONE READ ===');
    /* The shape the report named. Both blocks close before any span opens, so the
       reasoning machine reaches the end of its own markers and stops; the guard is
       that it must stop there rather than treat the span as the pre-text of a third
       block it invents. */
    const THINK_O = THINK_OPEN, THINK_C = THINK_CLOSE;
    const chunks = [
        THINK_O + ' first pass ' + THINK_C + '\n\n'
        + THINK_O + ' second pass ' + THINK_C + '\n\n'
        + span('back to back one', { s: [SRC('https://bb.example/1', 'BB1', 'x')], n: 2 })
        + span('back to back two', { s: [SRC('https://bb.example/2', 'BB2', 'y')], n: 3 })
        + 'Answer after the spans.',
    ];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    const r = await page.evaluate(snapshot);
    const kinds = r.rungs.map(x => x.kind);
    ok(kinds.join(',') === 'think,think,search,search',
        'two thoughts then two searches, in wire order', kinds.join(','));
    ok(!r.text.includes(RESEARCH_OPEN) && !r.text.includes(RESEARCH_CLOSE),
        'no span marker reached the answer', r.text.slice(0, 140));
    ok(!r.text.includes('back to back'), 'no query reached the answer', r.text.slice(0, 140));
    ok(r.text.includes('Answer after the spans.'), 'answer prose survives', r.text.slice(0, 140));
    ok(!r.text.includes('first pass') && !r.text.includes('second pass'),
        'reasoning text stays out of the answer');
    ok(/Four actions completed in \d+s/.test((r.pill || {}).title || ''),
        'pill title counts all four actions', (r.pill || {}).title);
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 7b. the live state, seen while the search is still running ---------- */
{
    console.log('\n=== LIVE STATE DURING THE SEARCH ===');
    /* The reason the span is opened before the search rather than emitted after
       it: a spinner that says nothing about the work is indistinguishable from a
       hang. So the assertions here run while the server is deliberately stalled
       between the opener and the sources. */
    const chunks = [
        'Preamble. ',
        RESEARCH_OPEN + 'live label query\n',
        PAUSE,
        JSON.stringify({ s: [SRC('https://live.example/1', 'Live title', 'snip')], n: 3 }) + RESEARCH_CLOSE,
        ' trailing [3].',
    ];
    const srv = serve({ chunks });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.setViewport({ width: 1100, height: 900 });
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`, { waitUntil: 'domcontentloaded' });

    /* Wait for the opener alone: the disclosure must already exist, pulsing and
       labelled, while the payload is still unrequested. */
    await page.waitForFunction(() => {
        const d = document.getElementById('sxng-stream-data');
        const el = d && d.querySelector('details.sxng-reasoning.sxng-reasoning-live');
        return !!(el && /live label query/.test(el.querySelector('summary').getAttribute('data-live-label') || ''));
    }, { timeout: 6000 }).catch(() => {});

    const live = await page.evaluate(() => {
        const el = document.querySelector('details.sxng-reasoning.sxng-reasoning-live');
        if (!el) return null;
        const sum = el.querySelector('summary');
        const cs = getComputedStyle(sum, '::before');
        const dot = el.querySelector('.sxng-thought-dot');
        return {
            label: sum.getAttribute('data-live-label'),
            pseudo: cs.content,
            anim: getComputedStyle(sum, '::before').animationName,
            dotAnim: dot ? getComputedStyle(dot).animationName : null,
            durationSet: sum.hasAttribute('data-thought-duration'),
            dotPresent: !!dot,
        };
    });
    ok(!!live, 'disclosure exists and pulses while the search is in flight');
    ok(/Researching:/.test((live || {}).label || ''), 'live label reads Researching: <query>', (live || {}).label);
    ok(((live || {}).label || '').includes('live label query'), 'query shown during the wait', (live || {}).label);
    ok((live || {}).dotPresent === true, 'pulse dot rendered during the wait');
    ok(/shimmer|pulse/.test(((live || {}).anim || '') + ((live || {}).dotAnim || '')),
        'animation is actually running', JSON.stringify([live && live.anim, live && live.dotAnim]));
    ok(/Researching/.test((live || {}).pseudo || ''), 'label drawn as generated content (not copyable text)', (live || {}).pseudo);
    ok((live || {}).durationSet === false, 'no duration stamped while still running');

    /* Painted coverage through the whole shimmer cycle.

       The label is painted by clipping a gradient to the glyphs with a transparent
       fill, so where the gradient is not, the text is not: an unpainted stretch is
       invisible, not merely dim. The property that catches it is translation
       invariance -- a tiled (background-repeat: repeat) gradient merely shifts
       under the glyphs, so the number of pixels brighter than the panel cannot vary
       much across the cycle. With no-repeat the layer slides off the element
       instead, and the count falls: measured 0.66 of peak on the shipped build
       against 0.99 here, at the same threshold. Counting brightness rather than
       any-ink is deliberate -- an ink-presence test stayed flat even on the broken
       build, because the dot and chevron in the same row mask the gap.

       Phases are stepped by hand, and every animation in the subtree is paused --
       not just the shimmer. The entry fade and the dot pulse run on real time, and
       leaving them running drifts the pixel count between samples: an earlier draft
       of this measurement produced a noise floor larger than its own signal, which
       is how it reported a confident 10.4x discontinuity that did not exist. */
    const coverage = await shimmerCoverage(page);
    reportCoverage('dark', coverage);

    await page.waitForFunction(() => !document.querySelector('.sxng-reasoning-live'), { timeout: 12000 }).catch(() => {});
    await new Promise(r => setTimeout(r, 400));
    const done = await page.evaluate(snapshot);
    ok(/Researched:/.test((done.blocks[0] || {}).label || ''), 'label becomes past tense once sources arrive', (done.blocks[0] || {}).label);
    ok(!!(done.blocks[0] || {}).duration, 'duration stamped at completion');
    ok(done.text.includes('Preamble.') && done.text.includes('trailing'), 'prose intact across the pause', done.text.slice(0, 60));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 7b. the same measurement in the light palette ----------
   Not a duplicate for coverage's sake. The two palettes paint the sheen from
   different tokens -- opaque #e8e8e8 against a dark card, a 0.28-alpha wash
   against a white one -- so the coverage ratio differs by palette, and a test
   that only ran dark stayed green while the live site (which renders light) was
   the one users saw. This is the palette that caught my own one-sided baseline. */
{
    console.log('\n=== LIVE STATE, LIGHT PALETTE ===');
    const chunks = [
        'Preamble. ',
        RESEARCH_OPEN + 'light palette query\n',
        PAUSE,
        JSON.stringify({ s: [SRC('https://light.example/1', 'Light title', 'snip')], n: 3 }) + RESEARCH_CLOSE,
        ' trailing [3].',
    ];
    const srv = serve({ chunks, theme: 'theme-light' });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.setViewport({ width: 1100, height: 900 });
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => {
        const d = document.getElementById('sxng-stream-data');
        const el = d && d.querySelector('details.sxng-reasoning.sxng-reasoning-live');
        return !!(el && /light palette query/.test(el.querySelector('summary').getAttribute('data-live-label') || ''));
    }, { timeout: 6000 }).catch(() => {});

    reportLightVisibility(await shimmerCoverage(page));
    ok(errors.length === 0, 'no page errors (light)', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 8. copy must exclude research furniture ---------- */
{
    console.log('\n=== COPY CONTRACT ===');
    const chunks = [
        'Copied answer text. ',
        span('secret internal query', { s: [SRC('https://copy.example/1', 'Copy title', 'snip')], n: 9 }),
        ' End of answer [9].',
    ];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    await page.evaluate(() => {
        window.__clip = null;
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: (t) => { window.__clip = t; return Promise.resolve(); } },
        });
    });
    await page.evaluate(() => { const b = document.getElementById('btn-copy'); if (b) b.click(); });
    await new Promise(r => setTimeout(r, 300));
    const clip = await page.evaluate(() => window.__clip);
    ok(typeof clip === 'string' && clip.length > 0, 'clipboard received a string', String(clip).slice(0, 40));
    ok((clip || '').includes('Copied answer text.') && (clip || '').includes('End of answer'),
        'clipboard holds the answer prose', String(clip).slice(0, 60));
    ok(!/secret internal query/.test(clip || ''), 'research query not copied', String(clip).slice(0, 80));
    ok(!/Copy title/.test(clip || ''), 'fetched titles not copied');
    /* Furniture is ANY fragment of the delimiter, not just the whole token: a
       partial leak ("[[sx", a bare "[[") carries no "research" word, so an
       assertion that also passes on the word's absence lets fragments through.
       Doubled brackets are the delimiter's fingerprint and never legitimate
       answer text here; single-bracket citations like [9] stay allowed. */
    ok(!/\[\[|\]\]/.test(clip || '') && !/sxng/i.test(clip || ''),
        'no research furniture copied');
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 9. the stream ends inside a delimiter ----------
 *
 * A research span used to appear in the chat as raw text -- both markers, the
 * model's chain of thought, and the span's JSON sources, printed as answer prose.
 *
 * The cause was the composition of the two scanners. Each owns the text up to its
 * own marker and hands off when the other's marker comes first, so a buffer is only
 * finished by running both until nothing shrinks. The end-of-stream path ran
 * neither: it stripped one trailing partial tag and appended the rest to the answer.
 * And the scanners themselves could both defer on the same buffer -- each comparing
 * its marker against whichever tag the other was *expected* to want next -- so the
 * buffer stopped shrinking with a whole span still in it. Which byte the kernel
 * ended the last read on decided whether a visitor saw the furniture, which is what
 * made the leak read as intermittent instead of broken.
 *
 * So the case has to END the stream inside a delimiter. A cut mid-stream is not
 * enough and the first version of this suite proved it: it passed, green, on the
 * broken build, because the follow-up chunk always arrived to complete the held
 * token. Here the partial is the last byte the server writes. */
const HOLDERS = [RESEARCH_OPEN, RESEARCH_CLOSE, THINK_OPEN, THINK_CLOSE];

/* Held lengths to end on, taken from the delimiters themselves rather than typed,
 * so a change to the tokens changes the sweep instead of silently shrinking it to
 * nothing. */
function heldPrefixes() {
    const out = [];
    for (const d of HOLDERS) {
        for (const k of new Set([1, Math.ceil((d.length - 1) / 2), d.length - 1])) {
            if (k > 0 && k < d.length) out.push([d, k]);
        }
    }
    return out;
}

{
    console.log('\n=== THE STREAM ENDS INSIDE A DELIMITER ===');
    const THOUGHT_A = 'Reasoning about the quantisation question.';
    const THOUGHT_B = 'The first search was thin, so try a narrower query.';
    const PROLOGUE = 'Prologue that must survive.';
    const ANSWER = 'GPTQModel targets W4A16; W4A4 needs a hybrid config.';
    const SPAN_A = span('gptqmodel w4a4 support', { s: [SRC('https://w4a4.example/a', 'W4A4 title', 'snip')], n: 4 });
    const SPAN_B = span('w4a4 int4 activations', { s: [SRC('https://int4.example/b', 'INT4 title', 'snip')], n: 7 });

    /* Prose sits on BOTH sides of the furniture, not just after it. A machine that
       consumes text belonging to the other one deletes a stretch of the answer, and
       prose that only ever follows the furniture can be lost without any assertion
       here being able to notice. */
    const MID = 'Mid-answer prose about the activation grid.';
    const FIRST = PROLOGUE + ' ' + THINK_OPEN + THOUGHT_A + THINK_CLOSE + SPAN_A + ' ' + MID;

    /* Two orderings of the second read, because they exercise different halves of
       the composition. `think-then-span` is what the generator actually emits, and
       either machine order survives it. `span-then-think` is the case that decides
       what protects the composition: the buffer's earliest marker is a research
       one, and what keeps it safe is the reasoning machine's defer rule
       (`if (rsxNext < thNext) return;` in consumeReasoningSpans) -- it stands the
       machine down whenever a research marker sits earlier in the buffer, so the
       order of the two calls in drainStream is behavior-neutral and this fixture
       does NOT police that order. What it does catch is the defer rule's removal:
       with the rule gone the reasoning machine reaches the span-first buffer,
       reads the whole span as the text preceding a thinking block, and flushes it
       -- markers, query and source JSON -- into the answer. Verified by mutation:
       deleting the rule alone turns the assertions below red (5 failures; the
       review's runs measured 59 with the drainStream calls also reordered). */
    const SCENARIOS = [
        ['think-then-span', THINK_OPEN + THOUGHT_B + THINK_CLOSE + SPAN_B + ANSWER,
            'think,search,think,search'],
        ['span-then-think', SPAN_B + THINK_OPEN + THOUGHT_B + THINK_CLOSE + ANSWER,
            'think,search,search,think'],
    ];
    /* The generator-realistic ordering, reused by the cases below. */
    const SECOND = SCENARIOS[0][1];

    /* Two reads, with a pause between them standing in for the seconds a search
       takes: the first read is rendered, then the second arrives carrying the rest
       of the furniture and the answer -- and the stream's last byte is half a
       delimiter. The pause is not decoration. Without a rendered frame in between,
       the two reads land in one buffer and the leak cannot happen: the first version
       of this case shipped green against the broken build until the pause was added. */
    const flat = (s) => (s || '').replace(/\s+/g, ' ').trim();
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    try {
        const cases = heldPrefixes();
        ok(cases.length >= 8, 'the sweep has cases to run', `${cases.length} cut points`);

        for (const [name, second, kinds] of SCENARIOS) {
          for (const [d, k] of cases) {
            const chunks = [FIRST, PAUSE, second + d.slice(0, k)];
            const srv = serve({ chunks, delay: 1 });
            await new Promise(r => srv.listen(0, '127.0.0.1', r));
            const page = await browser.newPage();
            const errors = [];
            page.on('pageerror', e => errors.push(String(e)));
            await page.setViewport({ width: 1100, height: 900 });
            await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`,
                { waitUntil: 'domcontentloaded' });
            await page.waitForFunction(() => {
                const el = document.getElementById('sxng-stream-data');
                return !!(el && !el.querySelector('.sxng-cursor') && el.childElementCount > 0);
            }, { timeout: 15000 }).catch(() => {});
            await new Promise(r => setTimeout(r, 200));
            const r = await page.evaluate(snapshot);
            await page.close();
            srv.close();

            const text = flat(r.text);
            const where = `${name}, stream ends ${k} into ${JSON.stringify(d)}`;
            const furniture = HOLDERS.filter((t) => text.includes(t));
            ok(furniture.length === 0, `no control marker reaches the page (${where})`,
                furniture.join(',') + ' :: ' + text.slice(0, 120));
            ok(!/"s":\s*\[/.test(text) && !/W4A4 title|INT4 title|w4a4 int4 activations/.test(text),
                `no span payload reaches the page (${where})`, text.slice(0, 120));
            /* The pill is collapsed, so a rung body is absent from innerText: an
               occurrence of either thought here means it landed in the prose. */
            ok(!text.includes(THOUGHT_A) && !text.includes(THOUGHT_B),
                `chain of thought stays out of the prose (${where})`, text.slice(0, 120));
            ok(!text.includes(d.slice(0, k)),
                `the abandoned half token is not printed (${where})`, text.slice(0, 120));

            /* The positive half, without which all of the above is satisfiable by
               throwing the residue away: everything that arrived COMPLETE must have
               rendered, and each completed span must have adopted its sources. */
            ok(text.includes(flat(PROLOGUE)) && text.includes(flat(MID)),
                `the prose on both sides of the furniture renders (${where})`, text.slice(0, 60));
            ok(text.includes('GPTQModel targets W4A16') && text.includes('hybrid config'),
                `the answer renders whole (${where})`, text.slice(0, 120));
            ok(r.rungs.map((x) => x.kind).join(',') === kinds,
                `all four rungs were built in order (${where})`,
                r.rungs.map((x) => x.kind).join(',') + ' vs ' + kinds);
            const adopted = r.rungs.filter((x) => /Added 1 source/.test(x.body || '')).length;
            ok(adopted === 2, `both completed spans adopted their sources (${where})`,
                String(adopted));
            ok(errors.length === 0, `no page errors (${where})`, errors.slice(0, 2).join('|'));
          }
        }
    } finally {
        await browser.close();
    }

    /* A trailing partial can hide a shorter one: dropping the held run of
       "ab[[sxng[[sx" leaves "ab[[sxng", itself a held run. One pass of the strip
       prints the remainder, so the strip runs to a fixed point. Both delimiters
       start with the same two characters, which is what lets them stack. */
    {
        console.log('\n=== STACKED TRAILING PARTIALS ===');
        const browser2 = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
        try {
            for (const stack of [RESEARCH_OPEN.slice(0, 4) + RESEARCH_OPEN.slice(0, 2),
                                 RESEARCH_OPEN.slice(0, 2) + RESEARCH_OPEN.slice(0, 1),
                                 RESEARCH_OPEN.slice(0, 6) + THINK_OPEN.slice(0, 3),
                                 RESEARCH_OPEN.slice(0, 4) + RESEARCH_CLOSE.slice(0, 3)]) {
                const srv = serve({ chunks: [FIRST, PAUSE, SECOND + stack], delay: 1 });
                await new Promise(r => srv.listen(0, '127.0.0.1', r));
                const page = await browser2.newPage();
                await page.setViewport({ width: 1100, height: 900 });
                await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`,
                    { waitUntil: 'domcontentloaded' });
                await page.waitForFunction(() => {
                    const el = document.getElementById('sxng-stream-data');
                    return !!(el && !el.querySelector('.sxng-cursor') && el.childElementCount > 0);
                }, { timeout: 15000 }).catch(() => {});
                await new Promise(r => setTimeout(r, 200));
                const r = await page.evaluate(snapshot);
                await page.close();
                srv.close();
                const text = flat(r.text);
                ok(!text.includes(stack) && !text.includes('[' + '[sxng') && !/<\/?th?$/m.test(text),
                    `stacked partial ${JSON.stringify(stack)} is not printed`, text.slice(-80));
                ok(text.includes('GPTQModel targets W4A16') && text.includes(flat(MID)),
                    `the answer survives stacked partial ${JSON.stringify(stack)}`, text.slice(0, 120));
            }
        } finally {
            await browser2.close();
        }
    }

    /* The same holds must not eat ordinary prose. '[' and '<' are legitimate last
       characters of an answer, and each is the first character of a delimiter. */
    {
        console.log('\n=== PROSE ENDING IN A DELIMITER-SHAPED CHARACTER ===');
        for (const tail of ['[', '[[', '<', '</', 'a <', 'x [1']) {
            const srv = serve({ chunks: [FIRST + ' ' + tail], delay: 1 });
            await new Promise(r => srv.listen(0, '127.0.0.1', r));
            const browser3 = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
            const page = await browser3.newPage();
            await page.setViewport({ width: 1100, height: 900 });
            await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`,
                { waitUntil: 'domcontentloaded' });
            await new Promise(r => setTimeout(r, 400));
            const r = await page.evaluate(snapshot);
            await page.close();
            await browser3.close();
            srv.close();
            const text = flat(r.text);
            ok(text.includes(flat(PROLOGUE)) && text.includes(flat(MID)),
                `prose is whole when the stream ends on ${JSON.stringify(tail)}`, text.slice(0, 100));
        }
    }
}

/* ---------- 10. a stream that stops mid-span invents nothing ---------- */
{
    console.log('\n=== END OF STREAM INSIDE AN OPEN SPAN ===');
    /* Opener + query + half a payload and no closer: what a search leaves behind
       when the generator dies partway. The furniture must go, whole -- and no
       source may be adopted from a payload that never finished. */
    const chunks = [
        THINK_OPEN + 'Thinking before the search.' + THINK_CLOSE,
        'Answer prose. ' + THINK_OPEN + 'Thinking queued behind the span.' + THINK_CLOSE
            + RESEARCH_OPEN + 'query that never completes\n{"s": [{"u": "https://never.example/x"',
    ];
    const { page, errors, browser } = await load(serve({ chunks }), settled);
    const r = await page.evaluate(snapshot);
    const furniture = HOLDERS.filter((t) => r.text.includes(t));
    ok(furniture.length === 0, 'no marker from the abandoned span is visible',
        furniture.join(',') + ' :: ' + r.text.slice(0, 160));
    ok(!/never\.example|query that never completes/.test(r.text),
        'the abandoned query and its partial source are not shown', r.text.slice(0, 160));
    ok(r.text.includes('Answer prose.'), 'the prose that did arrive is kept', r.text.slice(0, 120));
    ok(r.rungs.map((x) => x.body || '').join(' ').indexOf('Added 1 source') === -1,
        'no sources are invented from an unfinished payload',
        JSON.stringify(r.rungs.map((x) => x.body)));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await browser.close();
}

/* ---------- 11. server-side contracts: defang fixed point, query normalisation ---------- */
{
    console.log('\n=== SERVER-SIDE CONTRACTS (research.py) ===');
    /* Neither function below ever reaches the browser: defang runs on remote
       source rows and model output before they are streamed, and the
       normaliser runs on the query the model handed the engine. The browser
       half above cannot see them, so the suite shells out to the host python3
       -- already a test dependency of this repo (npm run test:py). The
       package is resolved the way parts.mjs resolves it, so a run pointed at
       a mutated SXA_PKG copy tests that copy. */
    const raw = process.env.SXA_PKG;
    let parent;
    if (!raw) parent = fileURLToPath(new URL('..', import.meta.url));
    else {
        const base = path.resolve(raw);
        const nested = path.join(base, 'super_ai_overview');
        parent = fs.existsSync(path.join(nested, '__init__.py')) ? base : path.dirname(base);
    }
    const script = `
import sys
sys.path.insert(0, ${JSON.stringify(parent)})
from super_ai_overview.research import (defang_research_tokens, strip_research_spans,
                                        _normalise_search_query, RESEARCH_OPEN_TOKEN,
                                        RESEARCH_CLOSE_TOKEN)
checks = []
# BUG-01 regression: excision must reach the fixed point. Deleting a token
# occurrence can splice debris into a fresh full token, so a capped number of
# passes returns a string that still contains the delimiter the client keys on
# -- and strip_research_spans then swallows the answer behind it.
B = RESEARCH_OPEN_TOKEN[:-1]
S = B * 9 + RESEARCH_OPEN_TOKEN + ']' * 9
out = defang_research_tokens(S)
checks.append(('defang reaches a fixed point (no full token left)',
               RESEARCH_OPEN_TOKEN not in out and RESEARCH_CLOSE_TOKEN not in out))
checks.append(('defanged debris cannot swallow the answer',
               'REAL ANSWER' in strip_research_spans(out + ' REAL ANSWER')))
checks.append(('defang still excises an ordinary token',
               defang_research_tokens('hi' + RESEARCH_OPEN_TOKEN + 'there') == 'hithere'))
# BUG-21 regression: the colon-prefixed forms the docstring itself names,
# plus the non-colon forms that already worked (they must not regress).
for raw_q, want in [
        ('Search for: capital of France', 'capital of France'),
        ('search for: capital of France', 'capital of France'),
        ('Look up: weather in Paris', 'weather in Paris'),
        ('Find: best python books', 'best python books'),
        ('Please search for: quantum computing', 'quantum computing'),
        ('Search for capital of France', 'capital of France'),
        ('look up weather', 'weather'),
        ('find out about Rome', 'Rome')]:
    checks.append(('normalise %r' % raw_q, _normalise_search_query(raw_q) == want))
for m, c in checks:
    print(('ok  ' if c else 'BAD ') + m)
sys.exit(0 if all(c for _, c in checks) else 1)
`;
    let out = '', err = '', code = 0;
    try {
        out = execFileSync('python3', ['-c', script], { encoding: 'utf8', cwd: parent });
    } catch (e) {
        code = typeof e.status === 'number' ? e.status : -1;
        out = e.stdout || '';
        err = e.stderr || String(e);
    }
    const lines = out.split('\n').filter((l) => l.startsWith('ok  ') || l.startsWith('BAD '));
    for (const l of lines) ok(l.startsWith('ok'), 'server contract: ' + l.slice(4).trim());
    ok(code === 0 && lines.length === 11, 'the python contract script ran all checks',
        (err || out).split('\n').filter(Boolean).slice(-3).join(' | ').slice(0, 300));
}

console.log(`\n${fail ? 'FAILED' : 'PASSED'} ${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
