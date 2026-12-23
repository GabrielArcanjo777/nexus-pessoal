"""Desenha a Fio, a letra do NEXUS.

A ideia: letra pesada, cortada por um fio fino que passa sempre na mesma altura.
Numa palavra os cortes se alinham e viram uma linha só, de ponta a ponta, como a
conversa que passa de uma IA para a outra.

Uso:
    pip install fonttools brotli shapely
    python scripts/gerar_fonte.py
"""
from __future__ import annotations

import math
import unicodedata
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from shapely.geometry import LinearRing, LineString, Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

SAIDA = Path(__file__).resolve().parents[1] / "agent" / "static" / "fonts" / "fio.woff2"
F = 74  # metade da grossura do traço
ESTREITA = 0.84  # largura das letras
ALTURA, CORTE = 208, 13  # onde o fio passa e metade da grossura dele
X, CAP = 460, 640  # altura do traço nas minúsculas e nas maiúsculas; a base fica em 0
LADO = 34


def arco(cx, cy, rx, ry, de, ate, passos=40):
    """Curva um pouco quadrada: enche mais o canto que uma elipse e segura o peso."""
    def esticar(v):
        return math.copysign(abs(v) ** 0.82, v)
    angulos = (math.radians(de + (ate - de) * i / passos) for i in range(passos + 1))
    return [(cx + rx * esticar(math.cos(a)), cy + ry * esticar(math.sin(a))) for a in angulos]


def L(*pontos):
    return list(pontos)


R = X / 2  # raio da pança das minúsculas
volta = arco(R, R, R, R, 0, 360)
#: letra -> (traços, largura)
G: dict[str, tuple[list, float]] = {
    "a": ([volta, L((X, X), (X, 0))], X),
    "b": ([volta, L((0, 700), (0, 0))], X),
    "c": ([arco(R, R, R, R, 48, 312)], X * .87),
    "d": ([volta, L((X, 700), (X, 0))], X),
    "e": ([L((0, R), (X, R)) + arco(R, R, R, R, 0, 318)], X),
    "f": ([L((110, 0), (110, 560)) + arco(240, 560, 130, 130, 180, 80), L((0, 430), (250, 430))], 262),
    "g": ([volta, L((X, X), (X, -30)) + arco(R, -30, R, 180, 0, -140)], X),
    "h": ([L((0, 700), (0, 0)), arco(200, 260, 200, 200, 180, 0) + L((400, 0))], 400),
    "i": ([L((0, X), (0, 0))], 0),
    "j": ([L((150, X), (150, -60)) + arco(20, -60, 130, 140, 0, -110)], 150),
    "k": ([L((0, 700), (0, 0)), L((0, 180), (330, X)), L((135, 295), (360, 0))], 360),
    "l": ([L((0, 700), (0, 0))], 0),
    "m": ([L((0, X), (0, 0)), arco(165, 295, 165, 165, 180, 0) + L((330, 0)), arco(495, 295, 165, 165, 180, 0) + L((660, 0))], 660),
    "n": ([L((0, X), (0, 0)), arco(200, 260, 200, 200, 180, 0) + L((400, 0))], 400),
    "o": ([volta], X),
    "p": ([volta, L((0, X), (0, -210))], X),
    "q": ([volta, L((X, X), (X, -210))], X),
    "r": ([L((0, X), (0, 0)), arco(200, 260, 200, 200, 180, 62)], 280),
    "s": ([arco(180, 345, 165, 115, 40, 270) + arco(180, 115, 175, 115, 90, -140)], 350),
    "t": ([L((110, 640), (110, 150)) + arco(250, 150, 140, 150, 180, 285), L((0, 430), (270, 430))], 285),
    "u": ([L((0, X), (0, 200)) + arco(200, 200, 200, 200, 180, 360), L((400, X), (400, 0))], 400),
    "v": ([L((0, X), (195, 0), (390, X))], 390),
    "w": ([L((0, X), (155, 0), (310, 400), (465, 0), (620, X))], 620),
    "x": ([L((0, X), (370, 0)), L((370, X), (0, 0))], 370),
    "y": ([L((0, X), (200, 20)), L((400, X), (110, -210))], 400),
    "z": ([L((0, X), (350, X), (0, 0), (360, 0))], 360),
    "A": ([L((0, 0), (255, CAP), (510, 0)), L((92, 215), (418, 215))], 510),
    "B": ([L((0, 0), (0, CAP), (230, CAP)) + arco(230, 485, 155, 155, 90, -90) + L((0, 330)), L((0, 330), (250, 330)) + arco(250, 165, 175, 165, 90, -90) + L((0, 0))], 425),
    "C": ([arco(300, 320, 300, 320, 50, 310)], 510),
    "D": ([L((0, 0), (0, CAP), (180, CAP)) + arco(180, 320, 320, 320, 90, -90) + L((0, 0))], 500),
    "E": ([L((400, CAP), (0, CAP), (0, 0), (410, 0)), L((0, 325), (340, 325))], 410),
    "F": ([L((400, CAP), (0, CAP), (0, 0)), L((0, 320), (330, 320))], 400),
    "G": ([arco(300, 320, 300, 320, 50, 360) + L((340, 320))], 600),
    "H": ([L((0, 0), (0, CAP)), L((450, 0), (450, CAP)), L((0, 325), (450, 325))], 450),
    "I": ([L((0, 0), (0, CAP))], 0),
    "J": ([L((300, CAP), (300, 170)) + arco(150, 170, 150, 170, 0, -170)], 300),
    "K": ([L((0, 0), (0, CAP)), L((0, 235), (400, CAP)), L((150, 385), (430, 0))], 430),
    "L": ([L((0, CAP), (0, 0), (380, 0))], 380),
    "M": ([L((0, 0), (0, CAP), (290, 170), (580, CAP), (580, 0))], 580),
    "N": ([L((0, 0), (0, CAP), (460, 0), (460, CAP))], 460),
    "O": ([arco(310, 320, 310, 320, 0, 360)], 620),
    "P": ([L((0, 0), (0, CAP), (220, CAP)) + arco(220, 465, 180, 175, 90, -90) + L((0, 290))], 400),
    "Q": ([arco(310, 320, 310, 320, 0, 360), L((390, 200), (610, -40))], 620),
    "R": ([L((0, 0), (0, CAP), (220, CAP)) + arco(220, 470, 175, 170, 90, -90) + L((0, 300)), L((220, 300), (410, 0))], 410),
    "S": ([arco(220, 482, 200, 158, 38, 270) + arco(220, 162, 215, 162, 90, -142)], 430),
    "T": ([L((0, CAP), (460, CAP)), L((230, CAP), (230, 0))], 460),
    "U": ([L((0, CAP), (0, 225)) + arco(225, 225, 225, 225, 180, 360) + L((450, CAP))], 450),
    "V": ([L((0, CAP), (250, 0), (500, CAP))], 500),
    "W": ([L((0, CAP), (180, 0), (375, 560), (570, 0), (750, CAP))], 750),
    "X": ([L((0, CAP), (460, 0)), L((460, CAP), (0, 0))], 460),
    "Y": ([L((0, CAP), (235, 300), (470, CAP)), L((235, 300), (235, 0))], 470),
    "Z": ([L((0, CAP), (440, CAP), (0, 0), (450, 0))], 450),
    "0": ([arco(225, 320, 225, 320, 0, 360)], 450),
    "1": ([L((0, 470), (190, CAP), (190, 0))], 190),
    "2": ([arco(200, 440, 200, 200, 165, -25) + L((0, 0), (420, 0))], 420),
    "3": ([arco(190, 480, 175, 160, 150, -90), arco(190, 165, 205, 165, 90, -150), L((150, 325), (190, 325))], 395),
    "4": ([L((330, 0), (330, CAP), (0, 190), (450, 190))], 450),
    "5": ([L((370, CAP), (50, CAP), (30, 345)) + arco(195, 205, 205, 205, 130, -145)], 400),
    "6": ([L((330, CAP)) + arco(420, 205, 420, 435, 118, 180) + arco(205, 205, 205, 205, 180, 540)], 410),
    "7": ([L((0, CAP), (420, CAP), (130, 0))], 420),
    "8": ([arco(205, 485, 170, 155, 0, 360), arco(205, 165, 205, 165, 0, 360)], 410),
    "9": ([L((80, 0)) + arco(-10, 435, 420, 435, -62, 0) + arco(205, 435, 205, 205, 0, 360)], 410),
    ".": ([], 0), ":": ([], 0), ",": ([L((30, 0), (-20, -140))], 30),
    "!": ([L((0, CAP), (0, 220))], 0), "-": ([L((0, 250), (230, 250))], 230),
    "?": ([arco(190, 460, 190, 180, 165, -60) + L((190, 200))], 380),
    "%": ([arco(110, 500, 110, 120, 0, 360), arco(490, 140, 110, 120, 0, 360), L((510, CAP), (90, 0))], 600),
    "'": ([L((0, 700), (0, 560))], 0), '"': ([L((0, 700), (0, 560)), L((190, 700), (190, 560))], 190),
}
#: Pingos e pontos, que não são traço.
PONTOS = {"i": [(0, 690)], "j": [(150, 690)], ".": [(0, 0)], ":": [(0, 40), (0, 400)], "!": [(0, 0)], "?": [(190, 0)]}
#: Acentos soltos, centrados em x=0 e com a base em y=0.
SINAIS = {"\u0301": [L((-40, 0), (60, 110))], "\u0300": [L((40, 0), (-60, 110))], "\u0302": [L((-120, 0), (0, 100), (120, 0))],
          "\u0303": [[(-140 + 280 * i / 30, 45 + 42 * math.sin(i / 30 * math.tau)) for i in range(31)]], "\u0327": [L((0, 0), (30, -90), (-50, -150))]}


def fechado(traco):
    return math.dist(traco[0], traco[-1]) < 1


def esticar_pontas(traco, limites):
    """Ponta reta em pé ou inclinada vai até a borda da letra; curva e traço que encosta em outro terminam onde pararam."""
    saida = list(traco)
    if fechado(traco):
        return saida
    for fim, antes in ((0, 1), (-1, -2)):
        (x, y), (xa, ya) = saida[fim], traco[antes]
        dx, dy = x - xa, y - ya
        tamanho = math.hypot(dx, dy)
        if y in limites and tamanho >= 60 and abs(dy) > abs(dx) * 0.3:
            saida[fim] = (x + dx / tamanho * 2.5 * F, y + dy / tamanho * 2.5 * F)
    return saida


def forma(tracos, pontos=(), dx=0.0, dy=0.0, meia=F):
    partes = [(LinearRing if fechado(traco) else LineString)([(x * ESTREITA + dx, y + dy) for x, y in traco])
              .buffer(meia, quad_segs=16, cap_style="flat", join_style="mitre", mitre_limit=8) for traco in tracos]
    partes += [box(x * ESTREITA + dx - meia, y + dy - meia, x * ESTREITA + dx + meia, y + dy + meia) for x, y in pontos]
    return unary_union(partes)


def montar(letra: str):
    base = unicodedata.normalize("NFD", letra)
    tracos, largura = G[base[0]]
    desenho = forma(tracos, [] if letra == "í" else PONTOS.get(base[0], []))
    if base[0].isalnum():
        alturas = [y for traco in tracos for _, y in traco]
        faixa = box(-2000, min(alturas) - F, 2000, max(alturas) + F)
        desenho = forma([esticar_pontas(traco, (min(alturas), max(alturas))) for traco in tracos]).intersection(faixa).union(forma([], [] if letra == "í" else PONTOS.get(base[0], [])))
        desenho = desenho.difference(box(-2000, ALTURA - CORTE, 2000, ALTURA + CORTE))
    for sinal in base[1:]:
        y = -F - 30 if sinal == "\u0327" else (CAP if base[0].isupper() else X) + F + 78
        desenho = desenho.union(forma(SINAIS[sinal], (), largura / 2 * ESTREITA, y, 46))
    x0, _, x1, _ = desenho.bounds
    return desenho, LADO - x0, x1 - x0 + 2 * LADO


def glifo(desenho, dx):
    caneta = TTGlyphPen(None)
    for parte in getattr(desenho, "geoms", [desenho]):
        parte = orient(Polygon(parte.simplify(1.2)), -1.0)
        for anel in (parte.exterior, *parte.interiors):
            pontos = [(round(x + dx), round(y + F)) for x, y in anel.coords[:-1]]
            caneta.moveTo(pontos[0])
            for ponto in pontos[1:]:
                caneta.lineTo(ponto)
            caneta.closePath()
    return caneta.glyph()


def gerar(saida: Path = SAIDA) -> Path:
    letras = sorted({*G, *"áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ"})
    nomes = {c: f"uni{ord(c):04X}" for c in letras}
    glifos, medidas = {".notdef": TTGlyphPen(None).glyph(), "space": TTGlyphPen(None).glyph()}, {".notdef": (400, 0), "space": (270, 0)}
    for letra, nome in nomes.items():
        desenho, dx, avanco = montar(letra)
        glifos[nome] = glifo(desenho, dx)
        medidas[nome] = (round(avanco), LADO)
    fonte = FontBuilder(1000, isTTF=True)
    fonte.setupGlyphOrder(list(glifos))
    fonte.setupCharacterMap({32: "space", 160: "space", **{ord(c): n for c, n in nomes.items()}})
    fonte.setupGlyf(glifos)
    fonte.setupHorizontalMetrics(medidas)
    fonte.setupHorizontalHeader(ascent=960, descent=-280)
    fonte.setupNameTable({"familyName": "Fio NEXUS", "styleName": "Bold", "copyright": "Copyright 2026 Gabriel Arcanjo."})
    fonte.setupOS2(sTypoAscender=960, sTypoDescender=-280, usWinAscent=1000, usWinDescent=320, sxHeight=X + 2 * F, sCapHeight=CAP + 2 * F, usWeightClass=700)
    fonte.setupPost()
    fonte.font.flavor = "woff2"
    saida.parent.mkdir(parents=True, exist_ok=True)
    fonte.font.save(saida)
    return saida


if __name__ == "__main__":
    arquivo = gerar()
    print(f"{arquivo.name}: {arquivo.stat().st_size // 1024} KB")
