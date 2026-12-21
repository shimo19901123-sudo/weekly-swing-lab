'use strict';
// Cache only the offline explanation. No quotes, rankings, records, API keys, or app HTML.
const CACHE='weekly-swing-lab-offline-v1';
const OFFLINE=new URL('offline.html',self.registration.scope).href;
self.addEventListener('install',event=>{
 event.waitUntil((async()=>{const cache=await caches.open(CACHE);await cache.add(new Request(OFFLINE,{cache:'reload'}));await self.skipWaiting()})());
});
self.addEventListener('activate',event=>{
 event.waitUntil((async()=>{for(const key of await caches.keys())if(key.startsWith('weekly-swing-lab-offline-')&&key!==CACHE)await caches.delete(key);await self.clients.claim()})());
});
self.addEventListener('fetch',event=>{
 const req=event.request,url=new URL(req.url);
 if(req.method!=='GET'||req.mode!=='navigate'||url.origin!==self.location.origin||!url.href.startsWith(self.registration.scope))return;
 event.respondWith((async()=>{try{return await fetch(req,{cache:'no-store'})}catch{
  return (await caches.match(OFFLINE,{cacheName:CACHE}))||new Response('Offline: reconnect and reload.',{status:503,headers:{'Content-Type':'text/plain; charset=utf-8'}});
 }})());
});
