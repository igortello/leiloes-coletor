"""Confere as listas transcritas do navegador do usuário contra o meta.json (linhas mantidas e soma dos preços)."""
import json, os, re, sys
d = sys.argv[1]
meta = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
erros = []
for uf, m in meta.items():
    if m.get("erro"):
        erros.append(f"{uf}: {m['erro']}"); continue
    p = os.path.join(d, f"Lista_imoveis_{uf}.csv")
    if not os.path.exists(p):
        erros.append(f"{uf}: arquivo ausente"); continue
    linhas = [l for l in open(p, encoding="utf-8").read().splitlines() if re.match(r"\s*\d+\s*;", l)]
    soma = 0
    for l in linhas:
        v = l.split(";")[5].strip().replace(".", "").replace(",", ".")
        soma += round(float(v))
    if len(linhas) != m.get("mantidas") or ("soma_precos" in m and abs(soma - m["soma_precos"]) > len(linhas)):
        erros.append(f"{uf}: {len(linhas)} linhas / soma {soma}, esperado {m.get('mantidas')} / {m.get('soma_precos')}")
print(json.dumps({"ok": not erros, "erros": erros}, ensure_ascii=False))
sys.exit(1 if erros else 0)
