/* 유대 조견표 (음용유용, 낙농진흥회, 2025-01-01 시행, 원/ℓ)
   단가 = 기준(체세포 1등급·세균 1A·유단백 3.2 이상·유지방 3.0 이하) + 항목별 가감. 조견표의 모든 칸과 같습니다.
   체세포 4·5등급이나 세균 4등급은 조견표에 금액이 없어(탈지분유 국제경쟁가격) 단가를 내지 않습니다.
   앱의 유량은 kg이라 우유 1ℓ = 1.03kg으로 바꿔 씁니다. 표가 바뀌면 여기 숫자와 FROM만 고치세요. */
(function (g) {
  const FROM = "2025-01-01", KG = 1.03, BASE = 1104;
  const FAT = [0, 62, 73, 83, 93, 129, 139, 149, 159];            // 3.0이하, 3.1 … 3.8이상
  const PROT = [-19, -15, -8, 0];                                   // 3.0미만, 3.0, 3.1, 3.2이상
  const BACT = [[30, 0, "1A"], [100, -16, "1B"], [250, -49, "2"], [500, -67, "3"]]; // 천/mL 미만
  const SCC = [[200, 0, "1"], [350, -13, "2"], [500, -52, "3"]];    // 천/mL 미만
  const n = v => { const x = parseFloat(String(v ?? "").replace(/,/g, "")); return isNaN(x) ? null : x; };
  const t10 = v => Math.floor(v * 10 + 1e-6), pick = (T, v) => T.find(r => v < r[0]);
  function price(q) {
    const f = n(q.fat), p = n(q.prot), s = n(q.scc), b = n(q.bact);
    if (f == null || p == null || s == null || b == null) return null;
    const S = pick(SCC, s), B = pick(BACT, b); if (!S || !B) return null;
    const P = t10(p), l = BASE + FAT[Math.min(8, Math.max(0, t10(f) - 30))] + PROT[P >= 32 ? 3 : P >= 31 ? 2 : P >= 30 ? 1 : 0] + S[1] + B[1];
    return { l, kg: Math.round(l / KG), scc: S[2], bact: B[2] };
  }
  /* 목장의 가장 최근 달 유성분 평균과 가장 최근 세균수로 단가를 냅니다 */
  function of(docs, farm) {
    const D = docs.filter(d => d && d.farm === farm && d.month).sort((a, b) => b.month.localeCompare(a.month));
    const avg = (d, k) => { const v = (d.weeks || []).map(w => n(w && w[k])).filter(x => x > 0); return v.length ? v.reduce((a, x) => a + x, 0) / v.length : null; };
    const m = D.find(d => ["fat", "prot", "scc"].every(k => avg(d, k) != null)); if (!m) return null;
    const c = D.find(d => d.month <= m.month && d.bact && (n(d.bact.h2) > 0 || n(d.bact.h1) > 0)); if (!c) return null;
    const q = { fat: avg(m, "fat"), prot: avg(m, "prot"), scc: avg(m, "scc"), bact: n(c.bact.h2) > 0 ? c.bact.h2 : c.bact.h1 }, r = price(q);
    return r && { ...r, month: m.month };
  }
  g.MilkPrice = { FROM, KG, price, of };
})(typeof window !== "undefined" ? window : globalThis);
