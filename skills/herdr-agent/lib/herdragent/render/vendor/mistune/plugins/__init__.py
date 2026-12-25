from importlib import import_module
from typing import TYPE_CHECKING, Dict, Protocol, Union, cast

if TYPE_CHECKING:
    from ..markdown import Markdown

_plugins = {
    "speedup": __name__ + ".speedup.speedup",
    "strikethrough": __name__ + ".formatting.strikethrough",
    "mark": __name__ + ".formatting.mark",
    "insert": __name__ + ".formatting.insert",
    "superscript": __name__ + ".formatting.superscript",
    "subscript": __name__ + ".formatting.subscript",
    "footnotes": __name__ + ".footnotes.footnotes",
    "table": __name__ + ".table.table",
    "url": __name__ + ".url.url",
    "abbr": __name__ + ".abbr.abbr",
    "def_list": __name__ + ".def_list.def_list",
    "math": __name__ + ".math.math",
    "ruby": __name__ + ".ruby.ruby",
    "task_lists": __name__ + ".task_lists.task_lists",
    "spoiler": __name__ + ".spoiler.spoiler",
}


class Plugin(Protocol):
    def __call__(self, md: "Markdown") -> None: ...


_cached_modules: Dict[str, Plugin] = {}

PluginRef = Union[str, Plugin]  # reference to register a plugin


def import_plugin(name: PluginRef) -> Plugin:
    if callable(name):
        return name

    if name in _cached_modules:
        return _cached_modules[name]

    if name in _plugins:
        module_path, func_name = _plugins[name].rsplit(".", 1)
    else:
        module_path, func_name = name.rsplit(".", 1)

    module = import_module(module_path)
    plugin = cast(Plugin, getattr(module, func_name))
    _cached_modules[name] = plugin
    return plugin
