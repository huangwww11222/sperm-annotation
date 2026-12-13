# Docker 部署与运维

面向把工具安装到自己服务器的使用者。浏览器共享同一个账号库和素材库，服务器保管所有视频和标注。当前只支持一个后端容器、一个 Uvicorn worker；SQLite、任务状态和锁不支持横向扩容。

自训练头部检测器约19.4 MiB，已随源码放在 `backend/app/model_assets/`，正常 Git 拉取即可获得。后端 `COPY backend/app` 自动将它及校验清单、许可装入镜像，requirements.txt 已包含运行依赖；现有离线打包导出完整新镜像时也自然包含它，不需要医院联网或新增宿主机模型挂载。已经运行的旧镜像需按原流程重新构建 / 制作完整离线包，不能仅拉取代码就声称容器已更新。SAM3 的大型模型仍按下文 Release 下载 / 既有挂载准备。

## 1. 选择部署模式

| 模式 | 启动文件 | 可用功能 |
| --- | --- | --- |
| CPU 基础模式 | `compose.yaml` | 人工标注、审查、YOLO/COCO 导出；不启用 AI Tracking |
| GPU 模式（默认） | 上述文件 + `compose.gpu.yaml` | 完整工作流和 SAM3 Tracking |

服务器安装 Docker + Compose 2.20+。Windows 使用 Docker Desktop 的 WSL2 Linux containers；Linux GPU 服务器还需 NVIDIA 驱动及 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)。[Docker 的 GPU 支持说明](https://docs.docker.com/compose/how-tos/gpu-support/)列出了设备挂载条件。

客户端只需浏览器。首次部署脚本不传参数、或按模板配置 `.env` 时，默认选择 GPU 并启用 AI；模型由脚本自动准备，先按第 3 节准备驱动。仅需人工标注时显式执行 `bash deploy.sh cpu` / `.\deploy.ps1 -Mode cpu`，此模式不需要模型。缺少 GPU 或模型时会报错，不自动关闭 AI。一键脚本完成模型下载与校验、应用配置、镜像构建和启动；GPU 驱动由部署方准备。

前端构建目标为 Chrome 93，上传抽帧和审查流程不依赖新版 AbortSignal.timeout 或仅安全上下文可用的 crypto.randomUUID。内网 HTTP 可使用这些功能；此兼容目标不代表已在所有 Windows 7 终端实测。

## 2. 首次启动

```bash
git clone https://github.com/huangwww11222/sperm-annotation.git
cd sperm-annotation
# 首次自动下载本仓库 SAM3 模型
bash deploy.sh
```

Windows：

```powershell
.\deploy.ps1
```

PowerShell 如果阻止运行下载脚本，先检查脚本内容，再根据组织策略放行本次脚本；无需永久修改全局执行策略。

脚本首次生成 `.env`，使用独立随机密钥；重复执行保留配置。已有 CPU 配置不会因更新代码而自动切换，需按第 3 节明确修改 `.env`。成功时会等待 frontend/backend 健康并显示状态。访问 `http://服务器IP:8080`，先注册再登录，没有预设公共账号。服务器防火墙仅开放选定的 Web 端口；后端 3000 端口不映射到宿主机。

源码构建会下载基础镜像和依赖，耗时受网络影响。Python 镜像为 3.12，以满足固定 NumPy 依赖的 Python 要求；先从 CPU/CUDA wheel 源安装匹配的 torch/torchvision，再安装应用依赖。生产镜像不装 pytest；测试依赖单独在 `backend/requirements-dev.txt`。

失败时先看脚本输出和 `docker compose logs --tail=100 backend frontend`。初始化失败不清空数据，不通过换密钥或删数据库来“修复”。Docker Hub / PyPI / npm 连接失败时修复服务器网络、配置可信镜像源，或使用已经发布/离线导入的镜像。

## 3. GPU 与 SAM3 模型

GPU 当前发布目标为 Linux amd64 / Windows x64 WSL2，不提供 Apple Silicon 的 CUDA。驱动须支持选择的 CUDA PyTorch wheel；当前 GPU 默认 cu132。配置 GPU 前先验证宿主机 `nvidia-smi` 和 Docker GPU 访问。

SAM3 模型由[本仓库的模型 Release](https://github.com/huangwww11222/sperm-annotation/releases/tag/sam3-model-6d06f0a5)提供，默认部署自动准备，无需部署方另行到模型站申请下载。模型来自 [facebook/sam3](https://huggingface.co/facebook/sam3)，固定来源快照和每个文件的 SHA256 见 `model-distribution/manifest.json`，许可见 `model-distribution/LICENSE-SAM.txt` 和模型包内 `LICENSE`。SAM License 允许在其条款下附带完整许可再分发；模型使用仍遵循该许可。[官方许可](https://github.com/facebookresearch/sam3/blob/main/LICENSE)

权重约 3.44 GB，加上配置约 3.45 GB。GitHub 普通 Git 不允许超过 100 MiB 的文件，Release 单附件须小于 2 GiB，所以权重拆为四个 Release 附件，源码只保存清单和安装工具；不是 Git LFS 占位文件。[GitHub 大文件说明](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github)、[Release 限制](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)

默认 `bash deploy.sh` / `.\deploy.ps1` 会在启动后端前执行独立 `model-setup` 容器：下载 → 校验每个分块 → 组装并验证完整权重 → 写入安装完成标记，然后启动 AI 服务。首次需约 6.5 GiB 可用空间；已下载分块可复用，网络中断保留 `.sam3-download/` 缓存，重试可续传。模型准备失败会停止部署，并在控制台及模型目录的 `.sam3-setup.log`（2 MiB × 3 轮转）记录 `model.prepare_failed`，不会启动只具备一半能力的服务。可显式运行：

```bash
docker compose --profile model-setup run --rm --no-deps model-setup
```

默认目录为 `models/sam3/`，包含 `model.safetensors`、`config.json`、处理器/分词器文件、模型 README 与 LICENSE；不重复下载当前 Transformers 实现未使用的 `sam3.pt`。模型版本由源码清单固定；重复部署校验后复用，不自动升级到上游最新版本。

可修改 `.env` 中的 `SAM3_MODEL_HOST_PATH` 使用其他目录，如 `D:/sperm-models/sam3`。已有完整自定义模型会复用，启动前检查仍验证配置、分片和 CUDA；不完整或不同文件不会被自动覆盖。自行准备或离线复制模型时，设置 `SAM3_AUTO_DOWNLOAD=false` 禁止下载。复制符号链接快照时需带上实际文件，不能留下断链。

只执行 `docker compose up` 会跳过模型准备；首次请使用部署脚本，或先手动执行上方 model-setup 命令。已有旧 `.env` 没有 SAM3_AUTO_DOWNLOAD 时仍默认自动下载；GPU 模式和路径设置沿用原值。

**联网源码部署的 CPU/GPU 模式切换**：保留 `.env` 的 JWT_SECRET 和 APP_DATA_ROOT，在 `.env` 设置：

```dotenv
COMPOSE_PATH_SEPARATOR=,
COMPOSE_FILE=compose.yaml,compose.gpu.yaml
SAM3_MODEL_HOST_PATH=./models/sam3
```

再运行 `bash deploy.sh gpu` / `.\deploy.ps1 -Mode gpu`。切回 CPU 则设置 `COMPOSE_FILE=compose.yaml`，并清除或改成 CPU 对应的 `BACKEND_IMAGE`。如果脚本检测到指定模式与旧 `.env` 不一致，会停止并说明如何修改，不默默覆盖配置。

第 6 节的离线升级沿用当前模式，不负责 CPU/GPU 切换；不能将已托管部署的 `.offline/current-compose.json` 改回上述源码配置来切模式。

启动前检查会验证目录可写、密钥有效、模型配置/权重分片完整，以及 CUDA 和 Transformers 类能否导入。失败记录 `deployment.preflight_failed`；成功记录 `deployment.ready`。这不等于真实推理已经验收，首次 Tracking 才加载权重，仍需用实际视频测试。

```bash
docker compose exec backend python -c "import torch; print(torch.__version__, torch.cuda.is_available()); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU')"
```

## 4. 配置与持久化

`.env.docker.example` 是模板，实际配置仅放根目录 `.env`。脚本和 Compose 不读取 `backend/.env` 来部署容器；后者仅用于本机 Python 开发。不要将 `.env` 当 shell 脚本 source。

| 配置 | 默认/用途 |
| --- | --- |
| COMPOSE_FILE | 默认 compose.yaml,compose.gpu.yaml（AI）；仅人工模式为 compose.yaml |
| COMPOSE_PATH_SEPARATOR | 固定逗号，让文件列表在 Linux/Windows 一致 |
| WEB_PORT / WEB_BIND_ADDRESS | 8080 / 0.0.0.0；反向代理同机时可只绑定 127.0.0.1 |
| JWT_SECRET | 首次生成的随机密钥；长期保留，修改会使旧登录令牌失效 |
| APP_DATA_ROOT | ./runtime；可改为本机数据盘，不能把 SQLite 放在 SMB/NFS |
| SAM3_MODEL_HOST_PATH | ./models/sam3；安装容器写入，后端只读挂载 |
| SAM3_AUTO_DOWNLOAD | true；缺少模型时自动准备本仓库固定 Release，false 使用自备模型 |
| SAM3_DTYPE / SAM3_TRACK_FRAMES | bfloat16 / 120；仅 GPU 启用推理 |
| HEAD_DETECTOR_DEVICE | GPU Compose 默认 cuda:0，让点选、边缘、全图抽查及综合标注的头部检测使用容器内第 0 张 GPU；可显式设 cpu。CPU 基础部署继续使用 CPU |
| PYTORCH_INDEX_URL | GPU wheel 源，默认 cu132；CPU 构建固定使用 CPU wheel |
| BACKEND_IMAGE / FRONTEND_IMAGE | 源码构建可留空；拉取预构建镜像时必须写实际发布的同版本名称 |

```text
runtime/
  database/app.db        账号、人工记录、审查、确认和导出任务
  database/logs/         review.log 及轮转日志
  storage/media/         原视频、seed、Tracking、工作区与帧缓存
  storage/datasets/      训练包
```

保持旧部署的 `/data/database/app.db` 和 `/data/storage` 挂载位置，新增 `APP_DATA_DIR=/data/database` 使业务日志同样持久化。Docker 标准输出日志限制为 10 MB × 3；业务文件日志也轮转。重建容器不会删除宿主机绑定目录。

### 已有 GPU 部署启用头部检测 GPU

当前 GPU Compose 在 `services.backend.environment` 传入 `HEAD_DETECTOR_DEVICE: ${HEAD_DETECTOR_DEVICE:-cuda:0}`；检测代码原本已支持该变量，因此仅切换设备不需要重建镜像或安装依赖。前提是现有镜像已包含头部检测器和 Ultralytics（例如 611083a）。GPU 不可用或显存不足时不静默降级成 CPU；先检查资源，必要时在根 `.env` 显式设 `HEAD_DETECTOR_DEVICE=cpu` 并重建容器。

如果 `.env` 的 COMPOSE_FILE 使用自己复制的 GPU 覆盖文件（如 `work/deployment/compose.gpu-selected.yaml`），拉取新版官方 compose.gpu.yaml 不会更新该副本。须在**实际使用的文件**中加入同一环境变量，保留原来的 GPU UUID、模型挂载和其他配置；仅在根 `.env` 添加变量并不能让未配置 environment 映射的旧容器读取它。容器只暴露一张 GPU 时，填写 cuda:0，不能填写宿主机上的 cuda:5。不要把自定义覆盖文件替换成默认配置而丢失单卡 UUID 选择。

等待追踪/导出结束、用户保存退出，备份要修改的配置，再执行：

```bash
docker compose config --quiet
docker compose up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 180 backend
docker compose restart frontend
docker compose exec -T backend python -c "import os,torch; print('detector:',os.getenv('HEAD_DETECTOR_DEVICE')); print('CUDA:',torch.cuda.is_available(),'GPU count:',torch.cuda.device_count())"
```

普通 restart 不会更新容器环境变量；需要上面的 up 重建容器。后端地址可能随重建变化，因此重启前端刷新 Nginx 上游。配置切换不改变数据库或 Storage 挂载。单 GPU 上 SAM3 与检测器共用显存，实际增量显存和速度须使用同一视频、同一人工端点实测；环境变量和健康检查不代替真实推理验收。

离线升级器托管的 `.offline/current-compose.json` 会保留实际运行环境，不能假设新包自动改变已有设备配置。此类部署需单独核对受管理配置；不要套用上述源码自定义覆盖文件修改步骤。直接运行 Python 的本机开发仍保留 CPU 默认，可在 backend/.env 显式设置 HEAD_DETECTOR_DEVICE=cuda:0。

## 5. 常用操作与故障定位

```bash
docker compose ps
docker compose logs --tail=100 backend frontend
docker compose logs -f backend
docker compose stop
docker compose start
```

`/api/health` 检查应用进程；`sam3.enabled` 区分是否启用 AI，`modelLoaded` 表示是否已实际加载。健康检查通过不代表 GPU 推理成功。CPU 模式的 AI 请求及追踪回退返回明确 503 提示，避免在未启用 AI 时先截断旧追踪结果；人工 seed JSON 保存仍可使用。

| 现象 | 首先检查 |
| --- | --- |
| list_annotations/source 参数异常 | 是否部署了合并修复后的版本，重建后端镜像；不要混用两份 db.py |
| Cannot install numpy / Python version | 后端基础镜像须 Python 3.12；不要改回 3.11 |
| 无法获取镜像令牌、连接重置、下载超时 | 镜像仓库/软件源网络，尚未运行到业务代码 |
| nvidia device driver / CUDA 不可用 | 驱动、Container Toolkit、GPU Compose 文件、CPU/GPU 镜像是否选对 |
| model.prepare_failed | 网络/下载空间/校验日志；缓存保留可重试，已有自定义模型不自动覆盖 |
| preflight_failed | 日志中具体缺失的密钥、挂载目录、模型配置或权重；不要只重启循环 |
| 502，尤其后端重建后 | backend 是否健康；执行 docker compose restart frontend 刷新 Nginx 上游 |
| 上传 413 | 默认 2 GiB；更大文件须同时调整 Nginx 和后端 MAX_VIDEO_BYTES |
| 保存失败 | 保留前端修改，记录请求号；检查 database/logs/review.log，按 [TESTING.md](TESTING.md) 排查 |
| 视频有标注但不能导出 | 先完成 B、C 显式完成操作；重新确认后不能使用旧版本训练包 |

## 6. 预构建镜像与离线部署

源码部署执行的是：

```bash
docker compose build --pull
docker compose up -d --no-build --wait
```

免构建部署需要维护者先发布镜像。仓库的 `.github/workflows/release-images.yml` 在推送 `vX.Y.Z` 标签后执行 CI，通过后发布三种 Linux amd64 镜像：

```text
ghcr.io/huangwww11222/sperm-annotation-backend:vX.Y.Z-cpu
ghcr.io/huangwww11222/sperm-annotation-backend:vX.Y.Z-gpu
ghcr.io/huangwww11222/sperm-annotation-frontend:vX.Y.Z
```

发布源码前运行 `python3 scripts/check_repository.py`。运行目录应从 Git 跟踪中移除但保留宿主机文件；`.gitignore` 不会自动移除已经跟踪的文件，也不会清除已推送的历史。如果旧提交含真实业务数据，应由维护者单独安排历史清理，不能把当前目录干净等同于历史无数据。不要在部署或文档整理时自动改写远端历史。

这些是命名规则，**不是已存在的版本声明**。维护者在 GitHub Packages 确认三个镜像构建成功并设为对使用者可访问；公共源码不自动意味着镜像包已经公开。参考 [GitHub 官方镜像发布说明](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images)。

部署方在 `.env` 填写实际版本对应的 BACKEND_IMAGE / FRONTEND_IMAGE，然后：

```bash
bash deploy.sh gpu --pull
# 仅人工 CPU 配置使用 bash deploy.sh cpu --pull
```

Windows：`.\deploy.ps1 -Mode gpu -Pull`。等价命令是 `docker compose pull` 后 `docker compose up -d --no-build --wait`。ARM64 机器目前从源码构建 CPU 版；发布工作流不承诺 ARM64 预构建镜像。

首次离线部署需在联网机器 `docker save` 导出对应前后端镜像，到目标服务器 `docker load`；复制源码中的 scripts/、model-distribution/、compose.yaml、compose.gpu.yaml（需要 GPU 时）、为该服务器准备的 `.env` 和完整模型，设置 SAM3_AUTO_DOWNLOAD=false，再执行 `docker compose up -d --no-build --pull never --wait`。CPU/GPU 镜像、平台和 `.env` 名称必须匹配。已有医院部署的后续更新使用下面的升级工具，沿用服务器原配置。

### 医院内网：可复用的离线升级流程

每个 `vX.Y.Z` 版本标签由 GitHub Actions 自动制作完整 GPU 更新包并发布到仓库 Releases 页面；`build-offline.ps1` 是在联网 Windows 电脑手工制作同样完整包的备用方式。`update-offline.sh` 在已有 Linux Docker 部署上安装更新。医院服务器全程使用本地镜像，不需要访问 GitHub、镜像仓库、PyPI 或 npm。此流程只升级已运行的项目；全新服务器仍需完成 Docker/GPU 环境、首次配置和模型准备，不能以升级包代替首次安装包。

服务器需有 Bash、Python 3、Docker + Compose，以及读取运行容器、读写实际数据库/Storage 和创建备份的权限；Ubuntu 24.04 通常已带 Python 3。沿用现有部署管理员账号执行；以 root 安装的数据不能换成无权限账号备份。检查和升级均要求原前后端正常运行，已中断的升级按第 8 节恢复。当前医院服务器的实际软硬件和网络条件见 [医院离线服务器环境](details/hospital-server.md)。

#### A. 取得更新包

**默认：GitHub Releases 自动发布。** 维护者确认要发布的提交已在 main、通过 CI 后（发布不要求浏览器回归，见 [TESTING.md](TESTING.md)），创建并推送版本标签：

```bash
git tag -a v1.3.0 -m "v1.3.0"
git push target v1.3.0   # target 换成指向 huangwww11222/sperm-annotation 的远端名
```

`release-images.yml` 先运行完整 CI，再以该标签对应的固定提交和完整 Git 历史构建 Linux amd64 GPU 前后端镜像（镜像标签、构建参数与 `build-offline.ps1` 相同），生成同格式 `manifest.json`，并在仓库 [Releases](https://github.com/huangwww11222/sperm-annotation/releases) 创建同名版本。GitHub 限制每个附件小于 2 GiB，所以 `images.tar` 被流式切成若干 `images.tar.partNN`（每块 2,000,000,000 字节，最后一块较小）；`parts.json` 记录每块与整包的大小和 SHA256。附件包括：

| 附件 | 内容 |
| --- | --- |
| `sperm-annotation-<版本>-gpu-linux-amd64-files.tar.gz` | `manifest.json`、`parts.json`、`update-offline.sh`、`export-audit.sh`、`scripts/`、部署配置参考文件 |
| `images.tar.part01` … | 前后端完整镜像归档的分块 |
| `install-offline.sh` | 服务器端一键升级入口；解开工具前就要运行，所以单独作为附件 |
| `SHA256SUMS` | 以上所有附件的 SHA256 |

同名 Release 已存在时工作流拒绝覆盖，修正后发布新版本号。工作流在 GitHub 托管机器上构建，只证明包已生成，不代表 GPU 推理已在医院服务器验收。CPU 仅人工模式或非标签提交仍用下面的手工方式制作。

医院服务器不能访问 GitHub，由维护者或医院人员在联网电脑下载后人工传入。在仓库根目录用一条命令下载指定版本的全部附件并核对 SHA256SUMS（省略版本参数时取最新的 vX.Y.Z 离线包，自动跳过 SAM3 模型等其他 Release 和预发布版本）：

```powershell
.\download-offline-release.ps1 -Version v1.3.0
```

macOS/Linux 使用 `python3 download-offline-release.py --version v1.3.0`，两者行为相同。脚本只访问公开的 Release 地址，不需要 GitHub 登录，文件保存到 `sperm-annotation-<版本>/`。再次运行时跳过已核对的文件；下载损坏会重新下载（最多 3 次），仍不符时停止且不留下坏文件。也可在浏览器中手工下载该版本全部附件放进同一文件夹。把整个文件夹传入医院服务器的新目录，例如 `/opt/sperm-updates/v1.3.0/`；内网传输没有单文件大小限制。

**备用：联网 Windows 电脑手工制作。** 准备 Git、Docker Desktop 的 Linux 容器模式和 PowerShell 5.1+。准备电脑无需 GPU、Python 或 Node.js；应用依赖在 Docker 内构建。确认 `docker info --format '{{.OSType}}'` 输出 `linux`。镜像构建和导出占用额外磁盘，包大小取决于 GPU 依赖；首次构建需要下载基础镜像、Python 与 npm 依赖。

在已克隆的仓库根目录执行：

```powershell
git pull --ff-only
.\build-offline.ps1 -Ref HEAD
```

脚本拒绝未提交的工作区改动，将指定 ref 一次解析为固定提交号，再从该提交的快照构建 Linux amd64 前后端镜像；后续远端 main 移动不会改变已经生成的包。选择的提交必须已包含离线升级工具，不能拿引入工具前的旧标签直接制作新式包。脚本不自动 fetch 或替你合并代码，先确认本地仓库已取得待发布版本。

| 参数 | 含义 |
| --- | --- |
| `-Ref` | 本地可解析的分支、标签或提交号，默认 `HEAD` |
| `-Version` | 显示和镜像版本，默认 `git-<提交号前12位>`；发布标签可显式指定，如 `v1.2.0` |
| `-Mode` | 默认 `gpu`；仅人工部署才显式 `cpu`。更新包模式必须匹配医院当前模式 |
| `-OutputDirectory` / `-OutputDir` | 完整包的输出目录；默认 `output/sperm-annotation-<版本>-<模式>-linux-amd64`。已有目录拒绝覆盖 |

例如，已经创建并测试过 `v1.2.0` 标签后制作该版本：

```powershell
git fetch --tags
.\build-offline.ps1 -Ref v1.2.0 -Version v1.2.0
```

输出目录包括完整前后端 `images.tar`、含提交号/镜像身份/文件校验的 `manifest.json`、`update-offline.sh`、配套 `scripts/` 和部署配置参考文件。包不含 `.env`、密码、业务视频、数据库或模型；现有医院模型继续复用。构建日志位于制作机器 `work/offline-build-<编号>/build.log`，构建失败不会发布完整目标目录。手工包不分块，交付时传入**整个目录及其子目录**，不能只发 `.sh` 或只换校验清单。

#### B. 医院服务器一键升级

把更新包放入独立目录，例如 `/opt/sperm-updates/<版本>/`，保留原部署 `/opt/sperm-annotation/sperm-annotation-offline/`。以下 `/新包目录` 和 `/原部署目录` 均替换为实际绝对路径。确认所有使用者可以短暂停用后，在新包目录执行：

```bash
cd /新包目录
bash install-offline.sh /原部署目录
```

脚本按顺序执行六步，任一步失败立即停止并说明原因，按提示处理后重新运行即可：

1. 核对 `SHA256SUMS` 列出的全部附件（手工包没有此文件则跳过）；
2. 解开 `*-files.tar.gz`（手工包已含工具则跳过）；
3. `update-offline.sh --assemble` 合并并校验分块（无 `parts.json` 则跳过）；
4. `update-offline.sh /原部署目录 --check` 升级前检查，不停服务、不导入镜像；
5. 提示所有使用者保存并退出、没有追踪或导出任务，输入 `yes` 才继续，其他输入即取消且服务不受影响；
6. `update-offline.sh /原部署目录` 正式升级，随后打印 `--status` 和验收提示。

一键脚本只依次调用下面同一组命令，不跳过任何版本、契约、空间、备份或恢复检查；升级失败时的恢复与回滚仍按第 8 节。以下分步命令用于排查问题或分步执行。

从 Releases 下载的包先在新包目录解开工具并合并分块（手工包没有 `parts.json`，跳过这一步）：

```bash
cd /新包目录
tar -xzf sperm-annotation-<版本>-gpu-linux-amd64-files.tar.gz
bash update-offline.sh --assemble
```

`--assemble` 不接触原部署和 Docker：先核对 `parts.json` 与 `manifest.json` 属于同一包、所有分块齐全且大小正确，再逐块校验 SHA256 并合并，最后核对整包 SHA256 与 `manifest.json` 一致才生成 `images.tar`。缺块、坏块、混入其他版本的分块或磁盘不足时停止并列出出错的分块，不会留下半个 `images.tar`；重新下载相应分块后再运行即可。合并成功后可加 `--remove-parts` 再运行一次删除分块，节省空间。不要手工 `cat` 拼接分块代替此步骤。

```bash
bash /新包目录/update-offline.sh /原部署目录 --status
bash /新包目录/update-offline.sh /原部署目录 --check
```

`--status` 显示已保存的版本和未完成操作记录，不验证实际运行版本；`--check` 才校验包和当前部署，不停止服务、不导入镜像、不写业务数据。两者可生成运维日志。升级器核对实际容器、Compose 项目名、运行环境及数据库/Storage/模型挂载，识别 CPU/GPU 模式，避免相对路径变化使服务指向空目录。不要先把新包解压覆盖原 `.env`，也不要在新包目录直接执行 `docker compose up`。

第一次从历史部署接入时，工具对容器内整个后端 Python 源码集合计算指纹，核对 `scripts/offline_legacy.json` 中人工审查过的基线。目前包含医院最初离线版本、浏览器兼容修复版本及后续统一工作台版本。这里的“包含”不代表任何同名镜像都受支持；以服务器实际检查结果为准。旧镜像无法识别、源码已另行修改或配置与容器不符时停止，并输出需要核对的原因；不能手工改版本文件、跳过指纹或强行覆盖。

后续由工具管理的部署，按持久化版本信息、镜像身份和运行配置核验。版本标签只方便识别，源码提交号和镜像标识才定位具体产物。更新包带有目标提交的祖先清单，当前提交必须位于其中，避免把旧包或分叉版本误当升级；制作电脑需要完整 Git 历史，浅克隆先执行 `git fetch --unshallow`。降级统一走带数据恢复的回滚。包中的 `contract` 是维护者声明的存储与运行兼容契约，不是数据库内已经存在的 schema 版本号；契约不兼容时必须先提供对应迁移，不能直接套用旧升级步骤。

镜像 ID 取决于加载它的 Docker：overlay2 是配置摘要，containerd 镜像存储是清单摘要。清单里的 `id` 是打包机上的值；升级器导入后按标签查本机 ID，要求它等于该值或属于已校验的 `images.tar`，并把本机 ID 写入版本记录（与清单不同时另存 `packageId`）。

完全相同的镜像包重复执行会提示已安装。同一版本号或同一源码提交却带有不同镜像时拒绝覆盖，应明确发布新版本；不要在对外发布后移动同名标签或替换已交付包。

#### C. 安装更新

确认所有使用者保存并退出，当前没有追踪或导出任务，再运行：

```bash
bash /新包目录/update-offline.sh /原部署目录
```

升级会短暂停机。工具先保留旧配置与镜像标记，导入并核对新镜像，执行新后端的环境预检；GPU 模式同时检查 CUDA 和模型条件。预检通过后停止前端入口、确认后台任务空闲、停止后端，备份完整 database 和 storage。备份成功后，在保持现有数据、端口、密钥和模型路径的配置上启动新服务，最后检查后端健康与前端访问。磁盘空间必须足以同时保留新镜像、完整数据备份及失败恢复时的额外副本；升级器按文件系统合计检查，并在导入镜像后复查。业务目录须为磁盘挂载点内的子目录，不能直接用挂载点本身作为 database/storage；原视频较多时，备份时间与数据量有关。

成功后在原部署目录 `.offline/` 保存版本、日志和备份，`.env` 的 `COMPOSE_FILE` 指向 `.offline/current-compose.json`。旧 `deploy-offline.sh` 被备份并由新入口接管，避免它再次导入旧 `images.tar` 撤销升级。日后仍在原部署目录查看服务和日志；下一次更新继续用新包中的升级入口，不能用旧首次安装包反复覆盖。

```bash
cd /原部署目录
bash manage-offline.sh ps
bash manage-offline.sh logs --tail=100 backend frontend
bash /新包目录/update-offline.sh /原部署目录 --status
```

升级成功后，浏览器按 Ctrl+F5。核对原账号、素材、标注和审查结果，再用测试视频检查上传抽帧、审查通过、删除后刷新、训练包和一次实际 AI Tracking。健康检查或 CUDA 张量计算不能代替真实模型推理验收。

普通 Git push 只发布源码；只有推送版本标签才会生成 Releases 更新包，医院仍需人工传入并安装。不能把“仓库有工作流文件”或 Release 已生成视为医院已升级或 GPU 已通过验收。

### 服务器批量提取质量审计

正常“导出训练数据集”自动固定审计，无需标注人员另点按钮。安装新完整更新包后，`export-audit.sh` 会随包校验并安装到原部署目录；原脚本也纳入升级备份/恢复。提取过程只读、无网络、无需停止服务。不要复制正在写入的 app.db 代替正式提取。

```bash
bash /opt/sperm-annotation/sperm-annotation-offline/export-audit.sh /opt/sperm-annotation/sperm-annotation-offline --list
bash /opt/sperm-annotation/sperm-annotation-offline/export-audit.sh /opt/sperm-annotation/sperm-annotation-offline --output /tmp/quality-audit.zip
bash /opt/sperm-annotation/sperm-annotation-offline/export-audit.sh /opt/sperm-annotation/sperm-annotation-offline --dataset-id train_xxx --output /tmp/one-dataset-audit.zip
bash /opt/sperm-annotation/sperm-annotation-offline/export-audit.sh /opt/sperm-annotation/sperm-annotation-offline --lookup train_xxx__v000__frame_000123.jpg
```

`--media-id` 可筛选视频/媒体修订 ID；`--since/--until` 按数据集创建时间筛选，必须带时区，例如 `2026-09-30T00:00:00+08:00`，until 不含上界。默认成功包，`--include-failed` 另包含失败尝试；历史 F 的审计可提取，训练包下载仍遵守当前 F 门禁。目标文件存在时拒绝覆盖。旧任务缺快照时 list 显示未覆盖，lookup 可利用旧清单查来源，不伪造旧审计。

将审计 ZIP 交给独立 [statistics_system](https://github.com/huangwww11222/statistics_system) 导入；需看图时，再绑定同一数据集训练 ZIP。完整人员/事件证据保留在服务端数据库，训练 ZIP 默认只带图片来源和审计摘要。

## 7. 迁移现有数据库和 Storage

### 将现有部署归入统一的 sperm 根目录

`scripts/migrate_sperm_root.py` 面向已盘点的 `/data2/huangyongyang` 源码部署，将已知源码、数据、模型、升级目录、SAM3/YOLO项目和交付文件移入 `/data2/huangyongyang/sperm/`，各自原名称不变。默认仅检查/预览，`--apply` 才停机备份并执行；不是Git更新或重新安装。迁移沿用原镜像、Compose项目名、端口、GPU UUID、登录密钥和容器内 `/data` / `/models` 路径，不改数据库内容。此脚本不接管离线托管部署。

脚本检查其他容器挂载和可见宿主机进程，拒绝活动引用、Git worktree、常见Python虚拟环境、符号链接模型快照、目标重名、非同文件系统及未完成更新。实际配置必须与运行容器一致，并明确选择单张GPU UUID。执行前仍须所有用户保存退出，停止精子项目相关训练/独立服务，退出这些目录中的其他终端；进程检查不能证明所有不可见进程均已结束。

```bash
cd /data2/huangyongyang
python3 migrate_sperm_root.py
python3 migrate_sperm_root.py --apply
```

先读预览并确认通过，再运行第二条。脚本使用更新器相同的锁，停前端后复查任务，停止后端后完整备份database/storage，记录移动日志，再在新路径创建同镜像容器并验证Nginx首页及代理API。只修改当前.env的宿主机路径项和必要的当前JSON配置；不自动改写源码YAML中的硬编码路径，解析后的挂载/环境不一致会恢复并停止。SAM3/YOLO独立项目内部的硬编码数据路径或虚拟环境需要单独核对，不能将标注服务健康视为训练环境验收。

成功后：

```bash
cd /data2/huangyongyang/sperm/sperm-annotation
docker compose ps
python3 /data2/huangyongyang/sperm/update_3090.py --deployment /data2/huangyongyang/sperm/sperm-annotation --check
```

后续所有更新命令显式传新 `--deployment`，代码包/前端包的绝对路径也使用新sperm根目录；如果此前已归档至deploy，则脚本位于 `sperm/deploy/tools/update_3090.py`。不要再使用脚本旧的默认项目路径。原ACL随同文件系统内重命名保留，新sperm父目录提供通行权限；其他开发账号须为新Git仓库路径重新设置自己的safe.directory。

迁移记录、同批数据备份及失败前的新数据副本在 `sperm/.migration/`，限制为所有者访问。历史升级备份保留原样，其中包含旧路径；不得直接把迁移前备份交给普通更新器回滚，需结合迁移记录专门恢复。本次迁移不是历史备份路径的批量改写。

失败会尝试恢复原目录与同批数据库/storage。若主机中断或自动恢复未完成，用当前仍存在的脚本路径运行 `--recover`：

```bash
MIGRATOR=/data2/huangyongyang/sperm/migrate_sperm_root.py
[ -f "$MIGRATOR" ] || MIGRATOR=/data2/huangyongyang/migrate_sperm_root.py
python3 "$MIGRATOR" --recover
```

不要删除迁移记录或自行覆盖同名目录。已完成或已恢复的迁移记录会阻止重复执行；如需新的迁移尝试，先核对并归档原记录。当前验证为临时真实文件移动/SQLite备份恢复及模拟Docker/锁，尚无真实Linux Compose与GPU验收，部署方必须先执行只读预检查并核对实际数据。

先停旧后端和新后端，完整备份，确认没有写入或 Tracking：

```bash
docker compose stop
```

复制旧 `backend/data/app.db` 到实际 `APP_DATA_ROOT/database/app.db`，复制整个旧 `backend/storage` 内容到 `APP_DATA_ROOT/storage`。SQLite 若仍存在有效 WAL，不能只拷主文件；优先正常停机后备份整个数据库目录。旧 `backend/track_data/<id>` 逐个迁移至 `storage/media/<id>`，不覆盖同名素材。

启动会增量建表，不删除 A/B/F 历史。缺少完整快照的旧任务保持只读，不能猜测补帧。已有数据若记录了跨机器绝对路径，需要确认原视频能按媒体 ID 找到后再做业务验收，不能以登录成功代替迁移成功。

## 8. 更新、备份与恢复

微流控重筛排队任务在后端重启时会取消。管理员需要恢复指定批次时，在确认新版健康后，向数据库目录单独写入 `flow-resume.json`，格式与 `POST /api/flow/rescreen` 请求体相同，最多 500 段。只使用暂停批次内已核实的媒体 ID 和对应轮次。后端下次启动将清单改名为带随机编号的 `.accepted.json`，按系统任务排队，仍检查人工操作、版本和重复重筛。检查 review.log 的 flow.rescreen_batch 与 flow.resume_skipped，已接收不代表已完成。常规更新不创建此文件。

### 已有 Git + Compose 部署的快速更新脚本

`scripts/update_server.py` 用于 Linux 上已有的 main 分支源码部署，默认目录 `/data2/huangyongyang/sperm-annotation`。可将这个单文件另存为服务器上的 `update_3090.py`；它依赖**原项目中已有**的 `scripts/offline_update.py`，无需 pip 安装。Python 3.10+、Git、Docker Compose 和可读写实际数据目录的权限需已具备；它不用于首次安装，也不接管 `.offline` 管理的部署。

先通知所有使用者保存退出，确保统计导出和下载完成；脚本能自动检查追踪和训练集导出，但不能从独立进程读取统计导出的内存任务。配置、数据和镜像操作均在服务器进行，本地仅需传脚本。可在 tmux 中执行，断开 SSH 后重新 attach 查看。

```bash
# 首次建议先检查；不联网拉取、不构建、不停止服务。
python3 /data2/huangyongyang/update_3090.py --check
# 正式更新；默认使用上述项目目录。
python3 /data2/huangyongyang/update_3090.py
# 其他部署目录可以显式指定。
python3 /路径/update_3090.py --deployment /原项目目录
```

脚本核对运行中后端源码与本地 Git/上次部署记录的指纹，拒绝未知运行版本、脏工作区、降级、兼容契约变化、配置漂移或磁盘不足；不执行 reset、stash、git clean 或模型重新下载。fetch 后固定 origin/main 的提交，快进源码，使用保留的自定义 GPU 配置构建前后端镜像，不加 --pull。新的环境、端口、挂载、GPU 分配等保护项与旧配置不同会停止，须先人工审查，不会悄悄覆盖原设置。

构建期间旧服务继续运行，输出实时写入脚本打印的私有日志；可以另开终端 `tail -f /实际日志路径`。构建和预检成功后关闭前端入口，复查后台任务并停止后端，完整复制 database/storage、校验 SQLite，随后切换到固定新镜像并检查首页和代理 API。成功后只更新原 `.env` 的 BACKEND_IMAGE / FRONTEND_IMAGE 为本次唯一镜像标签，其他配置不变；普通 docker compose 命令继续有效。浏览器需 Ctrl+F5，并核对原账号、标注及真实追踪/导出。

更新子进程保留终端的大小写 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY / NO_PROXY、证书与 Git 配置环境变量，但不继承 COMPOSE_FILE、BACKEND_IMAGE 等部署覆盖值。若终端 `git ls-remote origin refs/heads/main` 成功、旧脚本却在 fetch 时连接 GitHub 超时，先替换为最新脚本，并在该成功终端中执行；已有 tmux 会话的代理环境可能与新 SSH 会话不同。fetch 失败发生在构建和停机之前，旧服务继续运行，修复网络后直接重试；不要关闭 TLS 校验或重置业务数据。

#### 从本地上传源码，跳过服务器 GitHub 拉取

交付文件可集中到 `/data2/huangyongyang/deploy/`：更新工具放 `tools/`，代码bundle与编译前端ZIP按提交放 `packages/<提交号>/`，旧安装ZIP放 `archives/`，ACL备份放 `permissions/`。更新命令中的脚本、--git-bundle和--frontend-bundle使用对应新绝对路径即可；项目、database/storage、模型及 `<项目名>-updates/` 的实际运行路径保持原位。整理只归档交付文件，不迁移业务目录或重启服务，更新/恢复任务结束后进行。

本地可制作增量 Git bundle，将它和最新 `update_3090.py` 一起上传。bundle 只含指定分支已提交的改动，不打包未提交文件、.env、视频、数据库或 SAM3 目录；以服务器已具备的提交作为前置条件。例：服务器运行 b291a7a、本地 main 已到目标版本时，在本地仓库执行 `git bundle create output/deployment/source.bundle main ^b291a7a`。不要把服务器没有的提交作为前置条件；完整 Git 历史不等于需要上传全部历史。

上传后，在服务器运行：

```bash
python3 /data2/huangyongyang/update_3090.py --git-bundle /data2/huangyongyang/source.bundle --check
python3 /data2/huangyongyang/update_3090.py --git-bundle /data2/huangyongyang/source.bundle
```

若服务器在 npm ci 下载阶段超时，可另上传与目标提交一致的已编译前端 ZIP，并在上述命令中追加 `--frontend-bundle /绝对路径/frontend-dist.zip`。脚本检查清单格式 annotation-frontend-dist-v1、提交号、所有文件 SHA256 和源码中的 nginx.conf，拒绝坏路径或错误版本；随后跳过前端 Node/npm 阶段，只基于已有 nginx:1.27-alpine 镜像复制静态文件。后端仍正常构建，已有依赖缓存可复用。此方式不承诺后端缺失依赖或基础镜像也完全离线。前端包必须由可信发布方在目标源码上完成构建，不能用旧 dist 冒充新版本。

静态前端构建上下文的公开目录必须为755、文件为644，生成的镜像也会给Nginx静态目录添加读取/目录通行权限。更新进程的umask仍为077以保护密钥和备份，不能让它导致COPY后的页面只有root可读。旧脚本若在网页健康检查时出现403并已自动回滚，替换更新脚本后使用同批代码包及前端包重试；不必重编译前端，不要对整个项目或数据目录执行chmod 777。

先预检查通过，再执行第二条；团队应已保存退出。脚本验证包及其前置提交，直接从文件读取 main，继续沿用版本祖先、配置保护、构建、备份与恢复检查，不访问 origin；不支持带新包执行 --recover。缺失/损坏包或前置提交缺失时停止，不会自动改用联网拉取。更新完成后仍可使用原 GitHub origin 继续开发；该包固定在打包提交，不会自动包含以后新提交。此方式仍在服务器构建镜像，构建依赖下载未必离线；完全离线交付应使用完整镜像包流程。

备份、旧镜像标记与版本状态存放在项目的**同级** `<项目名>-updates/`，例如 `/data2/huangyongyang/sperm-annotation-updates/`；不进入 Git 或 Docker build context。完整视频备份可能耗时，不能把“快速更新”理解为跳过备份。配置备份含密钥，默认限制访问，不外传。

切换失败会尝试恢复原镜像；新后端启动过时恢复同批旧 database/storage，并在原目录旁保留恢复前的数据副本。自动恢复未完成或主机意外中断后，脚本保留 pending.json，禁止开始新更新。使用：

```bash
python3 /data2/huangyongyang/update_3090.py --recover
```

恢复后新产生的数据只保留在副本中，不会自动并入旧数据库。备份目录含当次脚本和配套 helper；必要时运行该目录内的 `update_server.py --deployment /原项目目录 --recover`。如果恢复在目录复制/换名期间再次中断，工具可能为防覆盖而停止，需人工核对各副本，不能删除目录或 pending.json 强行绕过。此工具没有自动删除旧镜像/备份或自动清理磁盘的功能。

当前只完成隔离文件和模拟 Docker/Git 的事务测试；无本机 Docker，尚未完成隔离 Compose 容器或实际 3090 验收。正式服务器先执行 --check，健康通过仍需真实视频验收；不把模拟测试视为实际部署验证。

联网源码部署：安排停写，完整备份实际 database、storage、`.env` 和模型来源，更新至已验收的源码标签后运行 `deploy.sh` / `deploy.ps1`；预构建方式改 `.env` 镜像版本后 pull/up。源码和数据分开存放，不对业务目录执行 git clean。SQLite 有 WAL 时不能只复制 app.db；停后端后备份整个数据库目录。

离线管理的部署按第 6 节升级。运维文件保存在**原部署目录**：

```text
.offline/
  current-compose.json  当前实际运行配置（包含部署密钥，不外传）
  state.json            当前已安装版本、源码提交、镜像标识
  pending.json          仅未完成操作存在，供中断恢复使用
  logs/                 每次检查、升级、恢复的日志
  backups/<备份编号>/   对应升级前配置、镜像身份及完整数据库/素材备份
```

旧镜像保留在本机 Docker 中，并打上 `annotation-offline-backup` 标签；备份目录记录镜像身份，不重复导出整份旧镜像归档。需要回滚时不能清理这些镜像。上述目录不是源码缓存，不能随着代码整理、容器清理或 Git 更新删除。磁盘备份只保护本机升级过程，部署方仍需安排独立的数据备份。

升级中失败时，查看脚本给出的日志与恢复状态。出现断电或终端中断，工具保留未完成操作记录；在重试升级前恢复：

```bash
bash /新包目录/update-offline.sh /原部署目录 --recover
```

恢复依据已记录的阶段和备份，不把未完成的升级标为成功。命令失败时继续依据该次日志定位，不删除恢复记录来绕过检查。若新包被移走，可使用备份内保存的工具执行 `python3 /原部署目录/.offline/backups/<备份编号>/offline_update.py /原部署目录 --recover`。文件 SHA256 用于发现传输损坏，不是发布者数字签名；升级包应通过既定可信交付渠道取得。

需要主动回退已完成的升级时，使用当前版本对应的上一次升级备份编号；工具不允许跨过后续升级直接恢复更早备份：

```bash
bash /新包目录/update-offline.sh /原部署目录 --rollback <备份编号> --restore-data
```

`--restore-data` 明确表示恢复升级前的同批数据库和 Storage。**回退后，升级之后产生的新标注不会出现在当前旧版本数据中。** 工具先保留回滚时的当前数据副本，再恢复旧配置、镜像和数据，供必要时人工核对。不能只换旧镜像继续使用可能已经迁移的新数据库，也不能把多次备份混合恢复。

### 历史专项修复

`scripts/build_compat_update.py` / `install_compat_update.sh` 仅保留 2026-09-29 Chrome 93 / HTTP 和媒体删除专项修复的追溯用途；仅支持其固定基线，不用于以后版本升级。常规更新统一使用完整镜像包和 `update-offline.sh`，验收当前素材列表的确认删除与刷新结果。历史专项测试记录见 [TESTING.md](TESTING.md#最近验证记录)。

## 9. 交付与验收

- 全新机器能从 README 完成安装，启动日志无 preflight_failed。
- 注册、登录、真实视频上传、标注保存、重新打开可恢复。
- B 逐帧显式提交、C 显式完成、YOLO/COCO 图像标签一致；旧接口和旧最终版本不能绕过导出门禁。
- 重建容器后账号、工作区、最终版本、训练 ZIP 和日志保留。
- GPU 模式额外用真实视频验证 Tracking、异常暂停、续追及显存表现；CPU CI 不替代 GPU 验收。
- 共享团队使用边界见根 README；公开访问要配 HTTPS 和组织访问控制。

项目提供 `scripts/docker_smoke.py` 对隔离容器执行真实上传、完整工作流、训练包与重建恢复验收；复现环境与结果统一记录在 [TESTING.md](TESTING.md)。
