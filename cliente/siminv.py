#!/usr/bin/env python3
"""Cliente de linha de comando da simulação de investimentos.
Só usa a biblioteca padrão do Python (roda no AWS CloudShell sem instalar nada).

  python3 cliente/siminv.py enviar   [--carteira PETR4=40,VALE3=30,ITUB4=30] [--cenarios 1000000]
  python3 cliente/siminv.py repetir  ...   # mesmo pedido 2x com a mesma chave: sem duplicar
  python3 cliente/siminv.py status   <id>
  python3 cliente/siminv.py ranking
  python3 cliente/siminv.py falha    [--cenarios 3000000]   # teste de falha cronometrado

O endereço do serviço vem de --url ou da variável SIMINV_URL; se nenhum for
dado, é lido da saída "Endereco" da pilha CloudFormation.
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

PRAZO = 3            # segundos de espera por resposta
TENTATIVAS = 4       # esperas de 0,5; 1; 2 s entre elas


def agora():
    return dt.datetime.now().strftime("%H:%M:%S")


def endereco(args):
    if args.url:
        return args.url.rstrip("/")
    if os.environ.get("SIMINV_URL"):
        return os.environ["SIMINV_URL"].rstrip("/")
    return subprocess.check_output(
        ["aws", "cloudformation", "describe-stacks", "--stack-name", "siminv",
         "--region", "us-east-1", "--query",
         "Stacks[0].Outputs[?OutputKey=='Endereco'].OutputValue", "--output", "text"],
        text=True).strip()


def chamar(metodo, url, corpo=None, cabecalhos=None):
    """Requisição HTTP com prazo, tentativas e espera crescente.
    Devolve (status, cabeçalhos, json)."""
    dados = json.dumps(corpo).encode() if corpo is not None else None
    h = {"Content-Type": "application/json", **(cabecalhos or {})}
    for tentativa in range(TENTATIVAS):
        try:
            req = urllib.request.Request(url, data=dados, method=metodo, headers=h)
            with urllib.request.urlopen(req, timeout=PRAZO) as r:
                return r.status, dict(r.headers), json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code < 500:              # erro do pedido: repetir não adianta
                return e.code, dict(e.headers), json.loads(e.read() or b"{}")
            motivo = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            motivo = str(e)
        espera = 0.5 * 2 ** tentativa
        print(f"  [{agora()}] tentativa {tentativa + 1} falhou ({motivo})"
              + (f"; nova tentativa em {espera} s" if tentativa < TENTATIVAS - 1 else ""))
        if tentativa < TENTATIVAS - 1:
            time.sleep(espera)
    sys.exit("serviço indisponível")


def montar_pedido(args):
    carteira = {}
    for item in args.carteira.split(","):
        t, p = item.split("=")
        carteira[t.strip().upper()] = float(p)
    return {"carteira": carteira, "valor": args.valor,
            "cenarios": args.cenarios, "metodo": args.metodo}


def enviar(base, pedido, chave):
    st, h, corpo = chamar("POST", f"{base}/simulacoes", pedido, {"Idempotency-Key": chave})
    repetido = " (pedido repetido: nada novo criado)" if h.get("Idempotent-Replay") else ""
    print(f"[{agora()}] POST /simulacoes  Idempotency-Key={chave}")
    print(f"           HTTP {st}{repetido}  atendido por {h.get('X-Instancia')}")
    if st >= 400:
        sys.exit(f"erro: {corpo}")
    print(f"           simulação {corpo['id']}  ({corpo['lotes']} lotes na fila)")
    return corpo["id"]


def imprimir_resultado(s):
    r = s["resultado"]
    print(f"\nSimulação {s['id']} CONCLUÍDA em {s['duracao_s']} s")
    print(f"  cenários somados ........ {r['cenarios']:,}".replace(",", "."))
    print(f"  VaR 95% (1 ano) ......... R$ {r['var_95_reais']:,.2f} ({r['var_95_pct']:.2%})")
    print(f"  VaR 99% ................. R$ {r['var_99_reais']:,.2f} ({r['var_99_pct']:.2%})")
    print(f"  CVaR 95% ................ R$ {r['cvar_95_reais']:,.2f} ({r['cvar_95_pct']:.2%})")
    print(f"  retorno médio ........... {r['retorno_medio_pct']:.2%}")
    print(f"  probabilidade de perda .. {r['prob_perda']:.2%}")
    print(f"  agregado por ............ {r['agregado_por']['instancia']} ({r['agregado_por']['zona']})")
    print("  lotes por instância:")
    for inst, n in s["lotes_por_instancia"].items():
        print(f"    {inst}: {n}")
    print(f"  total de lotes registrados: {sum(s['lotes_por_instancia'].values())} de {s['lotes']}")


def acompanhar(base, sim_id, intervalo=2, ao_mudar=None):
    ultimo = None
    while True:
        _, _, s = chamar("GET", f"{base}/simulacoes/{sim_id}")
        linha = (f"[{agora()}] {s['status']:<11} lotes {s['lotes_concluidos']}/{s['lotes']}  "
                 + "  ".join(f"{i}: {n}" for i, n in s["lotes_por_instancia"].items()))
        if linha[11:] != ultimo:
            print(linha)
            ultimo = linha[11:]
        if ao_mudar:
            ao_mudar(s)
        if s["status"] == "CONCLUIDA":
            return s
        time.sleep(intervalo)


# ------------------------------------------------------------------ comandos

def cmd_enviar(args):
    base = endereco(args)
    sim_id = enviar(base, montar_pedido(args), args.chave or str(uuid.uuid4()))
    imprimir_resultado(acompanhar(base, sim_id))


def cmd_repetir(args):
    base = endereco(args)
    pedido, chave = montar_pedido(args), str(uuid.uuid4())
    print("1ª chamada:")
    id1 = enviar(base, pedido, chave)
    print("\n2ª chamada, mesma chave (simula resposta perdida e nova tentativa):")
    id2 = enviar(base, pedido, chave)
    print(f"\nMesma simulação? {'SIM' if id1 == id2 else 'NÃO'}  ({id1} / {id2})\n")
    s = acompanhar(base, id1)
    imprimir_resultado(s)


def cmd_status(args):
    _, _, s = chamar("GET", f"{endereco(args)}/simulacoes/{args.id}")
    print(json.dumps(s, indent=2, ensure_ascii=False))


def cmd_ranking(args):
    _, _, r = chamar("GET", f"{endereco(args)}/ranking")
    print(f"fonte: {r['fonte']}  atraso da réplica: {r['atraso_replica_s']} s")
    for i, c in enumerate(r["carteiras"], 1):
        cart = ", ".join(f"{t} {p:.0%}" for t, p in c["carteira"].items())
        print(f"{i:2}. VaR95 {c['var_95_pct']:.2%}  retorno {c['retorno_medio_pct']:.2%}  {cart}")


def cmd_falha(args):
    """Teste de falha: encerra, com o pedido em andamento, uma instância do
    serviço de trabalho que está processando lotes, e mede a recuperação."""
    base = endereco(args)
    envio = time.time()
    sim_id = enviar(base, montar_pedido(args), str(uuid.uuid4()))
    estado = {"falha": None, "vitima": None}

    def talvez_derrubar(s):
        if estado["falha"] or s["lotes_concluidos"] < args.apos_lotes:
            return
        if len(s["lotes_por_instancia"]) < 2:
            return       # espera as duas instâncias estarem trabalhando
        alvo = sorted(s["lotes_por_instancia"])[0]
        inst = alvo.split()[0]
        if not inst.startswith("i-"):
            print("  (instância local; não há o que encerrar)")
            estado["falha"] = time.time()
            return
        print(f"\n>>> [{agora()}] ENCERRANDO {alvo} com o pedido em andamento\n")
        subprocess.run(["aws", "ec2", "terminate-instances", "--region", "us-east-1",
                        "--instance-ids", inst], check=True, capture_output=True)
        estado["falha"], estado["vitima"] = time.time(), alvo

    s = acompanhar(base, sim_id, intervalo=1, ao_mudar=talvez_derrubar)
    fim = time.time()
    imprimir_resultado(s)
    f = lambda t: dt.datetime.fromtimestamp(t).strftime("%H:%M:%S")
    print("\nREGISTRO DO TESTE DE FALHA")
    print(f"  instância encerrada ...... {estado['vitima']}")
    print(f"  horário do envio ......... {f(envio)}")
    if estado["falha"]:
        print(f"  horário da falha ......... {f(estado['falha'])}")
    print(f"  horário da conclusão ..... {f(fim)}")
    if estado["falha"]:
        print(f"  tempo de recuperação ..... {fim - estado['falha']:.0f} s (falha -> conclusão)")
    print(f"  lotes registrados ........ {sum(s['lotes_por_instancia'].values())} de {s['lotes']}")
    print(f"  cenários no resultado .... {s['resultado']['cenarios']:,} de {s['cenarios']:,} pedidos"
          .replace(",", "."))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url")
    sub = p.add_subparsers(dest="cmd", required=True)
    for nome in ("enviar", "repetir", "falha"):
        s = sub.add_parser(nome)
        s.add_argument("--carteira", default="PETR4=30,VALE3=25,ITUB4=20,WEGE3=15,MGLU3=10")
        s.add_argument("--valor", type=float, default=100000)
        s.add_argument("--cenarios", type=int, default=3_000_000 if nome == "falha" else 1_000_000)
        s.add_argument("--metodo", default="gbm", choices=["gbm", "bootstrap"])
        if nome == "enviar":
            s.add_argument("--chave", help="Idempotency-Key (padrão: nova UUID)")
        if nome == "falha":
            s.add_argument("--apos-lotes", type=int, default=6,
                           help="encerra a instância depois de N lotes concluídos")
    sub.add_parser("status").add_argument("id")
    sub.add_parser("ranking")
    args = p.parse_args()
    {"enviar": cmd_enviar, "repetir": cmd_repetir, "status": cmd_status,
     "ranking": cmd_ranking, "falha": cmd_falha}[args.cmd](args)


if __name__ == "__main__":
    main()
