"""Real temporary file moves/backup/recovery; Docker and Linux locks simulated."""
import base64
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest
from .test_offline_update import updater, runtime

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('sperm_root_migration_test',ROOT/'scripts/migrate_sperm_root.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


@pytest.fixture
def migration(tmp_path,monkeypatch,updater,runtime):
    import io
    config,backend,frontend,_=deepcopy(runtime)
    base=tmp_path/'huangyongyang';base.mkdir()
    app=base/'sperm-annotation';app.mkdir()
    (app/'.git').mkdir()
    data=base/'sperm-annotation-data'
    database=data/'database';storage=data/'storage';database.mkdir(parents=True);storage.mkdir()
    connection=sqlite3.connect(database/'app.db');connection.execute('CREATE TABLE keep(v TEXT)');connection.execute("INSERT INTO keep VALUES('original')");connection.commit();connection.close()
    (storage/'video').write_bytes(b'original video')
    model=base/'sperm-annotation-models/sam3-local';model.mkdir(parents=True)
    (model/'weight').write_bytes(b'fixture model')
    updates=base/'sperm-annotation-updates';updates.mkdir()
    (updates/'current-compose.json').write_text('{}')
    (updates/'state.json').write_text('{"version":"keep"}')
    (base/'sperm_yolo26').mkdir();(base/'sperm_yolo26/train.py').write_text('unchanged training source')
    (base/'other-project').mkdir();(base/'other-project/keep').write_bytes(b'not sperm')
    paths={'database':str(database),'storage':str(storage),'model':str(model),'mode':'gpu'}
    for container in (backend,frontend):
        container['Config']['Labels']['com.docker.compose.project.working_dir']=str(app)
    for volume,key in zip(config['services']['backend']['volumes'],('database','storage','model')):
        volume['source']=paths[key]
    backend['Mounts']=[{'Type':'bind','Source':v['source'],'Destination':v['target'],'RW':not v.get('read_only',False)} for v in config['services']['backend']['volumes']]
    config['services']['backend']['deploy']['resources']['reservations']['devices']=[{'driver':'nvidia','device_ids':['GPU-selected'],'capabilities':['gpu']}]
    backend['HostConfig']['DeviceRequests']=[{'Driver':'nvidia','DeviceIDs':['GPU-selected'],'Capabilities':[['gpu']]}]
    env='APP_DATA_ROOT='+str(data)+'\nSAM3_MODEL_HOST_PATH='+str(model)+'\nCOMPOSE_FILE=compose.yaml\n'
    (app/'.env').write_text(env)
    (app/'compose.yaml').write_text('fixture unchanged yaml')
    state={'failure':None,'busy_after_gate':False,'idle_calls':0,'live':True,'extra_container':False}
    events=[]
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace(LOCK_EX=1,LOCK_NB=2,flock=lambda *args:None))
    # Linux allows rename with an open lock file. Windows does not; model the
    # Linux lock with an in-memory handle while retaining real data-directory moves.
    original_open=Path.open
    def open_file(path,*args,**kwargs):
        if path.name=='update.lock' and args and args[0]=='a':return io.StringIO()
        return original_open(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',open_file)
    monkeypatch.setattr(m,'active_host_processes',lambda moves:[])
    def atomic(path,text):
        with Path(path).open('w',encoding='utf-8',newline='\n') as out:out.write(text)
    monkeypatch.setattr(updater,'atomic_write',atomic)
    monkeypatch.setattr(updater,'sync_tree',lambda p:None)
    monkeypatch.setattr(updater,'check_space',lambda p:None)
    agent=m.migration_type(updater)(base)

    def run(args,**kwargs):
        events.append(('run',args))
        if args[:3]==['docker','ps','-aq']:return 'backend-cid\nfrontend-cid'
        if args[-3:]==['config','--format','json']:
            result=deepcopy(config)
            if agent.deployment!=app:
                result=m.relocate(result,[(str(base/name),str(base/'sperm'/name)) for name in m.DIRECTORIES])
                if state['failure']=='config':result['services']['backend']['environment']['SAM3_DEVICE']='cpu'
            return json.dumps(result)
        if args[-3:]==['ps','-q','backend']:return 'backend-cid'
        if args[-3:]==['ps','-q','frontend']:return 'frontend-cid'
        return ''

    def docker_json(*args):
        b=deepcopy(backend);b['State']['Running']=state['live']
        if len(args)>2:
            extra=[{'Id':'other','Name':'other-project','Mounts':[{'Source':str(model)}]}] if state['extra_container'] else []
            return [b,frontend,*extra]
        return [b if args[-1]=='backend-cid' else frontend]

    def compose(file,*args):
        events.append(('compose',args))
        if args==('ps','-q','backend'):return 'backend-cid'
        if args[0]=='stop' and 'backend' in args[1:]:state['live']=False
        return ''

    def idle(cid):
        state['idle_calls']+=1
        if state['busy_after_gate'] and state['idle_calls']>=3:raise RuntimeError('newly queued job')

    original_start=agent.start
    def start(file,*services):
        events.append(('start',Path(file).name,services))
        if Path(file).name=='new-compose.json' and state['failure']=='startup':
            (base/'sperm/sperm-annotation-data/storage/video').write_bytes(b'new data before failure')
            raise RuntimeError('injected new start failure')
        if 'backend' in services:state['live']=True
    monkeypatch.setattr(agent,'run',run)
    monkeypatch.setattr(agent,'docker_json',docker_json)
    monkeypatch.setattr(agent,'compose',compose)
    monkeypatch.setattr(agent,'idle',idle)
    monkeypatch.setattr(agent,'start',start)
    monkeypatch.setattr(agent,'health',lambda file:None)
    return agent,base,state,events,env


def test_migration_success_preserves_data_images_and_unrelated_project(migration):
    agent,base,state,events,env=migration
    agent.apply()
    new=base/'sperm'
    assert not (base/'sperm-annotation').exists()
    assert (new/'sperm-annotation-data/storage/video').read_bytes()==b'original video'
    assert (new/'sperm_yolo26/train.py').read_text()=='unchanged training source'
    assert (base/'other-project/keep').read_bytes()==b'not sperm'
    assert str(new/'sperm-annotation-data') in (new/'sperm-annotation/.env').read_text()
    assert json.loads(agent.journal.read_text())['phase']=='complete'
    config=json.loads((agent.root/'new-compose.json').read_text())
    assert config['services']['backend']['image']=='sha256:'+'a'*64
    assert config['services']['backend']['deploy']['resources']['reservations']['devices'][0]['device_ids']==['GPU-selected']


@pytest.mark.parametrize('failure',['config','startup'])
def test_migration_failure_restores_old_paths_and_same_batch_data(migration,failure):
    agent,base,state,events,env=migration
    state['failure']=failure
    with pytest.raises(RuntimeError):agent.apply()
    assert (base/'sperm-annotation/.env').read_text()==env
    assert (base/'sperm-annotation-data/storage/video').read_bytes()==b'original video'
    assert json.loads(agent.journal.read_text())['phase']=='restored'
    if failure=='startup':
        assert (agent.root/'before-recovery-storage/video').read_bytes()==b'new data before failure'


def test_other_container_reference_blocks_before_moving(migration):
    agent,base,state,events,env=migration
    state['extra_container']=True
    with pytest.raises(RuntimeError,match='其他容器'):agent.discover()
    assert not any(e[0]=='compose' for e in events)
    assert (base/'sperm-annotation').is_dir()


def test_queued_task_during_gating_is_not_killed_by_recovery(migration):
    agent,base,state,events,env=migration
    state['busy_after_gate']=True
    with pytest.raises(RuntimeError,match='queued'):agent.apply()
    assert state['live']
    assert not any(e[0]=='compose' and e[1][0]=='stop' and 'backend' in e[1][1:] for e in events)
    assert json.loads(agent.journal.read_text())['phase']=='restored'


def test_existing_destination_does_not_overwrite(migration):
    agent,base,state,events,env=migration
    target=base/'sperm/sperm_yolo26';target.mkdir(parents=True)
    (target/'keep').write_bytes(b'keep')
    with pytest.raises(ValueError,match='禁止覆盖'):agent.discover()
    assert (target/'keep').read_bytes()==b'keep'


def test_virtual_environment_blocks_unsafe_directory_move(migration):
    agent,base,state,events,env=migration
    marker=base/'sperm_yolo26/.venv/pyvenv.cfg'
    marker.parent.mkdir();marker.write_text('home = /old/path')
    with pytest.raises(RuntimeError,match='虚拟环境'):agent.discover()
    assert (base/'sperm_yolo26/train.py').exists()
    assert not any(e[0]=='compose' for e in events)


def test_partial_directory_move_failure_restores_mixed_paths(migration,monkeypatch):
    agent,base,state,events,env=migration
    rename=Path.rename
    def fail_once(path,target):
        if path==base/'sperm-annotation-models':raise OSError('injected rename failure')
        return rename(path,target)
    monkeypatch.setattr(Path,'rename',fail_once)
    with pytest.raises(OSError,match='rename failure'):agent.apply()
    assert (base/'sperm-annotation/.env').read_text()==env
    assert (base/'sperm-annotation-data/storage/video').read_bytes()==b'original video'
    assert (base/'sperm-annotation-models/sam3-local/weight').read_bytes()==b'fixture model'
    assert json.loads(agent.journal.read_text())['phase']=='restored'


def test_interrupted_auto_recovery_can_be_retried(migration,monkeypatch):
    agent,base,state,events,env=migration
    state['failure']='startup'
    recover=agent.recover
    def temporary_failure():raise OSError('temporary Docker unavailable')
    monkeypatch.setattr(agent,'recover',temporary_failure)
    with pytest.raises(RuntimeError,match='start failure'):agent.apply()
    assert json.loads(agent.journal.read_text())['phase']=='starting'
    assert (base/'sperm/sperm-annotation-data/storage/video').read_bytes()==b'new data before failure'
    monkeypatch.setattr(agent,'recover',recover)
    agent.recover()
    assert (base/'sperm-annotation-data/storage/video').read_bytes()==b'original video'
    assert json.loads(agent.journal.read_text())['phase']=='restored'


def test_relocation_is_prefix_bounded_and_keeps_literal_secrets():
    moves=[('/old/sperm-annotation','/new/sperm/sperm-annotation')]
    assert m.relocate('/old/sperm-annotation-data',moves)=='/old/sperm-annotation-data'
    assert m.relocate('/old/sperm-annotation/work/file',moves)=='/new/sperm/sperm-annotation/work/file'
    text='JWT_SECRET=keep$literal\nAPP_DIR=/old/sperm-annotation\nOTHER=/old/sperm-annotation-extra\n'
    replaced=m.relocate_text(text,moves)
    assert 'JWT_SECRET=keep$literal' in replaced and 'OTHER=/old/sperm-annotation-extra' in replaced
    env='JWT_SECRET=/old/sperm-annotation\nAPP_DATA_ROOT="/old/sperm-annotation/data"\n'
    result=m.relocate_env(env,moves)
    assert 'JWT_SECRET=/old/sperm-annotation\n' in result
    assert 'APP_DATA_ROOT="/new/sperm/sperm-annotation/data"' in result
    config={'environment':{'JWT_SECRET':'/old/sperm-annotation'},'volumes':[{'source':'/old/sperm-annotation/data'}]}
    result=m.relocate(config,moves)
    assert result['environment']['JWT_SECRET']=='/old/sperm-annotation'
    assert result['volumes'][0]['source']=='/new/sperm/sperm-annotation/data'
