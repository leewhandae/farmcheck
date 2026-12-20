# CAPI 인트라넷(DairyCloud) → 목장 현장점검: MILCO 「개체분석(예정일)」 엑셀 자동 수집
#
# GitHub Actions가 한 달에 두 번 실행합니다 (.github/workflows/capi-milco.yml).
# 인트라넷 농장 목록에서 '고정(★)'에 체크된 목장만, 가장 최근 검정일의 개체분석(예정일) 엑셀을 받아
# Firebase의 milcoraw 컬렉션에 원본 그대로 넣습니다. 엑셀을 읽어 검정 기록으로 바꾸는 일은
# 앱이 열릴 때 앱이 합니다 (앱의 MILCO 파일 읽기와 똑같은 코드를 쓰려고).
#
# 필요한 Secrets: CAPI_ID, CAPI_PW, FIREBASE_SERVICE_ACCOUNT
#   비밀번호가 바뀌면 관리자가 앱에서 새로 넣을 수 있습니다 (capicred/intranet, 앱에서는 읽을 수 없음).
# 공개 저장소라 실행 기록(로그)에는 목장 이름·숫자를 쓰지 않습니다. 결과는 capimeta/status에만 남깁니다.

import base64
import datetime
import json
import os
import re
import sys
import time
from urllib.parse import unquote, urljoin as requests_urljoin

BASE = "https://intranet.capi.co.kr:449"
LIST_URL = BASE + "/Intranet/FarmDB/Common/PC/farm_pc_list.aspx?PM=DAIRYCLOUD&DIV=&DST=&DLR=&TSR=&SKD=ALL&SKY=FNAME&SVL=&DEL=N&PN={pn}"
FARM_URL = BASE + "/Intranet/Ruminant/Pc/ruminant_farmcattle.aspx?FC={fc}&FK={fk}"
REPORT_URL = BASE + "/Intranet/Ruminant/Pc/ruminant_farmreport.aspx?cp=milco"
KST = datetime.timezone(datetime.timedelta(hours=9))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def log(m):
    print(m, flush=True)


def form_fields(soup, form=None):
    """ASP.NET 폼의 현재 값들 (hidden, text, 체크된 checkbox, select의 선택값). 버튼은 뺍니다."""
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
        r = self.s.get(BASE + "/Intranet/Login.aspx", timeout=60)
        sp = self.soup(r.text)
        data = form_fields(sp)
        data.update({"txt_ID": uid, "txt_PWD": pw, "btn_Login.x": "20", "btn_Login.y": "10"})
        r = self.s.post(BASE + "/Intranet/Login.aspx", data=data, timeout=60)
        # 로그인 결과 진단 (비밀번호는 남기지 않음): 알림창 문구, 이동 스크립트, 쿠키 이름
        alerts = re.findall(r"alert\(['\"]([^'\"]{1,80})", r.text)
        moves = re.findall(r"location(?:\.href)?\s*=\s*['\"]([^'\"]{1,120})", r.text)
        self.login_post = {"status": r.status_code, "url": re.sub(r"\?.*", "", r.url)[-50:], "len": len(r.text),
                           "alerts": alerts[:3], "moves": [re.sub(r"[?&](?:id|pw|pwd)=[^&]*", "", m, flags=re.I) for m in moves[:3]],
                           "cookies": sorted(self.s.cookies.keys())[:10], "hist": [h.status_code for h in r.history],
                           "fields": sorted(k for k in data if k not in ("txt_PWD",))[:12]}
        # 스크립트로 이동하는 페이지면 따라가 봅니다 (SSO 처리 페이지 등)
        for m in moves[:2]:
            if "Login.aspx" in m:
                continue
            try:
                self.s.get(requests_urljoin(r.url, m), timeout=60)
            except Exception:  # noqa: BLE001
                pass
        # 로그인 확인: 농장 목록이 열리면 성공
        t = self.s.get(LIST_URL.format(pn=1), timeout=60)
        if "txt_PWD" in t.text or "Login.aspx" in t.url or "data-fcode" not in t.text and "농장 목록" not in t.text:
            self.login_diag = {"url": re.sub(r"\?.*", "", t.url)[-60:], "len": len(t.text), "has_pwd": "txt_PWD" in t.text,
                               "post": getattr(self, "login_post", None), "uid_len": len(uid)}
            return False
        self.list_html = t.text
        return True

    def starred_farms(self, diag):
        """농장 목록을 한 화면에 1000개씩 보이게 검색한 뒤 고정(★ star_full) 목장만 모읍니다."""
        sp = self.soup(self.list_html)
        diag["list_title"] = (sp.title.get_text(strip=True) if sp.title else "")[:40]
        diag["rows_first"] = len(sp.select("tr[data-fcode]"))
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
            url = LIST_URL.format(pn=1) if not action else requests_urljoin(LIST_URL.format(pn=1), action)
            r = self.s.post(url, data=data, timeout=90)
            sp2 = self.soup(r.text)
            if len(sp2.select("tr[data-fcode]")) >= diag["rows_first"]:
                sp = sp2
                self.list_html = r.text
            diag["rows_all"] = len(sp2.select("tr[data-fcode]"))
        except Exception as e:  # noqa: BLE001
            diag["list_error"] = str(e)
        farms, seen = [], set()
        for pn in range(1, 2):
            rows = sp.select("tr[data-fcode]")
            new = 0
            for tr in rows:
                fc = tr.get("data-fcode")
                if not fc or fc in seen:
                    continue
                seen.add(fc)
                new += 1
                tds = tr.find_all("td")
                star = tr.find("input", {"type": "image"})
                name_btn = tr.find("input", {"type": "submit"})
                name = (name_btn.get("value") if name_btn else "").strip()
                union = tds[14].get_text(strip=True) if len(tds) > 14 else ""
                if star and "star_full" in (star.get("src") or "") and name:
                    farms.append({"fc": fc, "fk": tr.get("data-fkind") or "", "name": name, "union": union})
        diag["stars"] = sum(1 for tr in sp.select("tr[data-fcode]") if "star_full" in str(tr))
        return farms

    def cattle(self, farm):
        """목장의 개체 목록 전체를 읽습니다 (조회만). 이름이 다르거나 다 읽지 못하면 None"""
        self.s.get(FARM_URL.format(fc=farm["fc"], fk=farm["fk"]), timeout=60)
        rows, total = {}, 0
        for pn in range(1, 80):
            r = self.s.get(FARM_URL.split("?")[0] + f"?cp=cattle&pn={pn}", timeout=60)
            sp = self.soup(r.text)
            if pn == 1:
                m = re.search(r"\[착유 목장\s*/\s*([^\]]+)\]", sp.get_text(" "))
                if not m or m.group(1).strip() != farm["name"]:
                    return None
            new = 0
            for tr in sp.select("tr[data-no]"):
                no = int(tr["data-no"])
                td = [x.get_text(strip=True) for x in tr.find_all("td")]
                btn = tr.find("input", class_="l-action-detail")
                if no in rows or len(td) < 13 or not btn:
                    continue
                new += 1
                rows[no] = {"id": btn.get("value", "").strip(), "birth": td[6], "sex": td[7], "par": td[8],
                            "last": td[9], "st": td[10], "out": td[12]}
                total = max(total, no)
            if not new or len(rows) >= total:
                break
            time.sleep(0.2)
        return list(rows.values()) if rows and len(rows) == total else None

    def open_report(self, farm, year):
        """목장을 고르고 MILCO → 개체 분석(예정일) 화면을 엽니다. (화면, 그 해 검정일 목록) 반환"""
        self.s.get(FARM_URL.format(fc=farm["fc"], fk=farm["fk"]), timeout=60)
        r = self.s.get(REPORT_URL, timeout=60)
        sp = self.soup(r.text)
        ysel = sp.find("select", attrs={"name": re.compile(r"id_select_year$")})
        if ysel:
            yopt = ysel.find("option", selected=True)
            if not yopt or yopt.get("value") != str(year):
                sp = self.postback(sp, ysel["name"], {ysel["name"]: str(year)})
        link = sp.find("a", id=re.compile(r"id_link_report_003$"))
        if link:  # 개체 분석(예정일) 보고서 고르기
            m = re.search(r"__doPostBack\('([^']+)'", link.get("href", ""))
            sp = self.postback(sp, m.group(1) if m else "")
        sel = sp.find("select", attrs={"name": re.compile(r"id_select_current_date$")})
        dates = [o.get("value") for o in sel.find_all("option")] if sel else []
        return sp, [d for d in dates if d and d.startswith(str(year))]

    def postback(self, sp, target, extra=None):
        data = form_fields(sp)
        if extra:
            data.update(extra)
        data["__EVENTTARGET"], data["__EVENTARGUMENT"] = target, ""
        r = self.s.post(REPORT_URL, data=data, timeout=90)
        return self.soup(r.text)

    def milco_excel(self, sp, test):
        """열린 보고서 화면에서 검정일(test)을 고르고 엑셀 다운로드. (화면, 파일이름, 형식, 바이트) 반환"""
        sel = sp.find("select", attrs={"name": re.compile(r"id_select_current_date$")})
        if sel:
            cur = sel.find("option", selected=True)
            if not cur or cur.get("value") != test:
                sp = self.postback(sp, sel["name"], {sel["name"]: test})
        btn = sp.find("input", attrs={"name": re.compile(r"id_btn_excel$")})
        if not btn:
            raise RuntimeError("엑셀 다운로드 버튼을 찾지 못함")
        data = form_fields(sp)
        data["__EVENTTARGET"], data["__EVENTARGUMENT"] = "", ""
        data[btn["name"]] = btn.get("value", "")
        r = self.s.post(REPORT_URL, data=data, timeout=120)
        ctype = r.headers.get("content-type", "")
        if "text/html" in ctype and b"<table" not in r.content[:5000].lower():
            raise RuntimeError("엑셀 대신 화면이 돌아옴 (검정 자료가 없거나 세션 만료)")
        cd = r.headers.get("content-disposition", "")
        m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd, re.I)
        fname = unquote(m.group(1)) if m else f"MILCO_{test}.xlsx"
        try:  # 일부 서버는 파일이름을 latin-1로 보냄
            fname = fname.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
        return sp, fname, ctype, r.content


def herd_summary(cows, day):
    """개체 목록 → 두수. 건유는 번호·날짜까지 남겨 앱이 검정·분만 기록과 맞춰 봅니다.
    육성우는 18개월 이상만 셉니다. 산차 0은 나간 소가 남아 있는 일이 많아
    30개월이 넘으면 최근 300일 안에 번식 기록이 있는 소만 셉니다."""
    live = [c for c in cows if not c["out"]]
    adult = [c for c in live if c["par"] not in ("", "0")]
    dry = [c for c in adult if c["st"] == "건유확인"]

    def months(c):
        try:
            return (day - datetime.date.fromisoformat(c["birth"])).days / 30.4
        except ValueError:
            return 999

    def recent(c):
        try:
            return c["st"] in ("발정확인", "수정확인", "임신확인") and (day - datetime.date.fromisoformat(c["last"])).days <= 300
        except ValueError:
            return False
    young = [(months(c), recent(c)) for c in live if c["par"] in ("", "0") and c["sex"] == "암"]
    heifer = sum(m >= 18 and (m <= 30 or ok) for m, ok in young if m < 999)
    return {"date": day.isoformat(), "adult": len(adult), "milking": len(adult) - len(dry),
            "dry": [{"id": c["id"], "d": c["last"]} for c in dry], "heifer18": heifer}


def main():
    import requests
    from bs4 import BeautifulSoup
    import firebase_admin
    from firebase_admin import credentials, firestore

    sa = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not sa:
        log("FIREBASE_SERVICE_ACCOUNT 비밀값이 없습니다")
        return 2
    firebase_admin.initialize_app(credentials.Certificate(json.loads(sa)))
    db = firestore.client()
    # 언제 실제로 돌릴지: 직접 실행(Run workflow), 정해진 날(2일·16일 아침 6시대), 앱의 '지금 업데이트' 요청
    meta_ref = db.collection("capimeta").document("status")
    now = datetime.datetime.now(KST)
    force = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    sched = now.day in (2, 16) and now.hour == 6
    try:
        rq = db.collection("updreq").document("capi").get()
        req_at = (rq.to_dict() or {}).get("at", 0) if rq.exists else 0
        last = meta_ref.get()
        last_at = (last.to_dict() or {}).get("at", 0) if last.exists else 0
    except Exception:  # noqa: BLE001
        req_at, last_at = 0, 0
    if sched and last_at and (now.timestamp() * 1000 - last_at) < 3 * 3600 * 1000:
        sched = False  # 같은 날 이미 돌았음
    if not (force or sched or req_at > last_at):
        log("할 일 없음")
        return 0
    status = {"at": int(time.time() * 1000), "ok": False, "need_password": False, "farms": 0,
              "new": [], "same": 0, "errors": [], "by": "요청" if req_at > last_at else ("직접" if force else "정기")}
    try:
        uid = os.environ.get("CAPI_ID", "").strip()
        pw = os.environ.get("CAPI_PW", "")
        try:
            c = db.collection("capicred").document("intranet").get()
            if c.exists:
                d = c.to_dict() or {}
                if d.get("password"):
                    pw = d["password"]
                if (d.get("user") or "").strip():
                    uid = d["user"].strip()
        except Exception as e:  # noqa: BLE001
            status["errors"].append(f"비밀번호 저장소 읽기 실패: {e}")
        if not uid or not pw:
            status["need_password"] = True  # 앱에서 아이디·비밀번호를 다시 묻도록
            raise RuntimeError("인트라넷 " + ("아이디" if not uid else "비밀번호") + "가 저장돼 있지 않습니다. 앱 › 관리 › 자동 업데이트에서 넣어 주세요")
        it = Intranet(requests, BeautifulSoup)
        if not it.login(uid, pw):
            status["need_password"] = True
            status["diag"] = getattr(it, "login_diag", {})
            raise RuntimeError("인트라넷 로그인 실패. 비밀번호가 바뀌었다면 앱 › 관리에서 새 비밀번호를 넣어 주세요")
        log("인트라넷 로그인 성공")
        status["diag"] = {}
        farms = it.starred_farms(status["diag"])
        status["farms"] = len(farms)
        log(f"고정 목장 {len(farms)}곳")
        year = int(os.environ.get("MILCO_YEAR") or now.year)  # 올해 검정 전부 (이미 받은 검정일은 건너뜀)
        for f in farms:
            try:
                sp, dates = it.open_report(f, year)
                if not dates:
                    status["errors"].append(f"{f['name']}: {year}년 검정 없음")
                    continue
                for test in dates:
                    td = f"{test[:4]}-{test[4:6]}-{test[6:8]}"
                    key = re.sub(r"[^0-9A-Za-z_-]", "", f"{f['union'] or f['fc'][:12]}_{test}")[:60]
                    ref = db.collection("milcoraw").document(key)
                    if ref.get().exists:
                        status["same"] += 1
                        continue
                    try:
                        sp, fname, ctype, content = it.milco_excel(sp, test)
                    except Exception as e:  # noqa: BLE001
                        status["errors"].append(f"{f['name']} {td}: {e}")
                        continue
                    if len(content) > 650_000:  # Firestore 문서 1MB 한도 (base64로 1.33배)
                        status["errors"].append(f"{f['name']} {td}: 파일이 너무 큼")
                        continue
                    ref.set({"farm": f["name"], "testDate": td, "fname": fname, "ctype": ctype,
                             "b64": base64.b64encode(content).decode(), "size": len(content),
                             "at": int(time.time() * 1000), "done": False})
                    status["new"].append(f"{f['name']} {td}")
                    time.sleep(0.5)
            except Exception as e:  # noqa: BLE001
                status["errors"].append(f"{f['name']}: {e}")
            time.sleep(1)
        # 두수(건유·육성): 개체 목록에서 읽어 capimeta/herd에 둡니다. 못 읽은 목장은 지난 값을 그대로 둡니다
        herd = {}
        for f in farms:
            try:
                cows = it.cattle(f)
                if cows:
                    herd[f["name"]] = herd_summary(cows, now.date())
            except Exception:  # noqa: BLE001
                pass
        if herd:
            db.collection("capimeta").document("herd").set({"at": int(time.time() * 1000), "farms": herd}, merge=True)
        status["herd"] = len(herd)
        if len(herd) < len(farms):
            status["errors"].append(f"두수를 읽지 못한 목장 {len(farms) - len(herd)}곳")
        status["ok"] = not status["errors"]
        log(f"완료: 새 검정 {len(status['new'])}건, 이미 있음 {status['same']}, 오류 {len(status['errors'])}")
    except Exception as e:  # noqa: BLE001
        status["errors"].append(str(e))
        log("실패: " + str(e).split("\n")[0])
    status["at"] = int(time.time() * 1000)
    meta_ref.set(status)
    return 0 if status["ok"] or status["new"] else 1


if __name__ == "__main__":
    sys.exit(main())
