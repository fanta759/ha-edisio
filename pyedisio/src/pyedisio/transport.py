"""Ouverture de la liaison série (dépendance optionnelle : pyserial-asyncio-fast)."""
from __future__ import annotations

import asyncio


async def open_serial(
    port: str, baudrate: int = 9600
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Ouvre la clé edisio (9600 bauds, 8N1) et renvoie (reader, writer)."""
    try:
        import serial_asyncio_fast as serial_asyncio
    except ImportError:  # repli sur l'ancienne bibliothèque
        try:
            import serial_asyncio  # type: ignore[no-redef]
        except ImportError as err:
            raise ImportError(
                "installer pyserial-asyncio-fast : pip install 'pyedisio[serial]'"
            ) from err
    return await serial_asyncio.open_serial_connection(url=port, baudrate=baudrate)
