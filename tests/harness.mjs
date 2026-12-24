import http from 'http';
import puppeteer from 'puppeteer';
import { cardHtml } from './parts.mjs';

export const wrap = (card, theme) => `<!DOCTYPE html><html class="${theme === 'dark' ? 'theme-dark' : 'theme-light'}"><head><meta charset="utf-8"><style>
:root{--color-base-background:#f5f6f8;--color-base-font:#444;--color-base-font-rgb:68,68,68;--color-answer-font:#222;--color-answer-background:#fff;--color-result-border:#ddd;--color-result-link-font:#000bbb;--color-btn-background:#3050ff;--color-btn-font:#fff;}
:root.theme-dark{--color-base-background:#25262b;--color-base-font:#c8cad0;--color-base-font-rgb:200,202,208;--color-answer-font:#dfe1e6;--color-answer-background:#26292f;--color-result-border:#3d4048;--color-result-link-font:#8af;--color-btn-background:#336ef3;--color-btn-font:#e6e8f0;}
html{font-size:.9em}
body{margin:0;background:var(--color-base-background);color:var(--color-base-font);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;font-size:1rem}
#answers{max-width:760px;margin:0 auto;padding:1.5rem}
article{display:block}
</style></head><body><div id="answers">${card}</div></body></html>`;

export async function open(theme = 'light', answer = '', opts = {}) {
    /* reducedMotion is opt-in per test: emulating it globally would stop the
       streaming fade and the code-copy transitions the other suites assert on. */
    /* favicons serves the signed proxy route the plugin's own metadata points
       at. Without it every authored favicon 404s, onerror fires and the image
       removes itself -- so a suite asserting "the pill shows the source's icon"
       would be asserting a path production never takes. Off by default so
       suites that count elements are unaffected. */
    const { every = 17, delay = 5, b64 = 'eyJ0ZXN0IjoxfQ==', urlState = false, hash = '', reducedMotion = false,
            favicons = false } = opts;
    /* The advertised b64 option is the page's base64 context: thread it into
       cardHtml, which injects it verbatim at b64_init (deriving it from
       `context` only when no explicit value is given). */
    const card = cardHtml({ context: 'ctx', urlState, b64 });
    /* close() bookkeeping. An in-flight SSE handler is an async loop of
       res.write + setTimeout; srv.close() neither cancels the pending timers
       nor severs the open sockets, so without this the process would stay
       pinned for the remainder of every stream still in flight at close. */
    const state = { closing: false };
    const activeRes = new Set();   // responses currently streaming
    const pending = new Map();     // stream-delay timer id -> wake-up resolver
    const srv = http.createServer(async (req, res) => {
        const u = new URL(req.url, 'http://x');
        if (favicons && u.pathname === '/favicon_proxy') {
            /* 1x1 gif: naturalWidth is then a real "it decoded" signal rather
               than 0-by-absence, which is what makes an img assertion mean
               something instead of passing on a missing image. */
            res.writeHead(200, { 'Content-Type': 'image/gif', 'Cache-Control': 'no-store' });
            res.write(Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64'));
            res.end(); return;
        }
        if (u.pathname === '/super-ai-overview/stream') {
            res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
            activeRes.add(res);
            let clientGone = false;
            res.on('close', () => { clientGone = true; });
            try {
                for (let i = 0; i < answer.length; i += every) {
                    if (state.closing || clientGone || !res.writable) break;
                    res.write(answer.slice(i, i + every));
                    await new Promise((r) => {
                        const t = setTimeout(() => { pending.delete(t); r(); }, delay);
                        pending.set(t, r);
                    });
                }
            } catch { /* close() destroyed this response mid-write */ }
            activeRes.delete(res);
            if (!state.closing && !res.writableEnded && res.writable) {
                try { res.end(); } catch {}
            }
            return;
        }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(wrap(card, theme));
    });
    await new Promise(r => srv.listen(0, '127.0.0.1', r));
    const browser = await puppeteer.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
    await page.setViewport({ width: 1100, height: 900 });
    if (reducedMotion) {
        /* Must be set before navigation: a media-feature change after load can be
           missed by styles resolved at parse time. */
        await page.emulateMediaFeatures([{ name: 'prefers-reduced-motion', value: 'reduce' }]);
    }
    await page.goto(`http://127.0.0.1:${srv.address().port}/?n=${Math.random()}${hash}`, { waitUntil: 'domcontentloaded' });
    return { page, errors, browser, port: srv.address().port, close: async () => {
        state.closing = true;
        /* Wake every pending stream timer first: each loop iteration then
           re-checks `closing` and breaks without writing or re-arming, so no
           timer or socket is left pinning the event loop. */
        for (const [t, r] of pending) { clearTimeout(t); pending.delete(t); r(); }
        /* Sever in-flight SSE responses so their sockets cannot hold
           srv.close()'s connection-drain wait open. */
        for (const res of activeRes) { try { res.destroy(); } catch {} }
        activeRes.clear();
        const serverClosed = new Promise((r) => srv.close(r));
        /* Also drop any remaining idle/keep-alive connection (the page's own
           fetch, a stray curl) so close() resolves deterministically. */
        if (typeof srv.closeAllConnections === 'function') srv.closeAllConnections();
        await Promise.all([browser.close(), serverClosed]);
    } };
}

/* Replace the async clipboard with a recorder so the test can assert the exact
   string that was handed over, not just that a call happened. */
export async function spyClipboard(page) {
    await page.evaluate(() => {
        window.__clip = null;
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: (t) => { window.__clip = t; return Promise.resolve(); } },
        });
    });
}

/* Make the page look like a plain-http LAN deployment: not a secure context, and
   no async clipboard at all, so the code must fall back to execCommand. Applied
   after navigation but before the click -- evaluateOnNewDocument runs before
   document.body exists, which would break the appendChild capture. */
export async function breakSecureContext(page) {
    await page.evaluate(() => {
        Object.defineProperty(window, 'isSecureContext', { value: false, configurable: true });
        try { Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true }); } catch (e) {}
        window.__execCopied = null; window.__execCalls = 0; window.__taLeft = null;
        const realAppend = Element.prototype.appendChild;
        Element.prototype.appendChild = function (n) {
            if (n && n.tagName === 'TEXTAREA') window.__lastTextarea = n;
            return realAppend.call(this, n);
        };
        document.execCommand = function (cmd) {
            if (cmd !== 'copy') return false;
            window.__execCalls++;
            window.__execCopied = window.__lastTextarea ? window.__lastTextarea.value : null;
            return true;
        };
    });
}

/* The collapsed clamp, in px, as the SHIPPED stylesheet declares it.

   Suites need this number to build a fixture whose answer fits the clamp while
   answer + action row overflow it -- and the obvious ways to get it are both
   wrong. Hardcoding `root * 14` silently drifts: raise the clamp in the
   stylesheet and the premise assertions keep grading against the OLD value, so
   the fixture stops being a fixture and the block passes against broken code.
   Reading `getComputedStyle(wrap).maxHeight` is circular, because releasing the
   clamp sets it to `none` -- the very thing under test -- so the released state
   reports itself as its own precondition.

   So: put the class back for one synchronous moment and read what the cascade
   resolves. No paint happens between the add and the remove, the number comes
   from the real rule (property, unit and rem resolution all included), and if
   the declaration is ever deleted the result is `none` -- which throws here
   rather than quietly returning a stale constant. */
export async function collapsedClampPx(page) {
    const r = await page.evaluate(() => {
        const w = document.getElementById('sxng-answer-wrap');
        if (!w) return { err: 'no #sxng-answer-wrap' };
        const had = w.classList.contains('sxng-collapsed');
        if (!had) w.classList.add('sxng-collapsed');
        const raw = getComputedStyle(w).maxHeight;
        if (!had) w.classList.remove('sxng-collapsed');
        const px = parseFloat(raw);
        return { raw: raw, px: px };
    });
    if (!Number.isFinite(r.px)) {
        throw new Error('collapsed clamp is not a length: ' + JSON.stringify(r));
    }
    return r.px;
}

/* Expand a collapsed answer the way a reader must, then let the entrance
   animation settle.

   The copy / regenerate / composer row lives INSIDE #sxng-answer-wrap, which
   clips to the collapsed max-height with overflow:hidden. A clipped-out element
   is not hit-testable, so page.click('#btn-copy') on a collapsed answer can
   never land -- correctly,
   since a real reader cannot click it either. Suites that need the row therefore
   have to expand first. Doing it by clicking the Show more pill (rather than
   removing sxng-collapsed with evaluate) keeps the assertion path honest: it
   exercises the control that has to work in production, and a pill that stopped
   releasing the clamp fails here instead of being invisible to every test.

   No-op when the answer is short enough not to collapse. The settle wait matters
   as much as the click: the row animates up 10px over 0.5s, and measuring or
   clicking mid-animation reads a bottom edge that is not its resting position. */
export async function expandAnswer(page, ms = 12000) {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
        const state = await page.evaluate(() => {
            const w = document.getElementById('sxng-answer-wrap');
            if (!w) return 'nowrap';
            if (!w.classList.contains('sxng-collapsed')) return 'open';
            const pill = document.querySelector('.sxng-show-more-wrap');
            if (!pill || getComputedStyle(pill).display === 'none') return 'nopill';
            const b = document.querySelector('.sxng-show-more-btn');
            if (!b) return 'nopill';
            b.click();
            return 'clicked';
        }).catch(() => 'error');
        if (state === 'open' || state === 'nowrap') break;
        if (state === 'nopill' || state === 'error') {
            /* Collapsed with no pill: either genuinely not overflowing, or a real
               bug that strands the row. Let the caller's own assertions decide. */
            break;
        }
        await new Promise(r => setTimeout(r, 60));
    }
    await page.evaluate(() => new Promise((res) => {
        const f = document.getElementById('sxng-footer');
        const done = () => res();
        if (!f) return done();
        const cs = getComputedStyle(f);
        if (cs.animationName === 'none' || cs.opacity === '1') return done();
        f.addEventListener('animationend', done, { once: true });
        setTimeout(done, 1500);   // never hang the suite on an animation event
    }));
    await new Promise(r => setTimeout(r, 60));
}

export async function waitDone(page, ms = 20000, minChars = 1) {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
        // minChars is passed as an argument on purpose: page.evaluate serializes the
        // function into the page, so a captured closure variable would be undefined
        // there and throw -- which a blanket catch would hide as "never ready".
        const done = await page.evaluate((mc) => {
            const f = document.getElementById('sxng-footer');
            const d = document.getElementById('sxng-stream-data');
            return !!f && f.style.display === 'flex' && !!d && d.textContent.trim().length >= mc;
        }, minChars).catch(e => { globalThis.__waitErr = String(e); return false; });
        if (done) return true;
        await new Promise(r => setTimeout(r, 60));
    }
    if (globalThis.__waitErr) console.log('  (waitDone error: ' + globalThis.__waitErr + ')');
    return false;
}
