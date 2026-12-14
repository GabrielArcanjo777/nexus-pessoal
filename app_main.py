"""Ponto de entrada do executável empacotado (PyInstaller).

Mantém o lançador separado do pacote `agent` para que o PyInstaller tenha um
script claro de origem. Toda a lógica vive em `agent.desktop`.
"""
from agent.desktop import run

if __name__ == "__main__":
    raise SystemExit(run())
