"""Diagnóstico de acesso ao site da Caixa (não grava nada no portal).

Testa variantes do Chromium contra o WAF (Azion) e o anti-robô (Radware) da Caixa:
página inicial, página de download, CSV via fetch e um anúncio. Grava diag/<nome>.json.
"""
import json, os, re, time

NOME = os.environ.get("NOME", "local")
LISTA = "https://venda-imoveis.caixa.gov.br/listaweb/Lista_imoveis_SP.csv"
PAGINA = "https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp"
HOME = "https://venda-imoveis.caixa.gov.br/"
DETALHE = "https://venda-imoveis.caixa.gov.br/sistema/detalhe-imovel.asp?hdnimovel=8787718474280"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{v} Safari/537.36"
R = {"nome": NOME, "inicio": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "variantes": []}


def resumo_html(h):
    h = h or ""
    t = re.search(r"(?is)<title>(.*?)</title>", h)
    txt = re.sub(r"\s+", " ", re.sub(r"(?is)<(script|style).*?</\1>|<[^>]+>", " ", h)).strip()
    return {"titulo": t.group(1).strip() if t else None, "bytes": len(h), "texto": txt[:250]}


def variante(p, nome, launch, ctx_kw=None, headers=None):
    V = {"variante": nome, "testes": []}
    try:
        b = p.chromium.launch(**launch)
        ver = b.version
        V["versao"] = ver
        kw = dict(locale="pt-BR", timezone_id="America/Sao_Paulo", viewport={"width": 1366, "height": 768})
        kw.update(ctx_kw or {})
        if kw.get("user_agent") == "auto":
            kw["user_agent"] = UA.format(v=ver)
        if headers:
            kw["extra_http_headers"] = {k: v.format(m=ver.split(".")[0]) for k, v in headers.items()}
        ctx = b.new_context(**kw)
        ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
        pg = ctx.new_page()
        enviados = {}
        pg.on("request", lambda rq: enviados.setdefault(rq.url, {k: v for k, v in rq.headers.items() if k.startswith("sec-ch") or k == "user-agent"}))
        for u in (HOME, PAGINA):
            try:
                resp = pg.goto(u, wait_until="domcontentloaded", timeout=45000)
                for _ in range(8):
                    if "RADWARE" not in pg.title().upper(): break
                    pg.wait_for_timeout(3000)
                pg.wait_for_timeout(2000)
                V["testes"].append({"url": u, "status": resp.status if resp else None, "server": resp.headers.get("server") if resp else None, **resumo_html(pg.content())})
            except Exception as e:
                V["testes"].append({"url": u, "erro": str(e)[:200]})
        V["headers_enviados"] = enviados.get(HOME)
        r = pg.evaluate("""async (u) => { try { const r = await fetch(u, {credentials:'include'}); const t = await r.text();
            return {status:r.status, tipo:r.headers.get('content-type'), bytes:t.length, inicio:t.slice(0,160)}; } catch(e) { return {erro: String(e)}; } }""", LISTA)
        V["testes"].append({"url": "fetch CSV", **r})
        try:
            resp = pg.goto(DETALHE, wait_until="domcontentloaded", timeout=45000)
            for _ in range(8):
                if "RADWARE" not in pg.title().upper(): break
                pg.wait_for_timeout(3000)
            pg.wait_for_timeout(3000)
            h = pg.content()
            V["testes"].append({"url": "detalhe", "status": resp.status if resp else None, "tem_financiamento": "financiamento" in h.lower(), **resumo_html(h)})
        except Exception as e:
            V["testes"].append({"url": "detalhe", "erro": str(e)[:200]})
        b.close()
    except Exception as e:
        V["erro"] = repr(e)[:300]
    R["variantes"].append(V)
    print(json.dumps(V, ensure_ascii=False)[:1500], flush=True)


def main():
    from playwright.sync_api import sync_playwright
    args = ["--disable-blink-features=AutomationControlled"]
    with sync_playwright() as p:
        if os.environ.get("XVFB"):
            variante(p, "janela (xvfb)", dict(headless=False, args=args), {"user_agent": "auto"})
            variante(p, "janela (xvfb) UA padrão", dict(headless=False, args=args))
            return
        variante(p, "headless antigo (atual)", dict(headless=True, args=args), {"user_agent": "auto"})
        variante(p, "headless antigo + sec-ch-ua", dict(headless=True, args=args), {"user_agent": "auto"},
                 {"sec-ch-ua": '"Chromium";v="{m}", "Google Chrome";v="{m}", "Not?A_Brand";v="99"', "sec-ch-ua-platform": '"Windows"'})
        variante(p, "headless novo", dict(headless=False, args=args + ["--headless=new"]), {"user_agent": "auto"})
        variante(p, "headless novo UA padrão", dict(headless=False, args=args + ["--headless=new"]))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        R["erro_geral"] = repr(e)
    os.makedirs("diag", exist_ok=True)
    with open(f"diag/{NOME}.json", "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)
