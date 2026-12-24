"""The answer card's stylesheet."""

INTERACTIVE_CSS = '''
                        @keyframes sxng-fade-in-up {
                            0% { opacity: 0; transform: translateY(10px); }
                            100% { opacity: 1; transform: translateY(0); }
                        }
                        .sxng-footer {
                            display: flex;
                            flex-direction: column;
                            align-items: stretch;
                            gap: 0.6rem;
                            margin-top: 0.75rem;
                            opacity: 0;
                            animation: sxng-fade-in-up 0.5s ease-out forwards;
                        }
                        /* Action buttons get their own row so the composer spans
                           the full width underneath them, like Google's layout. */
                        .sxng-actions {
                            display: flex;
                            align-items: center;
                            gap: 0.25rem;
                        }
                        .sxng-btn {
                            display: inline-flex;
                            align-items: center;
                            justify-content: center;
                            width: 32px;
                            height: 32px;
                            padding: 0;
                            border: 1px solid transparent;
                            border-radius: 6px;
                            background: transparent;
                            color: var(--color-base-font, #333);
                            cursor: pointer;
                            transition: all 0.2s ease;
                            opacity: 0.6;
                        }
                        .sxng-btn:hover {
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.06);
                            color: var(--color-result-link-font, #000bbb);
                            opacity: 1;
                            transform: translateY(-1px);
                        }
                        .sxng-btn svg { width: 18px; height: 18px; fill: currentColor; }
                        /* Now holds a single child (the field): the send button lives
                           inside the field's background region. Stays a stretched flex
                           item of the footer so it spans the full width. */
                        .sxng-input-wrapper {
                            flex: 0 0 100%;
                            display: flex;
                            flex-direction: column;
                            align-items: stretch;
                            gap: 0.5rem;
                            margin: 0;
                        }
                        .sxng-input-field {
                            /* Column so the send button sits inside this background
                               region, underneath the text row. */
                            display: flex;
                            flex-direction: column;
                            align-items: stretch;
                            gap: 10px;
                            padding: 18px 20px;
                            border: 1px solid var(--sxng-field-border, #ddd);
                            border-radius: 24px;
                            background: var(--sxng-field-bg, rgba(0, 0, 0, 0.05));
                            transition: border-color 0.2s ease, background 0.2s ease;
                        }
                        .sxng-input-field:hover {
                            background: var(--sxng-field-bg-hover, rgba(0, 0, 0, 0.08));
                        }
                        .sxng-input-field:focus-within {
                            border-color: var(--sxng-field-border-focus, var(--sxng-field-border, #ddd));
                        }
                        .sxng-input-row {
                            display: flex;
                            align-items: center;
                        }
                        /* The composer is a <textarea>, not an <input>: a reply that
                           wraps has to be readable in full, so the box grows with its
                           content (see autoGrow) instead of scrolling one hidden line
                           sideways. A textarea does NOT inherit font, so the family and
                           size below are load-bearing -- without them the placeholder
                           and the typed text render in UA serif. */
                        .sxng-input {
                            display: block;
                            width: 100%;
                            min-width: 0;
                            /* min-height, never height: an explicit height would stop the
                               box growing. rows="1" in the markup makes height:auto
                               resolve to exactly one line. */
                            min-height: 24px;
                            max-height: 12rem;
                            line-height: 24px;
                            background: transparent;
                            border: none;
                            /* The script sizes this box; a UA resize handle would sit on
                               the corner and fight it. */
                            resize: none;
                            /* Wrap on word boundaries, and break a single word that is
                               longer than the line rather than pushing it out of the
                               field. overflow-wrap alone covers both; a matching
                               word-break would be a second knob for the same thing. */
                            white-space: pre-wrap;
                            overflow-wrap: break-word;
                            overflow-y: auto;
                            color: var(--sxng-field-text, #333);
                            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
                            font-size: 1rem;
                            padding: 0;
                        }
                        .sxng-input:focus {
                            outline: none;
                            color: var(--sxng-field-text-focus, #333);
                        }
                        .sxng-input::placeholder {
                            color: var(--sxng-field-muted, rgba(0, 0, 0, 0.5));
                            opacity: 1;
                        }
                        /* The user's own reply, as a chat bubble. The tail corner is
                           top-right because the bubble is right-aligned: three corners
                           get a circular radius and the corner that points back at the
                           user gets only a barely-there rounding, so the shape reads as
                           "speaker is on the right" the way iMessage/Slack do it.
                           1.25rem is circular relative to the bubble's ~40px box; the
                           3px tail is the "extremely subtle" rounding.
                           No blanket opacity: it used to sit at 0.55, but fade-in-up's
                           100% keyframe fills forwards at opacity 1 and overrode it, so
                           the value was dead weight -- contrast comes from the tokens. */
                        .sxng-user-msg {
                            display: block;
                            width: fit-content;
                            max-width: 80%;
                            margin: 0.9rem 0 0.9rem auto;
                            padding: 0.55rem 0.95rem;
                            border: 1px solid var(--sxng-user-border, transparent);
                            border-radius: 1.25rem 3px 1.25rem 1.25rem;
                            background: var(--sxng-user-bg, rgba(48, 80, 255, 0.08));
                            color: var(--sxng-user-fg, var(--color-base-font, #333));
                            text-align: right;
                            /* Matches the answer body (#sxng-stream-data is font-size:
                               1rem), so the user's question and the summary read at one
                               size rather than the question being smaller. */
                            font-size: 1rem;
                            line-height: 1.5;
                            overflow-wrap: break-word;
                            animation: sxng-fade-in-up 0.3s ease-out forwards;
                        }
                        /* The send button sits inside the field's background region,
                           on its own row below the text, right justified.
                           The theme ships
                             input[type=submit], #results button[type=submit], .button
                               { background; color; border:0; border-radius:10px;
                                 padding:.7rem; display:inline-block }
                           The #results branch scores (1,1,1), and an ID outranks any
                           number of classes, so a plain .sxng-input-submit (0,1,0) --
                           or even a :hover variant (0,2,0) -- silently lost to it: that
                           is why the arrow rendered as --color-btn-font (#222, "black")
                           and why hover never changed the colour. Anchor on the form's
                           own ID to reach (1,3,1) rather than reaching for !important. */
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"] {
                            appearance: none;
                            -webkit-appearance: none;
                            align-self: flex-end;
                            display: inline-flex;
                            align-items: center;
                            justify-content: center;
                            width: 36px;
                            height: 36px;
                            padding: 0;
                            border: none;
                            border-radius: 50%;
                            background: var(--sxng-send-bg, var(--color-btn-background, #3050ff));
                            color: var(--sxng-send-fg, var(--color-btn-font, #fff));
                            cursor: pointer;
                            transition: background 0.2s ease;
                        }
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"]:hover,
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"]:focus,
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"]:focus-visible {
                            background: var(--sxng-send-bg-hover, var(--sxng-send-bg, var(--color-btn-background, #3050ff)));
                        }
                        #sxng-action-form .sxng-input-field button.sxng-input-submit[type="submit"]:focus-visible {
                            outline: 2px solid var(--sxng-send-bg, var(--color-btn-background, #3050ff));
                            outline-offset: 2px;
                        }
                        /* fill is set explicitly rather than through currentColor so a
                           stray `color` on the button cannot recolour the arrow. */
                        .sxng-input-submit svg { width: 18px; height: 18px; fill: var(--sxng-send-fg, var(--color-btn-font, #fff)); }
                        /* ------------------------------------------------------------------
                           CITATION PILL
                           The model cites with "[1]" / "[1, 5]". Rendered raw that reads as
                           debug output; collapsed into one chip it reads as a source badge.
                           One pill per run of adjacent markers, so "sentence [1][2][3]" is a
                           single chip rather than three.

                           Height budget: the pill is 0.78em text at 1.15 line-height plus
                           0.13rem padding and a 1px border -- about 1.05rem -- against the
                           host paragraph's 1.62 line-height on 0.9rem text (~1.46rem). It
                           therefore never grows the line box, which is the requirement; it
                           is asserted by measurement in thought/cite.mjs rather than
                           trusted. The containing block is the paragraph, so it also has to
                           be position:relative for the menu to anchor against the pill.
                           ------------------------------------------------------------------ */
                        .sxng-cite {
                            position: relative;
                            display: inline-flex;
                            vertical-align: baseline;
                            margin: 0 0.32rem 0 0.18rem;
                            font-size: 0.78em;
                            line-height: 1.15;
                            /* The pill is an affordance, not text: dragging across an
                               answer should not select the domain name. */
                            -webkit-user-select: none; user-select: none;
                        }
                        .sxng-cite-btn {
                            display: inline-flex; align-items: center; gap: 0.3rem;
                            /* Cap the label, not the pill: an unbounded domain would push
                               the whole line. min-width:0 lets the label shrink below its
                               content size, which is what makes the ellipsis reachable. */
                            max-width: 14rem;
                            /* padding-left is 0 so the favicon disc starts AT the pill's
                               left edge; padding-block stays, and the disc grows through it
                               with negative block margins rather than the pill growing. */
                            padding: 0.13rem 0.46rem 0.13rem 0;
                            border: 1px solid var(--sxng-cite-border, var(--sxng-surface-soft));
                            border-radius: 999px;
                            background: var(--sxng-cite-bg, var(--sxng-surface-soft));
                            color: var(--sxng-cite-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                            font-family: inherit;
                            font-size: inherit; font-weight: 600;
                            letter-spacing: 0.01em;
                            cursor: pointer;
                            transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
                        }
                        .sxng-cite-btn:hover {
                            background: var(--sxng-cite-hover, var(--sxng-surface-hover));
                            border-color: var(--sxng-cite-menu-border, var(--sxng-surface-soft));
                            color: var(--sxng-cite-font-hover, var(--color-base-font, #242424));
                        }
                        .sxng-cite-btn:focus-visible {
                            outline: 2px solid var(--color-result-link-font, #000bbb);
                            outline-offset: 1px;
                        }
                        /* THE PILL'S ICON -- the source's favicon, or a plain disc when the
                           visitor's favicon_resolver is off or the host has no icon.

                           "Full-sized circle, flush left, the pill's own cap is the clip":
                           the pill is a 999px radius on a pill of height H, so its left cap
                           IS a semicircle of radius H/2. A disc of the pill's full inner
                           height, sitting flush against the inside of the left border, is
                           therefore CONCENTRIC with that cap -- its edge traces exactly the
                           curve the border already draws. That is what makes it read as the
                           pill clipping the image into a circle, and it needs no
                           overflow:hidden on the pill: clipping the pill's box would also
                           turn it into a scroll container, and an inline-block that clips
                           does not sit on the text baseline the same way -- the pill would
                           shift inside the line box this component fights to keep at one
                           line-height. The disc is the only thing clipped, by its own
                           border-radius: 50%.

                           Height comes from the flex line, never from a hardcoded number:
                           align-self:stretch sizes the margin box to the line's cross size
                           (the label's line box -- stretched items do not feed that size
                           back, so there is no circularity), and the negative block margins
                           grow the disc back through the pill's own padding so it spans the
                           whole inside. Change the padding or the line-height and the disc
                           follows; it cannot silently stop being full-height. */
                        .sxng-cite-icon {
                            flex: 0 0 auto;
                            align-self: stretch;
                            /* The disc is the containing block for its own image, so
                               the image can be taken out of flow (below) without
                               escaping the pill. Positioned on the BASE rule rather
                               than only the placeholder variant: the placeholder
                               class is unconditional today, but sizing must not
                               depend on a sibling rule still being there. */
                            position: relative;
                            /* Must match .sxng-cite-btn's padding-block exactly: this is
                               what turns "stretch to the text line" into "stretch to the
                               pill's inside". Asserted by measurement in cite.mjs. */
                            margin-block: -0.13rem;
                            /* The disc must also DECLARE the width it ends up with.

                               Without this, every pill truncated a domain that plainly
                               fits. The deficit was never a cap or a shrinking rule a
                               reader could justify -- it was EXACTLY the disc's own
                               width, at every root font size. On the live instance
                               every pill on the page was clipped by precisely that
                               much: glama.ai 55px of text in a 39px label, redhat.com
                               74px in 57px, en.wikipedia.org 108px in 91px.

                               That exactness is the signature of this chain:

                               aspect-ratio makes the disc's width a FUNCTION of its
                               height, and align-self:stretch supplies that height only
                               from the flex line. But during the button's max-content
                               sizing pass the cross size is still indefinite, so there is
                               nothing for aspect-ratio to transfer: the disc contributes
                               0 to the pill's intrinsic main size. The button is capped
                               (max-width on .sxng-cite-btn), the disc cannot shrink
                               (flex: 0 0 auto), so the only item left to absorb a
                               missing width is the label -- the one item allowed to
                               shrink past its content (min-width: 0). It loses exactly
                               the disc's width, and text-overflow then spends the gap on
                               an ellipsis.

                               A floor on the cross axis is what breaks the loop: it is a
                               size the intrinsic pass can see even when stretch has not
                               resolved yet, and aspect-ratio transfers IT, so the disc
                               finally contributes what it will actually occupy. The
                               height stays stretch's -- the floor is not binding, it is
                               the height stretch already produces restated -- and
                               squareness still comes from aspect-ratio, not from a
                               second number. cite.mjs asserts both halves of that claim
                               rather than trusting it: 'A SHORT DOMAIN IS NOT TRUNCATED'
                               pins the label reaching its text width with the disc
                               still present, square and inside the paragraph's line box,
                               and 'THE FLOOR TRACKS THE ROOT FONT SIZE' repeats it at
                               three root sizes so a constant that merely happens to fit
                               one of them fails.

                               1lh + twice the padding-block is the pill's own inner
                               height, so this restates a size the pill already dictates
                               rather than inventing one. 1lh is the label's line box:
                               the disc inherits the button's line-height, and the label
                               is sized by that same line. Deliberately the same 0.13 as
                               margin-block and padding-block above -- cite_apply asserts
                               all three agree, because a floor that drifts from them
                               silently re-truncates or inflates the pill.

                               lh needs Chrome 109 / Firefox 120 / Safari 16.4. On an
                               older engine the declaration is invalid at parse time, so
                               min-height stays auto and the pill degrades to exactly the
                               old behaviour -- truncated, but still square and still one
                               line tall. 'WITHOUT THE FLOOR THE PILL DEGRADES
                               GRACEFULLY' forces that state and asserts it. */
                            min-height: calc(1lh + 2 * 0.13rem);
                            aspect-ratio: 1;
                            border-radius: 50%;
                            overflow: hidden;
                            background: var(--sxng-cite-fav-bg, var(--sxng-surface-soft));
                        }
                        /* The placeholder: the glyph's own ink (currentColor, the colour
                           the dot was painted with before favicons existed) rather than a
                           new grey, so a source with no icon keeps the dot that was always
                           there.

                           The mute is a 0.55 OPACITY on a painted layer of its own -- NOT
                           on the box. opacity multiplies into the whole subtree, so a
                           faded box fades the favicon inside it with everything else:
                           measured with a solid red test icon, the disc painted
                           rgb(168,169,170) -- grey -- instead of red. The pseudo-element
                           carries the 0.55 and the image paints above it, so the icon
                           arrives at full strength while the placeholder still fills the
                           disc during the load (no empty void between paint and decode). */
                        .sxng-cite-icon.sxng-cite-icon-plain {
                            position: relative;
                        }
                        .sxng-cite-icon.sxng-cite-icon-plain::before {
                            content: '';
                            position: absolute;
                            inset: 0;
                            border-radius: 50%;
                            background: currentColor;
                            opacity: 0.55;
                        }
                        /* The image is OUT OF FLOW, and that is what makes the
                           disc's geometry belong to the pill rather than to the
                           icon. An in-flow <img> is the flex item's content, and a
                           flex item's base size follows its content: a real favicon
                           is 32/48/64px, which made the disc 48x48 and the pill 50px
                           tall on a 23px line -- destroying the one-line-height
                           budget this component exists to protect. Measured with a
                           1x1 fixture the bug was invisible, which is why the
                           fixture now serves 48x48.

                           absolute + inset:0 gives the disc no in-flow content, so
                           align-self:stretch sizes its height from the flex line and
                           aspect-ratio:1 makes it square -- no hardcoded number, and
                           it still tracks the pill if padding or line-height change.
                           Measured against the in-flow version: disc 48x48/pill 50px
                           becomes disc 16.72x16.72/pill 18.72px.

                           Being positioned also keeps it painted ABOVE the
                           placeholder ::before (both are positioned, so tree order
                           decides, and the image comes second). An unpositioned image
                           was covered by the placeholder and painted rgb(181,27,27)
                           instead of the icon's rgb(255,0,0). */
                        .sxng-cite-icon img {
                            position: absolute;
                            inset: 0;
                            width: 100%; height: 100%;
                            /* cover, not contain: the disc is a fixed circle and a favicon
                               that does not fill it would leave the placeholder showing
                               through as a ring. */
                            object-fit: cover;
                            display: block;
                        }
                        .sxng-cite-label {
                            min-width: 0;
                            /* Pin the pill's baseline to the label's own text baseline.
                               Without this the chip rides 4.7px above the sentence: a
                               stretched flex item does not participate in baseline
                               alignment, so once the disc became the first item the
                               container synthesized its baseline at the disc's BOTTOM
                               margin edge and the whole pill was pulled up onto the
                               baseline -- and the paragraph's line box grew to make room,
                               pushing the surrounding text down. vertical-align cannot
                               fix this (the button is a flex item, so the property is
                               inert); the baseline has to come from an item that declares
                               it. Measured, not assumed -- see cite.mjs's sentence group. */
                            align-self: baseline;
                            /* The truncation itself: single line, ellipsis, no wrap. */
                            white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
                        }
                        .sxng-cite-more { flex: 0 0 auto; opacity: 0.75; font-weight: 700; }
                        .sxng-cite-menu::-webkit-scrollbar { width: 8px; }
                        .sxng-cite-menu::-webkit-scrollbar-thumb {
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.32);
                            border-radius: 8px;
                        }
                        /* A row IS a link: middle-click, cmd-click and copy-link work
                           without a JS click handler. */
                        .sxng-cite-item {
                            display: flex; align-items: flex-start; gap: 0.5rem;
                            padding: 0.42rem 0.5rem;
                            border-radius: 9px;
                            color: inherit; text-decoration: none;
                            transition: background-color 0.12s ease;
                        }
                        .sxng-cite-item + .sxng-cite-item {
                            /* Hairline only on hover-free rows: a border between every row
                               reads as a table, which this is not. */
                            border-top: 1px solid var(--sxng-cite-sep, transparent);
                        }
                        .sxng-cite-item:hover, .sxng-cite-item:focus-visible {
                            background: var(--sxng-cite-hover, var(--sxng-surface-hover));
                            text-decoration: none;
                        }
                        .sxng-cite-item:focus-visible {
                            outline: 2px solid var(--color-result-link-font, #000bbb);
                            outline-offset: -2px;
                        }
                        .sxng-cite-fav {
                            flex: 0 0 auto;
                            width: 1.05rem; height: 1.05rem;
                            margin-top: 0.1rem;
                            border-radius: 4px;
                            display: inline-flex; align-items: center; justify-content: center;
                            background: var(--sxng-cite-fav-bg, var(--sxng-surface-soft));
                            overflow: hidden;
                        }
                        .sxng-cite-fav img {
                            width: 100%; height: 100%; object-fit: contain; display: block;
                        }
                        /* No favicon: the initial letter keeps the row from looking broken
                           rather than merely empty. */
                        .sxng-cite-fav-initial {
                            font-size: 0.66rem; font-weight: 700; line-height: 1;
                            color: var(--sxng-cite-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                        }
                        .sxng-cite-text {
                            min-width: 0; flex: 1 1 auto;
                        }
                        .sxng-cite-domain {
                            display: block;
                            min-width: 0;
                            white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
                            color: var(--sxng-cite-domain-font, var(--color-result-link-font, #000bbb));
                            font-weight: 600;
                        }
                        /* Two-line clamp. Only the -webkit trio does the work here: this
                           Chrome reports display:flow-root for it and honours the
                           clamp, while standard line-clamp on display:block does not
                           clamp at all (measured: 8 lines unclamped). The standard
                           property is therefore left off rather than kept as
                           decoration that silently does nothing. */
                        .sxng-cite-snip {
                            display: -webkit-box;
                            -webkit-box-orient: vertical;
                            -webkit-line-clamp: 2;
                            overflow: hidden;
                            margin-top: 0.12rem;
                            color: var(--sxng-cite-snip-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.7));
                            font-size: 0.86em;
                        }
                        .sxng-cite-state {
                            padding: 0.5rem 0.6rem;
                            color: var(--sxng-cite-snip-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.6));
                            font-size: 0.86em;
                        }
                        /* THE UNRESOLVED PILL -- a marker the page could not match to a
                           source. The rule that used to sit here targeted
                           .sxng-cite-bare, a class nothing ever added, so a pill whose
                           sources were all gone styled nothing and the marker fell back to
                           raw "[1]" text.

                           Deliberately still a pill: hiding the citation entirely would
                           make a hallucinated "[99]" and a well-sourced claim look
                           identical, and would silently shorten an answer whose research
                           span was truncated. But it is visibly NOT a source chip -- no
                           fill, a dashed edge, muted glyph -- so a reader does not trust
                           it the way they trust a domain they can click. cursor: help is
                           the promise that hovering pays; the menu explains why. */
                        .sxng-cite.sxng-cite-unresolved .sxng-cite-btn {
                            background: transparent;
                            border-style: dashed;
                            border-color: var(--sxng-cite-border, var(--sxng-surface-soft));
                            font-weight: 500;
                            font-style: italic;
                            cursor: help;
                        }
                        .sxng-cite.sxng-cite-unresolved .sxng-cite-btn:hover {
                            background: transparent;
                            border-style: dashed;
                        }
                        /* Same muted disc, no favicon: an unresolved source has no host to
                           look up, so it gets the placeholder rather than a broken image
                           request. 0.55 -> 0.3 is the one opacity change carried over from
                           the old glyph rule so this still reads as visibly NOT a source.

                           Targeted at the painted layer, not the box: the box's own opacity
                           would MULTIPLY with the placeholder's 0.55 (0.165) and the disc
                           would vanish rather than mute. */
                        .sxng-cite.sxng-cite-unresolved .sxng-cite-icon.sxng-cite-icon-plain::before { opacity: 0.3; }

                        /* The menu row for a source that does not exist. Not a link, so it
                           must not invite the pointer: no hover background, and a muted
                           label so it does not read as a clickable title. */
                        .sxng-cite-item-unknown { cursor: help; }
                        .sxng-cite-item-unknown:hover { background: transparent; }
                        .sxng-cite-item-unknown .sxng-cite-domain {
                            color: var(--sxng-cite-snip-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.6));
                            font-style: italic;
                        }

                        /* The menu is one body-level fixed overlay shared by every badge
                           (see the note in the renderer for why it cannot be a child of the
                           pill). It is positioned from JS, so left/top are inline styles and
                           nothing here anchors it to a containing block. */
                        .sxng-cite-menu {
                            position: fixed;
                            /* Above the show-more gradient band, which floats over the
                               answer and would otherwise paint over the menu. */
                            z-index: 90;
                            top: 0; left: 0;
                            width: min(22rem, calc(100vw - 1.5rem));
                            max-height: min(19rem, 55vh);
                            overflow-y: auto;
                            padding: 0.3rem;
                            box-sizing: border-box;
                            border: 1px solid var(--sxng-cite-menu-border, var(--sxng-surface-soft));
                            border-radius: 12px;
                            background: var(--sxng-cite-menu-bg, var(--color-base-background, #fff));
                            box-shadow: 0 12px 28px -10px rgba(0, 0, 0, 0.30), 0 2px 6px rgba(0, 0, 0, 0.10);
                            font-size: 0.84rem; font-weight: 400; line-height: 1.45;
                            text-align: start;
                            /* visibility, not display: the box stays laid out so it can be
                               measured for placement before it becomes visible. */
                            opacity: 0; visibility: hidden; pointer-events: none;
                            transition: opacity 0.14s ease, visibility 0s linear 0.14s;
                        }
                        .sxng-cite-menu.sxng-cite-menu-open {
                            opacity: 1; visibility: visible; pointer-events: auto;
                            transition: opacity 0.14s ease, visibility 0s;
                        }

                        /* ---------------------------------------------------------------
                           EDIT A SENT MESSAGE
                           An edit affordance on the user's own bubble only -- the assistant's
                           prose has nothing to correct. Reaching it on hover rather than
                           always-on keeps the bubble a bubble: a permanent pencil in the
                           corner would turn every question into a bordered control and make
                           the thread read as a form.

                           opacity, never display, for the hidden state. display:none cannot be
                           undone by an ancestor's :hover without a second rule that has to
                           agree with the first, and visibility:hidden would leave the button
                           tabbable while invisible -- a keyboard user landing on an invisible
                           control has no idea what they activated.

                           No :focus-within on the bubble as a reveal trigger: the editing state
                           gets its own .sxng-editing class (see beginEdit), which also hides
                           the button. Keyed on :focus-within instead, the pencil would stay
                           visible on top of the open textarea and the two would compete for
                           the same corner. */
                        .sxng-user-msg-row {
                            display: flex;
                            /* centre, not flex-start. The pencil is centred on the bubble's
                               box, which is what "belongs to this message" looks like -- and it
                               is the only value that stays right as the message wraps. With
                               flex-start the button sat against the top edge and needed a
                               hand-tuned margin-top to look level, which read as extra space
                               above it; that margin is now 0 and the arithmetic is the
                               browser's. The bubble is the taller child, so centring moves only
                               the button: the bubble keeps its own box and margins. */
                            align-items: center;
                            justify-content: flex-end;
                            gap: 2px;
                            /* The row inherits the bubble's margins, so the thread's rhythm
                               does not change when the button exists. */
                            margin: 0.9rem 0;
                            /* fade-in-up fills forwards at opacity 1 on the bubble; the row
                               is what is in the flow now, so the entrance animation moves
                               here rather than dying on a detached child. */
                            animation: sxng-fade-in-up 0.3s ease-out forwards;
                        }
                        .sxng-user-msg-row > .sxng-user-msg {
                            margin: 0;
                            animation: none;
                        }
                        /* The pencil deliberately does NOT carry .sxng-btn. That class is the
                           copy/regen treatment -- 32x32, an 18px icon, a background tint and a
                           1px lift on hover -- and this control wants none of that: no tint, no
                           lift, and a bigger icon so an edit affordance on a line of running
                           text is readable at a glance. Sharing the class would make every one
                           of those differences a specificity fight against .sxng-btn:hover
                           (0,2,0), which beats a plain-class rule and loses only because this
                           block happens to sit later in the sheet -- a coupling that breaks the
                           moment either rule moves. So the pencil owns its box, and the ONLY
                           thing it takes from the action row is the hover colour, restated here
                           as the same --color-result-link-font the shared rule resolves to. */
                        .sxng-user-msg-edit {
                            appearance: none;
                            -webkit-appearance: none;
                            flex: 0 0 auto;
                            display: inline-flex;
                            align-items: center;
                            justify-content: center;
                            /* Stated rather than inherited. The deployed theme
                               (sxng-ltr.min.css) sets box-sizing on six per-element rules and
                               on no `button` selector, and no universal (`*`) rule sets it, so the
                               only thing making this border-box would be the UA default -- the
                               kind of dependency that differs between engines and would
                               silently render the button 2px wider and taller than declared,
                               throwing off the centring arithmetic below. */
                            box-sizing: border-box;
                            width: 32px;
                            height: 32px;
                            padding: 0;
                            border: 1px solid transparent;
                            border-radius: 8px;
                            background: transparent;
                            color: var(--sxng-edit-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55));
                            cursor: pointer;
                            opacity: 0;
                            pointer-events: none;
                            transition: color 0.15s ease, opacity 0.15s ease;
                        }
                        /* Larger than the action row's 18px icons, on purpose and at all times:
                           this control sits beside a full line of text it must visually
                           compete with, and it is the only affordance for correcting a message
                           already sent. 22px inside a 32px box keeps a real click target
                           without the icon reading as a heading. */
                        .sxng-user-msg-edit svg { width: 22px; height: 22px; fill: currentColor; }
                        /* Hover changes the COLOUR and nothing else. No background tint and no
                           translateY: the pencil edits a message the reader has already
                           committed, so it should acknowledge the pointer without animating the
                           thread around it. Keep the value in step with .sxng-btn:hover's colour
                           -- both resolve to --color-result-link-font, which is why they still
                           match even though the class is no longer shared. */
                        .sxng-user-msg-edit:hover {
                            color: var(--sxng-edit-hover-font, var(--color-result-link-font, #000bbb));
                        }
                        /* One reveal rule, not three. The :focus-visible variant covers a
                           keyboard user tabbing in from outside the row, where no hover ever
                           fired; a pointer-revealed button is already covered by the row's own
                           :hover, so a :focus:not(:focus-visible) or :has() variant would
                           restate it. */
                        .sxng-user-msg-row:hover .sxng-user-msg-edit,
                        .sxng-user-msg-edit:focus-visible {
                            opacity: 1;
                            pointer-events: auto;
                        }
                        /* No :hover block for the pencil, deliberately: .sxng-btn:hover, which
                           the button also matches, IS its hover treatment, so this file has no
                           second copy of it to keep in step. The focus ring stays because
                           copy/regen have none and a keyboard user needs one. */
                        .sxng-user-msg-edit:focus-visible {
                            outline: 2px solid var(--sxng-edit-focus-ring, var(--color-result-link-font, #000bbb));
                            outline-offset: 1px;
                            opacity: 1;
                        }
                        /* While an answer is being drawn the pencil is a dead control: beginEdit
                           refuses to open an editor mid-stream (it would wipe a half-drawn
                           answer, and startStream's re-entrancy guard would swallow the new
                           request). Offer nothing rather than offer nothing-that-works.

                           .sxng-busy is added when a stream starts and dropped in its finally
                           block, so every exit path clears it. The stream's own .sxng-cursor
                           would have read as the obvious marker and is NOT used: several error
                           paths remove it by hand, and one that missed would leave the pencil
                           hidden for the rest of the session -- a feature silently gone. */
                        #sxng-stream-data.sxng-busy .sxng-user-msg-edit {
                            display: none;
                        }
                        /* No :has() rule and no JS hover bridge FOR THE REVEAL, deliberately.
                           The button is a descendant of the row, so the row is :hover too
                           whenever the pointer is on the button -- the reveal rule above
                           therefore cannot drop out from under the cursor mid-travel, which is
                           the failure those two tricks usually exist to work around. Verified,
                           not assumed: with exactly this markup a pointer walked across the
                           bubble onto the button and row:hover stayed true the whole way, with
                           the button reaching opacity 1 / pointer-events auto and taking the
                           click.
                           Touch and coarse pointers have no hover to earn: without a control
                           that is simply there, "edit my message" is unreachable on a phone
                           -- and this widget's collapsed clamp was built for exactly that
                           reading position. opacity: 0.55 rather than 1 keeps it an
                           affordance rather than an ornament. */
                        @media (hover: none) {
                            .sxng-user-msg-edit { opacity: 0.55; pointer-events: auto; }
                        }
                        /* The editing state. ONE state class, on the ROW, never on the bubble.
                           The pencil is the bubble's SIBLING (they share the flex row), so a
                           .sxng-editing class on the bubble could not reach the button at all
                           -- the rule that hides it would silently match nothing and the pencil
                           would sit on top of the textarea the reader is typing in. Putting it
                           on the row also avoids needing :has() for the same reason.
                           The bubble keeps its shape, background and right-alignment so the box
                           still reads as "my message being corrected" rather than as a fresh
                           composer; the border brightens so the state change is unmistakable.
                           max-height is the single growth limit, with the textarea scrolling the
                           rest -- the same one-owner rule the composer follows. */
                        .sxng-user-msg-row.sxng-editing .sxng-user-msg {
                            width: 100%;
                            max-width: 100%;
                            cursor: default;
                            border-color: var(--sxng-edit-border, var(--color-result-link-font, #000bbb));
                            background: var(--sxng-edit-bg, var(--sxng-user-bg, rgba(48, 80, 255, 0.08)));
                            padding: 0.6rem 0.95rem;
                            text-align: left;
                        }
                        .sxng-user-msg-row.sxng-editing .sxng-user-msg-text { display: none; }
                        .sxng-user-msg-row.sxng-editing .sxng-user-msg-edit {
                            display: none;
                        }
                        .sxng-user-msg-edit-area {
                            display: block;
                            width: 100%;
                            min-height: 2.4rem;
                            max-height: 12rem;
                            background: transparent;
                            border: none;
                            resize: none;
                            overflow-y: auto;
                            color: var(--sxng-edit-text, var(--sxng-user-fg, var(--color-base-font, #333)));
                            /* A <textarea> does NOT inherit font, so these are load-bearing:
                               without them the draft renders in UA serif at a different
                               metric and the bubble jumps as it becomes an editor. */
                            font-family: inherit;
                            font-size: 1rem;
                            line-height: 1.5;
                            white-space: pre-wrap;
                            overflow-wrap: break-word;
                            padding: 0;
                            margin: 0;
                        }
                        .sxng-user-msg-edit-area:focus { outline: none; }
                        /* The hint is generated content, so "Copy answer" cannot paste it out
                           of a thread and nothing of it can be selected into a draft. It lives
                           on the BUBBLE rather than the row so it renders underneath the
                           textarea -- on the row it would land after the pencil, off to the
                           side -- while still being switched by the row's single state class. */
                        .sxng-user-msg-row.sxng-editing .sxng-user-msg::after {
                            content: attr(data-edit-hint);
                            display: block;
                            margin-top: 0.35rem;
                            font-size: 0.72rem;
                            line-height: 1.3;
                            text-align: right;
                            color: var(--sxng-edit-hint-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5));
                        }
                        /* Reduced motion: the row's entrance animation is an opacity fill,
                           so it has to go entirely rather than be shortened, and the pencil
                           keeps a colour it can be seen at. */
                        @media (prefers-reduced-motion: reduce) {
                            .sxng-user-msg-row { animation: none; }
                            .sxng-user-msg-edit { transition: none; }
                            /* The footer entrance is the same class of motion as the
                               row's: kill it outright. opacity: 1 is load-bearing --
                               the base rule's opacity: 0 exists only to be filled
                               forward by the animation, so disabling the animation
                               without it would strand the composer invisible. */
                            .sxng-footer { animation: none; opacity: 1; }
                        }

                        /* ------------------------------------------------------------------
                           Reasoning disclosure (the "thinking" region)
                           ------------------------------------------------------------------
                           A details/summary pair the streaming state machine builds when
                           the model emits a reasoning block. Two visual states, carried by
                           one class on the <details>:

                             .sxng-reasoning-live   the model is still reasoning
                             (class absent)         reasoning has closed

                           Two pieces of the header are CSS-GENERATED, not text nodes:

                             summary::before { content: attr(data-live-label) }
                             summary::after  { content: attr(data-thought-duration) }

                           That is load-bearing, not decorative: "Copy answer" walks the
                           answer tree collecting text, so a real text node reading
                           "Thoughts" or "12s" would paste ahead of the answer. Generated
                           content is invisible to that walk, exactly as the code card's
                           language label already is.
                           ------------------------------------------------------------------ */
                        .sxng-reasoning {
                            margin: 0 0 0.9rem 0;
                            border: 1px solid var(--sxng-thought-border, transparent);
                            border-radius: 12px;
                            background: var(--sxng-thought-bg, var(--sxng-surface-soft));
                            color: var(--sxng-thought-font, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.85));
                            overflow: hidden;
                            font-size: 0.88rem;
                        }
                        /* The summary IS the card header: full-row click target, and the
                           same padding rhythm as the code card's header bar so the two
                           read as one family. */
                        .sxng-reasoning summary {
                            display: flex; align-items: center; gap: 0.5rem;
                            padding: 0.42rem 0.7rem;
                            cursor: pointer;
                            list-style: none;
                            -webkit-user-select: none; user-select: none;
                            color: var(--sxng-thought-label, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                            font-size: 0.82em; font-weight: 600;
                            letter-spacing: 0.02em;
                            transition: background-color 0.15s ease, color 0.15s ease;
                        }
                        /* Hide both native markers: Chrome uses the pseudo-element, and
                           some themes show a marker via ::marker instead. */
                        .sxng-reasoning summary::-webkit-details-marker { display: none; }
                        .sxng-reasoning summary::marker { content: ''; }
                        .sxng-reasoning summary:hover {
                            background: var(--sxng-thought-summary-hover, var(--sxng-surface-hover));
                            color: var(--sxng-thought-font);
                        }
                        .sxng-reasoning summary:focus-visible {
                            outline: 2px solid var(--color-result-link-font, #000bbb);
                            outline-offset: -2px;
                            border-radius: 10px;
                        }
                        .sxng-reasoning summary::before {
                            content: attr(data-live-label);
                            min-width: 0; overflow: hidden;
                            white-space: nowrap; text-overflow: ellipsis;
                        }
                        /* Live state: the label sweeps a sheen across itself. Preferred
                           over a spinner because a spinner being swapped out shifts the
                           row; the label never changes width. */
                        .sxng-reasoning-live summary { color: var(--sxng-thought-label); }
                        .sxng-reasoning-live summary::before {
                            background-image: linear-gradient(
                                90deg,
                                var(--sxng-thought-label) 0%,
                                var(--sxng-thought-shimmer) 45%,
                                var(--sxng-thought-label) 90%
                            );
                            background-size: 220% 100%;
                            /* repeat, not no-repeat -- this line is the whole fix. The
                               label is painted by clipping a gradient to the glyphs with
                               a transparent fill, so where there is no background there
                               is also no text: an unpainted stretch is invisible, not
                               merely dim. With no-repeat the layer can leave the element,
                               and at these offsets roughly a third of the label lost its
                               background at both ends of the cycle -- the reported "text
                               cuts out". Tiling removes the failure mode outright: the
                               element stays covered at every position, so no offset can
                               blank the label. Measured: painted coverage went from 0.66
                               of peak at the extremes to flat across the cycle. */
                            background-repeat: repeat;
                            -webkit-background-clip: text; background-clip: text;
                            -webkit-text-fill-color: transparent; color: transparent;
                            /* linear, not ease-in-out: the animation loops, so easing
                               brings the band to a full stop at each boundary and reads
                               as a hitch every 1.7s. A steady sweep is the sheen. */
                            animation: sxng-thought-shimmer 1.7s linear infinite;
                        }
                        /* The two offsets are arithmetic, not taste. With
                           background-repeat: repeat the layer has period
                           background-size (2.2 label widths), and a percentage p
                           offsets it by p * (1 - 2.2). A looping animation is only
                           continuous when its total travel is a whole number of
                           periods -- here exactly one, so 150% and -33.333% give
                           |183.333| * 1.2 = 2.2 widths exactly.
                           The previous 130%/-30% travelled 1.92 widths: the pattern
                           restarted short of a full tile, so the sheen jumped back by
                           0.28 of the label once per cycle. Measured as a step 2.15x
                           larger than an ordinary frame; these measure 1.0x. */
                        @keyframes sxng-thought-shimmer {
                            0% { background-position: 150% 0; }
                            100% { background-position: -33.333333% 0; }
                        }
                        /* Elapsed time: right-aligned, muted, and only ever present after
                           reasoning closes -- mid-reasoning there is nothing honest to
                           show. tabular-nums stops the digits jittering. */
                        .sxng-reasoning summary::after {
                            content: attr(data-thought-duration);
                            flex: 0 0 auto; margin-inline-start: auto;
                            font-weight: 500; font-size: 0.92em;
                            font-variant-numeric: tabular-nums;
                            letter-spacing: 0;
                            color: var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5));
                        }
                        /* Live dot sits at the head of the row, so nothing shifts when
                           reasoning ends and the chevron takes its place. The base
                           rule keeps the dot's box reserved in BOTH states: sizing it
                           only under .sxng-reasoning-live let the dot collapse to
                           zero width when the class came off, and the chevron jumped
                           ~0.42rem at the exact moment the answer finalized. opacity
                           (not width/display) carries the off state; the pulse
                           animation owns opacity while live, and the reduced-motion
                           block restores a visible 0.75. order: -1 puts the dot
                           ahead of the summary::before label, which generates as
                           the first child box -- "head of the row" means head. */
                        .sxng-thought-dot {
                            order: -1;
                            flex: 0 0 auto;
                            width: 0.42rem; height: 0.42rem;
                            border-radius: 50%;
                            opacity: 0;
                        }
                        .sxng-reasoning-live summary .sxng-thought-dot {
                            background: var(--sxng-thought-accent, var(--color-result-link-font, #000bbb));
                            animation: sxng-thought-pulse 1.25s ease-in-out infinite;
                        }
                        @keyframes sxng-thought-pulse {
                            0%, 100% { opacity: 0.28; transform: scale(0.72); }
                            50% { opacity: 1; transform: scale(1); }
                        }
                        /* Chevron drawn with borders, not an inline <svg>, so building
                           the disclosure still needs no markup string to assign. */
                        .sxng-thought-chev {
                            flex: 0 0 auto;
                            width: 0.38rem; height: 0.38rem;
                            border-right: 1.6px solid currentColor;
                            border-bottom: 1.6px solid currentColor;
                            transform: rotate(45deg);
                            opacity: 0.55;
                            transition: transform 0.2s ease, opacity 0.2s ease;
                        }
                        /* Closed: chevron points right. Open: it unfolds to point down. */
                        .sxng-reasoning:not([open]) summary .sxng-thought-chev { transform: rotate(-45deg); }
                        .sxng-reasoning[open] summary {
                            display: flex;
                            border-bottom: 1px solid var(--sxng-thought-divider, var(--sxng-hairline, #ddd));
                        }
                        .sxng-reasoning[open] summary .sxng-thought-chev {
                            transform: rotate(45deg);
                            opacity: 0.8;
                        }
                        .sxng-reasoning:hover summary .sxng-thought-chev { opacity: 0.9; }
                        .sxng-thought-content {
                            /* padding, not margin: the body text then never sits under a
                               rounded corner, and the open state has a real surface. */
                            padding: 0.55rem 0.7rem 0.7rem;
                            white-space: pre-wrap;
                            overflow-wrap: anywhere;
                            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                            font-size: 0.92em; line-height: 1.6;
                            color: var(--sxng-thought-font);
                            animation: sxng-fade-in 0.25s ease-out;
                        }
                        @media (prefers-reduced-motion: reduce) {
                            .sxng-reasoning-live summary::before,
                            .sxng-reasoning-live summary .sxng-thought-dot,
                            .sxng-thought-content {
                                animation: none;
                            }
                            /* The sheen exists only as a clipped gradient with a
                               transparent fill; killing the animation without restoring
                               a colour would leave the label invisible. */
                            .sxng-reasoning-live summary::before {
                                -webkit-text-fill-color: var(--sxng-thought-label);
                                color: var(--sxng-thought-label);
                                background-image: none;
                            }
                            .sxng-reasoning-live summary .sxng-thought-dot { opacity: 0.75; }
                            .sxng-reasoning summary,
                            .sxng-thought-chev { transition: none; }
                        }
                        /* ------------------------------------------------------------------
                           The action timeline inside the pill
                           ------------------------------------------------------------------
                           One <details class="sxng-reasoning"> per response holds every
                           action the model took -- reasoning blocks and self-directed
                           searches -- as a rung on this rail. The rules above remain the
                           card; these draw the rail, the nodes and the per-action row.

                           The rail is two segments per rung -- above the node and below
                           it -- rather than one border on the body, so it can start at the
                           FIRST node and stop at the LAST one. A body-height border would
                           run past the last rung to the card's edge, which reads as "more
                           actions are coming" forever; one ::before per item cannot do it
                           either, because hiding it on the last rung would also hide the
                           segment connecting the previous node to it. The two segments
                           meet exactly at the box edges, so the rail stays unbroken.

                           Node and rail share one centre line: the node spans
                           0.31rem..0.81rem, so both segments stop at 0.56rem, and the
                           rail's own centre is 0.3rem -- the node's centre -- placed by
                           calc() against its 1.5px width rather than by a second
                           hand-tuned offset that would drift the day either changed.
                           ------------------------------------------------------------------ */
                        .sxng-tl-body {
                            display: flex; flex-direction: column;
                            /* Symmetric vertically: the first rung now sits as far below
                               the header as the last sits above the card's bottom edge.
                               The rail is a list, and a list whose first row is tucked
                               under the header reads as clipped rather than compact. */
                            padding: 0.62rem 0.7rem;
                            animation: sxng-fade-in 0.25s ease-out;
                        }
                        .sxng-tl-item {
                            position: relative;
                            padding: 0.18rem 0 0.18rem 1.15rem;
                            min-width: 0;
                        }
                        .sxng-tl-item::before, .sxng-tl-item::after {
                            content: '';
                            position: absolute;
                            left: calc(0.3rem - 0.75px);
                            width: 1.5px;
                            background: var(--sxng-tl-rail, var(--sxng-hairline, #ddd));
                        }
                        .sxng-tl-item::before { top: 0; height: 0.56rem; }
                        .sxng-tl-item::after { top: 0.56rem; bottom: 0; }
                        /* First rung: nothing above its node. Last rung: nothing below
                           it. An only child gets neither, so a single action reads as a
                           node with no dangling line. */
                        .sxng-tl-item:first-child::before { display: none; }
                        .sxng-tl-item:last-child::after { display: none; }
                        .sxng-tl-node {
                            position: absolute; left: 0.05rem; top: 0.31rem;
                            box-sizing: border-box;
                            width: 0.5rem; height: 0.5rem; border-radius: 50%;
                            border: 1.5px solid var(--sxng-tl-node, var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5)));
                            background: var(--sxng-thought-bg, var(--sxng-surface-soft, #fff));
                        }
                        .sxng-tl-item-live .sxng-tl-node {
                            border-color: var(--sxng-thought-accent, var(--color-result-link-font, #000bbb));
                            background: var(--sxng-thought-accent, var(--color-result-link-font, #000bbb));
                            animation: sxng-thought-pulse 1.25s ease-in-out infinite;
                        }
                        .sxng-tl-head {
                            display: flex; align-items: baseline; gap: 0.5rem;
                            min-width: 0;
                        }
                        .sxng-tl-label {
                            min-width: 0; overflow: hidden;
                            white-space: nowrap; text-overflow: ellipsis;
                            font-size: 0.86em; font-weight: 600; letter-spacing: 0.02em;
                            color: var(--sxng-tl-font, var(--sxng-thought-label, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72)));
                        }
                        .sxng-tl-item-live .sxng-tl-label {
                            color: var(--sxng-thought-label, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72));
                        }
                        /* Per-action elapsed time. Read from the rung, not the card
                           summary, so the one place a duration lives is the rung it
                           belongs to. */
                        .sxng-tl-meta {
                            flex: 0 0 auto; margin-inline-start: auto;
                            font-size: 0.82em; font-weight: 500;
                            font-variant-numeric: tabular-nums;
                            color: var(--sxng-tl-meta, var(--sxng-thought-meta, rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5)));
                        }
                        /* The rung's own body: chain-of-thought text for a reasoning
                           action, the adopted sources for a search. Reuses
                           .sxng-thought-content so the two states stay one family, but
                           replaces that rule's card padding -- the item already indents. */
                        .sxng-tl-item .sxng-thought-content {
                            padding: 0.2rem 0 0.05rem;
                        }
                        /* A reasoning rung's text arrives incrementally; an empty one
                           would otherwise reserve a line of padding for nothing. */
                        .sxng-tl-item .sxng-thought-content:empty { display: none; }
                        @media (prefers-reduced-motion: reduce) {
                            .sxng-tl-body { animation: none; }
                            .sxng-tl-item-live .sxng-tl-node { animation: none; opacity: 0.8; }
                        }
'''
