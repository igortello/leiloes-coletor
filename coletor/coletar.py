"""Coletor do Portal de Leilões — imóveis Caixa, Santander/Inter na SOLD e Santander/Inter na Frazão (SP/RJ; Caixa também MG, só Belo Horizonte).

Baixa as listas oficiais da Caixa, aplica os critérios do portal, abre o
anúncio de cada candidato e grava saida/resultado.json.
Só biblioteca padrão. Critérios: variável de ambiente CRITERIOS (JSON) ou criterios.json.
"""
import csv, io, json, os, re, sys, time, unicodedata, urllib.request
from datetime import datetime, date, timezone, timedelta

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
LISTA = "https://venda-imoveis.caixa.gov.br/listaweb/Lista_imoveis_{uf}.csv"
DETALHE = "https://venda-imoveis.caixa.gov.br/sistema/detalhe-imovel.asp?hdnimovel={num}"
BRT = timezone(timedelta(hours=-3))
PAUSA = float(os.environ.get("PAUSA", "0.3"))
DIAG = {}


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().upper()


def baixar(url, tentativas=3):
    erro = None
    for i in range(tentativas):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
                DIAG[url[-60:]] = {"status": r.status, "tipo": r.headers.get("Content-Type"), "bytes": len(data),
                                   "inicio": data[:300].decode("latin-1", "ignore")}
                return data
        except Exception as e:  # noqa
            erro = e
            body = getattr(e, "read", lambda: b"")()[:300] if hasattr(e, "read") else b""
            DIAG[url[-60:]] = {"erro": repr(e), "inicio": body.decode("latin-1", "ignore")}
            time.sleep(2 + 3 * i)
    raise RuntimeError(f"falha ao baixar {url}: {erro}")


def num_br(s):
    s = str(s or "").strip().replace("R$", "").replace(" ", "")
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


COLS = {"numero": ("N DO IMOVEL", "NO DO IMOVEL", "NUMERO DO IMOVEL", "N DO IMOVEL"),
        "uf": ("UF",), "cidade": ("CIDADE",), "bairro": ("BAIRRO",), "endereco": ("ENDERECO",),
        "preco": ("PRECO",), "avaliacao": ("VALOR DE AVALIACAO",), "desconto": ("DESCONTO",),
        "descricao": ("DESCRICAO",), "modalidade": ("MODALIDADE DE VENDA", "MODALIDADE"), "financiamento": ("FINANCIAMENTO",), "link": ("LINK DE ACESSO", "LINK")}


def ler_lista(raw):
    txt = raw.decode("latin-1")
    linhas = txt.splitlines()
    ini = next((i for i, l in enumerate(linhas) if "UF" in norm(l) and "CIDADE" in norm(l) and ";" in l), None)
    if ini is None:
        raise RuntimeError("cabeçalho da lista da Caixa não encontrado (formato mudou?)")
    leitor = csv.reader(io.StringIO("\n".join(linhas[ini:])), delimiter=";")
    cab = [norm(c).replace("º", "").replace("°", "") for c in next(leitor)]
    cab = [re.sub(r"[^A-Z ]", "", c).strip() for c in cab]
    idx = {}
    for k, nomes in COLS.items():
        for j, c in enumerate(cab):
            if c in nomes or (k == "numero" and c.startswith("N") and "IMOVEL" in c):
                idx[k] = j; break
    falt = [k for k in ("numero", "uf", "cidade", "preco") if k not in idx]
    if falt:
        raise RuntimeError(f"colunas ausentes na lista: {falt}; cabeçalho={cab}")
    out = []
    for row in leitor:
        if not row or len(row) < len(idx):
            continue
        g = lambda k: row[idx[k]].strip() if k in idx and idx[k] < len(row) else ""
        numero = re.sub(r"\D", "", g("numero"))
        if not numero:
            continue
        out.append({"numero": numero, "uf": g("uf").upper(), "cidade": g("cidade"), "bairro": g("bairro"),
                    "endereco": g("endereco"), "preco": num_br(g("preco")), "avaliacao": num_br(g("avaliacao")),
                    "desconto": num_br(g("desconto")), "descricao": g("descricao"), "modalidade": g("modalidade"), "fin_lista": g("financiamento")})
    return out


class Navegador:
    """Chromium real: o site da Caixa bloqueia clientes HTTP comuns (Radware Bot Manager)."""
    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._p = sync_playwright().start()
        self.b = self._p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        self.ctx = self.b.new_context(locale="pt-BR", timezone_id="America/Sao_Paulo", viewport={"width": 1366, "height": 768},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")
        self.ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
        self.ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font", "stylesheet") else r.continue_())
        self.page = self.ctx.new_page()
        return self

    def __exit__(self, *a):
        try: self.b.close(); self._p.stop()
        except Exception: pass

    def abrir(self, url, tentativas=2):
        ultimo = None
        for i in range(tentativas):
            try:
                self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
                for _ in range(6):
                    if "RADWARE" not in self.page.title().upper(): break
                    self.page.wait_for_timeout(4000)
                html = self.page.content()
                DIAG[url[-60:]] = {"titulo": self.page.title(), "bytes": len(html)}
                if "Radware" in html[:2000]:
                    raise RuntimeError("bloqueado pelo anti-robô da Caixa")
                return html
            except Exception as e:  # noqa
                ultimo = e; self.page.wait_for_timeout(3000 + 4000 * i)
        raise RuntimeError(f"falha ao abrir {url}: {ultimo}")

    def baixar_lista(self, uf):
        self.abrir("https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp")
        self.page.wait_for_timeout(3000)
        b64 = self.page.evaluate("""async (u) => { const r = await fetch(u, {credentials:'include'});
            const b = new Uint8Array(await r.arrayBuffer()); let s=''; const n=0x8000;
            for (let i=0;i<b.length;i+=n) s += String.fromCharCode.apply(null, b.subarray(i,i+n));
            return {status:r.status, tipo:r.headers.get('content-type'), b64: btoa(s)}; }""", LISTA.format(uf=uf))
        import base64
        data = base64.b64decode(b64["b64"])
        DIAG["lista_" + uf] = {"status": b64["status"], "tipo": b64["tipo"], "bytes": len(data), "inicio": data[:200].decode("latin-1", "ignore")}
        if b"Radware" in data[:3000]:
            raise RuntimeError("a lista da Caixa veio bloqueada pelo anti-robô")
        return data


FRACAO = re.compile(r"FRACAO|PARTE IDEAL|DIREITOS? SOBRE|USUFRUTO|NUA[- ]PROPRIEDADE|\d+(?:[.,]\d+)?\s*%", re.I)


def desc_campos(d):
    n = norm(d)
    tipo = (d.split(",")[0].strip() if d else None) or None
    f = lambda pat: (lambda m: float(m.group(1).replace(",", ".")) if m else None)(re.search(pat, n))
    q = re.search(r"(\d+)\s*QTO", n)
    v = re.search(r"(\d+)\s*VAGA", n)
    vaga = None
    if v:
        vaga = "sim" if int(v.group(1)) > 0 else "não"
    elif "VAGA" in n:
        vaga = "sim"
    ap = f(r"([\d.,]+)\s*DE AREA PRIVATIVA")
    at = f(r"([\d.,]+)\s*DE AREA TOTAL")
    return {"tipo": tipo, "area_privativa": ap or None, "area_total": at or None,
            "quartos": int(q.group(1)) if q else None, "vaga": vaga}


def texto(html):
    if isinstance(html, str):
        html = html.encode("utf-8"); h = html.decode("utf-8")
    else:
        h = None
    h = h if h is not None else html.decode("latin-1", "ignore") if b"charset=utf-8" not in html[:3000].lower() else html.decode("utf-8", "ignore")
    h = re.sub(r"(?is)<(script|style).*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|span|tr|td|strong|b|label)>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    import html as _h
    h = _h.unescape(h)
    return "\n".join(l for l in (re.sub(r"[ \t\xa0]+", " ", x).strip() for x in h.splitlines()) if l)


def achar(pat, t, grupo=1):
    m = re.search(pat, t, re.I)
    return m.group(grupo).strip() if m else None


def detalhe_campos(t, hoje):
    fin = achar(r"(Permite financiamento[^\n]*)", t)
    datas = []
    for m in re.finditer(r"Data d[oa]s?\s*([^\n]{0,40}?)\s*[-:]\s*(\d{2}/\d{2}/\d{4})(?:\s*[-–]\s*(\d{1,2}h\d{0,2}))?", t, re.I):
        try:
            d = datetime.strptime(m.group(2), "%d/%m/%Y").date()
        except ValueError:
            continue
        datas.append((d, m.group(3), m.group(1)))
    futuras = sorted([x for x in datas if x[0] >= hoje], key=lambda x: x[0])
    escolhida = futuras[0] if futuras else None
    ocup = achar(r"\b(Desocupado|Ocupado)\b", t)
    # Leilão SFI: o anúncio traz o valor e a data de cada praça; no 2º leilão o mínimo é menor.
    v1 = num_br(achar(r"Valor m[íi]nimo de venda 1\s*[º°o]?\s*Leil[ãa]o:\s*R\$\s*([\d.,]+)", t))
    v2 = num_br(achar(r"Valor m[íi]nimo de venda 2\s*[º°o]?\s*Leil[ãa]o:\s*R\$\s*([\d.,]+)", t))
    d2 = next((x for x in datas if re.match(r"\s*2", x[2] or "")), None)
    return {
        "lance_1_leilao": v1, "lance_2_leilao": v2,
        "data_2_leilao": d2[0].isoformat() if d2 else None, "hora_2_leilao": d2[1] if d2 else None,
        "financiamento": bool(fin), "financiamento_texto": fin,
        "fgts": bool(re.search(r"Permite utiliza[çc][ãa]o de FGTS", t, re.I)),
        "data_leilao": escolhida[0].isoformat() if escolhida else None,
        "hora_leilao": escolhida[1] if escolhida else None,
        "licitacao": achar(r"Edital:\s*([^\n]+)", t),
        "lote": achar(r"N[úu]mero do item:\s*(\d+)", t),
        "leiloeiro": achar(r"Leiloeiro\(a\):\s*([^\n]+)", t),
        "matricula": achar(r"Matr[íi]cula\(s\):\s*([\d.\- ]+)", t),
        "oficio": achar(r"Of[íi]cio:\s*(\d+)", t),
        "regra_condominio": achar(r"Condom[íi]nio:\s*([^\n]+)", t),
        "regra_tributos": achar(r"Tributos:\s*([^\n]+)", t),
        "averbacao_leiloes": achar(r"Averba[çc][ãa]o dos leil[õo]es negativos:\s*([^\n]+)", t),
        "ocupacao": ocup.capitalize() if ocup else None,
    }


LIMITE_S = float(os.environ.get("LIMITE_MIN", "33")) * 60
PARALELO = int(os.environ.get("PARALELO", "3"))
FALHAS = []
FONTES = {f.strip().lower() for f in os.environ.get("FONTES", "caixa").split(",") if f.strip()}
FONTES_RES = {}
# Modo listas: as listas da Caixa (CSV) foram baixadas pelo usuário e enviadas pelo portal.
# LISTAS_DIR aponta para a pasta com Lista_imoveis_<UF>.csv (SP, RJ e, se houver cidades de MG nos critérios, MG); nada é aberto no site da Caixa.
LISTAS_DIR = os.environ.get("LISTAS_DIR", "").strip()
# Coleta pelo computador do usuário (desde 21/12/2026): o navegador embutido do app Claude baixa as listas (já filtradas:
# cidades dos critérios, financiamento diferente de "Não") e o texto dos anúncios a abrir. Os arquivos chegam aqui por:
#   LISTAS_DIR/meta.json  -> {"<UF>": {"linhas": total da lista original, "sem_financiamento": candidatos sem financiamento}}
#   ANUNCIOS_JSON         -> {"<numero>": {"texto": innerText do anúncio, "links": ["/editais/..."]} ou {"indisponivel": true}}
#   SO_LISTAR_ABRIR       -> grava a lista dos anúncios a abrir (números) nesse arquivo e encerra, sem gravar resultado
ANUNCIOS_JSON = os.environ.get("ANUNCIOS_JSON", "").strip()
SO_LISTAR_ABRIR = os.environ.get("SO_LISTAR_ABRIR", "").strip()


class SemNavegador:
    def __enter__(self):
        return None

    def __exit__(self, *a):
        return False


def ler_lista_arquivo(uf):
    caminho = os.path.join(LISTAS_DIR, f"Lista_imoveis_{uf}.csv")
    with open(caminho, "rb") as f:
        data = f.read()
    DIAG["lista_" + uf] = {"arquivo": caminho, "bytes": len(data), "inicio": data[:200].decode("latin-1", "ignore")}
    if b"Radware" in data[:3000] or b"<html" in data[:500].lower():
        raise RuntimeError(f"o arquivo da lista de {uf} não é a lista da Caixa (parece uma página do site)")
    # o portal envia a lista convertida para UTF-8; ler_lista espera Latin-1 (formato original da Caixa)
    try:
        data = data.decode("utf-8-sig").encode("latin-1", "replace")
    except UnicodeDecodeError:
        pass
    return data


def montar(l, det, hoje):
    fin_lista = norm(l.get("fin_lista"))
    dc = desc_campos(l["descricao"])
    d = {"banco": "Caixa", "numero_bem": l["numero"], "uf": l["uf"], "cidade": l["cidade"], "bairro": l["bairro"],
         "endereco": l["endereco"], "empreendimento": None, **dc,
         "lance_minimo": l["preco"], "avaliacao": l["avaliacao"],
         "desconto_pct": round(l["desconto"] / 100, 4) if l["desconto"] is not None else None,
         "modalidade": l["modalidade"], "descricao": l["descricao"], "financiamento_lista": l.get("fin_lista"),
         "link": DETALHE.format(num=l["numero"])}
    d["_assinatura"] = assinatura(l)
    if fin_lista.startswith("NAO"):
        d.update({"financiamento": False, "financiamento_texto": None})
    elif det:
        d.update(det)
    elif fin_lista.startswith("SIM"):
        d.update({"financiamento": True, "financiamento_texto": "Lista da Caixa: financiamento " + l.get("fin_lista")})
    al = []
    if not fin_lista.startswith("NAO") and det is None: al.append("Anúncio não lido")
    if d.get("ocupacao") is None: al.append("Ocupação não informada")
    elif d.get("ocupacao") == "Ocupado": al.append("Ocupado")
    if d.get("vaga") is None: al.append("Vaga não informada")
    av = norm(d.get("averbacao_leiloes"))
    if av and "AVERBADO" not in av.split(): al.append("Leilões negativos " + (d.get("averbacao_leiloes") or "").lower())
    if det and d.get("data_leilao") is None: al.append("Sem data (venda direta)")
    if d.get("lance_2_leilao"):
        al.append("2º leilão" + (" em " + datetime.strptime(d["data_2_leilao"], "%Y-%m-%d").strftime("%d/%m") if d.get("data_2_leilao") else "")
                  + ": R$ " + f"{d['lance_2_leilao']:,.0f}".replace(",", "."))
    d["alertas"] = al
    return d


CAMPOS_ANUNCIO = ("financiamento", "financiamento_texto", "fgts", "data_leilao", "hora_leilao", "licitacao", "lote", "leiloeiro",
                  "matricula", "oficio", "regra_condominio", "regra_tributos", "averbacao_leiloes", "ocupacao",
                  "lance_1_leilao", "lance_2_leilao", "data_2_leilao", "hora_2_leilao",
                  "matricula_url", "edital_url", "outros_urls", "_links_lidos")


def eh_leilao(l):
    """Leilão SFI (alienação fiduciária): duas praças; a lista da Caixa mostra o valor da 1ª."""
    m = norm(l.get("modalidade"))
    return "LEILAO" in m and "LICITACAO" not in m


# no 2º leilão SFI o mínimo pode cair até ~50% da avaliação (a Caixa tem usado 60% do 1º)
FATOR_2_LEILAO_MIN = 0.5


def na_faixa_apos_anuncio(l, det, lmin, lmax):
    """Mantém o imóvel se o valor de alguma praça (1º ou 2º leilão) estiver na faixa de lance."""
    valores = [l.get("preco")] + ([det.get("lance_2_leilao")] if det else [])
    return any(v is not None and lmin <= v <= lmax for v in valores)


def assinatura(l):
    return f"{l.get('preco')}|{norm(l.get('modalidade'))}|{norm(l.get('fin_lista'))}"


def carregar_anterior(hoje):
    """Anúncios já lidos na coleta anterior (ramo resultados), reaproveitáveis se nada mudou na lista."""
    try:
        ant = json.load(open("anterior.json", encoding="utf-8"))
    except Exception:
        return {}
    cache = {}
    for d in ant.get("imoveis", []):
        if "Anúncio não lido" in (d.get("alertas") or []) or not d.get("_assinatura"):
            continue
        if not d.get("financiamento_texto") and not d.get("regra_condominio"):
            continue
        dl = d.get("data_leilao")
        if dl and dl < hoje.isoformat():   # praça já passou: reabrir para pegar a nova data
            continue
        if eh_leilao(d) and "lance_2_leilao" not in d:   # coleta antiga, sem o 2º leilão: reabrir
            continue
        cache[d["numero_bem"]] = d
    return cache


ESPERA_JS = """() => { const t = (document.body && document.body.innerText) || "";
  return /FORMAS DE PAGAMENTO|Valor de avalia|mais dispon[ií]vel para venda|Ocorreu um erro ao tentar recuperar/i.test(t); }"""


class Indisponivel(Exception):
    pass


def esperar_conteudo(pg, ms=20000):
    try:
        pg.wait_for_function(ESPERA_JS, timeout=ms)
    except Exception:
        pass


def ler_anuncio(html, hoje):
    if "Radware" in html[:3000]:
        raise RuntimeError("anti-robô")
    t = texto(html)
    if re.search(r"mais dispon[íi]vel para venda", t, re.I):
        raise Indisponivel("imóvel não está mais disponível para venda")
    det = detalhe_campos(t, hoje)
    import documentos
    det.update(documentos.links_documentos(html), _links_lidos=True)
    if not det["financiamento"] and not det["regra_condominio"] and not det["financiamento_texto"]:
        raise RuntimeError("anúncio vazio: ..." + t[-900:].replace("\n", " | "))
    return det


def det_de_texto(a, hoje):
    """Mesmo resultado de ler_anuncio, a partir do texto e dos links que o navegador do usuário devolveu."""
    if a.get("indisponivel"):
        raise Indisponivel("imóvel não está mais disponível para venda")
    t = a.get("texto") or ""
    if re.search(r"mais dispon[íi]vel para venda", t, re.I):
        raise Indisponivel("imóvel não está mais disponível para venda")
    det = detalhe_campos(t, hoje)
    import documentos
    det.update(documentos.links_documentos(" ".join("'%s'" % x for x in (a.get("links") or []))), _links_lidos=True)
    if not det["financiamento"] and not det["regra_condominio"] and not det["financiamento_texto"]:
        raise RuntimeError("anúncio vazio: ..." + t[-500:].replace("\n", " | "))
    return det


def gravar(crit, hoje, cont, imoveis, parcial):
    res = {"diagnostico_falhas": FALHAS[:15], "gerado_em": datetime.now(timezone.utc).isoformat(), "hoje_brt": hoje.isoformat(), "criterios": crit,
           "parcial": parcial, "modo": ("pc" if ANUNCIOS_JSON else "listas") if LISTAS_DIR else "site", "contagens": cont, "fontes": {"lidas": sorted(FONTES), **FONTES_RES}, "imoveis": imoveis}
    tmp = "saida/resultado.json.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    os.replace(tmp, "saida/resultado.json")


def main():
    t0 = time.time()
    crit = json.loads(os.environ.get("CRITERIOS") or open("criterios.json", encoding="utf-8").read())
    lmin, lmax = crit.get("lance_min", 0), crit.get("lance_max", 10**12)
    # cidades por UF: cidades_sp, cidades_rj e, desde 30/11/2026, cidades_mg (só BELO HORIZONTE). Só lê a lista das UFs com cidades.
    cidades = {k[len("cidades_"):].upper(): {norm(c) for c in (v or [])} for k, v in crit.items() if k.startswith("cidades_") and len(k) == 10}
    cidades = {uf: cs for uf, cs in cidades.items() if cs}
    ufs = [uf for uf in ("SP", "RJ", "MG") if uf in cidades] + sorted(uf for uf in cidades if uf not in ("SP", "RJ", "MG"))
    hoje = datetime.now(BRT).date()
    os.makedirs("saida", exist_ok=True)
    cont = {"na_lista": 0, "candidatos": 0, "sem_financiamento_lista": 0, "reaproveitados": 0, "anuncios_ok": 0, "falhas": 0, "nao_lidos_por_tempo": 0,
            "sfi_2_leilao_avaliados": 0, "sfi_2_leilao_fora_da_faixa": 0}
    so_apto = crit.get("somente_apartamentos", True)
    cache = carregar_anterior(hoje)
    candidatos = []
    imoveis = []
    cont["nao_lidos_por_tempo"] = 0
    if "caixa" in FONTES:
        with (SemNavegador() if LISTAS_DIR else Navegador()) as nav:
            cont["na_lista_por_uf"] = {}
            for uf in ufs:
                linhas = ler_lista(ler_lista_arquivo(uf) if LISTAS_DIR else nav.baixar_lista(uf))
                cont["na_lista"] += len(linhas)
                cont["na_lista_por_uf"][uf] = len(linhas)
                for l in linhas:
                    if norm(l["cidade"]) not in cidades[uf]:
                        continue
                    if l["preco"] is None:
                        continue
                    if not (lmin <= l["preco"] <= lmax):
                        # Leilão SFI acima do teto na 1ª praça pode entrar na faixa no 2º leilão: abrir o anúncio para ver.
                        extra = (eh_leilao(l) and l["preco"] > lmax and l["preco"] * FATOR_2_LEILAO_MIN <= lmax
                                 and not norm(l.get("fin_lista")).startswith("NAO"))
                        if not extra:
                            continue
                        l["_so_2_leilao"] = True
                    if FRACAO.search(norm(l["descricao"])):
                        continue
                    if so_apto and not norm(l["descricao"]).startswith("APARTAMENTO"):
                        continue
                    candidatos.append(l)
            meta_listas = os.path.join(LISTAS_DIR, "meta.json") if LISTAS_DIR else ""
            if meta_listas and os.path.exists(meta_listas):
                # listas filtradas no navegador do usuário: contagens da lista original
                ml = json.load(open(meta_listas, encoding="utf-8"))
                for uf, m in ml.items():
                    if uf in cont["na_lista_por_uf"]:
                        cont["na_lista"] += m.get("linhas", 0) - cont["na_lista_por_uf"][uf]
                        cont["na_lista_por_uf"][uf] = m.get("linhas", 0)
                cont["sem_financiamento_filtrados_no_pc"] = sum(m.get("sem_financiamento", 0) for m in ml.values())
            cont["candidatos"] = len(candidatos)
            sem_fin = [l for l in candidatos if norm(l.get("fin_lista")).startswith("NAO")]
            com_fin = [l for l in candidatos if not norm(l.get("fin_lista")).startswith("NAO")]
            reaproveitar = [l for l in com_fin if l["numero"] in cache and cache[l["numero"]].get("_assinatura") == assinatura(l)]
            abrir = [l for l in com_fin if l not in reaproveitar]
            cont["sem_financiamento_lista"] = len(sem_fin) + cont.get("sem_financiamento_filtrados_no_pc", 0)
            cont["reaproveitados"] = len(reaproveitar)
            print(f"{cont['na_lista']} na lista; {len(candidatos)} candidatos; {len(reaproveitar)} reaproveitados; {len(abrir)} anúncios a abrir", flush=True)
            imoveis = [montar(l, None, hoje) for l in sem_fin]
            cont["sfi_2_leilao_avaliados"] = sum(1 for l in candidatos if l.get("_so_2_leilao"))
            def guardar(l, det):
                """Grava o imóvel, exceto o SFI que só estaria na faixa no 2º leilão e não está."""
                if l.get("_so_2_leilao") and det is not None and not na_faixa_apos_anuncio(l, det, lmin, lmax):
                    cont["sfi_2_leilao_fora_da_faixa"] += 1
                    return
                imoveis.append(montar(l, det, hoje))
            for l in reaproveitar:
                guardar(l, {k: cache[l["numero"]].get(k) for k in CAMPOS_ANUNCIO})
            if SO_LISTAR_ABRIR:
                json.dump([l["numero"] for l in abrir], open(SO_LISTAR_ABRIR, "w"))
                print(f"{len(abrir)} anúncios a abrir gravados em {SO_LISTAR_ABRIR}", flush=True)
                return
            if LISTAS_DIR and ANUNCIOS_JSON:
                anuncios = json.load(open(ANUNCIOS_JSON, encoding="utf-8"))
                resto = []
                for l in abrir:
                    a = anuncios.get(l["numero"])
                    if a is None:
                        resto.append(l); continue
                    try:
                        guardar(l, det_de_texto(a, hoje)); cont["anuncios_ok"] += 1
                    except Indisponivel:
                        cont["indisponiveis"] = cont.get("indisponiveis", 0) + 1
                    except Exception as e:  # noqa
                        FALHAS.append({"numero": l["numero"], "erro": str(e)[:700]}); resto.append(l); cont["falhas"] += 1
                abrir = resto
            if LISTAS_DIR:
                # modo listas: sem navegador, os anúncios não são abertos; o imóvel vai só com os dados da lista
                cont["nao_lidos_modo_listas"] = len(abrir)
                for l in abrir:
                    d = montar(l, None, hoje)
                    if l.get("_so_2_leilao"):
                        d["alertas"].append("Acima do teto na 1ª praça; o 2º leilão não foi conferido")
                    imoveis.append(d)
                abrir = []
            # páginas extras no mesmo contexto (cookies do anti-robô já resolvidos)
            pages = [nav.page] + [nav.ctx.new_page() for _ in range(PARALELO - 1)] if nav else []
            fila = list(abrir); pend = {}; falhou = []
            while fila or pend:
                if time.time() - t0 > LIMITE_S:
                    cont["nao_lidos_por_tempo"] = len(fila) + len(pend)
                    for l in fila: imoveis.append(montar(l, None, hoje))
                    for l in pend.values(): imoveis.append(montar(l, None, hoje))
                    fila, pend = [], {}
                    break
                for pg in pages:
                    if pg not in pend and fila:
                        l = fila.pop(0)
                        try:
                            pg.goto(DETALHE.format(num=l["numero"]), wait_until="commit", timeout=60000)
                            pend[pg] = l
                        except Exception as e:  # noqa
                            falhou.append(l); FALHAS.append({"numero": l["numero"], "erro": "goto: " + str(e)[:300]})
                time.sleep(PAUSA)
                for pg, l in list(pend.items()):
                    try:
                        pg.wait_for_load_state("domcontentloaded", timeout=45000)
                        for _ in range(4):
                            if "RADWARE" not in pg.title().upper(): break
                            pg.wait_for_timeout(3000)
                        esperar_conteudo(pg)
                        det = ler_anuncio(pg.content(), hoje)
                        guardar(l, det); cont["anuncios_ok"] += 1
                    except Indisponivel:
                        cont["indisponiveis"] = cont.get("indisponiveis", 0) + 1
                    except Exception as e:  # noqa
                        falhou.append(l); FALHAS.append({"numero": l["numero"], "modalidade": l["modalidade"].strip(), "erro": str(e)[:700], "url": pg.url})
                    del pend[pg]
                if len(imoveis) % 40 < PARALELO:
                    gravar(crit, hoje, cont, imoveis, True)
                    print(f"{len(imoveis)}/{len(candidatos)} em {int(time.time()-t0)}s", flush=True)
            # segunda tentativa, uma por vez e com calma
            cont["segunda_tentativa"] = len(falhou); recuperados = 0
            if falhou:  # página completa (sem bloquear estilos/imagens) para os casos difíceis
                nav.ctx.unroute("**/*")
            for l in falhou:
                if time.time() - t0 > LIMITE_S:
                    imoveis.append(montar(l, None, hoje)); cont["falhas"] += 1; continue
                try:
                    nav.page.wait_for_timeout(2500)
                    nav.abrir(DETALHE.format(num=l["numero"]))
                    esperar_conteudo(nav.page, 30000)
                    det = ler_anuncio(nav.page.content(), hoje)
                    guardar(l, det); cont["anuncios_ok"] += 1; recuperados += 1
                except Indisponivel:
                    cont["indisponiveis"] = cont.get("indisponiveis", 0) + 1
                except Exception as e:  # noqa
                    FALHAS.append({"numero": l["numero"], "tentativa": 2, "erro": str(e)[:700]})
                    imoveis.append(montar(l, None, hoje)); cont["falhas"] += 1
            cont["recuperados_2a_tentativa"] = recuperados
            # matrícula e edital (ramo `documentos`, acumulativo); falha aqui não derruba a coleta
            if nav and os.environ.get("DOCUMENTOS", "1") != "0":
                try:
                    import documentos
                    acervo = documentos.Acervo(os.environ.get("DOCS_DIR", "docs"))
                    # orçamento próprio: até DOCS_LIMITE_MIN, sem passar de LIMITE_MIN + 10 min no total
                    folga = LIMITE_S + 600 - (time.time() - t0)
                    lim = max(120, min(float(os.environ.get("DOCS_LIMITE_MIN", "10")) * 60, folga))
                    cont["documentos"] = documentos.coletar(nav, imoveis, acervo, DETALHE, lim, DIAG)
                    print("Documentos:", json.dumps(cont["documentos"]), flush=True)
                except Exception as e:  # noqa
                    cont["documentos"] = {"erro": str(e)[:500]}
                    print("Documentos falhou:", e, flush=True)
    # SOLD (Santander e Inter): falha aqui não derruba a coleta da Caixa; fica registrada em "fontes".
    bancos_sold = [b for b in ("Santander", "Inter") if b.lower() in FONTES]
    if bancos_sold:
        try:
            import sold
            novos, cs = sold.coletar(crit, hoje, cidades, DIAG, bancos_sold)
            imoveis += novos
            for b, c in cs.items():
                FONTES_RES[b.lower()] = {"ok": True, "contagens": c}
                print(f"{b}:", json.dumps(c, ensure_ascii=False), flush=True)
        except Exception as e:  # noqa
            for b in bancos_sold:
                FONTES_RES[b.lower()] = {"ok": False, "erro": str(e)[:500]}
            print("SOLD falhou:", e, flush=True)
    # Frazão Leilões (Inter e Santander; Itaú só contado em diagnóstico)
    if "frazao" in FONTES:
        try:
            import frazao
            novos, cf = frazao.coletar(crit, hoje, cidades, DIAG, ("Inter", "Santander"))
            chave = lambda d: (d.get("banco"), norm(d.get("cidade")), re.sub(r"\D", "", str(d.get("matricula") or "")) or norm(d.get("endereco"))[:30])
            ja = {chave(d) for d in imoveis if d.get("fonte") == "SOLD"}
            dup = [d for d in novos if chave(d) in ja]
            imoveis += [d for d in novos if chave(d) not in ja]
            FONTES_RES["frazao"] = {"ok": True, "contagens": cf, "duplicados_sold": len(dup), "vendedores": DIAG.get("frazao_vendedores"), "leiloes": DIAG.get("frazao_leiloes")}
            print("Frazão:", json.dumps(cf, ensure_ascii=False), "duplicados com a SOLD:", len(dup), flush=True)
        except Exception as e:  # noqa
            FONTES_RES["frazao"] = {"ok": False, "erro": str(e)[:500]}
            print("Frazão falhou:", e, flush=True)
    gravar(crit, hoje, cont, imoveis, cont["nao_lidos_por_tempo"] > 0)
    print(json.dumps(cont), flush=True)
    if "caixa" in FONTES and cont["anuncios_ok"] == 0 and cont["falhas"] >= 10:
        sys.exit("nenhum anúncio pôde ser lido — o site da Caixa pode estar bloqueando")


if __name__ == "__main__":
    import traceback
    os.makedirs("saida", exist_ok=True)
    try:
        main()
    except BaseException as e:  # registra o erro para quem importa o resultado
        with open("saida/erro.json", "w", encoding="utf-8") as f:
            json.dump({"em": datetime.now(timezone.utc).isoformat(), "erro": str(e),
                       "traceback": traceback.format_exc()[-4000:], "diagnostico": DIAG}, f, ensure_ascii=False)
        raise
