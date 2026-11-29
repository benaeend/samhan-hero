"""6부 「땅에서 쓰는 그림 ②」 캡처(배포 아님): 새 몬스터 3·새 지도 4·새 소품 14·새벽 장닭·싸리말을 눈으로 확인하는 그림을 tools/out/에 저장한다.
사용: python3 tools/build.py && python3 tools/art_shots_part6b.py [출력폴더]
  1) 6d-monsters.png        — 손님·눈벌 늙은 범·무주: 보통/보스 × 서기·걷기 두 장씩(확대) + 비슷한 기존 몬스터(범·늑대·소머리·용사)와 크기·모양 비교
  2) 6d-map-<테마>.png      — 새 지도 4장(gwana 버들골 관아 앞뜰 · sanseong 독뫼산성 · jinbo 눈벌 진보 · yeodan 눈벌 여단): 지도 전체에 용사와 몬스터를 얹은 그림
  3) 6d-props.png           — 새 소품 14개 한 장(지도에서 쓰는 크기, 3배 확대)
  4) 6d-rooster.png         — 새벽 장닭(서기·걷기·꾸미기 머리 장식 자리) + 눈벌 큰 삽살개(`dog`에 `#8a7a6a` 색을 준 것)
  5) 6d-ssarimal.png        — 싸리말(서기·걷기, 용사가 앉은 모습)
  6) 6d-cut-<몬스터>.png    — 실제 연출(playCut)에서 `m:몬스터:색` 인물로 세운 화면(연출 길 확인: castSprite → mobSprite)
file:// 주소로 연다 — 로컬 웹서버(127.0.0.1)로 열면 온라인 서버(Supabase)가 켜지므로 쓰지 않는다.
"""
import asyncio, base64, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_game as tg
from playwright.async_api import async_playwright

ROOT = tg.ROOT
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else tg.OUT
OUT.mkdir(parents=True, exist_ok=True)
ONLY = {k for k in os.environ.get('ONLY', '').split(',') if k}   # 일부만 보고 싶을 때: ONLY=monsters,maps,props,pets,mount,cut
want = lambda k: not ONLY or k in ONLY

MONS = [['sonnim', '#c8a0a0'], ['beom', '#c8a050'], ['muju', '#7a7a84']]   # 연출 인물 열쇠(m:종류:색)와 같은 색
MAPS = ['gwana', 'sanseong', 'jinbo', 'yeodan']
PROPS = ['drywillow', 'geumjulgate', 'gwanawall', 'seonang', 'parapet', 'spearpile', 'gateleaf', 'brokenstele', 'goblinfire', 'beacon', 'snowpalisade', 'snowfir', 'altar', 'lamppost']
PROP_BG = {'drywillow': '#d4bc8c', 'geumjulgate': '#d4bc8c', 'gwanawall': '#d4bc8c', 'seonang': '#d4bc8c', 'parapet': '#5a5a5e', 'spearpile': '#5a5a5e', 'gateleaf': '#5a5a5e', 'brokenstele': '#5a5a5e',
           'goblinfire': '#3c3c42', 'beacon': '#dfe6ec', 'snowpalisade': '#dfe6ec', 'snowfir': '#dfe6ec', 'altar': '#e8e4ea', 'lamppost': '#e8e4ea'}
CUTS = {'sonnim': ('gogae', 'm:sonnim:#c8a0a0,hero'), 'beom': ('bonghwa', 'm:beom:#c8a050,hero'), 'muju': ('seongmun', 'm:muju:#7a7a84,hero')}

SHEET_MON = r"""
([mons]) => {
  const G = window.__game, Z = 6, refs = [['tiger', '#e08a2a'], ['tiger', '#eef0f2'], ['wolf', '#8a8a96'], ['oxhead', '#7a5a4a']];
  const cell = 230, rowH = 250, c = document.createElement('canvas'); c.width = Math.max(cell * 6 + 20, 8 * 150 + 20); c.height = rowH * mons.length + 30 + 180; const g = c.getContext('2d');
  g.fillStyle = '#10161f'; g.fillRect(0, 0, c.width, c.height); g.imageSmoothingEnabled = false;
  const put = (sp, x, y, z, base = 0) => { const w = sp.width / (sp.hd || 1) * z, h = sp.height / (sp.hd || 1) * z; g.drawImage(sp, x + (cell - 4 - w) / 2, y + rowH - 24 - h, w, h); };
  mons.forEach(([t, col], i) => {
    const y = i * rowH + 26; g.fillStyle = '#ffe9a8'; g.font = 'bold 16px sans-serif'; g.fillText(t + '  ' + col + '   (서기 · 걷기 · 보스 서기 · 보스 걷기 · 실제 크기 ×2.4 보통 · 보스 ×2.4)', 6, y - 8);
    [[0, 0], [1, 0], [0, 1], [1, 1]].forEach(([f, boss], k) => { g.fillStyle = k % 2 ? '#2b3a4e' : '#33445a'; g.fillRect(6 + k * cell, y, cell - 4, rowH - 6); put(G.mobSprite(t, col, f, !!boss), 6 + k * cell, y, Z); });
    g.fillStyle = '#243044'; g.fillRect(6 + 4 * cell, y, cell - 4, rowH - 6); put(G.mobSprite(t, col, 0, false), 6 + 4 * cell, y, 2.4);
    g.fillStyle = '#243044'; g.fillRect(6 + 5 * cell, y, cell - 4, rowH - 6); put(G.mobSprite(t, col, 0, true), 6 + 5 * cell, y, 2.4);
  });
  // 비교 줄: 기존 범(주황)·흰 범·늑대·소머리와 용사를 같은 배율(×2.4)로 나란히
  const y = mons.length * rowH + 40; g.fillStyle = '#ffe9a8'; g.font = 'bold 16px sans-serif'; g.fillText('비교(×2.4): 기존 범(주황) · 흰 범 · 늑대 · 소머리 · 용사(무사) · 새 범 · 새 손님 · 새 무주', 6, y - 8);
  const row = [...refs.map(([t, col]) => G.mobSprite(t, col, 0, false)), G.heroSprite('musa', 'right', 0), G.mobSprite('beom', '#c8a050', 0, false), G.mobSprite('sonnim', '#c8a0a0', 0, false), G.mobSprite('muju', '#7a7a84', 0, false)];
  const rh = 150; row.forEach((sp, k) => { const x = 6 + k * 150; g.fillStyle = k % 2 ? '#2b3a4e' : '#33445a'; g.fillRect(x, y, 146, rh); const w = sp.width / (sp.hd || 1) * 2.4, h = sp.height / (sp.hd || 1) * 2.4; g.drawImage(sp, x + (146 - w) / 2, y + rh - 14 - h, w, h); });
  return c.toDataURL();
}
"""

SHEET_PROPS = r"""
([names, bgs]) => {
  const G = window.__game, Z = 3, cw = 150, ch = 128, cols = 5, rows = Math.ceil(names.length / cols);
  const c = document.createElement('canvas'); c.width = cols * (cw * Z / 1.5 + 6); c.height = rows * (ch * Z / 1.5 + 30); const g = c.getContext('2d');
  g.fillStyle = '#10161f'; g.fillRect(0, 0, c.width, c.height);
  names.forEach((k, i) => {
    const w = cw * Z / 1.5, h = ch * Z / 1.5, x0 = (i % cols) * (w + 6), y0 = Math.floor(i / cols) * (h + 30) + 24;
    g.save(); g.translate(x0, y0); g.beginPath(); g.rect(0, 0, w, h); g.clip(); g.fillStyle = bgs[k] || '#888'; g.fillRect(0, 0, w, h);
    g.scale(Z / 1.5, Z / 1.5);
    const fn = G.PROPS[k]; if (fn) { try { fn(g, cw / 2, ch - 22); } catch (e) { g.fillStyle = '#f00'; g.fillText('오류 ' + e.message, 4, 20); } } else { g.fillStyle = '#f00'; g.fillText('없음', 4, 20); }
    g.restore();
    g.fillStyle = '#ffe9a8'; g.font = 'bold 18px sans-serif'; g.fillText(k, x0 + 2, y0 - 6);
  });
  return c.toDataURL();
}
"""

MAP_JS = r"""
([theme]) => {
  const G = window.__game, RS2 = 2;
  const m = G.buildIsoMap(0, 0, theme);
  const c = document.createElement('canvas'); c.width = m.width; c.height = m.height; const g = c.getContext('2d'); g.drawImage(m, 0, 0);
  const put = (sp, tx, ty, z = 1) => { const x = G.isoX(tx, ty) * RS2, y = G.isoY(tx, ty) * RS2, w = sp.width * z, h = sp.height * z; g.drawImage(sp, x - w / 2, y - h + 8 * RS2, w, h); };
  const hero = G.heroSprite('musa', 'right', 0), sc = 1.0;
  put(hero, 14, 12, sc);
  const list = {sanseong: [['muju', '#7a7a84', 20, 8, 2.2], ['sonnim', '#c8a0a0', 8, 10, 1]], gwana: [['sonnim', '#c8a0a0', 8, 10, 1], ['sonnim', '#c8a0a0', 21, 14, 1]], jinbo: [['beom', '#c8a050', 20, 9, 1.8], ['wolf', '#e8eef4', 7, 13, 1]], yeodan: [['sonnim', '#c8a0a0', 9, 9, 1], ['beom', '#c8a050', 22, 12, 1]]};
  for (const [t, col, tx, ty, z] of (list[theme] || [])) put(G.mobSprite(t, col, 0, z > 1.5), tx, ty, z > 1.5 ? 1.0 * z / 2 * 1.1 : 1);
  return c.toDataURL();
}
"""

SHEET_PET = r"""
() => {
  const G = window.__game, Z = 6;
  const mk = (k, f, col, acc) => { const [w, h, dr] = G.PET_HD[k], cn = document.createElement('canvas'); cn.width = w + 4; cn.height = h + 4; const gg = cn.getContext('2d'); gg.translate(2, 2); dr(gg, f, col); if (acc) G.drawPetAcc(gg, k, acc); return G.hdFinish(cn); };
  const items = [['rooster', 0, '#d8662a', null, '새벽 장닭 서기'], ['rooster', 1, '#d8662a', null, '새벽 장닭 걷기'], ['rooster', 0, '#f2ece0', null, '흰 닭빛'], ['rooster', 0, '#d8662a', 'crown', '머리 장식 crown'], ['rooster', 0, '#d8662a', 'flower', '머리 장식 flower'], ['rooster', 0, '#d8662a', 'gat', '머리 장식 gat'],
                 ['dog', 0, '#8a7a6a', null, '삽살개 #8a7a6a 서기'], ['dog', 1, '#8a7a6a', null, '삽살개 걷기'], ['dog', 0, '#e8e0d0', null, '(비교) 흰 개'], ['hawk', 0, '#8a6a3a', null, '(크기 비교) 매'], ['crane', 0, '#f4f0e8', null, '(크기 비교) 학'], ['magpie', 0, '#2a2a3a', null, '(크기 비교) 까치']];
  const cell = 200, cols = 6, rows = 2, c = document.createElement('canvas'); c.width = cols * cell; c.height = rows * 250; const g = c.getContext('2d');
  g.fillStyle = '#10161f'; g.fillRect(0, 0, c.width, c.height); g.imageSmoothingEnabled = false;
  items.forEach(([k, f, col, acc, label], i) => {
    const x = (i % cols) * cell, y = Math.floor(i / cols) * 250, sp = mk(k, f, col, acc), w = sp.width / 2 * Z * 0.9, h = sp.height / 2 * Z * 0.9;
    g.fillStyle = i % 2 ? '#2b3a4e' : '#33445a'; g.fillRect(x + 3, y + 26, cell - 6, 218); g.drawImage(sp, x + (cell - w) / 2, y + 232 - h, w, h);
    g.fillStyle = '#ffe9a8'; g.font = 'bold 15px sans-serif'; g.fillText(label, x + 6, y + 18);
  });
  // 실제 크기(×2.4) 한 줄을 오른쪽 아래에
  return c.toDataURL();
}
"""

SHEET_MOUNT = r"""
() => {
  const G = window.__game, Z = 7, cell = 520, c = document.createElement('canvas'); c.width = cell * 2 + 10; c.height = 420; const g = c.getContext('2d');
  g.fillStyle = '#10161f'; g.fillRect(0, 0, c.width, c.height); g.imageSmoothingEnabled = false;
  [0, 1].forEach(f => {
    const sp = G.mountSprite('ssarimal', f, false), w = sp.width / 2 * Z * 0.9, h = sp.height / 2 * Z * 0.9, x = f * (cell + 10);
    g.fillStyle = f ? '#2b3a4e' : '#33445a'; g.fillRect(x, 0, cell, 420); g.drawImage(sp, x + (cell - w) / 2, 60, w, h);
    // 용사(무사)를 안장 자리(탈것 그림 안 (33.5, 16)+2)에 앉혀 본다 — 게임이 그리는 방식과 같은 배율은 아니고 자리만 본다
    const hs = G.heroSprite('musa', 'left', 0), hw = hs.width / 2 * Z * 0.5, hh = hs.height / 2 * Z * 0.5, px = x + (cell - w) / 2 + (33.5 + 2) / sp.width * w * 1, py = 60 + (16 + 2) / sp.height * h * 1;
    g.drawImage(hs, px - hw / 2, py - hh + 18, hw, hh);
    g.fillStyle = '#ffe9a8'; g.font = 'bold 16px sans-serif'; g.fillText('싸리말 ' + (f ? '걷기' : '서기'), x + 8, 22);
  });
  // 비교: 기존 탈것 둘(백마·천리마)
  return c.toDataURL();
}
"""


def save(name, url):
    (OUT / name).write_bytes(base64.b64decode(url.split(',')[1])); print('저장', name)


async def main():
    errors = []
    async with async_playwright() as p:
        b = await tg.launch(p)
        pg = await b.new_page(viewport={'width': 390, 'height': 780}, device_scale_factor=1)
        tg.watch(pg, errors, '시트 ')
        await pg.goto((ROOT / 'index.html').as_uri() + '?simtest'); await pg.wait_for_timeout(1500)
        if want('monsters'): save('6d-monsters.png', await pg.evaluate(SHEET_MON, [MONS]))
        if want('maps'):
            for t in MAPS:
                save(f'6d-map-{t}.png', await pg.evaluate(MAP_JS, [t]))
        if want('props'): save('6d-props.png', await pg.evaluate(SHEET_PROPS, [PROPS, PROP_BG]))
        if want('pets'): save('6d-rooster.png', await pg.evaluate(SHEET_PET))
        if want('mount'): save('6d-ssarimal.png', await pg.evaluate(SHEET_MOUNT))
        await pg.close()
        # 연출 길: castSprite → mobSprite 가 세 몬스터를 그리는지, 실제 연출 화면에서
        ctx = await b.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2); wp = await ctx.new_page(); tg.watch(wp, errors, '게임 ')
        await tg.fresh(wp); await tg.signup(wp, 'cutshot', 'test-pass-123', '연출용', 'musa')
        for t, (bg, cs) in (CUTS.items() if want('cut') else []):
            ok = await wp.evaluate("([k]) => { const s = window.__game.castSprite(k, 0, 'right'); return !!(s && s.sp && s.sp.width > 8); }", [cs.split(',')[0]])
            print('연출 인물', cs.split(',')[0], '그려짐' if ok else '⚠ 못 그림')
            await wp.evaluate("([bg, cs]) => { const G = window.__game; G.quiet = false; G.playCut([[bg, cs, '', [['', '6부 그림 ② 확인용 줄입니다.'], ['나', '연출에서 이 모습이 그려지는지 봅니다.']]]], {}); }", [bg, cs])
            await wp.add_style_tag(content='.guide,.log,#qtrack{display:none !important}')
            await wp.wait_for_timeout(1600)
            await wp.screenshot(path=str(OUT / f'6d-cut-{t}.png')); print('저장 6d-cut-' + t)
            await wp.evaluate("() => { const G = window.__game; let g = 0; while (G.cut && g++ < 200) document.getElementById('cut').click(); G.quiet = true; }")
        await ctx.close(); await b.close()
    print('오류', errors if errors else '없음')
asyncio.run(main())
