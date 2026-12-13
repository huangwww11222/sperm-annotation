#!/usr/bin/env python3
"""Online source updater for an existing single-worker Docker deployment.

Copy this one file to the server; it reuses scripts/offline_update.py from the
existing checkout for runtime validation, durable backups and recovery. It does
not alter the offline updater's compatibility allowlist or managed deployments.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import uuid
import zipfile


def load_core(deployment):
    spec = importlib.util.spec_from_file_location('source_update_core', deployment / 'scripts/offline_update.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def image_env(text, images):
    lines = [line for line in text.splitlines()
             if not re.match(r'^\s*(?:export\s+)?(?:BACKEND_IMAGE|FRONTEND_IMAGE)\s*=', line)]
    lines.extend(name.upper() + '_IMAGE=' + image for name, image in images.items())
    return '\n'.join(lines) + '\n'


def protected_config(config):
    # A source update may change health checks/build inputs, but must not silently
    # change deployment settings, GPU selection, mounts or process topology.
    keys = ('environment', 'volumes', 'ports', 'deploy', 'command', 'entrypoint',
            'privileged', 'network_mode', 'shm_size', 'user', 'replicas', 'scale')
    return {name: {key: config['services'][name].get(key) for key in keys}
            for name in ('backend', 'frontend')} | {'project': config['name']}


def archive_fingerprint(data):
    records = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for item in archive:
            if item.isfile() and item.name.startswith('backend/app/') and item.name.endswith('.py'):
                records[item.name.removeprefix('backend/')] = hashlib.sha256(archive.extractfile(item).read()).hexdigest()
    if not records:
        raise ValueError('Git 快照没有后端源码')
    return hashlib.sha256(json.dumps(records, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def prepare_frontend_bundle(package, revision, destination, nginx_sha256):
    """Validate a trusted publisher's compiled static files without npm/network."""
    with zipfile.ZipFile(package) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if len(names) != len(set(names)) or len(names) > 10000 or sum(e.file_size for e in entries) > 500 * 1024**2:
            raise ValueError('前端包存在重复文件或超过大小限制')
        manifest_entry = archive.getinfo('manifest.json')
        if manifest_entry.file_size > 1024**2:
            raise ValueError('前端清单过大')
        manifest = json.loads(archive.read(manifest_entry))
        if manifest.get('format') != 'annotation-frontend-dist-v1' or manifest.get('revision') != revision:
            raise ValueError('前端包版本与本次代码提交不一致，请使用同批构建产物')
        files = manifest.get('files', {})
        if not isinstance(files, dict) or set(names) != set(files) | {'manifest.json'}:
            raise ValueError('前端包文件清单不完整')
        if 'dist/index.html' not in files or files.get('nginx.conf') != nginx_sha256:
            raise ValueError('前端入口缺失或 Nginx 配置与源码不一致')
        # Validate everything before writing. Never extract paths from the ZIP.
        for name, checksum in files.items():
            if (name != 'nginx.conf' and not name.startswith('dist/')) or '\\' in name or ':' in name or any(p in ('', '.', '..') for p in name.split('/')):
                raise ValueError('前端包文件路径无效')
            if hashlib.sha256(archive.read(name)).hexdigest() != checksum:
                raise ValueError('前端文件校验失败：' + name)
        destination.mkdir(parents=True)
        for name in files:
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(name))
            # Updates keep secrets/backups private via umask 077, but COPY
            # preserves these public static files' modes inside the image.
            # Nginx workers do not run as root: 0600/0700 causes HTTP 403.
            target.chmod(0o644)
        for directory in [destination, *[p for p in destination.rglob('*') if p.is_dir()]]:
            directory.chmod(0o755)
    (destination / 'Dockerfile').write_text(
        'FROM nginx:1.27-alpine\n'
        'COPY nginx.conf /etc/nginx/conf.d/default.conf\n'
        'COPY dist/ /usr/share/nginx/html/\n'
        'RUN chmod -R a+rX /usr/share/nginx/html && chmod a+r /etc/nginx/conf.d/default.conf\n'
        'EXPOSE 80\n', encoding='utf-8')


def updater_type(core):
    class SourceUpdater(core.Updater):
        def __init__(self, deployment):
            import fcntl
            self.deployment = deployment.resolve()
            core.require((self.deployment / '.env').is_file(), '原部署目录缺少 .env')
            core.require(not (self.deployment / '.offline/state.json').exists()
                         and not (self.deployment / '.offline/pending.json').exists(),
                         '离线托管部署须使用 update-offline.sh')
            core.require('.offline/' not in (self.deployment / '.env').read_text(), '不能接管离线托管配置')
            self.root = self.deployment.parent / (self.deployment.name + '-updates')
            core.require(not self.root.is_symlink(), '更新状态目录不能是符号链接')
            self.root.mkdir(mode=0o700, exist_ok=True)
            os.chmod(self.root, 0o700)
            self.lock = (self.root / 'update.lock').open('a')
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
            self.pending = self.root / 'pending.json'
            self.state_path = self.root / 'state.json'
            (self.root / 'logs').mkdir(exist_ok=True, mode=0o700)
            self.log_path = self.root / 'logs' / (self.stamp + '.log')
            self.log = self.log_path.open('x', encoding='utf-8')
            # Keep the terminal's network route/trust configuration. Dropping
            # HTTPS_PROXY/ALL_PROXY makes Git unexpectedly connect directly,
            # even when git ls-remote works in the caller's shell. Deployment
            # overrides still come only from the project's .env, not the shell.
            network_keys = {'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'}
            command_keys = {'PATH', 'HOME', 'USER', 'LANG', 'LC_ALL', 'TMPDIR', 'SSH_AUTH_SOCK',
                            'SSL_CERT_FILE', 'SSL_CERT_DIR', 'CURL_CA_BUNDLE', 'REQUESTS_CA_BUNDLE',
                            'GIT_SSL_CAINFO', 'GIT_SSL_CAPATH', 'GIT_CONFIG_GLOBAL',
                            'GIT_CONFIG_SYSTEM', 'GIT_CONFIG_NOSYSTEM', 'GIT_CONFIG_COUNT'}
            self.env = {k: v for k, v in os.environ.items()
                        if k in command_keys or k.lower() in network_keys
                        or k.startswith(('DOCKER_', 'GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_'))}
            self.note('日志：' + str(self.log_path))

        def source_compose(self, *args, images=None):
            env = dict(self.env, **(images or {}))
            command = ['docker', 'compose', '--project-directory', str(self.deployment),
                       '--env-file', str(self.deployment / '.env'), *args]
            if args and args[0] == 'build':
                with subprocess.Popen(command, cwd=self.deployment, env=env, stdout=self.log,
                                      stderr=subprocess.STDOUT) as process:
                    try:
                        code = process.wait(timeout=7200)
                    except (Exception, KeyboardInterrupt):
                        process.terminate()
                        try:
                            process.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            process.kill()
                        raise
                core.require(code == 0, '镜像构建失败；旧服务仍运行，详情见本机日志')
                return ''
            return self.run(command, env=env, timeout=7200)

        def fingerprint_ref(self, revision):
            data = subprocess.check_output(['git', 'archive', revision, 'backend/app'], cwd=self.deployment, env=self.env)
            return archive_fingerprint(data)

        def discover_source(self):
            config = json.loads(self.source_compose('config', '--format', 'json'))
            containers = {}
            for name in ('backend', 'frontend'):
                ids = self.source_compose('ps', '-q', name).splitlines()
                core.require(len(ids) == 1, '需要唯一且正在运行的 ' + name + ' 容器')
                c = self.docker_json('inspect', ids[0])[0]
                labels = c['Config']['Labels']
                core.require(c['State']['Running'] and labels['com.docker.compose.project'] == config['name']
                             and Path(labels['com.docker.compose.project.working_dir']).resolve() == self.deployment,
                             '容器不属于当前部署目录或未运行')
                containers[name] = c
            paths = core.validate_runtime(config, containers['backend'], containers['frontend'])
            if paths['mode'] == 'gpu':
                requested = config['services']['backend'].get('deploy', {}).get('resources', {}).get('reservations', {}).get('devices', [])
                actual = containers['backend']['HostConfig'].get('DeviceRequests', [])
                core.require(len(requested) == len(actual) == 1, '仅支持一组 GPU 分配')
                if requested[0].get('device_ids'):
                    core.require(requested[0]['device_ids'] == actual[0].get('DeviceIDs')
                                 and len(requested[0]['device_ids']) == 1, 'GPU UUID 配置与实际单卡分配不一致')
                else:
                    core.require(requested[0].get('count') == actual[0].get('Count') == 1, '只支持单张 GPU')
            for key in ('database', 'storage', 'model'):
                if paths.get(key):
                    p = Path(paths[key])
                    core.require(p != self.root and self.root not in p.parents and p not in self.root.parents,
                                 '模型、业务数据与升级备份目录不得重叠')
            fingerprint = self.run(['docker', 'exec', containers['backend']['Id'], 'python', '-c', core.FINGERPRINT_CODE])
            installed = core.read_json(self.state_path) if self.state_path.exists() else {
                'revision': self.run(['git', 'rev-parse', 'HEAD'])}
            if 'images' in installed:
                core.require(all(installed['images'][name]['id'] == c['Image'] for name, c in containers.items()),
                             '实际镜像与上次部署记录不一致，请先人工核对')
            core.require(self.fingerprint_ref(installed['revision']) == fingerprint,
                         '运行中的后端与记录的 Git 提交不一致；请先人工核对，不能猜测版本')
            installed.setdefault('contract', core.CONTRACT)
            installed.setdefault('images', {name: {'id': c['Image']} for name, c in containers.items()})
            installed.update(backendFingerprint=fingerprint)
            return config, paths, containers, installed

        def snapshot_files(self, backup):
            (backup / 'config').mkdir()
            for name, source in (('.env', self.deployment / '.env'), ('state.json', self.state_path)):
                if source.exists():
                    shutil.copy2(source, backup / 'config' / name)
            shutil.copy2(Path(__file__), backup / 'update_server.py')
            shutil.copy2(Path(core.__file__), backup / 'offline_update.py')

        def restore_files(self, backup):
            # Keep normal source Compose commands pinned to the restored images.
            old = core.read_json(backup / 'old-compose.json')
            images = {name: old['services'][name]['image'] for name in ('backend', 'frontend')}
            core.atomic_write(self.deployment / '.env', image_env(
                (backup / 'config/.env').read_text(encoding='utf-8'), images))
            core.atomic_write(self.state_path, (backup / 'config/state.json').read_text(encoding='utf-8'))
            core.atomic_write(self.root / 'current-compose.json', (backup / 'old-compose.json').read_text(encoding='utf-8'))

        def verify_source_bundle(self, bundle):
            bundle = Path(bundle).resolve()
            core.require(bundle.is_file(), '本地代码包不存在：' + str(bundle))
            self.run(['git', 'bundle', 'verify', str(bundle)])
            return bundle

        def fetch_target(self, git_bundle=None):
            if git_bundle is None:
                self.run(['git', 'fetch', 'origin', 'main'])
            else:
                bundle = self.verify_source_bundle(git_bundle)
                self.note('从已上传代码包读取 main，不连接 GitHub：' + str(bundle))
                self.run(['git', 'fetch', str(bundle), 'refs/heads/main'])
            return self.run(['git', 'rev-parse', 'FETCH_HEAD'])

        def update_source(self, check_only=False, git_bundle=None, frontend_bundle=None):
            core.require(not self.pending.exists(), '上次更新未完成，先用 --recover；不要删除 pending.json')
            core.require(self.run(['git', 'branch', '--show-current']) == 'main', '仅支持 main 分支')
            core.require(not self.run(['git', 'status', '--porcelain', '--untracked-files=no']),
                         '受跟踪文件有未提交修改，请人工保留和处理；脚本不会 reset/stash')
            config, paths, containers, installed = self.discover_source()
            self.idle(containers['backend']['Id'])
            sizes = {k: core.tree_size(paths[k]) for k in ('database', 'storage')}
            space = [(self.root, sum(sizes.values()))] + [(paths[k], sizes[k]) for k in sizes]
            core.check_space(space)
            if git_bundle is not None:
                git_bundle = self.verify_source_bundle(git_bundle)
            if frontend_bundle is not None:
                frontend_bundle = Path(frontend_bundle).resolve()
                core.require(frontend_bundle.is_file(), '前端构建包不存在：' + str(frontend_bundle))
            self.note('当前运行提交：' + installed['revision'] + '；完整数据备份约 %.2f GiB' % (sum(sizes.values()) / 1024**3))
            self.note('已核对原端口、挂载、密钥和 GPU 配置。统计导出/下载是内存任务，请确认使用者均已保存退出。')
            if check_only:
                self.note('预检查通过；未 fetch、构建、停止服务或写入业务数据。')
                return
            # Save the running revision before pulling; failed builds can be retried
            # even when Git HEAD has already advanced but containers have not.
            core.write_json(self.state_path, installed)
            target = self.fetch_target(git_bundle)
            self.run(['git', 'merge-base', '--is-ancestor', installed['revision'], target])
            if target == installed['revision']:
                self.note('服务器已运行该提交，无需重复构建。')
                return
            current_contract = installed['contract']
            target_contract = json.loads(self.run(['git', 'show', target + ':scripts/offline_legacy.json']))['contract']
            core.require(current_contract == target_contract == core.CONTRACT, '兼容契约发生变化，需专门迁移')
            backup = self.root / 'backups' / self.stamp
            backup.mkdir(parents=True, mode=0o700)
            old_images = {name: {'id': c['Image']} for name, c in containers.items()}
            old = core.freeze_compose(config, old_images)
            self.save_compose(backup / 'old-compose.json', old)
            self.snapshot_files(backup)
            # Copy the actual source Compose files too, including the custom GPU file.
            files = containers['backend']['Config']['Labels']['com.docker.compose.project.config_files'].split(',')
            for index, filename in enumerate(files):
                shutil.copy2(filename, backup / 'config' / ('compose-' + str(index) + Path(filename).suffix))
            core.write_json(backup / 'transaction.json', {'paths': paths, 'from': installed, 'to': target})
            for name, c in containers.items():
                self.run(['docker', 'image', 'tag', c['Image'], config['name'] + '-backup:' + name + '-' + self.stamp.lower()])
            self.run(['git', 'merge', '--ff-only', target])
            candidate_config = json.loads(self.source_compose('config', '--format', 'json'))
            core.require(protected_config(config) == protected_config(candidate_config),
                         '新源码改变了运行环境/端口/挂载/GPU等配置；旧服务仍运行，请人工核对')
            self.run(['python3', 'scripts/check_repository.py'])
            image_names = {name: config['name'] + '-' + name + ':git-' + target[:12] + '-' + self.stamp.lower()
                           for name in ('backend', 'frontend')}
            build_env = {name.upper() + '_IMAGE': image for name, image in image_names.items()}
            self.note('构建前后端镜像（不加 --pull）；旧服务继续运行。构建输出写入上述日志，首次下载依赖可能较久。')
            if frontend_bundle is None:
                self.source_compose('build', 'backend', 'frontend', images=build_env)
            else:
                nginx = subprocess.check_output(['git', 'show', target + ':frontend/nginx.conf'], cwd=self.deployment, env=self.env)
                context = backup / 'frontend-build'
                prepare_frontend_bundle(frontend_bundle, target, context, hashlib.sha256(nginx).hexdigest())
                self.note('使用本地编译的前端包；服务器跳过 Node/npm，仅基于已有 Nginx 构建前端镜像。')
                self.source_compose('build', 'backend', images=build_env)
                self.run(['docker', 'build', '--pull=false', '-t', image_names['frontend'], str(context)], timeout=7200)
            images = {name: {'id': self.docker_json('image', 'inspect', tag)[0]['Id']} for name, tag in image_names.items()}
            candidate = core.freeze_compose(candidate_config, images)
            self.save_compose(backup / 'candidate-compose.json', candidate)
            # Preflight executes no app startup/migrations and keeps frontend closed.
            self.compose(backup / 'candidate-compose.json', 'run', '--rm', '--no-deps', '--pull', 'never',
                         '--entrypoint', 'python', 'backend', '-m', 'app.deployment_check')
            core.check_space(space)
            core.require((self.deployment / '.env').read_bytes() == (backup / 'config/.env').read_bytes(),
                         '构建期间 .env 被其他操作修改；停止更新')
            core.require(protected_config(json.loads(self.source_compose('config', '--format', 'json')))
                         == protected_config(candidate_config), '构建期间 Compose 配置发生变化；停止更新')
            phase = 'stopping'
            core.write_json(self.pending, {'backup': self.stamp, 'phase': phase})
            try:
                self.note('停止页面入口，确认追踪及训练导出空闲，然后停后端并完整备份…')
                self.compose(backup / 'old-compose.json', 'stop', 'frontend')
                self.idle(containers['backend']['Id'])
                self.compose(backup / 'old-compose.json', 'stop', 'backend')
                core.require(not self.docker_json('inspect', containers['backend']['Id'])[0]['State']['Running'], '后端未停止')
                # Recount after gating writes so uploads during the build cannot
                # make the earlier free-space estimate stale.
                sizes = {k: core.tree_size(paths[k]) for k in ('database', 'storage')}
                core.check_space([(self.root, sum(sizes.values()))] + [(paths[k], sizes[k]) for k in sizes])
                self.backup_data(backup, paths)
                phase = 'switching'
                core.write_json(self.pending, {'backup': self.stamp, 'phase': phase})
                self.start(backup / 'candidate-compose.json', 'backend')
                cid = self.compose(backup / 'candidate-compose.json', 'ps', '-q', 'backend')
                fingerprint = self.run(['docker', 'exec', cid, 'python', '-c', core.FINGERPRINT_CODE])
                core.require(fingerprint == self.fingerprint_ref(target), '新镜像后端源码与目标提交不一致')
                self.start(backup / 'candidate-compose.json', 'frontend')
                self.health(backup / 'candidate-compose.json')
                core.atomic_write(self.deployment / '.env', image_env(
                    (backup / 'config/.env').read_text(encoding='utf-8'), image_names))
                self.save_compose(self.root / 'current-compose.json', candidate)
                core.write_json(self.state_path, {'revision': target, 'contract': core.CONTRACT, 'backendFingerprint': fingerprint,
                                                  'backup': self.stamp, 'images': images})
                self.pending.unlink()
                core.sync_directory(self.root)
            except (Exception, KeyboardInterrupt):
                self.note('切换未完成，恢复升级前镜像；若新后端已启动，将恢复同批数据并保留恢复前副本。')
                try:
                    self.resume_old(backup, phase)
                except Exception as error:
                    self.note('自动恢复未完成：' + str(error) + '；保留数据并执行 --recover')
                raise
            self.note('更新完成：' + target + '\n备份：' + str(backup))
            self.note('请 Ctrl+F5，核对原数据，并用真实视频验证追踪与导出。健康检查不等于 GPU 推理验收。')
    return SourceUpdater


def main():
    parser = argparse.ArgumentParser(description='3090 服务器源码更新：构建、停写备份、切换及失败恢复')
    parser.add_argument('--deployment', type=Path, default=Path('/data2/huangyongyang/sperm-annotation'))
    parser.add_argument('--git-bundle', type=Path, help='从上传的 Git bundle 的 main 更新，跳过访问 GitHub')
    parser.add_argument('--frontend-bundle', type=Path, help='同提交的已编译前端 ZIP；服务器跳过 npm 安装和前端编译')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true', help='只检查当前部署和空间，不联网更新')
    modes.add_argument('--recover', action='store_true', help='恢复中断更新；会恢复同批旧数据，保留当前数据副本')
    args = parser.parse_args()
    if args.recover and (args.git_bundle or args.frontend_bundle):
        parser.error('--recover 不使用新代码包，请去掉 --git-bundle/--frontend-bundle')
    if sys.platform != 'linux':
        parser.error('请将此文件传到 Linux 服务器后执行')
    os.umask(0o077)
    try:
        # Recovery uses the exact helper saved with the pending transaction.
        root = args.deployment.resolve().parent / (args.deployment.name + '-updates')
        if args.recover and (root / 'pending.json').exists():
            pending = json.loads((root / 'pending.json').read_text())
            backup = root / 'backups' / pending['backup']
            spec = importlib.util.spec_from_file_location('source_update_core', backup / 'offline_update.py')
            core = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(core)
        else:
            core = load_core(args.deployment.resolve())
        updater = updater_type(core)(args.deployment)
        if args.recover:
            updater.recover()
        else:
            updater.update_source(args.check, args.git_bundle, args.frontend_bundle)
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print('更新未完成：' + str(error), file=sys.stderr)
        print('请查看上方本机日志；不要删除备份、pending.json 或对业务目录执行 git clean。', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
