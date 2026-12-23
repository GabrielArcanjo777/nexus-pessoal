# LGPD no código

Para sistema que guarda dado de gente no Brasil. É orientação técnica, não parecer jurídico: caso com multa, criança, saúde ou contrato vai para advogado.

## Antes de criar um campo

- Diga para que serve. Sem finalidade clara, não colete. "Pode ser útil depois" não é finalidade.
- Marque a base legal (art. 7): consentimento, contrato, obrigação legal, legítimo interesse ou outra. Consentimento não é a resposta padrão: para entregar um pedido, a base é o contrato.
- Saúde, biometria, religião, origem racial, opinião política, sindicato e vida sexual são dados sensíveis (arts. 5 e 11). Peça só se o serviço não funciona sem eles, guarde separado e restrinja quem lê.
- Dado de criança ou adolescente segue o melhor interesse dela (art. 14). Pare e avise a pessoa antes de seguir.

## No banco e na API

- Dado pessoal fica em tabela conhecida, para dar para achar, exportar e apagar. Não copie CPF para dez lugares.
- Cada tabela com dado pessoal tem prazo de guarda e uma rotina que apaga de verdade, incluindo cópia, cache, busca e planilha exportada.
- Nada de CPF, telefone, e-mail ou token em log, URL ou ferramenta de análise. Mascare: `***.456.789-**`.
- Cada consulta confere se quem pede pode ver aquele registro, não só se está logado.
- Senha com Argon2id. Conexão sempre com TLS. Dado sensível cifrado também no banco.

## Direitos da pessoa (arts. 18 e 19)

Deixe prontas as rotas para: confirmar que o dado existe, ver, corrigir, levar para outro serviço, apagar o que foi tratado com consentimento, saber com quem foi compartilhado e retirar o consentimento. A declaração completa de acesso sai em até 15 dias. Confira a identidade antes de responder, sem pedir documento a mais.

Apagar a conta apaga ou anonimiza. Só esconder não vale. O que a lei manda guardar, como nota fiscal, fica separado e com o motivo escrito.

## Consentimento

- Caixa desmarcada, uma por finalidade, texto curto dizendo quem usa e para quê.
- Guarde quando, qual versão do texto e como a pessoa aceitou. Retirar é tão fácil quanto dar.
- Mandar dado para serviço de fora (análise, anúncio, e-mail, IA) é compartilhar: conte na política e tenha contrato.

## Se vazar

Incidente com risco ou dano relevante: comunicar a ANPD e as pessoas afetadas em até 3 dias úteis depois de saber que atingiu dado pessoal (art. 48 e Resolução CD/ANPD 15/2024). Prazo maior pode valer para agente de pequeno porte. Por isso o sistema precisa registrar quem acessou o quê e quando.

## Ao entregar

Termine com uma lista curta: dado coletado, para quê, base legal, prazo, quem vê. O que você não souber, pergunte. Não invente base legal nem prazo.
