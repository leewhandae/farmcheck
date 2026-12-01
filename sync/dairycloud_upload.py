# -*- coding: utf-8 -*-
# ① DCIC 검정자료 → DairyCloud '개체추가' 엑셀 자동 업로드 (무인 HTTP)
#
# 매월 DairyCloud 농장목록의 '고정(★)' 목장 전체에 대해, 해당월(YYYYMM) 검정자료를
# DCIC에서 받아(비번 불필요) DairyCloud 개체관리 '엑셀업로드'에 넣는다.
# 이미 그 달 파일이 업로드 이력에 있으면 건너뛴다(완료 추적 = 업로드 이력 자체).
#
# 설계 메모(2026-12-01):
#  - 인트라넷 로그인/폼필드 추출/농장선택은 capi_milco.py와 동일 방식 재사용.
#  - 농장선택은 '농장 이동' 팝업이 아니라 GET cattle?FC=&FK= 로 세션 현재목장을 set(HTTP로 해결).
#  - 검정코드(8자리) = 농장목록 '목장조합코드' td[14] = congcode(앞4)+farmcode(뒤4).
#  - DCIC 다운로드: POST newExcelDownData.do(mon,congcode,farmcode) → fileName → POST exceldownload.do.
#  - *** 업로드 멀티파트 POST 형식은 라이브 캡처로 확정 예정 ***. 아래 upload_excel()은
#    페이지에서 file input/사료회사 select/파일등록 버튼의 '이름'을 동적으로 찾아 ASP.NET
#    WebForms 전체 포스트백(멀티파트)을 보내는 '유력 후보'다. 캡처 결과로 CONFIRM/보정한다.
#
# 비밀번호는 입력·저장 금지. 자격증명은 env(CAPI_ID/CAPI_PW) 또는 Firestore capicred/intranet
# (FIREBASE_SERVICE_ACCOUNT)에서만 읽는다. 공개 레포에 넣지 말 것(이 폴더는 OneDrive 로컬).

import argparse
import base64
import datetime
import json
import os
import re
import sys
import time
from urllib.parse import unquote, urljoin

BASE = "https://intranet.capi.co.kr:449"
LOGIN_URL = BASE + "/Intranet/Login.aspx"
LIST_URL = BASE + "/Intranet/FarmDB/Common/PC/farm_pc_list.aspx?PM=DAIRYCLOUD&DIV=&DST=&DLR=&TSR=&SKD=ALL&SKY=FNAME&SVL=&DEL=N&PN={pn}"
FARM_URL = BASE + "/Intranet/Ruminant/Pc/ruminant_farmcattle.aspx?FC={fc}&FK={fk}"
CATTLE_UPLOAD_URL = BASE + "/Intranet/Ruminant/Pc/ruminant_farmcattle.aspx?cp=cattlebreed"

DCIC = "http://dcic.dcic.co.kr"
DCIC_NAME = DCIC + "/newExcelDownData.do"
DCIC_FILE = DCIC + "/exceldownload.do"

FEED_PURINA = "A01"  # 사료회사=퓨리나
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
KST = datetime.timezone(datetime.timedelta(hours=9))


def log(m):
    print(m, flush=True)


def form_fields(soup, form=None):
    """ASP.NET 폼의 현재 값(hidden/text/선택된 체크박스/select). 버튼·file 제외. (capi_milco와 동일)"""
    form = form or soup.find("form")
    data = {}
    for i in form.find_all("input"):
        name = i.get("name")
        if not name:
            continue
        t = (i.get("type") or "text").lower()
        if t in ("submit", "image", "button", "reset", "file"):
            continue
        if t in ("checkbox", "radio") and not i.has_attr("checked"):
            continue
        data[name] = i.get("value", "")
    for s in form.find_all("select"):
        name = s.get("name")
        if not name:
            continue
        opt = s.find("option", selected=True) or s.find("option")
        data[name] = opt.get("value", opt.text) if opt else ""
    for t in form.find_all("textarea"):
        if t.get("name"):
            data[t["name"]] = t.text
    return data


class Intranet:
    def __init__(self, requests_mod, bs):
        self.s = requests_mod.Session()
        self.s.headers["User-Agent"] = UA
        self.bs = bs

    def soup(self, html):
        return self.bs(html, "html.parser")

    def login(self, uid, pw):
        r = self.s.get(LOGIN_URL, timeout=60)
        data = form_fields(self.soup(r.text))
        data.update({"txt_ID": uid, "txt_PWD": pw, "btn_Login.x": "20", "btn_Login.y": "10"})
        r = self.s.post(LOGIN_URL, data=data, timeout=60)
        for m in re.findall(r"location(?:\.href)?\s*=\s*['\"]([^'\"]{1,120})", r.text)[:2]:
            if "Login.aspx" not in m:
                try:
                    self.s.get(urljoin(r.url, m), timeout=60)
                except Exception:
                    pass
        t = self.s.get(LIST_URL.format(pn=1), timeout=60)
        if "txt_PWD" in t.text or "Login.aspx" in t.url or "data-fcode" not in t.text:
            return False
        self.list_html = t.text
        return True

    def starred_farms(self):
        """농장목록을 1000개씩 열고 고정(★ star_full) 목장만: fc/fk/name/code(목장조합코드)."""
        sp = self.soup(self.list_html)
        try:
            data = form_fields(sp)
            for k in list(data):
                if k.endswith("select_listcount"):
                    data[k] = "1000"
            btn = sp.find("input", attrs={"name": re.compile(r"btn_search$")})
            if btn:
                data[btn["name"]] = btn.get("value", "검색")
            form = sp.find("form")
            action = form.get("action") if form else None
            url = LIST_URL.format(pn=1) if not action else urljoin(LIST_URL.format(pn=1), action)
            r = self.s.post(url, data=data, timeout=90)
            if r.text.count("data-fcode") >= self.list_html.count("data-fcode"):
                sp = self.soup(r.text)
        except Exception as e:
            log(f"목록 1000개 확장 실패(기본목록 사용): {e}")
        farms, seen = [], set()
        for tr in sp.select("tr[data-fcode]"):
            fc = tr.get("data-fcode")
            if not fc or fc in seen:
                continue
            star = tr.find("input", {"type": "image"})
            if not (star and "star_full" in (star.get("src") or "")):
                continue
            name_btn = tr.find("input", {"type": "submit"})
            name = (name_btn.get("value") if name_btn else "").strip()
            tds = tr.find_all("td")
            code = tds[14].get_text(strip=True) if len(tds) > 14 else ""
            code = re.sub(r"\D", "", code)
            if not name:
                continue
            seen.add(fc)
            farms.append({"fc": fc, "fk": tr.get("data-fkind") or "", "name": name, "code": code})
        return farms

    def select_farm(self, farm):
        """세션의 현재 작업목장을 farm으로 set(HTTP, 팝업 불필요)."""
        self.s.get(FARM_URL.format(fc=farm["fc"], fk=farm["fk"]), timeout=60)

    def upload_page(self):
        r = self.s.get(CATTLE_UPLOAD_URL, timeout=60)
        return r.text, self.soup(r.text)

    def history_has_month(self, soup, mon):
        """업로드 이력 표에 그 달(YYYYMM) 파일이 있으면 True = 완료(skip)."""
        txt = soup.get_text(" ", strip=True)
        # DCIC 파일명 NewEX<code8><YYYYMM>.xls 또는 이력 행에 YYYYMM 포함
        return bool(re.search(r"NewEX\d{8}" + re.escape(mon) + r"\.xls", txt)) or (mon in txt and "NewEX" in txt)

    # ---- 업로드: 2단계 blueimp 방식(JS 역설계, tabpage_ruminant_control_fileupload.js) ----
    #  Phase1: multipart POST → /Intranet/Common/common_fileupload.ashx
    #          files[] + PROGRAM=RUMINANT_EXCEL,SID=USR,FID,FKD,KND=RKD,SEC=base64('퓨리나')
    #          응답 JSON {RST,MSG,FID,DUP,OTH,DUP_FNM}
    #  Phase2: RST=='S'면 hidden hide_excelupload_result=base64(JSON) 세팅 후
    #          __doPostBack(btn_excelupload_completed) 로 실제 개체 등록(= 등록 개체수 반영)
    def upload_excel(self, soup, xls_bytes, fname):
        hc = soup.find("input", attrs={"name": re.compile(r"hide_excelupload_common$")})
        if not hc or not hc.get("value"):
            raise RuntimeError("hide_excelupload_common 없음(업로드 화면 아님/세션 만료)")
        info = json.loads(base64.b64decode(hc["value"]))  # {FID,FKD,RKD,SMF,USR}

        # Phase 1: 파일을 공용 핸들러에 올림
        #  blueimp formData = form.serializeArray() + submit핸들러의 명시 필드 → 둘 다 재현(안전).
        sec = base64.b64encode("퓨리나".encode("utf-8")).decode()
        fd = form_fields(soup)  # 업로드폼 hidden/select/text(=serializeArray; __VIEWSTATE 등 포함)
        fd.update({"PROGRAM": "RUMINANT_EXCEL", "SID": info.get("USR", ""),
                   "FID": info.get("FID", ""), "FKD": info.get("FKD", ""),
                   "KND": info.get("RKD", ""), "SEC": sec})
        files = {"files[]": (fname, xls_bytes, "application/vnd.ms-excel")}
        r1 = self.s.post(BASE + "/Intranet/Common/common_fileupload.ashx",
                         data=fd, files=files, headers={"Referer": CATTLE_UPLOAD_URL}, timeout=180)
        body = r1.text or ""
        try:
            res = r1.json()
        except Exception:
            res = {}
        if isinstance(res, dict) and "RST" not in res and isinstance(res.get("files"), list):
            res = (res["files"] or [{}])[0]  # blueimp 래핑 방어
        # 완료월 skip은 서버 내장: 동일 파일이면 '이미 등록된 파일'로 거부(등록 안 함) → 완료로 처리
        if res.get("DUP") == "Y" or "이미 등록" in body:
            return True, "이미등록 → skip(완료)"
        if res.get("OTH") == "Y":
            return False, "다른 농장 파일(OTH=Y) — 중단"  # 코드 불일치 방어
        if res.get("RST") != "S":
            # 성공 응답 본문 포맷은 1목장 실검증에서 최종 확인(현재는 RST=='S' 기준)
            return False, "phase1 응답 확인필요: " + (str(res) if res else body[:120])

        # Phase 2: 완료 포스트백으로 실제 개체 등록
        hr = soup.find("input", attrs={"name": re.compile(r"hide_excelupload_result$")})
        btn = soup.find("input", attrs={"name": re.compile(r"btn_excelupload_completed$")})
        if not hr or not btn:
            return False, "phase2 필드(hide_excelupload_result/btn_excelupload_completed) 없음"
        jr = {"RST": "S", "MSG": "", "FID": res.get("FID"), "DUP": res.get("DUP")}
        data = form_fields(soup)
        data[hr["name"]] = base64.b64encode(json.dumps(jr).encode()).decode()
        data["__EVENTTARGET"] = btn["name"]
        data["__EVENTARGUMENT"] = ""
        # UpdatePanel 비동기면 서버가 Delta 헤더를 요구할 수 있음 → 1목장 검증 때 확인
        r2 = self.s.post(CATTLE_UPLOAD_URL, data=data,
                         headers={"Referer": CATTLE_UPLOAD_URL}, timeout=180)
        ok = ("오류" not in r2.text) and (r2.status_code == 200)
        return ok, f"phase2 {r2.status_code}"


def dcic_download(requests_mod, code8, mon):
    """DCIC 2-step: 파일명 받기 → 파일 받기. (code8 = congcode4+farmcode4)"""
    s = requests_mod.Session()
    s.headers["User-Agent"] = UA
    cong, farm = code8[:4], code8[4:8]
    r1 = s.post(DCIC_NAME, data={"mon": mon, "congcode": cong, "farmcode": farm}, timeout=60)
    m = re.search(r'NewEX\d+%s\.xls' % re.escape(mon), r1.text) or re.search(r'NewEX\d+\.xls', r1.text)
    if not m:
        return None, None
    fname = m.group(0)
    r2 = s.post(DCIC_FILE, data={"fileName": fname}, timeout=120)
    if not r2.content or r2.content[:4] == b"<!DO" or b"<html" in r2.content[:200].lower():
        return None, None
    return fname, r2.content


def get_credentials(args):
    """(uid, pw, db) 반환. db = Firestore 클라이언트(서비스계정 있을 때) 또는 None(상태기록용)."""
    uid = os.environ.get("CAPI_ID", "").strip()
    pw = os.environ.get("CAPI_PW", "")
    sa = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if args.sa_file and not sa:
        with open(args.sa_file, "r", encoding="utf-8") as f:
            sa = f.read()
    db = None
    if sa:
        try:
            import firebase_admin
            from firebase_admin import credentials, firestore
            if not firebase_admin._apps:
                firebase_admin.initialize_app(credentials.Certificate(json.loads(sa)))
            db = firestore.client()
            if not uid or not pw:  # 비번 미설정이면 capicred에서(저장 안 함, 런타임만)
                c = db.collection("capicred").document("intranet").get()
                if c.exists:
                    d = c.to_dict() or {}
                    uid = (d.get("user") or uid).strip()
                    pw = d.get("password") or pw
        except Exception as e:
            log(f"Firestore 연결 실패: {e}")
    return uid, pw, db


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mon", default=datetime.datetime.now(KST).strftime("%Y%m"),
                    help="기준(끝) 검정월 YYYYMM (기본: 이번 달)")
    ap.add_argument("--months", type=int, default=4,
                    help="기준월 포함 최근 N개월 백필 처리(완료분 skip). 기본 4 — "
                         "신규목장은 4개월 백필, 기존목장은 옛달이 이미 등록돼 skip되어 당월만 처리됨")
    ap.add_argument("--only", default="", help="특정 목장명만(쉼표구분), 비우면 고정 전체")
    ap.add_argument("--sa-file", default="", help="Firebase 서비스계정 json 경로(선택)")
    ap.add_argument("--dry-run", action="store_true", help="업로드는 하지 않고 대상만 출력")
    ap.add_argument("--quiet", action="store_true",
                    help="공개 레포 CI 로그용: 농가명 없이 건수만 출력(GitHub Actions 등)")
    ap.add_argument("--out", default="", help="DCIC 파일 저장 폴더(선택)")
    args = ap.parse_args()

    import requests
    from bs4 import BeautifulSoup

    uid, pw, db = get_credentials(args)
    if not uid or not pw:
        log("자격증명 없음(env CAPI_ID/CAPI_PW 또는 --sa-file). 비밀번호는 저장하지 않음.")
        return 2

    it = Intranet(requests, BeautifulSoup)
    if not it.login(uid, pw):
        log("인트라넷 로그인 실패(비번 변경 시 앱 관리에서 갱신).")
        return 2
    log("인트라넷 로그인 성공")

    farms = it.starred_farms()
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    if only:
        farms = [f for f in farms if f["name"] in only]
    log(f"고정 목장 {len(farms)}곳 (대상월 {args.mon})")

    # 대상 월 = 기준월(args.mon) 포함 최근 N개월. 완료분 skip이 백필+월루틴을 하나로 통합.
    end = datetime.datetime.strptime(args.mon + "01", "%Y%m%d")
    months, y, m = [], end.year, end.month
    for _ in range(max(1, args.months)):
        months.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    log(f"대상 월({len(months)}): {', '.join(months)}")

    report = {"months": months, "skip": [], "upload": [], "nodata": [], "error": [], "no_code": []}
    for f in farms:
        if not f["code"] or len(f["code"]) != 8:
            report["no_code"].append(f["name"])
            continue
        try:
            it.select_farm(f)
            for mon in months:
                try:
                    _, sp = it.upload_page()
                    if it.history_has_month(sp, mon):
                        report["skip"].append(f"{f['name']} {mon}")
                        continue
                    fname, content = dcic_download(requests, f["code"], mon)
                    if not content:
                        report["nodata"].append(f"{f['name']} {mon}")  # DCIC 그 달 자료 없음
                        continue
                    if args.out:
                        os.makedirs(args.out, exist_ok=True)
                        with open(os.path.join(args.out, fname), "wb") as w:
                            w.write(content)
                    if args.dry_run:
                        report["upload"].append(f"{f['name']} {mon}(dry)")
                        continue
                    _, sp2 = it.upload_page()
                    ok, msg = it.upload_excel(sp2, content, fname)
                    report["upload" if ok else "error"].append(f"{f['name']} {mon}: {msg}")
                    time.sleep(1)
                except Exception as e:
                    report["error"].append(f"{f['name']} {mon}: {str(e)[:60]}")
        except Exception as e:
            report["error"].append(f"{f['name']}: {str(e)[:80]}")
        time.sleep(0.5)

    # 상태기록: Firestore(capimeta/dairycloud_upload) — 앱/오너가 Actions 로그 없이 결과 확인
    if db is not None:
        try:
            db.collection("capimeta").document("dairycloud_upload").set({
                "at": int(time.time() * 1000),
                "months": months,
                "uploaded": report["upload"],
                "errors": report["error"],
                "nodata": report["nodata"],
                "no_code": report["no_code"],
                "skip_count": len(report["skip"]),
                "farms": len(farms),
                "dry": bool(args.dry_run),
                "ok": not report["error"],
            })
            log("Firestore 상태기록 완료(capimeta/dairycloud_upload)")
        except Exception as e:
            log(f"Firestore 상태기록 실패: {e}")

    if args.quiet:  # 공개 CI 로그에 농가명 노출 금지 → 건수만 (capi_milco 정책과 동일)
        log(json.dumps({k: (len(v) if isinstance(v, list) else v)
                        for k, v in report.items()}, ensure_ascii=False))
    else:
        log(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
