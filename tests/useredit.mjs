/* Edit-a-sent-message: hover the user's bubble, click the pencil, fix the
   wording, Enter -> the thread rebuilds from that point and re-answers.

   Real Chrome, because every interesting claim here is about computed style or
   about the request body the widget really posts:
     - whether a button whose default state is opacity:0/pointer-events:none is
       actually reachable by a real pointer, and by a real tab;
     - whether Enter submits and Shift+Enter inserts a newline, which is a
       keydown contract jsdom can fake and Chrome cannot;
     - WHICH question the edit re-asks, and how much history travels with it.
       A DOM assertion cannot see that distinction once the answer is drawn --
       the same reason actions.mjs polls the recorded request bodies.

   The stub records every /super-ai-overview/stream body so the "dropped the
   tail" and "sent the edited text" assertions read the wire, not the DOM. */
import http from 'http';
import puppeteer from 'puppeteer';
import { cardHtml } from './parts.mjs';
import { wrap } from './harness.mjs';

let pass = 0, fail = 0;
const ok = (name, cond, detail = '') => {
    if (cond) { pass++; console.log('  PASS ' + name); }
    else { fail++; console.log('  FAIL ' + name + (detail ? ' :: ' + String(detail).slice(0, 500) : '')); }
};

/* Distinct per-generation bodies, so "the answer changed" is observable and so
   the history assertions can name which answer the model was shown. Long enough
   to survive the >50 char done() gate. */
const filler = (tag, n) => Array.from({ length: n }, (_, i) =>
    `${tag} sentence ${i}, which exists to make this answer long enough to be worth collapsing.`).join(' ');
const A1 = filler('ALPHA', 8), A2 = filler('BRAVO', 8), A3 = filler('CHARLIE', 8);

async function waitForReqs(s, want, ms = 30000) {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
        if (s.reqs.length >= want) return true;
        await new Promise(r => setTimeout(r, 50));
    }
    return false;
}

/* Headless Chrome reports `hover: none`, which is the media the plugin uses to
   keep the pencil permanently visible for touch readers (a hover-only control
   does not exist on a phone). That is the right behaviour, and it means the
   hover-gated path is UNOBSERVABLE by default -- every "hidden until hovered"
   assertion would fail, or worse, be quietly rewritten to assert the touch
   path twice.

   --blink-settings=primaryHoverType=2 is what makes Chrome answer
   matchMedia('(hover: hover)') and is the only way to see the reveal rule at
   all. Verified as a real switch, not assumed: without the flag
   matchMedia('(hover: none)') is true and the button computes to opacity 0.55;
   with it, false and 0/none. Both environments are asserted below, because
   both are shipped behaviour. */
const HOVER_CAPABLE = ['--blink-settings=primaryHoverType=2,availableHoverTypes=2'];

/* One browser, one page, a live thread the caller drives. */
async function scenario({ theme = 'light', collapsed = false, hoverCapable = true } = {}) {
    const card = cardHtml({ context: 'ctx', collapsed });
    const reqs = [];
    const auxReqs = [];
    const answers = [A1, A2, A3, A1, A2, A3];
    const html = wrap(card, theme);
    const srv = http.createServer((req, res) => {
        const u = new URL(req.url, 'http://x');
        if (u.pathname === '/super-ai-overview/cached-answer') {
            /* A MISS is the documented cold path; the widget must fall through to
               a live generation rather than treat it as a failure. */
            res.writeHead(404, { 'Content-Type': 'text/plain' }); res.end('not found'); return;
        }
        if (u.pathname === '/super-ai-overview/stream') {
            let body = '';
            req.on('data', c => { body += c; });
            req.on('end', () => {
                let j = {};
                try { j = JSON.parse(body); } catch (e) {}
                reqs.push(j);
                let text = answers[Math.min(reqs.length - 1, answers.length - 1)];
                res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
                const tick = () => {
                    if (!text.length) { res.end(); return; }
                    res.write(text.slice(0, 60));
                    text = text.slice(60);
                    if (text.length) setTimeout(tick, 0);
                    else res.end();
                };
                setTimeout(tick, 0);
            });
            return;
        }
        if (u.pathname === '/super-ai-overview/auxiliary-search') {
            let body = '';
            req.on('data', c => { body += c; });
            req.on('end', () => {
                let j = {};
                try { j = JSON.parse(body); } catch (e) {}
                auxReqs.push(j);
                res.writeHead(200, { 'Content-Type': 'application/json' });
                res.end('{}');
            });
            return;
        }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(html);
    });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({
        args: ['--no-sandbox', '--disable-dev-shm-usage', ...(hoverCapable ? HOVER_CAPABLE : [])],
    });
    const page = await browser.newPage();
    const errors = [];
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

    const until = async (fn, ms = 25000) => {
        const t0 = Date.now();
        while (Date.now() - t0 < ms) {
            if (await page.evaluate(fn).catch(() => false)) return true;
            await new Promise(r => setTimeout(r, 50));
        }
        return false;
    };
    /* Idle = the action row is back and something has been drawn. */
    const done = () => until(() => {
        const f = document.getElementById('sxng-footer');
        const d = document.getElementById('sxng-stream-data');
        return !!f && f.style.display === 'flex' && !!d && d.textContent.trim().length > 50
            && !d.classList.contains('sxng-busy');
    });
    /* Send a follow-up the way the reader does: type into the composer, submit. */
    const followUp = async (text) => {
        await park(page);
        await page.type('#sxng-action-input', text, { delay: 0 });
        await page.evaluate(() => {
            document.getElementById('sxng-action-form')
                .dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
        });
    };
    return { page, reqs, auxReqs, errors, noise, done, until, followUp,
             close: async () => { await browser.close(); srv.close(); } };
}

/* Park the pointer far from the thread. page.hover() dispatches no pointerover
   when the cursor has not travelled, so a second hover on the same element can
   silently open nothing -- which reads as a broken feature and is only a broken
   harness. Every hover phase here starts from a known position. */
const park = async (page) => { await page.mouse.move(5, 5); await new Promise(r => setTimeout(r, 60)); };

const state = (page) => page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll('.sxng-user-msg-row'));
    const data = document.getElementById('sxng-stream-data');
    return {
        /* Which media the browser reports. Asserted by the suites that depend
           on it, so an environment change that silently flips hover into touch
           fails as "wrong environment" rather than as a mystery. */
        hoverNone: matchMedia('(hover: none)').matches,
        rows: rows.map(r => {
            const bubble = r.querySelector('.sxng-user-msg');
            const btn = r.querySelector('.sxng-user-msg-edit');
            const cs = btn ? getComputedStyle(btn) : null;
            return {
                turn: r.dataset.sxngTurn,
                text: bubble ? bubble.textContent : null,
                editing: r.classList.contains('sxng-editing'),
                hasTextarea: !!r.querySelector('.sxng-user-msg-edit-area'),
                pencilOpacity: cs ? parseFloat(cs.opacity) : null,
                pencilPE: cs ? cs.pointerEvents : null,
                pencilDisplay: cs ? cs.display : null,
                /* Geometry, not just presence. "The pencil is on the LEFT of the
                   bubble" is the shipped design, and it is produced by DOM order
                   inside a justify-content: flex-end row -- a fact a future edit
                   can undo while leaving every other assertion green. */
                pencilLeftOfBubble: (() => {
                    if (!btn || !bubble) return null;
                    const a = btn.getBoundingClientRect(), b = bubble.getBoundingClientRect();
                    /* A display:none button (mid-stream) has a zero rect, which would
                       satisfy `right <= left` for free -- report "unmeasurable" rather
                       than a vacuous pass. */
                    if (a.width === 0 || a.height === 0) return null;
                    /* Left of, AND not overlapping: a pencil parked at the bubble's
                       centre is also "x < bubble.x" once it is wide enough. */
                    return a.right <= b.left + 1;
                })(),
                /* The pencil must NOT carry .sxng-btn: that class carries the action
                   row's 18px icon, its background tint and its 1px lift, and this
                   control is specified to have none of them. */
                pencilIsPlain: (() => {
                    if (!btn) return null;
                    return !btn.classList.contains('sxng-btn')
                        && btn.classList.contains('sxng-user-msg-edit');
                })(),
                /* Centred on the bubble's box, not parked at its top edge. The
                   complaint this answers is "extra spacing on top compared to the
                   bottom", so measure both gaps rather than trusting align-items.
                   Reported as a pair so a failure says which side is off. */
                centring: (() => {
                    if (!btn || !bubble) return null;
                    const a = btn.getBoundingClientRect(), b = bubble.getBoundingClientRect();
                    if (a.width === 0 || a.height === 0) return null;
                    return { above: Math.round(a.top - b.top), below: Math.round(b.bottom - a.bottom) };
                })(),
                /* The icon's own box, for the "larger than the action row" check. */
                iconSize: (() => {
                    if (!btn) return null;
                    const s = btn.querySelector('svg');
                    if (!s) return null;
                    const c = getComputedStyle(s);
                    return c.width + ' ' + c.height;
                })(),
            };
        }),
        busy: data ? data.classList.contains('sxng-busy') : null,
        dataText: data ? data.textContent : '',
        bubbles: document.querySelectorAll('.sxng-user-msg').length,
        blocks: document.querySelectorAll('#sxng-stream-data > .sxng-md-blk').length,
    };
});

/* ---------------------------------------------- 1. the pencil is hover-gated */
console.log('\n=== 1. PENCIL IS HIDDEN UNTIL HOVERED, THEN REACHABLE ===');
{
    const s = await scenario();
    ok('initial answer streamed', await s.done());
    await s.followUp('what about the population');
    ok('follow-up streamed', await waitForReqs(s, 2) && await s.done());

    let st = await state(s.page);
    ok('one user bubble exists to edit', st.rows.length === 1, JSON.stringify(st.rows));
    ok('the pencil sits to the LEFT of the question',
       st.rows[0].pencilLeftOfBubble === true, JSON.stringify(st.rows[0]));
    ok('hidden before any hover', st.rows[0].pencilOpacity === 0 && st.rows[0].pencilPE === 'none',
       JSON.stringify(st.rows[0]));

    /* Travel the pointer in from outside, the way a cursor actually arrives. */
    const box = await s.page.evaluate(() => {
        const r = document.querySelector('.sxng-user-msg-row').getBoundingClientRect();
        return { x: r.x, y: r.y, w: r.width, h: r.height };
    });
    await park(s.page);
    for (let x = Math.max(6, box.x - 120); x <= box.x + box.w - 6; x += 12) {
        await s.page.mouse.move(x, box.y + box.h / 2);
    }
    await new Promise(r => setTimeout(r, 300));
    st = await state(s.page);
    ok('revealed by hovering the row', st.rows[0].pencilOpacity === 1 && st.rows[0].pencilPE === 'auto',
       JSON.stringify(st.rows[0]));

    /* The failure this design is built to avoid: the pencil is the bubble's
       SIBLING, so a pointer on the button has already left the bubble's box. If
       the reveal keyed off the bubble, the control would vanish under the
       cursor exactly when the reader needs it. */
    /* Hit-testing, not matches(':hover'): the question is whether a real
       pointer can reach the control. Note getAttribute('class') rather than
       .className -- on an SVG element className is an SVGAnimatedString, which
       stringifies to [object Object] and would make this assertion unsatisfiable. */
    const onBtn = await s.page.evaluate(() => {
        const b = document.querySelector('.sxng-user-msg-edit').getBoundingClientRect();
        const el = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
        if (!el) return null;
        /* Hit-testing the centre returns the <path> of the pencil icon, which
           sits ON TOP of the button -- so identity is the wrong question and
           ancestry is the right one. pointer-events:none on a hidden button
           would put the ROW here instead, which is the failure being ruled out. */
        return el.closest('.sxng-user-msg-edit') ? 'button' : (el.getAttribute('class') || el.tagName);
    });
    ok('the pointer can actually land on the pencil',
       onBtn === 'button', String(onBtn));
    st = await state(s.page);
    ok('still revealed with the pointer ON the button (sibling, not child)',
       st.rows[0].pencilOpacity === 1 && st.rows[0].pencilPE === 'auto', JSON.stringify(st.rows[0]));

    await park(s.page);
    await new Promise(r => setTimeout(r, 300));
    st = await state(s.page);
    ok('hidden again once the pointer leaves', st.rows[0].pencilOpacity === 0, JSON.stringify(st.rows[0]));

    /* Keyboard users never hover. */
    await s.page.evaluate(() => document.querySelector('.sxng-user-msg-edit').focus());
    await new Promise(r => setTimeout(r, 250));
    st = await state(s.page);
    ok('focusable and revealed by the keyboard (not display:none)',
       st.rows[0].pencilDisplay !== 'none' && st.rows[0].pencilOpacity === 1, JSON.stringify(st.rows[0]));

    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------- 1b. the pencil's OWN styling: colour-only hover, big icon, centred */
console.log('\n=== 1b. PENCIL STYLING: COLOUR-ONLY HOVER, LARGER ICON, VERTICALLY CENTRED ===');
{
    /* The three things the design specifies, each measured rather than read off
       the stylesheet:
         - hover changes the COLOUR and nothing else (no background tint, no lift);
         - the icon is larger than the action row's, permanently, not on hover;
         - the button is centred on the bubble's box, so the space above it equals
           the space below -- the original complaint was extra margin on top.
       The colour is checked against btn-regen's hovered colour because that one
       value IS still meant to match; everything else is checked against the
       pencil's own rest state, since the two are deliberately different controls. */
    const snap = (page, sel) => page.evaluate((s) => {
        const b = document.querySelector(s);
        if (!b) return null;
        const cs = getComputedStyle(b);
        return { color: cs.color, backgroundColor: cs.backgroundColor, transform: cs.transform,
                 width: cs.width, height: cs.height };
    }, sel);

    /* A pointer that TRAVELS: teleporting onto an element has left :hover
       unmatched on this page before. And it must land ON the button -- hovering
       the ROW is what reveals the control, so stopping short leaves the reveal
       assertion green while the button's own :hover never applies. */
    const hoverOver = async (page, sel) => {
        const c = await page.evaluate((s) => {
            const r = document.querySelector(s).getBoundingClientRect();
            return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
        }, sel);
        await page.mouse.move(4, 4);
        await new Promise(r => setTimeout(r, 80));
        for (let x = 4; x <= c.x; x += 12) await page.mouse.move(x, c.y);
        await page.mouse.move(c.x, c.y);
        /* Past the 0.15s transition, or the comparison measures a mid-animation
           value that can read as "unchanged". */
        await new Promise(r => setTimeout(r, 450));
    };

    const s = await scenario();
    await s.done();
    await s.followUp('what about the population');
    await waitForReqs(s, 2); await s.done();
    await park(s.page);

    const st0 = await state(s.page);
    ok('the pencil is its own control, not an action-row button',
       st0.rows[0].pencilIsPlain === true, JSON.stringify(st0.rows[0]));

    /* Larger than the action row, and larger at rest than .sxng-btn's 18px --
       asserted as a strict inequality so retuning the action row cannot drag
       this one down unnoticed. */
    const regenIcon = await s.page.evaluate(() => {
        const sv = document.querySelector('#btn-regen svg');
        return sv ? getComputedStyle(sv).width : null;
    });
    ok('the pencil icon is larger than the action row icon, permanently',
       st0.rows[0].iconSize === '22px 22px' && parseFloat(regenIcon) < 22,
       `pencil=${st0.rows[0].iconSize} regen=${regenIcon}`);

    /* Centred: equal gaps above and below, measured against the bubble's border
       box. Tolerance 1px for sub-pixel rounding at devicePixelRatio. */
    const ctr = st0.rows[0].centring;
    ok('the pencil is vertically centred on the bubble (one-line message)',
       ctr !== null && Math.abs(ctr.above - ctr.below) <= 1,
       JSON.stringify(ctr));

    /* The hovered state, measured against the pencil's own rest state. */
    const rest = await snap(s.page, '.sxng-user-msg-edit');
    await hoverOver(s.page, '.sxng-user-msg-edit');
    /* Snapshot the reveal in the SAME breath as the hover styles. Reading it
       later would read it after the pointer has travelled to #btn-regen below,
       at which point the row is no longer :hover, opacity is back to 0, and this
       assertion fails for a reason that has nothing to do with what it checks. */
    const whileHovered = await s.page.evaluate(() => {
        const b = document.querySelector('.sxng-user-msg-edit');
        return { op: parseFloat(getComputedStyle(b).opacity),
                 pe: getComputedStyle(b).pointerEvents };
    });
    const hov = await snap(s.page, '.sxng-user-msg-edit');

    /* Insurance for the two "unchanged" checks below: they pass just as happily
       when the pointer never reached the button, because then both snapshots are
       simply the rest state. Requiring the reveal here is what makes an unchanged
       background mean an ABSENT background rule rather than a missed hover. */
    ok('the pointer really was on the button while it was measured',
       whileHovered.op === 1 && whileHovered.pe === 'auto', JSON.stringify(whileHovered));

    ok('hover changes the colour',
       hov.color !== rest.color, `${rest.color} -> ${hov.color}`);
    /* The two deletions the request asked for. Hovering the ROW is not enough to
       test these -- the reveal is row:hover while these are button :hover, so a
       pointer that stops short leaves them green by accident. See hoverOver. */
    ok('hover adds NO background tint',
       hov.backgroundColor === rest.backgroundColor,
       `${rest.backgroundColor} -> ${hov.backgroundColor}`);
    ok('hover adds NO lift or transform',
       hov.transform === rest.transform, `${rest.transform} -> ${hov.transform}`);

    /* The same link colour btn-regen takes on hover. Compared against the real
       button rather than a literal so a theme change moves both together -- and
       this is the ONE property still meant to agree with the action row. */
    await hoverOver(s.page, '#btn-regen');
    const regenHover = await snap(s.page, '#btn-regen');
    ok('and to the same ink btn-regen takes on hover',
       hov.color === regenHover.color, `${hov.color} vs ${regenHover.color}`);

    /* Centring again with a message that WRAPS. This is why the row centres
       rather than pinning the button to the first line with a tuned margin: the
       gap must stay symmetric as the bubble grows to two or three lines. */
    await s.followUp('this is a much longer follow-up question designed to wrap across '
        + 'several lines of the bubble so the vertical centring of the pencil can be '
        + 'checked against a tall box rather than a single line of text and padding');
    await waitForReqs(s, 3); await s.done();
    await park(s.page);
    const st1 = await state(s.page);
    const tall = st1.rows[st1.rows.length - 1];
    ok('the wrapped message really is multi-line (otherwise this case proves nothing)',
       tall.centring !== null && tall.centring.above + tall.centring.below > 20,
       JSON.stringify(tall.centring));
    ok('the pencil stays centred on the taller bubble',
       tall.centring !== null && Math.abs(tall.centring.above - tall.centring.below) <= 1,
       JSON.stringify(tall.centring));
    ok('and still to the LEFT of it', tall.pencilLeftOfBubble === true, JSON.stringify(tall));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------------------------------ 2. the editor opens correctly */
console.log('\n=== 2. CLICKING THE PENCIL OPENS AN EDITOR IN THE BUBBLE ===');
{
    const s = await scenario();
    await s.done();
    await s.followUp('what about the population');
    await waitForReqs(s, 2); await s.done();
    const n0 = s.reqs.length;

    await park(s.page);
    await s.page.hover('.sxng-user-msg-row');
    await new Promise(r => setTimeout(r, 250));
    await s.page.click('.sxng-user-msg-edit');
    await new Promise(r => setTimeout(r, 250));

    let st = await state(s.page);
    ok('the row carries the editing state', st.rows.length === 1 && st.rows[0].editing === true,
       JSON.stringify(st.rows[0]));
    ok('a textarea holds the draft', st.rows[0].hasTextarea === true, JSON.stringify(st.rows[0]));
    const draft = await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        const cs = ta ? getComputedStyle(ta) : null;
        const hint = getComputedStyle(document.querySelector('.sxng-user-msg'), '::after').content;
        return {
            value: ta ? ta.value : null, tag: ta ? ta.tagName : null,
            /* A <textarea> does not inherit font: without the rules this feature
               would render the draft in UA serif and jump the bubble's height. */
            family: cs ? cs.fontFamily : null, size: cs ? cs.fontSize : null,
            resize: cs ? cs.resize : null, ws: cs ? cs.whiteSpace : null,
            hint: /Enter/.test(hint),
            /* The pencil is the bubble's SIBLING. A state class on the bubble
               could not reach it, so this is the assertion that catches a
               selector regression: if it ever reads visible, the pencil sits on
               top of the box the reader is typing in. */
            pencilHidden: getComputedStyle(document.querySelector('.sxng-user-msg-edit')).display === 'none',
        };
    });
    ok('the draft starts as the message as sent', draft.value === 'what about the population', JSON.stringify(draft.value));
    ok('it is a real textarea', draft.tag === 'TEXTAREA', draft.tag);
    ok('the draft matches the bubble font (a textarea does not inherit font)',
       /-apple-system|BlinkMacSystemFont|sans-serif/.test(draft.family || '') && parseFloat(draft.size) >= 12,
       JSON.stringify(draft));
    ok('no UA resize handle fighting the script sizing', draft.resize === 'none', draft.resize);
    ok('newlines survive the draft', /pre-wrap/.test(draft.ws || ''), draft.ws);
    ok('the hint is generated content, not pasteable markup', draft.hint === true, draft.hint);
    ok('the pencil hides itself once the editor is open', draft.pencilHidden === true, JSON.stringify(draft.pencilHidden));

    /* Escape cancels: nothing is re-asked and the bubble shows what the model
       actually answered. */
    await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        ta.value = 'THIS TEXT MUST NOT SURVIVE A CANCEL';
        ta.focus();
    });
    await s.page.keyboard.press('Escape');
    await new Promise(r => setTimeout(r, 200));
    st = await state(s.page);
    ok('Escape closes the editor', st.rows[0].editing === false && st.rows[0].hasTextarea === false,
       JSON.stringify(st.rows[0]));
    ok('Escape discards the draft rather than showing it',
       st.rows[0].text === 'what about the population', JSON.stringify(st.rows[0].text));
    ok('Escape asked the server for nothing', s.reqs.length === n0, JSON.stringify(s.reqs.length));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------------------------------ 3. Enter submits, Shift+Enter does not */
console.log('\n=== 3. ENTER SUBMITS, SHIFT+ENTER INSERTS A NEWLINE ===');
{
    const s = await scenario();
    await s.done();
    await s.followUp('what about the population');
    await waitForReqs(s, 2); await s.done();
    const n0 = s.reqs.length;

    await park(s.page);
    await s.page.hover('.sxng-user-msg-row');
    await new Promise(r => setTimeout(r, 250));
    await s.page.click('.sxng-user-msg-edit');
    await new Promise(r => setTimeout(r, 250));

    /* Shift+Enter must land a newline in the draft, not fire a generation. */
    await s.page.evaluate(() => document.querySelector('.sxng-user-msg-edit-area').focus());
    await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        ta.value = '';
    });
    await s.page.type('.sxng-user-msg-edit-area', 'line one', { delay: 0 });
    await s.page.keyboard.down('Shift');
    await s.page.keyboard.press('Enter');
    await s.page.keyboard.up('Shift');
    await s.page.type('.sxng-user-msg-edit-area', 'line two', { delay: 0 });
    await new Promise(r => setTimeout(r, 200));
    const afterShift = await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        return { value: ta ? ta.value : null, open: !!ta, h: ta ? Math.round(ta.getBoundingClientRect().height) : 0 };
    });
    ok('Shift+Enter inserted a newline into the draft',
       afterShift.value === 'line one\nline two', JSON.stringify(afterShift.value));
    ok('Shift+Enter did NOT submit', afterShift.open === true && s.reqs.length === n0,
       JSON.stringify({ open: afterShift.open, reqs: s.reqs.length }));
    /* The box is sized by the script; two lines must be taller than one, or the
       second line is simply hidden below a fixed height. Measured on a
       throwaway one-line value and then RESTORED -- leaving it overwritten would
       make the Enter below submit 'line one' and the wire assertions would be
       testing the harness's own last write. */
    const oneLine = await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        const keep = ta.value;
        ta.value = 'line one';
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        const h = Math.round(ta.getBoundingClientRect().height);
        ta.value = keep;
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        return h;
    });
    ok('the draft grows with its content', afterShift.h > oneLine, JSON.stringify({ two: afterShift.h, one: oneLine }));
    const beforeSubmit = await s.page.evaluate(() => document.querySelector('.sxng-user-msg-edit-area').value);
    ok('the two-line draft is still there to submit',
       beforeSubmit === 'line one\nline two', JSON.stringify(beforeSubmit));

    await s.page.keyboard.press('Enter');
    ok('Enter submitted a new generation', await waitForReqs(s, n0 + 1), JSON.stringify(s.reqs.map(r => r.q)));
    const req = s.reqs[n0];
    ok('the re-ask carried the edited text',
       !!req && req.q === 'line one\nline two', JSON.stringify(req && req.q));
    await s.done();
    const st = await state(s.page);
    ok('the editor closed on submit', st.rows[0].editing === false && st.rows[0].hasTextarea === false,
       JSON.stringify(st.rows[0]));
    ok('the bubble now shows the edited wording', st.rows[0].text === 'line one\nline two',
       JSON.stringify(st.rows[0].text));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------------------------------ 4. mid-thread edit drops the tail */
console.log('\n=== 4. EDITING MID-THREAD DROPS THE TAIL AND RE-ANSWERS ===');
{
    const s = await scenario();
    await s.done();
    await s.followUp('question one');
    await waitForReqs(s, 2); await s.done();
    await s.followUp('question two');
    await waitForReqs(s, 3); await s.done();

    let st = await state(s.page);
    ok('two follow-up bubbles before the edit', st.rows.length === 2, JSON.stringify(st.rows.map(r => r.text)));
    /* The stamp is what maps a bubble back to a turn. Turns are
       [q0, a0, q1, a1, q2, a2]: the opening question is turn 0 and is never
       rendered as a bubble, so the two visible rows are user turns 2 and 4 --
       NOT 1 and 3, which is what a naive "Nth bubble = Nth user turn" or a
       "count only user turns from zero" mapping would produce. */
    ok('rows are stamped with their turn index',
       st.rows[0].turn === '2' && st.rows[1].turn === '4', JSON.stringify(st.rows.map(r => r.turn)));
    ok('all three answers are drawn',
       st.dataText.includes('ALPHA') && st.dataText.includes('BRAVO') && st.dataText.includes('CHARLIE'),
       JSON.stringify(st.dataText.slice(0, 90)));

    const n0 = s.reqs.length;
    /* Edit the FIRST of the two follow-ups. Getting this wrong -- editing turn
       index 2 while re-asking turn 4's text -- is the exact bug a mis-mapped
       bubble produces, and the DOM cannot tell you afterwards. */
    await park(s.page);
    /* Not `.sxng-user-msg-row:nth-of-type(1)`: nth-of-type counts by ELEMENT
       type, and the clear-divs are div siblings too, so the first row is never
       the first div and the selector matches nothing. */
    await s.page.evaluate(() => {
        const r = document.querySelectorAll('.sxng-user-msg-row')[0];
        r.querySelector('.sxng-user-msg-edit').click();
    });
    await new Promise(r => setTimeout(r, 250));
    const clicked = await s.page.evaluate(() => document.querySelectorAll('.sxng-user-msg-row')[0].dataset.sxngTurn);
    await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        ta.value = 'question one EDITED';
        ta.focus();
    });
    await s.page.keyboard.press('Enter');
    ok('the edit issued a generation', await waitForReqs(s, n0 + 1), JSON.stringify(s.reqs.map(r => r.q)));

    const req = s.reqs[n0];
    ok('it re-asked THE EDITED FIRST question, not the second one',
       !!req && req.q === 'question one EDITED', JSON.stringify({ clickedTurn: clicked, q: req && req.q }));
    /* History must stop where the edit happened: the model is shown the answer
       the edited question follows, and never the dropped turns. */
    ok('history carries the earlier answer',
       !!req && typeof req.prev_answer === 'string' && req.prev_answer.includes('ALPHA'),
       JSON.stringify(req && String(req.prev_answer).slice(0, 60)));
    ok('history carries NEITHER dropped answer',
       !!req && !/BRAVO/.test(req.prev_answer) && !/CHARLIE/.test(req.prev_answer),
       JSON.stringify(req && String(req.prev_answer).replace(/\s+/g, ' ').slice(-90)));
    ok('the edit went through the follow-up shape (an auxiliary search ran)',
       s.auxReqs.some(a => /question one EDITED/.test(a.query || '')),
       JSON.stringify(s.auxReqs.map(a => a.query)));

    await s.done();
    st = await state(s.page);
    ok('the dropped follow-up bubble is gone', st.rows.length === 1, JSON.stringify(st.rows.map(r => r.text)));
    ok('the surviving bubble shows the edited text',
       st.rows[0].text === 'question one EDITED', JSON.stringify(st.rows[0].text));
    ok('the dropped question is gone from the page',
       !/question two/.test(st.dataText), JSON.stringify(st.dataText.replace(/\s+/g, ' ').slice(0, 120)));
    ok('the stale second answer is gone',
       !/BRAVO/.test(st.dataText) && !/CHARLIE/.test(st.dataText), JSON.stringify(st.dataText.slice(0, 120)));
    ok('a fresh answer was drawn', st.dataText.includes('ALPHA'), JSON.stringify(st.dataText.slice(0, 80)));
    /* Re-rendering answers by hand is how a rebuilt thread starts laying out
       differently from a streamed one. Same wrapper, per block. */
    ok('answers still render as .sxng-md-blk blocks', st.blocks >= 2, JSON.stringify(st.blocks));
    /* Geometry again, on the REBUILT row specifically: renderThread creates the
       bubble through the same builder, but a rebuild is where an old hand-written
       version would creep back and put the control on the wrong side. Measured
       after done() so the row is not mid-stream and display:none, which would
       report null rather than passing on a zero-size rect. */
    ok('the rebuilt row keeps the pencil to the LEFT of the question',
       st.rows[0].pencilLeftOfBubble === true, JSON.stringify(st.rows[0]));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------------------------------ 5. guards: empty, busy, one-at-a-time */
console.log('\n=== 5. GUARDS ===');
{
    const s = await scenario();
    await s.done();
    await s.followUp('what about the population');
    await waitForReqs(s, 2); await s.done();
    const n0 = s.reqs.length;

    /* An empty edit is not an edit: submitting it would post an empty q. */
    await park(s.page);
    await s.page.hover('.sxng-user-msg-row');
    await new Promise(r => setTimeout(r, 250));
    await s.page.click('.sxng-user-msg-edit');
    await new Promise(r => setTimeout(r, 250));
    await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        ta.value = '   ';
        ta.focus();
    });
    await s.page.keyboard.press('Enter');
    await new Promise(r => setTimeout(r, 300));
    let st = await state(s.page);
    ok('a blank edit does not submit', s.reqs.length === n0, JSON.stringify(s.reqs.length));
    ok('a blank edit keeps the editor open so the draft is not lost',
       st.rows[0].editing === true && st.rows[0].hasTextarea === true, JSON.stringify(st.rows[0]));
    await s.page.evaluate(() => document.querySelector('.sxng-user-msg-edit-area').blur());
    await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        if (ta) ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    await new Promise(r => setTimeout(r, 200));

    /* Mid-stream the pencil is a dead control, so it should not offer itself at
       all. Driven through the widget's own busy marker, which startStream sets
       and its finally block clears -- asserting the CSS contract rather than a
       fixture the widget never produces. */
    const slow = await scenario();
    ok('a second thread streamed', await slow.done());
    /* The opening question is never rendered as a bubble, so without a follow-up
       there is no pencil to measure and this would pass on nothing. */
    await slow.followUp('give me a bubble');
    ok('the second thread has a bubble', await waitForReqs(slow, 2) && await slow.done()
       && (await state(slow.page)).rows.length === 1);
    const during = await slow.page.evaluate(() => {
        const b = document.querySelector('.sxng-user-msg-edit');
        if (!b) return {err: 'no pencil yet'};
        const idle = getComputedStyle(b).display;
        document.getElementById('sxng-stream-data').classList.add('sxng-busy');
        const busy = getComputedStyle(b).display;
        document.getElementById('sxng-stream-data').classList.remove('sxng-busy');
        return {idle, busy, after: getComputedStyle(b).display};
    });
    ok('the pencil hides itself while an answer is streaming',
       during.busy === 'none' && during.idle !== 'none' && during.after !== 'none',
       JSON.stringify(during));
    await slow.close();

    /* Only one editor at a time. */
    await s.followUp('second question');
    await waitForReqs(s, 3); await s.done();
    st = await state(s.page);
    ok('two bubbles now', st.rows.length === 2, JSON.stringify(st.rows.map(r => r.text)));
    await park(s.page);
    await s.page.evaluate(() => document.querySelectorAll('.sxng-user-msg-edit')[0].click());
    await new Promise(r => setTimeout(r, 150));
    await s.page.evaluate(() => document.querySelectorAll('.sxng-user-msg-edit')[1].click());
    await new Promise(r => setTimeout(r, 200));
    const openCount = await s.page.evaluate(() => document.querySelectorAll('.sxng-user-msg-edit-area').length);
    ok('opening a second editor closes the first', openCount === 1, JSON.stringify(openCount));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------------------------------ 6. a real click, end to end */
console.log('\n=== 6. A REAL POINTER CLICK REACHES THE EDITOR (no synthetic .click()) ===');
{
    const s = await scenario();
    await s.done();
    await s.followUp('what about the population');
    await waitForReqs(s, 2); await s.done();
    const n0 = s.reqs.length;

    await park(s.page);
    await s.page.hover('.sxng-user-msg-row');
    await new Promise(r => setTimeout(r, 300));
    const b = await s.page.evaluate(() => {
        const r = document.querySelector('.sxng-user-msg-edit').getBoundingClientRect();
        return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    });
    /* A genuine mouse click on the revealed button -- pointer-events:none would
       make this hit the row instead and open nothing. */
    await s.page.mouse.click(b.x, b.y);
    await new Promise(r => setTimeout(r, 250));
    let st = await state(s.page);
    ok('a real click opened the editor', st.rows[0].editing === true && st.rows[0].hasTextarea === true,
       JSON.stringify(st.rows[0]));
    await s.page.evaluate(() => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        ta.value = 'what about the AREA';
        ta.focus();
    });
    await s.page.keyboard.press('Enter');
    ok('Enter re-asked the edited question',
       await waitForReqs(s, n0 + 1) && s.reqs[n0].q === 'what about the AREA',
       JSON.stringify(s.reqs.map(r => r.q)));
    /* The click must not be swallowed as citation-badge activity. */
    const menuOpen = await s.page.evaluate(() => {
        const m = document.querySelector('.sxng-cite-menu');
        return !!m && getComputedStyle(m).display !== 'none';
    });
    ok('clicking the pencil did not open a citation menu', menuOpen === false, String(menuOpen));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------------------------------ 6b. markup in a draft */
console.log('\n=== 6b. A DRAFT CARRYING MARKUP STAYS TEXT ===');
{
    /* The draft's whole life is textarea.value -> conversation.turns ->
       textContent -> the request body, and the only innerHTML in this feature is
       a static SVG literal plus `data.innerHTML = ''`. That is the right shape;
       this asserts it rather than trusting it, because one day the bubble will
       want its markdown re-rendered and whoever writes it will reach for
       innerHTML without thinking. */
    const s = await scenario();
    await s.done();
    await s.followUp('what about the population');
    await waitForReqs(s, 2); await s.done();
    const n0 = s.reqs.length;

    const PAYLOAD = 'x <img src=nope onerror="window.__pwned=1"> <b>bold</b> "q" \'a\' <script>window.__pwned2=1</script>';
    await park(s.page);
    await s.page.hover('.sxng-user-msg-row');
    await new Promise(r => setTimeout(r, 250));
    await s.page.click('.sxng-user-msg-edit');
    await new Promise(r => setTimeout(r, 250));
    await s.page.evaluate((p) => {
        const ta = document.querySelector('.sxng-user-msg-edit-area');
        ta.value = p;
        ta.focus();
    }, PAYLOAD);
    await s.page.keyboard.press('Enter');
    ok('markup draft submitted', await waitForReqs(s, n0 + 1), JSON.stringify(s.reqs.length));
    await s.done();

    const after = await s.page.evaluate((p) => ({
        pwned: window.__pwned === undefined && window.__pwned2 === undefined,
        imgs: document.querySelectorAll('#sxng-stream-data img').length,
        bolds: document.querySelectorAll('#sxng-stream-data b').length,
        /* The bubble must show the payload literally, quotes intact. */
        shown: (document.querySelector('.sxng-user-msg-row .sxng-user-msg') || {}).textContent,
    }), PAYLOAD);
    ok('nothing in the draft executed', after.pwned === true, JSON.stringify(after));
    ok('no element was created from the draft', after.imgs === 0 && after.bolds === 0,
       JSON.stringify({imgs: after.imgs, bolds: after.bolds}));
    ok('the bubble shows the draft as literal text', after.shown === PAYLOAD,
       JSON.stringify(String(after.shown).slice(0, 80)));
    /* And the server was asked the same string, character for character. */
    ok('the request body carried the payload verbatim',
       s.reqs[n0] && s.reqs[n0].q === PAYLOAD, JSON.stringify(String(s.reqs[n0] && s.reqs[n0].q).slice(0, 80)));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* -------------------------------------------- 6c. repeating the opening question */
console.log('\n=== 6c. A VERBATIM REPEAT OF THE OPENING QUESTION KEEPS ITS BUBBLE ===');
{
    /* The opening question is the card's heading, so it gets no bubble -- but
       that is a rule about POSITION (turn 0), and writing it as a content
       comparison against conversation.originalQuery breaks on the reader who
       repeats themselves. Reproduced before the fix: follow up with the opening
       question verbatim, press the pencil and re-send it unchanged (an
       explicitly supported "regenerate this turn"), and the bubble disappeared
       while its answer stayed -- an answer with no question above it. */
    const s = await scenario();
    await s.done();
    /* Recover the opening question from the wire -- the first stream request
       carries q_init as its q -- rather than retyping the fixture's default. A
       suite that spells it out tests its own memory, and the whole point here is
       matching the opening question exactly. */
    const initialQ = s.reqs[0] && s.reqs[0].q;
    ok('the opening question is recoverable from the first request',
       typeof initialQ === 'string' && initialQ.length > 0, JSON.stringify(initialQ));

    await s.followUp(initialQ);
    await waitForReqs(s, 2); await s.done();
    let st = await state(s.page);
    ok('the verbatim repeat got its own bubble',
       st.rows.length === 1 && st.rows[0].text === initialQ, JSON.stringify(st.rows));

    /* Re-send it UNCHANGED -- a regenerate of that turn, which the design allows. */
    await park(s.page);
    await s.page.evaluate(() => document.querySelectorAll('.sxng-user-msg-edit')[0].click());
    await new Promise(r => setTimeout(r, 250));
    await s.page.evaluate(() => document.querySelector('.sxng-user-msg-edit-area').focus());
    const n0 = s.reqs.length;
    await s.page.keyboard.press('Enter');
    ok('the same-text resend went out', await waitForReqs(s, n0 + 1), JSON.stringify(s.reqs.map(r => r.q)));
    ok('it re-asked the same text', s.reqs[n0] && s.reqs[n0].q === initialQ,
       JSON.stringify(s.reqs[n0] && s.reqs[n0].q));
    await s.done();
    st = await state(s.page);
    ok('the question is STILL shown above its fresh answer',
       st.rows.length === 1 && st.rows[0].text === initialQ, JSON.stringify(st.rows));
    /* Both bodies, not just the kept one: ALPHA is the re-rendered first answer
       and CHARLIE is the third generation. Checking ALPHA alone would also pass
       on a thread whose new answer never arrived -- done()'s length gate is
       satisfied by the re-rendered one. */
    ok('the kept answer and the fresh answer are both drawn beneath it',
       st.dataText.includes('ALPHA') && st.dataText.includes('CHARLIE'),
       JSON.stringify(st.dataText.slice(0, 80)));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

/* ------------------------------------------------ 7. the touch fallback */
console.log('\n=== 7. ON A TOUCH DEVICE THE PENCIL IS SIMPLY THERE ===');
{
    /* No --blink-settings hover flag, so Chrome reports (hover: none) -- the
       state a phone is in. A control reachable only by hovering does not exist
       for a tap, so the affordance must be permanently visible rather than
       earned. Without this block the shipped touch path would be entirely
       unasserted, and deleting the @media (hover: none) rule would be invisible. */
    const s = await scenario({ hoverCapable: false });
    await s.done();
    await s.followUp('what about the population');
    await waitForReqs(s, 2); await s.done();
    const st = await state(s.page);
    ok('this browser really reports a touch environment', st.hoverNone === true, JSON.stringify(st.hoverNone));
    ok('no hover happened, yet the pencil is visible',
       st.rows.length === 1 && st.rows[0].pencilOpacity > 0 && st.rows[0].pencilPE === 'auto',
       JSON.stringify(st.rows[0]));
    ok('and dimmed rather than shouting', st.rows[0].pencilOpacity < 1, JSON.stringify(st.rows[0].pencilOpacity));

    /* Visible is not the same as usable: tapping must still open the editor. */
    const b = await s.page.evaluate(() => {
        const r = document.querySelector('.sxng-user-msg-edit').getBoundingClientRect();
        return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    });
    await s.page.mouse.click(b.x, b.y);
    await new Promise(r => setTimeout(r, 250));
    const after = await state(s.page);
    ok('a tap opens the editor', after.rows[0].editing === true && after.rows[0].hasTextarea === true,
       JSON.stringify(after.rows[0]));
    ok('no page errors', s.errors.length === 0, JSON.stringify(s.errors.slice(0, 2)));
    await s.close();
}

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
