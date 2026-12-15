"""Selected working recovery keeps raw changes private and never writes authors."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import execution_config_output as common
from launcher import execution_selected_config_output as output
from launcher import execution_selected_config_route as route
from launcher import execution_lifecycle as execution
from launcher import execution_revision, game_runs, sessions


class SelectedOutputTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve();self.profile='a'*32
        self.instance=self.root/'instances'/self.profile;(self.instance/'config').mkdir(parents=True)
        self.source=self.instance/'config/owned.toml';self.source.write_bytes(b'value = 7\n# private author note\n')
        self.owner=sessions.process_identity(os.getpid());self.identity={'pid':4294000000,'birth':'123456789'}
        self.child=SimpleNamespace(pid=self.identity['pid'],identity=self.identity,poll=Mock(return_value=None))

    def prepare(self):
        self.child.poll.return_value=None
        lease=execution.begin(self.root,profile_id=self.profile,run_id=secrets.token_hex(16),slot=0,session='b'*24,owner=self.owner)
        directory=lease.directory;inputs=directory/'inputs';(inputs/'a').mkdir(parents=True);(inputs/'qs').mkdir();(directory/route.WORK).mkdir()
        seed=self.source.read_bytes();entry={'index':0,'path':'config/owned.toml','size':len(seed),'sha256':hashlib.sha256(seed).hexdigest(),
            'seed':'qs/0000.toml','working':route.WORK+'/0000.toml','supported':True}
        (inputs/entry['seed']).write_bytes(seed);working=directory/entry['working'];working.write_bytes(seed)
        info={'instanceIdentity':[self.instance.stat().st_dev,self.instance.stat().st_ino],'format':route.FORMAT,'policy':route.POLICY,'runId':lease.run_id if hasattr(lease,'run_id') else execution._read(directory)['runId'],
              'profileId':self.profile,'slot':0,'snapshotId':'c'*64,'nonce':'d'*64,'agent':'a/config-route.jar','configuration':route.CONFIG,
              'receipt':route.RECEIPT,'loader':'j/0000/loader-4.0.45.jar','consumer':'l/neoforge.jar','consumerSha256':'e'*64,
              'secure':'j/0001/securejarhandler-3.0.8.jar','worldAgent':None,'worldAgentSha256':None,
              'origins':[{'path':'l/neoforge.jar','sha256':'e'*64}],'entries':[entry],'registryLimit':512,'delegated':[]}
        raw=route.descriptor(directory,info,self.instance);(inputs/route.CONFIG).write_bytes(raw);info['descriptorSha256']=hashlib.sha256(raw).hexdigest()
        manifest={'format':execution_revision.FORMAT,'files':[
            route._inventory(entry['seed'],entry['path'],'selected-config-seed',seed),
            route._inventory(route.CONFIG,'generated/selected-configs.conf','selected-config-route-config',raw)],
            'selectedConfigurationInputs':info}
        data=execution_revision._canonical(manifest);(directory/execution_revision.MANIFEST).write_bytes(data)
        revision=SimpleNamespace(directory=directory,revision_id=hashlib.sha256(data).hexdigest(),manifest=manifest,mod_inputs=True,config_inputs=False)
        lease.arm_suspended(revision,runtime_image=True,mod_inputs=True)
        lease.bind_suspended(self.child)
        self.child.poll.return_value=0;self.assertTrue(lease.attach(self.child))
        return lease,execution._read(directory),working

    def backup(self,lease):return self.instance/game_runs.BACKUPS/(output.BACKUP_PREFIX+hashlib.sha256(lease.directory.name.encode()).hexdigest()[:32])

    def test_unchanged_retires_without_creating_result(self):
        lease,row,working=self.prepare();self.assertTrue(output.finalize(lease.directory,row))
        self.assertEqual(output.outcome(lease.directory,row),{'profile':self.profile,'status':'unchanged','kind':'selected-config','count':0})
        self.assertFalse(self.backup(lease).exists());self.assertEqual(working.read_bytes(),self.source.read_bytes())

    def test_changed_raw_saved_before_cleanup_without_acceptance_receipt(self):
        lease,row,working=self.prepare();initial=self.source.read_bytes();changed=b'value = 22\n# private generated comment\n'
        working.write_bytes(changed);self.assertFalse((lease.directory/route.RECEIPT).exists())
        self.assertTrue(output.finalize(lease.directory,row));self.assertEqual(self.source.read_bytes(),initial)
        self.assertEqual((self.backup(lease)/'0000.toml').read_bytes(),changed)
        self.assertEqual(output.outcome(lease.directory,row)['status'],'retained')
        self.assertTrue(output.finalize(lease.directory,row))
        record=json.loads((self.backup(lease)/output.RESULT).read_text());self.assertEqual(record['files'][0]['selectedPath'],'config/owned.toml')
        self.assertNotIn('private generated',json.dumps(record))

    def test_original_concurrent_change_never_blocks_or_overwrites_recovery(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n');self.source.write_bytes(b'value = 33\n')
        self.assertTrue(output.finalize(lease.directory,row));self.assertEqual(self.source.read_bytes(),b'value = 33\n')

    def test_replaced_profile_instance_cannot_receive_private_output(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n')
        self.instance.rename(self.instance.with_name('displaced-instance'))
        (self.instance/'config').mkdir(parents=True)
        self.assertFalse(output.finalize(lease.directory,row))
        self.assertFalse(self.backup(lease).exists());self.assertTrue(working.exists())

    def test_running_or_unknown_child_never_finalizes(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n')
        with patch.object(execution,'_child_exited',return_value=False):self.assertFalse(output.finalize(lease.directory,row))
        self.assertFalse(self.backup(lease).exists())

    def test_changed_seed_descriptor_revision_or_owner_refuses_cleanup(self):
        for target in ('inputs/qs/0000.toml','inputs/'+route.CONFIG,execution_revision.MANIFEST,execution.MARKER):
            with self.subTest(target=target):
                lease,row,working=self.prepare();working.write_bytes(b'value = 22\n')
                (lease.directory/target).write_bytes(b'changed')
                self.assertFalse(output.finalize(lease.directory,row));self.assertTrue(working.exists())

    def test_existing_foreign_recovery_data_never_overwritten(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n');backup=self.backup(lease);backup.mkdir(parents=True)
        (backup/'0000.toml').write_bytes(b'foreign')
        self.assertFalse(output.finalize(lease.directory,row));self.assertEqual((backup/'0000.toml').read_bytes(),b'foreign')

    def test_existing_inconsistent_result_cannot_authorize_cleanup(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n');self.assertTrue(output.finalize(lease.directory,row))
        (self.backup(lease)/output.RESULT).write_text('{}');self.assertFalse(output.finalize(lease.directory,row))

    def test_oversized_or_hardlinked_work_is_retained_in_owned_lease(self):
        lease,row,working=self.prepare()
        with patch.object(route,'MAX_FILE',4):self.assertFalse(output.finalize(lease.directory,row))
        extra=working.with_name('foreign.toml');os.link(working,extra)
        self.assertFalse(output.finalize(lease.directory,row));self.assertTrue(working.exists())

    def test_restart_after_data_before_result_finishes_idempotently(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n')
        with patch.object(output,'atomic_json',side_effect=OSError('interrupted durable result')):
            self.assertFalse(output.finalize(lease.directory,row))
        self.assertEqual((self.backup(lease)/'0000.toml').read_bytes(),working.read_bytes())
        self.assertTrue(output.finalize(lease.directory,row))

    def test_result_change_after_first_copy_prevents_retiring_new_bytes(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n');original=common._write_new
        def changed(path,data):
            original(path,data)
            working.write_bytes(b'value = 23\n')
        with patch.object(common,'_write_new',side_effect=changed):self.assertFalse(output.finalize(lease.directory,row))
        self.assertTrue(working.exists())

    def test_selected_only_finished_lease_is_deferred_and_recoverable(self):
        lease,row,working=self.prepare()
        self.assertEqual(row['handoff'],execution.MODS_RUNTIME_SUSPENDED_HANDOFF)
        self.assertFalse(lease.discard_finished());self.assertTrue(working.exists())
        self.assertIn(row['leaseId'],execution.recoverable_config_outputs(self.root))

    def test_prune_keeps_work_when_selected_finalizer_refuses(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n')
        with patch.object(output,'finalize',return_value=False) as finalizer:
            self.assertEqual(execution.prune(self.root),0)
        finalizer.assert_called_once_with(lease.directory,row)
        self.assertTrue(working.exists())

    def test_notice_failure_after_durable_result_does_not_prevent_cleanup(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n')
        callback=Mock(side_effect=RuntimeError('owned UI failure'))
        self.assertEqual(execution.prune(self.root,on_config_outcome=callback),1)
        self.assertFalse(lease.directory.exists());self.assertEqual((self.backup(lease)/'0000.toml').read_bytes(),b'value = 22\n')
        callback.assert_called_once_with({'profile':self.profile,'status':'retained','kind':'selected-config','count':1})

    def test_result_remains_valid_after_common_terminal_marker(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n');self.assertTrue(output.finalize(lease.directory,row))
        terminal={**row,'handoff':execution.MODS_RUNTIME_SUSPENDED_HANDOFF,'state':'finished','process':None}
        execution.atomic_json(lease.directory/execution.MARKER,terminal)
        self.assertEqual(execution._read(lease.directory),terminal)
        self.assertTrue(output.finalize(lease.directory,terminal));self.assertEqual(output.outcome(lease.directory,terminal)['status'],'retained')

    def test_no_result_finalization_before_exit_during_prune(self):
        lease,row,working=self.prepare();working.write_bytes(b'value = 22\n')
        with patch.object(execution,'_child_exited',return_value=False),patch.object(execution,'_idle',return_value=False),patch.object(output,'finalize') as finalizer:
            self.assertEqual(execution.prune(self.root),0)
            finalizer.assert_not_called()
            self.assertNotIn(row['leaseId'],execution.recoverable_config_outputs(self.root))

if __name__=='__main__':unittest.main()
