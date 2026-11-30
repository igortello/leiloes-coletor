"""Diagnóstico de acesso ao site da Caixa (não grava nada no portal).

Testa, a partir do runner atual: IP/país de saída, HTTP simples e Chromium
(página de download, CSV direto e via fetch na página). Grava diag/<nome>.json.
"""
import json, os, re, sys, time, urllib.request

NOME = os.environ.get("NOME", "local")
LISTA = "https://venda-imoveis.caixa.gov.br/listaweb/Lista_imoveis_SP.csv"
PAGINA = "https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp"
HOME = "https://venda-imoveis.caixa.gov.br/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
R = {"nome": NOME, "inicio": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "testes": []}


def resumo_html(h):
    h = h or ""
    t = re.search(r"(?is)<title>(.*?)</title>", h)
    txt = re.sub(r"\s+", " ", re.sub(r"(?is)<(script|style).*?</\1>|<[^>]+>", " ", h)).strip()
    return {"titulo": t.group(1).strip() if t else None, "bytes": len(h), "texto": txt[:600]}


def http(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"})
        with urllib.request.urlopen(req, timeout=30) as r:
            b = r.read()
            return {"status": r.status, "tipo": r.headers.get("Content-Type"), "server": r.headers.get("Server"),
                    **resumo_html(b[:20000].decode("latin-1", "ignore")), "bytes_total": len(b)}
    except Exception as e:
        body = b""
        try: body = e.read()[:20000]
        except Exception: pass
        hdr = getattr(e, "headers", None)
        return {"erro": repr(e)[:300], "server": hdr.get("Server") if hdr else None,
                **resumo_html(body.decode("latin-1", "ignore"))}


def main():
    try:
        with urllib.request.urlopen("https://ipinfo.io/json", timeout=15) as r:
            R["ip"] = json.loads(r.read())
    except Exception as e:
        R["ip"] = {"erro": repr(e)}
    for u in (HOME, PAGINA, LISTA):
        R["testes"].append({"teste": "http " + u, **http(u)})
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        for headless in (True, False) if os.environ.get("XVFB") else (True,):
            b = p.chromium.launch(headless=headless, args=["--disable-blink-features=AutomationControlled"])
            ctx = b.new_context(locale="pt-BR", timezone_id="America/Sao_Paulo", user_agent=UA, viewport={"width": 1366, "height": 768})
            ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
            pg = ctx.new_page()
            falhas = []
            pg.on("requestfailed", lambda rq: falhas.append(f"{rq.url[:90]} {rq.failure}"))
            for u in (HOME, PAGINA):
                try:
                    resp = pg.goto(u, wait_until="domcontentloaded", timeout=45000)
                    pg.wait_for_timeout(4000)
                    R["testes"].append({"teste": f"chromium headless={headless} {u}", "status": resp.status if resp else None,
                                        "server": resp.headers.get("server") if resp else None, **resumo_html(pg.content())})
                except Exception as e:
                    R["testes"].append({"teste": f"chromium headless={headless} {u}", "erro": str(e)[:300]})
            try:
                r = pg.evaluate("""async (u) => { try { const r = await fetch(u, {credentials:'include'}); const t = await r.text();
                    return {status:r.status, tipo:r.headers.get('content-type'), bytes:t.length, inicio:t.slice(0,200)}; } catch(e) { return {erro: String(e)}; } }""", LISTA)
                R["testes"].append({"teste": f"chromium headless={headless} fetch CSV", **r})
            except Exception as e:
                R["testes"].append({"teste": f"chromium headless={headless} fetch CSV", "erro": str(e)[:300]})
            try:
                resp = ctx.request.get(LISTA, timeout=45000)
                body = resp.body()
                R["testes"].append({"teste": f"chromium headless={headless} ctx.request CSV", "status": resp.status,
                                    "server": resp.headers.get("server"), "bytes": len(body), "inicio": body[:200].decode("latin-1", "ignore")})
            except Exception as e:
                R["testes"].append({"teste": f"chromium headless={headless} ctx.request CSV", "erro": str(e)[:300]})
            R["testes"].append({"teste": f"requestfailed headless={headless}", "lista": falhas[:15]})
            b.close()
    R["fim"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        R["erro_geral"] = repr(e)
    os.makedirs("diag", exist_ok=True)
    with open(f"diag/{NOME}.json", "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps(R, ensure_ascii=False)[:3000])
