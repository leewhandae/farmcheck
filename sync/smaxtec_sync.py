# smaXtec → 목장 현장점검(Firebase) 자동 연동
#
# GitHub Actions가 매일 실행합니다 (.github/workflows/smaxtec-sync.yml).
# 필요한 값은 모두 GitHub 저장소의 Secrets에서 받습니다. 이 파일에는 비밀번호가 없습니다.
#   SMAXTEC_USER              smaXtec 로그인 이메일
#   SMAXTEC_PASSWORD          smaXtec 비밀번호
#   FIREBASE_SERVICE_ACCOUNT  Firebase 서비스 계정 키(JSON 전체)
#   SMAXTEC_ORG_IDS           (선택) 목장 ID를 쉼표로. 비우면 계정에 연결된 목장을 모두 읽습니다
#
# 공개 저장소의 실행 기록(로그)은 누구나 볼 수 있습니다. 그래서 목장 이름이나 숫자는
# 로그에 쓰지 않고, 결과와 진단 내용은 Firebase의 sxmeta/status 문서에만 저장합니다.
# 앱의 '관리' 화면에서 그 내용을 볼 수 있습니다.

import collections
import datetime
import json
import os
import re
import sys
import time
import traceback

API = "https://api.smaxtec.com/api/v2"
KST = datetime.timezone(datetime.timedelta(hours=9))

# 앱의 smaXtec 현황 칸 (index.html의 SX_GROUPS와 같은 이름)
EMPTY = {
    "herd": {"total": "", "milking": "", "dry": "", "heifer": ""},
    "fert": {"fresh": "", "open": "", "preg": "", "cycle": "", "heat_delay": "", "long_open": "", "no_breed": ""},
    "health": {"temp_hi": "", "temp_lo": "", "rum_lo": "", "rum_floor": "", "act_lo": "", "drink": ""},
    "todo": {"health_plus": "", "calv_abn": "", "insem": "", "preg_check": "", "relapse": "", "dry_off": "", "calv_soon": "", "upcoming": "", "watch": ""},
}

# 할 일(todo) 종류 이름 → 앱 칸. 위에서부터 먼저 맞는 것 하나에만 넣습니다.
TODO_RULES = [
    # smaXtec 실제 data_type (2026-11 확인): health, dry_off, pregnancy_check, insemination, watchlist,
    # calving_detection_confirmation, calving_confirmation_2, conspicuous_activity_pattern
    (("todo", "health_plus"), r"^health$|health.?plus|health_check|sick|treatment"),
    (("todo", "calv_soon"), r"calving_detection"),
    (("todo", "upcoming"), r"calving_confirmation"),
    (("todo", "relapse"), r"conspicuous_activity|(heat|cycle).*(after|post).*(preg|insem)|re.?heat|abortion|relapse"),
    (("todo", "calv_abn"), r"calving.*(abnormal|issue|problem|complication)|after.?calving|post.?partum|fresh_cow"),
    (("todo", "preg_check"), r"preg(nancy)?.?(check|test|confirm|diag)"),
    (("todo", "insem"), r"insem|heat|estrus|oestrus|breeding"),
    (("todo", "dry_off"), r"dry.?off|drying"),
    (("todo", "calv_soon"), r"calving.?(soon|imminent|alarm|alert)|labou?r|birth"),
    (("todo", "upcoming"), r"upcoming|expected.?calving|calving"),
    (("todo", "watch"), r"watch|observ"),
    (("health", "temp_hi"), r"temp.*(inc|rise|high|up)|fever"),
    (("health", "temp_lo"), r"temp.*(dec|drop|low|down)"),
    (("health", "rum_floor"), r"rumin.*(limit|thresh|floor|min)"),
    (("health", "rum_lo"), r"rumin.*(dec|drop|low|down)"),
    (("health", "act_lo"), r"activ.*(dec|drop|low|down)"),
    (("health", "drink"), r"drink|water"),
]


def log(msg):
    print(msg, flush=True)


def now_ms():
    return int(time.time() * 1000)


# ---------------------------------------------------------------- smaXtec API
class Smaxtec:
    def __init__(self, requests_mod):
        self.rq = requests_mod
        self.s = requests_mod.Session()
        self.s.headers["Accept"] = "application/json"
        self.auth_style = None
        self.login_json = None

    def login(self, user, password):
        last = None
        for kw in ({"json": {"user": user, "password": password}},
                   {"data": {"user": user, "password": password}}):
            r = self.s.post(API + "/users/credentials", timeout=40, **kw)
            last = r.status_code
            if r.status_code < 400:
                try:
                    self.login_json = r.json()
                except ValueError:
                    self.login_json = {"_text": r.text[:0], "_content_type": r.headers.get("content-type", "")}
                self.login_shape = shape(self.login_json)
                self.token = find_token(self.login_json)
                if not self.token:
                    self.token = r.headers.get("X-Session-Token") or r.headers.get("Authorization") or ""
                    if not looks_token(self.token):
                        raise RuntimeError("smaXtec 로그인 응답에서 토큰을 찾지 못했습니다")
                return
        self.login_failed = last in (400, 401, 403)
        raise RuntimeError(f"smaXtec 로그인 실패 (HTTP {last}). 비밀번호가 바뀌었다면 앱 › 관리에서 새 비밀번호를 넣어 주세요")

    def get(self, path, **params):
        styles = [self.auth_style] if self.auth_style else ["Bearer ", ""]
        for st in styles:
            r = self.s.get(API + path, params=params or None, timeout=60,
                           headers={"Authorization": st + self.token})
            if r.status_code in (401, 403) and not self.auth_style:
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code} {path_shape(path)}")
            self.auth_style = st
            return r.json() if r.content else None
        raise RuntimeError(f"권한 없음 {path_shape(path)}")

    def get_json(self, path, body):
        """JSON 바디를 싣는 GET (smaXtec /data/animals/{id}.json 가 이 방식). 값은 로그에 안 남김."""
        styles = [self.auth_style] if self.auth_style else ["Bearer ", ""]
        for st in styles:
            r = self.s.get(API + path, json=body, timeout=60,
                           headers={"Authorization": st + self.token})
            if r.status_code in (401, 403) and not self.auth_style:
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code} {path_shape(path)}")
            self.auth_style = st
            return r.json() if r.content else None
        raise RuntimeError(f"권한 없음 {path_shape(path)}")


def path_shape(p):
    return re.sub(r"[0-9a-f]{24}", ":id", p)


def shape(o, depth=0):
    """응답의 모양만 (키 이름과 값 종류) — 값 자체는 남기지 않습니다."""
    if depth > 3:
        return "…"
    if isinstance(o, dict):
        return {k: shape(v, depth + 1) for k, v in list(o.items())[:30]}
    if isinstance(o, list):
        return {"_list": len(o), "_item": shape(o[0], depth + 1) if o else None}  # Firestore는 배열 안 배열을 못 받음
    if isinstance(o, str):
        return f"str({len(o)}{',jwt' if o.count('.') == 2 and len(o) > 40 else ''})"
    return type(o).__name__


def looks_token(v):
    return isinstance(v, str) and len(v) > 20 and " " not in v


def find_token(o, depth=0):
    if depth > 4:
        return None
    if depth == 0 and looks_token(o):
        return o
    if isinstance(o, dict):
        for k in ("token", "access_token", "accessToken", "session_token", "sessionToken", "jwt", "id_token", "idToken", "auth_token", "api_token", "key"):
            v = o.get(k)
            if looks_token(v):
                return v
        for k, v in o.items():  # 이름이 달라도 JWT 모양(점 2개)이면 토큰으로 봅니다
            if looks_token(v) and v.count(".") == 2 and len(v) > 40:
                return v
        for v in o.values():
            t = find_token(v, depth + 1)
            if t:
                return t
    if isinstance(o, list):
        for v in o:
            t = find_token(v, depth + 1)
            if t:
                return t
    return None


def find_orgs(o, depth=0, out=None):
    """로그인 응답 안에서 {id, name} 모양의 목장 목록을 찾습니다."""
    out = {} if out is None else out
    if depth > 5:
        return out
    if isinstance(o, dict):
        oid = o.get("organisation_id") or o.get("_id") or o.get("id")
        name = o.get("organisation_name") or o.get("name")
        if isinstance(oid, str) and re.fullmatch(r"[0-9a-f]{24}", oid) and isinstance(name, str):
            out.setdefault(oid, name)
        for v in o.values():
            find_orgs(v, depth + 1, out)
    elif isinstance(o, list):
        for v in o:
            find_orgs(v, depth + 1, out)
    return out


def find_org_ids(o, depth=0, out=None):
    """'organisation'이 들어간 키에 있는 24글자 ID를 모읍니다."""
    out = set() if out is None else out
    if depth > 6:
        return out
    if isinstance(o, dict):
        for k, v in o.items():
            if "organi" in k.lower():
                if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{24}", v):
                    out.add(v)
                elif isinstance(v, list):
                    out |= {x for x in v if isinstance(x, str) and re.fullmatch(r"[0-9a-f]{24}", x)}
            find_org_ids(v, depth + 1, out)
    elif isinstance(o, list):
        for v in o:
            find_org_ids(v, depth + 1, out)
    return out


def parse_org_name(name):
    """'693.대성우목장(김포)' → ('693', '대성우목장', '김포')"""
    m = re.match(r"\s*(\d+)\s*[.\-_ ]\s*(.+?)\s*(?:\((.+)\))?\s*$", name or "")
    if not m:
        return None
    return m.group(1), m.group(2).strip(), (m.group(3) or "").strip()


def as_list(j):
    if isinstance(j, list):
        return j
    if isinstance(j, dict):
        for k in ("data", "items", "results", "animals", "todos", "reports"):
            if isinstance(j.get(k), list):
                return j[k]
    return []


TYPE_KEYS = ("data_type", "event_type", "todo_category", "category", "alarm_type", "type", "reason", "subtype", "kind", "name", "todo_type")


def todo_type(t):
    """할 일의 세부 종류. smaXtec은 todo_type이 'animal'로 같고 세부 종류는 data 안에 있습니다."""
    if not isinstance(t, dict):
        return "unknown"
    for src in (t.get("data") if isinstance(t.get("data"), dict) else {}, t):
        for k in TYPE_KEYS:
            v = src.get(k)
            if isinstance(v, str) and v and v.lower() not in ("animal", "organisation", "group"):
                return v
    return str(t.get("todo_type") or "unknown")


def todo_active(t):
    """지금 유효한 할 일만 (현황판처럼). 앞으로 할 예정인 것과 기한이 지난 것은 뺍니다."""
    if not isinstance(t, dict) or t.get("done"):
        return False
    now = datetime.datetime.now(datetime.timezone.utc)

    def when(v):
        if not isinstance(v, str) or not v:
            return None
        try:
            d = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            return None
    vf, vt = when(t.get("valid_from")), when(t.get("valid_to"))
    # 시작 시각은 목장 현지 시각을 UTC처럼 적어 둡니다 (밤 11:59 음수 알림이 아침 9시 전엔 '미래'로 보여 빠지던 문제, 2026-11-29)
    return (vf is None or vf <= now + datetime.timedelta(hours=9)) and (vt is None or vt >= now)


def todo_sub_counts(todos):
    """data 안의 짧은 글자 값들을 값별로 셉니다 (세부 종류가 어느 칸에 있는지 찾기용)."""
    c = collections.defaultdict(collections.Counter)
    for t in todos[:2000]:
        if not isinstance(t, dict):
            continue
        d = t.get("data") if isinstance(t.get("data"), dict) else {}
        for k, v in list(d.items()) + [(f"_{k}", v) for k, v in t.items() if k != "data"]:
            if isinstance(v, str) and 0 < len(v) <= 40 and not re.fullmatch(r"[0-9a-f]{24}|\d{4}-\d\d-\d\d.*", v):
                c[k][v] += 1
    return {k: dict(v.most_common(15)) for k, v in c.items() if len(v) <= 40}


def map_todos(type_counts, snap):
    used = {}
    for typ, n in type_counts.items():
        low = typ.lower()
        for (grp, key), pat in TODO_RULES:
            if re.search(pat, low):
                cur = snap[grp][key]
                snap[grp][key] = str((int(cur) if cur else 0) + n)
                used[typ] = f"{grp}.{key}"
                break
    return used


def value_counts(rows, limit_fields=40):
    """동물 목록에서 값 종류가 적은 칸만 골라 값별 마리수를 셉니다 (번호·날짜 같은 칸은 뺌)."""
    fields = collections.defaultdict(collections.Counter)
    for a in rows:
        if not isinstance(a, dict):
            continue
        flat = {}
        for k, v in a.items():
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    flat[f"{k}.{k2}"] = v2
            else:
                flat[k] = v
        for k, v in flat.items():
            if isinstance(v, (str, bool)) or v is None:
                fields[k][str(v)] += 1
    out = {}
    for k, c in fields.items():
        # 소 이름·이표번호·날짜처럼 개체마다 다른 값은 진단에 넣지 않습니다
        if re.search(r"name|_id$|^id$|tag|number|mark|date|time|_at$|official|device|serial", k.lower()):
            continue
        if len(c) >= max(3, len(rows) * 0.5):
            continue
        if any(re.fullmatch(r"[0-9a-f]{24}|\d{4}-\d\d-\d\d.*", v) for v in c):
            continue
        if 1 < len(c) <= 12 or (len(c) == 1 and len(rows) > 3):
            out[k] = dict(c.most_common(12))
        if len(out) >= limit_fields:
            break
    return out


def count_where(rows, field_pats, value_pats):
    """field 이름과 값이 정규식에 맞는 동물 수. 맞는 칸이 없으면 None."""
    seen = False
    n = 0
    for a in rows:
        if not isinstance(a, dict):
            continue
        flat = {}
        for k, v in a.items():
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    flat[f"{k}.{k2}"] = v2
            else:
                flat[k] = v
        hit = False
        for k, v in flat.items():
            if re.search(field_pats, k.lower()) and isinstance(v, str):
                seen = True
                if re.search(value_pats, v.lower()):
                    hit = True
        n += hit
    return n if seen else None


def from_animals(rows, snap):
    """smaXtec 동물 목록: lactation_status(Lactating_Cow/Dry_Cow/Young_Cow), lifecycle.state(pregnant 등)"""
    if rows and any(isinstance(a, dict) and isinstance(a.get("lifecycle"), dict) for a in rows):
        today = datetime.datetime.now(KST).date()
        preg = opn = fresh = 0
        for a in rows:
            if not isinstance(a, dict):
                continue
            lc = a.get("lifecycle") if isinstance(a.get("lifecycle"), dict) else {}
            st = str(lc.get("state") or "").lower()
            lact = str(a.get("lactation_status") or "").lower()
            if st == "pregnant":
                preg += 1
            else:  # 현황판 공태우는 임신이 아닌 소 전체(육성 포함)와 가장 가깝습니다
                opn += 1
            cd = lc.get("last_calving_detection") or lc.get("last_calving_date")
            if isinstance(cd, str) and lact.startswith("lactating"):
                try:
                    if (today - datetime.date.fromisoformat(cd[:10])).days <= 30:
                        fresh += 1
                except ValueError:
                    pass
        snap["fert"]["preg"], snap["fert"]["open"], snap["fert"]["fresh"] = str(preg), str(opn), str(fresh)
    pairs = [
        (("herd", "milking"), r"lactation_status|group_type|animal_group|status", r"^(lactating|milking|in_milk|fresh|lact)"),
        (("herd", "dry"), r"lactation_status|group_type|animal_group|status", r"^dry"),
        (("herd", "heifer"), r"lactation_status|group_type|animal_group|status", r"heifer|young|calf|rearing"),
        (("fert", "preg"), r"fertility|reproduct|pregnan|breeding", r"^pregnan|^preg$|confirmed"),
        (("fert", "open"), r"fertility|reproduct|pregnan|breeding", r"^open|not.?pregnant|empty|inseminated|^cycling"),
        (("fert", "no_breed"), r"fertility|reproduct|breeding", r"do.?not.?breed|no.?breed|culling"),
    ]
    for (g, k), fp, vp in pairs:
        v = count_where(rows, fp, vp)
        if v is not None:
            snap[g][k] = str(v)
    if rows:
        h = snap["herd"]
        parts = [h["milking"], h["dry"], h["heifer"]]
        if all(parts):
            h["total"] = str(sum(int(x) for x in parts))
        else:
            h["total"] = str(len(rows))


def from_herd_dev(j, snap):
    rows = as_list(j) if not isinstance(j, dict) or as_list(j) else [j]
    rows = [r for r in rows if isinstance(r, dict) and sum(v for v in r.values() if isinstance(v, (int, float)) and not isinstance(v, bool)) > 0]
    if not rows:  # 이번 달이 아직 0이면 쓰지 않고 동물 목록 숫자를 그대로 둡니다
        return None
    last = rows[-1]
    # 현황판의 우군 숫자(착유/건유/육성)는 herd_development 마지막 달과 같은 기준이라 이 값을 우선합니다
    nums = {k: v for k, v in last.items() if isinstance(v, (int, float))}
    h = snap["herd"]
    for k, v in nums.items():
        lk = k.lower()
        if re.search(r"lact|milk", lk):
            h["milking"] = str(int(v))
        elif re.search(r"dry", lk):
            h["dry"] = str(int(v))
        elif re.search(r"heifer|young|rear|calf", lk):
            h["heifer"] = str(int(v))
    if all(h[x] != "" for x in ("milking", "dry", "heifer")):
        h["total"] = str(sum(int(h[x]) for x in ("milking", "dry", "heifer")))
    return sorted(nums.keys())


# ---------------------------------------------------------------- 개체 목록 (건강 플러스·수정)
# smaXtec 이벤트 종류 번호 → 이름. 실제 값은 진단(events_types)으로 확인해 채웁니다.
EVENT_LABELS = {
    # 2026-11-28 smaXtec 현황판 '건강 플러스'와 같은 소를 맞춰 보며 확인한 번호
    101: "water intake low",       # 음수 섭취 부족 (2026-11-29 신샘목장 현황판으로 확인)
    104: "temperature increase",   # 체온 상승
    106: "temperature decrease",   # 체온 저하
    305: "rumination decrease",    # 반추 감소
    317: "rumination decrease",    # 반추 감소 (현황판 표기)
}
HEALTH_RULES = [  # 이벤트 이름/분류 글자 → 건강 알림 칸
    ("temp_hi", r"temp.*(inc|rise|high|up)|fever"),
    ("temp_lo", r"temp.*(dec|drop|low|down)"),
    ("rum_floor", r"rumin.*(limit|thresh|floor|min|lower)"),
    ("rum_lo", r"rumin.*(dec|drop|low|down)"),
    ("act_lo", r"activ.*(dec|drop|low|down)"),
    ("drink", r"drink|water"),
]
COND_KO = {"temp_hi": "체온 상승", "temp_lo": "체온 저하", "rum_lo": "반추 감소",
           "rum_floor": "반추 하한선", "act_lo": "활동량 감소", "drink": "음수 섭취 부족"}


def animal_info(a):
    """번호·산차·착유일·우군 (현황판 표와 같은 칸)"""
    lc = a.get("lifecycle") if isinstance(a.get("lifecycle"), dict) else {}
    no = a.get("display_name") or a.get("name") or a.get("mark") or a.get("official_id") or ""
    lacts = a.get("lactations") if isinstance(a.get("lactations"), list) else []
    lact = lc.get("lactation_number")
    if not isinstance(lact, int):
        lact = len(lacts)
    dim = ""
    cd = lc.get("last_calving_detection") or lc.get("last_calving_date")
    if isinstance(cd, str) and str(a.get("lactation_status", "")).lower().startswith("lactating"):
        try:
            dim = str((datetime.datetime.now(KST).date() - datetime.date.fromisoformat(cd[:10])).days)
        except ValueError:
            pass
    return {"no": str(no)[:20], "lact": str(lact), "dim": dim, "group": str(a.get("location") or "")[:20]}


def event_label(ev):
    """이벤트 하나 → (건강 칸 이름 또는 None, 표시 글자)"""
    if not isinstance(ev, dict):
        return None, ""
    texts = []
    et = ev.get("event_type")
    if et in EVENT_LABELS:
        texts.append(EVENT_LABELS[et])
    for k in ("categories",):
        v = ev.get(k)
        if isinstance(v, list):
            texts += [str(x) for x in v]
    md = ev.get("metadata") if isinstance(ev.get("metadata"), dict) else {}
    for k in ("event_type", "type", "name", "alarm_type", "category", "event_name"):
        if isinstance(md.get(k), str):
            texts.append(md[k])
    low = " ".join(texts).lower()
    for key, pat in HEALTH_RULES:
        if re.search(pat, low):
            return key, COND_KO[key]
    return None, "건강 알림"


def ts_text(ts):
    if isinstance(ts, (int, float)) and ts > 0:
        if ts > 1e12:
            ts /= 1000
        # smaXtec 이벤트 시각은 현지 시각을 그대로 숫자로 담고 있어 UTC로 읽어야 현황판과 같습니다
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%m/%d %H:%M")
    return ""


def iso_text(v):
    """'2026-11-27T14:20:00' → '11/27 14:20'. 시간대 표시가 없으면 이미 목장 현지(한국) 시각입니다
    (2026-11-28 현황판 LH 시각과 비교해 확인)."""
    if not isinstance(v, str) or len(v) < 16:
        return ""
    try:
        d = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
        if not d.tzinfo:
            d = d.replace(tzinfo=KST)
        return d.astimezone(KST).strftime("%m/%d %H:%M")
    except ValueError:
        return ""


def load_event_names(sx, status):
    """smaXtec 이벤트 번호 → 이름 (알림 설정용 목록에서)"""
    try:
        j = sx.get("/alarms/notifications-event-types")
    except Exception as e:  # noqa: BLE001
        status["diag"]["event_names_error"] = str(e)
        return
    rows = as_list(j) if not isinstance(j, dict) else (as_list(j) or [{"id": k, "name": v} for k, v in j.items()])
    names = {}
    groups = {}
    for r in rows:
        # 실제 모양: {"id": "temperature", "name": [104, 106, ...]} — 분류 이름과 그 안의 이벤트 번호들
        if isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("name"), list):
            groups[r["id"]] = [x for x in r["name"] if isinstance(x, int)]
            if r["id"] not in ("event_types", "all", "types"):  # 전체 목록은 이름이 아님
                for x in groups[r["id"]]:
                    names.setdefault(x, r["id"])
            continue
        if isinstance(r, dict):
            i = r.get("event_type", r.get("id", r.get("type")))
            n = r.get("name") or r.get("event_name") or r.get("key") or r.get("label")
            if isinstance(i, int) and isinstance(n, str):
                names[i] = n
    status["diag"]["event_names"] = {str(k): v for k, v in sorted(names.items())[:200]}
    if groups:
        status["diag"]["event_groups"] = groups
    if not names and rows:
        status["diag"]["event_names_shape"] = shape(rows[0])
    for k, v in names.items():
        EVENT_LABELS.setdefault(k, v)


SERIES_METRICS = ["temp", "act", "rumination"]  # 체온·활동·반추 (반추 이름은 응답 보고 보정)


def _epoch_ms(t):
    """smaXtec 타임스탬프를 ms로. 초(10자리)·ms(13자리)·ISO 문자열 모두 수용."""
    if isinstance(t, (int, float)):
        return int(t * 1000) if t < 1e11 else int(t)
    if isinstance(t, str):
        s = t.strip()
        if s.replace(".", "", 1).isdigit():
            v = float(s)
            return int(v * 1000) if v < 1e11 else int(v)
        try:
            d = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            return int(d.timestamp() * 1000)
        except ValueError:
            return None
    return None


def _series_points(resp):
    """응답에서 metric별 [(ms, 값)] 뽑기 — 응답 모양이 여러 가지라 유연하게."""
    out = {}
    body = resp
    if isinstance(resp, dict) and isinstance(resp.get("data"), (list, dict)):
        body = resp["data"]
    items = []
    if isinstance(body, list):
        items = body
    elif isinstance(body, dict):
        if (body.get("metric") or body.get("name")) and (body.get("values") or body.get("data")):
            items = [body]
        else:
            items = [{"metric": k, "values": v} for k, v in body.items()]
    for it in items:
        if not isinstance(it, dict):
            continue
        m = it.get("metric") or it.get("name") or it.get("type")
        vals = it.get("values") or it.get("data") or it.get("points") or it.get("series")
        if not m or not isinstance(vals, list):
            continue
        pts = []
        for p in vals:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                ms, y = _epoch_ms(p[0]), p[1]
            elif isinstance(p, dict):
                ms = _epoch_ms(p.get("ts") or p.get("time") or p.get("date") or p.get("x") or p.get("timestamp"))
                y = p.get("value", p.get("val", p.get("y")))
            else:
                continue
            if ms is not None and isinstance(y, (int, float)):
                pts.append((ms, round(float(y), 2)))
        if pts:
            out[str(m)] = pts
    return out


def _pick(points, *keys):
    """metric 키를 느슨하게 매칭 (temp / activity(act) / rumination(rum))."""
    for want in keys:
        for k, v in points.items():
            if want in k.lower():
                return v
    return []


def _bucket(points, hours=2):
    """시간 버킷(기본 2시간)으로 다운샘플 — 버킷별 마지막 값. {버킷ms: 값}."""
    step = hours * 3600_000
    b = {}
    for ms, y in sorted(points):
        b[(ms // step) * step] = y
    return b


def fetch_series(sx, aid, days=3):
    """개체 센서 시계열 수집 → [{t:'MM/DD HH:MM', temp, act, rum}] (2시간 간격, 최대 48포인트). 실패 시 ([], shape)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    frm = now - datetime.timedelta(days=days)
    body = {"metrics": SERIES_METRICS, "from_date": frm.isoformat(), "to_date": now.isoformat()}
    resp = sx.get_json(f"/data/animals/{aid}.json", body)
    pts = _series_points(resp)
    temp = _bucket(_pick(pts, "temp"))
    act = _bucket(_pick(pts, "activ", "act"))
    rum = _bucket(_pick(pts, "rumin", "rum"))
    keys = sorted(set(temp) | set(act) | set(rum))[-48:]
    out = []
    for k in keys:
        t = datetime.datetime.fromtimestamp(k / 1000, KST).strftime("%m/%d %H:%M")
        out.append({"t": t, "temp": temp.get(k), "act": act.get(k), "rum": rum.get(k)})
    return out, shape(resp)


def _attach_series(sx, by_id, rows):
    """hp/ins 행(알람 개체)에 센서 그래프용 series 붙이기 — 디바이스 있는 개체만, 실행당 예산 내."""
    sp = None
    for r in rows:
        if getattr(sx, "_series_left", 0) <= 0:
            break
        a = by_id.get(r.get("_aid"))
        if not isinstance(a, dict) or not a.get("current_device_id"):
            continue
        try:
            series, shp = fetch_series(sx, a["_id"])
            sx._series_left -= 1
            if sp is None:
                sp = shp  # 첫 개체 응답 모양만(진단)
            if len(series) >= 3:
                r["series"] = series
        except Exception:  # noqa: BLE001
            sx._series_left -= 1
    return sp


def cow_lists(sx, animals, todos, want_diag):
    by_id = {a.get("_id"): a for a in animals if isinstance(a, dict)}
    hp, ins, diag = [], [], {}
    ev_samples = []
    for t in todos:
        d = t.get("data") if isinstance(t.get("data"), dict) else {}
        kind = d.get("data_type")
        if kind not in ("health", "insemination"):
            continue
        a = by_id.get(d.get("animal_id"), {})
        row = animal_info(a) if a else {"no": "", "lact": "", "dim": "", "group": ""}
        ev = None
        if d.get("event_id"):
            try:
                ev = sx.get("/events/by_id", event_id=d["event_id"])
                if isinstance(ev, dict) and isinstance(ev.get("data"), dict):
                    ev = ev["data"]
            except Exception:  # noqa: BLE001
                ev = None
        if ev and want_diag and len(ev_samples) < 3:
            ev_samples.append({"kind": kind, "shape": shape(ev), "event_type": ev.get("event_type"),
                               "categories": ev.get("categories"),
                               "metadata": {k: v for k, v in (ev.get("metadata") or {}).items()
                                            if isinstance(v, (str, int, float, bool)) and not re.fullmatch(r"[0-9a-f]{24}", str(v))}})
        at = ts_text(ev.get("timestamp")) if isinstance(ev, dict) else ""
        if kind == "health":
            _, label = event_label(ev)
            et = ev.get("event_type") if isinstance(ev, dict) else None
            hp.append({**row, "_aid": d.get("animal_id"), "cond": label, "at": at, "et": str(et if et is not None else "")})
        else:
            lc = a.get("lifecycle") if isinstance(a.get("lifecycle"), dict) else {}
            # 수정 적기 = 수정 가능 시작 시각, 수정 후 일수 = 마지막 수정일부터
            win = lc.get("insemination_window_start") or ""
            dsi = ""
            if isinstance(lc.get("last_insemination_date"), str):
                try:
                    dsi = str((datetime.datetime.now(KST).date() - datetime.date.fromisoformat(lc["last_insemination_date"][:10])).days)
                except ValueError:
                    pass
            # at = 발정 감지 시각(현황판 'LH'), cond = 수정 적기 시작
            ins.append({**row, "_aid": d.get("animal_id"), "at": iso_text(lc.get("last_heat_date")) or at, "n": dsi,
                        "cond": f"수정 적기 {iso_text(win)}~" if iso_text(win) else ""})
    hp.sort(key=lambda r: r["no"])
    ins.sort(key=lambda r: r["no"])
    hp, ins = hp[:60], ins[:60]
    # 알람 개체 센서 시계열(체온·활동·반추) 붙이기 — 디바이스 있는 개체만, 실행당 예산 내
    sp_hp = _attach_series(sx, by_id, hp)
    sp_ins = _attach_series(sx, by_id, ins)
    sp = sp_hp or sp_ins
    for r in hp + ins:
        r.pop("_aid", None)
    if want_diag and sp:
        diag["series_probe"] = {"endpoint": "/data/animals/:id.json", "shape": sp}
    if ev_samples:
        diag["event_samples"] = ev_samples
    return {"hp": hp, "ins": ins}, diag


def _bdate(v):
    """번식기록 날짜 표기: 일시면 'MM/DD HH:MM', 날짜만이면 'YYYY-MM-DD'."""
    if not isinstance(v, str) or len(v) < 10:
        return ""
    return iso_text(v) or v[:10]


def breed_rows(animals, todos):
    """개체별 번식기록(수정일·수정후일수·임신상태·최근발정·임신감정). lifecycle+todos만 사용(추가 API 없음).
    번식정보 있는 개체만 넣음(건유·육성 전체는 제외)."""
    pc = {}  # 임신감정 예정/결과: todos의 pregnancy_check
    for t in todos:
        d = t.get("data") if isinstance(t.get("data"), dict) else {}
        if d.get("data_type") == "pregnancy_check":
            aid = d.get("animal_id")
            if aid:
                pc[aid] = _bdate(t.get("valid_from")) or "예정"
    today = datetime.datetime.now(KST).date()
    rows = []
    for a in animals:
        if not isinstance(a, dict):
            continue
        lc = a.get("lifecycle") if isinstance(a.get("lifecycle"), dict) else {}
        ai = lc.get("last_insemination_date")
        heat = lc.get("last_heat_date")
        st = str(lc.get("state") or "").lower()
        aid = a.get("_id")
        if not (ai or heat or st in ("pregnant", "open", "inseminated", "cycling") or aid in pc):
            continue
        days = ""
        if isinstance(ai, str):
            try:
                days = str((today - datetime.date.fromisoformat(ai[:10])).days)
            except ValueError:
                pass
        info = animal_info(a)
        rows.append({"no": info["no"], "lact": info["lact"], "dim": info["dim"],
                     "ai_date": _bdate(ai) if isinstance(ai, str) else "",
                     "ai_days": days,
                     "state": "임신" if st == "pregnant" else ("공태" if st in ("open", "inseminated", "cycling") else ""),
                     "heat": _bdate(heat) if isinstance(heat, str) else "",
                     "preg_check": pc.get(aid, "")})
    rows.sort(key=lambda r: r["no"])
    return rows[:200]


def notes_probe(sx, oid):
    """smaXtec 노트 API 모양만 확인(번식 메모 연동 가능여부). 값은 안 남기고 shape만."""
    out = {}
    for path in (f"/organisations/{oid}/notes", f"/organisations/{oid}/animal_notes"):
        try:
            out[path_shape(path)] = shape(sx.get(path))
            break
        except Exception as e:  # noqa: BLE001
            out[path_shape(path)] = str(e)[:80]
    return out


def health_events(sx, oid, snap, want_diag):
    """최근 24시간 건강 알림 수 (2026-11-29 신샘목장 현황판 음수 3·반추 1과 맞춰 확인) (현황판 '건강 알림' 칸)"""
    now = int(time.time()) + 9 * 3600  # 이벤트 시각은 현지 시각을 UTC처럼 담고 있어 9시간 당겨 맞춥니다
    j, last_err = None, None
    for params in ({"from_date": now - 24 * 3600, "to_date": now, "limit": 100, "categories": "health"},
                   {"from_date": now - 24 * 3600, "to_date": now, "limit": 100},
                   {"from_date": (now - 24 * 3600) * 1000, "to_date": now * 1000, "limit": 100},
                   {"limit": 100}):
        try:
            j = sx.get("/events", organisation_id=oid, **params)
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
    if j is None:
        raise last_err
    evs = [e for e in as_list(j) if isinstance(e, dict)]
    evs = [e for e in evs if not isinstance(e.get("timestamp"), (int, float)) or
           (e["timestamp"] / (1000 if e["timestamp"] > 1e12 else 1)) >= now - 24 * 3600]
    evs = [e for e in evs if not e.get("categories") or "health" in e.get("categories")]
    counts = collections.Counter()
    types = collections.Counter()
    for ev in evs:
        key, label = event_label(ev)
        types[f"{ev.get('event_type')}|{','.join(map(str, ev.get('categories') or []))}|{label}"] += 1
        if key:
            counts[key] += 1
    if counts:  # 건강 알림 종류를 하나라도 알아봤을 때만 칸을 채웁니다 (못 알아본 걸 0으로 적지 않게)
        for k in snap["health"]:
            snap["health"][k] = str(counts.get(k, 0))
    return {"events_48h": len(evs), "events_types": dict(types.most_common(25))} if want_diag or evs else {}


HEX24 = re.compile(r"^[0-9a-f]{24}$")
BEH_METRICS = ["lying_mean", "standing_mean", "moving_mean", "rum_while_lying_mean", "rum_while_standing_mean", "peak_lying_sync_mean"]


def animal_groups(animals):
    """개체 목록에서 우군(그룹) id별 두수와 이름 후보(location)"""
    cnt, names = collections.Counter(), collections.defaultdict(collections.Counter)
    for a in animals:
        if not isinstance(a, dict):
            continue
        for k, v in a.items():
            if "group" not in k.lower():
                continue
            gid = v.get("_id") or v.get("id") if isinstance(v, dict) else v
            if isinstance(gid, str) and HEX24.match(gid):
                cnt[gid] += 1
                nm = (v.get("name") if isinstance(v, dict) else None) or a.get("location")
                if isinstance(nm, str) and nm:
                    names[gid][nm] += 1
    return cnt, {g: n.most_common(1)[0][0] for g, n in names.items()}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def beh_from_row(row, units):
    """웹 Behaviour 화면과 같은 값: {metric: {current, prev_day, last_7_days}}"""
    def part(m):
        r = row.get(m)
        if not isinstance(r, dict):
            return None, None, None
        return _num(r.get("current")), _num(r.get("prev_day")), _num(r.get("last_7_days"))

    def as_delta(cur, other):  # 변화값으로 오면 그대로, 지난 값으로 오면 차이로
        if cur is None or other is None:
            return None
        return cur - other if abs(other) > 0.3 * abs(cur) and abs(cur) > 2 else other

    def unit(m):
        return str((units or {}).get(m, "")).lower()

    out, raw = {}, {}
    for key, m in (("lie", "lying_mean"), ("stand", "standing_mean"), ("move", "moving_mean")):
        c, p, w = part(m)
        if c is None:
            continue
        f = 1 / 60 if ("min" in unit(m) or c > 24) else 1  # 분으로 오면 시간으로
        raw[key] = (c * f, None if p is None else p * f, None if w is None else w * f)
        out[key] = f"{c * f:.1f}"
        d = as_delta(c * f, None if w is None else w * f)
        if d is not None:
            out[key + "_d"] = f"{d:+.1f}".replace("+", "")
    rum = {}
    for key, m in (("rl_min", "rum_while_lying_mean"), ("rs_min", "rum_while_standing_mean")):
        c, p, w = part(m)
        if c is None:
            continue
        f = 60 if ("hour" in unit(m) or unit(m) == "h" or c < 24) else 1  # 시간으로 오면 분으로
        rum[key] = (c * f, None if w is None else w * f)
        out[key] = str(round(c * f))
    if "rl_min" in rum and "rs_min" in rum:
        (lc, lw), (sc, sw) = rum["rl_min"], rum["rs_min"]
        if lw is not None and sw is not None and abs(lw) > 0.3 * lc and lw + sw > 0:  # 지난 7일 값이 분으로 오면 비율 변화 계산
            out["rl_d"] = str(round(lc / (lc + sc) * 100 - lw / (lw + sw) * 100))
    c, p, w = part("peak_lying_sync_mean")
    if c is not None:
        f = 100 if c <= 1 else 1
        out["sync"] = str(round(c * f))
        for k2, o in (("sync_d", p), ("sync_d7", w)):
            d = as_delta(c * f, None if o is None else o * f)
            if d is not None:
                out[k2] = str(round(d))
    return out


def behaviour(sx, oid, animals, want_diag):
    """smaXtec Behaviour(체험 기능) — 착유우 무리의 누움·서기·이동·반추 자세·동시 누움.
    웹 화면이 쓰는 kpis/organisations/{id}/behaviour (2026-11-30 확인)."""
    cnt, names = animal_groups(animals)
    diag = {"beh_groups": len(cnt)}
    if not cnt:
        return {}, diag
    for gid in list(cnt)[:12]:  # 이름을 모르는 우군은 그룹 정보에서
        if gid not in names:
            try:
                g = sx.get(f"/groups/{gid}")
                if isinstance(g, dict) and isinstance(g.get("name"), str):
                    names[gid] = g["name"]
            except Exception:  # noqa: BLE001
                pass
    milk = [g for g in cnt if re.search(r"착유|milk|lactat", names.get(g, ""), re.I) and not re.search(r"건유|dry", names.get(g, ""), re.I)]
    gid = max(milk or list(cnt), key=lambda g: cnt[g])
    j, err = None, None
    for params in ({"organisation_id": oid, "group_id": [gid], "metrics": BEH_METRICS},
                   {"organisation_id": oid, "group_id": gid},
                   {"organisation_id": oid, "group_id[]": [gid], "metrics[]": BEH_METRICS}):
        try:
            j = sx.get(f"/kpis/organisations/{oid}/behaviour", **params)
            break
        except Exception as e:  # noqa: BLE001
            err = str(e)[:80]
    if not isinstance(j, dict):
        diag["beh_error"] = err or "빈 응답"
        return {}, diag
    if want_diag:
        diag["beh_shape"] = shape(j)
    series = j.get("series") if isinstance(j.get("series"), dict) else {}
    s = series.get(gid) or (next(iter(series.values())) if series else None)
    vals = s.get("values") if isinstance(s, dict) else None
    rows = [r for r in (vals or []) if isinstance(r, dict) and isinstance(r.get("date"), str)]
    if not rows:
        diag["beh_error"] = "값 없음"
        return {}, diag
    row = sorted(rows, key=lambda r: r["date"])[-1]
    if want_diag:
        diag["beh_units"] = j.get("units")
        diag["beh_row"] = {k: v for k, v in row.items() if k in BEH_METRICS or k == "date"}
    beh = beh_from_row(row, j.get("units"))
    if not beh:
        diag["beh_error"] = "지표 없음"
        return {}, diag
    beh["group"] = names.get(gid, "")[:20]
    beh["date"] = row["date"][:10]
    beh["src"] = "api"
    return beh, diag


def metric_probe(sx, animals):
    """개체별 센서 시계열(체온·활동·반추)을 받을 수 있는 API 엔드포인트 탐침 — 값은 안 남기고 모양만."""
    out = {}
    # 센서 달린 개체 우선 (없으면 아무 개체)
    a = next((x for x in animals if isinstance(x, dict) and x.get("_id") and x.get("current_device_id")), None) \
        or next((x for x in animals if isinstance(x, dict) and x.get("_id")), None)
    if not a:
        return {"_": "no animal"}
    aid = a.get("_id")
    out["animal_keys"] = sorted(a.keys())[:30]
    out["has_device"] = bool(a.get("current_device_id"))
    now = datetime.datetime.now(datetime.timezone.utc)
    frm = now - datetime.timedelta(days=3)
    iso_f, iso_t = frm.isoformat(), now.isoformat()
    ep_f, ep_t = int(frm.timestamp()), int(now.timestamp())
    d_f, d_t = frm.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")
    hdr = {"Authorization": (sx.auth_style or "Bearer ") + sx.token}
    p = API + f"/data/animals/{aid}.json"

    def raw(method, **kw):
        try:
            r = getattr(sx.s, method)(p, timeout=60, headers=hdr, **kw)
        except Exception as e:  # noqa: BLE001
            return "EXC " + str(e)[:100]
        if r.status_code >= 400:
            return f"{r.status_code} {r.text[:150]}"
        try:
            return f"200 {json.dumps(shape(r.json()), ensure_ascii=False)[:200]}"
        except Exception:  # noqa: BLE001
            return f"200 {r.text[:120]}"

    # 어떤 요청 형식이 통하는지 매트릭스로 1회 확인
    out["V1 json metrics=[temp] iso"] = raw("get", json={"metrics": ["temp"], "from_date": iso_f, "to_date": iso_t})
    out["V2 query metrics=temp iso"] = raw("get", params={"metrics": "temp", "from_date": iso_f, "to_date": iso_t})
    out["V3 query metrics=temp epoch"] = raw("get", params={"metrics": "temp", "from_date": ep_f, "to_date": ep_t})
    out["V4 json metrics=[temp] epochms"] = raw("get", json={"metrics": ["temp"], "from_date": ep_f * 1000, "to_date": ep_t * 1000})
    out["V5 json metrics=[temp] dateonly"] = raw("get", json={"metrics": ["temp"], "from_date": d_f, "to_date": d_t})
    # 사용 가능한 지표 이름들(식별자, 값 아님)
    try:
        ms = sx.get(f"/data/animals/{aid}/metrics")
        names = [it.get("metric") for it in ms[:20] if isinstance(it, dict) and it.get("metric")] if isinstance(ms, list) else str(type(ms))
        out["metric_names"] = names
    except Exception as e:  # noqa: BLE001
        out["metric_names"] = str(e)[:80]
    return out


# ---------------------------------------------------------------- main
def main():
    import requests
    import firebase_admin
    from firebase_admin import credentials, firestore

    sa = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not sa:
        log("FIREBASE_SERVICE_ACCOUNT 비밀값이 없습니다")
        return 2
    firebase_admin.initialize_app(credentials.Certificate(json.loads(sa)))
    db = firestore.client()
    status_ref = db.collection("sxmeta").document("status")

    # 언제 실제로 돌릴지: 직접 실행, 하루 3번(6·12·18시대) 정기, 앱의 '지금 업데이트' 요청
    # (smaXtec은 밤사이 음수 알림 등을 아침 늦게 올리기도 해서 하루 한 번으론 현황판과 어긋납니다)
    now_k = datetime.datetime.now(KST)
    force = os.environ.get("GITHUB_EVENT_NAME") in ("workflow_dispatch", "push")
    try:
        rq = db.collection("updreq").document("smaxtec").get()
        req_at = (rq.to_dict() or {}).get("at", 0) if rq.exists else 0
        prev = status_ref.get()
        last_at = (prev.to_dict() or {}).get("at", 0) if prev.exists else 0
    except Exception:  # noqa: BLE001
        req_at, last_at = 0, 0
    slots = [h for h in (6, 12, 18) if now_k.hour >= h]
    slot_ms = int(now_k.replace(hour=slots[-1], minute=0, second=0, microsecond=0).timestamp() * 1000) if slots else None
    sched = slot_ms is not None and last_at < slot_ms  # 이번 시간대(6·12·18시)에 아직 안 돌았으면
    if not (force or sched or req_at > last_at):
        log("할 일 없음")
        return 0

    status = {"at": now_ms(), "ok": False, "farms": 0, "skipped": [], "errors": [], "diag": {}}
    try:
        user = os.environ.get("SMAXTEC_USER", "").strip()
        pw = os.environ.get("SMAXTEC_PASSWORD", "")
        # 비밀번호가 바뀌면 관리자가 앱에서 새로 넣습니다 (sxcred/smaxtec). 있으면 그것을 우선 씁니다.
        try:
            cred = db.collection("sxcred").document("smaxtec").get()
            if cred.exists:
                c = cred.to_dict() or {}
                if isinstance(c.get("password"), str) and c["password"]:
                    pw = c["password"]
                if isinstance(c.get("user"), str) and c["user"].strip():
                    user = c["user"].strip()
        except Exception as e:  # noqa: BLE001
            status["diag"]["cred_error"] = str(e)
        if not user or not pw:
            raise RuntimeError("SMAXTEC_USER / SMAXTEC_PASSWORD 비밀값이 없습니다")
        sx = Smaxtec(requests)
        try:
            sx.login(user, pw)
        finally:
            status["diag"]["login_shape"] = getattr(sx, "login_shape", None)
            status["need_password"] = bool(getattr(sx, "login_failed", False))
        log("smaXtec 로그인 성공")
        sx._series_left = 80  # 실행당 개체 시계열 수집 상한(API 보호)
        load_event_names(sx, status)
        status["diag"]["login_keys"] = sorted(sx.login_json.keys()) if isinstance(sx.login_json, dict) else str(type(sx.login_json))

        orgs = find_orgs(sx.login_json)
        uid = sx.login_json.get("user_id") if isinstance(sx.login_json, dict) else None
        if not orgs and uid:
            # 로그인 응답에 목장 목록이 없으면 사용자 정보·계정·공유 목록에서 찾습니다
            cand_ids = set()
            for path in (f"/users/{uid}", f"/users/{uid}/account", f"/users/{uid}/shares"):
                key = path_shape(path).replace(":id", "u")
                try:
                    j = sx.get(path)
                except Exception as e:  # noqa: BLE001
                    status["diag"][key] = str(e)
                    continue
                status["diag"][key] = shape(j)
                orgs.update(find_orgs(j))
                cand_ids |= find_org_ids(j)
            orgs.pop(uid, None)  # 사용자 자신의 정보는 목장이 아님
            cand_ids.discard(uid)
            for oid in sorted(cand_ids - set(orgs))[:60]:
                try:
                    o = sx.get(f"/organisations/{oid}")
                    if isinstance(o, dict) and isinstance(o.get("name"), str):
                        orgs[oid] = o["name"]
                except Exception:  # noqa: BLE001
                    pass
        ids = [x.strip() for x in os.environ.get("SMAXTEC_ORG_IDS", "").split(",") if x.strip()]
        for oid in ids:
            if oid not in orgs:
                try:
                    o = sx.get(f"/organisations/{oid}")
                    orgs[oid] = (o or {}).get("name", oid)
                except Exception as e:  # noqa: BLE001
                    status["errors"].append(f"목장 ID 하나를 읽지 못함: {e}")
        if ids:
            orgs = {k: v for k, v in orgs.items() if k in ids}
        if not orgs:
            raise RuntimeError("계정에 연결된 목장을 찾지 못했습니다. SMAXTEC_ORG_IDS 비밀값에 목장 ID를 넣어 보세요")
        log(f"목장 {len(orgs)}곳 확인")

        today = datetime.datetime.now(KST).date().isoformat()
        first_diag = True
        for oid, name in orgs.items():
            parsed = parse_org_name(name)
            if not parsed:
                status["skipped"].append(name)
                continue
            code, farm, region = parsed
            snap = json.loads(json.dumps(EMPTY))
            diag = {}
            animals, todos = [], []
            try:
                try:
                    animals = as_list(sx.get(f"/organisations/{oid}/animals", archived="false"))
                    from_animals(animals, snap)
                    diag["animals"] = len(animals)
                    if first_diag:
                        diag["animal_fields"] = value_counts(animals)
                        try:
                            diag["metric_probe"] = metric_probe(sx, animals)
                        except Exception as e:  # noqa: BLE001
                            diag["metric_probe_error"] = str(e)[:80]
                except Exception as e:  # noqa: BLE001
                    diag["animals_error"] = str(e)
                try:
                    diag["herd_dev_keys"] = from_herd_dev(sx.get(f"/organisations/{oid}/herd_development"), snap)
                except Exception as e:  # noqa: BLE001
                    diag["herd_dev_error"] = str(e)
                try:
                    todos = [t for t in as_list(sx.get(f"/organisations/{oid}/todos", done="false")) if todo_active(t)]
                    tc = collections.Counter(todo_type(t) for t in todos)
                    diag["todo_types"] = dict(tc)
                    if first_diag and todos:
                        diag["todo_shape"] = shape(todos[0])
                        diag["todo_sub"] = todo_sub_counts(todos)
                    diag["todo_map"] = map_todos(tc, snap)
                    for k, v in snap["todo"].items():  # 할 일을 읽었으면 해당 없는 칸은 0
                        if v == "":
                            snap["todo"][k] = "0"
                except Exception as e:  # noqa: BLE001
                    diag["todos_error"] = str(e)

                # 건강 플러스·수정 대상 개체 목록과 최근 48시간 건강 알림
                lists = {}
                try:
                    lists, ldiag = cow_lists(sx, animals, todos, first_diag)
                    diag.update(ldiag)
                except Exception as e:  # noqa: BLE001
                    diag["lists_error"] = str(e)
                try:
                    ediag = health_events(sx, oid, snap, first_diag)
                    diag.update(ediag)
                except Exception as e:  # noqa: BLE001
                    diag["events_error"] = str(e)

                # 번식기록(개체별): 기존 필드 안 건드리고 breed 리스트만 append
                breed = []
                try:
                    breed = breed_rows(animals, todos)
                except Exception as e:  # noqa: BLE001
                    diag["breed_error"] = str(e)[:80]
                if first_diag:  # 노트 API 모양만 1회 확인(연동 가능여부)
                    try:
                        diag["notes_probe"] = notes_probe(sx, oid)
                    except Exception as e:  # noqa: BLE001
                        diag["notes_probe_error"] = str(e)[:80]

                doc = {"farm": farm, "date": today, "code": code, "region": region, "oid": str(oid),  # oid: 앱의 '원본 열기'가 그 목장 현황판으로 바로 가게
                       **snap, **lists, "breed": breed, "source": "api", "updatedAt": now_ms()}
                try:  # 행동(Behaviour, 체험 기능): 착유우 무리 기준
                    beh, bdiag = behaviour(sx, oid, animals, first_diag)
                    diag.update(bdiag)
                    if beh:
                        doc["beh"] = beh
                        status.setdefault("beh_farms", []).append(code)
                    elif bdiag.get("beh_error"):
                        status.setdefault("beh_errors", {})[code] = bdiag["beh_error"]
                except Exception as e:  # noqa: BLE001
                    diag["beh_error"] = str(e)[:80]
                # merge: 앱에서 직접 넣은 행동 메모(beh.note) 등은 지우지 않고 남깁니다
                db.collection("sx").document(f"sx{code}_{today.replace('-', '')}").set(doc, merge=True)
                status["farms"] += 1
            except Exception as e:  # noqa: BLE001
                status["errors"].append(f"{code}: {e}")
            if first_diag:
                status["diag"]["sample_farm"] = code
                status["diag"]["sample"] = diag
                first_diag = False
            else:
                status["diag"].setdefault("todo_types_all", {})
                for k, v in (diag.get("todo_types") or {}).items():
                    status["diag"]["todo_types_all"][k] = status["diag"]["todo_types_all"].get(k, 0) + v
        status["ok"] = status["farms"] > 0 and not status["errors"]
        log(f"완료: {status['farms']}곳 저장, 건너뜀 {len(status['skipped'])}, 오류 {len(status['errors'])}")
    except Exception as e:  # noqa: BLE001
        status["errors"].append(str(e))
        log("실패: " + str(e).split("\n")[0])
        traceback.print_exc(limit=0)
    status["at"] = now_ms()
    status_ref.set(status)
    return 0 if status["farms"] else 1


if __name__ == "__main__":
    sys.exit(main())
