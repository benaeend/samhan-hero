"""6부(「사람의 신화」) 연출 초안 점검 — 글 담당이 쓴 연출 대본(.txt)을 게임에 넣기 전에, 게임이 그 컷을 그릴 수 있는지 한꺼번에 본다.

사용: python3 tools/build.py && python3 tools/check_part6_cuts.py [초안 파일 또는 폴더 ...]
  · 인자가 없으면 /home/claude/report/6부_글 의 0*.txt 세 개를 읽는다(읽기만 하고 고치지 않는다).
  · 초안은 MAIN_Q·CH_OPEN과 같은 모양: `91:[컷, …]`(장 여는 연출) 또는 `{ch:91, t:'제목', …, cs:[컷, …]}`(퀘스트). `//`·`/* */` 주석은 건너뛴다.
  · 컷 하나 = [배경, '등장인물,…', 효과, [[말한 사람, 대사, 직업 키?, 표정?], …], 컷 직업 키?]
점검 항목(컷마다): ① 배경이 그려지는가(cutBg는 모르는 이름도 단색 바탕을 돌려주므로 단색 #101420이면 「없음」) ② 등장인물 열쇠(CAST·hero·k:·m:몬스터)가 그려지는가
  ③ 말한 사람이 WHO 표에 있고 그 인물을 그릴 수 있는가 ④ 효과 이름이 cutCheck의 FX_OK에 있는가, 그리고 renderCut이 실제로 그리는가 ⑤ 대사 모양·직업 키·표정 이름
  참고: 말하는 사람 표시(노란 ▼)가 안 뜨는 줄 / 우막쇠(makoe)를 변형(띠·펴진 손·도끼)으로 바꿔야 하는 컷.
몬스터 그림이 아직 없는 것(NEXT_STEP_ART)은 실패가 아니라 「다음 걸음에서 해결」로 따로 센다. 실패가 있으면 종료 코드 1.
주의: 점검은 file:// 주소로 연다(로컬 웹서버로 열면 온라인 서버(Supabase)가 켜진다 — 쓰지 않는다).
"""
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_game as tg  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

ROOT = tg.ROOT
DEFAULT_DIR = Path('/home/claude/report/6부_글')
NEXT_STEP_ART = []   # 몬스터 그림이 아직 없는 것의 목록 — 손님 sonnim·눈벌 늙은 범 beom·무주 muju는 6부 그림 ②에서 MOB_HD에 그려 넣어 비었다
LINE_CLS = ['gwon', '!gwon', 'ju', 'bal']    # 직업 표시 중 직업 이름이 아닌 것
CLASSES_FALLBACK = ['musa', 'jagaek', 'sulsa', 'doin', 'gungsa', 'changgaek', 'gwon']


# ───────────────────────── 초안 읽기(자바스크립트 모양 글을 파이썬 값으로) ─────────────────────────
class JList(list):
    line = 0


class JObj(dict):
    line = 0


class Parser:
    def __init__(self, text):
        self.s, self.i, self.line = text, 0, 1

    def err(self, msg):
        raise ValueError(f'{self.line}줄: {msg}')

    def ws(self):
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if c == '\n':
                self.line += 1; self.i += 1
            elif c in ' \t\r':
                self.i += 1
            elif s.startswith('//', self.i):
                j = s.find('\n', self.i)
                self.i = n if j < 0 else j
            elif s.startswith('/*', self.i):
                j = s.find('*/', self.i + 2)
                if j < 0:
                    self.err('주석이 닫히지 않음')
                self.line += s.count('\n', self.i, j); self.i = j + 2
            else:
                break

    def string(self):
        q = self.s[self.i]; self.i += 1; out = []
        while self.i < len(self.s):
            c = self.s[self.i]
            if c == '\\':
                nx = self.s[self.i + 1]; self.i += 2
                out.append({'n': '\n', 't': '\t'}.get(nx, nx))
            elif c == q:
                self.i += 1
                return ''.join(out)
            else:
                if c == '\n':
                    self.line += 1
                out.append(c); self.i += 1
        self.err('글자가 닫히지 않음')

    def value(self):
        self.ws()
        if self.i >= len(self.s):
            self.err('값이 없음')
        c = self.s[self.i]
        if c == '[':
            lst = JList(); lst.line = self.line; self.i += 1
            while True:
                self.ws()
                if self.i >= len(self.s):
                    self.err('[ 가 닫히지 않음(시작 ' + str(lst.line) + '줄)')
                if self.s[self.i] == ']':
                    self.i += 1
                    return lst
                if self.s[self.i] == ',':
                    self.i += 1; continue
                lst.append(self.value())
        if c == '{':
            obj = JObj(); obj.line = self.line; self.i += 1
            while True:
                self.ws()
                if self.i >= len(self.s):
                    self.err('{ 가 닫히지 않음(시작 ' + str(obj.line) + '줄)')
                if self.s[self.i] == '}':
                    self.i += 1
                    return obj
                if self.s[self.i] == ',':
                    self.i += 1; continue
                key = self.string() if self.s[self.i] in '\'"' else self.bare()
                self.ws()
                if self.s[self.i] != ':':
                    self.err(f'「{key}」 뒤에 : 가 없음')
                self.i += 1
                obj[key] = self.value()
        if c in '\'"':
            return self.string()
        return self.bare()

    def bare(self):
        m = re.compile(r'[A-Za-z0-9_.+\-$]+').match(self.s, self.i)
        if not m:
            self.err('알 수 없는 글자 ' + repr(self.s[self.i:self.i + 12]))
        self.i = m.end()
        return m.group(0)

    def top(self):
        """파일 맨 위: `숫자:[컷…]`(장 여는 연출) 또는 `{…}`(퀘스트)가 쉼표로 이어짐"""
        items = []
        while True:
            self.ws()
            if self.i >= len(self.s):
                return items
            if self.s[self.i] == ',':
                self.i += 1; continue
            m = re.compile(r'(\d+)\s*:').match(self.s, self.i)
            if m:
                self.i = m.end(); line = self.line
                items.append(('open', int(m.group(1)), self.value(), line))
            elif self.s[self.i] == '{':
                line = self.line
                items.append(('quest', None, self.value(), line))
            else:
                self.err('장 번호(91:[…]) 또는 {…}가 와야 하는데 ' + repr(self.s[self.i:self.i + 12]))


def read_cuts(files):
    """초안 파일들 → 컷 묶음 목록. 묶음 = {where, ch, title, file, line, shots:[{idx, line, bg, cast, fx, lines, cls, raw}]}"""
    groups, bad = [], []
    for f in files:
        try:
            items = Parser(f.read_text(encoding='utf-8')).top()
        except ValueError as e:
            bad.append(f'{f.name} {e}'); continue
        for kind, ch, val, line in items:
            if kind == 'open':
                where, title, shots, ch2 = f'{ch}장 여는 연출', '', val, ch
            else:
                ch2, title = int(val.get('ch', 0) or 0), val.get('t', '')
                where = f'{ch2}장 「{title}」'
                shots = val.get('cs') if isinstance(val.get('cs'), list) else ([val['c']] if isinstance(val.get('c'), list) else [])
                if not shots:
                    bad.append(f'{f.name} {line}줄: {where} — 연출(cs·c)이 없음'); continue
            g = {'where': where, 'ch': ch2, 'title': title, 'file': f.name, 'line': line, 'shots': []}
            for k, sh in enumerate(shots):
                ok = isinstance(sh, list) and len(sh) >= 4 and all(isinstance(x, str) for x in sh[:3]) and isinstance(sh[3], list)
                g['shots'].append({'idx': k + 1, 'line': getattr(sh, 'line', line), 'ok': ok,
                                   'bg': sh[0] if ok else '', 'cast': sh[1] if ok else '', 'fx': sh[2] if ok else '', 'lines': sh[3] if ok else [],
                                   'cls': sh[4] if ok and len(sh) > 4 else ''})
            groups.append(g)
    return groups, bad


# ───────────────────────── 게임 쪽 점검(브라우저) ─────────────────────────
CHECK_JS = r"""
([shots, later]) => {
  const G = window.__game, bgc = {}, out = [];
  const bgOk = k => { if (k in bgc) return bgc[k];
    let ok = false; try { const c = G.cutBg(k), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let same = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i] === 16 && d[i + 1] === 20 && d[i + 2] === 32) same++;
      ok = same !== d.length / 4; } catch (e) { ok = false; }
    return bgc[k] = ok; };
  const art = v => { if (v === 'hero') return 'ok';
    if (v.startsWith('m:')) { const t = v.split(':')[1]; if (G.MOB_HD[t]) return 'ok'; return later.includes(t) ? 'later:' + t : 'bad:몬스터 그림 ' + t; }
    try { const sp = G.castSprite(v, 0, 'right'); return sp && sp.sp ? 'ok' : 'bad:인물 ' + v; } catch (e) { return 'bad:인물 ' + v; } };
  for (const sh of shots) {
    const r = {id: sh.id, bg: sh.bg ? bgOk(sh.bg) : false, cast: [], who: []};
    for (const k of sh.cast.split(',').filter(Boolean)) r.cast.push([k, art(k), (G.CAST[k] && G.CAST[k].of) || '']);
    for (const L of sh.lines) { const who = Array.isArray(L) ? L[0] : null; if (!who || who === '나' || who === '♪') continue;
      const v = G.WHO[who]; r.who.push(v ? [who, art(v), v] : [who, 'bad:말한 사람 표(WHO)에 없음', '']); }
    out.push(r);
  }
  return {out, classes: Object.keys(G.CLASSES || {})};
}
"""


def game_source_facts():
    """index.html에서 cutCheck의 FX_OK, renderCut·nextShot이 실제로 그리는 효과, 표정 이름 목록을 글로 읽는다"""
    src = (ROOT / 'index.html').read_text(encoding='utf-8')
    m = re.search(r"FX_OK = \[(.*?)\]", src)
    fx_ok = set(re.findall(r"'([^']*)'", m.group(1))) if m else set()
    body = ''
    for fn in ('renderCut', 'nextShot'):
        mm = re.search(r"function " + fn + r"\(\)\{.*?\n\}\n", src, re.S)
        body += mm.group(0) if mm else ''
    drawn = set(re.findall(r"\bfx === '(\w+)'", body))
    m = re.search(r"CUT_FACE_OK = \[(.*?)\]", src)
    faces = set(re.findall(r"'([^']*)'", m.group(1))) if m else set()
    return fx_ok, drawn, faces


# ───────────────────────── 우막쇠 변형 추천 ─────────────────────────
OPEN_WORDS = re.compile(r'오른손을 폈|손을 폈|펴진 손|펴져 있|다 펴져|활짝 펴')
BAND_OFF_WORDS = re.compile(r'띠를 풀')   # 99장: 손목 띠를 풀어 용사에게 묶어 주는 컷(이 컷까지는 띠가 보이고 그 뒤로는 없다)
AXE_WORDS = re.compile(r'장작을? ?(패|팼|팬|팰)|도끼')


def makoe_plan(groups):
    """초안에서 makoe를 쓴 컷마다 어느 모습이어야 하는지(띠: 91~98장과 99장 「띠를 풀」 컷까지 / 펴진 손: 104장 「오른손을 폈어요」부터 / 장작 도끼). 파일 차례대로 훑는다"""
    plan, opened, band_gone = [], False, False
    for g in groups:
        for sh in g['shots']:
            keys = [k.strip() for k in sh['cast'].split(',')]
            text = ' '.join(str(L[1]) for L in sh['lines'] if isinstance(L, list) and len(L) > 1)
            if g['ch'] >= 104 and OPEN_WORDS.search(text):
                opened = True
            banded = g['ch'] <= 98 or (g['ch'] == 99 and not band_gone)
            if g['ch'] >= 99 and BAND_OFF_WORDS.search(text):
                band_gone = True   # 이 컷은 아직 띠가 있고(banded 계산 뒤), 다음 컷부터 없다
            if 'makoe' not in keys:
                continue
            if opened and g['ch'] >= 104:
                v = 'makoe_open'
            elif banded:
                v = 'makoe_band'
            else:
                v = 'makoe'
            if AXE_WORDS.search(text):
                v = {'makoe': 'makoe_axe', 'makoe_band': 'makoe_band_axe', 'makoe_open': 'makoe_open_axe'}[v]
            plan.append((g, sh, v))
    return plan


def span(nums):
    nums = sorted(set(nums)); out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f'{nums[i]}~{nums[j]}'); i = j + 1
    return '·'.join(out)


async def run(files):
    groups, bad = read_cuts(files)
    shots = [(g, sh) for g in groups for sh in g['shots']]
    fx_ok, drawn, faces = game_source_facts()
    errors = []
    async with async_playwright() as p:
        b = await tg.launch(p)
        pg = await b.new_page(viewport={'width': 390, 'height': 780}, device_scale_factor=1)
        tg.watch(pg, errors, '점검 ')
        await pg.goto((ROOT / 'index.html').as_uri() + '?simtest'); await pg.wait_for_timeout(1500)
        res = await pg.evaluate(CHECK_JS, [[{'id': i, 'bg': sh['bg'], 'cast': sh['cast'], 'lines': sh['lines']} for i, (g, sh) in enumerate(shots)], NEXT_STEP_ART])
        await b.close()
    classes = set(res['classes'] or CLASSES_FALLBACK) | set(LINE_CLS)
    fails, later, notes, fx_fail = [], {}, [], {}

    def at(g, sh):
        return f"{g['file']}:{sh['line']} {g['where']} {sh['idx']}컷"

    for (g, sh), r in zip(shots, res['out']):
        if not sh['ok']:
            fails.append(f"{at(g, sh)} — 컷 모양이 [배경, 인물, 효과, 대사들]이 아님"); continue
        if not r['bg']:
            fails.append(f"{at(g, sh)} — 배경 「{sh['bg']}」 없음(단색 바탕으로 나옴)")
        keys = [c[0] for c in r['cast']]
        for k, st, _of in r['cast']:
            if st.startswith('bad:'):
                fails.append(f"{at(g, sh)} — 등장인물 {k} : {st[4:]}")
            elif st.startswith('later:'):
                later.setdefault(st[6:], []).append(at(g, sh))
        for who, st, v in r['who']:
            if st.startswith('bad:'):
                fails.append(f"{at(g, sh)} — 말한 사람 「{who}」 : {st[4:]}")
            elif st.startswith('later:'):
                later.setdefault(st[6:], []).append(at(g, sh) + f' (말한 사람 「{who}」)')
            if not st.startswith('bad:') and v not in keys and not any(of == v for _k, _s, of in r['cast']) and v != 'hero' and (at(g, sh), who, v) not in notes:
                notes.append((at(g, sh), who, v))
        if sh['fx'] and sh['fx'] not in fx_ok:
            fails.append(f"{at(g, sh)} — 효과 「{sh['fx']}」가 cutCheck의 FX_OK에 없음")
        elif sh['fx'] and sh['fx'] not in drawn:
            fx_fail.setdefault(sh['fx'], []).append(at(g, sh))
        if sh['cls'] and sh['cls'] not in classes:
            fails.append(f"{at(g, sh)} — 컷의 직업 키 「{sh['cls']}」를 모름")
        for n, L in enumerate(sh['lines'], 1):
            if not isinstance(L, list) or len(L) < 2 or not isinstance(L[1], str):
                fails.append(f"{at(g, sh)} {n}번째 줄 — 대사 모양이 [말한 사람, 대사, …]가 아님"); continue
            if len(L) > 2 and L[2] and L[2] not in classes:
                fails.append(f"{at(g, sh)} {n}번째 줄 — 대사의 직업 키 「{L[2]}」를 모름")
            if len(L) > 3 and L[3] and L[3] not in faces:
                fails.append(f"{at(g, sh)} {n}번째 줄 — 표정 이름 「{L[3]}」를 모름")
    for k in fx_fail:   # 그려지지 않는 효과도 실패로 센다(대본에서는 보이는 줄 알고 쓰지만 화면에는 아무 일도 안 일어남)
        fails.extend(f"{w} — 효과 「{k}」는 FX_OK에는 있지만 renderCut이 그리지 않음(화면에 아무것도 안 보임)" for w in fx_fail[k])
    fails = bad + fails

    n_lines = sum(len(sh['lines']) for _g, sh in shots if sh['ok'])
    print('== 6부 연출 초안 점검 ==')
    print('읽은 파일:', ', '.join(f.name for f in files))
    print(f'컷 묶음 {len(groups)}개 · 컷 {len(shots)}개 · 대사 {n_lines}줄')
    print(f'\n[결과] 실패 {len(fails)}건 · 다음 걸음에서 해결 {sum(len(v) for v in later.values())}곳 · 참고 {len(notes)}건')
    print(f'\n-- 실패 ({len(fails)}) --' if fails else '\n-- 실패 없음 --')
    for f in fails:
        print('  ' + f)
    print('\n-- 다음 걸음에서 해결(몬스터 그림이 아직 없음) --')
    for t in NEXT_STEP_ART:
        w = later.get(t, [])
        print(f"  m:{t} — {len(w)}곳" + (' : ' + ' / '.join(w[:6]) + (f' … 외 {len(w) - 6}곳' if len(w) > 6 else '') if w else ' (초안에서 안 씀)'))
    print('\n-- 효과: cutCheck의 FX_OK vs renderCut이 실제로 그리는 것 --')
    print('  FX_OK 안에 있는데 renderCut이 안 그리는 것:', ', '.join(sorted(x for x in fx_ok if x and x not in drawn)) or '없음')
    used = {}
    for _g, sh in shots:
        if sh['ok'] and sh['fx']:
            used[sh['fx']] = used.get(sh['fx'], 0) + 1
    print('  초안에서 쓴 효과:', ', '.join(f'{k}×{v}' for k, v in sorted(used.items())) or '없음')
    if notes:
        print(f'\n-- 참고: 말하는 사람 표시(노란 ▼)가 안 뜨는 줄 ({len(notes)}) — 말한 사람의 그림이 그 컷 등장인물에 없음 --')
        for w, who, v in notes:
            print(f'  {w} — 「{who}」 → {v}')
    plan = makoe_plan(groups)
    print(f'\n-- 우막쇠(makoe)를 변형으로 바꿀 컷 ({sum(1 for _g, _s, v in plan if v != "makoe")}곳) — 초안은 모두 makoe로 적혀 있음 --')
    by = {}
    for g, sh, v in plan:
        if v != 'makoe':
            by.setdefault((g['file'], g['where'], v), []).append(sh['idx'])
    for (f, w, v), idx in by.items():
        print(f"  {w} {span(idx)}컷 → {v}")
    if errors:
        print('\n게임 오류:', errors)
    return 1 if (fails or errors) else 0


def main():
    args = [Path(a) for a in sys.argv[1:]] or [DEFAULT_DIR]
    files = []
    for a in args:
        files += sorted(a.glob('0*.txt')) if a.is_dir() else [a]
    files = [f for f in files if f.exists()]
    if not files:
        raise SystemExit(__doc__)
    sys.exit(asyncio.run(run(files)))


if __name__ == '__main__':
    main()
