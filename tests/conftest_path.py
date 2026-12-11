"""Rend `custom_components.edisio.hub` importable sans installer Home Assistant.

On enregistre un faux paquet `custom_components.edisio` : Python n'exécute alors pas
son `__init__.py` (qui importe Home Assistant) et résout les sous-modules d'après __path__.
"""
import pathlib
import sys
import types

COMPONENT_DIR = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "edisio"

if "custom_components.edisio" not in sys.modules:
    root = types.ModuleType("custom_components")
    root.__path__ = [str(COMPONENT_DIR.parent)]
    package = types.ModuleType("custom_components.edisio")
    package.__path__ = [str(COMPONENT_DIR)]
    sys.modules["custom_components"] = root
    sys.modules["custom_components.edisio"] = package
