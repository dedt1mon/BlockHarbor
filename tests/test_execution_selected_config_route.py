"""Selected seed copies and exact delegated-provider manifest identities."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import execution_selected_config_route as route
from launcher import execution_config_route as common, execution_mod_route as mods
from launcher import execution_neoforge as neo, run_manifest, sessions


def row(path,data,kind='config'):
    return {'path':path,'kind':kind,'size':len(data),'sha256':hashlib.sha256(data).hexdigest(),'sha512':hashlib.sha512(data).hexdigest()}


class SelectedRouteTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve();self.lease=self.root/'lease';self.inputs=self.lease/'inputs';self.inputs.mkdir(parents=True)
        self.instance=self.root/'instance';(self.instance/'config').mkdir(parents=True)
        self.raw=b'value = 12\n# explicitly selected private content\n';self.selected=row('config/owned.toml',self.raw)
        self.manifest={'runtime':dict(neo.RUNTIME),'files':[self.selected]}
        self.capability=SimpleNamespace(manifest=self.manifest,run_id='a'*32,profile_id='b'*32,slot=127,
            snapshot_id=hashlib.sha256(run_manifest._canonical(self.manifest)).hexdigest(),instance=self.instance,
            check_unchanged=lambda:None,_root=self.root)
        self.rows=[route._inventory('j/0000/loader-4.0.45.jar',mods.LOADER,'library',b'loader'),
                   route._inventory('j/0001/securejarhandler-3.0.8.jar',route.SECURE,'library',b'secure'),
                   route._inventory('l/neoforge.jar',common.CONSUMER,'library',b'consumer'),
                   route._inventory('m/owned.jar','mods/owned.jar','mod',b'mod'),
                   route._inventory('a/world-observer.jar','bundled/execution/blockharbor-world-observer.jar','world-observer',b'world')]
        self.enterContext(patch.object(mods,'LOADER_SHA256',hashlib.sha256(b'loader').hexdigest()))
        self.enterContext(patch.object(route,'SECURE_SHA',hashlib.sha256(b'secure').hexdigest()))
        self.enterContext(patch.object(common,'_consumer',return_value=self.rows[2]))
        self.enterContext(patch.object(common,'_owned_agent',return_value=(b'owned-agent','bundled/execution/blockharbor-config-route.jar')))
        self.enterContext(patch.object(mods,'native_root',side_effect=lambda path:path))
        def copied(root,selected,destination):destination.write_bytes(self.raw)
        self.enterContext(patch.object(run_manifest,'copy_verified_object',side_effect=copied))
        for entry in self.rows:
            path=self.inputs/entry['path'];path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes({'loader':b'loader','secure':b'secure'}.get('',b''))
        self.command=('java','main')

    def plan(self,**kwargs):return route.plan(self.capability,self.inputs,self.command,self.rows,**kwargs)

    def test_independent_mutable_copy_and_manifest_descriptor_binding(self):
        plan=self.plan();rows=plan.copy();plan.verify()
        seed=self.inputs/'qs/0000.toml';working=self.lease/route.WORK/'0000.toml'
        self.assertEqual(seed.read_bytes(),self.raw);self.assertEqual(working.read_bytes(),self.raw);self.assertFalse(os.path.samefile(seed,working))
        self.assertEqual(plan.manifest['descriptorSha256'],hashlib.sha256((self.inputs/route.CONFIG).read_bytes()).hexdigest())
        self.assertEqual(rows[-1]['kind'],'selected-config-seed');self.assertEqual(plan.file_count,3)
        self.assertIn('selected64/1:',plan.command[1]);self.assertEqual(len(plan.manifest['origins']),2)
        self.assertNotIn('private content',json.dumps(plan.manifest));route.validate_info(plan.manifest)

    def test_existing_common_agent_gets_only_companion_property(self):
        self.rows.append(route._inventory(common.AGENT,'owned','config-adapter',b'owned-agent'))
        agent='-javaagent:'+str(self.inputs/common.AGENT)+'='+mods.OPTIONS_PREFIX+route._encoded(self.inputs/common.CONFIG)
        self.command=('java','-javaagent:world.jar=owned',agent,'main')
        plan=self.plan(common_active=True);self.assertIsNone(plan.agent);self.assertEqual(plan.command[1],agent);self.assertTrue(plan.command[2].startswith(route.PROPERTY));self.assertEqual(plan.command.count(agent),1)
        self.assertEqual(plan.file_count,2)

    def test_empty_selection_installs_registry_inventory(self):
        self.manifest['files']=[];plan=self.plan();self.assertEqual(plan.info['entries'],[])
        self.assertIsNotNone(plan);plan.copy();plan.verify()

    def test_initial_working_change_is_refused_before_handoff(self):
        plan=self.plan();plan.copy();(self.lease/route.WORK/'0000.toml').write_bytes(b'value = 13\n')
        with self.assertRaises(ValueError):plan.verify()

    def test_initial_hardlink_cannot_replace_independent_work_copy(self):
        plan=self.plan();plan.copy();working=self.lease/route.WORK/'0000.toml';working.unlink();os.link(self.inputs/'qs/0000.toml',working)
        with self.assertRaises(ValueError):plan.verify()

    def test_unsupported_format_retained_but_not_admitted_as_supported(self):
        self.selected.update(path='config/owned.json');plan=self.plan();self.assertFalse(plan.info['entries'][0]['supported'])
        route.validate_info(plan.manifest)

    def test_foreign_command_property_and_missing_common_agent_refused(self):
        self.command=('java',route.PROPERTY+'untrusted','main')
        with self.assertRaises(ValueError):self.plan()
        self.command=('java','main')
        with self.assertRaises(ValueError):self.plan(common_active=True)

    def test_wrong_runtime_or_missing_pinned_authority_cannot_plan(self):
        self.capability.manifest['runtime']={**neo.RUNTIME,'minecraft':'1.21.2'};self.assertIsNone(self.plan())
        self.capability.manifest['runtime']=dict(neo.RUNTIME);self.rows[0]['sha256']='f'*64;self.assertIsNone(self.plan())

    def test_descriptor_schema_bounds_paths_and_boolean_types(self):
        info=self.plan().manifest
        for key,value in (('slot',True),('slot',sessions.MAX_RUNS),('nonce','a'*32),('receipt','elsewhere'),('agent','foreign.jar'),('registryLimit',513)):
            bad=copy.deepcopy(info);bad[key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):route.validate_info(bad)
        for key,value in (('working','../foreign'),('seed','q/foreign'),('path','saves/world/serverconfig/private.toml'),('supported',False),('index',True)):
            bad=copy.deepcopy(info);bad['entries'][0][key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):route.validate_info(bad)

    def test_paxi_delegation_requires_exact_manifest_and_retained_row(self):
        from launcher import execution_datapack_route as packs
        selected=row('config/paxi/datapacks/owned.zip',b'owned-pack')
        manifest={'files':[selected]};snapshot=hashlib.sha256(run_manifest._canonical(manifest)).hexdigest()
        retained={**selected,'path':'d/owned.zip','sourcePath':selected['path'],'kind':'selected-paxi-zip'}
        config={'policy':packs.POLICY,'snapshotId':snapshot,'files':['d/owned.zip']}
        found,delegated=route._selection(manifest,[retained],config)
        self.assertEqual(found,[]);self.assertEqual(delegated[0]['path'],selected['path'])
        found,delegated=route._selection(manifest,[{**retained,'sha256':'f'*64}],config)
        self.assertEqual(found,[selected]);self.assertEqual(delegated,[])
        with self.assertRaises(ValueError):route._selection(manifest,[retained],{**config,'snapshotId':'f'*64})

if __name__=='__main__':unittest.main()
