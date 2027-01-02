# -*- coding: utf-8 -*-
# ① DCIC 검정자료 → DairyCloud '개체추가' 엑셀 자동 업로드
#
# 매월 DairyCloud 농장목록의 '고정(★)' 목장 전체에 대해, 해당월(YYYYMM) 검정자료를
# DCIC에서 받아(비번 불필요) DairyCloud 개체관리 '엑셀업로드' 모달에 넣는다.
# 이미 그 달 파일이 업로드 이력에 있으면 건너뛴다(완료 추적 = 업로드 이력 자체).
#
# 아키텍처(2026-12-06, Playwright 전환):
#  - 로그인/고정목장 열거/DCIC 다운로드/상태기록 = requests+firebase_admin (검증 완료, 그대로).
#  - 업로드만 Playwright(headless chromium). 이유: 업로드 이력표와 hide_excelupload_common이
#    '엑셀업로드' 모달을 여는 ASP.NET AJAX(UpdatePanel) 비동기 포스트백 응답에만 실려서,
#    정적 HTTP 파싱으로는 못 잡음(2026-12-02 run#1 전부 실패 원인). 실제 브라우저로 모달을
#    열면 페이지 JS가 그대로 구동되어 모달·blueimp 업로더·완료 포스트백이 자연히 동작한다.
#  - requests 세션 쿠키를 Playwright 컨텍스트로 넘겨 같은 인트라넷 세션을 공유한다.
#  - 완료월 skip 판정과 업로드 성공 검증 모두 '모달 이력표'를 읽어서 한다(가장 견고).
#
# *** 미검증(1목장 end-to-end 실행 전까지): 모달 내부 셀렉터 3개 ***
#   - 파일 input / 사료회사 select / 완료 버튼. ASP.NET 컨트롤 '이름'(name) 기반 셀렉터로
#     작성했고, 1목장 검증 실행에서 실제 DOM으로 CONFIRM/보정한다. 검증·승인 전 cron 금지.
#
# 비밀번호는 입력·저장 금지. 자격증명은 env(CAPI_ID/CAPI_PW) 또는 Firestore capicred/intranet
# (FIREBASE_SERVICE_ACCOUNT)에서만 읽는다. 공개 레포엔 자료·비밀 로그 금지(--quiet).

import argparse
import datetime
import json
import os
import re
import sys
import tempfile
import time
from urllib.parse import urljoin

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

# 모달 셀렉터 — 2026-12-06 브라우저 검증 흐름 반영: 파일첨부→사료회사→파일등록(blueimp phase1)
#   →'검정성적 분석 결과' 미리보기→선택등록(실제 커밋). name/id 끝매칭 + 텍스트 폴백(실제 DOM
#   미확정이라 다중 후보). ASP.NET은 긴 ctl00$...$name 로 렌더, id는 $→_ 치환.
SEL_OPEN = ['[name$="btn_right_excelupload"]', '[id$="btn_right_excelupload"]']   # 모달 열기
SEL_FEED = ['[name$="select_excelupload_section"]', '[id$="select_excelupload_section"]']  # 사료회사
SEL_UPLOAD = ['[id$="popup_excelupload_upload"]', '[name$="popup_excelupload_upload"]']    # 파일등록
SEL_SAVE = ['[id$="btn_excelparsing_save"]', '[name$="btn_excelparsing_save"]',
            '[name$="btn_excelupload_completed"]', '[id$="btn_excelupload_completed"]']    # 선택등록(커밋)
TXT_OPEN = ["엑셀업로드", "엑셀 업로드"]
TXT_UPLOAD = ["파일 등록", "파일등록"]
TXT_SAVE = ["선택등록", "선택 등록"]


def log(m):
    print(m, flush=True)


def _retry(fn, tries=3, base=3.0, cap=10.0, label=""):
    """예외(연결 타임아웃 등) 시 지수 백오프로 재시도. GitHub Actions→한국서버 간헐 실패 대비.
    fn이 정상 반환(값/False/None)하면 재시도 안 함 — 네트워크 예외만 재시도 대상."""
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            last = e
            if i < tries - 1:
                wait = min(cap, base * (2 ** i))
                log(f"재시도 {label} {i + 1}/{tries - 1} ({str(e)[:50]}) {wait:.0f}s")
                time.sleep(wait)
    raise last


def form_fields(soup, form=None):
    """ASP.NET 폼의 현재 값(hidden/text/선택 체크박스/select). 버튼·file 제외. (capi_milco와 동일)"""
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


def history_has_month(html, mon):
    """업로드 이력(모달 HTML)에 그 달(YYYYMM) 파일이 있으면 True = 완료(skip).
    이력의 .xls 파일명에 그 달이 들어가면 완료로 봄 — CI의 `NewEX<code8><YYYYMM>.xls`와
    브라우저 백필의 `<목장명>_<YYYYMM>.xls` 둘 다 인식(신규목장 중복 재등록 방지)."""
    txt = re.sub(r"<[^>]+>", " ", html)
    return bool(re.search(r"[\w가-힣]*" + re.escape(mon) + r"\.xls", txt))


class Intranet:
    """requests 기반: 로그인 + 고정목장 열거 (검증 완료 코드, 변경 없음)."""

    def __init__(self, requests_mod, bs):
        self.s = requests_mod.Session()
        self.s.headers["User-Agent"] = UA
        self.bs = bs

    def soup(self, html):
        return self.bs(html, "html.parser")

    def login(self, uid, pw):
        r = self.s.get(LOGIN_URL, timeout=(12, 60))
        data = form_fields(self.soup(r.text))
        data.update({"txt_ID": uid, "txt_PWD": pw, "btn_Login.x": "20", "btn_Login.y": "10"})
        r = self.s.post(LOGIN_URL, data=data, timeout=(12, 60))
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

    def cookies_for_playwright(self):
        out = []
        for c in self.s.cookies:
            out.append({"name": c.name, "value": c.value, "url": BASE})
        return out


def dcic_download(requests_mod, code8, mon):
    """DCIC 2-step: 파일명 받기 → 파일 받기. (code8 = congcode4+farmcode4)"""
    s = requests_mod.Session()
    s.headers["User-Agent"] = UA
    cong, farm = code8[:4], code8[4:8]
    r1 = s.post(DCIC_NAME, data={"mon": mon, "congcode": cong, "farmcode": farm}, timeout=(12, 60))
    m = re.search(r'NewEX\d+%s\.xls' % re.escape(mon), r1.text) or re.search(r'NewEX\d+\.xls', r1.text)
    if not m:
        return None, None
    fname = m.group(0)
    r2 = s.post(DCIC_FILE, data={"fileName": fname}, timeout=(12, 120))
    if not r2.content or r2.content[:4] == b"<!DO" or b"<html" in r2.content[:200].lower():
        return None, None
    return fname, r2.content


# ---------------------------------------------------------------------------
# Playwright 업로드: 실제 브라우저로 모달을 열어 blueimp 업로더 + 완료 포스트백을 구동.
# ---------------------------------------------------------------------------
def _first(page, selectors):
    """후보 셀렉터들 중 먼저 매칭되는 엘리먼트."""
    for s in selectors:
        try:
            el = page.query_selector(s)
            if el:
                return el
        except Exception:
            pass
    return None


def _click_any(page, selectors, texts=()):
    """후보 셀렉터(끝매칭) → 텍스트 순으로 시도해 클릭. 성공 시 True."""
    el = _first(page, selectors)
    if el:
        try:
            el.click()
            return True
        except Exception:
            try:
                el.evaluate("e => e.click()")  # 가려짐/핸들러형 대비 JS 클릭
                return True
            except Exception:
                pass
    for t in texts:
        try:
            page.get_by_text(t, exact=False).first.click(timeout=3000)
            return True
        except Exception:
            pass
    return False


def _collect_controls(page):
    """모달 컨트롤 인벤토리(name/id/value/text) = 셀렉터 보정용 진단. 농가자료 아님."""
    js = ("() => {const q=s=>Array.from(document.querySelectorAll(s));"
          "const vis=e=>!!(e.offsetParent||e.getClientRects().length);"
          "return {files:q('input[type=file]').map(e=>({name:e.name,id:e.id,vis:vis(e)})),"
          "selects:q('select').map(e=>({name:e.name,id:e.id,opts:Array.from(e.options).slice(0,8).map(o=>o.value)})),"
          "buttons:q('input[type=button],input[type=submit],button,a').map(e=>"
          "({name:e.name||'',id:e.id||'',val:e.value||'',txt:(e.textContent||'').trim().slice(0,24),vis:vis(e)}))"
          ".filter(b=>(b.name||b.id||b.val||b.txt)&&b.vis).slice(0,80)};}")
    try:
        return page.evaluate(js)
    except Exception as e:
        return {"err": str(e)[:80]}


def _wait_preview(page, timeout=20000):
    """파일등록(blueimp phase1) 후 '검정성적 분석 결과' 미리보기 렌더 대기.
    등록대상으로 보이는 개체 행수(보이는 체크박스 수, best-effort) 반환. 판단 불가 시 -1.
    헤드리스에서 고정대기가 모자라 빈 상태로 선택등록되는 문제 방지."""
    js = ("() => {const vis=e=>!!(e.offsetParent||e.getClientRects().length);"
          "return Array.from(document.querySelectorAll('input[type=checkbox]')).filter(vis).length;}")
    deadline = time.time() + timeout / 1000.0
    last = -1
    while time.time() < deadline:
        try:
            n = page.evaluate(js)
        except Exception:
            n = -1
        last = n
        if isinstance(n, int) and n >= 1:
            page.wait_for_timeout(600)  # 살짝 안정화 후 재집계
            try:
                return page.evaluate(js)
            except Exception:
                return n
        page.wait_for_timeout(500)
    return last


def _preview_diag(page):
    """미리보기(phase1) 단계 DOM 진단 — 버튼/체크박스/테이블행수/상태 키워드. 농가자료 아님(키워드만)."""
    js = ("() => {const vis=e=>!!(e.offsetParent||e.getClientRects().length);"
          "const q=s=>Array.from(document.querySelectorAll(s));"
          "const cbs=q('input[type=checkbox]').filter(vis).length;"
          "const tr=q('table').map(t=>t.querySelectorAll('tr').length).sort((a,b)=>b-a).slice(0,5);"
          "const btns=q('input[type=button],input[type=submit],button,a').filter(vis)"
          ".map(e=>({name:e.name||'',id:e.id||'',val:e.value||'',txt:(e.textContent||'').trim().slice(0,20)}))"
          ".filter(b=>b.name||b.id||b.val||b.txt).slice(0,40);"
          "const t=(document.body.innerText||'');"
          "const hints=(t.match(/검정성적 분석 결과|성공적으로|등록되었습니다|자료가 없습니다|등록할|대상/g)||[]).slice(0,12);"
          "return {checkboxes:cbs, tableRows:tr, buttons:btns, hints:hints};}")
    try:
        return page.evaluate(js)
    except Exception as e:
        return {"err": str(e)[:80]}


def _open_upload_modal(page):
    """엑셀업로드 모달을 열고, 파일 input이 나타날 때까지 대기. 모달 HTML 반환."""
    if not _click_any(page, SEL_OPEN, TXT_OPEN):
        raise RuntimeError("모달 열기 버튼 못 찾음(btn_right_excelupload)")
    # 모달 열기 = 비동기 포스트백. 파일 input이 붙을 때까지 대기(이력표 delta 포함).
    page.wait_for_selector("input[type=file]", state="attached", timeout=20000)
    page.wait_for_timeout(700)
    return page.content()


# 업로드 이력 최신행 텍스트(사료회사 재사용용). NewEX 파일명 든 첫 행 = NO.1 = 최신.
_HIST_JS = ("() => {const rows=Array.from(document.querySelectorAll('tr'));"
            "for(const r of rows){const t=(r.textContent||'');"
            "if(/NewEX\\d+\\.xls/.test(t)) return t.replace(/\\s+/g,' ').trim().slice(0,200);}"
            "return '';}")


def _feed_select(page):
    """사료회사 select 엘리먼트(정밀 셀렉터 → A01 옵션 가진 select 폴백)."""
    el = _first(page, SEL_FEED)
    if el:
        return el
    try:
        for s in page.query_selector_all("select"):
            vals = [(o.get_attribute("value") or "") for o in s.query_selector_all("option")]
            if FEED_PURINA in vals:
                return s
    except Exception:
        pass
    return None


def _set_feed_farm(page):
    """사료회사를 **목장별로**: 그 목장 업로드 이력 최신행의 社를 select 옵션텍스트와 대조해
    같은 값으로 선택(목장마다 다름 — A목장=퓨리나, B목장=CJ 등). 이력 없으면 퓨리나(A01) 기본.
    개체데이터엔 무관하나 기록 정합성 위해 정확한 라벨을 붙인다. 선택한 value 반환(없으면 None)."""
    el = _feed_select(page)
    if not el:
        return None
    options = {}  # {옵션텍스트: value}
    for o in el.query_selector_all("option"):
        t = (o.text_content() or "").strip()
        v = o.get_attribute("value") or ""
        if t and v:
            options[t] = v
    chosen = None
    try:
        hist = page.evaluate(_HIST_JS)
    except Exception:
        hist = ""
    if hist:  # 긴 이름부터 대조(짧은 'CJ' 등 오탐 방지)
        for name in sorted(options, key=len, reverse=True):
            if name in hist:
                chosen = options[name]
                break
    if not chosen:  # 이력 없으면 퓨리나(A01), 없으면 첫 옵션
        chosen = FEED_PURINA if FEED_PURINA in options.values() else next(iter(options.values()), None)
    if chosen:
        try:
            el.select_option(chosen)
            return chosen
        except Exception:
            pass
    return None


def playwright_upload(cookies, farms, months, args, report, requests_mod):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
        ctx = browser.new_context(user_agent=UA, ignore_https_errors=True)
        ctx.add_cookies(cookies)
        # 완료 시 confirm/alert 자동 수락 + 메시지 캡처("성공적으로 등록되었습니다" 등 = 커밋 성공/사유 신호)
        dialog_msgs = []

        def _on_dialog(d):
            try:
                dialog_msgs.append((d.message or "").strip())
            except Exception:
                pass
            try:
                d.accept()
            except Exception:
                pass

        ctx.on("dialog", _on_dialog)
        page = ctx.new_page()
        page.set_default_timeout(60000)

        # 쿠키 공유 검증: cattlebreed가 로그인페이지로 튕기면 세션전달 실패.
        page.goto(CATTLE_UPLOAD_URL, wait_until="domcontentloaded")
        if "Login.aspx" in page.url:
            report["error"].append("세션전달 실패(쿠키 공유 안됨) — 전목장 중단")
            browser.close()
            return

        for f in farms:
            if not f["code"] or len(f["code"]) != 8:
                report["no_code"].append(f["name"])
                continue
            try:
                page.goto(FARM_URL.format(fc=f["fc"], fk=f["fk"]), wait_until="domcontentloaded")
                for mon in months:
                    tag = f"{f['name']} {mon}"
                    try:
                        page.goto(CATTLE_UPLOAD_URL, wait_until="domcontentloaded")
                        modal_html = _open_upload_modal(page)
                        if not report.get("diag"):  # 첫 모달에서 1회 DOM 진단(셀렉터 보정용)
                            report["diag"] = _collect_controls(page)
                        if history_has_month(modal_html, mon):
                            report["skip"].append(tag)
                            continue
                        fname, content = _retry(
                            lambda: dcic_download(requests_mod, f["code"], mon), label="dcic")
                        if not content:
                            report["nodata"].append(tag)  # DCIC 그 달 자료 없음
                            continue
                        if args.out:
                            os.makedirs(args.out, exist_ok=True)
                            with open(os.path.join(args.out, fname), "wb") as w:
                                w.write(content)
                        if args.dry_run:
                            report["upload"].append(tag + "(dry)")
                            continue
                        # 임시 파일로 저장 후 모달 파일 input에 주입
                        tmp = os.path.join(tempfile.gettempdir(), fname)
                        with open(tmp, "wb") as w:
                            w.write(content)
                        fin = (page.query_selector('input[type="file"][name="files[]"]')
                               or page.query_selector('input[type="file"]'))
                        if not fin:
                            raise RuntimeError("파일 input 못 찾음")
                        fin.set_input_files(tmp)
                        _set_feed_farm(page)  # 목장별 사료회사(이력 재사용, 없으면 퓨리나)
                        page.wait_for_timeout(400)
                        # 1) 파일등록 = blueimp phase1 업로드 → '검정성적 분석 결과' 미리보기
                        dialog_msgs.clear()  # 이 파일에 대한 서버 응답(거부/안내)만 보려고 비움
                        if not _click_any(page, SEL_UPLOAD, TXT_UPLOAD):
                            raise RuntimeError("파일등록 버튼 못 찾음(popup_excelupload_upload)")
                        try:
                            page.wait_for_load_state("networkidle", timeout=30000)
                        except Exception:
                            pass
                        page.wait_for_timeout(1200)  # 거부 다이얼로그가 뜰 여유
                        # 그 달 검정자료가 없으면(빈 DCIC 파일) 서버가 '[검정성적] 헤더를 찾을 수 없습니다'로 거부함.
                        # 오류가 아니라 nodata로 건너뛴다(커밋 시도 안 함) — 검정 없는 달의 80/80 실패 방지.
                        pmsg = " | ".join(m for m in dialog_msgs if m)
                        if re.search(r"찾을\s*수\s*없|헤더.*없|검정성적.*없", pmsg):
                            report["nodata"].append(tag + "(검정 없음)")
                            continue
                        # 고정대기 대신 미리보기 렌더까지 대기(헤드리스 빈커밋 방지). rows=보이는 개체 체크박스 수.
                        rows = _wait_preview(page, timeout=20000)
                        if not report.get("diag_preview"):  # 미리보기 단계 DOM 1회 진단(원인규명용)
                            report["diag_preview"] = _preview_diag(page)
                        if rows == 0:
                            # 미리보기 0행 = 그 달 등록대상 개체 없음(예: 12월 자료 미생성). 커밋 안 함(안전).
                            report["nodata"].append(tag + "(미리보기0행)")
                            continue
                        dialog_msgs.clear()
                        # 2) 선택등록 = 실제 개체 등록(커밋). 전개체 기본선택이라 행선택 불필요.
                        if not _click_any(page, SEL_SAVE, TXT_SAVE):
                            raise RuntimeError("선택등록 버튼 못 찾음(btn_excelparsing_save)")
                        try:
                            page.wait_for_load_state("networkidle", timeout=30000)
                        except Exception:
                            pass
                        page.wait_for_timeout(1500)  # 완료 포스트백/다이얼로그 처리 여유
                        msg = " | ".join(m for m in dialog_msgs if m)[:140]
                        try:
                            os.remove(tmp)
                        except Exception:
                            pass
                        # 검증: (1) 완료 다이얼로그 "성공...등록" 또는 (2) 이력표 재확인(가장 견고)
                        ok_msg = ("성공" in msg and "등록" in msg)
                        page.goto(CATTLE_UPLOAD_URL, wait_until="domcontentloaded")
                        after = _open_upload_modal(page)
                        if history_has_month(after, mon) or ok_msg:
                            report["upload"].append(tag)
                        else:
                            detail = msg or (("미리보기%s행" % rows) if rows >= 0 else "미리보기미확인")
                            report["error"].append(tag + ": 완료후 이력 미확인 [" + detail + "]")
                        time.sleep(1)
                    except Exception as e:
                        report["error"].append(f"{tag}: {str(e)[:60]}")
            except Exception as e:
                report["error"].append(f"{f['name']}: {str(e)[:80]}")
            time.sleep(0.5)

        browser.close()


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
    try:
        ok = _retry(lambda: it.login(uid, pw), label="login")
    except Exception as e:
        log(f"로그인 네트워크 실패(재시도 소진): {str(e)[:80]}")
        ok = False
    if not ok:
        log("인트라넷 로그인 실패(비번 변경 시 앱 관리에서 갱신, 또는 연결 불가).")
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

    report = {"months": months, "skip": [], "upload": [], "nodata": [], "error": [], "no_code": [],
              "diag": {}, "diag_preview": {}}
    try:
        playwright_upload(it.cookies_for_playwright(), farms, months, args, report, requests)
    except Exception as e:
        report["error"].append(f"playwright 초기화 실패: {str(e)[:120]}")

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
                "diag": report.get("diag", {}),  # 모달 컨트롤 인벤토리(셀렉터 보정용)
                "diag_preview": report.get("diag_preview", {}),  # 미리보기(phase1) 단계 진단(커밋 원인규명용)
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
