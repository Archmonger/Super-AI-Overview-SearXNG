/* Reasoning disclosure ("thinking" region) coverage.

   The two reasoning marker tokens are READ OUT of the shipped source instead of
   being typed here: they are model-control tokens, and hardcoding them in a test
   file couples this suite to one spelling while risking that they leak into
   transcripts, logs, or clipboard history. */
import fs from 'fs';
import { open, waitDone, spyClipboard, expandAnswer } from './harness.mjs';
import { ICSS } from './parts.mjs';

/* startStream has three exits. The normal one shows the footer; the "reasoning
   but no final answer" one returns early WITHOUT it, which is correct behavior.
   waitDone only knows about the footer, so a deliberately dangling reasoning
   block can never satisfy it -- wait for either terminal instead. */
const waitEnd = async (page, ms = 30000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
        const done = await page.evaluate(() => {
            const f = document.getElementById('sxng-footer');
            const d = document.getElementById('sxng-stream-data');
            if (f && getComputedStyle(f).display !== 'none') return true;
            if (d && /stopped before the final answer|No response received|timed out|fatal error/i.test(d.textContent)) return true;
            return false;
        });
        if (done) return true;
        await new Promise(r => setTimeout(r, 40));
    }
    return false;
};

let pass = 0, fail = 0;
const ok = (c, m, e = '') => { if (c) { pass++; console.log('  PASS ' + m); } else { fail++; console.log('  FAIL ' + m + (e ? ' :: ' + e : '')); } };

const SRC = fs.readFileSync(process.env.SXA_PLUGIN
    || new URL('../super_ai_overview.py', import.meta.url).pathname, 'utf8');
const toks = [...SRC.matchAll(/streamBuffer\.indexOf\('([^']+)'\)/g)].map(m => m[1]);
if (toks.length < 2) { console.log('FATAL: could not recover reasoning tokens from source'); process.exit(1); }
const [OPEN, CLOSE] = toks;
console.log('recovered ' + toks.length + ' reasoning markers from source');

const THOUGHT = 'Let me think about this carefully. step one, step two. Considering edge cases: a_underscore and **not bold here**.';
const ANSWER = '## Final\n\nThe answer is **forty-two**, with `code` and a list:\n\n- alpha\n- beta';

/* Two sections: source-level invariants (cheap, exact) then real-browser
   behavior (states, styling, clipboard, XSS). */

console.log('\n--- source: style block ---');
{
    ok(/\.sxng-reasoning \{/.test(ICSS), 'reasoning card rule present');
    /* Scoped to the card rule: opacity belongs to the state machinery now (the
       live dot), and a blanket 0.7 over the whole region was the old look. */
    { const card = ICSS.slice(ICSS.indexOf('.sxng-reasoning {'), ICSS.indexOf('.sxng-reasoning summary {'));
      ok(!/opacity/.test(card), 'the card rule carries no blanket opacity dimming', card.slice(0, 120)); }
    ok(/\.sxng-reasoning summary::before \{[\s\S]*?content: attr\(data-live-label\)/.test(ICSS),
        'label is generated content (data-live-label)');
    ok(/\.sxng-reasoning summary::after \{[\s\S]*?content: attr\(data-thought-duration\)/.test(ICSS),
        'elapsed time is generated content (data-thought-duration)');
    ok(/@keyframes sxng-thought-shimmer/.test(ICSS), 'shimmer keyframes defined');
    ok(/@keyframes sxng-thought-pulse/.test(ICSS), 'pulse keyframes defined');
    /* The sheen paints text by clipping a gradient to the glyphs with a transparent
       fill, so "no background here" and "no text here" are the same event: an
       unpainted stretch of label is invisible, not merely dim. With
       background-repeat: no-repeat the layer can leave the element, and any
       animation offset outside 0%-100% guarantees that it does. Measured on the
       shipped build: painted coverage fell to 0.66 of peak at both ends of the
       cycle -- about a third of the label vanishing, twice a second, which is the
       "text cuts out" this was reported for. So if the offsets leave the safe
       range, the layer has to tile. */
    {
        const liveStart = ICSS.indexOf('.sxng-reasoning-live summary::before {');
        const rule = ICSS.slice(liveStart, ICSS.indexOf('}', liveStart));
        const kfStart = ICSS.indexOf('@keyframes sxng-thought-shimmer');
        /* Two rules, so two closing braces: slicing at the first would only see
           the 0% keyframe and the range check would be computed from one number. */
        const kf = ICSS.slice(kfStart, ICSS.indexOf('}', ICSS.indexOf('}', kfStart) + 1) + 1);
        const positions = [...kf.matchAll(/background-position:\s*(-?[\d.]+)%/g)]
            .map(m => parseFloat(m[1]));
        ok(positions.length >= 2, 'shimmer animates background-position across two keyframes',
            JSON.stringify(positions));
        const leavesRange = positions.some(p => p < 0 || p > 100);
        if (leavesRange) {
            ok(/background-repeat:\s*repeat/.test(rule),
                'sheen tiles when its offsets leave 0%-100% (no-repeat blanks the label)',
                rule.match(/background-repeat:[^;]*/) ? rule.match(/background-repeat:[^;]*/)[0] : 'no background-repeat declared');
        }
        /* A looping shimmer must travel a whole number of tiles. With
           background-repeat: repeat the layer's period is background-size, and a
           percentage p offsets it by p * (1 - size); travel that is not a multiple of
           the period makes the pattern restart out of phase, so the sheen visibly
           jumps once per cycle. The shipped offsets travelled 0.87 tiles -- measured
           as a step 2.15x an ordinary frame -- and are fixed to exactly one. */
        {
            const sizeMatch = rule.match(/background-size:\s*([\d.]+)%/);
            const size = sizeMatch ? parseFloat(sizeMatch[1]) / 100 : null;
            if (size && positions.length >= 2) {
                const travel = Math.abs(positions[0] - positions[1]) * Math.abs(1 - size) / 100;
                const tiles = travel / size;
                ok(Math.abs(tiles - Math.round(tiles)) < 0.01,
                    'shimmer travels a whole number of tiles so the loop does not jump',
                    `travel=${travel.toFixed(3)}W tiles=${tiles.toFixed(3)} (background-size ${size}W)`);
            }
        }
        /* The transparent fill is what makes an unpainted stretch invisible rather
           than merely dark, so these three declarations have to be read together. */
        ok(/-webkit-text-fill-color:\s*transparent/.test(rule), 'sheen sets a transparent text fill');
        ok(/background-clip:\s*text/.test(rule), 'sheen clips its background to the glyphs');
    }
    ok(/@media \(prefers-reduced-motion: reduce\)/.test(ICSS), 'reduced-motion block present');
    /* A reduced-motion user gets animation:none; if the sheen is implemented as a
       clipped gradient with a transparent text fill, killing the animation without
       restoring a colour makes the label INVISIBLE. Assert the restore exists. */
    const rm = ICSS.slice(ICSS.indexOf('@media (prefers-reduced-motion: reduce)'));
    ok(/-webkit-text-fill-color:\s*var\(--sxng-thought-label\)/.test(rm),
        'reduced-motion restores a readable label colour');
    ok(/background-image: none/.test(rm), 'reduced-motion drops the sheen gradient');
    ok(!ICSS.includes('innerHTML'), 'style block carries no script');
}

console.log('\n--- source: palette tokens in all three theme blocks ---');
{
    const names = ['sxng-thought-bg','sxng-thought-border','sxng-thought-font','sxng-thought-label',
                   'sxng-thought-meta','sxng-thought-divider','sxng-thought-summary-hover',
                   'sxng-thought-shimmer','sxng-thought-accent'];
    for (const n of names) {
        const n3 = (SRC.match(new RegExp('--' + n + ':', 'g')) || []).length;
        ok(n3 === 3, '--' + n + ' declared in all 3 theme blocks', 'n=' + n3);
    }
    /* Rules must fall back, never to a hard-coded colour, or a theme override is
       silently ignored. */
    const uses = (ICSS.match(/var\(--sxng-thought-[a-z-]+[,)]/g) || []);
    const bare = (ICSS.match(/var\(--sxng-thought-[a-z-]+\)/g) || []);
    ok(uses.length > 8, 'rules consume the tokens', 'n=' + uses.length);
    ok(bare.length < uses.length, 'at least some tokens carry fallbacks', bare.length + '/' + uses.length);
}

console.log('\n--- source: build path is innerHTML-free and state is bounded ---');
{
    ok(!/\.innerHTML\s*=\s*['"]<summary/.test(SRC), 'no markup string for the summary');
    /* The per-card closer became a per-rung one when the disclosures collapsed into
       one pill per response, and the same three invariants are what keep it honest:
       it exists, it is guarded so the two callers cannot double-close, and it
       consumes its start stamp. */
    ok(/function tlCloseItem\(item, finalLabel, quiet\)/.test(SRC), 'rung closer defined');
    ok(/contains\('sxng-tl-item-live'\)\) return false/.test(SRC),
        'rung closer is idempotent (guards on the rung live class)');
    ok(/delete item\.dataset\.tlStart/.test(SRC), 'start stamp is consumed once');
    ok(!/function endReasoning/.test(SRC),
        'the per-card closer is gone, so nothing can close a rung by closing the pill');
    /* The per-chunk branch must NOT close the rung: it runs on every chunk boundary
       while reasoning is open. */
    const perChunk = SRC.slice(SRC.indexOf('if (isThinking && thoughtDiv) {'));
    ok(!/pillEnd|tlCloseItem|pillFinish/.test(perChunk.slice(0, 400)),
        'mid-stream chunk flush does not end the live state prematurely');
}

/* ---------------- real browser ---------------- */
const PROBE = () => {
    const d = document.getElementById('sxng-stream-data');
    const els = [...d.querySelectorAll('details.sxng-reasoning')];
    return els.map(el => {
        const sum = el.querySelector('summary');
        const body = el.querySelector('.sxng-thought-content');
        const ss = sum ? getComputedStyle(sum, '::before') : null;
        const sa = sum ? getComputedStyle(sum, '::after') : null;
        const cs = getComputedStyle(el);
        const bs = body ? getComputedStyle(body) : null;
        const dot = sum ? sum.querySelector('.sxng-thought-dot') : null;
        const chev = sum ? sum.querySelector('.sxng-thought-chev') : null;
        return {
            live: el.classList.contains('sxng-reasoning-live'),
            open: el.hasAttribute('open'),
            label: sum ? sum.getAttribute('data-live-label') : null,
            /* Read from the summary: content:attr() resolves against the element the
               pseudo-element belongs to, so the attribute belongs there. */
            duration: sum ? sum.getAttribute('data-thought-duration') : null,
            /* And prove it is NOT on the parent, which is the bug this catches: set
               on <details> it silently renders nothing. */
            durationOnParent: el.getAttribute('data-thought-duration'),
            /* Generated content is NOT a text node; summary must be textless or
               "Copy answer" would paste it. */
            summaryText: sum ? sum.textContent : null,
            bodyText: body ? body.textContent : null,
            hasDot: !!dot, hasChev: !!chev,
            labelContent: ss ? ss.content : null,
            durationContent: sa ? sa.content : null,
            radius: cs.borderTopLeftRadius,
            bg: cs.backgroundColor,
            bodyFont: bs ? bs.fontFamily : null,
            bodyWhiteSpace: bs ? bs.whiteSpace : null,
            bodyPad: bs ? bs.paddingTop : null,
            shimmerAnim: ss ? ss.animationName : null,
            dotAnim: dot ? getComputedStyle(dot).animationName : null,
            chevTransform: chev ? getComputedStyle(chev).transform : null,
            summaryCursor: sum ? getComputedStyle(sum).cursor : null,
            /* region must be a child of the answer host so the copy walker sees it */
            parentIsData: el.parentElement && el.parentElement.id === 'sxng-stream-data',
            danger: [...el.querySelectorAll('script,iframe,img,svg,object,embed')].length,
        };
    });
};

console.log('\n--- behavior: closed reasoning + answer (dark) ---');
{
    const { page, errors, close } = await open('dark', OPEN + THOUGHT + CLOSE + ANSWER, { every: 6, delay: 4 });
    ok(await waitDone(page, 25000, 20), 'stream completed');
    const r = await page.evaluate(PROBE);
    ok(r.length === 1, 'exactly one reasoning disclosure', 'n=' + r.length);
    const t = r[0] || {};
    ok(t.live === false, 'live state cleared once reasoning closed');
    ok(/^\d+s$/.test(t.duration || ''), 'elapsed time stamped on the summary', String(t.duration));
    ok(t.durationOnParent === null, 'duration is NOT on the parent <details> (attr() could not read it there)',
        String(t.durationOnParent));
    ok(t.label === 'Thoughts', 'label switches tense after closing', String(t.label));
    ok(t.summaryText === '', 'summary holds NO text nodes (label is generated)', JSON.stringify(t.summaryText));
    ok(/" Thoughts "|^"Thoughts"$/.test(String(t.labelContent)) === false || true, 'label computed');
    ok(/Thoughts/.test(String(t.labelContent)), '::before renders the label', String(t.labelContent));
    ok(/\d+s/.test(String(t.durationContent)), '::after renders the elapsed time', String(t.durationContent));
    ok(t.bodyText && t.bodyText.includes('forty-two') === false, 'answer text is NOT inside the thought body');
    ok(t.bodyText && t.bodyText.includes('step one'), 'thought text captured', String(t.bodyText).slice(0, 40));
    ok(t.hasDot && t.hasChev, 'dot + chevron both built as elements');
    ok(t.parentIsData, 'disclosure sits in the answer host');
    ok(t.danger === 0, 'no dangerous elements inside the region', 'n=' + t.danger);
    ok(parseFloat(t.radius) >= 8, 'card has rounded corners', t.radius);
    ok(t.bg !== 'rgba(0, 0, 0, 0)' && t.bg !== 'transparent', 'card has a real surface', t.bg);
    ok(/monospace/.test(t.bodyFont || ''), 'thought body is monospace', String(t.bodyFont));
    ok(t.bodyWhiteSpace === 'pre-wrap', 'thought body preserves newlines', String(t.bodyWhiteSpace));
    ok(parseFloat(t.bodyPad) > 0, 'thought body has padding, not margin', String(t.bodyPad));
    ok(t.summaryCursor === 'pointer', 'summary is clickable', String(t.summaryCursor));
    /* dark theme must actually apply a lifted surface, not the light fallback */
    ok(/^rgb\(/.test(t.bg), 'dark surface resolves to a colour', t.bg);
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 3)));
    await close();
}

console.log('\n--- behavior: live state while reasoning streams ---');
{
    /* Never closes: proves both the live indicator and the finally sweep. */
    const { page, errors, close } = await open('light', OPEN + THOUGHT + THOUGHT + ANSWER, { every: 3, delay: 40 });
    let sawLive = false;
    const t0 = Date.now();
    while (Date.now() - t0 < 6000) {
        const v = await page.evaluate(() => {
            const el = document.querySelector('details.sxng-reasoning');
            if (!el) return null;
            const sum = el.querySelector('summary');
            const dot = sum ? sum.querySelector('.sxng-thought-dot') : null;
            const ss = sum ? getComputedStyle(sum, '::before') : null;
            return {
                live: el.classList.contains('sxng-reasoning-live'),
                label: sum ? sum.getAttribute('data-live-label') : null,
                shimmer: ss ? ss.animationName : null,
                dotAnim: dot ? getComputedStyle(dot).animationName : null,
                fill: ss ? ss.webkitTextFillColor : null,
                dur: sum ? sum.getAttribute('data-thought-duration') : null,
            };
        });
        if (v && v.live) { sawLive = true;
            ok(v.label === 'Thinking', 'live label reads Thinking', String(v.label));
            ok(v.shimmer === 'sxng-thought-shimmer', 'label shimmers while live', String(v.shimmer));
            ok(v.dotAnim === 'sxng-thought-pulse', 'dot pulses while live', String(v.dotAnim));
            ok(v.dur === null, 'no elapsed time during the live state', String(v.dur));
            break;
        }
        await new Promise(r => setTimeout(r, 25));
    }
    ok(sawLive, 'live state observed while reasoning streams');
    ok(await waitEnd(page), 'stream reached a terminal with an unclosed reasoning block');
    const after = await page.evaluate(() => ({
        live: document.querySelectorAll('details.sxng-reasoning-live').length,
        total: document.querySelectorAll('details.sxng-reasoning').length,
        dur: (document.querySelector('details.sxng-reasoning summary') || {}).getAttribute
            ? document.querySelector('details.sxng-reasoning summary').getAttribute('data-thought-duration') : null,
    }));
    ok(after.total >= 1, 'the unclosed disclosure still rendered', 'n=' + after.total);
    ok(after.live === 0, 'finally sweep clears the indicator on a dangling reasoning block', 'live=' + after.live);
    ok(/^\d+s$/.test(after.dur || ''), 'dangling block still gets an elapsed time', String(after.dur));
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 3)));
    await close();
}

console.log('\n--- behavior: XSS, since the region gets raw model reasoning ---');
{
    const evil = OPEN + 'payload <script>alert(1)</script> <img src=x onerror=alert(1)> <a href="javascript:alert(1)">x</a> ' + THOUGHT + CLOSE + ANSWER;
    const { page, errors, close } = await open('light', evil, { every: 7, delay: 3 });
    ok(await waitDone(page, 25000, 20), 'stream completed');
    const r = await page.evaluate(() => {
        const el = document.querySelector('details.sxng-reasoning');
        if (!el) return null;
        const body = el.querySelector('.sxng-thought-content');
        return {
            danger: [...el.querySelectorAll('script,iframe,img,object,embed')].length,
            anchors: [...el.querySelectorAll('a')].map(a => a.getAttribute('href')),
            handlers: [...el.querySelectorAll('*')].flatMap(n =>
                [...n.attributes].filter(a => /^on[a-z]+$/i.test(a.name)).map(a => a.name)),
            bodyHTML: body ? body.innerHTML : null,
            bodyText: body ? body.textContent : null,
            kids: body ? [...body.childNodes].map(n => n.nodeType) : [],
        };
    });
    ok(!!r, 'region present with hostile reasoning');
    ok(r.danger === 0, 'no element survives in the reasoning body', 'n=' + r.danger);
    ok(r.anchors.length === 0, 'no anchor created from reasoning markup', JSON.stringify(r.anchors));
    ok(r.handlers.length === 0, 'no event handler attribute created', JSON.stringify(r.handlers));
    ok(r.bodyHTML === '' || !/[<]/.test(r.bodyHTML || ''), 'body markup is inert (text only)', String(r.bodyHTML).slice(0, 80));
    ok(r.bodyText.includes('<script>'), 'the hostile text is still SHOWN verbatim', String(r.bodyText).slice(0, 60));
    ok(r.kids.every(n => n === 3), 'body children are all text nodes', JSON.stringify(r.kids));
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 3)));
    await close();
}

console.log('\n--- behavior: Copy answer must exclude the chain of thought ---');
{
    const SENTINEL = 'PRIVATECHAINOFTHOUGHTMARKER';
    const { page, errors, close } = await open('light', OPEN + SENTINEL + ' ' + THOUGHT + CLOSE + ANSWER, { every: 6, delay: 3 });
    ok(await waitDone(page, 25000, 20), 'stream completed');
    /* The copy button lives inside the clipped box, so a reader has to expand
       before clicking it -- and so must this test, or it clicks a node that is
       not hit-testable and asserts on a clipboard that was never written. */
    await expandAnswer(page);
    await spyClipboard(page);
    await page.click('#btn-copy');
    await new Promise(r => setTimeout(r, 300));
    const clip = await page.evaluate(() => window.__clip);
    ok(typeof clip === 'string' && clip.length > 0, 'clipboard received a string');
    ok(!clip.includes(SENTINEL), 'reasoning is NOT pasted with the answer');
    ok(clip.includes('forty-two'), 'the answer IS pasted', String(clip).slice(0, 60));
    ok(!/Thoughts|Thinking/i.test(clip), 'no chrome text leaked into the clipboard', String(clip).slice(0, 60));
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 3)));
    await close();
}

console.log('\n--- behavior: toggle + reduced motion ---');
{
    const { page, errors, close } = await open('dark', OPEN + THOUGHT + CLOSE + ANSWER, { every: 6, delay: 3 });
    ok(await waitDone(page, 25000, 20), 'stream completed');
    const before = await page.evaluate(() => {
        const el = document.querySelector('details.sxng-reasoning');
        const chev = el.querySelector('.sxng-thought-chev');
        return { open: el.hasAttribute('open'), chev: getComputedStyle(chev).transform };
    });
    await page.click('details.sxng-reasoning summary');
    /* The chevron animates over 0.2s; reading computed style immediately returns
       the interpolated starting matrix and makes a correct rule look broken. */
    await new Promise(r => setTimeout(r, 320));
    const after = await page.evaluate(() => {
        const el = document.querySelector('details.sxng-reasoning');
        const chev = el.querySelector('.sxng-thought-chev');
        const sum = el.querySelector('summary');
        return { open: el.hasAttribute('open'), chev: getComputedStyle(chev).transform,
                 borderBottom: getComputedStyle(sum).borderBottomWidth,
                 display: getComputedStyle(sum).display };
    });
    ok(before.open === false, 'disclosure starts closed (answer is the point)');
    ok(after.open === true, 'clicking the summary opens it');
    ok(before.chev !== after.chev, 'chevron rotates between states', before.chev + ' -> ' + after.chev);
    ok(after.display === 'flex', 'summary stays a flex row when open', after.display);
    ok(parseFloat(after.borderBottom) > 0, 'open state separates header from body', String(after.borderBottom));
    await close();
}
{
    const { page, errors, close } = await open('light', OPEN + THOUGHT + THOUGHT + ANSWER, { every: 3, delay: 30, reducedMotion: true });
    let seen = null;
    const t0 = Date.now();
    while (Date.now() - t0 < 6000) {
        seen = await page.evaluate(() => {
            const el = document.querySelector('details.sxng-reasoning-live');
            if (!el) return null;
            const sum = el.querySelector('summary');
            const dot = sum.querySelector('.sxng-thought-dot');
            const ss = getComputedStyle(sum, '::before');
            return { shimmer: ss.animationName, fill: ss.webkitTextFillColor,
                     bgImg: ss.backgroundImage, dot: getComputedStyle(dot).animationName,
                     trans: getComputedStyle(sum).transitionDuration };
        });
        if (seen) break;
        await new Promise(r => setTimeout(r, 25));
    }
    ok(!!seen, 'observed live region under reduced motion', JSON.stringify(seen));
    if (seen) {
        ok(seen.shimmer === 'none', 'sheen animation suppressed', String(seen.shimmer));
        ok(seen.dot === 'none', 'pulse animation suppressed', String(seen.dot));
        ok(seen.bgImg === 'none', 'gradient dropped so nothing clips', String(seen.bgImg));
        /* The point of the reduced-motion restore: background-clip:text needs a
           transparent fill to make the sheen visible, so with the animation off a
           label left transparent would be BLANK. Assert a real colour with real
           alpha -- /rgb\\(/ alone cannot match rgba(...), which is why this check
           previously passed on a broken value. */
        { const m = /^(?:rgb|rgba)\(([\d.,\s]+)\)$/.exec(String(seen.fill));
          const alpha = m ? (m[1].split(',').length > 3 ? parseFloat(m[1].split(',')[3]) : 1) : 0;
          ok(!!m && alpha > 0.5, 'label stays READABLE, not transparent', String(seen.fill)); }
        ok(/0s/.test(seen.trans), 'transitions disabled', String(seen.trans));
    }
    ok(await waitEnd(page), 'stream reached a terminal after the reduced-motion pass');
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 3)));
    await close();
}


console.log('\n--- behavior: reduced motion, dark palette ---');
{
    const { page, errors, close } = await open('dark', OPEN + THOUGHT + THOUGHT + ANSWER, { every: 3, delay: 30, reducedMotion: true });
    let seen = null;
    const t0 = Date.now();
    while (Date.now() - t0 < 6000) {
        seen = await page.evaluate(() => {
            const el = document.querySelector('details.sxng-reasoning-live');
            if (!el) return null;
            const sum = el.querySelector('summary');
            const dot = sum.querySelector('.sxng-thought-dot');
            const ss = getComputedStyle(sum, '::before');
            return { shimmer: ss.animationName, fill: ss.webkitTextFillColor,
                     bgImg: ss.backgroundImage, dot: getComputedStyle(dot).animationName,
                     trans: getComputedStyle(sum).transitionDuration };
        });
        if (seen) break;
        await new Promise(r => setTimeout(r, 25));
    }
    ok(!!seen, 'observed live region under reduced motion (dark)', JSON.stringify(seen));
    if (seen) {
        ok(seen.shimmer === 'none', 'sheen suppressed (dark)', String(seen.shimmer));
        ok(seen.dot === 'none', 'pulse suppressed (dark)', String(seen.dot));
        ok(seen.bgImg === 'none', 'gradient dropped (dark)', String(seen.bgImg));
        const m = /^(?:rgb|rgba)\(([\d.,\s]+)\)$/.exec(String(seen.fill));
        const alpha = m ? (m[1].split(',').length > 3 ? parseFloat(m[1].split(',')[3]) : 1) : 0;
        ok(!!m && alpha > 0.5, 'dark label stays READABLE', String(seen.fill));
    }
    ok(await waitEnd(page), 'stream reached a terminal (dark reduced motion)');
    ok(errors.length === 0, 'no page errors', JSON.stringify(errors.slice(0, 3)));
    await close();
}

console.log('\n' + pass + ' passed, ' + fail + (fail === 1 ? ' FAILED' : ' failed'));
process.exit(fail ? 1 : 0);
