# Simulação de investimentos na nuvem (Tema D)

Sistemas Distribuídos e Paralelos · CESUPA · 2026.2 · Prof. Fábio Araújo

**Equipe:** Murilo Pantoja Carneiro, Paulo Ricardo da Rocha Cunha, Vithor dos Santos Santa Rosa, João Felipe da Rocha Soares

O sistema recebe uma carteira de ações e devolve a **perda máxima esperada em 1 ano** (VaR 95% e 99%, CVaR,
drawdown), calculada por **Monte Carlo com 1 milhão de cenários** a partir das **cotações históricas públicas da B3**
(arquivos COTAHIST 2023–2025).

```
usuário ──HTTP──▶ ALB ──▶ entrada (2 instâncias, zonas a/b) ──SQS──▶ trabalho (2 instâncias, zonas a/b)
                              │  ▲                                        │
                    PostgreSQL│  └──────── REST /internos (progresso, resultado)
               primário (a) + réplica (b)          DynamoDB (lotes) + S3 (resultados dos lotes)
```

Detalhes em [docs/arquitetura.md](docs/arquitetura.md). Passo a passo do dia da apresentação em
[docs/passo-a-passo.md](docs/passo-a-passo.md). Roteiro da apresentação em
[docs/roteiro-apresentacao.md](docs/roteiro-apresentacao.md).

## Estrutura

| Diretório       | Conteúdo |
|-----------------|----------|
| `entrada/`      | Serviço de entrada (Flask + Gunicorn): API REST, idempotência, dono da tabela `simulacoes` no RDS |
| `trabalhador/`  | Serviço de trabalho: consome a fila, simula os lotes em vários processos, agrega o resultado |
| `infra/`        | `template.yaml` (CloudFormation), `implantar.sh` (cria/atualiza tudo), `remover.sh` |
| `cliente/`      | `siminv.py`: envia pedidos, repete com a mesma chave, faz o teste de falha cronometrado |
| `dados/`        | `preparar_cotacoes.py` (baixa e converte o COTAHIST da B3) e `cotacoes.csv` já gerado |
| `docs/`         | Documento de arquitetura e roteiro da apresentação |

## Como implantar (AWS Academy Learner Lab)

1. Inicie o Learner Lab e abra o **AWS CloudShell** na região **us-east-1** (já tem AWS CLI, Python 3 e git).
   Alternativa: um terminal Linux/WSL com AWS CLI v2 e Python 3, colando em `~/.aws/credentials` as credenciais
   de *AWS Details → AWS CLI* do Learner Lab (elas mudam a cada sessão e **nunca** vão para o repositório).
2. Clone o repositório e rode o script:

   ```bash
   git clone https://github.com/murilpcarneiro/siminv-cloud.git && cd siminv-cloud
   bash infra/implantar.sh
   ```

   O script:
   - cria o bucket `siminv-<conta>` e envia as cotações e o código (zip versionado pelo hash);
   - gera a senha do banco e o token interno e guarda no **SSM Parameter Store** (nada de credencial no git);
   - descobre a VPC padrão e as sub-redes de `us-east-1a` e `us-east-1b`;
   - cria ou atualiza a pilha CloudFormation `siminv` (SQS + fila de mensagens mortas, DynamoDB, RDS PostgreSQL
     primário + réplica de leitura, ALB, dois Auto Scaling Groups com 2 instâncias cada).

   A primeira execução leva **cerca de 20–25 min** (o RDS e a réplica são o que demora). Rodar de novo só atualiza
   o que mudou. No fim, o script imprime o endereço do serviço e as instâncias com zona e horário.

   O SSH (porta 22) é liberado só para o IP de quem rodou o script. Se for usar SSH de outra máquina:
   `IP_EQUIPE=200.1.2.3/32 bash infra/implantar.sh`.

3. **Ao fim de cada sessão de trabalho**, para economizar crédito: `bash infra/remover.sh` (apaga tudo).
   Na próxima sessão, `bash infra/implantar.sh` recria. No dia da apresentação, rode o `implantar.sh` **pelo menos
   30 min antes**.

## Como enviar um pedido de teste

Pelo navegador: abra o endereço impresso pelo script (`http://siminv-alb-....elb.amazonaws.com`).

Pela linha de comando (no CloudShell, dentro do repositório; o endereço é lido da pilha automaticamente):

```bash
python3 cliente/siminv.py enviar                       # carteira padrão, 1 milhão de cenários
python3 cliente/siminv.py enviar --carteira PETR4=50,VALE3=50 --metodo bootstrap
python3 cliente/siminv.py repetir                      # mesmo pedido 2x com a mesma Idempotency-Key
python3 cliente/siminv.py ranking                      # lido da réplica
python3 cliente/siminv.py status <id>
python3 cliente/siminv.py falha                        # teste de falha (encerra uma instância de trabalho)
```

Com `curl`:

```bash
URL=$(aws cloudformation describe-stacks --stack-name siminv --query "Stacks[0].Outputs[?OutputKey=='Endereco'].OutputValue" --output text)
curl -i -X POST $URL/simulacoes -H 'Content-Type: application/json' -H "Idempotency-Key: teste-123" \
     -d '{"carteira": {"PETR4": 40, "VALE3": 30, "ITUB4": 30}, "valor": 100000, "cenarios": 1000000}'
curl -s $URL/simulacoes/<id>
```

## Ver os logs das instâncias

Sem SSH, pelo AWS Systems Manager (no CloudShell):

```bash
bash cliente/logs.sh                    # últimas 15 linhas de cada instância de trabalho
bash cliente/logs.sh trabalho 12 -f     # atualiza a cada 5 s (Ctrl+C para sair)
bash cliente/logs.sh entrada 20         # instâncias do serviço de entrada
```

Por SSH, se preferir (o `labsuser.pem` é baixado em *AWS Details* no Learner Lab e o IP precisa estar liberado
em `IP_EQUIPE`): `ssh -i labsuser.pem ec2-user@<ip-publico>` e `sudo journalctl -u siminv-trabalho -f`.

A resposta da API também mostra quais instâncias processaram cada lote (`lotes_por_instancia`) e o cabeçalho `X-Instancia` mostra qual instância da entrada respondeu.

## Medir o tempo com 1 e com 2 instâncias de trabalho (R2)

```bash
aws autoscaling update-auto-scaling-group --auto-scaling-group-name siminv-trabalho --min-size 1 --desired-capacity 1
python3 cliente/siminv.py enviar          # anote "CONCLUÍDA em X s"
aws autoscaling update-auto-scaling-group --auto-scaling-group-name siminv-trabalho --min-size 1 --desired-capacity 2
# espere a 2ª instância ficar pronta (~2 min) e rode de novo
python3 cliente/siminv.py enviar
```

## Rodar localmente (desenvolvimento)

Os serviços leem tudo de variáveis de ambiente (`FILA_URL`, `BUCKET`, `TABELA_LOTES`, `DB_HOST`, ...). Para testar
sem AWS, usamos o [moto](https://github.com/getmoto/moto) (`moto_server`) com `AWS_ENDPOINT_URL` apontando para ele,
um PostgreSQL local e as variáveis `DB_SENHA` e `TOKEN_INTERNO` (que só existem para teste local).

## Atualizar as cotações

```bash
python3 dados/preparar_cotacoes.py 2023 2024 2025
```
