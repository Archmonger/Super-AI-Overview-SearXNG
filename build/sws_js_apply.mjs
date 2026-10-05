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

/* ---- 3. the two call sites ----
   Called before the reasoning machine and again after it. Both orders, because
   whichever scanner runs first consumes the text up to its own marker: with a
   single fixed position, a thinking block that arrives in the same read as a
   research span gets swallowed by one of them and its disclosure never appears.
   Each machine defers to whichever marker comes first, so the pair is
   composable regardless of how the kernel happened to split the stream. */
const guardLine = '                if (streamBuffer.match(/<\\/?(?:t(?:h(?:i(?:n(?:k)?)?)?)?)?$/)) {\n                    return; \n                }\n';
/* The hold has to gate BOTH machines from outside. Inside consumeResearchSpans
   it only stopped the research scanner, so the reasoning machine went on to
   flush a half-delimiter as prose and the marker never rejoined -- the split
   delivery case failed exactly that way. Same shape as the reasoning guard
   above it: neither scanner sees a buffer that ends mid-token. */
src = mustReplace(src, guardLine,
    guardLine + `                if (rsxPartialTail(streamBuffer)) {
                    return;
                }
                consumeResearchSpans();\n`, 'call site 1');

/* After the reasoning loop, immediately before the text flush. That flush must
   skip the residue while a span is open, or a held delimiter fragment is printed
   as answer text. */
const flushOld = `                if (streamBuffer.length > 0) {
                    if (isThinking && thoughtDiv) {`;
const flushNew = `                consumeResearchSpans();
                if (streamBuffer.length > 0 && !isResearching) {
                    /* !isResearching: the residue here is what the scanner held back
                       because it might still grow into the closer. It belongs in
                       neither the answer nor the disclosure body. */
                    if (isThinking && thoughtDiv) {`;
const flushHits = src.split(flushOld).length - 1;
if (flushHits !== 2) {
    console.error(`FAIL [flush guard] expected 2 flush sites, found ${flushHits}`);
    process.exit(1);
}
src = src.split(flushOld).join(flushNew);

/* ---- 4. same hold at end of stream ----
   A stream that stops mid-delimiter would otherwise flush "[[sxng_res" to the
   visitor. Mirrors the reasoning strip on the next line, for the same reason. */
src = mustReplace(src,
    '                streamBuffer = streamBuffer.replace(/<\\/?(?:t(?:h(?:i(?:n(?:k)?)?)?)?)?$/, \'\');',
    `                streamBuffer = streamBuffer.substring(0, streamBuffer.length - rsxPartialTail(streamBuffer));
                streamBuffer = streamBuffer.replace(/<\\/?(?:t(?:h(?:i(?:n(?:k)?)?)?)?)?$/, '');`,
    'end-of-stream hold');

/* ---- 5. tell the server what is already cited ----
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
console.log('sws_js_apply: client research machine applied');
