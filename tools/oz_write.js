// DCIC OZ 종합 기술분석표 탭에서 실행 → 읽은 값을 앱 milco 문서(주소 #doc=문서ID)에 REST로 바로 저장하고 다시 읽어 확인합니다.
// 필요: localStorage "fc_tk"(앱 로그인 ID 토큰), "fc_p"(Firebase 프로젝트 ID). 탭이 앞에 보여야 캔버스가 그려집니다.
(async()=>{
const docId=new URLSearchParams(location.hash.slice(1)).get("doc");if(!docId)return"doc 없음";
const tk=localStorage.getItem("fc_tk"),P=localStorage.getItem("fc_p");
window.__T=[];const PR=CanvasRenderingContext2D.prototype;if(!PR.__fc){const of=PR.fillText;PR.fillText=function(s,x,y,...r){try{const m=this.getTransform();window.__T.push({s:String(s),x:Math.round(m.a*x+m.c*y+m.e),y:Math.round(m.b*x+m.d*y+m.f)})}catch(e){}return of.call(this,s,x,y,...r)};PR.__fc=1}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));const btn=t=>document.querySelector('[title="'+t+'"]');
const B=[55,85,120,165,195,225,250,282,318,353,387,422,463,507,543,571,600,632,665];
const K=['id','parity','dim','m305','peak','peak_day','min','persist','scc','le10','ge50','mun','fat','prot','prev_ci','dry_days','services','open_days','first_service','semen'];
const grab=()=>{const seen=new Set(),rows={};__T.forEach(t=>{const k=t.x+','+t.y+','+t.s;if(seen.has(k))return;seen.add(k);(rows[t.y]=rows[t.y]||[]).push(t)});const out=[];
  for(const y of Object.keys(rows).map(Number).sort((a,b)=>a-b)){const cs=rows[y].sort((a,b)=>a.x-b.x);const toks=[];let cur=null;cs.forEach(c=>{if(cur&&c.x-cur.xe<=9){cur.s+=c.s;cur.xe=c.x}else{cur={s:c.s,x:c.x,xe:c.x};toks.push(cur)}});
    if(toks.length<8||!/^\d{1,5}$/.test(toks[0].s)||toks[0].x>=60)continue;const o={};toks.forEach(t=>{const c=(t.x+t.xe)/2;let i=B.findIndex(b=>c<b);if(i<0)i=19;o[K[i]]=(o[K[i]]||'')+t.s});out.push(o)}return out};
for(let i=0;i<20&&!btn('첫 페이지로 이동');i++)await sleep(500);
await sleep(1500);const n=+((document.body.innerText.match(/\/ (\d+)/)||[])[1]||1);const all={};
for(let p=2;p<=n;p++){__T=[];btn('한 페이지 다음으로 이동').click();await sleep(1800);grab().forEach(r=>all[r.id]=r)}
__T=[];if(n>1){btn('첫 페이지로 이동').click()}else{const s=document.querySelector('select');s.value='75%';s.dispatchEvent(new Event('change',{bubbles:true}));await sleep(1200);__T=[];s.value='100%';s.dispatchEvent(new Event('change',{bubbles:true}))}
await sleep(1800);grab().forEach(r=>all[r.id]=r);
const num=v=>{if(v==null||v==='')return null;const f=Number(String(v).replace(/,/g,''));return isNaN(f)?null:f};
const M=new Map();Object.values(all).forEach(r=>M.set(String(Number(r.id)),r));
const pm=Object.fromEntries(new URLSearchParams(location.search).get('param').split(';').map(s=>s.split('~')));
const base=`https://firestore.googleapis.com/v1/projects/${P}/databases/(default)/documents/milco/${docId}`;
const H={Authorization:"Bearer "+tk};
const g=await (await fetch(base,{headers:H})).json();if(!g.fields)return docId+": 문서 읽기 실패 "+JSON.stringify(g).slice(0,120);
const V=v=>v==null?{nullValue:null}:typeof v==="string"?{stringValue:v}:Number.isInteger(v)?{integerValue:String(v)}:{doubleValue:v};
const rv=f=>f?(f.integerValue!=null?+f.integerValue:f.doubleValue!=null?f.doubleValue:f.stringValue!=null?f.stringValue:null):null;
const nz=v=>(v===0||v==null)?null:v;
const cows=g.fields.cows.arrayValue.values||[];let hit=0,dimBad=0;
cows.forEach(c=>{const f=c.mapValue.fields;const id=rv(f.id);const r=M.get(String(Number(id)));if(!r)return;hit++;const dd=num(r.dim);if(dd!=null&&rv(f.dim)!=null&&dd!==rv(f.dim))dimBad++;
  f.services=V(num(r.services));f.first_service=V(nz(num(r.first_service)));f.prev_ci=V(nz(num(r.prev_ci)));f.m305=V(nz(num(r.m305)));f.peak=V(nz(num(r.peak)));f.semen=V(r.semen||null)});
const head=`${pm.ccode}${pm.fcode} ${pm.tmonth} ${rv(g.fields.farm)} ${rv(g.fields.testDate)}: 보고서 ${Object.keys(all).length}행(${n}쪽), 맞는 이표 ${hit}/${cows.length}, 착유일수 다름 ${dimBad}`;
if(!cows.length||hit<cows.length*0.8||dimBad>hit*0.3)return head+" → 저장 안 함";
const body={fields:{cows:{arrayValue:{values:cows}},hasTech:{booleanValue:true},techSource:{stringValue:`DCIC 종합 기술분석표 ${pm.tmonth} (자동 ${new Date().toISOString().slice(0,10)})`}}};
const w=await fetch(base+"?updateMask.fieldPaths=cows&updateMask.fieldPaths=hasTech&updateMask.fieldPaths=techSource",{method:"PATCH",headers:{...H,"Content-Type":"application/json"},body:JSON.stringify(body)});
if(!w.ok)return head+" → 저장 실패 "+w.status+" "+(await w.text()).slice(0,100);
const c2=(await (await fetch(base,{headers:H})).json()).fields;
return head+` → 저장 확인 hasTech=${c2.hasTech?.booleanValue} 305일유량 ${(c2.cows.arrayValue.values||[]).filter(c=>rv(c.mapValue.fields.m305)).length}두`;
})()
