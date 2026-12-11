#!/usr/bin/env python3
"""Un TOGGLE non acquitté par le dongle est-il tout de même émis ?

Pour chaque essai : interrogation de l'état, envoi d'un TOGGLE, puis nouvelle
interrogation. On compare l'état avant/après.

Passe 1, un seul envoi (--retries 0, défaut) :
  * sans ACK et état inchangé -> la trame n'est pas partie (ou n'est pas comprise) ;
  * sans ACK et état changé   -> la trame est partie malgré tout : ne jamais renvoyer.

Passe 2, avec renvois (--retries 2 --ack-wait 0.3), seule façon de trancher si la
passe 1 n'a obtenu aucun ACK : on compte les bascules par essai.
  * essais acquittés dès le 1er envoi : l'état doit changer (contrôle : TOGGLE accepté) ;
  * essais acquittés au 2e envoi ou plus : si l'état change une seule fois, le 1er
    envoi n'était pas parti (renvoi sûr) ; s'il ne change pas, double bascule.

À lancer sur un module on/off (ED-LI-02) dont on accepte que la lumière clignote.
Démon Jeedom arrêté. Exemples :

    python tools/toggle_ack_test.py /dev/ttyUSB0 AB000002 --trials 20
    python tools/toggle_ack_test.py /dev/ttyUSB0 AB000002 --trials 20 --retries 2 --ack-wait 0.3
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import csv
import time

from pyedisio import EdisioClient, EdisioError, NoAckError, open_serial
from pyedisio.protocol import Command, command_frame


async def read_state(client, pid):
    try:
        status = await client.query_status(pid)
    except EdisioError:
        return None
    return getattr(status, "is_on", None)


async def run(args, opener=open_serial):
    reader, writer = await opener(args.port)
    rows = []
    # ack_timeout long : un ACK tardif est compté, et son retard mesuré
    async with EdisioClient(reader, writer, ack_timeout=args.ack_wait) as client:
        for trial in range(1, args.trials + 1):
            before = await read_state(client, args.pid)
            frame = command_frame(args.pid, Command.TOGGLE)
            started = time.monotonic()
            try:
                attempts = await client.send_frame(frame, retries=args.retries)
                acked, delay = True, time.monotonic() - started
            except NoAckError:
                attempts, acked, delay = args.retries + 1, False, None
            await asyncio.sleep(args.settle)
            after = await read_state(client, args.pid)
            changed = None if before is None or after is None else before != after
            rows.append({"essai": trial, "avant": before, "ack": acked, "envois": attempts,
                         "delai_ack_s": "" if delay is None else round(delay, 3),
                         "apres": after, "etat_change": changed})
            print(f"{trial:2d}: avant={before} ack={'oui' if acked else 'NON'} envois={attempts}"
                  f"{'' if delay is None else f' ({delay * 1000:.0f} ms)'} "
                  f"après={after} changé={changed}", flush=True)
            await asyncio.sleep(args.pause)

    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer_csv = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer_csv.writeheader()
        writer_csv.writerows(rows)

    valid = [r for r in rows if r["etat_change"] is not None]
    print(f"\nEssais exploitables : {len(valid)} sur {len(rows)}")
    if args.retries == 0:
        summarize_single(valid)
    else:
        summarize_with_retries(valid)
    print(f"Détail : {args.out}")


def summarize_single(valid):
    with_ack = [r for r in valid if r["ack"]]
    no_ack = [r for r in valid if not r["ack"]]
    print(f"Avec ACK : {len(with_ack)}, état changé : {sum(r['etat_change'] for r in with_ack)}")
    print(f"Sans ACK : {len(no_ack)}, état changé : {sum(r['etat_change'] for r in no_ack)}")
    if not no_ack:
        print("Aucun TOGGLE sans ACK : essai non concluant, relancer avec plus d'essais.")
        return
    changed = sum(r["etat_change"] for r in no_ack)
    if not with_ack:
        print("ATTENTION : aucun ACK sur tous les essais, donc aucun contrôle que ce TOGGLE est "
              "accepté par le module. Un état inchangé ne prouve pas que l'envoi n'est pas parti "
              "pour une autre raison : relancer avec --retries 2 --ack-wait 0.3.")
    elif changed == 0:
        print("=> un TOGGLE sans ACK n'est PAS émis : le renvoyer est sûr.")
    elif changed == len(no_ack):
        print("=> un TOGGLE sans ACK est émis quand même : ne JAMAIS le renvoyer.")
    else:
        print("=> comportement mixte : aucune règle sûre pour renvoyer un TOGGLE.")


def summarize_with_retries(valid):
    by_attempts = collections.defaultdict(list)
    for r in valid:
        by_attempts[r["envois"] if r["ack"] else "sans ACK"].append(r)
    for key in sorted(by_attempts, key=str):
        group = by_attempts[key]
        print(f"Acquittés à l'envoi n°{key} : {len(group)}, état changé : "
              f"{sum(r['etat_change'] for r in group)}" if key != "sans ACK" else
              f"Jamais acquittés : {len(group)}, état changé : {sum(r['etat_change'] for r in group)}")
    first = by_attempts.get(1, [])
    later = [r for k, g in by_attempts.items() if k not in (1, "sans ACK") for r in g]
    if later:
        changed = sum(r["etat_change"] for r in later)
        if changed == len(later):
            print("=> état changé une seule fois quand l'ACK n'arrive qu'au 2e envoi ou plus : "
                  "l'envoi sans ACK n'est pas parti, le renvoi est sûr.")
        elif changed == 0 and first and all(r["etat_change"] for r in first):
            print("=> double bascule prouvée (TOGGLE accepté quand acquitté du 1er coup) : "
                  "l'envoi sans ACK est parti, ne JAMAIS renvoyer un TOGGLE.")
        elif changed == 0:
            print("=> aucun changement : soit le TOGGLE n'est pas accepté, soit double bascule. "
                  "Ne pas renvoyer par prudence.")
        else:
            print("=> comportement mixte : aucune règle sûre pour renvoyer un TOGGLE.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("port")
    ap.add_argument("pid", help="ID du module on/off (8 caractères hexadécimaux)")
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--ack-wait", type=float, default=1.0, help="attente maximale de l'ACK (s)")
    ap.add_argument("--retries", type=int, default=0, help="renvois si pas d'ACK (0 : un seul envoi)")
    ap.add_argument("--settle", type=float, default=1.0, help="pause avant la lecture de l'état final (s)")
    ap.add_argument("--pause", type=float, default=1.0, help="pause entre deux essais (s)")
    ap.add_argument("--out", default="toggle_ack.csv")
    args = ap.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
