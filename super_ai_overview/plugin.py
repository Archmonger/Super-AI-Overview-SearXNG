"""The plugin class SearXNG instantiates."""

import typing

from flask_babel import gettext
from searx.plugins import Plugin, PluginInfo

from .config import ConfigMixin
from .constants import PLUGIN_NAME
from .preferences import PreferencesMixin
from .routes import RoutesMixin
from .search import SearchMixin

if typing.TYPE_CHECKING:
    from . import PluginCfg


class SXNGPlugin(ConfigMixin, PreferencesMixin, RoutesMixin, SearchMixin, Plugin):
    id = "super_ai_overview"

    def __init__(self, plg_cfg: "PluginCfg"):
        super().__init__(plg_cfg)
        self.info = PluginInfo(
            id=self.id,
            name=gettext("%s Plugin") % PLUGIN_NAME,
            description=gettext("Live AI search answers using LLM providers."),
            preference_section="general",
        )
        self._load_config()
