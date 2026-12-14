# Agent-Oriented Project (AOP)

O ContextForge organiza cada projeto em três pilares obrigatórios e um mecanismo transversal de supervisão humana.

## Pilares

- **Contexto:** objetivo, arquitetura, estado atual, decisões, fontes e restrições.
- **Responsabilidades:** papel do agente, ações permitidas, deveres, limites e proibições.
- **Requisitos:** entregáveis, critérios de aceite observáveis e como verificar os resultados.
- **Human-in-the-Loop:** pontos de aprovação, evidências para revisão e situações que exigem intervenção humana.

Use o arquivo `99 - Templates/Template AOP.md` do vault como contrato inicial. O parser exige os três pilares e a seção `Supervisão humana (HITL)`.

## Fluxo local

1. Criar ou editar os contratos AOP em um vault Markdown (Obsidian é opcional).
2. Validar um contrato: `python -m agent aop-validate --path ".../AOP.md"`.
3. Sincronizar contratos válidos: `python -m agent aop-sync --workspace "<workspace>" --vault "<vault>"`.
4. Compilar contexto de um projeto: `python -m agent aop-compile --workspace "<workspace>" --project "<slug>" --goal "Corrigir a importação" --max-tokens 3500`.

Projetos criados pelo NEXUS usam um vault gerenciado em `<workspace>/vault/`, a menos que um vault externo tenha sido configurado. O contrato é gravado atomicamente em `<vault>/02 - Projetos/<slug>/AOP.md`, com `aop_status: draft`, `aop_version` e proveniência, e então projetado no mesmo `aop/<slug>`. O slug permanece estável mesmo ao editar o nome; não há cadastro paralelo. Um projeto externo já sincronizado pode ser adotado sem duplicação, mas não se inventa Markdown para dados legados que nunca tiveram fonte canônica.

Operações humanas protegidas por CSRF na API local do painel (edição direta do Markdown + `aop-sync` também permanece disponível; nenhum botão dedicado de edição/confirmação AOP foi adicionado à UI nesta etapa):

- `POST /api/projects` — cria contrato + projeção em uma única pipeline recuperável;
- `POST /api/projects/<slug>/update` — edita nome, descrição, caminhos, tipo e fontes no Markdown;
- `POST /api/projects/<slug>/aop` — substitui uma seção obrigatória válida no Markdown;
- `POST /api/projects/<slug>/confirm-aop` — muda `aop_status` para `confirmed`, incrementa `aop_version` e sincroniza;
- `POST /api/projects/<slug>/archive` — arquiva sem apagar Markdown ou event log;
- `POST /api/projects/<slug>/restore` — restaura o mesmo ID estável; `GET /api/projects?include_archived=true` inclui arquivados.

`MemoryService.update_project`, `update_aop_section`, `confirm_aop`, `archive_project` e `restore_project` exigem `human=True`. Esta proteção não substitui a autenticação/tenancy multiusuário que ainda precisa ser conectada ao runtime hospedado.

## Comportamento

- O sincronizador lê somente Markdown com as quatro seções, ignorando templates e pastas ocultas.
- Cada seção vira um fato tipado no SQLite, com escopo, projeto, seção, caminho da fonte, hash, confiabilidade, `contract_status`, `review` e `aop_contract_version`.
- Hash, `contract_status` e `aop_contract_version` iguais resultam em skip; qualquer mudança atualiza o fato existente e preserva o event log.
- Segredos comuns e cabeçalhos Bearer são mascarados antes da persistência.
- O compilador monta um pacote com fatos do escopo do projeto e registra itens omitidos pelo orçamento.
- O vault é a camada editável; a base SQLite é uma projeção local. `aop-sync` somente lê o vault; edições pela API humana gravam atomicamente o Markdown canônico e só depois sincronizam.

## Limites

A integração não lê transcrições JSONL, bancos de navegador, arquivos de autenticação, cookies, tokens ou credenciais. A presença de um adapter externo no ContextForge não autoriza acesso nem escrita. Ações externas, destrutivas ou que alterem produção continuam sujeitas à política de autorização e aprovação humana.
