"""Niveaux de luminosité du variateur ED-LI-07.

Modèle déduit de deux balayages complets 0-100 % (202 mesures, aucun écart) :

    pas      = demandé × 64 // 100          (pas interne, 0 à 64)
    rapporté = pas × 100 // 64              (niveau lu dans REPORT_STATUS)

Le module n'a donc que 65 niveaux distincts. Le pas 0 est un allumage au minimum,
pas une extinction : pour éteindre, il faut envoyer OFF.

Un aller-retour sans perte est possible en raisonnant en pas : on commande le plus
petit pourcentage qui donne le pas voulu, et on retrouve le pas à partir du niveau
rapporté. Ce modèle est empirique (pas une donnée constructeur).
"""
from __future__ import annotations

STEPS = 64


def _check_percent(percent: int) -> None:
    if not 0 <= percent <= 100:
        raise ValueError(f"pourcentage hors limites : {percent}")


def _check_step(step: int) -> None:
    if not 0 <= step <= STEPS:
        raise ValueError(f"pas hors limites : {step}")


def step_from_percent(percent: int) -> int:
    """Pas interne obtenu en commandant ce pourcentage."""
    _check_percent(percent)
    return percent * STEPS // 100


def reported_from_step(step: int) -> int:
    """Niveau (en %) que le module rapporte pour ce pas."""
    _check_step(step)
    return step * 100 // STEPS


def command_percent_for_step(step: int) -> int:
    """Plus petit pourcentage à commander pour obtenir ce pas."""
    _check_step(step)
    return (step * 100 + STEPS - 1) // STEPS


def step_from_reported(reported: int) -> int:
    """Pas interne correspondant à un niveau rapporté (exact pour tous les niveaux atteints)."""
    _check_percent(reported)
    return min(STEPS, (reported * STEPS + 99) // 100)


def brightness_from_step(step: int) -> int:
    """Luminosité Home Assistant (1 à 255) pour un pas ; le pas 0 reste allumé (1)."""
    _check_step(step)
    return max(1, (step * 255 * 2 + STEPS) // (2 * STEPS))


def step_from_brightness(brightness: int) -> int:
    """Pas le plus proche d'une luminosité Home Assistant (0 à 255)."""
    if not 0 <= brightness <= 255:
        raise ValueError(f"luminosité hors limites : {brightness}")
    return min(STEPS, (brightness * STEPS * 2 + 255) // (2 * 255))


def command_percent_for_brightness(brightness: int) -> int:
    """Pourcentage à commander pour une luminosité Home Assistant (1 à 255)."""
    return command_percent_for_step(step_from_brightness(brightness))
