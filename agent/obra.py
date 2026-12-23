"""Várias IAs construindo um projeto só, cada uma com a sua parte.

Uma planeja, todas constroem ao mesmo tempo e no fim o NEXUS confere se encaixou. O que
impede uma de estragar o trabalho da outra não é o pedido feito a elas, é a regra daqui:
cada arquivo tem uma dona só, e o que uma IA mandar fora dos arquivos dela é recusado.

As IAs só devolvem texto. Quem grava é o NEXUS, dentro da pasta da construção, e nada do
que elas escrevem é executado aqui; a prévia roda no navegador, isolada (`previa.py`). Cada construção é uma versão nova; a anterior não muda.
"""
from __future__ import annotations

import ast
import io
import json
import os
import re
import secrets
import shutil
import threading
import time
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any

from .conexoes import Falha, Resposta, so_o_motivo
from .conversa import MAX_JUNTAS, MAX_PERGUNTA, Conversas, Ocupada
from .ias import Ias
from .previa import pagina_de

MAX_PARTES, MAX_ARQUIVOS, MAX_LETRAS = 10, 40, 400_000
#: Letras de arquivos prontos que acompanham um pedido.
MAX_ANEXO = 60_000
MAX_CONFERIR = 120_000
ATIVA = {"planejando", "construindo", "conferindo", "consertando"}
_NOME = re.compile(r"[\w.@()\[\]-][\w .@()\[\]-]*")
#: Pastas que as ferramentas criam sozinhas. Não são do projeto: não vão para a IA, para o ZIP nem para a próxima versão.
_DE_FERRAMENTA = {"node_modules", ".git", "__pycache__", ".venv", "venv", ".next", ".idea", ".vscode"}
#: "resto igual ao de antes": a IA entregou só um pedaço do arquivo.
_PREGUICA = re.compile(r"^\s*(//|#|/\*+|<!--|\*|--)?\s*(\.{3}|…|\[|\()?\s*(o\s+)?(resto|restante|rest of|remaining|existing|mesmo|same|unchanged)\b[^\n]{0,60}"
                       r"\b(igual|c[oó]digo|code|arquivo|file|antes|before|mesmo|aqui|here|unchanged|same)\b[^\n]{0,30}$", re.I | re.M)
_DO_WINDOWS = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)


class _Parou(Exception):
    """A pessoa apertou Parar."""


def caminho_bom(caminho: Any) -> str:
    """Só caminho relativo e simples, que valha em qualquer sistema. Nada sai da pasta da construção."""
    texto = unicodedata.normalize("NFC", str(caminho or "")).strip().replace("\\", "/").removeprefix("./")
    pedacos = texto.split("/")
    if (not texto or len(texto) > 160 or len(pedacos) > 8 or any(not _NOME.fullmatch(p) or p.endswith((".", " ")) or _DO_WINDOWS.fullmatch(p) for p in pedacos)
            or pedacos[0].lower() == ".git" or re.fullmatch(r"\.env(\.(?!example$|exemplo$).*)?", pedacos[-1], re.I)):
        raise ValueError(f"Caminho de arquivo que não posso usar: {texto[:80] or 'vazio'}.")
    return texto


def _json_de(texto: str) -> dict[str, Any]:
    inicio, fim = texto.find("{"), texto.rfind("}")
    try:
        dados = json.loads(texto[inicio:fim + 1]) if inicio >= 0 else None
    except (ValueError, RecursionError):
        dados = None
    if not isinstance(dados, dict):
        raise ValueError("A resposta não veio em JSON.")
    return dados


def ler_plano(texto: str, existentes: Any = ()) -> dict[str, Any]:
    """Confere o plano. É aqui que "cada arquivo tem uma dona só" vira garantia."""
    iguais = {e.lower(): e for e in existentes}
    dados = _json_de(texto)
    brutas = dados.get("partes")
    if not isinstance(brutas, list) or not 1 <= len(brutas) <= MAX_PARTES:
        raise ValueError(f"O plano precisa ter de 1 a {MAX_PARTES} partes.")
    partes, donos = [], {}
    for numero, bruta in enumerate(brutas, 1):
        if not isinstance(bruta, dict):
            raise ValueError(f"A parte {numero} não está no formato pedido.")
        ident, titulo, fazer = str(bruta.get("id") or numero), str(bruta.get("titulo") or "").strip()[:120], str(bruta.get("fazer") or "").strip()[:6000]
        lista = bruta.get("arquivos")
        if not titulo or not fazer or not isinstance(lista, list) or not lista:
            raise ValueError(f"A parte {ident} precisa de titulo, fazer e arquivos.")
        arquivos = []
        for bruto in lista:
            caminho = caminho_bom(bruto)
            caminho = iguais.get(caminho.lower(), caminho)
            if (dono := donos.get(caminho.lower())) is not None:  # Windows e macOS não separam A de a
                raise ValueError(f"O arquivo {caminho} está na parte {dono} e na parte {ident}. Cada arquivo é de uma parte só.")
            donos[caminho.lower()] = ident
            arquivos.append(caminho)
        depende = bruta.get("depende") or []
        partes.append({"id": ident, "titulo": titulo, "fazer": fazer, "arquivos": arquivos,
                       "depende": list(dict.fromkeys(str(d) for d in depende)) if isinstance(depende, list) else [],
                       "estado": "espera", "quem": ""})
    if len({p["id"] for p in partes}) != len(partes):
        raise ValueError("Duas partes têm o mesmo id.")
    if len(donos) > MAX_ARQUIVOS:
        raise ValueError(f"O plano tem {len(donos)} arquivos. O limite é {MAX_ARQUIVOS}.")
    todos = donos.keys() | iguais.keys()
    for caminho in todos:  # "site" não pode ser arquivo e pasta ao mesmo tempo
        for pai in PurePosixPath(caminho).parents:
            if str(pai) in todos:
                raise ValueError(f"{pai} está como arquivo e como pasta.")
    faltam = {p["id"]: set(p["depende"]) for p in partes}
    if any(d not in faltam for ds in faltam.values() for d in ds):
        raise ValueError("Uma parte depende de outra que não existe.")
    while faltam:
        livres = [i for i, ds in faltam.items() if not ds & faltam.keys()]
        if not livres:
            raise ValueError("As partes dependem umas das outras em círculo.")
        for i in livres:
            del faltam[i]
    return {"resumo": str(dados.get("resumo") or "").strip()[:1000], "combinado": str(dados.get("combinado") or "").strip()[:12_000], "partes": partes}


def ler_arquivos(texto: str, marca: str) -> dict[str, str]:
    """Arquivos entre `<<<marca caminho` e `marca>>>`. A marca é sorteada: o conteúdo não consegue imitar."""
    achados = {}
    for m in re.finditer(rf"^[ \t]*<<<{marca}[ \t]+(.+?)[ \t]*\r?\n(.*?){marca}>>>", texto, re.S | re.M):
        conteudo = m[2].replace("\r\n", "\n")
        conteudo = conteudo.rstrip(" \t") if conteudo.rstrip(" \t").endswith("\n") or not conteudo else conteudo + "\n"
        cerca = re.fullmatch(r"\s*```[^\n]*\n(.*?)\n?```\s*", conteudo, re.S)  # algumas põem o arquivo dentro de ```
        if cerca and "\n```" not in cerca[1]:
            conteudo = cerca[1] + "\n"
        achados[m[1].strip("`\"' ").replace("\\", "/").removeprefix("./")] = conteudo
    return achados


# ----------------------------------------------------------------- conferência sem IA
class _Ligacoes(HTMLParser):
    def __init__(self):
        super().__init__()
        self.achadas: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.achadas += [v for k, v in attrs if v and (k == "src" or (k == "href" and tag in {"link", "a"}))]


def _aponta_para(de: str, alvo: str) -> str | None:
    """O arquivo do projeto que `alvo` pede, ou None quando é endereço de fora ou montado na hora."""
    alvo = re.split(r"[?#]", alvo.strip())[0]
    if not alvo or re.match(r"[a-z][a-z0-9+.-]*:|//", alvo, re.I) or re.search(r"[{}$<>%]", alvo):
        return None
    inteiro = alvo.lstrip("/") if alvo.startswith("/") else str(PurePosixPath(de).parent / alvo)
    partes: list[str] = []
    for p in inteiro.split("/"):
        if p == "..":
            if not partes:
                return "../" + alvo
            partes.pop()
        elif p not in {"", "."}:
            partes.append(p)
    return "/".join(partes)


def _nomes_python(texto: str) -> set[str] | None:
    """O que um arquivo Python oferece para quem importa. None quando não dá para saber."""
    try:
        arvore = ast.parse(texto)
    except (SyntaxError, ValueError, RecursionError):
        return None
    nomes: set[str] = set()
    for no in ast.walk(arvore):
        if isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            nomes.add(no.name)
        elif isinstance(no, ast.Name) and isinstance(no.ctx, ast.Store):
            nomes.add(no.id)
        elif isinstance(no, (ast.Import, ast.ImportFrom)):
            nomes |= {(a.asname or a.name).split(".")[0] for a in no.names}
    return None if "*" in nomes or "__getattr__" in nomes else nomes


def _nao_combinam(arquivos: dict[str, str]) -> list[dict[str, str]]:
    """O erro típico de partes feitas em separado: um arquivo usa um nome que o outro escreveu diferente."""
    problemas = []
    tudo = "\n".join(arquivos.values())
    if any(n.lower().endswith((".html", ".htm")) for n in arquivos):
        busca = re.compile(r"""getElementById\(\s*['"]([\w-]+)['"]\s*\)|querySelector(?:All)?\(\s*['"]([#.][\w-]+)['"]\s*\)""")
        so_criam = busca.sub("", tudo)
        for nome, texto in arquivos.items():
            if nome.lower().endswith(".css"):
                continue
            for m in dict.fromkeys(m[1] or m[2] for m in busca.finditer(texto)):
                if not re.search(rf"(?<![\w-]){re.escape(m.lstrip('#.'))}(?![\w-])", so_criam):
                    problemas.append({"arquivo": nome, "o_que": f"Procura {m} na página, e nenhum arquivo cria isso."})
    modulos = {n[:-3].replace("/", "."): n for n in arquivos if n.endswith(".py")}
    for nome, texto in arquivos.items():
        if nome.endswith(".py"):
            try:
                pedidos = [n for n in ast.walk(ast.parse(texto)) if isinstance(n, ast.ImportFrom) and not n.level and n.module in modulos]
            except (SyntaxError, ValueError, RecursionError):
                continue
            for pedido in pedidos:
                tem = _nomes_python(arquivos[modulos[pedido.module]])
                for a in pedido.names if tem is not None else ():
                    if a.name != "*" and a.name not in tem and f"{pedido.module}.{a.name}" not in modulos:
                        problemas.append({"arquivo": nome, "o_que": f"Importa {a.name} de {modulos[pedido.module]}, que não tem isso."})
    return problemas


def conferir_arquivos(arquivos: dict[str, str], outros: Any = ()) -> list[dict[str, str]]:
    """O que dá para saber sem executar nada. `outros` são arquivos que existem e não são texto, como fotos."""
    problemas = []
    todos = {*arquivos, *outros}
    pastas = {str(p) for nome in todos for p in PurePosixPath(nome).parents}

    def anotar(arquivo: str, o_que: str) -> None:
        problemas.append({"arquivo": arquivo, "o_que": o_que})

    for nome, texto in arquivos.items():
        fim = PurePosixPath(nome).suffix.lower()
        if not texto.strip():
            if PurePosixPath(nome).name not in {"__init__.py", ".gitkeep"}:
                anotar(nome, "O arquivo está vazio.")
            continue
        try:
            if fim == ".json" and not PurePosixPath(nome).name.startswith("tsconfig"):
                json.loads(texto)
            elif fim == ".py":
                ast.parse(texto)
        except (SyntaxError, ValueError, RecursionError) as erro:
            anotar(nome, f"Não abre: {str(erro)[:160]}")
        alvos: list[str] = []
        if fim in {".html", ".htm"}:
            leitor = _Ligacoes()
            leitor.feed(texto)
            alvos = leitor.achadas
        elif fim == ".css":
            alvos = re.findall(r"url\(\s*['\"]?([^'\")]+)", texto) + re.findall(r"@import\s+['\"]([^'\"]+)", texto)
        elif fim in {".js", ".mjs", ".ts", ".jsx", ".tsx"}:
            alvos = [a for a in re.findall(r"(?:from|import|import\(|require\()\s*['\"](\.{1,2}/[^'\"]+)", texto)]
        for alvo in dict.fromkeys(alvos):
            certo = _aponta_para(nome, alvo)
            if not certo or certo in pastas or any(p + certo in todos for p in ("", "public/", "static/")):
                continue
            if fim in {".html", ".htm", ".css"}:
                if not PurePosixPath(certo).suffix:  # sem extensão é rota de servidor, não arquivo
                    continue
            elif any(re.sub(r"\.[mc]?jsx?$", "", certo) + s in arquivos for s in (".js", ".ts", ".tsx", ".jsx", ".mjs", ".vue", ".json", "/index.js", "/index.ts", "/index.tsx")):
                continue
            anotar(nome, f"Aponta para {alvo[:100]}, que não existe no projeto.")
    return problemas + _nao_combinam(arquivos)


# ------------------------------------------------------------------------- pedidos
PLANEJAR = """## Você planeja
{quantas} IAs vão construir isto ao mesmo tempo, sem conversar. Divida o trabalho para elas.
- Cada arquivo pertence a uma parte só. Nenhum arquivo aparece em duas partes.
- Faça as partes independentes. Use "depende" só quando uma parte precisa ler o arquivo pronto de outra.
- Quem faz uma parte só sabe das outras pelo "combinado". Escreva nele tudo que precisa ser igual: nomes de arquivos, funções, ids, classes, rotas, formato dos dados, textos, cores e tamanhos.
- Faça o menor projeto que resolve o pedido inteiro. De 2 a {partes} partes, até {arquivos} arquivos, só arquivos de texto.
- Se tiver código, uma parte cuida de um README.md curto que diz como abrir.
- Respeite as decisões do projeto.
Responda só com este JSON, sem mais nada:
{{"resumo": "uma frase", "combinado": "tudo que as partes precisam ter igual", "partes": [{{"id": "1", "titulo": "curto", "fazer": "o que fazer, com detalhe", "arquivos": ["pasta/arquivo.ext"], "depende": []}}]}}
"""
CONSTRUIR = """## O projeto
{resumo}

## Combinado entre todas as partes
{combinado}

## Quem faz o quê
{todas}

## Sua parte: {titulo}
{fazer}

Outras IAs estão fazendo as outras partes agora. Siga o combinado ao pé da letra: é ele que faz tudo encaixar. Não mude nomes combinados e não crie arquivo que não é seu.
{anexos}
## Como entregar
Entregue inteiros, sem resumir e sem deixar para depois, exatamente estes arquivos: {arquivos}
Cada arquivo assim, com as marcas sozinhas na linha:
<<<{marca} caminho/do/arquivo
conteúdo do arquivo
{marca}>>>
"""
REVISAR = """## O combinado
{combinado}

## Os arquivos prontos
{arquivos}

## Sua vez
Cada parte foi feita por uma IA sem ver as outras. Procure só o que quebra o projeto ou foge do pedido: nome, id, classe, função ou rota que um arquivo usa e o outro não tem, formato de dados diferente, pedaço faltando, erro de código, decisão do projeto desrespeitada. Gosto e melhoria não contam.
Responda só com este JSON: {{"problemas": [{{"arquivo": "caminho exato", "o_que": "o que está errado e como fica certo"}}]}}
Se estiver tudo certo: {{"problemas": []}}
"""


class Obras:
    """As construções de cada projeto. `andando` é dividido entre as requisições."""

    def __init__(self, raiz: Path, ias: Ias):
        self.raiz, self.ias = Path(raiz), ias
        self.trava = threading.RLock()
        self.andando: dict[str, dict[str, Any]] = {}
        self.vivas: dict[str, dict[int, Resposta]] = {}
        self.parar_ja: dict[str, threading.Event] = {}

    # ---------------------------------------------------------------- guardar
    def _pasta(self, slug: str) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,120}", slug or ""):
            raise KeyError("Projeto não encontrado.")
        return self.raiz / slug

    def _versoes(self, slug: str) -> list[int]:
        pasta = self._pasta(slug)
        return sorted(int(p.name[1:]) for p in pasta.glob("v*") if p.name[1:].isdigit()) if pasta.is_dir() else []

    def _da(self, slug: str, versao: int) -> Path:
        return self._pasta(slug) / f"v{versao}" / "arquivos"

    def _salvar(self, slug: str, obra: dict[str, Any]) -> None:
        destino = self._pasta(slug) / f"v{obra['versao']}" / "obra.json"
        provisorio = destino.with_suffix(".tmp")
        provisorio.write_text(json.dumps(obra, ensure_ascii=False), encoding="utf-8")
        os.replace(provisorio, destino)

    def _obra(self, slug: str) -> dict[str, Any] | None:
        if slug in self.andando:
            return self.andando[slug]
        for versao in reversed(self._versoes(slug)):
            try:
                obra = json.loads((self._pasta(slug) / f"v{versao}" / "obra.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if obra["estado"] in ATIVA:  # o NEXUS fechou no meio
                obra["estado"] = "parada" if obra["partes"] else "falhou"
                obra["erro"] = "O NEXUS foi fechado no meio."
                for parte in obra["partes"]:
                    parte["estado"] = "espera" if parte["estado"] == "fazendo" else parte["estado"]
            return obra
        return None

    def _todos(self, slug: str, versao: int) -> dict[str, Path]:
        """O que está na pasta, inclusive o que a pessoa pôs lá, como uma foto."""
        pasta, achados = self._da(slug, versao), {}
        for raiz, pastas, nomes in os.walk(pasta):
            pastas[:] = sorted(p for p in pastas if p not in _DE_FERRAMENTA)
            for nome in nomes:
                arquivo = Path(raiz) / nome
                if arquivo.is_file() and not arquivo.is_symlink() and nome not in {".DS_Store", "Thumbs.db"}:
                    achados[unicodedata.normalize("NFC", arquivo.relative_to(pasta).as_posix())] = arquivo
        return dict(sorted(achados.items()))

    def _ler(self, slug: str, versao: int) -> dict[str, str]:
        """Só os arquivos de texto. Com a trava: ninguém lê um arquivo pela metade."""
        textos = {}
        with self.trava:
            for nome, arquivo in self._todos(slug, versao).items():
                try:
                    if arquivo.stat().st_size <= MAX_LETRAS * 4:
                        texto = arquivo.read_bytes().decode("utf-8")
                        if "\0" not in texto:
                            textos[nome] = texto.replace("\r\n", "\n")
                except (OSError, UnicodeDecodeError):
                    continue
        return textos

    def _gravar(self, slug: str, versao: int, caminho: str, conteudo: str) -> None:
        pasta = self._da(slug, versao).resolve()
        destino = (pasta / caminho_bom(caminho)).resolve()
        if not destino.is_relative_to(pasta):
            raise ValueError("Caminho fora da pasta.")
        try:
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_text(conteudo, encoding="utf-8", newline="\n")
        except OSError as erro:
            raise Falha(f"Não consegui gravar {caminho}. Se ele estiver aberto em outro programa, feche e continue.") from erro

    # -------------------------------------------------------------------- ver
    def ver(self, slug: str) -> dict[str, Any] | None:
        with self.trava:
            obra = self._obra(slug)
            if obra is None:
                return None
            arquivos = [{"caminho": n} for n in self._todos(slug, obra["versao"])]
            return {**{k: v for k, v in obra.items() if k != "contexto"}, "arquivos": arquivos, "pagina": None if obra["estado"] in ATIVA else pagina_de(self._ler(slug, obra["versao"])), "partes": [dict(p) for p in obra["partes"]]}

    def arquivo(self, slug: str, caminho: str) -> dict[str, str]:
        obra = self._obra(slug)
        if obra is None or caminho not in self._todos(slug, obra["versao"]):
            raise KeyError("Arquivo não encontrado.")
        return {"caminho": caminho, "texto": self._ler(slug, obra["versao"]).get(caminho, "Este arquivo não é de texto. Abra pela pasta.")}

    def bytes_de(self, slug: str, caminho: str) -> bytes | None:
        with self.trava:
            obra = self._obra(slug)
            arquivo = self._todos(slug, obra["versao"]).get(caminho) if obra else None
            try:
                return arquivo.read_bytes() if arquivo else None
            except OSError:
                return None

    def zip(self, slug: str) -> bytes:
        obra = self._obra(slug)
        arquivos = self._todos(slug, obra["versao"]) if obra else {}
        if not arquivos:
            raise KeyError("Ainda não tem arquivo.")
        saida = io.BytesIO()
        with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as pacote:
            for nome, arquivo in arquivos.items():
                pacote.write(arquivo, f"{slug}/{nome}")
        return saida.getvalue()

    def pasta(self, slug: str) -> Path:
        obra = self._obra(slug)
        if obra is None or not self._todos(slug, obra["versao"]):
            raise KeyError("Ainda não tem arquivo.")
        return self._da(slug, obra["versao"])

    # -------------------------------------------------------------- comandos
    def planejar(self, conversas: Conversas, slug: str, pedido: str, quais: list[str], junta: str = "", do_zero: bool = False) -> dict[str, Any]:
        """Começa uma versão nova. O contexto é tirado uma vez e vale para todas as IAs até o fim."""
        pedido = str(pedido or "").strip()
        if not pedido:
            raise ValueError("Escreva o que é para construir.")
        if len(pedido) > MAX_PERGUNTA:
            raise ValueError("O pedido é grande demais.")
        escolhidas = [self.ias.pegar(q).chave for q in dict.fromkeys(quais or [])]
        if not 2 <= len(escolhidas) <= MAX_JUNTAS:
            raise ValueError(f"Marque de 2 a {MAX_JUNTAS} IAs.")
        contexto, notas = conversas.preparar(slug, pedido, [])
        pedido = conversas.storage.redactor.redact(pedido)
        with self.trava:
            antes = self._obra(slug)
            if antes and antes["estado"] in ATIVA:
                raise Ocupada("Já tem uma construção andando. Espere ou aperte Parar.")
            versao = (self._versoes(slug) or [0])[-1] + 1
            nova = self._da(slug, versao)
            if antes and not do_zero and self._da(slug, antes["versao"]).is_dir():
                nova.mkdir(parents=True)
                for nome, arquivo in self._todos(slug, antes["versao"]).items():
                    (nova / nome).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(arquivo, nova / nome)
            else:
                nova.mkdir(parents=True)
            obra = {"versao": versao, "pedido": pedido, "estado": "planejando", "erro": "", "quais": escolhidas, "contexto": contexto, "notas": notas,
                    "chefe": junta if junta in escolhidas else escolhidas[0], "resumo": "", "combinado": "", "partes": [], "problemas": [], "fora": {}}
            self._comecar(slug, obra, self._planejar)
        return self.ver(slug)

    def construir(self, slug: str, quais: list[str] | None = None, junta: str = "") -> dict[str, Any]:
        """Aprova o plano, ou continua de onde parou. O que já está pronto não é refeito.

        `quais` troca as IAs: quem ficou sem crédito no meio pode continuar com outras.
        """
        novas = [self.ias.pegar(q).chave for q in dict.fromkeys(quais or [])]
        if quais and not 2 <= len(novas) <= MAX_JUNTAS:
            raise ValueError(f"Marque de 2 a {MAX_JUNTAS} IAs.")
        with self.trava:
            obra = self._obra(slug)
            if obra is None or obra["estado"] not in {"plano", "parada"}:
                raise ValueError("Não tem plano para construir.")
            if novas:
                obra |= {"quais": novas, "chefe": junta if junta in novas else novas[0]}
            obra |= {"estado": "construindo", "erro": "", "fora": {}}
            self._comecar(slug, obra, self._construir)
        return self.ver(slug)

    def parar(self, slug: str) -> dict[str, Any]:
        with self.trava:
            if sinal := self.parar_ja.get(slug):
                sinal.set()
            vivas = list(self.vivas.get(slug, {}).values())
        for resposta in vivas:
            resposta.parar()
        return {"ok": True}

    def tirar(self, slug: str, destino: Path, espera: float = 10) -> None:
        """Para o que estiver andando e leva as construções do projeto para `destino`."""
        pasta, fim = self._pasta(slug), time.monotonic() + espera
        self.parar(slug)
        while True:
            with self.trava:
                if self.andando.get(slug, {}).get("estado") not in ATIVA:
                    if pasta.exists():
                        destino.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            os.replace(pasta, destino)
                        except OSError as erro:
                            raise Falha("Um arquivo deste projeto está aberto em outro programa. Feche e tente de novo.") from erro
                    for guardado in (self.andando, self.vivas, self.parar_ja):
                        guardado.pop(slug, None)
                    return
            if time.monotonic() > fim:
                raise Ocupada("A construção ainda está parando. Tente de novo.")
            time.sleep(0.05)

    def _comecar(self, slug: str, obra: dict[str, Any], fazer) -> None:
        self.andando[slug], self.vivas[slug], self.parar_ja[slug] = obra, {}, threading.Event()
        self._salvar(slug, obra)

        def rodar() -> None:
            try:
                fazer(slug, obra)
            except _Parou:
                self._mudar(slug, obra, estado="parada" if obra["partes"] else "falhou", erro="Você parou aqui.")
            except (Falha, ValueError) as erro:
                self._mudar(slug, obra, estado="parada" if obra["partes"] else "falhou", erro=str(erro))
            except Exception:  # noqa: BLE001 - sem isto a tela esperaria para sempre
                self._mudar(slug, obra, estado="parada" if obra["partes"] else "falhou", erro="Algo falhou aqui dentro. Tente de novo.")

        threading.Thread(target=rodar, daemon=True).start()

    def _mudar(self, slug: str, obra: dict[str, Any], **novos: Any) -> None:
        with self.trava:
            obra.update(novos)
            for parte in obra["partes"]:
                if obra["estado"] == "parada" and parte["estado"] == "fazendo":
                    parte["estado"] = "espera"
            self._salvar(slug, obra)

    # ---------------------------------------------------------------- com as IAs
    def _perguntar(self, slug: str, ia: str, texto: str) -> str:
        sinal, resposta = self.parar_ja[slug], Resposta(ia)
        with self.trava:
            if sinal.is_set():
                raise _Parou
            self.vivas[slug][id(resposta)] = resposta
        try:
            self.ias.pegar(ia).perguntar(texto, resposta)
        finally:
            with self.trava:
                self.vivas[slug].pop(id(resposta), None)
        if sinal.is_set() or resposta.parada:
            raise _Parou
        return resposta.texto

    def _tentar(self, slug: str, obra: dict[str, Any], texto: str, ler) -> Any:
        """Pergunta para quem planeja; se ela falhar, para a próxima. Resposta fora do formato ganha uma segunda chance."""
        ultimo = ""
        for ia in sorted(obra["quais"], key=lambda q: q != obra["chefe"]):
            pedido = texto
            for _ in range(2):
                try:
                    return ler(self._perguntar(slug, ia, pedido))
                except Falha as erro:
                    ultimo = str(erro)
                    break
                except ValueError as erro:
                    ultimo = str(erro)
                    pedido = f"{texto}\nSua resposta anterior não serviu: {ultimo} Responda de novo, só com o JSON certo."
        raise Falha(ultimo)

    @staticmethod
    def _anexar(arquivos: dict[str, str], espaco: int) -> str:
        """Arquivos inteiros enquanto cabem. O que não coube é dito, nunca cortado em silêncio."""
        saida, fora = [], []
        for nome, texto in arquivos.items():
            if len(texto) > espaco:
                fora.append(nome)
                continue
            espaco -= len(texto)
            saida.append(f"### {nome}\n{texto.rstrip()}")
        if fora:
            saida.append("Estes também existem, mas não couberam aqui: " + ", ".join(fora))
        return "\n\n".join(saida)

    def _planejar(self, slug: str, obra: dict[str, Any]) -> None:
        prontos = self._ler(slug, obra["versao"])
        texto = obra["contexto"]
        if prontos:
            soltos = [n for n in self._todos(slug, obra["versao"]) if n not in prontos]
            texto += "\n## O que já existe\nO projeto continua destes arquivos. No plano entram só os arquivos novos e os que precisam mudar; os outros ficam como estão.\n\n" + self._anexar(prontos, MAX_ANEXO) + "\n"
            if soltos:
                texto += "\nTambém estão na pasta, e não são texto: " + ", ".join(soltos[:60]) + "\n"
        plano = self._tentar(slug, obra, texto + "\n" + PLANEJAR.format(quantas=len(obra["quais"]), partes=MAX_PARTES, arquivos=MAX_ARQUIVOS), lambda r: ler_plano(r, prontos))
        self._mudar(slug, obra, **plano, estado="plano")

    def _pedido(self, slug: str, obra: dict[str, Any], parte: dict[str, Any], marca: str, conserto: list[str] | None = None, so: list[str] | None = None) -> str:
        prontos = self._ler(slug, obra["versao"])
        meus = {n: prontos[n] for n in parte["arquivos"] if n in prontos}
        donas = {p["id"]: p for p in obra["partes"]}
        vizinhos = [p for p in obra["partes"] if p is not parte] if conserto else [donas[d] for d in parte["depende"]]
        outros = {n: prontos[n] for p in vizinhos for n in p["arquivos"] if n in prontos}
        anexos = ""
        if meus:
            anexos += "\n## Seus arquivos como estão agora\n" + self._anexar(meus, MAX_LETRAS) + "\n"
        if outros:
            anexos += "\n## Arquivos de outras partes, só para ler\n" + self._anexar(outros, MAX_ANEXO) + "\n"
        if conserto:
            anexos += "\n## O que consertar nos seus arquivos\n" + "\n".join(f"- {c}" for c in conserto) + "\nMude só o necessário.\n"
        todas = "\n".join(f"- {p['titulo']}: {', '.join(p['arquivos'])}" for p in obra["partes"])
        return obra["contexto"] + "\n" + CONSTRUIR.format(resumo=obra["resumo"], combinado=obra["combinado"] or "Nada além do pedido.", todas=todas, titulo=parte["titulo"], fazer=parte["fazer"],
                                                          anexos=anexos, arquivos=", ".join(so or parte["arquivos"]), marca=marca)

    def _fazer(self, slug: str, obra: dict[str, Any], parte: dict[str, Any], ia: str, conserto: list[str] | None = None, so: list[str] | None = None) -> None:
        """Uma IA faz uma parte. Só entram os arquivos dela, inteiros.

        Resposta tem limite de tamanho: enquanto chega arquivo novo, o resto é pedido de novo. Sem
        nada novo, tenta mais uma vez só com o primeiro que falta.
        """
        faltam, prontos, vazias, bronca = list(so or parte["arquivos"]), {}, 0, ""
        while faltam and vazias < 2:
            marca, agora = "arq-" + secrets.token_hex(4), faltam[:1] if vazias else faltam
            chegaram = ler_arquivos(self._perguntar(slug, ia, self._pedido(slug, obra, parte, marca, conserto, agora) + bronca), marca)
            meus = {n: t for n, t in chegaram.items() if n in faltam and t.strip() and len(t) <= MAX_LETRAS}
            pela_metade = [n for n, t in meus.items() if _PREGUICA.search(t)]
            prontos |= {n: t for n, t in meus.items() if n not in pela_metade}
            bronca = f"\nVocê resumiu {', '.join(pela_metade)}. Escreva o arquivo inteiro, da primeira à última linha." if pela_metade else ""
            restam = [n for n in faltam if n not in prontos]
            vazias = 0 if len(restam) < len(faltam) else vazias + 1
            faltam = restam
        if faltam:
            raise Falha(f"O {self.ias.pegar(ia).nome} não entregou {', '.join(faltam)}{' inteiro' if bronca else ''}.")
        with self.trava:
            antes = self._ler(slug, obra["versao"])
            for nome, texto in prontos.items():
                self._gravar(slug, obra["versao"], nome, texto)
            if conserto and len(self._provados(slug, obra)) > len(conferir_arquivos(antes, self._todos(slug, obra["versao"]))):
                for nome in prontos:  # o conserto quebrou mais do que arrumou: volta como estava
                    if nome in antes:
                        self._gravar(slug, obra["versao"], nome, antes[nome])

    def _provados(self, slug: str, obra: dict[str, Any]) -> list[dict[str, str]]:
        return conferir_arquivos(self._ler(slug, obra["versao"]), self._todos(slug, obra["versao"]))

    def _repartir(self, slug: str, obra: dict[str, Any], trabalhos: list[dict[str, Any]], pode, fazer) -> None:
        """Cada IA livre pega o próximo trabalho que já pode ser feito. A que falha sai, e o trabalho dela volta para a fila."""
        fila, mudou, parou, erros = list(trabalhos), threading.Condition(self.trava), [], []
        fazendo: set[str] = set()

        def trabalhar(ia: str) -> None:
            while True:
                with mudou:
                    while True:
                        if parou or not fila and not fazendo:
                            return
                        livres = [p for p in fila if pode(p)]
                        parte = next((p for p in livres if p["quem"] == ia), livres[0] if livres else None)  # no conserto, quem fez vem primeiro
                        if parte is not None:
                            break
                        mudou.wait(1)
                    fila.remove(parte)
                    fazendo.add(parte["id"])
                    parte |= {"estado": "fazendo", "quem": ia}
                    self._salvar(slug, obra)
                erro: Exception | None = None
                try:
                    fazer(parte, ia)
                except Exception as falha:  # noqa: BLE001 - decidido abaixo, com a trava
                    erro = falha
                with mudou:
                    fazendo.discard(parte["id"])
                    parte["estado"] = "pronta" if erro is None else "espera"
                    if erro is not None:
                        fila.insert(0, parte)
                        if isinstance(erro, _Parou):
                            parou.append(erro)
                        else:
                            obra["fora"][ia] = so_o_motivo(str(erro)) if isinstance(erro, Falha) else f"Algo falhou com o {self.ias.pegar(ia).nome}."
                            erros.append(obra["fora"][ia])
                    self._salvar(slug, obra)
                    mudou.notify_all()
                if erro is not None:
                    return

        linhas = [threading.Thread(target=trabalhar, args=(ia,), daemon=True) for ia in obra["quais"] if ia not in obra["fora"]]
        for linha in linhas:
            linha.start()
        for linha in linhas:
            linha.join()
        if parou or self.parar_ja[slug].is_set():
            raise _Parou
        if fila:
            raise Falha("\n".join(dict.fromkeys(erros)) or "Nenhuma IA conseguiu continuar.")

    def _construir(self, slug: str, obra: dict[str, Any]) -> None:
        def prontas() -> set[str]:
            return {p["id"] for p in obra["partes"] if p["estado"] == "pronta"}

        self._repartir(slug, obra, [p for p in obra["partes"] if p["estado"] != "pronta"],
                       lambda p: set(p["depende"]) <= prontas(), lambda p, ia: self._fazer(slug, obra, p, ia))
        self._mudar(slug, obra, estado="conferindo")
        problemas = self._conferir(slug, obra)
        if problemas:
            self._mudar(slug, obra, estado="consertando", problemas=problemas)
            donas = [(p, [q for q in problemas if q["arquivo"] in p["arquivos"]]) for p in obra["partes"]]
            avisos = {p["id"]: qs for p, qs in donas if qs}

            def consertar(parte: dict[str, Any], ia: str) -> None:
                qs = avisos[parte["id"]]
                self._fazer(slug, obra, parte, ia, [f"{q['arquivo']}: {q['o_que']}" for q in qs], list(dict.fromkeys(q["arquivo"] for q in qs)))

            try:
                self._repartir(slug, obra, [p for p, qs in donas if qs], lambda _p: True, consertar)
            except Falha as erro:  # os arquivos da primeira volta continuam valendo; os problemas ficam à vista
                for parte in obra["partes"]:
                    parte["estado"] = "pronta"
                self._mudar(slug, obra, estado="pronta", erro=f"Não consegui consertar tudo. {erro}")  # `problemas` já está na tela
                return
        # Depois do conserto, o que ainda dá para provar que está errado aparece para a pessoa.
        self._mudar(slug, obra, estado="pronta", problemas=self._provados(slug, obra))

    def _conferir(self, slug: str, obra: dict[str, Any]) -> list[dict[str, str]]:
        arquivos = self._ler(slug, obra["versao"])
        meus = {n for p in obra["partes"] for n in p["arquivos"]}
        problemas = [p for p in self._provados(slug, obra) if p["arquivo"] in meus]

        def ler(texto: str) -> list[dict[str, str]]:
            lista = _json_de(texto).get("problemas")
            if not isinstance(lista, list):
                raise ValueError("Faltou a lista problemas.")
            return [{"arquivo": str(q.get("arquivo") or "").removeprefix("./"), "o_que": str(q.get("o_que") or "").strip()[:800]} for q in lista[:12] if isinstance(q, dict)]

        try:
            achados = self._tentar(slug, obra, obra["contexto"] + "\n" + REVISAR.format(combinado=obra["combinado"], arquivos=self._anexar(arquivos, MAX_CONFERIR)), ler)
        except Falha:
            achados = []  # sem a revisão da IA, vale a conferência daqui
        return problemas + [q for q in achados if q["arquivo"] in meus and q["o_que"]]


__all__ = ["Obras", "ler_plano", "ler_arquivos", "conferir_arquivos", "caminho_bom"]
