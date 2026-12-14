# Central de Integrações — NEXUS

Este documento descreve o que está **implementado e testado**, o que está
implementado mas **não foi validado** contra o provedor real, e o que fica fora
do escopo. Nada aqui é apresentado como funcional sem ter sido executado.

## 1. O que existe

| Camada | Arquivo | Papel |
|---|---|---|
| Conectores | `agent/integration_connectors.py` | Protocolo HTTP, validação, limites, normalização |
| Central | `agent/integration_center.py` | Estados, cofre, autorização, uso, limites, orquestrador |
| Rotas | `agent/integration_api.py` | `GET/POST /api/integrations/*` |
| Painel | `agent/dashboard.py` | Guardas de loopback/Host/Origin/CSRF, vista **Integrações** |
| Importação | `agent/importers/` | Exportações ChatGPT/Claude: detecção, estágio, consolidação |

## 2. Estados (7, derivados do registro — nunca de uma lista fixa)

`Desconectada` · `Aguardando autorização` · `Conectada` · `Funcionando` ·
`Com erro` · `Credencial expirada` · `Configuração incompleta`

O estado é recalculado a cada leitura a partir de: configuração presente?,
segredo selado?, autorizado?, último teste ok?, último erro (401/403 →
credencial expirada).

## 3. Conectores

### Modelos e repositórios (sem validação contra o provedor real)

| Provedor | Operações |
|---|---|
| `openai` | `list_models`, `complete` |
| `openai_compatible` | idem (chat/completions), para endpoint local/compatível |
| `anthropic` | `list_models`, `complete` |
| `gemini` | `list_models`, `complete` |
| `github` | leitura de repo/contents/branches/commits/issues/PRs/CI; escrita `create_issue`, `create_branch`, `create_pull_request` |

O transporte, o mapeamento de erro (401/403 → credencial, 429 → taxa, 500 → erro
HTTP), a recusa de redirect cross-origin e o limite de tamanho de resposta estão
cobertos por testes com `urlopen` falso. A URL final e o formato da resposta de
cada provedor só são confirmados quando o usuário testa com a própria
credencial; até lá a interface os mostra como `Desconectada`, nunca como
`Funcionando`.

### Armazenamento e exportações

| Provedor | Operações | Observação |
|---|---|---|
| `local_storage` | `list_files`, `read_file`, `write_file` (escrita exige aprovação) | contenção de caminho, sha256 por operação |
| `chatgpt_export`, `claude_export` | `inspect_export` (leitura), `import` (escrita) | **importação manual autorizada**; `automatic_sync: False` declarado no manifesto e afirmado em cada resposta |

O `import` está em `write_operations`: a Central exige `approved=true` antes de
tocar no arquivo. A consolidação na memória acontece só numa segunda chamada com
`approve=true` — a primeira devolve `pending_review` com pré-visualização dos
itens. Suporta `.json` e o `.zip` oficial (`conversations.json` dentro), lido
direto do arquivo sem extrair cópia para o disco.

## 4. Cofre de credenciais

`SecretVault` (em `integration_center.py`):

- Chave mestra de `NEXUS_VAULT_KEY` (preferencial) ou `<workspace>/secrets/integrations.key`,
  criado com permissão **0600**.
- Arquivo de chave com permissão ampla (0644) é **recusado** (`VaultUnavailable`).
- Credencial selada com Fernet; o registro guarda apenas `sealed` + comprimento + máscara
  (`••••••••`).
- Sem chave disponível, a Central **recusa** a gravação em vez de escrever texto puro.
- Credencial nunca aparece em erro, log de eventos, histórico nem em prompt.

Um teste de isolamento varre todos os arquivos gerados no workspace afirmando
que o segredo fictício não está em nenhum deles.

## 5. Autorização e limites

- **Grants por projeto/agente**: `grant(provider, projects=[], agents=[])`. Uma
  execução sem grant é negada com `grant_denied`; com grant, só os valores
  listados passam.
- **Escrita**: toda operação em `write_operations` exige `approved=true` (403 caso contrário).
- **Limites**: `max_calls_per_day` (429 `limit_exceeded`) e `monthly_budget` (custo estimado).

## 6. Orquestrador

`IntegrationOrchestrator.plan(objetivo, project=, agent=)` devolve passos com
`capability`, `action`, `status: ready|blocked` e `reason` real (ex.:
*"falta configurar…"*, *"aguardando autorização"*, *"fora do grant do projeto"*).
Integração bloqueada aparece com `integration: null` — nunca é sugerida como pronta.

## 7. Isolamento por usuário

1. **Sem `auth_service`** (aplicativo de desktop, uso pessoal): o dono é `local`;
   o isolamento por escopo continua valendo para qualquer outro dono.
2. **Com `auth_service`** (`agent/auth.py`): as rotas `/api/integrations/*`
   exigem sessão de cookie válida e gravam por `org_<id>-usr_<id>`.

Rotas `/api/auth/*` são encaminhadas ao `AuthService.dispatch` pelo painel
(login, logout, refresh, sessões, troca de senha). O CSRF da sessão vai em
`X-Nexus-Auth-CSRF`, separado do `X-Nexus-CSRF` da página.

## 8. Testes

| Arquivo | Cobre |
|---|---|
| `tests/test_integration_center.py` | cofre, máquina de estados, execução, grants, limites, revogação, uso/histórico, isolamento entre donos, orquestrador |
| `tests/test_integration_connectors.py` | transporte, redirect, tamanho, 401/429/500, JSON inválido, erro de rede, conectores de IA/GitHub/locais/exportações, manifesto |
| `tests/test_dashboard_integrations.py` | rotas HTTP, fluxo completo, grant, orquestrador, CSRF/origem, HTML da vista |
| `tests/test_importers.py` | detecção JSON/ZIP, estágio sem consolidação, deduplicação, recusa sem humano, consolidação por projeto |
| `tests/test_dashboard_auth_integrations.py` | sessão obrigatória e isolamento por usuário |

## 9. Fora do escopo atual

| Item | Estado |
|---|---|
| Verificação em rede de OpenAI/Anthropic/Gemini/GitHub | depende da credencial do usuário |
| S3 / Google Drive como armazenamento | não implementado (só `local_storage`) |
| OAuth completo do GitHub na interface | parcial — `agent/integrations.py` tem `OAuthPKCE`, mas a Central usa token |

## 10. Como usar

```bash
python -m agent.desktop              # abre o aplicativo; menu lateral → Integrações

# testes desta área
python -m unittest tests.test_integration_center tests.test_integration_connectors \
    tests.test_dashboard_integrations tests.test_importers \
    tests.test_dashboard_auth_integrations
```

Chave do cofre (opcional, recomendada em uso real):

```bash
export NEXUS_VAULT_KEY="$(python -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())')"
```
