# Roteamento de modelos

O roteador inicial usa regras auditáveis:

- consultas de estado são determinísticas;
- arquivos, busca, Git e hashes usam ferramentas locais;
- tarefas semânticas usam `ModelProvider`.

Toda chamada recebe orçamento de contexto. Provedores reais devem entrar como adapters e ler credenciais apenas do ambiente.

