# 이 앱을 고치기 전에 읽어 주세요

## 단가·사료비·유사비는 관리자만 봅니다 (2026-12-23 관리자 결정)
- 직원(편집·보기)에게는 화면에서도 자료에서도 보이면 안 됩니다. 직원에게 푸는 것은 관리자가 직접 말할 때만 합니다.
- 구조: `ration`과 `feedlib`는 등록된 사람이 모두 읽으므로 단가 값(`price`, `cost`, `ratio`)을 넣지 않습니다.
  원본은 관리자만 읽는 `ownerprice/v_<컬렉션>_<문서>`에 있고, `pricevault.js`가 관리자 화면에서만 합칩니다.
- `ration`·`feedlib`는 반드시 `db.colf(...)`(index.html) 또는 `col(...)`(ration-pc.html)로 읽고 씁니다.
  `firebase.firestore().collection("ration")`으로 직접 쓰면 단가가 직원에게 보입니다. 단가 칸을 새 이름으로 만들지 마세요.
- 새 화면에 돈이 나오면 `noPrice()`로 가리거나 `won` 클래스를 붙입니다.
- 목장별 실제 판매단가는 `ownerprice/<목장>`, 옮기기 전 원본은 `ownerprice/bk_20261223_*`에 있습니다. 지우지 마세요.
- 직원에게 풀 때: `pricevault.js`의 `OPEN`을 true로 올리고, 관리자 로그인에서 `PriceVault.move(firebase.firestore(), true)`를 한 번 실행합니다.

## 올릴 때
- main에 올리면 바로 실제 앱에 반영됩니다. 여러 작업자가 고치므로 먼저 `git fetch`로 새 변경을 확인하고 덮어쓰지 마세요.
- `APP_VER`(index.html)와 캐시 이름(`sw.js`)을 함께 올립니다.
- 공개 저장소입니다. 실제 단가, 목장 이름, 이메일을 적지 마세요.
