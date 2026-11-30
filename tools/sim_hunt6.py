"""사냥 박자 표 HUNT.w 점검(6부 닫기 마무리 ②, 2026-11-30): 저장 하나의 지금 단계에서 몹 10마리를 잡는 데 걸리는 시간을
「사냥 박자(지금)」와 「레이드 박자(예전 방식, G.beat='raid')」로 각각 재서 「새÷예전」 처치 속도를 낸다 — 1.00~1.10이면 표가 맞는 것.
사용: python3 tools/sim_hunt6.py <직업> <저장 이름 쪽(ind3·p6a·p6b·p6c …)>[,…] [판 수=4] [단계=저장의 지금 단계]
  저장은 docs/patch-sea/sim/save_<직업>_<이름>.json. 5부 줄(HUNT.w[6])은 ind3, 6부 줄(HUNT.w[7])은 p6a·p6b·p6c.
  한 판 = 저장을 처음으로 되돌리고 그 단계 1단계 사냥터에서 몹 10마리가 죽을 때까지(최대 150초) 게임 시간을 돌림. 두 박자를 번갈아 돌려 운을 나눈다."""
import asyncio, sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_game as T
from playwright.async_api import async_playwright

SIMD = T.ROOT / 'docs' / 'patch-sea' / 'sim'
JS_LOAD = r"""
([save, cls]) => {
  const G = window.__game; G.quiet = true; G.noFork = true;
  Object.assign(G.S, G.mergeState(JSON.parse(save)));
  const S = G.S; S.cls = cls; if (S.world >= 3) G.refineInherit();
  S.mode = 'auto'; S.presetMode = 'auto';
  G.powK = 1; G.refreshStats(); G.setStage(S.stage);
  const save0 = JSON.stringify(S);
  window.__reset = () => { const d = JSON.parse(save0); for (const k of Object.keys(S)) if (!(k in d)) delete S[k]; Object.assign(S, d); };
  return {w:S.world, st:S.stage, lv:S.level, hw:G.huntW(), f:G.huntF(), c:G.huntC()};
}
"""
JS_HUNT = r"""
([beat, n, st]) => {
  const G = window.__game, S = G.S; let sum = 0, dead = 0;
  for (let j = 0; j < n; j++){
    window.__reset(); G.beat = beat; G.powK = 1; G.refreshStats(); G.resetRuntime(); G.setStage(st);
    S.inv.potion = 9999; S.inv.elixir = 9999; S.inv.mana = 9999;
    const k0 = S.rec.kills; let t = 0;
    while (t < 150 && S.rec.kills - k0 < 10){ if (G.hero.hp < G.ST.maxHp * 0.5) dead++; G.hero.hp = G.ST.maxHp; if (G.hero.wound) G.hero.wound = 0; G.update(0.05); t += 0.05; }   // 몹 공격은 재는 동안 체력을 매 틱 채워 받는 피해(경제)를 섞지 않는다
    sum += t;
  }
  G.beat = null;
  return {t:sum / n, dead};
}
"""


async def main():
    cls = sys.argv[1]; names = sys.argv[2].split(','); n = int(sys.argv[3]) if len(sys.argv) > 3 else 4; st_ov = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    async with async_playwright() as p:
        b = await T.launch(p)
        for nm in names:
            path = SIMD / f'save_{cls}_{nm}.json'
            page = await (await b.new_context()).new_page()
            await T.fresh(page)
            info = await page.evaluate(JS_LOAD, [path.read_text(encoding='utf-8'), cls])
            st = st_ov or info['st']
            old = new = 0; dd = 0
            for r in range(n):   # 번갈아: 예전 → 지금
                a = await page.evaluate(JS_HUNT, ['raid', 1, st]); c = await page.evaluate(JS_HUNT, [None, 1, st])
                old += a['t']; new += c['t']; dd += a['dead'] + c['dead']
            old /= n; new /= n
            print(f"{cls:9s} {nm:5s} 세계 {info['w']}(묶음 {info['hw']}) 단계 {st} Lv{info['lv']}  w {info['f']} c {info['c']}  10마리: 예전 {old:5.1f}초 지금 {new:5.1f}초  새÷예전 속도 {old / new:4.2f}  (체력 절반 아래로 간 틱 {dd})", flush=True)
            await page.context.close()
        await b.close()
asyncio.run(main())
