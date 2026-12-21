"""Ouverture de la liaison série (dépendance optionnelle : pyserial-asyncio-fast)."""
from __future__ import annotations

import asyncio
import logging

_LOGGER = logging.getLogger(__name__)


async def open_serial(
    port: str, baudrate: int = 9600, *, pulse_lines: bool = False
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Ouvre la clé edisio (9600 bauds, 8N1) et renvoie (reader, writer).

    pulse_lines : abaisse puis relève DTR et RTS après l'ouverture. Tentative de relance d'une
    clé figée ; on ignore si ces lignes sont câblées sur la clé edisio (sans effet sinon).
    """
    try:
        import serial_asyncio_fast as serial_asyncio
    except ImportError:  # repli sur l'ancienne bibliothèque
        try:
            import serial_asyncio  # type: ignore[no-redef]
        except ImportError as err:
            raise ImportError(
                "installer pyserial-asyncio-fast : pip install 'pyedisio[serial]'"
            ) from err
    reader, writer = await serial_asyncio.open_serial_connection(url=port, baudrate=baudrate)
    if pulse_lines:
        await pulse_control_lines(writer)
    return reader, writer


async def pulse_control_lines(writer: asyncio.StreamWriter, duration: float = 0.2) -> bool:
    """Impulsion sur DTR et RTS ; renvoie False si le port ne le permet pas."""
    serial = getattr(getattr(writer, "transport", None), "serial", None)
    if serial is None:
        return False
    try:
        serial.dtr = False
        serial.rts = False
        await asyncio.sleep(duration)
        serial.dtr = True
        serial.rts = True
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("impulsion DTR/RTS impossible : %s", err)
        return False
    _LOGGER.debug("impulsion DTR/RTS envoyée")
    return True
