"""The thinking-effort control injected into SearXNG's /preferences page."""

import typing

from flask import request

from .constants import PLUGIN_NAME
from .reasoning import THINKING_COOKIE, THINKING_EFFORTS, thinking_display_effort


class PreferencesMixin:
    """Adds one select row beneath the plugin's own preference fieldset."""

    log: typing.Any

    # ---- preferences-page control ------------------------------------------
    #
    # Rendered into SearXNG's own /preferences page rather than registered as a
    # preference, because the plugin API offers no way to do the latter (see the
    # note above the helpers). Anchored on the Super AI Overview plugin's own fieldset,
    # which SearXNG already renders for the on/off row, so this sits directly
    # beneath it and reads as one group.
    #
    # Deliberately defensive: if a future SearXNG changes that markup, the
    # anchor simply is not found and the page is returned untouched -- the
    # feature disappears instead of corrupting the settings page.
    #
    # Markup follows SearXNG's own select rows (see the language and safesearch
    # rows it renders): legend carries id="pref_*", the select points at it with
    # aria-labelledby and at the description with aria-describedby, the option
    # carries selected="selected", and no class is needed because the theme styles
    # select inside .value directly. It is a select because thinking has five
    # states, not two; anything boolean-shaped would have to encode a lie.

    #: Unique to the plugin row SearXNG builds from PluginInfo.
    _PREF_ANCHOR = b'id="plugin_labelledbysuper_ai_overview"'
    _PREF_ROW_END = b"</fieldset>"

    #: Display names for the dropdown, keyed by the values the server accepts.
    #: The option LIST is generated from THINKING_EFFORTS, so this dict can only
    #: ever change the wording: a missing label falls back to the raw value rather
    #: than silently dropping a choice the server supports.
    _THINKING_EFFORT_LABELS: typing.ClassVar[dict[str, str]] = {
        "none": "Off",
        "unset": "Server default",
        "low": "Low",
        "medium": "Medium",
        "high": "High",
    }

    #: One %s per interpolation, and every interpolated value is a module
    #: constant. Nothing from the request, the cookie, or the model reaches this
    #: string, so the injection point is not an XSS surface even though this page
    #: ships without a CSP header: the option list is built from THINKING_EFFORTS
    #: and the labels above, and thinking_display_effort guarantees the selected
    #: value is one of those five even from a hand-edited cookie.
    _PREF_ROW_TEMPLATE = (
        '<fieldset><legend id="pref_sxng_super_ai_overview_thinking">AI thinking</legend>'
        '<div class="value"><select id="sxng-super-ai-overview-thinking"'
        ' aria-labelledby="pref_sxng_super_ai_overview_thinking"'
        ' aria-describedby="desc_sxng_ai_thinking">%s</select></div>'
        '<div class="description" id="desc_sxng_ai_thinking">'
        "How much the model may reason before answering. When it does, the answer"
        " shows a collapsible thought disclosure. The chain of thought stays out"
        " of stored answers, so it cannot be replayed to someone who did not ask"
        " for one; the answer text itself is shared, so a question somebody has"
        " already asked comes back quickly at any setting here.</div></fieldset>"
        "<script>(function(){"
        'var s=document.getElementById("sxng-super-ai-overview-thinking");'
        "if(!s){return;}"
        's.addEventListener("change",function(){'
        'document.cookie="%s="+encodeURIComponent(s.value)+";path=/;max-age=31536000;SameSite=Lax";'
        "});"
        "})();</script>"
    )

    def _thinking_options_html(self, effort):
        """The <option> elements, in THINKING_EFFORTS order, with ``effort`` selected.

        Generated from the server's own tuple so the control cannot offer a value
        the parse rejects, or omit one it accepts -- the failure mode where a UI
        and a validator each keep their own list and drift apart.
        """
        out = []
        for value in THINKING_EFFORTS:
            label = self._THINKING_EFFORT_LABELS.get(value, value)
            # `selected` is the literal attribute or the empty string; both sides
            # of the comparison come from module constants.
            chosen = ' selected="selected"' if value == effort else ""
            out.append(f'<option value="{value}"{chosen}>{label}</option>')
        return "".join(out)

    def _thinking_preference_html(self, effort):
        """Build the dropdown row. ``effort`` is a value from THINKING_EFFORTS,
        never request data, so the only renderings possible are the five options
        with exactly one marked selected."""
        return self._PREF_ROW_TEMPLATE % (
            self._thinking_options_html(effort),
            THINKING_COOKIE,
        )

    def _inject_thinking_preference(self, response):
        """after_request hook: add the control to /preferences only.

        Guards run cheapest-first so normal searches pay nothing: a path test,
        then a status/mimetype test, then the body search.
        """
        try:
            if request.path != "/preferences":
                return response
            if response.status_code != 200 or response.is_streamed:
                return response
            if not response.mimetype.startswith("text/html"):
                return response
            body = response.get_data()
            anchor_at = body.find(self._PREF_ANCHOR)
            if anchor_at == -1:
                return response
            row_end = body.find(self._PREF_ROW_END, anchor_at)
            if row_end == -1:
                return response
            insert_at = row_end + len(self._PREF_ROW_END)

            # Show the VISITOR's choice, not the effective one: a fresh browser
            # has no cookie, so it must read "Server default" even when the
            # deployment configures a level. The request path resolves that same
            # absence to the deployment default. Reading the cookie straight back
            # would let a stale value from an older build render a control with
            # nothing selected.
            effort = thinking_display_effort(request.cookies.get(THINKING_COOKIE))
            row = self._thinking_preference_html(effort).encode("utf-8")

            # Already injected (e.g. an error page re-entering the hook): leave
            # it alone rather than stacking a second control.
            if row in body:
                return response

            # Content-Encoding would make the decoded body wrong to replace.
            response.headers.pop("Content-Length", None)
            for header in ("Content-Encoding", "ETag", "Last-Modified"):
                response.headers.pop(header, None)
            response.set_data(body[:insert_at] + row + body[insert_at:])
        except Exception as exc:  # noqa: BLE001 - never break the settings page
            self.log.debug("%s: could not add the thinking control: %s", PLUGIN_NAME, exc)
        return response
