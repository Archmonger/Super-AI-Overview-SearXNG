"""The per-answer frontend script template.

``__TOKEN__`` placeholders are substituted by ``post_search`` with JSON-encoded
values; the template is never served with the placeholders intact.
"""

FRONTEND_JS_TEMPLATE = r"""
(async () => {
    const is_interactive = __IS_INTERACTIVE__;
    const q_init = __JS_Q__;
    const lang_init = __JS_LANG__;
    let urls = __JS_URLS__;
    /* Emitted by the server rather than written out here: these must match the
       Python constants byte for byte, and a literal typed in two languages is a
       literal that drifts the first time one side is edited. */
    const RSX_OPEN = __RESEARCH_OPEN__;
    const RSX_CLOSE = __RESEARCH_CLOSE__;
    /* Per-source display metadata for the citation pill, index-parallel with
       `urls` (see _citation_sources). May legitimately be empty: an answer
       replayed from the server-side cache has prose but no sources, since
       storing caller-supplied URLs would let any tk holder poison what [3]
       links to for everyone. The pill degrades to the plain "[1]" then. */
    let sources = __JS_SOURCES__;

    const b64_init = __B64_CONTEXT__;
    const tk_init = __TK__;
    const script_root = __SCRIPT_ROOT__;
    const decodeB64 = (b64) => {
        const bin = atob(b64);
        const u8 = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
        return new TextDecoder().decode(u8);
    };
    const conversation = {
        originalQuery: q_init,
        originalContext: decodeB64(b64_init),
        originalSources: [...urls],
        /* Same reason, different list: a follow-up concatenates fresh per-source
           metadata onto `sources`, so the set the first answer cited is not
           recoverable later. Without this snapshot an edited turn would
           re-answer with truncated metadata and every badge would resolve
           against the wrong source. */
        originalSourceMeta: (typeof sources !== 'undefined' && Array.isArray(sources))
            ? [...sources] : [],
        turns: [{role: 'user', content: q_init, ts: Date.now()}]
    };
    const box = document.getElementById('sxng-stream-box');
    const data = document.getElementById('sxng-stream-data');
    const answerWrap = document.getElementById('sxng-answer-wrap');
    const answersContainer = box.closest('#answers');
    if (answersContainer) answersContainer.classList.add('sxng-super-ai-overview-container');
    const wrapper = box.closest('.answer');
    if (wrapper) wrapper.style.display = 'none';
    let isStreaming = false;

    let pageIsUnloading = false;
    const _markUnloading = () => { pageIsUnloading = true; };
    window.addEventListener('pagehide', _markUnloading);
    window.addEventListener('beforeunload', _markUnloading);

    /* Two different questions, and collapsing them into one measurement produced a
       real wart: "should the clamp be released?" is NOT the same as "is anything
       cut off?".

       Is anything cut off -- measured on the clipping BOX, since the interactive
       row is inside it now. This decides whether the Show more pill is offered.
       Anything at all being cut (answer text, or the row) means the reader needs
       the control, so the answer element alone would under-count here. */
    const isAnswerClipped = () => !!answerWrap
        && answerWrap.classList.contains('sxng-collapsed')
        && answerWrap.scrollHeight > answerWrap.clientHeight + 1;

    /* Should the clamp be released -- measured on the ANSWER only. The clamp
       exists to hide a long ANSWER; if the answer fits inside it, there is
       nothing to reveal, and the clamp must go even when the answer plus the
       action row together exceed the clamp. Measuring the box instead would
       leave a short answer "collapsed" with a Show more pill over a fully
       visible answer,
       where clicking it reveals no extra prose -- only the copy/regenerate row. */
    const answerFitsInClamp = () => !!answerWrap
        && !!data && data.offsetHeight <= answerWrap.clientHeight + 10;

    const refreshOverflowState = () => {
        if (!answerWrap) return;
        if (isAnswerClipped()) answerWrap.classList.add('sxng-is-overflowing');
        else answerWrap.classList.remove('sxng-is-overflowing');
    };

    /* One end-of-stream decision point, used by every caller: drop the clamp if
       there is nothing left to reveal, otherwise make sure the pill is offered
       for whatever IS cut off. Both branches are reachable and neither is a
       no-op for the other, so removing either measurement is observable. */
    const updateShowMore = () => {
        if (!answerWrap) return;
        if (answerWrap.classList.contains('sxng-collapsed') && answerFitsInClamp()) {
            answerWrap.classList.remove('sxng-collapsed');
            answerWrap.classList.remove('sxng-is-overflowing');
            return;
        }
        refreshOverflowState();
    };

    /* Showing the interactive row is the one change that can create overflow AFTER
       the stream has finished: the row is inside the clipping box, and it only
       appears once the model stops. The end-of-stream caller runs this BEFORE
       updateShowMore(), so both measurements are taken with the row present --
       otherwise a short answer that gained a footer would be left clipped with the
       pill never offered, stranding copy, regenerate and the composer. */
    const revealInteractiveRow = () => {
        if (footer) footer.style.display = 'flex';
    };
    
    __CITATION_HELPER_JS__
    /* Badge hover menus are delegated from the answer container rather than
       bound per badge: the streaming reconcile destroys and recreates inline
       nodes on every pass, so listeners attached to a badge would be dropped
       with it, and any registry keyed by node would leak. */
    if (is_interactive && typeof data !== 'undefined' && data) {
        data.addEventListener('pointerover', citeOnPointerOver);
        data.addEventListener('pointerout', citeOnPointerOut);
        data.addEventListener('click', citeOnActivate);
        data.addEventListener('focusin', citeOnFocusIn);
        data.addEventListener('keydown', citeOnKeynav);
        /* The overlay is appended to <body>, so its own dismissal listeners are
           bound once, here, rather than on first show -- a menu that opened for
           the first time could otherwise never be dismissed by a click outside. */
        citeBindDismiss();
    }

    __HIDE_NATIVE_JS__

    __INTERACTIVE_JS_INIT__

    function synthesizeQuery(original, followup) {
        const cleanOrig = original.replace(/^(what|how|why|when|where|who|which|is|are|can|does|do)(\s+(is|are|do|does|can|to|a|an|the))?\s+/i, '');
        const origWords = cleanOrig.split(' ').slice(0, 12);
        return `${origWords.join(' ')} ${followup}`.trim();
    }

    __STREAM_FN_SIG__ {
        if (isStreaming) {
            console.warn('[Super AI Overview] Stream already in progress, ignoring duplicate call');
            return;
        }
        
        isStreaming = true;
        if (data && data.classList) data.classList.add('sxng-busy');
        try {
            const ctx = auxContext || conversation.originalContext;
            if (wrapper) wrapper.style.display = '';
            box.style.display = 'block';

            const controller = new AbortController();
            let timeoutId = setTimeout(() => controller.abort(), 60000);
            const finalQ = __STREAM_Q__;
            
            const bodyObj = { q: finalQ, lang: lang_init, context: ctx, tk: tk_init__STREAM_BODY__,
                                urls: (urls || []).filter(function (x) { return typeof x === 'string' && x; }).slice(0, 200) };
            const res = await fetch(script_root + '/super-ai-overview/stream', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(bodyObj),
                signal: controller.signal
            });

            clearTimeout(timeoutId);
            if (!res.ok) {
                const errSpan = document.createElement('span');
                errSpan.style.color = '#bf616a';
                errSpan.textContent = "Error: " + res.statusText;
                data.appendChild(errSpan);
                return;
            }

            const reader = res.body.getReader();
            const decoder = new TextDecoder();
            let cursor = data.querySelector('.sxng-cursor');
            if (!cursor) {
                cursor = document.createElement('span');
                cursor.className = 'sxng-cursor';
                data.appendChild(cursor);
            }

            let started = false;
            let collectedResponse = '';
            let isThinking = false, thoughtDiv = null, thoughtItem = null;
            /* The response's single action pill: `el`/`body` are the card and its rail
               (both created with the first rung, by pillEnsure), `count` drives the
               header title, and the two stamps bound the total that title reports.
               `auto` is whether the pill still drives its own open state; the first
               click on the header hands that to the reader for good, because a control
               that re-closes under a reader who just opened it is not a control.
               The header comment above the pill functions describes the model. */
            const tl = { el: null, body: null, count: 0, firstStart: 0, lastEnd: 0, done: false, auto: true };

            /* ---- one action pill per response ------------------------------
               Every action the model takes -- a reasoning block, a self-directed
               web search -- used to draw its own disclosure, so a four-step answer
               stacked four cards above the prose and pushed it off screen. One pill
               now owns them all: its title is the CURRENT action's status
               (Thinking -> Thoughts -> Researching: q -> ...), and when the stream
               ends it becomes "Four actions completed in 12s", or the single
               action's own title when only one ran.

               The timeline is open while an action runs and collapses as soon as
               answer prose appears (pillCollapse) -- those two states are the whole
               interaction model until the reader clicks the header, at which point
               tl.auto goes false and the widget stops touching `open` for the rest of
               the response. No user state is fought over, because none is kept: the
               click is a handover, not an override that expires.

               Creation is coupled to the first rung (pillEnsure is called only from
               pillBegin), which is what guarantees a response with no actions draws
               no pill: there is no moment in which an empty card exists. Each turn
               runs its own startStream(), so a follow-up gets a fresh pill rather
               than appending to the previous answer's. */

            /* Seconds to "12s" or "1m 5s". One formatter for the per-rung duration and
               the aggregate title, so the two can never disagree about the shape of a
               duration; spelled rather than toFixed'd because the title is prose. */
            function tlDur(secs) {
                const s = Math.max(1, Math.round(secs));
                if (s < 60) return s + 's';
                return Math.floor(s / 60) + 'm ' + (s % 60) + 's';
            }

            /* The aggregate title's count, spelled out through five: "Four actions
               completed in 12s" reads as prose, and past five digits stop being
               shorter than the word. */
            function tlCount(n) {
                const words = ['No', 'One', 'Two', 'Three', 'Four', 'Five'];
                return n < words.length ? words[n] : String(n);
            }

            /* The pill, built once per response. Elements only, never a markup
               string: rung labels carry a query the model chose and rung bodies carry
               remote titles and chain-of-thought, and the page ships no CSP header, so
               createElement + textContent is the XSS boundary.

               It hangs off the cursor, which is where this response's own nodes land:
               an answer that acts before it speaks gets the pill above its prose, and
               the rare stream that thinks mid-answer gets it wherever the first action
               happened. It is deliberately NOT pinned to the top of the container -- on
               a follow-up turn the container still holds the previous answer, and a pill
               above that would attribute these actions to it. */
            function pillEnsure() {
                if (tl.el) return tl.el;
                /* Only .sxng-reasoning + the live class: the card rule already owns
                   the surface, and a second class nothing styles is a class someone
                   later has to discover is dead. */
                const details = document.createElement('details');
                details.className = 'sxng-reasoning sxng-reasoning-live';
                const sum = document.createElement('summary');
                /* The reader takes the open state over for good on their first click.
                   Click on the summary -- not the toggle event -- because toggle fires
                   for our own programmatic writes and for keyboard activation of any
                   details, and because during the click the browser's default toggle
                   has not run yet: the handler cannot know which way the reader moved
                   it, and does not need to. Which way they chose is theirs; all that is
                   decided here is that the stream stops having an opinion. Anything
                   less permanent would be undone by the next render -- collapsing under
                   a reader who just clicked open is the bug this retires. */
                sum.addEventListener('click', function () { tl.auto = false; });
                /* The header label and its elapsed time are CSS-generated
                   (content: attr(...)) so "Copy answer" cannot paste either; the dot
                   and chevron are empty elements for the same reason. */
                sum.setAttribute('data-live-label', '');
                const dot = document.createElement('span');
                dot.className = 'sxng-thought-dot';
                dot.setAttribute('aria-hidden', 'true');
                const chev = document.createElement('span');
                chev.className = 'sxng-thought-chev';
                chev.setAttribute('aria-hidden', 'true');
                sum.appendChild(dot);
                sum.appendChild(chev);
                details.appendChild(sum);
                const body = document.createElement('div');
                body.className = 'sxng-tl-body';
                details.appendChild(body);
                (cursor ? cursor.before(details) : data.appendChild(details));
                tl.el = details;
                tl.body = body;
                return details;
            }

            /* Write the pill's title. `live` keeps the sheen on while an action runs;
               asked to clear it, it does so only once no rung is live, so the sheen
               stops the moment the last action closes rather than waiting for the whole
               answer to stream. */
            function pillTitle(label, live) {
                if (!tl.el) return;
                const sum = tl.el.querySelector('summary');
                if (sum) sum.setAttribute('data-live-label', label || '');
                if (live) { tl.el.classList.add('sxng-reasoning-live'); return; }
                if (!tl.body || !tl.body.querySelector('.sxng-tl-item-live')) {
                    tl.el.classList.remove('sxng-reasoning-live');
                }
            }

            /* Close one rung: past-tense label, its own elapsed time, and the final
               label remembered for whoever closes it next. `quiet` suppresses the title
               write, which is what the end-of-stream sweep wants -- it closes whatever
               the closer tokens missed without overwriting the aggregate title
               pillFinish has already chosen. Returns whether it did anything, so the
               two callers can share the guard instead of each remembering it. */
            function tlCloseItem(item, finalLabel, quiet) {
                if (!item || !item.classList || !item.classList.contains('sxng-tl-item-live')) return false;
                item.classList.remove('sxng-tl-item-live');
                const lab = item.querySelector('.sxng-tl-label');
                const text = finalLabel || (lab ? lab.textContent : '');
                if (lab && finalLabel) lab.textContent = finalLabel;
                const meta = item.querySelector('.sxng-tl-meta');
                const started = Number(item.dataset.tlStart);
                if (meta && started && !meta.textContent) {
                    meta.textContent = tlDur((Date.now() - started) / 1000);
                }
                if (item.dataset.tlStart) delete item.dataset.tlStart;
                if (text) item.setAttribute('data-tl-final-label', text);
                tl.lastEnd = Date.now();
                if (!quiet) pillTitle(text, false);
                return true;
            }

            /* Open a rung. Returns the item; its .sxng-thought-content is where the
               owning machine puts the action's own text. Only ever called from the two
               stream scanners, which have both drained their queue by the time
               pillFinish runs -- `done` is one-shot precisely because nothing can open
               a rung after the close, and an assertion-free guard for a case that
               cannot happen would only hide it if that ever stopped being true. */
            function pillBegin(kind, label) {
                pillEnsure();
                if (!tl.count) tl.firstStart = Date.now();
                const item = document.createElement('div');
                item.className = 'sxng-tl-item sxng-tl-item-live';
                item.dataset.tlKind = kind;
                item.dataset.tlStart = String(Date.now());
                const node = document.createElement('span');
                node.className = 'sxng-tl-node';
                node.setAttribute('aria-hidden', 'true');
                const head = document.createElement('div');
                head.className = 'sxng-tl-head';
                const lab = document.createElement('span');
                lab.className = 'sxng-tl-label';
                lab.textContent = label;
                const meta = document.createElement('span');
                meta.className = 'sxng-tl-meta';
                meta.setAttribute('aria-hidden', 'true');
                head.appendChild(lab);
                head.appendChild(meta);
                const body = document.createElement('div');
                body.className = 'sxng-thought-content';
                item.appendChild(node);
                item.appendChild(head);
                item.appendChild(body);
                tl.body.appendChild(item);
                tl.count++;
                /* An action in progress is worth watching, so the rail opens for it;
                   the first line of the answer closes it again. Once the reader has
                   clicked the header, neither half of that policy applies any more --
                   re-opening here would hijack a reader who had just closed it to get
                   the answer out of the way. */
                if (tl.auto) tl.el.setAttribute('open', '');
                pillTitle(label, true);
                return item;
            }

            /* Update a live rung's label -- the search query arriving while the
               instance searches -- and mirror it into the pill title, which always
               shows the current action. */
            function pillRelabel(item, label) {
                if (!item) return;
                const lab = item.querySelector('.sxng-tl-label');
                if (lab) lab.textContent = label;
                if (item.classList.contains('sxng-tl-item-live')) pillTitle(label, true);
            }

            /* Close a rung from its own machine. Idempotent, because the closer token
               and the end-of-stream sweep can both reach the same rung. */
            function pillEnd(item, finalLabel) {
                tlCloseItem(item, finalLabel, false);
            }

            /* Collapse the rail once the answer is on screen: the actions are context,
               the answer is the point, and leaving the rail open pushed the prose below
               the fold on exactly the long answers that needed it most. Cheap enough to
               call from every render path -- which is precisely why the reader's own
               click has to win: this runs on every line of prose, so anything less
               permanent than `tl.auto` re-collapses under a reader who just expanded it. */
            function pillCollapse() {
                if (!tl.auto) return;
                if (tl.el && tl.el.hasAttribute('open')) tl.el.removeAttribute('open');
            }

            /* Close the pill out. One action leaves its own title on the header -- a
               count of one is noise -- with the elapsed time at the right, which is how
               a lone reasoning block read before the timeline existed. More than one
               spells the total into the title, and the per-rung durations stay on the
               rungs, so the header never repeats a number twice. */
            function pillFinish() {
                if (!tl.el || tl.done) return;
                tl.done = true;
                /* Anything the closer tokens missed closes quietly first, so the title
                   describes every rung that exists -- including a rung abandoned by a
                   stream that died mid-search. */
                if (tl.body) {
                    Array.prototype.forEach.call(
                        tl.body.querySelectorAll('.sxng-tl-item-live'),
                        function (item) {
                            /* An abandoned action gets the truth in past tense. Naming a
                               search "Thoughts" -- which is what the old per-card sweep
                               did to any live disclosure -- tells the reader a reasoning
                               block ran when none did, and hides that the search never
                               came back. */
                            tlCloseItem(item,
                                item.getAttribute('data-tl-kind') === 'search' ? 'Search interrupted' : 'Thoughts',
                                true);
                        }
                    );
                }
                const secs = ((tl.lastEnd || Date.now()) - tl.firstStart) / 1000;
                tl.el.classList.remove('sxng-reasoning-live');
                /* End of stream is not the reader changing their mind: a rail they
                   opened mid-answer stays open through the terminal, or the takeover
                   would only last until the last token landed. */
                if (tl.auto) tl.el.removeAttribute('open');
                const sum = tl.el.querySelector('summary');
                if (!sum) return;
                if (tl.count === 1) {
                    const only = tl.body.querySelector('.sxng-tl-item');
                    const lab = only && only.querySelector('.sxng-tl-label');
                    const text = (only && only.getAttribute('data-tl-final-label'))
                        || (lab && lab.textContent) || 'Actions';
                    const meta = only && only.querySelector('.sxng-tl-meta');
                    /* The header carries the elapsed time, so the rung must not carry it
                       too: with one action the two are the same measurement, and two
                       copies of a number are two chances to disagree. */
                    const stamp = (meta && meta.textContent) || tlDur(secs);
                    if (meta) meta.textContent = '';
                    sum.setAttribute('data-live-label', text);
                    sum.setAttribute('data-thought-duration', stamp);
                    return;
                }
                sum.setAttribute('data-live-label', tlCount(tl.count) + ' actions completed in ' + tlDur(secs));
                sum.setAttribute('data-thought-duration', '');
            }
            /* ---- research span state, and the machine that consumes them ----
               Declared next to the reasoning state for the same reason the reasoning
               machine is where it is: everything here parses one shared streamBuffer.

               It is a function called from two places rather than inline code in one,
               and that is the whole lesson of this region. Both machines scan the same
               buffer for their own delimiters; whichever runs first consumes text up to
               its marker, so with a fixed order each one occasionally swallows the
               other's block -- a thinking disclosure that never appears, or a research
               span printed as answer prose. Neither failure is visible in a test that
               only ever feeds one machine at a time. Calling both machines in both
               orders, with each deferring to whichever marker comes first, is what
               makes them composable. */
            let isResearching = false, researchItem = null, researchRaw = '';

            /* Length of the trailing run that could still grow into a delimiter. A
               network chunk boundary falls wherever the kernel likes, so the browser
               routinely sees "The answer begins" + "[[sxng" + "_research]]": without
               this the half-token looks like ordinary text, gets flushed into the
               answer, and the marker that follows never matches anything. Same
               discipline the reasoning machine applies to its own tag. */
            function rsxPartialTail(s) {
                if (!s) return 0;
                /* What may be held is any PROPER prefix of either token, so each
                   marker is tested against its own length. The bound used to be
                   min(open, close) - 1, and the two markers are not the same length:
                   the closer carries one character more than the opener. The longest
                   partial of the longer marker was therefore never held, and printed
                   itself into the answer -- which the boundary sweep in tests/research
                   reproduces, and which nothing else in the suite could see because it
                   needs exactly one specific trailing length. */
                const max = Math.min(s.length,
                    Math.max(RSX_OPEN.length - 1, RSX_CLOSE.length - 1));
                for (let k = max; k > 0; k--) {
                    const tail = s.substring(s.length - k);
                    if ((tail.length < RSX_OPEN.length && RSX_OPEN.startsWith(tail))
                     || (tail.length < RSX_CLOSE.length && RSX_CLOSE.startsWith(tail))) return k;
                }
                return 0;
            }

            /* Mirror the query into the label while the span is open. The generator
               emits the opener and the query together and then leaves to search, so
               without this the disclosure reads a bare "Researching" for the whole
               wait -- indistinguishable from a hang, which defeats the reason the span
               opens before the search instead of after it. */
            function rsxMirrorLabel(raw) {
                if (!researchItem) return;
                const nl = raw.indexOf('\n');
                const q = (nl === -1 ? raw : raw.substring(0, nl)).replace(/[\r\n\t]+/g, ' ').trim().slice(0, 200);
                pillRelabel(researchItem, q ? ('Researching: ' + q) : 'Researching');
            }

            /* Close a research span: label it, and adopt the sources it carried.
               Called only from the closer tag. The stream-end sweep closes an
               unterminated span without calling this, which is the right outcome --
               sources that never arrived must not be invented. */
            function finishResearch(raw) {
                if (!researchItem) return;
                const nl = raw.indexOf('\n');
                const query = (nl === -1 ? raw : raw.substring(0, nl)).replace(/[\r\n\t]+/g, ' ').trim().slice(0, 200);
                let payload = null;
                try {
                    payload = JSON.parse(nl === -1 ? '' : raw.substring(nl + 1));
                } catch (e) {
                    payload = null;
                }
                const list = payload && Array.isArray(payload.s) ? payload.s : [];
                const start = (payload && typeof payload.n === 'number' && payload.n > 0)
                    ? payload.n : (sources.length + 1);

                /* Aligned by index rather than appended: the number the model wrote is
                   the only thing tying a marker to a row, so a gap has to stay a gap
                   here too instead of shifting every later citation onto the wrong
                   domain. Bounded because start comes from the server's own numbering. */
                if (start - 1 > sources.length) {
                    while (sources.length < start - 1 && sources.length < 500) {
                        sources.push(null);
                        urls.push('');
                    }
                }

                let adopted = 0;
                for (const row of list.slice(0, 50)) {
                    if (!row || typeof row !== 'object' || typeof row.u !== 'string') continue;
                    /* Same scheme the markdown renderer applies to links: a searched
                       page's URL is remote input, and javascript: or data: would
                       otherwise reach the citation menu as a clickable href. */
                    if (!/^(?:https?:\/\/)[^\s"'<>]+$/i.test(row.u)) continue;
                    if (typeof row.t !== 'string') row.t = '';
                    if (typeof row.s !== 'string') row.s = '';
                    if (typeof row.f !== 'string') row.f = '';
                    sources.push(row);
                    urls.push(row.u);
                    adopted++;
                }

                /* textContent, never innerHTML: this is the XSS boundary. Titles and
                   snippets are whatever a remote server published, and the instance
                   sends no CSP header, so there is no second line of defence. */
                const hosts = [];
                for (const row of list.slice(0, 6)) {
                    if (!row || typeof row.u !== 'string') continue;
                    const hm = /^https?:\/\/([^/]+)/i.exec(row.u);
                    if (hm && hosts.indexOf(hm[1]) === -1) hosts.push(hm[1]);
                }
                const rung = researchItem.querySelector('.sxng-thought-content');
                if (rung) {
                    rung.textContent = adopted
                        ? ('Added ' + adopted + ' source' + (adopted === 1 ? '' : 's')
                           + (hosts.length ? (': ' + hosts.join(', ')) : ''))
                        : 'No usable results';
                }
                /* Close the rung rather than a card: the pill survives the action, and
                   writing the label last, unconditionally, is correct whichever of the
                   closer tag and the stream-end sweep ran first -- pillEnd is idempotent
                   once the rung's live class is gone, so data-tl-final-label is what a
                   later sweep repeats instead of falling back to "Thoughts". */
                const past = query ? ('Researched: ' + query) : 'Researched';
                pillEnd(researchItem, past);
            }

            /* The scanner. Every branch either removes a whole marker or leaves behind
               strictly less than one marker's worth of tail, so the loop always
               terminates. */
            function consumeResearchSpans() {
                while (true) {
                    /* A delimiter that straddles a chunk boundary is held back, but
                       only from the write. Bailing out of the whole scanner instead --
                       which is what this did -- stalled the other machine too, so a
                       buffer whose last read ended mid-token was never drained. */
                    const rOpen = streamBuffer.indexOf(RSX_OPEN);
                    const rClose = streamBuffer.indexOf(RSX_CLOSE);
                    if (rOpen === -1 && rClose === -1) {
                        /* Inside an open span with no marker left: the body still has to
                           come out of the buffer, or the query never reaches the label
                           and the visitor stares at a bare "Researching" for the whole
                           search -- the exact failure the span exists to prevent. */
                        if (isResearching) {
                            const tail = rsxPartialTail(streamBuffer);
                            researchRaw += streamBuffer.substring(0, streamBuffer.length - tail);
                            streamBuffer = streamBuffer.substring(streamBuffer.length - tail);
                            rsxMirrorLabel(researchRaw);
                        }
                        return;
                    }

                    /* Defer only when the reasoning machine's EARLIEST marker precedes
                       this machine's earliest one -- the mirror of the rule the
                       reasoning machine applies to these two delimiters. The old rule
                       compared our marker against whichever reasoning tag it happened
                       to expect next, so when the buffer held the other one (a closing
                       tag while it waited for an opening) the comparison used a
                       position with no right to be in it. Both machines could then
                       defer on the same buffer, nothing shrank, and whatever was left
                       went out as answer text. A marker belongs to exactly one
                       machine, so earliest-to-earliest means exactly one acts. */
                    const thNext = Math.min(streamBuffer.indexOf("<think>") === -1 ? Infinity : streamBuffer.indexOf("<think>"),
                                             streamBuffer.indexOf("</think>") === -1 ? Infinity : streamBuffer.indexOf("</think>"));
                    const rsxNext = Math.min(rOpen === -1 ? Infinity : rOpen,
                                             rClose === -1 ? Infinity : rClose);
                    if (thNext < rsxNext) return;

                    if (!isResearching) {
                        if (rOpen === -1 || (rClose !== -1 && rClose < rOpen)) {
                            /* A close with no open is a truncated or forged stream. Drop
                               the furniture; never let it read as answer text. */
                            streamBuffer = streamBuffer.replace(RSX_CLOSE, '');
                            continue;
                        }
                        const pre = streamBuffer.substring(0, rOpen);
                        if (pre) {
                            if (!started) {
                                const trimmed = pre.replace(/^[\s.,;:!?]+/, '');
                                if (trimmed || collectedResponse.trim()) {
                                    if (cursor && !cursor.isConnected) data.appendChild(cursor);
                                    started = true;
                                }
                            }
                            if (started) {
                                buffer += pre;
                                flushBuffer(false);
                            }
                            collectedResponse += pre;
                        }
                        isResearching = true;
                        researchRaw = '';
                        /* Built entirely with createElement + textContent, because a
                           model-chosen query and remote titles are both untrusted and
                           this page has no CSP to fall back on. The rung lives on the
                           response's single pill rather than in a card of its own. */
                        researchItem = pillBegin('search', 'Researching');
                        streamBuffer = streamBuffer.substring(rOpen + RSX_OPEN.length);
                        rsxMirrorLabel('');
                        continue;
                    }

                    if (rClose !== -1 && (rOpen === -1 || rClose < rOpen)) {
                        researchRaw += streamBuffer.substring(0, rClose);
                        streamBuffer = streamBuffer.substring(rClose + RSX_CLOSE.length);
                        const finished = researchRaw;
                        researchRaw = '';
                        isResearching = false;
                        finishResearch(finished);
                        researchItem = null;
                        continue;
                    }

                    /* Inside the span, no close yet: take everything but a trailing
                       fragment that could still grow into the closer. */
                    const hold = rsxPartialTail(streamBuffer);
                    researchRaw += streamBuffer.substring(0, streamBuffer.length - hold);
                    streamBuffer = streamBuffer.substring(streamBuffer.length - hold);
                    rsxMirrorLabel(researchRaw);
                    return;
                }
            }

            let buffer = '';
            // Streaming renders line-by-line so markup appears token-by-token like before;
            // a line is only rendered once it is terminated, and a trailing '[' is held
            // back so a citation never flickers as literal text.
            const ownMd = (el) => el && el.nodeType === 1 && el.classList && el.classList.contains('sxng-md-blk');
            const mdNodes = [];

            /* Table rows arrive one line at a time while streaming, and
               renderMarkdown() only assembles a table from a multi-line buffer, so
               without help each row would become its own one-row <table>.
               Accumulate rows into the open table instead, the same way lists are
               continued below. The
               |---|---| separator row is consumed, not rendered: the header row is
               already emitted as <th>. */
            /* A GFM table cannot be recognized from ONE line: the header is only a header
               once the delimiter row lands. appendMdLine() sees one committed line at a
               time, so a candidate header is HELD (pendingTableHeader) until the next line
               resolves it, and the provisional preview refuses to show any candidate tail
               (mdTableCandidate) - previewing a header as a paragraph and then rebuilding
               it as a table is exactly the flicker this file's other fixes exist to avoid.
               tableMayExtend: a blank line closes a table even though it commits nothing,
               and the block history alone cannot show that. */
            let pendingTableHeader = null;
            let tableMayExtend = false;

            /* A fenced code block spans many lines but appendMdLine() commits one at a
               time, so the open block's <code> is held here and each arriving line is
               appended into it -- the same trick used for open lists and tables. Like
               those, it is function-scoped, so a follow-up turn resets it. */
            let openFence = null;

            /* A line can commit nothing -- a blank line, or a pipe row held as a
               table-header candidate -- so the committed block history alone cannot
               tell whether the last block is still extendable. These flags remember
               it across the lines that commit nothing, exactly like tableMayExtend
               does for the table. settleBlockFlags() recomputes both from the last
               committed node after every path that commits or adopts a block. */
            let paraMayExtend = false;
            let quoteMayExtend = false;

            const settleBlockFlags = () => {
                const lastEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                const b = ownMd(lastEl) ? mdStreamBlockEl(lastEl.firstElementChild) : null;
                paraMayExtend = !!b && b.tagName === 'DIV' && b.classList.contains('sxng-md-p');
                quoteMayExtend = !!b && b.tagName === 'BLOCKQUOTE';
            };

            const lastOpenTable = () => {
                if (lastMdBlockTag() !== 'TABLE') return null;
                const lastEl = mdNodes[mdNodes.length - 1];
                return mdStreamBlockEl(lastEl.firstElementChild);
            };

            const commitMdLine = (line) => {
                const frag = renderMarkdown(line, urls);
                /* renderMarkdown() merges consecutive paragraph lines into ONE div
                   joined by a single space; this path commits one line at a time,
                   so join into the open paragraph instead of appending a sibling
                   holder. Without the join, two adjacent prose lines read as one
                   run-together word while streaming but as space-joined words
                   after replay -- and a table delimiter that never opened a table
                   (committed as ordinary text below) would lose its spacing too. */
                if (paraMayExtend && frag.childNodes.length === 1) {
                    const inc = frag.firstChild;
                    const lastEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                    const openP = ownMd(lastEl) ? mdStreamBlockEl(lastEl.firstElementChild) : null;
                    if (inc.classList && inc.classList.contains('sxng-md-p')
                            && openP && openP.tagName === 'DIV'
                            && openP.classList.contains('sxng-md-p')) {
                        openP.appendChild(document.createTextNode(' '));
                        while (inc.firstChild) openP.appendChild(inc.firstChild);
                        return;
                    }
                }
                Array.from(frag.childNodes).forEach(node => {
                    const tag = node.classList && node.classList.contains('sxng-md-list') ? node : null;
                    if (!ownMd(node)) {
                        const holder = document.createElement('div');
                        holder.className = 'sxng-md-blk';
                        holder.appendChild(node);
                        node = holder;
                    }
                    // Continue an open list instead of starting a new one per line.
                    // Compare against the last node we appended, not data.lastElementChild:
                    // cursor.before() always leaves the cursor element as the last child.
                    const lastEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                    const openList = tag && ownMd(lastEl) ? mdStreamBlockEl(lastEl.firstElementChild) : null;
                    if (openList && openList.tagName === tag.tagName) {
                        // Merge the *items*; appending the node itself would nest a list.
                        const incoming = node.firstElementChild;
                        while (incoming && incoming.firstChild) openList.appendChild(incoming.firstChild);
                        return;
                    }
                    cursor.before(node);
                    mdNodes.push(node);
                });
                settleBlockFlags();
            };

            /* Release a header that never got its delimiter: it was only prose. */
            const flushPendingTableHeader = () => {
                if (pendingTableHeader === null) return;
                const held = pendingTableHeader;
                pendingTableHeader = null;
                commitMdLine(held);
            };

            const appendTableRow = (table, cells, header) => {
                mdTableBody(table).appendChild(mdTableRow(cells, mdTableAligns.get(table) || [], header, urls));
            };

            const QUOTE_LINE_RX = /^\s*>/;

            const quoteParaEl = (line) => {
                // Matches renderMarkdown()'s shape exactly (bare <p>, no class) so the
                // reconciler sees the same signature whether a quote was rendered in one
                // pass or merged line by line.
                const p = document.createElement('p');
                p.appendChild(renderInline(line.replace(/^\s*>\s?/, ''), urls));
                return p;
            };

            const appendMdLine = (line) => {
                /* Answer prose is on screen, so the actions are context now:
                   close the rail over them. Called per line, so a reader who
                   opens it mid-stream gets it closed again by the next line;
                   after the stream it is theirs, and nothing re-collapses. */
                pillCollapse();
                /* An open fence eats everything verbatim until its closing line, so this
                   runs BEFORE the blank-line and table handling: a blank line inside a
                   snippet is content, not a block terminator, and a "| a | b |" line
                   inside one must never reach the table rules. */
                if (openFence) {
                    if (mdFenceClose(line, openFence.marker)) { openFence = null; return; }
                    /* De-indent by the opener's own indent, the same mdFenceDedent()
                       the one-shot fence branch applies to every body line; without
                       it the two paths disagree on any fence nested under a list. */
                    appendCodeLine(mdCodeContentEl(openFence.pre), mdFenceDedent(line, openFence.strip || 0));
                    return;
                }

                if (!line.trim()) {
                    /* A blank line ends the table, the open paragraph and the open
                       blockquote in progress; the block history cannot show the
                       latter two because a blank line commits no node. The held
                       header is released BEFORE the flags drop, so a released
                       paragraph still joins the paragraph above it the way the
                       one-shot merge does. */
                    tableMayExtend = false;
                    flushPendingTableHeader();
                    paraMayExtend = false;
                    quoteMayExtend = false;
                    return;
                }

                const aligns = mdDelimiterAligns(line);
                const fence = mdFenceOpen(line);

                /* The delimiter row that matches the held header opens the table; the
                   header itself was deliberately never rendered, so this costs no
                   replacement and no re-animation. */
                if (aligns && pendingTableHeader !== null
                        && mdRowCells(pendingTableHeader).length === aligns.length) {
                    const holder = document.createElement('div');
                    holder.className = 'sxng-md-blk';
                    holder.appendChild(renderTable(pendingTableHeader, aligns, [], urls));
                    cursor.before(holder);
                    mdNodes.push(holder);
                    pendingTableHeader = null;
                    tableMayExtend = true;
                    settleBlockFlags();
                    return;
                }

                if (tableMayExtend && lastMdBlockTag() === 'TABLE' && mdTableRowContinues(line)) {
                    appendTableRow(lastOpenTable(), mdRowCells(line), false);
                    return;
                }

                // Anything else settles the header question before it commits.
                flushPendingTableHeader();
                tableMayExtend = false;

                /* Opening a fence: commit the card (empty body, language on it) and keep
                   its <code> open so following lines append into it. The table state was
                   settled above so the code block lands after any held paragraph.
                   An unknown/absent language is fine -- CSS only paints a label when
                   data-lang is present. */
                if (fence) {
                    commitMdLine(line);
                    const holder = mdNodes[mdNodes.length - 1];
                    const pre = holder && ownMd(holder) ? mdStreamBlockEl(holder.firstElementChild) : null;
                    if (pre && pre.tagName === 'PRE' && mdCodeContentEl(pre)) {
                        /* Record the opener's own indent for the body de-indent in
                           the openFence branch above. Closing-fence detection
                           already accepts up to three spaces of indent
                           (mdFenceClose), so an indented closer still closes. */
                        openFence = { marker: fence.marker, pre: pre,
                                strip: line.match(/^\s*/)[0].length };
                    }
                    return;
                }

                /* A delimiter row that failed to open a table -- cell count mismatch
                   against the held header, or no header above it -- falls through
                   and commits as ordinary text, exactly like the one-shot renderer:
                   mdTableStartAt() returns null there, the block classifier calls
                   the line 'para', and adjacent para lines merge into one
                   space-joined div. Dropping it here made the streamed answer lose
                   text the replayed answer shows, violating the two-path agreement
                   invariant. The bare '---' case needs no carve-out: renderMarkdown()
                   tests mdIsBreakLine before its table branch, so the same line
                   commits as an <hr> on both paths -- pinned at five chunk sizes in
                   tests/stream.mjs. */

                /* Still prose that carries a pipe: it may be the header of a table whose
                   delimiter has not arrived yet, so hold it instead of committing a
                   paragraph that would have to be destroyed a line later. */
                if (mdTableCandidate(line)) {
                    pendingTableHeader = line;
                    return;
                }

                /* renderMarkdown() merges consecutive "> " lines of ONE text into a
                   single <blockquote>, but this path commits one source line at a time,
                   so without the merge each quote line became its own block: several
                   stacked bars instead of one multi-line quote. */
                if (QUOTE_LINE_RX.test(line)) {
                    /* quoteMayExtend, not the last committed node: a blank line
                       commits nothing, so history alone would still show the old
                       <blockquote> and merge the next quote into it -- the one-shot
                       renderer (and GFM) ends the quote at the blank line, and the
                       next "> " must start a fresh blockquote. */
                    if (quoteMayExtend) {
                        const prevEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                        const prevBlock = ownMd(prevEl) ? mdStreamBlockEl(prevEl.firstElementChild) : null;
                        if (prevBlock && prevBlock.tagName === 'BLOCKQUOTE') {
                            /* A bare ">" line carries no content: the one-shot
                               quote branch skips it (no <p>), so skip it here too
                               -- an empty <p> would also add blockquote paragraph
                               spacing the replayed quote never has. */
                            if (line.replace(/^\s*>\s?/, '').trim()) {
                                prevBlock.appendChild(quoteParaEl(line));
                            }
                            return;
                        }
                    }
                }

                commitMdLine(line);
            };

            // The live model answers most queries as ONE long line, so waiting for a
            // newline would leave the box empty for the whole generation and then dump.
            // The unterminated tail is rendered provisionally into one holder that is
            // refreshed each frame and replaced when the real line lands, which keeps
            // the upstream token-by-token feel without ever showing half markup.
            //
            // The refresh has to reconcile rather than rebuild. .sxng-chunk carries a
            // fade-in animation, and CSS restarts an element's animation when it is
            // re-inserted, so replacing the tail subtree made every span on screen
            // re-fade from opacity 0 on every frame -- visible flicker over the whole
            // answer. Reusing unchanged nodes (and mutating text in place, which does
            // not restart an animation) keeps only genuinely new text animating.
            let provisional = null;
            let provShown = null;

            // Identity is tag + class + href; the renderers only ever emit elements,
            // and two text nodes at the same slot are treated as the same node so
            // their content is updated in place instead of via re-insertion.
            const nodeSig = (n) => n.nodeType !== 1
                ? '#' + n.nodeName
                : n.tagName + '|' + n.className + '|' + (n.getAttribute('href') || '');

            const hasElementChild = (n) => Array.from(n.childNodes).some(k => k.nodeType === 1);

            const reconcile = (parent, incoming) => {
                const existing = Array.from(parent.childNodes);
                let i = 0;
                for (; i < incoming.length; i++) {
                    const next = incoming[i];
                    const cur = existing[i];
                    if (!cur || nodeSig(cur) !== nodeSig(next)) break;
                    const nextKids = Array.from(next.childNodes);
                    // Text-only leaf: assign on the element itself so its fade-in
                    // (already running or finished) is left alone.
                    if (!hasElementChild(next) && !hasElementChild(cur)) {
                        if (cur.textContent !== next.textContent) cur.textContent = next.textContent;
                        continue;
                    }
                    reconcile(cur, nextKids);
                }
                // Tail that shrank or changed shape: drop it, then insert what is new.
                for (let k = i; k < existing.length; k++) existing[k].remove();
                for (; i < incoming.length; i++) parent.appendChild(incoming[i]);
            };

            /* Tag of the last committed block, with a table card unwrapped: used by the
               preview rules, which have to mirror what appendMdLine() would do. */
            const lastMdBlockTag = () => {
                const lastEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                const b = ownMd(lastEl) ? mdStreamBlockEl(lastEl.firstElementChild) : null;
                return b ? b.tagName : null;
            };

            const drawProvisional = (raw) => {
                /* Prose is on screen even when it is still the preview. */
                pillCollapse();
                /* Never preview a half-typed table row: the only faithful preview is the
                   raw "| Daily | 20-80%" text, which then has to be torn down and replaced
                   by real cells -- raw pipes flashing on screen and an animated subtree
                   destroyed. Better to hold those few tokens silently; the row appears
                   complete on its newline. Holds for any line with an unescaped pipe
                   (GFM headers and body rows need not be wrapped in outer pipes), and for
                   a delimiter being typed while a header is pending. */
                if (mdTablePreviewHeld(raw) || (pendingTableHeader !== null && /^[:\-|\s]+$/.test(raw))) { clearProvisional(); return; }
                if (tableMayExtend && lastMdBlockTag() === 'TABLE' && hasRowPipe(raw)) { clearProvisional(); return; }
                // Same reasoning for a heading marker that has not reached its space yet:
                // renderMarkdown needs "# " to see a heading, so "#" alone previews as a
                // paragraph of hashes which is then destroyed when the heading commits.
                if (/^#+$/.test(raw.trim())) { clearProvisional(); return; }
                /* Same reasoning for a quote continuation: it merges into the committed
                   <blockquote> above rather than forming its own block, so there is no
                   faithful preview of it. */
                if (QUOTE_LINE_RX.test(raw) && quoteMayExtend) { clearProvisional(); return; }
                /* A live fence has no faithful preview either: its lines land inside the
                   committed <pre>, and rendering the tail as a paragraph would show code
                   outside the card and then destroy it. Each newline commits a line, so
                   the block still grows line by line; only the few tokens between newlines
                   are delayed. */
                if (openFence) { clearProvisional(); return; }
                /* A tail that is becoming a fence ("```", "```json") must not preview as
                   a code card that the real commit then replaces. */
                if (/^\s*(```|~~~)/.test(raw)) { clearProvisional(); return; }
                // Never preview an unterminated citation marker; it would flash as
                // literal "[2" text, which upstream deliberately avoided.
                const oi = raw.lastIndexOf('[');
                const text = (oi !== -1 && raw.indexOf(']', oi) === -1) ? raw.substring(0, oi) : raw;
                // A held citation marker leaves the preview identical; render nothing
                // at all in that case rather than touching the DOM.
                if (text === provShown) return;
                provShown = text;
                const frag = renderMarkdown(text, urls);
                const blocks = Array.from(frag.childNodes);
                if (!blocks.length) { clearProvisional(); return; }
                if (!provisional) {
                    provisional = document.createElement('div');
                    provisional.className = 'sxng-md-prov';
                    cursor.before(provisional);
                }
                reconcile(provisional, blocks);
            };

            const clearProvisional = () => {
                provShown = null;
                if (provisional) { provisional.remove(); provisional = null; }
            };

            // When the preview already shows exactly the text being committed, adopt
            // those nodes instead of re-rendering them. Re-inserting an element restarts
            // the fade-in of everything inside it, so tearing the preview down and
            // appending an identical line made the entire answer blink at the moment
            // streaming completed. Dropping the marker class is enough to commit it.
            /* appendMdLine() carries cross-line state: a bullet merges into an open
               <ul>/<ol> and a pipe row into an open <table>. Adoption would skip that
               and emit one list or one table per line, so adoption is only allowed when
               the last committed block is neither a list nor a table. */
            const adoptionBlocked = (line) => {
                // While a header is pending nothing may be adopted from the preview: the
                // pending paragraph must be committed first, which would re-order blocks.
                if (pendingTableHeader !== null) return true;
                /* A live fence appends into the committed <pre>; adopting the preview
                   would skip that. And a fence OPENER must never be adopted either:
                   adoption bypasses appendMdLine(), so openFence would never be set and
                   every line of the snippet would then render as prose -- the same class
                   of bug that lost tables when a header was adopted as a paragraph. */
                if (openFence || mdFenceOpen(line)) return true;
                /* A pipe-carrying line is meant to be committed by appendMdLine, which
                   holds it as a header candidate until the delimiter resolves. Adopting
                   such a line straight out of the preview rendered it as a paragraph and
                   skipped appendMdLine, so pendingTableHeader was never set -- the
                   delimiter line that followed then had no header to pair with and was
                   dropped as an orphan, losing the whole table. This raced: it only bit
                   when a preview node happened to be alive at the moment the line
                   flushed, so the table appeared on most runs and plain prose on some.
                   Blocking here is the same correctness-over-adoption trade already made
                   for lists, tables and quotes below. */
                if (mdTableCandidate(line)) return true;
                const lastEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                if (!ownMd(lastEl) || !lastEl.firstElementChild) return false;
                const lastBlock = mdStreamBlockEl(lastEl.firstElementChild);
                if (!lastBlock) return false;
                const t = lastBlock.tagName;
                // Only block when THIS line is what would merge; a heading, quote or
                // paragraph after an open list/table starts its own block, so adopting
                // its preview is still correct.
                if (t === 'UL' || t === 'OL') return /^\s*([-*+]|\d+[.)])\s+/.test(line);
                if (t === 'TABLE' && tableMayExtend) return mdTableRowContinues(line);
                // Same reason as lists and tables: adopting a quoted preview would skip
                // the merge into the open <blockquote> above it.
                if (t === 'BLOCKQUOTE') return QUOTE_LINE_RX.test(line);
                /* Same reason again: a paragraph line would join the open paragraph
                   above it (commitMdLine's merge), and adoption would commit the
                   previewed block as a sibling instead -- run-together text while
                   streaming, spaced words after replay. Any line that renders as a
                   paragraph belongs to appendMdLine: plain prose, and a delimiter
                   row that never opened a table. */
                if (paraMayExtend && line.trim() && !isMdBlockStart(line)
                        && !mdTableCandidate(line) && !QUOTE_LINE_RX.test(line)) return true;
                return false;
            };

            const adoptProvisional = () => {
                const holder = provisional;
                provisional = null;
                provShown = null;
                // Match the committed node shape: div.sxng-md-blk wrapping one block.
                holder.classList.remove('sxng-md-prov');
                holder.classList.add('sxng-md-blk');
                mdNodes.push(holder);
                settleBlockFlags();
                return true;
            };

            /* Committing a line that is already on screen as the provisional preview.
               The preview usually shows only a prefix of the line (it is redrawn every
               frame as tokens arrive), so matching provShown exactly almost never fires;
               rendering the finished line INTO the existing holder and reconciling keeps
               every span that did not change and animates only the genuinely new tail.
               A preview that has not been created yet, or a line that resolves to more
               than one block, falls back to the plain append path. */
            const promoteLineIfShown = (line) => {
                if (!provisional || adoptionBlocked(line)) return false;
                const blocks = Array.from(renderMarkdown(line, urls).childNodes);
                if (blocks.length !== 1) return false;
                reconcile(provisional, blocks);
                return adoptProvisional();
            };

            const promoteProvisional = () => {
                // Final flush: only a single unterminated line can be adopted verbatim.
                if (!provisional || provShown === null || provShown !== buffer
                        || buffer.indexOf('\n') !== -1) return false;
                if (adoptionBlocked(buffer)) return false;
                return adoptProvisional();
            };

            const flushBuffer = (force = false) => {
                if (!buffer && !force) return;

                buffer = buffer.replace(/\[(?:KNOWLEDGE GRAPH|INFOBOX|\*)\]/g, '');

                if (force) {
                    if (pendingTableHeader === null && buffer && promoteProvisional()) { buffer = ''; return; }
                    /* With an unresolved header candidate, adoption is off the table: the
                       preview shows the tail line, but that paragraph must land AFTER the
                       released header, and adoption would commit it first. Drop the preview
                       and re-append - appendMdLine() releases the held header itself, so
                       the order stays correct and only the final line re-renders. */
                    clearProvisional();
                    if (buffer) appendMdLine(buffer);
                    buffer = '';
                    // A tail line can itself be the new candidate; nothing follows it.
                    flushPendingTableHeader();
                    return;
                }

                let nl;
                while ((nl = buffer.indexOf('\n')) !== -1) {
                    const line = buffer.substring(0, nl);
                    buffer = buffer.substring(nl + 1);
                    /* A held header is resolved by THIS line (delimiter opens a table,
                       row extends it) or released as prose. Releasing must happen before
                       the adoption check below, or the adopted block would be committed
                       ahead of the paragraph that precedes it. */
                    if (pendingTableHeader !== null
                            && !(mdDelimiterAligns(line) && mdRowCells(pendingTableHeader).length === mdDelimiterAligns(line).length)) {
                        clearProvisional();
                        flushPendingTableHeader();
                    }
                    // The tail was already on screen as the provisional preview, so
                    // adopting those nodes is what keeps them from re-fading: destroying
                    // the preview and rebuilding the same line was the remaining source
                    // of flicker for every answer with more than one line.
                    if (!promoteLineIfShown(line)) {
                        clearProvisional();
                        appendMdLine(line);
                    }
                }

                // Upstream held back everything from the last '[' whenever that tail ran
                // past 50 chars, which silently dropped the bracket and mangled perfectly
                // good "[n]" citations that merely sat far from the end. Only a genuinely
                // unterminated marker needs holding (drawProvisional already hides those),
                // and if one never terminates we emit it literally rather than lose text.
                const openIdx = buffer.lastIndexOf('[');
                if (openIdx !== -1 && buffer.indexOf(']', openIdx) === -1
                        && buffer.length - openIdx > 50) {
                    clearProvisional();
                    appendMdLine(buffer);
                    buffer = '';
                    return;
                }

                // Render whatever is still incomplete so the reader sees progress.
                if (buffer.trim()) drawProvisional(buffer);
                else if (buffer === '') clearProvisional();
            };

            const raf = window.requestAnimationFrame || ((cb) => setTimeout(cb, 16));
            let chunkQueue = '';
            let renderQueued = false;
            let streamBuffer = '';

            /* The reasoning machine, hoisted out of processQueue into a named
               function so the drain below can alternate the two machines without
               inlining either body. Both scan one shared buffer and each owns the
               text up to its own marker, so the pair only finishes a buffer when it
               is run alternately until nothing shrinks -- which is what drainStream
               does. Run one of them a fixed number of times in a fixed order instead
               and a span can be left in the buffer to be printed as prose. */
            const consumeReasoningSpans = () => {
                while (true) {
                    const openIdx = streamBuffer.indexOf('<think>');
                    const closeIdx = streamBuffer.indexOf('</think>');
                    
                    if (openIdx === -1 && closeIdx === -1) break;

                    /* Mirror of the research scanner's defer, and it is not dead: this
                       loop keeps scanning after it closes a rung, so the opener it acts
                       on next can lie beyond a finished research span. Without the rule
                       the text between that span and the opener -- span markers, query
                       and source JSON included -- was flushed into the answer before
                       the research scanner ever ran again, which is the raw-span bleed.
                       It needs one frame to hold a closer, a span or two and the
                       following opener; a background tab throttles rAF, so the chunk
                       queue hands processQueue exactly that shape. A marker belongs to
                       exactly one machine, so act only when this machine's earliest
                       marker precedes the other's. The drain calls the research scanner
                       first, but that only arbitrates the FIRST pass of a buffer: the
                       loop below is what makes a later opener reachable in one call. */
                    const thNext = Math.min(openIdx === -1 ? Infinity : openIdx,
                                            closeIdx === -1 ? Infinity : closeIdx);
                    const rsxNext = Math.min(
                        streamBuffer.indexOf(RSX_OPEN) === -1 ? Infinity : streamBuffer.indexOf(RSX_OPEN),
                        streamBuffer.indexOf(RSX_CLOSE) === -1 ? Infinity : streamBuffer.indexOf(RSX_CLOSE));
                    if (rsxNext < thNext) return;

                    if (!isThinking) {
                        if (openIdx !== -1 && (closeIdx === -1 || openIdx < closeIdx)) {
                            const preTag = streamBuffer.substring(0, openIdx);
                            if (preTag) {
                                if (!started) {
                                    const trimmed = preTag.replace(/^[\s.,;:!?]+/, '');
                                    if (trimmed || collectedResponse.trim()) {
                                        if (cursor && !cursor.isConnected) data.appendChild(cursor);
                                        started = true;
                                    }
                                }
                                if (started) {
                                    buffer += preTag;
                                    flushBuffer(false);
                                }
                                collectedResponse += preTag;
                            }
                            isThinking = true;
                            /* One rung on the response's single action pill. The header
                               title is written by pillBegin() as generated content on the
                               pill's summary, so nothing here can put chrome text into
                               "Copy answer"; the rung's own body is where the thought
                               text accumulates. */
                            thoughtItem = pillBegin('think', 'Thinking');
                            thoughtDiv = thoughtItem.querySelector('.sxng-thought-content');

                            streamBuffer = streamBuffer.substring(openIdx + 7);
                        } else {
                            streamBuffer = streamBuffer.replace('</think>', '');
                        }
                    } else {
                        if (closeIdx !== -1 && (openIdx === -1 || closeIdx < openIdx)) {
                            const thoughtText = streamBuffer.substring(0, closeIdx);
                            if (thoughtDiv) {
                                thoughtDiv.textContent += thoughtText;
                                /* Close the rung, not a card: the pill stays until the
                                   stream ends, and its title takes this rung's past-tense
                                   label as the most recent action. */
                                pillEnd(thoughtItem, 'Thoughts');
                            }
                            isThinking = false;
                            streamBuffer = streamBuffer.substring(closeIdx + 8);
                        } else {
                            streamBuffer = streamBuffer.replace('<think>', '');
                        }
                    }
                }
            };

            /* Length of the trailing run that could still grow into a reasoning
               marker. A network read ends wherever the kernel likes, so a marker can
               arrive in pieces, and half a token is not prose. Derived from the same
               pattern the hold below uses, so the two cannot disagree about what a
               held token looks like. */
            function thPartialTail(s) {
                if (!s) return 0;
                const m = s.match(/<\/?(?:t(?:h(?:i(?:n(?:k)?)?)?)?)?$/);
                return m ? m[0].length : 0;
            }

            /* Drain the buffer by running both machines until it stops shrinking.
               Neither can finish a buffer alone -- each defers to the other whenever
               the other's earliest marker comes first, and returning on that rule
               leaves its own work still queued. Running them to a fixed point is the
               only way a buffer is ever actually finished.

               Every pass that acts removes a whole marker, so the loop terminates on
               its own; the cap is a hang guard, not a limit on how much a stream may
               carry, and this runs inside the page's own frame callback. */
            const drainStream = () => {
                for (let sxngPass = 0; sxngPass < 200; sxngPass++) {
                    const sxngBefore = streamBuffer.length;
                    consumeResearchSpans();
                    consumeReasoningSpans();
                    if (streamBuffer.length === sxngBefore) break;
                }
            };

            const processQueue = () => {
                renderQueued = false;
                if (!chunkQueue) return;
                
                streamBuffer += chunkQueue;
                chunkQueue = '';
                
                drainStream();

                /* Hold back only the flush, never the machines. This used to be an
                   early return at the top of the function, which skipped the scanners
                   as well as the write -- so a read that happened to end inside a
                   delimiter left a complete control span sitting in the buffer, and
                   whatever ran next on that buffer decided whether the visitor read it
                   as answer prose. Holding the write is enough on its own. */
                if (streamBuffer.length > 0 && !thPartialTail(streamBuffer)
                        && !rsxPartialTail(streamBuffer) && !isResearching) {
                    /* !isResearching: the residue here is what the scanner held back
                       because it might still grow into the closer. It belongs in
                       neither the answer nor the disclosure body. */
                    if (isThinking && thoughtDiv) {
                        thoughtDiv.textContent += streamBuffer;
                    } else {
                        if (!started) {
                            const trimmed = streamBuffer.replace(/^[\s.,;:!?]+/, '');
                            if (trimmed || collectedResponse.trim()) {
                                if (cursor && !cursor.isConnected) data.appendChild(cursor);
                                started = true;
                            }
                        }
                        if (started) {
                            buffer += streamBuffer;
                            flushBuffer(false);
                        }
                        collectedResponse += streamBuffer; 
                    }
                    streamBuffer = '';
                }

                /* One measurement path for "is anything cut off", shared with the
                   cached render and the end-of-stream reveal. The interactive row lives
                   inside the clipping box, so the answer element alone under-counts. */
                refreshOverflowState();
            };

            while (true) {
                const {done, value} = await reader.read();
                if (done) {
                    if (chunkQueue) processQueue();
                    break;
                }

                clearTimeout(timeoutId);
                timeoutId = setTimeout(() => controller.abort(), 60000);

                const chunk = decoder.decode(value, {stream: true});
                if (!chunk) continue;
                
                chunkQueue += chunk;
                if (!renderQueued) {
                    renderQueued = true;
                    raf(processQueue);
                }
            }
            
            if (streamBuffer.length > 0) {
                /* End of stream. Nothing can arrive to complete a held delimiter now,
                   so a trailing partial comes off rather than being printed, and what
                   is left is routed to the disclosure or the answer.

                   This path used to append the buffer straight to the answer without
                   running either machine, which is how a finished control span --
                   markers, query, chain of thought and source JSON included -- could
                   surface as answer prose. The machines themselves are not run here:
                   processQueue is the only writer to this buffer and it drains on
                   every frame, so by this point the only thing that can remain is the
                   trailing run it deliberately held back. A drain call and a "drop any
                   marker left" scrub both lived here, and both were deleted after
                   mutation showed them unreachable -- deleting either left the whole
                   suite, boundary sweep included, green. Dead code at a parsing
                   boundary reads as coverage and earns none. The regression lives in
                   tests/research.mjs.

                   Stripped to a fixed point, because removing one trailing partial can
                   expose a shorter one: "ab[[sxng[[sx" ends in a held run, and dropping
                   it leaves "ab[[sxng", which is a held run of its own. A single pass
                   would print the remainder. The cap is a formality -- every pass that
                   acts shortens the string. */
                for (let sxngStrip = 0; sxngStrip < 32; sxngStrip++) {
                    const sxngHold = Math.max(thPartialTail(streamBuffer),
                                              rsxPartialTail(streamBuffer));
                    if (!sxngHold) break;
                    streamBuffer = streamBuffer.substring(0, streamBuffer.length - sxngHold);
                }
                if (streamBuffer.length > 0) {
                    if (isThinking && thoughtDiv) {
                        thoughtDiv.textContent += streamBuffer;
                    } else {
                        buffer += streamBuffer;
                        collectedResponse += streamBuffer;
                    }
                    /* Cleared because it has been written. A frame callback can still
                       be queued when the stream ends, and processQueue would otherwise
                       run over text the answer already holds. */
                    streamBuffer = '';
                }
            }
            
            flushBuffer(true);

            /* Close a reasoning disclosure: drop the live state and stamp the elapsed
               time. The duration is rendered through summary::after { content:
               attr(data-thought-duration) } rather than a text node, so "Copy answer"
               cannot paste "Thoughts, 4s" ahead of the model's text.

               Idempotent, and safe on a null/foreign argument, because two separate
               code paths (the closer tag, and the stream-end sweep) both call it and
               neither can know whether the other already ran.

               The live class is removed BEFORE the attribute is read back, so a
               re-entrant call can never double-stamp a duration. */
            /* endReasoning was the per-card version of what pillFinish/pillEnd do
               per-rung. It went with the one-pill-per-response change; the sweep
               that used to call it now calls pillFinish, which closes every rung
               left live and then writes the header title. */

            if (cursor) cursor.remove();

            // Markdown nodes are block elements holding child markup, so trimming has to
            // reach the final text node -- assigning .textContent here would wipe links
            // and emphasis out of the last block.
            const trimEndOf = (node) => {
                let t = node;
                while (t && t.lastChild) t = t.lastChild;
                if (t && t.nodeType === 3) t.nodeValue = t.nodeValue.replace(/\s+$/, '');
            };
            for (let k = mdNodes.length - 1; k >= 0; k--) {
                const node = mdNodes[k];
                if (!node.textContent || !node.textContent.trim()) { node.remove(); continue; }
                trimEndOf(node);
                break;
            }

            if (!started && !collectedResponse.trim()) {
                const cursor = data.querySelector('.sxng-cursor');
                if (cursor) cursor.remove();
                
                const errSpan = document.createElement('span');
                if (thoughtDiv && thoughtDiv.textContent.trim().length > 0) {
                    errSpan.style.color = '#ebcb8b';
                    errSpan.textContent = 'Model provided reasoning but stopped before the final answer. Try adjusting token limits.';
                } else {
                    errSpan.style.color = '#bf616a';
                    errSpan.textContent = 'No response received. Check API configuration and server logs.';
                }
                data.appendChild(errSpan);
                return;
            }

            /* Idempotent, and ordered before the row reveal for the reason above. */
            pillFinish();

            __INTERACTIVE_JS_COMPLETE__

            if (collectedResponse) {
                conversation.turns.push({role: 'assistant', content: collectedResponse.trim(), ts: Date.now()});
            }

            updateShowMore();

        } catch (e) {
            if (pageIsUnloading || !box || !box.isConnected || !data || !data.isConnected) {
                return;
            }
            console.error('[Super AI Overview] Fatal stream exception:', e);
            const errSpan = document.createElement('span');
            errSpan.style.cssText = 'color: #bf616a; font-weight: bold; display: block; margin-top: 0.5rem;';
            
            if (e.name === 'AbortError') {
                errSpan.textContent = "⚠️ Connection to AI provider timed out.";
            } else {
                errSpan.textContent = "⚠️ AI Widget encountered a fatal error. Check browser console.";
            }
            
            if (data) {
                const cursor = data.querySelector('.sxng-cursor');
                if (cursor) cursor.remove();
                data.appendChild(errSpan);
            }
        } finally {
            isStreaming = false;
            if (data && data.classList) data.classList.remove('sxng-busy');
            /* Safety net for the action pill. Three paths leave startStream: the normal
               one, the "no response" early return, and the catch. The closer tokens close
               their own rungs with accurate durations; this guarantees that whatever path
               the stream took, the pill is closed out -- no rung left pulsing, the title
               written even if the stream died mid-action, and a pill that never gained a
               rung removed rather than left as an empty card. Idempotent, so it is a
               no-op after the end-of-stream call. */
            pillFinish();
            if (typeof restoreNativeAnswers === 'function') restoreNativeAnswers();
        }
    }

    // Serve from the server-side store when it already holds this answer; fall
    // through to a live generation on a miss or a cache failure.
    let served_from_cache = false;
    if (is_interactive && typeof fetchCachedAnswer === 'function' && typeof renderCached === 'function') {
        try {
            const entry = await fetchCachedAnswer();
            served_from_cache = !!(entry && renderCached(entry));
        } catch (e) {
            served_from_cache = false;
        }
    }
    if (!served_from_cache) {
        startStream();
    }
})();
"""
