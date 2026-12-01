"""Serviço de trabalho: consome a fila SQS e executa a simulação.

Vários processos rodam o mesmo laço (um lote de cenários por processo).
Tipos de mensagem:
  {"tipo": "lote", ...}     simula um lote e guarda o resultado no S3
  {"tipo": "agregar", ...}  soma todos os lotes (uma única vez cada) e
                            entrega o resultado ao serviço de entrada

Dados deste serviço:
  - S3  lotes/<simulacao>/<lote>.npy       resultado bruto de cada lote
  - S3  resultados/<simulacao>.json        resultado agregado
  - DynamoDB tabela de lotes concluídos    (chave: simulacao_id + lote)

Regras que garantem "sem perda e sem duplicação":
  1. A mensagem só é apagada da fila depois que o resultado foi gravado.
     Se a instância morrer no meio, a mensagem volta a ficar visível após o
     tempo de invisibilidade e outra instância a processa.
  2. O registro do lote no DynamoDB usa escrita condicional
     (attribute_not_exists): um lote entregue duas vezes conta uma vez só.
  3. A seed de cada lote é fixa: reprocessar gera o mesmo arquivo no S3.
"""
import io
import json
import logging
import multiprocessing
import os
import signal
import socket
import time
import urllib.request

import boto3
import numpy as np
import requests
from botocore.config import Config
from botocore.exceptions import ClientError

import montecarlo

REGIAO = os.environ.get("REGIAO", "us-east-1")
FILA_URL = os.environ["FILA_URL"]
BUCKET = os.environ["BUCKET"]
TABELA_LOTES = os.environ["TABELA_LOTES"]
ENTRADA_URL = os.environ["ENTRADA_URL"].rstrip("/")
PROCESSOS = int(os.environ.get("PROCESSOS", str(os.cpu_count() or 2)))
CHAVE_COTACOES = os.environ.get("CHAVE_COTACOES", "dados/cotacoes.csv")

# Prazo e novas tentativas das chamadas à AWS (SQS, S3, DynamoDB):
# 2 s para conectar, 10 s para responder, até 4 tentativas no total com
# espera exponencial e aleatória entre elas (modo "standard" do botocore).
CONFIG_AWS = Config(region_name=REGIAO, connect_timeout=2, read_timeout=10,
                    retries={"max_attempts": 4, "mode": "standard"})
# Na fila o prazo de resposta precisa ser MAIOR que a espera do long polling
# (20 s). Se o cliente desistir antes, o SQS entrega a mensagem para a
# requisição abandonada e ela fica invisível à toa até o fim da invisibilidade.
ESPERA_FILA = 20
CONFIG_SQS = Config(region_name=REGIAO, connect_timeout=2, read_timeout=ESPERA_FILA + 10,
                    retries={"max_attempts": 4, "mode": "standard"})

# Chamada REST ao serviço de entrada
PRAZO_REST = 3          # segundos
TENTATIVAS_REST = 4     # esperas de 0,5; 1; 2 s entre elas


def metadados_instancia():
    """Id e zona da instância EC2 (IMDSv2). Fora da AWS usa o hostname."""
    try:
        req = urllib.request.Request(
            "http://169.254.169.254/latest/api/token", method="PUT",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        token = urllib.request.urlopen(req, timeout=1).read().decode()

        def ler(caminho):
            r = urllib.request.Request(
                f"http://169.254.169.254/latest/meta-data/{caminho}",
                headers={"X-aws-ec2-metadata-token": token})
            return urllib.request.urlopen(r, timeout=1).read().decode()
        return ler("instance-id"), ler("placement/availability-zone")
    except Exception:
        return os.environ.get("INSTANCIA_LOCAL", socket.gethostname()), "local"


INSTANCIA, ZONA = metadados_instancia()


def carregar_token_interno():
    """Segredo gerado pelo script de implantação e guardado no SSM."""
    if os.environ.get("TOKEN_INTERNO"):          # só para testes locais
        return os.environ["TOKEN_INTERNO"]
    ssm = boto3.client("ssm", config=CONFIG_AWS)
    return ssm.get_parameter(Name=os.environ["TOKEN_INTERNO_PARAM"],
                             WithDecryption=True)["Parameter"]["Value"]


TOKEN_INTERNO = carregar_token_interno()
logging.basicConfig(
    level=logging.INFO,
    format=f"%(asctime)s [{INSTANCIA} {ZONA} %(processName)s] %(message)s")
log = logging.getLogger("trabalhador")


def chamar_entrada(metodo, caminho, corpo):
    """Chamada REST com prazo, tentativas e espera crescente.
    As rotas internas da entrada são idempotentes (PUT), então repetir é seguro."""
    url = f"{ENTRADA_URL}{caminho}"
    for tentativa in range(TENTATIVAS_REST):
        try:
            r = requests.request(metodo, url, json=corpo, timeout=PRAZO_REST,
                                 headers={"X-Token-Interno": TOKEN_INTERNO})
            if r.status_code < 500:
                r.raise_for_status()
                return r.json()
            log.warning("entrada respondeu %s (tentativa %d)",
                        r.status_code, tentativa + 1)
        except requests.RequestException as e:
            if isinstance(e, requests.HTTPError):
                raise                      # erro 4xx: repetir não adianta
            log.warning("falha ao chamar %s (tentativa %d): %s",
                        caminho, tentativa + 1, e)
        if tentativa < TENTATIVAS_REST - 1:
            time.sleep(0.5 * 2 ** tentativa)
    raise RuntimeError(f"entrada indisponível após {TENTATIVAS_REST} tentativas")


class Trabalhador:
    def __init__(self):
        self.sqs = boto3.client("sqs", config=CONFIG_SQS)
        self.s3 = boto3.client("s3", config=CONFIG_AWS)
        self.tabela = boto3.resource("dynamodb", config=CONFIG_AWS).Table(TABELA_LOTES)
        corpo = self.s3.get_object(Bucket=BUCKET, Key=CHAVE_COTACOES)["Body"].read()
        self.datas, self.precos = montecarlo.ler_cotacoes(corpo.decode())
        self.cache_retornos = {}

    # ---------- dados do serviço ----------

    def retornos(self, tickers):
        chave = tuple(tickers)
        if chave not in self.cache_retornos:
            self.cache_retornos[chave] = montecarlo.retornos_diarios(
                self.datas, self.precos, tickers)
        return self.cache_retornos[chave]

    def lote_concluido(self, sim_id, lote):
        r = self.tabela.get_item(Key={"simulacao_id": sim_id, "lote": lote},
                                 ConsistentRead=True)
        return "Item" in r

    def registrar_lote(self, sim_id, lote, duracao):
        """Escrita condicional: só a primeira gravação de um lote vale."""
        try:
            self.tabela.put_item(
                Item={"simulacao_id": sim_id, "lote": lote,
                      "instancia": INSTANCIA, "zona": ZONA,
                      "duracao_s": str(round(duracao, 3)),
                      "concluido_em": int(time.time()),
                      "expira_em": int(time.time()) + 7 * 86400},
                ConditionExpression="attribute_not_exists(simulacao_id)")
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def contar_lotes(self, sim_id):
        """Leitura fortemente consistente: vê todas as escritas já confirmadas."""
        total, inicio = 0, None
        while True:
            args = {"KeyConditionExpression": "simulacao_id = :s",
                    "ExpressionAttributeValues": {":s": sim_id},
                    "Select": "COUNT", "ConsistentRead": True}
            if inicio:
                args["ExclusiveStartKey"] = inicio
            r = self.tabela.query(**args)
            total += r["Count"]
            inicio = r.get("LastEvaluatedKey")
            if not inicio:
                return total

    @staticmethod
    def chave_lote(sim_id, lote):
        return f"lotes/{sim_id}/{lote:05d}.npy"

    # ---------- tratamento das mensagens ----------

    def tratar_lote(self, m):
        sim_id, lote, total = m["simulacao_id"], m["lote"], m["total_lotes"]
        if self.lote_concluido(sim_id, lote):
            log.info("simulação %s lote %d/%d já concluído: mensagem repetida, ignorada",
                     sim_id[:8], lote + 1, total)
            ganhou = False
        else:
            log.info("simulação %s: processando lote %d/%d (%d cenários)",
                     sim_id[:8], lote + 1, total, m["cenarios"])
            inicio = time.time()
            tickers = list(m["carteira"].keys())
            retorno, drawdown = montecarlo.simular_lote(
                self.retornos(tickers), list(m["carteira"].values()),
                m["cenarios"], seed=[m["seed"], lote], metodo=m["metodo"])
            buf = io.BytesIO()
            np.save(buf, np.stack([retorno, drawdown]))
            # Chave fixa por lote: regravar o mesmo lote sobrescreve o mesmo arquivo
            self.s3.put_object(Bucket=BUCKET, Key=self.chave_lote(sim_id, lote),
                               Body=buf.getvalue())
            duracao = time.time() - inicio
            ganhou = self.registrar_lote(sim_id, lote, duracao)
            log.info("simulação %s: lote %d/%d concluído em %.1f s%s",
                     sim_id[:8], lote + 1, total, duracao,
                     "" if ganhou else " (outra instância já havia registrado)")

        concluidos = self.contar_lotes(sim_id)
        progresso = {"lotes_concluidos": concluidos}
        if ganhou:
            progresso["lote"] = {"numero": lote, "instancia": INSTANCIA, "zona": ZONA}
        try:
            chamar_entrada("PUT", f"/internos/simulacoes/{sim_id}/progresso", progresso)
        except Exception as e:      # progresso é informativo; não bloqueia o lote
            log.warning("não foi possível informar progresso: %s", e)

        if concluidos >= total:
            # Pode ser enviado mais de uma vez (duas instâncias terminando juntas);
            # a agregação é determinística e idempotente, então não há dano.
            log.info("simulação %s: todos os %d lotes prontos, pedindo agregação",
                     sim_id[:8], total)
            self.sqs.send_message(QueueUrl=FILA_URL, MessageBody=json.dumps({
                "tipo": "agregar", "simulacao_id": sim_id, "total_lotes": total,
                "valor": m["valor"]}))

    def tratar_agregacao(self, m):
        sim_id, total = m["simulacao_id"], m["total_lotes"]
        log.info("simulação %s: agregando %d lotes", sim_id[:8], total)
        retornos, drawdowns = [], []
        for lote in range(total):     # cada lote lido exatamente uma vez
            corpo = self.s3.get_object(Bucket=BUCKET,
                                       Key=self.chave_lote(sim_id, lote))["Body"].read()
            dados = np.load(io.BytesIO(corpo))
            retornos.append(dados[0])
            drawdowns.append(dados[1])
        resultado = montecarlo.agregar(np.concatenate(retornos),
                                       np.concatenate(drawdowns), m["valor"])
        resultado["agregado_por"] = {"instancia": INSTANCIA, "zona": ZONA}
        self.s3.put_object(Bucket=BUCKET, Key=f"resultados/{sim_id}.json",
                           Body=json.dumps(resultado).encode(),
                           ContentType="application/json")
        # Se a entrada não responder, a exceção impede o delete e a
        # mensagem volta para a fila: o resultado não se perde.
        chamar_entrada("PUT", f"/internos/simulacoes/{sim_id}/resultado", resultado)
        log.info("simulação %s concluída: VaR 95%% = %.2f%% (R$ %.2f)",
                 sim_id[:8], resultado["var_95_pct"] * 100, resultado["var_95_reais"])

    def laco(self):
        while True:
            try:
                r = self.sqs.receive_message(QueueUrl=FILA_URL,
                                             MaxNumberOfMessages=1,
                                             WaitTimeSeconds=ESPERA_FILA)
            except Exception as e:
                log.error("erro ao ler a fila: %s", e)
                time.sleep(2)
                continue
            for msg in r.get("Messages", []):
                try:
                    corpo = json.loads(msg["Body"])
                    if corpo["tipo"] == "lote":
                        self.tratar_lote(corpo)
                    elif corpo["tipo"] == "agregar":
                        self.tratar_agregacao(corpo)
                    # Regra 1: apagar só depois de gravar o resultado
                    self.sqs.delete_message(QueueUrl=FILA_URL,
                                            ReceiptHandle=msg["ReceiptHandle"])
                except Exception:
                    log.exception("falha ao tratar mensagem; ela voltará à fila")


def processo_trabalho():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    Trabalhador().laco()


def main():
    log.info("iniciando %d processos de trabalho", PROCESSOS)
    procs = {}
    while True:   # mantém PROCESSOS processos vivos
        for i in range(PROCESSOS):
            if i not in procs or not procs[i].is_alive():
                p = multiprocessing.Process(target=processo_trabalho,
                                            name=f"proc-{i}", daemon=True)
                p.start()
                procs[i] = p
        time.sleep(5)


if __name__ == "__main__":
    main()
