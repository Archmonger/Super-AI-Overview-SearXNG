/* The single action pill: one disclosure per response, holding a timeline of the
   actions the model took.

   Before this change every action drew its own card -- a reasoning block built one
   <details class="sxng-reasoning">, and so did each self-directed search -- so a
   four-step answer stacked four cards above the prose. The contract the suites here
   lock down is therefore about COUNT and about TITLE:

     * at most one pill per response, whatever the model did, and none at all if it
       did nothing;
     * the header title always shows the CURRENT action's status, and becomes
       "Four actions completed in 12s" -- or the lone action's own title when only
       one ran;
     * the rail is open while an action runs and collapses once the answer appears.

   The lifecycle assertions record the title through a MutationObserver installed
   before the page's own scripts run, rather than by polling. Polling a 40ms chunk
   schedule is a race that a busy CI host loses; an observer sees every value the
   widget actually wrote, in order, and cannot miss a state because it was
   overwritten between samples. */
import http from 'http';
import puppeteer from 'puppeteer';
import { cardHtml, RESEARCH_OPEN, RESEARCH_CLOSE, THINK_OPEN, THINK_CLOSE } from './parts.mjs';
import { wrap } from './harness.mjs';

let pass = 0, fail = 0;
const ok = (c, m, e = '') => {
    if (c) { pass++; console.log('  PASS ' + m); }
    else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + String(e).slice(0, 400) : '')); }
};

const SRC = await (await import('fs')).promises.readFile(
    process.env.SXA_PLUGIN || new URL('../super_ai_overview.py', import.meta.url).pathname, 'utf8');
const { ICSS } = await import('./parts.mjs');

/* ---------- 1. source-level invariants ---------- */
console.log('\n--- source: one builder, one closer, bounded state ---');
{
    const detailsBuilders = (SRC.match(/document\.createElement\('details'\)/g) || []).length;
    ok(detailsBuilders === 1, 'exactly one details builder remains (the pill)', 'n=' + detailsBuilders);
    /* Naming the card class is legal exactly once. Counting the assignment -- rather
       than banning the string -- is what lets pillEnsure keep it while still failing
       a machine that quietly re-adopted its own card. */
    const liveCards = SRC.match(/className = 'sxng-reasoning\b[^']*'/g) || [];
    ok(liveCards.length === 1, 'the card class is assigned once', JSON.stringify(liveCards));
    ok(((SRC.split('function pillEnsure()')[1] || '').split('function pillTitle')[0])
        .includes("className = 'sxng-reasoning sxng-reasoning-live'"),
        'that single assignment is the pill builder, not a machine');
    ok(/function pillBegin\(kind, label\)/.test(SRC), 'rung opener defined');
    ok(/function tlCloseItem\(item, finalLabel, quiet\)/.test(SRC), 'rung closer defined');
    ok(!/function endReasoning/.test(SRC),
        'the per-card closer is gone (it could close a rung by closing the whole pill)');
    /* Two rungs must be openable and two closable: the reasoning machine and the
       research machine. Counted as assignments/calls so prose that merely MENTIONS
       a function name cannot satisfy the check. */
    const begins = (SRC.match(/^\s*\w+ = pillBegin\(/gm) || []).length;
    ok(begins === 2, 'both machines open a rung', 'n=' + begins);
    const ends = (SRC.match(/^\s*pillEnd\(/gm) || []).length;
    ok(ends === 2, 'both machines close their own rung', 'n=' + ends);
    /* The finish call must be ordered before the reveal of the interactive row:
       collapsing the rail changes the answer's height, and the clamp decision is
       taken against that geometry. */
    ok(SRC.indexOf('pillFinish();\n\n            __INTERACTIVE_JS_COMPLETE__') > 0,
        'the pill is closed out before the action row is revealed and the clamp measured');
    ok((SRC.match(/^\s*pillFinish\(\);/gm) || []).length === 2,
        'closed out at end of stream AND in finally (the early-return and catch paths)',
        'n=' + (SRC.match(/^\s*pillFinish\(\);/gm) || []).length);
    ok(/Array\.prototype\.forEach\.call\(\s*\n?\s*tl\.body\.querySelectorAll\('\.sxng-tl-item-live'\)/.test(SRC),
        'the sweep closes rungs, not cards');
    ok(!/researchEl|researchBody/.test(SRC), 'no research code still names a removed card element');
}

console.log('\n--- source: the rail terminates, and every token is themed ---');
{
    ok(/\.sxng-tl-item::before[\s\S]{0,80}top: 0; height: [\d.]+rem;/.test(ICSS),
        'the segment above each node is bounded (does not run to the card edge)');
    ok(/\.sxng-tl-item:last-child::after \{ display: none; \}/.test(ICSS),
        'the rail stops at the last rung');
    ok(/\.sxng-tl-item:first-child::before \{ display: none; \}/.test(ICSS),
        'the rail starts at the first rung');
    /* Node and rail must share one centre line; if either offset is retuned without
       the other the rail visibly detaches from the dots. */
    const nodeTop = parseFloat((ICSS.match(/\.sxng-tl-node \{[\s\S]*?top: ([\d.]+)rem/) || [])[1]);
    const nodeH = parseFloat((ICSS.match(/\.sxng-tl-node \{[\s\S]*?width: ([\d.]+)rem/) || [])[1]);
    const seg = parseFloat((ICSS.match(/\.sxng-tl-item::before \{ top: 0; height: ([\d.]+)rem/) || [])[1]);
    ok(Number.isFinite(nodeTop) && Number.isFinite(nodeH) && Number.isFinite(seg)
        && Math.abs(seg - (nodeTop + nodeH / 2)) < 0.01,
        'the two rail segments meet at the node centre',
        JSON.stringify({ nodeTop, nodeH, seg }));
    for (const t of ['sxng-tl-rail', 'sxng-tl-node', 'sxng-tl-font', 'sxng-tl-meta']) {
        const n = (SRC.match(new RegExp('--' + t + ':', 'g')) || []).length;
        ok(n === 3, '--' + t + ' declared in all 3 theme blocks', 'n=' + n);
    }
    /* Every token must be consumed with a fallback, or a custom theme that omits it
       renders nothing rather than something sensible. */
    const uses = ICSS.match(/var\(--sxng-tl-[a-z-]+[,)]/g) || [];
    const bare = ICSS.match(/var\(--sxng-tl-[a-z-]+\)/g) || [];
    ok(uses.length >= 4, 'the rail rules consume the tokens', 'n=' + uses.length);
    ok(bare.length === 0, 'every token use carries a fallback', 'bare=' + bare.length);
    const rm = ICSS.slice(ICSS.indexOf('@media (prefers-reduced-motion: reduce)'));
    ok(/\.sxng-tl-item-live \.sxng-tl-node \{ animation: none/.test(rm),
        'reduced motion stops the node pulse');
    ok(/\.sxng-tl-body \{ animation: none; \}/.test(rm), 'reduced motion drops the rail entry fade');
    /* A rung body is a .sxng-thought-content, so it inherits that rule's monospace
       pre-wrap look; the item replaces the padding, and must, or every rung gains a
       second layer of indent. */
    ok(/\.sxng-tl-item \.sxng-thought-content \{[\s\S]*?padding: [\d.]+rem 0/.test(ICSS),
        'the rung body replaces the card padding with its own');
    ok(!ICSS.includes('innerHTML'), 'style block carries no script');
}

/* ---------- the page: a stub stream we can stall, and a title recorder ---------- */
const PAUSE = '@@PAUSE@@';
const PAUSE_MS = 1200;
/* Like PAUSE, but the stream stops until the test fetches /release. A wall-clock
   pause is a race wearing a mask: the reader's click has to land inside the pause,
   and a test that only wins on a fast machine is a test that fails in CI. HOLD makes
   "mid-stream" a state the server guarantees rather than a window the test hopes to
   hit -- the response is neither written nor ended while held, so the terminal
   cursor is provably still there. */
const HOLD = '@@HOLD@@';

function serve({ chunks, theme = 'theme-dark', delay = 8 }) {
    /* One resolver per HOLD. /hold asks whether the stub is parked (without
       consuming the park), /release hands the next one its continuation -- splitting
       the two is what lets a test wait for a park and then release it deliberately,
       rather than guessing that a pause has started. */
    const waiting = [];
    const srv = http.createServer((req, res) => {
        if (req.url.startsWith('/hold')) {
            res.writeHead(waiting.length ? 204 : 409);
            res.end();
            return;
        }
        if (req.url.startsWith('/release')) {
            const next = waiting.shift();
            res.writeHead(next ? 204 : 409);
            res.end();
            if (next) next();
            return;
        }
        if (req.method === 'POST' && req.url.startsWith('/super-ai-overview/stream')) {
            req.resume();
            req.on('end', () => {
                res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
                let i = 0;
                /* A self-scheduling chain, not setInterval: an interval fires on its own
                   clock, so a PAUSE branch inside it returns and the next chunk goes out
                   anyway -- the "wait" would never actually hold the stream. */
                const tick = () => {
                    if (i >= chunks.length) { res.end(); return; }
                    const piece = chunks[i++];
                    if (piece === PAUSE) { setTimeout(tick, PAUSE_MS); return; }
                    if (piece === HOLD) { waiting.push(() => setTimeout(tick, delay)); return; }
                    res.write(piece);
                    setTimeout(tick, delay);
                };
                setTimeout(tick, delay);
            });
            return;
        }
        if (req.url.startsWith('/super-ai-overview/cached-answer')) {
            /* A stored-empty entry is the production shape of a miss and keeps the
               console clean; answering 404 would make every "no page errors"
               assertion here fail on the stub's own behaviour. */
            res.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
            return res.end(JSON.stringify({ answer: '' }));
        }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(wrap(cardHtml({ context: 'ctx' }), theme));
    });
    return srv;
}

/* Record every title the widget WRITES, in order, from before its own scripts
   run. A MutationObserver cannot do this: the reasoning machine consumes an
   opener and a closer in one synchronous pass, so "Thinking" exists only between
   two writes inside the same task and a microtask-batched observer reports just
   the survivor -- which is exactly the state under test. Patching setAttribute
   records the writes themselves, so an intermediate title is visible even when no
   frame was ever painted showing it. */
async function load(chunks, opts = {}) {
    const srv = serve({ chunks, theme: opts.theme, delay: opts.delay });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
    await page.setViewport({ width: 1100, height: 900 });
    if (opts.reducedMotion) {
        await page.emulateMediaFeatures([{ name: 'prefers-reduced-motion', value: 'reduce' }]);
    }
    await page.evaluateOnNewDocument(() => {
        window.__titles = [];
        window.__openStates = [];
        const push = (arr, v) => {
            /* null is "nothing recorded"; '' is the placeholder the pill is built
               with before its first action, which is not a status a reader could
               have seen, so neither is a state. */
            if (v !== null && v !== '' && arr[arr.length - 1] !== v) arr.push(v);
        };
        const set = Element.prototype.setAttribute;
        const rm = Element.prototype.removeAttribute;
        Element.prototype.setAttribute = function (name, value) {
            if (name === 'data-live-label' && this.tagName === 'SUMMARY') {
                push(window.__titles, String(value));
            }
            if (name === 'open' && this.tagName === 'DETAILS') push(window.__openStates, true);
            return set.call(this, name, value);
        };
        Element.prototype.removeAttribute = function (name) {
            if (name === 'open' && this.tagName === 'DETAILS') push(window.__openStates, false);
            return rm.call(this, name);
        };
    });
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}`,
        { waitUntil: 'domcontentloaded' });
    /* Two halves of one handshake. parked() waits until the stub is genuinely stopped
       at a HOLD (rather than assuming a delay was long enough), and release() hands it
       its continuation. Both return false instead of hanging if the park never
       arrives, so a mistake in the chunk script fails an assertion rather than timing
       out the suite. Declared as locals, not object methods, because drain composes
       them and an object literal cannot see its own siblings. */
    const parked = async (tries = 400) => {
        for (let i = 0; i < tries; i++) {
            const s = await fetch(`http://127.0.0.1:${srv.address().port}/hold`)
                .then(r => r.status, () => 0);
            if (s === 204) return true;
            await new Promise(r => setTimeout(r, 25));
        }
        return false;
    };
    const release = async () => (await fetch(`http://127.0.0.1:${srv.address().port}/release`)
        .then(r => r.status, () => 0)) === 204;
    /* Let the script run to its end: release every remaining HOLD. A short park wait
       per lap, because after a release the stub needs a moment to reach the next HOLD
       -- the long default would hang for its whole timeout once the stream ended. */
    const drain = async () => {
        for (let i = 0; i < 32; i++) {
            if (!(await parked(20))) return true;
            if (!(await release())) return true;
        }
        return false;
    };
    return {
        page, errors, parked, release, drain,
        close: async () => { await browser.close(); srv.close(); },
    };
}

/* Done means the terminal cursor is gone: it is re-attached whenever the
   reconcile temporarily moves it, so its absence is the only reliable signal that
   the stream finished rather than merely paused. */
const settled = (page) => page.waitForFunction(() => {
    const d = document.getElementById('sxng-stream-data');
    return !!(d && !d.querySelector('.sxng-cursor') && d.childElementCount > 0);
}, { timeout: 25000 }).then(() => true, () => false);

const snapshot = () => {
    const d = document.getElementById('sxng-stream-data');
    const pills = Array.from(d.querySelectorAll('details.sxng-reasoning'));
    return {
        text: d.innerText,
        html: d.innerHTML,
        pillCount: pills.length,
        titles: window.__titles,
        openStates: window.__openStates,
        pills: pills.map(p => {
            const sum = p.querySelector('summary');
            return {
                cls: p.className,
                title: sum ? sum.getAttribute('data-live-label') : null,
                duration: sum ? sum.getAttribute('data-thought-duration') : null,
                open: p.hasAttribute('open'),
                summaryText: sum ? sum.textContent : null,
                live: p.classList.contains('sxng-reasoning-live'),
                rungs: Array.from(p.querySelectorAll('.sxng-tl-item')).map(i => ({
                    kind: i.getAttribute('data-tl-kind'),
                    label: (i.querySelector('.sxng-tl-label') || {}).textContent,
                    meta: (i.querySelector('.sxng-tl-meta') || {}).textContent,
                    body: (i.querySelector('.sxng-thought-content') || {}).textContent,
                    live: i.classList.contains('sxng-tl-item-live'),
                    injected: !!i.querySelector('img,iframe,svg,script,object,video,audio,[src],[href],[onerror]'),
                })),
            };
        }),
    };
};

const span = (query, payload) => RESEARCH_OPEN + query + '\n' + JSON.stringify(payload) + RESEARCH_CLOSE;
const SRC_ = (u, t, s) => ({ u, t, s, f: '' });

/* ---------- 2. no actions, no pill ---------- */
console.log('\n=== AN ANSWER THAT DOES NOTHING DRAWS NO PILL ===');
{
    const { page, errors, close } = await load(['The answer is plain prose, with no reasoning and no search.']);
    ok(await settled(page), 'stream completed');
    const r = await page.evaluate(snapshot);
    ok(r.pillCount === 0, 'no pill at all for an action-free answer', 'n=' + r.pillCount);
    ok(await page.evaluate(() => !document.querySelector('.sxng-tl-body, .sxng-tl-item')),
        'no rail or rung left behind');
    ok(r.text.includes('plain prose'), 'the answer still rendered', r.text.slice(0, 60));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await close();
}

/* ---------- 3. one action surfaces its own title ---------- */
console.log('\n=== ONE ACTION SURFACES ITS OWN TITLE ===');
{
    const { page, errors, close } = await load(
        [THINK_OPEN + ' weighing the options carefully ' + THINK_CLOSE + ' The answer is forty-two.']);
    ok(await settled(page), 'stream completed');
    const r = await page.evaluate(snapshot);
    ok(r.pillCount === 1, 'one pill', 'n=' + r.pillCount);
    const p = r.pills[0] || {};
    ok(p.title === 'Thoughts', 'title is the single action\'s own final title, not a count', String(p.title));
    ok(/^\d+s$/.test(p.duration || ''), 'elapsed time is on the header', String(p.duration));
    ok(p.live === false, 'live state cleared', p.cls);
    ok(p.open === false, 'collapsed once the answer is on screen', String(p.open));
    ok(p.summaryText === '', 'summary holds no text nodes (title and time are generated)',
        JSON.stringify(p.summaryText));
    ok((p.rungs || []).length === 1, 'one rung', 'n=' + (p.rungs || []).length);
    const rung = (p.rungs || [])[0] || {};
    ok(rung.kind === 'think', 'rung records its kind', String(rung.kind));
    ok(rung.label === 'Thoughts', 'rung label is past tense', String(rung.label));
    ok(rung.meta === '', 'rung duration moved to the header rather than being shown twice',
        JSON.stringify(rung.meta));
    ok(/weighing the options/.test(rung.body || ''), 'chain of thought stays in the rung',
        String(rung.body).slice(0, 40));
    ok(!r.text.includes('weighing the options'), 'chain of thought stays out of the answer body');
    ok(r.titles.length >= 2 && r.titles[0] === 'Thinking',
        'title started life as the live status', JSON.stringify(r.titles.slice(0, 3)));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await close();
}

/* ---------- 4. the lifecycle, recorded rather than polled ---------- */
console.log('\n=== THE TITLE TRACKS THE MOST RECENT ACTION ===');
{
    const chunks = [
        THINK_OPEN + ' first thought ' + THINK_CLOSE,
        'Lead in. ',
        RESEARCH_OPEN + 'why is the sky orange\n',
        PAUSE,
        JSON.stringify({ s: [SRC_('https://en.example/sky', 'Sky', 'snip')], n: 2 }) + RESEARCH_CLOSE,
        ' and the answer [2]. ',
        THINK_OPEN + ' second thought ' + THINK_CLOSE,
        ' Done.',
    ];
    const { page, errors, close } = await load(chunks, { delay: 12 });
    ok(await settled(page), 'stream completed');
    const r = await page.evaluate(snapshot);
    ok(r.pillCount === 1, 'four actions still produced ONE pill', 'n=' + r.pillCount);

    /* The whole point of the change, stated as an ordered sequence. Duplicates are
       collapsed by the recorder, so this is the distinct titles the widget wrote,
       in the order it wrote them. */
    const want = ['Thinking', 'Thoughts', 'Researching', 'Researching: why is the sky orange',
        'Researched: why is the sky orange', 'Thinking', 'Thoughts',
        'Three actions completed in 1s'];
    const seen = r.titles;
    let i = 0;
    for (const t of seen) if (i < want.length - 1 && t === want[i]) i++;
    /* Every step but the last must have been written; the total is asserted on its
       own below, because its seconds depend on how fast the stub ran. */
    ok(i === want.length - 1, 'titles walk the lifecycle in order',
        'want=' + JSON.stringify(want) + ' seen=' + JSON.stringify(seen));
    ok(/^Three actions completed in \d+s$/.test(seen[seen.length - 1] || ''),
        'the last title is the spelled-out total', String(seen[seen.length - 1]));
    /* A search that has not been named yet must not read as a hang with no
       information: the bare "Researching" appears before the query lands. */
    ok(seen.indexOf('Researching') < seen.indexOf('Researching: why is the sky orange'),
        'the query is mirrored into the title as it arrives');

    const p = r.pills[0] || {};
    ok((p.rungs || []).length === 3, 'three actions, three rungs', 'n=' + (p.rungs || []).length);
    ok(p.rungs.every(x => !x.live), 'no rung left pulsing', JSON.stringify(p.rungs.map(x => x.live)));
    ok(p.rungs.every(x => /^\d+s$/.test(x.meta || '')),
        'each rung keeps its own duration when the header reports a total',
        JSON.stringify(p.rungs.map(x => x.meta)));
    ok(p.duration === '', 'header carries no separate duration once the total is in the title',
        JSON.stringify(p.duration));
    ok(p.rungs.map(x => x.kind).join(',') === 'think,search,think',
        'rung kinds are recorded per action, in order', p.rungs.map(x => x.kind).join(','));
    /* The rail opens for an action and closes for the answer -- and the observer,
       not a poll, saw both. */
    ok((r.openStates || []).includes(true) && (r.openStates || [])[r.openStates.length - 1] === false,
        'the rail was open while actions ran and collapsed afterwards',
        JSON.stringify(r.openStates));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 3).join('|'));
    await close();
}

/* ---------- 4b. the collapse belongs to the PROSE, not to the end of stream ----------
   pillFinish() also removes `open`, so an assertion that only inspects a finished
   answer cannot tell "the rail closes when the answer appears" from "the rail closes
   when the stream ends". Both cases therefore sample DURING the stream, with the
   cursor still in the DOM as proof of it.

   Two cases, because there are two render paths and each is the only one that fires
   for its shape: a committed line goes through appendMdLine(), and a line still
   being typed goes only through drawProvisional(). Dropping either hook leaves the
   rail open through a real, observable stretch of the answer. */
console.log('\n=== THE RAIL CLOSES WHEN PROSE APPEARS, NOT WHEN THE STREAM ENDS ===');
for (const [label, chunks] of [
    /* Stalls with the buffer EMPTY after a newline: drawProvisional is not called
       for an empty tail, so only the committed-line hook can have closed the rail. */
    ['a committed line', [THINK_OPEN + ' a thought ' + THINK_CLOSE, 'First line of the answer.\n',
        PAUSE, 'Second line, and done.']],
    /* Stalls mid-line, before any newline: only the preview hook can have fired. */
    ['a line still being typed', [THINK_OPEN + ' a thought ' + THINK_CLOSE,
        'First line of the answer, still arriving', PAUSE, ' and finished.\n\nDone.']],
]) {
    const { page, errors, close } = await load(chunks, { delay: 12 });
    /* Wait for prose AND for the rail to have been open at some point, then sample
       while the terminal cursor is still there. */
    await page.waitForFunction(() => {
        const d = document.getElementById('sxng-stream-data');
        return !!(d && /First line of the answer/.test(d.innerText) && d.querySelector('.sxng-cursor'));
    }, { timeout: 15000 }).catch(() => {});
    const mid = await page.evaluate(() => {
        const p = document.querySelector('details.sxng-reasoning');
        const d = document.getElementById('sxng-stream-data');
        return p && {
            open: p.hasAttribute('open'),
            streaming: !!d.querySelector('.sxng-cursor'),
            rungLive: !!p.querySelector('.sxng-tl-item-live'),
        };
    });
    ok(!!mid, 'the pill exists mid-stream (' + label + ')');
    ok(mid && mid.streaming === true,
        'the sample really was taken while the stream was open (' + label + ')',
        JSON.stringify(mid));
    ok(mid && mid.rungLive === false, 'the action itself had finished (' + label + ')',
        JSON.stringify(mid));
    ok(mid && mid.open === false,
        'the rail is already closed while the answer is still streaming (' + label + ')',
        JSON.stringify(mid));
    ok(errors.length === 0, 'no page errors (' + label + ')', errors.slice(0, 2).join('|'));
    await close();
}

/* ---------- 4c. and the collapse stops when the stream does ----------
   The mirror of 4b, and the half that makes it a design rather than a hijack: both
   collapse hooks live in the renderers, so once nothing more is streaming a reader
   who opens the rail keeps it open. A control that re-closed itself after the answer
   was finished would be a control the reader does not own. */
console.log('\n=== A READER OPENS THE RAIL AFTER THE ANSWER AND IT STAYS OPEN ===');
{
    const { page, errors, close } = await load(
        [THINK_OPEN + ' a thought ' + THINK_CLOSE, 'The finished answer.\n'], { delay: 10 });
    ok(await settled(page), 'stream completed');
    /* Settle before reading the CLOSED baseline: pillFinish removes `open` at end of
       stream and the chevron animates over 0.2s, so a read taken immediately returns
       the transition's starting matrix -- the open value -- and the two states below
       would then look identical for a reason that has nothing to do with the CSS. */
    await new Promise(r => setTimeout(r, 400));
    /* Install the re-collapse tripwire BEFORE the click: a periodic collapse needs
       several samples to reveal itself, and installing it after the click would race
       whichever frame fires first. It lives in the page so it keeps firing across the
       whole observation window without a round trip per frame. */
    await page.evaluate(() => {
        const p = document.querySelector('details.sxng-reasoning');
        window.__collapseStrikes = 0;
        const mo = new MutationObserver(() => {
            if (p.hasAttribute('open') === false) window.__collapseStrikes++;
        });
        mo.observe(p, { attributes: true, attributeFilter: ['open'] });
        window.__mo = mo;
    });
    const start = await page.evaluate(() => {
        const p = document.querySelector('details.sxng-reasoning');
        if (!p) return null;
        return {
            open: p.hasAttribute('open'),
            /* The chevron is a base transform with no transition on its own, so
               comparing the two states is the only way to prove the open selector is
               the one being matched -- /matrix/ alone would pass if the open rule
               never applied. */
            chev: getComputedStyle(p.querySelector('.sxng-thought-chev')).transform,
        };
    });
    ok(start && start.open === false, 'it starts collapsed', JSON.stringify(start));
    await page.click('details.sxng-reasoning summary');
    await new Promise(r => setTimeout(r, 320));
    const opened = await page.evaluate(() => {
        const p = document.querySelector('details.sxng-reasoning');
        const sum = p.querySelector('summary');
        const body = p.querySelector('.sxng-tl-body');
        const cs = getComputedStyle(body);
        return {
            open: p.hasAttribute('open'),
            display: cs.display,
            height: body.getBoundingClientRect().height,
            chev: getComputedStyle(sum.querySelector('.sxng-thought-chev')).transform,
            /* The whole point of the open state: the rungs are actually visible. */
            rungVisible: (() => {
                const i = p.querySelector('.sxng-tl-item');
                const r = i.getBoundingClientRect();
                return r.height > 8 && r.width > 40;
            })(),
        };
    });
    ok(opened.open === true, 'clicking the header opens the rail', String(opened.open));
    ok(opened.display !== 'none' && opened.height > 8,
        'the rail has real height when open', JSON.stringify([opened.display, opened.height]));
    ok(opened.rungVisible, 'the rungs are visible once opened');
    /* The chevron is asserted by ANGLE, not by "the two states differ". Deleting the
       [open] rule leaves the closed state rotated one way by .sxng-reasoning:not([open])
       and the open state rotated the other way by the base rule, so the two still
       differ and a difference test stays green with the rule gone. Exact matrices are
       the only way to prove the [open] selector is the one being matched. The angles
       belong to the inherited chrome, not to this feature; if that chrome is ever
       redesigned, both literals move together. */
    const M45 = /matrix\(0\.707107, 0\.707107, -0\.707107, 0\.707107, 0, 0\)/;
    const M45N = /matrix\(0\.707107, -0\.707107, 0\.707107, 0\.707107, 0, 0\)/;
    ok(M45N.test(String(start.chev)), 'closed chevron points right (rotate(-45deg))',
        String(start.chev));
    ok(M45.test(String(opened.chev)), 'open chevron points down (rotate(45deg) from the [open] rule)',
        String(opened.chev));
    /* Nothing re-closes it. Both collapse hooks live in the two renderers, so once
       nothing more is streaming there is no caller left -- but "no caller left" is a
       claim about the code, so the page itself answers it: an observer counts every
       removal of `open` over a window long enough for a stray interval or a late
       render to have fired, and a single strike fails. A final hasAttribute read
       cannot catch a collapse that fires and is re-opened, and a single setTimeout
       (collapse, 200) mutation survived exactly that way. */
    await new Promise(r => setTimeout(r, 900));
    const still = await page.evaluate(() => {
        const p = document.querySelector('details.sxng-reasoning');
        return { open: p && p.hasAttribute('open'), strikes: window.__collapseStrikes };
    });
    ok(still.open === true, 'the reader keeps the rail open after the stream',
        JSON.stringify(still));
    ok(still.strikes === 0, 'nothing removed `open` after the reader set it',
        JSON.stringify(still));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await close();
}

/* ---------- 4d. a reader who clicks DURING the answer keeps what they clicked ----------
   The bug this locks: pillCollapse() is called from both renderers, i.e. once per
   line of prose, so a reader who expands the rail mid-answer had it re-collapsed by
   the very next token. Section 4c only proves the after-the-stream half -- with
   nothing left streaming, an unguarded collapse has no caller left to misbehave, so
   4c passes on the buggy build. Both halves need the same trick 4b needed: sample
   while the cursor is still in the DOM.

   Both directions matter, because tl.auto retires the whole auto policy rather than
   one direction of it. A reader who closes the rail to get the answer out of the way
   must not have it reopened by the next action -- that is the same hijack wearing the
   other direction's clothes, and it is the only thing keeping pillBegin's guard from
   being dead code. */
console.log('\n=== A READER WHO CLICKS MID-STREAM OWNS THE OPEN STATE FROM THEN ON ===');
/* Each case holds the stub BEFORE the click (so the click lands mid-stream, which a
   wall-clock pause cannot promise) and AGAIN after the chunk the gate waits for.
   Without that second hold the remaining chunks land inside ~36ms of the gate
   firing, and the sample reads a finished stream -- a failure that looks like the
   widget misbehaving but is the stub outrunning the test. The gate names what must
   render after the click for the sample to mean anything: prose growth in the
   expanded case (appendMdLine's collapse hook is what is under test), and a NEW
   action starting in the closed case (pillBegin's guard). */
for (const [label, chunks, expectOpen, probe, gate] of [
    /* Click must EXPAND, so the pre-click state has to be closed: the collapse is
       driven by line 1 rendering, and the HOLD does not guarantee that render has
       reached the DOM yet. Waiting for it below is not belt-and-braces -- without it a
       click can land on a still-open pill, close it, and have the test count the
       reader's own click as the widget's hijack. That was the flake here: same code,
       two different pre-click states depending on how fast the page drained. */
    ['expanded mid-stream stays open',
        [THINK_OPEN + ' a thought ' + THINK_CLOSE, 'First line of the answer.\n',
            HOLD, 'Second line of the answer.\n', HOLD, 'Done.'],
        true, 'open',
        /* Wait for the SECOND LINE specifically, not for innerText to grow: the pill's
           own title and per-rung duration are CSS-generated content and Chrome counts
           them in innerText, so a length gate can be satisfied by the rung's duration
           stamp landing before any prose has rendered -- and then samples a mid-stream
           that appendMdLine has not run through yet, which is exactly the moment the
           collapse hook was supposed to have fired. Measured that way, removing the
           guard failed only the end-of-stream assertions and left this one green. */
        () => document.getElementById('sxng-stream-data').innerText
            .includes('Second line of the answer')],
    /* Click must COLLAPSE, so the pre-click state has to be open, which a live rung
       guarantees: no prose has been committed yet at this HOLD. */
    ['closed mid-action stays closed',
        [THINK_OPEN + ' a long living thought ', HOLD,
            span('a later search', { s: [SRC_('https://a.example/1', 'A', 'x')], n: 2 }) + ' tail.',
            HOLD, THINK_CLOSE + ' Done.'],
        false, 'closed',
        /* Likewise: wait for the search rung's own label, which only exists once that
           research span has been parsed. */
        () => {
            const r = document.querySelector('.sxng-tl-item[data-tl-kind="search"] .sxng-tl-label');
            return !!r && /Researched/.test(r.textContent || '');
        }],
]) {
    const { page, errors, parked, release, drain, close } = await load(chunks, { delay: 12 });
    /* Park at the first HOLD before looking at anything, so the stream cannot run on
       while the test is deciding what to assert about the pre-click state. */
    ok(await parked(), 'the stub was parked mid-stream before anything was observed');
    /* The precondition the click acts ON, waited for rather than assumed: the expanded
       case needs a closed pill (so the click expands), the closed case needs a live
       rung with the rail open (so the click collapses). Hard-coding the expectation
       instead was the flake here -- on a fast page the collapse from line 1 had not
       rendered at the first HOLD, the click closed a still-open pill, and the tripwire
       then counted the reader's own click as a hijack. */
    const precondition = label.startsWith('expanded')
        ? () => {
            const p = document.querySelector('details.sxng-reasoning');
            return !!p && !p.hasAttribute('open');
        }
        : () => {
            const p = document.querySelector('details.sxng-reasoning');
            return !!p && p.hasAttribute('open') && !!p.querySelector('.sxng-tl-item-live');
        };
    const ready = await page.waitForFunction(precondition, { timeout: 15000, polling: 25 })
        .then(() => true, () => false);
    ok(ready, 'the pill was in the expected state before the click (' + label + ')');
    /* Tripwire installed BEFORE the click and armed with the state the click will
       produce -- read off expectOpen, not hard-coded per case. It keeps counting in
       the page across the whole window without a round trip per frame, and reads each
       record's oldValue rather than the current attribute: a microtask-batched
       observer sees only the survivor, so a hijack that closed the rail and re-opened
       it between two samples would otherwise vanish. oldValue says which way each
       individual mutation went. Arming BEFORE the click is deliberate and safe: the
       reader's own click moves `open` in the direction that is not counted (an
       expected-open pill counts removals, an expected-closed one counts additions),
       so the click cannot be mistaken for a hijack, while a widget mutation landing
       between arming and the click -- the stub is parked, so there should be none --
       is caught rather than skipped. */
    await page.evaluate((willBeOpen) => {
        const p = document.querySelector('details.sxng-reasoning');
        window.__strikes = 0;
        window.__reopens = 0;
        window.__armed = null;
        window.__want = willBeOpen;
        new MutationObserver((recs) => {
            if (window.__armed === null) return;
            for (const r of recs) {
                if (window.__want === true && r.oldValue !== null) window.__strikes++;
                if (window.__want === false && r.oldValue === null) window.__reopens++;
            }
        }).observe(p, { attributes: true, attributeOldValue: true, attributeFilter: ['open'] });
    }, expectOpen);
    /* Arm the tripwire, click, then let the render the gate waits for arrive. */
    await page.evaluate(() => { window.__armed = true; });
    await page.click('details.sxng-reasoning summary');
    ok(await release(), 'the stub released the chunk the gate waits for');
    const grew = await page.waitForFunction(gate, { timeout: 15000, polling: 50 })
        .then(() => true, () => false);
    ok(grew, 'the post-click render really happened (' + label + ')');
    const mid = await page.evaluate(() => {
        const p = document.querySelector('details.sxng-reasoning');
        const d = document.getElementById('sxng-stream-data');
        return {
            open: p.hasAttribute('open'),
            streaming: !!d.querySelector('.sxng-cursor'),
            strikes: window.__strikes,
            reopens: window.__reopens,
        };
    });
    ok(mid.streaming === true, 'sampled while the stream was still running (' + label + ')',
        JSON.stringify(mid));
    ok(mid.open === expectOpen,
        'the reader\'s ' + probe + ' survived a render mid-stream (' + label + ')',
        JSON.stringify(mid));
    ok(mid.strikes === 0 && mid.reopens === 0,
        'nothing touched `open` after the reader took over (' + label + ')',
        JSON.stringify(mid));
    ok(await drain(), 'the stub drained without leaving a hold parked (' + label + ')');
    ok(await settled(page), 'stream reached a terminal (' + label + ')');
    const end = await page.evaluate(() => {
        const p = document.querySelector('details.sxng-reasoning');
        return {
            open: p.hasAttribute('open'),
            strikes: window.__strikes,
            reopens: window.__reopens,
            /* The title still has to be written: handing over the open state must not
               cost the pill its aggregate summary. */
            title: p.querySelector('summary').getAttribute('data-live-label'),
            live: p.classList.contains('sxng-reasoning-live'),
        };
    });
    ok(end.open === expectOpen,
        'the terminal did not overrule the reader either (' + label + ')', JSON.stringify(end));
    ok(end.strikes === 0 && end.reopens === 0,
        'nothing touched `open` at any point after the click (' + label + ')',
        JSON.stringify(end));
    ok(/actions completed|Thoughts/.test(String(end.title)),
        'the pill still titles itself normally (' + label + ')', String(end.title));
    ok(end.live === false, 'the sheen still stops at the end of the actions (' + label + ')');
    ok(errors.length === 0, 'no page errors (' + label + ')', errors.slice(0, 2).join('|'));
    await close();
}

/* ---------- 5. layout: one node per rung, rail terminates ---------- */
console.log('\n=== MEASURED LAYOUT ===');
{
    const chunks = [
        THINK_OPEN + ' a thought ' + THINK_CLOSE,
        'Preamble. ',
        span('two rung query', { s: [SRC_('https://a.example/1', 'A', 'x')], n: 2 }),
        ' trailing [2].',
    ];
    const { page, errors, close } = await load(chunks, { delay: 10 });
    ok(await settled(page), 'stream completed');
    const geo = await page.evaluate(() => {
        const p = document.querySelector('details.sxng-reasoning');
        if (!p) return null;
        const items = Array.from(p.querySelectorAll('.sxng-tl-item'));
        const box = p.getBoundingClientRect();
        const rows = items.map((it, idx) => {
            const node = it.querySelector('.sxng-tl-node');
            const before = getComputedStyle(it, '::before');
            const after = getComputedStyle(it, '::after');
            const nb = node.getBoundingClientRect();
            return {
                idx,
                nodeW: nb.width, nodeH: nb.height,
                nodeLeft: nb.left - box.left,
                above: before.display, below: after.display,
                label: (it.querySelector('.sxng-tl-label') || {}).textContent,
                fontSize: parseFloat(getComputedStyle(it.querySelector('.sxng-tl-label')).fontSize),
            };
        });
        /* Is the pill above the answer prose, in reading order? */
        const firstText = Array.from(document.getElementById('sxng-stream-data').childNodes)
            .find(n => (n.textContent || '').trim().length > 12);
        /* The rail's vertical insets. Asserted from the computed style because that IS
           the contract the request named -- top padding equal to bottom -- and from the
           rendered geometry too, since a first node tucked under the header reads as
           clipped. Measured, not read from the stylesheet text, so a rule overridden
           by a later selector still fails here. */
        const pad = (() => {
            const body = p.querySelector('.sxng-tl-body');
            const cs = getComputedStyle(body);
            const items = Array.from(p.querySelectorAll('.sxng-tl-item'));
            const bb = body.getBoundingClientRect();
            const first = items[0].getBoundingClientRect();
            const last = items[items.length - 1].getBoundingClientRect();
            const sum = p.querySelector('summary').getBoundingClientRect();
            const node = items[0].querySelector('.sxng-tl-node').getBoundingClientRect();
            return {
                top: cs.paddingTop, bottom: cs.paddingBottom,
                above: first.top - bb.top, below: bb.bottom - last.bottom,
                headerGap: node.top - sum.bottom,
            };
        })();
        return {
            rows,
            pad,
            pillTop: box.top,
            firstAnswerTop: firstText ? (firstText.nodeType === 1
                ? firstText.getBoundingClientRect().top
                : (() => { const r = document.createRange(); r.selectNodeContents(firstText); return r.getBoundingClientRect().top; })())
                : null,
            overflowHidden: getComputedStyle(p).overflow,
        };
    });
    ok(!!geo, 'the pill is present to measure');
    if (geo) {
        ok(geo.rows.length === 2, 'two rungs measured', 'n=' + geo.rows.length);
        ok(geo.rows.every(r => r.nodeW > 3 && r.nodeH > 3), 'every rung has a visible node',
            JSON.stringify(geo.rows.map(r => [r.nodeW, r.nodeH])));
        ok(Math.abs(geo.rows[0].nodeLeft - geo.rows[1].nodeLeft) < 0.6,
            'nodes share one column', JSON.stringify(geo.rows.map(r => r.nodeLeft)));
        ok(geo.rows[0].above === 'none', 'the first rung has no rail above its node', geo.rows[0].above);
        ok(geo.rows[1].below === 'none', 'the last rung has no rail below its node', geo.rows[1].below);
        ok(geo.rows[0].below !== 'none', 'the rungs are connected', geo.rows[0].below);
        ok(geo.firstAnswerTop !== null && geo.pillTop <= geo.firstAnswerTop,
            'the pill sits before the answer prose',
            JSON.stringify([geo.pillTop, geo.firstAnswerTop]));
        ok(geo.rows.every(r => r.fontSize > 8), 'rung labels are legible',
            JSON.stringify(geo.rows.map(r => r.fontSize)));
        /* The rail's vertical padding is symmetric -- 0.62rem on both ends, so the
           first rung sits as far below the header as the last sits above the card's
           bottom edge. Asserted in px because computed style resolves rem, and the
           rendered gap is what a reader sees: before the fix this measured 1.44px
           above against 8.92px below. */
        ok(Math.abs(parseFloat(geo.pad.top) - parseFloat(geo.pad.bottom)) < 0.6,
            'the rail pads its top as much as its bottom',
            JSON.stringify([geo.pad.top, geo.pad.bottom]));
        ok(Math.abs(geo.pad.above - geo.pad.below) < 0.6,
            'the first and last rung sit equally far from the rail edges',
            JSON.stringify([geo.pad.above.toFixed(2), geo.pad.below.toFixed(2)]));
        ok(geo.pad.above > 4,
            'the first rung is not tucked against the header', geo.pad.above.toFixed(2));
    }
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await close();
}

/* ---------- 6. XSS: the rung is built from untrusted strings ---------- */
console.log('\n=== XSS BOUNDARY (model reasoning, model query, remote titles) ===');
{
    const evil = '<img src=x onerror="window.__p1=1"><iframe src=javascript:alert(1)>';
    const chunks = [
        THINK_OPEN + 'payload <script>window.__p2=1</script> <img src=x onerror=window.__p3=1> ' + THINK_CLOSE,
        'Lead. ',
        span('<script>window.__p4=1</script>"quoted"', { s: [
            SRC_('https://evil.example/x', evil, '<b onmouseover=window.__p5=1>bold</b>'),
        ], n: 1 }),
        ' Tail.',
    ];
    const { page, errors, close } = await load(chunks, { delay: 6 });
    ok(await settled(page), 'stream completed');
    const r = await page.evaluate(snapshot);
    const pwn = await page.evaluate(() => [1, 2, 3, 4, 5]
        .filter(n => window['__p' + n]).length);
    ok(pwn === 0, 'nothing executed', 'n=' + pwn);
    ok(r.pillCount === 1, 'one pill under attack', 'n=' + r.pillCount);
    const p = r.pills[0] || {};
    ok((p.rungs || []).every(x => !x.injected), 'no foreign element inside any rung',
        JSON.stringify((p.rungs || []).map(x => x.injected)));
    ok(!/<img src=x/.test(r.html) && !/<iframe/.test(r.html),
        'remote markup never became DOM');
    const bodies = (p.rungs || []).map(x => x.body || '').join(' | ');
    const all = (p.title || '') + ' ' + bodies + ' '
        + (p.rungs || []).map(x => (x.label || '') + ' ' + (x.body || '')).join(' | ');
    ok(/payload/.test(bodies), 'hostile reasoning is shown verbatim, not parsed', bodies.slice(0, 80));
    ok(/<script>window\.__p4=1<\/script>/.test(all),
        'the hostile query is shown verbatim, quotes and all', all.slice(0, 140));
    /* Sources only surface as hosts, so remote markup cannot reach a rung body at
       all -- the assertion is that the snippet text never appears. */
    ok(!/onmouseover/.test(all), 'a remote snippet never reaches the rail', all.slice(0, 140));
    ok(/evil\.example/.test(all), 'the fetched host is still reported', all.slice(0, 140));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 3).join('|'));
    await close();
}

/* ---------- 7. copy contract ---------- */
console.log('\n=== COPY CONTRACT ===');
{
    const SENTINEL = 'PRIVATECHAINMARKER';
    const chunks = [
        THINK_OPEN + SENTINEL + ' more thought ' + THINK_CLOSE,
        'The copied answer. ',
        span('secret internal query', { s: [SRC_('https://copy.example/1', 'Fetched Title', 'snip')], n: 9 }),
        ' End [9].',
    ];
    const { page, errors, close } = await load(chunks, { delay: 6 });
    ok(await settled(page), 'stream completed');
    await page.evaluate(() => {
        window.__clip = null;
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: (t) => { window.__clip = t; return Promise.resolve(); } },
        });
        const b = document.getElementById('btn-copy');
        if (b) b.click();
    });
    await new Promise(r => setTimeout(r, 350));
    const clip = await page.evaluate(() => window.__clip);
    ok(typeof clip === 'string' && clip.length > 0, 'clipboard received a string', String(clip).slice(0, 40));
    ok(/The copied answer/.test(clip || '') && /End/.test(clip || ''),
        'the answer prose is copied', String(clip).slice(0, 60));
    ok(!clip.includes(SENTINEL), 'chain of thought is not copied');
    ok(!/secret internal query/.test(clip || ''), 'the search query is not copied');
    ok(!/Fetched Title/.test(clip || ''), 'fetched titles are not copied');
    ok(!/actions completed in|Thoughts|Researching|Researched/.test(clip || ''),
        'no pill chrome is copied', String(clip).slice(0, 80));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await close();
}

/* ---------- 8. a stream that dies mid-action ---------- */
console.log('\n=== STREAM DIES MID-ACTION ===');
{
    /* Opener with no closer: the widget must still close the rung, must not call a
       search a thought, and must leave a title that describes what happened. */
    const { page, errors, close } = await load(
        ['Answer start. ', RESEARCH_OPEN + 'stuck query\npartial{"s":['], { delay: 8 });
    ok(await settled(page), 'stream reached a terminal');
    const r = await page.evaluate(snapshot);
    ok(r.pillCount === 1, 'the abandoned action still shows as a rung', 'n=' + r.pillCount);
    const p = r.pills[0] || {};
    ok(p.live === false, 'nothing left pulsing', p.cls);
    ok((p.rungs || []).length === 1 && !p.rungs[0].live, 'the rung was closed by the sweep');
    ok(p.title === 'Search interrupted' || /Search interrupted/.test(p.title || ''),
        'an abandoned search is named as one, not as a thought', String(p.title));
    ok(!/sxng-reasoning-live/.test(p.cls || ''), 'the pill lost its live class', p.cls);
    ok(!r.text.includes('[[') && !r.text.includes(']]'), 'no marker furniture printed',
        JSON.stringify(r.text.slice(0, 80)));
    ok(r.text.includes('Answer start.'), 'prose before the stall survives', r.text.slice(0, 60));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await close();
}

/* ---------- 9. one pill PER response, not per page ---------- */
console.log('\n=== ONE PILL PER RESPONSE, FOLLOW-UPS INCLUDED ===');
{
    const { page, errors, close } = await load(
        [THINK_OPEN + ' turn one ' + THINK_CLOSE + ' First answer.'], { delay: 10 });
    ok(await settled(page), 'first stream completed');
    const before = await page.evaluate(snapshot);
    ok(before.pillCount === 1, 'first turn drew one pill', 'n=' + before.pillCount);

    /* Ask a follow-up the way a reader does. The stub answers with the same
       scripted chunks, which is enough: the question is whether the second
       response reuses the first pill or opens its own. */
    await page.evaluate(() => {
        const i = document.getElementById('sxng-action-input');
        const f = document.getElementById('sxng-action-form');
        i.value = 'and what about Mars';
        f.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    });
    /* Wait for the second response's own output rather than for a DOM sign that
       exists from the first turn: two rungs of 'think' kind means a second pill
       was built. */
    const t0 = Date.now();
    let after = null;
    while (Date.now() - t0 < 25000) {
        after = await page.evaluate(snapshot);
        if (after.pillCount >= 2 && after.pills.every(p => p.open === false && !p.live)) break;
        await new Promise(r => setTimeout(r, 60));
    }
    ok(after && after.pillCount === 2, 'the follow-up built its own pill',
        'n=' + (after && after.pillCount));
    ok(after && after.pills.every(p => (p.rungs || []).length >= 1),
        'each response owns its own actions',
        after && JSON.stringify(after.pills.map(p => (p.rungs || []).length)));
    ok(after && after.pills.every(p => /completed in|Thoughts|Researched/.test(p.title || '')),
        'each pill carries a title for its own actions',
        after && JSON.stringify(after.pills.map(p => p.title)));
    ok(errors.length === 0, 'no page errors', errors.slice(0, 3).join('|'));
    await close();
}

/* ---------- 10. reduced motion ---------- */
console.log('\n=== REDUCED MOTION ===');
{
    /* Stall the stream rather than racing it: without the pause the whole answer
       lands in two chunks and the live rung the assertions are about may not exist
       by the time the page is inspected. */
    const { page, errors, close } = await load(
        [THINK_OPEN + ' a long thought that will not be closed ', PAUSE, THINK_OPEN + ' another '],
        { delay: 30, reducedMotion: true });
    /* Wait for a live rung: this is the state whose animations have to be off. */
    await page.waitForFunction(() => !!document.querySelector('.sxng-tl-item-live'),
        { timeout: 8000 }).catch(() => {});
    const seen = await page.evaluate(() => {
        const item = document.querySelector('.sxng-tl-item-live');
        if (!item) return null;
        const node = item.querySelector('.sxng-tl-node');
        const body = document.querySelector('.sxng-tl-body');
        const p = document.querySelector('details.sxng-reasoning');
        const sum = p && p.querySelector('summary');
        const ss = sum ? getComputedStyle(sum, '::before') : null;
        return {
            nodeAnim: node ? getComputedStyle(node).animationName : null,
            bodyAnim: body ? getComputedStyle(body).animationName : null,
            titleAnim: ss ? ss.animationName : null,
            fill: ss ? ss.webkitTextFillColor : null,
            bgImg: ss ? ss.backgroundImage : null,
        };
    });
    ok(!!seen, 'observed a live rung under reduced motion', JSON.stringify(seen));
    if (seen) {
        ok(seen.nodeAnim === 'none', 'node pulse suppressed', String(seen.nodeAnim));
        ok(seen.bodyAnim === 'none', 'rail entry fade suppressed', String(seen.bodyAnim));
        /* The title is a clipped gradient with a transparent fill: killing the
           animation without restoring a colour would leave it INVISIBLE. */
        const m = /^(?:rgb|rgba)\(([\d.,\s]+)\)$/.exec(String(seen.fill));
        const alpha = m ? (m[1].split(',').length > 3 ? parseFloat(m[1].split(',')[3]) : 1) : 0;
        ok(m && alpha > 0.5, 'the title stays readable rather than transparent', String(seen.fill));
        ok(seen.bgImg === 'none', 'the sheen gradient is dropped', String(seen.bgImg));
    }
    ok(await settled(page), 'stream reached a terminal');
    ok(errors.length === 0, 'no page errors', errors.slice(0, 2).join('|'));
    await close();
}

console.log('\n' + pass + ' passed, ' + fail + (fail === 1 ? ' FAILED' : ' failed'));
process.exit(fail ? 1 : 0);
