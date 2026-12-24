import fs from 'fs';
import path from 'path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

/* The package is the source of truth. Every module is read in a fixed order and
   joined into one text, so the extraction helpers below keep working on a single
   string while the code itself lives in the modules a reader can find. */
const PKG_DIR = process.env.SXA_PKG
    || fileURLToPath(new URL('../super_ai_overview/', import.meta.url));
const FILES = [
    '__init__.py', 'constants.py', 'http.py', 'research.py', 'cache.py',
    'reasoning.py', 'config.py', 'preferences.py', 'routes.py', 'search.py',
    'plugin.py', 'assets/__init__.py', 'assets/css.py', 'assets/html.py',
    'assets/citation_helper.py', 'assets/interactive_js.py', 'assets/frontend_js.py',
];
export const SRC = FILES.map((f) => fs.readFileSync(path.join(PKG_DIR, f), 'utf8')).join('\n');
const src = SRC;
export function pyStr(marker, closer = "\n'''") {
    const a = src.indexOf(marker); if (a < 0) throw new Error('missing ' + marker);
    const s = a + marker.length; const end = src.indexOf(closer, s);
    if (end < 0) throw new Error('unterminated ' + marker); return src.slice(s, end);
}
export const HELPER = pyStr("CITATION_HELPER_JS = r'''");
export const ICSS = pyStr("INTERACTIVE_CSS = '''");
export const IHTML = pyStr("INTERACTIVE_HTML = '''");
export const IJS = pyStr("INTERACTIVE_JS = r'''");
export const TPL = pyStr('FRONTEND_JS_TEMPLATE = r"""', '\n"""');

/* The research span delimiters, recovered from the plugin's own constants rather
   than retyped here. These are built in Python by concatenation precisely so the
   literal never appears as one token, and a suite that spelled them out would
   both duplicate the definition and drift the moment the server changes them. */
const tok = (name) => {
    const m = new RegExp(name + String.raw`\s*=\s*'\[\[' \+ '([^']+)' \+ '\]\]'`).exec(src);
    if (!m) throw new Error('missing ' + name);
    return '[[' + m[1] + ']]';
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
    const b64 = Buffer.from(context, 'utf8').toString('base64');
    const raw = pyStr("html_payload = f'''", "\n            '''");
    /* The hook the server injects at end-of-stream, read out of the source rather
       than restated here. It used to set footer.style.display directly and now
       calls the helper that does it, so the harness cannot drift from production
       by pinning an old spelling -- a hardcoded string here would exercise a path
       the shipped code no longer runs and would pass either way. */
    const COMPLETE = (/interactive_js_complete = "([^"]*)"/.exec(src) || [])[1];
    if (!COMPLETE) throw new Error('missing interactive_js_complete in the source');
    const JS = TPL.replace('__IS_INTERACTIVE__', 'true').replace('__JS_Q__', safeJson(q)).replace('__JS_LANG__', safeJson('en'))
        .replace('__JS_URLS__', safeJson(urls))
        .replace('__JS_SOURCES__', safeJson(sources)).replace('__B64_CONTEXT__', safeJson(b64))
        .replace('__TK__', safeJson(tk)).replace('__SCRIPT_ROOT__', safeJson(root))
        .replace('__RESEARCH_OPEN__', safeJson(RESEARCH_OPEN))
        .replace('__RESEARCH_CLOSE__', safeJson(RESEARCH_CLOSE))
        .replace('__CITATION_HELPER_JS__', HELPER).replace('__HIDE_NATIVE_JS__', '')
        /* Same shape production uses: the token is quoted in the helper, and the
           server substitutes a JSON string for the whole quoted literal. Skipping
           this leaves the literal "__CITE_REASON__" in the page, which the reason
           assertions would then read as a real reason. */
        .replace('"__CITE_REASON__"', safeJson(citeReason))
        .replace('__INTERACTIVE_JS_INIT__', IJS)
        .replace('__STREAM_FN_SIG__', 'async function startStream(overrideQ = null, prevAnswer = null, auxContext = null)')
        .replace('__STREAM_Q__', 'overrideQ || q_init').replace('__STREAM_BODY__', ', prev_answer: prevAnswer')
        .replace('__INTERACTIVE_JS_COMPLETE__', COMPLETE);
    const js = raw.replace(/\{\{/g, '\u0001').replace(/\}\}/g, '\u0002').split('{interactive_css}').join(ICSS)
        .split('{interactive_html}').join(IHTML).split('{collapsed_class}').join(collapsed ? 'sxng-collapsed' : '')
        .split('{js_code}').join(JS).replace(/\u0001/g, '{').replace(/\u0002/g, '}');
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
