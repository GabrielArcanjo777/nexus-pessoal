# A memória ajuda?

Medido em 23/12/2026: 8 pedidos em 2 projetos inventados, trocando de IA a cada pergunta (Claude Sonnet e Claude Haiku). As 34 checagens foram escritas antes das respostas, e cada uma vem de uma decisão ou informação do projeto.

| Como a pergunta chegou | Acertos |
|---|---|
| Conversa nova, só a pergunta | 9 de 34 |
| NEXUS | 32 de 34 |
| NEXUS, depois do conserto abaixo | 33 de 34 |
| Todas as notas coladas à mão em cada pergunta | 33 de 34 |

## O que ela mostra

- Sem as notas a IA chuta com confiança: outro preço, outro prazo, outro banco de dados.
- **O NEXUS não responde melhor do que um arquivo de notas bem cuidado e colado toda vez.** O que ele tira é o trabalho: juntar as notas, trocar a decisão velha pela nova, colar de novo em cada IA e levar a conversa junto.
- Isso custa: somando os 8 pedidos, foram uns 11 mil tokens de entrada contra 4 mil do arquivo colado, porque a conversa vai junto.

## O defeito que ela achou

Em "Que horários de sessão eu ofereço numa quarta-feira?", o NEXUS deixou de fora "A clínica abre às 7h": a busca é por palavra e não ligou as duas. A IA avisou que não sabia a que horas abria e supôs 8h.

Agora, em projeto pequeno (até uns 700 tokens de notas), as decisões, as informações e os problemas abertos vão todos. O filtro só entra quando o projeto cresce. Só essa pergunta foi refeita, com a mesma checagem.

## O que ela não diz

- Foi uma rodada só, com projetos de 32 e 34 notas. Projeto grande, onde o filtro trabalha, ainda não foi medido.
- As duas IAs são da mesma empresa. Falta repetir com ChatGPT e Gemini.
- Quem escreveu as notas, os pedidos e as checagens foi quem fez o app.
