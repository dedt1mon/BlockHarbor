"""No server calls. Regression for the 4.0.8 Villages Revamped history entry."""
import os
from r402_bulk import FIXTURE, setup, expect, sync_playwright


def check(browser):
    p, errors = setup(browser, classic=True)
    p.set_default_timeout(4500)
    q, ev = p.locator, p.evaluate
    expect(q('#classicWelcome')).to_be_visible()
    ev(FIXTURE.replace("Сборка ", "KingdomWars ").replace("1.21.1", "26.1.2").replace("fabric", "neoforge"))
    ev("""() => {
      const old = {id:'catalog_game',severity:'warning',title:'Версия игры не заявлена',
         message:'Villages Revamped · В карточке Modrinth нет Minecraft 26.1.2.',
         files:['villages-revamped-v2.8.jar'], advice:'Проверь список поддерживаемых версий выпуска.'};
      const tag = {...old,id:'catalog_loader',title:'Загрузчик не заявлен'};
      const mismatch = {...old,id:'game_version',severity:'error',title:'Несовместимая версия игры',
         message:'Мод явно требует Minecraft 1.20.1.'};
      const event = (id, findings) => ({id,created:Date.parse('2027-01-01T00:48:00+03:00'),game:'26.1.2',
         stage:'launch',loader:'neoforge',exitCode:null,findings});
      window.rows = [event('onlyTags',[old,tag]),event('mixed',[old,mismatch])];
      window.cleared = [];
      mock.diagnostics = async (_,op) => {
        if(op.action==='clear') {
          cleared = op.keys;
          rows = rows.filter(item=>!cleared.includes(item.id));
          return;
        }
        if (op.action!=='history') throw Error('Unexpected operation '+op.action);
        return rows;
      };
    }""")
    tile = q('.addition-grid [data-home-page=diagnostics]')
    tile.click()
    expect(q('#diagRecords')).to_contain_text('Несовместимая версия игры')
    count = tile.locator('small')
    print('Rendered groups', q('#diagRecords h3').all_text_contents(), 'count', count.text_content())
    expect(q('#diagRecords h3')).to_have_count(1, timeout=900)
    expect(count).to_have_text('1')
    q('#diagClear').click()
    expect(q('#diagRecords .empty')).to_be_attached()
    expect(count).to_have_text('0')
    assert ev('cleared') == ['mixed'], ev('cleared')
    assert not errors, errors
    p.close()
    print('PASS stale catalog tags ignored, confirmed conflict visible, clear sees displayed records only')


if __name__ == '__main__':
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as b:
        check(b)
