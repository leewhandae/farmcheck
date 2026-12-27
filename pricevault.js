/* 단가·사료비·유사비 칸막이
   배합(ration)과 원료 목록(feedlib)은 등록된 사람이 모두 읽습니다. 그래서 단가 값(price·cost·ratio)은 떼어 내
   관리자만 읽는 ownerprice에 원본째 두고, 관리자 화면에서만 다시 합쳐 보여 줍니다.
   직원이 배합을 고쳐 저장해도 ownerprice는 건드리지 않으므로 관리자 단가는 그대로 남습니다.
   직원에게 풀 때: OPEN을 true로 바꿔 올린 뒤 관리자 로그인에서 PriceVault.move(fs, true)를 한 번 실행합니다. */
(function (g) {
  const OPEN = false, KEYS = ["price", "cost", "ratio"], COLS = ["ration", "feedlib"], BOX = "ownerprice";
  /* 새 화면 표시: 저장할 때마다 pvAt에 서버 시각을 찍습니다. 보안 규칙이 "이번 저장의 서버 시각"이 없는 저장
     (단가를 그대로 쓰던 예전 화면)을 막습니다. merge 저장에서도 예전 값이 남아 통과하지 않도록 고정값 대신 시각을 씁니다 */
  const tag = v => plain(v) && g.firebase && g.firebase.firestore ? { ...v, pvAt: g.firebase.firestore.FieldValue.serverTimestamp() } : v;
  const plain = o => !!o && typeof o === "object" && Object.getPrototypeOf(o) === Object.prototype;
  const strip = v => Array.isArray(v) ? v.map(strip) : plain(v) ? Object.fromEntries(Object.entries(v).filter(([k]) => !KEYS.includes(k)).map(([k, x]) => [k, strip(x)])) : v;
  const has = v => Array.isArray(v) ? v.some(has) : plain(v) ? Object.entries(v).some(([k, x]) => KEYS.includes(k) || has(x)) : false;
  /* 이력은 저장 시각(또는 id·날짜), 원료는 이름으로 짝을 찾습니다 */
  const keyOf = x => { if (!plain(x)) return ""; if (Array.isArray(x.items) || Array.isArray(x.rows)) return "h|" + (x.id ?? x.date ?? x.at ?? ""); const n = x.name || x.code; return n ? "i|" + (x.s || "") + "|" + n : ""; };
  /* fill이 있으면 보관본에 짝이 없는 것(직원이 새로 저장한 날의 이력, 새로 넣은 원료)에 가까운 관리자 단가를 채웁니다 */
  function merge(d, v, fill) {
    if (Array.isArray(d) && Array.isArray(v)) {
      const idx = {}, seen = {}; v.forEach(x => { const k = keyOf(x); if (k) (idx[k] = idx[k] || []).push(x); });
      return d.map(x => {
        const k = keyOf(x); if (!k) return x;
        if (idx[k]) { const i = seen[k] = (seen[k] ?? -1) + 1; return merge(x, idx[k][Math.min(i, idx[k].length - 1)], fill); }
        if (!fill) return x;
        if (k[0] === "i") return +x.price > 0 ? x : fill(x);
        const near = v.find(y => keyOf(y)[0] === "h"); if (!near) return x;
        const { cost, ratio, ...rest } = near, o = merge(x, rest, fill), its = o.items;
        if (Array.isArray(its) && its.length && its.every(r => +r.price > 0 || !(+r.kg > 0))) {
          o.cost = its.reduce((a, r) => a + (+r.kg || 0) * (+r.price || 0), 0);
          const mp = near.cost > 0 && near.ratio > 0 && near.milk > 0 ? near.cost / near.ratio / near.milk : 0; if (mp && +o.milk > 0) o.ratio = o.cost / (o.milk * mp);
        }
        return o;
      });
    }
    if (plain(d) && plain(v)) { const o = { ...d }; for (const k in v) { if (KEYS.includes(k)) o[k] = v[k]; else if (k in d) o[k] = merge(d[k], v[k], fill); } return o; }
    return d;
  }
  const boxId = (c, id) => "v_" + c + "_" + id;
  let healing = false, again = false;
  /* 예전 화면을 켜 둔 기기가 단가를 다시 써 넣으면(대개 0원), 관리자 화면이 알아서 정리하고 보관해 둔 단가로 되살립니다 */
  const heal = fs => { if (healing) { again = true; return; } healing = true; setTimeout(() => move(fs, false).catch(() => {}).then(() => setTimeout(() => { healing = false; if (again) { again = false; heal(fs); } }, 20000)), 3000); };
  let map = null, waiters = [], started = false, subs = new Set();
  const feedPrice = r => { if (map) for (const k in map) { const f = k.startsWith("v_feedlib_") && map[k]; if (f && +f.price > 0 && ((r.code && f.code === r.code) || f.name === r.name)) return { ...r, price: f.price }; } return r; };
  const mem = n => { try { if (n == null) return localStorage.getItem("pv-count"); localStorage.setItem("pv-count", n); } catch (e) {} return 0; };
  /* 단가를 못 읽으면 조용히 비워 두지 않고 알립니다. 5초마다 다시 시도합니다 */
  const note = () => { if (typeof document === "undefined" || !document.body) return; let e = document.getElementById("pvNote"); if (!g.PriceVault.failed) { if (e) e.remove(); return; } if (e) return; e = document.createElement("div"); e.id = "pvNote"; e.setAttribute("role", "status"); e.style.cssText = "position:fixed;left:12px;right:12px;top:64px;z-index:9999;padding:12px 14px;border-radius:10px;background:#fff3d6;border:1px solid #d9a441;color:#5a3d00;font-weight:600"; e.textContent = "단가를 아직 불러오지 못했어요. 지워진 것이 아니니 잠시 기다려 주세요."; document.body.appendChild(e); };
  /* 관리자 칸을 서버에서 다 읽기 전에는 화면을 그리지 않습니다. 덜 읽은 채 저장하면 단가가 빠지기 때문입니다 */
  function start(fs) {
    if (started) return; started = true; let sig = "";
    const take = m => { const first = !map, n = JSON.stringify(m); map = m; if (first) { const w = waiters; waiters = []; w.forEach(f => f()); } else if (n !== sig) subs.forEach(f => f()); sig = n; };
    fs.collection(BOX).where("col", "in", COLS).onSnapshot({ includeMetadataChanges: true }, s => {
      const m = {}; s.docs.forEach(d => { m[d.id] = d.data().doc; });
      const all = +(mem() || 0);
      if (!s.metadata.fromCache) { mem(s.docs.length); g.PriceVault.failed = false; }
      /* 기기에 보관된 단가가 지난번에 다 받은 만큼 있으면 바로 보여 줍니다(약한 인터넷에서 단가가 비어 보이지 않게) */
      if (map || !s.metadata.fromCache || (all && s.docs.length >= all)) take(m); else if (s.docs.length) setTimeout(() => { if (!map) take(m); }, 4000);
      note();
    }, () => { g.PriceVault.failed = true; if (!map) take({}); note(); started = false; setTimeout(() => start(fs), 5000); });
  }
  const ready = fs => { start(fs); return map ? Promise.resolve() : new Promise(r => waiters.push(r)); };
  function col(fs, name, isOwner) {
    const c = fs.collection(name); if (OPEN || !COLS.includes(name)) return c;
    const full = (id, d) => isOwner() && map && map[boxId(name, id)] ? merge(d, map[boxId(name, id)], name === "ration" ? feedPrice : null) : d;
    const wrapDoc = r => ({
      id: r.id,
      async set(v, o) {
        if (!isOwner()) return o ? r.set(tag(strip(v)), o) : r.set(tag(strip(v)));
        if (!has(v)) return o ? r.set(tag(v), o) : r.set(tag(v));
        await ready(fs); if (g.PriceVault.failed) throw { code: "permission-denied" };
        const k = boxId(name, r.id), all = o && o.merge ? { ...(map[k] || {}), ...v } : v, b = fs.batch();
        o ? b.set(r, tag(strip(v)), o) : b.set(r, tag(strip(v))); b.set(fs.collection(BOX).doc(k), { col: name, id: r.id, doc: all, at: Date.now() });
        map[k] = all; return b.commit();
      },
      update: v => r.update(tag(strip(v))),
      delete() { if (!isOwner()) return r.delete(); const b = fs.batch(); b.delete(r); b.delete(fs.collection(BOX).doc(boxId(name, r.id))); return b.commit(); },
      async get(o) { const d = await r.get(o); if (isOwner()) await ready(fs); return { id: d.id, exists: d.exists, metadata: d.metadata, data: () => { const x = d.data(); return x && full(d.id, x); } }; }
    });
    return {
      doc: id => wrapDoc(id ? c.doc(id) : c.doc()),
      add(v) { return this.doc().set(v); },
      where: (...a) => c.where(...a),
      onSnapshot(...a) {
        const opt = typeof a[0] === "function" ? null : a.shift(), [fn, err] = a; let last = null;
        const emit = again => { if (last) fn({ docs: last.docs.map(d => ({ id: d.id, data: () => full(d.id, d.data()) })), size: last.size, metadata: last.metadata, docChanges: () => again ? last.docs : last.docChanges() }); };
        const on = s => { last = s; if (isOwner() && !(s.metadata && s.metadata.fromCache) && s.docs.some(d => has(d.data()))) heal(fs); if (isOwner() && !map) ready(fs).then(() => { if (last === s) emit(true); }); else emit(false); };
        const again = () => emit(true); if (isOwner()) subs.add(again);
        const off = opt ? c.onSnapshot(opt, on, err) : c.onSnapshot(on, err); return () => { subs.delete(again); off(); };
      }
    };
  }
  /* 관리자가 한 번 실행: open=false면 예전 단가를 관리자 칸으로 옮기고, true면 되돌려 놓습니다. 옮긴 뒤 다시 읽어 맞는지 봅니다 */
  async function move(fs, open) {
    const rep = { moved: 0, bad: [] };
    for (const name of COLS) {
      const s = await fs.collection(name).get({ source: "server" });
      for (const d of s.docs) {
        const ref = d.ref, box = fs.collection(BOX).doc(boxId(name, d.id));
        const r = await fs.runTransaction(async t => {
          const now = (await t.get(ref)).data(), b = await t.get(box), old = b.exists ? b.data().doc : null; if (!now) return null;
          if (open) { if (!old) return null; const all = merge(now, old); t.set(ref, all); return [all, all]; }
          if (!has(now)) return null; const all = old ? merge(now, old, feedPrice) : now;
          t.set(box, { col: name, id: d.id, doc: all, at: Date.now() }); t.set(ref, strip(now)); return [strip(now), all];
        });
        if (!r) continue; rep.moved++;
        const a = (await ref.get({ source: "server" })).data(), b = open ? null : (await box.get({ source: "server" })).data().doc;
        if (!same(a, r[0]) || (!open && (has(a) || !same(b, r[1]) || !same(merge(a, b), r[1])))) rep.bad.push(name + "/" + d.id);
      }
    }
    return rep;
  }
  const canon = v => Array.isArray(v) ? v.map(canon) : plain(v) ? Object.fromEntries(Object.keys(v).sort().map(k => [k, canon(v[k])])) : v;
  const same = (a, b) => JSON.stringify(canon(a)) === JSON.stringify(canon(b));
  /* 직원 기기에 남아 있는 예전 단가도 지웁니다 */
  function clean() { try { for (const k of Object.keys(localStorage)) { let v; try { v = JSON.parse(localStorage.getItem(k)); } catch (e) { continue; } if (has(v)) localStorage.setItem(k, JSON.stringify(strip(v))); } } catch (e) {} }
  /* 직원 화면: 표의 단가·사료비 칸과 줄, 요약 칸을 찾아 숨깁니다 */
  const MONEY = /단가|가격|사료비|유사비|비용|금액|수입|남는 돈|원\/kg/;
  function hide(root) {
    const no = e => { if (!e.classList.contains("pv-no")) e.classList.add("pv-no"); };
    root.querySelectorAll("table").forEach(t => {
      const h = t.tHead && t.tHead.rows[t.tHead.rows.length - 1], cols = new Set(); let n = 0;
      if (h) for (const c of h.cells) { if (MONEY.test(c.textContent)) for (let i = 0; i < c.colSpan; i++) cols.add(n + i); n += c.colSpan; }
      for (const r of t.rows) { const a = r.cells[0]; if (r !== h && a && a.tagName === "TH" | /^(1두 )?(사료비|유사비|비용)/.test(a ? a.textContent.trim() : "") && MONEY.test(a.textContent)) no(r); let p = 0; for (const c of r.cells) { if (cols.has(p) && c.colSpan === 1) no(c); p += c.colSpan; } }
    });
    root.querySelectorAll(".kpi>div,.pck>span,.fld,.fnote,.recs li,.notice").forEach(e => { const l = e.querySelector("label,span"); if (MONEY.test((e.matches(".fld,.kpi>div") && l ? l : e).textContent)) no(e); });
  }
  const guard = root => { let q = 0; hide(root); new MutationObserver(() => { if (!q) q = requestAnimationFrame(() => { q = 0; hide(root); }); }).observe(root, { childList: true, subtree: true }); };
  g.PriceVault = { OPEN, col, move, clean, guard, strip, merge, has, same, failed: false };
})(typeof window !== "undefined" ? window : globalThis);
