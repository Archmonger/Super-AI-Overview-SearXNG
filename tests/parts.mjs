import fs from 'fs';
/* Which artifact to grade. Defaults to the committed ai_answers.py at the repo
   root -- the file the container actually runs. Override with SXA_PLUGIN to test
   a candidate build before promoting it. */
const PLUGIN_PATH = process.env.SXA_PLUGIN
    || new URL('../ai_answers.py', import.meta.url).pathname;
const src = fs.readFileSync(PLUGIN_PATH, 'utf8');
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
    ] } = {}) {
    const b64 = Buffer.from(context, 'utf8').toString('base64');
    const raw = pyStr("html_payload = f'''", "\n            '''");
    const JS = TPL.replace('__IS_INTERACTIVE__', 'true').replace('__JS_Q__', safeJson(q)).replace('__JS_LANG__', safeJson('en'))
        .replace('__JS_URLS__', safeJson(urls))
        .replace('__JS_SOURCES__', safeJson(sources)).replace('__B64_CONTEXT__', safeJson(b64))
        .replace('__TK__', safeJson(tk)).replace('__SCRIPT_ROOT__', safeJson(root))
        .replace('__CITATION_HELPER_JS__', HELPER).replace('__HIDE_NATIVE_JS__', '')
        .replace('__INTERACTIVE_JS_INIT__', IJS)
        .replace('__STREAM_FN_SIG__', 'async function startStream(overrideQ = null, prevAnswer = null, auxContext = null)')
        .replace('__STREAM_Q__', 'overrideQ || q_init').replace('__STREAM_BODY__', ', prev_answer: prevAnswer')
        .replace('__INTERACTIVE_JS_COMPLETE__', "footer.style.display = 'flex';");
    return raw.replace(/\{\{/g, '\u0001').replace(/\}\}/g, '\u0002').split('{interactive_css}').join(ICSS)
        .split('{interactive_html}').join(IHTML).split('{collapsed_class}').join(collapsed ? 'sxng-collapsed' : '')
        .split('{js_code}').join(JS).replace(/\u0001/g, '{').replace(/\u0002/g, '}');
}
