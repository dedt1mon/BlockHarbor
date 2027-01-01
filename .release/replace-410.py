"""Replace only the installer and its dependent assets. Keep the 4.x update immutable."""
import hashlib, json, os, shutil, subprocess, tempfile, time
from pathlib import Path
assert __debug__ and os.environ['GITHUB_REPOSITORY']=='dedt1mon/BlockHarbor'
BRANCH='release/v4.1.0-installer'
COMMIT=os.environ['GITHUB_SHA']
assert os.environ['GITHUB_REF']=='refs/heads/'+BRANCH
ID=506856005
REPO='repos/dedt1mon/BlockHarbor/'
REL='releases/'+str(ID)
DIST=Path(os.environ['RUNNER_TEMP'])/'dist410'
OLD=json.loads(Path('.release/previous-410.json').read_text())
META=json.loads(Path('.release/v4.1.0.json').read_text())
SETUP='BlockHarbor-Setup-4.1.0.exe'
CHANGE=('BlockHarbor-4.1.0-Source.zip',SETUP,'SHA256SUMS.txt','BlockHarbor-update.json')
FIXED={'BlockHarbor-4.1.0-Win64.zip','BlockHarbor-4.1.0.bhupdate'}
assert set(OLD)==set(CHANGE)|FIXED==set(p.name for p in DIST.iterdir())
for name in OLD:
    p=DIST/name
    assert p.is_file() and not p.is_symlink()
    actual=hashlib.sha256(p.read_bytes()).hexdigest()
    if name=='SHA256SUMS.txt':
        META[name]={'sha256':actual,'size':p.stat().st_size}
    assert META[name]['sha256']==actual and META[name]['size']==p.stat().st_size
    assert (OLD[name]['sha256']==actual)==(name in FIXED)
assert json.loads((DIST/'BlockHarbor-update.json').read_bytes())['package']['sha256']==OLD['BlockHarbor-4.1.0.bhupdate']['sha256']
def api(path,method='GET',fields=None):
    cmd=['gh','api','-X',method,REPO+path]
    if fields: cmd+=['--input','-']
    for i in range(4):
        proc=subprocess.run(cmd,input=json.dumps(fields).encode() if fields else None,stdout=subprocess.PIPE,timeout=80)
        if not proc.returncode:
            return json.loads(proc.stdout) if proc.stdout else None
        if i==3 or method!='GET': proc.check_returncode()
        time.sleep(2**i)
def assert_head():
    assert api('git/ref/heads/'+BRANCH)['object']['sha']==COMMIT
    assert api('git/ref/tags/v4.1.0')['object']['sha']=='40894e951ae10bb23fa3e9596281226c1460c4e2'
    release=api('releases/latest')
    assert release['id']==ID and release['tag_name']=='v4.1.0' and not release['draft'] and not release['prerelease'] and not release.get('immutable')
    return release
def all_assets():
    return {e['name']:e for e in api(REL+'/assets?per_page=100')}
def verify(row,spec):
    assert row['state']=='uploaded' and row['size']==spec['size']
    assert row['digest']=='sha256:'+spec['sha256']
    if 'id' in spec: assert row['id']==spec['id']
def rename(identity,name):
    obj=api('releases/assets/'+str(identity),'PATCH',{'name':name})
    assert obj['name']==name and obj['id']==identity
def delete(identity):
    api('releases/assets/'+str(identity),'DELETE')
release=assert_head()
initial=all_assets()
assert set(initial)==set(OLD)
for name,row in initial.items():verify(row,OLD[name])
notes=Path('docs/releases/v4.1.0.md').read_text().strip()
assert '3.0.1' in notes and META[SETUP]['sha256'] in notes
notes+='\n\n[Исходный код с исправлением установщика](https://github.com/dedt1mon/BlockHarbor/tree/'+COMMIT+')'
suffix='-'+COMMIT[:12]+'.part'
incoming={k:'staging-'+str(i)+suffix for i,k in enumerate(CHANGE)}
saved={k:'previous-'+str(i)+suffix for i,k in enumerate(CHANGE)}
new={}
try:
    with tempfile.TemporaryDirectory() as d:
        files=[]
        for name in CHANGE:
            dst=Path(d)/incoming[name]
            shutil.copyfile(DIST/name,dst)
            files.append(str(dst))
        subprocess.run(['gh','release','upload','v4.1.0',*files],check=True,timeout=360)
    assets=all_assets()
    assert set(assets)==set(OLD)|set(incoming.values())
    for name in OLD: verify(assets[name],OLD[name])
    for name in CHANGE:
        row=assets[incoming[name]]
        verify(row,META[name])
        new[name]=row['id']
    assert assert_head()['body']==release['body']
    for name in CHANGE:
        rename(OLD[name]['id'],saved[name])
        rename(new[name],name)
    current=all_assets()
    for name in OLD:
        verify(current[name],META[name])
        if name in new:
            assert current[name]['id']==new[name]
            verify(current[saved[name]],OLD[name])
        else: verify(current[name],OLD[name])
    updated=api(REL,'PATCH',{'body':notes})
    assert updated['id']==ID and updated['body'].strip()==notes
except BaseException:
    print('Restoring previous release assets',flush=True)
    byid={r['id']:r for r in all_assets().values()}
    for name in reversed(CHANGE):
        if name in new and byid[new[name]]['name']==name:
            rename(new[name],incoming[name])
        if byid[OLD[name]['id']]['name']==saved[name]:
            rename(OLD[name]['id'],name)
    restored=all_assets()
    for name in OLD:verify(restored[name],OLD[name])
    if api(REL)['body']==notes:
        api(REL,'PATCH',{'body':release['body']})
    for name,tempname in incoming.items():
        if tempname in restored and restored[tempname]['id'] not in {v['id'] for v in OLD.values()}:
            delete(restored[tempname]['id'])
    raise
for name in CHANGE:
    verify(current[saved[name]],OLD[name])
    delete(OLD[name]['id'])
final=all_assets()
assert set(final)==set(OLD)
for name in OLD:
    verify(final[name],META[name])
    if name in FIXED: verify(final[name],OLD[name])
print('PASS corrected installer, matching feed, checksums and sources. Original 4.x update and portable ZIP unchanged.')

