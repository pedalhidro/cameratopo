/* Service worker da Câmera Topográfica.
 *
 * VERSION é monotônica — BUMPE em QUALQUER mudança nos arquivos servidos
 * (index.html, vendor, manifest, ícones), senão usuários ficam com o shell
 * antigo em cache (convenção da casa, ver CLAUDE.md do workspace).
 *
 * Estratégia:
 * - Shell (index, vendor, manifest, ícones): stale-while-revalidate — abre
 *   instantâneo (e offline), atualiza por baixo; a próxima visita pega o novo.
 * - Páginas que não são o shell (/docs): SÓ rede — navegação fora da raiz
 *   não pode cair no "./" do cache, senão abriria o mapa no lugar dela.
 * - Tiles (/{z}/{x}/{y}.png, /ee/…, /field/…, /terrain/…), /stats e hosts externos (OSM, Esri,
 *   Nominatim, EE): SÓ rede — têm cache HTTP próprio (Cache-Control de 7 dias
 *   + v= de cache-buster) e são grandes demais pra duplicar no CacheStorage.
 */
"use strict";

const VERSION = "69";
const CACHE = `cameratopo-v${VERSION}`;

const SHELL = [
  "./",
  "manifest.json",
  "icon-192.png",   // os de 512 (~350 KB) não: só a instalação usa, e ela os busca
  "vendor/leaflet/leaflet.css",
  "vendor/leaflet/leaflet.js",
  "vendor/leaflet-rotate/leaflet-rotate.js",
  "vendor/atencao/atencao.js",
  "vendor/atencao/creditos.js",
  "vendor/atencao/creditos.css",
  // globo é o modo PADRÃO: o MapLibre carrega em toda abertura → no shell
  "vendor/maplibre-gl/maplibre-gl.js",
  "vendor/maplibre-gl/maplibre-gl.css",
  "vendor/fonts/ibm-plex-mono-400.woff2",
  "vendor/fonts/ibm-plex-mono-500.woff2",
  "vendor/fonts/ibm-plex-mono-600.woff2",
  "vendor/fonts/ibm-plex-mono-700.woff2",
];

self.addEventListener("install", (e) => {
  e.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;               // externos: só rede
  if (/^\/(\d+\/\d+\/\d+\.png|ee\/|terrain\/|field\/|stats|fx|health)/.test(url.pathname)) return;  // tiles/campos/terreno/stats: só rede

  // Só a navegação pra RAIZ é o shell. Qualquer outra página (/docs, llms.txt
  // aberto na barra) vai pra rede: mapeada no "./", ela abriria o mapa no lugar
  // do documento pedido.
  if (req.mode === "navigate" && !/^\/(index\.html)?$/.test(url.pathname)) return;

  // Shell: stale-while-revalidate (navegações caem no "./")
  const key = req.mode === "navigate" ? "./" : req;
  e.respondWith(
    caches.open(CACHE).then(async (c) => {
      const cached = await c.match(key);
      const refresh = fetch(req)
        .then((res) => { if (res.ok) c.put(key, res.clone()); return res; })
        .catch(() => cached);
      return cached || refresh;
    })
  );
});
