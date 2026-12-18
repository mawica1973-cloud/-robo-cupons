"""Radar Granpalatto: robô de avisos com dados públicos (roda de hora em hora no GitHub).
Clima x vendas, Macro Brasil, Investimentos, Insumos e Concorrentes.
Grava docs/avisos/dados.json (o app lê) e manda aviso pelo sininho do app.
Nenhum dado da Granpalatto (Protheus, clientes) entra aqui."""
import csv
import html as htmlmod
import xml.etree.ElementTree as ET
from urllib.parse import quote
import io
import json
import os
import re
from datetime import datetime, timedelta, timezone

import requests

PASTA = os.path.dirname(os.path.abspath(__file__))
ARQ_ESTADO = os.path.join(PASTA, "estado_radar.json")
ARQ_DADOS = os.path.join(PASTA, "docs", "avisos", "dados.json")
TOKEN = os.environ.get("TELEGRAM_TOKEN", "")  # só semente da chave dos avisos
TOPICO = "radar-granpalatto-avisos-c41e8b2d97a5"
BR = timezone(timedelta(hours=-3))
AGORA = datetime.now(BR)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36", "Accept-Language": "pt-BR,pt;q=0.9"}

# ---- gatilhos (podem ser trocados aqui) ----
QUENTE, FRIO, DIAS_MIN = 32.0, 22.0, 3        # semana quente: 3+ dias com máxima >= 32 °C
DOLAR_VAR = 1.5                               # % desde o último aviso
TESOURO_VAR = 0.10                            # pontos percentuais desde o último aviso
INSUMO_VAR = 3.0                              # % desde o último aviso
CIDADES = [("Bebedouro", -20.949, -48.479), ("Ribeirão Preto", -21.177, -47.810)]
CONCORRENTES = []  # [("Nome", "https://site")] — aguardando a lista do Marcelo

LOG = []


def log(*a):
    print(*a)
    LOG.append(" ".join(str(x) for x in a))


def get(url, **kw):
    r = requests.get(url, headers=UA, timeout=40, **kw)
    r.raise_for_status()
    return r


def num(s):
    return float(str(s).replace(".", "").replace(",", ".")) if "," in str(s) else float(s)


def br(v, casas=2):
    return f"{v:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def sgs(codigo, dias=60):
    ini = (AGORA - timedelta(days=dias)).strftime("%d/%m/%Y")
    dados = get(f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{codigo}/dados?formato=json&dataInicial={ini}").json()
    return [(d["data"], float(d["valor"])) for d in dados]


# ---------------- 1. Clima x vendas ----------------
def clima():
    cidades = []
    for nome, lat, lon in CIDADES:
        d = get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": lat, "longitude": lon, "daily": "temperature_2m_max,precipitation_probability_max",
            "timezone": "America/Sao_Paulo", "forecast_days": 7}).json()["daily"]
        dias = [{"dia": datetime.strptime(t, "%Y-%m-%d").strftime("%d/%m"), "max": round(m), "chuva": c}
                for t, m, c in zip(d["time"], d["temperature_2m_max"], d["precipitation_probability_max"])]
        q = sum(1 for x in dias if x["max"] >= QUENTE)
        f = sum(1 for x in dias if x["max"] <= FRIO)
        cidades.append({"nome": nome, "dias": dias, "quentes": q, "frios": f})
    q = max(c["quentes"] for c in cidades)
    f = max(c["frios"] for c in cidades)
    if q >= DIAS_MIN:
        status, frase = "quente", f"Semana quente: {q} dias com máxima de {int(QUENTE)} °C ou mais. Reforçar estoque."
    elif f >= DIAS_MIN:
        status, frase = "frio", f"Semana fria: {f} dias com máxima até {int(FRIO)} °C. Segurar produção."
    else:
        status, frase = "normal", "Semana sem calor forte nem frio. Estoque normal."
    return {"status": status, "frase": frase, "cidades": cidades}


# ---------------- 2. Macro Brasil ----------------
def focus(indicador, ano):
    url = ("https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/ExpectativasMercadoAnuais"
           f"?$top=1&$filter=Indicador%20eq%20'{indicador}'%20and%20DataReferencia%20eq%20'{ano}'"
           "%20and%20baseCalculo%20eq%200&$orderby=Data%20desc&$format=json&$select=Data,Mediana")
    v = get(url).json()["value"][0]
    return v["Mediana"], datetime.strptime(v["Data"], "%Y-%m-%d").strftime("%d/%m/%Y")


def macro():
    selic = sgs(432, 1500)
    ipca = sgs(13522, 420)
    dolar = sgs(1, 45)
    ano = AGORA.year + 1
    f_ipca, f_data = focus("IPCA", ano)
    f_selic, _ = focus("Selic", ano)
    try:
        f_cambio, _ = focus("Câmbio", ano)
    except Exception as e:
        log("Focus câmbio falhou —", str(e)[:100])
        f_cambio = None
    mudou = [d for d, v in selic if v != selic[-1][1]]
    return {
        "selic": {"valor": selic[-1][1], "desde": next((d for d, v in reversed(selic) if v != selic[-1][1]), selic[0][0])},
        "ipca12m": {"valor": ipca[-1][1], "mes": ipca[-1][0][3:], "serie": [v for _, v in ipca]},
        "dolar": {"valor": dolar[-1][1], "data": dolar[-1][0], "serie": [v for _, v in dolar[-22:]],
                  "datas": [d[:5] for d, _ in dolar[-22:]]},
        "focus": {"ano": ano, "ipca": f_ipca, "selic": f_selic, "cambio": f_cambio, "data": f_data},
        "_mudancas_selic": len(mudou),
    }


# ---------------- 3. Investimentos (Tesouro Direto) ----------------
def tesouro():
    url = ("https://www.tesourotransparente.gov.br/ckan/dataset/df56aa42-484a-4a59-8184-7676580c81e3/"
           "resource/796d2059-14e9-44e3-80c9-2d9e30b405c1/download/PrecoTaxaTesouroDireto.csv")
    txt = get(url).content.decode("latin-1")
    linhas = list(csv.DictReader(io.StringIO(txt), delimiter=";"))
    data = lambda s: datetime.strptime(s, "%d/%m/%Y")
    ultima = max(data(l["Data Base"]) for l in linhas)
    hoje = [l for l in linhas if data(l["Data Base"]) == ultima and num(l["Taxa Compra Manha"] or "0") > 0]
    titulos = []
    for tipo, nome in (("Tesouro IPCA+", "IPCA+"), ("Tesouro Prefixado", "Prefixado"), ("Tesouro Selic", "Selic")):
        cand = [l for l in hoje if l["Tipo Titulo"] == tipo]
        if not cand:
            continue
        l = max(cand, key=lambda x: data(x["Data Vencimento"])) if tipo != "Tesouro Selic" else \
            min(cand, key=lambda x: data(x["Data Vencimento"]))
        venc = data(l["Data Vencimento"]).year
        hist = sorted(((data(x["Data Base"]), num(x["Taxa Compra Manha"])) for x in linhas
                       if x["Tipo Titulo"] == tipo and x["Data Vencimento"] == l["Data Vencimento"]
                       and data(x["Data Base"]) >= ultima - timedelta(days=45)))
        titulos.append({"id": f"{nome} {venc}", "taxa": num(l["Taxa Compra Manha"]),
                        "pu": num(l["PU Compra Manha"]), "serie": [v for _, v in hist][-22:]})
    return {"data": ultima.strftime("%d/%m/%Y"), "titulos": titulos}


# ---------------- 4. Insumos do sorvete ----------------
MESES = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6, "jul": 7, "ago": 8, "set": 9,
         "out": 10, "nov": 11, "dez": 12}
ESTAVEL = 3.0  # % — dentro de ±3% a estimativa é "estável"


def cepea(pagina):
    html = get(f"https://www.cepea.esalq.usp.br/br/indicador/{pagina}.aspx").text
    linhas = re.findall(r"<tr[^>]*>\s*<td[^>]*>([\d/]+)</td>\s*<td[^>]*>([\d.,]+)</td>", html)
    if not linhas:
        raise ValueError("tabela não encontrada")
    return [(d, num(v)) for d, v in linhas[:15]]


def yahoo(simbolo, faixa="3mo"):
    r = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{simbolo}?range={faixa}&interval=1d").json()
    res = r["chart"]["result"][0]
    pares = [(datetime.fromtimestamp(t, BR).strftime("%d/%m"), c)
             for t, c in zip(res.get("timestamp", []), res["indicators"]["quote"][0]["close"]) if c]
    if not pares:
        raise ValueError("sem cotação")
    return pares


def curva(raiz, bolsa, meses_contrato):
    """Contrato futuro com vencimento ~12 meses à frente (o que o mercado já precifica)."""
    alvo = AGORA.year * 12 + AGORA.month - 1 + 12
    candidatos = []
    for ano in (AGORA.year + 1, AGORA.year + 2):
        for letra, mes in meses_contrato:
            n = ano * 12 + mes - 1
            if n >= alvo:
                candidatos.append((n, f"{raiz}{letra}{str(ano)[2:]}.{bolsa}", f"{mes:02d}/{ano}"))
    for _, simb, venc in sorted(candidatos)[:3]:
        try:
            return yahoo(simb, "5d")[-1][1], venc
        except Exception as e:
            log(f"Contrato {simb} sem cotação —", str(e)[:80])
    raise ValueError("nenhum contrato futuro respondeu")


def var(a, b):
    return (b - a) / a * 100


def leite_cepea():
    html = get("https://www.cepea.esalq.usp.br/br/indicador/leite.aspx").text
    tab = re.search(r'id="imagenet-indicador1".*?</table>', html, re.S)
    linhas = re.findall(r"<td>\s*([a-z]{3}/\d{2})\s*</td>\s*<td>\s*([A-Z]+)\s*</td>\s*<td>\s*([\d.,]+)\s*</td>",
                        tab.group(0) if tab else "")
    brasil = [(d, num(v)) for d, uf, v in linhas if uf == "BRASIL"]
    if not brasil:
        raise ValueError("linha BRASIL não encontrada")
    return brasil


# id, nome, nacional (função, unidade, fonte), internacional (símbolo, raiz, bolsa, meses, conversão p/ US$/t, unidade)
INSUMOS = [
    {"id": "soja", "nome": "Soja", "icone": "ti-plant-2",
     "nac": (lambda: cepea("soja"), "R$/saca 60 kg, Paranaguá", "CEPEA"),
     "int": ("ZS=F", "ZS", "CBT", [("F", 1), ("H", 3), ("K", 5), ("N", 7), ("Q", 8), ("U", 9), ("X", 11)],
             lambda c: c / 100 * 36.7437, "US$ cents/bushel", "Bolsa de Chicago (CBOT)")},
    {"id": "acucar", "nome": "Açúcar", "icone": "ti-cube",
     "nac": (lambda: cepea("acucar"), "R$/saca 50 kg, cristal SP", "CEPEA"),
     "int": ("SB=F", "SB", "NYB", [("H", 3), ("K", 5), ("N", 7), ("V", 10)],
             lambda c: c / 100 * 2204.62, "US$ cents/libra-peso", "Bolsa de Nova York (ICE nº 11)")},
    {"id": "cacau", "nome": "Cacau", "icone": "ti-candy",
     "nac": None,  # CEPEA não cobre cacau; sites de cotação da Bahia divergem entre si -> usa a paridade
     "int": ("CC=F", "CC", "NYB", [("H", 3), ("K", 5), ("N", 7), ("U", 9), ("Z", 12)],
             lambda c: c, "US$/tonelada", "Bolsa de Nova York (ICE)")},
    {"id": "leite", "nome": "Leite", "icone": "ti-milk",
     "nac": (leite_cepea, "R$/litro ao produtor, média Brasil", "CEPEA"), "int": None},
]


PALAVRAS = {"soja": ("soja",), "acucar": ("açúcar", "acucar"), "cacau": ("cacau",), "leite": ("leite", "lácteo")}
BUSCAS = {"soja": "soja preço Chicago", "acucar": "açúcar preço bolsa Nova York", "cacau": "cacau preço bolsa",
          "leite": "preço do leite ao produtor"}


def noticias(chave, n=4):
    """Manchetes da última semana no Google Notícias (só título, fonte, data e link), só as que citam o insumo no título."""
    url = ("https://news.google.com/rss/search?q=" + quote(BUSCAS[chave] + " when:7d") +
           "&hl=pt-BR&gl=BR&ceid=BR:pt-419")
    raiz = ET.fromstring(get(url).content)
    saida = []
    for item in raiz.iter("item"):
        titulo = htmlmod.unescape(item.findtext("title") or "")
        fonte = item.findtext("source") or ""
        if fonte and titulo.endswith(" - " + fonte):
            titulo = titulo[: -len(fonte) - 3]
        try:
            quando = datetime.strptime(item.findtext("pubDate"), "%a, %d %b %Y %H:%M:%S %Z").replace(
                tzinfo=timezone.utc).astimezone(BR)
        except Exception:
            quando = None
        saida.append({"titulo": titulo.strip(), "fonte": fonte, "link": item.findtext("link") or "",
                      "quando": quando.strftime("%d/%m") if quando else "", "_t": quando.timestamp() if quando else 0})
    mercado = ("preço", "preco", "bolsa", "alta", "queda", "sobe", "cai", "cotaç", "estoque", "safra", "chicago",
               "nova york", "londres", "mercado", "custo", "exporta", "importa")
    saida.sort(key=lambda x: (not any(p in x["titulo"].lower() for p in mercado), -x["_t"]))
    vistos, final = set(), []
    for x in saida:
        k = x["titulo"].lower()[:60]
        if not any(p in x["titulo"].lower() for p in PALAVRAS[chave]):
            continue
        if k not in vistos:
            vistos.add(k)
            x.pop("_t")
            final.append(x)
    return final[:n]


def insumos(macro_d):
    dolar = macro_d["dolar"]["valor"] if macro_d else None
    dolar_fut = macro_d["focus"].get("cambio") if macro_d else None
    d_dolar = var(dolar, dolar_fut) if dolar and dolar_fut else None
    saida = []
    for cfg in INSUMOS:
        it = {"id": cfg["id"], "nome": cfg["nome"], "icone": cfg["icone"]}
        if cfg["nac"] is None:
            it["nac"] = {"ok": False, "semfonte": True, "fonte": "sem fonte oficial no Brasil", "unidade": ""}
        else:
          f, unid, fonte = cfg["nac"]
          try:
            s = f()
            it["nac"] = {"valor": s[0][1], "data": s[0][0], "unidade": unid, "fonte": fonte,
                         "serie": [v for _, v in reversed(s)], "ok": True}
          except Exception as e:
            log(f"Insumo {cfg['nome']} nacional: sem leitura —", str(e)[:150])
            it["nac"] = {"ok": False, "fonte": fonte, "unidade": unid}
        if cfg["int"]:
            simb, raiz, bolsa, meses, conv, iunid, ifonte = cfg["int"]
            try:
                p = yahoo(simb)
                atual = p[-1][1]
                it["int"] = {"valor": atual, "data": p[-1][0], "unidade": iunid, "fonte": ifonte, "ok": True,
                             "serie": [v for _, v in p][-60:], "datas": [d for d, _ in p][-60:],
                             "var30": var(p[-22][1], atual) if len(p) > 22 else None,
                             "var1": var(p[-2][1], atual) if len(p) > 1 else None}
                if dolar:
                    it["paridade"] = conv(atual) * dolar / 1000  # R$/kg
                try:
                    fut, venc = curva(raiz, bolsa, meses)
                    d_curva = var(atual, fut)
                    total = ((1 + d_curva / 100) * (1 + (d_dolar or 0) / 100) - 1) * 100
                    it["prev"] = {"pct": total, "curva": d_curva, "dolar": d_dolar, "venc": venc,
                                  "metodo": "contrato futuro de " + venc + " × dólar esperado no Focus"}
                except Exception as e:
                    log(f"Insumo {cfg['nome']}: sem curva futura —", str(e)[:120])
                    if it["int"]["var30"] is not None:
                        it["prev"] = {"pct": it["int"]["var30"], "metodo": "só a tendência dos últimos 30 dias (sem contrato futuro)"}
            except Exception as e:
                log(f"Insumo {cfg['nome']} internacional: sem leitura —", str(e)[:150])
                it["int"] = {"ok": False, "fonte": ifonte, "unidade": iunid}
        elif it["nac"]["ok"] and len(it["nac"]["serie"]) >= 2:
            sr = it["nac"]["serie"]
            it["prev"] = {"pct": var(sr[-2], sr[-1]), "metodo": "só a variação do último mês (o leite não tem bolsa)"}
        try:
            it["noticias"] = noticias(cfg["id"])
        except Exception as e:
            log(f"Notícias de {cfg['nome']}: falhou —", str(e)[:120])
            it["noticias"] = []
        if "prev" in it:
            p = it["prev"]["pct"]
            it["prev"]["direcao"] = "sobe" if p > ESTAVEL else "cai" if p < -ESTAVEL else "estavel"
        saida.append(it)
    return saida


# ---------------- 5. Concorrentes ----------------
def concorrentes(estado):
    vistos = estado.setdefault("concorrentes", {})
    saida = []
    for nome, url in CONCORRENTES:
        try:
            html = get(url).text
            titulos = [re.sub(r"<[^>]+>|\s+", " ", t).strip() for t in re.findall(r"<h[123][^>]*>(.*?)</h[123]>", html, re.S)]
            titulos = [t for t in titulos if len(t) > 3][:30]
            novos = [t for t in titulos if t not in vistos.get(nome, [])] if nome in vistos else []
            vistos[nome] = titulos
            saida.append({"nome": nome, "url": url, "ok": True, "novidades": novos[:5]})
        except Exception as e:
            saida.append({"nome": nome, "url": url, "ok": False, "erro": "sem leitura"})
    return saida


# ---------------- avisos (sininho) ----------------
def receber_inscricoes(estado):
    from avisos import SERVIDORES_PUSH
    r = get(f"https://ntfy.sh/{TOPICO}/json?poll=1&since=all")
    subs = estado.setdefault("avisos_app", [])
    for linha in r.text.splitlines():
        try:
            texto = json.loads(linha).get("message", "")
            sub = json.loads(texto[texto.index("{"):])
            host = sub["endpoint"].split("/")[2]
            assert sub["endpoint"].startswith("https://") and sub["keys"]["p256dh"]
            assert any(host == s or host.endswith("." + s) for s in SERVIDORES_PUSH)
        except Exception:
            continue
        if all(s["endpoint"] != sub["endpoint"] for s in subs):
            subs.append(sub)
            avisar(estado, "✅ Radar ligado", "O Radar Granpalatto já consegue te avisar.", registrar=False)


def avisar(estado, titulo, corpo, registrar=True):
    log("AVISO:", titulo, "|", corpo)
    if registrar:
        h = estado.setdefault("historico", [])
        h.insert(0, {"quando": AGORA.strftime("%d/%m %H:%M"), "titulo": titulo, "texto": corpo})
        del h[40:]
    if TOKEN and estado.get("avisos_app"):
        import avisos
        avisos.enviar(TOKEN, estado, titulo, corpo, "./")


def comparar(estado, primeira, clima_d, macro_d, tes_d, ins_d, conc_d):
    ult = estado.setdefault("ultimo", {})

    def mudou(chave, valor, limite=None, pct=False):
        antigo = ult.get(chave)
        ult.setdefault(chave, valor)
        if antigo is None or primeira:
            ult[chave] = valor
            return None
        if limite is None:
            dif = valor != antigo
        else:
            dif = abs((valor - antigo) / antigo * 100 if pct else valor - antigo) >= limite
        if dif:
            ult[chave] = valor
            return antigo
        return None

    if clima_d:
        if mudou("clima", clima_d["status"]) is not None and clima_d["status"] != "normal":
            avisar(estado, "🌡️ " + ("Semana quente" if clima_d["status"] == "quente" else "Semana fria"),
                   clima_d["frase"])
    if macro_d:
        a = mudou("selic", macro_d["selic"]["valor"])
        if a is not None:
            avisar(estado, "📈 Selic mudou", f"De {br(a)}% para {br(macro_d['selic']['valor'])}% ao ano.")
        a = mudou("ipca", macro_d["ipca12m"]["valor"])
        if a is not None:
            avisar(estado, "📈 IPCA novo", f"Inflação de 12 meses: {br(macro_d['ipca12m']['valor'])}% (antes {br(a)}%).")
        a = mudou("dolar", macro_d["dolar"]["valor"], DOLAR_VAR, pct=True)
        if a is not None:
            v = macro_d["dolar"]["valor"]
            avisar(estado, "💵 Dólar " + ("subiu" if v > a else "caiu"),
                   f"R$ {br(v, 4)} (antes R$ {br(a, 4)}, {br((v - a) / a * 100, 1)}%).")
        a = mudou("focus_ipca", macro_d["focus"]["ipca"])
        if a is not None:
            avisar(estado, "📈 Focus mudou",
                   f"IPCA esperado para {macro_d['focus']['ano']}: {br(macro_d['focus']['ipca'])}% (antes {br(a)}%).")
    if tes_d:
        for t in tes_d["titulos"]:
            a = mudou("td " + t["id"], t["taxa"], TESOURO_VAR)
            if a is not None:
                avisar(estado, f"💰 Tesouro {t['id']}", f"Taxa {br(t['taxa'])}% (antes {br(a)}%).")
    for i in ins_d or []:
        n = i.get("nac", {})
        if n.get("ok"):
            a = mudou("ins " + i["nome"], n["valor"], INSUMO_VAR, pct=True)
            if a is not None:
                avisar(estado, f"🥛 {i['nome']} " + ("subiu" if n["valor"] > a else "caiu"),
                       f"{br(n['valor'])} {n['unidade']} (antes {br(a)}, {br(var(a, n['valor']), 1)}%).")
        if i.get("prev"):
            a = mudou("prev " + i["nome"], i["prev"]["direcao"])
            if a is not None:
                txt = {"sobe": "deve subir", "cai": "deve cair", "estavel": "deve ficar estável"}[i["prev"]["direcao"]]
                avisar(estado, f"📊 {i['nome']}: estimativa mudou",
                       f"{i['nome']} {txt} ({br(i['prev']['pct'], 1)}%). Antes: {a}. Estimativa, não é certeza.")
    for c in conc_d or []:
        if c.get("novidades"):
            avisar(estado, f"🔍 Novidade: {c['nome']}", " · ".join(c["novidades"])[:180])


def tentar(nome, f, *a):
    try:
        r = f(*a)
        log(f"{nome}: ok")
        return r
    except Exception as e:
        log(f"{nome}: falhou —", type(e).__name__, str(e)[:200])
        return None


def main():
    estado = {}
    if os.path.exists(ARQ_ESTADO):
        with open(ARQ_ESTADO) as f:
            estado = json.load(f)
    primeira = not estado.get("ultimo")
    if TOKEN:
        import avisos
        avisos.publicar_chave(TOKEN)
        tentar("Inscrições do sininho", receber_inscricoes, estado)
    c = tentar("Clima", clima)
    m = tentar("Macro", macro)
    t = tentar("Tesouro", tesouro)
    i = tentar("Insumos", insumos, m)
    k = tentar("Concorrentes", concorrentes, estado)
    anteriores = {}
    if os.path.exists(ARQ_DADOS):
        with open(ARQ_DADOS) as f:
            anteriores = json.load(f)
    comparar(estado, primeira, c, m, t, i, k)
    if os.environ.get("TESTE") == "sim":
        avisar(estado, "🧪 Teste do Radar", "Os avisos do Radar Granpalatto estão funcionando.", registrar=False)
    if m:
        m.pop("_mudancas_selic", None)
    dados = {
        "atualizado": AGORA.strftime("%d/%m/%Y %H:%M"),
        "clima": c if c is not None else anteriores.get("clima"),
        "macro": m if m is not None else anteriores.get("macro"),
        "tesouro": t if t is not None else anteriores.get("tesouro"),
        "insumos": i if i is not None else anteriores.get("insumos"),
        "concorrentes": k if k is not None else anteriores.get("concorrentes", []),
        "falhas": [x for x, v in (("Clima", c), ("Macro", m), ("Tesouro", t), ("Insumos", i)) if v is None],
        "gatilhos": {"quente": QUENTE, "frio": FRIO, "dias": DIAS_MIN, "dolar": DOLAR_VAR,
                     "tesouro": TESOURO_VAR, "insumo": INSUMO_VAR},
        "historico": estado.get("historico", []),
        "inscritos": len(estado.get("avisos_app", [])),
    }
    os.makedirs(os.path.dirname(ARQ_DADOS), exist_ok=True)
    with open(ARQ_DADOS, "w") as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    with open(ARQ_ESTADO, "w") as f:
        json.dump(estado, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
