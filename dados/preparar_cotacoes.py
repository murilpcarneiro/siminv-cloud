"""Baixa as cotações históricas públicas da B3 (arquivos COTAHIST) e gera
um CSV com o preço de fechamento diário das ações usadas na simulação.

Uso:
    python preparar_cotacoes.py               # anos 2023 a 2025
    python preparar_cotacoes.py 2022 2023 2024

Fonte: https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/
       market-data/historico/mercado-a-vista/cotacoes-historicas/
Layout do arquivo: registro tipo 01, colunas de largura fixa (245 caracteres).
"""
import csv
import io
import os
import sys
import urllib.request
import zipfile

URL = "https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_A{ano}.ZIP"

# Ações mais negociadas do Ibovespa (lote padrão, mercado à vista)
TICKERS = [
    "PETR4", "VALE3", "ITUB4", "BBDC4", "BBAS3", "ABEV3", "WEGE3", "B3SA3",
    "RENT3", "SUZB3", "ITSA4", "PRIO3", "RADL3", "GGBR4", "MGLU3",
    "LREN3", "EQTL3", "RAIL3",
]

PASTA = os.path.dirname(os.path.abspath(__file__))
SAIDA = os.path.join(PASTA, "cotacoes.csv")


def baixar(ano):
    caminho = os.path.join(PASTA, f"COTAHIST_A{ano}.ZIP")
    if not os.path.exists(caminho):
        print(f"baixando {URL.format(ano=ano)} ...")
        urllib.request.urlretrieve(URL.format(ano=ano), caminho)
    return caminho


def ler(caminho_zip):
    """Devolve (data ISO, ticker, fechamento) das ações escolhidas."""
    with zipfile.ZipFile(caminho_zip) as z:
        nome = z.namelist()[0]
        with z.open(nome) as f:
            for linha in io.TextIOWrapper(f, encoding="latin-1"):
                if linha[0:2] != "01":           # 01 = cotação
                    continue
                if linha[24:27] != "010":        # 010 = mercado à vista
                    continue
                if linha[10:12] != "02":         # 02 = lote padrão
                    continue
                ticker = linha[12:24].strip()
                if ticker not in TICKERS:
                    continue
                data = linha[2:10]
                fechamento = int(linha[108:121]) / 100.0   # PREULT, 2 casas
                yield f"{data[0:4]}-{data[4:6]}-{data[6:8]}", ticker, fechamento


def main():
    anos = [int(a) for a in sys.argv[1:]] or [2023, 2024, 2025]
    linhas = []
    for ano in anos:
        linhas.extend(ler(baixar(ano)))
    linhas.sort()
    with open(SAIDA, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["data", "ticker", "fechamento"])
        w.writerows(linhas)
    datas = {l[0] for l in linhas}
    print(f"{len(linhas)} cotações, {len(datas)} pregões, gravado em {SAIDA}")


if __name__ == "__main__":
    main()
