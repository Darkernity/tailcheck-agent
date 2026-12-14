// Native Node only. Exercise the shipped preflight form and the public patrol controls.
'use strict';
const fs=require('node:fs'), assert=require('node:assert/strict'), vm=require('node:vm');
const data=JSON.parse(fs.readFileSync(0,'utf8'));
const html=fs.readFileSync('static/index.html','utf8');
const source=html.split('<script>')[1].split('</script>')[0];
const nodes=new Map(),calls=[];
let focused,reply=data.flight,delayed,imported=false;
function $(id){
 if(!nodes.has(id))nodes.set(id,{
  innerHTML:'',textContent:'',hidden:false,disabled:false,value:'',children:[],
  addEventListener(){},querySelectorAll:()=>[],classList:{toggle(){}},scrollIntoView(){},
  focus(){focused=id},replaceChildren(){this.innerHTML='';this.children=[]},
  insertAdjacentHTML(_,html){this.innerHTML+=html;if(html)this.children.push(html)}
 });
 return nodes.get(id);
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const ok=json=>({ok:true,json:async()=>json});
const context={
 $,setTimeout,clearTimeout,AbortController,URLSearchParams,
 document:{addEventListener(){}},p:new URLSearchParams({preflight:data.flight.mint}),
 jump:()=>true,offline:false,busy:false,bonk:data.flight.mint,
 validMint:s=>s===data.flight.mint||s===data.wallet,
 sourceNames:{},explain:()=>'',icon:()=>'',tokenURL:()=>'',matchMedia:()=>({matches:false}),
 async fetch(url,opts){
  calls.push([url,opts]);
  if(url.startsWith('/api/preflight')){
   if(reply==='late')return new Promise(resolve=>delayed=resolve);
   if(reply==='error')return {ok:false,json:async()=>({error:'Offline'})};
   return ok(reply);
  }
  if(url.startsWith('/api/alerts'))return ok(data.feed);
  if(url==='/api/watchlist')return ok(imported?data.watch:data.empty);
  if(url==='/api/watchlist/wallet'){
   imported=true;
   assert.deepEqual(JSON.parse(opts.body),{address:data.wallet});
   return ok(data.receipt);
  }
  if(url.startsWith('/api/changes'))return ok({mint:data.flight.mint,observations:[]});
  throw Error(url);
 }
};
const helpers=source.slice(source.indexOf('const $='),source.indexOf('const verdictBadge='))
 .replace('const $=s=>document.querySelector(s), esc=', 'const esc=');
vm.createContext(context);
vm.runInContext(helpers+source.slice(source.indexOf('function marketPanel('),source.indexOf('function render(d){'))+
 '\nbindFlight();',context);
vm.runInContext(fs.readFileSync('static/patrol.js','utf8'),context);
async function main(){
 await tick();
 assert.equal(focused,'#flight-amount');
 assert.equal($('#patrol-time').textContent,'No patrol recorded');
 assert.equal($('#patrol-roster').textContent,'2 / 3 mints');
 assert.equal($('#patrol-alerts').textContent,'1 alert');
 assert.equal($('#flight-mint').value,data.flight.mint);
 assert.equal(calls.filter(([u])=>u.startsWith('/api/preflight')).length,0);
 $('#wallet-address').value=data.wallet;
 await Promise.all([$('#wallet-enroll').onclick(),$('#wallet-enroll').onclick()]);
 assert.equal(calls.filter(([u])=>u==='/api/watchlist/wallet').length,1);
 assert.match($('#enrollment').innerHTML,/1 added/);
 assert.match($('#enrollment').innerHTML,/1 truncated/);
 assert.match($('#watch-list').innerHTML,new RegExp(data.flight.mint));
 assert.match($('#patrol-time').textContent,/running.*start/);
 assert.equal($('#patrol-roster').textContent,'3 / 3 mints');
 assert.match($('#alert-rows').innerHTML,/&lt;synthetic&gt;/);
 assert.match($('#alert-rows').innerHTML,/window=12/);
 const submit=()=>$('#flight-form').onsubmit({preventDefault(){}});
 $('#flight-amount').value='100000';
 await submit();
 const answer=$('#flight-result');
 assert.match(answer.innerHTML,/20\.00%/);
 assert.match(answer.innerHTML,/Wide spread/);
 assert.match(answer.innerHTML,/price-band/);
 assert.doesNotMatch(answer.innerHTML,/<script>/);
 reply='late';
 const pending=submit();await tick();
 $('#flight-form').oninput();
 delayed(ok(data.flight));
 await pending;
 assert.equal(answer.innerHTML,'');
 reply='error';await submit();
 assert.match($('#flight-status').textContent,/Draft paused/);
 assert.equal($('#flight-go').disabled,false);
 assert.equal(answer.innerHTML,'');
 reply=data.flight;await submit();
 assert.match(answer.innerHTML,/Impact estimate/);
 context.fetch=async url=>ok(url.startsWith('/api/alerts')?{items:[]}:
  {...data.empty,last_run:undefined,limit:undefined});
 await $('#alert-refresh').onclick();await $('#watch-refresh').onclick();
 assert.match($('#patrol-time').textContent,/unknown/);
 assert.match($('#patrol-roster').textContent,/unknown/);
 assert.match($('#patrol-alerts').textContent,/unknown/);
 context.fetch=async()=>{throw new Error('unavailable')};
 await $('#alert-refresh').onclick();await $('#watch-refresh').onclick();
 assert.match($('#patrol-alerts').textContent,/unknown/);
 assert.match($('#patrol-time').textContent,/unknown/);
 assert.match($('#patrol-roster').textContent,/unknown/);
}
main().catch(error=>{console.error(error);process.exitCode=1});
