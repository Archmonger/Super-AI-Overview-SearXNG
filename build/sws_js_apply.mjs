/* Client half of self-directed web search: the research-span machine.

   The JS lives in thparts/sws_js_state.txt, not in a template literal here. It
   was inline before, and nested template literals ate the backslash in the two
   indexOf('\n') calls -- the escape was consumed at build time, the generated
   file got a literal newline inside a string, and the syntax error only showed
   up once a browser parsed the widget. Fragments keep the shipped text
   character-for-character.

   The disclosure reuses .sxng-reasoning wholesale, which is not laziness: that
   class is already excluded from the "Copy answer" walker and from what is
   pushed into conversation.turns, so research furniture cannot leak into either,
   and it inherits the shimmer, the dot and the duration stamp for free. */
import fs from 'fs';

const FILE = 'live.py';
let src = fs.readFileSync(FILE, 'utf8');

function mustReplace(text, a, b, label) {
    const n = text.split(a).length - 1;
    if (n !== 1) {
        console.error(`FAIL [${label}] anchor matched ${n} times, expected 1`);
        process.exit(1);
    }
    return text.replace(a, b);
}

/* The reasoning machine's own delimiters, lifted out of the reader so the
   research machine can compare marker positions against them. Read from source
   rather than written here: two machines sharing one buffer have to agree on what
   the other's delimiters look like, and a copy that goes stale makes them start
   eating each other's content -- which surfaces as an answer that randomly loses
   its thinking block, in one chunk arrangement and not another. */
const thinkOpen = /const openIdx = streamBuffer\.indexOf\('([^']+)'\);/.exec(src);
const thinkClose = /const closeIdx = streamBuffer\.indexOf\('([^']+)'\);/.exec(src);
if (!thinkOpen || !thinkClose) {
    console.error('FAIL [think tokens] could not recover the reasoning markers');
    process.exit(1);
}

/* ---- 1. state + machine, injected next to the reasoning state ---- */
let state = fs.readFileSync('thparts/sws_js_state.txt', 'utf8').replace(/\n+$/, '');
state = state.split('__T_OPEN__').join(JSON.stringify(thinkOpen[1]));
state = state.split('__T_CLOSE__').join(JSON.stringify(thinkClose[1]));

src = mustReplace(src,
    '            let isThinking = false, thoughtDiv = null;',
    `            let isThinking = false, thoughtDiv = null;\n${state}`, 'state+machine');

/* ---- 2. server-minted markers, so JS and Python cannot drift ---- */
/* Substituted with json.dumps and left unquoted in the template, like every
   other placeholder in this chain: a quoted placeholder plus a quoting injector
   yields "\"token\"", a SyntaxError in the middle of the widget that kills the
   whole script tag rather than just this feature. */
src = mustReplace(src,
    '    let urls = __JS_URLS__;',
    `    let urls = __JS_URLS__;
    /* Emitted by the server rather than written out here: these must match the
       Python constants byte for byte, and a literal typed in two languages is a
       literal that drifts the first time one side is edited. */
    const RSX_OPEN = __RESEARCH_OPEN__;
    const RSX_CLOSE = __RESEARCH_CLOSE__;`, 'marker constants');

src = mustReplace(src,
    '                .replace("__JS_SOURCES__", js_sources) \\',
    `                .replace("__JS_SOURCES__", js_sources) \\
                .replace("__RESEARCH_OPEN__", json.dumps(RESEARCH_OPEN_TOKEN)) \\
                .replace("__RESEARCH_CLOSE__", json.dumps(RESEARCH_CLOSE_TOKEN)) \\`, 'payload replace');

/* ---- 3. compose the two machines ----
   Each scanner owns the text up to its own marker, so a buffer is finished only by
   running both until nothing shrinks. base.py owns the loop (drainStream) and the
   reasoning machine; this installs the research scanner into the loop, and the two
   holds the flush sites need so a half-delimiter is never written.

   Arbitration lives in the research scanner alone (see thparts/sws_js_state.txt),
   not symmetrically in the reasoning machine: the drain calls the research scanner
   first on every pass, so the reasoning machine never sees a buffer whose earliest
   marker is a research one. A mirrored rule there was measured dead -- deleting it
   left the whole suite, boundary sweep included, green -- and an untestable branch
   at a parsing boundary is a liability, not a safety net. If the two calls in
   drainStream are ever reordered, the rule belongs there, where the ordering lives;
   the post-check below asserts the ordering so a silent reorder cannot happen.

   What this replaces: each machine was called a fixed number of times in a fixed
   order, each deferring against whichever marker the OTHER machine was expected to
   want next. When a buffer held the other one -- a closing tag while the comparison
   was made against an opening -- both deferred, nothing shrank, and the leftover was
   appended to the answer verbatim. That is the reported bug. */
src = mustReplace(src,
    '                    /* RESEARCH-DRAIN-STEP */',
    '                    consumeResearchSpans();', 'drain step');

/* ---- 4. end of stream: the research half of the partial strip ----
   base.py owns the loop; this supplies the research delimiter's half of the length
   it holds back. A stream that stops mid-delimiter would otherwise print
   "[[sxng_res" to the visitor.

   There is deliberately no drain call and no scrub on that path -- no "drop any
   marker left in the buffer", and no special case for a span opened and never
   closed. All three were added as safety, and all three were deleted after mutation
   showed them unreachable: processQueue is the only writer to the buffer and it
   drains on every frame, so only the held trailing run can remain, and the scanner
   has already moved an abandoned span's body out to the disclosure. Deleting any of
   them left every suite green, which is how they were shown to be theatre rather
   than coverage. */
src = mustReplace(src,
    '                                              /* RESEARCH-PARTIAL-LEN */ 0);',
    '                                              rsxPartialTail(streamBuffer));',
    'end-of-stream hold');

/* ---- 5. the mid-stream flush guard ----
   After the drain, immediately before the write. Both holds keep a delimiter that
   straddles a read out of the answer, and !isResearching keeps the residue of a
   span that is still open -- which is span body, not prose. */
const flushOld = `                if (streamBuffer.length > 0 && !thPartialTail(streamBuffer)) {
                    if (isThinking && thoughtDiv) {`;
const flushNew = `                if (streamBuffer.length > 0 && !thPartialTail(streamBuffer)
                        && !rsxPartialTail(streamBuffer) && !isResearching) {
                    /* !isResearching: the residue here is what the scanner held back
                       because it might still grow into the closer. It belongs in
                       neither the answer nor the disclosure body. */
                    if (isThinking && thoughtDiv) {`;
const flushHits = src.split(flushOld).length - 1;
if (flushHits !== 1) {
    console.error(`FAIL [flush guard] expected 1 flush site, found ${flushHits}`);
    process.exit(1);
}
src = src.split(flushOld).join(flushNew);

/* ---- 6. tell the server what is already cited ----
   Without this the server's de-duplication set is always empty, so a searched
   source the page already lists is added a second time under a new number -- the
   same document cited as both [3] and [14], each with its own pill. Bounded
   because it rides along on every follow-up request. */
src = mustReplace(src,
    '            const bodyObj = { q: finalQ, lang: lang_init, context: ctx, tk: tk_init__STREAM_BODY__ };',
    `            const bodyObj = { q: finalQ, lang: lang_init, context: ctx, tk: tk_init__STREAM_BODY__,
                                urls: (urls || []).filter(function (x) { return typeof x === 'string' && x; }).slice(0, 200) };`,
    'send cited urls');

fs.writeFileSync(FILE, src);

/* ---- post-checks ----
   A splice that lands in the wrong scope is valid Python and valid JS that simply
   never runs, so the composition is asserted rather than trusted. Two of these
   checks assert an ABSENCE, and that is deliberate: the mirrored defer in the
   reasoning machine, and a second drain at end of stream, were both added as
   safety, measured unreachable by mutation (deleting each left the whole suite,
   boundary sweep included, green), and removed. Dead code at a parsing boundary
   reads as coverage and earns none. What replaces them is the invariant that made
   them dead -- so a future reorder that voids the invariant fails here rather than
   silently reintroducing the stall. */
const bad = [];
const count = (re) => (src.match(re) || []).length;

if (count(/const consumeReasoningSpans = \(\) => \{/g) !== 1) {
    bad.push('consumeReasoningSpans is not defined exactly once');
}
if (count(/const drainStream = \(\) => \{/g) !== 1) {
    bad.push('drainStream is not defined exactly once');
}
/* Exactly one drain. processQueue is the only path that appends to streamBuffer,
   and it always drains, so no second caller can find anything left to do. */
if (count(/drainStream\(\);/g) !== 1) {
    bad.push('drainStream is called ' + count(/drainStream\(\);/g) + 'x, expected 1 (processQueue only)');
}
/* THE INVARIANT: the research scanner runs before the reasoning machine on every
   pass. That ordering is what lets arbitration live in one machine only. Swap the
   two lines and the reasoning machine can flush a span as prose -- so it is
   asserted here, not left to a comment. */
if (!/for \(let sxngPass = 0; sxngPass < 200; sxngPass\+\+\) \{\n\s*const sxngBefore = streamBuffer\.length;\n\s*consumeResearchSpans\(\);\n\s*consumeReasoningSpans\(\);\n\s*if \(streamBuffer\.length === sxngBefore\) break;\n\s*\}/.test(src)) {
    bad.push('drainStream does not run the research scanner before the reasoning machine, to a fixed point');
}
if (count(/if \(thNext < rsxNext\) return;/g) !== 1) {
    bad.push('the research scanner does not defer to an earlier reasoning marker '
        + '(count ' + count(/if \(thNext < rsxNext\) return;/g) + ', expected 1)');
}
if (count(/if \(rsxNext < thNext\) return;/g) !== 0) {
    bad.push('the reasoning machine carries a mirrored defer, which is unreachable '
        + 'while drainStream orders the research scanner first -- delete it, or move '
        + 'arbitration into drainStream where the ordering lives');
}
/* Neither machine may bail out of the whole scanner over a held delimiter: holding
   is the flush's job, and stalling the scan starves the other machine -- which is
   how a finished span survived to be printed. */
if (count(/if \(holdNow && !isResearching\) return;/g) !== 0) {
    bad.push('the research scanner still bails out of the scan on a held delimiter');
}
if (count(/if \(streamBuffer\.match\(\/<\/\?\(\?:t\(/g) !== 0) {
    bad.push('processQueue still returns before the machines on a partial tag');
}
/* Both flushes hold a delimiter that could still grow, and the mid-stream one skips
   the residue of an open span. */
if (!/if \(streamBuffer\.length > 0 && !thPartialTail\(streamBuffer\)\n\s*&& !rsxPartialTail\(streamBuffer\) && !isResearching\) \{/.test(src)) {
    bad.push('the mid-stream flush does not hold partial delimiters and an open span');
}
if (!/const sxngHold = Math\.max\(thPartialTail\(streamBuffer\),\s*rsxPartialTail\(streamBuffer\)\);/.test(src)) {
    bad.push('the end of stream does not strip held partials of both machines');
}
/* The residue must be cleared: a frame callback can still be queued when the stream
   ends, and processQueue would otherwise run over text already written. */
if (!/collectedResponse \+= streamBuffer;\n\s*\}\n\s*\/\*(?:[^*]|\*(?!\/))*\*\/\s*streamBuffer = '';\n\s*\}\n\s*\}/.test(src)) {
    bad.push('the end-of-stream flush does not clear streamBuffer');
}

console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK');
if (bad.length) process.exit(1);
console.log('sws_js_apply: client research machine applied');
