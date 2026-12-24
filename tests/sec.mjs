import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { open, waitDone } from './harness.mjs';
let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };
const DANGER = /<(script|img|iframe|svg|object|embed)\b|<[a-z][^>]*\s(onerror|onload|onclick)\s*=/i;
const PROBE = () => {
    const d = document.getElementById('sxng-stream-data');
    const all = [d, ...d.querySelectorAll('*')];
    /* The pill's favicon and the copy button's icon are AUTHORED chrome, so they
       are excluded from the pattern-matching the same way -- and, crucially, the
       exclusion is not allowed to be silent: the probe returns how many of each
       it found and the caller asserts those counts. Without that, "zero
       dangerous elements" passes just as happily when the allowlist swallowed
       every image on the page as when an injected image was correctly refused. */
    const authoredIcon = (e) => !!e.closest('button.sxng-code-copy')
        || (e.tagName === 'IMG' && !!e.closest('.sxng-cite-icon'));
    return {
        html: (function(){ const c = d.cloneNode(true);
            c.querySelectorAll('button.sxng-code-copy').forEach(b => b.remove());
            c.querySelectorAll('.sxng-cite-icon').forEach(b => b.remove());
            return c.innerHTML; })(),
        text: d.textContent,
        code: d.querySelectorAll('.sxng-md-code-wrap').length,
        codeText: [...d.querySelectorAll('code.sxng-md-codeblock')].map(c => c.textContent).join('\n'),
        handlers: all.flatMap(e => [...e.attributes].filter(a => /^on[a-z]/i.test(a.name)).map(a => a.name + '=' + a.value)).slice(0, 8),
        badHref: [...d.querySelectorAll('a')].map(a => a.getAttribute('href') || '').filter(h => /^\s*(javascript|vbscript|data:text\/html)/i.test(h)),
        elDanger: [...d.querySelectorAll('script,iframe,img,svg,object,embed')].filter(e => !authoredIcon(e)).length,
        /* Positive controls, so the allowlist above is shown to be narrow. */
        allImgs: [...d.querySelectorAll('img')].map(i => i.getAttribute('src') || ''),
        pillImgs: [...d.querySelectorAll('.sxng-cite-icon img')].map(i => i.getAttribute('src') || ''),
        pills: d.querySelectorAll('.sxng-cite').length,
    };
};
/* The payloads, plus a real citation: an answer that cites AND is attacked is
   the shape the boundary actually has to hold. Without the [1] no pill is
   rendered inside the answer region at all, and every assertion below about
   images would be a test of nothing. */
const XSS = '## Head\n```\n<script>alert(1)<\/script>\n<img src=x onerror=alert(2)>\n[evil](javascript:alert(3))\n<svg onload=alert(4)>\n<iframe src="https://e"></iframe>\n```\nafter [1]';
for (const theme of ['light', 'dark']) {
    const { page, errors, close } = await open(theme, XSS, { every: 7, delay: 3, favicons: true });
    ok(await waitDone(page, 25000, 1), theme + ' xss fence: completed');
    const r = await page.evaluate(PROBE);
    ok(r.code === 1, theme + ' xss fence: block built', 'code=' + r.code);
    /* The control first: if the pill never rendered, "no dangerous elements"
       would be true only because the region was empty. */
    ok(r.pills === 1, theme + ' xss fence: the citation pill really rendered inside the answer region', 'pills=' + r.pills);
    ok(r.pillImgs.length === 1 && /^\/favicon_proxy\?/.test(r.pillImgs[0]),
       theme + ' xss fence: the pill shows the source favicon from the signed proxy route', JSON.stringify(r.pillImgs));
    /* The only image in the whole answer region is the one we authored. That is
       what makes the elDanger exclusion above safe rather than convenient. */
    ok(r.allImgs.length === 1, theme + ' xss fence: exactly one img in the answer region, and it is ours', JSON.stringify(r.allImgs));
    ok(r.elDanger === 0, theme + ' xss fence: zero dangerous elements rendered outside the authored chrome', 'n=' + r.elDanger);
    ok(r.handlers.length === 0, theme + ' xss fence: zero handler attributes anywhere', JSON.stringify(r.handlers));
    ok(r.badHref.length === 0, theme + ' xss fence: zero dangerous hrefs', JSON.stringify(r.badHref));
    ok(!DANGER.test(r.html), theme + ' xss fence: no unescaped dangerous markup in innerHTML');
    ok(r.codeText.includes('alert(1)') && r.codeText.includes('onerror=alert(2)'), theme + ' xss fence: payloads inert as literal text');
    ok(r.codeText.includes('[evil](javascript:alert(3))'), theme + ' xss fence: javascript: link kept as literal text');
    ok(errors.length === 0, theme + ' xss fence: no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
console.log('\n--- copy button must not be reachable as an XSS vector ---');
{
    const INJ = ['```svg', '<button onclick="alert(1)">evil</button>', '```'].join('\n');
    const { page, errors, close } = await open('light', INJ, { every: 5, delay: 1 });
    ok(await waitDone(page, 20000, 1), 'injected-button case completed');
    const r = await page.evaluate(() => {
        // Whole document: the footer's copy/regen buttons are siblings of the
        // answer container, not inside #sxng-stream-data.
        const btns = [...document.querySelectorAll('button')];
        const codeBtns = btns.filter(b => b.classList.contains('sxng-code-copy'));
        return { btnCount: btns.length,
                 withHandler: btns.filter(b => b.hasAttribute('onclick')).length,
                 codeText: [...document.querySelectorAll('code.sxng-md-codeblock')].map(c => c.textContent).join(''),
                 codeCopyBtns: codeBtns.length,
                 insideCode: btns.filter(b => b.closest('code')).length,
                 unknown: btns.filter(b => !(b.classList.contains('sxng-code-copy')
                     || b.classList.contains('sxng-btn')
                     || b.classList.contains('sxng-show-more-btn')
                     || b.classList.contains('sxng-input-submit')
                     /* The edit pencil. Recognised chrome, and it does NOT carry
                        sxng-btn -- that class brings the action row's icon size,
                        background tint and lift, none of which this control has.
                        Leaving it out here meant this suite would report the
                        pencil as an "unknown" button the moment a fixture ever
                        rendered a user bubble. */
                     || b.classList.contains('sxng-user-msg-edit'))).map(b => b.className) };
    });
    ok(r.withHandler === 0, 'no button with an inline handler made it into the DOM', 'n=' + r.withHandler);
    /* Total is asserted against the recognised chrome classes rather than a magic
       number: the show-more control appears only when the answer overflows, so a raw
       count would be fixture-dependent. Anything unrecognised would be the
       injected button escaping the code block as a live element. */
    ok(r.unknown.length === 0, 'every button on the page is known chrome; the injected one never became an element', JSON.stringify(r.unknown));
    ok(r.insideCode === 0, 'no button rendered inside a code block', 'n=' + r.insideCode);
    ok(r.codeText.includes('<button onclick="alert(1)">evil</button>'), 'injection survives as inert literal text in the code block');
    ok(r.codeCopyBtns === 1, 'exactly one code-copy button, none leaked into the code body', 'n=' + r.codeCopyBtns);
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 2)));
    await close();
}
// --- Token-collision parity: engine-controlled metadata must not be rewritten --
// post_search fills FRONTEND_JS_TEMPLATE by substitution. The old chain of
// .replace() calls let each later step rewrite token-like text inside values
// already substituted: a result title carrying the literal "__JS_Q__" (page
// metadata an attacker controls on any indexed page) corrupted the JSON string
// it had been embedded into, and the whole inline script died on a syntax
// error -- the card ships display:none and is only revealed by that script.
// The fixture drives the real post_search() with such metadata and asserts the
// delivered script keeps it verbatim and parses.
console.log('\n--- delivered script: token-like result metadata stays verbatim ---');
{
    const repoRoot = fileURLToPath(new URL('..', import.meta.url));
    const TOKEN_COLLISION_FIXTURE = `
import os, subprocess, sys, tempfile, types

REPO = os.environ['SXA_REPO']

class _Answer:
    def __init__(self, answer=''): self.answer = answer

class _Types:
    Answer = _Answer

class _AnswerList:
    def __init__(self): self.items = []
    def add(self, a): self.items.append(a)
    def __iter__(self): return iter(self.items)
    def __bool__(self): return bool(self.items)

class EngineResults:
    def __init__(self): self.types = _Types(); self.answers = _AnswerList()

# post_search imports flask/searx at module scope; stub the minimum it touches.
flask_mod = types.ModuleType('flask')
flask_mod.request = None
flask_mod.url_for = lambda *a, **k: ''
searx_mod = types.ModuleType('searx')
rt_mod = types.ModuleType('searx.result_types')
rt_mod.EngineResults = EngineResults
sys.modules.setdefault('flask', flask_mod)
sys.modules.setdefault('searx', searx_mod)
sys.modules.setdefault('searx.result_types', rt_mod)
sys.path.insert(0, REPO)
from super_ai_overview.search import SearchMixin

class FakeLog:
    def __init__(self): self.errors = []
    def debug(self, *a, **k): pass
    def info(self, *a, **k): pass
    def warning(self, *a, **k): pass
    def error(self, msg, *a, **k): self.errors.append(str(msg))

class FakeSearch(SearchMixin):
    def __init__(self):
        self.max_results_in_context = 10
        self.question_mark_required = False
        self.active = True
        self.api_key = 'test-api-key'
        self.allowed_tabs = {'general'}
        self.secret = 'test-secret'
        self.log = FakeLog()

class FakeRequest:
    headers = {}
    form = {}
    script_root = ''

class FakeSearchQuery:
    query = 'aurora borealis'
    lang = 'en-US'
    pageno = 1
    categories = {'general'}

class FakeContainer:
    def __init__(self, results):
        self._results = results
        self.infoboxes = []
        self.answers = _AnswerList()
        self.unresponsive_engines = []
    def get_ordered_results(self):
        return self._results

class FakeSearchObj:
    def __init__(self, results):
        self.search_query = FakeSearchQuery()
        self.result_container = FakeContainer(results)

def build_script(meta):
    fake = FakeSearch()
    search = FakeSearchObj([meta])
    fake.post_search(FakeRequest(), search)
    if fake.log.errors:
        print('FAIL post_search swallowed an exception: %s' % fake.log.errors)
        sys.exit(1)
    html = search.result_container.answers.items[0].answer
    _pre, rest = html.split('<script>', 1)
    return rest[:rest.rindex('</script>')]

CASES = [
    ('title __JS_Q__',
     {'title': 'Aurora __JS_Q__ guide', 'content': 'x', 'url': 'https://example.com/aurora'},
     'Aurora __JS_Q__ guide'),
    ('title __B64_CONTEXT__',
     {'title': 'Aurora __B64_CONTEXT__ guide', 'content': 'x', 'url': 'https://example.com/aurora'},
     'Aurora __B64_CONTEXT__ guide'),
    ('title __RESEARCH_OPEN__',
     {'title': 'Aurora __RESEARCH_OPEN__ guide', 'content': 'x', 'url': 'https://example.com/aurora'},
     'Aurora __RESEARCH_OPEN__ guide'),
    ('title __RESEARCH_CLOSE__',
     {'title': 'Aurora __RESEARCH_CLOSE__ guide', 'content': 'x', 'url': 'https://example.com/aurora'},
     'Aurora __RESEARCH_CLOSE__ guide'),
    ('url __JS_SOURCES__',
     {'title': 'Aurora guide', 'content': 'x', 'url': 'https://example.com/__JS_SOURCES__'},
     'https://example.com/__JS_SOURCES__'),
]

rc = 0
for name, meta, verbatim in CASES:
    script = build_script(meta)
    problems = []
    if verbatim not in script:
        problems.append('metadata not verbatim in the delivered script')
    with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False) as f:
        f.write(script)
        path = f.name
    try:
        p = subprocess.run(['node', '--check', path], capture_output=True, text=True)
        if p.returncode != 0:
            problems.append('node --check failed: ' + ((p.stderr.strip().splitlines() or ['?'])[0])[:140])
    finally:
        os.unlink(path)
    if problems:
        rc = 1
        print('FAIL %s: %s' % (name, '; '.join(problems)))
    else:
        print('OK %s' % name)
sys.exit(rc)
`;
    const r = spawnSync('python3', ['-'], {
        input: TOKEN_COLLISION_FIXTURE,
        encoding: 'utf8',
        env: { ...process.env, SXA_REPO: repoRoot },
    });
    const lines = `${r.stdout || ''}${r.stderr || ''}`.trim().split('\n').filter(Boolean);
    for (const l of lines) console.log('  ' + l);
    ok(r.status === 0 && lines.length === 5 && lines.every(l => l.startsWith('OK ')),
        'token collision: token-like result metadata survives payload substitution verbatim and the delivered script parses',
        'rc=' + r.status);
}

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
