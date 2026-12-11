"""Private selected receipt identity, monotonic acceptance and heartbeat semantics."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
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

    def test_cold_receipt_needs_heartbeat_advance(self):
        self.assertEqual(self.reader.read(None,now=0).status,'unavailable')
        self.assertEqual(self.reader.read(None,now=1).status,'unavailable')
        result=self.advance(2)
        self.assertEqual((result.status,result.observed_count,result.unknown_count),('observed',1,0))
        self.assertEqual(result.token,self.reader.reread_token(now=2))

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

if __name__=='__main__':unittest.main()
