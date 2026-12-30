# edisio pour Home Assistant

Intégration personnalisée pour la clé USB **edisio** : micro-modules d'éclairage on/off et
variateurs, et boutons des interrupteurs sans fil. Elle s'appuie sur la bibliothèque
[`pyedisio`](pyedisio) (copiée dans `custom_components/ha_edisio/pyedisio`, car elle n'est
pas publiée sur PyPI).

> **État :** utilisée au quotidien avec un variateur ED-LI-07, un module on/off ED-LI-02 et
> des interrupteurs sans fil. Les autres modules edisio (volets, capteurs, chauffage) ne sont
> pas pris en charge faute de matériel pour les essayer. Domaine Home Assistant : `ha_edisio`.

## Installation

1. Arrêter tout autre programme qui utilise la clé (démon edisio de Jeedom).
2. Copier le dossier `custom_components/ha_edisio` dans le dossier `config/custom_components/`
   de Home Assistant, puis redémarrer. Avec HACS : *Dépôts personnalisés* →
   `https://github.com/fanta759/ha-edisio`, catégorie *Intégration*.
3. Brancher la clé sur la machine de Home Assistant (avec une machine virtuelle, transmettre
   le périphérique USB). Elle apparaît sous `/dev/serial/by-id/usb-FTDI_…`.
4. *Paramètres → Appareils et services → Ajouter une intégration → edisio*, puis choisir le port.

### Mise à jour depuis la version 0.1.11 ou antérieure (domaine `edisio`)

Le domaine est devenu `ha_edisio` en 0.2.0 (un autre projet utilise déjà `edisio`). La
configuration est reprise, sans rien ressaisir :

1. Faire une **sauvegarde** de Home Assistant (*Paramètres → Système → Sauvegardes*).
2. Mettre à jour avec HACS, puis vérifier que l'ancien dossier `config/custom_components/edisio`
   a disparu (le supprimer sinon) et redémarrer. L'ancienne intégration apparaît alors comme
   introuvable : c'est normal.
3. *Ajouter une intégration → edisio* → **Reprendre l'ancienne configuration**. Réglages,
   appareils, associations et entités sont repris : les identifiants des entités
   (`light.salon`…), leurs noms et leur historique sont conservés, et l'ancienne configuration
   est supprimée.
4. Seules les **actions** changent de nom : `edisio.refresh` devient `ha_edisio.refresh` (de même
   pour `probe_custom` et `stop_probe`) ; à corriger dans les automatisations et scripts qui
   les appellent.

## Ajouter des appareils

*edisio → Configurer → Ajouter un appareil*, puis :

* **Le détecter** : l'intégration écoute pendant 60 s ; appuyez sur le bouton **« R »** du module,
  ou sur un bouton de l'interrupteur. Seuls les appareils non configurés entendus **pendant
  l'écoute** sont proposés (si plusieurs l'ont été, on choisit). Le type est reconnu, il ne reste
  qu'à donner un nom.
* **Saisir son identifiant** (8 caractères hexadécimaux).

L'écran de l'appareil propose aussi une **pièce** (facultative) : elle est attribuée à l'appareil
à sa création, et se change ensuite comme d'habitude dans la page de l'appareil.

| Type | Modèles vus | Entités |
|---|---|---|
| Variateur | ED-LI-07 | `light` (luminosité) |
| Module on/off | ED-LI-02 | `light` (marche/arrêt) |
| Interrupteur sans fil | interrupteurs de 1 à 5 boutons | une entité `event` par bouton et une tension de pile (estimation, désactivée par défaut) |

### Interrupteurs : nombre de boutons

Tous les interrupteurs utilisent la même carte à 8 boutons ; le nombre de boutons réellement
utilisables **ne peut pas se déduire des trames**, il est donc demandé à l'ajout (et modifiable
ensuite : *Configurer → Modifier le nombre de boutons d'un interrupteur*). Les entités des boutons
sont créées d'emblée, avec leurs canaux :

| Boutons | Canaux | Boutons | Canaux |
|---|---|---|---|
| 1 | 5 | 4 | 1, 3, 7, 8 |
| 2 | 4, 6 | 5 | 1, 3, 5, 7, 8 |
| 3 | 2, 7, 8 | | |

Tous les canaux gèrent le mode TOGGLE. Seuls les canaux 1, 3, 4, 6, 7 et 8 gèrent le mode on/off :
les canaux **1, 4 et 7 envoient OFF**, les canaux **3, 6 et 8 envoient ON** ; les canaux 2 et 5
gardent le comportement du mode TOGGLE même en mode on/off (appui court = `toggle`, appui long =
`hold_start`/`hold_end` avec l'action `hold`). Chaque entité expose les attributs `channel` et `mode2_role` (`on`, `off`
ou `null`).

## Comportement

* **État des lumières** : les modules n'émettent rien seuls. L'état est relu toutes les
  60 s (réglable, *Configurer → Réglages*), environ 1 s après l'appui d'un bouton associé (voir
  ci-dessous), et 1 s après chaque commande.
* **Associer chaque bouton à ses lumières** (*Configurer → Associer les boutons d'un interrupteur
  à des lumières*) : après un appui sur un bouton, seules les lumières associées à ce bouton sont
  relues. **Un bouton sans association ne déclenche aucune relecture** (comportement par défaut
  depuis la 0.1.5). Cela réduit le trafic radio. On peut aussi **désactiver l'interrogation
  périodique** (valeur 0) : la clé est alors seulement contrôlée par une interrogation après
  15 min sans échange. Limite : un état changé autrement (minuterie du module, bouton sans
  association, télécommande non configurée) n'est alors plus vu.
  **Voir les associations** : la première fenêtre de cette option les résume pour tous les
  interrupteurs, et chaque entité bouton porte l'attribut `linked_lights`.
* **Relire l'état à la demande** : action `ha_edisio.refresh` (une ou plusieurs lumières ; la réponse
  indique pour chacune si l'état a été lu), ou `homeassistant.update_entity`.
* **Commandes vérifiées** : l'intégration relit l'état 1 s après chaque commande ; si le module ne
  l'a pas appliquée (allumage, extinction ou pas de luminosité différent), elle la renvoie, 2 fois au
  plus, puis affiche l'état réellement lu. Une trame n'est émise que 0,3 s après la dernière réception :
  des commandes émises juste après une réponse du module semblent parfois perdues (hypothèse).
  Limite : un changement fait à l'interrupteur dans la seconde qui suit une commande peut être
  écrasé par ce renvoi.
* **Variateur** : l'intégration n'envoie jamais ON à un variateur (un ON le fait passer à 100 % :
  constaté sur un variateur allumé, et le 21/12/2026 aussi depuis l'état éteint). Elle l'allume par une commande de niveau, au dernier niveau
  connu (mémorisé par le module) ou à la luminosité demandée : c'est plus rapide (aucune
  interrogation préalable) et sans risque de saut à 100 %. Si le niveau mémorisé est inconnu, elle
  vérifie l'état avant d'envoyer ON. Les 65 niveaux réels du module sont respectés (luminosité
  Home Assistant convertie en pas de 1/64).
* **Réglages d'une lumière** (*Configurer → Réglages d'une lumière*) : l'intégration ne peut pas
  modifier les réglages d'un module, mais on lui indique ceux faits sur le module ; l'entité est
  conservée.
  * **Mode variateur** : un variateur dont le mode variateur est coupé ignore les commandes de
    niveau. Décochez « Mode variateur actif » : il s'allume alors par ON, sans réglage de luminosité.
  * **Minuterie** (aucune, 2, 5, 10 ou 30 min) : après chaque allumage vu par l'intégration (commande
    depuis Home Assistant, bouton associé, lecture qui le trouve allumé), elle relit l'état à la fin
    du délai (+ 10 s) pour constater l'extinction ; si la lumière est encore allumée (minuterie
    relancée ?), elle relit jusqu'à 3 fois, une fois par minute. Un allumage par un bouton non
    associé n'est pas vu. Durée mesurée : « 2 min » ≈ 121 s ; les autres durées ne sont pas mesurées.
* **Réactivité** : l'état affiché change dès que vous cliquez, avant même l'envoi radio ; il est
  rétabli si la commande échoue. La clé accuse réception 85 à 100 ms après l'envoi.
* **Boutons** : l'événement a pour type `toggle`, `on`, `off`, `hold_start` ou `hold_end`, et
  pour attribut `action` (`toggle`, `on`, `off`, `hold`, `hold_up`, `hold_down`) selon le mode de
  l'interrupteur (TOGGLE sur tout bouton, ou un bouton ON et un autre OFF). Le matériel n'émet
  rien au relâchement : `hold_end` arrive 0,6 s après la dernière trame.
* **Non géré** : les trames « volet roulant » des interrupteurs (`09`/`0A`) sont ignorées ; les
  paramètres des modules (minuterie, meshing, coupure du mode variateur) ne sont pas accessibles
  (voir la sonde expérimentale plus bas).
* **Liaison perdue** (clé débranchée) : les lumières passent « indisponibles » et l'intégration
  se recharge toute seule.
* **Clé figée** : certaines clés cessent de répondre au bout d'un moment (plus aucun accusé de
  réception, port série toujours ouvert ; seul un débranchement les relance). Après 3 envois de
  suite sans accusé, l'intégration le signale : capteur *Clé USB* (problème) sur l'appareil
  « Clé USB edisio », alerte dans *Paramètres → Réparations*, lumières indisponibles. Elle tente
  alors une relance (réouverture du port avec impulsion DTR/RTS, efficacité non vérifiée), au plus
  une fois par 30 min. Le capteur peut déclencher une automatisation, par exemple couper puis
  rétablir l'alimentation du port USB.
* Un appui sur un canal **hors de la disposition choisie** (nombre de boutons mal indiqué) crée
  une entité supplémentaire, mais ce tout premier appui n'est pas rapporté : corrigez le nombre de boutons.
* **Supprimer** un appareil : depuis sa fiche (Supprimer l'appareil) ou *Configurer → Supprimer
  des appareils*.

## Tests

```bash
PYTHONPATH=tests python -m unittest discover -s tests                     # intégration
cd pyedisio && PYTHONPATH=src:tests python -m unittest discover -s tests   # bibliothèque
```
Aucune installation de Home Assistant n'est nécessaire (faux modules dans `tests/ha_stubs.py`).
`scripts/sync_pyedisio.sh` recopie `pyedisio/src/pyedisio` dans le composant : à relancer après
toute modification de la bibliothèque.

## Sonder les paramètres d'un module (expérimental)

Le format de la lecture des paramètres (`READ_CUSTOM`, 0x23) est inconnu : jusqu'ici, toutes les
variantes essayées ont reçu la même réponse `00 64`, quel que soit le réglage du module. L'action
`ha_edisio.probe_custom` balaie l'octet de données et regroupe les réponses identiques. **Lecture
seule** : la bibliothèque n'émet jamais `SAVE_CUSTOM` (0x24) ni `DEL_ALL` (0x18).

```yaml
action: ha_edisio.probe_custom
data:
  entity_id: light.salon
  data_length: 1      # 0 (sans données), 1 (octet balayé) ou 2 (octet balayé + second_byte fixe)
  data_from: 0
  data_to: 255
  repeats: 1          # envois par valeur (le module ne répond pas toujours)
  note: minuterie désactivée
```

La sonde tourne en arrière-plan (256 valeurs ≈ 8 min ; la réponse de l'action donne l'estimation).
Pendant ce temps, les relectures de l'intégration attendent ; les commandes restent possibles.
Le compte rendu arrive par une **notification**, dans le journal et dans un fichier
`edisio_probe_<date>.json` du dossier de configuration. `ha_edisio.stop_probe` l'arrête (compte rendu
partiel publié). La sonde s'interrompt si la clé se fige.

Méthode suggérée : sonder un module, changer **un seul** réglage (minuterie, meshing, mode
variateur), sonder de nouveau avec une autre note, puis comparer les réponses.

## Dépannage : journaux

Les messages de l'intégration portent le nom `custom_components.ha_edisio`.

1. **Voir les journaux** : *Paramètres → Système → Journaux*. Choisir « Home Assistant Core » dans
   le sélecteur, filtrer sur `edisio` ; « Afficher les journaux bruts » permet de tout copier.
   Par défaut, seuls les avertissements et les erreurs sont enregistrés.
2. **Activer le débogage** (trames reçues, envois, accusés de réception) : *Paramètres → Appareils et
   services → edisio → menu ⋮ → Activer la journalisation de débogage*, reproduire le problème, puis
   *Désactiver la journalisation de débogage* : un fichier de journal est téléchargé.
3. **Ou dans `configuration.yaml`** (redémarrage nécessaire) :
   ```yaml
   logger:
     default: warning
     logs:
       custom_components.ha_edisio: debug
   ```
4. **En ligne de commande** (HAOS, module *Terminal & SSH*) : `ha core logs | grep -i edisio`.

Les journaux de débogage contiennent les identifiants de vos appareils : masquez-les avant de les
publier dans un ticket.

## Provenance et licence

Le protocole a été reconstitué à partir de captures sur du matériel réel et de la lecture des
plugins [Jeedom](https://github.com/jeedom/plugin-edisio) (AGPL) et
Vera (EdisioGateway, MIT ; les noms de commandes en proviennent) ; aucun code n'en a
été copié.

Licence [MIT](LICENSE) © 2026 Fanta759.
