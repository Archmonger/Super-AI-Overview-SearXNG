import { open, waitDone, spyClipboard } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

const FRAGS = [
    'Some prose line here.',
    '## A Heading',
    '> a quoted line',
    '| A | B |\n| --- | --- |\n| 1 | 2 |',
    '- bullet one\n- bullet two',
    '1. first\n2. second',
    '```json\n{"keep": "literal", "n": [5]}\n```',
    '```\nplain fence body\n```',
    'Text with `inline code` and a [5] cite.',
    '---',
];
const rndDoc = (n) => Array.from({ length: n }, () => FRAGS[Math.floor(Math.random() * FRAGS.length)]).join('\n\n');

let leakLang = 0, leakBtn = 0, missingWord = 0, worst = null;
for (let i = 0; i < 16; i++) {
    const doc = rndDoc(6);
    const { page, errors, close } = await open('light', doc, { every: 11, delay: 0 });
    const done = await waitDone(page, 20000, 1);
    ok(done, `doc ${i}: stream finished`);
    await spyClipboard(page);
    await page.evaluate(() => document.getElementById('btn-copy').click());
    await new Promise(r => setTimeout(r, 260));
    const clip = await page.evaluate(() => window.__clip || '');
    const hasLang = /\bjson\b/.test(clip);
    const hasBtnText = /copy code|Copy code/i.test(clip);
    if (hasLang) { leakLang++; worst = { i, clip: clip.slice(0, 140) }; }
    if (hasBtnText) leakBtn++;
    // every alphabetic word of the source must survive into the copy
    const words = doc.split(/\s+/).map(w => w.replace(/[^A-Za-z]/g, '')).filter(w => w.length > 2 && w !== 'json' && w !== 'plain');
    const missing = words.filter(w => !clip.includes(w));
    if (missing.length) { missingWord++; if (!worst) worst = { i, missing: missing.slice(0, 4) }; }
    ok(!hasBtnText, `doc ${i}: no button label in the copy`);
    ok(!hasLang, `doc ${i}: no generated language label leaked into the copy`, JSON.stringify(clip.slice(0,120)));
    ok(missing.length === 0, `doc ${i}: every content word preserved`, JSON.stringify(missing.slice(0, 4)));
    ok(errors.length === 0, `doc ${i}: no page errors`, JSON.stringify(errors.slice(0, 1)));
    await close();
}
ok(leakLang === 0, 'across all docs: zero language-label leakage', 'n=' + leakLang);
ok(leakBtn === 0, 'across all docs: zero button-label leakage', 'n=' + leakBtn);
ok(missingWord === 0, 'across all docs: zero word loss', 'n=' + missingWord + ' worst=' + JSON.stringify(worst));
console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
