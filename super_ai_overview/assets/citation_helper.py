"""The citation-pill renderer (browser-side JavaScript)."""

CITATION_HELPER_JS = r'''
                        /* ============================================================================
                        CITATION PILL

                        The model cites with "[1]" / "[1, 5]" / "[1][2]". Rendered literally
                        that reads as debug output, so a run of adjacent markers collapses into
                        one badge showing the leading source's domain, with "+N" when more
                        sources share the badge and a menu of the full list on hover.

                        Three concerns are kept apart so each rule is stated once: grouping
                        adjacent markers, resolving an index to a source, building the nodes.

                        Invariants kept from the previous renderer:
                          * every node is createElement/textContent and the only tags ever
                            created are the ones named below. No innerHTML: SearXNG serves
                            this page with no CSP header, so this code is the XSS boundary
                            rather than a defence in depth, and model output plus injected
                            search snippets must stay inert text by construction.
                          * an index out of range, or one whose url is empty, degrades to the
                            literal "[3]" the reader would otherwise have seen -- never to a
                            broken badge, and never to nothing. Dropping a citation silently
                            would misrepresent what the model claimed.
                          * hrefs pass SAFE_HREF, so a "javascript:" target stays text.
                          * the streamed text the model is shown is untouched: the conversation
                            history accumulates streamBuffer, not the DOM, so citations still
                            round-trip to the model as "[1]" on follow-ups.
                        ============================================================================ */

                        /* Three digits, not two. A follow-up turn asks /auxiliary-search
                           with offset = urls.length and the server re-numbers from there, so
                           a third turn cites [91] and a fourth [121]; the self-search loop
                           adds up to 36 more on top. Cap the pattern at two and every one of
                           those markers falls through the tokenizer as ordinary prose -- the
                           literal "[121]" the reader was meant to never see. The server's own
                           re.findall(r'\[(\d+)\]') has never capped the width, so the client
                           was the only place that disagreed.
                           Three is enough and is not greedy: 30 page results + 5 follow-up
                           turns + one tool loop peaks near 160, and a four-digit group is a
                           year or an IP octet in brackets, which must stay text. */
                        const CITE_MARKER_RX = /\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]/g;

                        /* A lone comma between two markers is list punctuation, not a
                           second claim, so the pair belongs in one badge. Shared by
                           coalesceCites (token pass) and citeGroups (text pass): the two
                           must agree, because a merge the token pass makes and the text
                           pass undoes is not a merge. */
                        const CITE_SEPARATOR_RX = /^\s*,\s*$/;

                        /* Netloc, normalised for display. Taken from the url the citation
                           resolves to, never from the model's prose: the model echoes a
                           domain into the context and can paraphrase it, so the badge has to
                           agree with where the link actually goes. */
                        function citeDomain(url) {
                            if (!url || typeof url !== 'string') return '';
                            const m = /^[a-z][a-z0-9+.-]*:\/\/([^/?#]+)/i.exec(url);
                            const host = m ? m[1] : url;
                            return host.replace(/:[0-9]+$/, '').replace(/^www\./i, '').toLowerCase();
                        }

                        /* Index-parallel with `urls`, but allowed to be shorter or to hold
                           gaps: an answer replayed from the server-side cache carries prose
                           but no sources, because the cache deliberately stores no
                           caller-supplied URLs (the write endpoint is reachable by anyone
                           holding a tk, so persisting them would let that caller poison what
                           [3] points at for every later reader). A missing entry means
                           "render the bare marker". */
                        function citeSourceAt(i) {
                            const list = (typeof sources !== 'undefined' && Array.isArray(sources)) ? sources : null;
                            if (!list) return null;
                            const s = list[i];
                            return (s && typeof s === 'object') ? s : null;
                        }

                        function citeTextEl(cls, text) {
                            const s = document.createElement('span');
                            s.className = cls;
                            s.textContent = text;
                            return s;
                        }

                        function citeLiteral(n) {
                            const s = document.createElement('span');
                            s.className = 'sxng-chunk';
                            s.textContent = '[' + n + ']';
                            return s;
                        }

                        /* --------------------------------------------------------------------
                           THE UNRESOLVED CITATION

                           A marker the page cannot match to a source is a fact about the
                           search, not about the prose, and so gets a pill rather than raw
                           "[1]" text. The reader keeps the affordance (something is cited
                           here), loses the markup noise, and can hover to learn why.

                           `url` is the literal string "unknown", per the product decision
                           that the pill should *resolve* to a placeholder source rather
                           than disappear. It is deliberately not a URL: SAFE_HREF rejects
                           it, and the row this builds is a <div>, never an <a>, so nothing
                           here can send the reader anywhere on the strength of a source we
                           could not name.
                           -------------------------------------------------------------------- */
                        const CITE_UNKNOWN_URL = 'unknown';
                        const CITE_UNKNOWN_LABEL = 'unknown';

                        /* Why the whole source list is empty, minted server-side from the
                           engines SearXNG recorded as failing this query ('' when it
                           recorded nothing). The placeholder below is a string literal so
                           this file stays valid JS on its own -- the suites extract and run
                           it directly -- and post_search substitutes the real quoted value
                           the same way it substitutes every other injected constant.

                           Note what this is NOT allowed to explain: an individual marker
                           out of range on a page that does have sources. That is the model
                           citing a number that does not exist, and blaming it on a rate
                           limit would be a diagnosis invented after the fact. So this
                           string is consulted only when there are no sources at all; every
                           other failure names its own cause where it is detected. */
                        const CITE_UNRESOLVED_REASON = "__CITE_REASON__";

                        /* One sentence per reason a marker can fail to resolve, each written
                           where the failure is actually detected. "No sources came back at
                           all" and "the model cited number 99 on a page with 10 sources"
                           look identical to the reader and are completely different facts:
                           one is this instance's engines being rate-limited, the other is
                           the model inventing a reference. Collapsing them into one string
                           would blame the model's arithmetic on the search engines. */
                        function citeUnknownWhy(n, urls) {
                            if (!urls.length) {
                                return CITE_UNRESOLVED_REASON
                                    ? ('no source was returned for this search (' + CITE_UNRESOLVED_REASON + ')')
                                    : 'no source was returned for this search';
                            }
                            if (!Number.isInteger(n) || n < 1) {
                                return 'source number ' + n + ' is not a valid reference';
                            }
                            if (n > urls.length) {
                                return ('the page cites ' + urls.length + ' source'
                                        + (urls.length === 1 ? '' : 's') + ', so [' + n + '] matches none of them');
                            }
                            if (!urls[n - 1]) return 'source ' + n + ' has no address on this page';
                            return 'the address recorded for source ' + n + ' is not a web link';
                        }

                        function citeUnknownPillEl(nums, raw, urls) {
                            const indices = [];
                            for (const n of nums) {
                                if (Number.isInteger(n) && n >= 1 && indices.indexOf(n) === -1) indices.push(n);
                            }
                            const wrap = document.createElement('span');
                            /* Indices in the class name for the same reason the resolved
                               pill carries them: the streaming reconcile matches nodes by
                               nodeSig, and a badge that changed shape has to change sign. */
                            wrap.className = 'sxng-cite sxng-cite-unresolved sxng-cite-'
                                + (indices.length ? indices.join('-') : 'x');

                            const btn = document.createElement('button');
                            btn.type = 'button';
                            btn.className = 'sxng-cite-btn';
                            /* No source, so no host, so no favicon: pass nothing and get the
                               plain disc. An <img> here would fire a request per unresolved
                               pill for a host we cannot even name. */
                            btn.appendChild(citePillIconEl(''));
                            btn.appendChild(citeTextEl('sxng-cite-label', CITE_UNKNOWN_LABEL));
                            const extra = indices.length - 1;
                            if (extra > 0) btn.appendChild(citeTextEl('sxng-cite-more', '+' + extra));
                            btn.setAttribute('aria-label',
                                indices.length === 1
                                    ? 'Source could not be resolved'
                                    : indices.length + ' sources could not be resolved');
                            btn.setAttribute('aria-haspopup', 'menu');
                            wrap.appendChild(btn);

                            /* One picked row per marker, flagged, so the menu counts the same
                               number the label promises -- and so citeShow, which refuses an
                               empty `picked`, opens this menu the same way it opens a real
                               one. `literal` stays empty: an unresolved index is no longer
                               rendered as text anywhere, which is the whole point.

                               The reason is computed here rather than in the row builder
                               because `urls` is in scope now and will not be then: the row
                               is built lazily on hover, long after the list this verdict
                               depends on. */
                            const rows = indices.length ? indices : [0];
                            wrap.__sxng_cite = {
                                picked: rows.map((n) => ({
                                    n: n, url: CITE_UNKNOWN_URL, src: null, unknown: true,
                                    why: citeUnknownWhy(n, urls),
                                })),
                                literal: [],
                                unresolved: true,
                            };
                            wrap.__sxng_cite_text = raw
                                || (indices.length ? indices.map((n) => '[' + n + ']').join('') : '');
                            return wrap;
                        }

                        function citeUnknownRowEl(p) {
                            /* A <div>, not an <a>: there is nowhere to go. */
                            const row = document.createElement('div');
                            row.className = 'sxng-cite-item sxng-cite-item-unknown';
                            row.appendChild(citeTextEl('sxng-cite-fav', ''));
                            const text = document.createElement('span');
                            text.className = 'sxng-cite-text';
                            text.appendChild(citeTextEl('sxng-cite-domain', CITE_UNKNOWN_LABEL));
                            /* The reason, which is why this row exists at all. Computed by
                               the pill when it was built (see citeUnknownWhy): the row is
                               built lazily on hover, by which time the source list the
                               verdict depended on is out of scope. Guarded so a row built
                               without one still says something true rather than "undefined". */
                            text.appendChild(citeTextEl('sxng-cite-snip',
                                'Could not resolve source'
                                + (p.why ? (': ' + p.why) : ' — the page has no source for this marker')
                                + '.'));
                            row.appendChild(text);
                            return row;
                        }

                        /* Favicons arrive as signed /favicon_proxy URLs minted server-side.
                           Accepted only if the string is exactly that route: a data: url would
                           mean a base64 blob per source inlined into every search page
                           (favicon blobs are cached up to 40 KB each and an answer can cite
                           twenty sources), and an absolute third-party URL would send the
                           reader to a resolver directly. The value is built by our own
                           server, so this checks for a regression rather than parsing
                           untrusted input. */
                        function citeFaviconEl(src, domain) {
                            const box = document.createElement('span');
                            box.className = 'sxng-cite-fav';
                            box.setAttribute('aria-hidden', 'true');
                            const initial = (domain || '?').charAt(0).toUpperCase();
                            /* script_root lives in the surrounding IIFE. Read it through
                               typeof so the renderer degrades to the letter avatar instead
                               of throwing if this helper is ever evaluated outside that
                               scope -- the unit tests do exactly that, and a template
                               regression must not take the whole answer down with it. */
                            const root = (typeof script_root !== 'undefined' && script_root) ? script_root : '';
                            const expect = root + '/favicon_proxy?';
                            if (typeof src === 'string' && src.indexOf(expect) === 0) {
                                const img = document.createElement('img');
                                img.src = src;
                                img.alt = '';
                                img.loading = 'lazy';
                                /* A resolver with no icon for this host must fall back to the
                                   letter, not leave a torn-image glyph in the menu. */
                                img.onerror = function () {
                                    box.textContent = '';
                                    box.appendChild(citeTextEl('sxng-cite-fav-initial', initial));
                                };
                                box.appendChild(img);
                            } else {
                                box.appendChild(citeTextEl('sxng-cite-fav-initial', initial));
                            }
                            return box;
                        }

                        /* THE PILL'S ICON: the leading source's favicon, clipped into a
                           circle that is concentric with the pill's own left cap (see the
                           rule in the stylesheet for why the cap needs no overflow:hidden
                           to do the clipping).

                           A source with no favicon gets a plain disc that re-uses the
                           glyph's own background -- currentColor at 0.55 -- rather than
                           inventing a second placeholder. The menu row can afford a letter
                           avatar because it has room for one and sits next to the title; a
                           disc the width of the pill's height has no room for a glyph that
                           would not read as a smudge, and an empty tinted circle is what
                           the pill looked like before favicons existed.

                           Same acceptance rule as the menu row, for the same reason: the
                           value is minted by our own server, so demanding the signed proxy
                           route is a regression alarm. Anything else -- a data: url, a
                           third-party absolute URL -- gets the disc, so a renderer
                           regression cannot quietly start inlining 40 KB blobs per source or
                           sending the reader to a resolver directly.
                           onerror is the same story for a host the resolver has no icon
                           for: degrade to the disc, never to a torn-image glyph. */
                        function citePillIconEl(favicon) {
                            const box = document.createElement('span');
                            box.className = 'sxng-cite-icon sxng-cite-icon-plain';
                            box.setAttribute('aria-hidden', 'true');
                            const root = (typeof script_root !== 'undefined' && script_root) ? script_root : '';
                            const expect = root + '/favicon_proxy?';
                            if (typeof favicon === 'string' && favicon.indexOf(expect) === 0) {
                                const img = document.createElement('img');
                                img.src = favicon;
                                img.alt = '';
                                img.loading = 'lazy';
                                img.decoding = 'async';
                                /* Drop the image and let the disc's own background show:
                                   the box keeps the class that paints the placeholder, so
                                   this is a removal rather than a re-shape. */
                                img.onerror = function () { img.remove(); };
                                box.appendChild(img);
                            }
                            return box;
                        }

                        function citeItemEl(src, url, domain) {
                            /* The row IS the link: middle-click, cmd-click and copy-link all
                               work without a click handler of ours. */
                            const a = document.createElement('a');
                            a.className = 'sxng-cite-item';
                            a.href = url;
                            a.target = '_blank';
                            a.rel = 'noopener noreferrer';
                            a.appendChild(citeFaviconEl(src && src.f, domain));

                            const text = document.createElement('span');
                            text.className = 'sxng-cite-text';
                            /* Title when we have one -- "Wikipedia" reads better than the
                               hostname -- with the domain as the always-available fallback. */
                            const title = (src && typeof src.t === 'string' && src.t.trim()) ? src.t.trim() : domain;
                            text.appendChild(citeTextEl('sxng-cite-domain', title));
                            const snip = (src && typeof src.s === 'string') ? src.s.trim() : '';
                            /* Two-line clamp is CSS; the full text stays in the DOM so a
                               reader who selects it gets the whole snippet. */
                            if (snip) text.appendChild(citeTextEl('sxng-cite-snip', snip));
                            a.appendChild(text);
                            return a;
                        }

                        /* Group adjacent markers before resolving anything: "sentence [1][2]
                           [3]" is two badges, because [1][2] touch and [3] is separated by a
                           space the reader also sees. Adjacency is measured on the raw text,
                           and a comma inside one marker is already one marker, so grouping
                           only ever has to consider whitespace -- plus the one lone comma
                           coalesceCites folds, because this function is handed the combined
                           marker text ("[5], [22]") and would otherwise split it back into
                           two groups and draw two badges for the merge the token pass just
                           made. The two rules are one rule, in two places. */
                        function citeGroups(text) {
                            const groups = [];
                            for (const m of text.matchAll(CITE_MARKER_RX)) {
                                const nums = m[1].split(/\s*,\s*/).map((n) => parseInt(n, 10));
                                const prev = groups.length ? groups[groups.length - 1] : null;
                                const gap = prev ? text.slice(prev.end, m.index) : '';
                                if (prev && (/^\s*$/.test(gap) || CITE_SEPARATOR_RX.test(gap))) {
                                    prev.nums = prev.nums.concat(nums);
                                    prev.end = m.index + m[0].length;
                                    continue;
                                }
                                groups.push({ start: m.index, end: m.index + m[0].length, nums: nums });
                            }
                            return groups;
                        }

                        function renderCitations(text, urls) {
                            const fragment = document.createDocumentFragment();
                            const groups = text ? citeGroups(text) : [];
                            if (!groups.length) {
                                if (text) {
                                    const s = document.createElement('span');
                                    s.className = 'sxng-chunk';
                                    s.textContent = text;
                                    fragment.appendChild(s);
                                }
                                return fragment;
                            }

                            let lastIdx = 0;
                            for (const g of groups) {
                                if (g.start > lastIdx) {
                                    const s = document.createElement('span');
                                    s.className = 'sxng-chunk';
                                    s.textContent = text.substring(lastIdx, g.start);
                                    fragment.appendChild(s);
                                }
                                appendCitationPill(fragment, g.nums, urls,
                                                       text.substring(g.start, g.end));
                                lastIdx = g.end;
                            }
                            if (lastIdx < text.length) {
                                const s = document.createElement('span');
                                s.className = 'sxng-chunk';
                                // Preserve whitespace by not trimming
                                s.textContent = text.substring(lastIdx);
                                fragment.appendChild(s);
                            }
                            return fragment;
                        }

                        function appendCitationPill(fragment, nums, urls, raw) {
                            /* Collapse duplicates: "[1, 1]" and "[1][1]" name one source, and
                               the "+N" counter must not promise a source the reader then sees
                               twice. Insertion order is kept so the first cited source leads
                               both the label and the menu. */
                            const seen = Object.create(null);
                            const picked = [];
                            const literal = [];
                            for (const n of nums) {
                                if (!Number.isInteger(n) || n < 1 || n > urls.length) { literal.push(n); continue; }
                                const cand = urls[n - 1];
                                if (!cand) { literal.push(n); continue; }
                                /* A url that is not an ordinary web link never becomes an
                                   href: the marker stays literal so the reader still sees
                                   the claim the model made. The links here come from engine
                                   results rather than from the model, so this should never
                                   fire -- which is exactly why it is cheap to keep. */
                                if (!SAFE_HREF.test(cand)) { literal.push(n); continue; }
                                if (seen[n]) continue;
                                seen[n] = true;
                                picked.push({ n: n, url: urls[n - 1], src: citeSourceAt(n - 1) });
                            }

                            /* Nothing resolvable: still draw a pill, never the raw marker.

                               Rendering "[1]" as text was the old behaviour and it failed
                               the reader twice over. It looked like markup the model had
                               been allowed to write, and it said nothing about why the
                               citation was empty -- when the ordinary reason is that the
                               engines were rate-limited and returned no organic results at
                               all, which is external, temporary, and worth knowing. A
                               degraded answer used to show 4.7% of its characters as raw
                               "[1][2] [5], [7]" noise across 31 of 36 real answers.

                               So the claim keeps its affordance and gains an explanation:
                               one muted pill per run, whose hover menu says the source
                               could not be resolved and names the engine failure when
                               SearXNG recorded one. The literal markers the model wrote
                               survive on __sxng_cite_text, so "Copy answer" still pastes
                               what the model was sent and a follow-up still round-trips
                               the same markers. */
                            if (!picked.length) {
                                fragment.appendChild(citeUnknownPillEl(nums, raw, urls));
                                return;
                            }

                            const wrap = document.createElement('span');
                            /* The resolved indices belong in the class name, not only in
                               JS state, because the streaming reconcile compares nodes by
                               nodeSig ("tagName|className|href"). A pill that grew from
                               "[1]" to "[1][2]" between two chunks would otherwise keep its
                               old node -- and with it a stale hover menu -- while its
                               children were quietly reconciled to the new shape. */
                            wrap.className = 'sxng-cite sxng-cite-' + picked.map((p) => p.n).join('-');

                            const btn = document.createElement('button');
                            btn.type = 'button';
                            btn.className = 'sxng-cite-btn';

                            /* The leading picked source, computed HERE rather than at the
                               label. The icon and the label are two renderings of one fact
                               -- "this badge is about en.wikipedia.org" -- and if the icon
                               were taken from picked[0] while the label walks forward to the
                               first entry with a parseable domain, a leading source with a
                               malformed url would put one site's favicon next to another
                               site's name. Both now come from the same variable, and the
                               suite asserts they agree. */
                            let lead = null;
                            let labelDomain = '';
                            for (const p of picked) {
                                const d = citeDomain(p.url);
                                if (d) { lead = p; labelDomain = d; break; }
                            }
                            btn.appendChild(citePillIconEl(lead && lead.src ? lead.src.f : ''));

                            /* The label is the leading source's domain and "+N" counts the
                               EXTRA SOURCES. Not distinct domains: "[1, 2]" citing two
                               articles on the same site is still two sources the reader has
                               to open, and hiding the count because the host repeats would
                               understate what the badge opens onto. */
                            btn.appendChild(citeTextEl('sxng-cite-label', labelDomain || 'sources'));
                            const extra = picked.length - 1;
                            if (extra > 0) btn.appendChild(citeTextEl('sxng-cite-more', '+' + extra));

                            const names = picked.map((p) => citeDomain(p.url)).join(', ');
                            btn.setAttribute('aria-label',
                                picked.length === 1 ? ('Source: ' + names) : (picked.length + ' sources: ' + names));
                            btn.setAttribute('aria-haspopup', 'menu');
                            wrap.appendChild(btn);

                            /* What the overlay needs, hung off the badge rather than kept in
                               a registry: the streaming reconcile destroys and recreates
                               these nodes on every pass, so any side table keyed by node
                               would leak, and the binding below delegates from the container
                               and must be able to recover the payload from the node it was
                               handed. */
                            wrap.__sxng_cite = { picked: picked, literal: literal };
                            /* The literal markers the model actually wrote, kept verbatim so
                               "Copy answer" pastes what the model was sent rather than the
                               chrome we drew on top of it. */
                            wrap.__sxng_cite_text = raw || picked.map((p) => '[' + p.n + ']').join('');
                            fragment.appendChild(wrap);
                        }

                        /* --------------------------------------------------------------------
                           THE MENU IS A BODY-LEVEL OVERLAY, not a child of the pill.

                           While collapsed, #sxng-answer-wrap carries a max-height with
                           overflow:hidden (one rule in the stylesheet; its exact value is
                           deliberately not restated here -- a number copied into prose goes
                           stale the day someone retunes the clamp). A menu inside the pill
                           would therefore be clipped the moment the answer ran past that
                           clamp -- the common case, and precisely when a menu is most
                           needed. A single
                           fixed-position overlay escapes every clipping and transformed
                           ancestor, and one shared node is cheaper than one per badge.
                           -------------------------------------------------------------------- */
                        const CITE_MENU_HIDE_MS = 160;
                        let citeOverlay = null;
                        let citeOwner = null;
                        let citeHideTimer = 0;

                        function citeOverlayEl() {
                            if (citeOverlay && citeOverlay.isConnected) return citeOverlay;
                            const el = document.createElement('div');
                            el.className = 'sxng-cite-menu';
                            el.setAttribute('role', 'menu');
                            document.body.appendChild(el);
                            citeOverlay = el;
                            /* Hover intent: leaving the badge or the menu starts a short
                               timer, and entering the other cancels it. Without this, the
                               diagonal path from badge to menu crosses dead space and the
                               menu vanishes before the pointer arrives. */
                            el.addEventListener('mouseenter', () => citeKeepOpen());
                            el.addEventListener('mouseleave', () => citeScheduleHide());
                            return el;
                        }

                        function citeBuild(picked, literal) {
                            const el = citeOverlayEl();
                            el.textContent = '';
                            for (const p of picked) {
                                if (p.unknown) { el.appendChild(citeUnknownRowEl(p)); continue; }
                                el.appendChild(citeItemEl(p.src, p.url, citeDomain(p.url)));
                            }
                            /* Keep unresolvable indices visible rather than dropping them: a
                               silently vanishing "[7]" would leave the reader wondering
                               whether the model invented it. */
                            if (literal.length) {
                                el.appendChild(citeTextEl('sxng-cite-state',
                                    literal.map((n) => '[' + n + ']').join(' ') + ' has no matching source'));
                            }
                            return el;
                        }

                        function citePosition(el, anchor) {
                            /* Reset first: a stale inline offset from the last badge would
                               compound with this one's geometry. */
                            el.style.left = '';
                            el.style.top = '';
                            const box = anchor.getBoundingClientRect();
                            const gap = 6;
                            const w = el.offsetWidth || 1;
                            const h = el.offsetHeight || 1;
                            const margin = 8;

                            /* Prefer below; flip above only when below does not fit and above
                               does. If neither fits, below wins with a scrollable menu, since
                               anchoring to the badge the reader is looking at matters more
                               than the last row. */
                            const below = box.bottom + gap;
                            const above = box.top - gap - h;
                            const top = (below + h > window.innerHeight - margin && above > margin)
                                ? above : below;

                            /* Keep it on screen horizontally: the answer column can be narrow
                               and the badge can sit near the right edge. */
                            let left = box.left;
                            if (left + w > window.innerWidth - margin) left = Math.max(margin, window.innerWidth - margin - w);
                            el.style.top = Math.round(Math.max(margin, Math.min(top, window.innerHeight - margin - h))) + 'px';
                            el.style.left = Math.round(left) + 'px';
                        }

                        function citeShow(anchor) {
                            const data = anchor.__sxng_cite;
                            if (!data || !data.picked.length) return;
                            citeKeepOpen();
                            const el = citeBuild(data.picked, data.literal);
                            el.classList.add('sxng-cite-menu-open');
                            citePosition(el, anchor);
                            citeOwner = anchor;
                        }

                        function citeHideNow() {
                            citeKeepOpen();
                            if (!citeOverlay) return;
                            citeOverlay.classList.remove('sxng-cite-menu-open');
                            citeOwner = null;
                        }

                        function citeKeepOpen() {
                            if (citeHideTimer) { clearTimeout(citeHideTimer); citeHideTimer = 0; }
                        }

                        function citeScheduleHide() {
                            citeKeepOpen();
                            citeHideTimer = setTimeout(citeHideNow, CITE_MENU_HIDE_MS);
                        }

                        /* Delegated from the answer container: badges are created and
                           destroyed by the streaming reconcile, so per-node listeners would
                           leak and would miss nodes added after this ran. */
                        function citeFromTarget(target) {
                            if (!target || !target.closest) return null;
                            return target.closest('.sxng-cite');
                        }

                        /* pointerover/pointerout rather than enter/leave: those are the
                           bubbling pair, and the listeners are delegated from the answer
                           container because the streaming reconcile replaces badges under
                           us. enter/leave would only ever fire on the container itself. */
                        function citeOnPointerOver(evt) {
                            const pill = citeFromTarget(evt.target);
                            if (!pill || pill === citeOwner) return;
                            citeShow(pill);
                        }

                        function citeOnPointerOut(evt) {
                            const pill = citeFromTarget(evt.target);
                            if (!pill || pill !== citeOwner) return;
                            /* Still inside the same badge (button to label) or moving into
                               the menu itself: not a leave. */
                            const to = evt.relatedTarget;
                            if (to && (pill.contains(to) || (citeOverlay && citeOverlay.contains(to)))) return;
                            citeScheduleHide();
                        }

                        /* Touch has no hover, and keyboard users cannot hover at all: tap and
                           focus open the same menu, and Escape or a tap elsewhere closes it. */
                        function citeOnActivate(evt) {
                            const pill = citeFromTarget(evt.target);
                            if (!pill) return;
                            if (citeOwner === pill) { citeHideNow(); return; }
                            citeShow(pill);
                        }

                        /* Set while we move focus ourselves. Returning focus to the badge
                           after closing fires focusin, which would immediately reopen the
                           menu -- so Escape appeared to do nothing at all. */
                        let citeSuppressFocus = false;

                        function citeOnFocusIn(evt) {
                            if (citeSuppressFocus) return;
                            const pill = citeFromTarget(evt.target);
                            if (pill) citeShow(pill);
                        }

                        function citeOnKeynav(evt) {
                            /* Tab out of the badge closes it, unless focus has travelled into
                               the menu -- which is the whole point of it being focusable. */
                            if (evt.key !== 'Tab' || !citeOwner) return;
                            const to = evt.relatedTarget;
                            if (to && citeOverlay && citeOverlay.contains(to)) return;
                            citeHideNow();
                        }

                        function citeOnDismiss(evt) {
                            if (evt.key === 'Escape') {
                                const was = citeOwner;
                                /* Only restore focus when closing would otherwise throw it
                                   away -- i.e. the reader had tabbed into the menu. A menu
                                   opened by hover or tap leaves focus where it was, and
                                   moving it there unbidden is both surprising and the
                                   reason the menu snapped straight back open. */
                                const inMenu = citeOverlay && document.activeElement
                                    && citeOverlay.contains(document.activeElement);
                                citeHideNow();
                                if (inMenu && was) {
                                    const b = was.querySelector('.sxng-cite-btn');
                                    if (b) {
                                        citeSuppressFocus = true;
                                        b.focus();
                                        citeSuppressFocus = false;
                                    }
                                }
                                return;
                            }
                            if (citeOverlay && evt.target && citeOverlay.contains(evt.target)) return;
                            if (citeFromTarget(evt.target)) return;
                            citeHideNow();
                        }

                        function citeOnScroll(evt) {
                            /* Registered in the capture phase, so this also fires when the
                               menu scrolls itself: element scroll events do not bubble, and
                               capture on window is the only way to learn that a nested
                               scroller moved. Closing is correct for every scroller except
                               one -- the menu cannot move away from its anchor, it is the
                               anchor's neighbour -- and a reader who drags it to reach the
                               seventh source was just told the answer was too long to read. */
                            if (citeOverlay && evt.target && citeOverlay.contains(evt.target)) return;
                            citeHideNow();
                        }

                        let citeDismissBound = false;

                        function citeBindDismiss() {
                            /* Must not depend on the overlay existing: it is created on the
                               first hover, long after this runs, so guarding on it left
                               Escape and click-outside permanently unbound. */
                            if (citeDismissBound) return;
                            citeDismissBound = true;
                            document.addEventListener('keydown', citeOnDismiss, true);
                            document.addEventListener('pointerdown', citeOnDismiss, true);
                            /* Scroll and resize move the badge but not the fixed overlay, so
                               the menu would drift away from its anchor; closing is cheaper
                               and less surprising than repositioning under the pointer. The
                               scroll handler is not citeHideNow itself -- see citeOnScroll. */
                            window.addEventListener('scroll', citeOnScroll, true);
                            window.addEventListener('resize', citeHideNow, true);
                        }


                        // Local patch (2026-09-29): render a safe markdown subset instead of
                        // plain text. Everything is built with createElement/textContent and
                        // the only tags ever created are the ones listed here, so markup that
                        // arrives from the model or from an injected search snippet stays
                        // inert text -- no innerHTML, no sanitizer dependency, same XSS
                        // posture as the original textContent renderer.
                        const makeCitationNodes = (token, urlList) => renderCitations(token, urlList);

                        /* Link alternative comes first so "[label](url)" wins over the
                           citation alternative (which would match the "[label]" part and
                           leave "(url)" as stray text). The url character class excludes
                           quotes, angle brackets and parentheses so a href can never
                           carry markup, and the scheme is pinned to http(s) so a model-
                           or snippet-authored "javascript:" target is inert text.
                           Group order: 2=label 3=url 4/5=bold 6/7=italic 8=code
                           9=citation -- every consumer below must match this. */

                        function mdLinkEl(label, url) {
                            const a = document.createElement('a');
                            // Defence in depth: the regex already pins the scheme, but a
                            // rewritten/normalised URL must still pass before it lands in
                            // an href. Anything else degrades to inert text.
                            if (!SAFE_HREF.test(url)) {
                                const s = document.createElement('span');
                                s.className = 'sxng-chunk';
                                s.textContent = label;
                                return s;
                            }
                            a.href = url;
                            a.target = '_blank';
                            a.rel = 'noopener noreferrer';
                            a.className = 'sxng-md-a';
                            // Plain text, not renderInline: a label containing "[1]" would
                            // otherwise nest an <a> inside this <a>.
                            a.textContent = label;
                            return a;
                        }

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
                                    /* Inline link, CommonMark-style destination: balanced
                                       parentheses are part of the URL (the Wikipedia
                                       "Foo_(bar)" shape), and a destination whose parens
                                       do not balance is NOT a link at all -- it stays
                                       literal text like marked/markdown-it. The old
                                       regex [^\s)]* stopped at the FIRST ')', truncating
                                       "Foo_(bar)" URLs and stranding a stray ")". */
                                    const lm = /^\[([^\]\n]*)\]\(/.exec(text.slice(i));
                                    if (lm) {
                                        let j = i + lm[0].length;
                                        while (j < n && /\s/.test(text[j])) j++;
                                        const destStart = j;
                                        let depth = 0;
                                        while (j < n && !/\s/.test(text[j])) {
                                            const ch = text[j];
                                            if (ch === '(') depth++;
                                            else if (ch === ')') {
                                                if (depth === 0) break;
                                                depth--;
                                            }
                                            j++;
                                        }
                                        // Optional whitespace between destination and ')'.
                                        let k = j;
                                        while (k < n && /\s/.test(text[k])) k++;
                                        if (depth === 0 && k < n && text[k] === ')') {
                                            pushPlain();
                                            toks.push({ t: 'link', label: lm[1], url: text.slice(destStart, j) });
                                            i = k + 1;
                                            continue;
                                        }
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


                        /* Adjacent citation markers become ONE badge.

                           The tokenizer emits a token per marker, so "[1][2]" and "[1] [2]"
                           arrive as two tokens -- grouping inside renderCitations cannot see
                           them together, because by then they are two independent nodes and
                           each would draw its own chip for one sentence. The merge therefore
                           has to happen here, while the token stream still shows them
                           side by side.

                           What may sit between them is decided by one question: does the
                           reader SEE anything there? Anything they cannot see is chrome
                           around the pair and the markers join into one badge:

                             * whitespace. The ordinary case.
                             * a dropped provenance marker. coalescePlain has already
                               removed the "[*]", so nothing visible separates the two.
                             * a lone comma. A model that means one claim with two
                               references writes them as a list -- "averages $21,549 [5],
                               [22]" -- and the reader is not being told two separate
                               things; the comma is punctuation around the pair exactly as
                               the space is. A chip per marker renders that as
                               "(cargurus.com), (caranddriver.com)" where one badge reading
                               "(cargurus.com +1)" is the honest picture. This was the whole
                               of the measured problem: the only separator observed in 59
                               live answers, 18 pairs across 3 of them.
                             * an emphasis wrapper that holds nothing but a badge. After
                               pairEmphasis, "**[1]** **[2]**" is two <strong> elements
                               each containing one pill and no text, with a space between
                               them -- two chips bolted onto one clause, which is exactly
                               the complaint above in a different costume. Deleting the
                               wrapper costs the reader nothing they can see: the wrapper
                               holds no text of its own, and .sxng-cite-btn sets its own
                               font-weight, so the badge looks the same bold or not.

                           What blocks a merge is anything the reader can see. "sells 5% [1],
                           ships 10% [2]" keeps two badges -- the gap there holds a claim,
                           not just punctuation. A semicolon is excluded on purpose: it joins
                           independent clauses often enough that two badges is the correct
                           reading, and no semicolon-separated pair appeared in the corpus to
                           argue otherwise.

                           An unmatched "**" is literal text, so it must not be treated as
                           chrome. That is decided here rather than at the delimiter pass:
                           this function runs AFTER pairEmphasis, so by now an invisible run
                           has already become a 'node' token and a visible one is still a
                           'delim'/'text' token. Both kinds were indistinguishable upstream,
                           which is what made the earlier version of this rule refuse to
                           merge across emphasis at all.

                           Both halves of the rule must be honoured in citeGroups too, which
                           re-groups the combined marker text -- a rule kept in one of the
                           two places is a rule that does not exist. */
                        function coalesceCites(toks) {
                            /* A run that holds nothing but one badge. Structural rather
                               than textual: the badge's own label is text, so comparing
                               textContent against nothing would never match, while asking
                               whether the wrapper has exactly one child and that child is
                               the pill asks the right question -- does the wrapper own any
                               visible character of its own. */
                            const isPillOnlyNode = (tk) => tk.t === 'node' && !!tk.node
                                && tk.node.childNodes.length === 1
                                && tk.node.firstChild.nodeType === 1
                                && tk.node.firstChild.classList
                                && tk.node.firstChild.classList.contains('sxng-cite');
                            const isCiteEnd = (tk) => tk.t === 'cite' || isPillOnlyNode(tk);
                            const isCiteGap = (tk) => tk.t === 'ws'
                                || (tk.t === 'text' && CITE_SEPARATOR_RX.test(tk.v));
                            /* The markers a citation contributes, in the form the model
                               wrote them: a 'cite' token carries its own text, and a badge
                               built inside an emphasis run keeps the literal markers it
                               replaced on __sxng_cite_text for the copy contract -- which
                               is the same string the merge has to reproduce, so the paste
                               contract survives the join. */
                            const citeTextOf = (tk) => {
                                if (tk.t === 'cite') return tk.v;
                                /* The marker string hangs off the badge, not the emphasis
                                   wrapper that happens to hold it -- see
                                   __sxng_cite_text where the pill is built. */
                                const pill = tk.node && tk.node.firstChild;
                                return (pill && pill.__sxng_cite_text) || '';
                            };

                            const merged = [];
                            for (const tk of toks) {
                                if (tk.t === 'cite' || isPillOnlyNode(tk)) {
                                    const head = citeTextOf(tk);
                                    /* Walk back over chrome. Whitespace is held as 'ws'
                                       rather than 'text' precisely so a merge can tell
                                       "spacing that turned out to sit between two
                                       citations" from ordinary prose spacing. */
                                    let j = merged.length;
                                    while (j > 0 && isCiteGap(merged[j - 1])) j--;
                                    /* Both sides must actually carry their marker text.
                                       The joined string becomes the copy contract for the
                                       merged badge, so merging onto a badge that has none
                                       would delete markers the model wrote -- pasting the
                                       answer would quietly lose a citation. Leaving them
                                       as two chips costs a little tidiness; losing a
                                       citation is not on the table. */
                                    const tail = (j > 0 && isCiteEnd(merged[j - 1])) ? citeTextOf(merged[j - 1]) : '';
                                    if (head && tail) {
                                        /* The gap is rebuilt from the tokens being
                                           absorbed, so the joined marker string stays
                                           what the reader saw between the two chips
                                           ("[1], [2]" pastes as "[1], [2]", and
                                           citeGroups applies the same adjacency rule to
                                           it). */
                                        const gap = merged.slice(j).map((x) => x.v).join('');
                                        merged[j - 1] = { t: 'cite', v: tail + gap + head };
                                        merged.length = j;
                                        continue;
                                    }
                                    if (tk.t === 'cite') { merged.push(tk); continue; }
                                }
                                /* Held as 'ws' rather than 'text' so a later merge can tell
                                   "whitespace that turned out to sit between two citations"
                                   from whitespace that is ordinary prose spacing. */
                                if (tk.t === 'text' && tk.v && /^\s+$/.test(tk.v)) {
                                    merged.push({ t: 'ws', v: tk.v });
                                    continue;
                                }
                                merged.push(tk);
                            }
                            /* Whitespace that never ended up between two citations is real
                               text and must render: dropping it would weld words together. */
                              return merged.map((tk) => (tk.t === 'ws' ? { t: 'text', v: tk.v } : tk));
                        }

                        function buildInlineNodes(toks, chunkPlain) {
                            const raw = chunkPlain === false;
                            const frag = document.createDocumentFragment();
                            for (const tk of coalesceCites(coalescePlain(toks))) {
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

                        function mdBlockEl(tag, cls, text, urlList) {
                            const el = document.createElement(tag);
                            el.className = cls;
                            el.appendChild(renderInline(text, urlList));
                            return el;
                        }

                        /* An hr line ("---"), which also matches a bullet marker, so every
                           block branch (and the table rules) must test it first. */
                        const mdIsBreakLine = (s) => /^\s*([-*_])\s*\1\s*\1[\s-*_]*$/.test(s);

                        /* ---- Fenced code blocks (``` / ~~~), shared by the one-shot
                           renderer and the streaming path.

                           There was no fence rule at all, so model output like

                               ```json
                               { "agent": { "always_allow_tool_actions": true } }
                               ```

                           fell through to the paragraph branch and printed the fences
                           and all as raw text. Two things matter here:

                           1. The body must be LITERAL. It must never go through
                              renderInline(), or a "[5]" inside a snippet becomes a
                              citation link and "**" inside JSON becomes bold -- both
                              corrupt the code the user is meant to copy.
                           2. Indentation, blank lines and pipe/heading characters are
                              all meaningful inside a fence, so a fence also ends any
                              open table or list (isMdBlockStart) and its content must
                              bypass the block classifier entirely.

                           Indented (4-space) code blocks are deliberately NOT added:
                           the classifier must stay total, and the 4-space test already
                           lives only in mdDelimiterAligns for that reason. */
                        const mdFenceOpen = (line) => {
                            if (!line) return null;
                            const m = line.match(/^(\s{0,3})(`{3,}|~{3,})(.*)$/);
                            if (!m) return null;
                            // A backtick fence's info string cannot contain a backtick
                            // (that would be inline code, not a fence).
                            if (m[2][0] === '`' && m[3].includes('`')) return null;
                            const info = m[3].trim();
                            return { marker: m[2], lang: info ? info.split(/\s+/)[0] : '' };
                        };

                        // A closing fence: same character, at least as long as the
                        // opening one, and carrying no info string.
                        const mdFenceClose = (line, marker) => {
                            if (!line || !marker) return false;
                            const m = line.match(/^(\s{0,3})(`{3,}|~{3,})[ \t]*$/);
                            if (!m || m[2][0] !== marker[0]) return false;
                            return m[2].length >= marker.length;
                        };

                        /* De-indent one fence body line by the opening fence's own
                           indent. Shared so the one-shot renderer and the streaming
                           caller strip by the SAME rule and can never disagree.
                           Applies to BOTH marker types: mdFenceOpen accepts up to
                           3 spaces of indent for ~~~ exactly as for ```. */
                        const mdFenceDedent = (line, strip) =>
                            strip > 0 && line.startsWith(' '.repeat(strip)) ? line.slice(strip) : line;

                        /* Icon markup shared by the button's initial state, its
                           copied state, and the reset back — three places that must
                           agree, so they name one constant each. */
                        const CODE_COPY_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M16 1H4C2.9 1 2 1.9 2 3V17H4V3H16V1M19 5H8C6.9 5 6 5.9 6 7V21C6 22.1 6.9 23 8 23H19C20.1 23 21 22.1 21 21V7C21 5.9 20.1 5 19 5M19 21H8V7H19V21Z"/></svg>';
                        const CODE_COPIED_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 16.17L4.83 12L3.41 13.41L9 19L21 7L19.59 5.59L9 16.17Z"/></svg>';

                        /* The card around a code block, mirroring the table card.

                           The header row holds the visible language label and the copy
                           button, and exists only when there is something to show:
                           an unlabeled fence contributes no header at all, which keeps
                           the common inline-ish case at one node and means CSS never
                           has to hide an empty bar. The language also still rides on the
                           wrapper as data-lang so tests and any future styling hook can
                           read it without depending on the header's shape. */
                        function mdCodeBlockEl(body, lang) {
                            const pre = document.createElement('pre');
                            pre.className = 'sxng-md-pre';
                            const code = document.createElement('code');
                            code.className = 'sxng-md-codeblock';
                            // textContent, never renderInline: the body is literal.
                            code.textContent = body;
                            pre.appendChild(code);
                            const wrap = document.createElement('div');
                            wrap.className = 'sxng-md-code-wrap';
                            if (lang) wrap.setAttribute('data-lang', lang);
                            wrap.appendChild(mdCodeHeaderEl(lang));
                            wrap.appendChild(pre);
                            return wrap;
                        }

                        /* The header's only DOM child is the button; the language label
                           is generated content (see the CSS ::before), not a text node.
                           That matters for the footer's "copy whole answer", which walks
                           the rendered tree collecting text: a real label node would
                           paste a stray "json" into the copied answer. Generated content
                           is invisible to that walk.
                           data-lang is duplicated onto the header because attr() in a
                           pseudo-element resolves against the element the pseudo belongs
                           to, not an ancestor. The wrapper's data-lang stays the source
                           of truth for tests and any other consumer.

                           The handler is attached to the button itself rather than
                           delegated from the document: this helper is injected once per
                           rendered answer card, so a document-level listener would be
                           registered once per card and fire once per card on every
                           click. Owning the listener here also means the button can
                           never be rendered without its handler. */
                        function mdCodeHeaderEl(lang) {
                            const header = document.createElement('div');
                            header.className = 'sxng-md-code-head';
                            if (lang) header.setAttribute('data-lang', lang);
                            header.appendChild(mdCodeCopyBtnEl());
                            return header;
                        }

                        function mdCodeCopyBtnEl() {
                            const btn = document.createElement('button');
                            // type=button: an answer can be rendered inside a form on the
                            // results page and must never submit it.
                            btn.type = 'button';
                            btn.className = 'sxng-code-copy';
                            btn.title = 'Copy code to clipboard';
                            btn.setAttribute('aria-label', 'Copy code to clipboard');
                            btn.innerHTML = CODE_COPY_ICON;
                            btn.addEventListener('click', () => {
                                const wrap = btn.closest('.sxng-md-code-wrap');
                                if (wrap) copyCodeBlock(wrap, btn);
                            });
                            return btn;
                        }

                        /* Copy VERBATIM from the <code> element's textContent.
                           Deliberately not re-derived from the source string or read
                           back out of innerHTML: the body was written with textContent,
                           so what the user sees is exactly what lands on the clipboard
                           -- indentation, blank lines and quotes included, with no
                           chance of dragging fence markers or an HTML entity along. */
                        function copyCodeBlock(wrap, btn) {
                            const code = wrap.querySelector('code.sxng-md-codeblock');
                            if (!code) return;
                            const text = code.textContent;
                            const undo = () => {
                                btn.innerHTML = CODE_COPY_ICON;
                                btn.classList.remove('sxng-code-copy-done');
                            };
                            const flash = () => {
                                btn.innerHTML = CODE_COPIED_ICON;
                                btn.classList.add('sxng-code-copy-done');
                                clearTimeout(btn.__copyTimer);
                                btn.__copyTimer = setTimeout(undo, 1600);
                            };
                            const fail = () => {
                                btn.classList.add('sxng-code-copy-failed');
                                clearTimeout(btn.__copyTimer);
                                btn.__copyTimer = undo;
                                btn.__copyTimer();
                            };
                            // navigator.clipboard requires a secure context, and SearXNG
                            // is very often plain http:// on a LAN where it is simply
                            // absent. The fallback is load-bearing, not decoration.
                            if (navigator.clipboard && window.isSecureContext) {
                                navigator.clipboard.writeText(text).then(flash).catch(() => legacyCopy(text, flash, fail));
                            } else {
                                legacyCopy(text, flash, fail);
                            }
                        }

                        function legacyCopy(text, onSuccess, onFail) {
                            let ta = null;
                            try {
                                ta = document.createElement('textarea');
                                ta.value = text;
                                ta.setAttribute('readonly', '');
                                ta.setAttribute('aria-hidden', 'true');
                                // Offscreen rather than display:none -- some browsers
                                // refuse to copy from a non-rendered element.
                                ta.style.position = 'fixed';
                                ta.style.top = '-1000px';
                                ta.style.left = '-1000px';
                                ta.style.opacity = '0';
                                document.body.appendChild(ta);
                                ta.select();
                                ta.setSelectionRange(0, ta.value.length);
                                const done = document.execCommand && document.execCommand('copy');
                                if (done) onSuccess(); else onFail();
                                return done;
                            } catch (e) {
                                onFail();
                                return false;
                            } finally {
                                if (ta && ta.parentNode) ta.parentNode.removeChild(ta);
                            }
                        }

                        // Streaming appends one source line at a time into the open
                        // block; the newline separator is only needed once it has body.
                        function appendCodeLine(codeEl, line) {
                            /* Track appended lines SEPARATELY from textContent: a leading
                               BLANK line leaves textContent empty, but the next line
                               still owes it a separator, or the streamed body loses the
                               blank line the one-shot join('\n') keeps and the two
                               paths disagree on the same input. */
                            const hasBody = (codeEl.__sxngLines || 0) > 0 || codeEl.textContent.length > 0;
                            if (hasBody) codeEl.appendChild(document.createTextNode('\n'));
                            codeEl.appendChild(document.createTextNode(line));
                            codeEl.__sxngLines = (codeEl.__sxngLines || 0) + 1;
                        }

                        // The <code> inside a committed code card: the streaming path
                        // appends into this, and the preview mirrors the same shape.
                        function mdCodeContentEl(pre) {
                            return pre ? (pre.querySelector('code.sxng-md-codeblock') || pre.firstElementChild) : null;
                        }

                        /* ---- GFM table grammar, shared by the one-shot renderer and the
                           streaming path so the two can never disagree.

                           A table is identified by its DELIMITER row, not by pipes around
                           every cell. The previous test (/^\s*\|.*\|\s*$/ on every line)
                           required a leading AND trailing pipe, so the very common model
                           output

                               Celebrity Quotes | Attributed | Source
                               :--- | :--- | :---

                           was rendered as raw text. Diffed against marked and
                           markdown-it (see the notes in the repo memory). */

                        // Split a row on unescaped pipes, dropping one optional outer pipe
                        // on each side. "\|" is a literal pipe inside a cell, so it is
                        // stashed away before splitting and restored after.
                        const mdRowCells = (line) => {
                            const ESC = '\u0000';
                            const s = line.trim().replace(/\\\|/g, ESC);
                            const body = s.replace(/^\|/, '').replace(/\|$/, '');
                            return body.split('|').map(c => c.trim().split(ESC).join('|'));
                        };

                        // A row exists only if it carries a pipe that is not escaped.
                        const hasRowPipe = (line) => {
                            for (let i = 0; i < line.length; i++) {
                                if (line[i] === '\\') { i++; continue; }
                                if (line[i] === '|') return true;
                            }
                            return false;
                        };

                        /* The delimiter row: one cell per column of dashes with optional
                           colon markers. Returns the alignment array, or null when the line
                           is not a delimiter. A colon makes the cell unambiguous so ":-" and
                           ":-:" are accepted (both reference parsers accept them); without a
                           colon at least two dashes are required, because "- | -" is also a
                           legitimate bullet list and no model writes a one-dash separator. */
                        const mdDelimiterAligns = (line) => {
                            if (!line || !line.includes('-')) return null;
                            // Indented 4+ spaces is a code block in markdown, not a table.
                            if (/^ {4,}/.test(line)) return null;
                            const cells = mdRowCells(line);
                            if (!cells.length) return null;
                            const aligns = [];
                            for (const c of cells) {
                                /* m[1] leading colon, m[2] the dashes, m[3] trailing colon:
                                   adding the dashes as its own group shifted the trailing
                                   colon, so both consumers below read m[3], not m[2]. */
                                const m = c.match(/^(:?)(-+)(:?)$/);
                                if (!m) return null;
                                /* A bare "-" with no colon is too weak to call a delimiter
                                   ("- | -" is also a valid bullet list); a colon makes the
                                   cell unambiguous, so ":-" / "-:" / ":-:" pass on a single
                                   dash, which is the form models emit most often. */
                                if (!m[1] && !m[3] && m[2].length < 2) return null;
                                aligns.push(m[1] && m[3] ? 'center' : m[3] ? 'right' : m[1] ? 'left' : '');
                            }
                            return aligns;
                        };

                        // Unescaped pipe count, used to judge how table-like a partial
                        // line is while it is still being streamed.
                        const countRowPipes = (line) => {
                            let c = 0;
                            for (let i = 0; i < line.length; i++) {
                                if (line[i] === '\\') { i++; continue; }
                                if (line[i] === '|') c++;
                            }
                            return c;
                        };

                        /* Which partial tails must NOT be previewed. Held: a leading pipe,
                           or 2+ pipes (the shape of "A | B | C"), or a delimiter being
                           typed. NOT held: a single pipe, i.e. prose like "TCP | UDP
                           compared" -- holding that would freeze the preview until the
                           newline lands. A single-pipe line that turns out to be a header
                           costs one block of re-render, which beats a visible stall. */
                        const mdTablePreviewHeld = (line) => {
                            if (!line.trim() || isMdBlockStart(line)) return false;
                            if (/^\s*\|/.test(line)) return true;
                            return countRowPipes(line) >= 2;
                        };

                        // Lines that start another block always end a table. Both reference
                        // parsers stop a table at a heading, list, quote or rule. A fence is
                        // here too: code content is literal, so a fence must not be absorbed
                        // as a table row or a list item.
                        const isMdBlockStart = (line) => /^(#{1,4})\s/.test(line)
                            || /^\s*>/.test(line)
                            || /^\s*([-*+]|\d+[.)])\s+/.test(line)
                            || mdIsBreakLine(line)
                            || !!mdFenceOpen(line);

                        // A body row: still text, carries a pipe, and does not open a block.
                        // Deliberately stricter than GFM, which also absorbs a pipe-less
                        // line as a one-cell row -- a trailing sentence like "Hope that
                        // helps." would then be swallowed into the table.
                        const mdTableRowContinues = (line) => !!line.trim()
                            && hasRowPipe(line)
                            && !isMdBlockStart(line);

                        // Header candidate for the streaming lookahead: needs a pipe and
                        // must not already be another block, nor a delimiter itself.
                        const mdTableCandidate = (line) => !!line.trim()
                            && hasRowPipe(line)
                            && !isMdBlockStart(line)
                            && !mdDelimiterAligns(line);

                        /* Alignment is per-column state the streaming path needs when it
                           appends a row line at a time; a WeakMap keyed by the <table>
                           keeps it out of the DOM. */
                        const mdTableAligns = new WeakMap();

                        /* Shared by the one-shot renderer and the streaming path so the
                           two can never drift apart. */
                        function mdTableRow(cells, aligns, header, urlList) {
                            const cols = aligns.length || cells.length;
                            const tr = document.createElement('tr');
                            for (let c = 0; c < cols; c++) {
                                // Pad short rows and drop extras so every row matches the
                                // header width, the way a real GFM renderer pads them.
                                const cell = document.createElement(header ? 'th' : 'td');
                                const al = aligns[c];
                                if (al) cell.className = 'sxng-md-al-' + al;
                                cell.appendChild(renderInline(cells[c] || '', urlList));
                                tr.appendChild(cell);
                            }
                            return tr;
                        }

                        // Explicit tbody: a table built with createElement() has no tBodies
                        // at all (the implicit one only exists for parsed markup), so
                        // tBodies[0] is undefined there. Idempotent for parsed tables.
                        function mdTableBody(table) {
                            return table.tBodies.length ? table.tBodies[0] : table.appendChild(document.createElement('tbody'));
                        }

                        // Is the line at index i a table header? Only true when the line
                        // below is a delimiter with the same column count.
                        const mdTableStartAt = (lines, i) => {
                            const line = lines[i];
                            if (!line || !line.trim() || !hasRowPipe(line) || isMdBlockStart(line)) return null;
                            const aligns = mdDelimiterAligns(lines[i + 1] || '');
                            if (!aligns || mdRowCells(line).length !== aligns.length) return null;
                            return aligns;
                        };

                        /* One classifier feeds both the dispatch loop and the paragraph
                           continuation test. Deriving both from here is what guarantees
                           progress: a line no branch claims would otherwise stall the
                           cursor forever. */
                        const mdBlockKindAt = (lines, i) => {
                            const line = lines[i];
                            if (!line.trim()) return 'blank';
                            /* Fenced code first: inside a fence every character is
                               literal, so nothing else may claim these lines. */
                            if (mdFenceOpen(line)) return 'fence';
                            if (/^(#{1,4})\s+/.test(line)) return 'heading';
                            if (mdIsBreakLine(line)) return 'break';
                            if (/^\s*>/.test(line)) return 'quote';
                            if (mdTableStartAt(lines, i)) return 'table';
                            if (/^\s*[-*+]\s+/.test(line)) return 'ul';
                            if (/^\s*\d+[.)]\s+/.test(line)) return 'ol';
                            return 'para';
                        };

                        function renderTable(headerLine, aligns, bodyLines, urlList) {
                            const table = document.createElement('table');
                            table.className = 'sxng-md-table';
                            mdTableAligns.set(table, aligns);
                            const body = mdTableBody(table);
                            body.appendChild(mdTableRow(mdRowCells(headerLine), aligns, true, urlList));
                            bodyLines.forEach((l) => body.appendChild(mdTableRow(mdRowCells(l), aligns, false, urlList)));
                            return mdTableWrapEl(table);
                        }

                        /* The card wrapper around a table. Both the one-shot renderer and
                           the streaming path build tables, and the streaming path has to
                           reach the <table> through the card when a later row extends it,
                           so the shape is defined once and unwrapped by one helper. */
                        function mdTableWrapEl(table) {
                            try {
                                const wrap = document.createElement('div');
                                wrap.className = 'sxng-md-table-wrap';
                                wrap.appendChild(table);
                                return wrap;
                            } catch (e) {
                                // A <table> parsed from markup owns an implicit <tbody>;
                                // appending that table to the div is a HierarchyRequestError
                                // and the throw would abort the whole answer render. The
                                // separators still come from the row borders, so losing the
                                // rounded card is all this costs.
                                return table;
                            }
                        }

                        /* The inverse: the element the streaming merge logic has to look at
                           for a committed block, i.e. the table inside its card. The code
                           card unwraps to its <pre>, which is where streamed lines land.
                           The code card is looked up by class rather than by position:
                           it now has a header row ahead of the <pre>, so a
                           firstElementChild here would hand back the header and the
                           streamed lines would have nowhere to go. */
                        function mdStreamBlockEl(el) {
                            if (!el || !el.classList) return null;
                            if (el.classList.contains('sxng-md-table-wrap')) return el.firstElementChild;
                            if (el.classList.contains('sxng-md-code-wrap')) return el.querySelector('pre.sxng-md-pre');
                            return el;
                        }

                        function renderMarkdown(text, urlList) {
                            const frag = document.createDocumentFragment();
                            const lines = String(text).replace(/\r\n/g, '\n').split('\n');
                            /* A "---" line is ALSO a bullet marker ("- - -"), so a
                               paragraph's continuation loop used to swallow it and the
                               break never became an <hr>. Every block branch must test
                               it first.

                               The prompt no longer asks for a break between the first and
                               second section (measured: 0 breaks across 9 live generations
                               after the ask was removed, down from 3 of 5 before). Support
                               still has to stay here, because this is the path that replays
                               answers the OLD prompt produced: renderCached() and the
                               message-edit renderer both call renderMarkdown() directly, so
                               every cached answer carrying a section break renders through
                               this branch until its TTL expires. Deleting it would break
                               already-stored answers with no code change to attribute it to. */
                            let i = 0;
                            while (i < lines.length) {
                                const line = lines[i];
                                const kind = mdBlockKindAt(lines, i);
                                if (kind === 'blank') { i++; continue; }

                                if (kind === 'heading') {
                                    const head = line.match(/^(#{1,4})\s+(.*)$/);
                                    /* Strip an optional closing run of hashes
                                       ("## Closed ##" -> "Closed"), matching both
                                       reference parsers. A trailing "#" with no
                                       space before it ("## C#") is NOT a closer and
                                       must survive, hence the whitespace/end guard.
                                       Done here rather than in the regex so the
                                       level capture above stays untouched. */
                                    /* A closing-hash-ONLY run ("## ##") is an empty
                                       heading (CommonMark/markdown-it): the opener's
                                       own whitespace was already consumed by the
                                       capture above, so the whitespace-guarded
                                       replace below can never see it. */
                                    head[2] = /^#+\s*$/.test(head[2])
                                        ? ''
                                        : head[2].replace(/\s+#+\s*$/, '').trimEnd();
                                    // Carry the source level so CSS can size h1..h4 on a
                                    // visible scale instead of flattening every heading
                                    // to one size.
                                    const hlvl = 'sxng-md-h sxng-md-h-' + head[1].length;
                                    frag.appendChild(mdBlockEl('div', hlvl, head[2], urlList)); i++; continue;
                                }

                                if (kind === 'break') {
                                    const hr = document.createElement('hr'); hr.className = 'sxng-md-hr';
                                    frag.appendChild(hr); i++; continue;
                                }

                                /* Fenced code: consume everything up to the matching
                                   close with NO inline rendering, so "[5]", "**" and
                                   "| a | b |" inside a snippet stay exactly as the
                                   model wrote them. Blank lines are legal content, not
                                   a block break, which is why the loop below reads raw
                                   lines instead of consulting the classifier.
                                   As in GFM, a fence left unclosed swallows the rest of
                                   the input rather than leaking the body as prose.
                                   Content is de-indented by the opening fence's own
                                   indent so a fence nested under a list keeps working
                                   while a stray 4-space shift does not misalign it. */
                                if (kind === 'fence') {
                                    const open = mdFenceOpen(line);
                                    /* De-indent by the opener's own indent for BOTH
                                       marker types: the old backtick-only gate made
                                       an indented ~~~ fence keep its body indent
                                       while an identical ``` fence lost it. */
                                    const strip = line.match(/^\s*/)[0].length;
                                    const body = [];
                                    i++;
                                    while (i < lines.length && !mdFenceClose(lines[i], open.marker)) {
                                        const cl = lines[i];
                                        body.push(mdFenceDedent(cl, strip));
                                        i++;
                                    }
                                    // Consume the closing fence if one was present.
                                    if (i < lines.length) i++;
                                    frag.appendChild(mdCodeBlockEl(body.join('\n'), open.lang));
                                    continue;
                                }

                                // Blockquote: consecutive "> " lines merge into one block,
                                // each becoming its own <p> inside it.
                                if (kind === 'quote') {
                                    const bq = document.createElement('blockquote');
                                    bq.className = 'sxng-md-quote';
                                    while (i < lines.length && /^\s*>/.test(lines[i])) {
                                        const content = lines[i].replace(/^\s*>\s?/, '');
                                        if (content.trim()) bq.appendChild(mdBlockEl('p', '', content, urlList));
                                        i++;
                                    }
                                    frag.appendChild(bq); continue;
                                }

                                if (kind === 'table') {
                                    const aligns = mdTableStartAt(lines, i);
                                    const body = [];
                                    i += 2;   // header + delimiter
                                    while (i < lines.length && mdTableRowContinues(lines[i])) { body.push(lines[i]); i++; }
                                    frag.appendChild(renderTable(line, aligns, body, urlList));
                                    continue;
                                }

                                if (kind === 'ul') {
                                    const ul = document.createElement('ul'); ul.className = 'sxng-md-list';
                                    while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i]) && !mdIsBreakLine(lines[i])) {
                                        ul.appendChild(mdBlockEl('li', 'sxng-md-li', lines[i].replace(/^\s*[-*+]\s+/, ''), urlList));
                                        i++;
                                    }
                                    frag.appendChild(ul); continue;
                                }

                                if (kind === 'ol') {
                                    const ol = document.createElement('ol'); ol.className = 'sxng-md-list';
                                    /* Record the first item's ordinal so the list keeps
                                       counting from it ("3. a / 4. b" must render 3.,
                                       4., not 1., 2.). Both "3." and "2)" markers are
                                       legal; only a non-1 start needs the attribute. */
                                    const firstNum = lines[i].match(/^\s*(\d+)[.)]\s+/);
                                    if (firstNum && Number(firstNum[1]) !== 1) {
                                        ol.setAttribute('start', String(Number(firstNum[1])));
                                    }
                                    while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
                                        ol.appendChild(mdBlockEl('li', 'sxng-md-li', lines[i].replace(/^\s*\d+[.)]\s+/, ''), urlList));
                                        i++;
                                    }
                                    frag.appendChild(ol); continue;
                                }

                                /* Continuation asks the same classifier the dispatcher
                                   used, so any line that would open a block ends the
                                   paragraph and the cursor always advances. */
                                const para = [];
                                while (i < lines.length && mdBlockKindAt(lines, i) === 'para') {
                                    para.push(lines[i].trim()); i++;
                                }
                                if (para.length) frag.appendChild(mdBlockEl('div', 'sxng-md-p', para.join(' '), urlList));
                            }
                            return frag;
                        }
'''
