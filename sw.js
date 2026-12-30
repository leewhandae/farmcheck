// 앱 화면을 휴대폰에 보관해 인터넷이 약한 우사에서도 열리게 합니다.
// 사이트 파일은 '새 것 먼저, 안 되면 보관본', 외부 도구(엑셀·Firebase·글꼴)는 '보관본 먼저'.
const CACHE = "farmcheck-v125";
const SHELL = ["./", "index.html", "ration-pc.html", "config.js", "pricevault.js", "milkprice.js", "manifest.webmanifest", "icon.svg", "icon-192.png", "apple-touch-icon.png"];
// 엑셀 읽기 도구는 화면이 뜰 때 안 불러오지만, 우사에서 인터넷 없이도 쓸 수 있게 미리 보관해 둡니다(실패해도 설치는 계속).
const LAZY = ["https://cdnjs.cloudflare.com/ajax/libs/xlsx/0.18.5/xlsx.full.min.js"];
self.addEventListener("install", e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL).then(() => c.addAll(LAZY).catch(() => {}))).then(() => self.skipWaiting())); });
self.addEventListener("activate", e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())); });
const STATIC = /^https:\/\/(cdnjs\.cloudflare\.com|www\.gstatic\.com\/firebasejs|fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net\/gh\/orioncactus)\//;
self.addEventListener("fetch", e => {
  const r = e.request; if (r.method !== "GET") return;
  const u = new URL(r.url);
  if (u.origin === location.origin) {
    // no-cache: 브라우저가 10분간 들고 있는 예전 화면 대신, 바뀐 것이 있는지 매번 확인합니다
    e.respondWith(fetch(r.url, { cache: "no-cache" }).then(res => { if (res.ok) { const c = res.clone(); caches.open(CACHE).then(x => x.put(u.origin + u.pathname, c)); } return res; })
      .catch(() => caches.match(r, { ignoreSearch: true }).then(m => m || caches.match("index.html"))));
  } else if (STATIC.test(r.url)) {
    e.respondWith(caches.match(r).then(m => m || fetch(r).then(res => { const c = res.clone(); caches.open(CACHE).then(x => x.put(r, c)); return res; })));
  }
});
