/* Third pass: make the cached render structurally identical to the streamed
   render, and retire the class the deleted URL-restore path used to own. */
import fs from 'fs';
let S = fs.readFileSync('live.py', 'utf8');
function sub(a, b, l, e = 1) {
  const c = S.split(a).length - 1;
  if (c !== e) { console.log('FAIL [' + l + '] occurrences=' + c); process.exit(1); }
  S = S.split(a).join(b); console.log('ok [' + l + ']');
}
sub(`                            const holder = document.createElement('div');
                            holder.className = 'sxng-md-turn';
                            holder.appendChild(renderMarkdown(ans, urls));
                            data.appendChild(holder);`,
`                            // Wrap every block the same way the live stream does.
                            // Block spacing lives on .sxng-md-blk sibling rules, so
                            // matching that shape is what makes a reloaded answer
                            // lay out identically to a freshly streamed one -- a
                            // single wrapper around the whole answer leaves the
                            // headings short of their top air. Snapshot the child
                            // list first: appending moves a node out of the fragment.
                            const frag = renderMarkdown(ans, urls);
                            Array.from(frag.childNodes).forEach(node => {
                                if (node.classList && node.classList.contains('sxng-md-blk')) {
                                    data.appendChild(node);
                                    return;
                                }
                                const holder = document.createElement('div');
                                holder.className = 'sxng-md-blk';
                                holder.appendChild(node);
                                data.appendChild(holder);
                            });`, 'wrap-blk');
sub('                        .sxng-md-blk, .sxng-md-turn {{ display: block; }}',
    '                        .sxng-md-blk {{ display: block; }}', 'css-blk');
sub('                        .sxng-md-turn .sxng-md-p {{ margin-bottom: 0.9rem; }}\n', '', 'css-turn-p');
fs.writeFileSync('live.py', S);
if (S.includes('sxng-md-turn')) { console.log('FAIL: sxng-md-turn still present'); process.exit(1); }
console.log('apply3 complete; sxng-md-turn fully retired');
