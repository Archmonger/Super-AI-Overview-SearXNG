import fs from 'fs';
import path from 'path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

/* The package is the source of truth. Python modules and their standalone assets
   are read in a fixed order and joined into one text, so source assertions see
   exactly what ships while the code itself lives in readable files. */
/* SXA_PKG accepts either spelling without complaint: a checkout root
   containing super_ai_overview/ -- the value CONTRIBUTING.md documents -- or
   the package directory itself. Normalizing here keeps both working; treating
   a bare root as the package dir ENOENTs on <root>/__init__.py at import,
   before a single assertion runs. */
function resolvePkgDir(raw) {
    if (!raw) return fileURLToPath(new URL('../super_ai_overview/', import.meta.url));
    const base = path.resolve(raw);
    const nested = path.join(base, 'super_ai_overview');
    return fs.existsSync(path.join(nested, '__init__.py')) ? nested : base;
}
const PKG_DIR = resolvePkgDir(process.env.SXA_PKG);
const readPackageFile = (file) => fs.readFileSync(path.join(PKG_DIR, file), 'utf8');
const FILES = [
    '__init__.py', 'constants.py', 'http.py', 'research.py', 'cache.py',
    'reasoning.py', 'config.py', 'preferences.py', 'routes.py', 'search.py',
    'plugin.py', 'schema.sql', 'assets/__init__.py', 'assets/card.css',
    'assets/card.html', 'assets/interactive.css', 'assets/interactive.html',
    'assets/citation_helper.js', 'assets/interactive.js', 'assets/frontend.js',
    'assets/hide_native.js', 'assets/stream_body.js',
];
export const SRC = FILES.map(readPackageFile).join('\n');
const src = SRC;
const readAsset = (name) => fs.readFileSync(path.join(PKG_DIR, 'assets', name), 'utf8');
const CARD_CSS = readAsset('card.css');
const CARD_HTML = readAsset('card.html');
export const HELPER = readAsset('citation_helper.js');
export const ICSS = readAsset('interactive.css');
export const IHTML = readAsset('interactive.html');
export const IJS = readAsset('interactive.js');
export const TPL = readAsset('frontend.js');

/* The research span delimiters, recovered from the plugin's own constants rather
   than retyped here. These are built in Python by concatenation precisely so the
   literal never appears as one token, and a suite that spelled them out would
   both duplicate the definition and drift the moment the server changes them. */
const tok = (name) => {
    const m = new RegExp(name + String.raw`\s*=\s*(['"])\[\[\1 \+ (['"])([^'"]+)\2 \+ \1\]\]\1`).exec(src);
    if (!m) throw new Error('missing ' + name);
    return '[[' + m[3] + ']]';
};
export const RESEARCH_OPEN = tok('RESEARCH_OPEN_TOKEN');
export const RESEARCH_CLOSE = tok('RESEARCH_CLOSE_TOKEN');

/* The reasoning markers the reader looks for, recovered the same way rather than
   hardcoded. A suite that types them is testing its own memory: if the plugin's
   token ever differs from the test's, the reasoning machine is simply never
   entered, and every reasoning assertion then fails as a mystery instead of as a
   visible mismatch. */
const thinkM = /const openIdx = streamBuffer\.indexOf\('([^']+)'\);\s*\n\s*const closeIdx = streamBuffer\.indexOf\('([^']+)'\);/.exec(src);
if (!thinkM) throw new Error('missing reasoning markers');
export const THINK_OPEN = thinkM[1];
export const THINK_CLOSE = thinkM[2];
/* Defaults mirror what post_search actually injects: urls is a list of plain
   strings, sources a parallel list of {u,t,s,f}. Passing objects here used to
   make citations render "[object Object]" while the assertions still passed,
   so the shapes below are the contract, not a convenience. */
/* Mirror of the plugin's own safe_json (post_search). Production never
   hands raw JSON to the template: it escapes <, > and & to \u escapes so a
   title or snippet containing "</script>" cannot close the script element and
   execute. A harness that skips this generates a page the server is incapable
   of producing, which turns every XSS assertion into a test of the harness. */
const safeJson = (x) => JSON.stringify(x)
    .replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026');

export function cardHtml({ collapsed = true, context = '', q = 'capital cities', tk = 'k', root = '',
    /* The base64 context to inject verbatim at __B64_CONTEXT__. Null (the
       default) derives it from `context`, the way production's caller does;
       an explicit value wins, so a suite can drive the page's context without
       round-tripping through the encoder. */
    b64 = null,
    urls = [
        'https://en.wikipedia.org/wiki/Paris',
        'https://www.france.fr/en/paris',
        'https://very.long.subdomain.example-for-truncation-testing.co.uk/depth/page?x=1',
    ],
    sources = [
        { u: 'https://en.wikipedia.org/wiki/Paris', t: 'Paris - Wikipedia', s: 'Paris is the capital and most populous city in France, with a population of 2.1 million in 2024.', f: '/favicon_proxy?authority=en.wikipedia.org&h=aaa' },
        { u: 'https://www.france.fr/en/paris', t: 'Paris | France.fr', s: 'The City of Light: monuments, museums and the Seine.', f: '/favicon_proxy?authority=france.fr&h=bbb' },
        { u: 'https://very.long.subdomain.example-for-truncation-testing.co.uk/depth/page?x=1', t: '', s: '', f: '' },
    ],
    /* What the server injects as the reason a source list came back empty
       (post_search's _engine_failure_reason). '' is the ordinary value: engines
       reported nothing failed, which is also the shape of a cached answer. */
    citeReason = '' } = {}) {
    const b64Value = (b64 === null || b64 === undefined)
        ? Buffer.from(context, 'utf8').toString('base64')
        : b64;
    const raw = CARD_HTML;
    /* The hook the server injects at end-of-stream, read out of the source rather
       than restated here. It used to set footer.style.display directly and now
       calls the helper that does it, so the harness cannot drift from production
       by pinning an old spelling -- a hardcoded string here would exercise a path
       the shipped code no longer runs and would pass either way. */
    const COMPLETE = (/interactive_js_complete = "([^"]*)"/.exec(src) || [])[1];
    if (!COMPLETE) throw new Error('missing interactive_js_complete in the source');
    /* Template assembly: ONE literal pass, matching production's _fill_template().

       Production (search.py post_search) collects a token map and substitutes
       it in a single regex pass, so it never rescans values it has already
       injected. The callback below keeps the same fidelity: unlike a
       replacement STRING, it interprets no $&, $`, $' or $$ patterns, and a
       regex pass never rewrites text introduced by an earlier match. */
    const INJECT = [
        ['__IS_INTERACTIVE__', 'true'],
        ['__TK__', safeJson(tk)],
        ['__SCRIPT_ROOT__', safeJson(root)],
        /* Same shape production uses: the token is quoted in the helper, and
           the server substitutes a JSON string for the whole quoted literal.
           Skipping this leaves the literal "__CITE_REASON__" in the page,
           which the reason assertions would then read as a real reason.
           The token lives inside the helper blob, not the template, so it is
           substituted there first -- split/join, not .replace(), so a reason
           containing $-patterns stays literal, and one pass, so a reason
           containing the token itself is not rescanned. Production reaches
           the same bytes: it injects the helper before this substitution,
           and no other token occurs inside the helper. */
        ['__CITATION_HELPER_JS__', HELPER.split('"__CITE_REASON__"').join(safeJson(citeReason))],
        ['__HIDE_NATIVE_JS__', ''],
        ['__INTERACTIVE_JS_INIT__', IJS],
        ['__STREAM_FN_SIG__', 'async function startStream(overrideQ = null, prevAnswer = null, auxContext = null)'],
        ['__STREAM_Q__', 'overrideQ || q_init'],
        ['__STREAM_BODY__', ', prev_answer: prevAnswer'],
        ['__INTERACTIVE_JS_COMPLETE__', COMPLETE],
        ['__JS_LANG__', safeJson('en')],
        ['__JS_URLS__', safeJson(urls)],
        ['__JS_SOURCES__', safeJson(sources)],
        ['__RESEARCH_OPEN__', safeJson(RESEARCH_OPEN)],
        ['__RESEARCH_CLOSE__', safeJson(RESEARCH_CLOSE)],
        ['__B64_CONTEXT__', safeJson(b64Value)],
        ['__JS_Q__', safeJson(q)],
    ];
    const values = new Map(INJECT);
    const tokenRe = new RegExp(
        INJECT.map(([t]) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'), 'g');
    const JS = TPL.replace(tokenRe, (m) => values.get(m));
    const cardValues = new Map([
        ['__CARD_CSS__', CARD_CSS],
        ['__INTERACTIVE_CSS__', ICSS],
        ['__INTERACTIVE_HTML__', IHTML],
        ['__COLLAPSED_CLASS__', collapsed ? 'sxng-collapsed' : ''],
        ['__JS_CODE__', JS],
    ]);
    const cardTokenRe = new RegExp(
        Array.from(cardValues.keys()).map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'), 'g');
    const js = raw.replace(cardTokenRe, (m) => cardValues.get(m));
    /* Compile before anyone can assert against it. A placeholder injected into
       the widget's script in the wrong shape -- a quoted token inside quotes, say
       -- is a SyntaxError that kills the whole script tag, so every element a
       suite then looks for is simply absent and each one reads as its own small
       failure instead of the single real defect. Parsing the assembled script
       here turns that into one loud error naming the cause, in every suite,
       before a browser is launched. */
    const script = /<script>([\s\S]*?)<\/script>/.exec(js);
    if (script) {
        try { new vm.Script(script[1], { filename: 'injected-widget.js' }); }
        catch (e) { throw new Error('assembled widget script does not parse: ' + e.message); }
    }
    return js;
}
