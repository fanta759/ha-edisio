"""Icône générique edisio pour Home Assistant : ampoule et ondes radio sur disque dégradé."""
# Usage : python scripts/draw_icon.py custom_components/ha_edisio/brand   (nécessite Pillow)
import math
import sys
from PIL import Image, ImageDraw, ImageFilter

S = 2048  # dessin en grand, réduit ensuite (anticrénelage)
NAVY = (9, 36, 56)
TEAL = (30, 128, 150)
LIGHT = (130, 214, 226)
WHITE = (255, 255, 255)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def draw(dark=False):
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # disque : dégradé diagonal bleu nuit → bleu-vert
    grad = Image.new("RGBA", (S, S))
    gp = grad.load()
    for y in range(S):
        for x in range(0, S, 1):
            t = min(1.0, max(0.0, (x * 0.35 + (S - y) * 0.65) / S))
            gp[x, y] = lerp(NAVY, TEAL, t) + (255,)
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, S - 1, S - 1), fill=255)
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    # ampoule (globe + culot), décalée en bas à gauche
    cx, cy, r = int(S * 0.38), int(S * 0.58), int(S * 0.16)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=WHITE)
    neck_top = cy + int(r * 0.70)
    d.polygon([(cx - int(r * 0.62), cy + int(r * 0.55)), (cx + int(r * 0.62), cy + int(r * 0.55)),
               (cx + int(r * 0.40), neck_top + int(r * 0.30)), (cx - int(r * 0.40), neck_top + int(r * 0.30))],
              fill=WHITE)
    w = int(r * 0.80)
    for i, yy in enumerate((neck_top + int(r * 0.42), neck_top + int(r * 0.70))):
        d.rounded_rectangle((cx - w // 2, yy, cx + w // 2, yy + int(r * 0.18)), radius=int(r * 0.09),
                            fill=LIGHT if not dark else WHITE)
    d.rounded_rectangle((cx - w // 3, neck_top + int(r * 0.96), cx + w // 3, neck_top + int(r * 1.12)),
                        radius=int(r * 0.08), fill=LIGHT if not dark else WHITE)
    # reflet sur le globe
    d.arc((cx - int(r * 0.62), cy - int(r * 0.62), cx + int(r * 0.62), cy + int(r * 0.62)),
          start=200, end=250, fill=LIGHT, width=int(r * 0.13))

    # ondes radio en haut à droite, centrées sur l'ampoule
    for k, rad in enumerate((0.26, 0.36, 0.46)):
        R = int(S * rad)
        width = int(S * 0.045)
        color = WHITE if k < 2 else LIGHT
        d.arc((cx - R, cy - R, cx + R, cy + R), start=-80, end=-10, fill=color, width=width)
        # extrémités arrondies
        for ang in (-80, -10):
            a = math.radians(ang)
            mx, my = cx + (R - width / 2) * math.cos(a), cy + (R - width / 2) * math.sin(a)
            d.ellipse((mx - width / 2, my - width / 2, mx + width / 2, my + width / 2), fill=color)
    # rognage au disque (les ondes ne débordent pas)
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def save(base, folder):
    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        base.resize((size, size), Image.LANCZOS).save(f"{folder}/{name}", optimize=True)


folder = sys.argv[1]
save(draw(), folder)
