# NEXUS Pessoal

**Uma memória só para todas as suas IAs.** Claude, ChatGPT, Gemini, DeepSeek, Qwen, Grok e outras. Você guarda as decisões do projeto uma vez;
o NEXUS manda junto em cada pergunta, e a conversa continua mesmo
quando você troca de IA. Os dados ficam no seu computador.

![Tela do NEXUS: a rede com as anotações do projeto e a conversa com o ChatGPT](docs/tela.jpg)

## Em 1 minuto

Cada conversa nova com uma IA começa do zero. O NEXUS guarda o que o projeto já decidiu e
manda junto em cada pergunta, para qualquer IA.

| Medi | Resultado |
|---|---|
| Decisões do projeto que a IA respeitou, trocando de IA a cada pergunta | 9 de 34 sem o NEXUS, 33 de 34 com ele ([MEMORIA.md](docs/MEMORIA.md)) |
| Três IAs num projeto só, contra uma sozinha, em 5 sites pequenos | empate em 40 de 40, por 3 vezes o custo ([PROVA.md](docs/PROVA.md)) |

O segundo número mudou o rumo: várias IAs juntas não compensam em projeto pequeno, então o
centro do NEXUS é a memória.

**Três partes do código para olhar primeiro**

1. **Quais anotações vão em cada pergunta:** `montar`, em [`agent/caderno.py`](agent/caderno.py).
   Projeto pequeno manda todas, menos tarefa de outro assunto. No grande, a busca escolhe o assunto, e as
   decisões entram mesmo quando ela não acha.
2. **Duas IAs nunca mexem no mesmo arquivo:** `ler_plano` e `_fazer`, em
   [`agent/obra.py`](agent/obra.py). O plano que repete arquivo é recusado antes de começar, e o que
   uma IA manda fora dos arquivos dela é jogado fora.
3. **O site pronto roda em outra porta:** [`agent/previa.py`](agent/previa.py). Porta diferente é outra
   origem para o navegador, então o código escrito pela IA não alcança a página, as chaves nem
   as anotações.

Python 3.11, SQLite, sem framework web. O GitHub Actions testa e monta para Windows, macOS e Linux.

## Como foi feito

Programei com IA: a maior parte do código foi escrita pelo Claude Code. As decisões foram minhas: uma memória que serve em qualquer IA, a pessoa escolher quais
usa, cada IA cuidar de uma parte sem mexer na da outra, os dados ficarem no computador e medir
antes de dizer que funciona.

> Software proprietário. Copyright © 2026 Gabriel Arcanjo. Todos os direitos
> reservados. Veja [LICENSE](LICENSE).

---

## Por baixo

O **AOP (Agent-Oriented Project)** é o formato que descreve o projeto para
agentes de IA: [`docs/AGENT_ORIENTED_PROJECT.md`](docs/AGENT_ORIENTED_PROJECT.md) e
[`docs/CONTEXT_COMPILER.md`](docs/CONTEXT_COMPILER.md).

## Usando no dia a dia

O aplicativo abre no **caderno**, a tela simples:

1. Crie um projeto e guarde decisões, tarefas, problemas e informações.
2. Escolha a IA e pergunte. O NEXUS manda junto as decisões do projeto e
   as anotações do assunto; em projeto pequeno, vão todas. Dá para pôr e tirar com um clique.
3. Troque de IA quando quiser: a conversa é a mesma, e uma confere a resposta da outra.
4. **Guardar o que vale** separa as decisões e tarefas da resposta e avisa quando uma
   decisão nova troca uma antiga.

A aba **Rede** mostra o projeto em fios: cada anotação e cada documento solta um feixe, os feixes se
trançam em volta do NEXUS e saem para a IA. Clicar põe ou tira da próxima pergunta, e clicar na IA escolhe quem responde.

Colar um arquivo de notas em cada pergunta acerta tanto quanto o NEXUS (33 de 34 nos dois).
O ganho é não ter esse trabalho: juntar, atualizar, colar de novo e levar a conversa junto.

**Trazer conversas** abre o ZIP exportado do ChatGPT ou do Claude e faz a mesma
separação em conversas antigas.

### Ligar as IAs

**Escolher IAs** define quais aparecem. Começa com Claude e ChatGPT.

| IA | Como liga | Custo |
|---|---|---|
| Claude | programa oficial, [Claude Code](https://code.claude.com/docs/en/setup) | seu plano pago |
| ChatGPT | programa oficial, [Codex](https://developers.openai.com/codex/quickstart?setup=cli) | qualquer plano, com o limite de cada um |
| Gemini | [chave do Google AI Studio](https://aistudio.google.com/apikey) | tem cota grátis |
| DeepSeek | [chave da DeepSeek](https://platform.deepseek.com/api_keys) | por uso |
| Qwen | [chave da Alibaba Cloud](https://modelstudio.console.alibabacloud.com/) | por uso |
| Grok | [chave da xAI](https://console.x.ai/) | por uso |
| OpenRouter | botão **Entrar**, sem copiar chave | grátis nos modelos `free`, com limite por dia |
| Ollama | [programa](https://ollama.com/download) que roda Qwen, DeepSeek e outros no seu computador | grátis, sem chave |

**Jeito mais fácil de começar:** entrar no OpenRouter. Um login só já liga Gemini, DeepSeek,
Qwen e Grok, começando pelos modelos grátis quando existem. Se depois você colar a chave de
uma delas, a chave própria passa na frente.

**Com programa oficial**, o login acontece no site da empresa; o NEXUS não vê nem guarda
senha ou token. As perguntas rodam numa pasta vazia, com as ferramentas que mexem no
computador desligadas.

**Pesquisar na internet** (Claude e ChatGPT) deixa a IA procurar em sites antes de responder e
trazer os links. É a pesquisa da própria empresa, só isso: ela continua sem mexer no computador. A pergunta demora mais e gasta
mais do plano. Lista que vem em
tabela sai em **Baixar planilha**; **Trazer mais** continua a lista, e **Baixar tudo** junta as tabelas da conversa sem repetir.

**Anotar sozinha** deixa a IA guardar no projeto o que a resposta trouxe de novo, e a próxima IA já
recebe. Mudar uma decisão que existe continua sendo da pessoa: a tela mostra a antiga e pergunta.
Os dois vêm ligados e dá para desligar embaixo da pergunta.

**Com chave**, o NEXUS confere a chave com a empresa e guarda cifrada, fora do banco: no
Windows pela proteção da sua conta (DPAPI), nos outros sistemas num cofre local. Ela não
volta para a tela, e dá para apagar em **Trocar chave**.

**Em conjunto** põe de 2 a 4 IAs na mesma pergunta:

- todas recebem o mesmo contexto e nenhuma vê a resposta da outra;
- a que você escolher junta tudo numa resposta só, sem saber qual das respostas é a dela;
- nenhuma decisão do projeto muda na junção: quem propôs mudar aparece em "Onde discordaram";
- se uma falhar ou travar, as outras seguem, e só a resposta juntada entra na conversa.

Cada pergunta conta no limite de todas.

**Construir** põe de 2 a 4 IAs para fazer um projeto só, cada uma com a sua parte:

1. Uma planeja: divide o pedido em partes e escreve o que precisa ser igual em todas. Nada
   começa antes de você aprovar.
2. Todas constroem ao mesmo tempo. **Cada arquivo tem uma dona só**, e o NEXUS recusa o que
   uma IA mandar fora dos arquivos dela. Se uma cair, outra assume a parte.
3. O NEXUS confere se encaixou (código que não abre, ligação para arquivo que não existe) e
   uma IA revisa. O que não encaixa volta para conserto uma vez; o que sobrar aparece na tela.

Dá para parar e continuar sem refazer o que está pronto, pedir mudanças, abrir a pasta ou
baixar o ZIP. Cada construção é uma versão nova, e a anterior fica guardada. **Ver
funcionando** abre o site pronto dentro do NEXUS e mostra os erros que só aparecem rodando.
Ele roda separado: não alcança a página do NEXUS, as chaves nem as anotações. Fora essa
prévia, nada do que as IAs escrevem é executado.

Vale a pena? Em 5 sites pequenos, não: uma IA sozinha acertou o mesmo (40 de 40
checagens), em 97 s contra 163 s e por um terço do custo. Os números e os limites da
medida estão em [docs/PROVA.md](docs/PROVA.md).

### Skills

O botão **Skills** abre 51 guias prontos em 9 áreas: programação, arquitetura, nuvem, redes,
automação, cyber e conformidade, aprendizado, tela e texto, planejar e entregar. São de quem
faz a ferramenta ou de devs conhecidos: AWS, HashiCorp, Grafana, GitHub, Vercel, Supabase,
Sentry, OpenAI, Anthropic, Superpowers, Matt Pocock e outros. Dois são daqui: LGPD no código
e Prova e certificação.

A escolha é por projeto, até 4 de cada vez, e vale em todas as IAs, no Em conjunto, no
Construir e no copiar e colar. O guia vai como texto junto do pedido: não roda nada. Nenhum vem ligado, e a tela mostra
quantos tokens cada um soma: em geral uma ou duas bastam.

Muda a resposta? Em 8 pedidos com o mesmo modelo, com a lista do que conferir escrita antes:
61 de 80 itens sem o guia e 72 de 80 com ele. No Zabbix deu empate, 10 de 10.

Dá para ler cada guia no app, com o link do original, a versão e a licença. Toda segunda, o
`skills.yml` compara com os originais e abre um PR quando algum muda. Nada entra sem ser lido.
Para mexer na lista: `scripts/trazer_skills.py`.

### Documentos e temperatura

**Documentos** guarda o texto de PDF, Word, Excel, PowerPoint e arquivos de texto no projeto, e toda IA
recebe. Dá para soltar o arquivo na janela. Vão até 60 mil letras por pergunta; o que passa é cortado, e
a tela diz quanto coube. Imagem e PDF escaneado não têm texto para ler.

**Temperatura** vai de exata a criativa, uma para cada IA. Por chave, no OpenRouter e no Ollama é o número
de verdade. O Claude Code e o Codex não deixam mudar: neles o NEXUS pede por escrito.

**Copiar e colar** monta o texto para usar em qualquer outra IA.

O painel antigo, com planejador, integrações e gateway, saiu do menu e continua no endereço
`/painel`, com os mesmos projetos. Com `NEXUS_DESKTOP_AUTH=1` só o painel completo abre.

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
ruff check agent tests scripts app_main.py    # lint
```

## Onde ficam os dados

No primeiro uso, o aplicativo cria a pasta `~/.nexus-pessoal/` (ou o caminho em
`NEXUS_HOME`), acessível só pela sua conta, com o banco local e os eventos.

**O que sai da máquina:** quando você pergunta, vão para a IA escolhida a pergunta, as
anotações acesas na rede e a conversa até ali. Mais nada, e só quando você pergunta. Com o
Ollama, nem isso sai. DeepSeek responde de servidores na China, e a cota grátis do Gemini
deixa o Google usar o que você manda para melhorar os produtos dele.

Ao atualizar o aplicativo, uma migração de banco só roda
depois de um backup verificado em `~/.nexus-pessoal/.ai-agent/backups/`.

## Modelo de segurança

- O painel escuta apenas em `127.0.0.1`, numa porta escolhida pelo sistema a cada
  abertura; nada fica exposto na rede.
- Toda escrita exige cliente loopback, `Host` e `Origin` conhecidos e o token
  CSRF da página; leituras conferem o `Host` (bloqueia DNS rebinding). Um site
  aberto no navegador não consegue acionar o NEXUS nem abri-lo dentro de uma moldura.
- O que a IA escreve é tratado como texto: nada vira HTML nem comando. Ela roda numa
  pasta vazia, sem ferramentas para mexer no computador.
- O aplicativo é de uso pessoal e não pede login por padrão. Em computador
  compartilhado por várias contas, defina `NEXUS_DESKTOP_AUTH=1` para exigir
  login. A conta do dono é criada a partir do código:
  `python -m agent create-admin --workspace ~/.nexus-pessoal --email voce@exemplo.com --name "Seu nome"`.
- Credenciais de integrações ficam cifradas em repouso (Fernet) e nunca entram no
  banco, nos logs ou em prompts.

## Licença

Proprietário. Nenhuma permissão de uso, cópia, modificação ou distribuição é
concedida. Para licenciamento, consulte [LICENSE](LICENSE).
