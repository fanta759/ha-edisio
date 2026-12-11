"""Interrupteurs sans fil : disposition des boutons.

Tous les interrupteurs utilisent la même carte électronique à 8 boutons (canaux 1 à 8) ;
selon le modèle, seuls 1 à 5 sont utilisables, et le nombre de boutons ne peut pas être
déduit des trames. Informations fournies par l'utilisateur (notice des interrupteurs) :

* tous les boutons gèrent le mode 1 (TOGGLE) ;
* seuls les canaux 1, 3, 4, 6, 7 et 8 gèrent le mode 2 (ON / OFF) : les canaux 1, 4 et 7
  envoient OFF, les canaux 3, 6 et 8 envoient ON (vérifié sur les canaux 7 et 8) ;
* les canaux 2 et 5 gardent le comportement du mode 1 même quand l'interrupteur est en
  mode on/off : appui court = TOGGLE, appui long = trames répétées (DIM_A). Information de
  l'utilisateur, pas encore capturée.
"""
from __future__ import annotations

SWITCH_LAYOUTS: dict[int, tuple[int, ...]] = {
    1: (5,),
    2: (4, 6),
    3: (2, 7, 8),
    4: (1, 3, 7, 8),
    5: (1, 3, 5, 7, 8),
}

MODE2_OFF_CHANNELS = frozenset({1, 4, 7})
MODE2_ON_CHANNELS = frozenset({3, 6, 8})


def channels_for_buttons(buttons: int) -> tuple[int, ...]:
    """Canaux utilisables d'un interrupteur à `buttons` boutons (1 à 5)."""
    try:
        return SWITCH_LAYOUTS[buttons]
    except KeyError:
        raise ValueError(f"nombre de boutons inconnu : {buttons} (1 à 5)") from None


def mode2_role(channel: int) -> str | None:
    """'off' ou 'on' pour un canal qui gère le mode 2 ; None pour les canaux 2 et 5, qui
    restent en TOGGLE (appui court) et DIM_A (appui long) même en mode on/off."""
    if channel in MODE2_OFF_CHANNELS:
        return "off"
    if channel in MODE2_ON_CHANNELS:
        return "on"
    return None


def smallest_layout_containing(channels) -> int | None:
    """Plus petit nombre de boutons dont la disposition contient tous ces canaux."""
    wanted = set(channels)
    for buttons, layout in sorted(SWITCH_LAYOUTS.items()):
        if wanted <= set(layout):
            return buttons
    return None
