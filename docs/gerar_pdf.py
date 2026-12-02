"""Gera o PDF de um documento Markdown da pasta docs/ (padrão: arquitetura.md).

Requisitos: Python com o pacote `markdown` (pip install markdown) e o Google
Chrome ou o Microsoft Edge instalados. O diagrama Mermaid é desenhado pelo
próprio navegador (mermaid.js), então é preciso internet ao gerar.

Uso:  python docs/gerar_pdf.py                          # docs/arquitetura.pdf
      python docs/gerar_pdf.py roteiro-apresentacao.md  # docs/roteiro-apresentacao.pdf
      python docs/gerar_pdf.py guia-arguicao.md         # docs/guia-arguicao.pdf
"""
import os
import re
import shutil
import subprocess
import sys

import markdown

PASTA = os.path.dirname(os.path.abspath(__file__))
NOME = os.path.splitext(os.path.basename(sys.argv[1] if len(sys.argv) > 1 else "arquitetura.md"))[0]
ENTRADA = os.path.join(PASTA, NOME + ".md")
HTML = os.path.join(PASTA, NOME + ".html")
SAIDA = os.path.join(PASTA, NOME + ".pdf")
# no PDF, links relativos do repositório viram links para o GitHub
GITHUB = "https://github.com/murilpcarneiro/siminv-cloud/blob/main/"

NAVEGADORES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "google-chrome", "chromium", "chromium-browser", "microsoft-edge",
]

CSS = """
@page { size: A4; margin: 15mm 14mm 15mm 14mm; }
body { font-family: "Segoe UI", Calibri, Arial, sans-serif; font-size: 9.6pt;
       line-height: 1.38; color: #1d2330; }
h1 { font-size: 17pt; margin: 0 0 4pt; color: #1f2a55; }
h2 { font-size: 12.5pt; color: #1f2a55; border-bottom: 1.5px solid #1f2a55;
     padding-bottom: 2pt; margin: 14pt 0 6pt; break-after: avoid; }
p { margin: 4pt 0; }
table { border-collapse: collapse; width: 100%; margin: 5pt 0 8pt;
        font-size: 8.4pt; break-inside: auto; }
tr { break-inside: avoid; }
th { background: #1f2a55; color: #fff; text-align: left; padding: 3pt 5pt; }
td { border-bottom: 1px solid #d6dae5; padding: 3pt 5pt; vertical-align: top; }
tr:nth-child(even) td { background: #f5f6fa; }
code { font-family: Consolas, monospace; font-size: 8.4pt; background: #eef0f5;
       padding: 0 2pt; border-radius: 2px; }
blockquote { margin: 6pt 0; padding: 4pt 8pt; background: #fff6e0;
             border-left: 3px solid #d08a00; }
hr { border: 0; border-top: 1px solid #ccc; margin: 8pt 0; }
ul { margin: 3pt 0; padding-left: 16pt; }
li { margin: 1.5pt 0; }
.mermaid { text-align: center; margin: 4pt 0; padding: 0; background: none; break-inside: avoid; }
.mermaid svg { max-width: 92%; max-height: 100mm; }
img { width: 100%; height: auto; display: block; margin: 4pt auto 8pt;
      border: 1px solid #c9cedb; break-inside: avoid; }
"""


def converter():
    texto = open(ENTRADA, encoding="utf-8").read()
    # bloco ```mermaid vira <pre class="mermaid"> para o mermaid.js desenhar
    diagramas = []

    def guardar(m):
        diagramas.append(m.group(1))
        return f"\n\nMERMAID_{len(diagramas) - 1}\n\n"
    texto = re.sub(r"```mermaid\n(.*?)```", guardar, texto, flags=re.S)
    # a nota de exportar o diagrama só faz sentido no Markdown
    texto = re.sub(r"\*\(Exportar o diagrama.*?\)\*\n", "", texto)
    corpo = markdown.markdown(texto, extensions=["tables", "fenced_code", "sane_lists"])
    for i, d in enumerate(diagramas):
        corpo = corpo.replace(f"<p>MERMAID_{i}</p>", f'<pre class="mermaid">{d}</pre>')
    corpo = re.sub(r'href="\.\./', f'href="{GITHUB}', corpo)
    corpo = re.sub(r'href="([\w-]+\.md)"', lambda m: f'href="{GITHUB}docs/{m.group(1)}"', corpo)
    titulo = re.search(r"<h1>(.*?)</h1>", corpo)
    html = f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<title>{titulo.group(1) if titulo else NOME}</title><style>{CSS}</style></head><body>{corpo}
<script type="module">
import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs";
mermaid.initialize({{ startOnLoad: false, theme: "neutral",
  flowchart: {{ htmlLabels: true, curve: "basis" }} }});
await mermaid.run({{ querySelector: ".mermaid" }});
document.title = "pronto";
</script></body></html>"""
    open(HTML, "w", encoding="utf-8").write(html)


def imprimir():
    nav = next((n for n in NAVEGADORES if os.path.exists(n) or shutil.which(n)), None)
    if not nav:
        sys.exit("Chrome/Edge não encontrado")
    subprocess.run([nav, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                    "--virtual-time-budget=15000", f"--print-to-pdf={SAIDA}",
                    "file:///" + HTML.replace(os.sep, "/")],
                   check=True, capture_output=True, timeout=120)
    print("PDF gerado em", SAIDA)


if __name__ == "__main__":
    converter()
    imprimir()
