"""Inventory diagnostics stay out of the rows, including after selection and filtering."""
import os
from r402_bulk import FIXTURE, SETTLE, expect, setup, sync_playwright


WITH_ISSUES = """() => {
    const messages = [
        "Проверь pack_format и диапазон supported_formats в pack.mcmeta.",
        "В карточке Modrinth нет Minecraft 1.21.1.",
        "Ресурс-пак рассчитан на формат 9. Для Minecraft 1.21.1 нужен формат 34."
    ];
    for (const name of ['mods','visual','worlds']) {
        const read = mock[name];
        mock[name] = async (id, op) => {
            const result = await read(id, op);
            if (op.action === "datapackTarget") result.locked = op.world === "Island 1";
            if (!['list','installedWorlds','datapacks'].includes(op.action)) return result;
            const rows = result.items || result.worlds || result;
            Object.assign(rows[0], {issues:messages, warnings:messages, warning:messages[0],
                enabled:true, selected:true, format:"9–34", description:"Harbor pack"});
            if (name === 'visual') {
                result.warnings = messages;
                result.shaderMod = null;
            }
            if (op.action === 'installedWorlds') rows[1].locked = true;
            return result;
        };
    }
}"""


def check_notices(browser):
    page, errors = setup(browser, classic=True)
    q = page.locator

    def check(prefix, title):
        rows = q('#' + prefix + 'Rows')
        expect(rows.locator(':scope > *')).to_have_count(40)
        expect(rows.locator('strong').first).to_have_text(title)
        expect(rows.locator('.mod-issue,.visual-selected')).to_have_count(0)
        for text in ('pack_format', 'В карточке Modrinth', 'рассчитан на формат', '9–34'):
            expect(rows).not_to_contain_text(text)
        # A separator may belong to either neighbour. Verify every pair,
        # both before and after the selection background is applied.
        for selected in (False, True):
            if selected:
                q('#' + prefix + 'All').click()
                expect(rows.locator('.is-picked').first).to_be_visible()
            page.evaluate(SETTLE)
            assert rows.evaluate("""root => {
                const lines = Array.from(root.children, el => getComputedStyle(el));
                return lines.slice(1).every((next, i) =>
                    parseFloat(lines[i].borderBottomWidth) + parseFloat(next.borderTopWidth) > 0);
            }"""), (prefix, selected)
        print('PASS clean inventory and separators', title, flush=True)

    try:
        expect(q('#classicWelcome')).to_be_visible()
        page.evaluate(FIXTURE)
        page.evaluate(WITH_ISSUES)
        q('.addition-grid [data-kind=mods]').click()
        check('mod', 'Mod 0')
        q('#modFilter').fill('Mod 0')
        expect(q('#modRows > *')).to_have_count(1)
        expect(q('#modRows')).not_to_contain_text('В карточке Modrinth')
        expect(q('#modRows .mod-toggle')).to_be_enabled()

        q('#addonTabs [data-kind=shaderpacks]').click()
        check('visual', 'shader0')
        expect(q('#visualWarning')).to_be_empty()
        expect(q('#visualInfo button')).to_be_visible()
        q('#addonTabs [data-kind=resourcepacks]').click()
        check('visual', 'resource0')
        expect(q('#visualRows .mod-info p').first).to_have_text('Harbor pack')
        expect(q('#visualWarning')).to_be_empty()
        expect(q('#visualInfo')).to_be_hidden()

        q('#addonTabs [data-open-page=maps]').click()
        check('map', 'Island 0')
        q('#addonTabs [data-open-page=worlds]').click()
        q('#dataWorld').select_option(value='Island 0')
        check('data', 'Data 0.zip')
        expect(q('#dataWorldInfo')).to_be_hidden()
        q('#dataWorld').select_option(value='Island 1')
        expect(q('#dataWorldInfo')).to_contain_text('Мир открыт в другом процессе')
        expect(q('#dataAdd')).to_be_disabled()
        expect(q('#dataRows .mod-toggle').first).to_be_disabled()

        # Actual read failures must still be actionable.
        # Simulate external disk change. A warm read serves the frozen snapshot until invalidated.
        page.evaluate("window.dispatchEvent(new Event('blur'))")
        page.evaluate("""() => {
            const read = mock.mods;
            mock.mods = async (id, op) => {
                if (op.action !== 'list') return read(id, op);
                mock.mods = read;
                throw Error('Cannot read inventory');
            };
        }""")
        q('#addonTabs [data-kind=mods]').click()
        expect(q('#modEmpty')).to_contain_text('Cannot read inventory')
        q('#modRetry').click()
        expect(q('#modRows > *')).to_have_count(40)
        expect(q('#modRows')).not_to_contain_text('В карточке Modrinth')
        assert not errors, errors
        print('PASS descriptions, shader setup, world locks and read retry', flush=True)
    finally:
        page.close()


if __name__ == '__main__':
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as browser:
            check_notices(browser)
