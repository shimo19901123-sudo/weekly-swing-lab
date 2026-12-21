const assert=require('node:assert/strict'), vm=require('node:vm'),fs=require('node:fs');
const html=fs.readFileSync('index.html','utf8'), manifest=JSON.parse(fs.readFileSync('manifest.webmanifest','utf8'));
assert.equal(manifest.display,'standalone');assert.equal(manifest.scope,'./');assert.equal(manifest.id,'./');
assert.match(html,/serviceWorker\.register\('\.\/sw\.js'/);
assert.match(html,/最新金曜ランキング未取得/);
const listeners={}, offline={body:'offline'};
let online=true, fetched=0, deleted=[];
const self={registration:{scope:'https://example.test/weekly/'},location:{origin:'https://example.test'},
 addEventListener:(name,cb)=>listeners[name]=cb,skipWaiting:async()=>{},clients:{claim:async()=>{}}};
vm.runInNewContext(fs.readFileSync('sw.js','utf8'),{self,URL,Request,Response,
 caches:{open:async()=>({add:async()=>{}}),keys:async()=>['other-cache','weekly-swing-lab-offline-old'],delete:async k=>deleted.push(k),match:async()=>offline},
 fetch:async()=>{fetched++;if(!online)throw Error('Offline');return {body:'fresh'};}});
async function run(){
 let promise;listeners.install({waitUntil:p=>promise=p});await promise;
 listeners.activate({waitUntil:p=>promise=p});await promise;assert.deepEqual(deleted,['weekly-swing-lab-offline-old']);
 const request=(path,mode)=>{let response;listeners.fetch({request:{method:'GET',mode,url:'https://example.test/weekly/'+path},respondWith:p=>response=p});return response};
 assert.equal(request('data.json','cors'),undefined);assert.equal(fetched,0);
 assert.equal((await request('','navigate')).body,'fresh');online=false;
 assert.equal(await request('','navigate'),offline);
 assert.equal(request('picks.json','same-origin'),undefined);
 console.log('PWA scope, uncached financial data, online/offline navigation and cache isolation passed');
}
run().catch(e=>{console.error(e);process.exitCode=1});

const code=html.match(/<script>\s*('use strict';[\s\S]*?)<\/script>/)[1];
const snippet=(a,b)=>code.slice(code.indexOf(a),code.indexOf(b));
const bar={};let nextDate='2026-12-18',fail=false,downloads=0;
const c={data:{asOf:'2026-12-04',candidates:[]},archive:[],document:{hidden:false,activeElement:null},
 $:id=>id==='editor'?{classList:{contains:()=>true}}:bar,location:{protocol:'https:'},navigator:{onLine:true},
 Date,AbortController,setTimeout,clearTimeout,latestFridayJst:()=> '2026-12-18',
 fetch:async url=>{downloads++;if(fail)throw Error('network');return {ok:true,json:async()=>url.startsWith('./archive')?[]:{asOf:nextDate,candidates:[]}}},
 validate:()=>{},persist:()=>{},restoreWeek:()=>{},loadReviews:async(auto,commit)=>{commit();return true}};
c.liveData=c.data;
vm.createContext(c);
vm.runInContext(snippet('async function fetchJsonOr','function dailySafeNum')+snippet('let refreshTask=','function validate(o)'),c);
(async()=>{
 const p=vm.runInContext('refresh()',c),q=vm.runInContext('refresh()',c);assert.equal(p,q);assert.equal(await p,true);assert.equal(c.data.asOf,'2026-12-18');assert.equal(downloads,2);
 c.data={asOf:'2026-12-04',candidates:[]};nextDate='2026-12-25';
 assert.equal(await vm.runInContext('refresh()',c),true);assert.equal(c.data.asOf,'2026-12-04');assert.equal(c.liveData.asOf,'2026-12-25');
 fail=true;assert.equal(await vm.runInContext('refresh()',c),false);assert.equal(c.liveData.asOf,'2026-12-25');assert.match(bar.textContent,/読込失敗/);
 console.log('Refresh coalescing, current/historic week and failure retention passed');
})().catch(e=>{console.error(e);process.exitCode=1});
