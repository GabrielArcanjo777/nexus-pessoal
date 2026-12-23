# Arquitetura

O NEXUS é um aplicativo local, síncrono e deliberadamente pequeno. O fluxo
central é:

> solicitação → roteador por regras → estado → compilador de contexto →
> modelo/ferramenta → evento, métrica e checkpoint.

O estado em **SQLite** é uma projeção de leitura eficiente. O arquivo **JSONL** é
a trilha append-only que permite reconstruir a versão mais recente de cada
entidade. O backend **PostgreSQL** é opcional (`NEXUS_DATABASE_URL`), com RLS por
organização.

## AOP — Agent-Oriented Project

O contrato canônico do projeto é descrito em Markdown (vault gerenciado ou
externo); o SQLite é só projeção. Cada projeto tem uma entidade central
`PROJ-*` única por slug estável e escopo `aop/<slug>`. É o AOP que preserva
entidades, proveniência e contratos entre sessões — a base da continuidade de
contexto. Veja [`docs/AGENT_ORIENTED_PROJECT.md`](docs/AGENT_ORIENTED_PROJECT.md).

## Camadas

- **Caderno, a tela do dia a dia.** `agent/caderno.py` tem as regras (escolher anotações,
  achar decisão trocada, ler resposta e exportação), `agent/conversa.py` a conversa que
  passa de uma IA para a outra, `agent/conexoes.py` os programas oficiais do Claude e do
  ChatGPT, `agent/ias.py` as IAs por chave, o Ollama e a escolha de quais aparecem, e
  `agent/caderno_web.py` as rotas. IA nova que fala o formato da OpenAI é uma entrada em
  `_por_api()`, uma cor em `rede.js` e um nome na tela; um teste confere os três.
  `agent/obra.py` é o modo Construir: `ler_plano` garante uma dona por arquivo, `_repartir`
  entrega as partes para as IAs livres e `conferir_arquivos` confere sem executar. `agent/previa.py`
  serve o site pronto em outra porta, que para o navegador é outro site, e devolve só os erros. Tudo fica
  em `obras/<slug>/vN/`, fora do banco; projeto apagado leva essa pasta para `lixeira/`. Conversa fica em `caderno/<slug>`, fora do
  escopo do projeto, para não entrar na busca de anotações.
- **`agent/context_core.py` — `ContextPort`.** Interface interna estável sobre
  projeto, AOP, recuperação, compilação, integridade e backup. Fachada fina que
  delega para `aop`, `memory`, `storage` e `compiler`.
- **`agent/migrations.py`.** `PRAGMA user_version` versiona o schema; migrações
  numeradas, idempotentes, em transação, e `migrate()` recusa migração sem
  backfill declarado.
- **`agent/gateway.py` + `agent/adapters.py`.** `ProviderPort` com
  `availability()` sem efeito colateral, registro substituível e erros tipados.
  Adaptadores: `manual` (fluxo assistido, nada sai da máquina), `mock` e `openai`
  (indisponível sem `OPENAI_API_KEY` **e** `OPENAI_MODEL`; não há modelo padrão).
  Sessões e mensagens viram entidades com proveniência; custo é `desconhecido`
  enquanto não medido, nunca `0`.
- **`agent/adaptive.py`.** Classificação de objetivo, diagnóstico de resposta e
  avaliação, por regra determinística e auditável.
- **`agent/knowledge.py` + `agent/benchmark.py`.** Indexação incremental por
  hash, restrita a raízes autorizadas com verificação de contenção; RAG que cita
  fonte e confiabilidade e admite quando nada passa do limiar.
- **`agent/compiler.py`.** Compila o contexto dentro de um orçamento de tokens; o
  teto é conferido depois do empacotamento e imposto por corte, com o que saiu
  registrado em `omitted`.

## Interface

- **Painel (`agent/dashboard.py`).** `http.server` com threads, bind em loopback,
  checagem de Host/Origin e CSRF. Página única; os assets (fontes autorais,
  imagem, template de grafo) são servidos pelo próprio processo.
- **Desktop (`agent/desktop.py`).** Sobe o painel numa porta efêmera do loopback
  e abre uma janela nativa com `pywebview`. Sem porta exposta na rede.
- **Contas (`agent/auth.py`, `agent/auth_runtime.py`).** `argon2id`, sessões,
  papéis owner/admin/member/viewer, proteção CSRF. Uma organização por instância;
  o ator acompanha a requisição (`agent/request_context.py`) e entra nos eventos.
- **Central de Integrações (`agent/integration_center.py`,
  `agent/integration_connectors.py`, `agent/integration_api.py`).** Conectores
  reais (OpenAI, GitHub, importação de exportações do ChatGPT/Claude) com
  credenciais cifradas em repouso (Fernet) num cofre local. Integrações de
  arquivo ficam presas à pasta do workspace; `.ai-agent` (contas, cofre, banco) é
  inacessível. Estado e resultado de teste são sempre reais, nunca simulados.

## Limites de confiança

- Integrações remotas são adapters: sua presença no código não concede acesso.
- Escritas externas ficam bloqueadas por padrão; cada envio exige confirmação.
- Nenhuma chave é armazenada no código; segredos vão para o cofre cifrado ou o
  ambiente, nunca para o banco ou o event log.
- Escrita no vault exige aprovação humana vigente para o arquivo; negada ou
  ausente, a entidade é registrada na memória e o vault não é tocado.
- Conteúdo sinalizado pela guarda de injeção entra em quarentena na sincronização
  do vault; os compiladores carregam o aviso de dado não confiável.
- O `mock` prova o contrato sem chamadas externas; os testes nunca usam rede.

## Decisões de base

- SQLite antes de serviços distribuídos.
- Relações, escopo e metadados antes de embeddings.
- Estimativa de tokens configurável por caracteres antes de tokenizador
  específico.
- Event log como fonte histórica; tabelas como projeção de leitura.
- Contrato AOP canônico em Markdown; SQLite apenas como projeção.
