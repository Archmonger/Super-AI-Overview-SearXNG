/* Edit a sent message: hover the user's bubble, click the pencil, fix the
   wording, Enter. The thread rebuilds from that point and re-answers.
   Client-side only -- it reuses the stream and auxiliary-search routes, so
   there is no new endpoint and nothing to invalidate on the server. */
import fs from 'fs';
const T = 'live.py';
const F = (n) => fs.readFileSync('thparts/' + n, 'utf8').replace(/\s+$/, '\n');
let S = fs.readFileSync(T, 'utf8');
function sub(a, b, label, expected = 1) {
    const c = S.split(a).length - 1;
    if (c !== expected) { console.log('FAIL [' + label + '] matched ' + c + 'x, expected ' + expected); process.exit(1); }
    S = S.split(a).join(b); console.log('ok ' + label);
}

/* ---- 1. every user bubble is built in one place -------------------------- */
/* handleAction appended a bare <span class="sxng-user-msg">. The bubble now
   lives inside a flex row with a pencil beside it, and the row records which
   conversation turn it is: the mapping cannot be recovered by counting later,
   because the initial query's bubble is never rendered. */
sub(`                                const userMsg = document.createElement('span');
                                userMsg.className = 'sxng-user-msg';
                                userMsg.textContent = val;
                                data.appendChild(userMsg);
                                const clr = document.createElement('div');
                                clr.style.clear = 'both';
                                data.appendChild(clr);`,
    `                                /* conversation.turns was already pushed above, so the new
                                   turn's index is its length minus one. Recorded at creation
                                   because nothing downstream can recompute it: the opening
                                   question gets no bubble, so "Nth bubble" is not "Nth user
                                   turn", and a verbatim repeat of the opening question moves
                                   the offset again. */
                                appendUserBubble(val, conversation.turns.length - 1);`,
    'bubble/single-constructor');

/* ---- 2. one owner for the markdown block wrapper ------------------------- */
/* renderCached wrapped each markdown block in .sxng-md-blk by hand, because
   block spacing lives on .sxng-md-blk SIBLING rules and a single wrapper around
   the whole answer leaves headings short of their top air. submitEdit has to
   re-render stored answers through exactly that shape, so the loop moves into
   appendAnswerBlocks and renderCached calls it. Left duplicated, a rebuilt
   thread would be a THIRD rendering path for one thread -- and the third is the
   one that drifts. */
sub(`                            // Wrap every block the same way the live stream does.
                            // Block spacing lives on .sxng-md-blk sibling rules, so
                            // matching that shape is what makes a reloaded answer
                            // lay out identically to a freshly streamed one -- a
                            // single wrapper around the whole answer leaves the
                            // headings short of their top air. Snapshot the child
                            // list first: appending moves a node out of the fragment.
                            const frag = renderMarkdown(ans, urls);
                            Array.from(frag.childNodes).forEach(node => {
                                if (node.classList && node.classList.contains('sxng-md-blk')) {
                                    data.appendChild(node);
                                    return;
                                }
                                const holder = document.createElement('div');
                                holder.className = 'sxng-md-blk';
                                holder.appendChild(node);
                                data.appendChild(holder);
                            });`,
    `                            /* Through the same builder a rebuilt thread uses, so a stored
                               answer, a streamed one and an edited one cannot drift apart. */
                            appendAnswerBlocks(ans);`,
    'blocks/single-owner');

/* ---- 3. the initial answer's sources must be restorable ------------------ */
/* Editing a mid-thread turn resets the citation lists to what the FIRST answer
   had. That is only possible if it was snapshotted: `urls` and `sources` are
   mutated in place by every follow-up, so by the third turn the original
   metadata is gone. originalSources already existed for btn-regen; the source
   METADATA needed the same treatment and had been left behind. */
sub(`        originalSources: [...urls],`,
    `        originalSources: [...urls],
        /* Same reason, different list: a follow-up concatenates fresh per-source
           metadata onto \`sources\`, so the set the first answer cited is not
           recoverable later. Without this snapshot an edited turn would
           re-answer with truncated metadata and every badge would resolve
           against the wrong source. */
        originalSourceMeta: (typeof sources !== 'undefined' && Array.isArray(sources))
            ? [...sources] : [],`,
    'conversation/source-snapshot');

/* ---- 4. the history formatter is shared, and streams mark themselves busy - */
/* handleAction built the Q:/A: history inline; submitEdit needs the identical
   string. Two formatters means the model sees a differently shaped
   conversation depending on which control was used. The join is copied rather
   than "fixed" -- see the note in edit_js.txt. */
sub(`                            const currentText = conversation.turns.slice(0, -1).slice(-6)
                                .map(t => (t.role === 'user' ? 'Q' : 'A') + ': ' + t.content)
                                .join('\\\\n\\\\n');`,
    `                            const currentText = historyText(conversation.turns);`,
    'history/shared-formatter');

/* The busy marker .sxng-busy is what hides the pencil while an answer is being
   drawn. Set at the single point a stream commits to running (past the
   re-entrancy guard) and cleared in finally, which every exit path reaches --
   including the early returns, which is why it is not keyed off .sxng-cursor,
   that several error paths remove by hand. */
sub(`        isStreaming = true;
        try {`,
    `        isStreaming = true;
        if (data && data.classList) data.classList.add('sxng-busy');
        try {`,
    'busy/mark-start');

sub(`        } finally {
            isStreaming = false;`,
    `        } finally {
            isStreaming = false;
            if (data && data.classList) data.classList.remove('sxng-busy');`,
    'busy/clear-finally');

/* ---- 5. the feature itself ------------------------------------------------ */
/* Appended to the end of INTERACTIVE_JS rather than spliced among the handlers
   it collaborates with: everything it needs (footer, updateState, conversation,
   isStreaming, urls, sources, synthesizeQuery, renderMarkdown) is declared
   earlier in the same IIFE scope, and function declarations hoist. A splice in
   the middle of that block would still work, but an anchor at the tail is the
   one that cannot land inside the wrong handler and still produce valid JS. */
sub(`                        input.addEventListener('focus', () => {
                            setTimeout(() => {
                                input.scrollIntoView({behavior: 'smooth', block: 'center'});
                            }, 300);
                        });
`,
    `                        input.addEventListener('focus', () => {
                            setTimeout(() => {
                                input.scrollIntoView({behavior: 'smooth', block: 'center'});
                            }, 300);
                        });

` + F('edit_js.txt'),
    'edit/js-appended');

/* ---- 6. CSS: rules, then the three palette blocks ----------------------- */
sub(`                        /* ------------------------------------------------------------------
                           Reasoning disclosure (the "thinking" region)`,
    F('edit_css.txt') + `
                        /* ------------------------------------------------------------------
                           Reasoning disclosure (the "thinking" region)`, 'css/rules');

/* The three palettes share values but not indentation (theme-auto is nested
   inside @media), so insert after the located line and reuse the indentation
   actually found rather than retyping it. --sxng-user-fg is the anchor: it is
   the token the edit textarea's text colour falls back to, so the two cannot
   be tuned apart by accident. */
function insertPalette(anchor, label) {
    /* The anchor carries its own newline: without it the 32-space theme-auto
       line contains the 28-space dark line as a substring and both "match". */
    const needle = '\n' + anchor;
    const at = S.indexOf(needle);
    if (at < 0 || S.indexOf(needle, at + 1) >= 0) {
        console.log('FAIL [' + label + '] anchor not unique: ' + JSON.stringify(anchor)); process.exit(1);
    }
    const lineStart = at + 1;
    const lineEnd = S.indexOf('\n', lineStart);
    const indent = (S.slice(lineStart, lineEnd).match(/^ */) || [''])[0];
    const frag = F('pal_light_edit.txt').replace(/^ {24}/gm, indent);
    S = S.slice(0, lineEnd + 1) + frag + S.slice(lineEnd + 1);
    console.log('ok ' + label + ' (indent ' + indent.length + ')');
}
insertPalette('                            --sxng-user-fg: var(--color-base-font, #333);', 'css/palette-light');
insertPalette('                            --sxng-user-fg: #dfe4f2;', 'css/palette-dark');
insertPalette('                                --sxng-user-fg: #dfe4f2;', 'css/palette-auto');

/* ---- 7. post-conditions --------------------------------------------------- */
/* Each of these must hold in the finished artifact. A splice that lands in the
   wrong scope still produces valid Python and valid JS, so the only defence is
   to assert on the result -- an absent feature otherwise surfaces first in a
   browser. */
const counts = [
    ['function appendUserBubble(text, stampTurn) {', 1],
    ['appendUserBubble(val, conversation.turns.length - 1)', 1],
    ['appendUserBubble(turn.content, i)', 1],
    ['function appendAnswerBlocks(', 1],
    ['appendAnswerBlocks(ans);', 1],
    ['appendAnswerBlocks(turn.content);', 1],
    ['function renderThread(turns) {', 1],
    ['function beginEdit(row) {', 1],
    ['async function submitEdit(row, turnIndex, draft) {', 1],
    ['const historyText = (turns) =>', 1],
    ['historyText(conversation.turns)', 1],
    ["classList.add('sxng-busy')", 1],
    ["classList.remove('sxng-busy')", 1],
    ['data.addEventListener(\'click\', (evt) => {', 1],
    ['.sxng-user-msg-row:hover .sxng-user-msg-edit', 1],
    ['.sxng-user-msg-row.sxng-editing .sxng-user-msg-edit', 1],
    ['--sxng-edit-font:', 3],
    ['originalSourceMeta: (typeof sources', 1],
    /* The pencil owns its styling: one class, and NOT the action row's. Carrying
       .sxng-btn would import an 18px icon, a background tint and a 1px lift that
       this control is specified not to have -- and fighting them off would be a
       specificity contest against .sxng-btn:hover rather than a plain rule. */
    ["btn.className = 'sxng-user-msg-edit';", 1],
    /* Its icon is larger than the action row's 18px, permanently. */
    ['.sxng-user-msg-edit svg { width: 22px; height: 22px; fill: currentColor; }', 1],
    ['--sxng-edit-hover-font:', 3],
    /* DOM order IS visual order (the row is flex-end), so the button going in
       first is what puts it on the left. Asserted as a pair because appending
       them in the other order produces an identical-looking file and a pencil
       on the wrong side. */
    ['row.appendChild(btn);\n                            row.appendChild(bubble);', 1],
    /* renderCached's hand-written loop must be GONE, not merely duplicated: if
       the substitution had silently no-opped there would be two renderMarkdown
       callers of `ans` and two block wrappers, and the drift this exists to
       prevent would be back with a passing build. */
    ['renderMarkdown(ans, urls)', 0],
    ['const frag = renderMarkdown(answerText, urls);', 1],
];
/* The row rule, read as a block rather than as a substring. `align-items: center`
   appears a dozen times across this stylesheet, so counting it proves nothing;
   what must be true is that THIS rule centres and that the button carries no
   hand-tuned vertical margin to undo it. That margin was the source of the
   top-heavy spacing, and a bare count would not notice it creeping back. */
{
    /* Anchored to line start: '#sxng-stream-data.sxng-busy .sxng-user-msg-edit {'
       CONTAINS '.sxng-user-msg-edit {' as a substring, so a bare indexOf extracts
       the wrong rule and the declarations then tested belong to something else --
       a check that passes or fails for reasons unrelated to the truth. Returning
       the declaration text keeps the caller out of index arithmetic entirely. */
    const ruleBody = (sel) => {
        const m = new RegExp('(?:^|\n)[ \t]*' + sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '[ \t]*\\{').exec(S);
        if (!m) return null;
        const open = m.index + m[0].lastIndexOf('{');
        const close = S.indexOf('}', open);
        return close < 0 ? null : S.slice(open + 1, close);
    };
    const die = (msg) => { console.log('FAIL post-check: ' + msg); process.exit(1); };
    /* Comments stripped before any declaration is tested: these rules carry
       prose that MENTIONS margin-top, background and translateY while explaining
       their absence, and a check that read the commentary would fail on the
       explanation instead of on the CSS. */
    const decls = (body) => body.replace(/\/\*[\s\S]*?\*\//g, '');

    const row = decls(ruleBody('.sxng-user-msg-row') ?? die('the .sxng-user-msg-row rule is missing'));
    if (!/align-items:\s*center;/.test(row)) {
        die('.sxng-user-msg-row must centre its children so the pencil sits on the bubble\'s vertical centre');
    }
    if (/margin-top/.test(row)) {
        die('a margin-top on .sxng-user-msg-row reintroduces the top-heavy spacing centring removed');
    }

    const btn = decls(ruleBody('.sxng-user-msg-edit') ?? die('the .sxng-user-msg-edit rule is missing'));
    if (/margin-top/.test(btn)) {
        die('margin-top on .sxng-user-msg-edit undoes the vertical centring (extra space above the pencil)');
    }

    /* Hover is colour-only: a background or a transform here re-adds the tint and
       the lift the design explicitly dropped. */
    const hov = decls(ruleBody('.sxng-user-msg-edit:hover') ?? die('the pencil has no :hover rule, so its colour would not change on hover'));
    for (const banned of ['background', 'transform', 'translate']) {
        if (hov.includes(banned)) die('pencil :hover must change colour only, found ' + banned);
    }
    /* Require a real colour declaration. The lookbehind-ish class keeps
       `background-color:` from satisfying it (a hyphen is not a line break), so
       the check cannot be met by a shorthand that is not a colour change. */
    if (!/(?:\n|[;{])[ \t]*color\s*:/.test(hov)) {
        die('pencil :hover changes no colour, which is the only hover feedback it should have');
    }
}
for (const [needle, want] of counts) {
    const c = S.split(needle).length - 1;
    if (c !== want) { console.log('FAIL post-check: ' + JSON.stringify(needle) + ' appears ' + c + 'x, expected ' + want); process.exit(1); }
}
/* The old hand-built bubbles must be GONE, in both places. A half-applied
   substitution would leave a second bubble constructor that no test would
   notice until someone reloaded a shared thread. */
for (const gone of [
    "u.className = 'sxng-user-msg';",
    "userMsg.className = 'sxng-user-msg';",
]) {
    if (S.includes(gone)) { console.log('FAIL post-check: stale bubble builder still present: ' + gone); process.exit(1); }
}
/* The .sxng-editing class lives on the ROW only. A bubble-keyed variant would
   silently fail to hide the pencil, since the pencil is the bubble's sibling. */
if (/\.sxng-user-msg\.sxng-editing/.test(S)) {
    console.log('FAIL post-check: .sxng-editing keyed on the bubble cannot reach the pencil (it is a sibling)');
    process.exit(1);
}
/* apply.mjs deletes the URL-hash conversation feature and asserts no reference
   survives -- but it runs BEFORE this applier, so its check structurally cannot
   see code added here. Caught exactly this way once: submitEdit called the
   deleted updateState(), which threw ReferenceError in the browser and left the
   thread half-rebuilt. Re-checking here is the only thing that closes that gap. */
for (const goneRef of ['updateState', 'url_state', '__URL_STATE__']) {
    if (S.includes(goneRef)) {
        console.log('FAIL post-check: reference to the removed URL-hash feature: ' + goneRef
            + ' (apply.mjs deletes it, and it runs before this applier)');
        process.exit(1);
    }
}

fs.writeFileSync(T, S);
console.log('edit: applied');
