# CLAUDE.md — Simulação de investimentos (Tema D)

Projeto da disciplina Sistemas Distribuídos e Paralelos (CESUPA 2026.2, Prof. Fábio Araújo). Equipe: Murilo
Pantoja Carneiro, Paulo Ricardo da Rocha Cunha, Vithor dos Santos Santa Rosa, João Felipe da Rocha Soares.
Apresentação: **02/12/2026**, 10 min com demonstração ao vivo + arguição individual.

O sistema recebe uma carteira de ações da B3 e devolve o VaR em 1 ano por Monte Carlo (1 milhão de cenários).
Padrão: entrada (Flask, ALB, RDS PostgreSQL primário + réplica) → fila SQS → trabalho (2 instâncias,
multiprocessing, DynamoDB + S3), em us-east-1a e us-east-1b. Detalhes: `README.md`, `docs/arquitetura.md`,
`docs/roteiro-apresentacao.md`.

## Ambiente: AWS Academy Learner Lab

- Tudo roda no **AWS CloudShell** (região us-east-1), aberto a partir do console do Learner Lab. Ele já tem AWS
  CLI, Python 3 e git. Não há credenciais AWS no notebook e não devem ser criadas.
- O login no AWS Academy (Canvas) e no GitHub é feito pela pessoa, não pelo Claude.
- Curso: **AWS Academy Learner Lab [186501]** → Módulos → "Iniciar os laboratórios de aprendizagem".
- **Start Lab pode não pegar no primeiro clique**: a bolinha fica amarela e volta a vermelha. Clique de novo e
  espere ficar verde (1–2 min). Depois clique em "AWS" para abrir o console.
- Papel: `LabRole` / `LabInstanceProfile` (não dá para criar papéis IAM). A sessão dura 4 h e o crédito é de US$ 50.

## Roteiro do dia da apresentação

Versão para pessoas, mais detalhada: `docs/passo-a-passo.md`.

1. **≥ 40 min antes:** Start Lab → console → CloudShell. Rodar:
   ```bash
   rm -rf ~/simulacao-investimentos      # cópia antiga enviada por zip em 30/11, se existir
   git clone https://github.com/murilpcarneiro/siminv-cloud.git || (cd siminv-cloud && git pull)
   export IP_EQUIPE=<ip-do-notebook>/32   # https://checkip.amazonaws.com no notebook (R8)
   cd ~/siminv-cloud && bash infra/implantar.sh
   ```
   A implantação leva ~18–20 min (RDS + réplica). Termina imprimindo o endereço do ALB e as 4 instâncias com a
   zona. Sempre rodar os scripts com `bash` (não depender de permissão de execução).
2. Esperar ~2 min após o fim (as instâncias instalam dependências) e conferir: `curl -s <Endereco>/saude`.
3. Aquecimento: `python3 cliente/siminv.py enviar` (≈ 14 s com 2 trabalhadores).
4. Ensaiar o teste de falha uma vez: `python3 cliente/siminv.py falha` (3 milhões de cenários, encerra uma
   instância de trabalho via AWS CLI e imprime horários e tempo de recuperação). O Auto Scaling sobe outra
   instância em ~2–3 min; esperar ela ficar pronta antes da apresentação.
5. Logs ao vivo sem SSH: `bash cliente/logs.sh trabalho 12 -f` (usa SSM).
6. **Depois da apresentação:** `bash infra/remover.sh` (~7 min) e conferir que não sobrou nada:
   `aws cloudformation describe-stacks --stack-name siminv` deve dizer "does not exist".

Durante os 10 minutos, **a equipe roda os comandos**, não o Claude. Antes e depois, o Claude pode operar.

## Comandos úteis (no CloudShell, dentro do repositório)

| Para quê | Comando |
|---|---|
| Idempotência (mesma chave 2×) | `python3 cliente/siminv.py repetir` |
| Ranking (lido da réplica) | `python3 cliente/siminv.py ranking` |
| Situação de uma simulação | `python3 cliente/siminv.py status <id>` |
| Instâncias do trabalho e zonas | `aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names siminv-trabalho --query 'AutoScalingGroups[0].Instances[].[InstanceId,AvailabilityZone,LifecycleState]' --output text` |
| Medir com 1 instância | `aws autoscaling update-auto-scaling-group --auto-scaling-group-name siminv-trabalho --min-size 1 --desired-capacity 1` (voltar com `--desired-capacity 2`) |
| Endereço do serviço | `aws cloudformation describe-stacks --stack-name siminv --query "Stacks[0].Outputs[?OutputKey=='Endereco'].OutputValue" --output text` |

O cliente descobre o endereço sozinho pela pilha; fora do CloudShell use `SIMINV_URL=http://...`.

## Pegadinhas já resolvidas (não reintroduzir)

- **Prazo de leitura do SQS > long polling.** `trabalhador.py` usa `CONFIG_SQS` com `read_timeout = 30 s` para
  `WaitTimeSeconds = 20`. Com prazo menor, o botocore abandona a requisição, o SQS entrega a mensagem a ela e a
  mensagem fica invisível à toa por 30 s (a simulação de 1 milhão ia de 14 s para 92 s).
- O console do EC2 pode não carregar no navegador do Claude ("Unable to load content"). Usar a AWS CLI no
  CloudShell e o SSM (`aws ssm send-command`) para olhar as instâncias e os logs.
- Upload no CloudShell (Ações → Carregar arquivo) **ignora silenciosamente** um arquivo com o mesmo nome de um
  enviado antes; preferir `git clone`/`git pull`. Arquivos descompactados perdem o bit de execução → usar `bash`.
- O IP liberado para SSH é detectado automaticamente; no CloudShell ele detecta o IP do próprio CloudShell.
  Para SSH do notebook: `IP_EQUIPE=<ip-do-notebook>/32 bash infra/implantar.sh` (SSH não é necessário para a
  demonstração; os logs vêm pelo SSM).
- O COTAHIST da B3 não é ajustado por desdobramento: `montecarlo.py` descarta retornos diários com |log| > 0,25.

## Números medidos na AWS (30/11/2026)

- 1 milhão de cenários: **26,4 s com 1 instância de trabalho, 14,4 s com 2** (1,83×).
- Teste de falha (3 milhões): instância de 1b encerrada após 8 lotes; a de 1a concluiu 150/150 lotes,
  3.000.000 de cenários, **71 s** da falha à conclusão.
- Queda de uma instância da entrada: ~19 s com falhas intermitentes, depois 100% pela outra zona.
- Custo: **US$ 108,80/mês** — https://calculator.aws/#/estimate?id=e311899302b4e96d02564544922cc0d8656d0e9e
  (item mais caro: EC2, US$ 32,93; depois RDS com réplica, US$ 30,88).

## Regras da disciplina que afetam o trabalho do Claude

- **Nenhuma credencial no repositório** (desconto de 0,3). Senha do banco e token interno são gerados pelo
  `implantar.sh` e ficam no SSM Parameter Store.
- O **texto do documento de arquitetura é da equipe** (seção 8 das regras). O Claude pode revisar, ajustar números
  e gerar o PDF (`py docs/gerar_pdf.py`, precisa de `pip install markdown` e Edge/Chrome), mas não reescrever o
  texto no lugar deles. A seção 9 do documento declara o uso de IA; manter atualizada.
- Na arguição cada integrante precisa explicar qualquer trecho do código: ao mudar código, explicar a mudança.
- Recursos criados à mão no console zeram o item de implantação: criar/alterar só pelo `infra/`.

## Testes locais (sem AWS)

`moto_server` (AWS simulada) + PostgreSQL local (ex.: `npx @electric-sql/pglite-socket` / `pglite-server -p 5433
-m 20`), com `AWS_ENDPOINT_URL`, `DB_SENHA` e `TOKEN_INTERNO` no ambiente. O long polling do moto é lento e
distorce tempos; serve para testar a lógica, não para medir.
