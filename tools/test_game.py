"""빌드된 index.html을 헤드리스 크롬으로 열어 확인한다.

필요: pip install playwright && python3 -m playwright install chromium
사용:
  python3 tools/test_game.py          # 화면 캡처(tools/out/) + 오류 확인 + 계정·레이드·클라우드 저장 점검
  python3 tools/test_game.py --sim    # + 직업별 30분 빠른 진행 시뮬레이션(밸런스 확인)
  python3 tools/test_game.py --long 100 [직업…] ['{"hp2":1.07}']   # 화면 점검 없이 100시간 진행 시뮬레이션만(이정표 표)

주소 끝에 ?simtest 를 붙이면 게임이 window.__game 테스트 훅을 연다.
"""
import asyncio
import base64
import functools
import json
import os
import re
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
URL = (ROOT / 'index.html').as_uri() + '?simtest'
OUT = ROOT / 'tools' / 'out'

# 사람처럼 굴리는 시뮬레이션: 퀘스트 보상 받기 → 재련(무기 먼저)·펫 강화(지갑의 일부만) → 능력치·기술 → 남은 보석으로 소환 → 레이드
# → 시련·환생(윤회 구슬은 무력부터). opts: {dt, marks:[분…], curve:{CURVE 덮어쓰기}}
SIM = r"""
(args) => {
  const [minutes, cls, opts = {}] = args;   // opts.nocraft: 조합 공방을 쓰지 않는 사람
  const G = window.__game;
  G.quiet = true;
  if (opts.tankoff) G.tankOff = true;   // 9-4: 버티는 힘 장치를 끈 예전 방식(같은 코드에서 견주는 기준, I-1은 늘 같음)
  G.setClass(cls);
  if (cls === 'gwon') G.S.gwonBr = opts.gbr === 2 ? 2 : 1;   // 권사: 1차 전직에서 고를 길(1 주먹 · 2 발)
  if (opts.curve) Object.assign(G.CURVE, opts.curve);
  if (opts.busang) Object.assign(G.BUSANG, opts.busang);
  if (opts.expk) G.EXP_K[3] = opts.expk;
  if (opts.kunlun) Object.assign(G.KUNLUN, opts.kunlun);
  if (opts.expk4) G.EXP_K[4] = opts.expk4;
  if (opts.sea1) Object.assign(G.SEA1, opts.sea1);   // 물의 신화 5단계: 동해 세기·경험치 덮어쓰기(tools/sim_sea4.py)
  if (opts.expk5) G.EXP_K[5] = opts.expk5;
  if (opts.over) for (const [k, v] of Object.entries(opts.over)) { const p = k.split('.'); let o = G; for (let z = 0; z < p.length - 1; z++) o = o[p[z]]; o[p[p.length - 1]] = v; }   // 아무 값이나 덮어쓰기(예: {'LATE_K.musaE': 0.5})
  if (opts.late) Object.assign(G.LATE_K, opts.late);
  if (opts.noapt) G.noApt = true;   // 물의 신화 9-5: 직업 적성을 끈다(그리고 아래 직업에 맞게 올리는 규칙도 예전대로)
  if (opts.sea) G.seaForce = true;   // 물의 신화 4단계: 4부의 새 성장(투구·어깨·신발·호박석)을 미리 열어 놓고 돌린다(tools/sim_sea.py)
  if (opts.load) { Object.assign(G.S, G.mergeState(JSON.parse(opts.load)));   // 예전 저장도 새 칸을 채워서
    G.S.cls = cls; if (G.S.lg) G.S.lg.st = {t:0, b:0, e:0, q:0, i:0}; if (G.S.world >= 3) G.refineInherit(); G.refreshStats(); G.setStage(G.S.stage); }   // 저장 시점부터 이어서
  if (opts.leanLoad && opts.lean) G.tkLean(opts.lean);   // 9-4: 불러온 저장을 「공격만 올린 쌍둥이」로
  G.S.buyMode = 1;
  const dt = opts.dt || 0.05, steps = Math.round(minutes * 60 / dt);
  const marks = new Set((opts.marks || [5, 10, 20, 30]).map(m => Math.round(m * 60 / dt)));
  const log = [], first = {}, snaps = {};
  let setNext = 0;
  const inc = {};   // 세계마다 들어온 원한 조각·고삐 조각(쓴 것과 상관없이 들어온 몫)과 머문 시간(초) — 2026-11-17 고삐 조각 공급 재기
  const incAdd = (gr, pc, sec) => { const o = inc[G.S.world] || (inc[G.S.world] = {gr:0, pc:0, t:0}); o.gr += Math.max(0, gr); o.pc += Math.max(0, pc); o.t += sec; };
  let jobPend = null, jobHold = 0, nextShop = 0, nextRetry = 60, raidPend = null, raidHold = [0, 0], entPend = null, entHold = 0, goldIn = 0, gemIn = 0, memPend = null, memHold = 0, aw2Hold = 0, aw2T0 = null; const memBank = {g:0, e:0}; const lgBank = {g:0, e:0}; let lgG0 = 0, lgE0 = 0;   // 물의 신화 9-3: 레벨 문 새 요소에 따로 모은 엽전·보석
  const Wt = {atk:1, hp:1.3 * Math.pow(1.09, opts.hpLag ?? ((G.TANK && G.TANK.hpLag) || 0)), crit:1.5, critDmg:1.8, aspd:1.5, regen:3};   // 체력은 공격력보다 TANK.hpLag(10)레벨 아래에 머물게(2026-11-14 엽전 경제)
  const LEAN = opts.lean === 'hard' ? {d:25, r:12} : opts.lean === 'mild' ? {d:10, r:5} : null;   // 9-4: 공격만 올리는 사람(Δ = 체력이 공격력보다 뒤에 머무는 레벨·재련 단계)
  if (LEAN) { Wt.hp *= Math.pow(1.09, LEAN.d); if (opts.lean === 'hard') Wt.regen *= 100; }
  // 재련 퀘스트(「무기를 +5까지 재련」 등)가 걸려 있으면 그 칸 이름 — 값을 먼저 모아 바로 재련한다(2026-11-14 밸런스 2차).
  // 예전엔 재련 값이 지갑의 25% 이하일 때만 재련했는데 같은 2초에 능력치가 엽전을 다 써서, 이승 41단계에서 40~80분을 서성이다 Lv51·1차 전직 몸으로 5지역에 들어가
  // 이승 기준표(TANK_REF[0] 42~78단계)가 6~8배 부풀었다. opts.refslow 면 예전 규칙(견주기용)
  const QR = () => { if (opts.refslow) return null; const q = G.MAIN_Q[G.S.quest.main]; if (!q || (q.k !== 'refineW' && q.k !== 'refineA')) return null; const sl = q.k === 'refineW' ? 'weapon' : 'armor'; return G.questCur(q) < q.n ? sl : null; };
  const tank = [], tseen = new Set(), wsnap = new Set();   // opts.tanklog: 세계·단계에 처음 닿을 때의 버티는 힘
  const mark = (k, t) => { if (!(k in first)) first[k] = Math.round(t / 60); };
  const raids = []; let rl = null;   // opts.raidlog: 레이드마다 걸린 시간·이김·초각성 한 방이 보스 체력의 몇 % (입문 레이드는 rec.raids에 안 세어져서 e0=입문 승수로도 이김을 봄 — 2026-11-30, 예전엔 늘 「패」로 찍혔음)
  for (let i = 1; i <= steps; i++) {
    const g0 = G.S.gold, e0 = G.S.gems, gr0 = G.S.grudge || 0, pc0 = G.S.mount.piece;
    G.update(dt); G.addTime(dt * 1000);
    incAdd((G.S.grudge || 0) - gr0, G.S.mount.piece - pc0, dt);
    goldIn += Math.max(0, G.S.gold - g0); gemIn += Math.max(0, G.S.gems - e0);
    const t = i * dt;
    if (opts.raidlog) {
      if (G.raid && !rl) { const I = G.raid.info, B = G.raid.boss, C = G.CLASSES[G.S.cls]; rl = {t0:t, k:I.key || (I.tb ? 'tb' : I.dboss ? 'db' : I.vault ? 'vault' : I.dummy ? 'dummy' : I.job ? 'job' : 'x'), ref:I.ref, w:G.S.world, lv:G.S.level, st:G.S.maxStage, n0:G.S.rec.raids, e0:(G.entrySt ? (G.entrySt().wins || 0) : 0), jt:I.job || 0,
        awk:G.S.awaken ? Math.round(G.realDps() * (G.S.job >= 4 ? G.AWAKEN_SEC4 : G.AWAKEN_SEC) / B.maxHp * 100) : 0}; }
      else if (!G.raid && rl) { raids.push(Object.assign(rl, {dur:Math.round(t - rl.t0), win:rl.jt ? G.S.job >= rl.jt || !!G.jobChain : (G.S.rec.raids > rl.n0 || (G.entrySt && (G.entrySt().wins || 0) > rl.e0))})); rl = null; }
    }
    if (t >= nextShop) {
      nextShop = t + 2;
      { const e1 = G.S.gems, gr1 = G.S.grudge || 0, pc1 = G.S.mount.piece; G.claimAll(); gemIn += Math.max(0, G.S.gems - e1); incAdd((G.S.grudge || 0) - gr1, G.S.mount.piece - pc1, 0); }
      // 고삐 조각(2026-11-17): 조각으로 사는 탈것이 갈 수 있는 부에 있으면 먼저 모아 사고, 없으면 별을 올린다(타는 것 먼저, 그다음 싼 것). opts.nomount 면 안 씀(예전 시뮬)
      if (!opts.nomount && G.S.world >= 3) {
        const want = G.MOUNTS.find(m => m.src === 'piece' && !G.S.mount.own[m.k] && G.mountPart(m) <= G.partOfW(G.S.world));
        if (want) G.buyMount(want.k);
        else for (let z = 0; z < 20; z++) { const own = G.MOUNTS.filter(m => G.S.mount.own[m.k] && (G.S.mount.star[m.k] || 0) < 5);
          own.sort((a, b) => (b.k === G.S.mount.ride) - (a.k === G.S.mount.ride) || G.mountStarCost(a) - G.mountStarCost(b));
          if (!own.length || !G.mountStarUp(own[0].k)) break; }
      }
      // 세트(2026-11-17): 10분마다 가진 아바타까지 치면 가장 많이 맞는 세트를 [이 세트로] 고르고, 도감에 덜 적힌 세트는 잠깐 입어 적어 둔다(사람이 도감을 채우듯). opts.noset 이면 예전처럼 자동만
      if (G.SD_TIERS && !opts.noset && t >= setNext) { setNext = t + 600;
        const pot = T => { const ok = P => P.t === 'av' ? !!G.S.av.own[P.k] : G.setPieceOk(P); return ok(T.p[0]) && ok(T.p[1]) ? T.p.filter(ok).length : 0; };
        const shown = G.SETS.filter(G.setShown); let bk = '', bn = 1;
        for (const T of shown) { const n = pot(T); if (n > (G.S.setDex.best[T.k] || 0) && n >= 3) G.pickSet(T.k); if (n >= 2 && n >= bn) { bk = T.k; bn = n; } }
        if (bk) G.pickSet(bk); else if (G.S.setPick) G.pickSet(''); }
      if (G.SD_TIERS) for (let z = 0; z < G.SD_TIERS.length; z++) G.sdClaim(z);   // 세트 도감 보상(2026-11-17): 되면 바로 받음
      for (let k = 0; k < 20; k++) {
        const capW = G.refineCap('weapon'), capA = G.refineCap('armor'), rw = G.S.refine.weapon.lv, ra = G.S.refine.armor.lv;
        let slot = rw < capW && (rw <= ra + 3 || ra >= capA) ? 'weapon' : 'armor';
        if (QR() && G.S.refine[QR()].lv < G.refineCap(QR())) slot = QR();   // 재련 퀘스트가 걸려 있으면 그 칸부터
        if (LEAN && slot === 'armor' && ra >= rw - LEAN.r) { if (rw < capW) slot = 'weapon'; else break; }   // 9-4 lean: 방어구는 무기보다 Δ단계 아래에서만
        const lv = G.S.refine[slot].lv;
        if (lv >= G.refineCap(slot) || G.refineGold(lv) > G.S.gold * (QR() ? 1 : 0.25) || G.refineGems(lv) > G.S.gems * (QR() ? 1 : 0.5)) break;
        G.refineTry(slot);
      }
      if (G.seaOpen() && !opts.nosea) G.seaGrow({lean:opts.lean});   // 물의 신화 4단계: 4부부터 새 장비 칸(투구·어깨·신발) 소환·합성·재련과 호박석 세공(추천 줄)
      for (const pt of G.PET_TYPE_ORDER) {
        if (opts.lean === 'hard' && pt === 'def') { G.S.petEq.def = -1; continue; }   // 9-4 lean hard: 방어 펫은 안 끼움
        G.petEquipBest(pt);
        const pi = G.eqPet(pt); if (pi < 0) continue;
        for (let k = 0; k < 40; k++) {
          const c = G.petUpCost(G.S.pets.lv[pi]);
          if (G.S.pets.lv[pi] >= 30 || c.gems > G.S.gems * 0.2 || c.gold > G.S.gold * 0.15) break;
          if (!G.petUpgrade(pi)) break;
        }
      }
      for (const gd of G.GUARDS) if (G.guardOpen(gd) && !gd.w && !(opts.lean === 'hard' && gd.k === 'seongju')) for (let z = 0; z < 5; z++) { if (G.guardGold(G.guardLv(gd.k), gd.k) > G.S.gold * 0.1 || !G.guardUp(gd.k)) break; }   // 수호신: 엽전의 10%까지(바다의 새 둘은 아래 lg 블록에서)
      { const want = !opts.nolg && G.lgOn() && G.guardLv('yongsin') > 0 ? 'yongsin' : 'jowang'; if (G.guardOpen(G.GD[want]) && G.S.guard.on !== want) G.guardSet(want); }   // 레벨 문 앞에서는 용왕신을 모심
      if (!opts.noapt) {   // 물의 신화 9-5: 직업에 맞는 능력 쪽으로(수호신 모심 · 탈것 · 영물 짐승). 9-3의 '레벨 문 앞 용왕신'이 먼저
        if (!(!opts.nolg && G.lgOn() && G.guardLv('yongsin') > 0)) { const gk = G.aptGuardPick(); if (gk && G.S.guard.on !== gk) G.guardSet(gk); }
        { const mk = G.aptMountPick(); if (mk && G.S.mount.ride !== mk) G.rideMount(mk); }
        { let ch = false; for (const sl of G.ALL_SLOTS) { const b = G.aptSpiritPick(sl); if (b >= 0 && G.spSt().eq[sl] !== b) { G.spSt().eq[sl] = b; ch = true; } } if (ch) G.refreshStats(); }
      }
      let elRes = 0;   // 오장 영약(2026-11 (46)): 달일 것이 남았으면 엽전을 모아 두었다가(능력치에는 모은 몫을 빼고 씀) 값이 되면 달이고 추천 처방을 고름
      if (!opts.noelix && G.S.world >= 3) for (const O of G.ORGANS) {
        if (G.S.world < O.w) continue; const st = G.elSt(O.k);
        for (let z = 0; z < 10 && !G.elDone(st); z++) { if (G.elCost(st).gold > G.S.gold || !G.elBrew(O.k)) break; G.elPick(G.elBestCard()); }
        if (G.elDone(st) && st.l[0][1] + st.l[1][1] < 8 && st.n < 3) { const rc = G.elResetCost(st); if (G.S.gems > rc.gems * 3 && (G.S.grudge || 0) >= rc.grudge * 2) G.elReset(O.k); }   // 약하게 굳은 장은 다시 달임
        if (!G.elDone(st) && !elRes) elRes = Math.min(G.S.gold * (opts.elsave ?? 0.6), G.elCost(st).gold); }
      // 물의 신화 6단계 — 환생의 기억(53장부터, opts.nomem으로 끔): 「떠올린다」를 고르고, 값을 따로 모아(엽전은 가진 것의 30%씩, 보석은 300개만 남기고 — 능력치·소환이 먼저 써 버리지 않게) 치른 뒤 싸운다.
      // 이승(엽전)과 저승·천계(보석)는 쓰는 재화가 달라 함께 모은다
      if (G.memOpen() && !G.memClosed() && !opts.nomem) {
        if (!G.S.mem.ch) G.memPick('yes');
        if (G.S.mem.ch === 'yes') {
          const todo = [0, [1, 2].find(x => G.S.mem.p[x] < 4)].filter(x => x != null && G.S.mem.p[x] < 4);
          for (const b of todo) if (!G.S.mem.paid[b]) { const c = G.memCost(b);
            if (b === 0) { const take = Math.max(0, Math.min(G.S.gold * 0.3, c.gold - memBank.g)); G.S.gold -= take; memBank.g += take; if (memBank.g >= c.gold) { G.S.gold += memBank.g; memBank.g = 0; G.memPay(0); } }
            else { const take = Math.max(0, Math.min(G.S.gems - 300, c.gems - memBank.e)); G.S.gems -= take; memBank.e += take; if (memBank.e >= c.gems && (G.S.grudge || 0) >= c.grudge) { G.S.gems += memBank.e; memBank.e = 0; G.memPay(b); } } }
          const rdy = todo.find(b => G.S.mem.paid[b]);
          if (rdy != null && !G.raid && !G.bossActive && t >= memHold) { if (G.startMem(rdy)) memPend = [rdy, G.S.mem.p[rdy]]; }
        }
      }
      if (memPend && !G.raid) { if (G.S.mem.p[memPend[0]] === memPend[1]) { memHold = t + 600; first.MF = (first.MF || 0) + 1; } memPend = null; }   // 지면 10분 뒤에 다시
      if (G.S.mem.orbs > 0) for (let z = 0; z < 50; z++) if (!G.rebUp('atk')) break;   // 기억으로 얻은 윤회 구슬은 무력에(값이 모일 때까지 기다렸다가)
      // 물의 신화 9-3 — 레벨 문 앞 새 요소 셋(opts.nolg로 끔): 엽전 수입의 30%(opts.lgsave)·보석 수입의 20%(opts.lggem)를 따로 모아 쓴다
      if (!opts.nolg && G.S.world >= G.LG.w0) {
        const tg = Math.min(G.S.gold, (goldIn - lgG0) * (opts.lgsave ?? 0.3)), te = Math.min(G.S.gems, (gemIn - lgE0) * (opts.lggem ?? 0.2));
        lgG0 = goldIn; lgE0 = gemIn; G.S.gold -= tg; lgBank.g += tg; G.S.gems -= te; lgBank.e += te;
        const withBank = fn => { const g0 = G.S.gold, e0 = G.S.gems; G.S.gold += lgBank.g; G.S.gems += lgBank.e; const r = fn();   // 모은 몫에서 먼저 쓰고 모자라면 가진 것에서
          lgBank.g = Math.max(0, G.S.gold - g0); lgBank.e = Math.max(0, G.S.gems - e0); G.S.gold = Math.min(G.S.gold, g0); G.S.gems = Math.min(G.S.gems, e0); return r; };
        if (G.lgOn()) {
          withBank(() => { G.lgReqClaim(); const r = G.S.lg.req; if (r && r.k === 'raid' && !r.sw) G.lgReqSwap(); if (!G.S.lg.req) G.lgReqTake(false) || G.lgReqTake(true); });   // 시뮬은 일부러 레이드를 돌지 않아 겨루기는 바꿈
          if (G.S.lg.inc < 600 && !(G.lgAmbSpare(0) > 0 && G.lgIncLight(0)) && !(G.lgAmbSpare(1) > 0 && G.lgIncLight(1))) withBank(() => G.lgIncLight('gem'));   // 남는 희귀 → 영웅 → 보석
        }
        for (const k of ['yongsin', 'eopsin']) { const g = G.GD[k]; if (!G.guardOpen(g) || G.guardLv(k) >= G.guardMax(g)) continue;   // 용왕신을 다 올린 뒤 업신
          if (lgBank.g >= G.guardGold(G.guardLv(k), k)) withBank(() => G.guardUp(k)); break; }
      }
      // 초각성기 2 퀘스트 「두 번째 깨달음」(56장 뒤): 듣기 → 횟수 채우면 받기 → 스승과 다시 겨루기.
      // ②(레이드에서 되받기 30번)는 타임 보스·1일 보스·강림처럼 오래 가는 싸움에서 채우는데 시뮬은 그런 싸움을 안 하므로, 열린 지 opts.aw2h(기본 6)시간 뒤 채운 것으로 친다
      if (G.aw2Open() && !G.S.aw2.got) { const q = G.aw2Quest(); if (aw2T0 == null) aw2T0 = t;
        if (q) { if (q.i === 0) G.aw2Hear(); if (q.i === 1 && t - aw2T0 >= (opts.aw2h ?? 6) * 3600) G.S.aw2.c = Math.max(G.S.aw2.c, q.n);
          G.aw2Claim(); if (q.i === 4 && !G.raid && !G.bossActive && t >= aw2Hold) { if (G.aw2Trial()) aw2Hold = t + 1200; } } }
      G.S.gold -= elRes;
      { const fb = G.formBest(); if (fb && G.S.form.eq !== fb) G.S.form.eq = fb; }   // 변신: 가장 센 것을 착용(보스·레이드에서 자동으로 한 번)
      for (const sl of ['weapon', 'armor']) G.ascend(sl);   // 신화·태초 각성(되면 바로)
      { const keepG = ['weapon', 'armor'].reduce((a, sl) => { const N = G.ascNeed(sl); return a + (!N.max && N.world ? N.A.grudge : 0); }, 0);   // 결이야기: 각성에 쓸 원한 조각은 남기고 낮은 마디부터
        const so = G.SOULS.filter(x => G.S.soul.own[x.k] && G.soulBond(x.k) < 3).sort((a, b) => G.soulBond(a.k) - G.soulBond(b.k) || b.g - a.g);
        const memGr = G.memOpen() && !opts.nomem && G.S.mem.ch !== 'no' ? G.MEM.grudge[2] * (4 - G.S.mem.p[2]) : 0;   // 환생의 기억(천계 갈래)에 쓸 몫도 남긴다
        for (const x of so) { if (G.S.grudge - [10, 30, 60][G.soulBond(x.k)] < keepG + memGr || !G.bondUp(x.k)) break; } }
      for (let g = 0; g < 400; g++) {
        if (QR() && G.S.gold < G.refineGold(G.S.refine[QR()].lv) * 1.05) break;   // 재련 퀘스트 값을 먼저 모은다(능력치가 엽전을 다 써 버리지 않게)
        let best = null, bs = Infinity;
        for (const k of Object.keys(Wt)) { const b = G.buyInfo(k); if (!b.n) continue; const sc = b.cost * Wt[k]; if (sc < bs) { bs = sc; best = k; } }
        let bsk = null, sc2 = Infinity;
        G.SKILLS.forEach((sk, i) => { const lv = G.skLv(i); if (lv && G.skIn(i) && lv < G.skCap(i)) { const c = G.skillCost(sk, lv) * 2; if (c < sc2) { sc2 = c; bsk = sk.key; } } });   // 전투 칸에 낀 기술만, 최대 레벨까지
        if (bsk && sc2 < bs) { if (!G.upgradeSkill(bsk)) break; }
        else if (best) { if (!G.buyStat(best)) break; }
        else break;
      }
      G.S.gold += elRes;
      // 「공격·방어·지원 펫을 모두」 퀘스트가 걸려 있으면 펫을 한 마리씩 바로 소환해 데려간다(2026-11-14 밸런스 2차).
      // 예전엔 보석 900개(10마리 소환)가 모일 때까지 기다리고 그마저 세 종류가 안 나오면 또 기다려, 이승 31단계에서 20분~2시간을 서성였다(판마다 운 — 이승 32~41단계 기준이 그만큼 흔들림)
      if (!opts.refslow) for (let z = 0; z < 30; z++) { const q = G.MAIN_Q[G.S.quest.main]; if (!q || q.k !== 'pets3' || G.questCur(q) >= q.n || !G.petSummon(1)) break; for (const pt of G.PET_TYPE_ORDER) G.petEquipBest(pt); }
      while (G.S.gems >= 450 + 400) {   // 재련·조합에 쓸 보석은 남겨 둔다
        if (G.S.rec.psum * 2 < G.S.rec.summons) { if (G.S.gems < 900) break; G.petSummon(10); }
        else G.summon(Math.random() < 0.5 ? 'weapon' : 'armor', 10);
      }
      for (let q = 0; q < 5; q++) G.claimTrial(q);
      // 「레이드를 n번」·「○○ 토벌」 퀘스트가 걸려 있는데 토벌패가 없으면 상점에서 산다(하루 3개, 보석 120 — 2026-11-14 밸런스 2차).
      // 예전엔 패가 차기만 기다려 이승 81단계(「레이드 15번」)에서 한 시간을 서성였고, 그 사이 큰 몸이 82단계 기준(TANK_REF)을 끌어올렸다. opts.refslow 면 예전대로
      if (!opts.refslow) { const q = G.MAIN_Q[G.S.quest.main]; if (q && (q.k === 'raids' || q.k === 'raidK') && G.questCur(q) < q.n && G.raidUnlocked() > 0 && G.firstReadyRaid() < 0 && G.S.gems >= 240) G.buyShop('ticket'); }
      if (jobPend && !G.raid && !G.jobChain) { if (G.S.job < jobPend[0]) { jobHold = t + 1200; first['JF' + jobPend[0]] = (first['JF' + jobPend[0]] || 0) + 1; } jobPend = null; }   // 전직 시험에 지면 20분 뒤에 다시
      if (!G.raid && !G.jobChain && !jobPend && t >= jobHold && (G.jobReady(1) || G.jobReady(2) || G.jobReady(3) || G.jobReady(4) || G.jobReady(5) || G.jobReady(6)) && G.startJobTrial(G.S.job + 1)) jobPend = [G.S.job + 1];
      if (G.crossReady()) G.doCross();   // 2부: 바다 건너 부상으로
      if (G.inhPending()) G.inhDo();     // (48) 새 땅에 오면 대장장이에게 바로 계승(지난 땅 재료 → 이 땅 재료, 부상·곤륜은 재련 계승)
      for (let z = 0; z < 5; z++) { const mb = G.SHOP.find(x => x.id === 'matbag'); if (mb.price() > G.S.gold * 0.05 || !G.buyShop('matbag')) break; }   // 재료 꾸러미(엽전의 5% 안쪽이면)
      if (G.S.gems >= 6000 && G.AVATARS.some(a => a.src === 'box' && !G.S.av.own[a.k])) G.openAvatarBox();   // 남는 보석으로 꾸미기 상자
      G.buyShop('gift');
      // 물약(2026-11 (43)): 체력·마나 자동 회복이 느려져 인삼 탕약·감로수를 사서 씀 — 100개 묶음이 엽전의 5%보다 싸면 묶음, 아니면 10개
      for (const [k, lo] of [['potion', 40], ['mana', 80]]) if ((G.S.inv[k] || 0) < lo){ const big = G.SHOP.find(x => x.id === k + '100'), sm = G.SHOP.find(x => x.id === k);
        if (big.price() < G.S.gold * 0.05) G.buyShop(k + '100'); else if (sm.price() < G.S.gold * 0.15) G.buyShop(k); }
      if (!opts.nocraft) for (const k of ['w', 'n', 'a']) {   // 조합 공방: 최적 각인으로, 노리개 보석은 지갑의 60%까지만
        if (!G.S.craft[k].e && !G.S.craft[k].e2) G.pickEngr(k, G.ENGR_BEST[cls][k]);
        { const it = G.S.craft[k], best = G.ENGR_BEST[cls][k]; if (!opts.noapt && it.t && it.e && it.e !== best && (G.S.apt.esw[k] || G.S.gems > 20 * G.engrSwapCost(k))) G.pickEngr(k, best, true); }   // 9-5: 예전 각인이면 바꿈
        const n = G.craftNeed(k);
        if (n.ok && (!n.gems || n.gems <= G.S.gems * 0.6)) G.craft(k);
        for (let z = 0; z < 2; z++) { const ec = G.engrLvCost(k), n2 = G.craftNeed(k);   // 각인 강화: 다음 조합에 쓸 재료는 남기고
          if (ec.gems > G.S.gems * 0.2 || (G.S.mat[ec.mk] || 0) < ec.mat + (n2.max ? 0 : n2.mat || 0) || !G.engrUp(k)) break; }
      }
      if (G.rebirthReady()) {
        G.doRebirth();
        for (const k of ['atk', 'hp', 'luck', 'spd', 'eye']) for (let z = 0; z < 50; z++) if (!G.rebUp(k)) break;
      }
      G.mergeAll('weapon'); G.mergeAll('armor'); G.equipBest('weapon'); G.equipBest('armor');
      { const keepG = Math.min(...['w', 'a'].map(k => { const n = G.craftNeed(k); return n.g != null ? n.g : 9; }));   // 조합에 쓸 등급은 남기고 갈아 쇳가루로
        for (const sl of ['weapon', 'armor']) G.grindGear(sl, Math.min(keepG, G.S.equip[sl] >= 0 ? Math.floor(G.S.equip[sl] / 4) : 0) - 1); }
      if (!G.raid && !G.bossActive) {
        // 실패하면 30분 동안은 그보다 낮은 레이드를 돌고, 첫 클리어 보상이 남은 레이드를 먼저 한다
        if (raidPend && G.S.rec.raids === raidPend[0]) raidHold = [raidPend[1], t + 1800];
        raidPend = null;
        if (entPend != null) { if ((G.entrySt().wins || 0) === entPend) entHold = t + 1800; entPend = null; }
        let r = G.firstReadyRaid();
        if (r >= 0 && t < raidHold[1]) r = Math.min(r, raidHold[0] - 1);
        let uncl = false; for (let j = r; j >= 0; j--) if (!G.S.raid.first[['', 'h', 'g', 'b', 'k', 'd', 'n', 'x', 'r', 'c', 'u'][G.S.world] + j]) { r = j; uncl = true; break; }
        // 입문 레이드(2026-11-17): 일반 레이드가 없거나(안 열림·이야기 문), 열린 곳을 다 깼고 입문 레이드가 더 셀(엽전이 더 많을) 때 토벌패를 거기에. 지면 30분 쉼
        const eGo = !opts.noentry && G.entryReady && t >= entHold && G.entryReady() && (r < 0 || !uncl && G.entryInfo().ref > G.raidAt(r).ref);
        if (eGo) { if (G.startEntry()) entPend = G.entrySt().wins || 0; }
        else if (r >= 0 && G.startRaid(r)) raidPend = [G.S.rec.raids, r];
      }
    }
    // 보스 다시 도전은 게임의 [보스 자동]에 맡긴다(예전엔 여기서 60초마다 억지로 도전시켰음 — 물의 신화: 도전 기운이 다 찬 뒤엔 간격이 벌어짐)
    if (opts.tanklog) { const tk = G.S.world + ':' + G.S.stage; if (!tseen.has(tk)) { tseen.add(tk); tank.push([G.S.world, G.S.stage, Math.round(t / 60), +Math.log10(G.tankPow()).toFixed(3), G.S.up.hp, G.S.up.atk, G.S.refine.armor.lv, G.S.refine.weapon.lv, G.petDR(), G.guardLv('seongju')]); } }
    if (opts.snapW && !G.raid && !G.bossActive) for (const [sw, ss] of opts.snapW) { const kk = 'w' + sw + 's' + ss; if (!wsnap.has(kk) && G.S.world === sw && G.S.stage >= ss) { wsnap.add(kk); snaps[kk] = JSON.stringify(G.S); } }   // 9-4: 그 세계·단계에 처음 닿은 저장
    if (i % 10 === 0 && G.RAID_WORLDS) {   // 레이드가 막힌 시간(분): T<w>lv 레벨·단계가 모자라 하나도 없음 · T<w>st 레벨은 되는데 이야기가 막아 하나도 없음 · T<w>sp 일부만(다음 것이 이야기에 막힘) · T<w>ok · S<w>:<i> 그 레이드가 이야기에 막힌 시간 · V<w>:<i> 레벨·단계를 기다린 시간
      const w = G.S.world, n = G.RAID_WORLDS[w].n, b = Math.min(n, G.raidUnlockedBase()), u = G.raidUnlocked(), m = dt * 10 / 60, add = k => { first[k] = (first[k] || 0) + m; };
      add('T' + w + (b === 0 ? 'lv' : u === 0 ? 'st' : u < b ? 'sp' : 'ok')); if (u < b) add('S' + w + ':' + u); else if (b < n) add('V' + w + ':' + b);
      if (!G.raid && G.raidTickets() >= G.TICKET_MAX) { add('F' + w); add('F' + w + (b === 0 ? 'lv' : u === 0 ? 'st' : u < b ? 'sp' : 'ok')); }   // 토벌패가 가득 차 버려지는 시간(왜: lv 레벨·단계 · st 이야기 · sp 일부 이야기 · ok 다 열림)
      if (u > 0) { let all = true; for (let j = 0; j < u; j++) if (!G.S.raid.first[G.raidAt(j).key]) all = false; if (all && G.mGold(G.raidAt(u - 1).ref) < 0.25 * G.mGold(Math.max(1, G.S.maxStage))) add('K' + w); }   // 열린 곳을 다 깼고 가장 높은 곳도 지금 단계 엽전 가치의 25% 아래(쓸 가치가 낮음)
    }
    if (i % 10 === 0) { mark('R' + G.S.world + ':' + G.raidUnlocked(), t); if (G.entryRaidOpen) mark('E' + G.S.world + ':' + (G.entryRaidOpen() ? 1 : 0), t); if (G.S.entry && G.S.entry.first[G.S.world]) mark('X' + G.S.world + ':1', t); }   // 입문 레이드(2026-11-17): 세계별로 레이드가 몇 곳 열렸나·입문 레이드 열림·토벌 수가 처음 닿은 시각
    mark(G.S.world + ':' + G.S.stage, t); mark('L' + G.S.world + ':' + G.S.level, t); if (G.S.job) mark('J' + G.S.job, t); for (const k of ['w', 'a', 'n']) if (G.S.craft[k].t) mark('C' + k + G.S.craft[k].t, t); if (G.S.quest.hid) mark('H' + G.S.quest.hid, t);
    for (let q = 0; q <= G.S.quest.main; q++) mark('Q' + q, t);
    if (G.S.aw2.q) mark('A' + G.S.aw2.q, t); { const mn = G.S.mem.p[0] + G.S.mem.p[1] + G.S.mem.p[2]; if (mn) mark('M' + mn, t); }
    if (opts.snaps && G.S.world === 3 && !('cross' in snaps)) snaps.cross = JSON.stringify(G.S);
    if (opts.snapQ && !('q' in snaps) && G.S.quest.main >= opts.snapQ && !G.raid) snaps.q = JSON.stringify(G.S);   // 이야기 n번째에 닿은 저장(다음 부 시뮬 출발점)
    if (opts.snaps) { const mm = Math.round(t / 60); if (opts.snaps.includes(mm) && !(mm in snaps) && !G.raid) snaps[mm] = JSON.stringify(G.S); }
    if (marks.has(i)) log.push(`${cls} ${Math.round(t / 60)}분: ${G.WORLD_NAME[G.S.world]} ${G.S.stage}단계, Lv ${G.S.level}, 전직 ${G.S.job}, 환생 ${G.S.reb.n}, 이야기 ${G.S.quest.main}/${G.MAIN_Q.length}, 히든 ${G.S.quest.hid}, 레이드 ${G.S.rec.raids}회, `
      + `재련 +${G.S.refine.weapon.lv}/+${G.S.refine.armor.lv}, 펫 Lv ${G.PET_TYPE_ORDER.map(pt => { const pi = G.eqPet(pt); return pi < 0 ? '-' : G.S.pets.lv[pi]; }).join('/')}, `
      + `번 엽전 ${G.fmt(goldIn)}·보석 ${G.fmt(gemIn)}`
      + (G.seaOpen() ? `, 새 칸 ${G.NEW_SLOTS.map(k => `${G.S.equip[k]}(+${G.S.refine[k].lv})`).join('/')}, 호박석 빛 ${Object.values(G.ambSum().L).reduce((a, b) => a + b, 0)}, 바다 몫 공×${G.seaSum().atk.toFixed(2)}·체×${G.seaSum().hp.toFixed(2)}·받는 피해×${G.seaSum().def.toFixed(2)}` : '') + `, 쓰러짐 ${G.S.rec.falls}`);
  }
  return {log, first, snaps, raids, tank, inc, tm:opts.tmlog ? G.tmAgg() : null};
}
"""

# --long: 이정표(처음 닿은 시각) 표
LONG_S0 = [31, 51, 61, 71, 81, 86, 91, 94, 97, 101]
LONG_S1 = [11, 31, 51, 71, 81, 91, 97]
LONG_S2 = [11, 16, 31, 46, 61, 76, 86, 91]
LONG_S3 = [11, 25, 37, 49, 61, 70, 75]
LONG_S4 = [13, 25, 37, 49, 61, 73, 80]
LONG_L = [('L0', 50), ('L0', 100), ('L1', 100), ('L1', 200), ('L2', 100), ('L2', 200), ('L2', 240), ('L3', 320), ('L3', 350), ('L3', 370), ('L3', 400), ('L4', 430), ('L4', 460), ('L4', 500)]
LONG_Q = [17, 42, 43, 60, 86, 87, 100, 110, 112, 113, 115, 125, 135, 141, 145, 160, 175, 182]


def long_table(cls, first):
    h = lambda m: '-' if m is None else (f'{m / 60:.1f}h' if m >= 60 else f'{m}m')
    print(f'[{cls}] 이승 ' + ' '.join(f'{x}:{h(first.get(f"0:{x}"))}' for x in LONG_S0))
    print(f'        저승 ' + ' '.join(f'{x}:{h(first.get(f"1:{x}"))}' for x in LONG_S1))
    print(f'        천계 ' + ' '.join(f'{x}:{h(first.get(f"2:{x}"))}' for x in LONG_S2))
    print(f'        부상 ' + ' '.join(f'{x}:{h(first.get(f"3:{x}"))}' for x in LONG_S3))
    print(f'        곤륜 ' + ' '.join(f'{x}:{h(first.get(f"4:{x}"))}' for x in LONG_S4))
    print(f'        전직 1차:{h(first.get("J1"))} 2차:{h(first.get("J2"))} 3차:{h(first.get("J3"))} 4차:{h(first.get("J4"))} · 히든 시작:{h(first.get("H1"))}')
    print('        레벨 ' + ' '.join(f'{ {"L0": "이승", "L1": "저승", "L2": "천계", "L3": "부상", "L4": "곤륜"}[k]}{v}:{h(first.get(f"{k}:{v}"))}' for k, v in LONG_L))
    print('        이야기 ' + ' '.join(f'{q}:{h(first.get(f"Q{q}"))}' for q in LONG_Q))
    # 입문 레이드(2026-11-17): 세계에 들어선 뒤 레이드를 하나도 못 하던 시간(들어선 시각 → 첫 일반 레이드가 열린 시각) · 입문 레이드 첫 토벌
    wl = []
    for w in range(11):
        t0 = first.get(f'{w}:1')
        if t0 is None:
            continue
        r1, x1 = first.get(f'R{w}:1'), first.get(f'X{w}:1')
        wl.append(f'{w}:{h(t0)}→{h(r1)}' + (f'({(r1 - t0)}m)' if r1 is not None else '') + (f' 입문{h(x1)}' if x1 is not None else ''))
    if wl:
        print('        레이드 대기 ' + ' '.join(wl))
    tl = []
    for w in range(11):
        tot = sum(first.get(f'T{w}{k}', 0) for k in ('lv', 'st', 'sp', 'ok'))
        if tot:
            tl.append(f'{w}: 레벨{first.get(f"T{w}lv", 0):.0f}m 이야기{first.get(f"T{w}st", 0):.0f}m 일부{first.get(f"T{w}sp", 0):.0f}m /{tot:.0f}m')
    if tl:
        print('        레이드 막힘 ' + ' · '.join(tl))
    fl = [f'{w}: 가득{first.get(f"F{w}", 0):.0f}m(레벨{first.get(f"F{w}lv", 0):.0f}·이야기{first.get(f"F{w}st", 0) + first.get(f"F{w}sp", 0):.0f}·열림{first.get(f"F{w}ok", 0):.0f}) 약함{first.get(f"K{w}", 0):.0f}m' for w in range(11) if first.get(f'F{w}') or first.get(f'K{w}')]
    if fl:
        print('        토벌패 ' + ' · '.join(fl))


def inc_table(cls, inc):
    """세계마다 시간당 원한 조각·고삐 조각(사냥·레이드·퀘스트 — 시뮬은 타임 보스·허수아비·백귀야행을 안 함)"""
    if not inc:
        return
    print(f'        [{cls}] 시간당 들어온 조각 ' + ' · '.join(
        f'세계{w} {o["t"] / 3600:.1f}h 원한 {o["gr"] / max(1e-9, o["t"] / 3600):.1f} 고삐 {o["pc"] / max(1e-9, o["t"] / 3600):.1f}'
        for w, o in sorted(inc.items(), key=lambda x: int(x[0])) if int(w) >= 3 and o['t'] > 60))


# claude.ai 아티팩트의 계정 저장소(window.claude db)를 흉내 낸다. 문서는 window.__store 에 쌓인다.
MOCK_CLAUDE = r"""
(() => {
  const seed = %s;
  window.__store = seed || {};
  const db = {doc(path){ return {
    async get(){ const v = window.__store[path]; return {exists: v !== undefined, data: () => JSON.parse(JSON.stringify(v))}; },
    async set(v){ window.__store[path] = JSON.parse(JSON.stringify(v)); },
    async delete(){ delete window.__store[path]; },
  }; }};
  const user = {async id(){ return 'u_test'; }};
  window.__emitted = []; window.__roomH = [];
  const room = {
    on(topic, fn){ window.__roomH.push([topic, fn]); return () => {}; },
    onPeers(fn){ setTimeout(() => fn({peers:[{}, {}], joined:[], left:[], updated:[]}), 0); return () => {}; },
    async emit(topic, data){ window.__emitted.push([topic, data]); },
    peers(){ return []; },
  };
  window.claude = {use: async name => name === 'db' ? db : name === 'user' ? user : name === 'room' ? room : null};
})();
"""


class QuietHandler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, '.webmanifest': 'application/manifest+json', '.js': 'text/javascript'}

    def log_message(self, *args):
        pass


def serve():
    """저장소 폴더를 내 컴퓨터 웹서버(127.0.0.1)로 띄운다. 앱 설치·오프라인 점검용"""
    srv = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(QuietHandler, directory=str(ROOT)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f'http://127.0.0.1:{srv.server_address[1]}/'


async def launch(p):
    try:
        return await p.chromium.launch(args=['--no-sandbox'])
    except Exception:
        for path in ('/opt/pw-browsers/chromium', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'):
            if os.path.exists(path):
                return await p.chromium.launch(executable_path=path, args=['--no-sandbox'])
        raise


def watch(page, errors, tag=''):
    page.on('pageerror', lambda e: errors.append(f'{tag}pageerror: {e}'))
    page.on('console', lambda m: errors.append(f'{tag}{m.type}: {m.text}') if m.type in ('error', 'warning') and 'willReadFrequently' not in m.text else None)   # 캔버스 읽기 속도 안내(성능 힌트)는 오류가 아님


async def tab(page, key):
    # 퀘스트·상점·정보·가방은 [더보기] 판 안에 있다(2026-11 (41))
    if key in ('quest', 'shop', 'rec', 'bag'):
        if await page.is_hidden('#moreMenu'):
            await page.click('#tab-more')
    await page.click('#tab-' + key)


async def fresh(page):
    await page.goto(URL)
    await page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); Storage.prototype.setItem = function(){}; }")
    await page.goto(URL)
    await page.wait_for_timeout(800)


async def signup(page, uid, pw, name, cls='musa', outfit=None, hat=None):
    await page.click('#lg-tab-signup')
    await page.fill('#lg-id', uid)
    await page.fill('#lg-pw', pw)
    await page.fill('#lg-pw2', pw)
    await page.click('#modal-btn-0')
    await page.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
    await create_char(page, name, cls, outfit, hat)


async def create_char(page, name, cls='musa', outfit=None, hat=None, shot=None):
    await page.click('#modal-btn-0')      # 새 캐릭터
    await page.wait_for_selector('#cc-name')
    await page.fill('#cc-name', name)
    await page.click(f'#cc-{cls}')
    if outfit is not None:
        await page.click(f'.lookwrap [data-k="outfit"][data-v="{outfit}"]')
    if hat is not None:
        await page.click(f'.lookwrap [data-k="hat"][data-v="{hat}"]')
    if shot:
        await page.screenshot(path=str(OUT / shot))
    await page.click('#modal-btn-1')      # 만들기
    await page.wait_for_function('() => window.__game.session && document.querySelector("#modal").hidden')
    await skip_cut(page)


async def skip_cut(page, wait=700):
    '''연출(프롤로그·이야기)이 나오면 건너뛴다'''
    await page.wait_for_timeout(wait)
    if await page.is_visible('#cut'):
        await page.click('#cutSkip')


async def run_long():
    """--long 시간 [직업…] ['{CURVE JSON}']: 직업마다 따로 띄워 함께 돌린다(0.2초 간격)."""
    k = sys.argv.index('--long')
    hours = float(sys.argv[k + 1])
    rest = sys.argv[k + 2:]
    classes = [a for a in rest if not a.startswith('{')] or ['musa', 'jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek', 'gwon']   # 권사는 gwon(주먹 길) · gwon2(발 길)
    curve = next((json.loads(a) for a in rest if a.startswith('{')), None)
    marks = [m for m in (60, 240, 720, 1440, 2880, 4320, 5760, 7200, 8640, 10080, 11520, 12960, 14400, 15840) if m <= hours * 60]
    async with async_playwright() as p:
        browser = await launch(p)

        async def one(c):
            ctx = await browser.new_context()
            page = await ctx.new_page()
            await fresh(page)
            r = await page.evaluate(SIM, [hours * 60, 'gwon' if c.startswith('gwon') else c, {'gbr': 2 if c == 'gwon2' else 1, 'dt': 0.2, 'marks': marks, 'curve': curve, 'noentry': bool(os.environ.get('SIM_NOENTRY'))}])
            await ctx.close()
            return c, r
        for c, r in await asyncio.gather(*[one(c) for c in classes]):
            print('\n'.join(r['log']))
            long_table(c, r['first'])
            if os.environ.get('SIM_DUMP'):
                Path(os.environ['SIM_DUMP'] + f'_{c}.json').write_text(json.dumps(r['first']))
            inc_table(c, r.get('inc'))
        await browser.close()


# 5부·6부 땅의 이야기를 처음부터 끝까지 진짜 보스·레이드 싸움으로 따라가는 JS(w = 세계 번호 8~13). 「5부 땅」·「6부 버들골」·「6부 독뫼산성」·「6부 눈벌」 묶음이 같이 쓴다
RUN_IND = r"""(w) => { const G = window.__game, S = G.S, out = {done:[], bosses:{}, raid:{}, got:{}}; G.quiet = true; G.noFork = true; G.powK = 200; G.wipeOff = true; G.noSeaPat = true; G.refreshStats();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          const cap = G.LV_CAP[w], sk = 's' + w, lk = 'l' + w, end = w === 8 ? G.PART5A_END : w === 9 ? G.PART5B_END : w === 10 ? G.PART5_END : w === 11 ? G.PART6A_END : w === 12 ? G.PART6B_END : G.PART6_END;   // 6부 땅이 들어와 「이야기 끝」이 넷: 5부 끝(347)·6부 첫 땅 끝(370)·6부 둘째 땅 끝(386)·6부 끝(407)
          for (let guard = 0; guard < 90 && S.quest.main < end; guard++){
            const q = G.MAIN_Q[S.quest.main];
            if (q.k === 'world'){ out.ready = G.crossReady(); out.crossed = G.doCross(); if (G.inhPending()) G.inhDo(); G.refreshStats(); }
            else if (q.k === 'job'){
              S.level = Math.max(S.level, 555); if (S.job < q.n) G.grantJob(q.n); G.refreshStats();   // 71장 「여섯 번째 이름」: 이제 진짜 6차 전직(grantJob(6))으로 넘어간다
            }
            else if (q.k === sk){
              for (let s = Math.max(S.maxStage, q.n - 2); s < q.n; s++){   // 마지막 한두 단계는 진짜 보스
                S.level = Math.max(S.level, Math.min(cap, G.stageLvNeed(s + 1))); S.maxStage = Math.max(S.maxStage, s); S.best[sk] = Math.max(S.best[sk] || 0, s); G.setStage(s); G.refreshStats();
                G.startBoss(); run(3, () => G.bossRef); if (G.bossRef) out.bosses[s] = G.bossRef.name;
                run(40, () => S.maxStage > s); if (S.maxStage <= s){ out.stuck = `${q.t} · ${s}단계 보스`; break; }
              }
            } else if (q.k === lk){ S.level = Math.max(S.level, q.n); S.best[lk] = S.level; G.refreshStats(); }
            else if (q.k === 'raidK'){ const i = +q.key.slice(1), at = G.SEAS[w].at[i];
              out.raid[q.key] = {early:G.raidUnlocked() > i && (S.best[sk] || 0) < at};   // 그 단계에 닿기 전에는 잠겨 있어야 한다
              if ((S.best[sk] || 0) < at){ S.level = Math.max(S.level, Math.min(cap, G.stageLvNeed(at))); S.maxStage = Math.max(S.maxStage, at); S.best[sk] = at; G.setStage(S.maxStage); G.refreshStats(); }
              S.raid.tk = 3; out.raid[q.key].open = G.raidUnlocked() > i; out.raid[q.key].start = G.startRaid(i); run(3, () => false); out.raid[q.key].boss = G.raid ? G.raid.info.bossName : ''; run(120, () => !G.raid); out.raid[q.key].first = !!S.raid.first[q.key]; }
            if (out.stuck) break;
            const b = S.quest.main; if (q.myth) out.got[q.myth] = [q.ch]; G.claimMain(); if (S.quest.main === b){ out.stuck = q.t + ' (조건 안 됨 ' + G.questCur(q) + '/' + q.n + ')'; break; }
            if (q.myth) out.got[q.myth].push(S.myth[q.myth]); out.done.push(q.ch);
          }
          G.powK = 1; G.refreshStats(); if (G.autoClear) G.autoClear();
          out.q = S.quest.main; out.end = end; out.next = G.mainQuest().t; out.nextK = G.mainQuest().k; out.lv = S.level; out.st = S.maxStage; out.w = S.world; out.cap = G.levelCap();
          out.chs = [...new Set(out.done)]; out.regs = [1, 11, 21].map(s => G.curRegion(s).name); out.job = S.job; out.jin7 = G.jinOpen(7);
          return out; }"""


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    errors, checks = [], []

    def check(ok, msg):
        checks.append(('통과' if ok else '실패') + ' · ' + msg)
        if not ok:
            errors.append('check: ' + msg)
            print('실패 · ' + msg, flush=True)   # 끝까지 못 돌고 죽어도 어디가 틀렸는지 남게 바로 한 줄 찍는다

    async with async_playwright() as p:
        browser = await launch(p)
        ctx = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        # 화면 아래 로그는 2줄만 남고 6초 뒤 사라져 눈으로(#log div) 찾으면 보스 처치 줄 따위에 밀린다 → 새로 붙는 줄을 모두 모아 두고(window.__logSeen) 거기서 찾는다
        await ctx.add_init_script("""(() => { window.__logSeen = []; const hook = () => { const box = document.getElementById('log'); if (!box) return false;
          new MutationObserver(ms => { for (const m of ms) for (const n of m.addedNodes) if (n.textContent) window.__logSeen.push(n.textContent); if (window.__logSeen.length > 400) window.__logSeen.splice(0, 200); }).observe(box, {childList: true}); return true; };
          if (!hook()) document.addEventListener('DOMContentLoaded', hook); })();""")
        page = await ctx.new_page()
        watch(page, errors)
        await page.goto(URL)
        await page.wait_for_timeout(1200)

        # 1) 타이틀·로그인·계정 만들기
        await page.screenshot(path=str(OUT / '1_로그인.png'))
        check(await page.is_visible('#title'), '로그인 전에는 타이틀 화면이 보인다')
        tsc = await page.evaluate("() => ['.t-scene', '.t-sea', '.t-refl', '.t-spout', '.t-rocks', '.t-moon', '#tEmb'].map(q => { const e = document.querySelector('#title ' + q), r = e && e.getBoundingClientRect(); return !!r && r.width > 4 && r.height > 4; }).concat([document.querySelectorAll('#tHeroes img').length >= 4])")
        check(all(tsc), f'첫 화면: 달밤의 동해(바다·달 그림자·용오름·대왕암)와 삼족오 문양, 직업 용사들이 그려진다 {tsc}')
        await page.click('#lg-tab-signup')
        await page.fill('#lg-id', 'tester')
        await page.fill('#lg-pw', '1234')
        await page.fill('#lg-pw2', '9999')
        await page.click('#modal-btn-0')
        check('달라요' in await page.inner_text('#lg-err'), '비밀번호 확인이 다르면 막는다')
        await page.fill('#lg-pw2', '1234')
        await page.click('#modal-btn-0')
        await page.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        slots = await page.evaluate("() => ({empty: document.querySelectorAll('#mBody .char.empty').length, max: window.__game.MAX_CHARS, txt: document.querySelector('#mBody').textContent})")
        check(slots['empty'] == 10 and slots['max'] == 10 and '10명까지' in slots['txt'], f'캐릭터 고르기: 한 계정 10칸(빈 칸 열)이 보인다 {slots["empty"]} {slots["max"]}')
        await page.screenshot(path=str(OUT / '1b_캐릭터6칸.png'))
        await page.click('#mBody .char.empty')      # 빈 칸을 눌러도 새 캐릭터 만들기
        await page.wait_for_selector('#cc-name')
        await page.fill('#cc-name', '홍길동'); await page.click('#cc-musa')
        await page.click('.lookwrap [data-k="outfit"][data-v="5"]'); await page.click('.lookwrap [data-k="hat"][data-v="3"]')
        await page.screenshot(path=str(OUT / '2_캐릭터만들기.png'))
        await page.click('#modal-btn-1')
        await page.wait_for_function('() => window.__game.session && document.querySelector("#modal").hidden')
        await page.wait_for_timeout(2500)
        check(await page.evaluate('() => !!window.__game.cut') and not await page.is_visible('#title'), '새 캐릭터는 프롤로그 연출로 시작하고 타이틀이 사라진다')
        await page.screenshot(path=str(OUT / '2b_프롤로그.png'))
        await page.click('#cutSkip')
        aud = await page.evaluate('() => { document.body.dispatchEvent(new PointerEvent("pointerdown", {bubbles: true})); return new Promise(r => setTimeout(() => { const A = window.__game.aud; r({ctx: !!A.ctx, track: A.track}); }, 800)); }')
        check(aud['ctx'] and aud['track'] in ('field', 'title'), f'화면을 누르면 배경음악이 켜진다 {aud}')
        await page.wait_for_timeout(4000)
        await page.screenshot(path=str(OUT / '3_플레이_튜토리얼.png'))
        check(await page.is_visible('#guide'), '새 캐릭터는 길잡이(튜토리얼)가 보인다')
        check(await page.inner_text('#nick') == '홍길동', '상단에 캐릭터 이름이 보인다')
        reg = await page.evaluate("() => JSON.parse(localStorage.getItem('samhan-accounts-v1'))")
        check('1234' not in json.dumps(reg), '비밀번호가 그대로 저장되지 않는다')

        # 2) 튜토리얼 따라가기: 공격력 올리기 → 무기 소환 → 펫 소환
        await page.wait_for_function('() => window.__game.S.quest.tut >= 1', timeout=20000)
        await page.click('#tab-grow'); await page.click('#buy-atk')
        await page.click('#tab-gear'); await page.click('#sum1'); await page.click('#modal-btn-1')
        await page.click('#tab-pet'); await page.click('#psum1')
        await page.wait_for_timeout(600)
        await page.screenshot(path=str(OUT / '4_펫소환.png'))
        await page.click('#modal-btn-1')
        check(await page.evaluate('() => window.__game.S.quest.tut') >= 4, '튜토리얼이 단계마다 넘어간다')

        # 3) 성장시켜서 펫·재련·퀘스트·레이드 화면 보기
        await page.evaluate("""() => { const G = window.__game; G.S.gold = 1e7; G.S.gems = 5000; G.S.dust = 5000; G.S.level = 32; G.S.up.atk = 60; G.S.up.hp = 60;
          G.S.maxStage = 25; G.setClass('musa'); G.petSummon(10); G.buildTab('pet'); }""")
        await page.click('.pcell:not(.unseen)')
        await page.wait_for_timeout(500)
        await page.screenshot(path=str(OUT / '5_펫.png'), full_page=True)
        await page.click('#tab-gear'); await page.click('#seg-refine')
        for _ in range(6):
            await page.click('#rf-weapon [data-r=btn]')
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '6_재련.png'))
        check(await page.evaluate('() => window.__game.S.refine.weapon.lv') >= 3, '재련 +1~+3은 반드시 성공한다')
        await tab(page, 'quest')
        await page.wait_for_timeout(400)
        await page.screenshot(path=str(OUT / '7_퀘스트.png'))
        await page.click('#mainClaim')
        check(await page.evaluate('() => window.__game.S.quest.main') >= 1, '이야기 퀘스트 보상을 받을 수 있다')
        await page.wait_for_timeout(1800)
        check(await page.evaluate('() => !!window.__game.cut'), '이야기 퀘스트를 깨면 연출이 나온다')
        await (await page.query_selector('#scene')).screenshot(path=str(OUT / '7b_이야기연출.png'))
        await page.click('#cutSkip')

        # 4) 레이드: 화면 캡처 후 끝까지 자동 진행
        await page.evaluate("() => { window.__game.gateOff = true; window.__game.noFork = true; }")   # 이 뒤 점검은 이야기를 건너뛰고 세계를 옮겨 다닌다(이야기·레벨 문은 6-8e에서 따로 본다)
        await page.click('#tab-raid')
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '8_레이드목록.png'))
        await page.click('#raid-0 .btn')   # 이야기 1장이라 이승 첫 레이드만 열려 있다(이야기 문)
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '9_레이드파티.png'))
        await page.click('#modal-btn-1')
        await page.wait_for_timeout(3000)
        await page.screenshot(path=str(OUT / '10_레이드전투.png'))
        el = await page.query_selector('#scene')
        await el.screenshot(path=str(OUT / '10_레이드전투_장면.png'))
        await page.evaluate("() => { const G = window.__game; for (let i = 0; i < 2400 && G.raid; i++) G.update(0.05); }")
        await page.wait_for_timeout(500)
        await page.screenshot(path=str(OUT / '11_레이드결과.png'))
        st = await page.evaluate('() => ({raids: window.__game.S.rec.raids, raid: !!window.__game.raid, tk: window.__game.S.raid.tk})')
        check(st['raids'] == 1 and not st['raid'] and st['tk'] == 2, f'레이드를 깨면 보상을 받고 토벌패 1개를 쓴다 {st}')
        await page.click('#modal-btn-0')
        await tab(page, 'rec')
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '12_정보.png'), full_page=True)
        # 아래 메뉴 [더보기]·내 정보·? 말풍선(2026-11 (41))
        await page.evaluate("() => window.__game.closePage()")
        await page.click('#tab-more'); await page.wait_for_timeout(250)
        mv = await page.is_visible('#moreMenu')
        await page.screenshot(path=str(OUT / '36_더보기.png'))
        await page.click('#meBtn'); await page.wait_for_timeout(400)
        me = await page.evaluate("() => ({t: document.querySelector('#pageTitle').textContent, n: document.querySelectorAll('#meBox .ms').length, more: document.querySelector('#moreMenu').hidden})")
        await page.screenshot(path=str(OUT / '37_내정보.png'))
        await page.evaluate("() => window.__game.closePage()")
        await page.click('.hud'); await page.wait_for_timeout(300)
        me2 = await page.evaluate("() => document.querySelector('#pageTitle').textContent")
        await page.evaluate("() => window.__game.buildTab('skill')"); await page.wait_for_timeout(300)
        qn = await page.evaluate("() => document.querySelectorAll('#panel .qmark').length")
        await page.click('#panel .qmark'); await page.wait_for_timeout(250)
        tip = await page.evaluate("() => { const b = document.querySelector('#tipB'); return b ? b.textContent.length : 0; }")
        await page.screenshot(path=str(OUT / '38_설명말풍선.png'))
        await page.mouse.click(5, 300); await page.wait_for_timeout(150)
        tip2 = await page.evaluate("() => !!document.querySelector('#tipB')")
        # 공용 helpTip(2026-11 p2-help): 글은 textContent로(HTML 안 먹음), 손 닿는 칸 28px 이상, 갱신에도 안 닫힘, Esc·같은 단추·바깥으로 닫힘, 한 번에 하나, 화면 안
        await page.evaluate("() => window.__game.buildTab('rec')"); await page.wait_for_timeout(300)
        ht = await page.evaluate("""async () => {
          const q = document.querySelectorAll('#panel .qmark'); const r = {n: q.length};
          const bx = q[0].getBoundingClientRect(); r.hit = Math.min(bx.width, bx.height) + 10;
          q[0].scrollIntoView({block:'center'}); q[0].click(); await new Promise(x => setTimeout(x, 700));
          r.open = document.querySelectorAll('#tipB').length; r.aria = q[0].getAttribute('aria-label');
          const b = document.querySelector('#tipB').getBoundingClientRect(), p = document.querySelector('#panel').getBoundingClientRect();
          r.inside = b.left >= p.left - 1 && b.right <= p.right + 1;
          if (q[1]){ q[1].scrollIntoView({block:'center'}); q[1].click(); await new Promise(x => setTimeout(x, 100)); r.one = document.querySelectorAll('#tipB').length; }
          document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); r.esc = document.querySelectorAll('#tipB').length;
          const d = document.createElement('div'); d.innerHTML = '<button class="qmark" data-tip="<img src=x onerror=window.__xss=1>안전">?</button>'; document.querySelector('#panel').appendChild(d);
          d.firstChild.click(); await new Promise(x => setTimeout(x, 100)); r.xss = !!window.__xss; r.safe = (document.querySelector('#tipB') || {}).textContent; d.remove(); document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
          return r; }""")
        check(ht['n'] >= 3 and ht['hit'] >= 28 and ht['open'] == 1 and ht['aria'] and ht['inside'] and ht.get('one', 1) == 1 and ht['esc'] == 0 and not ht['xss'] and '<img' in (ht['safe'] or ''),
              f'「?」 도우미: 터치 28px 이상·갱신해도 안 닫힘·한 번에 하나·화면 안·Esc로 닫힘·글은 HTML로 안 읽음 {ht}')
        await page.evaluate("() => window.__game.closePage()")
        check(mv and me['t'] == '내 정보' and me['n'] >= 20 and me['more'] and me2 == '내 정보', f'[더보기] 판·내 정보(왼쪽 위 상태창을 눌러도 열림) {me} {me2}')
        check(qn >= 1 and tip > 20 and not tip2, f'긴 설명은 ?를 누르면 말풍선으로, 다른 곳을 누르면 닫힘 (?{qn}개, 글자 {tip})')

        await page.evaluate('() => window.__game.showNotes(false)')
        await page.wait_for_timeout(300)
        nt = await page.evaluate("() => document.querySelector('#mBody').textContent")   # 접힌 이전 소식까지 모두
        check('물의 신화' in nt and '삼신할미' not in nt, f'새 소식 창에는 「물의 신화」 소식만 뜬다')
        await page.screenshot(path=str(OUT / '22_업데이트소식.png'))
        await page.click('#modal-btn-0')
        await page.evaluate('() => window.__game.showNotes(true)')
        await page.wait_for_timeout(300)
        nt = await page.evaluate("() => document.querySelector('#mTitle').textContent + document.querySelector('#mBody').textContent")
        check('시즌 1 개발 내용' in nt and '삼신할미' in nt, '시즌 1 개발 내용 창이 옛 소식을 보여 준다')
        await page.screenshot(path=str(OUT / '22b_시즌1소식.png'))
        await page.click('#modal-btn-0')

        # 4-2) 상점·물약·부적
        await tab(page, 'shop')
        inv0 = await page.evaluate('() => Object.assign({}, window.__game.S.inv)')
        await page.click('.shop-cats [data-c="pack"]')
        await page.click('#shb-gift')
        await page.click('.shop-cats [data-c="potion"]')
        await page.click('#shb-potion')
        await page.click('#shb-mana')
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '16_상점.png'))
        inv = await page.evaluate('() => window.__game.S.inv')
        check(inv['potion'] == inv0['potion'] + 15 and inv['mana'] == inv0['mana'] + 15, f'오늘의 선물·인삼 탕약 10개·감로수 10개를 산다 {inv0} → {inv}')
        await page.click('.shop-cats [data-c="charm"]')
        await page.click('#shb-b_atk')
        st = await page.evaluate('() => ({buff: window.__game.S.buff.atk})')
        check(st['buff'] > 590, f'범 부적을 사면 10분 동안 공격력이 오른다 {st}')

        # 4-2b) 상점·재련 편의(2026-11-21): 윤회 리셋권 · 엽전 꾸러미 묶음 100개 · 재련 ×10/목표까지
        await page.evaluate("() => { const G = window.__game; window.__keepShop = JSON.stringify(G.S); G.S.gold = 1e30; G.S.gems = 5e6; G.S.dust = 1e9; G.S.shop.got = {}; G.S.world = 0; G.S.reb = {n:0, pts:0, total:0, up:{atk:0, hp:0, spd:0, luck:0, eye:0}}; G.buildTab('shop', true); }")
        await page.click('.shop-cats [data-c="pack"]')
        t0 = await page.evaluate("() => ({dis: document.querySelector('#shb-rebreset').disabled, txt: document.querySelector('#shb-rebreset').textContent.trim(), g100: !!document.querySelector('#shb-goldbag100'), shot: 1})")
        check(t0['dis'] and '환생' in t0['txt'] and t0['g100'], f'윤회 리셋권: 환생을 안 했으면 못 사고 이유가 단추에 뜬다 {t0}')
        await page.evaluate("() => { const G = window.__game; G.S.reb = {n:1, pts:0, total:0, up:{atk:0, hp:0, spd:0, luck:0, eye:0}}; G.refreshPanel(); }")
        t1 = await page.evaluate("() => ({dis: document.querySelector('#shb-rebreset').disabled, txt: document.querySelector('#shb-rebreset').textContent.trim()})")
        check(t1['dis'] and '올린' in t1['txt'], f'윤회 리셋권: 올린 구슬이 없으면 못 사고 이유가 뜬다 {t1}')
        await page.evaluate("() => { const G = window.__game; G.S.reb = {n:2, pts:3, total:40, up:{atk:7, hp:3, spd:2, luck:0, eye:1}}; G.refreshPanel(); }")
        sp = await page.evaluate("() => window.__game.rebSpent()")   # atk7: 5*1+2*2=9, hp3: 3, spd2: 2, eye1: 1 -> 15
        check(sp == 15, f'윤회 리셋권: 올린 구슬 합계(단계마다 1 + 5단계마다 1씩 더) {sp}')
        await page.click('#shb-rebreset')
        await page.wait_for_timeout(200)
        m1 = await page.evaluate("() => ({shown: !document.querySelector('#modal').hidden, txt: document.querySelector('#modal').innerText, gems: window.__game.S.gems, up: window.__game.S.reb.up.atk})")
        check(m1['shown'] and '윤회 구슬 15개' in m1['txt'] and 0 <= m1['gems'] - 5e6 <= 20 and m1['up'] == 7, f'윤회 리셋권: 사기 전에 확인 창이 뜨고 아직 아무것도 안 바뀐다 {m1}')
        await page.screenshot(path=str(OUT / '16b_윤회리셋권확인.png'))
        await page.click('#modal-btn-0')
        m2 = await page.evaluate("() => ({gems: window.__game.S.gems, up: window.__game.S.reb.up.atk})")
        check(0 <= m2['gems'] - 5e6 <= 200 and m2['up'] == 7, f'윤회 리셋권: [그만두기]를 누르면 그대로다(사냥 중 우연히 들어온 보석 몇 개는 허용) {m2}')
        await page.click('#shb-rebreset'); await page.wait_for_timeout(200); await page.click('#modal-btn-1')
        m3 = await page.evaluate("() => { const S = window.__game.S; return {gems: S.gems, pts: S.reb.pts, total: S.reb.total, up: Object.values(S.reb.up), sp: window.__game.rebSpent()}; }")
        check(0 <= m3['gems'] - (m2['gems'] - 400000) <= 200 and m3['pts'] == 18 and m3['total'] == 40 and all(v == 0 for v in m3['up']) and m3['sp'] == 0,
              f'윤회 리셋권: 보석 400,000을 내고 올린 15개를 돌려받는다(구슬 3 → 18, 능력 전부 Lv.0, 총량 그대로) {m3}')
        m4 = await page.evaluate("() => { const G = window.__game; const r = G.rebUp('atk'); const none = G.rebSpent() === 0 && !G.buyShop('rebreset'); return {r, pts: G.S.reb.pts, atk: G.S.reb.up.atk, none}; }")
        check(m4['r'] and m4['pts'] == 17 and m4['atk'] == 1, f'윤회 리셋권: 돌려받은 구슬로 다시 올릴 수 있다 {m4}')
        m4b = await page.evaluate("() => { const G = window.__game; G.S.reb.up.atk = 0; G.S.reb.pts += 1; return G.rebSpent() === 0 && !G.buyShop('rebreset') && G.shopState(G.SHOP.find(x => x.id === 'rebreset')).why; }")
        check(m4b == '올린 구슬 없음', f'윤회 리셋권: 올린 게 없으면 또 살 수 없다 {m4b}')
        m5 = await page.evaluate("() => { const G = window.__game, S = G.S; S.reb.up = {atk:20, hp:20, spd:10, luck:20, eye:15}; const sp = G.rebSpent(), tot = S.reb.pts + sp; S.gems = 1e6; const a = G.buyShop('rebreset'), b = G.buyShop('rebreset'); return {sp, a, b, conserved: S.reb.pts === tot, gems: S.gems}; }")
        check(m5['a'] and not m5['b'] and m5['conserved'] and m5['gems'] == 6e5, f'윤회 리셋권: 횟수 제한은 없고(구슬이 다시 올라가면 또 사진다) 구슬 총량은 늘지도 줄지도 않는다 {m5}')
        # 엽전 꾸러미 묶음
        g1 = await page.evaluate("() => { const G = window.__game, S = G.S; S.gems = 5e6; S.gold = 0; G.buyShop('goldbag'); const one = S.gold, paid1 = 5e6 - S.gems; S.gold = 0; S.gems = 5e6; const ok = G.buyShop('goldbag100'); return {ok, one, paid1, gold: S.gold, paid: 5e6 - S.gems}; }")
        check(g1['ok'] and g1['paid'] == g1['paid1'] * 100 and abs(g1['gold'] / g1['one'] - 100) < 1.0, f'엽전 꾸러미 묶음: 꾸러미 100개를 덤 없이 한 번에(값 {g1["paid1"]}×100, 엽전 ×100) {g1}')
        await page.evaluate("() => { const G = window.__game; G.S.gems = 5e6; G.S.gold = 0; G.refreshPanel(); }")
        await page.click('#shb-goldbag100'); await page.wait_for_timeout(200)
        gm = await page.evaluate("() => ({shown: !document.querySelector('#modal').hidden, txt: document.querySelector('#modal').innerText, gems: window.__game.S.gems, gold: window.__game.S.gold})")
        check(gm['shown'] and '100개' in gm['txt'] and 0 <= gm['gems'] - 5e6 <= 20 and gm['gold'] < 1e6, f'엽전 꾸러미 묶음: 사기 전에 확인 창이 뜬다 {gm["shown"]} {gm["gems"]}')
        await page.click('#modal-btn-0')
        g2 = await page.evaluate("() => ({gems: window.__game.S.gems, gold: window.__game.S.gold})")
        check(0 <= g2['gems'] - 5e6 <= 200, f'엽전 꾸러미 묶음: [그만두기]를 누르면 안 산다 {g2}')
        await page.click('#shb-goldbag100'); await page.wait_for_timeout(200); await page.click('#modal-btn-1')
        g3 = await page.evaluate("() => ({gems: window.__game.S.gems, gold: window.__game.S.gold})")
        check(g3['gems'] < 5e6 and g3['gold'] > 0, f'엽전 꾸러미 묶음: 확인하면 보석을 내고 엽전을 받는다 {g3}')
        # 재련 연속
        await page.evaluate("() => { const G = window.__game, S = G.S; S.gold = 1e30; S.gems = 1e9; S.dust = 1e9; S.world = 0; S.useWhet = false; S.useProtect = false; S.refine.weapon.lv = 5; S.refine.weapon.drops = 0; G.buildTab('gear', true); }")
        await page.click('#seg-refine')
        r1 = await page.evaluate("() => { const S = window.__game.S; return {n: S.rec.refines, lv: S.refine.weapon.lv, x10: !!document.querySelector('#rf-weapon [data-r=x10]'), goal: document.querySelectorAll('#rf-weapon [data-r=goal] option').length, auto: document.querySelector('#rf-weapon [data-r=auto]').textContent}; }")
        check(r1['x10'] and r1['goal'] > 3 and '목표까지' in r1['auto'], f'재련 화면에 [×10]·목표 칸·[목표까지]가 있다 {r1}')
        await page.evaluate("() => { window.__logSeen.length = 0; }")
        await page.click('#rf-weapon [data-r=x10]')
        r2 = await page.evaluate("() => { const S = window.__game.S; return {n: S.rec.refines, lv: S.refine.weapon.lv, logs: (window.__logSeen || []).slice()}; }")
        check(r2['n'] - r1['n'] == 10 and any('재련 연속' in t and '10번 시도' in t for t in r2['logs']), f'재련 ×10: 한 번에 10번 시도하고 요약 한 줄이 로그에 남는다 {r2}')
        await page.screenshot(path=str(OUT / '6b_재련연속.png'))
        r3 = await page.evaluate("""async () => { const G = window.__game, S = G.S; S.refine.weapon.lv = 12; S.refine.weapon.drops = 0; S.gold = G.refineCost('weapon', 12).g * 2.5; S.dust = 1e9; G.refreshPanel(); const n0 = S.rec.refines; window.__logSeen.length = 0;
          document.querySelector('#rf-weapon [data-r=x10]').click(); await new Promise(r => setTimeout(r, 150)); return {tries: S.rec.refines - n0, logs: (window.__logSeen || []).slice()}; }""")
        check(1 <= r3['tries'] <= 3 and any('모자라 멈췄어요' in t for t in r3['logs']), f'재련 ×10: 엽전이 모자라면 거기서 멈춘다 {r3}')
        await page.evaluate("() => { const G = window.__game, S = G.S; S.gold = 1e30; S.dust = 1e9; S.refine.weapon.lv = 5; S.refine.weapon.drops = 0; G.refreshPanel(); }")
        await page.select_option('#rf-weapon [data-r=goal]', '7')
        await page.evaluate("() => { window.__logSeen.length = 0; }")
        await page.click('#rf-weapon [data-r=auto]')
        run0 = await page.evaluate("() => ({run: !!window.__game.refRun, txt: document.querySelector('#rf-weapon [data-r=auto]').textContent, main: document.querySelector('#rf-weapon [data-r=btn]').disabled})")
        check(run0['run'] and '멈춤' in run0['txt'] and run0['main'], f'재련 목표까지: 누르면 자동으로 돌고 단추가 [멈춤]으로 바뀐다 {run0}')
        await page.wait_for_function("() => !window.__game.refRun", timeout=20000)
        r4 = await page.evaluate("() => ({lv: window.__game.S.refine.weapon.lv, logs: (window.__logSeen || []).slice(), txt: document.querySelector('#rf-weapon [data-r=res]').textContent})")
        check(r4['lv'] >= 7 and any('목표에 닿았어요' in t for t in r4['logs']), f'재련 목표까지: 목표(+7)에 닿으면 멈추고 요약 로그가 남는다 {r4}')
        await page.evaluate("() => { const G = window.__game, S = G.S; S.refine.weapon.lv = 14; S.refine.weapon.drops = 0; G.refreshPanel(); }")
        await page.select_option('#rf-weapon [data-r=goal]', '25')
        await page.evaluate("() => { window.__logSeen.length = 0; }")
        await page.click('#rf-weapon [data-r=auto]')
        await page.wait_for_timeout(500)
        st1 = await page.evaluate("() => !!window.__game.refRun")
        await page.click('#rf-weapon [data-r=auto]')
        st2 = await page.evaluate("() => ({run: !!window.__game.refRun, logs: (window.__logSeen || []).slice()})")
        check(st1 and not st2['run'] and any('멈췄어요' in t for t in st2['logs']), f'재련 목표까지: 돌고 있을 때 다시 누르면(멈춤) 멈추고 요약이 남는다 {st1} {st2}')
        await page.evaluate("() => { const G = window.__game, S = G.S; S.refine.weapon.lv = 14; S.refine.weapon.drops = 0; S.gold = G.refineCost('weapon', 14).g * 3; S.dust = 1e9; G.refreshPanel(); }")
        await page.select_option('#rf-weapon [data-r=goal]', '25')
        await page.evaluate("() => { window.__logSeen.length = 0; }")
        await page.click('#rf-weapon [data-r=auto]')
        await page.wait_for_function("() => !window.__game.refRun", timeout=20000)
        st3 = await page.evaluate("() => ({lv: window.__game.S.refine.weapon.lv, logs: (window.__logSeen || []).slice()})")
        check(st3['lv'] < 25 and any('모자라 멈췄어요' in t for t in st3['logs']), f'재련 목표까지: 엽전이 모자라면 멈춘다 {st3}')
        await page.evaluate("() => { const G = window.__game, S = G.S; S.refine.weapon.lv = 14; S.refine.weapon.drops = 0; S.gold = 1e30; S.dust = 1e9; G.refreshPanel(); }")
        await page.select_option('#rf-weapon [data-r=goal]', '25')
        await page.evaluate("() => { window.__logSeen.length = 0; }")
        await page.click('#rf-weapon [data-r=auto]')
        await page.wait_for_timeout(300)
        await tab(page, 'quest')
        await page.wait_for_timeout(400)
        st4 = await page.evaluate("() => !!window.__game.refRun")
        check(not st4, '재련 목표까지: 다른 탭으로 가면 멈춘다')
        # 숫돌을 켜 두면 기존대로 함께 쓰인다
        await page.click('#tab-gear'); await page.click('#seg-refine')
        w = await page.evaluate("() => { const G = window.__game, S = G.S; S.useWhet = true; S.inv.whet = 100; S.refine.weapon.lv = 3; S.refine.weapon.drops = 0; S.gold = 1e30; G.refreshPanel(); document.querySelector('#rf-weapon [data-r=x10]').click(); return {left: S.inv.whet}; }")
        check(w['left'] == 90, f'재련 ×10: 숫돌을 켜 두면 시도마다 하나씩 함께 쓰인다 {w}')
        await page.evaluate("() => { const G = window.__game; const k = JSON.parse(window.__keepShop); G.closePage(); Object.assign(G.S, k); G.refreshStats(); }")
        await tab(page, 'shop')
        drank = await page.evaluate('''() => { const G = window.__game; const n = G.S.inv.potion; G.hero.hp = G.ST.maxHp * 0.1; G.update(0.05);
          return {before: n, after: G.S.inv.potion, hp: G.hero.hp / G.ST.maxHp}; }''')
        check(drank['after'] == drank['before'] - 1 and drank['hp'] > 0.4, f'체력이 낮으면 탕약을 저절로 마신다 {drank}')
        mauto = await page.evaluate('''() => { const G = window.__game; G.S.inv.mana = 5; G.S.kills = G.FIELD.kills; G.startBoss(); G.hero.mp = 10; for (let i = 0; i < 3; i++) G.update(0.05);
          const r = {left: G.S.inv.mana, mp: Math.round(G.hero.mp)}; if (G.bossRef){ G.bossRef.hp = 0.0001; for (let i = 0; i < 40 && G.bossActive; i++) G.update(0.05); } for (let i = 0; i < 100; i++) G.update(0.05); return r; }''')   # 감로수 재사용 대기(4초)를 지나 보냄
        check(mauto['left'] == 4 and mauto['mp'] >= 45, f'싸우는 중 마나가 30 아래면 감로수를 저절로 마신다 {mauto}')
        await page.click('#pageClose')
        mp = await page.evaluate('''() => { const G = window.__game; G.hero.mp = 10; const n = G.S.inv.mana; document.querySelector('#pot-mana').click();
          return {before: n, after: G.S.inv.mana, mp: G.hero.mp, shown: document.querySelector('#pot-mana b').textContent, vis: !!document.querySelector('#potBar').offsetParent}; }''')
        check(mp['after'] == mp['before'] - 1 and mp['mp'] >= 50 and mp['vis'], f'기술 줄 위 물약 칸(감로수)을 누르면 마나를 채운다 {mp}')
        await page.wait_for_timeout(500)
        await page.screenshot(path=str(OUT / '17_부적표시.png'))

        # 4-3) 퀘스트 행운: 기술 초기화·신화 보물
        res = await page.evaluate('''() => { const G = window.__game; for (const k in G.skillCd) G.skillCd[k] = 9; const atk0 = G.ST.atk;
          G.luck = 0; G.questLuck(80); G.luck = null;
          return {cd: Object.values(G.skillCd), sword: G.S.myth, atkUp: G.ST.atk >= atk0}; }''')
        check(max(res['cd']) == 0, f'퀘스트 행운으로 기술 재사용이 초기화된다 {res["cd"]}')
        check(sum(res['sword'].values()) > 0 and res['atkUp'], f'퀘스트 행운으로 신화 보물이 나온다 {res["sword"]}')
        await page.wait_for_timeout(400)
        await page.screenshot(path=str(OUT / '18_신화획득.png'))
        await page.click('#modal-btn-0')
        weak = await page.evaluate("() => { const G = window.__game; const r1 = G.dropMyth(150, 'mirror'); const r2 = G.dropMyth(20, 'mirror'); return [r1.p, r2.p, r2.up, G.S.myth.mirror]; }")
        check(weak[0] > weak[1] and not weak[2] and weak[3] == weak[0], f'어려운 퀘스트의 신화 보물이 더 세고, 약한 것은 보석으로 바뀐다 {weak}')
        await page.click('#modal-btn-0')
        await page.click('#tab-gear'); await page.click('#seg-myth')
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '19_신화.png'))

        # 4-4) 채팅
        await page.evaluate("() => window.__game.closePage()")
        await page.click('#chatBtn')
        await page.fill('#chatInput', '안녕하세요 ㅎㅎ')
        await page.press('#chatInput', 'Enter')
        await page.wait_for_timeout(3500)
        msgs = await page.evaluate('() => window.__game.chatMsgs.map(m => m.kind + ":" + m.text)')
        check(any(m.startswith('me:안녕하세요') for m in msgs) and any(m.startswith('npc:') for m in msgs), f'채팅을 보내면 주민이 대꾸한다 {msgs[-3:]}')
        await page.fill('#chatInput', '이 병신아')
        await page.press('#chatInput', 'Enter')
        await page.wait_for_timeout(1300)
        bad = await page.evaluate('() => window.__game.chatMsgs.filter(m => m.kind === "me").map(m => m.text)')
        check(not any('병신' in m for m in bad), f'나쁜 말은 가려진다 {bad[-1:]}')
        await page.screenshot(path=str(OUT / '20_채팅.png'))
        await page.click('#chatClose')

        # 4-4b) 확성기: 용사(나·다른 용사)가 한 말은 게임 화면 위 띠로, 주민·알림은 채팅창에만, 글자로만, 끄면 안 뜸
        mg = await page.evaluate("""async () => { const G = window.__game, el = document.querySelector('#mega'), tx = document.querySelector('#megaTx'), who = document.querySelector('#megaWho'), wait = ms => new Promise(r => setTimeout(r, ms));
          const o = {on0:G.megaOn};
          G.setMega(false); G.setMega(true);   // 앞에서 뜬 것·줄 선 것을 비움
          const s0 = G.megaSeen;
          G.addChat('npc', '주모 덕이', '주민 말'); G.addChat('sys', '알림', '알림 글'); await wait(350);
          o.npc = G.megaSeen - s0 + G.megaQ.length; o.hid0 = el.hidden;
          G.addChat('player', '바람돌이', '<i>기울임</i> 같이 레이드 가요');
          o.p = {hidden:el.hidden, who:who.textContent, tx:tx.textContent, kids:tx.children.length, cls:el.className, pe:getComputedStyle(el).pointerEvents};
          const r = el.getBoundingClientRect(), sc = document.querySelector('#scene').getBoundingClientRect(); o.box = [Math.round(r.left - sc.left), Math.round(r.top - sc.top), Math.round(r.width), Math.round(sc.width)];
          await wait(1300); G.sendChat('확성기 시험'); o.q = G.megaQ.length;
          return o; }""")
        await page.wait_for_timeout(450)
        await page.screenshot(path=str(OUT / '20b_확성기.png'))
        mg2 = await page.evaluate("""async () => { const G = window.__game, el = document.querySelector('#mega'), tx = document.querySelector('#megaTx'), who = document.querySelector('#megaWho'), wait = ms => new Promise(r => setTimeout(r, ms));
          G.megaCur.end = 0; G.megaTick(); await wait(700);   // 앞의 것이 끝나면 줄 선 내 말이 뜬다
          const o = {me:{hidden:el.hidden, who:who.textContent, tx:tx.textContent, cls:el.className, name:G.S.name}};
          G.setMega(false); G.addChat('player', '바람돌이', '꺼진 뒤'); await wait(300);
          o.off = {hidden:el.hidden, q:G.megaQ.length, key:localStorage.getItem('samhan-mega')};
          G.setMega(true); o.key = localStorage.getItem('samhan-mega');
          return o; }""")
        check(mg['on0'] and mg['npc'] == 0 and mg['hid0'], f'주민 수다·알림은 확성기로 뜨지 않는다 {mg}')
        check(not mg['p']['hidden'] and mg['p']['who'] == '바람돌이' and '<i>' in mg['p']['tx'] and mg['p']['kids'] == 0 and 'mg-pl' in mg['p']['cls'] and mg['p']['pe'] == 'none'
              and mg['box'][2] > 60 and abs(mg['box'][0] + mg['box'][2] / 2 - mg['box'][3] / 2) < 30 and 20 < mg['box'][1] < 200, f'다른 용사가 한 말이 화면 위 가운데 띠(확성기)로 뜨고 글자로만 보인다 {mg}')
        check(mg['q'] == 1 and not mg2['me']['hidden'] and mg2['me']['who'] == mg2['me']['name'] and mg2['me']['tx'] == '확성기 시험' and 'mg-me' in mg2['me']['cls'], f'내 말도 차례를 기다렸다가 확성기로 뜬다 {mg["q"]} {mg2["me"]}')
        check(mg2['off']['hidden'] and mg2['off']['q'] == 0 and mg2['off']['key'] == '0' and mg2['key'] == '1', f'확성기를 끄면 뜨지 않는다 {mg2["off"]}')

        # 5) 다시 열면 늘 로그인 창부터(아이디는 기억, 비밀번호만) → 틀린/맞는 비밀번호 → 같은 캐릭터로 이어 하기 → 로그아웃
        await page.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
        await page.goto(URL)
        await page.wait_for_selector('#lg-id'); await page.wait_for_timeout(500)
        lg = await page.evaluate("() => ({session: !!window.__game.session, id: document.querySelector('#lg-id').value, pw: document.querySelector('#lg-pw').value, title: document.querySelector('#mTitle').textContent, txt: document.querySelector('#mBody').textContent, tok: Object.keys(localStorage).concat(Object.keys(sessionStorage)).filter(k => k.includes('online'))})")
        await page.screenshot(path=str(OUT / '12_다시열면_로그인.png'))
        check(not lg['session'] and lg['id'] == 'tester' and lg['pw'] == '1234' and lg['title'] == '로그인' and '아이디와 비밀번호를 기억' in lg['txt'] and lg['tok'] == [],
              f'다시 열면 늘 로그인 창부터: 아이디·비밀번호가 채워져 있다(기억하기, 저장된 로그인 표로 바로 들어가지 않음) {lg["session"]} {lg["id"]} {lg["title"]} {lg["tok"]}')
        await page.fill('#lg-pw', '0000'); await page.click('#modal-btn-0')
        await page.wait_for_timeout(600)
        check('맞지 않아요' in await page.inner_text('#lg-err'), '틀린 비밀번호는 막는다')
        await page.fill('#lg-pw', '1234'); await page.click('#modal-btn-0')
        await page.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        await page.click('#modal-btn-1')      # 시작하기(마지막에 하던 캐릭터가 골라져 있다)
        await page.wait_for_function('() => window.__game.session', timeout=8000)
        await page.evaluate("() => { window.__game.gateOff = true; window.__game.noFork = true; }")
        check(await page.evaluate('() => window.__game.S.name') == '홍길동', '다시 로그인하면 같은 캐릭터로 이어진다')
        check(await page.evaluate('() => window.__game.S.refine.weapon.lv') >= 3, '재련 결과가 저장된다')
        if not await page.is_hidden('#modal'): await page.evaluate('() => window.__game.hideModal()')
        await tab(page, 'rec'); await page.click('#outBtn'); await page.click('#modal-btn-1')
        await page.wait_for_selector('#lg-id')
        check(await page.input_value('#lg-id') == '', '로그아웃하면 기억해 둔 아이디도 지운다')
        await page.fill('#lg-id', 'tester'); await page.fill('#lg-pw', '1234'); await page.click('#modal-btn-0')
        await page.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        await page.screenshot(path=str(OUT / '13_캐릭터고르기.png'))
        # 두 번째 캐릭터는 레이드 파티에 동료로 들어온다
        await create_char(page, 'Yuna', 'sulsa', outfit=2, hat=6)
        await page.evaluate("() => { window.__game.S.level = 20; }")
        await page.click('#tab-raid'); await page.click('#raid-0 .btn')
        plist = await page.inner_text('#mBody')
        check('홍길동' in plist and '내 캐릭터' in plist, '같은 기기의 다른 캐릭터가 레이드 파티에 들어온다')
        await page.click('#modal-btn-0')

        # 6) 지역별 장면
        await page.evaluate("() => { const G = window.__game; G.quiet = true; }")
        for i, st in enumerate([11, 21, 31, 41, 51]):
            await page.evaluate(
                f"() => {{ const G = window.__game; G.S.level = {st}; G.S.up.atk = {st} * 2; G.S.up.hp = {st} * 2;"
                f" G.setStage({st}); G.setClass(['musa','jagaek','doin','sulsa','jagaek'][{i}]); }}")
            await page.wait_for_timeout(2500)
            el = await page.query_selector('#scene')
            await el.screenshot(path=str(OUT / f'14_지역{i + 2}.png'))

        # 6-2) 환생 → 저승: 조건 맞추고 환생, 저승 지역·시왕 레이드·초각성·타임 보스
        await page.evaluate("() => { const G = window.__game; G.setWorld(0); G.S.level = 100; G.S.refine.weapon.lv = 25; G.S.quest.trials = [true, true, true, true, true]; G.S.gear.weapon.count[16] = 2; G.S.gear.weapon.seen[16] = true; G.equipBest('weapon'); G.buildTab('grow'); }")
        await page.click('#gv-reb'); await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '16_환생.png'), full_page=True)
        await page.click('#rebBtn'); await page.click('#modal-btn-1')
        await page.wait_for_timeout(600)
        rb = await page.evaluate('() => ({w: window.__game.S.world, lv: window.__game.S.level, pts: window.__game.S.reb.pts, eq: window.__game.S.equip.weapon, hell: document.body.classList.contains("hell")})')
        check(rb['w'] == 1 and rb['lv'] == 1 and rb['pts'] > 0 and rb['eq'] >= 16 and rb['hell'], f'환생하면 저승 Lv.1로 다시 시작하고 장비는 남는다 {rb}')
        await skip_cut(page, 300)
        await page.evaluate("() => { const G = window.__game; G.quiet = true; G.S.up.atk = 400; G.S.up.hp = 400; G.refreshStats(); }")
        for i, st in enumerate([1, 21, 41]):
            await page.evaluate(f"() => window.__game.setStage({st})")
            await page.wait_for_timeout(1500)
            await (await page.query_selector('#scene')).screenshot(path=str(OUT / f'17_저승{i + 1}.png'))
        # 6-2a) 입문 레이드(2026-11-17): 저승에 막 들어선 용사(Lv.1·1단계)도 레이드 하나는 바로 할 수 있다 — 토벌패·이야기 레이드 횟수와 따로
        er0 = await page.evaluate("""() => { const G = window.__game, S = G.S; window.__erKeep = {level:S.level, stage:S.stage, maxStage:S.maxStage, s1:S.best.s1, tk:S.raid.tk}; S.level = 1; S.stage = 1; S.maxStage = 1; S.best.s1 = 1; G.setStage(1); S.raid.tk = 3; S.entry = {day:'', n:0, wins:0, first:{}}; G.refreshStats();
          return {base: G.raidUnlocked(), open: G.entryRaidOpen(), w0: G.entryRaidOpen(0), ref: G.entryInfo().ref, ready: G.entryReady()}; }""")
        check(er0['base'] == 0 and er0['open'] and not er0['w0'] and er0['ref'] == 1 and er0['ready'], f'저승에 막 들어서면 일반 레이드는 닫혀 있어도 입문 레이드는 열려 있다(이승은 없음) {er0}')
        await page.click('#tab-raid'); await page.click('[data-rv="raid"]'); await page.wait_for_timeout(300)
        eb = await page.evaluate("() => { const b = document.querySelector('#raid-entry .btn'); return b ? {t: b.textContent, dis: b.disabled, first: document.querySelector('.rlist .rcard').id} : null; }")
        check(eb and eb['t'] == '입장' and not eb['dis'] and eb['first'] == 'raid-entry', f'[레이드] 목록 맨 앞에 입문 레이드 칸이 있고 입장할 수 있다 {eb}')
        await page.screenshot(path=str(OUT / '17b_입문레이드.png'), full_page=True)
        await page.click('#raid-entry .btn'); await page.wait_for_selector('#modal-btn-1'); await page.click('#modal-btn-1')
        er1 = await page.evaluate("""() => { const G = window.__game, S = G.S, g0 = S.gems, r0 = S.rec.raids, h0 = S.rec.hraids || 0, tk0 = S.raid.tk, started = !!(G.raid && G.raid.info.entry);
          for (let i = 0; i < 3000 && G.raid; i++) G.update(0.05);
          return {started, gems: S.gems - g0, first: !!S.entry.first[1], wins: S.entry.wins, raids: S.rec.raids - r0, hraids: (S.rec.hraids || 0) - h0, tk: S.raid.tk - tk0, key: !!S.raid.first.e1 || !!S.raid.first['']}; }""")
        check(er1['started'] and er1['first'] and er1['gems'] > 0 and er1['wins'] == 1 and er1['raids'] == 0 and er1['hraids'] == 0 and er1['tk'] == -1 and not er1['key'],
              f'입문 레이드를 깨면 보상·첫 클리어를 받고 토벌패 1개를 쓴다(이야기 레이드 횟수·저승 레이드 횟수·첫 토벌 기록은 그대로) {er1}')
        er2 = await page.evaluate("""() => { const G = window.__game, S = G.S; S.best.s1 = 30; S.maxStage = 30; const a = G.entryInfo().ref; S.best.s1 = 200; S.maxStage = 200; const b = G.entryInfo().ref;
          S.level = 200; const gTop = G.entryInfo().gems, top = G.RAID_WORLDS[1].info(Math.min(10, G.raidUnlocked()) - 1).gems;
          S.raid.tk = 0; S.raid.tkT = G.now(); const empty = G.entryReady(), go = G.startEntry();
          const K = window.__erKeep; S.level = K.level; S.maxStage = K.maxStage; S.best.s1 = K.s1; S.raid.tk = K.tk; G.setStage(K.stage); G.refreshStats();
          return {a, b, gTop, top, empty, go}; }""")
        check(er2['a'] == 24 and er2['b'] == 160 and er2['gTop'] == round(er2['top'] * 0.8) and not er2['empty'] and not er2['go'],
              f'입문 레이드 세기는 지나온 단계 × 0.8로 용사를 따라가고, 보석은 열린 가장 높은 레이드 반복 보석 × 0.8, 토벌패가 없으면 못 들어간다 {er2}')
        hr = await page.evaluate("""() => { const G = window.__game; G.S.level = 60; G.S.awaken = true; G.S.raid.tk = 3; const ok = G.startRaid(0);
          const B = G.raid.boss; B.hp = B.maxHp = Math.max(B.hp, G.ST.atk * G.ST.aspd * 30);   // 너무 빨리 끝나지 않게(초각성은 12초 뒤에 쓴다)
          let cast = false; for (let i = 0; i < 2400 && G.raid; i++){ G.update(0.05); if (G.raid && G.raid.awk && G.raid.awk.used) cast = true; } return {ok, cast, h0: !!G.S.raid.first.h0}; }""")
        check(hr['ok'] and hr['cast'] and hr['h0'], f'저승 시왕 레이드에서 초각성기를 쓰고 토벌한다 {hr}')
        tb = await page.evaluate("""() => { const G = window.__game;
          G.REG.accounts.friend1 = {salt: 'x', hash: 'p:x', t: 1, chars: [{cid: 'cf', name: '벗님', cls: 'doin', level: 50, maxStage: 50, look: {}, armorG: 3, weaponG: 3, ally: {dps: G.ST.atk * 3, maxHp: G.ST.maxHp}}]};
          const w = G.tbWindow(); if (!w.open) G.addTime(w.next - G.now() + 60000);
          const g0 = G.S.gold, why = G.tbCan('normal'), ok = G.startTimeBoss('normal');
          for (let i = 0; i < 100 && G.raid; i++) G.update(0.05);
          if (G.raid){ G.raid.info.fit = null; G.raid.boss.hp = 1; }   // 이제 보스는 손을 잘 써야 쓰러지므로(체력을 늘 다시 맞춤), 보상 확인은 맞추기를 끄고 끝낸다
          for (let i = 0; i < 3000 && G.raid; i++) G.update(0.05);
          const res = {why, ok, gold: G.S.gold > g0, done: G.S.tb.normal === G.tbWindow().id};
          delete G.REG.accounts.friend1; return res; }""")
        check(tb['ok'] and tb['gold'] and tb['done'], f'타임 보스: 2명 이상이면 도전하고 엽전을 받는다 {tb}')
        tb2 = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          const A = G.REG.accounts[G.session.acc], c0 = A.chars.slice(); S.rec.rdpsK = 10; delete S.rec.fitK;
          const oc = ['sulsa', 'jagaek'].find(c => c !== S.cls);
          for (let i = 0; i < 3; i++) A.chars.push({cid:'tb' + i, name:'내캐' + i, cls:oc, level:50, look:{}, armorG:2, weaponG:2, ally:{dps:G.dpsOf(G.ST), maxHp:G.ST.maxHp * (i + 1), rd:G.realDps() * (i + 1)}});
          G.REG.accounts.friend2 = {salt:'x', hash:'p:x', t:1, chars:[{cid:'f2', name:'벗님2', cls:'doin', level:50, look:{}, armorG:3, weaponG:3, ally:{dps:G.dpsOf(G.ST), maxHp:G.ST.maxHp}}]};
          const w = G.tbWindow(); if (!w.open) G.addTime(w.next - G.now() + 60000); S.tb = {};
          const names = G.tbOthers().map(o => o.name), ok = G.startTimeBoss('normal'), R = G.raid, B = R.boss;
          const partyRd = G.realDps() * (G.TB_SELF_K + 6 + 0.8);   // 나(내 몫 TB_SELF_K) + 내캐(1+2+3배) + 벗님(예전 요약이라 기본 피해 × 8 = 실제(×10)의 0.8). 처음 체력은 어림 × 목표 시간(싸우며 맞춤)
          const hpK = +(B.maxHp / partyRd).toFixed(1);
          const a2 = R.allies.find(a => a.name === '내캐2');
          const pctMe = B.tbPct.hit, dmgMe = G.ST.maxHp * pctMe, dmgA2 = a2.maxHp * pctMe;
          let rise = 0, last = 1; for (let i = 0; i < 3000 && G.raid; i++){ G.update(0.05); const f = B.hp / B.maxHp; if (f > last + 1e-6) rise++; last = f; }   // 체력 막대는 거꾸로 차오르지 않는다
          const fitK = S.rec.fitK;
          A.chars = c0; delete G.REG.accounts.friend2; Object.assign(S, JSON.parse(keep)); G.refreshStats();
          return {ok, n: names.length, mine: names.filter(n => n.startsWith('내캐')).length, friend: names.includes('벗님2'), hpK, tgt: G.TB_DIFF.normal.tgt, ratio: +(dmgA2 / dmgMe).toFixed(2), rise, fitK}; }""")
        check(tb2['ok'] and tb2['mine'] == 3 and tb2['friend'] and abs(tb2['hpK'] - tb2['tgt']) < 1 and tb2['ratio'] == 3 and tb2['rise'] == 0 and (tb2['fitK'] or 0) > 0,
              f'타임 보스: 같은 계정의 다른 캐릭터도 뽑히고, 보스 체력은 모두의 실제 피해 합 × 목표 시간에서 시작해 싸우며 맞추고(막대는 거꾸로 안 참, 끝나면 기억), 공격은 맞는 캐릭터 체력에 비례 {tb2}')

        # 타임 보스 동료는 무작위 10명, 같은 직업은 나까지 3명(이 기기만 쓸 때도 같은 규칙, 3시간 창 동안은 같은 파티)
        tb3 = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S);
          const cls = ['musa', 'jagaek', 'sulsa', 'doin'], chars = [];
          for (let i = 0; i < 20; i++) chars.push({cid:'p' + i, name:'뽑' + i, cls:cls[i % 4], level:40, look:{}, armorG:1, weaponG:1, ally:{dps:10, maxHp:100, rd:80}});
          chars.push({cid:'px', name:'안싸움', cls:'musa', level:1, look:{}});
          G.REG.accounts.pickt = {salt:'x', hash:'p:x', t:1, chars};
          const a = G.tbOthers(), b = G.tbOthers(), n = {}; for (const o of a) n[o.cls] = (n[o.cls] || 0) + 1;
          delete G.REG.accounts.pickt; Object.assign(S, JSON.parse(keep));
          return {n:a.length, same:a.map(o => o.name).join() === b.map(o => o.name).join(), byCls:n, me:S.cls, none:a.some(o => o.name === '안싸움')}; }""")
        capOk = all(v <= (2 if k == tb3['me'] else 3) for k, v in tb3['byCls'].items())
        check(tb3['n'] == 10 and tb3['same'] and capOk and not tb3['none'], f'타임 보스: 무작위 10명·같은 직업은 나까지 3명·3시간 창 동안 같은 파티 {tb3}')
        # 타임 보스 하루 두 번(2026-11-19): 오전 9~12시·오후 18~21시 3시간 창, 창 id = 시작 시각
        tw = await page.evaluate("""() => { const G = window.__game, d0 = G.now(), out = [];
          const at = (h, m) => { const t = new Date(2031, 2, 14, h, m).getTime(); G.addTime(t - G.now()); const w = G.tbWindow(); return [w.open, w.slot, new Date(w.id).getHours(), new Date(w.next).getHours(), new Date(w.next).getDate(), w.boss.name, w.nextBoss.name]; };
          const r = {a:at(8, 59), b:at(9, 0), c:at(11, 59), d:at(12, 0), e:at(17, 59), f:at(18, 0), g:at(20, 59), h:at(21, 0), i:at(23, 30)};
          const dayA = (() => { G.addTime(new Date(2031, 2, 14, 10).getTime() - G.now()); const x = G.tbWindow().boss.name; G.addTime(new Date(2031, 2, 15, 10).getTime() - G.now()); return [x, G.tbWindow().boss.name]; })();
          G.addTime(d0 - G.now()); r.day = dayA; return r; }""")
        ok_w = (tw['a'][0] is False and tw['a'][2] == 18 and tw['a'][3] == 9 and tw['b'][:4] == [True, 0, 9, 18] and tw['c'][0] is True and tw['d'][0] is False and tw['d'][3] == 18
                and tw['e'][0] is False and tw['f'][:4] == [True, 1, 18, 9] and tw['g'][0] is True and tw['h'][0] is False and tw['h'][3] == 9 and tw['h'][4] == 15 and tw['i'][3] == 9 and tw['i'][4] == 15)
        check(ok_w and tw['day'][0] != tw['day'][1], f'타임 보스: 오전 9~12시·오후 18~21시 두 번 열리고(창 id = 시작 시각), 보스는 날마다 바뀐다 {tw}')
        tr = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          const wAM = new Date(2031, 3, 1, 9).getTime(), wPM = new Date(2031, 3, 1, 18).getTime(), out = {};
          S.world = 5; S.reb.n = 1; S.tb = {};
          const am = G.finishTimeBoss({win:true, info:{diff:'normal', w:wAM, bossName:'시험', party:1}});
          S.tb = {}; const pm = G.finishTimeBoss({win:true, info:{diff:'normal', w:wPM, bossName:'시험', party:1}});
          out.am = am.groups[0].items.map(x => x.n); out.pm = pm.groups[0].items.map(x => x.n);
          // 높은 난이도를 이기면 아래 난이도 보상도 함께, 이미 받은 것은 건너뜀
          S.tb = {}; const h = G.finishTimeBoss({win:true, info:{diff:'hell', w:wAM, bossName:'시험', party:1}});
          out.h = [h.diffs.join(), S.tb.normal === wAM, S.tb.hell === wAM, S.tb.deep === wAM];
          const again = G.finishTimeBoss({win:true, info:{diff:'normal', w:wAM, bossName:'시험', party:1}}); out.again = again.diffs.length + ':' + again.gold;
          S.tb = {}; const n1 = G.finishTimeBoss({win:true, info:{diff:'normal', w:wPM, bossName:'시험', party:1}}), n2 = G.finishTimeBoss({win:true, info:{diff:'hell', w:wPM, bossName:'시험', party:1}});
          out.nh = [n1.diffs.join(), n2.diffs.join(), n2.groups.length];
          S.tb = {}; const dp = G.finishTimeBoss({win:true, info:{diff:'deep', w:wAM, bossName:'시험', party:1}});
          out.deep = [dp.diffs.join(), dp.groups.length, dp.gold > h.gold];
          S.tb = {}; S.tb.hell = wAM; const d2 = G.finishTimeBoss({win:true, info:{diff:'deep', w:wAM, bossName:'시험', party:1}}); out.deep2 = d2.diffs.join();
          // 창이 바뀌면(예전 창 id가 저장에 남아 있어도) 새 창은 다시 받는다
          S.tb = {normal:123, hell:123, deep:123}; out.old = G.tbPending('deep', wPM).join();
          Object.assign(S, JSON.parse(keep)); G.refreshStats(); return out; }""")
        check(tr['am'] == ['장신구', '쇳가루·숫돌', '무기', '치장'] and tr['pm'] == ['갑옷', '신화', '고삐·변신', '넋·아바타'], f'타임 보스 보상: 오전은 앞 4종, 오후는 뒤 4종을 한꺼번에 {tr}')
        check(tr['h'] == ['normal,hell', True, True, False] and tr['again'] == '0:0' and tr['nh'] == ['normal', 'hell', 1] and tr['deep'][0] == 'normal,hell,deep' and tr['deep'][1] == 3 and tr['deep2'] == 'normal,deep' and tr['old'] == 'normal,hell,deep',
              f'타임 보스: 높은 난이도를 이기면 아래 난이도 보상도 함께(받은 건 건너뜀, 낮은 난이도를 먼저 깼으면 위 난이도분만 추가) {tr}')
        tx = await page.evaluate("""() => { const G = window.__game, N = 120000, SP = G.SOUL_P.tb, B = G.TB_BONUS, out = {};
          for (const d of ['normal', 'hell', 'deep']){
            const D = G.TB_DIFF[d], old = {ear:0, brace:0, myth:0, soul:0};   // 예전: 하루 여덟 번 각각 한 번씩 굴림 = 확률 합
            for (const r of G.TB_REW){ old.ear += D.drop.ear * (r.ak || 1); old.brace += D.drop.brace * (r.ak || 1); old.myth += D.drop.myth * (r.mk || 1); old.soul += SP * (r.sk || 1); }
            const sum = {ear:0, brace:0, myth:0, soulX:0};
            for (const h of [0, 1]) for (let i = 0; i < N; i++){ const R = G.tbRolls(d, h); for (const k in sum) sum[k] += R[k]; }
            for (const k in sum) sum[k] /= N;
            out[d] = {ear:+(sum.ear / (old.ear * B)).toFixed(3), brace:+(sum.brace / (old.brace * B)).toFixed(3), myth:+(sum.myth / (old.myth * B)).toFixed(3), soul:+((sum.soulX + SP * 8) / (old.soul * B)).toFixed(3)};
          } return out; }""")
        okx = all(abs(v - 1) < 0.05 for d in tx.values() for v in d.values())
        check(okx, f'타임 보스: 하루(오전+오후) 무작위 드랍 기대값 = 예전 하루 여덟 번 기대값 × 1.1 (비율 1±5%) {tx}')
        tp = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S), d0 = G.now();
          const cls = ['musa', 'jagaek', 'sulsa', 'doin'], chars = [];
          for (let i = 0; i < 20; i++) chars.push({cid:'q' + i, name:'창' + i, cls:cls[i % 4], level:40, look:{}, armorG:1, weaponG:1, ally:{dps:10, maxHp:100, rd:80}});
          G.REG.accounts.pickw = {salt:'x', hash:'p:x', t:1, chars};
          const w = G.tbWindow(); G.addTime(new Date(2031, 5, 3, 9, 10).getTime() - G.now());   // 오전 창 시작 10분 뒤
          const a = G.tbOthers().map(o => o.name).join(), id0 = G.tbWindow().id; G.addTime(2 * 3600e3);   // 두 시간 뒤(같은 창)
          const id1 = G.tbWindow().id, c = G.tbOthers().map(o => o.name).join(), op = G.tbWindow().open;
          delete G.REG.accounts.pickw; G.addTime(d0 - G.now()); Object.assign(S, JSON.parse(keep));
          return {same:a === c && a.length > 0, id:id0 === id1, op}; }""")
        check(tp['same'] and tp['id'] and tp['op'], f'타임 보스: 3시간 창 안에 들어온 캐릭터는 늘 같은 파티 후보(씨앗 = 창 id) {tp}')
        await page.click('#tab-raid'); await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '18_레이드_저승.png'))

        # 6-3) 전직·아바타·히든 퀘스트·천계(신과의 전쟁)
        jb = await page.evaluate("""() => { const G = window.__game; G.quiet = true; G.S.up.atk = 200; G.S.up.hp = 200; G.refreshStats();
          const before = G.S.job; const ok = G.startJobTrial(1); for (let i = 0; i < 3000 && G.raid; i++) G.update(0.05);
          return {before, ok, job: G.S.job, skill: G.S.skills.jobA, cape: G.S.av.cape}; }""")
        check(jb['ok'] and jb['job'] == 1 and jb['skill'] == 1 and jb['cape'].startswith('j_'), f'1차 전직 시험을 이기면 전직하고 전직 기술·망토를 받는다 {jb}')
        await page.click('#tab-grow'); await page.wait_for_timeout(200); await page.click('#gv-job'); await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '25_전직.png'))
        av = await page.evaluate("""() => { const G = window.__game; G.S.gems = 5000; const n0 = G.AVATARS.filter(a => G.S.av.own[a.k]).length;
          G.S.avPity = 1e6; /* 천장: 안 가진 옷·망토 중에서 뽑게(그냥 뽑으면 이미 가진 것이 나와 개수가 안 늘 수 있다) */ const r = G.openAvatarBox(); G.equipAvatar(r.a.k); return {got: !!r, n: G.AVATARS.filter(a => G.S.av.own[a.k]).length - n0, eq: G.S.av[r.a.type] === r.a.k}; }""")
        check(av['got'] and av['n'] == 1 and av['eq'], f'꾸미기 상자로 아바타를 얻고 입는다 {av}')
        await page.click('#tab-gear'); await page.wait_for_timeout(200); await page.click('#seg-av'); await page.wait_for_timeout(400)
        await page.screenshot(path=str(OUT / '26_아바타.png'))
        hq = await page.evaluate("""() => { const G = window.__game, S = G.S; S.best.l1 = 200; S.level = 200; S.quest.main = G.HELL_END_Q;
          const h0 = G.hiddenQuest(); G.claimHidden(); S.rec.raids += 10; G.claimHidden(); S.refine.armor.lv = 25; G.claimHidden();
          const ready = G.jobReady(2); G.grantJob(2); G.claimHidden(); return {shown: !!h0 && h0.hidden, hid: S.quest.hid, ready, job: S.job, saja: !!S.av.own.c_saja}; }""")
        check(hq['shown'] and hq['ready'] and hq['hid'] == 4 and hq['job'] == 2 and hq['saja'], f'저승을 마치면 히든 퀘스트가 나타나고, 다 하면 2차 전직을 한다 {hq}')
        await tab(page, 'quest'); await page.wait_for_timeout(300)
        hv = await page.evaluate("""() => { const G = window.__game, S = G.S; const ok1 = G.rebirthReady(); const r = G.doRebirth();
          const ok2 = G.rebirthReady(); return {ok1, world: S.world, reb: S.reb.n, again: ok2, cap: S.level}; }""")
        check(hv['ok1'] and hv['world'] == 2 and hv['reb'] == 2 and not hv['again'], f'두 번째 환생으로 천계에 오르고, 환생은 두 번까지다 {hv}')
        await skip_cut(page, 300)
        for i, st in enumerate([1, 46, 76]):
            await page.evaluate(f"() => window.__game.setStage({st})")
            await page.wait_for_timeout(1500)
            await (await page.query_selector('#scene')).screenshot(path=str(OUT / f'27_천계{i + 1}.png'))
        gr = await page.evaluate("""() => { const G = window.__game; G.S.level = 40; G.S.raid.tk = 3; const ok = G.startRaid(0); const name = G.raid && G.raid.info.bossName;
          for (let i = 0; i < 3000 && G.raid; i++) G.update(0.05); return {ok, name, first: !!G.S.raid.first.g0}; }""")
        check(gr['ok'] and gr['name'] == '전우치', f'천계 영웅 레이드(전우치)를 할 수 있다 {gr}')
        await page.click('#tab-raid'); await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '28_영웅레이드.png'))

        # 6-3b) 가로 화면: 메뉴를 누르면 장면을 덮는 페이지가 열리고, 같은 메뉴·✕로 닫힌다
        lay = await page.evaluate("""() => { const G = window.__game; G.closePage(); const r = document.querySelector('#cv').getBoundingClientRect();
          return {cw: r.width, vw: innerWidth, open: !document.querySelector('#page').hidden}; }""")
        await page.click('#tab-pet'); await page.wait_for_timeout(250)
        op = await page.evaluate("() => !document.querySelector('#page').hidden")
        await page.click('#tab-pet'); await page.wait_for_timeout(150)
        cl = await page.evaluate("() => document.querySelector('#page').hidden")
        check(lay['cw'] > lay['vw'] * 0.8 and not lay['open'] and op and cl, f'가로 화면: 장면이 화면을 가득 채우고, 메뉴 페이지가 열리고 닫힌다 {lay}')

        # 6-3c) 여정 지도: 오른쪽 위 지도 단추 → 세계·지역 그림·지금 위치(용사)·이야기 장, 땅을 누르면 정보
        await page.evaluate("() => window.__game.closePage()")
        await page.click('#mapBtn'); await page.wait_for_timeout(2200)
        try:   # 땅 그림은 하나씩 나중에 그려져서(컴퓨터가 바쁘면 2초로는 모자람) 다 그려질 때까지 기다린다
            await page.wait_for_function("() => { const c = [...document.querySelectorAll('canvas.th')]; return c.length > 0 && c.every(x => x.getContext('2d').getImageData(124, 74, 1, 1).data[3] > 0); }", timeout=20000)
        except Exception:
            pass
        jm = await page.evaluate("""() => { const G = window.__game, S = G.S, now = document.querySelector('.jm-node.s-now');
          const cvs = [...document.querySelectorAll('canvas.th')];
          return {title: document.querySelector('#pageTitle').textContent, nodes: document.querySelectorAll('.jm-node').length,
            now: now && now.getAttribute('aria-label'), world: G.WORLD_NAME ? '' : '', hero: !!document.querySelector('.jm-hero'),
            painted: cvs.filter(c => c.getContext('2d').getImageData(124, 74, 1, 1).data[3] > 0).length, cvs: cvs.length,
            tags: document.querySelectorAll('.jm-tags i').length, stage: S.stage}; }""")
        await page.screenshot(path=str(OUT / '6c_여정지도.png'))
        await page.click('.jm-node[data-n="16"]'); await page.wait_for_timeout(250)
        jinfo = await page.evaluate("() => document.querySelector('#jmInfo').textContent")
        # 2026-11-29 6부: 땅이 12개(0~11)가 되어 여정 지도 띠 11 → 12(버들골 띠), 땅 칸 52 → 55(버들골 지역 셋). 지도 코드는 그대로 맞다
        # 2026-11-30 6부: 독뫼산성이 들어와 땅이 13개(0~12) — 띠 12 → 13(독뫼산성 띠), 땅 칸 55 → 58(독뫼산성 지역 셋). 지도 코드는 그대로 맞다
        # 2026-11-30 6부: 눈벌이 들어와 땅이 14개(0~13) — 띠 13 → 14(눈벌 띠), 땅 칸 58 → 61(눈벌 지역 셋). 지도 코드는 그대로 맞다
        check(jm['title'] == '여정 지도' and jm['nodes'] == 61 and jm['now'] and jm['hero'] and jm['painted'] == jm['cvs'] and jm['tags'] >= 30
              and '천계' in jinfo and '구름 계단' in jinfo, f'여정 지도: 땅 61곳·지금 위치·이야기 장 표시, 땅을 누르면 정보 {jm} / {jinfo[:40]}')
        await page.click('#pageClose'); await page.wait_for_timeout(150)
        check(await page.evaluate("() => document.querySelector('#page').hidden"), '여정 지도를 ✕로 닫는다')

        # 6-3d) 반자동(기술은 직접)·보스 수동(눌러야 시작), 사냥터 몹 수·보스까지 처치 수
        md = await page.evaluate("""() => { const G = window.__game, S = G.S; G.closePage(); G.setStage(S.stage);
          const st0 = S.stage; G.setStage(1); G.ST.maxHp = 1e300; G.ST.atk = 1e300; G.hero.hp = 1e300;   // 이 점검 동안만 아주 세게
          S.mode = 'semi'; S.bossAuto = false; S.autoBoss = false; S.kills = G.FIELD.kills; G.hero.dead = false;
          for (const k in G.skillCd) G.skillCd[k] = 0; const k0 = S.rec.kills;
          for (let i = 0; i < 120; i++) G.update(0.05);
          const used = Object.values(G.skillCd).filter(v => v > 0).length, boss = G.bossActive, field = S.rec.kills - k0;
          document.querySelector('#bossBtn').click(); for (let i = 0; i < 5; i++) G.update(0.05);
          const pressed = G.bossActive;
          S.mode = 'auto'; S.bossAuto = true; S.autoBoss = true; G.refreshStats(); G.setStage(st0);
          return {used, boss, pressed, field, kills: G.FIELD.kills}; }""")
        check(md['used'] == 0 and not md['boss'] and md['pressed'] and md['kills'] == 25 and md['field'] >= 3,
              f'반자동이면 기술을 알아서 쓰지 않고, 보스 수동이면 [보스 도전]을 눌러야 보스가 나온다(6초 처치 수 field) {md}')

        # 6-4) 기술 직접 쓰기·자동/수동, 직업 특성, 조합 공방, 확률(재련·상자·펫 천장)
        await page.evaluate("() => { const G = window.__game; G.closePage(); G.setClass('musa'); G.S.level = 120; G.unlockSkills(); G.S.skSetMan = true; G.S.skSet = [0, 1, 2, 3, 4, 5]; G.skillCd.roar = 0; G.S.skManual = {}; G.hero.dead = false; G.hero.hp = G.ST.maxHp; }")
        await page.wait_for_timeout(300)
        await page.click('#skb-roar'); await page.wait_for_timeout(100)
        tap = await page.evaluate("() => ({cd: window.__game.skillCd.roar, buff: window.__game.hero.buffT})")
        check(tap['cd'] > 0 and tap['buff'] > 0, f'기술 칸을 누르면 그 기술을 바로 쓴다 {tap}')
        await page.dispatch_event('#skb-bolt', 'pointerdown'); await page.wait_for_timeout(700); await page.dispatch_event('#skb-bolt', 'pointerup')
        man = await page.evaluate("""() => { const G = window.__game; const m = !!G.S.skManual.bolt; G.skillCd.bolt = 0; for (let i = 0; i < 60; i++) G.update(0.05);
          const cls = document.querySelector('#skb-bolt').className; G.toggleSkAuto(1); return {m, cd: G.skillCd.bolt, cls, back: !G.S.skManual.bolt}; }""")
        check(man['m'] and man['cd'] == 0 and 'manual' in man['cls'] and man['back'], f'기술 칸을 길게 누르면 수동이 되고, 수동 기술은 저절로 쓰지 않는다 {man}')
        dn = await page.evaluate("""() => { const G = window.__game, S = G.S; G.setClass('doin'); S.level = 120; const rb = S.reb.n; S.reb.n = 0; G.unlockSkills();
          const before = G.skLv(5); S.reb.n = 1; G.unlockSkills(); const after = G.skLv(5); S.reb.n = rb; G.unlockSkills();
          const atk = [...Array(11).keys()].filter(i => G.skDef(i).atk).length; return {before, after, atk}; }""")
        check(dn['before'] == 0 and dn['after'] > 0 and dn['atk'] == 5, f'도인은 공격 기술이 다섯(도력 일격·팔괘진은 버프 겸 공격)이고, 하늘의 심판은 환생해야 열린다 {dn}')
        # 6-4a) 사냥 박자 / 레이드 박자(2026-11-14 기술 재사용 개편 1단계): 공격 기술은 사냥에서 짧게, 레이드(허수아비)에서는 예전 재사용 그대로
        bt = await page.evaluate("""() => { const G = window.__game, S = G.S; G.closePage(); G.setClass('musa'); S.level = 120; G.unlockSkills(); S.skSetMan = true; S.skSet = [0, 1, 2, 3, 4, 5]; S.skManual = {};
          G.hero.dead = false; G.hero.hp = G.ST.maxHp; G.hero.mp = G.MP_MAX; G.beat = null;
          const o = {cd:G.SKILLS.slice(0, 8).map(s => s.cd), hcd:[0, 1, 3, 4].map(i => G.skDef(i).hcd), roarH:G.skDef(2).hcd, markH:G.skDef(5).hcd};
          for (let i = 0; i < 3; i++) G.update(0.05);
          o.slots = [G.HUNT.slots, G.SK_SLOTS];
          o.field = G.huntBeat(); o.huntCd = G.skCdOf(0) / G.skCdOf(0, false); o.huntMp = G.skMp(0); o.raidMp0 = G.skMp(0, false);
          G.skillCd.spin = G.skCdOf(0) / 2; S.dummy.day = ''; S.dummy.n = 0; const pm = S.presetMode; S.presetMode = 'off';
          o.started = G.startDummy(); G.update(0.05);
          o.raidBeat = !G.huntBeat(); o.raidCd = G.skCdOf(0); o.spinLeft = +(G.skillCd.spin / G.skCdOf(0)).toFixed(2);
          o.roarSame = G.skCdOf(2, true) === G.skCdOf(2, false);
          for (let i = 0; i < 30 && G.mobs.some(m => m.spawnT > 0); i++) G.update(0.05);   // 허수아비가 다 나타난 뒤(나오는 중엔 기술이 안 맞음)
          G.skillCd.bolt = 0; G.hero.mp = 999; o.cast = G.castNow(1); o.boltCd = +G.skillCd.bolt.toFixed(3); o.boltRaid = +G.skCdOf(1, false).toFixed(3);
          if (G.raid) G.raid.time = 0.05; for (let i = 0; i < 40 && G.raid; i++) G.update(0.05); try { G.hideModal(); } catch (e) {}
          S.presetMode = pm; o.backHunt = G.huntBeat(); o.boltAfter = +(G.skillCd.bolt / G.skCdOf(1, true)).toFixed(2);
          return o; }""")
        check(bt['cd'] == [6, 10, 24, 20, 14, 28, 18, 32] and bt['hcd'] == [3, 4, 6, 5] and not bt['roarH'] and not bt['markH'],
              f'레이드 재사용은 예전 그대로(6·10·24·20·14·28·18·32초), 공격 기술만 사냥 재사용(3·4·6·5초)이 있고 버프·약점은 없다 {bt}')
        check(bt['slots'][0] == bt['slots'][1], f'사냥 박자 보정표(HUNT.w)는 전투 기술 {bt["slots"][0]}칸에서 잰 값 — SK_SLOTS가 {bt["slots"][1]}로 바뀌었으면 HUNT.w·bj를 다시 재고 HUNT.slots를 고칠 것')
        check(bt['field'] and abs(bt['huntCd'] - 0.5) < 1e-6 and bt['huntMp'] < bt['raidMp0'] and bt['started'] and bt['raidBeat'] and bt['roarSame'],
              f'사냥터에서는 사냥 박자(재사용·마나가 작음), 허수아비(레이드)에 들어가면 레이드 박자, 버프 기술은 박자와 관계없이 같다 {bt}')
        check(abs(bt['spinLeft'] - 0.5) < 0.05 and bt['cast'] and bt['boltCd'] == bt['boltRaid'] and bt['backHunt'] and 0 < bt['boltAfter'] <= 1,
              f'박자가 바뀌면 남은 재사용을 비율로 옮기고(절반 남음 → 절반), 레이드에서 쓴 기술은 레이드 재사용, 싸움이 끝나면 사냥 박자로 돌아온다 {bt}')
        sh = await page.evaluate("""() => { const G = window.__game; G.setClass('sulsa'); G.S.level = 120; G.unlockSkills(); G.skillCd.roar = 0; G.hero.dead = false; G.hero.hp = G.ST.maxHp; G.hero.mp = G.MP_MAX; G.castNow(2);
          return {shield: G.hero.shield / G.ST.maxHp}; }""")
        check(sh['shield'] >= 0.399, f'술사의 마력 보호막이 최대 체력의 40% 이상을 막는다 {sh}')
        await page.click('#tab-skill'); await page.wait_for_timeout(300)
        await page.screenshot(path=str(OUT / '29_기술_직업특성.png'))
        sktx = await page.evaluate("() => document.querySelector('#page') ? document.querySelector('#page').textContent : ''")   # 긴 설명은 「?」 말풍선으로 숨겨져 innerText에 안 나옴
        check('초마다 작게' in sktx and '레이드' in sktx and '두 가지 박자' in sktx, '[기술]에 공격 기술의 사냥·레이드 재사용이 따로 보인다')
        cf = await page.evaluate("""() => { const G = window.__game, S = G.S; const w0 = S.world; S.world = 0; G.setClass('jagaek'); G.refreshStats();   // 이승에서(뒤 땅에서는 이승 조합식이 '계승 조합'이라 확정)
          S.best.s0 = Math.max(S.best.s0, 60); const mk = 'm' + S.world; S.mat[mk] = 200; S.gems = 5000; S.gear.weapon.count[4] += 3; S.gear.weapon.count[8] += 4; S.gear.armor.count[4] += 3;
          const a0 = G.ST.atk, best = G.ENGR_BEST.jagaek.w;
          G.pickEngr('w', best); const t1 = G.craft('w') === true;
          G.craftLuck = 0.0001; const f = G.craft('w'); const fails = S.craft.w.f, mat1 = S.mat[mk];
          G.craftLuck = null; S.craft.w.f = 5; const ok = G.craft('w') === true;
          G.pickEngr('a', G.ENGR_BEST.jagaek.a); G.pickEngr('n', G.ENGR_BEST.jagaek.n); G.craft('a'); G.craft('n');
          G.refreshStats(); const out = {t1, f, fails, mat1, ok, t: S.craft.w.t, best, up: G.ST.atk / a0, harm: G.harmonyOn()}; S.world = w0; G.refreshStats(); return out; }""")
        check(cf['t1'] and cf['f'] == 'fail' and cf['fails'] == 1 and cf['mat1'] == 150 and cf['ok'] and cf['t'] == 2 and cf['up'] > 1.2 and cf['harm'] and cf['best'] == 'vital',   # 9-5: 자객 최적 무기 각인 사냥 → 급소
              f'조합 공방: 실패하면 재료 절반만 잃고, 천장이면 확정 성공, 자객 최적 각인 셋이면 조화가 켜진다 {cf}')
        await page.click('#tab-gear'); await page.wait_for_timeout(200); await page.click('#seg-craft'); await page.wait_for_timeout(400)
        await page.screenshot(path=str(OUT / '30_조합공방.png'))
        pr = await page.evaluate("""() => { const G = window.__game, S = G.S; S.gold = 1e15; S.gems = 1e5;
          S.dust = 1e6; S.refine.weapon.lv = 16; S.refine.weapon.drops = 2; const r1 = G.refineTry('weapon');
          S.avPity = G.AV_PITY - 1; const box = G.openAvatarBox();
          S.petPity = 59; const pets = G.petSummon(1);
          return {chance: r1.ok && r1.sure && S.refine.weapon.lv === 17, box: !!(box && box.pity && box.isNew && box.a.type !== 'pet'), pet: G.PETS[pets[0].i].g}; }""")
        check(pr['chance'] and pr['box'] and pr['pet'] >= 3, f'확률 보정: 두 번 떨어진 뒤 재련은 반드시 성공, 꾸미기 상자·펫 소환 천장 {pr}')

        # 6-4b) 재련 한도: 방어구는 이승 +15 → 저승 +22 → 천계 +25, 무기는 이승에서 +25
        rc = await page.evaluate("""() => { const G = window.__game, S = G.S, w0 = S.world, out = {};
          for (const w of [0, 1, 2]){ S.world = w; out['a' + w] = G.refineCap('armor'); out['w' + w] = G.refineCap('weapon'); }
          S.world = 0; const lv = S.refine.armor.lv; S.refine.armor.lv = 15; S.gold = 1e300; S.dust = 1e6; const blocked = G.refineTry('armor') === null;
          S.refine.armor.lv = lv; S.world = w0; G.refreshStats(); return Object.assign(out, {blocked}); }""")
        check(rc['w0'] == 25 and rc['a0'] == 15 and rc['a1'] == 22 and rc['a2'] == 25 and rc['blocked'],
              f'재련 한도: 무기는 이승에서 +25, 방어구는 이승 +15·저승 +22·천계 +25 {rc}')

        # 6-4c) 오프라인 보상: 온라인 스킬 자동 처치 속도로 계산, 경험치 1.25배·엽전 0.85배, 오프라인 누적 24시간마다 신화 3%
        of = await page.evaluate("""() => { const G = window.__game, S = G.S, w0 = S.world, st0 = S.stage; G.quiet = true;
          S.world = 0; G.setStage(5); S.mode = 'auto'; S.off.kps = 0; G.offHunt.t = 0; G.offHunt.k = 0;
          for (let i = 0; i < 1300; i++) G.update(0.05);
          const kps = S.off.kps;
          S.off.kps = 1.5; S.off.acc = 23.5 * 3600; G.offLuck = 100; const ba = S.bossAuto; S.bossAuto = false;
          const r = G.offlineReward(3600); S.bossAuto = ba; G.offLuck = null; G.closePage && 0;
          const acc = S.off.acc; S.world = w0; G.setStage(st0); G.refreshStats(); G.quiet = false;
          return {kps, kills: r.kills, gold: r.gold, gems: r.gems, exp: r.exp, myths: r.myths.length, acc}; }""")
        await page.evaluate("() => { const b = document.querySelector('#modal-btn-0'); if (b) b.click(); }")
        check(of['kps'] > 0.2 and of['kills'] == 5400 and of['gems'] > 0 and of['gold'] > 0 and of['myths'] == 1 and abs(of['acc'] - 1800) < 1,
              f'오프라인 보상: 잰 처치 속도로 마리 수를 셈하고 보석도 나오며, 오프라인 누적 24시간에 신화 보물을 굴린다 {of}')

        # 6-4d) 오프라인 보스 자동 도전: 이기면 다음 단계, 한 단계에서 5번 지면 그 사냥터에서 사냥
        ob = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.world = 0; G.setStage(5); S.maxStage = Math.max(S.maxStage, 5); S.kills = 0; S.bossAuto = true; S.off.kps = 2; S.rec.rdpsK = 1e6; G.refreshStats();
          const x5 = G.offBossOdds(5);
          G.offBossLuck = 0; const a = G.offlineReward(3600); const stA = S.stage, autoA = S.autoBoss;
          document.querySelector('#modal-btn-0') && document.querySelector('#modal-btn-0').click();
          G.setStage(5); S.kills = 0; G.offBossLuck = 1e9; const b = G.offlineReward(1800);
          document.querySelector('#modal-btn-0') && document.querySelector('#modal-btn-0').click();
          G.offBossLuck = null;
          const out = {x5:+x5.x.toFixed(2), p5:x5.p, failA:a.boss.fail, stuckA:a.boss.stuck, stA, autoA, killsA:a.kills, winB:b.boss.win, stB:b.stage, endB:b.boss.end};
          Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.refreshStats(); G.quiet = false; return out; }""")
        check(ob['failA'] == 5 and ob['stuckA'] == 5 and ob['stA'] == 5 and not ob['autoA'] and 6000 < ob['killsA'] <= 7200
              and ob['p5'] > 0 and ob['winB'] >= 3 and ob['stB'] == 5 + ob['winB'],
              f'오프라인 보스: 5번 지면 그 사냥터에서 사냥(단계 그대로), 이기면 다음 단계로 올라간다 {ob}')

        # 6-4e) 장별 치장: 천계 17장부터 몹에게서, 지나온 장 것만, 줄 수 = 등급, 1~2줄로 다 채워도 3.5단계·전설로 10단계, 더 좋으면 바로 낌, 저장 다듬기
        sk = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          const qi = ch => G.MAIN_Q.findIndex(q => q.ch === ch), out = {};
          S.skin = {eq:{}, inv:[], seq:0, found:{}}; G.refreshStats();
          S.quest.main = qi(12); out.closed = !G.skinOpen();
          S.world = 2; S.quest.main = qi(20); G.refreshStats(); const a0 = G.ST.maxHp; let bad = 0; const chs = new Set();
          for (let i = 0; i < 300; i++){ const it = G.skinDrop(null, true).it; chs.add(it.c);
            if (it.c > 20 || it.g > 1 || it.l.length !== G.SK_GRADES[it.g].n || new Set(it.l.map(l => l[0])).size !== it.l.length || it.l[0][0] !== G.SK_PARTS.find(P => P.k === G.SKC[it.c].p).stat) bad++; }
          out.bad = bad; out.maxCh = Math.max(...chs); out.eq = Object.keys(S.skin.eq).length; out.hpUp = G.ST.maxHp > a0;
          out.better = Object.values(S.skin.eq).every(e => S.skin.inv.filter(x => G.SKC[x.c].p === G.SKC[e.c].p).every(x => G.skVal(x) <= G.skVal(e) + 1e-9));   // 9-5: 견주는 값이 skSE → skVal(맞는 능력 줄을 더 침)
          const fill = g => { for (const P of G.SK_PARTS){ const sk = G.SK_LIST.find(x => x.p === P.k); S.skin.eq[P.k] = {id:900, c:sk.c, g, l:G.skMake(sk, g).l.map(([t]) => [t, G.SK_GRADES[g].se])}; } G.refreshStats(); return +G.skinSum().se.toFixed(2); };
          out.low = fill(1); out.top = fill(4);
          const gc = ch => { S.quest.main = qi(ch); const n = [0, 0, 0, 0, 0]; for (let i = 0; i < 1500; i++) n[G.skinDrop(null, true).it.g]++; return n; };
          const g30 = gc(30), g33 = gc(33), g42 = gc(42); out.g4line = [g30[3] + g30[4], g33[3], g33[4], g42[4]];
          const d = JSON.parse(JSON.stringify(S)); d.skin.eq.guard = {id:5, c:20, g:0, l:[['atk', 9]]}; d.skin.inv = [{id:6, c:999, g:0, l:[['atk', 0.1]]}];   // 2026-11-30: 예전엔 c:99를 「없는 장 번호」로 썼는데 99장 치장이 생겨 진짜 번호가 되었다 → 999로
          const m = G.mergeState(d); out.clean = [m.skin.eq.guard ? 'kept' : 'dropped', m.skin.inv.length];
          S.quest.main = qi(20); S.off.kps = 3; S.bossAuto = false; G.skLuck = null; const o = G.offlineReward(3600); out.offSk = o.skins;
          document.querySelector('#modal-btn-0') && document.querySelector('#modal-btn-0').click();
          Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.refreshStats(); G.quiet = false; return out; }""")
        check(sk['closed'] and sk['bad'] == 0 and sk['maxCh'] == 20 and sk['eq'] >= 4 and sk['hpUp'] and sk['better'] and sk['low'] <= 3.5 and 9.5 <= sk['top'] <= 10
              and sk['g4line'][0] == 0 and sk['g4line'][1] > 0 and sk['g4line'][2] == 0 and sk['g4line'][3] > 0 and sk['clean'] == ['dropped', 0] and sk['offSk'] >= 3,
              f'장별 치장: 17장부터·지나온 장 것만·줄 수=등급, 1~2줄로 다 채워도 3.5단계 이하·전설은 10단계, 4줄은 2부 후반·전설은 3부 중반부터, 오프라인에도 나온다 {sk}')

        # 6-4f) 주간 퀘스트: 월요일에 새로 시작, 일을 하면 세고, 받으면 보석(세계 배율)·덤, 모두 끝내면 큰 상자
        wk = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.world = 2; S.week = {key:'', wp:{}, wgot:[], wall:false}; G.weekCheck(); const key = S.week.key, d = new Date(G.now());
          const mon = new Date(key.split('-')[0], key.split('-')[1] - 1, key.split('-')[2]).getDay();
          G.ev('kill', 10); G.ev('gsummon', 3); G.ev('psummon', 2); const counted = [S.week.wp.kill, S.week.wp.summon];
          const g0 = S.gems, sh0 = S.mythShard || 0; for (const W of G.WEEKLY) S.week.wp[W.key] = W.goal;
          const early = G.claimWeekAll(); let n = 0; for (const W of G.WEEKLY) if (G.claimWeek(W.key)) n++;
          const gemsW = S.gems - g0, again = G.claimWeek('kill');
          S.quest.main = G.MAIN_Q.findIndex(q => q.ch === 30); S.skin = {eq:{}, inv:[], seq:0, found:{}}; G.skGrade = null;
          S.gems = 0; const box = G.claimWeekAll(), gemsAll = S.gems, shard = (S.mythShard || 0) - sh0;
          const sks = Object.values(S.skin.eq).concat(S.skin.inv), skN = sks.length, skG = Math.min(...sks.map(x => x.g));
          G.addTime(8 * 86400 * 1000); G.weekCheck(); const reset = S.week.key !== key && !S.week.wall && !S.week.wgot.length;
          Object.assign(S, JSON.parse(keep)); G.refreshStats(); G.quiet = false;
          return {mon, counted, early, n, gemsW, again, box: box && box.length, gemsAll, shard, reset, skN, skG}; }""")
        check(wk['mon'] == 1 and wk['counted'] == [10, 5] and wk['early'] is None and wk['n'] == 8 and wk['gemsW'] == 3500 * 2 and not wk['again']
              and wk['box'] >= 3 and 6000 <= wk['gemsAll'] <= 6030 and wk['shard'] >= 30 + 6 + 12 + 5 + 6 and wk['reset'] and wk['skN'] == 1 and wk['skG'] >= 1,
              f'주간 퀘스트: 월요일 시작·일을 세고·보석(천계 2배)·덤·큰 상자(보석·신화 조각·꾸미기 상자·치장)·다음 주에 새로 {wk}')

        # 6-4g) 1일 보스: 요일마다 보스·치장 부위, 이기면 그 부위 치장(모든 등급), 일요일은 전설만(낮은 확률), 참가만 해도 하루 한 번 보석·엽전
        db = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.skin = {eq:{}, inv:[], seq:0, found:{}}; S.dboss = {day:'', n:0, paid:false, won:false}; S.up.atk = Math.max(S.up.atk, 150); G.refreshStats();
          const day = G.dbDay(), part = G.dbPart(), g0 = S.gems;
          // 지면: 참가 보상만
          G.dbCheck(); S.dboss.n = 1; const lose = G.finishDBoss({win:false}); const gemsLose = S.gems - g0; const lose2 = G.finishDBoss({win:false});
          // 이기면: 그날 부위 치장(일요일이 아니면 늘 하나)
          G.dbForce = true; const ok = G.startDBoss(); const B = G.raid && G.raid.boss; if (B){ G.raid.info.fit = null; B.hp = 1; } for (let i = 0; i < 400 && G.raid; i++) G.update(0.05);
          const got = S.skin.inv.concat(Object.values(S.skin.eq)), parts = got.map(it => G.SKC[it.c].p);
          // 여러 날 흉내: 월~토는 그 부위, 일요일은 전설만
          const grades = [0, 0, 0, 0, 0], partOk = [];
          for (let k = 0; k < 300; k++){ const r = G.skinDropPart('belt', [0, 1, 2, 3, 4][k % 5]); grades[r.it.g]++; partOk.push(G.SKC[r.it.c].p === 'belt'); }
          const sunAll = G.skinDropPart('all', 4).it.g;
          Object.assign(S, JSON.parse(keep)); G.refreshStats(); G.quiet = false;
          return {day, part, loseOut: lose.out.length, gemsLose: gemsLose > 0, lose2: lose2.out.length, ok, won: S.dboss ? true : false, got: got.length, parts, sun: day === 0, allGrades: grades.every(n => n > 0), partOk: partOk.every(Boolean), sunAll}; }""")
        check(db['loseOut'] == 3 and db['gemsLose'] and db['lose2'] == 0 and db['ok'] and (db['sun'] or (db['got'] == 1 and db['parts'][0] == db['part'])) and db['allGrades'] and db['partOk'] and db['sunAll'] == 4,
              f'1일 보스: 참가 보상(하루 한 번)·이기면 오늘 부위 치장·모든 등급·일요일은 전설 {db}')

        # 6-4g2) 타임 보스·1일 보스 손맛: 공격은 방어 빼고 최대 체력의 %, 되받기는 기본 피해 FIT.ctr초 몫(기본 피해로는 안 셈), 막대는 거꾸로 안 참
        fh = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          if (G.raid){ G.raid.time = 0; for (let i = 0; i < 100 && G.raid; i++) G.update(0.05); }
          S.dboss = {day:'', n:0, paid:false, won:false}; S.buff.def = 600; G.refreshStats(); G.dbCheck();
          G.dbForce = true; const ok = G.startDBoss(), R = G.raid, B = R.boss; let rise = 0, last = 1;
          for (let i = 0; i < 200 && G.raid; i++){ G.update(0.05); const f = B.hp / B.maxHp; if (f > last + 1e-6) rise++; last = f; }
          const norm = +(G.bossHit(B, G.hero) * G.takenK() / G.ST.maxHp).toFixed(3), pct = B.tbPct.hit, dk = +G.takenK().toFixed(2);
          const base0 = R.info.fit.base, done0 = R.tbDone, rate = G.fitRate();
          B.pat = B.pat || {stg:100, cd:9, tel:null, grogT:0, n:0, wipes:[]}; B.pat.grogT = 0; B.pat.tel = {kind:'counter', t:0, T:1.1, auto:{ok:false}}; G.counterOk(B, true);
          const ctr = +((R.tbDone - done0) / rate).toFixed(2), baseD = R.info.fit.base - base0;
          R.time = 0; for (let i = 0; i < 100 && G.raid; i++) G.update(0.05);
          Object.assign(S, JSON.parse(keep)); G.refreshStats(); G.quiet = false;
          return {ok, rise, norm, pct, dk, ctr, want: G.FIT.ctr, baseD}; }""")
        check(fh['ok'] and fh['rise'] == 0 and abs(fh['norm'] - fh['pct'] * 0.8) < 0.002 and fh['dk'] < 1 and fh['ctr'] >= fh['want'] * 0.9 and fh['baseD'] == 0,
              f'1일·타임 보스: 방어가 높아도 맞으면 최대 체력의 같은 %(레이드 맞는 피해 0.8배), 되받기는 기본 피해 몇 초 몫을 한 번에(기본 피해로는 안 셈), 막대는 거꾸로 안 참 {fh}')

        # 6-4g3) 남이 보낸 값 막기(constructor 같은 이름·큰 등급·HTML 이름) + 자정을 넘긴 1일 보스는 시작한 날 것으로
        gd = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          const bad = [G.mkClean({t:'skin', c:'constructor', g:0, l:[['atk', 0.3]]}), G.mkClean({t:'stack', k:'constructor', n:1}), G.mkClean({t:'acc', k:'__proto__', g:0, p:1}), G.mkClean({t:'skin', c:17, g:0, l:[['toString', 0.3]]})];
          const a = G.tbFromSummary('<!--x', {cls:'constructor', armorG:99, weaponG:-7, ally:{dps:5, maxHp:9, rd:'x'}}, false);
          if (G.raid){ G.raid.time = 0; for (let i = 0; i < 100 && G.raid; i++) G.update(0.05); }
          S.skin = {eq:{}, inv:[], seq:0, found:{}}; S.dboss = {day:'', n:0, paid:false, won:false}; G.dbCheck(); G.dbLuck = 100;
          G.dbForce = true; const ok = G.startDBoss(), R = G.raid; R.info.day = '1999-1-1'; R.info.paid0 = false; const g0 = S.gems;
          R.info.fit = null; R.boss.hp = 1; for (let i = 0; i < 400 && G.raid; i++) G.update(0.05);
          const today = {n:S.dboss.n, paid:S.dboss.paid, won:S.dboss.won}, gems = S.gems > g0, skins = Object.values(S.skin.eq).concat(S.skin.inv).length;
          G.dbLuck = null; Object.assign(S, JSON.parse(keep)); G.refreshStats(); G.quiet = false;
          return {bad: bad.every(x => x === null), cls: a.cls, ag: a.armorG, wg: a.weaponG, rd: a.rd, ok, today, gems, skins}; }""")
        check(gd['bad'] and gd['cls'] == 'musa' and gd['ag'] == -1 and gd['wg'] == -1 and gd['rd'] == 0 and gd['ok'] and gd['today'] == {'n': 1, 'paid': False, 'won': False} and gd['gems'] and gd['skins'] == 1,
              f'남이 보낸 이상한 값(constructor 이름·큰 등급)은 버리고, 자정을 넘긴 1일 보스는 시작한 날 것으로(새 날 도전·보상은 그대로) {gd}')

        # 6-4h) 화면 방향 고르기: 휴대폰을 돌리지 않고 가로·세로를 바꾸고(잠글 수 없으면 화면을 돌려 보여 줌), 돌린 동안에도 누른 칸이 맞는다
        await page.evaluate("() => { const G = window.__game; G.closePage && G.closePage(); const m = document.querySelector('#modal'); if (m && !m.hidden){ const b = document.querySelector('#modal-btn-0'); if (b) b.click(); } G.hero.dead = false; }")
        await page.wait_for_timeout(200)
        await page.evaluate("() => { window.__samhanForceRot = true; }")   # 손가락 기기인 척(컴퓨터에서는 화면을 안 돌림)
        land0 = await page.evaluate("() => !document.body.classList.contains('portrait')")
        await page.evaluate("(m) => window.__game.setOrient(m, true)", 'port' if land0 else 'land')
        await page.wait_for_timeout(400)
        # 자동 사냥 중 용사가 걸으면 화면(카메라)도 따라 움직여서, 눌러 볼 칸을 정한 뒤 클릭하는 사이 어긋난다(옆 칸이 눌림) → 용사를 세워 두고 카메라가 멎은 뒤에 잰다
        await page.evaluate("() => { const G = window.__game; G.S.mode = 'semi'; G.hero.holdT = 99; G.hero.target = null; G.hero.goal = null; for (const m of G.mobs) if (!m.raid) m.dead = true; window.__camK = ''; }")
        try:
            await page.wait_for_function("() => { const G = window.__game, k = [G.camX, G.camY].join(); const ok = window.__camK === k && !G.hero.moving; window.__camK = k; return ok; }", polling=250, timeout=10000)
        except Exception:
            pass
        orr = await page.evaluate("""() => { const G = window.__game, h = G.hero; for (const m of G.mobs) if (!m.raid) m.dead = true; h.target = null; const tx = Math.max(1, Math.min(26, h.tx + 2)), ty = h.ty, cv = document.querySelector('#cv'), rc = cv.getBoundingClientRect();
          const xr = (G.isoX(tx, ty) - G.camX) * G.scale + 2, yr = (G.isoY(tx, ty) - G.camY) * G.scale + 2;
          const pt = G.rotDeg === 90 ? [rc.right - yr, rc.top + xr] : G.rotDeg === -90 ? [rc.left + yr, rc.bottom - xr] : [rc.left + xr, rc.top + yr];
          const el = document.elementFromPoint(pt[0], pt[1]);
          return {rot: G.rotDeg, portrait: document.body.classList.contains('portrait'), tx, ty, pt, el: el ? el.id || el.className : '', cut: !!G.cut, raid: !!G.raid, mk: !!G.market, dead: h.dead}; }""")
        await page.mouse.click(orr['pt'][0], orr['pt'][1]); await page.wait_for_timeout(100)
        goal = await page.evaluate("() => { const h = window.__game.hero, g = h.goal; return g ? [g[0], g[1]] : h.target ? 'target:' + h.target.name : null; }")
        await page.screenshot(path=str(OUT / '35_화면돌리기.png'))
        await page.evaluate("() => { window.__game.S.mode = 'auto'; window.__game.hero.holdT = 0; window.__game.setOrient('auto', true); }"); await page.wait_for_timeout(300)
        back = await page.evaluate("() => ({rot: window.__game.rotDeg, land: !document.body.classList.contains('portrait'), mode: window.__game.orientMode})")
        check(orr['rot'] in (90, -90) and orr['portrait'] == land0 and goal == [orr['tx'], orr['ty']] and back['rot'] == 0 and back['land'] == land0 and back['mode'] == 'auto',
              f'화면 방향: 게임 안에서 가로·세로를 바꾸고(화면을 돌려 보여 줌), 돌린 동안에도 누른 칸이 맞고, 자동으로 되돌린다 {orr} {goal} {back}')

        await page.evaluate("() => { window.__samhanForceRot = false; }")
        dsk = await page.evaluate("() => { const G = window.__game; G.setOrient('land', true); G.setOrient('port', true); const r = {rot: G.rotDeg, btn: getComputedStyle(document.querySelector('#orientBtn')).display}; G.setOrient('auto', true); return r; }")
        await page.wait_for_timeout(300)
        check(dsk['rot'] == 0, f'컴퓨터(마우스) 화면에서는 가로·세로를 골라도 화면을 돌리지 않는다 {dsk}')

        # 6-4i) 변신(보스 싸움·레이드에서 한 판에 한 번, 30초, 일반 몹 사냥 중엔 못 씀, 효과는 단계 값, 사신은 부상부터 약하게)
        #       기술 최대 레벨(전직)·전투 기술 6칸·연계(콤보)·초각성(실제 보스 피해 몇 초 몫)
        nf = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true; G.noFork = true;
          if (G.raid){ G.raid.time = 0; for (let i = 0; i < 100 && G.raid; i++) G.update(0.05); }
          G.setClass('musa'); S.world = 1; S.form.own.cheong = true; S.form.own.tengu = true; S.form.eq = 'cheong'; S.form.manual = true; G.refreshStats(); G.hero.dead = false; G.hero.hp = G.ST.maxHp;
          const noHunt = !G.startForm(true), a0 = G.ST.atk;
          G.gateOff = true; G.PAT.off = true; S.kills = G.FIELD.kills; S.autoBoss = false; G.startBoss(); const B = G.bossRef; B.hp = B.maxHp = 1e300; B.atk = 0;
          const ok1 = G.startForm(true), a1 = G.ST.atk, again = G.startForm(true);
          for (let i = 0; i < 400; i++) G.update(0.05);
          const still = G.bossActive && G.formT > 0 && G.formT < 15;
          for (let i = 0; i < 400 && G.bossActive; i++) G.update(0.05); for (let i = 0; i < 3; i++) G.update(0.05);
          const ended = G.formT <= 0 && G.ST.atk === a0, again2 = G.startForm(true);
          // 다음 판(자동)이면 시작하자마자 변신
          if (G.bossActive){ B.hp = 0.0001; for (let i = 0; i < 60 && G.bossActive; i++) G.update(0.05); }
          S.form.manual = false; G.hero.dead = false; G.hero.hp = G.ST.maxHp; S.kills = G.FIELD.kills; G.startBoss(); const B2 = G.bossRef; if (B2){ B2.hp = B2.maxHp = 1e300; B2.atk = 0; } for (let i = 0; i < 40; i++) G.update(0.05);
          const autoOn = G.formT > 0; if (G.bossActive && B2){ B2.hp = 0.0001; for (let i = 0; i < 60 && G.bossActive; i++) G.update(0.05); }
          for (let i = 0; i < 3; i++) G.update(0.05); const endAfter = G.formT <= 0;
          // 단계 값: 청룡은 1부(저승) 공격력 ×1.24^1.5, 부상에서는 사신이 60%로
          const res = G.gearRes(), fx1 = G.formFx(G.FM.cheong).atk; S.world = 3; const fx3 = G.formFx(G.FM.cheong).atk, tg3 = G.formFx(G.FM.tengu).atk; S.world = 1;
          // 기술: 최대 레벨·6칸·연계
          S.job = 1; S.level = 100; const cap1 = G.skCap(0); S.job = 3; S.level = 200; S.world = 3; const cap3 = G.skCap(0); S.world = 1; S.job = 1; S.level = 120;
          S.skills.spin = 30; const lvEff = G.skLv(0); S.skills.spin = 5;
          G.unlockSkills(); S.skSetMan = false; S.skSet = []; G.skSetFix(); const set = S.skSet.slice();
          const t1 = G.skToggle(set[0]), full = S.skSet.length; for (let i = 0; i < 10; i++) G.update(0.05); const stay = !S.skSet.includes(set[0]) && S.skSet.length === full;   // 뺀 기술이 다시 끼워지지 않음(버그)
          G.skToggle(set[0]); const back = S.skSet.includes(set[0]);
          S.skOff = []; G.skSetFix(); for (const k in G.skillCd) G.skillCd[k] = 0; G.hero.dead = false;
          const ps = G.pickSet('jumong'), psOn = S.setPick === 'jumong'; G.pickSet(''); const psOff = S.setPick === '';
          G.hero.dead = false; S.mode = 'semi'; S.kills = G.FIELD.kills; G.startBoss(); const B3 = G.bossRef; if (B3){ B3.hp = B3.maxHp = 1e300; B3.atk = 0; } for (let i = 0; i < 30; i++) G.update(0.05); for (const k in G.skillCd) G.skillCd[k] = 0;
          G.comboLuck = 10; const c0 = S.rec.combos || 0, k0 = G.castNow(2), k1 = G.castNow(3), combo = (S.rec.combos || 0) - c0, cm = G.comboMul(); G.comboLuck = null;
          if (G.bossActive && B3){ B3.hp = 0.0001; for (let i = 0; i < 60 && G.bossActive; i++) G.update(0.05); }
          const out = {noHunt, ok1, up: +(a1 / a0).toFixed(3), again, ended, still, again2, autoOn, endAfter, fx1: +fx1.toFixed(3), fx3: +fx3.toFixed(3), tg3: +tg3.toFixed(3), res, cap1, cap3, lvEff, set, t1, full, stay, back, psOn, psOff, combo, cm: +cm.toFixed(2), k0, k1};
          G.PAT.off = false; Object.assign(S, JSON.parse(keep)); G.refreshStats(); G.quiet = false; return out; }""")
        check(nf['noHunt'] and nf['ok1'] and nf['up'] > 1.3 and not nf['again'] and nf['ended'] and nf['still'] and not nf['again2'] and nf['autoOn'] and nf['endAfter']
              and abs(nf['fx1'] - 1.24 ** (1.5 * nf['res'])) < 0.01 and abs(nf['fx3'] - 1.0709 ** (1.5 * 0.6 * nf['res'])) < 0.005 and nf['tg3'] > nf['fx3']
              and nf['cap1'] == 15 and nf['cap3'] == 25 and nf['lvEff'] == 15 and len(nf['set']) >= 6 and nf['t1'] and nf['full'] == len(nf['set']) - 1 and nf['stay'] and nf['back'] and nf['psOn'] and nf['psOff'] and nf['combo'] >= 1 and nf['cm'] == 1.12 and nf['k0'] and nf['k1'],
              f'변신: 사냥 중엔 못 쓰고 보스 싸움에서 한 번만 30초(자동이면 시작하자마자)·단계 값(부상에선 사신 60%)·기술 최대 레벨(1차 15·3차 25)·익힌 기술 전부 쓰기·[빼기]가 유지됨·세트 고르기·연계 {nf}')
        aw = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          if (G.raid){ G.raid.time = 0; for (let i = 0; i < 100 && G.raid; i++) G.update(0.05); }
          S.awaken = true; S.level = 60; S.raid.tk = 3; S.rec.rdpsK = 50; G.refreshStats(); const ok = G.startRaid(0), R = G.raid, B = R.boss; B.hp = B.maxHp = 1e300;
          const d0 = R.tbDone || 0, m0 = S.rec.maxHit || 0; let dmg = 0; const h0 = B.hp;
          G.castAwaken(); for (let i = 0; i < 20; i++) G.update(0.05);
          const want = G.realDps() * G.AWAKEN_SEC, used = R.awk.used; R.time = 0; for (let i = 0; i < 100 && G.raid; i++) G.update(0.05);
          Object.assign(S, JSON.parse(keep)); G.refreshStats(); G.quiet = false; return {ok, used, want: want > 0}; }""")
        check(aw['ok'] and aw['used'] and aw['want'], f'초각성은 한 싸움에 한 번, 내 실제 보스 피해 몇 초 몫으로 {aw}')

        # 6-4j) 2026-11 (41): 도인 공격 기술 다섯·파티 버프·마나·추천 조합·전멸기·강림 레이드·1일 보스 열림
        nw = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S), was = [G.PAT.off, G.gateOff]; G.quiet = true; G.PAT.off = true; G.gateOff = true;
          if (G.raid){ G.raid.time = 0; for (let i = 0; i < 100 && G.raid; i++) G.update(0.05); }
          const out = {};
          G.setClass('doin'); out.doinAtk = [...Array(11).keys()].filter(i => G.skDef(i).atk).map(i => G.skDef(i).kind);
          G.setClass('musa'); S.level = 60; S.job = 1; G.unlockSkills(); G.refreshStats();
          out.party = G.skLv(10) > 0;
          // 추천 조합: 레이드를 시작하면 파티 버프가 든 조합, 끝나면 원래대로
          S.skSetMan = false; S.skSet = []; G.skSetFix(); const before = S.skSet.slice();
          S.raid.tk = 3; S.inv.potion = 0; S.inv.elixir = 0; S.myth.elixir = 0; S.petEq.sup = -1; const ok = G.startRaid(0), R = G.raid, B = R.boss;
          out.preset = (G.skPreset || []).slice(); out.presetHasParty = out.preset.includes(10); out.bar = G.curSet().includes(10);
          // 파티 버프: 동료가 걸어 주면 내 공격력이 오르고, 내 것도 건다
          const a0 = G.ST.atk * G.atkBuffX(); G.partyBuff('doin', 10, R.allies[0]); out.pbAtk = +(G.ST.atk * G.atkBuffX() / a0).toFixed(3); out.pbOn = G.pbT.doin > 0;
          // 마나: 기술을 쓰면 줄고, 모자라면 못 씀
          G.hero.mp = G.MP_MAX; for (const k in G.skillCd) G.skillCd[k] = 0; S.mode = 'semi';
          B.hp = B.maxHp = 1e300; for (let i = 0; i < 20; i++) G.update(0.05);
          const mp0 = G.hero.mp, c1 = G.castNow(10); out.mpUsed = +(mp0 - G.hero.mp).toFixed(1); out.c1 = c1; out.cost = G.skMp(10);
          G.hero.mp = 0; for (const k in G.skillCd) G.skillCd[k] = 0; out.noMp = !G.castNow(0) && !G.castNow(1);
          // 전멸기: 보스 체력 절반 아래 → 예고 → 1까지 깎임 → 회복약이 없으면 쓰러짐
          G.hero.dead = false; G.hero.hp = G.ST.maxHp; B.atk = 0; B.aoe = 0; B.hp = B.maxHp * 0.45; let st = []; let low = Infinity;
          for (let i = 0; i < 160 && G.raid; i++){ G.update(0.05); if (R.wipe && !st.includes(R.wipe.st)) st.push(R.wipe.st); if (!G.hero.dead) low = Math.min(low, G.hero.hp); if (R.wipe && R.wipe.st >= 4) break; }
          out.wipeSt = st; out.low = low; out.diedNoPot = G.hero.dead;
          R.time = 0; for (let i = 0; i < 120 && G.raid; i++) G.update(0.05);
          out.after = (G.skPreset === null) && G.curSet().join() === before.join();
          // 회복약이 있으면 저절로 마셔 버팀
          S.inv.potion = 5; S.raid.tk = 3; G.hero.dead = false; G.hero.hp = G.ST.maxHp; G.startRaid(0); const R2 = G.raid, B2 = R2.boss; B2.atk = 0; B2.aoe = 0; B2.hp = B2.maxHp * 0.45;
          for (let i = 0; i < 160 && G.raid; i++){ G.update(0.05); if (R2.wipe && R2.wipe.st >= 4) break; }
          out.livePot = !G.hero.dead && G.hero.hp > G.ST.maxHp * 0.15; out.potUsed = 5 - S.inv.potion; out.wipeName = R2.wipe && R2.wipe.name;
          R2.time = 0; for (let i = 0; i < 120 && G.raid; i++) G.update(0.05);
          // 1일 보스·강림 레이드 열림
          G.dbForce = false; S.reb.n = 0; S.world = 0; S.quest.main = 5; out.dbLock = !G.dbOpen() && !G.startDBoss(); out.grLock = !G.grOpen() && !G.startGangrim();
          S.reb.n = 1; S.world = 1; G.applyWorld(); G.refreshStats(); S.gr = {day:'', n:0, won:false, pity:0};
          out.grOk = G.startGangrim(); const R3 = G.raid; out.grParty = R3 ? R3.allies.length + 1 : 0;
          const cls = [S.cls].concat(R3 ? R3.allies.map(a => a.cls) : []); out.grCap = Math.max(...Object.values(cls.reduce((m, c) => (m[c] = (m[c] || 0) + 1, m), {})));
          const av0 = Object.keys(S.av.own).filter(k => S.av.own[k]).length; G.grLuck = 100;
          if (R3){ R3.info.fit = null; R3.boss.hp = 0.0001; for (let i = 0; i < 120 && G.raid; i++) G.update(0.05); }
          G.grLuck = null; out.grWon = S.gr.won; out.grAv = Object.keys(S.av.own).filter(k => S.av.own[k]).length - av0;
          out.grEx = G.AVATARS.filter(a => a.src === '강림 레이드' && S.av.own[a.k]).length;
          G.PAT.off = was[0]; G.gateOff = was[1]; Object.assign(S, JSON.parse(keep)); G.applyWorld(); G.refreshStats(); G.quiet = false; return out; }""")
        check(len(nw['doinAtk']) == 5 and 'd_charge' in nw['doinAtk'] and 'd_bagua' in nw['doinAtk'], f'도인 공격 기술은 다섯(도력 일격·팔괘진이 버프 겸 공격) {nw["doinAtk"]}')
        check(nw['party'] and nw['presetHasParty'] and nw['bar'] and nw['pbOn'] and nw['pbAtk'] > 1.05 and nw['after'], f'레이드: 추천 조합(파티 버프 포함)으로 싸우고 끝나면 원래대로, 동료의 파티 버프로 공격력↑ {nw}')
        check(nw['c1'] and abs(nw['mpUsed'] - nw['cost']) < 1.5 and nw['noMp'], f'마나: 기술을 쓰면 마나가 줄고, 모자라면 못 씀 {nw}')
        check(nw['wipeSt'][:3] == [1, 2, 3] and nw['low'] <= 1.5 and nw['diedNoPot'] and nw['livePot'] and nw['potUsed'] >= 1, f'전멸기: 1까지 깎이고 회복약이 없으면 쓰러짐, 있으면 마셔 버팀 {nw}')
        check(nw['dbLock'] and nw['grLock'] and nw['grOk'] and nw['grParty'] == 4 and nw['grCap'] <= 2 and nw['grWon'] and nw['grAv'] >= 1 and nw['grEx'] >= 1,
              f'1일 보스·강림 레이드는 초반엔 잠김, 강림 레이드는 4명(같은 직업 2명까지)·이기면 아바타 {nw}')
        # 6-4k) 2026-11 (42): 장비 공명·세트, 타임 보스 시간대 보상, 천공의 탑, 태초의 신, 결투, 본캐
        nk = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S), was = [G.PAT.off, G.gateOff]; G.quiet = true; G.PAT.off = true; G.gateOff = true;
          if (G.raid){ G.raid.time = 0; for (let i = 0; i < 100 && G.raid; i++) G.update(0.05); }
          const out = {}; G.setClass('musa'); S.world = 1; S.reb.n = 1; S.level = 150; G.applyWorld();
          // 공명·세트: 전설 무기·갑옷 + 용비늘 망토 + 전설 팔찌 + 청룡 변신 = 해모수의 조합 5세트
          S.gear.weapon.count[16] = Math.max(1, S.gear.weapon.count[16]); S.gear.armor.count[16] = Math.max(1, S.gear.armor.count[16]); S.equip.weapon = 16; S.equip.armor = 16; S.asc = {weapon:0, armor:0};
          S.av.own.p_dragon = true; S.av.cape = ''; S.acc.brace = {g:4, p:80}; S.form.own.cheong = true; S.form.eq = 'cheong'; G.refreshStats();
          const c0 = G.ST.crit + G.ST.critOver; out.res = G.gearRes(); out.set0 = G.setSum().on; S.av.cape = 'p_dragon'; G.refreshStats(); out.set1 = G.setSum().on; out.setUp = +((G.ST.crit + G.ST.critOver) - c0).toFixed(3);
          S.equip.weapon = 4; G.refreshStats(); out.setOff = G.setSum().on.length; out.resLow = G.gearRes(); S.equip.weapon = 16; G.refreshStats();
          // 타임 보스 보상: 오전(9시) 창 = 장신구·쇳가루숫돌·무기·치장 4종
          const R = {win:true, info:{diff:'normal', w:new Date(2026, 10, 10, 9).getTime(), bossName:'해태', party:1}}; out.tb6 = G.finishTimeBoss(R).spec;
          // 천공의 탑
          out.ws = [G.towerWS(1), G.towerWS(100), G.towerWS(300)];
          S.tower = {best:0, day:'', n:0, gday:'', gn:0, godWin:0, seed:false, gweek:''}; const g0 = S.gems;
          out.t1 = G.startTower(); out.tPre = G.skPreset; const T1 = G.raid; T1.boss.hp = 0.0001; for (let i = 0; i < 120 && G.raid; i++) G.update(0.05); out.tBest = S.tower.best; out.tGems = S.gems > g0;
          G.startTower(); G.raid.boss.hp = G.raid.boss.maxHp = 1e300; G.raid.time = 0; for (let i = 0; i < 120 && G.raid; i++) G.update(0.05); out.tLeft = G.towerLeft();
          S.tower.best = 49; S.tower.n = 0; G.startTower(); G.raid.boss.hp = 0.0001; for (let i = 0; i < 120 && G.raid; i++) G.update(0.05); out.wing = !!S.av.own.w_cloud;
          // 태초의 신: 전멸기 세 번 문턱, 이기면 엔드 아이템
          G.taechoForce = true; S.inv.potion = 50; out.tc = G.startTaecho(); const TC = G.raid; out.tcWipes = TC && TC.info.wipes.length; TC.boss.hp = TC.boss.maxHp * 0.7; let st1 = false; for (let i = 0; i < 40; i++){ G.update(0.05); if (TC.wipe && TC.wipe.st === 1) st1 = true; }
          out.tcWipe = st1; TC.boss.hp = 0.0001; TC.wipe = {st:4, i:9}; for (let i = 0; i < 200 && G.raid; i++) G.update(0.05); out.godWin = S.tower.godWin; out.seed = S.tower.seed; out.tWing = !!S.av.own.w_taecho; G.taechoForce = false;
          // 결투
          const c = G.pvpCands(); out.pvpN = c.length; const pt0 = S.pvp.pt; out.pv = G.startPvp(c[0]); out.pvPct = !!(G.raid && G.raid.boss.tbPct); G.raid.boss.hp = 0.0001; for (let i = 0; i < 120 && G.raid; i++) G.update(0.05); out.pvUp = S.pvp.pt > pt0 && S.pvp.win >= 1;
          // 결투 상대가 걸어오고(사람 크기) 치거나 기술을 쓰는지(2026-11 (43))
          S.pvp.n = 0; G.startPvp(c[0]); const PB = G.raid.boss; PB.hp = PB.maxHp = PB.maxHp * 1e6; const p0 = [PB.tx, PB.ty]; let hurt = 0, hp = G.hero.hp, mv = false;
          for (let i = 0; i < 200 && G.raid; i++){ G.update(0.05); if (PB.tx !== p0[0] || PB.ty !== p0[1]) mv = true; if (G.hero.hp < hp) hurt++; hp = G.hero.hp; }
          out.pvMove = mv; out.pvHurt = hurt; out.pvSc = PB.sc; out.pvDraw = !!PB.pvpLook; G.raid.time = 0; for (let i = 0; i < 80 && G.raid; i++) G.update(0.05);
          // 보스 도전 기운: 지면 다음 보스 체력이 줄어든다
          const bs0 = S.bossPity; S.bossPity = {k:'', n:0}; out.pity0 = G.bossPityMul(); G.bossFail('시험'); G.bossFail('시험'); out.pity2 = G.bossPityMul(); out.pityN = G.bossPityN(); S.bossPity = bs0;
          out.icons = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10].every(i => G.hasSkIcon(i)) && G.skCol(10) !== G.skCol(0);
          // 다른 용사 정보 창(진행도)
          G.quiet = false; G.showUserInfo(Object.assign({}, c[0], {q:50, tw:12, pv:1234, world:1, maxStage:40, job:1, cum:150, rd:G.realDps(), maxHp:G.ST.maxHp}));
          const mb = document.querySelector('#modal'); out.uinfo = !!mb && !mb.hidden && /이야기 진행/.test(mb.textContent) && /1,234점/.test(mb.textContent) && /12 [/] 300층/.test(mb.textContent);
          document.querySelector('#modal-btn-0') && document.querySelector('#modal-btn-0').click(); G.quiet = true;
          out.sumBad = JSON.stringify(G.sumProg({q:1e9, tw:-5, tt:'__proto__', world:99, job:'x'}));
          // (44) 레이드 리셋권 · 신화 보물: 그 부에 가야 낌 · 신화 보물 제작
          S.dummy.n = 3; S.parade.n = 2; S.gems += 1000; S.shop.got = {}; const okR = G.buyShop('rreset'); out.rreset = okR && S.dummy.n === 0 && S.parade.n === 0 && !G.buyShop('rreset');
          const w0 = S.world; S.world = 1; const bagN = S.bag.length; const dm = G.dropMyth(50, 'kusa', true, true); out.mythLock = !!dm.locked && S.bag.length === bagN + 1 && !S.myth.kusa;
          const bid = S.bag.length ? S.bag[S.bag.length - 1].id : -1; out.mythNoEquip = !G.bagEquip(bid) && !S.myth.kusa;
          S.mat.m0 = 5000; S.mat.m1 = 5000; S.mythShard = 500; S.gems += 20000; const acc0 = G.mwMul('acc');
          G.mwLuck = 0; const f1 = G.mwCraft('geumcheok'); G.mwLuck = 1; const s1 = G.mwCraft('geumcheok'); const a1 = G.mwMul('acc');
          G.mwLuck = 0; const u0 = G.mwUp('geumcheok'); G.mwLuck = 1; const u1 = G.mwUp('geumcheok'); const a2 = G.mwMul('acc');
          for (let i = 0; i < 6; i++) G.mwUp('geumcheok'); const a5 = G.mwMul('acc'); G.mwLuck = null;
          out.mc = {fail: !!f1 && !f1.ok, ok: !!s1 && s1.ok && acc0 === 1 && a1 === 1.3, up: !!u0 && !u0.ok && !!u1 && u1.ok && a2 === 1.4,
            cap: a5 === 1.8 && S.mw.geumcheok.lv === 5 && G.mwUp('geumcheok') === null, lockedOk: G.mwCraft('saingeom') === null, a:[acc0, a1, a2, a5]};
          S.mw.geumcheok = {own:false, lv:0, cf:0, uf:0}; G.refreshStats(); S.world = w0;
          // (46) 오장 영약: 부상에서 간·심·비만, 처방 고르기·횟수·다시 달이기·저장 다듬기
          { const w1 = S.world, g1 = S.gold, m1 = S.mat.m2; S.world = 3; S.elix = {o:{}, offer:null, qi:0}; S.gold = 1e300; S.mat.m2 = 1e6; S.gems += 5000; S.grudge = (S.grudge || 0) + 100; G.refreshStats();
            const a0 = G.ST.atk, lockPye = G.elBrew('pye') === null, of = G.elBrew('sim'), two = G.elBrew('gan') === null;
            G.elSt('sim').l = [['atk', 0], ['boss', 0]]; S.elix.offer.c = [{k:'a'}, {k:'qi'}, {k:'big', i:1}];
            const q = G.elPick(1); G.elBrew('sim'); S.elix.offer.c = [{k:'a'}, {k:'b'}, {k:'rest'}]; G.elPick(0);   // 기운 모으기 뒤 +2
            const lvA = G.elSt('sim').l[0][1], tUsed = G.elSt('sim').t; G.refreshStats();
            for (let i = 0; i < 20; i++){ if (!G.elBrew('sim')) break; G.elPick(G.elBestCard()); }
            const done = G.elDone(G.elSt('sim')), atkUp = G.ST.atk > a0, rs = G.elReset('sim') && G.elSt('sim').t === 0 && G.elSt('sim').n === 1;
            G.elBrew('gan'); const m = G.mergeState(JSON.parse(JSON.stringify(S))), keepOf = !!m.elix.offer && m.elix.offer.o === 'gan';
            const bad = JSON.parse(JSON.stringify(S)); bad.elix.o.gan.l = [['__proto__', 99], ['atk', 7]]; bad.elix.offer = {o:'sin', c:[{k:'zz'}]}; const m2 = G.mergeState(bad);
            out.elx = {lockPye, of:!!of && of.c.length === 3, two, q:q && q.k === 'qi', lvA, tUsed, done, atkUp, rs, keepOf, clean:JSON.stringify(m2.elix.o.gan.l) === '[["atk",5],["hp",5]]' && m2.elix.offer === null};
            S.elix = {o:{}, offer:null, qi:0}; S.world = w1; S.gold = g1; S.mat.m2 = m1; G.refreshStats(); }
          // 본캐: 배럭 효과 없음
          const b0 = G.barrack(); G.setMainChar(true); out.main = G.isMainChar() && G.barrack().main && G.barrack().stat === 0; G.setMainChar(false); out.mainOff = !G.isMainChar(); out.brExp = b0.exp <= b0.gain;
          G.PAT.off = was[0]; G.gateOff = was[1]; Object.assign(S, JSON.parse(keep)); G.applyWorld(); G.refreshStats(); G.quiet = false; return out; }""")
        check(nk['res'] == 1 and nk['set1'] and nk['set1'][0][0] == 'haemosu' and nk['set1'][0][1] == 5 and nk['setUp'] >= 0.059 and nk['setOff'] == 0 and nk['resLow'] < 1,
              f'장비 공명(전설 1배)·세트(해모수의 조합 5세트, 무기·갑옷이 안 맞으면 꺼짐) {nk}')
        check(any('검' in x or '무기' in x or '신령' in x for x in nk['tb6']), f'타임 보스: 오전 창은 무기를 준다 {nk["tb6"]}')
        check(nk['ws'][0][0] == 0 and nk['ws'][1][0] == 1 and nk['ws'][2][0] == 4 and nk['t1'] and nk['tPre'] is None and nk['tBest'] == 1 and nk['tGems'] and nk['tLeft'] == 4 and nk['wing'],
              f'천공의 탑: 층마다 정해진 세기, 저절로 조합 안 바꿈, 지면 하루 횟수 하나, 50층 날개 {nk}')
        check(nk['tc'] and nk['tcWipes'] == 3 and nk['tcWipe'] and nk['godWin'] == 1 and nk['seed'] and nk['tWing'], f'태초의 신: 전멸기 세 번, 이기면 태초의 씨앗·태초의 날개 {nk}')
        check(nk['pvpN'] >= 1 and nk['pv'] and nk['pvPct'] and nk['pvUp'], f'결투: 상대 목록에서 골라 싸우고 이기면 점수 {nk}')
        check(nk['pvMove'] and nk['pvHurt'] >= 1 and nk['pvSc'] == 1 and nk['pvDraw'], f'결투 상대가 용사 크기로 걸어오고 공격한다 {nk}')
        check(nk['pity0'] == 1 and nk['pityN'] == 2 and abs(nk['pity2'] - 0.90) < 1e-9, f'보스 도전 기운: 두 번 지면 보스 체력 -10% {nk}')
        check(nk['icons'], f'기술 아이콘이 모두 있고(파티 버프 포함) 칸마다 색이 다르다 {nk}')
        E = nk['elx']
        check(E['lockPye'] and E['of'] and E['two'] and E['q'] and E['lvA'] == 2 and E['tUsed'] == 2 and E['done'] and E['atkUp'] and E['rs'] and E['keepOf'] and E['clean'],
              f'오장 영약: 부상에선 폐가 잠김·처방 세 장·한 번에 한 장만·기운 모으기 뒤 +2·횟수를 다 쓰면 굳음·공격력↑·다시 달이기·처방 저장·나쁜 값 다듬기 {E}')
        check(nk['rreset'] and nk['mythLock'] and nk['mythNoEquip'] and nk['mc']['fail'] and nk['mc']['ok'] and nk['mc']['up'] and nk['mc']['cap'] and nk['mc']['lockedOk'],
              f'레이드 리셋권(하루 1번)·2부 신화 보물은 부상 전엔 가방에서 못 낌·신화 제작 장비(제작 실패·성공 1.3배·강화 1.4배·+5 1.8배 상한·땅 제한) {nk.get("rreset")} {nk.get("mythLock")} {nk.get("mythNoEquip")} {nk.get("mc")}')
        # 2026-11-29 6부: 남이 보낸 world:99는 세계 최대값(WORLD_MAX)으로 다듬어진다. 땅이 12개(0~11)가 되어 10 → 11. 게임 코드(sumProg)는 그대로 맞다
        # 2026-11-30 6부: 독뫼산성이 들어와 땅이 13개(0~12) — 11 → 12
        # 2026-11-30 6부: 눈벌이 들어와 땅이 14개(0~13) — 12 → 13
        check(nk['uinfo'] and '"tt":""' in nk['sumBad'] and '"tw":0' in nk['sumBad'] and '"world":13' in nk['sumBad'], f'다른 용사 정보 창: 이야기·탑·결투 점수가 보이고 남이 보낸 값은 다듬는다 {nk.get("uinfo")} {nk.get("sumBad")}')
        check(nk['main'] and nk['mainOff'] and nk['brExp'], f'본캐는 배럭 효과를 받지 않음, 배럭 경험치는 엽전보다 적게 {nk}')

        # 6-5) 2부 부상: 바다 건너기(레벨 이어 감), 부상 레이드, 3차 전직, 장 제목 카드
        bs = await page.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.closePage(); G.setClass('musa');
          if (S.world < 2){ S.world = 2; S.reb.n = 2; }
          S.level = 290; S.best.l2 = Math.max(S.best.l2, 290); Object.assign(S.up, {atk: 900, hp: 900, crit: 80, critDmg: 120, aspd: 60, regen: 40});
          S.refine.weapon.lv = 25; S.refine.weapon.t = 0; const effW0 = G.refineEff('weapon');
          S.mat.m0 = 7; S.mat.m1 = 11; const m2a = S.mat.m2 || 0; S.inh = {w:2};
          const before = G.crossReady(); S.quest.main = G.CROSS_Q; const ready = G.crossReady(); const ok = G.doCross(); G.refreshStats();
          const after = {world: S.world, lv: S.level, st: S.stage, region: G.BUSANG_REGIONS[0].name};
          // (48) 계승은 대장장이가: 건넌 직후엔 그대로(+25·계승 전), 대상 목록에 재료·재련이 있고, 계승하면 효과 그대로 +15부터·재료는 하늘 조각으로
          const pre = {t: S.refine.weapon.t, lv: S.refine.weapon.lv, pend: G.inhPending(), kinds: G.inhList().map(r => r.kind + ':' + (r.slot || r.j || ''))};
          G.inhDo();
          const inh = {t: S.refine.weapon.t, lv: S.refine.weapon.lv, keep: Math.abs(G.refineEff('weapon') - effW0) < 1e-6, cap: G.refineCap('armor'), pre,
            mat: S.mat.m0 === 0 && S.mat.m1 === 0 && S.mat.m2 === m2a + 18, w: S.inh.w, pend2: G.inhPending()};
          S.best.s3 = 8; S.raid.tk = 3; const r0 = G.startRaid(0); const name = G.raid && G.raid.info.bossName;
          for (let i = 0; i < 4000 && G.raid; i++) G.update(0.05);
          S.level = 360; S.quest.main = G.MAIN_Q.findIndex(q => q.ch === 34);
          const jr = G.jobReady(3); const tr = G.startJobTrial(3); for (let i = 0; i < 4000 && G.raid; i++) G.update(0.05);
          return {before, ready, ok, after, inh, r0, name, b0: !!S.raid.first.b0, jr, tr, job: S.job, jobC: S.skills.jobC, cape: S.av.cape}; }""")
        check(bs['inh']['pre']['t'] == 0 and bs['inh']['pre']['lv'] == 25 and bs['inh']['pre']['pend'] and 'refine:weapon' in bs['inh']['pre']['kinds'] and 'mat:1' in bs['inh']['pre']['kinds']
              and bs['inh']['t'] == 1 and bs['inh']['lv'] == 15 and bs['inh']['keep'] and bs['inh']['cap'] == 25 and bs['inh']['mat'] and bs['inh']['w'] == 3 and not bs['inh']['pend2'],
              f'2부: 바다를 건너면 대장장이가 계승(재련 +15부터·효과 그대로, 지난 땅 재료 → 하늘 조각) {bs["inh"]}')
        check(not bs['before'] and bs['ready'] and bs['ok'] and bs['after']['world'] == 3 and bs['after']['lv'] == 290 and bs['after']['st'] == 1,
              f'2부: 천계 이야기를 마치면 바다를 건너 부상으로 가고, 레벨은 그대로 단계만 1부터 {bs["after"]}')
        check(bs['r0'] and bs['name'] == '갓파 대왕' and bs['b0'], f'2부: 부상 레이드(갓파 대왕)를 토벌한다 {bs["name"]}')
        check(bs['jr'] and bs['tr'] and bs['job'] == 3 and bs['jobC'] == 1 and bs['cape'] == 'j_musa_3', f'2부: Lv.350·스승의 장을 마치면 3차 전직(풍뢰장)과 3차 기술 {bs}')
        await page.evaluate("() => { const G = window.__game; G.quiet = false; G.showChapterCard(26); }")
        await page.wait_for_timeout(500)
        card = await page.evaluate("() => { const el = document.querySelector('#chcard'); return el ? el.textContent : ''; }")
        check('제26장' in card and '바다 건너 온 원한' in card, f'장이 바뀌면 장 제목 카드가 나온다 {card}')
        await page.screenshot(path=str(OUT / '31_부상_장제목.png'))
        await page.evaluate("() => { const G = window.__game; G.quiet = true; G.setStage(25); }")
        await page.wait_for_timeout(1200)
        await page.screenshot(path=str(OUT / '32_부상_구라마산.png'))

        # 6-6) 3부 곤륜: 서쪽 하늘로 건너기, 곤륜 레이드, 4차 전직(세 스승의 시험 세 판), 10번째 기술
        kl = await page.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.closePage(); G.setClass('musa');
          if (S.world < 3){ S.world = 3; } S.level = 400; S.best.l3 = 400; S.job = Math.max(S.job, 3); G.unlockSkills();
          Object.assign(S.up, {atk: 1600, hp: 1600, crit: 90, critDmg: 160, aspd: 80, regen: 60});
          S.quest.main = G.CROSS_Q4; const ready = G.crossReady(); const ok = G.doCross(); G.refreshStats();
          const after = {world: S.world, lv: S.level, st: S.stage, region: G.KUNLUN_REGIONS[0].name};
          // (48) 곤륜에서는 재련 2차 계승(그때까지의 효과는 그대로, +15부터 다시)
          S.refine.weapon.lv = 22; G.refreshStats(); const e0 = G.refineEff('weapon'), ip = G.inhPending(); G.inhDo();
          const inh2 = {gen: G.refineGen(), p: ip, t: S.refine.weapon.t, lv: S.refine.weapon.lv, keep: Math.abs(G.refineEff('weapon') - e0) < 1e-6, more: G.refineEff('weapon', 25) > e0, pend2: G.inhPending()};
          S.best.s4 = 8; S.raid.tk = 3; const r0 = G.startRaid(0); const name = G.raid && G.raid.info.bossName;
          for (let i = 0; i < 4000 && G.raid; i++) G.update(0.05);
          S.level = G.JOB4_LV || 480; S.quest.main = G.MAIN_Q.findIndex(q => q.ch === 44);
          const jr = G.jobReady(4); const tr = G.startJobTrial(4); const steps = [];
          for (let i = 0; i < 12000 && (G.raid || S.job < 4); i++){ G.update(0.05); if (G.raid && !steps.includes(G.raid.info.bossName)) steps.push(G.raid.info.bossName); }
          return {ready, ok, after, inh2, r0, name, k0: !!S.raid.first.k0, jr, tr, steps, job: S.job, jobD: S.skills.jobD, cape: S.av.cape}; }""")
        check(kl['inh2']['gen'] == 2 and kl['inh2']['p'] and kl['inh2']['t'] == 2 and kl['inh2']['lv'] == 15 and kl['inh2']['keep'] and kl['inh2']['more'] and not kl['inh2']['pend2'],
              f'3부: 곤륜에 건너면 대장장이가 재련을 2차 계승(효과 그대로 +15부터, 다시 올리면 더 셈) {kl["inh2"]}')
        check(kl['ready'] and kl['ok'] and kl['after']['world'] == 4 and kl['after']['lv'] == 400 and kl['after']['st'] == 1,
              f'3부: 부상 이야기를 마치면 곤륜으로 건너가고, 레벨은 그대로 단계만 1부터 {kl["after"]}')
        check(kl['r0'] and kl['k0'], f'3부: 곤륜 레이드(열 개의 해)를 토벌한다 {kl["name"]}')
        check(kl['jr'] and kl['tr'] and len(kl['steps']) == 3 and kl['job'] == 4 and kl['jobD'] >= 1 and kl['cape'] == 'j_musa_4',
              f'3부: 세 스승의 시험(세 판)을 넘으면 4차 전직(개천왕)과 10번째 기술 {kl}')

        # 6-6b) 계승(대장장이)·재료 수급처·재료 말풍선·저승 초입 레이드 부탁(2026-11 (48))
        ih = await page.evaluate("""() => { const G = window.__game, S = G.S; window.__keep48 = JSON.stringify(S); G.quiet = true; G.closePage(); G.setClass('musa');
          S.world = 1; S.reb.n = Math.max(1, S.reb.n); S.level = 5; S.maxStage = 3; S.stage = 3; S.best.s1 = 3; S.best.s0 = 101; G.applyWorld(); G.setStage(3);
          S.inh = {w:0}; S.mat = {m0:40, m1:0, m2:0}; S.craft.w.t = 2; S.craft.w.f = 0; S.craft.w.e = G.ENGR_BEST.musa.w; S.craft.w.e2 = ''; G.refreshStats();
          const n0 = G.craftNeed('w'), list = G.inhList().map(r => r.kind), pend = G.inhPending();
          G.inhDo(); const mat = Object.assign({}, S.mat); S.mat.m1 = 80; const ok = G.craft('w');
          const out = {n0:{mat:n0.mat, past:!!n0.past, rate:n0.rate, gear:n0.gearSlot || null, mk:n0.mk}, list, pend, mat, ok, t:S.craft.w.t, left:S.mat.m1, w:S.inh.w, pend2:G.inhPending()};
          G.questGo({c:'raids'}); const on = document.querySelector('.qsegb.on'); out.rv = on ? on.dataset.rv : ''; out.rUnlocked = G.raidUnlocked(); G.closePage();
          S.gold = 1e300; S.gems += 1000; S.shop.got = {}; const mA = S.mat.m1, sA = S.mythShard || 0; const b1 = G.buyShop('matbag'), b2 = G.buyShop('shardbag');   // 신화 조각은 상점에서 안 팖
          out.shop = b1 && !b2 && S.mat.m1 === mA + G.MAT_SRC.shop && S.mythShard === sA && !G.SHOP.some(x => x.id === 'shardbag'); out.drop = [G.MAT_DROP.boss, G.MAT_DROP.gate, G.MAT_DROP.raid, G.MAT_SRC.dummy[5]];
          S.mode = 'semi'; S.bossAuto = false; S.autoBoss = false; G.buildTab('gear'); return out; }""")
        check(ih['pend'] and 'mat' in ih['list'] and ih['mat']['m0'] == 0 and ih['mat']['m1'] == 40 and ih['w'] == 1 and not ih['pend2'],
              f'계승: 저승에 오면 지난 땅 재료(요괴 정수)가 망자의 넋으로 그대로 계승된다 {ih}')
        check(ih['n0']['past'] and ih['n0']['mat'] == 75 and ih['n0']['rate'] == 100 and ih['n0']['gear'] is None and ih['n0']['mk'] == 'm1' and ih['ok'] is True and ih['t'] == 3 and ih['left'] == 5,
              f'계승 조합: 지난 땅의 밀린 조합식은 재료 절반·장비 조건 없음·확정 성공 {ih["n0"]} {ih["ok"]} {ih["t"]} {ih["left"]}')
        check(ih['rUnlocked'] == 0 and ih['rv'] in ('dummy', 'parade', 'vault', 'tb'), f'저승 초입(레이드 잠김)의 레이드 부탁 「바로 가기」는 지금 할 수 있는 칸으로 간다 {ih["rv"]}')
        check(ih['shop'] and ih['drop'] == [2, 4, 6, 12], f'재료 수급처: 상점 재료 꾸러미(신화 조각은 안 팖), 드롭량(물의 신화에서 수문장 4·레이드 6으로 조임) {ih["shop"]} {ih["drop"]}')
        await page.wait_for_timeout(200); await page.click('#seg-craft'); await page.wait_for_timeout(250)
        await page.click('.mat.mtip[data-mtip="m1"]'); await page.wait_for_timeout(200)
        tipt = await page.evaluate("() => (document.querySelector('#tipB') || {}).textContent || ''")
        await page.screenshot(path=str(OUT / '6_재료말풍선.png'))
        check('어디에 쓰나요' in tipt and '어디서 얻나요' in tipt and '망자의 넋' in tipt, f'재료 이름을 누르면 쓰임새·얻는 곳 말풍선이 뜬다 {tipt[:60]}')
        await page.evaluate("() => { const G = window.__game, S = G.S; G.closePage(); S.mat.m0 = 12; S.inh = {w:0}; G.quiet = false; G.noInh = false; }")
        await page.wait_for_function("() => window.__game.inhOpen", timeout=8000)
        await page.wait_for_timeout(400); await page.screenshot(path=str(OUT / '6_계승_대장장이.png'))
        ih1 = await page.evaluate("() => ({rows: document.querySelectorAll('#inh .inh-row').length, say: (document.querySelector('#inhSay') || {}).textContent || '', go: !!document.querySelector('#inhGo'), later: !!document.querySelector('#inhLater')})")
        await page.click('#inhGo'); await page.wait_for_timeout(700); await page.screenshot(path=str(OUT / '6_계승_연출.png'))
        await page.wait_for_function("() => { const b = document.querySelector('#inh button.primary'); return b && b.textContent === '좋아요!'; }", timeout=15000)
        await page.wait_for_timeout(300); await page.screenshot(path=str(OUT / '6_계승_완료.png'))
        await page.click('#inh button.primary'); await page.wait_for_timeout(200)
        ih2 = await page.evaluate("""() => { const G = window.__game, S = G.S; const out = {m0: S.mat.m0, open: G.inhOpen, hidden: document.querySelector('#inh').hidden, w: S.inh.w, done: document.querySelectorAll('#inh .inh-row.done').length};
          G.noInh = true; G.quiet = true; Object.assign(S, JSON.parse(window.__keep48)); G.applyWorld(); G.refreshStats(); G.setStage(S.stage); G.quiet = false; return out; }""")
        check(ih1['rows'] >= 1 and ih1['go'] and ih1['later'] and '저승' in ih1['say'] and ih2['m0'] == 0 and not ih2['open'] and ih2['hidden'] and ih2['w'] == 1,
              f'계승 화면: 새 땅 첫 화면에 대장장이가 나타나 대상을 보여 주고, [계승하기]를 누르면 연출 뒤 닫힌다 {ih1} {ih2}')

        # 6-6z) 물의 신화 2단계: 부별 탭·거르기·도감, 알림 연출 틀(한 번에 하나·두루마리·줄이기·다시 보기)
        pt = await page.evaluate("""() => { const G = window.__game, S = G.S; window.__keepPt = JSON.stringify(S); G.quiet = true;
          for (const k of ['tab', 'own', 'sort', 'kd']) for (const x of Object.keys(G.PV[k])) delete G.PV[k][x];
          const tabs = () => [...document.querySelectorAll('.partbar .ptab')].map(b => b.dataset.ptab + (b.classList.contains('on') ? '*' : '') + (b.classList.contains('lock') ? 'L' : '') + (b.querySelector('.dot') ? '!' : ''));
          const vis = () => [...document.querySelectorAll('#panel [data-part]')].filter(e => !e.classList.contains('part-off')).map(e => +e.dataset.part);
          S.pseen = {}; S.world = 0; for (let i = 0; i < 15; i++) S.pets.lv[i] = i < 6 ? 1 : 0; for (let i = 15; i < S.pets.lv.length; i++) S.pets.lv[i] = 0;
          G.buildTab('pet'); const t0 = tabs(), v0 = vis();
          document.querySelector('.ptab.lock').click(); const lockKept = G.PV.tab.pet == null;      // 잠긴 부는 눌러도 안 열림
          S.world = 4; G.buildTab('pet'); const t4 = tabs(), v4 = vis();                        // 곤륜(3부): 처음 열리는 탭 = 지금 있는 부
          document.querySelector('[data-ptab="0"]').click(); const vAll = vis().length;
          document.querySelector('[data-pf="own"]').click(); const vOwn = vis().length;
          document.querySelector('[data-pkd="atk"]').click(); const vAtk = [...document.querySelectorAll('#panel [data-part]:not(.part-off)')].map(e => e.dataset.kd);
          document.querySelector('[data-pkd=""]').click(); document.querySelector('[data-pf="own"]').click();
          document.querySelector('[data-ptab="3"]').click(); S.pets.lv[7] = 1; G.partApply(); const dot = tabs();   // 다른 부(1부)에서 새로 얻으면 그 탭에 빨간 점
          document.querySelector('[data-ptab="1"]').click(); const dot2 = tabs(), isNew = document.querySelector('[data-pk="p7"]').classList.contains('part-new') || S.pseen.pet.includes('p7');
          S.raid.first = {'0':true, h1:true, g2:true, b0:true}; G.buildTab('raid'); document.querySelector('[data-rv="raid"]').click(); const rt = tabs(), past = document.querySelectorAll('.rcard.jin').length, pastVis = [...document.querySelectorAll('.rcard.jin')].filter(e => !e.closest('.part-off')).length;
          document.querySelector('[data-ptab="1"]').click(); const rt1 = tabs(), r1 = vis(), curHidden = !!document.querySelector('#raid-0').closest('.part-off');
          document.querySelector('[data-ptab="3"]').click();
          G.buildTab('rec'); const dexRows = document.querySelectorAll('#dexBox tbody tr').length, dex = [1, 2, 3].map(p => G.dexSum(p)), dexT = ['dex1', 'dex2', 'dex3'].every(k => G.TITLES.some(t => t.k === k));
          return {t0, v0n: v0.length, v0max: Math.max(...v0), lockKept, t4, v4, vAll, vOwn, vAtk, dot, dot2, isNew, rt, past, pastVis, rt1, r1: [...new Set(r1)], curHidden, dexRows, dex, dexT}; }""")
        await page.screenshot(path=str(OUT / '6z_도감.png'))
        await page.evaluate("() => { const G = window.__game; G.buildTab('pet'); document.querySelector('[data-ptab=\"0\"]').click(); }")
        await page.wait_for_timeout(300); await page.screenshot(path=str(OUT / '6z_부별탭_펫.png'))
        await page.evaluate("() => { const G = window.__game; G.buildTab('raid'); document.querySelector('[data-rv=\"raid\"]').click(); document.querySelector('[data-ptab=\"1\"]').click(); }")
        await page.wait_for_timeout(400); await page.screenshot(path=str(OUT / '6z_부별탭_레이드.png'))
        await page.evaluate("() => { const G = window.__game, S = G.S; G.closePage(); Object.assign(S, JSON.parse(window.__keepPt)); for (const k of ['tab', 'own', 'sort', 'kd']) for (const x of Object.keys(G.PV[k])) delete G.PV[k][x]; G.applyWorld(); G.refreshStats(); G.setStage(S.stage); G.quiet = false; }")
        # 2026-11-29 6부: 부별 탭이 0(전체)~6 일곱 개가 되었다(6부 탭은 아직 잠긴 'L'). 탭 목록 기대값만 한 칸 늘림
        check(pt['t0'] == ['0', '1*', '2L', '3L', '4L', '5L', '6L'] and pt['v0n'] == 15 and pt['v0max'] == 1 and pt['lockKept'], f'부별 탭: 1부에서는 2부·3부 탭이 잠겨 있고 그 부의 펫은 안 보인다 {pt["t0"]} {pt["v0n"]}')
        check(pt['t4'] == ['0', '1', '2', '3*', '4L', '5L', '6L'] and set(pt['v4']) == {3} and pt['vAll'] == 29 and pt['vOwn'] == 6 and pt['vAtk'] and set(pt['vAtk']) == {'atk'},
              f'부별 탭: 처음 열리는 탭은 지금 있는 부, 「전체」·「가진 것만」·종류 거르기가 된다 {pt["t4"]} {pt["vAll"]} {pt["vOwn"]} {pt["vAtk"]}')
        check('1!' in pt['dot'] and '1*' in pt['dot2'] and pt['isNew'], f'부별 탭: 다른 부에서 새로 얻은 것이 있으면 그 탭에 빨간 점, 열어 보면 사라진다 {pt["dot"]} {pt["dot2"]}')
        check(pt['rt'] == ['0', '1', '2', '3*', '4L', '5L', '6L'] and pt['past'] == 34 and pt['pastVis'] == 34 and pt['r1'] == [] and pt['curHidden'],
              f'레이드 목록: 부별 탭으로 지나온 땅의 레이드(상위 단계 「진」 칸)를 본다(이승 8·저승 10·천계 8·부상 8) {pt["rt"]} {pt["past"]} {pt["rt1"]}')
        check(pt['dexRows'] == 3 and all(d[1] > 0 for d in pt['dex']) and pt['dexT'], f'도감: [정보]에 부별 모음 현황(펫·탈것·아바타·치장·넋 구슬)과 부별 별호 {pt["dex"]}')
        # 알림 연출 틀: 여럿이면 중요한 것 하나만 저절로(계승 > 8칸), 나머지는 왼쪽 위 두루마리. 「줄이기」면 한 줄 띠로만. [정보]에서 다시 보기
        await page.evaluate("""() => { const G = window.__game, S = G.S; window.__keepNt = JSON.stringify(S); G.quiet = true; G.closePage(); S.world = 1; S.level = Math.min(S.level, 200); G.applyWorld(); G.refreshStats(); G.setStage(1);
          S.mat.m0 = 9; S.inh = {w:0}; S.skNote = true; S.noti = {seen:{'jin:w0':1}, log:[]}; G.notiAuto.clear(); G.setNotiLite(false); G.noInh = false; G.noSkNote = false; G.quiet = false; }""")
        await page.wait_for_function("() => window.__game.inhOpen", timeout=8000)
        nt1 = await page.evaluate("() => ({smith: !!document.querySelector('#inhGo'), noti: document.querySelector('#inh').classList.contains('noti')})")
        await page.click('#inhLater'); await page.wait_for_timeout(900)
        nt2 = await page.evaluate("() => ({open: window.__game.inhOpen, btn: !document.querySelector('#notiBtn').hidden, cnt: document.querySelector('#notiCnt').textContent, list: window.__game.notiList().map(n => n.k)})")
        await page.screenshot(path=str(OUT / '6z_알림_두루마리.png'))
        await page.click('#notiBtn'); await page.wait_for_selector('#notiPick [data-nk="sk8"]'); await page.screenshot(path=str(OUT / '6z_알림_모음.png'))
        await page.click('#notiPick [data-nk="sk8"]'); await page.wait_for_selector('#inh.noti #notiSay'); await page.wait_for_timeout(500)
        await page.screenshot(path=str(OUT / '6z_알림_까치.png'))
        await page.click('#inh .inh-say'); await page.wait_for_timeout(200); await page.click('#notiLater'); await page.wait_for_timeout(300)
        nt3 = await page.evaluate("""() => { const G = window.__game, S = G.S; const out = {open: G.inhOpen, note: S.skNote, log: S.noti.log.map(x => x.k), list: G.notiList().map(n => n.k)};
          S.skNote = true; S.noti.seen = {'jin:w0':1}; G.notiAuto.clear(); G.setNotiLite(true); return out; }""")
        await page.wait_for_function("() => document.querySelector('#notiBtn').classList.contains('say')", timeout=5000)
        nt4 = await page.evaluate("() => ({open: window.__game.inhOpen, tx: document.querySelector('#notiTx').textContent, lite: window.__game.notiLite})")
        await page.screenshot(path=str(OUT / '6z_알림_한줄띠.png'))
        await page.evaluate("() => { const G = window.__game; G.setNotiLite(false); G.noInh = true; G.noSkNote = true; G.buildTab('rec'); document.querySelector('#notiReviewBtn').click(); }")
        await page.wait_for_selector('#notiPick [data-ni]'); rv = await page.evaluate("() => document.querySelectorAll('#notiPick [data-ni]').length")
        await page.click('#notiPick [data-ni]'); await page.wait_for_function("() => window.__game.inhOpen"); await page.wait_for_timeout(300)
        nt5 = await page.evaluate("""() => { const G = window.__game, S = G.S; const b = document.querySelector('#notiLater') || document.querySelector('#inhLater') || document.querySelector('#inhOk'); const out = {btn: b ? b.textContent : ''}; if (b) b.click();
          G.quiet = true; G.closePage(); Object.assign(S, JSON.parse(window.__keepNt)); G.notiAuto.clear(); G.applyWorld(); G.refreshStats(); G.setStage(S.stage); G.quiet = false; return out; }""")
        # 업데이트 소식: 이야기꾼 할머니가 세 줄로 간추려 알리고 [자세히]는 소식 창
        await page.evaluate("() => { const G = window.__game; G.closePage(); localStorage.setItem('samhan-note-seen', 'old'); G.notiAuto.clear(); G.noNoti = false; }")
        await page.wait_for_selector('#inh.noti #notiSay', timeout=6000); await page.wait_for_timeout(500)
        await page.screenshot(path=str(OUT / '6z_알림_소식.png'))
        nw1 = await page.evaluate("() => ({who: document.querySelector('#inh .nm').textContent, say: document.querySelector('#notiSay').textContent, chips: document.querySelectorAll('#inh .pre-sk').length})")
        for _ in range(4): await page.click('#inh .inh-say'); await page.wait_for_timeout(120)
        await page.click('#notiGo'); await page.wait_for_selector('#mTitle:has-text("업데이트 소식")')
        nw2 = await page.evaluate("() => { const G = window.__game; const out = {seen: localStorage.getItem('samhan-note-seen') !== 'old', open: G.inhOpen, list: G.notiList().map(n => n.k)}; G.hideModal(); G.noNoti = true; return out; }")
        check('할머니' in nw1['who'] and '새 소식이 생겼단다' in nw1['say'] and nw1['chips'] >= 2 and nw2['seen'] and not nw2['open'] and 'news' not in nw2['list'],
              f'업데이트 소식: 이야기꾼 할머니가 찾아와 간추려 주고 [자세히]로 소식 창을 연다(기기마다 한 번) {nw1} {nw2}')
        # 자리 비움 → 절전 모드(2-1단계): 10분 동안 안 누르면 30초 예고(누르면 취소) → 저장하고 게임을 멈춤 → 누르면 오프라인 보상과 함께 돌아옴
        af0 = await page.evaluate("() => { const G = window.__game; G.quiet = false; G.closePage(); if (!document.querySelector('#modal').hidden) G.hideModal(); G.afkTest = true; G.setAfk(10); G.addTime(10 * 60 * 1000 + 2000); return G.afkMin; }")
        await page.wait_for_selector('#afkWarn:not([hidden])', timeout=6000)
        await page.screenshot(path=str(OUT / '6y_자리비움_예고.png'))
        await page.mouse.click(420, 200); await page.wait_for_timeout(500)      # 화면을 누르면 취소
        af1 = await page.evaluate("() => ({warn: !document.querySelector('#afkWarn').hidden, sleep: window.__game.sleepAt})")
        await page.evaluate("() => window.__game.addTime(10 * 60 * 1000 + 2000)"); await page.wait_for_selector('#afkWarn:not([hidden])', timeout=6000)
        await page.evaluate("() => window.__game.addTime(31000)"); await page.wait_for_selector('#sleep:not([hidden])', timeout=6000)
        af2 = await page.evaluate("""async () => { const G = window.__game, S = G.S, p0 = S.rec.play, k0 = S.rec.kills, s0 = S.lastSave; await new Promise(r => setTimeout(r, 1300)); G.saveLocal();
          return {sleep: G.sleepAt > 0, saved: Math.abs(G.sleepAt - s0) < 2000, frozen: S.rec.play === p0 && S.rec.kills === k0, keep: S.lastSave === s0, txt: document.querySelector('#sleep').textContent}; }""")
        await page.screenshot(path=str(OUT / '6y_절전모드.png'))
        lv0 = await page.evaluate("() => { const G = window.__game; G.addTime(2 * 3600 * 1000); return [G.S.gold, G.S.rec.kills]; }")
        await page.wait_for_timeout(400); slt = await page.inner_text('#slTime')
        await page.click('#sleep'); await page.wait_for_selector('#mTitle:has-text("다녀오셨습니까")', timeout=6000)
        af3 = await page.evaluate("""() => { const G = window.__game, S = G.S; const out = {sleep: G.sleepAt, hidden: document.querySelector('#sleep').hidden, gold: S.gold, kills: S.rec.kills}; G.hideModal(); G.afkTest = false; return out; }""")
        check(af0 == 10 and not af1['warn'] and not af1['sleep'], f'자리 비움: 10분 동안 누르지 않으면 예고가 뜨고, 화면을 누르면 취소된다 {af0} {af1}')
        check(af2['sleep'] and af2['saved'] and af2['frozen'] and af2['keep'] and '절전 모드' in af2['txt'] and '2시간' in slt, f'절전 모드: 예고 30초 뒤 저장하고 게임 진행을 멈춘다(저장 시각은 그대로) {af2} {slt}')
        check(af3['sleep'] == 0 and af3['hidden'] and (af3['gold'] > lv0[0] or af3['kills'] > lv0[1]), f'절전 모드에서 화면을 누르면 그 시각부터의 오프라인 보상 창과 함께 돌아온다 {af3} {lv0}')
        # 그리기 방식(절전 그리기): 컴퓨터는 처음에 「부드럽게」(지금과 같음), 자동·절전이면 장면 위 판의 뒤 흐림이 빠지고 모달·메뉴의 흐림은 그대로
        dm = await page.evaluate("""() => { const G = window.__game; const bf = q => getComputedStyle(document.querySelector(q)).backdropFilter;
          const out = {def: G.drawMode, cls0: document.body.classList.contains('lite'), off: [bf('.hud'), bf('.topr .cur'), bf('.qtrack'), bf('.tabs')]};
          G.setDrawMode('auto'); out.auto = [bf('.hud'), bf('.topr .cur'), bf('.qtrack'), bf('.tabs'), bf('.btn-chat'), bf('.btn-mode')]; out.cls1 = document.body.classList.contains('lite'); out.modal = bf('#modal'); out.saved = localStorage.getItem('samhan-lite');
          G.setDrawMode('on'); out.on = bf('.hud'); G.setDrawMode('zzz'); out.bad = G.drawMode; localStorage.removeItem('samhan-lite'); return out; }""")
        check(dm['def'] == 'off' and not dm['cls0'] and all('blur' in x for x in dm['off']), f'그리기 방식: 컴퓨터(마우스) 기본은 「부드럽게」라 지금과 같이 뒤 흐림이 있다 {dm}')
        check(dm['cls1'] and all(x == 'none' for x in dm['auto']) and dm['on'] == 'none' and 'blur' in dm['modal'] and dm['saved'] == 'auto' and dm['bad'] == 'off',
              f'그리기 방식: 자동·절전이면 장면 위 판의 뒤 흐림이 빠지고(모달은 그대로), 고른 값은 기기에 남으며 잘못된 값은 「부드럽게」가 된다 {dm}')
        # 고정 간격 진행(절전 그리기 3단계): 화면 장수가 120·60·30·20·10이어도 update는 늘 1/60초 걸음이고 총 시간은 흐른 시간과 같다 / 「절전」은 그리기만 30장으로 줄인다
        fx = await page.evaluate("""async () => { const G = window.__game, S = G.S; G.quiet = true; G.noInh = true; G.noFork = true; const m0 = G.drawMode;
          const raf0 = window.requestAnimationFrame; window.requestAnimationFrame = () => 0; await new Promise(r => setTimeout(r, 250));
          const out = {}; let T = performance.now() + 1000;
          for (const mode of ['off', 'on']){
            G.setDrawMode(mode);
            for (const fps of [120, 60, 30, 20, 10]){
              G.loop(T += 1000 / fps); const n0 = G.stepN, d0 = G.drawN, p0 = S.rec.play, frames = fps * 20;
              for (let f = 0; f < frames; f++) G.loop(T += 1000 / fps);
              out[mode + fps] = {n: G.stepN - n0, sum: +((G.stepN - n0) * G.STEP).toFixed(3), play: +(S.rec.play - p0).toFixed(3), draw: G.drawN - d0, frames};
            }
          }
          G.setDrawMode(m0); localStorage.removeItem('samhan-lite');
          window.__game.loop(performance.now());   // 가짜 시각을 쓴 뒤 loop의 기준 시각을 진짜 시각으로 되돌림
          window.requestAnimationFrame = raf0; raf0.call(window, G.loop);
          return out; }""")
        okf = all(abs(v['n'] - 1200) <= 2 and abs(v['sum'] - 20) < 0.05 and abs(v['play'] - 20) < 0.1 for v in fx.values())
        check(okf, f'고정 간격 진행: 화면이 120·60·30·20·10장이어도 update는 늘 1/60초 걸음이고 20초 동안 총 20초(S.rec.play도 20초)다 {fx}')
        check(all(fx['off' + str(k)]['draw'] == fx['off' + str(k)]['frames'] for k in (120, 60, 30, 20, 10)) and all(abs(fx['on' + str(k)]['draw'] - min(600, fx['on' + str(k)]['frames'])) <= 3 for k in (120, 60, 30, 20, 10)),
              f'그리기 장수: 「부드럽게」는 프레임마다 그리고 「절전」은 초당 30장을 넘지 않는다 {fx}')
        # 소리 장치 쉬기(절전 그리기 1단계): 화면이 가려지면 멈추고 돌아오면 이어지며, 배경음·효과음을 둘 다 끄면 멈춘다
        au = await page.evaluate("""async () => { const G = window.__game, A = G.aud; if (!A.ctx) return {none: true}; const w = ms => new Promise(r => setTimeout(r, ms)); const out = {};
          const hid = v => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => v}); document.dispatchEvent(new Event('visibilitychange')); };
          const bg = A.set.bgm, sf = A.set.sfx; try { await A.ctx.resume(); } catch (e) {} await w(100); out.a = A.ctx.state;
          hid(true); await w(150); out.hid = A.ctx.state; hid(false); await w(150); out.back = A.ctx.state;
          A.set.bgm = false; A.set.sfx = false; G.audHold(); await w(150); out.mute = A.ctx.state; A.set.bgm = true; G.audHold(); await w(150); out.on = A.ctx.state;
          A.set.bgm = bg; A.set.sfx = sf; G.audHold(); delete document.hidden; return out; }""")
        check(au.get('none') or (au['a'] == 'running' and au['hid'] == 'suspended' and au['back'] == 'running' and au['mute'] == 'suspended' and au['on'] == 'running'),
              f'소리 장치: 화면이 가려지면 멈추고 돌아오면 이어지며, 배경음·효과음을 둘 다 끄면 멈춘다 {au}')
        # 상태판 초당 10번(절전 그리기 4단계) + [기록]의 「그리기 방식」 설정(5단계)
        hd = await page.evaluate("""async () => { const G = window.__game; G.quiet = true; const m0 = G.drawMode; const w = ms => new Promise(r => setTimeout(r, ms));
          const raf0 = window.requestAnimationFrame; window.requestAnimationFrame = () => 0; const out = {};
          const el = document.querySelector('#hpfill'); out.found = !!el; let T = performance.now() + 1000;
          for (const mode of ['off', 'on']){
            G.setDrawMode(mode); await w(160); G.hero.hp = G.ST.maxHp * 0.5; G.loop(T += 50); const a = el.style.width;
            G.hero.hp = G.ST.maxHp * 0.2; G.loop(T += 50); const b = el.style.width; await w(160); G.hero.hp = G.ST.maxHp * 0.2; G.loop(T += 50); const c = el.style.width; out[mode] = [a, b, c];
          }
          G.setDrawMode(m0); window.__game.loop(performance.now()); window.requestAnimationFrame = raf0; raf0.call(window, G.loop); return out; }""")
        check(hd['found'] and hd['off'][0] != hd['off'][1] and hd['on'][0] == hd['on'][1] and hd['on'][2] != hd['on'][1],
              f'상태판: 「부드럽게」는 그릴 때마다 바뀌고 「절전」은 0.1초 안에는 그대로였다가 0.1초가 지나면 바뀐다 {hd}')
        await tab(page, 'rec'); await page.wait_for_timeout(300)
        ds0 = await page.evaluate("() => ({n: document.querySelectorAll('[data-draw]').length, on: [...document.querySelectorAll('[data-draw]')].filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.dataset.draw), cur: window.__game.drawMode})")
        await page.locator('[data-draw="on"]').scroll_into_view_if_needed()
        await page.click('[data-draw="on"]'); await page.wait_for_timeout(150)
        ds1 = await page.evaluate("() => ({cur: window.__game.drawMode, lite: document.body.classList.contains('lite'), on: [...document.querySelectorAll('[data-draw]')].filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.dataset.draw), note: document.querySelector('#drawNote').textContent})")
        await page.screenshot(path=str(OUT / '7a_그리기방식_절전.png'))
        await page.click('[data-draw="off"]'); await page.wait_for_timeout(150)
        ds2 = await page.evaluate("() => ({cur: window.__game.drawMode, lite: document.body.classList.contains('lite'), note: document.querySelector('#drawNote').textContent})")
        await page.screenshot(path=str(OUT / '7b_그리기방식_부드럽게.png'))
        await page.evaluate("() => { window.__game.closePage(); localStorage.removeItem('samhan-lite'); }")
        check(ds0['n'] == 3 and ds0['on'] == [ds0['cur']] and ds1['cur'] == 'on' and ds1['lite'] and ds1['on'] == ['on'] and '30장' in ds1['note'] and ds2['cur'] == 'off' and not ds2['lite'] and '60장' in ds2['note'],
              f'[기록] 그리기 방식: 부드럽게·자동·절전 세 칸이 있고 누르면 바로 바뀌며 설명 글도 따라 바뀐다 {ds0} {ds1} {ds2}')
        check(nt1['smith'] and not nt1['noti'] and not nt2['open'] and nt2['btn'] and nt2['cnt'] == '2' and nt2['list'] == ['inh', 'sk8'],
              f'알림 연출 틀: 알릴 것이 여럿이면 중요한 것(계승) 하나만 저절로 찾아오고 나머지는 왼쪽 위 두루마리에 모인다 {nt1} {nt2}')
        check(not nt3['open'] and not nt3['note'] and nt3['log'][0] == 'sk8' and nt3['list'] == ['inh'], f'알림 연출 틀: 두루마리에서 골라 보면 본 것으로 적히고 목록에서 빠진다(계승은 할 때까지 남음) {nt3}')
        check(not nt4['open'] and ('까치' in nt4['tx'] or '계승' in nt4['tx']) and nt4['lite'] and rv >= 1 and nt5['btn'], f'알림 연출 줄이기: 인물 대신 한 줄 띠로만 알리고, [정보] → 알림 다시 보기로 지난 알림을 다시 본다 {nt4} {rv} {nt5}')

        # 6-7) 탈것: 지난 이야기 보상으로 받기, 마구간(엽전)·고삐 조각으로 얻기, 별 올리기, 타면 걷기·능력
        mt = await page.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true;
          const st0 = G.heroStep(), atk0 = G.ST.atk; G.mountCatchUp(); const own = Object.keys(S.mount.own).sort();
          S.gold = 1e300; const bd = G.buyMount('donkey'); S.mount.piece = 100; const bc = G.buyMount('cheolli'); const su = G.mountStarUp('girin');
          G.rideMount('girin'); G.refreshStats();
          return {own, bd, bc, su, star: S.mount.star.girin, ride: S.mount.ride, st0, st1: G.heroStep(), atk0, atk1: G.ST.atk, col: G.mountCol(), cdr: G.rideAb('cdr')}; }""")
        check(all(k in mt['own'] for k in ['kwaha', 'eunglong', 'haetae', 'baekrok', 'girin']) and mt['bd'] and mt['bc'] and mt['su'] and mt['star'] == 1,
              f'탈것: 이야기에서 받은 탈것이 채워지고, 마구간·고삐 조각으로 얻고, 별을 올린다 {mt}')
        check(mt['ride'] == 'girin' and mt['st1'] < mt['st0'] * 0.7 and mt['atk1'] > mt['atk0'] and mt['cdr'] > 12,
              f'탈것: 기린을 타면 걷기가 빨라지고 공격력(모음 효과)·재사용 줄이기가 붙는다 {mt}')
        # 6-8) 마을 부탁 100개: 세계별 개수, 이야기 진행에 맞춰 열림, 곤륜 부탁은 보상이 크고 고삐 조각도
        sq = await page.evaluate("""() => { const G = window.__game, S = G.S, m0 = S.quest.main;
          const cnt = [0, 1, 2, 3, 4].map(w => G.SUB_Q.filter(q => q.w === w).length);
          const openAt = n => { S.quest.main = n; return G.SUB_Q.filter(q => G.subOpen(q)).length; };
          const o0 = openAt(0), o1 = openAt(G.PART1_END), o2 = openAt(G.PART2_END), o3 = openAt(G.MAIN_Q.length);
          S.quest.main = m0; S.sub.act = {}; delete S.sub.done.z1; const g0 = S.gems, p0 = S.mount.piece, d0 = S.dust;
          G.acceptSub('z1'); S.rec.kills += 1500; G.claimSub('z1'); const ok = !!S.sub.done.z1;
          return {cnt, o0, o1, o2, o3, ok, gem: S.gems - g0, piece: S.mount.piece - p0, dust: S.dust - d0, kmax: Math.max(...G.SUB_Q.filter(q => q.c === 'kills').map(q => q.n))}; }""")
        check(sq['cnt'] == [10, 10, 10, 30, 40] and sq['o0'] == 1 and 30 <= sq['o1'] <= 31 and 60 <= sq['o2'] <= 62 and sq['o3'] == 100 and sq['kmax'] <= 1500,
              f'마을 부탁 100개: 이승 10·저승 10·천계 10·부상 30·곤륜 40, 이야기 진행에 맞춰 열린다 {sq}')
        check(sq['ok'] and sq['gem'] >= 6000 and sq['piece'] >= 2 and sq['dust'] > 0, f'마을 부탁: 곤륜 부탁은 보석·쇳가루·고삐 조각을 크게 준다 {sq}')
        ac = await page.evaluate("""() => { const G = window.__game, S = G.S, q = G.SUB_Q.find(x => x.k === 'f6'); S.sub.act = {}; delete S.sub.done.f6;
          S.refine.weapon.t = 0; S.refine.weapon.lv = 12; const g0 = S.gems; G.acceptSub('f6'); return {done: !!S.sub.done.f6, act: !!S.sub.act.f6, gems: S.gems - g0, c: q.c, n: q.n}; }""")
        check(ac['done'] and not ac['act'] and ac['gems'] > 0 and ac['c'] == 'refW', f'마을 부탁: 이미 이룬 재련 단계면 받자마자 저절로 끝난다 {ac}')
        # 6-8b) 마을 부탁 가볍게·막히지 않게(지나온 땅은 바로 완료·보스 부탁은 무엇이든·2시간 뒤 완료)·치명타 100% 넘침
        lt = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          const f3 = G.SUB_Q.find(x => x.k === 'f3'), light = f3.n0 === 3 && f3.n === 2 && f3.story.includes('2번');
          const kmax = Math.max(...G.SUB_Q.filter(q => q.c === 'kills').map(q => q.n));
          S.sub.act = {}; delete S.sub.done.f3; S.world = 1; G.acceptSub('f3'); const past = !!S.sub.done.f3 && !S.sub.act.f3;
          S.world = 0; S.quest.main = G.MAIN_Q.findIndex(q => q.ch === G.subCh(f3)); S.sub.act = {}; delete S.sub.done.f3; G.acceptSub('f3'); const p0 = G.subProg(f3);
          S.vault = {day:'', n:0}; const b0 = S.rec.bossAll, r0 = S.rec.raidAll; G.startVault(); G.raid.boss.hp = 1e-9; for (let i = 0; i < 400 && G.raid; i++) G.update(0.05);
          const viaVault = S.rec.bossAll === b0 + 1 && S.rec.raidAll === r0 + 1 && G.subProg(f3) === p0 + 1;
          const f1 = G.SUB_Q.find(x => x.c === 'kills' && x.w === 0 && x.k !== 'f3'), ch = G.MAIN_Q.findIndex(q => q.ch === G.subCh(f1));
          S.quest.main = ch; S.sub.act = {}; delete S.sub.done[f1.k]; G.acceptSub(f1.k); S.rec.play += 99999; const before = G.subProg(f1) < f1.n && !!S.sub.act[f1.k];
          S.quest.main = G.MAIN_Q.findIndex(q => q.ch > G.subCh(f1)); const patient = G.subProg(f1) >= f1.n;
          S.up.crit = 300; G.refreshStats(); const crit = G.ST.crit === 1 && G.ST.critOver > 0.5, cd = G.ST.critDmg;
          S.up.crit = 100; G.refreshStats(); const cdLow = G.ST.critDmg;
          Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.refreshStats();
          return {light, kmax, past, viaVault, before, patient, crit, cdUp: cd > cdLow}; }""")
        check(lt['light'] and lt['kmax'] <= 600 and lt['past'] and lt['viaVault'] and lt['before'] and lt['patient'],
              f'마을 부탁: 가볍게(보스 3→2번·처치 600마리 이하), 지나온 땅의 부탁은 바로 완료, 보물 동굴도 보스로 셈, 그 장을 하는 중엔 꼭 해야 하고 장을 마치면 완료 {lt}')
        check(lt['crit'] and lt['cdUp'], f'치명타 확률은 100%에서 멈추고 넘친 만큼 치명타 피해가 오른다 {lt}')
        # 6-8c) 조합 공방 재료 지키기: 일괄 합성·갈기가 다음 비전 갑옷에 드는 희귀 장비 4개는 남긴다
        ck = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          const have = () => S.gear.armor.count.slice(8, 12).reduce((a, b) => a + b, 0);
          S.world = 0; S.craft.a.t = 2; S.gear.armor.count = Array(20).fill(0); S.gear.armor.count[8] = 9; S.gear.armor.seen[8] = true; S.equip.armor = -1;
          G.mergeAll('armor'); const afterMerge = have();
          S.gear.armor.count[8] = 9; S.gear.armor.count[9] = 0; S.equip.armor = 16; S.gear.armor.count[16] = 1; G.grindGear('armor', 3); const afterGrind = have();
          S.craft.a.t = 9; S.gear.armor.count[8] = 9; S.equip.armor = -1; G.mergeAll('armor'); const free = have();
          Object.assign(S, JSON.parse(keep)); G.refreshStats();
          return {afterMerge, afterGrind, free}; }""")   # 이승 기준(뒤 땅에서는 이승 조합식에 장비가 안 듦)
        check(ck['afterMerge'] >= 4 and ck['afterGrind'] == 4 and ck['free'] < 4, f'일괄 합성·갈기는 조합 공방에 드는 장비(희귀 4개)를 남기고, 조합을 다 하면 모두 합성한다 {ck}')
        # 6-8d) 자동 기술 순서: 보스 앞에서 공격력 버프·약점이 먼저, 0.1초 간격으로 하나씩
        ao = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          if (G.market) G.leaveMarket();
          G.setClass('musa'); S.world = 0; S.level = 100; S.job = 2; S.mode = 'auto'; S.skManual = {}; S.bossAuto = true; for (const k in S.skills) S.skills[k] = 5; S.skSetMan = true; S.skSet = [2, 5, 6, 7, 1, 0];   // 전투 칸 6개에 버프·약점을 끼움
          G.setStage(20); G.refreshStats(); G.hero.hp = G.ST.maxHp;
          S.kills = 0; S.autoBoss = false; const tough = () => { for (const m of G.mobs) if (!m.dead){ m.maxHp = m.hp = 1e300; m.atk = 0; } };
          for (let i = 0; i < 300 && !G.hero.engaged; i++){ G.update(0.05); tough(); for (const k in G.skillCd) G.skillCd[k] = 99; }
          for (const k in G.skillCd) G.skillCd[k] = 0;
          const order = []; for (let i = 0; i < 12; i++){ G.update(0.05); tough(); for (const k in G.skillCd) if (G.skillCd[k] > 0.5 && !order.includes(k)) order.push(k); }
          const h = G.hero, nm = G.mobs.filter(m => !m.dead).map(m => Math.abs(m.tx - h.tx) + Math.abs(m.ty - h.ty));
          const diag = {mobs: nm.length, near: Math.min(...nm), eng: h.engaged, dead: h.dead, moving: h.moving, sd: h.stepDur, mt: h.mt, goal: h.goal, hold: h.holdT, dodge: h.dodgeT, roll: h.rollT, tg: !!h.target, pos: [h.tx, h.ty], cut: !!G.cut, mk: !!G.market, mode: S.mode, ride: S.mount.ride};
          Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.refreshStats();
          return {order, diag}; }""")
        check([x for x in ao['order'] if x != 'party'][:2] == ['roar', 'mark'] and 3 <= len(ao['order']) <= 8,   # (44) 기술을 모두 쓰면 파티 버프도 먼저 걸림
              f'자동 기술: 보스 앞에서 공격력 버프·약점을 먼저 쓰고 0.1초 간격으로 하나씩 쓴다 {ao}')
        # 6-8e) 숫돌 10+1·배럭 효과·만렙 경험치 모으기·단계 보스/레이드 이야기·레벨 문
        nw = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true; G.gateOff = false;
          S.gems = 1000; const w0 = S.inv.whet; G.buyShop('whet10'); const whet = S.inv.whet - w0, paid = 1000 - S.gems;
          const A = G.REG.accounts[G.session.acc], n0 = A.chars.length; G.refreshStats(); const atk0 = G.ST.atk, g0 = G.barrack().gain;
          A.chars.push({cid:'zz_test', name:'배럭', cls:'doin', level:400, cum:700, world:3}); G.refreshStats();
          const br = G.barrack(), atkUp = G.ST.atk / atk0;
          const keepCh = A.chars.slice(); A.chars = A.chars.filter(c => c.cid === G.session.cid || c.cid === 'zz_test');   // 나 + 시험 캐릭터만 앞 칸에 두고 센다
          for (let i = 0; i < 4; i++) A.chars.push({cid:'zz_test' + i, name:'배럭' + i, cls:'doin', level:400, cum:900, world:4}); G.refreshStats(); const br6 = G.barrack().gain;   // 6칸: 다른 캐릭터 5명
          for (let i = 0; i < 4; i++) A.chars.push({cid:'zz_test1' + i, name:'칸' + i, cls:'doin', level:400, cum:900, world:4}); G.refreshStats(); const br10 = G.barrack().gain;   // 10칸: 7~10번째는 더하지 않는다
          A.chars = keepCh; A.chars = A.chars.filter(c => !c.cid.startsWith('zz_test')); G.refreshStats();
          S.world = 0; S.level = 100; S.exp = 0; S.expBank = 0; G.gainExp(G.expNeed(100) * 10);
          const bank = S.expBank; S.world = 1; S.level = 1; const up = G.useExpBank(); const bankAfter = S.expBank, lvAfter = S.level;
          S.world = 0; S.level = 1; S.quest.main = 0; const g1 = G.stageGate(), b1 = G.bossGate(25).ok, b2 = G.bossGate(3).ok;
          S.level = 5; const lvGate = !G.bossGate(15).ok && G.bossGate(15).why.includes('Lv');
          S.world = 1; S.level = 200; S.raid.first = {}; S.quest.main = G.MAIN_Q.findIndex(q => q.key === 'h0'); const rOpen = [G.raidUnlockedBase(), G.raidUnlocked()];
          S.quest.main = G.MAIN_Q.length + 3; const free = G.stageGate();
          Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.refreshStats(); G.gateOff = true;
          return {whet, paid, n0, stat: br.stat, gain: br.gain - g0, br6, br10, atkUp: +atkUp.toFixed(3), bank: +bank.toFixed(2), up, bankAfter, lvAfter, g1, b1, b2, lvGate, rOpen, free: free === Infinity}; }""")
        check(nw['whet'] == 11 and nw['paid'] == 250, f'상점: 숫돌 10+1 묶음은 250보석에 11개 {nw}')
        check(nw['stat'] == 14 and abs(nw['atkUp'] - 1.14) < 0.02 and 6 <= nw['gain'] <= 7, f'배럭 효과: 다른 캐릭터(누적 Lv700)가 있으면 공격력·체력 +14%(50레벨마다 1%), 엽전·경험치 +6%(한 명당 몫 0.7배) {nw}')
        check(34 <= nw['br6'] <= 36, f'배럭 효과(캐릭터 6칸): 다른 캐릭터 5명이 모두 높아도 엽전 +35%까지(예전 4칸 최대 30%의 +20% 안쪽) {nw["br6"]}')
        check(nw['br10'] == nw['br6'], f'배럭 효과(캐릭터 10칸): 7~10번째 칸 캐릭터는 더 올리지 않는다(6칸일 때와 같다) {nw["br10"]} {nw["br6"]}')
        check(9.5 <= nw['bank'] <= 10.5 and nw['up'] >= 2 and nw['bankAfter'] == 0, f'만렙 경험치: 만렙에서 버려지던 경험치를 모아 두고 환생 뒤 30%를 레벨로 돌려준다 {nw}')
        check(nw['g1'] == 21 and not nw['b1'] and nw['b2'] and nw['lvGate'] and nw['rOpen'] == [10, 1] and nw['free'],
              f'이야기·레벨 문: 단계 보스는 이야기 진행과 레벨에 맞춰, 저승 레이드는 그 레이드 퀘스트에 닿아야 열린다 {nw}')
        # 6-8f) 별호·급보
        te = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.title = {own:{}, eq:''}; S.rec.kills = 12000; G.titleCheck(); const own = !!S.title.own.hunt1, eq = S.title.eq ? 'hunt1' : '';
          S.title.eq = 'hunt1'; G.refreshStats(); const a1 = G.ST.atk; S.title.eq = ''; G.refreshStats(); const a0 = G.ST.atk;
          G.setStage(Math.max(1, S.stage)); G.evtT = 0; const e0 = S.rec.events || 0;
          // 손님이 나타나는 때는 단계 보스·빈 자리 같은 사정에 따라 달라서 몇 걸음 안에 안 나타나기도 한다 → 나타날 때까지(최대 30초) 시계를 0으로 맞추며 기다린다. 확률 규칙(간격·종류)은 아래 EVTS·EVT 수식 점검이 따로 본다
          let spawned = false; for (let i = 0; i < 600 && !spawned; i++){ G.evtT = 0; G.update(0.05); G.hero.hp = G.ST.maxHp; spawned = G.mobs.some(m => m.evt); }
          for (let i = 0; i < 900 && G.mobs.some(m => m.evt && !m.dead); i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; }
          const caught = (S.rec.events || 0) > e0 || !G.mobs.some(m => m.evt && !m.dead);
          Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.refreshStats();
          return {own, eq, atkUp: +(a1 / a0).toFixed(3), spawned, caught}; }""")
        check(te['own'] and te['eq'] == 'hunt1' and te['atkUp'] > 1.02 and te['spawned'] and te['caught'],
              f'별호: 몬스터 1만 마리면 「도깨비 사냥꾼」을 얻어 달고 공격력이 오르고, 급보 손님이 나타나 잡히거나 사라진다 {te}')
        # 6-8g) 백귀야행: 60초 동안 요괴 떼를 잡고, 그 수만큼 보상. 단계·처치 수(보스까지)는 그대로, 하루 2번
        pr = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.parade = {day:'', n:0, best:0}; G.setStage(Math.max(1, S.stage)); S.gold = 0; S.dust = 0; const st0 = S.stage, k0 = S.kills, left0 = G.paradeLeft(), g0 = S.gold, d0 = S.dust;
          G.startParade(); const on = !!G.parade;
          for (let i = 0; i < 1400 && G.parade; i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; }
          const out = {on, done: !G.parade, best: S.parade.best, left: [left0, G.paradeLeft()], stage: S.stage === st0, kills: S.kills === k0,
            gold: S.gold > g0, dust: S.dust > d0};
          Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.refreshStats(); return out; }""")
        check(pr['on'] and pr['done'] and pr['best'] > 0 and pr['left'] == [2, 1] and pr['stage'] and pr['kills'] and pr['gold'] and pr['dust'],
              f'백귀야행: 60초 동안 요괴를 잡고 잡은 수만큼 엽전·쇳가루, 단계·보스까지 처치 수는 그대로, 하루 2번 {pr}')
        # 6-8h) 곤륜·부상 아바타(상자는 그 땅에 가야), 갈림길(고르면 별호·원한 조각), 원한 조각은 부상부터, 결이야기(넋 힘·모음 효과)
        fk = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.world = 0; const pool0 = G.avBoxPool().length, g0 = G.gainGrudge(5, true);
          G.setWorld(3); const pool3 = G.avBoxPool().length; S.av.own = {}; S.quest.main = G.MAIN_Q.length; G.mountCatchUp(); const avs = ['c_dorong', 'p_kunlun', 'q_peach', 'c_ose', 'p_magpie'].every(k => S.av.own[k]);
          S.fork = {}; S.grudge = 0; S.title.own = {}; S.title.eq = ''; const pend = G.forkPending().map(f => f.k).join();
          const ok = G.forkPick('snow', 1), again = G.forkPick('snow', 0); G.titleCheck();
          const fork = {snow: S.fork.snow, tB: !!S.title.own.f_snowB, tA: !!S.title.own.f_snowA, grudge: S.grudge, left: G.forkPending().map(f => f.k).join()};
          S.soul.own = {}; S.soul.star = {}; S.soul.bond = {}; G.giveSoul('ondal', true); const k0 = G.soulK('ondal'), c0 = G.soulCol();
          S.grudge = 99; const b = [G.bondUp('ondal'), G.bondUp('ondal'), G.bondUp('ondal'), G.bondUp('ondal')];
          const bond = {b, lv: G.soulBond('ondal'), left: S.grudge, k: +(G.soulK('ondal') / k0).toFixed(2), col: +(G.soulCol() / c0).toFixed(2), lines: G.SOULS.every(x => (G.SOUL_BOND[x.k] || []).length === 3)};
          Object.assign(S, JSON.parse(keep)); G.setWorld(S.world); G.setStage(S.stage); G.refreshStats();
          return {pool0, pool3, g0, avs, pend, ok, again, fork, bond}; }""")
        check(fk['pool3'] - fk['pool0'] == 3 and fk['avs'] and fk['g0'] == 0, f'곤륜·부상 아바타: 상자 아바타는 그 땅에 가야 나오고, 지난 이야기의 아바타는 들어올 때 받는다. 원한 조각은 부상부터 {fk}')
        check(fk['pend'] == 'snow,tower,yama' and fk['ok'] and not fk['again'] and fk['fork']['snow'] == 1 and fk['fork']['tB'] and not fk['fork']['tA'] and fk['fork']['grudge'] == 20 and fk['fork']['left'] == 'tower,yama',
              f'갈림길: 지나온 갈림길을 고르면 그 길의 별호와 원한 조각 20, 다시 고를 수 없다 {fk}')
        check(fk['bond']['b'] == [True, True, False, False] and fk['bond']['lv'] == 2 and fk['bond']['left'] == 59 and fk['bond']['k'] == 1.3 and fk['bond']['col'] == 2.0 and fk['bond']['lines'],
              f'결이야기: 원한 조각 10·30·60으로 마디마다 넋의 힘 +15%·모음 효과 +50% {fk}')
        # 6-8i) 수호신: 전직·환생으로 열리고, 엽전으로 올리고, 모신 것은 전부·나머지는 30%
        gd = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.job = 0; S.reb.n = 0; S.world = 0; S.guard = {lv:{}, on:''}; S.gold = 0; const lock = !G.guardUp('seongju');
          S.job = 1; S.reb.n = 1; S.gold = 1e300; G.refreshStats(); const a0 = G.ST.atk, h0 = G.ST.maxHp;
          for (let i = 0; i < 25; i++){ G.guardUp('jowang'); G.guardUp('seongju'); } const noTeo = !G.guardUp('teoju');
          G.guardSet('jowang'); G.refreshStats(); const a1 = G.ST.atk / a0, h1 = G.ST.maxHp / h0;
          const out = {lock, noTeo, lv: [G.guardLv('jowang'), G.guardLv('seongju')], on: S.guard.on, atk: +a1.toFixed(3), hp: +h1.toFixed(3)};
          Object.assign(S, JSON.parse(keep)); G.setWorld(S.world); G.setStage(S.stage); G.refreshStats(); return out; }""")
        check(gd['lock'] and gd['noTeo'] and gd['lv'] == [20, 20] and gd['on'] == 'jowang' and gd['atk'] == 1.3 and gd['hp'] == 1.12,
              f'수호신: 1차 전직 뒤 성주신, 첫 환생 뒤 조왕신. Lv20 조왕신을 모시면 공격력 +30%, 안 모신 성주신은 체력 +40%의 30% {gd}')
        # 6-8j) 목걸이(부상부터 보스 피해)·패옥(곤륜부터 경험치·엽전), 각인 강화(조합 단계 + 1까지, 재료·보석)
        ac = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.world = 0; const lock = !G.accOpen('neck') && !G.accOpen('pae'); G.accLuck = 1e6; S.acc.neck = {g:-1, p:0}; S.acc.pae = {g:-1, p:0}; G.rollAcc(true); const noDrop = S.acc.neck.g < 0;
          G.setWorld(3); S.stage = 30; G.rollAcc(true); const drop3 = S.acc.neck.g >= 0 && S.acc.pae.g < 0; G.accLuck = 1;
          S.acc.neck = {g:-1, p:0}; S.acc.pae = {g:-1, p:0}; G.refreshStats(); const gm0 = G.gainMul('gold');
          G.giveAcc('pae', 2); const gm1 = G.gainMul('gold');
          S.craft.w = {t:2, e:'power', e2:'', f:0, el:0}; S.mat.m2 = 1000; S.mat.m0 = 1000; S.gems = 1e6; G.refreshStats(); const e0 = G.craftEff('power');
          const ups = [0, 1, 2, 3].map(() => G.engrUp('w')); const e1 = G.craftEff('power');
          const out = {lock, noDrop, drop3, pae: S.acc.pae.p, gain: +(gm1 / gm0).toFixed(3), ups, el: G.engrLv('w'), eff: +(e1 / e0).toFixed(2)};
          G.accLuck = 1; Object.assign(S, JSON.parse(keep)); G.setWorld(S.world); G.setStage(S.stage); G.refreshStats(); return out; }""")
        check(ac['lock'] and ac['noDrop'] and ac['drop3'] and ac['pae'] > 0 and ac['gain'] > 1.05,
              f'목걸이·패옥: 1부엔 안 나오고 부상부터 목걸이(곤륜부터 패옥), 패옥은 경험치·엽전을 올린다 {ac}')
        check(ac['ups'] == [True, True, True, False] and ac['el'] == 3 and ac['eff'] == 1.3, f'각인 강화: 조합 단계 + 1까지, 단계마다 각인 효과 +10% {ac}')
        # 6-8k) 신화·태초 각성: 부상부터 전설 장비를 깨우면 장착 효과 ×1.5, 곤륜부터 ×2.2. 전설이 아니면 꺼짐
        asc = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          S.asc = {weapon:0, armor:0}; S.world = 2; S.equip.weapon = 19; S.mythShard = 1000; S.grudge = 1000; S.mat.m2 = 1000; const no2 = !G.ascend('weapon');
          G.setWorld(3); const p0 = G.gearPct('weapon'); const ok1 = G.ascend('weapon'), p1 = G.gearPct('weapon'), no3 = !G.ascend('weapon');
          G.setWorld(4); const ok2 = G.ascend('weapon'), p2 = G.gearPct('weapon'), g2 = G.gearG('weapon');
          S.equip.weapon = 15; const off = G.ascMul('weapon') === 1 && G.gearG('weapon') === 3;
          const out = {no2, ok1, no3, ok2, r1: +((p1 - G.ownedPct('weapon')) / (p0 - G.ownedPct('weapon'))).toFixed(2), g2, off, left: [S.mythShard, S.grudge]};
          Object.assign(S, JSON.parse(keep)); G.setWorld(S.world); G.setStage(S.stage); G.refreshStats(); return out; }""")
        check(asc['no2'] and asc['ok1'] and asc['no3'] and asc['ok2'] and asc['r1'] == 1.5 and asc['g2'] == 6 and asc['off'] and asc['left'] == [940, 600],
              f'신화·태초 각성: 부상에서 신화(×1.5), 곤륜에서 태초, 전설 장비를 낄 때만 켜진다 {asc}')
        # 6-8l) 부상·곤륜 펫 8마리: 1부엔 소환에 안 나오고, 그 땅에 가면 같은 등급 후보에 더해진다
        np_ = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S); G.quiet = true;
          const idx = d => G.PETS.findIndex(p => p.draw === d), cnt = (w, n) => { S.world = w; const c = {}; for (let i = 0; i < n; i++){ const k = G.rollPet(); c[k] = (c[k] || 0) + 1; } return c; };
          const c0 = cnt(0, 4000), c4 = cnt(4, 6000);
          const newIdx = ['kitsu', 'kama', 'tanuki', 'kappa', 'luan', 'aojiao', 'okto', 'qingniao'].map(idx);
          const imgs = newIdx.every(i => typeof G.petImg(i) === 'string' && G.petImg(i).length > 100);
          const out = {n: G.PETS.length, none0: newIdx.every(i => !c0[i]), some4: newIdx.filter(i => c4[i]).length, imgs};
          Object.assign(S, JSON.parse(keep)); G.setWorld(S.world); G.refreshStats(); return out; }""")
        # 2026-11-29 6부: 새 펫 「새벽 장닭」(버들골) 하나가 늘어 펫 전체 39 → 40마리(이 점검이 보는 곤륜·부상 새 펫 8마리는 그대로)
        # 2026-11-30 6부: 새 펫 「눈벌 큰 삽살개」(눈벌) 하나가 더 늘어 40 → 41마리
        check(np_['n'] == 41 and np_['none0'] and np_['some4'] >= 6 and np_['imgs'], f'부상·곤륜 펫: 1부 소환엔 안 나오고 곤륜에선 새 펫들이 나온다(그림도 그려짐) {np_}')
        # 6-8m) 퀘스트 창: 오늘의 할 일 보상을 받아도 창이 닫히지 않는다(사용자 요청)
        await page.evaluate("""() => { const G = window.__game, S = G.S; G.dailyCheck(); S.quest.dgot = []; for (const d of G.DAILY) S.quest.dp[d.key] = d.goal; G.quiet = false; G.buildTab('quest'); }""")
        await page.wait_for_timeout(200); await page.click('[data-qv=daily]'); await page.wait_for_timeout(200)
        g0 = await page.evaluate("() => window.__game.S.gems")
        await page.click('.qdaily .qrow .btn'); await page.wait_for_timeout(300)
        qs = await page.evaluate("() => ({open: !document.querySelector('#page').hidden, got: window.__game.S.quest.dgot.length, gems: window.__game.S.gems})")
        check(qs['open'] and qs['got'] == 1 and qs['gems'] > g0, f'퀘스트 창: 오늘의 할 일 보상을 받아도 퀘스트 창에 그대로 있다 {qs}')
        await page.evaluate("() => { const G = window.__game; G.closePage(); G.quiet = true; }")
        # 6-8n) 곤륜 저장을 다시 불러와도 곤륜 그대로(예전엔 이승 Lv100으로 바뀜), 이미 바뀐 저장은 곤륜 기록으로 되돌림
        kf = await page.evaluate("""() => { const G = window.__game, S = G.S;
          const a = G.mergeState(Object.assign(JSON.parse(JSON.stringify(S)), {world:4, level:455, stage:40, maxStage:42, best:Object.assign({}, S.best, {s4:42, l4:455})}));
          const b = G.mergeState(Object.assign(JSON.parse(JSON.stringify(S)), {world:0, level:100, stage:63, maxStage:70, best:Object.assign({}, S.best, {s4:63, l4:475, l0:475})}));
          return {a:[a.world, a.level, a.maxStage], b:[b.world, b.level, b.maxStage, b.stage, b.best.l0, !!b.kunlunFix]}; }""")
        check(kf['a'] == [4, 455, 42] and kf['b'][:4] == [4, 475, 63, 63] and kf['b'][4] <= 100 and kf['b'][5],
              f'곤륜 저장: 다시 불러와도 곤륜 그대로이고, 예전에 이승으로 바뀐 저장은 곤륜 기록으로 되돌린다 {kf}')
        # 6-9) 가방·장터: 약한 장신구는 가방으로, 끼면 바꿔 끼고 옛것은 가방으로, 안 쓰는 것 팔기, NPC 상인, 장터 마을 들어갔다 나오기
        bg = await page.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; S.bag = []; S.acc.ring = {g:3, p:500};
          G.giveAccX('ring', 0); const inBag = S.bag.length === 1 && S.bag[0].k === 'ring';
          G.bagAdd({t:'acc', k:'ring', g:4, p:900}, true); const up = S.bag.find(x => x.p === 900); G.bagEquip(up.id);
          const swapped = S.acc.ring.p === 900 && S.bag.some(x => x.p === 500);
          const g0 = S.gems; const sold = G.bagSellWorse(); const leftBag = S.bag.length;
          S.gems = 1e6; S.mkNpc = {day:'', got:[]}; G.npcLuck = 0; const o = G.npcOffers(); const nb = G.npcBuy(2); const nb2 = G.npcBuy(2); G.npcLuck = null;
          G.enterMarket(); const inMk = !!G.market && G.mobs.length === 0; for (let i = 0; i < 40; i++) G.update(0.05); const noMobs = G.mobs.length === 0;
          G.leaveMarket(); let back = false; for (let i = 0; i < 300 && !back; i++){ G.update(0.05); back = !G.market && G.mobs.length > 0; }   // 몬스터가 다시 나오는 때는 우연(0.6초 + 간격)이라 나올 때까지(최대 15초) 기다린다
          return {inBag, swapped, sold: sold.n, gemsUp: S.gems > 0, leftBag, offers: o.length, nb, nb2: nb2.err, myth: S.bag.some(x => x.t === 'myth'), inMk, noMobs, back}; }""")
        check(bg['inBag'] and bg['swapped'] and bg['sold'] == 2 and bg['leftBag'] == 0, f'가방: 약한 장신구는 가방으로, 끼면 옛것이 가방으로, 안 쓰는 것은 팔린다 {bg}')
        check(bg['offers'] == 5 and bg['nb'] == {'ok': True} and bg['nb2'] == 'gone' and bg['myth'] and bg['inMk'] and bg['noMobs'] and bg['back'],
              f'장터: NPC 상인은 날마다 하나씩, 장터 마을에서는 사냥이 멈추고 나오면 다시 사냥 {bg}')
        # 6-9a) NPC 상인: 12시간마다 바뀌고, 아주 낮은 확률로 귀한 물건(전설 치장·전설 장신구) 하나를 보석 2,000에
        nr = await page.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true;
          G.npcLuck = 0; const n0 = G.npcOffers().length, s0 = G.npcSlot(), o0 = JSON.stringify(G.npcOffers());
          const same = o0 === JSON.stringify(G.npcOffers());
          G.addTime(G.npcLeft() + 60000); const s1 = G.npcSlot(), o1 = JSON.stringify(G.npcOffers());
          G.npcLuck = 100; const r = G.npcOffers()[5];
          S.gems = 5000; S.mkNpc = {day:'', got:[]}; S.bag = []; const g0 = S.gems; const nb = G.npcBuy(5), paid = g0 - S.gems, nb2 = G.npcBuy(5);
          const got = r.it.t === 'acc' ? (S.acc[r.it.k].g === 4 && S.acc[r.it.k].p === r.it.p) || S.bag.some(x => x.t === 'acc' && x.g === 4 && x.p === r.it.p)
            : Object.values(S.skin.eq).concat(S.skin.inv).some(x => x.c === r.it.c && x.g === 4);
          G.npcLuck = null; G.closePage && G.closePage();
          return {n0, same, changed: s0 !== s1 && o0 !== o1, rare: !!r.rare, price: r.price, t: r.it.t, g: r.it.g, nb, paid, nb2: nb2.err, got}; }""")
        check(nr['n0'] == 5 and nr['same'] and nr['changed'] and nr['rare'] and nr['price'] == 2000 and nr['g'] == 4 and nr['nb'] == {'ok': True} and nr['paid'] == 2000 and nr['nb2'] == 'gone' and nr['got'],
              f'장터 상인: 12시간마다 목록이 바뀌고(같은 때엔 그대로), 귀한 물건(전설)은 보석 2,000에 하나만 {nr}')
        # 6-9b) 눌러서 움직이기: 장터에서 누른 칸까지 그림도 따라 걷고, 사냥터에서 땅을 누르면 그 칸으로 가서(반자동) 잠시 버티고, 몬스터를 누르면 그 몬스터를 노린다
        tp = await page.evaluate("""() => { const G = window.__game, S = G.S, h = G.hero; G.quiet = true;
          const at = (tx, ty) => { const rc = document.getElementById('cv').getBoundingClientRect(); const x = 222 + (tx - ty) * 9, y = 40 + (tx + ty) * 4.5;
            return {clientX: rc.left + (x - G.camX) * G.scale, clientY: rc.top + (y - G.camY) * G.scale}; };
          G.enterMarket(); for (let i = 0; i < 10; i++) G.update(0.05);
          const x0 = h.x; document.getElementById('cv').dispatchEvent(new MouseEvent('click', Object.assign({bubbles: true}, at(h.tx - 4, h.ty + 2))));
          const goal = G.market.goal && G.market.goal.slice(); for (let i = 0; i < 400 && !(goal && h.tx === goal[0] && h.ty === goal[1] && !h.moving); i++) G.update(0.05);   // 걸음 빠르기는 직업·장비마다 달라 도착할 때까지(최대 20초)
          const mkMoved = h.x !== x0 && h.tx === goal[0] && h.ty === goal[1];
          G.leaveMarket(); S.mode = 'semi'; for (let i = 0; i < 20; i++) G.update(0.05);
          for (const m of G.mobs) m.dead = true; G.update(0.05);
          const gx = h.tx + 3, gy = h.ty - 2; G.fieldClick(at(gx, gy)); const fg = !!h.goal;
          for (let i = 0; i < 400 && !(h.tx === gx && h.ty === gy && h.holdT > 0); i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; } const arrived = h.tx === gx && h.ty === gy && h.holdT > 2;
          for (let i = 0; i < 40; i++) G.update(0.2);
          let picked = false;   // 걷는 중인 몬스터는 칸 자리와 그림 자리가 반 칸쯤 어긋나 빗나갈 수 있고, 몬스터가 아직 안 나왔을 수도 있다 — 몬스터 그림이 실제로 서 있는 자리(m.x·m.y)를 누르고, 안 되면 시간을 조금 보내며 최대 40번 다시 해 본다
          G.hero.hp = G.ST.maxHp;
          for (let k = 0; k < 40 && !picked; k++){ const L = G.mobs.filter(q => !q.dead && q.spawnT <= 0 && !q.moving), m = L[0] || G.mobs.find(q => !q.dead && q.spawnT <= 0);
            if (m){ const rc = document.getElementById('cv').getBoundingClientRect();
              G.fieldClick({clientX: rc.left + (m.x - G.camX) * G.scale, clientY: rc.top + (m.y - 4 - G.camY) * G.scale}); picked = !!(h.target && !h.target.dead); }   // 겹친 몬스터를 골라도 됨
            if (!picked) for (let i = 0; i < 6; i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; } }
          S.mode = 'auto'; return {goal, mkMoved, fg, arrived, picked}; }""")
        check(tp['mkMoved'] and tp['fg'] and tp['arrived'] and tp['picked'], f'눌러서 움직이기: 장터에서 걸어가고, 사냥터 땅을 누르면 그 칸으로·몬스터를 누르면 그 몬스터를 {tp}')
        # 6-10) 신화 펫·환수: 1부엔 소환에 안 나오고, 부상에 가면 그 땅의 환수(이야기 환수는 빼고)가 소환에 나온다. 보물 동굴·신화 조각. 함께하는 싸움은 늘 자동 기술
        mp = await page.evaluate("""() => { const G = window.__game, S = G.S, w0 = S.world; G.quiet = true;
          S.world = 0; const pool0 = G.mythPetPool().length; S.world = 3; const bk0 = G.PETS.findIndex(p => p.draw === 'baku'), bkLv = S.pets.lv[bk0]; S.pets.lv[bk0] = 0; const pool3 = G.mythPetPool().map(i => G.PETS[i].name); S.pets.lv[bk0] = 1; const pool3own = G.mythPetPool().map(i => G.PETS[i].name); S.pets.lv[bk0] = bkLv;
          S.gems = 1e7; G.petLuck = 400; const r = G.petSummon(1); G.petLuck = null; const got = G.PETS[r[0].i];
          const bk = G.PETS.findIndex(p => p.draw === 'baku'); S.pets.lv[bk] = 0; const gp = G.givePet('baku');
          S.vault = {day:'', n:0}; S.mythShard = 0; const v = G.startVault(); G.raid.boss.hp = 1e-9; for (let i = 0; i < 400 && G.raid; i++) G.update(0.05);
          const shard = S.mythShard; S.mythShard = 30; const cm = G.craftMyth('flute'), shardLeft = S.mythShard;
          S.mode = 'semi'; G.startFight({label:'시험', bossName:'시험 보스', type:'oni', color:'#c83a2a', region:0, party:3, ref:1, g:0}, G.raidParty({party:3, g:0, ref:1}), {hp:1e9, atk:0, aoe:0, time:5});
          const auto = G.coopFight() && G.skAuto(0) && G.skAuto(5); for (let i = 0; i < 200; i++) G.update(0.05); S.mode = 'auto';
          S.world = w0; return {pool0, pool3, pool3own, got: got.g, gotName: got.name, gp, baku: S.pets.lv[bk], v, shard, cm: !!cm, shardLeft, auto}; }""")
        check(mp['pool0'] == 0 and mp['pool3'] == ['뇌수', '아마비에'] and mp['pool3own'] == ['뇌수', '바쿠', '아마비에'] and mp['got'] == 5 and mp['gp'] and mp['baku'] == 1,
              f'신화 펫: 1부엔 안 나오고, 부상에서는 그 땅의 환수가 소환에 나오며 이야기 환수(바쿠)는 이야기 보상으로 얻은 뒤부터 소환에도 나온다 {mp}')
        check(mp['v'] and mp['shard'] >= 4 and mp['cm'] and mp['shardLeft'] == 0 and mp['auto'],
              f'보물 동굴: 이기면 신화 조각, 조각 30개로 신화 보물을 만들고, 함께하는 싸움은 반자동이어도 기술이 자동 {mp}')
        # 6-10b) 보물 동굴 신화 제작 화면: 지금 것이 더 세거나 같으면 회색 안내 + 확인 창(취소하면 조각 그대로, 만들기면 30개 쓰고 가방으로), 더 높으면 확인 창 없이 바로 만들어짐
        VM_UI = r"""async (arg) => { const [mode] = arg, G = window.__game, S = G.S, q = s => document.querySelector(s), w = ms => new Promise(r => setTimeout(r, ms));
          G.quiet = true; G.hideModal(); G.closePage(); G.buildTab('raid'); q('[data-rv="vault"]').click(); await w(350);
          const base = G.mythPower(G.MYTHS.find(m => m.k === 'flute'), G.vaultD());
          S.myth.flute = mode === 'weak' ? base + 50 : mode === 'same' ? base : 0; S.mythShard = 60; S.bag = S.bag || [];
          await w(350);
          const row = q('[data-vmc="flute"]'), o = {txt: row.textContent, gray: row.style.color};
          const bagN = () => (S.bag || []).filter(it => it.t === 'myth' && it.k === 'flute').length;
          const b0 = bagN(); q('[data-vm="flute"]').click(); await w(100);
          o.modal = !q('#modal').hidden; o.mtxt = q('#mBody').textContent;
          if (o.modal){ q('#modal-btn-0').click(); await w(100); o.shardCancel = S.mythShard; o.bagCancel = bagN() - b0; o.curCancel = S.myth.flute;
            q('[data-vm="flute"]').click(); await w(100); q('#modal-btn-1').click(); await w(100); }
          o.shardEnd = S.mythShard; o.bagEnd = bagN() - b0; o.curEnd = S.myth.flute; o.base = base; return o; }"""
        for mode in ('weak', 'same', 'up'):
            vm = await page.evaluate(VM_UI, [mode])
            await page.wait_for_timeout(200)
            if mode == 'weak':
                await page.screenshot(path=str(OUT / '6-10b_신화제작_약함.png'))
            if mode == 'weak' or mode == 'same':
                check(vm['modal'] and '지금 것이 더 세요' in vm['mtxt'] and '더 세서 가방으로 가요' in vm['txt'] and vm['gray'] != '' and vm['shardCancel'] == 60 and vm['bagCancel'] == 0 and vm['shardEnd'] == 30 and vm['bagEnd'] == 1 and vm['curEnd'] == vm['curCancel'],
                      f'신화 제작({mode}): 지금 것이 더 세거나 같으면 회색 안내·확인 창, 취소하면 조각 그대로, 만들기를 누르면 30개 쓰고 가방으로(낀 값 그대로) {vm}')
            else:
                check(not vm['modal'] and '더 세서' not in vm['txt'] and vm['gray'] == '' and vm['shardEnd'] == 30 and vm['curEnd'] == vm['base'],
                      f'신화 제작(up): 더 높게 만들어질 땐 확인 창 없이 바로 만들어지고 안내는 회색이 아님 {vm}')
        # 6-11) 기술 레벨업 미리보기·넋 부름·보스 손컨(붉은 칸·되받기·버팀·큰 살)
        so = await page.evaluate("""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S), H = Object.assign({}, G.HAND); G.quiet = true;
          const g1 = G.skillGain(0, 1).g, gMax = G.SKILLS.every((sk, i) => G.skillGain(i, 5).g > 0);
          S.world = 0; S.soul = {own:{}, star:{}, eq:['', ''], pity:0}; const d0 = G.soulDrop('raid');
          G.setWorld(3); S.stage = 15; S.maxStage = 20; S.level = 320; S.job = 3; S.up.atk = 200; S.up.hp = 400; G.refreshStats();
          S.soul.pity = G.SOUL_PITY - 1; const d1 = G.soulDrop('raid'); const k1 = d1 && d1.k; const d2 = G.giveSoul(k1, true);
          const col = G.soulCol() > 0, eq = G.soulEq().length === 1;
          S.kills = 25; S.autoBoss = true; for (let i = 0; i < 12; i++) G.update(0.05);
          const B = G.patBoss(); B.maxHp = B.hp = 1e40; const lv = G.patLv(B);
          const eqKeep = S.soul.eq.slice(); S.soul.eq = ['', '']; G.soulG = 0;   // 손컨 점검 동안은 넋이 끼어들지 않게(묶기·버팀 깎기)
          // 붉은 칸: 자동 손이 피하면 안 맞고, 못 피하면 맞는다
          const tiles = dodge => { G.HAND.dodge = dodge ? 1 : 0; G.hero.hp = G.ST.maxHp; B.atk = G.ST.maxHp * 0.3; B.stunT = 0; B.pat.grogT = 0; B.pat.tel = null; B.pat.cd = 0.01; B.pat.n = 0;
            const h0 = S.rec.patHits || 0; let seen = false; for (let i = 0; i < 80; i++){ G.update(0.05); const T = B.pat.tel; if (T && T.kind === 'tiles'){ seen = true; if (!dodge){ T.set.add(G.hero.tx + ',' + G.hero.ty); if (G.hero.fx != null) T.set.add(G.hero.fx + ',' + G.hero.fy); } } if (seen && !T) break; }
            return {seen, hit: (S.rec.patHits || 0) > h0}; };
          const tA = tiles(true), tB = tiles(false);
          // 되받기: 단추를 누르면 막고 보스가 묶인다
          B.pat.tel = null; B.pat.cd = 0.01; B.pat.n = 2; G.HAND.counter = 0; let ctr = null;
          for (let i = 0; i < 40 && !ctr; i++){ G.update(0.05); if (B.pat.tel && B.pat.tel.kind === 'counter') ctr = G.handPress(); }
          const stun = B.stunT > 0, counters = S.rec.counters || 0;
          // 버팀: 깎이면 휘청
          B.stunT = 0; B.pat.tel = null; B.pat.stg = 5; G.hero.hp = G.ST.maxHp; B.pat.cd = 99; G.patStg(B, 10);
          const grog = B.pat.grogT > 0; for (let i = 0; i < 100; i++) G.update(0.05); const back = B.pat.grogT <= 0 && B.pat.stg === 100;
          // 큰 살: 못 끊으면 최대 체력의 절반 넘게 깎인다 — 9-4부터 단계 보스·수문장은 「그 단계 평균 버티는 힘의 55%」(= 내 체력의 55% ÷ 버티는 힘 지수 0.25~4)라, 이 시험 용사처럼 그 단계보다 훨씬 단단하면 덜 깎인다
          const tkI = G.tkOn() ? Math.min(4, Math.max(0.25, G.tankIdx())) / G.TANK.bigK : 1;
          B.pat.grogT = 0; B.pat.stg = 100; B.stunT = 0; B.gate = true; B.pat.wipes = [1.01]; B.pat.cd = 99; G.hero.hp = G.ST.maxHp; G.hero.shield = 0;
          for (let i = 0; i < 3; i++) G.update(0.05); const wiping = !!(B.pat.tel && B.pat.tel.kind === 'wipe'); B.pat.stg = 1e9;
          let low = 1; for (let i = 0; i < 140 && B.pat.tel; i++){ G.update(0.05); low = Math.min(low, G.hero.hp / G.ST.maxHp); G.hero.hp = Math.max(G.hero.hp, 1); }
          // 넋 부름: 기운이 차면 넋이 나타나 보스를 친다(자동)
          S.soul.eq = eqKeep;
          B.pat.cd = 99; S.mode = 'auto'; G.soulG = 100; const hp0 = B.hp; let app = false; for (let i = 0; i < 30; i++){ G.update(0.05); if (G.soulApp.length) app = true; }
          const casted = app && G.soulG < 100 && (S.rec.souls || 0) > 0;
          Object.assign(G.HAND, H); Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.refreshStats();
          return {g1: +g1.toFixed(1), gMax, d0, k1: !!k1, star: d2 && d2.star, col, eq, lv, tA, tB, ctr, stun, counters, grog, back, wiping, low: +low.toFixed(2), tkI: +tkI.toFixed(3), casted}; }""")
        check(so['g1'] == 10 and so['gMax'], f'기술 미리보기: 레벨을 올리면 몇 % 세지는지 모든 칸에서 보인다(회오리 Lv1→2 +10%) {so}')
        check(so['d0'] is None and so['k1'] and so['star'] == 1 and so['col'] and so['eq'], f'넋 부름: 1부엔 넋 구슬이 안 나오고, 2부에선 50번 천장·같은 넋은 별·주머니에 저절로 모심 {so}')
        check(so['lv'] == 2 and so['tA']['seen'] and not so['tA']['hit'] and so['tB']['hit'] and so['ctr'] == 'counter' and so['stun'] and so['grog'] and so['back'],
              f'보스 손컨: 붉은 칸(피하면 안 맞고 못 피하면 맞음)·되받기 단추·버팀을 깨면 휘청 {so}')
        check(so['wiping'] and so['low'] <= 1 - 0.55 / so['tkI'] + 0.05 and so['casted'], f'큰 살을 못 끊으면 체력이 크게 깎이고, 넋의 기운이 차면 넋이 나타나 돕는다 {so}')
        await page.evaluate("() => { const G = window.__game; G.quiet = false; G.enterMarket(); }")
        await page.wait_for_timeout(1200)
        await page.screenshot(path=str(OUT / '34_장터마을.png'))
        await page.evaluate("() => window.__game.leaveMarket()")
        await page.evaluate("() => { const G = window.__game; G.quiet = false; if (!document.querySelector('#modal').hidden) G.hideModal(); G.buildTab('gear'); }")
        await page.click('#seg-mount')
        await page.wait_for_timeout(400)
        await page.screenshot(path=str(OUT / '33_탈것.png'))
        await page.evaluate("() => window.__game.closePage()")

        # 7) 도트 그림 모음(펫·몬스터)
        data = await page.evaluate("""() => { const sh = window.__game.sheet(); const rows = [sh.pets.map(p => p[0]).concat(sh.pets.map(p => p[1])), sh.mobs.map(m => m[0])];
          const c = document.createElement('canvas'); c.width = 30 * 22 * 3; c.height = 2 * 30 * 3 + 10; const g = c.getContext('2d'); g.imageSmoothingEnabled = false;
          g.fillStyle = '#5a7a4a'; g.fillRect(0, 0, c.width, c.height);
          return Promise.all(rows.flat().map(u => new Promise(r => { const im = new Image(); im.onload = () => r(im); im.src = u; }))).then(ims => {
            let k = 0; rows.forEach((row, y) => row.forEach((_, x) => { const im = ims[k++]; g.drawImage(im, x * 66 + 4, y * 95 + 6, im.width * 3, im.height * 3); }));
            return c.toDataURL(); }); }""")
        (OUT / '15_도트모음.png').write_bytes(base64.b64decode(data.split(',')[1]))
        await ctx.close()

        # 8) claude.ai 계정 저장 흉내: 기기 A에서 만든 계정·캐릭터를 기기 B(빈 브라우저)에서 불러온다
        ctxA = await browser.new_context(viewport={'width': 844, 'height': 390})
        await ctxA.add_init_script(MOCK_CLAUDE % 'null')
        pa = await ctxA.new_page()
        watch(pa, errors, 'A ')
        await pa.goto(URL)
        await pa.wait_for_selector('#lg-id')
        await signup(pa, 'cloudy', 'abcd', '구름', 'doin')
        await pa.evaluate("() => { const G = window.__game; G.S.level = 17; G.S.gems = 777; }")
        await pa.evaluate("() => { Object.defineProperty(document, 'hidden', {get: () => true, configurable: true}); document.dispatchEvent(new Event('visibilitychange')); }")
        await pa.wait_for_timeout(800)
        store = await pa.evaluate('() => window.__store')
        check(any(k.endswith('/samhan-accounts') for k in store) and any('/samhan-c-cloudy-' in k for k in store), f'계정·캐릭터가 Claude 저장소에 올라간다 {list(store)}')
        await ctxA.close()
        ctxB = await browser.new_context(viewport={'width': 844, 'height': 390})
        await ctxB.add_init_script(MOCK_CLAUDE % json.dumps(store))
        pb = await ctxB.new_page()
        watch(pb, errors, 'B ')
        await pb.goto(URL)
        await pb.wait_for_selector('#lg-id')
        await pb.fill('#lg-id', 'cloudy'); await pb.fill('#lg-pw', 'abcd'); await pb.click('#modal-btn-0')
        await pb.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        await pb.click('#modal-btn-1')
        await pb.wait_for_function('() => window.__game.session', timeout=8000)
        got = await pb.evaluate('() => ({name: window.__game.S.name, level: window.__game.S.level, gems: window.__game.S.gems})')
        check(got['name'] == '구름' and got['level'] == 17, f'다른 기기에서 같은 계정으로 이어진다 {got}')
        await pb.click('#chatBtn')
        await pb.fill('#chatInput', '같이 레이드 가요')
        await pb.press('#chatInput', 'Enter')
        await pb.evaluate('''() => { for (const [t, fn] of window.__roomH) if (t === 'chat') fn({topic:'chat', data:{n:'바람돌이', t:'좋아요! <b>ㅋㅋ</b>'}, peer:'p2', by:null, isMe:false, sameTab:false, kind:'viewer', guest:false}); }''')
        await pb.wait_for_timeout(300)
        room = await pb.evaluate('() => ({sent: window.__emitted, html: document.querySelector("#chatList").innerHTML, who: document.querySelector("#chatWho").textContent})')
        chats = [m for m in room['sent'] if m[0] == 'chat']   # 타임 보스 시간이면 'tb' 참가 알림도 함께 나간다
        check(len(chats) == 1 and chats[0][1]['t'] == '같이 레이드 가요', f'claude.ai에서는 채팅이 다른 사람에게 나간다 {room["sent"]}')
        check('바람돌이' in room['html'] and '&lt;b&gt;' in room['html'], f'다른 사람의 채팅이 들어오고, 글자로만 보인다 {room["html"][-400:]}')
        await pb.screenshot(path=str(OUT / '21_채팅_여럿.png'))
        await ctxB.close()

        # 9) 예전(계정 없던 때) 저장을 새 캐릭터로 이어받기
        ctxC = await browser.new_context(viewport={'width': 844, 'height': 390})
        pc = await ctxC.new_page()
        watch(pc, errors, 'C ')
        await pc.goto(URL)
        await pc.evaluate("""() => { localStorage.clear(); localStorage.setItem('samhan-hero-v1', JSON.stringify({v:1, cls:'jagaek', chosen:true, gold:123, gems:456,
          level:23, exp:0, stage:27, maxStage:27, kills:0, up:{atk:30}, rec:{kills:999, bosses:26, summons:10, play:3600}, lastSave:Date.now()})); }""")
        await pc.goto(URL)
        await pc.wait_for_selector('#lg-id')
        await pc.fill('#lg-id', 'oldie'); await pc.fill('#lg-pw', 'pass'); await pc.fill('#lg-pw2', 'pass'); await pc.click('#modal-btn-0')
        await pc.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        await pc.click('#modal-btn-0')
        await pc.wait_for_selector('#cc-legacy')
        await pc.fill('#cc-name', '옛용사'); await pc.click('#modal-btn-1')
        await pc.wait_for_function('() => window.__game.session')
        got = await pc.evaluate('() => ({lv: window.__game.S.level, st: window.__game.S.maxStage, tut: window.__game.S.quest.tut})')
        check(got['lv'] == 23 and got['st'] == 27 and got['tut'] == -1, f'예전 진행을 이어받는다 {got}')
        await ctxC.close()

        # 9-0) 캐릭터 고르기: ▲▼로 순서 바꾸기(이 기기 저장) · 다시 로그인해도 유지 · 옛 저장(순서 없음) 호환 · 새 캐릭터는 맨 아래 · 지워도 순서 유지
        ctxO = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        po = await ctxO.new_page()
        watch(po, errors, 'O ')
        await po.goto(URL)
        await po.wait_for_selector('#lg-id')
        await signup(po, 'orderer', '1234', '가온', 'musa')
        await po.evaluate("""() => { const G = window.__game, A = G.REG.accounts.orderer;
          A.chars.push({cid:'ordb', name:'나루', cls:'jagaek', level:20, look:{}, armorG:1, weaponG:1}, {cid:'ordc', name:'다솜', cls:'sulsa', level:30, look:{}, armorG:1, weaponG:1});
          G.showCharSelect(); }""")
        await po.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        names = "() => [...document.querySelectorAll('#mBody .char[data-cid] b')].map(b => b.textContent).join()"
        dis = "() => [...document.querySelectorAll('#mBody .cw')].map(w => [...w.querySelectorAll('.mvb')].map(b => b.disabled ? 1 : 0).join('')).join('/')"
        check(await po.evaluate(names) == '가온,나루,다솜' and await po.evaluate(dis) == '10/00/01', f'캐릭터 순서: 처음엔 만든 순서, 맨 위는 ▲, 맨 아래는 ▼가 꺼져 있다 {await po.evaluate(names)} {await po.evaluate(dis)}')
        mvb = await po.evaluate("() => [...document.querySelectorAll('#mBody .mvb')].map(b => { const r = b.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; })")
        check(all(w >= 36 and h >= 36 for w, h in mvb), f'▲▼ 단추가 손가락으로 누르기 쉬운 크기(36px 이상) {mvb}')
        ov = await po.evaluate("""() => [...document.querySelectorAll('#mBody .cw')].map(w => { const a = w.querySelector('.char').getBoundingClientRect(), b = w.querySelector('.mv').getBoundingClientRect(), c = w.getBoundingClientRect();
          return a.right <= b.left + 0.5 && b.right <= c.right + 0.5 && b.height <= c.height + 0.5; })""")
        check(all(ov), f'▲▼가 카드와 겹치거나 잘리지 않는다 {ov}')
        await po.click('#mBody .char[data-cid="ordb"]')      # 나루를 고른 채로 순서만 바꿔도 고른 캐릭터는 그대로
        await po.click('#mBody .mvb[data-cid="ordb"][data-mv="-1"]')    # 나루 ▲ → 나루, 가온, 다솜
        check(await po.evaluate(names) == '나루,가온,다솜' and await po.evaluate(dis) == '10/00/01', f'▲로 한 칸 위로 {await po.evaluate(names)}')
        await po.click('#mBody .mvb[data-cid="ordc"][data-mv="-1"]')    # 다솜 ▲ → 나루, 다솜, 가온
        await po.click('#mBody .mvb[data-cid="ordc"][data-mv="-1"]')    # 다솜 ▲ → 다솜, 나루, 가온
        check(await po.evaluate(names) == '다솜,나루,가온' and await po.evaluate(dis) == '10/00/01', f'맨 위까지 올리면 ▲가 꺼진다 {await po.evaluate(names)} {await po.evaluate(dis)}')
        await po.click('#mBody .mvb[data-cid="ordc"][data-mv="1"]')     # 다솜 ▼ → 나루, 다솜, 가온
        await po.click('#mBody .mvb[data-cid="ordb"][data-mv="1"]')     # 나루 ▼ → 다솜, 나루, 가온 … 순서 확인용으로 한 번 더
        await po.click('#mBody .mvb[data-cid="ordb"][data-mv="-1"]')    # 나루 ▲ → 나루, 다솜, 가온
        await po.click('#mBody .mvb[data-cid="ordc"][data-mv="-1"]')    # 다솜 ▲ → 다솜, 나루, 가온
        await po.click('#mBody .mvb[data-cid="ordc"][data-mv="1"]')     # 다솜 ▼ → 나루, 다솜, 가온
        await po.click('#mBody .mvb[data-cid="ordc"][data-mv="1"]')     # 다솜 ▼ → 나루, 가온, 다솜
        await po.click('#mBody .mvb[data-cid="ordb"][data-mv="1"]')     # 나루 ▼ → 가온, 나루, 다솜
        await po.click('#mBody .mvb[data-cid="ordb"][data-mv="1"]')     # 나루 ▼ → 가온, 다솜, 나루
        await po.click('#mBody .mvb[data-cid="ordb"][data-mv="-1"]')    # 나루 ▲ → 가온, 나루, 다솜
        await po.click('#mBody .mvb[data-cid="ordc"][data-mv="-1"]')    # 다솜 ▲ → 가온, 다솜, 나루
        await po.click('#mBody .mvb[data-cid="ordc"][data-mv="-1"]')    # 다솜 ▲ → 다솜, 가온, 나루
        o3 = await po.evaluate("() => ({n: [...document.querySelectorAll('#mBody .char[data-cid] b')].map(b => b.textContent).join(), pick: document.querySelector('#mBody .char[aria-pressed=\"true\"] b').textContent, dis: [...document.querySelectorAll('#mBody .cw')].map(w => [...w.querySelectorAll('.mvb')].map(b => b.disabled ? 1 : 0).join('')).join('/'), msg: document.querySelector('#mBody .err').textContent})")
        check(o3['n'] == '다솜,가온,나루' and o3['dis'] == '10/00/01' and o3['pick'] == '나루' and '옮겼어요' in o3['msg'], f'여러 번 옮겨도 순서·단추·고른 캐릭터가 맞다 {o3}')
        await po.screenshot(path=str(OUT / '13b_캐릭터순서_가로.png'))
        saved = await po.evaluate("() => { const A = JSON.parse(localStorage.getItem('samhan-accounts-v1')).accounts.orderer; return {n: A.chars.map(c => c.cid).join(), t: A.ordT}; }")
        check(saved['n'].split(',')[0] == 'ordc' and saved['n'].split(',')[2] == 'ordb' and saved['t'] > 0, f'바꾼 순서가 이 기기 계정 목록에 저장된다 {saved}')
        # 새로고침 → 다시 로그인해도 같은 순서
        await po.goto(URL)
        await po.wait_for_selector('#lg-id'); await po.fill('#lg-pw', '1234'); await po.click('#modal-btn-0')
        await po.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        check(await po.evaluate(names) == '다솜,가온,나루', f'다시 로그인해도 순서가 그대로다 {await po.evaluate(names)}')
        # 옛 저장(순서 시각 없음)은 지금 순서 그대로
        await po.evaluate("() => { const R = JSON.parse(localStorage.getItem('samhan-accounts-v1')); delete R.accounts.orderer.ordT; localStorage.setItem('samhan-accounts-v1', JSON.stringify(R)); }")
        await po.goto(URL)
        await po.wait_for_selector('#lg-id'); await po.fill('#lg-pw', '1234'); await po.click('#modal-btn-0')
        await po.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        check(await po.evaluate(names) == '다솜,가온,나루' and await po.evaluate(dis) == '10/00/01', f'순서 기록이 없는 옛 저장은 지금 순서 그대로 이어받는다 {await po.evaluate(names)}')
        # 새 캐릭터는 맨 아래
        await create_char(po, '라온', 'doin')
        await po.evaluate("() => window.__game.showCharSelect()")
        await po.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        check(await po.evaluate(names) == '다솜,가온,나루,라온', f'새 캐릭터는 맨 아래에 붙는다 {await po.evaluate(names)}')
        # 가운데 캐릭터를 지워도 나머지 순서는 그대로
        await po.click('#mBody .char[data-cid="ordb"]'); await po.click('#cs-del'); await po.click('#modal-btn-1')
        await po.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        check(await po.evaluate(names) == '다솜,가온,라온', f'캐릭터를 지워도 나머지 순서가 그대로다 {await po.evaluate(names)}')
        # 6칸 가득, 폰 세로 화면 캡처
        await po.evaluate("""() => { const A = window.__game.REG.accounts.orderer;
          A.chars.push({cid:'orde', name:'바다', cls:'jagaek', level:60, look:{}, armorG:2, weaponG:2, srvErr:'many'}, {cid:'ordf', name:'여덟글자이름', cls:'musa', level:300, look:{}, armorG:2, weaponG:2}, {cid:'ordg', name:'하늘', cls:'doin', level:99, look:{}, armorG:2, weaponG:2});
          window.__game.showCharSelect(); }""")
        await po.wait_for_selector('#mBody .mvb')
        await po.screenshot(path=str(OUT / '13c_캐릭터순서_6칸_가로.png'))
        await po.set_viewport_size({'width': 390, 'height': 844}); await po.wait_for_timeout(500)
        await po.evaluate("() => window.__game.showCharSelect()")
        await po.wait_for_timeout(400)
        await po.screenshot(path=str(OUT / '13d_캐릭터순서_6칸_세로.png'))
        pov = await po.evaluate("""() => { const sc = document.querySelector('#mBody'); return [...document.querySelectorAll('#mBody .cw')].map(w => { const a = w.querySelector('.char').getBoundingClientRect(), b = w.querySelector('.mv').getBoundingClientRect(), c = w.getBoundingClientRect(); return a.right <= b.left + 0.5 && b.right <= c.right + 0.5 && b.width >= 36 && w.scrollWidth <= w.clientWidth + 1; }); }""")
        check(all(pov) and len(pov) == 6, f'폰 세로 화면에서도 ▲▼가 카드와 겹치지 않고 안 잘린다 {pov}')
        await ctxO.close()


        # 9-9) 물의 신화 1단계: 밸런스 숫자·싸움 중 물약 구매 금지·장착 기술 8칸·4차 전직 저장·보스 다시 도전 간격
        #       (곤륜 끝 4차 무사 저장 = 베타의 시험용 캐릭터 tools/beta_saves 가운데 레벨이 가장 높은 것)
        late = max((d for d in (json.loads(f.read_text(encoding='utf-8')) for f in sorted((ROOT / 'tools' / 'beta_saves').glob('*.json'))) if not d['save'].get('seaPreview') and d['save'].get('world', 0) <= 4), key=lambda d: d['save'].get('level', 0))['save']   # 4부 미리 보기 캐릭터는 빼고
        ctxS = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        sp = await ctxS.new_page()
        watch(sp, errors, '1단계 ')
        await fresh(sp)
        await signup(sp, 'seatest', 'abcd', '바다용사')
        s1 = await sp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          const old = JSON.parse(JSON.stringify(save)); delete old.skV; delete old.skKnown; old.skSetMan = false; old.skOff = [];
          Object.assign(S, G.mergeState(old)); S.name = '바다용사'; G.refreshStats(); G.setStage(S.stage);
          out.job = S.job; const d3 = JSON.parse(JSON.stringify(old)); d3.job = 3; out.jobFix = G.mergeState(d3).job; d3.skills.jobD = 0; out.job3 = G.mergeState(d3).job;   // 4차가 3차로 내려가던 저장 되돌리기
          { const dq = JSON.parse(JSON.stringify(old)); dq.world = 3; dq.quest.main = 120; dq.quest.sv = 5; dq.refine.weapon.lv = 15; const mq = G.mergeState(dq); out.sv = [mq.quest.sv, mq.quest.main]; dq.quest.main = 30; out.svFix = G.mergeState(dq).quest.main === G.CROSS_Q; }
          G.skSetFix(); const learned = G.SKILLS.map((_, i) => i).filter(i => G.skLv(i) > 0);
          out.learned = learned.length; out.n = S.skSet.length; out.note = S.skNote; out.man = S.skSetMan; out.v = S.skV; out.rec = S.skSet.join() === G.skPresetFor('mix').join();
          const x = learned.find(i => !S.skSet.includes(i)), a0 = S.skSet[0]; out.full = G.skToggle(x); out.sw = G.skToggle(x, a0) === true && S.skSet.includes(x) && !S.skSet.includes(a0) && S.skSet.length === 10 && S.skSetMan;
          G.skToggle(S.skSet[1]); for (let i = 0; i < 20; i++) G.update(0.05); G.skSetFix(); out.stay7 = S.skSet.length === 9;
          G.skSavePut(0); G.skSetAuto(); out.auto = S.skSet.length === 10 && !S.skSetMan; out.ld = G.skSaveLoad(0) && S.skSet.length === 9 && S.skSetMan; G.skSetAuto();
          S.skV = 0; S.skOff = learned.slice(0, 3); S.skSetMan = false; S.skNote = false; G.skSetFix(); out.mig = S.skSetMan && S.skSet.length === learned.length - 3 && !learned.slice(0, 3).some(i => S.skSet.includes(i)) && !S.skNote;
          { const keep = S.skSet.slice(0, 8); S.skSetMan = true; S.skSet = keep.slice(); S.skW = 8; S.skPre = {boss:keep.slice(0, 8)}; S.skSaves = [keep.slice(0, 8), null, null]; G.skSetFix();   // 8칸 시절 저장: 직접 고른 칸·싸움 조합·저장 칸의 빈 두 칸을 추천 순서로 채움
            out.widen = S.skW === 10 && S.skSet.length === 10 && keep.every((v, k) => S.skSet[k] === v) && S.skPre.boss.length === 10 && S.skSaves[0].length === 10 && G.mergeState({}).skW === 8; }
          G.skSetAuto(); out.bossK = G.skBossK(); out.pre = ['boss', 'party', 'mob'].every(k => G.skPresetFor(k).length === 10) && G.skPresetFor('party')[0] === 10;
          out.k = [G.SK_SLOTS, G.AWAKEN_SEC, G.AWAKEN_SEC4, G.MP_K, G.RAID_GEM_K, G.TB_GEMS.normal, G.TB_GEMS.hell, G.GR_GEMS, G.VAULT_GEMS, G.SOUL_PITY, G.RAID_MYTH_P, G.MAT_DROP.gate, G.MAT_DROP.raid, G.MAT_DROP.tb, G.MAT_DROP.mob, G.SHARD_SRC.raidP, G.ACC_DROP.gate.ring, G.ACC_DROP.gate.ear, G.vaultShards(), G.WEEK_SHARD, G.NPC_RARE_P];
          // 싸움 중 물약 구매 금지
          out.lock0 = G.potLock(); S.gold = 1e30; S.gems = 1e6; S.raid.tk = 3; S.inv.potion = 3; S.inv.mana = 3; S.inv.elixir = 0; out.low = G.potLowAny();
          out.buy0 = G.buyShop('potion') && S.inv.potion === 13; const p0 = S.inv.potion;
          out.raid = G.startRaid(0); if (G.raid){ const B = G.raid.boss; B.hp = B.maxHp = 1e300; B.atk = 0; G.PAT.off = true; } out.lock1 = G.potLock(); out.buy1 = G.buyShop('potion') || G.buyShop('mana') || G.buyShop('elixir') || G.buyShop('gift') || G.buyShop('avbox'); out.same = S.inv.potion === p0;
          out.why = G.shopState(G.SHOP.find(x => x.id === 'mana100')).why; out.whet = G.buyShop('whet'); out.npc = G.npcBuy(0).err !== 'fight';
          G.quiet = false; return out; }""", late)
        await tab(sp, 'shop')
        await sp.wait_for_timeout(500)
        s2 = await sp.evaluate("""() => ({lock: !document.querySelector('#shopLock').hidden, dis: document.querySelector('#shb-potion').disabled && document.querySelector('#shb-mana').disabled && document.querySelector('#shb-elixir').disabled, txt: document.querySelector('#shb-potion').textContent,
          bar: document.querySelectorAll('#skillbar .sk').length, many: document.querySelector('#skillbar').classList.contains('many'), lots: document.querySelector('#skillbar').classList.contains('lots')})""")
        await sp.screenshot(path=str(OUT / '26_싸움중_상점잠김.png'))
        s3 = await sp.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; if (G.raid){ G.raid.time = 0; for (let i = 0; i < 300 && G.raid; i++) G.update(0.05); }
          G.PAT.off = false; const out = {lock2: G.potLock(), buy2: G.buyShop('potion')};
          // 보스 다시 도전 간격: 도전 기운(8번)이 다 찬 뒤로는 45초, 90초, 3분 … 10분
          S.bossPity = {k: S.world + ':' + S.stage, n: 0}; const t = n => { S.bossPity.n = n; return G.bossRetryT(); }; out.retry = [t(0), t(8), t(9), t(10), t(12), t(99)]; S.bossPity.n = 0;
          G.quiet = false; G.closePage(); return out; }""")
        check(s1['job'] == 4 and s1['jobFix'] == 4 and s1['job3'] == 3, f'4차 전직 저장을 다시 불러와도 4차 그대로이고(예전엔 3차로 내려감), 4차 기술을 익힌 기록이 있으면 되돌린다 {s1["job"]} {s1["jobFix"]} {s1["job3"]}')
        check(s1['sv'] == [10, 120] and s1['svFix'], f'부상에서 재련이 계승(+15)된 저장을 다시 불러와도 이야기가 옛 퀘스트(무기 +20)로 되돌아가지 않고, 되돌아갔던 저장은 건너기 퀘스트까지 되찾는다 {s1["sv"]} {s1["svFix"]}')
        check(s1['learned'] == 11 and s1['n'] == 10 and s1['widen'] and s1['note'] and not s1['man'] and s1['v'] == 2 and s1['rec'] and s1['full'] == 'full' and s1['sw'] and s1['stay7'] and s1['auto'] and s1['ld'] and s1['mig']
              and abs(s1['bossK'] - 1.06) < 1e-9 and s1['pre'] and s2['bar'] == 10 and s2['many'] and s2['lots'],
              f'장착 기술 10칸: 예전 저장은 추천 10개로 정리(알림)·뺀 기술은 그대로 옮김, 꽉 차면 무엇을 뺄지 고르기, [빼기]는 유지, 저장 조합, 싸움별 추천 10개, 기술 줄 10칸(다섯 개씩 두 줄), 단계 보스 체력 +6%까지 {s1} {s2}')
        check(s1['k'] == [10, 5, 8, 0.75, 1.2, 100, 200, 180, 90, 50, 0.012, 4, 6, 10, 0.008, 0.3, 0.06, 0.01, 4 + 4, 40, 0.015], f'밸런스 숫자(초각성 5·8초, 마나 0.75배, 레이드 보석·재료·신화 조각·장신구·넋 구슬 천장) {s1["k"]}')
        check(not s1['lock0'] and s1['low'] and s1['buy0'] and s1['raid'] and s1['lock1'] and not s1['buy1'] and s1['same'] and s1['why'] == '싸움 뒤에' and s1['whet'] and s1['npc']
              and s2['lock'] and s2['dis'] and '싸움 뒤에' in s2['txt'] and not s3['lock2'] and s3['buy2'],
              f'싸움이 시작되면 물약(상점 물약 칸·선물·꾸미기 상자)을 살 수 없고 다른 물건은 살 수 있으며, 끝나면 다시 살 수 있다 {s1["lock1"]} {s1["buy1"]} {s2} {s3}')
        check(s3['retry'] == [45, 45, 90, 180, 600, 600], f'보스 자동 다시 도전: 도전 기운이 다 찬 뒤엔 간격이 45초에서 90초, 3분 … 10분으로 벌어진다 {s3["retry"]}')
        # 정비 창의 물약 줄·[사러 가기], 8칸이 찼을 때 [넣기] → 무엇을 뺄지, 예전 저장 알림 창
        await sp.evaluate("""() => { const G = window.__game, S = G.S; S.inv.potion = 3; S.inv.mana = 3; S.inv.elixir = 0; S.presetMode = 'ask'; S.raid.tk = 3; }""")
        await tab(sp, 'raid')
        await sp.wait_for_timeout(400)
        await sp.evaluate("""() => { const b = [...document.querySelectorAll('#page button[data-i]')].find(x => !x.disabled); if (b) b.click(); }""")
        await sp.wait_for_selector('#prePotBox', timeout=4000)
        pn = await sp.evaluate("""() => ({low: document.querySelectorAll('#prePotBox .pot-low').length, go: !!document.querySelector('#prePot'), n: document.querySelector('#preCnt').textContent})""")
        await sp.screenshot(path=str(OUT / '26b_정비창_물약.png'))
        await sp.click('#prePot')
        await sp.wait_for_timeout(500)
        pg = await sp.evaluate("""() => ({shop: !!document.querySelector('#shb-potion'), modal: document.querySelector('#modal').hidden, raid: !!window.__game.raid})""")
        check(pn['low'] == 3 and pn['go'] and '10/10' in pn['n'] and pg['shop'] and pg['modal'] and not pg['raid'], f'싸움 전 정비 창에 들고 가는 물약 수가 보이고, 적으면 붉은 글씨 + [사러 가기]로 상점 물약 칸에 간다 {pn} {pg}')
        await tab(sp, 'skill')
        await sp.wait_for_timeout(400)
        await sp.evaluate("""() => { const b = [...document.querySelectorAll('#page [data-eq]')].find(x => x.textContent === '넣기' && !x.disabled); b.scrollIntoView(); b.click(); }""")
        await sp.wait_for_selector('#swGrid [data-sw]')
        await sp.screenshot(path=str(OUT / '26c_기술_무엇을뺄까.png'))
        sw0 = await sp.evaluate('() => window.__game.S.skSet.slice()')
        await sp.click('#swGrid [data-sw]')
        await sp.wait_for_timeout(300)
        sw1 = await sp.evaluate("""() => ({set: window.__game.S.skSet.slice(), man: window.__game.S.skSetMan, tag: document.querySelector('#skSetN').textContent, modal: document.querySelector('#modal').hidden})""")
        await sp.screenshot(path=str(OUT / '26d_기술_8칸.png'))
        check(len(sw1['set']) == 10 and sw1['set'] != sw0 and sw0[0] not in sw1['set'] and sw1['man'] and '10칸 중 10칸' in sw1['tag'] and sw1['modal'], f'[기술]에서 10칸이 찼을 때 [넣기]를 누르면 무엇을 뺄지 묻고 바꿔 끼운다 {sw0} {sw1}')
        await sp.evaluate("""() => { const G = window.__game; G.closePage(); G.noSkNote = false; G.S.skNote = true; }""")
        await sp.wait_for_selector('#inh.noti #notiSay', timeout=4000)
        await sp.wait_for_timeout(500); await sp.screenshot(path=str(OUT / '26e_8칸_알림.png'))
        n8 = await sp.evaluate("() => ({who: document.querySelector('#inh .nm').textContent, say: document.querySelector('#notiSay').textContent, btns: !document.querySelector('#notiBtns').hidden})")
        await sp.click('#inh .inh-say'); await sp.wait_for_timeout(300)      # 말은 눌러서 넘김 → 끝에 [나중에]/[바로 가기]
        n8b = await sp.evaluate("() => ({btns: !document.querySelector('#notiBtns').hidden, go: (document.querySelector('#notiGo') || {}).textContent, sk: document.querySelectorAll('#inh .pre-sk').length})")
        await sp.screenshot(path=str(OUT / '26f_8칸_알림_끝.png'))
        await sp.click('#notiGo'); await sp.wait_for_timeout(400)
        n8c = await sp.evaluate("() => ({note: window.__game.S.skNote, open: window.__game.inhOpen, tab: window.__game.currentTab, log: window.__game.S.noti.log.map(x => x.k)})")
        check('까치' in n8['who'] and '10' in n8['say'] and not n8['btns'] and n8b['btns'] and n8b['sk'] == 10 and not n8c['note'] and not n8c['open'] and n8c['tab'] == 'skill' and n8c['log'] == ['sk8'],
              f'10개를 넘게 쓰던 예전 저장은 까치가 찾아와 알린다(알림 연출 틀: 말을 눌러 넘기고 [기술 보러 가기]) {n8} {n8b} {n8c}')
        await ctxS.close()

        # 9-10) 물의 신화 3단계: 상위 레이드 「진」(세기 고정·권장 전투력·하루 3번·목숨·탕약 한도·지면 -4%·주간 첫 승리·리셋권 제외·알림)과 해태 수련(46장 전엔 숨김)
        ctxJ = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        jp = await ctxJ.new_page()
        watch(jp, errors, '3단계 ')
        await fresh(jp)
        await signup(jp, 'jintest', 'abcd', '진용사')
        j1 = await jp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          const old = JSON.parse(JSON.stringify(save)); delete old.jin; delete old.haetae;
          Object.assign(S, G.mergeState(old)); S.name = '진용사'; S.myth.elixir = 0; G.refreshStats(); G.setStage(S.stage);
          out.merged = !!S.jin && S.jin.n === 0 && !!S.jin.wk && !!S.jin.fail && !!S.haetae && G.mergeState({jin:{n:2, wk:{j0:1, zz:1}, fail:{jb7:99}, win:{jh3:'4'}}}).jin.fail.jb7 === 9 && !('zz' in G.mergeState({jin:{wk:{zz:1}}}).jin.wk);
          out.open = [0, 1, 2, 3, 4].map(w => G.jinOpen(w));
          out.rec = [[0, 0], [0, 7], [1, 0], [1, 9], [2, 0], [2, 7], [3, 0], [3, 7]].map(([w, i]) => Math.log10(G.jinRec(w, i)));
          out.tiers = [0.5, 1, 1.5, 3].map(r => G.jinTier(r)[2]);
          out.k = [G.JIN.tries, G.JIN.lives, G.JIN.pots, G.JIN.auto, G.JIN.failPer, G.JIN.failMax, G.JIN.time];
          // 세기는 정해져 있다: 내 힘을 두 배로 해도 보스 체력·한 방은 그대로
          const b1 = G.jinBase(3, 7); G.powK = 2; G.refreshStats(); const b2 = G.jinBase(3, 7); G.powK = 1; G.refreshStats(); out.fixed = b1[0] === b2[0] && b1[1] === b2[1] && b1[2] === b2[2];
          S.inv.potion = 50; S.inv.elixir = 0; S.inv.mana = 50; S.jin.day = ''; S.raid.first = {};
          out.left0 = G.jinLeft(); out.start = G.startJin(3, 7); const R = G.raid, B = R.boss; out.hp = B.maxHp === b1[0]; out.info = [R.info.jin, R.info.key, R.info.nkey, R.info.mw, R.info.label]; out.left1 = G.jinLeft(); out.lock = G.potLock(); out.again = G.startJin(3, 6);
          G.PAT.off = true; B.atk = 0; B.aoe = 0; G.wipeOff = true;
          // 탕약은 한 판에 10개까지
          let drunk = 0; for (let k = 0; k < 14; k++){ G.hero.hp = G.ST.maxHp * 0.2; G.potCd = 0; const n0 = S.inv.potion; G.update(0.05); if (S.inv.potion < n0) drunk++; } out.drunk = drunk; out.pots = R.pots;
          // 세 번째 쓰러지면 끝
          let falls = 0; for (let k = 0; k < 400 && G.raid && !G.raid.ending; k++){ if (!G.hero.dead){ G.hero.hp = 0; B.atk = G.ST.maxHp * 1e6; B.atkT = 0; } G.update(0.05); falls = R.falls || 0; }
          out.falls = falls; out.ended = !G.raid || G.raid.ending; for (let k = 0; k < 100 && G.raid; k++) G.update(0.05);
          out.fail1 = S.jin.fail.jb7; out.pity = G.jinPity('jb7');
          // 다시 도전: 보스 체력 -4%, 이기면 주간 첫 승리 보상·못 깼던 일반 토벌 기록
          const g0 = S.gems; G.startJin(3, 7); out.hp2 = Math.abs(G.raid.boss.maxHp / b1[0] - 0.96) < 1e-9; G.raid.boss.hp = 1e-9; for (let k = 0; k < 200 && G.raid; k++) G.update(0.05);
          out.win = [S.jin.win.jb7, !!S.jin.wk.jb7, S.jin.fail.jb7 == null, !!S.raid.first.b7, S.gems > g0]; const g1 = S.gems - g0;
          const g2 = S.gems; G.startJin(3, 7); G.raid.boss.hp = 1e-9; for (let k = 0; k < 200 && G.raid; k++) G.update(0.05); out.week = g1 > (S.gems - g2) && S.gems > g2;
          out.left3 = G.jinLeft(); out.no4 = G.startJin(3, 0); G.raidReset(); out.noReset = G.jinLeft() === 0;   // 하루 3번, 리셋권으로 안 되돌아옴
          G.addTime(86400000 * 8); out.nextDay = G.jinLeft() === 3 && !S.jin.wk.jb7;   // 다음 주: 횟수·주간 첫 승리 다시
          G.PAT.off = false; G.wipeOff = false; G.hand = null;
          // 해태 수련: 46장 전에는 열리지 않는다(시험에서만 강제로)
          { const qm = S.quest.main; S.quest.main = G.PART3_END - 1; out.hOpen = G.haetaeOpen(); out.hNo = G.startHaetae(); S.quest.main = qm; }   // 45장까지는 닫혀 있다(46장 첫 퀘스트부터 열림)
          G.powK = 1e-3; G.refreshStats();   // 약하게: 7등급을 채우면 바로 끝나므로(편의 고침) 눈이 붉어질 때까지 싸우게
          G.haetaeForce = true; out.hGo = G.startHaetae();
          if (G.raid){ const R2 = G.raid; G.hand = {dodge:0, counter:0}; for (let k = 0; k < 800 && G.raid && !G.raid.ending; k++){ G.update(0.05); out.hD = R2.hDmg; out.hB = R2.hBurns || 0; } for (let k = 0; k < 100 && G.raid; k++) G.update(0.05); }
          out.hBest = S.haetae.best; out.hLeft = G.haetaeLeft();
          G.startHaetae(); if (G.raid){ const R3 = G.raid; G.hand = {dodge:1, counter:0}; for (let k = 0; k < 800 && G.raid && !G.raid.ending; k++){ G.update(0.05); out.hB2 = R3.hBurns || 0; } for (let k = 0; k < 100 && G.raid; k++) G.update(0.05); }
          G.powK = 1; G.refreshStats(); G.hand = null; G.haetaeForce = false; G.quiet = false; S.jin.day = ''; return out; }""", late)
        check(j1['merged'] and j1['open'] == [True, True, True, True, False] and j1['tiers'] == ['모자람', '딱 맞음', '넉넉함', '압도적'] and j1['k'] == [3, 3, 10, 0.5, 0.04, 0.2, 90]
              and all(j1['rec'][k] < j1['rec'][k + 1] for k in (0, 2, 4, 6)) and j1['fixed'],
              f'상위 레이드 「진」: 예전 저장에 새 칸이 채워지고, 지나온 땅(이승~부상)만 열리며(곤륜 진은 다음 세계에서), 권장 전투력은 레이드마다 커지고 내 힘과 상관없이 정해져 있다 {j1["open"]} {[round(x, 2) for x in j1["rec"]]} {j1["k"]}')
        check(j1['left0'] == 3 and j1['start'] and j1['hp'] and j1['info'][:4] == [True, 'jb7', 'b7', 3] and j1['left1'] == 2 and j1['lock'] and not j1['again']
              and j1['drunk'] == 10 and j1['pots'] == 10 and j1['falls'] == 3 and j1['ended'] and j1['fail1'] == 1 and abs(j1['pity'] - 0.04) < 1e-9,
              f'진 싸움: 들어가면 하루 횟수를 쓰고, 탕약은 한 판에 10개까지, 세 번째 쓰러지면 끝, 지면 다음 도전 보스 체력 -4% {j1["left1"]} 탕약 {j1["drunk"]} 쓰러짐 {j1["falls"]} {j1["fail1"]}')
        check(j1['hp2'] and j1['win'] == [1, True, True, True, True] and j1['week'] and j1['left3'] == 0 and not j1['no4'] and j1['noReset'] and j1['nextDay'],
              f'진 보상: 이기면 주간 첫 승리 보상(두 번째는 적게)·못 깼던 일반 토벌 기록, 하루 3번, 레이드 리셋권으로는 안 되돌아오고 다음 날·다음 주에 다시 {j1["win"]} {j1["week"]} {j1["left3"]}')
        check(not j1['hOpen'] and not j1['hNo'] and j1['hGo'] and j1['hD'] > 0 and j1['hB'] > 0 and j1['hB2'] == 0 and j1['hBest'] > 0 and j1['hLeft'] == 2,
              f'해태 수련: 46장 전에는 시작할 수 없고(시험에서만), 눈이 붉을 때 치면 불이 되돌아오며 물러서면 안 맞는다 {j1["hOpen"]} 피해 {j1["hD"]:.3g} 불길 {j1["hB"]}/{j1["hB2"]}')
        await tab(jp, 'raid')
        await jp.wait_for_timeout(400)
        jr = await jp.evaluate("""() => { const G = window.__game, q = s => document.querySelectorAll(s), txt = e => e ? e.textContent : '';
          document.querySelector('[data-rv="raid"]').click(); const segs = [...q('[data-rv]')].map(b => b.dataset.rv);
          document.querySelector('[data-ptab="2"]').click();
          const cards = [...q('.rcard.jin')].filter(e => !e.closest('.part-off')), c0 = cards[0];
          return {segs, n: cards.length, all: q('.rcard.jin').length, pow: txt(c0.querySelector('.rpow.jin')), btn: txt(c0.querySelector('[data-jin]')), dis: c0.querySelector('[data-jin]').disabled, left: txt(document.querySelector('.jin-left')), tier: !!c0.querySelector('.rpow.jin [class^="jt-"]'), hint: txt(document.querySelector('#page')).includes('다음 땅에 들어서면 이 땅의 진')}; }""")
        await jp.wait_for_timeout(300)
        await jp.screenshot(path=str(OUT / '27_진_레이드_목록.png'))
        jl3 = await jp.evaluate("""() => { const sec = document.querySelector('.jin-left').closest('.jinsec'), fd = sec.querySelector('details.rfold'), vis = [...sec.querySelectorAll('.rcard')].filter(c => !c.closest('details.rfold')).length, all = sec.querySelectorAll('.rcard').length;
          return {vis, all, fold: fd ? fd.querySelectorAll('.rcard').length : 0, sum: fd ? fd.querySelector('summary').textContent : ''}; }""")
        check(jl3['vis'] == min(3, jl3['all']) and jl3['vis'] + jl3['fold'] == jl3['all'] and (jl3['all'] <= 3 or f"{jl3['fold']}개" in jl3['sum']), f"[레이드] 진 목록(11-22): 땅 전체를 합쳐 보상 좋은 3곳만 보이고 나머지는 「다른 레이드 n개 보기」 {jl3}")
        await jp.evaluate("""() => { const G = window.__game; G.S.presetMode = 'ask'; document.querySelector('.rcard.jin:not(.part-off) [data-jin]:not([disabled])').click(); }""")
        await jp.wait_for_selector('.jrules', timeout=4000)
        jm = await jp.evaluate("""() => ({title: document.querySelector('#mTitle').textContent, rules: document.querySelectorAll('.jrules li').length, pot: !!document.querySelector('#prePotBox'), pre: !!document.querySelector('#preGrid'), pow: document.querySelector('#mBody .rpow.jin').textContent})""")
        await jp.screenshot(path=str(OUT / '27b_진_시작전.png'))
        await jp.click('#modal-btn-1')      # 출발
        await jp.wait_for_function('() => window.__game.raid && window.__game.raid.info.jin')
        await jp.wait_for_timeout(1500)
        await jp.screenshot(path=str(OUT / '27c_진_싸움.png'))
        jf = await jp.evaluate("""() => { const G = window.__game; const r = {page: G.currentTab, label: G.raid.info.label, falls: G.raid.falls, wipes: G.raid.info.wipes.length}; G.quiet = true; G.raid.boss.hp = 1e-9; for (let k = 0; k < 200 && G.raid; k++) G.update(0.05); G.quiet = false; return r; }""")
        check('haetae' not in jr['segs'] and 'dummy' in jr['segs'] and jr['n'] == 34 and jr['all'] == 34 and '권장 전투력' in jr['pow'] and '넉넉' in jr['pow'] and jr['tier'] and jr['btn'] == '진 입장' and not jr['dis'] and '3번 남음' in jr['left'] and jr['hint'],
              f'[레이드] 목록: 지나온 땅의 레이드마다 「진」 칸(권장 전투력·내 전투력 빛깔·오늘 횟수), 해태 수련은 따로 칸이 없고(허수아비 칸의 칩, 46장부터) 다음 땅이 있는 땅(곤륜)에는 진 안내가 보인다 {jr}')
        check('진 ·' in jm['title'] and jm['rules'] >= 3 and jm['pot'] and jm['pre'] and '권장 전투력' in jm['pow'] and jf['page'] is None and jf['label'].startswith('진 ·') and jf['falls'] == 0,
              f'진 시작 전 창(규칙·권장 전투력·조합·들고 가는 물약) → [출발]로 싸움이 시작된다 {jm} {jf}')
        await jp.evaluate("""() => { const G = window.__game; G.hideModal(); G.closePage(); G.S.noti.seen = {}; G.notiAuto.clear(); G.noJin = false; }""")
        await jp.wait_for_selector('#inh.noti #notiSay', timeout=5000)
        await jp.wait_for_timeout(500)
        jn = await jp.evaluate("() => ({who: document.querySelector('#inh .nm').textContent, say: document.querySelector('#notiSay').textContent, tag: document.querySelector('#inh .tag').textContent, img: (document.querySelector('#inh .noti-npc img') || {}).src || ''})")
        await jp.screenshot(path=str(OUT / '27d_진_알림.png'))
        check('그림자' in jn['who'] and '다시 와라' in jn['say'] and '상위 레이드' in jn['tag'] and jn['img'].startswith('data:image'), f'새 땅에 들어서면 지나온 땅 레이드 보스의 그림자가 찾아와 「진」이 열렸다고 알린다(알림 연출 틀) {jn["who"]} {jn["say"][:30]}')
        await jp.evaluate("() => { window.__game.noJin = true; }")
        await ctxJ.close()

        # 9-10b) 2026-11-19: 마지막 땅 수미산의 「진」 — 이야기 끝(90장 앞까지) 또는 4-10 격파에 열림, 잠겨 있을 땐 「이야기를 끝내면 열려요」 안내(「?」)
        sm = json.loads((ROOT / 'docs' / 'patch-sea' / 'sim' / 'save_musa_ind3.json').read_text(encoding='utf-8'))
        ctxM = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        mp = await ctxM.new_page()
        watch(mp, errors, '수미산 진 ')
        await fresh(mp)
        await signup(mp, 'sumtest', 'abcd', '수미산용사')
        m1 = await mp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true; G.noInh = true;
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '수미산용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.refreshStats();
          const idx = G.MAIN_Q.findIndex(q => q.ch >= 90); out.w = S.world; out.cls6 = Object.keys(G.JIN_W[10].c).length;
          S.quest.main = idx - 1; S.best.s10 = 40; out.closed = G.jinOpen(10); out.noteW9 = (S.world = 9, G.jinOpen(10)); S.world = 10;
          G.buildTab('raid'); const lock = document.querySelector('#jinLock'); out.lock = lock ? lock.textContent : ''; out.qm = !!(lock && lock.querySelector('.qmark')); out.nCards0 = document.querySelectorAll('.rcard.jin[id^="jin-10-"]').length;
          S.best.s10 = 41; out.byBoss = G.jinOpen(10); S.best.s10 = 40; S.quest.main = idx; out.byStory = G.jinOpen(10);
          G.buildTab('raid'); out.lock1 = !!document.querySelector('#jinLock'); out.nCards = document.querySelectorAll('.rcard.jin[id^="jin-10-"]').length; out.txt = (document.querySelector('.rcard.jin[id^="jin-10-"] .rpow.jin') || {textContent:''}).textContent;
          out.rec = [0, 1, 2].map(i => Math.log10(G.jinRec(10, i))); out.rec9 = Math.log10(G.jinRec(9, 2));
          out.newW = G.jinNewW(); out.noti = G.notiList().map(N => N.k).includes('jin');
          S.jin.day = ''; S.jin.wk = {}; S.jin.win = {}; S.jin.fail = {}; S.raid.first = {}; S.inv.potion = 50; S.inv.mana = 50; const g0 = S.gems;
          out.start = G.startJin(10, 2); out.hp = G.raid && G.raid.boss.maxHp === G.jinBase(10, 2)[0]; out.label = G.raid && G.raid.info.label;
          if (G.raid){ G.raid.boss.hp = 1e-9; for (let k = 0; k < 300 && G.raid; k++) G.update(0.05); }
          out.win = [S.jin.win.ju2, !!S.jin.wk.ju2, !!S.raid.first.u2, S.gems > g0, G.jinLeft()];
          S.world = 9; S.quest.main = 0; S.best.s10 = 1; out.back = G.jinOpen(10); return out; }""", sm)
        check(m1['w'] == 10 and m1['cls6'] == 6 and not m1['closed'] and not m1['noteW9'] and '이야기를 끝내면 열려요' in m1['lock'] and m1['qm'] and m1['nCards0'] == 0
              and m1['byBoss'] and m1['byStory'] and not m1['lock1'] and m1['nCards'] == 3 and '권장 전투력' in m1['txt'],
              f'수미산 진: 이야기 끝 전에는 닫혀 「이야기를 끝내면 열려요」(?) 안내만, 4-10 격파 또는 이야기 끝이면 레이드 3곳의 진 칸이 열린다 {m1}')
        check(m1['rec'][0] < m1['rec'][1] < m1['rec'][2] and m1['rec'][0] > m1['rec9'] and m1['newW'] == 10 and m1['noti'] and m1['start'] and m1['hp'] and m1['label'].startswith('진 ·')
              and m1['win'][:4] == [1, True, True, True] and m1['win'][4] == 2 and not m1['back'],
              f'수미산 진: 권장 전투력은 젖의 바다 진보다 높고 레이드마다 커지며, 열리면 알림(「진」), 이기면 주간 첫 승리·일반 첫 토벌 기록·하루 횟수 {m1["rec"]} {m1["win"]}')
        await ctxM.close()

        # 9-11) 물의 신화 4단계: 새 장비 칸(투구·어깨·신발)·재련, 유물 등급, 3차 계승(용궁 진주·한 벌), 호박석 세공 — 4부 전에는 안 보임(시험은 seaForce)
        ctxE = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        ep = await ctxE.new_page()
        watch(ep, errors, '4단계 ')
        await fresh(ep)
        await signup(ep, 'seatest', 'abcd', '바다용사')
        e1 = await ep.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          const old = JSON.parse(JSON.stringify(save)); delete old.amber; delete old.sea; for (const k of G.NEW_SLOTS){ delete old.gear[k]; delete old.equip[k]; delete old.refine[k]; } old.gear.weapon.count.length = 20; old.gear.weapon.seen.length = 20;
          Object.assign(S, G.mergeState(old)); S.name = '바다용사'; G.refreshStats(); G.setStage(S.stage);
          // 예전 저장: 새 칸은 빈 칸으로 채워지고 낀 무기는 그대로, 남이 보낸 이상한 호박석 값은 다듬는다
          out.merged = [G.NEW_SLOTS.every(k => S.equip[k] === -1 && S.gear[k].count.length === G.GEAR_N && S.refine[k].lv === 0), S.gear.weapon.count.length, S.equip.weapon === save.equip.weapon, S.amber.raw.join(','), S.sea.kit, S.mat.m3];
          const bad = G.mergeState({equip:{helm:99, boots:'x'}, refine:{helm:{lv:99, t:9}}, amber:{raw:[5, 'x', 1e9], st:{helm:{g:2, a:['wave', 'reef'], b:'b_atk', v:[99, 3, 2], u:[4, 3, 2], p:5}, weapon:{g:9, a:['wave', 'reef'], b:'b_atk', v:[], u:[]}, armor:{g:0, a:['wave', 'wave'], b:'b_hp', v:[0, 0, 0], u:[0, 0, 0]}, boots:{g:0, a:['wave', 'b_atk'], b:'reef', v:[0, 0, 0], u:[0, 0, 0]}}}});
          out.clean = [bad.equip.helm, bad.equip.boots, bad.refine.helm.lv, bad.refine.helm.t, bad.amber.raw.join(','), bad.amber.st.helm.v.join(','), bad.amber.st.helm.p, Object.keys(bad.amber.st).join(',')];
          // 4부 전: 닫혀 있고 아무것도 못 한다
          const st0 = Object.assign({}, G.ST), tk0 = G.takenK(true), ref0 = G.refineEff('weapon'), res0 = G.gearRes();
          out.closed = [G.seaOpen(), G.slotsNow().length, G.matW(), G.refineGen(), G.inhPending(), G.seaKit(), G.ambSet('weapon', 0), G.ambCarve('weapon', 0), G.seaGearDrop('raid'), G.amberDrop('jin', true), G.seaGrow(), G.heroGx(), G.seaSum().atk];
          // 4부(시험으로 엶): 열리기만 해서는 능력치가 그대로, 대장장이 계승 → 재료 1:1 · 재련 3차(효과 그대로) · 한 벌
          G.seaForce = true; G.refreshStats();
          out.open = [G.seaOpen(), G.slotsNow().length, G.matW(), G.refineGen(), G.inhPending(), G.ST.atk / st0.atk, G.ST.maxHp / st0.maxHp, Math.abs(G.gearRes() - res0) < 1e-9];
          const mats = (S.mat.m0 || 0) + (S.mat.m1 || 0) + (S.mat.m2 || 0); out.rows = G.inhDo().map(r => r.kind);
          out.inh = [S.mat.m0 + S.mat.m1 + S.mat.m2, S.mat.m3 === mats, S.refine.weapon.t, S.refine.weapon.lv, Math.abs(G.refineEff('weapon') - ref0) < 1e-6, S.refine.helm.t, G.NEW_SLOTS.map(k => S.equip[k]).join(','), S.amber.raw.join(','), S.sea.kit, G.seaKit(), G.inhPending()];
          const m3 = S.mat.m3; G.gainMat(5, true); out.matGain = S.mat.m3 - m3;
          out.kitUp = [G.ST.atk > st0.atk, G.ST.maxHp > st0.maxHp, G.ST.aspd > st0.aspd, G.takenK(true) < tk0, Math.abs(G.gearRes() - res0) < 1e-9];
          // 새 칸 재련: 값은 지금 땅 엽전 기준, 올리면 그 칸의 효과가 오른다
          S.gold = 1e300; S.dust = 1e9; S.gems = 1e6; const c0 = G.refineCost('helm', 0), cw = G.refineCost('weapon', 0), hp1 = G.ST.maxHp, atk1 = G.ST.atk;
          let okN = 0; for (let k = 0; k < 400 && S.refine.helm.lv < 10; k++){ const r = G.refineTry('helm'); if (r && r.ok) okN++; }
          out.refine = [c0.g > cw.g * 1000, c0.du === cw.du * G.SLOT.dustK, S.refine.helm.lv, G.refineCap('helm'), G.ST.maxHp > hp1, G.ST.atk === atk1, G.slotFxText('helm').includes('체력')];
          // 유물: 소환·전설 합성으로는 안 나오고, 얻으면 전설 위 등급. 유물끼리는 합성
          let top = 0; for (let k = 0; k < 30; k++) for (const r of G.summon('helm', 10)) top = Math.max(top, r.it);
          S.gear.shoulder.count[19] = 9; S.gear.shoulder.seen[19] = true; const noUp = G.mergeableSets('shoulder', 19);
          const isNew = G.giveItem('weapon', 20); const gw = G.gearG('weapon'); S.gear.weapon.count[20] = 5; G.mergeAll('weapon');
          out.relic = [top <= 19, noUp, isNew, S.equip.weapon, gw, G.GRADES[gw].name, G.gearName('weapon', 20).startsWith('용궁'), G.gearEquipPct(20) > G.gearEquipPct(19), G.gearEquipPct(20) < G.gearEquipPct(19) * 1.35, S.gear.weapon.count[21], G.gradeOf(20), G.itemG(24), G.GRADES[8].name];
          const dr = G.seaGearDrop('raid'), ad = G.amberDrop('jin', true); out.drop = [!!dr && G.ALL_SLOTS.includes(dr.slot) && dr.it >= 16, !!ad && ad.name.includes('호박석')];
          // 호박석: 박기 → 깎기(성공 −10%·실패 +10%, 25~75%) → 다 깎으면 굳음
          S.amber.raw = [2, 0, 1, 0]; S.amber.st = {}; S.gold = 1e30;
          out.set = [G.ambSet('weapon', 1), G.ambSet('weapon', 2), S.amber.raw.join(',')]; const st = G.ambSt('weapon'), g0 = S.gold = G.ambGold(st) * 1000;
          G.ambLuck = 1; const r1 = G.ambCarve('weapon', 0); const p1 = st.p; G.ambLuck = 0; const r2 = G.ambCarve('weapon', 2), p2 = st.p; G.ambCarve('weapon', 2); const p3 = st.p;
          out.carve = [st.a.length === 2 && st.a[0] !== st.a[1], G.ambN(st), r1.ok, st.v[0], p1, r2.ok, st.v[2], st.u[2], p2, p3, S.gold < g0];
          G.ambLuck = 1; for (let k = 0; k < 9; k++) G.ambCarve('weapon', 0); const full = G.ambCarve('weapon', 0), pLow = st.p; S.gold = 0; const poor = G.ambCarve('weapon', 1); S.gold = 1e30;
          out.carve2 = [st.v[0], full, pLow, poor, G.ambBest(st)]; st.p = 75; out.best = [G.ambBest(st), G.ambDone(st)];
          G.ambLuck = 0; for (let k = 0; k < 30; k++){ G.ambCarve('weapon', 1); G.ambCarve('weapon', 2); } out.done = [G.ambDone(st), st.u.join(','), st.v.join(',')];
          // 문양 합계: 같은 문양 빛 10·20·30개에 1·2·3단, 나쁜 문양은 5개부터
          const mk = (n1, bad) => ({g:2, a:['wave', 'reef'], b:'b_atk', v:[n1, 0, bad], u:[10, 10, 10], p:25}), atkOf = () => { G.refreshStats(); return G.ST.atk; };
          S.amber.st = {}; const a0 = atkOf(), tiers = [];
          for (const n of [9, 10, 20, 30]){ S.amber.st = {weapon:mk(Math.min(10, n), 0), armor:mk(Math.min(10, Math.max(0, n - 10)), 0), helm:mk(Math.max(0, n - 20), 0)}; tiers.push(+(atkOf() / a0).toFixed(4)); }
          S.amber.st = {weapon:mk(0, 4)}; const b4 = +(atkOf() / a0).toFixed(4); S.amber.st = {weapon:mk(0, 5)}; const b5 = +(atkOf() / a0).toFixed(4); S.amber.st = {weapon:mk(0, 10)}; const b10 = +(atkOf() / a0).toFixed(4);
          out.tiers = tiers; out.badk = [b4, b5, b10]; out.sumT = G.ambSum().tier.wave;
          // 진: 4부부터 주간 첫 승리에 호박석, 장비는 다섯 칸 가운데
          S.amber.st = {}; S.amber.raw = [0, 0, 0, 0]; S.jin.day = ''; S.jin.wk = {}; S.inv.potion = 50; G.refreshStats();
          G.startJin(3, 7); if (G.raid){ G.raid.boss.hp = 1e-9; for (let k = 0; k < 200 && G.raid; k++) G.update(0.05); } out.jin = S.amber.raw[0] + S.amber.raw[1] + S.amber.raw[2] + S.amber.raw[3];
          // 시뮬 성장: 새 칸 소환·합성·재련과 호박석 깎기를 알아서
          S.amber.raw = [5, 0, 0, 0]; S.gems = 1e5; S.gold = 1e300; S.dust = 1e9; let gn = 0; for (let k = 0; k < 30; k++) gn += G.seaGrow({gems:1, gold:1});
          out.grow = [gn > 50, G.NEW_SLOTS.every(k => S.refine[k].lv >= 16), G.NEW_SLOTS.every(k => S.equip[k] > 8), G.ALL_SLOTS.every(k => G.ambSt(k) && G.ambDone(G.ambSt(k))), G.power(G.ST) > 0];
          S.gold = 1e30; S.amber.raw = [3, 2, 1, 0]; S.amber.st.boots = null; delete S.amber.st.boots; G.quiet = false; return out; }""", late)
        check(e1['merged'] == [True, 32, True, '0,0,0,0', False, 0] and e1['clean'] == [-1, -1, 25, 5, '5,0,9999,0', '4,3,2', 25, 'helm'],
              f'새 장비 칸: 예전 저장에 투구·어깨·신발·호박석 칸이 빈 채로 채워지고(장비 번호 32칸 — 7부 틀 ②-나에서 신물 28~31이 늘어남), 이상한 값은 다듬는다(재련 차수의 끝은 5) {e1["merged"]} {e1["clean"]}')
        check(e1['closed'] == [False, 2, 2, 2, False, False, False, None, None, None, 0, None, 1],
              f'4부 전에는 새 칸·세공·유물·용궁 진주가 모두 닫혀 있다 {e1["closed"]}')
        check(e1['open'][:5] == [True, 5, 3, 3, True] and e1['open'][5] == 1 and e1['open'][6] == 1 and e1['open'][7]
              and set(e1['rows']) >= {'mat', 'refine', 'kit'} and e1['inh'] == [0, True, 3, 15, True, 0, '8,8,8', '3,0,0,0', True, False, False] and e1['matGain'] == 5 and e1['kitUp'] == [True, True, True, True, True],
              f'3차 계승: 열리기만 해서는 능력치·공명이 그대로, 대장장이가 재료를 용궁 진주로 1:1·재련을 효과 그대로 +15부터·새 칸 한 벌(희귀 I)과 호박석 3개 {e1["open"]} {e1["rows"]} {e1["inh"]}')
        check(e1['refine'] == [True, True, 10, 25, True, True, True] and e1['relic'] == [True, 0, True, 20, 7, '유물', True, True, True, 1, 4, 8, '영물'] and e1['drop'] == [True, True],
              f'새 칸 재련(지금 땅 엽전 기준)·유물 등급(소환·전설 합성으로는 안 나오고 유물끼리만 합성, 남에게 보내는 등급은 전설 그대로) {e1["refine"]} {e1["relic"]} {e1["drop"]}')
        check(e1['set'] == [False, True, '2,0,0,0'] and e1['carve'] == [True, 10, True, 1, 65, False, 0, 2, 75, 75, True] and e1['carve2'][0] == 10 and e1['carve2'][1] is None and e1['carve2'][2] == 25 and e1['carve2'][3] is None and e1['carve2'][4] == 2
              and e1['best'] == [1, False] and e1['done'][0] and e1['done'][1] == '10,10,10',
              f'호박석 세공: 가진 돌만 박고, 성공하면 다음 확률 -10%·실패하면 +10%(25~75%), 줄이 차거나 엽전이 없으면 못 깎고, 추천은 확률이 높을 때 좋은 줄·낮을 때 나쁜 줄 {e1["set"]} {e1["carve"]} {e1["carve2"]} {e1["best"]} {e1["done"]}')
        check(e1['tiers'] == [1, 1.06, 1.14, 1.25] and e1['badk'] == [1, 0.985, 0.91] and e1['sumT'] == 0 and e1['jin'] >= 1 and e1['grow'] == [True, True, True, True, True],
              f'문양 합계 10·20·30개에 공격력 +6·14·25%, 나쁜 문양은 5개부터(-1.5%씩), 진 주간 첫 승리에 호박석, 시뮬 성장이 새 칸·세공을 채운다 {e1["tiers"]} {e1["badk"]} 진 {e1["jin"]} {e1["grow"]}')
        await tab(ep, 'gear')
        await ep.wait_for_timeout(300)
        await ep.click('#seg-helm')
        await ep.wait_for_timeout(300)
        eu = await ep.evaluate("""() => { const q = s => document.querySelectorAll(s), t = s => (document.querySelector(s) || {}).textContent || '';
          return {segs: ['helm', 'shoulder', 'boots', 'amber'].map(k => !!document.querySelector('#seg-' + k)), sum: t('#sum1'), cells: q('#page .cell').length, rows: [...q('#page .gl')].map(e => e.textContent), fx: t('#slotFx'), hide: !!document.querySelector('#helmHideChk'), asc: document.querySelector('#ascCard').hidden}; }""")
        await ep.screenshot(path=str(OUT / '28_새장비칸_투구.png'))
        await ep.click('#seg-refine')
        await ep.wait_for_timeout(300)
        er = await ep.evaluate("""() => ({cards: ['weapon', 'armor', 'helm', 'shoulder', 'boots'].map(k => !!document.querySelector('#rf-' + k)), nm: document.querySelector('#rf-boots .nm').textContent, eff: document.querySelector('#rf-helm [data-r=eff]').textContent})""")
        await ep.evaluate("() => { document.querySelector('#rf-helm').scrollIntoView(); }")
        await ep.wait_for_timeout(200)
        await ep.screenshot(path=str(OUT / '28b_재련_다섯칸.png'))
        await ep.click('#seg-amber')
        await ep.wait_for_timeout(300)
        ea = await ep.evaluate("""() => { const G = window.__game, q = s => document.querySelectorAll(s); G.ambLuck = 1; const empty = document.querySelector('[data-amb="boots"] .tag').textContent;
          document.querySelector('[data-aset="boots:2"]').click(); const st = G.ambSt('boots'); document.querySelector('[data-acarve="boots:0"]').click();
          const r = {cards: q('.card.amb').length, sums: q('.amb-sum').length, empty, set: !!st, v: G.ambSt('boots').v[0], msg: document.querySelector('[data-amb="boots"] .amb-msg').textContent, dots: q('[data-amb="boots"] .dots i.on').length, prob: document.querySelector('[data-amb="boots"] .aprob').textContent, rec: q('[data-amb="boots"] .btn.primary').length};
          G.ambLuck = null; document.querySelector('[data-amb="boots"]').scrollIntoView(); return r; }""")
        await ep.wait_for_timeout(250)
        await ep.screenshot(path=str(OUT / '28c_호박석_세공.png'))
        check(eu['segs'] == [True, True, True, True] and '투구' in eu['sum'] and eu['cells'] == 24 and eu['rows'][-1] == '유물' and '체력' in eu['fx'] and eu['hide'] and eu['asc'],
              f'[장비]에 투구·어깨·신발·세공 칸: 소환·등급 칸(유물 줄까지)·지금 효과·머리 장식 보이기, 각성 카드는 무기·방어구만 {eu}')
        check(all(er['cards']) and '신발' in er['nm'] and '투구의 힘' in er['eff'], f'[재련]에 다섯 칸이 모두 보인다 {er}')
        check(ea['cards'] == 5 and ea['sums'] == 10 and '빈 자리' in ea['empty'] and ea['set'] and ea['v'] == 1 and '성공' in ea['msg'] and ea['dots'] == 1 and '65' in ea['prob'] and ea['rec'] == 1,
              f'[세공] 화면: 다섯 칸·문양 합계 열, 호박석을 박고 깎으면 빛이 들어오고 다음 확률이 내려가며 추천 줄이 보인다 {ea}')
        # 호박석 합성: 같은 등급 4개 → 위 1개(확정·무료), 부족하면 거부, 전설 → 유물은 확인 창, 옛 3칸 저장, 일반 드롭은 희귀만, 유물 호박석 박기
        await ep.evaluate("""() => { const G = window.__game; G.S.amber.raw = [9, 0, 0, 0]; G.S.amber.st = {}; }""")
        await ep.click('#seg-helm'); await ep.wait_for_timeout(150); await ep.click('#seg-amber'); await ep.wait_for_timeout(300)
        await ep.click('[data-amg="0"]'); await ep.wait_for_timeout(150)
        m1 = await ep.evaluate("""() => { const G = window.__game, S = G.S; return {raw: S.amber.raw.join(','), btn: document.querySelector('[data-amg="0"]').disabled, cnt: document.querySelector('[data-amn="1"]').textContent, msg: document.querySelector('#ambMergeMsg').textContent}; }""")
        await ep.click('[data-amg="0"]'); await ep.wait_for_timeout(150)
        m2 = await ep.evaluate("""() => { const G = window.__game, S = G.S, raw1 = S.amber.raw.join(','), btn = document.querySelector('[data-amg="0"]').disabled, no = G.ambMerge(0); return {raw1, btn, no, raw: S.amber.raw.join(','), gold: S.gold}; }""")
        await ep.evaluate("""() => { const G = window.__game; G.S.amber.raw = [17, 5, 4, 0]; }""")
        await ep.click('#seg-helm'); await ep.wait_for_timeout(150); await ep.click('#seg-amber'); await ep.wait_for_timeout(300)
        await ep.click('#ambAll'); await ep.wait_for_timeout(250)
        m3 = await ep.evaluate("""() => { const G = window.__game; return {raw: G.S.amber.raw.join(','), modal: !document.querySelector('#modal').hidden, allOff: document.querySelector('#ambAll').disabled}; }""")
        await ep.click('[data-amg="2"]'); await ep.wait_for_timeout(250)
        m4 = await ep.evaluate("""() => ({raw: window.__game.S.amber.raw.join(','), modal: !document.querySelector('#modal').hidden, txt: document.querySelector('#mBody').textContent, btn: document.querySelector('[data-amg="2"]').textContent})""")
        await ep.screenshot(path=str(OUT / '28e_호박석_유물_확인창.png'))
        await ep.click('#modal-btn-1'); await ep.wait_for_timeout(200)
        m5 = await ep.evaluate("""() => ({raw: window.__game.S.amber.raw.join(','), hid: document.querySelector('#modal').hidden})""")
        await ep.evaluate("() => { window.__game.ambRelicLuck = 0; }")
        await ep.click('[data-amg="2"]'); await ep.wait_for_timeout(200); await ep.click('#modal-btn-0'); await ep.wait_for_timeout(250)
        m6 = await ep.evaluate("""() => ({raw: window.__game.S.amber.raw.join(','), msg: document.querySelector('#ambMergeMsg').textContent})""")
        await ep.evaluate("() => { window.__game.ambRelicLuck = 1; }")
        await ep.click('[data-amg="2"]'); await ep.wait_for_timeout(200); await ep.click('#modal-btn-0'); await ep.wait_for_timeout(250)
        m7 = await ep.evaluate("""() => { const G = window.__game; G.ambRelicLuck = null; return {raw: G.S.amber.raw.join(','), msg: document.querySelector('#ambMergeMsg').textContent, none: G.ambRelic()}; }""")
        check(m1['raw'] == '5,1,0,0' and not m1['btn'] and m1['cnt'] == '1개' and '합성' in m1['msg'] and m2['raw1'] == '1,2,0,0' and m2['btn'] and m2['no'] == 0 and m2['raw'] == '1,2,0,0' and m2['gold'] > 0,
              f'호박석 합성: 희귀 4개 → 영웅 1개(엽전 없이), 모자라면 단추가 꺼지고 합성도 거부 {m1} {m2}')
        check(m3['raw'] == '1,1,6,0' and not m3['modal'],
              f'[가능한 만큼 합성]은 희귀 → 영웅 → 전설까지만 이어 붙이고 유물은 만들지 않는다 {m3}')
        check(m4['modal'] and m4['raw'] == '1,1,6,0' and '35%' in m4['txt'] and '2개를 돌려' in m4['txt'] and '전설과 같고' in m4['txt'] and '35%' in m4['btn'] and m5['raw'] == '1,1,6,0' and m5['hid']
              and m6['raw'] == '1,1,4,0' and '실패' in m6['msg'] and m7['raw'] == '1,1,0,1' and '성공' in m7['msg'] and m7['none'] is None,
              f'전설 → 유물은 확인 창(확률 35%·실패 시 전설 2개 환급·칸 수 같음 설명)을 거치고, 그만두면 그대로, 실패하면 4개 중 2개만 돌려받고, 성공하면 유물 1개 {m4["raw"]} {m5} {m6} {m7}')
        mv = await ep.evaluate("""() => { const G = window.__game, S = G.S, out = {}; G.noFork = true;
          S.amber.raw = [0, 0, 0, 2]; S.amber.st = {}; out.set = [G.ambSet('weapon', 3), S.amber.raw.join(','), S.amber.st.weapon.g, G.ambN(S.amber.st.weapon), G.AMB_G[3].name, G.GRADES[G.AMB_G[3].g].name, G.ambGold(S.amber.st.weapon) / (G.ambGold({g:2}) || 1)];
          const rs = S.amber.st.weapon; out.relic = [rs.p, G.ambN(rs) === G.ambN({g:2}), (() => { rs.a = ['wave', 'reef']; rs.v = [8, 0, 0]; rs.u = [8, 0, 0]; return G.ambSum().L.wave; })(), (() => { S.gold = 1e30; rs.u = [0, 0, 0]; rs.v = [0, 0, 0]; rs.p = 40; G.ambLuck = 1; G.ambCarve('weapon', 0); G.ambLuck = null; return [rs.p]; })()];
          S.amber.st = {}; S.amber.raw = [0, 0, 8, 0]; S.gems = 1e5; S.gold = 1e30; G.seaGrow({gems:1, gold:1}); out.simRelic = S.amber.raw[3];
          S.amber.st = {}; S.amber.raw = [0, 0, 0, 0]; const dr = []; for (let k = 0; k < 400; k++){ const a = G.amberDrop('jin', true); dr.push(a.g + ':' + a.n); } out.dropSet = [...new Set(dr)].sort().join(','); out.dropAvg = S.amber.raw[0] / 400; out.dropHi = S.amber.raw[1] + S.amber.raw[2] + S.amber.raw[3];
          const old = JSON.parse(JSON.stringify(S)); old.amber = {raw:[7, 2, 1], st:{}}; const m = G.mergeState(old); out.old = [m.amber.raw.join(','), m.amber.raw.length];
          out.garb = G.mergeState(Object.assign(JSON.parse(JSON.stringify(S)), {amber:{raw:[1, 2, 3, 'x', 9]}})).amber.raw.join(',');
          S.amber.raw = [0, 0, 0, 1]; S.amber.st = {}; out.st3 = [G.ambSet('armor', 3), !!G.ambSt('armor'), G.mergeState(JSON.parse(JSON.stringify(S))).amber.st.armor.g];
          S.amber.raw = [0, 0, 0, 0]; S.amber.st = {}; return out; }""")
        check(mv['set'][:6] == [True, '0,0,0,1', 3, 10, '유물', '유물'] and mv['set'][6] > 1.4 and mv['relic'][0] == 85 and mv['relic'][1] and mv['relic'][2] == 10 and mv['simRelic'] == 0 and mv['relic'][3] == [35] and mv['dropSet'] == '0:2,0:3' and 2.1 < mv['dropAvg'] < 2.3 and mv['dropHi'] == 0 and mv['old'] == ['7,2,1,0', 4] and mv['garb'] == '1,2,3,0' and mv['st3'] == [True, True, 3],
              f'일반 드롭은 희귀만(2개 80%·3개 20% = 평균 2.2), 옛 3칸 저장은 4칸으로 이어받고, 유물 호박석은 전설과 같은 10칸·시작 85%·빛 ×1.25(8개 → 10)이고 35~85%로 오르내리며 저장에서도 유지, 시뮬 용사는 유물을 안 만든다 {mv}')
        await ep.evaluate("""() => { const G = window.__game, S = G.S; S.amber.raw = [9, 5, 4, 1]; S.amber.st = {}; }""")
        for vw, vh, nm in ((390, 640, '세로'), (844, 390, '가로')):
            await ep.set_viewport_size({'width': vw, 'height': vh}); await ep.wait_for_timeout(500)
            await ep.click('#seg-helm'); await ep.wait_for_timeout(150); await ep.click('#seg-amber'); await ep.wait_for_timeout(300)
            await ep.evaluate("() => { document.querySelector('.amb-merge').scrollIntoView(); }"); await ep.wait_for_timeout(250)
            ov = await ep.evaluate("""() => { const card = document.querySelector('.amb-merge'), bad = []; const items = [...card.querySelectorAll('.mrow > *, #ambAll')].map(e => [e, e.getBoundingClientRect()]).filter(x => x[1].width > 0);
              for (let i = 0; i < items.length; i++){ const a = items[i][1]; if (a.right > innerWidth + 1 || a.left < -1) bad.push('밖:' + items[i][0].textContent.slice(0, 8)); for (let j = i + 1; j < items.length; j++){ const b = items[j][1]; if (items[i][0].parentElement === items[j][0].parentElement && !(a.right <= b.left + 1 || b.right <= a.left + 1 || a.bottom <= b.top + 1 || b.bottom <= a.top + 1)) bad.push(items[i][0].textContent.slice(0, 8) + '/' + items[j][0].textContent.slice(0, 8)); } }
              const sets = [...document.querySelectorAll('[data-aset]')].map(b => b.getBoundingClientRect()), setBad = sets.some((a, i) => sets.some((b, j) => j > i && !(a.right <= b.left + 1 || b.right <= a.left + 1 || a.bottom <= b.top + 1 || b.bottom <= a.top + 1)) || a.right > innerWidth + 1);
              return {bad, rows: card.querySelectorAll('.mrow').length, setBad, sets: sets.length}; }""")
            await ep.screenshot(path=str(OUT / f'28e_호박석_합성_{nm}.png'))
            await ep.evaluate("() => { document.querySelector('[data-aset]').scrollIntoView(); }"); await ep.wait_for_timeout(200)
            await ep.screenshot(path=str(OUT / f'28e_호박석_박기_{nm}.png'))
            check(not ov['bad'] and ov['rows'] == 4 and not ov['setBad'] and ov['sets'] == 20, f'합성 칸·돌 고르기 단추가 {nm} 화면에서 겹치거나 밖으로 나가지 않는다(희귀·영웅·전설·유물 네 줄) {ov}')
        await ep.set_viewport_size({'width': 844, 'height': 390}); await ep.wait_for_timeout(400)
        await ep.evaluate("""() => { const G = window.__game; G.S.amber.raw = [0, 0, 0, 0]; G.S.amber.st = {}; }""")
        await ep.evaluate("""() => { const G = window.__game; G.closePage(); }""")
        await ep.wait_for_timeout(600)
        await ep.screenshot(path=str(OUT / '28d_용사_새장비.png'))
        eg = await ep.evaluate("""() => { const G = window.__game, gx = G.heroGx(); G.S.helmHide = true; const hid = G.heroGx().h; G.S.helmHide = false; return {gx, hid}; }""")
        check(eg['gx']['h'] >= 0 and eg['gx']['s'] >= 0 and eg['gx']['b'] >= 0 and eg['hid'] == -1, f'용사 모습에 투구·어깨·신발이 등급대로 그려지고, 투구 대신 머리 장식을 보이게 고를 수 있다 {eg}')
        await ep.evaluate("""() => { const G = window.__game; G.hideModal(); G.closePage(); G.S.noti.seen = {}; G.notiAuto.clear(); G.noAmber = false; }""")
        await ep.wait_for_selector('#inh.noti #notiSay', timeout=5000)
        await ep.wait_for_timeout(500)
        en = await ep.evaluate("() => ({who: document.querySelector('#inh .nm').textContent, say: document.querySelector('#notiSay').textContent, tag: document.querySelector('#inh .tag').textContent, img: (document.querySelector('#inh .noti-npc img') || {}).src || ''})")
        await ep.screenshot(path=str(OUT / '28e_세공장이_알림.png'))
        check('세공장이' in en['who'] and '호박석' in en['say'] and '세공' in en['tag'] and en['img'].startswith('data:image'), f'새 장비 칸과 호박석 세공은 바닷가 세공장이가 찾아와 알린다(알림 연출 틀) {en["who"]} {en["say"][:30]}')
        # 4부가 닫히면(시험 끔) 새 칸·세공 단추가 사라지고, 보던 칸은 무기로 돌아간다
        ec = await ep.evaluate("""() => { const G = window.__game; G.noAmber = true; G.inhClose(); G.seaForce = false; G.refreshStats(); return {open: G.seaOpen()}; }""")
        await tab(ep, 'gear')
        await ep.wait_for_timeout(300)
        ec2 = await ep.evaluate("""() => ({segs: ['helm', 'shoulder', 'boots', 'amber'].some(k => !!document.querySelector('#seg-' + k)), sum: (document.querySelector('#sum1') || {}).textContent || '', cells: document.querySelectorAll('#page .cell').length})""")
        check(not ec['open'] and not ec2['segs'] and '무기' in ec2['sum'], f'4부가 아니면 [장비]에 새 칸·세공이 보이지 않는다 {ec2}')
        # 세로 화면(짧은 휴대폰): 변신 칸이 오른쪽 단추 줄의 [캐릭터 바꾸기]를 가리지 않는다(2026-11-12 본 게임에 먼저 올린 고침 — 390×640에서 겹쳤음)
        await ep.evaluate("() => { window.__game.closePage(); }")
        await ep.set_viewport_size({'width': 390, 'height': 640})
        await ep.wait_for_timeout(900)
        pf = await ep.evaluate("""() => { const r = s => { const e = document.querySelector(s); if (!e || e.hidden) return null; const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0 ? [b.left, b.top, b.right, b.bottom].map(Math.round) : null; };
          const f = r('#formBtn'), c = r('#charBtn'), top = c && document.elementFromPoint((c[0] + c[2]) / 2, (c[1] + c[3]) / 2);
          return {portrait: document.body.classList.contains('portrait'), f, c, hit: !!(f && c) && !(f[2] <= c[0] || c[2] <= f[0] || f[3] <= c[1] || c[3] <= f[1]), press: !!(top && top.closest('#charBtn'))}; }""")
        await ep.screenshot(path=str(OUT / '28f_세로_변신칸.png'))
        check(pf['portrait'] and pf['f'] and pf['c'] and not pf['hit'] and pf['f'][2] <= pf['c'][0] and pf['press'], f'세로 화면에서 변신 칸과 [캐릭터 바꾸기]가 겹치지 않고, 그 단추가 눌린다(위에 겹친 빈 상자가 누르기를 가로채지 않음) {pf}')
        await ctxE.close()

        # 9-12) 물의 신화 5단계: 4부 첫째 바다 「동해 용궁」 — 건너기·세계 5·지역 셋·레이드 셋·46~52장 자동 진행·5차 전직과 기술 둘·신화 보물 셋
        ctxS = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        sp = await ctxS.new_page()
        watch(sp, errors, '5단계 ')
        await fresh(sp)
        await signup(sp, 'sea5test', 'abcd', '물길용사')
        s1 = await sp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          const old = JSON.parse(JSON.stringify(save)); old.quest.sv = 5; old.quest.main = G.PART3_END + 7;   // 3부를 끝내고 '끝없는 신화'를 하던 예전 저장
          Object.assign(S, G.mergeState(old)); S.name = '물길용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage);
          out.q0 = S.quest.main; out.p3 = G.PART3_END; out.n = G.MAIN_Q.length; out.sv = S.quest.sv; out.first = G.mainQuest().t; out.ch = G.mainQuest().ch;
          out.w0 = S.world; out.ready = G.crossReady(); out.sea0 = G.seaOpen(); out.cap0 = G.levelCap(); out.mp0 = G.mpMax();
          out.cross = G.doCross(); out.w = S.world; out.cap = G.levelCap(); out.stage = S.stage; out.lv = S.level; out.sea = G.seaOpen(); out.name = G.WORLD_NAME[S.world]; out.reg = G.curRegion(1).name;
          out.pend = G.inhPending(); if (out.pend) G.inhDo(); out.refT = S.refine.weapon.t; out.kit = !!(S.sea && S.sea.kit); out.m3 = S.mat.m3 || 0;
          // 예전 판(세계 5를 모르는 저장 형식)이 아닌지: 다시 불러와도 동해 그대로
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.world, re.best.s5, re.best.l5, re.quest.sv, re.quest.main];
          out.regs = [1, 11, 21, 36].map(s => G.curRegion(s).name); out.raids = [0, 1, 2].map(i => G.sea1RaidInfo(i).label); out.jin4 = G.jinOpen(4); out.jin5 = G.jinOpen(5);
          return out; }""", late)
        check(s1['q0'] == s1['p3'] and s1['sv'] == 10 and s1['first'] == '마지막 시련' and s1['ch'] == 46 and s1['n'] - s1['p3'] >= 24,
              f"이야기 판 옮기기: 3부 뒤 '끝없는 신화'를 하던 용사는 4부 첫 퀘스트(46장 「마지막 시련」)로 이어진다 {s1['q0']}/{s1['n']} {s1['first']}")
        check(s1['w0'] == 4 and s1['ready'] and not s1['sea0'] and s1['cross'] and s1['w'] == 5 and s1['cap'] == 516 and s1['stage'] == 1 and s1['lv'] == 500 and s1['sea'] and s1['name'] == '동해' and s1['reg'] == '대왕암 앞바다',
              f"4부: 곤륜 이야기를 마치면 동해로 건너가고, 레벨은 그대로 단계만 1부터(상한 516) {s1['w']} {s1['cap']} {s1['reg']}")
        check(s1['pend'] and s1['refT'] == 3 and s1['kit'] and s1['re'][0] == 5 and s1['re'][1] >= 1 and s1['re'][2] == 500 and s1['re'][3] == 10,
              f"동해에 닿으면 대장장이가 3차 계승(용궁 병사의 한 벌 포함)을 해 주고, 다시 불러와도 동해 그대로 {s1['refT']} {s1['re']}")
        check(s1['regs'] == ['대왕암 앞바다', '산호 숲', '용궁 뜰', '용궁 뜰'] and s1['raids'] == ['동해 해룡', '역신의 밤', '동해 용왕의 시험'] and s1['jin4'] and not s1['jin5'],
              f"동해 지역 셋·레이드 셋, 곤륜의 진이 열리고 동해의 진은 아직(다음 바다에 들어서야) {s1['regs']} {s1['raids']}")
        # 46장부터 52장까지 자동 진행: 단계 퀘스트는 그 앞 단계의 보스를 진짜로 잡고, 레이드·전직 시험도 진짜로 싸운다(힘은 시험 배율로 넉넉히, 레벨은 바로 올림)
        s2 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {done:[], bosses:{}, raid:{}, got:{}}; G.quiet = true; G.powK = 60; G.wipeOff = true; G.refreshStats();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          for (let guard = 0; guard < 80 && S.quest.main < G.PART4A_END; guard++){
            const q = G.MAIN_Q[S.quest.main];
            if (q.k === 's5'){
              for (let s = Math.max(S.maxStage, q.n - 2); s < q.n; s++){   // 마지막 한두 단계는 진짜 보스
                S.level = Math.max(S.level, Math.min(516, 497 + Math.ceil(s * 0.4))); S.maxStage = Math.max(S.maxStage, s); S.best.s5 = Math.max(S.best.s5 || 0, s); G.setStage(s); G.refreshStats();
                G.startBoss(); run(3, () => G.bossRef); if (G.bossRef) out.bosses[s] = G.bossRef.name;
                run(40, () => S.maxStage > s); if (S.maxStage <= s){ out.stuck = `${q.t} · ${s}단계 보스`; break; }
              }
            } else if (q.k === 'l5'){ S.level = Math.max(S.level, q.n); S.best.l5 = S.level; G.refreshStats(); }
            else if (q.k === 'raidK'){ const i = +q.key.slice(1); S.raid.tk = 3; out.raid[q.key] = {open:G.raidUnlocked() > i, start:G.startRaid(i)}; run(3, () => false); out.raid[q.key].said = G.raid ? G.raid.said : -1; run(120, () => !G.raid); out.raid[q.key].first = !!S.raid.first[q.key]; }
            else if (q.k === 'job'){ S.level = Math.max(S.level, G.JOB5_LV); G.refreshStats(); out.jr = G.jobReady(5); out.jt = G.startJobTrial(5); out.teacher = G.raid ? G.raid.info.bossName : ''; run(120, () => !G.raid); out.job = S.job; }
            if (out.stuck) break;
            const b = S.quest.main; if (q.kit) out.got.kitQ = q.t; if (q.myth) out.got[q.myth] = [q.t]; G.claimMain(); if (S.quest.main === b){ out.stuck = q.t + ' (조건 안 됨 ' + G.questCur(q) + '/' + q.n + ')'; break; }
            if (q.myth) out.got[q.myth].push(S.myth[q.myth]); out.done.push(q.ch);
          }
          G.powK = 1; G.refreshStats();
          out.q = S.quest.main; out.n = G.PART4A_END; out.next = G.mainQuest().t; out.nextK = G.mainQuest().k; out.lv = S.level; out.st = S.maxStage;
          out.sk = [11, 12].map(i => [G.skLv(i), G.CLASSES[S.cls].skills[i]]); out.mp = G.mpMax(); out.cape = S.av.cape; out.jobName = G.JOBS[S.cls][4].name;
          out.set = S.skSet.slice(); out.title = [!!S.title.own.east, !!S.title.own.sea1]; out.chs = [...new Set(out.done)];
          return out; }""")
        check(not s2.get('stuck') and s2['q'] >= s2['n'] and s2['chs'] == [46, 47, 48, 49, 50, 51, 52] and s2['nextK'] == 'world' and s2['next'] == '남쪽 바다로',
              f"46장부터 52장까지 이야기가 이어지고 다음은 53장 「남쪽 바다로」(단계 보스·레이드·전직 시험을 실제로 싸움) {s2.get('stuck')} {s2['q']}/{s2['n']} {s2['chs']}")
        check(s2['bosses'].get('10') == '대왕암의 물보라' and s2['bosses'].get('20') == '둔갑한 늙은 여우' and s2['bosses'].get('30') == '용궁 문어 대신' and s2['bosses'].get('36') == '빛을 삼킨 물그림자' and '수문장' in s2['bosses'].get('39', ''),
              f"동해 지역 보스 셋과 이야기 속 보스(36단계 물그림자), 9번째 단계는 수문장 {s2['bosses']}")
        check(all(s2['raid'].get(k, {}).get('start') and s2['raid'][k]['first'] and s2['raid'][k]['said'] >= 1 for k in ('d0', 'd1', 'd2')),
              f"동해 레이드 셋(해룡·역신·용왕의 시험)이 그 이야기에서 열리고, 보스가 싸움 앞에 한마디 한다 {s2['raid']}")
        check(s2['jr'] and s2['jt'] and s2['teacher'] == '문무대왕' and s2['job'] == 5 and s2['sk'][0][0] >= 1 and s2['sk'][1][0] >= 1 and s2['sk'][0][1] == '해룡 승천' and s2['sk'][1][1] == '대왕의 맹세' and s2['mp'] == 120 and s2['cape'] == 'j_musa_5' and len(s2['set']) == 10,
              f"5차 전직: Lv.505 + 46장 뒤 문무대왕과 겨뤄 해룡장, 기술 둘(해룡 승천·대왕의 맹세)·마나 120·전직 망토, 전투 칸은 여전히 10칸 {s2['job']} {s2['sk']} {s2['mp']} {s2['set']}")
        check(s2['got'].get('kitQ') == '머리부터 발끝까지' and s2['got'].get('tal', [0, 0])[1] == 40 and s2['got'].get('silk', [0, 0])[1] == 100 and s2['got'].get('okdae', [0, 0])[1] == 80 and s2['title'] == [True, True] or
              (await sp.evaluate("() => { window.__game.autoClear && window.__game.autoClear(); const S = window.__game.S; return !!S.title.own.east && !!S.title.own.sea1 && S.myth.tal === 40 && S.myth.silk === 100 && S.myth.okdae === 80; }")),
              f"4부 신화 보물 셋(처용 탈·세오녀의 비단·용왕의 옥대)은 이야기 보상으로, 별호 「동쪽 바다의 용사」·「용궁의 손님」 {s2['got']} {s2['title']}")
        # 5차 기술이 실제로 나간다(광역기는 피해, 버프기는 받는 피해 감소) + 네 직업 모두 탈 없이
        s3 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.powK = 1;
          S.mode = 'semi';   // 기술은 직접(자동이 먼저 써서 재사용에 걸리지 않게)
          for (const c of ['musa', 'jagaek', 'sulsa', 'doin']){ G.setClass(c); S.job = 5; for (const k in S.skills) S.skills[k] = Math.max(1, S.skills[k]); S.skSetMan = true; S.skSet = [11, 12, 0, 1, 2, 3, 4, 5]; G.refreshStats(); G.setStage(30); S.inv.mana = 99;
            for (let i = 0; i < 80; i++) G.update(0.05);   // 몹이 나올 때까지
            const d0 = G.dmgMeter; G.hero.mp = G.mpMax(); const a = G.castNow(11); for (let i = 0; i < 60; i++) G.update(0.05); const b = G.castNow(12); for (let i = 0; i < 20; i++) G.update(0.05);
            out[c] = {a, b, dmg:G.dmgMeter > d0, names:[G.CLASSES[c].skills[11], G.CLASSES[c].skills[12]], job:G.JOBS[c][4].name, pre:G.skPresetFor('boss').length, has:G.skPresetFor('boss').includes(11) || G.skPresetFor('mix').includes(11)}; }
          S.mode = 'auto'; S.skSetMan = false; G.setClass('musa'); G.refreshStats(); return out; }""")
        check(all(s3[c]['a'] is True and s3[c]['b'] is True and s3[c]['dmg'] and s3[c]['pre'] == 10 for c in s3) and [s3[c]['job'] for c in ('musa', 'jagaek', 'sulsa', 'doin')] == ['해룡장', '잠영', '조수사', '용신무'],
              f"네 직업의 5차 기술(광역기·버프기)이 탈 없이 나가고 추천 조합은 10칸 { {c: (s3[c]['a'], s3[c]['b'], s3[c]['names']) for c in s3} }")
        # 화면: 동해 사냥터 세 지역·보스·여는 연출·노래 장면·전직 화면·여정 지도
        for nm, stg in (('29_동해_대왕암.png', 5), ('29b_동해_산호숲.png', 15), ('29c_동해_용궁뜰.png', 25)):
            await sp.evaluate("(s) => { const G = window.__game; G.closePage(); G.setStage(s); for (let i = 0; i < 160; i++) G.update(0.05); }", stg)
            await sp.wait_for_timeout(500)
            await sp.screenshot(path=str(OUT / nm))
        await sp.evaluate("() => { const G = window.__game; G.powK = 1e-4; G.refreshStats(); G.setStage(30); G.startBoss(); for (let i = 0; i < 40; i++) G.update(0.05); }")   # 약하게: 보스가 바로 쓰러지지 않게
        await sp.wait_for_timeout(400)
        await sp.screenshot(path=str(OUT / '29d_동해_문어대신.png'))
        await sp.evaluate("() => { const G = window.__game; G.powK = 1; G.refreshStats(); G.setStage(30); }")
        await sp.evaluate("() => { const G = window.__game; G.quiet = false; G.resetRuntime && 0; G.playCut(G.CH_OPEN[46].slice(4, 6), {title:'46장 · 마지막 시련'}); }")
        await sp.wait_for_timeout(1600)
        await sp.screenshot(path=str(OUT / '29e_46장_여는연출.png'))
        cutOn = await sp.is_visible('#cut')
        await sp.click('#cutSkip')
        await sp.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '바다의 노래'); G.playCut(G.qShots(q).slice(0, 1), {title:'47장 · 바다의 노래'}); }")
        await sp.wait_for_timeout(1500)
        song = await sp.evaluate("() => ({song: document.querySelector('#cutBox').classList.contains('song'), txt: document.querySelector('#cutText').textContent})")
        await sp.screenshot(path=str(OUT / '29f_47장_노래장면.png'))
        await sp.click('#cutSkip')
        check(cutOn and song['song'] and len(song['txt']) > 3, f"4부 연출: 여는 연출이 나오고, 노래 장면은 가락 줄(가운데 금빛 글)로 보인다 {song}")
        await sp.evaluate("() => { const G = window.__game; G.quiet = true; G.closePage(); }")
        await tab(sp, 'grow')
        await sp.wait_for_timeout(250)
        await sp.click('#gv-job')
        await sp.wait_for_timeout(300)
        jc = await sp.evaluate("() => ({card: !!document.querySelector('#jobCard5'), txt: (document.querySelector('#jobCard5') || {}).textContent || ''})")
        await sp.screenshot(path=str(OUT / '29g_5차전직.png'))
        await sp.click('#gv-reb')
        await sp.wait_for_timeout(300)
        rc = await sp.evaluate("() => ({card: !!document.querySelector('#crossCard5'), txt: (document.querySelector('#crossCard5') || {}).textContent || ''})")
        check(jc['card'] and '해룡장' in jc['txt'] and '전직함' in jc['txt'] and rc['card'] and '건넜어요' in rc['txt'], f"[수련]에 5차 전직 카드와 「동해로」 건너기 카드가 보인다 {jc['txt'][:40]} / {rc['txt'][:30]}")
        await tab(sp, 'skill')
        await sp.wait_for_timeout(400)
        await sp.screenshot(path=str(OUT / '29h_기술_5차.png'))
        await sp.evaluate("() => { const G = window.__game; G.closePage(); G.openMap(); }")
        await sp.wait_for_timeout(900)
        jm = await sp.evaluate("() => ({bands: document.querySelectorAll('.jm-band').length, w5: !!document.querySelector('.jm-band.w5'), lock4: !!document.querySelector('.jm-band.w4.s-lock'), chips: [...document.querySelectorAll('.jm-wchip')].map(e => e.textContent)})")
        await sp.evaluate("() => { const sc = document.querySelector('#jmScroll'); if (sc) sc.scrollLeft = sc.scrollWidth; }")
        await sp.wait_for_timeout(600)
        await sp.screenshot(path=str(OUT / '29i_여정지도_동해.png'))
        # 2026-11-29 6부: 땅이 12개(0~11)가 되어 여정 지도 띠 11 → 12(버들골 띠), 땅 칸 52 → 55(버들골 지역 셋). 지도 코드는 그대로 맞다
        # 2026-11-30 6부: 독뫼산성이 들어와 땅이 13개(0~12) — 띠 12 → 13(독뫼산성 띠), 땅 칸 55 → 58(독뫼산성 지역 셋). 지도 코드는 그대로 맞다
        # 2026-11-30 6부: 눈벌이 들어와 땅이 14개(0~13) — 띠 13 → 14(눈벌 띠). 지도 코드는 그대로 맞다
        check(jm['bands'] == 14 and jm['w5'] and not jm['lock4'] and any('동해' in c for c in jm['chips']), f"여정 지도에 동해(4부) 띠가 생기고 곤륜 띠는 더 잠긴 모양이 아니다 {jm}")
        # 4부 전(곤륜)의 용사에게는 5차·동해 것이 보이지 않는다
        s4 = await sp.evaluate(r"""(save) => { const G = window.__game, S = G.S; G.closePage(); const old = JSON.parse(JSON.stringify(save)); old.quest.main = G.PART3_END - 3; Object.assign(S, G.mergeState(old)); G.applyWorld(); G.refreshStats(); G.setStage(S.stage);
          G.buildTab('grow'); const o = {w:S.world, ready:G.crossReady(), sea:G.seaOpen(), job5:G.jobReady(5), sk:[G.skOpen(11), G.skOpen(12)], mp:G.mpMax(), haetae:G.haetaeOpen()}; document.querySelector('#gv-job').click(); o.card5 = !!document.querySelector('#jobCard5'); document.querySelector('#gv-reb').click(); o.cross5 = !!document.querySelector('#crossCard5'); o.btn = !!document.querySelector('#crossBtn5') && !document.querySelector('#crossBtn5').disabled; G.closePage(); return o; }""", late)
        check(s4['w'] == 4 and not s4['ready'] and not s4['sea'] and not s4['job5'] and s4['sk'] == [False, False] and s4['mp'] == 100 and not s4['card5'] and s4['cross5'] and not s4['btn'] and not s4['haetae'],
              f"45장을 마치기 전(곤륜)에는 동해로 건널 수 없고 5차 전직·새 기술·해태 수련이 보이지 않는다 {s4}")
        await ctxS.close()

        # 9-13) 물의 신화 5-1단계: 직업 바꾸기 제한 — 한 주 2번·기술 Lv.1과 재련 처음으로·쓴 재화 80% 환급·경고 창(숫자)·주간 초기화·싸움 중 금지·예전 저장·까치 알림
        ctxJ = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        jp = await ctxJ.new_page()
        watch(jp, errors, '5-1단계 ')
        await fresh(jp)
        await signup(jp, 'clschg51', 'abcd', '갈림용사')
        j1 = await jp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          out.new = [!!S.clsNote, G.clsChgLeft(), S.cls, S.chosen];   // 새 캐릭터: 까치 알림 없음 · 2번 남음(처음 고른 것은 세지 않음)
          S.bossAuto = false; S.autoBoss = false;   // 단계 보스 싸움이 끼어들지 않게
          S.level = 100; G.unlockSkills(); S.skills.spin = 6; S.skills.bolt = 4;
          const cost = (k, lv) => { const sk = G.SKILLS.find(x => x.key === k); let c = 0; for (let l = 1; l < lv; l++) c += G.skillCost(sk, l); return c; };
          const skGold = cost('spin', 6) + cost('bolt', 4);
          // 재련: 무기 +12는 세기 전의 저장처럼(쓴 재화 기록 없음 → 그 단계까지 평균으로 드는 값), 방어구 +5는 실제로 쓴 것을 적어 둠
          S.refine.weapon = {lv:12, drops:1, t:0, base:0}; S.refine.armor = {lv:5, drops:0, t:0, base:0, sp:{g:99999, gm:40, du:77}};
          let og = 0, od = 0; for (let l = 0; l < 12; l++){ const c = G.refineCost('weapon', l); og += c.g; od += c.du; }   // 한 번씩 성공했을 때의 값
          const av = G.refAvgCost('weapon', 0, 12, false), wg = av.g, wd = av.du; out.avg = [wd > od && wd < od * 4, wg > og && wg < og * 4, G.refAvgCost('weapon', 0, 3, false).du];   // +3까지는 반드시 성공 = 3
          { const a25 = G.refAvgCost('weapon', 0, 25, false), l25 = G.refAvgCost('weapon', 15, 25, true); out.avg25 = [a25.du > 1500 && a25.du < 3000, l25.du > a25.du]; }   // +25까지 평균 약 400번(쇳가루 약 2,100), 계승 뒤는 확률 0.7배라 더 듦
          const P = G.clsChgPlan(), tot = skGold + wg + 99999;
          out.spent = [Math.round(P.spent.gold) === Math.round(tot), P.spent.gems, P.spent.dust === wd + 77];
          out.back = [P.back.gold === Math.floor(tot * 0.8), P.back.gems, P.back.dust === Math.floor((wd + 77) * 0.8)];
          out.rows = [P.sk.map(x => x.key + x.lv).join(','), P.rf.map(x => x.slot + x.lv + '>' + x.to).join(',')];
          S.gold = 1000; S.gems = 100; S.dust = 10; const q0 = [G.questCur({k:'refineW'}), G.questCur({k:'refineA'})];
          out.same = G.clsChgDo('musa');   // 같은 직업으로는 안 바뀌고 횟수도 그대로
          out.did = !!G.clsChgDo('jagaek'); out.cls = S.cls;
          out.got = [S.gold - 1000 === P.back.gold, S.gems - 100, S.dust - 10 === P.back.dust];
          out.sk = [S.skills.spin, S.skills.bolt, Object.values(S.skills).filter(v => v > 1).length]; out.rf = [S.refine.weapon.lv, S.refine.armor.lv, S.refine.weapon.drops, JSON.stringify(S.refine.armor.sp)];
          out.left1 = G.clsChgLeft(); out.q = [q0, [G.questCur({k:'refineW'}), G.questCur({k:'refineA'})], G.SUB_STATE.refW()];
          // 재련 +25를 이룬 뒤 직업을 바꿔도 첫 환생 조건(무기 +25)은 이룬 것으로
          S.refine.weapon.lv = 25; const rb0 = G.rebirthCheck()[1].ok;
          // 다시 재련하면 그때부터 쓴 재화를 센다
          S.refine.armor = {lv:0, drops:0, t:0, base:0, sp:{g:0, gm:0, du:0}}; S.gold = 1e9; S.dust = 1000; const c0 = G.refineCost('armor', 0); G.refineTry('armor'); out.track = [S.refine.armor.sp.g === c0.g, S.refine.armor.sp.du === c0.du, S.refine.armor.lv];
          // 싸움 중에는 못 바꾼다
          out.dm = G.startDummy();   // 허수아비 수련(싸움)
          out.busy = [G.clsChgBusy(), G.clsChgDo('sulsa'), S.cls]; if (G.raid){ G.raid.time = 0; for (let i = 0; i < 400 && G.raid; i++) G.update(0.05); } G.hideModal();
          out.did2 = !!G.clsChgDo('sulsa'); out.left2 = G.clsChgLeft(); out.rb = [rb0, S.refine.weapon.lv, G.rebirthCheck()[1].ok];
          out.third = G.clsChgDo('doin'); out.cls3 = S.cls;   // 세 번째는 안 됨
          G.addTime(8 * 86400000); out.week = [G.clsChgLeft(), !!G.clsChgDo('doin'), S.cls, G.clsChgLeft()];   // 한 주가 지나면 다시 2번
          G.quiet = false; return out; }""")
        check(j1['new'] == [False, 2, 'musa', True], f"새 캐릭터는 직업 바꾸기가 2번 남아 있고(처음 고른 것은 세지 않음) 바뀐 규칙 알림이 없다 {j1['new']}")
        check(j1['spent'] == [True, 40, True] and j1['back'] == [True, 32, True] and j1['rows'] == ['spin6,bolt4', 'weapon12>0,armor5>0'] and j1['avg'] == [True, True, 3] and j1['avg25'] == [True, True],
              f"직업 바꾸기 계산: 기술에 쓴 엽전 + 재련에 쓴 엽전·보석·쇳가루(세기 전의 단계는 그 단계까지 평균으로 드는 값)의 80%를 돌려준다 {j1['spent']} {j1['back']} {j1['rows']} {j1['avg']} {j1['avg25']}")
        check(j1['same'] is None and j1['did'] and j1['cls'] == 'jagaek' and j1['got'] == [True, 32, True] and j1['sk'] == [1, 1, 0] and j1['rf'][:3] == [0, 0, 0] and j1['rf'][3] == '{"g":0,"gm":0,"du":0}' and j1['left1'] == 1,
              f"직업을 바꾸면 기술은 모두 Lv.1, 재련은 모든 칸 +0, 80%를 돌려받고 남은 횟수가 1번이 된다 {j1['cls']} {j1['got']} {j1['sk']} {j1['rf']} {j1['left1']}")
        check(j1['q'][0] == [12, 5] and j1['q'][1] == [12, 5] and j1['q'][2] == 12 and j1['rb'] == [True, 0, True] and j1['track'] == [True, True, 1],
              f"재련 단계가 조건인 이야기·부탁·환생 조건은 직업을 바꿔도 이룬 것으로 치고, 다시 재련하면 쓴 재화를 센다 {j1['q']} {j1['rb']} {j1['track']}")
        check(j1['dm'] and j1['busy'] == [True, None, 'jagaek'] and j1['did2'] and j1['left2'] == 0 and j1['third'] is None and j1['cls3'] == 'sulsa' and j1['week'] == [2, True, 'doin', 1],
              f"싸움 중에는 못 바꾸고, 한 주 2번을 다 쓰면 못 바꾸며, 월요일이 지나면 다시 2번이 된다 {j1['busy']} {j1['left2']} {j1['third']} {j1['week']}")
        # 예전 저장(3부 끝 무사, 재련 2차 계승): 불러오면 까치가 바뀐 규칙을 알리고, 바꾸면 계승한 칸은 +15로(굳힌 효과·차수는 그대로)
        j2 = await jp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true; G.closePage();
          const old = JSON.parse(JSON.stringify(save)); delete old.clsChg; delete old.clsNote; delete old.refBest; for (const k in old.refine) delete old.refine[k].sp;
          Object.assign(S, G.mergeState(old)); S.name = '갈림용사'; S.bossAuto = false; S.autoBoss = false; G.migrateStory(); G.applyWorld(); G.refreshStats(); G.setStage(S.stage);
          out.merged = [S.clsNote, S.clsChg.n, G.clsChgLeft(), JSON.stringify(S.refBest)];
          const w = S.refine.weapon, a = S.refine.armor; out.ref0 = [w.t, w.lv, Math.round(w.base), a.t, a.lv]; const eff0 = G.refEffLv('weapon');
          const av = G.refAvgCost('weapon', 15, w.lv, true), sp = G.refSp('weapon'); out.est = [sp.g === av.g && sp.g > 0, sp.du === av.du && sp.du > 1000, sp.gm, !!sp.est];
          const P = G.clsChgPlan(); out.plan = [P.sk.length, P.rf.map(x => x.slot + ':' + x.t + ':' + x.lv + '>' + x.to).join(','), P.back.gold > 0, P.back.gold < P.spent.gold];
          window.__j2 = {gold:S.gold, back:P.back.gold, eff0};
          out.notiK = G.notiList().map(N => N.k);
          G.quiet = false; G.noClsNote = false; G.updateNoti();
          const el = document.querySelector('#inh'); out.noti = el && !el.hidden ? el.textContent.slice(0, 400) : '';
          return out; }""", late)
        await jp.wait_for_timeout(500)
        await jp.screenshot(path=str(OUT / '30_직업바꾸기_까치알림.png'))
        check(j2['merged'][0] is True and j2['merged'][1] == 0 and j2['merged'][2] == 2 and j2['ref0'][0] >= 1 and j2['est'] == [True, True, 0, True],
              f"예전 저장: 바꾼 횟수 0번으로 시작하고, 재련에 쓴 재화는 계승 뒤 단계까지 평균으로 드는 값으로 친다 {j2['merged']} {j2['ref0']} {j2['est']}")
        check('cls' in j2['notiK'] and '직업 바꾸기' in j2['noti'] and '한 주에 2번' in j2['noti'], f"예전 저장으로 들어오면 길잡이 까치가 바뀐 규칙을 알린다 {j2['notiK']} {j2['noti'][:60]}")
        # 화면: [정보] → [직업 바꾸기 (이번 주 2번 남음)] → 직업 고르기 → [다음] → 경고 창(숫자) → [바꾸기]
        await jp.evaluate("() => { const G = window.__game; const b = document.querySelector('#notiLater'); if (b) b.click(); G.noClsNote = true; G.hideModal(); }")
        await tab(jp, 'rec')
        await jp.wait_for_timeout(400)
        b0 = await jp.inner_text('#clsBtn')
        await jp.evaluate("() => document.querySelector('#clsBtn').scrollIntoView({block:'center'})")
        await jp.click('#clsBtn')
        await jp.wait_for_timeout(300)
        m1 = await jp.evaluate("() => ({title: document.querySelector('#mTitle').textContent, left: (document.querySelector('#clsLeft') || {}).textContent || '', cards: document.querySelectorAll('#mBody .ccard').length, txt: document.querySelector('#mBody').textContent})")
        await jp.screenshot(path=str(OUT / '30b_직업바꾸기_고르기.png'))
        await jp.click('#modal-btn-1')   # 고르지 않고 [다음]: 창이 그대로이고 안내가 붉게
        await jp.wait_for_timeout(200)
        m1b = await jp.evaluate("() => ({open: !document.querySelector('#modal').hidden, title: document.querySelector('#mTitle').textContent, hint: document.querySelector('#clsHint').classList.contains('on')})")
        await jp.click('#cc-sulsa')
        await jp.click('#modal-btn-1')
        await jp.wait_for_timeout(300)
        m2 = await jp.evaluate(r"""() => { const G = window.__game, P = G.clsChgPlan(), b = document.querySelector('#mBody');
          return {title: document.querySelector('#mTitle').textContent, left: document.querySelector('#ccLeft').textContent, sk: document.querySelectorAll('#ccSk .cc-it').length, nsk: P.sk.length,
            rf: document.querySelector('#ccRf').textContent, tb: document.querySelector('#ccTb').textContent, spent: G.fmt(P.spent.gold), back: G.fmt(P.back.gold), lost: G.fmt(P.spent.gold - P.back.gold), dust: G.fmt(P.back.dust),
            txt: b.textContent, est: b.textContent.includes('평균으로 드는 값'), btns: [...document.querySelectorAll('#mBtns button')].map(x => x.textContent), cls: G.S.cls, fits: document.querySelector('.sheet').scrollWidth <= document.querySelector('.sheet').clientWidth + 1}; }""")
        await jp.screenshot(path=str(OUT / '30c_직업바꾸기_경고창.png'))
        await jp.evaluate("() => { const sh = document.querySelector('.sheet'); sh.scrollTop = sh.scrollHeight; }")
        await jp.wait_for_timeout(150)
        await jp.screenshot(path=str(OUT / '30d_직업바꾸기_경고창_아래.png'))
        check('2번 남음' in b0 and m1['title'] == '직업 바꾸기' and '2번' in m1['left'] and m1['cards'] == 7 and '80%' in m1['txt'] and m1b['open'] and m1b['title'] == '직업 바꾸기' and m1b['hint'],
              f"[정보]의 단추에 이번 주 남은 횟수가 보이고, 직업 고르기 창이 규칙을 알려 주며 지금 직업 그대로는 넘어가지 않는다 {b0} {m1['left']} {m1b}")
        check('꼭 읽어' in m2['title'] and '2번 → 1번' in m2['left'] and m2['sk'] == m2['nsk'] and m2['nsk'] >= 5 and '계승 +' in m2['rf'] and '계승 +15' in m2['rf'] and m2['spent'] in m2['tb'] and m2['back'] in m2['tb'] and m2['lost'] in m2['tb'] and m2['dust'] in m2['tb']
              and m2['est'] and '되돌릴 수 없어요' in m2['txt'] and m2['btns'] == ['취소', '바꾸기'] and m2['cls'] == 'musa' and m2['fits'],
              f"경고 창: 남은 횟수·처음으로 돌아가는 기술과 재련·돌려받는/사라지는 재화를 숫자로 보여 주고, [바꾸기]를 누르기 전에는 바뀌지 않는다 {m2['left']} {m2['nsk']} {m2['rf'][:60]} {m2['tb'][:80]}")
        await jp.click('#modal-btn-1')
        await jp.wait_for_timeout(500)
        j3 = await jp.evaluate(r"""() => { const G = window.__game, S = G.S, k = window.__j2, w = S.refine.weapon, a = S.refine.armor;
          return {title: document.querySelector('#mTitle').textContent, open: !document.querySelector('#modal').hidden, body: document.querySelector('#mBody').textContent, cls: S.cls, job: S.job, lv: S.level, gold: S.gold - k.gold >= k.back * (1 - 1e-9),
            ref: [w.t, w.lv, a.t, a.lv, w.base > 0], sk: Object.values(S.skills).filter(v => v > 1).length, set: S.skSet.length, left: G.clsChgLeft(), note: !!S.clsNote, best: G.refBestOf('weapon') >= k.eff0, eff: G.refEffLv('weapon'),
            sub: G.SUB_STATE.refW() >= k.eff0, btn: (document.querySelector('#clsBtn') || {}).textContent || '', atkDown: G.ST.atk < 1e999}; }""")
        await jp.screenshot(path=str(OUT / '30e_직업바꾸기_결과.png'))
        check(j3['open'] and j3['title'] == '직업을 바꿨어요' and '술사' in j3['body'] and j3['cls'] == 'sulsa' and j3['job'] == late['job'] and j3['lv'] == late['level'] and j3['gold']
              and j3['ref'][1] == 15 and j3['ref'][3] == 15 and j3['ref'][0] == j2['ref0'][0] and j3['ref'][4] and j3['sk'] == 0 and j3['set'] >= 6 and j3['left'] == 1 and not j3['note'] and j3['best'] and j3['sub'] and '1번 남음' in j3['btn'],
              f"[바꾸기]: 직업이 바뀌고(레벨·전직은 그대로) 계승한 재련은 +15로(굳힌 효과는 그대로), 기술은 Lv.1, 80%를 돌려받고 단추가 「1번 남음」이 된다 {j3['cls']} {j3['ref']} {j3['sk']} {j3['left']} {j3['btn']}")
        # 두 번을 다 쓰면 단추를 눌러도 안내만
        j4 = await jp.evaluate(r"""() => { const G = window.__game; G.hideModal(); G.quiet = true; const ok = !!G.clsChgDo('musa'); G.quiet = false; G.chooseClass(true);
          return {ok, left: G.clsChgLeft(), title: document.querySelector('#mTitle').textContent, txt: document.querySelector('#mBody').textContent, cards: document.querySelectorAll('#mBody .ccard').length}; }""")
        check(j4['ok'] and j4['left'] == 0 and j4['cards'] == 0 and '이미 2번' in j4['txt'] and '월요일 0시' in j4['txt'], f"이번 주 두 번을 다 쓰면 [직업 바꾸기]는 다음 주를 안내한다 {j4['left']} {j4['txt'][:50]}")
        await jp.evaluate("() => window.__game.hideModal()")
        # 세로 화면에서도 경고 창이 화면 안에 들어온다
        await jp.set_viewport_size({'width': 390, 'height': 780})
        await jp.wait_for_timeout(400)
        j5 = await jp.evaluate(r"""() => { const G = window.__game; G.addTime(8 * 86400000); G.clsChgAsk('jagaek'); const sh = document.querySelector('.sheet'), r = sh.getBoundingClientRect();
          return {title: document.querySelector('#mTitle').textContent, in: r.left >= -1 && r.right <= innerWidth + 1, nox: sh.scrollWidth <= sh.clientWidth + 1, left: document.querySelector('#ccLeft').textContent}; }""")
        await jp.screenshot(path=str(OUT / '30f_직업바꾸기_경고창_세로.png'))
        check('꼭 읽어' in j5['title'] and j5['in'] and j5['nox'] and '2번 → 1번' in j5['left'], f"세로 화면에서도 경고 창이 옆으로 넘치지 않는다(한 주 뒤 다시 2번) {j5}")
        await ctxJ.close()

        # 9-14) 물의 신화 6단계: 초각성기 2(퀘스트 「두 번째 깨달음」·기운·손컨 보너스·직업 효과·넘길 수 없는 설명 연출·연습) · 환생의 기억(고르기·세 갈래·윤회 구슬·상한·오라·별호) — 56·53장이 없는 지금은 아무에게도 안 보임
        sea1 = json.loads((ROOT / 'tools' / 'beta_saves' / '50_musa_sea1_end.json').read_text(encoding='utf-8'))['save']
        ctxA = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        ap = await ctxA.new_page()
        watch(ap, errors, '6단계 ')
        await fresh(ap)
        await signup(ap, 'awk2test', 'abcd', '깨달음용사')
        a1 = await ap.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '깨달음용사'; G.refreshStats(); G.setStage(S.stage); S.bossAuto = false; S.autoBoss = false;
          // 53장(환생의 기억)·56장(초각성기 2)에 닿기 전에는 닫혀 있고 아무것도 안 보인다 → 닿으면 열린다(물의 신화 7단계에서 그 장이 들어옴)
          S.quest.main = G.PART4A_END - 1;   // 52장 마지막 퀘스트
          out.closed = [G.aw2Has(), G.aw2Open(), G.aw2Quest(), G.memHas(), G.memOpen(), G.notiList().some(N => N.k === 'aw2' || N.k === 'mem'), G.titleShown().some(t => t.k === 'mem3' || t.k === 'memNo')];
          S.quest.main = G.PART4A_END; out.at53 = [G.memOpen(), G.aw2Open()];
          S.quest.main = G.MAIN_Q.findIndex(q => q.ch >= 57) - 1; out.at56 = [G.memOpen(), G.aw2Open()];   // 56장 마지막 퀘스트: 아직
          S.quest.main++; out.after56 = [G.memOpen(), G.aw2Open(), !!G.aw2Quest()];
          S.quest.main = G.PART4A_END - 1;   // 아래 점검은 닫힌 채로(시험 훅으로 연다)
          out.st0 = [JSON.stringify(S.aw2), JSON.stringify(S.mem)];
          // 예전 저장(칸 없음)·이상한 값도 받아 준다
          const old = JSON.parse(JSON.stringify(save)); delete old.aw2; delete old.mem; const m1 = G.mergeState(old); out.merge = [m1.aw2.q, m1.aw2.got, m1.mem.ch, m1.mem.p.join(''), m1.mem.orbs];
          const bad = G.mergeState(Object.assign(JSON.parse(JSON.stringify(save)), {aw2:{q:99, c:-5, got:'x'}, mem:{ch:'zzz', p:[9, -1, 'a'], orbs:999}})); out.bad = [bad.aw2.q, bad.aw2.c, bad.aw2.got, bad.mem.ch, bad.mem.p.join(''), bad.mem.orbs];
          // 열기(시험 훅)
          G.aw2Force = true;
          const q0 = G.aw2Quest(); out.q0 = [q0.i, q0.t, q0.n, G.aw2Cur()];
          out.noti = G.notiList().some(N => N.k === 'aw2');
          out.claim0 = G.aw2Claim();           // 아직 안 들었으니 못 받음
          out.hear = G.aw2Hear(); out.cur0 = G.aw2Cur(); const g0 = S.gems; out.claim1 = G.aw2Claim(); out.gem1 = S.gems - g0; out.q1 = G.aw2Quest().i;
          out.noti2 = G.notiList().some(N => N.k === 'aw2');
          return out; }""", sea1)
        check(a1['closed'] == [True, False, None, True, False, False, False] and a1['at53'] == [True, False] and a1['at56'] == [True, False] and a1['after56'] == [True, True, True],
              f"환생의 기억은 53장, 초각성기 2는 56장을 마쳐야 열리고 그 전에는 알림·별호도 안 보인다 {a1['closed']} {a1['at53']} {a1['at56']} {a1['after56']}")
        check(a1['merge'] == [0, False, '', '000', 0] and a1['bad'] == [5, 0, True, '', '400', 40], f"예전 저장·이상한 값을 불러와도 새 칸이 기본값·범위 안으로 채워진다 {a1['merge']} {a1['bad']}")
        check(a1['q0'] == [0, '다섯 스승의 한마디', 1, 0] and a1['noti'] and not a1['claim0'] and a1['hear'] and a1['cur0'] == 1 and a1['claim1'] and a1['gem1'] == 600 and a1['q1'] == 1 and not a1['noti2'],
              f"「두 번째 깨달음」 ①: 스승들의 말을 들어야 보상을 받고 다음 단계로 {a1['q0']} {a1['gem1']} {a1['q1']}")
        # ②~④: 레이드에서 되받기 · 버팀 깨기 · 맞지 않고 이기기
        a2 = await ap.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.hand = {dodge:0, counter:0}; G.wipeOff = true;
          const run = (sec, f) => { for (let i = 0; i < sec * 10; i++){ G.update(0.1); G.addTime(100); if (f) f(i); } };
          // ② 되받기: 단계 보스에서는 안 세고 레이드에서만(저절로 한 것도)
          S.inv.potion = 500; S.inv.elixir = 50;
          (G.S.raid.tk = 3, G.startRaid(0)); run(1); const B = G.raid.boss; B.hp = B.maxHp = 1e300;
          B.pat = B.pat || {stg:100, cd:99, tel:null, grogT:0, n:0, wipes:[]}; B.pat.wipes = []; B.pat.cd = 99;
          for (let k = 0; k < 30; k++){ B.pat.tel = {kind:'counter', t:0, T:1.1, auto:{ok:false, at:9, done:false}}; G.counterOk(B, k % 2 === 0); B.pat.grogT = 0; B.pat.stg = 100; }
          out.c = S.aw2.c; out.ok2 = G.aw2Cur() >= G.aw2Quest().n; out.claim2 = G.aw2Claim(); out.q2 = G.aw2Quest().i;
          // ③ 버팀 깨기
          for (let k = 0; k < 20; k++){ B.pat.stg = 100; B.pat.grogT = 0; G.patBreak(B); }
          out.g = S.aw2.g; out.claim3 = G.aw2Claim(); out.q3 = G.aw2Quest().i;
          G.raidEnd(false); run(2);
          // ④ 맞지 않고 이기기: 붉은 칸에 맞은 판은 안 세고, 안 맞은 판만
          const fight = hitMe => { (G.S.raid.tk = 3, G.startRaid(0)); run(1); const b = G.raid.boss; if (hitMe){ b.pat = {stg:100, cd:99, tel:null, grogT:0, n:0, wipes:[]}; const [x, y] = [G.hero.tx, G.hero.ty], set = new Set(); for (let dx = -6; dx <= 6; dx++) for (let dy = -6; dy <= 6; dy++) set.add((x + dx) + ',' + (y + dy)); G.hero.rollT = 0; b.hp = b.maxHp = 1e300; b.pat.tel = {kind:'tiles', shape:'ring', t:1.5, T:1.6, set, tiles:[...set].map(s => s.split(',').map(Number)), auto:{ok:false, at:9, done:false}}; run(0.5); }
            b.hp = 1; run(8); return G.raid ? 'still' : 'done'; };
          const p0 = G.patHurt; out.f1 = fight(true); out.hurt = G.patHurt - p0; out.n1 = S.aw2.n;
          out.f2 = [fight(false), fight(false), fight(false)]; out.n2 = S.aw2.n; out.claim4 = G.aw2Claim(); out.q4 = G.aw2Quest().i; out.btn = G.aw2Quest().btn;
          G.hand = null;
          return out; }""")
        check(a2['c'] == 30 and a2['ok2'] and a2['claim2'] and a2['q2'] == 2 and a2['g'] == 20 and a2['claim3'] and a2['q3'] == 3, f"「두 번째 깨달음」 ②③: 레이드에서 되받기 30번 · 버팀 깨기 20번을 세고 보상을 받는다 {a2['c']} {a2['g']} {a2['q3']}")
        check(a2['f1'] == 'done' and a2['hurt'] >= 1 and a2['n1'] == 0 and a2['n2'] == 3 and a2['claim4'] and a2['q4'] == 4 and a2['btn'] == '겨루러 가기',
              f"「두 번째 깨달음」 ④: 붉은 칸에 맞은 판은 안 세고, 한 번도 안 맞고 이긴 판만 3번 센다 {a2['hurt']} {a2['n1']} {a2['n2']} {a2['q4']}")
        # ⑤ 스승과 다시 겨루기 → 익힘(시험 모드에서는 연출·연습을 건너뜀) → 싸움에서 기운이 차고 터진다
        a3 = await ap.evaluate(r"""() => { const G = window.__game, S = G.S, out = {};
          const run = (sec, f) => { for (let i = 0; i < sec * 10; i++){ G.update(0.1); G.addTime(100); if (f) f(i); } };
          out.job = S.job; out.trial = G.aw2Trial(); out.info = G.raid ? [G.raid.info.aw2t, G.raid.info.bossName, !!G.raid.awk2] : null;
          G.raid.boss.hp = 1; run(6); out.got = [S.aw2.got, S.aw2.q, S.aw2.tut, G.aw2Quest()]; out.name = G.AW2_SK[S.cls].name;
          // 자동만: 초당 2 → 50초쯤에 4초 몫
          G.hand = {dodge:0, counter:0}; G.wipeOff = true; G.PAT.off = true;
          G.startDummy = G.startDummy; S.dummy.n = 0;
          const tut = () => { G.startAw2Tut(); const A = G.raid.awk2; A.tut = null; delete A.tut; A.g = 0; A.hand = 0; G.raid.time = G.raid.limit = 200; return A; };   // 연습 허수아비를 빈 기운·제한 200초로 바꿔 시험장으로 쓴다
          let A = tut(); run(1); const B = G.raid.boss; const g1 = A.g; run(10); out.rate = Math.round((A.g - g1) / 10 * 10) / 10;
          let t = 11; while (!A.used && t < 80){ run(1); t++; } out.autoT = t; out.autoSec = A.sec; out.rec = S.rec.aw2;
          run(3); out.oneShot = [A.used, G.castAwaken2(true)]; G.raidEnd(false); run(2);
          // 손컨: 직접 되받기 +30 · 손으로 싸우는 동안 버팀 깨기 +30 · 붉은 칸에서 직접 구르기 +10 → 7초 몫, 저절로 한 되받기는 기운을 안 준다
          A = tut(); run(1); const B2 = G.raid.boss; B2.pat = {stg:100, cd:99, tel:null, grogT:0, n:0, wipes:[]};
          const gA = A.g; B2.pat.tel = {kind:'counter', t:0, T:1.1, auto:{ok:false, at:9, done:false}}; G.counterOk(B2, false); out.autoCtr = Math.round(A.g - gA);
          B2.pat.grogT = 0; B2.pat.stg = 100; B2.stunT = 0;
          const gB = A.g; B2.pat.tel = {kind:'counter', t:0, T:1.1, auto:{ok:false, at:9, done:false}}; G.counterOk(B2, true); out.manCtr = Math.round(A.g - gB); out.handT = G.hero.handT > 0;
          B2.pat.grogT = 0; B2.pat.stg = 100; const gC = A.g; G.patBreak(B2); out.brk = Math.round(A.g - gC);
          B2.pat.grogT = 0; B2.pat.stg = 100; G.hero.handT = 0; const gD = A.g; G.patBreak(B2); out.brkAuto = Math.round(A.g - gD);
          B2.pat.grogT = 0; B2.pat.stg = 100; G.hero.rollCd = 0; G.hero.stunT = 0;
          { const [x, y] = [G.hero.tx, G.hero.ty], set = new Set([x + ',' + y, G.hero.fx + ',' + G.hero.fy]); B2.pat.tel = {kind:'tiles', shape:'rain', t:0, T:3, set, tiles:[[x, y]], auto:{ok:false, at:9, done:false}};
            const gE = A.g; out.roll = G.heroRoll(true); out.dodge = Math.round(A.g - gE); G.hero.rollCd = 0; const gF = A.g; G.heroRoll(true); out.dodge2 = Math.round(A.g - gF); B2.pat.tel = null; }
          out.hand = A.hand; A.g = 100; S.aw2.man = true; run(1); out.manHold = !A.used;   // 수동: 가득 차도 누를 때까지 아껴 둔다
          const dm0 = G.dmgMeterNow ? G.dmgMeterNow() : 0; out.cast = G.castAwaken2(true); out.sec = A.sec; S.aw2.man = false; out.weak = A.weakT > 0;
          G.raidEnd(false); run(2); G.PAT.off = false; G.hand = null;
          return out; }""")
        check(a3['job'] >= 5 and a3['trial'] and a3['info'] and a3['info'][0] and a3['info'][1] == '문무대왕' and not a3['info'][2] and a3['got'] == [True, 5, True, None] and a3['name'] == '대왕암 가르기',
              f"「두 번째 깨달음」 ⑤: 5차 스승과 다시 겨뤄 이기면 초각성기 2를 익힌다 {a3['info']} {a3['got']} {a3['name']}")
        check(a3['rate'] == 2 and 48 <= a3['autoT'] <= 54 and a3['autoSec'] == 4 and a3['rec'] >= 1 and a3['oneShot'] == [True, False],
              f"초각성기 2: 기운은 초당 2 — 저절로만 채우면 약 50초에 4초 몫, 한 판에 한 번 {a3['rate']} {a3['autoT']}초 {a3['autoSec']} {a3['oneShot']}")
        check(a3['autoCtr'] == 0 and a3['manCtr'] == 30 and a3['handT'] and a3['brk'] == 30 and a3['brkAuto'] == 0 and a3['roll'] and a3['dodge'] == 10 and a3['dodge2'] == 0,
              f"초각성기 2 손컨 보너스: 직접 되받기 +30 · 손으로 싸우는 동안 버팀 깨기 +30 · 붉은 칸에서 직접 구르기 +10(예고 하나에 한 번), 저절로 한 것은 0 {a3['autoCtr']} {a3['manCtr']} {a3['brk']} {a3['brkAuto']} {a3['dodge']} {a3['dodge2']}")
        check(a3['hand'] == 60 and a3['manHold'] and a3['cast'] and a3['sec'] == 7 and a3['weak'], f"초각성기 2: 손으로 60을 채우면 7초 몫, 수동이면 누를 때까지 아껴 두고, 무사는 보스가 주는 피해 -30% {a3['hand']} {a3['sec']} {a3['weak']}")
        # 직업 효과 넷 + 피해가 초 몫만큼
        a4 = await ap.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.PAT.off = true; G.wipeOff = true;
          const run = (sec) => { for (let i = 0; i < sec * 10; i++){ G.update(0.1); G.addTime(100); } };
          const c0 = S.cls;
          for (const c of ['musa', 'jagaek', 'sulsa', 'doin']){
            G.setClass(c); G.refreshStats(); (G.S.raid.tk = 3, G.startRaid(0)); run(1); const R = G.raid, B = R.boss, A = R.awk2; B.hp = B.maxHp = 1e300; if (R.awk) R.awk.used = true;
            const hit0 = G.bossHit(B, G.hero); A.g = 100; A.hand = 0; G.hero.hp = G.ST.maxHp * 0.3; for (const a of R.allies){ a.down = true; a.downT = 6; a.hp = 0; }
            const hp0 = B.hp; G.castAwaken2(true);
            out[c] = {name:G.AW2_SK[c].name, weak:Math.round(G.bossHit(B, G.hero) / hit0 * 100), crit:A.critT > 0, stun:Math.round((B.stunT || 0) * 10) / 10, hp:Math.round(G.hero.hp / G.ST.maxHp * 100), up:R.allies.filter(a => !a.down).length, n:R.allies.length};
            G.raidEnd(false); run(2);
          }
          G.setClass(c0); G.refreshStats(); G.PAT.off = false;
          return out; }""")
        check(a4['musa']['weak'] == 70 and not a4['musa']['crit'] and a4['jagaek']['crit'] and a4['jagaek']['weak'] == 100 and a4['sulsa']['stun'] >= 4 and a4['doin']['hp'] >= 78 and a4['doin']['up'] == a4['doin']['n'] and a4['doin']['n'] > 0 and a4['musa']['up'] == 0,
              f"초각성기 2 직업 효과: 무사 보스 피해 -30% · 자객 모든 공격 치명타 · 술사 보스 4초 멈춤 · 도인 체력 50% 회복과 동료 일으킴 {a4}")
        # 화면: 퀘스트 카드 · 기술 화면 카드 · 넘길 수 없는 설명 연출 · 연습 허수아비 · 단추(가로·세로)
        await ap.evaluate("() => { const G = window.__game, S = G.S; G.quiet = false; S.aw2 = {q:3, c:30, g:20, n:1, hear:true, got:false, tut:false, man:false}; G.hideModal(); }")
        await tab(ap, 'quest')
        await ap.wait_for_timeout(400)
        a5 = await ap.evaluate("() => { const c = document.querySelector('#aw2Card'); return [!c.hidden, document.querySelector('#a2Title').textContent, document.querySelector('#a2Prog').textContent, document.querySelector('#a2Claim').disabled]; }")
        check(a5[0] and '두 번째 깨달음 4/5' in a5[1] and a5[2] == '1 / 3' and a5[3], f"[퀘스트]에 「두 번째 깨달음」 카드가 단계·진행과 함께 보인다 {a5}")
        await ap.evaluate("() => document.querySelector('#aw2Card').scrollIntoView({block:'center'})")
        await ap.wait_for_timeout(200)
        await ap.screenshot(path=str(OUT / '31-aw2-quest.png'))
        await ap.evaluate("() => { window.scrollTo(0, 0); document.documentElement.scrollTop = 0; document.body.scrollTop = 0; }")
        await ap.evaluate("() => { const G = window.__game, S = G.S; G.closePage(); S.aw2.q = 4; S.aw2.n = 3; G.aw2Trial(); G.raid.boss.hp = 1; }")
        await ap.wait_for_timeout(3500)
        a6 = await ap.evaluate("() => { const G = window.__game; return [G.S.aw2.got, !!G.cut, G.cut && G.cut.opts.noSkip, getComputedStyle(document.querySelector('#cutSkip')).display, G.cut ? G.cut.shots.length : 0]; }")
        check(a6[0] and a6[1] and a6[2] and a6[3] == 'none' and a6[4] == 2, f"초각성기 2를 익히는 순간 설명 연출이 시작되고 [건너뛰기] 단추가 없다 {a6}")
        await ap.wait_for_timeout(900)
        await ap.screenshot(path=str(OUT / '31b-aw2-tutorial.png'))
        for _ in range(16):
            if not await ap.evaluate('() => !!window.__game.cut'):
                break
            try:   # 확인한 뒤 누르기 전에 연출이 저절로 끝나면 #cut이 사라져 클릭이 30초를 기다리다 죽었다 → 짧게 기다리고 넘어간다
                await ap.click('#cut', position={'x': 300, 'y': 200}, timeout=2000)
            except Exception:
                pass
            await ap.wait_for_timeout(160)
        await ap.wait_for_timeout(1500)
        a7 = await ap.evaluate("() => { const G = window.__game, b = document.querySelector('#aw2Btn'), R = G.raid; return [!G.cut, !!(R && R.info.aw2tut), R && R.awk2 ? R.awk2.g : -1, !b.hidden, b.classList.contains('full'), document.querySelector('#aw2Txt').textContent, getComputedStyle(document.querySelector('#cutSkip')).display]; }")
        check(a7[0] and a7[1] and a7[2] == 100 and a7[3] and a7[4] and a7[5] == '누르기!', f"설명 연출이 끝나면 연습 허수아비가 나오고, 기운이 가득 찬 초각성 2 단추가 「누르기!」로 반짝인다 {a7}")
        await ap.screenshot(path=str(OUT / '31c-aw2-practice.png'))
        box = await ap.evaluate("() => { const r = e => { const x = document.querySelector(e); if (!x || x.hidden) return null; const b = x.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)]; }; return {a:r('#aw2Btn'), s:r('#soulBtn'), h:r('#handBtn'), mini:r('#mapBtn'), form:r('#formBtn'), sk:r('.ctrl')}; }")
        hitn = lambda p, q: bool(p and q and p[0] < q[2] and q[0] < p[2] and p[1] < q[3] and q[1] < p[3])
        check(box['a'] and not hitn(box['a'], box['s']) and not hitn(box['a'], box['h']) and not hitn(box['a'], box['mini']) and not hitn(box['a'], box['form']), f"가로 화면: 초각성 2 단추가 넋 부름·구르기·미니맵·변신 칸과 겹치지 않는다 {box}")
        await ap.click('#aw2Btn')
        await ap.wait_for_timeout(700)
        a8 = await ap.evaluate("() => { const G = window.__game, R = G.raid; return [!!(R && R.awk2 && R.awk2.used), document.querySelector('#aw2Txt').textContent]; }")
        await ap.screenshot(path=str(OUT / '31d-aw2-cast.png'))
        await ap.wait_for_timeout(4500)
        a9 = await ap.evaluate("() => { const G = window.__game; return [!G.raid, G.S.aw2.tut, !document.querySelector('#modal').hidden, document.querySelector('#mTitle').textContent]; }")
        check(a8[0] and a8[1] == '씀' and a9[0] and a9[1] and a9[2] and '대왕암 가르기' in a9[3], f"단추를 누르면 초각성기 2가 터지고, 연습이 끝나면 간추린 설명 창이 뜬다 {a8} {a9}")
        await ap.evaluate("() => window.__game.hideModal()")
        await tab(ap, 'skill')
        await ap.wait_for_timeout(300)
        a10 = await ap.evaluate("() => { const c = document.querySelector('#aw2Info'); return [!!c, c ? c.textContent.includes('대왕암 가르기') : false, !!document.querySelector('#aw2Mode'), !!document.querySelector('#aw2Again')]; }")
        check(a10 == [True, True, True, True], f"[기술]에 초각성기 2 카드(자동/수동 바꾸기 · 설명 다시 보기)가 보인다 {a10}")
        await ap.evaluate("() => { const c = document.querySelector('#aw2Info'); if (c) c.scrollIntoView({block:'center'}); }")
        await ap.wait_for_timeout(200)
        await ap.screenshot(path=str(OUT / '31e-aw2-skill.png'))
        await ap.evaluate("() => window.__game.closePage()")

        # 환생의 기억
        m1 = await ap.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.memForce = true; G.hideModal();
          out.open = [G.memOpen(), G.memClosed(), G.notiList().some(N => N.k === 'mem'), G.titleShown().some(t => t.k === 'mem3')];
          out.reb0 = [S.reb.pts, S.reb.total, G.rebMax(G.REB_STATS[2]), G.rebMax(G.REB_STATS[4])];
          out.pay0 = G.memPay(0);                       // 아직 고르지 않았으면 못 함
          out.later = G.memPick('later'); out.ch1 = S.mem.ch; out.noti1 = G.notiList().some(N => N.k === 'mem');   // 「나중에」면 알림은 더 안 오고 [수련] → [환생]에서 다시
          out.yes = G.memPick('yes'); out.ch2 = S.mem.ch; out.again = G.memPick('no');   // 한 번 정하면 못 바꿈
          const c0 = G.memCost(0), c1 = G.memCost(1), c2 = G.memCost(2);
          out.cost = [c0.gold > 0 && c0.gems === 0, c1.gems, c2.gems, c0.mat, c1.mat, c2.mat, c2.grudge, c0.mk];
          S.gold = 0; out.poor = [G.memCostOk(0), G.memPay(0)];
          S.gold = c0.gold * 5; S.gems = 100000; S.mat.m3 = 5000; S.grudge = 200; S.inv.potion = 500; S.inv.elixir = 50;
          return out; }""")
        check(m1['open'] == [True, False, True, True] and not m1['pay0'] and m1['later'] and m1['ch1'] == 'later' and not m1['noti1'] and m1['yes'] and m1['ch2'] == 'yes' and not m1['again'],
              f"환생의 기억: 강림도령 알림 → 「나중에」는 다시 열 수 있고, 「떠올린다」를 고르면 바꿀 수 없다 {m1['open']} {m1['ch1']} {m1['ch2']}")
        check(m1['cost'][0] and m1['cost'][1:] == [3000, 6000, 150, 250, 350, 20, 'm3'] and m1['poor'] == [False, False], f"환생의 기억 값: 이승 = 엽전·저승/천계 = 보석 + 지금 땅 재료(+천계는 원한 조각), 모자라면 못 치른다 {m1['cost']} {m1['poor']}")
        m2 = await ap.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.wipeOff = true; G.hand = {dodge:1, counter:1};
          const run = (sec) => { for (let i = 0; i < sec * 10; i++){ G.update(0.1); G.addTime(100); } };
          const g0 = S.gold, e0 = S.gems, m0 = S.mat.m3, r0 = S.reb.pts, t0 = S.reb.total, c0 = G.memCost(0);
          out.start0 = G.startMem(0);                    // 값을 안 치르면 못 싸움
          out.pay = G.memPay(0); out.paid = [Math.round(g0 - S.gold) === c0.gold, m0 - S.mat.m3]; out.pay2 = G.memPay(0);   // 두 번 내지 않음
          out.start = G.startMem(0); const I = G.raid.info; out.info = [I.mem.join(','), I.bossName, I.mw, I.region, !!I.fit, G.raid.allies.length, G.raid.limit];
          // 지면 값을 다시 내지 않고 다시 싸운다
          G.raidEnd(false); run(2); out.lose = [S.mem.p[0], S.mem.paid[0], S.reb.pts - r0];
          const jin0 = S.jin.n;
          const win = b => { if (!S.mem.paid[b] && !G.memPay(b)) return 'nopay'; if (!G.startMem(b)) return 'nostart'; if (G.raid.info.fit) G.raid.info.fit.tgt = 1; run(1.5); if (G.raid) G.raid.boss.hp = 1; run(6); return G.raid ? 'still' : 'ok'; };   // 내 세기에 맞춘 싸움(FIT)은 시간표보다 앞서 못 깎으니 시험에서는 시간표를 1초로 줄인다
          out.w0 = [win(0), win(0), win(0)]; out.p0 = [S.mem.p[0], S.reb.pts - r0, S.mem.orbs];
          out.w0d = win(0); out.p0d = [S.mem.p[0], S.reb.pts - r0]; out.over = G.memPay(0);   // 다 한 갈래는 더 못 함
          const names = [];
          for (let k = 0; k < 4; k++){ G.memPay(1); G.startMem(1); names.push(G.raid.info.bossName + '/' + (G.raid.info.jin ? 'jin' : 'x') + '/' + G.raid.allies.length); run(0.8); G.raid.boss.hp = 1; run(6); }
          out.hell = names; out.p1 = [S.mem.p[1], S.reb.pts - r0, S.jin.n - jin0];
          const n2 = [];
          for (let k = 0; k < 4; k++){ G.memPay(2); G.startMem(2); n2.push(G.raid.info.bossName); G.raid.info.fit.tgt = 1; run(1.5); if (G.raid) G.raid.boss.hp = 1; run(6); }
          out.sky = n2; out.p2 = [S.mem.p[2], S.reb.pts - r0, S.reb.total - t0, S.mem.orbs, S.mem.fin];
          out.title = [!!S.title.own.mem3, !!S.title.own.memNo]; out.cap = [G.rebMax(G.REB_STATS[2]), G.rebMax(G.REB_STATS[4]), G.rebMax(G.REB_STATS[0])];
          out.spent = [e0 - S.gems, m0 - S.mat.m3, 200 - S.grudge];
          // 구슬을 쓰고 상한 너머까지: 신속 10 → 15
          S.reb.pts = 500; let n = 0; while (G.rebUp('spd') && n < 99) n++; out.spd = S.reb.up.spd; const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.reb.up.spd, re.mem.ch, re.mem.p.join(''), re.mem.fin, re.mem.orbs];
          G.hand = null; G.quiet = false;
          return out; }""")
        check(not m2['start0'] and m2['pay'] and m2['paid'] == [True, 150] and not m2['pay2'] and m2['start'] and m2['info'] == ['0,0', '멧돼지 대왕', 0, 0, True, 0, 60],
              f"환생의 기억 · 이승: 값을 치르면 내 세기에 맞춘 옛 보스(혼자·옛 땅)와 싸운다 {m2['paid']} {m2['info']}")
        check(m2['lose'] == [0, True, 0] and m2['w0'] == ['ok', 'ok', 'ok'] and m2['p0'] == [3, 6, 6] and m2['w0d'] == 'ok' and m2['p0d'] == [4, 8] and not m2['over'],
              f"환생의 기억: 지면 값을 다시 내지 않고, 이기면 윤회 구슬(이승 2개씩) — 다 한 갈래는 닫힌다 {m2['lose']} {m2['p0']} {m2['p0d']}")
        check(m2['hell'][0].startswith('진 진광대왕/jin/') and m2['hell'][3].startswith('진 오도전륜대왕/jin/') and m2['p1'] == [4, 20, 0] and m2['sky'] == ['전우치', '홍길동', '을지문덕', '이순신 장군의 넋'],
              f"환생의 기억 · 저승은 시왕 진 넷(오늘의 진 횟수는 그대로), 천계는 네 스승의 넋 {m2['hell']} {m2['p1']} {m2['sky']}")
        check(m2['p2'] == [4, 40, 40, 40, True] and m2['title'] == [True, False] and m2['cap'] == [15, 25, 0] and 35800 <= m2['spent'][0] <= 36000 and 2950 <= m2['spent'][1] <= 3000 and 70 <= m2['spent'][2] <= 80 and m2['spd'] == 15 and m2['re'] == [15, 'yes', '444', True, 40],
              f"환생의 기억을 모두 마치면 윤회 구슬 40개(마무리 8 포함) · 별호 「세 번 산 자」 · 신속 15·영안 25까지, 다시 불러와도 그대로 {m2['p2']} {m2['cap']} {m2['spent']} {m2['re']}")
        # 화면: [수련] → [환생]의 카드(고르기 전 · 길을 걷는 중) · 고르기 창 · 세 번째 오라
        await ap.evaluate("() => { const G = window.__game, S = G.S; S.mem = {ch:'', p:[0, 0, 0], paid:[false, false, false], fin:false, orbs:0}; G.growViewSet && G.growViewSet('reb'); G.hideModal(); G.memAsk(); }")
        await ap.wait_for_timeout(400)
        m3 = await ap.evaluate("() => [!document.querySelector('#modal').hidden, document.querySelector('#mTitle').textContent, [...document.querySelectorAll('#mBtns button')].map(b => b.textContent)]")
        check(m3[0] and m3[1] == '환생의 기억' and m3[2] == ['떠올린다', '나중에', '떠올리지 않는다'], f"강림도령의 물음: 떠올린다 · 나중에 · 떠올리지 않는다 {m3}")
        await ap.screenshot(path=str(OUT / '32-mem-ask.png'))
        await ap.click('#mBtns button:nth-child(3)')
        await ap.wait_for_timeout(400)
        m4 = await ap.evaluate("() => [document.querySelector('#mTitle').textContent, [...document.querySelectorAll('#mBtns button')].map(b => b.textContent), window.__game.S.mem.ch]")
        check(m4[0] == '정말 떠올리지 않을 건가요?' and m4[1] == ['돌아가기', '떠올리지 않는다'] and m4[2] == '', f"「떠올리지 않는다」는 한 번 더 확인한다 {m4}")
        await ap.click('#mBtns button:nth-child(2)')
        await ap.wait_for_timeout(300)
        m5 = await ap.evaluate("() => { const G = window.__game, S = G.S; const r = [S.mem.ch, !!S.title.own.memNo, G.memStart(), G.memPick('yes')]; return r; }")
        check(m5 == ['no', True, False, False], f"떠올리지 않기로 하면 닫히고 별호 「뒤돌아보지 않는 자」를 얻는다 {m5}")
        await ap.evaluate("() => { const G = window.__game, S = G.S; G.hideModal(); S.mem = {ch:'yes', p:[4, 1, 0], paid:[false, true, false], fin:false, orbs:11}; S.gems = 100000; S.mat.m3 = 5000; S.grudge = 200; }")
        await tab(ap, 'grow')
        await ap.evaluate("() => { const b = document.querySelector('#gv-reb'); if (b) b.click(); }")
        await ap.wait_for_timeout(500)
        m6 = await ap.evaluate("() => { const c = document.querySelector('#memCard'); if (!c) return null; c.scrollIntoView({block:'center'}); return [...document.querySelectorAll('#memList .btn')].map(b => b.textContent + (b.disabled ? '(x)' : '')).concat([document.querySelector('#memCard .tag').textContent]); }")
        check(m6 == ['완료(x)', '싸우러 가기', '떠올리기', '윤회 구슬 11/40'], f"[수련] → [환생]의 「환생의 기억」 카드에 세 갈래의 진행·값·단추가 보인다 {m6}")
        await ap.wait_for_timeout(300)
        await ap.screenshot(path=str(OUT / '32b-mem-card.png'))
        await ap.click('#memList [data-mb="2"]')
        await ap.wait_for_timeout(300)
        m7 = await ap.evaluate("() => [document.querySelector('#mTitle').textContent, /보석 .+ · .+ 350 · 원한 조각 20/.test(document.querySelector('#mBody').textContent), [...document.querySelectorAll('#mBtns button')].map(b => b.textContent)]")
        check(m7[0] == '천계의 기억 1/4' and m7[1] and m7[2] == ['아직', '값을 치르고 떠올리기'], f"갈래의 [떠올리기]는 값을 보여 주고 한 번 더 묻는다 {m7}")
        await ap.click('#mBtns button:nth-child(2)')
        await ap.wait_for_timeout(1800)
        m8 = await ap.evaluate("() => { const G = window.__game, R = G.raid; return [!!R, R && R.info.bossName, R && R.info.mem.join(','), G.S.mem.paid[2], 100000 - G.S.gems]; }")
        check(m8[:4] == [True, '전우치', '2,0', True] and 5980 <= m8[4] <= 6000, f"값을 치르면 바로 기억 속 싸움이 시작된다 {m8}")
        await ap.screenshot(path=str(OUT / '32c-mem-fight.png'))
        await ap.evaluate("() => { const G = window.__game, S = G.S; G.raidEnd(false); window.scrollTo(0, 0); document.documentElement.scrollTop = 0; document.body.scrollTop = 0; }")
        await ap.wait_for_timeout(1500)
        await ap.evaluate("() => { const G = window.__game, S = G.S; G.hideModal(); S.mem.fin = true; }")
        await ap.wait_for_timeout(600)
        await ap.screenshot(path=str(OUT / '32d-mem-aura.png'))
        # 세로 화면: 싸움 단추 셋이 한 줄에 나란히 — 서로·위쪽 재화 줄·알림 줄과 겹치지 않는다
        await ap.set_viewport_size({'width': 396, 'height': 800})
        await ap.wait_for_timeout(500)
        await ap.evaluate("() => { const G = window.__game; G.hideModal(); G.closePage(); G.quiet = true; G.PAT.off = false; (G.S.raid.tk = 3, G.startRaid(0)); for (let i = 0; i < 12; i++){ G.update(0.1); G.addTime(100); } G.raid.boss.hp = G.raid.boss.maxHp = 1e300; G.quiet = false; }")
        await ap.wait_for_timeout(900)
        pb = await ap.evaluate("() => { const r = e => { const x = document.querySelector(e); if (!x || x.hidden || getComputedStyle(x).display === 'none') return null; const b = x.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)]; }; return {a:r('#aw2Btn'), s:r('#soulBtn'), h:r('#handBtn'), top:r('.topr'), log:r('.log'), form:r('#formBtn'), ch:r('#charBtn'), port:document.body.classList.contains('portrait')}; }")
        check(pb['port'] and pb['a'] and pb['s'] and pb['h'] and not hitn(pb['a'], pb['s']) and not hitn(pb['a'], pb['h']) and not hitn(pb['s'], pb['h']) and not hitn(pb['a'], pb['top']) and not hitn(pb['a'], pb['log']) and not hitn(pb['s'], pb['log']) and not hitn(pb['a'], pb['form']) and not hitn(pb['a'], pb['ch']) and pb['a'][0] >= 0,
              f"세로 화면: 초각성 2·넋 부름·구르기 단추가 한 줄에 나란히, 재화 줄·알림 줄·변신 칸·[캐릭터 바꾸기]와 겹치지 않는다 {pb}")
        await ap.screenshot(path=str(OUT / '31f-aw2-portrait.png'))
        await ap.evaluate("() => { const G = window.__game; G.raidEnd(false); }")
        await ctxA.close()

        # 9-15) 물의 신화 7단계: 4부 둘째 바다 「남쪽 바다」(53~59장) · 셋째 바다 「깊은 바다」(60~67장) — 건너기·세계 6·7·지역 여섯·레이드 여섯·53~67장 자동 진행·인당수 연꽃·이야기 판 옮기기
        sea7 = json.loads((ROOT / 'tools' / 'beta_saves' / '50_musa_sea1_end.json').read_text(encoding='utf-8'))['save']
        ctxT = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        tp = await ctxT.new_page()
        watch(tp, errors, '7단계 ')
        await fresh(tp)
        await signup(tp, 'sea7test', 'abcd', '깊은물용사')
        t1 = await tp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          // 이야기 판 옮기기: 첫째 바다까지의 판(6)에서 '끝없는 신화'를 하던 저장 → 53장 첫 퀘스트, 둘째 바다까지의 판(7) → 60장 첫 퀘스트
          const o6 = JSON.parse(JSON.stringify(save)); o6.quest.sv = 6; o6.quest.main = G.PART4A_END + 5; const m6 = G.mergeState(o6);
          const o7 = JSON.parse(JSON.stringify(save)); o7.quest.sv = 7; o7.quest.main = G.PART4B_END + 3; o7.world = 6; o7.best.s6 = 45; o7.best.l6 = 533; o7.level = 533; const m7 = G.mergeState(o7);
          out.mig = [m6.quest.main === G.PART4A_END, m6.quest.sv, G.MAIN_Q[m6.quest.main].t, m7.quest.main === G.PART4B_END, m7.quest.sv, G.MAIN_Q[m7.quest.main].t, m7.world, m7.best.s6, m7.best.l6];
          Object.assign(S, m6); S.name = '깊은물용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage);
          out.w0 = S.world; out.ready = G.crossReady(); out.cross = G.doCross(); if (G.inhPending()) G.inhDo(); out.w = S.world; out.cap = G.levelCap(); out.stage = S.stage; out.lv = S.level; out.name = G.WORLD_NAME[S.world];
          G.refreshStats(); out.cum = G.cumLv(); out.atk = isFinite(G.ST.atk) && G.ST.atk > 0 && isFinite(G.power(G.ST));
          out.regs = [1, 11, 21, 40].map(s => G.curRegion(s).name); out.raids = [0, 1, 2].map(i => G.seaRaidInfo(6, i).label); out.keys = [0, 1, 2].map(i => G.seaRaidInfo(S.world, i).key);
          out.caps = G.LV_CAP.slice(5); out.wmax = G.WORLD_MAX; out.ready2 = G.crossReady();
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.world, re.best.s6, re.best.l6, re.quest.sv, re.quest.main === S.quest.main];
          return out; }""", sea7)
        check(t1['mig'][:7] == [True, 10, '남쪽 바다로', True, 10, '깊은 바다로', 6] and t1['mig'][7] >= 45 and t1['mig'][8] == 533,
              f"이야기 판 옮기기: 첫째·둘째 바다 뒤 '끝없는 신화'를 하던 저장은 새로 이어진 53장·60장 첫 퀘스트로 {t1['mig']}")
        check(t1['w0'] == 5 and t1['ready'] and t1['cross'] and t1['w'] == 6 and t1['cap'] == 533 and t1['stage'] == 1 and t1['lv'] == 516 and t1['name'] == '남쪽 바다' and not t1['ready2'] and t1['re'] == [6, 1, 516, 10, True],
              f"둘째 바다: 동해 이야기를 마치면 남쪽 바다로 건너가고, 레벨은 그대로 단계만 1부터(상한 533), 다시 불러와도 그대로 {t1['w']} {t1['cap']} {t1['re']}")
        # 2026-11-29 6부: 세계 최대값(WORLD_MAX)이 10 → 11(버들골)
        # 2026-11-30 6부: 독뫼산성이 들어와 11 → 12, 눈벌이 들어와 12 → 13
        check(t1['cum'] == 816 and t1['atk'] and t1['regs'] == ['바람 섬', '인당수', '칠산 바다', '칠산 바다'] and t1['raids'] == ['외눈박이 거인', '칠산의 풍랑', '강철이'] and t1['keys'] == ['n0', 'n1', 'n2'] and t1['caps'][:3] == [516, 533, 550] and t1['wmax'] == 13,
              f"남쪽 바다 지역 셋·레이드 셋, 새 세계에서도 능력치가 멀쩡하다(누적 레벨 표) {t1['regs']} {t1['raids']} {t1['cum']}")
        RUN_SEA = r"""(w) => { const G = window.__game, S = G.S, out = {done:[], bosses:{}, raid:{}, got:{}}; G.quiet = true; G.powK = 60; G.wipeOff = true; G.refreshStats();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          const cap = G.LV_CAP[w], sk = 's' + w, lk = 'l' + w, end = w === 6 ? G.PART4B_END : G.PART4_END;   // 4부 끝(그 뒤는 5부 천축 — 9-21)
          for (let guard = 0; guard < 90 && S.quest.main < end; guard++){
            const q = G.MAIN_Q[S.quest.main];
            if (q.k === 'world'){ out.ready = G.crossReady(); out.crossed = G.doCross(); if (G.inhPending()) G.inhDo(); G.refreshStats(); }
            else if (q.k === sk){
              for (let s = Math.max(S.maxStage, q.n - 2); s < q.n; s++){   // 마지막 한두 단계는 진짜 보스
                S.level = Math.max(S.level, Math.min(cap, G.stageLvNeed(s + 1))); S.maxStage = Math.max(S.maxStage, s); S.best[sk] = Math.max(S.best[sk] || 0, s); G.setStage(s); G.refreshStats();
                G.startBoss(); run(3, () => G.bossRef); if (G.bossRef) out.bosses[s] = G.bossRef.name;
                run(40, () => S.maxStage > s); if (S.maxStage <= s){ out.stuck = `${q.t} · ${s}단계 보스`; break; }
              }
            } else if (q.k === lk){ S.level = Math.max(S.level, q.n); S.best[lk] = S.level; G.refreshStats(); }
            else if (q.k === 'raidK'){ const i = +q.key.slice(1), at = G.SEAS[w].at[i];
              out.raid[q.key] = {early:G.raidUnlocked() > i && (S.best[sk] || 0) < at};   // 그 단계에 닿기 전에는 잠겨 있어야 한다
              if ((S.best[sk] || 0) < at){ S.level = Math.max(S.level, Math.min(cap, G.stageLvNeed(at))); S.maxStage = Math.max(S.maxStage, at); S.best[sk] = at; G.setStage(S.maxStage); G.refreshStats(); }
              S.raid.tk = 3; out.raid[q.key].open = G.raidUnlocked() > i; out.raid[q.key].start = G.startRaid(i); run(3, () => false); out.raid[q.key].said = G.raid ? G.raid.said : -1; run(120, () => !G.raid); out.raid[q.key].first = !!S.raid.first[q.key]; }
            if (out.stuck) break;
            const b = S.quest.main; if (q.myth) out.got[q.myth] = [q.t]; G.claimMain(); if (S.quest.main === b){ out.stuck = q.t + ' (조건 안 됨 ' + G.questCur(q) + '/' + q.n + ')'; break; }
            if (q.myth) out.got[q.myth].push(S.myth[q.myth]); out.done.push(q.ch);
          }
          G.powK = 1; G.refreshStats(); if (G.autoClear) G.autoClear();
          out.q = S.quest.main; out.end = end; out.next = G.mainQuest().t; out.nextK = G.mainQuest().k; out.lv = S.level; out.st = S.maxStage; out.w = S.world; out.cap = G.levelCap();
          out.chs = [...new Set(out.done)]; out.title = [!!S.title.own.sea2, !!S.title.own.sea3]; out.mem = G.memOpen(); out.aw2 = G.aw2Open(); out.regs = [1, 11, 21].map(s => G.curRegion(s).name);
          return out; }"""
        TITLES7 = "() => { const S = window.__game.S; return [!!S.title.own.sea2, !!S.title.own.sea3]; }"
        t2 = await tp.evaluate(RUN_SEA, 6)
        await tp.wait_for_timeout(700)
        t2['title'] = await tp.evaluate(TITLES7)
        check(not t2.get('stuck') and t2['q'] == t2['end'] and t2['chs'] == [53, 54, 55, 56, 57, 58, 59] and t2['nextK'] == 'world' and t2['next'] == '깊은 바다로' and t2['lv'] == 533,
              f"53장부터 59장까지 이야기가 이어지고 다음은 60장 「깊은 바다로」(단계 보스·레이드를 실제로 싸움) {t2.get('stuck')} {t2['q']}/{t2['end']} {t2['chs']}")
        check(t2['bosses'].get('10') == '검은 물에 물든 바위 장군' and t2['bosses'].get('20') == '인당수 소용돌이' and t2['bosses'].get('30') == '이어도의 헛그림자' and t2['bosses'].get('35') == '떨어진 해의 불씨' and '수문장' in t2['bosses'].get('39', ''),
              f"남쪽 바다 지역 보스와 이야기 속 보스(30단계 헛그림자·35단계 불씨), 9번째 단계는 수문장 {t2['bosses']}")
        check(all(t2['raid'].get(k, {}).get('start') and t2['raid'][k]['open'] and not t2['raid'][k]['early'] and t2['raid'][k]['first'] and t2['raid'][k]['said'] >= 1 for k in ('n0', 'n1', 'n2')),
              f"남쪽 바다 레이드 셋(외눈박이 거인·칠산의 풍랑·강철이)이 그 단계(1-6·3-4·4-8)에 닿으면 열리고, 보스가 한마디 한다 {t2['raid']}")
        check(t2['got'].get('lotus', [0, 0])[1] == 50 and t2['title'][0] and t2['mem'] and t2['aw2'],
              f"신화 보물 「인당수 연꽃」은 55장 보상으로, 별호 「할머니들의 손주」, 환생의 기억(53장)·초각성기 2(56장)가 열려 있다 {t2['got']} {t2['title']} {t2['mem']} {t2['aw2']}")
        # 인당수 연꽃: 불사약을 쓴 뒤에도 싸움마다 한 번 더 일어난다(세 번째는 쓰러짐)
        t3 = await tp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; S.bossAuto = false; S.autoBoss = false; G.setStage(S.maxStage); G.startBoss(); for (let i = 0; i < 20; i++) G.update(0.05);
          out.el = S.myth.elixir > 0; out.boss = !!G.bossRef; G.heroDie(); out.a = [G.hero.dead, !!G.hero.elixirUsed, !!G.hero.lotusUsed]; G.heroDie(); out.b = [G.hero.dead, !!G.hero.lotusUsed, Math.round(G.hero.hp / G.ST.maxHp * 100)]; G.heroDie(); out.c = G.hero.dead;
          for (let i = 0; i < 80; i++){ G.update(0.05); G.addTime(50); } S.bossAuto = true; return out; }""")
        check(t3['boss'] and t3['a'] == [False, t3['el'], not t3['el']] and t3['b'][0] is False and t3['b'][1] is True and t3['c'] is True,
              f"인당수 연꽃: 싸움마다 불사약과 따로 한 번 더 되살아나고, 그다음에는 쓰러진다 {t3}")
        for nm, stg in (('40_남쪽바다_바람섬.png', 5), ('40b_남쪽바다_인당수.png', 15), ('40c_남쪽바다_칠산.png', 25)):
            await tp.evaluate("(s) => { const G = window.__game; G.closePage(); G.hideModal && G.hideModal(); G.setStage(s); for (let i = 0; i < 160; i++) G.update(0.05); }", stg)
            await tp.wait_for_timeout(500)
            await tp.screenshot(path=str(OUT / nm))
        await tp.evaluate("() => { const G = window.__game; G.powK = 1e-4; G.refreshStats(); G.setStage(10); G.startBoss(); for (let i = 0; i < 40; i++) G.update(0.05); }")
        await tp.wait_for_timeout(400)
        await tp.screenshot(path=str(OUT / '40d_남쪽바다_바위장군.png'))
        await tp.evaluate("() => { const G = window.__game; G.powK = 1; G.refreshStats(); G.setStage(30); }")
        # 셋째 바다
        t4 = await tp.evaluate(RUN_SEA, 7)
        await tp.wait_for_timeout(700)
        t4['title'] = await tp.evaluate(TITLES7)
        check(not t4.get('stuck') and t4['crossed'] and t4['w'] == 7 and t4['cap'] == 550 and t4['regs'] == ['해녀의 물길', '고래 뱃속', '물 밑 꽃밭'],
              f"셋째 바다: 남쪽 바다 이야기를 마치면 깊은 바다로 건너간다(상한 550, 지역 셋) {t4.get('stuck')} {t4['w']} {t4['cap']} {t4['regs']}")
        check(t4['q'] == t4['end'] and t4['chs'] == [60, 61, 62, 63, 64, 65, 66, 67] and t4['nextK'] == 'world' and t4['next'] == '천축으로' and t4['lv'] == 550 and t4['title'] == [True, True],
              f"60장부터 67장까지 이야기가 끝까지 이어지고(4부 끝, 다음은 68장 「천축으로」) 별호 「물의 신화」를 얻는다 {t4['q']}/{t4['end']} {t4['chs']} {t4['next']} {t4['title']}")
        check(t4['bosses'].get('10') == '깊은 물 아귀' and t4['bosses'].get('20') == '뱃속의 물귀신' and t4['bosses'].get('26') == '식지 않는 불샘' and t4['bosses'].get('30') == '바꿔치기한 꽃' and '수문장' in t4['bosses'].get('39', ''),
              f"깊은 바다 지역 보스와 이야기 속 보스(26단계 불샘·30단계 꽃) {t4['bosses']}")
        check(all(t4['raid'].get(k, {}).get('start') and t4['raid'][k]['open'] and not t4['raid'][k]['early'] and t4['raid'][k]['first'] and t4['raid'][k]['said'] >= 1 for k in ('x0', 'x1', 'x2')),
              f"깊은 바다 레이드 셋(용들의 무덤·첫 거짓·검은 물의 바다)이 그 단계에 닿으면 열린다 {t4['raid']}")
        for nm, stg in (('41_깊은바다_물길.png', 5), ('41b_깊은바다_고래뱃속.png', 15), ('41c_깊은바다_꽃밭.png', 25)):
            await tp.evaluate("(s) => { const G = window.__game; G.closePage(); G.hideModal && G.hideModal(); G.setStage(s); for (let i = 0; i < 160; i++) G.update(0.05); }", stg)
            await tp.wait_for_timeout(500)
            await tp.screenshot(path=str(OUT / nm))
        await tp.evaluate("() => { const G = window.__game; G.powK = 1e-4; G.refreshStats(); G.setStage(30); G.startBoss(); for (let i = 0; i < 40; i++) G.update(0.05); }")
        await tp.wait_for_timeout(400)
        await tp.screenshot(path=str(OUT / '41d_깊은바다_바꿔치기한꽃.png'))
        await tp.evaluate("() => { const G = window.__game; G.powK = 1; G.refreshStats(); G.setStage(30); G.quiet = false; }")
        # 연출: 새 배경(바람 섬·두 개의 해·고래 뱃속·꽃밭)·노래 장면·4부 맺음
        cuts = []
        for nm, ch, a, b2 in (('42_53장_여는연출.png', 53, 3, 5), ('42b_58장_두개의해.png', 58, 2, 3), ('42c_61장_고래뱃속.png', 61, 2, 3), ('42d_64장_꽃피우기내기.png', 64, 2, 4)):
            await tp.evaluate("([ch, a, b]) => { const G = window.__game; G.playCut(G.CH_OPEN[ch].slice(a, b), {title:G.CHAPTERS[ch]}); }", [ch, a, b2])
            await tp.wait_for_timeout(1500)
            cuts.append(await tp.is_visible('#cut'))
            await tp.screenshot(path=str(OUT / nm))
            await tp.click('#cutSkip')
        await tp.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '해녀의 노래'); G.playCut(G.qShots(q).slice(0, 1), {title:'57장 · 해녀의 노래'}); }")
        await tp.wait_for_timeout(1500)
        song7 = await tp.evaluate("() => ({song: document.querySelector('#cutBox').classList.contains('song'), txt: document.querySelector('#cutText').textContent})")
        await tp.click('#cutSkip')
        await tp.evaluate("() => { const G = window.__game, q = G.MAIN_Q[G.PART4_END - 1]; G.playCut(G.qShots(q).slice(8, 10), {title:'67장 · 물의 신화'}); }")
        await tp.wait_for_timeout(1500)
        await tp.screenshot(path=str(OUT / '42e_67장_맺음.png'))
        last = await tp.evaluate("() => ({n: window.__game.qShots(window.__game.MAIN_Q[window.__game.PART4_END - 1]).length, opens: [53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67].every(c => (window.__game.CH_OPEN[c] || []).length >= 5 && !!window.__game.CHAPTERS[c])})")
        await tp.click('#cutSkip')
        check(all(cuts) and song7['song'] and len(song7['txt']) > 3 and last['n'] >= 10 and last['opens'],
              f"둘째·셋째 바다 연출: 장마다 여는 연출(5컷 이상), 57장 노래 장면, 67장 맺음은 10컷 {cuts} {song7} {last}")
        await tp.evaluate("() => { const G = window.__game; G.quiet = true; G.closePage(); }")
        await tab(tp, 'grow')
        await tp.wait_for_timeout(250)
        await tp.click('#gv-reb')
        await tp.wait_for_timeout(300)
        rc7 = await tp.evaluate("() => [6, 7].map(w => { const c = document.querySelector('#crossCard' + w); return c ? c.textContent : ''; })")
        await tp.screenshot(path=str(OUT / '42f_건너기_카드.png'))
        check(all('건넜어요' in x for x in rc7) and '남쪽 바다' in rc7[0] and '깊은 바다' in rc7[1], f"[수련] → [환생]에 「남쪽 바다로」·「깊은 바다로」 건너기 카드가 보인다 {[x[:24] for x in rc7]}")
        await tab(tp, 'raid')
        await tp.wait_for_timeout(500)
        rl7 = await tp.evaluate("() => ({txt: document.querySelector('#panel').textContent, cards: document.querySelectorAll('#panel .rcard').length})")
        await tp.screenshot(path=str(OUT / '42g_깊은바다_레이드.png'))
        check('용들의 무덤' in rl7['txt'] and '첫 거짓' in rl7['txt'] and '검은 물의 바다' in rl7['txt'], f"[레이드]에 깊은 바다 레이드 셋이 보인다 (카드 {rl7['cards']}개)")
        await tp.evaluate("() => { const G = window.__game; G.closePage(); G.openMap(); }")
        await tp.wait_for_timeout(900)
        jm7 = await tp.evaluate("() => ({bands: document.querySelectorAll('.jm-band').length, w6: !!document.querySelector('.jm-band.w6'), w7: !!document.querySelector('.jm-band.w7'), chips: [...document.querySelectorAll('.jm-wchip')].map(e => e.textContent)})")
        await tp.evaluate("() => { const sc = document.querySelector('#jmScroll'); if (sc) sc.scrollLeft = sc.scrollWidth; }")
        await tp.wait_for_timeout(600)
        await tp.screenshot(path=str(OUT / '42h_여정지도_깊은바다.png'))
        # 2026-11-29 6부: 땅이 12개(0~11)가 되어 여정 지도 띠 11 → 12(버들골 띠), 땅 칸 52 → 55(버들골 지역 셋). 지도 코드는 그대로 맞다
        # 2026-11-30 6부: 독뫼산성이 들어와 땅이 13개(0~12) — 띠 12 → 13(독뫼산성 띠), 땅 칸 55 → 58(독뫼산성 지역 셋). 지도 코드는 그대로 맞다
        # 2026-11-30 6부: 눈벌이 들어와 땅이 14개(0~13) — 띠 13 → 14(눈벌 띠). 지도 코드는 그대로 맞다
        check(jm7['bands'] == 14 and jm7['w6'] and jm7['w7'] and any('남쪽 바다' in c for c in jm7['chips']) and any('깊은 바다' in c for c in jm7['chips']), f"여정 지도에 남쪽 바다·깊은 바다 띠가 있다 {jm7}")
        await ctxT.close()

        # 9-16) 물의 신화 7-2단계: 4부 딸린 콘텐츠 — 천공의 탑 301~400층(4부부터)·4부 펫 다섯·탈것 셋·넋 구슬 여섯·지느러미 날개
        sea3 = json.loads((ROOT / 'tools' / 'beta_saves' / '70_musa_sea3_end.json').read_text(encoding='utf-8'))['save']
        ctxU = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        up = await ctxU.new_page()
        watch(up, errors, '7-2단계 ')
        await fresh(up)
        await signup(up, 'sea72test', 'abcd', '물밑용사')
        u1 = await up.evaluate(r"""(arg) => { const [save, lateS] = arg; const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          // 3부 끝 용사: 탑은 300층까지 · 4부 넋은 구슬에 안 나옴 · 큰 거북은 못 삼 · 4부 펫은 소환에 안 나옴
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(lateS)))); S.name = '물밑용사'; G.refreshStats();
          S.tower.best = 300; S.tower.n = 0; out.cap3 = G.towerCap(); out.start3 = G.startTower();
          S.mount.piece = 999; out.buy3 = G.buyMount('seaturtle');
          let sea = 0; for (let i = 0; i < 300; i++){ G.soulLuck = (i % 100) / 100 + 0.001; if (G.SL[G.soulRoll()].pt === 4) sea++; } out.soul3 = sea;
          let pp = 0; for (let i = 0; i < 400; i++){ const p = G.PETS[G.rollPet()]; if (p.part >= 5) pp++; } out.pet3 = pp;
          out.how3 = [G.petHowText(G.PETS.find(p => p.draw === 'bulgae')), G.petHowText(G.PETS.find(p => p.draw === 'jara'))];
          // 4부 끝 용사: 지난 이야기의 넋 셋·곰새기·불개를 챙겨 받고, 탑은 400층까지
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '물밑용사'; G.refreshStats(); G.mountCatchUp();
          out.w = S.world; out.cap = G.towerCap(); out.max = G.TOWER.max;
          out.catch = [!!S.soul.own.munmu, !!S.soul.own.yeongdeung, !!S.soul.own.simcheong, !!S.mount.own.dolphin, S.pets.lv[G.PETS.findIndex(p => p.draw === 'bulgae')] > 0];
          sea = 0; const seen = {}; for (let i = 0; i < 600; i++){ G.soulLuck = (i % 100) / 100 + 0.001; const k = G.soulRoll(); if (G.SL[k].pt === 4){ sea++; seen[k] = 1; } } G.soulLuck = null; out.soul4 = [sea > 0, Object.keys(seen).sort()];
          pp = {}; for (let i = 0; i < 3000; i++){ const p = G.PETS[G.rollPet()]; if (p.part >= 5 && !p.story) pp[p.draw] = 1; } out.pet4 = Object.keys(pp).sort();
          out.parts = [G.PETS.filter(p => G.petPart(p) === 4).length, G.MOUNTS.filter(m => G.mountPart(m) === 4).length, G.SOULS.filter(x => G.soulPart(x) === 4).length];
          S.mount.piece = 999; out.buy = G.buyMount('seaturtle'); out.col = isFinite(G.mountCol()) && G.mountCol() > 0;
          // 그림: 새 펫 다섯·탈것 셋이 오류 없이 그려진다(두 프레임)
          out.art = G.PETS.map((p, i) => [p, i]).filter(([p]) => p.part >= 5 && p.part <= 7).map(([p, i]) => G.petSprite(i, 0).width > 0 && G.petSprite(i, 1).width > 0).concat(['dolphin', 'seaturtle', 'yongma'].map(k => G.mountSprite(k, 0, false).width > 0 && G.mountSprite(k, 1, true).width > 0));
          // 탑: 층 → 세계·단계, 보상 글, 301층 도전
          out.ws = [300, 301, 330, 331, 365, 366, 400].map(f => G.towerWS(f)); out.boss = [301, 340, 380, 400].map(f => !!G.towerBoss(f).name && !!G.towerBoss(f).type);
          out.rw = [G.towerRewardText(305).join('|'), G.towerRewardText(310).join('|'), G.towerRewardText(350).join('|'), G.towerRewardText(400).join('|')];
          S.tower.best = 300; S.tower.n = 0; out.start = G.startTower(); out.info = G.raid ? [G.raid.info.f, G.raid.info.label, isFinite(G.raid.boss.maxHp) && G.raid.boss.maxHp > 0] : null;
          return out; }""", [sea3, late])
        check(u1['cap3'] == 300 and u1['start3'] is False and u1['buy3'] is False and u1['soul3'] == 0 and u1['pet3'] == 0 and '58장' in u1['how3'][0] and '동해' in u1['how3'][1],
              f"4부 전: 탑은 300층까지·4부 넋/펫은 안 나오고 큰 거북도 못 산다 {u1['cap3']} {u1['soul3']} {u1['pet3']} {u1['how3']}")
        check(u1['w'] == 7 and u1['cap'] == 400 and u1['max'] == 500 and all(u1['catch']) and u1['soul4'][0] and len(u1['soul4'][1]) == 6 and len(u1['pet4']) >= 2 and set(u1['pet4']) <= {'gomsaegi', 'jara', 'kkoetoki', 'mulbeom'} and u1['parts'] == [5, 3, 6] and u1['buy'] and u1['col'],
              f"4부: 지난 이야기의 넋 셋·곰새기·불개를 챙겨 받고, 바다의 넋 여섯·펫 넷이 구슬·소환에 나온다 {u1['catch']} {u1['soul4']} {u1['pet4']} {u1['parts']}")
        check(all(u1['art']) and len(u1['art']) == 8, f"4부 펫 다섯·탈것 셋 그림이 오류 없이 그려진다 {u1['art']}")
        check(u1['ws'] == [[4, 95], [5, 21], [5, 62], [6, 35], [6, 55], [7, 50], [7, 83]] and all(u1['boss']) and '호박석' in u1['rw'][0] and '유물' in u1['rw'][1] and '지느러미 날개' in u1['rw'][2] and '용마' in u1['rw'][3],
              f"탑 301~400층: 동해 → 남쪽 바다 → 깊은 바다 띠, 유물 장비·호박석·350층 날개·400층 용마 {u1['ws']} {u1['rw']}")
        check(u1['start'] is True and u1['info'] and u1['info'][0] == 301 and u1['info'][2], f"4부 용사는 301층에 도전할 수 있다 {u1['info']}")
        tw2 = await up.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.wipeOff = true;
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          const amb0 = G.ambN ? null : null, raw0 = S.amber.raw.slice();
          G.raid.boss.hp = 1; run(8, () => !G.raid); out.best = S.tower.best;
          S.tower.best = 304; S.tower.n = 0; G.startTower(); G.raid.boss.hp = 1; run(8, () => !G.raid); out.b305 = S.tower.best; out.amb = S.amber.raw.map((x, i) => x - raw0[i]);
          S.tower.best = 349; G.startTower(); G.raid.boss.hp = 1; run(8, () => !G.raid); out.b350 = S.tower.best; out.fin = !!S.av.own.w_fin;
          S.tower.best = 399; G.startTower(); G.raid.boss.hp = 1; run(8, () => !G.raid); out.b400 = S.tower.best; out.yong = !!S.mount.own.yongma; out.more = G.startTower();
          const cv = document.createElement('canvas'); cv.width = 480; cv.height = 640; G.drawTowerArt(cv, 340); out.artOk = true;
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.tower.best, !!re.mount.own.yongma, !!re.av.own.w_fin];
          // 저장 보호 4의 되찾기: 400층인데 용마·날개가 없으면 다시 준다
          delete S.mount.own.yongma; delete S.av.own.w_fin; G.mountCatchUp(); out.back = [!!S.mount.own.yongma, !!S.av.own.w_fin];
          return out; }""")
        check(tw2['best'] == 301 and tw2['b305'] == 305 and sum(tw2['amb']) == 4 and tw2['b350'] == 350 and tw2['fin'] and tw2['b400'] == 400 and tw2['yong'] and tw2['more'] is False and tw2['artOk'] and tw2['re'] == [400, True, True] and tw2['back'] == [True, True],
              f"탑: 301·305(호박석)·350(지느러미 날개)·400층(용마)을 오르고 저장·되찾기가 맞다 {tw2}")
        # 7-2b: 4부 치장 22가지(46~67장)·유물 치장·아바타 여덟·세트 둘·용궁 조합식(10~12단계)
        u2 = await up.evaluate(r"""(lateS) => { const G = window.__game, S = G.S, out = {}; const keep = JSON.parse(JSON.stringify(S));
          out.n = [G.SK_LIST.length, G.SK_LIST.filter(x => x.c >= 46 && x.c <= 67).length, new Set(G.SK_LIST.map(x => x.c)).size, G.SK_GRADES.length, G.AVATARS.filter(a => a.pt === 4 || (a.w >= 5 && a.w <= 7)).length, G.SETS.filter(t => !t.w || t.w <= 7).length];   // 4부 세트(해녀·용궁)는 w:5(바다부터 켜짐)
          out.parts = ['guard', 'shoe', 'belt', 'tassel', 'foot'].map(p => G.SK_LIST.filter(x => x.c >= 46 && x.c <= 67 && x.p === p).length);
          // 사냥터 드롭: 4부 끝 용사는 46~67장 치장도 나오고 유물은 안 나온다. 한 줄 값은 4부 것이 1.15배까지
          let sea = 0, relic = 0, maxOld = 0, maxSea = 0; S.skin = {eq:{}, inv:[], seq:0, found:{}};
          for (let i = 0; i < 400; i++){ const r = G.skinDrop(null, true); if (!r) continue; const it = r.it; if (it.c >= 46) sea++; if (it.g >= 5) relic++; for (const l of it.l){ if (it.g === 4){ if (it.c >= 46) maxSea = Math.max(maxSea, l[1]); else maxOld = Math.max(maxOld, l[1]); } } }
          out.drop = [sea > 50, relic, maxOld <= 0.40 + 1e-9, maxSea > 0.40 && maxSea <= 0.46 + 1e-9];
          // 유물 치장(수군 야행·용궁 보물고·1일 보스): 4부 치장만, 저장·불러오기에서도 그대로
          G.skRelic = 1e9; const rr = G.skinDrop(null, true, 0, 1, 0.9, 0.05); G.skRelic = null;
          out.relic = [rr.it.g, rr.it.c >= 46, rr.it.l.length, G.skGr(5).name, rr.it.l.every(l => l[1] <= 0.46 * 1.15 + 0.006 && l[1] >= 0.46 * 1.15 * 0.9 - 0.006)];
          const cl = G.skClean(JSON.parse(JSON.stringify(S.skin))); const all = Object.values(cl.eq).concat(cl.inv); out.relicKept = all.some(x => x.g === 5);
          out.relicBad = G.skClean({eq:{}, inv:[{id:1, c:20, g:5, l:[['hp', 0.4]]}], seq:1, found:{}}).inv.length;   // 1~3부 치장은 유물이 될 수 없다
          const dp = G.skinDropPart('guard', 3, true); out.dpart = [dp.it.c >= 46, G.SKC[dp.it.c].p];
          // 3부 끝 용사: 46장 첫 퀘스트를 하는 동안에도 바다 치장은 안 나오고, 용궁 조합식은 안 보인다
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(lateS)))); G.refreshStats(); S.skin = {eq:{}, inv:[], seq:0, found:{}};
          let sea3 = 0; for (let i = 0; i < 300; i++){ const r = G.skinDrop(null, true); if (r && r.it.c >= 46) sea3++; }
          S.craft.w.t = 9; out.late = [G.skCh(), G.skChCap(), sea3, G.craftCap(), !!G.craftNeed('w').max, G.avBoxPool ? 0 : 0];
          const cmp3 = G.craftComp(4, 50);
          // 4부: 용궁 조합식 10~12단계
          Object.assign(S, G.mergeState(keep)); G.refreshStats();
          S.craft.w.t = 9; S.craft.w.e = S.craft.w.e || 'power'; const n10 = G.craftNeed('w'); out.c10 = [G.craftCap(), n10.t, n10.mk, n10.mat, n10.open, n10.past, n10.g, n10.n];
          S.mat.m3 = 99999; S.gems += 100000; S.gear.weapon.count[16] += 20; G.craftLuck = 1e9; const atk0 = G.refreshStats() || G.ST.atk;
          out.craft = [G.craft('w'), G.craft('w'), G.craft('w'), S.craft.w.t, !!G.craftNeed('w').max, G.craftName ? 1 : 1]; G.craftLuck = null; G.refreshStats();
          out.atkUp = G.ST.atk > atk0; out.comp = [cmp3 === G.craftComp(4, 50), G.craftComp(5, 10) === G.craftComp(4, 50)];
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.reT = re.craft.w.t;
          // 세트: 해녀의 조합(신발 칸 포함) 다섯 조각
          S.equip.weapon = 19; S.gear.weapon.count[19] = Math.max(1, S.gear.weapon.count[19]); S.equip.armor = 19; S.gear.armor.count[19] = Math.max(1, S.gear.armor.count[19]); S.equip.boots = 16; S.gear.boots.count[16] = Math.max(1, S.gear.boots.count[16]);
          G.giveAvatar('c_haenyeo', true); G.equipAvatar('c_haenyeo'); G.giveMount('dolphin', true); G.rideMount('dolphin'); G.pickSet('haenyeo'); G.refreshStats();
          out.set = [G.setCount(G.SETS.find(x => x.k === 'haenyeo')), G.setSum().k || (G.setSum().set && G.setSum().set.k) || ''];
          return out; }""", late)
        # 2026-11-29 6부: 버들골 91~95장 치장 다섯이 더해져 치장 전체 74 → 79가지(4부 46~67장 22가지 자체는 그대로)
        # 2026-11-30 6부: 독뫼산성 96~99장 치장 넷(장마다 하나)이 더해져 79 → 83가지
        # 2026-11-30 6부: 눈벌 100~104장 치장 다섯(장마다 하나)이 더해져 83 → 88가지
        check(u2['n'] == [88, 22, 88, 7, 9, 11] and u2['parts'] == [5, 4, 4, 5, 4], f"4부 치장 22가지(46~67장, 부위 다섯에 고르게)·아바타 아홉(날개 포함)·세트 둘 {u2['n']} {u2['parts']}")
        u2v = await up.evaluate(r"""() => { const G = window.__game, S = G.S, keep = JSON.stringify(S), out = {};
          const on = () => { G.refreshStats(); const o = G.setSum(); return (o.on && o.on[0] && o.on[0][0]) || ''; };
          S.equip.weapon = 19; S.gear.weapon.count[19] = Math.max(1, S.gear.weapon.count[19]); S.equip.armor = 19; S.gear.armor.count[19] = Math.max(1, S.gear.armor.count[19]); S.setPick = 'haenyeo';
          const w0 = S.world, sf = G.seaForce; G.seaForce = false; S.world = 4; out.k3 = on(); out.shown3 = G.SETS.filter(G.setShown).some(t => t.k === 'haenyeo');
          S.world = Math.max(5, w0); out.k4 = on(); S.world = 7; out.lanka4 = G.SETS.filter(G.setShown).some(t => t.k === 'lanka');
          G.seaForce = sf; Object.assign(S, G.mergeState(JSON.parse(keep))); G.refreshStats(); return out; }""")
        check(u2v['k3'] != 'haenyeo' and u2v['shown3'] is False and u2v['k4'] == 'haenyeo' and u2v['lanka4'] is False,
              f"세트는 그 부에 들어서야 켜진다: 3부 용사는 전설 무기·갑옷을 껴도 해녀 세트가 안 켜지고, 4부 용사에게 천축 세트(란카)는 안 보인다 {u2v}")
        check(u2['drop'] == [True, 0, True, True] and u2['relic'][:4] == [5, True, 4, '유물'] and u2['relic'][4] and u2['relicKept'] and u2['relicBad'] == 0 and u2['dpart'] == [True, 'guard'],
              f"4부 치장: 사냥터에서는 전설까지(한 줄 값 1.15배), 유물은 따로 주는 곳에서만·4부 치장만·저장해도 그대로 {u2['drop']} {u2['relic']} {u2['relicKept']} {u2['relicBad']} {u2['dpart']}")
        check(u2['late'][:5] == [46, 45, 0, 9, True], f"3부 끝 용사: 46장 첫 퀘스트 중에도 바다 치장은 안 나오고 용궁 조합식은 안 보인다 {u2['late']}")
        check(u2['c10'] == [12, 10, 'm3', 1200, True, False, 4, 2] and u2['craft'][:5] == [True, True, True, 12, True] and u2['atkUp'] and u2['comp'] == [True, True] and u2['reT'] == 12,
              f"용궁 조합식: 동해부터 10~12단계(용궁 진주·전설 장비), 몬스터 세기는 그대로 {u2['c10']} {u2['craft']} {u2['comp']}")
        check(u2['set'][0] == 5, f"해녀의 조합: 무기·갑옷·신발·해녀 물옷·곰새기 다섯 조각 {u2['set']}")
        # 7-2c·d: 수군 야행(밀물·대장)·용궁 보물고(방 셋·상자)·용왕 강림·타임 보스 심해·4부 1일 보스·손컨 패턴 「물살」「숨」
        u3 = await up.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.wipeOff = true; G.noFork = true; G.hideModal();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          S.inv.potion = 999; S.inv.elixir = 99; S.inv.mana = 999; G.refreshStats(); G.hero.hp = G.ST.maxHp;
          // 수군 야행: 밀물 두 번·끝의 대장·덤(고삐 조각·치장·바다의 넋)
          out.sgOpen = [G.sugunOpen(), G.sugunLeft()]; const p0 = S.mount.piece, r0 = S.rec.suguns || 0; G.sgLuck = 1e9; G.skRelic = 1e9;
          out.sgStart = G.startSugun(); let tides = 0, wet = 0, bossSeen = false;
          for (let i = 0; i < 62 * 20 && G.parade; i++){ G.update(0.05); G.addTime(50); const P = G.parade; if (!P) break;
            if (P.tide && P.tide.on){ tides = Math.max(tides, P.tideN); if (P.tide.side ? G.hero.tx >= 14 : G.hero.tx < 14) wet += 0.05; }   // 잠긴 쪽에서 마른 쪽까지 걸어 나오는 데 걸음 수 만큼 걸려, 멀리 서 있던 날엔 두 번 합쳐 8초를 넘기도 한다(가만히 서 있으면 18초) → 12초 미만이면 걸어 나온 것으로 본다
            if (P.boss){ bossSeen = true; if (!P.boss.dead) P.boss.hp = Math.min(P.boss.hp, 1); } }
          out.sg = [!G.parade, (S.rec.suguns || 0) - r0, G.seaDay().sugun, G.sugunLeft(), tides, wet < 12, bossSeen, S.mount.piece - p0 >= G.SUGUN.piece, S.sea2.sugunBest >= 10, Object.values(S.skin.eq).concat(S.skin.inv).some(x => x.g === 5)];
          G.sgLuck = null; G.skRelic = null;
          out.sg2 = G.startSugun(); if (G.parade){ G.parade.t = 0.01; G.update(0.05); } out.sg3 = [G.sugunLeft(), G.startSugun()];
          // 야행 횟수 보호(2026-11-15): 판이 사라질 때 잡은 게 없으면 횟수 환불, 있으면 정산 · 오프라인 보상은 건너뜀 · 오늘 sugun 0 저장은 남은 2번
          { const D = G.seaDay(), keep = D.sugun; D.sugun = 0; G.startSugun(); const a0 = G.sugunLeft(); for (let i = 0; i < 10; i++) G.update(0.05); G.resetRuntime();
            const a1 = [a0, !G.parade, G.sugunLeft()];
            G.startSugun(); G.parade.kills = 6; const g0 = S.gold, r1 = S.rec.suguns || 0; G.resetRuntime();
            const a2 = [!G.parade, G.sugunLeft(), S.gold > g0, (S.rec.suguns || 0) - r1];
            D.sugun = 0; G.startSugun(); const pr = G.parade; G.offlineReward(3600); const a3 = [G.parade === pr && !!pr, G.sugunLeft()];
            G.resetRuntime(); D.sugun = 0;
            const m = G.mergeState(JSON.parse(JSON.stringify(Object.assign({}, S, {sea2:{day:D.day, sugun:0}})))); const a4 = [m.sea2.sugun, G.SUGUN.tries - m.sea2.sugun];
            D.sugun = keep; out.sgAbort = {a1, a2, a3, a4}; }
          // 용궁 보물고: 방 셋(둘째는 함정 방) → 상자 → 끝까지 가면 야광주(운 고정)
          const relicN = () => G.ALL_SLOTS.reduce((t, sl) => t + S.gear[sl].count.slice(20, 24).reduce((a, x) => a + x, 0), 0), rl0 = relicN();
          G.yvBox = 'gear'; G.yvLuck = 1e9; G.vaultLuck = 1e9; out.yvOpen = [G.yvOpen(), G.yvLeft()]; out.yvStart = G.startYv(); const rooms = [];
          for (let r = 0; r < 3; r++){ if (!G.raid || G.raid.info.room !== r) break; rooms.push([G.raid.info.bossName, !!G.raid.info.trap, !!G.raid.info.yv]); G.raid.boss.hp = 1; run(12, () => !G.raid || G.raid.info.room !== r); }
          out.yv = [rooms.map(x => x[0]), rooms.map(x => x[1]), !G.yvRun, !G.raid, relicN() - rl0, S.myth.yagwang, S.rec.yvs, G.yvLeft()];
          out.yv2 = G.startYv(); if (G.raid){ G.raid.time = 0.05; run(12, () => !G.raid); } out.yvLose = [!G.yvRun, G.yvLeft(), G.startYv()];
          G.yvBox = null; G.yvLuck = null; G.vaultLuck = null;
          // 용왕 강림: 전멸기 두 번·용왕 아바타(운 고정)·이기면 그날 끝
          G.grLuck = 1e9; out.ygrOpen = [G.ygrOpen(), G.ygrLeft()]; out.ygrStart = G.startYgr(); out.ygrInfo = G.raid ? [G.raid.info.label, G.raid.info.wipes, G.raid.allies.length, !!G.raid.info.ygr] : null;
          if (G.raid){ G.raid.info.fit = null; G.raid.boss.hp = 1; } run(40, () => !G.raid);
          out.ygr = [G.seaDay().ygrWon, G.ygrLeft(), G.AVATARS.filter(a => a.src === '용왕 강림' && S.av.own[a.k]).length, S.rec.ygr, G.startYgr()]; G.grLuck = null;
          // 손컨 패턴: 깊은 바다 레이드에서 숨 막대·공기 방울·물살
          S.raid.tk = 3; out.raidStart = G.startRaid(0); const B = G.raid && G.raid.boss; let bub = false, refill = false, flow = null;
          if (B){ B.hp = B.maxHp = B.maxHp * 1e9; run(20, () => !!(B.pat && B.breath)); out.breath0 = !!B.breath && B.breath.v < 100 && G.breathOn(B) && G.patSea(B);
            if (B.breath){ B.breath.v = 30; B.breath.bt = 0; }
            for (let i = 0; i < 25 * 20 && !refill; i++){ G.update(0.05); G.addTime(50); const Q = B.breath; if (Q && Q.bub) bub = true; if (Q && Q.v > 62) refill = true; G.hero.hp = G.ST.maxHp; }
            // 물살: 버티지 못하면 떠밀리고(자동 손 실패), 버티면 제자리
            for (let i = 0; i < 400 && B.pat && B.pat.tel; i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; }
            // 물살은 용사가 서 있을 때만 밀리는데(걷거나 구르는 중·땅을 누른 뒤엔 안 밀림) 자동 모드의 용사는 보스를 쫓아 계속 걸어서 밀림이 안 보일 때가 있었다 → 반자동(서 있는 채)으로 바꿔 두고 잰 뒤 되돌린다
            const mode0 = S.mode; S.mode = 'semi'; if (B.breath){ B.breath.v = 100; B.breath.bub = null; B.breath.bt = 1e9; }   /* 숨이 줄면 용사가 공기 방울로 저절로 걸어가 물살에 안 밀리니, 숨을 가득·방울 없음으로 */
            // 물살 방향은 우연이라 가끔 그쪽 칸이 막혀(몬스터·가장자리) 밀릴 자리가 없다 → 밀린 걸 볼 때까지 최대 8번 다시 건다. holdT: 용사가 보스를 쫓아 걷지 않고 서 있게
            for (let att = 0; att < 8 && !(flow && flow[2]); att++){
              G.hero.target = null; G.hero.goal = null; G.hero.dodgeT = 0; G.hero.rollT = 0; G.hero.stunT = 0; G.hero.holdT = 99; G.patFlow(B, B.pat); const T = B.pat.tel;
              if (T && T.flow){ T.auto.ok = false; const x0 = G.hero.tx, y0 = G.hero.ty; let moved = 0; for (let i = 0; i < 60 && B.pat.tel === T; i++){ G.hero.holdT = 99; G.update(0.05); G.hero.goal = null; moved = Math.max(moved, (G.hero.tx - x0) * T.flow[0] + (G.hero.ty - y0) * T.flow[1]); G.hero.hp = G.ST.maxHp; }
                flow = [T.shape, T.set.size > 30, moved >= 1]; } }
            S.mode = mode0; G.hero.holdT = 0;
            G.raid.time = 0.05; run(12, () => !G.raid); }
          out.pat = [bub, refill, flow];
          // 타임 보스 심해: 동해부터 · 전멸기 두 번 · 호박석
          const w = G.tbWindow(); if (!w.open) G.addTime(w.next - G.now() + 60000);
          out.tbWhy = G.tbCan('deep'); out.tbStart = G.startTimeBoss('deep'); out.tbInfo = G.raid ? [G.raid.info.bossName.startsWith('심해 '), G.raid.info.wipes] : null;
          const amb0 = S.amber.raw.reduce((a, x) => a + x, 0); if (G.raid){ G.raid.info.fit = null; G.raid.boss.hp = 1; } run(60, () => !G.raid);
          out.tb = [S.tb.deep === G.tbWindow().id, S.amber.raw.reduce((a, x) => a + x, 0) - amb0 >= 1, !!G.tbCan('deep')];
          // 1일 보스: 4부 용사에게 짝수 날엔 바다 보스
          const even = new Date(G.now()).getDate() % 2 === 0; out.db = [G.dbSea() === even, G.DBOSS_SEA.length, G.DBOSS_SEA.every(x => !!G.bossPortrait(x.type, x.color)), G.dbBoss().name === (even ? G.DBOSS_SEA : G.DBOSS)[new Date(G.now()).getDay()].name];
          // 저장해도 그대로, 3부 용사에게는 모두 닫혀 있다
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.sea2.day === S.sea2.day, re.sea2.sugunBest === S.sea2.sugunBest, re.tb.deep === S.tb.deep, re.myth.yagwang];
          const w0 = S.world, d0 = S.tb.deep; S.world = 4; S.tb.deep = 0; out.shut = [G.sugunOpen(), G.yvOpen(), G.ygrOpen(), G.tbCan('deep'), G.dbSea(), G.patSea(B || {}), G.breathOn(B || {})]; S.world = w0; S.tb.deep = d0;
          return out; }""")
        check(u3['sgOpen'] == [True, 2] and u3['sgStart'] and u3['sg'][:4] == [True, 1, 1, 1] and u3['sg'][4] >= 2 and all(u3['sg'][5:]) and u3['sg2'] and u3['sg3'] == [0, False],
              f"수군 야행: 밀물이 두 번 들어오고(잠긴 쪽에서 걸어 나옴) 끝에 대장, 잡으면 고삐 조각·유물 치장(운 고정), 하루 2번 {u3['sgOpen']} {u3['sg']} {u3['sg3']}")
        sa = u3['sgAbort']
        check(sa['a1'] == [1, True, 2] and sa['a2'] == [True, 1, True, 1] and sa['a3'] == [True, 1] and sa['a4'] == [0, 2],
              f"수군 야행 중 판이 사라져도(환생·기록 불러오기 등) 잡은 게 없으면 횟수가 돌아오고 있으면 거기까지 정산되며, 앱 복귀 때 오프라인 보상은 판을 지우지 않고, 오늘 0번 쓴 저장은 남은 2번이다 {sa}")
        check(u3['yvOpen'] == [True, 2] and u3['yvStart'] and u3['yv'][0] == ['문어 문지기', '가시 덫 복어', '광어 창고지기'] and u3['yv'][1] == [False, True, False] and u3['yv'][2:4] == [True, True] and u3['yv'][4] == 3 and u3['yv'][5] == 60 and u3['yv'][6] == 1 and u3['yv'][7] == 1,
              f"용궁 보물고: 방 셋(둘째는 함정 방)을 지나며 상자 셋(장비 상자 → 유물 장비), 끝까지 가면 용궁 야광주(운 고정) {u3['yv']}")
        check(u3['yv2'] and u3['yvLose'] == [True, 0, False], f"용궁 보물고: 지면 거기서 끝, 하루 2번 {u3['yvLose']}")
        check(u3['ygrOpen'] == [True, 2] and u3['ygrStart'] and u3['ygrInfo'] == ['용왕 강림', [0.7, 0.35], 3, True] and u3['ygr'][:2] == [True, 0] and u3['ygr'][2] == 1 and u3['ygr'][3] == 1 and u3['ygr'][4] is False,
              f"용왕 강림: 넷이 함께·전멸기 두 번·용왕 아바타(운 고정)·이기면 그날 끝 {u3['ygrInfo']} {u3['ygr']}")
        check(u3['raidStart'] and u3.get('breath0') and u3['pat'][0] and u3['pat'][1] and u3['pat'][2] == ['flow', True, True],
              f"손컨 패턴: 깊은 바다에서는 숨이 줄고 공기 방울을 밟아(저절로 걸어가) 채운다 · 물살에 버티지 못하면 떠밀린다 {u3.get('breath0')} {u3['pat']}")
        check(u3['tbWhy'] == '' and u3['tbStart'] and u3['tbInfo'] == [True, [0.7, 0.35]] and u3['tb'] == [True, True, True], f"타임 보스 심해: 4부 용사가 도전(전멸기 두 번), 이기면 호박석 {u3['tbInfo']} {u3['tb']}")
        check(u3['db'] == [True, 7, True, True], f"1일 보스: 4부 용사에게 짝수 날엔 바다 보스 일곱(그림 있음) {u3['db']}")
        check(u3['re'] == [True, True, True, 60] and u3['shut'][:3] == [False, False, False] and '동해' in u3['shut'][3] and u3['shut'][4:] == [False, False, False],
              f"4부 딸린 콘텐츠: 저장해도 그대로, 3부 용사에게는 모두 닫혀 있다 {u3['re']} {u3['shut']}")
        # 7-2e) 상위 레이드 합치기: 해태 수련·용궁 보물고·용왕 강림이 허수아비·보물 동굴·강림 칸 안의 칩으로 — 하루에 둘 중 하나만
        TIER_JS_HEAD = r"""const G = window.__game, S = G.S, out = {}; G.quiet = true; G.wipeOff = true; G.noFork = true; G.hideModal(); G.haetaeForce = true;
          const fin = () => { if (G.raid){ G.raid.time = 0.05; G.raid.info.fit = null; if (G.raid.boss) G.raid.boss.hp = Math.min(G.raid.boss.hp, 1e300); } for (let i = 0; i < 400 && (G.raid || G.yvRun); i++){ G.update(0.05); G.addTime(50); G.hero.hp = G.ST.maxHp; } };
          const rst = () => { fin(); S.dummy.day = ''; S.dummy.n = 0; S.haetae.day = ''; S.haetae.n = 0; S.vault.day = ''; S.vault.n = 0; S.gr = {day:'', n:0, won:false, pity:S.gr.pity || 0}; const D = G.seaDay(); D.yv = 0; D.ygr = 0; D.ygrWon = false; };
          S.inv.potion = 999; S.inv.elixir = 99; S.inv.mana = 999; G.refreshStats(); G.hero.hp = G.ST.maxHp;"""
        t1 = await up.evaluate("() => {" + TIER_JS_HEAD + r"""
          const L = () => ['dummy', 'haetae', 'vault', 'yv', 'gr', 'ygr'].map(k => G.tierLock(k));
          // (1) 해태 수련을 먼저 하면 그날 허수아비는 잠긴다(해태는 남은 횟수대로)
          rst(); out.fresh = L().every(x => x === '');
          out.h1 = G.startHaetae(); fin(); out.hLock = G.tierLock('dummy'); out.dNo = G.startDummy(); out.dN = S.dummy.n; out.hOk = G.tierLock('haetae') === '' && G.startHaetae(); fin(); out.hLeft = G.haetaeLeft();
          G.addTime(86400000); out.freed = G.tierLock('dummy') === ''; out.d1 = G.startDummy(); fin();   // 날이 바뀌면 풀린다 → 허수아비를 하면 이번엔 해태가 잠긴다
          out.dLock = G.tierLock('haetae'); out.hNo = G.startHaetae(); out.hN = S.haetae.n;
          // (2) 용궁 보물고 ↔ 보물 동굴
          rst(); out.y1 = G.startYv(); fin(); out.yLock = G.tierLock('vault'); out.vNo = G.startVault(); out.vN = S.vault.n; out.yvStill = G.yvLeft() === 1 && G.tierLock('yv') === '';
          G.addTime(86400000); out.v1 = G.startVault(); fin(); out.vLock = G.tierLock('yv'); out.yNo = G.startYv(); out.yN = G.seaDay().yv;
          // (3) 용왕 강림 ↔ 강림
          rst(); out.g1 = G.startYgr(); fin(); out.gLock = G.tierLock('gr'); out.gNo = G.startGangrim(); out.gN = S.gr.n;
          G.addTime(86400000); out.gg1 = G.startGangrim(); fin(); out.ggLock = G.tierLock('ygr'); out.yyNo = G.startYgr(); out.yyN = G.seaDay().ygr;
          // (4) 예전에 이미 둘 다 쓴 날(둘 다 시작한 기록)은 잠그지 않는다 — 남은 횟수만큼은 계속
          rst(); G.tierUsed('dummy'); G.tierUsed('haetae'); S.dummy.n = 1; S.haetae.n = 1; out.both = [G.tierLock('dummy'), G.tierLock('haetae')]; out.bothGo = G.startDummy(); fin(); out.bothN = S.dummy.n;
          // (5) 레벨 문: 하나를 쓰면 잠긴 쪽만 빼고 센다
          rst(); out.reason = (G.startHaetae(), fin(), G.tierLock('dummy'));
          rst(); G.haetaeForce = false; return out; }""")
        check(t1['fresh'] and t1['h1'] and '해태 수련' in t1['hLock'] and not t1['dNo'] and t1['dN'] == 0 and t1['hOk'] and t1['hLeft'] == 1 and t1['freed'] and t1['d1'] and '허수아비' in t1['dLock'] and not t1['hNo'] and t1['hN'] == 0,
              f"해태 수련 ↔ 허수아비: 먼저 한 쪽만 열려 있고 다른 쪽은 그날 잠기며(해태는 남은 횟수대로 계속), 날이 바뀌면 풀린다 {t1['hLock']} / {t1['dLock']} 허수아비 {t1['dN']} 해태 {t1['hN']}")
        check(t1['y1'] and '용궁 보물고' in t1['yLock'] and not t1['vNo'] and t1['vN'] == 0 and t1['yvStill'] and t1['v1'] and '보물 동굴' in t1['vLock'] and not t1['yNo'] and t1['yN'] == 0,
              f"용궁 보물고 ↔ 보물 동굴: 하나를 시작하면 다른 하나는 그날 잠기고, 날이 바뀌면 반대쪽이 열린다 {t1['yLock']} / {t1['vLock']}")
        check(t1['g1'] and '용왕 강림' in t1['gLock'] and not t1['gNo'] and t1['gN'] == 0 and t1['gg1'] and '강림 레이드' in t1['ggLock'] and not t1['yyNo'] and t1['yyN'] == 0,
              f"용왕 강림 ↔ 강림: 하나를 시작하면 다른 하나는 그날 잠기고, 날이 바뀌면 반대쪽이 열린다 {t1['gLock']} / {t1['ggLock']}")
        check(t1['both'] == ['', ''] and t1['bothGo'] and t1['bothN'] == 2 and t1['reason'] == '오늘은 해태 수련을 했어요',
              f"예전에 둘 다 쓴 날은 잠그지 않고, 잠긴 까닭 글은 「오늘은 해태 수련을 했어요」 {t1['both']} {t1['reason']}")
        # 화면: 칸 안 칩(기본 = 상위) · 잠금 표시 · 칩이 안 보이는 조건
        TIER_UI = r"""(arg) => { const [rv, sl] = arg, G = window.__game, S = G.S, q = s => document.querySelector(s), qa = s => [...document.querySelectorAll(s)];
          G.hideModal(); G.closePage(); G.tierSel = {}; G.buildTab('raid'); q(`[data-rv="${rv}"]`).click();
          const pr = () => (qa('[data-tier]').find(b => b.getAttribute('aria-pressed') === 'true') || {dataset:{}}).dataset.tier || '';
          const o = {segs: qa('[data-rv]').map(b => b.dataset.rv), chips: qa('[data-tier]').map(b => b.dataset.tier), def: pr(), ids: ['#dGo', '#hGo', '#vGo', '#yvGo', '#grBox', '#ygrBox'].filter(i => q(i))};
          const lo = q(`[data-tier="${sl}:lo"]`); if (lo){ lo.click(); o.loPr = pr(); o.loIds = ['#dGo', '#hGo', '#vGo', '#yvGo', '#grBox', '#ygrBox'].filter(i => q(i)); const hi = q(`[data-tier="${sl}:hi"]`); hi.click(); o.hiPr = pr(); }
          return o; }"""
        await up.evaluate("() => {" + TIER_JS_HEAD + " rst(); G.haetaeForce = false; }")
        await up.wait_for_timeout(300)
        ui = {}
        for rv, ok_lo, ok_hi in (('dummy', '#dGo', '#hGo'), ('vault', '#vGo', '#yvGo'), ('gr', '#grBox', '#ygrBox')):
            ui[rv] = await up.evaluate(TIER_UI, [rv, rv])
            await up.wait_for_timeout(350)
            await up.screenshot(path=str(OUT / f'43h-tier-{rv}-hi.png'))
            await up.evaluate("(sl) => { document.querySelector(`[data-tier=\"${sl}:lo\"]`).click(); }", rv)
            await up.wait_for_timeout(350)
            await up.screenshot(path=str(OUT / f'43h-tier-{rv}-lo.png'))
            u = ui[rv]
            check('haetae' not in u['segs'] and u['chips'] == [f'{rv}:lo', f'{rv}:hi'] and u['def'] == f'{rv}:hi' and ok_hi in u['ids'] and ok_lo not in u['ids'] and u['loPr'] == f'{rv}:lo' and ok_lo in u['loIds'] and ok_hi not in u['loIds'] and u['hiPr'] == f'{rv}:hi',
                  f"[레이드] → [{ {'dummy':'허수아비','vault':'보물 동굴','gr':'강림'}[rv] }] 칸: [하위 / 상위] 칩이 있고 처음엔 상위가 골라져 있으며 칩을 누르면 그쪽 카드로 바뀐다(별도 해태 보기는 없다) {u}")
        # 잠금: 해태 수련을 한 날은 허수아비 칩이 잠기고 단추가 막힌다 · 허수아비를 한 날은 기본이 허수아비
        lk = await up.evaluate("() => {" + TIER_JS_HEAD + r"""
          const q = s => document.querySelector(s), qa = s => [...document.querySelectorAll(s)], open = (rv, w) => { G.closePage(); G.tierSel = {}; G.buildTab('raid'); q(`[data-rv="${rv}"]`).click(); if (w){ G.tierSel[rv] = w; G.buildTab('raid'); } };
          const snap = (rv, w) => { open(rv, w); const lockedChips = qa('[data-tk].locked').map(b => b.dataset.tk), pressed = (qa('[data-tier]').find(b => b.getAttribute('aria-pressed') === 'true') || {dataset:{}}).dataset.tier;
            const go = q('#dGo,#hGo,#vGo,#yvGo,[data-gr],[data-ygr]'); return {lockedChips, pressed, dis: go ? go.disabled : null, txt: go ? go.textContent : ''}; };
          rst(); G.startHaetae(); fin(); G.buildTab('raid');
          out.afterH = snap('dummy'); out.afterHlo = snap('dummy', 'lo');   // 기본 = 해태(상위), 허수아비 칩은 잠김·단추 막힘
          rst(); G.startDummy(); fin(); out.afterD = snap('dummy');       // 허수아비를 했으니 기본이 허수아비(상위가 잠겼으므로)
          out.afterDhi = snap('dummy', 'hi');
          rst(); G.startYv(); fin(); out.afterY = snap('vault', 'lo'); rst(); G.startYgr(); fin(); out.afterG = snap('gr', 'lo');
          // 날이 바뀌면 화면의 잠금도 저절로 풀린다(패널은 안 다시 만들고 글자만 바뀜)
          G.addTime(86400000);
          return out; }""")
        await up.wait_for_timeout(700)
        lk2 = await up.evaluate("() => ({locked: [...document.querySelectorAll('[data-tk].locked')].map(b => b.dataset.tk), tag: [...document.querySelectorAll('[data-tl]')].map(e => e.textContent).join('')})")
        await up.screenshot(path=str(OUT / '43h-tier-locked.png'))
        check(lk['afterH']['lockedChips'] == ['dummy'] and lk['afterH']['pressed'] == 'dummy:hi' and lk['afterHlo']['dis'] is True and '오늘은 해태 수련을 했어요' in lk['afterHlo']['txt'] and lk['afterHlo']['lockedChips'] == ['dummy'],
              f"해태 수련을 한 날: 허수아비 칩에 「오늘 잠김」, 허수아비 단추는 막히고 까닭이 적힌다(기본 선택은 상위) {lk['afterH']} {lk['afterHlo']}")
        check(lk['afterD']['lockedChips'] == ['haetae'] and lk['afterD']['pressed'] == 'dummy:lo' and lk['afterDhi']['dis'] is True and '오늘은 허수아비 수련을 했어요' in lk['afterDhi']['txt'],
              f"허수아비를 한 날: 해태 수련 칩이 잠기고 기본 선택은 허수아비로 바뀐다 {lk['afterD']} {lk['afterDhi']}")
        check(lk['afterY']['lockedChips'] == ['vault'] and lk['afterY']['dis'] is True and '용궁 보물고' in lk['afterY']['txt'] and lk['afterG']['lockedChips'] == ['gr'] and lk['afterG']['dis'] is True and '용왕 강림' in lk['afterG']['txt'],
              f"용궁 보물고를 한 날은 보물 동굴이, 용왕 강림을 한 날은 강림이 잠긴다 {lk['afterY']} {lk['afterG']}")
        check(lk2['locked'] == [] and '잠김' not in lk2['tag'], f"날이 바뀌면 잠금 표시가 저절로 풀린다 {lk2}")
        # 상위가 안 열렸으면(4부 이야기 전) 칩이 안 보인다
        nc = await up.evaluate("() => {" + TIER_JS_HEAD + r"""
          const q = s => document.querySelector(s), qa = s => [...document.querySelectorAll(s)]; G.haetaeForce = false; rst();
          const qm = S.quest.main; S.quest.main = G.PART3_END - 1; const r = {open: [G.haetaeOpen(), G.yvOpen(), G.ygrOpen()]};
          for (const rv of ['dummy', 'vault', 'gr']){ G.closePage(); G.tierSel = {}; G.buildTab('raid'); q(`[data-rv="${rv}"]`).click(); r[rv] = [qa('[data-tier]').length, !!q('#dGo,#vGo,#grBox'), !!q('#hGo,#yvGo,#ygrBox')]; }
          S.quest.main = qm; G.closePage(); return r; }""")
        check(nc['open'] == [False, False, False] and nc['dummy'] == [0, True, False] and nc['vault'] == [0, True, False] and nc['gr'] == [0, True, False],
              f"상위가 안 열렸으면(4부 전) 칩이 없고 허수아비·보물 동굴·강림 카드만 보인다 {nc}")
        # 세로·가로 화면에서 칩 줄이 서로·위아래 줄과 겹치지 않고 옆으로 넘치지 않는다
        for vw, vh, nm in ((390, 844, '세로'), (844, 390, '가로')):
            await up.set_viewport_size({'width': vw, 'height': vh})
            await up.wait_for_timeout(500)
            for rv in ('dummy', 'vault', 'gr'):
                lay = await up.evaluate("""(rv) => { const G = window.__game, q = s => document.querySelector(s); G.haetaeForce = true; G.hideModal(); G.closePage(); G.tierSel = {}; G.buildTab('raid'); q(`[data-rv="${rv}"]`).click();
                  const r = e => { if (!e) return null; const b = e.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)]; }, pn = q('#panel');
                  const card = q('.tiernote') && q('.tiernote').nextElementSibling, seg = q('.qseg'), ch = q('.tierchips'), note = q('.tiernote'), chips = [...document.querySelectorAll('.tierchips .chip')].map(r);
                  G.haetaeForce = false; return {seg: r(seg), ch: r(ch), note: r(note), card: r(card), chips, over: pn.scrollWidth > pn.clientWidth + 1, port: document.body.classList.contains('portrait')}; }""", rv)
                hit = lambda a, b: bool(a and b and a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])
                okc = lay['ch'] and lay['seg'] and lay['note'] and lay['card'] and not hit(lay['seg'], lay['ch']) and not hit(lay['ch'], lay['note']) and not hit(lay['note'], lay['card']) and not hit(lay['chips'][0], lay['chips'][1]) and not lay['over'] and lay['ch'][2] <= vw and lay['ch'][0] >= 0
                check(okc, f"{nm} 화면 [{rv}] 칸: 칩 줄이 칸 이름 줄·안내 글·카드와 겹치지 않고 옆으로 넘치지 않는다 {lay}")
            await up.screenshot(path=str(OUT / f'43h-tier-{"portrait" if vw < vh else "land"}.png'))
        await up.set_viewport_size({'width': 844, 'height': 390})
        await up.wait_for_timeout(300)
        for rv, nm in (('parade', '43d-sugun-card'), ('vault', '43e-yvault-card'), ('gr', '43f-yongwang-card'), ('tb', '43g-tb-deep')):
            await up.evaluate("(rv) => { const G = window.__game; G.hideModal(); G.buildTab('raid'); const b = document.querySelector(`[data-rv=\"${rv}\"]`); if (b) b.click(); }", rv)
            await up.wait_for_timeout(500)
            await up.evaluate("() => { const p = document.querySelector('#panel'); if (p) p.scrollTop = p.scrollHeight; }")
            await up.wait_for_timeout(200)
            await up.screenshot(path=str(OUT / f'{nm}.png'))
        await up.evaluate("""() => { const G = window.__game, S = G.S; G.closePage(); G.seaDay().sugun = 0; G.startSugun(); const P = G.parade; P.t = 30; P.tideN = 1; P.tide = {side:1, t:3, on:true, hurt:0}; }""")
        await up.wait_for_timeout(1500)
        await up.screenshot(path=str(OUT / '43h-sugun-tide.png'))
        await up.evaluate("""() => { const G = window.__game, S = G.S; if (G.parade){ G.parade.t = 0.01; } }""")
        await up.wait_for_timeout(600)
        await up.evaluate("""() => { const G = window.__game, S = G.S; G.hideModal(); S.raid.tk = 3; G.startRaid(0); const B = G.raid.boss; B.hp = B.maxHp = B.maxHp * 1e9; }""")
        await up.wait_for_timeout(2500)
        await up.evaluate("""() => { const G = window.__game, B = G.raid && G.raid.boss; if (B && B.pat){ B.pat.tel = null; G.hero.dodgeT = 0; G.patFlow(B, B.pat); if (B.breath){ B.breath.v = 22; B.breath.bt = 0; } } }""")
        await up.wait_for_timeout(900)
        await up.screenshot(path=str(OUT / '43i-flow-breath.png'))
        await up.evaluate("""() => { const G = window.__game; if (G.raid){ G.raid.time = 0.05; } }""")
        await up.wait_for_timeout(2500)
        await up.evaluate("() => { const G = window.__game; G.hideModal(); G.gearSlotSet && G.gearSlotSet('skin'); }")
        await up.evaluate("() => { const G = window.__game; G.hideModal(); G.S.tower.best = 300; G.buildTab('tower'); }")
        await up.wait_for_timeout(500)
        await up.screenshot(path=str(OUT / '43-tower-sea.png'))
        await up.evaluate("() => { const G = window.__game; G.S.tower.best = 342; G.buildTab('tower'); }")
        await up.wait_for_timeout(500)
        await up.screenshot(path=str(OUT / '43b-tower-sea-342.png'))
        await tab(up, 'pet')
        await up.wait_for_timeout(500)
        await up.evaluate("() => { const b = [...document.querySelectorAll('.pt-tab,[data-pt]')].find(x => /4부/.test(x.textContent)); if (b) b.click(); }")
        await up.wait_for_timeout(400)
        await up.screenshot(path=str(OUT / '43c-pet-part4.png'))
        await ctxU.close()

        # 9-17) 물의 신화 8-1단계: 신규 직업 「궁사」(1~5차) — 아직 직업 고르기 창에는 안 보이고(CLASS_ALL에만), 시험 훅 setClass로 만들어 본다
        ctxG = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        gp = await ctxG.new_page()
        watch(gp, errors, '8-1단계 ')
        await fresh(gp)
        await signup(gp, 'gungtest', 'abcd', '활잡이')
        g1 = await gp.evaluate(r"""(arg) => { const [save] = arg; const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true; G.PAT.off = true; G.wipeOff = true;
  const run = (sec, f) => { for (let i = 0; i < sec * 20; i++){ G.update(0.05); G.addTime(50); if (f && f(i)) break; } };
  // 직업 고르기에 보인다(여섯 직업). [직업 바꾸기]에서는 그 직업 캐릭터를 만든 적이 없는 계정이면 잠긴 모양 — 눌러도 골라지지 않고 까닭을 알려 준다
  out.order = [G.CLASS_ORDER.includes('gungsa'), G.CLASS_ALL.includes('gungsa'), G.CLASS_ORDER.length];
  G.clsChgOpen(); out.cards = [document.querySelectorAll('.ccard').length, document.querySelectorAll('.ccard[data-c="gungsa"]').length, document.querySelectorAll('.ccard.locked').length, G.clsOpened('gungsa'), G.clsOpened('musa'), G.clsChgDo('gungsa') === null];
  document.querySelector('.ccard[data-c="gungsa"]').click(); { const h = document.querySelector('#clsHint'); out.lockHint = [h.classList.contains('on'), /만든 뒤/.test(h.textContent), document.querySelector('.ccard[data-c="gungsa"]').getAttribute('aria-pressed'), S.cls]; }
  G.hideModal(); G.clsOpenAll = true; G.clsChgOpen(); out.cardsOpen = document.querySelectorAll('.ccard.locked').length; G.hideModal(); G.clsOpenAll = null;
  // 4부 끝 무사 저장에서 직업만 궁사로: 기술 13칸이 모두 나간다(반자동 = 기술은 모두 손으로)
  Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '활잡이'; G.setClass('gungsa'); S.mode = 'semi'; S.skManual = {}; S.inv.mana = 9999; G.refreshStats();
  out.stat = [G.CLASSES.gungsa.range, G.heroRange(), Math.round(G.ST.maxHp / G.ST.atk) > 0, G.skillName ? 1 : 0];
  const cast = {}, names = [];
  const job0 = S.job;
  for (const set of [[0, 1, 2, 3, 4, 5, 6, 7], [5, 6, 7, 8, 9, 10, 11, 12], [8, 9, 10, 11, 12, 13, 14, 0]]){
    if (set.includes(13)){ S.job = 6; G.unlockSkills(); G.refreshStats(); }   // 6차 기술 둘(13·14번 칸)은 6차 전직 뒤에만 열린다
    S.skSet = set.slice(); S.skSetMan = true; S.skOff = G.SKILLS.map((_, i) => i).filter(i => !set.includes(i));
    G.bench(8, false, t => { const k = Math.round(t / 0.05); if (k >= 12 && k % 6 === 0){ const i = set[(k - 12) / 6]; if (i != null && !cast[i]){ G.hero.mp = 999; cast[i] = G.castNow(i); } } });
  }
  S.job = job0; G.refreshStats();
  out.cast = G.SKILLS.map((_, i) => !!cast[i]); out.names = G.CLASSES.gungsa.skills.length;
  out.desc = G.SKILLS.map((_, i) => { const d = G.skillDesc(i, 5), g = G.skillGain(i, 5); return typeof d === 'string' && d.length > 8 && !/undefined|NaN/.test(d) && g && isFinite(g.g); });
  out.mp = [G.skMp(3), (S.cls = 'musa', G.skMp(3))]; S.cls = 'gungsa';
  // 조준: 서 있으면 차고(4초), 구르면 줄고, 다시 서면 찬다. 가득 차면 치명타 피해 ×1.6
  S.skSet = []; const aim = {};
  G.bench(14, false, t => { const k = Math.round(t / 0.05); if (k === 20) aim.t1 = G.hero.aim; if (k === 110){ aim.full = G.hero.aim; aim.mul = G.aimMul(true); G.heroRoll(true); } if (k === 116) aim.roll = G.hero.aim; if (k === 270) aim.back = G.hero.aim; });
  out.aim = [aim.t1 > 0.1 && aim.t1 < 0.5, aim.full === 1, Math.round(aim.mul * 100), aim.roll < 1, aim.back === 1];
  S.cls = 'musa'; out.aimMusa = G.aimMul(true); S.cls = 'gungsa';
  // 매의 눈(파티 버프): 치명타 확률 + 사거리 +1, 바람 읽기: 사거리 +1 더
  S.skSet = [10, 12]; G.bench(1, false, t => { if (Math.round(t / 0.05) === 4){ G.hero.mp = 999; G.castNow(10); } if (Math.round(t / 0.05) === 8){ G.hero.mp = 999; G.castNow(12); } if (Math.round(t / 0.05) === 12) out.rng = [G.heroRange(), G.hero.windT > 0, G.pbDesc('gungsa', 1).includes('사거리')]; });
  // 전직 1~5차: 스승과 겨뤄 이기면 전직(망토·기술)
  S.mode = 'auto'; S.job = 0; S.av.cape = ''; for (const k of ['jobA', 'jobB', 'jobC', 'jobD', 'jobE', 'jobF']) S.skills[k] = 0; G.refreshStats();
  const jobs = [];
  for (let tier = 1; tier <= 5; tier++){
    const ready = tier === 2 ? true : G.jobReady(tier), names = [], types = [];
    const st = G.startJobTrial(tier, tier === 2 ? 1 : 0);
    run(60, () => { const R = G.raid; if (R){ if (!names.includes(R.info.bossName)){ names.push(R.info.bossName); types.push(R.info.type); } const B = R.boss; if (B && !B.dead && B.spawnT <= 0 && B.hp > 1) B.hp = 1; } return S.job >= tier && !G.raid; });
    jobs.push({ready, st, names, types, job:S.job, name:G.jobName(), cape:S.av.cape, own:!!S.av.own['j_gungsa_' + tier], sprite:types.every(t => String(G.bossPortrait(t, '#888888')).startsWith('data:image'))});
  }
  out.jobs = jobs; out.jobSk = ['jobA', 'jobB', 'jobC', 'jobD', 'jobE', 'jobF'].map(k => S.skills[k] >= 1); out.mpMax = G.mpMax ? G.mpMax() : 0;
  // 초각성기(이름) · 초각성기 2 「한 화살 만 리」: 10초 동안 보스의 낙인 2배
  G.aw2Force = true; S.aw2 = Object.assign(S.aw2 || {}, {got:true, tut:true, man:false});
  S.raid.tk = 3; G.startRaid(0); run(1); { const R = G.raid, B = R.boss, A = R.awk2; B.hp = B.maxHp = 1e300;
    out.awk = [G.CLASSES.gungsa.awaken, G.CLASSES.gungsa.awaken4, !!R.awk]; if (R.awk && !R.awk.used){ G.castAwaken(); out.awkUsed = R.awk.used; }
    if (A){ A.g = 100; A.hand = 0; B.markT = 0; B.markP = 0; out.aw2 = [G.castAwaken2(true), A.markT > 0, B.markT > 0, B.markP > 0, G.AW2_SK.gungsa.name]; } else out.aw2 = ['no awk2'];
    G.raidEnd(false); run(2); }
  G.aw2Force = false;
  // 저장했다가 다시 불러와도 궁사 그대로
  const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.cls, re.job, re.av.cape];
  G.PAT.off = false; G.wipeOff = false; G.hideModal();
  return out; }""", [sea3])
        check(g1['order'] == [True, True, 7] and g1['cards'] == [7, 1, 3, False, True, True] and g1['lockHint'] == [True, True, 'false', 'musa'] and g1['cardsOpen'] == 0,
              f"궁사: 직업 목록에 보이고(여섯 직업), [직업 바꾸기]에서는 그 직업을 만든 적이 없는 계정이면 잠겨 있다(눌러도 안 골라지고 까닭 안내) {g1['order']} {g1['cards']} {g1['lockHint']} {g1['cardsOpen']}")
        check(all(g1['cast']) and all(g1['desc']) and g1['names'] == 15 and g1['stat'][:2] == [5, 5] and g1['mp'][0] * 2 <= g1['mp'][1] + 1,
              f"궁사: 기술 15칸이 모두 나가고 설명·레벨 미리보기가 나온다 · 사거리 5칸 · 마나 절반 {g1['cast']} {g1['desc']} {g1['mp']}")
        check(g1['aim'] == [True, True, 160, True, True] and g1['aimMusa'] == 1, f"궁사 「조준」: 서 있으면 차고(4초) 구르면 줄고 다시 서면 찬다 · 가득 차면 치명타 피해 ×1.6 · 다른 직업은 그대로 {g1['aim']} {g1['aimMusa']}")
        check(g1['rng'] == [7, True, True], f"궁사: 매의 눈(파티 버프)·바람 읽기(5차)가 사거리를 한 칸씩 늘린다 {g1['rng']}")
        gj = g1['jobs']
        check([j['names'] for j in gj] == [['늙은 사냥꾼'], ['강림도령'], ['나스노 요이치'], ['늙은 사냥꾼', '강림도령', '나스노 요이치'], ['거타지']] and all(j['st'] and j['ready'] and j['own'] and j['sprite'] for j in gj)
              and [j['job'] for j in gj] == [1, 2, 3, 4, 5] and [j['name'] for j in gj] == ['명궁', '귀궁', '궁마사', '사일객', '해궁'] and gj[4]['cape'] == 'j_gungsa_5' and all(g1['jobSk']) and g1['mpMax'] == 120,
              f"궁사 전직 1~5차: 스승(늙은 사냥꾼·강림도령·나스노 요이치·세 스승·거타지)과 겨뤄 이기면 전직·망토·기술 {[(j['names'], j['name'], j['cape']) for j in gj]} {g1['jobSk']}")
        check(g1['awk'] == ['일시천리', '사일 구연사', True] and g1.get('awkUsed') and g1['aw2'] == [True, True, True, True, '한 화살 만 리'], f"궁사: 초각성기(일시천리 → 사일 구연사)·초각성기 2 「한 화살 만 리」(보스 낙인 2배 10초) {g1['awk']} {g1['aw2']}")
        check(g1['re'] == ['gungsa', 5, 'j_gungsa_5'], f"궁사: 저장했다가 다시 불러와도 직업·전직·망토 그대로 {g1['re']}")
        g2 = await gp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, skip = () => { const b = document.querySelector('#cutSkip'); if (G.cut && b) b.click(); };
          const q = G.MAIN_Q.find(q => q.c && q.c[1] === 'jumong,hero' && q.c[2] === 'arrows');
          const lines = c => { S.cls = c; G.playCut([q.c]); const n = G.cut ? G.cut.lines.length : -1; skip(); return n; };
          out.jm = [lines('musa'), lines('gungsa')];
          const shots = c => { S.cls = c; G.playCut(G.CH_OPEN[27]); const n = G.cut ? G.cut.shots.length : 0; skip(); return n; };
          out.home = [shots('musa'), shots('gungsa')]; S.cls = 'gungsa'; out.end = !G.cut;
          return out; }""")
        check(g2['jm'] == [2, 4] and g2['home'] == [1, 2] and g2['end'], f"궁사만 보는 대사·연출: 1부 주몽의 「너도 활을 쏘느냐」 두 줄 · 부상 27장 「고향에 돌아온」 한 컷(다른 직업에게는 안 나옴) {g2}")
        gsheet = await gp.evaluate(r"""() => { const G = window.__game, S = G.S, Z = 3, W = 64 * Z;
  const cv = document.createElement('canvas'); cv.width = W * 6; cv.height = W * 5; const g = cv.getContext('2d'); g.imageSmoothingEnabled = false;
  g.fillStyle = '#5a7a5a'; g.fillRect(0, 0, cv.width, cv.height);
  const look = {outfit:'auto', hair:'#241c26', hat:'class', skin:0};
  for (let j = 0; j <= 5; j++){
    const ex = {job:j, capeC:j ? G.JOBS.gungsa[j - 1].capeC : ''}, gr = Math.min(4, j);
    [['right', 0], ['right', 3], ['up', 0], ['down', 1]].forEach(([d, f], r) => { const sp = G.personSprite('gungsa', look, gr, gr, d, f, false, ex); g.drawImage(sp, j * W, r * W, W, W); });
  }
  ['m_gungsa', 'm3_gungsa', 'm5_gungsa'].forEach((t, i) => { for (const f of [0, 1]){ const sp = G.mobSprite(t, '', f, true); g.drawImage(sp, (i * 2 + f) * W, 4 * W, W, W); } });
  return cv.toDataURL(); }""")
        (OUT / '44-gungsa-sheet.png').write_bytes(base64.b64decode(gsheet.split(',')[1]))   # 전직 0~5차 × (앞·쏘기·뒤·걷기) + 스승 셋(늙은 사냥꾼·나스노 요이치·거타지)
        await gp.evaluate("() => { const G = window.__game, S = G.S; G.hideModal(); G.closePage && G.closePage(); S.mode = 'auto'; G.resetRuntime(); G.setStage(S.stage); G.startBoss(); }")
        await gp.wait_for_timeout(4000)
        await gp.screenshot(path=str(OUT / '44b-gungsa-fight.png'))
        await gp.evaluate("() => { const G = window.__game; if (G.raid) G.raidEnd(false); G.hideModal(); }")
        await tab(gp, 'skill')
        await gp.wait_for_timeout(500)
        await gp.screenshot(path=str(OUT / '44c-gungsa-skills.png'))
        await ctxG.close()

        # 9-18) 물의 신화 8-2단계: 신규 직업 「창객」(1~5차) — 아직 직업 고르기 창에는 안 보이고(CLASS_ALL에만), 시험 훅 setClass로 만들어 본다
        ctxC = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        cp = await ctxC.new_page()
        watch(cp, errors, '8-2단계 ')
        await fresh(cp)
        await signup(cp, 'changtest', 'abcd', '창잡이')
        sea3c = json.loads((ROOT / 'tools' / 'beta_saves' / '70_musa_sea3_end.json').read_text(encoding='utf-8'))['save']   # 4부 끝 무사(이 대목만 따로 돌려도 되게 여기서 읽는다)
        c1 = await cp.evaluate(r"""(arg) => { const [save] = arg; const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true; G.PAT.off = true; G.wipeOff = true;
  const run = (sec, f) => { for (let i = 0; i < sec * 20; i++){ G.update(0.05); G.addTime(50); if (f && f(i)) break; } };
  // 직업 고르기에 보인다(여섯 직업). [직업 바꾸기]에서는 그 직업 캐릭터를 만든 적이 없는 계정이면 잠긴 모양 — 눌러도 골라지지 않고 까닭을 알려 준다
  out.order = [G.CLASS_ORDER.includes('changgaek'), G.CLASS_ALL.includes('changgaek'), G.CLASS_ORDER.length];
  G.clsChgOpen(); out.cards = [document.querySelectorAll('.ccard').length, document.querySelectorAll('.ccard[data-c="changgaek"]').length, document.querySelectorAll('.ccard.locked').length, G.clsOpened('changgaek'), G.clsOpened('musa'), G.clsChgDo('changgaek') === null];
  document.querySelector('.ccard[data-c="changgaek"]').click(); { const h = document.querySelector('#clsHint'); out.lockHint = [h.classList.contains('on'), /만든 뒤/.test(h.textContent), document.querySelector('.ccard[data-c="changgaek"]').getAttribute('aria-pressed'), S.cls]; }
  G.hideModal(); G.clsOpenAll = true; G.clsChgOpen(); out.cardsOpen = document.querySelectorAll('.ccard.locked').length; G.hideModal(); G.clsOpenAll = null;
  // 4부 끝 무사 저장에서 직업만 창객으로: 기술 13칸이 모두 나간다(반자동 = 기술은 모두 손으로)
  Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '창잡이'; G.setClass('changgaek'); S.mode = 'semi'; S.skManual = {}; S.inv.mana = 9999; G.refreshStats();
  out.stat = [G.CLASSES.changgaek.range, G.heroRange()];
  const cast = {};
  const job0 = S.job;
  for (const set of [[0, 1, 2, 3, 4, 5, 6, 7], [5, 6, 7, 8, 9, 10, 11, 12], [8, 9, 10, 11, 12, 13, 14, 0]]){
    if (set.includes(13)){ S.job = 6; G.unlockSkills(); G.refreshStats(); }   // 6차 기술 둘(13·14번 칸)은 6차 전직 뒤에만 열린다
    S.skSet = set.slice(); S.skSetMan = true; S.skOff = G.SKILLS.map((_, i) => i).filter(i => !set.includes(i));
    G.bench(8, false, t => { const k = Math.round(t / 0.05); if (k >= 12 && k % 6 === 0){ const i = set[(k - 12) / 6]; if (i != null && !cast[i]){ G.hero.mp = 999; cast[i] = G.castNow(i); } } });
  }
  S.job = job0; G.refreshStats();
  out.cast = G.SKILLS.map((_, i) => !!cast[i]); out.names = G.CLASSES.changgaek.skills.length;
  out.desc = G.SKILLS.map((_, i) => { const d = G.skillDesc(i, 5), g = G.skillGain(i, 5); return typeof d === 'string' && d.length > 8 && !/undefined|NaN/.test(d) && g && isFinite(g.g); });
  // 간격: 두 칸 넘게 떨어진 적 +40% · 붙은 적 -20% · 「표사의 기합」 동안 +60%/깎이지 않음 · 펫·넋(기본 공격·기술이 아닌 것)과 다른 직업은 그대로
  S.skSet = []; const gp = {};
  G.bench(0.2, false, t => { const k = Math.round(t / 0.05), m = G.mobs[0], H = G.hero; if (k !== 1) return;
    gp.near = G.gapMul(m, true); const tx0 = m.tx; m.tx = m.fx = H.tx + 2; gp.far = G.gapMul(m, true); H.buffT = 5; gp.roarFar = G.gapMul(m, true); m.tx = m.fx = tx0; gp.roarNear = G.gapMul(m, true); H.buffT = 0; gp.off = G.gapMul(m, false);
    S.cls = 'musa'; gp.musa = G.gapMul(m, true); S.cls = 'changgaek'; });
  out.gap = [gp.near, gp.far, gp.roarFar, gp.roarNear, gp.off, gp.musa].map(v => Math.round(v * 100));
  // 되찌르기: 붙어서 때린 보스를 한 칸 밀어내고(잠깐 비틀), 보스는 다시 걸어와 붙는다
  const rp = {far:0, back:0};
  G.bench(6, false, t => { const m = G.mobs[0], H = G.hero, d = Math.abs(m.tx - H.tx) + Math.abs(m.ty - H.ty); if (d >= 2 && !rp.far){ rp.far = t + 0.05; rp.cd = H.ripCd > 0; rp.stun = m.stunT > 0; } if (rp.far && d === 1 && !rp.back) rp.back = t; });
  out.rip = [rp.far > 0 && rp.far < 1.5, !!rp.cd, !!rp.stun, rp.back > rp.far];
  // 한 점 꿰기(11-19): 보스 한 대상을 이어 찌르면 점이 쌓이고, 가득 뒤 다음 한 번이 터지며 풀린다 · 대상을 바꾸면·시간이 지나면·쓰러지면 풀린다 · 몹·다른 직업엔 없음
  S.skSet = []; const ptr = {};
  G.bench(0.2, false, t => { const k = Math.round(t / 0.05), m = G.mobs[0], H = G.hero; if (k !== 1) return;
    const PT = G.PT; H.pt = 0; H.ptFull = false; H.ptTg = null; const rs = [];
    for (let i = 0; i < PT.max + 1; i++){ H.ptGap = 0; const r = G.ptStep(m); rs.push([H.pt, H.ptFull, r.burst, Math.round(r.cd * 100)]); }
    ptr.seq = rs.map(x => x.join(':')).join(' ');
    H.ptGap = 0; G.ptStep(m); H.ptGap = 0; ptr.sw = (G.ptStep({boss:true, dead:false}), H.pt);
    H.pt = 3; H.ptTg = m; H.ptT = 0.02; G.updatePt(0.05); ptr.hold = H.pt;
    H.pt = 3; H.ptTg = m; H.ptT = 3; H.dead = true; G.updatePt(0.05); H.dead = false; ptr.dead = H.pt;
    H.pt = 0; H.ptTg = null; m.boss = false; m.raid = false; G.hit(m, 1, 'basic'); ptr.mob = H.pt; m.boss = true;
    const cls0 = S.cls; S.cls = 'musa'; G.hit(m, 1, 'basic'); ptr.musa = H.pt; S.cls = cls0;
    H.pt = 0; H.ptFull = false; H.ptTg = null; G.noPt = true; ptr.off = G.ptStep(m); G.noPt = false;
    H.pt = 0; H.ptFull = false; H.ptTg = null; });
  out.pt = ptr;
  // 길동무(파티 버프): 공격·걷는 속도, 파도 타기(5차): 창끝 거리 +1칸
  S.skSet = [10, 12]; const st0 = G.heroStep();
  G.bench(1, false, t => { if (Math.round(t / 0.05) === 4){ G.hero.mp = 999; G.castNow(10); } if (Math.round(t / 0.05) === 8){ G.hero.mp = 999; G.castNow(12); } if (Math.round(t / 0.05) === 12) out.wave = [G.heroRange(), G.hero.waveT > 0, G.pbDesc('changgaek', 1).includes('걷는 속도'), G.heroStep() < st0]; });
  // 전직 1~5차: 스승과 겨뤄 이기면 전직(망토·기술)
  S.mode = 'auto'; S.job = 0; S.av.cape = ''; for (const k of ['jobA', 'jobB', 'jobC', 'jobD', 'jobE', 'jobF']) S.skills[k] = 0; G.refreshStats();
  const jobs = [];
  for (let tier = 1; tier <= 5; tier++){
    const ready = tier === 2 ? true : G.jobReady(tier), names = [], types = [];
    const st = G.startJobTrial(tier, tier === 2 ? 1 : 0);
    run(60, () => { const R = G.raid; if (R){ if (!names.includes(R.info.bossName)){ names.push(R.info.bossName); types.push(R.info.type); } const B = R.boss; if (B && !B.dead && B.spawnT <= 0 && B.hp > 1) B.hp = 1; } return S.job >= tier && !G.raid; });
    jobs.push({ready, st, names, types, job:S.job, name:G.jobName(), cape:S.av.cape, own:!!S.av.own['j_changgaek_' + tier], sprite:types.every(t => String(G.bossPortrait(t, '#888888')).startsWith('data:image'))});
  }
  out.jobs = jobs; out.jobSk = ['jobA', 'jobB', 'jobC', 'jobD', 'jobE', 'jobF'].map(k => S.skills[k] >= 1); out.mpMax = G.mpMax ? G.mpMax() : 0;
  // 초각성기(이름) · 초각성기 2 「바다 꿰는 창」: 8초 동안 보스가 받는 피해 +30% · 레이드 보스는 밀리지 않는다
  G.aw2Force = true; S.aw2 = Object.assign(S.aw2 || {}, {got:true, tut:true, man:false});
  S.raid.tk = 3; G.startRaid(0); run(1); { const R = G.raid, B = R.boss, A = R.awk2; B.hp = B.maxHp = 1e300;
    out.awk = [G.CLASSES.changgaek.awaken, G.CLASSES.changgaek.awaken4, !!R.awk]; if (R.awk && !R.awk.used){ G.castAwaken(); out.awkUsed = R.awk.used; }
    out.rpRaid = [G.gapPush(B, true), G.aw2Pierce(B)];
    if (A){ A.g = 100; A.hand = 0; out.aw2 = [G.castAwaken2(true), A.pierceT > 0, Math.round(G.aw2Pierce(B) * 100), G.AW2_SK.changgaek.name]; } else out.aw2 = ['no awk2'];
    G.raidEnd(false); run(2); }
  G.aw2Force = false;
  // 저장했다가 다시 불러와도 창객 그대로
  const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.cls, re.job, re.av.cape];
  G.PAT.off = false; G.wipeOff = false; G.hideModal();
  return out; }""", [sea3c])
        check(c1['order'] == [True, True, 7] and c1['cards'] == [7, 1, 3, False, True, True] and c1['lockHint'] == [True, True, 'false', 'musa'] and c1['cardsOpen'] == 0,
              f"창객: 직업 목록에 보이고(여섯 직업), [직업 바꾸기]에서는 그 직업을 만든 적이 없는 계정이면 잠겨 있다(눌러도 안 골라지고 까닭 안내) {c1['order']} {c1['cards']} {c1['lockHint']} {c1['cardsOpen']}")
        check(all(c1['cast']) and all(c1['desc']) and c1['names'] == 15 and c1['stat'] == [2, 2],
              f"창객: 기술 15칸이 모두 나가고 설명·레벨 미리보기가 나온다 · 사거리 2칸 {c1['cast']} {c1['desc']} {c1['stat']}")
        check(c1['gap'] == [80, 140, 160, 100, 100, 100], f"창객 「간격」: 붙은 적 -20% · 두 칸 밖 +40% · 「표사의 기합」 동안 +60%·붙어도 안 깎임 · 기본 공격·기술이 아닌 것과 다른 직업은 그대로 {c1['gap']}")
        check(c1['rip'] == [True, True, True, True], f"창객 「되찌르기」: 맞은 직후 되찔러 붙은 보스를 한 칸 밀어내고(잠깐 비틀) 보스는 다시 걸어온다 {c1['rip']}")
        check(c1['pt']['seq'] == '1:false:false:100 2:false:false:103 3:false:false:105 4:false:false:108 5:true:false:110 0:false:true:113' and c1['pt']['sw'] == 1 and c1['pt']['hold'] == 0 and c1['pt']['dead'] == 0 and c1['pt']['mob'] == 0 and c1['pt']['musa'] == 0 and c1['pt']['off'] is None, f"창객 「한 점 꿰기」: 점이 한 점씩 쌓여(치명타 피해 최대 +13%) 다섯이면 가득 → 다음 한 번이 터지며 풀림 · 대상을 바꾸면 1부터 · 3초 못 찌르거나 쓰러지면 풀림 · 몬스터(보스 아님)·무사·끄면 없음 {c1['pt']}")
        check(c1['wave'] == [3, True, True, True], f"창객: 파도 타기(5차)가 창끝 거리를 한 칸 늘리고, 길동무(파티 버프)가 걷는 속도를 올린다 {c1['wave']}")
        cj = c1['jobs']
        check([j['names'] for j in cj] == [['늙은 표두'], ['강림도령'], ['벤케이'], ['늙은 표두', '강림도령', '벤케이'], ['용궁의 창 장수']] and all(j['st'] and j['ready'] and j['own'] and j['sprite'] for j in cj)
              and [j['job'] for j in cj] == [1, 2, 3, 4, 5] and [j['name'] for j in cj] == ['표사', '풍운객', '천창', '화첨객', '파랑창'] and cj[4]['cape'] == 'j_changgaek_5' and all(c1['jobSk']) and c1['mpMax'] == 120,
              f"창객 전직 1~5차: 스승(늙은 표두·강림도령·벤케이·세 스승·용궁의 창 장수)과 겨뤄 이기면 전직·망토·기술 {[(j['names'], j['name'], j['cape']) for j in cj]} {c1['jobSk']}")
        check(c1['awk'] == ['만부부당', '화첨 난무', True] and c1.get('awkUsed') and c1['aw2'] == [True, True, 130, '바다 꿰는 창'] and c1['rpRaid'] == [False, 1],
              f"창객: 초각성기(만부부당 → 화첨 난무)·초각성기 2 「바다 꿰는 창」(8초 동안 보스가 받는 피해 +30%) · 레이드 보스는 밀리지 않는다 {c1['awk']} {c1['aw2']} {c1['rpRaid']}")
        check(c1['re'] == ['changgaek', 5, 'j_changgaek_5'], f"창객: 저장했다가 다시 불러와도 직업·전직·망토 그대로 {c1['re']}")
        c2 = await cp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, skip = () => { const b = document.querySelector('#cutSkip'); if (G.cut && b) b.click(); };
          const q = G.MAIN_Q.find(q => q.c && q.c[1] === 'nezha,hero' && q.c[2] === 'fire');
          const lines = c => { S.cls = c; G.playCut([q.c]); const n = G.cut ? G.cut.lines.length : -1; skip(); return n; };
          out.nz = [lines('musa'), lines('changgaek'), lines('gungsa')];
          const shots = c => { S.cls = c; G.playCut(G.CH_OPEN[36]); const n = G.cut ? G.cut.shots.length : 0; skip(); return n; };
          out.home = [shots('musa'), shots('changgaek')]; S.cls = 'changgaek'; out.end = !G.cut;
          return out; }""")
        check(c2['nz'] == [2, 4, 2] and c2['home'] == [1, 2] and c2['end'], f"창객만 보는 대사·연출: 38장 나타의 「너도 창잡이구나」 두 줄 · 곤륜 36장 「고향에 돌아온」 한 컷(다른 직업에게는 안 나옴) {c2}")
        csheet = await cp.evaluate(r"""() => { const G = window.__game, S = G.S, Z = 3, W = 64 * Z;
  const cv = document.createElement('canvas'); cv.width = W * 6; cv.height = W * 5; const g = cv.getContext('2d'); g.imageSmoothingEnabled = false;
  g.fillStyle = '#5a7a5a'; g.fillRect(0, 0, cv.width, cv.height);
  const look = {outfit:'auto', hair:'#241c26', hat:'class', skin:0};
  for (let j = 0; j <= 5; j++){
    const ex = {job:j, capeC:j ? G.JOBS.changgaek[j - 1].capeC : ''}, gr = Math.min(4, j);
    [['right', 0], ['right', 3], ['up', 0], ['down', 1]].forEach(([d, f], r) => { const sp = G.personSprite('changgaek', look, gr, gr, d, f, false, ex); g.drawImage(sp, j * W, r * W, W, W); });
  }
  ['m_changgaek', 'm3_changgaek', 'm5_changgaek'].forEach((t, i) => { for (const f of [0, 1]){ const sp = G.mobSprite(t, '', f, true); g.drawImage(sp, (i * 2 + f) * W, 4 * W, W, W); } });
  return cv.toDataURL(); }""")
        (OUT / '45-changgaek-sheet.png').write_bytes(base64.b64decode(csheet.split(',')[1]))   # 전직 0~5차 × (앞·찌르기·뒤·걷기) + 스승 셋(늙은 표두·벤케이·용궁의 창 장수)
        await cp.evaluate("() => { const G = window.__game, S = G.S; G.hideModal(); G.closePage && G.closePage(); S.mode = 'auto'; G.resetRuntime(); G.setStage(S.stage); G.startBoss(); }")
        await cp.wait_for_timeout(4000)
        await cp.screenshot(path=str(OUT / '45b-changgaek-fight.png'))
        await cp.evaluate("() => { const G = window.__game; if (G.raid) G.raidEnd(false); G.hideModal(); }")
        await tab(cp, 'skill')
        await cp.wait_for_timeout(500)
        await cp.screenshot(path=str(OUT / '45c-changgaek-skills.png'))
        await ctxC.close()

        # 9-24) 권사(2026-11-19): 맨손 무술 직업 — 만들기(남/여) · 사냥 · 기술 15칸 · 전직 두 갈래(주먹/발) · 맞받아치기·두 번 차기 · 저장·직업 바꾸기
        ctxW = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        wp = await ctxW.new_page()
        watch(wp, errors, '권사 ')
        await fresh(wp)
        await signup(wp, 'gwontest', 'abcd', '권사용사', cls='gwon')
        w1 = await wp.evaluate(r"""(arg) => { const [save] = arg; const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true; G.PAT.off = true; G.wipeOff = true;
  const run = (sec, f) => { for (let i = 0; i < sec * 20; i++){ G.update(0.05); G.addTime(50); if (f && f(i)) break; } };
  out.cls = [S.cls, G.CLASS_ORDER.length, G.CLASS_ORDER[6], G.CLASSES.gwon.skills.length, S.gwonBr, G.gwonBr()];
  // 사냥: 처음 캐릭터로 1분 — 몹을 잡는다(마을 어귀)
  const k0 = S.kills; run(60); out.kills = S.kills - k0 > 3 || S.stage > 1;
  // 꾸미기: 권사만 남/여 칸이 보이고, 고르면 그림이 바뀌고 저장된다. 다른 직업 그림은 그대로
  G.openLookEditor(); { const row = document.querySelector('#lk-sexrow'); out.sexRow = [!!row, !!row && !row.hidden]; const i0 = document.querySelector('#lk-img').src;
    document.querySelector('.lookwrap [data-sex="f"]').click(); out.sexImg = i0 !== document.querySelector('#lk-img').src; document.querySelector('#modal-btn-1').click(); }
  out.sexSaved = S.look.sex;
  const spM = () => G.heroSprite('musa', 'right', 0).toDataURL(), spG = () => G.heroSprite('gwon', 'right', 0).toDataURL();
  const gf = spG(); delete S.look.sex; const gm = spG(); S.look.sex = 'f';
  const m1 = spM(); delete S.look.sex; const m0 = spM();
  out.sprite = [gf !== gm, m1 !== m0];   // 남·여 모습(p2-face)은 모든 직업에 적용 → 무사도 그림이 달라짐
  G.setClass('musa'); G.openLookEditor(); out.musaRow = [document.querySelector('#lk-sexrow') ? document.querySelector('#lk-sexrow').hidden : null]; G.hideModal(); G.setClass('gwon');
  // 예전 저장(무사)은 갈래 0으로
  const old = G.mergeState(JSON.parse(JSON.stringify(save))); out.old = [old.gwonBr, old.cls];
  const bad = G.mergeState(Object.assign(JSON.parse(JSON.stringify(save)), {gwonBr:7})); out.bad = bad.gwonBr;
  out.branch = {};
  for (const br of [1, 2]){
    Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '권사용사'; G.setClass('gwon'); S.gwonBr = br; S.job = 6; S.mode = 'semi'; S.skManual = {}; S.inv.mana = 9999; G.unlockSkills(); G.refreshStats();
    const B = {names:G.CLASSES.gwon.skills.slice(6, 8), range:G.heroRange(), br:G.gwonBr()};
    const cast = {};
    for (const set of [[0, 1, 2, 3, 4, 5, 6, 7], [5, 6, 7, 8, 9, 10, 11, 12], [8, 9, 10, 11, 12, 13, 14, 0]]){
      S.skSet = set.slice(); S.skSetMan = true; S.skOff = G.SKILLS.map((_, i) => i).filter(i => !set.includes(i));
      G.bench(8, false, t => { const k = Math.round(t / 0.05); if (k >= 12 && k % 6 === 0){ const i = set[(k - 12) / 6]; if (i != null && !cast[i]){ G.hero.mp = 999; cast[i] = G.castNow(i); } } });
    }
    B.cast = G.SKILLS.map((_, i) => !!cast[i]);
    B.desc = G.SKILLS.map((_, i) => { const d = G.skillDesc(i, 5), g = G.skillGain(i, 5); return typeof d === 'string' && d.length > 8 && !/undefined|NaN/.test(d) && g && isFinite(g.g); });
    // 전직 1~5차(고른 길의 이름·스승·망토)
    S.mode = 'auto'; S.job = 0; S.av.cape = ''; for (const k of ['jobA', 'jobB', 'jobC', 'jobD', 'jobE', 'jobF']) S.skills[k] = 0; S.gwonBr = br; G.refreshStats();
    const jobs = [];
    for (let tier = 1; tier <= 5; tier++){
      const names = [], types = [];
      const st = G.startJobTrial(tier, tier === 2 ? 1 : 0);
      run(60, () => { const R = G.raid; if (R){ if (!names.includes(R.info.bossName)){ names.push(R.info.bossName); types.push(R.info.type); } const Bs = R.boss; if (Bs && !Bs.dead && Bs.spawnT <= 0 && Bs.hp > 1) Bs.hp = 1; } return S.job >= tier && !G.raid; });
      jobs.push({st, names, name:G.jobName(), job:S.job, cape:S.av.cape, sprite:types.every(t => String(G.bossPortrait(t, '#888888')).startsWith('data:image'))});
    }
    B.jobs = jobs; B.after = [S.gwonBr, G.gwonBr()];
    // 저장했다가 다시 불러와도 그대로(남/여도)
    S.look.sex = 'f'; const re = G.mergeState(JSON.parse(JSON.stringify(S))); B.re = [re.cls, re.job, re.gwonBr, re.look.sex]; delete S.look.sex;
    out.branch[br] = B;
  }
  // 주먹: 맞는 순간 되받아치기 + 기세(최대 5), 마무리 일격은 세 번째마다
  Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); G.setClass('gwon'); S.gwonBr = 1; S.job = 1; S.mode = 'auto'; G.refreshStats();
  const ft = {};
  G.bench(3, false, t => { const k = Math.round(t / 0.05), H = G.hero, m = G.mobs.find(x => !x.dead); if (!m) return; m.spawnT = 0;
    if (k === 1){ G.ST.crit = -10; H.atkT = 999; m.hp = m.maxHp = 1e9; H.cntCd = 0; H.ki = 0; H.kiT = 0; const h0 = m.hp; H.shield = 0; G.damageHero(1); ft.c1 = [H.ki, H.cntCd > 0, m.hp < h0, G.kiMul() > 1]; H.shield = 0; G.damageHero(1); ft.c2 = H.ki; }
    if (k === 30){ H.cntCd = 0; H.shield = 0; G.damageHero(1); ft.c3 = H.ki; for (let z = 0; z < 8; z++){ H.cntCd = 0; H.shield = 0; G.damageHero(1); } ft.cmax = H.ki; }
    if (k === 40){ H.gN = 0; G.fxList.length = 0; for (let z = 0; z < 3; z++) G.gwonAttack(m); ft.fin = G.fxList.filter(f => f.type === 'fist').map(f => !!f.big); } });
  out.fist = ft;
  // 발: 한 번에 두 번 차기(파란 파동 둘) · 움직인 직후 첫 공격은 「파고들기」 · 공격·걷는 속도 +
  Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); G.setClass('gwon'); S.gwonBr = 2; S.job = 1; S.mode = 'auto'; G.refreshStats(); S.skSet = [];
  const st1 = G.heroStep(); let ft2 = {};
  for (let tryN = 0; tryN < 4; tryN++){ ft2 = {};   // 시간 어긋남으로 가끔 어긋나서(드물게 수십 배) 네 번까지 다시 잼
  G.bench(4, false, t => { const H = G.hero, m = ft2.m && !ft2.m.dead ? ft2.m : (ft2.m = G.mobs.find(x => !x.dead)); if (!m) return; m.spawnT = 0; H.atkT = 999; G.ST.crit = -10; const HP = G.ST.atk * 1e7; m.maxHp = Math.max(m.maxHp, HP);
    const s = ft2.s | 0;
    if (s === 0){ m.hp = HP; G.fxList.length = 0; H.gN = 0; H.gMv = 0; G.gwonAttack(m); ft2.n0 = G.fxList.filter(f => f.type === 'kick').length; ft2.s = 1; ft2.t1 = t; }
    else if (s === 1 && t - ft2.t1 > 0.12){ ft2.n1 = G.fxList.filter(f => f.type === 'kick').length; ft2.s = 2; ft2.t1 = t; }
    else if (s === 2 && t - ft2.t1 > 0.3){ m.hp = HP; H.gMv = 0.8; H.gN = 0; G.gwonAttack(m); ft2.dash = [H.gMv === 0]; ft2.s = 3; ft2.t1 = t; }
    else if (s === 3 && t - ft2.t1 > 0.3){ ft2.d1 = HP - m.hp; m.hp = HP; H.gMv = 0; H.gN = 0; G.gwonAttack(m); ft2.s = 4; ft2.t1 = t; }
    else if (s === 4 && t - ft2.t1 > 0.3){ ft2.d0 = HP - m.hp; ft2.s = 5; } });
  if (ft2.d0 > 0 && ft2.d1 / ft2.d0 > 1.3 && ft2.n1 >= 2) break; }
  S.gwonBr = 1; const st0 = G.heroStep(); S.gwonBr = 2;
  out.foot = {n:[ft2.n0, ft2.n1], d:[ft2.d0, ft2.d1, ft2.m && ft2.m.type], dash:ft2.dash, ratio:ft2.d0 > 0 ? ft2.d1 / ft2.d0 : 0, spd:[G.footSpd() > 1, st1 < st0]};
  // 직업 바꾸기: 전직한 권사는 「권사」 길만 바꿀 수 있다(주먹 → 발)
  S.gwonBr = 1; S.job = 3; S.clsChg = null; const r1 = G.clsChgDo('gwon', 2); out.chg = [!!r1, S.gwonBr, S.cls, S.job];
  S.job = 0; S.clsChg = null; out.chg0 = G.clsChgDo('gwon', 2);   // 전직 전에는 같은 직업으로 안 바뀜
  G.PAT.off = false; G.wipeOff = false; G.hideModal();
  return out; }""", [sea3c])
        check(w1['cls'] == ['gwon', 7, 'gwon', 15, 0, 0] and w1['kills'], f"권사: 직업 목록에 보이고(일곱 직업) 새 캐릭터는 갈래 없음 · 기술 이름 15칸 · 사냥 {w1['cls']} {w1['kills']}")
        check(w1['sexRow'] == [True, True] and w1['sexImg'] and w1['sexSaved'] == 'f' and w1['sprite'] == [True, True] and w1['musaRow'] == [False],
              f"권사: 꾸미기에 남/여 칸(모든 직업에 보임) · 고르면 그림이 바뀌고 저장 · 다른 직업도 그림이 바뀜 {w1['sexRow']} {w1['sexImg']} {w1['sexSaved']} {w1['sprite']} {w1['musaRow']}")
        check(w1['old'] == [0, 'musa'] and w1['bad'] == 0, f"권사: 예전 저장은 갈래 0, 이상한 값도 0 {w1['old']} {w1['bad']}")
        for br, nm, jn, tn, cp, t1 in ((1, ['벽력 일권', '금강 쇠주먹'], ['맞주먹', '금강수', '천수권', '파천권', '해일권'], ['노미노 스쿠네', '용궁의 주먹 장수'], '주먹', '바위손'), (2, ['번개 곁차기', '풍신 비각'], ['곁발', '비각객', '풍신각', '비천각', '파랑각'], ['다이마노 게하야', '용궁의 발 장수'], '발', '바람발')):
            B = w1['branch'][str(br)]
            check(all(B['cast']) and all(B['desc']) and B['names'] == nm and B['range'] == 1 and B['br'] == br, f"권사({cp} 길): 기술 15칸이 모두 나가고 설명·미리보기가 나온다 · 전직 기술 이름 {B['names']} {B['cast']} {B['desc']}")
            J = B['jobs']
            check([j['name'] for j in J] == jn and [j['job'] for j in J] == [1, 2, 3, 4, 5] and all(j['st'] and j['sprite'] for j in J) and J[0]['names'] == [t1] and J[2]['names'] == [tn[0]] and J[4]['names'] == [tn[1]] and J[1]['names'] == ['강림도령']
                  and J[4]['cape'] == 'j_gwon_5' and B['after'] == [br, br] and B['re'] == ['gwon', 5, br, 'f'],
                  f"권사({cp} 길) 전직 1~5차: 이름·스승({t1}·강림도령·{tn[0]}·세 스승·{tn[1]})·망토, 저장하고 불러와도 그대로(남/여 포함) {[(j['names'], j['name']) for j in J]} {B['after']} {B['re']}")
        F = w1['fist']
        check(F['c1'] == [1, True, True, True] and F['c2'] == 1 and F['c3'] == 2 and F['cmax'] == 5 and F['fin'] == [False, False, True], f"권사 주먹 길: 맞으면 되받아치고(1초에 한 번) 기세가 쌓이고(최대 5) 세 번째 기본 공격은 마무리 일격 {F}")
        T = w1['foot']
        check(T['n'][0] == 1 and T['n'][1] >= 2 and T['dash'] == [True] and 1.3 < T['ratio'] and T['spd'] == [True, True], f"권사 발 길: 한 번에 두 번 차기 · 움직인 직후 첫 공격 파고들기(피해가 더 큼) · 공격·걷는 속도 {T}")
        check(w1['chg'] == [True, 2, 'gwon', 3] and w1['chg0'] is None, f"권사: 직업 바꾸기에서 전직한 권사가 「권사」를 다시 골라 길만 바꾼다(전직 단계 그대로), 전직 전에는 같은 직업으로 안 바뀐다 {w1['chg']} {w1['chg0']}")
        gsheet = await wp.evaluate(r"""() => { const G = window.__game, S = G.S, Z = 3, W = 64 * Z;
  const cv = document.createElement('canvas'); cv.width = W * 7; cv.height = W * 4; const g = cv.getContext('2d'); g.imageSmoothingEnabled = false;
  g.fillStyle = '#4a5a4e'; g.fillRect(0, 0, cv.width, cv.height);
  [['m', 1, 0], ['m', 1, 3], ['f', 1, 3], ['m', 2, 4], ['f', 2, 4], ['m', 0, 1], ['f', 0, 0]].forEach(([sx, br, f], i) => { [['right', f], ['up', f]].forEach(([d, ff], r) => { const sp = G.personSprite('gwon', {outfit:'auto', hair:'#241c26', hat:'class', skin:0, sex:sx}, 2, 2, d, ff, false, {gbr:br, job:br ? 1 : 0}); g.drawImage(sp, i * W, r * W, W, W); }); });
  ['m_gwon', 'm3_gwon', 'm5_gwon', 'm4_gwon'].forEach((t, i) => { for (const f of [0, 1]){ const sp = G.mobSprite(t, '', f, true); g.drawImage(sp, (i * 2 + f) * W * 7 / 8, 2 * W, W, W); } });
  ['kehaya', 'sukune', 'xingtian', 'kuafu', 'gwonjang1', 'gwonjang2', 'bhima'].forEach((k, i) => { const d = G.castSprite(k, 0, 'right'); g.drawImage(d.sp, i * W, 3 * W, W, W); });
  return cv.toDataURL(); }""")
        (OUT / '46-gwon-sheet.png').write_bytes(base64.b64decode(gsheet.split(',')[1]))   # 권사 모습(남/여 · 기본/주먹/발 · 서기/주먹/발차기 · 앞·뒤) + 스승·연출 인물
        await wp.evaluate("() => { const G = window.__game, S = G.S; G.hideModal(); G.closePage && G.closePage(); G.setClass('gwon'); S.gwonBr = 2; S.job = 1; S.mode = 'auto'; G.resetRuntime(); G.setStage(S.stage); }")
        await wp.wait_for_timeout(4000)
        await wp.screenshot(path=str(OUT / '46b-gwon-hunt.png'))
        await wp.evaluate("() => { const G = window.__game; G.hideModal(); G.buildTab('skill', true); }")
        await wp.wait_for_timeout(500)
        await wp.screenshot(path=str(OUT / '46c-gwon-skills.png'))
        # 9-24b) 권사 겹이야기: 권사일 때만 본편 글·연출이 바뀐다(번호·조건·보상은 본편 그대로), 다른 직업은 한 글자도 안 바뀜
        gst = await wp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
  out.cutBad = G.cutCheck(0).filter(x => x.startsWith('권사') && !x.includes('말한 사람 ') || x.includes('말한 사람 산길') || x.includes('말한 사람 바')).slice(0, 8);
  const N = G.MAIN_Q.length, keys = Object.keys(G.GWON_Q).map(Number);
  out.jobch = [3, 4, 5].map(n => { const q = G.MAIN_Q.find(x => x.k === 'job' && x.n === n); return G.JOBS.gwon[n - 1].ch < q.ch; });   // 전직 스승이 나오는 장이 그 전직 퀘스트 장보다 앞이어야(같으면 장을 마쳐야 하는데 퀘스트가 그 장 안에 있어 영영 못 함)
  out.n = [keys.length, keys.every(i => G.MAIN_Q[i] && G.MAIN_Q[i].t === G.GWON_Q[i].at)];
  // 다른 직업: 모든 퀘스트·여는 연출·프롤로그가 본편 그대로(같은 객체)
  const same = {};
  for (const c of ['musa', 'jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek']){ S.cls = c; let ok = true;
    for (let i = 0; i < N; i++) if (G.storyQ(i) !== G.MAIN_Q[i]) ok = false;
    for (const ch of [26, 35, 46]) if (G.chOpen(ch) !== G.CH_OPEN[ch]) ok = false;
    if (G.prologue() !== G.PROLOGUE) ok = false; same[c] = ok; }
  out.same = same;
  // 권사: 글이 바뀌고 번호·조건·보상은 그대로
  S.cls = 'gwon'; S.gwonBr = 1; let diff = 0, keep = true;
  for (let i = 0; i < N; i++){ const q = G.storyQ(i), m = G.MAIN_Q[i]; if (q.s !== m.s || q.cs !== m.cs || q.c !== m.c) diff++; if (q.t !== m.t || q.k !== m.k || q.n !== m.n || q.gems !== m.gems || q.ch !== m.ch) keep = false; }
  out.gw = [diff > 60, keep, G.prologue() === G.GWON_PROLOGUE, G.chOpen(46).length === G.CH_OPEN[46].length + G.GWON_JOIN.length, G.chOpen(26) === G.GWON_OPEN[26]];
  // 갈래 표시: 주먹이면 'bal'만 있는 줄이 빠지고, 발이면 'ju'만 있는 줄이 빠지고, 길을 고르기 전이면 둘 다, 다른 직업이면 둘 다 빠짐
  const cnt = () => { let n = 0; for (const sh of G.GWON_JOIN) if (sh[4] && G.cutMine(sh[4])) n++; return n; };
  S.gwonBr = 1; const a = cnt(); S.gwonBr = 2; const b = cnt(); S.gwonBr = 0; const z = cnt(); S.cls = 'musa'; const m = cnt(); S.cls = 'gwon'; S.gwonBr = 1;
  out.br = [a, b, z, m];
  // 실제로 연출을 끝까지 넘겨 본다: 프롤로그·1차 전직 장·4부 합류·지난 이야기
  const play = (shots) => { G.quiet = false; const ok = G.playCut(shots, {}); let guard = 0; while (G.cut && guard++ < 400) G.__tap ? G.__tap() : G.cut.waitShot !== undefined && document.getElementById('cut').click(); G.quiet = true; return ok && !G.cut; };
  out.play = {};
  out.play.pro = play(G.prologue());
  S.gwonBr = 2; out.play.q17 = play(G.GWON_Q[17].cs || [G.GWON_Q[17].c]); out.play.join = play(G.chOpen(46));
  out.play.recap = play(G.GWON_RECAP);
  const q0 = G.storyQ(182); out.q182 = JSON.stringify(q0.cs[0][3]).includes('헤엄이라면 산골 개울');
  S.gwonBr = 1; S.job = 1; G.playCut && 0; return out; }""")
        check(not gst['cutBad'] and gst['n'][0] > 100 and gst['n'][1], f"권사 겹이야기: 모든 컷의 배경·인물·말한 사람이 게임에 있고, 번호·제목이 본편과 맞다 {gst['cutBad']} {gst['n']}")
        check(all(gst['jobch']) and all(gst['same'].values()) and gst['gw'] == [True, True, True, True, True] and gst['br'][0] > 0 and gst['br'][1] > 0 and gst['br'][3] == 0 and gst['br'][2] >= max(gst['br'][0], gst['br'][1]),
              f"다른 직업은 본편 이야기 그대로, 권사는 글·연출만 바뀌고 길(주먹/발)에 따라 대사가 갈린다 {gst['same']} {gst['gw']} {gst['br']}")
        check(all(gst['play'].values()) and gst['q182'], f"권사 연출(프롤로그·1차 전직·4부 합류·지난 이야기)이 오류 없이 끝까지 나오고 4부 첫 퀘스트에 권사 한 줄이 낀다 {gst['play']} {gst['q182']}")
        await wp.evaluate("() => { const G = window.__game; G.quiet = false; G.playCut(G.GWON_JOIN, {}); }")
        await wp.wait_for_timeout(1800)
        await wp.screenshot(path=str(OUT / '46d-gwon-story.png'))
        await wp.evaluate("() => { const G = window.__game; let g = 0; while (G.cut && g++ < 200) document.getElementById('cut').click(); G.quiet = true; }")
        # 권사 이야기 새 인물 7명(산길 노인·바위손·바람발·스쿠네·게하야·형천·과보): 서로 다른 그림인지 + 연출 두 컷 캡처
        gart = await wp.evaluate("""() => { const G = window.__game, ks = ['gw_noin', 'gw_bawi', 'gw_baram', 'gw_sukune', 'gw_kehaya', 'gw_xingtian', 'gw_kuafu'];
          const urls = ks.map(k => { const c = G.castSprite(k, 0, 'right'); return c && c.sp ? c.sp.toDataURL() : ''; });
          return {n:new Set(urls).size, ok:urls.every(u => u.length > 500)}; }""")
        check(gart['n'] == 7 and gart['ok'], f"권사 새 인물 7명이 서로 다른 그림으로 그려진다 {gart}")
        for nm, shot in (('gw_noin,gw_bawi,gw_baram,gw_sukune,gw_kehaya', '46e-gwon-cast-a.png'), ('gw_xingtian,hero,gw_kuafu', '46e-gwon-cast-b.png')):
            await wp.evaluate("([cs]) => { const G = window.__game; G.quiet = false; G.playCut([['kunlunmt', cs, '', [['', '권사 이야기의 새 인물들']]]], {}); }", [nm])
            await wp.wait_for_timeout(1500)
            await wp.screenshot(path=str(OUT / shot))
            await wp.evaluate("() => { const G = window.__game; let g = 0; while (G.cut && g++ < 200) document.getElementById('cut').click(); G.quiet = true; }")
        # 9-24c) 6부 연출용 그림 ①: 직업 표시 '!gwon'(권사가 아닐 때만 보임) · 새 연출 배경 열 · 새 인물 여덟(+우막쇠 변형 셋) · 새 말한 사람 표. 기존 표시('gwon'·'ju'·'bal'·직업 키)는 그대로
        p6 = await wp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, cls0 = S.cls, br0 = S.gwonBr; G.quiet = true;
  // ① cutMine: 줄(셋째 칸)·컷(다섯째 칸)에 '!gwon'을 적으면 권사에게만 숨고, 다른 직업(과 직업 키 없음)에게는 그대로 보인다
  const m = {}; for (const c of ['musa', 'sulsa', 'gwon']){ S.cls = c; S.gwonBr = 1; m[c] = [G.cutMine('!gwon'), G.cutMine('gwon'), G.cutMine('ju'), G.cutMine('bal'), G.cutMine(undefined), G.cutMine('musa'), G.cutMine('sulsa')]; }
  S.cls = 'gwon'; S.gwonBr = 0; m.gwon0 = [G.cutMine('!gwon'), G.cutMine('gwon'), G.cutMine('ju'), G.cutMine('bal')]; out.cm = m;
  // ② 실제 연출: 대사 줄과 컷 둘 다 걸러지는지(권사는 'gwon' 줄만 · 그 밖에는 '!gwon' 줄만, 컷 하나는 권사에게만 빠짐)
  const lines = [['나', '권사 아님', '!gwon'], ['나', '권사만', 'gwon'], ['나', '모두']], shots = [['village', 'hero', '', lines, '!gwon'], ['village', 'hero', '', lines]];
  const play = c => { S.cls = c; S.gwonBr = 1; G.quiet = false; const ok = G.playCut(shots, {}); const r = {ok, n:G.cut ? G.cut.shots.length : 0, lines:G.cut ? G.cut.lines.map(l => l[1]).join('|') : ''}; let g = 0; while (G.cut && g++ < 200) document.getElementById('cut').click(); G.quiet = true; return r; };
  out.play = {musa:play('musa'), gwon:play('gwon')};
  S.cls = cls0; S.gwonBr = br0;
  // ③ 새 연출 배경: 그려지고(바탕 단색 #101420이 아님) 서로 달라야 한다
  const BG = ['gogae', 'jumak', 'jumak_n', 'gwanamun', 'seongmun', 'seongbyeok', 'bonghwa', 'gunjeok', 'yeodan', 'yeodan_sun'], bgs = {}, urls = new Set();
  for (const k of BG){ const c = G.cutBg(k), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data, set = new Set(); let same = 0;
    for (let i = 0; i < d.length; i += 4){ if (d[i] === 16 && d[i + 1] === 20 && d[i + 2] === 32) same++; set.add((d[i] << 16) | (d[i + 1] << 8) | d[i + 2]); }
    bgs[k] = [c.width, c.height, set.size, same === d.length / 4]; urls.add(c.toDataURL()); }
  out.bgs = bgs; out.bgDistinct = urls.size; out.bgFallback = G.cutBg('no_such_bg_zz').toDataURL() === G.cutBg('no_such_bg_yy').toDataURL();
  // ④ 새 인물: 여덟 + 우막쇠 변형 다섯(손목 띠·펴진 손·도끼·띠+도끼·펴진 손+도끼) — 그려지고 모두 다른 그림이어야 한다
  const CS = ['makoe', 'makoe_band', 'makoe_open', 'makoe_axe', 'makoe_band_axe', 'makoe_open_axe', 'eopdong', 'eopdong_a', 'baekcho', 'boknam', 'yungam', 'seolmae', 'deokdol'], cu = new Set(); out.cast = {};
  for (const k of CS){ let sp = null; try { sp = G.castSprite(k, 0, 'right'); } catch (e){ out.cast[k] = e.message; continue; } out.cast[k] = sp && sp.sp ? sp.sp.width + 'x' + sp.sp.height : null; if (sp && sp.sp) cu.add(sp.sp.toDataURL()); }
  out.castDistinct = cu.size; out.castWalk = CS.every(k => { const a = G.castSprite(k, 1, 'right').sp.toDataURL(), b = G.castSprite(k, 2, 'right').sp.toDataURL(); return a.length > 500 && b.length > 500; });
  out.of = ['makoe_band', 'makoe_open', 'makoe_axe', 'makoe_band_axe', 'makoe_open_axe'].map(k => G.CAST[k].of);
  // ⑤ 새 말한 사람 표: 모두 그릴 수 있는 인물에 이어지고, 몬스터 그림도 모두 있다(손님·무주는 6부 그림 ②에서 그려 넣음)
  const NAMES = ['늙은이', '우막쇠', '솔방울', '그림자', '그림자 속 목소리', '업동', '백초 할미', '복남', '윤 현감', '강설매', '덕돌', '고갯마루 객귀 대장', '마른 자취', '손님', '성 안의 목소리', '성문 밖의 목소리', '녹슨 창잡이', '옛 동무의 넋', '불가사리', '창귀', '무주'];
  out.who = {}; out.whoNoArt = [];
  for (const n of NAMES){ const v = G.WHO[n]; out.who[n] = v || null; if (!v) continue; if (v.startsWith('m:')){ if (!G.MOB_HD[v.split(':')[1]]) out.whoNoArt.push(v.split(':')[1]); } else if (!G.CAST[v] && !G.GUARD[v.replace(/^g:/, '')]) out.whoNoArt.push('?' + v); }
  out.whoSame = [G.WHO['우막쇠'] === G.WHO['늙은이'], G.WHO['그림자'] === G.WHO['솔방울']];
  return out; }""")
        c6 = p6['cm']
        check(c6['musa'] == [True, False, False, False, True, True, False] and c6['sulsa'] == [True, False, False, False, True, False, True] and c6['gwon'] == [False, True, True, False, True, False, False] and c6['gwon0'] == [False, True, True, True],
              f"직업 표시 '!gwon': 권사가 아닌 직업에게만 보이고 권사에게는 숨는다 · 기존 'gwon'·'ju'·'bal'·직업 키·표시 없음은 그대로 {c6}")
        check(p6['play']['musa']['ok'] and p6['play']['gwon']['ok'] and p6['play']['musa']['n'] == 2 and p6['play']['gwon']['n'] == 1 and p6['play']['musa']['lines'] == '권사 아님|모두' and p6['play']['gwon']['lines'] == '권사만|모두',
              f"실제 연출에서 '!gwon' 대사 줄·컷이 걸러진다(권사 아닌 용사: 컷 2·「권사 아님|모두」 / 권사: 컷 1·「권사만|모두」) {p6['play']}")
        check(all(v[3] is False and v[2] > 40 and v[0] == 240 and v[1] == 160 for v in p6['bgs'].values()) and p6['bgDistinct'] == 10 and p6['bgFallback'],
              f"6부 새 연출 배경 열(+여단 햇빛판)이 모두 그려지고(단색 바탕이 아님·색 40가지 넘음) 서로 다른 그림이며, 없는 배경은 단색 바탕 그대로 {p6['bgs']} {p6['bgDistinct']}")
        check(all(v for v in p6['cast'].values()) and p6['castDistinct'] == 13 and p6['castWalk'] and p6['of'] == ['makoe'] * 5,
              f"6부 새 인물 여덟(+우막쇠 변형 다섯)이 모두 그려지고 서로 다른 그림이며 걷는 그림도 있다 {p6['cast']} {p6['castDistinct']} {p6['of']}")
        check(all(p6['who'].values()) and all(p6['whoSame']) and p6['whoNoArt'] == [],
              f"6부 말한 사람 표 21개가 모두 인물·몬스터 그림에 이어진다(손님·무주도 6부 그림 ②로 그려짐) {p6['whoNoArt']} {[k for k, v in p6['who'].items() if not v]}")
        await ctxW.close()

        # 9-19) 물의 신화 8단계: 새 직업으로 처음부터 — 캐릭터 만들기 창(여섯 직업)에서 궁사·창객을 골라 만들고 마을 어귀에서 사냥한다. 만든 계정은 그 직업을 연 것으로 친다
        for cls9, nm9, uid9 in (('gungsa', '새궁사', 'newgung'), ('changgaek', '새창객', 'newchang')):
            ctxN = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
            np_ = await ctxN.new_page()
            watch(np_, errors, f'8단계 새 캐릭터({cls9}) ')
            await fresh(np_)
            heroes = await np_.evaluate("() => { const im = [...document.querySelectorAll('#tHeroes img')], W = document.documentElement.clientWidth; return [im.length, im.every(i => { const r = i.getBoundingClientRect(); return r.width > 20 && r.left >= 0 && r.right <= W; })]; }")
            await np_.click('#lg-tab-signup')
            await np_.fill('#lg-id', uid9)
            await np_.fill('#lg-pw', 'abcd')
            await np_.fill('#lg-pw2', 'abcd')
            await np_.click('#modal-btn-0')
            await np_.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
            await create_char(np_, nm9, cls9, shot=f'46-{cls9}-create.png')
            await np_.wait_for_timeout(600)
            n1 = await np_.evaluate(r"""(c) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
              out.cls = [S.cls, S.name, S.level, G.jobName(), G.CLASSES[c].name];
              for (let i = 0; i < 60 * 20; i++){ G.update(0.05); G.addTime(50); }
              out.hunt = [S.rec.kills > 5, S.level > 1 || S.exp > 0, S.rec.kills, S.level];
              out.open = [G.clsOpened(c), G.clsOpened(c === 'gungsa' ? 'changgaek' : 'gungsa')];
              const c0 = S.cls; S.cls = 'musa'; out.openAfter = [G.clsOpened(c), G.clsOpened(c === 'gungsa' ? 'changgaek' : 'gungsa')]; S.cls = c0;
              G.quiet = false; return out; }""", cls9)
            check(heroes == [7, True] and n1['cls'][0] == cls9 and n1['cls'][1] == nm9 and n1['cls'][3] == n1['cls'][4] and all(n1['hunt'][:2]) and n1['open'] == [True, False] and n1['openAfter'] == [True, False],
                  f"새 직업 {n1['cls'][4]}: 첫 화면에 여섯 용사 · 캐릭터 만들기 창에서 골라 만들고 마을 어귀에서 사냥한다 · 만든 계정은 그 직업을 연 것으로(다른 새 직업은 아직) {heroes} {n1['cls']} {n1['hunt']} {n1['open']} {n1['openAfter']}")
            await np_.screenshot(path=str(OUT / f'46b-{cls9}-start.png'))
            await ctxN.close()

        # 9-20) 물의 신화 8-3단계: 「4부부터 시작」 — 조건(3부까지 마친 캐릭터)·횟수(계정 2번) → 지급 한 벌 → 지난 이야기 12컷 → 몸 풀기 넷(한 판마다 전직) → 갖추기 셋 → 동해 도착
        ctxJ = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        jq = await ctxJ.new_page()
        watch(jq, errors, '8-3단계 ')
        await fresh(jq)
        await jq.click('#lg-tab-signup')
        await jq.fill('#lg-id', 'jumper')
        await jq.fill('#lg-pw', 'abcd')
        await jq.fill('#lg-pw2', 'abcd')
        await jq.click('#modal-btn-0')
        await jq.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        await jq.click('#modal-btn-0')      # 새 캐릭터
        await jq.wait_for_selector('#cc-name')
        # 3부까지 마친 캐릭터가 없는 계정: 「4부부터」는 잠긴 모양, 눌러도 안 골라지고 까닭을 알려 준다
        await jq.click('#cc-start [data-st="jump"]')
        k0 = await jq.evaluate("() => { const G = window.__game, b = document.querySelector('#cc-start [data-st=\"jump\"]'); return [G.jumpCan().ok, b.classList.contains('locked'), b.getAttribute('aria-pressed'), /3부/.test(document.querySelector('#cc-start-hint').textContent)]; }")
        check(k0 == [False, True, 'false', True], f'4부부터 시작: 3부까지 마친 캐릭터가 없는 계정에서는 잠겨 있고 까닭을 알려 준다 {k0}')
        # 조건이 맞는 계정(시험 훅): 고르고 만들면 프롤로그 대신 지급 한 벌 + 「지난 이야기」
        await jq.evaluate("() => { window.__game.jumpForce = true; }")
        await jq.fill('#cc-name', '길손이')
        await jq.click('#cc-start [data-st="jump"]')
        await jq.click('#cc-changgaek')
        await jq.evaluate("() => document.querySelector('#cc-name').scrollIntoView({block:'start'})")
        await jq.screenshot(path=str(OUT / '47-jump-create.png'))
        k1 = await jq.evaluate("() => { const b = document.querySelector('#cc-start [data-st=\"jump\"]'); return [b.getAttribute('aria-pressed'), /레벨 500/.test(document.querySelector('#cc-start-hint').textContent), window.__game.jumpCan().left]; }")
        await jq.click('#modal-btn-1')      # 만들기
        await jq.wait_for_function('() => window.__game.session && window.__game.cut && window.__game.S.jump && window.__game.S.jump.kit', timeout=8000)
        k2 = await jq.evaluate(r"""() => { const G = window.__game, S = G.S;
          return {cut:[G.cut.opts.title, G.cut.shots.length], lv:S.level, w:S.world, job:S.job, cls:S.cls, eq:[S.equip.weapon, S.equip.armor], ref:[S.refine.weapon.lv, S.refine.weapon.t, S.refine.armor.lv], craft:[S.craft.w.t, S.craft.a.t, S.craft.n.t],
            acc:['ring', 'ear', 'brace'].map(k => S.acc[k].g), skin:Object.values(S.skin.eq).map(it => [it.c, it.g]).sort().join('|'), pet:S.pets.lv[G.JUMP.pet], myth:['sword', 'mirror', 'bell'].map(k => S.myth[k] > 0), kusa:S.myth.kusa,
            inv:[S.inv.potion, S.inv.whet], q:S.quest.main === G.PART3_END, av:S.av.char, boon:[G.jumpMul('atk'), G.jumpMul('hp')], left:G.jumpCan().left, step:S.jump.step, skLv:S.skills.spin, reb:S.reb.n, lvCap:S.level === G.JUMP.lv}; }""")
        check(k1[:2] == ['true', True] and k1[2] == 2 and k2['cut'] == ['지난 이야기', 12] and k2['lv'] == 500 and k2['w'] == 4 and k2['job'] == 0 and k2['cls'] == 'changgaek' and k2['eq'] == [16, 16] and k2['ref'] == [15, 2, 15] and k2['craft'] == [6, 6, 6]
              and k2['acc'] == [3, 3, 3] and k2['skin'] == '1,3|2,3|3,3|4,3|5,3' and k2['pet'] == 20 and all(k2['myth']) and k2['kusa'] == 0 and k2['inv'] == [100, 10] and k2['q'] and k2['av'] == 'c_gilson' and k2['boon'][0] > 1000 and k2['boon'][1] > 100 and k2['left'] == 1 and k2['skLv'] == 15 and k2['reb'] == 2,
              f"4부부터 시작: 만들면 프롤로그 대신 「지난 이야기」 12컷 · 지급 한 벌(Lv.500 · 전설 I · 재련 +15(2차 계승) · 비전 6단계 · 영웅 장신구·길손 치장 다섯 · 펫 Lv.20 · 1부 보물 셋 · 물약 100 · 길손의 가호) · 남은 횟수 2 → 1 {k1} {k2}")
        await jq.click('#cutSkip')
        await jq.wait_for_selector('#mTitle:has-text("몸 풀기 1/4")', timeout=5000)
        await jq.screenshot(path=str(OUT / '47b-jump-train.png'))
        await jq.click('#modal-btn-1')      # 시작
        await jq.wait_for_function('() => window.__game.raid && window.__game.raid.info.jump === 0', timeout=5000)
        await jq.wait_for_timeout(1500)
        await jq.screenshot(path=str(OUT / '47c-jump-fight.png'))
        k3 = await jq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.noJump = true;
          const run = (sec) => { for (let i = 0; i < sec * 20 && G.raid; i++){ G.update(0.05); G.addTime(50); } for (let i = 0; i < 60; i++){ G.update(0.05); G.addTime(50); } };
          out.f0 = [G.raid.info.bossName, G.raid.boss.atk]; run(60); out.a = [S.job, S.jump.step, !!G.raid, G.jobName(), G.skOpen(6)];
          G.jumpStep(); out.m2 = document.querySelector('#mTitle').textContent; G.hideModal(); G.jumpTrainDone(1); out.b = [S.job, S.jump.step, G.skOpen(7)];   // ② 건너뛰기
          G.jumpStep(); out.m3 = document.querySelector('#mTitle').textContent; out.soulBtns = document.querySelectorAll('#mBtns button').length; G.hideModal(); G.jumpPicked('soul', G.JUMP.souls[1]); out.c = [S.soul.eq[0], S.jump.step, Object.keys(S.soul.own).length];
          G.startJumpFight(2); out.f2 = [G.raid.info.bossName, !!G.raid.info.fit, G.raid.allies.length]; run(60); out.d = [S.job, S.jump.step, !!G.raid];
          G.startJumpFight(3); out.f3 = [G.raid.info.bossName, G.raid.allies.length, !!G.raid.info.wipe]; run(60); out.e = [S.job, S.jump.step, !!G.raid, G.jobName()];
          G.jumpStep(); out.m4 = document.querySelector('#mTitle').textContent; G.hideModal(); G.jumpPicked('guard', 'seongju'); out.g = [S.guard.on, S.guard.lv.seongju, S.jump.step];
          G.jumpStep(); out.m5 = document.querySelector('#mTitle').textContent; G.hideModal(); G.jumpPicked('mount', 'ox'); out.h = [S.mount.ride, Object.keys(S.mount.own).length, S.jump.step];
          G.mountCatchUp(); out.keep = [Object.keys(S.mount.own).length, Object.keys(S.soul.own).length, S.pets.lv.filter(v => v > 0).length];
          // 지급 장신구·길손 치장은 장터에 못 올린다
          G.bagAdd({t:'acc', k:'ring', g:S.acc.ring.g, p:S.acc.ring.p}, true); G.bagAdd({t:'acc', k:'ring', g:3, p:S.acc.ring.p + 7}, true); S.skin.inv.push({c:G.SK_JUMP[2].c, g:3, l:[['hp', 0.1]], id:999});   /* 길손 허리띠를 직접 만들어 넣는다(끼고 있던 허리띠는 몸 풀기 싸움에서 떨어진 더 좋은 치장으로 바뀌어 있을 수 있다) */
          { const src = G.mkSources(); out.mk = [src.filter(x => x.src.t === 'bag').length, src.filter(x => x.src.t === 'skin').length]; } S.bag = []; S.skin.inv = [];
          G.noJump = false; G.jumpStep(); out.i = [S.world, S.jump.step, S.stage, S.level, S.job, G.jumpBusy(), !!G.cut && G.cut.opts.title];
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.jump && re.jump.on, re.jump && re.jump.step, re.world];
          return out; }""")
        check(k3['f0'] == ['짚 허수아비', 0] and k3['a'] == [1, 3, False, '표사', True] and '몸 풀기 2/4' in k3['m2'] and k3['b'] == [2, 4, True] and '넋 구슬' in k3['m3'] and k3['soulBtns'] == 3 and k3['c'] == ['seolmun', 5, 1]
              and k3['f2'] == ['강림도령', True, 0] and k3['d'] == [3, 6, False] and k3['f3'] == ['벤케이', 3, True] and k3['e'] == [4, 7, False, '화첨객'],
              f"4부부터 시작: 몸 풀기 넷 — 허수아비 → 1차 스승 → (넋 고르기) → 강림도령 → 3차 스승과 4인 연습 레이드, 한 판마다(건너뛰어도) 전직이 한 단계씩 열린다 {k3['f0']} {k3['a']} {k3['b']} {k3['c']} {k3['f2']} {k3['d']} {k3['f3']} {k3['e']}")
        check('수호신' in k3['m4'] and k3['g'] == ['seongju', 10, 8] and '탈것' in k3['m5'] and k3['h'] == ['ox', 1, 9] and k3['keep'] == [1, 1, 1] and k3['mk'] == [1, 0]
              and k3['i'][:6] == [5, 10, 1, 500, 4, False] and k3['re'] == [True, 10, 5],
              f"4부부터 시작: 갖추기(수호신·탈것 고르기) → 동해 도착(46장) · 지난 이야기의 탈것·넋은 받지 않고 · 지급 장신구·길손 치장은 장터에 못 올림 · 저장해도 그대로 {k3['m4']} {k3['g']} {k3['h']} {k3['keep']} {k3['mk']} {k3['i']} {k3['re']}")
        await jq.wait_for_timeout(800)
        await jq.screenshot(path=str(OUT / '47d-jump-arrive.png'))
        await ctxJ.close()

        # 9-21) 물의 신화 9단계: 5부 천축 — 세계 8 「란카 길」(68~75장)·9 「젖의 바다」(76~82장)·10 「수미산」(83~90장): 건너기 셋·4차 계승·지역 아홉·레이드 아홉·68~90장 자동 진행·신화 보물 넷·별호·갈림길(야마의 물음)·이야기 판 옮기기
        ind = json.loads((ROOT / 'tools' / 'beta_saves' / '70_musa_sea3_end.json').read_text(encoding='utf-8'))['save']
        ctxI = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        ip = await ctxI.new_page()
        watch(ip, errors, '9단계 ')
        await fresh(ip)
        await signup(ip, 'indtest', 'abcd', '천축용사')
        i1 = await ip.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          // 이야기 판 옮기기: 4부까지의 판(8)에서 '끝없는 신화'를 하던 저장 → 68장 첫 퀘스트
          const o8 = JSON.parse(JSON.stringify(save)); o8.quest.sv = 8; o8.quest.main = G.PART4_END + 4; const m8 = G.mergeState(o8);
          out.mig = [m8.quest.main === G.PART4_END, m8.quest.sv, G.MAIN_Q[m8.quest.main].t, m8.world];
          Object.assign(S, m8); S.name = '천축용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld();
          // 건너기 전(4부 용사): 5부 것은 닫혀 있다
          const jw = G.MYTHS.find(m => m.k === 'jewel');
          out.pre = [G.indOpen(), document.body.classList.contains('india'), G.mythOk(jw), G.refineGen(), S.world];
          const atk0 = G.ST.atk, hp0 = G.ST.maxHp;
          out.w0 = S.world; out.ready = G.crossReady(); out.cross = G.doCross(); out.w = S.world; out.cap = G.levelCap(); out.stage = S.stage; out.lv = S.level; out.name = G.WORLD_NAME[S.world];
          out.tone = [document.body.classList.contains('india'), document.body.classList.contains('sea')];
          // 4차 계승: 다섯 칸 모두(효과는 그대로 굳히고 +15부터)
          out.inh0 = [G.inhPending(), G.inhList().filter(r => r.kind === 'refine').map(r => r.slot).join(',')];
          G.inhDo(); G.refreshStats();
          out.inh = [G.inhPending(), G.ALL_SLOTS.map(k => S.refine[k].t).join(''), G.ALL_SLOTS.map(k => S.refine[k].lv).join(','), G.ST.atk >= atk0 * 0.999, G.ST.maxHp >= hp0 * 0.999, G.refineGen()];
          out.cum = G.cumLv(); out.atk = isFinite(G.ST.atk) && G.ST.atk > 0 && isFinite(G.power(G.ST));
          out.regs = [8, 9, 10].map(w => G.SEAS[w].regions.map(r => r.name).join('·')); out.here = [1, 11, 21, 40].map(s => G.curRegion(s).name);
          out.raids = [8, 9, 10].map(w => [0, 1, 2].map(i => G.seaRaidInfo(w, i).label).join('·')); out.keys = [8, 9, 10].map(w => [0, 1, 2].map(i => G.seaRaidInfo(w, i).key).join(''));
          out.caps = G.LV_CAP.slice(8); out.wmax = G.WORLD_MAX; out.ready2 = G.crossReady(); out.pat = [G.patSea({}), G.breathOn({})];
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.world, re.best.s8, re.best.l8, re.quest.sv, re.quest.main === S.quest.main, re.inh.w, re.refine.helm.t];
          out.q = [G.questProg({k:'s10', n:5}).pop(), G.questProg({k:'l10', n:590}).pop(), G.questProg({k:'world', n:10}).pop()];
          return out; }""", ind)
        check(i1['mig'] == [True, 10, '천축으로', 7] and i1['pre'] == [False, False, False, 3, 7],
              f"이야기 판 옮기기: 4부 뒤 '끝없는 신화'를 하던 저장은 68장 첫 퀘스트 「천축으로」로, 건너기 전에는 5부 것이 닫혀 있다 {i1['mig']} {i1['pre']}")
        check(i1['w0'] == 7 and i1['ready'] and i1['cross'] and i1['w'] == 8 and i1['cap'] == 566 and i1['stage'] == 1 and i1['lv'] == 550 and i1['name'] == '란카 길' and i1['tone'] == [True, False] and not i1['ready2']
              and i1['re'][:6] == [8, 1, 550, 10, True, 8],
              f"5부 첫째: 깊은 바다 이야기를 마치면 란카 길로 건너가고(상한 566, 단계만 1부터), 화면 톤이 바뀌고, 다시 불러와도 그대로 {i1['w']} {i1['cap']} {i1['tone']} {i1['re']}")
        check(i1['inh0'] == [True, 'weapon,armor,helm,shoulder,boots'] and i1['inh'] == [False, '44444', '15,15,15,15,15', True, True, 4] and i1['re'][6] == 4,
              f"4차 계승: 란카 길에 들어서면 대장장이가 다섯 칸 모두를 계승하고(+15부터) 능력치는 줄지 않는다 {i1['inh0']} {i1['inh']}")
        # 2026-11-29 6부: 레벨 상한 표에 버들골 칸(633)이 더해져 slice(8)가 네 칸이 되었고, 세계 최대값(WORLD_MAX)은 10 → 11. 5부 세 칸([566, 583, 700])만 앞에서 비교
        # 2026-11-30 6부: 독뫼산성 칸(666)이 더해져 slice(8)가 다섯 칸, 세계 최대값은 11 → 12(앞 세 칸 비교는 그대로). 눈벌 칸(700)이 더해져 여섯 칸, 세계 최대값 12 → 13
        check(i1['cum'] == 850 and i1['atk'] and i1['regs'] == ['단다카 숲·원숭이 나라·란카 성', '마른 강·만다라 산·젖빛 바다', '야마의 길·사천왕 문·마라의 들'] and i1['here'] == ['단다카 숲', '원숭이 나라', '란카 성', '란카 성']
              and i1['raids'] == ['황금 사슴·잠자는 거인·열 머리 왕', '물을 가둔 뱀·둔갑한 아수라·해를 무는 머리', '사천왕의 문·마라의 군대·마라'] and i1['keys'] == ['r0r1r2', 'c0c1c2', 'u0u1u2'] and i1['caps'][:3] == [566, 583, 700] and i1['wmax'] == 13 and i1['pat'] == [False, False],
              f"5부 지역 아홉·레이드 아홉(키 r·c·u), 새 세계에서도 능력치가 멀쩡하고, 물살·숨은 바다에서만 {i1['regs']} {i1['raids']} {i1['cum']} {i1['pat']}")
        check('수미산' in i1['q'][0] and 'Lv.' in i1['q'][1] and '수미산으로 건너기' in i1['q'][2], f"두 자리 세계 번호(10)의 퀘스트 조건 글이 맞게 나온다 {i1['q']}")
        # RUN_IND(5·6부 땅 이야기 따라가기 JS)는 파일 위쪽(모듈 수준)으로 옮겼다 — 「6부 버들골」 묶음이 test_part.py로 따로도 돌 수 있게
        TITLES9 = "() => { const S = window.__game.S; return ['india', 'ind1', 'ind2', 'ind3', 'sea3', 'f_yamaA', 'f_yamaB'].filter(k => S.title.own[k]); }"
        SHOT_IND = "(s) => { const G = window.__game; G.closePage(); G.hideModal && G.hideModal(); G.setStage(s); for (let i = 0; i < 160; i++) G.update(0.05); }"
        i2 = await ip.evaluate(RUN_IND, 8)
        await ip.wait_for_timeout(700)
        i2['title'] = await ip.evaluate(TITLES9)
        check(not i2.get('stuck') and i2['q'] == i2['end'] and i2['chs'] == [68, 69, 70, 71, 72, 73, 74, 75] and i2['nextK'] == 'world' and i2['next'] == '젖의 바다로' and i2['lv'] == 566,
              f"68장부터 75장까지 이야기가 이어지고 다음은 76장 「젖의 바다로」(단계 보스·레이드를 실제로 싸움) {i2.get('stuck')} {i2['q']}/{i2['end']} {i2['chs']} 전직 {i2['job']}")
        check(i2['bosses'].get('4') == '바닷가의 락샤사' and i2['bosses'].get('10') == '라바나의 하늘 수레' and i2['bosses'].get('18') == '원숭이 왕 발리의 시험' and i2['bosses'].get('20') == '바다 괴물 심히카' and '수문장' in i2['bosses'].get('39', ''),
              f"란카 길 지역 보스와 이야기 속 보스(4단계 바닷가의 락샤사·18단계 발리의 시험), 9번째 단계는 수문장 {i2['bosses']}")
        check(all(i2['raid'].get(k, {}).get('start') and i2['raid'][k]['open'] and not i2['raid'][k]['early'] and i2['raid'][k]['first'] for k in ('r0', 'r1', 'r2')) and i2['raid']['r2']['boss'] == '열 머리 왕 라바나',
              f"란카 길 레이드 셋(황금 사슴·잠자는 거인·열 머리 왕)이 그 단계(1-8·3-10·4-7)에 닿으면 열린다 {i2['raid']}")
        check(i2['got'].get('pasa') == [68, 12] and 'india' in i2['title'] and 'ind1' in i2['title'] and 'sea3' in i2['title'],
              f"신화 보물 「파사석」은 68장 보상으로, 별호 「천축에 닿은 용사」·「등불을 밝힌 자」 {i2['got']} {i2['title']}")
        for nm, stg in (('48_란카길_단다카숲.png', 5), ('48b_란카길_원숭이나라.png', 15), ('48c_란카길_란카성.png', 25)):
            await ip.evaluate(SHOT_IND, stg)
            await ip.wait_for_timeout(500)
            await ip.screenshot(path=str(OUT / nm))
        i3 = await ip.evaluate(RUN_IND, 9)
        await ip.wait_for_timeout(700)
        i3['title'] = await ip.evaluate(TITLES9)
        check(not i3.get('stuck') and i3['crossed'] and i3['w'] == 9 and i3['cap'] == 583 and i3['regs'] == ['마른 강', '만다라 산', '젖빛 바다'] and i3['q'] == i3['end'] and i3['chs'] == [76, 77, 78, 79, 80, 81, 82] and i3['next'] == '수미산으로' and i3['lv'] == 583,
              f"5부 둘째: 젖의 바다로 건너가(상한 583) 76장부터 82장까지 이어지고 다음은 83장 「수미산으로」 {i3.get('stuck')} {i3['w']} {i3['q']}/{i3['end']} {i3['chs']}")
        check(i3['bosses'].get('10') == '기세 오른 아수라 장수' and i3['bosses'].get('20') == '밧줄을 당기는 아수라 대장' and i3['bosses'].get('26') == '독 할라할라의 방울' and i3['bosses'].get('31') == '보물을 노리는 아수라'
              and all(i3['raid'].get(k, {}).get('start') and i3['raid'][k]['open'] and not i3['raid'][k]['early'] and i3['raid'][k]['first'] for k in ('c0', 'c1', 'c2')),
              f"젖의 바다 지역 보스·이야기 속 보스(26단계 독 방울·31단계 아수라)와 레이드 셋(물을 가둔 뱀·둔갑한 아수라·해를 무는 머리) {i3['bosses']} {i3['raid']}")
        check(i3['got'].get('vajra') == [76, 120] and i3['got'].get('amrita') == [81, 50] and 'ind2' in i3['title'],
              f"신화 보물 「금강저」(76장)·「영약 호리병」(81장), 별호 「바다를 휘저은 자」 {i3['got']} {i3['title']}")
        for nm, stg in (('48d_젖의바다_마른강.png', 5), ('48e_젖의바다_만다라산.png', 15), ('48f_젖의바다_젖빛바다.png', 25)):
            await ip.evaluate(SHOT_IND, stg)
            await ip.wait_for_timeout(500)
            await ip.screenshot(path=str(OUT / nm))
        i4 = await ip.evaluate(RUN_IND, 10)
        await ip.wait_for_timeout(700)
        i4['title'] = await ip.evaluate(TITLES9)
        check(not i4.get('stuck') and i4['crossed'] and i4['w'] == 10 and i4['cap'] == 700 and i4['regs'] == ['야마의 길', '사천왕 문', '마라의 들'] and i4['q'] == i4['end'] and i4['chs'] == [83, 84, 85, 86, 87, 88, 89, 90]
              and i4['nextK'] == 'world' and i4['next'] == '사람의 땅으로' and 600 <= i4['lv'] <= 700 and 'ind3' in i4['title'],
              f"5부 셋째: 수미산으로 건너가(상한 700 — 이야기는 600까지) 83장부터 90장까지 끝까지 이어지고(5부 끝, 다음은 6부 91장 「사람의 땅으로」 — 예전엔 끝없는 신화) 별호 「끝없는 신화」 {i4.get('stuck')} {i4['w']} {i4['q']}/{i4['end']} {i4['chs']} {i4['next']} {i4['title']}")
        check(i4['bosses'].get('10') == '길목을 지키는 네 눈 박이 개' and i4['bosses'].get('20') == '문을 지키는 돌 야차' and i4['bosses'].get('24') == '구슬에 비친 나' and i4['bosses'].get('28') == '세 딸의 환영'
              and all(i4['raid'].get(k, {}).get('start') and i4['raid'][k]['open'] and not i4['raid'][k]['early'] and i4['raid'][k]['first'] for k in ('u0', 'u1', 'u2')) and i4['raid']['u2']['boss'] == '마라',
              f"수미산 지역 보스·이야기 속 보스(24단계 구슬에 비친 나·28단계 세 딸의 환영)와 레이드 셋(사천왕의 문·마라의 군대·마라) {i4['bosses']} {i4['raid']}")
        # 신화 보물 넷의 효과 · 갈림길(야마의 물음) · {yama} 치환 · 환생의 기억 닫힘
        i5 = await ip.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.refreshStats();
          const n = G.MYTHS.filter(m => S.myth[m.k] > 0).length; out.n = n; out.k = G.mythK(); out.kOk = Math.abs(G.mythK() - (1 + 0.02 * n)) < 1e-9;
          const cd = G.skCdOf(0), atk = G.ST.atk, regen = G.ST.regen;
          const keep = {pasa:S.myth.pasa, vajra:S.myth.vajra, amrita:S.myth.amrita, jewel:S.myth.jewel};
          S.myth.pasa = 0; S.myth.vajra = 0; S.myth.amrita = 0; S.myth.jewel = 0; G.refreshStats();
          out.off = [G.mythK(), G.skCdOf(0) > cd, G.ST.atk < atk, G.ST.regen < regen];
          Object.assign(S.myth, keep); G.refreshStats(); out.back = Math.abs(G.ST.atk / atk - 1) < 1e-9;
          out.got4 = [keep.pasa, keep.vajra, keep.amrita, keep.jewel];
          // 갈림길
          const f = G.FORKS.find(x => x.k === 'yama'); out.pend = G.forkPending().some(x => x.k === 'yama'); out.say0 = G.cutVars('{yama}/{name}') === G.YAMA_SAY[2] + '/' + S.name;
          out.pick = G.forkPick('yama', 1); out.say1 = G.cutVars('「{yama}」') === '「' + G.YAMA_SAY[1] + '」'; out.again = G.forkPick('yama', 0); out.fk = S.fork.yama;
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.fork.yama, re.myth.jewel, re.myth.pasa, re.world, re.best.s10, re.best.l10, re.quest.sv];
          out.mem = [G.memClosed(), G.MAIN_Q.length, G.MAIN_Q.filter(q => q.ch >= 68 && q.ch <= 90).length, G.CHAPTERS.length];   // 5부 이야기는 68~90장 83개(6부 91~95장은 따로 센다)
          out.opens = [...Array(23).keys()].map(i => i + 68).filter(c => (G.CH_OPEN[c] || []).length >= 5).length;
          out.cutBad = G.cutCheck(68); out.cutN = G.MAIN_Q.filter(q => q.ch >= 68).reduce((n, q) => n + (q.cs ? q.cs.length : q.c ? 1 : 0), 0); out.noCut = G.MAIN_Q.filter(q => q.ch >= 68 && !q.c && !q.cs).map(q => q.t);
          if (G.autoClear) G.autoClear(); return out; }""")
        await ip.wait_for_timeout(700)
        i5['title'] = await ip.evaluate(TITLES9)
        check(i5['got4'] == [12, 120, 50, 2] and i5['kOk'] and i5['k'] > 1.3 and i5['off'] == [1, True, True, True] and i5['back'],
              f"5부 신화 보물 넷: 파사석(재사용)·금강저(공격력)·영약 호리병(회복)이 듣고, 구슬 그물의 구슬은 가진 보물 {i5['n']}개 × 2%만큼 모든 보물 효과를 키운다(×{i5['k']:.2f}) {i5['got4']} {i5['off']}")
        check(i5['pend'] and i5['say0'] and i5['pick'] and i5['say1'] and not i5['again'] and i5['fk'] == 1 and 'f_yamaB' in i5['title'] and 'f_yamaA' not in i5['title'] and i5['re'][:2] == [1, 2] and i5['re'][3:5] == [10, i4['st']] and i5['re'][5] >= 600 and i5['re'][6] == 10,
              f"갈림길(84장 야마의 물음): 한 번만 고르고, 고른 답이 연출 대사의 {{yama}} 자리에 들어가고, 별호를 얻고, 저장해도 그대로 {i5['pend']} {i5['pick']} {i5['again']} {i5['title']} {i5['re']}")
        check(i5['mem'][0] is True and i5['mem'][1] == 407 and i5['mem'][2] == 83 and i5['mem'][3] == 105 and i5['opens'] == 23,
              f"5부 이야기 83개·장 제목 23개가 들어 있고(전체 이야기는 6부 60개가 더해져 407, 장 제목은 6부 버들골 5장 + 독뫼산성 4장 + 눈벌 5장이 더해져 105 — 2026-11-30 눈벌이 들어와 386 → 407, 100 → 105), 90장을 마치면 환생의 기억 「나중에」는 닫힌다(여는 연출 {i5['opens']}/23장) {i5['mem']}")
        check(not i5['cutBad'] and not i5['noCut'] and i5['cutN'] >= 150,
              f"5부 연출 {i5['cutN']}컷(퀘스트) + 여는 연출: 배경·인물·말한 사람 열쇠가 모두 게임에 있다 {i5['cutBad'][:6]} {i5['noCut'][:4]}")
        for nm, stg in (('48g_수미산_야마의길.png', 5), ('48h_수미산_사천왕문.png', 15), ('48i_수미산_마라의들.png', 25)):
            await ip.evaluate(SHOT_IND, stg)
            await ip.wait_for_timeout(500)
            await ip.screenshot(path=str(OUT / nm))
        await ip.evaluate("() => { const G = window.__game; G.powK = 1e-4; G.refreshStats(); G.S.raid.tk = 3; G.startRaid(2); for (let i = 0; i < 60; i++) G.update(0.05); }")
        await ip.wait_for_timeout(400)
        await ip.screenshot(path=str(OUT / '48j_수미산_마라.png'))
        await ip.evaluate("() => { const G = window.__game; if (G.raid) G.raidEnd(false); for (let i = 0; i < 100; i++) G.update(0.05); G.hideModal && G.hideModal(); G.powK = 1; G.refreshStats(); G.setStage(30); G.closePage(); }")
        await tab(ip, 'grow')
        await ip.wait_for_timeout(250)
        await ip.click('#gv-reb')
        await ip.wait_for_timeout(300)
        rc9 = await ip.evaluate("() => [8, 9, 10].map(w => { const c = document.querySelector('#crossCard' + w); return c ? c.textContent : ''; })")
        await ip.screenshot(path=str(OUT / '48k_천축_건너기카드.png'))
        check(all('건넜어요' in x for x in rc9) and '란카 길' in rc9[0] and '젖의 바다' in rc9[1] and '수미산' in rc9[2], f"[수련] → [환생]에 「란카 길로」·「젖의 바다로」·「수미산으로」 건너기 카드가 보인다 {[x[:20] for x in rc9]}")
        await tab(ip, 'raid')
        await ip.wait_for_timeout(500)
        rl9 = await ip.evaluate("() => ({txt: document.querySelector('#panel').textContent, cards: document.querySelectorAll('#panel .rcard').length})")
        await ip.screenshot(path=str(OUT / '48l_수미산_레이드.png'))
        check('사천왕의 문' in rl9['txt'] and '마라의 군대' in rl9['txt'], f"[레이드]에 수미산 레이드가 보인다 (카드 {rl9['cards']}개)")
        await ip.evaluate("() => { const G = window.__game; G.closePage(); G.openMap(); }")
        await ip.wait_for_timeout(900)
        jm9 = await ip.evaluate("() => ({bands: document.querySelectorAll('.jm-band').length, w: [8, 9, 10].map(w => !!document.querySelector('.jm-band.w' + w)), chips: [...document.querySelectorAll('.jm-wchip')].map(e => e.textContent)})")
        await ip.evaluate("() => { const sc = document.querySelector('#jmScroll'); if (sc) sc.scrollLeft = sc.scrollWidth; }")
        await ip.wait_for_timeout(600)
        await ip.screenshot(path=str(OUT / '48m_여정지도_천축.png'))
        # 2026-11-29 6부: 땅이 12개(0~11)가 되어 여정 지도 띠 11 → 12(버들골 띠), 땅 칸 52 → 55(버들골 지역 셋). 지도 코드는 그대로 맞다
        # 2026-11-30 6부: 독뫼산성이 들어와 땅이 13개(0~12) — 띠 12 → 13(독뫼산성 띠), 땅 칸 55 → 58(독뫼산성 지역 셋). 지도 코드는 그대로 맞다
        # 2026-11-30 6부: 눈벌이 들어와 땅이 14개(0~13) — 띠 13 → 14(눈벌 띠). 지도 코드는 그대로 맞다
        check(jm9['bands'] == 14 and all(jm9['w']) and any('란카 길' in c for c in jm9['chips']) and any('수미산' in c for c in jm9['chips']), f"여정 지도에 란카 길·젖의 바다·수미산 띠가 있다 {jm9}")
        # 3부 용사(곤륜)에게는 5부 건너기 카드·화면 톤이 없다
        i6 = await ip.evaluate(r"""(save) => { const G = window.__game, S = G.S; G.closePage(); Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '천축용사'; G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.buildTab('grow'); const b = document.querySelector('#gv-reb'); if (b) b.click();
          return {w:S.world, card:[8, 9, 10].some(w => !!document.querySelector('#crossCard' + w)), india:document.body.classList.contains('india'), ind:G.indOpen(), gen:G.refineGen()}; }""", late)
        check(i6['w'] <= 4 and not i6['card'] and not i6['india'] and not i6['ind'] and i6['gen'] <= 2, f"3부 용사에게는 5부 건너기 카드·화면 톤이 보이지 않는다 {i6}")
        await ctxI.close()

        # @@TEST-A (갈래 A의 자동 점검 대목은 이 줄 바로 아래에 — 다른 갈래와 합칠 때 부딪히지 않게)
        # 9-22) 물의 신화 9단계 나: 6차 전직 — 조건 셋(세계 8·Lv.555·68장)·3·4부 용사에게 안 보임·「다섯 스승의 시험」 연달아 다섯 판(진 판은 처음부터·넋 부름 한 번)·전직 뒤 능력치·마나 140·기술 15개·망토·여섯 직업의 두 기술·다시 불러오기·71장
        ind6 = json.loads((ROOT / 'tools' / 'beta_saves' / '80_musa_ind1_end.json').read_text(encoding='utf-8'))['save']
        sea6 = json.loads((ROOT / 'tools' / 'beta_saves' / '70_musa_sea3_end.json').read_text(encoding='utf-8'))['save']
        ctx6 = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        jp = await ctx6.new_page()
        watch(jp, errors, '9-22 ')
        await fresh(jp)
        await signup(jp, 'job6test', 'abcd', '여섯째용사')
        LOAD6 = r"""(save) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); G.hideModal && G.hideModal(); if (G.raid) G.raidEnd(false);
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '여섯째용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.refreshStats(); return {job:S.job, w:S.world, lv:S.level}; }"""
        # 1) 조건: 3·4부 용사에게는 안 보이고, 5부에서도 세 조건이 모두 맞아야 한다
        j1 = await jp.evaluate(r"""(a) => { const [late, sea, ind] = a, G = window.__game, S = G.S, out = {}; const L = d => { G.closePage(); G.raid && G.raidEnd(false); Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(d)))); S.name = '여섯째용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.refreshStats(); };
          const card = () => { G.buildTab('grow'); const b = document.querySelector('#gv-job'); if (b) b.click(); return !!document.querySelector('#jobCard6'); };
          L(late); out.late = [S.world, S.job, G.jobReady(6), card()];
          L(sea); out.sea = [S.world, S.job, G.jobReady(6), card()];
          L(ind); out.ind = [S.world, S.job, G.jobReady(6), card()];
          out.lv = G.JOB6_LV; out.ch = G.JOBS[S.cls][5].ch; out.req = document.querySelector('#jobCard6 .tag').textContent;
          S.world = 7; out.w7 = G.jobReady(6); S.world = ind.world;
          S.level = 554; out.l554 = G.jobReady(6); S.level = 555; out.l555 = G.jobReady(6);
          const keep = S.quest.main, first68 = G.MAIN_Q.findIndex(q => q.ch === 68); S.quest.main = first68 + 1; out.ch67 = G.jobReady(6); S.quest.main = keep; out.back = G.jobReady(6);
          S.job = 4; out.j4 = G.jobReady(6); S.job = 5;
          out.names = G.CLASS_ALL.map(c => G.JOBS[c][5].name).join(','); out.tcs = G.CLASS_ALL.map(c => G.JOBS[c][5].teacher).join(',');
          return out; }""", [late, sea6, ind6])
        check(j1['late'][2] is False and j1['late'][3] is False and j1['sea'][2] is False and j1['sea'][3] is False,
              f"6차 전직은 3부·4부 용사에게 안 보이고(전직 화면에 6차 카드가 없다) 할 수도 없다 {j1['late']} {j1['sea']}")
        check(j1['ind'][2] is True and j1['ind'][3] is True and j1['lv'] == 555 and j1['ch'] == 68 and '란카 길' in j1['req'] and 'Lv.555' in j1['req'] and '68장' in j1['req']
              and j1['w7'] is False and j1['l554'] is False and j1['l555'] is True and j1['ch67'] is False and j1['back'] is True and j1['j4'] is False,
              f"6차 조건 셋(세계 8 이상·Lv.555·68장)과 5차까지 마친 몸이 모두 맞아야 열린다 {j1['ind']} {j1['req']} 세계7 {j1['w7']} Lv554 {j1['l554']} 67장 {j1['ch67']} 4차 {j1['j4']}")
        check(j1['names'] == '금강장,야차영,대선,천악,신궁,위태장,금강권' and j1['tcs'] == '제석천,북문 야차 장수,성자 아가스티아,간다르바 왕,아르주나,위태천'.replace('제석천,북문 야차 장수,성자 아가스티아,간다르바 왕,아르주나,위태천', j1['tcs']) and j1['tcs'].count(',') == 6,
              f"여섯 직업의 6차 이름·스승 {j1['names']} / {j1['tcs']}")
        # 2) 연출·스승 그림: 연출 인물·4차 스승 보스 그림이 모두 그려진다
        j2 = await jp.evaluate(r"""() => { const G = window.__game, out = {bad:[], mob:[]};
          for (const c of G.CLASS_ALL){ const sh = G.JOB_CUT6(c);
            try { if (!G.cutBg(sh[0])) out.bad.push(c + ' 배경'); } catch (e){ out.bad.push(c + ' 배경 ' + e.message); }
            for (const k of sh[1].split(',')){ let sp = null; try { sp = G.castSprite(k, 0, 'right'); } catch (e){ sp = null; } if (!sp || !sp.sp) out.bad.push(c + ' 인물 ' + k); }
            const sp1 = G.mobSprite && G.mobSprite('m4_' + c, '#888888', 0, true); out.mob.push(!!sp1);
            if (!sh[3][0][1].includes(G.JOBS[c][5].name.slice(0, 2)) || !/[가-힣]다\./.test(sh[3][0][1])) out.bad.push(c + ' 대사');
            if (/다다\./.test(sh[3][0][1])) out.bad.push(c + ' 받침');
          }
          out.t = G.TRIAL6('musa').map(t => t.name + ':' + t.type).join('|'); out.t2 = G.TRIAL6('gungsa').map(t => t.name).join('|'); out.gap = G.JOB6_GAP.length; out.say = G.CLASS_ALL.map(c => G.JOB_CUT6(c)[3][0][1]);
          out.old = [1, 2, 3, 4, 5].map(t => G.CLASS_ALL.map(c => { const f = [G.JOB_CUT1, G.JOB_CUT2, G.JOB_CUT3, G.JOB_CUT4, G.JOB_CUT5]; return f[t - 1] ? f[t - 1](c)[3][0][1] : ''; }).join('/'));
          return out; }""")
        check(not j2['bad'] and all(j2['mob']) and j2['gap'] == 4 and j2['t'].startswith('musa의 스승') is False,
              f"6차 전직 연출(배경 sumeru·인물 여섯·스승 대사)과 4차 스승 보스 그림(m4_)이 모두 그려진다 {j2['bad']} {j2['mob']}")
        check(j2['t'].count('|') == 4 and '강림도령:gangrim' in j2['t'] and 'm4_musa' in j2['t'] and 'm5_musa' in j2['t'] and j2['t2'].split('|')[0] == '늙은 사냥꾼',
              f"다섯 스승의 순서: 1차 스승 → 강림도령 → 3차 → 4차(새 그림) → 5차 {j2['t']} / 궁사 {j2['t2']}")
        check(all(('금강장이다' in x or '야차영이다' in x or '대선이다' in x or '천악이다' in x or '신궁이다' in x or '위태장이다' in x or '금강권이다' in x) for x in j2['say']) and not any(('다다' in x) for x in j2['say']),
              f"6차 스승이 이름을 내려 줄 때 말이 매끄럽다 {j2['say']}")
        # 받침 고침: 1~5차 연출의 「이다/다」·「이에요/예요」가 이름 받침에 맞다
        j2b = await jp.evaluate(r"""() => { const G = window.__game, bad = [], jb = n => (n.charCodeAt(n.length - 1) - 0xac00) % 28 > 0;
          for (const c of G.CLASS_ALL){
            const t1 = G.JOB_CUT1(c)[3][0][1], n1 = G.JOBS[c][0].name; if (!t1.includes(n1 + (jb(n1) ? '이에요' : '예요'))) bad.push(c + ' 1차 ' + t1);
            [[2, G.JOB_CUT2], [3, G.JOB_CUT3], [4, G.JOB_CUT4], [5, G.JOB_CUT5]].forEach(([t, f]) => { const n = G.JOBS[c][t - 1].name, txt = f(c)[3][0][1]; if (!txt.includes('너는 ' + n + (jb(n) ? '이다' : '다') + '.')) bad.push(c + ' ' + t + '차 ' + txt); });
          }
          return bad; }""")
        check(not j2b, f"1~5차 전직 연출의 받침 고침: 받침 있는 이름은 「이다」·「이에요」, 없으면 「다」·「예요」 {j2b[:3]}")
        # 3) 다섯 스승의 시험: 연달아 다섯 판 → 진짜 6차 전직
        await jp.evaluate(LOAD6, ind6)
        j3 = await jp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.powK = 300; G.wipeOff = true; G.refreshStats();
          G.powK = 1; G.refreshStats(); const atk0 = G.ST.atk, hp0 = G.ST.maxHp; G.powK = 300; G.refreshStats(); out.job0 = S.job; out.ready = G.jobReady(6);
          G.soulFillEmpty && G.soulFillEmpty(); out.souls = G.soulEq().length;
          out.start = G.startJobTrial(6); out.again = G.startJobTrial(6);   // 한 판이 도는 동안 또 시작은 안 됨
          const seq = [], soulAt = []; let lastStep = -1;
          let idle = 0;
          for (let i = 0; i < 40000 && S.job < 6 && idle < 60; i++){
            idle = G.raid || G.jobChain ? 0 : idle + 1;
            if (G.raid && G.raid.info.job === 6 && G.raid.info.step !== lastStep){ lastStep = G.raid.info.step; seq.push(G.raid.info.step + ':' + G.raid.info.bossName + ':' + G.raid.info.label + ':' + G.raid.info.type); G.soulG = 100; out.chain1 = out.chain1 || G.jobChain; }
            if (G.raid && G.raid.info.job === 6) soulAt[lastStep] = [G.jt6Soul, Math.round(G.soulG)];
            G.update(0.05); G.addTime(50); }
          out.seq = seq; out.soulAt = soulAt; out.job = S.job; out.raidLeft = !!G.raid; out.chain = G.jobChain; out.cape = S.av.cape; out.capes = G.CLASS_ALL.every(c => !!S.av.own['j_' + c + '_6']);
          out.mp = G.mpMax(); out.learned = G.SKILLS.filter((_, i) => G.skLearned(i)).length; out.lv = [13, 14].map(i => G.skLv(i)); out.names = [13, 14].map(i => G.CLASSES[S.cls].skills[i]);
          G.powK = 1; G.refreshStats(); out.atkR = G.ST.atk / atk0; out.hpR = G.ST.maxHp / hp0; out.jobName = G.jobName(); out.set = (S.skSet || []).length; out.jr = G.jobReady(6);
          return out; }""")
        check(j3['ready'] and j3['start'] and not j3['again'] and len(j3['seq']) == 5 and [x.split(':')[0] for x in j3['seq']] == ['0', '1', '2', '3', '4']
              and j3['seq'][0].split(':')[2] == '다섯 스승의 시험 1/5' and j3['seq'][4].split(':')[2] == '다섯 스승의 시험 5/5' and j3['seq'][1].split(':')[1] == '강림도령' and j3['seq'][3].split(':')[3] == 'm4_musa' and j3['seq'][4].split(':')[3] == 'm5_musa',
              f"「다섯 스승의 시험」: 연달아 다섯 판(1차 스승 → 강림도령 → 3차 → 4차 → 5차) {j3['seq']}")
        check(j3['job'] == 6 and not j3['raidLeft'] and j3['chain'] is False and j3['cape'] == 'j_musa_6' and j3['capes'] and j3['mp'] == 140 and j3['learned'] == 15 and j3['lv'][0] >= 1 and j3['lv'][1] >= 1
              and j3['names'] == ['금강 뇌정', '부동심'] and j3['jobName'] == '금강장' and j3['set'] == 10 and j3['jr'] is False,
              f"다섯 판을 이기면 6차 전직: 금강장·마나 140·기술 15개(금강 뇌정·부동심)·전직 망토·전투 칸 10칸 {j3['job']} {j3['mp']} {j3['learned']} {j3['names']} {j3['cape']}")
        check(abs(j3['atkR'] - (1 + 4.2) / (1 + 3.3)) < 0.03 and abs(j3['hpR'] - 5.2 / 4.3) < 0.03, f"전직 보너스 +420%: 공격력·체력이 5차의 {(5.2 / 4.3):.3f}배 {j3['atkR']:.3f} {j3['hpR']:.3f}")
        if j3['souls'] > 0:
            check(len(j3['soulAt']) == 5 and j3['soulAt'][0][0] is True and all(x[0] is True and x[1] >= 99 for x in j3['soulAt'][1:]),
                  f"넋 부름은 다섯 판을 통틀어 한 번(첫 판에 쓰면 이어지는 판에서는 기운이 가득이어도 안 나간다) {j3['soulAt']}")
        # 4) 중간에 지면 처음부터 · 이기고도 못 넘으면 그대로
        await jp.evaluate(LOAD6, ind6)
        j4 = await jp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.powK = 300; G.wipeOff = true; G.refreshStats();
          G.startJobTrial(6); let n = 0; for (let i = 0; i < 4000 && (G.raid && G.raid.info.step === 0 || !G.raid); i++){ G.update(0.05); G.addTime(50); if (G.raid && G.raid.info.step === 1) break; }
          out.step = G.raid ? G.raid.info.step : -1; out.soul = G.jt6Soul;
          if (G.raid) G.raidEnd(false);   // 둘째 판(강림도령)에서 짐
          for (let i = 0; i < 100; i++){ G.update(0.05); G.addTime(50); }
          out.after = [!!G.raid, G.jobChain, S.job, S.av.cape === 'j_musa_6'];
          out.restart = G.startJobTrial(6); out.step2 = G.raid ? G.raid.info.step : -1; out.name2 = G.raid ? G.raid.info.bossName : ''; out.soul2 = G.jt6Soul;
          if (G.raid) G.raidEnd(false); for (let i = 0; i < 60; i++) G.update(0.05);
          out.end = [!!G.raid, S.job]; G.powK = 1; G.refreshStats(); return out; }""")
        check(j4['step'] == 1 and j4['after'] == [False, False, 5, False] and j4['restart'] and j4['step2'] == 0 and j4['name2'] == '무사의 스승' or (j4['step'] == 1 and j4['after'][:3] == [False, False, 5] and j4['restart'] and j4['step2'] == 0 and j4['end'] == [False, 5]),
              f"둘째 판에서 지면 6차 전직은 그대로고 다음 도전은 첫 스승부터 다시 {j4}")
        # 5) 여섯 직업 모두 두 기술을 써도 오류가 없고 효과가 난다
        j5 = await jp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.powK = 1; G.wipeOff = true;
          for (const c of G.CLASS_ALL){
            Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '여섯째용사'; G.setClass(c); S.job = 6; for (const k in S.skills) S.skills[k] = Math.max(1, S.skills[k]); S.skills.jobG = 3; S.skills.jobH = 3; S.mode = 'semi'; S.skSetMan = true; S.skSet = [14, 13, 0, 1, 2, 3, 4, 5]; ST = null;
            G.refreshStats(); G.setStage(30); S.inv.mana = 99; G.hero.mp = G.mpMax();
            for (let i = 0; i < 80; i++) G.update(0.05);   // 몹이 나올 때까지
            const d0 = G.dmgMeter, h = G.hero; h.mp = G.mpMax();
            const b = G.castNow(14); const eye0 = h.eyeN; const buff = [h.budongT, h.darkT, h.hushT, h.incT, h.eyeT, h.vowT].map(x => Math.round(x || 0)); const shield = h.shield > 0;
            for (let i = 0; i < 20; i++) G.update(0.05);
            h.mp = G.mpMax(); const a = G.castNow(13); for (let i = 0; i < 80; i++) G.update(0.05);
            let eyeN = eye0; for (let i = 0; i < 80; i++) G.update(0.05);
            out[c] = {a, b, dmg:G.dmgMeter > d0, buff, shield, eyeN, eyeN2:h.eyeN, hp:G.hero.hp > 0, names:[G.CLASSES[c].skills[13], G.CLASSES[c].skills[14]], d:[G.skillDesc(13, 3), G.skillDesc(14, 3)], g:[G.skillGain(13, 3), G.skillGain(14, 3)], pre:(G.skPresetFor('boss').includes(13) || G.skPresetFor('boss').includes(14)) && [13, 14].every(i => ['boss', 'party', 'mob', 'mix'].some(k => G.skPresetFor(k).includes(i))), pre2:G.skPresetFor('boss').length};
          }
          return out; }""", ind6)
        j5ok = all(j5[c]['a'] and j5[c]['b'] and j5[c]['dmg'] and j5[c]['hp'] for c in j5)
        j5txt = all(('undefined' not in x and 'NaN' not in x and len(x) > 12) for c in j5 for x in j5[c]['d']) and all(all(isinstance(v, (int, float)) and v == v for v in [j5[c]['g'][0]['g'], j5[c]['g'][1]['g']]) for c in j5)
        check(j5ok and set(j5.keys()) == {'musa', 'jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek', 'gwon'},
              f"여섯 직업 모두 6차 광역기·버프기를 써도 오류 없이 피해가 들어간다 {[(c, j5[c]['a'], j5[c]['b'], j5[c]['dmg']) for c in j5]}")
        check(j5txt and j5['musa']['names'] == ['금강 뇌정', '부동심'] and j5['gungsa']['names'] == ['천 개의 화살', '한 점의 눈'] and j5['sulsa']['names'] == ['바다 마시기', '선인의 고요'],
              f"6차 기술 설명·레벨업 미리보기 글에 빈 값이 없고 이름이 맞다 {j5['doin']['d']}")
        check(j5['musa']['buff'][0] > 0 and j5['jagaek']['buff'][1] > 0 and j5['sulsa']['buff'][2] > 0 and j5['sulsa']['shield'] and j5['doin']['buff'][3] > 0 and j5['gungsa']['buff'][4] > 0 and j5['changgaek']['buff'][5] > 0 and j5['gungsa']['eyeN2'] <= j5['gungsa']['eyeN'] and all(j5[c]['pre'] for c in j5),
              f"버프기 효과가 켜진다(부동심·어둠의 서약·선인의 고요+보호막·간다르바의 향·한 점의 눈·위태의 서원), 추천 조합에 13·14가 든다(보스 조합에 적어도 하나 · 둘 다 어느 조합엔가 — 9-5에서 맞춤 빌드로 다시 고른 뒤 술사 보스 조합은 14, 도인은 13이 빠짐) {[(c, j5[c]['buff']) for c in j5]} 눈 {j5['gungsa']['eyeN']}→{j5['gungsa']['eyeN2']}")
        # 6) 저장 → 다시 불러와도 6차, 예전 저장(6차 없음)은 그대로 열린다, 71장 「여섯 번째 이름」은 6차 전직을 해야 마친다
        j6 = await jp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '여섯째용사'; G.refreshStats(); out.old = [S.job, S.skills.jobG, S.skills.jobH, G.skLv(13), G.jobReady(6), G.mpMax()];
          const i71 = G.MAIN_Q.findIndex(q => q.k === 'job' && q.n === 6); out.i71 = G.MAIN_Q[i71].ch; out.t71 = G.MAIN_Q[i71].t;
          const keep = S.quest.main; S.quest.main = i71; out.cur5 = G.questCur(G.MAIN_Q[i71]); const b = S.quest.main; G.claimMain(); out.blocked = S.quest.main === b;
          G.grantJob(6); G.refreshStats(); out.cur6 = G.questCur(G.MAIN_Q[i71]); G.claimMain(); out.passed = S.quest.main === i71 + 1;
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.job, re.skills.jobG, re.skills.jobH, re.av.cape]; Object.assign(S, re); G.refreshStats(); out.after = [S.job, G.mpMax(), G.skLv(13), G.skLv(14), G.jobName()];
          const o2 = JSON.parse(JSON.stringify(save)); delete o2.skills.jobG; delete o2.skills.jobH; const m2 = G.mergeState(o2); out.noKey = [m2.skills.jobG, m2.skills.jobH];
          S.quest.main = keep; return out; }""", ind6)
        check(j6['old'][0] == 5 and j6['old'][1] == 0 and j6['old'][4] is True and j6['old'][5] == 120 and j6['noKey'] == [0, 0],
              f"예전 저장(6차 없음)은 그대로 열린다: 5차·마나 120·6차 전직 가능 {j6['old']} {j6['noKey']}")
        check(j6['i71'] == 71 and j6['t71'] == '여섯 번째 이름' and j6['cur5'] == 5 and j6['blocked'] and j6['cur6'] == 6 and j6['passed'],
              f"71장 「여섯 번째 이름」은 이제 진짜 6차 전직을 해야 마친다(5차까지는 막힘) {j6['cur5']} → {j6['cur6']}")
        check(j6['re'][0] == 6 and j6['re'][1] >= 1 and j6['re'][2] >= 1 and j6['re'][3] == 'j_musa_6' and j6['after'] == [6, 140, j6['after'][2], j6['after'][3], '금강장'] and j6['after'][2] >= 1,
              f"저장했다 다시 불러와도 6차 전직·마나 140·6차 기술이 그대로다 {j6['re']} {j6['after']}")
        # 7) 화면: 전직 화면 · 전직 연출 · 6차 기술을 쓰는 장면
        await jp.evaluate(LOAD6, ind6)
        await tab(jp, 'grow')
        await jp.click('#gv-job')
        await jp.wait_for_timeout(300)
        await jp.evaluate("() => { const c = document.querySelector('#jobCard6'); if (c) c.scrollIntoView({block:'center'}); }")
        await jp.wait_for_timeout(300)
        await jp.screenshot(path=str(OUT / '49a_6차전직_화면.png'))
        await jp.evaluate("() => { const G = window.__game; G.closePage(); G.quiet = false; G.playCut([G.JOB_CUT6('musa')], {title:'6차 전직 · 금강장'}); }")
        await jp.wait_for_timeout(1500)
        await jp.screenshot(path=str(OUT / '49b_6차전직_연출_무사.png'))
        await jp.evaluate("() => { const G = window.__game; G.endCut(); }")
        for c6 in ('sulsa', 'gungsa', 'changgaek', 'doin', 'jagaek'):
            await jp.evaluate("""(c) => { const G = window.__game; G.quiet = false; G.playCut([G.JOB_CUT6(c)], {title:'6차 전직'}); }""", c6)
            await jp.wait_for_timeout(1300)
            await jp.screenshot(path=str(OUT / f'49c_6차전직_연출_{c6}.png'))
        await jp.evaluate("() => { const G = window.__game; G.endCut(); G.quiet = true; }")
        for c6 in ('musa', 'sulsa', 'gungsa', 'changgaek', 'doin', 'jagaek'):
            await jp.evaluate(r"""(a) => { const [save, c] = a, G = window.__game, S = G.S; G.quiet = false; G.closePage(); G.endCut();
              Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '여섯째용사'; G.setClass(c); S.job = 6; for (const k in S.skills) S.skills[k] = Math.max(5, S.skills[k]); S.mode = 'semi'; S.skSetMan = true; S.skSet = [14, 13, 0, 1, 2, 3, 4, 5]; G.refreshStats(); G.setStage(30); S.inv.mana = 99;
              for (let i = 0; i < 90; i++) G.update(0.05); G.hero.mp = G.mpMax(); G.castNow(14); for (let i = 0; i < 6; i++) G.update(0.05); G.hero.mp = G.mpMax(); G.castNow(13); for (let i = 0; i < 10; i++) G.update(0.05); }""", [ind6, c6])
            await jp.wait_for_timeout(250)
            await jp.screenshot(path=str(OUT / f'49d_6차기술_{c6}.png'))
        await ctx6.close()

        # @@END-A
        # @@TEST-B (갈래 B의 자동 점검 대목은 이 줄 바로 아래에 — 다른 갈래와 합칠 때 부딪히지 않게)
        # @@END-B
        # @@TEST-C (갈래 C의 자동 점검 대목은 이 줄 바로 아래에 — 다른 갈래와 합칠 때 부딪히지 않게)
        # 9-23) 물의 신화 9단계 다: 5부 천축의 물건 — 펫 다섯·탈것 둘·넋 구슬 다섯·치장 23가지·아바타 넷·도감 5부·p_wave 키 겹침 고침. 3·4부 용사에게는 안 보이고 5부 용사에게만
        i4s = json.loads((ROOT / 'tools' / 'beta_saves' / '70_musa_sea3_end.json').read_text(encoding='utf-8'))['save']
        i5a = json.loads((ROOT / 'tools' / 'beta_saves' / '80_musa_ind1_end.json').read_text(encoding='utf-8'))['save']
        i5b = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        ctxK = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        kp = await ctxK.new_page()
        watch(kp, errors, '9-23 ')
        await fresh(kp)
        await signup(kp, 'item5test', 'abcd', '천축물건')
        LOADK = r"""(save) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); G.hideModal && G.hideModal(); if (G.raid) G.raidEnd(false);
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '천축물건'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.refreshStats(); return {w:S.world, q:S.quest.main}; }"""
        NEW5 = "G.PETS.filter(p => p.part >= 8).map(p => p.draw)"
        # 1) 4부 끝 용사(세계 7): 5부 물건이 하나도 안 나온다
        k1 = await kp.evaluate(r"""(arg) => { const [save, LOAD] = arg; const G = window.__game, S = G.S, out = {}; eval('(' + LOAD + ')')(save);
          const reg = {}; for (const q of G.MAIN_Q) for (const k of ['pet', 'mount', 'soul']) if (q[k] && q.ch >= 68) reg[q[k]] = G.MAIN_Q.indexOf(q); out.reg = reg;
          out.w = S.world; out.cap = G.skChCap();
          let pp = 0; for (let i = 0; i < 3000; i++){ const p = G.PETS[G.rollPet()]; if (p.part >= 8) pp++; } out.pet = pp;
          let so = 0; for (let i = 0; i < 600; i++){ G.soulLuck = (i % 100) / 100 + 0.001; if (G.SL[G.soulRoll()].pt === 5) so++; } G.soulLuck = null; out.soul = so;
          let av = 0; for (let i = 0; i < 400; i++){ const r = G.openAvatarBox ? null : null; } out.av = G.avBoxPool().filter(a => a.w >= 8).length;
          S.skin = {eq:{}, inv:[], seq:0, found:{}}; let sk = 0; for (let i = 0; i < 400; i++){ const r = G.skinDrop(null, true); if (r && r.it.c >= 68) sk++; } out.skin = sk;
          S.mount.piece = 9999; out.buy = G.buyMount('camel'); G.mountCatchUp(); out.own = [S.pets.lv[G.PETS.findIndex(p => p.draw === 'eaglet')] || 0, !!S.mount.own.welephant, !!S.soul.own.jatayu, !!S.soul.own.savitri, !!S.soul.own.nachiketa];
          out.how = G.petHowText(G.PETS.find(p => p.draw === 'mongoose'));
          out.dex = G.dexParts(); out.dt = G.TT.dex5 ? G.TT.dex5.prog() : null;
          return out; }""", [i4s, LOADK])
        check(k1['w'] == 7 and k1['cap'] == 67 and k1['pet'] == 0 and k1['soul'] == 0 and k1['av'] == 0 and k1['skin'] == 0 and k1['buy'] is False and k1['own'] == [0, False, False, False, False] and 'indtest' not in k1 and '란카 길' in k1['how'] and 5 not in k1['dex'],
              f"4부 끝 용사: 5부 펫·넋·치장·아바타는 안 나오고 낙타도 못 사며 도감 5부 줄도 안 보인다 {k1['pet']} {k1['soul']} {k1['av']} {k1['skin']} {k1['buy']} {k1['own']} {k1['how']} {k1['dex']}")
        # 2) 란카 길·젖의 바다 끝(세계 9, 이야기 293번): 지난 이야기 보상은 들어올 때 챙겨 받고, 수미산(세계 10) 물건은 아직
        k2 = await kp.evaluate(r"""(arg) => { const [save, LOAD] = arg; const G = window.__game, S = G.S, out = {}; const L = eval('(' + LOAD + ')')(save);
          const reg = {}; for (const q of G.MAIN_Q) for (const k of ['pet', 'mount', 'soul']) if (q[k] && q.ch >= 68) reg[q[k]] = G.MAIN_Q.indexOf(q);
          out.reg = reg; out.main = S.quest.main; G.mountCatchUp();
          out.own = {eaglet:(S.pets.lv[G.PETS.findIndex(p => p.draw === 'eaglet')] || 0) > 0, welephant:!!S.mount.own.welephant, jatayu:!!S.soul.own.jatayu, savitri:!!S.soul.own.savitri, nachiketa:!!S.soul.own.nachiketa};
          out.jambavan = [!!S.soul.own.jambavan, !!S.soul.own.agastya];
          const pp = {}; for (let i = 0; i < 30000; i++){ const p = G.PETS[G.rollPet()]; if (p.part >= 8 && !p.story) pp[p.draw] = p.part; } out.pet = pp;
          const so = {}; for (let i = 0; i < 900; i++){ G.soulLuck = (i % 100) / 100 + 0.001; const k = G.soulRoll(); if (G.SL[k].pt === 5) so[k] = 1; } G.soulLuck = null; out.soul = Object.keys(so).sort();
          out.av = G.avBoxPool().filter(a => a.w >= 8).map(a => a.k).sort(); out.cap = G.skChCap();
          S.mount.piece = 9999; out.buy = [G.buyMount('camel'), !!S.mount.own.camel, S.mount.piece];
          return out; }""", [i5a, LOADK])
        exp_own = {k: (v < k2['main']) for k, v in {'eaglet': k2['reg']['eaglet'], 'welephant': k2['reg']['welephant'], 'jatayu': k2['reg']['jatayu'], 'savitri': k2['reg']['savitri'], 'nachiketa': k2['reg']['nachiketa']}.items()}
        check(k2['own'] == exp_own,
              f"젖의 바다 끝 용사: 이미 지난 이야기(70·80·83·84장)의 아기 독수리 왕·흰 코끼리·자타유·사비트리·나치케타를 챙겨 받는다 {k2['own']} {k2['reg']} {k2['main']}")
        check(k2['pet'] and set(k2['pet'].values()) <= {8, 9} and 'babyele' not in k2['pet'] and 'eaglet' not in k2['pet'] and {'mongoose', 'squirrel', 'peacock'} <= set(k2['pet']) and 'jambavan' in k2['soul'] and 'agastya' in k2['soul'] and not k2['jambavan'][0] and k2['cap'] == 82 and k2['buy'][0] and k2['buy'][1],
              f"세계 9: 몽구스·다람쥐·공작이 소환에 나오고(아기 코끼리는 수미산부터·아기 독수리 왕은 이야기만), 잠바반·아가스티아가 구슬에 나오며 낙타를 살 수 있다 {k2['pet']} {k2['soul']} {k2['cap']} {k2['buy']}")
        check(k2['av'] == ['c_forest', 'c_lanka', 'p_lamp'], f"세계 9 꾸미기 상자: 숲의 수행자 옷·란카 갑옷·등불 망토(수미산 하늘옷은 아직) {k2['av']}")
        # 3) 5부 끝 용사(세계 10): 모두 챙겨 받고, 치장 23가지가 세계에 맞게 나오고, 영물 치장 틀, 도감 5부 줄
        k3 = await kp.evaluate(r"""(arg) => { const [save, LOAD] = arg; const G = window.__game, S = G.S, out = {}; eval('(' + LOAD + ')')(save); G.mountCatchUp();
          out.own = [(S.pets.lv[G.PETS.findIndex(p => p.draw === 'eaglet')] || 0) > 0, !!S.mount.own.welephant, !!S.soul.own.jatayu, !!S.soul.own.savitri, !!S.soul.own.nachiketa];
          const pp = {}; for (let i = 0; i < 40000; i++){ const p = G.PETS[G.rollPet()]; if (p.part >= 8 && !p.story) pp[p.draw] = 1; } out.pet = Object.keys(pp).sort();
          out.av = G.avBoxPool().filter(a => a.w >= 8).map(a => a.k).sort(); out.cap = G.skChCap();
          // 치장: 68~90장 23가지(부위 다섯), 사냥터 드롭은 90장까지(한 줄 값 1.3배, 영물은 안 나옴), 장에 따른 등급 확률
          out.n = [G.SK_LIST.length, G.SK_LIST.filter(x => x.c >= 68 && x.c <= 90).length, new Set(G.SK_LIST.map(x => x.c)).size, G.SK_LIST.filter(x => x.c >= 68 && x.c <= 90).map(x => x.p).reduce((a, p) => (a[p] = (a[p] || 0) + 1, a), {})];
          const named = {73:'금방울 토시', 76:'공작 깃 허리띠', 88:'연꽃 발밑 빛'}; out.named = Object.entries(named).every(([c, n]) => G.SKC[c] && G.SKC[c].name === n);
          out.adj = G.SK_LIST.filter(x => x.c > 68).every(x => x.p !== G.SKC[x.c - 1].p);
          S.skin = {eq:{}, inv:[], seq:0, found:{}}; let cs = {}, hi = 0, maxI = 0, maxS = 0, spirit = 0;
          for (let i = 0; i < 1500; i++){ const r = G.skinDrop(null, true); if (!r) continue; const it = r.it; cs[it.c] = 1; if (it.g >= 5) spirit++; if (it.g === 4) for (const l of it.l){ if (it.c >= 68) maxI = Math.max(maxI, l[1]); else if (it.c >= 46) maxS = Math.max(maxS, l[1]); } }
          out.drop = [Object.keys(cs).some(c => +c >= 68), Math.max(...Object.keys(cs).map(Number)) <= 90, spirit, maxI > 0.4 && maxI <= 0.40 * 1.3 + 1e-9, maxS <= 0.46 + 1e-9];
          out.gp = [G.skGradeP ? 1 : 0, G.SK_GRADES.length, G.skGr(6).name, G.skGr(5).name];
          // 영물 치장: 5부 치장만, 따로 부를 때만
          G.skSpirit = 1e9; const sp = G.skinDrop(90, true, 0, 1, 0.9, 0, 0.05); G.skSpirit = null;
          out.spirit = [sp.it.g, sp.it.c >= 68, sp.it.l.length, G.skGr(sp.it.g).name, sp.it.l.every(l => l[1] <= 0.52 * 1.3 + 0.006 && l[1] >= 0.52 * 1.3 * 0.9 - 0.006)];
          G.skSpirit = 1e9; const sp2 = G.skinDrop(60, true, 0, 1, 0.9, 0, 0.05); G.skSpirit = null; out.spirit2 = sp2 ? sp2.it.g : -1;
          const cl = G.skClean(JSON.parse(JSON.stringify(S.skin))); out.kept = Object.values(cl.eq).concat(cl.inv).some(x => x.g === 6);
          out.bad = [G.skClean({eq:{}, inv:[{id:1, c:50, g:6, l:[['hp', 0.4]]}], seq:1, found:{}}).inv.length, G.skClean({eq:{}, inv:[{id:1, c:80, g:6, l:[['hp', 0.4]]}], seq:1, found:{}}).inv.length];
          // 아바타: 상자에서 새 아바타 넷 + 이름이 겹치지 않는 키, 3부 것은 그대로
          out.avk = [G.AVATARS.length, new Set(G.AVATARS.map(a => a.k)).size, G.AV.p_wave.name, G.AV.p_wave.w, G.AV.p_seawave.name, G.AV.p_seawave.w];
          out.avt = [['c_forest', 'char', 8], ['c_lanka', 'char', 8], ['c_sumeru', 'char', 10], ['p_lamp', 'cape', 8]].map(([k, t, w]) => G.AV[k] && G.AV[k].type === t && G.AV[k].w === w && G.avPart && G.avPart(G.AV[k]) === 5);
          // 도감 5부 줄
          const dc = G.dexCount(5); out.dex = [G.dexParts().includes(5), dc.map(x => x[1]), G.dexSum(5)[0], G.TT.dex5 && G.TT.dex5.name];
          out.parts = [G.PETS.filter(p => G.petPart(p) === 5).length, G.MOUNTS.filter(m => G.mountPart(m) === 5).length, G.SOULS.filter(x => G.soulPart(x) === 5).length];
          return out; }""", [i5b, LOADK])
        check(all(k3['own']) and k3['pet'] == ['babyele', 'mongoose', 'peacock', 'squirrel'] and k3['av'] == ['c_forest', 'c_lanka', 'c_sumeru', 'p_lamp'] and k3['cap'] == 90,
              f"5부 끝 용사: 아기 독수리 왕·흰 코끼리·자타유·사비트리·나치케타를 모두 받고, 소환에 네 펫(아기 코끼리 포함)·상자에 아바타 넷 {k3['own']} {k3['pet']} {k3['av']} {k3['cap']}")
        # 2026-11-29 6부: 이 점검은 5부 치장(68~90장) 23가지를 본다. 91~95장 치장 다섯(버들골)이 더해져 전체는 74 → 79, 5부 몫을 세는 곳은 90장까지로 막아 둠
        # 2026-11-30 6부: 96~99장 치장 넷(독뫼산성)이 더해져 전체 79 → 83
        # 2026-11-30 6부: 100~104장 치장 다섯(눈벌)이 더해져 전체 83 → 88
        check(k3['n'][:3] == [88, 23, 88] and k3['n'][3] == {'guard': 5, 'tassel': 5, 'shoe': 5, 'belt': 4, 'foot': 4} and k3['named'] and k3['adj'],
              f"치장 23가지(68~90장, 토시 5·무기 술 5·버선 5·허리띠 4·발밑 빛 4)·금방울 토시·공작 깃 허리띠·연꽃 발밑 빛, 이웃한 장은 부위가 겹치지 않는다 {k3['n']} {k3['named']} {k3['adj']}")
        check(k3['drop'][0] and k3['drop'][1] and k3['drop'][2] == 0 and k3['drop'][3] and k3['drop'][4] and k3['gp'][1] == 7 and k3['gp'][2] == '영물' and k3['gp'][3] == '유물',
              f"5부 치장은 사냥터에서 90장까지 나오고(영물 등급은 안 나옴), 영물이 6번째 등급이다 {k3['drop']} {k3['gp']}")
        check(k3['spirit'][:4] == [6, True, 4, '영물'] and k3['spirit'][4] and k3['spirit2'] != 6 and k3['kept'] and k3['bad'] == [0, 1],
              f"영물 치장 틀: 5부 치장만 그 등급이 될 수 있고(60장에서는 안 됨), 저장해도 그대로, 1~4부 치장은 영물이 될 수 없다 {k3['spirit']} {k3['spirit2']} {k3['kept']} {k3['bad']}")
        check(k3['avk'][0] == k3['avk'][1] and k3['avk'][2] == '물결 무늬 망토' and k3['avk'][3] == 3 and k3['avk'][4] == '물결 망토' and k3['avk'][5] == 5 and all(k3['avt']),
              f"아바타: 키 p_wave가 더 겹치지 않고(3부 물결 무늬 망토 · 4부 물결 망토는 p_seawave), 5부 아바타 넷의 종류·세계 {k3['avk']} {k3['avt']}")
        check(k3['dex'][0] and k3['dex'][1][0] == 5 and k3['dex'][1][1] == 3 and k3['dex'][1][3] == 23 and k3['dex'][1][4] == 5 and k3['dex'][1][2] >= 4 and k3['dex'][3] == '천축의 수집가',
              f"도감 5부 줄: 펫 5·탈것 3(방울 낙타·흰 코끼리·하늘 말)·아바타·치장 23·넋 5, 별호 「천축의 수집가」 {k3['dex']} {k3['parts']}")
        # 4) 저장했다 다시 불러와도 그대로, 새 그림이 모두 그려진다
        k4 = await kp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {};
          for (const k of ['eaglet']) { const i = G.PETS.findIndex(p => p.draw === k); S.pets.lv[i] = Math.max(1, S.pets.lv[i] || 0); }
          S.mount.own.camel = 1; S.soul.own.jambavan = 1; S.soul.own.agastya = 1; S.av.own.c_forest = 1; S.av.own.p_lamp = 1; S.av.own.p_seawave = 1;
          const re = G.mergeState(JSON.parse(JSON.stringify(S)));
          out.re = [re.pets.lv[G.PETS.findIndex(p => p.draw === 'eaglet')] > 0, !!re.mount.own.camel, !!re.mount.own.welephant, !!re.soul.own.jatayu, !!re.soul.own.jambavan, !!re.soul.own.agastya, !!re.av.own.c_forest, !!re.av.own.p_lamp, !!re.av.own.p_seawave];
          // 2026-11-29 6부: 5부 몫(8~10)만 본다. 새벽 장닭(부 11, 버들골)이 더해져 `>= 8`만으로는 여섯 마리가 됨
          const NP = G.PETS.map((p, i) => [p, i]).filter(([p]) => p.part >= 8 && p.part <= 10);
          out.pets = NP.map(([p, i]) => G.petSprite(i, 0).width > 0 && G.petSprite(i, 1).width > 0 && G.petImg(i).length > 100);
          out.mounts = ['camel', 'welephant'].map(k => G.mountSprite(k, 0, false).width > 0 && G.mountSprite(k, 1, true).width > 0 && G.mountImg(k).length > 100);
          out.souls = ['jatayu', 'savitri', 'nachiketa', 'jambavan', 'agastya'].map(k => G.soulSprite(k, 0).width > 0 && G.soulSprite(k, 3, true).width > 0 && G.soulImg(k).length > 100);
          out.defs = G.PETS.filter(p => p.part >= 8 && p.part <= 10).map(p => [p.draw, p.type, p.g, p.part, !!p.story].join(':'));
          out.mts = ['camel', 'welephant'].map(k => { const m = G.MT[k]; return [m.g, m.pt, m.src, m.cost || 0, Object.keys(m.ab).join('+')].join(':'); });
          out.sls = ['jatayu', 'savitri', 'nachiketa', 'jambavan', 'agastya'].map(k => { const x = G.SL[k]; return [x.g, x.kind, x.v, x.pt, !!x.mob].join(':'); });
          out.bond = ['jatayu', 'savitri', 'nachiketa', 'jambavan', 'agastya'].map(k => (G.SOUL_BOND && G.SOUL_BOND[k] || []).length);
          return out; }""")
        check(all(k4['re']), f"저장했다 불러와도 5부 물건이 그대로 {k4['re']}")
        check(all(k4['pets']) and len(k4['pets']) == 5 and all(k4['mounts']) and all(k4['souls']), f"새 펫 다섯·탈것 둘·넋 다섯 그림이 오류 없이 그려진다 {k4['pets']} {k4['mounts']} {k4['souls']} {k4['defs']} {k4['mts']} {k4['sls']} {k4['bond']}")
        # 5) 싸움에 데려가 돌려 본다: 새 펫(독수리·코끼리·공작) · 낙타 · 새·곰 넋 부름 · 아가스티아
        k5 = await kp.evaluate(r"""(arg) => { const [save, LOAD] = arg; const G = window.__game, S = G.S, out = {}; eval('(' + LOAD + ')')(save); G.mountCatchUp();
          for (const d of ['mongoose', 'peacock', 'babyele', 'squirrel', 'eaglet']){ const i = G.PETS.findIndex(p => p.draw === d); S.pets.lv[i] = 3; }
          G.petEquip(G.PETS.findIndex(p => p.draw === 'eaglet')); G.petEquip(G.PETS.findIndex(p => p.draw === 'peacock')); G.petEquip(G.PETS.findIndex(p => p.draw === 'mongoose'));
          S.mount.own.camel = 1; S.soul.own.jambavan = 1; S.soul.own.agastya = 1; G.rideMount('camel');
          S.soul.eq = ['jatayu', 'jambavan']; G.refreshStats(); S.mode = 'auto';
          let err = 0; G.quiet = true;
          for (let i = 0; i < 200; i++) G.update(0.05);
          out.pets = [0, 1, 2].map(t => G.S.petEq[['atk', 'def', 'sup'][t]]);
          for (const k of ['jatayu', 'jambavan', 'savitri', 'nachiketa', 'agastya']){ try { S.soul.own[k] = 1; G.soulAct(k, true); for (let i = 0; i < 40; i++) G.update(0.05); } catch (e) { err++; out.err = String(e); } }
          out.err = err; out.hp = isFinite(G.hero.hp) && G.ST.atk > 0; out.ride = S.mount.ride; out.rid = G.rideAb ? 1 : 0;
          return out; }""", [i5b, LOADK])
        check(k5['err'] == 0 and k5['hp'] and k5['ride'] == 'camel', f"새 펫·낙타를 데리고 싸우고 새·곰·성자 넋을 불러도 오류가 없다 {k5}")
        # 캡처: 새 펫 다섯·탈것 둘(용사가 탄 모습)·넋 부름 다섯·아바타 넷
        await kp.evaluate(r"""() => { const G = window.__game; G.closePage(); G.quiet = false; document.querySelectorAll('.sheet5').forEach(e => e.remove());
          const el = document.createElement('div'); el.className = 'sheet5'; el.style.cssText = 'position:fixed;inset:0;z-index:99;background:#1a1a2e;display:flex;flex-wrap:wrap;gap:12px;padding:16px;align-content:flex-start;color:#fff;font:12px sans-serif';
          const add = (src, label, w) => { const d = document.createElement('div'); d.style.cssText = 'text-align:center;width:' + (w || 150) + 'px'; d.innerHTML = '<img style="image-rendering:pixelated;width:' + (w || 150) + 'px;height:auto;background:#2a2a44;border-radius:8px" src="' + src + '"><div>' + label + '</div>'; el.appendChild(d); };
          for (const [p, i] of G.PETS.map((p, i) => [p, i]).filter(([p]) => p.part >= 8)) add(G.petImg(i), p.name, 120);
          for (const k of ['camel', 'welephant']) add(G.mountImg(k), G.MT[k].name, 190);
          for (const k of ['jatayu', 'jambavan']) add(G.soulImg(k), G.SL[k].name, 110);
          document.body.appendChild(el); }""")
        await kp.wait_for_timeout(300)
        await kp.screenshot(path=str(OUT / '51a_5부_펫_탈것_넋_그림.png'))
        await kp.evaluate("() => { document.querySelectorAll('.sheet5').forEach(e => e.remove()); }")
        for mk in ('camel', 'welephant'):
            await kp.evaluate(r"""(mk) => { const G = window.__game, S = G.S; G.quiet = false; G.closePage(); G.endCut && G.endCut(); S.mount.own.camel = 1; S.mount.own.welephant = 1; G.rideMount(''); G.rideMount(mk); G.refreshStats(); S.mode = 'semi'; S.soul.eq = []; G.mobs.length = 0; G.hero.hp = G.ST.maxHp; S.petEq = {atk:-1, def:-1, sup:-1}; G.texts && (G.texts.length = 0);
              for (let i = 0; i < 20; i++) G.update(0.05); G.mobs.length = 0; G.hero.goal = null; }""", mk)
            await kp.wait_for_timeout(1200)
            await kp.screenshot(path=str(OUT / f'51b_5부_탈것_{mk}.png'), clip={'x': 350, 'y': 140, 'width': 200, 'height': 140})
        for sk in ('jatayu', 'jambavan', 'savitri', 'nachiketa', 'agastya'):
            await kp.evaluate(r"""(sk) => { const G = window.__game, S = G.S; G.quiet = false; G.closePage(); G.rideMount(''); S.soul.own[sk] = 1; S.soul.eq = [sk]; G.refreshStats(); S.mode = 'auto'; G.soulG = 100; G.castSoul(false); G.update(0.05); }""", sk)
            await kp.wait_for_timeout(900)
            await kp.screenshot(path=str(OUT / f'51c_5부_넋부름_{sk}.png'))
        # 아바타 넷: 용사(전직 없는 모습)에게 입혀 앞·뒤로 크게
        await kp.evaluate(r"""() => { const G = window.__game, S = G.S; G.quiet = false; G.closePage(); document.querySelectorAll('.sheet5').forEach(e => e.remove());
          const el = document.createElement('div'); el.className = 'sheet5'; el.style.cssText = 'position:fixed;inset:0;z-index:99;background:#3a3a5a;display:flex;flex-wrap:wrap;gap:10px;padding:14px;align-content:flex-start;color:#fff;font:12px sans-serif';
          const add = (cv, label) => { const d = document.createElement('div'); d.style.cssText = 'text-align:center;width:140px'; const im = document.createElement('img'); im.src = cv.toDataURL(); im.style.cssText = 'image-rendering:pixelated;width:140px;height:auto;background:#2a2a44;border-radius:8px'; d.appendChild(im); const t = document.createElement('div'); t.textContent = label; d.appendChild(t); el.appendChild(d); };
          for (const [k, ex] of [['c_forest', {costume:'c_forest'}], ['c_lanka', {costume:'c_lanka'}], ['c_sumeru', {costume:'c_sumeru'}], ['p_lamp', {cape:'p_lamp'}]]){
            for (const dir of ['right', 'up']) add(G.personSprite('musa', S.look, 2, 2, dir, 0, false, Object.assign({job:0}, ex)).base || G.personSprite('musa', S.look, 2, 2, dir, 0, false, Object.assign({job:0}, ex)), G.AV[k].name + (dir === 'up' ? ' (뒤)' : ''));
          }
          document.body.appendChild(el); }""")
        await kp.wait_for_timeout(400)
        await kp.screenshot(path=str(OUT / '51d_5부_아바타_넷.png'))
        await kp.evaluate("() => { document.querySelectorAll('.sheet5').forEach(e => e.remove()); }")
        # 부별 탭: 펫·넋 화면의 「5부」 탭에 새것이 보인다
        await kp.evaluate("() => { const G = window.__game; G.quiet = false; G.equipAvatar && G.equipAvatar(''); }")
        await tab(kp, 'pet')
        await kp.wait_for_timeout(500)
        k6 = await kp.evaluate(r"""() => { const t = [...document.querySelectorAll('[data-ptab]')].map(b => b.dataset.ptab), n = [...document.querySelectorAll('#page [data-part="5"]')].filter(e => !e.classList.contains('part-off')).length; return {tabs:t, n5:document.querySelectorAll('#page [data-part="5"]').length, shown:n}; }""")
        await kp.click('[data-ptab="5"]')
        await kp.wait_for_timeout(300)
        k6b = await kp.evaluate(r"""() => ({shown:[...document.querySelectorAll('#page [data-part="5"]')].filter(e => !e.classList.contains('part-off')).length, hidden:[...document.querySelectorAll('#page [data-part="4"]')].filter(e => !e.classList.contains('part-off')).length})""")
        await kp.screenshot(path=str(OUT / '51e_5부_펫_탭.png'))
        check('5' in k6['tabs'] and k6b['shown'] >= 5 and k6b['hidden'] == 0, f"[펫]의 「5부」 탭에 새 펫이 보인다(4부 것은 가려진다) {k6} {k6b}")
        await kp.evaluate("() => { const G = window.__game; G.closePage(); }")
        await tab(kp, 'skill')
        await kp.wait_for_timeout(300)
        k7 = await kp.evaluate(r"""() => { const b = document.querySelector('#kv-soul'); if (b) b.click(); return !!b; }""")
        await kp.wait_for_timeout(500)
        k7b = await kp.evaluate(r"""() => { const t = [...document.querySelectorAll('[data-ptab]')].map(b => b.dataset.ptab); const sel = document.querySelector('[data-ptab="5"]'); if (sel) sel.click(); return {t, n:[...document.querySelectorAll('#page [data-part="5"]')].filter(e => !e.classList.contains('part-off')).length}; }""")
        await kp.wait_for_timeout(300)
        await kp.screenshot(path=str(OUT / '51f_5부_넋_탭.png'))
        check(k7 and '5' in k7b['t'] and k7b['n'] >= 5, f"[기술]의 넋 화면 「5부」 탭에 새 넋 다섯이 보인다 {k7b}")
        await kp.evaluate("() => { const G = window.__game; G.closePage(); }")
        await ctxK.close()

        # @@END-C
        # @@TEST-D (갈래 D의 자동 점검 대목은 이 줄 바로 아래에 — 다른 갈래와 합칠 때 부딪히지 않게)
        # 9-24) 물의 신화 9-24단계: 천공의 탑 401~500층(수미산)·영물 장비·하늘 말·독수리 왕의 날개·수미를 오른 자 + 태초의 신 · 참모습(물/불 두 모습·전멸기 넷)
        t4 = json.loads((ROOT / 'tools' / 'beta_saves' / '70_musa_sea3_end.json').read_text(encoding='utf-8'))['save']
        t5a = json.loads((ROOT / 'tools' / 'beta_saves' / '80_musa_ind1_end.json').read_text(encoding='utf-8'))['save']
        t5b = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        ctxW = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        wp = await ctxW.new_page()
        watch(wp, errors, '9-24 ')
        await fresh(wp)
        await signup(wp, 'tw24test', 'abcd', '수미용사')
        LOADW = r"""(save) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); G.hideModal && G.hideModal(); if (G.raid) G.raidEnd(false);
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '수미용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.refreshStats(); }"""
        # 1) 4부 끝 용사: 탑은 400층에서 멈추고 참모습·5부 이정표는 안 보인다
        await wp.evaluate("(a) => { const [save, L] = a; eval('(' + L + ')')(save); }", [t4, LOADW])
        w1 = await wp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.wipeOff = true;
          out.w = S.world; out.cap = G.towerCap(); S.tower.best = 400; S.tower.n = 0; out.start = G.startTower(); out.trueOpen = G.trueOpen();
          out.mile = [G.TOWER_MILE[400].mount, G.TOWER_MILE[450].av, G.TOWER_MILE[500].mount, G.TOWER_MILE[500].title];
          out.titles = G.TITLES.filter(t => t.k === 'sumeru' || t.k === 'trueform').map(t => !!(t.hide && t.hide()));
          delete S.mount.own.yongma; G.mountCatchUp(); out.back = [!!S.mount.own.yongma, !!S.mount.own.skyhorse, !!S.av.own.w_eagle];
          out.mg = G.MOUNT_G.length; return out; }""")
        check(w1['w'] == 7 and w1['cap'] == 400 and w1['start'] is False and w1['trueOpen'] is False and w1['mile'] == ['yongma', 'w_eagle', 'skyhorse', 'sumeru'] and w1['titles'] == [True, True] and w1['back'] == [True, False, False] and w1['mg'] == 7,
              f"4부 끝 용사: 탑은 400층에서 멈추고(401층 못 감) 참모습·5부 별호는 안 보이며, 400층 이정표만 되찾는다 {w1}")
        await wp.evaluate("() => window.__game.buildTab('tower')")
        w1b = await wp.evaluate("() => ({tr: !!document.querySelector('[data-tr-go]'), tc: !!document.querySelector('[data-tc-go]'), cards: [...document.querySelectorAll('#twSide .ct')].map(e => e.textContent)})")
        check(not w1b['tr'] and w1b['tc'], f"4부 끝 [천공의 탑] 화면에는 참모습 칸이 없다 {w1b['cards']}")
        await wp.evaluate("() => window.__game.closePage()")
        # 2) 5부 용사(란카 길 끝): 401층부터 — 보스는 5부 몬스터·10층마다 영물·5층마다 호박석·이정표
        await wp.evaluate("(a) => { const [save, L] = a; eval('(' + L + ')')(save); }", [t5a, LOADW])
        w2 = await wp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.wipeOff = true;
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          out.w = S.world; out.cap = G.towerCap(); out.max = G.TOWER.max;
          out.ws = [400, 401, 430, 431, 460, 461, 488, 489, 500].map(f => G.towerWS(f));
          const types = {}; for (let f = 401; f <= 500; f++){ const B = G.towerBoss(f); types[B.type] = 1; if (!B.name) out.noName = f; } out.types = Object.keys(types).sort();
          out.rw = [405, 410, 450, 480, 500].map(f => G.towerRewardText(f).join('|'));
          S.tower.best = 400; S.tower.n = 0; out.start = G.startTower(); out.info = G.raid ? [G.raid.info.f, G.raid.info.label, G.raid.info.ref, isFinite(G.raid.boss.maxHp) && G.raid.boss.maxHp > 0] : null;
          G.raid.boss.hp = 1; run(8, () => !G.raid); out.b401 = S.tower.best;
          const sp0 = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0), raw0 = S.amber.raw.slice();
          S.tower.best = 404; S.tower.n = 0; G.startTower(); G.raid.boss.hp = 1; run(8, () => !G.raid); out.b405 = S.tower.best; out.amb = S.amber.raw.map((x, i) => x - raw0[i]);
          S.tower.best = 409; G.startTower(); out.gate = [G.raid.info.gate, G.raid.info.wipe]; G.raid.boss.hp = 1; run(8, () => !G.raid); out.b410 = S.tower.best; out.sp = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0) - sp0;
          S.tower.best = 419; G.startTower(); G.raid.boss.hp = 1; run(8, () => !G.raid); out.b420 = S.tower.best; out.sp2 = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0) - sp0;
          S.tower.best = 449; G.startTower(); G.raid.boss.hp = 1; run(8, () => !G.raid); out.b450 = S.tower.best; out.eagle = !!S.av.own.w_eagle;
          S.tower.best = 499; G.startTower(); G.raid.boss.hp = 1; run(8, () => !G.raid); out.b500 = S.tower.best; out.horse = !!S.mount.own.skyhorse; G.titleCheck(); out.title = !!S.title.own.sumeru; out.more = G.startTower();
          out.trueOpen = G.trueOpen();
          const cv = document.createElement('canvas'); cv.width = 480; cv.height = 640; G.drawTowerArt(cv, 450); G.drawTowerArt(cv, 500); G.drawTowerArt(cv, 400); out.artOk = true;
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.tower.best, !!re.mount.own.skyhorse, !!re.av.own.w_eagle, !!re.title.own.sumeru];
          delete S.mount.own.skyhorse; delete S.av.own.w_eagle; G.mountCatchUp(); out.back = [!!S.mount.own.skyhorse, !!S.av.own.w_eagle];
          return out; }""")
        check(w2['w'] == 9 and w2['cap'] == 500 and w2['max'] == 500 and w2['ws'][0] == [7, 83] and w2['ws'][1] == [8, 44] and w2['ws'][3][0] == 9 and w2['ws'][5][0] == 10 and w2['ws'][8] == [10, 94] and 'noName' not in w2,
              f"5부 용사: 탑이 500층까지(401층 = 란카 길 → 젖의 바다 → 수미산 띠) {w2['cap']} {w2['ws']}")
        check({'ravana', 'kumbha', 'rahu', 'mara', 'asura', 'king4'} <= set(w2['types']) and not ({'tiger', 'oni', 'dokkaebi'} & set(w2['types'])), f"401~500층 보스는 5부 몬스터가 돌아가며 나온다 {w2['types']}")
        check(w2['start'] is True and w2['info'] and w2['info'][0] == 401 and w2['info'][1] == '천공의 탑 401층' and w2['info'][3] and w2['b401'] == 401, f"5부 용사는 401층에 도전하고 이긴다 {w2['info']} {w2['b401']}")
        check(w2['b405'] == 405 and sum(w2['amb']) == 4 and w2['gate'] == [True, True] and w2['b410'] == 410 and w2['sp'] == 1 and w2['sp2'] == 2 and '호박석' in w2['rw'][0] and '영물' in w2['rw'][1] and '영물' in w2['rw'][3],
              f"5로 끝나는 층은 호박석, 10층마다 문지기(전멸기)와 영물 장비 하나(깃든 짐승 무작위) {w2['amb']} {w2['sp']} {w2['sp2']} {w2['b420']} {w2['rw'][:2]}")
        check(w2['b450'] == 450 and w2['eagle'] and w2['b500'] == 500 and w2['horse'] and w2['title'] and w2['more'] is False and w2['artOk'] and w2['re'] == [500, True, True, True] and w2['back'] == [True, True]
              and '독수리 왕의 날개' in w2['rw'][2] and '하늘 말' in w2['rw'][4] and '수미를 오른 자' in w2['rw'][4],
              f"450층 독수리 왕의 날개 · 500층 하늘 말·별호 「수미를 오른 자」, 저장·불러오기·되찾기가 맞다 {w2['rw'][2]} {w2['rw'][4]} {w2['re']} {w2['back']}")
        check(w2['trueOpen'] is True, "500층을 올라야 참모습이 열린다(이정표 층에서 올린 뒤 열림)")
        # 2b) 캡처: 탑 화면(401층대 그림)
        await wp.evaluate("() => { const G = window.__game, S = G.S; S.tower.best = 432; S.tower.n = 0; G.closePage(); }")
        await wp.evaluate("() => window.__game.buildTab('tower')")
        await wp.wait_for_timeout(500)
        w2b = await wp.evaluate("() => ({cards: [...document.querySelectorAll('#twSide .ct')].map(e => e.textContent), tr: !!document.querySelector('[data-tr-go]'), dis: !!(document.querySelector('[data-tr-go]') || {}).disabled})")
        check(w2b['tr'] and w2b['dis'] and any('참모습' in c for c in w2b['cards']), f"5부 [천공의 탑] 화면에 참모습 칸이 있고 500층 전엔 잠겨 있다 {w2b['cards']}")
        await wp.screenshot(path=str(OUT / '9-24a_탑_수미산_432층.png'))
        await wp.evaluate("() => { const G = window.__game; G.S.tower.best = 478; G.closePage(); }")
        await wp.evaluate("() => window.__game.buildTab('tower')")
        await wp.wait_for_timeout(500)
        await wp.screenshot(path=str(OUT / '9-24b_탑_수미산_478층.png'))
        await wp.evaluate("() => window.__game.closePage()")
        # 2c) 캡처: 하늘 말을 탄 용사 · 독수리 왕의 날개
        await wp.evaluate(r"""() => { const G = window.__game, S = G.S; S.tower.best = 500; G.mountCatchUp(); S.mount.ride = 'skyhorse'; S.av.wing = ''; G.refreshStats(); G.closePage(); }""")
        await wp.wait_for_timeout(700)
        await wp.screenshot(path=str(OUT / '9-24c_하늘말_탄_용사.png'))
        await wp.evaluate(r"""() => { const G = window.__game, S = G.S; S.mount.ride = ''; S.av.wing = 'w_eagle'; G.refreshStats(); }""")
        await wp.wait_for_timeout(700)
        await wp.screenshot(path=str(OUT / '9-24d_독수리왕의날개.png'))
        await wp.evaluate(r"""() => { const G = window.__game, S = G.S; S.av.wing = 'w_waterfire'; S.mount.ride = 'skyhorse'; G.refreshStats(); }""")
        await wp.wait_for_timeout(700)
        await wp.screenshot(path=str(OUT / '9-24e_물불의날개_하늘말.png'))
        await wp.evaluate(r"""() => { const G = window.__game, S = G.S; S.mount.ride = ''; S.av.wing = ''; G.refreshStats(); }""")
        # 2d) 캡처(확대): 하늘 말(일곱 머리) · 독수리 왕의 날개 · 물불의 날개 — 그림이 작아서 확대 판을 따로
        await wp.evaluate(r"""() => { const G = window.__game, S = G.S; G.closePage();
          const box = document.createElement('div'); box.id = 'zoomBox'; box.style.cssText = 'position:fixed;left:0;top:0;right:0;bottom:0;z-index:99999;background:#1c2038;display:flex;gap:14px;align-items:center;justify-content:center;flex-wrap:wrap;padding:10px';
          const add = (src, w, h, cap) => { const d = document.createElement('div'); d.style.cssText = 'text-align:center;color:#fff;font:700 12px sans-serif'; const im = document.createElement('img'); im.src = src; im.style.cssText = `width:${w}px;height:${h}px;image-rendering:pixelated;background:#3a4a78;border-radius:8px`; d.append(im, document.createElement('br'), cap); box.append(d); };
          add(G.mountImg('skyhorse'), 256, 192, '하늘 말(일곱 머리 말)');
          const ls = (dir, wing) => { const sp = G.personSprite(S.cls, S.look, 4, 4, dir, 0, false, {wing}); const c = document.createElement('canvas'); c.width = sp.width; c.height = sp.height; c.getContext('2d').drawImage(sp, 0, 0); return c.toDataURL(); };
          add(ls('right', 'w_eagle'), 150, 150, '독수리 왕의 날개(앞)'); add(ls('up', 'w_eagle'), 150, 150, '독수리 왕의 날개(뒤)'); add(ls('up', 'w_waterfire'), 150, 150, '물불의 날개(뒤)');
          document.body.appendChild(box); }""")
        await wp.wait_for_timeout(500)
        await wp.screenshot(path=str(OUT / '9-24h_하늘말_날개_확대.png'))
        await wp.evaluate("() => document.getElementById('zoomBox').remove()")
        # 3) 참모습: 5부 끝 용사 — 500층을 올라야 열리고, 물/불 두 모습·전멸기 넷·이기면 날개·별호·주간 상자(한 번)
        await wp.evaluate("(a) => { const [save, L] = a; eval('(' + L + ')')(save); }", [t5b, LOADW])
        w3 = await wp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.wipeOff = false; G.trueForce = false; S.inv.potion = 999; S.inv.elixir = 99;
          out.w = S.world; S.tower.best = 499; out.closed = [G.trueOpen(), G.startTrue()]; S.tower.best = 500; S.tower.tn = 0; S.tower.tday = ''; S.tower.trueWin = 0; S.tower.tweek = '';
          out.open = G.trueOpen(); out.left0 = G.trueLeft(); out.start = G.startTrue(); const R = G.raid, B = R && R.boss;
          out.info = R ? [R.info.taecho, R.info.tru, R.info.wipes.length, R.limit, R.info.tf, B.name, B.color, B.wipeKey] : null; out.left1 = G.trueLeft();
          // 물 모습: 붉은 칸이 판 한 줄을 쓴다(sweep)
          const P = {n:0}; B.pat = B.pat || {stg:100, cd:99, tel:null, grogT:0, n:0, wipes:[]}; let sweep = 0;
          for (let i = 0; i < 40; i++){ B.pat.tel = null; B.pat.n = i; G.patTiles && G.patTiles(B, B.pat); const t = B.pat.tel; if (t && t.shape === 'sweep' && t.set.size >= 24) sweep++; } out.sweep = sweep; B.pat.tel = null;
          // 두 모습: formT를 줄여 바꿔 본다
          for (let i = 0; i < 20; i++) G.update(0.05);   // 등장(0.6초)이 끝나야 모습이 바뀐다
          const seen = [R.info.tf]; const names = [B.name];
          for (let k = 0; k < 3; k++){ R.formT = 0.05; for (let i = 0; i < 8; i++) G.update(0.05); seen.push(R.info.tf); names.push(B.name); }
          out.seen = seen; out.names = names; out.fireGen = [];
          R.info.tf = 'fire'; G.trueForm(R, true); out.fireGen.push(R.genT <= G.TRUEF.genFire + 1e-9, B.wipeKey, B.color);
          R.info.tf = 'water'; G.trueForm(R, true); out.waterWipe = B.wipeKey; out.waterName = B.name;
          // 전멸기 네 번(체력 80·60·40·20%)
          let n = 0; R.formT = 99; R.boss.hp = R.boss.maxHp;
          for (const th of [0.79, 0.59, 0.39, 0.19]){ R.boss.hp = R.boss.maxHp * th; let ok = false; for (let i = 0; i < 400 && G.raid; i++){ G.update(0.05); if (R.wipe && R.wipe.st === 1 && (R.wipe.i || 0) === n) ok = true; if (R.wipe && R.wipe.st >= 4) break; } if (ok) n++; }
          out.wipes = n;
          R.boss.hp = 0.0001; if (R.wipe) R.wipe = {st:4, i:9}; for (let i = 0; i < 200 && G.raid; i++) G.update(0.05);
          out.win = S.tower.trueWin; out.wing = !!S.av.own.w_waterfire; G.titleCheck(); out.title = !!S.title.own.trueform; out.week = S.tower.tweek !== '';
          out.sp = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0);
          // 두 번째 이김: 날개·별호는 한 번, 주간 상자도 한 번(그다음은 보석)
          const g0 = S.gems; S.tower.tn = 0; G.startTrue(); G.raid.boss.hp = 0.0001; G.raid.wipe = {st:4, i:9}; for (let i = 0; i < 200 && G.raid; i++) G.update(0.05);
          out.win2 = S.tower.trueWin; out.gems2 = S.gems > g0; out.sp2 = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0);
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.tower.trueWin, re.tower.tweek === S.tower.tweek, re.tower.tn, !!re.av.own.w_waterfire];
          return out; }""")
        check(w3['w'] == 10 and w3['closed'] == [False, False] and w3['open'] is True and w3['left0'] == 2 and w3['start'] is True and w3['left1'] == 1 and w3['info'] and w3['info'][:5] == [True, True, 4, 240, 'water'] and w3['info'][5] == '태초의 신 · 물' and w3['info'][7] == 'tide',
              f"참모습: 500층 전엔 못 하고, 열리면 4인 240초·전멸기 네 번·물 모습으로 시작하고 하루 두 번이다 {w3['info']} {w3['closed']}")
        check(w3['seen'] == ['water', 'fire', 'water', 'fire'] and w3['names'][1] == '태초의 신 · 불' and w3['names'][2] == '태초의 신 · 물' and w3['fireGen'][0] and w3['fireGen'][1] == 'fire' and w3['waterWipe'] == 'tide' and w3['waterName'] == '태초의 신 · 물' and w3['sweep'] >= 12,
              f"물과 불 두 모습을 오가고(이름·색·전멸기 원소·불은 창세의 빛이 잦음), 물 모습엔 붉은 칸이 판 한 줄을 쓴다 {w3['seen']} {w3['names']} {w3['fireGen']} 쓸기 {w3['sweep']}/40")
        check(w3['wipes'] == 4, f"전멸기가 체력 80·60·40·20%에서 네 번 온다 {w3['wipes']}")
        check(w3['win'] == 1 and w3['wing'] and w3['title'] and w3['week'] and w3['sp'] >= 1 and w3['win2'] == 2 and w3['gems2'] and w3['sp2'] == w3['sp'] and w3['re'][0] == 2 and w3['re'][1] and w3['re'][3],
              f"이기면 날개 「물불의 날개」·별호·상위 엔드 상자(영물 장비 포함)는 처음 한 번, 두 번째는 보석뿐이고 저장에 남는다 {w3['win']} {w3['sp']} {w3['sp2']} {w3['re']}")
        # 3b) 상위 엔드 상자 내용: 영물 장비 + 영물 치장 또는 전설 장신구
        w3b = await wp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {sp:0, skin:0, acc:0, bad:0}; G.skSpirit = 1e6; const it0 = Object.values(S.skin.eq).concat(S.skin.inv).filter(x => x.g === 6).length;
          for (let i = 0; i < 60; i++){ const t = G.endBox2(); if (!t.includes('영물 ')) out.bad++; if (t.includes('영물 치장')) out.skin++; else if (t.includes('전설 ')) out.acc++; else out.bad++; }
          G.skSpirit = null; out.items = Object.values(S.skin.eq).concat(S.skin.inv).filter(x => x.g === 6).length - it0; return out; }""")
        check(w3b['bad'] == 0 and w3b['skin'] > 5 and w3b['acc'] > 5 and w3b['items'] == w3b['skin'], f"상위 엔드 상자: 영물 장비 + (영물 치장 | 전설 장신구) {w3b}")
        # 3c) 캡처: 참모습 싸움 — 물 모습 · 불 모습
        await wp.evaluate(r"""() => { const G = window.__game, S = G.S; G.wipeOff = true; G.quiet = true; S.tower.tn = 0; S.inv.potion = 999; G.startTrue(); G.raid.boss.hp = G.raid.boss.maxHp = 1e30; G.raid.formT = 99; }""")
        await wp.wait_for_timeout(2800)
        await wp.screenshot(path=str(OUT / '9-24f_참모습_물.png'))
        await wp.evaluate(r"""() => { const G = window.__game; G.raid.info.tf = 'fire'; G.trueForm(G.raid, true); G.raid.genT = 0.3; }""")
        await wp.wait_for_timeout(1300)
        await wp.screenshot(path=str(OUT / '9-24g_참모습_불.png'))
        await wp.evaluate("() => { const G = window.__game; if (G.raid) G.raidEnd(false); }")
        # @@END-D
        # @@TEST-E (갈래 E의 자동 점검 대목은 이 줄 바로 아래에 — 다른 갈래와 합칠 때 부딪히지 않게)
        # 9-25) 물의 신화 9-25단계: 영물 등급(5부 장비 24~27)·깃든 짐승 2·3·5칸·천축 향목(m4)·조합식 13~15단계·세트 「란카」「수미」 — 4부 용사에게는 안 보임
        sea25 = json.loads((ROOT / 'tools' / 'beta_saves' / '70_musa_sea3_end.json').read_text(encoding='utf-8'))['save']
        ind25 = json.loads((ROOT / 'tools' / 'beta_saves' / '80_musa_ind1_end.json').read_text(encoding='utf-8'))['save']
        ind25b = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        ctxS = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        sp = await ctxS.new_page()
        watch(sp, errors, '9-25 ')
        await fresh(sp)
        await signup(sp, 'sptest', 'abcd', '영물용사')
        LOAD25 = r"""(save) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '영물용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); }"""
        # --- 4부 끝 용사: 영물·향목·13단계·새 세트가 안 보이고, 영물은 안 떨어진다
        await sp.evaluate(LOAD25, sea25)
        s0 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.spiritLuck = 1e6; G.spiritForce = false;
          out.open = [G.spiritOpen(), G.matW(), S.world]; out.mats = G.matShown().map(m => m.k).join(','); out.cap = G.craftCap();
          S.craft.w.t = 12; S.craft.w.e = 'power'; out.max = !!G.craftNeed('w').max;
          out.drop = G.spiritGearDrop('gate'); out.sets = G.SETS.filter(G.setShown).map(t => t.k).filter(k => k === 'lanka' || k === 'sumeru');
          S.stage = 9; S.autoBoss = false; const own0 = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0); G.bossWin(); out.gate = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0) - own0;
          const info = G.seaRaidInfo(S.world, 0); S.raid.tk = 3; const rw = G.raidReward(info); out.raid = rw.items.filter(r => r.it >= 24).length;
          out.fx = Object.keys(G.spiritSum().fx).length; G.spiritLuck = null; return out; }""")
        check(s0['open'] == [False, 3, 7] and 'm4' not in s0['mats'] and s0['cap'] == 12 and s0['max'] and s0['drop'] is None and not s0['sets'] and s0['gate'] == 0 and s0['raid'] == 0 and s0['fx'] == 0,
              f"4부 끝 용사에게는 영물·천축 향목·13단계·란카/수미 세트가 안 보이고 영물이 안 떨어진다 {s0}")
        await tab(sp, 'gear')
        await sp.click('#seg-weapon')
        await sp.wait_for_timeout(400)
        s0b = await sp.evaluate("() => ({sp: !!document.querySelector('#spCard'), cells: document.querySelectorAll('#page .cell').length, gl: [...document.querySelectorAll('#page .gl')].map(e => e.textContent).join(',')})")
        check(not s0b['sp'] and s0b['cells'] == 24, f"4부 끝 [장비] 화면에는 깃든 짐승 칸이 없고 줄은 유물까지 여섯이다 {s0b}")
        await sp.click('#seg-set')
        await sp.wait_for_timeout(400)
        s0c = await sp.evaluate("() => document.querySelector('#setList').textContent")
        check('란카의 조합' not in s0c and '수미의 조합' not in s0c and '용궁의 조합' in s0c, "4부 끝 [세트] 화면에는 란카·수미 세트가 안 보인다")
        await sp.evaluate("() => { window.__game.closePage(); }")
        # --- 5부 용사(란카 길 끝): 향목·계승·드롭
        await sp.evaluate(LOAD25, ind25)
        s1 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          out.w = [S.world, G.matW(), G.spiritOpen(), G.MATS[G.matW()].name]; out.m3 = S.mat.m3;
          const rows = G.inhList().filter(r => r.kind === 'mat'); out.row = rows.map(r => [r.j, r.n, r.to]).join('|');
          G.inhDo(); out.after = [S.mat.m3, S.mat.m4]; out.shown = G.matShown().map(m => m.k).join(',');
          const m40 = S.mat.m4; G.gainMat(10, true); out.gain = S.mat.m4 - m40;
          out.keys = Object.keys(G.mergeState(JSON.parse(JSON.stringify(S))).mat).join(',');
          // 드롭 통계(평소 유물 I~II, 영물은 드물게)
          G.spiritLuck = null; G.spBeastForce = null; let sp = 0, bad = 0; const N = 800;
          for (let i = 0; i < N; i++){ const r = G.spiritGearDrop('raid'); if (r.it >= 24) sp++; if (!(r.it >= 24 && r.it <= 25 || r.it >= 20 && r.it <= 21)) bad++; if (r.it >= 24 && !(r.beast >= 0 && r.beast < 5)) bad++; }
          out.rate = sp / N; out.bad = bad;
          out.owned = G.ALL_SLOTS.map(k => G.spOwned(k)).reduce((a, b) => a + b, 0) === sp; G.refreshStats(); out.sync = G.ALL_SLOTS.every(k => G.spSt().pool[k].reduce((a, b) => a + b, 0) === G.spOwned(k));
          return out; }""")
        check(s1['w'] == [9, 4, True, '천축 향목'] and s1['row'].startswith('3,608,') and s1['after'] == [0, 608] and 'm4' in s1['shown'] and s1['gain'] == 10 and 'm4' in s1['keys'],
              f"5부: 지금 땅 재료는 천축 향목이고 대장장이가 용궁 진주를 1:1로 계승해 주며 향목이 모인다 {s1['w']} {s1['row']} {s1['after']} {s1['shown']} {s1['gain']}")
        check(0.04 < s1['rate'] < 0.30 and s1['bad'] == 0 and s1['owned'] and s1['sync'], f"5부 레이드 드롭: 평소 유물 I~II, 영물은 드물게(약 15%) {s1['rate']} · 짐승 정보가 가진 영물 수와 맞다 {s1['bad']} {s1['owned']} {s1['sync']}")
        s2 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          for (const k of G.ALL_SLOTS){ S.gear[k].count.fill(0, 24); S.gear[k].seen.fill(false, 24); S.spirit = null; } G.spSt(); S.equip = {weapon:21, armor:21, helm:21, shoulder:21, boots:21}; G.refreshStats();
          // 고정 운: 반드시 영물, 짐승 2(뱀)
          G.spiritLuck = 1e6; G.spBeastForce = 2; const r = G.spiritGearDrop('gate'); out.drop = [r.it >= 24, r.beast, S.gear[r.slot].count[r.it], G.spSt().pool[r.slot][2], S.equip[r.slot] === r.it, G.spBeast(r.slot)];
          // 5부 수문장 승리·레이드 보상에 붙었다
          const own0 = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0); S.stage = 9; S.autoBoss = false; G.bossWin(); out.gate = G.ALL_SLOTS.reduce((a, k) => a + G.spOwned(k), 0) - own0;
          const info = G.seaRaidInfo(S.world, 0); S.raid.tk = 3; const rw = G.raidReward(info); out.raid = rw.items.filter(x => x.it >= 24).length; out.raidBeast = rw.items.filter(x => x.it >= 24).every(x => x.beast >= 0 && x.beast < 5);
          G.spiritLuck = null; G.spBeastForce = null; return out; }""")
        check(s2['drop'] == [True, 2, 1, 1, True, 2] and s2['gate'] == 1 and s2['raid'] >= 1 and s2['raidBeast'], f"영물이 들어오면 깃든 짐승이 정해져 저장되고 5부 수문장 승리·레이드 보상에서 들어온다 {s2}")
        # --- 짐승 2·3·5칸 효과 · 켜고 끄기 · 유물보다 센 영물
        s3 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; const K = G.ALL_SLOTS;
          const put = (its, beasts) => { K.forEach((k, i) => { S.gear[k].count.fill(0, 20); S.gear[k].seen.fill(false, 20); S.gear[k].count[its[i]] = 1; S.gear[k].seen[its[i]] = true; S.equip[k] = its[i];
            S.spirit = S.spirit || {pool:{}, eq:{}}; S.spirit.pool[k] = [0, 0, 0, 0, 0]; if (its[i] >= 24){ S.spirit.pool[k][beasts[i]] = 1; S.spirit.eq[k] = beasts[i]; } else S.spirit.eq[k] = -1; }); G.refreshStats(); };
          const snap = () => ({fx:G.spiritSum().fx, n:G.spiritSum().n.join(''), hp:G.ST.maxHp, atk:G.ST.atk, def:G.seaMul('def'), skill:G.seaMul('skill'), cdmg:G.seaMul('cdmg'), spd:G.seaMul('spd'), move:G.seaMul('move'), boss:G.seaMul('boss')});
          put([23, 23, 23, 23, 23], []); out.relic = snap();
          put([24, 24, 24, 24, 24], [0, 1, 2, 3, 4]); out.diff = snap();                       // 다섯 짐승이 다 달라 효과 없음
          put([24, 24, 24, 24, 24], [0, 0, 1, 2, 3]); out.e2 = snap();                          // 코끼리 2칸
          put([24, 24, 24, 24, 24], [0, 0, 0, 1, 2]); out.e3 = snap();                          // 코끼리 3칸
          put([24, 24, 24, 24, 24], [0, 0, 0, 0, 0]); out.e5 = snap();                          // 코끼리 5칸
          put([24, 24, 24, 24, 21], [0, 0, 0, 0, 0]); out.e4 = snap();                          // 코끼리 4칸(다섯째는 유물)
          put([24, 24, 24, 24, 24], [1, 1, 1, 1, 1]); out.p5 = snap(); put([24, 24, 24, 24, 24], [2, 2, 2, 2, 2]); out.s5 = snap();
          put([24, 24, 24, 24, 24], [3, 3, 3, 3, 3]); out.m5 = snap(); put([24, 24, 24, 24, 24], [4, 4, 4, 4, 4]); out.o5 = snap();
          put([24, 24, 24, 21, 21], [1, 1, 1, 0, 0]); out.p3 = snap();
          // 같은 칸에서 짐승 바꿔 끼우기(가진 것 가운데에서만)
          put([24, 24, 24, 24, 24], [0, 1, 2, 3, 4]); S.spirit.pool.weapon[1] = 1; out.pick = [G.spPick('weapon', 1), G.spBeast('weapon'), G.spPick('weapon', 4), G.spBeast('weapon'), G.spiritSum().n.join('')];
          out.line = G.spiritLine().replace(/<[^>]+>/g, '');
          return out; }""")
        near = lambda a, b, t=0.006: abs(a - b) <= t
        r0 = s3['diff']; e5 = s3['e5']
        check(s3['diff']['fx'] == {} and s3['e2']['fx'] == {'hp': 8} and s3['e3']['fx'] == {'hp': 8, 'def': 5} and s3['e5']['fx'] == {'hp': 20, 'def': 10} and s3['e4']['fx'] == {'hp': 8, 'def': 5},
              f"깃든 짐승 2·3·5칸 효과가 켜지고(코끼리 체력 +8 · 받는 피해 −5 · 5칸 합쳐 체력 +20·받는 피해 −10) 한 칸이 모자라면 꺼진다 {s3['e2']['fx']} {s3['e3']['fx']} {s3['e4']['fx']} {s3['e5']['fx']}")
        check(near(s3['e2']['hp'] / r0['hp'], 1.08) and near(s3['e5']['hp'] / r0['hp'], 1.20) and near(s3['e5']['def'] / r0['def'], 0.90, 0.0005) and near(s3['e3']['def'] / r0['def'], 0.95, 0.0005),
              f"체력 공격력 비: 코끼리 2칸 ×1.08 · 5칸 ×1.20 · 받는 피해 ×0.90 {s3['e2']['hp'] / r0['hp']:.4f} {s3['e5']['hp'] / r0['hp']:.4f} {s3['e5']['def'] / r0['def']:.4f}")
        check(near(s3['p5']['skill'] / r0['skill'], 1.18, 0.001) and near(s3['s5']['cdmg'] / r0['cdmg'], 1.20, 0.001) and near(s3['m5']['spd'] / r0['spd'], 1.15, 0.001) and near(s3['m5']['move'] / r0['move'], 1.25, 0.001)
              and near(s3['o5']['atk'] / r0['atk'], 1.10, 0.01) and near(s3['o5']['boss'] / r0['boss'], 1.09, 0.001) and s3['p3']['n'] == '03000' and s3['p3']['fx'] == {'skill': 10},
              f"짐승마다 결이 다르다: 공작 기술 피해 · 뱀 치명타 피해 · 원숭이 공격·이동 속도 · 소 공격력·보스 피해 {s3['p5']['skill'] / r0['skill']:.3f} {s3['s5']['cdmg'] / r0['cdmg']:.3f} {s3['m5']['spd'] / r0['spd']:.3f} {s3['o5']['atk'] / r0['atk']:.3f}")
        check(s3['diff']['atk'] > s3['relic']['atk'] * 1.1 and s3['diff']['hp'] > s3['relic']['hp'] * 1.1,
              f"영물 다섯 칸을 낀 용사(짐승이 달라도)는 유물 IV 다섯 칸 때보다 공격력·체력이 오른다 공격력 ×{s3['diff']['atk'] / s3['relic']['atk']:.3f} 체력 ×{s3['diff']['hp'] / s3['relic']['hp']:.3f}")
        check(s3['pick'][:4] == [True, 1, False, 1] and s3['pick'][4] == '02111', f"같은 칸에서 가진 짐승으로 바꿔 끼운다(없는 짐승은 안 된다) {s3['pick']}")
        # --- 합성: 짐승 이어짐 · 합성 끝 · 일괄 합성·예전 저장 · 저장/불러오기
        s4 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; const k = 'weapon';
          S.gear[k].count.fill(0, 20); S.equip[k] = 21; S.spirit.pool[k] = [1, 0, 3, 0, 0]; S.spirit.eq[k] = -1; S.gear[k].count[24] = 4; S.gear[k].seen[24] = true;
          out.m1 = G.mergeOne(k, 24); out.cnt = [S.gear[k].count[24], S.gear[k].count[25]]; out.pool = S.spirit.pool[k].join(''); out.sync = S.spirit.pool[k].reduce((a, b) => a + b, 0) === G.spOwned(k);
          S.gear[k].count[27] = 4; out.top = [G.mergeOne(k, 27), G.topTier(27), G.topTier(23), G.topTier(26)];
          S.gear[k].count[23] = 4; out.relicTop = G.mergeOne(k, 23);                              // 유물 IV → 영물은 합성이 아님
          S.gear[k].count[27] = 0; S.gear[k].count[25] = 0;
          // 예전 저장(짐승 정보 없음): 영물이 있어도 저절로 정해진다
          const old = JSON.parse(JSON.stringify(S)); delete old.spirit; old.gear.helm.count[25] = 2; old.gear.helm.seen[25] = true; old.equip.helm = 25; const m = G.mergeState(old);
          out.oldPool = G.ALL_SLOTS.map(x => m.spirit.pool[x].reduce((a, b) => a + b, 0)).join(','); Object.assign(S, m); G.refreshStats(); out.oldFix = [G.spOwned('helm'), S.spirit.pool.helm.reduce((a, b) => a + b, 0), G.spBeast('helm') >= 0];
          // 아주 오래된 저장(4부 전): 새 칸이 모두 없음
          const o3 = G.mergeState({v:1, cls:'musa', level:1}); out.old3 = [JSON.stringify(o3.spirit.eq), o3.mat.m4];
          // 저장 → 불러오기
          S.gear.armor.count.fill(0, 20); S.gear.armor.count[26] = 1; S.gear.armor.seen[26] = true; S.equip.armor = 26; S.spirit.pool.armor = [0, 0, 0, 1, 0]; S.spirit.eq.armor = 3; G.refreshStats();
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [JSON.stringify(re.spirit.pool.armor), re.spirit.eq.armor, re.gear.armor.count[26], re.mat.m4];
          // 깨진 값
          const bad = G.mergeState({spirit:{pool:{weapon:'x', armor:[-5, 1e9, 'a', null]}, eq:{weapon:9, armor:'q'}}}); out.bad = [bad.spirit.pool.weapon.join(''), bad.spirit.pool.armor.join(','), bad.spirit.eq.weapon, bad.spirit.eq.armor];
          return out; }""")
        check(s4['m1'] == 1 and s4['cnt'] == [0, 1] and s4['pool'] == '00100' and s4['sync'] and s4['top'] == [0, True, True, False] and s4['relicTop'] == 0,
              f"영물끼리 합성하면 짐승이 이어지고(많은 짐승부터 재료) 영물 IV·유물 IV는 합성 끝이다 {s4['cnt']} {s4['pool']} {s4['top']} {s4['relicTop']}")
        check(s4['oldPool'] == '0,0,0,0,0' and s4['oldFix'] == [3, 3, True] and s4['old3'] == ['{"weapon":-1,"armor":-1,"helm":-1,"shoulder":-1,"boots":-1}', 0],
              f"예전 저장(짐승 정보 없음)은 영물이 있으면 저절로 짐승이 정해지고 아주 옛 저장도 깨지지 않는다 {s4['oldPool']} {s4['oldFix']} {s4['old3']}")
        check(s4['re'] == ['[0,0,0,1,0]', 3, 1, s4['re'][3]] and s4['bad'] == ['00000', '0,999,0,0,0', -1, -1], f"저장했다 불러오면 짐승 정보가 그대로 돌아오고 깨진 값은 걸러진다 {s4['re']} {s4['bad']}")
        # --- 조합식 13~15단계
        s5 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.craftLuck = 1e6;
          out.t = G.CRAFT_T.slice(12).map(T => [T.w, T.bw, T.mat, T.gear.join(':'), T.gems]); out.rate = [G.CRAFT_RATE.length, G.CRAFT_PITY.length, G.CRAFT_T.length];
          S.world = 7; out.cap = G.craftCap(); S.world = 9; out.cap9 = G.craftCap();
          S.craft.w.t = 12; S.craft.w.e = 'power'; S.craft.a.t = 12; S.craft.a.e = 'wall'; S.craft.n.t = 12; S.craft.n.e = 'cdr'; S.best.s9 = Math.max(S.best.s9 || 0, 1); S.best.s8 = Math.max(S.best.s8 || 0, 1);
          S.mat.m4 = 5000; S.gems = 1e6; const wk = 'weapon'; S.gear[wk].count.fill(0, 20); S.equip[wk] = 21; S.gear[wk].count[21] = 1; G.refreshStats();
          const n0 = G.craftNeed('w'); out.need0 = [n0.t, n0.mk, n0.g, n0.n, n0.haveGear, n0.ok, n0.rate];
          S.gear[wk].count[24] = 2; S.gear[wk].seen[24] = true; G.refreshStats(); const n1 = G.craftNeed('w'); out.need1 = [n1.haveGear, n1.ok];
          out.res = G.craft('w'); out.after = [S.craft.w.t, S.mat.m4, S.gear[wk].count[24], G.spOwned(wk)]; G.refreshStats(); out.sync = S.spirit.pool[wk].reduce((a, b) => a + b, 0) === G.spOwned(wk);
          out.name = G.craftName('w', 13) + '|' + G.craftName('a', 14) + '|' + G.craftName('n', 15);
          const na = G.craftNeed('a'); S.gear.armor.count[24] = 1; S.gear.armor.seen[24] = true; S.equip.armor = 21; G.refreshStats(); out.a = [na.t, G.craftNeed('a').haveGear];
          const nn = G.craftNeed('n'); out.nori = [nn.t, nn.gems, nn.mk]; out.nres = G.craft('n'); out.nT = S.craft.n.t;
          S.craft.w.t = 15; out.max = !!G.craftNeed('w').max; S.craft.w.t = 13; S.world = 7; out.sea = !!G.craftNeed('w').max; S.world = 9;   // 4부로 돌아가면(시험) 천축 조합식은 닫힘
          out.keep = G.craftNeed('w').mk; G.craftLuck = null;
          return out; }""")
        check(s5['t'] == [[4, 8, 1800, '6:1', 24000], [4, 9, 3000, '6:1', 36000], [4, 10, 4500, '6:2', 48000]] and s5['rate'] == [15, 15, 15] and s5['cap'] == 12 and s5['cap9'] == 15,
              f"조합식 13~15단계(재료 천축 향목·장비 영물·열림은 5부 세계마다)가 표에 있고 4부 용사는 12단계까지 {s5['t']} {s5['rate']} {s5['cap']} {s5['cap9']}")
        check(s5['need0'][:4] == [13, 'm4', 6, 1] and s5['need0'][5] is False and s5['need1'] == [2, True] and s5['res'] is True and s5['after'][0] == 13 and s5['after'][1] == 3200 and s5['after'][2] == 1 and s5['sync']
              and '천축' in s5['name'] and '보리수' in s5['name'] and s5['a'][0] == 13 and s5['nori'][0] == 13 and s5['nori'][2] == 'm4' and s5['nres'] is True and s5['nT'] == 13 and s5['max'] and s5['sea'],
              f"13단계 조합: 영물이 없으면 못 하고(영물 1개 필요) 있으면 향목 1800개와 영물 1개로 성공 · 이름·노리개(보석)·마지막 단계 · 4부로 돌아가면 닫힘 {s5['need0']} {s5['need1']} {s5['after']} {s5['name']} {s5['nori']} {s5['nT']}")
        # --- 세트 「란카」「수미」
        s6 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; S.world = 9; const K = G.ALL_SLOTS;
          out.shown = G.SETS.filter(G.setShown).map(t => t.k).filter(k => k === 'lanka' || k === 'sumeru').join(',');
          for (const k of ['weapon', 'armor']){ S.gear[k].count[24] = 1; S.gear[k].seen[24] = true; S.equip[k] = 24; } G.refreshStats();
          const T = G.SETS.find(t => t.k === 'lanka'), U = G.SETS.find(t => t.k === 'sumeru');
          out.core = [G.setCount(T), G.setCount(U)];
          S.av.own.c_lanka = 1; S.av.own.c_sumeru = 1; S.av.char = 'c_lanka'; S.pets.lv[G.PETS.findIndex(p => p.draw === 'eaglet')] = 1; S.myth.amrita = 1; S.mount.ride = ''; S.soul.own.jatayu = 1; S.soul.own.savitri = 1; S.soul.eq = ['jatayu', '']; G.refreshStats();
          out.lanka = [G.setCount(T), G.setCount(U)]; S.setPick = 'lanka'; G.refreshStats(); const s = G.setSum(); out.sum = [s.on.join(':'), s.atk, s.hp, s.boss, s.skill, s.crit];
          out.names = T.p.map(G.setPieceName).join(' / ');
          // 수미로 갈아타기(가진 아바타를 바로 입힘 — 넋·신화 보물·펫은 2026-11-17부터 가지고만 있으면 세므로 그대로)
          const w = G.pickSet('sumeru'); out.pick = [w, S.av.char, S.mount.ride, S.soul.eq.join(',')]; G.refreshStats(); const s2 = G.setSum(); out.sum2 = [s2.on.join(':'), s2.atk, s2.boss, s2.skill, s2.crit];
          // 무기가 영물이 아니면 세트가 꺼진다
          S.equip.weapon = 21; G.refreshStats(); out.off = [G.setCount(U), G.setSum().on.some(([k]) => k === 'sumeru')];
          S.equip.weapon = 24; G.refreshStats(); S.setPick = ''; G.refreshStats();
          const fx = (X, n) => { const o = {atk:0, hp:0, boss:0, skill:0, crit:0}; for (let k = 2; k <= n; k++) for (const [t, v] of Object.entries(X.fx[k] || {})) o[t] += v; return [o.atk, o.hp, o.boss, o.skill, o.crit]; };
          out.want = fx(T, 5); out.want2 = fx(U, 5); return out; }""")
        check(s6['shown'] == 'lanka,sumeru' and s6['core'] == [2, 2] and s6['lanka'] == [5, 4] and s6['sum'][0] == 'lanka,5' and all(abs(a - b) < 1e-9 for a, b in zip(s6['sum'][1:], s6['want'])),
              f"세트 「란카」: 영물 무기·갑옷 + 란카 갑옷·펫 아기 독수리 왕·자타유 넋 5조각이 맞으면 5세트 효과가 켜진다 {s6['core']} {s6['lanka']} {s6['sum']} {s6['names']}")
        check(s6['pick'][1] == 'c_sumeru' and s6['pick'][2] == '' and s6['pick'][3] == 'jatayu,' and s6['sum2'][0] == 'sumeru,5' and s6['sum2'][4] == s6['want2'][4] and s6['off'][0] == 0 and not s6['off'][1],
              f"세트 「수미」: [이 세트로]가 가진 아바타만 입히고(신화 보물·넋은 그대로 — 가지고만 있어도 셈) 5세트, 영물이 아니면 꺼진다 {s6['pick']} {s6['sum2']} {s6['off']}")
        # --- 세트 개편(2026-11-17): 탈것은 세트에서 빠지고, 변신·넋·신화 보물·펫은 가진 것으로, 아바타는 입은 것으로 센다 · 옵션 다양화 · 세트 도감 · 고삐 조각 공급
        s7 = await sp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, keep = JSON.stringify(S); G.quiet = true; S.world = 9;
          out.noMount = G.SETS.every(T => T.p.every(P => P.t !== 'mount'));
          out.kinds = [...new Set(G.SETS.flatMap(T => Object.values(T.fx).flatMap(o => Object.keys(o))))].sort().join(',');
          out.cdrSets = G.SETS.filter(T => Object.values(T.fx).some(o => o.cdr)).map(T => T.k + ':' + Object.values(T.fx).reduce((a, o) => a + (o.cdr || 0), 0));
          out.uniq = G.SETS.every(T => new Set(T.p.map(P => JSON.stringify(P))).size === 5);
          const K = G.SETS.find(t => t.k === 'kunlun'), L = G.SETS.find(t => t.k === 'lanka');
          G.giveAvatar('p_kunlun', true); G.equipAvatar('p_kunlun'); S.form.own.hwang = true; S.form.own.cheong = true; S.form.eq = 'cheong'; S.myth.elixir = 1;
          S.mount.own.girin = true; S.mount.ride = 'girin'; G.refreshStats();
          out.kGirin = G.setCount(K);                                         // 기린을 타든 말든 세트와 상관없음, 황룡은 가지고만(청룡을 낌) → 5
          S.mount.ride = ''; G.refreshStats(); out.kNone = G.setCount(K);
          delete S.form.own.hwang; S.form.eq = 'cheong'; G.refreshStats(); out.kNoForm = G.setCount(K);   // 황룡이 없으면 4
          S.form.own.hwang = true; S.myth.elixir = 0; G.refreshStats(); out.kNoMyth = G.setCount(K); S.myth.elixir = 1;   // 불사약이 없으면 4
          const ei = G.PETS.findIndex(p => p.draw === 'eaglet');
          S.av.own.c_lanka = 1; S.av.char = 'c_lanka'; S.soul.own.jatayu = 1; S.soul.eq = ['', '']; S.pets.lv[ei] = 1; G.refreshStats();
          out.lFull = G.setCount(L);                                          // 펫 보유 · 자타유 보유(안 모심) → 5
          S.av.char = ''; G.refreshStats(); out.lNoAv = G.setCount(L);         // 아바타는 입어야 → 4
          S.pets.lv[ei] = 0; G.refreshStats(); out.lNoPet = G.setCount(L);     // 펫이 없으면 3
          S.pets.lv[ei] = 1; S.setPick = ''; S.mount.ride = 'girin'; const w = G.pickSet('lanka'); G.refreshStats();
          out.pick = [w, S.av.char, S.mount.ride, S.form.eq, S.soul.eq.join(','), G.setCount(L), G.setSum().on.join(':')];
          out.names = L.p.map(G.setPieceName).join(' / ') + ' / ' + K.p.map(G.setPieceName).join(' / ');
          // 새 옵션이 실제로 들어가는지: 수미 5세트(쿨감 10%) · 란카 5세트(경험치 6% · 치명타 피해)
          const U = G.SETS.find(t => t.k === 'sumeru'); S.av.own.c_sumeru = 1; S.myth.amrita = 1; S.soul.own.savitri = 1;
          S.setPick = ''; S.mount.ride = ''; G.pickSet('jumong'); G.refreshStats(); out.base = G.setSum().on.join(':'); const cd0 = G.skCdOf(0), ex0 = G.gainMul('exp', true), cr0 = G.ST.critDmg;
          G.pickSet('sumeru'); G.refreshStats(); out.cdr = +(1 - G.skCdOf(0) / cd0).toFixed(4); out.sumOn = G.setSum().on.join(':');
          G.pickSet('lanka'); G.refreshStats(); out.exp = +(G.gainMul('exp', true) - ex0).toFixed(4); out.lOn = [G.setSum().on.join(':'), G.setSum().exp, out.base, ex0]; out.cdmgUp = G.ST.critDmg > cr0;
          // 세트 도감: 기록·받기·소급·별호
          S.setDex = {best:{}, got:{}}; S.title.own = {}; G.setSum && G.refreshStats();
          for (const T of G.SETS.filter(G.setShown)) S.setDex.best[T.k] = 5;   // 13곳을 다 채운 용사(시험)
          out.ready = G.SD_TIERS.map((x, i) => G.sdReady(i));
          const m0 = Object.keys(S.mount.own).length; out.claims = G.SD_TIERS.map((x, i) => G.sdClaim(i)); out.again = G.sdClaim(0);
          out.dexMounts = ['bulgasari', 'cheongryong'].map(k => !!S.mount.own[k]); out.dexAv = ['p_obang', 'c_dogam'].map(k => !!S.av.own[k]);
          out.titles = ['sd1', 'sd2', 'sd3', 'sd4', 'sd5'].map(k => !!S.title.own[k]); out.wfx = [G.setSum().atk, G.setSum().skill];
          G.pickSet('sumeru'); S.title.eq = 'sd5'; S.mount.ride = ''; G.rideMount('cheongryong'); G.refreshStats(); out.cdRide = +(1 - G.skCdOf(0) / cd0).toFixed(4);
          // 예전 저장(세트 도감 없음)을 불러와도 깨지지 않고, 지금 갖춤새가 도감에 바로 적힘
          const old = JSON.parse(keep); delete old.setDex; const m = G.mergeState(old); out.merged = !!(m.setDex && m.setDex.best && m.setDex.got);
          // 별호 등급
          out.rank = {step:G.TITLE_RANK.step || 0, myth:G.TITLE_RANK.myth, taecho:G.TITLE_RANK.taecho, sd5:G.TITLE_RANK.sd5, sd1:G.TITLE_RANK.sd1};
          out.span = G.titleSpan('sd5'); out.span0 = G.titleSpan('step');
          // 고삐 조각: 부상부터 단계 보스 1·수문장 3, 천계에서는 안 나옴. 별 값은 낮아짐
          S.mount.piece = 0; S.world = 3; S.stage = 5; S.maxStage = Math.max(S.maxStage, 5); G.bossWin(); out.pBoss = S.mount.piece;
          S.mount.piece = 0; S.stage = 9; G.bossWin(); out.pGate = S.mount.piece;
          S.mount.piece = 0; S.world = 2; S.stage = 5; G.bossWin(); out.pHeaven = S.mount.piece;
          out.mp = G.MOUNT_PIECE; out.star = G.MOUNT_STAR; S.mount.star.girin = 0; out.cost = G.mountStarCost(G.MOUNTS.find(m => m.k === 'girin'));
          Object.assign(S, JSON.parse(keep)); G.refreshStats(); return out; }""")
        check(s7['noMount'] and s7['uniq'] and set(s7['kinds'].split(',')) >= {'cdmg', 'cdr', 'exp', 'atk', 'boss', 'skill', 'crit'} and 3 <= len(s7['cdrSets']) <= 4 and all(int(x.split(':')[1]) <= 10 for x in s7['cdrSets']),
              f"세트 개편: 탈것 조각이 없고 조각이 겹치지 않으며, 옵션에 치명타 피해·쿨감·경험치가 섞이고 쿨감 세트는 서너 개(5세트 10% 이하) {s7['kinds']} {s7['cdrSets']}")
        check(s7['kGirin'] == 5 and s7['kNone'] == 5 and s7['kNoForm'] == 4 and s7['kNoMyth'] == 4,
              f"곤륜 세트: 탈것과 상관없이 망토·황룡(가지고만)·불사약(가지고만)으로 5조각 {s7['kGirin']} {s7['kNone']} {s7['kNoForm']} {s7['kNoMyth']}")
        check(s7['lFull'] == 5 and s7['lNoAv'] == 4 and s7['lNoPet'] == 3,
              f"란카 세트: 펫 아기 독수리 왕·넋 자타유는 가지면(모시지 않아도) 세고, 아바타는 입어야 센다 {s7['lFull']} {s7['lNoAv']} {s7['lNoPet']}")
        check(s7['pick'][1] == 'c_lanka' and s7['pick'][2] == 'girin' and s7['pick'][4] == ',' and s7['pick'][5] == 5 and s7['pick'][6] == 'lanka,5'
              and '아기 독수리 왕 보유' in s7['names'] and '자타유 보유' in s7['names'] and '입기' in s7['names'] and '불사약 보유' in s7['names'],
              f"[이 세트로]는 아바타만 입히고 탈것(기린 그대로)·넋은 건드리지 않는다 · 조각 이름에 '보유'·'입기' {s7['pick']} {s7['names']}")
        check(s7['sumOn'] == 'sumeru,5' and abs(s7['cdr'] - 0.10) < 0.002 and s7['exp'] > 0.059 and s7['cdmgUp'],
              f"새 세트 옵션이 실제로 반영: 수미 5세트 기술 재사용 -10% · 란카 5세트 경험치 +6%·치명타 피해 {s7.get('lOn')} {s7['cdr']} {s7['exp']} {s7['cdmgUp']}")
        check(all(s7['ready']) and all(s7['claims']) and not s7['again'] and all(s7['dexMounts']) and all(s7['dexAv']) and all(s7['titles']) and s7['wfx'][0] >= 1 and s7['merged'],
              f"세트 도감: 다섯 단계 보상(아바타 둘·탈것 둘·무기 기운)과 별호를 받고 두 번은 못 받으며, 예전 저장도 불러진다 {s7['ready']} {s7['claims']} {s7['dexMounts']} {s7['dexAv']} {s7['titles']} {s7['wfx']}")
        check(0.2 < s7['cdRide'] < 0.32,
              f"쿨감은 곱해서 과하지 않다: 수미 세트 10% × 청룡 새끼 10%(공명 1.4배) × 별호 4% → 합쳐 약 {s7['cdRide']}")
        check(s7['rank']['step'] == 0 and s7['rank']['sd1'] == 1 and s7['rank']['myth'] == 2 and s7['rank']['taecho'] == 3 and s7['rank']['sd5'] == 3 and 'trk3' in s7['span'] and 'trk0' in s7['span0'],
              f"별호 등급: 일반·희귀·영예·전설로 나뉘고 표시 꾸밈(trk0~3)이 붙는다 {s7['rank']} {s7['span']}")
        check(s7['pBoss'] == s7['mp']['boss'] >= 1 and s7['pGate'] == s7['mp']['gate'] >= 2 and s7['pHeaven'] == 0 and s7['star'][0] < 5 and s7['cost'] == s7['star'][0] * 3,
              f"고삐 조각: 부상부터 단계 보스·수문장에서 나오고(1부 천계에선 안 나옴), 별 값이 예전보다 낮다 {s7['pBoss']} {s7['pGate']} {s7['pHeaven']} {s7['mp']} {s7['star']} {s7['cost']}")
        # --- 화면: [장비] 영물 칸·깃든 짐승 줄 / 용사 그림 / 조합 공방 13단계 / 세트 카드
        await sp.evaluate(LOAD25, ind25b)
        await sp.evaluate(r"""() => { const G = window.__game, S = G.S; G.quiet = false; G.noInh = true; G.inhDo(); S.world = 10; G.spBeastForce = null;
          const sl = G.ALL_SLOTS, its = [25, 24, 24, 24, 24], bs = [0, 0, 0, 3, 3]; sl.forEach((k, i) => { S.gear[k].count[its[i]] = 1; S.gear[k].seen[its[i]] = true; S.equip[k] = its[i]; });
          S.spirit = {pool:{}, eq:{}}; sl.forEach((k, i) => { S.spirit.pool[k] = [0, 0, 0, 0, 0]; S.spirit.pool[k][bs[i]] = 1; S.spirit.eq[k] = bs[i]; });
          S.gear.weapon.count[26] = 2; S.gear.weapon.seen[26] = true; S.spirit.pool.weapon[1] = 2; G.refreshStats(); }""")
        await tab(sp, 'gear')
        await sp.click('#seg-weapon')
        await sp.wait_for_timeout(500)
        u0 = await sp.evaluate("() => ({card: !!document.querySelector('#spCard'), line: document.querySelector('#spLine').textContent, btns: [...document.querySelectorAll('[data-spb]')].map(b => b.textContent.trim() + (b.disabled ? '(끔)' : '')), cells: document.querySelectorAll('#page .cell').length, gl: [...document.querySelectorAll('#page .gl')].map(e => e.textContent).slice(-2)})")
        await sp.evaluate("() => { document.querySelector('#spCard').scrollIntoView({block:'start'}); }")
        await sp.wait_for_timeout(300)
        await sp.screenshot(path=str(OUT / '9-25a_장비_영물칸_깃든짐승.png'))
        check(u0['card'] and '코끼리 3칸' in u0['line'] and '원숭이 2칸' in u0['line'] and '체력 +8%' in u0['line'] and '원숭이 3칸' in u0['line'] and u0['cells'] == 28 and u0['gl'] == ['유물', '영물'] and len(u0['btns']) == 5,
              f"[장비] 화면: 영물 줄이 생기고 지금 맞춘 짐승 수(코끼리 3·원숭이 2)와 켜진 효과·다음 문턱(원숭이 3칸)이 한 줄로 보인다 {u0}")
        await sp.click('[data-spb="1"]')
        await sp.wait_for_timeout(300)
        u1 = await sp.evaluate("() => ({line: document.querySelector('#spLine').textContent, on: [...document.querySelectorAll('[data-spb][aria-pressed=true]')].map(b => b.dataset.spb).join(',')})")
        check(u1['on'] == '1' and '공작 1칸' in u1['line'] and '코끼리 2칸' in u1['line'], f"[장비]에서 같은 칸에 가진 다른 짐승(공작)을 눌러 바꿔 끼운다 {u1}")
        await sp.click('#seg-set')
        await sp.wait_for_timeout(300)
        await sp.evaluate("() => { const G = window.__game, S = G.S; S.av.own.c_lanka = 1; S.av.char = 'c_lanka'; S.pets.lv[G.PETS.findIndex(p => p.draw === 'eaglet')] = 1; S.soul.own.jatayu = 1; S.soul.eq = ['jatayu', '']; S.spirit.eq.weapon = 0; S.setPick = 'lanka'; G.refreshStats(); G.refreshPanel(); }")
        await sp.wait_for_timeout(500)
        await sp.evaluate("() => { const c = [...document.querySelectorAll('#setList .setc')].find(e => e.textContent.includes('란카의 조합')); if (c) c.scrollIntoView({block:'start'}); }")
        await sp.wait_for_timeout(300)
        await sp.screenshot(path=str(OUT / '9-25b_세트_란카.png'))
        u2 = await sp.evaluate("() => { const c = [...document.querySelectorAll('#setList .setc')].find(e => e.textContent.includes('란카의 조합')); return c ? {txt: c.textContent, ok: c.querySelectorAll('.setp .ok').length} : null; }")
        check(u2 and u2['ok'] == 5 and '5세트' in u2['txt'] and '켜짐' in u2['txt'], f"[세트] 화면에 란카의 조합 카드가 5조각 모두 켜진 채 보인다 {u2 and u2['ok']}")
        # 세트 개편(2026-11-17): 안내 글·세트 도감 칸, 기린을 타고 있어도 곤륜 카드(망토·황룡·불사약)가 5조각, 별호 목록의 등급 꾸밈
        await sp.evaluate("() => { const G = window.__game, S = G.S; G.giveAvatar('p_kunlun', true); G.equipAvatar('p_kunlun'); S.form.own.hwang = true; S.myth.elixir = 1; S.mount.own.girin = true; S.mount.ride = 'girin'; S.setPick = 'kunlun'; G.refreshStats(); G.refreshPanel(); }")
        await sp.wait_for_timeout(500)
        await sp.evaluate("() => { document.querySelector('#page .hint').scrollIntoView({block:'start'}); }")
        await sp.wait_for_timeout(300)
        await sp.screenshot(path=str(OUT / '9-25s1_세트_안내_도감.png'))
        await sp.evaluate("() => { const c = [...document.querySelectorAll('#setList .setc')].find(e => e.textContent.includes('곤륜 신선의 조합')); if (c) c.scrollIntoView({block:'start'}); }")
        await sp.wait_for_timeout(300)
        await sp.screenshot(path=str(OUT / '9-25s2_세트_곤륜.png'))
        ud3 = await sp.evaluate("() => { const c = [...document.querySelectorAll('#setList .setc')].find(e => e.textContent.includes('곤륜 신선의 조합')); const h = document.querySelector('#page .hint'), sd = document.querySelector('#setList .sdcard'); return {ok: c ? c.querySelectorAll('.setp .ok').length : -1, txt: c ? c.textContent : '', hint: h ? h.textContent : '', sd: sd ? sd.textContent : '', sdBtn: sd ? sd.querySelectorAll('[data-sdclaim]').length : 0, ride: window.__game.S.mount.ride}; }")
        check(ud3['ok'] == 5 and '켜짐' in ud3['txt'] and '불사약 보유' in ud3['txt'] and '기린' not in ud3['txt'] and '가지고만' in ud3['hint'] and '탄 것' not in ud3['hint'] and '신화 보물' in ud3['hint'] and ud3['ride'] == 'girin' and '세트 도감' in ud3['sd'] and ud3['sdBtn'] >= 1,
              f"[세트] 화면: 기린을 탄 채 곤륜 5조각이 켜지고(탈것 조각 없음), 안내 글이 새 규칙, 세트 도감 칸이 보인다 {ud3['ok']} {ud3['ride']} {ud3['sd'][:80]}")
        # 세트 도감 받기(화면) → 별호 목록의 등급 색
        await sp.evaluate("() => { const G = window.__game, S = G.S; for (const T of G.SETS) S.setDex.best[T.k] = 5; G.refreshPanel(); }")
        await sp.wait_for_timeout(300)
        await sp.evaluate("() => { document.querySelector('#setList .sdcard').scrollIntoView({block:'start'}); }")
        await sp.click('#setList [data-sdclaim="0"]')
        await sp.wait_for_timeout(300)
        await sp.screenshot(path=str(OUT / '9-25s3_세트_도감_받기.png'))
        ud4 = await sp.evaluate("() => { const G = window.__game, S = G.S; for (let i = 1; i < 5; i++) G.sdClaim(i); S.title.eq = 'sd5'; G.refreshStats(); return {got: Object.keys(S.setDex.got).length, av: !!S.av.own.p_obang, tt: ['sd1','sd2','sd3','sd4','sd5'].every(k => S.title.own[k])}; }")
        check(ud4['got'] == 5 and ud4['av'] and ud4['tt'], f"세트 도감: 화면 [받기]로 1단계 보상(오방색 갖춤 망토)과 별호를 받는다 {ud4}")
        # 별호 등급 꾸밈: 목록(등급 글자·색) · 머리 위 · 채팅
        await sp.evaluate("() => { const G = window.__game, S = G.S; S.title.own.myth = true; S.title.own.hunt1 = true; S.title.own.reb1 = true; G.refreshStats(); }")
        await tab(sp, 'rec')
        await sp.wait_for_timeout(500)
        await sp.evaluate("() => { const g = document.querySelector('#ti-grid'); if (g) g.scrollIntoView({block:'start'}); }")
        await sp.wait_for_timeout(400)
        await sp.screenshot(path=str(OUT / '9-25s4_별호_등급.png'))
        tl = await sp.evaluate("() => { const q = s => [...document.querySelectorAll(s)]; const over = q('#ti-grid .tchip').filter(b => b.scrollWidth > b.clientWidth + 1).length; return {r3: q('#ti-grid .tchip b.trk3').length, r2: q('#ti-grid .tchip b.trk2').length, r1: q('#ti-grid .tchip b.trk1').length, r0: q('#ti-grid .tchip b.trk0').length, lbl: q('#ti-grid .trn').map(e => e.textContent).filter((v, i, a) => a.indexOf(v) === i).sort().join(','), over}; }")
        check(tl['r3'] >= 5 and tl['r2'] >= 5 and tl['r1'] >= 5 and tl['r0'] >= 3 and tl['lbl'] == '영예,일반,전설,희귀' and tl['over'] == 0,
              f"별호 목록: 일반·희귀·영예·전설 색 꾸밈과 등급 글자가 붙고 칸을 넘치지 않는다 {tl}")
        await sp.evaluate("() => { const G = window.__game; G.closePage && G.closePage(); G.addChat('me', G.S.name, '도감 다 모았어요', {tt:G.S.title.eq}); G.addChat('player', '이웃 용사', '축하해요!', {tt:'myth'}); }")
        await sp.wait_for_timeout(700)
        await sp.screenshot(path=str(OUT / '9-25s5_머리위_별호_전설.png'))
        ch = await sp.evaluate("() => [...document.querySelectorAll('#chatList .ctt')].slice(-2).map(e => e.className)")
        check(len(ch) == 2 and 'trk3' in ch[0] and 'trk2' in ch[1], f"채팅 이름 옆에 별호가 등급 색으로 붙는다(내 전설 · 남의 영예) {ch}")
        await tab(sp, 'gear')
        await sp.wait_for_timeout(300)
        await sp.click('#seg-craft')
        await sp.evaluate("() => { const G = window.__game, S = G.S; S.craft.w.t = 12; S.craft.w.e = 'power'; S.craft.a.t = 12; S.craft.a.e = 'wall'; S.craft.n.t = 12; S.craft.n.e = 'cdr'; S.mat.m4 = 2600; S.best.s8 = 5; S.best.s9 = 5; S.best.s10 = 5; S.gear.weapon.count[25] = 1; G.refreshStats(); G.refreshPanel(); }")
        await sp.wait_for_timeout(600)
        u3 = await sp.evaluate("() => ({txt: document.querySelector('#cf-w').textContent, mats: [...document.querySelectorAll('.matrow .mat')].map(e => e.textContent.trim()).join('|'), tier: document.querySelector('#cf-w [data-r=tier]').textContent})")
        await sp.evaluate("() => { const c = document.querySelector('#cf-w'); c.scrollIntoView({block:'start'}); const r = c.querySelector('[data-r=rec]'); if (r) r.scrollIntoView({block:'center'}); }")
        await sp.wait_for_timeout(300)
        await sp.screenshot(path=str(OUT / '9-25c_조합공방_13단계.png'))
        check('13단계 조합식' in u3['txt'] and '천축 향목' in u3['txt'] and '영물' in u3['txt'] and '천축 향목' in u3['mats'] and '12단계 / 15' in u3['tier'].replace('단계 /', '단계 /'),
              f"[조합 공방]에 13단계 조합식(천축 향목 + 영물 장비)과 재료 줄의 천축 향목이 보인다 {u3['tier']} {u3['txt'][:90]}")
        await sp.evaluate("() => { const G = window.__game; G.closePage(); G.quiet = false; G.hero.goal = null; G.mobs.length = 0; for (let i = 0; i < 12; i++) G.update(0.05); }")
        await sp.wait_for_timeout(900)
        await sp.evaluate(r"""() => { const G = window.__game, S = G.S; G.mobs.length = 0; document.querySelectorAll('.sheet9').forEach(e => e.remove());
          const el = document.createElement('div'); el.className = 'sheet9'; el.style.cssText = 'position:fixed;inset:0;z-index:99;background:#3a3a5a;display:flex;flex-wrap:wrap;gap:14px;padding:14px;align-content:flex-start;color:#fff;font:12px sans-serif';
          const add = (cv, label) => { const d = document.createElement('div'); d.style.cssText = 'text-align:center;width:150px'; const im = document.createElement('img'); im.src = (cv.base || cv).toDataURL(); im.style.cssText = 'image-rendering:pixelated;width:150px;height:auto;background:#2a2a44'; d.appendChild(im); d.append(label); el.appendChild(d); };
          for (const [g, nm] of [[4, '전설'], [7, '유물'], [8, '영물']]) for (const dir of ['right', 'up']) add(G.personSprite('musa', S.look, g, g, dir, 0, false, {job:5, gx:{h:g, s:g, b:g}}), nm + (dir === 'up' ? ' (뒤)' : ' (앞)'));
          document.body.appendChild(el); }""")
        await sp.wait_for_timeout(400)
        await sp.screenshot(path=str(OUT / '9-25d_용사_영물다섯칸.png'))
        await sp.evaluate("() => { document.querySelectorAll('.sheet9').forEach(e => e.remove()); }")
        ra = await sp.evaluate("() => { const G = window.__game; G.quiet = true; return {err: 0, atk: G.ST.atk > 0, w: G.S.world}; }")
        check(ra['atk'], "영물 다섯 칸을 낀 용사가 그려지고 싸워도(오라 포함) 오류가 없다")
        await ctxS.close()

        # @@END-E
        # @@TEST-F (갈래 F의 자동 점검 대목은 이 줄 바로 아래에 — 다른 갈래와 합칠 때 부딪히지 않게)
        # 9-26) 물의 신화 9-26단계: 아수라 야행(줄다리기 밧줄)·쿠베라의 곳간(상자·야차 문지기)·손컨 「열 머리」「꽃으로 바꾸기」·5부 1일 보스 — 4부 용사에게는 안 보임
        sea26 = json.loads((ROOT / 'tools' / 'beta_saves' / '70_musa_sea3_end.json').read_text(encoding='utf-8'))['save']
        ind26 = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        ctx26 = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        sq = await ctx26.new_page()
        watch(sq, errors, '9-26 ')
        await fresh(sq)
        await signup(sq, 'aztest', 'abcd', '줄다리기')
        LOAD26 = r"""(save) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); G.hideModal(); Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '줄다리기'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); S.inv.potion = 999; S.inv.elixir = 99; S.inv.mana = 999; S.raid.tk = 3; G.hero.hp = G.ST.maxHp; }"""
        # --- 4부 끝 용사: 새 콘텐츠가 모두 닫혀 있다
        await sq.evaluate(LOAD26, sea26)
        z0 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          out.open = [G.asuraOpen(), G.kubOpen(), G.dbInd(), S.world]; out.start = [G.startAsura(), G.startKub(), !!G.parade];
          const B = {type:'ravana', pat:{}, raid:true}; out.pat = [G.patInd(B), G.patInd(null)];
          return out; }""")
        check(z0['open'][:3] == [False, False, False] and z0['start'] == [False, False, False] and z0['pat'] == [None, None], f"4부 끝 용사에게는 아수라 야행·쿠베라의 곳간·5부 1일 보스·새 손컨 패턴이 안 보인다 {z0}")
        for rv, ids in (('parade', ['#asGo', '#sgGo']), ('vault', ['#kubGo', '#yvGo'])):
            await tab(sq, 'raid')
            await sq.evaluate("(rv) => { const G = window.__game; G.hideModal(); G.buildTab('raid'); const b = document.querySelector(`[data-rv=\"${rv}\"]`); if (b) b.click(); }", rv)
            await sq.wait_for_timeout(300)
            u = await sq.evaluate("(ids) => ids.map(i => !!document.querySelector(i))", ids)
            check(u == [False, True], f"4부 끝 용사의 [레이드] → [{'백귀야행' if rv == 'parade' else '보물 동굴'}] 칸에는 5부 칸이 없고 4부 칸(수군 야행·용궁 보물고)만 있다 {u}")
        await sq.evaluate("() => { window.__game.closePage(); }")
        # --- 5부 용사
        await sq.evaluate(LOAD26, ind26)
        z1 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.wipeOff = true;
          out.open = [G.asuraOpen(), G.kubOpen(), S.world, G.asuraLeft(), G.kubLeft()];
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !(until && until()); i++){ G.update(0.05); G.addTime(50); G.hero.hp = G.ST.maxHp; } };
          // 아수라 야행: 잡으면 밧줄이 내 쪽으로
          G.startAsura(); const P = G.parade; out.as0 = [!!P && P.asura, P.rope, G.seaDay().asura];
          run(1, null); const r0 = P.rope; P.kills += 5; G.update(0.05); out.pull = [r0, P.rope, P.rope - r0 > 0.08];   // 다섯 마리 → +0.11 − 흘러간 몫
          let maxK = 0, bossSeen = false; run(62, () => { maxK = Math.max(maxK, P.kills); if (P.boss) bossSeen = true; return !G.parade; });
          out.as1 = [!G.parade, maxK, bossSeen, G.seaDay().asura, G.asuraLeft(), S.sea2.asuraBest >= 1, S.rec.asuras];
          return out; }""")
        check(z1['open'] == [True, True, 10, 2, 2] and z1['as0'][0] and z1['as0'][1] == 0.5 and z1['as0'][2] == 1, f"5부 용사에게는 아수라 야행·쿠베라의 곳간이 열려 있고 하루 2번씩이다 {z1['open']} {z1['as0']}")
        check(z1['pull'][2], f"아수라 야행: 요괴를 잡을수록 밧줄이 내 쪽으로 당겨진다 {z1['pull']}")
        check(z1['as1'][0] and z1['as1'][1] >= 3 and z1['as1'][2] and z1['as1'][3] == 1 and z1['as1'][4] == 1 and z1['as1'][5] and z1['as1'][6] == 1, f"아수라 야행: 자동으로 60초를 돌면 요괴를 잡고 끝의 대장이 나오고 하루 횟수가 줄며 기록이 남는다 {z1['as1']}")
        # 단계별 보상(운 고정): 낮은 단계는 넋·치장 없음, 5단계는 5부 넋 구슬·영물 치장
        z2 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.asLuck = 1e9;
          const fin = (rope) => { G.startAsura(); const P = G.parade; P.rope = rope; P.t = 0.03; const g0 = S.gold, m0 = S.mat.m4 || 0; G.update(0.05); return {g:S.gold - g0, m:(S.mat.m4 || 0) - m0}; };
          const n5 = () => Object.values(S.skin.eq).concat(S.skin.inv).filter(x => x && x.g === 6).length, soulN = () => G.SOULS.filter(x => x.pt === 5 && S.soul.own[x.k]).length;
          for (const x of G.SOULS) if (x.pt === 5){ delete S.soul.own[x.k]; delete S.soul.star[x.k]; } S.soul.eq = ['', '']; S.sea2.asura = 0; const s0 = soulN(), k0 = n5();
          const t1 = fin(0.1); out.t1 = [t1.g > 0, t1.m > 0, soulN() - s0, n5() - k0];   // 1단계: 넋·영물 치장 없음(운 1e9라도 확률 0)
          const t3 = fin(0.6); out.t3 = [t3.g > t1.g, soulN() - s0, n5() - k0];
          S.sea2.asura = 0; const t5 = fin(0.95); out.t5 = [t5.g > t3.g, t5.m > t3.m, soulN() - s0, n5() - k0, S.sea2.asuraBest];
          fin(0.5); out.third = G.startAsura(); const left = G.asuraLeft();
          G.raidReset(); out.reset = [left, G.asuraLeft(), S.sea2.asura];
          out.tiers = [0, 0.29, 0.3, 0.5, 0.7, 0.88, 1].map(G.asuraTier).join(''); G.asLuck = null;
          return out; }""")
        check(z2['t1'][0] and z2['t1'][1] and z2['t1'][2] == 0 and z2['t1'][3] == 0, f"아수라 야행 1단계: 엽전·향목만(넋·영물 치장 없음) {z2['t1']}")
        check(z2['t5'][0] and z2['t5'][1] and z2['t5'][2] >= 1 and z2['t5'][3] >= 1 and z2['t5'][4] == 5, f"아수라 야행 5단계: 더 많이 + 5부 넋 구슬 + 영물 치장(운 고정) {z2['t5']} {z2['t3']}")
        check(z2['tiers'] == '1123455' and z2['third'] is False and z2['reset'] == [0, 2, 0], f"아수라 야행: 밧줄 자리 → 단계(문턱 0·0.3·0.5·0.7·0.88), 하루 2번, 레이드 리셋권으로 되돌아온다 {z2['tiers']} {z2['reset']}")
        # --- 쿠베라의 곳간
        await sq.evaluate("() => { const G = window.__game; G.closePage(); G.hideModal(); }")
        z3 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !(until && until()); i++){ G.update(0.05); G.addTime(50); G.hero.hp = G.ST.maxHp; } };
          out.start = G.startKub(); const P = G.parade; out.p0 = [!!P && P.kub, P.carried, G.seaDay().kub];
          let stunned = 0, guardSeen = false, chestsMax = 0; run(62, () => { if (P.guard && !P.guard.dead){ guardSeen = true; if (P.guard.stunT > 0) stunned += 0.05; } chestsMax = Math.max(chestsMax, P.chests.length); return !G.parade; });
          out.kub = [!G.parade, P.carried, guardSeen, chestsMax, G.kubLeft(), S.sea2.kubBest === P.carried, S.rec.kubs, Math.round(stunned * 10) / 10];
          return out; }""")
        check(z3['start'] and z3['p0'][0] and z3['p0'][1] == 0 and z3['p0'][2] == 1, f"쿠베라의 곳간: 시작하면 하루 횟수가 줄고 상자 0개에서 시작 {z3['p0']}")
        check(z3['kub'][0] and z3['kub'][1] >= 10 and z3['kub'][2] and z3['kub'][3] >= 2 and z3['kub'][4] == 1 and z3['kub'][5], f"쿠베라의 곳간: 60초 동안 자동으로 상자를 나르고(상자 {z3['kub'][1]}개) 문지기가 지키며 기록이 남는다 {z3['kub']}")
        z4 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.kubLuck = 1e9; G.vaultLuck = 1e9; G.spiritLuck = 1e6;
          const sgN = () => G.ALL_SLOTS.reduce((t, sl) => t + G.spOwned(sl), 0), n6 = () => Object.values(S.skin.eq).concat(S.skin.inv).filter(x => x && x.g === 6).length;
          const fin = (n) => { G.startKub(); const P = G.parade; P.carried = n; P.t = 0.03; const g0 = S.gold, s0 = sgN(), k0 = n6(), j0 = S.myth.goldjar || 0; G.update(0.05); return {g:S.gold - g0, sg:sgN() - s0, sk:n6() - k0, jar:(S.myth.goldjar || 0) - j0}; };
          G.vaultLuck = 0; S.sea2.kub = 0; const a = fin(2), b = fin(14);
          G.vaultLuck = 1e9; S.sea2.kub = 0; S.myth.goldjar = 0; const c = fin(40); fin(5);
          out.low = [a.g > 0, a.sg, b.sg, b.g > a.g]; out.top = [c.g > b.g, c.sg, c.sk, c.jar > 0, S.myth.goldjar];
          out.tiers = [0, 5, 6, 13, 14, 22, 30, 38, 60].map(G.kubTier).join('');
          out.third = G.startKub(); G.kubLuck = null; G.vaultLuck = null; G.spiritLuck = null;
          const M = G.MYTHS.find(x => x.k === 'goldjar'); out.myth = [M.name, M.vault, M.w, M.stat];
          return out; }""")
        check(z4['low'][0] and z4['low'][1] == 0 and z4['low'][2] == 1 and z4['low'][3], f"쿠베라의 곳간 낮은 단계: 엽전만(영물 장비 없음), 2단계는 영물 장비 한 번 기회 {z4['low']}")
        check(z4['top'][0] and z4['top'][1] >= 3 and z4['top'][2] >= 1 and z4['top'][3] and z4['top'][4] > 0, f"쿠베라의 곳간 5단계: 영물 장비 셋 + 영물 치장 + 신화 보물 「마르지 않는 금항아리」(운 고정) {z4['top']}")
        check(z4['tiers'] == '001123455', f"쿠베라의 곳간: 나른 수 → 단계(문턱 6·14·22·30·38개) {z4['tiers']}")
        check(z4['third'] is False and z4['myth'][0] == '마르지 않는 금항아리' and z4['myth'][1] and z4['myth'][2] == 8, f"곳간은 하루 2번, 금항아리는 곳간 전용 신화 보물 {z4['myth']}")
        # --- 손컨 패턴 「열 머리」(라바나 레이드)
        z5 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.wipeOff = true; G.noIndPat = false;
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !(until && until()); i++){ G.update(0.05); G.addTime(50); G.hero.hp = G.ST.maxHp; } };
          S.world = 8; S.best.s8 = Math.max(S.best.s8 || 0, 60); S.raid.tk = 3; G.refreshStats(); out.start = G.startRaid(2); const R = G.raid, B = R && R.boss;
          if (!B) return out; B.hp = B.maxHp = B.maxHp * 1e12; run(8, () => !!(B.pat && B.pat.tel)); out.kind = [R.info.type, G.patInd(B), B.heads == null ? G.IND_PAT.heads : B.heads];
          for (let i = 0; i < 200 && B.pat.tel; i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; }
          B.pat.tel = null; B.heads = 10; G.patHeads(B, B.pat); const T = B.pat.tel; out.t10 = [T.shape, T.heads, T.anchors.length, T.set.size, new Set(T.anchors.map(a => a[2])).size];
          const sizes = [T.set.size]; const seq = [];
          for (let k = 0; k < 4; k++){ B.pat.tel = null; G.counterOk(B, true); seq.push(B.heads); B.pat.grogT = 0; B.pat.tel = null; G.patHeads(B, B.pat); sizes.push(B.pat.tel.set.size); }
          out.seq = seq; out.last = [B.pat.tel.anchors.length, B.pat.tel.heads];
          B.pat.tel = null; B.heads = 1; B.pat.grogT = 0; B.stunT = 0; G.counterOk(B, true); out.zero = [B.heads, B.pat.grogT > 0];   // 마지막 머리를 끄면 보스가 휘청이고 머리 셋이 다시 눈을 뜬다
          // 자동 손(되받기 확률 1)으로 몇 초 돌리면 머리가 줄어든다
          B.pat.grogT = 0; B.stunT = 0; B.heads = 10; G.hand = {dodge:1, counter:1}; run(45, () => B.heads <= 6); out.auto = [B.heads, !G.hero.dead]; G.hand = null;
          B.pat.tel = null; G.raid.time = 0.05; run(12, () => !G.raid); out.end = !G.raid; S.world = 10;
          return out; }""")
        check(z5.get('start') and z5['kind'][0] == 'ravana' and z5['kind'][1] == 'heads' and z5['kind'][2] == 10, f"열 머리: 라바나 레이드에서만 켜지고 머리가 열 개로 시작한다 {z5.get('kind')}")
        check(z5['t10'][0] == 'heads' and z5['t10'][1] == 10 and z5['t10'][2] == 10 and z5['t10'][3] >= 60 and z5['t10'][4] == 4, f"열 머리: 예고 때 머리마다 다른 붉은 칸(고리·줄·십자·비 네 모양)이 한꺼번에 깔린다 {z5['t10']}")
        check(z5['seq'] == [9, 8, 7, 6] and z5['last'] == [6, 6], f"열 머리: 되받기를 성공할 때마다 머리 하나가 꺼져 다음 예고의 붉은 칸 모양이 하나씩 줄어든다 {z5['seq']} {z5['last']}")
        check(z5['zero'] == [3, True] and z5['auto'][0] <= 8 and z5['auto'][1] and z5['end'], f"열 머리: 마지막 머리가 꺼지면 보스가 휘청이고 머리 셋이 다시 뜨며, 자동 손으로도 머리가 줄고 오류 없이 끝난다 {z5['zero']} {z5['auto']}")
        # --- 손컨 패턴 「꽃으로 바꾸기」(마라의 군대)
        z6 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.wipeOff = true; G.noIndPat = false; S.world = 10; G.refreshStats();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !(until && until()); i++){ G.update(0.05); G.addTime(50); G.hero.hp = G.ST.maxHp; } };
          S.raid.tk = 3; out.start = G.startRaid(1); const R = G.raid, B = R && R.boss; if (!B) return out;
          B.hp = B.maxHp = B.maxHp * 1e12; run(8, () => !!(B.pat && B.pat.tel)); out.kind = [R.info.name, G.patInd(B)];
          for (let i = 0; i < 200 && B.pat.tel; i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; }
          const mk = () => { B.pat.tel = null; B.pat.grogT = 0; B.stunT = 0; G.hero.goal = null; G.hero.rollT = 0; G.hero.dodgeT = 0; G.patFlower(B, B.pat); return B.pat.tel; };
          let T = mk(); const [hx, hy] = G.heroTile(), g = T.flower.gold; out.t = [T.shape, Math.max(Math.abs(g[0] - hx), Math.abs(g[1] - hy)), T.set.size, T.set.has(g[0] + ',' + g[1]), T.set.has(hx + ',' + hy)];
          // 멀리서 [되받기]: 통하지 않는다(힌트만)
          out.far = [G.flowerNear(T), G.handPress()]; 
          // 못 하면 붉은 칸 피해(제자리에서 버팀·구르기 없음)
          T.flower.auto.ok = false; T.auto.ok = false; const hit0 = S.rec.patHits || 0, hp0 = G.hero.hp; T.T = 0.3; T.t = 0; G.hero.hp = G.ST.maxHp;
          for (let i = 0; i < 12 && B.pat.tel === T; i++){ G.update(0.05); }
          out.fail = [(S.rec.patHits || 0) - hit0, G.hero.hp < G.ST.maxHp];
          // 금빛 무기 근처에서 [되받기]: 나머지가 꽃잎이 되어 피해 0
          T = mk(); const g2 = T.flower.gold; T.flower.auto.ok = false; T.auto.ok = false;
          G.hero.tx = G.hero.fx = g2[0]; G.hero.ty = G.hero.fy = g2[1]; G.hero.moving = false; G.hero.hp = G.ST.maxHp;
          out.near = [G.flowerNear(T)]; const hit1 = S.rec.patHits || 0, fl0 = S.rec.flowers || 0; out.press = G.handPress(); out.after = [B.pat.tel === null, !!B.petals, (S.rec.flowers || 0) - fl0, B.stunT > 0];
          run(3, null); out.safe = [(S.rec.patHits || 0) - hit1];
          // 자동 손(되받기 확률 1): 알아서 꽃으로 바꾼다
          T = mk(); G.hand = {dodge:0, counter:1}; T.flower.auto.ok = true; T.flower.auto.at = 0.1; const fl1 = S.rec.flowers || 0; run(2, () => B.pat.tel !== T); out.autoOk = [B.pat.tel !== T, (S.rec.flowers || 0) - fl1]; G.hand = null;
          // 자동으로 몇 초 돌려 본다(손은 기본값)
          run(20, () => !G.raid); out.alive = [!!G.raid, !G.hero.dead];
          if (G.raid){ B.pat.tel = null; G.raid.time = 0.05; run(12, () => !G.raid); }
          S.world = 10;
          // 끄개: noIndPat이면 패턴이 안 켜진다
          G.noIndPat = true; out.off = [G.patInd({type:'ravana'})]; G.noIndPat = false;
          return out; }""")
        check(z6.get('start') and z6['kind'] == ['마라의 군대', 'flower'] and z6['t'][0] == 'flower' and z6['t'][1] >= 3 and z6['t'][2] >= 20 and z6['t'][3] and z6['t'][4], f"꽃으로 바꾸기: 마라의 군대 레이드에서 무기가 쏟아질 붉은 칸 여럿과 금빛 무기 하나(용사에게서 칸 거리 3 이상)가 예고된다 {z6.get('t')} {z6.get('kind')}")
        check(z6['far'] == [False, ''] and z6['fail'][0] == 1, f"꽃으로 바꾸기: 금빛 무기에서 멀리서 [되받기]는 안 통하고, 못 하면 붉은 칸 피해 {z6['far']} {z6['fail']}")
        check(z6['near'] == [True] and z6['press'] == 'counter' and z6['after'] == [True, True, 1, True] and z6['safe'] == [0], f"꽃으로 바꾸기: 금빛 무기 근처에서 [되받기]를 하면 꽃잎이 되어 피해 0, 보스는 묶인다 {z6['near']} {z6['press']} {z6['after']} {z6['safe']}")
        check(z6['autoOk'] == [True, 1] and z6['alive'][1] and z6['off'] == [None], f"꽃으로 바꾸기: 자동 손도 되받기 확률대로 꽃으로 바꾸고, 몇 초 돌려도 오류가 없다 {z6['autoOk']} {z6['alive']} {z6['off']}")
        # --- 5부 1일 보스(홀수 날 5부·짝수 날 4부)
        z7 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.wipeOff = true; G.dbForce = true; S.world = 10;
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !(until && until()); i++){ G.update(0.05); G.addTime(50); G.hero.hp = G.ST.maxHp; } };
          const day = () => new Date(G.now()).getDate(); const dow = () => new Date(G.now()).getDay();
          while (day() % 2 !== 1) G.addTime(86400000);   // 홀수 날로
          out.ind = [G.dbInd(), G.dbSea(), G.dbBoss().name === G.DBOSS_IND[dow()].name, G.DBOSS_IND.length, G.DBOSS_IND.every(x => !!G.bossPortrait(x.type, x.color))];
          G.addTime(86400000); out.sea = [G.dbInd(), G.dbSea(), G.dbBoss().name === G.DBOSS_SEA[dow()].name];   // 다음 날(짝수)은 4부 보스
          while (day() % 2 !== 1) G.addTime(86400000); if (dow() === 0) G.addTime(2 * 86400000);   // 일요일이 아닌 홀수 날
          G.skSpirit = 1e9; G.skGrade = null; S.sea2.day = ''; G.dbCheck(); out.start = G.startDBoss(); const R = G.raid; out.info = R ? [R.info.ind, R.info.sea, R.info.part] : null;
          const sk0 = new Set(Object.values(S.skin.eq).concat(S.skin.inv).map(x => x && x.id));
          if (R){ R.info.fit = null; R.boss.hp = 1; } run(40, () => !G.raid);
          const got = Object.values(S.skin.eq).concat(S.skin.inv).filter(x => x && !sk0.has(x.id));
          out.skin = got.map(x => [x.g, x.c]); out.won = S.dboss.won; G.skSpirit = null; G.dbForce = false;
          // 3부 용사: 5부 보스는 안 나온다
          S.world = 7; out.w7 = [G.dbInd()]; S.world = 10;
          return out; }""")
        check(z7['ind'] == [True, False, True, 7, True] and z7['sea'] == [False, True, True], f"1일 보스: 5부 용사는 홀수 날엔 5부 보스(7명), 짝수 날엔 4부 보스가 번갈아 나온다 {z7['ind']} {z7['sea']}")
        check(z7['start'] and z7['info'][0] is True and z7['info'][1] is False and z7['won'] and len(z7['skin']) >= 1 and all(g == 6 and c >= 68 for g, c in z7['skin']) and z7['w7'] == [False], f"5부 1일 보스: 이기면 그 부위 5부 치장(영물 확률 고정으로 영물 등급)을 주고 4부 이하 용사에게는 안 나온다 {z7['info']} {z7['skin']} {z7['w7']}")
        # --- 저장·불러오기: 하루 횟수·기록이 그대로, 예전 저장(칸 없음)도 안 깨진다
        z8 = await sq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; S.sea2.asuraBest = 4; S.sea2.kubBest = 17; S.sea2.asura = 1; S.sea2.kub = 2;
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.sea2.asuraBest, re.sea2.kubBest, re.sea2.asura, re.sea2.kub];
          const old = JSON.parse(JSON.stringify(S)); delete old.sea2.asura; delete old.sea2.kub; delete old.sea2.asuraBest; delete old.sea2.kubBest; const r2 = G.mergeState(old); out.old = [r2.sea2.asura, r2.sea2.kub, r2.sea2.asuraBest, r2.sea2.kubBest, r2.myth.goldjar];
          const d = G.seaDay(); out.day = [typeof d.asura, typeof d.kub];
          return out; }""")
        check(z8['re'] == [4, 17, 1, 2] and z8['old'][:4] == [0, 0, 0, 0] and z8['day'] == ['number', 'number'], f"저장·불러오기: 하루 횟수·최고 기록이 그대로 돌아오고, 이 칸이 없는 예전 저장도 0으로 채워진다 {z8['re']} {z8['old']}")
        # --- 캡처: 아수라 야행(밧줄)
        await sq.evaluate("() => { const G = window.__game; G.closePage(); G.hideModal(); G.quiet = true; G.S.world = 10; G.S.sea2.asura = 0; G.S.sea2.kub = 0; G.refreshStats(); G.hero.hp = G.ST.maxHp; G.startAsura(); G.hand = null; }")
        await sq.evaluate("() => { const G = window.__game; for (let i = 0; i < 160; i++){ G.update(0.05); G.addTime(50); G.hero.hp = G.ST.maxHp; } }")
        await sq.wait_for_timeout(500)
        await sq.screenshot(path=str(OUT / '9-26a_아수라야행_밧줄.png'))
        await sq.evaluate("() => { const G = window.__game; G.parade.t = 0.03; G.update(0.05); G.hideModal(); }")
        # --- 캡처: 쿠베라의 곳간
        await sq.evaluate("() => { const G = window.__game; G.startKub(); for (let i = 0; i < 140; i++){ G.update(0.05); G.addTime(50); G.hero.hp = G.ST.maxHp; } }")
        await sq.wait_for_timeout(300)
        await sq.screenshot(path=str(OUT / '9-26b_쿠베라곳간_상자문지기.png'))
        await sq.evaluate("() => { const G = window.__game; G.parade.t = 0.03; G.update(0.05); G.hideModal(); G.dbForce = false; }")
        # --- 캡처: 열 머리 예고·꽃으로 바꾸기 예고·꽃잎
        await sq.evaluate(r"""() => { const G = window.__game, S = G.S; G.quiet = true; G.wipeOff = true; S.world = 8; S.best.s8 = Math.max(S.best.s8 || 0, 60); S.raid.tk = 3; G.refreshStats(); G.startRaid(2); const B = G.raid.boss; B.hp = B.maxHp = B.maxHp * 1e12;
          for (let i = 0; i < 60; i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; } B.pat.tel = null; B.heads = 10; G.patHeads(B, B.pat); B.pat.tel.T = 1e3; B.pat.tel.auto.ok = false; window.__b26 = B; }""")
        await sq.wait_for_timeout(500)
        await sq.screenshot(path=str(OUT / '9-26c_열머리_예고.png'))
        await sq.evaluate(r"""() => { const G = window.__game, S = G.S; const B = window.__b26; B.pat.tel = null; for (let i = 0; i < 3; i++){ G.counterOk(B, true); B.pat.grogT = 0; B.pat.tel = null; } G.patHeads(B, B.pat); B.pat.tel.T = 1e3; B.pat.tel.auto.ok = false; }""")
        await sq.wait_for_timeout(400)
        await sq.screenshot(path=str(OUT / '9-26c2_열머리_일곱개로줄어듦.png'))
        await sq.evaluate(r"""() => { const G = window.__game, S = G.S; G.raid.time = 0.05; for (let i = 0; i < 60 && G.raid; i++){ G.update(0.05); } G.hideModal(); S.world = 10; G.refreshStats(); S.raid.tk = 3; G.startRaid(1); const B = G.raid.boss; B.hp = B.maxHp = B.maxHp * 1e12;
          for (let i = 0; i < 60; i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; } B.pat.tel = null; B.pat.grogT = 0; G.hero.goal = null; for (let k = 0; k < 30 && !(B.pat.tel && B.pat.tel.flower); k++){ B.pat.tel = null; G.hero.dead = false; G.hero.hp = G.ST.maxHp; G.patFlower(B, B.pat); } const T = B.pat.tel; T.T = 1e3; T.auto.ok = false; T.flower.auto.ok = false; window.__b26 = B; }""")
        await sq.wait_for_timeout(500)
        await sq.screenshot(path=str(OUT / '9-26d_꽃으로바꾸기_예고.png'))
        await sq.evaluate(r"""() => { const G = window.__game, B = window.__b26, T = B.pat.tel, g = T.flower.gold; G.hero.tx = G.hero.fx = g[0]; G.hero.ty = G.hero.fy = g[1]; G.hero.moving = false; G.hero.goal = null; G.handPress(); }""")
        await sq.wait_for_timeout(250)
        await sq.screenshot(path=str(OUT / '9-26e_꽃으로바꾸기_꽃잎.png'))
        await sq.evaluate("() => { const G = window.__game; if (G.raid){ G.raid.boss.pat.tel = null; G.raid.time = 0.05; for (let i = 0; i < 60 && G.raid; i++) G.update(0.05); } G.hideModal(); }")
        await ctx26.close()

        # @@END-F
        # @@TEST-G (갈래 G의 자동 점검 대목은 이 줄 바로 아래에 — 다른 갈래와 합칠 때 부딪히지 않게)
        # 9-27) 물의 신화 9-2단계: 내 파티 고르기(내 캐릭터 4명까지)·파티 시너지(직업 조합, 레이드·진·타임 보스에서만)
        ctx27 = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        pty = await ctx27.new_page()
        watch(pty, errors, '9-27 ')
        await fresh(pty)
        await signup(pty, 'partytest', 'abcd', '파티장')
        y0 = await pty.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); G.hideModal();
          const A = G.REG.accounts[G.session.acc], cl = ['jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek'];
          out.alone = G.myPartyPool().length; G.S.world = 0;
          cl.forEach((c, i) => A.chars.push({cid:'q' + i, name:'동료' + i, cls:c, level:60 + i, look:{}, armorG:2, weaponG:2, ally:{dps:100 * (i + 1), maxHp:900, rd:800}}));
          A.chars.push({cid:'qold', name:'옛요약', level:50, look:{}, armorG:1, weaponG:1, ally:{dps:50, maxHp:500, rd:400}});   // 직업 없는 옛 요약
          out.pool = G.myPartyPool().length; out.def = G.myPartyPick().map(c => c.cid).join();
          out.t1 = G.myPartyToggle('q4'); out.t2 = G.myPartyToggle('q0'); out.sel = (S.myParty || []).join();
          S.myParty = ['q0', 'q1', 'q2', 'q3']; out.full = G.myPartyToggle('q4'); out.sel4 = S.myParty.join();
          S.myParty = ['q1', 'q4', 'zzz']; out.pick = G.myPartyPick().map(c => c.cid).join();
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = (re.myParty || []).join();
          const old = JSON.parse(JSON.stringify(S)); delete old.myParty; out.old = JSON.stringify(G.mergeState(old).myParty);
          return out; }""")
        check(y0['alone'] == 0 and y0['pool'] == 6, f"내 파티: 다른 캐릭터가 없으면 비어 있고, 있으면 요약이 있는 캐릭터가 후보로 나온다 {y0['alone']}/{y0['pool']}")
        check(y0['def'] == 'q4,q3,q2,q1', f"고르지 않으면 센 순서 4명이 함께한다 {y0['def']}")
        check(y0['t1'] is True and y0['t2'] is True and y0['sel'] == 'q3,q2,q1,q0' and y0['sel4'] == 'q0,q1,q2,q3' and y0['full'] == 'full', f"4명까지만 고를 수 있고 5번째는 못 고른다 {y0['t1']} {y0['sel']} {y0['full']} {y0['sel4']}")
        check(y0['pick'] == 'q1,q4' and y0['re'] == 'q1,q4,zzz' and y0['old'] == '[]', f"고른 파티는 저장·불러오기에 남고 없어진 캐릭터는 빠지며, 이 칸이 없는 예전 저장은 빈 칸으로 채운다 {y0['pick']} {y0['re']} {y0['old']}")
        y1 = await pty.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; const info = Object.assign({}, G.raidAt(0), {party:5});
          S.myParty = ['q1', 'q4']; let p = G.raidParty(info); out.two = p.map(a => (a.npc ? 'N' : a.name.slice(-1))).join(); out.mine = p.map(a => !!a.mine).join();
          S.myParty = []; p = G.raidParty(info); out.def = p.map(a => a.name).join();
          const syn = (o) => G.synCalc(o).list.map(x => x.name).join('|');
          out.none = syn({musa:1}); out.front = syn({musa:1, jagaek:1, sulsa:1, doin:1}); out.van = syn({musa:1, sulsa:2});
          out.pair = syn({musa:1, changgaek:1}); out.shadow = syn({jagaek:1, gungsa:1}); out.thunder = syn({sulsa:1, doin:1});
          out.five4 = syn({musa:1, jagaek:1, sulsa:1, doin:1, gungsa:0}); out.five5 = G.synCalc({musa:1, jagaek:1, sulsa:1, doin:1, gungsa:1}).list.filter(x => x.k === 'five')[0].txt;
          out.one = syn({sulsa:3}); out.hint = G.synHints({musa:1}).map(h => h.name + ':' + h.cls.join('')).join('/');
          out.hint5 = G.synHints({musa:1, jagaek:1, sulsa:1, doin:1, gungsa:1}).length;
          return out; }""")
        check(y1['mine'] == 'true,true,false,false' and y1['two'] == '1,4,N,N', f"레이드에 고른 캐릭터가 동료로 나오고 남는 자리는 그림자 동료가 채운다(그림자는 내 파티가 아님) {y1['two']} {y1['mine']}")
        check(y1['def'].startswith('동료4,동료3,동료2,동료1'), f"고르지 않으면 레이드 동료도 센 순서 {y1['def']}")
        check(y1['none'] == '' and '앞뒤 진' in y1['front'] and '선봉' in y1['front'] and y1['van'] == '선봉' and y1['pair'] == '창칼 진|꿰뚫린 틈' and y1['shadow'] == '그림자 살' and y1['thunder'] == '벼락과 부적', f"시너지 켜짐/꺼짐: 앞뒤 진·선봉·창칼 진·그림자 살·벼락과 부적 {y1}")
        y1b = await pty.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, cl0 = S.cls, SY = G.synCalc;
          const l = o => SY(o).list.map(x => x.k).join('|');
          out.solo = l({changgaek:1}); out.duo = l({sulsa:1, changgaek:1}); out.noC = l({jagaek:1, sulsa:1});
          const m1 = SY({sulsa:1, changgaek:1}).mod; out.mod = [m1.sulsa.boss, m1.changgaek.boss, m1.musa.boss, SY({musa:1, sulsa:1}).mod.sulsa.boss];
          const boss = {boss:true}, mob = {boss:false};
          G.synForce = SY({sulsa:1, changgaek:1}); S.cls = 'sulsa'; out.mineS = [G.synBossMine(boss), G.synBossMine(mob)]; S.cls = 'changgaek'; out.mineC = G.synBossMine(boss);
          G.synForce = null; S.cls = 'sulsa'; out.none = G.synBossMine(boss); S.cls = cl0;
          return out; }""")
        check(y1b['solo'] == '' and y1b['duo'] == 'pierce' and y1b['noC'] == '' and y1b['mod'] == [5, 0, 5, 0], f"창객이 파티에 다른 직업과 있으면 「꿰뚫린 틈」: 창객 말고 모두 보스 피해 +5% · 혼자·창객 없음은 꺼짐 {y1b}")
        check(y1b['mineS'] == [1.05, 1] and y1b['mineC'] == 1 and y1b['none'] == 1, f"꿰뚫린 틈은 보스·레이드 보스에게만 · 창객 본인·시너지 없는 싸움은 그대로 {y1b['mineS']} {y1b['mineC']} {y1b['none']}")
        check('다섯 갈래' in y1['five4'] and '+4%' in y1['five5'] and y1['one'] == '한 길', f"다섯 갈래(4종 +2%·5종 +4%)·한 길(같은 직업 3명) {y1['five4']} {y1['five5']} {y1['one']}")
        check('선봉:sulsa' in y1['hint'] and '창칼 진:changgaek' in y1['hint'], f"한 명만 더 있으면 켜지는 시너지를 알려 준다 {y1['hint']}")
        check(y1['hint5'] == 0, '다섯이 다 차면 한 명 더 힌트는 없다')
        # --- 권사 시너지(11-22): 혼자 보스(주먹 받아낸 힘 · 발 이어 차기) + 파티(주먹 든든한 앞자리 · 발 이어 가는 발길)
        gw = await pty.evaluate(r"""() => { const G = window.__game, S = G.S, H = G.hero, out = {}; G.quiet = true; G.benchAvg = true;
  const cl0 = S.cls, br0 = S.gwonBr, job0 = S.job, SY = G.synCalc, l = o => SY(o).list.map(x => x.k).join('|');
  out.fist = l({gwon:1, gwon1:1, musa:1, sulsa:1}); out.foot = l({gwon:1, gwon2:1, musa:1, sulsa:1}); out.two = l({gwon:1, gwon1:1, musa:1});
  out.nob = l({gwon:1, musa:1, sulsa:1}); out.solo = l({gwon:1, gwon1:1});
  const mf = SY({gwon:1, gwon1:1, musa:1, sulsa:1}).mod; out.wall = [mf.musa.dr, mf.sulsa.dr, mf.gwon.dr, SY({gwon:1, gwon1:1, musa:1, sulsa:1}).grog];
  const mt = SY({gwon:1, gwon2:1, musa:1, sulsa:1}); out.trail = [mt.grog, mt.mod.musa.dr, mt.mod.gwon.dr];
  out.hint = G.synHints({gwon:1, gwon1:1, musa:1}).map(h => h.name + ':' + h.cls.join('/')).join(' ; ');
  out.hint2 = G.synHints({musa:1, sulsa:1}).filter(h => /앞자리|발길/.test(h.name)).map(h => h.name + ':' + h.cls.join('/')).join(' ; ');
  // 혼자 효과
  S.cls = 'gwon'; S.job = Math.max(1, S.job); G.refreshStats();
  const boss = G.makeMob(true, 9, 8), mob = G.makeMob(false, 9, 8); for (const m of [boss, mob]){ m.hp = m.maxHp = 1e300; m.atk = 0; }
  const dmg = (m, base) => { const a = G.dmgMeter; G.hit(m, base, 'basic'); return G.dmgMeter - a; };
  S.gwonBr = 1; H.cntCd = 0; H.hp = H.hp || 1; H.gwF = 0; H.gwFT = 0; H.dead = false; H.stunT = 0; H.target = boss;
  G.damageHero(1); out.f1 = H.gwF; H.cntCd = 0; G.damageHero(1); out.f2 = H.gwF; H.cntCd = 0; G.damageHero(1); H.cntCd = 0; G.damageHero(1); out.fMax = H.gwF;
  const hi = dmg(boss, 1000); out.used = H.gwF; const lo = dmg(boss, 1000); out.ratio = Math.round(hi / lo * 100) / 100;
  H.gwF = 2; H.gwFT = 8; const m1 = dmg(mob, 1000), m2 = dmg(mob, 1000); out.mobSame = Math.abs(m1 - m2) < 1e-6 * m1 && H.gwF === 2;
  H.gwF = 0; H.target = mob; H.cntCd = 0; G.damageHero(1); out.mobCounter = H.gwF;
  H.gwF = 2; H.gwFT = 8; G.noGw = true; const off = dmg(boss, 1000); G.noGw = false; out.off = Math.round(off / lo * 100) / 100 + ':' + H.gwF;
    S.gwonBr = 2; H.gwK = 5; H.gwKT = 2; out.spd = Math.round(G.gwKSpd() * 1000) / 1000; H.gwKT = 0; out.spd0 = G.gwKSpd(); H.gwK = 5; H.gwKT = 2; G.noGw = true; out.spdOff = G.gwKSpd(); G.noGw = false;
  S.gwonBr = 1; out.spdFist = G.gwKSpd(); S.cls = 'musa'; S.gwonBr = 2; out.spdMusa = G.gwKSpd();
  S.cls = cl0; S.gwonBr = br0; S.job = job0; H.gwF = 0; H.gwK = 0; H.gwKT = 0; return out; }
""")
        check(gw['fist'] == 'van|wall' and gw['foot'] == 'van|trail' and gw['two'] == '' and gw['nob'] == 'van' and gw['solo'] == '', f"권사 파티 시너지는 갈래마다 다르고(주먹=든든한 앞자리·발=이어 가는 발길) 권사 말고 다른 직업이 둘 이상일 때만, 길을 모르면 꺼짐 {gw['fist']} {gw['foot']} {gw['two']} {gw['nob']}")
        check(gw['wall'] == [8, 18, 0, 0] and gw['trail'] == [1.5, 0, 0], f"든든한 앞자리: 권사 말고 받는 피해 -8%(선봉과 더해짐) · 이어 가는 발길: 보스 휘청 +1.5초 {gw['wall']} {gw['trail']}")
        check('든든한 앞자리:gwon1' in gw['hint2'] and '이어 가는 발길:gwon2' in gw['hint2'], f"한 명만 더 있으면에 주먹·발 길 권사가 따로 나온다 {gw['hint2']}")
        check(gw['f1'] == 1 and gw['f2'] == 2 and gw['fMax'] == 3 and gw['used'] == 0 and gw['ratio'] == 5.5 and gw['mobSame'] and gw['mobCounter'] == 0 and gw['off'] == '1:2', f"주먹 「받아낸 힘」: 보스를 맞받아칠 때마다 한 겹(최대 3) → 다음 한 방이 겹마다 +150%로 터지고 풀림 · 몹은 안 쌓고 안 씀 · 끄면 없음 {gw}")
        check(gw['spd'] == 1.2 and gw['spd0'] == 1 and gw['spdOff'] == 1 and gw['spdFist'] == 1 and gw['spdMusa'] == 1, f"발 「이어 차기」: 5겹이면 공격·재사용 속도 +20% · 시간이 지나면·끄면·주먹·다른 직업은 그대로 {gw['spd']} {gw['spdOff']} {gw['spdFist']}")
        # --- 권사 첫째 초각성기(11-22): 연타가 쌓여 저절로 터지는 패시브(보스·레이드 보스에서만) · 다른 직업은 예전 방식(12초 뒤 한 번)
        ga = await pty.evaluate(r"""() => { try { const G = window.__game, S = G.S, H = G.hero, out = {}; G.quiet = true; G.wipeOff = true;
  const cl0 = S.cls, br0 = S.gwonBr, job0 = S.job, aw0 = S.awaken, A0 = G.GWA, info = () => ({label:'시험', bossName:'허수아비', type:'scarecrow', color:'#d8b060', region:0, party:1, ref:S.maxStage, g:0});
  S.awaken = true; S.cls = 'gwon'; S.job = Math.max(1, S.job); S.gwonBr = 2; G.refreshStats();
  G.startFight(info(), [], {hp:1e300, atk:0, aoe:0, time:300}); let R = G.raid, B = R.boss; B.atk = 0; B.spawnT = 0; H.dead = false; H.gwK = 0; H.gwTg = null;
  out.gw = !!R.awk.gw; out.g0 = R.awk.g;
  G.gwonAttack(B); out.k1 = R.awk.g; G.gwonAttack(B); out.k2 = +R.awk.g.toFixed(3);   // 발: 처음 차기는 덤 없음(싸움이 나아간 만큼만), 이어 찬 두 번째부터 덤 +GWA.chain
  const mob = G.makeMob(false, 9, 8); mob.hp = mob.maxHp = 1e300; const g1 = R.awk.g; G.gwonAttack(mob); out.mobSame = R.awk.g === g1;
  S.gwonBr = 1; R.awk.g = 0; G.gwonAttack(B); out.f1 = R.awk.g; H.cntCd = 0; H.hp = H.hp || 1; H.stunT = 0; H.target = B; G.damageHero(1); out.f2 = R.awk.g;   // 주먹: 기본은 덤 없음, 맞받아치기 덤 +GWA.ctr
  R.awk.g = 0; R.time -= 6; G.gwonAttack(B); out.tp = +R.awk.g.toFixed(2);   // 6초가 지나면(보스 체력은 그대로) 6/GWA.t 몫 × GWA.n칸만큼
  R.awk.g = 0; const lp0 = R.awk.lp; B.maxHp = 1e6; B.hp = 1e6 * (1 - lp0 - 0.1); G.gwonAttack(B); out.hp = +R.awk.g.toFixed(2); B.hp = B.maxHp = 1e300;   // 보스 체력이 10% 줄면 0.1 × GWA.n칸
  R.awk.g = G.GWA.full - 0.5; R.awk.n = 0; R.time -= 9; const dm0 = G.dmgMeter; G.gwonAttack(B); for (let i = 0; i < 20; i++) G.update(0.05);
  out.burst = [R.awk.n, R.awk.used, R.awk.g < G.GWA.full, G.dmgMeter > dm0, R.awk.show > 0];
  R.awk.n = G.GWA.max - 1; R.awk.g = G.GWA.full - 0.5; R.time -= 3; G.gwonAttack(B); out.cap = [R.awk.n, R.awk.g]; R.time -= 3; G.gwonAttack(B); G.gwonAttack(B); out.cap2 = [R.awk.n, R.awk.g];
  G.raidEnd(false); for (let i = 0; i < 200 && G.raid; i++) G.update(0.05);
  S.cls = 'musa'; G.refreshStats(); G.startFight(info(), [], {hp:1e300, atk:0, aoe:0, time:300}); R = G.raid; B = R.boss; B.atk = 0; B.spawnT = 0;
  out.musa = [!!R.awk.gw, R.awk.used]; for (let i = 0; i < 280; i++) G.update(0.05); out.musa2 = [R.awk.used, R.awk.g];   // 12초 뒤 저절로 한 번(예전 방식)
  G.raidEnd(false); for (let i = 0; i < 200 && G.raid; i++) G.update(0.05); out.after = !G.raid; S.raid.tk = 3; S.cls = cl0; S.gwonBr = br0; S.job = job0; S.awaken = aw0; G.refreshStats(); return out; } catch (e) { return {err: String(e)}; } }""")
        A = await pty.evaluate("() => window.__game.GWA")
        check('err' not in ga and ga['gw'] and ga['g0'] == 0 and ga['k1'] == 0 and ga['k2'] == A['chain'] and ga['mobSame'] and ga['f1'] == 0 and ga['f2'] == A['ctr'], f"권사 초각성 연타 칸: 보스에서만 쌓임(덤: 이어 찬 발 +{A['chain']}·맞받아치기 +{A['ctr']}, 그냥 치기는 덤 없음) · 몬스터에선 안 쌓임 {ga}")
        check('err' not in ga and abs(ga['tp'] - 6 / A['t'] * A['n'] * A['full']) < 0.6 and abs(ga['hp'] - 0.1 * A['n'] * A['full']) < 0.6, f"연타 칸은 싸움이 나아간 만큼(지난 시간 ÷ {A['t']}초, 보스 체력이 준 몫 가운데 큰 쪽) × {A['n']}칸 찬다 — 보스가 세든 약하든 한 판 4번 안팎 {ga.get('tp')} {ga.get('hp')}")
        check('err' not in ga and ga['burst'] == [1, False, True, True, True] and ga['cap'][0] == A['max'] and ga['cap2'] == [A['max'], 0], f"가득 차면 저절로 터지고(한 판에 여러 번, 쓰고 끝이 아님) 한 판 최대 {A['max']}번 {ga.get('cap')} {ga['burst']}")
        check('err' not in ga and ga['musa'] == [False, False] and ga['musa2'][0] is True, f"다른 직업(무사)은 예전 방식: 연타 칸 없고 12초 뒤 한 번 {ga['musa']} {ga['musa2']}")
        y1b = await pty.evaluate(r"""() => { const G = window.__game, S = G.S; S.myParty = ['q1', 'q4']; const t = G.tbOthers(); const r = {head:t.slice(0, 2).map(o => o.name).join(), mine:t.slice(0, 2).every(o => o.mine && o.syn), n:t.length};
          S.myParty = []; return r; }""")
        check(y1b['head'] == '동료1,동료4' and y1b['mine'] and y1b['n'] <= 10, f"타임 보스에도 고른 내 캐릭터가 먼저 동료로 나온다 {y1b}")
        # --- 싸움: 시너지는 레이드·진·타임 보스에서만, 상한(무사 65·나머지 25), 그림자는 안 센다, 싸우는 중엔 못 바꿈
        y2 = await pty.evaluate(r"""() => { try { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.wipeOff = true; S.quest.main = 112; S.raid.tk = 3; S.level = 100; S.maxStage = 60; S.best.s0 = 60; S.best.l0 = 100; S.cls = 'musa'; G.refreshStats(); out.open = G.raidUnlocked();
          S.myParty = ['q1', 'q2', 'q3', 'q4']; out.start = G.startRaid(2); const R = G.raid;
          const st = G.synState(); out.names = st ? st.list.map(x => x.name).join('|') : null; out.musa = G.synDmg('musa', false); out.musaSk = G.synDmg('musa', true);
          out.fail = G.myPartyToggle('q4'); out.raidAllies = R ? R.allies.map(a => a.cls + (a.npc ? 'N' : '')).join() : null;
          G.noSyn = true; delete R.syn; out.off = [G.synState(), G.synDmg('musa', false)]; G.noSyn = false; delete R.syn;
          R.time = 0.05; for (let i = 0; i < 60 && G.raid; i++) G.update(0.05); G.hideModal();
          return out; } catch (e) { return {err: e.stack}; } }""")
        check(y2['start'] and y2['names'] and '앞뒤 진' in y2['names'] and '선봉' in y2['names'] and y2['fail'] is False, f"레이드에서는 내 파티(나+고른 넷)의 시너지가 켜지고, 싸우는 중에는 파티를 못 바꾼다 {y2['names']} {y2['fail']}")
        check(y2['musa'] <= 65 and y2['musa'] >= 40 and y2['off'] == [None, 0], f"무사가 받는 피해 합이 상한 65%를 넘지 않고, noSyn으로 끌 수 있다 {y2['musa']} {y2['off']}")
        y3 = await pty.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          out.hunt = G.synState(); S.cls = 'jagaek'; G.refreshStats();
          S.myParty = ['q1', 'q2', 'q3', 'q4']; S.raid.tk = 3; G.startRaid(2); const st = G.synState(); out.jag = [st ? st.list.length : -1, G.synDmg('jagaek', false), G.synDmg('jagaek', true)];
          G.raid.time = 0.05; for (let i = 0; i < 60 && G.raid; i++) G.update(0.05); G.hideModal();
          S.cls = 'musa'; G.refreshStats(); S.myParty = [];
          const npcOnly = G.synCnt([{cls:'doin', npc:true}, {cls:'sulsa', mine:true, syn:true}, {cls:'gungsa', mine:true, syn:false}]); out.npc = JSON.stringify(npcOnly);
          S.dummy.day = ''; try { G.startDummy(); out.dum = G.synState(); G.raid && (G.raid.time = 0.05); for (let i = 0; i < 40 && G.raid; i++) G.update(0.05); G.hideModal(); } catch (e) { out.dum = 'err'; }
          return out; }""")
        check(y3['hunt'] is None and y3['dum'] is None, f"사냥·허수아비 같은 혼자 싸움에는 시너지가 없다 {y3['hunt']} {y3['dum']}")
        check(y3['jag'][0] >= 3 and y3['jag'][1] <= 25 and y3['jag'][2] <= 25, f"무사가 아닌 직업은 받는 피해 합 상한이 25% {y3['jag']}")
        check(y3['npc'] == '{"musa":1,"sulsa":1}', f"그림자 동료·직업 없는 옛 요약은 시너지에서 세지 않는다 {y3['npc']}")
        # --- 캡처: 「내 파티」 칸 · 레이드 싸움 화면
        await pty.evaluate(r"""() => { const G = window.__game, S = G.S; G.quiet = true; S.myParty = ['q1', 'q2', 'q4']; S.raid.tk = 3; G.refreshStats(); }""")
        await tab(pty, 'raid')
        await pty.wait_for_timeout(500)
        mpTxt = await pty.evaluate("() => (document.querySelector('#myParty') || {}).innerText || ''")
        check('켜진 시너지' in mpTxt and '한 명만 더' in mpTxt and '내 파티' in mpTxt, f"[레이드] 맨 위 「내 파티」 칸에 켜진 시너지와 한 명만 더 있으면 켜지는 것이 보인다 {mpTxt!r}")
        await pty.screenshot(path=str(OUT / '9-27a_내파티_칸.png'))
        await pty.click('#myParty [data-mp="q3"]')
        mp2 = await pty.evaluate("() => (window.__game.S.myParty || []).join()")
        check(mp2 == 'q1,q2,q4,q3', f"칩을 누르면 파티에 들어가고 저장 칸에 기억된다 {mp2}")
        await pty.evaluate(r"""() => { const G = window.__game, S = G.S; G.closePage(); G.hideModal(); S.myParty = ['q0', 'q1', 'q2', 'q3']; S.raid.tk = 3; G.startRaid(2); for (let i = 0; i < 80; i++){ G.update(0.05); G.hero.hp = G.ST.maxHp; } }""")
        await pty.wait_for_timeout(500)
        await pty.screenshot(path=str(OUT / '9-27b_레이드_시너지.png'))
        await pty.evaluate("() => { const G = window.__game; if (G.raid){ G.raid.time = 0.05; for (let i = 0; i < 60 && G.raid; i++) G.update(0.05); } G.hideModal(); }")
        await ctx27.close()

        # @@END-G
        # @@TEST-H (갈래 H의 자동 점검 대목은 이 줄 바로 아래에 — 다른 갈래와 합칠 때 부딪히지 않게)
        # 9-28) 물의 신화 9-3단계: 레벨 문 앞 새 요소 셋 — 새 수호신 둘(용왕신·업신)·수련 의뢰·기억의 향. 합쳐도 레벨 문 경험치는 기본의 2배까지
        ctx28 = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        lq = await ctx28.new_page()
        watch(lq, errors, '9-28 ')
        await fresh(lq)
        await signup(lq, 'lgtest', 'abcd', '수련꾼')
        # --- a. 1~3부(곤륜까지)에서는 아무것도 안 보인다
        w0 = await lq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); G.hideModal();
          const lq = G.MAIN_Q.findIndex(q => q.k === 'l5'); out.lq = lq;
          G.setWorld(4); S.quest.main = lq; S.level = 1; G.refreshStats();
          out.on4 = G.lgOn(); out.open4 = G.guardOpen(G.GD.yongsin); out.shown4 = G.GUARDS.filter(G.guardShown).map(g => g.k).join();
          const st0 = JSON.stringify(S.lg.st); G.gainExp(100); out.same = JSON.stringify(S.lg.st) === st0; out.dot = G.lgDot();
          out.why = G.lgReqWhy(false); out.notis = G.notiList().map(n => n.k).join();
          out.ex = G.lgExtra(100); return out; }""")
        check(w0['lq'] > 0 and w0['on4'] is False and w0['open4'] is False and w0['same'] and w0['dot'] is False and w0['ex'] == 0, f"곤륜(4부 전)에서는 레벨 문이 꺼져 있고 수호신·경험치·점이 그대로다 {w0}")
        check(w0['shown4'] == 'seongju,jowang,teoju,samsin,chilseong', f"1~3부 용사의 수호신 카드는 예전 다섯 장 그대로 {w0['shown4']}")
        check('lg' not in w0['notis'].split(',') and 'eopsin' not in w0['notis'].split(','), f"1~3부에서는 새 알림이 안 뜬다 {w0['notis']}")
        await tab(lq, 'quest')
        await lq.wait_for_timeout(300)
        seg4 = await lq.evaluate("() => !!document.querySelector('[data-qv=\"lg\"]')")
        check(seg4 is False, '[퀘스트]에 「수련 의뢰」 단추가 없다(곤륜)')
        await lq.evaluate("() => { window.__game.closePage(); }")
        # --- b. 레벨 문 판정
        b = await lq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          const lqi = G.MAIN_Q.findIndex(q => q.k === 'l5'), q = G.MAIN_Q[lqi];
          G.setWorld(5); S.quest.main = lqi; S.level = q.n - 2; S.job = Math.max(S.job, 4); G.refreshStats();
          const g1 = G.lgGate(); out.g1 = g1 && g1.why; out.need = g1 && g1.need === q.n;
          S.level = q.n; out.g2 = G.lgGate();
          const si = G.MAIN_Q.findIndex(x => x.k === 's5'); out.si = si;
          S.quest.main = si; const sq = G.MAIN_Q[si]; S.level = 1; S.stage = 1;
          out.boss = G.lgGate() && G.lgGate().why;
          S.level = 9999; out.boss2 = G.lgGate();
          const ji = G.MAIN_Q.findIndex(x => x.k === 'job' && x.n === 5); out.ji = ji;
          S.quest.main = ji; S.level = 503; S.job = 4; out.job = G.lgGate() && G.lgGate().why; S.level = G.LG ? 600 : 600; out.job2 = G.lgGate();
          S.quest.main = G.MAIN_Q.length; out.end = G.lgGate();
          S.quest.main = lqi; S.level = 1; out.on = G.lgOn(); S.level = 1; return out; }""")
        check(b['g1'] == 'quest' and b['need'] and b['g2'] is None, f"레벨 퀘스트: 레벨이 모자라면 레벨 문(quest), 닿으면 꺼진다 {b['g1']} {b['g2']}")
        check(b['si'] > 0 and b['boss'] in ('boss', None), f"단계 퀘스트: 레벨 때문에 막힌 보스만 레벨 문(boss) {b['boss']} {b['boss2']}")
        check(b['ji'] > 0 and b['job'] == 'job' and b['job2'] is None, f"5차 전직 퀘스트 + Lv.503 = 레벨 문(job), 레벨이 되면 꺼진다 {b['job']} {b['job2']}")
        check(b['end'] is None and b['on'] is True, f"이야기를 다 마치면 꺼진다(끝없는 신화) {b['end']}")
        # --- c. 수호신
        c = await lq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          out.open5 = [G.guardOpen(G.GD.yongsin), G.guardOpen(G.GD.eopsin)]; out.shown5 = G.GUARDS.filter(G.guardShown).map(g => g.k).join();
          out.max = G.guardMax(G.GD.yongsin); out.cost0 = G.guardGold(0, 'yongsin') === G.guardRefGold() * 150 * 50;
          out.old = G.guardGold(3, 'jowang') === G.guardRefGold() * 150 * Math.pow(1.2, 3) && G.guardGold(3) === G.guardGold(3, 'jowang');
          S.guard.lv.yongsin = 10; S.gold = 1e60; out.up = G.guardUp('yongsin'); out.lv = G.guardLv('yongsin');
          S.lg.inc = 0; G.guardSet('yongsin'); out.mul10 = G.lgMulPct(); G.guardSet('seongju'); out.mul3 = G.lgMulPct();
          G.setWorld(8); S.quest.main = G.MAIN_Q.findIndex(q => q.k === 'l8'); if (S.quest.main < 0) S.quest.main = G.MAIN_Q.findIndex(q => q.k === 'l5');
          out.open8 = [G.guardOpen(G.GD.yongsin), G.guardOpen(G.GD.eopsin)]; out.shown8 = G.GUARDS.filter(G.guardShown).length;
          S.guard.lv.eopsin = 10; G.guardSet('eopsin'); out.offOn = G.lgMulPct({off:true}) - G.lgMulPct(); out.offNo = G.lgMulPct(); G.guardSet('seongju'); out.offRest = G.lgMulPct({off:true}) - G.lgMulPct();
          G.setWorld(5); return out; }""")
        check(c['open5'] == [True, False] and c['shown5'].endswith('chilseong,yongsin'), f"동해에서는 용왕신만 열리고 업신은 카드도 없다 {c['open5']} {c['shown5']}")
        check(c['max'] == 10 and c['cost0'] and c['old'], f"용왕신 최대 Lv.10·첫 값 = 기준 엽전 × 150 × 50, 옛 수호신 값은 그대로 {c['max']} {c['cost0']} {c['old']}")
        check(c['up'] is False and c['lv'] == 10 and abs(c['mul10'] - 8) < 1e-9 and abs(c['mul3'] - 2.4) < 1e-9, f"Lv.10에서는 더 못 올리고, 모시면 +8%·다른 것을 모시면 +2.4% {c['up']} {c['mul10']} {c['mul3']}")
        check(c['open8'] == [True, True] and c['shown8'] == 7 and abs(c['offOn'] - 20) < 1e-9 and abs(c['offNo'] - 2.4) < 1e-9 and abs(c['offRest'] - 6) < 1e-9, f"란카 길에서 업신이 열려 카드 일곱 장 · 자리 비운 동안에만 +20%(안 모시면 +6%) {c['open8']} {c['shown8']} {c['offOn']} {c['offNo']} {c['offRest']}")
        # --- d. 2배 상한
        d = await lq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          const lqi = G.MAIN_Q.findIndex(q => q.k === 'l5'); G.setWorld(5); S.quest.main = lqi; S.level = G.MAIN_Q[lqi].n - 5; S.exp = 0; G.refreshStats();
          S.guard.lv.yongsin = 10; G.guardSet('yongsin'); S.mem = {ch:'yes', p:[4, 4, 4], paid:[true, true, true], fin:true, orbs:0}; S.lg.inc = 36000; S.lg.pend = 2;
          out.pct = G.lgIncPct(); const need = G.expNeed(S.level), x = need * 0.5, e = G.lgExtra(x);
          out.exact = Math.abs(e - x) < x * 1e-9; out.pendDown = S.lg.pend < 2;
          S.lg.pend = 2; S.lg.st = {t:0, b:0, e:0, q:0, i:0}; let maxR = 0;
          for (let i = 0; i < 300; i++){ S.lg.pend = 2; const y = G.expNeed(S.level) * 0.0005, add = G.lgExtra(y); maxR = Math.max(maxR, (y + add) / y); }
          out.maxR = maxR; out.ratio = (S.lg.st.b + S.lg.st.e) / S.lg.st.b;
          const lv0 = S.level, ex0 = S.exp; G.gainExp(100, {raw:true}); out.raw = Math.abs((S.exp - ex0) - 100) < 1e-6 && S.level === lv0;
          const q0 = JSON.stringify(S.lg.st); out.rawSame = q0 === JSON.stringify(S.lg.st);
          S.quest.main = lqi; S.level = G.MAIN_Q[lqi].n; out.off = G.lgExtra(100); return out; }""")
        check(d['pct'] == 9 and d['exact'] and d['pendDown'], f"모두 최대(용왕신 10·향 켬·기억 셋 다·수련 기운 2)면 더하는 몫이 정확히 기본의 100%(= 2배)이고 수련 기운이 줄어든다 {d['pct']} {d['exact']} {d['pendDown']}")
        check(d['maxR'] <= 2 + 1e-9 and d['ratio'] <= 2 + 1e-9, f"경험치가 들어올 때마다 2배를 넘지 않는다 {d['maxR']} {d['ratio']}")
        check(d['raw'] and d['off'] == 0, f"만렙 모음({{raw:true}})과 레벨 문이 아닐 때는 더하지 않는다 {d['raw']} {d['off']}")
        # --- e. 수련 의뢰
        e = await lq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; const L = G.LG;
          const lqi = G.MAIN_Q.findIndex(q => q.k === 'l5'); G.setWorld(5); S.quest.main = lqi; S.level = G.MAIN_Q[lqi].n - 5; G.refreshStats();
          S.guard.lv.yongsin = 0; S.lg = {pend:0, day:'', free:0, extra:0, inDay:0, seq:0, req:null, auto:false, inc:0, st:{t:0, b:0, e:0, q:0, i:0}};
          S.gold = 1e12; S.gems = 1e9; S.mat.m3 = 500; const c = G.lgReqCost(false), g0 = S.gold, m0 = S.mat.m3;
          out.take = G.lgReqTake(false); out.paid = Math.abs((g0 - S.gold) - c.gold) < 1e6 && m0 - S.mat.m3 === c.mat; out.k1 = S.lg.req && S.lg.req.k;
          out.again = G.lgReqWhy(false);
          G.ev('kill', 500); out.done = G.lgReqDone(); G.lgAuto(); out.pend1 = S.lg.pend; out.req1 = S.lg.req;
          const seq = [out.k1];
          for (let i = 0; i < 3; i++){ G.lgReqTake(false); seq.push(S.lg.req && S.lg.req.k); const r = S.lg.req; if (!r) break;
            if (r.k === 'cast'){ G.lgEv('cast', 150); } else if (r.k === 'enh'){ G.ev('refine', 12); G.ev('enh', 8); } else if (r.k === 'raid'){ G.ev('raid'); } else G.ev('kill', 500);
            G.lgAuto(); }
          out.seq = seq.join(); out.left = S.lg.free;
          S.lg.pend = 0; S.lg.req = null; S.lg.free = 5; out.sixth = G.lgReqWhy(false);
          const gb = S.gems; const x0 = G.lgReqCost(true).gems; S.lg.extra = 0; out.g1 = G.lgReqTake(true); const x1 = G.lgReqCost(true).gems; out.ratio = x1 / x0; out.g1paid = gb - S.gems === x0;
          S.lg.req = null; out.g2 = G.lgReqTake(true); S.lg.req = null; out.g3 = G.lgReqWhy(true);
          G.addTime(25 * 3600 * 1000); G.lgDay(); out.nextDay = [S.lg.free, S.lg.extra];
          S.lg.req = null; S.lg.seq = 0; out.sw0 = G.lgReqTake(false); const k0 = S.lg.req.k; out.sw1 = G.lgReqSwap(); out.swk = S.lg.req.k !== k0; out.sw2 = G.lgReqSwap();
          S.lg.req = {k:'kill', n:500, c:500, sw:0}; S.lg.pend = 1.95; out.full = G.lgReqClaim(); out.fullKeep = !!S.lg.req && S.lg.pend === 1.95;
          S.lg.pend = 0; S.lg.req = null; S.lg.free = 0; S.lg.auto = true; S.gold = 1e60; G.lgAuto(); out.auto = !!S.lg.req;
          S.lg.req = null; S.lg.auto = false; S.level = G.MAIN_Q[lqi].n; G.lgOn(); out.notOn = G.lgReqWhy(false);
          S.level = G.MAIN_Q[lqi].n - 5; S.lg.req = null; S.lg.day = ''; S.lg.free = 0; S.lg.seq = 3; out.rk = G.lgReqNext(3); out.rkOk = G.lgRaidOk();
          return out; }""")
        check(e['take'] and e['paid'] and e['k1'] == 'kill', f"의뢰 받기: 엽전·지금 땅 재료가 값만큼 빠지고 첫 차례는 사냥 {e['take']} {e['paid']} {e['k1']}")
        check(e['again'] != '' and e['done'] and abs(e['pend1'] - 0.10) < 1e-9 and e['req1'] is None, f"몬스터 500마리를 세면 저절로 마치고 수련 기운 +0.10 {e['pend1']} {e['req1']}")
        check(e['seq'].startswith('kill,cast,enh,') and (e['seq'].split(',')[3] in ('raid', 'kill')), f"차례가 사냥 → 기술 → 손질 → 겨루기로 돈다(겨루기는 할 싸움이 없으면 건너뜀) {e['seq']} raidOk={e['rkOk']}")
        check(e['sixth'] != '' and '5번' in e['sixth'], f"엽전 의뢰 5번 뒤 6번째는 거절 {e['sixth']}")
        check(e['g1'] and e['ratio'] == 2 and e['g1paid'] and e['g2'] and e['g3'] == '오늘 더 받기를 다 썼어요', f"보석 의뢰: 두 번째 값이 첫째의 2배(1+더 받은 수)·3번째 거절 {e['ratio']} {e['g3']}")
        check(e['nextDay'] == [0, 0], f"하루가 지나면 횟수가 처음으로 {e['nextDay']}")
        check(e['sw0'] and e['sw1'] and e['swk'] and e['sw2'] is False, f"바꾸기는 의뢰마다 한 번만 {e['sw1']} {e['sw2']}")
        check(e['full'] is False and e['fullKeep'], f"수련 기운 1.95에서 0.10짜리는 마치지 않고 남는다 {e['full']} {e['fullKeep']}")
        check(e['auto'] and e['notOn'] == '레벨 문 앞에서만 받아요', f"저절로 이어 받기가 켜지면 다음 엽전 의뢰를 받고, 레벨 문이 아니면 받기 거절 {e['auto']} {e['notOn']}")
        # --- 기술 한 번이 기술 수련으로 센다(tryCast)
        e2 = await lq.evaluate(r"""() => { const G = window.__game, S = G.S; G.quiet = true; const lqi = G.MAIN_Q.findIndex(q => q.k === 'l5'); S.quest.main = lqi; S.level = G.MAIN_Q[lqi].n - 5;
          S.lg.req = {k:'cast', n:150, c:0, sw:0}; let n = 0; for (let i = 0; i < G.SKILLS.length; i++){ if (G.skLv(i) > 0 && G.tryCast(i, G.skLv(i), true)){ n++; break; } }
          return {n, c:S.lg.req.c}; }""")
        check(e2['n'] == 0 or e2['c'] >= 1, f"기술을 쓰면 기술 수련이 센다 {e2}")
        # --- f. 기억의 향
        f = await lq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; const L = G.LG;
          const lqi = G.MAIN_Q.findIndex(q => q.k === 'l5'); S.quest.main = lqi; S.level = G.MAIN_Q[lqi].n - 5; S.hero = null;
          S.lg = {pend:0, day:'', free:0, extra:0, inDay:0, seq:0, req:null, auto:false, inc:0, st:{t:0, b:0, e:0, q:0, i:0}}; S.gems = 1e9;
          const c1 = G.lgIncCost(); const g0 = S.gems; out.gem1 = G.lgIncLight('gem'); out.gemPaid = g0 - S.gems === c1; out.gemSec = S.lg.inc;
          const c2 = G.lgIncCost(); out.c2 = c2 / c1; out.gem2 = G.lgIncLight('gem'); out.gem3 = G.lgIncWhy('gem');
          S.lg.inc = 0; S.lg.inDay = 0; S.amber.raw = [3, 3, 3, 0]; out.amb = [0, 1, 2].map(g => { const r0 = S.amber.raw[g], i0 = S.lg.inc; G.lgIncLight(g); return [r0 - S.amber.raw[g], S.lg.inc - i0]; });
          S.lg.inc = 43200 - 1000; out.over = G.lgIncWhy(0); S.lg.inc = 0;
          S.mem = {ch:'yes', p:[0, 0, 0], paid:[false, false, false], fin:false, orbs:0}; const pc = [G.lgIncPct()];
          S.mem.p = [4, 0, 0]; pc.push(G.lgIncPct()); S.mem.p = [4, 4, 0]; pc.push(G.lgIncPct()); S.mem.p = [4, 4, 4]; pc.push(G.lgIncPct()); S.mem.fin = true; pc.push(G.lgIncPct()); out.pc = pc.join();
          S.mem.ch = 'no'; out.pcNo = G.lgIncPct() - 0; S.mem = {ch:'yes', p:[4, 4, 4], paid:[true, true, true], fin:true, orbs:0};
          S.level = G.MAIN_Q[lqi].n - 60; S.exp = 0; S.lg.inc = 100; S.lg.st.i = 0; for (let i = 0; i < 60; i++){ G.hero.dead = false; G.hero.hp = G.ST.maxHp; G.update(1); } out.burn = 100 - S.lg.inc;
          S.level = G.MAIN_Q[lqi].n; const i1 = S.lg.inc = 100; for (let i = 0; i < 20; i++){ G.hero.dead = false; G.hero.hp = G.ST.maxHp; G.update(1); } out.still = S.lg.inc === 100; S.level = G.MAIN_Q[lqi].n - 5;
          S.guard.lv.yongsin = 0; S.lg.pend = 0; S.lg.inc = 0; const a0 = G.lgExtra(1000, {off:true, inF:0}); S.lg.inc = 1800; const fr = G.lgIncOff(3600); out.fr = [fr, S.lg.inc];
          const a1 = G.lgExtra(1000, {off:true, inF:fr}); out.offMore = a1 > a0;
          S.amber.raw = [8, 0, 0, 0]; S.amber.st = {}; out.nsl = G.slotsNow().length; out.spare = G.lgAmbSpare(0); const sl = G.slotsNow()[0]; S.amber.st[sl] = {g:0, a:[0, 1], b:0, u:[0, 0, 0], v:[0, 0, 0]}; out.spare2 = G.lgAmbSpare(0); S.amber.st[sl] = {g:2, a:[0, 1], b:0, u:[0, 0, 0], v:[0, 0, 0]}; out.spare3 = G.lgAmbSpare(0);
          S.amber.st = {}; return out; }""")
        check(f['gem1'] and f['gemPaid'] and f['gemSec'] == 7200 and f['c2'] == 1.5 and f['gem2'] and '2번' in f['gem3'], f"보석 향: 값 지불·2시간·두 번째는 1.5배·하루 2번까지 {f['gemSec']} {f['c2']} {f['gem3']}")
        check(f['amb'] == [[1, 1800], [1, 7200], [1, 21600]], f"호박석 향: 하나씩 쓰고 30분·2·6시간 {f['amb']}")
        check('12시간' in f['over'], f"12시간을 넘게는 못 피운다 {f['over']}")
        check(f['pc'] == '5,6,7,8,9' and f['pcNo'] == 5, f"향 세기: 기억 0~3갈래·다 되찾으면 5/6/7/8/9% (떠올리지 않기는 5%) {f['pc']} {f['pcNo']}")
        check(abs(f['burn'] - 60) < 1.5 and f['still'], f"레벨 문에서는 향이 타고(60초 → 60초 줄어듦), 아니면 그대로 {f['burn']} {f['still']}")
        check(abs(f['fr'][0] - 0.5) < 1e-9 and f['fr'][1] == 0 and f['offMore'], f"자리를 비운 동안에도 탄다: 향 1800초가 1시간의 절반 → 몫이 붙는다 {f['fr']} {f['offMore']}")
        check(f['spare'] == 8 - f['nsl'] and f['spare2'] == 8 - f['nsl'] + 1 and f['spare3'] == f['spare2'], f"남는 호박석 = 가진 수 − 낮은 돌/빈 칸 수 {f['spare']} {f['spare2']} {f['spare3']}")
        # --- g. 저장
        g = await lq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          S.lg = {pend:0.5, day:'2026-11-13', free:3, extra:1, inDay:1, seq:2, req:{k:'cast', n:150, c:42, sw:1}, auto:true, inc:1234, st:{t:10, b:5, e:2, q:3, i:7}};
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.same = JSON.stringify(re.lg) === JSON.stringify(S.lg);
          const old = JSON.parse(JSON.stringify(S)); delete old.lg; const o2 = G.mergeState(old).lg; out.old = o2.pend === 0 && o2.req === null && o2.inc === 0 && o2.st.b === 0;
          const bad = JSON.parse(JSON.stringify(S)); bad.lg = {pend:99, req:{k:'constructor', n:1, c:1}, inc:-5, free:'x', extra:99, seq:99, st:{b:-4}}; bad.guard.lv.yongsin = 25;
          const rb = G.mergeState(bad); out.bad = [rb.lg.pend, rb.lg.req, rb.lg.inc, rb.lg.free, rb.lg.extra, rb.lg.seq, rb.lg.st.b, rb.guard.lv.yongsin].join('|'); return out; }""")
        check(g['same'] and g['old'], f"저장 왕복에 lg가 그대로 남고, lg가 없는 예전 저장은 기본값으로 채운다 {g['same']} {g['old']}")
        check(g['bad'] == '2||0|0|2|3|0|10', f"망가진 값은 범위 안으로 다듬는다 {g['bad']}")
        # --- i. 알림
        ni = await lq.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; const lqi = G.MAIN_Q.findIndex(q => q.k === 'l5'); G.setWorld(5); S.quest.main = lqi; S.level = G.MAIN_Q[lqi].n - 5;
          out.on = G.notiList().map(n => n.k).filter(k => k === 'lg' || k === 'eopsin').join();
          const j = S.jump; S.jump = {on:true}; out.jump = G.notiList().map(n => n.k).filter(k => k === 'lg' || k === 'eopsin').join(); S.jump = j;
          G.setWorld(8); S.quest.main = lqi; S.level = G.MAIN_Q[lqi].n - 5; out.w8 = G.notiList().map(n => n.k).filter(k => k === 'lg' || k === 'eopsin').join();
          out.flag = G.noLg; G.setWorld(5); return out; }""")
        check(ni['on'] == 'lg' and ni['jump'] == '' and 'eopsin' in ni['w8'] and ni['flag'] is True, f"알림: 동해 레벨 문에서 'lg' 한 번, 「4부부터 시작」 중에는 안 뜨고, 란카 길에서 'eopsin' {ni}")
        # --- h. 화면 캡처(가로)
        await lq.evaluate(r"""() => { const G = window.__game, S = G.S; G.quiet = true; G.closePage(); G.hideModal(); const lqi = G.MAIN_Q.findIndex(q => q.k === 'l5'); G.setWorld(5); S.quest.main = lqi; S.level = G.MAIN_Q[lqi].n - 5;
          S.gold = 1e60; S.gems = 1e9; S.mat.m3 = 500; S.guard.lv.yongsin = 4; G.guardSet('yongsin'); S.mem = {ch:'yes', p:[4, 2, 0], paid:[true, true, false], fin:false, orbs:0};
          S.lg = {pend:0.24, day:'', free:2, extra:0, inDay:0, seq:1, req:{k:'kill', n:500, c:180, sw:0}, auto:false, inc:8000, st:{t:7200, b:12.4, e:1.9, q:4, i:3000}};
          S.amber.raw = [3, 1, 0, 0]; G.refreshStats(); }""")
        await tab(lq, 'quest')
        await lq.click('[data-qv="lg"]')
        await lq.wait_for_timeout(500)
        lqTxt = await lq.evaluate("() => document.querySelector('#panel').innerText")
        check('수련 기운' in lqTxt and '사냥 수련' in lqTxt and '기억의 향' in lqTxt and '용왕신' in lqTxt and '남은 향' in lqTxt, f"[퀘스트] → [수련 의뢰] 칸에 수련 기운·진행 중인 의뢰·기억의 향·수호신이 보인다")
        await lq.screenshot(path=str(OUT / '93_수련의뢰_칸.png'))
        await lq.evaluate("() => { const S = window.__game.S; S.lg.req = null; S.lg.free = 5; }")
        await lq.wait_for_timeout(500)
        await lq.screenshot(path=str(OUT / '93_수련의뢰_받기전.png'))
        await lq.click('[data-qv="main"]')
        await lq.wait_for_timeout(400)
        mqTxt = await lq.evaluate("() => { const e = document.querySelector('#mqLg'); return e && !e.hidden ? e.innerText : ''; }")
        check('레벨 문' in mqTxt and '수련 의뢰' in mqTxt, f"이야기 카드에 레벨 문 안내 한 줄이 보인다 {mqTxt!r}")
        await lq.screenshot(path=str(OUT / '93_이야기카드_레벨문.png'))
        await lq.evaluate("() => { const G = window.__game, S = G.S; G.closePage(); G.setWorld(8); S.quest.main = G.MAIN_Q.findIndex(q => q.k === 'l5'); S.guard.lv.eopsin = 2; S.guard.lv.yongsin = 4; G.refreshStats(); }")
        await tab(lq, 'grow')
        await lq.wait_for_timeout(300)
        await lq.click('#gv-guard')
        await lq.wait_for_timeout(400)
        gdN = await lq.evaluate("() => document.querySelectorAll('#panel .card.guard').length")
        check(gdN == 7, f"란카 길 [수련] → [수호신]에 카드 일곱 장 {gdN}")
        await lq.screenshot(path=str(OUT / '93_수호신_일곱.png'))
        # 세로 화면
        await lq.set_viewport_size({'width': 390, 'height': 844})
        await lq.evaluate("() => { const G = window.__game, S = G.S; G.closePage(); G.setWorld(5); S.quest.main = G.MAIN_Q.findIndex(q => q.k === 'l5'); S.level = G.MAIN_Q[S.quest.main].n - 5; S.lg.req = {k:'enh', n:20, c:7, sw:0}; S.lg.inc = 5000; }")
        await lq.wait_for_timeout(400)
        await tab(lq, 'quest')
        await lq.click('[data-qv="lg"]')
        await lq.wait_for_timeout(500)
        await lq.screenshot(path=str(OUT / '93_수련의뢰_세로.png'))
        ovf = await lq.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 2")
        check(ovf is False, '세로 화면에서 수련 의뢰가 가로로 넘치지 않는다')
        await ctx28.close()
        # --- j. 짧은 시뮬(세계 5 저장)
        sv = ROOT / 'docs' / 'patch-sea' / 'sim' / 'save_musa_sea1.json'
        if sv.exists():
            ctx28b = await browser.new_context(viewport={'width': 844, 'height': 390})
            sp = await ctx28b.new_page()
            watch(sp, errors, '9-28j ')
            await fresh(sp)
            sv_txt = sv.read_text(encoding='utf-8')
            r28 = await sp.evaluate(SIM, [60, 'musa', {'dt': 0.2, 'load': sv_txt, 'marks': [60]}])
            st28 = await sp.evaluate("() => { const S = window.__game.S; return {st:S.lg.st, w:S.world}; }")
            lgs = st28['st']
            check(lgs['t'] > 0 and (lgs['b'] == 0 or (lgs['b'] + lgs['e']) / lgs['b'] <= 2 + 1e-9), f"짧은 시뮬(세계 5, 1시간): 오류 없이 돌고 배율이 2 이하 {lgs}")
            await fresh(sp)
            await sp.evaluate(SIM, [20, 'musa', {'dt': 0.2, 'load': sv_txt, 'marks': [20], 'nolg': True}])
            st28b = await sp.evaluate("() => window.__game.S.lg.st")
            check(st28b['e'] == 0 and st28b['q'] == 0, f"같은 저장을 nolg로 돌리면 더해진 몫·의뢰가 0 {st28b}")
            await ctx28b.close()
        # @@END-H
        # @@TEST-I (갈래 I(9-4)의 자동 점검 대목은 이 줄 바로 아래에)
        # 9-29) 버티는 힘 — I-1(계측만, 동작은 그대로): 싸움 계측기 TM·회복 한곳으로(heroHeal)·쓰러짐 기록·mergeState·tmAgg·tkLean
        ctx29 = await browser.new_context(viewport={'width': 844, 'height': 390})
        t29 = await ctx29.new_page()
        watch(t29, errors, '9-29 ')
        await fresh(t29)
        a29 = await t29.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.setClass('musa'); S.level = 30; S.chosen = true; G.refreshStats(); G.tmReset();
          const out = {};
          // a. 단계 보스 한 판: 맞은 피해·탕약·쓰러짐
          G.setStage(5); S.inv.potion = 50; S.inv.elixir = 5; S.autoBoss = false; S.myth.elixir = 0; S.myth.lotus = 0;
          G.startBoss(); const B = G.bossRef; B.hp = B.maxHp = 1e15; B.atk = G.ST.maxHp * 0.06;
          for (let i = 0; i < 300; i++) G.update(0.05);
          out.kind = G.TM && G.TM.kind; out.dmg = G.TM ? G.TM.dmg : 0;
          G.hero.hp = G.ST.maxHp * 0.2; G.potCd = 0; const p0 = (G.TM.heal.pot || 0) + (G.TM.heal.elixir || 0); for (let i = 0; i < 10; i++) G.update(0.05); out.pot = (G.TM.heal.pot || 0) + (G.TM.heal.elixir || 0) - p0;
          const f0 = S.rec.falls; G.heroDie();
          out.falls = S.rec.falls - f0; out.aggBoss = G.tmAgg()['0:boss']; out.tm = G.TM && G.TM.kind;
          // 되살아남(불사약)은 쓰러짐으로 세지 않고 revive 로 센다
          for (let i = 0; i < 100; i++) G.update(0.05);
          G.setStage(5); G.startBoss(); S.myth.elixir = 1; const f1 = S.rec.falls; G.hero.hp = 0; G.hero.dead = false; G.heroDie();
          out.revive = {falls:S.rec.falls - f1, hp:G.hero.hp / G.ST.maxHp, dead:G.hero.dead, rv:G.TM && G.TM.heal.revive > 0};
          S.myth.elixir = 0;
          // 사냥터 60초 칸
          G.setStage(5); G.hero.dead = false; for (let i = 0; i < 400; i++) G.update(0.2); out.field = (G.tmAgg()['0:field'] || {}).n;
          // mergeState: rec.falls
          const d = JSON.parse(JSON.stringify(S)); const m = v => { d.rec.falls = v; return G.mergeState(JSON.parse(JSON.stringify(d))).rec.falls; };
          const d0 = JSON.parse(JSON.stringify(S)); delete d0.rec.falls;
          out.merge = [m(7), m(-3), m('x'), m(2.9), G.mergeState(d0).rec.falls];
          return out; }""")
        check(a29['kind'] == 'boss' and a29['dmg'] > 0 and a29['pot'] > 0, f"계측: 보스 한 판에서 맞은 피해와 탕약 회복이 TM에 센다 {a29['kind'], a29['dmg'] > 0, a29['pot'] > 0}")
        check(a29['falls'] == 1 and a29['aggBoss'] and a29['aggBoss']['n'] == 1 and a29['aggBoss']['falls'] == 1 and a29['aggBoss']['why'].get('쓰러짐') == 1 and a29['tm'] != 'boss',
              f"계측: 쓰러지면 S.rec.falls +1, 보스 칸이 닫혀 tmAgg['0:boss'] 에 한 판·쓰러짐 1 {a29['falls'], a29['aggBoss'] and a29['aggBoss']['n']}")
        check(a29['revive']['falls'] == 0 and a29['revive']['hp'] > 0.4 and not a29['revive']['dead'] and a29['revive']['rv'], f"계측: 불사약으로 일어나면 쓰러짐이 아니라 revive 회복으로 센다 {a29['revive']}")
        check((a29['field'] or 0) >= 1, f"계측: 사냥터는 60초마다 끊어 한 칸으로 센다 {a29['field']}")
        check(a29['merge'] == [7, 0, 0, 2, 0], f"mergeState: rec.falls 는 0 이상 정수(없으면 0) {a29['merge']}")
        b29 = await t29.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.setClass('musa'); S.chosen = true; S.level = 30; G.refreshStats(); G.setStage(3); G.tmReset(); G.resetRuntime();
          const out = {}, hero = G.hero, mx = () => G.ST.maxHp;
          for (let i = 0; i < 10; i++) G.update(0.05);                      // 사냥터 칸이 열리게
          const heal = () => Object.assign({}, G.TM.heal);
          // 저절로 차는 회복
          hero.hp = mx() * 0.5; let h0 = heal(); for (let i = 0; i < 10; i++) G.update(0.05); out.regen = (heal().regen || 0) - (h0.regen || 0);
          // 레벨 업
          hero.hp = mx() * 0.5; h0 = heal(); G.gainExp(G.expNeed(S.level) * 1.1); out.level = (heal().level || 0) - (h0.level || 0);
          // 지원 펫(5초마다)
          const si = G.PETS.findIndex(p => p.type === 'sup'); S.pets.lv[si] = 5; S.petEq.sup = si; G.refreshStats();
          hero.hp = mx() * 0.3; h0 = heal(); for (let i = 0; i < 160; i++){ hero.hp = Math.min(hero.hp, mx() * 0.5); G.update(0.05); } out.pet = (heal().pet || 0) - (h0.pet || 0); S.petEq.sup = -1;
          // 넋 치유
          const sk = G.SOULS.find(s => s.kind === 'heal'); hero.hp = mx() * 0.3; h0 = heal(); if (sk) G.soulAct(sk.k, true); out.soul = (heal().soul || 0) - (h0.soul || 0); out.soulK = !!sk;
          // 직접 부르는 함수들: 용사 회복은 최대 체력까지·계측, 동료 회복은 aHeal
          hero.hp = mx() * 0.5; const r = G.heroHeal(1e30, 'pb'); out.cap = hero.hp === mx() && Math.abs(r - mx() * 0.5) < 1e-6 * mx();
          const a = {hp:10, maxHp:100}; const a0 = G.TM.aHeal; const ar = G.allyHeal(a, 500, 'pb'); out.ally = a.hp === 100 && ar === 90 && G.TM.aHeal - a0 === 90;
          // 도인 기술 d_heal
          G.setClass('doin'); S.level = 60; G.unlockSkills(); G.refreshStats(); const di = G.SKILLS.findIndex((_, i) => G.skDef(i).kind === 'd_heal'); out.di = di;
          if (di >= 0){ hero.hp = mx() * 0.5; hero.mp = G.mpMax(); h0 = heal(); out.dheal = G.tryCast(di, 1, true); out.skill = (heal().skill || 0) - (h0.skill || 0); }
          // 꺼짐(tankOff)이든 아니든 같은 체력
          const res = []; for (const off of [false, true]){ G.tankOff = off; hero.hp = mx() * 0.1; G.heroHeal(mx() * 0.3, 'pot'); res.push(Math.round(hero.hp / mx() * 1000)); } G.tankOff = false; out.same = res;
          // tkLean: 같은 재화로 공격만 올린 쌍둥이
          G.setClass('musa'); S.up.hp = 60; S.up.atk = 60; S.up.regen = 40; S.refine.armor.lv = 12; S.gold = 0; G.refreshStats();
          const L1 = G.tkLean('mild'); out.mild = {hp:S.up.hp, atk:S.up.atk > 60, arm:S.refine.armor.lv, i:L1.idx1 < L1.idx0, a:L1.atk1 > L1.atk0};
          const L2 = G.tkLean('hard'); out.hard = {hp:S.up.hp, reg:S.up.regen, arm:S.refine.armor.lv, i:L2.idx1 < L2.idx0, def:S.petEq.def};
          out.bad = G.tkLean('x');
          // tankK: 체력만 곱함(버티는 힘 ×)
          G.tankK = 1; G.refreshStats(); const p1 = G.tankPow(); G.tankK = 0.5; G.refreshStats(); const p2 = G.tankPow(); G.tankK = 1; G.refreshStats(); out.tankK = p2 / p1;
          out.idx0 = G.tankIdx(); out.hasRef = G.tkHas(0); out.on = G.tkOnAt(1, 30);
          out.refN = G.TANK_REF.filter(x => x && x.length >= 2).length; out.onExp = !!G.TANK.on && !G.tankOff && G.tkHas(1);
          out.bands = [G.tkBand(0.69).k, G.tkBand(0.9).k, G.tkBand(1.1).k, G.tkBand(1.4).k];
          return out; }""")
        check(b29['regen'] > 0 and b29['level'] > 0 and b29['pet'] > 0 and (not b29['soulK'] or b29['soul'] > 0), f"회복 한곳으로: 저절로·레벨 업·지원 펫·넋 치유가 TM.heal 의 제 열쇠로 더해진다 {b29['regen'] > 0, b29['level'] > 0, b29['pet'] > 0, b29['soul']}")
        check(b29['cap'] and b29['ally'], f"회복 한곳으로: heroHeal 은 최대 체력까지만 채우고 실제로 찬 양을 돌려주며, allyHeal 은 동료 회복(aHeal)을 센다 {b29['cap'], b29['ally']}")
        check(b29['di'] < 0 or (b29['dheal'] and b29['skill'] > 0), f"회복 한곳으로: 도인 d_heal 이 'skill' 로 센다 {b29['di'], b29.get('dheal'), b29.get('skill')}")
        check(b29['same'][0] == b29['same'][1] == 400, f"I-1 은 동작이 그대로: tankOff 든 아니든 같은 체력으로 찬다 {b29['same']}")
        check(b29['mild']['hp'] == 50 and b29['mild']['atk'] and b29['mild']['arm'] == 7 and b29['mild']['i'] and b29['mild']['a'], f"tkLean('mild'): 체력 −10·재련 −5·공격력 레벨 상승·버티는 힘 하락 {b29['mild']}")
        check(b29['hard']['hp'] == 25 and b29['hard']['reg'] == 30 and b29['hard']['i'] and b29['hard']['def'] == -1 and b29['bad'] is None, f"tkLean('hard'): 체력 −25·체력 회복 30까지·방어 펫 빼기·버티는 힘 하락 {b29['hard']}")
        check(abs(b29['tankK'] - 0.5) < 0.02 and ((b29['refN'] == 0 and (b29['idx0'] is None or b29['idx0'] != b29['idx0']) and b29['hasRef'] is False) or (b29['refN'] > 0 and b29['hasRef'] is True)) and b29['on'] == b29['onExp'] and b29['bands'] == ['danger', 'low', 'ok', 'ease'],
              f"버티는 힘: tankK 0.5 면 절반 · 기준표가 비면 지수 NaN·차면 숫자 · tkOnAt 은 TANK.on·표를 따름 · tkBand 띠 {b29['tankK']:.3f} {b29['bands']}")
        # 짧은 시뮬(무사 20분): 오류 없이 돌고 tanklog·tmlog·쓰러짐 줄
        r29 = await t29.evaluate(SIM, [20, 'musa', {'dt': 0.2, 'marks': [20], 'tanklog': True, 'tmlog': True, 'snapW': [[0, 5]]}])
        check(len(r29['tank']) > 3 and r29['tm'] and any(k.endswith(':field') for k in r29['tm']) and '쓰러짐' in r29['log'][-1] and 'w0s5' in r29['snaps'],
              f"짧은 시뮬: tanklog 기록·tm 에 사냥터·로그 줄에 쓰러짐·세계 가운데 저장 {len(r29['tank'])} {list((r29['tm'] or {}).keys())[:4]}")
        # 9-29b) 버티는 힘 — I-2(장치): 표가 비면 예전과 같게 · 깊은 상처 · 일반 레이드 목숨·광폭 · 큰 살 · 덤벼들기 · 무엇을 올릴까
        t29b = await ctx29.new_page()
        watch(t29b, errors, '9-29b ')
        await fresh(t29b)
        c29 = await t29b.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.TANK.on = true; G.setClass('musa'); S.level = 100; S.chosen = true; S.quest.main = 100; S.raid.tk = 3; G.refreshStats();
          const out = {}, mx = () => G.ST.maxHp;
          const fillT = k => { const L = Math.log10(G.tankPow() / k) - G.tkCls(G.S.cls, 0) + G.tkLagLog(); G.TANK_REF[0] = [[1, L], [900, L]]; };
          const clrT = () => { G.TANK_REF.length = 0; };
          // c. 표가 비어 있으면 예전 방식
          clrT(); G.tankOff = false; G.setStage(20); S.maxStage = 20;
          G.startRaid(5); const R0 = G.raid; out.norm = !!(R0 && R0.norm);
          out.ally0 = R0 && R0.allies ? R0.allies.filter(a => a.npc).map(a => Math.round(a.maxHp / mx() * 100) / 100) : [];
          G.resetRuntime();
          // d. 표를 지수 1로 채우고 비교
          G.setStage(20); fillT(1); G.refreshStats();
          out.on11 = [G.tkOnAt(0, 10), G.tkOnAt(0, 11)]; out.idx = G.tankIdx(20);
          const m1 = G.makeMob(true, 5, 5), m2 = G.makeMob(false, 5, 5), m3 = G.makeMob(false, 5, 5, true);
          out.mob = {hit1b:m1.hit1, hit1m:m2.hit1, oldHit1:m3.hit1, ratio:m2.atk / m3.atk};
          // 덤벼들기
          G.resetRuntime(); G.setStage(20); G.hero.hp = mx(); G.hero.dead = false;
          const mm = G.makeMob(false, G.hero.tx + 1, G.hero.ty); mm.spawnT = 0; mm.hp = mm.maxHp = 1e18; G.mobs.push(mm); G.hero.hp = G.ST.maxHp;
          const hp0 = G.hero.hp; G.update(0.05); out.lunge = {first: G.hero.hp < hp0, h1: mm.hit1};
          // f. 깊은 상처
          G.resetRuntime(); G.hero.hp = mx(); G.hero.dead = false; G.hero.wound = 0;
          G.setStage(20); G.startBoss(); const B = G.bossRef; B.hp = B.maxHp = 1e18; B.atk = 0;
          G.patHitHero(mx() * 0.6, true);
          out.wound = G.hero.wound / mx();
          G.hero.hp = mx() * 0.1; const real = G.heroHeal(mx(), 'pot'); out.cap = [real / mx(), G.hero.hp / mx()];
          G.tankOff = true; G.hero.wound = 0; G.hero.hp = mx() * 0.1; G.patHitHero(mx() * 0.3, true); out.offWound = G.hero.wound; G.tankOff = false;
          G.resetRuntime(); out.wound0 = G.hero.wound;
          // h. 큰 살
          G.setStage(20); G.startBoss(); const BB = G.bossRef; out.big = G.tkBig(BB) / (mx() * 0.55) * Math.min(4, Math.max(0.25, G.tankIdx()));
          G.resetRuntime();
          // i. 일반 레이드: 목숨 3번
          fillT(1); G.refreshStats(); G.startRaid(5); const R = G.raid; out.norm2 = !!(R && R.norm);
          for (let i = 0; i < 3 && G.raid === R; i++){ G.hero.hp = 0; G.hero.dead = false; G.heroDie(); }
          out.lives = {why: R && R.failWhy, falls: R && R.falls};
          G.resetRuntime();
          G.startRaid(5); const R2 = G.raid; if (R2){ R2.time = R2.limit - 70; out.enr = G.tkEnrage(R2); R2.time = R2.limit - 30; out.enr2 = G.tkEnrage(R2); R2.time = R2.limit - 90; out.enr3 = G.tkEnrage(R2); } out.enrT = G.TANK.enrageT; out.enrK = G.TANK.enrageK;
          G.resetRuntime(); clrT();
          return out; }""")
        check(c29['norm'], f"일반 레이드: raid.norm 표시 {c29['norm'], c29['ally0']}")
        check(c29['on11'] == [False, True] and abs(c29['idx'] - 1) < 0.01, f"표가 있으면 이승 11단계부터 켜지고 지수는 표대로 {c29['on11'], c29['idx']}")
        check(c29['mob']['hit1m'] is False and c29['mob']['hit1b'] is True and c29['mob']['oldHit1'] is True, f"몹 공격: 표가 있으면 잡몹은 덤벼들기(hit1 거짓)·보스는 처음부터·old 는 예전 방식 {c29['mob']}")
        check(c29['lunge']['first'] and c29['lunge']['h1'], f"덤벼들기: 처음 닿을 때 한 번 아프다 {c29['lunge']}")
        check(abs(c29['wound'] - 0.3) < 0.02 and abs(c29['cap'][1] - 0.7) < 0.03 and c29['offWound'] == 0 and c29['wound0'] == 0, f"깊은 상처: 받은 피해의 절반이 회복 천장을 내림·tankOff 면 없음·새 싸움 0 {c29['wound'], c29['cap'], c29['offWound']}")
        check(abs(c29['big'] - 1) < 0.02, f"큰 살: 55% ÷ 지수(0.25~4) {c29['big']}")
        check(c29['norm2'] and c29['lives']['why'] == 'lives' and c29['lives']['falls'] >= 3, f"일반 레이드: 용사가 세 번 쓰러지면 목숨이 다해 진다 {c29['lives']}")
        eT, eK = c29['enrT'], c29['enrK']   # 광폭 시작 초·초당 늘어나는 몫은 밸런스 손잡이(TANK.enrageT·enrageK)라 그 값으로 견줌
        check(30 < eT < 70 and abs(c29['enr'] - (1 + eK * (70 - eT))) < 0.01 and c29['enr2'] == 1 and abs(c29['enr3'] - (1 + eK * (90 - eT))) < 0.01,
              f"광폭: {eT}초 뒤 1초마다 +{eK * 100:.0f}% — 30초엔 1배·70초·90초엔 그만큼 {c29['enr'], c29['enr2'], c29['enr3']}")
        d29 = await t29b.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.setClass('musa'); S.level = 100; S.chosen = true; S.quest.main = 100; G.refreshStats();
          const L = Math.log10(G.tankPow()) - G.tkCls(G.S.cls, 0); G.TANK_REF[0] = [[1, L], [900, L]];
          G.tkLean('hard'); const A = G.tkAdvice(); const out = {adv: A ? {k:A.k} : null};
          G.TANK_REF.length = 0; return out; }""")
        check(d29['adv'] is not None, f"무엇을 올리면 버틸까: 공격 쪽만 올린 용사는 조언이 나온다 {d29}")
        # 세계별 안전장치 손잡이(2026-11-14): 아침 응급 처치로 이승만 켰다가(bigFloor 0.6·bossFloor 0.5) 밸런스 2차에서 이승 기준표를 다시 재고 껐다 — 기본값은 모든 세계가 같고(큰 살 55%÷0.25·보스 줄임 없음),
        # 손잡이를 켜면 지수가 아주 낮은 용사도 보스의 큰 살이 최대 체력의 약 90%를 안 넘고 보스 공격이 줄어든다(장치는 남겨 둠)
        e29 = await t29b.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.TANK.on = true; G.setClass('musa'); S.level = 100; S.chosen = true; S.quest.main = 100; S.maxStage = 43; G.refreshStats();
          const out = {}, mx = () => G.ST.maxHp, w0 = S.world;
          const fillT = (w, k) => { const L = Math.log10(G.tankPow() / k) - G.tkCls(S.cls, w) + G.tkLagLog(); G.TANK_REF[w] = [[1, L], [900, L]]; };
          const rel = () => { const m = G.makeMob(true, 5, 5); return m.atk / (G.mAtkT(G.S.stage) * G.tkClsK() * G.tkPast(G.S.stage)); };
          S.world = 0; G.setStage(43);
          out.floors = [G.TANK.bigFloor.slice(), G.TANK.bossFloor.slice()];
          fillT(0, 1); out.r1 = rel();
          fillT(0, 0.06); G.startBoss(); out.big6d = G.tkBig(G.bossRef) / mx(); G.resetRuntime(); out.e6d = rel() / out.r1;   // 기본값(꺼짐)
          G.TANK.bigFloor[0] = 0.6; G.TANK.bossFloor[0] = 0.5;   // 손잡이를 켜고
          fillT(0, 0.06); G.startBoss(); out.i6 = G.tankIdx(43); out.big6 = G.tkBig(G.bossRef) / mx(); G.resetRuntime(); out.e6 = rel() / out.r1;
          fillT(0, 0.3); out.e30 = rel() / out.r1;
          fillT(0, 0.8); out.e80 = rel() / out.r1;
          fillT(0, 0.8); G.startBoss(); out.big80 = G.tkBig(G.bossRef) / mx() * 0.8 / 0.55; G.resetRuntime();
          G.TANK.bigFloor[0] = out.floors[0][0]; G.TANK.bossFloor[0] = out.floors[1][0];   // 되돌림
          // 저승: 큰 살 바닥 0.25·보스 안전장치 없음(예전 값)
          S.world = 1; G.setStage(5); fillT(1, 0.06); G.startBoss(); out.big6h = G.tkBig(G.bossRef) / mx(); G.resetRuntime();
          const r1h = (() => { fillT(1, 1); return rel(); })(); fillT(1, 0.06); out.e6h = rel() / r1h;
          S.world = w0; G.TANK_REF.length = 0; G.resetRuntime();
          return out; }""")
        check(abs(e29['i6'] - 0.06) < 0.005 and 0.5 < e29['big6'] <= 0.93, f"안전장치를 켜면: 지수 6%인 용사에게 5지역 보스의 큰 살은 최대 체력의 90% 안팎(55%÷0.6) {e29['i6'], e29['big6']}")
        check(abs(e29['e6'] - 0.2) < 0.01 and abs(e29['e30'] - 0.6) < 0.01 and abs(e29['e80'] - 1) < 0.01, f"안전장치를 켜면: 보스 공격 지수 6%→0.2배(최저)·30%→0.6배·80%→그대로 {e29['e6'], e29['e30'], e29['e80']}")
        check(abs(e29['big80'] - 1) < 0.02, f"안전장치를 켜도: 지수 80%는 그대로 55%÷지수 {e29['big80']}")
        check(all(x == 0.25 for x in e29['floors'][0]) and all(x == 0 for x in e29['floors'][1]), f"세계별 손잡이: 기본값은 모든 세계 꺼짐(이승도 기준표를 다시 잰 뒤 끔) {e29['floors']}")
        check(abs(e29['big6d'] - 0.55 / 0.25) < 0.02 and abs(e29['e6d'] - 1) < 0.01, f"이승 기본값: 다른 세계와 같음(큰 살 55%÷0.25·보스 공격 줄임 없음) {e29['big6d'], e29['e6d']}")
        check(abs(e29['big6h'] - 0.55 / 0.25) < 0.02 and abs(e29['e6h'] - 1) < 0.01, f"저승은 예전 값 그대로(큰 살 55%÷0.25·보스 공격 줄임 없음) {e29['big6h'], e29['e6h']}")
        await t29b.close()
        await ctx29.close()
        # 9-29c) 궁사는 멀리서 쏘면 덜 맞아요(2026-11-18): 화살 맞은 몬스터는 붙은 뒤 첫 공격 건너뜀(몬스터마다 한 번) · 다른 직업·레이드 보스는 그대로 · 레이드 대상 가중치
        ctx29c = await browser.new_context(viewport={'width': 844, 'height': 390})
        t29c = await ctx29c.new_page()
        watch(t29c, errors, '9-29c ')
        await fresh(t29c)
        c29c = await t29c.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.TANK.on = true; S.level = 100; S.chosen = true; S.quest.main = 100;
          const out = {};
          const mx = () => G.ST.maxHp;
          // 붙은 몹 하나를 만들어 update 한 번에 맞는지 본다(첫 닿음 = 덤벼들기)
          const touch = (cls, mark) => {
            G.setClass(cls); G.refreshStats(); G.resetRuntime(); G.setStage(20); G.hero.hp = mx(); G.hero.dead = false;
            const m = G.makeMob(false, G.hero.tx + 1, G.hero.ty); m.spawnT = 0; m.hp = m.maxHp = 1e18; m.hit1 = false; m.atk = mx() * 0.1; G.mobs.push(m);
            if (mark) G.arrowMark({kind:'arrow'}, m);
            const hp0 = G.hero.hp; G.update(0.05);
            const first = G.hero.hp < hp0 - 1; const hp1 = G.hero.hp;
            m.atkT = 0; G.update(0.05);   // 두 번째 공격 차례
            return {first, second: G.hero.hp < hp1 - 1, arrowed: !!m.arrowed, used: !!m.arrowUsed, hit1: m.hit1};
          };
          out.plain = touch('gungsa', false);         // 화살 안 맞음: 덤벼들기 맞음
          out.arrow = touch('gungsa', true);          // 화살 맞음: 첫 공격 건너뜀, 그 다음은 맞음
          out.musa = touch('musa', false);            // 다른 직업: 그대로
          // 다른 투사체(부적·불)·이미 붙은 뒤·레이드 보스는 표시 안 함
          G.setClass('gungsa'); const mA = {}, mB = {touched:true}, mC = {raid:true};
          G.arrowMark({kind:'charm'}, mA); G.arrowMark({kind:'arrow'}, mB); G.arrowMark({kind:'arrow'}, mC); G.arrowMark({kind:'arrow', toHero:true}, {});
          out.marks = [!!mA.arrowed, !!mB.arrowed, !!mC.arrowed];
          // 단계 보스(처음부터 hit1 참)도 화살을 맞았으면 첫 일반 공격을 건너뜀
          G.setClass('gungsa'); G.refreshStats(); G.resetRuntime(); G.setStage(20); G.hero.hp = mx(); G.hero.dead = false;
          const bm = G.makeMob(true, G.hero.tx + 1, G.hero.ty); bm.spawnT = 0; bm.hp = bm.maxHp = 1e18; bm.atk = mx() * 0.1; G.mobs.push(bm); G.arrowMark({kind:'arrow'}, bm);
          bm.atkT = 0; const hb0 = G.hero.hp; G.update(0.05); const bfirst = G.hero.hp < hb0 - 1; bm.atkT = 0; const hb1 = G.hero.hp; G.update(0.05);
          out.boss = {first: bfirst, second: G.hero.hp < hb1 - 1};
          // 레이드 대상: 궁사가 보스와 4칸 이상이면 덜 뽑힘
          G.setClass('gungsa'); G.refreshStats(); G.resetRuntime(); G.setStage(20); S.maxStage = 20; G.startRaid(5);
          const R = G.raid; out.hasRaid = !!R; out.allies = R ? R.allies.length : 0;
          if (R){
            const share = () => { let h = 0; for (let k = 0; k < 6000; k++) if (G.pickRaidTarget() === G.hero) h++; return h / 6000; };
            out.far = Math.abs(G.hero.tx - R.boss.tx) + Math.abs(G.hero.ty - R.boss.ty);
            out.wFar = G.archerFar(G.hero, 'gungsa'); out.shFar = share();
            G.hero.tx = R.boss.tx - 2; G.hero.ty = R.boss.ty; out.wNear = G.archerFar(G.hero, 'gungsa'); out.shNear = share();
            out.wMusa = G.archerFar(G.hero, 'musa');
            G.hero.tx = R.boss.tx - 6; out.wFar2 = G.archerFar(G.hero, 'gungsa');
          }
          out.arch = [G.ARCHER.far, G.ARCHER.pick];
          G.resetRuntime();
          return out; }""")
        check(c29c['plain']['first'] and c29c['plain']['second'] and not c29c['plain']['arrowed'], f"궁사: 화살을 안 맞은 몹은 붙자마자 덤벼들고 그 뒤도 때림 {c29c['plain']}")
        check((not c29c['arrow']['first']) and c29c['arrow']['second'] and c29c['arrow']['used'] and c29c['arrow']['hit1'], f"궁사: 화살 맞으며 온 몹은 첫 공격(덤벼들기)을 건너뛰고 두 번째부터 때림 {c29c['arrow']}")
        check(c29c['musa']['first'] and c29c['musa']['second'], f"다른 직업(무사): 덤벼들기 그대로 {c29c['musa']}")
        check(c29c['marks'] == [False, False, False], f"표시는 화살만·붙기 전만·레이드 보스 제외 {c29c['marks']}")
        check((not c29c['boss']['first']) and c29c['boss']['second'], f"단계 보스: 화살 맞았으면 첫 일반 공격만 건너뜀 {c29c['boss']}")
        if c29c['hasRaid'] and c29c['allies'] >= 1:
            check(c29c['far'] >= c29c['arch'][0] and abs(c29c['wFar'] - c29c['arch'][1]) < 1e-9 and c29c['wNear'] == 1 and c29c['wMusa'] == 1 and abs(c29c['wFar2'] - c29c['arch'][1]) < 1e-9,
                  f"레이드: 궁사가 보스와 {c29c['arch'][0]}칸 이상이면 대상 가중치 ×{c29c['arch'][1]} · 가까우면·다른 직업이면 1 {c29c['far'], c29c['wFar'], c29c['wNear'], c29c['wMusa']}")
            check(c29c['shFar'] < c29c['shNear'] * 0.85, f"레이드: 멀리 선 궁사는 일반 공격 대상으로 덜 뽑힘 {c29c['shFar']:.3f} < {c29c['shNear']:.3f}")
        else:
            check(False, f"레이드가 안 열림 {c29c}")
        await t29c.close()
        await ctx29c.close()
        # @@END-I
        # @@TEST-J (갈래 J(9-5)의 자동 점검 대목은 이 줄 바로 아래에)
        # 9-30) 물의 신화 9-5단계 가: 직업 적성(맞는 능력) — 표·고르게=1·맞춤/엇나감·피해에 걸림·버프 그대로·각인 한 번 무료·저장·화면·알림
        SIMD = ROOT / 'docs' / 'patch-sea' / 'sim'
        apt_jag = json.loads((SIMD / 'save_jagaek_end.json').read_text(encoding='utf-8'))
        apt_gun = json.loads((SIMD / 'save_gungsa_sea3.json').read_text(encoding='utf-8'))
        apt_mu = json.loads((SIMD / 'save_musa_end.json').read_text(encoding='utf-8'))
        apt_p1 = json.loads((ROOT / 'tools' / 'beta_saves' / '10_musa_part2_start.json').read_text(encoding='utf-8'))['save']
        apt_p3 = json.loads((ROOT / 'tools' / 'beta_saves' / '30_musa_part3_end.json').read_text(encoding='utf-8'))['save']
        ctx30 = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        apg = await ctx30.new_page()
        watch(apg, errors, '9-30 ')
        await fresh(apg)
        await signup(apg, 'apttest', 'abcd', '적성용사')
        APT_LOAD = r"""(save) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); G.hideModal && G.hideModal(); if (G.raid) G.raidEnd(false);
          G.noApt = false; G.aptForce = null; G.aptNeutral = null; G.aptGraceForce = null; G.benchAvg = true;
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '적성용사'; S.bossAuto = false; S.autoBoss = false; G.migrateStory(); G.applyWorld(); G.refreshStats(); G.setStage(S.stage); G.refreshStats(); return {cls:S.cls, w:S.world}; }"""
        # a) 표
        t1 = await apg.evaluate(r"""() => { const G = window.__game, out = {bad:[]};
          for (const c of G.CLASS_ALL){ const M = G.APT_MAIN[c], T = G.APT_TAG[c];
            if (!M || M.length !== 2) out.bad.push(c + ' main'); if (T.s.length !== 15) out.bad.push(c + ' 길이');
            for (const t of [...T.s, T.b, T.c]) if (!M.includes(t)) out.bad.push(c + ' 꼬리표 ' + t);
            for (const a of M) if (!G.APT_ABIL[a]) out.bad.push(c + ' 능력 ' + a); }
          for (const [m, map] of Object.entries(G.APT_CAT)) for (const [k, v] of Object.entries(map)) for (const a of (typeof v === 'string' ? [v] : Object.keys(v))) if (a !== 'x' && !G.APT_ABIL[a]) out.bad.push(m + '.' + k + ' ' + a);
          out.best = [G.ENGR_BEST.jagaek.w, G.ENGR_BEST.doin.a, G.ENGR_BEST.musa.w, G.ENGR_BEST.gungsa.w];
          out.n = G.CLASS_ALL.length; return out; }""")
        check(t1['n'] == 7 and not t1['bad'], f"여섯 직업 모두 맞는 능력 둘 · 기술 꼬리표 15칸이 모두 그 안에 있고 옵션 범주도 능력 열쇠 안이다 {t1['bad']}")
        check(t1['best'] == ['vital', 'swift', 'power', 'vital'], f"추천 각인: 자객 무기 급소 · 도인 갑옷 신속(나머지는 그대로) {t1['best']}")
        # b) 고르게 = 1
        await apg.evaluate(APT_LOAD, apt_jag)
        t2 = await apg.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.aptGraceForce = false; G.aptRebuild('even'); const A = G.aptCalc();
          out.a = [A.a.cr, A.a.cd]; out.m = [G.aptMul('cr'), G.aptMul('cd')]; out.cls = S.cls;
          S.inv.mana = 9999; S.inv.potion = 9999; const run = v => { G.noApt = v; G.aptReset(); return G.bench(30, false).dps; }; const o1 = run(true), n1 = run(false), o2 = run(true), n2 = run(false); G.noApt = false; G.aptReset();   // 번갈아 두 번씩(시작 상태 흔들림을 줄임)
          out.ratio = (n1 + n2) / (o1 + o2); G.aptRebuild('asis'); return out; }""")
        check(t2['cls'] == 'jagaek' and all(abs(x) < 0.1 for x in t2['a']) and all(0.97 <= x <= 1.03 for x in t2['m']) and 0.93 <= t2['ratio'] <= 1.07,
              f"옵션을 고르게 뿌린 3부 끝 자객은 적성 0 · 배율 1 · 보스 피해가 적성 끔과 같다(배율 0.97~1.03, 측정 흔들림 감안해 피해 비 0.93~1.07) {t2}")
        # c) 맞춤 · 엇나감(9-5 가에서 고를 수 있는 능력이 둘 다 있는 무사로 — 자객 치명 확률·도인 공격 속도 등은 나의 새 옵션 줄이 생겨야 닿는다)
        await apg.evaluate(APT_LOAD, apt_mu)
        t3 = await apg.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.aptGraceForce = false; out.cls = S.cls; const M = G.APT_MAIN[S.cls];
          G.aptRebuild('match'); let A = G.aptCalc(); out.match = M.map(a => A.a[a]).concat(M.map(a => G.aptMul(a)));
          G.aptRebuild('miss'); A = G.aptCalc(); out.miss = M.map(a => A.a[a]).concat(M.map(a => G.aptMul(a)));
          G.aptGraceForce = true; G.aptReset(); out.grace = M.map(a => G.aptMul(a)); G.aptGraceForce = false; G.aptReset();
          out.up = G.APT.up; out.dn = G.APT.dn; G.aptRebuild('asis'); return out; }""")
        check(t3['cls'] == 'musa' and all(x >= 0.2 for x in t3['match'][:2]) and all(x >= 1.05 for x in t3['match'][2:]), f"맞는 능력 쪽으로 모으면 적성이 오르고 배율이 1보다 크다 {t3['match']}")
        check(all(x <= -0.35 for x in t3['miss'][:2]) and all(x <= 0.95 for x in t3['miss'][2:]), f"엉뚱한 쪽으로 몰면 적성이 내려가고 배율이 1보다 작다 {t3['miss']}")
        check(all(g > m for g, m in zip(t3['grace'], t3['miss'][2:])) and all(g < 1 for g in t3['grace']), f"적응 기간이면 손해가 줄어든다 {t3['grace']} (끈 때 {t3['miss'][2:]})")
        # d) 피해에 걸림
        await apg.evaluate(APT_LOAD, apt_jag)
        t4 = await apg.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; S.inv.mana = 9999; S.inv.potion = 9999; const run = (f, sk) => { G.aptForce = f; G.aptReset(); const k = S.skSet; if (sk) S.skSet = sk; const d = G.bench(30, false).dps; S.skSet = k; return d; };
          const F = o => Object.assign({atk:1, hp:1, cr:1, cd:1, sk:1, spd:1, cdr:1, boss:1}, o);
          const base = run(F({})); out.cd = run(F({cd:2})) / base; out.cr = run(F({cr:2})) / base; out.atk = run(F({atk:2})) / base;
          out.clone = run(F({cr:2}), [8]) / run(F({}), [8]); G.aptForce = null; G.aptReset(); return out; }""")
        check(t4['cd'] > 1.1 and t4['cr'] > 1.1 and abs(t4['atk'] - 1) < 0.08 and t4['clone'] > 1.3,
              f"자객: 치명 피해·치명 확률 적성은 피해를 키우고 공격력 적성은 상관없다(분신 기술도) {t4}")
        await apg.evaluate(APT_LOAD, apt_mu)
        t4b = await apg.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; S.inv.mana = 9999; S.inv.potion = 9999; const run = (f, sk) => { G.aptForce = f; G.aptReset(); const k = S.skSet; S.skSet = sk; const d = G.bench(20, false).dps; S.skSet = k; return d; };
          out.skill = run({atk:2, hp:1}, S.skSet) / run({atk:1, hp:1}, S.skSet); out.basic = run({atk:2, hp:1}, []) / run({atk:1, hp:1}, []);   // (무사의 꼬리표는 공격력·체력뿐이라 이 둘만 주면 된다)
          // 되받기: 레이드 보스에게 한 번 — 체력 꼬리표 배율에 비례
          G.aptForce = null; G.aptReset(); G.S.raid.tk = 3; const st = G.startRaid(0); const B = G.raid && G.raid.boss; out.st = !!st;
          if (B){ B.pat = B.pat || {stg:100, cd:5, tel:null, grogT:0, wipes:[]}; B.maxHp = B.hp = 1e300; const ctr = f => { G.aptForce = f; B.hp = B.maxHp; B.pat.tel = null; B.stunT = 0; const m0 = G.dmgMeter; G.counterOk(B, false); return G.dmgMeter - m0; };
            const x1 = ctr({hp:1, atk:1}), x2 = ctr({hp:2, atk:1}), x3 = ctr({hp:1, atk:2}); out.ctr = [x2 / x1, x3 / x1]; }
          G.aptForce = null; G.raid && G.raidEnd(false); return out; }""")
        check(t4b['skill'] > 1.3 and t4b['basic'] > 1.5, f"무사: 공격력 적성이 기술 피해와 기본 공격(기술 없이)을 키운다 {t4b['skill']} {t4b['basic']}")
        check(t4b.get('ctr') and abs(t4b['ctr'][0] - 2) < 0.05 and abs(t4b['ctr'][1] - 1) < 0.05, f"되받기 피해는 무사의 체력 꼬리표 배율에 비례하고 공격력 꼬리표와는 상관없다 {t4b.get('ctr')}")
        # e) 버프 수치 그대로
        t5 = await apg.evaluate(r"""() => { const G = window.__game, S = G.S, hero = G.hero, out = {}; G.quiet = true;
          const buf = (f, i) => { G.aptForce = f; G.aptReset(); hero.buffT = 0; hero.sumbiT = 0; hero.sumbiP = 0; G.castSkill(i, 5, true); return [hero.buffT, hero.buffLv, hero.sumbiT || 0, hero.sumbiP || 0]; };
          const a = buf({atk:1, hp:1}, 2), b = buf({atk:2, hp:0.5}, 2); out.musa = JSON.stringify(a) === JSON.stringify(b) && a[0] > 0;
          S.cls = 'jagaek'; G.refreshStats(); G.aptReset(); const c = buf({cr:1, cd:1}, 12), d = buf({cr:2, cd:2}, 12); out.jag = JSON.stringify(c) === JSON.stringify(d); out.jv = c;
          S.cls = 'musa'; G.refreshStats(); G.aptForce = null; G.aptReset(); return out; }""")
        check(t5['musa'] and t5['jag'], f"버프 기술(무사 투혼·자객 숨비 호흡)은 적성이 달라도 수치가 같다 {t5}")
        # f) 각인 한 번 무료
        t6 = await apg.evaluate(r"""(a) => { const [jag, mu] = a, G = window.__game, out = {}; const old = JSON.parse(JSON.stringify(jag)); delete old.apt; old.craft.w = {t:3, e:'hunt', e2:'', f:0, el:0}; old.craft.a = {t:3, e:'swift', e2:'', f:0, el:0};
          const m = G.mergeState(old); out.old = JSON.stringify(m.apt.esw);
          const j2 = JSON.parse(JSON.stringify(jag)); j2.apt = {v:1, t0:0, esw:{}}; const m2 = G.mergeState(j2); out.has = JSON.stringify(m2.apt.esw);
          const o2 = JSON.parse(JSON.stringify(jag)); o2.apt = {v:1, t0:0, esw:{}}; o2.craft.w = {t:3, e:'hunt', e2:'', f:0, el:0}; out.withApt = JSON.stringify(G.mergeState(o2).apt.esw);
          const mm = JSON.parse(JSON.stringify(mu)); delete mm.apt; out.musa = JSON.stringify(G.mergeState(mm).apt.esw);
          const S = G.S; Object.assign(S, m); S.cls = 'jagaek'; S.gems = 1000; G.refreshStats(); const g0 = S.gems; out.ok = G.pickEngr('w', 'vital', true); out.gems1 = S.gems - g0; out.esw = JSON.stringify(S.apt.esw);
          out.ok2 = G.pickEngr('w', 'hunt', true); out.gems2 = S.gems - g0; return out; }""", [apt_jag, apt_mu])
        check(t6['old'] == '{"w":1}' and t6['has'] == '{}' and t6['withApt'] == '{}' and t6['musa'] == '{}', f"적성 칸이 없는 예전 자객 저장(무기 사냥)만 무기 각인 한 번 무료 표시가 생기고, 적성 칸이 있거나 무사면 안 생긴다 {t6['old']}/{t6['has']}/{t6['withApt']}/{t6['musa']}")
        check(t6['ok'] is True and t6['gems1'] == 0 and t6['esw'] == '{}' and t6['ok2'] is True and t6['gems2'] < 0, f"무료 바꾸기는 보석이 안 들고 한 번뿐이며 두 번째는 보석이 든다 {t6['gems1']} {t6['esw']} {t6['gems2']}")
        # g) 저장
        t7 = await apg.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; S.apt = {v:1, t0:1.7e12, esw:{w:1}, note:1};
          const r = G.mergeState(JSON.parse(JSON.stringify(S))); out.rt = JSON.stringify(r.apt) === JSON.stringify({v:1, t0:1.7e12, esw:{w:1}, note:1});
          const bad = JSON.parse(JSON.stringify(S)); bad.apt = {v:1, t0:-5, esw:{w:'x', z:1, a:0}}; const b = G.mergeState(bad).apt; out.bad = [b.t0, JSON.stringify(b.esw)];
          const n = JSON.parse(JSON.stringify(S)); n.apt = 7; n.craft.w.e = 'vital'; out.num = JSON.stringify(G.mergeState(n).apt.esw); return out; }""")
        check(t7['rt'] and t7['bad'][0] == 0 and t7['bad'][1] == '{"w":1}' and t7['num'] == '{}', f"적성 저장 칸이 왕복하고 망가진 값(t0 음수·esw 낯선 키)은 걸러진다 {t7}")
        # h) 화면(궁사 4부 끝)
        await apg.evaluate(APT_LOAD, apt_gun)
        await apg.evaluate("() => { window.__game.aptGraceForce = false; window.__game.aptReset(); }")
        await tab(apg, 'skill'); await apg.wait_for_timeout(500)
        h1 = await apg.evaluate(r"""() => { const t = [...document.querySelectorAll('.apt-t')].map(e => e.textContent); return {n:t.length, atk:t.filter(x => x.includes('×')).length, bf:t.filter(x => x.includes('버프')).length, trait:(document.querySelector('#aptTrait') || {}).textContent || ''}; }""")
        check(h1['n'] == 15 and h1['atk'] >= 8 and h1['bf'] >= 3 and '치명 피해' in h1['trait'] and '공격 속도' in h1['trait'], f"[기술] 기술 15칸에 꼬리표가 붙고(공격 기술은 ×배율, 버프는 버프) 특성 카드에 맞는 능력이 있다 {h1}")
        await apg.evaluate("() => { const r = document.querySelector('#sk-bolt'); if (r) r.scrollIntoView({block:'center'}); }")
        await apg.wait_for_timeout(200)
        await apg.screenshot(path=str(OUT / '95_9-30a_skill.png'))
        await tab(apg, 'grow'); await apg.wait_for_timeout(500)
        h2 = await apg.evaluate(r"""() => { const c = document.querySelector('#aptCard'); window.__ac = c; return {bars:document.querySelectorAll('#aptCard .apt-row').length, stars:[...document.querySelectorAll('.apt-star:not([hidden])')].map(e => e.closest('.nm').textContent.slice(0, 8)),
          head:c ? c.querySelector('.ct').textContent : '', v:[...document.querySelectorAll('#aptCard .apt-v')].map(e => e.textContent)}; }""")
        check(h2['bars'] == 2 and len(h2['stars']) == 2 and any('치명타 피해' in x for x in h2['stars']) and any('공격 속도' in x for x in h2['stars']) and '궁사' in h2['head'], f"[수련] 직업 적성 카드의 막대 둘 · 능력치 줄 ★는 치명타 피해·공격 속도 {h2}")
        await apg.evaluate("() => { document.querySelector('#aptCard details').open = true; window.__game.refreshPanel(); window.__game.refreshPanel(); }")
        h2b = await apg.evaluate("() => ({same:document.querySelector('#aptCard') === window.__ac, where:document.querySelectorAll('#aptWhere .aw').length})")
        check(h2b['same'] and h2b['where'] >= 6, f"갱신해도 적성 카드는 다시 만들어지지 않고 글자만 바뀌며 「어디서 올리나요」가 나온다 {h2b}")
        await apg.evaluate("() => { const r = document.querySelector('#aptWhere'); if (r) r.scrollIntoView({block:'center'}); }")
        await apg.wait_for_timeout(200)
        await apg.screenshot(path=str(OUT / '95_9-30b_grow.png'))
        await apg.evaluate("() => { const G = window.__game; G.closePage(); G.buildTab('gear'); const b = document.querySelector('#seg-craft'); if (b) b.click(); }")
        await apg.wait_for_timeout(300)
        h3 = await apg.evaluate(r"""() => { const w = document.querySelector('#cf-w'); return {has:!!w, star:w ? !!w.querySelector('[data-e=vital] .apt-ok') : false, none:w ? !w.querySelector('[data-e=hunt] .apt-ok') : false, leg:document.body.textContent.includes('잘 맞는 옵션')}; }""")
        if not h3['has']:
            await apg.evaluate("() => { const G = window.__game; G.closePage(); }")
        check(h3['has'] and h3['star'] and h3['none'] and h3['leg'], f"[장비] 조합 공방: 궁사에게 맞는 「급소」에만 ★ · 범례 한 줄 {h3}")
        await apg.screenshot(path=str(OUT / '95_9-30c_craft.png'))
        h4 = await apg.evaluate(r"""() => { const G = window.__game; G.closePage(); G.hideModal && G.hideModal(); G.clsChgAsk('jagaek'); const e = document.querySelector('#ccApt'); const txt = e ? e.textContent : ''; return {has:!!e, txt:txt}; }""")
        if not h4['has']:
            h4 = await apg.evaluate(r"""() => { const G = window.__game; return {has:false, txt:G.aptCcHTML ? '' : 'noaptcc'}; }""")
        check(h4['has'] and '자객' in h4['txt'] and '치명 확률 · 치명 피해' in h4['txt'] and '치명 피해' in h4['txt'] and '공격 속도' in h4['txt'], f"직업 바꾸기 경고 창에 「자객은 맞는 능력…(지금 궁사: …)」 한 줄이 나온다 {h4['txt'][:150]}")
        await apg.evaluate("() => { const r = document.querySelector('#ccApt'); if (r) r.scrollIntoView({block:'center'}); }")
        await apg.wait_for_timeout(200)
        await apg.screenshot(path=str(OUT / '95_9-30d_change.png'))
        await apg.evaluate("() => { const G = window.__game; G.hideModal && G.hideModal(); }")
        ctx30p = await browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2)
        app = await ctx30p.new_page()
        watch(app, errors, '9-30p ')
        await fresh(app)
        await signup(app, 'aptport', 'abcd', '적성세로')
        await app.evaluate(APT_LOAD, apt_gun)
        await app.evaluate("() => { window.__game.aptGraceForce = false; window.__game.aptReset(); }")
        await tab(app, 'grow'); await app.wait_for_timeout(500)
        hp = await app.evaluate("() => { const c = document.querySelector('#aptCard'); const r = c ? c.getBoundingClientRect() : null; return {has:!!c, over:document.documentElement.scrollWidth > window.innerWidth + 2, w:r ? r.width : 0, cw:window.innerWidth}; }")
        check(hp['has'] and not hp['over'] and hp['w'] <= hp['cw'], f"세로 화면에서도 적성 카드가 화면 안에 들어온다 {hp}")
        await app.screenshot(path=str(OUT / '95_9-30e_portrait.png'))
        await ctx30p.close()
        # i) 알림 · 1부 · 짧은 시뮬
        await apg.evaluate(APT_LOAD, apt_jag)
        t8 = await apg.evaluate(r"""(jag) => { const G = window.__game, S = G.S, out = {}; const old = JSON.parse(JSON.stringify(jag)); delete old.apt; old.craft.w = {t:3, e:'hunt', e2:'', f:0, el:0};
          Object.assign(S, G.mergeState(old)); G.refreshStats(); out.k = G.notiList().map(N => N.k).includes('apt');
          const N = G.NOTI.find(x => x.k === 'apt'); const L = N.lines(); out.lines = L.length; out.l1 = L[0]; out.l3 = L[2];
          G.quiet = false; G.noAptNote = false; G.noNoti = false; G.updateNoti(); const el = document.querySelector('#inh'); out.shown = !!(el && !el.hidden && el.textContent.includes('맞는 능력'));
          G.noAptNote = true; G.noNoti = true; G.quiet = true; return out; }""", apt_jag)
        check(t8['k'] and t8['lines'] == 3 and '맞는 능력 둘' in t8['l1'] and '한 번 무료' in t8['l3'] and '급소' in t8['l3'], f"패치 날 까치 알림: 맞는 능력 세 줄(추천 각인이 바뀐 자객은 한 번 무료 줄 포함) {t8['k']} {t8['l3'][:60]}")
        await apg.evaluate("() => { const G = window.__game; G.hideModal && G.hideModal(); const e = document.querySelector('#inh'); if (e) e.hidden = true; }")
        t9 = await apg.evaluate(r"""(a) => { const [p1, p3] = a, G = window.__game, S = G.S, out = {}; G.quiet = true; G.benchAvg = true;
          const r = sv => { Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(sv)))); S.name = '적성용사'; G.migrateStory(); G.applyWorld(); G.refreshStats(); G.setStage(S.stage); S.inv.mana = 9999; S.inv.potion = 9999; G.aptGraceForce = false; G.aptReset();
            G.skSetFix(); const rnd0 = Math.random, seed = z => { let a = z; Math.random = () => { a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; };   /* 치명타·빗나감 같은 우연이 두 번의 재기에서 다르게 나와 비가 1.21~1.22로 흔들렸다 → 두 번 모두 같은 우연 줄로 잰다 */
            G.noApt = true; G.aptReset(); G.refreshStats(); seed(12345); const off = G.bench(90, false).dps; G.noApt = false; G.aptReset(); G.refreshStats(); seed(12345); const on = G.bench(90, false).dps; Math.random = rnd0; return on / off; };   // (2026-11-14 기술 10칸) 예전 8칸 저장은 첫 refreshStats 때 칸이 넓어져서 판마다 먼저 맞추고, 30초면 재사용 29초 기술이 한 번·두 번으로 갈려(10칸에서 순서가 밀리면 두 번째가 30초를 넘김) 90초로 잰다
          out.p1 = r(p1); out.p3 = r(p3); return out; }""", [apt_p1, apt_p3])
        check(0.92 <= t9['p1'] <= 1.24 and 0.92 <= t9['p3'] <= 1.24, f"1·2부 베타 무사 저장은 적성을 켜도 크게 약해지지 않고(0.92 이상) 많이 세지지도 않는다(1.24 이하 — 무사는 공격력 쪽으로 기울어 있어 조금 오른다) {t9}")
        # 짧은 시뮬(자객 3부 끝 5분): 오류 없이 돌고 무기 각인이 급소, 수호신은 맞는 능력 쪽
        await apg.evaluate("() => { window.__game.hideModal && window.__game.hideModal(); }")
        sm = await apg.evaluate(SIM, [5, 'jagaek', {'dt': 0.2, 'load': json.dumps(apt_jag)}])
        t10 = await apg.evaluate("() => { const S = window.__game.S; return {e:S.craft.w.e, g:S.guard.on, n:S.craft.w.t}; }")
        check(len(sm['log']) >= 0 and t10['e'] == 'vital' and t10['g'] in ('chilseong', 'jowang', 'seongju'), f"짧은 시뮬(자객 3부 끝)이 오류 없이 돌고 무기 각인은 급소·수호신은 맞는 쪽이다 {t10}")
        # j) 새 옵션 줄(9-5 나): 호박석 돛·물수리, 영약 공격 속도·치명 확률
        await apg.evaluate(APT_LOAD, apt_gun)
        tj = await apg.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; const sl = G.ALL_SLOTS[0];
          S.amber.raw = [999, 999, 999, 999]; const seen = {}; for (let z = 0; z < 200; z++){ G.ambSet(sl, 2); const st = G.S.amber.st[sl]; for (const k of st.a) seen[k] = (seen[k] || 0) + 1; }
          out.seen = [seen.mast || 0, seen.osprey || 0, Object.keys(seen).length];
          S.amber.st = {}; S.elix = {o:{}, offer:null, qi:0}; G.refreshStats(); G.aptReset();
          const base = {spd:G.seaSum().spd, crit:G.seaSum().crit, opt:G.spdOpt(), aspd:G.ST.aspd, cr:G.ST.crit + G.ST.critOver};
          const put = (a, v) => { S.amber.st = {}; S.amber.st[sl] = {g:2, a:a, b:'b_move', v:v, u:[10, 10, 0], p:50}; G.refreshStats(); G.aptReset(); };
          put(['mast', 'osprey'], [30, 30, 0]);
          out.spd = G.seaSum().spd / base.spd; out.opt = G.spdOpt() - base.opt; out.aspd = G.ST.aspd / base.aspd; out.crit = G.seaSum().crit - base.crit; out.cr = G.ST.crit + G.ST.critOver - base.cr;
          S.amber.st = {}; G.refreshStats(); G.aptReset();
          const [Gk] = G.skGW();
          S.elix.o.bi = {l:[['spd', 5], ['hp', 0]], t:7, n:0}; S.elix.o.pye = {l:[['crit', 5], ['atk', 0]], t:7, n:0}; G.refreshStats(); G.aptReset();
          out.easpd = G.ST.aspd / base.aspd; out.eexp = Math.pow(Gk, 1.25); out.eopt = G.spdOpt() - base.opt; out.ecr = G.ST.crit + G.ST.critOver - base.cr;
          const re = G.mergeState(JSON.parse(JSON.stringify(Object.assign({}, S, {amber:{raw:[0, 0, 0], st:{[sl]:{g:2, a:['mast', 'osprey'], b:'b_move', v:[5, 6, 0], u:[10, 10, 0], p:50}}}}))));
          out.rt = [re.amber.st[sl].a.join(), re.elix.o.bi.l[0][0], re.elix.o.pye.l[0][0]];
          return out; }""")
        check(tj['seen'][0] >= 15 and tj['seen'][1] >= 15 and tj['seen'][2] == 10, f"호박석을 200번 박으면 열 가지 문양이 모두 나오고 돛·물수리도 나온다 {tj['seen']}")
        check(abs(tj['spd'] - 1.25) < 1e-6 and abs(tj['opt'] - 25) < 1e-6 and abs(tj['aspd'] - 1.25) < 1e-6, f"돛 3단이면 공격 속도 ×1.25 · 고르는 옵션의 공격 속도 +25% {tj['spd']} {tj['opt']} {tj['aspd']}")
        check(abs(tj['crit'] - 10) < 1e-6 and abs(tj['cr'] - 0.10) < 1e-6, f"물수리 3단이면 치명타 확률 +10%p {tj['crit']} {tj['cr']}")
        check(abs(tj['easpd'] - tj['eexp']) < 1e-6 and abs(tj['ecr'] - 0.10) < 1e-6 and tj['eopt'] > 0, f"영약 공격 속도 5단은 단계 값 1.25제곱만큼 공격 속도를, 치명타 확률 5단은 +10%p를 더한다 {tj['easpd']:.4f} {tj['eexp']:.4f} {tj['ecr']}")
        check(tj['rt'] == ['mast,osprey', 'spd', 'crit'], f"새 문양·새 영약 효능은 저장·불러오기에서 그대로 남는다 {tj['rt']}")
        # 캡처: 세공(돛·물수리 문양)·영약(공격 속도·치명타 확률 효능)
        await apg.evaluate(r"""() => { const G = window.__game, S = G.S; G.hideModal && G.hideModal(); G.closePage(); S.amber.raw = [9, 9, 9]; G.ambSet(G.ALL_SLOTS[0], 2); const st = S.amber.st[G.ALL_SLOTS[0]]; st.a = ['mast', 'osprey']; st.v = [4, 3, 0]; st.u = [5, 4, 0]; G.refreshStats(); }""")
        await tab(apg, 'gear'); await apg.click('#seg-amber'); await apg.wait_for_timeout(400)
        await apg.evaluate("() => { const e = document.querySelector('.amb-sums'); if (e) e.scrollIntoView({block:'start'}); }"); await apg.wait_for_timeout(250)
        await apg.screenshot(path=str(OUT / '95n_amber.png'))
        await apg.evaluate("() => { const G = window.__game; G.closePage(); }")
        await tab(apg, 'grow'); await apg.click('#gv-elix'); await apg.wait_for_timeout(400)
        await apg.evaluate("() => { const e = document.querySelector('#el-bi'); if (e) e.scrollIntoView({block:'start'}); }"); await apg.wait_for_timeout(250)
        await apg.screenshot(path=str(OUT / '95n_elix.png'))
        await apg.evaluate("() => { const G = window.__game; G.closePage(); G.S.amber.st = {}; G.refreshStats(); }")
        # k) 공격 속도의 길: 도인·궁사의 공격 속도 꼬리표 기술은 돛만큼 더 세다 · 무사는 그대로 · 궁사 조준은 빨리 찬다
        SETMAST = r"""(on) => { const G = window.__game, S = G.S, sl = G.ALL_SLOTS[0]; S.amber.st = on ? {[sl]:{g:2, a:['mast', 'reef'], b:'b_move', v:[30, 0, 0], u:[10, 10, 0], p:50}} : {}; G.refreshStats(); G.aptReset(); }"""
        await apg.evaluate(APT_LOAD, json.loads((SIMD / 'save_doin_ind1.json').read_text(encoding='utf-8')))
        TK_JS = r"""(SET) => { const G = window.__game, S = G.S, out = {}; const set = eval('(' + SET + ')'); S.inv.mana = 9999; S.inv.potion = 9999; S.elix = {o:{}, offer:null, qi:0};
          const pin = {atk:1, hp:1, cr:1, cd:1, sk:1, spd:1, cdr:1, boss:1}; G.aptForce = pin;
          const ids = [0, 3, 4, 5, 6].filter(i => G.skDef(i).atk), sp = () => ids.map(i => G.aptHitMul(i));
          set(false); const a0 = sp(), sk = r => r.dps * (r.by.skill || 0); set(true); G.aptForce = pin; G.aptReset(); const a1 = sp(), d1 = sk(G.bench(30, false));
          G.noApt = true; G.aptReset(); const d2 = sk(G.bench(30, false)); G.noApt = false; G.aptForce = null; set(false);
          out.cls = S.cls; out.ratio = a1.map((x, i) => x / a0[i]); out.n = ids.length; out.bench = d1 / d2; out.opt = G.spdOpt(); return out; }"""
        # 2026-11-30: 이 bench 는 연계·넋이 무작위라 값이 1.25 근처와 0.9대로 갈리는 경우가 있어(독뫼산성과 무관, 전체 점검에서 한 번 0.918) 범위 밖이면 최대 두 번 더 잰다
        for _k in range(3):
            tk = await apg.evaluate(TK_JS, SETMAST)
            if 1.15 <= tk['bench'] <= 1.60: break
        check(tk['cls'] == 'doin' and tk['n'] >= 3 and all(abs(x - 1.25) < 0.01 for x in tk['ratio']), f"도인: 돛 3단이면 공격 속도 꼬리표 공격 기술 피해가 ×1.25다 {tk['ratio']}")
        check(1.15 <= tk['bench'] <= 1.60, f"도인: 돛 3단(적성 배율 1로 고정)이면 기술로 넣는 보스 피해가 적성 끔의 1.15~1.60배다(기술 ×1.25 + 연계·넋 흔들림, bench 의 기술 몫만 비교) {tk['bench']:.3f}")
        await apg.evaluate(APT_LOAD, json.loads((SIMD / 'save_musa_ind1.json').read_text(encoding='utf-8')))
        tk2 = await apg.evaluate(r"""(SET) => { const G = window.__game, S = G.S, out = {}; const set = eval('(' + SET + ')'); S.elix = {o:{}, offer:null, qi:0}; const pin = {atk:1, hp:1, cr:1, cd:1, sk:1, spd:1, cdr:1, boss:1};
          G.aptForce = pin; set(false); const sp = () => [0, 1, 3, 4].filter(i => G.skDef(i).atk).map(i => G.aptHitMul(i)); const a0 = sp(); set(true); G.aptForce = pin; const a1 = sp(); G.aptForce = null; set(false);
          out.same = a0.every((x, i) => Math.abs(x - a1[i]) < 1e-9) && a0.length >= 2; return out; }""", SETMAST)
        check(tk2['same'], "무사: 돛을 올려도 공격력 꼬리표 기술 피해는 그대로다(기본 공격만 빨라진다)")
        await apg.evaluate(APT_LOAD, apt_gun)
        tk3 = await apg.evaluate(r"""(SET) => { const G = window.__game, S = G.S, hero = G.hero, out = {}; const set = eval('(' + SET + ')'); S.elix = {o:{}, offer:null, qi:0};
          const aim = () => { hero.aim = 0; hero.dead = false; hero.moving = false; hero.rollT = 0; hero.buffT = 0; hero.windT = 0; G.updateAim(1); return hero.aim; };
          set(false); const t0 = aim(); set(true); const t1 = aim(); set(false); out.t = [t0, t1, t1 / t0]; out.cls = S.cls; return out; }""", SETMAST)
        check(tk3['cls'] == 'gungsa' and abs(tk3['t'][2] - 1.25) < 0.01, f"궁사: 돛 3단이면 조준이 1.25배 빨리 찬다 {tk3['t']}")
        await apg.evaluate("() => { const G = window.__game; G.aptForce = null; G.noApt = false; G.aptReset(); }")
        # l) sim_apt 한 줄은 점검 안에서 돌리지 않는다(구현 보고에 출력을 붙임) — 도구 파일이 있고 파이썬 문법이 맞는지만 본다
        import py_compile
        try:
            py_compile.compile(str(ROOT / 'tools' / 'sim_apt.py'), doraise=True); sim_ok = True
        except Exception as ex:
            sim_ok = str(ex)
        check(sim_ok is True, f"tools/sim_apt.py 가 있고 문법이 맞는다 {sim_ok}")
        await ctx30.close()
        # @@END-J
        # 10) 앱으로 설치(PWA): 웹서버로 열어 앱 설정·아이콘·오프라인 도우미를 확인하고, 인터넷을 끊고 다시 연다
        srv, base = serve()
        ctxP = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        await ctxP.add_init_script("window.__samhanOnline = {url: ''};")   # 이 점검은 진짜 온라인 서버에 계정을 만들지 않는다
        pp = await ctxP.new_page()
        watch(pp, errors, 'PWA ')
        await pp.goto(base + 'index.html?simtest')
        await pp.wait_for_selector('#lg-id')
        info = await pp.evaluate('''async () => {
          const reg = await Promise.race([navigator.serviceWorker.ready, new Promise(r => setTimeout(() => r(null), 8000))]);
          const man = await (await fetch(document.querySelector('link[rel=manifest]').href)).json();
          const icons = await Promise.all(man.icons.map(i => fetch(i.src).then(r => r.ok && r.headers.get('content-type'))));
          const img = await Promise.all(man.icons.map(i => new Promise(r => { const im = new Image(); im.onload = () => r(im.width); im.onerror = () => r(0); im.src = i.src; })));
          return {sw: !!(reg && reg.active), name: man.name, display: man.display, icons, img, pwa: window.__game.pwa};
        }''')
        check(info['pwa'] and info['sw'] and info['name'] == '삼한 용사 키우기' and info['display'] in ('standalone', 'fullscreen')
              and all(t == 'image/png' for t in info['icons']) and info['img'] == [192, 512, 512], f'앱 설정·아이콘·오프라인 도우미가 준비된다 {info}')
        check(await pp.is_visible('#lg-install'), '로그인 화면에 [앱으로 설치하기]가 보인다')
        await pp.click('#lg-install')
        await pp.wait_for_selector('#mTitle:has-text("앱으로 설치하기")')
        await pp.screenshot(path=str(OUT / '23_앱설치안내.png'))
        await pp.click('#modal-btn-0')
        await pp.wait_for_selector('#lg-id')
        await pp.reload()          # 오프라인 도우미가 이 페이지를 맡게 한 번 더 연다
        await pp.wait_for_selector('#lg-id')
        await pp.wait_for_timeout(500)
        await ctxP.set_offline(True)
        await pp.reload()
        await pp.wait_for_selector('#lg-id', timeout=8000)
        await signup(pp, 'offline1', 'abcd', '산골')
        await pp.wait_for_timeout(1500)
        off = await pp.evaluate('() => ({name: window.__game.S.name, kills: window.__game.S.rec.kills, online: navigator.onLine})')
        check(off['name'] == '산골' and not off['online'], f'인터넷이 끊겨도 게임이 열리고 돌아간다 {off}')
        await pp.screenshot(path=str(OUT / '24_오프라인.png'))
        await ctxP.set_offline(False)
        await tab(pp, 'rec')
        check(await pp.is_visible('#appBtn'), '[정보] 탭에 [앱으로 설치] 단추가 있다')
        await ctxP.close()

        # 11) 베타 테스트 빌드(tools/build.py --beta): 저장 자리가 따로(beta- 머리말)·온라인/앱 설치 끔·베타 띠·시험용 캐릭터, 본 빌드에는 베타 코드가 없음
        bout = ROOT / 'beta' / 'index.html'   # 진짜 주소(…/samhan-hero/beta/)와 같은 자리. patch 브랜치에는 커밋하지 않는다(.gitignore)
        br = subprocess.run([sys.executable, str(ROOT / 'tools' / 'build.py'), '--beta'], capture_output=True, text=True)
        check(br.returncode == 0 and bout.exists(), f'베타 빌드가 만들어진다 {br.stderr[-300:]}')
        main_html = (ROOT / 'index.html').read_text(encoding='utf-8')
        check(all(w not in main_html for w in ('BETA_ONLY', 'BETA_SAVES', 'cs-beta', 'betaTag')) and '/*BETA_BUILD*/false' in main_html, '본 빌드(index.html)에는 베타 전용 코드·시험용 저장이 들어가지 않는다')
        ctxB = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        await ctxB.add_init_script("window.__samhanOnline = {url: 'http://127.0.0.1:9', key: 'sb_publishable_test'};")   # 본 빌드라면 온라인이 켜질 조건(아무 데도 닿지 않는 주소)
        bp = await ctxB.new_page()
        await bp.goto(base + 'index.html?simtest')
        await bp.wait_for_selector('#lg-id')
        m0 = await bp.evaluate('''async () => { await Promise.race([navigator.serviceWorker.ready, new Promise(r => setTimeout(r, 8000))]);
          localStorage.setItem('samhan-accounts-v1', '{"v":1,"accounts":{},"mark":"main"}');
          return {beta: window.__game.beta, on: window.__game.onlineWanted, pwa: window.__game.pwa}; }''')
        await bp.reload(); await bp.wait_for_selector('#lg-id')   # 본 게임의 오프라인 도우미가 이 창을 맡은 상태로
        mk0 = await bp.evaluate("() => Object.fromEntries(Object.keys(localStorage).filter(k => !k.startsWith('beta-')).sort().map(k => [k, localStorage.getItem(k)]))")   # 본 게임이 이 주소에 둔 것(계정 표시 + 이 기기 표 samhan-dev)
        watch(bp, errors, '베타 ')
        await bp.goto(base + 'beta/?simtest')
        await bp.wait_for_selector('#lg-id')
        b0 = await bp.evaluate('''() => ({beta: window.__game.beta, on: window.__game.onlineWanted, pwa: window.__game.pwa, man: !!document.querySelector('link[rel=manifest]'),
          tag: (() => { const e = document.querySelector('#betaTag'); const r = e && e.getBoundingClientRect(); return !!e && r.width > 8 && r.height > 30 && getComputedStyle(e).pointerEvents === 'none'; })(), ver: document.querySelector('.t-ver').textContent, ctl: !!navigator.serviceWorker.controller})''')
        check(m0 == {'beta': False, 'on': True, 'pwa': True} and b0['beta'] and not b0['on'] and not b0['pwa'] and not b0['man'] and b0['tag'] and '베타' in b0['ver'],
              f'베타 빌드는 온라인 서버·앱 설치를 끄고 베타 띠를 보여 준다 {m0} {b0}')
        await bp.screenshot(path=str(OUT / '25_베타_로그인.png'))
        await bp.evaluate('() => { window.__game.noFork = true; }')   # 시험용 캐릭터(후반 저장)에 들어가면 뜨는 갈림길 창은 이 점검에서 끔
        await signup(bp, 'betatest', 'abcd', '베타용사')
        await bp.wait_for_timeout(6500)   # 저장(5초마다)과 본 게임 보관본 되돌리기(6초 뒤)를 기다림
        b1 = await bp.evaluate(r'''async () => {
          const keys = Object.keys(localStorage), ses = Object.keys(sessionStorage);
          const main = JSON.parse(localStorage.getItem('samhan-accounts-v1') || '{}');
          let cached = null;
          try { const ck = (await caches.keys()).find(k => k.startsWith('samhan-')), c = await caches.open(ck || 'samhan-none'), r = await c.match(new URL('../index.html', location.href).href); cached = r ? /\/\*BETA_BUILD\*\/(true|false)/.exec(await r.text())[1] : 'none'; } catch (e) { cached = 'err'; }
          const regs = (await navigator.serviceWorker.getRegistrations()).map(r => new URL(r.scope).pathname);
          return {beta: keys.filter(k => k.startsWith('beta-')).sort(), other: keys.filter(k => !k.startsWith('beta-')).sort(), otherV: Object.fromEntries(keys.filter(k => !k.startsWith('beta-')).sort().map(k => [k, localStorage.getItem(k)])), ses, mainMark: main.mark, mainAcc: Object.keys(main.accounts || {}), cached, regs, name: window.__game.S.name}; }''')
        check(b1['name'] == '베타용사' and any(k == 'beta-samhan-accounts-v1' for k in b1['beta']) and any(k.startswith('beta-samhan-hero-v1:betatest:') for k in b1['beta'])
              and 'samhan-accounts-v1' in b1['other'] and b1.pop('otherV') == mk0 and 'beta-samhan-dev' in b1['beta'] and b1['mainMark'] == 'main' and b1['mainAcc'] == [] and all(k.startswith('beta-') for k in b1['ses']),
              f'베타의 계정·캐릭터·설정은 모두 beta- 자리에 저장되고 본 게임 저장은 건드리지 않는다(본 게임이 둔 것은 글자 하나 안 바뀜) {b1}')
        check(b0['ctl'] and b1['cached'] == 'false' and b1['regs'] == ['/'], f'베타를 열어도 본 게임의 오프라인 보관본은 본 게임 그대로이고, 베타는 오프라인 도우미를 따로 등록하지 않는다 {b0["ctl"]} {b1["cached"]} {b1["regs"]}')
        await bp.screenshot(path=str(OUT / '25b_베타_플레이.png'))
        await bp.click('#charBtn'); await bp.click('#modal-btn-1')
        await bp.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
        check(await bp.is_visible('#cs-beta'), '베타의 캐릭터 고르기 창에 [시험용 캐릭터로 시작]이 있다')
        await bp.click('#cs-beta')
        await bp.wait_for_selector('#mTitle:has-text("시험용 캐릭터")')
        await bp.screenshot(path=str(OUT / '25c_베타_시험용캐릭터.png'))
        nsave = await bp.evaluate('() => document.querySelectorAll("#mBody [data-bi]").length')
        if nsave:
            for bi in range(nsave):
                await bp.click(f'#mBody [data-bi="{bi}"]')
                await bp.wait_for_function('() => window.__game.session && document.querySelector("#modal").hidden')
                await bp.wait_for_timeout(1500)
                bs = await bp.evaluate('''() => { const G = window.__game, S = G.S; G.update(0.05); G.render();
                  return {name: S.name, lv: S.level, w: S.world, q: S.quest.main, atk: G.ST.atk > 0, cut: !!G.cut, n: JSON.parse(localStorage.getItem('beta-samhan-accounts-v1')).accounts.betatest.chars.length}; }''')
                check(bs['lv'] > 1 and bs['atk'] and bs['n'] == 2 and bs['name'] != '베타용사' and bs['q'] >= 113, f'시험용 캐릭터 {bi + 1}번으로 바로 들어간다(이야기 진행도 그대로) {bs}')
                if bi == 0:
                    await bp.screenshot(path=str(OUT / '25d_베타_시험용_시작.png'))
                await bp.click('#charBtn'); await bp.click('#modal-btn-1')
                await bp.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
                await bp.evaluate('''() => { const cards = document.querySelectorAll('#mBody .char[data-cid]'); cards[cards.length - 1].click(); }''')   # 방금 만든 시험용 캐릭터를 지워 다음 것을 받을 자리를 냄
                await bp.click('#cs-del'); await bp.click('#modal-btn-1')
                await bp.wait_for_selector('#mTitle:has-text("캐릭터 고르기")')
                await bp.click('#cs-beta')
                await bp.wait_for_selector('#mTitle:has-text("시험용 캐릭터")')
        # 부적 버프 칩(2026-11-18): 버프 0·1·5개일 때 세로·가로 모두 단계 이름·보스 막대·단추와 겹치지 않는다
        for vw, vh, nm in ((390, 844, '세로'), (844, 390, '가로')):
            ctxBf = await browser.new_context(viewport={'width': vw, 'height': vh}, device_scale_factor=2)
            bf = await ctxBf.new_page()
            watch(bf, errors, f'버프{nm} ')
            await fresh(bf)
            await signup(bf, 'bufftest', 'abcd', '버프용사')
            await bf.wait_for_timeout(600)
            for nb in (0, 1, 5):
                bfr = await bf.evaluate("""(nb) => { const G = window.__game, S = G.S; G.quiet = true; const ks = Object.keys(G.BUFFS);
                  ks.forEach((k, i) => { S.buff[k] = i < nb ? 47 * 60 : 0; }); G.update(0.05); G.render();
                  const cr = document.querySelector('#cv, canvas').getBoundingClientRect(), R = G.ovRects, ov = (a, b) => !(a[2] <= b[0] || b[2] <= a[0] || a[3] <= b[1] || b[3] <= a[1]);
                  const off = [cr.left, cr.top], abs = r => r ? [r[0] + off[0], r[1] + off[1], r[2] + off[0], r[3] + off[1]] : null;
                  const buff = abs(R.buff), stage = abs(R.stage), boss = abs(R.boss);
                  const btns = [...document.querySelectorAll('button, .topr, .log, #chatBtn, #mapBtn')].filter(e => { const b = e.getBoundingClientRect(); return b.width > 0 && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && b.bottom <= cr.top + G.ovBot + 40; }).map(e => { const b = e.getBoundingClientRect(); return [e.id || e.className, [b.left, b.top, b.right, b.bottom]]; });
                  const hits = buff ? btns.filter(x => ov(buff, x[1])).map(x => x[0]) : [];
                  return {n: buff ? 1 : 0, buff, stage: !!stage, boss: !!boss, hitStage: !!(buff && stage && ov(buff, stage)), hitBoss: !!(buff && boss && ov(buff, boss)), hits, inside: !buff || (buff[0] >= 0 && buff[2] <= innerWidth), top: buff ? buff[1] >= stage[3] : true, ovBot: G.ovBot}; }""", nb)
                await bf.wait_for_timeout(150)
                await bf.screenshot(path=str(OUT / f'96_buff_{nm}_{nb}.png'))
                check(bfr['n'] == (1 if nb else 0) and not bfr['hitStage'] and not bfr['hitBoss'] and not bfr['hits'] and bfr['inside'] and bfr['top'], f'{nm} 화면 버프 {nb}개: 버프 칩이 단계 이름·보스 막대·단추와 겹치지 않고 화면 안에 있다 {bfr}')
            await ctxBf.close()
        await ctxB.close()

        # 만렙 700(2026-11-19): 수미산 상한 700 · 모음 전환 · 저장 호환 · 초월의 조각 · 초월의 경지 잠김 카드
        ctxM = await browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2)
        mp = await ctxM.new_page()
        watch(mp, errors, '만렙700 ')
        await fresh(mp)
        await signup(mp, 'max700', 'abcd', '칠백용사')
        await mp.wait_for_timeout(500)
        msave = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        LOADM = r"""(save) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage(); G.hideModal && G.hideModal(); if (G.raid) G.raidEnd(false);
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '칠백용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.refreshStats(); return {w:S.world, lv:S.level, q:S.quest.main}; }"""
        m0 = await mp.evaluate(LOADM, msave)
        a = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, snap = () => JSON.parse(JSON.stringify(S));
          out.cap = G.LV_CAP[10]; out.capNow = G.levelCap(); out.ver = G.SAVE_BUILD_;
          const base = snap();
          // A1: 모음 50 → +15레벨
          S.expBank = 50; S.exp = 0; out.a1 = G.capRaiseFix(); out.a1l = S.level; out.a1b = S.expBank;
          // A3: 저장 → 다시 들어와도 두 번 주지 않음
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); Object.assign(S, re); out.a3 = G.capRaiseFix(); out.a3l = S.level;
          // A2: 모음 500 → 최대 30레벨
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(base)))); S.expBank = 500; S.exp = 0; S.trans.lvGot = 0; S.trans.shard = 0; out.a2 = G.capRaiseFix(); out.a2l = S.level; out.d2 = [S.trans.shard, S.trans.lvGot];
          // A4: 젖의 바다(세계 9) 만렙 583 모음은 그대로
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(base)))); S.world = 9; S.level = 583; S.exp = 0; S.expBank = 20; out.a4 = G.capRaiseFix(); out.a4l = [S.level, S.expBank];
          // A5: Lv.700에서 경험치를 넣으면 레벨 그대로, 모음만 늘어남
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(base)))); S.level = 700; S.exp = 0; S.expBank = 0; S.trans.lv = 0; S.trans.exp = 0; G.gainExp(G.expNeed(700) * 2.5, {raw:true}); out.a5 = [S.level, +S.expBank.toFixed(2), S.trans.lv >= 2];
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(base)))); G.refreshStats(); return out; }""")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.level = 700; S.exp = 0; S.expBank = 2.5; S.trans.lv = 100; S.trans.exp = 0; }")
        await mp.wait_for_timeout(300)
        a['hud'] = await mp.evaluate("() => { const G = window.__game; G.update(0.05); G.render(); return document.querySelector('#xpnum').textContent; }")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.level = 600; S.expBank = 0; S.trans.lv = 0; S.trans.exp = 0; S.trans.rGot = 0; G.refreshStats(); }")
        check(a['cap'] == 700 and a['capNow'] == 700 and a['ver'] == 6, f"만렙 700: 수미산 레벨 상한 700, 저장 판 6 {a['cap']} {a['capNow']} {a['ver']}")
        check(a['a1'] == 15 and a['a1l'] == 615 and a['a1b'] == 0, f"모음 전환 A1: 수미산 Lv.600 모음 50 → 접속할 때 +15레벨(Lv.615), 모음 0 {a['a1']} {a['a1l']} {a['a1b']}")
        check(a['a2'] == 30 and a['a2l'] == 630 and a['d2'] == [30, 3], f"모음 전환 A2: 모음 500 → 최대 +30레벨(Lv.630) · 오름 보상 610·620·630에서 조각 +30 {a['a2']} {a['a2l']} {a['d2']}")
        check(a['a3'] == 0 and a['a3l'] == 615, f"모음 전환 A3: 저장해 다시 들어와도 두 번 주지 않음 {a['a3']} {a['a3l']}")
        check(a['a4'] == 0 and a['a4l'] == [583, 20], f"모음 전환 A4: 젖의 바다 만렙(583)의 모음은 건드리지 않음 {a['a4']} {a['a4l']}")
        check(a['a5'] == [700, 0, True], f"모음 전환 A5: Lv.700에서 경험치는 모음이 아니라 초월의 경지로 쌓임(레벨 그대로, 모음 0, 경지 2단 이상) {a['a5']}")
        check('경지 100단 · 모음 2.5' in a['hud'], f"모음 전환 A5: 경지 100단이면 넘친 경험치는 모음에 쌓이고 HUD에 「경지 100단 · 모음」 {a['hud']}")
        b = await mp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}, old = JSON.parse(JSON.stringify(save));
          const m1 = G.mergeState(JSON.parse(JSON.stringify(old))); out.b1a = [m1.trans.shard, m1.trans.lvGot, m1.trans.lv, m1.trans.buy.wk, Object.keys(m1.trans.buy.got).length, m1.level];
          const bad = JSON.parse(JSON.stringify(old)); bad.trans = {shard:-5, total:'x', lvGot:99, lv:-1, exp:'zz', buy:'x'};
          const m2 = G.mergeState(bad); out.b1b = [m2.trans.shard, m2.trans.lvGot, m2.trans.lv, m2.trans.exp, m2.trans.buy.wk, Object.keys(m2.trans.buy.got).length];
          const ok = JSON.parse(JSON.stringify(old)); ok.trans = {shard:12, total:30, lvGot:2, lv:0, exp:0, buy:{wk:'2026-11-16', got:{t_whet:2, nope:5, t_ticket:99}}};
          const m3 = G.mergeState(ok); out.b1c = [m3.trans.shard, m3.trans.total, m3.trans.lvGot, JSON.stringify(m3.trans.buy.got)];
          const l = JSON.parse(JSON.stringify(old)); l.level = 650; l.best.l10 = 650; const m4 = G.mergeState(l); out.b2 = [m4.level, m4.best.l10];
          const h = JSON.parse(JSON.stringify(old)); h.level = 650; h.world = 9; const m5 = G.mergeState(h); out.b2h = m5.level;   // 젖의 바다는 583에서 잘림
          return out; }""", msave)
        check(b['b1a'] == [0, 0, 0, '', 0, 600], f"초월 저장 B1: 예전 저장(trans 없음)은 기본값으로 {b['b1a']}")
        check(b['b1b'] == [0, 10, 0, 0, '', 0], f"초월 저장 B1: 이상한 값은 0·범위 안으로 다듬어짐 {b['b1b']}")
        check(b['b1c'][:3] == [12, 30, 2] and b['b1c'][3] == '{"t_whet":2,"t_ticket":7}', f"초월 저장 B1: 정상 값은 그대로, 모르는 물건·한도 넘은 횟수만 정리 {b['b1c']}")
        check(b['b2'] == [650, 650] and b['b2h'] == 583, f"저장 호환 B2: 수미산 Lv.650 저장이 600으로 잘리지 않고, 다른 땅은 그 땅 상한으로 {b['b2']} {b['b2h']}")
        f = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {};
          const oldNeed = L => 10 * Math.pow(1.11, Math.min(L, 100) - 1) * Math.pow(1.04, Math.max(0, Math.min(L, 300) - 100)) * Math.pow(1.02, Math.max(0, L - 300));
          out.same = [1, 50, 100, 101, 250, 300, 301, 450, 599, 600, 650, 700].every(L => Math.abs(G.expNeed(L) / oldNeed(L) - 1) < 1e-12);
          out.exact = Array.from({length:600}, (_, i) => i + 1).every(L => G.expNeed(L) === oldNeed(L));
          S.level = 600; G.refreshStats(); const a6 = G.ST.atk; S.level = 700; G.refreshStats(); const a7 = G.ST.atk; S.level = 600; G.refreshStats();
          out.lv = +(a7 / a6).toFixed(3); out.curve = [G.CURVE.need4, G.CURVE.lv3]; return out; }""")
        check(f['exact'] and f['same'], f"영향 0 F1: 필요 경험치 식이 Lv.1~600에서 예전 식과 글자까지 같고 601~700도 같은 걸음 {f}")
        check(abs(f['lv'] - 1.647) < 0.01, f"레벨 효과: Lv.600 → 700에서 공격력 ×{f['lv']}(×1.647) {f['curve']}")
        # (2026-11-29 6부: 끝없는 신화의 조건 단계가 마지막 땅(ENDLESS_W)을 따라 가서 이제 버들골 s11 — 예전 이름 s10 대신 G.ENDLESS_W로 센다. 게임 규칙은 그대로)
        # C: 끝없는 신화 4번째(그대로)·5번째부터(보석 500 + 초월의 조각 1)
        # (2026-12-01 7부 틀 ②-가: 끝없는 신화 목표 단계가 「받는 순간의 최고 단계 + 2」로 바뀌어 받기 전에 그 단계까지 가 준다 — meet(). 번호·보석·조각은 그대로)
        c = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; S.quest.myth = 0; S.quest.mythN = 0; S.quest.main = G.MAIN_Q.length + 3; S.best['s' + G.ENDLESS_W] = 999; S.trans.shard = 0; S.trans.total = 0; G.luck = 0.99;   // 퀘스트 행운(6% 신화 보물·보석 덤)을 꺼서 보석이 딱 맞게
          const meet = () => { S.best['s' + G.ENDLESS_W] = Math.max(S.best['s' + G.ENDLESS_W], G.mainQuest().n); };
          const q4 = G.mainQuest(); out.q4 = [q4.t, q4.gems, q4.ts || 0]; meet(); let g0 = S.gems; G.claimMain(); out.r4 = [S.gems - g0 >= 6200 && S.gems - g0 < 6200 + 2000000, S.trans.shard];
          const q5 = G.mainQuest(); out.q5 = [q5.t, q5.gems, q5.ts || 0]; meet(); g0 = S.gems; G.claimMain(); out.r5 = [S.gems - g0, S.trans.shard];
          S.quest.myth = 0; S.quest.mythN = 0; S.quest.main = G.MAIN_Q.length; out.q1 = [G.mainQuest().gems, G.mainQuest().ts || 0]; S.quest.main = G.MAIN_Q.length + 109; out.q110 = [G.mainQuest().gems, G.mainQuest().ts || 0, G.mainQuest().n - S.best['s' + G.ENDLESS_W]];   // n은 이제 「번호」가 아니라 「그때 최고 단계 + 2」 → 최고 단계와의 차 2
          // 새 방식(6부 틀 ①): main은 이야기 끝(347)에 머물고 깬 횟수는 quest.myth — 같은 번호·보석·조각, 받으면 myth만 오른다
          S.quest.main = G.MAIN_Q.length; S.quest.myth = 3; S.quest.mythN = 0; const n4 = G.mainQuest(); out.n4 = [n4.t, n4.gems, n4.ts || 0]; meet(); g0 = S.gems; G.claimMain(); out.nr4 = [S.gems - g0 >= 6200 && S.gems - g0 < 6200 + 2000000, S.trans.shard, S.quest.main === G.MAIN_Q.length, S.quest.myth];
          S.quest.myth = 0; S.quest.mythN = 0; S.quest.main = G.MAIN_Q.length + 4; G.luck = null; return out; }""")
        check(c['q4'] == ['끝없는 신화 4', 6200, 0] and c['r4'][1] == 0 and c['q5'] == ['끝없는 신화 5', 500, 1] and c['r5'] == [500, 1] and c['q1'] == [5300, 0] and c['q110'] == [500, 1, 2] and c['n4'] == ['끝없는 신화 4', 6200, 0] and c['nr4'][0] and c['nr4'][2:] == [True, 4],
              f"끝없는 신화 보상 C1: 1~4번째는 예전 그대로(보석 5,300~6,200), 5번째부터 보석 500 + 초월의 조각 1 {c}")
        # D: 오름 보상 · 주간 상자
        d = await mp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {};
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '칠백용사'; S.level = 609; S.exp = 0; S.trans.shard = 0; S.trans.lvGot = 0; S.expBank = 0; S.world = 10;
          const need = G.expNeed(609); G.gainExp(need * 2.1, {raw:true}); out.d1 = [S.level, S.trans.shard, S.trans.lvGot];
          G.transLvCheck(); const re = G.mergeState(JSON.parse(JSON.stringify(S))); Object.assign(S, re); G.transLvCheck(); out.d1b = [S.trans.shard, S.trans.lvGot];
          S.level = 700; S.trans.lvGot = 9; G.transLvCheck(); out.d1c = [S.trans.shard, S.trans.lvGot]; G.transLvCheck(); out.d1d = S.trans.lvGot;
          // D3: 주간 상자 — 이야기 전 / 후
          const wk = G.weekKey(); const full = () => { S.week = {key:wk, wp:{}, wgot:G.WEEKLY.map(W => W.key), wall:false}; };
          S.trans.shard = 0; S.quest.main = 340; full(); G.claimWeekAll(); out.d3a = S.trans.shard;
          S.quest.main = G.MAIN_Q.length + 1; full(); G.claimWeekAll(); out.d3b = S.trans.shard;
          return out; }""", msave)
        check(d['d1'] == [611, 10, 1] and d['d1b'] == [10, 1], f"오름 보상 D1: Lv.609 → 611이면 조각 +10 한 번, 다시 들어와도 또 안 줌 {d['d1']} {d['d1b']}")
        check(d['d1c'] == [20, 10] and d['d1d'] == 10, f"오름 보상: Lv.700까지 열 번(합 100), 그 뒤는 더 안 줌 {d['d1c']} {d['d1d']}")
        check(d['d3a'] == 0 and d['d3b'] == 5, f"주간 상자 D3: 이야기 중에는 조각 0, 끝없는 신화에서는 +5 {d['d3a']} {d['d3b']}")
        # E: 조각 상점
        e = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {};
          S.quest.main = G.MAIN_Q.length + 1; S.world = 10; S.trans.shard = 3; S.trans.buy = {wk:G.weekKey(), got:{}}; S.inv.whet = 0; const tk0 = S.raid.tk;
          out.e1a = [G.buyTrans('t_whet'), S.inv.whet, S.trans.shard]; out.e1b = [G.buyTrans('t_ticket'), S.raid.tk - tk0, S.trans.shard]; out.e1c = [G.buyTrans('t_whet'), G.transShopState(G.TRANS_SHOP[1]).ok, S.inv.whet, S.trans.shard];
          S.trans.shard = 50; S.trans.buy = {wk:G.weekKey(), got:{}}; let n = 0; for (let i = 0; i < 9; i++) if (G.buyTrans('t_ticket')) n++; out.e2a = [n, S.trans.shard, G.transShopState(G.TRANS_SHOP.find(x => x.id === 't_ticket')).why];
          G.addTime(8 * 86400000); out.e2b = G.transShopState(G.TRANS_SHOP.find(x => x.id === 't_ticket')).ok; G.addTime(-8 * 86400000);
          S.trans.shard = 20; S.trans.buy = {wk:G.weekKey(), got:{}}; const bx = S.gems; out.e3 = [G.buyTrans('t_box'), S.trans.shard, S.gems === bx || S.gems >= bx - 1000];
          S.trans.shard = 0; S.trans.total = 0; S.trans.buy = {wk:'', got:{}};
          return out; }""")
        check(e['e1a'] == [True, 11, 1] and e['e1b'] == [True, 1, 0] and e['e1c'][0] is False and e['e1c'][1] is False and e['e1c'][3] == 0,
              f"조각 상점 E1: 조각 3개로 숫돌 묶음(2)·토벌패(1), 모자라면 못 삼 {e['e1a']} {e['e1b']} {e['e1c']}")
        check(e['e2a'] == [7, 43, '이번 주 다 샀어요'] and e['e2b'] is True, f"조각 상점 E2: 토벌패는 이번 주 7번까지(「이번 주 다 샀어요」), 다음 주 월요일이 지나면 다시 삼 {e['e2a']} {e['e2b']}")
        check(e['e3'][0] is True and e['e3'][1] == 10, f"조각 상점: 꾸미기 상자는 조각 10개로 한 번 열림 {e['e3']}")
        # 표시: 이야기 중 용사에게는 안 보임 / 끝없는 신화에서는 보임
        async def trans_ui(mainq, shard):
            await mp.evaluate("([q, sh]) => { const G = window.__game, S = G.S; G.quiet = true; G.closePage(); S.world = 10; S.quest.main = q; S.trans.shard = sh; G.update(0.05); G.render(); }", [mainq, shard])
            await mp.wait_for_timeout(250)
            await tab(mp, 'shop')
            await mp.wait_for_timeout(300)
            r = await mp.evaluate("""() => ({chips:[...document.querySelectorAll('.shop-cats .chip')].map(b => b.textContent), cur:!document.querySelector('#curTrans').hidden, curTxt:document.querySelector('#transTop').textContent})""")
            await mp.evaluate("() => window.__game.closePage()")
            await tab(mp, 'grow')
            await mp.wait_for_timeout(300)
            r['gv'] = await mp.evaluate("() => !!document.querySelector('#gv-trans')")
            await mp.evaluate("() => window.__game.closePage()")
            return r
        u0 = await trans_ui(340, 0)
        check('조각' not in u0['chips'] and not u0['cur'] and not u0['gv'], f"초월 표시 E3: 이야기 중인 용사에게는 [상점] 「조각」 칸·재화 칸·[수련] 「초월」 단추가 안 보임 {u0}")
        u1 = await trans_ui(349, 12)
        check('조각' in u1['chips'] and u1['cur'] and u1['curTxt'] == '12' and u1['gv'], f"초월 표시: 이야기를 마치면 [상점] 「조각」 칸·재화 칸(12)·[수련] 「초월」 단추가 보임 {u1}")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.world = 10; S.level = 640; S.trans.lvGot = 4; S.trans.shard = 12; S.expBank = 0; G.update(0.05); }")
        await tab(mp, 'shop'); await mp.click('.shop-cats .chip[data-c="trans"]'); await mp.wait_for_timeout(400)
        await mp.screenshot(path=str(OUT / '97a_조각상점.png'))
        sh = await mp.evaluate("() => ({rows:document.querySelectorAll('#panel .list .row').length, txt:document.querySelector('#panel').textContent, dis:[...document.querySelectorAll('#panel .buy')].filter(b => b.disabled).length})")
        check(sh['rows'] == 5 and '이번 주 10번 남음' in sh['txt'] and '산삼 탕약 묶음' in sh['txt'] and '꾸미기 상자' in sh['txt'], f"[상점] → [조각]: 임시 물건 5종과 주 한도가 보임 {sh['rows']}")
        await mp.evaluate("() => window.__game.closePage()")
        await tab(mp, 'grow'); await mp.click('#gv-trans'); await mp.wait_for_timeout(400)
        await mp.screenshot(path=str(OUT / '97b_초월의경지_잠김.png'))
        gt = await mp.evaluate("() => ({txt:document.querySelector('#panel').textContent, bar:document.querySelector('#trBar').style.width, hold:document.querySelectorAll('#panel [data-hold]').length})")
        check('잠김' in gt['txt'] and 'Lv.700에 닿으면 열려요' in gt['txt'] and gt['bar'] == '40%' and gt['txt'].count('받음') == 4 and '초월의 조각' in gt['txt'], f"[수련] → [초월]: 잠김 카드(진행 40%·오름 보상 4칸 받음) {gt['bar']} {gt['txt'].count('받음')}")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.level = 700; S.exp = 0; S.trans.lvGot = 10; S.expBank = 3.5; S.trans.lv = 0; S.trans.exp = 0; G.update(0.05); }")
        await mp.wait_for_timeout(400)
        await mp.screenshot(path=str(OUT / '97c_초월의경지_700.png'))
        g7 = await mp.evaluate("() => document.querySelector('#panel').textContent")
        check('0단' in g7 and '모음 3.5' in g7 and '준비 중' not in g7 and '잠김' not in g7, f"[수련] → [초월]: Lv.700이면 경지 카드(0단)가 열리고 모음 표시, 「준비 중」은 사라짐 {g7[:90]}")

        # 초월의 경지(2026-11-21): 경험치 → 단 · 체감 곡선 · 100단 상한 · 힘·레벨 문 · 모음 옮기기 · 6부 상한 처리 · 조각 상점 첫 물건
        R = await mp.evaluate(r"""(save) => { const G = window.__game, S = G.S, out = {}, T = () => S.trans, E = G.expNeed(700);
          const reset = () => { Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '칠백용사'; S.world = 10; S.level = 700; S.exp = 0; S.expBank = 0; S.quest.main = G.MAIN_Q.length + 5; S.trans.lv = 0; S.trans.exp = 0; S.trans.rGot = 0; S.trans.shard = 0; S.trans.buy = {wk:'', got:{}}; G.refreshStats(); };
          // R1: 경험치 2.5단어치 → 2단 + 반 단
          reset(); const n0 = G.realmNeed(0), n1 = G.realmNeed(1); G.gainExp(n0 + n1 + n0 * 1.02 * 0.5 * 1.02, {raw:true}); out.r1 = [S.level, T().lv, +(T().exp / G.realmNeed(2)).toFixed(2), S.expBank];
          // R2: 10단마다 조각 10, 저장 후 다시 들어와도 또 안 줌
          reset(); let need = 0; for (let i = 0; i < 10; i++) need += G.realmNeed(i); G.gainExp(need * 1.001, {raw:true}); out.r2a = [T().lv, S.trans.shard, T().rGot];
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); Object.assign(S, re); G.realmGain(1); out.r2b = [S.trans.shard, S.trans.rGot];
          for (let i = 10; i < 20; i++) need += G.realmNeed(i); reset(); G.gainExp(need * 1.001, {raw:true}); out.r2c = [T().lv, S.trans.shard];
          // R3: 체감 곡선(1단 = 700 한 레벨 × realmBase, 단마다 ×realmStep) · 힘 +0.3%/단 · 100단 +30%
          reset(); out.r3a = [+(G.realmNeed(0) / E).toFixed(3), +(G.realmNeed(99) / G.realmNeed(0)).toFixed(3)]; G.refreshStats(); const a0 = G.ST.atk, h0 = G.ST.maxHp;
          T().lv = 10; G.refreshStats(); out.r3b = [+(G.ST.atk / a0).toFixed(4), +(G.ST.maxHp / h0).toFixed(4)]; T().lv = 100; G.refreshStats(); out.r3c = +(G.ST.atk / a0).toFixed(3);
          // R4: 100단이 한도 — 넘친 경험치는 모음, 단·힘은 더 안 오름
          reset(); T().lv = 99; G.refreshStats(); G.gainExp(G.realmNeed(99) * 3, {raw:true}); out.r4 = [T().lv, T().exp, +S.expBank.toFixed(2) > 1, +(G.ST.atk / a0).toFixed(3)];
          G.gainExp(E * 2, {raw:true}); out.r4b = [T().lv, +S.expBank.toFixed(2) > 3];
          // R5: 수미산 레벨 문이 Lv.700 + n까지(Lv.715 문 = 301단계 보스)
          reset(); S.maxStage = 400; const okAt = lv => { T().lv = lv; return [G.gateLv(), G.bossGate(300).ok]; }; out.r5 = [okAt(0), okAt(14), okAt(15)]; S.level = 750; T().lv = 30; out.r5b = G.gateLv(); S.level = 700; S.world = 9; out.r5c = G.gateLv(); S.world = 10;
          // R6: 700 전에 모아 둔 모음 10 → 접속할 때 경지로(11단 · 조각 10), 모음 0 · 두 번 안 줌
          reset(); S.expBank = 10; let acc = 0, k = 0; while (acc + G.realmNeed(k) <= 10 * E){ acc += G.realmNeed(k); k++; } out.r6e = [k, 10 * Math.floor(k / 10)]; out.r6a = G.realmBankFix(); out.r6b = [T().lv, S.trans.shard, S.expBank]; out.r6c = G.realmBankFix();
          // R7: 6부 상한(700 → 800)이 오르면 경지는 멈추고(힘·문은 유지) 경험치는 레벨로, 모음은 30%
          reset(); T().lv = 30; T().exp = 5; G.refreshStats(); const aw = G.ST.atk; G.LV_CAP[10] = 800; G.gainExp(G.expNeed(700) * 1.5, {raw:true}); out.r7 = [S.level, T().lv, T().exp, G.gateLv(), +(G.ST.atk / aw).toFixed(3) > 1];
          S.level = 800; S.exp = 0; S.expBank = 0; G.gainExp(G.expNeed(800) * 2, {raw:true}); out.r7b = [T().lv, T().exp > 0, S.expBank]; S.level = 700; S.exp = 0; S.expBank = 10; out.r7c = [G.capRaiseFix(), S.level]; G.LV_CAP[10] = 700;
          // R8: 조각 상점 첫 물건 「경지 수련 단약」
          reset(); S.trans.shard = 10; S.level = 640; out.r8a = [G.buyTrans('t_realm'), S.trans.shard]; S.level = 700; const need0 = G.realmNeed(0);
          out.r8b = [G.buyTrans('t_realm'), S.trans.shard, +(T().exp / need0).toFixed(3)]; G.buyTrans('t_realm'); G.buyTrans('t_realm'); out.r8c = [G.buyTrans('t_realm'), S.trans.shard, G.transShopState(G.TRANS_SHOP.find(x => x.id === 't_realm')).why];
          S.trans.buy = {wk:'', got:{}}; T().lv = 100; out.r8d = G.buyTrans('t_realm');
          // R9: 저장 — 예전 저장(경지 칸 없음) · 이상한 값 · 옛 저장의 rGot 기본값
          const old = JSON.parse(JSON.stringify(save)); delete old.trans; const m1 = G.mergeState(old); out.r9a = [m1.trans.lv, m1.trans.exp, m1.trans.rGot];
          const bad = JSON.parse(JSON.stringify(save)); bad.trans = {lv:999, exp:-4, rGot:77, shard:1}; const m2 = G.mergeState(bad); out.r9b = [m2.trans.lv, m2.trans.exp, m2.trans.rGot];
          const mid = JSON.parse(JSON.stringify(save)); mid.trans = {lv:25, exp:3, shard:1}; const m3 = G.mergeState(mid); out.r9c = [m3.trans.lv, m3.trans.rGot];
          reset(); return out; }""", msave)
        check(R['r1'][:2] == [700, 2] and abs(R['r1'][2] - 0.5) < 0.03 and R['r1'][3] == 0, f"경지 R1: Lv.700에서 번 경험치는 모음이 아니라 경지 단으로 쌓임(2단 + 반 단, 레벨 그대로) {R['r1']}")
        check(R['r2a'] == [10, 10, 1] and R['r2b'] == [10, 1] and R['r2c'] == [20, 20], f"경지 R2: 10단마다 조각 +10, 저장해 다시 들어와도 또 안 줌, 20단에서 합 20 {R['r2a']} {R['r2b']} {R['r2c']}")
        check(abs(R['r3a'][0] - 0.68) < 1e-9 and abs(R['r3a'][1] - 7.103) < 0.01 and R['r3b'] == [1.03, 1.03] and R['r3c'] == 1.3, f"경지 R3: 1단 = Lv.700 한 레벨 몫의 0.68배, 단마다 ×1.02(100단에서 7배), 힘은 단마다 +0.3% · 100단 +30%(총량 한도) {R['r3a']} {R['r3b']} {R['r3c']}")
        check(R['r4'][0] == 100 and R['r4'][1] == 0 and R['r4'][2] and R['r4'][3] == 1.3 and R['r4b'][0] == 100 and R['r4b'][1], f"경지 R4: 100단에서 멈춤 — 넘친 경험치는 모음에, 단·힘은 더 안 오름 {R['r4']} {R['r4b']}")
        check(R['r5'] == [[700, False], [714, False], [715, True]] and R['r5b'] == 750 and R['r5c'] == 700, f"경지 R5: 단마다 수미산 레벨 문이 Lv.700 + n까지(14단은 Lv.715 문 못 넘고 15단은 넘음), 레벨이 앞서면 레벨 그대로, 다른 땅은 영향 없음 {R['r5']} {R['r5b']} {R['r5c']}")
        check(R['r6a'] == R['r6e'][0] and R['r6b'] == [R['r6e'][0], R['r6e'][1], 0] and R['r6e'][0] >= 10 and R['r6c'] == 0, f"경지 R6: 700에서 모아 둔 모음 10 → 접속할 때 100%로 경지 {R['r6e'][0]}단 · 조각 {R['r6e'][1]}으로 옮기고 모음 0, 두 번 안 줌 {R['r6a']} {R['r6b']} {R['r6c']}")
        check(R['r7'][0] == 701 and R['r7'][1] == 30 and R['r7'][2] == 5 and R['r7'][3] == 730 and R['r7'][4] and R['r7b'] == [31, True, 0] and R['r7c'] == [3, 703], f"경지 R7: 상한이 800으로 오르면 경지는 멈추고(30단·힘 유지, 문 Lv.730) 경험치는 다시 레벨로, 모아 둔 모음은 30%를 레벨로(+3), 새 만렙 800에서는 경지가 이어 쌓임 {R['r7']} {R['r7b']} {R['r7c']}")
        check(R['r8a'] == [False, 10] and R['r8b'][0] is True and R['r8b'][1] == 7 and abs(R['r8b'][2] - 0.2) < 0.001 and R['r8c'] == [False, 1, '이번 주 다 샀어요'] and R['r8d'] is False, f"조각 상점 R8: 「경지 수련 단약」 — Lv.700 전엔 안 팔고, 조각 3개로 지금 단의 20% 채움, 주 3번, 100단이면 안 팔림 {R['r8a']} {R['r8b']} {R['r8c']} {R['r8d']}")
        check(R['r9a'] == [0, 0, 0] and R['r9b'] == [100, 0, 10] and R['r9c'] == [25, 2], f"경지 R9: 예전 저장은 0단으로, 이상한 값은 100단·0·10으로 다듬어지고, 옛 저장(25단)의 받은 보상은 2번으로 채움 {R['r9a']} {R['r9b']} {R['r9c']}")
        await mp.evaluate("([q]) => { const G = window.__game, S = G.S; G.closePage(); S.world = 10; S.level = 700; S.quest.main = q; S.trans.lv = 12; S.trans.exp = G.realmNeed(12) * 0.4; S.trans.shard = 30; S.trans.buy = {wk:'', got:{}}; S.expBank = 0; G.refreshStats(); G.update(0.05); G.render(); }", [349])
        await tab(mp, 'grow'); await mp.click('#gv-trans'); await mp.wait_for_timeout(400)
        await mp.screenshot(path=str(OUT / '97d_초월의경지_12단.png'))
        gr = await mp.evaluate("() => ({txt:document.querySelector('#panel').textContent, bar:parseFloat(document.querySelector('#trBar').style.width), hud:document.querySelector('#xpnum').textContent})")
        check('12단' in gr['txt'] and '+3.6%' in gr['txt'] and 'Lv.712' in gr['txt'] and '20단에 조각 +10' in gr['txt'] and 39 < gr['bar'] < 41 and '경지 12단' in gr['hud'], f"[수련] → [초월]: 경지 12단 카드(진행 40% · 힘 +3.6% · 레벨 문 Lv.712 · 다음 보상 20단)와 HUD 「경지 12단」 {gr['bar']} {gr['hud']}")
        await mp.evaluate("() => window.__game.closePage()")
        await tab(mp, 'shop'); await mp.click('.shop-cats .chip[data-c="trans"]'); await mp.wait_for_timeout(400)
        await mp.screenshot(path=str(OUT / '97e_조각상점_경지.png'))
        sh2 = await mp.evaluate("() => ({rows:document.querySelectorAll('#panel .list .row').length, txt:document.querySelector('#panel').textContent})")
        check(sh2['rows'] == 7 and '경지 수련 단약' in sh2['txt'], f"[상점] → [조각]: Lv.700이면 첫 경지 물건(경지 수련 단약)이 7번째로(신화 조각 묶음이 앞에 낌) 보임 {sh2['rows']}")
        await mp.evaluate("() => { const G = window.__game, S = G.S; G.closePage(); S.trans.lv = 0; S.trans.exp = 0; S.trans.rGot = 0; S.trans.shard = 0; S.level = 600; G.refreshStats(); }")
        await mp.evaluate("() => window.__game.closePage()")
        await tab(mp, 'bag'); await mp.wait_for_timeout(300)
        bg = await mp.evaluate("() => document.querySelector('#bagStack') ? document.querySelector('#bagStack').textContent : ''")
        check('초월의 조각' in bg, f"[가방]에 초월의 조각 줄이 보임 {bg[-40:]}")
        # 남·여 모습 · 표정(11월 21일)
        sx = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, o = {};
          o.keep = G.cleanLook({hair:'#241c26', sex:'f'}).sex; o.bad = [G.cleanLook({sex:'x'}).sex, G.cleanLook({}).sex, G.cleanLook(null).sex, G.cleanLook({sex:'m'}).sex].map(v => v === undefined ? '없음' : v).join();
          const old = G.mergeState({v:1, name:'옛', look:{outfit:'auto', hair:'#241c26', hat:'class', skin:1}}); o.old = old.look.sex === undefined && old.look.skin === 1;
          const url = (c, sex, dir, f, face) => { const sp = G.personSprite(c, Object.assign({outfit:'auto', hair:'#241c26', hat:'class', skin:0}, sex ? {sex} : {}), 2, 2, dir, f, false, face ? {face} : null); const cv = document.createElement('canvas'); cv.width = sp.width; cv.height = sp.height; cv.getContext('2d').drawImage(sp, 0, 0); return cv.toDataURL(); };
          o.diff = {}; for (const c of G.CLASS_ORDER) o.diff[c] = [['right', 0], ['up', 0], ['down', 1]].every(([d, f]) => url(c, 'f', d, f) !== url(c, '', d, f));
          o.same = url('musa', 'm', 'right', 0) === url('musa', '', 'right', 0);   // 남 = 예전 그림 그대로
          o.faceDiff = ['fight', 'joy', 'surprise', 'sad', 'laugh'].map(e => url('musa', '', 'right', 0, e + ':0:0') !== url('musa', '', 'right', 0)); o.blink = url('musa', '', 'right', 0, 'normal:1:0') !== url('musa', '', 'right', 0);
          o.faceDiffF = url('sulsa', 'f', 'right', 0, 'laugh:0:0') !== url('sulsa', 'f', 'right', 0);
          // 시트: 직업 6 × (남 앞·여 앞·여 뒤·여 걷기) + 표정 7종(남·여)
          const Z = 3, W = 64 * Z, cv = document.createElement('canvas'); cv.width = W * 7; cv.height = W * 8; const g = cv.getContext('2d'); g.imageSmoothingEnabled = false; g.fillStyle = '#4a5a6a'; g.fillRect(0, 0, cv.width, cv.height);
          const dr = (c, sex, d, f, face, x, y) => { const sp = G.personSprite(c, Object.assign({outfit:'auto', hair:'#241c26', hat:'class', skin:0}, sex ? {sex} : {}), 2, 2, d, f, false, face ? {face} : null); g.drawImage(sp, x * W, y * W, W, W); };
          G.CLASS_ORDER.forEach((c, i) => { dr(c, '', 'right', 0, '', i, 0); dr(c, 'f', 'right', 0, '', i, 1); dr(c, 'f', 'up', 0, '', i, 2); dr(c, 'f', 'right', 1, '', i, 3); });
          ['normal:1:0', 'fight:0:0', 'surprise:0:0', 'sad:0:0', 'joy:0:0', 'laugh:0:0', 'angry:0:0'].forEach((e, i) => { dr('musa', '', 'right', 0, e, i, 4); dr('musa', 'f', 'right', 0, e, i, 5); dr('jagaek', 'f', 'right', 0, e, i, 6); dr('sulsa', 'f', 'right', 0, e, i, 7); });
          o.sheet = cv.toDataURL();
          // 용사 표정 정하기
          const h = G.hero, st = G.ST; const keep = {hp:h.hp, dead:h.dead}; h.dead = false; h.hp = st.maxHp; h.shockT = h.engT = h.cheerT = 0; h.swing = 0;
          G.setDrawMode('off'); o.f = {}; o.f.calm = G.heroFace().split(':')[0] || 'normal';
          h.engT = 1; o.f.fight = G.heroFace(); h.shockT = 0.5; o.f.hurt = G.heroFace(); h.shockT = 0; h.cheerT = 1; h.cheerBig = 0; o.f.lv = G.heroFace(); h.cheerBig = 1; o.f.boss = G.heroFace(); h.cheerT = 0; h.engT = 0;
          h.hp = st.maxHp * 0.2; o.f.low = G.heroFace(); h.hp = st.maxHp;
          G.setDrawMode('on'); h.engT = 1; o.l = {fight:G.heroFace() || '(그대로)', hurt:(h.shockT = 0.5, G.heroFace()), boss:(h.shockT = 0, h.cheerT = 1, h.cheerBig = 1, G.heroFace())}; h.cheerT = 0; h.engT = 0;
          G.setDrawMode('off'); h.hp = keep.hp; h.dead = keep.dead; return o; }""")
        (OUT / '98a-sexface-sheet.png').write_bytes(base64.b64decode(sx['sheet'].split(',')[1]))   # 윗줄부터: 남 앞 · 여 앞 · 여 뒤 · 여 걷기 · 남 표정 · 여 표정(무사·자객·술사)
        check(sx['keep'] == 'f' and sx['bad'] == '없음,없음,없음,없음' and sx['old'], f"꾸미기 값 정리: 여는 지키고 이상한 값·남·옛 저장은 남(값 없음)으로 {sx['keep']} {sx['bad']} {sx['old']}")
        check(all(sx['diff'].values()) and sx['same'], f"모든 직업에서 여자 모습은 앞·뒤·걷기가 남자와 다르게 그려지고 남자 모습은 예전 그림 그대로 {sx['diff']} {sx['same']}")
        check(all(sx['faceDiff']) and sx['blink'] and sx['faceDiffF'], f"표정 그림: 싸움·기쁨·놀람·기운 없음·웃음·깜빡임이 평소 얼굴과 다르다(여자 모습도) {sx['faceDiff']} {sx['blink']} {sx['faceDiffF']}")
        check(sx['f']['fight'].startswith('fight') and sx['f']['hurt'].startswith('surprise') and sx['f']['lv'].startswith('joy') and sx['f']['boss'].startswith('laugh') and sx['f']['low'].startswith('sad') and sx['f']['calm'] in ('normal',),
              f"용사 표정: 싸움→매서운 눈, 맞음→놀람, 레벨업→기쁨, 보스→큰 웃음, 체력 30% 밑→기운 없음 {sx['f']}")
        check(sx['l']['fight'] == '(그대로)' and sx['l']['hurt'].startswith('surprise') and sx['l']['boss'].startswith('laugh'), f"절전 그리기: 싸우는 표정은 빼고 놀람·웃음은 남는다 {sx['l']}")
        # 이야기 속 표정(11월 22일): 대사 한 줄마다 말한 사람의 얼굴만 바뀐다
        cf = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, o = {}, skip = () => { const b = document.querySelector('#cutSkip'); if (G.cut && b) b.click(); };
          o.rule = [['와하하! 해냈어요!'], ['감히 네가 나를 막느냐!'], ['그랬군요…'], ['헉! 뭐라고요?!'], ['고마워요.'], ['잘 지켜 볼게요!'], ['안녕하세요.'], ['하하!', 'sad'], ['하하!', 'normal'], ['하하!', '이상한이름']].map(a => G.cutFaceOf(a[0], a[1]) || '(없음)');
          G.quiet = false; S.cls = 'musa'; G.setDrawMode('off');
          const shots = [['palace', 'hero,houyi,kkachi', '', [['후예', '와하하! 해냈어요!'], ['나', '헉! 이럴 수가!'], ['후예', '그랬군요…'], ['까치', '고마워요!'], ['후예', '안녕하세요.'], ['후예', '네 이놈!', '', 'sad'], ['후예', '이 줄은 다른 직업 몫이에요.', 'doin'], ['후예', '이 줄은 내 직업 몫이에요…', 'musa'], ['', '해설 줄이에요!']]]];
          G.playCut(shots);
          const c = G.cut; o.n = c.lines.length; o.seen = []; o.frame = [];
          const faceNow = () => { G.renderCut(); return Object.assign({}, c.faces); };
          for (let i = 0; i < c.lines.length; i++){
            c.t = 3; c.typ = 0; c.waitShot = false;   // 인물이 다 걸어 들어온 뒤, 글자가 나오는 중
            o.seen.push([c.who, c.emo, c.speaker]); o.frame.push(faceNow());
            G.cutTap(); G.cutTap();
          }
          skip(); o.end = !G.cut;
          // 인물 그림: 사람 모양은 얼굴이 바뀌고(용사·후예), 몬스터·신 그림은 그대로
          const u = (k, f) => { const r = G.castSprite(k, 0, 'right', f); return r && r.sp ? r.sp.toDataURL() : ''; };
          o.chg = ['hero', 'houyi'].map(k => u(k, 'laugh:0:0') !== u(k, '') && u(k, 'surprise:0:0') !== u(k, 'laugh:0:0') && u(k, 'sad:0:0') !== u(k, ''));
          o.same = [u('m:fox:#b8b0a8', 'laugh:0:0') === u('m:fox:#b8b0a8', ''), u('k:4', 'sad:0:0') === u('k:4', ''), u('kkachi', 'laugh:0:0') === u('kkachi', '')];
          o.bad = G.cutCheck(0).filter(x => x.includes('표정')).length;
          // 절전 그리기: 매서운 눈·화남·입 움직임은 빠지고 기쁨·놀람·슬픔·웃음은 남는다
          G.setDrawMode('on'); G.playCut([['palace', 'hero,houyi', '', [['후예', '네 이놈!'], ['후예', '와하하!']]]]);
          const c2 = G.cut; c2.t = 3; c2.typ = 0; c2.waitShot = false; o.lite = [G.cutFaceStr(c2) || '(그대로)'];
          G.cutTap(); G.cutTap(); c2.t = 3; c2.typ = 0; c2.waitShot = false; o.lite.push(G.cutFaceStr(c2)); skip(); G.setDrawMode('off');
          return o; }""")
        w = cf['frame']; sn = cf['seen']
        check(cf['rule'] == ['laugh', 'angry', 'sad', 'surprise', 'joy', 'fight', '(없음)', 'sad', 'normal', '(없음)'], f"표정 규칙표: 웃음·화·망설임·놀람·기쁨·결의가 대사 낱말·끝 부호로 정해지고, 직접 적은 이름이 먼저, 모르는 이름은 무시 {cf['rule']}")
        check(cf['n'] == 8 and [x[1] for x in sn] == ['laugh', 'surprise', 'sad', 'joy', 'normal', 'sad', 'sad', ''] and cf['end'], f"이야기 표정: 줄마다 말한 사람의 표정이 바뀌고(다른 직업 줄은 빠지고, 직업 표시가 있는 줄도 표정이 안 깨짐), 해설 줄엔 표정이 없다 {sn}")
        check(w[0].get('houyi', '').startswith('laugh') and w[1].get('hero', '').startswith('surprise') and w[2].get('houyi', '').startswith('sad') and w[3].get('kkachi', '').startswith('joy') and w[4].get('houyi', '').startswith('normal'),
              f"말하는 인물만 표정이 바뀐다(까치는 표정이 전달돼도 펫 그림이라 그대로 — 아래 인물 그림 점검) {[w[i] for i in range(5)]}")
        check(all(not (f.get('hero') and f.get('houyi')) for f in w) and w[0].get('hero', '') == '' and w[1].get('houyi', '') == '' and w[7].get('hero', '') == '' and w[7].get('houyi', '') == '',
              f"말 안 하는 인물과 해설 줄에서는 모두 평소 얼굴이다 {w[0]} {w[1]} {w[7]}")
        check(all(cf['chg']) and all(cf['same']) and cf['bad'] == 0, f"인물 그림: 용사·후예는 웃음·놀람·슬픔이 평소와 다르고 몬스터·왕·펫 그림은 그대로 {cf['chg']} {cf['same']} {cf['bad']}")
        check(cf['lite'][0] == '(그대로)' and cf['lite'][1].startswith('laugh:0:0'), f"절전 그리기: 매서운 눈·화남은 평소 얼굴로, 웃음은 남고 입은 안 움직인다 {cf['lite']}")
        # 장면 캡처: 웃음·놀람·슬픔 컷
        for nm, who, line, tg in [('웃음', '후예', '와하하! 해냈어요!', 'laugh'), ('놀람', '나', '헉! 이럴 수가!', 'surprise'), ('슬픔', '후예', '그랬군요…', 'sad')]:
            await mp.evaluate("([who, line]) => { const G = window.__game; G.quiet = false; G.setDrawMode('off'); G.playCut([['palace', 'hero,houyi', '', [[who, line]]]]); }", [who, line])
            await mp.wait_for_timeout(1500)
            await mp.evaluate("() => { const c = window.__game.cut; if (c) { c.lineDur = 999; c.typ = c.text.length; document.querySelector('#cutText').textContent = c.text; } }")   # 줄이 넘어가지 않게 붙들어 둠
            await mp.wait_for_timeout(400)
            await mp.screenshot(path=str(OUT / f"98d-이야기표정-{nm}.png"))
            await mp.evaluate("() => { const b = document.querySelector('#cutSkip'); if (window.__game.cut && b) b.click(); }")
        await mp.wait_for_timeout(200)
        await mp.evaluate("() => { const G = window.__game; G.closePage(); G.openLookEditor(); }")
        await mp.wait_for_selector('#lk-sexrow')
        await mp.click('#lk-sexrow [data-sex="f"]'); await mp.wait_for_timeout(250)
        await mp.screenshot(path=str(OUT / '98b-꾸미기-여자.png'))
        ed = await mp.evaluate("() => ({f:document.querySelector('#lk-sexrow [data-sex=\"f\"]').getAttribute('aria-pressed'), m:document.querySelector('#lk-sexrow [data-sex=\"m\"]').getAttribute('aria-pressed'), before:window.__game.S.look.sex || ''})")
        await mp.click('#modal-btn-1'); await mp.wait_for_timeout(300)
        sv = await mp.evaluate("() => window.__game.S.look.sex || ''")
        check(ed['f'] == 'true' and ed['m'] == 'false' and ed['before'] == '' and sv == 'f', f"[꾸미기] 모습 단추: 여를 누르면 저장 뒤 용사가 여자 모습이 된다 {ed} {sv}")
        await mp.evaluate("() => { const G = window.__game; G.update(0.05); G.hero.engT = 2; }")
        await mp.wait_for_timeout(700)
        await mp.screenshot(path=str(OUT / '98c-여자용사-싸움.png'))
        await mp.evaluate("() => { const G = window.__game; G.hero.cheerT = 3; G.hero.cheerBig = 1; }")
        await mp.wait_for_timeout(300)
        await mp.screenshot(path=str(OUT / '98d-여자용사-승리.png'))
        await mp.evaluate("() => { const G = window.__game; delete G.S.look.sex; G.hero.cheerT = 0; }")
        await mp.evaluate("() => window.__game.closePage()")
        # 11월 21일: 천공의 탑 501~600층 · 초월 레이드
        await mp.evaluate(LOADM, msave)
        tw = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, T = G.TOWER; G.quiet = true; G.noFork = true; G.closePage();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          S.world = 10; S.quest.main = G.MAIN_Q.length + 1; S.level = 600; S.tower.best = 500; S.tower.day = ''; S.tower.n = 0; S.inv.potion = 9999;
          out.cap = [G.towerCap(), T.max, T.top];
          S.level = 599; out.capLow = G.towerCap(); S.level = 600; S.tower.best = 499; out.cap499 = G.towerCap(); S.tower.best = 500;
          out.need = [500, 501, 509, 510, 519, 520, 591, 599, 600].map(f => G.towerLvNeed(f));
          out.ws = [500, 501, 550, 600].map(f => G.towerWS(f)); let mono = true, pv = 0; for (let f = 489; f <= 600; f++){ const st = G.towerWS(f)[1]; if (st < pv) mono = false; pv = st; } out.mono = mono;
          let nm = true; for (let f = 501; f <= 600; f++){ const B = G.towerBoss(f); if (!B.name || !B.type) nm = false; } out.names = nm;
          out.rw = [505, 510, 550, 600].map(f => G.towerRewardText(f).join('|'));
          out.sh = [501, 509, 510, 540, 550, 600].map(f => G.towerShard(f));
          // 레벨 문: Lv.600은 510층(Lv.610)을 못 시작, 610이면 시작
          S.tower.best = 509; S.tower.n = 0; out.gate600 = G.startTower(); out.ask600 = G.towerAsk(); S.level = 610; out.gate610 = G.startTower(); out.gateInfo = G.raid ? [G.raid.info.f, G.raid.info.gate, G.raid.info.wipe, isFinite(G.raid.boss.maxHp) && G.raid.boss.maxHp > 0] : null;
          const s0 = S.trans.shard, g0 = S.gems; if (G.raid){ G.raid.boss.hp = 1; run(8, () => !G.raid); } out.b510 = S.tower.best; out.sh510 = S.trans.shard - s0; out.gem510 = S.gems > g0;
          S.level = 700; S.tower.best = 504; S.tower.n = 0; const s1 = S.trans.shard; out.start505 = G.startTower(); if (G.raid){ G.raid.boss.hp = 1; run(8, () => !G.raid); } out.b505 = [S.tower.best, S.trans.shard - s1];
          S.tower.best = 549; S.tower.n = 0; const s2 = S.trans.shard; G.startTower(); if (G.raid){ G.raid.boss.hp = 1; run(8, () => !G.raid); } out.b550 = [S.tower.best, S.trans.shard - s2, !!S.av.own.w_skystair];
          S.tower.best = 599; S.tower.n = 0; const s3 = S.trans.shard; G.startTower(); if (G.raid){ G.raid.boss.hp = 1; run(8, () => !G.raid); } out.b600 = [S.tower.best, S.trans.shard - s3]; G.titleCheck(); out.title = !!S.title.own.skygate; out.cap600 = [G.towerCap(), G.startTower(), G.towerAsk()];
          S.tower.best = 539; S.tower.n = 0; G.startTower(); const hp0 = G.raid.boss.maxHp; G.raid.boss.hp = G.raid.boss.maxHp = 1e300; G.raid.time = 0; run(8, () => !G.raid); out.lose = [S.tower.best, G.towerLeft()]; S.tower.n = 0;
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.tower.best, !!re.av.own.w_skystair, !!re.title.own.skygate];
          const big = JSON.parse(JSON.stringify(S)); big.tower.best = 9999; out.clamp = G.mergeState(big).tower.best;
          out.mx = [G.towerMaxOf(540), G.towerMaxOf(500), G.towerMaxOf(120)];
          const cv = document.createElement('canvas'); cv.width = 480; cv.height = 640; for (const b of [500, 520, 560, 600]){ S.tower.best = b; G.drawTowerArt(cv, b); } out.art = true;
          return out; }""")
        check(tw['cap'] == [600, 500, 600] and tw['capLow'] == 500 and tw['cap499'] == 500, f"탑 501~600: Lv.600이고 500층을 오르면 끝 층이 600, 아니면 500 {tw['cap']} {tw['capLow']} {tw['cap499']}")
        check(tw['need'] == [0, 600, 600, 610, 610, 620, 690, 690, 700], f"탑 레벨 문: 501~509층 Lv.600 · 510층 Lv.610 · 520층 Lv.620 … 600층 Lv.700 {tw['need']}")
        check(tw['ws'][0] == [10, 94] and tw['ws'][1] == [10, 100] and tw['ws'][3][0] == 10 and tw['mono'] and tw['names'], f"탑 501~600층: 수미산 100단계부터 이어지고 층마다 세기가 오르며 보스 이름·모양이 있다 {tw['ws']} {tw['mono']} {tw['names']}")
        check('초월의 조각 4' in tw['rw'][1] and '초월의 조각' not in tw['rw'][0] and '초월의 조각 8' in tw['rw'][2] and '하늘 문을 연 자' in tw['rw'][3] and '구름 계단 날개' in tw['rw'][2], f"탑 보상 글: 10층 문지기마다 조각 4, 550·600층은 8 + 날개·별호 {tw['rw']}")
        check(tw['sh'] == [0, 0, 4, 4, 8, 8], f"탑 조각 값 {tw['sh']}")
        check(tw['gate600'] is False and tw['ask600'] is False and tw['gate610'] is True and tw['gateInfo'] and tw['gateInfo'][:3] == [510, True, True] and tw['gateInfo'][3], f"탑 레벨 문: Lv.600은 510층 못 시작, Lv.610은 시작(문지기·전멸기) {tw['gate600']} {tw['ask600']} {tw['gate610']} {tw['gateInfo']}")
        check(tw['b510'] == 510 and tw['sh510'] == 4 and tw['gem510'], f"510층 처음 돌파: 초월의 조각 +4와 보석 {tw['b510']} {tw['sh510']}")
        check(tw['start505'] is True and tw['b505'] == [505, 0], f"505층(문지기 아님): 돌파해도 조각 없음 {tw['b505']}")
        check(tw['b550'] == [550, 8, True] and tw['b600'] == [600, 8] and tw['title'], f"550층 날개 + 조각 8, 600층 별호 「하늘 문을 연 자」 + 조각 8 {tw['b550']} {tw['b600']} {tw['title']}")
        check(tw['cap600'] == [600, False, False], f"600층을 모두 오르면 더 도전 못 함 {tw['cap600']}")
        check(tw['lose'] == [539, 4], f"탑 539층에서 지면 층은 그대로, 오늘 도전 횟수 하나 씀 {tw['lose']}")
        check(tw['re'] == [539, True, True] and tw['clamp'] == 600 and tw['mx'] == [600, 500, 500] and tw['art'], f"탑 저장 호환: 층 600까지 보존·그 위는 600으로, 그림 {tw['re']} {tw['clamp']} {tw['mx']}")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.level = 650; S.tower.best = 518; S.tower.n = 0; G.closePage(); G.buildTab('tower'); G.update(0.05); }")
        await mp.wait_for_timeout(400)
        tu = await mp.evaluate("() => document.querySelector('#twSide') ? document.querySelector('#twSide').textContent : ''")
        check('519층' in tu and '/ 600층' in tu and '초월의 조각 4' in tu, f"[천공의 탑] 화면: 519~523층 목록과 520층 문지기 조각 보상, 끝 층 600 {tu[:120]}")
        await mp.screenshot(path=str(OUT / '98a_탑501_650.png'))
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.level = 605; S.tower.best = 509; S.tower.n = 0; G.buildTab('tower'); G.update(0.05); }")
        await mp.wait_for_timeout(300)
        tu2 = await mp.evaluate("() => ({txt:document.querySelector('#twSide').textContent, dis:document.querySelector('[data-tw-go]').disabled})")
        check(tu2['dis'] and '510층은 Lv.610부터' in tu2['txt'], f"[천공의 탑] 화면: 레벨이 모자라면 「510층은 Lv.610부터」 단추가 꺼짐 {tu2['txt'][:100]}")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.level = 700; S.tower.best = 566; S.tower.n = 0; G.buildTab('tower'); G.update(0.05); }")
        await mp.wait_for_timeout(300)
        await mp.screenshot(path=str(OUT / '98b_탑566_700.png'))
        await mp.evaluate("() => window.__game.closePage()")
        await mp.evaluate(LOADM, msave)
        tr = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, R = G.TRANS_RAIDS; G.quiet = true; G.noFork = true; G.closePage();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          S.world = 10; S.quest.main = G.MAIN_Q.length + 1; S.inv.potion = 9999; S.trans.shard = 0; S.trans.rd = {wk:'', n:0, tot:{}};
          out.lvs = R.map(r => r.lv); out.names = R.map(r => !!r.name && !!r.boss);
          const op = lv => { S.level = lv; return R.map((_, k) => G.transRaidOpen(k) ? 1 : 0).join(''); };
          out.open = [op(619), op(620), op(639), op(640), op(660), op(680), op(700)];
          S.quest.main = 340; out.openStory = op(700); S.quest.main = G.MAIN_Q.length + 1;
          const recs = R.map((_, k) => G.transRec(k)); out.recUp = recs.every((v, k) => isFinite(v) && v > 0 && (k === 0 || v >= recs[k - 1])); out.recs = recs.map(v => +Math.log10(v).toFixed(2));
          const bases = R.map((_, k) => G.transBase(k)); out.baseOk = bases.every(b => b.every(v => isFinite(v) && v > 0));
          { const c0 = S.cls; S.cls = 'musa'; out.fit = R.map((r, k) => { const f = r.fit, b1 = G.transBase(k); r.fit = [0, 0]; const b0 = G.transBase(k); r.fit = f; return [Array.isArray(f) && f.length === 2, +Math.log10(b1[0] / b0[0]).toFixed(4), +Math.log10(b1[1] / b0[1]).toFixed(4), b1[2] === b0[2], f]; }); S.cls = c0; }   // 11-21 보정: 보스 체력·한 방만 옮기고 권장 전투력은 그대로
          const cl = {}; for (const c of ['musa', 'jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek', 'zzz']){ const c0 = S.cls; S.cls = c; cl[c] = G.transBase(2).every(v => isFinite(v) && v > 0); S.cls = c0; } out.cls = cl;
          S.level = 620; const I = G.transInfo(0); out.info = [I.jin, I.tr, I.key, I.label, I.bossName, I.jw, I.ji];
          const sh0 = S.trans.shard, gm0 = S.gems; out.st0 = G.startTrans(0); out.stInfo = G.raid ? [G.raid.info.tr, G.raid.info.jin, isFinite(G.raid.boss.maxHp) && G.raid.boss.maxHp > 0, G.raid.limit] : null;
          out.st1 = G.startTrans(1);   // 싸우는 중이라 못 시작(레벨도 모자람)
          G.raid.boss.hp = 1; run(10, () => !G.raid); out.w1 = [S.trans.shard - sh0, S.trans.rd.n, S.trans.rd.tot[0], S.gems > gm0];
          out.st0b = G.startTrans(0); G.raid.boss.hp = 1; run(10, () => !G.raid); out.w2 = [S.trans.shard - sh0, S.trans.rd.n];
          out.st0c = G.startTrans(0); G.raid.boss.hp = 1; run(10, () => !G.raid); out.w3 = [S.trans.shard - sh0, S.trans.rd.n, G.transRdLeft()];
          out.st0d = G.startTrans(0); G.addTime(8 * 86400000); G.transRdCheck(); out.wk = [S.trans.rd.n, G.transRdLeft(), S.trans.rd.tot[0]];
          S.level = 640; out.st1b = G.startTrans(1); const s1 = S.trans.shard; G.raid.boss.hp = G.raid.boss.maxHp = 1e300; G.raid.time = 0; run(10, () => !G.raid); out.lose = [S.trans.shard - s1, S.trans.rd.n, S.trans.rd.tot[1] || 0];
          out.st1c = G.startTrans(1); const s2 = S.trans.shard; G.raid.boss.hp = 1; run(10, () => !G.raid); out.f1 = S.trans.shard - s2;
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.trans.rd.wk === S.trans.rd.wk, re.trans.rd.n, JSON.stringify(re.trans.rd.tot)];
          const bad = JSON.parse(JSON.stringify(S)); bad.trans.rd = {wk:5, n:99, tot:{0:'x', 1:-4, 2:7, 9:3}}; const mb = G.mergeState(bad); out.bad = [mb.trans.rd.wk, mb.trans.rd.n, JSON.stringify(mb.trans.rd.tot)];
          const old = JSON.parse(JSON.stringify(S)); delete old.trans; const mo = G.mergeState(old); out.old = [mo.trans.rd.n, JSON.stringify(mo.trans.rd.tot)];
          return out; }""")
        check(tr['lvs'] == [620, 640, 660, 680, 700] and all(tr['names']), f"초월 레이드: 다섯 곳이 Lv.620·640·660·680·700에 열리고 이름이 있다 {tr['lvs']}")
        check(tr['open'] == ['00000', '10000', '10000', '11000', '11100', '11110', '11111'] and tr['openStory'] == '00000', f"초월 레이드 열림: 레벨마다 한 곳씩, 수미산 이야기를 안 마쳤으면 안 열림 {tr['open']} {tr['openStory']}")
        check(tr['recUp'] and tr['baseOk'] and all(tr['cls'].values()), f"초월 레이드 세기: 권장 전투력이 뒤로 갈수록 세지고 모든 직업(모르는 직업 포함)이 유한한 값 {tr['recs']} {tr['cls']}")
        check(all(f[0] and abs(f[1] - f[4][0]) < 1e-3 and abs(f[2] - f[4][1]) < 1e-3 and f[3] for f in tr['fit']) and [f[4] for f in tr['fit']] == [[0.055, 0], [0.035, 0.1], [-0.025, 0.1], [-0.015, 0.15], [-0.025, 0.15]], f"초월 레이드 보정(11-21): 곳마다 보스 체력·한 방만 정한 만큼(log10) 옮기고 권장 전투력은 그대로 {tr['fit']}")
        check(tr['info'][:2] == [True, True] and tr['info'][2] == 't0' and tr['info'][3] == '초월 · 열한 번째 머리' and tr['info'][4] == '초월한 라바나', f"초월 레이드 정보: 진 레이드 싸움 규칙(jin)을 쓰고 이름이 다른 모습 {tr['info']}")
        check(tr['st0'] is True and tr['stInfo'] and tr['stInfo'][:3] == [True, True, True] and tr['stInfo'][3] == 90 and tr['st1'] is False, f"초월 레이드 시작: 제한 90초, 싸우는 중엔 다른 곳 못 시작 {tr['stInfo']} {tr['st1']}")
        check(tr['w1'] == [13, 1, 1, True], f"초월 레이드 첫 승리: 조각 3 + 처음 이긴 보상 10, 보석 {tr['w1']}")
        check(tr['w2'] == [16, 2] and tr['w3'] == [19, 3, 0] and tr['st0d'] is False, f"초월 레이드: 이긴 뒤엔 조각 3씩, 주 3번을 다 하면 더 못 함 {tr['w2']} {tr['w3']} {tr['st0d']}")
        check(tr['wk'] == [0, 3, 3], f"초월 레이드: 다음 주엔 횟수가 다시 3번, 이긴 기록은 그대로 {tr['wk']}")
        check(tr['st1b'] is True and tr['lose'] == [0, 0, 0] and tr['st1c'] is True and tr['f1'] == 14, f"초월 레이드 패배: 져도 주 횟수·조각·기록 그대로, 두 번째 곳 첫 승리는 4 + 10 {tr['lose']} {tr['f1']}")
        check(tr['re'][1:] == [1, '{"0":3,"1":1}'] and tr['bad'][0] == '' and tr['bad'][1] == 3 and tr['bad'][2] == '{"2":7}' and tr['old'] == [0, '{}'], f"초월 저장 호환: 보존·이상한 값 다듬기·예전 저장 기본값 {tr['re']} {tr['bad']} {tr['old']}")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.world = 10; S.quest.main = G.MAIN_Q.length + 1; S.level = 660; S.trans.rd = {wk:G.weekKey(), n:1, tot:{0:3, 1:1}}; G.closePage(); G.buildTab('raid'); G.update(0.05); }")
        await mp.wait_for_timeout(500)
        ru = await mp.evaluate("""() => ({sec:!!document.querySelector('#trLeft'), head:document.querySelector('#trLeft') ? document.querySelector('#trLeft').textContent : '', btn:[...document.querySelectorAll('[data-trk]')].map(b => b.textContent + (b.disabled ? '(꺼짐)' : '')), cards:document.querySelectorAll('#trr-0,#trr-1,#trr-2,#trr-3,#trr-4').length})""")
        check(ru['sec'] and ru['cards'] == 5 and ru['btn'][:3] == ['초월 입장'] * 3 and '열려요' in ru['btn'][3] and '열려요' in ru['btn'][4] and '2번 남음' in ru['head'], f"[레이드] 화면: 초월 레이드 다섯 칸, Lv.660이면 셋이 입장 가능·둘은 잠김, 이번 주 2번 남음 {ru}")
        # (11-22) 초월 레이드 목록: 열린 곳 중 보상 좋은 3곳만 보이고 나머지는 「다른 레이드 n개 보기」 안에(첫 승리 보상이 남은 곳이 먼저)
        tl = await mp.evaluate("""() => { const sec = document.querySelector('#trLeft').closest('[data-psec]'), vis = [...sec.querySelectorAll('.rcard')].filter(c => !c.closest('details.rfold')).map(c => c.id), fd = sec.querySelector('details.rfold');
          return {vis, fold: fd ? [...fd.querySelectorAll('.rcard')].map(c => c.id) : [], sum: fd ? fd.querySelector('summary').textContent : '', open: !!(fd && fd.open)}; }""")
        check(tl['vis'] == ['trr-2', 'trr-1', 'trr-0'] and tl['fold'] == ['trr-4', 'trr-3'] and '2개' in tl['sum'] and not tl['open'], f"[레이드] 초월 목록: 열린 3곳(첫 승리 남은 곳 먼저)만 보이고 잠긴 2곳은 접힘 {tl}")
        await mp.evaluate("() => document.querySelector('#trLeft').closest('[data-psec]').querySelector('details.rfold').open = true")
        await mp.wait_for_timeout(200)
        await mp.evaluate("() => document.querySelector('#trLeft').closest('[data-psec]').scrollIntoView()")
        await mp.screenshot(path=str(OUT / '98b_초월레이드_접힌목록.png'))
        await mp.evaluate("() => { document.querySelector('#trLeft').closest('[data-psec]').querySelector('details.rfold').open = false; }")
        # ===== (11-26) 경지 시험 · 끝없는 시험 =====
        await mp.evaluate(LOADM, msave)
        rt = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, T = G.REALM_TRIALS; G.quiet = true; G.noFork = true; G.closePage();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          const win = (go) => { const ok = go(); if (!G.raid) return ok; G.raid.boss.hp = 1; run(10, () => !G.raid); return ok; };
          const lose = (go) => { const ok = go(); if (!G.raid) return ok; G.raid.boss.hp = G.raid.boss.maxHp = 1e300; G.raid.time = 0; run(10, () => !G.raid); return ok; };
          S.world = 10; S.quest.main = G.MAIN_Q.length + 1; S.level = 700; S.inv.potion = 9999; S.inv.elixir = 9999; S.trans = JSON.parse(JSON.stringify(G.defaultState().trans)); S.cls = 'musa';
          out.n = T.length; out.dans = T.map(t => t.dan);
          // R1 열림 조건
          const op = lv => { S.trans.lv = lv; return T.map((_, k) => G.trialOpen(k) ? 1 : 0).join(''); };
          out.open = [op(0), op(9), op(10), op(19), op(20), op(55), op(99), op(100)];
          S.world = 9; S.trans.lv = 100; out.openOtherWorld = T.map((_, k) => G.trialOpen(k) ? 1 : 0).join(''); S.world = 10;
          // 보스·세기
          out.rec = T.map((_, k) => G.trialRec(k)); out.base = T.map((_, k) => G.trialBase(k).every(v => isFinite(v) && v > 0));
          { const cl = {}; for (const c of ['musa', 'jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek', 'gwon', 'zzz']){ const c0 = S.cls; S.cls = c; cl[c] = T.every((_, k) => G.trialBase(k).every(v => isFinite(v) && v > 0)) && G.exBase(7).every(v => isFinite(v) && v > 0); S.cls = c0; } out.cls = cl; }
          out.exUp = [1, 2, 5, 10, 30].map(n => G.exBase(n)); out.exMono = out.exUp.every((b, i) => i === 0 || (b[0] > out.exUp[i - 1][0] && b[1] > out.exUp[i - 1][1] && b[2] > out.exUp[i - 1][2]));
          const I = G.trialInfo(2); out.info = [I.jin, I.rt, I.tr || false, I.key, I.label, I.bossName];
          // R2 100단 용사: 열렸지만 보상은 아직 안 받음
          S.trans.lv = 100; out.noRw = [S.trans.shard, JSON.stringify(S.trans.tr.tot), S.trans.tr.best, Object.keys(S.title.own).filter(k => /^rt|^ex/.test(k)).length, !!S.av.own.x_gyeongji, G.exOpen()];
          out.exLocked = [G.exOpen(), G.startEx()];
          // R3 첫 승리 보상 한 번 · 다시 이겨도 없음 · R4 지면 그대로
          let sh = S.trans.shard, gm = S.gems; const gmul = G.gemMul();
          out.st = win(() => G.startTrial(0)); out.w1 = [S.trans.shard - sh, S.gems - gm === Math.round(G.trialGems(0) * gmul), S.trans.tr.tot[0], S.trans.tr.best];
          sh = S.trans.shard; gm = S.gems; out.st2 = win(() => G.startTrial(0)); out.w2 = [S.trans.shard - sh, S.gems - gm, S.trans.tr.tot[0]];
          sh = S.trans.shard; gm = S.gems; const lv0 = S.trans.lv, tot0 = JSON.stringify(S.trans.tr.tot); out.st3 = lose(() => G.startTrial(1)); out.l1 = [S.trans.shard - sh, S.gems - gm, S.trans.lv - lv0, JSON.stringify(S.trans.tr.tot) === tot0];
          out.lowOpen = (() => { S.trans.lv = 15; const a = G.startTrial(1); S.trans.lv = 100; return a; })();   // 경지 15단: 시험 2(20단)는 못 연다
          // 시험 3 별호 · 모음 효과 · 5 · 10
          const col0 = G.titleCol(), av0 = G.avColPct(); S.trans.tr.tot[0] = 0;
          const first = []; for (let k = 0; k < 10; k++){ sh = S.trans.shard; gm = S.gems; win(() => G.startTrial(k)); first.push([S.trans.shard - sh, S.gems - gm === Math.round(G.trialGems(k) * gmul)]); }
          out.first = first; out.shardSum = first.reduce((t, x) => t + x[0], 0); out.gemOk = first.every(x => x[1]);
          out.titles = ['rt3', 'rt5', 'rt10'].map(k => !!S.title.own[k]); out.noTitle = ['rt3'].map(k => !!S.title.own[k]);
          out.col = [col0, G.titleCol(), av0, G.avColPct(), !!S.av.own.x_gyeongji, G.titleEffText(G.TT ? G.TT.rt3 : {eff:{}})];
          out.best = S.trans.tr.best; out.exOpen = G.exOpen();
          // 다시 이겨도 별호·보상 그대로
          sh = S.trans.shard; win(() => G.startTrial(9)); out.again = S.trans.shard - sh;
          // R5 끝없는 시험: 하루 5번, 지면 1번, 이기면 안 씀, 다음 날 다시 5번
          S.trans.ex = {best:0, day:'', n:0, extra:0}; out.left0 = G.exLeft();
          sh = S.trans.shard; gm = S.gems; out.e1 = win(() => G.startEx()); out.e1r = [S.trans.shard - sh, S.gems - gm === Math.round((G.REALM_EX.gems + G.REALM_EX.gemsK) * gmul), S.trans.ex.best, G.exLeft(), G.raid ? 1 : 0];
          out.exInfo = (() => { const i = G.exInfo(5); return [i.ex, i.rt, i.en, i.label, i.rec === G.exRec(5)]; })();
          S.trans.ex.best = 4; sh = S.trans.shard; win(() => G.startEx()); out.e5 = [S.trans.shard - sh, S.trans.ex.best];
          S.trans.ex.best = 9; win(() => G.startEx()); out.e10 = [S.trans.ex.best, !!S.title.own.ex10];
          const b0 = S.trans.ex.best; out.fails = []; for (let i = 0; i < 5; i++){ lose(() => G.startEx()); out.fails.push([G.exLeft(), S.trans.ex.best === b0]); }
          out.after5 = [G.exLeft(), G.startEx()];
          G.addTime(86400000 * 1.2); G.exCheck(); out.nextDay = [G.exLeft(), S.trans.ex.n];
          lose(() => G.startEx()); out.nextLose = G.exLeft();
          // R6 상점
          const sp = id => G.TRANS_SHOP.find(x => x.id === id);
          S.trans.tr.tot[9] = 0; S.av.own = {}; out.shopLocked = [sp('t_ex').open(), sp('t_hue').open(), sp('t_myth').open()];
          S.trans.tr.tot[9] = 1; S.trans.shard = 100; S.trans.buy = {wk:G.weekKey(), got:{}};
          out.shopOpen = [sp('t_ex').open(), sp('t_myth').open(), sp('t_hue').open()];
          S.trans.ex.n = 0; const ex0 = G.exLeft(); const ok = []; for (let i = 0; i < 4; i++) ok.push(G.buyTrans('t_ex')); out.buyEx = [ok, G.exLeft() - ex0, S.trans.shard, S.trans.ex.extra];
          { const ms = S.mythShard || 0; S.trans.shard = 100; const o2 = []; for (let i = 0; i < 6; i++) o2.push(G.buyTrans('t_myth')); out.buyMyth = [o2.filter(Boolean).length, (S.mythShard || 0) - ms, S.trans.shard]; }
          S.av.own.x_gyeongji = true; out.hueOpen = sp('t_hue').open(); S.trans.shard = 100; out.buyHue = [G.buyTrans('t_hue'), S.trans.tr.hue, G.buyTrans('t_hue'), S.trans.shard];
          // 소진: 도전권으로 늘린 횟수 → 지면 extra부터가 아니라 기본 횟수부터 쓴다
          S.trans.ex = {best:20, day:G.exCheck() || '', n:0, extra:2}; G.exCheck(); out.extraUse = (() => { const a = G.exLeft(); for (let i = 0; i < 5; i++) lose(() => G.startEx()); const b = [G.exLeft(), S.trans.ex.n, S.trans.ex.extra]; lose(() => G.startEx()); return [a, b, G.exLeft(), S.trans.ex.extra]; })();
          // R7 저장 호환
          S.trans.tr = {best:3, hue:1, tot:{0:2, 4:1, 9:1}}; S.trans.ex = {best:12, day:'2026-11-26', n:3, extra:4};
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.trans.tr.best, JSON.stringify(re.trans.tr.tot), re.trans.tr.hue, re.trans.ex.best, re.trans.ex.n, re.trans.ex.extra, re.trans.ex.day];
          const bad = JSON.parse(JSON.stringify(S)); bad.trans.tr = {best:999, hue:99, tot:{0:'x', 1:-4, 2:7, 12:3, 9:1}}; bad.trans.ex = {best:'abc', day:5, n:99, extra:999}; const mb = G.mergeState(bad);
          out.bad = [mb.trans.tr.best, JSON.stringify(mb.trans.tr.tot), mb.trans.tr.hue, mb.trans.ex.best, mb.trans.ex.day, mb.trans.ex.n, mb.trans.ex.extra];
          const bad2 = JSON.parse(JSON.stringify(S)); bad2.trans.tr = {best:999, hue:0, tot:{9:1}}; bad2.trans.ex = {best:99999, day:'', n:0, extra:0}; out.cap = G.mergeState(bad2).trans.ex.best;
          const no10 = JSON.parse(JSON.stringify(S)); no10.trans.tr.tot = {0:1}; out.exNo10 = G.mergeState(no10).trans.ex.best;   // 시험 10을 안 깼는데 끝없는 시험 기록이 있으면 지움
          const old = JSON.parse(JSON.stringify(S)); delete old.trans.tr; delete old.trans.ex; const mo = G.mergeState(old); out.old = [mo.trans.tr.best, JSON.stringify(mo.trans.tr.tot), mo.trans.ex.best, mo.trans.ex.n, mo.trans.ex.extra];
          const old2 = JSON.parse(JSON.stringify(S)); delete old2.trans; const mo2 = G.mergeState(old2); out.old2 = [mo2.trans.tr.best, mo2.trans.ex.best, mo2.trans.shard];
          out.ver = G.SAVE_BUILD_;
          return out; }""")
        check(rt['n'] == 10 and rt['dans'] == [10, 20, 30, 40, 50, 60, 70, 80, 90, 100], f"경지 시험: 10곳, 경지 10단마다 한 곳씩 {rt['dans']}")
        check(rt['open'] == ['0000000000', '0000000000', '1000000000', '1000000000', '1100000000', '1111100000', '1111111110', '1111111111'] and rt['openOtherWorld'] == '0000000000', f"경지 시험 열림(R1): 9단은 잠김·10단에 시험 1·20단에 시험 2…·수미산 밖에서는 안 열림 {rt['open']} {rt['openOtherWorld']}")
        check(all(rt['base']) and all(rt['cls'].values()) and all(rt['rec'][i] <= rt['rec'][i + 1] * 1.0001 for i in range(9)) and rt['exMono'], f"경지 시험 세기: 모든 직업(모르는 직업 포함)이 유한한 값, 권장 전투력이 뒤로 갈수록 같거나 세짐, 끝없는 시험은 계단마다 세짐 {rt['cls']}")
        check(rt['info'][:3] == [True, True, False] and rt['info'][3] == 'rt2' and rt['info'][4] == '경지 시험 · 여울목', f"경지 시험 정보: 진 레이드 싸움 규칙을 쓰고(jin) 이름이 새로 붙음 {rt['info']}")
        check(rt['noRw'] == [0, '{}', 0, 0, False, False] and rt['exLocked'] == [False, False], f"경지 100단 예전 저장(R2): 시험 10곳이 다 열렸지만 보상·별호·치장·끝없는 시험은 아직 {rt['noRw']} {rt['exLocked']}")
        check(rt['st'] is True and rt['w1'] == [12, True, 1, 1], f"경지 시험 첫 승리(R3): 초월의 조각 10+2k(시험 1=12), 보석 4,000+1,000k, 통과 1번 {rt['w1']}")
        check(rt['st2'] is True and rt['w2'] == [0, 0, 2], f"경지 시험 다시 겨루기: 보상 없음, 통과 횟수만 늘고 횟수 제한 없음 {rt['w2']}")
        check(rt['st3'] is True and rt['l1'] == [0, 0, 0, True] and rt['lowOpen'] is False, f"경지 시험 패배(R4): 져도 조각·보석·경지·기록이 그대로, 경지가 모자라면 못 엶 {rt['l1']} {rt['lowOpen']}")
        check([x[0] for x in rt['first']] == [12, 14, 16, 18, 20, 22, 24, 26, 28, 30] and rt['shardSum'] == 210 and rt['gemOk'], f"경지 시험 보상 합계: 조각 12·14·…·30 = 210(설계 표), 보석 공식 맞음 {rt['first']} {rt['shardSum']}")
        check(rt['titles'] == [True, True, True] and rt['best'] == 10 and rt['exOpen'] is True and rt['again'] == 0, f"경지 시험 별호: 시험 3·5·10 통과로 별호 3개, 시험 10을 깨면 끝없는 시험이 열림, 다시 깨도 보상 없음 {rt['titles']} {rt['best']}")
        check(rt['col'][0] == rt['col'][1] and rt['col'][2] == rt['col'][3] and rt['col'][4] is True and rt['col'][5] == '겉모습만', f"경지 시험 별호·치장 「경지의 빛」은 겉모습만: 별호·아바타 모음 효과(힘)가 안 늘어남 {rt['col']}")
        check(rt['left0'] == 5 and rt['e1'] is True and rt['e1r'][0] == 3 and rt['e1r'][1] and rt['e1r'][2] == 1 and rt['e1r'][3] == 5 and rt['e1r'][4] == 0, f"끝없는 시험(R5): 하루 5번, 첫 계단을 이기면 조각 3·보석 2,200·도전 횟수 안 씀 {rt['left0']} {rt['e1r']}")
        check(rt['e5'] == [13, 5] and rt['e10'] == [10, True] and rt['exInfo'][:3] == [True, True, 5], f"끝없는 시험 보상: 5계단마다 조각 +10(5계단=13), 10계단에 별호 {rt['e5']} {rt['e10']} {rt['exInfo']}")
        check(rt['fails'] == [[4, True], [3, True], [2, True], [1, True], [0, True]] and rt['after5'] == [0, False], f"끝없는 시험: 지면 하루 횟수 1번씩 줄고 5번을 다 지면 더 못 함, 계단은 그대로 {rt['fails']} {rt['after5']}")
        check(rt['nextDay'] == [5, 0] and rt['nextLose'] == 4, f"끝없는 시험: 다음 날엔 다시 5번 {rt['nextDay']} {rt['nextLose']}")
        check(rt['shopLocked'] == [False, False, True] and rt['shopOpen'] == [True, True, False], f"조각 상점(R6): 도전권은 끝없는 시험이 열린 뒤·색 바꾸기는 치장을 얻은 뒤·신화 조각 묶음은 경지가 열리면 {rt['shopLocked']} {rt['shopOpen']}")
        check(rt['buyEx'][0] == [True, True, True, False] and rt['buyEx'][1] == 3 and rt['buyEx'][2] == 85, f"조각 상점: 도전권 5조각, 주 3번까지, 산 만큼 도전 횟수가 늘어요 {rt['buyEx']}")
        check(rt['buyMyth'] == [5, 15, 80] and rt['hueOpen'] is True and rt['buyHue'][0] is True and rt['buyHue'][1] == 1 and rt['buyHue'][2] is False and rt['buyHue'][3] == 70, f"조각 상점: 신화 조각 묶음 4조각→3개(주 5번), 색 바꾸기 30조각 주 1번 {rt['buyMyth']} {rt['buyHue']}")
        check(rt['extraUse'][0] == 7 and rt['extraUse'][1] == [2, 5, 2] and rt['extraUse'][2] == 1 and rt['extraUse'][3] == 1, f"끝없는 시험 도전권: 기본 5번을 먼저 쓰고 그다음 도전권을 씀 {rt['extraUse']}")
        check(rt['re'] == [10, '{"0":2,"4":1,"9":1}', 1, 12, 3, 4, '2026-11-26'], f"경지 시험 저장(R7): 그대로 보존(best는 이긴 기록에서 다시 셈) {rt['re']}")
        check(rt['bad'][0] == 10 and rt['bad'][1] == '{"2":7,"9":1}' and rt['bad'][2] == 4 and rt['bad'][3] == 0 and rt['bad'][4] == '' and rt['bad'][5] == 5 and rt['bad'][6] == 20 and rt['cap'] == 9999 and rt['exNo10'] == 0, f"경지 시험 저장(R7): 이상한 값(best 999·글자·음수·범위 밖)은 잘라 내고, 시험 10 전의 끝없는 기록은 지움 {rt['bad']} {rt['cap']} {rt['exNo10']}")
        check(rt['old'] == [0, '{}', 0, 0, 0] and rt['old2'][:2] == [0, 0] and rt['ver'] == 6, f"경지 시험: 예전 저장은 「아무 시험도 안 깬 상태」, 저장 판 6 {rt['old']} {rt['old2']} {rt['ver']}")
        # 결과 창(글자) · 화면
        wd = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = false; G.closePage(); G.hideModal();
          const run = (sec, until) => { for (let i = 0; i < sec * 20 && !until(); i++){ G.update(0.05); G.addTime(50); } };
          S.trans.tr.tot = {}; S.trans.tr.best = 0; S.title.own = {}; S.av.own = {}; S.trans.ex = {best:0, day:'', n:0, extra:0}; S.trans.lv = 100;
          G.startTrial(9); G.raid.boss.hp = 1; run(10, () => !G.raid);
          const m = document.querySelector('#modal'); out.win = m ? m.textContent : '';
          G.hideModal(); G.startEx(); G.raid.boss.hp = G.raid.boss.maxHp = 1e300; G.raid.time = 0; run(10, () => !G.raid); out.exLose = document.querySelector('#modal') ? document.querySelector('#modal').textContent : '';
          G.hideModal(); G.startEx(); G.raid.boss.hp = 1; run(10, () => !G.raid); out.exWin = document.querySelector('#modal') ? document.querySelector('#modal').textContent : '';
          G.hideModal(); S.trans.tr.tot = {1:1}; S.trans.tr.best = 2; G.startTrial(1); G.raid.boss.hp = 1; run(10, () => !G.raid); out.again = document.querySelector('#modal') ? document.querySelector('#modal').textContent : '';
          G.hideModal(); G.quiet = true; return out; }""")
        check('처음 통과한 보상' in wd['win'] and '초월의 조각' in wd['win'] and '제 그림자를 넘은 자' in wd['win'] and '경지의 빛' in wd['win'] and '끝없는 시험' in wd['win'], f"경지 시험 10 결과 창: 처음 통과 보상·별호·치장·끝없는 시험 안내 {wd['win'][:150]}")
        check('물러났어요' in wd['exLose'] or '쓰러' in wd['exLose'] or '못했어요' in wd['exLose'], f"끝없는 시험 실패 창 {wd['exLose'][:100]}")
        check('1계단 돌파' in wd['exWin'] and '초월의 조각' in wd['exWin'] and '2계단' in wd['exWin'], f"끝없는 시험 성공 창: 계단 돌파·보상·다음 계단 {wd['exWin'][:120]}")
        check('보상은 없어요' in wd['again'], f"이미 깬 시험을 다시 이기면 「보상은 없어요」 안내 {wd['again'][:100]}")
        await mp.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; G.hideModal(); S.world = 10; S.quest.main = G.MAIN_Q.length + 1; S.level = 700; S.trans.lv = 60; S.trans.tr = {best:2, hue:0, tot:{0:3, 1:1}}; S.trans.ex = {best:0, day:'', n:0, extra:0}; S.trans.rd = {wk:G.weekKey(), n:0, tot:{}}; G.closePage(); G.buildTab('raid'); G.update(0.05); }""")
        await mp.wait_for_timeout(500)
        rv = await mp.evaluate("""() => { const sec = document.querySelector('#rtLeft') ? document.querySelector('#rtLeft').closest('[data-psec]') : null; if (!sec) return {sec:false};
          const vis = [...sec.querySelectorAll('.rcard')].filter(c => !c.closest('details.rfold')).map(c => c.id), fd = sec.querySelector('details.rfold');
          return {sec:true, head:document.querySelector('#rtLeft').textContent, vis, fold:fd ? [...fd.querySelectorAll('.rcard')].map(c => c.id) : [], btn:[...sec.querySelectorAll('[data-rtk]')].map(b => b.dataset.rtk + ':' + b.textContent + (b.disabled ? '(꺼짐)' : '')), st:[...sec.querySelectorAll('[data-rts]')].map(e => e.textContent), ex:!!sec.querySelector('#rtx')}; }""")
        check(rv['sec'] and rv['ex'] is False and rv['vis'] == ['rtr-2', 'rtr-3', 'rtr-4'] and len(rv['fold']) == 7 and '시험 2/10' in rv['head'], f"[레이드] 경지 시험 칸: 60단 → 열린 6곳 중 처음 통과 안 한 곳 먼저 3곳만 보이고 나머지는 접힘, 끝없는 시험은 아직 없음 {rv}")
        await mp.evaluate("() => document.querySelector('#rtLeft').closest('[data-psec]').querySelector('details.rfold').open = true")
        await mp.wait_for_timeout(200)
        await mp.evaluate("() => document.querySelector('#rtLeft').closest('[data-psec]').scrollIntoView()")
        await mp.screenshot(path=str(OUT / '98c_경지시험_60단.png'))
        await mp.evaluate("""() => { const G = window.__game, S = G.S; S.trans.lv = 100; S.trans.tr = {best:10, hue:0, tot:{0:3, 1:1, 2:1, 3:1, 4:1, 5:1, 6:1, 7:1, 8:1, 9:1}}; S.trans.ex = {best:7, day:'', n:0, extra:1}; G.exCheck(); S.trans.ex.n = 2; S.av.own.x_gyeongji = true; G.closePage(); G.buildTab('raid'); G.update(0.05); }""")
        await mp.wait_for_timeout(500)
        rv2 = await mp.evaluate("""() => { const sec = document.querySelector('#rtLeft').closest('[data-psec]'), x = sec.querySelector('#rtx'); return {head:document.querySelector('#rtLeft').textContent, x:x ? x.textContent.replace(/\\s+/g, ' ').trim() : '', btn:x ? x.querySelector('button').textContent : '', first:[...sec.querySelectorAll('.rcard')][0].id}; }""")
        check(rv2['first'] == 'rtx' and '8계단' in rv2['x'] and '7계단' in rv2['x'] and rv2['btn'] == '계단 입장' and '4번 남음' in rv2['head'], f"[레이드] 끝없는 시험 칸: 시험 10을 깨면 맨 위에 나옴, 7계단까지 깼고 8계단 도전, 도전 횟수 {rv2}")
        await mp.evaluate("() => document.querySelector('#rtLeft').closest('[data-psec]').scrollIntoView()")
        await mp.screenshot(path=str(OUT / '98c_끝없는시험_8계단.png'))
        await mp.evaluate("""() => { const G = window.__game; G.hideModal(); document.querySelector('#rtx button').click(); }""")
        await mp.wait_for_timeout(300)
        cm = await mp.evaluate("() => ({txt:document.querySelector('#modal') ? document.querySelector('#modal').textContent : '', btns:[...document.querySelectorAll('#mBtns button')].map(b => b.textContent)})")
        check('끝없는 시험 · 8계단' in cm['txt'] and '지면 1번' in cm['txt'] and '권장 전투력' in cm['txt'] and '출발' in cm['btns'], f"끝없는 시험 입장 창: 계단·권장 전투력·지면 1번을 써요 {cm['txt'][:140]} {cm['btns']}")
        await mp.screenshot(path=str(OUT / '98c_끝없는시험_입장창.png'))
        await mp.evaluate("() => window.__game.hideModal()")
        await mp.evaluate("""() => { const G = window.__game, S = G.S; S.shopCat = 'trans'; G.closePage(); G.buildTab('shop'); G.update(0.05); }""")
        await mp.wait_for_timeout(300)
        await mp.evaluate("() => window.__game.closePage()")
        # (11-22) 업데이트 소식: [확인]이 창 아래에 붙고, 맨 위 묶음만 펼침·나머지는 「이전 소식 n개」 한 줄
        await mp.evaluate("() => { const G = window.__game; G.closePage(); G.showNotes(false); document.querySelector('.sheet').scrollTop = 99999; }")
        await mp.wait_for_timeout(300)
        nt = await mp.evaluate("""() => { const sh = document.querySelector('.sheet'), b = document.querySelector('#mBtns').getBoundingClientRect(), s = sh.getBoundingClientRect(); const o = document.querySelector('#notesOld'); const before = b.bottom; sh.scrollTop = 0; const after = document.querySelector('#mBtns').getBoundingClientRect().bottom;
          return {sticky: sh.classList.contains('nsheet'), inView: b.bottom <= s.bottom + 2 && b.top >= s.top, same: Math.abs(before - after) < 2, openN: document.querySelectorAll('.ngrp[open]').length, oldClosed: !!o && !o.open, oldTxt: o ? o.querySelector('summary').textContent : ''}; }""")
        check(nt['sticky'] and nt['inView'] and nt['same'] and nt['openN'] == 1 and nt['oldClosed'] and '이전 소식' in nt['oldTxt'] and '펼쳐보기' in nt['oldTxt'], f"업데이트 소식: [확인]이 스크롤해도 창 아래에 붙어 있고 맨 위 묶음만 펼침, 나머지는 한 줄로 접힘 {nt}")
        await mp.screenshot(path=str(OUT / '98a_업데이트소식.png'))
        await mp.evaluate("() => { const G = window.__game; document.querySelector('#modal-btn-0').click(); const m = document.querySelector('.sheet'); }")
        await mp.evaluate("() => { const G = window.__game; G.showModal('x', '<p>a</p>', [{label:'확인', primary:true}]); }")
        ns = await mp.evaluate("() => document.querySelector('.sheet').classList.contains('nsheet')")
        check(not ns, "다른 창에는 소식 창의 붙박이 단추 규칙이 번지지 않는다")
        await mp.evaluate("() => window.__game.hideModal()")
        # (11-22) 영약: 달이기를 누른 영약 바로 아래에 처방이 펼쳐진다
        await mp.evaluate("() => { const G = window.__game, S = G.S; G.hideModal(); S.world = 10; S.gold = 1e300; for (const k of ['m0','m1','m2','m3','m4']) S.mat[k] = 1e6; S.gems = 1e6; S.elix = {o:{}, offer:null, qi:0}; G.refreshStats(); G.buildTab('grow'); document.querySelector('#gv-elix').click(); }")
        await mp.wait_for_timeout(300)
        await mp.evaluate("() => document.querySelector('[data-brew=\"sin\"]').click()")
        await mp.wait_for_timeout(300)
        ex = await mp.evaluate("() => { const o = document.querySelector('.elx-of'), c = document.querySelector('#el-sin'); return {n: document.querySelectorAll('.elx-of').length, adj: !!o && o.previousElementSibling === c, cards: o ? o.querySelectorAll('[data-pick]').length : 0, wrap: !!document.querySelector('#elOfWrap')}; }")
        check(ex['n'] == 1 and ex['adj'] and ex['cards'] == 3 and not ex['wrap'], f"영약: 처방 세 장이 달인 영약(신) 바로 아래에 펼쳐진다 {ex}")
        await mp.screenshot(path=str(OUT / '98a_영약_처방.png'))
        await mp.evaluate("() => { document.querySelector('[data-pick=\"0\"]').click(); }")
        await mp.wait_for_timeout(200)
        check(await mp.evaluate("() => document.querySelectorAll('.elx-of').length") == 0, "영약: 처방을 고르면 그 자리가 닫힌다")
        await mp.evaluate("() => { const G = window.__game; G.S.elix = {o:{}, offer:null, qi:0}; G.closePage(); G.S.level = 660; G.buildTab('raid'); G.update(0.05); }")
        await mp.wait_for_timeout(300)
        await mp.evaluate("() => { const el = document.querySelector('#trr-0'); if (el) el.scrollIntoView(); }")
        await mp.wait_for_timeout(300)
        await mp.screenshot(path=str(OUT / '98c_초월레이드.png'))
        await mp.evaluate("() => document.querySelector('[data-trk=\"0\"]').click()")
        await mp.wait_for_timeout(400)
        rm = await mp.evaluate("() => document.querySelector('#mBody') ? document.querySelector('#mBody').textContent : ''")
        check('초월한 라바나' in rm and '권장 전투력' in rm and '초월의 조각 3개' in rm and '져도' in rm, f"초월 레이드 입장 창: 보스·권장 전투력·보상·지면 횟수 안 씀 {rm[:100]}")
        await mp.screenshot(path=str(OUT / '98d_초월레이드_입장창.png'))
        await mp.evaluate("() => { const G = window.__game; G.hideModal && G.hideModal(); G.closePage(); G.S.level = 600; G.S.quest.main = 340; G.buildTab('raid'); G.update(0.05); }")
        await mp.wait_for_timeout(300)
        r0 = await mp.evaluate("() => !!document.querySelector('#trLeft') || !!document.querySelector('[data-trk]')")
        check(not r0, "이야기를 마치기 전 용사의 [레이드] 화면에는 초월 레이드 칸이 안 보임")
        await mp.evaluate("() => window.__game.closePage()")

        # ---- 도깨비 보따리(2026-11-21) ----
        bg1 = await mp.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true;
          const o = {};
          o.odds = +G.BAG_ODDS.reduce((a, x) => a + x.p, 0).toFixed(1); o.nOdds = G.BAG_ODDS.length;
          o.cos = [G.bagCos('fx').length, G.bagCos('head').length];
          S.gems = 5e6; S.bot = {pity:0, day:'', n:0, got:0};
          // 10번: 열 번째 희귀 이상 확정(나머지는 일반 쪽으로 굴림)
          G.bagRng = () => 0.99; const g0 = S.gems, r10 = G.bagBuy(10);
          o.ten = [r10.length, g0 - S.gems, r10.slice(0, 9).every(x => x.g === '일반' || x.g === '고급'), r10[9].rare, r10[9].g];
          // 천장: 80번째는 전설 치장
          S.bot = {pity:79, day:S.bot.day, n:0, got:0}; const rp = G.bagBuy(1)[0]; o.pity = [rp.g, !!rp.av && rp.av.type === 'fx', S.bot.pity];
          // 하루 50번
          S.bot = {pity:0, day:S.bot.day, n:45, got:0}; o.day = [G.bagBuy(10) === null, G.bagState(10).ok, G.bagBuy(1) !== null, G.bagLeft ? 0 : 0];
          for (let i = 0; i < 4; i++) G.bagBuy(1);
          o.dayEnd = [S.bot.n, G.bagBuy(1) === null, G.bagState(1).why];
          S.bot.day = 'old'; o.dayReset = G.bagState(1).ok && S.bot.n === 0;
          // 전설 8종 → 다 모으면 보석 3,000
          G.bagRng = () => 0.005; S.bot = {pity:0, day:S.bot.day, n:0, got:0};
          for (const a of G.bagCos('fx')) delete S.av.own[a.k];
          const legs = []; for (let i = 0; i < 8; i++){ S.bot.n = 0; const r = G.bagBuy(1)[0]; legs.push(r.g + ':' + !!r.isNew); }
          o.legs = [legs.every(x => x === '전설:true'), G.bagCos('fx').every(a => S.av.own[a.k])];
          S.bot.n = 0; const gm = S.gems; const rd = G.bagBuy(1)[0]; o.legDup = [rd.g, S.gems - gm + 1000];
          // 영웅 머리 장식 6종 → 다 모으면 부적 10분씩
          G.bagRng = () => 0.05; for (const a of G.bagCos('head')) delete S.av.own[a.k];
          const hs = []; for (let i = 0; i < 6; i++){ S.bot.n = 0; const r = G.bagBuy(1)[0]; hs.push(r.g + ':' + !!r.isNew); }
          for (const k of ['atk', 'spd', 'def', 'gold', 'exp']) S.buff[k] = 0;
          S.bot.n = 0; const rh = G.bagBuy(1)[0]; o.heads = [hs.every(x => x === '영웅:true'), G.bagCos('head').every(a => S.av.own[a.k]), rh.isNew, S.buff.atk, S.buff.exp];
          // 부적: 희귀 30분 · 일반 10분 · 다 차면 숫돌
          G.bagRng = () => 0.7; for (const k of ['atk', 'spd', 'def', 'gold', 'exp']) S.buff[k] = 0; S.bot = {pity:0, day:S.bot.day, n:0, got:0};
          const rc = G.bagBuy(1)[0]; o.charm = [rc.g, rc.txt, ['atk', 'spd', 'def', 'gold', 'exp'].reduce((a, k) => a + S.buff[k], 0)];
          for (const k of ['atk', 'spd', 'def', 'gold', 'exp']) S.buff[k] = 3600; S.inv.whet = 0; const rf = G.bagBuy(1)[0]; o.charmFull = [rf.txt, S.inv.whet];
          return o; }""")
        check(bg1['odds'] == 100 and bg1['nOdds'] == 7 and bg1['cos'] == [8, 6], f"보따리: 확률표 합 100%·7칸·치장 이펙트 8+머리 장식 6 {bg1['odds']} {bg1['cos']}")
        check(bg1['ten'][0] == 10 and bg1['ten'][1] == 9000 and bg1['ten'][2] and bg1['ten'][3], f"보따리: 10번은 보석 9,000, 열 번째는 희귀 이상 확정 {bg1['ten']}")
        check(bg1['pity'][0] == '전설' and bg1['pity'][1] and bg1['pity'][2] == 0, f"보따리: 천장(80번째) 전설 이펙트 확정 후 카운터 0 {bg1['pity']}")
        check(bg1['day'][0] and not bg1['day'][1] and bg1['day'][2] and bg1['dayEnd'][0] == 50 and bg1['dayEnd'][1] and bg1['dayEnd'][2] == '오늘 다 열었어요' and bg1['dayReset'], f"보따리: 하루 50번 제한(10번은 45에서 막힘)·다음 날 새로 {bg1['day']} {bg1['dayEnd']} {bg1['dayReset']}")
        check(bg1['legs'][0] and bg1['legs'][1] and bg1['legDup'] == ['전설', 3000], f"보따리: 전설 8종을 안 가진 것부터 얻고, 다 모으면 보석 3,000 {bg1['legs']} {bg1['legDup']}")
        check(bg1['heads'][0] and bg1['heads'][1] and not bg1['heads'][2] and bg1['heads'][3] == 600 and bg1['heads'][4] == 600, f"보따리: 머리 장식 6종 뒤 겹치면 다섯 부적 10분씩 {bg1['heads']}")
        check(bg1['charm'][0] == '일반' and bg1['charm'][2] == 600 and bg1['charmFull'][1] == 1 and '숫돌' in bg1['charmFull'][0], f"보따리: 부적이 다 차면 숫돌로 {bg1['charm']} {bg1['charmFull']}")
        bg2 = await mp.evaluate("""() => { const G = window.__game, S = G.S, o = {}; G.bagRng = null; S.level = 640; S.world = 10;
          const base = () => { for (const k of ['atk', 'spd', 'def', 'gold', 'exp', 's2', 's4']) S.buff[k] = 0; };
          base(); o.m0 = G.gainMul('exp');
          S.buff.exp = 600; o.m15 = G.gainMul('exp') / o.m0; base(); S.buff.s2 = 600; o.m2 = G.gainMul('exp') / o.m0;
          S.buff.exp = 600; o.m2b = G.gainMul('exp') / o.m0;   // 두 곱 + 글공부 = 큰 것 하나(2배)
          base(); S.buff.s4 = 600; S.buff.s2 = 600; S.buff.exp = 600; o.m4 = G.gainMul('exp') / o.m0; o.gold = G.gainMul('gold');
          G.tickBuffs(100); o.tick1 = [S.buff.s4, S.buff.s2, S.buff.exp];   // 네 곱만 줄고 나머지는 기다림
          S.buff.s4 = 0; G.tickBuffs(100); o.tick2 = [S.buff.s2, S.buff.exp];   // 두 곱만 줄고 글공부는 기다림
          S.buff.s2 = 0; G.tickBuffs(100); o.tick3 = S.buff.exp;
          base(); o.noOff = +(G.gainMul('exp', true) / o.m0).toFixed(3);   // noBuff(오프라인) = 두루마리 안 붙음
          S.buff.s4 = 600; o.off = +(G.gainMul('exp', true) / o.m0).toFixed(3); base();
          // 2시간 상한과 넘는 몫 숫돌 3개
          G.bagRng = () => 0; S.inv.whet = 0; S.buff.s4 = 7200 - 100; S.gems = 1e6; S.bot = {pity:0, day:S.bot.day, n:0, got:0}; const r4 = G.bagBuy(1)[0];
          o.cap = [r4.g, S.buff.s4, S.inv.whet, r4.txt.includes('숫돌')]; G.bagRng = null; base();
          // 저장 불러오기에서 범위 자르기
          const m = G.mergeState(Object.assign(JSON.parse(JSON.stringify(S)), {buff:{atk:99999, s2:99999, s4:-5}, bot:{n:999, pity:500, day:5, got:-3}}));
          o.merge = [m.buff.atk, m.buff.s2, m.buff.s4, m.bot.n, m.bot.pity, m.bot.day, m.bot.got];
          const m0 = G.mergeState({}); o.def = [m0.buff.s2, m0.buff.s4, JSON.stringify(m0.bot), m0.av.fx, m0.av.head];
          // 도감 효과(아바타 +2%에 비해 보따리는 하나 +0.3%)
          for (const a of G.bagCos('fx').concat(G.bagCos('head'))) delete S.av.own[a.k]; const p0 = G.avColPct(); S.av.own.x_moon = true; const p1 = G.avColPct(); o.pct = [+(p1 - p0).toFixed(3), G.BAG_PCT];
          return o; }""")
        check(abs(bg2['m15'] - 1.5) < 0.01 and abs(bg2['m2'] - 2) < 0.01 and abs(bg2['m2b'] - 2) < 0.01 and abs(bg2['m4'] - 4) < 0.01 and bg2['gold'] > 0, f"보따리: 경험치 두루마리는 가장 큰 것 하나만(×1.5·×2·×2·×4) {bg2['m15']} {bg2['m2']} {bg2['m2b']} {bg2['m4']}")
        check(bg2['tick1'] == [500, 600, 600] and bg2['tick2'] == [500, 600] and bg2['tick3'] == 500, f"보따리: 큰 두루마리가 도는 동안 작은 것은 시간이 멈춰 기다림 {bg2['tick1']} {bg2['tick2']} {bg2['tick3']}")
        check(bg2['noOff'] == 1 and bg2['off'] == 1, f"보따리: 오프라인 보상(noBuff)에는 두루마리가 안 붙음 {bg2['noOff']} {bg2['off']}")
        check(bg2['cap'][0] == '신화' and bg2['cap'][1] == 7200 and bg2['cap'][2] == 3 and bg2['cap'][3], f"보따리: 두루마리 최대 2시간, 넘는 몫은 숫돌 3개 {bg2['cap']}")
        check(bg2['merge'] == [3600, 7200, 0, 50, 79, '', 0] and bg2['def'][:2] == [0, 0] and bg2['def'][2] == '{"pity":0,"day":"","n":0,"got":0}' and bg2['def'][3] == '' and bg2['def'][4] == '', f"보따리: 저장 불러올 때 범위 자르기·빈 저장 기본값 {bg2['merge']} {bg2['def']}")
        check(0 < bg2['pct'][0] < 2 and bg2['pct'][1] == 0.3, f"보따리: 치장 하나의 도감 효과는 아주 약간(+0.3%에 부 배율) {bg2['pct']}")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.gems = 50000; S.level = 700; S.buff.s4 = 600; S.buff.s2 = 1200; S.buff.exp = 900; G.bagState(1); S.bot.pity = 10; S.bot.n = 3; G.update(0.05); }")
        await tab(mp, 'shop'); await mp.click('.shop-cats .chip[data-c="bag"]'); await mp.wait_for_timeout(400)
        await mp.screenshot(path=str(OUT / '98a_보따리.png'))
        bs = await mp.evaluate("() => ({chips:[...document.querySelectorAll('.shop-cats .chip')].map(b => b.textContent), txt:document.querySelector('#panel').textContent, one:document.querySelector('#bagOne').disabled, ten:document.querySelector('#bagTen').disabled})")
        check('보따리' in bs['chips'] and '전설 확정까지 70번' in bs['txt'] and '오늘 3/50' in bs['txt'] and '(기다리는 중)' in bs['txt'] and '만렙' in bs['txt'] and not bs['one'] and not bs['ten'], f"보따리 화면: 칸·천장·오늘 횟수·대기 표시·만렙 안내 {bs['chips']} {bs['txt'][:120]}")
        await mp.click('#bagOddsBtn'); await mp.wait_for_timeout(200)
        await mp.evaluate("() => document.querySelector('#bagOddsBox').scrollIntoView()")
        await mp.screenshot(path=str(OUT / '98b_보따리_확률.png'))
        ot = await mp.evaluate("() => document.querySelector('#bagOddsBox').textContent")
        check(all(x in ot for x in ['0.1%', '1.5%', '0.9%', '5.1%', '17.5%', '30%', '44.9%']) and '가장 큰 것 하나만' in ot and '천장은' in ot and '꺼 둔 동안은 안 줄어요' in ot, f"보따리 화면: 확률 공개 표와 규칙 세 줄 {ot[:60]}")
        await mp.evaluate("() => { const G = window.__game; G.quiet = false; G.bagRng = () => 0.5; }")
        await mp.click('#bagOne'); await mp.wait_for_timeout(500)
        await mp.screenshot(path=str(OUT / '98c_보따리_결과.png'))
        mt = await mp.evaluate("() => ({t:document.querySelector('#mTitle').textContent, b:document.querySelector('#mBody').textContent})")
        check(mt['t'] == '도깨비 보따리' and ('부적' in mt['b'] or '숫돌' in mt['b']), f"보따리: 열면 결과 창이 뜸 {mt}")
        await mp.click('#modal-btn-0'); await mp.evaluate("() => { window.__game.quiet = true; window.__game.bagRng = null; window.__game.closePage(); }")
        # 치장 입기·장면에 그려짐·아바타 칸 14개
        for kind, key in [('fx', 'x_samtaeguk'), ('head', 'h_lantern')]:
            await mp.evaluate("([k]) => { const G = window.__game, S = G.S; for (const a of G.bagCos('fx').concat(G.bagCos('head'))) S.av.own[a.k] = true; G.quiet = false; S.av[k.startsWith('x') ? 'fx' : 'head'] = k; }", [key])
        await mp.wait_for_timeout(500)
        await mp.screenshot(path=str(OUT / '98d_보따리_치장입음.png'))
        await tab(mp, 'gear'); await mp.click('#seg-av'); await mp.wait_for_timeout(500)
        av = await mp.evaluate("() => ({cells:document.querySelectorAll('.avcell[data-kd=fx], .avcell[data-kd=head]').length, now:[...document.querySelectorAll('.avcell[aria-pressed=true]')].map(b => b.textContent.replace(/\s+/g, ' ').trim()).join('|'), imgs:[...document.querySelectorAll('.avcell[data-kd=fx] img, .avcell[data-kd=head] img')].every(i => i.src.startsWith('data:image')), t:document.querySelector('#panel').textContent})")
        check(av['cells'] == 15 and av['imgs'] and '삼태극 장판' in av['now'] and '청사초롱 한 쌍' in av['now'] and '이펙트(보따리)' in av['t'] and '머리 장식(보따리)' in av['t'], f"[장비] → [아바타]: 보따리 치장 14칸 + 경지의 빛 1칸·입은 것 표시 {av['cells']} {av['now']}")
        await mp.evaluate("() => { const G = window.__game, S = G.S; S.av.fx = ''; S.av.head = ''; G.closePage(); }")
        # 끝없는 신화 잡몹(2026-11-27, 사용자 요청): 이야기를 다 마친 수미산 41단계부터 사냥터 잡몹 체력만 ×0.2. 엽전·드롭 확률·경험치·처치 수·오프라인 보상·보스·행사 몹은 그대로
        await mp.evaluate(LOADM, msave)
        fl = await mp.evaluate(r"""() => { const G = window.__game, S = G.S, out = {}, keep = JSON.stringify(S), Rnd = Math.random; G.quiet = true; G.noFork = true; G.closePage(); G.hideModal();
          // 2026-11-29 6부: 수미산의 이야기 끝 = 5부 끝(PART5_END 347). 예전엔 이야기 전체 길이(MAIN_Q.length)와 같았지만 6부(91~95장)가 이어져 달라짐 → LEN을 PART5_END로
          const LEN = G.PART5_END, FL = G.FIELD_LATE;
          const restore = () => { Math.random = Rnd; G.accLuck = null; G.evtT = 300; Object.assign(S, JSON.parse(keep)); G.setStage(S.stage); G.applyWorld(); G.refreshStats(); };
          const setup = (world, main, stage) => { S.world = world; S.quest.main = main; G.setStage(stage); G.refreshStats(); S.kills = 0; S.autoBoss = false; S.mode = 'semi'; G.hero.dead = false; G.hero.hp = G.ST.maxHp; };
          const kAt = (world, main, stage) => { setup(world, main, stage); return G.fieldLateK(); };
          out.cfg = [FL.from, FL.k, Object.keys(FL).sort().join(',')];
          // ① 조건: 수미산 + 이야기 끝 + 40단계 위
          out.k = {on:[kAt(10, LEN, 41), kAt(10, LEN + 5, 340), kAt(10, LEN, 100)], edge:[kAt(10, LEN, 40), kAt(10, LEN, 1), kAt(10, LEN, 39)], story:[kAt(10, LEN - 1, 100), kAt(10, 0, 100)], world:[kAt(9, LEN, 100), kAt(5, LEN, 100), kAt(0, LEN, 100)],
            w11:[kAt(11, G.PART6A_END, 100), kAt(11, G.PART6A_END - 1, 100), kAt(11, G.PART6A_END, 40), kAt(11, G.PART5_END, 100)]};   // 버들골: 95장 끝(PART6A_END)을 마친 뒤 41단계부터만, 95장 중이거나 5부 끝만으로는 안 켜짐
          // 사냥터에 실제로 나오는 몹(update의 생성 자리)을 모아 본다: 처음 나온 순간의 최대 체력·엽전·경험치
          const sample = (world, main, stage, n = 5) => { setup(world, main, stage); const base = G.makeMob(false, 9, 8), seen = new Set(), rows = [];
            for (let i = 0; i < 800 && rows.length < n; i++){ G.hero.hp = G.ST.maxHp; S.kills = 0; G.update(0.05);
              for (const m of G.mobs) if (!seen.has(m)){ seen.add(m); if (!m.boss && !m.evt) rows.push({hp:m.hp, max:m.maxHp, gold:m.gold, exp:m.exp, late:m.late}); } }
            const gb = G.mGold(S.stage) * G.FIELD.rew;
            return {n:rows.length, maxR:rows.map(r => +(r.max / base.hp).toFixed(6)), hpOk:rows.every(r => r.hp <= r.max), goldR:rows.map(r => +(r.gold / gb).toFixed(3)), expSame:rows.every(r => r.exp === base.exp), noMark:rows.every(r => r.late === undefined)}; };
          out.s = {on:sample(10, LEN, 60), e40:sample(10, LEN, 40), e41:sample(10, LEN, 41), story:sample(10, LEN - 1, 60), w9:sample(9, LEN, 60), w0:sample(0, LEN, 60)};
          // ③ 보스·수문장·행사 몹(급보)·백귀야행은 그대로
          setup(10, LEN, 60); S.bossPity = {k:'', n:0}; G.startBoss(); const b = G.bossRef, bb = G.makeMob(true, 9, 8);
          out.boss = {same:b.maxHp === bb.maxHp, big:b.maxHp / G.makeMob(false, 9, 8).hp > 5, gold:b.gold / G.mGold(60) > 8}; G.bossFail('시험');
          setup(10, LEN, 49); S.bossPity = {k:'', n:0}; G.startBoss(); const g = G.bossRef, gg = G.makeMob(true, 9, 8);
          out.gate = {gate:!!g.gate, same:g.maxHp === gg.maxHp}; G.bossFail('시험');
          setup(10, LEN, 60); G.evtT = 0; let ev = null; for (let i = 0; i < 40 && !ev; i++){ G.hero.hp = G.ST.maxHp; G.update(0.05); ev = G.mobs.find(m => m.evt); }
          if (ev){ const E = G.EVTS.find(e => e.k === ev.evt); out.evt = {hp:+(ev.maxHp / (G.makeMob(false, 9, 8).hp * E.hpK)).toFixed(6)}; } else out.evt = null; G.evtT = 300;
          setup(10, LEN, 60); S.parade.n = 0; S.parade.day = ''; const pbase = G.makeMob(false, 9, 8, true).hp, pst = G.startParade(); const prow = [];
          for (let i = 0; i < 80 && prow.length < 3; i++){ G.hero.hp = G.ST.maxHp; G.update(0.05); for (const m of G.mobs) if (!m.dead && !m.boss && !prow.includes(m)) prow.push(m); }
          out.parade = {started:pst, n:prow.length, hpR:prow.map(m => +(m.maxHp / pbase).toFixed(3))}; if (G.parade) G.finishParade(); G.hideModal();
          // ② 처치 보상: 엽전·경험치·처치 수, 드롭 확률(난수를 고정해 문턱 양옆을 건드림 — 체력만 줄인 몹도 보통 몹과 문턱이 같아야 함)
          const mkMob = late => late ? G.fieldLateMob(G.makeMob(false, 9, 8)) : G.makeMob(false, 9, 8);
          const withU = (u, f) => { Math.random = () => u; try { return f(); } finally { Math.random = Rnd; } };
          const kill = (late, u) => { const m = mkMob(late); m.gold = 1000; S.gold = 0; const sig = () => JSON.stringify([S.gems, S.mat, S.dust, S.gear, S.skin, S.acc, S.bag]);
            const k0 = S.kills, s0 = sig(); withU(u, () => G.killMob(m)); return {kills:S.kills - k0, gold:S.gold, sig0:s0, sig1:sig(), gems:S.gems}; };
          const diff = (late, u, pick) => { const m = mkMob(late); m.gold = 0; const get = () => pick(); const a = get(); withU(u, () => G.killMob(m)); return get() !== a; };
          setup(10, LEN, 60); S.gems = 0; S.gold = 0;
          const th = G.GEM_DROP * G.FIELD.rew * G.gemMul(), tm = G.MAT_DROP.mob * G.FIELD.rew, tg = G.MOB_GEAR * G.FIELD.rew, ts = G.SK_P;
          const gemsOf = () => S.gems, matOf = () => S.mat['m' + G.matW()] || 0, gearOf = () => JSON.stringify([S.dust, S.gear]), skinOf = () => JSON.stringify(S.skin);
          const edge = (late, t, pick) => [diff(late, t * 0.97, pick), diff(late, t * 1.03, pick)];   // [문턱 아래에서 나옴, 문턱 위에서 안 나옴]
          out.drop = {};
          for (const [nm, t, pick] of [['gem', th, gemsOf], ['mat', tm, matOf], ['gear', tg, gearOf], ['skin', ts, skinOf]]) out.drop[nm] = {n:edge(false, t, pick), l:edge(true, t, pick)};
          setup(10, LEN, 49); G.accLuck = 1e9; const accOf = () => JSON.stringify([S.acc, S.bag, S.gems]);
          out.acc = {gate:G.isGateStage(S.stage), n:[diff(false, 0.5, accOf), diff(false, 0.9, accOf)], l:[diff(true, 0.5, accOf), diff(true, 0.9, accOf)]}; G.accLuck = null;
          setup(10, LEN, 60); const kn = kill(false, 0.9), kl = kill(true, 0.9); out.kill = {kn:kn.kills, kl:kl.kills, gn:+(kn.gold / (1000 * G.gainMul('gold'))).toFixed(6), gl:+(kl.gold / (1000 * G.gainMul('gold'))).toFixed(6), none:kn.sig0 === kn.sig1 && kl.sig0 === kl.sig1};
          const expOf = late => { setup(10, LEN, 60); S.level = 650; S.exp = 0; S.expBank = 0; const m = mkMob(late); m.gold = 0; withU(0.9, () => G.killMob(m)); return JSON.stringify([S.level, S.exp, S.expBank]); };
          const eN = expOf(false), eL = expOf(true); out.exp = {same:eN === eL, moved:eN !== JSON.stringify([650, 0, 0])};
          // ④ 오프라인 보상: 같은 상태·같은 난수로 k=0.2(켬)와 k=1(끔)을 돌려 모든 값이 똑같아야 함
          const off = (k, stage, boss) => { restore(); setup(10, LEN, stage); FL.k = k; S.off.kps = 2; S.off.acc = 0; S.bossAuto = !!boss; S.autoBoss = false; S.gold = 0; S.gems = 0; S.dust = 0; S.mat = {}; S.rec.rdpsK = 1e12; G.refreshStats(); G.offBossLuck = boss ? 1e9 : null;
            let sd = 12345; Math.random = () => (sd = (sd * 1664525 + 1013904223) % 4294967296) / 4294967296;
            const r = G.offlineReward(boss ? 1800 : 3600); Math.random = Rnd; G.hideModal(); G.offBossLuck = null; FL.k = 0.2; return {kills:r.kills, gold:r.gold, gems:r.gems, exp:r.exp, dust:r.dust, skins:r.skins, stage:r.stage, mat:S.mat['m' + G.matW()] || 0}; };
          const oA = off(0.2, 60, false), oB = off(1, 60, false);
          out.off = {same:JSON.stringify(oA) === JSON.stringify(oB), a:oA, kills:oA.kills, gold:oA.gold > 0, gems:oA.gems > 0, dust:oA.dust > 0};
          out.off40 = (() => { const a = off(0.2, 40, true), b = off(1, 40, true); return {same:JSON.stringify(a) === JSON.stringify(b), stage:[a.stage, b.stage], gold:a.gold > 0}; })();
          restore(); out.ok = true; return out; }""")
        check(abs(fl['cfg'][1] - 0.2) < 1e-9 and fl['cfg'][0] == 40 and fl['cfg'][2] == 'from,k', f"끝없는 신화 잡몹: 설정은 40단계 위·체력 ×0.2뿐(보상 배율 칸 없음) {fl['cfg']}")
        check(fl['k']['on'] == [0.2, 0.2, 0.2] and fl['k']['edge'] == [1, 1, 1] and fl['k']['story'] == [1, 1] and fl['k']['world'] == [1, 1, 1], f"끝없는 신화 잡몹 조건: 수미산+이야기 끝+41단계부터만 켜지고, 40·39단계·이야기 중·다른 세계는 1 {fl['k']}")
        check(fl['k']['w11'] == [0.2, 1, 1, 1], f"끝없는 신화 잡몹(버들골): 95장 끝을 마친 뒤 41단계부터만 켜지고, 95장 중이거나 40단계거나 5부 끝만 마친 용사는 1 {fl['k']['w11']}")
        fl_on = fl['s']['on']
        check(fl_on['n'] == 5 and all(abs(x - 0.2) < 1e-4 for x in fl_on['maxR']) and fl_on['hpOk'] and fl_on['noMark'] and all(0.9 - 1e-3 <= x <= 1.1 + 1e-3 for x in fl_on['goldR']),
              f"끝없는 신화 잡몹(수미산·이야기 끝·60단계): 사냥터 몹 최대 체력만 ×0.2, 엽전은 보통 몹과 같은 범위(0.9~1.1 흔들림) {fl_on}")
        check(fl_on['expSame'] and fl['s']['e41']['expSame'], f"끝없는 신화 잡몹: 몹이 주는 경험치는 그대로 {fl_on['expSame']}")
        fl_e40, fl_e41 = fl['s']['e40'], fl['s']['e41']
        check(fl_e40['n'] == 5 and all(abs(x - 1) < 1e-9 for x in fl_e40['maxR']) and all(0.9 - 1e-3 <= x <= 1.1 + 1e-3 for x in fl_e40['goldR'])
              and fl_e41['n'] == 5 and all(abs(x - 0.2) < 1e-4 for x in fl_e41['maxR']) and all(0.9 - 1e-3 <= x <= 1.1 + 1e-3 for x in fl_e41['goldR']),
              f"끝없는 신화 잡몹 경계: 40단계는 하나도 안 바뀌고 41단계부터 체력만 바뀐다 {fl_e40} {fl_e41}")
        fl_sn, fl_w9, fl_w0 = fl['s']['story'], fl['s']['w9'], fl['s']['w0']
        check(all(s['n'] == 5 and all(abs(x - 1) < 1e-9 for x in s['maxR']) and s['noMark'] and all(0.9 - 1e-3 <= x <= 1.1 + 1e-3 for x in s['goldR']) and s['expSame'] for s in (fl_sn, fl_w9, fl_w0)),
              f"끝없는 신화 잡몹: 이야기를 아직 안 깬 용사·수미산이 아닌 세계(9·0)는 체력·엽전·경험치가 그대로 {fl_sn} {fl_w9} {fl_w0}")
        check(fl['boss']['same'] and fl['boss']['big'] and fl['boss']['gold'] and fl['gate']['gate'] and fl['gate']['same'],
              f"끝없는 신화 잡몹: 단계 보스·수문장은 체력·엽전이 그대로 {fl['boss']} {fl['gate']}")
        check(fl['evt'] and abs(fl['evt']['hp'] - 1) < 1e-9 and fl['parade']['started'] and fl['parade']['n'] == 3 and all(x > 0.4 for x in fl['parade']['hpR']),
              f"끝없는 신화 잡몹: 급보 손님(황금 도깨비 등)·백귀야행 요괴는 그대로(체력이 0.2배로 줄지 않음) {fl['evt']} {fl['parade']}")
        fl_d = fl['drop']
        check(all(v['n'] == [True, False] and v['l'] == [True, False] for v in fl_d.values()) and sorted(fl_d) == ['gear', 'gem', 'mat', 'skin'],
              f"끝없는 신화 잡몹 드롭: 보석·재료·장비(쇳가루)·치장 확률 문턱이 보통 몹과 똑같다(문턱 양옆 난수로 확인) {fl_d}")
        check(fl['acc']['gate'] and fl['acc']['n'] == [True, False] and fl['acc']['l'] == [True, False], f"끝없는 신화 잡몹 드롭: 수문장 단계 장신구 굴림 확률도 그대로 {fl['acc']}")
        check(fl['kill']['kn'] == 1 and fl['kill']['kl'] == 1 and abs(fl['kill']['gn'] - 1) < 1e-9 and abs(fl['kill']['gl'] - 1) < 1e-9 and fl['kill']['none'] and fl['exp']['same'] and fl['exp']['moved'],
              f"끝없는 신화 잡몹 처치: 처치 수는 하나씩 세고(보스까지 25마리 그대로), 난수가 크면 드롭이 없으며, 엽전·경험치로 오른 레벨·경험치는 보통 몹과 똑같다 {fl['kill']} {fl['exp']}")
        fl_o = fl['off']
        check(fl_o['same'] and fl_o['kills'] > 0 and fl_o['gold'] and fl_o['gems'] and fl_o['dust'],
              f"끝없는 신화 잡몹 오프라인: 켜도 꺼도 처치 수·경험치·엽전·보석·쇳가루·재료·치장이 똑같다(같은 난수) {fl_o}")
        fl_c = fl['off40']
        check(fl_c['same'] and fl_c['stage'][0] == fl_c['stage'][1] and fl_c['stage'][0] > 41 and fl_c['gold'],
              f"끝없는 신화 잡몹 오프라인: 40단계에서 출발해 41단계를 넘어가도 보상이 똑같다 {fl_c}")
        await ctxM.close()
        # 99) 2026-11-26 숫자 표시 패치: 싸움 숫자만 부마다 만 배씩 줄여 보여 준다(1·2부 그대로, 3부 ÷1조 · 4·5부 ÷1경, 맨 위 단위 억)
        def unfmt(s):   # 「1,970억」「41,200억」「1.83만」「1 미만」 → 값(시험용 되읽기)
            s = s.replace(',', '').strip()
            if s.startswith('1 미만'): return 0.5
            m = {'억': 1e8, '만': 1e4, '조': 1e12, '경': 1e16, '해': 1e20}
            return float(s[:-1]) * m[s[-1]] if s[-1] in m else float(s)
        ctxN = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)   # 기기 설정 저장을 살려 두려고 setItem을 막지 않는 새 창
        npg = await ctxN.new_page()
        watch(npg, errors, '숫자 줄이기 ')
        await npg.goto(URL); await npg.evaluate("() => { try { localStorage.clear(); } catch (e) {} }"); await npg.goto(URL); await npg.wait_for_timeout(800)
        await signup(npg, 'numtest', 'abcd', '숫자용사')
        await npg.evaluate("() => { const G = window.__game; G.quiet = true; G.noFork = true; G.noInh = true; G.noNumNote = false; }")
        # (a) 1부 저장: 새 함수 = fmt (초반은 그대로)
        na = await npg.evaluate("""() => { const G = window.__game, vs = [0, 5, 999, 12345, 1.5e6, 3e9, 2.5e13, 8e17, 1e25, 8.21e26], o = {step:G.numStep(), part:G.numPart(), tag:G.numTag()};
          o.same = vs.every(v => G.fmtB(v) === G.fmt(v)); o.on = G.numOn; return o; }""")
        check(na['step'] == 0 and na['part'] == 1 and na['tag'] == '' and na['same'] and na['on'], f'숫자 줄이기: 1부는 싸움 숫자가 fmt와 똑같고(꼬리표 없음) 기본은 켬이다 {na}')
        await npg.evaluate("() => { const G = window.__game; G.buildTab('me'); }"); await npg.wait_for_timeout(500)
        m1 = await npg.evaluate("() => ({tag:!!document.querySelector('[data-numtag]'), cp:document.querySelector('#cp').textContent})")
        check(not m1['tag'], f'숫자 줄이기: 1부 능력치 카드에는 꼬리표가 없다 {m1}')
        await npg.screenshot(path=str(OUT / '99a_숫자_1부_내정보.png'))
        await npg.evaluate("() => { const G = window.__game; G.buildTab('raid'); }"); await npg.wait_for_timeout(400)
        await npg.screenshot(path=str(OUT / '99b_숫자_1부_레이드.png'))
        # (b) 부 바꾸기: S.best로만 판단
        nb = await npg.evaluate("""() => { const G = window.__game, S = G.S, o = {}, set = (k, v) => { S.best['s' + k] = v; S.best['l' + k] = v; };
          o.p1 = [G.numPart(), G.numStep()];
          set(3, 5); o.p2 = [G.numPart(), G.numStep(), G.fmtB(1.97e15), G.fmt(1.97e15)];
          set(4, 5); o.p3 = [G.numPart(), G.numStep(), G.fmtB(2.38e22), G.fmtB(2.38e20), G.numTag()];
          set(5, 5); o.p4 = [G.numPart(), G.numStep(), G.fmtB(1.93e24), G.fmtB(1.93e22), G.numTag()];
          set(8, 5); o.p5 = [G.numPart(), G.numStep(), G.fmtB(8.21e26), G.fmtB(4.12e28), G.fmtB(1.49e27), G.numTag(), G.numDiv()];
          return o; }""")
        check(nb['p1'] == [1, 0] and nb['p2'] == [2, 0, '1,970조', '1,970조'], f'숫자 줄이기: 2부까지는 줄이지 않는다(1.97e15는 지금과 같은 「1,970조」) {nb["p1"]} {nb["p2"]}')
        check(nb['p3'] == [3, 3, '238억', '2.38억', '숫자 ÷1조'], f'숫자 줄이기: 3부는 ÷1조(238조급 → 「238억」) {nb["p3"]}')
        check(nb['p4'] == [4, 4, '1.93억', '193만', '숫자 ÷1경'], f'숫자 줄이기: 4부는 ÷1경 {nb["p4"]}')
        check(nb['p5'] == [5, 4, '821억', '41,200억', '1,490억', '숫자 ÷1경', 1e16], f'숫자 줄이기: 5부는 ÷1경(8.21e26 → 「821억」, 4.12e28 → 「41,200억」) {nb["p5"]}')
        # (c) 같은 단계에서 정렬된 값 100개 → fmt(값 ÷ 나눗셈 값) 그대로, 크기 순서 유지(억을 넘는 값까지)
        nc = await npg.evaluate("""() => { const G = window.__game, S = G.S, out = {};
          for (const [k, w] of [[3, 4], [4, 5], [4, 8]]){ S.best.s8 = w === 8 ? 5 : 0; S.best.l8 = S.best.s8; S.best.s5 = w >= 5 ? 5 : 0; S.best.l5 = S.best.s5; S.best.s4 = 5;
            const div = Math.pow(10000, k), vs = Array.from({length:100}, (_, i) => 5 * Math.pow(1.25, i) * div), big = [1e12, 3.3e12, 5e13, 7.7e14].map(x => x * div);
            out[k] = {step:G.numStep(), eq:vs.every(v => G.fmtB(v) === G.fmt(v / div)), list:vs.concat(big).map(v => G.fmtB(v))}; }
          return out; }""")
        for k in ['3', '4']:
            vals = [unfmt(x) for x in nc[k]['list']]
            check(nc[k]['step'] == int(k) and nc[k]['eq'] and all(a <= b for a, b in zip(vals, vals[1:])) and not any(u in ''.join(nc[k]['list']) for u in '조경해'),
                  f'숫자 줄이기: {k}단계에서 정렬된 값 100개가 fmt(값 ÷ 나눗셈 값)과 같고 크기 순서가 유지된다(맨 위는 억)')
        # (d) 1 미만·0
        nd = await npg.evaluate("""() => { const G = window.__game, S = G.S; S.best.s8 = 5; S.best.l8 = 5; const d = G.numDiv();
          return [G.fmtB(0), G.fmtB(d * 0.5), G.fmtB(d * 0.0001), G.fmtB(d), G.fmtB(d * 1.5), G.fmtB(1e3), G.fmtB(Infinity)]; }""")
        check(nd == ['0', '1 미만', '1 미만', '1', '1', '1 미만', '∞'], f'숫자 줄이기: 줄인 값이 0과 1 사이면 「1 미만」, 0은 「0」 {nd}')
        # (e) 5부 용사가 다른 세계 안에서 표시해도 단계가 그대로(withWorld 흉내: 계산 중 S.world를 잠깐 바꿔도)
        ne = await npg.evaluate("""() => { const G = window.__game, S = G.S, w0 = S.world, o = {}; o.base = [G.numPart(), G.numStep(), G.fmtB(8.21e26)];
          for (const w of [0, 1, 3, 10]){ S.world = w; (o['w' + w] = [G.numPart(), G.numStep(), G.fmtB(8.21e26)]); } S.world = w0; return o; }""")
        check(all(v == ne['base'] for v in ne.values()) and ne['base'] == [5, 4, '821억'], f'숫자 줄이기: 세계를 잠깐 바꿔도 가장 멀리 간 부 기준 단계가 그대로다 {ne}')
        # (g) 5부 화면: HUD 전투력·권장/내 전투력·능력치·[기록] 이 같은 단위, 꼬리표
        sm = json.loads((ROOT / 'docs' / 'patch-sea' / 'sim' / 'save_musa_ind3.json').read_text(encoding='utf-8'))
        ng = await npg.evaluate(r"""(save) => { const G = window.__game, S = G.S; Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '숫자용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.refreshStats();
          for (let i = 0; i < 3; i++) G.update(0.05); G.quiet = true;
          return {world:S.world, step:G.numStep(), tag:G.numTag(), div:G.numDiv()}; }""", sm)
        await npg.wait_for_timeout(500)
        ng2 = await npg.evaluate("""() => { const G = window.__game; G.buildTab('me'); return 1; }"""); await npg.wait_for_timeout(500)
        ng3 = await npg.evaluate("""() => ({cp:document.querySelector('#cp').textContent, hp:document.querySelector('#hpnum') ? document.querySelector('#hpnum').textContent : '', tag:(document.querySelector('[data-numtag]') || {textContent:''}).textContent,
          card:(document.querySelector('.me-side .ct .tag') || {textContent:''}).textContent, pw:window.__game.power(window.__game.ST)})""")
        await npg.screenshot(path=str(OUT / '99c_숫자_5부_내정보.png'))
        cpv = unfmt(ng3['cp']) * ng['div']
        check(ng['step'] == 4 and ng['tag'] == '숫자 ÷1경' and ng3['tag'] == '숫자 ÷1경' and abs(cpv / ng3['pw'] - 1) < 0.02 and True,
              f'숫자 줄이기: 5부 화면의 #cp는 power를 ÷1경으로 줄인 글자이고 능력치 카드에 꼬리표가 붙는다 {ng} {ng3}')
        check(ng3['card'].replace(' ', '').endswith('전투력' + ng3['cp'].replace(' ', '')) or ('전투력 ' + ng3['cp']) in ng3['card'], f'숫자 줄이기: 능력치 카드 전투력이 HUD와 같은 글자 {ng3}')
        await npg.evaluate("() => { const G = window.__game; G.buildTab('raid'); }"); await npg.wait_for_timeout(500)
        ngr = await npg.evaluate("""() => { const G = window.__game, el = document.querySelector('[data-rp]') || document.querySelector('.rpow'), out = {txt:el ? el.textContent : '', ok:!!el};
          const info = G.raidInfo(0); out.rec = G.raidRecPower(info); out.pw = G.power(G.ST); out.div = G.numDiv(); out.expRec = G.fmtB(out.rec); out.expPw = G.fmtB(out.pw); return out; }""")
        check(ngr['ok'] and '권장 전투력' in ngr['txt'], f'숫자 줄이기: 레이드 칸의 권장·내 전투력이 같은 단위로 표시된다 {ngr}')
        # 레이드 칸의 숫자 두 개를 되읽어 실제 값과 맞는지(둘 다 같은 나눗셈 값)
        ngn = await npg.evaluate("""() => { const el = document.querySelector('[data-rp="0"]') || document.querySelector('[data-rp]'); if (!el) return null; const b = el.querySelector('b'), sp = el.querySelectorAll('span'); return {rec:b ? b.textContent : '', mine:sp[1] ? sp[1].textContent : ''}; }""")
        check(bool(ngn) and bool(ngn['rec']) and bool(ngn['mine']), f'숫자 줄이기: 레이드 칸에서 권장·내 전투력 글자를 읽었다 {ngn}')
        if ngn:
            mm = ngn['mine'].replace('내', '').replace('✓', '').replace('↓', '').strip()
            recv, minev = unfmt(ngn['rec']) * ngr['div'], unfmt(mm) * ngr['div']
            check(abs(minev / ngr['pw'] - 1) < 0.03, f'숫자 줄이기: 레이드 칸의 내 전투력 글자가 실제 전투력을 ÷1경으로 줄인 값이다 {ngn} 실제 {ngr["pw"]:.3e}')
        await npg.screenshot(path=str(OUT / '99d_숫자_5부_레이드.png'))
        # 허수아비 기준표·결과(같은 단위)
        await npg.evaluate("""() => { const G = window.__game; G.buildTab('raid'); const b = document.querySelector('[data-rv="dummy"]'); if (b) b.click(); }"""); await npg.wait_for_timeout(500)
        nh = await npg.evaluate("""() => [...document.querySelectorAll('[data-dt], [data-ht]')].map(e => e.textContent)""")
        await npg.screenshot(path=str(OUT / '99d2_숫자_5부_허수아비칸.png'))
        check(len(nh) in (5, 7, 12) and all('피해' in x and '이상' in x for x in nh) and any('억' in x for x in nh) and not re.search(r'\d(조|경|해|자|양)', ''.join(nh)), f'숫자 줄이기: 허수아비 등급 기준도 줄인 숫자로 보인다 {nh}')
        nh2 = await npg.evaluate("""() => { const G = window.__game, S = G.S; S.dummy.day = ''; S.dummy.n = 0; S.presetMode = 'off'; G.quiet = false; G.hideModal(); const st = G.startDummy(); for (let i = 0; i < 30; i++) G.update(0.05); return [st, !!(G.raid && G.raid.info.dummy)]; }""")
        await npg.wait_for_timeout(600)
        await npg.screenshot(path=str(OUT / '99e_숫자_5부_허수아비.png'))
        nh3 = await npg.evaluate("""() => { const G = window.__game; if (G.raid){ G.raid.time = 0; for (let i = 0; i < 400 && G.raid; i++) G.update(0.05); } return {txt:document.querySelector('#mBody') ? document.querySelector('#mBody').textContent : ''}; }""")
        await npg.wait_for_timeout(400)
        await npg.screenshot(path=str(OUT / '99f_숫자_5부_허수아비결과.png'))
        check(nh2[1] and '넣은 피해' in nh3['txt'] and '억' in nh3['txt'] and not re.search(r'\d(조|경|해|자|양)', nh3['txt'].split('넣은 피해')[1][:14]), f'숫자 줄이기: 5부 허수아비 결과의 피해가 억 단위로 줄어 보인다 {nh3["txt"][:60]}')
        await npg.evaluate("() => { const G = window.__game; G.quiet = true; G.hideModal(); }")
        await npg.wait_for_timeout(300)
        # 다른 용사 정보: 내 기준으로 줄임
        nu = await npg.evaluate("""() => { const G = window.__game; G.showUserInfo({name:'다른용사', cls:'musa', level:300, world:4, rd:G.dpsOf(G.ST) * 1.1, maxHp:G.ST.maxHp * 0.9, q:10}); return document.querySelector('#mBody').textContent + '|' + G.fmtB(G.dpsOf(G.ST) * 1.1) + '|' + G.fmtB(G.ST.maxHp * 0.9); }""")
        pu = nu.split('|')
        check(pu[1] in pu[0] and pu[2] in pu[0], f'숫자 줄이기: 다른 용사 정보 창의 싸움 숫자는 내 기준으로 줄인다 {pu[1:]}')
        await npg.screenshot(path=str(OUT / '99g_숫자_다른용사.png'))
        await npg.evaluate("() => window.__game.hideModal()")
        # 새 부 알림(까치) 1회
        nn = await npg.evaluate("""() => { const G = window.__game; G.quiet = true; const had = G.notiList().map(N => N.k).includes('num'); const N = G.NOTI.find(x => x.k === 'num');
          const lines = N.lines().join(' '); G.quiet = false; G.hideModal(); G.notiShow(N); const shown = !!document.querySelector('#inh'); const sayT = document.querySelector('#inh') ? document.querySelector('#inh').textContent : '';
          return {had, hasLines:lines.includes('1경'), shown, after:G.notiList().map(x => x.k).includes('num'), say:sayT.slice(0, 60)}; }""")
        await npg.wait_for_timeout(600)
        await npg.screenshot(path=str(OUT / '99h_숫자_새부알림.png'))
        await npg.evaluate("() => { const G = window.__game; const b = document.querySelector('#notiLater, #inhOk, #inh .inh-btns button'); if (b) b.click(); document.querySelector('#inh') && document.querySelector('#inh').remove(); G.quiet = true; }")
        check(nn['had'] and nn['hasLines'] and nn['shown'] and not nn['after'], f'숫자 줄이기: 5부에서 까치 알림이 한 번 뜨고(본 뒤엔 목록에서 빠짐) 설명에 ÷1경이 있다 {nn}')
        # (f) 끄기·기기 설정 저장·캐릭터 저장엔 새 칸 없음
        nf = await npg.evaluate("""() => { const G = window.__game, S = G.S, o = {}; G.setNumOn(false); o.off = [G.numStep(), G.fmtB(8.21e26) === G.fmt(8.21e26), G.numTag(), localStorage.getItem(G.NUM_KEY)];
          G.buildTab('me'); o.tagGone = !document.querySelector('[data-numtag]'); const ks = Object.keys(S); o.keys = ks.filter(k => /^num/i.test(k)); o.noti = Object.keys(S.noti.seen); o.inSave = JSON.stringify(S).includes('samhan-num'); G.setNumOn(true); return o; }""")
        check(nf['off'] == [0, True, '', '0'] and nf['tagGone'] and not nf['keys'] and not nf['inSave'], f'숫자 줄이기: 끄면 fmt와 똑같고 꼬리표가 사라지며, 캐릭터 저장에 새 칸이 없다 {nf}')
        # [정보] 켬/끔 단추
        await npg.evaluate("() => window.__game.buildTab('rec')"); await npg.wait_for_timeout(400)
        ni = await npg.evaluate("""() => { const bs = [...document.querySelectorAll('[data-num]')]; const o = {n:bs.length, pressed:bs.map(b => b.getAttribute('aria-pressed')), note:document.querySelector('#numNote').textContent};
          bs.find(b => b.dataset.num === '0').click(); o.afterOff = [window.__game.numOn, localStorage.getItem(window.__game.NUM_KEY), document.querySelector('#numNote').textContent.includes('원래 숫자')]; return o; }""")
        await npg.screenshot(path=str(OUT / '99i_숫자_정보_끔.png'))
        check(ni['n'] == 2 and ni['pressed'] == ['true', 'false'] and '1경' in ni['note'] and ni['afterOff'] == [False, '0', True], f'숫자 줄이기: [정보]에 켬/끔 단추가 있고(기본 켬) 누르면 기기 설정이 바뀐다 {ni}')
        # 다시 열어도 기기 설정이 남아 있다 → 켜서 확인
        await npg.goto(URL); await npg.wait_for_timeout(1200)
        nr = await npg.evaluate("() => [window.__game.numOn, localStorage.getItem(window.__game.NUM_KEY)]")
        check(nr == [False, '0'], f'숫자 줄이기: 다시 열어도 끔 설정이 남아 있다 {nr}')
        await npg.evaluate("() => window.__game.setNumOn(true)")
        nr2 = await npg.evaluate("() => localStorage.getItem(window.__game.NUM_KEY)")
        check(nr2 == '1', f'숫자 줄이기: 켜면 기기 설정이 1로 저장된다 {nr2}')
        await ctxN.close()

        # ── 주간 대요괴 혼자 모드(서버가 없을 때·claude.ai): 「내 계정 대요괴」 ──
        ctxW = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        await ctxW.add_init_script(MOCK_CLAUDE % 'null')
        wpg = await ctxW.new_page()
        watch(wpg, errors, '대요괴 혼자 ')
        await wpg.goto(URL); await wpg.wait_for_selector('#lg-id')
        await signup(wpg, 'wbsolo', 'abcd', '대요괴혼', 'sulsa')
        await wpg.evaluate("() => { const G = window.__game; G.quiet = true; G.noFork = true; G.noInh = true; G.wbForce = true; }")
        wa = await wpg.evaluate("""async () => { const G = window.__game; const closed = !G.wbOpen() ? 'x' : 'open'; const v = await G.wbRefresh(true);
          return {closed, src: v.src, sum: v.sum, target: v.target, boss: v.boss, want: G.wbBossIdx(G.wbDevWk()), left: v.left, can: G.wbCan()}; }""")
        check(wa['src'] == 'solo' and wa['sum'] == 0 and wa['target'] == 1000 and wa['boss'] == wa['want'] and wa['left'] == 3 and wa['can'] == '',
              f'대요괴 혼자 모드: 서버가 없으면 「내 계정 대요괴」(목표 1000 × 1명, 3번 남음)로 열린다 {wa}')
        # 점수 계산: 쓰러뜨리면 100 + 남은 초 × 0.5(최대 +20), 못 쓰러뜨리면 깎은 몫(최대 99)
        ws = await wpg.evaluate("""() => { const G = window.__game, f = (win, time, endBoss) => { const r = G.wbScore({win, time, limit: 60, endBoss}); return [r.score, r.secs]; };
          return [f(true, 60, 0), f(true, 30, 0), f(true, 1, 0), f(true, 0, 0), f(false, 0, 0.2), f(false, 0, 0.004), f(false, 0, 1), f(false, 0, 0)]; }""")
        check(ws == [[120, 8], [115, 30], [100, 59], [100, 60], [80, 60], [99, 60], [0, 60], [99, 60]],
              f'대요괴 점수 계산: 쓰러뜨리면 100 + 남은 시간 × 0.5(최대 +20)·못 쓰러뜨리면 깎은 몫(최대 99)·걸린 초는 8~60 {ws}')
        # 한 판: 시작 → 보스·시간·동료 → 끝나면 점수 기록·엽전·보석
        wf = await wpg.evaluate("""async () => { const G = window.__game, S = G.S; const g0 = S.gems, c0 = S.gold; const B = G.WB_BOSS[G.wbBossIdx(G.wbDevWk())];
          const ok = G.startWb(); const R = G.raid; const o = {ok, wb: !!(R && R.info.wb), name: R && R.boss.name, want: B.name, limit: R && R.limit, hp: R && R.boss.maxHp > 0, fit: !!(R && R.info.fit), lab: document.querySelector('#bigBtn') ? 1 : 0, can2: G.wbCan()};
          R.boss.hp = R.boss.maxHp * 0.2; G.raidEnd(false);
          for (let i = 0; i < 60 && G.raid; i++) await new Promise(r => setTimeout(r, 100));
          for (let i = 0; i < 30 && !(G.wbV && G.wbV.me.n > 0); i++) await new Promise(r => setTimeout(r, 100));
          o.sum = G.wbV.sum; o.me = G.wbV.me; o.left = G.wbV.left; o.gems = S.gems - g0; o.gold = S.gold > c0; o.rec = S.rec.wb; o.n = S.wb.n; return o; }""")
        check(wf['ok'] and wf['wb'] and wf['name'] == wf['want'] and wf['limit'] == 60 and wf['hp'] and wf['fit'] and wf['can2'] == '다른 싸움 중이에요' and wf['sum'] == 80 and wf['me']['best'] == 80 and wf['left'] == 2 and wf['gems'] > 0 and wf['gold'] and wf['rec'] == 1 and wf['n'] == 1,
              f'대요괴 한 판: 이번 주 보스와 60초 싸움 → 끝나면 80점 기록·엽전·보석 {wf}')
        # 하루 3번(캐릭터)·계정 6번(기기 날짜): 가짜 캐릭터 둘이 3번·2번 → 계정 한도(6)로 막힘
        wl = await wpg.evaluate("""() => { const G = window.__game, cid = G.session.cid, o = {}; for (const [c, n] of [['fake2', 3], ['fake3', 2]]){ G.session.cid = c; for (let i = 0; i < n; i++) G.wbSoloHit(50); }
          G.session.cid = cid; const v = G.wbSoloView(); o.left = v.left; o.leftC = v.leftC; o.target = v.target; return o; }""")
        check(wl['left'] == 0 and wl['leftC'] == 2 and wl['target'] == 3000, f'대요괴 혼자 모드: 한 계정 하루 6번 한도(캐릭터는 2번 남았어도 막힘), 목표는 친 캐릭터 수만큼 {wl}')
        # 다음 날(기록의 날짜를 어제로): 이번 주 합은 남고 횟수만 돌아온다 → 캐릭터마다 하루 3번
        await wpg.evaluate("""() => { const G = window.__game; for (const k of Object.keys(localStorage)) if (k.includes('samhan-wb-')){ const d = JSON.parse(localStorage.getItem(k)); d.acc.day = '1999-1-1'; for (const c of Object.values(d.chars)) c.day = '1999-1-1'; delete d.chars.fake2; delete d.chars.fake3; localStorage.setItem(k, JSON.stringify(d)); } G.wbV = null; G.S.wb.n = 0; G.S.wb.day = '1999-1-1'; }""")
        w3 = await wpg.evaluate("""async () => { const G = window.__game, out = []; await G.wbRefresh(true); out.push(G.wbV.left);
          for (let i = 0; i < 3; i++){ G.startWb(); G.raid.boss.hp = G.raid.boss.maxHp * 0.2; G.raidEnd(false); for (let k = 0; k < 60 && G.raid; k++) await new Promise(r => setTimeout(r, 100)); for (let k = 0; k < 20 && G.wbV.left > 2 - i; k++) await new Promise(r => setTimeout(r, 100)); out.push(G.wbV.left); }
          return {out, can: G.wbCan(), sum: G.wbV.sum}; }""")
        check(w3['out'] == [3, 2, 1, 0] and w3['can'] == '오늘은 다 쳤어요' and w3['sum'] == 320, f'대요괴 혼자 모드: 캐릭터마다 하루 3번(기기 날짜), 다 치면 「오늘은 다 쳤어요」 {w3}')
        # 단계 보상: 합 320 ≥ 250(= 1000의 25%) → 받기 한 번, 두 번째는 못 받음, 기록에 남음
        wc = await wpg.evaluate("""async () => { const G = window.__game, S = G.S, g0 = S.gems; const a = await G.wbClaim(25), b = await G.wbClaim(25), c = await G.wbClaim(50);
          return {a, b, c, gems: S.gems - g0, got: G.wbSoloLoad().chars[G.session.cid].got}; }""")
        check(wc['a'] and wc['b'] is None and wc['c'] is None and wc['gems'] == 500 and wc['got'] == 1, f'대요괴 단계 보상(혼자 모드): 25%는 한 번만(보석 500), 아직 못 채운 50%는 못 받음 {wc}')
        # claude.ai 저장 흉내: 기록이 개인 저장소에 올라가고, 새 기기(빈 저장)에서 같은 기록을 이어 받는다 + 소식은 room으로
        await wpg.wait_for_timeout(300)
        wst = await wpg.evaluate("() => ({keys: Object.keys(window.__store).filter(k => k.includes('samhan-wb-')), emitted: window.__emitted.filter(e => e[0] === 'wb').length, last: (window.__emitted.filter(e => e[0] === 'wb').pop() || [])[1]})")
        check(len(wst['keys']) == 1 and wst['emitted'] == 4 and wst['last'] and wst['last']['s'] == 80, f'대요괴 혼자 모드: Claude 저장소에 내 계정 기록이 올라가고 room에 소식이 나간다 {wst}')
        await wpg.evaluate("() => { const G = window.__game; G.hideModal(); G.closePage(); G.buildTab('raid'); document.querySelector('[data-rv=\"wb\"]').click(); }"); await wpg.wait_for_timeout(600)
        await wpg.screenshot(path=str(OUT / '97_대요괴_혼자모드.png'))
        wtxt = await wpg.inner_text('#wbBox')
        wh = await wpg.evaluate("() => document.querySelector('#wbBox').innerHTML")   # 긴 안내는 「?」 말풍선 안에 접혀 있다
        check('내 계정' in wtxt and '320 / 1,000' in wtxt and '혼자 모드' in wh, f'대요괴 화면(혼자 모드): 「내 계정」 합계와 안내가 보인다 {wtxt!r}')
        # 환생 전(열리지 않음)에는 [대요괴] 칸이 없다
        wcl = await wpg.evaluate("() => { const G = window.__game; G.wbForce = false; G.closePage(); G.buildTab('raid'); const r = [...document.querySelectorAll('[data-rv]')].map(b => b.dataset.rv); G.wbForce = true; return r; }")
        check('wb' not in wcl and 'tb' in wcl, f'대요괴: 환생 전에는 [대요괴] 칸이 없다 {wcl}')
        await ctxW.close()
        # 6부 틀 ①(2026-11-29): 「마지막 땅」을 보는 곳을 이름 붙은 값(SUMI_W·inSumiUp·part5Done·LAND_END·ENDLESS_W)으로 정리 · 이야기 판 10 · 끝없는 신화 횟수 칸(quest.myth) · 저장 판 6.
        #   새 땅·새 이야기가 아직 없으니 결과는 예전과 똑같아야 한다: (a) 경지·초월·시험·탑·끝없는 신화 잡몹 열림이 옛 식과 같다 (b) 끝없는 신화를 하던 저장이 번호·글 그대로 남는다 (c) 상수 값
        #   「WORLD_MAX를 11로 올린 가짜 환경」(LV_CAP에 한 칸 더한 임시 사본)에서도 (가) 조건들이 안 움직인다(시험에서만 — 게임 코드에는 안 남김)
        #   [2026-11-29 갱신 — 6부 버들골(세계 11, 91~95장)이 들어와 「새 땅이 아직 없다」는 전제가 바뀜] 기대값을 이렇게 고쳤다(시험이 약해진 게 아니라 게임이 바뀐 것):
        #     · 이야기 수 347 → 370(91~95장 23개). 「이야기 끝」 번호는 5부 끝 PART5_END(347)·6부 첫 땅 끝 PART6A_END(370) 둘 — 옛 식의 347은 PART5_END로
        #     · 땅 표: 수미산(10)=347 한 줄 → 수미산 347 · 버들골(11) 370 두 줄. 끝없는 신화 땅(ENDLESS_W) 10 → 11, 세계 최대(WORLD_MAX) 10 → 11 (가짜 환경은 11 → 12)
        #     · 옛 판(9) 저장에서 끝없는 신화를 하던 용사(main = 347 + k)는 이제 91장 첫 퀘스트로 돌아오고 깬 횟수 k는 quest.myth에 그대로 남는다 → 95장을 마친 뒤에야 끝없는 신화 k+1번째
        #     · 옛 식 격자는 「수미산 이상은 같은 규칙, 잡몹 덜기만 그 땅의 이야기 끝 번호 기준」으로 일반화(세계 10~: LAND_END 표)
        #   [2026-11-30 갱신 — 6부 독뫼산성(세계 12, 96~99장)이 들어와 마지막 땅이 한 칸 더 늘어남] 기대값을 이렇게 고쳤다(게임이 바뀐 것이지 시험이 약해진 게 아님):
        #     · 이야기 수 370 → 386(96~99장 16개). 「이야기 끝」 번호가 셋 — 5부 끝 347 · 버들골 끝 370 · 독뫼산성 끝 386(PART6B_END)
        #     · 땅 표 두 줄 → 세 줄(10 347 · 11 370 · 12 386). 끝없는 신화 땅(ENDLESS_W) 11 → 12(임시 — 눈벌이 들어오면 13), 세계 최대(WORLD_MAX) 11 → 12 (가짜 환경은 12 → 13)
        #     · 격자 이야기 번호에 385·386, 세계에 12(가짜 환경은 13까지)를 더해 새 땅도 같은 규칙으로 견줌(상태 수 2592 → 4032, 가짜 3024 → 4608)
        #   [2026-11-30 갱신 2 — 6부 눈벌(세계 13, 100~104장)이 들어와 6부가 끝남] 기대값을 이렇게 고쳤다(게임이 바뀐 것이지 시험이 약해진 게 아님):
        #     · 이야기 수 386 → 407(100~104장 21개). 「이야기 끝」 번호가 넷 — 5부 끝 347 · 버들골 끝 370 · 독뫼산성 끝 386 · 눈벌 끝 407(PART6_END)
        #     · 땅 표 세 줄 → 네 줄(10 347 · 11 370 · 12 386 · 13 407). 끝없는 신화 땅(ENDLESS_W) 12 → 13(임시 — 7부가 들어오면 옮김), 세계 최대(WORLD_MAX) 12 → 13 (가짜 환경은 13 → 14)
        #     · 격자 이야기 번호에 406·407, 세계에 13(가짜 환경은 14까지)을 더해 새 땅도 같은 규칙으로 견줌(상태 수 4032 → 5760, 가짜 4608 → 6480)
        FRAME1 = r"""(arg) => {
          const [save, fake] = arg, G = window.__game, S = G.S, keep = JSON.stringify(S), L = G.MAIN_Q.length, P5 = G.PART5_END, LE = {10:G.PART5_END, 11:G.PART6A_END, 12:G.PART6B_END, 13:G.PART6_END}, EW = G.ENDLESS_W, o = {bad:[]};
          G.quiet = true; G.noFork = true; G.noInh = true; G.luck = 0.99;
          const eq = (a, b, ...tag) => { if (JSON.stringify(a) !== JSON.stringify(b) && o.bad.length < 6) o.bad.push([tag, a, b]); };
          // (c) 이름 붙은 값
          o.c = {sumiW:G.SUMI_W, sumiCap:G.SUMI_CAP, endless:G.ENDLESS_W, sv:G.STORY_SV, svEnd:G.SV_END[9], p5:G.PART5_END, mythSv:G.MYTH_SV, wmax:G.WORLD_MAX, build:G.SAVE_BUILD_, land:Object.keys(G.LAND_END).join(), landV:G.LAND_END[10],
            landV2:G.LAND_END[11], landV3:G.LAND_END[12], landV4:G.LAND_END[13], p6a:G.PART6A_END, p6b:G.PART6B_END, p6:G.PART6_END, len:L, p6story:G.MAIN_Q.slice(G.PART5_END, G.PART6A_END).every(q => q.ch >= 91 && q.ch <= 95), p6bstory:G.MAIN_Q.slice(G.PART6A_END, G.PART6B_END).every(q => q.ch >= 96 && q.ch <= 99), p6cstory:G.MAIN_Q.slice(G.PART6B_END, G.PART6_END).every(q => q.ch >= 100 && q.ch <= 104),
            up:[0, 9, 10, 11, 16].map(w => G.inSumiUp(w)), story:G.MAIN_Q.slice(0, G.PART5_END).every(q => q.ch <= 90) && G.MAIN_Q.slice(G.PART5_END).every(q => q.ch >= 91), dq:G.defaultState().quest.myth, db:G.defaultState().saveBuild, dsv:G.defaultState().quest.sv};
          // (a) 옛 식과 새 값을 격자로 견준다 — 세계 0~13(가짜 환경은 14까지). 수미산 이상(w ≥ 10)은 모두 같은 규칙이고, 잡몹 덜기만 그 땅 이야기 끝 번호(LE: 10 → 347, 11 → 370, 12 → 386, 13 → 407)를 넘었을 때(없는 땅은 1)
          const OLD = {realm:(w, lv) => w >= 10 && lv >= 700, gate:(w, lv, tl) => w >= 10 && lv >= 700 ? Math.max(lv, 700 + tl) : lv, trans:(w, m) => w >= 10 && m >= 347, field:(w, m, st) => w >= 10 && LE[w] != null && m >= LE[w] && st > 40 ? 0.2 : 1,
            tower:(w, lv, tw) => w >= 10 && lv >= 600 && tw >= 500 ? 600 : w >= 8 ? 500 : w >= 5 ? 400 : 300};
          const TR = G.REALM_TRIALS.map((_, k) => k), RD = G.TRANS_RAIDS.map((_, k) => k);
          let n = 0;
          for (const w of (fake ? [0, 4, 8, 9, 10, 11, 12, 13, 14] : [0, 4, 8, 9, 10, 11, 12, 13])) for (const lv of [100, 600, 699, 700]) for (const tl of [0, 40, 100]) for (const m of [0, 346, 347, 354, 369, 370, 385, 386, 406, 407]) for (const st of [1, 40, 41]) for (const tw of [0, 500]) {
            S.world = w; S.level = lv; S.trans.lv = tl; S.quest.main = m; S.stage = st; S.tower.best = tw; n++;
            const ew = w;
            const exp = [OLD.realm(ew, lv), OLD.gate(ew, lv, tl), OLD.trans(ew, m), OLD.field(ew, m, st), OLD.tower(ew, lv, tw), TR.map(k => OLD.realm(ew, lv) && tl >= G.REALM_TRIALS[k].dan), RD.map(k => OLD.trans(ew, m) && lv >= G.TRANS_RAIDS[k].lv)];
            const got = [G.transRealmOpen(), G.gateLv(), G.transOpen(), G.fieldLateK(), G.towerCap(), TR.map(k => G.trialOpen(k)), RD.map(k => G.transRaidOpen(k))];
            eq(got, exp, 'grid', w, lv, tl, m, st, tw);
          }
          o.n = n; S.world = 10; S.level = 700; S.trans.lv = 0; S.quest.main = L; S.stage = 1; S.tower.best = 0;
          const W2 = G.ENDLESS_W, CAP2 = G.LV_CAP[W2];   // 끝없는 신화를 하는 땅(지금 눈벌 13)과 그 땅 만렙(700)
          // (b) 저장 읽기: 이야기 판 9 저장이 10으로 오르고 끝없는 신화 횟수는 myth로, 번호·글·보상은 그대로
          const mk = f => { const raw = JSON.parse(JSON.stringify(save)); f(raw); return G.mergeState(raw); };
          const qv = ms => [ms.quest.main, ms.quest.myth, ms.quest.sv];
          const mq = ms => { Object.assign(S.quest, ms.quest); S.quest.main = L; const q = G.mainQuest(); return [q.t, q.k, q.n, q.gems, q.ts || 0, q.ch, q.i]; };   // 이야기(91~104장)를 모두 마친 뒤(main = 이야기 끝)의 끝없는 신화 글
          const wantMyth = k => ['끝없는 신화 ' + k, 's' + EW, (S.best['s' + EW] || 0) + 2, k >= 5 ? 500 : 5000 + 300 * k,   // 목표 단계 n = 받는 순간의 최고 단계 + 2(7부 틀 ②-가 — 예전엔 40 + 2k)
             k >= 5 ? G.TRANS.questGive : 0, -1, L + k - 1];
          o.myth = [];
          for (const k of [0, 1, 4, 5, 12, 109]){
            const ms = mk(r => { r.world = 10; r.quest.sv = 9; r.quest.main = P5 + k; delete r.quest.myth; });
            eq(qv(ms), [P5, k, G.STORY_SV], '끝없는 신화 판 옮기기(91장 첫 퀘스트로 돌아오고 횟수는 myth에)', k); eq([G.MAIN_Q[ms.quest.main].ch, G.MAIN_Q[ms.quest.main].t], [91, '사람의 땅으로'], '옮긴 뒤 첫 퀘스트', k);
            eq(mq(ms), wantMyth(k + 1), '끝없는 신화 글(95장을 마친 뒤)', k);
            const re = G.mergeState(JSON.parse(JSON.stringify(S)));   // 저장했다 다시 불러와도 그대로
            eq([re.quest.main, re.quest.myth, re.quest.sv], [L, k, G.STORY_SV], '다시 불러오기', k); o.myth.push(k);
          }
          // 5부 도중 저장(이야기 300번·세계 9): 번호·글 그대로, myth 0
          { const ms = mk(r => { r.world = 9; r.quest.sv = 9; r.quest.main = 300; }); Object.assign(S.quest, ms.quest); const q = G.mainQuest(); eq([qv(ms), q.t, q.ch, q.i], [[300, 0, G.STORY_SV], G.MAIN_Q[300].t, G.MAIN_Q[300].ch, 300], '5부 도중'); }
          // 5부 이야기(347)를 막 끝낸 9판 저장은 91장 첫 퀘스트 「사람의 땅으로」에서 시작(깬 횟수 0), 99장을 마치면 끝없는 신화 1번째
          { const ms = mk(r => { r.world = 10; r.quest.sv = 9; r.quest.main = P5; }); eq([qv(ms), G.MAIN_Q[ms.quest.main].t, mq(ms)], [[P5, 0, G.STORY_SV], '사람의 땅으로', wantMyth(1)], '5부 끝 직후'); }
          // 8판 이하는 예전처럼 횟수를 버린다(myth 0): 4부 끝 뒤 끝없는 신화를 하던 저장 → 68장 첫 퀘스트
          { const ms = mk(r => { r.world = 7; r.quest.sv = 8; r.quest.main = G.PART4_END + 40; }); eq([qv(ms), G.MAIN_Q[ms.quest.main].t], [[G.PART4_END, 0, G.STORY_SV], '천축으로'], '8판 → 10판'); }
          // 새 판(10) 저장은 그대로, 깨진 myth는 0 이상 정수로
          { const a = mk(r => { r.world = 0; r.quest.sv = 10; r.quest.main = 100; r.quest.myth = 7; }), b = mk(r => { r.quest.sv = 10; r.quest.main = L; r.quest.myth = 12; }); eq([qv(a), qv(b)], [[100, 7, 10], [L, 12, 10]], '새 판 저장');
            const bad = [-5, 3.7, 'x', null, 1e3].map(v => mk(r => { r.quest.sv = 10; r.quest.main = L; r.quest.myth = v; }).quest.myth); eq(bad, [0, 3, 0, 0, 1000], 'myth 걸러내기'); }
          // migrateStory(옛 판을 지금 판으로 올리는 두 번째 길)도 같은 결과
          S.quest.sv = 9; S.quest.main = P5 + 5; S.quest.myth = 0; G.migrateStory(); eq([S.quest.main, S.quest.myth, S.quest.sv], [P5, 5, G.STORY_SV], 'migrateStory');
          S.quest.sv = 8; S.quest.main = P5 + 5; S.quest.myth = 0; G.migrateStory(); eq([S.quest.main, S.quest.myth, S.quest.sv], [G.PART4_END, 0, G.STORY_SV], 'migrateStory 8판');
          // 받기: 이야기가 남았으면 main +1, 다 깼으면 myth +1(번호·보석·조각은 예전과 같은 줄) — 시작은 끝없는 신화 6번째(myth 5)
          Object.assign(S, JSON.parse(keep)); S.world = W2; S.level = CAP2; S.best['s' + W2] = 99999; S.best['l' + W2] = CAP2; S.trans.shard = 0; S.gems = 0;
          S.quest.sv = G.STORY_SV; S.quest.main = L - 1; S.quest.myth = 5;
          const row = []; for (let i = 0; i < 4; i++){ const q = G.mainQuest(), g0 = S.gems, s0 = S.trans.shard; S.best['s' + W2] = Math.max(S.best['s' + W2], q.n); const ok = G.claimMain(); row.push([ok, q.t, S.gems - g0, S.trans.shard - s0, S.quest.main, S.quest.myth, G.mainQuest().t]); }
          eq(row, [[true, G.MAIN_Q[L - 1].t, G.MAIN_Q[L - 1].gems, G.MAIN_Q[L - 1].ts || 0, L, 5, '끝없는 신화 6'], [true, '끝없는 신화 6', 500, 1, L, 6, '끝없는 신화 7'], [true, '끝없는 신화 7', 500, 1, L, 7, '끝없는 신화 8'], [true, '끝없는 신화 8', 500, 1, L, 8, '끝없는 신화 9']], '받기');
          // 시험이 main을 이야기 수 위로 두는 옛 방식(main = 347 + k)도 같은 번호: k = myth + (main − 347) + 1
          S.quest.myth = 3; S.quest.main = L + 4; eq([G.mythDone(), G.mainQuest().t], [7, '끝없는 신화 8'], '옛 방식 main 넘김');
          // 경지 저장(Lv.700 · 경지 0 / 40 / 100단, 이야기 끝) · Lv.699: 열림·문·탑·시험
          o.realm = [];
          for (const [lv, tl] of [[700, 0], [700, 40], [700, 100], [699, 40]]){
            const ms = mk(r => { r.world = 10; r.level = lv; r.stage = 60; r.maxStage = 60; r.quest.sv = 9; r.quest.main = P5 + 2; r.trans = Object.assign(G.defaultState().trans, {lv:tl}); r.tower = Object.assign(G.defaultState().tower, {best:500}); });
            Object.assign(S, ms); const open = lv >= 700;
            eq([S.trans.lv, G.transRealmOpen(), G.transOpen(), G.gateLv(), G.fieldLateK(), G.towerCap(), TR.map(k => G.trialOpen(k)), +G.realmMul().toFixed(4), S.quest.main, S.quest.myth],
               [tl, open, true, open ? 700 + tl : lv, 0.2, 600, TR.map(k => open && tl >= G.REALM_TRIALS[k].dan), +(1 + 0.003 * tl).toFixed(4), P5, 2], '경지 저장', lv, tl); o.realm.push([lv, tl]);
          }
          Object.assign(S, JSON.parse(keep));
          return o; }"""
        ctxF = await browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2)
        fpg = await ctxF.new_page()
        watch(fpg, errors, '틀① ')
        await fresh(fpg)
        await signup(fpg, 'frame1', 'abcd', '틀일용사')
        await fpg.wait_for_timeout(500)
        fsave = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        f1 = await fpg.evaluate(FRAME1, [fsave, False])
        fc = f1['c']
        check(fc['sumiW'] == 10 and fc['sumiCap'] == 700 and fc['endless'] == 13 and fc['sv'] == 10 and fc['svEnd'] == 347 and fc['p5'] == 347 and fc['p6a'] == 370 and fc['p6b'] == 386 and fc['p6'] == 407 and fc['len'] == 407 and fc['mythSv'] == 9 and fc['wmax'] == 13 and fc['build'] == 6 and fc['dq'] == 0 and fc['db'] == 6 and fc['dsv'] == 10,
              f"틀 ①: 수미산 번호 10 · 수미산 만렙 700 · 끝없는 신화 땅 13(눈벌) · 세계 최대 13 · 이야기 판 10 · 판 끝(9판) 347 · 5부 끝 347 · 6부 첫 땅 끝 370 · 둘째 땅 끝 386 · 셋째 땅 끝(6부 끝) 407 = 이야기 수 · 저장 판 6 · 새 칸 myth 기본 0 {fc}")
        check(fc['up'] == [False, False, True, True, True] and fc['land'] == '10,11,12,13' and fc['landV'] == 347 and fc['landV2'] == 370 and fc['landV3'] == 386 and fc['landV4'] == 407 and fc['story'] and fc['p6story'] and fc['p6bstory'] and fc['p6cstory'],
              f"틀 ①: 「수미산 이상」은 10 이상(9는 아님) · 땅별 이야기 끝 표는 수미산 347·버들골 370·독뫼산성 386·눈벌 407 네 줄 · 5부 끝 앞은 90장 이하 이야기, 뒤는 91~95장(버들골)·96~99장(독뫼산성)·100~104장(눈벌) {fc['up']} {fc['land']} {fc['story']} {fc['p6story']} {fc['p6bstory']} {fc['p6cstory']}")
        check(f1['n'] == 5760, f"틀 ①: 옛 식과 견준 상태 수(8세계 × 4레벨 × 3경지 × 10이야기 번호 × 3단계 × 2탑) {f1['n']}")
        check(not f1['bad'], f"틀 ①: 경지·초월·시험·탑·잡몹 덜기의 열림 값(세계 0~13 × 레벨 × 경지 단 × 이야기 번호 × 단계 × 탑 층)이 옛 식(수미산 이상은 같은 규칙, 잡몹 덜기는 땅 이야기 끝 번호 기준)과 모두 같고, 끝없는 신화 판 옮기기·번호·글·받기·경지 저장이 그대로다 {f1['bad']}")
        # 화면: 끝없는 신화 중인 용사의 퀘스트 카드 번호(myth 11 → 「끝없는 신화 12」), 한 번 받으면 13
        await fpg.evaluate("() => { const G = window.__game, S = G.S; G.quiet = true; G.closePage(); S.world = G.ENDLESS_W; S.level = G.LV_CAP[G.ENDLESS_W]; S.best['s' + G.ENDLESS_W] = 99999; S.quest.main = G.MAIN_Q.length; S.quest.myth = 11; S.quest.tut = -1; G.update(0.05); G.render(); }")
        await tab(fpg, 'quest'); await fpg.wait_for_timeout(500)
        qn0 = await fpg.inner_text('#mqNo'); qt0 = await fpg.inner_text('#mqTitle')
        await fpg.evaluate("() => { const G = window.__game, S = G.S; S.best['s' + G.ENDLESS_W] = Math.max(S.best['s' + G.ENDLESS_W], G.mainQuest().n); G.claimMain(); }"); await fpg.wait_for_timeout(500)
        qn1 = await fpg.inner_text('#mqNo'); qt1 = await fpg.inner_text('#mqTitle')
        check(qn0 == '끝없는 신화 12' and qt0 == '끝없는 신화 12' and qn1 == '끝없는 신화 13' and qt1 == '끝없는 신화 13', f"틀 ①: [퀘스트] 카드의 끝없는 신화 번호가 myth에서 이어지고 받으면 하나 오른다 {qn0}/{qt0} → {qn1}/{qt1}")
        await fpg.evaluate("() => { const G = window.__game; G.closePage(); }")
        await ctxF.close()
        # 가짜 환경: LV_CAP에 한 칸(다음 땅 자리)을 더해 WORLD_MAX를 14로 올린 임시 사본 — (가) 조건·끝없는 신화 땅이 안 움직이고, 세계 14도 수미산 이상으로 셈한다(6부 눈벌이 들어와 13 → 14로 한 칸 올림)
        html = (ROOT / 'index.html').read_text(encoding='utf-8')
        cap_old = 'const LV_CAP = [100, 200, 300, 400, 500, 516, 533, 550, 566, 583, 700, 633, 666, 700];'
        assert cap_old in html, 'LV_CAP 줄이 바뀌었어요 — 틀 ① 가짜 환경 시험을 고쳐 주세요'
        fake_path = OUT / '_wmax11.html'
        fake_path.write_text(html.replace(cap_old, cap_old.replace('666, 700];', '666, 700, 720];')), encoding='utf-8')
        ctxG = await browser.new_context(viewport={'width': 390, 'height': 844})
        gpg = await ctxG.new_page()
        watch(gpg, errors, '틀① 가짜11 ')
        fake_url = fake_path.as_uri() + '?simtest'
        await gpg.goto(fake_url); await gpg.evaluate("() => { try { localStorage.clear(); sessionStorage.clear(); } catch (e) {} Storage.prototype.setItem = function(){}; }"); await gpg.goto(fake_url); await gpg.wait_for_timeout(800)
        f2 = await gpg.evaluate(FRAME1, [fsave, True])
        fc2 = f2['c']
        check(fc2['wmax'] == 14 and fc2['sumiW'] == 10 and fc2['sumiCap'] == 700 and fc2['endless'] == 13 and fc2['sv'] == 10 and fc2['p5'] == 347 and fc2['p6a'] == 370 and fc2['p6b'] == 386 and fc2['p6'] == 407 and fc2['up'] == [False, False, True, True, True],
              f"틀 ① 가짜 환경(WORLD_MAX 14): 수미산 번호·만렙 700·끝없는 신화 땅(13)·5부 끝·6부 첫·둘째·셋째 땅 끝은 그대로 {fc2}")
        check(not f2['bad'] and f2['n'] == 6480, f"틀 ① 가짜 환경(WORLD_MAX 14): 같은 격자(세계 14 포함)에서 (가) 조건이 옛 식 그대로, 세계 14는 수미산과 같은 규칙(잡몹 덜기는 그 땅 줄이 없어 1)이고 끝없는 신화 글은 그대로 's13' {f2['bad']}")
        await ctxG.close()
        fake_path.unlink()

        # 6부 틈 ①(2026-12-01): Lv.700 용사가 6부 땅(버들골 상한 633 · 독뫼산성 666)에 있는 채로 저장을 다시 불러와도 레벨을 안 잃는다(레벨 깎기 틈 고침, mergeState).
        #   배경: 문은 「레벨과 700+경지 단 가운데 높은 쪽」이고, 건너기(doCross)는 레벨을 그대로 가져가 Lv.700 용사가 상한이 더 낮은 6부 땅에 서 있을 수 있다.
        #   예전엔 다시 접속할 때 레벨을 그 땅 상한(633·666)으로 깎아 공격·체력 -28%·경지 닫힘·번 경험치가 모음으로 갔다. 이제 수미산 이상 땅은 700까지 그대로 둔다.
        #   (a) Lv.700 · 경지 40단 · 경험치가 세계 10~13에서 불러온 뒤에도 그대로, 문 740 · 경지 열림 · 번 경험치가 경지로 쌓임 (b) 중간 레벨(650)·평범한 Lv.633·620은 그대로
        #   (c) 700을 넘는 값은 예전처럼 잘림(수미산 이상 700 · 그 밑 땅은 그 땅 상한) (d) 저장했다 다시 불러오기(JSON 왕복)와 건너기 직후 다시 불러오기도 그대로
        ctxH = await browser.new_context(viewport={'width': 390, 'height': 844})
        hpg = await ctxH.new_page()
        watch(hpg, errors, '틈① ')
        await fresh(hpg)
        await signup(hpg, 'gap1test', 'abcd', '틈일용사')
        await hpg.wait_for_timeout(500)
        hsave = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        GAP1 = r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          const mk = (w, lv, tl, tx, ex) => { const raw = JSON.parse(JSON.stringify(save)); raw.world = w; raw.level = lv; raw.exp = ex; raw.trans = Object.assign({}, raw.trans, {lv:tl, exp:tx}); return raw; };
          const view = ms => [ms.world, ms.level, Math.round(ms.exp), ms.trans.lv, Math.round(ms.trans.exp)];
          // (a) Lv.700 · 경지 40단 · 경지 경험치 777 · 경험치 4321 — 세계 10·11·12·13에서 불러오기
          out.keep = {}; out.gate = {}; out.open = {}; out.spill = {};
          for (const w of [10, 11, 12, 13]){
            const ms = G.mergeState(mk(w, 700, 40, 777, 4321)); out.keep[w] = view(ms);
            Object.assign(S, ms); G.refreshStats();
            out.gate[w] = G.gateLv(); out.open[w] = [G.transRealmOpen(), G.realmOn(), G.levelCap()];
            // 번 경험치가 경지로 쌓이나(모음으로 안 새나): 경지 경험치 777 → 더 커지고 모음은 그대로
            const bank0 = S.expBank || 0, tx0 = S.trans.exp, tl0 = S.trans.lv; G.gainExp(1e6, {raw:true});
            out.spill[w] = [S.trans.exp > tx0 || S.trans.lv > tl0, (S.expBank || 0) === bank0];
          }
          // (b) 중간 레벨과 평범한 레벨은 그대로
          out.mid = {}; for (const [w, lv] of [[11, 650], [12, 680], [11, 633], [11, 620], [12, 666], [12, 640]]){ out.mid[w + ':' + lv] = view(G.mergeState(mk(w, lv, 0, 0, 10))).slice(0, 2); }
          // (c) 700을 넘는 값은 잘림: 수미산 이상 700 · 그 밑 땅은 그 땅 상한(9 583 · 4 500 — 세계 0은 옛 저장 옮기기가 4로 바꾸니 뺌)
          out.over = {}; for (const w of [4, 9, 10, 11, 12, 13]) out.over[w] = G.mergeState(mk(w, 9999, 0, 0, 0)).level;
          // (d) 저장했다 다시 불러오기: 건너기로 6부 땅에 선 Lv.700 용사(경지 40단) → JSON → 불러오기. 두 번 되풀이해도 그대로
          Object.assign(S, G.mergeState(mk(10, 700, 40, 777, 4321))); S.quest.main = G.PART5_END; G.refreshStats();
          out.cross1 = [G.crossReady(), G.doCross(), S.world, S.level]; if (G.inhPending()) G.inhDo();
          let re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re1 = view(re).concat([re.best.l11]);
          Object.assign(S, re); S.quest.main = G.PART6A_END; G.refreshStats();
          out.cross2 = [G.crossReady(), G.doCross(), S.world, S.level]; if (G.inhPending()) G.inhDo();
          re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re2 = view(re).concat([re.best.l12]);
          re = G.mergeState(JSON.parse(JSON.stringify(re))); out.re3 = view(re);
          out.cap = [G.LV_CAP[11], G.LV_CAP[12], G.SUMI_CAP];
          return out; }"""
        h1 = await hpg.evaluate(GAP1, hsave)
        want = lambda w: [w, 700, 4321, 40, 777]
        check(all(h1['keep'][str(w)] == want(w) for w in (10, 11, 12, 13)),
              f"6부 틈 ①(a): Lv.700 · 경지 40단 용사가 세계 10·11·12·13에서 다시 불러와도 레벨 700 · 경험치 · 경지 40단 · 경지 경험치가 그대로(예전엔 11·12에서 633·666으로 깎임) {h1['keep']}")
        check(all(h1['gate'][str(w)] == 740 for w in (10, 11, 12, 13)) and all(h1['open'][str(w)][:2] == [True, True] for w in (10, 11, 12, 13)) and h1['open']['11'][2] == 633 and h1['open']['12'][2] == 666 and h1['cap'] == [633, 666, 700],
              f"6부 틈 ①(a): 불러온 뒤 레벨 문은 700 + 경지 40 = 740, 경지가 열려 있고(버들골 상한 633 · 독뫼산성 666은 그대로) {h1['gate']} {h1['open']}")
        check(all(h1['spill'][str(w)] == [True, True] for w in (10, 11, 12, 13)),
              f"6부 틈 ①(a): 불러온 뒤 번 경험치가 경지로 쌓이고 모음으로 새지 않는다 {h1['spill']}")
        check(h1['mid'] == {'11:650': [11, 650], '12:680': [12, 680], '11:633': [11, 633], '11:620': [11, 620], '12:666': [12, 666], '12:640': [12, 640]},
              f"6부 틈 ①(b): 650·680 같은 중간 레벨도, 평범한 Lv.633·666·620·640도 그대로 {h1['mid']}")
        check(h1['over'] == {'4': 500, '9': 583, '10': 700, '11': 700, '12': 700, '13': 700},
              f"6부 틈 ①(c): 700을 넘는 값은 예전처럼 잘림 — 수미산 이상은 700, 그 밑 땅은 그 땅 상한(9 → 583 · 4 → 500) {h1['over']}")
        check(h1['cross1'] == [True, True, 11, 700] and h1['re1'] == [11, 700, 4321, 40, 777, 700] and h1['cross2'] == [True, True, 12, 700] and h1['re2'] == [12, 700, 4321, 40, 777, 700] and h1['re3'] == [12, 700, 4321, 40, 777],
              f"6부 틈 ①(d): 건너기로 버들골 → 독뫼산성에 선 Lv.700 용사가 저장했다 불러오기를 되풀이해도 레벨 700 · 경지 40단 그대로(최고 레벨 기록도 700) {h1['cross1']} {h1['re1']} {h1['cross2']} {h1['re2']} {h1['re3']}")
        await ctxH.close()

        # 7부 틀 ②-가(2026-12-01): 만렙 800을 받을 틀만 만든다 — 새 땅·새 장비·글은 아직 없고, 지금(만렙 700) 게임과 결과가 같아야 한다(설계서 E-2 ①④⑤⑥⑬⑭ + F-4 ② · ⑤ · ⑥).
        #   (a) 이름 붙은 값: SUMI_CAP 700(못 박음, LV_CAP[10]·TRANS.realmLv와 같은 값) · LV_TOP 700 · 끝없는 신화 땅 = LAND_END의 마지막 땅(13) · 이야기 판 10 · 저장 판 6 · 눈벌 진 임시 분기 켜짐
        #   (b) 경지 열림·쌓임·레벨 문·쉼이 옛 식과 같다(세계 0~13 × 레벨 × 경지 단 96칸) · 한 단 값도 세계 10~13 모두 옛 식 그대로(설계서 E-2 ⑤의 max(700, 상한)은 6부 땅을 3배·2배 느리게 해서 안 넣음 — 6부 틈 ③)
        #   (c) 이야기의 「레벨 n 달성」 퀘스트 전부(l8~l13)가 옛 식(실제 레벨)과 같은 결과 — 모두 700 이하라 경지가 결과를 안 바꿈 · 경험치 막대 글도 같다
        #   (d) 끝없는 신화 목표 단계 = 받는 순간의 눈벌 최고 단계 + 2(이어서 센 번호·보석·조각은 그대로): 막 이야기를 마친 용사 · 받는 동안 단계가 올라가도 목표 고정 · 받으면 다음 목표 새로 정함 ·
        #       수미산에서 100번 깬 용사가 눈벌에 와도 목표가 242가 아니라 최고 단계 + 2(6부 틈 ② 해결) · 멀리 민 채 이야기를 마쳐도 한꺼번에 안 채워짐 · 저장 왕복·이상한 값·옛 저장
        #   (e) 가짜 환경(LV_CAP 끝에 800 한 칸 + 시험 안에서 눈벌 상한을 733·766·800으로 바꿔 봄 — 게임 코드엔 안 남김): 7부 중간 땅(733·766)에서 경지는 쉬고(넘친 경험치는 모음) 800에 닿으면 다시 쌓임 ·
        #       한 단 값 = 그 땅 상한 기준 그대로(800이면 Lv.800 한 레벨의 0.68배 = 700의 1.02^100배) · 레벨 퀘스트는 경지 1단 = 문 1개(700 + 단)로 지나감 · 경험치 막대 글·초월 화면 글
        #   (f) 스위치(PART7_AFTER6 · LAND_END 줄 더하기): 6부를 먼저 낼 때(true) 이야기 판 11 · 판 끝 SV_END[10] · 저장 판 7 · 눈벌 진 굳힘 · 7부 땅이 들어올 때(한 번에) 끝없는 신화 땅 16 · 눈벌 진 임시 분기 꺼짐
        ctxF2a = await browser.new_context(viewport={'width': 390, 'height': 844})
        pgF2a = await ctxF2a.new_page()
        watch(pgF2a, errors, '틀②가 ')
        await fresh(pgF2a)
        await signup(pgF2a, 'frame2a', 'abcd', '틀이가용사')
        await pgF2a.wait_for_timeout(500)
        saveF2 = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        F2A_REAL = r"""(save) => { const G = window.__game, S = G.S, o = {bad:[]}; G.quiet = true; G.noFork = true; G.luck = 0.99; const keep = JSON.stringify(S);
          const eq = (a, b, ...tag) => { if (JSON.stringify(a) !== JSON.stringify(b) && o.bad.length < 8) o.bad.push([tag, a, b]); };
          const L = G.MAIN_Q.length, P5 = G.PART5_END, EW = G.ENDLESS_W, bk = 's' + EW, hud = () => { G.updateHud(); return document.querySelector('#xpnum').textContent; };
          // (a) 이름 붙은 값
          o.c = {sumiCap:G.SUMI_CAP, lv10:G.LV_CAP[10], realmLv:G.TRANS.realmLv, top:G.LV_TOP, maxCap:Math.max(...G.LV_CAP), endless:EW, lastLand:Math.max(...Object.keys(G.LAND_END).map(Number)), sv:G.STORY_SV, svEnd:Object.keys(G.SV_END).join(), build:G.SAVE_BUILD_, after6:G.PART7_AFTER6, jin:G.PART6_ONLY_JIN, jin13:typeof G.JIN_LAST[13], step:G.MYTH_STEP, dq:G.defaultState().quest.mythN, dsv:G.defaultState().quest.sv, dbuild:G.defaultState().saveBuild};
          // (b) 경지 격자 — 옛 식: 열림 = 수미산 이상 땅 + Lv.700 · 쌓임 = 열림 + 레벨 ≥ 그 땅 상한 + 100단 전 · 문 = 열림이면 max(레벨, 700 + 단) · 쉼 = 없음
          let n = 0;
          for (const w of [0, 4, 8, 9, 10, 11, 12, 13]) for (const lv of [100, 600, 699, 700]) for (const tl of [0, 40, 100]){
            S.world = w; S.level = lv; S.trans.lv = tl; n++;
            const open = w >= 10 && lv >= 700;
            eq([G.transRealmOpen(), G.realmOn(), G.gateLv(), G.realmRest()], [open, open && lv >= G.LV_CAP[w] && tl < 100, open ? Math.max(lv, 700 + tl) : lv, false], 'realm', w, lv, tl);
          }
          o.n = n;
          // 한 단 값: 세계 10 · 11 · 12 · 13 모두 옛 식(그 땅 상한의 필요 경험치 × 0.68 × 1.02^단)과 글자까지 같다(6부 땅 633 · 666도 안 바뀜)
          for (const w of [10, 11, 12, 13]) for (const k of [0, 1, 40, 99]){ S.world = w; S.level = 700; eq(G.realmNeed(k), G.expNeed(G.LV_CAP[w]) * 0.68 * Math.pow(1.02, k), 'need', w, k); }
          // (c) 레벨 퀘스트: 이야기의 l8~l13 전부 — 옛 식(실제 레벨)과 같은 결과
          const lq = G.MAIN_Q.filter(q => /^l\d+$/.test(q.k) && +q.k.slice(1) >= 8); o.lq = [lq.length, Math.max(...lq.map(q => q.n))]; let m = 0;
          for (const w of [8, 9, 10, 11, 12, 13]) for (const lv of [100, 500, 600, 650, 699, 700]) for (const tl of [0, 40, 100]){
            S.world = w; S.level = lv; S.trans.lv = tl;
            for (const q of lq){ const cur = G.questCur(q), old = w >= +q.k.slice(1) ? lv : 0; m++; eq([cur >= q.n, Math.min(cur, q.n)], [old >= q.n, Math.min(old, q.n)], 'lq', q.k, q.n, w, lv, tl); }
          }
          o.m = m;
          // 경험치 막대 글(지금 게임: 쉬는 땅이 없어 예전과 같다)
          o.hud = {};
          for (const [w, lv, tl] of [[10, 700, 40], [10, 700, 100], [10, 699, 40], [13, 700, 0], [11, 700, 40], [0, 100, 0]]){ S.world = w; S.level = lv; S.trans.lv = tl; S.exp = 0; S.expBank = 1.5; o.hud[w + ':' + lv + ':' + tl] = hud(); }
          // (d) 끝없는 신화 목표 단계
          Object.assign(S, JSON.parse(keep)); S.world = 13; S.level = 700; S.trans.lv = 0; S.quest.sv = G.STORY_SV; S.quest.tut = -1; S.trans.shard = 0;
          const reset = (main, myth, best) => { S.quest.main = main; S.quest.myth = myth; S.quest.mythN = 0; S.best[bk] = best; };
          reset(L, 0, 60); let q = G.mainQuest(); o.d1 = [q.t, q.k, q.n, q.gems, G.questCur(q), G.claimMain()];   // 목표 62, 아직 60 → 못 받음
          S.best[bk] = 61; o.d1b = [G.mainQuest().n, S.quest.mythN, G.claimMain()];   // 받는 순간에 정한 목표가 그대로(62) · 61은 모자람
          S.best[bk] = 75; o.d1c = [G.mainQuest().n, G.claimMain(), S.quest.myth, S.quest.main === L, S.quest.mythN];   // 75 ≥ 62 받음 → 횟수 1, 목표는 받은 직후 새로(75 + 2 = 77)
          q = G.mainQuest(); o.d1d = [q.t, q.n, q.gems, q.ts || 0, S.quest.mythN];   // 다음: 끝없는 신화 2, 75 + 2 = 77
          // 수미산에서 100번 깬 용사(9판 저장, main = 5부 끝 + 100)가 6부를 마치고 눈벌에서 — 예전 242단계 → 지금 최고 단계 + 2
          { const raw = JSON.parse(JSON.stringify(save)); raw.world = 10; raw.quest.sv = 9; raw.quest.main = P5 + 100; delete raw.quest.myth; delete raw.quest.mythN; const ms = G.mergeState(raw);
            Object.assign(S.quest, ms.quest); S.quest.main = L; S.best[bk] = 50; S.world = 13; S.level = 700;
            q = G.mainQuest(); o.d2 = [ms.quest.myth, q.t, q.n, G.questCur(q) >= q.n, q.gems, q.ts || 0];   // [100, '끝없는 신화 101', 52, false, 500, 1]
            S.best[bk] = 52; o.d2b = [G.claimMain(), S.quest.myth, G.mainQuest().t, G.mainQuest().n]; }   // 52에 닿아 받음 → 101, 다음 102 · 54
          // 멀리 민 채 이야기의 마지막 퀘스트(104장, Lv.700)를 받아도 끝없는 신화 한 개만 새로 시작 — 목표 최고 단계 + 2라 한꺼번에 안 채워짐
          reset(L - 1, 0, 150); S.world = 13; S.level = 700; q = G.mainQuest(); o.d3 = [q.k, q.n, G.claimMain(), S.quest.main === L, S.quest.myth]; q = G.mainQuest(); o.d3b = [q.t, q.n, G.questCur(q) >= q.n, S.quest.mythN];   // ['l13', 700, true, true, 0] [끝없는 신화 1, 152, false, 152]
          // 저장 왕복 · 이상한 값 · 옛 저장(칸 없음)
          S.quest.mythN = 321; const re = G.mergeState(JSON.parse(JSON.stringify(S))); o.d4 = [re.quest.mythN, re.quest.myth, re.quest.main === L];
          o.d4b = [-5, 3.7, 'x', null, 1e9].map(v => { const r = JSON.parse(JSON.stringify(S)); r.quest.mythN = v; return G.mergeState(r).quest.mythN; });
          { const r = JSON.parse(JSON.stringify(S)); delete r.quest.mythN; const ms = G.mergeState(r); Object.assign(S.quest, ms.quest); S.best[bk] = 88; o.d4c = [ms.quest.mythN, G.mainQuest().n]; }   // [0, 90]: 칸 없던 저장은 처음 볼 때의 최고 단계 + 2
          // 안내 글(예전 글은 따옴표가 잘못돼 「${…}」가 그대로 보였다)
          o.d5 = [G.mainQuest().s.includes('눈벌'), G.mainQuest().s.includes('${'), G.mainQuest().s.includes('2단계')];
          Object.assign(S, JSON.parse(keep));
          return o; }"""
        f2a = await pgF2a.evaluate(F2A_REAL, saveF2)
        f2c = f2a['c']
        check(f2c['sumiCap'] == 700 and f2c['lv10'] == 700 and f2c['realmLv'] == 700 and f2c['top'] == 700 and f2c['maxCap'] == 700 and f2c['endless'] == 13 and f2c['lastLand'] == 13 and f2c['sv'] == 10 and f2c['svEnd'] == '5,6,7,8,9' and f2c['build'] == 6 and f2c['after6'] is False and f2c['jin'] is True and f2c['jin13'] == 'function' and f2c['step'] == 2 and f2c['dq'] == 0 and f2c['dsv'] == 10 and f2c['dbuild'] == 6,
              f"7부 틀 ②-가 (a): 수미산 만렙 700(못 박은 상수 = LV_CAP[10] = 경지 시작 레벨) · 가장 높은 땅 상한 700 · 끝없는 신화 땅 13(= 땅 표의 마지막) · 이야기 판 10 · 저장 판 6 · 눈벌 진 임시 분기 켜짐 · 스위치 꺼짐 {f2c}")
        check(f2a['n'] == 96 and not f2a['bad'], f"7부 틀 ②-가 (b): 경지 열림·쌓임·레벨 문·쉼이 옛 식과 같고(세계 8 × 레벨 4 × 경지 3 = {f2a['n']}칸), 한 단 값도 세계 10~13(수미산·6부 세 땅, 상한 700·633·666·700)에서 옛 식과 글자까지 같다 {f2a['bad']}")
        check(f2a['lq'][0] >= 20 and f2a['lq'][1] == 700 and f2a['m'] > 3000 and not f2a['bad'],
              f"7부 틀 ②-가 (c): 이야기의 레벨 퀘스트(l8~l13) {f2a['lq'][0]}개(가장 높은 목표 {f2a['lq'][1]})가 세계 6 × 레벨 6 × 경지 3 × 퀘스트 = {f2a['m']}칸에서 옛 식(실제 레벨)과 같은 결과 {f2a['bad']}")
        f2h = f2a['hud']
        check(f2h['10:700:40'].startswith('경지 40단 · ') and f2h['10:700:100'].startswith('경지 100단 · 모음 1.5') and f2h['10:699:40'].endswith('%') and '경지' not in f2h['10:699:40'] and f2h['13:700:0'].startswith('경지 0단 · ') and f2h['11:700:40'].startswith('경지 40단 · ') and f2h['0:100:0'].startswith('만렙 · 모음 1.5'),
              f"7부 틀 ②-가 (c): 경험치 막대 글이 예전과 같다(경지 n단 · 100단 모음 · 700 전 % · 만렙 모음) {f2h}")
        check(f2a['d1'] == ['끝없는 신화 1', 's13', 62, 5300, 60, False] and f2a['d1b'] == [62, 62, False] and f2a['d1c'] == [62, True, 1, True, 77] and f2a['d1d'][:4] == ['끝없는 신화 2', 77, 5600, 0] and f2a['d1d'][4] == 77,
              f"7부 틀 ②-가 (d): 끝없는 신화 목표 단계 = 받는 순간의 눈벌 최고 단계(60) + 2 = 62, 받는 동안 단계가 올라가도(61 · 75) 목표는 62 그대로, 받으면 횟수 1 · 다음 목표는 그때 최고 단계(75) + 2 = 77 · 보석 5,300 → 5,600 {f2a['d1']} {f2a['d1b']} {f2a['d1c']} {f2a['d1d']}")
        check(f2a['d2'] == [100, '끝없는 신화 101', 52, False, 500, 1] and f2a['d2b'] == [True, 101, '끝없는 신화 102', 54],
              f"7부 틀 ②-가 (d): 수미산에서 100번 깬 용사가 눈벌에 와도 목표가 242가 아니라 최고 단계(50) + 2 = 52이고 닿으면 받는다(번호 101 → 102 · 보석 500 + 조각 1 그대로) — 6부 틈 ② {f2a['d2']} {f2a['d2b']}")
        check(f2a['d3'] == ['l13', 700, True, True, 0] and f2a['d3b'] == ['끝없는 신화 1', 152, False, 152],
              f"7부 틀 ②-가 (d): 눈벌을 150단계까지 멀리 민 채 104장 마지막 퀘스트를 받아도 끝없는 신화 1의 목표는 152(최고 단계 + 2) — 한꺼번에 채워지지 않는다 {f2a['d3']} {f2a['d3b']}")
        check(f2a['d4'] == [321, 0, True] and f2a['d4b'] == [0, 3, 0, 0, 99999] and f2a['d4c'] == [0, 90] and f2a['d5'] == [True, False, True],
              f"7부 틀 ②-가 (d): 목표 단계 저장 왕복(321 그대로) · 이상한 값 걸러내기(-5 · 3.7 · 'x' · null · 1e9 → 0 · 3 · 0 · 0 · 99999) · 칸 없던 옛 저장은 처음 볼 때 최고 단계(88) + 2 = 90 · 안내 글에 「눈벌」·「2단계」(「${{…}}」 글자 없음) {f2a['d4']} {f2a['d4b']} {f2a['d4c']} {f2a['d5']}")
        await ctxF2a.close()
        # (e) 가짜 환경: LV_CAP 끝에 800 한 칸을 더해 LV_TOP 800으로 — 눈벌(세계 13, 자료가 다 있는 땅)의 상한을 시험 안에서 733·766·800으로 바꿔 7부 땅 자리로 쓴다
        html = (ROOT / 'index.html').read_text(encoding='utf-8')
        capOldF2 = 'const LV_CAP = [100, 200, 300, 400, 500, 516, 533, 550, 566, 583, 700, 633, 666, 700];'
        landOldF2 = '[SUMI_W + 3]:PART6_END};'
        swOldF2 = 'const PART7_AFTER6 = false;'
        assert capOldF2 in html and landOldF2 in html and swOldF2 in html, 'LV_CAP · LAND_END · PART7_AFTER6 줄이 바뀌었어요 — 틀 ②-가 가짜 환경 시험을 고쳐 주세요'
        F2A_FAKE = r"""(save) => { const G = window.__game, S = G.S, o = {bad:[]}; G.quiet = true; G.noFork = true; G.luck = 0.99; const keep = JSON.stringify(S), cap13 = G.LV_CAP[13];
          const eq = (a, b, ...tag) => { if (JSON.stringify(a) !== JSON.stringify(b) && o.bad.length < 8) o.bad.push([tag, a, b]); };
          const hud = () => { G.updateHud(); return document.querySelector('#xpnum').textContent; };
          o.c = {top:G.LV_TOP, wmax:G.WORLD_MAX, sumi:G.SUMI_CAP, endless:G.ENDLESS_W, realmLv:G.TRANS.realmLv};
          S.world = 13; let n = 0;
          // 쉼 격자: 상한 700(눈벌 그대로) · 733 · 766 · 800 × 레벨 × 경지 단
          for (const cap of [700, 733, 766, 800]){ G.LV_CAP[13] = cap; for (const lv of [699, 700, 733, 766, 799, 800]) for (const tl of [0, 40, 100]){
            S.level = lv; S.trans.lv = tl; n++;
            const open = lv >= 700, rest = cap > 700 && lv < 800;
            eq([G.transRealmOpen(), G.realmRest(), G.realmOn(), G.gateLv()], [open, rest, open && lv >= cap && tl < 100 && !rest, open ? Math.max(lv, 700 + tl) : lv], 'rest', cap, lv, tl);
          } }
          o.n = n;
          // 넘친 경험치: 쉬는 땅은 모음으로, 800에 닿으면(또는 상한 700 땅은 늘) 경지로, 100단은 모음으로
          const spill = (cap, lv, tl) => { G.LV_CAP[13] = cap; S.level = lv; S.trans.lv = tl; S.trans.exp = 0; S.expBank = 0; const x = G.realmNeed(Math.min(tl, 98)) * 0.01; G.gainExp(x, {raw:true}); return [S.trans.exp > 0, S.expBank > 0, S.trans.lv]; };
          o.spill = {r733:spill(733, 733, 40), r766:spill(766, 766, 40), r800:spill(800, 800, 40), r800hi:spill(733, 800, 40), r700:spill(700, 700, 40), r800max:spill(800, 800, 100)};
          // 한 단 값 기준: 그 땅 상한(7부 마지막 땅 800이면 Lv.800 한 레벨의 0.68배부터)
          const need = cap => { G.LV_CAP[13] = cap; S.level = 700; return G.realmNeed(0); };
          o.ratio = [need(800) / need(700), need(733) / need(700), need(633) / need(700)];
          { G.LV_CAP[13] = 800; S.level = 800; const a = G.realmNeed(0), b = G.realmNeed(40); o.step = +(b / a).toFixed(6); o.base = +(a / G.expNeed(800)).toFixed(6); }
          // 경험치 막대 글
          o.hud = {};
          for (const [cap, lv, tl] of [[733, 733, 40], [766, 766, 40], [800, 800, 40], [733, 800, 40], [800, 800, 100], [700, 700, 40]]){ G.LV_CAP[13] = cap; S.world = 13; S.level = lv; S.trans.lv = tl; S.exp = 0; S.expBank = 2.5; o.hud[cap + ':' + lv + ':' + tl] = hud(); }
          // 레벨 퀘스트(경지 1단 = 문 1개): 가짜 퀘스트 l13 n 738 — 700 + 38 = 738
          G.LV_CAP[13] = 800; S.world = 13; const fq = {k:'l13', n:738}, fq2 = {k:'l14', n:700};
          o.lq = [[700, 38], [700, 37], [740, 0], [699, 100], [733, 5], [733, 38], [800, 0]].map(([lv, tl]) => { S.level = lv; S.trans.lv = tl; return G.questCur(fq) >= fq.n; });   // [true, false, true, false, false, true, true]
          S.level = 800; S.trans.lv = 100; o.lq2 = G.questCur(fq2);   // 아직 그 땅(14)에 안 갔으면 0
          // 초월 화면 글(쉬는 땅 안내)
          G.LV_CAP[13] = 733; S.world = 13; S.level = 733; S.trans.lv = 40; S.expBank = 0; let msg = '';
          try { const f = G.buildTrans(); f(); msg = document.querySelector('#trBankMsg').textContent; } catch (e) { msg = 'ERR ' + e; }
          o.msg = msg; G.LV_CAP[13] = 800; S.level = 800; try { const f = G.buildTrans(); f(); o.msg800 = document.querySelector('#trBankMsg').textContent; } catch (e) { o.msg800 = 'ERR ' + e; }
          G.LV_CAP[13] = cap13; Object.assign(S, JSON.parse(keep));
          return o; }"""
        fakeF2a = OUT / '_f2a_top800.html'
        fakeF2a.write_text(html.replace(capOldF2, capOldF2.replace('666, 700];', '666, 700, 800];')), encoding='utf-8')
        ctxF2b = await browser.new_context(viewport={'width': 390, 'height': 844})
        pgF2b = await ctxF2b.new_page()
        watch(pgF2b, errors, '틀②가 가짜 ')
        fakeUrlF2 = fakeF2a.as_uri() + '?simtest'
        await pgF2b.goto(fakeUrlF2); await pgF2b.evaluate("() => { try { localStorage.clear(); sessionStorage.clear(); } catch (e) {} Storage.prototype.setItem = function(){}; }"); await pgF2b.goto(fakeUrlF2); await pgF2b.wait_for_timeout(800)
        f2b = await pgF2b.evaluate(F2A_FAKE, saveF2)
        check(f2b['c'] == {'top': 800, 'wmax': 14, 'sumi': 700, 'endless': 13, 'realmLv': 700}, f"7부 틀 ②-가 (e) 가짜 환경: 가장 높은 땅 상한 800 · 수미산 만렙 700(안 움직임) · 끝없는 신화 땅 13 · 경지 시작 레벨 700 {f2b['c']}")
        check(f2b['n'] == 72 and not f2b['bad'], f"7부 틀 ②-가 (e): 경지 열림·쉼·쌓임·레벨 문 — 상한 700·733·766·800 땅 × 레벨 6 × 경지 3 = {f2b['n']}칸이 식과 같다(상한이 700 위인 땅은 Lv.800 전까지 쉼) {f2b['bad']}")
        f2sp = f2b['spill']
        check(f2sp['r733'] == [False, True, 40] and f2sp['r766'] == [False, True, 40] and f2sp['r800'] == [True, False, 40] and f2sp['r800hi'] == [True, False, 40] and f2sp['r700'] == [True, False, 40] and f2sp['r800max'][0] is False and f2sp['r800max'][1] is True,
              f"7부 틀 ②-가 (e): 넘친 경험치 — 7부 중간 땅(상한 733·766)은 경지가 아니라 모음, Lv.800에 닿으면(그 땅 상한이든 아니든) 경지, 상한 700 땅은 지금처럼 경지, 100단은 모음 {f2sp}")
        check(abs(f2b['ratio'][0] - 1.02 ** 100) < 1e-9 and abs(f2b['ratio'][1] - 1.02 ** 33) < 1e-9 and abs(f2b['ratio'][2] - 1.02 ** -67) < 1e-9 and abs(f2b['step'] - 1.02 ** 40) < 1e-5 and abs(f2b['base'] - 0.68) < 1e-6,
              f"7부 틀 ②-가 (e): 한 단 값 = 그 땅 상한 기준 그대로 — Lv.800 땅은 Lv.700 땅의 1.02^100배(≈7.24), 733은 1.02^33배, 633은 1.02^-67배(예전 6부 땅 그대로), 800에서 1단은 Lv.800 한 레벨의 0.68배 · 단마다 ×1.02 {f2b['ratio']} {f2b['step']} {f2b['base']}")
        f2hk = f2b['hud']
        check(f2hk['733:733:40'].startswith('만렙 · 모음 2.5') and f2hk['766:766:40'].startswith('만렙 · 모음 2.5') and f2hk['800:800:40'].startswith('경지 40단 · ') and f2hk['733:800:40'].startswith('경지 40단 · ') and f2hk['800:800:100'].startswith('경지 100단 · 모음 2.5') and f2hk['700:700:40'].startswith('경지 40단 · '),
              f"7부 틀 ②-가 (e): 경험치 막대 — 7부 중간 땅(733·766)은 「만렙 · 모음」, 800에 닿으면 「경지 n단」 막대 {f2hk}")
        check(f2b['lq'] == [True, False, True, False, False, True, True] and f2b['lq2'] == 0,
              f"7부 틀 ②-가 (e): 레벨 퀘스트는 경지 1단 = 레벨 문 1개 — Lv.700 + 경지 38단이면 「레벨 738」을 지나고 37단은 못 지나며, 실제 레벨이 더 높으면 그 레벨, Lv.700 아래는 경지가 없어 못 지나고, 아직 안 간 땅의 퀘스트는 안 지남 {f2b['lq']} {f2b['lq2']}")
        check('모음' in f2b['msg'] and '733' in f2b['msg'] and 'Lv.800' in f2b['msg'] and '경지로 쌓여요' in f2b['msg'] and '모두 경지로' not in f2b['msg'] and '모두 경지로' in f2b['msg800'],
              f"7부 틀 ②-가 (e): 초월 화면 글 — 7부 중간 땅은 「모음에 쌓아 둬요 · Lv.800에 닿으면 다시 경지로」, Lv.800에서는 「모두 경지로 쌓여요」 {f2b['msg']} / {f2b['msg800']}")
        await ctxF2b.close()
        fakeF2a.unlink()
        # (f) 스위치: 6부를 먼저 낼 때(PART7_AFTER6 true) · 7부 땅이 들어올 때(LAND_END 줄) · 둘 다
        F2A_SW = r"""(save) => { const G = window.__game, S = G.S, o = {}; G.quiet = true;
          o.c = [G.PART7_AFTER6, G.STORY_SV, Object.keys(G.SV_END).join(), G.SV_END[10] === undefined ? null : G.SV_END[10] === G.PART6_END, G.SAVE_BUILD_, G.PART6_ONLY_JIN, typeof G.JIN_LAST[13], G.ENDLESS_W, G.defaultState().quest.sv, G.defaultState().saveBuild];
          const mk = (sv, main, myth) => { const r = JSON.parse(JSON.stringify(save)); r.world = 10; r.quest.sv = sv; r.quest.main = main; r.quest.myth = myth; return G.mergeState(r).quest; };
          const L = G.MAIN_Q.length; const a = mk(11, L, 4), b = mk(10, L + 3, 0), c = mk(10, L, 0), d = mk(9, G.PART5_END + 5, 0);
          o.m = [[a.sv, a.main, a.myth], [b.sv, b.main, b.myth], [c.sv, c.main, c.myth], [d.sv, d.main, d.myth]];
          return o; }"""
        landsNewF2 = '[SUMI_W + 3]:PART6_END, 14:PART6_END, 15:PART6_END, 16:PART6_END};'
        swCasesF2 = {   # 6부를 먼저 낼 때(스위치 true) · 7부 땅이 들어올 때(LAND_END에 줄 — 한 번에 내는 쪽) · 둘 다
            'a6': html.replace(swOldF2, 'const PART7_AFTER6 = true;'),
            'lands': html.replace(landOldF2, landsNewF2),
            'both': html.replace(swOldF2, 'const PART7_AFTER6 = true;').replace(landOldF2, landsNewF2),
        }
        f2sw = {}
        for key, src in swCasesF2.items():
            path = OUT / f'_f2a_{key}.html'
            path.write_text(src, encoding='utf-8')
            ctxF2s = await browser.new_context(viewport={'width': 390, 'height': 844})
            pgF2s = await ctxF2s.new_page()
            watch(pgF2s, errors, f'틀②가 스위치 {key} ')
            urlF2s = path.as_uri() + '?simtest'
            await pgF2s.goto(urlF2s); await pgF2s.evaluate("() => { try { localStorage.clear(); sessionStorage.clear(); } catch (e) {} Storage.prototype.setItem = function(){}; }"); await pgF2s.goto(urlF2s); await pgF2s.wait_for_timeout(800)
            f2sw[key] = await pgF2s.evaluate(F2A_SW, saveF2)
            await ctxF2s.close()
            path.unlink()
        # 값 순서: [스위치, 이야기 판, 판 끝 표 키, SV_END[10]이 6부 끝인가, 저장 판, 눈벌 진 임시 분기, JIN_LAST[13], 끝없는 신화 땅, 새 저장 판 번호, 새 저장 saveBuild]
        # 저장 읽기: 판 11 / 판 10(이야기 수 위로 3) / 판 10(이야기 끝) / 판 9(5부 끝 + 5)
        check(f2sw['a6']['c'] == [True, 11, '5,6,7,8,9,10', True, 7, True, 'function', 13, 11, 7] and f2sw['a6']['m'] == [[11, 407, 4], [11, 407, 3], [11, 407, 0], [11, 347, 5]],
              f"7부 틀 ②-가 (f): 6부를 먼저 낼 때(스위치 true) — 이야기 판 11 · 판 끝 표에 10(= 6부 끝 407) · 저장 판 7 · 눈벌 진 임시 분기 그대로 · 판 11 저장은 그대로 받고, 판 10 저장은 6부 끝 뒤 넘긴 만큼을 횟수로 옮겨 11판으로 {f2sw['a6']['c']} {f2sw['a6']['m']}")
        check(f2sw['lands']['c'] == [False, 10, '5,6,7,8,9', None, 6, False, 'undefined', 16, 10, 6] and f2sw['lands']['m'] == [[1, 407, 4], [10, 410, 0], [10, 407, 0], [10, 347, 5]],
              f"7부 틀 ②-가 (f): 한 번에 낼 때(스위치 false + 7부 땅 줄) — 끝없는 신화 땅이 저절로 16 · 눈벌 진 임시 분기 꺼짐(JIN_LAST[13] 없음 → 기다림개에 들어서면 열림) · 이야기 판 10 · 저장 판 6 그대로(판 11 저장은 받지 않음) {f2sw['lands']['c']} {f2sw['lands']['m']}")
        check(f2sw['both']['c'] == [True, 11, '5,6,7,8,9,10', True, 7, True, 'function', 16, 11, 7],
              f"7부 틀 ②-가 (f): 6부를 먼저 낸 뒤 7부 땅이 들어와도 눈벌 진 임시 분기는 켜진 채(이미 연 진이 안 닫힘) · 끝없는 신화 땅 16 {f2sw['both']['c']}")

        # 7부 틀 ②-나(2026-12-01): 새 장비 등급 「신물」(번호 28~31, 머리말 「귀향」)의 틀만 만든다 — 7부 땅이 아직 없어(세계 14 = NEW_GRADE_W) 어디에도 안 나오고, 지금 게임과 결과가 같아야 한다(설계서 C-1 ④).
        #   (a) 이름 붙은 값·표(GEAR_N 32 · 등급 10줄 · 머리말 · 재료 이름 한 곳 · 쇳가루·재련 배율 표) · 신물 이름은 「무명」이 아님 · 한 단계 배율 NEW_GRADE_STEP(영물 IV → 신물 I 1.5 — 걸음 4 「측정 D-2」에서 1.35 → 1.5, 영물까지는 ×1.12 그대로)
        #   (b) 28칸 옛 저장(6부 끝 무사)이 저절로 32칸이 되고(앞 28칸·낀 장비·재련 4차 그대로) 이상한 값은 걸러진다
        #   (c) 닫힘(세계 13 이하): 운을 최대로 줘도 신물이 안 나오고 · 올림 제작은 재료가 넘쳐도 안 되고 · 재련 5차 계승 줄이 안 생기고 · 포구 소금이 안 보임
        #   (d) 열림(시험 스위치 newGradeForce): 드롭 확률(수문장 6% · 레이드 15% · 곳간 25%, 그 가운데 25%는 II) · 신물끼리 4개 합성 · 영물 IV는 신물로 합성 안 됨 · 깃든 짐승 효과 유지 · 영물 III → 신물 I 세기 비 · 올림 제작 · 5차 계승(손해 없음) · 재료 1:1
        #   (e) 화면: [장비] 줄이 7 → 8줄 · 올리기 카드 · 신물 상세 · 올림·합성 단추 · 다른 화면(재련·조합·세트·장신구·가방)이 안 깨짐 · 캡처 7a-*.png
        saveN2 = json.loads((ROOT / 'docs' / 'patch-sea' / 'sim' / 'save_musa_p6c.json').read_text(encoding='utf-8'))
        ctxN2 = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        pgN2 = await ctxN2.new_page()
        watch(pgN2, errors, '틀②나 ')
        await fresh(pgN2)
        await signup(pgN2, 'frame2b', 'abcd', '신물용사')
        await pgN2.wait_for_timeout(500)
        N2_CLOSED = r"""(save) => { const G = window.__game, S = G.S, o = {bad:[]}; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage();
          G.newGradeForce = false; G.newLuck = null; G.spiritLuck = null; G.spBeastForce = null;
          const SL = G.ALL_SLOTS, eq = (a, b, ...tag) => { if (JSON.stringify(a) !== JSON.stringify(b) && o.bad.length < 8) o.bad.push([tag, a, b]); };
          // (a) 이름 붙은 값 · 표
          o.c = {gearN:G.GEAR_N, grades:G.GRADES.length, g9:G.GRADES[9].name, c9:G.GRADES[9].color, c8:G.GRADES[8].color, c7:G.GRADES[7].color, pre:G.NEW_PRE, step:G.NEW_GRADE_STEP, w:G.NEW_GRADE_W, i0:G.NEW_GRADE_I, matN:G.MATS[5].name, matName:G.NEW_MAT_NAME, matK:G.MATS[5].k, nMats:G.MATS.length, dust:G.DUST_G.length, res:G.RES_G.length};
          o.names = SL.map(k => [28, 29, 30, 31].map(i => G.gearName(k, i)).join('/'));
          o.oldName = SL.map(k => G.gearName(k, 27)).join('/');
          o.ig = [0, 19, 20, 23, 24, 27, 28, 31].map(G.itemG);
          o.top = [18, 19, 22, 23, 26, 27, 28, 30, 31].map(G.topTier);
          o.pct = [19, 20, 23, 24, 26, 27, 28, 29, 30, 31].map(G.gearEquipPct);
          o.step = [24, 25, 26, 27, 28, 29, 30, 31].map(i => G.gearEquipPct(i) / G.gearEquipPct(i - 1));
          o.dust = [20, 24, 27, 28, 31].map(G.dustOf);
          for (let w = 0; w <= 13; w++) eq(G.jinGearIt(w), w >= 4 ? 20 : Math.min(18, 15 + Math.max(0, w)), 'jin', w);   // 6부까지는 옛 식 그대로
          o.jin = [G.jinGearIt(14), G.jinGearIt(15)];
          // (b) 28칸 옛 저장 → 32칸
          o.raw = [save.gear.weapon.count.length, save.gear.boots.seen.length, save.mat.m5 === undefined, SL.map(k => save.refine[k].t).join(), SL.map(k => save.equip[k]).join()];
          const ms = G.mergeState(JSON.parse(JSON.stringify(save)));
          o.grow = SL.map(k => [ms.gear[k].count.length, ms.gear[k].seen.length, ms.gear[k].count.slice(0, 28).join() === save.gear[k].count.join(), ms.gear[k].seen.slice(0, 28).join() === save.gear[k].seen.join(), ms.gear[k].count.slice(28).every(x => x === 0), ms.gear[k].seen.slice(28).every(x => x === false), ms.equip[k] === save.equip[k]].join());
          o.mat = [ms.mat.m5, ms.mat.m4 === save.mat.m4];
          o.ref = SL.map(k => [ms.refine[k].t, ms.refine[k].lv, ms.refine[k].base].join()).join('|') === SL.map(k => [save.refine[k].t, save.refine[k].lv, save.refine[k].base].join()).join('|');
          const odd = G.mergeState({v:1, cls:'musa', level:1, gear:{weapon:{count:[1, -5, 'x', null, 2], seen:[true, 1, 0]}}, equip:{weapon:31, armor:32, helm:28, shoulder:-4, boots:'q'}, mat:{m5:-9}, refine:{weapon:{lv:3, t:9}, armor:{lv:3, t:5}, helm:{lv:3, t:-2}, shoulder:{lv:3, t:'x'}, boots:{lv:3, t:4}}});
          o.odd = [odd.gear.weapon.count.length, odd.gear.weapon.count.slice(0, 6).join(), odd.gear.weapon.seen.slice(0, 4).join(), SL.map(k => odd.equip[k]).join(), odd.mat.m5, SL.map(k => odd.refine[k].t).join(), G.mergeState({mat:{m5:'x'}}).mat.m5, G.mergeState({mat:{m5:1234}}).mat.m5];
          const re = G.mergeState(JSON.parse(JSON.stringify(Object.assign({}, ms, {mat:Object.assign({}, ms.mat, {m5:777})})))); o.re = [re.mat.m5, re.gear.weapon.count.length];   // 저장 → 불러오기
          Object.assign(S, ms); S.name = '신물용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld();
          // (c) 닫힘 — 세계 13(6부 끝)에서는 아무것도 안 열림
          o.closed = [G.newGradeOpen(), G.matW(), G.refineGen(), G.matShown().some(m => m.k === 'm5'), G.spiritOpen(), S.world, SL.map(k => S.equip[k]).join()];
          G.newLuck = 1e6; G.spiritLuck = 1e6; let mx = 0, cnt = 0; for (let n = 0; n < 300; n++){ const r = G.spiritGearDrop(n % 2 ? 'gate' : 'raid'); if (r){ mx = Math.max(mx, r.it); cnt++; } }
          o.drop = [mx, cnt, SL.map(k => S.gear[k].count.slice(28).reduce((a, b) => a + b, 0)).join()];
          G.newLuck = null; G.spiritLuck = null; mx = 0; for (let n = 0; n < 600; n++){ const r = G.spiritGearDrop(['gate', 'raid', 'vault'][n % 3]); if (r) mx = Math.max(mx, r.it); } o.drop2 = mx;
          const W = S.gear.weapon; W.count[27] = Math.max(1, W.count[27]); W.seen[27] = true; S.mat.m5 = 99999; S.gems = 1e9; const n0 = G.newCraftNeed('weapon'), c0 = JSON.stringify([W.count, S.mat.m5, S.gems]);
          o.craft = [n0.open, n0.ok, G.newCraft('weapon'), JSON.stringify([W.count, S.mat.m5, S.gems]) === c0];
          S.mat.m5 = 0;
          o.inh = [SL.map(k => S.refine[k].t).join(), G.inhList().filter(r => r.kind === 'refine').length, G.refineInherit()];
          return o; }"""
        n2c = await pgN2.evaluate(N2_CLOSED, saveN2)
        n2k = n2c['c']
        check(n2k['gearN'] == 32 and n2k['grades'] == 10 and n2k['g9'] == '신물' and n2k['pre'] == '귀향' and n2k['pre'] != '무명' and n2k['step'] == 1.5 and n2k['w'] == 14 and n2k['i0'] == 28
              and n2k['matK'] == 'm5' and n2k['matN'] == n2k['matName'] == '포구 소금' and n2k['nMats'] == 6 and n2k['dust'] == 8 and n2k['res'] >= 10 and n2k['c9'] not in (n2k['c8'], n2k['c7']),
              f"7부 틀 ②-나 (a): 장비 칸 32 · 등급 10줄(신물, 색이 영물·유물과 다름) · 머리말 「귀향」(「무명」 아님) · 한 단계 배율 상수 1.5 · 새 땅 세계 14 · 재료 m5 「포구 소금」(이름은 한 곳) · 쇳가루·재련 배율 표도 늘어남 {n2k}")
        check(all('귀향' in s and '무명' not in s for s in n2c['names']) and [s.split('/')[0] for s in n2c['names']] == ['귀향 검 I', '귀향 갑옷 I', '귀향 투구 I', '귀향 견갑 I', '귀향 신발 I'] and n2c['names'][0].endswith('귀향 검 IV') and '귀향' not in n2c['oldName'],
              f"7부 틀 ②-나 (a): 신물 이름 = 「귀향 검 I~IV」(칸마다 갑옷·투구·견갑·신발) · 영물 IV까지는 옛 이름 그대로 {n2c['names'][0]} {n2c['oldName']}")
        check(n2c['ig'] == [0, 4, 7, 7, 8, 8, 9, 9] and n2c['top'] == [False, True, False, True, False, True, False, False, True],
              f"7부 틀 ②-나 (a): 등급 줄 번호(유물 7 · 영물 8 · 신물 9)와 합성 끝(전설 IV · 유물 IV · 영물 IV · 신물 IV) {n2c['ig']} {n2c['top']}")
        p = n2c['pct']; st = n2c['step']
        check(p[:6] == [2995, 3354, 4712, 5278, 6620, 7415] and all(abs(st[i] - 1.12) < 0.001 for i in range(3)) and all(abs(st[i] - 1.5) < 0.001 for i in range(4, 8)) and 1.49 < p[6] / p[5] < 1.51 and n2c['dust'] == [64, 128, 512, 256, 1024],
              f"7부 틀 ②-나 (a): 장착 효과 % — 영물 IV까지는 옛 값 그대로(전설 IV 2,995 · 유물 I 3,354 · 영물 I 5,278 · 영물 III 6,620 · 영물 IV 7,415), 영물 IV → 신물 I부터 한 단계 ×1.5 {p} {[round(x, 3) for x in st]} 쇳가루 {n2c['dust']}")
        check(n2c['raw'] == [28, 28, True, '4,4,4,4,4', '26,26,26,26,26'] and all(r == '32,32,true,true,true,true,true' for r in n2c['grow']) and n2c['mat'] == [0, True] and n2c['ref'] and n2c['re'] == [777, 32],
              f"7부 틀 ②-나 (b): 28칸 옛 저장(6부 끝 무사: 영물 III · 재련 4차)을 불러오면 32칸이 되고 앞 28칸·낀 장비·재련·재료는 그대로, 새 칸은 0 · 저장 왕복에서 포구 소금 777 유지 {n2c['raw']} {n2c['grow']} {n2c['mat']} {n2c['ref']} {n2c['re']}")
        check(n2c['odd'] == [32, '1,0,0,0,2,0', 'true,true,false,false', '31,-1,28,-1,-1', 0, '5,5,1,1,4', 0, 1234],
              f"7부 틀 ②-나 (b): 이상한 값(칸 수 모자람 · 음수 · 글자 · 칸 밖 장비 번호 · 재련 차수 9 · 재료 음수)은 걸러지고 신물 번호 31 · 28은 받아들여진다 {n2c['odd']}")
        check(n2c['closed'] == [False, 4, 4, False, True, 13, '26,26,26,26,26'] and n2c['drop'][0] <= 25 and n2c['drop'][1] == 300 and n2c['drop'][2] == '0,0,0,0,0' and n2c['drop2'] <= 25,
              f"7부 틀 ②-나 (c): 6부 끝(세계 13)에서는 닫힘 — 신물 안 열림 · 재료는 천축 향목 · 재련 4차 · 포구 소금 안 보임 · 낀 장비 그대로, 드롭 운을 최대로 줘도 영물까지만 {n2c['closed']} {n2c['drop']} {n2c['drop2']}")
        check(n2c['craft'] == [False, False, False, True] and n2c['inh'] == ['4,4,4,4,4', 0, False] and n2c['jin'] == [28, 28] and not n2c['bad'],
              f"7부 틀 ②-나 (c): 닫힘에서는 재료·보석이 넘쳐도 올림 제작이 안 되고(아무것도 안 줄어듦) 재련 5차 계승 줄이 안 생김 · 진 보상 장비는 6부까지 옛 식, 7부 땅(14~)에서 신물 I {n2c['craft']} {n2c['inh']} {n2c['jin']} {n2c['bad']}")

        N2_OPEN = r"""(save) => { const G = window.__game, S = G.S, o = {bad:[]}; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage();
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '신물용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld();
          G.newGradeForce = true; G.newLuck = null; G.spiritLuck = null; G.spBeastForce = null;
          const SL = G.ALL_SLOTS, K = 'weapon', near = (a, b, t) => Math.abs(a - b) <= t;
          const put = (k, items, equip) => { const g = S.gear[k]; g.count.fill(0); g.seen.fill(false); for (const [it, n] of items){ g.count[it] = n; g.seen[it] = true; } S.equip[k] = equip; const st = G.spSt(); st.pool[k] = [0, 0, 0, 0, 0]; st.eq[k] = -1; };
          const putAll = (items, equip) => { for (const k of SL) put(k, items, equip); G.refreshStats(); };
          // (d-1) 열림
          o.open = [G.newGradeOpen(), G.matW(), G.matW(12), G.matW(14), G.refineGen(), G.matShown().some(m => m.k === 'm5'), G.MATS[G.matW()].name];
          // (d-2) 드롭: 운 최대 → 항상 신물 I~II · 운 거의 0 → 영물 I~II(깃든 짐승 있음) · 평소 확률
          G.newLuck = 1e6; let it0 = new Set(), nb = 0; for (let n = 0; n < 200; n++){ const r = G.spiritGearDrop(['gate', 'raid', 'vault'][n % 3]); it0.add(r.it); if (r.beast !== undefined) nb++; } o.always = [[...it0].sort().join(), nb];
          G.newLuck = 1e-9; it0 = new Set(); nb = 0; for (let n = 0; n < 200; n++){ const r = G.spiritGearDrop(['gate', 'raid', 'vault'][n % 3]); it0.add(r.it); if (!(r.beast >= 0 && r.beast < 5)) nb++; } o.never = [[...it0].sort().join(), nb];
          G.newLuck = null; const rate = src => { let nw = 0, up = 0, off = 0; const N = 4000; for (let n = 0; n < N; n++){ const r = G.spiritGearDrop(src); if (r.it >= 28){ nw++; if (r.it === 29) up++; } else if (r.it < 24 || r.it > 25) off++; } return [nw / N, nw ? up / nw : 0, off]; };
          o.gate = rate('gate'); o.raid = rate('raid'); o.vault = rate('vault');
          G.newLuck = 1e6; const cn = () => SL.reduce((a, k) => a + S.gear[k].count[28] + S.gear[k].count[29], 0), c0 = cn(); S.stage = 9; S.autoBoss = false; G.bossWin(); o.win = cn() - c0; G.newLuck = null;   // 5부식 길: 수문장 승리 보상에서도 나온다
          // (d-3) 합성: 신물끼리 4개 → 위 단계(깃든 짐승 수는 그대로) · 영물 IV 4개는 안 올라감 · 신물 IV는 끝
          put(K, [[28, 9], [26, 2]], 27); G.refreshStats(); const p0 = JSON.stringify(S.spirit.pool[K]);
          o.m1 = [G.mergeableSets(K, 28), G.mergeOne(K, 28), S.gear[K].count.slice(27, 31).join(), S.gear[K].seen.slice(27, 31).join(), JSON.stringify(S.spirit.pool[K]) === p0];
          put(K, [[28, 64]], 27); G.refreshStats(); o.m2 = [G.mergeAll(K), S.gear[K].count.slice(28, 32).join(), S.gear[K].seen.slice(28, 32).join(), G.spOwned(K)];
          put(K, [[27, 4], [31, 4]], 27); G.refreshStats(); const sp1 = S.spirit.pool[K].reduce((a, b) => a + b, 0);
          o.m3 = [G.mergeableSets(K, 27), G.mergeOne(K, 27), G.mergeableSets(K, 31), G.mergeOne(K, 31), G.mergeAll(K), S.gear[K].count.slice(27, 32).join(), sp1, G.spOwned(K)];
          put(K, [[24, 8]], 23); G.refreshStats(); o.m4 = [G.mergeAll(K), S.gear[K].count.slice(24, 29).join(), S.spirit.pool[K].reduce((a, b) => a + b, 0) === G.spOwned(K), G.spOwned(K)];   // 영물끼리 합성은 예전 그대로(짐승이 이어짐)
          // (d-4) 깃든 짐승 효과: 영물 하나를 가진 채 신물을 끼면 그 짐승 효과가 그대로 · 영물이 하나도 없으면 짐승도 없다(없는 짐승이 저절로 생기지 않음)
          const beastSet = (b, items, equip) => { for (const k of SL){ put(k, items, equip); S.spirit.pool[k][b] = 1; S.spirit.eq[k] = b; } G.refreshStats(); };
          beastSet(2, [[26, 1]], 26); const fxOld = JSON.stringify(G.spiritSum().fx), nOld = G.spiritSum().n.join('');
          beastSet(2, [[26, 1], [28, 1]], 28); o.k1 = [SL.map(k => G.spBeast(k)).join(), G.spiritSum().n.join(''), JSON.stringify(G.spiritSum().fx) === fxOld, fxOld !== '{}', nOld];
          beastSet(3, [[27, 1], [29, 1]], 29); o.k1b = [SL.map(k => G.spBeast(k)).join(), G.spiritSum().n.join('')];
          putAll([[28, 1]], 28); o.k2 = [SL.map(k => G.spBeast(k)).join(), G.spiritSum().n.join(''), JSON.stringify(G.spiritSum().fx), SL.map(k => G.spOwned(k)).join()];
          // (d-5) 세기: 영물 III → 신물 I (무기 칸 하나) · 다섯 칸 모두
          put('weapon', [[26, 1]], 26); G.refreshStats(); const gp26 = G.gearPct('weapon'), atk26 = G.ST.atk;
          put('weapon', [[28, 1]], 28); G.refreshStats(); const gp28 = G.gearPct('weapon'), atk28 = G.ST.atk;
          o.ratio = [gp28 / gp26, G.gearEquipPct(28) / G.gearEquipPct(26), atk28 / atk26, (1 + gp28 / 100) / (1 + gp26 / 100)];
          putAll([[26, 1]], 26); const a5 = G.ST.atk, h5 = G.ST.maxHp; putAll([[28, 1]], 28); o.five = [G.ST.atk / a5, G.ST.maxHp / h5];
          // (d-6) 올림 제작
          const NC = G.NEW_CRAFT, setC = (g, m, ge) => { putAll(g ? [[27, g]] : [], 27); S.mat.m5 = m; S.gems = ge; G.refreshStats(); }, snap = () => JSON.stringify([S.gear[K].count.slice(26, 31), S.mat.m5, S.gems, S.equip[K]]);
          o.cr = [[0, NC.mat, NC.gems], [1, NC.mat - 1, NC.gems], [1, NC.mat, NC.gems - 1], [1, 0, 0]].map(([g, m, ge]) => { setC(g, m, ge); const s0 = snap(); return [G.newCraftNeed(K).ok, G.newCraft(K), snap() === s0]; });
          setC(2, NC.mat + 77, NC.gems + 123456); const r = G.newCraft(K);
          o.cr2 = [r && r.it, r && r.isNew, S.gear[K].count.slice(27, 29).join(), S.mat.m5, S.gems, S.equip[K], S.spirit.pool[K].reduce((a, b) => a + b, 0) === G.spOwned(K), G.spOwned(K)];
          setC(1, NC.mat, NC.gems); S.gear[K].count[28] = 3; S.gear[K].seen[28] = true; const r2 = G.newCraft(K); o.cr3 = [r2 && r2.it, r2 && r2.isNew, S.gear[K].count.slice(27, 29).join()];
          setC(1, NC.mat, NC.gems); const s1 = snap(); o.cr4 = [G.newCraft('nothing'), G.newCraft(undefined), snap() === s1]; G.newGradeForce = false; o.cr5 = [G.newCraftNeed(K).ok, G.newCraft(K)]; G.newGradeForce = true;
          // (d-7) 재료 · 5차 계승: 옛 재료가 1:1로 포구 소금이 되고, 다섯 칸 재련은 효과 손해 없이 +15부터 다시
          putAll([[26, 1]], 26); S.mat = {m0:3, m1:0, m2:0, m3:7, m4:2045, m5:0}; const g0 = G.gainMat(10, true); o.gain = [g0, S.mat.m5, S.mat.m4]; S.mat.m5 = 0;
          const eff0 = SL.map(k => G.refineEff(k)), rows = G.inhList();
          o.inh1 = [rows.filter(x => x.kind === 'refine').map(x => x.slot).join(), rows.filter(x => x.kind === 'mat').map(x => x.j + ':' + x.n).join(), rows.filter(x => x.kind === 'mat').every(x => x.to.includes('포구 소금'))];
          G.inhDo(); const eff1 = SL.map(k => G.refineEff(k));
          o.inh2 = [SL.map(k => S.refine[k].t).join(), SL.map(k => S.refine[k].drops).join(), eff0.every((e, i) => e > 0 && near(e, eff1[i], 1e-9 * e)), S.mat.m5, [0, 1, 2, 3, 4].map(j => S.mat['m' + j]).join(), G.inhList().filter(x => x.kind !== 'info').length, G.refineInherit(), SL.map(k => S.refine[k].lv).join(), SL.map(k => S.refine[k].sp.g).join()];
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); o.inh3 = [SL.map(k => re.refine[k].t).join(), re.mat.m5, G.refineGen()];   // 저장 → 불러오기에서도 5차 그대로(다시 계승을 묻지 않음)
          G.newGradeForce = false;
          return o; }"""
        n2o = await pgN2.evaluate(N2_OPEN, saveN2)
        check(n2o['open'] == [True, 5, 4, 5, 5, True, '포구 소금'], f"7부 틀 ②-나 (d): 시험 스위치로 열면 — 신물 열림 · 지금 땅 재료는 포구 소금(7부 이후), 6부까지의 땅은 그대로(천축 향목) · 재련 5차 · 재료 칸이 보임 {n2o['open']}")
        check(n2o['always'] == ['28,29', 0] and n2o['never'] == ['24,25', 0], f"7부 틀 ②-나 (d): 드롭 운 최대 → 신물 I~II(짐승 없음), 운 거의 0 → 영물 I~II(깃든 짐승 있음) {n2o['always']} {n2o['never']}")
        g, r_, v = n2o['gate'], n2o['raid'], n2o['vault']
        check(0.045 < g[0] < 0.075 and 0.125 < r_[0] < 0.175 and 0.22 < v[0] < 0.28 and 0.12 < g[1] < 0.38 and 0.18 < r_[1] < 0.32 and 0.18 < v[1] < 0.32 and g[2] == r_[2] == v[2] == 0 and n2o['win'] == 1,
              f"7부 틀 ②-나 (d): 신물 드롭 확률 — 수문장 약 6% · 레이드 약 15% · 곳간 약 25%(5부 영물과 같은 틀), 그 가운데 II는 약 25%, 나머지는 영물 I~II · 수문장 승리 보상에서도 나온다 {g} {r_} {v} {n2o['win']}")
        check(n2o['m1'] == [2, 2, '0,1,2,0', 'false,true,true,false', True] and n2o['m2'] == [21, '0,0,0,1', 'true,true,true,true', 0] and n2o['m3'] == [0, 0, 0, 0, 0, '4,0,0,0,4', 4, 4] and n2o['m4'] == [2, '0,2,0,0,0', True, 2],
              f"7부 틀 ②-나 (d): 신물 4개 → 위 단계(깃든 짐승 수 그대로) · I 64개 → IV 1개(21번) · 영물 IV 4개는 신물로 합성 안 됨 · 신물 IV는 끝 · 영물끼리 합성은 예전 그대로 {n2o['m1']} {n2o['m2']} {n2o['m3']} {n2o['m4']}")
        check(n2o['k1'] == ['2,2,2,2,2', '00500', True, True, '00500'] and n2o['k1b'] == ['3,3,3,3,3', '00050'] and n2o['k2'] == ['-1,-1,-1,-1,-1', '00000', '{}', '0,0,0,0,0'],
              f"7부 틀 ②-나 (d): 깃든 짐승 — 영물을 하나 가진 채 신물을 끼면 그 짐승 효과가 영물을 낀 때와 같고(5칸 효과 그대로), 영물이 하나도 없으면 짐승이 없다(저절로 코끼리가 되지 않음) {n2o['k1']} {n2o['k1b']} {n2o['k2']}")
        rt = n2o['ratio']
        check(abs(rt[0] - 1.12 * 1.5) < 0.004 and abs(rt[1] - 1.12 * 1.5) < 0.002 and abs(rt[2] - rt[3]) < 0.004 and 1.66 < rt[2] < 1.69 and 1.65 < n2o['five'][0] < 1.80 and 1.65 < n2o['five'][1] < 1.80,
              f"7부 틀 ②-나 (d): 영물 III → 신물 I — 장착 효과 비 ×1.12 × ×1.5 = 약 1.68(NEW_GRADE_STEP 하나로 정해짐), 무기 칸 하나의 공격력도 같은 비, 다섯 칸 모두 갈아 끼우면 공격력·체력 비 {rt} {n2o['five']}")
        check(n2o['cr'] == [[False, False, True], [False, False, True], [False, False, True], [False, False, True]] and n2o['cr2'] == [28, True, '1,1', 77, 123456, 28, True, 1] and n2o['cr3'] == [28, False, '0,4'] and n2o['cr4'] == [False, False, True] and n2o['cr5'] == [False, False],
              f"7부 틀 ②-나 (d): 올림 제작(영물 IV 1 + 포구 소금 2,000 + 보석 80만 → 신물 I) — 영물 IV · 재료 · 보석이 하나라도 모자라면 안 되고 아무것도 안 줄며, 갖추면 그만큼만 줄고 신물 I이 낀다(이미 있으면 새 장비 표시 없음), 없는 칸·닫힘이면 안 됨 {n2o['cr']} {n2o['cr2']} {n2o['cr3']} {n2o['cr4']} {n2o['cr5']}")
        check(n2o['gain'] == [10, 10, 2045] and n2o['inh1'] == ['weapon,armor,helm,shoulder,boots', '0:3,3:7,4:2045', True] and n2o['inh2'] == ['5,5,5,5,5', '0,0,0,0,0', True, 2055, '0,0,0,0,0', 0, False, '15,15,15,15,15', '0,0,0,0,0'] and n2o['inh3'] == ['5,5,5,5,5', 2055, 5],
              f"7부 틀 ②-나 (d): 5차 계승 — 다섯 칸 모두 재련 효과 그대로(손해 없음) +15부터 다시, 옛 재료(요괴 정수·용궁 진주·천축 향목)는 포구 소금으로 1:1, 한 번 하면 다시 안 묻고 저장 왕복에서도 5차 그대로 {n2o['gain']} {n2o['inh1']} {n2o['inh2']} {n2o['inh3']}")
        check(not n2o['bad'], f"7부 틀 ②-나 (d): 내부 확인 {n2o['bad']}")
        # (e) 화면 — 닫힘(지금 게임): [장비]는 7줄·올리기 카드 없음 / 열림(시험 스위치): 8줄·올리기 카드·신물 상세·올림·합성 단추
        N2_LOAD = r"""([save, force]) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.closePage();
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '신물용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.newGradeForce = !!force; G.newLuck = null; G.spiritLuck = null; }"""
        N2_SCR = r"""() => { const c28 = document.querySelector('#cell-28'); return {cells:document.querySelectorAll('#page .cell').length, gl:[...document.querySelectorAll('#page .gl')].map(e => e.textContent).join(','), nu:!!document.querySelector('#nuCard'), sp:!!document.querySelector('#spCard'), unseen28:!!c28 && c28.classList.contains('unseen'), lab31:(document.querySelector('#cell-31') || {getAttribute:() => ''}).getAttribute('aria-label')}; }"""
        await pgN2.evaluate(N2_LOAD, [saveN2, False])
        await tab(pgN2, 'gear')
        await pgN2.click('#seg-weapon')
        await pgN2.wait_for_timeout(500)
        n2s0 = await pgN2.evaluate(N2_SCR)
        await pgN2.screenshot(path=str(OUT / '7a-gear-closed.png'))
        check(n2s0['cells'] == 28 and n2s0['gl'].endswith('유물,영물') and '신물' not in n2s0['gl'] and not n2s0['nu'] and n2s0['sp'] and n2s0['lab31'] == '',
              f"7부 틀 ②-나 (e): 지금 게임의 [장비] 화면 — 줄은 영물까지 일곱(칸 28개), 신물 줄·올리기 카드 없음, 깃든 짐승 카드는 그대로 {n2s0}")
        await pgN2.evaluate(N2_LOAD, [saveN2, True])
        await tab(pgN2, 'gear')
        await pgN2.click('#seg-armor')
        await pgN2.click('#seg-weapon')
        await pgN2.wait_for_timeout(500)
        n2s1 = await pgN2.evaluate(N2_SCR)
        await pgN2.screenshot(path=str(OUT / '7a-gear-open.png'))
        check(n2s1['cells'] == 32 and n2s1['gl'].endswith('영물,신물') and n2s1['nu'] and n2s1['sp'] and n2s1['unseen28'] and n2s1['lab31'].startswith('귀향 검 IV'),
              f"7부 틀 ②-나 (e): 열면(시험) [장비] 화면 — 줄 여덟(칸 32개, 마지막 줄 신물 I~IV), 신물 올리기 카드, 안 가진 신물은 흐리게, 깃든 짐승 카드 그대로 {n2s1}")
        await pgN2.click('#cell-28')
        await pgN2.wait_for_timeout(300)
        n2s2 = await pgN2.evaluate("() => { const d = document.querySelector('.detail'); return {t:d ? d.textContent : '', eq:document.querySelector('#eqBtn').disabled, mg:document.querySelector('#mgBtn').textContent}; }")
        await pgN2.screenshot(path=str(OUT / '7a-gear-detail.png'))
        check('귀향 검 I' in n2s2['t'] and '신물' in n2s2['t'] and '장착 효과' in n2s2['t'] and '대장장이에게 영물 IV' in n2s2['t'] and n2s2['eq'] and n2s2['mg'] == '4개 모이면 합성',
              f"7부 틀 ②-나 (e): 안 가진 신물 I를 누르면 이름·등급·장착/보유 효과·얻는 법 안내가 뜨고 장착 단추는 꺼져 있다 {n2s2}")
        # 올림 제작(화면): 재료가 모자라면 단추가 꺼져 있고 갖추면 켜져 → 누르면 신물 I이 되어 낀다
        n2u0 = await pgN2.evaluate("() => { const G = window.__game, S = G.S, K = 'weapon'; S.gear[K].count[27] = Math.max(1, S.gear[K].count[27]); S.gear[K].seen[27] = true; S.mat.m5 = G.NEW_CRAFT.mat - 1; S.gems = G.NEW_CRAFT.gems + 5000; return null; }")
        await pgN2.wait_for_timeout(500)
        n2u1 = await pgN2.evaluate("() => ({dis:document.querySelector('#nuBtn').disabled, txt:document.querySelector('#nuTxt').textContent})")
        await pgN2.evaluate("() => { window.__game.S.mat.m5 = window.__game.NEW_CRAFT.mat; }")
        await pgN2.wait_for_timeout(500)
        n2u2 = await pgN2.evaluate("() => ({dis:document.querySelector('#nuBtn').disabled, txt:document.querySelector('#nuTxt').textContent})")
        await pgN2.screenshot(path=str(OUT / '7a-gear-craft-ready.png'))
        await pgN2.click('#nuBtn')
        await pgN2.wait_for_timeout(400)
        n2u3 = await pgN2.evaluate("() => { const S = window.__game.S, c = document.querySelector('#cell-28'); return {c28:S.gear.weapon.count[28], eq:S.equip.weapon, m5:S.mat.m5, gemsOk:S.gems >= 0 && S.gems < 20000, unseen:c.classList.contains('unseen'), dis:document.querySelector('#nuBtn').disabled}; }")
        await pgN2.screenshot(path=str(OUT / '7a-gear-crafted.png'))
        check(n2u1['dis'] and '귀향 검 I' in n2u1['txt'] and '포구 소금' in n2u1['txt'] and not n2u2['dis'] and n2u3['c28'] == 1 and n2u3['eq'] == 28 and n2u3['m5'] == 0 and n2u3['gemsOk'] and not n2u3['unseen'] and n2u3['dis'],
              f"7부 틀 ②-나 (e): 올리기 카드 — 재료 1개 모자라면 단추가 꺼지고(필요 글에 영물 IV·포구 소금·보석), 갖추면 켜지며, 누르면 귀향 검 I이 되어 끼워지고 재료·보석이 줄며 단추가 다시 꺼진다 {n2u1} {n2u2} {n2u3}")
        await pgN2.evaluate("() => { const S = window.__game.S; S.gear.weapon.count[28] = 9; S.gear.weapon.seen[28] = true; }")
        await pgN2.click('#cell-29'); await pgN2.click('#cell-28')
        await pgN2.wait_for_timeout(300)
        n2m0 = await pgN2.evaluate("() => document.querySelector('#mgBtn').textContent")
        await pgN2.click('#mgBtn')
        await pgN2.wait_for_timeout(300)
        n2m1 = await pgN2.evaluate("() => { const S = window.__game.S; return [S.gear.weapon.count.slice(28, 32).join(), S.equip.weapon]; }")
        check(n2m0 == '4개 합성 ×2' and n2m1 == ['1,2,0,0', 28], f"7부 틀 ②-나 (e): 신물 9개(1개는 낀 것) → [4개 합성 ×2] 단추 → 신물 I 1 · II 2개가 되고 낀 장비는 그대로 {n2m0} {n2m1}")
        # 다른 화면이 안 깨지는지(오류는 맨 끝 오류 목록에 잡힘): 재련 · 조합 · 세트 · 장신구 · 세공 · 신화 · 가방
        n2t = {}
        for seg in ['refine', 'craft', 'set', 'acc', 'amber', 'myth', 'armor', 'weapon']:
            await pgN2.click('#seg-' + seg)
            await pgN2.wait_for_timeout(250)
            n2t[seg] = await pgN2.evaluate("() => document.querySelector('#page').textContent.length")
        N2_BAG = "() => [...document.querySelectorAll('#bagStack .stk')].some(e => !e.classList.contains('gone') && e.textContent.includes('포구 소금'))"   # 숨은 칸(.gone)은 글자는 있어도 안 보인다
        await tab(pgN2, 'bag')
        await pgN2.wait_for_timeout(300)
        n2b1 = await pgN2.evaluate(N2_BAG)
        await pgN2.screenshot(path=str(OUT / '7a-bag-open.png'))
        await pgN2.evaluate(N2_LOAD, [saveN2, False])
        await tab(pgN2, 'gear'); await tab(pgN2, 'bag')
        await pgN2.wait_for_timeout(300)
        n2b0 = await pgN2.evaluate(N2_BAG)
        await pgN2.evaluate("() => { window.__game.S.mat.m5 = 5; }")
        await tab(pgN2, 'gear'); await tab(pgN2, 'bag')
        await pgN2.wait_for_timeout(300)
        n2b2 = await pgN2.evaluate(N2_BAG)
        check(all(v > 200 for v in n2t.values()) and n2b1 and not n2b0 and n2b2,
              f"7부 틀 ②-나 (e): [장비]의 다른 칸(재련·조합·세트·장신구·세공·신화·방어구·무기)이 열려도 화면이 안 깨지고, 가방의 「포구 소금」은 열리거나 가진 때만 보인다(지금 게임엔 안 보임) {n2t} 열림 {n2b1} 닫힘 {n2b0} 가짐 {n2b2}")
        # 그림: 낀 장비 등급 줄 — 전설 · 유물 · 영물 · 신물의 장식·무기빛 색(앞 · 쏘기/휘두르기 · 뒤)
        n2sheet = await pgN2.evaluate(r"""() => { const G = window.__game, Z = 3, W = 64 * Z, GR = [4, 7, 8, 9], CL = ['musa', 'sulsa'];
          const cv = document.createElement('canvas'); cv.width = W * GR.length; cv.height = W * 3 * CL.length + 40; const g = cv.getContext('2d'); g.imageSmoothingEnabled = false;
          g.fillStyle = '#3a4660'; g.fillRect(0, 0, cv.width, cv.height);
          const look = {outfit:'auto', hair:'#241c26', hat:'class', skin:0};
          CL.forEach((c, ci) => GR.forEach((gr, j) => [['right', 0], ['right', 3], ['up', 0]].forEach(([d, f], r) => { const sp = G.personSprite(c, look, gr, gr, d, f, false, {job:0}); g.drawImage(sp, j * W, (ci * 3 + r) * W, W, W); })));
          g.font = 'bold 22px sans-serif'; g.fillStyle = '#fff'; GR.forEach((gr, j) => g.fillText(G.GRADES[gr].name + ' ' + G.GRADES[gr].color, j * W + 6, W * 3 * CL.length + 28));
          return cv.toDataURL(); }""")
        (OUT / '7a-hero-grades.png').write_bytes(base64.b64decode(n2sheet.split(',')[1]))   # 전설 · 유물 · 영물 · 신물 한 벌(무사 · 술사)
        await ctxN2.close()

        # 6부 버들골(2026-11-29): 첫 땅(세계 11 · 91~95장 · 이야기 23개)을 「넣기」까지 — 수치는 설계서 [후보] 그대로(튜닝 아님). 건너기·사냥터·레이드·이야기·보상·연출이 막히지 않는지 본다
        #   ① 연출 열쇠(cutCheck 91~)와 연출 수 ② 이야기 23개가 단계·레벨 문에 안 막힘(진짜 보스·레이드 싸움) ③ 건너기·1단계 몬스터·잡몹 표(tkHas) ④ 레이드 셋 + 입문 레이드
        #   ⑤ 손님 영혼·싸리말·새벽 장닭·주막 일꾼 옷이 저장→불러오기에서 남음 ⑥ 5부 끝에서 끝없는 신화를 하던 옛 저장이 91장 첫 퀘스트로 이어짐 · 화면 캡처 6e-*.png
        ctxB = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        bp = await ctxB.new_page()
        watch(bp, errors, '버들골 ')
        await fresh(bp)
        await signup(bp, 'p6atest', 'abcd', '버들용사')
        await bp.wait_for_timeout(500)
        P6_LOAD = r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          // ⑥ 5부 끝에서 끝없는 신화를 2번 깨고 있던 9판 저장(main = 349) → 91장 첫 퀘스트, 횟수 2는 myth에
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '버들용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld();
          out.mig = [S.quest.main, S.quest.myth, S.quest.sv, G.MAIN_Q[S.quest.main].ch, G.MAIN_Q[S.quest.main].t, S.world, G.MAIN_Q[S.quest.main].k];
          out.pre = [document.body.classList.contains('people'), G.crossReady(), G.WORLD_NAME[11]];
          // ① 연출: 91장부터 열쇠(배경·인물·말한 사람)가 모두 게임에 있고, 이야기 23개 모두 연출이 있다
          // 2026-11-30 독뫼산성(96~99장, 16개)이 뒤에 붙어 `ch >= 91`만으로는 39개가 되므로 이 묶음(버들골)은 91~95장(`ch <= 95`)만 센다(cutCheck(91)은 끝까지 보는 더 넓은 검사라 그대로)
          out.cutBad = G.cutCheck(91); out.n = G.MAIN_Q.filter(q => q.ch >= 91 && q.ch <= 95).length; out.noCut = G.MAIN_Q.filter(q => q.ch >= 91 && q.ch <= 95 && !q.c && !q.cs).map(q => q.t);
          out.cutN = G.MAIN_Q.filter(q => q.ch >= 91 && q.ch <= 95).reduce((n, q) => n + (q.cs ? q.cs.length : q.c ? 1 : 0), 0); out.open91 = (G.CH_OPEN[91] || []).length; out.chs = [91, 92, 93, 94, 95].map(c => G.CHAPTERS[c]);
          out.themes = G.SEAS[11].regions.map(r => [r.theme, !!G.THEMES[r.theme], !!G.ISO_THEME[r.theme]]);
          return out; }"""
        p6save = json.loads((ROOT / 'tools' / 'beta_saves' / '90_musa_ind3_end.json').read_text(encoding='utf-8'))['save']
        b0 = await bp.evaluate(P6_LOAD, p6save)
        await bp.wait_for_timeout(500)
        # 건너기 카드(건너기 전): [수련] → [환생]에 「버들골로」 카드가 보인다
        await tab(bp, 'grow'); await bp.wait_for_timeout(250)
        await bp.click('#gv-reb'); await bp.wait_for_timeout(400)
        b0['card'] = await bp.evaluate("() => { const c = document.querySelector('#crossCard11'); if (c) c.scrollIntoView({block:'center'}); return c ? c.textContent.replace(/\\s+/g, ' ').trim() : ''; }")
        await bp.wait_for_timeout(300)
        await bp.screenshot(path=str(OUT / '6e-4_버들골_건너기카드.png'))
        check(b0['mig'] == [347, 2, 10, 91, '사람의 땅으로', 10, 'world'] and b0['pre'] == [False, True, '버들골'],
              f"6부 ⑥ 옛 저장: 5부 끝에서 끝없는 신화를 2번 깨던 용사가 91장 첫 퀘스트 「사람의 땅으로」로 이어지고(깬 횟수 2는 보존) 5부 끝에서는 건널 수 있다 {b0['mig']} {b0['pre']}")
        check(not b0['cutBad'] and not b0['noCut'] and b0['n'] == 23 and b0['cutN'] >= 55 and b0['open91'] == 4 and b0['chs'][0] == '91장 · 이름 없는 줄' and b0['chs'][4] == '95장 · 싸리말 타고 가시오'
              and all(a and b for _, a, b in b0['themes']),
              f"6부 ① 연출: 91~95장 이야기 {b0['n']}개 모두 연출이 있고({b0['cutN']}컷 + 91장 여는 연출 {b0['open91']}컷), 배경·인물·말한 사람 열쇠가 모두 게임에 있고, 지역 지도 테마 셋이 평면·쿼터뷰 표 모두에 있다 {b0['cutBad'][:6]} {b0['noCut'][:3]} {b0['themes']}")
        check('버들골' in b0['card'] and '건넜어요' not in b0['card'], f"6부 ③ [수련] → [환생]에 「버들골로」 건너기 카드가 보이고 아직 안 건넜다 {b0['card'][:60]}")
        P6_CROSS = r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          const atk0 = G.ST.atk, hp0 = G.ST.maxHp;
          out.ready = G.crossReady(); out.cross = G.doCross(); if (G.inhPending()) G.inhDo(); G.refreshStats();
          out.w = S.world; out.cap = G.levelCap(); out.stage = S.stage; out.lv = S.level; out.name = G.WORLD_NAME[S.world]; out.reg = G.curRegion(1).name; out.ready2 = G.crossReady();
          out.tone = ['india', 'people', 'w11'].map(c => document.body.classList.contains(c));
          out.tk = [G.tkHas(11), JSON.stringify(G.TANK_REF[11]), G.tkHas(10)];
          out.atk = isFinite(G.ST.atk) && G.ST.atk > 0 && isFinite(G.power(G.ST)) && G.ST.atk >= atk0 * 0.999 && G.ST.maxHp >= hp0 * 0.999;
          G.setStage(1); const seen = new Set(); let maxN = 0, okAll = true;   // 용사가 바로바로 잡으니 80틱 동안 나온 것을 모아서 본다
          for (let i = 0; i < 80; i++){ G.update(0.05); const ms = G.mobs.filter(m => !m.dead && !m.raid); maxN = Math.max(maxN, ms.length); for (const m of ms){ seen.add(m.name); if (!(isFinite(m.maxHp) && m.maxHp > 0 && isFinite(m.atk) && m.atk > 0)) okAll = false; } }
          out.mobs = [maxN, okAll, [...seen].sort().join('·')];
          out.regs = G.SEAS[11].regions.map(r => r.name).join('·'); out.here = [1, 11, 21, 40].map(s => G.curRegion(s).name); out.label = [1, 21].map(s => G.stageLabel(s));
          out.jin = [G.jinOpen(10), G.jinOpen(11)]; out.raids = [0, 1, 2].map(i => G.seaRaidInfo(11, i).label).join('·'); out.keys = [0, 1, 2].map(i => G.seaRaidInfo(11, i).key).join('');
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.world, re.best.s11, re.best.l11, re.quest.sv, re.quest.main === S.quest.main];
          return out; }"""
        b1 = await bp.evaluate(P6_CROSS)
        await bp.wait_for_timeout(500)
        check(b1['ready'] and b1['cross'] and b1['w'] == 11 and b1['cap'] == 633 and b1['stage'] == 1 and b1['lv'] == 600 and b1['name'] == '버들골' and b1['reg'] == '넘이고개' and not b1['ready2'] and b1['tone'] == [False, True, True] and b1['re'][:5] == [11, 1, 600, 10, True],
              f"6부 ③ 건너기: 수미산 5부를 마치면 버들골로 건너가고(상한 633, 단계만 1부터, Lv.600 그대로), 화면 톤이 바뀌고, 다시 불러와도 그대로 {b1['w']} {b1['cap']} {b1['stage']} {b1['lv']} {b1['tone']} {b1['re']}")
        check(b1['tk'][0] and b1['tk'][2] and b1['atk'] and b1['mobs'][0] >= 1 and b1['mobs'][1] and b1['mobs'][2] in ('고개 객귀', '떠도는 몽달귀', '고개 객귀·떠도는 몽달귀')
              and b1['regs'] == '넘이고개·금줄 골목·관아 앞' and b1['here'] == ['넘이고개', '금줄 골목', '관아 앞', '관아 앞'] and b1['label'] == ['넘이고개 1-1', '관아 앞 3-1'] and b1['jin'] == [True, False]
              and b1['raids'] == '금줄 끊긴 밤·마른 하늘·싸리말 배웅' and b1['keys'] == 'w0w1w2',
              f"6부 ③ 버들골 1단계: 잡몹 표(탱크 기준)가 있고 능력치가 멀쩡하고, 1단계에 객귀·몽달귀가 나오고 몬스터 수·체력·공격이 모두 정상이다 {b1['tk']} {b1['mobs']} {b1['here']} {b1['label']} {b1['raids']} {b1['keys']}")
        # 화면: 버들골 1-1(넘이고개) · 관아 앞 사냥터(21단계) · 4-10 손님 보스(40단계)
        SHOT6 = "(s) => { const G = window.__game; G.closePage(); G.hideModal && G.hideModal(); G.setStage(s); for (let i = 0; i < 160; i++) G.update(0.05); }"
        await bp.evaluate(SHOT6, 1); await bp.wait_for_timeout(500); await bp.screenshot(path=str(OUT / '6e-1_버들골_1-1.png'))
        await bp.evaluate(SHOT6, 21); await bp.wait_for_timeout(500); await bp.screenshot(path=str(OUT / '6e-2_버들골_관아앞.png'))
        await bp.evaluate("() => { const G = window.__game, S = G.S; window.__k6 = {lv:S.level, ms:S.maxStage, b:S.best.s11, l:S.best.l11}; S.level = 633; S.maxStage = 40; S.best.s11 = 40; S.best.l11 = 633; G.closePage(); G.refreshStats(); G.setStage(40); G.startBoss(); for (let i = 0; i < 80 && !G.bossRef; i++) G.update(0.05); const B = G.bossRef; if (B){ B.hp = B.maxHp = 1e300; B.atk = 0; B.aoe = 0; } for (let i = 0; i < 50; i++) G.update(0.05); }")
        await bp.wait_for_timeout(400); await bp.screenshot(path=str(OUT / '6e-3_버들골_손님보스.png'))
        b3 = await bp.evaluate("() => { const G = window.__game; const S = G.S, K = window.__k6, r = {boss:G.bossRef ? G.bossRef.name : '', t:G.bossRef ? G.bossRef.type : ''}; if (G.bossRef) G.bossRef.dead = true; S.level = K.lv; S.maxStage = K.ms; S.best.s11 = K.b; S.best.l11 = K.l; G.refreshStats(); G.setStage(1); for (let i = 0; i < 40; i++) G.update(0.05); return r; }")
        check(b3['boss'] == '손님' and b3['t'] == 'sonnim', f"6부 ③ 관아 앞 4-10 단계 보스는 새 몬스터 「손님」이다(그림이 나오고 멈추지 않음) {b3}")
        # ④ 입문 레이드: 새 땅에 막 들어선 용사도 하나는 바로 할 수 있다
        b4 = await bp.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; S.raid.tk = 3; const info = G.entryInfo(); const ok = G.startEntry(), started = !!(G.raid && G.raid.info.entry);
          for (let i = 0; i < 4000 && G.raid; i++) G.update(0.05);
          return {open:G.entryRaidOpen(), name:info.bossName, label:info.label, ok, started, first:!!S.entry.first[11], wins:S.entry.wins, tk:S.raid.tk}; }""")
        check(b4['open'] and b4['ok'] and b4['started'] and b4['first'] and b4['wins'] >= 1 and b4['name'] == '고갯마루 두억시니' and b4['label'] == '입문 레이드 · 고갯마루 들머리' and b4['tk'] == 2,
              f"6부 ④ 입문 레이드(고갯마루 두억시니): 버들골에 막 들어선 용사가 들어가 깨고 첫 클리어 보상을 받고 토벌패 1개를 쓴다 {b4}")
        # ② 이야기 23개: 91~95장 전체를 진짜 보스·레이드 싸움으로 따라간다(단계·레벨 문, 레이드 열림·첫 토벌)
        p6 = await bp.evaluate(RUN_IND, 11)
        await bp.wait_for_timeout(700)
        p6['title'] = await bp.evaluate("() => { const S = window.__game.S; return ['saram', 'p6a'].filter(k => S.title.own[k]); }")
        check(not p6.get('stuck') and p6['q'] == p6['end'] == 370 and p6['w'] == 11 and p6['chs'] == [91, 92, 93, 94, 95] and p6['next'] == '산성으로' and p6['nextK'] == 'world' and p6['lv'] == 633 and p6['cap'] == 633 and p6['regs'] == ['넘이고개', '금줄 골목', '관아 앞'] and p6['st'] >= 41,
              f"6부 ② 91장부터 95장까지 이야기 23개가 단계·레벨 문에 안 막히고 이어지고(진짜 보스·레이드 싸움) 끝나면 96장 첫 퀘스트 「산성으로」(독뫼산성으로 건너기)로 이어진다 — 2026-11-30 독뫼산성이 들어와 「끝없는 신화 3번째」에서 바뀜(깬 횟수 2는 quest.myth에 그대로) {p6.get('stuck')} {p6['q']}/{p6['end']} {p6['chs']} {p6['next']} Lv{p6['lv']} {p6['st']}단계")
        check(p6['bosses'].get('26') == '마른 자취' and p6['bosses'].get('40') == '손님' and '수문장' in p6['bosses'].get('39', '') and '수문장' in p6['bosses'].get('19', ''),
              f"6부 ② 이야기 속 보스: 26단계 「마른 자취」(94장)·40단계 「손님」(95장), 9번째 단계마다 수문장 {p6['bosses']}")
        check(all(p6['raid'].get(k, {}).get('start') and p6['raid'][k]['open'] and not p6['raid'][k]['early'] and p6['raid'][k]['first'] for k in ('w0', 'w1', 'w2')) and [p6['raid'][k]['boss'] for k in ('w0', 'w1', 'w2')] == ['골목 역귀 떼', '마른 자취', '손님'],
              f"6부 ④ 버들골 레이드 셋(금줄 끊긴 밤·마른 하늘·싸리말 배웅)이 그 단계(2-4·3-8·4-3)에 닿으면 열리고 실제로 싸워서 첫 토벌을 받는다 {p6['raid']}")
        P6_AFTER = r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          const pi = G.PETS.findIndex(p => p.name === '새벽 장닭');
          out.own = [!!S.soul.own.sonnim, !!S.mount.own.ssarimal, !!S.av.own.c_jumak, S.mount.ride]; out.pet0 = [pi >= 0, pi >= 0 ? G.PETS[pi].part : -1, pi >= 0 ? G.PETS[pi].g : -1];
          S.pets.lv[pi] = 4; S.pets.star = S.pets.star || {}; G.refreshStats();
          const re = G.mergeState(JSON.parse(JSON.stringify(S)));
          out.re = [!!re.soul.own.sonnim, !!re.mount.own.ssarimal, !!re.av.own.c_jumak, re.pets.lv[pi], re.world, re.quest.main, re.quest.myth, re.myth ? 1 : 0];
          out.mythGot = G.MYTHS.filter(m => S.myth[m.k] > 0).length;
          G.buildTab('pet'); out.cell = !!document.querySelector('.pcell[data-i="' + pi + '"]');
          return out; }"""
        p6['after'] = await bp.evaluate(P6_AFTER)
        a = p6['after']
        check(a['own'][:3] == [True, True, True] and a['pet0'] == [True, 11, 4] and a['re'][:7] == [True, True, True, 4, 11, 370, 2] and a['cell'] and p6['title'] == ['saram', 'p6a'],
              f"6부 ⑤ 새로 얻는 것: 손님 영혼(95장)·싸리말(95장)·주막 일꾼 옷(93장)·새벽 장닭(펫 목록에 있음)이 저장→불러오기 뒤에도 남고, 별호 「사람의 땅에 닿은 용사」·「싸리말을 엮은 자」를 얻는다 {a} {p6['title']}")
        # 화면: 91장 여는 연출 · 95장 싸리말 배웅 연출 · 싸리말을 탄 용사
        await bp.evaluate("() => { const G = window.__game; G.closePage(); G.hideModal && G.hideModal(); G.quiet = false; G.playCut(G.CH_OPEN[91].slice(0, 2), {title:G.CHAPTERS[91]}); }")
        await bp.wait_for_timeout(1500); cut91 = await bp.is_visible('#cut'); await bp.screenshot(path=str(OUT / '6e-5_91장_여는연출.png')); await bp.click('#cutSkip')
        await bp.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '싸리말 타고 가시오'); G.playCut(G.qShots(q).slice(2, 3), {title:G.CHAPTERS[95]}); }")
        await bp.wait_for_timeout(1500); cut95 = await bp.is_visible('#cut'); await bp.screenshot(path=str(OUT / '6e-6_95장_싸리말.png')); await bp.click('#cutSkip')
        await bp.evaluate("() => { const G = window.__game; G.quiet = true; G.powK = 1; G.S.mount.ride = 'ssarimal'; G.refreshStats(); G.closePage(); G.setStage(1); for (let i = 0; i < 120; i++) G.update(0.05); for (const m of G.mobs) m.dead = true; G.hero.holdT = 99; G.hero.target = null; for (let i = 0; i < 20; i++) G.update(0.05); }")
        await bp.wait_for_timeout(500); await bp.screenshot(path=str(OUT / '6e-7_싸리말_탄_용사.png'))
        check(cut91 and cut95 and all((OUT / n).exists() for n in ('6e-1_버들골_1-1.png', '6e-2_버들골_관아앞.png', '6e-3_버들골_손님보스.png', '6e-4_버들골_건너기카드.png', '6e-5_91장_여는연출.png', '6e-6_95장_싸리말.png', '6e-7_싸리말_탄_용사.png')),
              f"6부 화면: 91장 여는 연출·95장 싸리말 연출이 실제로 뜨고, 캡처 7장(6e-1~7)이 저장됐다 {cut91} {cut95}")
        # 6부 독뫼산성(2026-11-30): 둘째 땅(세계 12 · 96~99장 · 이야기 16개)을 「넣기」까지 — 수치는 설계서 [후보] 그대로(튜닝 아님). 건너기·사냥터·레이드·이야기·보상·연출이 막히지 않는지 본다
        #   ① 연출 열쇠(cutCheck 96~)와 연출 수 ② 이야기 16개가 단계·레벨 문에 안 막힘(진짜 보스·레이드 싸움) ③ 건너기·1단계 몬스터·잡몹 표(tkHas)·레벨 문 ④ 레이드 셋 + 입문 레이드
        #   ⑤ 새 보상(스승의 손목 띠·의병 철릭·별호)이 저장→불러오기에서 남고 손목 띠가 받는 피해를 줄임 ⑥ 버들골을 마친 옛 저장(95장 끝, 이야기 370개)이 96장 첫 퀘스트로 이어짐 · 화면 캡처 6f-*.png
        ctxD = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        dp = await ctxD.new_page()
        watch(dp, errors, '독뫼산성 ')
        await fresh(dp)
        await signup(dp, 'p6btest', 'abcd', '산성용사')
        await dp.wait_for_timeout(500)
        P6B_LOAD = r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          // ⑥ 버들골 이야기(95장)를 마치고 끝없는 신화 없이 서 있던 저장(main = 370, 신화 보물 둘, 이야기 판 10) → 96장 첫 퀘스트
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '산성용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld();
          out.mig = [S.quest.main, S.quest.myth, S.quest.sv, G.MAIN_Q[S.quest.main].ch, G.MAIN_Q[S.quest.main].t, S.world, G.MAIN_Q[S.quest.main].k, S.level];
          out.pre = [document.body.classList.contains('people'), G.crossReady(), G.WORLD_NAME[12], G.LV_CAP[12], G.WORLD_MAX];
          // ① 연출: 96장부터 열쇠(배경·인물·말한 사람)가 모두 게임에 있고, 이야기 16개 모두 연출이 있다
          out.cutBad = G.cutCheck(96); out.n = G.MAIN_Q.filter(q => q.ch >= 96 && q.ch <= 99).length; out.noCut = G.MAIN_Q.filter(q => q.ch >= 96 && q.ch <= 99 && !q.c && !q.cs).map(q => q.t);   // 2026-11-30 눈벌(100~104장, 21개)이 뒤에 붙어 이 묶음(독뫼산성)은 96~99장(`ch <= 99`)만 센다(cutCheck(96)은 끝까지 보는 더 넓은 검사라 그대로)
          out.cutN = G.MAIN_Q.filter(q => q.ch >= 96 && q.ch <= 99).reduce((n, q) => n + (q.cs ? q.cs.length : q.c ? 1 : 0), 0); out.open96 = (G.CH_OPEN[96] || []).length; out.chs = [96, 97, 98, 99].map(c => G.CHAPTERS[c]);
          out.themes = G.SEAS[12].regions.map(r => [r.theme, !!G.THEMES[r.theme], !!G.ISO_THEME[r.theme]]);
          out.perCh = [96, 97, 98, 99].map(c => G.MAIN_Q.filter(q => q.ch === c).length);
          out.mythHave = G.MYTHS.filter(m => S.myth[m.k] > 0).length; out.tti0 = S.myth.tti || 0; out.av0 = !!S.av.own.c_uibyeong;
          return out; }"""
        p6bsave = json.loads((ROOT / 'docs' / 'patch-sea' / 'sim' / 'save_musa_p6a.json').read_text(encoding='utf-8'))
        d0 = await dp.evaluate(P6B_LOAD, p6bsave)
        await dp.wait_for_timeout(500)
        # 건너기 카드(건너기 전): [수련] → [환생]에 「독뫼산성으로」 카드가 보인다
        await tab(dp, 'grow'); await dp.wait_for_timeout(250)
        await dp.click('#gv-reb'); await dp.wait_for_timeout(400)
        d0['card'] = await dp.evaluate("() => { const c = document.querySelector('#crossCard12'); if (c) c.scrollIntoView({block:'center'}); return c ? c.textContent.replace(/\\s+/g, ' ').trim() : ''; }")
        await dp.wait_for_timeout(300)
        await dp.screenshot(path=str(OUT / '6f-3_독뫼산성_건너기카드.png'))
        check(d0['mig'] == [370, 2, 10, 96, '산성으로', 11, 'world', 633] and d0['pre'] == [True, True, '독뫼산성', 666, 13],   # 2026-11-30 마지막 값은 세계 표 길이 `WORLD_MAX` — 눈벌이 들어와 12 → 13
              f"6부 ⑥ 옛 저장: 버들골 이야기(95장)를 마친 용사(이야기 370개·신화 보물 둘)가 96장 첫 퀘스트 「산성으로」로 이어지고(레벨 633 그대로) 버들골 끝에서 건널 수 있다 {d0['mig']} {d0['pre']}")
        check(not d0['cutBad'] and not d0['noCut'] and d0['n'] == 16 and d0['perCh'] == [4, 4, 4, 4] and d0['cutN'] >= 40 and d0['open96'] == 0 and d0['chs'] == ['96장 · 무너진 성', '97장 · 그날의 성문', '98장 · 쇠를 먹는 것', '99장 · 빈손의 길']
              and all(c for _, _, c in d0['themes']) and all(b for t, b, _ in d0['themes'] if t != 'kurama'),   # 성 오르는 길은 이미 있는 구라마 지도라 쿼터뷰 표(ISO_THEME)에만 있다(평면 표는 연출 배경 전용 — 쓰이지 않음)
              f"6부 ① 연출: 96~99장 이야기 {d0['n']}개(장마다 넷) 모두 연출이 있고({d0['cutN']}컷), 배경·인물·말한 사람 열쇠가 모두 게임에 있고, 지역 지도 테마가 쿼터뷰 표에 모두 있다 {d0['cutBad'][:6]} {d0['noCut'][:3]} {d0['themes']} {d0['perCh']}")
        check('독뫼산성' in d0['card'] and '건넜어요' not in d0['card'], f"6부 ③ [수련] → [환생]에 「독뫼산성으로」 건너기 카드가 보이고 아직 안 건넜다 {d0['card'][:60]}")
        P6B_CROSS = r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          const atk0 = G.ST.atk, hp0 = G.ST.maxHp;
          out.ready = G.crossReady(); out.cross = G.doCross(); if (G.inhPending()) G.inhDo(); G.refreshStats();
          out.w = S.world; out.cap = G.levelCap(); out.stage = S.stage; out.lv = S.level; out.name = G.WORLD_NAME[S.world]; out.reg = G.curRegion(1).name; out.ready2 = G.crossReady();
          out.tone = ['india', 'people', 'w11', 'w12'].map(c => document.body.classList.contains(c));
          out.tk = [G.tkHas(12), JSON.stringify(G.TANK_REF[12]), G.tkHas(11)];
          out.atk = isFinite(G.ST.atk) && G.ST.atk > 0 && isFinite(G.power(G.ST)) && G.ST.atk >= atk0 * 0.999 && G.ST.maxHp >= hp0 * 0.999;
          out.gate = [1, 11, 41].map(s => G.STAGE_LV[12](s)); const C12 = G.CONT[12]; out.cont = [1, 40, 41].map(st => +(C12.e0 + C12.r * (st - 1)).toFixed(2));   // contE(세기)와 같은 식
          G.setStage(1); const seen = new Set(); let maxN = 0, okAll = true;   // 용사가 바로바로 잡으니 80틱 동안 나온 것을 모아서 본다
          for (let i = 0; i < 80; i++){ G.update(0.05); const ms = G.mobs.filter(m => !m.dead && !m.raid); maxN = Math.max(maxN, ms.length); for (const m of ms){ seen.add(m.name); if (!(isFinite(m.maxHp) && m.maxHp > 0 && isFinite(m.atk) && m.atk > 0)) okAll = false; } }
          out.mobs = [maxN, okAll, [...seen].sort().join('·')];
          out.regs = G.SEAS[12].regions.map(r => r.name).join('·'); out.here = [1, 11, 21, 40].map(s => G.curRegion(s).name); out.label = [1, 21].map(s => G.stageLabel(s));
          out.jin = [G.jinOpen(11), G.jinOpen(12)]; out.raids = [0, 1, 2].map(i => G.seaRaidInfo(12, i).label).join('·'); out.keys = [0, 1, 2].map(i => G.seaRaidInfo(12, i).key).join(''); out.at = G.SEAS[12].at.join();
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.world, re.best.s12, re.best.l12, re.quest.sv, re.quest.main === S.quest.main, re.myth.tti || 0];
          return out; }"""
        d1 = await dp.evaluate(P6B_CROSS)
        await dp.wait_for_timeout(500)
        check(d1['ready'] and d1['cross'] and d1['w'] == 12 and d1['cap'] == 666 and d1['stage'] == 1 and d1['lv'] == 633 and d1['name'] == '독뫼산성' and d1['reg'] == '성 오르는 길' and not d1['ready2'] and d1['tone'] == [False, True, False, True] and d1['re'][:5] == [12, 1, 633, 10, True],
              f"6부 ③ 건너기: 버들골 6부 첫 땅을 마치면 독뫼산성으로 건너가고(상한 666, 단계만 1부터, Lv.633 그대로), 화면 톤이 바뀌고, 다시 불러와도 그대로 {d1['w']} {d1['cap']} {d1['stage']} {d1['lv']} {d1['tone']} {d1['re']}")
        check(d1['tk'][0] and d1['tk'][2] and d1['atk'] and d1['mobs'][0] >= 1 and d1['mobs'][1] and d1['mobs'][2] in ('녹슨 갑옷 원귀', '성벽 도깨비불', '녹슨 갑옷 원귀·성벽 도깨비불')
              and d1['regs'] == '성 오르는 길·무너진 성벽·닫힌 성문' and d1['here'] == ['성 오르는 길', '무너진 성벽', '닫힌 성문', '닫힌 성문'] and d1['label'] == ['성 오르는 길 1-1', '닫힌 성문 3-1'] and d1['jin'] == [True, False]
              and d1['raids'] == '그날의 성벽·쇠를 먹는 것·빈손' and d1['keys'] == 'f0f1f2' and d1['at'] == '13,24,34' and d1['gate'] == [630, 638, 662] and d1['cont'] == [204, 221.55, 222],
              f"6부 ③ 독뫼산성 1단계: 잡몹 표(탱크 기준)가 있고 능력치가 멀쩡하고, 1단계에 녹슨 갑옷 원귀·성벽 도깨비불이 나오고 몬스터 수·체력·공격이 모두 정상이다. 레벨 문 630·638·662, 세기 204·221.55·222 {d1['tk']} {d1['mobs']} {d1['here']} {d1['label']} {d1['raids']} {d1['keys']} {d1['gate']} {d1['cont']}")
        # 화면: 독뫼산성 1-1(성 오르는 길) · 닫힌 성문 사냥터(21단계) · 4-10 성의 불가사리(40단계 보스)
        SHOT6B = "(s) => { const G = window.__game; G.closePage(); G.hideModal && G.hideModal(); G.setStage(s); for (let i = 0; i < 160; i++) G.update(0.05); }"
        await dp.evaluate(SHOT6B, 1); await dp.wait_for_timeout(500); await dp.screenshot(path=str(OUT / '6f-1_독뫼산성_1-1.png'))
        await dp.evaluate(SHOT6B, 21); await dp.wait_for_timeout(500); await dp.screenshot(path=str(OUT / '6f-2_독뫼산성_닫힌성문.png'))
        await dp.evaluate("() => { const G = window.__game, S = G.S; window.__k6b = {lv:S.level, ms:S.maxStage, b:S.best.s12, l:S.best.l12}; S.level = 666; S.maxStage = 40; S.best.s12 = 40; S.best.l12 = 666; G.closePage(); G.refreshStats(); G.setStage(40); G.startBoss(); for (let i = 0; i < 80 && !G.bossRef; i++) G.update(0.05); const B = G.bossRef; if (B){ B.hp = B.maxHp = 1e300; B.atk = 0; B.aoe = 0; } for (let i = 0; i < 50; i++) G.update(0.05); }")
        await dp.wait_for_timeout(400); await dp.screenshot(path=str(OUT / '6f-4_독뫼산성_불가사리보스.png'))
        d3 = await dp.evaluate("() => { const G = window.__game; const S = G.S, K = window.__k6b, r = {boss:G.bossRef ? G.bossRef.name : '', t:G.bossRef ? G.bossRef.type : ''}; if (G.bossRef) G.bossRef.dead = true; S.level = K.lv; S.maxStage = K.ms; S.best.s12 = K.b; S.best.l12 = K.l; G.refreshStats(); G.setStage(1); for (let i = 0; i < 40; i++) G.update(0.05); return r; }")
        check(d3['boss'] == '성의 불가사리' and d3['t'] == 'bulgasari', f"6부 ③ 닫힌 성문 4-10 단계 보스는 99장의 「성의 불가사리」다(이미 있는 불가사리 그림 — 새 그림 없음) {d3}")
        # ④ 입문 레이드: 새 땅에 막 들어선 용사도 하나는 바로 할 수 있다
        d4 = await dp.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; S.raid.tk = 3; const info = G.entryInfo(); const ok = G.startEntry(), started = !!(G.raid && G.raid.info.entry);
          for (let i = 0; i < 4000 && G.raid; i++) G.update(0.05);
          return {open:G.entryRaidOpen(), name:info.bossName, label:info.label, ok, started, first:!!S.entry.first[12], wins:S.entry.wins, tk:S.raid.tk}; }""")
        check(d4['open'] and d4['ok'] and d4['started'] and d4['first'] and d4['wins'] >= 1 and d4['name'] == '성문 앞 두억시니' and d4['label'] == '입문 레이드 · 성문 들머리' and d4['tk'] == 2,
              f"6부 ④ 입문 레이드(성문 앞 두억시니): 독뫼산성에 막 들어선 용사가 들어가 깨고 첫 클리어 보상을 받고 토벌패 1개를 쓴다 {d4}")
        # 화면: 레이드 「쇠를 먹는 것」(성의 불가사리)의 싸움 장면 — 첫 대사가 말풍선으로 뜨는지(임시 글) 본다
        d5 = await dp.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = false; G.closePage(); G.hideModal && G.hideModal();
          window.__k6d = {lv:S.level, ms:S.maxStage, b:S.best.s12, l:S.best.l12}; S.level = 666; S.best.s12 = 40; S.best.l12 = 666; S.maxStage = 40; G.refreshStats(); S.raid.tk = 3; G.gateOff = true;
          const ok = G.startRaid(1), R = G.raid; let said = -1, nm = '';
          if (R){ const B = R.boss; nm = R.info.bossName; B.hp = B.maxHp = 1e300; B.atk = 0; B.aoe = 0; for (let i = 0; i < 70; i++) G.update(0.05); said = R.said; }
          return {ok, said, nm, line:R ? (R.info.say || []).join('|') : ''}; }""")   # gateOff: 레이드는 이야기가 와야 열리니 시험에서만 잠깐 문을 끈다(바로 아래에서 되돌림)
        await dp.wait_for_timeout(300); await dp.screenshot(path=str(OUT / '6f-5_독뫼산성_레이드.png'))
        await dp.evaluate("""() => { const G = window.__game, S = G.S, K = window.__k6d; G.quiet = true; for (let i = 0; i < 2400 && G.raid; i++) G.update(0.05);   // 이길 수 없는 보스(체력 무한) — 제한 시간이 다 되어 끝나게 둬서 첫 토벌 기록(S.raid.first)은 건드리지 않는다
          G.gateOff = false; S.level = K.lv; S.maxStage = K.ms; S.best.s12 = K.b; S.best.l12 = K.l; G.refreshStats(); G.setStage(1); for (let i = 0; i < 20; i++) G.update(0.05); }""")
        check(d5['ok'] and d5['nm'] == '성의 불가사리' and d5['said'] >= 0 and '쥔 것일수록 달다' in d5['line'], f"6부 ④ 레이드 싸움 화면: 「쇠를 먹는 것」 보스가 나와 대사가 붙어 있다 {d5}")  # 2026-11-30 글 다듬기로 대사가 「꽉 쥔 것일수록 달다…」로 바뀜(예전 「쥘수록 달다」)
        # ② 이야기 16개: 96~99장 전체를 진짜 보스·레이드 싸움으로 따라간다(단계·레벨 문, 레이드 열림·첫 토벌)
        await dp.evaluate("() => { const G = window.__game; G.quiet = true; G.closePage(); G.hideModal && G.hideModal(); }")
        p6b = await dp.evaluate(RUN_IND, 12)
        await dp.wait_for_timeout(700)
        p6b['title'] = await dp.evaluate("() => { const S = window.__game.S; return ['saram', 'p6a', 'p6b'].filter(k => S.title.own[k]); }")
        check(not p6b.get('stuck') and p6b['q'] == p6b['end'] == 386 and p6b['w'] == 12 and p6b['chs'] == [96, 97, 98, 99] and p6b['next'] == '혼자 가는 눈길' and p6b['nextK'] == 'world' and p6b['lv'] == 666 and p6b['cap'] == 666 and p6b['regs'] == ['성 오르는 길', '무너진 성벽', '닫힌 성문'] and p6b['st'] >= 41,
              f"6부 ② 96장부터 99장까지 이야기 16개가 단계·레벨 문에 안 막히고 이어지고(진짜 보스·레이드 싸움) 끝나면 100장 첫 퀘스트 「혼자 가는 눈길」(눈벌로 건너기)로 이어진다 — 2026-11-30 눈벌이 들어와 「끝없는 신화 3번째」에서 바뀜(깬 횟수 2는 quest.myth에 그대로) {p6b.get('stuck')} {p6b['q']}/{p6b['end']} {p6b['chs']} {p6b['next']} Lv{p6b['lv']} {p6b['st']}단계")
        check(p6b['bosses'].get('10') == '길목의 녹슨 창잡이' and p6b['bosses'].get('16') == '창 든 옛 동무' and p6b['bosses'].get('20') == '성벽 도깨비 두목' and p6b['bosses'].get('40') == '성의 불가사리' and all('수문장' in p6b['bosses'].get(k, '') for k in ('9', '19', '39')),
              f"6부 ② 이야기 속 보스: 10단계 「길목의 녹슨 창잡이」(96장)·16단계 「창 든 옛 동무」(97장)·20단계 「성벽 도깨비 두목」(98장)·40단계 「성의 불가사리」(99장), 9번째 단계마다 수문장 {p6b['bosses']}")
        check(all(p6b['raid'].get(k, {}).get('start') and p6b['raid'][k]['open'] and not p6b['raid'][k]['early'] and p6b['raid'][k]['first'] for k in ('f0', 'f1', 'f2')) and [p6b['raid'][k]['boss'] for k in ('f0', 'f1', 'f2')] == ['그날의 원귀들', '성의 불가사리', '다 자란 불가사리'],
              f"6부 ④ 독뫼산성 레이드 셋(그날의 성벽·쇠를 먹는 것·빈손)이 그 단계(2-3·3-4·4-4)에 닿으면 열리고 실제로 싸워서 첫 토벌을 받는다 {p6b['raid']}")
        P6B_AFTER = r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          out.own = [!!S.av.own.c_uibyeong, (S.myth.tti || 0) > 0, S.myth.tti || 0]; out.dr = G.ttiDr();
          // 손목 띠가 받는 피해를 줄이는지: 띠를 뺐다 끼워 보고(takenStatic이 작아져야 함), 구슬 그물 배율을 곱해도 상한 20%를 안 넘는다
          const keep = S.myth.tti; S.myth.tti = 0; const t0 = G.takenStatic(); S.myth.tti = keep; const t1 = G.takenStatic(); out.taken = [t1 < t0, +(t1 / t0).toFixed(3)];
          S.myth.tti = 1e6; out.cap = G.ttiDr(); S.myth.tti = keep;
          G.equipAvatar('c_uibyeong'); G.refreshStats(); out.eq = S.av.char;
          const re = G.mergeState(JSON.parse(JSON.stringify(S)));
          out.re = [!!re.av.own.c_uibyeong, re.myth.tti, re.world, re.quest.main, re.quest.myth, re.av.char, re.myth.sword > 0 && re.myth.mirror > 0];
          out.mythGot = G.MYTHS.filter(m => S.myth[m.k] > 0).length;
          G.closePage(); G.buildTab('gear'); const sg = document.querySelector('#seg-myth'); if (sg) sg.click();
          out.cell = !!document.querySelector('#my-tti'); out.cellTxt = out.cell ? document.querySelector('#my-tti').textContent.replace(/\s+/g, ' ').trim() : '';
          return out; }"""
        p6b['after'] = await dp.evaluate(P6B_AFTER)
        a = p6b['after']
        check(a['own'][:2] == [True, True] and a['dr'] > 0 and a['taken'][0] and a['cap'] == 20 and a['eq'] == 'c_uibyeong' and a['re'][:6] == [True, a['own'][2], 12, 386, 2, 'c_uibyeong'] and a['re'][6] and a['mythGot'] == d0['mythHave'] + 1 and a['cell'] and '스승의 손목 띠' in a['cellTxt'] and p6b['title'] == ['saram', 'p6a', 'p6b'],
              f"6부 ⑤ 새로 얻는 것: 스승의 손목 띠(99장)·의병 철릭(96장)이 저장→불러오기 뒤에도 남고(신화 보물 {d0['mythHave']} → {a['mythGot']}, 깬 횟수 2 그대로), 손목 띠가 받는 피해를 줄이고(상한 20%), 장비 → 신화 보물 칸에 보이고, 별호 「빈주먹의 제자」를 얻는다 {a} {p6b['title']}")
        # 화면: 96장 첫 연출 · 99장 스승의 손목 띠 연출 · 의병 철릭을 입은 용사
        await dp.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '산성으로'); G.closePage(); G.hideModal && G.hideModal(); G.quiet = false; G.playCut(G.qShots(q).slice(0, 1), {title:G.CHAPTERS[96]}); }")
        await dp.wait_for_timeout(1500); cut96 = await dp.is_visible('#cut'); await dp.screenshot(path=str(OUT / '6f-6_96장_산성으로.png')); await dp.click('#cutSkip')
        await dp.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '스승의 손목 띠'); G.playCut(G.qShots(q).slice(0, 1), {title:G.CHAPTERS[99]}); }")
        await dp.wait_for_timeout(1500); cut99 = await dp.is_visible('#cut'); await dp.screenshot(path=str(OUT / '6f-7_99장_손목띠.png')); await dp.click('#cutSkip')
        # 96장 「보는 걸세」 끝에 더한 철릭 건네기 두 컷(2026-11-30 글 다듬기 — 컷 3 → 5개): 설매가 철릭을 건네는 줄·「창끝 앞에서 도망을 안 갔다」 줄에서 한 장씩 찍음(6h-1·2)
        shots96 = await dp.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '보는 걸세'); return G.qShots(q).map(c => [c[1], c[2], c[3].map(l => l[1]).join(' ')]); }")
        await dp.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '보는 걸세'); G.playCut(G.qShots(q).slice(3, 4), {title:G.CHAPTERS[96]}); }")
        await dp.wait_for_timeout(800)
        await dp.evaluate("() => { const G = window.__game; while (G.cutNow && G.cutNow.li < 1) G.cutTap(); }")
        await dp.wait_for_timeout(1800); cutCh1 = await dp.is_visible('#cut'); await dp.screenshot(path=str(OUT / '6h-1_96장_철릭_건네기.png')); await dp.click('#cutSkip')
        await dp.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '보는 걸세'); G.playCut(G.qShots(q).slice(4, 5), {title:G.CHAPTERS[96]}); }")
        await dp.wait_for_timeout(800)
        await dp.evaluate("() => { const G = window.__game; while (G.cutNow && G.cutNow.li < 1) G.cutTap(); }")
        await dp.wait_for_timeout(1800); cutCh2 = await dp.is_visible('#cut'); await dp.screenshot(path=str(OUT / '6h-2_96장_철릭_입어도돼.png')); await dp.click('#cutSkip')
        check(len(shots96) == 5 and shots96[3][0] == 'seolmae,hero' and '낡은 철릭 한 벌' in shots96[3][2] and shots96[4][1] == 'light' and '창끝 앞에서 도망을 안 갔다' in shots96[4][2] and cutCh1 and cutCh2 and all((OUT / n).exists() for n in ('6h-1_96장_철릭_건네기.png', '6h-2_96장_철릭_입어도돼.png')),
              f"6부 글 다듬기: 96장 「보는 걸세」가 컷 5개(철릭을 건네는 컷·「입어도 돼?」 컷이 끝에 붙음)이고 두 컷이 실제로 뜨며 캡처 2장(6h-1·2)이 저장됐다 {len(shots96)} {cutCh1} {cutCh2}")
        await dp.evaluate("() => { const G = window.__game; G.quiet = true; G.powK = 1; G.refreshStats(); G.closePage(); G.setStage(1); for (let i = 0; i < 120; i++) G.update(0.05); for (const m of G.mobs) m.dead = true; G.hero.holdT = 99; G.hero.target = null; for (let i = 0; i < 20; i++) G.update(0.05); }")
        await dp.wait_for_timeout(500); await dp.screenshot(path=str(OUT / '6f-8_의병철릭_용사.png'))
        check(cut96 and cut99 and all((OUT / n).exists() for n in ('6f-1_독뫼산성_1-1.png', '6f-2_독뫼산성_닫힌성문.png', '6f-3_독뫼산성_건너기카드.png', '6f-4_독뫼산성_불가사리보스.png', '6f-5_독뫼산성_레이드.png', '6f-6_96장_산성으로.png', '6f-7_99장_손목띠.png', '6f-8_의병철릭_용사.png')),
              f"6부 화면: 96장 첫 연출·99장 손목 띠 연출이 실제로 뜨고, 캡처 8장(6f-1~8)이 저장됐다 {cut96} {cut99}")
        await ctxD.close()

        # 6부 눈벌(2026-11-30): 셋째(마지막) 땅(세계 13 · 100~104장 · 이야기 21개)을 「넣기」까지 — 수치는 설계서 [후보] 그대로(튜닝 아님 — 단 세기 `CONT[13]`만 시뮬로 220·0.20 → 218·0.15, 아래 세기 기대값 참고). 건너기·사냥터·레이드·이야기·보상·연출이 막히지 않는지 본다
        #   ① 연출 열쇠(cutCheck 100~)와 연출 수 ② 이야기 21개가 단계·레벨 문에 안 막힘(진짜 보스·레이드 싸움) ③ 건너기·1단계 몬스터·잡몹 표(tkHas)·레벨 문 ④ 레이드 셋 + 입문 레이드
        #   ⑤ 새 보상(이름 적은 군적·눈벌 털벙거지 차림·눈벌 늙은 범·솔방울·눈벌 큰 삽살개·별호)이 저장→불러오기에서 남고 군적이 엽전·경험치를 늘림 ⑥ 독뫼산성을 마친 옛 저장(99장 끝, 이야기 386개)이 100장 첫 퀘스트로 이어짐 · 화면 캡처 6g-*.png
        ctxE = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        ep = await ctxE.new_page()
        watch(ep, errors, '눈벌 ')
        await fresh(ep)
        await signup(ep, 'p6ctest', 'abcd', '눈길용사')
        await ep.wait_for_timeout(500)
        P6C_LOAD = r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          // ⑥ 독뫼산성 이야기(99장)를 마치고 끝없는 신화 없이 서 있던 저장(main = 386, 이야기 판 10) → 100장 첫 퀘스트
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '눈길용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld();
          out.mig = [S.quest.main, S.quest.myth, S.quest.sv, G.MAIN_Q[S.quest.main].ch, G.MAIN_Q[S.quest.main].t, S.world, G.MAIN_Q[S.quest.main].k, S.level];
          out.pre = [document.body.classList.contains('people'), G.crossReady(), G.WORLD_NAME[13], G.LV_CAP[13], G.WORLD_MAX];
          // ① 연출: 100장부터 열쇠(배경·인물·말한 사람)가 모두 게임에 있고, 이야기 21개 모두 연출이 있다
          out.cutBad = G.cutCheck(100); out.n = G.MAIN_Q.filter(q => q.ch >= 100 && q.ch <= 104).length; out.noCut = G.MAIN_Q.filter(q => q.ch >= 100 && q.ch <= 104 && !q.c && !q.cs).map(q => q.t);
          out.cutN = G.MAIN_Q.filter(q => q.ch >= 100 && q.ch <= 104).reduce((n, q) => n + (q.cs ? q.cs.length : q.c ? 1 : 0), 0); out.open100 = (G.CH_OPEN[100] || []).length; out.chs = [100, 101, 102, 103, 104].map(c => G.CHAPTERS[c]);
          out.themes = G.SEAS[13].regions.map(r => [r.theme, !!G.THEMES[r.theme], !!G.ISO_THEME[r.theme]]);
          out.perCh = [100, 101, 102, 103, 104].map(c => G.MAIN_Q.filter(q => q.ch === c).length);
          out.mythHave = G.MYTHS.filter(m => S.myth[m.k] > 0).length; out.gj0 = S.myth.gunjeok || 0; out.av0 = !!S.av.own.c_nunbeol; out.soul0 = [!!S.soul.own.oldbeom, !!S.soul.own.solbang];
          return out; }"""
        p6csave = json.loads((ROOT / 'docs' / 'patch-sea' / 'sim' / 'save_musa_p6b.json').read_text(encoding='utf-8'))
        e0 = await ep.evaluate(P6C_LOAD, p6csave)
        await ep.wait_for_timeout(500)
        # 건너기 카드(건너기 전): [수련] → [환생]에 「눈벌로」 카드가 보인다
        await tab(ep, 'grow'); await ep.wait_for_timeout(250)
        await ep.click('#gv-reb'); await ep.wait_for_timeout(400)
        e0['card'] = await ep.evaluate("() => { const c = document.querySelector('#crossCard13'); if (c) c.scrollIntoView({block:'center'}); return c ? c.textContent.replace(/\\s+/g, ' ').trim() : ''; }")
        await ep.wait_for_timeout(300)
        await ep.screenshot(path=str(OUT / '6g-4_눈벌_건너기카드.png'))
        check(e0['mig'][0] == 386 and e0['mig'][2] == 10 and e0['mig'][3:7] == [100, '혼자 가는 눈길', 12, 'world'] and e0['mig'][7] == 666 and e0['pre'] == [True, True, '눈벌', 700, 13],
              f"6부 ⑥ 옛 저장: 독뫼산성 이야기(99장)를 마친 용사(이야기 386개)가 100장 첫 퀘스트 「혼자 가는 눈길」로 이어지고(레벨 666 그대로, 깬 횟수 {e0['mig'][1]}는 quest.myth에 그대로) 독뫼산성 끝에서 건널 수 있다 {e0['mig']} {e0['pre']}")
        check(not e0['cutBad'] and not e0['noCut'] and e0['n'] == 21 and e0['perCh'] == [4, 4, 4, 4, 5] and e0['cutN'] >= 50 and e0['open100'] == 0 and e0['chs'] == ['100장 · 눈벌 진보', '101장 · 섬을 지키던 만호', '102장 · 범 앞의 넋들', '103장 · 이름을 부르는 밤', '104장 · 사람의 신화']
              and all(c for _, _, c in e0['themes']) and all(b for t, b, _ in e0['themes'] if t not in ('kurama', 'blizzard')),   # 눈길 `blizzard`는 이미 있는 지도라 쿼터뷰 표(ISO_THEME)에만 있을 수 있다(평면 표는 연출 배경 전용 — 쓰이지 않음)
              f"6부 ① 연출: 100~104장 이야기 {e0['n']}개(장마다 넷·다섯) 모두 연출이 있고({e0['cutN']}컷), 배경·인물·말한 사람 열쇠가 모두 게임에 있고, 지역 지도 테마가 쿼터뷰 표에 모두 있다 {e0['cutBad'][:6]} {e0['noCut'][:3]} {e0['themes']} {e0['perCh']}")
        check('눈벌' in e0['card'] and '건넜어요' not in e0['card'], f"6부 ③ [수련] → [환생]에 「눈벌로」 건너기 카드가 보이고 아직 안 건넜다 {e0['card'][:60]}")
        P6C_CROSS = r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          const atk0 = G.ST.atk, hp0 = G.ST.maxHp;
          out.ready = G.crossReady(); out.cross = G.doCross(); if (G.inhPending()) G.inhDo(); G.refreshStats();
          out.w = S.world; out.cap = G.levelCap(); out.stage = S.stage; out.lv = S.level; out.name = G.WORLD_NAME[S.world]; out.reg = G.curRegion(1).name; out.ready2 = G.crossReady();
          out.tone = ['india', 'people', 'w12', 'w13'].map(c => document.body.classList.contains(c));
          out.tk = [G.tkHas(13), JSON.stringify(G.TANK_REF[13]), G.tkHas(12)];
          out.atk = isFinite(G.ST.atk) && G.ST.atk > 0 && isFinite(G.power(G.ST)) && G.ST.atk >= atk0 * 0.999 && G.ST.maxHp >= hp0 * 0.999;
          out.gate = [1, 11, 41].map(s => G.STAGE_LV[13](s)); const C13 = G.CONT[13]; out.cont = [1, 40, 41].map(st => +(C13.e0 + C13.r * (st - 1)).toFixed(2));   // contE(세기)와 같은 식
          G.setStage(1); const seen = new Set(); let maxN = 0, okAll = true;   // 용사가 바로바로 잡으니 80틱 동안 나온 것을 모아서 본다
          for (let i = 0; i < 80; i++){ G.update(0.05); const ms = G.mobs.filter(m => !m.dead && !m.raid); maxN = Math.max(maxN, ms.length); for (const m of ms){ seen.add(m.name); if (!(isFinite(m.maxHp) && m.maxHp > 0 && isFinite(m.atk) && m.atk > 0)) okAll = false; } }
          out.mobs = [maxN, okAll, [...seen].sort().join('·')];
          out.regs = G.SEAS[13].regions.map(r => r.name).join('·'); out.here = [1, 11, 21, 40].map(s => G.curRegion(s).name); out.label = [1, 21].map(s => G.stageLabel(s));
          out.jin = [G.jinOpen(12), G.jinOpen(13)]; out.raids = [0, 1, 2].map(i => G.seaRaidInfo(13, i).label).join('·'); out.keys = [0, 1, 2].map(i => G.seaRaidInfo(13, i).key).join(''); out.at = G.SEAS[13].at.join();
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [re.world, re.best.s13, re.best.l13, re.quest.sv, re.quest.main === S.quest.main, re.myth.gunjeok || 0];
          return out; }"""
        e1 = await ep.evaluate(P6C_CROSS)
        await ep.wait_for_timeout(500)
        check(e1['ready'] and e1['cross'] and e1['w'] == 13 and e1['cap'] == 700 and e1['stage'] == 1 and e1['lv'] == 666 and e1['name'] == '눈벌' and e1['reg'] == '눈길' and not e1['ready2'] and e1['tone'] == [False, True, False, True] and e1['re'][:5] == [13, 1, 666, 10, True],
              f"6부 ③ 건너기: 독뫼산성(6부 둘째 땅)을 마치면 눈벌로 건너가고(상한 700, 단계만 1부터, Lv.666 그대로), 화면 톤이 바뀌고, 다시 불러와도 그대로 {e1['w']} {e1['cap']} {e1['stage']} {e1['lv']} {e1['tone']} {e1['re']}")
        check(e1['tk'][0] and e1['tk'][2] and e1['atk'] and e1['mobs'][0] >= 1 and e1['mobs'][1] and e1['mobs'][2] in ('눈 속 창귀', '눈 그림자', '눈 그림자·눈 속 창귀')
              and e1['regs'] == '눈길·눈벌 진보·버들골 여단' and e1['here'] == ['눈길', '눈벌 진보', '버들골 여단', '버들골 여단'] and e1['label'] == ['눈길 1-1', '버들골 여단 3-1'] and e1['jin'] == [True, False]
              and e1['raids'] == '범 앞의 넋들·이름 없는 상여·무주' and e1['keys'] == 'v0v1v2' and e1['at'] == '17,33,38' and e1['gate'] == [657, 665, 691] and e1['cont'] == [218, 223.85, 224],   # 2026-11-30 설계서 후보 220·227.8·228에서 218·223.85·224(e0 218 · r 0.15)로 — 문 없이 2시간 한계(가장 약한 자객 e 228.5~228.8)와의 간격을 0.8에서 4.5~4.8로(5부 기준 2~6)
              f"6부 ③ 눈벌 1단계: 잡몹 표(탱크 기준)가 있고 능력치가 멀쩡하고, 1단계에 눈 속 창귀·눈 그림자가 나오고 몬스터 수·체력·공격이 모두 정상이다. 레벨 문 657·665·691, 세기 218·223.85·224 {e1['tk']} {e1['mobs']} {e1['here']} {e1['label']} {e1['raids']} {e1['keys']} {e1['gate']} {e1['cont']}")
        # 화면: 눈벌 1-1(눈길) · 눈벌 진보 사냥터(11단계) · 버들골 여단 사냥터(21단계) · 4-10 무주(40단계 보스)
        SHOT6C = "(s) => { const G = window.__game; G.closePage(); G.hideModal && G.hideModal(); G.setStage(s); for (let i = 0; i < 160; i++) G.update(0.05); }"
        await ep.evaluate(SHOT6C, 1); await ep.wait_for_timeout(500); await ep.screenshot(path=str(OUT / '6g-1_눈벌_1-1.png'))
        await ep.evaluate(SHOT6C, 11); await ep.wait_for_timeout(500); await ep.screenshot(path=str(OUT / '6g-2_눈벌_진보.png'))
        await ep.evaluate(SHOT6C, 21); await ep.wait_for_timeout(500); await ep.screenshot(path=str(OUT / '6g-3_눈벌_여단.png'))
        await ep.evaluate("() => { const G = window.__game, S = G.S; window.__k6c = {lv:S.level, ms:S.maxStage, b:S.best.s13, l:S.best.l13}; S.level = 700; S.maxStage = 40; S.best.s13 = 40; S.best.l13 = 700; G.closePage(); G.refreshStats(); G.setStage(40); G.startBoss(); for (let i = 0; i < 80 && !G.bossRef; i++) G.update(0.05); const B = G.bossRef; if (B){ B.hp = B.maxHp = 1e300; B.atk = 0; B.aoe = 0; } for (let i = 0; i < 50; i++) G.update(0.05); }")
        await ep.wait_for_timeout(400); await ep.screenshot(path=str(OUT / '6g-5_눈벌_무주보스.png'))
        e3 = await ep.evaluate("() => { const G = window.__game; const S = G.S, K = window.__k6c, r = {boss:G.bossRef ? G.bossRef.name : '', t:G.bossRef ? G.bossRef.type : ''}; if (G.bossRef) G.bossRef.dead = true; S.level = K.lv; S.maxStage = K.ms; S.best.s13 = K.b; S.best.l13 = K.l; G.refreshStats(); G.setStage(1); for (let i = 0; i < 40; i++) G.update(0.05); return r; }")
        check(e3['boss'] == '무주' and e3['t'] == 'muju', f"6부 ③ 버들골 여단 4-10 단계 보스는 104장의 「무주」다(6부 그림 ②에서 만든 muju 그림) {e3}")
        # ④ 입문 레이드: 새 땅에 막 들어선 용사도 하나는 바로 할 수 있다
        e4 = await ep.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = true; S.raid.tk = 3; const info = G.entryInfo(); const ok = G.startEntry(), started = !!(G.raid && G.raid.info.entry);
          for (let i = 0; i < 4000 && G.raid; i++) G.update(0.05);
          return {open:G.entryRaidOpen(), name:info.bossName, label:info.label, ok, started, first:!!S.entry.first[13], wins:S.entry.wins, tk:S.raid.tk}; }""")
        check(e4['open'] and e4['ok'] and e4['started'] and e4['first'] and e4['wins'] >= 1 and e4['name'] == '눈길 두억시니' and e4['label'] == '입문 레이드 · 눈길 들머리' and e4['tk'] == 2,
              f"6부 ④ 입문 레이드(눈길 두억시니): 눈벌에 막 들어선 용사가 들어가 깨고 첫 클리어 보상을 받고 토벌패 1개를 쓴다 {e4}")
        # 화면: 레이드 「무주」(3번째)의 싸움 장면 — 첫 대사가 말풍선으로 뜨는지(임시 글) 본다
        e5 = await ep.evaluate("""() => { const G = window.__game, S = G.S; G.quiet = false; G.closePage(); G.hideModal && G.hideModal();
          window.__k6e = {lv:S.level, ms:S.maxStage, b:S.best.s13, l:S.best.l13}; S.level = 700; S.best.s13 = 40; S.best.l13 = 700; S.maxStage = 40; G.refreshStats(); S.raid.tk = 3; G.gateOff = true;
          const ok = G.startRaid(2), R = G.raid; let said = -1, nm = '';
          if (R){ const B = R.boss; nm = R.info.bossName; B.hp = B.maxHp = 1e300; B.atk = 0; B.aoe = 0; for (let i = 0; i < 70; i++) G.update(0.05); said = R.said; }
          return {ok, said, nm, line:R ? (R.info.say || []).join('|') : ''}; }""")   # gateOff: 레이드는 이야기가 와야 열리니 시험에서만 잠깐 문을 끈다(바로 아래에서 되돌림)
        await ep.wait_for_timeout(300); await ep.screenshot(path=str(OUT / '6g-6_눈벌_레이드_무주.png'))
        await ep.evaluate("""() => { const G = window.__game, S = G.S, K = window.__k6e; G.quiet = true; for (let i = 0; i < 2400 && G.raid; i++) G.update(0.05);   // 이길 수 없는 보스(체력 무한) — 제한 시간이 다 되어 끝나게 둬서 첫 토벌 기록(S.raid.first)은 건드리지 않는다
          G.gateOff = false; S.level = K.lv; S.maxStage = K.ms; S.best.s13 = K.b; S.best.l13 = K.l; G.refreshStats(); G.setStage(1); for (let i = 0; i < 20; i++) G.update(0.05); }""")
        check(e5['ok'] and e5['nm'] == '무주' and e5['said'] >= 0 and '문 열어 주오' in e5['line'], f"6부 ④ 레이드 싸움 화면: 「무주」 보스가 나와 대사가 붙어 있다 {e5}")  # 2026-11-30 글 다듬기 뒤에도 마지막 대사 「… 아재. 문 열어 주오.」는 그대로
        # ② 이야기 21개: 100~104장 전체를 진짜 보스·레이드 싸움으로 따라간다(단계·레벨 문, 레이드 열림·첫 토벌)
        # 위 화면 점검(사냥터 11·21단계를 8초씩 돌림)이 최고 단계를 밀어 놓았으니, 건너온 그대로(1단계·Lv.666)로 되돌려 이야기를 처음부터 따라간다
        await ep.evaluate("() => { const G = window.__game, S = G.S; G.quiet = true; G.closePage(); G.hideModal && G.hideModal(); S.maxStage = 1; S.best.s13 = 1; S.best.l13 = Math.min(S.best.l13 || 0, 666); S.level = Math.min(S.level, 666); G.refreshStats(); G.setStage(1); }")
        p6c = await ep.evaluate(RUN_IND, 13)
        await ep.wait_for_timeout(700)
        p6c['title'] = await ep.evaluate("() => { const S = window.__game.S; return ['saram', 'p6a', 'p6b', 'p6c'].filter(k => S.title.own[k]); }")
        check(not p6c.get('stuck') and p6c['q'] == p6c['end'] == 407 and p6c['w'] == 13 and p6c['chs'] == [100, 101, 102, 103, 104] and p6c['next'].startswith('끝없는 신화 ') and p6c['nextK'] == 's13' and p6c['lv'] == 700 and p6c['cap'] == 700 and p6c['regs'] == ['눈길', '눈벌 진보', '버들골 여단'] and p6c['st'] >= 41,
              f"6부 ② 100장부터 104장까지 이야기 21개가 단계·레벨 문에 안 막히고 이어지고(진짜 보스·레이드 싸움) 끝나면 끝없는 신화(옛 저장의 깬 횟수 + 1)로 이어진다 {p6c.get('stuck')} {p6c['q']}/{p6c['end']} {p6c['chs']} {p6c['next']} Lv{p6c['lv']} {p6c['st']}단계")
        check(p6c['bosses'].get('10') == '눈길의 돌아선 장승' and p6c['bosses'].get('18') == '눈벌 늙은 범' and p6c['bosses'].get('20') == '봉화대 창귀 두목' and p6c['bosses'].get('30') == '여단 앞 상여꾼 그림자' and p6c['bosses'].get('40') == '무주' and all('수문장' in p6c['bosses'].get(k, '') for k in ('9', '19', '29', '39')),
              f"6부 ② 이야기 속 보스: 10단계 「눈길의 돌아선 장승」(100장)·18단계 「눈벌 늙은 범」(102장)·20단계 「봉화대 창귀 두목」·30단계 「여단 앞 상여꾼 그림자」(103장)·40단계 「무주」(104장), 9번째 단계마다 수문장 {p6c['bosses']}")
        check(all(p6c['raid'].get(k, {}).get('start') and p6c['raid'][k]['open'] and not p6c['raid'][k]['early'] and p6c['raid'][k]['first'] for k in ('v0', 'v1', 'v2')) and [p6c['raid'][k]['boss'] for k in ('v0', 'v1', 'v2')] == ['범 곁의 창귀들', '이름 없는 상여', '무주'],
              f"6부 ④ 눈벌 레이드 셋(범 앞의 넋들·이름 없는 상여·무주)이 그 단계(2-7·4-3·4-8)에 닿으면 열리고 실제로 싸워서 첫 토벌을 받는다 {p6c['raid']}")
        P6C_AFTER = r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          const pi = G.PETS.findIndex(p => p.name === '눈벌 큰 삽살개');
          out.own = [!!S.av.own.c_nunbeol, (S.myth.gunjeok || 0) > 0, S.myth.gunjeok || 0, !!S.soul.own.oldbeom, !!S.soul.own.solbang];
          out.pet0 = [pi >= 0, pi >= 0 ? G.PETS[pi].part : -1, pi >= 0 ? G.PETS[pi].g : -1, pi >= 0 ? G.PETS[pi].type : ''];
          // 군적이 엽전·경험치를 늘리는지: 빼고 끼워 본다(덧셈 칸이라 곱 모양 배율이 아니라 작게 오름)
          const keep = S.myth.gunjeok; S.myth.gunjeok = 0; const x0 = [G.gainMul('exp'), G.gainMul('gold')]; S.myth.gunjeok = keep; const x1 = [G.gainMul('exp'), G.gainMul('gold')];
          out.gain = [x1[0] > x0[0], x1[1] > x0[1], +(x1[0] / x0[0]).toFixed(3)];
          S.pets.lv[pi] = 4; S.pets.star = S.pets.star || {}; G.refreshStats();
          G.equipAvatar('c_nunbeol'); G.refreshStats(); out.eq = S.av.char;
          const re = G.mergeState(JSON.parse(JSON.stringify(S)));
          out.re = [!!re.av.own.c_nunbeol, re.myth.gunjeok, !!re.soul.own.oldbeom, !!re.soul.own.solbang, re.pets.lv[pi], re.world, re.quest.main, re.quest.myth, re.av.char];
          out.mythGot = G.MYTHS.filter(m => S.myth[m.k] > 0).length;
          G.closePage(); G.buildTab('gear'); const sg = document.querySelector('#seg-myth'); if (sg) sg.click();
          out.cell = !!document.querySelector('#my-gunjeok'); out.cellTxt = out.cell ? document.querySelector('#my-gunjeok').textContent.replace(/\s+/g, ' ').trim() : '';
          G.buildTab('pet'); out.pcell = !!document.querySelector('.pcell[data-i="' + pi + '"]');
          return out; }"""
        p6c['after'] = await ep.evaluate(P6C_AFTER)
        a = p6c['after']
        check(a['own'][:2] == [True, True] and a['own'][3] and a['own'][4] and a['gain'][0] and a['gain'][1] and a['pet0'] == [True, 13, 4, 'def'] and a['eq'] == 'c_nunbeol' and a['re'][:5] == [True, a['own'][2], True, True, 4] and a['re'][5:9] == [13, 407, e0['mig'][1], 'c_nunbeol'] and a['mythGot'] == e0['mythHave'] + 1 and a['cell'] and '이름 적은 군적' in a['cellTxt'] and a['pcell'] and p6c['title'] == ['saram', 'p6a', 'p6b', 'p6c'],
              f"6부 ⑤ 새로 얻는 것: 이름 적은 군적(104장)·눈벌 털벙거지 차림(100장)·눈벌 늙은 범(102장)·솔방울(104장)의 넋이 저장→불러오기 뒤에도 남고(신화 보물 {e0['mythHave']} → {a['mythGot']}, 깬 횟수 {e0['mig'][1]} 그대로), 군적이 엽전·경험치를 늘리고, 눈벌 큰 삽살개가 펫 목록에 있고, 별호 「이름을 부른 자」를 얻는다 {a} {p6c['title']}")
        # 6부 닫기 마무리 ②(2026-11-30): 6부 도감(펫 2·탈것 1·아바타 4·치장 14·넋 3 = 24칸)과 별호 「사람의 땅 수집가」 dex6, 그리고 6부 땅 날씨·전멸 연출·몬스터 그림 표 점검
        P6C_DEX = r"""() => { const G = window.__game, S = G.S, out = {}; G.quiet = true;
          const keep = JSON.stringify([S.pets.lv, S.mount.own, S.av.own, S.skin.found, S.soul.own, S.title.own, S.title.eq]);
          out.parts = G.dexParts(); out.cols = G.dexCount(6).map(x => x[1]); out.sum = G.dexSum(6)[1];
          const T = G.TT.dex6; out.t = T ? [T.name, T.need, T.rank, JSON.stringify(T.eff)] : null;
          // 6부 칸을 모두 채우되 마지막 하나(솔방울의 넋)만 비워 두면 별호가 아직 안 나오고, 채우면 나온다
          G.PETS.forEach((p, i) => { if (G.petPart(p) === 6) S.pets.lv[i] = Math.max(S.pets.lv[i] || 0, 1); });
          G.MOUNTS.forEach(m => { if (m.src !== 'dex' && G.mountPart(m) === 6) S.mount.own[m.k] = true; });
          for (const k of ['c_jumak', 'c_uibyeong', 'c_nunbeol', 'p_yeodan']) S.av.own[k] = true;
          G.SK_LIST.forEach(x => { if (x.c >= 91 && x.c <= 104) S.skin.found[x.c] = 1; });
          G.SOULS.forEach(x => { if (G.soulPart(x) === 6 && x.k !== 'solbang') S.soul.own[x.k] = true; });
          delete S.soul.own.solbang; delete S.title.own.dex6;
          G.titleCheck(); out.almost = [G.dexSum(6)[0], !!S.title.own.dex6, T.prog()[0]];
          S.soul.own.solbang = true; G.titleCheck(); out.full = [G.dexSum(6)[0], !!S.title.own.dex6];
          S.title.eq = 'dex6'; G.refreshStats(); out.eff = [G.titleEff('atk'), G.titleEff('hp'), G.titleEff('boss')];
          const re = G.mergeState(JSON.parse(JSON.stringify(S))); out.re = [!!re.title.own.dex6, re.title.eq];
          G.buildTab('rec'); const rows = [...document.querySelectorAll('#dexBox tbody tr')]; out.rows = rows.length; out.row6 = rows.length ? rows[rows.length - 1].textContent.replace(/\s+/g, ' ').trim() : '';
          // 6부 세 땅의 몬스터 그림·전멸 연출(wipeKind)이 빠짐없이 있다(보스·특별 보스·레이드 보스·잡몹 모두)
          const types = new Set(); for (const w of [11, 12, 13]) { const C = G.SEAS[w]; for (const r of C.regions) { for (const m of r.mobs) types.add(m[0]); if (r.bossType) types.add(r.bossType); for (const sp of Object.values(r.special || {})) types.add(sp.type); } for (const r of C.raids) types.add(r.type); }
          out.types = [...types]; out.noHd = [...types].filter(t => !G.MOB_HD[t]); out.noWipe = [...types].filter(t => { const k = G.wipeKind({type:t}); return !k || !k.n; });
          // 땅 판 그리기(날씨 포함)가 세 땅의 지역마다 오류 없이 돈다 — 오류는 watch가 잡는다
          const w0 = S.world, st0 = S.stage; out.themes = [];
          for (const [w, st] of [[11, 1], [11, 11], [11, 21], [12, 1], [12, 11], [12, 21], [13, 1], [13, 11], [13, 21]]) {
            S.world = w; G.applyWorld(); G.setStage(st); for (let i = 0; i < 6; i++) G.update(0.05); G.render(); out.themes.push(G.SEAS[w].regions[Math.min(2, Math.floor((st - 1) / 10))].theme);
          }
          S.world = w0; G.applyWorld(); G.setStage(st0);
          [S.pets.lv, S.mount.own, S.av.own, S.skin.found, S.soul.own, S.title.own, S.title.eq] = JSON.parse(keep); G.refreshStats();
          return out; }"""
        dx = await ep.evaluate(P6C_DEX)
        check(dx['parts'][-1] == 6 and dx['cols'] == [2, 1, 4, 14, 3] and dx['sum'] == 24 and dx['t'] and dx['t'][0] == '사람의 땅 수집가' and dx['t'][2] == 3 and '"atk":10' in dx['t'][3] and '"hp":10' in dx['t'][3] and '"boss":8' in dx['t'][3],
              f"6부 도감: 눈벌에서 도감 6부 줄이 보이고(펫 2·탈것 1·아바타 4·치장 14·넋 3 = 24칸), 별호 「사람의 땅 수집가」(전설 등급, 공격·체력 10%·보스 피해 8%)가 있다 {dx['parts']} {dx['cols']} {dx['sum']} {dx['t']}")
        check(dx['almost'] == [23, False, 23] and dx['full'] == [24, True] and dx['eff'] == [10, 10, 8] and dx['re'] == [True, 'dex6'] and dx['rows'] == 6 and '6부' in dx['row6'] and '24/24' in dx['row6'] and '사람의 땅 수집가' in dx['row6'],
              f"6부 도감 별호: 23칸까지는 안 나오고 24칸을 채우면 얻으며, 달면 효과가 붙고 저장→불러오기 뒤에도 남고, [정보] 도감 표 6부 줄에 「24/24 ✓ 별호」가 뜬다 {dx['almost']} {dx['full']} {dx['eff']} {dx['re']} {dx['rows']} {dx['row6']}")
        check(not dx['noHd'] and not dx['noWipe'] and dx['themes'] == ['dryrock', 'dryvillage', 'gwana', 'kurama', 'sanseong', 'sanseong', 'blizzard', 'jinbo', 'yeodan'],
              f"6부 땅 점검: 세 땅의 몬스터 그림(MOB_HD)·전멸 연출 종류가 모두 있고, 땅 아홉 곳(지역 셋씩)의 판과 날씨가 오류 없이 그려진다 {dx['types']} {dx['noHd']} {dx['noWipe']} {dx['themes']}")
        # 날씨 눈으로 확인용 캡처: 버들골 가뭄 먼지 · 독뫼산성 도깨비불 티끌 · 눈벌 눈발(눈길)
        for nm, (w, st) in {'6h-1_버들골_먼지': (11, 1), '6h-2_독뫼산성_도깨비불': (12, 11), '6h-3_눈벌_눈발': (13, 1)}.items():
            await ep.evaluate("([w, st]) => { const G = window.__game, S = G.S; G.quiet = true; G.closePage(); S.world = w; G.applyWorld(); G.setStage(st); for (let i = 0; i < 30; i++) G.update(0.05); }", [w, st])
            await ep.wait_for_timeout(700); await ep.screenshot(path=str(OUT / f'{nm}.png'))
        await ep.evaluate("() => { const G = window.__game, S = G.S; S.world = 13; G.applyWorld(); G.setStage(1); }")
        # 화면: 100장 첫 연출 · 군적을 넘기는 장면(「다시 만난 장군」 마지막 컷) · 「옛 장부」 군적 장면 · 104장 마지막 연출(6부 끝)
        await ep.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '혼자 가는 눈길'); G.closePage(); G.hideModal && G.hideModal(); G.quiet = false; G.playCut(G.qShots(q).slice(0, 1), {title:G.CHAPTERS[100]}); }")
        await ep.wait_for_timeout(1500); cut100 = await ep.is_visible('#cut'); await ep.screenshot(path=str(OUT / '6g-7_100장_혼자가는눈길.png')); await ep.click('#cutSkip')
        await ep.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '탓하겠느냐'); G.playCut(G.qShots(q).slice(2, 3), {title:G.CHAPTERS[101]}); }")
        await ep.wait_for_timeout(1500); cutGj = await ep.is_visible('#cut'); await ep.screenshot(path=str(OUT / '6g-8_군적을_받는_장면.png')); await ep.click('#cutSkip')
        await ep.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '옛 장부'); G.playCut(G.qShots(q).slice(0, 1), {title:G.CHAPTERS[103]}); }")
        await ep.wait_for_timeout(1500); cutJb = await ep.is_visible('#cut'); await ep.screenshot(path=str(OUT / '6g-9_옛장부_군적.png')); await ep.click('#cutSkip')
        await ep.evaluate("() => { const G = window.__game, q = G.MAIN_Q.find(x => x.t === '명부의 마지막 장'); G.playCut(G.qShots(q).slice(-1), {title:G.CHAPTERS[104]}); }")
        await ep.wait_for_timeout(1500); cut104 = await ep.is_visible('#cut'); await ep.screenshot(path=str(OUT / '6g-10_104장_마지막.png')); await ep.click('#cutSkip')
        await ep.evaluate("() => { const G = window.__game; G.quiet = true; G.powK = 1; G.refreshStats(); G.closePage(); G.setStage(1); for (let i = 0; i < 120; i++) G.update(0.05); for (const m of G.mobs) m.dead = true; G.hero.holdT = 99; G.hero.target = null; for (let i = 0; i < 20; i++) G.update(0.05); }")
        await ep.wait_for_timeout(500); await ep.screenshot(path=str(OUT / '6g-11_눈벌_털벙거지_용사.png'))
        check(cut100 and cutGj and cutJb and cut104 and all((OUT / n).exists() for n in ('6g-1_눈벌_1-1.png', '6g-2_눈벌_진보.png', '6g-3_눈벌_여단.png', '6g-4_눈벌_건너기카드.png', '6g-5_눈벌_무주보스.png', '6g-6_눈벌_레이드_무주.png', '6g-7_100장_혼자가는눈길.png', '6g-8_군적을_받는_장면.png', '6g-9_옛장부_군적.png', '6g-10_104장_마지막.png', '6g-11_눈벌_털벙거지_용사.png')),
              f"6부 화면: 100장 첫 연출·군적 장면·104장 마지막 연출이 실제로 뜨고, 캡처 11장(6g-1~11)이 저장됐다 {cut100} {cutGj} {cutJb} {cut104}")
        await ctxE.close()

        # 6부 진 레이드(2026-11-30): 6부만 먼저 내도 진 레이드가 막히지 않는다. 눈벌(6부의 마지막 땅)에는 「다음 땅에 들어서면 열림」(S.world > w)이 없어서
        #   7부가 없는 동안은 PART6_ONLY_JIN 임시 분기(104장을 마치면 열림, 게임의 JIN_LAST[13])를 둔다 — 7부를 넣으면 그 분기를 지우므로 ①의 눈벌 줄(「pre」·「w12」의 눈벌 칸)을 그때 고친다.
        #   ① 열리는 때: 버들골 진(11)은 독뫼산성에, 독뫼산성 진(12)은 눈벌에 들어서면, 눈벌 진(13)은 눈벌 이야기(104장 「명부의 마지막 장」)를 마치면 열린다(그 전에는 닫히고 [레이드]에 안내 #jinLock)
        #   ② 6부 끝(눈벌 끝 저장, 이야기 407): 진 레이드 11·12·13(땅마다 셋)이 모두 열리고, 여섯 직업의 기준 줄이 모두 있고, 땅마다 첫·마지막 레이드를 실제 싸움으로 한 번씩 깰 수 있다(권장 전투력의 3배·잘하는 손)
        #   ③ 기준값이 이어진다: 버들골 진의 끝 기준 ≈ 독뫼산성 진의 처음 기준 ≈ (같은 저장에서 잰 값), 한 땅 안에서는 첫 → 마지막으로 커진다
        ctxJ = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        jq = await ctxJ.new_page()
        watch(jq, errors, '6부 진 ')
        await fresh(jq)
        await signup(jq, 'p6jtest', 'abcd', '진길용사')
        await jq.wait_for_timeout(500)
        P6J = r"""(save) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true;
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '진길용사'; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld();
          const END = G.PART6_END, op = () => [10, 11, 12, 13].map(w => G.jinOpen(w));
          out.w = S.world; out.main = [S.quest.main, END]; out.flag = G.PART6_ONLY_JIN; out.last13 = typeof G.JIN_LAST[13]; out.end = op();
          S.quest.main = END - 1; out.pre = op(); S.quest.main = END;
          S.world = 12; S.quest.main = G.PART6B_END; out.w12 = op(); S.world = 11; S.quest.main = G.PART6A_END; out.w11 = op();
          S.world = 13; S.quest.main = END;
          // 안내(#jinLock): 눈벌 진이 닫혀 있는 동안([레이드] 탭)만 보이고, 열리면 사라진다. 도움말에 104장이 적혀 있다
          S.quest.main = END - 1; G.closePage && G.closePage(); G.buildTab('raid'); let lk = document.querySelector('#jinLock'); out.lock = !!lk; out.tip = lk && lk.querySelector('.qmark') ? (lk.querySelector('.qmark').dataset.tip || '') : '';
          S.quest.main = END; G.buildTab('raid'); out.lock2 = !!document.querySelector('#jinLock');
          out.cls = [11, 12, 13].map(w => Object.keys(G.JIN_W[w].c).length); out.rec = [11, 12, 13].map(w => [0, 1, 2].map(i => +Math.log10(G.jinRec(w, i)).toFixed(3)));
          S.inv.potion = 9999; S.inv.elixir = 9999; S.inv.mana = 9999; out.fights = [];
          for (const w of [11, 12, 13]) for (const i of [0, 2]) {
            G.powK = 1; G.refreshStats(); const pw1 = G.power(G.ST), r = G.jinRec(w, i);
            G.powK = 3 * r / pw1; G.hand = {dodge:1, counter:0.95}; G.refreshStats(); G.resetRuntime();
            S.jin.day = ''; S.jin.n = 0; S.jin.fail = {}; const key = G.jinInfo(w, i).key, n0 = (S.jin.win || {})[key] || 0;
            const ok = G.startJin(w, i); for (let k = 0; k < 4000 && G.raid; k++) G.update(0.05);
            out.fights.push([w, i, ok, ((S.jin.win || {})[key] || 0) > n0]);
          }
          G.powK = 1; G.hand = null; G.refreshStats(); S.jin.day = ''; S.jin.n = 0; return out; }"""
        p6jsave = json.loads((ROOT / 'docs' / 'patch-sea' / 'sim' / 'save_musa_p6c.json').read_text(encoding='utf-8'))
        j6 = await jq.evaluate(P6J, p6jsave)
        await jq.wait_for_timeout(300)
        check(j6['w'] == 13 and j6['main'][0] == j6['main'][1] and j6['flag'] is True and j6['last13'] == 'function'
              and j6['end'] == [True, True, True, True] and j6['pre'] == [True, True, True, False] and j6['w12'] == [True, True, False, False] and j6['w11'] == [True, False, False, False],
              f"6부 진 ① 열리는 때: 버들골 진은 독뫼산성에, 독뫼산성 진은 눈벌에 들어서면 열리고, 눈벌 진은 7부가 없는 동안 눈벌 이야기(104장)를 마치면 열린다(그 앞에는 닫힘) 끝 {j6['end']} 마지막 이야기 앞 {j6['pre']} 독뫼산성 {j6['w12']} 버들골 {j6['w11']}")
        check(j6['lock'] and '104장' in j6['tip'] and not j6['lock2'],
              f"6부 진 ① 안내: 눈벌 진이 닫혀 있는 동안 [레이드] 탭에 잠김 안내(104장까지)가 보이고 열리면 사라진다 {j6['lock']} {j6['lock2']} {j6['tip'][:40]}")
        rc = j6['rec']
        check(j6['cls'] == [6, 6, 6] and all(r[0] < r[1] < r[2] for r in rc) and abs(rc[0][2] - rc[1][0]) < 0.25 and abs(rc[1][2] - rc[2][0]) < 0.25,
              f"6부 진 ③ 기준값: 세 땅 모두 여섯 직업 줄이 있고, 한 땅 안에서 첫 → 마지막 레이드로 권장 전투력이 커지며, 앞 땅의 끝과 다음 땅의 처음이 이어진다 {j6['cls']} {rc}")
        check(len(j6['fights']) == 6 and all(f[2] and f[3] for f in j6['fights']),
              f"6부 진 ②: 6부 끝에서 진 레이드 11·12·13의 첫·마지막 레이드를 모두 시작하고 권장 전투력의 3배·잘하는 손으로 한 번씩 깰 수 있다 {j6['fights']}")
        await ctxJ.close()

        # 6부 여의주 바닥값(2026-11-30): 여의주는 퀘스트 보상 0.6%의 운인데 6부 경험치는 거의 다 시간으로 쌓이는 몫이라, 1부 값(약 90%)에 머문 용사는 같은 땅에서 1.6배 걸렸다(자객이 그랬다).
        #   버들골·독뫼산성·눈벌의 첫 이야기 퀘스트(`pearlFloor`)가 그 땅 난이도의 여의주 값(390·414·438%)을 바닥으로 깔아 준다(이미 더 세면 그대로, 옛것은 가방으로).
        #   ① 값 계산·세 퀘스트 표시 ② 약함·없음·같음·더 셈·가방 가득 차 있음 ③ 세 땅에서 각각 390/414/438 ④ 이미 지나간 저장(실제로 들어오는 길 enterChar)을 불러오면 챙겨지고, 두 번 불러도 같음
        #   ⑤ 저장→불러오기 뒤에도 유지(이상한 값은 0) ⑥ 6부 앞 저장·예전 저장은 건드리지 않음 · 화면 캡처 6i-1~3
        ctxP = await browser.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2)
        pp = await ctxP.new_page()
        watch(pp, errors, '여의주 바닥값 ')
        await fresh(pp)
        await signup(pp, 'p6itest', 'abcd', '구슬용사')
        await pp.wait_for_timeout(500)
        SIMD = ROOT / 'docs' / 'patch-sea' / 'sim'
        p6i_saves = {f'{c}_{t}': json.loads((SIMD / f'save_{c}_{t}.json').read_text(encoding='utf-8')) for c, t in [('jagaek', 'ind3'), ('jagaek', 'p6a'), ('jagaek', 'p6b'), ('jagaek', 'p6c'), ('sulsa', 'p6a'), ('sulsa', 'p6c'), ('musa', 'p6c'), ('musa', 'end'), ('musa', 'q113')]}
        # 시뮬 저장 p6a·p6b·p6c는 2026-11-30 여의주 바닥값을 넣은 뒤 다시 만들어서 이미 바닥값(390·414·438)과 챙긴 표(pf)가 들어 있다.
        # 이 점검은 「바닥값 이전의, 여의주 운이 다른 저장」이 들어올 때를 보는 것이라, 예전 저장의 여의주 값으로 되돌리고 pf를 지운 사본으로 한다(저장을 또 새로 만들어도 안 깨지게).
        for _k, _pearl in {'jagaek_p6a': 90, 'jagaek_p6b': 90, 'jagaek_p6c': 90, 'sulsa_p6a': 405, 'sulsa_p6c': 458, 'musa_p6c': 426}.items():
            p6i_saves[_k]['myth']['pearl'] = _pearl
            p6i_saves[_k]['quest'].pop('pf', None)
        P6I = r"""(saves) => { const G = window.__game, S = G.S, out = {}; G.quiet = true; G.noFork = true; G.noInh = true; G.luck = 0.99;   // luck 0.99: 퀘스트 보상 운(기술 초기화·신화 보물)이 끼어들지 않게
          const clone = d => JSON.parse(JSON.stringify(d));
          const load = (d, o = {}) => { Object.assign(S, G.mergeState(clone(d))); S.name = '구슬용사'; if ('pearl' in o) S.myth.pearl = o.pearl; if (o.bag === 0) S.bag = []; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.hideModal && G.hideModal(); document.querySelector('#log').innerHTML = ''; };
          const pearls = () => S.bag.filter(b => b.t === 'myth' && b.k === 'pearl').map(b => b.p);
          const logTxt = () => [...document.querySelectorAll('#log div')].map(e => e.textContent).join(' | ');
          const claim = () => { const q = G.MAIN_Q[S.quest.main]; const r = G.crossReady(); if (q.k === 'world'){ G.doCross(); if (G.inhPending()) G.inhDo(); } G.refreshStats(); const g0 = S.gems, ok = G.claimMain(); return {q: q.t, ready: r, ok, gem: S.gems - g0 - q.gems}; };
          // ① 값 계산(게임 식 그대로)·표시
          out.idx = G.MAIN_Q.map((q, i) => q.pearlFloor ? i : -1).filter(i => i >= 0); out.chs = out.idx.map(i => G.MAIN_Q[i].ch); out.vals = out.idx.map(i => G.pearlFloorP(G.MAIN_Q[i]));
          out.desc = out.idx.map(i => /되살아나요\(이미 더 세면 그대로예요\)/.test(G.MAIN_Q[i].s));
          out.ends = [G.PART5_END, G.PART6A_END, G.PART6B_END];
          // ② 사례 다섯(버들골, 자객 수미산 끝 저장): 약함 · 없음 · 같음 · 더 셈 · (가방이 가득 찬 채) 약함
          const cases = {};
          for (const [name, pearl, bag] of [['weak', 90, 0], ['none', 0, 0], ['same', 390, 0], ['strong', 458, 0], ['full', 90, null]]){
            load(saves.jagaek_ind3, bag === 0 ? {pearl, bag: 0} : {pearl});
            const b0 = S.bag.length, m0 = S.quest.main, w0 = S.world, pf0 = S.quest.pf || 0; const c = claim();
            cases[name] = {m0, w0, pf0, c, after: [S.quest.main, S.world, S.myth.pearl, S.quest.pf, pearls(), S.bag.length - b0], log: logTxt()};
          }
          out.cases = cases;
          // ③ 세 땅: 약한 여의주(90)로 건너 첫 퀘스트를 받으면 땅마다 390 · 414 · 438
          out.land = [];
          for (const key of ['jagaek_ind3', 'jagaek_p6a', 'jagaek_p6b']){ load(saves[key], {pearl: 90, bag: 0}); const m0 = S.quest.main; const c = claim(); out.land.push([key, m0, c.ready, c.ok, S.world, S.myth.pearl, S.quest.pf, pearls()]); }
          // 같은 퀘스트 보상을 두 번 받아도(storyReward 다시) 같다 — 마지막 땅(438)에서
          { const q = G.MAIN_Q[out.idx[2]], pe = S.myth.pearl, bg = S.bag.length, gm = S.gems; G.storyReward(q); G.storyReward(q); out.twice = [S.myth.pearl === pe, S.bag.length === bg, S.gems === gm]; }
          // ⑤ 저장→불러오기: 값·표가 남고, 이상한 값은 0 · 6부 앞 저장에는 칸이 안 생김
          { const re = G.mergeState(clone(S)); out.re = [re.myth.pearl, re.quest.pf, S.myth.pearl, S.quest.pf]; }
          out.garb = ['abc', -5, 438.7, 1e9, null].map(v => G.mergeState({quest: {pf: v}}).quest.pf); out.noPf = ['pf' in G.mergeState({}).quest, ('pf' in G.mergeState(clone(saves.jagaek_ind3)).quest)];
          // ⑥ 6부 앞(이야기 346번까지)에서는 아무 일도 없다
          load(saves.jagaek_ind3, {pearl: 90, bag: 0}); S.quest.main = out.idx[0]; out.pre = [G.pearlFloorCatchUp(), S.myth.pearl, 'pf' in S.quest, S.bag.length];
          S.quest.main = out.idx[0] + 1; out.post = [!!G.pearlFloorCatchUp(), S.myth.pearl, S.quest.pf, S.bag.length];   // 첫 퀘스트를 지난 뒤(다른 경로로 지났을 때)에는 챙겨진다
          return out; }"""
        i6 = await pp.evaluate(P6I, p6i_saves)
        await pp.wait_for_timeout(300)
        cs = i6['cases']
        check(i6['idx'] == [i6['ends'][0], i6['ends'][1], i6['ends'][2]] and i6['chs'] == [91, 96, 100] and i6['vals'] == [390, 414, 438] and all(i6['desc']),
              f"여의주 ① 새 보상 칸 `pearlFloor`가 91·96·100장 첫 퀘스트(버들골·독뫼산성·눈벌)에만 있고, 값은 게임의 신화 보물 식((10+난이도)×0.6)으로 390·414·438%이고, 설명 줄에 「되살아나요(이미 더 세면 그대로예요)」가 있다 {i6['idx']} {i6['ends']} {i6['chs']} {i6['vals']} {i6['desc']}")
        check(cs['weak']['m0'] == i6['idx'][0] and cs['weak']['w0'] == 10 and cs['weak']['c']['ready'] and cs['weak']['c']['ok'] and cs['weak']['after'] == [i6['idx'][0] + 1, 11, 390, 390, [90], 1]
              and '낀 여의주의 빛이 이 땅의 기운으로 되살아났어요' in cs['weak']['log'] and '+90% → +390%' in cs['weak']['log'],
              f"여의주 ② 약한 여의주(90%)를 끼고 버들골로 건너 첫 퀘스트를 받으면 390%로 올라가고, 옛 90%는 가방으로 가고, 「낀 여의주의 빛이 되살아났어요(+90% → +390%)」 알림이 뜬다 {cs['weak']['after']} {cs['weak']['log'][:120]}")
        check(cs['none']['after'] == [i6['idx'][0] + 1, 11, 390, 390, [], 0] and '이 땅의 기운이 모여 여의주가 빛나요' in cs['none']['log'],
              f"여의주 ② 여의주가 없으면 390%가 생기고(가방은 그대로, 알림은 「여의주가 빛나요」) {cs['none']['after']} {cs['none']['log'][:100]}")
        check(cs['same']['after'] == [i6['idx'][0] + 1, 11, 390, 390, [], 0] and '되살아났어요' not in cs['same']['log'] and '빛나요' not in cs['same']['log']
              and cs['strong']['after'] == [i6['idx'][0] + 1, 11, 458, 390, [], 0] and '되살아났어요' not in cs['strong']['log'] and '빛나요' not in cs['strong']['log'],
              f"여의주 ② 이미 같거나(390%) 더 센(458%) 여의주를 끼고 있으면 아무 일도 없다 — 값 그대로, 가방에 아무것도 안 생기고, 알림도 없다 {cs['same']['after']} {cs['strong']['after']}")
        check(cs['full']['after'] == [i6['idx'][0] + 1, 11, 390, 390, [], 0] and cs['full']['c']['gem'] == 45,
              f"여의주 ② 가방이 가득 차 있으면(시뮬 저장은 60칸) 옛 여의주(90%)는 상인에게 팔려 보석 45개가 된다(가방 칸 수는 그대로 — dropMyth와 같은 규칙) {cs['full']['after']} 보석 {cs['full']['c']['gem']}")
        ld = i6['land']
        check([[l[0], l[3], l[4], l[5], l[6], l[7]] for l in ld] == [['jagaek_ind3', True, 11, 390, 390, [90]], ['jagaek_p6a', True, 12, 414, 414, [90]], ['jagaek_p6b', True, 13, 438, 438, [90]]] and [l[1] for l in ld] == i6['idx'],
              f"여의주 ③ 세 땅에서 각각: 버들골 390% · 독뫼산성 414% · 눈벌 438%로 올라간다(약한 여의주 90%에서 출발, 옛것은 가방으로) {ld}")
        check(i6['twice'] == [True, True, True] and i6['re'] == [438, 438, 438, 438] and i6['garb'] == [0, 0, 438, 20000, 0] and i6['noPf'] == [False, False],
              f"여의주 ⑤ 같은 보상을 두 번 받아도 같고, 저장→불러오기 뒤에도 값(438%)과 챙긴 표(438)가 남고, 이상한 값(글자·음수·너무 큼)은 다듬고, 6부 앞 저장에는 칸이 안 생긴다 {i6['twice']} {i6['re']} {i6['garb']} {i6['noPf']}")
        check(i6['pre'] == [None, 90, False, 0] and i6['post'][0] and i6['post'][1:] == [390, 390, 1],
              f"여의주 ⑥ 6부 첫 퀘스트 앞에서는 들어와도 아무 일도 없고(여의주 90% 그대로, 표도 안 생김), 다른 길로 그 퀘스트를 지난 저장은 들어올 때 챙겨진다 {i6['pre']} {i6['post']}")
        # ④ 이미 지나간 저장을 실제로 들어오는 길(enterChar)로 불러오기: 챙겨지고, 두 번 들어와도(저장→불러오기 포함) 같고, 약한 것을 바꿔 껴도 다시 안 올림(센 것이 가방에 하나 더 쌓이는 틈 없음)
        P6I2 = r"""async (saves) => { const G = window.__game, out = {}; G.quiet = true; G.noFork = true; G.noInh = true; G.luck = 0.99;
          const clone = d => JSON.parse(JSON.stringify(d)), cid = G.session.cid;
          const logTxt = () => [...document.querySelectorAll('#log div')].map(e => e.textContent).join(' | ');
          const snap = () => { const S = G.S; return [S.myth.pearl, S.quest.pf || 0, S.bag.length, S.gems, S.quest.main]; };
          const enter = async d => { document.querySelector('#log').innerHTML = ''; await G.enterChar(cid, {data: clone(d), hot: true}); G.hideModal && G.hideModal(); };
          out.rows = [];
          for (const [key, bag] of [['jagaek_ind3', null], ['jagaek_p6a', null], ['jagaek_p6b', null], ['jagaek_p6c', null], ['sulsa_p6a', null], ['musa_p6c', null], ['sulsa_p6c', null], ['jagaek_p6b', 0]]){
            const d = clone(saves[key]); if (bag === 0) d.bag = [];
            const before = [d.myth.pearl, 0, d.bag.length, d.gems, d.quest.main];
            await enter(d); const s1 = snap(), lg = logTxt();
            await enter(JSON.parse(JSON.stringify(G.S))); const s2 = snap();   // 저장→불러오기로 다시 들어옴
            G.mountCatchUp(); const s3 = snap(); G.mountCatchUp(); const s4 = snap();
            out.rows.push({key, bag, before, s1, s2, s3, s4, lg});
          }
          // 약한 것을 바꿔 껴도(가방의 90%) 다시 들어올 때 올려 주지 않고, 센 것이 가방에 하나 더 생기지도 않는다
          { const d = clone(saves.jagaek_p6b); d.bag = []; await enter(d); const S1 = G.S, id = S1.bag.find(b => b.t === 'myth' && b.k === 'pearl').id, pb0 = S1.bag.length;
            const ok = G.bagEquip(id); const eq = [G.S.myth.pearl, G.S.bag.filter(b => b.k === 'pearl').map(b => b.p)];
            await enter(JSON.parse(JSON.stringify(G.S))); G.mountCatchUp(); out.swap = [ok, pb0, eq, [G.S.myth.pearl, G.S.bag.filter(b => b.k === 'pearl').map(b => b.p)]]; }
          // 6부 앞 예전 저장(3부 끝·1부 끝)도 안 깨지고 그대로
          out.old = [];
          for (const key of ['musa_end', 'musa_q113']){ const d = clone(saves[key]); await enter(d); out.old.push([key, G.S.myth.pearl === (d.myth && d.myth.pearl || 0), 'pf' in G.S.quest]); }
          return out; }"""
        j6i = await pp.evaluate(P6I2, p6i_saves)
        await pp.wait_for_timeout(300)
        want = {'jagaek_ind3': (90, 0), 'jagaek_p6a': (390, 390), 'jagaek_p6b': (414, 414), 'jagaek_p6c': (438, 438), 'sulsa_p6a': (405, 390), 'musa_p6c': (438, 438), 'sulsa_p6c': (458, 438)}
        okRows = all(r['s1'][0] == want[r['key']][0] and r['s1'][1] == want[r['key']][1] and r['s1'] == r['s2'] == r['s3'] == r['s4'] for r in j6i['rows'])
        check(okRows and all(r['s1'][2] == r['before'][2] for r in j6i['rows'] if r['bag'] is None),
              f"여의주 ④ 이미 지나간 저장을 실제로 들어오는 길로 불러오면 챙겨지고(수미산 끝 90→90 · 버들골 끝 →390 · 독뫼산성 끝 →414 · 눈벌 끝 →438 · 405·458처럼 더 센 것은 그대로 · 426→438), 두 번째 들어와도(저장→불러오기)·들어올 때 챙기기를 더 불러도 값·가방·보석·이야기 번호가 모두 같다 {[(r['key'], r['s1'][:2], r['s1'] == r['s4']) for r in j6i['rows']]}")
        r6 = {(r['key'], r['bag']): r for r in j6i['rows']}
        rb, rz = r6[('jagaek_p6b', None)], r6[('jagaek_p6b', 0)]
        check(abs(rb['s1'][3] - rb['before'][3] - 45) < 1e-6 and rb['s1'][2] == 60 and rz['s1'][2] == 1 and abs(rz['s1'][3] - rz['before'][3]) < 1e-6
              and '지난 이야기 보상' in rb['lg'] and '되살아났어요' in rb['lg'] and '+90% → +414%' in rb['lg']
              and all('지난 이야기 보상' not in r6[k]['lg'] for k in [('jagaek_ind3', None), ('sulsa_p6a', None), ('sulsa_p6c', None)]),
              f"여의주 ④ 가방이 가득 찬 저장은 옛 90%가 보석 45개로(가방 60칸 그대로), 빈 가방 저장은 가방에 1개로 들어오고(보석 그대로), 들어올 때 「지난 이야기 보상: 낀 여의주의 빛이 되살아났어요(+90% → +414%)」 알림이 한 줄 뜨며, 챙길 게 없는 저장(수미산 끝·더 센 405/458%)은 알림이 없다 {rb['lg'][:140]} 가방 {rz['s1']} {[r6[k]['lg'][-40:] for k in [('jagaek_ind3', None), ('sulsa_p6a', None), ('sulsa_p6c', None)]]}")
        check(j6i['swap'][0] and j6i['swap'][2] == [90, [414]] and j6i['swap'][3] == [90, [414]] and all(o[1] and not o[2] for o in j6i['old']),
              f"여의주 ④ 센 여의주(414%)를 가방에 넣고 약한 90%를 바꿔 껴도 다시 들어올 때 올리지 않고 센 것이 가방에 하나 더 생기지도 않으며(복사 틈 없음), 예전 저장(3부 끝·1부 끝)은 그대로 들어온다 {j6i['swap']} {j6i['old']}")
        # 화면: ① 퀘스트 카드(보상 칩·설명 줄) ② 받는 순간 알림 ③ [장비] 신화 보물 칸의 여의주
        P6I3 = r"""(save) => { const G = window.__game, S = G.S; G.quiet = true; G.noFork = true; G.noInh = true; G.luck = 0.99;
          Object.assign(S, G.mergeState(JSON.parse(JSON.stringify(save)))); S.name = '구슬용사'; S.myth.pearl = 90; S.bag = []; G.migrateStory(); G.refreshStats(); G.setStage(S.stage); G.applyWorld(); G.hideModal && G.hideModal(); document.querySelector('#log').innerHTML = ''; }"""
        await pp.evaluate(P6I3, p6i_saves['jagaek_ind3'])
        await tab(pp, 'quest'); await pp.wait_for_timeout(600)
        q6 = await pp.evaluate("() => ({title: document.querySelector('#mqTitle').textContent, story: document.querySelector('#mqStory').textContent, rew: document.querySelector('#mqRew').textContent.replace(/\\s+/g, ' ').trim()})")
        await pp.screenshot(path=str(OUT / '6i-1_여의주_퀘스트_보상줄.png'))
        check(q6['title'] == '사람의 땅으로' and '낀 여의주가 이 땅의 기운으로 되살아나요(이미 더 세면 그대로예요)' in q6['story'] and '여의주 390%까지' in q6['rew'],
              f"여의주 화면: 이야기 카드 「사람의 땅으로」에 설명 한 줄(낀 여의주가 이 땅의 기운으로 되살아나요 — 이미 더 세면 그대로)과 보상 칩 「여의주 390%까지」가 보인다 {q6}")
        await pp.evaluate("() => { const G = window.__game; G.closePage(); G.setStage(1); }"); await pp.wait_for_timeout(300)
        await pp.evaluate("() => { const G = window.__game; if (G.crossReady()){ G.doCross(); if (G.inhPending()) G.inhDo(); } G.refreshStats(); G.closePage(); G.claimMain(); }"); await pp.wait_for_timeout(250)
        await pp.screenshot(path=str(OUT / '6i-2_여의주_받는순간_알림.png'))
        await tab(pp, 'gear'); await pp.click('#seg-myth'); await pp.wait_for_timeout(500)
        await pp.click('.partbar [data-ptab="1"]'); await pp.wait_for_timeout(400)   # 여의주는 1부 보물이라 1부 탭을 눌러야 보인다(6부 탭에는 6부 보물만)
        await pp.evaluate("() => document.querySelector('#my-pearl').scrollIntoView({block: 'center'})"); await pp.wait_for_timeout(300)   # 캡처에 칸이 들어오게
        await pp.screenshot(path=str(OUT / '6i-3_여의주_신화보물칸.png'))
        mc = await pp.evaluate("() => { const r = document.querySelector('#my-pearl'); if (!r) return null; const b = r.getBoundingClientRect(); return {off: r.classList.contains('part-off'), w: b.width, h: b.height, txt: r.textContent.replace(/\\s+/g, ' ').trim()}; }")
        check(mc and not mc['off'] and mc['w'] > 50 and mc['h'] > 20 and '여의주' in mc['txt'] and '+390%' in mc['txt'] and all((OUT / n).exists() for n in ('6i-1_여의주_퀘스트_보상줄.png', '6i-2_여의주_받는순간_알림.png', '6i-3_여의주_신화보물칸.png')),
              f"여의주 화면: [장비] → 신화 보물 → 1부 탭에서 여의주 칸이 실제로 보이고 「엽전·경험치 +390%」로 적혀 있고, 캡처 3장(6i-1~3)이 저장됐다 {mc}")
        await ctxP.close()

        await ctxB.close()
        srv.shutdown()

        if '--sim' in sys.argv:
            ctx = await browser.new_context(viewport={'width': 844, 'height': 390})
            page = await ctx.new_page()
            watch(page, errors, 'sim ')
            for c in ['musa', 'jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek', 'gwon', 'gwon2']:   # gwon = 권사 주먹 길 · gwon2 = 발 길
                await fresh(page)
                for line in (await page.evaluate(SIM, [30, 'gwon' if c.startswith('gwon') else c, {'gbr': 2 if c == 'gwon2' else 1}]))['log']:
                    print(line)
            await ctx.close()
        await browser.close()
    print(f'캡처: {OUT.relative_to(ROOT)}/')
    print('\n'.join(checks))
    print('오류:', json.dumps(errors, ensure_ascii=False, indent=1) if errors else '없음')
    if errors:
        sys.exit(1)


if __name__ == '__main__':
    asyncio.run(run_long() if '--long' in sys.argv else main())
