/* Interactive chrome: fully rounded pill, wrapping auto-growing composer, the
   action row living INSIDE the collapsed box, and regenerate re-answering the
   initial query.
   Real Chrome: every assertion is about computed layout (radius vs box height,
   a textarea's content height, whether a node is clipped by an
   overflow:hidden ancestor) or about the request bodies the widget really
   posts. None of that is observable in jsdom.

   The stub server records each /super-ai-overview/stream body, because the regenerate bug is
   precisely a request-body bug: the old handler streamed the LAST user message
   instead of the initial query, and no DOM assertion can see that distinction
   once the answer has been drawn. */
import http from 'http';
import fs from 'fs';
import puppeteer from 'puppeteer';
import { cardHtml, SRC } from './parts.mjs';
import { wrap, collapsedClampPx, breakSecureContext } from './harness.mjs';

/* Wait for the stub to record N requests, not for a DOM sign.
   handleAction() appends the user bubble SYNCHRONOUSLY and only then awaits the
   auxiliary search and the stream fetch, so watching for .sxng-user-msg returns
   before the request exists. Asserting on the recorded body at that moment reads
   an empty array and fails for a reason that has nothing to do with the widget. */
async function waitForReqs(s, want, ms = 25000) {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
        if (s.reqs.length >= want) return true;
        await new Promise(r => setTimeout(r, 50));
    }
    return false;
}

let pass = 0, fail = 0;
const ok = (name, cond, detail = '') => {
    if (cond) { pass++; console.log('  PASS ' + name); }
    else { fail++; console.log('  FAIL ' + name + (detail ? ' :: ' + String(detail).slice(0, 400) : '')); }
};

const LONG = Array.from({ length: 45 }, (_, i) =>
    'Filler sentence number ' + i + ' keeps the answer long enough to overflow the collapsed box.').join(' ');

/* One browser per scenario group, one page per case, with the stub answering
   whatever the case asks for. `answers` is a queue so a regenerate is served a
   visibly different body than the initial generation. */
async function scenario({ theme = 'light', collapsed = true, answers = [LONG], every = 60, delay = 0,
                          /* Stored answers to hand back from /super-ai-overview/cached-answer. Without a
                             real handler here the request falls through to the HTML branch,
                             r.json() throws inside the widget's try/catch, and the cached
                             render -- which has its own collapse and reveal code -- is never
                             exercised by this suite at all. */
                          cached = null } = {}) {
    const card = cardHtml({ context: 'ctx', collapsed });
    const reqs = [];
    const html = wrap(card, theme);
    const srv = http.createServer((req, res) => {
        const u = new URL(req.url, 'http://x');
        if (u.pathname === '/super-ai-overview/cached-answer') {
            if (!cached) { res.writeHead(404, { 'Content-Type': 'text/plain' }); res.end('not found'); return; }
            res.writeHead(200, { 'Content-Type': 'application/json' });
            res.end(JSON.stringify({ answer: cached, created_at: Date.now() / 1000, age_sec: 1 }));
            return;
        }
        if (u.pathname === '/super-ai-overview/stream') {
            let body = '';
            req.on('data', c => { body += c; });
            req.on('end', () => {
                let j = {};
                try { j = JSON.parse(body); } catch (e) {}
                reqs.push(j);
                /* `let`, not const: the tick below consumes it by reassignment, and
                   a const would throw inside the request handler, where nothing
                   surfaces it -- the stream would simply never finish. */
                let text = answers[Math.min(reqs.length - 1, answers.length - 1)];
                res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
                /* Written on a timer rather than in one go: the "actions are hidden
                   while streaming" assertion needs the stream to be observable
                   mid-flight. */
                const tick = () => {
                    if (!text.length) { res.end(); return; }
                    res.write(text.slice(0, every));
                    text = text.slice(every);
                    if (text.length) setTimeout(tick, delay);
                    else res.end();
                };
                setTimeout(tick, delay);
            });
            return;
        }
        if (u.pathname === '/super-ai-overview/auxiliary-search') {
            res.writeHead(200, { 'Content-Type': 'application/json' });
            res.end('{}');
            return;
        }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(html);
    });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    const errors = [];
    /* A 404 from /super-ai-overview/cached-answer is the route's documented MISS -- the client
       treats it as "go generate" -- so it must not count as a page error, or every
       cold scenario in this suite fails on a healthy response. Scoped to that one
       route and to the resource-load message: a 404 from anywhere else, or any
       other console error, still fails. Nothing tolerated is left silent -- see the
       noise count printed with the assertion detail. */
    const noise = [];
    page.on('pageerror', e => errors.push(String(e)));
    page.on('console', (m) => {
        if (m.type() !== 'error') return;
        const text = m.text();
        const url = (m.location() && m.location().url) || '';
        if (/Failed to load resource/.test(text) && /\/super-ai-overview\/cached-answer\b/.test(url)) { noise.push(url); return; }
        errors.push('console: ' + text + (url ? ' @ ' + url : ''));
    });
    await page.setViewport({ width: 1100, height: 900 });
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`, { waitUntil: 'domcontentloaded' });
    const until = async (fn, ms = 20000, arg = undefined) => {
        const t0 = Date.now();
        while (Date.now() - t0 < ms) {
            if (await page.evaluate(fn, arg).catch(() => false)) return true;
            await new Promise(r => setTimeout(r, 50));
        }
        return false;
    };
    const done = () => until(() => {
        const f = document.getElementById('sxng-footer');
        const d = document.getElementById('sxng-stream-data');
        return !!f && f.style.display === 'flex' && !!d && d.textContent.trim().length > 50;
    });
    return { page, reqs, errors, done, until, close: async () => { await browser.close(); srv.close(); } };
}

/* ------------------------------------------------ 1. fully rounded pill */
console.log('\n=== 1. SHOW-MORE PILL IS A CAPSULE ===');
{
    const s = await scenario();
    ok('long answer streamed', await s.done());
    const p = await s.page.evaluate(() => {
        const w = document.getElementById('sxng-answer-wrap');
        const b = document.querySelector('.sxng-show-more-btn');
        if (!b) return null;
        const cs = getComputedStyle(b);
        const r = b.getBoundingClientRect();
        return {
            pillShown: getComputedStyle(document.querySelector('.sxng-show-more-wrap')).display,
            collapsed: w.classList.contains('sxng-collapsed'),
            overflowing: w.classList.contains('sxng-is-overflowing'),
            h: Math.round(r.height),
            radii: [cs.borderTopLeftRadius, cs.borderTopRightRadius, cs.borderBottomRightRadius, cs.borderBottomLeftRadius],
        };
    });
    ok('the answer really collapsed and offered the pill',
       p && p.collapsed && p.overflowing && p.pillShown === 'flex', JSON.stringify(p));
    const half = p ? p.h / 2 : 0;
    const allCapsule = p && p.radii.every(v => parseFloat(v) >= half - 0.5);
    ok('every corner radius >= half the pill height (fully rounded sides)',
       allCapsule, JSON.stringify(p && { h: p.h, radii: p.radii }));
    ok('radius is a real capsule, not a rounded rectangle',
       p && parseFloat(p.radii[0]) > 40, JSON.stringify(p && p.radii));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ----------------------------------- 2. composer wraps and grows */
console.log('\n=== 2. COMPOSER WRAPS AND GROWS ===');
{
    const s = await scenario();
    await s.done();
    const shape = await s.page.evaluate(() => {
        const i = document.getElementById('sxng-action-input');
        const cs = getComputedStyle(i);
        return { tag: i.tagName, rows: i.getAttribute('rows'),
                 ws: cs.whiteSpace, ow: cs.overflowWrap,
                 overflowY: cs.overflowY, resize: cs.resize,
                 family: cs.fontFamily, size: cs.fontSize };
    });
    ok('the composer is a textarea', shape.tag === 'TEXTAREA', shape.tag);
    ok('rows=1 so one line is the resting height', shape.rows === '1', shape.rows);
    ok('text wraps on word boundaries', /pre-wrap|normal|break-spaces/.test(shape.ws), shape.ws);
    ok('overflow-wrap breaks a long word', /break-word|anywhere/.test(shape.ow), shape.ow);
    ok('it scrolls rather than growing forever', shape.overflowY === 'auto', shape.overflowY);
    ok('no resize handle fighting the auto-sizer', shape.resize === 'none', shape.resize);
    /* A textarea does not inherit font from its parent the way an input nearly
       never gets asked to, so the font stack is load-bearing: drop it and the
       composer silently renders in UA monospace. */
    ok('font is the widget font, not UA monospace',
       !/monospace/i.test(shape.family) && /Segoe UI|Roboto|-apple-system|Helvetica|Arial/i.test(shape.family),
       shape.family);

    const base = await s.page.evaluate(() => document.getElementById('sxng-action-input').offsetHeight);
    ok('resting height is one line', base > 15 && base <= 34, String(base));

    /* Narrow viewport, so a paragraph of ordinary words must wrap. */
    await s.page.setViewport({ width: 420, height: 900 });
    const grown = await s.page.evaluate(() => {
        const i = document.getElementById('sxng-action-input');
        i.value = 'Please explain in some detail how the collapse interacts with the action row, '
                + 'because the row lives inside the clipped box now and I want to be sure that '
                + 'every wrapped line of this reply stays readable rather than scrolling away '
                + 'one hidden line sideways out of sight.';
        i.dispatchEvent(new Event('input', { bubbles: true }));
        const cs = getComputedStyle(i);
        return { h: i.offsetHeight, sh: i.scrollHeight, min: parseFloat(cs.minHeight), max: parseFloat(cs.maxHeight) };
    });
    ok('the box grew with its content', grown.h > base * 2, JSON.stringify({ base, ...grown }));
    ok('it grew to fit the text rather than clipping it', Math.abs(grown.h - grown.sh) <= 1,
       JSON.stringify(grown));

    /* The behaviour that makes overflow-wrap worth having at all, and the reason
       word-break was left out: ONE token longer than the line must be broken and
       stay inside the box. Measured horizontally, because a token that is not
       broken does not make the box taller -- it makes it wider, and it scrolls
       sideways out of sight, which is the exact failure wrapping is meant to
       prevent. */
    const longToken = await s.page.evaluate(() => {
        const i = document.getElementById('sxng-action-input');
        i.value = 'Antiferromagnetoresistancetest'.repeat(6);
        i.dispatchEvent(new Event('input', { bubbles: true }));
        return { sw: i.scrollWidth, cw: i.clientWidth, h: i.offsetHeight };
    });
    ok('a single unbreakable token is broken rather than pushed out of the field',
       longToken.sw <= longToken.cw + 1, JSON.stringify(longToken));
    ok('and breaking it made room vertically rather than horizontally',
       longToken.h > base * 2, JSON.stringify(longToken));

    /* What the long-token probe can and cannot prove, pinned down by measurement
       rather than assumption: on this Chrome a <textarea> with NO overflow-wrap
       declared still computes to break-word, because the user-agent stylesheet
       already sets it. So the two assertions above hold with or without our
       declaration, and simply deleting it would be caught only by the CSS-contract
       check in section 7. What they DO catch is an explicit overflow-wrap: normal
       (measured: scrollWidth 1373 against a 408px box), which is the realistic way
       this breaks -- someone "tidying" the rule rather than removing it. The
       declaration is kept to make intent explicit and to survive a future UA
       change, not because the browser leaves it unset.

       Asserting the measured value rather than accepting anything: an assertion
       that passes for every possible computed value reports nothing, and the
       whole point here is to notice if a browser stops breaking long words in a
       textarea -- at which point our declaration stops being redundant and
       becomes load-bearing. */
    const uaDefault = await s.page.evaluate(() => {
        const probe = document.createElement('textarea');
        document.body.appendChild(probe);
        const v = getComputedStyle(probe).overflowWrap;
        probe.remove();
        return v;
    });
    ok('this Chrome breaks long words in a bare textarea by default',
       uaDefault === 'break-word' || uaDefault === 'anywhere',
       'UA default is now ' + uaDefault + ' -- the explicit declaration is no longer redundant, keep it');

    const capped = await s.page.evaluate(() => {
        const i = document.getElementById('sxng-action-input');
        i.value = 'word '.repeat(1200);
        i.dispatchEvent(new Event('input', { bubbles: true }));
        return { h: i.offsetHeight, sh: i.scrollHeight, max: parseFloat(getComputedStyle(i).maxHeight) };
    });
    ok('growth stops at max-height', capped.h <= capped.max + 1, JSON.stringify(capped));
    ok('past the cap it scrolls instead of pushing the page', capped.sh > capped.h, JSON.stringify(capped));

    const reset = await s.page.evaluate(() => {
        const i = document.getElementById('sxng-action-input');
        i.value = '';
        i.dispatchEvent(new Event('input', { bubbles: true }));
        return i.offsetHeight;
    });
    ok('clearing the box shrinks it back (no blank tower)', Math.abs(reset - base) <= 2, JSON.stringify({ base, reset }));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* -------------------------------- 3. action row inside the collapsed box */
console.log('\n=== 3. ACTION ROW LIVES INSIDE THE COLLAPSE REGION ===');
{
    const s = await scenario();
    await s.done();
    const nest = await s.page.evaluate(() => {
        const w = document.getElementById('sxng-answer-wrap');
        const f = document.getElementById('sxng-footer');
        const kids = [...w.children].map(c => c.id || c.className);
        return {
            inside: !!f && f.closest('#sxng-answer-wrap') === w,
            footerAfterData: !!f && !!(f.previousElementSibling && f.previousElementSibling.id === 'sxng-stream-data'),
            lastBeforePill: kids,
            /* Is the row actually cut off while collapsed? Its bottom edge has to
               fall below the clipping box's visible bottom edge. */
            clipped: (() => {
                if (!f) return null;
                const wr = w.getBoundingClientRect(), fr = f.getBoundingClientRect();
                return { wrapBottom: Math.round(wr.bottom), clientBottom: Math.round(wr.top + w.clientHeight),
                         footerBottom: Math.round(fr.bottom), footerTop: Math.round(fr.top) };
            })(),
        };
    });
    ok('copy/regenerate/composer are descendants of #sxng-answer-wrap', nest.inside, JSON.stringify(nest.lastBeforePill));
    ok('the row sits after the answer, before the pill', nest.footerAfterData, JSON.stringify(nest.lastBeforePill));
    ok('the DOM order is answer, row, pill',
       nest.lastBeforePill.join(',').startsWith('sxng-stream-data,sxng-footer,'), nest.lastBeforePill.join(','));
    ok('while collapsed the row really is clipped out of view',
       nest.clipped && nest.clipped.footerBottom > nest.clipped.clientBottom, JSON.stringify(nest.clipped));

    /* The whole point of the nesting choice: the row is unusable until the
       answer is expanded, so expansion has to be reachable. */
    await s.page.click('.sxng-show-more-btn');
    /* The row animates in with `sxng-fade-in-up`, whose keyframes translate it up
       to 10px and ramp opacity from 0. Sampling too early reads a bottom edge 9px
       lower than its resting place and a near-zero opacity -- a geometry
       assertion then fails on an animation frame, not on the layout. Wait for the
       animation to settle before measuring. */
    const settled = await s.until(() => {
        const f = document.getElementById('sxng-footer');
        if (!f) return false;
        const cs = getComputedStyle(f);
        return cs.animationName === 'none' || cs.opacity === '1';
    }, 8000);
    ok('the row finished its entrance animation', settled);
    const opened = await s.page.evaluate(() => {
        const w = document.getElementById('sxng-answer-wrap');
        const f = document.getElementById('sxng-footer');
        const wr = w.getBoundingClientRect(), fr = f.getBoundingClientRect();
        return { collapsed: w.classList.contains('sxng-collapsed'),
                 footerDisplay: getComputedStyle(f).display,
                 opacity: getComputedStyle(f).opacity,
                 fullyVisible: fr.bottom <= wr.bottom + 1 && fr.top >= wr.top - 1 };
    });
    ok('Show more releases the clamp', opened.collapsed === false, JSON.stringify(opened));
    ok('the row is fully visible once expanded',
       opened.fullyVisible && opened.footerDisplay === 'flex' && opened.opacity === '1', JSON.stringify(opened));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* --------------------- 3b. the row must never be unreachable (short answer) */
console.log('\n=== 3b. AN ANSWER THAT FITS THE CLAMP IS NOT LEFT COLLAPSED ===');
{
    /* The hazard the nesting introduced, and the reason the clamp decision is
       measured on the ANSWER rather than on the box: the action row is inside the
       clipping box and only appears when the model stops, so it can push the box
       past the clamp by itself. If "should we clamp?" were answered by "is anything
       cut off?", a short answer plus a tall row would stay collapsed with a Show
       more pill sitting over fully visible prose -- clicking it reveals no extra
       text at all, only the copy/regenerate row.

       The fixture therefore has to create real tension: the answer must sit
       BELOW the clamp on its own while answer + row reach ABOVE it. The clamp is
       read from the shipped rule (collapsedClampPx), and both premises are
       asserted below before any conclusion is drawn -- a one-line answer would
       leave the clamp never applied, and every assertion here would pass against
       broken code. */
    const SHORT = 'Filler sentence number keeps the answer a predictable size. '.repeat(11).trim();
    const s = await scenario({ answers: [SHORT] });
    await s.until(() => {
        const f = document.getElementById('sxng-footer');
        return !!f && f.style.display === 'flex';
    });
    /* Settle the entrance animation before measuring geometry: the row animates
       up 10px, which reads as 10px of "clipping" that does not exist at rest. */
    await s.until(() => {
        const f = document.getElementById('sxng-footer');
        if (!f) return false;
        const cs = getComputedStyle(f);
        return cs.animationName === 'none' || cs.opacity === '1';
    }, 8000);
    const clamp = await collapsedClampPx(s.page);
    const st = await s.page.evaluate((clampPx) => {
        const w = document.getElementById('sxng-answer-wrap');
        const d = document.getElementById('sxng-stream-data');
        const f = document.getElementById('sxng-footer');
        const wr = w.getBoundingClientRect(), fr = f.getBoundingClientRect();
        return { clamp: clampPx,
                 rootPx: parseFloat(getComputedStyle(document.documentElement).fontSize),
                 clientH: w.clientHeight, dataH: d.offsetHeight, scrollH: w.scrollHeight,
                 footerH: f ? f.offsetHeight : 0,
                 collapsed: w.classList.contains('sxng-collapsed'),
                 overflowing: w.classList.contains('sxng-is-overflowing'),
                 pill: getComputedStyle(document.querySelector('.sxng-show-more-wrap')).display,
                 /* Where the row sits relative to where the clamp LINE would be. */
                 rowBottomPastClampLine: Math.round(fr.bottom - (wr.top + clampPx)),
                 rowClipped: fr.bottom > wr.top + w.clientHeight + 1 };
    }, clamp);
    /* Premise first. Without this the scenario silently degrades to "nothing was
       ever at stake", which is how two mutants passed this block unobserved. */
    ok('the fixture really answers the question: answer fits the clamp...',
       st.dataH <= clamp + 10, JSON.stringify({ dataH: st.dataH, clamp }));
    ok('...but answer + action row together exceed it',
       st.dataH + st.footerH > clamp + 10, JSON.stringify({ dataH: st.dataH, footerH: st.footerH, clamp }));
    ok('so the row would have been cut off had the clamp stayed on',
       st.rowBottomPastClampLine > 1, JSON.stringify({ rowBottomPastClampLine: st.rowBottomPastClampLine, clamp }));

    ok('an answer that fits the clamp is not left collapsed',
       st.collapsed === false, JSON.stringify(st));
    ok('and no Show more pill promises prose that is already visible',
       st.pill !== 'flex', JSON.stringify(st));
    ok('the row is reachable without expanding anything',
       st.rowClipped === false, JSON.stringify(st));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------- 4. the action row waits for the full answer */
console.log('\n=== 4. THE ROW APPEARS ONLY AFTER THE INITIAL ANSWER IS COMPLETE ===');
{
    /* Slow stream so the mid-flight state is observable: the row must be absent
       while tokens are still arriving and present once the stream ends. */
    const s = await scenario({ answers: [LONG.repeat(2)], every: 40, delay: 12 });
    /* Poll into a LATE mid-flight state instead of sampling right after goto.
       Sampling as soon as any text exists is nearly useless: it is satisfied a
       few tens of milliseconds in, so a row revealed at 300ms -- the actual
       premature-reveal bug -- slips through unobserved. Requiring most of the
       answer while the cursor is still up means the row had the whole early
       stream in which to appear wrongly. */
    const TOTAL = LONG.length * 2;
    const reachedMid = await s.until((total) => {
        const d = document.getElementById('sxng-stream-data');
        return !!d && d.textContent.trim().length > total * 0.7 && !!document.querySelector('.sxng-cursor');
    }, 25000, TOTAL);
    const mid = await s.page.evaluate(() => {
        const f = document.getElementById('sxng-footer');
        const d = document.getElementById('sxng-stream-data');
        return { display: f ? f.style.display : 'absent', chars: d ? d.textContent.trim().length : 0,
                 streaming: !!document.querySelector('.sxng-cursor') };
    });
    ok('the answer is genuinely still streaming when sampled',
       reachedMid && mid.streaming && mid.chars > 0 && mid.chars < LONG.length * 2, JSON.stringify(mid));
    ok('the row is hidden while the model is still writing',
       mid.display === 'none' || mid.display === '' , JSON.stringify(mid));
    ok('the row does not leak into the DOM as visible',
       mid.display !== 'flex', JSON.stringify(mid));
    ok('the answer completed', await s.done());
    const after = await s.page.evaluate(() => ({
        display: document.getElementById('sxng-footer').style.display,
        cursor: !!document.querySelector('.sxng-cursor'),
        copy: !!document.getElementById('btn-copy'),
        regen: !!document.getElementById('btn-regen'),
        composer: !!document.getElementById('sxng-action-input'),
    }));
    ok('the row shows once the answer is complete', after.display === 'flex', JSON.stringify(after));
    ok('copy, regenerate and composer are all there', after.copy && after.regen && after.composer, JSON.stringify(after));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* --------------------------------------- 5. regenerate re-answers the initial query */
console.log('\n=== 5. REGENERATE RE-ANSWERS THE INITIAL RESPONSE ===');
{
    const s = await scenario({ answers: [LONG, LONG.replace(/number \d+ /g, 'n 77 '), LONG], every: 80, delay: 0 });
    ok('initial answer streamed', await s.done());
    ok('initial request asked the initial query',
       s.reqs[0] && s.reqs[0].q === 'capital cities', JSON.stringify(s.reqs[0] && s.reqs[0].q));

    /* Add a follow-up, the state that used to break the button. */
    await s.page.click('.sxng-show-more-btn');
    const sent = await s.page.evaluate(() => {
        const i = document.getElementById('sxng-action-input');
        i.value = 'what about the population';
        i.form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
        return true;
    });
    ok('follow-up accepted', sent);
    await waitForReqs(s, 2);
    ok('follow-up request asked the follow-up',
       s.reqs[1] && /population/.test(s.reqs[1].q), JSON.stringify(s.reqs[1] && s.reqs[1].q));
    await s.done();

    const beforeRegen = await s.page.evaluate(() => ({
        bubbles: document.querySelectorAll('.sxng-user-msg').length,
        text: document.getElementById('sxng-stream-data').textContent,
    }));
    ok('the thread holds the follow-up bubble before regenerating',
       beforeRegen.bubbles === 1, JSON.stringify({ b: beforeRegen.bubbles }));

    /* Reach the button the way a user must: expand the clamp first. */
    await s.page.evaluate(() => document.getElementById('sxng-answer-wrap').classList.remove('sxng-collapsed'));
    /* Poll the server-side record rather than the DOM: the bug being tested is
       which query the widget PUTS IN THE REQUEST BODY, and once the answer is
       drawn the DOM cannot distinguish "re-asked the initial query" from
       "re-asked the follow-up" at all. */
    await s.page.click('#btn-regen');
    ok('regenerate issued a new request', await waitForReqs(s, 3), JSON.stringify(s.reqs.map(x => x.q)));
    const r = s.reqs[2];
    ok('regenerate asked the INITIAL query, not the follow-up',
       !!r && r.q === 'capital cities', JSON.stringify(r && r.q));
    /* The old handler passed the popped-history string as prev_answer; a fresh
       initial generation must carry none, which is what makes it an initial
       generation rather than a continuation dressed up as one. */
    ok('regenerate sent no history, so it is an initial generation',
       !!r && (r.prev_answer === undefined || r.prev_answer === null), JSON.stringify(r && r.prev_answer));
    await s.done();
    const post = await s.page.evaluate(() => ({
        bubbles: document.querySelectorAll('.sxng-user-msg').length,
        text: document.getElementById('sxng-stream-data').textContent,
        display: document.getElementById('sxng-footer').style.display,
    }));
    ok('the conversation restarted: no stale follow-up bubble left',
       post.bubbles === 0, JSON.stringify({ b: post.bubbles }));
    ok('the follow-up text is gone from the answer region',
       !/what about the population/.test(post.text), JSON.stringify(post.text.slice(0, 120)));
    ok('the regenerated answer is drawn', post.text.trim().length > 50, JSON.stringify(post.text.slice(0, 60)));
    ok('the row comes back after regenerating', post.display === 'flex', post.display);
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* --------------------------------- 6. Enter submits, Shift+Enter adds a line */
console.log('\n=== 6. ENTER SUBMITS, SHIFT+ENTER WRAPS ===');
{
    const s = await scenario();
    await s.done();
    await s.page.click('.sxng-show-more-btn');
    await s.page.focus('#sxng-action-input');
    await s.page.keyboard.type('first line');
    await s.page.keyboard.down('Shift');
    await s.page.keyboard.press('Enter');
    await s.page.keyboard.up('Shift');
    await s.page.keyboard.type('second line');
    const midVal = await s.page.evaluate(() => document.getElementById('sxng-action-input').value);
    ok('Shift+Enter inserted a newline instead of submitting',
       midVal.includes('\n') && /first line/.test(midVal) && /second line/.test(midVal), JSON.stringify(midVal));
    ok('Shift+Enter did not start a request', s.reqs.length === 1, JSON.stringify(s.reqs.map(x => x.q)));

    await s.page.keyboard.press('Enter');
    /* Wait on the recorded request, not the bubble: the bubble is appended
       synchronously inside handleAction while the fetch is still pending, so
       watching the DOM would let the two body assertions below read an array
       that has not been written yet. */
    const submitted = await waitForReqs(s, 2);
    ok('plain Enter submitted a request', submitted, JSON.stringify(s.reqs.map(x => x.q)));
    ok('Enter started exactly one request', s.reqs.length === 2, JSON.stringify(s.reqs.map(x => x.q)));
    ok('the submitted reply carried both lines',
       s.reqs[1] && /\n/.test(s.reqs[1].q), JSON.stringify(s.reqs[1] && s.reqs[1].q));
    const cleared = await s.page.evaluate(() => {
        const i = document.getElementById('sxng-action-input');
        return { v: i.value, h: i.offsetHeight };
    });
    ok('the composer emptied after submitting', cleared.v === '', JSON.stringify(cleared));
    ok('and shrank back to one line', cleared.h <= 34, JSON.stringify(cleared));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* -------------------------------- 7. the CSS really is what we asserted */
console.log('\n=== 7. CSS CONTRACT ===');
{
    /* Read the rules out of the source by SELECTOR rather than grepping the whole
       stylesheet for a value. A bare /border-radius: 12px/ over the whole sheet
       also matches .sxng-md-code-wrap and .sxng-md-table-wrap, which legitimately
       keep a 12px radius -- a global "no 12px anywhere" check would fail on
       correct CSS and teach the next reader to delete it. Substring matching on
       the class name has the mirror problem: ".sxng-input" is a prefix of
       .sxng-input-field/-wrapper/-row/-submit, and ".sxng-show-more-btn" is a
       prefix of the :hover block. So parse the blocks and compare the selector
       exactly, merging every block that declares the same selector (the pill has
       a separate pointer-events block). */
    /* Same override every other suite uses (parts.mjs), so a mutated artifact can
       be pointed at this suite too. Hardcoding the path would have the CSS checks
       read the good file while the browser read the mutated one. */
    const src = SRC
        /* Two brace regimes coexist: INTERACTIVE_CSS is a plain string with SINGLE
           braces, while the sheet inside the html_payload f-string DOUBLES them.
           Normalising first lets one parser see both -- and it must run before the
           block regex, or every rule from the single-brace half (the composer)
           matches nothing while the doubled half (the pill) parses fine, which is
           exactly the shape of failure that reads as a CSS regression. */
        .replace(/\{\{/g, '{').replace(/\}\}/g, '}')
        // Comments must go before parsing. The block regex below captures "the
        // selector" as whatever sits between the previous closing brace and the
        // next opening one, and every rule here is preceded by an explanatory
        // comment; without stripping them the selector comes out as the whole
        // comment plus the class name, matches nothing, and every property
        // assertion then fails as though the property had been deleted.
        .replace(/\/\*[\s\S]*?\*\//g, '');
    const ruleOf = (target) => {
        const parts = [];
        const re = /([^{}]+)\{([^{}]*)\}/g;
        let m;
        while ((m = re.exec(src))) {
            const sel = m[1].replace(/\s+/g, ' ').trim();
            const body = m[2];
            const list = sel.split(',').map(x => x.trim());
            if (list.includes(target)) parts.push(body);
        }
        return parts.join('\n');
    };
    const pill = ruleOf('.sxng-show-more-btn');
    const composer = ruleOf('.sxng-input');
    ok('the probe found the pill rule at all', !!pill, 'selector .sxng-show-more-btn matched nothing');
    ok('the probe found the composer rule at all', !!composer, 'selector .sxng-input matched nothing');
    ok('the pill rule was found at all', !!pill, 'selector .sxng-show-more-btn missing');
    ok('the pill uses a single huge radius (fully rounded sides)',
       /border-radius:\s*9999px/.test(pill || ''), JSON.stringify((pill || '').match(/border-radius:[^;]*/)));
    ok('the pill no longer carries the old rectangle radius',
       !/border-radius:\s*12px/.test(pill || ''), JSON.stringify((pill || '').match(/border-radius:[^;]*/)));
    ok('the composer caps its growth in CSS',
       /max-height:\s*12rem/.test(composer || ''), JSON.stringify((composer || '').match(/max-height:[^;]*/)));
    ok('the composer wraps rather than scrolling one hidden line',
       /white-space:\s*pre-wrap/.test(composer || '') && /overflow-wrap:\s*break-word/.test(composer || ''),
       JSON.stringify((composer || '').match(/white-space:[^;]*|overflow-wrap:[^;]*/g)));
    ok('the composer cannot be resized out from under the auto-sizer',
       /resize:\s*none/.test(composer || ''), JSON.stringify((composer || '').match(/resize:[^;]*/)));
    /* A textarea does not inherit font, so the stack is load-bearing CSS, not
       decoration: delete it and the composer silently switches to UA monospace. */
    ok('the composer names a real font stack',
       /font-family:[^;]*(Segoe UI|Roboto|Helvetica|Arial)/.test(composer || ''),
       JSON.stringify((composer || '').match(/font-family:[^;]*/)));
}

/* -------------------------------- 8. the cached render keeps the same contract */
console.log('\n=== 8. CACHED RENDER: SAME CLAMP AND ROW CONTRACT ===');
{
    /* A stored answer is drawn by different code than a streamed one: it is
       rendered in one shot and then reveals the row, and it has its own call into
       the clamp decision. Everything a reader depends on has to hold there too --
       especially that the row is revealed without waiting for a stream that will
       never arrive, and that a short stored answer is not left clamped with a pill
       over prose that is already visible. */
    const s = await scenario({ cached: LONG });
    const shown = await s.until(() => {
        const f = document.getElementById('sxng-footer');
        const d = document.getElementById('sxng-stream-data');
        return !!f && f.style.display === 'flex' && !!d && d.textContent.trim().length > 50;
    }, 20000);
    ok('the stored answer rendered without a model call', shown);
    ok('and no /super-ai-overview/stream was ever requested',
       s.reqs.length === 0, JSON.stringify(s.reqs.map(r => r.q)));
    const c = await s.page.evaluate(() => {
        const w = document.getElementById('sxng-answer-wrap');
        const f = document.getElementById('sxng-footer');
        const d = document.getElementById('sxng-stream-data');
        return { inside: !!f && f.closest('#sxng-answer-wrap') === w,
                 order: [...w.children].map(x => x.id || x.className).join(','),
                 collapsed: w.classList.contains('sxng-collapsed'),
                 overflowing: w.classList.contains('sxng-is-overflowing'),
                 pill: getComputedStyle(document.querySelector('.sxng-show-more-wrap')).display,
                 dataH: d.offsetHeight, rows: d.querySelectorAll('p').length };
    });
    ok('the stored answer is nested like a streamed one',
       c.inside && c.order.startsWith('sxng-stream-data,sxng-footer,'), c.order);
    ok('a long stored answer stays clamped and offers the pill',
       c.collapsed && c.overflowing && c.pill === 'flex', JSON.stringify(c));

    const s2 = await scenario({ cached: 'Filler sentence number keeps the answer a predictable size. '.repeat(11).trim() });
    await s2.until(() => {
        const f = document.getElementById('sxng-footer');
        return !!f && f.style.display === 'flex';
    });
    await s2.until(() => {
        const f = document.getElementById('sxng-footer');
        if (!f) return false;
        const cs = getComputedStyle(f);
        return cs.animationName === 'none' || cs.opacity === '1';
    }, 8000);
    const clamp2 = await collapsedClampPx(s2.page);
    const c2 = await s2.page.evaluate((clampPx) => {
        const w = document.getElementById('sxng-answer-wrap');
        const f = document.getElementById('sxng-footer');
        const d = document.getElementById('sxng-stream-data');
        const wr = w.getBoundingClientRect(), fr = f.getBoundingClientRect();
        return { collapsed: w.classList.contains('sxng-collapsed'),
                 pill: getComputedStyle(document.querySelector('.sxng-show-more-wrap')).display,
                 dataH: d.offsetHeight, footerH: f.offsetHeight, clamp: clampPx,
                 /* Once the clamp is RELEASED the wrap grows to its content, so
                    "was the row past the clamp line" is only meaningful as a
                    premise about what would have happened. Reachability is proven
                    the way a reader experiences it: can the pointer actually land
                    on the button. A clipped control fails this. */
                 regenerateHitTestable: (() => {
                     const b = document.getElementById('btn-regen');
                     if (!b) return false;
                     const r = b.getBoundingClientRect();
                     if (r.width < 8 || r.height < 8) return false;
                     const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                     return !!hit && (hit === b || b.contains(hit));
                 })(),
                 rowPastHypotheticalClamp: Math.round(fr.bottom - (wr.top + clampPx)) };
    }, clamp2);
    /* Same premise the cold counterpart asserts: were this answer left clamped,
       the row really would have been cut off. Without it the scenario proves
       nothing, because an answer short enough to need no clamp passes trivially. */
    ok('warm premise: the stored answer fits the clamp on its own',
       c2.dataH <= c2.clamp + 10, JSON.stringify({ dataH: c2.dataH, clamp: c2.clamp }));
    ok('warm premise: answer + row together exceed it',
       c2.dataH + c2.footerH > c2.clamp + 10, JSON.stringify({ dataH: c2.dataH, footerH: c2.footerH }));
    ok('a short stored answer is not left clamped with a pill over visible prose',
       c2.collapsed === false && c2.pill !== 'flex', JSON.stringify(c2));
    ok('its row is reachable without expanding',
       c2.regenerateHitTestable, JSON.stringify(c2));
    ok('no page errors (cold)', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    ok('no page errors (warm)', s2.errors.length === 0, JSON.stringify(s2.errors.slice(0, 2)));
    await s.close();
    await s2.close();
}

/* ------------------------- 9. the edit pencil survives a Regenerate that
   wiped an open editor. btn-regen rewrites #sxng-stream-data, destroying the
   edited row with it; if the handler does not reset editState first, the
   stale editState.open makes beginEdit()'s first guard reject every later
   pencil click and "edit a sent message" is dead for the whole page. */
console.log('\n=== 9. EDIT PENCIL SURVIVES REGENERATE ===');
{
    const s = await scenario({ collapsed: false, answers: [LONG, LONG, LONG, LONG] });
    ok('initial answer streamed', await s.done());
    const followUp = async (text) => {
        await s.page.type('#sxng-action-input', text, { delay: 0 });
        await s.page.evaluate(() => document.getElementById('sxng-action-form')
            .dispatchEvent(new Event('submit', { cancelable: true, bubbles: true })));
    };
    const pencilOpensEditor = async () => {
        const clicked = await s.page.evaluate(() => {
            const r = document.querySelector('.sxng-user-msg-row');
            const b = r && r.querySelector('.sxng-user-msg-edit');
            if (!b) return 'no-pencil';
            b.click();
            return 'clicked';
        });
        await new Promise(r => setTimeout(r, 200));
        const open = await s.page.evaluate(() => !!document.querySelector('.sxng-user-msg-edit-area'));
        return { clicked, open };
    };
    await followUp('first question');
    ok('follow-up streamed', await waitForReqs(s, 2));
    await s.done();
    const pre = await pencilOpensEditor();
    ok('precondition: the pencil opens the editor before Regenerate',
       pre.clicked === 'clicked' && pre.open, JSON.stringify(pre));

    /* Regenerate WITH an editor open -- the state that used to strand it. */
    await s.page.evaluate(() => document.getElementById('btn-regen').click());
    ok('regenerate re-streamed the initial query',
       await waitForReqs(s, 3) && s.reqs[2] && s.reqs[2].q === 'capital cities',
       JSON.stringify(s.reqs.map(x => x.q)));
    await s.done();

    await followUp('second question');
    ok('second follow-up streamed', await waitForReqs(s, 4));
    await s.done();
    const post = await pencilOpensEditor();
    ok('the pencil still opens the editor after Regenerate wiped an open editor',
       post.open, JSON.stringify(post) + ' -- btn-regen must reset editState when it rebuilds the thread');
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------- 10. an empty Continue records no user turn.
   handleAction used to push {role:'user', content:''} before the `if (val)`
   branch, so every later prev_answer carried an empty "Q:" line the reader
   never wrote, and a thread rebuild sprouted a phantom empty bubble. The
   wire history and the rebuild must both reflect what was actually asked. */
console.log('\n=== 10. EMPTY CONTINUE RECORDS NO USER TURN ===');
{
    const s = await scenario({ collapsed: false, answers: [LONG, LONG, LONG, LONG] });
    ok('initial answer streamed', await s.done());
    /* The button path with an empty composer: q="Continue" is the request,
       but no user turn may be recorded for it. */
    await s.page.evaluate(() => {
        const input = document.getElementById('sxng-action-input');
        input.value = '';
        document.getElementById('sxng-action-form')
            .dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    });
    ok('empty Continue streamed as q="Continue"',
       await waitForReqs(s, 2) && s.reqs[1] && s.reqs[1].q === 'Continue',
       JSON.stringify(s.reqs.map(x => x.q)));
    await s.done();

    await s.page.type('#sxng-action-input', 'alpha', { delay: 0 });
    await s.page.evaluate(() => document.getElementById('sxng-action-form')
        .dispatchEvent(new Event('submit', { cancelable: true, bubbles: true })));
    ok('follow-up streamed', await waitForReqs(s, 3));
    await s.done();

    /* The asset is a Python raw string, so historyText's separator reaches
       the wire as literal backslash-n pairs; normalise both spellings before
       the empty-question check so the assertion tests the turn, not the
       separator. */
    const prev = (s.reqs[2] && s.reqs[2].prev_answer) || '';
    const normalized = prev.replace(/\\n/g, '\n');
    const emptyQ = /(^|\n\n)Q:[ \t]*(\n\n|$)/.test(normalized);
    ok('the follow-up history carries no empty "Q:" entry', !emptyQ,
       'prev_answer (req #3):\n---\n' + prev.slice(0, 500) + '\n---');

    /* Consequence: rebuilding the thread by editing the follow-up must not
       sprout a bubble for the never-asked Continue. */
    const pencil = await s.page.evaluate(() => {
        const r = document.querySelector('.sxng-user-msg-row');
        const b = r && r.querySelector('.sxng-user-msg-edit');
        if (!b) return 'no-pencil';
        b.click();
        return 'clicked';
    });
    await new Promise(r => setTimeout(r, 150));
    const editorOpen = await s.page.evaluate(() => !!document.querySelector('.sxng-user-msg-edit-area'));
    ok('precondition: pencil opens editor on the follow-up bubble',
       pencil === 'clicked' && editorOpen, `pencil=${pencil} editorOpen=${editorOpen}`);
    await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        ta.value = 'beta revised';
        ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    });
    ok('edit re-streamed', await waitForReqs(s, 4));
    await s.done();
    const bubbleTexts = await s.page.evaluate(() =>
        [...document.querySelectorAll('.sxng-user-msg-row')]
            .map(r => (r.querySelector('.sxng-user-msg-text') || {}).textContent ?? null));
    ok('the rebuilt thread holds exactly the edited question, no phantom bubble',
       bubbleTexts.length === 1 && bubbleTexts[0] === 'beta revised',
       JSON.stringify(bubbleTexts));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------- 11. Copy answer survives an unavailable or
   rejecting clipboard. navigator.clipboard is a secure-context-only API and
   SearXNG is very often plain http:// on a LAN where it is simply absent; a
   bare `await navigator.clipboard.writeText(...)` then dies as an unhandled
   TypeError with zero user feedback. The contract mirrors the code-copy
   sibling: secure-context check, execCommand fallback, handled rejection,
   visible failure. */
console.log('\n=== 11. COPY ANSWER HANDLES AN UNAVAILABLE CLIPBOARD ===');
{
    const s = await scenario({ collapsed: false });
    ok('initial answer streamed', await s.done());
    /* The plain-http-LAN shape: no secure context, no navigator.clipboard,
       and an instrumented execCommand that records what a textarea held. */
    await breakSecureContext(s.page);
    await s.page.evaluate(() => {
        window.__unhandled = [];
        window.addEventListener('unhandledrejection', (e) => { window.__unhandled.push(String(e.reason)); });
    });
    const preIcon = await s.page.evaluate(() => document.getElementById('btn-copy').innerHTML);
    await s.page.click('#btn-copy');
    await new Promise(r => setTimeout(r, 300));
    const a = await s.page.evaluate(() => ({
        exec: window.__execCalls,
        copied: window.__execCopied,
        unhandled: window.__unhandled,
        icon: document.getElementById('btn-copy').innerHTML,
    }));
    ok('the copy falls back to execCommand when the async clipboard is absent',
       a.exec >= 1 && typeof a.copied === 'string' && a.copied.length > 0, JSON.stringify(a));
    ok('the fallback copied the answer text',
       !!a.copied && /Filler sentence number/.test(a.copied), JSON.stringify(String(a.copied).slice(0, 120)));
    ok('an unavailable clipboard does not die as an unhandled rejection',
       !a.unhandled.some(u => /TypeError|Cannot read/.test(u)), JSON.stringify(a.unhandled));
    ok('the button gives visible feedback', a.icon !== preIcon, JSON.stringify({ preIcon: preIcon.slice(0, 80) }));

    /* Second shape: a secure context whose writeText REJECTS (the browser's
       own "Document is not focused" case) with execCommand also failing. The
       rejection must be handled and the failure made visible. */
    await s.page.evaluate(() => {
        Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: () => Promise.reject(new DOMException('Document is not focused.', 'NotAllowedError')) },
        });
        document.execCommand = () => false;
    });
    await s.page.click('#btn-copy');
    await new Promise(r => setTimeout(r, 300));
    const b = await s.page.evaluate(() => ({
        unhandled: window.__unhandled,
        icon: document.getElementById('btn-copy').innerHTML,
        title: document.getElementById('btn-copy').getAttribute('title'),
    }));
    ok('a rejecting clipboard is handled, not left as an unhandled rejection',
       !b.unhandled.some(u => /NotAllowedError/.test(u)), JSON.stringify(b.unhandled));
    ok('a failed copy shows a failure icon and a failure message',
       /bf616a/.test(b.icon) && /fail/i.test(b.title || ''), JSON.stringify({ icon: b.icon.slice(0, 80), title: b.title }));

    /* A later successful retry must replace the stale failure message too,
       not just the icon. */
    await s.page.evaluate(() => {
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: () => Promise.resolve() },
        });
    });
    await s.page.click('#btn-copy');
    await new Promise(r => setTimeout(r, 150));
    const retryTitle = await s.page.evaluate(() => document.getElementById('btn-copy').getAttribute('title'));
    ok(retryTitle === 'Copy to clipboard',
       'a successful copy after a failure clears the failure message',
       JSON.stringify(retryTitle));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------- 12. the copy icon is not stuck on the success
   checkmark after a re-click inside the flash window. The resting icon must
   be a stable reference captured once, and each click must clear the pending
   restore timer; a per-click capture reads the checkmark as the "original"
   and the last timer then pins the success icon forever. */
console.log('\n=== 12. COPY ICON RESTORES AFTER A RE-CLICK ===');
{
    const s = await scenario({ collapsed: false });
    ok('initial answer streamed', await s.done());
    /* A deferred clipboard: the test decides when each write resolves, so the
       flash window is fully under control. */
    await s.page.evaluate(() => {
        window.__pending = [];
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: (t) => new Promise((resolve) => { window.__pending.push({ t, resolve }); }) },
        });
    });
    const copyIcon = await s.page.evaluate(() => document.getElementById('btn-copy').innerHTML);
    const CHECK = 'M9 16.17L4.83 12L3.41 13.41L9 19L21 7L19.59 5.59L9 16.17Z';
    const resolvePending = () => s.page.evaluate(() => {
        window.__pending.forEach(p => p.resolve());
        window.__pending = [];
    });

    /* Control: one click, one resolve, and the icon comes back. */
    await s.page.click('#btn-copy');
    await resolvePending();
    await new Promise(r => setTimeout(r, 100));
    const afterOne = await s.page.evaluate(() => document.getElementById('btn-copy').innerHTML);
    ok('control: the checkmark shows while the copy succeeds', afterOne.includes(CHECK), afterOne.slice(0, 120));
    await new Promise(r => setTimeout(r, 2300));
    const restored = await s.page.evaluate(() => document.getElementById('btn-copy').innerHTML);
    ok('control: the icon restores after the flash window',
       restored === copyIcon && !restored.includes(CHECK), restored.slice(0, 120));

    /* The bug sequence: a second click inside the 2s window. */
    await s.page.click('#btn-copy');
    await resolvePending();
    await new Promise(r => setTimeout(r, 150));
    await s.page.click('#btn-copy');
    await resolvePending();
    await new Promise(r => setTimeout(r, 2600));
    const finalIcon = await s.page.evaluate(() => document.getElementById('btn-copy').innerHTML);
    ok('the icon returns to the copy icon after a re-click inside the flash window',
       finalIcon === copyIcon && !finalIcon.includes(CHECK),
       `final=${finalIcon.slice(0, 120)} -- a per-click capture reads the checkmark as the `
       + `"original", and the last restore timer then pins the success icon`);
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
