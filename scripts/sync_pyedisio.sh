#!/bin/sh
# Recopie la bibliothèque pyedisio dans le composant (elle n'est pas publiée sur PyPI).
# À lancer depuis la racine du dépôt : sh scripts/sync_pyedisio.sh
set -e
SRC="${1:-pyedisio/src/pyedisio}"
DST="custom_components/ha_edisio/pyedisio"
rm -rf "$DST"
cp -r "$SRC" "$DST"
rm -f "$DST/py.typed"
find "$DST" -name __pycache__ -prune -exec rm -rf {} \;
echo "pyedisio copiée dans $DST"
