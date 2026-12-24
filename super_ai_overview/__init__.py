"""Super AI Overview: streamed AI answers for SearXNG.

SearXNG resolves the plugin by the dotted path in ``settings.yml``::

    searx.plugins.super_ai_overview.SXNGPlugin

The plugin class is imported lazily so the pure modules (``cache``,
``reasoning``, the assets) can be imported on a host without SearXNG, which is
what the offline test suites do.
"""
import logging

logger = logging.getLogger(__name__)

__all__ = ["SXNGPlugin", "logger"]


def __getattr__(name):
    if name == "SXNGPlugin":
        from .plugin import SXNGPlugin

        return SXNGPlugin
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


