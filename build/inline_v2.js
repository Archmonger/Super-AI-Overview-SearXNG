                        /* ============================================================================
                        INLINE RENDERER v2  --  replaces the single-alternation INLINE_RX approach.

                        The previous renderer matched emphasis with one flat regex
                        (\*\*([^*_]+)\*\*|_([^_\n]+)_|`([^`\n]+)`|...). A regex cannot express the
                        two things that decide whether a run of *, _ or ~ is emphasis at all:

                        1. FLANKING -- what surrounds the run. Without it, underscores inside
                        identifiers are eaten: "LLM_CACHE_TTL_DAYS" rendered as
                        LLM<em>CACHE</em>TTL_DAYS and "self._sweep()" as self.<em>sweep</em>().
                        This plugin renders a *lot* of identifiers, env var names and SQL, so
                        that was the single most damaging defect.
                        2. NESTING -- "**bold *and em***" came out as *<em>bold </em>and em***,
                        because a regex cannot pair overlapping runs.

                        Also absent: backslash escapes (\\* rendered as <em>, not a literal *),
                        multi-backtick code spans, strikethrough, and autolinks. And citations could
                        not appear inside emphasis at all, because emphasis consumed its content as
                        plain text.

                        This is a real tokenizer: a scan that emits opaque tokens (code spans,
                        autolinks, links, citations, escaped characters) plus delimiter runs, then a
                        delimiter-stack pass that pairs them by the CommonMark flanking rules.

                        SECURITY INVARIANT -- unchanged and load-bearing. Nothing here ever touches
                        innerHTML. Every node is createElement/textContent, the set of tags produced
                        is closed and listed in TAGS, and every URL passes SAFE_HREF before it can
                        become an href. SearXNG serves no CSP header, so this layer is the defence.
                        ========================================================================= */

                        /* The closed set of elements this renderer may create. Anything
                           a model or an injected snippet can write must map to text or
                           to one of these -- never to a tag of the author's choosing. */
                        const INLINE_TAGS = ['a', 'strong', 'em', 'del', 'code', 'span'];

                        /* Only these schemes may reach an href. http(s) plus mailto:
                           (added for <user@example.com> autolinks, which are inert by
                           construction). Everything else -- javascript:, data:, vbscript:,
                           file:, and any future surprise -- degrades to plain text.
                           Deliberately an allow-list, not a deny-list: a deny-list is
                           always missing the newest trick. */
                        const SAFE_HREF = /^(?:https?:\/\/[^\s"'<>`]+|mailto:[^\s"'<>`@]+@[^\s"'<>`@.]+\.[^\s"'<>`@]+)$/i;

                        const EMPH_CHARS = '*_~';
                        const PUNCT_RE = /[!-/:-@[-`{-~\u00A1\u00A7\u00AB\u00BB\u2014\u2018\u2019\u201C\u201D]/;
                        const WS_RE = /\s/;

                        const codeSpanEl = (text) => {
                            const c = document.createElement('code');
                            c.className = 'sxng-md-code';
                            c.textContent = text;
                            return c;
                        };

                        /* ---- Flanking -------------------------------------------------
                           Copied from CommonMark's definition because it is exactly the
                           rule a regex cannot express. For a run of `ch` starting at i
                           with length len, looking at the character before the run and
                           the character after it:

                             left-flanking  = not followed by whitespace, and either not
                                            followed by punctuation or preceded by
                                            whitespace/punctuation
                             right-flanking = mirror image.

                           An opener must be left-flanking; a closer must be
                           right-flanking. "_" is stricter than "*": it may not open
                           when it is also right-flanking unless preceded by punctuation,
                           and may not close when also left-flanking unless followed by
                           punctuation. That asymmetry is what keeps snake_case,
                           SCREAMING_SNAKE and accessed_at, 0) intact while "a _b_ c"
                           still emphasises. "~" (GFM strikethrough) follows the same
                           strict rule as "_" -- so "10~20~30" stays literal. */
                        const flanking = (prevCh, nextCh) => {
                            const prevWs = prevCh === '' || WS_RE.test(prevCh);
                            const nextWs = nextCh === '' || WS_RE.test(nextCh);
                            const prevPunc = prevCh !== '' && PUNCT_RE.test(prevCh);
                            const nextPunc = nextCh !== '' && PUNCT_RE.test(nextCh);
                            return {
                                left: !nextWs && (!nextPunc || prevWs || prevPunc),
                                right: !prevWs && (!prevPunc || nextWs || nextPunc),
                            };
                        };

                        /* Explicit pair of predicates rather than one clever boolean, so
                           the asymmetry between "*" and "_" / "~" is readable at the
                           call site. For "_" and "~": may open when left-flanking and
                           either not right-flanking or preceded by punctuation. */
                        const openerAllowed = (ch, prevCh, nextCh) => {
                            const fl = flanking(prevCh, nextCh);
                            if (!fl.left) return false;
                            // "*" is permissive, and so is "~": GFM deliberately
                            // makes strikethrough intraword, so "a~~b~~c" strikes.
                            // "_" alone keeps the strict rule that protects
                            // snake_case identifiers.
                            if (ch === '*' || ch === '~') return true;
                            const prevPunc = prevCh !== '' && PUNCT_RE.test(prevCh);
                            const prevWs = prevCh === '' || WS_RE.test(prevCh);
                            return !fl.right || prevWs || prevPunc;
                        };
                        const closerAllowed = (ch, prevCh, nextCh) => {
                            const fl = flanking(prevCh, nextCh);
                            if (!fl.right) return false;
                            if (ch === '*' || ch === '~') return true;
                            const nextPunc = nextCh !== '' && PUNCT_RE.test(nextCh);
                            const nextWs = nextCh === '' || WS_RE.test(nextCh);
                            return !fl.left || nextWs || nextPunc;
                        };

                        /* ---- Phase 1: tokenize --------------------------------------
                           Emits a flat token list. Escapes and code spans are consumed
                           here so their contents can never be read as emphasis. */
                        function tokenizeInline(text) {
                            const toks = [];
                            const n = text.length;
                            let i = 0, plain = '';

                            const pushPlain = () => {
                                if (plain) { toks.push({ t: 'text', v: plain }); plain = ''; }
                            };
                            const at = (k) => (k >= 0 && k < n ? text[k] : '');

                            while (i < n) {
                                const c = text[i];

                                /* Backslash escape: ASCII punctuation is taken literally
                                   and, crucially, is never a delimiter or a link opener.
                                   A backslash before a non-punctuation character is
                                   itself literal (CommonMark rule). */
                                if (c === '\\' && i + 1 < n && PUNCT_RE.test(text[i + 1])) {
                                    plain += text[i + 1];
                                    i += 2;
                                    continue;
                                }

                                /* Code span: a run of N backticks closes only on a run of
                                   exactly N backticks, so `a ` b` inside doubles works.
                                   Content is opaque -- no emphasis, no citations. */
                                if (c === '`') {
                                    let run = 0;
                                    while (i + run < n && text[i + run] === '`') run++;
                                    let j = i + run, closer = -1;
                                    while (j < n) {
                                        if (text[j] === '`') {
                                            let r2 = 0;
                                            while (j + r2 < n && text[j + r2] === '`') r2++;
                                            if (r2 === run) { closer = j; break; }
                                            j += r2;
                                        } else j++;
                                    }
                                    if (closer !== -1) {
                                        pushPlain();
                                        let body = text.slice(i + run, closer);
                                        /* CommonMark: strip one space each side, but only
                                           when both sides have one and the content is not
                                           all whitespace -- that is how a literal leading
                                           backtick is expressed inside a span. */
                                        if (body.length >= 2 && /^ /.test(body) && / $/.test(body) && body.trim() !== '') {
                                            body = body.slice(1, -1);
                                        }
                                        toks.push({ t: 'code', v: body });
                                        i = closer + run;
                                        continue;
                                    }
                                    // Unterminated: the backticks are ordinary text.
                                    plain += '`'.repeat(run);
                                    i += run;
                                    continue;
                                }

                                /* Autolink: <scheme://...> or <mailto:...>. Anything
                                   else inside angle brackets is literal text, which
                                   textContent already renders harmlessly. */
                                if (c === '<') {
                                    const m = /^<((?:https?|mailto):[^\s<>\\]*)>/gi.exec(text.slice(i));
                                    if (m) { pushPlain(); toks.push({ t: 'autolink', href: m[1], label: m[1] }); i += m[0].length; continue; }
                                    /* Bare email autolink: CommonMark treats
                                       <user@example.com> as a mailto link. The href
                                       gets the mailto: prefix so it clears SAFE_HREF;
                                       the visible label stays the bare address. */
                                    const em = /^<([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})>/.exec(text.slice(i));
                                    if (em) { pushPlain(); toks.push({ t: 'autolink', href: 'mailto:' + em[1] + '@' + em[2], label: em[1] + '@' + em[2] }); i += em[0].length; continue; }
                                    plain += '<'; i++; continue;
                                }

                                /* Bracket: an inline link, a citation, or literal text.
                                   Tried in that order, matching the old renderer's
                                   precedence so "[1]" never swallows a real link. */
                                if (c === '[') {
                                    const lm = /^\[([^\]\n]*)\]\(\s*([^\s)]*)\s*\)/.exec(text.slice(i));
                                    if (lm) {
                                        pushPlain();
                                        toks.push({ t: 'link', label: lm[1], url: lm[2] });
                                        i += lm[0].length;
                                        continue;
                                    }
                                    /* Width must match CITE_MARKER_RX exactly; see the note
                                       there for why three digits and not two. Two grammars
                                       that disagree is how a marker becomes prose: the
                                       tokenizer hands "[121]" to the plain-text branch, and
                                       only a second pass over that text could rescue it --
                                       which loses the adjacency merge, because by then the
                                       neighbouring marker is a different token. */
                                    const cm = /^\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]/.exec(text.slice(i));
                                    if (cm) {
                                        pushPlain();
                                        toks.push({ t: 'cite', v: cm[0] });
                                        i += cm[0].length;
                                        continue;
                                    }
                                    /* Provenance markers -- "[*]", "[INFOBOX]",
                                       "[KNOWLEDGE GRAPH]" -- mean "general
                                       knowledge", not content, and are dropped.
                                       They MUST be consumed as tokens here rather
                                       than stripped later: the "*" inside "[*]"
                                       would otherwise be scanned as an emphasis
                                       delimiter, and two such markers in one
                                       paragraph would pair with each other and
                                       italicise everything between them. */
                                    const pm = /^\[(?:\*|INFOBOX|KNOWLEDGE GRAPH)\]/.exec(text.slice(i));
                                    if (pm) {
                                        pushPlain();
                                        toks.push({ t: 'prov' });
                                        i += pm[0].length;
                                        continue;
                                    }
                                    plain += '['; i++; continue;
                                }

                                /* Delimiter run for emphasis / strikethrough. */
                                if (EMPH_CHARS.indexOf(c) !== -1) {
                                    let run = 0;
                                    while (i + run < n && text[i + run] === c) run++;
                                    const prevCh = at(i - 1);
                                    const nextCh = at(i + run);
                                    pushPlain();
                                    toks.push({
                                        t: 'delim', ch: c, len: run,
                                        open: openerAllowed(c, prevCh, nextCh),
                                        close: closerAllowed(c, prevCh, nextCh),
                                    });
                                    i += run;
                                    continue;
                                }

                                plain += c;
                                i++;
                            }
                            pushPlain();
                            return toks;
                        }

                        /* ---- Phase 2: pair the delimiter runs -------------------------
                           Left-to-right over closers; each pairs with the nearest
                           still-open opener of the same character. A pair consumes two
                           characters when both sides still have at least two (strong),
                           otherwise one (em), and any leftover stays in place so a
                           run like "***" can pair twice -- which is what turns
                           "***x***" into em(strong(x)) and "**bold *and em***" into
                           strong("bold " + em("and em")). */
                        /* Ceiling on delimiter runs above which pairing is skipped
                           entirely. Pairing costs O(delimiters * tokens), so this
                           bounds the worst case at entry instead of trying to stop
                           it partway through. Set far above any real answer (a long
                           one uses a few dozen runs), so hitting it means the input
                           was delimiter-dense by construction. */
                        const MAX_DELIM_RUNS = 1000;

                        /* Pair emphasis runs. Caller guarantees the delimiter count is
                           within MAX_DELIM_RUNS, so no work budget is needed here --
                           and crucially nothing is cut off partway. */
                        function pairEmphasis(toks) {
                            for (let i = 0; i < toks.length; i++) {
                                const cl = toks[i];
                                if (cl.t !== 'delim' || !cl.close || cl.len <= 0) continue;
                                // "~" is strikethrough's character alone; pairing it
                                // here would turn a leftover tilde into <em>/<strong>.
                                if (cl.ch === '~') continue;
                                let op = -1;
                                for (let j = i - 1; j >= 0; j--) {
                                    const c2 = toks[j];
                                    if (c2.t === 'delim' && c2.ch === cl.ch && c2.open && c2.len > 0) { op = j; break; }
                                }
                                if (op === -1) continue;

                                const o = toks[op];
                                const strong = o.len >= 2 && cl.len >= 2;
                                const use = strong ? 2 : 1;
                                o.len -= use;
                                cl.len -= use;

                                // Recurse into the inside before building: the inner
                                // tokens may hold their own pairs, and building them raw
                                // would leave "*and em*" as literal text inside the
                                // strong. Each slice is strictly smaller, so this
                                // terminates.
                                const inner = buildInlineNodes(pairEmphasis(toks.slice(op + 1, i)), false);
                                const wrap = document.createElement(strong ? 'strong' : 'em');
                                wrap.appendChild(inner);

                                const repl = [];
                                if (o.len > 0) repl.push({ t: 'delim', ch: o.ch, len: o.len, open: o.open, close: o.close });
                                repl.push({ t: 'node', node: wrap });
                                if (cl.len > 0) repl.push({ t: 'delim', ch: cl.ch, len: cl.len, open: cl.open, close: cl.close });
                                toks.splice(op, i - op + 1, ...repl);
                                // Rescan from the replacement so a leftover closer pairs
                                // again on this same pass.
                                i = op - 1;
                            }
                            return toks;
                        }

                        /* Leftover delimiter runs that never paired are ordinary text --
                           exactly what the reader expects from an unmatched "**". */
                        const delimText = (t) => t.ch.repeat(t.len);

                        /* The url list is needed by citation nodes built at any depth
                           of nesting. Declared before its readers rather than after:
                           "let" hoists into a temporal dead zone, so a call made
                           before a later-positioned declaration would throw. Passed
                           through a binding rather than threaded as an argument
                           through every helper, matching how the previous
                           implementation kept it implicit. */
                        let currentUrlList = [];

                        /* chunkPlain: true at the top level, where .sxng-chunk is the
                           unit the fade-in animation and the streaming reconcile both
                           key off. Passed as false for the inside of emphasis and
                           strikethrough: the previous renderer put a bare text node
                           there, and a chunk per nested run would give every word
                           inside a <strong> its own fade. */
                        /* Merge runs of literal text -- ordinary text plus any
                           delimiter that never paired -- into one token. Kept as
                           separate nodes they would split a sentence into several
                           spans that all share the same nodeSig
                           ("SPAN|sxng-chunk|"), so the streaming reconcile would
                           match them positionally by coincidence, and each would
                           carry its own fade-in where the old renderer had one. */
                        function coalescePlain(toks) {
                            const out = [];
                            for (const tk of toks) {
                                // Dropped markers emit nothing, so the text either
                                // side of one was contiguous: skip the marker and let
                                // the runs below merge straight across it.
                                if (tk.t === 'prov') continue;
                                const lit = tk.t === 'text' ? tk.v : (tk.t === 'delim' ? delimText(tk) : null);
                                if (lit !== null) {
                                    const prev = out.length ? out[out.length - 1] : null;
                                    if (prev && prev.t === 'text') { prev.v += lit; continue; }
                                    out.push({ t: 'text', v: lit });
                                    continue;
                                }
                                out.push(tk);
                            }
                            return out;
                        }

                        function buildInlineNodes(toks, chunkPlain) {
                            const raw = chunkPlain === false;
                            const frag = document.createDocumentFragment();
                            for (const tk of coalescePlain(toks)) {
                                switch (tk.t) {
                                    case 'text': {
                                        if (!tk.v) continue;
                                        if (raw) { frag.appendChild(document.createTextNode(tk.v)); continue; }
                                        const s = document.createElement('span');
                                        s.className = 'sxng-chunk';
                                        s.textContent = tk.v;
                                        frag.appendChild(s);
                                        continue;
                                    }
                                    case 'code': frag.appendChild(codeSpanEl(tk.v)); continue;
                                    case 'cite': frag.appendChild(makeCitationNodes(tk.v, currentUrlList)); continue;

                                    case 'autolink': frag.appendChild(mdLinkEl(tk.label, tk.href)); continue;
                                    case 'link': frag.appendChild(mdLinkEl(tk.label, tk.url)); continue;
                                    case 'node': frag.appendChild(tk.node); continue;
                                    case 'delim': {
                                        const s = document.createElement('span');
                                        s.className = 'sxng-chunk';
                                        s.textContent = delimText(tk);
                                        frag.appendChild(s);
                                        continue;
                                    }
                                    default: continue;
                                }
                            }
                            return frag;
                        }

                        /* ---- Strikethrough pairing (GFM "~~text~~") -------------------
                           Kept separate from emphasis so the "del" tag choice is
                           obvious, and so "~" never becomes italic or bold. Runs pair
                           greedily from the inside out, like emphasis. */
                        function pairStrike(toks) {
                            for (let i = 0; i < toks.length; i++) {
                                const cl = toks[i];
                                if (cl.t !== 'delim' || cl.ch !== '~' || !cl.close || cl.len < 2) continue;
                                let op = -1;
                                for (let j = i - 1; j >= 0; j--) {
                                    const c2 = toks[j];
                                    if (c2.t === 'delim' && c2.ch === '~' && c2.open && c2.len >= 2) { op = j; break; }
                                }
                                if (op === -1) continue;
                                toks[op].len -= 2;
                                cl.len -= 2;
                                const wrap = document.createElement('del');
                                wrap.appendChild(buildInlineNodes(pairEmphasis(pairStrike(toks.slice(op + 1, i)), false), false));
                                const repl = [];
                                /* Preserve the flanking verdicts the tokenizer
                                   computed. Hardcoding open:true/close:true here
                                   re-admitted leftover runs as openers regardless of
                                   context -- exactly what the flanking rules exist to
                                   prevent, and inconsistent with pairEmphasis. */
                                if (toks[op].len > 0) repl.push({ t: 'delim', ch: '~', len: toks[op].len, open: toks[op].open, close: toks[op].close });
                                repl.push({ t: 'node', node: wrap });
                                if (cl.len > 0) repl.push({ t: 'delim', ch: '~', len: cl.len, open: cl.open, close: cl.close });
                                toks.splice(op, i - op + 1, ...repl);
                                i = op - 1;
                            }
                            return toks;
                        }

                        const countDelimRuns = (toks) => toks.reduce((n, t) => n + (t.t === 'delim' ? 1 : 0), 0);

                        function renderInline(text, urlList) {
                            currentUrlList = Array.isArray(urlList) ? urlList : [];
                            const toks = tokenizeInline(String(text));
                            /* Delimiter-dense input is skipped rather than
                               half-processed: pairing cost scales with the run count,
                               and stopping mid-way is worse than not starting. The
                               whole string still renders, in full, as literal text --
                               no truncation, no attacker-chosen break point. */
                            if (countDelimRuns(toks) > MAX_DELIM_RUNS) {
                                // Skipping pairing is the whole degradation: the
                                // ordinary build path renders unmatched delimiter
                                // runs as literal text, so the document still comes
                                // out complete, just without emphasis.
                                return buildInlineNodes(toks, true);
                            }
                            // Strike first: "~~a **b** c~~" must keep its inner strong,
                            // and pairing emphasis first would strand the tildes.
                            pairStrike(toks);
                            pairEmphasis(toks);
                            return buildInlineNodes(toks, true);
                        }
