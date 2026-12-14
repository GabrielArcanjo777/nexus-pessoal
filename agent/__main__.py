import sys

from .cli import main

# No Windows, stdout redirecionado para arquivo ou pipe usa a página de código
# local (cp1252), e o JSON do CLI chegava ilegível a quem o lê como UTF-8.
# A saída do NEXUS é sempre UTF-8, no terminal ou fora dele.
for _fluxo in (sys.stdout, sys.stderr):
    if hasattr(_fluxo, "reconfigure"):
        _fluxo.reconfigure(encoding="utf-8", errors="replace")

raise SystemExit(main())
