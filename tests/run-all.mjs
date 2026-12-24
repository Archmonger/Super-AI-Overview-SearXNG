#!/usr/bin/env node
/* Run every deterministic suite in one go.

   These suites need no SearXNG instance and no network: each spins up its own
   localhost server or builds a page from the plugin's own embedded assets, so
   they run anywhere node and a chromium are available. That is the whole point
   -- the behaviours worth locking down (streaming reconcile, markdown grammar,
   citation pills, copy contract, renderer XSS boundary) were all found by tests
   that could run offline and fast.

   Suite names take an optional filter:  node tests/run-all.mjs cite
*/
import { spawn } from 'child_process';
import fs from 'fs';
import path from 'path';

const DIR = import.meta.dirname;
const filter = process.argv[2] || '';

/* Order matters only in that the fast, source-level suites run first: when
   something is broken they are the ones that point at the cause, and the
   browser suites afterwards tell you whether it is visible to a user. */
const SUITES = [
    'mdinline', 'mdcoverage', 'sec', 'gaps', 'regress',
    'thought', 'timeline', 'copy', 'fuzzcopy', 'restore', 'scroll',
    'stream', 'churn', 'cachee2e', 'cite', 'citecache', 'research',
    'actions', 'useredit', 'harness-unit',
];

function run(name) {
    return new Promise((resolve) => {
        const child = spawn(process.execPath, [path.join(DIR, name + '.mjs')],
            { cwd: DIR, stdio: ['ignore', 'pipe', 'pipe'] });
        let out = '';
        child.stdout.on('data', (d) => { out += d; });
        child.stderr.on('data', (d) => { out += d; });
        child.on('close', (code) => resolve({ name, code, out }));
    });
}

const selected = SUITES.filter((s) => s.includes(filter));
if (!selected.length) {
    console.error('no suite matches "' + filter + '". Available: ' + SUITES.join(', '));
    process.exit(2);
}

let failed = [];
let totalAssertions = 0;
for (const name of selected) {
    const { code, out } = await run(name);
    /* Every suite prints its own tally; surface it rather than a bare ok/fail so
       a suite that quietly stopped asserting (0 assertions, exit 0) is visible.
       Two output shapes exist across the suites ("N passed, M failed" and
       "PASS N FAIL M"), and matching neither is reported loudly below rather
       than rounded to zero -- a tally that stops parsing is how a suite ends up
       asserting nothing without anyone noticing. */
    const m = out.match(/(\d+)\s+passed[^\d]*(\d+)\s+failed/i)
        || out.match(/PASS\s+(\d+)\s+FAIL\s+(\d+)/i);
    const passed = m ? Number(m[1]) : null;
    const fails = m ? Number(m[2]) : null;
    if (passed !== null) totalAssertions += passed;
    const status = code === 0 ? 'ok  ' : 'FAIL';
    const tally = passed === null ? '(NO TALLY PARSED -- suite may have stopped asserting)'
        : `(${passed} assertions)`;
    console.log(`${status} ${name.padEnd(12)} ${tally}`);
    if (passed === 0 && code === 0) {
        failed.push(name + ' (exited 0 with zero assertions)');
    }
    if (code !== 0) {
        failed.push(name);
        /* Show the tail of a failing suite: the assertion line and its expected
           vs actual are at the end, and that is what a fix needs. */
        console.log(out.split('\n').filter((l) => /FAIL|Error|error:/.test(l)).slice(-12).map((l) => '     ' + l).join('\n'));
    } else if (fails !== null && fails !== 0) {
        /* A suite reporting failures yet exiting zero is a harness bug worth
           knowing about: it means something can fail without failing the build. */
        failed.push(name + ' (reported failures but exited 0)');
    }
}

console.log('');
if (failed.length) {
    console.log(`FAILED: ${failed.join(', ')}`);
    process.exit(1);
}
console.log(`all ${selected.length} suites passed, ${totalAssertions} assertions total`);
