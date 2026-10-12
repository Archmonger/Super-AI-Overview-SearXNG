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
    /* ---- the favicon icon: reachable, and the only thing that clips -------- */
    ['function citePillIconEl(', 1],
    /* Asserted at the CALL, not the bare name -- the definition contains the
       call as a substring. The resolved pill must take the favicon from the SAME
       variable that feeds the label, or a leading source with an unparseable url
       would show one site's icon beside another site's name. */
    ["appendChild(citePillIconEl(lead && lead.src ? lead.src.f : ''))", 1],
    /* The unresolved pill must request NOTHING: it has no host, so an <img> here
       would fire a proxy request per unresolvable marker. */
    ["appendChild(citePillIconEl(''))", 1],
    ['let lead = null;', 1],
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

/* ---- 7. the favicon disc's geometry is a contract, not a look -------------
   These are checked on the DECLARATIONS, with comments stripped, because the
   rules carry prose that names overflow/background/translate while explaining
   their absence -- a check that read the commentary would fail on the
   explanation. The old .sxng-cite-glyph rule must be gone rather than merely
   unused: a second disc rule that still paints would draw a dot inside the
   favicon.

   Two couplings are what make this fragile, and neither fails visibly:

   (a) the disc reaches the pill's full inner height ONLY because its negative
       block margin cancels the pill's padding-block. Change one and not the
       other and the disc silently stops being full-height -- it either clips
       inside the pill or overflows it. So the two numbers are compared here,
       not just required to exist.

   (b) the label must declare its own baseline. A stretched flex item does not
       participate in baseline alignment, so with the disc as first item the
       container synthesizes its baseline at the disc's bottom margin edge and
       the whole chip rides ~4.7px above the sentence while the paragraph's line
       box grows. Every in-pill measurement stays perfect, so only a comparison
       against the surrounding text catches it -- which is why cite.mjs asserts
       the label's text run against the sentence's text run. */
{
    const ruleBody = (sel) => {
        const m = new RegExp('(?:^|\n)[ \t]*' + sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '[ \t]*\\{').exec(S);
        if (!m) return null;
        const open = m.index + m[0].lastIndexOf('{');
        const close = S.indexOf('}', open);
        return close < 0 ? null : S.slice(open + 1, close);
    };
    const decls = (body) => body.replace(/\/\*[\s\S]*?\*\//g, '');
    const btn = decls(ruleBody('.sxng-cite-btn') ?? '');
    const icon = decls(ruleBody('.sxng-cite-icon') ?? '');
    const label = decls(ruleBody('.sxng-cite-label') ?? '');

    if (/\.sxng-cite-glyph\s*\{/.test(S)) bad.push('the old .sxng-cite-glyph rule still paints a dot');
    if (!btn) bad.push('.sxng-cite-btn rule missing');
    if (!icon) bad.push('.sxng-cite-icon rule missing -- the pill has no favicon disc');
    if (!label) bad.push('.sxng-cite-label rule missing');

    /* No left padding: the disc must start AT the border, not inside it. */
    if (!/padding:\s*([\d.]+rem)\s+[\d.]+rem\s+[\d.]+rem\s+0\s*;/.test(btn)) {
        bad.push('.sxng-cite-btn must keep padding-left at 0 so the favicon starts at the pill\'s left border');
    }
    /* The disc is clipped by its OWN radius, and the pill is not a scroll
       container: overflow:hidden on the pill would change how the line box is
       built and how the baseline is synthesized. */
    if (!/border-radius:\s*50%\s*;/.test(icon)) bad.push('.sxng-cite-icon must clip itself with border-radius:50%');
    if (!/overflow:\s*hidden\s*;/.test(icon)) bad.push('.sxng-cite-icon must hide the image square that pokes past the circle');
    if (/overflow\s*:/.test(btn)) bad.push('.sxng-cite-btn must not clip (overflow) -- that makes the pill a scroll container and moves it in the line box');
    /* Height comes from the flex line, never from a hardcoded size: a fixed
       height would silently stop matching the pill the moment padding or
       line-height changed. */
    if (!/align-self:\s*stretch\s*;/.test(icon)) bad.push('.sxng-cite-icon must stretch to the flex line instead of carrying a height');
    if (!/aspect-ratio:\s*1\s*;/.test(icon)) bad.push('.sxng-cite-icon must stay square so border-radius:50% is a circle');
    /* No hardcoded main/cross size. `min-height` is deliberately outside this
       pattern's reach -- the disc needs a declared floor (below) to be counted
       during the pill's intrinsic sizing, and a calc() derived from the pill's
       own metrics is not the "hardcoded number" this rule exists to forbid. The
       pattern is anchored at a line start with no property-name prefix, which is
       what keeps `min-height:` from reading as `height:`; verified against both
       directions (floor present -> passes, a bare `width:`/`height:` added at
       any indent -> fails). */
    if (/^\s*(?:width|height)\s*:/m.test(decls(icon.replace(/\s+/g, ' ')).replace(/;/g, ';\n'))) {
        bad.push('.sxng-cite-icon must not hardcode width/height -- the disc is sized by the pill it fills');
    }
    /* The coupling: |margin-block| must equal the pill's padding-block. */
    const pad = /padding:\s*([\d.]+)rem/.exec(btn);
    const mg = /margin-block:\s*-([\d.]+)rem/.exec(icon);
    if (!pad || !mg) {
        bad.push('the disc must grow through the pill padding via a negative block margin');
    } else if (pad[1] !== mg[1]) {
        bad.push(`disc margin-block -${mg[1]}rem does not cancel the pill's padding-block ${pad[1]}rem (the disc would not be full height)`);
    }
    /* THE THIRD COPY OF THE SAME NUMBER, and the one that was missing.

       With only align-self:stretch + aspect-ratio the disc contributes 0 to the
       pill's max-content width -- aspect-ratio cannot transfer a height the
       intrinsic pass has not resolved yet -- so the label, the sole shrinkable
       item, loses exactly the disc's width and truncates a domain that fits.
       Every pill on the live instance was clipped that way before this existed.

       So the floor must exist AND be derived from the same metrics the disc
       already stretches through. A hardcoded floor would survive this check and
       silently re-truncate the moment padding or line-height moved, so the
       number is compared against padding-block rather than merely present. What
       this check cannot see is the 1lh term, and cite.mjs covers the gap from
       the other side: 'THE FLOOR TRACKS THE ROOT FONT SIZE' resizes the root and
       requires the resolved floor to scale with it, which a pixel constant
       cannot do. */
    const floor = /min-height:\s*calc\(\s*1lh\s*\+\s*2\s*\*\s*([\d.]+)rem\s*\)/.exec(icon);
    if (!floor) {
        bad.push('.sxng-cite-icon must declare min-height: calc(1lh + 2 * <padding-block>rem) -- without a declared floor the disc contributes 0 to the pill\'s intrinsic width and the label truncates by exactly the disc\'s width');
    } else if (pad && floor[1] !== pad[1]) {
        bad.push(`disc min-height floor uses ${floor[1]}rem but the pill's padding-block is ${pad[1]}rem -- the floor must be the pill's inner height or the label re-truncates (or the pill inflates)`);
    }
    /* The placeholder re-uses the glyph's ink rather than inventing a colour. */
    if (!/\.sxng-cite-icon\.sxng-cite-icon-plain::before\s*\{[^}]*background:\s*currentColor/.test(S)) {
        bad.push('a source with no favicon must fall back to the glyph ink (currentColor)');
    }
    /* The mute lives on the placeholder layer, never on the box: opacity
       multiplies into the subtree, so a faded box fades the favicon with it.
       Measured with a solid red icon -- on the box it painted rgb(168,169,170),
       grey; on the layer it paints red. */
    if (/\.sxng-cite-icon\.sxng-cite-icon-plain\s*\{[^}]*\bopacity\s*:/.test(S)) {
        bad.push('the placeholder mute must sit on the ::before layer, not on .sxng-cite-icon -- box opacity fades the favicon inside it');
    }
    /* The image must be OUT OF FLOW, for two reasons that measurement settled:
       an in-flow <img> is the flex item's content, so a 48px favicon made the
       disc 48x48 and the PILL 50px tall on a 23px line; and an unpositioned
       image is painted over by the positioned placeholder (rgb(181,27,27)
       instead of rgb(255,0,0)). absolute+inset:0 fixes both at once. */
    const imgRuleBody = ruleBody('.sxng-cite-icon img');
    if (imgRuleBody === null) bad.push('.sxng-cite-icon img rule is missing');
    const imgRule = decls(imgRuleBody ?? '');
    if (!/position\s*:\s*absolute/.test(imgRule) || !/inset\s*:\s*0/.test(imgRule)) {
        bad.push('.sxng-cite-icon img must be position:absolute with inset:0 -- an in-flow favicon sizes the disc and grows the pill past one line-height');
    }
    /* Which needs the disc itself to be the containing block. */
    if (!/position\s*:\s*relative/.test(icon)) {
        bad.push('.sxng-cite-icon must be position:relative to contain its absolutely positioned image');
    }
    if (!/align-self:\s*baseline\s*;/.test(label)) {
        bad.push('.sxng-cite-label must declare align-self:baseline, or the stretched disc becomes the pill\'s synthesized baseline and the chip rides above the sentence');
    }
    /* The muted unresolved disc is the one opacity change carried over from the
       old glyph rule; without it an unresolved source looks as trustworthy as a
       real one. */
    /* On the ::before layer for the same reason: opacity on the box would
       multiply with the placeholder's 0.55 and the disc would vanish instead of
       mute. Measured: 0.165 over white is indistinguishable from nothing. */
    if (!/sxng-cite-unresolved \.sxng-cite-icon\.sxng-cite-icon-plain::before\s*\{\s*opacity:\s*0\.3/.test(S)) {
        bad.push('the unresolved pill must mute its placeholder layer (opacity 0.3 on the ::before)');
    }
}
console.log(bad.length ? 'POST-CHECK FAIL:\n  ' + bad.join('\n  ') : 'post-checks OK (' + toks.length + ' cite tokens)');
process.exit(bad.length ? 1 : 0);
