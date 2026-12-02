"""7부 측정 D-2 ②: 눈벌 끝 저장(save_<직업>_p6c.json)의 장비를 「신물」로 바꾼 사본을 만든다(저장 사본은 커밋하지 않음 — 기본 /tmp/newgrade_saves).

사용: python3 tools/make_newgrade_saves.py <직업…|all> [--out <폴더>] [--variants v1,v2,v3,v4,v5]
사본(폴더 <out>/<이름>/save_<직업>_p6c.json — sim_sea4.py의 "from"에 그대로 넣으면 됨):
  v1  그대로(영물 III 한 벌, 재련 4차)                  — 기준(「없음」)
  v2  신물 I 한 벌(다섯 칸 모두 장비 번호 28)            — 재련은 그대로 4차
  v3  신물 IV 한 벌(다섯 칸 모두 31)                     — 재련은 그대로 4차
  v4  신물 IV 한 벌 + 재련 5차 계승 +25(다섯 칸 모두)    — 설계서 C-1 ② 「IV 한 벌 + 계승」
  v5  신물 I 한 벌 + 재련 5차 계승 +25(다섯 칸 모두)     — 이야기 끝을 「신물 I 다섯 칸 + 5차 계승」으로 넘는지 보는 덤 사본(설계서 B-2)
- 영물 장비·깃든 짐승 정보는 그대로 둔다(영물을 낀 칸이 신물로 바뀌어도 가진 영물이 남아 있는 동안은 짐승 효과가 이어짐 — 설계서 C-1 ④). 신화 보물 2개·조합은 아직 없어 안 넣는다.
- 5차 계승은 코드의 refineInherit와 같은 식: 그때까지의 재련 효과(base + (refinePct(lv) − refinePct(15)) × 0.75)를 base로 굳히고, 새 차수는 +25까지 올린 모양(r.t = 5, r.lv = 25, r.sp 비움).
- 신물이 나오게 하려고 시험 스위치(newGradeForce)는 쓰지 않는다 — 장비 번호 28~31은 닫힘이어도 능력치 계산(gearEquipPct)에 그대로 들어가고, 스위치를 켜면 재련 계승이 불러올 때 저절로 5차로 가거나 7부 드롭이 섞여 측정이 흔들린다.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SIMD = ROOT / 'docs' / 'patch-sea' / 'sim'
CLASSES = ['musa', 'jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek']
SLOTS = ['weapon', 'armor', 'helm', 'shoulder', 'boots']
NEW_I = 28            # 신물 I의 장비 번호(코드 NEW_GRADE_I)
GEAR_N = 32           # 장비 번호 칸 수(코드 GEAR_N)
REFINE_INHERIT = 15   # 계승하면 돌아가는 단계(코드 REFINE_INHERIT)
REFINE_LATE = 0.75    # 계승된 뒤 새로 오르는 재련 몫의 배율(코드 REFINE_LATE)
VARIANTS = {          # 이름: (신물 몇 단계(0 = 안 바꿈, 1~4 = I~IV), 5차 계승 +25 여부)
    'v1': (0, False),
    'v2': (1, False),
    'v3': (4, False),
    'v4': (4, True),
    'v5': (1, True),
}


def refine_pct(lv):
    return 4 * lv + 0.3 * lv * lv        # 코드 refinePct


def refine_eff(r):
    """코드 refineEff: 계승된 몫(base)은 그대로, 계승 뒤 새로 오르는 몫만 ×REFINE_LATE."""
    if r.get('t'):
        return (r.get('base') or 0) + (refine_pct(r['lv']) - refine_pct(REFINE_INHERIT)) * REFINE_LATE
    return refine_pct(r['lv'])


def make(save, tier, gen5):
    s = json.loads(json.dumps(save))     # 깊은 복사
    for sl in SLOTS:
        if tier:
            g = s['gear'][sl]
            g['count'] = (list(g['count']) + [0] * GEAR_N)[:GEAR_N]
            g['seen'] = (list(g.get('seen', [])) + [False] * GEAR_N)[:GEAR_N]
            it = NEW_I + tier - 1
            g['count'][it] = max(1, g['count'][it])
            g['seen'][it] = True
            s['equip'][sl] = it
        if gen5:
            r = s['refine'][sl]
            r['base'] = refine_eff(r)    # 5차 계승: 그때까지의 효과를 굳히고
            r['lv'] = 25                 # 새 차수를 +25까지 올린 모양
            r['t'] = 5
            r['drops'] = 0
            r['sp'] = {'g': 0, 'gm': 0, 'du': 0}
    return s


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('classes', nargs='+', help='직업 이름들(musa jagaek sulsa doin gungsa changgaek) 또는 all')
    ap.add_argument('--out', default='/tmp/newgrade_saves', help='사본을 둘 폴더(저장소 밖 — 커밋하지 않음)')
    ap.add_argument('--variants', default='v1,v2,v3,v4,v5')
    a = ap.parse_args()
    out = Path(a.out).resolve()
    if ROOT in out.parents or out == ROOT:
        sys.exit('사본은 저장소 밖(/tmp 등)에 두세요: ' + str(out))
    classes = CLASSES if 'all' in a.classes else a.classes
    for c in classes:
        base = json.loads((SIMD / f'save_{c}_p6c.json').read_text(encoding='utf-8'))
        for v in a.variants.split(','):
            tier, gen5 = VARIANTS[v]
            d = out / v
            d.mkdir(parents=True, exist_ok=True)
            s = make(base, tier, gen5)
            (d / f'save_{c}_p6c.json').write_text(json.dumps(s, ensure_ascii=False), encoding='utf-8')
            print(f'{c} {v}: 장비 {[s["equip"][sl] for sl in SLOTS]} 재련 {[(s["refine"][sl]["t"], s["refine"][sl]["lv"], round(refine_eff(s["refine"][sl]), 1)) for sl in SLOTS]}')


if __name__ == '__main__':
    main()
