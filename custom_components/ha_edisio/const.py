"""Constantes de l'intégration edisio (aucune dépendance à Home Assistant)."""

DOMAIN = "ha_edisio"
# domaine des versions 0.1.x jusqu'à 0.1.11 : sa configuration est reprise au premier démarrage
LEGACY_DOMAIN = "edisio"

CONF_PORT = "port"
CONF_DEVICES = "devices"
CONF_POLL_INTERVAL = "poll_interval"
CONF_PID = "pid"
CONF_KIND = "kind"
CONF_REMOVE = "remove"
CONF_BUTTONS = "buttons"
CONF_LINKS = "links"
CONF_DIMMING = "dimming"
CONF_TIMER = "timer"
CONF_AREA = "area"  # pièce choisie à l'ajout, appliquée une fois à la création de l'appareil

DEFAULT_POLL_INTERVAL = 60  # secondes
TX_GUARD = 0.3  # silence (s) imposé après une réception avant d'émettre une trame
ACK_TIMEOUT = 0.15  # attente (s) de l'accusé du dongle, qui arrive 85 à 100 ms après l'envoi
MIN_POLL_INTERVAL = 15  # 0 désactive l'interrogation périodique
MAX_POLL_INTERVAL = 3600

KIND_DIMMER = "dimmer"  # variateur (ED-LI-07, MID 0x02)
KIND_ON_OFF = "on_off"  # module on/off (ED-LI-02, MID 0x06)
KIND_SWITCH = "switch"  # interrupteur sans fil (boutons, MID 0x01)

LIGHT_KINDS = (KIND_DIMMER, KIND_ON_OFF)
# Minuterie réglée sur le module (minutes ; 0 : aucune). Constaté : « 2 min » ≈ 121 s.
TIMER_CHOICES = (0, 2, 5, 10, 30)
ALL_KINDS = (KIND_DIMMER, KIND_ON_OFF, KIND_SWITCH)

# Types d'événements des boutons ; l'attribut "action" précise le détail
# (toggle, on, off, hold, hold_up, hold_down).
EVENT_TOGGLE = "toggle"
EVENT_ON = "on"
EVENT_OFF = "off"
EVENT_HOLD_START = "hold_start"
EVENT_HOLD_END = "hold_end"
BUTTON_EVENT_TYPES = [EVENT_TOGGLE, EVENT_ON, EVENT_OFF, EVENT_HOLD_START, EVENT_HOLD_END]
