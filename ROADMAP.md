# Roadmap

## V1 — implementada

- entidades endereçáveis, SQLite e event log;
- checkpoints, handoff e deltas por evento;
- Context Compiler com orçamento;
- roteador, modelo mock, ferramentas locais e cache;
- métricas, demo e testes.
- adapter OpenAI compatível e configuração por ambiente;
- análise AST nativa para Python, verificador e reconstrução do banco;
- CLI para inicialização, estado, análise, verificação e rebuild.

## V2 — implementada

- **Indexação multilíngue:** Python, Java, C#, JavaScript e TypeScript, com Tree-sitter opcional e indexador nativo de fallback.
- **Integração GitHub:** adapter configurável para issues, pull requests, branches, commits e comentários; tokens somente por ambiente e operações de escrita exigindo política explícita.
- **Integrações REST genéricas:** catálogo de ferramentas com autenticação configurável, timeout, retry limitado, validação de schema e auditoria de chamadas.
- **Política avançada de custo:** comparar fornecedores e modelos por capacidade, preço, latência e orçamento restante antes de cada chamada.
- **Compactação hierárquica:** resumos por tarefa, módulo, versão e projeto, preservando referências para eventos originais.
- **Retenção de memória:** promover e rebaixar informações entre memória quente, morna e fria com regras auditáveis.
- **CLI operacional completa:** criar, editar, relacionar e concluir tarefas, decisões, fatos, bugs, arquivos e checkpoints sem escrever Python.
- **OAuth para integrações:** fluxo seguro de autorização, armazenamento protegido de tokens, renovação e revogação; nunca registrar segredos no event log.
- **Validação da V2:** contratos externos são testáveis sem credenciais; ativação real usa variáveis de ambiente e política explícita de escrita.

## V3 — implementada

- **Orquestração multiagente:** planner, executor, verifier e memory writer independentes, com contratos de entrada e saída e isolamento de contexto.
- **Execução concorrente:** fila SQLite persistente, retomada após falha, idempotência, cancelamento, retry e workers locais concorrentes; o contrato permite trocar o executor por workers remotos.
- **Embeddings opcionais:** habilitar somente quando busca lexical, relações e símbolos forem insuficientes; medir precisão, custo e latência antes de ativar por padrão.
- **Interface gráfica:** painel local para tarefas, memória, decisões, bugs, checkpoints, custos, economia de tokens, ferramentas e handoffs.
- **Conectores adicionais:** cliente REST genérico e contratos isolados para serviços externos; conectores específicos podem ser adicionados sem alterar o núcleo.
- **Governança:** permissões por ferramenta, confirmação para ações destrutivas, trilha de auditoria, mascaramento de segredos e limites por projeto.
- **Avaliação contínua:** conjunto de cenários para medir continuidade, seleção de contexto, regressões, custo e qualidade entre modelos.
- **Validação da V3:** a demo avançada percorre indexação, fila persistente, quatro papéis de agente, governança e avaliações.
- **Integração AOP (3.1.0):** contratos Markdown do Obsidian com Contexto, Responsabilidades, Requisitos e HITL; validação, sincronização incremental por hash, origem rastreável, redação de segredos conhecidos e compilação de contexto isolada por projeto.

## Próximas integrações dependentes de ambiente

- Homologar GitHub contra uma conta/repositório escolhido pelo usuário.
- Homologar OAuth contra um provedor e callback registrados pelo usuário.
- Substituir workers locais por transporte remoto quando houver infraestrutura definida.
- Comparar um provedor real de embeddings contra o baseline lexical antes de ativá-lo.
- Empacotar o painel para implantação somente quando houver ambiente e política de acesso definidos.

## Fora de escopo até haver necessidade comprovada

- Treinar um modelo próprio.
- Tornar banco vetorial obrigatório.
- Substituir o event log por memória gerada apenas por LLM.
- Executar ações destrutivas sem política e autorização explícitas.

## NEXUS — fases concluídas (28/11/2026)

Evolução incremental do ContextForge, sem reescrita. Arquitetura implementada em `ARCHITECTURE.md`.

- **Fase 0 — Auditoria.** Baseline real medido: 23/23 testes, 77 entidades, 9 projetos, 36 seções AOP. Riscos priorizados e registrados.
- **Fase 1 — Arquitetura e contratos.** Limites Core / Context Intelligence / Provider Gateway, contratos de projeto, tarefa, sessão, mensagem, memória e evento, política de permissões e proveniência, estratégia de migração, testes de contrato C1–C12 e perfis de agente.
- **Fase 2 — Context Core.** Dois defeitos críticos de mascaramento de segredos corrigidos com teste escrito e falhando antes. Mecanismo de migração, contadores que não regridem, seções não reconhecidas reportadas, `ContextPort`, e comandos `backup`, `verify-backup` e `integrity`.
- **Fase 3 — LLM Gateway.** Interface comum, registro, adaptadores, fallback manual completo, metadados de sessão e resposta, tratamento de falha. Papel do MCP vinculado ao servidor; negociação de protocolo em vez de eco.
- **Fase 4 — Adaptive Intelligence e MVP.** Classificação, diagnóstico, reformulação que recusa pedido ilegítimo, avaliação humana. Fluxo de ponta a ponta: projeto → contexto → LLM → resposta → diagnóstico → avaliação → memória.
- **Fase 5 — Knowledge Engine.** Indexação incremental de fontes autorizadas, RAG com citações, benchmark de relevância e latência. A ADR-010 fechou a questão do banco vetorial **com medida**: não se justifica.

### Correções de dívida apontadas pela auditoria

Fechados: ausência de Git, mascaramento de segredos (chaves de dicionário e nomes prefixados), ausência de migração, backup sem ponto de restauração válido, contadores que regrediam, seções do vault descartadas em silêncio, papel MCP auto-declarado, eco de versão de protocolo, escrita no vault sem gate humano, teto de tokens que não era imposto, e compilador legado sem aviso de conteúdo não confiável.

Em aberto: colisão de namespace de proveniência (exige migração sobre dados reais), subsistema `importers/` órfão e sem teste, e dashboard local sem autenticação.

## Requisito de distribuição — instalador único (Fase 11)

Acrescentado ao plano mestre em 28/11/2026. **Nada a implementar antes de a interface funcionar.** Registrado aqui para não se perder:

- Instalador único, com interface e runtime Python embutidos; quem usa não instala dependência à parte. O pacote ser stdlib-only (ADR-002) ajuda, mas não basta: `rg`, `git`, `ruff` e `mypy` são binários externos usados em tempo de execução e precisam de decisão de empacotamento.
- Obsidian passa a ser **opcional**: o NEXUS deve criar e usar a pasta de notas `.md` sem exigir o aplicativo. Hoje `aop-sync` já funciona sobre uma pasta qualquer com a estrutura esperada; falta o caminho que cria a estrutura do zero.
- **O instalador não pode levar segredos, banco, vault nem dados pessoais.** O `.gitignore` já exclui `.ai-agent/`, `*.db`, `*.jsonl` e `.env`; o empacotamento precisa da mesma disciplina, e os caminhos locais ainda presentes na documentação precisam ser parametrizados antes de qualquer distribuição (ver ADR-006).
- No fluxo de copiar e colar, a pessoa usa o serviço de LLM que escolher — que pode exigir conta ou ter limites. Modelos locais exigem avaliação separada.
- Critério de saída da Fase 11 passa a incluir o instalador testado em ambiente limpo.
