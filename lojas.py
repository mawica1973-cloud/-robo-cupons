"""Pesquisa direta nas lojas (Kabum, Mercado Livre, Amazon) para os alertas de preço.
Cada função devolve ofertas no mesmo formato dos posts dos canais."""
import json
import re
import time
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept-Language": "pt-BR,pt;q=0.9"}


def _brl(v):
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _oferta(loja, ident, nome, preco, link, img=""):
    return {"id": f"{loja.lower().replace(' ', '')}/{ident}", "canal": f"Busca direta {loja}",
            "loja": loja, "link": link, "cupom": "", "img": img,
            "quando": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
            "texto": f"{nome}\nPor: R$ {_brl(preco)}"}


def kabum(termo):
    r = requests.get(f"https://www.kabum.com.br/busca/{quote(termo.replace(' ', '-'))}",
                     headers=UA, timeout=30)
    r.raise_for_status()
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        raise RuntimeError("página sem dados (bloqueio?)")
    dados = json.loads(m.group(1))["props"]["pageProps"]["data"]["catalogServer"]["data"]
    saida = []
    for p in dados:
        if not p.get("available"):
            continue
        preco = p.get("priceWithDiscount") or p.get("price")
        if not preco:
            continue
        link = f"https://www.kabum.com.br/produto/{p['code']}/{p.get('friendlyName', '')}"
        img = (p.get("images") or [""])[0]
        saida.append(_oferta("Kabum", p["code"], p["name"], float(preco), link, img))
    return saida


def mercadolivre(termo):
    # 1º tenta a API pública do Mercado Livre
    api = requests.get("https://api.mercadolibre.com/sites/MLB/search",
                       params={"q": termo, "limit": 50}, headers=UA, timeout=30)
    if api.ok:
        saida = []
        for p in api.json().get("results", []):
            saida.append(_oferta("Mercado Livre", p["id"], p["title"], float(p["price"]),
                                 p.get("permalink", ""), p.get("thumbnail", "")))
        return saida
    print(f"  (API do Mercado Livre respondeu {api.status_code}; tentando a página)")
    r = requests.get(f"https://lista.mercadolivre.com.br/{quote(termo.replace(' ', '-'))}_NoIndex_True",
                     headers=UA, timeout=30)
    r.raise_for_status()
    sopa = BeautifulSoup(r.text, "html.parser")
    saida = []
    for item in sopa.select("li.ui-search-layout__item, div.poly-card"):
        a = item.select_one("a.poly-component__title, h2 a, a.ui-search-link")
        preco_el = item.select_one(".poly-price__current .andes-money-amount__fraction")
        if not a or not preco_el:
            continue
        cent = item.select_one(".poly-price__current .andes-money-amount__cents")
        preco = float(preco_el.get_text().replace(".", "") + "." + (cent.get_text() if cent else "00"))
        link = a.get("href", "").split("#")[0]
        ident = re.search(r"MLB-?\d+", link)
        img = item.select_one("img")
        img = (img.get("data-src") or img.get("src") or "") if img else ""
        saida.append(_oferta("Mercado Livre", ident.group(0) if ident else link[-40:],
                             a.get_text(" ", strip=True), preco, link, img))
    if not saida and "captcha" in r.text.lower():
        raise RuntimeError("bloqueado por captcha")
    return saida


def amazon(termo):
    r = requests.get(f"https://www.amazon.com.br/s?k={quote(termo)}", headers=UA, timeout=30)
    r.raise_for_status()
    sopa = BeautifulSoup(r.text, "html.parser")
    saida = []
    for item in sopa.select('div[data-component-type="s-search-result"]'):
        asin = item.get("data-asin")
        nome = item.select_one("h2")
        preco_el = item.select_one("span.a-price > span.a-offscreen")
        if not asin or not nome or not preco_el:
            continue
        valor = re.sub(r"[^\d,]", "", preco_el.get_text()).replace(",", ".")
        try:
            preco = float(valor)
        except ValueError:
            continue
        img = item.select_one("img.s-image")
        saida.append(_oferta("Amazon", asin, nome.get_text(" ", strip=True), preco,
                             f"https://www.amazon.com.br/dp/{asin}", img.get("src", "") if img else ""))
    if not saida and ("captcha" in r.text.lower() or "robot" in r.text.lower()):
        raise RuntimeError("bloqueado por captcha")
    return saida


LOJAS = {"Kabum": kabum, "Mercado Livre": mercadolivre, "Amazon": amazon}


def buscar(termos):
    ofertas, relatorio = [], []
    for nome, func in LOJAS.items():
        for termo in termos:
            try:
                achou = func(termo)
                ofertas += achou
                relatorio.append(f"{nome} '{termo}': {len(achou)} produtos")
            except Exception as e:
                relatorio.append(f"{nome} '{termo}': FALHOU ({e})")
            time.sleep(2)
    return ofertas, relatorio
