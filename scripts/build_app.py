#!/usr/bin/env python3
"""Empacota o NEXUS Pessoal como executável nativo com PyInstaller.

Gera um aplicativo de pasta (`--onedir`) em `dist/NEXUS/`, que inicia mais rápido
e dispara menos falso positivo de antivírus do que um único arquivo. Rode no
sistema de destino: Windows gera o `.exe`, macOS o `.app`, Linux o binário.

    python -m pip install -e ".[build]"
    python scripts/build_app.py

Os assets de runtime (fontes, imagem, catálogos, template de grafo) são embutidos
nos mesmos caminhos relativos que o código espera em tempo de execução.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEP = ";" if os.name == "nt" else ":"  # formato do --add-data por SO


def _add_data(src: str, dest: str) -> list[str]:
    return ["--add-data", f"{ROOT / src}{SEP}{dest}"]


def main() -> int:
    try:
        import PyInstaller.__main__ as pyi
    except ImportError:
        print("PyInstaller não está instalado. Rode: pip install -e \".[build]\"", file=sys.stderr)
        return 1

    args = [
        str(ROOT / "app_main.py"),
        "--name", "NEXUS",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",                     # sem console no Windows/macOS
        "--collect-submodules", "agent",  # pega imports tardios por string
        *_add_data("agent/static", "agent/static"),
        *_add_data("agent/graph_template.html", "agent"),
        *_add_data("data/model_catalog.json", "data"),
        *_add_data("docs/oss_catalog.json", "docs"),
    ]
    icon = ROOT / "packaging" / ("icon.ico" if os.name == "nt" else "icon.icns")
    if icon.exists():
        args += ["--icon", str(icon)]

    print("PyInstaller:", " ".join(args), flush=True)
    pyi.run(args)
    print("\nPronto. O aplicativo está em dist/NEXUS/", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
