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

const irCtx={URL:require('node:url').URL};
vm.createContext(irCtx);
vm.runInContext(snippet('function validIRReview','function verdict('),irCtx);
const review={earningsVerified:true,earningsReviewBasis:'manual_official_ir',verifiedOn:'2026-12-06',
  earningsReviewStart:'2026-12-07',earningsReviewEnd:'2026-12-11',earningsReviewSource:'https://example.com/ir'};
const check=(z,cutoff='2026-12-06')=>irCtx.validIRReview(z,'2026-12-04','2026-12-07','2026-12-11',cutoff);
assert.equal(check(review),true);
assert.equal(check({...review,earningsReviewEnd:'2026-12-10'}),false);
assert.equal(check({...review,earningsReviewSource:'http://example.com/ir'}),false);
assert.equal(check({...review,earningsReviewSource:'https://user:pass@example.com/ir'}),false);
assert.equal(check(review,'2026-12-05'),false);
console.log('IR review URL, date, period and cutoff checks passed');

// Keep PWA checks in the existing read-only CI entry point.
require('./check_pwa.cjs');
