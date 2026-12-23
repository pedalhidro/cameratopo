"""Uso ao vivo → créditos públicos da Abirutolândia (a caixa comum; o serviço mora
no repo `atencao`, em /pool).

Este servidor conta os pedidos que chegam a ele e, deles, os tiles de relevo fino
que RENDERIZOU (os que leem o armazém de elevação no R2), e informa os totais ao
`POST /pool/use`. Lá, o que é novo desde o último aviso sai da caixa na hora: o
saldo cai conforme o uso de verdade, e não pela média diária — até a medida do dia
(o retrato de uso do atencao) chegar e valer no lugar.

- Os totais só crescem e vão com um `ID` aleatório deste processo: aviso repetido,
  atrasado ou fora de ordem não soma duas vezes, e aviso perdido é coberto pelo
  seguinte. Por isso falhar aqui nunca perde nem duplica uso.
- Quem avisa é a service account do Cloud Run: o token de identidade vem do
  servidor de metadados (assinado pelo Google, audiência = a caixa) e a caixa só
  aceita o desta conta. NENHUM segredo no repo nem no serviço.
- O Cloud Run só dá CPU DURANTE um pedido — timer não roda com a instância ociosa.
  O aviso sai (a) numa thread disparada por um pedido, se já passou `FLUSH_S` do
  último; (b) dentro do `POST /use`, que a página chama quando os tiles assentam;
  (c) no encerramento do processo, se der tempo.
- Nunca atrasa nem derruba um tile: timeout curto, erro engolido (log 1×/min).
- Fora do Cloud Run fica DESLIGADO. `CAMERATOPO_POOL=<url>` liga (testes);
  `CAMERATOPO_POOL=off` desliga no Cloud Run.
"""

import atexit
import base64
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

URL = (os.environ.get("CAMERATOPO_POOL")
       or ("https://atencao.pedalhidrografi.co" if os.environ.get("K_SERVICE") else "")).rstrip("/")
if URL == "off":
    URL = ""
# Token de identidade da service account, pra audiência `URL` (format=full traz o
# e-mail da conta, que é o que a caixa confere).
TOKEN_URL = (os.environ.get("CAMERATOPO_POOL_TOKEN_URL")
             or "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity")
FLUSH_S = float(os.environ.get("CAMERATOPO_POOL_FLUSH_S") or 15)   # entre avisos disparados por pedidos comuns
# Entre avisos pedidos pela página (POST /use). MENOR que a espera dela depois do
# último tile (USE_SETTLE, 3 s, no index.html): o aviso disparado no começo da leva
# não pode fazer o da página — que leva a leva inteira — ser pulado.
USE_MIN_S = 2.0
TIMEOUT_S = 3.0
BACKOFF_S = 30.0    # depois de uma falha, o POST /use não tenta de novo antes disto
ID = secrets.token_hex(16)

_lock = threading.Lock()        # os contadores
_sending = threading.Lock()     # um aviso por vez (os totais vão em ordem)
_n = {"req": 0, "fine": 0}
_sent = {"req": 0, "fine": 0, "t": float("-inf")}   # últimos totais entregues, e quando
_state = {"tried": float("-inf"), "failed": float("-inf"), "logged": float("-inf"), "token": None, "until": 0.0}


def hit():
    """Um pedido chegou a este servidor."""
    with _lock:
        _n["req"] += 1


def fine():
    """O pedido em curso renderizou relevo fino (leu o armazém de elevação no R2)."""
    with _lock:
        _n["fine"] += 1


def totals():
    with _lock:
        return _n["req"], _n["fine"]


def _id_token():
    now = time.time()
    if _state["token"] and now < _state["until"]:
        return _state["token"]
    req = urllib.request.Request(
        f"{TOKEN_URL}?audience={urllib.parse.quote(URL, safe='')}&format=full",
        headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        token = r.read().decode().strip()
    until = now + 600
    try:   # vale até `exp` (1 h); renova 5 min antes
        body = token.split(".")[1]
        until = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["exp"] - 300
    except Exception:  # noqa: BLE001 - token ilegível: a caixa é quem decide; pede outro em 10 min
        pass
    _state["token"], _state["until"] = token, until
    return token


def flush(wait=False, min_gap=0.0):
    """Informa os totais à caixa comum. Devolve True se ela está em dia (recebeu
    agora, ou não havia nada novo). `wait`: espera um aviso em curso terminar.
    `min_gap`: não avisa de novo antes de tantos segundos do último — nem, com a
    caixa fora do ar, antes de `BACKOFF_S` da última falha (quem passa `min_gap` é
    um pedido de página: não pode ficar preso esperando a caixa a cada visita)."""
    if not URL or (min_gap and time.monotonic() - _state["failed"] < BACKOFF_S):
        return False
    got = _sending.acquire(timeout=TIMEOUT_S) if wait else _sending.acquire(blocking=False)
    if not got:
        return False
    try:
        req, fin = totals()
        if (req, fin) == (_sent["req"], _sent["fine"]):
            return True
        if time.monotonic() - _sent["t"] < min_gap:
            return False
        _state["tried"] = time.monotonic()
        body = json.dumps({"site": "cameratopo", "id": ID, "req": req, "fine": fin}).encode()
        call = urllib.request.Request(URL + "/pool/use", data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + _id_token(),
            "User-Agent": "cameratopo"})   # o padrão do urllib a Cloudflare recusa
        with urllib.request.urlopen(call, timeout=TIMEOUT_S) as res:
            res.read()
        _sent.update(req=req, fine=fin, t=time.monotonic())
        return True
    except Exception as exc:  # noqa: BLE001 - nada aqui pode derrubar um pedido
        if isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403):
            _state["token"] = None   # token recusado: pede outro na próxima
        now = _state["failed"] = time.monotonic()
        if now - _state["logged"] >= 60:
            _state["logged"] = now
            print(json.dumps({"message": "cameratopo pool report failed", "error": f"{type(exc).__name__}: {exc}"[:200]}), flush=True)
        return False
    finally:
        _sending.release()


def nudge():
    """A cada pedido: passou `FLUSH_S` do último aviso (ou tentativa) → avisa numa
    thread, enquanto ESTE pedido é atendido (fora de pedido não há CPU)."""
    if not URL:
        return
    now = time.monotonic()
    if now - max(_sent["t"], _state["tried"]) < FLUSH_S:
        return
    _state["tried"] = now
    threading.Thread(target=flush, daemon=True).start()


atexit.register(flush, True)   # o que sobrou, se o processo tiver tempo de avisar
