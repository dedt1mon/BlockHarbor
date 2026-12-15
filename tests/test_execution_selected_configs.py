"""Private selected receipt identity, monotonic acceptance and heartbeat semantics."""
import copy
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import execution_selected_configs as evidence
from launcher import execution_selected_config_route as route


def info(entries=1):
    return {'descriptorSha256':'d'*64,'runId':'a'*32,'profileId':'b'*32,'slot':127,'snapshotId':'c'*64,'nonce':'e'*64,
            'origins':[{'path':'l/neoforge.jar','sha256':'f'*64}],
            'entries':[{'supported':True,'index':i} for i in range(entries)]}


def receipt(config, *, sequence=1, generation=1, status='observed', scope='COMMON', world=None):
    registrations=[];entries=[]
    for i in range(len(config['entries'])):
        row={'id':i,'identity':hashlib.sha256(str(i).encode()).hexdigest(),'entry':i,'scope':scope,'origin':0,'role':'selected',
             'status':status,'generation':generation,'valuesDigest':str(i+1)*64 if status=='observed' else None,
             'sourceMode':'private-seed','worldSessionId':world if status=='observed' else None}
        registrations.append(row)
        entries.append({'index':i,'registration':i,**{k:row[k] for k in ('status','generation','valuesDigest','scope','sourceMode','worldSessionId')}})
    return {'format':route.RECEIPT_FORMAT,'policy':route.POLICY,'config':config['descriptorSha256'],
            **{k:config[k] for k in ('runId','profileId','slot','snapshotId','nonce')},'pid':100,'sequence':sequence,
            'registryGeneration':len(registrations),'generation':generation,'state':'ready','registryReady':True,
            'worldSessionId':world,'registrations':registrations,'entries':entries}


class SelectedReceiptTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.info=info();self.value=receipt(self.info)
        self.enterContext(patch.object(route,'verify_binding',return_value=self.info))
        self.reader=evidence.SelectedConfigReader(self.root,{},pid=100)
        self.write()

    def write(self):
        (self.root/route.RECEIPT).write_text(json.dumps(self.value),encoding='utf-8')

    def advance(self, now, *, generation=None,status=None):
        self.value['sequence']+=1
        if generation is not None:
            self.value['generation']=generation
            for row in [*self.value['entries'],*self.value['registrations']]:row['generation']=generation
        if status is not None:
            for row in [*self.value['entries'],*self.value['registrations']]:
                row['status']=status;row['valuesDigest']='1'*64 if status=='observed' else None
                if status!='observed':row['worldSessionId']=None
        self.write();return self.reader.read(None,now=now)

    @staticmethod
    def zero_link(info):
        # NT can expose pending deletion differently. Only the controlled
        # zero-link receipt is forced there; target replacement stays real.
        if info.st_nlink == 0:
            return info
        fields = {name: getattr(info, name) for name in dir(info) if name.startswith('st_')}
        fields['st_nlink'] = 0
        return SimpleNamespace(**fields)

    @contextmanager
    def publish_during_fstat(self, target, publish, *, repeat=False):
        original = os.fstat
        current = target.lstat()
        current_id = [(current.st_dev, current.st_ino)]
        retired, publications = set(), []
        def opened(fd):
            info = original(fd)
            identity = info.st_dev, info.st_ino
            if identity in retired:
                return self.zero_link(info)
            if identity != current_id[0] or publications and not repeat:
                return info
            publish()
            retired.add(identity)
            current = target.lstat()
            current_id[0] = current.st_dev, current.st_ino
            publications.append(True)
            return self.zero_link(original(fd))
        with patch.object(evidence.os, 'fstat', side_effect=opened):
            yield publications

    def test_open_unlinked_snapshot_retries_a_real_whole_replacement(self):
        self.reader.read(None, now=0)
        before = self.advance(1)
        target = self.root / route.RECEIPT
        temporary = self.root / 'replacement.tmp'
        replacement = receipt(self.info, sequence=3, generation=2)
        temporary.write_text(json.dumps(replacement), encoding='utf-8')
        with self.publish_during_fstat(target, lambda: evidence.sessions._replace_record(temporary, target)) as publications, \
                patch.object(evidence, '_bytes_once', wraps=evidence._bytes_once) as attempts:
            result = self.reader.read(None, now=2)
        self.assertEqual(publications, [True])
        self.assertEqual(attempts.call_count, 2)
        self.assertEqual((result.status, self.reader.sequence, self.reader.generation), ('observed', 3, 2))
        self.assertEqual(result.digest, before.digest)
        self.assertFalse(self.reader.rejected)

    def test_repeated_replacement_is_bounded_and_requires_a_new_heartbeat_baseline(self):
        self.reader.read(None, now=0)
        self.advance(1)
        target = self.root / route.RECEIPT
        pending = []
        for sequence in (3, 4, 5):
            temporary = self.root / f'replacement-{sequence}.tmp'
            temporary.write_text(json.dumps(receipt(self.info, sequence=sequence)), encoding='utf-8')
            pending.append(temporary)
        def publish():
            evidence.sessions._replace_record(pending.pop(0), target)
        with self.publish_during_fstat(target, publish, repeat=True) as publications, \
                patch.object(evidence, '_bytes_once', wraps=evidence._bytes_once) as attempts:
            result = self.reader.read(None, now=2)
        self.assertEqual((len(publications), attempts.call_count), (3, 3))
        self.assertEqual(result.status, 'unavailable')
        self.assertTrue(self.reader.needs_baseline)
        self.assertFalse(self.reader.live)
        self.assertFalse(self.reader.rejected)
        self.assertEqual(self.reader.sequence, 2)
        self.assertEqual(self.reader.read(None, now=3).status, 'unavailable')
        self.assertIsNone(self.reader.reread_token(now=3.1))
        self.value = receipt(self.info, sequence=5)
        self.assertEqual(self.advance(4).status, 'observed')

    def test_zero_link_retry_requires_a_different_regular_private_target(self):
        for mode in ('same-target', 'hardlink', 'directory'):
            with self.subTest(mode=mode):
                directory = self.root / mode
                directory.mkdir()
                target, temporary = directory / route.RECEIPT, directory / 'replacement.tmp'
                target.write_text(json.dumps(self.value), encoding='utf-8')
                temporary.write_text(json.dumps(receipt(self.info, sequence=2)), encoding='utf-8')
                reader = evidence.SelectedConfigReader(directory, {}, pid=100)
                if mode == 'hardlink':
                    os.link(temporary, directory / 'second-link')
                def publish():
                    if mode == 'same-target':
                        return
                    if mode == 'directory':
                        evidence.sessions._unlink_record(target)
                        target.mkdir()
                    else:
                        evidence.sessions._replace_record(temporary, target)
                with self.publish_during_fstat(target, publish), \
                        patch.object(evidence, '_bytes_once', wraps=evidence._bytes_once) as attempts:
                    self.assertEqual(reader.read(None, now=0).status, 'unavailable')
                self.assertEqual(attempts.call_count, 1)
                self.assertTrue(reader.rejected)

    def test_stale_zero_link_path_stat_discards_before_open_and_after_read_snapshots(self):
        original = Path.lstat
        for moment in ('before-open', 'after-read'):
            with self.subTest(moment=moment):
                directory = self.root / moment
                directory.mkdir()
                target, temporary = directory / route.RECEIPT, directory / 'replacement.tmp'
                target.write_text(json.dumps(self.value), encoding='utf-8')
                temporary.write_text(json.dumps(receipt(self.info, sequence=2)), encoding='utf-8')
                reader = evidence.SelectedConfigReader(directory, {}, pid=100)
                observations, published = [], []
                trigger = 2 if moment == 'after-read' else 1
                def stale(path, *args, **kwargs):
                    info = original(path, *args, **kwargs)
                    if path != target:
                        return info
                    observations.append(True)
                    if len(observations) != trigger:
                        return info
                    with evidence.sessions._record_reader(target) as held:
                        evidence.sessions._replace_record(temporary, target)
                        info = os.fstat(held.fileno())
                    published.append(True)
                    return self.zero_link(info)
                with patch.object(Path, 'lstat', new=stale), \
                        patch.object(evidence, '_bytes_once', wraps=evidence._bytes_once) as attempts:
                    self.assertEqual(reader.read(None, now=0).status, 'unavailable')
                self.assertEqual((published, attempts.call_count), ([True], 2))
                self.assertFalse(reader.rejected)
                self.assertEqual(reader.sequence, 2)
                target.write_text(json.dumps(receipt(self.info, sequence=3)), encoding='utf-8')
                self.assertEqual(reader.read(None, now=1).status, 'observed')

    def test_replacement_does_not_hide_wrong_nonce_or_changed_parent(self):
        target = self.root / route.RECEIPT
        temporary = self.root / 'replacement.tmp'
        wrong = receipt(self.info, sequence=2)
        wrong['nonce'] = 'f' * 64
        temporary.write_text(json.dumps(wrong), encoding='utf-8')
        with self.publish_during_fstat(target, lambda: evidence.sessions._replace_record(temporary, target)):
            self.assertEqual(self.reader.read(None, now=0).status, 'unavailable')
        self.assertTrue(self.reader.rejected)
        self.value = receipt(self.info, sequence=3)
        self.write()
        self.assertEqual(self.reader.read(None, now=1).status, 'unavailable')
        directory = self.root / 'parent'
        directory.mkdir()
        target = directory / route.RECEIPT
        target.write_text(json.dumps(self.value), encoding='utf-8')
        reader = evidence.SelectedConfigReader(directory, {}, pid=100)
        original, changed = Path.lstat, []
        def replace_parent(path, *args, **kwargs):
            info = original(path, *args, **kwargs)
            if path == target and not changed:
                changed.append(True)
                directory.rename(self.root / 'retired-parent')
                directory.mkdir()
                target.write_text(json.dumps(receipt(self.info, sequence=4)), encoding='utf-8')
                return self.zero_link(info)
            return info
        with patch.object(Path, 'lstat', new=replace_parent), \
                patch.object(evidence, '_bytes_once', wraps=evidence._bytes_once) as attempts:
            self.assertEqual(reader.read(None, now=0).status, 'unavailable')
        self.assertEqual((changed, attempts.call_count), ([True], 1))
        self.assertTrue(reader.rejected)

    def test_cold_receipt_needs_heartbeat_advance(self):
        self.assertEqual(self.reader.read(None,now=0).status,'unavailable')
        self.assertEqual(self.reader.read(None,now=1).status,'unavailable')
        result=self.advance(2)
        self.assertEqual((result.status,result.observed_count,result.unknown_count),('observed',1,0))
        self.assertEqual(result.token,self.reader.reread_token(now=2))

    def test_composition_token_fence_preserves_cold_baseline_until_real_advance(self):
        first = self.reader.read(None, now=0)
        self.assertEqual(first.status, 'unavailable')
        self.assertIsNone(self.reader.reread_token(now=.2))
        self.assertFalse(self.reader.needs_baseline)
        self.assertEqual(self.reader.last_advance, 0)
        self.assertEqual(self.reader.read(None, now=.4).status, 'unavailable')
        self.assertIsNone(self.reader.reread_token(now=.6))
        self.assertFalse(self.reader.live)
        observed = self.advance(1)
        self.assertEqual(observed.status, 'observed')
        self.assertEqual(self.reader.reread_token(now=1.2), observed.token)

    def test_composition_token_fence_preserves_new_baseline_after_expiry(self):
        self.reader.read(None, now=0)
        self.advance(1)
        self.assertIsNone(self.reader.reread_token(now=7))
        self.assertTrue(self.reader.needs_baseline)
        self.assertEqual(self.advance(8).status, 'unavailable')
        self.assertIsNone(self.reader.reread_token(now=8.2))
        self.assertFalse(self.reader.needs_baseline)
        self.assertEqual(self.reader.read(None, now=8.4).status, 'unavailable')
        observed = self.advance(9)
        self.assertEqual(observed.status, 'observed')
        self.assertEqual(self.reader.reread_token(now=9.2), observed.token)

    def test_unconfirmed_baseline_itself_can_expire_without_becoming_live(self):
        self.reader.read(None, now=0)
        self.assertIsNone(self.reader.reread_token(now=6))
        self.assertTrue(self.reader.needs_baseline)
        self.assertEqual(self.advance(7).status, 'unavailable')
        self.assertIsNone(self.reader.reread_token(now=7.1))
        self.assertEqual(self.advance(8).status, 'observed')

    def test_heartbeat_timeout_needs_new_baseline_then_advance(self):
        self.reader.read(None,now=0);self.advance(1)
        self.assertEqual(self.reader.read(None,now=7).status,'unavailable')
        self.assertEqual(self.advance(8).status,'observed')
        self.assertFalse(self.reader.rejected)

    def test_unseen_high_sequence_after_inactivity_is_only_baseline(self):
        self.reader.read(None,now=0);self.advance(1)
        self.value['sequence']=100;self.write()
        self.assertEqual(self.reader.read(None,now=20).status,'unavailable')
        self.assertEqual(self.advance(21).status,'observed')

    def test_transient_missing_receipt_recovers_without_trusting_first_read(self):
        self.reader.read(None,now=0);self.advance(1)
        (self.root/route.RECEIPT).unlink()
        self.assertEqual(self.reader.read(None,now=2).status,'unavailable')
        self.assertFalse(self.reader.rejected)
        self.assertEqual(self.advance(3).status,'unavailable')
        self.assertEqual(self.advance(4).status,'observed')

    def test_explicit_unavailable_cannot_revive_same_generation(self):
        self.reader.read(None,now=0);self.advance(1)
        self.assertEqual(self.advance(2,status='unavailable').status,'partial')
        self.assertEqual(self.advance(3,status='observed').status,'unavailable')
        self.assertTrue(self.reader.rejected)

    def test_new_success_after_failure_recovers_at_new_generation(self):
        self.reader.read(None,now=0);self.advance(1);self.advance(2,status='unavailable')
        self.assertEqual(self.advance(3,generation=2,status='pending').status,'partial')
        self.assertEqual(self.advance(4,status='observed').status,'observed')

    def test_null_generation_downgrade_keeps_replay_memory(self):
        self.reader.read(None,now=0);self.advance(1,generation=4)
        for row in [*self.value['entries'],*self.value['registrations']]:
            row.update(status='unavailable',generation=None,valuesDigest=None)
        self.advance(2)
        self.assertEqual(self.advance(3,generation=4,status='observed').status,'unavailable')
        self.assertTrue(self.reader.rejected)

    def test_pending_cannot_erase_prior_observed_downgrade(self):
        self.reader.read(None,now=0);self.advance(1)
        self.advance(2,status='pending')
        self.assertEqual(self.advance(3,status='observed').status,'unavailable')
        self.assertTrue(self.reader.rejected)

    def test_changed_same_sequence_is_rejected(self):
        self.reader.read(None,now=0)
        self.value['state']='unavailable';self.write()
        self.assertEqual(self.reader.read(None,now=1).status,'unavailable')
        self.assertTrue(self.reader.rejected)

    def test_generation_and_sequence_rollbacks_are_sticky(self):
        for key in ('generation','sequence','registryGeneration'):
            with self.subTest(key=key):
                reader=evidence.SelectedConfigReader(self.root,{},pid=100)
                self.value=receipt(self.info,generation=3,sequence=4);self.write();reader.read(None,now=0)
                self.value[key]-=1;self.write();reader.read(None,now=1)
                self.assertTrue(reader.rejected)

    def test_registered_identity_prefix_cannot_be_reordered(self):
        self.reader.read(None,now=0)
        self.value['registrations'][0]['identity']='9'*64
        self.advance(1)
        self.assertTrue(self.reader.rejected)

    def test_partial_has_private_semantic_digest_and_unselected_count(self):
        row={'id':1,'identity':'9'*64,'entry':None,'scope':'CLIENT','origin':0,'role':'unselected','status':'unsupported',
             'generation':None,'valuesDigest':None,'sourceMode':'unavailable','worldSessionId':None}
        self.value['registrations'].append(row);self.value['registryGeneration']=2;self.write()
        self.reader.read(None,now=0);result=self.advance(1)
        self.assertEqual((result.status,result.required_count,result.observed_count,result.unknown_count),('partial',2,1,1))
        self.assertEqual(len(result.digest),64)

    def test_verified_zero_registry_does_not_claim_no_builtin(self):
        self.info=info(0);reader=evidence.SelectedConfigReader(self.root,{},pid=100)
        reader.info=self.info;self.value=receipt(self.info);self.write();reader.read(None,now=0)
        self.value['sequence']=2;self.write();result=reader.read(None,now=1)
        self.assertEqual((result.status,result.required_count,result.observed_count),('observed',0,0))
        self.assertEqual(result.builtin_common_evidence['status'],'unavailable')

    def test_builtin_common_proof_is_independent_from_selected_count(self):
        self.value['registrations'].append({'id':1,'identity':'9'*64,'entry':None,'scope':'COMMON','origin':0,
            'role':'builtin-common-accepted','status':'observed','generation':1,'valuesDigest':'a'*64,
            'sourceMode':'builtin-common','worldSessionId':None})
        self.value['registryGeneration']=2;self.write();self.reader.read(None,now=0);result=self.advance(1)
        self.assertEqual(result.required_count,1)
        self.assertEqual(result.builtin_common_evidence['digest'],'a'*64)
        self.assertEqual(result.builtin_common_evidence['status'],'observed')

    def test_server_proof_requires_current_world(self):
        self.value=receipt(self.info,scope='SERVER',world='a'*32);self.write();self.reader.read('a'*32,now=0)
        self.value['sequence']=2;self.write()
        self.assertEqual(self.reader.read('b'*32,now=1).status,'partial')
        self.assertEqual(self.reader.read('a'*32,now=1).status,'observed')

    def test_canonical_token_ignores_only_heartbeat_sequence(self):
        self.reader.read(None,now=0);first=self.advance(1)
        self.value['sequence']+=1;self.write();self.assertEqual(first.token,self.reader.reread_token(now=2))
        self.value['generation']+=1;self.write();self.assertNotEqual(first.token,self.reader.reread_token(now=2))

    def test_final_token_read_loses_freshness_after_slow_catalog_hash(self):
        self.reader.read(None,now=0);self.advance(1)
        self.value['sequence']=100;self.write()
        self.assertIsNone(self.reader.reread_token(now=7))
        self.assertFalse(self.reader.rejected)
        self.assertEqual(self.reader.read(None,now=8).status,'unavailable')
        self.assertEqual(self.advance(9).status,'observed')

    def test_final_token_read_rejects_replayed_heartbeat(self):
        self.reader.read(None,now=0);self.advance(1)
        self.value['sequence']=1;self.write()
        self.assertIsNone(self.reader.reread_token(now=2));self.assertTrue(self.reader.rejected)

    def test_same_identity_cannot_silently_change_registered_scope(self):
        self.reader.read(None,now=0)
        for row in [*self.value['registrations'],*self.value['entries']]:row['scope']='CLIENT'
        self.advance(1)
        self.assertTrue(self.reader.rejected)

    def test_strict_schema_rejects_identity_type_and_public_values(self):
        changes=[('slot',True),('pid',True),('runId','b'*32),('nonce','a'*64),('config','e'*64),
                 ('generation',0),('sequence',0),('registryReady',1),('worldSessionId','private-world-name')]
        for key,value in changes:
            candidate=copy.deepcopy(self.value);candidate[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):evidence.validate_receipt(candidate,self.info,100)
        candidate=copy.deepcopy(self.value);candidate['registrations'][0]['values']={'password':'private'}
        with self.assertRaises(ValueError):evidence.validate_receipt(candidate,self.info,100)

    def test_registration_entry_mismatch_and_unselected_observed_rejected(self):
        for change in ({'entry':None},{'role':'unselected'},{'scope':'UNKNOWN'},{'origin':None},{'generation':None}):
            candidate=copy.deepcopy(self.value);candidate['registrations'][0].update(change)
            with self.subTest(change=change),self.assertRaises(ValueError):evidence.validate_receipt(candidate,self.info,100)

    def test_duplicate_json_and_symlink_are_not_fresh_evidence(self):
        (self.root/route.RECEIPT).write_text('{"format":"x","format":"y"}',encoding='utf-8')
        self.assertEqual(self.reader.read(None,now=0).status,'unavailable');self.assertTrue(self.reader.rejected)


class SelectedConsumerRegressionGateTests(unittest.TestCase):
    """The genuine fixture gate must reject the actual Windows downgrade shape."""

    def setUp(self):
        from tools import verify_execution_selected_configs as verifier
        self.verifier=verifier
        self.info=info(4)
        initial=receipt(self.info,generation=11)
        rows=initial['registrations']
        for index,(scope,generation) in enumerate(zip(('COMMON','CLIENT','STARTUP','SERVER'),(10,11,6,None))):
            row=rows[index]
            row.update(id=index+1,scope=scope,generation=generation)
            if index in (1,2):row['valuesDigest']=verifier._number_digest(22 if index==1 else 33)
            if index==3:row.update(status='pending',valuesDigest=None,sourceMode='unavailable')
            initial['entries'][index].update(registration=index+1,**{key:row[key] for key in
                ('status','generation','valuesDigest','scope','sourceMode','worldSessionId')})
        rows.insert(0,{'id':0,'identity':'8'*64,'entry':None,'scope':'COMMON','origin':0,
            'role':'builtin-common-accepted','status':'observed','generation':9,'valuesDigest':'a'*64,
            'sourceMode':'builtin-common','worldSessionId':None})
        rows.append({'id':5,'identity':'9'*64,'entry':None,'scope':'CLIENT','origin':0,'role':'unselected',
            'status':'unsupported','generation':None,'valuesDigest':None,'sourceMode':'unavailable','worldSessionId':None})
        initial['registryGeneration']=6
        self.snapshots={phase:{**copy.deepcopy(initial),'sequence':1+5*index}
                        for index,phase in enumerate(verifier.PHASES)}
        for value in self.snapshots.values():evidence.validate_receipt(value,self.info,100)
        self.contention={'sharedConfigCount':6,'heldByOtherThread':True,'manualHeartbeatCalls':2,
            'sequenceBefore':2,'sequenceAfterDeferred':2,'generationBefore':11,'generationAfterDeferred':11,
            'sequenceAfterRelease':3,'generationAfterRelease':11,'acceptedGenerationsBefore':[9,10,11,6],
            'acceptedGenerationsAfter':[9,10,11,6],'registrationStateUnchanged':True}

    def test_exact_unchanged_scopes_and_nonadvancing_busy_heartbeat_are_accepted(self):
        self.verifier._stable_acceptance(self.snapshots)
        self.verifier._lock_contention(self.contention,self.snapshots)

    def test_actual_windows_same_generation_downgrade_is_rejected_at_every_phase(self):
        for phase in self.verifier.PHASES[1:]:
            for index in (0,2,3):
                candidate=copy.deepcopy(self.snapshots);value=candidate[phase]
                value['registrations'][index].update(status='unavailable',valuesDigest=None)
                if index:value['entries'][index-1].update(status='unavailable',valuesDigest=None)
                # This is valid receipt syntax, but invalid evidence for this fixture.
                evidence.validate_receipt(value,self.info,100)
                with self.subTest(phase=phase,registration=index),self.assertRaises(AssertionError):
                    self.verifier._stable_acceptance(candidate)

    def test_observed_label_cannot_hide_changed_client_or_startup_values(self):
        for index in (1,2):
            candidate=copy.deepcopy(self.snapshots);value=candidate['serverSeed']
            value['entries'][index]['valuesDigest']=self.verifier._number_digest(99)
            value['registrations'][index+1]['valuesDigest']=self.verifier._number_digest(99)
            evidence.validate_receipt(value,self.info,100)
            with self.subTest(entry=index),self.assertRaises(AssertionError):
                self.verifier._stable_acceptance(candidate)

    def test_busy_heartbeat_cannot_advance_sequence_or_acceptance_generation(self):
        for changes in ({'sequenceAfterDeferred':3},{'generationAfterDeferred':12},
                        {'generationAfterRelease':12},{'manualHeartbeatCalls':True},{'manualHeartbeatCalls':1},
                        {'sharedConfigCount':5},{'heldByOtherThread':False},{'registrationStateUnchanged':False},
                        {'acceptedGenerationsAfter':[9,10,12,6]}):
            with self.subTest(changes=changes),self.assertRaises(AssertionError):
                self.verifier._lock_contention({**self.contention,**changes},self.snapshots)

    def test_busy_receipt_cannot_be_substituted_for_another_fixture_phase(self):
        for changes in ({'sequenceBefore':0,'sequenceAfterDeferred':0},{'sequenceAfterRelease':6},
                        {'acceptedGenerationsBefore':[10,11,12,7],'acceptedGenerationsAfter':[10,11,12,7]}):
            with self.subTest(changes=changes),self.assertRaises(AssertionError):
                self.verifier._lock_contention({**self.contention,**changes},self.snapshots)

    def manual_evidence(self):
        snapshots=copy.deepcopy(self.snapshots)
        for index,(phase,value) in enumerate(snapshots.items()):
            generation=10 if phase=='initial' else 16 if phase=='failure' else 17
            status='unavailable' if phase=='failure' else 'observed'
            digest=None if phase=='failure' else self.verifier._number_digest(11 if phase=='initial' else 55)
            value['sequence']=1 if index==0 else 5+5*index
            value['generation']=max(11,generation+1)
            for row in (value['entries'][0],value['registrations'][1]):
                row.update(generation=generation,status=status,valuesDigest=digest)
            evidence.validate_receipt(value,self.info,100)
        control={'scope':'owned-common-after-genuine-save-correction-parser-recovery',
            'freshBarrierDirectory':True,'sameFileSystem':True,'watchRemovedBeforeBarrierWrite':True,
            'barrierCallbacksBeforeWrite':0,'actualBarrierCallbackCompleted':True,'barrierWatchRemoved':True,
            'waitedOutsideSharedModLock':True,'parserRecoveryGeneration':14,'stableGeneration':15,
            'mutationGeneration':15,'revertGeneration':15,'failureGeneration':16,'recoveryGeneration':17,
            'boundarySequence':4,'mutationSequence':5,'revertSequenceBefore':5,'revertSequenceAfter':6,
            'failureSequence':10,'recoverySequence':11,'stableDigest':self.verifier._number_digest(7),
            'recoveryDigest':self.verifier._number_digest(55),'reloadEventsAtBoundary':4,'manualReloadEvents':1,
            'reloadEventsAfterManualPhases':5,'unexpectedReloadEvents':0,
            'failureCallbacksUnderOuterLock':1,'recoveryCallbacksUnderOuterLock':1,'receiptWaitsOutsideSharedModLock':True}
        return control,[10,12,13],snapshots

    def test_quiescent_common_negatives_bind_exact_fresh_generations_and_values(self):
        control,generations,snapshots=self.manual_evidence()
        self.verifier._common_manual_phases(control,generations,snapshots,self.contention)
        control.update(reloadEventsAtBoundary=5,reloadEventsAfterManualPhases=6)
        self.verifier._common_manual_phases(control,generations,snapshots,self.contention)

    def test_common_quiescence_requires_real_callback_and_only_owned_watch(self):
        control,generations,snapshots=self.manual_evidence()
        for field,altered in (('scope','all-file-watchers'),('freshBarrierDirectory',False),('sameFileSystem',False),
                ('watchRemovedBeforeBarrierWrite',False),('barrierCallbacksBeforeWrite',1),('barrierCallbacksBeforeWrite',False),
                ('actualBarrierCallbackCompleted',False),('barrierWatchRemoved',False),('waitedOutsideSharedModLock',False),
                ('receiptWaitsOutsideSharedModLock',False),('failureCallbacksUnderOuterLock',0),('recoveryCallbacksUnderOuterLock',True)):
            with self.subTest(field=field,altered=altered),self.assertRaisesRegex(AssertionError,'COMMON manual'):
                self.verifier._common_manual_phases({**control,field:altered},generations,snapshots,self.contention)
        missing=copy.deepcopy(control);missing.pop('actualBarrierCallbackCompleted')
        with self.assertRaises(AssertionError):self.verifier._common_manual_phases(missing,generations,snapshots,self.contention)

    def test_common_negative_generations_cannot_advance_or_reuse_stale_failure(self):
        control,generations,snapshots=self.manual_evidence()
        for field,altered in (('parserRecoveryGeneration',13),('stableGeneration',13),('mutationGeneration',16),
                ('revertGeneration',16),('failureGeneration',15),('recoveryGeneration',16),('stableGeneration',True),
                ('stableDigest',self.verifier._number_digest(44)),('recoveryDigest',self.verifier._number_digest(7))):
            with self.subTest(field=field,altered=altered),self.assertRaises(AssertionError):
                self.verifier._common_manual_phases({**control,field:altered},generations,snapshots,self.contention)
        for altered in ([10,12,12],[10,13,12],[True,12,13],[10,12]):
            with self.subTest(generations=altered),self.assertRaises(AssertionError):
                self.verifier._common_manual_phases(control,altered,snapshots,self.contention)

    def test_common_negative_receipts_need_forward_heartbeat_progress(self):
        control,generations,snapshots=self.manual_evidence()
        for field,altered in (('boundarySequence',3),('mutationSequence',4),('revertSequenceAfter',5),
                ('failureSequence',6),('recoverySequence',10),('recoverySequence',16),('revertSequenceBefore',True)):
            with self.subTest(field=field,altered=altered),self.assertRaises(AssertionError):
                self.verifier._common_manual_phases({**control,field:altered},generations,snapshots,self.contention)
        snapshots['failure']['sequence']=9
        with self.assertRaises(AssertionError):self.verifier._common_manual_phases(control,generations,snapshots,self.contention)

    def test_common_controls_must_match_failed_and_recovered_actual_receipts(self):
        control,generations,snapshots=self.manual_evidence()
        for phase,changes in [('initial',{'generation':9}),('failure',{'generation':15}),
                ('failure',{'status':'observed','valuesDigest':self.verifier._number_digest(7)})]:
            candidate=copy.deepcopy(snapshots);candidate[phase]['entries'][0].update(changes)
            with self.subTest(phase=phase,changes=changes),self.assertRaises(AssertionError):
                self.verifier._common_manual_phases(control,generations,candidate,self.contention)
        for phase in self.verifier.PHASES[2:]:
            for changes in ({'generation':16},{'valuesDigest':self.verifier._number_digest(7)},{'status':'unavailable','valuesDigest':None}):
                candidate=copy.deepcopy(snapshots);candidate[phase]['entries'][0].update(changes)
                with self.subTest(phase=phase,changes=changes),self.assertRaises(AssertionError):
                    self.verifier._common_manual_phases(control,generations,candidate,self.contention)

    def test_common_manual_phases_reject_extra_watcher_events(self):
        control,generations,snapshots=self.manual_evidence()
        for field,altered in (('reloadEventsAtBoundary',0),('reloadEventsAtBoundary',True),
                ('reloadEventsAtBoundary',9_007_199_254_740_991),('manualReloadEvents',2),
                ('reloadEventsAfterManualPhases',6),('unexpectedReloadEvents',1),('unexpectedReloadEvents',False)):
            with self.subTest(field=field,altered=altered),self.assertRaises(AssertionError):
                self.verifier._common_manual_phases({**control,field:altered},generations,snapshots,self.contention)

if __name__=='__main__':unittest.main()
