import { open, waitDone } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

const PROBE = () => {
    const d = document.getElementById('sxng-stream-data');
    const wraps = [...d.querySelectorAll('.sxng-md-code-wrap')];
    const codes = [...d.querySelectorAll('code.sxng-md-codeblock')];
    return {
        wraps: wraps.length,
        codeBodies: codes.map(c => c.textContent),
        langs: wraps.map(w => w.getAttribute('data-lang') || ''),
        btns: wraps.map(w => !!w.querySelector('.sxng-md-code-head button.sxng-code-copy')),
        heads: wraps.map(w => { const h = w.querySelector('.sxng-md-code-head'); return h ? 1 : 0; }),
        fencesLeaked: /```|~~~/.test(d.textContent),
        linksInCode: wraps.reduce((n, w) => n + w.querySelectorAll('a').length, 0),
        strongInCode: wraps.reduce((n, w) => n + w.querySelectorAll('strong,em').length, 0),
        tables: d.querySelectorAll('table').length,
        /* The copy button legitimately ships an inline <svg> icon, so a raw count is
           no longer a payload signal. Count dangerous elements OUTSIDE that button;
           anything landing in the code body is a real leak. */
        danger: [...d.querySelectorAll('script,iframe,img,svg,object,embed')]
            .filter(e => !e.closest('button.sxng-code-copy')).length,
        text: d.textContent,
    };
};

const DOC = [
    '## Configuration Details', '', '**Current Method (Zed v0.224+):**',
    'Edit your `settings.json`:', '```json', '{', '  "agent": {',
    '    "tool_permissions": {', '      "default": "allow"', '    }', '  }', '}', '```',
    '- `"allow"`: Auto-approves all tool actions [5][13].',
    '- `"confirm"`: Default setting [5].',
    'Legacy Method (Pre-v0.224):', '```json', '{', '  "agent": {',
    '    "always_allow_tool_actions": true', '  }', '}', '```', 'Done.',
].join('\n');

for (const every of [2, 5, 13, 40, 200]) {
    for (let run = 0; run < 3; run++) {
        const { page, errors, close } = await open('light', DOC, { every, delay: 3 });
        const done = await waitDone(page, 25000, 1);
        ok(done, `chunk=${every} run=${run}: stream completed`);
        const r = await page.evaluate(PROBE);
        ok(r.wraps === 2, `chunk=${every} run=${run}: exactly 2 code blocks`, 'wraps=' + r.wraps);
        ok(r.heads.every(h => h === 1) && r.heads.length === 2, `chunk=${every} run=${run}: every card has a header`, JSON.stringify(r.heads));
        ok(r.btns.every(b => b === true) && r.btns.length === 2, `chunk=${every} run=${run}: every card has a copy button`, JSON.stringify(r.btns));
        ok(!r.fencesLeaked, `chunk=${every} run=${run}: no fence chars leaked`);
        const j1 = r.codeBodies[0] || '', j2 = r.codeBodies[1] || '';
        ok(j1.includes('"default": "allow"') && j1.includes('"tool_permissions"'), `chunk=${every} run=${run}: block 1 intact`, JSON.stringify(j1.slice(0, 60)));
        ok(j2.includes('"always_allow_tool_actions": true'), `chunk=${every} run=${run}: block 2 intact`, JSON.stringify(j2.slice(0, 60)));
        ok(/^\{\n  "agent": \{\n    "tool_permissions"/.test(j1), `chunk=${every} run=${run}: indentation intact`, JSON.stringify(j1.slice(0, 50)));
        ok(r.langs.every(l => l === 'json'), `chunk=${every} run=${run}: both labeled json`, JSON.stringify(r.langs));
        ok(r.linksInCode === 0 && r.strongInCode === 0, `chunk=${every} run=${run}: nothing rendered inside the code`);
        ok(r.tables === 0, `chunk=${every} run=${run}: no spurious table`);
        ok(r.danger === 0, `chunk=${every} run=${run}: no dangerous elements`);
        ok(errors.length === 0, `chunk=${every} run=${run}: no page errors`, JSON.stringify(errors.slice(0, 2)));
        await close();
    }
}
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
