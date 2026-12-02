# Roteiro da apresentação — 02/12 (10 min + arguição)

> Divisão sugerida; troquem à vontade. **Todos precisam saber explicar qualquer trecho do código**: na arguição cada
> um responde uma pergunta sobre uma parte que **não** apresentou.
> O código explicado, os pontos de fala de cada um e mais perguntas estão em [guia-arguicao.md](guia-arguicao.md).
> Os comandos exatos do dia, na ordem, estão em [passo-a-passo.md](passo-a-passo.md), e com prints de cada etapa
> em [guia-ilustrado.md](guia-ilustrado.md) (ou no PDF).
> A fala sugerida de cada um, com a tela de cada momento, está em [falas.md](falas.md).

## Antes da aula (checklist)

- [ ] **≥ 40 min antes:** iniciar o Learner Lab (se o Start Lab não pegar, clicar de novo), abrir o CloudShell,
      `git clone`/`git pull` do repositório e `bash infra/implantar.sh` (~20 min; anotar o horário que o script
      imprime no fim). Os passos completos estão no `CLAUDE.md`.
- [ ] Abrir no navegador: página do serviço (endereço do ALB), console do **EC2** (instâncias com a coluna de zona),
      console do **RDS** (primário e réplica), **SQS**, **DynamoDB**, **S3**, e a estimativa da **Pricing Calculator**.
- [ ] Fazer um `python3 cliente/siminv.py enviar` de aquecimento (instala cache, confere que tudo funciona).
- [ ] Uma segunda aba do CloudShell (botão **+**) com os logs ao vivo: `bash cliente/logs.sh trabalho 12 -f`.
- [ ] Ensaiar o teste de falha uma vez e anotar os tempos no documento.
- [ ] PDF e link do repositório enviados no Classroom.

## Os 10 minutos

| Parte | Tempo | Quem | O que mostrar / falar |
|---|---|---|---|
| Implantação | 1 min | **Murilo** | Terminal com a saída do `bash infra/implantar.sh` (horário, endereço, tabela das 4 instâncias com zona). Mostrar a pilha `siminv` no console do CloudFormation e dizer: "nada foi criado à mão; senha e token gerados pelo script e guardados no SSM". Rodar o script de novo ao vivo (sem mudanças termina em segundos). |
| Arquitetura | 2 min | **Paulo** | Diagrama. Padrão entrada + fila + trabalhadores. Requisito: 1 milhão de cenários leva dezenas de segundos — usuário não espera, e queda de máquina não pode perder nem somar lote duas vezes. Alternativa descartada: REST direto ao trabalhador. Dois serviços, cada um dono dos seus dados (RDS × DynamoDB/S3). |
| Comunicação | 2 min | **João Felipe** | `python3 cliente/siminv.py repetir`: 1ª chamada HTTP 201, 2ª com a mesma chave HTTP 200 "pedido repetido", **mesmo id**; o progresso mostra os lotes em cada instância (zonas a e b) e o cabeçalho `X-Instancia`. Mostrar no código: `timeout=3`, 4 tentativas, `0.5 * 2 ** tentativa`, `ON CONFLICT DO NOTHING`, `ConditionExpression attribute_not_exists`. |
| Dados | 1,5 min | **Vithor** | Console do RDS: `siminv-primario` (us-east-1a) e `siminv-replica` (us-east-1b, "Replica"). Tabela de consistência: situação → primário (senão "não encontrada" logo após o envio); ranking → réplica (`python3 cliente/siminv.py ranking` mostra `fonte: replica` e o atraso). DynamoDB com leitura consistente; S3 e SQS com cópias automáticas em várias zonas. |
| Falha | 2,5 min | **João Felipe** | As 2 instâncias de trabalho e a zona de cada uma (console do EC2 ou a tabela que o `implantar.sh` imprimiu). `python3 cliente/siminv.py falha`: envia 3 milhões de cenários, espera as duas instâncias estarem processando e **encerra uma pela AWS CLI**. Na segunda aba do CloudShell (`bash cliente/logs.sh trabalho 12 -f`), mostrar a outra instância assumindo os lotes; ao final: 3.000.000 cenários, 150 de 150 lotes, horários de envio/falha/conclusão e **tempo de recuperação**. Explicar: tempo de invisibilidade 30 s; mensagem só apagada depois de gravar. |
| Custo | 1 min | **Murilo** | Estimativa da Pricing Calculator: US$ 108,80/mês. Item mais caro: EC2 (US$ 32,93), seguido do RDS com réplica (US$ 30,88). Redução: trabalhadores Spot, escalar por tamanho da fila, DynamoDB no lugar do RDS. |

> Se o teste de falha travar, **não** pare a aplicação antes do pedido (isso zera o critério). Encerrar a instância
> manualmente pelo console também vale: Instances → selecionar `siminv-trabalho` → Instance state → Terminate.

## Perguntas prováveis na arguição (com resposta curta)

**Por que fila e não REST direto?** O cálculo é longo; com fila o usuário recebe o número na hora e o lote fica
guardado até ser concluído — se o trabalhador cair, a mensagem reaparece e outro processa.

**O que é o tempo de invisibilidade e por que 30 s?** Enquanto um trabalhador processa a mensagem, ela fica oculta
dos outros. Se não for apagada em 30 s, reaparece. Precisa ser maior que o tempo de um lote (poucos segundos) e da
agregação; quanto menor, mais rápida a recuperação.

**Como garantem que um lote não é somado duas vezes?** (1) O lote é registrado no DynamoDB com escrita condicional
`attribute_not_exists` — o segundo registro é recusado; (2) a agregação lê os arquivos `0..N-1` do S3, cada um uma
vez; (3) a seed do lote é fixa, então reprocessar gera o mesmo arquivo; (4) a entrada só aceita o primeiro
resultado (`WHERE status <> 'CONCLUIDA'`).

**E se a mesma requisição POST chegar duas vezes?** A `Idempotency-Key` tem `UNIQUE` no banco; o
`INSERT ... ON CONFLICT DO NOTHING` não cria a segunda; a API devolve a simulação existente com 200.

**E se a entrada morrer depois do INSERT e antes de mandar para a fila?** A coluna `enfileirada` fica falsa. O
cliente repete com a mesma chave (não recebeu resposta) e a entrada reenvia os lotes. Lote repetido na fila não
causa efeito (DynamoDB condicional).

**Por que o ranking pode ler da réplica e a situação não?** A replicação é assíncrona: logo após criar a simulação
a réplica pode não ter a linha. O ranking tolera alguns segundos de atraso; a situação do pedido não.

**Por que DynamoDB para os lotes e RDS para as simulações?** Lotes: acesso por chave, escrita condicional atômica e
leitura consistente — e são do serviço de trabalho. Simulações: consultas com ordenação (ranking) e réplica de
leitura — e são da entrada. Assim nenhum serviço escreve nos dados do outro.

**Onde está o paralelismo?** Em dois níveis: vários processos por instância (`multiprocessing`, um lote por processo,
um por vCPU) e várias instâncias consumindo a mesma fila.

**Como funciona o Monte Carlo?** Para cada cenário, 252 dias; em cada dia sorteia os retornos das ações juntas
(normal multivariada com a covariância histórica, via Cholesky, ou um dia real do histórico); acumula, calcula o
valor da carteira e o drawdown. O VaR 95% é o percentil 95 das perdas dos 1 milhão de cenários.

**Por que filtrar retornos acima de 25%?** O COTAHIST da B3 não é ajustado por desdobramentos/grupamentos (ex.: BBAS3
e MGLU3 em 2024); esses saltos não são variação de mercado.

**Onde estão as credenciais?** Em lugar nenhum do repositório. As instâncias usam o papel `LabRole` (perfil
`LabInstanceProfile`); a senha do banco e o token interno são gerados pelo script e lidos do SSM Parameter Store.

**Quem pode acessar o banco?** Só o grupo de segurança da entrada, na porta 5432. SSH só do IP da equipe.

**O que acontece se o primário do RDS cair?** Não temos Multi-AZ: criação e consulta falham até promover a réplica
(manual). Escolha consciente por custo; com Multi-AZ o failover seria automático em 1–2 min.

**Como o ALB sabe que uma instância caiu?** `GET /saude` a cada 10 s; 2 falhas seguidas tiram a instância (~20 s).
