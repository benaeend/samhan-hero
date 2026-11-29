"""6부 연출용 그림 캡처(배포 아님): 새 배경 9(+해 드는 여단 1)·새 인물 8(+우막쇠 변형 3)을 눈으로 확인하는 그림을 tools/out/에 저장한다.
사용: python3 tools/build.py && python3 tools/cut_shots_part6.py [출력폴더]
  1) 6a_인물_시트.png   — 인물마다 서기·걷기 두 프레임(확대) + 실제 연출 크기 비교
  2) 6b_배경_시트.png   — 배경 10장을 한 장에
  3) 6c-<배경>.png      — 실제 게임 연출 화면(playCut)에서 배경마다 인물과 함께 찍은 스크린샷
"""
import asyncio, base64, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_game as tg
from playwright.async_api import async_playwright

ROOT = tg.ROOT
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else tg.OUT
OUT.mkdir(parents=True, exist_ok=True)

PEOPLE = ['makoe', 'makoe_band', 'makoe_open', 'makoe_axe', 'makoe_band_axe', 'makoe_open_axe', 'eopdong', 'eopdong_a', 'baekcho', 'boknam', 'yungam', 'seolmae', 'deokdol']
BGS = ['gogae', 'jumak', 'jumak_n', 'gwanamun', 'seongmun', 'seongbyeok', 'bonghwa', 'gunjeok', 'yeodan', 'yeodan_sun']
# 실제 연출에서 배경마다 함께 세울 인물(대본에서 그 배경을 쓰는 조합을 따름)
SCENES = {'gogae': 'makoe,hero', 'jumak': 'baekcho,boknam,hero', 'jumak_n': 'makoe_band,hero,kkachi', 'gwanamun': 'yungam,baekcho,hero', 'seongmun': 'seolmae,makoe_band,hero',
          'seongbyeok': 'seolmae,hero,kkachi', 'bonghwa': 'deokdol,hero', 'gunjeok': 'hero', 'yeodan': 'eopdong,hero', 'yeodan_sun': 'eopdong_a,makoe_open,hero'}

SHEET_PEOPLE = r"""
([names]) => {
  const G = window.__game, Z = 6, S = 64 * Z;
  const cols = names.length, c = document.createElement('canvas'); c.width = cols * S; c.height = S * 2 + 190; const g = c.getContext('2d');
  g.fillStyle = '#10161f'; g.fillRect(0, 0, c.width, c.height); g.imageSmoothingEnabled = false;
  names.forEach((k, i) => {
    for (const [r, f] of [[0, 0], [1, 1]]){
      g.fillStyle = r ? '#2b3a4e' : '#33445a'; g.fillRect(i * S, r * S, S - 2, S);
      const s = G.castSprite(k, f, 'right'); g.drawImage(s.sp, i * S, r * S, S, S);
      g.fillStyle = '#ff3b6b'; g.fillRect(i * S + 32 * Z - 2, r * S + 60 * Z - 2, 4, 4);
    }
    g.fillStyle = '#ffe9a8'; g.font = 'bold 22px sans-serif'; g.fillText(k, i * S + 8, S * 2 + 24);
    // 실제 연출 크기(장면 높이에 맞춰 키운 값): sc 배, 4배 확대해 같은 판에서 비교
    const s = G.castSprite(k, 0, 'right'), w = s.sp.width / (s.sp.hd || 1) * s.sc * 2.4, h = s.sp.height / (s.sp.hd || 1) * s.sc * 2.4;
    g.fillStyle = '#243044'; g.fillRect(i * S, S * 2 + 40, S - 2, 150); g.drawImage(s.sp, i * S + (S - w) / 2, S * 2 + 190 - h, w, h);
  });
  return c.toDataURL();
}
"""

SHEET_BG = r"""
([names]) => {
  const G = window.__game, Z = 2, w = 240 * Z, h = 160 * Z, cols = 2, rows = Math.ceil(names.length / cols);
  const c = document.createElement('canvas'); c.width = cols * (w + 8); c.height = rows * (h + 30); const g = c.getContext('2d');
  g.fillStyle = '#10161f'; g.fillRect(0, 0, c.width, c.height); g.imageSmoothingEnabled = false;
  names.forEach((k, i) => { const x = (i % cols) * (w + 8), y = Math.floor(i / cols) * (h + 30) + 22; g.drawImage(G.cutBg(k), x, y, w, h); g.fillStyle = '#ffe9a8'; g.font = 'bold 16px sans-serif'; g.fillText(k, x + 2, y - 5); });
  return c.toDataURL();
}
"""

async def main():
    errors = []
    async with async_playwright() as p:
        b = await tg.launch(p)
        pg = await b.new_page(viewport={'width': 390, 'height': 780}, device_scale_factor=1)
        tg.watch(pg, errors, '시트 ')
        await pg.goto((ROOT / 'index.html').as_uri() + '?simtest'); await pg.wait_for_timeout(1500)
        for name, js, arg in (('6a_인물_시트', SHEET_PEOPLE, PEOPLE), ('6b_배경_시트', SHEET_BG, BGS)):
            u = await pg.evaluate(js, [arg]); (OUT / f'{name}.png').write_bytes(base64.b64decode(u.split(',')[1])); print('저장', name)
        await pg.close()
        # 실제 게임 연출 화면
        # file:// 주소로 연다 — 로컬 웹서버(127.0.0.1)로 열면 온라인 서버(Supabase)가 켜지므로 쓰지 않는다
        ctx = await b.new_context(viewport={'width': 844, 'height': 390}, device_scale_factor=2); wp = await ctx.new_page(); tg.watch(wp, errors, '게임 ')
        await tg.fresh(wp); await tg.signup(wp, 'cutshot', 'test-pass-123', '연출용', 'musa')
        for bg, cs in SCENES.items():
            await wp.evaluate("([bg, cs]) => { const G = window.__game; G.quiet = false; G.playCut([[bg, cs, '', [['', '6부 연출 그림 확인용 줄입니다.'], ['나', '배경과 인물이 어울리는지 눈으로 봅니다.']]]], {}); }", [bg, cs])
            await wp.add_style_tag(content='.guide,.log,#qtrack{display:none !important}')   # 길잡이 줄·기록 줄이 인물을 가리지 않게 확인용으로만 숨김
            await wp.wait_for_timeout(1600)
            await wp.screenshot(path=str(OUT / f'6c-{bg}.png')); print('저장 6c-' + bg)
            await wp.evaluate("() => { const G = window.__game; let g = 0; while (G.cut && g++ < 200) document.getElementById('cut').click(); G.quiet = true; }")
        await ctx.close(); await b.close()
    print('오류', errors if errors else '없음')
asyncio.run(main())
