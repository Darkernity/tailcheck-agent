'use strict';
const fs=require('node:fs'),assert=require('node:assert/strict'),vm=require('node:vm');
const data=JSON.parse(fs.readFileSync(0,'utf8')),html=fs.readFileSync('static/index.html','utf8');
const src=html.split('<script>')[1].split('</script>')[0];
const part=(a,b)=>src.slice(src.indexOf(a),src.indexOf(b,src.indexOf(a)+1));
const tools=part('const $=','const verdictBadge=')+
 part('const sourceNames=','function sources(')+part('function explain(','function policy(')+
 part('function marketPanel(','function bindFlight(')+part('const validMint=','function apiExample(');
const {body,paused,success,failure,unknown}=data;
const nodes=new Map(),calls=[],copies=[],urls=[],focus=[];
function el(id){
 if(!nodes.has(id))nodes.set(id,{value:'',textContent:'',innerHTML:'',dataset:{},hidden:id==='#draft-form',
  focus(){if(!el('#draft-form').hidden)focus.push(id)},replaceChildren(){this.innerHTML=''}});
 return nodes.get(id);
}
let reply=paused,delayed;
const ctx={URLSearchParams,setTimeout,clearTimeout,AbortController,
 p:new URLSearchParams(),offline:false,location:{pathname:'/',search:'',hash:'#draft?mint='+body.mint+'&amount_atomic='+body.amount_atomic},
 history:{replaceState(a,b,url){urls.push(url)}},jump:()=>true,
 document:{querySelector:el,addEventListener(){}},copyText:t=>copies.push(t),
 fetch:async(url,opts)=>{
  calls.push([url,opts]);
  if(reply==='delay')return new Promise(resolve=>delayed=resolve);
  return {ok:true,json:async()=>reply};
 }};
vm.createContext(ctx);
vm.runInContext(tools+'\n'+fs.readFileSync('static/draft.js','utf8'),ctx);
const form=el('#draft-form'),result=el('#draft-result'),state=el('#draft-state');
const submit=()=>form.onsubmit({preventDefault(){}});
async function main(){
 assert.deepEqual(urls,['/#draft']);
 assert.equal(calls.length,0);
 assert.equal(focus.at(-1),'#draft-wallet');
 // Excess pasted digits must be rejected whole, never silently truncated to a valid amount.
 assert.doesNotMatch(html.match(/<input id="draft-amount"[^>]+>/)[0],/maxlength/);
 assert.equal(el('#draft-wallet').value,'');
 assert.equal(el('#draft-mint').value,body.mint);
 assert.equal(el('#draft-amount').value,body.amount_atomic);
 const note=el('#draft-previous');
 ctx.previewDraft(paused);
 assert.equal(note.hidden,false);
 assert.match(note.innerHTML,/Mismatch in supply at RPC slot 481392799/);
 assert.equal(calls.length,0);
 el('#draft-mint').value='';form.oninput();assert.equal(note.hidden,true);
 el('#draft-mint').value=body.mint;form.oninput();assert.equal(note.hidden,false);
 ctx.previewDraft({...paused,demo:true});assert.equal(note.hidden,true);
 ctx.previewDraft(paused);
 el('#draft-wallet').value=body.wallet;
 await Promise.all([submit(),submit()]);
 assert.equal(calls.length,1);
 assert.equal(calls[0][0],'/api/draft');
 assert.equal(calls[0][1].method,'POST');
 assert.deepEqual(JSON.parse(calls[0][1].body),body);
 assert.match(state.textContent,/Draft paused/);
 assert.equal(note.hidden,true);
 for(const text of ['Why the draft paused','481392799','supply mismatch','8799425339696161659','8799425339910506419','RETRY REQUIRED','2026-12-14 11:23:34 UTC'])assert.ok(result.innerHTML.includes(text),text);
 assert.doesNotMatch(result.innerHTML,/copy-draft|Download unsigned|Simulation passed/);
 reply=success;await submit();
 assert.match(result.innerHTML,/Simulation passed/);
 assert.match(result.innerHTML,/1\.236012 USDC/);
 assert.match(result.innerHTML,/sigVerify=false/);
 assert.match(result.innerHTML,/blockhash expires/);
 el('#copy-draft').onclick();assert.deepEqual(copies,[success.transaction]);
 const order=JSON.parse(decodeURIComponent(result.innerHTML.split('charset=utf-8,')[1].split('"')[0]));
 assert.equal(order.requestId,success.requestId);assert.equal(order.transaction,success.transaction);
 reply=failure;await submit();
 assert.match(result.innerHTML,/Simulation failed/);
 assert.match(result.innerHTML,/InvalidArgument/);assert.doesNotMatch(result.innerHTML,/copy-draft|Simulation passed/);
 reply=unknown;await submit();assert.match(result.innerHTML,/Simulation unknown/);
 assert.doesNotMatch(result.innerHTML,/copy-draft|Simulation passed/);
 reply='delay';const inFlight=submit();form.oninput();
 delayed({ok:true,json:async()=>success});await inFlight;
 assert.equal(result.innerHTML,'');assert.equal(el('#draft-go').disabled,false);
 const cancelled=submit();
 el('#draft-cancel').onclick();
 assert.equal(calls.at(-1)[1].signal.aborted,true);
 delayed({ok:true,json:async()=>success});await cancelled;
 assert.equal(result.innerHTML,'');assert.match(state.textContent,/Stopped waiting/);
 form.hidden=true;const before=calls.length;await submit();assert.match(state.textContent,/Synthetic/);
 assert.equal(calls.length,before);
 form.hidden=false;el('#draft-amount').value='1e3';await submit();assert.equal(calls.length,before);
 el('#draft-amount').value='100000000000000000000';await submit();assert.equal(calls.length,before);
 const panel=ctx.marketPanel({pools:[],median_usd:.0000018842923465});
 assert.match(panel,/class="median-price" tabindex="0">\$0\.0000018842923<\/strong>/);
 assert.match(ctx.marketPanel({pools:[],median_usd:1.123456789e-120}),/\$1\.1234568e-120/);
 const css=fs.readFileSync('static/patrol.css','utf8');
 assert.match(css,/\.measures \.median-price\{[^}]*white-space:nowrap;[^}]*overflow-x:auto;max-width:100%/);
 assert.match(css,/@media\(max-width:480px\)\{\s*\.measures\{grid-template-columns:minmax\(0,1fr\) minmax\(0,1\.45fr\)/);
 console.log('Passed draft DOM states, exact transfer, export readback and narrow layout CSS');
}
main().catch(err=>{console.error(err);process.exitCode=1});
