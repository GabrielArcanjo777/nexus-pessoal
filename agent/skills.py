"""Biblioteca de skills: guias prontos que valem em todas as IAs.

Os guias são de empresas e devs conhecidos, com a origem e a licença de cada um em
`static/skills`. A escolha é por projeto. O texto entra no pedido, então funciona igual no
Claude, no ChatGPT, por chave, no Ollama e no copiar e colar.
"""
from __future__ import annotations

import json
import os
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

PASTA = Path(__file__).resolve().parent / "static" / "skills"
#: Muita regra junta se atrapalha e encarece cada pergunta.
MAX_LIGADAS = 4
_TRAVA = threading.RLock()
COMO_USAR = """## Guias para esta resposta
A pessoa escolheu os guias abaixo para este projeto. Siga o que serve para o pedido e ignore o resto.
- O pedido, as decisões do projeto e o formato de resposta pedido valem mais que os guias.
- Aqui você só escreve texto: não tem terminal, arquivos, outras skills nem ferramentas. Se um guia manda rodar algo, escreva o comando para a pessoa rodar. Se cita um arquivo que não está aqui, siga sem ele.
- Não diga que rodou, testou ou conferiu o que você não pôde rodar.
- Responda em português, mesmo com o guia em inglês, e não fale dos guias."""


@lru_cache(maxsize=1)
def biblioteca() -> dict[str, Any]:
    dados = json.loads((PASTA / "biblioteca.json").read_text(encoding="utf-8"))
    skills = {s["id"]: {**s, "tokens": len(texto_de(s["id"])) // 4} for s in dados["skills"]}
    return {"grupos": dados["grupos"], "skills": skills}


@lru_cache(maxsize=64)
def texto_de(ident: str) -> str:
    return (PASTA / f"{ident}.md").read_text(encoding="utf-8").strip()


class Skills:
    """As skills ligadas em cada projeto, em `skills.json`."""

    def __init__(self, pasta: Path):
        self.arquivo = Path(pasta) / "skills.json"

    def _tudo(self) -> dict[str, list[str]]:
        try:
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return dados if isinstance(dados, dict) else {}

    def _gravar(self, dados: dict[str, list[str]]) -> None:
        provisorio = self.arquivo.with_suffix(".tmp")
        provisorio.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(provisorio, self.arquivo)

    def de(self, slug: str) -> list[str]:
        ligadas = self._tudo().get(slug)
        # Uma versão nova do NEXUS pode não ter mais uma skill que estava ligada.
        return [s for s in ligadas if isinstance(s, str) and s in biblioteca()["skills"]][:MAX_LIGADAS] if isinstance(ligadas, list) else []

    def ligar(self, slug: str, ids: list[str]) -> list[str]:
        ids = list(dict.fromkeys(ids))
        if any(i not in biblioteca()["skills"] for i in ids):
            raise KeyError("Skill não encontrada.")
        if len(ids) > MAX_LIGADAS:
            raise ValueError(f"Dá para ligar até {MAX_LIGADAS} de cada vez.")
        with _TRAVA:
            self._gravar({**self._tudo(), slug: ids})
        return ids

    def esquecer(self, slug: str) -> None:
        with _TRAVA:
            dados = self._tudo()
            if dados.pop(slug, None) is not None:
                self._gravar(dados)

    def titulos(self, slug: str) -> list[str]:
        return [biblioteca()["skills"][i]["titulo"] for i in self.de(slug)]

    def texto(self, slug: str) -> str:
        """O que vai na frente do pedido, ou nada quando nenhuma está ligada."""
        ligadas = self.de(slug)
        if not ligadas:
            return ""
        return "\n\n".join([COMO_USAR, *(f"<guia nome=\"{biblioteca()['skills'][i]['titulo']}\">\n{texto_de(i)}\n</guia>" for i in ligadas)]) + "\n\n"

    def lista(self, slug: str) -> dict[str, Any]:
        tudo = biblioteca()
        return {"grupos": tudo["grupos"], "skills": list(tudo["skills"].values()), "ligadas": self.de(slug), "maximo": MAX_LIGADAS}


def ver(ident: str) -> dict[str, str]:
    if ident not in biblioteca()["skills"]:
        raise KeyError("Skill não encontrada.")
    return {"texto": texto_de(ident)}


__all__ = ["MAX_LIGADAS", "Skills", "biblioteca", "ver"]
