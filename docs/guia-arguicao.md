# Guia de estudo para a apresentação e a arguição

**Como a arguição funciona:** cada integrante responde **duas perguntas**, e **uma delas é sobre uma parte que
ele não apresentou**. Acertar as duas vale 1,0 × a nota da apresentação; uma, 0,75; nenhuma, 0,5. E pela regra
da seção 8, *trecho do código que a equipe não consegue explicar não pontua*.

Por isso:

1. **Todo mundo** lê as seções 1 e 2 (o fluxo de um pedido e os 5 mecanismos). Isso responde a maioria das
   perguntas sobre qualquer parte.
2. Cada um estuda **a fundo** os arquivos da sua parte (seção 4) e **o suficiente** da parte do colega indicada
   no rodízio.
3. Na véspera, façam uma rodada de perguntas cruzadas usando a seção 5.

Os links de linha apontam para o código no GitHub (abrem direto no trecho).

---

## 1. O caminho de um pedido, do começo ao fim

Siga este fluxo com o diagrama do `docs/arquitetura.pdf` aberto.

1. **O usuário envia a carteira** (`POST /simulacoes`, com um cabeçalho `Idempotency-Key`, um UUID gerado uma
   vez por pedido). O pedido passa pelo **Application Load Balancer**, que escolhe uma das 2 instâncias da
   entrada (uma em us-east-1a, outra em us-east-1b).
2. **A entrada valida** os tickers e os pesos, normaliza os pesos para somar 1 e grava a simulação no
   **RDS primário** com `INSERT ... ON CONFLICT DO NOTHING`. Se a chave já existia, ela não cria outra.
3. **A entrada divide em lotes**: 1 milhão de cenários ÷ 20.000 = **50 lotes**. Cada lote vira **uma mensagem
   na fila SQS** (enviadas em grupos de 10). Responde ao usuário em menos de 1 s, com o número da simulação.
4. **Os trabalhadores** (2 instâncias × 2 processos = 4 consumidores) ficam pedindo mensagens à fila. Quando um
   pega uma mensagem, ela fica **invisível para os outros por 30 s**.
5. **O trabalhador simula o lote**: 20.000 caminhos de 252 dias, com os retornos históricos da B3. Grava o
   resultado bruto no **S3** (`lotes/<simulação>/<lote>.npy`), registra o lote no **DynamoDB** com escrita
   condicional e só então **apaga a mensagem** da fila.
6. Depois de cada lote, o trabalhador **conta quantos lotes já estão registrados** (leitura consistente no
   DynamoDB) e avisa a entrada pela API (`PUT /internos/.../progresso`).
7. Quem vê **50 de 50** coloca na fila uma mensagem **"agregar"**. Um trabalhador a pega, lê os 50 arquivos do
   S3, junta o 1 milhão de cenários, calcula o **VaR 95%** (o percentil 95 das perdas) e entrega o resultado à
   entrada (`PUT /internos/.../resultado`).
8. **O usuário consulta** `GET /simulacoes/<id>`, lido do **primário**, e vê o resultado. O **ranking** das
   carteiras é lido da **réplica**.

**Se uma instância de trabalho morrer no passo 5**, ela nunca apaga a mensagem. Depois de 30 s a mensagem volta a
ficar visível e a outra instância processa o lote. Se o lote já tinha sido registrado antes da queda, o DynamoDB
recusa o segundo registro, e o lote conta uma vez só.

---

## 2. Os 5 mecanismos que todo mundo precisa saber explicar

### 2.1 Chave de idempotência no pedido do usuário

- **Problema:** o cliente envia o POST, a resposta se perde na rede e ele tenta de novo. Sem proteção, seriam
  duas simulações.
- **Solução:** o cliente gera a chave **uma vez** e repete a mesma em todas as tentativas. No banco, a coluna
  `chave_idempotencia` é `UNIQUE` ([banco.py:28](../entrada/banco.py#L28)). O `INSERT ... ON CONFLICT
  (chave_idempotencia) DO NOTHING RETURNING *` ([app.py:225-235](../entrada/app.py#L225-L235)) não insere nada se
  a chave já existe; então a entrada busca a simulação existente e devolve **HTTP 200** com o mesmo id e o
  cabeçalho `Idempotent-Replay: true` ([app.py:236-249](../entrada/app.py#L236-L249)).
- **Por que `UNIQUE` e não "procurar antes de inserir"?** Porque duas requisições simultâneas poderiam
  procurar ao mesmo tempo, não achar nada e as duas inserirem. A restrição no banco é atômica.
- **Mesma chave com outro conteúdo** → HTTP 422 ([app.py:240](../entrada/app.py#L240)).
- **Detalhe fino:** se a entrada morrer *depois* do INSERT e *antes* de enviar os lotes, a coluna
  `enfileirada` fica `FALSE`. Na repetição com a mesma chave, a entrada reenvia os lotes
  ([app.py:242-245](../entrada/app.py#L242-L245)). Lote repetido na fila não causa problema (próximo item).

### 2.2 Cada lote é somado exatamente uma vez

O SQS padrão entrega **"pelo menos uma vez"**: a mesma mensagem pode chegar duas vezes. Quatro camadas
de proteção:

1. **Antes de simular**, o trabalhador consulta o DynamoDB com `ConsistentRead=True`
   ([trabalhador.py:143-146](../trabalhador/trabalhador.py#L143-L146)). Se o lote já está lá, ignora.
2. **O registro é condicional**: `ConditionExpression="attribute_not_exists(simulacao_id)"`
   ([trabalhador.py:148-162](../trabalhador/trabalhador.py#L148-L162)). Se dois trabalhadores processarem o mesmo
   lote ao mesmo tempo, o DynamoDB aceita só o primeiro; o segundo recebe `ConditionalCheckFailedException`.
3. **A seed do lote é fixa** (`seed=[seed_da_simulação, número_do_lote]`): reprocessar gera exatamente os mesmos
   números, e a chave do S3 é a mesma. Sobrescrever não muda nada.
4. **A agregação lê os lotes `0..N-1`**, cada arquivo uma vez ([trabalhador.py:228-249](../trabalhador/trabalhador.py#L228-L249)),
   e a entrada só aceita o **primeiro** resultado: `UPDATE ... WHERE status <> 'CONCLUIDA'`
   ([app.py:328-345](../entrada/app.py#L328-L345)).

**Por que não um contador `lotes_concluidos + 1` no banco?** Um incremento repetido somaria o lote duas
vezes. Além disso, o trabalho passaria a escrever no banco da entrada, e os dois serviços ficariam acoplados.

### 2.3 A mensagem só é apagada depois de gravar o resultado

No laço ([trabalhador.py:250-272](../trabalhador/trabalhador.py#L250-L272)), o `delete_message` vem **depois** de
`tratar_lote`/`tratar_agregacao`. Se a instância morrer no meio, ninguém apaga a mensagem: ela reaparece depois do
**tempo de invisibilidade (30 s)** ([template.yaml:94](../infra/template.yaml#L94)) e outra instância a processa.
Se uma mensagem falhar **5 vezes**, vai para a **fila de mensagens mortas** `siminv-lotes-falhos`
([template.yaml:99](../infra/template.yaml#L99)), para não ficar travando a fila para sempre.

**Regra do tempo de invisibilidade:** tem que ser **maior que o tempo de processar um lote**, que é ~1 s no
t3.micro. Se fosse menor, a mensagem reapareceria enquanto ainda está sendo processada e outra instância faria
o mesmo lote (sem dano, por causa do 2.2, mas com trabalho dobrado). Quanto **menor**, mais rápida a recuperação
numa falha.

### 2.4 Prazo de espera, novas tentativas e espera crescente

Toda chamada remota tem um prazo e um limite de tentativas:

| Chamada | Onde no código | Prazo | Tentativas | Espera |
|---|---|---|---|---|
| Cliente → entrada | [siminv.py:45-67](../cliente/siminv.py#L45-L67) | 3 s | 4 | 0,5 → 1 → 2 s |
| Trabalho → entrada (REST) | [trabalhador.py:102-122](../trabalhador/trabalhador.py#L102-L122) | 3 s | 4 | 0,5 → 1 → 2 s |
| Entrada → RDS | [banco.py:86-103](../entrada/banco.py#L86-L103) | conexão 3 s, consulta 5 s | 3 | 0,5 → 1 s |
| Serviços → S3, DynamoDB, SQS (envio) | `CONFIG_AWS` ([trabalhador.py:51](../trabalhador/trabalhador.py#L51), [app.py:44](../entrada/app.py#L44)) | conexão 2 s, resposta 5–10 s | 5 (1 + 4 novas) | exponencial com variação aleatória (botocore `standard`) |
| Trabalho ← SQS (receber) | `CONFIG_SQS` ([trabalhador.py:56-58](../trabalhador/trabalhador.py#L56-L58)) | **30 s** | 5 (1 + 4 novas) | idem |

- `time.sleep(0.5 * 2 ** tentativa)` → 0,5; 1; 2 s: a espera **dobra** para não martelar um serviço que já está
  com problema.
- **Erro 4xx não se repete** ([trabalhador.py:115-117](../trabalhador/trabalhador.py#L115-L117)): se o pedido
  está errado, tentar de novo não adianta. Só erro de rede e 5xx são repetidos.
- **A pegadinha que achamos na AWS:** o *long polling* espera até 20 s por mensagem. Com prazo de leitura de
  10 s, o cliente desistia antes; o SQS entregava a mensagem para a requisição abandonada e ela ficava invisível à
  toa por 30 s. A simulação de 1 milhão foi de **92,6 s para 14,4 s** quando o prazo passou a ser 30 s (maior que
  a espera).

### 2.5 Primário × réplica: quem pode ler dado atrasado

- **Primário** (us-east-1a) recebe **todas as escritas**. A **réplica** (us-east-1b) recebe as alterações com
  atraso (replicação **assíncrona**).
- **Situação e resultado da simulação** → lidos do **primário** ([app.py:258-264](../entrada/app.py#L258-L264)).
  Logo depois de criar, a réplica pode ainda não ter a linha, e o usuário veria "simulação não encontrada".
- **Ranking** → lido da **réplica** ([app.py:267-300](../entrada/app.py#L267-L300)). Um ranking com alguns
  segundos de atraso não prejudica ninguém, e isso tira carga do primário. A API ainda mostra o
  `atraso_replica_s`. Se a réplica cair, o ranking passa a ser lido do primário.
- **DynamoDB:** contagem de lotes com `ConsistentRead=True`, porque uma leitura eventual poderia não ver o último
  lote, e a agregação não seria disparada.
- **S3:** consistência forte de leitura após escrita (desde 2020): o arquivo gravado já está visível na agregação.

---

## 3. O código, arquivo por arquivo

### `trabalhador/montecarlo.py` — a matemática

- [`retornos_diarios`](../trabalhador/montecarlo.py#L36-L43): monta a matriz (dias × ações) de **retornos
  logarítmicos** `ln(P_hoje / P_ontem)`, só com dias em que todas as ações negociaram. Descarta dias com salto
  acima de 25%: o arquivo COTAHIST da B3 **não é ajustado por desdobramento** (BBAS3 e MGLU3 tiveram eventos em
  2024), e esses saltos não são variação de mercado.
- [`simular_lote`](../trabalhador/montecarlo.py#L46-L79): para cada um dos `cenarios` caminhos, repete 252 vezes
  (um ano de pregões):
  - **método `gbm`**: sorteia os retornos de todas as ações do dia de uma **normal multivariada** com a média e a
    covariância do histórico. A **decomposição de Cholesky** (`L` tal que `L·Lᵀ = Σ`) transforma números
    aleatórios independentes `z` em retornos **correlacionados**: `retorno = média + z·Lᵀ`. Sem isso, PETR4 e VALE3
    se moveriam de forma independente, e o risco seria subestimado.
  - **método `bootstrap`**: sorteia um **dia real** do histórico (todas as ações daquele dia juntas). Não supõe
    normalidade e preserva caudas gordas.
  - Acumula os log-retornos, calcula o valor da carteira `exp(acumulado) · pesos` e acompanha o **drawdown**
    (maior queda desde o pico).
  - É vetorizado com NumPy: as 20.000 linhas são calculadas de uma vez, sem `for` por cenário.
- [`agregar`](../trabalhador/montecarlo.py#L82-L109): **VaR 95%** = percentil 95 das perdas ("em 95% dos cenários
  a perda é no máximo isto"); **VaR 99%** idem; **CVaR 95%** = média das perdas nos 5% piores cenários;
  probabilidade de perda; histograma para a página.

### `trabalhador/trabalhador.py` — o serviço de trabalho

- [`main`](../trabalhador/trabalhador.py#L279-L291): sobe **um processo por vCPU** (`multiprocessing`) e recria
  qualquer um que morra. Processos e não threads, porque o NumPy faz conta pesada e o GIL do Python impediria duas
  threads de calcular ao mesmo tempo.
- [`laco`](../trabalhador/trabalhador.py#L250-L272): recebe 1 mensagem por vez (long polling de 20 s), trata e
  só então apaga. Exceção → a mensagem não é apagada e volta à fila.
- [`tratar_lote`](../trabalhador/trabalhador.py#L185-L226): verifica se já foi feito → simula → grava no S3 →
  registra no DynamoDB → conta lotes → avisa progresso → se completou, pede agregação.
- [`tratar_agregacao`](../trabalhador/trabalhador.py#L228-L249): junta os lotes e entrega à entrada. Se a entrada
  não responder após 4 tentativas, lança exceção → a mensagem volta à fila → o resultado não se perde.
- [`metadados_instancia`](../trabalhador/trabalhador.py#L65-L80): lê o id e a zona da instância (IMDSv2) para os
  logs e para a API mostrar quem processou cada lote.
- [`carregar_token_interno`](../trabalhador/trabalhador.py#L86-L92): lê do SSM o segredo que autentica as
  chamadas às rotas `/internos` da entrada.

### `entrada/app.py` — o serviço de entrada (Flask, rodando no Gunicorn)

- [`criar_simulacao`](../entrada/app.py#L213-L255): idempotência (2.1) + divisão em lotes + `enfileirar`.
- [`enfileirar`](../entrada/app.py#L160-L185): `send_message_batch` em grupos de 10 (limite do SQS); reenvia só as
  mensagens que falharam; marca `enfileirada = TRUE`.
- [`consultar`](../entrada/app.py#L257-L264) (primário) e [`ranking`](../entrada/app.py#L266-L300) (réplica): 2.5.
- [`progresso`](../entrada/app.py#L306-L324): `GREATEST(lotes_concluidos, n)` e *merge* do JSON pela chave do lote
  → repetir a chamada não muda nada (idempotente).
- [`resultado`](../entrada/app.py#L327-L345): `WHERE status <> 'CONCLUIDA'` → só a primeira entrega vale.
- [`proteger_rotas_internas`](../entrada/app.py#L98-L106): as rotas `/internos` passam pelo mesmo ALB público,
  então exigem o token interno. `hmac.compare_digest` compara em tempo constante (não vaza, pelo tempo de
  resposta, quantos caracteres estavam certos).
- [`/saude`](../entrada/app.py#L126-L128): o ALB chama a cada 10 s para saber se a instância está viva.
- O cabeçalho `X-Instancia` em toda resposta mostra na demonstração qual instância da entrada atendeu.

### `entrada/banco.py` — acesso ao PostgreSQL

- Dois *pools* de conexão: primário e réplica ([banco.py:58-71](../entrada/banco.py#L58-L71)). O da réplica começa
  com 0 conexões, para a entrada subir mesmo com a réplica fora do ar.
- [`executar`](../entrada/banco.py#L86-L103): tenta 3 vezes em erro de **conexão** (ex.: failover), não em erro de
  SQL.
- [`criar_esquema`](../entrada/banco.py#L108-L113): `pg_advisory_xact_lock` é uma trava: as duas instâncias da
  entrada sobem juntas, e só uma por vez cria as tabelas.
- A senha vem do **SSM Parameter Store** ([banco.py:50-55](../entrada/banco.py#L50-L55)); nunca está no código.

### `infra/template.yaml` — a infraestrutura (CloudFormation)

- **Grupos de segurança:** banco só aceita a porta 5432 vinda do grupo da entrada
  ([linha 80](../infra/template.yaml#L80)): o trabalho **não consegue** acessar o banco. SSH só do IP da equipe
  ([linhas 64, 72](../infra/template.yaml#L64)).
- **Fila:** invisibilidade 30 s, long polling 20 s, fila de mortos após 5 tentativas ([linhas 89-99](../infra/template.yaml#L89-L99)).
- **RDS:** primário em `ZonaA`, réplica (`SourceDBInstanceIdentifier`) em `ZonaB`; `BackupRetentionPeriod: 1` é
  obrigatório para ter réplica; senha via `{{resolve:ssm-secure:...}}` ([linhas 124-153](../infra/template.yaml#L124-L153)).
- **ALB:** verificação de saúde em `/saude` a cada 10 s, 2 falhas seguidas tiram a instância (~20 s)
  ([linhas 164-177](../infra/template.yaml#L164-L177)).
- **Auto Scaling Groups:** 2 instâncias, `VPCZoneIdentifier` com as sub-redes das duas zonas → uma em cada zona.
  O da entrada usa a saúde do ALB (`HealthCheckType: ELB`); se uma instância morre, o ASG cria outra.
- **User data:** instala Python, baixa o código do S3, cria o serviço `systemd` com `Restart=always`.
- `IamInstanceProfile: LabInstanceProfile`: as instâncias acessam S3/SQS/DynamoDB/SSM pelo papel, **sem chave**.

### `infra/implantar.sh` e `infra/remover.sh`

- Cria o bucket, envia cotações e código (o nome do zip leva o **hash** do código: mudou o código → muda o
  parâmetro → o CloudFormation troca as instâncias uma a uma), **gera os segredos no SSM** se ainda não existem,
  descobre a VPC padrão e as sub-redes de 1a e 1b, e roda `aws cloudformation deploy`. Rodar de novo só aplica o
  que mudou.
- `remover.sh` apaga a pilha, o bucket e os segredos.

### `cliente/siminv.py` e `cliente/logs.sh`

- `siminv.py`: só biblioteca padrão. `repetir` envia o mesmo pedido 2× com a mesma chave; `falha` envia 3 milhões
  de cenários, espera as duas instâncias estarem trabalhando, encerra uma com `aws ec2 terminate-instances` e
  imprime os horários e o tempo de recuperação.
- `logs.sh`: lê os logs das instâncias pelo **SSM** (`aws ssm send-command` + `journalctl`), sem SSH.

### `dados/preparar_cotacoes.py`

Baixa os arquivos COTAHIST da B3 (2023–2025), lê o layout de largura fixa (registro `01`, mercado à vista `010`,
lote padrão `02`, preço de fechamento nas colunas 109–121) e gera `cotacoes.csv` com 18 ações.

---

## 4. Quem fala o quê

Cada um fala com **as próprias palavras** a partir destes pontos. Tempo total: 10 min. João Felipe fica com a
maior parte e com as duas partes mais difíceis (comunicação e teste de falha), que juntas valem 0,8 dos 1,7 pontos
da apresentação.

| Ordem | Parte | Tempo | Quem |
|---|---|---|---|
| 1 | Implantação | 1 min | **Murilo** |
| 2 | Arquitetura | 2 min | **Paulo** |
| 3 | Comunicação | 2 min | **João Felipe** |
| 4 | Dados | 1,5 min | **Vithor** |
| 5 | Falha | 2,5 min | **João Felipe** |
| 6 | Custo | 1 min | **Murilo** |

Tempo de fala: João Felipe 4,5 min · Murilo 2 min · Paulo 2 min · Vithor 1,5 min.

### Murilo — Implantação (1 min) e Custo (1 min)

**Implantação** — na tela: saída do `implantar.sh` (horário, endereço, 4 instâncias com zona) e a pilha `siminv`
no CloudFormation.

- "Tudo foi criado por este script; nada à mão no console."
- "A senha do banco e o token interno são gerados pelo script e ficam no SSM. Não há credencial no repositório;
  as instâncias acessam a AWS pelo papel LabRole."
- Rodar o script de novo: "sem mudanças, ele termina em segundos — é idempotente."

**Custo** — na tela: a estimativa da Pricing Calculator.

- US$ 108,80/mês. Item mais caro: EC2 (US$ 32,93), seguido do RDS com réplica (US$ 30,88).
- Redução: trabalhadores em **Spot** (a fila já tolera perder instância — é o próprio teste de falha); escalar
  pelo tamanho da fila, até zero; trocar o RDS por DynamoDB (perde-se SQL e a réplica).

**Estude a fundo:** `infra/` inteiro (template, `implantar.sh`, `remover.sh`), a seção 7 do documento.
**Rodízio:** estude também **Dados** (2.5 e `banco.py`).

### Paulo — Arquitetura (2 min)

**Na tela:** o diagrama.

- Padrão **entrada + fila + trabalhadores**. Requisito que justifica: 1 milhão de cenários leva ~14–26 s; o
  usuário não fica esperando e a queda de uma máquina não pode perder nem somar um lote duas vezes.
- Dois serviços, cada um **dono dos seus dados**: entrada → RDS; trabalho → DynamoDB e S3. O trabalho nem tem
  permissão de rede para o banco da entrada; fala com ela pela API.
- Duas zonas: ALB e Auto Scaling para a entrada; fila compartilhada para o trabalho.
- Alternativa descartada: chamada REST direta da entrada ao trabalhador — a queda do trabalhador perderia o
  pedido, e o usuário esperaria o cálculo inteiro.
- Paralelismo em dois níveis: vários processos por instância e várias instâncias na mesma fila (26,4 s com 1
  instância, 14,4 s com 2).

**Estude a fundo:** seção 1 deste guia, `docs/arquitetura.md` (seções 2, 3 e 8), `montecarlo.py` (pode cair
"como funciona a simulação").
**Rodízio:** estude também **Comunicação** (2.1 e 2.4).

### Vithor — Dados (1,5 min)

**Na tela:** console do RDS (`siminv-primario` em us-east-1a e `siminv-replica` em us-east-1b, função "Réplica"),
`python3 cliente/siminv.py ranking` e a tabela de dados do documento.

- "A situação da simulação vem do **primário**: logo depois de criar, a réplica pode não ter a linha ainda."
- "O ranking vem da **réplica** — ele aceita alguns segundos de atraso. A API mostra `fonte: replica` e o
  atraso."
- DynamoDB: leitura **fortemente consistente** na contagem de lotes; replicado em 3 zonas automaticamente.
- S3 e SQS: cópias automáticas em várias zonas; S3 com consistência forte de leitura após escrita.

**Estude a fundo:** 2.5; `banco.py`, `app.py` (`consultar`, `ranking`), a seção 5 do documento.
**Rodízio:** estude também **Falha** (2.3 e a tabela de falhas).

### João Felipe — Comunicação (2 min) e Falha (2,5 min)

**Comunicação** — na tela: `python3 cliente/siminv.py repetir` e, depois, o código.

- "Cada pedido tem uma chave de idempotência, gerada uma vez. Primeira chamada: HTTP 201. Segunda, com a mesma
  chave — como se a resposta tivesse se perdido: HTTP 200, **mesmo id**, nada novo criado."
- Mostrar que as duas chamadas podem ser atendidas por instâncias diferentes (`X-Instancia`) e mesmo assim não
  duplica — porque a garantia está no banco (`UNIQUE` + `ON CONFLICT`).
- Mostrar no código: `timeout=3`, 4 tentativas, `0.5 * 2 ** tentativa`, `ON CONFLICT DO NOTHING`,
  `attribute_not_exists`.
- Fila × REST: REST para consultas rápidas; fila para o processamento demorado.

**Falha** — na tela: as 2 instâncias de trabalho com a zona, o terminal do `siminv.py falha` e a segunda aba do
CloudShell com `bash cliente/logs.sh trabalho 10 -f`.

- "Vou mandar 3 milhões de cenários, 150 lotes. As duas instâncias, uma em cada zona, estão processando."
- Quando o script encerrar a instância: "acabei de encerrar a instância X, com lotes em andamento."
- "As mensagens que estavam com ela não foram apagadas. Em até 30 s ficam visíveis de novo e a outra instância
  processa. O que ela já tinha registrado não é refeito, porque o registro no DynamoDB recusa lote repetido."
- No fim: "150 de 150 lotes, 3 milhões de cenários exatos — nada perdido, nada duplicado. Tempo de recuperação:
  X s." (nos ensaios de 30/11 e 01/12 foram 71 s)
- Se der tempo: "o Auto Scaling já está subindo uma instância nova para repor a que caiu."

As duas partes usam os mesmos mecanismos: a idempotência que protege o pedido repetido (comunicação) é a mesma
ideia que impede o lote de contar duas vezes depois da queda (falha).

**Estude a fundo:** 2.1, 2.2, 2.3 e 2.4; `app.py` (`criar_simulacao`, `enfileirar`, `progresso`, `resultado`),
`trabalhador.py` inteiro (`laco`, `tratar_lote`, `tratar_agregacao`, `chamar_entrada`, `registrar_lote`, `main`),
`cliente/siminv.py` (`chamar` e o comando `falha`), `template.yaml` (fila, ALB, Auto Scaling), as seções 4 e 6
do documento.
**Rodízio:** estude também **Dados** (2.5).

---

## 5. Perguntas prováveis (com resposta curta)

**Arquitetura**

- *Por que fila e não REST direto?* Desacopla: o usuário recebe o número na hora, a fila distribui os lotes e
  guarda cada um até ser concluído; se um trabalhador cair, o lote não se perde.
- *Por que dividir em lotes?* Paralelismo entre instâncias e recuperação barata: numa falha só os lotes em
  andamento são refeitos, não a simulação inteira.
- *Um serviço que só repassa a chamada conta?* Não. A entrada valida, é dona da tabela de simulações, divide em
  lotes e responde consultas; o trabalho simula e é dono dos lotes.
- *Por que processos e não threads?* O GIL do Python não deixa duas threads executarem código Python em paralelo;
  processos usam as 2 vCPUs de verdade.

**Comunicação**

- *O que acontece se a mesma mensagem for entregue duas vezes?* Ver 2.2 (consulta + escrita condicional + seed
  fixa + entrada aceita só o primeiro resultado).
- *Por que a espera dobra?* Para não sobrecarregar um serviço com problema; dá tempo de ele se recuperar.
- *Por que o prazo de leitura do SQS é 30 s?* Tem que ser maior que os 20 s do long polling (ver 2.4).
- *Por que não repetir erro 4xx?* Pedido inválido continua inválido; repetir só gasta.
- *As rotas `/internos` estão expostas?* Passam pelo ALB público, mas exigem o token interno, que vem do SSM.

**Dados**

- *O que é replicação assíncrona?* O primário confirma a escrita sem esperar a réplica; ela aplica depois, com
  atraso. Por isso leitura que precisa do mais recente vai ao primário.
- *Multi-AZ × réplica de leitura?* Multi-AZ: cópia em espera, failover automático, **não atende leituras**.
  Réplica: atende leituras, mas o failover é manual (`promote-read-replica`). Escolhemos réplica para tirar o
  ranking do primário.
- *Por que DynamoDB para os lotes?* Acesso por chave, escrita condicional atômica, leitura consistente, e o dado é
  do trabalho (não mistura com o banco da entrada).
- *Arquivo no disco da instância?* Não usamos: some quando a instância é encerrada e a outra cópia não vê.

**Falhas**

- *Quanto tempo leva para recuperar?* Medido: 71 s da falha à conclusão (3 milhões de cenários); os lotes
  perdidos voltam em ≤ 30 s, o resto é o trabalho restante feito por uma instância só. Entrada: ~19 s até o ALB
  tirar a instância.
- *E se o primário do RDS cair?* Sem Multi-AZ não há failover automático: criação e consulta falham até promover a
  réplica; os lotes em andamento continuam e o resultado fica na fila. Limitação aceita por custo.
- *E se a entrada cair quando o trabalho entrega o resultado?* 4 tentativas; se falharem, a mensagem "agregar" não
  é apagada e é tentada de novo depois de 30 s.
- *Como o ALB sabe que a instância caiu?* `GET /saude` a cada 10 s; 2 falhas seguidas (~20 s) e ela sai.

**Implantação, segurança e custo**

- *Onde estão as credenciais?* Em lugar nenhum do repositório. Papel LabRole nas instâncias; senha e token gerados
  pelo script no SSM.
- *Quem acessa o banco?* Só o grupo de segurança da entrada, porta 5432.
- *Como atualizar o código?* Rodar o `implantar.sh`: o hash do código muda, e o CloudFormation troca as instâncias
  uma de cada vez (mínimo de 1 em serviço).
- *Item mais caro e como reduzir?* EC2; Spot nos trabalhadores, escalar pela fila, Graviton.

**Monte Carlo**

- *O que é o VaR 95%?* A perda que só é ultrapassada em 5% dos cenários: "com 95% de confiança, não perco mais que
  R$ X em 1 ano".
- *Para que a Cholesky?* Para gerar retornos correlacionados como no histórico.
- *Por que 252?* Número aproximado de pregões em um ano.

---

## 6. Glossário rápido

| Termo | Significado |
|---|---|
| Idempotente | Executar duas vezes tem o mesmo efeito que uma |
| Long polling | O pedido à fila espera até 20 s por uma mensagem, em vez de voltar vazio na hora |
| Tempo de invisibilidade | Tempo que uma mensagem recebida fica oculta dos outros consumidores |
| Fila de mensagens mortas (DLQ) | Para onde vai a mensagem que falhou muitas vezes |
| Escrita condicional | Grava só se uma condição for verdadeira (ex.: o item ainda não existe), de forma atômica |
| Leitura fortemente consistente | Vê todas as escritas já confirmadas |
| Réplica de leitura | Cópia do banco, atualizada com atraso, que atende leituras |
| Verificação de saúde | O ALB chama `/saude` periodicamente para saber se a instância está viva |
| Auto Scaling Group | Mantém N instâncias rodando, repõe as que morrem, distribui entre zonas |
| IMDSv2 | Serviço interno da EC2 que informa o id e a zona da instância |
| VaR / CVaR | Perda no percentil 95 / perda média além desse percentil |
