"""4부 바다 진행 시뮬(물의 신화 5·7단계): 바다 하나를 처음부터 그 바다 이야기 끝까지 돌리고 이정표 표를 찍는다.

사용: python3 tools/sim_sea4.py <직업: musa|jagaek|sulsa|doin|gungsa|changgaek> [최대 시간=40] [덮어쓰기 JSON] [출발점: end|sea1|sea2|sea3|ind1|ind2|ind3|p6a|p6b (기본 end)]
- 출발점 end = docs/patch-sea/sim/save_<직업>_end.json(3부 끝) → 동해(46~52장)를 돌리고 save_<직업>_sea1.json 을 남긴다.
  sea1 → 남쪽 바다(53~59장) → save_<직업>_sea2.json, sea2 → 깊은 바다(60~67장) → save_<직업>_sea3.json(4부 끝, 5부 시뮬·바다 진 기준의 출발점).
  ind3(수미산 끝 저장) → 6부 첫 땅 버들골(91~95장) → save_<직업>_p6a.json (2026-11-30, EXP_K[11] 0.0073으로 다시 맞춤 — 여의주 바닥값 뒤).
  p6a(버들골 끝 저장) → 6부 둘째 땅 독뫼산성(96~99장) → save_<직업>_p6b.json (2026-11-30, EXP_K[12] 0.0042로 다시 맞춤(CONT[12].r은 0.45 그대로) — 여의주 바닥값 뒤. 눈벌 한계 측정·진행의 출발점).
  p6b(독뫼산성 끝 저장) → 6부 셋째 땅 눈벌(100~104장) → save_<직업>_p6c.json (2026-11-30, EXP_K[13] 0.0028로 다시 맞춤 — 여의주 바닥값 뒤. 눈벌 끝 저장은 6부 끝 = 7부 출발점, Lv.700).
- 덮어쓰기 예: '{"over":{"SEA2.e0":160,"EXP_K.6":0.03,"gateOff":true}}' — 빌드 없이 수치를 바꿔 본다(tools/test_game.py SIM의 opts). "nosave":true 면 저장을 남기지 않는다.
  "from":"<저장 파일>" 이면 그 저장에서 시작한다(「4부부터 시작」 캐릭터의 진행을 볼 때 — 저장은 남기지 않음).
- "saveas":"<글자>" 면 끝 저장을 save_<직업>_<OUT>_<글자>.json 으로 남긴다("from"과 함께 써도) — 9-3(레벨 문 수련)을 켠 채 이어 돌릴 때. "nolg":true 면 9-3 새 요소를 시뮬에서 끈다.
- 이야기가 끝난 저장의 「문 없이 2시간 한계」(다음 땅 세기 정하기, 땅 표가 아직 없을 때의 임시 방법 — 2026-11-30 버들골 p6a): '{"from":"docs/patch-sea/sim/save_<직업>_p6a.json","stopQ":99999,"nosave":true,"over":{"gateOff":true,"FIELD_LATE.k":1}}' ind3 로 2시간 돌려 끝 단계를 보고
  e = CONT[11].e0 + r×(단계−1)(독뫼산성은 p6a 저장으로 같은 명령 — `… ,"over":{"gateOff":true}}' p6a` 의 e = CONT[12].e0 + r×(단계−1)). gateOff는 반드시 over 안에(바깥에 두면 안 먹음), FIELD_LATE.k 1은 이야기를 마친 땅의 끝없는 신화 잡몹 덜기(체력 1/5)를 꺼서 한계가 부풀지 않게.
- 눈벌 끝 저장(p6c, 7부 출발점)의 「문 없이 2시간 한계」(2026-12-01, 7부 측정 D-2): 7부 땅이 아직 없어 세계 13에서 그대로 민다 — 시작 이름은 `p6b`(세계 13)를 쓰고 `from`에 p6c 저장을 준다
  (`… '{"from":"docs/patch-sea/sim/save_<직업>_p6c.json","stopQ":99999,"nosave":true,"over":{"gateOff":true,"FIELD_LATE.k":1}}' p6b`). 한계 단계의 세기 = CONT[13].e0 + r×(단계−1).
  장비를 바꾼 사본(`tools/make_newgrade_saves.py`)으로 잴 때는 최상위에 `"keepSp":true`를 더한다 — 신물(장비 번호 28~)을 낀 칸의 영물(24~27)을 시뮬의 「남는 장비 갈기」가 지우지 않게 숨겨 두어(깃든 짐승 효과를 지키고 갈아서 생기는 쇳가루도 없앰), 신물 한 벌의 능력치 몫만 보게 한다. 안 더하면 새 칸 셋의 영물이 갈려 짐승 효과를 잃은 값이 나온다.
- 6부 세 땅은 반드시 `ind3 → p6a → p6b` 순서로 앞 땅 저장을 새로 만든 뒤 이어서 돌린다(여의주 바닥값은 땅마다 첫 이야기 퀘스트를 받을 때 들어오므로, 옛 저장에서 이어 출발하면 앞 땅 값이 안 들어올 수 있다). 처음 재는 판은 `"nosave":true`로 저장을 안 남기고, 값을 정한 판만 저장을 남긴다.
- 빌드된 index.html 을 쓴다(먼저 python3 tools/build.py). 40시간에 실제 2~3분, 코어 하나.
"""
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_game as T  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

cls = sys.argv[1]
hours = float(sys.argv[2]) if len(sys.argv) > 2 else 40
over = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
start = sys.argv[4] if len(sys.argv) > 4 else 'end'
W = {'end': 5, 'sea1': 6, 'sea2': 7, 'sea3': 8, 'ind1': 9, 'ind2': 10, 'ind3': 11, 'p6a': 12, 'p6b': 13}[start]          # 이번에 도는 바다·천축(세계 번호)
OUT = {5: 'sea1', 6: 'sea2', 7: 'sea3', 8: 'ind1', 9: 'ind2', 10: 'ind3', 11: 'p6a', 12: 'p6b', 13: 'p6c'}[W]
nosave = bool(over.pop('nosave', False))
saveas = over.pop('saveas', None)   # 저장을 save_<직업>_<OUT>_<글자>.json 으로 남김(기존 저장을 덮지 않고 9-3을 켠 채 이어 돌릴 때)
SIMD = T.ROOT / 'docs' / 'patch-sea' / 'sim'
src = over.pop('from', None)   # 다른 저장 파일에서 시작(예: 「4부부터 시작」 캐릭터) — 이때는 저장을 남기지 않는다
save = Path(src).read_text(encoding='utf-8') if src else (SIMD / f'save_{cls}_{start}.json').read_text(encoding='utf-8')
nosave = nosave or (bool(src) and not saveas)
ANCHOR = "if (opts.snapQ && !('q' in snaps)"
SIM = T.SIM.replace(ANCHOR,
    "if (!('sea' in first) && G.S.world >= opts.seaW) first.sea = Math.round(t / 60);\n"
    "    if (G.S.quest.main >= opts.stopQ && !G.raid) { G.S.gold += lgBank.g; G.S.gems += lgBank.e; lgBank.g = lgBank.e = 0; snaps.out = JSON.stringify(G.S); first.END = Math.round(t / 60); break; }\n"
    "    " + ANCHOR)
assert SIM != T.SIM
# 이야기를 마친 순간(stopQ)에는 다음 땅으로 건너지 않고 저장한다(2026-11-30). 예전 저장(p6a·p6b)은 다음 땅이 아직 없어서 건너기가 막혀 「이야기 끝 · 아직 안 건넘」 모양으로 남았는데,
# 6부 세 땅이 다 들어간 지금은 시뮬이 같은 2초 안에 바로 건너 버려서 「건넌 뒤」 모양(세계 +1, 1단계)으로 남는다 → 시험(건너기 카드·옛 저장)이 기대하는 예전 모양을 지키려고 막는다.
# 7부 측정 D-2: opts.keepSp면 신물을 낀 칸의 영물을 「갈기」에서 숨긴다 — 쇼핑 묶음(2초마다)에 들어가기 직전에 영물 개수·짐승 표를 따로 두고 0으로, 다음 틱 맨 앞에서 되돌림(그 사이 게임 시간은 안 흐름)
SHOP = "    if (t >= nextShop) {\n      nextShop = t + 2;"
UPD = "    G.update(dt); G.addTime(dt * 1000);"
assert SIM.count(SHOP) == 1 and SIM.count(UPD) == 1
SIM = SIM.replace(SHOP, "    if (opts.keepSp && t >= nextShop && !G.__spStash) { const sp = G.S.spirit && G.S.spirit.pool; if (sp) { G.__spStash = {c:{}, p:{}}; for (const k of G.ALL_SLOTS) { if (G.S.equip[k] < 28) continue; const c = G.S.gear[k].count; G.__spStash.c[k] = c.slice(24, 28); G.__spStash.p[k] = sp[k].slice(); for (let z = 24; z < 28; z++) c[z] = 0; } } }\n" + SHOP)
SIM = SIM.replace(UPD, "    if (G.__spStash) { const st = G.__spStash; G.__spStash = null; for (const k of Object.keys(st.c)) { const c = G.S.gear[k].count; for (let z = 0; z < 4; z++) c[24 + z] = st.c[k][z]; G.S.spirit.pool[k] = st.p[k]; } G.refreshStats(); }\n" + UPD)
CROSS = "if (G.crossReady()) G.doCross();"
assert CROSS in SIM
SIM = SIM.replace(CROSS, "if (G.crossReady() && !(G.S.quest.main >= opts.stopQ && G.S.world + 1 > opts.seaW)) G.doCross();")


async def main():
    t0 = time.time()
    async with async_playwright() as p:
        b = await T.launch(p)
        page = await (await b.new_context()).new_page()
        await T.fresh(page)
        ends = await page.evaluate("() => { const G = window.__game; return {5:G.PART4A_END, 6:G.PART4B_END, 7:G.PART4_END, 8:G.PART5A_END, 9:G.PART5B_END, 10:G.PART5_END, 11:G.PART6A_END, 12:G.PART6B_END, 13:G.PART6_END, n:G.MAIN_Q.length, q0:{5:G.PART3_END, 6:G.PART4A_END, 7:G.PART4B_END, 8:G.PART4_END, 9:G.PART5A_END, 10:G.PART5B_END, 11:G.PART5_END, 12:G.PART6A_END, 13:G.PART6B_END}, cap:G.LV_CAP}; }")
        stopQ = ends[str(W)] if ends[str(W)] and ends[str(W)] > 0 else ends['n']
        marks = list(range(120, int(hours * 60) + 1, 120))
        opts = {'dt': 0.2, 'marks': marks, 'load': save, 'raidlog': True, 'seaW': W, 'stopQ': stopQ}
        opts.update(over)
        r = await page.evaluate(SIM, [hours * 60, cls, opts])
        info = await page.evaluate("() => { const G = window.__game, S = G.S; return {n:G.MAIN_Q.length, q:S.quest.main, lv:S.level, st:S.maxStage, job:S.job, w:S.world, atk:G.ST.atk, hp:G.ST.maxHp, pw:G.power(G.ST), lg:S.lg ? S.lg.st : null, gd:[G.guardLv('yongsin'), G.guardLv('eopsin')], mem:S.mem ? S.mem.p : null, aw2:S.aw2 ? [S.aw2.q, !!S.aw2.got] : null}; }")
        titles = await page.evaluate("() => window.__game.MAIN_Q.map(q => q.t)")
        await b.close()
    for line in r['log']:
        print(line[:150])
    f = r['first']
    hh = lambda k: f'{f[k] / 60:.1f}' if k in f else '-'
    lv0, lv1 = (600 if W == 11 else ends['cap'][W - 1]), ends['cap'][W]   # 11 버들골: 앞 땅(수미산)의 이야기 끝 Lv.600부터(만렙 700이 아니라)
    print(f"\n[{cls}] {start} → 세계 {W} 도착 {hh('sea')}h · " + ' · '.join(f"Lv{lv} {hh(f'L{W}:{lv}')}h" for lv in range(lv0 + 2, lv1 + 1, 2)))
    print('  단계: ' + ' · '.join(f"{s} {hh(f'{W}:{s}')}h" for s in (4, 8, 11, 14, 17, 21, 24, 27, 31, 33, 35, 37, 40, 45, 50, 60)))
    q0 = ends['q0'][str(W)]
    print(f"  5차 전직 {hh('J5')}h(실패 {f.get('JF5', 0)}번) · 6차 전직 {hh('J6')}h(실패 {f.get('JF6', 0)}번) · 이야기: " + ' · '.join(f"Q{q} {hh('Q' + str(q))}h" for q in range(q0, stopQ + 1, 2)))
    stays = [(q, (f[f'Q{q}'] - f[f'Q{q - 1}']) / 60) for q in range(q0 + 1, stopQ + 1) if f'Q{q}' in f and f'Q{q - 1}' in f]   # 이야기 하나(q번째)를 앞 이야기를 마친 뒤 깨기까지 머문 시간(레벨 문에 막히면 길어짐)
    print('  이야기 머문 시간(0.1시간 넘은 것): ' + ' · '.join(f"#{q} {titles[q - 1]} {h:.1f}h" for q, h in stays if h >= 0.1))
    print(f"  환생의 기억 {info['mem']}(진 {f.get('MF', 0)}번) " + ' '.join(f"M{k} {hh('M' + str(k))}h" for k in (4, 8, 12)) + f" · 초각성기 2 {info['aw2']} " + ' '.join(f"A{k} {hh('A' + str(k))}h" for k in (1, 3, 5)))
    for x in r.get('raids', []):
        if x['w'] == W and (str(x['k'])[:1] in ('d', 'n', 'x', 'r', 'c', 'u', 'w', 'f', 'v') or x['k'] == 'job'):
            print(f"  레이드 {x['k']}: {x['dur']}초 {'승' if x['win'] else '패'} (Lv{x['lv']} · {x['st']}단계 · 기준 {x['ref']})")
    end = f.get('END')
    print(f"  끝: {'%.1f시간' % (end / 60) if end else '못 닿음'} · 지금 이야기 {info['q']}/{info['n']}(멈춤 {stopQ}) · Lv{info['lv']} · {info['st']}단계 · 전직 {info['job']} · 전투력 {info['pw']:.3g} · 걸린 시간 {time.time() - t0:.0f}초")
    lg = info.get('lg')
    if lg and lg['b'] > 0:   # 물의 신화 9-3: 레벨 문 수련
        print(f"  레벨 문 {lg['t'] / 3600:.1f}시간(전체의 {lg['t'] / 3600 / max(0.01, (end or hours * 60) / 60) * 100:.0f}%) · 배율 {(lg['b'] + lg['e']) / lg['b']:.3f} · 의뢰 {lg['q']}번 · 향 {lg['i'] / 3600:.1f}시간 · 용왕신 Lv{info['gd'][0]} · 업신 Lv{info['gd'][1]}")
    if 'out' in r['snaps'] and not nosave:
        outp = SIMD / (f'save_{cls}_{OUT}_{saveas}.json' if saveas else f'save_{cls}_{OUT}.json')
        outp.write_text(r['snaps']['out'], encoding='utf-8')
        print('  저장:', outp)


asyncio.run(main())
