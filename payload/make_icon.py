#!/usr/bin/env python3
"""Disegna payload/icon0.png, l'icona 512x512 di PS5 Space Explorer nel menu
"Contenuti multimediali" della PS5. Serve Pillow; il PNG è già nel progetto,
quindi lo script va rilanciato solo per cambiare il disegno."""

import os

from PIL import Image, ImageDraw

S = 512
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon0.png")

img = Image.new("RGB", (S, S), (16, 22, 34))
d = ImageDraw.Draw(img)
# tre "dischi": barre di occupazione come nella Panoramica
bars = [(0.86, (37, 120, 236)), (0.52, (37, 120, 236)), (0.30, (37, 120, 236))]
x0, x1, h, gap, top = 76, S - 76, 58, 38, 118
for i, (frac, col) in enumerate(bars):
    y = top + i * (h + gap)
    d.rounded_rectangle((x0, y, x1, y + h), radius=h // 2, fill=(44, 54, 72))
    d.rounded_rectangle((x0, y, x0 + int((x1 - x0) * frac), y + h), radius=h // 2, fill=col)
# lente: "esplora"
cx, cy, r = 360, 390, 62
d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(238, 242, 248), width=22)
d.line((cx + 44, cy + 44, cx + 100, cy + 100), fill=(238, 242, 248), width=30)
img.save(OUT, optimize=True)
print("scritto", OUT, os.path.getsize(OUT), "byte")
