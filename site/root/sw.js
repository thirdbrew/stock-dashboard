// The service worker of the public site. It keeps the page's own files so the app opens when the
// phone is offline. Data files are never kept: they are always fetched fresh.
// It runs in its own scope (self), not in the page, and it is not loaded by the page template.
var CACHE = "stockdash-shell-v3";
var PREFIX = "stockdash-shell-";
var SHELL = ["./", "index.html", "static/style.css", "static/layout.js", "static/app.js",
             "static/focus_chart.js", "static/market_data.js", "static/market.js", "static/motion.js",
             "manifest.webmanifest", "static/icons/icon-192.png",
             "static/icons/icon-512.png"];

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE).then(function (cache) {
      return cache.addAll(SHELL);
    }).then(function () {
      return self.skipWaiting();
    })
  );
});

// an older shell cache goes when a newer worker takes over; caches of other names are left alone
self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys().then(function (names) {
      return Promise.all(names.filter(function (name) {
        return name.indexOf(PREFIX) === 0 && name !== CACHE;
      }).map(function (name) {
        return caches.delete(name);
      }));
    }).then(function () {
      return self.clients.claim();
    })
  );
});

// network first: the network's reply is returned and a copy kept; when the network fails the kept
// copy is returned, and a page visit with nothing kept gets the kept index page
self.addEventListener("fetch", function (event) {
  var request = event.request;
  var scope = self.registration.scope;
  if (request.method !== "GET" || request.url.indexOf(scope) !== 0) { return; }
  if (request.url.slice(scope.length).indexOf("data/") === 0) { return; }
  event.respondWith(
    fetch(request).then(function (response) {
      if (response && response.ok) {
        var copy = response.clone();
        // kept alive until the copy is stored; a failed write is dropped and never reaches the page
        event.waitUntil(
          caches.open(CACHE).then(function (cache) {
            return cache.put(request, copy);
          }).catch(function () {})
        );
      }
      return response;
    }).catch(function () {
      return caches.match(request).then(function (kept) {
        if (kept) { return kept; }
        if (request.mode === "navigate") { return caches.match("index.html"); }
        return Promise.reject(new Error("offline"));
      });
    })
  );
});
