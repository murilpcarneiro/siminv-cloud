"""Núcleo do processamento: simulação de Monte Carlo de uma carteira de ações.

Cada cenário é um caminho de 252 pregões (1 ano). A cada dia sorteamos o
retorno de todas as ações ao mesmo tempo, preservando a correlação entre elas:

  - metodo "gbm":       retorno diário ~ Normal multivariada (média e
                         covariância estimadas no histórico da B3), sorteada
                         com a decomposição de Cholesky da covariância;
  - metodo "bootstrap": sorteia um dia real do histórico (todas as ações
                         daquele dia juntas), sem supor normalidade.

Resultado de um lote: para cada cenário, o retorno da carteira em 1 ano e o
maior rebaixamento (drawdown) ao longo do caminho.
"""
import csv
import io
from collections import defaultdict

import numpy as np

DIAS_UTEIS_ANO = 252
# Os arquivos COTAHIST não são ajustados por desdobramento/grupamento.
# Um salto diário acima de 25% (em log) é tratado como evento societário.
LIMITE_EVENTO_SOCIETARIO = 0.25


def ler_cotacoes(conteudo_csv):
    """CSV (data,ticker,fechamento) -> (datas ordenadas, {ticker: {data: preço}})."""
    precos = defaultdict(dict)
    for linha in csv.DictReader(io.StringIO(conteudo_csv)):
        precos[linha["ticker"]][linha["data"]] = float(linha["fechamento"])
    datas = sorted({d for p in precos.values() for d in p})
    return datas, precos


def retornos_diarios(datas, precos, tickers):
    """Matriz (dias, ações) de retornos logarítmicos diários, só com dias em
    que todas as ações da carteira negociaram e sem eventos societários."""
    comuns = [d for d in datas if all(d in precos[t] for t in tickers)]
    p = np.array([[precos[t][d] for t in tickers] for d in comuns])
    r = np.diff(np.log(p), axis=0)
    validos = np.all(np.abs(r) < LIMITE_EVENTO_SOCIETARIO, axis=1)
    return r[validos]


def simular_lote(retornos, pesos, cenarios, seed, metodo="gbm",
                 dias=DIAS_UTEIS_ANO):
    """Simula `cenarios` caminhos de `dias` pregões.

    Devolve dois vetores float32 de tamanho `cenarios`:
      retorno_final: valor final / valor inicial - 1
      drawdown:      maior queda em relação ao pico anterior, no caminho
    A mesma seed gera exatamente o mesmo lote (reprocessar não muda nada).
    """
    rng = np.random.default_rng(seed)
    pesos = np.asarray(pesos, dtype=np.float64)
    k = retornos.shape[1]

    if metodo == "gbm":
        media = retornos.mean(axis=0)
        chol = np.linalg.cholesky(np.cov(retornos, rowvar=False).reshape(k, k))
    elif metodo != "bootstrap":
        raise ValueError(f"metodo desconhecido: {metodo}")

    log_acumulado = np.zeros((cenarios, k))
    pico = np.ones(cenarios)
    drawdown = np.zeros(cenarios)

    for _ in range(dias):
        if metodo == "gbm":
            z = rng.standard_normal((cenarios, k))
            log_acumulado += media + z @ chol.T
        else:
            log_acumulado += retornos[rng.integers(0, len(retornos), cenarios)]
        valor = np.exp(log_acumulado) @ pesos      # carteira, valor inicial 1
        np.maximum(pico, valor, out=pico)
        np.maximum(drawdown, 1.0 - valor / pico, out=drawdown)

    return (valor - 1.0).astype(np.float32), drawdown.astype(np.float32)


def agregar(retorno_final, drawdown, valor_investido, bins=40):
    """Junta todos os cenários e calcula as medidas de risco pedidas."""
    perdas = -retorno_final.astype(np.float64)
    var95 = float(np.quantile(perdas, 0.95))
    var99 = float(np.quantile(perdas, 0.99))
    cvar95 = float(perdas[perdas >= var95].mean())
    contagem, bordas = np.histogram(retorno_final, bins=bins)
    v = float(valor_investido)
    return {
        "cenarios": int(retorno_final.size),
        # Perda máxima esperada em 1 ano (Value at Risk)
        "var_95_pct": var95,
        "var_95_reais": var95 * v,
        "var_99_pct": var99,
        "var_99_reais": var99 * v,
        # Perda média nos 5% piores cenários (Expected Shortfall)
        "cvar_95_pct": cvar95,
        "cvar_95_reais": cvar95 * v,
        "retorno_medio_pct": float(retorno_final.mean()),
        "retorno_mediano_pct": float(np.median(retorno_final)),
        "prob_perda": float((retorno_final < 0).mean()),
        "drawdown_medio_pct": float(drawdown.mean()),
        "drawdown_p95_pct": float(np.quantile(drawdown, 0.95)),
        "histograma": {
            "bordas": [round(float(b), 4) for b in bordas],
            "contagem": [int(c) for c in contagem],
        },
    }
