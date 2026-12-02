# Falas da apresentação, com a tela de cada momento

10 minutos, nesta ordem. Cada bloco traz **o que deve estar na tela** e **uma sugestão de fala** no ritmo de
cerca de 120 palavras por minuto. Usem como base e falem com as próprias palavras: na arguição o professor
percebe quem decorou. Os prints são do ensaio de 01/12; amanhã os números de instância e os horários mudam.

| Ordem | Parte | Tempo | Quem |
|---|---|---|---|
| 1 | Implantação | 1 min | Murilo |
| 2 | Arquitetura | 2 min | Paulo |
| 3 | Comunicação | 2 min | João Felipe |
| 4 | Dados | 1,5 min | Vithor |
| 5 | Falha | 2,5 min | João Felipe |
| 6 | Custo | 1 min | Murilo |

---

## 1. Murilo — Implantação (1 min)

**Tela 1:** o CloudShell com o fim da saída do `bash infra/implantar.sh`.

![Fim da implantação](imagens/08-implantacao-concluida.png)

> "Boa noite. Nosso tema é a simulação de investimentos: o sistema recebe uma carteira de ações e calcula quanto
> ela pode perder em um ano, com um milhão de cenários.
>
> Antes de tudo, a implantação. Tudo o que vocês vão ver foi criado por este script, o `implantar.sh`, que está
> no repositório. Nada foi criado à mão no console. Ele terminou às [horário da tela] e criou as quatro
> instâncias que aparecem aqui: duas do serviço de entrada e duas do serviço de trabalho, uma de cada em
> us-east-1a e us-east-1b."

**Tela 2:** a pilha `siminv` no CloudFormation, aba **Recursos**.

![Pilha no CloudFormation](imagens/05-cloudformation.png)

> "No CloudFormation dá para ver os dezessete recursos da pilha: fila, banco, réplica, balanceador e os grupos de
> instâncias. A senha do banco não está no código: o script gera a senha e guarda no cofre de segredos da AWS,
> e as máquinas acessam os serviços pelo papel LabRole, sem chave nenhuma. Agora o Paulo explica a arquitetura."

---

## 2. Paulo — Arquitetura (2 min)

**Tela:** o diagrama, na página 1 do `docs/arquitetura.pdf`. Vá apontando cada caixa enquanto fala.

![Diagrama](imagens/00-diagrama.png)

> "O nosso requisito principal é este: simular um milhão de cenários demora. Com uma máquina leva uns 26
> segundos. O usuário não pode ficar esperando com a conexão aberta, e se uma máquina cair no meio do cálculo,
> o pedido não pode se perder nem ter uma parte somada duas vezes, porque aí o resultado fica errado.
>
> Por isso escolhemos o padrão entrada, fila e trabalhadores. [aponte o usuário e o balanceador] O usuário
> chega pelo balanceador, que distribui os pedidos entre as duas instâncias do serviço de entrada, uma em cada
> zona. [aponte a entrada e o banco] A entrada grava o pedido no banco PostgreSQL e responde na hora com um
> número de acompanhamento. [aponte a fila] Depois divide o pedido em cinquenta lotes e coloca cada lote como uma
> mensagem na fila SQS. [aponte os trabalhadores] As duas instâncias de trabalho, também uma em cada zona,
> pegam os lotes da fila, simulam e guardam o resultado no S3 e no DynamoDB.
>
> São dois serviços, e cada um é dono dos seus dados: o banco é só da entrada, e o trabalho nem tem acesso de
> rede a ele; quando termina, avisa a entrada pela API.
>
> A alternativa que descartamos foi a entrada chamar o trabalhador diretamente. Se o trabalhador caísse, o
> pedido sumia. Com a fila, o lote fica guardado até alguém terminar.
>
> E o paralelismo acontece em dois níveis: cada máquina roda dois processos ao mesmo tempo, e as duas máquinas
> dividem a fila. Com uma máquina foram 26 segundos; com duas, 14. O João Felipe mostra agora a comunicação."

---

## 3. João Felipe — Comunicação (2 min)

**Tela:** o CloudShell. Rode o comando e fale enquanto ele executa.

```bash
python3 cliente/siminv.py repetir
```

![Mesmo pedido duas vezes](imagens/11-repetir.png)

> "Toda chamada pela rede pode falhar ou ter a resposta perdida. Então o cliente faz assim: cada chamada tem
> prazo de três segundos, até quatro tentativas, e a espera entre elas dobra, meio segundo, um, dois, para não
> sobrecarregar um serviço que já está com problema.
>
> Só que repetir é perigoso: se a primeira chamada chegou e só a resposta se perdeu, a repetição criaria um
> segundo pedido. Por isso cada pedido leva uma chave de idempotência, gerada uma vez só.
>
> Este comando simula exatamente isso. [aponte a 1ª chamada] Primeira chamada: HTTP 201, pedido criado.
> [aponte a 2ª] Segunda chamada, com a mesma chave: HTTP 200, 'pedido repetido, nada novo criado', e é o
> **mesmo número** de simulação. [aponte 'Mesma simulação? SIM']
>
> Quem garante isso é o banco: a coluna da chave é única, e o insert usa 'on conflict do nothing'. Mesmo que as
> duas chamadas caiam em instâncias diferentes da entrada, só um pedido existe.
>
> [aponte o fim] E o pedido rodou uma vez só: cinquenta de cinquenta lotes, um milhão de cenários. A mesma ideia
> vale entre os serviços: cada lote é registrado no DynamoDB com uma escrita condicional, então um lote entregue
> duas vezes conta uma vez só. O Vithor mostra agora onde ficam os dados."

---

## 4. Vithor — Dados (1,5 min)

**Tela 1:** console do RDS, **Bancos de dados**.

![Primário e réplica](imagens/12-rds.png)

> "Os pedidos ficam no banco PostgreSQL do RDS. Aqui estão as duas cópias: o primário, que recebe todas as
> escritas, em us-east-1a, e a réplica de leitura, em us-east-1b. A réplica recebe as mudanças do primário com
> um pequeno atraso.
>
> Por isso cada leitura escolhe de onde lê. A situação de um pedido é lida do primário: logo depois de criar,
> a réplica pode ainda não ter a linha, e o usuário veria 'simulação não encontrada'."

**Tela 2:** o CloudShell.

```bash
python3 cliente/siminv.py ranking
```

![Ranking lido da réplica](imagens/13-ranking.png)

> "Já o ranking das carteiras pode vir alguns segundos atrasado sem prejudicar ninguém, então ele é lido da
> réplica. Aqui aparece: fonte, réplica, e o atraso dela.
>
> Os outros dados já são replicados pela própria AWS em várias zonas: a fila no SQS, os resultados dos lotes no
> S3 e o registro dos lotes no DynamoDB, que a gente lê com leitura fortemente consistente. O João Felipe mostra
> agora o que acontece quando uma máquina cai."

---

## 5. João Felipe — Falha (2,5 min)

**Antes de começar a falar:** a segunda aba do CloudShell já com os logs ao vivo
(`bash cliente/logs.sh trabalho 10 -f`). Na aba principal, rode:

```bash
python3 cliente/siminv.py falha
```

![Máquina derrubada com o pedido em andamento](imagens/15-falha-encerrando.png)

> "Vou mandar um pedido de três milhões de cenários, cento e cinquenta lotes. As duas instâncias de trabalho,
> uma em cada zona, já estão processando. [quando aparecer ENCERRANDO] Agora o script acabou de encerrar esta
> instância pela AWS CLI, com o pedido em andamento. Vejam que a contagem dela parou, e a outra continua
> subindo."

**Tela:** troque para a aba dos logs.

![Logs depois da queda](imagens/16-logs-apos-queda.png)

> "Nos logs só sobrou uma máquina, e ela está pegando os lotes sozinha.
>
> Isso funciona por duas regras. Primeira: a mensagem só é apagada da fila depois que o resultado do lote foi
> gravado. Os lotes que estavam na máquina que caiu nunca foram apagados; depois de trinta segundos, que é o
> tempo de invisibilidade, eles voltam para a fila e a outra máquina processa. Segunda: o lote que já tinha sido
> registrado não é refeito, porque o registro no DynamoDB recusa lote repetido."

**Tela:** volte para a aba principal e espere terminar (~70 s depois da queda).

![Registro do teste de falha](imagens/17-registro-falha.png)

> "Terminou. Cento e cinquenta de cento e cinquenta lotes, três milhões de cenários: nada perdido, nada
> duplicado. O tempo entre a falha e a conclusão foi de [tempo da tela] segundos; nos ensaios tinham sido entre setenta
> e um e setenta e quatro. E o Auto Scaling já está subindo uma instância nova para repor a que caiu. O Murilo fecha com o custo."

---

## 6. Murilo — Custo (1 min)

**Tela:** a estimativa salva na Pricing Calculator
(https://calculator.aws/#/estimate?id=e311899302b4e96d02564544922cc0d8656d0e9e).

![Estimativa de custo](imagens/18-custo.png)

> "Estimamos o custo na calculadora da AWS, recurso por recurso, para o sistema ligado o mês inteiro: cento e
> oito dólares e oitenta por mês. O item mais caro são as quatro máquinas EC2, trinta e três dólares, seguido de
> perto pelo banco com a réplica, trinta e um.
>
> Para reduzir, a principal mudança seria usar instâncias Spot nos trabalhadores, que são até setenta por cento
> mais baratas, mas podem ser retiradas pela AWS a qualquer momento. Isso não é problema para nós, porque o
> sistema já aguenta perder uma máquina, como vocês acabaram de ver. E dá para desligar os trabalhadores quando
> a fila estiver vazia. Obrigado; estamos à disposição para as perguntas."

---

## Se algo der errado ao vivo

- **O comando demorar ou falhar:** quem está falando continua explicando enquanto outro integrante resolve; os
  prints deste documento servem de apoio, mas a demonstração precisa ser ao vivo.
- **O teste de falha não derrubar nenhuma máquina:** derrube pelo console do EC2 (marcar uma `siminv-trabalho` →
  Estado da instância → Encerrar) com o pedido rodando. Nunca pare o sistema antes de mandar o pedido.
- **O CloudShell desconectar:** clique dentro do terminal; o comando continua rodando.
