"""Environment and settings parsing for the plugin instance."""

import hashlib
import json
import math
import os

from searx import settings

from . import logger
from .cache import AnswerCache
from .constants import (
    CACHE_MAX_ROWS_DEFAULT,
    CACHE_TTL_DAYS_DEFAULT,
    DEFAULT_TABS,
    EXTRA_BODY_DEFAULT,
    MAX_RESPONSE_TOKENS_DEFAULT,
    MAX_RESULTS_IN_CONTEXT_DEFAULT,
    PLUGIN_NAME,
    PROVIDER_PRESETS,
    TEMPERATURE_DEFAULT,
)
from .reasoning import THINKING_EFFORT_DEFAULT, THINKING_EFFORTS
from .research import WEB_SEARCH_MAX_CALLS_CAP, WEB_SEARCH_MAX_CALLS_DEFAULT


class ConfigMixin:
    """Reads the deployment's environment into plugin attributes."""

    def _load_config(self):
        self.question_mark_required = os.getenv("LLM_QUESTION_MARK_REQUIRED", "false").lower().strip() in (
            "true",
            "1",
            "yes",
            "on",
        )
        raw_provider = os.getenv("LLM_PROVIDER", "").lower().strip()

        raw_url = os.getenv("LLM_URL", "").strip()
        if not raw_provider and raw_url:
            url_lower = raw_url.lower()
            if "openai.com" in url_lower:
                raw_provider = "openai"
            elif "openrouter.ai" in url_lower:
                raw_provider = "openrouter"
            elif ":11434" in url_lower:
                raw_provider = "ollama"
            elif "generativelanguage.googleapis.com" in url_lower:
                raw_provider = "gemini"
            elif "openai.azure.com" in url_lower or ".azure.com" in url_lower:
                raw_provider = "azure"
            elif "huggingface.co" in url_lower:
                raw_provider = "huggingface"
            else:
                raw_provider = "openai"
                logger.info(f"{PLUGIN_NAME}: Using OpenAI-compatible mode for custom URL")

        if not raw_provider:
            self.provider = ""
            self.model = ""
            self.is_gemini = False
            self.api_key = ""
            logger.warning(
                f"{PLUGIN_NAME}: Neither LLM_PROVIDER nor LLM_URL is set; the AI answer box will not activate."
            )
            return

        if raw_provider not in PROVIDER_PRESETS:
            logger.warning(f"{PLUGIN_NAME}: Unknown provider '{raw_provider}', falling back to 'openai'")
        self.provider = raw_provider if raw_provider in PROVIDER_PRESETS else "openai"
        self.is_gemini = self.provider == "gemini"
        preset = PROVIDER_PRESETS[self.provider]

        self.api_key = os.getenv("LLM_KEY", "")
        if not self.api_key and self.provider in ("ollama", "localai", "lmstudio"):
            self.api_key = "none"
        self.api_key = self.api_key.strip()

        self.model = os.getenv("LLM_MODEL", preset["model"]).strip()

        # LLM_MAX_RESPONSE_TOKENS caps one generated response -- it becomes
        # the upstream max_tokens field -- and is NOT the model context window.
        # It is the only token valve there is: reasoning is billed out of this same
        # budget, so turning thinking on shrinks the answer. That is why the default
        # is high and why there is no second knob adding headroom back -- one number
        # to reason about, measured effect documented above the reasoning helpers.
        try:
            self.max_tokens = max(1, int(os.getenv("LLM_MAX_RESPONSE_TOKENS", MAX_RESPONSE_TOKENS_DEFAULT)))
        except ValueError:
            logger.warning(
                f"{PLUGIN_NAME}: Invalid LLM_MAX_RESPONSE_TOKENS value. Enforcing default ({MAX_RESPONSE_TOKENS_DEFAULT})."
            )
            self.max_tokens = MAX_RESPONSE_TOKENS_DEFAULT
        self.extra_body = {}
        raw_extra_body = os.getenv("LLM_EXTRA_BODY", EXTRA_BODY_DEFAULT).strip() or EXTRA_BODY_DEFAULT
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
            self.temperature = float(os.getenv("LLM_TEMPERATURE", TEMPERATURE_DEFAULT))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: Invalid LLM_TEMPERATURE value. Enforcing default ({TEMPERATURE_DEFAULT}).")
            self.temperature = TEMPERATURE_DEFAULT
        # float() accepts 'nan' and 'inf' without raising, and a non-finite
        # temperature would be serialized by json.dumps as the bare tokens
        # NaN/Infinity -- not valid JSON per RFC 8259 -- so every upstream
        # request would be rejected by strict parsers. Reject non-finite
        # values the same way garbage is rejected.
        if not math.isfinite(self.temperature):
            logger.warning(
                f"{PLUGIN_NAME}: LLM_TEMPERATURE must be a finite number. Enforcing default ({TEMPERATURE_DEFAULT})."
            )
            self.temperature = TEMPERATURE_DEFAULT
        # One number, one tier: the first N results go into the prompt in full.
        # A second, titles-only tier would raise the source count with text the
        # model cannot cite anything from, and would make "how much context does
        # this question get?" a sum of two numbers.
        try:
            self.max_results_in_context = max(
                0, int(os.getenv("LLM_MAX_RESULTS_IN_CONTEXT", MAX_RESULTS_IN_CONTEXT_DEFAULT))
            )
        except ValueError:
            logger.warning(
                f"{PLUGIN_NAME}: Invalid LLM_MAX_RESULTS_IN_CONTEXT value. Enforcing default ({MAX_RESULTS_IN_CONTEXT_DEFAULT})."
            )
            self.max_results_in_context = MAX_RESULTS_IN_CONTEXT_DEFAULT

        self.allowed_tabs = {t.strip() for t in os.getenv("LLM_TABS", DEFAULT_TABS).split(",")}
        # How much the model may think, for visitors who have not chosen. A
        # string, not a bool: "unset" means do not touch the operator's
        # LLM_EXTRA_BODY at all, which is the safe default for a route with no
        # notion of effort; "none" is now the explicit way to forbid thinking.
        # Rejecting an unknown value loudly matters: a typo like "med" would
        # otherwise silently mean "no thinking" and read as the router ignoring
        # the setting. (Python comments here, not /* */ -- compiled by CPython.)
        _effort_raw = os.getenv("LLM_THINKING_EFFORT", THINKING_EFFORT_DEFAULT).strip().lower()
        if _effort_raw not in THINKING_EFFORTS:
            logger.warning(
                f"{PLUGIN_NAME}: Invalid LLM_THINKING_EFFORT value {_effort_raw!r}. Enforcing default ({THINKING_EFFORT_DEFAULT})."
            )
            _effort_raw = THINKING_EFFORT_DEFAULT
        self.thinking_effort = _effort_raw
        self.collapsed = os.getenv("LLM_COLLAPSED", "true").lower().strip() in ("true", "1", "yes", "on")
        self.hide_native_answers = os.getenv("LLM_HIDE_NATIVE_ANSWERS", "true").lower().strip() in (
            "true",
            "1",
            "yes",
            "on",
        )
        # Self-directed web search. ON by default: a search answer that can pull
        # its own sources is the point of the plugin, and leaving it off meant the
        # feature existed only where someone remembered to set the variable.
        # The cost is real and bounded elsewhere -- each search is an extra
        # completion plus an engine hit, and engines are rate-limited externally --
        # so LLM_MAX_CONSECUTIVE_TOOL_CALLS and the wall-clock budget below are the
        # containment, not this flag.
        self.self_web_search = os.getenv("LLM_SELF_WEB_SEARCH_TOOL", "true").lower().strip() in (
            "true",
            "1",
            "yes",
            "on",
        )
        try:
            _calls = int(os.getenv("LLM_MAX_CONSECUTIVE_TOOL_CALLS", WEB_SEARCH_MAX_CALLS_DEFAULT))
        except ValueError:
            logger.warning(
                f"{PLUGIN_NAME}: Invalid LLM_MAX_CONSECUTIVE_TOOL_CALLS value. Enforcing default ({WEB_SEARCH_MAX_CALLS_DEFAULT})."
            )
            _calls = WEB_SEARCH_MAX_CALLS_DEFAULT
        # Clamped rather than trusted: this number multiplies completions and
        # engine hits inside a single request, and an absurd value is a typo far
        # more often than an intention.
        #
        # It counts SEARCHES EXECUTED, which is what the variable's name promises.
        # Counting rounds instead did not deliver that: a model may answer one
        # round with four parallel calls, so a setting of 2 permitted 4 searches --
        # observed live. Rounds get their own ceiling underneath this one
        # (WEB_SEARCH_MAX_ROUNDS_CAP) because calls alone cannot bound the loop: a
        # model that keeps returning already-searched queries executes nothing and
        # so never exhausts a call budget.
        self.max_search_calls = max(1, min(WEB_SEARCH_MAX_CALLS_CAP, _calls))

        preset_url = preset["url"]
        if preset_url and "{model}" in preset_url:
            preset_url = preset_url.format(model=self.model)

        configured_url: str | None = os.getenv("LLM_URL", "").strip() or preset_url
        if not configured_url:
            # A provider whose preset has no default endpoint (azure: the URL
            # is deployment-specific) cannot be configured without LLM_URL.
            # Degrade the same way the "neither provider nor URL" path above
            # does instead of crashing on None.startswith(...).
            logger.warning(
                f"{PLUGIN_NAME}: provider '{self.provider}' has no endpoint URL "
                "(azure deployments require LLM_URL); the AI answer box will not activate."
            )
            self.provider = ""
            self.model = ""
            self.is_gemini = False
            self.api_key = ""
            return
        if not configured_url.startswith(("http://", "https://")):
            logger.warning(
                f"{PLUGIN_NAME}: LLM_URL has no scheme; assuming https://. "
                "Local providers usually need an explicit http:// prefix."
            )
            configured_url = f"https://{configured_url}"
        self.endpoint_url = configured_url

        server_settings = settings.get("server")
        server_secret = server_settings.get("secret_key", "") if isinstance(server_settings, dict) else ""
        if not server_secret or server_secret == "ultrasecretkey":  # noqa: S105 - SearXNG's documented default
            logger.warning(
                f"{PLUGIN_NAME}: SearXNG server.secret_key is unset or default ('ultrasecretkey'); tokens are insecure!"
            )
        self.secret = hashlib.sha256(f"super_ai_overview_{server_secret}".encode()).hexdigest()

        # Server-side answer cache.  Enabled unless explicitly turned off: the
        # point of running a local model is to not generate the same answer
        # twice, so the default favours caching.
        cache_enabled = os.getenv("LLM_CACHE_ENABLED", "true").lower().strip() in ("true", "1", "yes", "on")
        try:
            ttl_days = float(os.getenv("LLM_CACHE_TTL_DAYS", str(CACHE_TTL_DAYS_DEFAULT)))
        except ValueError:
            logger.warning(f"{PLUGIN_NAME}: bad LLM_CACHE_TTL_DAYS, using {CACHE_TTL_DAYS_DEFAULT}")
            ttl_days = CACHE_TTL_DAYS_DEFAULT
        # float() accepts 'nan' without raising, and NaN slips past the
        # `<= 0` guard below (every comparison with NaN is False) and into the
        # SQL time bounds, where `created_at > now - nan` matches nothing: the
        # cache would silently never serve and never expire. Reject non-finite
        # values before the positivity check.
        if not math.isfinite(ttl_days):
            logger.warning(f"{PLUGIN_NAME}: bad LLM_CACHE_TTL_DAYS (not finite), using {CACHE_TTL_DAYS_DEFAULT}")
            ttl_days = CACHE_TTL_DAYS_DEFAULT
        try:
            max_rows = int(os.getenv("LLM_CACHE_MAX", str(CACHE_MAX_ROWS_DEFAULT)))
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
        general_settings = settings.get("general")
        data_path = general_settings.get("data_path") if isinstance(general_settings, dict) else None
        cache_dir = (
            os.getenv("LLM_CACHE_DIR", "").strip()
            or data_path
            or os.getenv("__SEARXNG_DATA_PATH", "").strip()
            or "/var/cache/searxng"
        )
        cache_dir = os.path.join(cache_dir, "super_ai_overview")
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except OSError as exc:
            logger.warning(f"{PLUGIN_NAME}: answer cache dir {cache_dir!r} unusable, caching disabled: {exc}")
            cache_enabled = False
        self.cache = AnswerCache(
            os.path.join(cache_dir, "answers.sqlite3"),
            ttl_sec=ttl_days * 86400.0,
            max_rows=max_rows,
            enabled=cache_enabled,
        )
        if cache_enabled:
            logger.info(f"{PLUGIN_NAME}: answer cache on {self.cache.path} (ttl={ttl_days}d, max_rows={max_rows})")
        else:
            logger.info(f"{PLUGIN_NAME}: answer cache disabled")

        if not self.api_key:
            logger.warning(f"{PLUGIN_NAME}: LLM_KEY is not set; the AI answer box will not activate.")
        logger.info(
            f"{PLUGIN_NAME}: provider={self.provider} model={self.model} endpoint={self.endpoint_url} "
            f"max_response_tokens={self.max_tokens} thinking_effort={self.thinking_effort}"
        )
