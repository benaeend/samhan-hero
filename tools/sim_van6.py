"""선발대(이미 Lv.700에 닿은 용사)가 6부(버들골 91장 ~ 눈벌 104장, 이야기 407번까지)를 도는 시뮬(6부 마무리 측정 ②, 설계서 D-4 #3).

사용(먼저 python3 tools/build.py — 빌드된 index.html 을 쓴다):
  python3 tools/sim_van6.py <직업> <저장.json> [최대 시간=40] [이야기 끝난 뒤 더 돌릴 시간=3] [덮어쓰기 JSON]
  예) python3 tools/sim_van6.py musa docs/patch-sea/sim/max700/end_musa_a.json 40 3
      python3 tools/sim_van6.py doin docs/patch-sea/sim/realm/doin_r100_fast.json
- 저장은 5부 끝(수미산)에서 Lv.700에 닿은 용사(docs/patch-sea/sim/max700/end_*_a.json · realm/*_r40.json · *_r100_fast.json). 불러오면 mergeState가 이야기 번호를 91장 첫 퀘스트로 되돌려 6부를 처음부터 돈다(끝없는 신화 횟수는 quest.myth로).
- sim_sea4.py 와 달리 세 땅을 이어 돌리고(건너기는 SIM이 알아서), 이야기 407번(PART6_END)을 마치면 「더 돌릴 시간」만큼 눈벌에서 더 밀어 본다 = 이야기 뒤 눈벌에서 멈추는 단계(7부 계획용).
  이야기를 마친 땅은 끝없는 신화 잡몹 덜기(FIELD_LATE)가 켜져 한계가 부풀므로 "FIELD_LATE.k":1 을 기본으로 덮는다(sim_sea4.py 「문 없이 2시간」과 같은 까닭).
  덮어쓰기 JSON에 "limit":true 를 주면 이야기 407번을 마치는 순간 문(이야기·레벨)을 꺼서(gateOff) 「힘이 막는 단계」를 본다(안 주면 레벨 문이 막는 단계 — Lv.700 상한이라 눈벌 50단계대 초반).
- 찍는 것: 땅마다 도착 시각 · 이야기 하나에 머문 시간(0.1시간 넘은 것) · 보스 문이 막은 시간(g<땅>st 이야기 · lv 레벨 · ok 열림, 분) · 보스 도전 시작/패/승(b<땅>) · 지는 단계 · 레이드 · 끝 단계.
  「레벨 문에 막힘」= g<땅>lv, 「힘에 막힘」= 문이 열렸는데 보스를 못 깨 지는 것(b<땅>:fail 이 많고 단계가 안 오름).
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
save_path = Path(sys.argv[2])
hours = float(sys.argv[3]) if len(sys.argv) > 3 else 40
extra = float(sys.argv[4]) if len(sys.argv) > 4 else 3
over = json.loads(sys.argv[5]) if len(sys.argv) > 5 else {}
limit = bool(over.pop('limit', False))
over_vals = {'FIELD_LATE.k': 1}
over_vals.update(over.pop('over', {}))
save = save_path.read_text(encoding='utf-8')

ANCHOR = "if (opts.snapQ && !('q' in snaps)"
LOOP = "for (let i = 1; i <= steps; i++) {"
SIM = T.SIM.replace(ANCHOR,
    "if (opts.van) { const V = opts.van;\n"
    "      if (i % 5 === 0 && !G.raid) { const gt = G.bossGate(); const k = 'g' + G.S.world + (gt.ok ? 'ok' : gt.story ? 'st' : 'lv'); first[k] = (first[k] || 0) + dt * 5 / 60; }\n"
    "      if (!('VQ' in first) && G.S.quest.main >= V.q && !G.raid) { first.VQ = Math.round(t / 60); first.VQs = G.S.maxStage; first.VQw = G.S.world; if (V.limit) G.gateOff = true; }\n"
    "      if ('VQ' in first && t / 60 >= first.VQ + V.extra) { first.VEND = Math.round(t / 60); break; } }\n"
    "    " + ANCHOR)
SIM = SIM.replace(LOOP,
    "if (opts.van) { G.onBoss = k => { const w = G.S.world, a = 'b' + w + ':' + k; first[a] = (first[a] || 0) + 1; if (k === 'fail') { const s = 'f' + w + ':' + G.S.stage; first[s] = (first[s] || 0) + 1; } }; }\n"
    "  " + LOOP, 1)
assert SIM != T.SIM and 'G.onBoss' in SIM and 'VEND' in SIM


async def main():
    t0 = time.time()
    async with async_playwright() as p:
        b = await T.launch(p)
        page = await (await b.new_context()).new_page()
        await T.fresh(page)
        ends = await page.evaluate("() => { const G = window.__game; return {a:G.PART6A_END, b:G.PART6B_END, c:G.PART6_END, n:G.MAIN_Q.length, cap:G.LV_CAP}; }")
        marks = list(range(120, int(hours * 60) + 1, 120))
        opts = {'dt': 0.2, 'marks': marks, 'load': save, 'raidlog': True, 'van': {'q': ends['c'], 'extra': extra * 60, 'limit': limit}, 'over': over_vals}
        opts.update(over)
        r = await page.evaluate(T.SIM if False else SIM, [hours * 60, cls, opts])
        info = await page.evaluate("() => { const G = window.__game, S = G.S; return {n:G.MAIN_Q.length, q:S.quest.main, lv:S.level, st:S.maxStage, w:S.world, job:S.job, atk:G.ST.atk, hp:G.ST.maxHp, pw:G.power(G.ST), tti:S.myth.tti || 0, gj:S.myth.gunjeok || 0, falls:S.rec.falls, titles:G.MAIN_Q.map(q => q.t)}; }")
        await b.close()
    for line in r['log']:
        print(line[:170])
    f = r['first']
    hh = lambda k: f'{f[k] / 60:.1f}' if k in f else '-'
    arr = {}
    for k, v in f.items():
        if ':' in k and k[0].isdigit():
            w, s = k.split(':')
            if w in ('11', '12', '13'):
                arr[w] = min(arr.get(w, 1e9), v)
    print(f"\n[{cls}] {save_path.name} · 시작 Lv.700(저장) → 이야기 {ends['c']}번(= 104장 끝)")
    print('  땅 도착: ' + ' · '.join(f"{n} {arr[w] / 60:.1f}h" if w in arr else f"{n} -" for w, n in (('11', '버들골'), ('12', '독뫼산성'), ('13', '눈벌'))) + f" · 이야기 끝(407) {hh('VQ')}h(그때 {f.get('VQs', '-')}단계, 세계 {f.get('VQw', '-')}) · 이야기 뒤 {extra:g}시간 더({'문 끔 — 힘의 한계' if limit else '진짜 문 — 레벨 문'}) → {hh('VEND')}h")
    titles = info['titles']
    q0 = ends['a'] - 23   # 91장 첫 퀘스트 번호(PART5_END) — 버들골 이야기 23개
    stays = [(q, (f[f'Q{q}'] - f[f'Q{q - 1}']) / 60) for q in range(q0 + 1, ends['c'] + 1) if f'Q{q}' in f and f'Q{q - 1}' in f]
    print('  이야기 머문 시간(0.1시간 넘은 것): ' + ' · '.join(f"#{q} {titles[q - 1]} {h:.1f}h" for q, h in stays if h >= 0.1))
    for w, n in (('11', '버들골'), ('12', '독뫼산성'), ('13', '눈벌')):
        g = {k: f.get(f'g{w}{k}', 0) for k in ('ok', 'st', 'lv')}
        bs = {k: f.get(f'b{w}:{k}', 0) for k in ('start', 'fail', 'win')}
        fl = sorted(((int(k.split(':')[1]), v) for k, v in f.items() if k.startswith(f'f{w}:')), key=lambda x: -x[1])[:5]
        print(f"  {n}: 문 열림 {g['ok']:.0f}분 · 이야기 문 {g['st']:.0f}분 · 레벨 문 {g['lv']:.0f}분 | 보스 도전 {bs['start']} (승 {bs['win']} · 패 {bs['fail']})" + (' · 많이 진 단계 ' + ', '.join(f'{s}단계 {v}번' for s, v in fl) if fl else ''))
    ss = (4, 8, 11, 14, 17, 21, 24, 27, 31, 33, 35, 37, 40, 41, 43, 45, 47, 50, 51, 53, 55, 58, 60, 65, 70, 80, 90, 100)
    for w, n in (('11', '버들골'), ('12', '독뫼산성'), ('13', '눈벌')):
        print(f'  {n} 단계 처음 닿은 시각: ' + ' · '.join(f"{s} {hh(f'{w}:{s}')}h" for s in ss if f'{w}:{s}' in f))
    for x in r.get('raids', []):
        if x['w'] in (11, 12, 13) and (str(x['k'])[:1] in ('w', 'f', 'v', 'x', 'r', 'n', 'd', 'u', 'c') or x['k'] == 'job'):
            print(f"  레이드 {x['k']}: {x['dur']}초 {'승' if x['win'] else '패'} (Lv{x['lv']} · {x['st']}단계 · 기준 {x['ref']})")
    print(f"  끝: 이야기 {info['q']}/{info['n']} · 세계 {info['w']} · Lv{info['lv']} · 최고 {info['st']}단계 · 전투력 {info['pw']:.3g} · 손목 띠 {info['tti']} · 군적 {info['gj']} · 쓰러짐 {info['falls']} · 걸린 시간 {time.time() - t0:.0f}초")


asyncio.run(main())
