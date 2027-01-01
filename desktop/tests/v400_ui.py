"""BlockHarbor 4.1.0 offline UI check. Run from source or pass desktop/ui as argument.
Optional --browser uses Playwright and the launcher tests/ui.py mock IPC.
"""
import argparse, json, os, re, sys
from pathlib import Path
from html.parser import HTMLParser

class CheckTags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.key = None
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.key = 'title' if tag == 'title' else values.get('id', values.get('class'))
    def handle_data(self, data):
        if self.key:
            self.fields[self.key] = data.strip()
        self.key = None

def read_labels(root, code):
    filename = 'languages-data.js' if code == 'ru' else 'locale-' + code + '.js'
    text = (root / filename).read_text(encoding='utf-8')
    assert 'Development' not in text, filename
    marker = 'return [' if code == 'ru' else '"labels": ['
    labels, _ = json.JSONDecoder().raw_decode('[' + text.split(marker)[1])
    assert len(labels) == 1298, filename
    return labels

def verify(root):
    tags = CheckTags()
    tags.feed((root/'index.html').read_text(encoding='utf-8'))
    assert tags.fields['title'] == tags.fields['window-name'] == 'BlockHarbor'
    assert tags.fields['appversion'] == '4.1.0'
    feed = (root/'transfers.js').read_text(encoding='utf-8')
    assert 'key:"4.1.0", version:"4.1.0"' in feed
    assert 'R74.5' not in feed and '3.1.0' not in feed
    labels = {code:read_labels(root,code) for code in ('ru','en','fr','de','es','pt-BR','ja','zh-Hans','pl','ar')}
    idx = labels['ru'].index(tags.fields['updateExplanation'])
    for pos in (-1,-2,-3,idx):
        assert len({x[pos] for x in labels.values()}) == len(labels)
        assert all(len(x[pos])>10 and 'GitHub' not in x[pos] for x in labels.values())
    assert 'стабильные обновления' in labels['ru'][idx] and 'подпись' in labels['ru'][idx]
    assert 'перезапустится сам' in labels['ru'][idx]
    assert all('BlockHarbor' in x[-3] for x in labels.values())
    assert all(feed.count(s)==1 for s in labels['ru'][-3:])
    print('PASS 4.1.0 HTML, version, localized news and automatic update description in 10 locales')
    return labels, idx

def browser_harness(src, labels, idx, path):
    os.environ['BH_UI_DIR']=str(path.resolve())
    sys.path.insert(0,str(src.resolve()))
    import ui
    with ui.sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as browser:
        p, errors = ui.setup(browser, classic=True)
        p.wait_for_function('() => !!model')
        assert p.title() == 'BlockHarbor'
        assert p.locator('.appversion').first.text_content() == '4.1.0'
        p.evaluate("localStorage.setItem('bh4:releases:cleared:4.0.7','1')")
        p.reload()
        p.wait_for_function('() => !!model')
        ui.expect(p.locator('#alerts span')).to_be_visible()
        p.locator('#alerts').click()
        ui.expect(p.locator('#notices article strong')).to_have_text(
            ['BlockHarbor 4.1.0'] + [f'BlockHarbor 4.0.{i}' for i in [8,6,5,4,3,2,1,0]])
        for lang,text in labels.items():
            p.evaluate('code => BlockHarborLanguage.set(code)',lang)
            ui.expect(p.locator('#notices article').first.locator('li')).to_have_text(text[-3:])
            ui.expect(p.locator('#updateExplanation')).to_have_text(text[idx])
        p.locator('#clearAlerts').click()
        p.reload()
        p.wait_for_function('() => !!model')
        ui.expect(p.locator('#alerts span')).to_be_hidden()
        assert p.evaluate("localStorage.getItem('bh4:releases:cleared:4.1.0')")=='1'
        assert not errors,errors
        print('PASS Chromium, version and release notes in 10 locales, dismiss and reopen')

if __name__ == '__main__':
    args=argparse.ArgumentParser()
    args.add_argument('ui',type=Path,nargs='?',default='desktop/ui')
    args.add_argument('--browser',type=Path,metavar='TESTS_DIR')
    args.add_argument('--bundle',type=Path)
    opt=args.parse_args()
    data, idx = verify(opt.ui)
    if opt.browser:
        browser_harness(opt.browser, data, idx, opt.bundle or opt.ui)
