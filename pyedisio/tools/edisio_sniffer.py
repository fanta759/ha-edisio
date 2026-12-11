#!/usr/bin/env python3
"""Écoute et interrogation d'une clé USB edisio : décode les trames brutes.

Dépendance : pip install pyserial

Exemples :
  python edisio_sniffer.py COM3 listen --log capture.jsonl
  python edisio_sniffer.py /dev/ttyUSB0 query 0A1B2C3D --wait 5
  python edisio_sniffer.py /dev/ttyUSB0 raw "6C 76 63 ... 64 0D 0A"

Une seule application peut utiliser la clé à la fois : arrêter le démon
edisio de Jeedom avant de lancer ce script.

Format de trame (déduit des plugins Jeedom et Vera, à valider sur le matériel) :
  6C 76 63 | PID (4) | CID | MID | BL | RMAX | RC | CMD | DATA... | 64 0D 0A
"""
import argparse
import json
import sys
import time

import serial

HEADER = b"\x6c\x76\x63"
FOOTER = b"\x64\x0d\x0a"
ACK = b"\x71\x68\x02\x01"  # accusé de réception du dongle (d'après Vera)
DATA_START = 13  # en-tête (3) + PID (4) + CID, MID, BL, RMAX, RC, CMD (6)

CMD = {
    0x00: "NULL", 0x01: "ON", 0x02: "OFF", 0x03: "TOGGLE", 0x04: "DIM",
    0x05: "DIM_UP", 0x06: "DIM_DOWN", 0x07: "DIM_A", 0x08: "DIM_STOP",
    0x09: "SHUTTER_OPEN", 0x0A: "SHUTTER_CLOSE", 0x0B: "SHUTTER_STOP",
    0x0C: "RGB", 0x10: "SET_SHORT", 0x11: "SET_5S", 0x12: "SET_10S",
    0x16: "STUDY", 0x17: "DEL_BUTTON", 0x18: "DEL_ALL",
    0x19: "SET_TEMPERATURE", 0x1A: "DOOR_OPEN", 0x1B: "SHUTTER_CLOSE(v1.0?)",
    0x20: "QUERY_STATUS", 0x21: "REPORT_STATUS", 0x23: "READ_CUSTOM",
    0x24: "SAVE_CUSTOM", 0x29: "REPORT_CUSTOM", 0x2C: "SET_SHORT_DIMMER",
    0x2F: "SET_SHORT_SENSOR",
}

MODEL = {
    0x01: "BUTTON (8 canaux)", 0x07: "EMS-100 mouvement",
    0x08: "ETS-100 température", 0x09: "EDS-100 porte",
    0x0B: "ED-LI-01", 0x0C: "ED-TH-03 fil pilote", 0x0D: "ED-SH-01 volet",
    0x0E: "ED-TH-01 thermostat", 0x0F: "ED-TH-02", 0x10: "EMR-2000",
    0x11: "EMV-400", 0x12: "EDR-D4", 0x13: "EDR-B4", 0x14: "EMSD-300A",
    0x15: "EMSD-300", 0x16: "GATEWAY", 0x17: "EMM-230", 0x18: "EMM-100",
}


class Parser:
    """Découpe le flux série en trames ; les octets hors trame sont conservés."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            start = self.buf.find(HEADER)
            ack = self.buf.find(ACK)
            if ack >= 0 and (start < 0 or ack < start):
                if ack > 0:
                    out.append(("junk", bytes(self.buf[:ack])))
                out.append(("ack", ACK))
                del self.buf[: ack + len(ACK)]
                continue
            if start < 0:
                if len(self.buf) > 3:  # garder un début d'en-tête ou d'ACK possible
                    out.append(("junk", bytes(self.buf[:-3])))
                    del self.buf[:-3]
                break
            if start > 0:
                out.append(("junk", bytes(self.buf[:start])))
                del self.buf[:start]
            end = self.buf.find(FOOTER, DATA_START)
            if end < 0:
                if len(self.buf) > 80:  # pas de fin de trame : resynchroniser
                    out.append(("junk", bytes(self.buf[:3])))
                    del self.buf[:3]
                    continue
                break
            out.append(("frame", bytes(self.buf[: end + 3])))
            del self.buf[: end + 3]
        return out

    def flush(self):
        """Vide le tampon (appelé quand la ligne est restée silencieuse)."""
        out = [("junk", bytes(self.buf))] if self.buf else []
        self.buf.clear()
        return out


def decode(frame):
    return {
        "pid": frame[3:7].hex().upper(),
        "cid": frame[7],
        "mid": frame[8],
        "bl": frame[9],
        "rmax": frame[10],
        "rc": frame[11],
        "cmd": frame[12],
        "data": frame[DATA_START:-3].hex().upper(),
    }


def build(pid_hex, cid=0x01, mid=0x16, cmd=0x20, data=b"", bl=0x21, rmax=0x05):
    """Valeurs par défaut reprises du plugin Vera (BL=0 fait bipper le récepteur)."""
    pid = bytes.fromhex(pid_hex.replace("-", "").replace(" ", ""))
    if len(pid) != 4:
        raise ValueError("le PID doit faire 4 octets (8 caractères hexadécimaux)")
    return HEADER + pid + bytes([cid, mid, bl, rmax, 0x00, cmd]) + data + FOOTER


def describe(d):
    return (
        f"PID={d['pid']} CID={d['cid']:02X} "
        f"MID={d['mid']:02X} ({MODEL.get(d['mid'], '?')}) BL={d['bl']} "
        f"RMAX={d['rmax']} RC={d['rc']} "
        f"CMD={d['cmd']:02X} ({CMD.get(d['cmd'], '?')}) DATA={d['data'] or '-'}"
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("port", help="ex. COM3 ou /dev/ttyUSB0")
    ap.add_argument("action", choices=["listen", "query", "raw"], nargs="?",
                    default="listen")
    ap.add_argument("arg", nargs="?", help="PID (query) ou trame hexadécimale (raw)")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--log", help="fichier JSONL où enregistrer toutes les trames")
    ap.add_argument("--wait", type=float, help="durée d'écoute en secondes")
    ap.add_argument("--settle", type=float, default=1.5,
                    help="pause après ouverture du port avant d'émettre (défaut 1,5 s)")
    ap.add_argument("--retries", type=int, default=2,
                    help="renvois si aucun ACK du dongle (défaut 2 ; mettre 0 pour "
                         "une commande TOGGLE)")
    args = ap.parse_args()

    to_send = None
    if args.action == "query":
        to_send = build(args.arg, cmd=0x20)
    elif args.action == "raw":
        to_send = bytes.fromhex(args.arg.replace("-", "").replace(" ", ""))
    if args.action != "listen" and not args.arg:
        sys.exit("argument manquant (PID ou trame hexadécimale)")

    log = open(args.log, "a", encoding="utf-8") if args.log else None

    def record(direction, raw, extra=None):
        now = time.time()
        stamp = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now * 1000) % 1000:03d}"
        text = f"{stamp} {direction} {raw.hex(' ').upper()}"
        if extra:
            text += "\n    " + describe(extra)
        print(text, flush=True)
        if log:
            entry = {"t": now, "dir": direction, "raw": raw.hex().upper()}
            if extra:
                entry.update(extra)
            log.write(json.dumps(entry) + "\n")
            log.flush()

    ser = serial.Serial(args.port, args.baud, bytesize=8, parity="N",
                        stopbits=1, timeout=0.2)
    parser = Parser()
    print(f"Écoute sur {args.port} à {args.baud} bauds (Ctrl+C pour arrêter)")

    def handle(items):
        acked = False
        for kind, raw in items:
            if kind == "frame":
                record("RX", raw, decode(raw) if len(raw) >= 16 else None)
            elif kind == "ack":
                record("ACK", raw)  # accusé de réception du dongle
                acked = True
            else:
                record("??", raw)  # octets inconnus hors trame
        return acked

    def pump(seconds):
        """Lit la ligne pendant `seconds` ; renvoie True si un ACK a été vu."""
        acked = False
        stop = time.time() + seconds
        while time.time() < stop:
            chunk = ser.read(ser.in_waiting or 1)
            items = parser.feed(chunk) if chunk else parser.flush()
            if handle(items):
                acked = True
        return acked

    try:
        if to_send:
            # Ouvrir le port peut réinitialiser l'adaptateur série : on laisse
            # le dongle se stabiliser avant d'émettre (hypothèse à valider).
            time.sleep(args.settle)
            ser.reset_input_buffer()
            for attempt in range(args.retries + 1):
                ser.write(to_send)
                record("TX", to_send, decode(to_send)
                       if to_send.startswith(HEADER) and len(to_send) >= 16 else None)
                if pump(0.4):
                    break
                print("  pas d'ACK du dongle" +
                      (", nouvel essai" if attempt < args.retries else ""), flush=True)
        total = args.wait if args.wait else (None if args.action == "listen" else 5)
        if total is None:
            while True:
                pump(1)
        else:
            pump(total)
    except KeyboardInterrupt:
        pass
    finally:
        ser.close()
        if log:
            log.close()


if __name__ == "__main__":
    main()
