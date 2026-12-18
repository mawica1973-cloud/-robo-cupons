"""Avisos no próprio app (Web Push do iPhone), sem Telegram.
A chave dos avisos é derivada do segredo TELEGRAM_TOKEN que já está no GitHub
(só como semente da chave; nada é enviado ao Telegram)."""
import base64
import hashlib
import json
import os

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
from pywebpush import WebPushException, webpush

PASTA = os.path.dirname(os.path.abspath(__file__))
ARQ_CHAVE_PUBLICA = os.path.join(PASTA, "docs", "aviso-chave.json")
_N = int("FFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551", 16)


def _chave(token):
    d = int.from_bytes(hashlib.sha256(b"vapid:" + token.encode()).digest(), "big") % (_N - 1) + 1
    return ec.derive_private_key(d, ec.SECP256R1())


def publicar_chave(token):
    pub = _chave(token).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    os.makedirs(os.path.dirname(ARQ_CHAVE_PUBLICA), exist_ok=True)
    with open(ARQ_CHAVE_PUBLICA, "w") as f:
        json.dump({"chave": base64.urlsafe_b64encode(pub).rstrip(b"=").decode()}, f)


TOPICO = "meuscupons-avisos-7f3a9c2e51d84b06"  # caixa de recados entre o app e o robô (ntfy.sh); sem Telegram
SERVIDORES_PUSH = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com",
                   "notify.windows.com", "web.push.apple.com")


def receber_inscricoes(token, estado):
    """Lê as inscrições que o app (sininho 🔔) deixou na caixa de recados e guarda."""
    r = requests.get(f"https://ntfy.sh/{TOPICO}/json?poll=1&since=all", timeout=30)
    inscricoes = estado.setdefault("avisos_app", [])
    for linha in r.text.splitlines():
        try:
            texto = json.loads(linha).get("message", "")
            sub = json.loads(texto[texto.index("{"):])
            host = sub["endpoint"].split("/")[2]
            assert sub["endpoint"].startswith("https://") and sub["keys"]["p256dh"]
            assert any(host == s or host.endswith("." + s) for s in SERVIDORES_PUSH)
        except Exception:
            continue
        if all(s["endpoint"] != sub["endpoint"] for s in inscricoes):
            inscricoes.append(sub)
            enviar(token, estado, "✅ Avisos ligados",
                   "O app Meus Cupons já consegue te avisar. Telegram desligado.", "./")


def enviar(token, estado, titulo, corpo, link):
    vapid = Vapid(private_key=_chave(token))
    vivas = []
    for sub in estado.get("avisos_app", []):
        try:
            webpush(sub, json.dumps({"titulo": titulo, "corpo": corpo, "link": link}),
                    vapid_private_key=vapid,
                    vapid_claims={"sub": "https://mawica1973-cloud.github.io"}, ttl=86400, timeout=20)
            vivas.append(sub)
        except WebPushException as e:
            codigo = e.response.status_code if e.response is not None else 0
            print("Aviso do app falhou:", codigo, str(e)[:120])
            if codigo not in (404, 410):  # 404/410 = celular desinscrito; descarta
                vivas.append(sub)
        except Exception as e:
            print("Aviso do app falhou:", str(e)[:120])
            vivas.append(sub)
    estado["avisos_app"] = vivas
