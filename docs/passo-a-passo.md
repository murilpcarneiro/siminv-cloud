# Passo a passo do dia da apresentação

Só precisa do navegador; não instala nada no notebook. Comece **45 min antes** da aula.
A mesma sequência com prints de cada tela está em [guia-ilustrado.md](guia-ilustrado.md).

---

## Parte A: preparação

### 1. Ligar o Learner Lab (≈ 3 min)

1. Acesse **awsacademy.instructure.com** e faça login.
2. Abra o curso **AWS Academy Learner Lab [186501]**, vá em **Módulos** e clique em **"Iniciar os laboratórios de
   aprendizagem"**.
3. Clique em **▶ Start Lab**. A bolinha ao lado de "AWS" fica **amarela**.
   - Se ela voltar a ficar **vermelha**, clique em **Start Lab de novo** (acontece no primeiro clique).
4. Espere a bolinha ficar **verde** (1 a 2 min) e clique em **AWS**. O console abre em outra aba.

### 2. Abrir o CloudShell (≈ 1 min)

1. No console, confira no canto superior direito se a região é **Norte da Virgínia (us-east-1)**.
2. Clique no ícone **`>_`** da barra de cima (CloudShell). Se aparecer a janela de boas-vindas, é só fechar.
3. Espere aparecer o prompt `$`.

### 3. Baixar o projeto e implantar (≈ 20 min, o mais demorado)

Cole no CloudShell, trocando o IP, e aperte Enter. Antes, abra https://checkip.amazonaws.com **no notebook** e copie o número. É ele que pode usar SSH (requisito R8);
sem essa linha, o script libera o IP do CloudShell, que não é o da equipe.

```bash
export IP_EQUIPE=SEU.IP.AQUI/32
rm -rf ~/simulacao-investimentos ~/siminv-cloud
git clone https://github.com/murilpcarneiro/siminv-cloud.git && cd ~/siminv-cloud
bash infra/implantar.sh
```

**O que vai aparecer:**

- Primeiro, linhas com `==`: bucket criado, código enviado, segredos gerados e as sub-redes de us-east-1a e
  us-east-1b.
- Depois, `Waiting for stack create/update to complete`. Aqui ele **fica parado uns 18 minutos** criando o
  banco e a cópia. **Isso é normal; não feche a aba.**
- No fim, `implantação concluída` e duas tabelas: o **endereço** do serviço
  (`http://siminv-alb-....elb.amazonaws.com`) e as **4 instâncias** com a zona de cada uma.

**Tire um print dessa tela final:** é o que o Murilo mostra na parte de Implantação.

**Se o CloudShell desconectar no meio:** não tem problema, a AWS continua criando. Abra o CloudShell de novo e
rode:

```bash
export IP_EQUIPE=SEU.IP.AQUI/32
cd ~/siminv-cloud && bash infra/implantar.sh
```

Ele espera terminar e imprime as tabelas.

### 4. Esperar as máquinas ficarem prontas (≈ 2 min)

As máquinas ainda estão instalando o Python. Teste até aparecer `"status":"ok"`:

```bash
URL=$(aws cloudformation describe-stacks --stack-name siminv --query "Stacks[0].Outputs[?OutputKey=='Endereco'].OutputValue" --output text)
curl -s $URL/saude; echo
```

Se der `502 Bad Gateway`, espere 30 s e rode a linha do `curl` de novo.

### 5. Aquecer e testar (≈ 1 min)

```bash
python3 cliente/siminv.py enviar
```

Você deve ver o progresso dos lotes dividido entre duas instâncias e, no fim, **`CONCLUÍDA em ~14 s`** com o VaR.

### 6. Ensaiar o teste de falha, quem apresenta é o João Felipe (≈ 2 min + 3 min de espera)

```bash
python3 cliente/siminv.py falha
```

- Ele envia 3 milhões de cenários, **encerra uma das máquinas sozinho** e, no fim, imprime o "REGISTRO DO TESTE
  DE FALHA" com o tempo de recuperação.
- **Depois do ensaio, espere uns 3 min**: o Auto Scaling sobe uma máquina nova para repor a que caiu. Confira se
  voltaram a ser 2:

  ```bash
  aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names siminv-trabalho --query 'AutoScalingGroups[0].Instances[].[InstanceId,AvailabilityZone,LifecycleState]' --output text
  ```

  Tem que aparecer **duas linhas com `InService`**, uma em 1a e outra em 1b.

### 7. Deixar as abas abertas para a apresentação

| Aba | Como abrir | Usada por |
|---|---|---|
| CloudShell, aba 1 | Já está aberta | Murilo, João Felipe, Vithor |
| CloudShell, aba 2 (logs) | No CloudShell, clique no **+**, rode `cd ~/siminv-cloud` e depois `bash cliente/logs.sh trabalho 12 -f` | João Felipe |
| CloudFormation | Console → pesquisar "CloudFormation" → pilha `siminv` | Murilo |
| Diagrama | `docs/arquitetura.pdf` no GitHub, página 1 | Paulo |
| RDS | Console → "RDS" → **Bancos de dados**: aparecem `siminv-primario` e `siminv-replica` | Vithor |
| Custo | https://calculator.aws/#/estimate?id=e311899302b4e96d02564544922cc0d8656d0e9e | Murilo |

**Sobre a aba de logs:** o `logs.sh` ainda não foi testado na AWS de verdade. Rode-o já na preparação. Se der
erro, não tem problema: a saída do `siminv.py falha` já mostra quantos lotes cada máquina fez.

---

## Parte B: os 10 minutos (cada um roda a sua parte)

**1. Murilo, Implantação (1 min):** mostre o print ou a tela final do `implantar.sh` e a pilha `siminv` no
CloudFormation. Se quiser mostrar o script rodando ao vivo:

```bash
bash infra/implantar.sh
```

Sem mudanças, ele termina em segundos.

**2. Paulo, Arquitetura (2 min):** mostre o diagrama do PDF. Não roda comando.

**3. João Felipe, Comunicação (2 min):** na aba 1 do CloudShell:

```bash
python3 cliente/siminv.py repetir
```

Aponte na tela: **HTTP 201**, depois **HTTP 200 "pedido repetido"** e **"Mesma simulação? SIM"**.

**4. Vithor, Dados (1,5 min):** mostre a aba do RDS com o primário e a réplica, cada um com sua zona. Depois, no
CloudShell:

```bash
python3 cliente/siminv.py ranking
```

Aponte **`fonte: replica`** e o atraso.

**5. João Felipe, Falha (2,5 min):** antes, confira que há 2 máquinas `InService` (comando do passo 6). Depois, na
aba 1:

```bash
python3 cliente/siminv.py falha
```

- Quando aparecer **`>>> ENCERRANDO i-...`**, fale: "acabei de derrubar essa máquina, com o pedido em andamento."
- Na aba 2, os logs mostram a outra máquina continuando o trabalho.
- No fim, leia o **REGISTRO DO TESTE DE FALHA**: 150 de 150 lotes, 3.000.000 de cenários e o tempo de recuperação.

**6. Murilo, Custo (1 min):** mostre a aba da Pricing Calculator: US$ 108,80, e o item mais caro é o EC2.

---

## Parte C: se algo der errado

| Problema | O que fazer |
|---|---|
| Start Lab não fica verde | Clicar de novo; esperar 2 min |
| `implantar.sh` deu erro no meio | Rodar `bash infra/implantar.sh` de novo; ele continua de onde parou |
| `502 Bad Gateway` | As máquinas ainda estão instalando; esperar 1 a 2 min |
| `siminv.py` diz "serviço indisponível" | Testar `curl -s $URL/saude`; se falhar, esperar as máquinas |
| Teste de falha não derruba nenhuma máquina | Só há 1 máquina trabalhando; esperar a segunda ficar `InService` e rodar de novo |
| Teste de falha travou | **Não** pare o sistema antes. Derrube a máquina pelo console: EC2 → Instâncias → marcar uma `siminv-trabalho` → Estado da instância → Encerrar |
| CloudShell desconectou | Abrir de novo, rodar `cd ~/siminv-cloud` e continuar |

---

## Parte D: depois da apresentação (não esqueçam)

```bash
cd ~/siminv-cloud && bash infra/remover.sh
```

Leva uns 7 min e termina com `tudo removido`. Depois, clique em **End Lab** no Learner Lab.

---

**Resumo dos tempos:** Start Lab (3 min) + implantação (20 min) + testes e ensaio (8 min) ≈ **31 min**. Começando
45 min antes, sobra margem para algum imprevisto.
