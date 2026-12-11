"""Ligne de commande : python -m pyedisio PORT {listen|query|on|off|level|brightness} ..."""
from __future__ import annotations

import argparse
import asyncio
import logging
import time

from .client import EdisioClient, EdisioError
from .transport import open_serial


async def _run(args: argparse.Namespace) -> None:
    reader, writer = await open_serial(args.port)
    async with EdisioClient(reader, writer) as client:
        try:
            if args.action == "listen":
                def show(event) -> None:
                    now = time.time()
                    stamp = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now * 1000) % 1000:03d}"
                    print(stamp, event, flush=True)

                client.add_listener(show)
                print("Écoute (Ctrl+C pour arrêter)")
                await asyncio.Event().wait()
            elif args.action == "query":
                print(await client.query_status(args.pid))
            elif args.action == "on":
                print("essais :", await client.turn_on(args.pid))
            elif args.action == "off":
                print("essais :", await client.turn_off(args.pid))
            elif args.action == "level":
                print("essais :", await client.set_level(args.pid, int(args.value)))
            elif args.action == "brightness":
                print("essais :", await client.set_brightness(args.pid, int(args.value)))
        except EdisioError as err:
            print(f"Erreur : {err}")


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m pyedisio", description=__doc__)
    ap.add_argument("port", help="ex. /dev/ttyUSB0 ou COM3")
    ap.add_argument("action", choices=["listen", "query", "on", "off", "level", "brightness"])
    ap.add_argument("pid", nargs="?", help="ID du module (8 caractères hexadécimaux)")
    ap.add_argument("value", nargs="?", help="niveau 0-100 (level) ou luminosité 0-255 (brightness)")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    if args.action != "listen" and not args.pid:
        ap.error("l'ID du module est requis pour cette action")
    if args.action in ("level", "brightness") and args.value is None:
        ap.error("une valeur est requise pour cette action")
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.WARNING)
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
