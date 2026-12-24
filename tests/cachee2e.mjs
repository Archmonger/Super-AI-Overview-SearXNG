import http from 'http';
// End-to-end cache behaviour in a real browser against a stub server that
// mirrors the plugin's three endpoints.  The stub counts LLM generations so a
// cache hit is provable by "generation did not happen", not by reading a flag.
import puppeteer from 'puppeteer';
import { cardHtml } from './parts.mjs';

const PORT = 18911;
let generations = 0;         // times /super-ai-overview/stream was actually served a new answer
let cachedReads = 0;
let served = {};             // key -> {answer, created_at}
let streamDelay = 0;
let cacheEnabled = true;
let cacheBroken = false;

function key(q, lang) { return (q || '').trim().toLowerCase().replace(/\s+/g, ' ') + '|' + (lang || 'all'); }

function rest(req, res, status, body, type = 'text/plain') {
  res.writeHead(status, { 'Content-Type': type, 'Access-Control-Allow-Origin': '*' });
  res.end(body);
}

const server = http.createServer();

server.on('request', (req, res) => {
  const u = new URL(req.url, `http://127.0.0.1:${PORT}`);
  if (req.method === 'OPTIONS') {
    res.writeHead(204, { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': 'Content-Type', 'Access-Control-Allow-Methods': 'GET,POST,OPTIONS' });
    return res.end();
  }
  if (u.pathname === '/super-ai-overview/cached-answer') {
    if (cacheBroken) { res.writeHead(500, {'Content-Type':'text/plain'}); return res.end('boom'); }
    if (!cacheEnabled) return rest(req, res, 404, 'not found');
    cachedReads++;
    const q = u.searchParams.get('q') || '';
    const lang = u.searchParams.get('lang') || 'all';
    const hit = served[key(q, lang)];
    if (!hit) return rest(req, res, 404, 'not found');
    return rest(req, res, 200, JSON.stringify({ answer: hit.answer, created_at: hit.created_at, age_sec: 1.0 }), 'application/json');
  }
  if (u.pathname === '/super-ai-overview/stream') {
    let b = '';
    req.on('data', d => b += d);
    req.on('end', async () => {
      const j = JSON.parse(b || '{}');
      generations++;
      const ans = j.prev_answer
        ? ('FOLLOWUP about ' + j.q)
        : ('INITIAL answer #' + generations + ' for [' + j.q + ']\n\n- point one\n- point two');
      res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
      // stream in chunks like the real plugin
      const pieces = ans.match(/[\s\S]{1,9}/g) || [ans];
      for (const p of pieces) {
        await new Promise(r => setTimeout(r, streamDelay));
        res.write(p);
      }
      // Mirror the server-side store the real plugin maintains, so a later page
      // load can find it.  The stub must obey the same storable rules.
      const store = (j.prev_answer || j.q === 'Continue') ? false : true;
      if (store && cacheEnabled) {
        served[key(j.q, j.lang)] = { answer: ans, created_at: Date.now() / 1000 };
      }
      res.end();
    });
    return;
  }
  if (u.pathname === '/_state') return rest(req, res, 200, JSON.stringify({ generations, cachedReads, rows: Object.keys(served).length, served }), 'application/json');
  if (u.pathname === '/_reset') { generations = 0; cachedReads = 0; served = {}; cacheEnabled = (u.searchParams.get('enabled') !== 'false'); return rest(req, res, 200, '{}', 'application/json'); }
  // The page itself: serve the assembled card as a full document.
  const html = `<!doctype html><html><head><meta charset="utf-8"><title>t</title></head><body>${cardHtml({ q: u.searchParams.get('q') || 'capital cities' })}</body></html>`;
  res.writeHead(200, { 'Content-Type': 'text/html' });
  res.end(html);
});

const ok = []; const fails = [];
function check(l, c, x) { if (c) ok.push(l); else { fails.push(l + ' :: ' + JSON.stringify(x ?? '')); console.log('  FAIL', l, JSON.stringify(x ?? '')); } }

await new Promise(r => server.listen(PORT, r));
const browser = await puppeteer.launch({ headless: 'new', args: ['--no-sandbox', '--disable-dev-shm-usage'] });

async function state() {
  const r = await fetch(`http://127.0.0.1:${PORT}/_reset`); await r.text();
}
async function snap() {
  const r = await fetch(`http://127.0.0.1:${PORT}/_state`);
  return await r.json();
}
async function loadPage(q, waitMs = 4000) {
  const page = await browser.newPage();
  page.on('pageerror', e => fails.push('pageerror: ' + e.message));
  await page.goto(`http://127.0.0.1:${PORT}/?q=${encodeURIComponent(q)}`, { waitUntil: 'domcontentloaded' });
  // wait for the answer to be present (stream finished or cache drawn)
  await page.waitForFunction(() => {
    const d = document.getElementById('sxng-stream-data');
    return d && !d.querySelector('.sxng-cursor') && d.textContent.trim().length > 8;
  }, { timeout: waitMs }).catch(() => {});
  return page;
}
async function text(page) {
  return await page.evaluate(() => document.getElementById('sxng-stream-data').innerText.trim());
}

try {
  await state();

  // ---- 1. cold load generates, and stores -------------------------------
  let p = await loadPage('capital cities');
  let s = await snap();
  check('cold: one generation', s.generations === 1, s);
  check('cold: cache written', s.rows === 1, s);
  const coldText = await text(p);
  check('cold: answer visible and is generation #1', /INITIAL answer #1 for \[capital cities\]/.test(coldText), coldText);
  await p.close();

  // ---- 2. second load is served from cache, NO generation ---------------
  await new Promise(r => setTimeout(r, 50));
  p = await loadPage('capital cities');
  s = await snap();
  check('warm: cached read happened', s.cachedReads >= 1, s);
  check('warm: NO new generation', s.generations === 1, s);
  check('warm: same answer rendered', (await text(p)) === coldText, { warm: await text(p), cold: coldText });
  await p.close();

  // ---- 3. different query misses, generates ----------------------------
  p = await loadPage('tides of europe');
  s = await snap();
  check('new query generated', s.generations === 2, s);
  check('new query stored', s.rows === 2, s);
  await p.close();

  // ---- 4. no URL fragment is ever written ------------------------------
  p = await loadPage('capital cities');
  const hash = await p.evaluate(() => location.hash);
  check('URL has no #ai= fragment', !hash.includes('ai='), hash);
  const bodyHtml = await p.evaluate(() => document.body.innerHTML);
  check('no base64 answer embed in DOM', !/ai=[A-Za-z0-9+/=]{40,}/.test(bodyHtml), 'found embed');
  check('no history.replaceState call site remains', !/replaceState\(null,\s*null,\s*'#ai='/.test(bodyHtml), 'remnant');
  await p.close();

  // ---- 5. follow-up is never stored ------------------------------------
  await state();
  p = await loadPage('capital cities');
  await p.close();
  let s1 = await snap();
  p = await browser.newPage();
  await p.goto(`http://127.0.0.1:${PORT}/?q=${encodeURIComponent('capital cities')}`, { waitUntil: 'domcontentloaded' });
  await p.waitForFunction(() => { const d = document.getElementById('sxng-stream-data'); return d && !d.querySelector('.sxng-cursor'); }, { timeout: 5000 }).catch(() => {});
  await p.type('#sxng-action-input', 'what about the north?');
  await p.click('#btn-action');
  /* The wait result IS the signal this section exists for: a swallowed timeout
     let a dead follow-up path pass every check below, so surface it as a real
     assertion. The wait runs on the FULL follow-up text (the stub answers a
     prev_answer with 'FOLLOWUP about ' + q) so resolving it proves the answer
     rendered, not merely that streaming started. */
  let followUpWaited = true;
  try {
    await p.waitForFunction(() => document.getElementById('sxng-stream-data').innerText.includes('FOLLOWUP about what about the north?'), { timeout: 6000 });
  } catch (e) { followUpWaited = false; }
  const followUpText = await text(p);
  const s2 = await snap();
  check('follow-up added no new stored key', s2.rows === s1.rows, { before: s1.rows, after: s2.rows });
  check('follow-up answer rendered',
        followUpWaited && followUpText.includes('FOLLOWUP about what about the north?'),
        { waited: followUpWaited, text: followUpText.slice(0, 160) });
  const keys = Object.keys(s2.served);
  check('no follow-up key in store', !keys.some(k => k.includes('north')), keys);
  await p.close();

  // ---- 6. regenerate overwrites the stored answer ----------------------
  await state();
  p = await loadPage('capital cities');
  await p.close();
  let r1 = await snap();
  const storedBefore = r1.served[key('capital cities', 'en')].answer;
  check('pre-regen stored answer is #1', storedBefore.includes('#1'), storedBefore);
  // regenerate (fresh page + regen click is the real path; emulate by a second
  // generation with a different answer body so overwrite is observable)
  p = await browser.newPage();
  await p.goto(`http://127.0.0.1:${PORT}/?q=${encodeURIComponent('capital cities')}`, { waitUntil: 'domcontentloaded' });
  await p.waitForFunction(() => { const d = document.getElementById('sxng-stream-data'); return d && !d.querySelector('.sxng-cursor'); }, { timeout: 5000 }).catch(() => {});
  await p.click('#btn-regen');
  await new Promise(r => setTimeout(r, 900));
  const r2 = await snap();
  check('regen generated again', r2.generations >= 2, r2);
  check('regen kept one row (overwrite, not append)', r2.rows === 1, r2);
  const storedAfter = r2.served[key('capital cities', 'en')].answer;
  check('regen REPLACED the stored answer (overwritten, not appended or unchanged)',
        /INITIAL answer #2/.test(storedAfter) && storedAfter !== storedBefore, { storedBefore, storedAfter });
  // and a subsequent load serves the NEW value, proving the overwrite took
  p.close();
  p = await loadPage('capital cities');
  const r3 = await snap();
  check('post-regen load still does not regenerate', r3.generations === r2.generations, { before: r2.generations, after: r3.generations });
  check('post-regen load renders the REGENERATED (#2) answer', (await text(p)).includes('#2'), await text(p));
  await p.close();

  // ---- 7. cache disabled => always generate, never store ---------------
  await state();
  const rs = await fetch(`http://127.0.0.1:${PORT}/_reset?enabled=false`); await rs.text();
  p = await loadPage('capital cities');
  const d1 = await snap();
  check('disabled: generated', d1.generations === 1, d1);
  check('disabled: nothing stored', d1.rows === 0, d1);
  p.close();
  p = await loadPage('capital cities');
  const d2 = await snap();
  check('disabled: second load regenerates', d2.generations === 2, d2);
  await p.close();

  // ---- 8. cache endpoint erroring => still answers ---------------------
  await state();
  cacheBroken = true;
  p = await loadPage('capital cities', 8000);
  const t8 = await text(p);
  const s8 = await snap();
  check('cache outage falls through to generation', /INITIAL answer #1/.test(t8), t8);
  check('cache outage still generated exactly once', s8.generations === 1, s8);
  cacheBroken = false;
  await p.close();

  // ---- 9. cached answer renders as markdown, not raw text --------------
  await state();
  served[key('md check', 'en')] = { answer: '## Heading\n\nSome **bold** text.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```json\n{"k": [5]}\n```', created_at: Date.now() / 1000 };
  p = await loadPage('md check');
  const t9 = await snap();
  check('md cache: no generation from cache', t9.generations === 0, t9);
  const rendered = await p.evaluate(() => {
    const d = document.getElementById('sxng-stream-data');
    return {
      // The renderer emits headings as div.sxng-md-h-N by contract (real <h*>
      // in a results page would pollute the document outline and any anchor nav).
      // The renderer emits headings as div.sxng-md-h-N by contract; real <h*>
      // in a results page would pollute the document outline and anchor nav.
      h2: d.querySelectorAll('.sxng-md-h, .sxng-md-h-1, .sxng-md-h-2, .sxng-md-h-3').length,
      strong: d.querySelectorAll('strong,b').length,
      table: d.querySelectorAll('table').length,
      code: d.querySelectorAll('pre code').length,
      raw: d.innerText,
    };
  });
  check('cached markdown renders headings', rendered.h2 >= 1, rendered);
  const rawHeadings = await p.evaluate(() => document.querySelectorAll(
    '#sxng-stream-data h1, #sxng-stream-data h2, #sxng-stream-data h3').length);
  check('cached headings are not raw <h*> elements (contract)', rawHeadings === 0, rawHeadings);
  check('cached markdown renders bold', rendered.strong >= 1, rendered);
  check('cached markdown renders table', rendered.table >= 1, rendered);
  check('cached markdown renders fenced code', rendered.code >= 1, rendered);
  check('no raw ** left visible', !rendered.raw.includes('**'), rendered.raw);
  await p.close();

  // ---- 10. cached answer still XSS-inert -------------------------------
  await state();
  served[key('xss check', 'en')] = { answer: 'Safe intro.\n\n<img src=x onerror=alert(1)>\n<script>alert(2)<\/script>\n[click](javascript:alert(3))', created_at: Date.now() / 1000 };
  let dialogs = [];
  p = await browser.newPage();
  p.on('dialog', async d => { dialogs.push(d.message()); await d.dismiss(); });
  p.on('pageerror', e => fails.push('xss pageerror: ' + e.message));
  await p.goto(`http://127.0.0.1:${PORT}/?q=${encodeURIComponent('xss check')}`, { waitUntil: 'domcontentloaded' });
  await new Promise(r => setTimeout(r, 1200));
  const inj = await p.evaluate(() => ({
    imgs: document.querySelectorAll('#sxng-stream-data img').length,
    scripts: document.querySelectorAll('#sxng-stream-data script').length,
    jsHref: Array.from(document.querySelectorAll('#sxng-stream-data a')).filter(a => (a.getAttribute('href') || '').toLowerCase().startsWith('javascript:')).length,
  }));
  check('no injected img', inj.imgs === 0, inj);
  check('no injected script tag', inj.scripts === 0, inj);
  check('no javascript: link', inj.jsHref === 0, inj);
  check('no dialog fired', dialogs.length === 0, dialogs);
  await p.close();

  console.log(`\nPASS ${ok.length}  FAIL ${fails.length}`);
  if (fails.length) { fails.forEach(f => console.log('  -', f)); process.exit(1); }
} catch (e) {
  console.log('HARNESS ERROR', e.message, e.stack);
  process.exit(1);
} finally {
  await browser.close();
  server.close();
  process.exit(fails.length ? 1 : 0);
}
