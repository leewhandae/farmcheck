"""DCIC 검정자료 -> 앱 검정 기록(milco) 속보

인트라넷 MILCO 분석은 검정 후 1~2주 뒤에 올라오지만, DCIC 검정자료는 며칠 만에 나옵니다.
그 사이 앱에서 새 검정을 볼 수 있도록 DCIC 파일로 검정 기록을 먼저 만듭니다.
- 같은 목장·같은 검정일 기록이 이미 있으면(MILCO든 DCIC든) 건드리지 않습니다.
- 나중에 MILCO가 들어오면 앱이 같은 검정일 기록을 MILCO로 덮어씁니다(processMilcoRaw).
- 임신 여부·BCS·판정은 DCIC에 없으므로 지어내지 않습니다. 지난 검정에서 임신이었고 마지막 수정일이
  같은 소만 임신(분만예정일 포함)을 이어 받습니다.
- 목장과 검정코드는 앱 farms 문서의 dcic(8자리)에서 읽습니다. 비밀번호가 필요 없습니다.

사용: py sync/dcic_to_app.py --sa-file <서비스계정.json> [--only 목장명] [--dry-run]
"""
import argparse
import datetime
import json
import re
import sys
import time

KST = datetime.timezone(datetime.timedelta(hours=9))
BASE = "http://dcic.dcic.co.kr"


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def fetch_dcic(requests, code, mon):
    """DCIC 농가용 검정자료(.xls) 받기. 없으면 None"""
    s = requests.Session()
    r = s.post(f"{BASE}/newExcelDownData.do", data={"mon": mon, "congcode": code[:4], "farmcode": code[4:]}, timeout=60)
    m = re.search(r'value="(NewEX[^"]+)"', r.text)
    if not m:
        return None
    f = s.post(f"{BASE}/exceldownload.do", data={"fileName": m.group(1)}, timeout=120)
    if f.status_code != 200 or f.content[:4] != b"\xd0\xcf\x11\xe0":  # .xls(CDFV2)가 아니면 자료 없음
        return None
    return m.group(1), f.content


def ymd(v):
    v = str(v or "").strip().split(".")[0]
    if len(v) != 8 or not v.isdigit():
        return None
    return f"{v[:4]}-{v[4:6]}-{v[6:]}"


def num(v, nd=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if nd is not None else x


def days(a, b):
    return (datetime.date.fromisoformat(a) - datetime.date.fromisoformat(b)).days


def convert(content, prev_cows):
    """DCIC xls -> (검정일, 개체 목록). 착유 중(유량>0)인 소만, 앱 MILCO 개체 형식으로"""
    import xlrd
    sh = xlrd.open_workbook(file_contents=content).sheet_by_index(0)
    col = {str(h).strip(): i for i, h in enumerate(sh.row_values(0))}

    def g(row, *names):
        for n in names:
            if n in col:
                return row[col[n]]
        return None

    prev = {str(c.get("id")): c for c in (prev_cows or [])}
    cows, tds = [], {}
    for r in range(1, sh.nrows):
        row = sh.row_values(r)
        milk = num(g(row, "유량"), 1)
        if not milk:
            continue  # 건유·도태 등은 MILCO 개체분석처럼 뺌
        cid = str(g(row, "단축명호") or "").split(".")[0].strip()
        cid = re.sub(r"\([^)]*[\x00-\x1f\x80-\xff][^)]*\)", "", cid)  # DCIC가 단축명호 뒤에 깨진 표시 "(\x00À)"를 붙여 보낼 때가 있음 → 번호만
        cid = re.sub(r"[\x00-\x1f]", "", cid).strip()
        td = ymd(g(row, "검정일"))
        calv = ymd(g(row, "최근분만일"))
        if not cid or not td:
            continue
        tds[td] = tds.get(td, 0) + 1
        ai = ymd(g(row, "최종수정일자"))
        if ai and calv and ai < calv:
            ai = None  # 지난 산차의 수정
        parity = int(num(g(row, "산차")) or 0) or None
        p = prev.get(cid) or {}
        preg = bool(ai and p.get("status") == "임신" and p.get("last_ai") == ai)
        open_d = days(ai, calv) if ai and calv else None  # 분만~마지막 수정 (DCIC 공태일수는 최근 수정이면 0으로 옴)
        m305 = num(g(row, "305일유량"))
        peak = num(g(row, "비유후기 최고유량"))
        fs = num(g(row, "분만후첫수정일까지일수"))
        prev_milk = num(p.get("milk")) if p else None
        cows.append({
            "id": cid,
            "parity": parity,
            "dim": days(td, calv) if calv else None,
            "milk": milk,
            "milk_diff": round(milk - prev_milk, 1) if prev_milk else None,
            "fat": num(g(row, "유지율"), 2) or None,
            "prot": num(g(row, "유단백질"), 2) or None,
            "snf": num(g(row, "무지고형분율"), 2) or None,
            "scc": int(num(g(row, "체세포수(천)")) or 0),
            "mun": num(g(row, "MUN"), 1),
            "m305": int(m305) if m305 else None,
            "peak": round(peak) if peak else None,
            "status": "임신" if preg else ("수정" if ai else "분만"),
            "last_ai": ai,
            "services": int(num(g(row, "최종수정횟수", "촤종수정횟수")) or 0) if ai else 0,
            "first_service": int(fs) if ai and fs else None,
            "open_days": open_d,
            "ci_pred": round((open_d + 280) / 30.6, 1) if open_d else None,
            "due_date": p.get("due_date") if preg else None,
            "dry_date": p.get("dry_date") if preg else None,
            "prev_ci": p.get("prev_ci") if p and p.get("parity") == parity else None,
            "semen": (str(g(row, "최종수정정액코드") or "").strip() or None) if ai else None,
            # DCIC에 없는 값은 지어내지 않음
            "bcs": None, "cp": None, "md": None, "point": None, "eng2": None,
        })
    if not cows:
        return None, []
    return max(tds, key=tds.get), cows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sa-file", required=True)
    ap.add_argument("--only", default="", help="목장명(쉼표 구분)")
    ap.add_argument("--months", type=int, default=2)
    ap.add_argument("--dry-run", action="store_true", help="앱에 쓰지 않고 결과만 출력")
    a = ap.parse_args()
    import requests
    import firebase_admin
    from firebase_admin import credentials, firestore
    firebase_admin.initialize_app(credentials.Certificate(json.load(open(a.sa_file, encoding="utf-8"))))
    db = firestore.client()

    only = {x.strip() for x in a.only.split(",") if x.strip()}
    farms = []
    for d in db.collection("farms").stream():
        x = d.to_dict() or {}
        code = "".join(ch for ch in str(x.get("dcic") or "") if ch.isdigit())
        name = (x.get("name") or d.id).strip()
        if len(code) == 7:
            code = "0" + code  # 엑셀에서 앞자리 0이 빠진 경우
        if len(code) == 8 and (not only or name in only):
            farms.append((name, code))
    have = {}
    for d in db.collection("milco").select(["farm", "testDate"]).stream():
        x = d.to_dict() or {}
        have.setdefault(x.get("farm"), {})[x.get("testDate")] = d.id
    now = datetime.datetime.now(KST)
    mons, y, m = [], now.year, now.month
    for _ in range(max(1, a.months)):
        mons.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    log(f"목장 {len(farms)}곳, 대상 월 {', '.join(mons)}")
    st = {"at": int(time.time() * 1000), "new": [], "same": 0, "nodata": 0, "errors": [], "dry": a.dry_run}
    for name, code in farms:
        for mon in mons:
            try:
                got = fetch_dcic(requests, code, mon)
                if not got:
                    st["nodata"] += 1
                    continue
                fname, content = got
                td, cows = convert(content, None)
                if not td:
                    st["nodata"] += 1
                    continue
                mine = have.get(name) or {}
                if td in mine:
                    st["same"] += 1
                    continue
                # 임신 이어받기·유량 변화용: 이 검정보다 앞선 가장 최근 기록
                before = sorted(k for k in mine if k and k < td)
                prev = db.collection("milco").document(mine[before[-1]]).get().to_dict() if before else None
                td, cows = convert(content, (prev or {}).get("cows"))
                body = {"farm": name, "testDate": td, "baseDate": td, "printDate": now.strftime("%Y-%m-%d"),
                        "source": f"DCIC 검정자료(속보) · {fname} · MILCO가 들어오면 바뀝니다",
                        "dcic": True, "hasTech": True, "techSource": f"DCIC 검정자료 {mon}",
                        "meta": {"testDate": td}, "cows": cows, "uploadedAt": int(time.time() * 1000), "auto": True}
                if not a.dry_run:
                    ref = db.collection("milco").document()
                    ref.set(body)
                    have.setdefault(name, {})[td] = ref.id
                st["new"].append(f"{name} {td} {len(cows)}두")
                log(f"{'(시험) ' if a.dry_run else ''}새 검정 {len(st['new'])}건째: {len(cows)}두")
            except Exception as e:  # noqa: BLE001
                st["errors"].append(f"{name} {mon}: {str(e)[:120]}")
            time.sleep(0.3)
    st["ok"] = not st["errors"]
    if not a.dry_run:
        db.collection("capimeta").document("dcic_app").set(st)
    log(f"완료: 새 검정 {len(st['new'])}건, 이미 있음 {st['same']}, 자료 없음 {st['nodata']}, 오류 {len(st['errors'])}")
    if a.dry_run:
        print(json.dumps(st, ensure_ascii=False))
    return 0 if st["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
