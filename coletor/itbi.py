"""Base de vendas registradas (ITBI) e comparáveis por imóvel — Portal de Leilões.

Fontes (dados públicos das prefeituras, sem nome nem CPF das partes):
  - São Paulo (capital): "Dados das Transações Imobiliárias com recolhimento de ITBI", Secretaria
    Municipal da Fazenda (xlsx anual, uma aba por mês). Lido com a biblioteca dadosimob (MIT).
  - Belo Horizonte: "ITBI Relatórios" / "Relatório ITBI", dados abertos da PBH (CKAN, CSV mensal).
  - Rio de Janeiro (capital): planilhas de ITBI da Secretaria Municipal de Fazenda. O site bloqueia
    download automático: o usuário baixa no navegador e envia pelo portal; aqui só lemos os arquivos.

Uso:
  python coletor/itbi.py construir --cidades sp,bh --saida base/ [--meses 36] [--rj-dir pasta_com_xlsx]
  python coletor/itbi.py rj --entrada pasta_com_xlsx --saida base/
  python coletor/itbi.py comparaveis --base base/ --imoveis imoveis.json --saida mercado.json

A base fica em <saida>/<cidade>.csv.gz (uma linha por venda de imóvel inteiro, só compra e venda)
e <saida>/meta.json. O formato das linhas é o mesmo para as três cidades (COLUNAS).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import math
import os
import re
import statistics
import sys
import unicodedata
from datetime import date, datetime, timezone

COLUNAS = ["data", "logradouro", "numero", "complemento", "unidade", "bairro", "area", "valor",
           "tipo", "ano_constr", "padrao", "matricula", "cartorio", "financiado", "vvr"]
CIDADES = {"sp": "SAO PAULO", "rj": "RIO DE JANEIRO", "bh": "BELO HORIZONTE"}
UF_CIDADE = {("SP", "SAO PAULO"): "sp", ("RJ", "RIO DE JANEIRO"): "rj", ("MG", "BELO HORIZONTE"): "bh"}
DIAG: dict = {}


# ── texto ────────────────────────────────────────────────────────────────────

def norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s if s is not None else "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]+", " ", s.upper()).strip()


TIPOS_LOGR = {"R", "RUA", "AV", "AVENIDA", "AL", "ALAMEDA", "TV", "TRAV", "TRAVESSA", "PC", "PCA", "PRACA", "PRC",
              "EST", "ESTR", "ESTRADA", "ROD", "RODOVIA", "LGO", "LARGO", "VL", "VILA", "PQ", "PARQUE", "VD", "VIADUTO",
              "PS", "PSG", "PASSAGEM", "BC", "BECO", "LD", "LADEIRA", "VIA", "PRAIA", "PR", "CAM", "CAMINHO", "SERV",
              "SERVIDAO", "ACESSO", "AC", "PROL", "PROLONGAMENTO", "ESC", "ESCADARIA", "JD", "LOT", "CONJ", "QD",
              "AVN", "AVE", "ETR", "TRV", "PRC", "RUA", "ALM", "LRG", "PCA", "VIL", "BCO", "LAD", "CMP", "TUN", "VLA"}
TITULOS = {"DR": "DOUTOR", "DRA": "DOUTORA", "PROF": "PROFESSOR", "PROFA": "PROFESSORA", "ENG": "ENGENHEIRO",
           "GAL": "GENERAL", "GEN": "GENERAL", "CEL": "CORONEL", "CAP": "CAPITAO", "TEN": "TENENTE", "MAL": "MARECHAL",
           "ALM": "ALMIRANTE", "BRIG": "BRIGADEIRO", "STA": "SANTA", "STO": "SANTO", "S": "SAO", "N": "NOSSA",
           "SRA": "SENHORA", "PE": "PADRE", "MONS": "MONSENHOR", "DES": "DESEMBARGADOR", "MIN": "MINISTRO",
           "PRES": "PRESIDENTE", "SEN": "SENADOR", "DEP": "DEPUTADO", "VER": "VEREADOR", "CONS": "CONSELHEIRO",
           "COMEND": "COMENDADOR", "MAJ": "MAJOR", "SGT": "SARGENTO", "VISC": "VISCONDE", "BR": "BARAO", "DQ": "DUQUE",
           "ARQ": "ARQUITETO", "FR": "FREI", "D": "DOM", "JOSE": "JOSE"}
PARTICULAS = {"DE", "DA", "DO", "DAS", "DOS", "E"}


def norm_logr(s) -> str:
    """Nome do logradouro comparável entre fontes: sem tipo (rua/av.), sem partículas, títulos por extenso."""
    toks = norm(s).split()
    while toks and toks[0] in TIPOS_LOGR and len(toks) > 1:
        toks = toks[1:]
    out = [TITULOS.get(t, t) for t in toks if t not in PARTICULAS]
    return " ".join(out)


def norm_unidade(s) -> str | None:
    """Número da unidade (apto/sala) a partir do complemento: 'APTO 45 BL 2' -> '45|2'."""
    n = norm(s)
    if not n:
        return None
    m = re.search(r"\b(?:APTO?|APARTAMENTO|AP|UNIDADE|UN|UNID|CASA|SALA|CJ|CONJUNTO|LOJA)\s*([A-Z]?-?\d+[A-Z]?)\b", n)
    if not m:
        m = re.match(r"^(\d+[A-Z]?)\b", n)
    if not m:
        return None
    b = re.search(r"\b(?:BLOCO|BLC|BL|TORRE|TR|T)\b\s*([0-9A-Z]{1,3})\b", n)
    return m.group(1).replace("-", "").lstrip("0") + ("|" + b.group(1).lstrip("0") if b else "")


def num_br(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return None if (isinstance(v, float) and math.isnan(v)) else float(v)
    t = str(v).strip().replace("R$", "").replace("%", "").replace(" ", "").replace("\xa0", "")
    if not t or t in {"-", "--"}:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif t.count(".") > 1:
        t = t.replace(".", "")
    try:
        return float(t)
    except ValueError:
        return None


def data_iso(v) -> str | None:
    if v is None or v == "":
        return None
    if hasattr(v, "strftime"):
        try:
            return v.strftime("%Y-%m-%d")
        except ValueError:
            return None
    t = str(v).strip()
    for cand in (t, t[:19], t[:10], t[:7]):
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y",
                    "%m/%Y", "%Y-%m", "%Y%m%d"):
            try:
                return datetime.strptime(cand, fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", t)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def separar_endereco(s):
    """'RUA X, 123 - APTO 4' / 'R X N 123 AP 4' -> (logradouro, numero, complemento)."""
    t = str(s or "").strip()
    m = re.match(r"^(.*?)[,\s]+(?:N[º°O.]?\s*|NUMERO\s+|NO\s+)?(\d{1,6})\b[\s,\-]*(.*)$", t, re.I)
    if not m or not m.group(1).strip():
        return t, None, None
    return m.group(1).strip(" ,-"), m.group(2), m.group(3).strip(" ,-") or None


def escrever(linhas, caminho):
    with gzip.open(caminho, "wt", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUNAS, extrasaction="ignore")
        w.writeheader()
        for r in linhas:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in COLUNAS})


def ler_base(caminho):
    with gzip.open(caminho, "rt", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for k in ("area", "valor", "financiado", "vvr"):
                r[k] = float(r[k]) if r.get(k) else None
            if r.get("cartorio"):
                r["cartorio"] = re.sub(r"\D", "", r["cartorio"]).lstrip("0") or None
            yield r


# ── São Paulo ────────────────────────────────────────────────────────────────

def construir_sp(meses: int):
    from dadosimob.itbi import sp  # noqa: import tardio (só no Action)
    import pandas as pd
    arquivos = sp.list_files()
    anos = sorted({f.year for f in arquivos})
    hoje = date.today()
    ini = date(hoje.year - (meses // 12) - 1, 1, 1)
    usar = [a for a in anos if a >= ini.year]
    DIAG["sp"] = {"anos_publicados": anos, "anos_lidos": usar, "arquivos": {f.year: f.url for f in arquivos if f.year in usar}}
    linhas, cont = [], {}
    for ano in usar:
        df = sp.read(ano)
        cont[ano] = {"linhas": int(len(df))}
        if ano == usar[-1]:
            DIAG["sp"]["colunas"] = list(map(str, df.columns))
            DIAG["sp"]["naturezas"] = {str(k): int(v) for k, v in df["natureza_transacao"].value_counts().head(25).items()}
            DIAG["sp"]["usos"] = {str(k): int(v) for k, v in df["descricao_uso"].value_counts().head(25).items()}
            DIAG["sp"]["financiamentos"] = {str(k): int(v) for k, v in df["tipo_financiamento"].value_counts().head(10).items()}
            DIAG["sp"]["meses_ref"] = sorted({str(x)[:7] for x in df["mes_referencia"].dropna().unique()})
        nat = df["natureza_transacao"].map(norm)
        df = df[nat.str.contains("COMPRA E VENDA", na=False) & ~nat.str.contains("CESSAO|PERMUTA", na=False)]
        prop = df.get("proporcao_transmitida")
        if prop is not None:
            df = df[prop.isna() | (prop >= 99.99)]
        df = df[df["tipo_imovel"].isin(["apartamento", "casa"])]
        df = df[(df["valor_transacao"] >= 30000) & (df["area_construida_m2"] > 10)]
        cont[ano]["vendas"] = int(len(df))
        for r in df.itertuples(index=False):
            d = r.data_transacao if pd.notna(r.data_transacao) else r.mes_referencia
            if pd.isna(d) or d.date() < ini:
                continue
            linhas.append({
                "data": d.strftime("%Y-%m-%d"), "logradouro": norm_logr(r.logradouro), "numero": str(r.numero or "").lstrip("0") or None,
                "complemento": (str(r.complemento).strip() if isinstance(r.complemento, str) else None),
                "unidade": norm_unidade(r.complemento), "bairro": norm(r.bairro), "area": round(float(r.area_construida_m2), 2),
                "valor": round(float(r.valor_transacao), 2), "tipo": r.tipo_imovel,
                "ano_constr": (str(r.acc_iptu) if isinstance(r.acc_iptu, str) else None),
                "padrao": (str(r.descricao_padrao).strip() if isinstance(r.descricao_padrao, str) else None),
                "matricula": (str(r.matricula).lstrip("0") if isinstance(r.matricula, str) else None),
                "cartorio": (re.sub(r"\D", "", str(r.cartorio)).lstrip("0") or None) if isinstance(r.cartorio, str) else None,
                "financiado": float(r.valor_financiado) if pd.notna(r.valor_financiado) else None,
                "vvr": round(float(r.valor_venal_referencia), 2) if pd.notna(r.valor_venal_referencia) else None})
    DIAG["sp"]["por_ano"] = cont
    return linhas


# ── Belo Horizonte ───────────────────────────────────────────────────────────

CKAN_BH = "https://ckan.pbh.gov.br/api/3/action/package_show?id={id}"
PACOTES_BH = ("itbi-relatorios", "relatorio-itbi")


def _get(url, timeout=180, tentativas=6):
    """GET com novas tentativas: o CKAN da PBH devolve 502 com frequência."""
    import requests, time
    erro = None
    for i in range(tentativas):
        try:
            r = requests.get(url, timeout=timeout, headers={"User-Agent": "leiloes-coletor (dados abertos ITBI)"})
            r.raise_for_status()
            return r
        except Exception as e:  # noqa
            erro = e
            time.sleep(min(60, 5 * 2 ** i))
    raise erro


MESES_PT = {"JANEIRO": 1, "FEVEREIRO": 2, "MARCO": 3, "ABRIL": 4, "MAIO": 5, "JUNHO": 6, "JULHO": 7, "AGOSTO": 8,
            "SETEMBRO": 9, "OUTUBRO": 10, "NOVEMBRO": 11, "DEZEMBRO": 12}


def _periodo_recurso(nome, url):
    """Ano-mês de um recurso mensal da PBH (pelo nome '2026 - Janeiro' ou pela URL '..._202601.csv')."""
    n = norm(nome)
    m = re.search(r"\b(20\d{2})\b.*?\b(" + "|".join(MESES_PT) + r")\b", n) or re.search(r"\b(" + "|".join(MESES_PT) + r")\b.*?\b(20\d{2})\b", n)
    if m:
        a, b = m.group(1), m.group(2)
        ano, mes = (int(a), MESES_PT[b]) if a.isdigit() else (int(b), MESES_PT[a])
        return ano, mes
    m = re.search(r"(20\d{2})(\d{2})\.csv", url or "")
    if m and 1 <= int(m.group(2)) <= 12:
        return int(m.group(1)), int(m.group(2))
    return None


def _ler_csv_bytes(b):
    for enc in ("utf-8-sig", "latin-1"):
        try:
            txt = b.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    amostra = txt[:5000]
    sep = max([";", ",", "\t", "|"], key=amostra.count)
    return list(csv.DictReader(io.StringIO(txt), delimiter=sep))


def _campo(row, *prefixos):
    for k in row:
        nk = norm(k)
        for p in prefixos:
            if nk == p or nk.startswith(p + " ") or nk.startswith(p):
                return row[k]
    return None


def construir_bh(meses: int):
    hoje = date.today()
    ini_ord = (hoje.year * 12 + hoje.month) - meses - 2
    recursos, consolidados = [], []
    for pid in PACOTES_BH:
        try:
            res = _get(CKAN_BH.format(id=pid)).json()["result"]["resources"]
        except Exception as e:  # noqa
            DIAG.setdefault("bh", {}).setdefault("erros", []).append(f"{pid}: {e}"[:300])
            continue
        for r in res:
            url = r.get("url") or ""
            if not url.lower().endswith(".csv"):
                continue
            p = _periodo_recurso(r.get("name"), url)
            if p:
                recursos.append((p, r.get("name"), url))
            else:
                consolidados.append((r.get("name"), url, r.get("last_modified") or r.get("created")))
    DIAG.setdefault("bh", {})["recursos_mensais"] = len(recursos)
    DIAG["bh"]["consolidados"] = [c[0] for c in consolidados]
    recentes = sorted({p: (p, n, u) for p, n, u in recursos if p[0] * 12 + p[1] >= ini_ord}.values())
    DIAG["bh"]["lidos"] = [f"{p[0]}-{p[1]:02d}" for p, _, _ in recentes]
    linhas, cont, vistos = [], {"lidas": 0, "aptos_casas": 0}, set()
    for (ano, mes), nome, url in recentes:
        try:
            rows = _ler_csv_bytes(_get(url).content)
        except Exception as e:  # noqa
            DIAG["bh"].setdefault("erros", []).append(f"{nome}: {e}"[:300])
            continue
        if rows and "colunas" not in DIAG["bh"]:
            DIAG["bh"]["colunas"] = list(rows[0].keys())
            DIAG["bh"]["amostra"] = rows[:3]
        cont["lidas"] += len(rows)
        for row in rows:
            ocup = norm(_campo(row, "DESCRICAO TIPO OCUPACAO", "DESCRI"))
            tc = norm(_campo(row, "TIPO CONSTRUTIVO"))
            DIAG["bh"].setdefault("tipos_construtivos", {}).setdefault(tc[:20], 0)
            DIAG["bh"]["tipos_construtivos"][tc[:20]] += 1
            if ocup and "NAO" in ocup:
                continue
            tipo = "apartamento" if tc.startswith("AP") else "casa" if tc in ("CA", "CS", "CASA") else None
            if not tipo:
                continue
            fr = num_br(_campo(row, "FRACAO IDEAL ADQUIRIDA"))
            area = num_br(_campo(row, "AREA CONSTRUIDA ADQUIRIDA"))
            valor = num_br(_campo(row, "VALOR DECLARADO")) or num_br(_campo(row, "VALOR BASE CALCULO"))
            DIAG["bh"]["valor_usado"] = "declarado" if _campo(row, "VALOR DECLARADO") else "base de cálculo"
            if not area or area < 10 or not valor or valor < 30000:
                continue
            end = _campo(row, "ENDERECO COMPLETO", "ENDERECO") or ""
            logr, numero, compl = separar_endereco(end)
            compl = (compl or "").split(" - ")[0].strip() or None
            d = data_iso(_campo(row, "DATA QUITACAO", "DATA INCLUSAO"))
            if not d or d[:7] > f"{ano + 1}-12":
                continue
            # alguns recursos mensais trazem também o histórico: as linhas repetidas saem na deduplicação
            chave = (end, d, valor, area)
            if chave in vistos:
                cont["duplicadas"] = cont.get("duplicadas", 0) + 1
                continue
            vistos.add(chave)
            linhas.append({"data": d, "logradouro": norm_logr(logr), "numero": (numero or "").lstrip("0") or None,
                           "complemento": compl, "unidade": norm_unidade(compl), "bairro": norm(_campo(row, "BAIRRO")),
                           "area": round(area, 2), "valor": round(valor, 2), "tipo": tipo,
                           "ano_constr": _campo(row, "ANO DE CONSTRUCAO"), "padrao": _campo(row, "PADRAO ACABAMENTO"),
                           "fracao": fr})
            cont["aptos_casas"] += 1
    DIAG["bh"]["contagens"] = cont
    fr = [r["fracao"] for r in linhas if r.get("fracao") is not None]
    DIAG["bh"]["fracao_amostra"] = sorted(set(fr))[:10] + sorted(set(fr))[-10:]
    return linhas


# ── Rio de Janeiro (arquivos enviados pelo usuário) ──────────────────────────

ESC_XLSX = re.compile(r"_x([0-9A-Fa-f]{4})_")


def _dec(v):
    return ESC_XLSX.sub(lambda m: chr(int(m.group(1), 16)), v) if isinstance(v, str) else v


def construir_rj(pasta: str, meses: int):
    """Lê as planilhas de ITBI do Rio (xlsx/csv) baixadas no navegador. Cabeçalhos por aproximação."""
    import pandas as pd
    hoje = date.today()
    ini = date(hoje.year - (meses // 12) - 1, 1, 1)
    linhas, info = [], {}
    for nome in sorted(os.listdir(pasta)):
        cam = os.path.join(pasta, nome)
        if nome.lower().endswith((".xlsx", ".xls")):
            folhas = pd.read_excel(cam, sheet_name=None, header=None, dtype=object)
        elif nome.lower().endswith(".csv"):
            b = open(cam, "rb").read()
            txt = b.decode("utf-8-sig", "replace")
            sep = max([";", ",", "\t"], key=txt[:5000].count)
            folhas = {"csv": pd.read_csv(io.StringIO(txt), sep=sep, header=None, dtype=object, keep_default_na=False)}
        else:
            continue
        for aba, raw in folhas.items():
            cab_i = None
            for i in range(min(20, len(raw))):
                cels = [norm(x) for x in raw.iloc[i].tolist()]
                if any("LOGRADOURO" in c or c == "RUA" for c in cels) and any("VALOR" in c or c.startswith("VL ") for c in cels):
                    cab_i = i; break
            if cab_i is None:
                info[f"{nome}:{aba}"] = "sem cabeçalho reconhecível"
                continue
            cab = [norm(x) for x in raw.iloc[cab_i].tolist()]

            def col(*pats, evitar=()):
                for j, c in enumerate(cab):
                    if any(p in c for p in pats) and not any(e in c for e in evitar):
                        return j
                return None
            j = {"ano": col("ANO", evitar=("CONSTR",)), "mes": col("MES"), "data": col("DATA"),
                 "bairro": col("BAIRRO", evitar=("CD ",)), "logr": col("LOGRADOURO", "RUA"), "num": col("NUMERO", "NUM"),
                 "compl": col("COMPLEMENTO", "COMPL"), "tipol": col("DS IMOVEL TIPOLOGIA", "TIPOLOGIA", evitar=("COD",)),
                 "uso": col("DESCRICAO", "UTILIZACAO", "USO", evitar=("TIPOLOGIA", "ID ")),
                 "parte": col("PARTE", "PERCENT", "PROPORC", "TRANSFERID"),
                 "valor": col("VL DECLARADO", "VALOR DECLARADO", "VALOR TRANSACOES", "VALOR TRANS", "VALOR", evitar=("M2", "M 2", "METRO")),
                 "valor2": col("VALOR TRANSACOES", "VALOR TRANS"), "area": col("AREA"), "natureza": col("NATUREZA")}
            info[f"{nome}:{aba}"] = {"cabecalho": [str(x) for x in raw.iloc[cab_i].tolist()], "colunas_usadas": {k: (cab[v] if v is not None else None) for k, v in j.items()}, "linhas": int(len(raw) - cab_i - 1)}
            g = lambda row, k: (_dec(row[j[k]]) if j[k] is not None and j[k] < len(row) else None)
            n_ok = 0
            for row in raw.iloc[cab_i + 1:].itertuples(index=False):
                row = list(row)
                valor, area = num_br(g(row, "valor")) or num_br(g(row, "valor2")), num_br(g(row, "area"))
                if not valor or valor < 30000 or not area or area < 10:
                    continue
                parte = num_br(g(row, "parte"))
                if parte is not None and parte < (99.99 if parte > 1.0001 else 0.9999):
                    continue
                nat = norm(g(row, "natureza"))
                if nat and "COMPRA" not in nat:
                    continue
                tip = norm(g(row, "tipol")) + " " + norm(g(row, "uso"))
                tipo = "apartamento" if "APART" in tip else "casa" if "CASA" in tip else None
                if not tipo or ("NAO RESID" in tip):
                    continue
                d = data_iso(g(row, "data"))
                if not d:
                    a, m = num_br(g(row, "ano")), g(row, "mes")
                    mm = num_br(m) or MESES_PT.get(norm(m)) or next((v for k, v in MESES_PT.items() if norm(m).startswith(k[:3])), None)
                    if not a or not mm:
                        continue
                    d = f"{int(a)}-{int(mm):02d}-01"
                if d < ini.isoformat():
                    continue
                compl = g(row, "compl")
                compl = str(compl).strip() if compl is not None and str(compl).strip() not in ("", "nan", "None") else None
                numero = g(row, "num")
                numero = str(int(numero)) if isinstance(numero, (int, float)) and not (isinstance(numero, float) and math.isnan(numero)) else (norm(numero).lstrip("0") or None)
                linhas.append({"data": d, "logradouro": norm_logr(g(row, "logr")), "numero": numero, "complemento": compl,
                               "unidade": norm_unidade(compl), "bairro": norm(g(row, "bairro")), "area": round(area, 2),
                               "valor": round(valor, 2), "tipo": tipo})
                n_ok += 1
            info[f"{nome}:{aba}"]["vendas"] = n_ok
    DIAG["rj"] = {"arquivos": info, "vendas": len(linhas)}
    return linhas


# ── coordenadas (mapa da aba Mercado) ────────────────────────────────────────
# Geocodificação no GitHub Actions (workflow geocodificar.yml) pelo Nominatim/OpenStreetMap, 1 consulta por segundo,
# com cache em geo.json no ramo "itbi". Chave = cidade|logradouro normalizado|número.
NOMES_CIDADE = {"sp": ("São Paulo", "SP"), "rj": ("Rio de Janeiro", "RJ"), "bh": ("Belo Horizonte", "MG")}


def geo_chave(logr, numero, ck=None):
    return f"{ck or ''}|{logr}|{(numero or '').lstrip('0')}"


def cmd_geocodificar(a):
    import requests, time
    cam = os.path.join(a.base, "geo.json")
    geo = json.load(open(cam, encoding="utf-8")) if os.path.exists(cam) else {}
    pend = json.loads(open(a.pendentes, encoding="utf-8").read() if os.path.exists(a.pendentes) else a.pendentes)
    h = {"User-Agent": "leiloes-coletor/1.0 (portal pessoal de analise de imoveis; github.com/igortello/leiloes-coletor)"}
    n_ok = n = 0
    for chave in pend[: a.max]:
        if chave in geo:
            continue
        ck, logr, num = (chave.split("|") + ["", "", ""])[:3]
        cid, uf = NOMES_CIDADE.get(ck, ("", ""))
        q = {"street": f"{num} {logr}".strip(), "city": cid, "state": uf, "country": "Brasil", "format": "json", "limit": 1}
        n += 1
        try:
            r = requests.get("https://nominatim.openstreetmap.org/search", params=q, headers=h, timeout=30)
            js = r.json() if r.status_code == 200 else []
            if not js and num:   # sem o número: ponto da rua
                time.sleep(1.1)
                r = requests.get("https://nominatim.openstreetmap.org/search", params={**q, "street": logr}, headers=h, timeout=30)
                js = r.json() if r.status_code == 200 else []
                prec = "rua"
            else:
                prec = "endereco"
            geo[chave] = [round(float(js[0]["lat"]), 6), round(float(js[0]["lon"]), 6), prec] if js else None
            n_ok += bool(js)
        except Exception as e:  # noqa
            print("falhou", chave, e, flush=True)
        time.sleep(1.1)
    json.dump(geo, open(cam, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"{n} consultas, {n_ok} encontradas; cache com {len(geo)} endereços", flush=True)


def _dist_m(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return round(6371000 * 2 * math.asin(math.sqrt(d)))


# ── comparáveis ──────────────────────────────────────────────────────────────

def _mes(d):
    return int(d[:4]) * 12 + int(d[5:7]) - 1


def _quantil(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    return xs[f] if f == c else xs[f] + (xs[c] - xs[f]) * (k - f)


def indice_temporal(linhas, tipo="apartamento"):
    """Índice mensal da cidade: mediana móvel de 6 meses do R$/m² de apartamentos, normalizada no último mês."""
    por = {}
    for r in linhas:
        if r["tipo"] == tipo and r["area"] and r["valor"]:
            por.setdefault(_mes(r["data"]), []).append(r["valor"] / r["area"])
    if not por:
        return {}, None
    ult = max(m for m, v in por.items() if len(v) >= 30) if any(len(v) >= 30 for v in por.values()) else max(por)
    med = {}
    for m in range(min(por), ult + 1):
        jan = [x for k in range(m - 5, m + 1) for x in por.get(k, [])]
        if len(jan) >= 30:
            med[m] = statistics.median(jan)
    if not med or ult not in med:
        return {}, ult
    return {m: min(1.35, max(0.8, med[ult] / v)) for m, v in med.items()}, ult


def _aparar(vals):
    """Tira valores fora de [Q1 − 1,5·IQR; Q3 + 1,5·IQR]."""
    if len(vals) < 5:
        return vals
    q1, q3 = _quantil([v["m2"] for v in vals], .25), _quantil([v["m2"] for v in vals], .75)
    iqr = q3 - q1
    return [v for v in vals if q1 - 1.5 * iqr <= v["m2"] <= q3 + 1.5 * iqr]


# Área do ITBI × área do anúncio da Caixa. Em SP a área do ITBI é a área construída do IPTU, que inclui a fração
# das áreas comuns e da garagem: bate com a "área total" da Caixa (conferido em 30/11/2026: 92,89 → 93; 99,83 → 100;
# 72,98 → 73). Quando o anúncio só traz a área privativa, a área do IPTU fica ~1,6–2,4× maior (mediana ~1,8).
FATOR_PRIVATIVA = {"sp": 1.8}
# Vendas muito abaixo do valor venal de referência da prefeitura (SP) costumam ser leilões, vendas da Caixa ou
# transações entre partes relacionadas: ficam fora dos comparáveis.
VVR_MIN = 0.55

NIVEIS = (  # nível, mínimo de vendas, janela em meses, tolerância de área
    ("predio", 3, 36, 0.35),
    ("rua", 6, 24, 0.30),
    ("bairro", 12, 18, 0.25),
)


def comparaveis_imovel(imovel, base, indice, ult, area_fator=1.0):
    """imovel: {id, cidade_chave, logradouro, numero, unidade, bairro, area, tipo, matricula}."""
    tipo = imovel.get("tipo") or "apartamento"
    logr, num, bairro = imovel["logradouro"], imovel.get("numero"), imovel.get("bairro")
    # a mesma unidade (venda anterior do próprio imóvel): dá também a área exata na base da prefeitura
    un, mesma = imovel.get("unidade"), []
    for r in base:
        if num and un and r["logradouro"] == logr and r["numero"] == num and r.get("unidade") == un:
            mesma.append(r)
        elif imovel.get("matricula") and imovel.get("cartorio") and r.get("matricula") == imovel["matricula"] and (r.get("cartorio") or "") == imovel["cartorio"]:
            mesma.append(r)
    if mesma and imovel.get("area_estimada"):
        imovel = {**imovel, "area": mesma[-1]["area"], "area_estimada": False, "area_usada": "área da própria unidade no ITBI"}
    area_ref = imovel["area"]
    if not area_ref:
        return {"disponivel": False, "motivo": "imóvel sem área no anúncio"}
    res = {"disponivel": False, "area_ref": area_ref, "area_usada": imovel.get("area_usada"), "area_estimada": bool(imovel.get("area_estimada")), "niveis": {}}
    escolhido = None
    por_nivel = {}
    for nivel, minimo, janela, tol in NIVEIS:
        lim = (ult or 0) - janela
        cand = []
        for r in base:
            if r["tipo"] != tipo or _mes(r["data"]) < lim:
                continue
            if nivel == "predio" and not (num and r["logradouro"] == logr and r["numero"] == num):
                continue
            if nivel == "rua" and not (r["logradouro"] == logr and (not bairro or not r["bairro"] or r["bairro"] == bairro or not num)):
                continue
            if nivel == "bairro" and not (bairro and r["bairro"] == bairro):
                continue
            if abs(r["area"] - area_ref) > (tol + (0.10 if imovel.get("area_estimada") else 0)) * area_ref:
                continue
            if r.get("vvr") and r["valor"] < VVR_MIN * r["vvr"]:
                continue
            f = indice.get(_mes(r["data"]), 1.0)
            cand.append({"data": r["data"][:7], "end": f"{r['logradouro'].title()}, {r['numero'] or 's/n'}", "gk": geo_chave(r["logradouro"], r["numero"]),
                         "compl": r.get("complemento") or None, "area": r["area"], "valor": r["valor"],
                         "m2": r["valor"] / r["area"] * f, "m2_bruto": r["valor"] / r["area"]})
        cand = _aparar(cand)
        por_nivel[nivel] = cand
        if not cand:
            res["niveis"][nivel] = {"n": 0, "mediana_m2": None, "p25_m2": None, "p75_m2": None, "janela_meses": janela, "tolerancia_area": tol}
            continue
        m2s = [c["m2"] for c in cand]
        st = {"n": len(cand), "mediana_m2": round(statistics.median(m2s)), "p25_m2": round(_quantil(m2s, .25)),
              "p75_m2": round(_quantil(m2s, .75)), "janela_meses": janela, "tolerancia_area": tol}
        res["niveis"][nivel] = st
        if escolhido is None and len(cand) >= minimo:
            escolhido = nivel
            cand.sort(key=lambda c: c["data"], reverse=True)
            res["amostra"] = [{k: (round(v) if k in ("valor", "m2") else v) for k, v in c.items() if k != "m2_bruto"} for c in cand[:30]]
    # vizinhança para o mapa: vendas da rua e do bairro fora deste prédio (um ponto por endereço, os mais recentes)
    viz, vistos = [], {f"{logr}|{num}"}
    for nivel in ("rua", "bairro"):
        for c in sorted(por_nivel.get(nivel) or [], key=lambda c: c["data"], reverse=True):
            if c["gk"] in vistos:
                continue
            vistos.add(c["gk"])
            viz.append({k: (round(v) if k in ("valor", "m2") else v) for k, v in c.items() if k != "m2_bruto"})
            if len(viz) >= 20:
                break
        if len(viz) >= 20:
            break
    res["vizinhos"] = viz
    if mesma:
        res["mesma_unidade"] = [{"data": r["data"][:7], "area": r["area"], "valor": round(r["valor"]), "compl": r.get("complemento"),
                                 "valor_corrigido": round(r["valor"] * indice.get(_mes(r["data"]), 1.0))} for r in sorted(mesma, key=lambda r: r["data"])][-3:]
    if escolhido:
        st = res["niveis"][escolhido]
        res.update({"disponivel": True, "nivel": escolhido, "n": st["n"], "mediana_m2": st["mediana_m2"],
                    "p25_m2": st["p25_m2"], "p75_m2": st["p75_m2"],
                    "venda_base": round(st["mediana_m2"] * area_ref, -3), "venda_pessimista": round(st["p25_m2"] * area_ref, -3),
                    "venda_otimista": round(st["p75_m2"] * area_ref, -3)})
    else:
        res["motivo"] = "poucas vendas comparáveis registradas (prédio < 3, rua < 6, bairro < 12)"
    return res


def preparar_imovel(d):
    """Campos do imóvel do portal (dados) -> chave de comparação."""
    uf, cid = (d.get("uf") or "").upper(), norm(d.get("cidade"))
    chave = UF_CIDADE.get((uf, cid))
    end = d.get("endereco") or ""
    logr, numero, compl = separar_endereco(end)
    ap, at = d.get("area_privativa") or None, d.get("area_total") or None
    if ap and ap < 10: ap = None   # anúncios com 0,01 m²
    if at and ap and at < ap: at = None
    f = FATOR_PRIVATIVA.get(chave)
    if f:   # SP: a área do ITBI é a do IPTU (≈ área total)
        area, usada, estimada = (at, "total", False) if at else ((round(ap * f, 1), f"privativa × {f} (estimada)", True) if ap else (None, None, False))
    else:
        area, usada, estimada = (ap, "privativa", False) if ap else ((at, "total", False) if at else (None, None, False))
    return {"cidade_chave": chave, "logradouro": norm_logr(logr), "numero": (numero or "").lstrip("0") or None,
            "unidade": norm_unidade(compl or end), "bairro": norm(d.get("bairro")), "area": area,
            "area_usada": usada, "area_estimada": estimada, "area_anuncio": ap or at,
            "tipo": "casa" if norm(d.get("tipo")).startswith("CASA") else "apartamento",
            "matricula": re.sub(r"\D", "", str(d.get("matricula") or "")).lstrip("0") or None,
            "cartorio": re.sub(r"\D", "", str(d.get("oficio") or "")).lstrip("0") or None}


def cmd_comparaveis(a):
    meta = json.load(open(os.path.join(a.base, "meta.json"), encoding="utf-8"))
    entrada = json.load(open(a.imoveis, encoding="utf-8"))
    imoveis = entrada.get("imoveis", entrada) if isinstance(entrada, dict) else entrada
    bases, saida = {}, {}
    cam_geo = os.path.join(a.base, "geo.json")
    geo = json.load(open(cam_geo, encoding="utf-8")) if os.path.exists(cam_geo) else {}
    pendentes = []
    agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for it in imoveis:
        d = it.get("dados", it)
        iid = str(it.get("id") or d.get("numero_bem"))
        im = preparar_imovel(d)
        ck = im["cidade_chave"]
        cam = os.path.join(a.base, f"{ck}.csv.gz") if ck else None
        if not ck or not os.path.exists(cam):
            saida[iid] = {"disponivel": False, "fonte": None, "calculado_em": agora,
                          "motivo": "cidade sem base pública de vendas (ITBI)" if not ck else f"base de {CIDADES[ck].title()} ainda não carregada"}
            continue
        if ck not in bases:
            linhas = list(ler_base(cam))
            idx, ult = indice_temporal(linhas)
            bases[ck] = (linhas, idx, ult)
        linhas, idx, ult = bases[ck]
        r = comparaveis_imovel(im, linhas, idx, ult)
        mc = meta.get("cidades", {}).get(ck, {})
        r.update({"fonte": mc.get("fonte"), "base_ate": mc.get("ate"), "calculado_em": agora,
                  "area_anuncio": im.get("area_anuncio"), "endereco_busca": f"{im['logradouro'].title()}, {im['numero'] or 's/n'} — {im['bairro'].title()}",
                  "correcao": "R$/m² corrigido pela mediana móvel de 6 meses da cidade (apartamentos) até " + (f"{ult // 12}-{ult % 12 + 1:02d}" if ult else "?")})
        # coordenadas do imóvel e das vendas da amostra (cache geo.json; o que faltar vai para a lista de pendentes)
        gk = geo_chave(im["logradouro"], im["numero"], ck)
        if gk not in geo: pendentes.append(gk)
        r["geo"] = geo.get(gk)
        for c in (r.get("amostra") or []) + (r.get("vizinhos") or []):
            k = f"{ck}{c.pop('gk')}"
            if k not in geo: pendentes.append(k)
            c["geo"] = geo.get(k)
            if r["geo"] and c["geo"]:
                c["dist_m"] = _dist_m(r["geo"], c["geo"])
        saida[iid] = r
    if a.pendentes:
        vistos = []
        [vistos.append(k) for k in pendentes if k not in vistos]
        json.dump(vistos, open(a.pendentes, "w", encoding="utf-8"), ensure_ascii=False)
        print(f"{len(vistos)} endereços sem coordenadas", flush=True)
    chaves = ("disponivel", "motivo", "fonte", "base_ate", "calculado_em", "nivel", "n", "mediana_m2", "p25_m2", "p75_m2",
              "venda_base", "venda_pessimista", "venda_otimista", "area_ref", "area_usada", "area_estimada", "area_anuncio",
              "endereco_busca", "correcao", "niveis", "amostra", "vizinhos", "mesma_unidade", "geo")
    saida = {k: {c: v.get(c) for c in chaves} for k, v in saida.items()}
    json.dump(saida, open(a.saida, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    ok = sum(1 for v in saida.values() if v.get("disponivel"))
    print(f"{len(saida)} imóveis; {ok} com comparáveis ITBI", flush=True)


FONTES_TXT = {"sp": "Prefeitura de São Paulo — Secretaria da Fazenda, guias de ITBI pagas",
              "bh": "Prefeitura de Belo Horizonte — dados abertos, relatórios de ITBI (valor declarado quando publicado; senão a base de cálculo, que é o maior entre o declarado e a avaliação da prefeitura)",
              "rj": "Prefeitura do Rio de Janeiro — Secretaria de Fazenda, transações de ITBI (planilhas enviadas pelo usuário)"}


def _gravar_cidade(ck, linhas, saida, meta):
    ant = (meta.get("cidades") or {}).get(ck) or {}
    if ant.get("linhas") and len(linhas) < 0.7 * ant["linhas"] and ck != "rj":
        raise RuntimeError(f"a nova base tem {len(linhas)} vendas, menos de 70% da anterior ({ant['linhas']}): fonte instável, base anterior mantida")
    for r in linhas:
        r.pop("fracao", None)
    linhas.sort(key=lambda r: r["data"])
    escrever(linhas, os.path.join(saida, f"{ck}.csv.gz"))
    meta.setdefault("cidades", {})[ck] = {"fonte": FONTES_TXT[ck], "linhas": len(linhas),
                                          "de": linhas[0]["data"][:7] if linhas else None, "ate": linhas[-1]["data"][:7] if linhas else None,
                                          "atualizado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                          "aptos": sum(1 for r in linhas if r["tipo"] == "apartamento")}


def cmd_construir(a):
    os.makedirs(a.saida, exist_ok=True)
    mp = os.path.join(a.saida, "meta.json")
    meta = json.load(open(mp, encoding="utf-8")) if os.path.exists(mp) else {}
    erros = {}
    for ck in [c.strip() for c in a.cidades.split(",") if c.strip()]:
        try:
            if ck == "rj" and not a.rj_dir:
                raise RuntimeError("o Rio só entra pelas planilhas enviadas no portal (--rj-dir)")
            linhas = construir_sp(a.meses) if ck == "sp" else construir_bh(a.meses) if ck == "bh" else construir_rj(a.rj_dir, a.meses)
            if not linhas:
                raise RuntimeError("nenhuma venda lida")
            _gravar_cidade(ck, linhas, a.saida, meta)
            print(ck, meta["cidades"][ck], flush=True)
        except Exception as e:  # noqa: uma cidade não derruba as outras
            import traceback
            erros[ck] = str(e)[:500]
            DIAG.setdefault(ck, {})["traceback"] = traceback.format_exc()[-3000:]
            print("falhou", ck, e, flush=True)
    meta["gerado_em"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    meta["erros"] = erros
    json.dump(meta, open(mp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(DIAG, open(os.path.join(a.saida, "diag.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
    if erros and len(erros) == len(a.cidades.split(",")):
        sys.exit("nenhuma cidade construída: " + json.dumps(erros, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser()
    s = p.add_subparsers(dest="cmd", required=True)
    c = s.add_parser("construir"); c.add_argument("--cidades", default="sp,bh"); c.add_argument("--saida", default="base")
    c.add_argument("--meses", type=int, default=36); c.add_argument("--rj-dir", default=None)
    r = s.add_parser("rj"); r.add_argument("--entrada", required=True); r.add_argument("--saida", default="base"); r.add_argument("--meses", type=int, default=36)
    k = s.add_parser("comparaveis"); k.add_argument("--base", default="base"); k.add_argument("--imoveis", required=True); k.add_argument("--saida", default="mercado.json")
    k.add_argument("--pendentes", default=None, help="grava aqui a lista de endereços sem coordenadas")
    g = s.add_parser("geocodificar"); g.add_argument("--base", default="base"); g.add_argument("--pendentes", required=True, help="arquivo ou JSON com a lista de chaves"); g.add_argument("--max", type=int, default=900)
    a = p.parse_args()
    if a.cmd == "construir":
        cmd_construir(a)
    elif a.cmd == "rj":
        a.cidades, a.rj_dir = "rj", a.entrada
        cmd_construir(a)
    elif a.cmd == "geocodificar":
        cmd_geocodificar(a)
    else:
        cmd_comparaveis(a)


if __name__ == "__main__":
    main()
