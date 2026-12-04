/* The board's service worker (UX phase 4).

   It exists for two things: making the board installable, and showing a
   page that says "offline" instead of the browser's dinosaur. It caches no
   data and no script: offers and ratings belong to the signed-in account,
   and a cached `board.js` against a newer server is exactly the stale-file
   bug `revalidate_files` was written against. So every request goes to the
   network as before; only a page navigation that fails gets the offline
   page. Bump VERSION when offline.html changes. */
"use strict";

var VERSION = "jh-offline-2";
var OFFLINE = "/board/offline";
var KEEP = [OFFLINE, "/board/icon-192.png"];

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(VERSION)
      .then(function (cache) { return cache.addAll(KEEP); })
      .then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys()
      .then(function (names) {
        return Promise.all(names.filter(function (name) { return name !== VERSION; })
          .map(function (name) { return caches.delete(name); }));
      })
      .then(function () { return self.clients.claim(); })
  );
});

self.addEventListener("fetch", function (event) {
  var request = event.request;
  if (request.method !== "GET") return;
  // The offline page's own icon: from the network, else the copy kept.
  if (KEEP.indexOf(new URL(request.url).pathname) > 0) {
    event.respondWith(fetch(request).catch(function () {
      return caches.match(request, { cacheName: VERSION, ignoreSearch: true }).then(function (kept) {
        return kept || Response.error();
      });
    }));
    return;
  }
  if (request.mode !== "navigate") return;
  event.respondWith(
    fetch(request).catch(function () {
      return caches.match(OFFLINE, { cacheName: VERSION }).then(function (page) {
        return page || Response.error();
      });
    })
  );
});
