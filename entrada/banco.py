"""Acesso ao PostgreSQL (Amazon RDS) do serviço de entrada.

Dois destinos:
  - primário: todas as escritas e as leituras que precisam da versão mais
    recente (situação e resultado de uma simulação);
  - réplica de leitura (outra zona): leituras que aceitam atraso de alguns
    segundos (ranking das carteiras).
"""
import contextlib
import logging
import os
import time

import boto3
import psycopg2
import psycopg2.extras
import psycopg2.pool

log = logging.getLogger("entrada.banco")

PRAZO_CONEXAO = 3          # s para abrir conexão
PRAZO_CONSULTA_MS = 5000   # statement_timeout
TENTATIVAS = 3             # esperas de 0,5 e 1 s entre elas

ESQUEMA = """
CREATE TABLE IF NOT EXISTS simulacoes (
    id                   UUID PRIMARY KEY,
    chave_idempotencia   TEXT NOT NULL UNIQUE,
    carteira             JSONB NOT NULL,
    valor                NUMERIC(16,2) NOT NULL,
    cenarios             INTEGER NOT NULL,
    lotes                INTEGER NOT NULL,
    cenarios_por_lote    INTEGER NOT NULL,
    metodo               TEXT NOT NULL,
    seed                 BIGINT NOT NULL,
    status               TEXT NOT NULL,
    enfileirada          BOOLEAN NOT NULL DEFAULT FALSE,
    lotes_concluidos     INTEGER NOT NULL DEFAULT 0,
    lotes_por_instancia  JSONB NOT NULL DEFAULT '{}'::jsonb,
    resultado            JSONB,
    criado_em            TIMESTAMPTZ NOT NULL DEFAULT now(),
    iniciado_em          TIMESTAMPTZ,
    concluido_em         TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS simulacoes_concluidas
    ON simulacoes (status, ((resultado->>'var_95_pct')::float));
"""


def _senha():
    if os.environ.get("DB_SENHA"):          # só para testes locais
        return os.environ["DB_SENHA"]
    ssm = boto3.client("ssm", region_name=os.environ.get("REGIAO", "us-east-1"))
    return ssm.get_parameter(Name=os.environ["DB_SENHA_PARAM"],
                             WithDecryption=True)["Parameter"]["Value"]


class Banco:
    def __init__(self):
        senha = _senha()
        comum = dict(dbname=os.environ.get("DB_NOME", "siminv"),
                     user=os.environ.get("DB_USUARIO", "siminv"),
                     password=senha, port=int(os.environ.get("DB_PORTA", "5432")),
                     connect_timeout=PRAZO_CONEXAO,
                     options=f"-c statement_timeout={PRAZO_CONSULTA_MS}")
        self.primario = psycopg2.pool.ThreadedConnectionPool(
            1, 8, host=os.environ["DB_HOST"], **comum)
        host_replica = os.environ.get("DB_REPLICA_HOST")
        # minconn=0: a entrada sobe mesmo se a réplica estiver fora do ar
        self.replica = (psycopg2.pool.ThreadedConnectionPool(
            0, 8, host=host_replica, **comum) if host_replica else None)

    @contextlib.contextmanager
    def _conexao(self, pool):
        conn = pool.getconn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            # conexão quebrada não volta para o pool
            pool.putconn(conn, close=bool(conn.closed))

    def executar(self, sql, params=(), *, replica=False, um=False, todos=False):
        """Executa com novas tentativas em erro de conexão (ex.: failover)."""
        pool = self.replica if (replica and self.replica) else self.primario
        for tentativa in range(TENTATIVAS):
            try:
                with self._conexao(pool) as conn:
                    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                        cur.execute(sql, params)
                        if um:
                            return cur.fetchone()
                        if todos:
                            return cur.fetchall()
                        return cur.rowcount
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
                log.warning("banco indisponível (tentativa %d): %s", tentativa + 1, e)
                if tentativa == TENTATIVAS - 1:
                    raise
                time.sleep(0.5 * 2 ** tentativa)

    def usando_replica(self):
        return self.replica is not None

    def criar_esquema(self):
        # trava consultiva: as duas instâncias da entrada sobem juntas
        with self._conexao(self.primario) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(424242)")
                cur.execute(ESQUEMA)
