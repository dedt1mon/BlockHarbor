"""Use the published v3.0.1 discovery/validation functions with the two network reads stubbed."""
from pathlib import Path,PureWindowsPath
import ast,types,sys,re,hashlib,subprocess,json
# Usage: python tools/test_update_from_301.py /path/to/BlockHarbor-v3.0.1 /path/to/release
# Run only the audited functions from the pinned release. No network, no
# process launch and no modification of the installed launcher.
if len(sys.argv)!=3 or not __debug__:
    raise SystemExit("Require the v3.0.1 checkout and directory of release assets, without -O")
here=Path(sys.argv[1])/"launcher"
dist=Path(sys.argv[2])
hashes={'updates.py': '9eb3ca295e080aa4de9190ff7d01a8b4d388ea4b425f26c7aa14565f389ab9d8', 'update_helper.py': '0fc3238944ebadd07eac1b6613564731b43f56785a4c9659804ee9857517296d'}
def source(name):
    text=(here/name).read_text(encoding="utf-8")
    if hashlib.sha256(text.rstrip().encode()).hexdigest()!=hashes[name]:
        raise SystemExit("Source differs from v3.0.1: "+name)
    return text
def defs(file,names):
 p=here/file; src=ast.parse(source(file))
 for n in ast.walk(src):
  if isinstance(n,ast.FunctionDef) and n.name in names:
   code=ast.Module(body=[n],type_ignores=[])
   exec(compile(code,str(p),'exec'),globals())
 assert not names.difference(globals().keys())
scope=source('updates.py').splitlines()
exec('\n'.join(scope[33:37]+scope[38:42]))
_NETWORK_ERRORS=(ConnectionError,)
defs('updates.py',{'version_key','_compatibility','_asset','_release_asset','release_info','public_release','_validate_receipt','_parse_checksum','_json'})
defs('update_helper.py',{'_installer_command'})
v='4.0.4';tag='v'+v
files={p.name:{'name':p.name,'size':p.stat().st_size,'browser_download_url':WEB+'/releases/download/'+tag+'/'+p.name,'state':'uploaded','digest':'sha256:'+hashlib.sha256(p.read_bytes()).hexdigest()} for p in dist.iterdir() if p.is_file()}
release={'tag_name':tag,'name':'BlockHarbor '+v,'assets':list(files.values()),'draft':False}
manifest=dist/'BlockHarbor-update.json'
package='BlockHarbor-Setup-'+v+'.exe'
def _read_json(url,*,hosts,limit):
 assert url in [WEB+'/releases/latest/download/'+manifest.name,WEB+'/releases/download/'+tag+'/'+manifest.name]
 assert manifest.stat().st_size<=limit
 return json.loads(manifest.read_text())
server=types.SimpleNamespace(cache=dist)
def _checksum(url,filename):
 assert url.endswith('/v4.0.4/SHA256SUMS.txt')
 return _parse_checksum((dist/'SHA256SUMS.txt').read_bytes(),filename)
def test(receipt):
 assert _validate_receipt(server,receipt,require_file=True)['compatible']
 assert receipt['sha256']==hashlib.sha256((dist/package).read_bytes()).hexdigest()
 assert version_key(receipt['version'])>version_key('3.0.1')
 assert receipt['version']==v
test(release_info(release)); test(public_release());test(public_release(tag=tag))
files[package].pop('digest')
test(release_info(release))
files[package]['size']-=1
try: release_info(release)
except ValueError: pass
else: raise AssertionError('tampered size')
files[package]['size']+=1
files[package]['digest']='sha256:'+'1'*64
try: release_info(release)
except ValueError: pass
else: raise AssertionError('tampered digest')
target=PureWindowsPath(r'C:\Users\Игрок 1\AppData\Local\Programs\BlockHarbor\BlockHarbor.exe')
cmd=_installer_command(PureWindowsPath('C:/Downloads')/package,target,True)
assert cmd.endswith(' /S /AUTOUPDATE /D='+str(target.parent))
print('PASS 3.0.1 updater: REST, public stable, public tag, SHA256SUMS, cached file, invalid digest/size, /S /AUTOUPDATE /D= path with spaces')
