/* Citation pill: "[1][5]" -> "(domain +N)" badge with a hover menu.
   Replaces the numeric renderCitations wholesale; adds per-source metadata
   the client never used to receive. */
import fs from 'fs';
const T = 'live.py';
const F = (n) => fs.readFileSync('thparts/' + n, 'utf8').replace(/\s+$/, '\n');
let S = fs.readFileSync(T, 'utf8');
function sub(a, b, label, expected = 1) {
    const c = S.split(a).length - 1;
    if (c !== expected) { console.log('FAIL [' + label + '] matched ' + c + 'x, expected ' + expected); process.exit(1); }
    S = S.split(a).join(b); console.log('ok ' + label);
}

/* ---- 1. replace the numeric citation renderer ---------------------------- */
const START = "                        function renderCitations(text, urls) {";
const END = "                        // Local patch (2026-09-29)";
const si = S.indexOf(START);
const ei = S.indexOf(END);
if (si < 0 || ei < 0 || ei < si) { console.log('FAIL could not bound the old renderer'); process.exit(1); }
S = S.slice(0, si) + F('cite_js.txt') + '\n\n' + S.slice(ei);
console.log('ok renderer/replace');

/* ---- 2. per-source metadata, index-parallel with the citation urls ------- */
sub(`    def post_search(self, request: "SXNG_Request", search: "SearchWithPlugins") -> EngineResults:`,
    F('py_sources.txt') + `    def post_search(self, request: "SXNG_Request", search: "SearchWithPlugins") -> EngineResults:`,
    'sources/method');

/* One slice feeds both urls and sources, so index parity is structural rather
   than a convention two code paths agree to keep. */
sub(`            raw_urls = [r.get('url', '') for r in clean_results[:total_context_count]]`,
    `            # One slice feeds both lists: raw_urls and js_sources are built from the
            # same array in the same order, so sources[i] describes urls[i] by
            # construction rather than by two code paths agreeing to count alike.
            # (Python comments: this file is compiled by CPython, not by node.)
            context_results = clean_results[:total_context_count]
            raw_urls = [r.get('url', '') for r in context_results]
            citation_sources = self._citation_sources(context_results)`,
    'sources/parallel-slice');

sub(`            js_urls = safe_json(raw_urls)`,
    `            js_urls = safe_json(raw_urls)
            js_sources = safe_json(citation_sources)`, 'sources/serialise');

sub(`            raw_urls = [r.get('url', '') for r in context_results]
            citation_sources = self._citation_sources(context_results)`,
    `            raw_urls = [r.get('url', '') for r in context_results]
            citation_sources = self._citation_sources(context_results)
            # Why a pill might not resolve, in words. Computed here, on the page
            # render, because this is the only place that can see which engines
            # failed this query -- the browser cannot, and a client-side guess
            # would be a diagnosis invented after the fact.
            citation_reason = self._engine_failure_reason(search)`,
    'sources/failure-reason');

sub(`            js_sources = safe_json(citation_sources)`,
    `            js_sources = safe_json(citation_sources)
            js_cite_reason = safe_json(citation_reason)`, 'sources/serialise-reason');

sub(`                .replace("__JS_URLS__", js_urls) \\`,
    `                .replace("__JS_URLS__", js_urls) \\
                .replace("__JS_SOURCES__", js_sources) \\`, 'sources/template');

/* Runs after 'sources/template' because its anchor is the line that sub just
   wrote: an applier that anchors on output it has not produced yet fails with
   "anchor not found", which is exactly the loud failure the anchors exist for. */
sub(`                .replace("__JS_SOURCES__", js_sources) \\`,
    `                .replace("__JS_SOURCES__", js_sources) \\
                .replace('"__CITE_REASON__"', js_cite_reason) \\`, 'sources/template-reason');

/* ---- 3. client declaration + follow-up growth --------------------------- */
sub(`    let urls = __JS_URLS__;\n`, F('js_sources.txt') + '\n', 'sources/client-decl');

/* The aux route hands back fresh sources for a follow-up; both lists must
   grow together or every later citation is off by the length of the first. */
sub(`                                        if (auxData.new_urls && Array.isArray(auxData.new_urls)) {
                                            urls = urls.concat(auxData.new_urls);
                                        }`,
`                                        if (auxData.new_urls && Array.isArray(auxData.new_urls)) {
                                            urls = urls.concat(auxData.new_urls);
                                            /* Grow together: if only urls moved, every
                                               citation after a follow-up would resolve
                                               against the wrong source. Short or missing
                                               metadata is fine -- the badge then shows a
                                               domain with no snippet. */
                                            if (Array.isArray(auxData.new_sources)) {
                                                sources = sources.concat(auxData.new_sources);
                                            }
                                        }`, 'sources/followup-concat');

sub(`                    'new_urls': new_urls,`,
`                    'new_urls': new_urls,
                    # Same builder as the first page, so a follow-up's citations
                    # carry snippets too.
                    'new_sources': self._citation_sources(results[:len(new_urls)]),`,
    'sources/aux-route');

/* ---- 3b. merge adjacent citation tokens into one badge -------------------- */
/* coalescePlain is the last pass before node building and already drops the
   provenance markers, so the citation merge runs immediately after it: by then
   "[1] [*] [2]" has lost the marker and the two citations are adjacent. */
sub(`                        function buildInlineNodes(toks, chunkPlain) {`,
    F('js_coalesce.txt') + `
                        function buildInlineNodes(toks, chunkPlain) {`, 'cite/token-merge-definition');
sub(`                            for (const tk of coalescePlain(toks)) {`,
    `                            for (const tk of coalesceCites(coalescePlain(toks))) {`, 'cite/token-merge-call');

/* ---- 4. copy contract: paste what the model wrote, not the badge --------- */
sub(`                                if (n.classList && n.classList.contains('sxng-reasoning')) return '';
                                const kids = Array.from(n.childNodes).map(blockText).join('');`,
`                                if (n.classList && n.classList.contains('sxng-reasoning')) return '';
                                /* A citation badge reads as "(wikipedia.org +2)". Pasting
                                   that would put prose the model never wrote into the
                                   clipboard and into any follow-up built from it, so the
                                   badge hands back the literal markers it replaced -- which
                                   is also what the streamed conversation history holds. */
                                if (n.classList && n.classList.contains('sxng-cite')) {
                                    return n.__sxng_cite_text || '';
                                }
                                const kids = Array.from(n.childNodes).map(blockText).join('');`,
    'copy/badge-yields-markers');

/* ---- 5. CSS: rules, then the three palette blocks ----------------------- */
sub(`                        /* ------------------------------------------------------------------
                           Reasoning disclosure (the "thinking" region)`,
    F('cite_css.txt') + `
                        /* ------------------------------------------------------------------
                           Reasoning disclosure (the "thinking" region)`, 'css/rules');

sub(`                            --sxng-thought-accent: var(--color-result-link-font, #000bbb);
                        }}`,
    `                            --sxng-thought-accent: var(--color-result-link-font, #000bbb);
` + F('pal_light_cite.txt') + `                        }}`, 'css/palette-light');

/* The dark and theme-auto palettes share values but not indentation (auto is
   nested inside @media), so insert after the located line and reuse the
   indentation actually found in the file instead of retyping it. */
function insertPalette(anchor, fragFile, label) {
    /* Anchor carries its own newline: without it the 32-space theme-auto line
       contains the 28-space dark line as a substring and both "match". */
    const needle = '\n' + anchor;
    const at = S.indexOf(needle);
    if (at < 0 || S.indexOf(needle, at + 1) >= 0) {
        console.log('FAIL [' + label + '] anchor not unique: ' + JSON.stringify(anchor)); process.exit(1);
    }
    const lineStart = at + 1;
    const lineEnd = S.indexOf('\n', lineStart);
    const indent = (S.slice(lineStart, lineEnd).match(/^ */) || [''])[0];
    const frag = F(fragFile).replace(/^ {24}/gm, indent);
    S = S.slice(0, lineEnd + 1) + frag + S.slice(lineEnd + 1);
    console.log('ok ' + label + ' (indent ' + indent.length + ')');
}
insertPalette('                            --sxng-thought-accent: #7aacff;', 'pal_dark_cite.txt', 'css/palette-dark');
insertPalette('                                --sxng-thought-accent: #7aacff;', 'pal_dark_cite.txt', 'css/palette-auto');

/* ---- 6. delegated listeners --------------------------------------------- */
sub(`    __CITATION_HELPER_JS__\n`, `    __CITATION_HELPER_JS__\n` + F('js_bind.txt'), 'js/bind');

fs.writeFileSync(T, S);

/* ---- post-checks --------------------------------------------------------- */
const bad = [];
const count = (n) => S.split(n).length - 1;
for (const [n, want] of [
    ['function appendCitationPill(', 1], ['function citeGroups(', 1],
    ['function renderCitations(text, urls)', 1], ['function citeItemEl(', 1],
    ['function citeFaviconEl(', 1], ['def _citation_sources', 1],
    ['def _favicon_proxy_url', 1], ['__JS_SOURCES__', 2],
    ["'new_sources'", 1], ['citeOnPointerOver', 2], ['citeBindDismiss()', 2],
    ['sxng-cite-menu-open', 3],
    /* The copy contract, asserted as an assignment per pill shape rather than as a
       bare substring count: a resolved badge and an unresolved one must BOTH hand
       the literal markers back, and a count of the bare name also matches prose
       that merely mentions it, which is how it came to be wrong the first time
       the second shape was added. */
    ['__sxng_cite_text = ', 2], ['n.__sxng_cite_text', 1],
    /* The unresolved pill must be reachable, not merely defined. */
    ['function citeUnknownPillEl(', 1], ['function citeUnknownRowEl(', 1],
    /* Anchored on the call, not the bare name: the definition contains the call
       as a substring, so counting the name alone reports 2 for 1. */
    ['appendChild(citeUnknownPillEl(nums, raw, urls))', 1], ['appendChild(citeUnknownRowEl(p))', 1],
    ['why: citeUnknownWhy(n, urls)', 1],
    ['def _engine_failure_reason', 1], ['__CITE_REASON__', 2],
    /* The reason's whole path, asserted at each hop: computed, serialised,
       substituted, and received. A mutant that stopped computing it survived
       every browser suite, because the client tests inject the string through
       the harness and never run post_search -- which is exactly the gap these
       four lines close, and the same reason the __JS_SOURCES__ wiring is
       spelled out below rather than trusted. */
    ['citation_reason = self._engine_failure_reason(search)', 1],
    ['js_cite_reason = safe_json(citation_reason)', 1],
    ['.replace(\'"__CITE_REASON__"\', js_cite_reason)', 1],
    ['CITE_UNRESOLVED_REASON = "__CITE_REASON__"', 1],
]) { const got = count(n); if (got !== want) bad.push(n + ' -> ' + got + 'x (want ' + want + ')'); }

/* An unresolved citation must never render as raw marker text again: the whole
   point of the pill is that the reader stops seeing "[1]" as prose. citeLiteral
   stays defined for callers that legitimately want literal text, but nothing in
   the pill path may reach for it. */
if (/for \(const n of literal\) fragment\.appendChild\(citeLiteral/.test(S)) {
    bad.push('unresolved citation still falls back to literal marker text');
}

/* the old numeric anchors must be gone */
if (/a\.textContent = \`\[\$\{n\.trim\(\)\}\]\`/.test(S)) bad.push('old numeric citation anchor survives');
if (count("a.target = '_blank';") !== count("a.rel = 'noopener noreferrer';")) bad.push('stray _blank without rel');

/* no new theme token may be missing from any of the three palettes */
const toks = [...new Set([...S.matchAll(/var\(--sxng-cite-([a-z-]+),/g)].map((m) => '--sxng-cite-' + m[1]))];
for (const tok of toks) {
    const n = count(tok + ':');
    if (n !== 3) bad.push(tok + ' declared ' + n + 'x, want 3 (light/dark/auto)');
}
if (!S.includes('--sxng-cite-sep:')) bad.push('cite-sep token never declared');
/* A declaration, not prose: the palette notes say "never color-mix()". */
if (/:\s*color-mix\(/.test(S)) bad.push('color-mix() used in a declaration');
if (!S.includes('.sxng-cite-menu.sxng-cite-menu-open')) bad.push('menu open rule missing');
if (/\.sxng-cite-menu \{\s*position: absolute/.test(S)) bad.push('menu still absolutely positioned');
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK (' + toks.length + ' cite tokens)');
process.exit(bad.length ? 1 : 0);
