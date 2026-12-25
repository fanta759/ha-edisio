"""Sonde des paramètres d'un module : READ_CUSTOM (0x23), en lecture seule.

Le format de la requête est inconnu : la sonde balaie les octets de données et regroupe les
réponses identiques, pour repérer celles qui changent avec l'octet envoyé ou avec un réglage du
module (à comparer entre deux sondes, avant et après un changement de réglage).

La bibliothèque n'émet jamais SAVE_CUSTOM (0x24) ni DEL_ALL (0x18) : la sonde ne peut rien écrire.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from .hub import EdisioHub
from .pyedisio import ConnectionClosedError, EdisioError, NoAckError

_LOGGER = logging.getLogger(__name__)

ESTIMATED_SEND = 0.3  # s : ACK et silence imposé avant émission, en moyenne


def variants(data_from: int, data_to: int, length: int, second_byte: int) -> list[bytes]:
    """Octets de données à essayer (length 0 : une seule requête sans données)."""
    if length == 0:
        return [b""]
    if not 0 <= data_from <= data_to <= 255:
        raise ValueError("plage d'octets invalide (0 ≤ début ≤ fin ≤ 255)")
    if length == 1:
        return [bytes([v]) for v in range(data_from, data_to + 1)]
    if length == 2:
        return [bytes([v, second_byte]) for v in range(data_from, data_to + 1)]
    raise ValueError("longueur des données : 0, 1 ou 2")


def estimate_seconds(count: int, repeats: int, wait: float, pause: float) -> float:
    return count * repeats * (ESTIMATED_SEND + wait + pause)


def _ranges(values: list[int]) -> str:
    """[0, 1, 2, 5, 7, 8] → "00-02, 05, 07-08" (hexadécimal)."""
    parts: list[str] = []
    start = prev = None
    for v in sorted(set(values)):
        if start is None:
            start = prev = v
        elif v == prev + 1:
            prev = v
        else:
            parts.append(f"{start:02X}" if start == prev else f"{start:02X}-{prev:02X}")
            start = prev = v
    if start is not None:
        parts.append(f"{start:02X}" if start == prev else f"{start:02X}-{prev:02X}")
    return ", ".join(parts)


def _signature(frame) -> str:
    """« 29 0064 (MID 02) » : commande, données et MID d'une trame reçue."""
    return f"{frame.cmd:02X} {frame.data.hex().upper() or '-'} (MID {frame.mid:02X})"


async def async_probe(
    hub: EdisioHub,
    pid: str,
    *,
    data_from: int = 0,
    data_to: int = 255,
    length: int = 1,
    second_byte: int = 0,
    channel: int = 1,
    repeats: int = 1,
    wait: float = 1.2,
    pause: float = 0.3,
    note: str = "",
    should_stop: Callable[[], bool] = lambda: False,
) -> dict:
    """Balaie READ_CUSTOM sur un module et renvoie un compte rendu sérialisable en JSON."""
    device = hub.devices.get(pid)
    if device is None or pid not in hub.states:
        raise ValueError("la sonde ne s'applique qu'aux lumières configurées")
    datas = variants(data_from, data_to, length, second_byte)
    client = hub.client
    started = time.monotonic()
    report: dict = {
        "device": device.name,
        "kind": device.kind,
        "note": note,
        "settings": {
            "data_from": data_from, "data_to": data_to, "length": length,
            "second_byte": second_byte, "channel": channel, "repeats": repeats,
            "wait_s": wait, "pause_s": pause,
        },
        "control": None,
        "aborted": None,
        "sends": [],
    }
    # Les interrogations de l'intégration attendent la fin de la sonde (pas de réponse mêlée).
    async with hub._refresh_lock:  # noqa: SLF001
        try:
            status = await client.query_status(pid)
            report["control"] = str(status)
        except ConnectionClosedError:
            report["aborted"] = "liaison série perdue"
        except EdisioError as err:
            report["control"] = f"pas de réponse ({err})"
        for data in datas if report["aborted"] is None else []:
            for attempt in range(1, repeats + 1):
                if should_stop():
                    report["aborted"] = "arrêtée à la demande"
                    break
                entry = {"data": data.hex().upper() or "-", "try": attempt}
                try:
                    acks, frames = await client.read_custom(pid, data, channel=channel, wait=wait)
                    entry["ack_after"] = acks
                    entry["replies"] = [_signature(f) for f in frames]
                except NoAckError:
                    entry["ack_after"] = None
                    entry["replies"] = []
                except ConnectionClosedError:
                    report["aborted"] = "liaison série perdue"
                    break
                report["sends"].append(entry)
                hub._check_dongle()  # noqa: SLF001
                if hub.dongle_ok is False:
                    report["aborted"] = "clé figée"
                    break
                await asyncio.sleep(pause)
            if report["aborted"]:
                break
    report["duration_s"] = round(time.monotonic() - started, 1)
    report["summary"] = summarize(report["sends"])
    return report


def summarize(sends: list[dict]) -> dict:
    groups: dict[str, list[int]] = {}
    silent: list[int] = []
    no_ack = 0
    for entry in sends:
        value = int(entry["data"][:2], 16) if entry["data"] != "-" else -1
        if entry["ack_after"] is None:
            no_ack += 1
        if not entry["replies"]:
            silent.append(value)
        for signature in set(entry["replies"]):
            groups.setdefault(signature, []).append(value)
    return {
        "sends": len(sends),
        "no_ack": no_ack,
        "answered": len(sends) - len(silent),
        "replies": {
            sig: {"count": len(vals), "first_byte": _ranges([v for v in vals if v >= 0]) or "-"}
            for sig, vals in sorted(groups.items(), key=lambda kv: -len(kv[1]))
        },
        "silent_first_byte": _ranges([v for v in silent if v >= 0]),
    }


def summary_markdown(report: dict) -> str:
    """Résumé lisible pour la notification persistante."""
    s = report["summary"]
    lines = [
        f"**{report['device']}**" + (f" — {report['note']}" if report["note"] else ""),
        f"Contrôle : {report['control']}",
        f"Envois : {s['sends']} (sans ACK : {s['no_ack']}), avec réponse : {s['answered']}, "
        f"durée : {report['duration_s']} s",
    ]
    if report["aborted"]:
        lines.append(f"**Interrompue : {report['aborted']}**")
    if s["replies"]:
        lines.append("Réponses (commande, données, octet envoyé) :")
        lines += [f"- `{sig}` × {g['count']} : {g['first_byte']}" for sig, g in s["replies"].items()]
    else:
        lines.append("Aucune réponse.")
    return "\n".join(lines)
