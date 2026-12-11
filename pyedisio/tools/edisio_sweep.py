#!/usr/bin/env python3
"""Balayage des niveaux d'un variateur edisio : commande DIM puis interrogation.

À placer dans le même dossier que edisio_sniffer.py (il en réutilise le code).
Arrêter le démon edisio de Jeedom avant de lancer.

Exemples :
  python edisio_sweep.py PORT AB000001 --order up --out balayage_up.csv
  python edisio_sweep.py PORT AB000001 --order shuffle --out balayage_shuffle.csv

Pour chaque niveau demandé (0 à 100 par défaut) : envoi de la commande DIM
(trame au format Jeedom/Vera, adressée au module), renvoi tant que le dongle
n'acquitte pas, puis QUERY_STATUS et lecture de REPORT_STATUS
(octet 1 = état, octet 2 = niveau). Durée : environ 5 à 8 minutes.
"""
import argparse
import csv
import random
import time

import serial

from edisio_sniffer import ACK, FOOTER, HEADER, Parser, build, decode


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("port")
    ap.add_argument("pid", help="ID du module, 8 caractères hexadécimaux")
    ap.add_argument("--out", default="balayage.csv")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--stop", type=int, default=100)
    ap.add_argument("--step", type=int, default=1)
    ap.add_argument("--order", choices=["up", "down", "shuffle"], default="up",
                    help="ordre de parcours (up, down ou shuffle) pour repérer "
                         "une dépendance au niveau précédent")
    ap.add_argument("--pause", type=float, default=0.8,
                    help="pause entre deux niveaux (secondes)")
    ap.add_argument("--settle", type=float, default=1.5)
    ap.add_argument("--retries", type=int, default=3,
                    help="renvois si pas d'ACK (commande comme interrogation)")
    args = ap.parse_args()

    pid_hex = args.pid.replace("-", "").replace(" ", "").upper()
    levels = list(range(args.start, args.stop + 1, args.step))
    if args.order == "down":
        levels.reverse()
    elif args.order == "shuffle":
        random.Random(1).shuffle(levels)
    if any(not 0 <= v <= 100 for v in levels):
        raise SystemExit("les niveaux doivent être compris entre 0 et 100")

    ser = serial.Serial(args.port, args.baud, bytesize=8, parity="N",
                        stopbits=1, timeout=0.2)
    parser = Parser()
    inbox = []  # trames reçues pas encore consommées

    def listen(seconds):
        """Lit la ligne ; range les trames dans inbox ; renvoie True si ACK vu."""
        acked = False
        stop = time.time() + seconds
        while time.time() < stop:
            chunk = ser.read(ser.in_waiting or 1)
            for kind, raw in (parser.feed(chunk) if chunk else parser.flush()):
                if kind == "ack":
                    acked = True
                elif kind == "frame" and len(raw) >= 16:
                    inbox.append(decode(raw))
        return acked

    def send(frame):
        """Envoie jusqu'à l'ACK ; renvoie le nombre d'essais (0 = jamais acquitté)."""
        for attempt in range(1, args.retries + 2):
            ser.write(frame)
            if listen(0.45):
                return attempt
        return 0

    def query():
        """QUERY_STATUS ; renvoie (essais, état, niveau) ou (essais, None, None)."""
        frame = build(pid_hex, cmd=0x20)
        for _ in range(args.retries + 1):
            del inbox[:]
            tries = send(frame)
            if not tries:
                continue
            stop = time.time() + 1.5
            while time.time() < stop:
                for d in inbox:
                    if d["pid"] == pid_hex and d["cmd"] == 0x21 and len(d["data"]) >= 4:
                        return tries, int(d["data"][0:2], 16), int(d["data"][2:4], 16)
                listen(0.1)
        return 0, None, None

    time.sleep(args.settle)
    ser.reset_input_buffer()
    print(f"{len(levels)} niveaux, ordre {args.order}, sortie {args.out}")

    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["demande", "etat", "niveau_rapporte",
                         "essais_commande", "essais_requete"])
        try:
            for level in levels:
                cmd_frame = (HEADER + bytes.fromhex(pid_hex)
                             + bytes([0x01, 0x01, 0x1E, 0x01, 0x00, 0x04, level])
                             + FOOTER)
                tries_cmd = send(cmd_frame)
                time.sleep(0.3)
                tries_q, etat, rapporte = query()
                writer.writerow([level,
                                 "" if etat is None else etat,
                                 "" if rapporte is None else rapporte,
                                 tries_cmd, tries_q])
                fh.flush()
                print(f"demandé {level:3d} -> état {etat} niveau {rapporte} "
                      f"(essais cmd {tries_cmd}, req {tries_q})", flush=True)
                time.sleep(args.pause)
        except KeyboardInterrupt:
            print("Interrompu : les lignes déjà écrites sont conservées.")
        finally:
            ser.close()


if __name__ == "__main__":
    main()
