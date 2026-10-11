#!/usr/bin/env node
/* Rebuild super_ai_overview.py from the pristine base.

   The plugin is not edited in place. Each feature lands as an "applier" module
   under build/ that performs anchor-asserted string substitutions on live.py,
   and every anchor must match exactly once or the applier dies. That discipline
   exists because the plugin embeds a large JavaScript/CSS template inside a
   Python string: a splice that lands in the wrong scope still produces valid
   Python and valid JS, so it only fails at runtime in a browser. Loud anchors
   are the difference between a mistake that is caught and a mistake that is
   deployed.

   Appliers read and write live.py in their working directory, and several read
   fragment files (cache_block.py, inline_v2.js, thparts/*) the same way. So the
   build assembles a self-contained work directory from build/ and runs there,
   rather than mutating the checkout -- which is also what makes --verify safe
   against a dirty tree.

   Usage:
     node tools/build.mjs            rebuild, overwriting super_ai_overview.py
     node tools/build.mjs --verify   rebuild and fail if it differs from the
                                     committed super_ai_overview.py

   The committed super_ai_overview.py is what the container runs; this script is the
   proof that it is reproducible rather than hand-edited.
*/
import fs from 'fs';
import path from 'path';
import crypto from 'crypto';
import { execFileSync } from 'child_process';

const ROOT = path.resolve(import.meta.dirname, '..');
const BUILD = path.join(ROOT, 'build');
const OUT = path.join(ROOT, 'super_ai_overview.py');

const APPLYERS = [
    'apply.mjs', 'apply2.mjs', 'apply3.mjs', 'apply4.mjs',
    'th_apply.mjs', 'th_apply2.mjs', 'th_apply3.mjs', 'th_apply4.mjs',
    'cite_apply.mjs', 'tok_apply.mjs',
    /* Self-directed web search: the server-side tool loop, then the client's
       research-span machine. Order matters only in that both read the file the
       previous one wrote; sws_js_apply recovers the reasoning markers from the
       text th_apply already installed, so it must run after it. */
    'sws_apply.mjs', 'sws_js_apply.mjs',
    /* Edit-a-sent-message: client-only, and last because its post-checks assert
       on the whole assembled file, including text earlier appliers installed. */
    'edit_apply.mjs',
    /* One action pill per response: collapses the per-action reasoning and research
       disclosures into a single pill that holds a timeline of the actions. It
       rewrites blocks th_apply and sws_js_apply installed, so it runs after them,
       and after edit_apply so its post-checks see the whole assembled file. */
    'tl_apply.mjs',
];
/* Everything an applier may read besides live.py. thparts/ and tlparts/ are copied
   whole: picking fragments out by name would break the build the day an applier
   starts reading a new one. */
const FRAGMENTS = ['cache_block.py', 'inline_v2.js', 'thparts', 'tlparts'];

const sha = (buf) => crypto.createHash('sha256').update(buf).digest('hex');
const verify = process.argv.includes('--verify');

for (const p of ['base.py', ...APPLYERS]) {
    if (!fs.existsSync(path.join(BUILD, p))) {
        console.error('missing build/' + p + ' -- the chain cannot run without every link');
        process.exit(1);
    }
}

const work = fs.mkdtempSync(path.join(process.env.TMPDIR || '/tmp', 'sxng-build-'));
try {
    fs.copyFileSync(path.join(BUILD, 'base.py'), path.join(work, 'live.py'));
    for (const f of FRAGMENTS) {
        const src = path.join(BUILD, f);
        if (fs.existsSync(src)) fs.cpSync(src, path.join(work, f), { recursive: true });
    }

    for (const name of APPLYERS) {
        try {
            execFileSync(process.execPath, [path.join(BUILD, name)],
                { cwd: work, stdio: 'pipe', encoding: 'utf8' });
        } catch (err) {
            /* Non-zero means an anchor did not match its expected count. Echoing
               the applier's own output is what makes this diagnosable. */
            console.error('APPLIER FAILED: ' + name);
            console.error((err.stdout || '') + (err.stderr || ''));
            process.exit(1);
        }
    }

    const built = fs.readFileSync(path.join(work, 'live.py'));
    const digest = sha(built);

    if (verify) {
        const committed = fs.readFileSync(OUT);
        if (sha(committed) !== digest) {
            console.error('VERIFY FAILED: super_ai_overview.py does not match a rebuild from build/base.py');
            console.error('  committed ' + sha(committed).slice(0, 16));
            console.error('  rebuilt   ' + digest.slice(0, 16));
            console.error('  The artifact was hand-edited, or an applier changed without a rebuild.');
            process.exit(1);
        }
        console.log('VERIFY OK  super_ai_overview.py is reproducible (' + digest.slice(0, 16) + ')');
        process.exit(0);
    }

    fs.writeFileSync(OUT, built);
    console.log('built super_ai_overview.py  ' + built.length + ' bytes  sha256 ' + digest.slice(0, 16));
} finally {
    fs.rmSync(work, { recursive: true, force: true });
}
