# 수의사 번식 진료 사진 자동 분석
#   photos(tag="번식 진료(수의사)", ai 비어있음) -> Claude Vision -> ai 저장
# 실행: .capi\run_vet_ai.ps1 (FIREBASE_SERVICE_ACCOUNT, ANTHROPIC_API_KEY 를 env로 주입)
#   키는 저장소에 두지 않습니다. C:\Users\gngip\.capi\anthropic_key.txt 에서 읽습니다.
import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import os, json, time, urllib.request, firebase_admin
from firebase_admin import credentials, firestore

SA_FILE   = r"C:\Users\gngip\.capi\capi-sa.json"
KEY_FILE  = r"C:\Users\gngip\.capi\anthropic_key.txt"
MODEL     = os.environ.get("VET_AI_MODEL", "claude-sonnet-5-5")
MAX_RUN   = int(os.environ.get("VET_AI_MAX", "20"))   # 한 번에 최대 장수(비용 안전장치)

def api_key():
    k = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if k: return k
    try: return open(KEY_FILE, encoding="utf-8").read().strip()
    except Exception: return ""

def service_account():
    env = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if env: return json.loads(env)
    return json.load(open(SA_FILE, encoding="utf-8"))

def vet_prompt(farm, date, note):
    # 앱 photoPrompt 의 '번식 진료(수의사)' 분기와 동일 문구 (출력이 앱 핵심정리 밴드에 그대로 뜨도록)
    g = (farm + " 목장의 ") if farm else ""
    s = [f"{g}수의사 번식 진료 기록 사진입니다."]
    if note: s.append(f"현장 메모: {note}")
    s.append(f'맨 첫 줄에 대괄호로 [{farm or "목장"} · {date or ""}] 머리말을 쓰세요. 단, 사진 속 목장명이나 소 번호가 {farm or "이 목장"}과 다르게 보이면 머리말에 "목장 확인 필요"와 그 이유를 적으세요.')
    s.append("사진에 적힌 내용만 근거로 개체별로 깔끔히 정리하세요. 한국어, 마크다운 기호 없이.")
    s.append("개체마다 한 줄로: 관리번호 · 날짜(있으면) · 진단·소견(임신·공태·발정·자궁 등) · 처치·투약 · 다음 조치/재검일")
    s.append("관리번호 순으로 정렬. 안 보이거나 애매한 글자는 ?로 표시하고, 사진에 없는 내용은 지어내지 마세요.")
    s.append("맨 끝에 요약 2~3줄: 임신감정 대상·재수정 필요·주의 개체.")
    return "\n".join(s)

def claude_vision(key, media_type, b64, prompt):
    body = {"model": MODEL, "max_tokens": 1500,
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}},
                {"type": "text", "text": prompt}]}]}
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(body).encode("utf-8"),
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        j = json.load(r)
    return "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text").strip()

def main():
    key = api_key()
    if not key:
        print(f"[중단] Anthropic API 키 없음 — {KEY_FILE} 에 키를 저장하세요."); return
    firebase_admin.initialize_app(credentials.Certificate(service_account()))
    db = firestore.client()
    todo = []
    for d in db.collection("photos").stream():
        x = d.to_dict() or {}
        if x.get("tag") == "번식 진료(수의사)" and x.get("asset") and not str(x.get("ai", "")).strip():
            todo.append((d.id, x))
    todo.sort(key=lambda r: r[1].get("createdAt", 0))   # 올라온 순
    print(f"분석 대기 {len(todo)}장 (이번 실행 최대 {MAX_RUN}장, 모델 {MODEL})")
    done = 0
    for pid, x in todo[:MAX_RUN]:
        try:
            b = db.collection("blobs").document(x["asset"]).get()
            if not b.exists:
                print(f"  - {pid[:8]} blob 없음 (건너뜀)"); continue
            data = (b.to_dict() or {}).get("data", "")
            mt = "image/jpeg"
            if data.startswith("data:"):
                head, data = data.split(",", 1)
                mt = (head[5:].split(";")[0]) or "image/jpeg"
            ai = claude_vision(key, mt, data, vet_prompt(x.get("farm", ""), x.get("date", ""), x.get("note", "")))
            if not ai:
                print(f"  - {pid[:8]} 빈 응답 (건너뜀)"); continue
            db.collection("photos").document(pid).set(
                {"ai": ai, "aiAt": int(time.time() * 1000), "aiBy": f"Claude 자동({MODEL})"}, merge=True)
            done += 1
            print(f"  ✓ {pid[:8]} {x.get('farm','')} {x.get('date','')} — {len(ai)}자 저장")
        except Exception as e:
            print(f"  ! {pid[:8]} 실패: {str(e)[:120]}")
    print(f"완료: {done}장 분석·저장")

if __name__ == "__main__":
    main()
