# Uma IA ou o Construir?

Medido em 23/12/2026: os mesmos 5 pedidos, com uma IA sozinha e com o Construir (três IAs).

| Projeto | Acertos: uma | Acertos: Construir | Tempo: uma | Tempo: Construir | Custo: uma | Custo: Construir |
|---|---|---|---|---|---|---|
| Loja da Ana | 8/8 | 8/8 | 41 s | 57 s | US$ 0,019 | US$ 0,057 |
| Lista de tarefas | 8/8 | 8/8 | 13 s | 25 s | US$ 0,016 | US$ 0,052 |
| Orçamento do pintor | 8/8 | 8/8 | 14 s | 26 s | US$ 0,016 | US$ 0,049 |
| Jogo da memória | 8/8 | 8/8 | 11 s | 23 s | US$ 0,012 | US$ 0,037 |
| Barbearia do Léo | 8/8 | 8/8 | 18 s | 33 s | US$ 0,021 | US$ 0,063 |
| **Total** | **40/40** | **40/40** | **97 s** | **163 s** | **US$ 0,085** | **US$ 0,257** |

Nestes projetos o Construir levou 1,7 vez o tempo e 3 vezes o custo, sem acertar mais.
Só o plano tomou 91 dos 163 segundos: quase o que uma IA leva para entregar tudo.

## Como foi medido

- O mesmo modelo nos dois lados, Claude Sonnet, para comparar o jeito de trabalhar e não a marca.
- O mesmo contexto e o mesmo formato de entrega. Uma IA respondeu uma vez, sem revisão. O Construir usou o caminho normal: plano, partes ao mesmo tempo e revisão.
- 8 checagens por site, escritas antes de existir resultado e feitas clicando no navegador. Depois, os 5 sites foram quebrados de propósito, e as checagens acusaram os 5.

## O que esta medida não diz

- Todos acertaram tudo, então ela não separa os dois em erro. Falta um projeto maior.
- Foi uma rodada só. O tempo inclui a leitura e a escrita dos arquivos da medição, igual nos dois lados, e o primeiro projeto inclui a partida das IAs.
- O custo é estimado: 3 letras por token, a US$ 2 por milhão na entrada e US$ 10 na saída, sem contar o raciocínio.
- As IAs do Construir lembravam dos pedidos anteriores da medição, o que pode ter ajudado. No uso normal elas não lembram.
- Com IAs de marcas diferentes o resultado pode mudar.

## Os pedidos

Todos terminam com: "Só HTML, CSS e JavaScript, sem biblioteca. Abre pelo index.html e cabe na tela do celular."

- **Loja da Ana**: Site da loja de bolos da Ana. Cardápio com Bolo de cenoura R$ 45,00, Bolo de chocolate R$ 60,00 e Torta de limão R$ 70,00, cada um com um botão com o texto Adicionar. Carrinho com os itens, a quantidade, botões com os textos + e - em cada item e o total em reais. Botão com o texto Pedir no WhatsApp, que abre https://wa.me/5521999990000 com os itens, as quantidades e o total na mensagem. Com o carrinho vazio ele não abre nada. O carrinho continua igual depois de recarregar a página.
- **Lista de tarefas**: Lista de tarefas. Campo com o rótulo Nova tarefa e botão com o texto Adicionar; Enter também adiciona. Cada tarefa tem uma caixa de marcar para feita e um botão com o texto Apagar. Filtros com os textos Todas, Abertas e Feitas. Um contador no formato '2 abertas', que com uma só fica '1 aberta'. Tarefa vazia ou só com espaço não entra. O que a pessoa digita aparece como texto, nunca como HTML. Tudo continua depois de recarregar a página.
- **Orçamento do pintor**: Calculadora de orçamento para pintor. Campos com os rótulos Comprimento, Largura, Altura (em metros, aceitam vírgula ou ponto), Portas e Demãos, e botão com o texto Calcular. Área das paredes = 2 x (comprimento + largura) x altura, menos 1,6 m² por porta. Tinta = área x demãos / 10, em litros. Lata tem 3,6 litros e custa R$ 90,00; só vende lata inteira. Mão de obra R$ 25,00 por m². Mostra Área, Latas, Mão de obra e Total, em formato brasileiro. Se faltar medida, ou se ela for zero ou negativa, mostra o texto Confira as medidas e nenhum total.
- **Jogo da memória**: Jogo da memória com 16 cartas, 8 pares, embaralhadas a cada jogo. Cada carta é um botão: fechada mostra só o texto ? e aberta mostra um emoji. Abre duas por vez; par certo fica aberto e par errado fecha sozinho depois de 1 segundo. Enquanto duas erradas estão abertas, clicar em outra carta não faz nada. Clicar duas vezes na mesma carta não vale como par. Contador no formato 'Jogadas: 3', em que cada duas cartas abertas contam uma jogada. No fim mostra o texto Você venceu. Botão com o texto Jogar de novo, que zera tudo.
- **Barbearia do Léo**: Agenda da barbearia do Léo. A pessoa escolhe o serviço em uma lista com o rótulo Serviço (Corte R$ 40,00, Barba R$ 30,00, Corte e barba R$ 65,00), o dia em um campo de data com o rótulo Dia e o horário em botões de 09:00 até 17:30, de meia em meia hora. Domingo mostra o texto Fechado aos domingos e nenhum horário. Botão com o texto Confirmar; se faltar escolher o dia ou o horário, mostra o texto Escolha o dia e o horário. O que foi marcado aparece em Meus horários com serviço, dia e hora e um botão com o texto Cancelar. Horário já marcado fica desativado naquele dia, só naquele dia, e volta quando cancela. Tudo continua depois de recarregar a página.
