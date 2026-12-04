# Guia ilustrado da apresentação

Ensaio completo feito em 01/12/2026, com prints de cada etapa. Os comandos estão também em
[passo-a-passo.md](passo-a-passo.md). Comecem **45 min antes** da aula.

---

## Parte A: preparação

### 1. Ligar o Learner Lab

No curso **AWS Academy Learner Lab [186501]** → Módulos → "Iniciar os laboratórios de aprendizagem", clique em
**▶ Start Lab** e espere a bolinha ao lado de **AWS** ficar **verde** (1 a 2 min). O timer mostra quanto tempo de
sessão resta. Se a bolinha voltar a ficar vermelha, clique em Start Lab de novo.

![Learner Lab com a bolinha verde](imagens/01-lab-verde.png)

### 2. Abrir o console e o CloudShell

Clique em **AWS** (ao lado da bolinha verde). Confira no canto superior direito a região **Norte da Virgínia**.

![Console da AWS](imagens/02-console.png)

Clique no ícone **`>_`** da barra de cima. **Dica para o projetor:** no CloudShell, engrenagem →
Preferências → Tamanho da fonte **Média** (os prints deste guia usam essa fonte). O CloudShell abre como um painel embaixo; para ter a tela cheia, abra
https://us-east-1.console.aws.amazon.com/cloudshell/home?region=us-east-1 e feche a janela de boas-vindas.

![CloudShell aberto como painel](imagens/03-cloudshell.png)

> **Importante:** abram as abas do **RDS** e do **CloudFormation antes** do CloudShell. O CloudShell só mantém
> uma conexão: quando ele abre sozinho em outra aba do console, a aba principal desconecta. Se o painel do
> CloudShell aparecer numa aba do RDS, feche no **X**.

### 3. Baixar o projeto e implantar (≈ 20 min)

Antes, abra https://checkip.amazonaws.com **no notebook** e copie o número. É ele que pode usar SSH (requisito R8);
sem essa linha, o script libera o IP do CloudShell, que não é o da equipe.

```bash
export IP_EQUIPE=SEU.IP.AQUI/32
rm -rf ~/simulacao-investimentos ~/siminv-cloud
git clone https://github.com/murilpcarneiro/siminv-cloud.git && cd ~/siminv-cloud
bash infra/implantar.sh
```

O script cria o bucket, envia o código, gera os segredos no SSM e encontra as sub-redes de us-east-1a e
us-east-1b. Depois fica em `Waiting for stack create/update to complete` por uns **18 min**. É normal.

![Início da implantação](imagens/04-implantar-inicio.png)

Enquanto espera, dá para ver no **CloudFormation** (pilha `siminv` → aba **Recursos**) o que já foi criado. É a
tela que o Murilo mostra para provar que tudo saiu do script.

![CloudFormation criando os recursos](imagens/05-cloudformation.png)

**Se o CloudShell desconectar** ("Click inside the terminal window to reconnect"): clique dentro do terminal. A
AWS continua criando tudo mesmo desconectado, e o script continua esperando.

![CloudShell desconectado](imagens/06-cloudshell-desconectado.png)

Para acompanhar pela linha de comando, abra outra aba do CloudShell (botão **+** ou **Ações → Nova guia**):

```bash
aws cloudformation describe-stack-resources --stack-name siminv --query 'StackResources[].[LogicalResourceId,ResourceStatus]' --output table
```

O último a ficar pronto é a **BancoReplica**.

![Recursos pela linha de comando](imagens/07-recursos-cli.png)

**Fim da implantação** (nos ensaios: 18 a 19 min). Tire um print desta tela: tem o horário, o endereço do serviço, os dois
bancos e as **4 instâncias** com a zona de cada uma.

![Implantação concluída](imagens/08-implantacao-concluida.png)

### 4. Esperar as máquinas ficarem prontas

```bash
URL=$(aws cloudformation describe-stacks --stack-name siminv --query "Stacks[0].Outputs[?OutputKey=='Endereco'].OutputValue" --output text)
curl -s $URL/saude; echo; curl -s $URL/saude; echo
```

Duas chamadas seguidas respondidas por instâncias de **zonas diferentes**: é o balanceador distribuindo.

![Saúde das duas entradas](imagens/09-saude.png)

### 5. Aquecer

```bash
python3 cliente/siminv.py enviar
```

![Simulação de 1 milhão de cenários](imagens/10-enviar.png)

- `HTTP 201`: pedido criado e dividido em **50 lotes**.
- `PROCESSANDO`: quantos lotes cada máquina de trabalho fez (uma em 1a, outra em 1b).
- `CONCLUÍDA em 14.5 s`, **VaR 95% = R$ 19.132 (19,13%)**: com 95% de confiança, a carteira de R$ 100 mil não
  perde mais que isso em 1 ano.
- `total de lotes registrados: 50 de 50`.

---

## Parte B: os 10 minutos

### 1. Murilo, Implantação (1 min)

Mostre a tela final do `implantar.sh` (imagem 8) e a pilha no CloudFormation (imagem 5).

> "Tudo foi criado por este script, nada à mão. A senha do banco e o token são gerados pelo script e ficam no
> SSM; as máquinas usam o papel LabRole. Rodando de novo, sem mudanças, ele termina em segundos."

### 2. Paulo, Arquitetura (2 min)

Mostre o diagrama (página 1 do `docs/arquitetura.pdf`) e percorra o caminho de um pedido.

![Diagrama da arquitetura](imagens/00-diagrama.png)

> "O usuário passa pelo balanceador, que escolhe uma das duas entradas. A entrada grava o pedido no banco e
> divide em lotes na fila. As duas máquinas de trabalho, uma em cada zona, pegam os lotes. Escolhemos a fila
> porque o cálculo é demorado e uma máquina que cai não pode perder o pedido."

A imagem 9 (duas chamadas atendidas por zonas diferentes) também ajuda a mostrar o balanceamento.

### 3. João Felipe, Comunicação (2 min)

```bash
python3 cliente/siminv.py repetir
```

![Mesmo pedido duas vezes](imagens/11-repetir.png)

Aponte: **1ª chamada `HTTP 201`**; **2ª com a mesma `Idempotency-Key`: `HTTP 200 (pedido repetido: nada novo
criado)`**, **mesmo id**; `Mesma simulação? SIM`; e a simulação rodou uma vez só (50 de 50 lotes).

> "A chave vai com o pedido e é única no banco. Se a resposta se perder e o cliente tentar de novo, o banco
> devolve o mesmo pedido em vez de criar outro."

### 4. Vithor, Dados (1,5 min)

Console → **RDS → Bancos de dados**:

![Primário e réplica no RDS](imagens/12-rds.png)

- `siminv-primario`: função **Principal**, zona **us-east-1a**.
- `siminv-replica`: função **Réplica**, zona **us-east-1b**.

```bash
python3 cliente/siminv.py ranking
```

![Ranking lido da réplica](imagens/13-ranking.png)

> "A situação do pedido é lida do primário, porque logo depois de criar a réplica pode não ter a linha. O
> ranking pode vir alguns segundos atrasado, então é lido da réplica: aqui aparece `fonte: replica` e o atraso."

### 5. João Felipe, Falha (2,5 min)

**Antes:** abra uma segunda aba do CloudShell com os logs ao vivo (eles atualizam a cada 5 s):

```bash
cd ~/siminv-cloud && bash cliente/logs.sh trabalho 10 -f
```

![Logs das duas máquinas de trabalho](imagens/14-logs.png)

Na aba principal:

```bash
python3 cliente/siminv.py falha
```

Quando aparecer `>>> ENCERRANDO i-... com o pedido em andamento`: "acabei de derrubar essa máquina". A contagem da
máquina derrubada **para** e a da outra continua subindo.

![Máquina encerrada com o pedido em andamento](imagens/15-falha-encerrando.png)

Na aba dos logs, agora só aparece **uma** máquina, que continua os lotes sozinha:

![Logs depois da queda](imagens/16-logs-apos-queda.png)

No fim, leia o registro:

![Registro do teste de falha](imagens/17-registro-falha.png)

> "A máquina de 1b caiu 4 segundos depois do envio. A de 1a fez os outros 142 lotes. 150 de 150 lotes, 3
> milhões de cenários: nada perdido, nada duplicado. Tempo de recuperação: 74 segundos. Os lotes que estavam
> na máquina que caiu voltaram para a fila em até 30 segundos, porque a mensagem só é apagada depois de gravar
> o resultado."

**Depois do ensaio**, espere uns 3 min: o Auto Scaling sobe uma máquina nova. Confira que voltaram a ser 2:

```bash
aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names siminv-trabalho --query 'AutoScalingGroups[0].Instances[].[InstanceId,AvailabilityZone,LifecycleState]' --output text
```

### 6. Murilo, Custo (1 min)

Abra https://calculator.aws/#/estimate?id=e311899302b4e96d02564544922cc0d8656d0e9e

![Estimativa de custo](imagens/18-custo.png)

> "Custo mensal: US$ 108,80. O item mais caro são as máquinas EC2, US$ 32,93, seguidas pelo banco com a réplica.
> Para reduzir: trabalhadores em Spot, que o sistema já tolera perder, e escalar pela fila."

---

## Parte D: depois da apresentação

Pare os logs (Ctrl+C) e remova tudo:

```bash
cd ~/siminv-cloud && bash infra/remover.sh
```

![Remoção](imagens/19-remover-inicio.png)

Leva uns 7 a 10 min e termina com `tudo removido`. Confira que não sobrou nada (tudo vazio e a pilha
"does not exist"):

```bash
echo PILHA: $(aws cloudformation describe-stacks --stack-name siminv 2>&1 | grep -o 'does not exist'); echo RDS: $(aws rds describe-db-instances --query 'DBInstances[].DBInstanceIdentifier' --output text); echo EC2: $(aws ec2 describe-instances --filters Name=instance-state-name,Values=pending,running,stopping,stopped --query 'Reservations[].Instances[].InstanceId' --output text)
```

![Tudo removido](imagens/20-remover-fim.png)

Depois, clique em **End Lab** no Learner Lab.

---

## Tempos dos ensaios de 01/12

| Etapa | Tempo |
|---|---|
| Start Lab até a bolinha verde | ~2 min |
| `implantar.sh` | 18 a 19 min |
| Máquinas prontas depois do script | já estavam (≤ 1 min) |
| `enviar` (1 milhão de cenários) | 14 s |
| `repetir` | 15 s |
| `falha` (3 milhões de cenários) | 73 a 76 s no total, recuperação de 71 a 74 s |
| `remover.sh` | 7 a 9 min |
