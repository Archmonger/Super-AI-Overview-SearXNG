#!/usr/bin/env node
/* Harness self-tests: the test harness grading its own contracts.

   The other suites trust tests/parts.mjs and tests/harness.mjs to deliver the
   bytes production would serve. These tests pin that trust:

     1. cardHtml substitution is LITERAL -- production uses Python str.replace,
        so $&, $`, $' and $$ inside an injected value must survive verbatim
        instead of triggering JS replacement-pattern semantics (BUG-36).
     2. cardHtml substitution never rewrites token names embedded in already-
        injected values -- production injects request-derived values last
        (BUG-37).
     3. cardHtml/harness.open honor an explicit b64 context (BUG-38).
     4. SXA_PKG accepts both the checkout root CONTRIBUTING.md documents and
        the package directory itself (BUG-40).
     5. harness.close() cancels in-flight SSE streams so the process exits
        naturally instead of hanging for the remainder of the stream (BUG-39).

   Runs standalone:  node tests/harness-unit.mjs
   No browser is launched for 1, 2, 4 or the cardHtml half of 3; open() is
   exercised twice, and the close-cancellation check supervises a child
   process so a hang is a FAIL, not a stalled suite. */

import { spawn, spawnSync } from 'child_process';
import fs from 'fs';
import http from 'http';
import os from 'os';
import path from 'path';
import { pathToFileURL } from 'node:url';

import { cardHtml } from './parts.mjs';

const DIR = import.meta.dirname;

if (process.argv[2] === '--close-child') {
    /* Child role for section 5: run ONLY the close-cancellation probe, then
       reach the end of the module and let the process exit NATURALLY -- a
       leaked stream timer or socket would pin the event loop here. The
       parent supervises; nothing in this branch prints a tally. */
    const { open } = await import('./harness.mjs');
    const LONG = 'streaming-answer-payload '.repeat(300);          // ~60s at every:10/delay:80
    const h = await open('light', LONG, { every: 10, delay: 80 });
    // Drive the endpoint with a raw request so the handler is definitely
    // mid-loop when close() runs, independent of the page's own JS.
    await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('stream never started')), 15000);
        const req = http.get('http://127.0.0.1:' + h.port + '/super-ai-overview/stream', (res) => {
            res.on('data', () => { clearTimeout(timer); resolve(); });
            res.on('error', () => {});
        });
        req.on('error', (e) => { clearTimeout(timer); reject(e); });
    });
    await h.close();
    console.log('CLOSED');
} else {

const { open } = await import('./harness.mjs');

let pass = 0, fail = 0;
function ok(cond, name, detail) {
    if (cond) { pass++; console.log('  PASS ' + name); }
    else { fail++; console.log('  FAIL ' + name + (detail ? '  :: ' + detail : '')); }
}
function report() {
    console.log('\nPASS ' + pass + '  FAIL ' + fail);
    process.exit(fail ? 1 : 0);
}

/* ---------------------------------------------------------------- */
console.log('== 1. cardHtml substitutes literally ($-patterns survive) ==');
{
    const lineOf = (html, marker) => (html.split('\n').find((l) => l.includes(marker)) || '(missing)').trim();
    /* The delivered-bytes oracle: production's safe_json spelling (escape <,
       >, & to \u escapes) over JSON.stringify. A value's expected page bytes
       are the JSON literal WITH those escapes, so "$&" legitimately lands as
       "$\u0026" -- the point under test is that no $-PATTERN is consumed. */
    const sj = (x) => JSON.stringify(x).replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026');

    // $$ must not collapse to $ the way a JS replacement string would.
    let html = cardHtml({ q: 'a$$b' });
    ok(lineOf(html, 'const q_init') === 'const q_init = "a$$b";',
        'q "a$$b" delivered verbatim', lineOf(html, 'const q_init'));

    // $` splices the prefix of the whole template into the replacement under
    // JS semantics -- production serves the value literally, so this must
    // parse and carry the value, not throw from the parse guard.
    try {
        html = cardHtml({ q: 'x $` y' });
        ok(lineOf(html, 'const q_init') === 'const q_init = "x $` y";',
            'q "x $` y" delivered verbatim and parses', lineOf(html, 'const q_init'));
    } catch (e) {
        ok(false, 'q "x $` y" delivered verbatim and parses', 'threw: ' + e.message);
    }

    // $& (whole match), $' (suffix) and $$ in one value: all literal.
    try {
        const q = "a $& b $' c $$ d";
        html = cardHtml({ q });
        const want = 'const q_init = ' + sj(q) + ';';
        ok(lineOf(html, 'const q_init') === want,
            'q with $&/$\'/$$ delivered verbatim', lineOf(html, 'const q_init'));
    } catch (e) {
        ok(false, 'q with $&/$\'/$$ delivered verbatim', 'threw: ' + e.message);
    }

    // The same literal contract inside serialized source metadata.
    try {
        const t = '100$$ off', s = '$& s';
        html = cardHtml({
            sources: [{ u: 'https://a.example', t, s, f: '' }],
            urls: ['https://a.example'],
        });
        const line = lineOf(html, 'let sources');
        const gotT = (line.match(/"t"\s*:\s*"([^"]*)"/) || [])[1];
        const gotS = (line.match(/"s"\s*:\s*"([^"]*)"/) || [])[1];
        ok(gotT === sj(t).slice(1, -1) && gotS === sj(s).slice(1, -1),
            'source title/snippet $-patterns verbatim',
            JSON.stringify({ gotT, gotS }));
    } catch (e) {
        ok(false, 'source title/snippet $-patterns verbatim', 'threw: ' + e.message);
    }
}

/* ---------------------------------------------------------------- */
console.log('== 2. token names inside injected values are not re-replaced ==');
{
    const lineOf = (html, marker) => (html.split('\n').find((l) => l.includes(marker)) || '(missing)').trim();
    const sj = (x) => JSON.stringify(x).replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026');
    for (const q of ['use __STREAM_Q__ here', 'what is __TK__', '__JS_URLS__ __B64_CONTEXT__ __JS_Q__',
                     '$$ __TK__ $& __STREAM_BODY__']) {
        try {
            const html = cardHtml({ q });
            const got = lineOf(html, 'const q_init');
            const want = 'const q_init = ' + sj(q) + ';';
            ok(got === want, 'q ' + JSON.stringify(q) + ' survives verbatim', got);
        } catch (e) {
            ok(false, 'q ' + JSON.stringify(q) + ' survives verbatim', 'threw: ' + e.message);
        }
    }
    // The reverse direction: a structural value must not be mistaken for
    // template syntax either -- a tk containing a token name stays literal.
    try {
        const html = cardHtml({ tk: 'k__STREAM_Q__' });
        ok(html.includes('"k__STREAM_Q__"'), 'tk value with token name stays literal');
    } catch (e) {
        ok(false, 'tk value with token name stays literal', 'threw: ' + e.message);
    }
    // citeReason injection (its token lives inside the helper blob, not the
    // template) stays literal and must not rescan a value containing the
    // token itself.
    try {
        const html = cardHtml({ citeReason: 'r $$ __CITE_REASON__' });
        ok(html.includes('"r $$ __CITE_REASON__"'),
            'citeReason with $-patterns and its own token name stays verbatim');
    } catch (e) {
        ok(false, 'citeReason with $-patterns and its own token name stays verbatim', 'threw: ' + e.message);
    }
}

/* ---------------------------------------------------------------- */
console.log('== 3. b64 context option ==');
{
    const b64Line = (html) => (html.split('\n').find((l) => l.includes('b64_init')) || '(missing)').trim();

    // cardHtml level: explicit b64 wins; deriving from context is unchanged.
    ok(b64Line(cardHtml({ context: 'ctx' })) === 'const b64_init = "Y3R4";',
        'cardHtml derives b64 from context when none given',
        b64Line(cardHtml({ context: 'ctx' })));
    ok(b64Line(cardHtml({ context: 'ctx', b64: 'QUJDRTEyMw==' })) === 'const b64_init = "QUJDRTEyMw==";',
        'cardHtml injects explicit b64 verbatim',
        b64Line(cardHtml({ context: 'ctx', b64: 'QUJDRTEyMw==' })));

    // open() level: the advertised option must reach the delivered page.
    const CUSTOM = 'QUJDRTEyMw==';
    const h = await open('light', '', { b64: CUSTOM });
    let html;
    try {
        html = await fetch('http://127.0.0.1:' + h.port + '/').then((r) => r.text());
    } finally {
        await h.close();
    }
    const line = b64Line(html);
    ok(html.includes(CUSTOM) && line === 'const b64_init = "' + CUSTOM + '";',
        'open() honors opts.b64 (page b64_init reflects the caller-provided context)', line);

    // And the default open() serves the advertised default option value.
    const h2 = await open('light', '');
    let html2;
    try {
        html2 = await fetch('http://127.0.0.1:' + h2.port + '/').then((r) => r.text());
    } finally {
        await h2.close();
    }
    ok(b64Line(html2) === 'const b64_init = "eyJ0ZXN0IjoxfQ==";',
        'open() default b64 is the advertised default', b64Line(html2));
}

/* ---------------------------------------------------------------- */
console.log('== 4. SXA_PKG accepts the documented checkout root ==');
{
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'sxa-unit-'));
    try {
        fs.symlinkSync(path.join(DIR, '..', 'super_ai_overview'), path.join(root, 'super_ai_overview'), 'dir');
        const probe = (pkgDir) => spawnSync(process.execPath,
            ['-e', 'import(' + JSON.stringify(pathToFileURL(path.join(DIR, 'parts.mjs')).href) + ')' +
             '.then(() => process.exit(0), () => process.exit(3))'],
            { env: { ...process.env, SXA_PKG: pkgDir }, encoding: 'utf8' });
        const a = probe(root);                                   // documented: checkout root
        ok(a.status === 0, 'SXA_PKG=<checkout root> loads parts.mjs',
            'exit ' + a.status + ' ' + (a.stderr || '').trim().split('\n')[0]);
        const b = probe(path.join(root, 'super_ai_overview'));   // package dir itself
        ok(b.status === 0, 'SXA_PKG=<package dir> still loads parts.mjs',
            'exit ' + b.status + ' ' + (b.stderr || '').trim().split('\n')[0]);
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
}

/* ---------------------------------------------------------------- */
console.log('== 5. close() cancels in-flight streams (natural exit) ==');
{
    const GRACE_MS = 8000;
    const child = spawn(process.execPath, [path.join(DIR, 'harness-unit.mjs'), '--close-child'],
        { cwd: DIR, stdio: ['ignore', 'pipe', 'pipe'] });
    let sawClosed = false, settled = false, grace = null, outBuf = '';
    const finish = (done) => {
        if (settled) return;
        settled = true;
        if (grace) clearTimeout(grace);
        try { child.kill('SIGKILL'); } catch {}
        done();
    };
    const overall = setTimeout(
        () => finish(() => { ok(false, 'child reached CLOSED within 60s', outBuf.trim()); report(); }),
        60000);
    child.stdout.on('data', (b) => {
        outBuf += String(b);
        if (!sawClosed && outBuf.includes('CLOSED')) {
            sawClosed = true;
            // From CLOSED on, the child must exit on its own within GRACE_MS.
            grace = setTimeout(() => finish(() => {
                ok(false, 'process exits naturally after close() during a stream',
                    'still alive ' + GRACE_MS + 'ms after close(); in-flight stream pins the event loop');
                report();
            }), GRACE_MS);
        }
    });
    child.on('exit', (code) => {
        clearTimeout(overall);
        finish(() => {
            ok(sawClosed && code === 0, 'close() during an in-flight SSE stream: child exits naturally',
                'sawClosed=' + sawClosed + ' code=' + code + ' out=' + outBuf.trim().slice(-200));
            report();
        });
    });
    child.on('error', (e) => {
        clearTimeout(overall);
        finish(() => { ok(false, 'close-cancellation child spawned', String(e)); report(); });
    });
}

}