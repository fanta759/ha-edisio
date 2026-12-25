"""Format des trames edisio.

Une trame fait 16 octets au minimum :

    6C 76 63 | PID (4) | CID | MID | BL | RMAX | RC | CMD | DATA... | 64 0D 0A

* PID  : identifiant de l'appareil (4 octets, noté en 8 caractères hexadécimaux) ;
* CID  : canal (numéro de bouton, ou canal du module) ;
* MID  : type de module (0x01 bouton, 0x02 variateur ED-LI-07, 0x06 module on/off
         ED-LI-02, 0x16 « passerelle » dans les requêtes du dongle) ;
* BL   : niveau de batterie brut (non interprété) ;
* RMAX / RC : sauts autorisés / compteur de sauts (hypothèse non vérifiée, liée
         au mode « meshing »). Ils sont conservés mais ignorés pour les doublons ;
* CMD  : commande ; DATA : données de longueur variable.

Après chaque trame émise, le dongle répond par l'accusé de réception 71 68 02 01.

Les noms de commande viennent du plugin Vera (licence MIT) ; le format a été
vérifié sur du matériel réel (voir les trames de test).
"""
from __future__ import annotations

import enum
from dataclasses import dataclass

HEADER = b"\x6c\x76\x63"
FOOTER = b"\x64\x0d\x0a"
ACK_BYTES = b"\x71\x68\x02\x01"

MIN_FRAME_LENGTH = 16
DATA_OFFSET = 13  # en-tête (3) + PID (4) + CID, MID, BL, RMAX, RC, CMD (6)
MAX_FRAME_LENGTH = 80  # au-delà sans fin de trame : resynchronisation

GATEWAY_MID = 0x16
BUTTON_MID = 0x01


class Command(enum.IntEnum):
    """Commandes utilisées ou observées (vérifiées sur matériel)."""

    ON = 0x01
    OFF = 0x02
    TOGGLE = 0x03
    DIM = 0x04
    DIM_UP = 0x05  # appui long sur le bouton ON (interrupteur en mode on/off)
    DIM_DOWN = 0x06  # appui long sur le bouton OFF (mode on/off)
    DIM_A = 0x07  # appui long (interrupteur en mode TOGGLE)
    SHUTTER_OPEN = 0x09  # trame qui suit ON, émise par un interrupteur (mode on/off)
    SHUTTER_CLOSE = 0x0A  # trame qui suit OFF, émise par un interrupteur (mode on/off)
    QUERY_STATUS = 0x20
    REPORT_STATUS = 0x21
    READ_CUSTOM = 0x23  # lecture des paramètres d'un module (format de la requête inconnu)
    REPORT_CUSTOM = 0x29  # réponse à READ_CUSTOM (contenu non décodé)
    # SAVE_CUSTOM (0x24) et DEL_ALL (0x18) ne sont volontairement pas définis : jamais émis.


class ProtocolError(ValueError):
    """Trame invalide."""


def normalize_pid(pid: str) -> str:
    """Normalise un PID : majuscules, sans tirets ni espaces, 8 caractères hexadécimaux."""
    cleaned = pid.replace("-", "").replace(" ", "").upper()
    if len(cleaned) != 8 or any(c not in "0123456789ABCDEF" for c in cleaned):
        raise ValueError(f"PID invalide : {pid!r} (8 caractères hexadécimaux attendus)")
    return cleaned


@dataclass(frozen=True)
class Frame:
    pid: str
    cid: int
    mid: int
    bl: int
    rmax: int
    rc: int
    cmd: int
    data: bytes = b""

    def __post_init__(self) -> None:
        object.__setattr__(self, "pid", normalize_pid(self.pid))
        object.__setattr__(self, "data", bytes(self.data))
        for name in ("cid", "mid", "bl", "rmax", "rc", "cmd"):
            value = getattr(self, name)
            if not 0 <= value <= 0xFF:
                raise ValueError(f"{name} hors limites : {value}")

    @property
    def key(self) -> tuple:
        """Clé d'identité pour les doublons (RC, BL et RMAX ignorés)."""
        return (self.pid, self.cid, self.mid, self.cmd, self.data)

    def to_bytes(self) -> bytes:
        return (
            HEADER
            + bytes.fromhex(self.pid)
            + bytes([self.cid, self.mid, self.bl, self.rmax, self.rc, self.cmd])
            + self.data
            + FOOTER
        )

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Frame":
        if (
            len(raw) < MIN_FRAME_LENGTH
            or not raw.startswith(HEADER)
            or not raw.endswith(FOOTER)
        ):
            raise ProtocolError(f"trame invalide : {raw.hex().upper()}")
        return cls(
            pid=raw[3:7].hex().upper(),
            cid=raw[7],
            mid=raw[8],
            bl=raw[9],
            rmax=raw[10],
            rc=raw[11],
            cmd=raw[12],
            data=raw[DATA_OFFSET:-3],
        )

    def __str__(self) -> str:
        return (
            f"PID={self.pid} CID={self.cid:02X} MID={self.mid:02X} BL={self.bl} "
            f"RMAX={self.rmax} RC={self.rc} CMD={self.cmd:02X} "
            f"DATA={self.data.hex().upper() or '-'}"
        )


def command_frame(pid: str, cmd: int, *, channel: int = 1, data: bytes = b"") -> Frame:
    """Commande vers un module, au format qui fonctionne sur ED-LI-02 et ED-LI-07.

    La trame imite un bouton (MID 0x01) et est adressée à l'ID du module lui-même.
    """
    return Frame(pid, channel, BUTTON_MID, 0x1E, 0x01, 0x00, int(cmd), data)


def query_frame(pid: str, *, channel: int = 1) -> Frame:
    """Interrogation d'état (QUERY_STATUS), émise comme la passerelle (MID 0x16)."""
    return Frame(pid, channel, GATEWAY_MID, 0x21, 0x05, 0x00, int(Command.QUERY_STATUS))


def read_custom_frame(pid: str, data: bytes, *, channel: int = 1) -> Frame:
    """Lecture des paramètres (READ_CUSTOM), émise comme une interrogation de la passerelle.

    Lecture seule : la commande est toujours 0x23. Le format attendu des données est inconnu ;
    sans octet de données, aucun module n'a répondu.
    """
    if not 0 <= len(data) <= 4:
        raise ValueError("READ_CUSTOM : 0 à 4 octets de données")
    return Frame(pid, channel, GATEWAY_MID, 0x21, 0x05, 0x00, int(Command.READ_CUSTOM), bytes(data))


@dataclass(frozen=True)
class Ack:
    """Accusé de réception du dongle (71 68 02 01)."""


@dataclass(frozen=True)
class Junk:
    """Octets reçus hors trame."""

    data: bytes


class FrameParser:
    """Découpe un flux d'octets en trames, accusés de réception et octets inconnus."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[Frame | Ack | Junk]:
        buf = self._buffer
        buf += data
        out: list[Frame | Ack | Junk] = []
        while True:
            start = buf.find(HEADER)
            ack = buf.find(ACK_BYTES)
            if ack >= 0 and (start < 0 or ack < start):
                if ack:
                    out.append(Junk(bytes(buf[:ack])))
                out.append(Ack())
                del buf[: ack + len(ACK_BYTES)]
                continue
            if start < 0:
                keep = len(ACK_BYTES) - 1  # début d'ACK ou d'en-tête possiblement coupé
                if len(buf) > keep:
                    out.append(Junk(bytes(buf[:-keep])))
                    del buf[:-keep]
                break
            if start > 0:
                out.append(Junk(bytes(buf[:start])))
                del buf[:start]
            end = buf.find(FOOTER, DATA_OFFSET)
            if end < 0:
                if len(buf) > MAX_FRAME_LENGTH:  # pas de fin de trame : resynchroniser
                    out.append(Junk(bytes(buf[: len(HEADER)])))
                    del buf[: len(HEADER)]
                    continue
                break
            if end + len(FOOTER) > MAX_FRAME_LENGTH:  # trame trop longue : en-tête isolé
                out.append(Junk(bytes(buf[: len(HEADER)])))
                del buf[: len(HEADER)]
                continue
            raw = bytes(buf[: end + len(FOOTER)])
            del buf[: end + len(FOOTER)]
            out.append(Frame.from_bytes(raw))
        return out

    def flush(self) -> list[Junk]:
        """Vide le tampon (à appeler quand la ligne est restée silencieuse)."""
        if not self._buffer:
            return []
        junk = Junk(bytes(self._buffer))
        self._buffer.clear()
        return [junk]
