# 목장앱 Firestore 전체 백업 (매달 말일 23시, 한국 시간)
# - 모든 컬렉션(하위 컬렉션 포함)을 문서 하나당 한 줄 JSON으로 받아 zip으로 묶고 암호화합니다.
#   매번 새 임의 열쇠로 AES-256 암호화하고, 그 열쇠는 sync/backup_public.pem(공개 열쇠)으로 잠급니다.
#   풀 수 있는 개인 열쇠는 저장소에 없고 관리자만 가지고 있습니다.
# - 공개 저장소라 로그에는 전체 문서 수만 적습니다. 컬렉션 이름·내용은 적지 않습니다.
# - 필요한 Secrets: FIREBASE_SERVICE_ACCOUNT
# - 풀기: openssl pkeyutl -decrypt -inkey 개인열쇠.pem -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 -in 파일.key.enc -out k.bin
#         openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass file:k.bin -in 파일.zip.enc -out 파일.zip
import base64, datetime, hashlib, json, os, subprocess, sys, zipfile
import firebase_admin
from firebase_admin import credentials, firestore

KST = datetime.timezone(datetime.timedelta(hours=9))

def enc(v):
    if isinstance(v, dict): return {k: enc(x) for k, x in v.items()}
    if isinstance(v, list): return [enc(x) for x in v]
    if isinstance(v, (bytes, bytearray)): return {"__bytes__": base64.b64encode(v).decode()}
    if isinstance(v, datetime.datetime): return {"__time__": v.isoformat()}
    if hasattr(v, "latitude") and hasattr(v, "longitude"): return {"__geo__": [v.latitude, v.longitude]}
    if hasattr(v, "path") and hasattr(v, "id") and hasattr(v, "parent"): return {"__ref__": v.path}
    return v

def walk(col, out, counts):
    for d in col.stream():
        out.write(json.dumps({"path": d.reference.path, "data": enc(d.to_dict())}, ensure_ascii=False) + "\n")
        counts[col.id] = counts.get(col.id, 0) + 1
        for sub in d.reference.collections():
            walk(sub, out, counts)

def main():
    now = datetime.datetime.now(KST)
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    # 예약은 28~31일 23시(한국)에 깨어납니다. GitHub 예약은 몇 시간씩 늦게 돌 때가 많아
    # (2026-12 실측 6~7시간, 다음 날 새벽으로 넘어감) 지금 시각 말고 '예정 날짜'로 판단합니다.
    # 예정 날짜 = 지금에서 20시간 뺀 날(제때 23시면 같은 날, 다음 날 19시 전까지 늦어도 같은 날).
    # 말일이 아니면 그냥 끝냅니다(직접 실행은 언제든, 날짜는 실행한 날).
    target = now if manual else now - datetime.timedelta(hours=20)
    if not manual and (target + datetime.timedelta(days=1)).month == target.month:
        print(f"예정 날짜 {target:%Y-%m-%d}는 말일이 아니라 건너뜀"); return
    sa = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not sa: sys.exit("FIREBASE_SERVICE_ACCOUNT 비밀값이 없습니다")
    firebase_admin.initialize_app(credentials.Certificate(json.loads(sa)))
    db = firestore.client()
    day = target.strftime("%Y-%m-%d")
    os.makedirs("out", exist_ok=True)
    counts = {}
    with open("docs.jsonl", "w", encoding="utf-8") as f:
        for col in db.collections():
            walk(col, f, counts)
    total = sum(counts.values())
    if total == 0: sys.exit("문서가 0건이라 백업을 멈춥니다")
    manifest = {"date": day, "at": now.isoformat(), "total": total, "counts": counts,
                "sha256": hashlib.sha256(open("docs.jsonl", "rb").read()).hexdigest()}
    z = f"farmcheck_backup_{day}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write("docs.jsonl"); zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
    out = f"out/{z}.enc"
    pub = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backup_public.pem")
    with open("k.bin", "w") as f: f.write(base64.b64encode(os.urandom(32)).decode())
    ossl = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-pass", "file:k.bin"]
    subprocess.run(ossl + ["-salt", "-in", z, "-out", out], check=True)
    subprocess.run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", pub, "-pkeyopt", "rsa_padding_mode:oaep",
                    "-pkeyopt", "rsa_oaep_md:sha256", "-in", "k.bin", "-out", f"out/{z}.key.enc"], check=True)
    # 같은 임의 열쇠로 바로 풀어 보고 원본과 같은지 확인한 뒤 열쇠를 지웁니다.
    chk = subprocess.run(ossl + ["-d", "-in", out], check=True, capture_output=True).stdout
    if chk != open(z, "rb").read(): sys.exit("암호화 확인 실패")
    os.remove("k.bin")
    os.remove(z); os.remove("docs.jsonl")
    with open("out/SHA256SUMS", "w") as f:
        for n in (out, f"out/{z}.key.enc"):
            f.write(f"{hashlib.sha256(open(n, 'rb').read()).hexdigest()}  {os.path.basename(n)}\n")
    print(f"백업 완료 {day}: 문서 {total}건, 파일 {os.path.getsize(out)//1024}KB")

if __name__ == "__main__":
    main()
