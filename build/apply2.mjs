// Second pass: wire the cache into the plugin (init, read route, write wrapper).
// Kept separate from apply.mjs so each pass stays reviewable and every anchor is
// asserted unique.
import fs from 'fs';
let S = fs.readFileSync('live.py', 'utf8');
function sub(a, b, l, e = 1) {
  const c = S.split(a).length - 1;
  if (c !== e) { console.log('FAIL [' + l + '] occurrences=' + c + ' expected=' + e); process.exit(1); }
  S = S.split(a).join(b); console.log('ok [' + l + ']');
}

// ------------------------------------------------- 1. build the cache at config
// Anchored on the secret derivation rather than on the old
// `self.system_prompt = os.getenv('LLM_SYSTEM_PROMPT', ...)` line: that read was
// removed when the prompt moved into the source as SYSTEM_PROMPT, and this
// anchor is stable regardless of what the config parser above it looks like.
sub(`        self.secret = hashlib.sha256(f"super_ai_overview_{server_secret}".encode()).hexdigest()
        
`,
`        self.secret = hashlib.sha256(f"super_ai_overview_{server_secret}".encode()).hexdigest()
        
        # Server-side answer cache.  Enabled unless explicitly turned off: the
        # point of running a local model is to not generate the same answer
        # twice, so the default favours caching.
        cache_enabled = os.getenv('LLM_CACHE_ENABLED', 'true').lower().strip() in ('true', '1', 'yes', 'on')
        try:
            ttl_days = float(os.getenv('LLM_CACHE_TTL_DAYS', str(CACHE_TTL_DAYS_DEFAULT)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: bad LLM_CACHE_TTL_DAYS, using {CACHE_TTL_DAYS_DEFAULT}")
            ttl_days = CACHE_TTL_DAYS_DEFAULT
        try:
            max_rows = int(os.getenv('LLM_CACHE_MAX', str(CACHE_MAX_ROWS_DEFAULT)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: bad LLM_CACHE_MAX, using {CACHE_MAX_ROWS_DEFAULT}")
            max_rows = CACHE_MAX_ROWS_DEFAULT
        if ttl_days <= 0:
            ttl_days = CACHE_TTL_DAYS_DEFAULT
        # Resolve the store directory the way SearXNG resolves its own scratch
        # space: explicit override first, then the container's data path.  The
        # settings dict does not carry data_path in this build, so
        # __SEARXNG_DATA_PATH -- which the image sets to the writable volume --
        # is the value that actually lands somewhere persistent, with the
        # literal kept as a last resort for a bare-metal install.
        cache_dir = (os.getenv('LLM_CACHE_DIR', '').strip()
                    or settings.get('general', {}).get('data_path')
                    or os.getenv('__SEARXNG_DATA_PATH', '').strip()
                    or '/var/cache/searxng')
        cache_dir = os.path.join(cache_dir, 'super_ai_overview')
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except OSError as exc:
            logger.warning(f"{PLUGIN_NAME}: answer cache dir {cache_dir!r} unusable, caching disabled: {exc}")
            cache_enabled = False
        self.cache = AnswerCache(
            os.path.join(cache_dir, 'answers.sqlite3'),
            ttl_sec=ttl_days * 86400.0,
            max_rows=max_rows,
            enabled=cache_enabled,
        )
        if cache_enabled:
            logger.info(f"{PLUGIN_NAME}: answer cache on {self.cache.path} (ttl={ttl_days}d, max_rows={max_rows})")
        else:
            logger.info(f"{PLUGIN_NAME}: answer cache disabled")
`, 'cache-init');

// --------------------------------------- 2. finish-reason box in /super-ai-overview/stream
sub(`            context_text = data.get('context', '')
            prev_answer = (data.get('prev_answer') or '')[-4000:]
`,
`            context_text = data.get('context', '')
            prev_answer = (data.get('prev_answer') or '')[-4000:]
            # Written by whichever provider generator runs.  The cache needs it
            # because "the stream ended" is not the same as "the answer is
            # whole": a response cut off at the token limit ends just as
            # quietly as one that finished, and storing the cut version would
            # replay it for days.  A dict is mutated rather than rebound so the
            # generators keep their closure on it.
            stream_status = {'finish_reason': None}
`, 'status-box');

// ------------------------------------- 3. capture Gemini's finishReason
sub(`                                    if first_candidate.get('finishReason') == 'SAFETY':`,
`                                    gfr = first_candidate.get('finishReason')
                                    if isinstance(gfr, str) and gfr:
                                        stream_status['finish_reason'] = gfr

                                    if first_candidate.get('finishReason') == 'SAFETY':`, 'gemini-finish');

// ------------------------------------- 4. capture the OpenAI finish_reason
sub(`                                choice = choices[0]
                                if not isinstance(choice, dict):
                                    continue
                                    
                                delta = choice.get("delta")`,
`                                choice = choices[0]
                                if not isinstance(choice, dict):
                                    continue

                                fr = choice.get("finish_reason")
                                if isinstance(fr, str) and fr:
                                    stream_status["finish_reason"] = fr

                                delta = choice.get("delta")`, 'openai-finish');

// ---------------------------------- 5. store the answer after a clean stream
sub(`            generator = stream_gemini if self.is_gemini else stream_openai_compatible
`,
`            generator = stream_gemini if self.is_gemini else stream_openai_compatible

            # Persist the answer so a later search of the same question is a
            # lookup rather than a generation.  Only the initial answer
            # qualifies: a follow-up's text only means something next to the
            # turn that prompted it, and "Continue" continues something we do
            # not store, so caching either would answer a different question
            # than the one saved.  Regenerate needs no special case -- it *is*
            # an initial response, so INSERT OR REPLACE overwrites the row it
            # just read, which is exactly the required behaviour.  (A thinking
            # request stores nothing at all, so for it there is no row to read or
            # overwrite; the same call simply declines.  See AnswerCache.put.)
            cache_worthy = (not prev_answer) and bool(q.strip()) and q.strip() != 'Continue'
            cached_query = q
            cached_lang = lang

            def cache_answer(text, finish_reason=None):
                \"\"\"Store one answer, reporting but never propagating failure.

                Only reached after the generator returns normally, so a client
                that navigates away mid-stream aborts it and stores nothing --
                which is what keeps half answers out of the shared store.
                \"\"\"
                if not cache_worthy:
                    return
                try:
                    self.cache.put(cached_query, cached_lang, text, finish_reason)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"{PLUGIN_NAME}: answer cache write failed: {exc}")

            def caching(inner):
                \"\"\"Wrap a stream so it is saved only if it completed intact.

                Text is collected before being yielded: the provider
                generators yield a warning notice on failure instead of
                raising, so a truncated or errored run must leave nothing
                behind rather than pin an error to the query for the TTL.

                Takes and returns a zero-argument callable because the ollama
                unload wrapper below composes the same way -- it calls
                gen_fn() with no arguments, and handing it a one-argument
                function would fail only when that provider is configured.
                \"\"\"
                def streamed():
                    collected = []
                    for piece in inner():
                        collected.append(piece)
                        yield piece
                    cache_answer(''.join(collected), stream_status.get('finish_reason'))
                return streamed

            if cache_worthy:
                generator = caching(generator)
`, 'cache-write');

// ------------------------------------------- 6. the read endpoint
sub(`    def init(self, app):
        if not self.provider:
            return
`,
`    def init(self, app):
        if not self.provider:
            return

        @app.route('/super-ai-overview/cached-answer', methods=['GET'])
        def super_ai_overview_cached_answer():
            \"\"\"Hand back a previously generated answer, or 404.

            Read-only counterpart to /super-ai-overview/stream: the page asks here first so a
            repeated search costs a sqlite lookup instead of a model call.  A
            404 is the ordinary miss -- the client treats it as "generate" and
            the user notices nothing beyond the wait they would have waited.

            Guarded by the same HMAC token as every other endpoint.  That
            token gates casual API use rather than authenticating anyone, so
            the response is held to what that implies: answer text only, never
            per-user data, because a valid token is shared by every visitor.
            \"\"\"
            token = request.args.get('tk', '')
            try:
                ts, sig = token.rsplit('.', 1)
                expected = hmac.new(self.secret.encode('utf-8'), ts.encode('utf-8'), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or (time.time() - float(ts)) > TOKEN_EXPIRY_SEC:
                    abort(403)
            except (ValueError, KeyError, AttributeError):
                abort(403)

            q = (request.args.get('q') or '').strip()
            lang = request.args.get('lang', 'all')
            if not q:
                abort(404)

            entry = self.cache.get(q, lang)
            if not entry:
                abort(404)

            resp = jsonify({
                'answer': entry['answer'],
                'created_at': entry['created_at'],
                'age_sec': round(entry['age_sec'], 1),
            })
            # Private and non-storable: the answer is per-instance, not per
            # user, so a shared server cache is fine, but a browser cache must
            # not become the thing that decides whether regeneration is
            # reachable.
            resp.headers['Cache-Control'] = 'private, no-store'
            resp.headers['X-Super-AI-Overview-Cache'] = 'hit'
            return resp
`, 'read-route');

fs.writeFileSync('live.py', S);
console.log('\nbytes ->', S.length);
for (const k of ['self.cache = AnswerCache', 'cache_worthy', 'stream_status', 'super-ai-overview/cached-answer', 'def caching', 'def cache_answer', 'LLM_CACHE_TTL_DAYS']) {
  const n = S.split(k).length - 1;
  console.log(`  ${k}: ${n}`);
  if (n === 0) { console.log('FAIL missing ' + k); process.exit(1); }
}
