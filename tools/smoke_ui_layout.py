"""Render representative production UI controls in a real Chromium browser.

The fixture loads every production stylesheet in the index's cascade order.
Requires Playwright and an installed Chromium, as does the production UI matrix.
No server, account or mod download is required.
"""
import json
from pathlib import Path
import re
import shutil

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"

FIXTURE = r"""
<aside><div class="brand"><div>BlockHarbor</div></div><nav><button class="nav sel">Главная</button><button class="nav">Сборки</button></nav></aside>
<main>
  <div class="page-head"><div><h1>Настройки сборки с очень длинным названием</h1></div><div class="actions"><button class="btn">Каталог сборок</button><button class="btn main">Создать сборку</button></div></div>
  <div class="build-filter"><label class="search-field"><i>⌕</i><input class="field" id="buildSearch" aria-label="Поиск" placeholder="Найти сборку"></label><label class="inline-check"><input type="checkbox">Избранное</label></div>
  <div class="build-row active"><button class="build-pick"><span class="mini-icon">M</span><span class="build-name"><strong>Длинное_название_пользовательской_сборки</strong><small>Fabric</small></span><span class="meta">1.20.1</span></button><button class="btn build-favorite-toggle">★</button><button class="btn build-settings"><span>Настройки</span></button><button class="btn build-settings"><span>Выгрузить</span></button><button class="btn build-settings is-published"><span>Опубликовано</span></button></div>
  <div class="tabs"><button class="on">Моды</button><button>Ресурс-паки</button><button>Датапаки</button><button>Ошибки сборки</button></div>
  <section class="panel stack">
    <div class="field-group"><label>Название<input id="name" class="field" value="Моя сборка"></label><label>Загрузчик<select class="field" id="loader"><option>Fabric</option></select></label></div>
    <label>Память<input class="field" type="number" value="4096"></label>
    <div class="actions"><button id="primary" class="btn main">Сохранить</button><button class="btn danger">Удалить</button></div>
    <div class="care-content-head"><label class="care-search"><i>⌕</i><input class="field" type="search" id="careSearch" placeholder="Найти мод"></label></div>
    <div class="care-list"><div class="care-row"><input class="care-select" type="checkbox" checked><span class="installed-icon">M</span><button class="care-title"><strong>really-long-mod-file-name-1.20.1-fabric.jar</strong><span>Очень длинное описание</span></button><span class="care-version">1.2.3</span><label class="care-switch"><input type="checkbox" checked><span></span></label><span class="care-size">4 МБ</span></div></div>
    <div class="care-list"><div class="empty" id="empty">Пока нет установленных дополнений.</div></div>
    <div class="care-retention-fields"><label>Копий<input class="field" type="number" value="10"></label><label>Лимит, МБ<input class="field" type="number" value="256"></label><button class="btn">Сохранить</button></div>
    <div class="catalog-search"><input type="search" id="catalogSearch" class="field" aria-label="Поиск модов"><button class="btn">Поиск</button></div>
    <div class="catalog-choice" data-installed="false">
      <div class="catalog-result" data-project="example"><span></span><div class="catalog-copy"><strong>Мод</strong></div></div>
      <div class="catalog-row-actions">
        <div class="catalog-split">
          <button type="button" class="btn main" data-install-project="example">Установить</button>
          <button type="button" class="btn main" data-versions="example" aria-expanded="false">⌄</button>
        </div>
        <button type="button" class="btn catalog-mark" data-mark="example" aria-pressed="true">+</button>
      </div>
    </div>
  </section>
  <section class="panel">
    <div class="pack-search"><input class="field" id="packSearch" type="search"><button class="btn">Найти</button></div>
    <div class="pack-filters"><label>Версия<select class="field"><option>1.20.1</option></select></label><label>Категория<select class="field"><option>Приключения</option></select></label><label>Загрузчик<select class="field"><option>NeoForge</option></select></label><label>Сортировка<select class="field"><option>Релевантность</option></select></label></div>
    <div class="pack-grid"><article class="pack-card"><h4>Модпак</h4><p>Описание</p><div class="pack-card-footer"><span class="meta">BH-AB1234567890</span><button class="btn">Скачать</button></div></article></div>
    <div class="dialog-header-actions"><button id="communityPublishSubmit" class="btn main" type="submit" form="communityPublishForm">Опубликовать</button></div><form id="communityPublishForm" class="community-publish"><label>Имя<input class="field" value="Публикация"></label><div class="field-group"><label>Версия<input class="field" readonly value="1.20.1"></label><label>Загрузчик<input class="field" readonly value="Forge"></label></div></form>
  </section>
  <section class="panel updater-automatic"><label class="updater-auto-control"><span><strong>Автоматические обновления</strong><span>Проверка при запуске</span></span><input type="checkbox" checked></label><article class="transfer-row"><span class="transfer-icon">+</span><div class="transfer-info"><div class="transfer-title"><strong>очень-длинное-название-файла.jar</strong><span class="pill">Выполняется</span></div><progress value="50" max="100"></progress></div><div class="transfer-actions"><button class="btn">Отмена</button></div></article></section>
  <div class="gallery-grid"><figure class="gallery-card selected"><figcaption>Скриншот</figcaption></figure></div>
</main>
<dialog id="dialog">
  <div class="dialog-top">
    <h2 id="dialogTitle">Моды</h2>
    <div id="dialogHeaderActions" class="dialog-header-actions">
      <button type="button" class="btn main" data-install-selection aria-live="polite" aria-atomic="true">Установить выбранное (32)</button>
    </div>
    <button class="icon-button" id="dialogClose" aria-label="Закрыть">×</button>
  </div>
  <div id="dialogBody">
  <div class="compatibility-report"></div>
  <div class="dialog-actions"><button class="btn">Отмена</button><button class="btn main">Подтвердить установку</button></div>
  <ul class="care-warnings"></ul>
  <div class="actions"><button class="btn">Отмена</button><button class="btn">Всё равно продолжить</button></div>
  <button class="btn main" id="installMissingMods">Установить моды</button>
  </div>
</dialog>
<script>
window.addEventListener("load", async () => {
// Geometry reads flush layout; these assertions do not require a painted frame.
const errors = [];
const check = (value, message) => { if (!value) errors.push(message); };
const q = s => document.querySelector(s);
const css = (s, prop) => getComputedStyle(q(s))[prop];
const rect = s => q(s).getBoundingClientRect();
const equal = (a,b) => Math.abs(a-b) < 1;
const fields = ["#name", "#loader", "#buildSearch", "#careSearch", "#catalogSearch", "#packSearch"];
for (const selector of fields) {
  check(equal(rect(selector).height, 44), selector + " height " + rect(selector).height);
  check(css(selector,"borderRadius") === css("#name","borderRadius"), selector + " radius");
  check(css(selector,"borderTopWidth") === "1px", selector + " border");
  check(css(selector,"borderTopColor") === css("#name","borderTopColor"), selector + " border color");
}
check(equal(rect("#primary").height, 44), "primary button height");
check(equal(rect(".catalog-mark").height, rect(".catalog-mark").width), "catalog + button is square");
const install=rect("[data-install-project]"), versions=rect("[data-versions]"), mark=rect("[data-mark]");
check(equal(install.right, versions.left) && equal(install.height, versions.height), "catalog install split is disconnected");
check(mark.left >= versions.right && mark.right <= rect(".catalog-choice").right + 1, "catalog selection overlaps install or leaves row");
const before=rect("#name"); q("#name").focus({preventScroll:true});
// Reduced motion still gives CSS transitions a 0.01ms duration. getAnimations
// flushes the focus style change; wait for its actual completion, not a timer.
await Promise.all(q("#name").getAnimations().map(animation => animation.finished));
check(css("#name","outlineStyle")==="none", "duplicate outer input outline");
check(q("#name").matches(":focus"), "input focus selector inactive: documentFocus="+document.hasFocus());
check(css("#name","borderTopColor")!==css("#loader","borderTopColor"), "input focus not distinguishable: focused="+document.activeElement?.id+", input="+css("#name","borderTopColor")+", idle="+css("#loader","borderTopColor")+", hover="+q("#name").matches(":hover")+", focus="+q("#name").matches(":focus")+", documentFocus="+document.hasFocus()+", shadow="+css("#name","boxShadow"));
check(equal(before.width,rect("#name").width)&&equal(before.height,rect("#name").height),"field geometry changed on focus");
q("#name").blur();
check(css(".nav.sel","backgroundColor")===css(".tabs .on","backgroundColor"),"inconsistent selection fill");
check(css(".build-row.active","backgroundColor")===css(".gallery-card.selected","backgroundColor"),"inconsistent card selection");
check(css("#empty","borderTopWidth")==="0px","nested empty-state border");
const pane=q("main");
check(pane.scrollWidth<=pane.clientWidth+1, "horizontal overflow "+pane.scrollWidth+"/"+pane.clientWidth);
for(const selector of [".field-group",".care-list",".pack-grid",".dialog-header-actions",".updater-automatic"]) {
  const r=rect(selector), p=pane.getBoundingClientRect();
  check(r.left>=p.left-1 && r.right<=p.right+1, selector+" outside main");
}
check(q("#communityPublishSubmit").form === q("#communityPublishForm"), "publish header button lost its form");
const dialog = q("#dialog");
dialog.showModal();
for (const narrow of [false, true]) {
  dialog.style.width = narrow ? "320px" : "";
  await Promise.all(dialog.getAnimations().map(animation => animation.finished));
  const content = q("#dialogBody");
  if (content.scrollHeight <= content.clientHeight)
    check(content.clientWidth === content.offsetWidth, "unused scrollbar gap in dependency dialog");
  for (const row of dialog.querySelectorAll(".compatibility-report + .dialog-actions, .care-warnings + .actions")) {
    const [a,b] = Array.from(row.children, c => c.getBoundingClientRect()), r = row.getBoundingClientRect();
    check(equal(a.width,b.width) && equal(a.left,r.left) && equal(b.right,r.right), "dependency actions did not fill row");
    check(narrow ? b.top > a.bottom && equal(b.left,r.left) : b.left > a.right && equal(a.height,b.height),
          "dependency actions did not wrap or align");
  }
  const missing = q("#installMissingMods"), s = getComputedStyle(content);
  check(equal(missing.offsetWidth, content.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight)),
        "incomplete dependency button width: " + missing.textContent);
  // Multi-install now belongs to the header. Retry uses the single install
  // action in the catalog row, checked above, including the version picker.
  const batch = q("#dialogHeaderActions [data-install-selection]"), action = batch.getBoundingClientRect();
  const header = q(".dialog-top"), close = rect("#dialogClose");
  check(action.width > 0 && action.left >= rect("#dialogTitle").right && action.right < close.left,
        "batch action must fit between the title and close");
  check(close.right <= dialog.getBoundingClientRect().right && header.scrollWidth <= header.clientWidth + 1,
        "batch header is clipped");
  check(batch.scrollWidth <= batch.clientWidth + 1 && batch.scrollHeight <= batch.clientHeight + 1,
        "batch button text is clipped");
}
dialog.close();
document.body.dataset.layoutResult=errors.length ? "FAIL" : "PASS";
document.body.dataset.layoutErrors=errors.join("; ");
}, {once:true});
</script>
"""


def production_styles():
    """Load the exact stylesheet cascade used by the application."""
    index = (UI / "index.html").read_text(encoding="utf-8")
    names = re.findall(r'<link rel="stylesheet" href="/([^"]+)"', index)
    assert len(names) >= 5
    return "\n".join((UI / name).read_text(encoding="utf-8") for name in names)


def main():
    from playwright.sync_api import sync_playwright

    browser_path = next((p for name in ("google-chrome", "chromium", "chromium-browser") if (p := shutil.which(name))), None)
    if not browser_path:
        raise RuntimeError("Chromium is required for the layout smoke test")
    css = production_styles()
    html = '<!doctype html><html lang="ru"><meta charset="utf-8"><style>' + css + '</style><body class="reduced-motion">' + FIXTURE + '</body></html>'
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=browser_path, headless=True,
                                        args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            for width, height in ((1440, 900), (900, 700), (520, 760)):
                context = browser.new_context(viewport={"width": width, "height": height},
                                              device_scale_factor=1, color_scheme="dark", reduced_motion="reduce")
                page = context.new_page()
                errors = []
                observed = None
                page.on("pageerror", lambda error: errors.append(str(error)))
                try:
                    page.bring_to_front()
                    page.set_content(html, wait_until="load", timeout=30000)
                    observed = page.evaluate("[innerWidth, innerHeight, devicePixelRatio]")
                    assert observed == [width, height, 1], f"Unexpected layout viewport: {observed}"
                    # Await the assertion result under the browser's real clock;
                    # a virtual-time DOM dump can finish before focus styles settle.
                    page.wait_for_function("['PASS', 'FAIL'].includes(document.body.dataset.layoutResult)",
                                           polling=50, timeout=10000)
                    assert not errors, "Browser script errors: " + "; ".join(errors)
                    body = page.locator("body")
                    assert body.get_attribute("data-layout-result") == "PASS", f"Layout {width}x{height}: " + (body.get_attribute("data-layout-errors") or "no browser result")
                    print(f"PASS: Chromium layout {width}x{height}, controls, focus, selection, responsive widths")
                except Exception as error:
                    evidence = ROOT / "artifacts" / "ui-audit"
                    evidence.mkdir(parents=True, exist_ok=True)
                    stem = f"controls-layout-{width}x{height}"
                    try:
                        (evidence / (stem + "-diagnostics.json")).write_text(json.dumps({"error": str(error), "javascript": errors, "viewport": observed}, ensure_ascii=False, indent=2), encoding="utf-8")
                        (evidence / (stem + ".html")).write_text(page.content(), encoding="utf-8")
                        page.screenshot(path=str(evidence / (stem + ".png")))
                    except Exception as capture_error:
                        print(f"Could not save layout diagnostics: {capture_error}")
                    raise
                finally:
                    context.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
