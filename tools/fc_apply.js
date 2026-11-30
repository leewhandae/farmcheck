// 앱 탭(https://leewhandae.github.io/farmcheck/#fc=…)에서 실행: oz_post.js가 넘긴 기술분석표 값을 milco 문서에 합쳐 저장하고 서버(REST)에서 다시 읽어 확인합니다.
(async()=>{
const m=location.hash.match(/^#fc=(.*)$/);if(!m)return "넘겨받은 자료 없음";
const {doc,mon,rows,pages,total}=JSON.parse(decodeURIComponent(m[1]));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
for(let i=0;i<40&&!(typeof milcoDocs!=="undefined"&&milcoDocs[doc]);i++)await sleep(500);
const d=milcoDocs[doc];if(!d)return doc+": 앱에서 문서를 찾지 못함";
const M=new Map(rows.map(a=>[String(Number(a[0])),a]));const nz=v=>{const n=v===""?null:Number(v);return(n===0||n==null||isNaN(n))?null:n};let hit=0,dimBad=0;
const cows=d.cows.map(c=>{const a=M.get(String(Number(c.id)));if(!a)return c;hit++;if(a[2]!==""&&c.dim!=null&&Number(a[2])!==c.dim)dimBad++;return{...c,services:a[3]===""?null:Number(a[3]),first_service:nz(a[4]),prev_ci:nz(a[5]),m305:nz(a[6]),peak:nz(a[7]),semen:a[8]||null}});
const head=`${d.farm} ${d.testDate} (${mon}, ${pages}쪽 ${total}행): 이표 ${hit}/${d.cows.length}, 착유일수 다름 ${dimBad}`;
history.replaceState(null,"",location.pathname);
if(hit<d.cows.length*0.8||dimBad>hit*0.3)return head+" → 저장 안 함";
await firebase.firestore().collection("milco").doc(doc).set({cows,hasTech:true,techSource:`DCIC 종합 기술분석표 ${mon} (자동 ${new Date().toISOString().slice(0,10)})`},{merge:true});
const tk=await firebase.auth().currentUser.getIdToken();
const j=await (await fetch(`https://firestore.googleapis.com/v1/projects/${firebase.app().options.projectId}/databases/(default)/documents/milco/${doc}?mask.fieldPaths=hasTech&mask.fieldPaths=techSource`,{headers:{Authorization:"Bearer "+tk}})).json();
return head+" → 서버 확인 hasTech="+(j.fields?.hasTech?.booleanValue)+" · "+(j.fields?.techSource?.stringValue||"");
})()
