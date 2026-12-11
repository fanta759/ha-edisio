#!/usr/bin/env python3
"""Sonde READ_CUSTOM (0x23) : variantes de la requête de lecture des paramètres.

À placer dans le même dossier que edisio_sniffer.py (il en réutilise le code).
Arrêter le démon edisio de Jeedom avant de lancer.

Exemple :
  python edisio_probe.py PORT AB000002
  python edisio_probe.py PORT AB000001 --cids 01,00,02 --data-max 31

La commande envoyée est toujours READ_CUSTOM (0x23), jamais SAVE_CUSTOM (0x24)
ni DEL_ALL (0x18) : le script ne peut pas écrire de paramètres. Ce sont des essais
à l'aveugle : le format exact de la requête est inconnu et on ne peut pas garantir
ce que fait un module d'une trame qu'il ne comprend pas.

Chaque variante : cid (canal), mid (champ « modèle » de la trame, 16 = passerelle),
octet de données optionnel. Une interrogation de contrôle (QUERY_STATUS) est faite
d'abord : si le module n'y répond pas, les résultats seraient inexploitables.
"""
import argparse
import json
import time

import serial

from edisio_sniffer import CMD, Parser, build, decode

READ_CUSTOM = 0x23
QUERY_STATUS = 0x20
REPORT_STATUS = 0x21
REPORT_CUSTOM = 0x29


def hex_list(text):
    return [int(x, 16) for x in text.split(",") if x.strip()]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("port")
    ap.add_argument("pid", help="ID du module, 8 caractères hexadécimaux")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--cids", default="01,00",
                    help="valeurs de canal à essayer, en hexadécimal (défaut 01,00)")
    ap.add_argument("--mids", default="16",
                    help="valeurs du champ modèle à essayer (défaut 16)")
    ap.add_argument("--data-max", type=int, default=15,
                    help="essaie aussi un octet de données de 0 à cette valeur "
                         "(défaut 15, maximum 63)")
    ap.add_argument("--reply-wait", type=float, default=1.5,
                    help="attente d'une réponse après l'ACK (secondes)")
    ap.add_argument("--retries", type=int, default=3,
                    help="renvois si pas d'ACK du dongle")
    ap.add_argument("--settle", type=float, default=1.5)
    ap.add_argument("--all", action="store_true",
                    help="continuer après une réponse (sinon arrêt à la première)")
    ap.add_argument("--log", default="sonde.jsonl")
    ap.add_argument("--note", default="",
                    help="texte libre enregistré dans le journal (ex. \"avant minuterie\")")
    args = ap.parse_args()

    pid_hex = args.pid.replace("-", "").replace(" ", "").upper()
    if not 0 <= args.data_max <= 63:
        raise SystemExit("--data-max doit être compris entre 0 et 63")
    cids, mids = hex_list(args.cids), hex_list(args.mids)
    datas = [b""] + [bytes([v]) for v in range(args.data_max + 1)]
    variants = [(c, m, d) for c in cids for m in mids for d in datas]

    ser = serial.Serial(args.port, args.baud, bytesize=8, parity="N",
                        stopbits=1, timeout=0.2)
    parser = Parser()
    inbox = []
    log = open(args.log, "a", encoding="utf-8")

    def listen(seconds):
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
        for attempt in range(1, args.retries + 2):
            ser.write(frame)
            if listen(0.45):
                return attempt
        return 0

    def exchange(frame, label):
        """Envoie, attend l'ACK puis une éventuelle réponse du module."""
        del inbox[:]
        tries = send(frame)
        stop = time.time() + args.reply_wait
        while time.time() < stop:
            listen(0.1)
        mine = [d for d in inbox if d["pid"] == pid_hex]
        log.write(json.dumps({"t": time.time(), "note": args.note, "label": label,
                              "tx": frame.hex().upper(), "tries": tries,
                              "rx": mine}) + "\n")
        log.flush()
        return tries, mine

    def describe(frames):
        return "; ".join(f"{CMD.get(d['cmd'], '?')}({d['cmd']:02X}) DATA={d['data'] or '-'}"
                         for d in frames)

    try:
        time.sleep(args.settle)
        ser.reset_input_buffer()

        print("Contrôle : QUERY_STATUS ...")
        tries, got = exchange(build(pid_hex, cmd=QUERY_STATUS), "controle")
        if not any(d["cmd"] == REPORT_STATUS for d in got):
            print("  pas de REPORT_STATUS : vérifier le PID et la liaison, "
                  "résultats inexploitables. Arrêt.")
            return
        print(f"  OK (essais {tries}) : {describe(got)}")

        print(f"{len(variants)} variantes de READ_CUSTOM (0x23), "
              f"{args.reply_wait:.1f} s d'attente chacune")
        hits = []
        for i, (cid, mid, data) in enumerate(variants, 1):
            label = f"cid={cid:02X} mid={mid:02X} data={data.hex().upper() or '-'}"
            tries, got = exchange(build(pid_hex, cid=cid, mid=mid,
                                        cmd=READ_CUSTOM, data=data), label)
            if got:
                flag = "RÉPONSE PARAMÈTRES" if any(
                    d["cmd"] == REPORT_CUSTOM for d in got) else "réponse"
                print(f"[{i:3d}/{len(variants)}] {label} -> {flag}: {describe(got)}",
                      flush=True)
                hits.append((label, got))
                if not args.all:
                    break
            else:
                state = "ACK" if tries else "pas d'ACK"
                print(f"[{i:3d}/{len(variants)}] {label} -> {state}, aucune réponse",
                      flush=True)
            time.sleep(0.5)

        print(f"\nRéponses obtenues : {len(hits)}. Journal : {args.log}")
        for label, got in hits:
            print(f"  {label}: {describe(got)}")
    except KeyboardInterrupt:
        print("Interrompu : le journal contient les essais déjà faits.")
    finally:
        ser.close()
        log.close()


if __name__ == "__main__":
    main()
