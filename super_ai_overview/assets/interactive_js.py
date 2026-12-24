"""The interactive composer's script (browser-side JavaScript)."""

INTERACTIVE_JS = r'''
                        const footer = document.getElementById('sxng-footer');
                        const input = document.getElementById('sxng-action-input');
                        if (window.getComputedStyle && box) {
                            try {
                                const docStyles = getComputedStyle(document.documentElement);
                                let accent = docStyles.getPropertyValue('--color-result-link').trim();
                                if (!accent) {
                                    const a = document.createElement('a');
                                    document.body.appendChild(a);
                                    accent = getComputedStyle(a).color;
                                    document.body.removeChild(a);
                                }
                                if (accent) {
                                    box.style.setProperty('--color-result-link', accent);
                                    box.style.setProperty('--sxng-ai-accent', accent);
                                }
                            } catch(e) {}
                        }

                        // Draw an answer the server already generated.  The store is the
                        // single source of replay now that the URL fragment is gone, so a
                        // reload -- or a completely different browser -- gets the same
                        // answer without a model call.  Citations resolve against this
                        // page's own server-derived `urls`, never anything from the
                        // store: the cached text is untrusted input, the sources are not.
                        const renderCached = (entry) => {
                            const ans = (entry.answer || '').trim();
                            if (!ans) return false;
                            conversation.turns.push({role: 'assistant', content: ans, ts: 0});
                            // Clear the placeholder cursor the box boots with before
                            // drawing the answer over it.
                            data.innerHTML = '';

                            /* Through the same builder a rebuilt thread uses, so a stored
                               answer, a streamed one and an edited one cannot drift apart. */
                            appendAnswerBlocks(ans);

                            box.style.display = 'block';
                            if (wrapper) wrapper.style.display = '';
                            /* The same two steps the end-of-stream path runs, in the same
                               order, through the same two functions: reveal the row, THEN
                               decide the clamp -- the row is inside the clipping box, so
                               measuring before showing it would under-count and could leave
                               a short stored answer clamped with the pill never offered. A
                               stored answer has no stream to wait for, so nothing else will
                               ever reveal this row. */
                            if (is_interactive) revealInteractiveRow();
                            updateShowMore();
                            return true;
                        };

                        // Ask the server for a stored answer before spending a generation
                        // on it.  Bounded by a short abort so a wedged database can never
                        // hold up the answer box: a miss always falls through to the model.
                        const fetchCachedAnswer = async () => {
                            if (!is_interactive) return null;
                            try {
                                const params = new URLSearchParams({q: q_init, lang: lang_init, tk: tk_init});
                                const ctl = new AbortController();
                                const timer = setTimeout(() => ctl.abort(), 2500);
                                try {
                                    const r = await fetch(script_root + '/super-ai-overview/cached-answer?' + params.toString(),
                                                         {signal: ctl.signal});
                                    if (!r.ok) return null;
                                    const j = await r.json();
                                    return (j && typeof j.answer === 'string' && j.answer.trim()) ? j : null;
                                } finally {
                                    clearTimeout(timer);
                                }
                            } catch (e) { return null; }
                        };

                        /* The resting icon and title, captured ONCE at setup. A
                           per-click capture reads whatever the button shows at
                           CLICK time: click twice inside the success flash and
                           the second click captures the checkmark as its
                           "original", so the last restore timer pins the button
                           on the success icon forever. A stable reference also
                           makes the __copyTimer guard below sufficient on its
                           own. */
                        const copyBtn = document.getElementById('btn-copy');
                        const COPY_ICON = copyBtn.innerHTML;
                        const COPY_TITLE = copyBtn.getAttribute('title');
                        const COPY_DONE_ICON = '<svg viewBox="0 0 24 24" style="color:#a3be8c;"><path d="M9 16.17L4.83 12L3.41 13.41L9 19L21 7L19.59 5.59L9 16.17Z"/></svg>';
                        const COPY_FAIL_ICON = '<svg viewBox="0 0 24 24" style="color:#bf616a;"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>';

                        /* execCommand fallback, mirroring the code-copy sibling
                           in citation_helper.py: navigator.clipboard is a
                           secure-context-only API and SearXNG is very often
                           plain http:// on a LAN where it is simply absent. */
                        function legacyCopyText(text, onSuccess, onFail) {
                            let ta = null;
                            try {
                                ta = document.createElement('textarea');
                                ta.value = text;
                                ta.setAttribute('readonly', '');
                                ta.setAttribute('aria-hidden', 'true');
                                /* Offscreen rather than display:none -- some
                                   browsers refuse to copy from a non-rendered
                                   element. */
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
                            } catch (err) {
                                onFail();
                                return false;
                            } finally {
                                if (ta && ta.parentNode) ta.parentNode.removeChild(ta);
                            }
                        }

                        copyBtn.onclick = async (e) => {
                            const btn = e.currentTarget || copyBtn;
                            // Markdown turns the answer into block elements, so copy has to
                            // walk the tree instead of reading top-level spans; block tags
                            // become newlines so the clipboard keeps the visible structure.
                            const BLOCK = ['DIV','P','LI','UL','OL','TABLE','TR','H1','H2','H3','H4','BLOCKQUOTE'];
                            const blockText = (n) => {
                                if (n.nodeType === 3) return n.nodeValue;
                                if (n.nodeType !== 1) return '';
                                if (n.tagName === 'BR') return '\n';
                                /* A code block's header bar is chrome, not content: it
                                   holds the copy button, and its visible language label
                                   is generated content. Skipping the whole element keeps
                                   "Copy answer" from pasting button markup or a stray
                                   language name ahead of the snippet. */
                                if (n.classList && n.classList.contains('sxng-md-code-head')) return '';
                                /* Reasoning is a supplementary aside, not the answer:
                                   it is excluded from the conversation history for the
                                   same reason, so pasting it here would make "Copy
                                   answer" disagree with what the model itself was sent. */
                                if (n.classList && n.classList.contains('sxng-reasoning')) return '';
                                /* A citation badge reads as "(wikipedia.org +2)". Pasting
                                   that would put prose the model never wrote into the
                                   clipboard and into any follow-up built from it, so the
                                   badge hands back the literal markers it replaced -- which
                                   is also what the streamed conversation history holds. */
                                if (n.classList && n.classList.contains('sxng-cite')) {
                                    return n.__sxng_cite_text || '';
                                }
                                const kids = Array.from(n.childNodes).map(blockText).join('');
                                return BLOCK.includes(n.tagName) ? kids + '\n' : kids;
                            };
                            const text = Array.from(data.childNodes).map(blockText).join('')
                                .replace(/\n{3,}/g, '\n\n').trim();
                            const flash = () => {
                                btn.innerHTML = COPY_DONE_ICON;
                                /* A previous failed copy leaves its error text
                                   behind; a successful retry must clear it. */
                                btn.setAttribute('title', COPY_TITLE);
                                /* One pending restore per button, cleared on
                                   every click: a re-click inside the flash
                                   window must not leave the earlier restore
                                   queued, or the later timer re-applies a
                                   stale icon. */
                                clearTimeout(btn.__copyTimer);
                                btn.__copyTimer = setTimeout(() => {
                                    btn.innerHTML = COPY_ICON;
                                    btn.__copyTimer = null;
                                }, 2000);
                            };
                            const fail = () => {
                                btn.innerHTML = COPY_FAIL_ICON;
                                btn.setAttribute('title', 'Copy failed - clipboard unavailable');
                                clearTimeout(btn.__copyTimer);
                                btn.__copyTimer = setTimeout(() => {
                                    btn.innerHTML = COPY_ICON;
                                    btn.setAttribute('title', COPY_TITLE);
                                    btn.__copyTimer = null;
                                }, 2000);
                            };
                            /* Same rule the code-copy sibling follows: the async
                               clipboard needs a secure context; where it is
                               absent, or its writeText rejects, fall back to
                               execCommand -- and a rejection is handled, never
                               left to die as an unhandled promise. */
                            if (navigator.clipboard && window.isSecureContext) {
                                navigator.clipboard.writeText(text).then(flash).catch(() => legacyCopyText(text, flash, fail));
                            } else {
                                legacyCopyText(text, flash, fail);
                            }
                        };

                        document.getElementById('btn-regen').onclick = async () => {
                            /* Regenerate re-answers the INITIAL query, always. It is
                               not "ask the last message again": the old handler popped
                               the final assistant turn and then streamed whatever the
                               last user turn happened to say, so after a follow-up the
                               button silently destroyed the thread and re-asked the
                               follow-up instead. A follow-up answered the answer it was
                               generated from, so once that answer is replaced the rest
                               of the thread is stale -- the conversation restarts.
                               Sources reset with it: a follow-up appends freshly
                               fetched urls, and citations in a fresh initial answer
                               must resolve against the original result set. */
                            /* Regenerate wipes the thread, which destroys any
                               open editor with it -- so reset the edit state
                               FIRST. Left set, editState.open would make
                               beginEdit()'s guard reject every later pencil
                               click and the edit pencil would be permanently
                               dead for the page. */
                            endEdit();
                            data.innerHTML = '<span class="sxng-cursor"></span>';
                            footer.style.display = 'none';

                            conversation.turns = [{role: 'user', content: conversation.originalQuery, ts: Date.now()}];
                            urls = [...conversation.originalSources];

                            await startStream();
                        };

                        /* The composer is a textarea so a wrapped reply stays readable,
                           which means the box must be sized to its own content. Setting
                           height to auto first is what makes scrollHeight read as the
                           natural content height rather than the previously forced one.
                           No numeric cap here on purpose: max-height in the stylesheet
                           is the single limit, and an explicit height above it is simply
                           clamped by CSS with overflow-y scrolling the rest. Hard-coding
                           a second number here would give the box two owners of one
                           limit, and they would drift. */
                        const autoGrow = () => {
                            input.style.height = 'auto';
                            input.style.height = input.scrollHeight + 'px';
                        };
                        input.addEventListener('input', autoGrow);

                        /* A textarea does not submit a form on Enter the way an
                           <input> did -- without this the composer becomes two-click
                           only. Enter submits, Shift+Enter inserts a newline, which is
                           the convention the multiline box makes necessary. */
                        input.addEventListener('keydown', (e) => {
                            if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
                                e.preventDefault();
                                if (input.value.trim()) handleAction(e);
                            }
                        });

                        const handleAction = async (e) => {
                            if (e) e.preventDefault();
                            const val = input.value.trim();

                            /* Read the history BEFORE any new turn is recorded:
                               prev_answer is the thread as it stands, and the
                               new question travels as `q`. An empty Continue
                               records no turn at all -- pushing an empty one up
                               front would ride along in every later history as
                               an empty "Q:" line the reader never wrote, and
                               the next thread rebuild would sprout a phantom
                               empty user bubble. */
                            const currentText = historyText(conversation.turns);

                            input.value = '';
                            /* Without this the box stays tall after its content is
                               gone -- a submitted multi-line reply would leave a blank
                               tower until the next keystroke. */
                            autoGrow();
                            input.blur();
                            footer.style.display = 'none';

                            if (val) {
                                const cursor = data.querySelector('.sxng-cursor');
                                if (cursor) cursor.remove();
                                conversation.turns.push({role: 'user', content: val, ts: Date.now()});
                                /* conversation.turns was pushed just above, so the new
                                   turn's index is its length minus one. Recorded at creation
                                   because nothing downstream can recompute it: the opening
                                   question gets no bubble, so "Nth bubble" is not "Nth user
                                   turn", and a verbatim repeat of the opening question moves
                                   the offset again. */
                                appendUserBubble(val, conversation.turns.length - 1);

                                const newCursor = document.createElement('span');
                                newCursor.className = 'sxng-cursor';
                                data.appendChild(newCursor);
                                
                                const synthesized = synthesizeQuery(q_init, val);
                                let auxContext = null;
                                try {
                                    const auxData = await fetch(script_root + '/super-ai-overview/auxiliary-search', {
                                        method: 'POST',
                                        headers: {'Content-Type': 'application/json'},
                                        body: JSON.stringify({query: synthesized, lang: lang_init, offset: urls.length, tk: tk_init})
                                    }).then(r => r.json());
                                    if (auxData.context) {
                                        const originalBackground = conversation.originalContext.substring(0, 1500);
                                        auxContext = `FRESH SOURCES (most relevant):\\n${auxData.context}\\n\\nBACKGROUND (for reference):\\n${originalBackground}`;
                                        if (auxData.new_urls && Array.isArray(auxData.new_urls)) {
                                            urls = urls.concat(auxData.new_urls);
                                            /* Grow together: if only urls moved, every
                                               citation after a follow-up would resolve
                                               against the wrong source. Short or missing
                                               metadata is fine -- the badge then shows a
                                               domain with no snippet. */
                                            if (Array.isArray(auxData.new_sources)) {
                                                sources = sources.concat(auxData.new_sources);
                                            }
                                        }
                                    }
                                } catch (err) {}
                                
                                await startStream(val, currentText, auxContext);
                            } else {
                                const cursor = data.querySelector('.sxng-cursor');
                                if (cursor) cursor.remove();
                                data.appendChild(document.createElement('br'));
                                data.appendChild(document.createElement('br'));
                                const newCursor = document.createElement('span');
                                newCursor.className = 'sxng-cursor';
                                data.appendChild(newCursor);
                                await startStream("Continue", currentText);
                            }
                        };

                        document.getElementById('sxng-action-form').addEventListener('submit', handleAction);
                        input.addEventListener('focus', () => {
                            setTimeout(() => {
                                input.scrollIntoView({behavior: 'smooth', block: 'center'});
                            }, 300);
                        });

                        /* ============================================================================
                        EDIT A SENT MESSAGE

                        Hover the user's own bubble, click the pencil, fix the wording, Enter.
                        The thread is then rebuilt from that point: the edited question stays,
                        everything after it is dropped, and a fresh answer is streamed.

                        Drop-the-tail rather than replaying the later questions: each follow-up
                        was generated FROM the answer it sits under, so once that answer is
                        replaced the rest of the thread is answering something that no longer
                        exists. Re-asking them would cost one LLM call per dropped turn and
                        would quietly rewrite history the reader did not ask to have rewritten.
                        It is the same reasoning btn-regen already applies to the initial
                        query, applied to a turn in the middle instead.
                        ============================================================================ */

                        /* The one history formatter. handleAction and the edit path both need
                           "the last few turns as Q:/A: prose", and if each built its own the
                           model would be shown a differently shaped conversation depending on
                           which control the reader pressed. The \\n\\n join is copied from the
                           existing call rather than "fixed" here -- changing it would change
                           what every provider sees, which is a separate decision. */
                        const historyText = (turns) => turns.slice(0, -1).slice(-6)
                            .map(t => (t.role === 'user' ? 'Q' : 'A') + ': ' + t.content)
                            .join('\\n\\n');

                        /* One open editor at a time. The ROW carries the .sxng-editing state
                           class, not the bubble -- see the CSS note on why it could not. The
                           turn index is NOT mirrored here: beginEdit reads it off the row's
                           own data-sxng-turn, and a second copy of that number is a second
                           owner of a value that can go stale. */
                        const editState = { open: false, row: null };

                        /* Grow the draft with its content. Mirrors the composer's autoGrow:
                           height:auto FIRST, because a forced height makes scrollHeight read
                           as the previously forced value rather than the natural content
                           height. No number here -- max-height in the stylesheet owns the
                           limit, and a second copy of a limit is a limit that drifts. */
                        const growEditArea = (ta) => {
                            ta.style.height = 'auto';
                            ta.style.height = ta.scrollHeight + 'px';
                        };

                        /* The single place a user bubble enters the DOM. Row, bubble, text
                           span, pencil and clear-div are built here and nowhere else, so a
                           bubble created by a follow-up, by an edit, or by a cached replay cannot
                           drift apart.

                           stampTurn is the turn's index in conversation.turns, recorded at the
                           moment of creation by the caller that actually knows it. The mapping
                           is deliberately NOT recovered later by counting bubbles: the initial
                           query's bubble is never rendered (the card's own title is that
                           question), so "Nth bubble" and "Nth user turn" differ by one, and a
                           reader who re-asks their opening question verbatim would make them
                           differ by one again in the other direction. Storing the index beats
                           inferring it. */
                        function appendUserBubble(text, stampTurn) {
                            const row = document.createElement('div');
                            row.className = 'sxng-user-msg-row';
                            if (typeof stampTurn === 'number' && stampTurn >= 0) {
                                row.dataset.sxngTurn = String(stampTurn);
                            }
                            const bubble = document.createElement('span');
                            bubble.className = 'sxng-user-msg';
                            const span = document.createElement('span');
                            span.className = 'sxng-user-msg-text';
                            span.textContent = text;
                            bubble.appendChild(span);
                            const btn = document.createElement('button');
                            btn.type = 'button';
                            /* NOT .sxng-btn: that class brings the action row's 18px icon,
                               its background tint and its 1px lift, and this control wants
                               none of them -- a larger icon, and hover that changes colour
                               only. Deliberately one class, so nothing is inherited to be
                               fought off later. */
                            btn.className = 'sxng-user-msg-edit';
                            btn.title = 'Edit this message';
                            btn.setAttribute('aria-label', 'Edit this message');
                            /* Material "create"/pencil: the same 24-unit icon language as the
                               copy and regenerate buttons in the action row. */
                            btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04c.39-.39.39-1.02 0-1.41l-2.34-2.34a.996.996 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/></svg>';
                            /* The pencil is appended FIRST, before the bubble. The row is a
                               flex container with justify-content: flex-end, so the child
                               order is the visual order: button left, question right. Doing it
                               in DOM order rather than with order:/row-reverse/negative margin
                               keeps the tab order honest -- the control you can see first is
                               the control tab reaches first -- and the pencil stays a sibling
                               of the bubble, which is what the editing state relies on. */
                            row.appendChild(btn);
                            row.appendChild(bubble);
                            data.appendChild(row);
                            const clr = document.createElement('div');
                            clr.style.clear = 'both';
                            data.appendChild(clr);
                            return row;
                        }

                        const endEdit = () => {
                            const row = editState.row;
                            if (!row) { editState.open = false; return; }
                            row.classList.remove('sxng-editing');
                            const bubble = row.querySelector('.sxng-user-msg');
                            if (bubble) {
                                bubble.removeAttribute('data-edit-hint');
                                bubble.removeAttribute('tabindex');
                                const ta = bubble.querySelector('.sxng-user-msg-edit-area');
                                if (ta) ta.remove();
                            }
                            editState.open = false;
                            editState.row = null;
                        };

                        /* Append one assistant answer as markdown.
                           Extracted from renderCached rather than written fresh: block spacing
                           lives on .sxng-md-blk SIBLING rules, so a wrapper that does not match
                           that shape leaves headings short of their top air. A rebuilt thread
                           that laid out differently from a cached or streamed one would be a
                           third rendering path for one thread -- and the third is the one that
                           drifts. */
                        function appendAnswerBlocks(answerText) {
                            /* Snapshot the child list first: appending moves a node out of
                               the fragment, so iterating frag.childNodes live would skip
                               every other block. */
                            const frag = renderMarkdown(answerText, urls);
                            Array.from(frag.childNodes).forEach(node => {
                                if (node.classList && node.classList.contains('sxng-md-blk')) {
                                    data.appendChild(node);
                                    return;
                                }
                                const holder = document.createElement('div');
                                holder.className = 'sxng-md-blk';
                                holder.appendChild(node);
                                data.appendChild(holder);
                            });
                        }

                        /* Rebuild the visible thread from a turn list, through the same two
                           builders everything else uses -- appendUserBubble for the questions,
                           appendAnswerBlocks for the answers. */
                        function renderThread(turns) {
                            if (!data) return;
                            data.innerHTML = '';
                            turns.forEach((turn, i) => {
                                if (turn.role === 'user') {
                                    /* Skip the opening question by POSITION, not by comparing
                                       its text. The rule is "turn 0 is the card's heading, not a
                                       bubble" -- a fact about where a turn sits, so testing
                                       `turn.content === conversation.originalQuery` states it
                                       wrongly and breaks on the one reader who repeats themself:
                                       follow up with the opening question verbatim and that turn
                                       still deserves its bubble, and re-sending it unchanged (an
                                       explicitly supported "regenerate this turn") would then
                                       delete the bubble while leaving the answer under it -- an
                                       answer with no question. turns[0] is the opening question
                                       by construction, in every path that builds the list. */
                                    if (i === 0) return;
                                    appendUserBubble(turn.content, i);
                                    return;
                                }
                                appendAnswerBlocks(turn.content);
                            });
                        }

                        function beginEdit(row) {
                            /* Mid-stream the answer is still arriving and the row sits inside
                               the clamp: an edit that wiped a half-drawn answer would read as a
                               crash, and startStream's own re-entrancy guard would silently
                               drop the request. Disabling is honest; hiding would be a mystery. */
                            if (!row || isStreaming || editState.open) return false;
                            const bubble = row.querySelector('.sxng-user-msg');
                            if (!bubble) return false;

                            const turnIndex = Number(row.dataset.sxngTurn);
                            /* A row with no stamp cannot be traced back to a turn, so editing
                               it would rebuild the thread from a guessed position. The pencil
                               is then simply inert, which beats corrupting the conversation. */
                            if (!Number.isInteger(turnIndex) || turnIndex < 0
                                || !conversation.turns[turnIndex]
                                || conversation.turns[turnIndex].role !== 'user') return false;

                            /* Opening a second editor must not strand the first: two live
                               textboxes would both rebuild the thread on Enter. */
                            if (editState.row) endEdit();

                            editState.open = true;
                            editState.row = row;
                            row.classList.add('sxng-editing');
                            bubble.setAttribute('data-edit-hint',
                                'Enter to resend - Shift+Enter for a new line - Esc to cancel');

                            const ta = document.createElement('textarea');
                            ta.className = 'sxng-user-msg-edit-area';
                            ta.rows = 1;
                            ta.value = conversation.turns[turnIndex].content;
                            ta.setAttribute('aria-label', 'Edit your message');
                            /* The bubble is a <span>, which is not focusable. Without tabindex
                               focus lands on nothing and the Escape handler below would never
                               be heard by anything in the widget. */
                            bubble.setAttribute('tabindex', '-1');
                            bubble.appendChild(ta);
                            growEditArea(ta);

                            ta.addEventListener('input', () => growEditArea(ta));
                            ta.addEventListener('keydown', (e) => {
                                /* stopPropagation as well as preventDefault: Escape has other
                                   owners on a search page, and cancelling a draft is not the
                                   same thing as closing whatever the host page would close.
                                   The isComposing guard stops an IME losing its composition
                                   when the reader presses Esc to dismiss a candidate list. */
                                if (e.key === 'Escape') {
                                    e.preventDefault();
                                    e.stopPropagation();
                                    /* Cancel means cancel: show the text the model actually
                                       answered, not the abandoned draft. */
                                    const span = bubble.querySelector('.sxng-user-msg-text');
                                    if (span) span.textContent = conversation.turns[turnIndex].content;
                                    if (editState.row === row) endEdit();
                                    return;
                                }
                                if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
                                    e.preventDefault();
                                    submitEdit(row, turnIndex, ta.value);
                                }
                            });
                            /* block:'nearest' so the editor is revealed without yanking the
                               whole page around while the reader is mid-thread. */
                            bubble.scrollIntoView({block: 'nearest'});
                            ta.focus();
                            ta.setSelectionRange(ta.value.length, ta.value.length);
                            return true;
                        }

                        async function submitEdit(row, turnIndex, draft) {
                            /* Re-check: Enter can arrive after the editor was closed from
                               elsewhere, and a stale textbox still in the page must not rebuild
                               the thread behind it. */
                            if (!editState.open || editState.row !== row) return;
                            const val = (draft || '').replace(/\s+$/, '');
                            /* An empty edit is not an edit. Deleting the text and pressing Enter
                               would otherwise re-answer nothing -- the route would post an
                               empty q. Keep the editor open so the reader can put words back
                               rather than losing the draft. */
                            if (!val.trim()) {
                                const bubble = row.querySelector('.sxng-user-msg');
                                const ta = bubble && bubble.querySelector('.sxng-user-msg-edit-area');
                                if (ta) ta.focus();
                                return;
                            }
                            /* A same-text resend is deliberately allowed: that is a regenerate
                               of this turn, which is what the reader asked for. */

                            const turns = conversation.turns.slice(0, turnIndex);
                            turns.push({role: 'user', content: val, ts: Date.now()});
                            conversation.turns = turns;

                            endEdit();
                            renderThread(turns);
                            footer.style.display = 'none';

                            const cursor = document.createElement('span');
                            cursor.className = 'sxng-cursor';
                            data.appendChild(cursor);

                            /* Truncating the turns also truncates the SOURCES: a follow-up
                               appended urls fetched FOR that follow-up, so citations in a
                               re-answered turn would resolve against sources belonging to a
                               dropped question. The url list a mid-thread turn had is not
                               recoverable from `turns`, so this takes the same safe route
                               btn-regen takes -- reset to the original result set, which every
                               turn from here on is allowed to cite. */
                            urls = [...conversation.originalSources];
                            sources = [...conversation.originalSourceMeta];

                            /* The follow-up shape on purpose: the point of editing a mid-thread
                               question is a BETTER answer to it, which needs the turns before
                               it in the prompt and fresh sources for the new wording.
                               Synthesising the auxiliary search from the edited text rather
                               than from q_init keeps the new search about THIS question. */
                            const prevText = historyText(turns);
                            const synthesized = synthesizeQuery(q_init, val);
                            let auxContext = null;
                            try {
                                const auxData = await fetch(script_root + '/super-ai-overview/auxiliary-search', {
                                    method: 'POST',
                                    headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify({query: synthesized, lang: lang_init, offset: urls.length, tk: tk_init})
                                }).then(r => r.json());
                                if (auxData.context) {
                                    const originalBackground = conversation.originalContext.substring(0, 1500);
                                    auxContext = `FRESH SOURCES (most relevant):\\n${auxData.context}\\n\\nBACKGROUND (for reference):\\n${originalBackground}`;
                                    if (auxData.new_urls && Array.isArray(auxData.new_urls)) {
                                        urls = urls.concat(auxData.new_urls);
                                        /* Grow together, exactly as the follow-up path does: if
                                           only urls moved, every citation after the edit would
                                           resolve against the wrong source. */
                                        if (Array.isArray(auxData.new_sources)) {
                                            sources = sources.concat(auxData.new_sources);
                                        }
                                    }
                                }
                            } catch (err) {}

                            /* No state save here, deliberately: the URL-hash conversation
                               feature was removed from the build, and the function that wrote
                               it no longer exists. What the reader sees is the thread; there is
                               nothing shared to keep in step with it. */
                            await startStream(val, prevText, auxContext);
                        }

                        /* Delegated from the answer container, for the same reason the citation
                           badges are: nodes inside `data` are destroyed and rebuilt by
                           renderThread and by a cached replay, so a listener bound per pencil is a
                           listener thrown away with its node. One listener, no registry.

                           Nothing here tracks hover. :hover propagates to ancestors, so the row
                           is hovered whenever the pointer is on the button, and pointer-events
                          :none until revealed means a hidden pencil cannot even be hovered on
                           the way past. Verified against this exact markup in Chrome. */
                        if (is_interactive && typeof data !== 'undefined' && data) {
                            data.addEventListener('click', (evt) => {
                                const target = evt.target;
                                if (!target || !target.closest) return;
                                const btn = target.closest('.sxng-user-msg-edit');
                                if (!btn) return;
                                /* Both are cheap insurance, not load-bearing: the button is
                                   type="button" outside any form, and the citation handlers
                                   delegated from this same node already bail on a target that
                                   is not inside .sxng-cite. (stopPropagation cannot reach them
                                   either way -- same-node listeners would need
                                   stopImmediatePropagation.) */
                                evt.preventDefault();
                                evt.stopPropagation();
                                beginEdit(btn.closest('.sxng-user-msg-row'));
                            });
                        }
'''
