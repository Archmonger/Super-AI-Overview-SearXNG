"""Constants shared by the plugin modules: identity, defaults and prompts."""

import typing

TOKEN_EXPIRY_SEC = 3600
STREAM_CHUNK_SIZE = 512
STREAM_TIMEOUT_SEC = 60

# Server-side answer cache defaults.  A generated answer is kept for three days
# so re-running the same search costs a sqlite lookup instead of a model call.
# The row cap only exists so an unattended instance cannot grow the file forever.
CACHE_TTL_DAYS_DEFAULT = 3
CACHE_MAX_ROWS_DEFAULT = 5000

# The plugin's own upstream-failure notice.  A response carrying it is a
# transient error and must not be pinned to a query for the whole TTL.
ERROR_MARKER = "\u26a0\ufe0f"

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
    'of one or more of the following: "Explain Like I Am 5" paragraph (for complex topics or ideas), '
    "condensed list (comma separated), markdown table, markdown quote block, markdown inline/block code, "
    "or text with markdown hyperlink(s). Your goal is to keep this initial section short to prevent or "
    'reduce text from overflowing into a hypothetical "Show More" region (at approximately 7 lines). The '
    "proceeding additional (2+) sections are **optional**, contains descriptive information or details "
    "omitted from the first section. These proceeding sections are only generated if additional "
    "facts/details/information exist that can adjust/augment/improve/increase the reader's understanding; "
    "you can omit these sections if the first paragraph was completely sufficient at answering the user's "
    "query. Each additional section shall have a markdown formatted header and markdown formatted "
    "content. Cite one claim with one bracketed list: write `[3, 7]`, never `[3], [7]` and never `[3] [7]`. "
    "One bracket is the canonical form, maintain this formatting strictly; one claim, one bracket. "
    'The final section is "Follow Up Questions" (optional, skip if not needed) where you can pose question(s) '
    "to the user that, if answered, would enable you to provide a more personalized response. "
    "Styling rules above only applies to your first response. Your follow-up responses (your messages after "
    'the user has replied) will utilize a conversational layout: "chat messages", direct, professional, '
    "markdown formatted when necessary."
)


class _ProviderPreset(typing.TypedDict):
    url: str | None
    model: str


PROVIDER_PRESETS: dict[str, _ProviderPreset] = {
    "openai": {"url": "https://api.openai.com/v1/chat/completions", "model": "gpt-4o-mini"},
    "openrouter": {"url": "https://openrouter.ai/api/v1/chat/completions", "model": "google/gemma-3-27b-it:free"},
    "ollama": {"url": "http://localhost:11434/v1/chat/completions", "model": "llama3.2"},
    "localai": {"url": "http://localhost:8080/v1/chat/completions", "model": "gpt-4"},
    "lmstudio": {"url": "http://localhost:1234/v1/chat/completions", "model": "local-model"},
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent",
        "model": "gemma-3-27b-it",
    },
    "azure": {"url": None, "model": "azure-deployment"},
    "huggingface": {
        "url": "https://api-inference.huggingface.co/models/{model}/v1/chat/completions",
        "model": "meta-llama/Meta-Llama-3-8B-Instruct",
    },
}
