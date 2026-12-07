const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync('index.html','utf8');
const script=html.match(/<script>\s*('use strict';[\s\S]*?)<\/script>/)[1];
const snippet=(a,b)=>script.slice(script.indexOf(a),script.indexOf(b));
const ctx={
  data:{asOf:'2026-12-04',candidates:[{code:'1111',name:'Altered name',close:999,mondayOpen:105}]},
  pickSnapshots:[{asOf:'2026-12-04',selectionMode:'pretrade_locked',pickedCodes:['2222','1111','3333'],universe:[{code:'1111',name:'Frozen name',close:100},{code:'2222',name:'Frozen only'}]}],
  gainTier:()=>0, sortedCandidates:()=>[{code:'PROVISIONAL'}], selected:[], verdict:()=> '条件確認済',
  esc:s=>String(s).replace(/</g,'&lt;')
};
vm.createContext(ctx);
vm.runInContext(snippet('function fixedWeek','function maSummary')+snippet('const methodLabels','function detailedThesis'),ctx);
assert.equal(vm.runInContext('choices().map(s=>s.code).join(",")',ctx),'2222,1111,3333');
assert.equal(vm.runInContext('choices()[1].close',ctx),100);
assert.equal(vm.runInContext('choices()[1].mondayOpen',ctx),105);
assert.equal(vm.runInContext('choices()[2]._snapshotMissing',ctx),true);
assert.equal(vm.runInContext('pickSnapshots[0].pickedCodes=[]; choices().length',ctx),0);
assert.equal(vm.runInContext('pickSnapshots=[]; choices()[0].code',ctx),'PROVISIONAL');
assert.match(vm.runInContext(`evidenceMarkup({asOf:'2026-12-04',items:[{key:'dow',status:'observed',detail:'<test>'}]},'2026-12-04')`,ctx),/ダウ理論<\/b>：確認値あり。&lt;test>/);
assert.match(vm.runInContext(`evidenceMarkup({asOf:'2026-11-27'},'2026-12-04')`,ctx),/事前保存されていません/);
