"""Robô de cupons: lê canais públicos do Telegram, separa ofertas do
Mercado Livre, Amazon, Shopee e Kabum, põe no app Meus Cupons e avisa pelo sininho do app
(o envio para o chat do Telegram foi desligado em 17/12/2026).
Roda sozinho no GitHub Actions; não usa o Claude."""
import json
import os
import re
import time
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

PASTA = os.path.dirname(os.path.abspath(__file__))
ARQ_CANAIS = os.path.join(PASTA, "canais.txt")
ARQ_ESTADO = os.path.join(PASTA, "estado.json")
ARQ_APP = os.path.join(PASTA, "docs", "ofertas.json")
ARQ_ALERTAS = os.path.join(PASTA, "alertas.json")
RE_PRECO = re.compile(r"R\$\s?(\d[\d.]*(?:,\d{2})?)")


def preco_de(texto):
    """Preço final do post: o 'Por' se houver; senão o menor valor em R$."""
    num = lambda v: float(v.replace(".", "").replace(",", "."))
    m = re.search(r"por[:\s]*R\$\s?(\d[\d.]*(?:,\d{2})?)", texto, re.I)
    if m:
        return num(m.group(1))
    valores = [num(v) for v in RE_PRECO.findall(texto)]
    valores = [v for v in valores if v >= 50]  # ignora "R$ 20 OFF" e parecidos
    return min(valores) if valores else None


def qual_alerta(texto_original, cfg):
    """Devolve (alerta, preço) se o post é mesmo a placa do alerta; senão (None, preço)."""
    texto = texto_original.lower()
    if cfg.get("ignorar") and re.search(cfg["ignorar"], texto):
        return None, None
    preco = preco_de(texto_original)
    if preco is None:
        return None, None
    for a in cfg["alertas"]:
        if all(re.search(r, texto) for r in a["precisa"]) and a.get("min", 0) <= preco <= a["max"]:
            return a, preco
    return None, preco


def checar_alertas(posts, estado):
    if not os.path.exists(ARQ_ALERTAS):
        return
    with open(ARQ_ALERTAS, encoding="utf-8") as f:
        cfg = json.load(f)
    ja = set(estado.get("alertados", []))
    for p in posts:
        a, preco = qual_alerta(p["texto"], cfg)
        if a:
                p["alerta"] = a["nome"]
                chave = f"{a['nome']}|{p['id']}"
                if chave not in ja:
                    ja.add(chave)
                    valor = f"{preco:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                    try:
                        import avisos
                        avisos.enviar(TOKEN, estado, f"🚨 {a['nome']}", f"R$ {valor} · {p['texto'].splitlines()[0][:90]}", p["link"])
                    except Exception as e:
                        print("Aviso do app não saiu:", e)
    estado["alertados"] = sorted(ja)[-2000:]

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

# Só links que levam ao site oficial de cada loja
DOMINIOS = {
    "Mercado Livre": ("meli.la", "mercadolivre.com.br", "mercadolivre.com", "mercadolibre.com"),
    "Amazon": ("amazon.com.br", "amzn.to", "link.amazon", "a.co", "amazon.com"),
    "Shopee": ("shopee.com.br", "shope.ee"),
    "Kabum": ("kabum.com.br",),
}
# encurtadores: o robô abre o link e só aceita se cair no site oficial da loja
ENCURTADORES = ("ofertou.ai", "bit.ly", "tidd.ly", "cutt.ly", "tinyurl.com", "encurtador.com.br", "is.gd")
VISTOS = set()
_resolvidos = {}


def resolver(url):
    if url not in _resolvidos:
        try:
            r = requests.get(url, timeout=15, allow_redirects=True, stream=True,
                             headers={"User-Agent": "Mozilla/5.0"})
            _resolvidos[url] = r.url
            r.close()
        except Exception:
            _resolvidos[url] = url
    return _resolvidos[url]


RE_CUPOM = re.compile(r"(?i:cupom)[^A-Za-z0-9]{0,15}([A-Z0-9]{4,20})\b")
MAX_POR_RODADA = 25


def loja_do_link(url):
    host = (urlparse(url).hostname or "").lower()
    for loja, doms in DOMINIOS.items():
        if any(host == d or host.endswith("." + d) for d in doms):
            return loja
    return None


def ler_canais():
    canais = []
    with open(ARQ_CANAIS, encoding="utf-8") as f:
        for linha in f:
            linha = linha.split("#")[0].strip().lstrip("@")
            if linha:
                canais.append(linha)
    return canais


def ler_canal(canal):
    r = requests.get(f"https://t.me/s/{canal}", timeout=30,
                     headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    sopa = BeautifulSoup(r.text, "html.parser")
    titulo = sopa.select_one(".tgme_channel_info_header_title")
    titulo = titulo.get_text(" ", strip=True) if titulo else canal
    posts = []
    for msg in sopa.select(".tgme_widget_message[data-post]"):
        corpo = msg.select_one(".tgme_widget_message_text")
        if not corpo:
            continue
        texto = corpo.get_text("\n", strip=True)
        links = [a["href"] for a in msg.select("a[href]")]
        achados = [(loja_do_link(u), u) for u in links]
        achados = [(l, u) for l, u in achados if l]
        if not achados and msg["data-post"] not in VISTOS:
            for u in links:
                host = (urlparse(u).hostname or "").lower()
                if any(host == d or host.endswith("." + d) for d in ENCURTADORES):
                    final = resolver(u)
                    if loja_do_link(final):
                        achados = [(loja_do_link(final), u)]
                        break
        if not achados:
            continue
        loja, link = achados[0]
        cupom = RE_CUPOM.search(texto)
        foto = msg.select_one(".tgme_widget_message_photo_wrap, .link_preview_image")
        img = ""
        if foto and foto.get("style"):
            m = re.search(r"url\('?(.*?)'?\)", foto["style"])
            img = m.group(1) if m else ""
        quando = msg.select_one("time[datetime]")
        posts.append({
            "img": img,
            "quando": quando["datetime"] if quando else "",
            "id": msg["data-post"],
            "canal": titulo,
            "loja": loja,
            "link": link,
            "cupom": cupom.group(1) if cupom else "",
            "texto": texto,
        })
    return posts


def chave_oferta(p):
    """Mesma oferta repostada por canais diferentes = mesma chave."""
    for linha in p["texto"].split("\n"):
        limpa = re.sub(r"[^a-z0-9à-ú ]", "", linha.lower()).strip()
        if len(re.sub(r"[^a-zà-ú]", "", limpa)) >= 8:
            return f"{p['loja']}|{limpa[:60]}|{p['cupom']}"
    return f"{p['loja']}|{p['link']}"  # sem texto útil: usa o link


def enviar_telegram(texto):  # desligado em 17/12/2026: avisos só pelo app
    r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", timeout=30, data={
        "chat_id": CHAT_ID, "text": texto, "disable_web_page_preview": "false"})
    if r.status_code == 429:
        time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
        return enviar_telegram(texto)
    r.raise_for_status()
    time.sleep(1.2)


def achar_chat_id(estado):
    global CHAT_ID
    if CHAT_ID:
        return True
    if estado.get("chat_id"):
        CHAT_ID = estado["chat_id"]
        return True
    eu = requests.get(f"https://api.telegram.org/bot{TOKEN}/getMe", timeout=30).json()
    if not eu.get("ok"):
        print("CHAVE INVALIDA:", eu.get("description"))
        return False
    print("Robo conectado:", eu["result"].get("username"))
    r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", timeout=30).json()
    if not r.get("ok"):
        print("Erro ao ler mensagens:", r.get("description"))
    for u in r.get("result", []):
        m = u.get("message") or {}
        if m.get("chat", {}).get("type") == "private":
            CHAT_ID = str(m["chat"]["id"])
            estado["chat_id"] = CHAT_ID
            return True
    print("Ainda sem chat: mande /start para o seu robô no Telegram.")
    return False


def titulo(p):
    for linha in p["texto"].split("\n"):
        if len(re.sub(r"[^A-Za-zÀ-ú]", "", linha)) >= 8:
            return linha.strip()[:70]
    return p["loja"]


def aviso_app(estado, titulo_aviso, corpo, link):
    try:
        import avisos
        avisos.enviar(TOKEN, estado, titulo_aviso, corpo, link)
    except Exception as e:
        print("Aviso do app não saiu:", e)


def formatar(p):
    resumo = p["texto"]
    if len(resumo) > 700:
        resumo = resumo[:700] + "…"
    icone = {"Mercado Livre": "🟡", "Amazon": "🟠", "Shopee": "🔴", "Kabum": "🔵"}.get(p["loja"], "🛒")
    partes = [f"{icone} {p['loja']} · {p['canal']}"]
    if p["cupom"]:
        partes.append(f"🎟 CUPOM: {p['cupom']}")
    partes += ["", resumo, "", f"👉 {p['link']}"]
    return "\n".join(partes)


def main():
    estado = {"vistos": [], "chaves": []}
    if os.path.exists(ARQ_ESTADO):
        with open(ARQ_ESTADO, encoding="utf-8") as f:
            estado.update(json.load(f))
    primeira_vez = not estado["vistos"]
    vistos, chaves = set(estado["vistos"]), set(estado["chaves"])
    VISTOS.update(vistos)

    try:
        import avisos
        avisos.publicar_chave(TOKEN)
        avisos.receber_inscricoes(TOKEN, estado)
    except Exception as e:
        print("Avisos do app:", e)
    novos, falhas, todos, todos_ofertas = [], [], [], []
    # loja recém-ativada: registra as ofertas antigas dela sem mandar no Telegram
    lojas_conhecidas = set(estado.get("lojas", ["Mercado Livre", "Amazon"]))
    estado["lojas"] = sorted(DOMINIOS)
    for canal in ler_canais():
        try:
            posts = ler_canal(canal)
            todos += posts[-1:]
            todos_ofertas.extend(posts)
            # canal recém-adicionado: só registra o que já existia, sem enviar
            canal_novo = posts and not any(v.split("/")[0] == posts[0]["id"].split("/")[0] for v in vistos)
            for p in posts:
                if p["id"] in vistos:
                    continue
                vistos.add(p["id"])
                ch = chave_oferta(p)
                if ch in chaves:
                    continue
                chaves.add(ch)
                if not canal_novo and p["loja"] in lojas_conhecidas:
                    novos.append(p)
        except Exception as e:  # um canal com problema não para os outros
            falhas.append(f"{canal}: {e}")

    # aviso no app (sininho): um resumo por rodada com as ofertas novas
    if novos and not primeira_vez:
        aviso_app(estado, f"🛒 {len(novos)} oferta(s) nova(s)",
                  " · ".join(titulo(p) for p in novos[-3:])[:180], "./")
    if os.environ.get("TESTE") == "sim":
        p = todos[-1] if todos else None
        aviso_app(estado, "🧪 Teste do Meus Cupons",
                  titulo(p)[:150] if p else "Os avisos do app estão funcionando.", "./")
    checar_alertas(todos_ofertas, estado)
    # pesquisa direta nas lojas, só para os alertas de preço
    try:
        import lojas
        with open(ARQ_ALERTAS, encoding="utf-8") as f:
            termos = json.load(f).get("buscar_nas_lojas", [])
        if termos:
            diretas, relatorio = lojas.buscar(termos)
            print("Busca direta:", *relatorio, sep="\n  ")
            checar_alertas(diretas, estado)
            todos_ofertas += [p for p in diretas if p.get("alerta")]
    except Exception as e:
        print("Busca direta falhou:", e)
    atualizar_app(novos if not primeira_vez else [], todos_ofertas)
    for f in falhas:
        print("Falha:", f)
    print(f"{len(novos)} ofertas novas; {len(falhas)} canais com falha.")
    salvar(estado, vistos, chaves)


def atualizar_app(novos, todos_ofertas):
    """Lista de ofertas que o app do celular mostra (últimas 300, sem repetidas)."""
    lista = []
    if os.path.exists(ARQ_APP):
        with open(ARQ_APP, encoding="utf-8") as f:
            lista = json.load(f).get("ofertas", [])
    alertas_agora = {p["id"]: p["alerta"] for p in todos_ofertas if p.get("alerta")}
    cfg = {}
    if os.path.exists(ARQ_ALERTAS):
        with open(ARQ_ALERTAS, encoding="utf-8") as f:
            cfg = json.load(f)
    for o in lista:
        if o["id"] in alertas_agora:
            o["alerta"] = alertas_agora[o["id"]]
        elif o.get("alerta") and cfg:  # tira o selo de quem não passa mais na regra (ex.: acessório)
            a, _ = qual_alerta(o.get("texto", ""), cfg)
            o["alerta"] = a["nome"] if a else ""
    ids = {o["id"] for o in lista}
    vistas_ch = {chave_oferta(o) for o in lista}
    for p in todos_ofertas:  # inclui as já vistas, para o app nunca ficar vazio
        ch = chave_oferta(p)
        if p["id"] in ids or ch in vistas_ch:
            continue
        ids.add(p["id"]); vistas_ch.add(ch)
        lista.append({k: p.get(k, "") for k in ("id", "canal", "loja", "link", "cupom", "texto", "img", "quando", "alerta")})
    lista.sort(key=lambda o: o.get("quando", ""), reverse=True)
    os.makedirs(os.path.dirname(ARQ_APP), exist_ok=True)
    with open(ARQ_APP, "w", encoding="utf-8") as f:
        json.dump({"atualizado": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "ofertas": lista[:300]}, f, ensure_ascii=False)


def salvar(estado, vistos, chaves):
    estado["vistos"] = sorted(vistos)[-5000:]
    estado["chaves"] = sorted(chaves)[-5000:]
    with open(ARQ_ESTADO, "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
