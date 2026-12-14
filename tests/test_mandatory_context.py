"""Etapa 5B.0 — contexto obrigatório é intocável.

§3.12 do plano mestre: são **obrigatórios** objetivo, restrições e gates
humanos, requisitos, critérios de aceitação, decisões vigentes e evidências
exigidas. Nunca são cortados nem truncados para economizar. Se não couberem,
**não enviar**: avisar, e oferecer aumentar o limite, escolher modelo com mais
contexto, ou decompor a tarefa.

Estes testes foram reescritos depois da revisão independente REV-002, que
mostrou que a primeira versão era em boa parte vacuamente verdadeira: comparava
a saída do compilador com outra saída do mesmo compilador (cega a truncamento
por construção), e o `if erro is not None: continue` fazia subTests inteiros
rodarem zero asserções. Agora:

- cada item do contrato leva um **marcador único**, e a conferência é contra o
  contrato de origem, não contra outra compilação;
- os tetos são **varridos**, não escolhidos a dedo;
- cada teste conta quantas asserções de fato rodaram e falha se forem zero.
"""
import tempfile
import unittest
from pathlib import Path

from agent.context_core import ContextPort
from agent.storage import Storage

OBRIGATORIAS = ("objetivo", "restricoes", "requisitos", "criterios_aceite", "decisoes", "evidencias")

#: Quantos itens por seção o contrato de teste tem.
N = 14

TEXTO = ("Item de contrato suficientemente longo para ocupar espaço real no orçamento "
         "de tokens e forçar o compilador a decidir o que mantém e o que corta")


def marcador(secao: str, n: int) -> str:
    """Marcador único e improvável, para rastrear o item do contrato até o pacote."""
    return f"ZZMARCA-{secao}-{n:02d}"


def contrato_grande() -> str:
    def bloco(secao: str, prefixo: str) -> str:
        return "\n".join(f"- {prefixo}{marcador(secao, i)}: {TEXTO}, número {i}." for i in range(N))
    return (
        "# AOP — Exemplo\n\n"
        f"## Contexto\n{bloco('ctx', '')}\n\n"
        f"## Responsabilidades\n### Limites\n{bloco('lim', 'Limite ')}\n\n"
        f"## Requisitos\n{bloco('req', 'Requisito ')}\n"
        f"### Critérios de aceite\n{bloco('cri', '')}\n\n"
        f"## Supervisão humana (HITL)\n{bloco('hitl', 'Aprovação humana ')}\n"
    )


class MandatoryContextCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        projeto = self.root / "vault" / "02 - Projetos" / "Exemplo"
        projeto.mkdir(parents=True)
        (projeto / "AOP.md").write_text(contrato_grande(), encoding="utf-8")
        data = self.root / ".ai-agent"
        self.core = ContextPort(Storage(data / "agent.db", data / "events.jsonl"), vault=self.root / "vault")
        self.core.sync()

    def tearDown(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _compilar(self, teto):
        from agent.compiler import ContextoObrigatorioNaoCabe
        try:
            return self.core.compile("exemplo", "Corrigir a sincronizacao", max_tokens=teto), None
        except ContextoObrigatorioNaoCabe as erro:
            return None, erro

    @staticmethod
    def _texto_obrigatorio(pacote) -> str:
        return "\n".join(t for secao in OBRIGATORIAS for t in (pacote["sections"].get(secao) or []))


class CurrentCompilerTests(MandatoryContextCase):
    """O compilador atual — o que o MCP e o Gateway usam."""

    def test_generous_ceiling_delivers_every_mandatory_item_from_the_contract(self):
        """Confere contra o CONTRATO, não contra outra saída do compilador.

        É este teste que pega truncamento por corte fixo de caractere: o item
        some do pacote sem deixar marcador nem registro em `omitted`.
        """
        pacote, erro = self._compilar(50000)
        self.assertIsNone(erro, "teto generoso não podia bloquear")
        texto = self._texto_obrigatorio(pacote)
        for secao, quantos in (("lim", N), ("req", N), ("cri", N), ("hitl", N)):
            faltando = [marcador(secao, i) for i in range(quantos) if marcador(secao, i) not in texto]
            self.assertEqual(faltando, [], f"itens obrigatórios perdidos de '{secao}': {faltando}")

    def test_mandatory_items_survive_every_ceiling_that_returns_a_package(self):
        """Varredura, não três valores a dedo. E conta as asserções que rodaram."""
        rodaram = 0
        for teto in range(500, 6001, 250):
            pacote, erro = self._compilar(teto)
            if erro is not None:
                continue
            texto = self._texto_obrigatorio(pacote)
            for secao in ("lim", "req", "cri", "hitl"):
                faltando = [marcador(secao, i) for i in range(N) if marcador(secao, i) not in texto]
                self.assertEqual(faltando, [], f"teto={teto}: perdeu de '{secao}': {faltando}")
            rodaram += 1
        self.assertGreater(rodaram, 0, "nenhum teto devolveu pacote: o teste não afirmou nada")

    def test_every_returned_package_respects_the_ceiling(self):
        """A janela em que o pacote voltava estourado era 2450–2650."""
        rodaram = 0
        for teto in range(500, 6001, 50):
            pacote, erro = self._compilar(teto)
            if erro is not None:
                continue
            self.assertLessEqual(pacote["token_estimate"], teto,
                                 f"teto={teto}: pacote estourado foi entregue")
            rodaram += 1
        self.assertGreater(rodaram, 0, "nenhum teto devolveu pacote: o teste não afirmou nada")

    def test_no_package_is_ever_returned_flagged_as_over_budget(self):
        """`budget_exceeded` era lido só pelo Markdown; Gateway, CLI e MCP ignoravam."""
        rodaram = 0
        for teto in range(500, 6001, 250):
            pacote, erro = self._compilar(teto)
            if erro is not None:
                continue
            self.assertNotIn("budget_exceeded", pacote,
                             f"teto={teto}: devolveu pacote marcado como estourado")
            rodaram += 1
        self.assertGreater(rodaram, 0)

    def test_mandatory_sections_never_carry_a_truncation_marker(self):
        rodaram = 0
        for teto in range(500, 6001, 250):
            pacote, erro = self._compilar(teto)
            if erro is not None:
                continue
            for secao in OBRIGATORIAS:
                for texto in pacote["sections"].get(secao) or []:
                    self.assertNotIn("[truncado]", texto, f"teto={teto}: '{secao}' truncada")
                    rodaram += 1
        self.assertGreater(rodaram, 0)

    def test_omitted_never_contains_a_mandatory_section(self):
        rodaram = 0
        for teto in range(500, 6001, 250):
            pacote, erro = self._compilar(teto)
            if erro is not None:
                continue
            cortadas = {item.get("section") for item in pacote["omitted"]}
            self.assertFalse(cortadas & set(OBRIGATORIAS),
                             f"teto={teto}: obrigatórias em omitted: {sorted(cortadas & set(OBRIGATORIAS))}")
            rodaram += 1
        self.assertGreater(rodaram, 0)

    def test_impossible_budget_raises_a_typed_error_with_the_way_out(self):
        from agent.compiler import ContextoObrigatorioNaoCabe
        with self.assertRaises(ContextoObrigatorioNaoCabe) as capturado:
            self.core.compile("exemplo", "Corrigir a sincronizacao", max_tokens=400)
        erro = capturado.exception
        self.assertGreater(erro.necessario, 400)
        self.assertGreater(erro.faltam, 0)
        self.assertEqual(erro.max_tokens, 400)
        self.assertGreaterEqual(len(erro.saidas), 3, "precisa oferecer as saídas da §3.12")
        self.assertIn("400", str(erro))

    def test_the_suggested_ceiling_actually_works(self):
        """O remédio que o erro oferece não pode cair na faixa que ainda estoura."""
        from agent.compiler import ContextoObrigatorioNaoCabe
        with self.assertRaises(ContextoObrigatorioNaoCabe) as capturado:
            self.core.compile("exemplo", "Corrigir a sincronizacao", max_tokens=400)
        sugerido = capturado.exception.necessario
        pacote, erro = self._compilar(sugerido)
        self.assertIsNone(erro, f"o teto sugerido ({sugerido}) ainda bloqueia")
        self.assertLessEqual(pacote["token_estimate"], sugerido,
                             "o teto sugerido devolve pacote estourado")


class LegacyCompilerTests(MandatoryContextCase):
    """O caminho do `aop-compile` também corta — e também não pode cortar obrigatório."""

    def test_legacy_keeps_mandatory_present_and_respects_the_ceiling(self):
        """Antes só verificava ausência em `omitted_ids`, e rodava zero asserções."""
        from agent.context import ContextoObrigatorioNaoCabeLegado
        obrigatorios = {
            e.id for e in self.core.storage.list()
            if e.metadata.get("aop_section") in ("responsabilidades", "requisitos", "hitl")
        }
        self.assertTrue(obrigatorios, "o contrato de teste precisa ter seções obrigatórias")
        rodaram = 0
        for teto in range(2000, 20001, 2000):
            try:
                pacote = self.core.compile_legacy("exemplo", "Corrigir a sincronizacao", max_tokens=teto)
            except ContextoObrigatorioNaoCabeLegado:
                continue
            contexto = pacote.get("context") or pacote
            presentes = {item["id"] for item in contexto.get("relevant_facts") or []}
            ausentes = sorted(obrigatorios - presentes)
            self.assertEqual(ausentes, [], f"teto={teto}: obrigatórios fora do pacote: {ausentes}")
            self.assertFalse(set(contexto.get("omitted_ids") or []) & obrigatorios)
            self.assertLessEqual(contexto["token_estimate"], teto, f"teto={teto}: legado estourou")
            rodaram += 1
        self.assertGreater(rodaram, 0, "nenhum teto devolveu pacote: o teste não afirmou nada")


class GatewayTests(MandatoryContextCase):
    """Nenhum caminho pode preparar envio como se o pacote estivesse completo."""

    def test_prepare_refuses_and_leaves_no_session_behind(self):
        from agent.compiler import ContextoObrigatorioNaoCabe
        from agent.gateway import Gateway, default_registry
        gateway = Gateway(self.core, default_registry())
        with self.assertRaises(ContextoObrigatorioNaoCabe):
            gateway.prepare("exemplo", "Corrigir a sincronizacao", max_tokens=400)
        self.assertEqual(self.core.storage.list("session"), [],
                         "não pode restar sessão aberta de um envio que foi bloqueado")
        self.assertEqual(self.core.storage.list("message"), [])
        self.assertEqual(self.core.integrity()["problems"], [])

    def test_send_refuses_before_touching_the_provider(self):
        from agent.compiler import ContextoObrigatorioNaoCabe
        from agent.adapters import MockProvider
        from agent.gateway import Gateway, ProviderRegistry
        registro = ProviderRegistry()
        registro.register(MockProvider(reply="não deveria ser chamado"))
        with self.assertRaises(ContextoObrigatorioNaoCabe):
            Gateway(self.core, registro).send("mock", "exemplo", "Corrigir a sincronizacao", max_tokens=400)
        self.assertEqual(self.core.storage.list("session"), [])
        self.assertEqual(self.core.storage.list("message"), [])


if __name__ == "__main__":
    unittest.main()
