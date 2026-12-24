"""Embedded UI assets, one module per asset.

The assets are Python string constants rather than files on disk: SearXNG
imports the package from a read-only mount, and keeping them in the source
means the rendered page is built from the same text the tests parse.
"""
from .css import INTERACTIVE_CSS
from .html import INTERACTIVE_HTML
from .citation_helper import CITATION_HELPER_JS
from .interactive_js import INTERACTIVE_JS
from .frontend_js import FRONTEND_JS_TEMPLATE

__all__ = [
    "INTERACTIVE_CSS",
    "INTERACTIVE_HTML",
    "CITATION_HELPER_JS",
    "INTERACTIVE_JS",
    "FRONTEND_JS_TEMPLATE",
]


