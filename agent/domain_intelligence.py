"""Domain Intelligence — registro de domínios profissionais e identificação por objetivo.

O que esta camada faz: dado o texto de um objetivo, indica quais áreas
profissionais ele provavelmente toca (software, dados, BI, cibersegurança,
UX/UI etc.), com os termos que justificaram cada decisão, e cada área carrega
seus próprios critérios de qualidade, ferramentas sugeridas (apenas texto),
skills de referência por nome e procedimentos de verificação.

Regras de desenho:

- **Determinístico e auditável.** Mesma entrada, mesma saída; nenhum termo
  é "adivinhado". Se nenhum termo conhecido aparece, o resultado é
  ``indefinido`` — nunca um palpite.
- **Não é ``classify_goal``.** ``agent/adaptive.py`` classifica o *tipo de
  tarefa* (implementar, revisar, documentar…). Aqui classifica a *área
  profissional* (dados, segurança, UX…). Os dois eixos são independentes.
- **Extensível por registro.** Um domínio novo entra com
  ``DomainRegistry.register(DomainSpec(...))``; a função de identificação não
  muda. Critérios de um domínio não se misturam com os de outro: cada um
  vive apenas no seu ``DomainSpec``.
- **Nada é executado.** ``recommended_tools`` e ``reference_skills`` são
  nomes e descrições em texto. Este módulo não chama rede, não instala nada e
  não invoca ferramenta alguma.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from .retrieval import fold

#: Rótulo devolvido quando nenhum domínio registrado é reconhecido no objetivo.
INDEFINIDO = "indefinido"


@dataclass(frozen=True, slots=True)
class DomainSpec:
    """Uma área profissional: como reconhecê-la e como julgar um trabalho nela."""

    id: str
    name: str
    signals: tuple[str, ...]
    quality_criteria: tuple[str, ...]
    recommended_tools: tuple[str, ...] = ()
    reference_skills: tuple[str, ...] = ()
    verification_procedures: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.id or not self.id.replace("_", "").isalnum() or self.id != self.id.lower():
            raise ValueError(f"id de domínio inválido (use minúsculas, dígitos e _): {self.id!r}")
        if not self.name.strip():
            raise ValueError(f"domínio {self.id!r} sem nome")
        for campo in ("signals", "quality_criteria", "verification_procedures"):
            if not getattr(self, campo):
                raise ValueError(f"domínio {self.id!r} precisa de pelo menos um item em {campo}")
        for campo in ("signals", "quality_criteria", "recommended_tools",
                      "reference_skills", "verification_procedures"):
            valores = getattr(self, campo)
            if any(not isinstance(v, str) or not v.strip() for v in valores):
                raise ValueError(f"domínio {self.id!r}: {campo} contém item vazio")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name,
            "quality_criteria": list(self.quality_criteria),
            "recommended_tools": list(self.recommended_tools),
            "reference_skills": list(self.reference_skills),
            "verification_procedures": list(self.verification_procedures),
        }


class DomainRegistry:
    """Coleção ordenada de domínios. A ordem de registro desempata resultados."""

    def __init__(self) -> None:
        self._specs: dict[str, DomainSpec] = {}

    def register(self, spec: DomainSpec) -> DomainSpec:
        if spec.id in self._specs:
            raise ValueError(f"domínio já registrado: {spec.id!r}")
        self._specs[spec.id] = spec
        return spec

    def get(self, domain_id: str) -> DomainSpec:
        return self._specs[domain_id]

    def ids(self) -> list[str]:
        return list(self._specs)

    def __iter__(self) -> Iterator[DomainSpec]:
        return iter(list(self._specs.values()))

    def __len__(self) -> int:
        return len(self._specs)

    def __contains__(self, domain_id: object) -> bool:
        return domain_id in self._specs


# ------------------------------------------------------------- domínios padrão
_BUILTIN_DOMAINS: tuple[DomainSpec, ...] = (
    DomainSpec(
        id="desenvolvimento_software",
        name="Desenvolvimento de software",
        signals=("software", "codigo", "api", "endpoint", "funcao", "biblioteca", "backend",
                 "frontend", "refatorar", "refactor", "bug", "unit test", "teste unitario",
                 "aplicativo", "classe", "modulo"),
        quality_criteria=(
            "Testes automatizados cobrem o comportamento alterado",
            "Mudança pequena e reversível, com diff revisável",
            "Erros tratados explicitamente, sem falhas silenciosas",
            "Nenhuma dependência nova sem justificativa registrada",
        ),
        recommended_tools=("editor de código", "git", "framework de testes do projeto", "linters do projeto"),
        reference_skills=("test-driven-development", "systematic-debugging",
                          "verification-before-completion"),
        verification_procedures=(
            "Reproduzir o bug antes da correção e confirmar que ele some depois",
            "Rodar a suíte completa e registrar o comando e a saída",
            "Revisar o diff final antes do commit",
        ),
    ),
    DomainSpec(
        id="engenharia_dados",
        name="Engenharia de dados",
        signals=("pipeline de dados", "etl", "elt", "data lake", "data warehouse", "ingestao",
                 "airflow", "spark", "particionamento", "dbt", "schema", "carga incremental"),
        quality_criteria=(
            "Idempotência: reexecutar não duplica nem perde registros",
            "Esquema versionado e validado na entrada",
            "Linhagem e proveniência declaradas para cada tabela",
            "Reprocessamento por janela de tempo testado",
        ),
        recommended_tools=("SQL", "Python", "dbt", "orquestrador de pipelines (ex.: Airflow)"),
        reference_skills=("systematic-debugging", "verification-before-completion"),
        verification_procedures=(
            "Comparar contagens e somas entre origem e destino",
            "Executar o pipeline duas vezes e checar que o resultado é o mesmo",
            "Testar com amostra que inclua nulos, duplicados e valores de borda",
        ),
    ),
    DomainSpec(
        id="data_analytics",
        name="Data analytics",
        signals=("analise de dados", "analytics", "dashboard", "kpi", "metricas", "coorte",
                 "cohort", "funil", "retencao", "teste a/b", "estatistica", "correlacao",
                 "tendencia", "dataset"),
        quality_criteria=(
            "Métrica com definição escrita, fonte e fórmula",
            "Período e tamanho de amostra declarados",
            "Correlação não é apresentada como causalidade",
            "Números reproduzíveis a partir de consulta ou script",
        ),
        recommended_tools=("SQL", "Python (pandas)", "planilhas"),
        reference_skills=("dataviz", "anthropic-skills:xlsx"),
        verification_procedures=(
            "Recalcular um valor por um caminho independente e comparar",
            "Checar nulos, duplicados e intervalos impossíveis",
            "Declarar limitações e incerteza junto da conclusão",
        ),
    ),
    DomainSpec(
        id="bi",
        name="Business intelligence",
        signals=("power bi", "powerbi", "tableau", "looker", "qlik", "modelo semantico",
                 "relatorio gerencial", "cubo", "olap", "indicadores gerenciais",
                 "business intelligence", "bi"),
        quality_criteria=(
            "Uma medida única por indicador, definida no modelo semântico",
            "Filtros e segmentações com comportamento documentado",
            "Horário de atualização e fonte visíveis no relatório",
            "Acesso por perfil respeitando dados sensíveis",
        ),
        recommended_tools=("Power BI", "Tableau", "Looker", "planilhas"),
        reference_skills=("dataviz", "anthropic-skills:xlsx"),
        verification_procedures=(
            "Conferir os totais do relatório contra a consulta na origem",
            "Testar combinações de filtros e o caso sem dados",
            "Validar com a pessoa de negócio uma amostra dos números",
        ),
    ),
    DomainSpec(
        id="redes_infraestrutura",
        name="Redes e infraestrutura",
        signals=("rede", "roteador", "switch", "vlan", "firewall", "dns", "dhcp", "vpn",
                 "servidor", "infraestrutura", "docker", "kubernetes", "nuvem", "cloud",
                 "backup", "monitoramento", "latencia", "tcp"),
        quality_criteria=(
            "Mudança com janela, plano de rollback e impacto descritos",
            "Configuração versionada e reproduzível",
            "Acesso com privilégio mínimo",
            "Monitoramento e alerta para o que foi alterado",
        ),
        recommended_tools=("CLI do equipamento", "Ansible ou Terraform", "ferramentas de captura de pacotes",
                           "sistema de monitoramento"),
        reference_skills=("systematic-debugging", "security-review"),
        verification_procedures=(
            "Testar conectividade do ponto de origem até o destino",
            "Confirmar o rollback num ambiente de teste antes da mudança real",
            "Verificar logs e métricas logo após a mudança",
        ),
    ),
    DomainSpec(
        id="ciberseguranca",
        name="Cibersegurança",
        signals=("seguranca", "vulnerabilidade", "pentest", "malware", "phishing", "autenticacao",
                 "criptografia", "cve", "exploit", "ameaca", "lgpd", "hardening", "owasp",
                 "sast", "dast", "incidente de seguranca"),
        quality_criteria=(
            "Achado com severidade, evidência reproduzível e recomendação",
            "Escopo e autorização declarados antes de qualquer teste",
            "Segredos nunca aparecem em logs ou relatórios",
            "Correção priorizada por risco, não por facilidade",
        ),
        recommended_tools=("Nmap", "Burp Suite", "OWASP ZAP", "Semgrep"),
        reference_skills=("security-review",),
        verification_procedures=(
            "Reproduzir o achado com o mínimo de ação necessária",
            "Confirmar que a correção fecha o vetor original",
            "Revisar o relatório para remover segredos e dados pessoais",
        ),
    ),
    DomainSpec(
        id="ux_ui",
        name="UX/UI",
        signals=("ux", "ui", "interface", "usabilidade", "wireframe", "prototipo",
                 "fluxo do usuario", "acessibilidade", "design de interface", "layout", "tela",
                 "dashboard", "design system", "figma"),
        quality_criteria=(
            "Tarefa principal do usuário concluída sem ajuda",
            "Contraste e foco visível conforme acessibilidade",
            "Estados de vazio, carregamento e erro definidos",
            "Mesmo padrão de componente em todas as telas",
        ),
        recommended_tools=("Figma", "verificador de contraste", "navegador com leitor de tela"),
        reference_skills=("frontend-design", "web-design-guidelines", "vectorlab-ux-skills:ux-audit"),
        verification_procedures=(
            "Testar o fluxo principal só com teclado e com leitor de tela",
            "Checar contraste e alvos de toque em 375px e 1280px",
            "Observar pelo menos uma pessoa usuária realizando a tarefa",
        ),
    ),
    DomainSpec(
        id="automacao",
        name="Automação",
        signals=("automatizar", "automacao", "script", "cron", "agendar", "agendamento",
                 "workflow", "webhook", "integracao", "rpa", "bot", "n8n", "tarefa recorrente",
                 "job agendado"),
        quality_criteria=(
            "Execução idempotente ou com trava contra duplicidade",
            "Falha notificada, nunca silenciosa",
            "Credenciais fora do código, em cofre de segredos",
            "Modo de simulação (dry-run) antes da ação real",
        ),
        recommended_tools=("cron ou Agendador de Tarefas", "n8n", "scripts Python", "cofre de segredos"),
        reference_skills=("schedule", "systematic-debugging"),
        verification_procedures=(
            "Executar em modo de simulação e comparar com o efeito previsto",
            "Forçar uma falha e confirmar que o alerta chega",
            "Rodar duas vezes seguidas e checar ausência de duplicidade",
        ),
    ),
    DomainSpec(
        id="pesquisa_tecnica",
        name="Pesquisa técnica",
        signals=("pesquisa", "pesquisar", "benchmark", "estado da arte", "literatura",
                 "revisao bibliografica", "prova de conceito", "poc", "comparar tecnologias",
                 "investigar alternativas"),
        quality_criteria=(
            "Cada afirmação com fonte rastreável e data",
            "Alternativas comparadas com os mesmos critérios",
            "Incertezas e lacunas declaradas",
            "Fato verificado separado de opinião",
        ),
        recommended_tools=("navegador", "gerenciador de referências"),
        reference_skills=("anthropic-skills:deep-research",),
        verification_procedures=(
            "Abrir a fonte primária de cada número citado",
            "Refazer o benchmark com a mesma entrada e comparar",
            "Checar se as fontes são recentes para o assunto",
        ),
    ),
    DomainSpec(
        id="documentacao",
        name="Documentação",
        signals=("documentar", "documentacao", "manual", "guia", "readme", "tutorial",
                 "especificacao", "runbook", "onboarding", "wiki", "sop"),
        quality_criteria=(
            "Público-alvo e objetivo declarados no início",
            "Exemplos executáveis e verificados",
            "Termos usados de forma consistente",
            "Links e caminhos de arquivo válidos",
        ),
        recommended_tools=("Markdown", "gerador de site estático", "verificador de links"),
        reference_skills=("writing-guidelines", "anthropic-skills:docs"),
        verification_procedures=(
            "Executar os exemplos copiados do texto",
            "Validar links e caminhos de arquivo",
            "Pedir revisão a quem não escreveu o texto",
        ),
    ),
    DomainSpec(
        id="gestao_projetos",
        name="Gestão de projetos",
        signals=("cronograma", "roadmap", "escopo", "backlog", "sprint", "prazo", "risco",
                 "marco", "milestone", "stakeholder", "kanban", "orcamento", "dependencias"),
        quality_criteria=(
            "Escopo com critério de aceite verificável por entrega",
            "Riscos com dono e plano de mitigação",
            "Dependências e caminho crítico explícitos",
            "Status baseado em fatos, não em percepção",
        ),
        recommended_tools=("planilha", "quadro kanban", "ferramenta de gestão de projetos"),
        reference_skills=("writing-plans", "anthropic-skills:xlsx"),
        verification_procedures=(
            "Conferir se cada entrega tem critério de aceite verificável",
            "Checar datas contra as dependências",
            "Revisar riscos abertos com o responsável por cada um",
        ),
    ),
    DomainSpec(
        id="ia",
        name="IA e modelos de linguagem",
        signals=("modelo de linguagem", "llm", "prompt", "embedding", "rag", "agente de ia",
                 "fine tuning", "avaliacao de modelo", "inteligencia artificial",
                 "machine learning", "aprendizado de maquina", "classificador"),
        quality_criteria=(
            "Conjunto de avaliação separado, com casos reais",
            "Saída do modelo tratada como dado não confiável até revisão",
            "Custo e latência medidos por tarefa",
            "Dados sensíveis não enviados sem base legal e consentimento",
        ),
        recommended_tools=("APIs de modelo de linguagem", "frameworks de avaliação"),
        reference_skills=("claude-api",),
        verification_procedures=(
            "Rodar o conjunto de avaliação antes e depois da mudança",
            "Medir a taxa de saídas fora do formato esperado",
            "Revisar à mão uma amostra das saídas",
        ),
    ),
)


def build_default_registry() -> DomainRegistry:
    """Registro novo com os domínios padrão. Use cópias em testes para não poluir o global."""
    registro = DomainRegistry()
    for spec in _BUILTIN_DOMAINS:
        registro.register(spec)
    return registro


#: Registro usado quando ``identify_domains`` não recebe outro.
DEFAULT_REGISTRY: DomainRegistry = build_default_registry()


def register_domain(spec: DomainSpec, registry: DomainRegistry | None = None) -> DomainSpec:
    """Atalho para registrar um domínio no registro padrão (ou no informado)."""
    return (registry or DEFAULT_REGISTRY).register(spec)


# ------------------------------------------------------------- identificação
@dataclass(slots=True)
class DomainMatch:
    domain_id: str
    name: str
    terms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"domain_id": self.domain_id, "name": self.name, "terms": list(self.terms)}


@dataclass(slots=True)
class DomainIdentification:
    #: ``"indefinido"`` se nada foi reconhecido; senão, o id do domínio mais provável.
    label: str
    #: Domínios reconhecidos, do mais provável ao menos provável.
    domains: list[DomainMatch] = field(default_factory=list)

    @property
    def indefinido(self) -> bool:
        return not self.domains

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "domains": [d.to_dict() for d in self.domains]}


def _contem_termo(texto_dobrado: str, termo: str) -> bool:
    """Casa termo inteiro (não substring): 'ui' não casa dentro de 'quiser'."""
    return re.search(rf"(?<!\w){re.escape(fold(termo))}(?!\w)", texto_dobrado) is not None


def identify_domains(goal: str, registry: DomainRegistry | None = None) -> DomainIdentification:
    """Indica os domínios prováveis do objetivo, com os termos que os justificaram.

    Ordenação: mais termos casados primeiro; empate resolvido pela ordem de
    registro. Se nenhum termo casar, devolve ``label == "indefinido"``.
    """
    registro = registry if registry is not None else DEFAULT_REGISTRY
    texto = fold(goal or "")
    encontrados: list[DomainMatch] = []
    for spec in registro:
        termos = list(dict.fromkeys(t for t in spec.signals if _contem_termo(texto, t)))
        if termos:
            encontrados.append(DomainMatch(spec.id, spec.name, termos))
    encontrados.sort(key=lambda m: -len(m.terms))  # sort é estável: preserva ordem de registro
    rotulo = encontrados[0].domain_id if encontrados else INDEFINIDO
    return DomainIdentification(label=rotulo, domains=encontrados)
