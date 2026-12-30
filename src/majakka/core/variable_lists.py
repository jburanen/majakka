"""The lists of plugins that variables of workflows take their choices from.

A plugin names them in ``PluginManifest.lists``. What is in them is asked for each time, and never
stored: a workflow only has the source, "<plugin id>.<list id>".
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass

from majakka.core.plugins.actions import ListSpec, Suggestion
from majakka.core.plugins.manager import PluginManager
from majakka.core.workflow_spec import VariableSpec
from majakka.log import get_logger

log = get_logger(__name__)
TIMEOUT = 3  # seconds for a plugin: it is to answer from what it has
MAX_VALUES = 500


@dataclass(frozen=True)
class AvailableList:
    source: str
    plugin_name: str
    spec: ListSpec


def offered(plugins: PluginManager) -> list[AvailableList]:
    """Those of the loaded plugins."""
    found = [
        AvailableList(f"{plugin_id}.{x.id}", loaded.instance.manifest.long_name, x)
        for plugin_id, loaded in plugins.plugins.items()
        for x in loaded.instance.manifest.lists
    ]
    return sorted(found, key=lambda x: (x.plugin_name.lower(), x.spec.name.lower()))


async def read(plugins: PluginManager, sources: Iterable[str]) -> dict[str, list[Suggestion]]:
    """What is in these lists now. One that is not available is empty."""
    known = {x.source for x in offered(plugins)}

    async def one(source: str) -> list[Suggestion]:
        plugin_id, _, list_id = source.partition(".")
        plugin = plugins.get(plugin_id)
        if plugin is None or source not in known:
            return []
        try:
            async with asyncio.timeout(TIMEOUT):
                values = await plugin.list_values(list_id)
        except Exception as exc:  # noqa: BLE001 - as if it were empty
            log.error("workflow.list_failed", plugin=plugin_id, list=list_id, error=repr(exc))
            return []
        return list({v.value: v for v in values}.values())[:MAX_VALUES]

    wanted = list(dict.fromkeys(sources))
    return dict(zip(wanted, await asyncio.gather(*map(one, wanted)), strict=True))


async def filled(plugins: PluginManager, variables: Iterable[VariableSpec]) -> list[VariableSpec]:
    """The variables with the choices that they have now, to check values with. Not to be stored."""
    variables = list(variables)
    found = await read(plugins, [v.source for v in variables if v.source])
    return [
        v.model_copy(update={"choices": [x.value for x in found[v.source]]}) if v.source else v
        for v in variables
    ]
