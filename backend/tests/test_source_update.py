"""Source upgrade transactions on isolated files, with Docker/Git simulated."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
from .test_offline_update import updater, runtime

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('source_update_test', ROOT / 'scripts/update_server.py')
source = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source)


@pytest.fixture
def transaction(updater, runtime, tmp_path, monkeypatch):
    # sqlite's context manager commits but does not close the fixture connection;
    # collect it before exercising directory renames on Windows.
    import gc
    gc.collect()
    config, backend, frontend, paths = runtime
    cls = source.updater_type(updater)
    agent = cls.__new__(cls)  # No platform lock, real Docker or business paths.
    agent.deployment = tmp_path / 'checkout'
    agent.deployment.mkdir()
    agent.root = tmp_path / 'updates'
    agent.root.mkdir()
    agent.state_path = agent.root / 'state.json'
    agent.pending = agent.root / 'pending.json'
    agent.stamp = 'test-update'
    agent.env = {}
    env = 'JWT_SECRET=keep-literal-secret\nCOMPOSE_FILE=compose.yaml,custom-gpu.yaml\nHEAD_DETECTOR_DEVICE=cuda:0\n'
    (agent.deployment / '.env').write_text(env)
    custom = agent.deployment / 'custom-gpu.yaml'
    custom.write_text('fixture original GPU configuration')
    backend['Config']['Labels']['com.docker.compose.project.config_files'] = str(custom)
    (Path(paths['storage']) / 'video.bin').write_bytes(b'old video')
    events = []
    state = {'fail': None, 'dirty': False, 'drift': False}

    def atomic(path, text):
        Path(path).parent.mkdir(exist_ok=True, parents=True)
        Path(path).write_text(text, encoding='utf-8')

    monkeypatch.setattr(updater, 'atomic_write', atomic)
    monkeypatch.setattr(updater, 'sync_tree', lambda p: None)
    monkeypatch.setattr(updater, 'sync_directory', lambda p: None)
    monkeypatch.setattr(updater, 'check_space', lambda p: None)
    monkeypatch.setattr(agent, 'note', lambda message: events.append(('note', message)))
    monkeypatch.setattr(agent, 'discover_source', lambda: (
        deepcopy(config), paths, {'backend': backend, 'frontend': frontend},
        {'revision': 'a'*40, 'contract': updater.CONTRACT, 'backendFingerprint': 'old'}))

    def run(args, **kwargs):
        events.append(('run', args))
        if args[:2] == ['git', 'fetch'] and state['fail'] == 'fetch': raise RuntimeError('Git network timeout')
        if args[:2] == ['git', 'branch']: return 'main'
        if args[:2] == ['git', 'status']: return ' M file.py' if state['dirty'] else ''
        if args[:2] == ['git', 'rev-parse']: return 'b'*40
        if args[:2] == ['git', 'show']: return json.dumps({'contract': updater.CONTRACT})
        if args[:2] == ['docker', 'exec']: return 'new-fingerprint'
        return ''

    def source_compose(*args, **kwargs):
        events.append(('source', args))
        if args[0] == 'config':
            result = deepcopy(config)
            if state['drift']: result['services']['backend']['environment']['SAM3_DEVICE'] = 'cpu'
            return json.dumps(result)
        if args[0] == 'build' and state['fail'] == 'build': raise RuntimeError('build failed')
        return ''

    def compose(file, *args):
        events.append(('compose', args))
        if args[0] == 'ps': return 'backend-cid'
        if args[0] == 'exec': return '{"ok":true}'
        if args[0] == 'up' and 'candidate' in str(file) and args[-1] == 'backend':
            if state['fail'] == 'startup':
                (Path(paths['storage']) / 'video.bin').write_bytes(b'new partial data')
                raise RuntimeError('startup failed')
        return ''

    def docker_json(*args):
        if args[:2] == ('image', 'inspect'): return [{'Id': 'sha256:'+'c'*64}]
        return [{'State': {'Running': False}}]

    def idle(cid):
        events.append(('idle', cid))
        if state['fail'] == 'busy': raise RuntimeError('AI busy')

    def backup(backup, paths):
        events.append(('backup', str(backup)))
        if state['fail'] == 'backup': raise RuntimeError('backup disk full')
        for key in ('database', 'storage'):
            shutil.copytree(paths[key], backup / key)

    monkeypatch.setattr(agent, 'run', run)
    monkeypatch.setattr(agent, 'source_compose', source_compose)
    monkeypatch.setattr(agent, 'compose', compose)
    monkeypatch.setattr(agent, 'docker_json', docker_json)
    monkeypatch.setattr(agent, 'idle', idle)
    monkeypatch.setattr(agent, 'fingerprint_ref', lambda ref: 'new-fingerprint')
    monkeypatch.setattr(agent, 'backup_data', backup)
    return agent, events, state, paths, custom


def test_success_builds_before_stopping_and_preserves_data_and_gpu(transaction):
    agent, events, state, paths, custom = transaction
    agent.update_source()
    build = next(i for i,e in enumerate(events) if e == ('source', ('build','backend','frontend')))
    stop = next(i for i,e in enumerate(events) if e == ('compose', ('stop','frontend')))
    assert build < stop
    assert (Path(paths['storage'])/'video.bin').read_bytes() == b'old video'
    assert (agent.root/'backups/test-update/storage/video.bin').read_bytes() == b'old video'
    assert custom.read_text() == 'fixture original GPU configuration'
    env = (agent.deployment/'.env').read_text()
    assert 'HEAD_DETECTOR_DEVICE=cuda:0' in env and 'JWT_SECRET=keep-literal-secret' in env
    assert 'BACKEND_IMAGE=hospital-fixture-backend:git-' in env
    assert json.loads(agent.state_path.read_text())['revision'] == 'b'*40
    assert not agent.pending.exists()


@pytest.mark.parametrize('failure', ['dirty','drift','build','busy','fetch'])
def test_preflight_and_build_failures_leave_service_running(transaction, failure):
    agent, events, state, paths, custom = transaction
    state[failure if failure in ('dirty','drift') else 'fail'] = True if failure in ('dirty','drift') else failure
    with pytest.raises(RuntimeError): agent.update_source()
    assert not any(e[0]=='compose' and e[1][0]=='stop' for e in events)
    assert not agent.pending.exists()
    assert (Path(paths['storage'])/'video.bin').read_bytes() == b'old video'


@pytest.mark.parametrize('failure', ['backup', 'startup'])
def test_failure_restores_old_images_and_matching_data(transaction, failure):
    agent, events, state, paths, custom = transaction
    state['fail'] = failure
    with pytest.raises(RuntimeError): agent.update_source()
    assert not agent.pending.exists(), [e for e in events if e[0] == 'note']
    assert (Path(paths['storage'])/'video.bin').read_bytes() == b'old video'
    assert 'BACKEND_IMAGE=sha256:'+'a'*64 in (agent.deployment/'.env').read_text()
    if failure == 'startup':
        assert (Path(paths['storage']+'.before-restore-test-update')/'video.bin').read_bytes() == b'new partial data'


def test_pending_transaction_blocks_another_update(transaction):
    agent, events, state, paths, custom = transaction
    agent.pending.write_text('{"backup":"previous","phase":"switching"}')
    with pytest.raises(RuntimeError, match='先用 --recover'): agent.update_source()
    assert events == []


def test_interrupted_recovery_preserves_pending_and_can_be_retried(transaction, monkeypatch):
    agent, events, state, paths, custom = transaction
    state['fail'] = 'startup'
    resume = agent.resume_old
    def interrupted(*args):
        raise OSError('temporary Docker outage')
    monkeypatch.setattr(agent, 'resume_old', interrupted)
    with pytest.raises(RuntimeError, match='startup failed'):
        agent.update_source()
    assert agent.pending.exists()
    assert (Path(paths['storage'])/'video.bin').read_bytes() == b'new partial data'
    monkeypatch.setattr(agent, 'resume_old', resume)
    agent.recover()
    assert not agent.pending.exists()
    assert (Path(paths['storage'])/'video.bin').read_bytes() == b'old video'
    assert (Path(paths['storage']+'.before-restore-test-update')/'video.bin').read_bytes() == b'new partial data'


def test_check_does_not_fetch_build_or_stop(transaction):
    agent, events, state, paths, custom = transaction
    agent.update_source(check_only=True)
    assert not any(e[0] == 'source' for e in events)
    assert not any(e[0] == 'compose' for e in events)
    assert not agent.state_path.exists()


def test_image_override_keeps_secrets_and_custom_compose():
    text='JWT_SECRET=literal$secret\nCOMPOSE_FILE=compose.yaml,custom.yaml\nexport BACKEND_IMAGE=old\n'
    result=source.image_env(text, {'backend':'new:1','frontend':'new:2'})
    assert 'JWT_SECRET=literal$secret\n' in result
    assert 'COMPOSE_FILE=compose.yaml,custom.yaml\n' in result
    assert result.count('BACKEND_IMAGE=') == 1


@pytest.mark.parametrize('actual_gpu', ['GPU-selected', 'GPU-other'])
def test_discovery_checks_actual_gpu_and_existing_mounts(transaction, runtime, monkeypatch, actual_gpu):
    agent, events, state, paths, custom = transaction
    config, backend, frontend, _ = runtime
    config['services']['backend']['deploy']['resources']['reservations']['devices'] = [
        {'driver':'nvidia','device_ids':['GPU-selected'],'capabilities':['gpu']}]
    backend['HostConfig']['DeviceRequests'] = [
        {'Driver':'nvidia','DeviceIDs':[actual_gpu],'Capabilities':[['gpu']]}]
    for c in (backend, frontend):
        c['Config']['Labels']['com.docker.compose.project.working_dir'] = str(agent.deployment)
    monkeypatch.setattr(agent, 'source_compose', lambda *args, **kwargs:
        json.dumps(config) if args[0]=='config' else args[-1]+'-cid')
    monkeypatch.setattr(agent, 'docker_json', lambda *args:
        [backend if args[-1]=='backend-cid' else frontend])
    discover = type(agent).discover_source.__get__(agent)
    if actual_gpu == 'GPU-other':
        with pytest.raises(RuntimeError, match='GPU UUID'): discover()
    else:
        _, discovered_paths, _, installed = discover()
        assert discovered_paths == paths
        assert installed['images']['backend']['id'] == backend['Image']


@pytest.mark.parametrize('proxy_key', ['https_proxy', 'HTTPS_PROXY', 'http_proxy', 'HTTP_PROXY', 'all_proxy', 'ALL_PROXY'])
def test_updater_passes_terminal_network_settings_to_child_process(updater, tmp_path, monkeypatch, proxy_key):
    # Use the real constructor and a real subprocess; only the POSIX lock is
    # faked on Windows. No Docker, network access, or business files are used.
    monkeypatch.setitem(sys.modules, 'fcntl', SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=lambda *args: None))
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    (checkout / '.env').write_text('COMPOSE_FILE=compose.yaml\n')
    monkeypatch.setenv(proxy_key, 'http://127.0.0.1:43127')
    monkeypatch.setenv('NO_PROXY', 'localhost,127.0.0.1,backend')
    monkeypatch.setenv('GIT_SSL_CAINFO', '/fixture/trusted-ca.pem')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', '/fixture/gitconfig')
    monkeypatch.setenv('COMPOSE_FILE', '/wrong/project.yaml')
    monkeypatch.setenv('BACKEND_IMAGE', 'wrong:backend')
    agent = source.updater_type(updater)(checkout)
    try:
        code = 'import os,json,sys; print(json.dumps({k:os.environ.get(k) for k in sys.argv[1:]}))'
        keys = [proxy_key, 'NO_PROXY', 'GIT_SSL_CAINFO', 'GIT_CONFIG_GLOBAL', 'COMPOSE_FILE', 'BACKEND_IMAGE']
        result = subprocess.check_output([sys.executable, '-c', code, *keys], env=agent.env, text=True)
        received = json.loads(result)
        assert received[proxy_key] == 'http://127.0.0.1:43127'
        assert received['NO_PROXY'] == 'localhost,127.0.0.1,backend'
        assert received['GIT_SSL_CAINFO'] == '/fixture/trusted-ca.pem'
        assert received['GIT_CONFIG_GLOBAL'] == '/fixture/gitconfig'
        assert received['COMPOSE_FILE'] is None and received['BACKEND_IMAGE'] is None
    finally:
        agent.log.close()
        agent.lock.close()


def test_uploaded_bundle_update_never_fetches_from_origin(transaction, tmp_path):
    agent, events, state, paths, custom = transaction
    bundle = tmp_path / 'uploaded.bundle'
    bundle.write_bytes(b'Git bundle simulated in transaction test')
    agent.update_source(git_bundle=bundle)
    commands = [e[1] for e in events if e[0]=='run']
    assert ['git', 'bundle', 'verify', str(bundle)] in commands
    assert ['git', 'fetch', str(bundle), 'refs/heads/main'] in commands
    assert ['git', 'fetch', 'origin', 'main'] not in commands
    assert (Path(paths['storage'])/'video.bin').read_bytes() == b'old video'


def test_missing_bundle_does_not_build_or_stop(transaction, tmp_path):
    agent, events, state, paths, custom = transaction
    with pytest.raises(RuntimeError, match='代码包不存在'):
        agent.update_source(git_bundle=tmp_path/'missing.bundle')
    assert not any(e[0]=='compose' for e in events)
    assert not agent.pending.exists()


def test_real_incremental_bundle_fetch_with_unreachable_origin(updater, tmp_path):
    repository = tmp_path/'publisher'
    server = tmp_path/'server'
    def git(args, cwd):
        return subprocess.check_output(['git', *args], cwd=cwd, text=True, stderr=subprocess.PIPE).strip()
    repository.mkdir()
    git(['init','-b','main'],repository)
    git(['config','user.name','Update Test'],repository)
    git(['config','user.email','update-test@example.invalid'],repository)
    (repository/'source.txt').write_text('old')
    git(['add','.'],repository)
    git(['commit','-m','base'],repository)
    base=git(['rev-parse','HEAD'],repository)
    git(['clone','--no-hardlinks',str(repository),str(server)],tmp_path)
    (repository/'source.txt').write_text('new')
    git(['commit','-am','new version'],repository)
    target=git(['rev-parse','HEAD'],repository)
    bundle=tmp_path/'incremental.bundle'
    git(['bundle','create',str(bundle),'main','^'+base],repository)
    git(['remote','set-url','origin','https://unreachable.example.invalid/repo.git'],server)
    agent=source.updater_type(updater).__new__(source.updater_type(updater))
    agent.run=lambda args: subprocess.check_output(args,cwd=server,text=True,stderr=subprocess.PIPE).strip()
    agent.note=lambda message:None
    assert agent.fetch_target(bundle)==target
    assert git(['rev-parse','HEAD'],server)==base  # Fetch never switches running code itself.
    git(['merge','--ff-only',target],server)
    assert (server/'source.txt').read_text()=='new'
    broken=tmp_path/'broken.bundle'
    broken.write_bytes(b'corrupt bundle')
    with pytest.raises(subprocess.CalledProcessError):agent.fetch_target(broken)
    assert git(['rev-parse','HEAD'],server)==target


def frontend_zip(tmp_path, revision='b'*40, extra=None, corrupt=False):
    import hashlib
    import zipfile
    files={'nginx.conf': b'fixture nginx config', 'dist/index.html': b'<div id="app"></div>',
           'dist/assets/app.js': b'console.log("fixture")'}
    files.update(extra or {})
    manifest={'format':'annotation-frontend-dist-v1','revision':revision,
              'files':{name:hashlib.sha256(data).hexdigest() for name,data in files.items()}}
    if corrupt:manifest['files']['dist/assets/app.js']='0'*64
    package=tmp_path/'frontend.zip'
    with zipfile.ZipFile(package,'w') as z:
        z.writestr('manifest.json',json.dumps(manifest))
        for name,data in files.items():z.writestr(name,data)
    return package,hashlib.sha256(files['nginx.conf']).hexdigest()


def test_compiled_frontend_update_skips_npm_and_preserves_data(transaction, tmp_path, monkeypatch):
    agent,events,state,paths,custom=transaction
    package,_=frontend_zip(tmp_path)
    monkeypatch.setattr(source.subprocess,'check_output',lambda *args,**kwargs:b'fixture nginx config')
    agent.update_source(frontend_bundle=package)
    builds=[e for e in events if e[0]=='source' and e[1][0]=='build']
    assert builds==[('source',('build','backend'))]
    docker_builds=[e[1] for e in events if e[0]=='run' and e[1][:2]==['docker','build']]
    assert len(docker_builds)==1
    dockerfile=Path(docker_builds[0][-1])/'Dockerfile'
    text=dockerfile.read_text()
    assert text.startswith('FROM nginx:1.27-alpine\n') and 'npm' not in text and 'node:' not in text
    assert (Path(paths['storage'])/'video.bin').read_bytes()==b'old video'


@pytest.mark.parametrize('fault',['revision','hash','nginx','path'])
def test_bad_compiled_frontend_rejected_before_writing(tmp_path,fault):
    package,nginx_hash=frontend_zip(tmp_path,revision='c'*40 if fault=='revision' else 'b'*40,
        corrupt=fault=='hash',extra={'dist/../escape':b'bad'} if fault=='path' else None)
    dest=tmp_path/'context'
    with pytest.raises(ValueError):
        source.prepare_frontend_bundle(package,'b'*40,dest,'0'*64 if fault=='nginx' else nginx_hash)
    assert not dest.exists()


def test_frontend_static_files_are_readable_under_private_update_umask(tmp_path, monkeypatch):
    import os
    import stat
    package,nginx_hash=frontend_zip(tmp_path)
    dest=tmp_path/'context'
    chmod_calls={}
    original_chmod=Path.chmod
    def chmod(path, mode, **kwargs):
        chmod_calls[path]=mode
        return original_chmod(path, mode, **kwargs)
    monkeypatch.setattr(Path,'chmod',chmod)
    previous=os.umask(0o077)
    try:
        source.prepare_frontend_bundle(package,'b'*40,dest,nginx_hash)
    finally:
        os.umask(previous)
    for directory in (dest,dest/'dist',dest/'dist/assets'):
        assert chmod_calls.get(directory)==0o755
        if os.name=='posix': assert stat.S_IMODE(directory.stat().st_mode)==0o755
    for file in (dest/'nginx.conf',dest/'dist/index.html',dest/'dist/assets/app.js'):
        assert chmod_calls.get(file)==0o644
        if os.name=='posix': assert stat.S_IMODE(file.stat().st_mode)==0o644
