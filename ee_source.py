"""Fonte Google Earth Engine (`dem=ee`): tiles do FABDEM renderizados pelo EE.

Em vez de ler COGs e renderizar localmente (render.py), esta fonte constrói a
MESMA composição (elevação em cmocean.phase cíclica × realce de declividade
branco→preto γ-corrigido) como uma expressão Earth Engine, pede um mapid via
`getMapId()` e faz proxy dos PNGs dos tile servers do EE. É a referência viva
do `ee-cameratopo.js` rodando de verdade — útil como ground truth do porte
local e para declividade "de graça" em qualquer zoom.

Autenticação: Application Default Credentials — NENHUM segredo no repo (o
serviço roda no Cloud Run com `--service-account`; localmente, `gcloud auth
application-default login`). O projeto (CAMERATOPO_EE_PROJECT) precisa estar
registrado no Earth Engine e a service account precisa de
roles/earthengine.writer + serviceusage.serviceUsageConsumer (o getMapId
exige `earthengine.maps.create`, que só o writer tem — o viewer não basta).

Por que PROXY e não redirect: as URLs de mapid EXPIRAM (~4 h). Proxiando, a
expiração vira problema do servidor (refresh sob lock) e os tiles ganham o
mesmo Cache-Control de 7 dias + ETag versionado + mesma origem dos demais.

Sem costura por construção: os parâmetros de normalização moram no mapid — a
grade inteira compartilha a mesma expressão, então não há o problema de
tiles normalizando diferente (invariante nº 1 do CLAUDE.md).

Unidades: `slope_max` chega em m/m (tangente), como no render local. O
`ee.Terrain.slope` devolve GRAUS → convertemos com tan(rad(slope)) antes de
normalizar, para a querystring significar o mesmo nas três fontes.
"""

from __future__ import annotations

import math
import os
import threading
import time
import urllib.request
from collections import OrderedDict

import render  # CMO_PHASE — mesma paleta, mesmíssimos bytes

# Versão da FONTE EE — entra na chave de cache/ETag do tile (papel do
# RENDER_VERSION para esta fonte). Bumpe ao mudar a expressão EE da composição.
EE_VERSION = "2"

# Versão do REGISTRY de camadas (endpoint /ee/<camada>/…): chave de cache/ETag
# dos tiles das camadas E o `v=` que a UI manda. Bumpe ao mudar qualquer
# expressão de camada (independente da composição acima).
EE_LAYERS_VERSION = "5"

# Projeto GCP registrado no Earth Engine em cujo nome os getMapId são feitos.
EE_PROJECT = os.environ.get("CAMERATOPO_EE_PROJECT") or "pedal-hidrografico"

# Endpoint high-volume: é o recomendado pelo Google para servir tiles
# programaticamente (mais QPS, sem cache de sessão interativa).
EE_API_URL = "https://earthengine-highvolume.googleapis.com"

# mapids expiram em ~4 h; renovamos com folga. Cache pequeno e LRU: os params
# são quantizados na chave (ver _param_key), mas o endpoint é público — sem
# teto, uma querystring fuzzada cresceria o dict sem limite.
MAPID_TTL_S = int(os.environ.get("CAMERATOPO_EE_MAPID_TTL") or 3 * 3600)
MAPID_CACHE_MAX = int(os.environ.get("CAMERATOPO_EE_MAPID_MAX") or 64)

FABDEM_ASSET = "projects/sat-io/open-datasets/FABDEM"

_TILE_TIMEOUT_S = 20
# Camadas com reduceNeighborhood (worldpop, desmorro) estouram 20 s no primeiro
# tile (depois o EE cacheia e fica rápido) — timeout próprio, mais folgado.
_LAYER_TILE_TIMEOUT_S = 45

_lock = threading.Lock()
_initialized = False
_mapids: OrderedDict[str, tuple[str, float]] = OrderedDict()  # key → (url_format, deadline)

# Paleta em hex, derivada do MESMO array do render local (17 âncoras cíclicas).
CMO_PHASE_HEX = ["%02x%02x%02x" % tuple(int(v) for v in c) for c in render.CMO_PHASE]


def _ensure_init():
    """ee.Initialize() preguiçoso e idempotente — não bloqueia o boot do worker
    (lição do gunicorn/libexpat: manter o boot enxuto e falhar por request)."""
    global _initialized
    if _initialized:
        return
    with _lock:
        if _initialized:
            return
        import ee
        import google.auth

        creds, _ = google.auth.default(scopes=[
            "https://www.googleapis.com/auth/earthengine",
            "https://www.googleapis.com/auth/cloud-platform",
        ])
        ee.Initialize(credentials=creds, project=EE_PROJECT, opt_url=EE_API_URL)
        _initialized = True


def _build_image(elev_min, elev_max, slope_max, gamma, cycles):
    """Expressão EE equivalente ao shade() do render.py (e ao ee-cameratopo.js):
    elevação visualizada na paleta cíclica × (1 − (tan(declive)/slopeMax)^(1/γ)).
    """
    import ee

    col = ee.ImageCollection(FABDEM_ASSET)
    proj = col.first().select(0).projection()
    # Como no ee-cameratopo.js: mosaico na projeção nativa (a declividade TEM
    # que ser derivada no grid nativo — invariante nº 2), depois bicubic.
    # Sem FABDEM (mar) = 0 m, como no render local (fabdem_cells.txt): o mar
    # pinta a cor de 0 m e a costa ganha o degrau de declividade real.
    elev = col.mosaic().unmask(0).setDefaultProjection(proj)
    slope_deg = ee.Terrain.slope(elev)
    elev_s = elev.resample("bicubic")
    slope_s = slope_deg.resample("bicubic")

    # graus → m/m (tangente): mesma unidade de slopeMax nas outras fontes.
    slope_tan = slope_s.multiply(math.pi / 180.0).tan()

    # Paleta repetida N vezes = N ciclos na faixa (a paleta é cíclica: última
    # âncora == primeira, então a emenda entre ciclos é contínua).
    palette = CMO_PHASE_HEX * max(1, int(cycles))
    ele_rgb = elev_s.visualize(min=elev_min, max=elev_max, palette=palette)

    inv_gamma = 1.0 / max(0.05, gamma or 1.2)
    s_norm = slope_tan.divide(max(1e-9, slope_max)).clamp(0.0, 1.0).pow(inv_gamma)
    factor = ee.Image.constant(1.0).subtract(s_norm)

    # 3 bandas × 1 banda: o EE aplica a banda única a todas. Fora da cobertura
    # do FABDEM (oceano) a declividade é mascarada → tile transparente, como no
    # render local (sem unmask(0) de propósito).
    return ele_rgb.multiply(factor).toUint8()


def _param_key(p):
    """Chave quantizada do mapid — mesma precisão do ETag do server.py, para o
    jitter de slider não cunhar mapids novos (e queimar quota) à toa."""
    return (f"v{EE_VERSION}?e={p['elev_min']:.3f},{p['elev_max']:.3f}"
            f"&s={p['slope_max']:.6f}&g={p['gamma']:.3f}&c={p['cycles']}")


def _mapid_for(p):
    """URL-template do tile ({z}/{x}/{y}) para os params, com cache TTL + LRU.
    Double-checked lock (mesmo padrão do _auto_lock do render): getMapId é uma
    chamada de rede — sem o lock, um burst de tiles frios faria N chamadas."""
    key = _param_key(p)
    now = time.monotonic()

    ent = _mapids.get(key)
    if ent and ent[1] > now:
        return ent[0]

    with _lock:
        ent = _mapids.get(key)
        if ent and ent[1] > now:
            return ent[0]

        img = _build_image(p["elev_min"], p["elev_max"], p["slope_max"],
                           p["gamma"], p["cycles"])
        map_id = img.getMapId({"min": 0, "max": 255})
        url_format = map_id["tile_fetcher"].url_format

        _mapids[key] = (url_format, now + MAPID_TTL_S)
        _mapids.move_to_end(key)
        while len(_mapids) > MAPID_CACHE_MAX:
            _mapids.popitem(last=False)
        return url_format


def fetch_tile(z, x, y, p):
    """Tile via EE (bytes), ou levanta — o server.py já trata qualquer exceção
    como tile transparente (invariante: nunca derrubar o tile server). Formato
    = AUTO_JPEG_PNG do getMapId: o relevo é opaco (mar = 0 m), então sai JPEG
    q95 — ~3× menor que PNG (medido: 34 KB vs ~110 KB por tile); o
    server.py fareja o Content-Type pelos bytes."""
    _ensure_init()
    url = _mapid_for(p).format(z=z, x=x, y=y)
    return _fetch_tile_bytes(url)


def _fetch_tile_bytes(url, timeout=_TILE_TIMEOUT_S):
    req = urllib.request.Request(url, headers={"User-Agent": "cameratopo/ee"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ═══ Registry de camadas do app GEE (endpoint /ee/<camada>/{z}/{x}/{y}.png) ═══
#
# As MESMAS camadas do app Câmera Topográfica no Earth Engine (o
# `camera-topografica` do Code Editor é a referência canônica), cada uma como
# uma expressão EE que devolve uma imagem JÁ VISUALIZADA (RGB) — getMapId({})
# uniforme, proxy igual ao da composição. Camadas "de contexto" (MapBiomas,
# luzes, aridez…) têm mapid fixo; as derivadas do relevo (elevação, declives)
# entram na chave com os params quantizados da querystring (mesma quantização
# do ETag — jitter de slider não cunha mapid).
#
# A FeatureView dos rios não existe fora do Code Editor — a camada `rios`
# pinta a FeatureCollection subjacente (mesma paleta/propriedade), que é o
# equivalente servível.
#
# Assets PRIVADOS (claro3g, eleições — projects/ee-danilolessa/assets/*): só
# renderizam se a identidade do ADC tiver leitura no asset (localmente o dono;
# no Cloud Run a SA precisa ser adicionada como reader no Code Editor). Sem
# acesso → tile transparente, como qualquer falha de EE (por construção).

# Paletas inline (o Code Editor resolve via require(); aqui é literal):
# gena/ee-palettes (gee-community) — cmocean.Curl[7] e misc.parula[7].
CURL7 = ["151d44", "156c72", "7eb390", "fdf5f4", "db8d77", "9c3060", "340d35"]
PARULA7 = ["352a87", "056ede", "089bce", "33b7a0", "a3bd6a", "f9bd3f", "f9fb0e"]

# MapBiomas Coleção 9 — cores oficiais por id de classe (Legenda-Colecao-9-
# LEGEND-CODE.pdf, brasil.mapbiomas.org). Vira lista de 70 entradas (ids 0–69,
# vis min=0 max=69), classes ausentes em branco (não ocorrem nos dados).
_MB9_CLASS_COLORS = {
    1: "1f8d49", 3: "1f8d49", 4: "7dc975", 5: "04381d", 6: "026975",
    49: "02d659", 10: "ad975a", 11: "519799", 12: "d6bc74", 32: "fc8114",
    29: "ffaa5f", 50: "ad5100", 14: "ffffb2", 15: "edde8e", 18: "e974ed",
    19: "c27ba0", 39: "f5b3c8", 20: "db7093", 40: "c71585", 62: "ff69b4",
    41: "f54ca9", 36: "d082de", 46: "d68fe2", 47: "9932cc", 35: "9065d0",
    48: "e6ccff", 9: "7a5900", 21: "ffefc3", 22: "d4271e", 23: "ffa07a",
    24: "d4271e", 30: "9c0027", 25: "db4d4f", 26: "0000ff", 33: "2532e4",
    31: "091077", 27: "ffffff",
}
MAPBIOMAS9 = [_MB9_CLASS_COLORS.get(i, "ffffff") for i in range(70)]

# SLD do índice de aridez — strings idênticas às do app GEE.
_ARIDITY_ENTRIES = (
    '<ColorMapEntry color="#ff0000" quantity="0.03" label="0-0.03"/>'
    '<ColorMapEntry color="#ff8c00" quantity="0.21" label="0.03-0.2" />'
    '<ColorMapEntry color="#f2ff00" quantity="0.51" label="0.2-0.51" />'
    '<ColorMapEntry color="#dbfc03" quantity="0.65" label="0.5-0.65" />'
    '<ColorMapEntry color="#00ffa6" quantity="1.00" label="0.66-1.00" />'
    '<ColorMapEntry color="#00f2ff" quantity="1.50" label="1.00-1.50" />'
    '<ColorMapEntry color="#0084ff" quantity="2.5" label=">1.50" />'
)
ARIDITY_SLD_DISC = ('<RasterSymbolizer><ColorMap type="intervals">'
                    + _ARIDITY_ENTRIES + '</ColorMap></RasterSymbolizer>')
ARIDITY_SLD_CONT = ('<RasterSymbolizer><ColorMap>'
                    + _ARIDITY_ENTRIES + '</ColorMap></RasterSymbolizer>')

MAPBIOMAS_ASSET = ("projects/mapbiomas-public/assets/brazil/lulc/collection9/"
                   "mapbiomas_collection90_integration_v1")

# Como no app (boot): kernel de 1 km e ±2 desvios para a PTL.
PTL_KERNEL_M = 1000
PTL_MAX_SD = 2.0


def _fabdem_native():
    """Mosaico FABDEM na projeção NATIVA (invariante nº 2: declividade e
    vizinhanças derivam do grid nativo) — base comum das camadas de relevo."""
    import ee

    col = ee.ImageCollection(FABDEM_ASSET)
    proj = col.first().select(0).projection()
    return col.mosaic().setDefaultProjection(proj)


def _ptl(kernel_m=PTL_KERNEL_M):
    """Posição Topográfica Local: (média_vizinhança − elev)/desvio_vizinhança.
    unmask(0) como no app GEE (lá o elevationReprojected é unmask(0))."""
    import ee

    elev = _fabdem_native().unmask(0)
    kw = dict(kernel=ee.Kernel.circle(kernel_m, "meters", True), skipMasked=False)
    mean = elev.reduceNeighborhood(reducer=ee.Reducer.mean(), **kw)
    std = elev.reduceNeighborhood(reducer=ee.Reducer.stdDev(), **kw)
    return mean.subtract(elev).divide(std).resample("bilinear")


def _slope_norm(p):
    """Declividade nativa em m/m, normalizada por slopeMax com γ (mesma
    matemática do fator da composição)."""
    import ee

    slope_deg = ee.Terrain.slope(_fabdem_native()).resample("bicubic")
    slope_tan = slope_deg.multiply(math.pi / 180.0).tan()
    inv_gamma = 1.0 / max(0.05, p["gamma"] or 1.0)
    return (slope_tan.divide(max(1e-9, p["slope_max"]))
            .clamp(0.0, 1.0).pow(inv_gamma))


def _ly_aridez_disc(p):
    import ee
    img = ee.Image("projects/sat-io/open-datasets/global_ai/global_ai_yearly")
    return img.multiply(0.0001).sldStyle(ARIDITY_SLD_DISC)


def _ly_aridez_cont(p):
    import ee
    img = ee.Image("projects/sat-io/open-datasets/global_ai/global_ai_yearly")
    return img.multiply(0.0001).sldStyle(ARIDITY_SLD_CONT)


def _mapbiomas(year):
    import ee
    img = ee.Image(MAPBIOMAS_ASSET).select(f"classification_{year}")
    return img.visualize(min=0, max=69, palette=MAPBIOMAS9)


def _ly_luzes(p):
    import ee
    col = (ee.ImageCollection("NOAA/VIIRS/DNB/MONTHLY_V1/VCMSLCFG")
           .filter(ee.Filter.date("2020-09-01", "2024-09-01"))
           .select("avg_rad"))
    return col.mosaic().visualize(min=0.0, max=100.0, gamma=3.0)


def _ly_claro3g(p):
    import ee
    return ee.Image("projects/ee-danilolessa/assets/claro-3g").visualize()


def _ly_eleicoes_cart(p):
    import ee
    img = ee.Image("projects/ee-danilolessa/assets/2022-2oturno-cartograma")
    return img.unmask(0).visualize()


def _ly_eleicoes_terr(p):
    import ee
    img = ee.Image("projects/ee-danilolessa/assets/2022-2oturno-territorio")
    return img.visualize()


def _worldpop_2025():
    import ee
    return (ee.ImageCollection("projects/sat-io/open-datasets/WORLDPOP/pop")
            .filter(ee.Filter.stringContains("system:index", "_POP_2025_"))
            .select([0], ["population"]))


def _ly_worldpop(p):
    import ee
    col = _worldpop_2025()
    img = (col.mosaic().unmask(0)
           .reduceNeighborhood(
               reducer=ee.Reducer.mean(),
               kernel=ee.Kernel.gaussian(3000, 1000, "meters", True),
               skipMasked=False))
    return img.visualize(min=0, max=200, gamma=2.0)


# ── Densidade populacional EM GRADE (camada worldpop-grade) ──────────────────
# WorldPop 2025 (pessoas por pixel de 3″) agregado em células de N km
# (`popCell`, 1–50) de uma grade de ÁREA IGUAL: cilíndrica equivalente com
# paralelo padrão 30° (a EASE-Grid 2.0 global) com transform explícito em
# metros da projeção — toda célula tem EXATAMENTE N² km² (o atScale mediria o
# "metro" no equador, onde x e y da EASE não são metros de chão). Cilíndrica =
# células alinhadas a lat/lon, retângulos no mapa (quadradas em ±30°; em SP,
# 1,12:1). Origem 0 → células de N·2^j km aninham EXATAMENTE nas de N km.
# O EE NÃO conhece o código EPSG:6933 ("Projection: The CRS of a map projection
# could not be parsed" no getMapId — produção, dez/2026): a grade vai por WKT,
# com equivalentes na fila (POP_GRID_CRS; `_layer_map_id` fica com o 1º que o
# EE aceitar).
#
# Custo limitado em qualquer zoom (endpoint público):
#  - Cada célula lê ~16×16 px de entrada: a WorldPop é lida no nível da
#    pirâmide do asset (MÉDIA das contagens por px nativo) mais perto de N/16,
#    nunca mais fino que o nativo. 50 km direto dos 3″ seriam ~300 mil px por
#    célula.
#  - Zoom afastado: célula < POP_MIN_CELL_PX px do tile (no equador) vira
#    N·2^j km — a mesma grade agregada, não reamostrada (densidade da célula
#    maior = média exata das 4^j menores). Sem isso, 1 km em z3 = 25 milhões de
#    células por tile. O limiar é o MESMO em toda a grade num dado zoom
#    (equador, não a latitude do tile) → sem costura. A UI espelha a regra
#    (popCellAt do index.html) pra mostrar a célula efetiva.
# Densidade = média ponderada por área das densidades dos px de entrada =
# população da célula / área da célula (a área do px varia com cos φ — ~0,3%
# dentro de uma célula de 50 km em SP). Mar (WorldPop sem dado) entra como 0:
# célula costeira = pessoas / área TOTAL da célula (convenção das grades
# estatísticas). Célula < POP_MIN_DENS: transparente.
#
# HEXÁGONOS (popShape=hex): mesma grade de área igual, hexágono de N² km²
# (a MESMA área do quadrado de N km → as duas formas comparáveis), em pé
# (pointy-top: fileiras ao longo dos paralelos), origem em (0, 0) da CEA. O EE
# não tem grade hexagonal: cada px de uma grade de TRABALHO (CEA, ~1 px de
# tela) ganha o rótulo do seu hexágono por aritmética (coordenadas axiais +
# arredondamento cúbico, `_pop_hex_label`) e `reduceConnectedComponents(mean)`
# dá a média por hexágono. Rótulo no px de trabalho = borda NÍTIDA na tela (a
# borda é desenhada no px que se vê, não numa grade de entrada mais grossa).
#  - Px de trabalho w = px do tile no EQUADOR × cos 30° (= 1 px de tela na
#    horizontal em qualquer latitude; na vertical ≤ 1 px até ±30°, 3 px a 60°
#    — a CEA estica N-S longe do paralelo padrão, como os quadrados), nunca
#    menor que célula/POP_HEX_MAX_N: aproximando além disso, o px de trabalho
#    para de encolher (teto de custo e do maxSize). Daí o mapid depende do
#    zoom (`pw=` na chave) até esse teto — depois é compartilhado.
#  - Entrada: nível da pirâmide com px ≤ w (média de área via reduceResolution
#    por px de trabalho); w menor que o nativo → o próprio nativo (nearest).
#  - Média SEM peso de área dos px de trabalho do hexágono: px da CEA têm
#    área IGUAL por construção — é exata como a dos quadrados.
#  - Zoom afastado: o mesmo esquema dos quadrados (N·2^j km), com limiar
#    POP_MIN_HEX_PX (hexágono com menos px não tem forma). Hexágonos NÃO se
#    aninham: o de 2N não é a união de 4 de N — cada nível sai do dado cru
#    (densidade certa, só não coincide com as bordas do nível de cima).
#
# Cor: escala LINEAR entre popMin e popMax (hab/km², escolhidos no slider da
# UI; abaixo do mín = cor da base, acima do máx = cor do topo). Entram no
# mapid (a expressão os embute) → inteiros, e a UI debounça o arrasto.
POP_CELL_KM = 5            # padrão da UI
POP_CELL_MIN_KM, POP_CELL_MAX_KM = 1, 50
POP_MIN_CELL_PX = 2        # = POP_MIN_CELL_PX do index.html — mudar JUNTO
POP_IN_PER_CELL = 16       # ~px de entrada por lado de célula (11–23; teto de custo)
WORLDPOP_NATIVE_M = 3 / 3600 * 111319.49   # 3″ no equador (~92,8 m) — só escolhe k
POP_MIN_DENS = 0.1         # hab/km² — abaixo disso a célula é transparente
POP_SCALE_DEFAULT = (0, 5000)   # hab/km² — = DEFAULTS.popMin/popMax do index.html
POP_SCALE_CAP = 1_000_000       # teto do popMax (nenhuma célula chega perto)
POP_MIN_HEX_PX = 4         # = POP_MIN_HEX_PX do index.html — mudar JUNTO
POP_HEX_MAX_N = 128        # px de trabalho por lado (equivalente) de célula, no máx.
_HEX_R = math.sqrt(2 / (3 * math.sqrt(3)))   # raio (= lado) do hexágono de área 1
_COS30 = math.cos(math.radians(30))
INFERNO7 = ["000004", "320a5e", "781c6d", "bc3754", "ed6925", "fbb61a", "fcffa4"]
_EQUATOR_M = 40075016.686  # circunferência do Web Mercator

# A EASE-Grid 2.0 (EPSG:6933) em WKT — SEM o AUTHORITY["EPSG","6933"] do
# topo, senão o EE tentaria o código de novo.
_EASE2_WKT = (
    'PROJCS["WGS 84 / NSIDC EASE-Grid 2.0 Global",'
    'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],'
    'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]],'
    'PROJECTION["Cylindrical_Equal_Area"],'
    'PARAMETER["standard_parallel_1",30],PARAMETER["central_meridian",0],'
    'PARAMETER["false_easting",0],PARAMETER["false_northing",0],'
    'UNIT["metre",1]]'
)
# Fila de CRSs da grade, todos cilíndricos de área igual (o EE recusa um CRS
# que não sabe ler já no getMapId). Os três primeiros são a MESMA grade
# (paralelo padrão 30°; elipsoide × esfera muda a área em ~0,1%); o último
# (paralelo 0°, células mais esticadas longe do equador) é a rede de segurança.
POP_GRID_CRS = [
    _EASE2_WKT,
    "ESRI:54017",   # World Behrmann = cilíndrica equivalente, paralelo 30°
    "EPSG:3410",    # NSIDC EASE-Grid (1.0) global, esférica, paralelo 30°
    "ESRI:54034",   # World Cylindrical Equal Area, paralelo 0°
]
_pop_crs_idx = 0    # 1º da fila que o EE aceitou (só avança sob _lock)


def pop_cell_km(v):
    """Tamanho de célula pedido (km), inteiro em [1, 50] — inteiro de
    propósito: cada valor distinto cunha mapid e telhas novas."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return POP_CELL_KM
    if not math.isfinite(f):
        return POP_CELL_KM
    return int(round(min(POP_CELL_MAX_KM, max(POP_CELL_MIN_KM, f))))


def pop_scale(lo, hi):
    """(popMin, popMax) inteiros em [0, POP_SCALE_CAP], máx > mín; None →
    padrão. Floats já vêm finitos do _fnum do server."""
    lo = POP_SCALE_DEFAULT[0] if lo is None else lo
    hi = POP_SCALE_DEFAULT[1] if hi is None else hi
    lo = int(round(min(POP_SCALE_CAP - 1, max(0.0, lo))))
    hi = int(round(min(POP_SCALE_CAP, max(0.0, hi))))
    if hi <= lo:
        hi = lo + 1
    return lo, hi


def pop_shape(v):
    """Forma da célula: "hex" ou "sq" (padrão; qualquer outra coisa)."""
    return "hex" if v == "hex" else "sq"


def pop_cell_at(cell_km, z, shape="sq"):
    """Célula EFETIVA (m) no zoom z: N·2^j km, menor j com a célula (lado do
    quadrado de mesma área, no hexágono) ≥ POP_MIN_CELL_PX (POP_MIN_HEX_PX)
    px de um tile de 256 px no equador."""
    px_m = _EQUATOR_M / (256 * 2 ** z)
    min_px = POP_MIN_HEX_PX if shape == "hex" else POP_MIN_CELL_PX
    c = cell_km * 1000
    while c < min_px * px_m:
        c *= 2
    return c


def pop_hex_work_m(cell_m, z):
    """Px da grade de TRABALHO dos hexágonos (m da CEA) no zoom z."""
    return max(_EQUATOR_M / (256 * 2 ** z) * _COS30, cell_m / POP_HEX_MAX_N)


def _pop_density(col, native, k):
    """hab/km² no nível k da PIRÂMIDE do asset (px nativo × 2^k, valor = MÉDIA
    das contagens por px nativo): × 4^k px nativos = pessoas no px de
    entrada; ÷ área dele (km²) = densidade. Mar (sem dado) = 0."""
    import ee
    in_proj = (native if k == 0
               else native.atScale(native.nominalScale().multiply(2 ** k)))
    return (col.mosaic().unmask(0)
            .multiply(4 ** k)
            .divide(ee.Image.pixelArea().divide(1e6))
            .setDefaultProjection(in_proj))


def _pop_hex_label(crs, r_m):
    """Rótulo inteiro do hexágono (em pé, raio r_m, origem 0,0) de cada px,
    pelas coordenadas em METROS da CEA: axiais (q, r) → arredondamento cúbico
    (o eixo de maior erro é refeito pelos outros dois). Único: |q| ≲ 20 mil
    e |r| ≲ 8 mil mesmo em 1 km → q + 65536·r cabe em int32."""
    import ee
    xy = ee.Image.pixelCoordinates(ee.Projection(crs))
    x, y = xy.select(0), xy.select(1)
    q = x.multiply(math.sqrt(3) / 3 / r_m).subtract(y.multiply(1 / 3 / r_m))
    r = y.multiply(2 / 3 / r_m)
    c = q.add(r).multiply(-1)
    rq, rr, rc = q.round(), r.round(), c.round()
    dq = rq.subtract(q).abs()
    dr = rr.subtract(r).abs()
    dc = rc.subtract(c).abs()
    fix_q = dq.gt(dr).And(dq.gt(dc))
    fix_r = fix_q.Not().And(dr.gt(dc))
    hq = rq.where(fix_q, rr.add(rc).multiply(-1))
    hr = rr.where(fix_r, rq.add(rc).multiply(-1))
    return hr.multiply(65536).add(hq).int().rename("h")


def _ly_worldpop_grade(p):
    import ee
    cell = float(p["pop_cell_m"])                 # efetiva (fetch_layer_tile)
    col = _worldpop_2025()
    native = col.first().projection()             # 3″
    if p.get("pop_shape") == "hex":
        cells = _pop_hexagons(col, native, cell, float(p["pop_work_m"]))
    else:
        # Entrada = nível k da pirâmide com ~16 px por lado de célula. Escala
        # EXATA de um nível: amostrar a pirâmide em escala intermediária
        # (nearest) pularia px — densa num quarteirão e ausente no vizinho.
        k = max(0, round(math.log2(cell / POP_IN_PER_CELL / WORLDPOP_NATIVE_M)))
        grid = ee.Projection(POP_GRID_CRS[_pop_crs_idx], [cell, 0, 0, 0, -cell, 0])
        cells = (_pop_density(col, native, k)
                 .reduceResolution(reducer=ee.Reducer.mean(),
                                   maxPixels=4096, bestEffort=True)
                 .reproject(grid))
    return (cells.updateMask(cells.gte(POP_MIN_DENS))
            .visualize(min=p["pop_min"], max=p["pop_max"], palette=INFERNO7))


def _pop_hexagons(col, native, cell, w):
    """Densidade média por hexágono de área cell² (m), na grade de trabalho
    de px w (ver o bloco HEXÁGONOS acima)."""
    import ee
    crs = POP_GRID_CRS[_pop_crs_idx]
    work = ee.Projection(crs, [w, 0, 0, 0, -w, 0])
    # px de entrada ≤ px de trabalho também na vertical do equador (onde a CEA
    # de 30° encolhe o px N-S para w·cos 30°)
    ratio = w * _COS30 / WORLDPOP_NATIVE_M
    if ratio >= 1:
        k = int(math.floor(math.log2(ratio)))
        dens = (_pop_density(col, native, k)
                .reduceResolution(reducer=ee.Reducer.mean(),
                                  maxPixels=256, bestEffort=True)
                .reproject(work))
    else:
        dens = _pop_density(col, native, 0).reproject(work)
    r_m = cell * _HEX_R
    # Hexágono MAIOR que maxSize (px de trabalho, em qualquer eixo) sai
    # mascarado: altura = 2r (a largura, √3·r, é menor).
    max_size = int(math.ceil(2 * r_m / w)) + 4
    stack = dens.rename("d").addBands(_pop_hex_label(crs, r_m).reproject(work))
    return (stack.reduceConnectedComponents(ee.Reducer.mean(), "h", max_size)
            .reproject(work))


def _ly_desmorro(p):
    import ee
    ptl_std = _ptl().reduceNeighborhood(
        reducer=ee.Reducer.stdDev(),
        kernel=ee.Kernel.circle(3 * PTL_KERNEL_M, "meters", True),
        skipMasked=False).resample("bilinear")
    return ptl_std.visualize(min=0.5, max=1.0, gamma=0.15)


def _ly_elevacao(p):
    palette = CMO_PHASE_HEX * max(1, int(p["cycles"]))
    return (_fabdem_native().resample("bicubic")
            .visualize(min=p["elev_min"], max=p["elev_max"], palette=palette))


def _ly_declive(p):
    # branco no escuro: 0 = preto, slopeMax = branco (γ aplicado)
    return _slope_norm(p).visualize(min=0.0, max=1.0)


def _ly_declive_inv(p):
    # escuro no branco: inverte a normalização ANTES do γ, como no app
    # (out = ((max − s)/max)^(1/γ))
    import ee
    norm = _slope_norm(dict(p, gamma=1.0))          # sem γ: norm pura 0..1
    inv_gamma = 1.0 / max(0.05, p["gamma"] or 1.0)
    return (ee.Image.constant(1.0).subtract(norm)
            .pow(inv_gamma).visualize(min=0.0, max=1.0))


def _ly_ptl(p):
    """PTL parametrizada como no app GEE: ±N desvios saturam a paleta e o
    círculo da vizinhança tem `ptl_kernel` metros (sliders do painel ☰)."""
    sd = p.get("ptl_sd", PTL_MAX_SD)
    return _ptl(p.get("ptl_kernel", PTL_KERNEL_M)).visualize(
        min=-sd, max=sd, palette=CURL7)


def _ly_rios(p):
    import ee
    fc = ee.FeatureCollection("WWF/HydroSHEDS/v1/FreeFlowingRivers")
    img = ee.Image().byte().paint(fc, "RIV_ORD", 2)
    return img.visualize(min=1, max=9, palette=PARULA7)


# id → (builder, params de que a expressão depende: "" | "elev" | "slope" |
# "ptl" | "pop").
# Ordem daqui = ordem de empilhamento padrão da UI (fundo → topo, como no app).
LAYERS = {
    "aridez-disc": (_ly_aridez_disc, ""),
    "aridez-cont": (_ly_aridez_cont, ""),
    "mapbiomas-2023": (lambda p: _mapbiomas(2023), ""),
    "mapbiomas-1985": (lambda p: _mapbiomas(1985), ""),
    "luzes": (_ly_luzes, ""),
    "claro3g": (_ly_claro3g, ""),
    "eleicoes-cart": (_ly_eleicoes_cart, ""),
    "eleicoes-terr": (_ly_eleicoes_terr, ""),
    "worldpop": (_ly_worldpop, ""),
    "worldpop-grade": (_ly_worldpop_grade, "pop"),
    "desmorro": (_ly_desmorro, ""),
    "elevacao": (_ly_elevacao, "elev"),
    "declive": (_ly_declive, "slope"),
    "declive-inv": (_ly_declive_inv, "slope"),
    "ptl": (_ly_ptl, "ptl"),
    "rios": (_ly_rios, ""),
}


# Camadas cujo mapid pede PNG. O padrão do getMapId (AUTO_JPEG_PNG) manda JPEG
# q95 com croma 4:2:0 em todo tile SEM px transparente. Medido no ar (dez/2026,
# 16 tiles z6–z12 por camada em SP/Brasília/Amazônia/Rio):
# - CATEGÓRICAS / cor chapada → PNG. O 4:2:0 mistura a cor das classes
#   vizinhas (MapBiomas: em média 48% dos px a > 8 níveis de qualquer cor da
#   legenda; na grade populacional, ruído de ±1–3 níveis dentro da célula e
#   borda anelada) e o PNG de cor exata sai MENOR: MapBiomas ~0,3–0,65× do
#   JPEG, aridez discreta ~0,4×, claro3g/eleições ~0,3–0,7×. `rios` já vinha
#   PNG (fundo transparente) — aqui só garante o tile 100% coberto.
# - CONTÍNUAS → JPEG (fica o padrão): o PNG sairia 1,2–4× maior (elevação
#   ~4×, PTL ~3×, declive ~1,2–1,7×, luzes/worldpop/desmorro ~1,5–1,8×) sem
#   ganho visível — rampa suave em q95 (e as de cinza vêm em JPEG de 1 canal,
#   sem croma). A composição `dem=ee` idem (~3× maior em PNG).
# Mudou o conjunto → bumpe EE_LAYERS_VERSION (o formato muda os px servidos).
PNG_LAYERS = {
    "aridez-disc", "mapbiomas-2023", "mapbiomas-1985", "claro3g",
    "eleicoes-cart", "eleicoes-terr", "worldpop-grade", "rios",
}


def layer_param_sig(layer, p, z=None):
    """Parte da chave (mapid E ETag) que depende dos params — só o que a camada
    realmente usa, para slider de elevação não invalidar camada estática. A
    grade populacional depende do ZOOM (célula efetiva, ver pop_cell_at): com
    z, a chave leva a célula efetiva — os tamanhos pedidos que dão a mesma
    célula naquele zoom compartilham mapid e cache."""
    dep = LAYERS[layer][1]
    if dep == "elev":
        return f"e={p['elev_min']:.3f},{p['elev_max']:.3f}&c={p['cycles']}"
    if dep == "slope":
        return f"s={p['slope_max']:.6f}&g={p['gamma']:.3f}"
    if dep == "ptl":
        return f"psd={p['ptl_sd']:.2f}&pk={p['ptl_kernel']:.0f}"
    if dep == "pop":
        shape = p.get("pop_shape", "sq")
        scale = f"&pmn={p['pop_min']}&pmx={p['pop_max']}"
        if shape == "hex":
            scale = "&ps=hex" + scale
        if z is None:
            return f"pc={p['pop_cell']}" + scale
        cell = pop_cell_at(p["pop_cell"], z, shape)
        if shape == "hex":   # grade de trabalho = f(zoom) até o teto
            scale = f"&pw={pop_hex_work_m(cell, z):.2f}" + scale
        return f"pcm={cell:.0f}" + scale
    return ""


def fetch_layer_tile(layer, z, x, y, p):
    """Tile de uma camada do registry (bytes: PNG nas PNG_LAYERS, senão JPEG
    em tile opaco), ou levanta (→ transparente)."""
    _ensure_init()
    if LAYERS[layer][1] == "pop":
        cell = pop_cell_at(p["pop_cell"], z, p.get("pop_shape", "sq"))
        p = dict(p, pop_cell_m=cell, pop_work_m=pop_hex_work_m(cell, z))
    key = f"ly/{layer}/v{EE_LAYERS_VERSION}?{layer_param_sig(layer, p, z)}"
    now = time.monotonic()

    ent = _mapids.get(key)
    if not ent or ent[1] <= now:
        with _lock:
            ent = _mapids.get(key)
            if not ent or ent[1] <= now:
                map_id = _layer_map_id(layer, p)
                ent = (map_id["tile_fetcher"].url_format, now + MAPID_TTL_S)
                _mapids[key] = ent
                _mapids.move_to_end(key)
                while len(_mapids) > MAPID_CACHE_MAX:
                    _mapids.popitem(last=False)

    return _fetch_tile_bytes(ent[0].format(z=z, x=x, y=y), timeout=_LAYER_TILE_TIMEOUT_S)


def _layer_map_id(layer, p):
    """getMapId da camada (chamado sob _lock). Na grade populacional, CRS que
    o EE não sabe ler → próximo da POP_GRID_CRS (uma vez por processo; o
    escolhido fica). Qualquer outra falha sobe (→ tile transparente, retry)."""
    global _pop_crs_idx
    while True:
        try:
            return LAYERS[layer][0](p).getMapId(
                {"format": "png"} if layer in PNG_LAYERS else {})
        except Exception as exc:  # noqa: BLE001 — ee.EEException, sem importar ee aqui
            msg = str(exc)   # visto: "Projection: The CRS of a map projection could not be parsed."
            crs_err = "CRS" in msg and any(t in msg for t in ("parse", "nknown", "upport"))
            if (LAYERS[layer][1] != "pop" or not crs_err
                    or _pop_crs_idx >= len(POP_GRID_CRS) - 1):
                raise
            print(f"[ee] grade populacional: CRS #{_pop_crs_idx} recusado ({exc}); "
                  f"tentando #{_pop_crs_idx + 1}", flush=True)
            _pop_crs_idx += 1
