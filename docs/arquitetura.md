# Documento de arquitetura — Simulação de investimentos

> **RASCUNHO.** Pelas regras da disciplina (seção 8), o texto do documento e as decisões de arquitetura são da
> equipe. Revisem e reescrevam com as palavras de vocês antes de gerar o PDF (máximo de 8 páginas). Os números
> de tempo foram medidos na AWS em 30/11/2026; refaçam o teste de falha no ensaio.

Sistemas Distribuídos e Paralelos · CESUPA · 2026.2 · Tema D  
Equipe: Murilo Pantoja Carneiro, Paulo Ricardo da Rocha Cunha, Vithor dos Santos Santa Rosa, João Felipe da Rocha Soares

---

## 1. Tema

**O que faz.** Recebe uma carteira de ações da B3 (tickers, pesos e valor investido) e devolve a **perda máxima
esperada em 1 ano**: VaR 95% e 99% (em R$ e em %), CVaR 95% (perda média nos 5% piores cenários), retorno médio,
probabilidade de perda e drawdown. O cálculo é uma simulação de Monte Carlo: **1 milhão de caminhos de 252 pregões**,
com retornos diários sorteados a partir das **cotações históricas públicas da B3** (arquivos COTAHIST de 2023 a 2025,
18 ações do Ibovespa). Dois métodos: normal multivariada (média e covariância do histórico, via Cholesky) ou
*bootstrap* de dias históricos.

**Quem usa.** Investidores pessoa física e assessores que querem comparar o risco de carteiras; o ranking mostra
as carteiras simuladas com menor risco.

**Requisito principal.** Uma simulação de 1 milhão de cenários × 252 dias são 252 milhões de sorteios por ação (cerca de 1,3 bilhão numa carteira de 5 ações): leva
dezenas de segundos a minutos. O usuário **não pode ficar esperando com a conexão aberta**, e a queda de uma máquina
no meio do cálculo **não pode perder o pedido nem somar um lote duas vezes** (o VaR ficaria errado). Por isso: pedido
aceito em menos de 1 s com número de acompanhamento, processamento em lotes paralelos, e cada lote somado
exatamente uma vez.

## 2. Arquitetura

**Padrão:** serviço de entrada + fila + trabalhadores.

```mermaid
flowchart TB
    U[Usuário<br/>navegador / CLI] -- "HTTP REST" --> ALB[Application Load Balancer<br/>verificação de saúde /saude]
    ALB -- "HTTP :8080" --> E1[Entrada · us-east-1a]
    ALB -- "HTTP :8080" --> E2[Entrada · us-east-1b]
    E1 & E2 -- "SQL :5432 (escrita + leitura recente)" --> P[(RDS PostgreSQL<br/>primário · 1a)]
    P -. "replicação assíncrona" .-> R[(Réplica de leitura · 1b)]
    E1 & E2 -- "SQL (ranking)" --> R
    E1 & E2 -- "SQS SendMessageBatch<br/>1 mensagem por lote" --> Q[[Fila SQS siminv-lotes<br/>+ fila de mensagens mortas]]
    Q -- "ReceiveMessage<br/>long polling" --> W1[Trabalho · us-east-1a<br/>2 processos]
    Q -- "ReceiveMessage" --> W2[Trabalho · us-east-1b<br/>2 processos]
    W1 & W2 -- "PutObject / GetObject" --> S3[(S3<br/>lotes e resultados)]
    W1 & W2 -- "PutItem condicional<br/>Query consistente" --> D[(DynamoDB<br/>lotes concluídos)]
    W1 & W2 -- "HTTP PUT /internos<br/>via ALB" --> ALB
```

*(Exportar o diagrama como imagem para o PDF, por exemplo pelo mermaid.live.)*

**Requisito que justifica o padrão.** O processamento é longo e divisível em partes independentes (lotes de 20.000
cenários com seeds próprias). A fila desacopla o usuário do cálculo (resposta imediata), distribui os lotes entre
qualquer número de trabalhadores e, principalmente, **guarda o lote até ele ser concluído**: se um trabalhador morre,
a mensagem volta a ficar visível e outro a processa. Com chamada REST direta da entrada ao trabalhador, a queda do
trabalhador perderia o pedido.

## 3. Serviços

| Serviço | O que faz | Dados que possui | Como é chamado | Cópias e zonas |
|---|---|---|---|---|
| **Entrada** (Flask/Gunicorn, EC2) | Valida a carteira, cria a simulação com chave de idempotência, divide em lotes e grava na fila; informa situação, resultado e ranking; recebe progresso e resultado do trabalho | Tabela `simulacoes` no RDS PostgreSQL (primário + réplica) | REST pelo ALB (público e rotas `/internos` com token) | 2 instâncias (Auto Scaling Group), us-east-1a e us-east-1b |
| **Trabalho** (Python + NumPy, EC2) | Simula os lotes (um lote por processo, 2 processos por instância), registra cada lote uma única vez, agrega os lotes e calcula o VaR | Tabela `siminv-lotes` no DynamoDB; objetos `lotes/` e `resultados/` no S3 | Mensagens na fila SQS | 2 instâncias (Auto Scaling Group), us-east-1a e us-east-1b |

O trabalho **não acessa o banco da entrada** (o grupo de segurança do RDS só aceita o grupo da entrada); ele entrega
progresso e resultado chamando a API da entrada. A entrada não lê o DynamoDB nem os lotes do S3.

## 4. Comunicação

| Chamada | Prazo de espera | Tentativas | Espera entre tentativas | Como o efeito duplicado é evitado |
|---|---|---|---|---|
| Usuário → entrada `POST /simulacoes` (cliente `siminv.py` e página web) | 3 s | 4 | 0,5 s, 1 s, 2 s (dobra) | Cabeçalho `Idempotency-Key` gerado uma vez por pedido; coluna `chave_idempotencia UNIQUE` + `INSERT ... ON CONFLICT DO NOTHING`. Repetição devolve a mesma simulação com HTTP 200 e `Idempotent-Replay: true`. Mesma chave com outro conteúdo → 422 |
| Usuário → entrada `GET /simulacoes/{id}`, `GET /ranking` | 3 s | 4 | 0,5 / 1 / 2 s | Leitura: naturalmente repetível |
| Entrada → RDS (psycopg2) | conexão 3 s; consulta 5 s (`statement_timeout`) | 3 | 0,5 s, 1 s | Escritas são `INSERT ... ON CONFLICT` ou `UPDATE` idempotentes (ver abaixo) |
| Entrada → SQS `SendMessageBatch` | conexão 2 s; resposta 5 s | 5 (1 + 4 novas; botocore modo *standard*) + reenvio das entradas que falharam no lote | exponencial com variação aleatória | Se a entrada cair entre o INSERT e o envio, a coluna `enfileirada` continua falsa e a repetição do pedido (mesma chave) reenvia os lotes. Lote repetido na fila não tem efeito (próxima linha) |
| Trabalho ← SQS `ReceiveMessage` / `DeleteMessage` | 20 s de *long polling*, prazo de resposta 30 s (maior que a espera, senão a mensagem é entregue a uma requisição abandonada); tempo de invisibilidade 30 s | até 5 entregas; depois vai para a fila de mensagens mortas | — | A mensagem só é apagada depois de gravar o resultado. Antes de simular, o trabalho consulta o DynamoDB (leitura consistente); o registro usa `PutItem` com `attribute_not_exists` — o 2º registro do mesmo lote é recusado. A seed do lote é fixa: reprocessar gera o mesmo arquivo no S3 |
| Trabalho → S3, DynamoDB | conexão 2 s; resposta 10 s | 5 (1 + 4 novas; botocore *standard*) | exponencial com variação aleatória | Chave S3 fixa por lote (`lotes/<sim>/<lote>.npy`) e escrita condicional no DynamoDB |
| Trabalho → entrada `PUT /internos/.../progresso` | 3 s | 4 | 0,5 / 1 / 2 s | `GREATEST(lotes_concluidos, n)` e *merge* JSON pela chave do lote: repetir não muda nada. Falha aqui não bloqueia o lote (dado informativo) |
| Trabalho → entrada `PUT /internos/.../resultado` | 3 s | 4 | 0,5 / 1 / 2 s | `UPDATE ... WHERE status <> 'CONCLUIDA'`: só a primeira entrega conclui. Se todas as tentativas falharem, a mensagem "agregar" não é apagada e volta à fila |

**Agregação "uma única vez".** Depois de registrar um lote, o trabalho conta os lotes da simulação no DynamoDB com
leitura fortemente consistente. Quem vê `concluídos = total` envia uma mensagem `agregar`. Se dois trabalhadores
terminarem juntos, podem sair duas mensagens `agregar` — sem problema: a agregação lê os lotes `0..N-1` do S3, cada um
exatamente uma vez, é determinística e a entrada aceita só o primeiro resultado.

## 5. Dados e consistência

| Dado | Onde fica | Quem escreve | Quem lê | Onde está a cópia | Pode vir desatualizado? |
|---|---|---|---|---|---|
| Situação, progresso e resultado de uma simulação | RDS PostgreSQL, tabela `simulacoes` (**primário**, us-east-1a) | Entrada (criação; progresso e resultado chegam do trabalho pela API) | Usuário via `GET /simulacoes/{id}` | Réplica de leitura em us-east-1b + backup automático diário | **Não.** Lido sempre do primário: logo após o envio a réplica poderia não ter a linha ("simulação não encontrada") |
| Ranking das carteiras simuladas | RDS, mesma tabela, lida da **réplica** | Entrada | Usuário via `GET /ranking` | — (é a cópia) | **Sim**, até ~30 s (em geral < 1 s). A API devolve `atraso_replica_s`. Se a réplica cair, lê do primário |
| Chave de idempotência | RDS, coluna `UNIQUE` | Entrada | Entrada | Réplica | **Não**: verificada no primário dentro do INSERT |
| Lotes aguardando processamento | SQS `siminv-lotes` | Entrada (e trabalho, mensagem `agregar`) | Trabalho | SQS guarda em várias zonas automaticamente | Não se aplica (fila; entrega "pelo menos uma vez") |
| Registro de lote concluído | DynamoDB `siminv-lotes` (chave: simulação + lote) | Trabalho (escrita condicional) | Trabalho, com `ConsistentRead=True` | 3 zonas, automático | **Não**: leitura fortemente consistente, senão a contagem poderia não ver o último lote |
| Resultado bruto de cada lote (retorno e drawdown de 20.000 cenários) | S3 `lotes/<sim>/<lote>.npy` (expira em 7 dias) | Trabalho | Trabalho (agregação) | ≥ 3 zonas, automático | **Não**: o S3 tem consistência forte de leitura após escrita |
| Resultado agregado (cópia de auditoria) | S3 `resultados/<sim>.json` | Trabalho | Equipe | ≥ 3 zonas | Não |
| Cotações históricas da B3 | S3 `dados/cotacoes.csv` | Script de implantação | Entrada (lista de ativos) e trabalho | ≥ 3 zonas | Sim, mas o dado é imutável durante a execução |
| Senha do banco e token interno | SSM Parameter Store (SecureString) | Script de implantação | Entrada e trabalho na inicialização, pelo papel LabRole | Gerenciado pela AWS | Não se aplica |

## 6. Falhas

| O que falha | O que o usuário percebe | O que a arquitetura faz | Tempo de recuperação |
|---|---|---|---|
| **Instância de trabalho encerrada com lotes em andamento** (teste da apresentação) | A barra de progresso desacelera; o pedido termina normalmente, com todos os cenários | As mensagens que estavam com ela ficam invisíveis até completar 30 s e voltam à fila; a outra instância as processa. Lotes já registrados não são refeitos. O Auto Scaling sobe uma instância nova (~2 min) | **71 s** da falha à conclusão (teste de 30/11, 3 milhões de cenários). Os lotes que estavam na instância perdida voltaram à fila em ≤ 30 s; o resto do tempo é o trabalho restante (142 lotes) feito por uma só instância |
| Instância da entrada cai | Nada, ou uma requisição com erro que o cliente repete (mesma chave) | O ALB verifica `/saude` a cada 10 s; 2 falhas seguidas tiram a instância do grupo (~20 s); o tráfego vai para a outra zona; o Auto Scaling recria | **≈ 19 s** (teste de 30/11: encerrada a instância da entrada em us-east-1a; nesse intervalo 6 requisições a `/saude` falharam com 502 ou tempo esgotado, as demais foram atendidas em us-east-1b; depois, 100% de sucesso. O cliente com novas tentativas não percebe) |
| Entrada fora do ar quando o trabalho entrega o resultado | Situação fica em "PROCESSANDO" por mais tempo | 4 tentativas com espera crescente; se falharem, a mensagem `agregar` volta à fila e é tentada de novo depois de 30 s | até a entrada voltar + 30 s |
| Réplica de leitura cai | Ranking continua funcionando | Ranking passa a ser lido do primário (`fonte: "primario (réplica indisponível)"`) | imediato |
| Primário do RDS cai | Não consegue criar nem consultar simulações (erro 500 após 3 tentativas); lotes em andamento continuam no trabalho e o resultado fica na fila até o banco voltar | Sem Multi-AZ não há failover automático: é preciso promover a réplica (`aws rds promote-read-replica`) ou esperar a recuperação. Limitação aceita por custo (ver seção 7) | minutos (manual) |
| Lote com erro permanente (mensagem "envenenada") | Simulação não conclui | Depois de 5 entregas a mensagem vai para a fila `siminv-lotes-falhos` para análise | — |
| Uma zona inteira (us-east-1a) fica indisponível | Respostas continuam pela zona b; ranking ok; escrita depende do primário (zona a) | ALB e Auto Scaling usam a zona b | igual à falha do primário |

**Registro do teste de falha** (medido em 30/11 com `python3 cliente/siminv.py falha`; refazer no ensaio e na apresentação):

| Registro | Valor |
|---|---|
| Instância encerrada (id e zona) | i-0241ad99549ceb28c (us-east-1b), após 8 lotes |
| Horário do envio | 23:06:07 (30/11/2026, horário de Brasília) |
| Horário da falha | 23:06:10 |
| Horário da conclusão | 23:07:21, concluído pela i-0cc0aec1496ff9cc0 (us-east-1a) |
| Tempo de recuperação (falha → conclusão) | 71 s |
| Cenários no resultado / lotes registrados | 3.000.000 / 150 de 150 |

**Tempo da carga mínima (R2)** — 1 milhão de cenários, 50 lotes, t3.micro, 2 processos por instância:

| Instâncias de trabalho | Tempo |
|---|---|
| 1 | 26,4 s |
| 2 | 14,4 s (aceleração de 1,83×) |

## 7. Custo

Estimativa mensal em us-east-1, 730 h/mês, preços sob demanda, feita na AWS Pricing Calculator recurso por
recurso. **Link da estimativa salva (30/11/2026, válido por 1 ano):** https://calculator.aws/#/estimate?id=e311899302b4e96d02564544922cc0d8656d0e9e

| Recurso | Configuração | US$/mês |
|---|---|---|
| EC2 (entrada + trabalho) | 4 × t3.micro Linux, sob demanda, + 8 GB gp3 de disco cada | 32,93 |
| RDS PostgreSQL | 2 × db.t3.micro Single-AZ (primário em 1a + réplica de leitura em 1b), 20 GB gp2 cada | 30,88 |
| Application Load Balancer | 1 ALB, ~1 LCU (1 GB processado por hora) | 22,27 |
| Endereços IPv4 públicos (VPC) | 4 instâncias + 2 do ALB, US$ 0,005/h cada | 21,90 |
| DynamoDB | sob demanda, 1 GB, 0,1 milhão de gravações e 0,3 milhão de leituras fortemente consistentes | 0,35 |
| SQS | 0,6 milhão de requisições (long polling contínuo dos 4 processos de trabalho) | 0,24 |
| S3 | 5 GB, 20 mil PUT e 50 mil GET | 0,23 |
| **Total** | | **108,80** |

**Item mais caro:** as instâncias EC2 (US$ 32,93), seguidas de perto pelo RDS com réplica (US$ 30,88). Juntos,
os IPv4 públicos e o ALB custam quase o mesmo que o processamento.

**O que mudaríamos para reduzir:**
- **Trabalhadores em instâncias Spot** (~70% mais baratas): a fila já tolera a perda de uma instância — é exatamente
  o teste de falha. Economia ≈ US$ 10/mês.
- **Escalar o serviço de trabalho por tamanho da fila**, inclusive para zero instâncias quando não há pedidos.
- **Trocar o RDS por DynamoDB** também na entrada (ranking via índice secundário): economia ≈ US$ 30/mês, perdendo
  as consultas SQL e a demonstração de réplica.
- **Instâncias Graviton (t4g.micro)**, ~20% mais baratas que t3.micro.
- Tirar IP público dos trabalhadores (sub-rede privada + *gateway endpoints* gratuitos do S3 e DynamoDB).

## 8. Alternativas descartadas

| Decisão | Alternativa descartada | Motivo do descarte |
|---|---|---|
| Entrada → trabalho por **fila SQS** | Chamada REST direta da entrada ao trabalhador | O usuário ficaria esperando o cálculo inteiro e a queda do trabalhador perderia o pedido; a fila guarda o lote até ele terminar e balanceia sozinha entre os trabalhadores |
| Pedido dividido em **lotes de 20.000 cenários** (50 mensagens para 1 milhão) | Uma mensagem por simulação inteira | Uma única instância faria tudo (sem paralelismo entre instâncias) e, numa falha, todo o trabalho seria refeito; com lotes, só os lotes em andamento voltam para a fila |
| Réplica de leitura do RDS | RDS Multi-AZ | Multi-AZ dá failover automático, mas a cópia em espera não atende leituras; a réplica tira o ranking do primário e permite mostrar a diferença entre leitura recente (primário) e leitura atrasada (réplica). Custo parecido. Aceitamos o failover manual |
| Registro de lotes no **DynamoDB com escrita condicional** | Contador de lotes numa coluna do RDS (`lotes_concluidos = lotes_concluidos + 1`) | Um incremento repetido (mensagem entregue duas vezes) somaria o lote duas vezes; além disso o trabalho passaria a escrever no banco da entrada, acoplando os dois serviços |
| Agregação por mensagem `agregar` na fila | O último trabalhador agrega na hora, sem mensagem | Se ele morresse durante a agregação, ninguém retomaria; como mensagem, a agregação também ganha a proteção da fila |
| CloudFormation + script `implantar.sh` | Só AWS CLI com `run-instances` | O CloudFormation cria e atualiza de forma idempotente e remove tudo com um comando; o Auto Scaling recria instâncias encerradas |

## 9. Uso de IA

**Ferramenta:** Claude (Anthropic), pelo Claude Code, com acesso ao navegador.

**Código e scripts gerados pela ferramenta:**

- `trabalhador/montecarlo.py`, `trabalhador/trabalhador.py` (laço da fila, escrita condicional, agregação);
- `entrada/app.py`, `entrada/banco.py`, `entrada/static/index.html`;
- `infra/template.yaml`, `infra/implantar.sh`, `infra/remover.sh`;
- `cliente/siminv.py`, `dados/preparar_cotacoes.py`, `docs/gerar_pdf.py`;
- rascunho deste documento, roteiro, guias de estudo e falas da apresentação.

**Operações feitas pela ferramenta em 30/11/2026:** implantação no AWS Academy Learner Lab pelo CloudShell;
diagnóstico e correção do prazo de leitura do SQS (a simulação caiu de 92,6 s para 14,4 s); medições de tempo
com 1 e 2 instâncias, teste de falha do trabalho e da entrada; remoção dos recursos; montagem da estimativa na AWS
Pricing Calculator; criação do repositório no GitHub.

**O que a equipe fez:** [descrever — ex.: escolha do tema e do padrão, revisão e entendimento do código, ensaio
da demonstração, texto final deste documento].
