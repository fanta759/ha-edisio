"""Test de la bibliothèque dans Home Assistant : délais et fiabilité des commandes réelles.

Les commandes passent directement par la bibliothèque (sans l'état optimiste ni la vérification
du hub), puis l'état est relu par une interrogation indépendante : on mesure ce que fait
vraiment le matériel. Appelé par le service `edisio.run_test`.
"""
from __future__ import annotations

import asyncio
import time
from collections import Counter

from .const import KIND_DIMMER, KIND_ON_OFF
from .hub import EdisioHub
from .pyedisio import DeviceKind, DimmerStatus, EdisioError, levels

MODES = ("on_off", "brightness", "query")

# Luminosités Home Assistant (1 à 255) parcourues par le test « brightness »
_BRIGHTNESS_CYCLE = (64, 192, 96, 255, 32, 160)


def _ms(since: float) -> int:
    return round((time.monotonic() - since) * 1000)


def _describe(status) -> dict:
    if isinstance(status, DimmerStatus):
        return {"is_on": status.is_on, "level_percent": status.level_percent, "step": status.step}
    return {"is_on": getattr(status, "is_on", None)}


def _plan(mode: str, client, pid: str, index: int):
    """Étapes d'une répétition : (libellé, envoi ou None, test de l'état relu ou None)."""
    if mode == "on_off":
        yield "OFF", (lambda: client.turn_off(pid)), (lambda status: status.is_on is False)
        yield "ON", (lambda: client.turn_on(pid)), (lambda status: status.is_on is True)
    elif mode == "brightness":
        brightness = _BRIGHTNESS_CYCLE[index % len(_BRIGHTNESS_CYCLE)]
        step = levels.step_from_brightness(brightness)
        yield (
            f"luminosité {brightness} (pas {step})",
            (lambda: client.set_brightness(pid, brightness)),
            (lambda status: bool(status.is_on) and getattr(status, "step", None) == step),
        )
    else:
        yield "lecture d'état", None, None


async def _ensure_on(client, pid, kind, wait: float) -> bool:
    """Allume d'abord la lumière si elle est éteinte, pour que chaque étape OFF/ON change vraiment
    l'état (sinon une commande perdue passerait pour appliquée). Renvoie True si elle a dû l'allumer."""
    try:
        status = await client.query_status(pid, kind=kind)
        if getattr(status, "is_on", None) is not False:
            return False
        await client.turn_on(pid)  # lumière éteinte : ON rétablit le dernier niveau
    except EdisioError:
        return False
    await asyncio.sleep(wait)
    return True


async def _run_step(client, pid, kind, label, send, expected, check_delay) -> dict:
    record: dict = {"action": label}
    if send is not None:
        started = time.monotonic()
        try:
            record["attempts"] = await send()
        except EdisioError as err:
            record["error"] = str(err)
            record["send_ms"] = _ms(started)
            return record
        record["send_ms"] = _ms(started)  # délai avant que le dongle accepte la trame
        await asyncio.sleep(check_delay)
    started = time.monotonic()
    try:
        status = await client.query_status(pid, kind=kind)
    except EdisioError as err:
        record["read_error"] = str(err)
        return record
    record["read_ms"] = _ms(started)
    record["state"] = _describe(status)
    if expected is not None:
        record["applied"] = bool(expected(status))
    return record


def _summarize(steps: list[dict]) -> dict:
    sent = [s["send_ms"] for s in steps if "send_ms" in s and "error" not in s]
    read = [s["read_ms"] for s in steps if "read_ms" in s]
    checked = [s for s in steps if "applied" in s]
    return {
        "steps": len(steps),
        "applied": sum(1 for s in checked if s["applied"]),
        "not_applied": sum(1 for s in checked if not s["applied"]),
        "send_errors": sum(1 for s in steps if "error" in s),
        "read_errors": sum(1 for s in steps if "read_error" in s),
        "attempts": {str(k): v for k, v in sorted(Counter(s["attempts"] for s in steps if "attempts" in s).items())},
        "send_ms_avg": round(sum(sent) / len(sent)) if sent else None,
        "send_ms_max": max(sent) if sent else None,
        "read_ms_avg": round(sum(read) / len(read)) if read else None,
        "read_ms_max": max(read) if read else None,
    }


async def async_run_test(
    hub: EdisioHub,
    pid: str,
    *,
    mode: str = "on_off",
    repetitions: int = 5,
    pause: float = 2.0,
    check_delay: float = 1.0,
    tx_guard: float | None = None,
) -> dict:
    """Exécute le test et renvoie un compte rendu sérialisable (JSON).

    ValueError : combinaison impossible ; RuntimeError : un test est déjà en cours.
    """
    device = hub.devices[pid]
    if device.kind not in (KIND_DIMMER, KIND_ON_OFF):
        raise ValueError("ce test concerne les lumières (variateur ou module on/off)")
    if mode not in MODES:
        raise ValueError(f"test inconnu : {mode}")
    if mode == "brightness" and device.kind != KIND_DIMMER:
        raise ValueError("le test de luminosité demande un variateur")
    if hub.test_lock.locked():
        raise RuntimeError("un test est déjà en cours")

    client = hub.client
    kind = DeviceKind.DIMMER if device.kind == KIND_DIMMER else DeviceKind.ON_OFF
    previous_guard = client.tx_guard
    steps: list[dict] = []
    prepared = False
    async with hub.test_lock:
        if tx_guard is not None:
            client.tx_guard = tx_guard
        effective_guard = client.tx_guard
        try:
            if mode == "on_off":
                prepared = await _ensure_on(client, pid, kind, check_delay)
            for index in range(repetitions):
                for label, send, expected in _plan(mode, client, pid, index):
                    steps.append(await _run_step(client, pid, kind, label, send, expected, check_delay))
                    await asyncio.sleep(pause)
        finally:
            client.tx_guard = previous_guard
    await hub.async_refresh(pid)  # remet l'état affiché d'équerre avec le module
    return {
        "device": device.name,
        "settings": {
            "test": mode,
            "repetitions": repetitions,
            "pause_s": pause,
            "check_delay_s": check_delay,
            "tx_guard_s": effective_guard,
            "light_turned_on_first": prepared,
        },
        "summary": _summarize(steps),
        "steps": steps,
    }
