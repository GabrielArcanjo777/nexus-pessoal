"""Tipografia única do NEXUS, usada por todas as telas (painel e login).

- GA Arco (fonte autoral do NEXUS, pesos 500 e 700): marca, títulos e números de destaque.
- IBM Plex Sans: texto corrido, formulários e botões.
- IBM Plex Mono: rótulos, trilhas de navegação e etiquetas.

As telas incluem `FONT_FACES` no próprio CSS e usam as variáveis `--font-display`,
`--font-text` e `--font-mono`, para que uma troca de fonte aconteça num lugar só.
"""
from __future__ import annotations

FONT_FACES = (
    '@font-face{font-family:"GA Arco";src:url("/assets/fonts/ga-arco-bold.woff2") format("woff2");'
    "font-style:normal;font-weight:700;font-display:swap}"
    '@font-face{font-family:"GA Arco";src:url("/assets/fonts/ga-arco-medium.woff2") format("woff2");'
    "font-style:normal;font-weight:500;font-display:swap}"
    '@font-face{font-family:"IBM Plex Sans";src:url("/assets/fonts/ibm-plex-sans-latin.woff2") format("woff2");'
    "font-style:normal;font-weight:400 700;font-display:swap}"
    '@font-face{font-family:"IBM Plex Mono";src:url("/assets/fonts/ibm-plex-mono-500-latin.woff2") format("woff2");'
    "font-style:normal;font-weight:500;font-display:swap}"
    ':root{--font-display:"GA Arco","IBM Plex Sans",system-ui,sans-serif;'
    '--font-text:"IBM Plex Sans","Segoe UI",system-ui,sans-serif;'
    '--font-mono:"IBM Plex Mono",ui-monospace,monospace}'
)

#: Marcador trocado por `FONT_FACES` dentro do CSS de cada página.
PLACEHOLDER = "/*__NEXUS_FONT_FACES__*/"


def with_fonts(page: str) -> str:
    if PLACEHOLDER not in page:
        raise ValueError("página sem o marcador de fontes")
    return page.replace(PLACEHOLDER, FONT_FACES, 1)


__all__ = ["FONT_FACES", "PLACEHOLDER", "with_fonts"]
