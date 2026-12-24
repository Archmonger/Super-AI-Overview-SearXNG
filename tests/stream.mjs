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
/* ------------------------------------- thematic breaks on the streamed path */
/* Why this block exists separately from the one above.

   mdcoverage.mjs already asserts that a bare `---` becomes <hr>, but it drives
   renderMarkdown() directly. The streamed path reaches that renderer only
   through commitMdLine(), and BEFORE it gets there the line has to survive the
   streamed table branch: a bare `---` has no pipes, so mdDelimiterAligns()
   parses it as a one-column delimiter row, and without the `!mdIsBreakLine`
   carve-out the line is returned as a swallowed delimiter and never becomes an
   <hr>. That carve-out was load-bearing precisely because the prompt used to
   ask for `---` between the first and second sections -- traffic through it was
   guaranteed by the prompt rather than by a test.

   The ask is gone, and a live A/B confirmed the model stopped drawing them: 3 of
   5 fresh answers carried a break before the change, 0 of 9 after (5 first
   answers plus 4 follow-ups, each a real generation -- the answer cache keys on
   query+lang only, so the comparison needed nonce'd queries to miss). That makes
   this guard rare rather than daily, which is exactly when an unexplained branch
   gets "cleaned up" -- and its absence would be visible only on the rare answer
   that does contain a break, only while streaming, and not at all on reload,
   because the one-shot renderer has its own carve-out. So the coverage belongs in
   the suite rather than in the prompt: this fails with "both breaks became <hr>"
   on every chunk size when the carve-out is removed, and passes with the real
   table intact when it is present. Chunk sizes include 1 and 1000 so a chunk
   boundary cannot decide the outcome. */
console.log('\n=== thematic breaks survive the streamed table branch ===');
const HRS = [
    'The direct answer sentence sits here and is long enough to be a paragraph.',
    '', '---', '',
    '## Key Facts', 'Some detail follows in the second section.', '',
    '| A | B |', '|---|---|', '| 1 | 2 |', '', '---', '',
    '## Third', 'Trailing text after a second break.',
].join('\n');
for (const every of [1, 3, 7, 40, 1000]) {
    const { page, errors, close } = await open('light', HRS, { every, delay: 2 });
    const done = await waitDone(page, 25000);
    ok(done, `hr chunk=${every}: stream completed`);
    const r = await page.evaluate(() => {
        const d = document.getElementById('sxng-stream-data');
        return {
            hrs: d.querySelectorAll('hr.sxng-md-hr').length,
            tables: d.querySelectorAll('table').length,
            /* A swallowed or mis-parsed break leaves its literal dashes behind,
               either in prose or as the content of a table cell. */
            leaked: (d.textContent.match(/-{3,}/g) || []).length,
            dashesAsCell: [...d.querySelectorAll('td,th')].some(c => /^-{3,}$/.test(c.textContent.trim())),
            heads: [...d.querySelectorAll('.sxng-md-h')].map(h => h.textContent.trim()),
        };
    });
    ok(r.hrs === 2, `hr chunk=${every}: both breaks became <hr>`, JSON.stringify(r));
    ok(r.tables === 1, `hr chunk=${every}: the real table survived and no dash-table appeared`,
       JSON.stringify({ tables: r.tables }));
    ok(r.leaked === 0, `hr chunk=${every}: no literal --- left in the text`, JSON.stringify({ leaked: r.leaked }));
    ok(!r.dashesAsCell, `hr chunk=${every}: --- was not swallowed as a table cell`,
       JSON.stringify({ dashesAsCell: r.dashesAsCell }));
    /* The break must not cost the blocks around it either -- a swallowed line is
       most often visible as the heading that followed it going missing. */
    ok(JSON.stringify(r.heads) === JSON.stringify(['Key Facts', 'Third']),
       `hr chunk=${every}: both headings still rendered`, JSON.stringify(r.heads));
    ok(errors.length === 0, `hr chunk=${every}: no page errors`, JSON.stringify(errors.slice(0, 2)));
    await close();
}

/* ------------------------- BUG-33: delimiter rows that fail to open a table are text */
/* Why this block exists. The streamed path used to drop every delimiter row that
   failed to open a table (cell-count mismatch against the held header, or no
   header above it) with `return`, while the one-shot path commits the same line
   as ordinary paragraph text -- mdTableStartAt() returns null there, the block
   classifier calls it 'para', and adjacent para lines merge into one div joined
   by a single space. The streamed answer therefore lost text the replayed
   answer shows, and adjacent prose lines read as one run-together word.

   The fix has two halves that this block pins together: the delimiter falls
   through and commits as text, and commitMdLine joins consecutive paragraph
   lines into the open <p> the way the one-shot merge does. Removing either
   half fails here: dropping the delimiter leaves no '|---|' in the text, and
   without the join the merged text reads "Some text|---|More text". */
console.log('\n=== mismatched/orphan table delimiters survive as text (BUG-33) ===');
const DELIM = [
    'Some text', '|---|', 'More text', '',
    '| Product | Price |', '|---|', '| Widget | 5 |',
].join('\n');
for (const every of [1, 5, 200]) {
    const { page, errors, close } = await open('light', DELIM, { every, delay: 2 });
    const done = await waitDone(page, 25000);
    ok(done, `delim chunk=${every}: stream completed`);
    const r = await page.evaluate(() => {
        const d = document.getElementById('sxng-stream-data');
        return {
            text: d.textContent.replace(/\s+/g, ' ').trim(),
            tables: d.querySelectorAll('table').length,
            hrs: d.querySelectorAll('hr.sxng-md-hr').length,
        };
    });
    /* The one-shot renderer merges the whole mismatched block into one paragraph:
       prose, delimiter and following rows as space-joined text. */
    ok(r.text.includes('Some text |---| More text'),
       `delim chunk=${every}: orphan delimiter commits as text and prose joins with it`, r.text);
    ok(r.text.includes('| Product | Price | |---| | Widget | 5 |'),
       `delim chunk=${every}: mismatched header keeps the delimiter row as text`, r.text);
    ok(r.tables === 0 && r.hrs === 0,
       `delim chunk=${every}: no spurious table or hr from a mismatched delimiter`, JSON.stringify(r));
    ok(errors.length === 0, `delim chunk=${every}: no page errors`, JSON.stringify(errors.slice(0, 2)));
    await close();
}

/* ------------------------- BUG-34/35: blockquote state across blank lines */
/* Why this block exists. Two divergences, same state: the streamed path merged
   quote lines into the last committed <blockquote> keyed off the block history
   alone, but a blank line commits nothing -- so (a) a bare ">" line appended an
   empty <p> the one-shot path skips, and (b) a blank line between two quotes
   failed to close the open blockquote and merged "> Beta" into the first one.
   The one-shot renderer (and GFM) ends the quote at the blank line and skips
   empty quote content. The streamed path now tracks quoteMayExtend across the
   lines that commit nothing, mirroring tableMayExtend. */
console.log('\n=== blockquotes: empty lines and blank-line separation (BUG-34/35) ===');
const QUOTES = [
    '> Alpha', '>', '> Beta', '',
    '> Gamma', '',
    '> Delta',
].join('\n');
for (const every of [1, 5, 200]) {
    const { page, errors, close } = await open('light', QUOTES, { every, delay: 2 });
    const done = await waitDone(page, 25000);
    ok(done, `quote chunk=${every}: stream completed`);
    const r = await page.evaluate(() => {
        const d = document.getElementById('sxng-stream-data');
        const bqs = [...d.querySelectorAll('blockquote')];
        return {
            count: bqs.length,
            psPerBq: bqs.map(b => b.querySelectorAll('p').length),
            ps: bqs.map(b => [...b.querySelectorAll('p')].map(p => p.textContent.trim())),
            emptyPs: bqs.reduce((n, b) => n + [...b.querySelectorAll('p')].filter(p => !p.textContent.trim()).length, 0),
        };
    });
    /* One-shot: "> Alpha / > / > Beta" is ONE blockquote with two paragraphs
       (the bare ">" contributes none), the blank line closes it, and "> Gamma"
       opens a second; the blank line before "> Delta" closes that one and
       "> Delta" opens a third. */
    ok(r.count === 3, `quote chunk=${every}: blank line closed the blockquote, later ">" starts a new one`,
       JSON.stringify(r.count));
    ok(JSON.stringify(r.psPerBq) === JSON.stringify([2, 1, 1]),
       `quote chunk=${every}: paragraph counts per blockquote`, JSON.stringify(r.psPerBq));
    ok(JSON.stringify(r.ps) === JSON.stringify([['Alpha', 'Beta'], ['Gamma'], ['Delta']]),
       `quote chunk=${every}: quote texts`, JSON.stringify(r.ps));
    ok(r.emptyPs === 0, `quote chunk=${every}: no empty paragraph from a bare ">" line`, JSON.stringify(r.emptyPs));
    ok(errors.length === 0, `quote chunk=${every}: no page errors`, JSON.stringify(errors.slice(0, 2)));
    await close();
}

/* ------------------------- BUG-29/30 caller side: streamed fences dedent like one-shot */
/* Why this block exists. The one-shot fence branch de-indents every body line
   by the opening fence's own indent; the streaming caller fed raw lines to
   appendCodeLine, so a fence nested under a list kept its indent while
   streaming and lost it on replay. The caller now records the opener indent
   (openFence.strip) and runs each body line through the helper's mdFenceDedent
   before appending. mdFenceClose already accepts up to three leading spaces,
   so an indented closing fence still closes. This is the end-to-end half of
   the citations repros 03/04, which can only exercise the helper API. */
console.log('\n=== streamed fence bodies de-indent and keep blank lines (BUG-29/30 caller) ===');
const FENCE = [
    'Intro text.', '',
    '  ```js',
    '',
    '  const x = 1;',
    '    indented more',
    '  ```',
    '',
    'Outro.',
].join('\n');
for (const every of [1, 5, 200]) {
    const { page, errors, close } = await open('light', FENCE, { every, delay: 2 });
    const done = await waitDone(page, 25000);
    ok(done, `fence chunk=${every}: stream completed`);
    const r = await page.evaluate(() => {
        const d = document.getElementById('sxng-stream-data');
        const codes = [...d.querySelectorAll('code.sxng-md-codeblock')];
        return {
            wraps: codes.length,
            body: codes.length ? codes[0].textContent : null,
            fencesLeaked: /```/.test(d.textContent),
        };
    });
    ok(r.wraps === 1 && !r.fencesLeaked, `fence chunk=${every}: exactly one fence, no leaked markers`, JSON.stringify(r.wraps));
    /* One-shot result for this input: the leading blank line stays as content,
       "  const x = 1;" loses exactly the opener's two-space indent, and the
       four-space line keeps its extra two. */
    ok(r.body === '\nconst x = 1;\n  indented more',
       `fence chunk=${every}: body de-indented by the opener indent, blank first line kept`,
       JSON.stringify(r.body));
    ok(errors.length === 0, `fence chunk=${every}: no page errors`, JSON.stringify(errors.slice(0, 2)));
    await close();
}

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
