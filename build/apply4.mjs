/* Pass 4: replace the inline layer with the flanking-aware tokenizer, and strip
   closing hashes from ATX headings.

   The splice is anchor-asserted rather than line-numbered. The lesson from pass 1
   was that an index computed before a removal lands code in the wrong scope --
   valid syntax, silently dead -- so every cut here verifies what it removed. */
import fs from 'fs';
let S = fs.readFileSync('live.py', 'utf8');

function fail(label, msg) { console.log('FAIL [' + label + '] ' + msg); process.exit(1); }
function sub(a, b, l, e = 1) {
  const c = S.split(a).length - 1;
  if (c !== e) fail(l, 'occurrences=' + c + ' expected=' + e);
  S = S.split(a).join(b);
  console.log('ok [' + l + ']');
}

/* Find the byte range of a balanced-brace function starting at `from`, returning
   the index just past its closing brace line. Used instead of guessing where the
   old renderInline ends. */
function functionEnd(src, from) {
  let depth = 0, i = from, seenOpen = false;
  for (; i < src.length; i++) {
    const ch = src[i];
    if (ch === '{') { depth++; seenOpen = true; }
    else if (ch === '}') {
      depth--;
      if (seenOpen && depth === 0) return src.indexOf('\n', i);
    }
  }
  return -1;
}

// ---- 1. remove the old single-alternation regex pair ----------------------
const oldRx = S.match(/^ {24}const INLINE_RX = \/.*/m);
if (!oldRx) fail('old-INLINE_RX', 'not found');
S = S.replace(oldRx[0] + '\n', '');
const oldSafe = S.match(/^ {24}const SAFE_HREF = \/.*\n/m);
if (!oldSafe) fail('old-SAFE_HREF', 'not found');
S = S.replace(oldSafe[0], '');
if (S.includes('const INLINE_RX')) fail('old-INLINE_RX', 'still present');
console.log('ok [removed old INLINE_RX + SAFE_HREF]');

// ---- 2. remove the old renderInline --------------------------------------
const riHead = '                        function renderInline(text, urlList) {';
const riAt = S.indexOf(riHead);
if (riAt < 0) fail('old-renderInline', 'header not found');
const riEnd = functionEnd(S, riAt);
if (riEnd < 0) fail('old-renderInline', 'unbalanced');
const removed = S.slice(riAt, riEnd);
// Verify we cut the thing we think we cut, so a drifted anchor cannot delete
// some other function and leave the renderer intact-looking.
if (!removed.includes('INLINE_RX.exec(text)')) fail('old-renderInline', 'body does not match: not the old renderer');
if (!removed.includes("sxng-chunk")) fail('old-renderInline', 'unexpected body');
if (!removed.includes('makeCitationNodes')) fail('old-renderInline', 'missing citation handling');
S = S.slice(0, riAt) + S.slice(riEnd + 1);
console.log('ok [removed old renderInline: ' + removed.length + ' bytes]');

// ---- 3. insert the v2 layer in its place --------------------------------
const v2 = fs.readFileSync('inline_v2.js', 'utf8').replace(/\n$/, '');
S = S.slice(0, riAt) + v2 + '\n' + S.slice(riAt);
if (!S.includes('tokenizeInline') || !S.includes('pairEmphasis')) fail('insert-v2', 'not spliced');
console.log('ok [inserted inline v2: ' + v2.length + ' bytes]');

// ---- 4. ATX headings: strip closing hashes, as both reference parsers do
// The old branch kept "## Closed ##" as "Closed ##". CommonMark and GFM both
// drop a closing run when it is followed by end-of-line or whitespace.
sub(`                                if (kind === 'heading') {
                                    const head = line.match(/^(#{1,4})\\s+(.*)$/);`,
`                                if (kind === 'heading') {
                                    const head = line.match(/^(#{1,4})\\s+(.*)$/);
                                    /* Strip an optional closing run of hashes
                                       ("## Closed ##" -> "Closed"), matching both
                                       reference parsers. A trailing "#" with no
                                       space before it ("## C#") is NOT a closer and
                                       must survive, hence the whitespace/end guard.
                                       Done here rather than in the regex so the
                                       level capture above stays untouched. */
                                    head[2] = head[2].replace(/\\s+#+\\s*$/, '').trimEnd();`, 'atx-closing');

fs.writeFileSync('live.py', S);
console.log('\nbytes -> ' + S.length);
