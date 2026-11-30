// 앱이 window.open으로 연 DCIC OZ 종합 기술분석표 창에서 실행: 모든 쪽을 읽어 앱 주소(#fc=…)로 넘어갑니다. 저장은 앱 탭에서 fc_apply.js가 앱 로그인으로 합니다.
// 주소 #doc=문서ID. 창이 앞에 보여야 캔버스가 그려집니다.
(async()=>{
const docId=new URLSearchParams(location.hash.slice(1)).get("doc");if(!docId)return"doc 없음";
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
const num=v=>{if(v==null||v==='')return '';return String(v).replace(/,/g,'')};
const pm=Object.fromEntries(new URLSearchParams(location.search).get('param').split(';').map(s=>s.split('~')));
const rows=Object.values(all).filter(r=>+r.dim>0||+r.services>0).map(r=>[r.id,num(r.parity),num(r.dim),num(r.services),num(r.first_service),num(r.prev_ci),num(r.m305),num(r.peak),r.semen||'']);
const payload={doc:docId,code:pm.ccode+pm.fcode,mon:pm.tmonth,pages:n,total:Object.keys(all).length,rows};
setTimeout(()=>{location.href="https://leewhandae.github.io/farmcheck/#fc="+encodeURIComponent(JSON.stringify(payload))},100);
return pm.ccode+pm.fcode+" "+pm.tmonth+" "+n+"쪽 "+rows.length+"행 → 앱으로 넘김";
})()
