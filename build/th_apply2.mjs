/* "Copy answer" must paste the answer, not the chain of thought.

   The reasoning region is a child of #sxng-stream-data, and btn-copy walks
   data.childNodes -- so a thinking block would land at the top of the clipboard.
   That also contradicts the plugin's own model of what the answer IS: the
   conversation history (collectedResponse) deliberately never receives thought
   text, so a copy that includes it is inconsistent with what gets fed back to
   the model on the next turn. Same treatment the code card header already gets. */
import fs from 'fs';
const T = 'live.py';
let S = fs.readFileSync(T, 'utf8');
const A = `                                if (n.classList && n.classList.contains('sxng-md-code-head')) return '';`;
const B = `                                if (n.classList && n.classList.contains('sxng-md-code-head')) return '';
                                /* Reasoning is a supplementary aside, not the answer:
                                   it is excluded from the conversation history for the
                                   same reason, so pasting it here would make "Copy
                                   answer" disagree with what the model itself was sent. */
                                if (n.classList && n.classList.contains('sxng-reasoning')) return '';`;
const c = S.split(A).length - 1;
if (c !== 1) { console.log('FAIL anchor matched ' + c + 'x'); process.exit(1); }
S = S.split(A).join(B);
fs.writeFileSync(T, S);
console.log('ok copy-walk excludes reasoning');
