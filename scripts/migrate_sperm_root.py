#!/usr/bin/env python3
"""Move this installation beneath <user-dir>/sperm without changing images.

Linux only; --check is read-only. Uses the existing project's offline_update.py
for runtime checks and backup primitives. Historical upgrade backups stay intact.
"""
import argparse
import base64
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

DIRECTORIES = ('sperm-annotation', 'sperm-annotation-data', 'sperm-annotation-models',
               'sperm-annotation-updates', 'sperm-annotation-backups',
               'sam3_sperm_backend', 'sperm_yolo26', 'deploy')


def relocate(value, moves):
    if isinstance(value, dict):
        # Runtime environment includes JWT_SECRET. Host mount relocation must
        # never rewrite container environment values or literal secrets.
        return {k: v if k=='environment' else relocate(v, moves) for k, v in value.items()}
    if isinstance(value, list):
        return [relocate(v, moves) for v in value]
    if isinstance(value, str):
        for old, new in sorted(moves, key=lambda pair: -len(pair[0])):
            if value == old or value.startswith((old + '/', old + '\\')):
                return new + value[len(old):]
    return value


def relocate_text(text, moves):
    for old, new in sorted(moves, key=lambda pair: -len(pair[0])):
        text = re.sub(re.escape(old) + r"(?=$|[/\\\s,\"'])", lambda m: new, text)
    return text


def relocate_env(text,moves):
    lines=[]
    for line in text.splitlines(keepends=True):
        match=re.match(r'^(\s*(?:export\s+)?(?:APP_DATA_ROOT|SAM3_MODEL_HOST_PATH|COMPOSE_FILE)\s*=)(.*)',line)
        if match:
            value=match[2]
            line=match[1]+relocate_text(value,moves)+line[match.end():]
        lines.append(line)
    return ''.join(lines)


def plan_paths(root):
    target = root / 'sperm'
    names = set(DIRECTORIES)
    for pattern in ('frontend-dist_*.zip', 'sperm-annotation_*.bundle',
                    'project-acl-before-*.txt'):
        names.update(p.name for p in root.glob(pattern))
    names.update(('sam3_sperm_backend.zip', 'update_3090.py', 'organize_3090.py',
                  'inspect_sperm_paths.py', 'migrate_sperm_root.py'))
    moves = []
    for name in sorted(names):
        source, dest = root / name, target / name
        if source.is_symlink() or dest.is_symlink():
            raise ValueError('拒绝符号链接：' + name)
        if not source.exists():
            continue
        if dest.exists():
            raise ValueError('目标已存在，禁止覆盖：' + str(dest))
        if source.stat().st_dev != root.stat().st_dev:
            raise ValueError('只支持同一文件系统内移动，目标为挂载点：' + str(source))
        moves.append((str(source), str(dest)))
    return moves


def active_host_processes(moves):
    """Only inspect references to directories being moved; never print args."""
    hits = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            cwd = str((entry / 'cwd').resolve(strict=True))
            args = (entry / 'cmdline').read_bytes().decode(errors='replace').split('\0')
            if any(cwd == old or cwd.startswith(old + '/') or
                   any(arg == old or arg.startswith(old + '/') for arg in args)
                   for old, _ in moves if Path(old).is_dir()):
                hits.append((entry.name, (entry / 'comm').read_text().strip(), cwd))
        except (OSError, ValueError):
            continue
    return hits


def migration_type(core):
    class Migration(core.Updater):
        def __init__(self, root):
            self.base = root.resolve(strict=True)
            self.target = self.base / 'sperm'
            if self.target.is_symlink():
                raise ValueError('sperm 不能是符号链接')
            if self.target.exists() and self.target.stat().st_dev!=self.base.stat().st_dev:
                raise ValueError('sperm 必须在同一文件系统内')
            self.deployment = self.base / 'sperm-annotation'
            self.root = self.target / '.migration'
            self.journal = self.root / 'transaction.json'
            self.env = {k: v for k, v in os.environ.items()
                        if k in {'PATH','HOME','USER','LANG','LC_ALL'} or k.startswith('DOCKER_')}

        def note(self, message):
            print(message, flush=True)
            if hasattr(self, 'log'):
                self.log.write(message + '\n'); self.log.flush()

        def run(self, args, *, capture=True, timeout=1800, env=None):
            result = subprocess.run(args, cwd=self.base, env=env or self.env,
                                    text=True, capture_output=True, timeout=timeout)
            if result.returncode:
                if hasattr(self, 'log'):
                    self.log.write(result.stdout + '\n' + result.stderr + '\n'); self.log.flush()
                raise RuntimeError('命令失败：' + ' '.join(args[:3]) + '；详情见迁移日志')
            return result.stdout.strip()

        def compose(self, file, *args):
            project = core.read_json(file)['name']
            return self.run(['docker','compose','-p',project,'--project-directory',str(self.deployment),
                             '--env-file',str(self.deployment/'.env'),'-f',str(file),*args])

        def discover(self):
            core.require(not self.journal.exists(), '已有迁移记录；恢复请用 --recover，不要重复 --apply')
            core.require((self.deployment/'.env').is_file(), '原项目 .env 不存在')
            core.require(not (self.deployment/'.offline/state.json').exists(), '离线托管部署需专门迁移')
            core.require(not (self.base/'sperm-annotation-updates/pending.json').exists(), '请先完成更新恢复')
            command = ['docker','compose','--project-directory',str(self.deployment),
                       '--env-file',str(self.deployment/'.env')]
            config = json.loads(self.run(command + ['config','--format','json']))
            containers = {}
            for name in ('backend','frontend'):
                ids = self.run(command+['ps','-q',name]).splitlines()
                core.require(len(ids)==1, '缺少唯一运行容器：'+name)
                c = self.docker_json('inspect', ids[0])[0]
                labels = c['Config']['Labels']
                core.require(c['State']['Running'] and labels['com.docker.compose.project']==config['name']
                             and Path(labels['com.docker.compose.project.working_dir']).resolve()==self.deployment,
                             '运行容器与原部署不一致')
                containers[name] = c
            paths = core.validate_runtime(config,containers['backend'],containers['frontend'])
            moves = plan_paths(self.base)
            for old,_ in moves:
                if Path(old).is_dir():
                    core.require(not (Path(old)/'.git').is_file(), 'Git worktree需专门迁移：'+old)
                    worktrees=Path(old)/'.git/worktrees'
                    core.require(not(worktrees.is_dir() and any(worktrees.iterdir())), '存在外部Git worktree：'+old)
                    for env_name in ('.venv','venv','env'):
                        core.require(not (Path(old)/env_name/'pyvenv.cfg').is_file(),
                                     '目录包含不能直接搬迁的Python虚拟环境，请先安排重建：'+str(Path(old)/env_name))
            for key in ('database','storage','model'):
                if paths.get(key):
                    core.require(relocate(paths[key],moves)!=paths[key], '实际挂载不在待迁移范围：'+paths[key])
            if paths.get('model'):
                core.tree_size(paths['model'])  # Reject absolute/broken snapshot symlinks.
            if paths['mode']=='gpu':
                requested=config['services']['backend'].get('deploy',{}).get('resources',{}).get('reservations',{}).get('devices',[])
                actual=containers['backend']['HostConfig'].get('DeviceRequests',[])
                core.require(len(requested)==len(actual)==1 and len(actual[0].get('DeviceIDs',[]))==1
                             and requested[0].get('device_ids')==actual[0]['DeviceIDs'], '迁移需要明确且一致的单卡GPU UUID')
            for c in self.docker_json('inspect', *self.run(['docker','ps','-aq']).split()):
                if c['Id'] in {v['Id'] for v in containers.values()}:
                    continue
                for mount in c.get('Mounts',[]):
                    source = mount.get('Source','')
                    core.require(relocate(source,moves)==source,
                                 '其他容器引用待迁移目录，需人工处理：'+c['Name'])
                working=(c.get('Config',{}).get('Labels') or {}).get('com.docker.compose.project.working_dir','')
                core.require(relocate(working,moves)==working, '其他Compose项目也在待迁移范围：'+c['Name'])
            processes = active_host_processes(moves)
            core.require(not processes, '目录仍有可见宿主机进程使用，请先退出对应终端或停止任务：'+str(processes))
            self.idle(containers['backend']['Id'])
            sizes = {k:core.tree_size(paths[k]) for k in ('database','storage')}
            # Reserve space for the consistent backup and possible data recovery.
            core.check_space([(self.base,sum(sizes.values()))]+[(paths[k],sizes[k]) for k in sizes])
            return config,containers,paths,moves

        def save_original(self, path, state):
            key=str(path)
            if path.is_file() and key not in state['original_files']:
                state['original_files'][key]=base64.b64encode(path.read_bytes()).decode()
                core.write_json(self.journal,state)

        def apply(self):
            config,containers,paths,moves=self.discover()
            self.target.mkdir(mode=0o755, exist_ok=True)
            self.target.chmod(0o755)
            self.root.mkdir(mode=0o700, exist_ok=True)
            import fcntl
            self.migration_lock=(self.root/'migration.lock').open('a')
            fcntl.flock(self.migration_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.update_lock=(self.base/'sperm-annotation-updates/update.lock').open('a')
            fcntl.flock(self.update_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            # Recheck after obtaining the updater's real lock.
            core.require(not (self.base/'sperm-annotation-updates/pending.json').exists(), '更新未完成')
            config,containers,paths,moves=self.discover()
            self.log=(self.root/'migration.log').open('a',encoding='utf-8')
            self.note('迁移日志：'+str(self.root/'migration.log'))
            self.run(['docker','exec',containers['backend']['Id'],'python','-m','app.deployment_check'])
            old=core.freeze_compose(config,{n:{'id':c['Image']} for n,c in containers.items()})
            self.save_compose(self.root/'old-compose.json',old)
            self.save_compose(self.root/'new-compose.json',relocate(old,moves))
            state={'phase':'stopping','moves':moves,'paths':paths,'original_files':{},'backup_ready':False,
                   'new_started':False,'moved_back':False,'restore_stage':{},'created_files':[]}
            core.write_json(self.journal,state)
            # Patch only current operational files, never historical backups.
            env=self.deployment/'.env'
            config_paths={env, self.deployment/'compose.yaml', self.deployment/'compose.gpu.yaml',
                          self.deployment/'work/deployment/compose.gpu-selected.yaml',
                          self.base/'sperm-annotation-updates/current-compose.json'}
            for line in env.read_text().splitlines():
                if line.startswith('COMPOSE_FILE='):
                    for name in line.split('=',1)[1].strip().strip('"\'').split(','):
                        p=Path(name);p=p if p.is_absolute() else self.deployment/p
                        core.require(self.base in p.resolve().parents,'Compose文件不在本用户目录')
                        config_paths.add(p)
            for p in config_paths:
                self.save_original(p,state)
            try:
                self.compose(self.root/'old-compose.json','stop','frontend')
                self.idle(containers['backend']['Id'])
                self.compose(self.root/'old-compose.json','stop','backend')
                core.require(not self.docker_json('inspect',containers['backend']['Id'])[0]['State']['Running'], '后端未停止')
                self.backup_data(self.root,paths)
                state['backup_ready']=True;state['phase']='moving';core.write_json(self.journal,state)
                for old_path,new_path in moves:
                    core.require(not Path(new_path).exists(),'目标已存在：'+new_path)
                    self.note('移动：'+old_path+' -> '+new_path)
                    Path(old_path).rename(new_path)
                self.deployment=self.target/'sperm-annotation'
                state['phase']='configuring';core.write_json(self.journal,state)
                for old_path,encoded in state['original_files'].items():
                    p=Path(relocate(old_path,moves));text=base64.b64decode(encoded).decode('utf-8-sig')
                    if p.name=='.env':updated=relocate_env(text,moves)
                    elif p.suffix=='.json':updated=json.dumps(relocate(json.loads(text),moves),ensure_ascii=False,indent=2)+'\n'
                    else:updated=text  # Hardcoded YAML mounts require manual review.
                    if updated!=text:
                        core.atomic_write(p,updated)
                # Keep the updater's current snapshot aligned; historical backups
                # preserve old locations and are explicitly pre-migration history.
                self.save_compose(self.target/'sperm-annotation-updates/current-compose.json',relocate(old,moves))
                command=['docker','compose','--project-directory',str(self.deployment),
                         '--env-file',str(self.deployment/'.env'),'config','--format','json']
                resolved=json.loads(self.run(command))
                for name in ('backend','frontend'):
                    for field in ('environment','volumes','ports','deploy'):
                        core.require(resolved['services'][name].get(field)==relocate(config,moves)['services'][name].get(field),
                                     '新目录配置不一致：'+name+'/'+field)
                state['new_started']=True;state['phase']='starting';core.write_json(self.journal,state)
                self.start(self.root/'new-compose.json','backend')
                # Check Nginx -> backend on an ephemeral frontend before opening
                # the browser entry, without publishing additional host ports.
                self.compose(self.root/'new-compose.json','run','--rm','--no-deps','--pull','never',
                             '--entrypoint','sh','frontend','-c',
                             'nginx && wget -qO- http://127.0.0.1/ >/dev/null && wget -qO- http://127.0.0.1/api/health')
                self.start(self.root/'new-compose.json','frontend')
                self.health(self.root/'new-compose.json')
                state['phase']='complete';core.write_json(self.journal,state)
                self.note('迁移完成。项目：'+str(self.deployment)+'；原镜像/端口/账号/容器内数据路径未变。')
                self.note('更新脚本须显式加 --deployment '+str(self.deployment))
            except (Exception,KeyboardInterrupt):
                self.note('迁移未完成，尝试恢复原目录与同批数据…')
                try:self.recover()
                except Exception as error:self.note('恢复未完成：'+str(error)+'；请保留记录并运行 --recover')
                raise

        def recover(self):
            state=core.read_json(self.journal)
            core.require(state['phase'] not in ('complete','restored'), '迁移已完成或已恢复，无需中断恢复')
            self.log=(self.root/'recovery.log').open('a',encoding='utf-8')
            moves=state['moves']
            if state['phase']=='stopping' and not state['backup_ready']:
                self.deployment=self.base/'sperm-annotation'
                cid=self.compose(self.root/'old-compose.json','ps','-q','backend')
                if cid and self.docker_json('inspect',cid)[0]['State']['Running']:
                    # An idle check may have caught a newly queued task after the
                    # page entry was closed. Do not kill that old backend/task.
                    self.start(self.root/'old-compose.json','frontend')
                    self.health(self.root/'old-compose.json')
                    state['phase']='restored';core.write_json(self.journal,state)
                    self.note('已恢复原页面入口，原后端任务继续运行。')
                    return
            current=self.target/'sperm-annotation'
            self.deployment=current if current.exists() else self.base/'sperm-annotation'
            self.compose(self.root/'new-compose.json','stop','frontend','backend')
            if not state['moved_back']:
                for old,new in reversed(moves):
                    old,new=Path(old),Path(new)
                    core.require(not(old.exists() and new.exists()),'两个目录同时存在，停止防止覆盖：'+str(old))
                    if new.exists():new.rename(old)
                state['moved_back']=True;core.write_json(self.journal,state)
            self.deployment=self.base/'sperm-annotation'
            # Restore exact original operational files, even after partial edits.
            for path,encoded in state['original_files'].items():
                core.atomic_write(Path(path),base64.b64decode(encoded).decode('utf-8-sig'))
            if state['new_started']:
                core.require(state['backup_ready'], '缺少一致备份，不能恢复业务数据')
                for key in ('database','storage'):
                    target=Path(state['paths'][key]);preserved=self.root/('before-recovery-'+key)
                    stage=state['restore_stage'].get(key)
                    if stage=='done':continue
                    if stage is None:
                        core.require(not preserved.exists(),'恢复副本已存在，请人工核对')
                        state['restore_stage'][key]='moving';core.write_json(self.journal,state)
                    if target.exists() and not preserved.exists():target.rename(preserved)
                    elif target.exists() and preserved.exists() and stage=='moving':
                        raise ValueError('恢复阶段目录同时存在，需人工核对')
                    state['restore_stage'][key]='copying';core.write_json(self.journal,state)
                    shutil.copytree(self.root/key,target,dirs_exist_ok=True)
                    core.sync_tree(target)
                    state['restore_stage'][key]='done';core.write_json(self.journal,state)
            self.start(self.root/'old-compose.json','backend','frontend')
            self.health(self.root/'old-compose.json')
            state['phase']='restored';core.write_json(self.journal,state)
            self.note('已恢复原目录与原服务；迁移期间的新数据副本保留在 '+str(self.root))
    return Migration


def main():
    p=argparse.ArgumentParser(description='将已盘点的精子项目与数据统一移入用户目录下sperm/，默认只检查')
    p.add_argument('--root',type=Path,default=Path('/data2/huangyongyang'))
    mode=p.add_mutually_exclusive_group();mode.add_argument('--apply',action='store_true');mode.add_argument('--recover',action='store_true')
    args=p.parse_args()
    if sys.platform!='linux':p.error('请在Linux服务器执行')
    os.umask(0o077)
    try:
        root=args.root.resolve(strict=True)
        core_dir=root/'sperm/.migration'
        if (root/'sperm').is_symlink() or core_dir.is_symlink():
            raise ValueError('迁移目标与状态目录不能是符号链接')
        helper=root/'sperm/.migration/offline_update.py'
        if not helper.is_file():helper=root/'sperm-annotation/scripts/offline_update.py'
        spec=importlib.util.spec_from_file_location('migration_core',helper)
        core=importlib.util.module_from_spec(spec);spec.loader.exec_module(core)
        agent=migration_type(core)(root)
        if args.recover:
            import fcntl
            agent.migration_lock=(agent.root/'migration.lock').open('a')
            fcntl.flock(agent.migration_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            choices=[path for path in (root/'sperm-annotation-updates',root/'sperm/sperm-annotation-updates') if path.is_dir()]
            core.require(len(choices)==1, '更新状态目录缺失或重复，请人工核对')
            updates=choices[0]
            agent.update_lock=(updates/'update.lock').open('a')
            fcntl.flock(agent.update_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            agent.recover()
        elif args.apply:
            # Save the matching helper for recovery after directories are moved.
            agent.target.mkdir(exist_ok=True,mode=0o755)
            agent.root.mkdir(exist_ok=True,mode=0o700)
            shutil.copy2(helper,agent.root/'offline_update.py') if helper!=agent.root/'offline_update.py' else None
            agent.apply()
        else:
            _,_,_,moves=agent.discover()
            for old,new in moves:print(old+' -> '+new)
            print('仅检查，未移动文件或停止服务。任务/训练均已结束后加 --apply 执行。')
        return 0
    except (Exception,KeyboardInterrupt) as error:
        print('迁移未完成：'+str(error),file=sys.stderr)
        return 1


if __name__=='__main__':sys.exit(main())
