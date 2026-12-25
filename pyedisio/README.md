# pyedisio

Client asyncio pour la clé USB **edisio** : boutons, modules d'éclairage on/off
(ED-LI-02) et variateurs (ED-LI-07). Écrit pour servir de base à une intégration
Home Assistant, mais utilisable seul.

Le protocole a été reconstitué à partir des plugins Jeedom (AGPL) et Vera (MIT),
puis **vérifié sur du matériel réel** ; aucun code n'a été copié. Les noms de
commande viennent du plugin Vera. Licence MIT (voir `LICENSE`).

## Installation et essai rapide

```bash
pip install -e '.[serial]'          # pyserial-asyncio-fast pour la liaison série
python -m pyedisio /dev/serial/by-id/usb-FTDI_... listen
python -m pyedisio PORT query AB000001
python -m pyedisio PORT on AB000002
python -m pyedisio PORT level AB000001 50        # 0 à 100 %
python -m pyedisio PORT brightness AB000001 128  # 0 à 255 (0 éteint)
```

Arrêter d'abord tout autre programme qui utilise la clé (démon edisio de Jeedom).

## Utilisation

```python
import asyncio
from pyedisio import EdisioClient, open_serial, ButtonEvent, ButtonHold, DimmerStatus

async def main():
    reader, writer = await open_serial("/dev/ttyUSB0")
    async with EdisioClient(reader, writer) as client:
        client.add_listener(print)                      # boutons et statuts
        await client.turn_on("AB000002")                # ED-LI-02
        await client.set_brightness("AB000001", 128)    # ED-LI-07
        print(await client.query_status("AB000001"))    # DimmerStatus(...)
        await asyncio.sleep(60)

asyncio.run(main())
```

Erreurs : `NoAckError` (le dongle n'acquitte pas), `NoReplyError` (le module ne
répond pas à l'interrogation), `ConnectionClosedError`.

## Ce qui est vérifié sur matériel

| Sujet | Constat |
|---|---|
| Trame | `6C7663 PID(4) CID MID BL RMAX RC CMD DATA 640D0A`, accusé du dongle `71680201` |
| Copies radio | chaque trame arrive en 2 à 4 exemplaires en moins de 100 ms → doublons éliminés (fenêtre 150 ms, RC ignoré) |
| Commandes | ON `01`, OFF `02`, DIM `04` + niveau (0-100), adressées à l'ID du module (TOGGLE `03` : effet non établi, voir plus bas) |
| Interrogation | QUERY_STATUS `20` → REPORT_STATUS `21` environ 0,4 s plus tard |
| ED-LI-07 (MID 02) | statut = état (`00` éteint, `02` allumé) + niveau mémorisé 0-100 ; un ON peut passer à 100 % (vu le 21/12/2026 depuis l'état éteint), utiliser DIM |
| ED-LI-02 (MID 06) | statut = 1 octet (`00` éteint, `01` allumé) |
| Boutons (MID 01), mode TOGGLE | appui court = TOGGLE sur le canal du bouton (canaux 7 et 8 testés sur un interrupteur à au moins 3 boutons) ; appui long = trames DIM_A (`07`) répétées |
| Boutons, mode on/off | bouton OFF = `02` puis `0A`, bouton ON = `01` puis `09` (`09`/`0A` pilotent un volet roulant, d'après l'utilisateur) ; appui long = `06` (OFF) ou `05` (ON) répétées |
| Appui long | une trame toutes les ~208 ms (jusqu'à 240 ms), aucune trame au relâchement → début et fin (`ButtonHold`) déduits d'un silence de 0,6 s |
| Batterie des boutons | `BL` vaut 28-30 sur la 1re trame, 24-26 sur les suivantes (charge) : dixièmes de volt, à confirmer ; utiliser `battery_is_reliable` |
| Variateur et ON | depuis l'état éteint, ON rétablit le dernier niveau ; déjà allumé, ON passe la luminosité à **100 %** |
| Niveaux | 64 pas internes : `pas = demandé×64//100`, `rapporté = pas×100//64` (202 mesures, aucun écart) |
| Minuterie | le module s'éteint seul et n'émet rien : interroger après le délai |
| ACK | arrive ~85 ms après l'envoi ; le 1er envoi qui suit une réception n'est jamais acquitté (202/202 au balayage) → renvoi automatique ; `tx_guard` impose un silence avant d'émettre (hypothèse : une commande émise juste après une réponse du module peut être perdue) |
| TOGGLE vers un module | **effet non établi** : état inchangé sur 19 essais où le module était allumé. Soit le TOGGLE est traité comme ON, soit la commande, émise juste après une réponse du module, est perdue. À départager par un TOGGLE envoyé plus de 2 s après toute réception. Non proposé par la bibliothèque |

## Limites connues

* Interrupteurs : carte à 8 canaux partagée par tous les modèles, 1 à 5 boutons utilisables
  (`SWITCH_LAYOUTS`) ; seuls les canaux 1, 3, 4, 6, 7, 8 gèrent le mode on/off (`mode2_role` :
  OFF sur 1, 4, 7 ; ON sur 3, 6, 8). Les canaux 2 et 5 gardent le comportement du mode TOGGLE même en
  mode on/off (appui court TOGGLE, appui long `07` répété). Le nombre de boutons ne se déduit pas des trames.
* Seuls les MID 01, 02 et 06 sont connus ; les autres statuts sont renvoyés bruts (`RawStatus`).
* Ne pas envoyer ON à un variateur déjà allumé (il passe à 100 %) : l'intégration doit
  tester l'état avant, et utiliser `set_level` / `set_brightness` pour changer le niveau.
* `DIM 0` allume au minimum et n'éteint pas : utiliser `turn_off`. `set_brightness(0)` éteint.
* Le module ne signale pas seul un changement fait par un interrupteur appairé :
  après un `ButtonEvent`, interroger les modules concernés environ 1 s plus tard.
* Appui long : le matériel n'émet rien au relâchement ; la fin est déduite d'un silence (`hold_timeout`, 0,6 s).
* Paramètres des modules : `read_custom()` envoie une lecture (`READ_CUSTOM`, expérimental,
  réponses non décodées) ; l'écriture (`SAVE_CUSTOM`) n'est jamais émise.
* Hors périmètre : décodage et écriture des paramètres des modules (minuterie,
  meshing, coupure du mode variateur), appairage, modules à plusieurs canaux,
  volets, capteurs. L'octet de batterie (`BL`) est conservé brut ; il n'est fiable que sur la 1re trame d'un appui court (`battery_is_reliable`).
* Le rôle de RMAX/RC (sauts radio, mode « meshing ») est une hypothèse non vérifiée.

## Tests

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests -v   # ou : pytest
```

Les tests utilisent les trames réelles capturées (`tests/samples.py`) et un faux
dongle ; aucun matériel n'est nécessaire.

## Outils de diagnostic (`tools/`)

Scripts autonomes utilisés pour mettre au point le protocole (démon Jeedom arrêté, `pyserial` requis) :

* `edisio_sniffer.py` : écoute, décodage des trames, interrogation et envoi de trames brutes ;
* `edisio_sweep.py` : balayage des niveaux 0-100 % d'un variateur ;
* `edisio_probe.py` : essais de variantes de la lecture des paramètres (commande `READ_CUSTOM`, lecture seule) ;
* `toggle_ack_test.py` : vérifie si une trame non acquittée est tout de même émise.
