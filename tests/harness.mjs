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
    const { every = 17, delay = 5, b64 = 'eyJ0ZXN0IjoxfQ==', urlState = false, hash = '', reducedMotion = false } = opts;
    const card = cardHtml({ context: 'ctx', urlState });
    const srv = http.createServer(async (req, res) => {
        const u = new URL(req.url, 'http://x');
        if (u.pathname === '/ai-stream') {
            res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
            for (let i = 0; i < answer.length; i += every) { res.write(answer.slice(i, i + every)); await new Promise(r => setTimeout(r, delay)); }
            res.end(); return;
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
    return { page, errors, browser, port: srv.address().port, close: async () => { await browser.close(); srv.close(); } };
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
