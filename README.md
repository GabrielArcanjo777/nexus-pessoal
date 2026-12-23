# NEXUS Pessoal

**Workspace de IA local.** Projetos, memória contextual, integrações e um
planejador de contexto, rodando inteiramente na sua máquina — sem nuvem, sem
servidor externo, com os dados sempre no seu computador.

> Software proprietário. Copyright © 2026 Gabriel Arcanjo. Todos os direitos
> reservados. Veja [LICENSE](LICENSE).

---

## O que é

O NEXUS resolve um problema concreto de trabalhar com IA: **o contexto se perde
entre sessões**. Cada nova conversa recomeça do zero. O NEXUS mantém um registro
persistente — projetos, decisões, requisitos, evidências — e compila esse
contexto de forma econômica em tokens quando você vai planejar ou conversar com
um modelo.

A espinha dorsal é o **AOP (Agent-Oriented Project)**: um formato canônico que
descreve o projeto para agentes de IA — entidades, proveniência e contratos —
versionado e sincronizável. É o que permite retomar um trabalho exatamente de
onde parou, com o histórico e as razões preservados. Veja
[`docs/AGENT_ORIENTED_PROJECT.md`](docs/AGENT_ORIENTED_PROJECT.md) e
[`docs/CONTEXT_COMPILER.md`](docs/CONTEXT_COMPILER.md).

## Usando no dia a dia

O aplicativo abre no **caderno**, a tela simples:

1. Crie um projeto e guarde decisões, tarefas, problemas e informações.
2. Escolha Claude ou ChatGPT e pergunte. O NEXUS manda junto só as anotações do assunto.
3. Troque de IA quando quiser: a conversa é a mesma, e uma confere a resposta da outra.
4. **Guardar o que vale** separa as decisões e tarefas da resposta e avisa quando uma
   decisão nova troca uma antiga.

A aba **Rede** mostra o projeto como uma rede neural: cada ponto da entrada é uma
anotação. Clicar põe ou tira da próxima pergunta, e clicar na IA escolhe quem responde.

**Trazer conversas** abre o ZIP exportado do ChatGPT ou do Claude e faz a mesma
separação em conversas antigas.

### Ligar o Claude e o ChatGPT

O NEXUS usa o programa oficial de cada um, com o seu plano e sem chave de API:

| IA | Programa | Plano |
|---|---|---|
| Claude | [Claude Code](https://code.claude.com/docs/en/setup) | pago |
| ChatGPT | [Codex](https://developers.openai.com/codex/quickstart?setup=cli) | qualquer um, com o limite de cada plano |

A tela mostra o comando para instalar e o botão para entrar. O login acontece no site
oficial; o NEXUS não vê nem guarda senha ou token. As perguntas rodam numa pasta
vazia, com as ferramentas que mexem no computador desligadas.

**Outra IA** monta o texto para você copiar e colar em qualquer lugar.

O painel com planejador, integrações e gateway continua em **Painel completo**, com
os mesmos projetos. Com `NEXUS_DESKTOP_AUTH=1` só o painel completo abre.

Senhas e chaves digitadas numa anotação são mascaradas antes de ir para o banco;
telefone e e-mail ficam como a pessoa escreveu.

As regras estão em `agent/caderno.py`, a conversa em `agent/conversa.py`, a ligação com
os programas em `agent/conexoes.py`, as rotas em `agent/caderno_web.py` e a tela em
`agent/static/caderno.html`.

A letra dos títulos, a **Fio**, é própria: um fio passa na mesma altura por todas as letras.
Quem desenha é `scripts/gerar_fonte.py`.

## Recursos

- **Projetos** — um registro central que organiza todo o trabalho.
- **Memória contextual** — busca em decisões, requisitos e evidências, com
  deduplicação por hash de conteúdo e proveniência.
- **Compilador de contexto** — monta o contexto dentro de um orçamento de tokens,
  priorizando o que importa.
- **Central de Integrações** — conectores reais (OpenAI, GitHub, importação de
  exportações do ChatGPT/Claude) com credenciais cifradas em repouso num cofre
  local (Fernet). Nenhuma integração aparece como "funcional" sem ter sido
  testada de verdade.
- **Gateway de modelos** — roteamento entre provedores com fallback manual; cada
  envio externo exige confirmação explícita.
- **Autenticação** — contas com `argon2id`, papéis (owner/admin/membro/leitura),
  proteção CSRF e acesso restrito ao loopback.

## Arquitetura em uma frase

Um servidor HTTP da biblioteca padrão do Python serve um painel de página única;
a persistência é SQLite (com backend PostgreSQL opcional); a interface do desktop
é uma janela nativa (`pywebview`) apontando para `127.0.0.1` numa porta efêmera.
Detalhes em [ARCHITECTURE.md](ARCHITECTURE.md).

## Rodando a partir do código

Requer Python 3.11+.

```bash
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[desktop]"
python -m agent.desktop       # abre a janela do aplicativo
```

Sem o `pywebview` instalado, o comando abre o painel no navegador padrão.

## Aplicativo de desktop

O NEXUS é empacotado como executável nativo (Windows, macOS, Linux) com
PyInstaller. Para montar no seu próprio sistema:

```bash
pip install -e ".[build]"
python scripts/build_app.py      # gera dist/NEXUS/
```

Os três sistemas são montados automaticamente pelo GitHub Actions a cada tag de
versão (`v*`) — veja [`.github/workflows/build.yml`](.github/workflows/build.yml).
Os executáveis ficam disponíveis como artefatos da execução.

> Windows e macOS usam o motor web nativo do sistema. No Linux a janela usa Qt
> WebEngine, instalado pelo próprio `pip` (sem depender do GTK do sistema).
> Sem backend gráfico disponível, o aplicativo abre no navegador padrão.

## Testes e qualidade

```bash
python -m unittest discover -s tests          # suíte completa
ruff check agent tests                         # lint
```

## Onde ficam os dados

No primeiro uso, o aplicativo cria a pasta `~/.nexus-pessoal/` (ou o caminho em
`NEXUS_HOME`), acessível só pela sua conta, com o banco local e os eventos. Nada
sai da sua máquina. Ao atualizar o aplicativo, uma migração de banco só roda
depois de um backup verificado em `~/.nexus-pessoal/.ai-agent/backups/`.

## Modelo de segurança

- O painel escuta apenas em `127.0.0.1`, numa porta escolhida pelo sistema a cada
  abertura; nada fica exposto na rede.
- Toda escrita exige cliente loopback, `Host` e `Origin` conhecidos e o token
  CSRF da página; leituras conferem o `Host` (bloqueia DNS rebinding). Um site
  aberto no navegador não consegue acionar o NEXUS.
- O aplicativo é de uso pessoal e não pede login por padrão. Em computador
  compartilhado por várias contas, defina `NEXUS_DESKTOP_AUTH=1` para exigir
  login. A conta do dono é criada a partir do código:
  `python -m agent create-admin --workspace ~/.nexus-pessoal --email voce@exemplo.com --name "Seu nome"`.
- Credenciais de integrações ficam cifradas em repouso (Fernet) e nunca entram no
  banco, nos logs ou em prompts.

## Licença

Proprietário. Nenhuma permissão de uso, cópia, modificação ou distribuição é
concedida. Para licenciamento, consulte [LICENSE](LICENSE).
