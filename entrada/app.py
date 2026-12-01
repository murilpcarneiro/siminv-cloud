"""Serviço de entrada: API REST atrás do Application Load Balancer.

Responsabilidades (ninguém mais faz):
  - receber a carteira do usuário, validar e criar a simulação;
  - dividir o pedido em lotes e gravá-los na fila SQS;
  - informar situação, resultado e ranking das simulações.
Dono dos dados: tabela `simulacoes` no RDS PostgreSQL.

Rotas públicas
  POST /simulacoes            (cabeçalho Idempotency-Key obrigatório)
  GET  /simulacoes/<id>       lê do PRIMÁRIO (precisa da versão mais recente)
  GET  /ranking               lê da RÉPLICA (pode vir alguns segundos atrasado)
  GET  /ativos, /saude, /
Rotas internas (chamadas pelo serviço de trabalho, idempotentes)
  PUT  /internos/simulacoes/<id>/progresso
  PUT  /internos/simulacoes/<id>/resultado
"""
import csv
import hmac
import io
import json
import logging
import math
import os
import socket
import urllib.request
import uuid

import boto3
from botocore.config import Config
from flask import Flask, jsonify, request, send_from_directory

from banco import Banco

REGIAO = os.environ.get("REGIAO", "us-east-1")
FILA_URL = os.environ["FILA_URL"]
BUCKET = os.environ["BUCKET"]
CHAVE_COTACOES = os.environ.get("CHAVE_COTACOES", "dados/cotacoes.csv")
CENARIOS_POR_LOTE = int(os.environ.get("CENARIOS_POR_LOTE", "20000"))
MAX_CENARIOS = 5_000_000

# Prazo e novas tentativas das chamadas à AWS (SQS, S3): 2 s para conectar,
# 5 s para responder, até 4 tentativas com espera exponencial e aleatória.
CONFIG_AWS = Config(region_name=REGIAO, connect_timeout=2, read_timeout=5,
                    retries={"max_attempts": 4, "mode": "standard"})


def metadados_instancia():
    try:
        req = urllib.request.Request(
            "http://169.254.169.254/latest/api/token", method="PUT",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        token = urllib.request.urlopen(req, timeout=1).read().decode()

        def ler(c):
            r = urllib.request.Request(
                f"http://169.254.169.254/latest/meta-data/{c}",
                headers={"X-aws-ec2-metadata-token": token})
            return urllib.request.urlopen(r, timeout=1).read().decode()
        return ler("instance-id"), ler("placement/availability-zone")
    except Exception:
        return os.environ.get("INSTANCIA_LOCAL", socket.gethostname()), "local"


INSTANCIA, ZONA = metadados_instancia()
logging.basicConfig(level=logging.INFO,
                    format=f"%(asctime)s [entrada {INSTANCIA} {ZONA}] %(message)s")
log = logging.getLogger("entrada")

app = Flask(__name__, static_folder="static")
sqs = boto3.client("sqs", config=CONFIG_AWS)
s3 = boto3.client("s3", config=CONFIG_AWS)
banco = Banco()
banco.criar_esquema()


def carregar_ativos():
    corpo = s3.get_object(Bucket=BUCKET, Key=CHAVE_COTACOES)["Body"].read().decode()
    return sorted({l["ticker"] for l in csv.DictReader(io.StringIO(corpo))})


ATIVOS = carregar_ativos()


def carregar_token_interno():
    """Segredo compartilhado com o serviço de trabalho, gerado pelo script de
    implantação e guardado no SSM Parameter Store (nunca no repositório)."""
    if os.environ.get("TOKEN_INTERNO"):          # só para testes locais
        return os.environ["TOKEN_INTERNO"]
    ssm = boto3.client("ssm", config=CONFIG_AWS)
    return ssm.get_parameter(Name=os.environ["TOKEN_INTERNO_PARAM"],
                             WithDecryption=True)["Parameter"]["Value"]


TOKEN_INTERNO = carregar_token_interno()


@app.before_request
def proteger_rotas_internas():
    # As rotas /internos passam pelo mesmo balanceador público; só quem
    # conhece o token (o serviço de trabalho) pode chamá-las.
    if request.path.startswith("/internos/"):
        recebido = request.headers.get("X-Token-Interno", "")
        if not hmac.compare_digest(recebido, TOKEN_INTERNO):
            return erro("acesso negado", 403)


@app.after_request
def identificar_instancia(resp):
    # mostra na demonstração qual instância da entrada respondeu
    resp.headers["X-Instancia"] = f"{INSTANCIA} ({ZONA})"
    return resp


def erro(msg, codigo=400):
    return jsonify({"erro": msg}), codigo


# ------------------------------------------------------------------ público

@app.get("/")
def pagina():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/saude")
def saude():
    return jsonify({"status": "ok", "instancia": INSTANCIA, "zona": ZONA})


@app.get("/ativos")
def ativos():
    return jsonify(ATIVOS)


def validar(corpo):
    carteira = corpo.get("carteira")
    if not isinstance(carteira, dict) or not carteira:
        raise ValueError("carteira deve ser um objeto {ticker: peso}")
    desconhecidos = [t for t in carteira if t not in ATIVOS]
    if desconhecidos:
        raise ValueError(f"ativos sem cotação: {desconhecidos}")
    pesos = {t: float(p) for t, p in carteira.items()}
    if any(p <= 0 for p in pesos.values()):
        raise ValueError("pesos devem ser positivos")
    soma = sum(pesos.values())
    carteira = {t: p / soma for t, p in sorted(pesos.items())}   # normaliza para 1
    valor = float(corpo.get("valor", 100000))
    cenarios = int(corpo.get("cenarios", 1_000_000))
    metodo = corpo.get("metodo", "gbm")
    if valor <= 0:
        raise ValueError("valor deve ser positivo")
    if not 1 <= cenarios <= MAX_CENARIOS:
        raise ValueError(f"cenarios deve estar entre 1 e {MAX_CENARIOS}")
    if metodo not in ("gbm", "bootstrap"):
        raise ValueError("metodo deve ser 'gbm' ou 'bootstrap'")
    return carteira, valor, cenarios, metodo


def enfileirar(sim):
    """Grava um lote por mensagem na fila (em grupos de 10, limite do SQS)."""
    mensagens = []
    restantes = sim["cenarios"]
    for lote in range(sim["lotes"]):
        n = min(sim["cenarios_por_lote"], restantes)
        restantes -= n
        mensagens.append({
            "Id": str(lote),
            "MessageBody": json.dumps({
                "tipo": "lote", "simulacao_id": str(sim["id"]), "lote": lote,
                "total_lotes": sim["lotes"], "cenarios": n,
                "carteira": sim["carteira"], "metodo": sim["metodo"],
                "seed": sim["seed"], "valor": float(sim["valor"])})})
    for i in range(0, len(mensagens), 10):
        grupo = mensagens[i:i + 10]
        for _ in range(4):
            r = sqs.send_message_batch(QueueUrl=FILA_URL, Entries=grupo)
            falhas = {f["Id"] for f in r.get("Failed", [])}
            if not falhas:
                break
            grupo = [m for m in grupo if m["Id"] in falhas]
        else:
            raise RuntimeError("não foi possível enfileirar todos os lotes")
    banco.executar("UPDATE simulacoes SET enfileirada = TRUE WHERE id = %s",
                   (str(sim["id"]),))


def formatar(sim):
    por_instancia = {}
    for info in (sim.get("lotes_por_instancia") or {}).values():
        chave = f'{info["instancia"]} ({info["zona"]})'
        por_instancia[chave] = por_instancia.get(chave, 0) + 1
    duracao = None
    if sim.get("concluido_em"):
        duracao = round((sim["concluido_em"] - sim["criado_em"]).total_seconds(), 1)
    return {
        "id": str(sim["id"]),
        "status": sim["status"],
        "carteira": sim["carteira"],
        "valor": float(sim["valor"]),
        "cenarios": sim["cenarios"],
        "metodo": sim["metodo"],
        "lotes": sim["lotes"],
        "lotes_concluidos": sim["lotes_concluidos"],
        "lotes_por_instancia": por_instancia,
        "criado_em": sim["criado_em"].isoformat(),
        "concluido_em": sim["concluido_em"].isoformat() if sim.get("concluido_em") else None,
        "duracao_s": duracao,
        "resultado": sim.get("resultado"),
    }


@app.post("/simulacoes")
def criar_simulacao():
    chave = request.headers.get("Idempotency-Key", "").strip()
    if not chave or len(chave) > 100:
        return erro("cabeçalho Idempotency-Key é obrigatório")
    try:
        carteira, valor, cenarios, metodo = validar(request.get_json(force=True) or {})
    except (ValueError, TypeError) as e:
        return erro(str(e))

    lotes = math.ceil(cenarios / CENARIOS_POR_LOTE)
    novo_id = uuid.uuid4()
    # UNIQUE(chave_idempotencia): duas chamadas simultâneas com a mesma
    # chave não criam duas simulações; a segunda não insere nada.
    sim = banco.executar("""
        INSERT INTO simulacoes (id, chave_idempotencia, carteira, valor, cenarios,
                                lotes, cenarios_por_lote, metodo, seed, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'NA_FILA')
        ON CONFLICT (chave_idempotencia) DO NOTHING
        RETURNING *""",
        (str(novo_id), chave, json.dumps(carteira), valor, cenarios, lotes,
         CENARIOS_POR_LOTE, metodo, novo_id.int % (2 ** 62)), um=True)

    if sim is None:
        sim = banco.executar("SELECT * FROM simulacoes WHERE chave_idempotencia = %s",
                             (chave,), um=True)
        if sim["carteira"] != carteira or sim["cenarios"] != cenarios:
            return erro("Idempotency-Key já usada com outro pedido", 422)
        log.info("pedido repetido (chave %s): devolvendo simulação %s", chave, sim["id"])
        if not sim["enfileirada"]:
            # a primeira tentativa caiu entre o INSERT e a fila: completa agora
            # (lote repetido na fila não gera efeito duplicado no trabalhador)
            enfileirar(sim)
        resp = jsonify(formatar(sim))
        resp.headers["Idempotent-Replay"] = "true"
        return resp, 200

    log.info("simulação %s criada: %d cenários em %d lotes", sim["id"], cenarios, lotes)
    enfileirar(sim)
    resp = jsonify(formatar(sim))
    resp.headers["Location"] = f"/simulacoes/{sim['id']}"
    return resp, 201


@app.get("/simulacoes/<uuid:sim_id>")
def consultar(sim_id):
    # Leitura no PRIMÁRIO: logo após o envio a réplica ainda pode não ter a linha
    sim = banco.executar("SELECT * FROM simulacoes WHERE id = %s", (str(sim_id),), um=True)
    if not sim:
        return erro("simulação não encontrada", 404)
    return jsonify(formatar(sim))


@app.get("/ranking")
def ranking():
    # Leitura na RÉPLICA: o ranking aceita alguns segundos de atraso
    sql = """
        SELECT id, carteira, valor, concluido_em,
               (resultado->>'var_95_pct')::float AS var_95_pct,
               (resultado->>'retorno_medio_pct')::float AS retorno_medio_pct
          FROM simulacoes
         WHERE status = 'CONCLUIDA'
         ORDER BY (resultado->>'var_95_pct')::float ASC
         LIMIT 10"""
    fonte, atraso = "primario", None
    if banco.usando_replica():
        try:
            linhas = banco.executar(sql, replica=True, todos=True)
            # atraso = 0 se a réplica já aplicou tudo o que recebeu do primário
            r = banco.executar("""
                SELECT CASE WHEN pg_last_wal_receive_lsn() = pg_last_wal_replay_lsn() THEN 0
                            ELSE EXTRACT(EPOCH FROM now() - pg_last_xact_replay_timestamp())
                       END AS atraso""", replica=True, um=True)
            atraso = float(r["atraso"]) if r and r["atraso"] is not None else None
            fonte = "replica"
        except Exception as e:
            # réplica fora do ar: o primário tem dados mais novos, então serve
            log.warning("réplica indisponível, ranking lido do primário: %s", e)
            linhas, fonte = banco.executar(sql, todos=True), "primario (réplica indisponível)"
    else:
        linhas = banco.executar(sql, todos=True)
    return jsonify({
        "fonte": fonte,
        "atraso_replica_s": atraso,
        "carteiras": [{"id": str(l["id"]), "carteira": l["carteira"],
                       "valor": float(l["valor"]), "var_95_pct": l["var_95_pct"],
                       "retorno_medio_pct": l["retorno_medio_pct"],
                       "concluido_em": l["concluido_em"].isoformat()} for l in linhas],
    })


# ------------------------------------------------------------------ interno

@app.put("/internos/simulacoes/<uuid:sim_id>/progresso")
def progresso(sim_id):
    corpo = request.get_json(force=True)
    novo_lote = {}
    if corpo.get("lote"):
        l = corpo["lote"]
        novo_lote = {str(l["numero"]): {"instancia": l["instancia"], "zona": l["zona"]}}
    # GREATEST e merge de JSON por número do lote: repetir a chamada não muda nada
    n = banco.executar("""
        UPDATE simulacoes
           SET lotes_concluidos = GREATEST(lotes_concluidos, %s),
               lotes_por_instancia = lotes_por_instancia || %s::jsonb,
               status = CASE WHEN status = 'NA_FILA' THEN 'PROCESSANDO' ELSE status END,
               iniciado_em = COALESCE(iniciado_em, now())
         WHERE id = %s""",
        (int(corpo["lotes_concluidos"]), json.dumps(novo_lote), str(sim_id)))
    if n == 0:
        return erro("simulação não encontrada", 404)
    return jsonify({"ok": True})


@app.put("/internos/simulacoes/<uuid:sim_id>/resultado")
def resultado(sim_id):
    corpo = request.get_json(force=True)
    # Só a primeira entrega conclui a simulação; as repetidas não alteram nada
    n = banco.executar("""
        UPDATE simulacoes
           SET resultado = %s, status = 'CONCLUIDA', concluido_em = now(),
               lotes_concluidos = lotes
         WHERE id = %s AND status <> 'CONCLUIDA'""",
        (json.dumps(corpo), str(sim_id)))
    if n == 0:
        existe = banco.executar("SELECT 1 AS x FROM simulacoes WHERE id = %s",
                                (str(sim_id),), um=True)
        if not existe:
            return erro("simulação não encontrada", 404)
        log.info("resultado repetido da simulação %s ignorado", sim_id)
        return jsonify({"ok": True, "repetido": True})
    log.info("simulação %s concluída", sim_id)
    return jsonify({"ok": True, "repetido": False})
