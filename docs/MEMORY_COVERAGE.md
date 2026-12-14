# Cobertura de fontes de memória

Inventário local realizado em 27/11/2026. Este relatório registra disponibilidade e uso observado; não afirma que históricos incompletos sejam integrais.

## Fontes encontradas

| Fonte | Evidência local | Estado no ContextForge | Limites |
|---|---|---|---|
| Obsidian | `%USERPROFILE%\Documents\Agent-Oriented-Memory` | Sincronizado para SQLite pelo adaptador AOP: 9 contratos de projeto e notas globais do vault. Os arquivos Markdown permanecem como fonte humana editável. | A base local guarda uma projeção rastreável; conferir a nota original antes de tratar uma informação como atual. |
| ChatGPT | `%USERPROFILE%\Downloads\Documentos\memoria_transferencia_chatgpt_2026-09-27_v2.txt` (20.507 bytes) | A vault contém um índice que o identifica como resumo de transferência; não há evidência de importação desse texto como entidades do ContextForge. | O próprio índice da vault informa que é um resumo recuperável, não transcrição integral, e que chats arquivados não estão incluídos. |
| Claude Code | `%USERPROFILE%\.claude\projects\` | Existem memórias locais e transcrições JSONL. A base do ContextForge não contém entidades com origem de importação Claude; as notas já curadas na vault são a fonte atualmente sincronizada. | Transcrições brutas não foram importadas; podem conter saídas de ferramentas, dados sensíveis e informação desatualizada. |
| Codex | `%USERPROFILE%\.codex\sessions\` | Há rollouts locais, mas não há entidades de origem Codex na base atual. | Os arquivos locais não demonstram cobertura integral do histórico de conversas do ChatGPT/Codex. A sessão ativa não é importada automaticamente. |
| ContextForge | `%USERPROFILE%\Downloads\contextforge-extract\.ai-agent\agent.db` e `events.jsonl` | Base SQLite existente com log JSONL local; o estado ativo de projetos vem dos contratos AOP sincronizados. | O log representa eventos persistidos no runtime, não todas as conversas dos provedores. |

## Estado observado

- O vault contém 9 contratos AOP de projetos; a sincronização atual os reconhece e mantém suas fontes Markdown.
- Dois registros antigos de projeto sem contrato correspondente foram marcados como órfãos e não entram no mapa de projetos ativos.
- O mapa de conhecimento é derivado de relações, contratos e entidades persistidas. Nenhum agente é apresentado como operacional sem eventos reais de integração.
- O arquivo de transferência do ChatGPT existe, mas ainda não foi ingerido como memória estruturada. A origem não deve ser confundida com um export completo.
- Há dados locais do Claude Code e do Codex, mas as transcrições não foram ingeridas. A ausência de entidades de importação é deliberada até que conteúdo seja revisado, classificado e tenha proveniência preservada.
- Credenciais, cookies, tokens, bancos internos de navegador e arquivos de autenticação não fazem parte deste inventário de importação.

## Próxima etapa segura de consolidação

Importar somente resumos revisados ou seleções explícitas de conversas, por meio do staging de importação existente. Cada item deve manter fonte e data, classificação (fato, decisão, hipótese ou preferência), projeto, confiança e estado de revisão. Conflitos devem permanecer pendentes para revisão humana; o processo não deve promover sugestões a decisões aprovadas.
