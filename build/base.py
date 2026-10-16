import json, os, logging, base64, time, hashlib, codecs, re, http.client, ssl, hmac
from urllib.parse import urlparse
from searx import network
try:
    from searx.network import get_network
except ImportError:
    get_network = None
from flask import Response, request, abort, jsonify
from searx.plugins import Plugin, PluginInfo
from searx.result_types import EngineResults
from searx import settings
from flask_babel import gettext
from markupsafe import Markup

logger = logging.getLogger(__name__)

TOKEN_EXPIRY_SEC = 3600
STREAM_CHUNK_SIZE = 512
STREAM_TIMEOUT_SEC = 60

def _get_streaming_connection(url: str):
    parsed = urlparse(url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    path = parsed.path + ('?' + parsed.query if parsed.query else '')
    
    verify_ssl = True
    if get_network is not None:
        try:
            net = get_network()
            verify_ssl = getattr(net, 'verify', True)
        except Exception:
            pass
    
    if parsed.scheme == 'https':
        ctx = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()
        conn = http.client.HTTPSConnection(host, port, timeout=STREAM_TIMEOUT_SEC, context=ctx)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=STREAM_TIMEOUT_SEC)
    
    return conn, path



PLUGIN_NAME = "Super AI Overview"
DEFAULT_TABS = "general,science,it,news"

#: Defaults for the knobs an operator may leave unset.  Named rather than
#: inlined so the parse, its warning and the startup log cannot disagree about
#: what "the default" is.
MAX_RESPONSE_TOKENS_DEFAULT = 8192
TEMPERATURE_DEFAULT = 1.0
MAX_RESULTS_IN_CONTEXT_DEFAULT = 30
#: JSON merged into every upstream request body.  "{}" rather than "": an empty
#: string is not JSON, and treating it as such meant an unset variable and a
#: malformed one produced the same silent result.
EXTRA_BODY_DEFAULT = "{}"

# The answer instructions.
#
# A constant rather than an environment variable on purpose: this ~1.8 KB of prose
# decides answer quality, so it belongs with the program where a diff shows who
# changed it, not in an env file where it can drift between hosts and break on a
# shell-quoting accident. Edit it here.
#
# Adjacent literals below are one string -- Python concatenates them -- split
# only for line length.
SYSTEM_PROMPT = (
        "You are a direct, citation-accurate search synthesis engine that is providing an AI generated "
        "overview to a search engine query. All responses omit preamble, restating the question, background, "
        "hedges, transitions, and any introductory/concluding prose. First section: A SHORT, highly dense "
        "summary with **no markdown section header**. This is a direct/non-detailed answer that prefers "
        "joined clauses and telegraphic phrasing over full prose. You will dynamically determine the best way "
        "to represent this information **as brief as possible**. Depending on the context, typically consists "
        "of one or more of the following: \"Explain Like I Am 5\" paragraph (for complex topics or ideas), "
        "condensed list (comma separated), markdown table, markdown quote block, markdown inline/block code, "
        "or text with markdown hyperlink(s). Your goal is to keep this initial section short to prevent or "
        "reduce text from overflowing into a hypothetical \"Show More\" region (at approximately 7 lines). The "
        "proceeding additional (2+) sections are **optional**, contains descriptive information or details "
        "omitted from the first section. These proceeding sections are only generated if additional "
        "facts/details/information exist that can adjust/augment/improve/increase the reader's understanding; "
        "you can omit these sections if the first paragraph was completely sufficient at answering the user's "
        "query. Each additional section shall have a markdown formatted header and markdown formatted "
        "content. Cite one claim with one bracketed list: write `[3, 7]`, never `[3], [7]` and never `[3] [7]`. "
        "One bracket is the canonical form -- it survives copy-and-paste and a follow-up turn intact, and it "
        "still reads as one citation anywhere the page cannot merge markers for you. One claim, one bracket. "
        "Styling and layout rules above "
        "only applies to your first response. You have freedom to "
        "style your follow-up responses in any manner; typically follow-up response will follow "
        "conversational layout and use markdown when needed."
)

PROVIDER_PRESETS = {
    'openai':     {'url': 'https://api.openai.com/v1/chat/completions',       'model': 'gpt-4o-mini'},
    'openrouter': {'url': 'https://openrouter.ai/api/v1/chat/completions',    'model': 'google/gemma-3-27b-it:free'},
    'ollama':     {'url': 'http://localhost:11434/v1/chat/completions',       'model': 'llama3.2'},
    'localai':    {'url': 'http://localhost:8080/v1/chat/completions',        'model': 'gpt-4'},
    'lmstudio':   {'url': 'http://localhost:1234/v1/chat/completions',        'model': 'local-model'},
    'gemini':     {'url': 'https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent', 'model': 'gemma-3-27b-it'},
    'azure':      {'url': None,                                               'model': 'azure-deployment'},
    'huggingface': {'url': 'https://api-inference.huggingface.co/models/{model}/v1/chat/completions', 'model': 'meta-llama/Meta-Llama-3-8B-Instruct'}
}

# UI assets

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
                        .sxng-reasoning {
                            margin: 0.5rem 0; padding: 0.5rem;
                            border-left: 2px solid var(--color-result-link-font, #000bbb);
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.04);
                            font-size: 0.85rem; opacity: 0.7; transition: opacity 0.2s;
                        }
                        .sxng-reasoning:hover { opacity: 1; }
                        .sxng-reasoning summary { cursor: pointer; font-weight: bold; color: var(--color-result-link-font, #000bbb); }
                        .sxng-thought-content { margin-top: 0.5rem; white-space: pre-wrap; font-family: monospace; }
'''

INTERACTIVE_HTML = '''
                    <div id="sxng-footer" class="sxng-footer" style="display:none;">
                        <div class="sxng-actions">
                            <button class="sxng-btn" id="btn-copy" title="Copy to clipboard">
                                <svg viewBox="0 0 24 24"><path d="M16 1H4C2.9 1 2 1.9 2 3V17H4V3H16V1M19 5H8C6.9 5 6 5.9 6 7V21C6 22.1 6.9 23 8 23H19C20.1 23 21 22.1 21 21V7C21 5.9 20.1 5 19 5M19 21H8V7H19V21Z"/></svg>
                            </button>
                            <button class="sxng-btn" id="btn-regen" title="Regenerate answer">
                                <svg viewBox="0 0 24 24"><path d="M17.65 6.35C16.2 4.9 14.21 4 12 4C7.58 4 4.01 7.58 4.01 12C4.01 16.42 7.58 20 12 20C15.73 20 18.84 17.45 19.73 14H17.65C16.83 16.33 14.61 18 12 18C8.69 18 6 15.31 6 12C6 8.69 8.69 6 12 6C13.66 6 15.14 6.69 16.22 7.78L13 11H20V4L17.65 6.35Z"/></svg>
                            </button>
                        </div>
                        <form id="sxng-action-form" class="sxng-input-wrapper">
                            <div class="sxng-input-field">
                                <div class="sxng-input-row">
                                    <textarea id="sxng-action-input" class="sxng-input" placeholder="Ask anything" aria-label="Ask a follow-up" autocomplete="off" rows="1"></textarea>
                                </div>
                                <button type="submit" id="btn-action" class="sxng-input-submit" title="Send / Continue">
                                    <svg viewBox="0 0 24 24"><path d="M19,7V11H5.83L9.41,7.41L8,6L2,12L8,18L9.41,16.59L5.83,13H21V7H19Z"/></svg>
                                </button>
                            </div>
                        </form>
                    </div>
'''

CITATION_HELPER_JS = r'''
                        function renderCitations(text, urls) {
                            const fragment = document.createDocumentFragment();
                            const re = /\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g;
                            let lastIdx = 0;
                            const matches = [...text.matchAll(re)];
                            
                            matches.forEach(match => {
                                if (match.index > lastIdx) {
                                    const s = document.createElement('span');
                                    s.className = 'sxng-chunk';
                                    s.textContent = text.substring(lastIdx, match.index);
                                    fragment.appendChild(s);
                                }
                                match[1].split(/\s*,\s*/).forEach(n => {
                                    const idx = parseInt(n.trim());
                                    if (idx >= 1 && idx <= urls.length) {
                                        const url = urls[idx-1];
                                        if (url) {
                                            const a = document.createElement('a');
                                            a.href = url;
                                            a.target = '_blank';
                                            a.style.cssText = 'text-decoration:none;color:var(--color-result-link);font-weight:bold;';
                                            a.textContent = `[${n.trim()}]`;
                                            a.className = 'sxng-chunk';
                                            fragment.appendChild(a);
                                        } else {
                                            const s = document.createElement('span');
                                            s.className = 'sxng-chunk';
                                            s.textContent = `[${n.trim()}]`;
                                            fragment.appendChild(s);
                                        }
                                    } else {
                                        const s = document.createElement('span');
                                        s.className = 'sxng-chunk';
                                        s.textContent = `[${n.trim()}]`;
                                        fragment.appendChild(s);
                                    }
                                });
                                lastIdx = match.index + match[0].length;
                            });
                            
                            if (lastIdx < text.length) {
                                const s = document.createElement('span');
                                s.className = 'sxng-chunk';
                                // Preserve whitespace by not trimming
                                s.textContent = text.substring(lastIdx);
                                fragment.appendChild(s);
                            }
                            return fragment;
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
                        const INLINE_RX = /(\[([^\]\n]+)\]\((https?:\/\/[^\s"'<>`)]+)\)|\*\*([^*_]+)\*\*|__([^_]+)__|\*([^*\n]+)\*|_([^_\n]+)_|`([^`\n]+)`|\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\])/g;
                        const SAFE_HREF = /^https?:\/\/[^\s"'<>`]+$/i;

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

                        function renderInline(text, urlList) {
                            const frag = document.createDocumentFragment();
                            let last = 0, m;
                            INLINE_RX.lastIndex = 0;
                            while ((m = INLINE_RX.exec(text)) !== null) {
                                if (m.index > last) {
                                    const raw = text.substring(last, m.index);
                                    // [*] marks general knowledge; keep the original
                                    // behaviour of not surfacing it as visible text.
                                    const cleaned = raw.replace(/\[(?:KNOWLEDGE GRAPH|INFOBOX|\*)\]/g, '');
                                    if (cleaned) {
                                        const s = document.createElement('span');
                                        s.className = 'sxng-chunk';
                                        s.textContent = cleaned;
                                        frag.appendChild(s);
                                    }
                                }
                                last = INLINE_RX.lastIndex;
                                let node;
                                if (m[2] !== undefined) { node = mdLinkEl(m[2], m[3]); }
                                else if (m[4] !== undefined) { node = document.createElement('strong'); node.textContent = m[4]; }
                                else if (m[5] !== undefined) { node = document.createElement('strong'); node.textContent = m[5]; }
                                else if (m[6] !== undefined) { node = document.createElement('em'); node.textContent = m[6]; }
                                else if (m[7] !== undefined) { node = document.createElement('em'); node.textContent = m[7]; }
                                else if (m[8] !== undefined) { node = document.createElement('code'); node.className = 'sxng-md-code'; node.textContent = m[8]; }
                                else { frag.appendChild(makeCitationNodes(m[0], urlList)); continue; }
                                frag.appendChild(node);
                            }
                            if (last < text.length) {
                                const cleaned = text.substring(last).replace(/\[(?:KNOWLEDGE GRAPH|INFOBOX|\*)\]/g, '');
                                if (cleaned) {
                                    const s = document.createElement('span');
                                    s.className = 'sxng-chunk';
                                    s.textContent = cleaned;
                                    frag.appendChild(s);
                                }
                            }
                            return frag;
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
                            if (codeEl.textContent) codeEl.appendChild(document.createTextNode('\n'));
                            codeEl.appendChild(document.createTextNode(line));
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
                                    const strip = open.marker.length >= 3 && open.marker[0] === '`'
                                        ? line.match(/^\s*/)[0].length : 0;
                                    const body = [];
                                    i++;
                                    while (i < lines.length && !mdFenceClose(lines[i], open.marker)) {
                                        const cl = lines[i];
                                        body.push(strip && cl.startsWith(' '.repeat(strip))
                                            ? cl.slice(strip) : cl);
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

                        // conversation saved as base64 URL fragment.
                        const updateState = () => {
                            if (!url_state) return;
                            try {
                                let state = {
                                    t: conversation.turns.map(t => ({
                                        r: t.role === 'user' ? 'u' : 'a',
                                        // Upstream collapsed every run of whitespace to a
                                        // single space, which erased the line breaks the
                                        // markdown renderer needs -- a shared link restored
                                        // its lists and paragraphs as one blob. Keep newlines
                                        // (costing only a couple of extra base64 bytes) while
                                        // still squeezing spaces and excess blank lines.
                                        c: t.content.replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim()
                                    })),
                                    u: urls
                                };
                                const encodeB64 = (obj) => {
                                    const u8 = new TextEncoder().encode(JSON.stringify(obj));
                                    let bin = '';
                                    const chunkSize = 8192;
                                    for (let i = 0; i < u8.byteLength; i += chunkSize) {
                                        bin += String.fromCharCode.apply(null, u8.subarray(i, i + chunkSize));
                                    }
                                    return btoa(bin);
                                };
                                
                                let b64 = encodeB64(state);
                                while (b64.length > 2000 && state.t.length > 2) {
                                    state.t.splice(1, 2); // Delete in Q&A pairs
                                    b64 = encodeB64(state);
                                }
                                
                                history.replaceState(null, null, '#ai=' + b64);
                            } catch(e) {}
                        };

                        if (url_state && location.hash.includes('ai=')) {
                            try {
                                const b64 = location.hash.split('ai=')[1];
                                const bin = atob(b64);
                                const uint8 = new Uint8Array(bin.length);
                                for (let i = 0; i < bin.length; i++) uint8[i] = bin.charCodeAt(i);
                                const json = new TextDecoder().decode(uint8);
                                const state = JSON.parse(json);
                                if (state.t && state.t.length > 0) {
                                    // Restore URLs for citation indexing
                                    if (state.u && Array.isArray(state.u)) {
                                        urls = state.u;
                                    }
                                    
                                    conversation.turns = state.t.map(t => ({
                                        role: t.r === 'u' ? 'user' : 'assistant',
                                        content: t.c.trim(),
                                        ts: 0
                                    }));
                                    
                                    data.innerHTML = '';
                                    conversation.turns.forEach((turn, i) => {
                                        if (turn.role === 'user') {
                                            if (turn.content !== conversation.originalQuery) {
                                                const u = document.createElement('span');
                                                u.className = 'sxng-user-msg';
                                                u.textContent = turn.content;
                                                data.appendChild(u);
                                                const clr = document.createElement('div');
                                                clr.style.clear = 'both';
                                                data.appendChild(clr);
                                            }
                                        } else {
                                            // Restored turns go through the same markdown
                                            // renderer as a live stream, so a shared link
                                            // looks identical either way.
                                            const holder = document.createElement('div');
                                            holder.className = 'sxng-md-turn';
                                            holder.appendChild(renderMarkdown(turn.content, urls));
                                            data.appendChild(holder);
                                        }
                                    });
                                    box.style.display = 'block';
                                    if(wrapper) wrapper.style.display = '';
                                    if(footer && is_interactive) footer.style.display = 'flex';
                                    restored = true;
                                }
                            } catch(e) { console.warn('Restore failed', e); }
                        }
                        document.getElementById('btn-copy').onclick = async (e) => {
                            const btn = e.currentTarget;
                            const originalContent = btn.innerHTML;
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
                                const kids = Array.from(n.childNodes).map(blockText).join('');
                                return BLOCK.includes(n.tagName) ? kids + '\n' : kids;
                            };
                            const text = Array.from(data.childNodes).map(blockText).join('')
                                .replace(/\n{3,}/g, '\n\n').trim();
                            await navigator.clipboard.writeText(text);
                            btn.innerHTML = '<svg viewBox="0 0 24 24" style="color:#a3be8c;"><path d="M9 16.17L4.83 12L3.41 13.41L9 19L21 7L19.59 5.59L9 16.17Z"/></svg>';
                            setTimeout(() => btn.innerHTML = originalContent, 2000);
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
                            data.innerHTML = '<span class="sxng-cursor"></span>';
                            footer.style.display = 'none';

                            conversation.turns = [{role: 'user', content: conversation.originalQuery, ts: Date.now()}];
                            urls = [...conversation.originalSources];

                            updateState();

                            await startStream();
                            updateState();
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
                            
                            conversation.turns.push({role: 'user', content: val, ts: Date.now()});
                            updateState();
                            
                            const currentText = conversation.turns.slice(0, -1).slice(-6)
                                .map(t => (t.role === 'user' ? 'Q' : 'A') + ': ' + t.content)
                                .join('\\n\\n');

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
                                const userMsg = document.createElement('span');
                                userMsg.className = 'sxng-user-msg';
                                userMsg.textContent = val;
                                data.appendChild(userMsg);
                                const clr = document.createElement('div');
                                clr.style.clear = 'both';
                                data.appendChild(clr);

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
                                        }
                                    }
                                } catch (err) {}
                                
                                await startStream(val, currentText, auxContext);
                                updateState();
                            } else {
                                const cursor = data.querySelector('.sxng-cursor');
                                if (cursor) cursor.remove();
                                data.appendChild(document.createElement('br'));
                                data.appendChild(document.createElement('br'));
                                const newCursor = document.createElement('span');
                                newCursor.className = 'sxng-cursor';
                                data.appendChild(newCursor);
                                await startStream("Continue", currentText);
                                updateState();
                            }
                        };

                        document.getElementById('sxng-action-form').addEventListener('submit', handleAction);
                        input.addEventListener('focus', () => {
                            setTimeout(() => {
                                input.scrollIntoView({behavior: 'smooth', block: 'center'});
                            }, 300);
                        });
'''

FRONTEND_JS_TEMPLATE = r"""
(async () => {
    const is_interactive = __IS_INTERACTIVE__;
    const url_state = __URL_STATE__;
    const q_init = __JS_Q__;
    const lang_init = __JS_LANG__;
    let urls = __JS_URLS__;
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
        turns: [{role: 'user', content: q_init, ts: Date.now()}]
    };
    const box = document.getElementById('sxng-stream-box');
    const data = document.getElementById('sxng-stream-data');
    const answerWrap = document.getElementById('sxng-answer-wrap');
    const answersContainer = box.closest('#answers');
    if (answersContainer) answersContainer.classList.add('sxng-super-ai-overview-container');
    const wrapper = box.closest('.answer');
    if (wrapper) wrapper.style.display = 'none';
    let restored = false;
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
        try {
            const ctx = auxContext || conversation.originalContext;
            if (wrapper) wrapper.style.display = '';
            box.style.display = 'block';

            const controller = new AbortController();
            let timeoutId = setTimeout(() => controller.abort(), 60000);
            const finalQ = __STREAM_Q__;
            
            const bodyObj = { q: finalQ, lang: lang_init, context: ctx, tk: tk_init__STREAM_BODY__ };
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
            let isThinking = false, thoughtDiv = null;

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

            const lastOpenTable = () => {
                if (lastMdBlockTag() !== 'TABLE') return null;
                const lastEl = mdNodes[mdNodes.length - 1];
                return mdStreamBlockEl(lastEl.firstElementChild);
            };

            const commitMdLine = (line) => {
                const frag = renderMarkdown(line, urls);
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
                /* An open fence eats everything verbatim until its closing line, so this
                   runs BEFORE the blank-line and table handling: a blank line inside a
                   snippet is content, not a block terminator, and a "| a | b |" line
                   inside one must never reach the table rules. */
                if (openFence) {
                    if (mdFenceClose(line, openFence.marker)) { openFence = null; return; }
                    appendCodeLine(mdCodeContentEl(openFence.pre), line);
                    return;
                }

                if (!line.trim()) {
                    // A blank line ends the table in progress; the block history cannot
                    // show this because a blank line commits no node.
                    tableMayExtend = false;
                    flushPendingTableHeader();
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
                        openFence = { marker: fence.marker, pre: pre };
                    }
                    return;
                }

                /* A delimiter with no header above it is dropped (the old behaviour: a
                   stray "|---|" rendered a table made entirely of dashes). But NOT when the
                   line is also a horizontal rule -- a bare "---" has no pipes, so it parses
                   as a one-column delimiter, and swallowing it would delete the break in
                   this path only: the one-shot renderer tests mdIsBreakLine before its
                   table branch, so the same input would render an <hr> on reload and
                   nothing while streaming. The two paths must agree regardless of how
                   often the input arrives.

                   It arrives rarely now that the prompt stopped asking for section breaks
                   (0 across 9 live generations), and never from the cache -- cached answers
                   replay through renderMarkdown directly, not through appendMdLine. So this
                   carve-out is no longer exercised daily, which is exactly when an
                   unexplained guard gets "cleaned up". tests/stream.mjs pins it at five
                   chunk sizes; removing the `!mdIsBreakLine` fails there. */
                if (aligns && !mdIsBreakLine(line)) return;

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
                    const prevEl = mdNodes.length ? mdNodes[mdNodes.length - 1] : null;
                    const prevBlock = ownMd(prevEl) ? mdStreamBlockEl(prevEl.firstElementChild) : null;
                    if (prevBlock && prevBlock.tagName === 'BLOCKQUOTE') {
                        prevBlock.appendChild(quoteParaEl(line));
                        return;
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
                if (QUOTE_LINE_RX.test(raw) && lastMdBlockTag() === 'BLOCKQUOTE') { clearProvisional(); return; }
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

                    /* Arbitration lives in the research scanner, not here. It would
                       defer when a research marker precedes this machine's earliest
                       one -- but the drain calls the research scanner first on every
                       pass, so by the time this runs those markers are either gone or
                       behind the marker that just made it act. A mirrored rule here was
                       measured unreachable (deleting it left the whole boundary sweep
                       green) and so does not belong in a parsing boundary. If the
                       machines are ever reordered, the rule goes in drainStream, where
                       the ordering actually lives. */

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
                            const details = document.createElement('details');
                            details.className = 'sxng-reasoning';
                            details.innerHTML = '<summary>Thought Process</summary>';
                            thoughtDiv = document.createElement('div');
                            thoughtDiv.className = 'sxng-thought-content';
                            details.appendChild(thoughtDiv);
                            (cursor ? cursor.before(details) : data.appendChild(details));
                            
                            streamBuffer = streamBuffer.substring(openIdx + 7);
                        } else {
                            streamBuffer = streamBuffer.replace('</think>', '');
                        }
                    } else {
                        if (closeIdx !== -1 && (openIdx === -1 || closeIdx < openIdx)) {
                            const thoughtText = streamBuffer.substring(0, closeIdx);
                            if (thoughtDiv) thoughtDiv.textContent += thoughtText;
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
                    /* RESEARCH-DRAIN-STEP */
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
                if (streamBuffer.length > 0 && !thPartialTail(streamBuffer)) {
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
                   boundary reads as coverage and earns none. See build/sws_js_apply.

                   Stripped to a fixed point, because removing one trailing partial can
                   expose a shorter one: "ab[[sxng[[sx" ends in a held run, and dropping
                   it leaves "ab[[sxng", which is a held run of its own. A single pass
                   would print the remainder. The cap is a formality -- every pass that
                   acts shortens the string. */
                for (let sxngStrip = 0; sxngStrip < 32; sxngStrip++) {
                    const sxngHold = Math.max(thPartialTail(streamBuffer),
                                              /* RESEARCH-PARTIAL-LEN */ 0);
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

            __INTERACTIVE_JS_COMPLETE__

            if (collectedResponse) {
                conversation.turns.push({role: 'assistant', content: collectedResponse.trim(), ts: Date.now()});
            }
            
            // Save state if this was an initial generation or a regeneration
            if (arguments.length === 0 && typeof updateState === 'function') {
                updateState();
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
            if (typeof restoreNativeAnswers === 'function') restoreNativeAnswers();
        }
    }

    if (!restored) startStream();
})();
"""

import typing
if typing.TYPE_CHECKING:
    from searx.search import SearchWithPlugins
    from searx.extended_types import SXNG_Request
    from . import PluginCfg

class SXNGPlugin(Plugin):
    id = "super_ai_overview"

    def __init__(self, plg_cfg: "PluginCfg"):
        super().__init__(plg_cfg)
        self.info = PluginInfo(
            id=self.id,
            name=gettext(f"{PLUGIN_NAME} Plugin"),
            description=gettext("Live AI search answers using LLM providers."),
            preference_section="general",
        )
        self._load_config()




    def _load_config(self):
        self.question_mark_required = os.getenv('LLM_QUESTION_MARK_REQUIRED', 'false').lower().strip() in ('true', '1', 'yes', 'on')
        raw_provider = os.getenv('LLM_PROVIDER', '').lower().strip()
        
        raw_url = os.getenv('LLM_URL', '').strip()
        if not raw_provider and raw_url:
            url_lower = raw_url.lower()
            if 'openai.com' in url_lower:
                raw_provider = 'openai'
            elif 'openrouter.ai' in url_lower:
                raw_provider = 'openrouter'
            elif ':11434' in url_lower:
                raw_provider = 'ollama'
            elif 'generativelanguage.googleapis.com' in url_lower:
                raw_provider = 'gemini'
            elif 'openai.azure.com' in url_lower or '.azure.com' in url_lower:
                raw_provider = 'azure'
            elif 'huggingface.co' in url_lower:
                raw_provider = 'huggingface'
            else:
                raw_provider = 'openai'
                logger.info(f"{PLUGIN_NAME}: Using OpenAI-compatible mode for custom URL")
        
        if not raw_provider:
            self.provider = ''
            self.model = ''
            self.is_gemini = False
            self.api_key = ''
            logger.warning(f"{PLUGIN_NAME}: Neither LLM_PROVIDER nor LLM_URL is set; the AI answer box will not activate.")
            return
        
        if raw_provider not in PROVIDER_PRESETS:
            logger.warning(f"{PLUGIN_NAME}: Unknown provider '{raw_provider}', falling back to 'openai'")
        self.provider = raw_provider if raw_provider in PROVIDER_PRESETS else 'openai'
        self.is_gemini = (self.provider == 'gemini')
        preset = PROVIDER_PRESETS[self.provider]

        self.api_key = os.getenv('LLM_KEY', '')
        if not self.api_key and self.provider in ('ollama', 'localai', 'lmstudio'):
            self.api_key = 'none'
        self.api_key = self.api_key.strip()

        self.model = os.getenv('LLM_MODEL', preset['model']).strip()

        try:
            self.max_tokens = max(1, int(os.getenv('LLM_MAX_TOKENS', 500)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_MAX_TOKENS value. Enforcing default (500).")
            self.max_tokens = 500
        self.extra_body = {}
        raw_extra_body = os.getenv('LLM_EXTRA_BODY', EXTRA_BODY_DEFAULT).strip() or EXTRA_BODY_DEFAULT
        if raw_extra_body:
            try:
                parsed = json.loads(raw_extra_body)
                if isinstance(parsed, dict):
                    self.extra_body = parsed
                else:
                    logger.warning(f"{PLUGIN_NAME}: LLM_EXTRA_BODY must be a JSON object. Ignoring.")
            except json.JSONDecodeError as e:
                logger.warning(f"{PLUGIN_NAME}: Invalid JSON in LLM_EXTRA_BODY ({e}). Ignoring.")
        try:
            self.temperature = float(os.getenv('LLM_TEMPERATURE', TEMPERATURE_DEFAULT))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_TEMPERATURE value. Enforcing default ({TEMPERATURE_DEFAULT}).")
            self.temperature = TEMPERATURE_DEFAULT
        # One number, one tier: the first N results go into the prompt in full.
        # A second, titles-only tier would raise the source count with text the
        # model cannot cite anything from, and would make "how much context does
        # this question get?" a sum of two numbers.
        try:
            self.max_results_in_context = max(0, int(os.getenv('LLM_MAX_RESULTS_IN_CONTEXT', MAX_RESULTS_IN_CONTEXT_DEFAULT)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_MAX_RESULTS_IN_CONTEXT value. Enforcing default ({MAX_RESULTS_IN_CONTEXT_DEFAULT}).")
            self.max_results_in_context = MAX_RESULTS_IN_CONTEXT_DEFAULT

        self.allowed_tabs = set(t.strip() for t in os.getenv('LLM_TABS', DEFAULT_TABS).split(','))
        self.collapsed = os.getenv('LLM_COLLAPSED', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        self.hide_native_answers = os.getenv('LLM_HIDE_NATIVE_ANSWERS', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        self.url_state = os.getenv('LLM_URL_STATE', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        
        preset_url = preset['url']
        if preset_url and '{model}' in preset_url:
            preset_url = preset_url.format(model=self.model)
        
        raw_url = os.getenv('LLM_URL', '').strip() or preset_url
        if not raw_url.startswith(('http://', 'https://')):
            logger.warning(f"{PLUGIN_NAME}: LLM_URL has no scheme; assuming https://. "
                           "Local providers usually need an explicit http:// prefix.")
            raw_url = f"https://{raw_url}"
        self.endpoint_url = raw_url
        
        server_secret = settings.get('server', {}).get('secret_key', '')
        if not server_secret or server_secret == 'ultrasecretkey':
            logger.warning(f"{PLUGIN_NAME}: SearXNG server.secret_key is unset or default ('ultrasecretkey'); tokens are insecure!")
        self.secret = hashlib.sha256(f"super_ai_overview_{server_secret}".encode()).hexdigest()
        

        if not self.api_key:
            logger.warning(f"{PLUGIN_NAME}: LLM_KEY is not set; the AI answer box will not activate.")
        logger.info(
            f"{PLUGIN_NAME}: provider={self.provider} model={self.model} endpoint={self.endpoint_url} "
            f"max_tokens={self.max_tokens}"
        )

    def _parse_aux_results(self, raw_results, raw_infoboxes, raw_answers):
        results = []
        limit = self.max_results_in_context
        for r in raw_results[:limit]:
            # MainResult (attribute access) and LegacyResult (dict access)
            if hasattr(r, 'title'):
                results.append({
                    'title': getattr(r, 'title', ''),
                    'content': getattr(r, 'content', ''),
                    'url': getattr(r, 'url', ''),
                    'publishedDate': getattr(r, 'publishedDate', '')
                })
            else:
                # Legacy dictionary-style access
                results.append({
                    'title': r.get('title', ''),
                    'content': r.get('content', ''),
                    'url': r.get('url', ''),
                    'publishedDate': r.get('publishedDate', '')
                })

        # SearXNG already merges infoboxes by ID, use first
        infoboxes = []
        for ib in raw_infoboxes[:1]:
            infoboxes.append({
                'name': ib.get('infobox', '') or ib.get('title', ''),
                'content': str(ib.get('content') or '')[:2000],
                'attributes': ib.get('attributes', [])
            })
            
        answers = []
        for a in list(raw_answers)[:2]:
            ans_text = ""
            if hasattr(a, 'answer') and isinstance(getattr(a, 'answer', None), str):
                ans_text = a.answer
            elif isinstance(a, dict) and a.get('answer'):
                ans_text = str(a['answer'])
            if ans_text and 'id="sxng-stream-box"' not in ans_text and not ans_text.strip().startswith('<'):
                answers.append(ans_text)
                   
        return results, infoboxes, answers



    def init(self, app):
        if not self.provider:
            return

        @app.route('/super-ai-overview/auxiliary-search', methods=['POST'])
        def super_ai_overview_auxiliary_search():
            if not self.api_key:
                abort(403)
            
            data = request.json or {}
            token = data.get('tk', '')
            
            # Token access control
            try:
                ts, sig = token.rsplit('.', 1)
                expected = hmac.new(self.secret.encode('utf-8'), ts.encode('utf-8'), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or (time.time() - float(ts)) > TOKEN_EXPIRY_SEC:
                    abort(403)
            except (ValueError, KeyError, AttributeError):
                abort(403)
            query = data.get('query', '').strip()
            lang = data.get('lang', 'all')
            categories = data.get('categories', 'general')
            offset = data.get('offset', 0)
            if not query:
                return jsonify({'results': []})
            
            try:
                from searx.search import SearchWithPlugins
                from searx.search.models import SearchQuery
                from searx.query import RawTextQuery
                from searx.webadapter import get_engineref_from_category_list
                
                preferences = getattr(request, 'preferences', None)
                disabled_engines = preferences.engines.get_disabled() if preferences else []
                rtq = RawTextQuery(query, disabled_engines)
                if isinstance(categories, str):
                    category_list = [c.strip() for c in categories.split(',') if c.strip()]
                else:
                    category_list = categories or ['general']
                
                enginerefs = get_engineref_from_category_list(category_list, disabled_engines)
                sq = SearchQuery(
                    query=rtq.getQuery(),
                    engineref_list=enginerefs,
                    lang=lang,
                    pageno=1,
                )
                search_obj = SearchWithPlugins(sq, request, user_plugins=[])
                result_container = search_obj.search()
                
                raw_results = result_container.get_ordered_results()
                raw_infoboxes = getattr(result_container, 'infoboxes', [])
                raw_answers = getattr(result_container, 'answers', [])
                
                results, infoboxes, answers = self._parse_aux_results(raw_results, raw_infoboxes, raw_answers)
                
                context_str, new_urls = self._assemble_context(results, infoboxes, answers, offset)

                return jsonify({
                    'context': context_str,
                    'new_urls': new_urls,
                    'results': results, 
                    'infoboxes': infoboxes,
                    'answers': answers,
                    'query': query
                })

            except Exception as e:
                logger.error(f"{PLUGIN_NAME}: Aux search failed: {e}")
                return jsonify({'results': [], 'error': 'Search failed'}), 500

        @app.route('/super-ai-overview/stream', methods=['POST'])
        def handle_super_ai_overview_stream():
            data = request.json or {}
            
            token = data.get('tk', '')
            q = data.get('q', '')
            lang = data.get('lang', 'all')
            
            try:
                ts, sig = token.rsplit('.', 1)
                expected = hmac.new(self.secret.encode('utf-8'), ts.encode('utf-8'), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or (time.time() - float(ts)) > TOKEN_EXPIRY_SEC:
                    abort(403)
            except (ValueError, KeyError, AttributeError):
                abort(403)

            context_text = data.get('context', '')
            prev_answer = (data.get('prev_answer') or '')[-4000:]
            
            if not self.api_key:
                return Response("Missing API key or query", status=400)
            
            today = time.strftime("%Y-%m-%d")
            lang_instruction = f" Respond in {lang}." if lang not in ('all', 'auto') else ""

            # The date and the language are appended per request; they are the
            # only parts that vary, and the prompt above is a constant so it can
            # be read in one place.
            SYSTEM = f"{SYSTEM_PROMPT} Today is {today}.{lang_instruction}"
            max_source_idx = 0
            if context_text:
                indices = re.findall(r'\[(\d+)\]', context_text)
                if indices:
                    max_source_idx = max(map(int, indices))

            CORE_RULES = [
                "Answer the question directly using the provided context.",
                "MUST CITE SOURCES by tailing a sentence with [n] or [n,n] etc. If citing general knowledge, use [*].",
                "Do not use filler words, transitions, or meta-commentary.",
                "Never explain your process. The user expects a direct response.",
                # Local patch (2026-09-29): the answer box renders a safe markdown
                # subset, so ask for it. Updated (2026-09-30) to match SYSTEM_PROMPT,
                # which asks for tables, quote blocks and links: the previous "No
                # headings, no tables, no links" clause was appended AFTER that persona
                # and silently cancelled it. Raw HTML stays banned -- the renderer only
                # ever builds elements it knows about, and links are limited to http(s).
                # Emphasise real newlines: a section break only exists if the model
                # actually emits them.
                "Format: markdown subset only - ## headings, **bold**, *italic*, `code`, > quote blocks, - bullet lists, 1. numbered lists, pipe tables (with a |---| separator row), [label](https://url) links. Use REAL newlines to separate sections; put each table row on its own line. No raw HTML tags, no images, no scripts.",
                # local patch (2026-09-29): the upstream "Target response length: ~N words"
                # clause is removed - length targets must not fight SYSTEM_PROMPT.
                "High density: Expert-briefing level.",
                "If sources and general knowledge are insufficient, respond with 'Insufficient information to answer.'"
            ]

            if q == "Continue":
                task = "CONTINUE: Pick up exactly where previous answer stopped. No repetition. Seamless flow."
            elif prev_answer:
                task = "FOLLOW-UP: Address the new question using prior context. Prioritize the new query."
            else:
                task = "ANSWER FIRST: Lead with the direct answer. No preamble, no context-setting."

            grounding = "GROUNDING: KNOWLEDGE GRAPH > SOURCES." if context_text else "GROUNDING: No sources available. Use general knowledge and cite as [*] which means based on general knowledge."
            history_rule = "HISTORY: Refer to prior exchange for context. Ideally, do not repeat any claims." if prev_answer else None

            instructions = [task] + CORE_RULES + [grounding]
            if history_rule:
                instructions.append(history_rule)

            numbered_instructions = "\n".join(f"{i+1}. {r}" for i, r in enumerate(instructions))
            system_message = f"""{SYSTEM}

<CORE_DIRECTIVES>
{numbered_instructions}
</CORE_DIRECTIVES>"""
            user_message = f"""<GROUNDING_SOURCES>
{context_text or 'None.'}
</GROUNDING_SOURCES>

<HISTORY>
{prev_answer or 'None.'}
</HISTORY>

<USER_QUERY>{q}</USER_QUERY>"""

            def stream_gemini():
                if '?' in self.endpoint_url:
                    url = f"{self.endpoint_url}&key={self.api_key}"
                else:
                    url = f"{self.endpoint_url}?key={self.api_key}"

                conn = None
                try:
                    conn, path = _get_streaming_connection(url)
                    payload = json.dumps({
                        "systemInstruction": {"parts": [{"text": system_message}]},
                        "contents": [{"parts": [{"text": user_message}]}],
                        "generationConfig": {"maxOutputTokens": min(self.max_tokens * 4, 8192), "temperature": self.temperature}
                    })
                    conn.request("POST", path, body=payload.encode('utf-8'), headers={"Content-Type": "application/json"})
                    res = conn.getresponse()
                     
                    if res.status != 200:
                        body = res.read(2048).decode('utf-8', errors='replace')[:500]
                        logger.error(f"{PLUGIN_NAME}: Gemini API {res.status}: {body}")
                        yield f"\n⚠️ API error {res.status}. Check server logs.\n"
                        return

                    decoder = json.JSONDecoder()
                    utf8_decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
                    buffer = ""
                    while True:
                        chunk = res.read(STREAM_CHUNK_SIZE)
                        if not chunk: 
                            buffer += utf8_decoder.decode(b'', final=True)
                            break
                        buffer += utf8_decoder.decode(chunk)
                        while buffer:
                            buffer = buffer.lstrip()
                            if buffer.startswith('['):
                                buffer = buffer[1:].lstrip()
                            elif buffer.startswith(','):
                                buffer = buffer[1:].lstrip()
                            elif buffer.startswith(']'):
                                buffer = buffer[1:].lstrip()
                                
                            if not buffer: break
                            try:
                                obj, idx = decoder.raw_decode(buffer)
                                items = obj if isinstance(obj, list) else [obj]
                                for item in items:
                                    if not isinstance(item, dict):
                                        continue
                                    
                                    if 'promptFeedback' in item and item['promptFeedback'].get('blockReason'):
                                        yield f"\n⚠️ Gemini blocked prompt. Reason: {item['promptFeedback']['blockReason']}\n"
                                        return
                                        
                                    candidates = item.get('candidates')
                                    if not isinstance(candidates, list) or len(candidates) == 0:
                                        continue
                                        
                                    first_candidate = candidates[0]
                                    if not isinstance(first_candidate, dict):
                                        continue
                                    
                                    if first_candidate.get('finishReason') == 'SAFETY':
                                        yield "\n⚠️ Gemini stopped generation due to safety filters.\n"
                                        return
                                        
                                    content = first_candidate.get('content')
                                    if not isinstance(content, dict):
                                        continue
                                        
                                    parts = content.get('parts')
                                    if not isinstance(parts, list) or len(parts) == 0:
                                        continue
                                        
                                    first_part = parts[0]
                                    if isinstance(first_part, dict):
                                        text = first_part.get('text')
                                        if text and isinstance(text, str):
                                            yield text
                                            
                                buffer = buffer[idx:]
                            except json.JSONDecodeError: 
                                break
                            except Exception as parse_err:
                                logger.debug(f"{PLUGIN_NAME}: Ignored malformed Gemini chunk. Error: {parse_err}")
                                break
                except Exception as e:
                    logger.error(f"{PLUGIN_NAME}: Gemini stream error: {e}")
                    yield f"\n⚠️ Connection Error: {e}\n"
                finally:
                    if conn: conn.close()

            def stream_openai_compatible():
                conn = None
                try:
                    conn, path = _get_streaming_connection(self.endpoint_url)
                    body = {
                        "model": self.model,
                        "messages": [
                            {"role": "system", "content": system_message},
                            {"role": "user", "content": user_message}
                        ],
                        "stream": True,
                        "max_tokens": self.max_tokens,
                        "temperature": self.temperature
                    }
                    body.update(self.extra_body)
                    payload = json.dumps(body)
                    headers = {
                        "Content-Type": "application/json",
                        "Accept": "text/event-stream",
                        "HTTP-Referer": "https://github.com/searxng/searxng",
                        "X-Title": "SearXNG"
                    }
                    if self.provider == 'azure':
                        headers['api-key'] = self.api_key
                    else:
                        headers['Authorization'] = f"Bearer {self.api_key}"
                    conn.request("POST", path, body=payload.encode('utf-8'), headers=headers)
                    res = conn.getresponse()

                    if res.status != 200:
                        body = res.read(2048).decode('utf-8', errors='replace')[:500]
                        logger.error(f"{PLUGIN_NAME}: {self.provider} API {res.status}: {body}")
                        yield f"\n⚠️ API error {res.status}. Check server logs.\n"
                        return

                    decoder = json.JSONDecoder()
                    in_reasoning_block = False
                    
                    while True:
                        line_bytes = res.readline()
                        if not line_bytes: break
                        
                        line = line_bytes.decode('utf-8', errors='replace').strip()
                        if not line: 
                            continue
                            
                        if line.startswith("data: "):
                            data_str = line[6:].strip()
                            if data_str == "[DONE]":
                                if in_reasoning_block:
                                    yield "\n" + REASONING_CLOSE_TOKEN + "\n\n"
                                return
                            try:
                                obj, _ = decoder.raw_decode(data_str)
                                if not isinstance(obj, dict):
                                    continue
                                
                                # Catch upstream errors
                                if "error" in obj:
                                    err_msg = obj["error"].get("message", str(obj["error"])) if isinstance(obj["error"], dict) else str(obj["error"])
                                    yield f"\n⚠️ API Error: {err_msg}\n"
                                    return
                                    
                                choices = obj.get("choices")
                                if not isinstance(choices, list) or len(choices) == 0:
                                    continue
                                    
                                choice = choices[0]
                                if not isinstance(choice, dict):
                                    continue
                                    
                                delta = choice.get("delta")
                                if not isinstance(delta, dict):
                                    continue
                                
                                reasoning = delta.get("reasoning_content")
                                content = delta.get("content")
                                
                                if reasoning and isinstance(reasoning, str):
                                    if not in_reasoning_block:
                                        yield REASONING_OPEN_TOKEN + "\n"
                                        in_reasoning_block = True
                                    yield reasoning
                                    
                                if content and isinstance(content, str):
                                    if in_reasoning_block:
                                        yield "\n" + REASONING_CLOSE_TOKEN + "\n\n"
                                        in_reasoning_block = False
                                    yield content
                            except json.JSONDecodeError:
                                pass
                            except Exception as parse_err:
                                logger.debug(f"{PLUGIN_NAME}: Ignored malformed OpenAI chunk. Error: {parse_err}")
                                pass
                    
                    if in_reasoning_block:
                        yield "\n" + REASONING_CLOSE_TOKEN + "\n\n"
                except Exception as e:
                    logger.error(f"{PLUGIN_NAME}: {self.provider} stream error: {e}")
                    yield f"\n⚠️ Connection Error: {e}\n"
                finally:
                    if conn: conn.close()

            generator = stream_gemini if self.is_gemini else stream_openai_compatible

            return Response(generator(), mimetype='text/event-stream', headers={
                'X-Accel-Buffering': 'no',
                'Cache-Control': 'no-cache, no-store',
                'Connection': 'keep-alive'
            })
        return True

    def _assemble_context(self, clean_results, infoboxes, answers, offset=0) -> tuple[str, list]:
        """Builds context string from normalized search data. Returns (context_str, urls)."""
        context_parts = []
        result_urls = []
        
        knowledge_graph_lines = []
        for ib in infoboxes:
            ib_name = ib.get('name', '') or ib.get('infobox', '') or ib.get('title', '')
            ib_content = str(ib.get('content', '')).replace('\n', ' ').strip()
            
            if ib_name:
                parts = [f"INFOBOX [{ib_name}]:"]
                if ib_content:
                    parts.append(ib_content)
                for attr in ib.get('attributes', []):
                    attr_label = attr.get('label', '')
                    attr_value = attr.get('value', '')
                    if attr_label and attr_value:
                        parts.append(f"  {attr_label}: {attr_value}")
                
                knowledge_graph_lines.append(" ".join(parts) if len(parts) == 2 else "\n".join(parts))

        for ans_text in answers:
            if ans_text and not str(ans_text).startswith('<'):
                knowledge_graph_lines.append(f"ANSWER: {str(ans_text)[:300]}")
        
        if knowledge_graph_lines:
            context_parts.append("KNOWLEDGE GRAPH:\n" + "\n".join(knowledge_graph_lines))
        
        source_lines = []
        for i, r in enumerate(clean_results[:self.max_results_in_context]):
            url = r.get('url', '')
            result_urls.append(url)
            domain = urlparse(url).netloc.replace('www.', '')
            date_str = f" ({r.get('publishedDate')})" if r.get('publishedDate') else ""
            title = r.get('title', '').replace('\n', ' ').strip()
            content = str(r.get('content', '')).replace('\n', ' ').strip()[:800]
            idx = i + 1 + offset
            source_lines.append(f"[{idx}] {domain}{date_str}: {title}: {content}")
        
        if source_lines:
            context_parts.append("SOURCES:\n" + "\n".join(source_lines))
        
        return "\n\n".join(context_parts), result_urls

    def post_search(self, request: "SXNG_Request", search: "SearchWithPlugins") -> EngineResults:
        results = EngineResults()
        try:
            if request and hasattr(request, 'headers') and request.headers.get('X-Super-AI-Overview-Auxiliary'):
                return results

            if request and request.form.get('format', 'html') != 'html':
                return results

            if self.question_mark_required and '?' not in search.search_query.query:
                return results

            current_tabs = set(search.search_query.categories)
            if not current_tabs: current_tabs = {'general'}

            if not self.active or not self.api_key or search.search_query.pageno > 1 or not self.allowed_tabs.intersection(current_tabs):
                return results

            raw_results = search.result_container.get_ordered_results()
            raw_infoboxes = getattr(search.result_container, 'infoboxes', [])
            raw_answers = getattr(search.result_container, 'answers', [])
            
            clean_results, infoboxes, answers = self._parse_aux_results(raw_results, raw_infoboxes, raw_answers)
            context_str, _ = self._assemble_context(clean_results, infoboxes, answers)

            ts = str(int(time.time()))
            q_clean = search.search_query.query.strip()
            lang = search.search_query.lang
            sig = hmac.new(self.secret.encode('utf-8'), ts.encode('utf-8'), hashlib.sha256).hexdigest()
            tk = f"{ts}.{sig}"
            
            # XSS blocking
            safe_json = lambda x: json.dumps(x).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
            
            b64_context = base64.b64encode(context_str.encode('utf-8')).decode('utf-8')
            total_context_count = self.max_results_in_context
            
            raw_urls = [r.get('url', '') for r in clean_results[:total_context_count]]
            
            js_q = safe_json(q_clean)
            js_lang = safe_json(lang)
            js_urls = safe_json(raw_urls)
            js_b64_context = safe_json(b64_context)
            js_tk = safe_json(tk)
            js_script_root = safe_json((request.script_root if request else '').rstrip('/'))

            # Interactive mode is unconditional now: the composer, copy button
            # and expand control are the product, and shipping them disabled left
            # a second, never-exercised copy of every answer surface. The name
            # stays as a constant because the templates branch on it; those
            # branches are now dead by construction.
            is_interactive = True
            collapsed_class = "sxng-collapsed" if getattr(self, "collapsed", True) else ""
            hide_native = getattr(self, "hide_native_answers", True)
            
            hide_native_js = '''
    const hiddenAnswers = [];
    function hideNativeAnswers() {
        const container = box.closest('#answers') || box.parentElement;
        if (!container) return;
        Array.from(container.children).forEach(el => {
            if (el === box || el.contains(box)) return;
            hiddenAnswers.push([el, el.style.display]);
            el.style.display = 'none';
        });
    }
    function restoreNativeAnswers() {
        if (conversation.turns.some(t => t.role === 'assistant')) return;
        while (hiddenAnswers.length) {
            const [el, d] = hiddenAnswers.pop();
            el.style.display = d;
        }
    }
    hideNativeAnswers();
''' if hide_native else ''
            
            interactive_css = INTERACTIVE_CSS if is_interactive else ''
            interactive_html = INTERACTIVE_HTML if is_interactive else ''
            interactive_js_init = INTERACTIVE_JS if is_interactive else ''

            # Reveal through the helper, not by setting display directly: the row is
            # inside the clipping box, so showing it can itself create overflow that
            # the Show more pill has to be re-offered for.
            interactive_js_complete = "revealInteractiveRow();" if is_interactive else ''
            stream_fn_sig = 'async function startStream(overrideQ = null, prevAnswer = null, auxContext = null)'
            stream_q = 'overrideQ || q_init' if is_interactive else 'q_init'
            stream_body = f'''prev_answer: prevAnswer''' if is_interactive else ''
            
            js_code = FRONTEND_JS_TEMPLATE \
                .replace("__IS_INTERACTIVE__", 'true' if is_interactive else 'false') \
                .replace("__URL_STATE__", 'true' if self.url_state else 'false') \
                .replace("__TK__", js_tk) \
                .replace("__SCRIPT_ROOT__", js_script_root) \
                .replace("__CITATION_HELPER_JS__", CITATION_HELPER_JS) \
                .replace("__HIDE_NATIVE_JS__", hide_native_js) \
                .replace("__INTERACTIVE_JS_INIT__", interactive_js_init) \
                .replace("__STREAM_FN_SIG__", stream_fn_sig) \
                .replace("__STREAM_Q__", stream_q) \
                .replace("__STREAM_BODY__", ', ' + stream_body if stream_body else '') \
                .replace("__INTERACTIVE_JS_COMPLETE__", interactive_js_complete) \
                .replace("__JS_LANG__", js_lang) \
                .replace("__JS_URLS__", js_urls) \
                .replace("__B64_CONTEXT__", js_b64_context) \
                .replace("__JS_Q__", js_q)

            html_payload = f'''
                <article id="sxng-stream-box" class="answer" style="display:none;">
                    <style>
                        @keyframes sxng-fade-pulse {{
                            0%, 100% {{ opacity: 0.1; }}
                            50% {{ opacity: 1; }}
                        }}
                        @keyframes sxng-fade-in {{
                            from {{ opacity: 0; }}
                            to {{ opacity: 1; }}
                        }}
                        #sxng-stream-data {{
                            position: relative;
                            margin: 0;
                            min-height: 1.5em;
                            /* Was an inline style naming --color-result-description,
                               which the simple theme does not define. 1rem matches
                               Google's body-large role. */
                            font-size: 1rem;
                        }}
                        /* Markdown blocks. #sxng-stream-data must NOT set
                           white-space: pre-wrap -- block elements carry the
                           spacing, and pre-wrap would double every gap. */
                        .sxng-md-blk, .sxng-md-turn {{ display: block; }}
                        /* The gap between blocks comes from the wrapper, not from the
                           inner element. A streamed answer appends one .sxng-md-blk per
                           source line, and a margin on the inner <p>/<ul> collapses
                           through a border-free wrapper, so it never applies between two
                           streamed blocks -- one wrapper margin covers every block type
                           (<hr> and the table card set their inner margins to 0). */
                        .sxng-md-blk {{ margin: 0 0 0.3rem 0; }}
                        /* A section heading wants more air above it than a paragraph.
                           The value has to exceed the base block gap because margins of
                           adjacent siblings collapse to the larger one, and it is scoped
                           to non-first blocks so it cannot collapse through
                           #sxng-stream-data (no padding or border on top) and shove the
                           whole answer away from its title. :has() degrades to "no extra
                           air" on engines without it. */
                        .sxng-md-blk + .sxng-md-blk:has(> .sxng-md-h) {{ margin-top: 1.3rem; }}
                        .sxng-md-blk > :first-child {{ margin-top: 0; }}
                        .sxng-md-p {{ margin: 0 0 0.9rem 0; line-height: 1.62; }}
                        .sxng-md-turn .sxng-md-p {{ margin-bottom: 0.9rem; }}
                        .sxng-md-h {{
                            /* Was 1.02rem, barely above body text, so a section heading
                               read as another paragraph. Sized on a scale anchored to
                               the answer's own 1rem body: h1 keeps the biggest jump and
                               the deeper levels step down toward the body so nesting is
                               visible without shouting. */
                            font-weight: 700; color: var(--color-answer-font, inherit);
                            margin: 0.4rem 0 0.5rem 0; font-size: 1.55rem; line-height: 1.25;
                            letter-spacing: -0.015em;
                        }}
                        /* Each step clears the one below it and the 1rem body, so all four
                           levels stay distinguishable from each other and from a paragraph.
                           Do not compress these toward 1rem: h4 at 1.02rem read as body
                           text and the hierarchy was invisible. */
                        .sxng-md-h-2 {{ font-size: 1.35rem; line-height: 1.3; letter-spacing: -0.011em; }}
                        .sxng-md-h-3 {{ font-size: 1.18rem; line-height: 1.35; }}
                        .sxng-md-h-4 {{ font-size: 1.06rem; line-height: 1.4; }}
                        .sxng-md-list {{ margin: 0 0 0.9rem 0; padding-left: 1.35rem; list-style: disc; }}
                        /* list-style: disc above also matched <ol>, so a numbered list
                           rendered as bullets and lost its numbering. */
                        ol.sxng-md-list {{ list-style: decimal; }}
                        .sxng-md-list li {{ margin: 0.45rem 0; line-height: 1.6; }}
                        .sxng-md-hr {{ border: 0; border-top: 1px solid var(--sxng-hairline, #ddd); margin: 0; }}
                        /* Blockquote: the prompt asks for markdown quote blocks, so give
                           the element the Chrome-default look explicitly -- the theme
                           resets margins on most elements. */
                        .sxng-md-quote {{
                            margin: 0; padding: 0.7rem 0.95rem 0.7rem 1rem;
                            border-left: 3px solid var(--sxng-hairline, #ddd);
                            border-radius: 6px 0 0 6px;
                            background: var(--sxng-surface-soft);
                            color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.85);
                            font-size: 0.95em; line-height: 1.6;
                        }}
                        .sxng-md-quote p {{ margin: 0; }}
                        .sxng-md-quote p + p {{ margin-top: 0.5rem; }}
                        /* Backstop: should a quote ever reach the DOM as two elements
                           (only the streaming merge path separates them), stacking them
                           with no gap keeps the single multi-line look. */
                        .sxng-md-quote + .sxng-md-quote {{ margin-top: 0; }}
                        /* Model-authored hyperlink. Inherits the result-link colour so it
                           reads as a citation link, and keeps a visible focus ring. */
                        .sxng-md-a {{
                            color: var(--color-result-link-font, #000bbb);
                            text-decoration: underline;
                            overflow-wrap: anywhere;
                        }}
                        .sxng-md-a:hover {{ text-decoration: none; }}
                        .sxng-md-code {{
                            font-family: monospace; font-size: 0.88em; padding: 0.05em 0.3em;
                            border-radius: 3px; background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.1);
                        }}
                        /* Fenced code block: a card in the same family as the table card,
                           so the two read as sibling "artifact" surfaces. Reuses the
                           existing --sxng-* tokens (defined in :root, .theme-dark and
                           the prefers-color-scheme block) rather than inventing new ones,
                           so there is no fourth place to keep in sync.
                           Margins are 0 on purpose: the .sxng-md-blk wrapper owns block
                           spacing, and a margin here would collapse against it and win,
                           making this block's rhythm differ from a table's. */
                        .sxng-md-code-wrap {{
                            position: relative; margin: 0;
                            border: 1px solid var(--sxng-hairline, #ddd);
                            border-radius: 12px;
                            background: var(--sxng-surface-soft);
                            /* Scrolling moved onto the <pre>: the wrapper now holds a
                               header row that must stay put while the code scrolls
                               under it. overflow on the wrapper would either scroll
                               the header away with the body or clip the button. */
                            overflow: hidden;
                        }}
                        /* Header bar: visible language on the left, copy on the right.
                           A real element rather than ::before now, because it has to
                           hold a button; the label is a child so an absent language
                           simply renders no text. */
                        .sxng-md-code-head {{
                            display: flex; align-items: center; justify-content: space-between;
                            gap: 0.5rem;
                            padding: 0.32rem 0.45rem 0.32rem 0.95rem;
                            border-bottom: 1px solid var(--sxng-hairline, #ddd);
                        }}
                        /* Generated so the label never reaches the copy-all text walk.
                           content:'' on an unlabeled fence still creates the box, which
                           keeps the button pinned right by space-between; 'none' would
                           drop the item entirely and let the button drift left. */
                        .sxng-md-code-head::before {{
                            content: attr(data-lang);
                            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                            font-size: 0.72em;
                            letter-spacing: 0.07em; text-transform: lowercase;
                            color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55);
                            overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
                            min-width: 0;
                        }}
                        .sxng-md-code-head:not([data-lang]) {{
                            justify-content: flex-end;
                        }}
                        /* Deliberately NOT .sxng-btn: that class is sized 32x32 with a
                           translateY hover, tuned for the footer row. In a ~1.9rem header
                           it would overflow, and reusing it would couple the code card
                           to the footer's visual tuning. */
                        .sxng-md-code-head .sxng-code-copy {{
                            flex: 0 0 auto;
                            display: inline-flex; align-items: center; justify-content: center;
                            width: 1.55rem; height: 1.55rem; padding: 0;
                            border: 1px solid transparent; border-radius: 6px;
                            background: transparent;
                            color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.55);
                            cursor: pointer;
                            transition: background-color .15s ease, color .15s ease, border-color .15s ease;
                        }}
                        .sxng-md-code-head .sxng-code-copy svg {{ width: 14px; height: 14px; fill: currentColor; }}
                        .sxng-md-code-head .sxng-code-copy:hover {{
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.10);
                            border-color: var(--sxng-hairline, #ddd);
                            color: var(--color-result-link-font, #000bbb);
                        }}
                        .sxng-md-code-head .sxng-code-copy:focus-visible {{
                            outline: 2px solid var(--color-result-link-font, #000bbb);
                            outline-offset: 1px;
                        }}
                        .sxng-md-code-head .sxng-code-copy.sxng-code-copy-done {{
                            color: #a3be8c;
                        }}
                        .sxng-md-pre {{
                            margin: 0; padding: 0.7rem 0.95rem;
                            overflow-x: auto;
                            /* pre must not wrap or the indentation the model wrote is
                               lost; horizontal scrolling is handled here. */
                            scrollbar-width: thin;
                            scrollbar-color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.32) transparent;
                        }}
                        /* Styled scrollbar. The platform default bar is tall, fixed in
                           the OS palette and visually loud against the card, and on
                           Windows it takes enough height to make a short snippet read
                           as clipped. Colours come from --color-base-font-rgb, which is
                           already theme-specific, so this needs no new --sxng-* token
                           and no fourth theme block to keep in sync. */
                        .sxng-md-pre::-webkit-scrollbar {{ height: 8px; width: 8px; }}
                        .sxng-md-pre::-webkit-scrollbar-track {{ background: transparent; }}
                        .sxng-md-pre::-webkit-scrollbar-thumb {{
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.32);
                            border-radius: 8px;
                        }}
                        .sxng-md-pre::-webkit-scrollbar-thumb:hover {{
                            background: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.5);
                        }}
                        .sxng-md-pre::-webkit-scrollbar-corner {{ background: transparent; }}
                        .sxng-md-codeblock {{
                            display: block;
                            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                            font-size: 0.86em; line-height: 1.55;
                            white-space: pre;
                            color: var(--color-answer-font, inherit);
                            background: none; padding: 0;
                        }}
                        /* Card-style table. The row borders are half-width and drawn on
                           the cells instead of a 1px frame around every cell: the wrap
                           clips its rounded corners, so cell side borders would be cut
                           off at the card edge. Doubled interior borders coincide because
                           the rows share the same half-width colour. */
                        .sxng-md-table-wrap {{
                            border: 1px solid var(--sxng-hairline, #ddd);
                            border-radius: 12px;
                            background: var(--color-answer-background, #fff);
                            overflow-x: auto; margin: 0;
                            -webkit-overflow-scrolling: touch;
                        }}
                        .sxng-md-table {{
                            border-collapse: separate; border-spacing: 0; margin: 0;
                            font-size: 0.92em; width: 100%;
                        }}
                        .sxng-md-table th, .sxng-md-table td {{
                            padding: 0.7rem 1rem; text-align: left; vertical-align: top;
                            line-height: 1.5; border: 0; border-bottom: 1px solid var(--sxng-hairline, #ddd);
                        }}
                        .sxng-md-table th {{
                            font-weight: 600; background: var(--sxng-surface-soft);
                            font-size: 0.86em; letter-spacing: 0.03em;
                        }}
                        .sxng-md-table tr:last-child > th,
                        .sxng-md-table tr:last-child > td {{ border-bottom: 0; }}
                        .sxng-md-table tbody tr:hover > td {{ background: var(--sxng-surface-hover); }}
                        /* Column alignment comes from the delimiter row (:---, ---:, :-*:).
                           Two classes of specificity so no theme rule can shadow it. */
                        .sxng-md-table .sxng-md-al-center {{ text-align: center; }}
                        .sxng-md-table .sxng-md-al-right {{ text-align: right; }}
                        .sxng-md-table .sxng-md-al-left {{ text-align: left; }}
                        .sxng-cursor {{
                            display: inline-block;
                            width: 0.6em;
                            height: 1.2em;
                            background: var(--color-result-link-visited-font, var(--color-result-link-font, #b48ead));
                            vertical-align: text-bottom;
                            animation: sxng-fade-pulse 1s ease-in-out infinite;
                            margin-right: 0.2rem;
                            border-radius: 2px;
                        }}
                        .sxng-chunk {{
                            opacity: 1;
                        }}
                        @media screen and (min-width: 50em) and (max-width: 79.75em) {{
                            .center-alignment-yes #main_results #answers.sxng-super-ai-overview-container {{
                                margin-inline-start: 3rem;
                            }}
                        }}
                        @media (min-width: 769px) {{
                            .sxng-chunk {{
                                animation: sxng-fade-in 0.3s ease-out;
                            }}
                        }}
                        /* Google's AI Overview sits flush on the page rather than
                           inside a card, so strip the chrome the theme puts on the
                           container. The sxng-super-ai-overview-container class is added
                           by our own script only when this box exists, so answer
                           cards from other plugins keep their background. */
                        /* Palette for the composer and title. Light values come from
                           the theme so light mode stays legible; the dark block below
                           overrides them with Google's AI Mode values. Declared at
                           :root rather than on the box: a value set on an element
                           beats an inherited one, so scoping the light values to the
                           box would also win over the dark :root block. */
                        :root {{
                            --sxng-title-color: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.72);
                            --sxng-title-icon: var(--sxng-title-color);
                            --sxng-field-bg: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.055);
                            --sxng-field-bg-hover: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.085);
                            --sxng-field-border: var(--color-result-border, #ddd);
                            --sxng-field-border-focus: var(--color-result-link-font, #000bbb);
                            --sxng-field-text: var(--color-base-font, #333);
                            --sxng-field-text-focus: var(--color-base-font, #333);
                            --sxng-field-muted: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.6);
                            --sxng-send-bg: var(--color-btn-background, #3050ff);
                            --sxng-send-bg-hover: var(--sxng-send-bg);
                            --sxng-send-fg: var(--color-btn-font, #fff);
                            /* Not named after one component: the soft surface tints the
                               table header and the blockquote, the hairline frames both. */
                            --sxng-surface-soft: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.06);
                            --sxng-surface-hover: rgba(var(--color-base-font-rgb, 68, 68, 68), 0.045);
                            --sxng-hairline: var(--color-result-border, #ddd);
                            /* Show-more pill frame: a light blue rather than the grey
                               hairline, so the control reads as interactive rather than
                               as part of a table rule. Explicit per-theme hexes rather
                               than color-mix() so engines without it fall back to a
                               solid colour instead of dropping the border. */
                            --sxng-show-more-border: #b9cbff;
                            --sxng-show-more-border-hover: #8fabff;
                            /* User chat bubble. The border stays transparent so the
                               bubble is defined by its fill; a theme can outline it. */
                            --sxng-user-bg: rgba(48, 80, 255, 0.08);
                            --sxng-user-fg: var(--color-base-font, #333);
                        }}
                        /* Theme scope. The html element carries theme-dark/-black and
                           is outside @media, so these also win over the
                           prefers-color-scheme block the theme ships for theme-auto. */
                        :root.theme-dark, :root.theme-black {{
                            --sxng-title-color: #e8e8e8;
                            --sxng-title-icon: #7aacff;
                            --sxng-field-bg: #393b42;
                            --sxng-field-bg-hover: #3f414a;
                            --sxng-field-border: #464948;
                            --sxng-field-border-focus: #464948;
                            --sxng-field-text: #9ea0aa;
                            --sxng-field-text-focus: #e5e7ef;
                            --sxng-send-bg: #336ef3;
                            --sxng-send-bg-hover: #4477f2;
                            --sxng-send-fg: #e6e8f0;
                            --sxng-surface-soft: #2e3138;
                            --sxng-surface-hover: rgba(255, 255, 255, 0.05);
                            --sxng-hairline: #3d4048;
                            /* Show-more pill frame: a light blue rather than the grey
                               hairline, so the control reads as interactive rather than
                               as part of a table rule. Explicit per-theme hexes rather
                               than color-mix() so engines without it fall back to a
                               solid colour instead of dropping the border. */
                            --sxng-show-more-border: #4a6b9c;
                            --sxng-show-more-border-hover: #6f9ad8;
                            /* User chat bubble. The border stays transparent so the
                               bubble is defined by its fill; a theme can outline it. */
                            --sxng-user-bg: #2f3a52;
                            --sxng-user-fg: #dfe4f2;
                        }}
                        @media (prefers-color-scheme: dark) {{
                            :root.theme-auto {{
                                --sxng-title-color: #e8e8e8;
                                --sxng-title-icon: #7aacff;
                                --sxng-field-bg: #393b42;
                                --sxng-field-bg-hover: #3f414a;
                                --sxng-field-border: #464948;
                                --sxng-field-border-focus: #464948;
                                --sxng-field-text: #9ea0aa;
                                --sxng-field-text-focus: #e5e7ef;
                                --sxng-send-bg: #336ef3;
                                --sxng-send-bg-hover: #4477f2;
                                --sxng-send-fg: #e6e8f0;
                                --sxng-surface-soft: #2e3138;
                                --sxng-surface-hover: rgba(255, 255, 255, 0.05);
                                --sxng-hairline: #3d4048;
                                /* Show-more pill frame: a light blue rather than the grey
                                   hairline, so the control reads as interactive rather than
                                   as part of a table rule. Explicit per-theme hexes rather
                                   than color-mix() so engines without it fall back to a
                                   solid colour instead of dropping the border. */
                                --sxng-show-more-border: #4a6b9c;
                                --sxng-show-more-border-hover: #6f9ad8;
                                /* User chat bubble. The border stays transparent so the
                                   bubble is defined by its fill; a theme can outline it. */
                                --sxng-user-bg: #2f3a52;
                                --sxng-user-fg: #dfe4f2;
                            }}
                        }}
                        #answers.sxng-super-ai-overview-container {{
                            background: transparent;
                            border-radius: 0;
                            /* Matches .result exactly ("border-left:.2rem solid #0000;
                               padding:1rem"), so the answer body and composer start at
                               the same x-position as an organic result title. */
                            padding: 1rem 1rem 1rem 1.2rem;
                        }}
                        /* Flush text needs a divider or it bleeds into the organic
                           results underneath; Google separates them the same way.
                           Put it on the box, not the container, so no stray rule
                           is drawn while the answer is still hidden. */
                        #sxng-stream-box {{
                            margin: 0;
                            padding-bottom: 0.9rem;
                            border-bottom: 1px solid var(--color-result-border, #ddd);
                        }}
                        .sxng-title {{
                            display: flex;
                            align-items: center;
                            gap: 0.45rem;
                            margin: 0 0 0.6rem;
                            color: var(--sxng-title-color);
                            font-size: 0.95rem;
                            font-weight: 500;
                            letter-spacing: 0.01em;
                        }}
                        .sxng-title svg {{
                            width: 1.05rem;
                            height: 1.05rem;
                            flex: 0 0 auto;
                            /* Not currentColor: the star has its own tone and must
                               not track the label colour. */
                            fill: var(--sxng-title-icon);
                        }}
                        #sxng-answer-wrap {{ position: relative; }}
                        #sxng-answer-wrap.sxng-collapsed {{ max-height: 17.5rem; overflow: hidden; }}
                        .sxng-show-more-wrap {{
                            display: none; position: absolute; bottom: 0; left: 0; right: 0; height: 9rem;
                            /* The pill is full width, so the fade has to end exactly where
                               the pill starts: a transparent -> background gradient over
                               the whole band would leave a visible seam along the top of
                               the pill's own solid background. 43px = the pill's border box
                               (11+11 padding, 1.2 line-height on 0.9rem text, 2px border).
                               The band is deliberately tall: the fade is the only cue that
                               the answer continues, so it must read as a gradient and not a
                               hard cut. 144px band - 43px pill = ~101px of fade (was
                               ~29px at 4.5rem). The 12% transparent stop keeps the top of
                               the band fully clear so text does not start dimming too early. */
                            background: linear-gradient(to bottom,
                                        transparent 0%,
                                        transparent 12%,
                                        var(--color-base-background, #fff) calc(100% - 43px),
                                        var(--color-base-background, #fff) 100%);
                            align-items: flex-end; justify-content: flex-end; padding-bottom: 0;
                            /* The band floats over ~100px of answer text. Without this it
                               would swallow clicks and hover on that text (citations). */
                            pointer-events: none;
                        }}
                        .sxng-show-more-btn {{ pointer-events: auto; }}
                        #sxng-answer-wrap.sxng-collapsed.sxng-is-overflowing .sxng-show-more-wrap {{ display: flex; }}
                        .sxng-show-more-btn {{
                            /* Page font colour rather than the theme's link blue: at full
                               width this reads as a text row, not a small action chip. */
                            display: flex; align-items: center; justify-content: center; gap: 0.4rem;
                            width: 100%; box-sizing: border-box;
                            background: var(--color-base-background, #fff);
                            border: 1px solid var(--sxng-show-more-border, var(--sxng-hairline, #ddd));
                            /* Fully rounded ends, not a rounded rectangle: the pill is
                               full width, so a fixed 12px radius read as a rectangle
                               with soft corners. Any radius >= half the box height
                               renders as a true capsule, hence the huge value rather
                               than 50%. */
                            border-radius: 9999px; padding: 11px 15px; cursor: pointer;
                            color: var(--color-base-font, #444); font-size: 0.9rem; font-weight: 500;
                            font-family: inherit; line-height: 1.2; z-index: 10;
                        }}
                        .sxng-show-more-btn svg {{
                            width: 1.05em; height: 1.05em; flex: 0 0 auto;
                            /* Explicit token, not currentColor, so an inherited colour can
                               never repaint the chevron. */
                            fill: none; stroke: var(--color-base-font, #444);
                            stroke-width: 2; stroke-linecap: round; stroke-linejoin: round;
                        }}
                        .sxng-show-more-btn:hover, .sxng-show-more-btn:focus-visible {{
                            background: var(--sxng-surface-soft);
                            border-color: var(--sxng-show-more-border-hover, var(--color-base-font, #444));
                            outline: none;
                        }}
                        {interactive_css}
                    </style>
                    <div class="sxng-title" role="heading" aria-level="3">
                        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M12 2C12.9 7.5 14.5 9.1 22 12C14.5 14.9 12.9 16.5 12 22C11.1 16.5 9.5 14.9 2 12C9.5 9.1 11.1 7.5 12 2Z"/></svg>
                        <span>AI Overview</span>
                    </div>
                    <div id="sxng-answer-wrap" class="{collapsed_class}">
                        <p id="sxng-stream-data"><span class="sxng-cursor"></span></p>
                        {interactive_html}
                        <div class="sxng-show-more-wrap" onclick="document.getElementById('sxng-answer-wrap').classList.remove('sxng-collapsed'); this.style.display='none';">
                            <button class="sxng-show-more-btn"><span>Show more</span><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M5.5 9.25 12 15.75 18.5 9.25"/></svg></button>
                        </div>
                    </div>
                    <script>
                    {js_code}
                    </script>
                </article>
            '''
            search.result_container.answers.add(results.types.Answer(answer=Markup(html_payload)))
        except Exception as e:
            logger.error(f"{PLUGIN_NAME}: {e}")
        return results
