"""Rend `custom_components.ha_edisio.hub` importable sans installer Home Assistant.

On enregistre un faux paquet `custom_components.ha_edisio` : Python n'exécute alors pas
son `__init__.py` (qui importe Home Assistant) et résout les sous-modules d'après __path__.
"""
import pathlib
import sys
import types

COMPONENT_DIR = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "ha_edisio"

if "custom_components.ha_edisio" not in sys.modules:
    root = types.ModuleType("custom_components")
    root.__path__ = [str(COMPONENT_DIR.parent)]
    package = types.ModuleType("custom_components.ha_edisio")
    package.__path__ = [str(COMPONENT_DIR)]
    sys.modules["custom_components"] = root
    sys.modules["custom_components.ha_edisio"] = package
