// Execute shipped JS with Node doubles. Browser geometry is checked separately.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const crypto=require('node:crypto').webcrypto;
const board=JSON.parse(fs.readFileSync(0,'utf8'));
const html=fs.readFileSync('static/index.html','utf8'),css=fs.readFileSync('static/patrol.css','utf8');
const script=fs.readFileSync('static/board.js','utf8');
const fields=new Map();
function el(s){
 if(!fields.has(s))fields.set(s,{disabled:false,innerHTML:'',textContent:'',dataset:{},
  replaceChildren(){this.innerHTML=''},setAttribute(k,v){this[k]=v}});
 return fields.get(s);
}
const sorts=['spread','risk'].map(sort=>Object.assign(el(sort),{dataset:{sort}}));
const calls=[],saved=[];
let result=board;
const context={document:{querySelector:el,querySelectorAll:()=>sorts,createElement:()=>({click(){}})},
 crypto,TextEncoder,Blob,URL:{createObjectURL(blob){saved.push(blob);return 'blob:test'},revokeObjectURL(){}},
 AbortController,clearTimeout,setTimeout:(f,ms)=>setTimeout(f,ms).unref(),
 fetch:async(path,init)=>{calls.push([path,init.method]);return {ok:!!result,json:async()=>result}}};
const ui=html.slice(html.indexOf('const $=s=>'),html.indexOf('function drivers('));
vm.runInNewContext(ui+'\n'+script,context);
async function run(){
 await new Promise(resolve=>setImmediate(resolve));
 assert.match(el('#board-status').textContent,/Synthetic/);
 assert.match(el('#board-rows').innerHTML,/0\.00%/);
 assert.match(el('#receipt-rows').innerHTML,/Priority 1 · observed/);
 assert.match(el('#recheck-summary').textContent,/Synthetic · 3 of 3 priority reads observed .* 1 declined/);
 assert.match(el('#receipt-rows').innerHTML,/window cap/);
 assert.match(el('#archive-body').innerHTML,/Policy replay only/);
 sorts[1].onclick();
 assert.ok(el('#board-rows').innerHTML.indexOf('81/100')<el('#board-rows').innerHTML.indexOf('53/100'));
 await el('#verify-board').onclick();
 assert.match(el('#verify-state').textContent,/4 patrol receipts \+ pinned BONK replay match locally/);
 el('#board-download').onclick();
 assert.deepEqual(JSON.parse(await saved[0].text()),board);
 result=structuredClone(board);
 result.rounds[0].items.find(i=>i.receipt.rank).receipt.rank=91;
 result.rows[0].symbol='<img src=x>';
 await el('#board-refresh').onclick();
 assert.doesNotMatch(el('#board-rows').innerHTML,/<img/);
 await el('#verify-board').onclick();
 assert.match(el('#verify-state').textContent,/failed/);
 result=null;await el('#board-refresh').onclick();
 assert.equal(el('#board-rows').innerHTML,'');
 assert.equal(el('#verify-board').disabled,true);
 assert.match(el('#board-status').textContent,/unknown/);
 assert.match(el('#recheck-summary').textContent,/unknown/);
 result=board;await el('#board-refresh').onclick();
 assert.ok(calls.length>=3&&calls.every(([p,m])=>p==='/api/board'&&!m));
 assert.equal(el('#verify-board').disabled,false);
 const width=390;
 assert.ok(width<=710);
 assert.match(html,/@media\(max-width:710px\)\{\s*\.frame\{width:calc\(100% - 32px\)/);
 assert.match(css,/@media \(max-width:710px\)\{[^}]+(?:\}[^}]+)*?\.board-grid\{grid-template-columns:1\.12fr 1fr 1fr 12px/);
 assert.match(css,/\.board-grid>span\{min-width:0/);
 assert.match(css,/\.board-grid \.pool-median,\.board-grid \.pool-reserve\{display:none/);
 assert.ok((width-32-2-32-8-24-12)/3.12>85);
 assert.match(css,/#quick-path\{display:grid;grid-template-columns:repeat\(3,minmax\(0,1fr\)\)/);
 console.log('Policy and export readback passed · DOM doubles and 390px CSS contract only');
}
run().catch(e=>{console.error(e);process.exitCode=1});
