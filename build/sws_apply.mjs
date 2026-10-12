/* Self-directed web search.

   Restructures stream_openai_compatible into _openai_once (one upstream round)
   plus a new generator of the original name that runs the tool loop, and splices
   the research-span state machine into the browser reader.

   Why line/anchor surgery instead of replacing the function wholesale: the SSE
   parser contains the reasoning marker yields, whose literals must not be
   reproduced here (a retyped marker is a marker that silently drifts from the
   Python constant). Every operation below either inserts new lines or rewrites a
   span located in the extracted block, and each one asserts its anchor first -- a
   missing anchor fails the build loudly rather than yielding a plugin that merely
   behaves differently. */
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

const lines = src.split('\n');
const onlyLine = (needle, label) => {
    const hits = lines.map((l, i) => [l, i]).filter(([l]) => l === needle);
    if (hits.length !== 1) {
        console.error(`FAIL [${label}] exact line matched ${hits.length} times, expected 1`);
        process.exit(1);
    }
    return hits[0][1];
};

/* ---- 1. module-level block: constants, schema, probe, search ---- */
const pyBlock = fs.readFileSync('thparts/sws_py.txt', 'utf8').replace(/\n+$/, '');
const anchorPluginName = onlyLine('PLUGIN_NAME = "Super AI Overview"', 'PLUGIN_NAME');
lines.splice(anchorPluginName, 0, ...pyBlock.split('\n'), '');
src = lines.join('\n');

/* ---- 2. configuration ---- */
const envAnchor = "        self.hide_native_answers = os.getenv('LLM_HIDE_NATIVE_ANSWERS', 'true').lower().strip() in ('true', '1', 'yes', 'on')";
const configLines = `
        # Self-directed web search. ON by default: a search answer that can pull
        # its own sources is the point of the plugin, and leaving it off meant the
        # feature existed only where someone remembered to set the variable.
        # The cost is real and bounded elsewhere -- each search is an extra
        # completion plus an engine hit, and engines are rate-limited externally --
        # so LLM_MAX_CONSECUTIVE_TOOL_CALLS and the wall-clock budget below are the
        # containment, not this flag.
        self.self_web_search = os.getenv('LLM_SELF_WEB_SEARCH_TOOL', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        try:
            _calls = int(os.getenv('LLM_MAX_CONSECUTIVE_TOOL_CALLS', WEB_SEARCH_MAX_CALLS_DEFAULT))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_MAX_CONSECUTIVE_TOOL_CALLS value. Enforcing default ({WEB_SEARCH_MAX_CALLS_DEFAULT}).")
            _calls = WEB_SEARCH_MAX_CALLS_DEFAULT
        # Clamped rather than trusted: this number multiplies completions and
        # engine hits inside a single request, and an absurd value is a typo far
        # more often than an intention.
        #
        # It counts SEARCHES EXECUTED, which is what the variable's name promises.
        # Counting rounds instead did not deliver that: a model may answer one
        # round with four parallel calls, so a setting of 2 permitted 4 searches --
        # observed live. Rounds get their own ceiling underneath this one
        # (WEB_SEARCH_MAX_ROUNDS_CAP) because calls alone cannot bound the loop: a
        # model that keeps returning already-searched queries executes nothing and
        # so never exhausts a call budget.
        self.max_search_calls = max(1, min(WEB_SEARCH_MAX_CALLS_CAP, _calls))`;
src = mustReplace(src, envAnchor, envAnchor + configLines, 'config');

/* ---- 3. route: capture the request before the context goes away ---- */
const routeAnchor = "            context_text = data.get('context', '')";
src = mustReplace(src, routeAnchor, `            # Captured now, not inside the generator: Flask leaves the request
            # context before it starts consuming a streamed response, so a search
            # attempted later has no request to read preferences from.
            # _get_current_object() unwraps the LocalProxy while it still resolves
            # -- the same call SearXNG's own SearchWithPlugins makes, done one step
            # earlier here because we are on the other side of the response boundary.
            # app is already in scope: these routes are defined inside
            # init(self, app). Captured alongside the request because search()
            # needs both to build a context once this one is gone.
            captured_app = app
            try:
                captured_request = request._get_current_object()
            except Exception:
                captured_request = None
            searched_urls = data.get('urls')
            if not isinstance(searched_urls, list):
                searched_urls = []

${routeAnchor}`, 'route capture');

/* ---- 3b. defang the two upstream yields ---- */
/* Model prose is untrusted: a prompt-injected page can steer it into emitting our
   own delimiters, which would let the answer forge or truncate a control span. */
src = mustReplace(src, '                                    yield reasoning',
    '                                    yield defang_research_tokens(reasoning)', 'defang reasoning');
src = mustReplace(src, '                                    yield content',
    '                                    yield defang_research_tokens(content)', 'defang content');

/* ---- 3c. the cache must not store research furniture ---- */
src = mustReplace(src,
    "                    cache_answer(strip_reasoning_spans(''.join(collected)),",
    "                    cache_answer(strip_research_spans(strip_reasoning_spans(''.join(collected))),",
    'cache strip');

/* ---- 4. split the generator into one round + a loop ---- */
const sigLine = '            def stream_openai_compatible():';
const tailLine = '            generator = stream_gemini if self.is_gemini else stream_openai_compatible';
const i0 = onlyLine(sigLine, 'generator signature');
const i1 = onlyLine(tailLine, 'generator tail');
if (i1 <= i0) { console.error('FAIL [generator span] inverted'); process.exit(1); }

let block = src.slice(src.indexOf(sigLine), src.indexOf(tailLine));

/* 4a. rename to the single-round helper taking the message list. */
/* tool_mode is a string, not a boolean: the final round has to keep declaring
   the tool while forbidding it. Measured against the live router, a transcript
   that still carries assistant(tool_calls) + tool results but whose request omits
   `tools` entirely returns an empty completion some of the time -- zero content,
   finish_reason stop, HTTP 200 everywhere. The user sees "No response received"
   after the plugin has already paid for four searches. */
block = mustReplace(block, sigLine, '            def _openai_once(messages, tool_out, tool_mode):', 'rename');

/* 4b. messages come from the caller now. Located, not retyped. */
const mOpen = block.indexOf('                        "messages": [');
if (mOpen === -1) { console.error('FAIL [messages] opening not found'); process.exit(1); }
const mCloseTag = '                        ],';
const mClose = block.indexOf(mCloseTag, mOpen);
if (mClose === -1) { console.error('FAIL [messages] closing not found'); process.exit(1); }
const seg = block.slice(mOpen, mClose + mCloseTag.length);
if (!seg.includes('"role": "system"') || !seg.includes('"role": "user"')) {
    console.error('FAIL [messages] unexpected body -- refusing to guess');
    process.exit(1);
}
block = block.slice(0, mOpen) + '                        "messages": messages,' + block.slice(mClose + mCloseTag.length);

/* 4c. tools on the request body. The anchor is the effort-driven body build
   installed by layer 4: it names thinking_effort, not the old show_reasoning
   boolean. Anchoring on the wrong name fails the build here rather than shipping
   a tool loop that never declares its tool -- the silent-zero-bytes failure this
   project already paid for once. */
block = mustReplace(
    block,
    '                    body.update(reasoning_request_body(self.extra_body, thinking_effort))',
    `                    body.update(reasoning_request_body(self.extra_body, thinking_effort))
                    if tool_mode:
                        body["tools"] = [WEB_SEARCH_TOOL_SCHEMA]
                        body["tool_choice"] = tool_mode`,
    'tools in body');

/* 4d. accumulate tool_call deltas. Arguments stream in fragments keyed by
   index, so they are concatenated rather than assigned -- and a single
   mis-parsed slot would silently drop a search, so malformed entries are
   skipped rather than coerced. */
const deltaAnchor = '                                content = delta.get("content")';
block = mustReplace(block, deltaAnchor, `                                tool_delta = delta.get("tool_calls")
                                if isinstance(tool_delta, list):
                                    for tc in tool_delta:
                                        if not isinstance(tc, dict):
                                            continue
                                        try:
                                            tix = int(tc.get("index", 0))
                                        except (TypeError, ValueError):
                                            tix = 0
                                        slot = tool_calls.setdefault(tix, {"id": "", "name": "", "arguments": ""})
                                        if isinstance(tc.get("id"), str) and tc["id"]:
                                            slot["id"] = tc["id"]
                                        fn = tc.get("function")
                                        if isinstance(fn, dict):
                                            if isinstance(fn.get("name"), str):
                                                slot["name"] += fn["name"]
                                            if isinstance(fn.get("arguments"), str):
                                                slot["arguments"] += fn["arguments"]

${deltaAnchor}`, 'tool delta');

/* 4e. export the accumulated calls on both exits of the parse loop: the [DONE]
   sentinel and a stream that simply ends. Inserted adjacent to existing lines so
   the reasoning-marker yields stay exactly as they are. */
/* Inserted INSIDE the [DONE] branch: a statement between an `if` header and its
   body is an IndentationError, so this sits at the body's own indent, ahead of
   the existing reasoning close. */
const doneAnchor = '                            if data_str == "[DONE]":';
block = mustReplace(block, doneAnchor, `${doneAnchor}
                                tool_out["calls"] = tool_calls`, 'export at DONE');

/* The accumulator is declared next to the parser it belongs to. */
block = mustReplace(block,
    '                    decoder = json.JSONDecoder()',
    `                    decoder = json.JSONDecoder()
                    tool_calls = {}`, 'declare accumulator');

/* Newline-prefixed on purpose: without it this matches, as a substring, the
   shallower-indented twin inside the [DONE] branch, since that line is this one
   with twelve more spaces in front of it. Substring anchors are a trap whenever
   two candidates differ only by leading whitespace. */
/* Line-array surgery, deliberately not a substring replace. The blank line above
   this anchor is not empty -- it carries trailing spaces -- so a pattern of
   "\n" + 20 spaces + the statement matches inside that whitespace run instead of
   at the line break, and the inserted statement lands at 40 columns where it
   should be 20. That is an IndentationError only at parse time, in a function
   whose syntax otherwise looks fine. Locating the line by trimmed content and
   reusing its own indent makes trailing whitespace irrelevant. */
{
    const bl = block.split('\n');
    const want = 'if in_reasoning_block:';
    const hits = bl.map((l, i) => [l, i])
        .filter(([l]) => l.trim() === want && (l.length - l.trimStart().length) === 20);
    if (hits.length !== 1) {
        console.error(`FAIL [export tail] expected 1 trailing reasoning close at indent 20, found ${hits.length}`);
        process.exit(1);
    }
    const idx = hits[0][1];
    const indent = ' '.repeat(20);
    bl.splice(idx, 0, `${indent}tool_out["calls"] = tool_calls`);
    block = bl.join('\n');
}

/* ---- 5. replace the old function body, then splice the loop in ----
   Order matters and was a bug: the loop goes between the end of the function and
   the assignment, so it must be inserted AFTER the region is rebuilt -- splicing
   it in first and then reconstructing from `before + block + after` silently
   deletes it, because that gap is precisely the slice the rebuild discards. */
/* Cut on the ORIGINAL signature, not the renamed one: the rename was applied to
   `block`, so indexOf on `src` would return -1 and slice(0,-1) would silently
   hand back nearly the whole file -- including the tail line, which is what made
   the later splice see its anchor twice. */
const onceSig = '            def _openai_once(messages, tool_out, tool_mode):';
const cutAt = src.indexOf(sigLine);
if (cutAt === -1) {
    console.error('FAIL [rebuild] original signature not found in source');
    process.exit(1);
}
if (block.indexOf(onceSig) !== 0) {
    console.error('FAIL [rebuild] block does not start with the renamed helper');
    process.exit(1);
}
const before = src.slice(0, cutAt);
const after = src.slice(src.indexOf(tailLine));
src = before + block + '\n' + after;

const loop = fs.readFileSync('thparts/sws_loop.txt', 'utf8').replace(/\n+$/, '');
src = mustReplace(src, tailLine, loop + '\n\n' + tailLine, 'loop splice');

/* ---- post-conditions ----
   Asserted rather than trusted, because every one of these failures was already
   paid for once. An accumulator-name mismatch made tool_out["calls"] permanently
   empty and the answer came back as zero bytes with a 200 from litellm, Flask and
   the browser; a leftover boolean where a tool_mode string belongs reads the same
   way, as "the model just never searches", rather than as a broken build. */
{
    const problems = [];
    if (!src.includes('slot = tool_calls.setdefault(')) problems.push('accumulator does not write to tool_calls');
    if (src.includes('slot = tool_out.setdefault(')) problems.push('accumulator writes to tool_out, which is never exported');
    if ((src.match(/tool_out\["calls"\] = tool_calls/g) || []).length !== 2) problems.push('expected exactly 2 export sites');
    if (src.includes('offer_tools')) problems.push('offer_tools survives the rename');
    if (/_openai_once\([^)]*\bFalse\b/.test(src)) problems.push('a call still passes a boolean tool_mode');
    if (!src.includes('body["tool_choice"] = tool_mode')) problems.push('tool_mode is not applied to the request body');
    if (!src.includes('FINAL_NUDGE')) problems.push('the final round has no instruction to answer');

    /* The call budget's default is written down in three places and only one of
       them is executed: the constant here, the README table, and the section
       header in docs/ENVIRONMENT.md. Raising the constant silently leaves both
       documents promising a number the plugin does not have, and a reader tunes
       the knob against a default that no longer exists. Checked against the
       ASSEMBLED file, because that is the value the container actually runs.

       Each pattern must MATCH at all: a renamed heading or a deleted table row is
       not "no disagreement", it is a guard that stopped guarding, so a blind
       guard is reported as its own failure. */
    const coded = /\bWEB_SEARCH_MAX_CALLS_DEFAULT\s*=\s*(\d+)/.exec(src);
    const capped = /\bWEB_SEARCH_MAX_CALLS_CAP\s*=\s*(\d+)/.exec(src);
    if (!coded) problems.push('WEB_SEARCH_MAX_CALLS_DEFAULT not found in the assembled plugin');
    if (!capped) problems.push('WEB_SEARCH_MAX_CALLS_CAP not found in the assembled plugin');
    if (coded && capped && +coded[1] > +capped[1]) {
        problems.push(`the default (${coded[1]}) exceeds its own cap (${capped[1]}), so it is unattainable`);
    }
    if (coded) {
        /* import.meta.url is build/sws_apply.mjs even though the applier RUNS in
           the build's temp work dir, so the docs are one level up from there --
           not from cwd, which holds only live.py and the fragments.

           Both numbers are checked, not just the default: the cap is written into
           the same two sentences ("clamped 1-6"), so it drifts the same way and is
           one field away from being the next bug. Each pattern must match at least
           once AND every match must agree -- a stale duplicate further down the
           page, or a stray line inserted above the real section, is a disagreement
           rather than an invisible extra. */
        const want = { default: coded[1], cap: capped ? capped[1] : null };
        const SITES = [
            ['../README.md', 'README.md', [
                ['default', /\|\s*`LLM_MAX_CONSECUTIVE_TOOL_CALLS`\s*\|\s*`(\d+)`\s*\|/g, 'default'],
                ['cap', /\|\s*`LLM_MAX_CONSECUTIVE_TOOL_CALLS`\s*\|\s*`\d+`\s*\|\s*[^|\n]*clamped\s+(\d+)-(\d+)/g, 'cap'],
            ]],
            ['../docs/ENVIRONMENT.md', 'docs/ENVIRONMENT.md', [
                ['default', /###\s*`LLM_MAX_CONSECUTIVE_TOOL_CALLS`\s*\n+Default\s*`(\d+)`/g, 'default'],
                ['cap', /###\s*`LLM_MAX_CONSECUTIVE_TOOL_CALLS`\s*\n+Default\s*`\d+`,\s*clamped to\s*`(\d+)\.\.(\d+)`/g, 'cap'],
            ]],
        ];
        for (const [href, label, checks] of SITES) {
            let text;
            try {
                text = fs.readFileSync(new URL(href, import.meta.url), 'utf8');
            } catch {
                problems.push(`${label} is unreadable, so the documented budget cannot be checked`);
                continue;
            }
            for (const [what, re, wantKey] of checks) {
                const found = [...text.matchAll(re)].map(m => m[what === 'cap' ? 2 : 1]);
                if (!found.length) {
                    problems.push(`${label} no longer documents the tool-call ${what} -- the guard is blind, update its pattern`);
                    continue;
                }
                const bad = found.filter(v => v !== want[wantKey]);
                if (bad.length) {
                    problems.push(`${label} documents the tool-call ${what} as ${bad.join('/')} but the code says ${want[wantKey]}`);
                }
            }
        }
    }
    if (problems.length) {
        console.error('FAIL [tool-call wiring] ' + problems.join('; '));
        process.exit(1);
    }
}

fs.writeFileSync(FILE, src);
console.log('sws_apply: server-side tool loop applied');
