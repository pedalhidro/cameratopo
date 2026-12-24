# Câmera Topográfica (cameratopo)

Tile server XYZ de relevo + UI Leaflet, repo próprio da org (extraído do
`amora/` com história preservada; o amora só **consome** os tiles como camada).
Elevação (FABDEM global ~30 m, COGs no R2 em `fabdem.pedalhidrografi.co`, tiles
na raiz / DEM-SP ~5 m em `telhas.pedalhidrografi.co`) vira cor pela paleta
cíclica **cmocean.phase**,
multiplicada por um realce de declividade branco→preto γ-corrigido. A matemática
é um porte servidor do app de Google Earth Engine — **`ee-cameratopo.js` é a
referência canônica do comportamento-alvo** (não roda aqui; documentação viva).

- `server.py` — Flask: `GET /{z}/{x}/{y}.png` (tiles), `GET /` + `/index.html`
  (UI), `GET /docs` (documentação da API de telhas — `web/docs.html`, estática e
  legível sem JS; mudou parâmetro/default/camada EE, atualize a página e o
  `llms.txt`), `GET /vendor/<p>`, `GET /stats` (percentis por bbox), `GET /health`,
  `GET /terrain/{z}/{x}/{y}.png?dem=` (terreno do modo 3D, ver abaixo),
  `GET /field/{z}/{x}/{y}.png?dem=&ss=` (campos pro navegador colorir).
  Tile ainda na fila cujo cliente já desistiu (`_client_gone`, espia o socket
  do gunicorn) NÃO é renderizado → 499 no-store: tile cancelado (pan, camada
  trocada) enchia a fila de render inútil na frente dos tiles que importam.
- `render.py` — leitura de COG (rio-tiler//vsicurl) + declividade + paleta.
- `creditos.py` — **uso ao vivo** → créditos públicos (ver "Gotchas de infra"):
  conta todo pedido que chega ao servidor e os tiles de relevo fino
  renderizados, e informa os totais à caixa comum (`POST /pool/use` do atencao).
- `ee_source.py` — fonte `dem=ee`: a MESMA composição como expressão Earth
  Engine (getMapId + proxy dos PNGs; a referência canônica rodando de verdade).
  Auth por ADC — **nenhum segredo no repo**: no Cloud Run, deploy com
  `--service-account` de uma SA com `roles/earthengine.writer` (o getMapId
  precisa de `earthengine.maps.create`, que o viewer NÃO tem) +
  `serviceusage.serviceUsageConsumer` num projeto REGISTRADO no EE
  (`CAMERATOPO_EE_PROJECT`, default `pedal-hidrografico`); local, ADC do
  gcloud. mapids expiram ~4 h → cache TTL 3 h com double-checked lock, LRU 64
  chaves quantizadas (mesma precisão do ETag — jitter de slider não cunha
  mapid). `slopeMax` é m/m; `ee.Terrain.slope` dá GRAUS → `tan(rad(·))` antes
  de normalizar. `/stats?dem=ee` usa os percentis do fabdem LOCAL (mesmos
  dados; zero quota EE). Sem costura por construção (params moram no mapid).
  Falha de EE/rede → tile transparente, como as outras fontes. Versão própria
  (`EE_VERSION`) na chave/ETag — bumpe ao mudar a expressão EE (independente do
  `RENDER_VERSION`). Também abriga o **registry de camadas** do app GEE
  (`LAYERS`, endpoint `/ee/<id>/{z}/{x}/{y}.png`, painel ⧉ da UI): MapBiomas,
  luzes, aridez, WorldPop, eleições, claro3g, PTL, desmorro, declives,
  elevação, rios — cada uma uma expressão EE já visualizada, mapid cacheado
  por (camada, params que ela USA — `layer_param_sig`). **Grade
  populacional** (`worldpop-grade`, `popCell` 1–50 km, hash `pc=`): WorldPop
  2025 somada em células de ÁREA IGUAL (cilíndrica equivalente, paralelo 30°
  = EASE-Grid 2.0, com transform explícito em metros da projeção — `atScale`
  mediria no equador e a célula não teria N² km²). O EE NÃO lê o código
  `EPSG:6933` ("CRS … could not be parsed" no getMapId): vai por WKT, com
  equivalentes em `POP_GRID_CRS` (`_layer_map_id` fica com o 1º aceito); entrada lida no nível da PIRÂMIDE (média) com ~16 px por lado de
  célula (escala exata do nível — escala intermediária com nearest pula px).
  ÚNICA camada que depende do ZOOM: célula < `POP_MIN_CELL_PX` px do tile no
  EQUADOR vira N·2^j km (mesma grade agregada; limiar igual em toda a grade =
  sem costura; sem isso 1 km em z3 = 25 M células/tile no EE) — por isso
  `layer_param_sig(…, z)` leva a célula EFETIVA (mapid/cache compartilhados
  entre tamanhos que coincidem no zoom). Cor LINEAR de `popMin` a `popMax`
  (hab/km², inteiros, hash `pmn=`/`pmx=`; slider de 2 alças PRÓPRIO,
  `wireDual` — dois `<input range>` sobrepostos deixam a alça de baixo
  inalcançável quando encostam). **Hexágonos** (`popShape=hex`, hash `pf=`):
  hexágono de MESMA área N² km² na mesma CEA; o EE não tem grade hexagonal →
  rótulo inteiro por px via aritmética (axial + arredondamento cúbico,
  `_pop_hex_label`) numa grade de TRABALHO de ~1 px de tela (px do tile no
  equador × cos 30°, teto célula/`POP_HEX_MAX_N`) e
  `reduceConnectedComponents(mean)` — `maxSize` ≥ altura do hexágono em px de
  trabalho, senão o EE MASCARA o objeto. A grade de trabalho depende do zoom →
  `pw=` na chave. Limiar de zoom afastado próprio (`POP_MIN_HEX_PX`, 4). Mude
  `POP_MIN_CELL_PX`/`POP_MIN_HEX_PX`, a paleta e o padrão da
  faixa JUNTO com `popCellAt`/`POP_PALETTE`/`DEFAULTS.popMin/Max` do
  index.html (controles e legenda DENTRO da linha da camada no ⧉). Versão própria
  (`EE_LAYERS_VERSION`) — bumpe JUNTO com `EE_LAYER_VERSION` do index.html ao
  mudar qualquer expressão de camada. Paletas inline (gena/ee-palettes,
  MapBiomas col. 9 oficial) — o Code Editor resolve via require(), aqui é
  literal. Falha de camada NÃO entra em cache (nem servidor nem navegador,
  max-age=60): o 1º tile de camada pesada (worldpop/desmorro) estoura timeout
  enquanto o EE computa, e cachear congelaria o buraco. **Assets privados**
  (claro3g, eleições — `projects/ee-danilolessa/assets/*`): no Cloud Run a SA
  `cameratopo-ee@` precisa de LEITURA nos assets (compartilhar no Code Editor
  ou `earthengine acl ch -u serviceAccount:…:R <asset>`); sem acesso → tile
  transparente. Local (ADC do dono) sempre funciona.
- `web/index.html` — a UI inteira (um só arquivo, sem build): Leaflet (+
  leaflet-rotate, GPL-3.0) e IBM Plex Mono **vendorados** em `web/vendor/`
  (nada de CDN), strings em PT, estado todo no hash da URL, crossfade de
  camadas de tile. Camadas do painel ⧉ com campo `xyz` no catálogo são tiles
  XYZ diretos, sem EE: os MTPI
  Pindorama 90m/Bacia do Paraná 30m (telhas.pedalhidrografi.co, os mesmos do
  amora — nativos até z10/z12 via `zmax`) e o MTPI global v0/v1/v2 (WebP no R2
  `mtpi.pedalhidrografi.co` — domínio próprio do bucket; nativo até z11, CORS liberado; os tiles saem com `Cache-Control: immutable` de 1 ano, então a URL leva `?r=N` — BUMPE o N a cada re-render do MTPI, senão o navegador segue com os tiles antigos). MTPI com `hd: true` =
  densidade de tela: 2D `detectRetina` com `maxNativeZoom = zmax − 1` (o
  Leaflet soma 1 ao zoom da URL e NÃO ao maxNativeZoom — sem o −1, 404 no
  topo); globo/3D `tileSize: 128`. Sem isso, 3×3 px de tela por px de tile no
  iPhone (borrado). Só em tile estático de DADO: camada EE/relevo em hd = 4×
  renders no servidor; mapa com rótulo em hd = letra miúda.
  **XYZ personalizadas** ("＋ camada XYZ" no fim do ⧉): entram no catálogo com
  `custom: true`, id = "u" + FNV-1a da URL (estável, sem renumerar o `ly=`),
  moram no hash (`xyz=` rótulo|url|zmax, campos em encodeURIComponent) —
  `setCustomLayers` ANTES do `ly=` no readHash; pilha-molde (`stackTemplate`)
  as põe logo abaixo de rios/desenhos; pane criado sob demanda (`applyStackZ`);
  objeto órfão podado no `syncEeLayers`. Só https com {z}{x}{y}. Rótulo vem de
  link alheio → SEMPRE `esc()` no HTML do painel. No globo/3D tile XYZ de outra
  origem sem CORS falha no WebGL (o `<img>` do 2D não liga): erro de fonte com
  status 0 → toast uma vez por camada.
  **Rotas GPX/GeoJSON**: arrastar o arquivo pro mapa (drop no `document`) ou
  "📂 abrir rota" no fim do ⧉ (o único caminho no iPhone; `<input type=file>`
  SEM `accept` — o iOS acinzenta .gpx) → `parseGpx`/`parseGeoJson` no navegador
  (nada vai ao servidor) → `addImported` = desenho comum via `commitShape`
  (popup com distância e ↑/↓ com histerese de 3 m, 💾 exporta com `name` e
  estilo, que voltam no reimport). Desenhos aparecem no globo/3D SÓ LEITURA
  (`sync3dDrawings`: fonte GeoJSON `desenhos` + `d-fill/d-line/d-pt` na posição
  da pilha ⧉, drapeados no terreno); toda mudança em `drawnShapes` chama
  `drawingsChanged()` (setData só então). É um **PWA**: `web/manifest.json` + `web/sw.js` (shell
  stale-while-revalidate; tiles/stats SÓ rede) + ícones renderizados pelo
  próprio render.py. **Bump do `VERSION` do sw.js em QUALQUER mudança de
  arquivo servido** (convenção do workspace) — além do par
  RENDER/TILE_VERSION quando pixels mudarem.
- **Relevo colorido NO NAVEGADOR** (fontes fabdem/sp; `ee` segue PNG pronto):
  `/field/` entrega os CAMPOS (`render_fields` = tudo que era caro no
  `render_tile`, que agora é `render_fields` + `shade`) num PNG RGB OPACO
  256×512 — elevação Terrarium (1/16 m) em cima; declividade em LOG (2%,
  piso 1e-6) + máscara embaixo. Opaco de propósito: canvas pré-multiplica
  alfa. O `FieldLayer` (index.html) decodifica e pinta = `shade()` em JS
  (LUT de γ por código); mudar faixa/declive/γ/ciclos (e o auto a cada pan) só
  repinta — zero pedido. Paridade medida vs o PNG do servidor: ≤3 níveis.
  O encoding é CONTRATO: `FIELD_*` do render.py ↔ `FIELD_*` do index.html,
  bump de `FIELD_VERSION` nos dois. O PNG /{z}/{x}/{y}.png continua (amora,
  "Copiar URL telhas", camada do 3D).
- **Carregamento no cliente** (cada item já foi bug):
  - `LeanTileLayer`: depois de cada `_update` cancela tile AINDA CARREGANDO fora
    da vista — o `keepBuffer` do Leaflet poupa também o que nem chegou, e
    arrastar o mapa enfileirava dezenas de tiles renderizados à toa.
  - Tile de canvas precisa de `complete` (como `<img>`): o `_abortLoading` do
    Leaflet no zoom remove todo tile de outro zoom com `!complete` — sem isso o
    zoom jogava fora os tiles prontos e não reaproveitava pai/filhos.
  - Prévia (`ensurePreview`): até 2 zooms abaixo do zoom que o relevo PEDE
    (retina pede +1), nunca abaixo de `PREVIEW_MIN_Z` (hoje 0 pra todas as
    fontes: o tier de 500 m dá relevo FABDEM em qualquer zoom; se um tier sair
    de `ready`, suba o piso junto); recriada quando o deslocamento muda. PORTEIRA
    (`afterPreview`): os tiles cheios esperam a prévia do lote (ou 2,5 s).
- **Celular (iPhone) — cada item já foi bug:**
  - `viewport-fit=cover` + status bar `black-translucent`: a página desenha
    SOB o notch e o home indicator. Tudo que é fixo nas bordas soma
    `var(--sat/--sar/--sab/--sal)` (= `env(safe-area-inset-*)`); cantos do
    Leaflet/MapLibre idem. Elemento novo colado na borda → some o inset.
  - Deitado (`max-height: 500px`, largura > 640) NÃO é desktop: painel vira
    coluna lateral de altura cheia, pilha de botões em 2 colunas.
  - Touch (`pointer: coarse`): alvos ≥ ~32–44 pt; sem Pointer Lock/atalhos;
    ajustes do 3D recolhidos; segurar botão = título num toast (o `title`
    não aparece no touch); `gesturestart` barrado (pinch dava zoom na página).
    Sem `backdrop-filter` nos controles sempre visíveis (re-blur a cada quadro).
  - Repintura do campo: só os tiles À VISTA no quadro; o resto numa fila de
    fundo (`paintGen`/`staleQ`). Tile descarregado zera o canvas
    (`width = height = 0`) — o WebKit conta canvas fora do DOM no teto de
    memória até o GC. MapLibre com `pixelRatio` ≤ 2 (3× com terreno fritava a GPU).
  - SW novo assumiu → pílula "Nova versão — toque para recarregar" (o PWA
    suspenso no iOS ficava velho indefinidamente).
- **Troca de fonte cancela a anterior** (`freezeRelief`): camada que sai de
  cena para de pedir tiles e aborta os pendentes; crossfade superado sai na
  hora. Antes cada troca de DEM enfileirava mais uma vista inteira
  (144 → 288 → 432). Relevo/⧉ com `updateWhenIdle: true` (sem tile varrido no
  arrasto).
- **Modos de visualização** (seletor 2D · 🌐 · 3D; hash `mode=2d|globe|3d`):
  **globo é o PADRÃO** — MapLibre em projeção `globe`, SEM terreno (nenhum
  pedido de `/terrain/`), visto de cima; o 3D é o MapLibre COM terreno, plano
  ou em globo (🌐 do painel, hash `globe=1`). `P.d3` = MapLibre ligado
  (mode ≠ 2d), `wantTerrain()`/`wantGlobe()` decidem o resto; body ganha
  `mode3d` (MapLibre) / `mode-terrain` (painel do 3D) / `mode-globe`.
  Compatibilidade: hash sem `mode` com `3d=1` → 3D; hash sem `mode` e sem
  `3d` (link antigo) → 2D; SÓ a visita sem hash cai no globo — já afastada
  (zoom em que o globo inteiro cabe: diâmetro ≈ 512·2^z3d/π px) e com faixa
  automática. Sem WebGL → 2D. O MapLibre está no shell do SW.
- **Modo 3D** (botão 3D): MapLibre GL 5.24 **vendorado** em
  `web/vendor/maplibre-gl/` e carregado quando o modo é globo ou 3D. O Leaflet segue como
  mapa mestre (hash, /stats, busca, 📍) e no 3D fica SEM camadas de tile
  (`in3d` no `syncEeLayers` — senão o servidor renderiza tudo duas vezes);
  acompanha a câmera do MapLibre no moveend. z3d = z2d − 1 (mundo de 512 vs
  256 px); bearing3d = −bearing2d (leaflet-rotate gira horário). Terreno =
  `/terrain/` em **Terrarium** do DEM selecionado (`ee` → FABDEM; `sp`
  completa fora da cobertura com FABDEM, senão a borda vira penhasco). Tile de
  terreno **NUNCA transparente**: o MapLibre lê (0,0,0) como −32768 m. Nada
  lido (oceano OU falha de R2 — indistinguíveis) → plano a 0 m com max-age=60
  e sem cache. `TERRAIN_VERSION` (render.py) e `TERRAIN_VERSION` do
  index.html andam JUNTOS; `TERRAIN_MAXZOOM` idem. Controles: exagero
  vertical e campo de visão (`setVerticalFieldOfView`), ambos no hash; pad
  de câmera (segurar = rAF com taxa/s: mover relativo ao bearing; girar e
  inclinar em PRIMEIRA PESSOA — `lookAround` mantém a câmera no mesmo x-y-z,
  centro recolocado na nova linha de visada e corrigido pelo erro medido
  contra uma âncora do toque (`pinCamera`), sem deriva; o arrasto do mouse
  segue orbitando; FOV age como LENTE — `applyFov` anota a câmera, muda o FOV
  e `pinCamera` a devolve (o MapLibre recuava/avançava a câmera);
  teclado W/S A/D Q/Z E/C 1/3 por `e.code`, ações combináveis num Set;
  "Velocidade" (`P.spd`, ×0,1–×10, hash `spd`) escala o dt do pad/teclado;
  modo mouse/FPS (M): Pointer Lock no canvas, deltas acumulados e aplicados
  1×/quadro via lookAround (observador parado), Leaflet só sincroniza na
  saída; "no chão" (G): o hook fixa a câmera em chão sob ela + `walkH` (Q/Z
  mudam walkH), soltar recalcula o centerLift pra ficar onde está. O CHÃO SOB
  A CÂMERA vem de `groundAt` (nosso /terrain/ amostrado, cache, × exagero):
  o terreno do MapLibre só tem tiles À VISTA e devolve 0 fora deles — olhando
  pro horizonte, o chão sob o observador saía 0 e o "no chão" afundava pro mar; altitude move a câmera na VERTICAL deslocando a altura do centro
  — `centerLift` — zoom aproximava do centro). Inclinação 0–90°: centro LIVRE
  (`centerClampedToGround: false`) + `transformCameraUpdate:
  keepCameraAboveGround` (altura do centro = máx(chão do centro + centerLift,
  o que deixa a câmera ≥ 30 m acima do chão sob ela)); o hook só roda em
  gesto/jumpTo, então `settleCamera()` no load e a cada idle (só se mudar —
  jumpTo vazio faria loop move→idle). Sem isso, em 90° a câmera ficava na
  altura do chão do alvo, dentro do relevo exagerado. FOV mexe no LOD dos tiles: `applyTileLod` ajusta
  `setSourceTileLodParams` pra penalidade de tile inclinado ficar = 1 em
  qualquer FOV (senão 5° pedia tiles 1–2 zooms abaixo = borrado). **Globo**
  (🌐, hash `globe=1`): `setProjection({type: "globe"})` do MapLibre 5 — os
  mesmos tiles Mercator reprojetados na GPU, nada no servidor; volta a
  Mercator sozinho perto do chão (~z12). No globo `getCameraAltitude()` devolve
  NULL (MapLibre 5.24): TODA leitura de altitude passa por `camAlt(tr)` (cai
  pro `_mercatorTransform` interno, que fica sincronizado) — null virava NaN no
  `pinCamera` → `jumpTo({elevation: NaN})` → exceção no `_calcMatrices`. Estilo com `transition: {duration: 0}` + 
  `freeRtt()` após mudar paint: com terreno as camadas viram textura cacheada
  (RTT) capturada no 1º quadro da transição — a opacidade ficava um passo
  atrasada.
- Deploy: Cloud Run, projeto `pedal-hidrografico`, serviço `cameratopo`
  (`gcloud run deploy cameratopo --source . --region southamerica-east1
  --allow-unauthenticated --cpu 2 --memory 1Gi --min-instances 0 --max-instances 10 --concurrency 40
  --service-account cameratopo-ee@pedal-hidrografico.iam.gserviceaccount.com`
  — a SA é o que dá ADC com acesso ao EE pra fonte `dem=ee`).
  Sem auth por design (igual ao resto do ecossistema).
  **CI/CD**: `.github/workflows/deploy.yml` roda esse MESMO comando a cada push
  na `main` (WIF sem chave, SA `gh-deploy`; inerte até o setup do cabeçalho
  do arquivo). Mudou um flag do deploy → mude nos DOIS lugares.

## Invariantes do render — NÃO regredir (cada um já foi bug)

- **Tiles sem costura é um MUST.** Os parâmetros de normalização
  (elevMin/elevMax/slopeMax) têm que ser CONSTANTES em toda a grade num dado
  instante. Por isso: o `auto` do servidor resolve os percentis UMA vez sob
  `_auto_lock` (double-checked — resolver fora do lock deixava threads frias
  divergirem entre real e fallback = costura); a UI congela NÚMEROS explícitos
  vindos do `/stats` na querystring (adaptável à tela E uniforme).
- **Declividade é derivada ~na resolução NATIVA do DEM, sempre** (como o GEE:
  `setDefaultProjection(nativo)` + `ee.Terrain.slope` + pirâmide `mean`):
  - Zoom-in: ler 256 px só interpola, e a declividade de superfície interpolada
    é constante por célula → **grade**. Lê ~1 px/célula nativa e amplia.
  - Zoom-out: decimar a elevação ANTES de derivar declividade serrilha (moiré)
    e apaga textura. Superamostra até `ss` (≤ `SS_HARD_MAX`), lê por ÁREA
    (`average`) quando decima de verdade, reduz o campo por média (BOX).
  - A ampliação amostra DENTRO do array bufferizado por coordenada
    (`_bilinear_from_buffered`) — recortar o buffer antes de ampliar grampeia a
    borda e cada tile amplia isolado → degrau em toda emenda de 256 px.
- **A reamostragem tem que chegar ao WARP**: os dois DEMs são EPSG:4326, e o
  rio-tiler lê por um WarpedVRT já na resolução de saída — quem reamostra é o
  `reproject_method` (default `nearest`!), não o `resampling_method`. Passar
  só este último fazia o nearest pular 1 coluna a cada ~4 px e 1 linha a cada
  ~7 (633→512 em z11) → GRADE fina na declividade de todo tile. `read_dem_tile`
  passa o mesmo método aos dois.
- **`read_size` é POTÊNCIA DE 2** (`_pow2_floor`), nunca `round(native_px)`:
  `native_px` depende da latitude e o arredondamento oscilava entre linhas de
  tiles vizinhas (37/38 em z15) → grades de leitura diferentes → a declividade
  (derivada!) dava degrau na emenda. Potência de 2 = grade constante por zoom em
  faixas largas de latitude + reamostragens exatas (2^k divide 256).
- **`slopeMax` automático sai da declividade NATIVA** (`_slope_pct_native`,
  janelas nativas amostradas em paralelo): declividade depende da ESCALA — o
  p98 de um DEM decimado sai ~2× menor, satura o relevo em preto e transforma o
  ruído das áreas planas em grade. Elevação segue p5/p80 (o EE usa p2/p98, mas
  p5/p80 é o contraste escolhido).
- **`RENDER_VERSION` (render.py) e `TILE_VERSION` (web/index.html) andam
  JUNTOS** — bumpe os dois em qualquer mudança que altere pixels. Os tiles têm
  `Cache-Control` de 7 dias: o ETag sozinho NÃO fura o max-age (o navegador nem
  revalida), então sem o `v=` novo na URL o usuário continua vendo os PNGs
  antigos — inclusive "depois do fix".
- **Tiers de resolução reduzida** (`TIERS` no render.py, cada um com `ready`;
  o de 500 m tem o MAR gravado como 0 — não nodata —, e o /stats o exclui; gerados por
  `tools/export_fabdem_tier.py` no EE → `gs://telhas/dem/<nome>/`, lidos (como o DEM-SP)
  direto de storage.googleapis.com — mesma região do Cloud Run = transferência
  grátis; o EE não exporta pro R2): 500 m
  global (4×2 arquivos de 90°) e 90 m América do Sul (arquivos de 10°). Banda 1
  = média da elevação, banda 2 = média da declividade NATIVA (tan ×10000) —
  derivada no grid de 30 m e só depois agregada (invariante acima); o render
  NÃO deriva nada do tier (sem buffer, média de área = sem costura). Por tile:
  o tier mais GROSSO, `ready`, com ≥ 256 px (px de SAÍDA, não `ss` — não há
  declividade a derivar) que CONTÉM o tile inteiro, senão o mosaico nativo:
  z ≤ 8 → 500 m; z9–10 na AS → 90 m. O tier dá a declividade NATIVA média
  (medido: p50 ~3× a do mosaico em z8, que lê overview de 60 m) — coerente
  com z11+ e com o EE. Arquivos do EE: `<nome><linha>-<coluna>.tif` (SEM hífen
  depois do nome). Terreno 3D idem. Nomes dos arquivos = offsets em px do EE a partir da origem NO
  do tier. Mudou o tier → bumpe RENDER/TILE_VERSION e TERRAIN_VERSION.
- **Lacuna Armênia/Azerbaijão** (25 células): o GLO-30 PÚBLICO — base do FABDEM
  e do `COPERNICUS/DEM/GLO30` do EE — exclui os dois países. O bucket do R2 tem
  COP30 (DSM, não bare-earth) com o MESMO nome/grid dos FABDEM, listado na seção
  `# gap-cop30` do `fabdem_cells.txt` (fim do arquivo). z ≥ 9, terreno e /stats
  nativo já leem; o tier de 500 m (z ≤ 8) ganha um REMENDO só da lacuna:
  `tools/patch_tier_gap.py` calcula LOCAL, dos COGs do R2, um COG pequeno no
  mesmo grid (`TIERS[…]["patches"]`, listado ANTES dos arquivos principais — o
  mosaico pega o 1º pixel válido; fora da lacuna é nodata). Conferido numa
  célula FABDEM contra o tier do EE: elev |Δ| 0,25 m, declividade razão 0,999.
  Remendo novo: `ready: False` até o arquivo estar no bucket (senão
  DEMReadError), depois `ready: True` + bump RENDER/TILE_VERSION +
  TERRAIN_VERSION. (Reexportar o globo com `GAP=gs://…` no
  `export_fabdem_tier.py` também serve, mas é o globo inteiro.) A fonte `ee` segue
  sem os dois países (o EE não tem o dado). Emenda FABDEM↔COP30: degrau leve de
  textura (DSM × DTM, ~2× o |Δ| interior na linha da borda), sem desnível.
- **Mar = 0 m, falha ≠ mar** (FABDEM e EE): célula 1°×1° fora de
  `fabdem_cells.txt` (lista da coleção do EE + lacuna COP30; está no COPY do Dockerfile) é mar
  → 0 m sem pedido; nodata dentro de célula/tier também. COG que EXISTE e não
  leu → `DEMReadError` → resposta SEM cache (field 503, PNG transparente
  max-age 60). Nunca cachear falha como vazio/mar (ficaria 7 dias). E resposta
  de falha (`_png_response(…, max_age=…)`) vai SEM ETag: com a ETag (= hash da
  chave) do tile bom, navegador/borda da Cloudflare revalidavam a falha, o
  servidor dava 304 com max-age de 7 dias e o buraco ficava PRA SEMPRE (cada
  revalidação, novo 304). O prefixo `e2|` do `_etag` trocou todas as ETags
  pra desenvenenar o que já estava preso.
  `/stats` continua ignorando o mar (percentis só de terra).
- **`/stats` em zoom afastado usa o TIER**: viewport ≥ 1,5° (z ≤ 10) tira os
  percentis do tier que desenha esses zooms (`stats_tier_for` → `_tier_stats`:
  banda 1 p5/p80, banda 2 = declividade nativa média p98; mar fora), recortada
  à extensão do tier que cobre ≥ 50% da vista; aí o teto do endpoint sobe de
  5° pra 360° (o globo em ~0,5 s pelos menores overviews do tier de 500 m). Sem tier cobrindo, segue o caminho nativo (≤ 5°). Antes o `/stats`
  recusava viewport > 5° e o "auto" não funcionava em z ≤ 8.
- **Guardas de custo público**: mosaico FABDEM tem teto de span/nº de COGs por
  tile (`MOSAIC_MAX_*` → transparente; 6° e 49 COGs = z6 inteiro) — na prática
  só pesa com tier fora de `ready` ou `ss` alto, porque z ≤ 8 sai do tier;
  `/stats` tem `STATS_MAX_SPAN_DEG` (5°, 360° quando há tier cobrindo);
  `ss` clampa em `SS_HARD_MAX`. Parse de query defensivo (`math.isfinite` —
  `cycles=1e999` já derrubou com OverflowError, que `except ValueError` NÃO
  pega).

## Gotchas de infra

- **Módulo .py novo TEM que entrar no `COPY` do Dockerfile** (a lista é
  explícita): sem ele o import quebra SÓ no container → worker do gunicorn
  não sobe → 503 em tudo com o serviço `Ready` (mesmo sintoma do libexpat1;
  já aconteceu com um módulo de overlay, depois removido).
- **Dockerfile precisa de `libexpat1`** na `python:3.12-slim`: sem ela o
  `import rasterio` quebra, o worker do gunicorn nunca sobe e o Cloud Run
  responde 503 em tudo — com o serviço parecendo `Ready` (o master do gunicorn
  passa no probe TCP). Foi a causa do serviço nunca ter servido um tile.
- **Custo desta sessão** (pílula do rodapé "custo desta sessão ≈ R$ … · 🪙
  restam R$ …" + cartão): o SALDO vai em centavos, arredondado pra baixo
  (`brlLeft`, igual ao widget), pode ficar negativo ("saldo -R$ …") e, se os dois valores não cabem na pílula (320 px, saldo de
  milhares), fica só o saldo (`.tight`, medido no `renderCost`). É quanto ESTA aba tirou dos créditos públicos, pela
  MESMA tabela que debita a caixa comum — pedidos que chegaram ao servidor ×
  preço do pedido (`cameratopo`) + leituras do armazém de elevação × preço da
  leitura (`fabdem`). Os preços em vigor vêm do `/pool` (campo `prices`, via
  `poolSeen`); `COST.price` é só a reserva pra quando o saldo não foi lido e
  `COST.readsPerFine` (leituras por tile de relevo fino) = `assume.cameratopo.reads`
  do `prices.json` do atencao — mudar JUNTO (um teste de lá confere os três).
  O servidor carimba tile/API com `Server-Timing: app;dur, at;desc`
  (after_request) e põe `src;desc="r2|gcs"` quando RENDERIZA (hit de cache não
  manda) — `_storage_src`, mesma regra de tier do render; só `r2` (mosaico
  FABDEM de 30 m) tem preço por leitura. Cache do navegador e da borda da
  Cloudflare não chegam ao servidor: sem custo. É a conta do NAVEGADOR: quem tira
  do saldo é o servidor (uso ao vivo, abaixo), e o navegador não vê pedido
  abortado nem os arquivos da própria página. Acumulado por navegador em localStorage
  (`cameratopo-uso-v1`: [pedidos, tiles finos] por dia; o preço entra na
  exibição). O mesmo cartão mostra o saldo dos créditos (com "Recarregar com
  Pix") e o custo REAL do serviço inteiro (líquido das franquias, sem margem),
  lido pelo navegador do JSON público do painel **gastos-nuvem**
  (`abiru.to/gastos-nuvem/data/costs.json`, CORS `*`, 1×/dia; casos
  `cameratopo` = Cloud Run e `fabdem` = R2, este dividido com
  simujaules/amora), em R$ pela PTAX de venda do BCB (`/fx`, cache 6 h). O
  antigo `/costs` (BigQuery) foi removido: exigia IAM de BigQuery na SA que
  nunca foi concedido (403) e não via o R2.
- **Créditos públicos da Abirutolândia** (a caixa comum que mantém a
  Abirutolândia — o conjunto destes sites — em operação contínua; paga a nuvem de todos; o
  serviço mora no repo `atencao`, em `/pool`): `web/vendor/atencao/creditos.js`
  + `.css` são CÓPIAS do `client/` de lá — mude lá e copie. O widget lê o
  saldo, mostra o aviso (amarelo < R$ 50, vermelho < R$ 10) e o formulário de
  Pix, e chama `applyPool(level)`. O saldo cai o dia todo: cada dia custa o uso
  MEDIDO ou, enquanto a medida não chega, uma estimativa (`rate`, média dos
  últimos dias medidos) — menos a parte da Câmera Topográfica, que sai pelo uso
  que o servidor informa ao vivo —, e pode ficar negativo, até −R$ 10. Saldo zerado ou negativo (`"empty"`) → só o BÁSICO: mapa
  2D, bases e relevo até o tier de 500 m (`POOL_RELIEF_Z`); globo, 3D, outras
  fontes, camadas do ⧉, XYZ, desenho e rotas ficam desligados (`POOL_OFF`,
  guardas `poolNudge()` em `setMode`/`setDrawMode`/…) e voltam NA HORA quando
  o Pix é confirmado. `poolEmpty`/`poolWish` são declarados cedo, junto do
  `readHash()` (TDZ: `reliefOpts` e `syncEeLayers` os leem no boot); o hash
  guarda o modo/fonte que a pessoa QUERIA. Sem leitura do saldo nada é
  desligado. O limite é só na página: o servidor ainda atende pedido direto.
- **Uso ao vivo** (`creditos.py`): o servidor conta TODO pedido que chega nele
  (`hit()` no before_request — é o que o Cloud Run cobra) e, deles, os que
  renderizaram relevo fino (`fine()` quando `g.storage_src == "r2"`), e manda os
  TOTAIS desde que o processo subiu, com um `ID` aleatório do processo, ao
  `POST /pool/use` do atencao. Lá só o que é novo é descontado (aviso repetido,
  atrasado ou perdido não duplica nem some), e a partir do 1º aviso as linhas
  `cameratopo` e `fabdem` saem da estimativa diária da caixa. Autenticação SEM
  segredo: token de identidade da SA `cameratopo-ee@` pego no servidor de
  metadados (audiência = a URL da caixa); a caixa confere assinatura do Google
  e o e-mail (`METER_CAMERATOPO` no `wrangler.toml` de lá) — trocou a SA do
  deploy, troque lá. **O Cloud Run só dá CPU durante um pedido**: timer não
  serve. O aviso sai (a) numa thread a cada pedido, se passou `FLUSH_S` (15 s)
  do último; (b) dentro do `POST /use`, que a PÁGINA chama `USE_SETTLE` (3 s)
  depois do último tile (no máx. 1×/15 s, só se o `/pool` traz
  `live.cameratopo`; ao esconder a aba vai por `sendBeacon`) e em seguida relê
  o saldo (`creditos.refresh(true)`) — é isso que faz o rodapé cair durante a
  sessão; (c) no `atexit`, se der tempo. `USE_MIN_S` (2 s, servidor) tem que ser
  MENOR que `USE_SETTLE` (página). Falha de aviso nunca atrasa nem derruba tile
  (timeout 3 s, erro engolido, log JSON "cameratopo pool report failed" 1×/min).
  Fora do Cloud Run (sem `K_SERVICE`) fica desligado; `CAMERATOPO_POOL=off`
  desliga lá. Com mais de um worker do gunicorn (hoje 1) cada processo teria o
  seu `ID` — funciona, desde que sem `--preload`. Testes: `test/live.test.mjs`
  do atencao (o servidor de verdade roda com `CAMERATOPO_PYTHON=<python com os
  requirements>`).
- **Capacidade: `--max-instances 10`.** Com 4 × concurrency 40 = 160 pedidos
  em voo, uma única vista retina em z7 (~144 tiles lentos de mosaico) batia o
  teto e o Cloud Run respondia **429** (10–21% dos tiles nos logs). Sem
  instância mínima (custo): a UI avisa o cold start (`checkServerAwake`).
- **Memória: 1 GiB.** Com 512 MiB o serviço estourou (OOM, instância morta no
  meio dos renders → tile de 90 s + cold start) assim que o PNG parou de
  segurar o GIL (mais renders simultâneos) e o cache LRU guardava campos de
  ~170 KB. O cache agora tem teto em BYTES (`CAMERATOPO_CACHE_MB`, 64) e o
  `GDAL_CACHEMAX` é explícito no Dockerfile.
- **`gunicorn --workers 1`** (threads p/ concorrência) — convenção da casa.
  Com o PNG em `compress_level=1` (o `optimize=True` custava ~65 ms/tile e
  segurava o GIL) 1 worker escala bem até 4 vCPU (medido: 24 tiles z10 em
  1/2/4 núcleos ≈ 5,5/3,5/2,6 s; 4 workers ≈ 2,3 s) — depois disso o piso é a
  leitura do R2.
- **O Worker da Cloudflare reescreve `/` → `/index.html`** (mesma convenção do
  amora) e o proxy TEM que apontar pro host `*.run.app` (Cloud Run dá 404 com
  Host customizado). Por isso `index()` está registrado nos DOIS paths.
- `.env`/segredos: não há — o serviço é read-only sobre COGs públicos (o aviso
  de uso à caixa comum se autentica com a identidade da própria SA).

## Verificar antes de terminar

- `python -m py_compile server.py render.py`; `python render.py` (smoke test
  offline da matemática).
- Mudou pixel? Bump `RENDER_VERSION` + `TILE_VERSION` (par).
- Mudou a UI? Carregue no navegador (JS inline: `node --check` não pega TDZ —
  um `let` lido antes da declaração já abortou o boot silenciosamente).
- Costura é regressão clássica: teste com um stitch 3×3+ medindo |Δ| na
  fronteira vs gradiente interior (~1.0× = sem costura), em zoom de AMPLIAÇÃO
  (z14/z15) e de REDUÇÃO (z11), nos dois DEMs.
