# Protocolo de memória

Cada mudança gera um evento JSONL contendo tipo, entidade, instante e payload. O estado compacto usa entidades tipadas e relações por ID. Checkpoints guardam objetivo, tarefa atual, tarefas abertas/concluídas recentes, bugs e próxima ação; não copiam conversas ou logs.

Memória quente é o `ContextPackage`; memória morna são entidades SQLite; memória fria é o log e checkpoints antigos.

