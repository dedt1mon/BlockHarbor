"""Exercise selected FML configs in the genuine pinned ModLauncher/AT runtime.

This controls ModContainer/spec registrations and constructor-free server
identities. It executes real FML correction, save, watcher, parse-failure and
unload paths, and the production observers; it never opens a Minecraft world.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from tools import verify_execution_resource_reload as reload
from tools import build_execution_config_agent as builder
from tools.smoke_execution_revision import _digest, _json, _run
from launcher import execution_selected_config_route as route
from launcher import execution_selected_configs as evidence
from tools import smoke_execution_configs as legacy

FIXTURE=ROOT/'java/execution_selected_configs/probe'
MAIN='blockharbor.selectedconfig.probe.SelectedConfigProbe'
NAMES=('owned-common.toml','owned-client.toml','owned-startup.toml','owned-server.toml')
VALUES=(11,22,33,66)
CHECKS=(
    'genuine-official-at-before-game-classes','genuine-modlauncher-loader','actual-modinfo-modfile-container-identity',
    'foreign-tracker-same-name-not-routed','actual-common-client-startup-private-paths','actual-selected-values-not-live-sources',
    'builtin-common-current-acceptance-matches-actual-route','legacy-common-initial-receipt-coexists-only-when-configured',
    'registry-counts-unselected-without-values','unselected-values-never-captured',
    'genuine-config-lock-shared-across-scopes','shared-config-lock-defers-whole-heartbeat',
    'unchanged-configs-preserved-after-lock-release','original-save-and-watcher-stay-private',
    'genuine-spec-correction-written-by-fml','genuine-parser-recovery-correction-preserved','same-generation-revert-cannot-revive',
    'original-fml-callback-exception-identity-preserved','original-loading-reloading-events-preserved',
    'server-without-override-consumes-independent-seed','server-override-choice-and-source-mode-preserved',
    'old-world-proof-cannot-revive','fresh-current-world-bound-server-receipt',
    'unrelated-config-acceptance-survives-all-phases','original-unloading-events-preserved',
)
PHASES=('initial','failure','serverSeed','serverOverride','wrongWorld','serverNext','closed')


def _number_digest(number):
    return hashlib.sha256(b'\x06'+struct.pack('>I',1)+struct.pack('>I',5)+b'value\x03'+struct.pack('>q',number)).hexdigest()


def _stable_acceptance(snapshots):
    """The Windows regression must not hide behind success of another scope."""
    if not isinstance(snapshots,dict) or set(snapshots)!=set(PHASES):
        raise AssertionError('Missing actual selected-config receipt phases')
    first=snapshots['initial']
    roles=['builtin-common-accepted','selected','selected','selected','selected','unselected']
    scopes=['COMMON','COMMON','CLIENT','STARTUP','SERVER','CLIENT']
    identities=[row['identity'] for row in first['registrations']]
    for phase in PHASES:
        value=snapshots[phase]
        rows=value['registrations']
        if ([row['role'] for row in rows]!=roles or [row['scope'] for row in rows]!=scopes
                or [row['identity'] for row in rows]!=identities
                or any(row['origin']!=0 for row in rows)
                or rows[5]['status']!='unsupported' or rows[5]['valuesDigest'] is not None):
            raise AssertionError('Actual selected registry identities or unselected privacy changed: '+phase)
        for index in (0,2,3):
            row,initial=rows[index],first['registrations'][index]
            if (row['status']!='observed' or row['generation']!=initial['generation']
                    or row['valuesDigest']!=initial['valuesDigest']):
                raise AssertionError('Unchanged builtin/CLIENT/STARTUP acceptance was lost: '+phase)
        for index,number in ((1,22),(2,33)):
            entry=value['entries'][index]
            if entry['status']!='observed' or entry['valuesDigest']!=_number_digest(number):
                raise AssertionError('Actual selected CLIENT/STARTUP accepted value changed: '+phase)


def _lock_contention(value,snapshots):
    fields={'sharedConfigCount','heldByOtherThread','manualHeartbeatCalls','sequenceBefore','sequenceAfterDeferred',
            'generationBefore','generationAfterDeferred','sequenceAfterRelease','generationAfterRelease',
            'acceptedGenerationsBefore','acceptedGenerationsAfter','registrationStateUnchanged'}
    numbers=('sequenceBefore','sequenceAfterDeferred','generationBefore','generationAfterDeferred',
             'sequenceAfterRelease','generationAfterRelease')
    if (not isinstance(value,dict) or set(value)!=fields or type(value['sharedConfigCount']) is not int
            or value['sharedConfigCount']!=6 or value['heldByOtherThread'] is not True
            or type(value['manualHeartbeatCalls']) is not int or value['manualHeartbeatCalls']!=2
            or value['registrationStateUnchanged'] is not True
            or any(type(value[key]) is not int or not 1<=value[key]<=9_007_199_254_740_991 for key in numbers)
            or value['sequenceBefore']!=value['sequenceAfterDeferred']
            or value['generationBefore']!=value['generationAfterDeferred']
            or value['generationBefore']!=value['generationAfterRelease']
            or not snapshots['initial']['sequence']<=value['sequenceBefore']<value['sequenceAfterRelease']<snapshots['failure']['sequence']):
        raise AssertionError('Actual shared FML lock did not defer the complete heartbeat')
    for key in ('acceptedGenerationsBefore','acceptedGenerationsAfter'):
        if (not isinstance(value[key],list) or len(value[key])!=4
                or any(type(number) is not int or not 1<=number<=9_007_199_254_740_991 for number in value[key])):
            raise AssertionError('Missing accepted config generations around shared-lock contention')
    if (value['acceptedGenerationsBefore']!=value['acceptedGenerationsAfter']
            or value['acceptedGenerationsBefore']!=[row['generation'] for row in snapshots['initial']['registrations'][:4]]):
        raise AssertionError('Shared FML lock changed an accepted config generation')


def _common_manual_phases(value,generations,snapshots,contention):
    """Bind terminal negatives to a quiescent real watcher and fresh receipts."""
    numbers=('parserRecoveryGeneration','stableGeneration','mutationGeneration','revertGeneration',
             'failureGeneration','recoveryGeneration','boundarySequence','mutationSequence','revertSequenceBefore',
             'revertSequenceAfter','failureSequence','recoverySequence','reloadEventsAtBoundary')
    if (not isinstance(value,dict) or any(type(value.get(key)) is not int or not 1<=value[key]<=9_007_199_254_740_991
                                        for key in numbers)
            or not isinstance(generations,list) or len(generations)!=3
            or any(type(number) is not int or not 1<=number<=9_007_199_254_740_991 for number in generations)):
        raise AssertionError('COMMON manual phases lack exact watcher/generation evidence')
    initial,saved,corrected=generations
    parser,boundary,failed,recovered=(value[key] for key in
                                    ('parserRecoveryGeneration','stableGeneration','failureGeneration','recoveryGeneration'))
    if (not initial<saved<corrected<parser<=boundary<failed<recovered
            or not contention['sequenceAfterRelease']<value['boundarySequence']<value['mutationSequence']
                    <=value['revertSequenceBefore']<value['revertSequenceAfter']<value['failureSequence']<value['recoverySequence']
                    <=snapshots['serverSeed']['sequence']
            or value['reloadEventsAtBoundary']>9_007_199_254_740_990):
        raise AssertionError('COMMON manual phases changed accepted generations or heartbeat order')
    expected={key:value[key] for key in numbers}
    expected.update(scope='owned-common-after-genuine-save-correction-parser-recovery',
                    freshBarrierDirectory=True,sameFileSystem=True,watchRemovedBeforeBarrierWrite=True,
                    barrierCallbacksBeforeWrite=0,actualBarrierCallbackCompleted=True,barrierWatchRemoved=True,
                    waitedOutsideSharedModLock=True,mutationGeneration=boundary,revertGeneration=boundary,
                    stableDigest=_number_digest(7),recoveryDigest=_number_digest(55),
                    failureCallbacksUnderOuterLock=1,recoveryCallbacksUnderOuterLock=1,receiptWaitsOutsideSharedModLock=True,
                    manualReloadEvents=1,reloadEventsAfterManualPhases=value['reloadEventsAtBoundary']+1,unexpectedReloadEvents=0)
    if not reload._exact(value,expected):
        raise AssertionError('COMMON manual phases lack a real callback barrier or exact locked transitions')
    first=snapshots['initial']['entries'][0]
    failure=snapshots['failure']['entries'][0]
    if (first['status']!='observed' or first['generation']!=initial or first['valuesDigest']!=_number_digest(11)
            or failure['status']!='unavailable' or failure['generation']!=failed or failure['valuesDigest'] is not None
            or snapshots['failure']['sequence']!=value['failureSequence']):
        raise AssertionError('COMMON manual phases do not match initial or fresh failed receipt')
    for phase in PHASES[2:]:
        entry=snapshots[phase]['entries'][0]
        if (entry['status']!='observed' or entry['generation']!=recovered or entry['valuesDigest']!=_number_digest(55)
                or snapshots[phase]['sequence']<value['recoverySequence']):
            raise AssertionError('COMMON recovery did not remain the genuine accepted 55 value: '+phase)


def _compile(java,work,upstream):
    fixtures=reload._compile(java,work,upstream)
    named=reload.discovery._paths(upstream)
    modulepath=os.pathsep.join(str(work/'compiler-inputs'/name) for name in reload.discovery.BOOT_NAMES)
    classpath=os.pathsep.join(str(work/'compiler-inputs'/name) for name in [*reload.discovery.GAME_NAMES,Path(reload.consumer.UNIVERSAL).name])
    _run([java,'-m','jdk.compiler/com.sun.tools.javac.Main','--release','21','-proc:none','-g:none','-encoding','UTF-8',
          '-Xlint:all,-requires-automatic','-Werror','--module-path',modulepath,'--add-modules','ALL-MODULE-PATH',
          '-classpath',classpath,'-d',work/'probe-classes',*sorted(FIXTURE.rglob('*.java'))],timeout=60)
    fixtures['probe']=reload.discovery._jar(work/'probe-classes',work/'probe.jar')
    return fixtures


def _prepare(work,upstream,agents,fixtures,instance,slot):
    for name in reload.discovery.PACK_NAMES:
        reload._pack(instance/'config/paxi/datapacks'/name,'say OWNED-CONFIG-FIXTURE\n')
    (instance/reload.discovery.ORDER_SOURCE).write_text(json.dumps({'loadOrder':list(reload.discovery.PACK_NAMES)}),encoding='utf-8')
    p=reload._prepare(work,upstream,agents,fixtures,instance,slot)
    p['selectedAgent']=reload.consumer._copy(agents['config'],p['inputs']/'a/config-route.jar')
    (p['inputs']/'qs').mkdir();(p['root']/route.WORK).mkdir()
    entries=[]
    for index,(name,value) in enumerate(zip(NAMES,VALUES)):
        data=f'value = {value}\n'.encode('ascii')
        entry={'index':index,'path':'config/'+name,'size':len(data),'sha256':hashlib.sha256(data).hexdigest(),
               'seed':f'qs/{index:04d}.toml','working':f'{route.WORK}/{index:04d}.toml','supported':True}
        (p['inputs']/entry['seed']).write_bytes(data);(p['root']/entry['working']).write_bytes(data)
        (instance/'config'/name).write_text('value = 99\n',encoding='utf-8');entries.append(entry)
    info={'instanceIdentity':[instance.stat().st_dev,instance.stat().st_ino],'format':route.FORMAT,'policy':route.POLICY,**p['binding'],'agent':'a/config-route.jar','configuration':route.CONFIG,
          'receipt':route.RECEIPT,'loader':p['mapped']['loader-4.0.45.jar'].relative_to(p['inputs']).as_posix(),
          'consumer':p['mapped'][reload.consumer.UNIVERSAL].relative_to(p['inputs']).as_posix(),
          'consumerSha256':_digest(p['mapped'][reload.consumer.UNIVERSAL]),
          'secure':p['mapped']['securejarhandler-3.0.8.jar'].relative_to(p['inputs']).as_posix(),
          'worldAgent':'a/world-observer.jar','worldAgentSha256':_digest(p['worldAgent']),
          'origins':[{'path':p['mapped'][reload.consumer.UNIVERSAL].relative_to(p['inputs']).as_posix(),
                      'sha256':_digest(p['mapped'][reload.consumer.UNIVERSAL])}],
          'entries':entries,'registryLimit':route.MAX_REGISTRY,'delegated':[]}
    raw=route.descriptor(p['root'],info,instance);info['descriptorSha256']=hashlib.sha256(raw).hexdigest()
    p['selectedConfig']=p['inputs']/route.CONFIG;p['selectedConfig'].write_bytes(raw);p['selectedInfo']=info
    if slot == 1:
        seed=p['inputs']/'q/neoforge-common.toml';seed.parent.mkdir(exist_ok=True)
        working=p['root']/'config-work/neoforge-common.toml';working.parent.mkdir()
        seed.write_bytes(legacy.SEED);working.write_bytes(legacy.SEED)
        (instance/'config/neoforge-common.toml').write_bytes(legacy.SEED)
        p['commonConfig']=p['inputs']/'a/config-route.conf'
        p['commonConfig'].write_bytes(legacy._descriptor(p['mapped']['loader-4.0.45.jar'],p['mapped'][reload.consumer.UNIVERSAL],
                                                        instance,seed,working,p['root']/'config-route.receipt'))
    return p


def _command(java,work,p,fixtures):
    command=reload._command(java,work,p,fixtures)
    command[command.index('-Dtest.harness.callable='+reload.MAIN)]='-Dtest.harness.callable='+MAIN
    if 'commonConfig' in p:
        option='config64/1:'+base64.b64encode(str(p['commonConfig']).encode()).decode('ascii')
        command.insert(1,route.PROPERTY+base64.b64encode(str(p['selectedConfig']).encode()).decode('ascii'))
        command.insert(1,'-Dproof.selected.commonRoute=true')
    else:
        option='selected64/1:'+base64.b64encode(str(p['selectedConfig']).encode()).decode('ascii')
    command.insert(1,'-javaagent:'+reload.native._native_under(work,p['selectedAgent'])+'='+option)
    command.insert(2,'-Dproof.selected.consumer='+reload.native._native_under(work,p['mapped'][reload.consumer.UNIVERSAL]))
    return command


def verify(java,output,artifact_cache,runtime_java=None,runtime_artifact_cache=None):
    output=Path(output).absolute();output.parent.mkdir(parents=True,exist_ok=True)
    sources=[Path(__file__),Path(reload.__file__),*builder.SOURCES,*sorted(FIXTURE.rglob('*.java')),
             ROOT/'launcher/execution_selected_config_route.py',ROOT/'launcher/execution_selected_configs.py',
             ROOT/'launcher/execution_selected_config_output.py']
    report={'schema':1,'status':'failed','sourceCommit':os.environ.get('GITHUB_SHA'),
            'sourceSha256':{p.relative_to(ROOT).as_posix():_digest(p) for p in sources},
            'scope':'selected registered FML config consumers; controlled spec registration/server identity/manual world binding',
            'fullFmlLifecycle':False,'worldOpened':False,'manualConstructorFreeServerIdentity':True,'manualWorldBinding':True}
    try:
        with tempfile.TemporaryDirectory(prefix='bhc-',dir=None if sys.platform=='win32' else output.parent) as temp:
            work=Path(temp).resolve()/'w';work.mkdir()
            agents,metadata=reload._agents(java,work)
            agents['config']=work/'config-agent.jar';metadata['config']=builder.build(java,agents['config'])
            if agents['config'].read_bytes()!=builder.ARTIFACT.read_bytes() or metadata['config']!=_json(builder.METADATA):
                raise AssertionError('Selected config agent does not match the shipped owned-source build')
            report['agents']=metadata
            upstream=reload.consumer._upstream(java,work,Path(artifact_cache).absolute(),output.parent/'selected-config-processors.log')
            report.update({key:upstream[key] for key in ('upstream','processed','classes','installer')})
            report['accessTransformers']=reload._official_at(upstream)
            fixtures=_compile(java,work,upstream)
            actual_java,runtime=reload.native._runtime(java,work,Path(runtime_artifact_cache or ROOT/'artifacts/execution-runtime-inputs/java'),runtime_java)
            report['runtime']=runtime;report['runtimeVersion']=_run([reload.native._native_java(actual_java),'-version'])
            results=[]
            for slot in (0,1):
                instance=work/f'config-source-{slot}'
                p=_prepare(work,upstream,agents,fixtures,instance,slot)
                log=output.parent/f'selected-config-{slot}.log'
                with log.open('wb') as stream:
                    with subprocess.Popen(_command(actual_java,work,p,fixtures),cwd=p['root'],stdout=stream,stderr=subprocess.STDOUT) as child:
                        try:
                            child.wait(timeout=180)
                        except BaseException:
                            child.kill()
                            child.wait(timeout=15)
                            raise
                if child.returncode!=0 or not p['result'].is_file():
                    raise RuntimeError('Selected config genuine JVM failed: '+log.read_text('utf-8',errors='replace')[-16000:])
                value=_json(p['result'])
                if (value.get('status')!='passed' or value.get('selectedCount')!=4 or value.get('registryCount')!=6
                        or value.get('fmlModule')!='fml_loader' or value.get('consumerModule')!='neoforge'
                        or value.get('controlledSpecRegistration') is not True or value.get('genuineModInfoAndModFile') is not True
                        or value.get('fullFmlLifecycle') is not False or value.get('worldOpened') is not False
                        or value.get('legacyCommonConfigured') is not (slot == 1)
                        or value.get('checks')!=list(CHECKS)):
                    raise AssertionError('Incomplete selected-config semantic evidence')
                snapshots=value['receiptSnapshots']
                if set(snapshots)!=set(PHASES):
                    raise AssertionError('Missing actual selected-config receipt phases')
                for snapshot in snapshots.values():
                    evidence.validate_receipt(snapshot,p['selectedInfo'],child.pid)
                _stable_acceptance(snapshots)
                _lock_contention(value.get('lockContention'),snapshots)
                _common_manual_phases(value.get('commonManualPhases'),value.get('commonGenerations'),snapshots,value['lockContention'])
                for name,status in (('initial','observed'),('failure','unavailable')):
                    if snapshots[name]['entries'][0]['status'] != status:
                        raise AssertionError('Actual selected acceptance/failure did not reach strict Python reader schema')
                for name,status in (('serverSeed','observed'),('serverOverride','observed'),('wrongWorld','unavailable'),('serverNext','observed'),('closed','unavailable')):
                    if snapshots[name]['entries'][3]['status'] != status:
                        raise AssertionError('Actual selected SERVER receipt status differs')
                if (snapshots['serverSeed']['entries'][3]['sourceMode']!='private-seed'
                        or snapshots['serverOverride']['entries'][3]['sourceMode']!='world-override'
                        or snapshots['serverNext']['entries'][3]['worldSessionId']!='b'*32
                        or not snapshots['serverSeed']['entries'][3]['generation'] < snapshots['serverOverride']['entries'][3]['generation'] < snapshots['serverNext']['entries'][3]['generation']):
                    raise AssertionError('Actual selected SERVER source/world/generation differs')
                for name in NAMES:
                    if (instance/'config'/name).read_text('utf-8')!='value = 99\n':
                        raise AssertionError('Private selected consumer changed original author config')
                results.append(value)
            report['pathBounds']=reload._path_bounds(work,runtime,actual_java)
            report.update(status='passed',runs=results,twoIndependentPrivateCopies=True,authorConfigInputsUnchanged=True,
                          actualSelectedConfigConsumerConfirmed=True,actualBuiltinCommonFreshAcceptanceConfirmed=True)
    except Exception as error:
        report['failure']=type(error).__name__+': '+str(error);raise
    finally:
        output.write_text(json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2)+'\n',encoding='utf-8')
    print('PASS: genuine registered FML selected config consumers, save/watch/correction and SERVER world binding')
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--java',default=shutil.which('java'));p.add_argument('--output',type=Path,required=True)
    p.add_argument('--artifact-cache',type=Path,default=ROOT/'artifacts/execution-runtime-inputs/consumer');p.add_argument('--runtime-java');p.add_argument('--runtime-artifact-cache',type=Path)
    args=p.parse_args()
    if not args.java:p.error('A JDK 21 java executable is required')
    verify(args.java,args.output,args.artifact_cache,args.runtime_java,args.runtime_artifact_cache)

if __name__=='__main__':main()
