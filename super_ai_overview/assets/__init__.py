"""Browser-side assets loaded from dedicated CSS, HTML, and JavaScript files."""

from pathlib import Path

_ASSET_DIR = Path(__file__).resolve().parent


def _read_asset(name: str) -> str:
    """Read one asset relative to this package."""
    return (_ASSET_DIR / name).read_text(encoding="utf-8")


CARD_CSS = _read_asset("card.css")
CARD_HTML_TEMPLATE = _read_asset("card.html")
INTERACTIVE_CSS = _read_asset("interactive.css")
INTERACTIVE_HTML = _read_asset("interactive.html")
CITATION_HELPER_JS = _read_asset("citation_helper.js")
INTERACTIVE_JS = _read_asset("interactive.js")
FRONTEND_JS_TEMPLATE = _read_asset("frontend.js")
HIDE_NATIVE_JS = _read_asset("hide_native.js")
STREAM_BODY = _read_asset("stream_body.js")

__all__ = [
    "CARD_CSS",
    "CARD_HTML_TEMPLATE",
    "CITATION_HELPER_JS",
    "FRONTEND_JS_TEMPLATE",
    "HIDE_NATIVE_JS",
    "INTERACTIVE_CSS",
    "INTERACTIVE_HTML",
    "INTERACTIVE_JS",
    "STREAM_BODY",
]
