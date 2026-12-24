/* Restoring a previous answer on reload.
 *
 * This used to prove the URL-fragment round trip: state was base64-encoded into
 * #ai=..., then decoded and redrawn.  That feature is gone -- the answer now
 * lives in the server-side store, which is what a reload actually reads from,
 * so these assertions target the cache path.  The point being defended is the
 * same: a reloaded page shows the same answer, formatted identically, without
 * paying for the model again.
 */
import http from 'http';
import puppeteer from 'puppeteer';
import { cardHtml } from './parts.mjs';

let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

const ANSWER = 'Restored answer prose.\n```json\n{\n  "persisted": true,\n  "indent": "  kept"\n}\n```\nAfter.';
const EXPECTED = '{\n  "persisted": true,\n  "indent": "  kept"\n}';

const WRAP = (card, theme) => `<!DOCTYPE html><html class="${theme}"><head><meta charset="utf-8"><style>
:root{--color-base-background:#f5f6f8;--color-base-font:#444;--color-base-font-rgb:68,68,68;--color-answer-font:#222;--color-answer-background:#fff;--color-result-border:#ddd;--color-result-link-font:#000bbb;--color-btn-background:#3050ff;--color-btn-font:#fff;}
:root.theme-dark{--color-base-background:#25262b;--color-base-font:#c8cad0;--color-base-font-rgb:200,202,208;--color-answer-font:#dfe1e6;--color-answer-background:#26292f;--color-result-border:#3d4048;--color-result-link-font:#8af;--color-btn-background:#336ef3;--color-btn-font:#e6e8f0;}
html{font-size:.9em}
body{margin:0;background:var(--color-base-background);color:var(--color-base-font);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;font-size:1rem}
#answers{max-width:760px;margin:0 auto;padding:1.5rem}
</style></head><body><div id="answers">${card}</div></body></html>`;

function serve({ cachedAnswer, streamAnswer, hits = { n: 0 }, cacheStatus = null }) {
  const srv = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://x');
    if (u.pathname === '/super-ai-overview/cached-answer') {
      if (cacheStatus) { res.writeHead(cacheStatus, { 'Content-Type': 'text/plain' }); return res.end('unavailable'); }
      if (cachedAnswer == null) { res.writeHead(404); return res.end('gone'); }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({ answer: cachedAnswer, created_at: Date.now() / 1000, age_sec: 42 }));
    }
    if (u.pathname === '/super-ai-overview/stream') {
      hits.n++;
      res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
      const a = streamAnswer ?? 'freshly generated';
      let i = 0;
      const t = setInterval(() => {
        if (i >= a.length) { clearInterval(t); res.end(); return; }
        res.write(a.slice(i, i + 11)); i += 11;
      }, 4);
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
    res.end(WRAP(cardHtml({ context: 'ctx' }), 'theme-dark'));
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
  await page.waitForFunction(ready, { timeout: 6000 }).catch(() => {});
  await new Promise(r => setTimeout(r, 250));
  return { page, errors, browser };
}

// ---- 1. a stored answer is drawn on load, with no generation -------------
{
  const hits = { n: 0 };
  const srv = serve({ cachedAnswer: ANSWER, streamAnswer: 'SHOULD NOT BE USED', hits });
  const { page, errors, browser } = await load(srv, () => {
    const d = document.getElementById('sxng-stream-data');
    return d && d.querySelector('.sxng-md-code-wrap') && d.innerText.includes('After.');
  });
  const r = await page.evaluate(() => {
    const d = document.getElementById('sxng-stream-data');
    const w = d.querySelector('.sxng-md-code-wrap');
    const code = w && w.querySelector('code.sxng-md-codeblock');
    return {
      wrap: !!w,
      head: !!(w && w.querySelector('.sxng-md-code-head')),
      btn: !!(w && w.querySelector('button.sxng-code-copy')),
      lang: w ? w.getAttribute('data-lang') : null,
      body: code ? code.textContent : '',
      prose: d.innerText,
      cursor: !!d.querySelector('.sxng-cursor'),
      hash: location.hash,
      footerShown: getComputedStyle(document.getElementById('sxng-footer')).display,
    };
  });
  ok(hits.n === 0, 'restore: served from cache with zero LLM streams', hits.n);
  ok(r.wrap, 'restore: code card rendered from the cached answer');
  ok(r.head && r.btn, 'restore: header + copy button present');
  ok(r.lang === 'json' && r.head, 'restore: language on wrapper and header', r.lang);
  ok(r.body === EXPECTED, 'restore: body verbatim', JSON.stringify(r.body));
  ok(!r.cursor, 'restore: placeholder cursor cleared');
  ok(r.prose.includes('Restored answer prose.') && r.prose.includes('After.'), 'restore: surrounding prose drawn');
  ok(!r.hash.includes('ai='), 'restore: nothing written to the URL', r.hash);
  ok(r.footerShown === 'flex', 'restore: footer actionable after restore', r.footerShown);
  ok(errors.length === 0, 'restore: no page errors', errors.slice(0, 2).join('|'));
  await browser.close(); srv.close();
}

// ---- 2. copy from a restored block still yields the exact text -----------
{
  const srv = serve({ cachedAnswer: ANSWER });
  const { page, errors, browser } = await load(srv, () => !!document.querySelector('#sxng-stream-data .sxng-code-copy'));
  await page.evaluate(() => {
    window.__clip = null;
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: (t) => { window.__clip = t; return Promise.resolve(); } },
    });
  });
  await page.click('#sxng-stream-data .sxng-code-copy');
  await new Promise(r => setTimeout(r, 350));
  const clip = await page.evaluate(() => window.__clip);
  ok(clip === EXPECTED, 'restore: copied the restored code verbatim', JSON.stringify(clip));
  ok(!(clip || '').includes('json'), 'restore: language label not copied', clip);
  ok(errors.length === 0, 'restore: copy raised no errors', errors.slice(0, 2).join('|'));
  await browser.close(); srv.close();
}

// ---- 3. cache miss falls through to a live generation -------------------
{
  const hits = { n: 0 };
  const srv = serve({ cachedAnswer: null, streamAnswer: 'GENERATED LIVE', hits });
  const { page, errors, browser } = await load(srv, () => {
    const d = document.getElementById('sxng-stream-data');
    return d && !d.querySelector('.sxng-cursor') && d.innerText.includes('LIVE');
  });
  ok(hits.n === 1, 'miss: generated exactly once', hits.n);
  ok((await page.evaluate(() => document.getElementById('sxng-stream-data').innerText)).includes('GENERATED LIVE'),
     'miss: live answer rendered');
  ok(errors.length === 0, 'miss: no page errors', errors.slice(0, 2).join('|'));
  await browser.close(); srv.close();
}

// ---- 4. a broken cache endpoint must not blank the answer ---------------
{
  const hits = { n: 0 };
  const srv = serve({ streamAnswer: 'ANSWER DESPITE BROKEN CACHE', hits, cacheStatus: 503 });
  const { page, errors, browser } = await load(srv, () => {
    const d = document.getElementById('sxng-stream-data');
    return d && d.innerText.includes('BROKEN CACHE');
  });
  ok(hits.n === 1, 'broken cache: still generated (never a blank box)', hits.n);
  const t = await page.evaluate(() => document.getElementById('sxng-stream-data').innerText);
  ok(t.includes('ANSWER DESPITE BROKEN CACHE'), 'broken cache: answer visible', t);
  ok(errors.length === 0, 'broken cache: no uncaught page errors', errors.slice(0, 2).join('|'));
  await browser.close(); srv.close();
}

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
