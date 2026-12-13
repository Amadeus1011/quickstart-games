# QuickStart Games

一条命令在一台 TencentOS / CentOS 系云服务器上部署「网页面板 + 可插拔游戏服」。

部署完成后，打开浏览器点按钮即可开服，首次启动自动拉镜像并下载游戏服务端。

## 一键部署

服务器上执行这一条（root，TencentOS / CentOS / Ubuntu 均可）：

```bash
bash <(curl -fsSL https://cdn.jsdelivr.net/gh/Amadeus1011/quickstart-games@main/setup.sh)
```

备选地址（jsDelivr 被墙或缓存未更新时用）：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Amadeus1011/quickstart-games/main/setup.sh)
```

不想直接执行，可以先看再跑：

```bash
curl -fsSLO https://raw.githubusercontent.com/Amadeus1011/quickstart-games/main/setup.sh
less setup.sh
sudo bash setup.sh
```

想固定到某个版本（推荐生产用），见下面「用 Release 资产」。

### 用 Release 资产（版本固定）

每个版本有一条不变的下载地址，`REPO_REF` 一起钉住，避免踩到 `main` 的改动：

```bash
sudo REPO_REF=v1.0.0 bash <(curl -fsSL https://cdn.jsdelivr.net/gh/Amadeus1011/quickstart-games@v1.0.0/setup.sh)
```

或用 GitHub Release 直链：

```bash
curl -fsSL -o setup.sh https://github.com/Amadeus1011/quickstart-games/releases/download/v1.0.0/setup.sh
sudo REPO_REF=v1.0.0 bash setup.sh
```

发布新版本：

```bash
git tag -a v1.0.1 -m "v1.0.1" && git push origin v1.0.1
gh release create v1.0.1 setup.sh --title "v1.0.1" --notes "更新说明"
```

脚本做的事：安装 Docker 与 compose 插件 → 克隆本仓库到 `/opt/quickstart` → 安装或更新游戏模板元数据和原创封面（保留已有配置与存档）→ 显示构建进度并构建面板容器 → 启动面板 → 打印访问地址与随机密码。TencentOS Server 4 会使用兼容的 CentOS 9 Docker CE 软件源。

可用环境变量覆盖：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PANEL_PORT` | `8080` | 面板端口 |
| `PANEL_PASSWORD` | 随机生成 | 面板登录密码 |
| `GAMES_DIR` | `/srv/games` | 游戏目录（绝对路径；容器内使用相同路径，脚本自动处理） |
| `INSTALL_DIR` | `/opt/quickstart` | 脚本仓库与密码文件位置 |
| `REPO_URL` / `REPO_REF` | 见脚本头 | 用于非本人仓库或私有 fork |
| `PANEL_BASE_IMAGE` | `docker:27-cli` | 面板构建所用基础镜像；网络受限时可指定可访问的镜像仓库镜像 |

## 使用

1. 安全组放行面板端口（建议只对自己的 IP 开放）。
2. 浏览器打开 `http://<公网IP>:8080`，用部署结束打印的密码登录。
3. 可先点「配置」填写游戏模板声明的参数，保存后启动；首次会拉镜像并下载服务端，面板显示启动状态和日志进度。
4. 按卡片上列出的端口在安全组放行 TCP/UDP（`meta.json` 的 `ports`）。
5. 游戏客户端连接 `服务器IP:端口`。

## 内置游戏

| 目录 | 游戏 | 服务端 | 端口 | 备注 |
|---|---|---|---|---|
| `games/tf2` | Team Fortress 2 | SteamCMD app `232250` | 27015 UDP/TCP、27020 UDP | 免费游戏，约 1GB 内存、15GB 磁盘 |
| `games/project-zomboid` | Project Zomboid | SteamCMD app `380870` | 16261、16262 UDP | 首次启动下载专用服务器；支持名称、密码、地图、玩家数、内存、Mod 和端口等设置 |

Project Zomboid 模板使用社区维护的非官方容器镜像，不代表 The Indie Stone 或 Valve 官方支持。第一次会下载服务端；2GB 主机仅适合尝试低人数、无 Mod 的流程验证，可能因内存不足而无法稳定启动，若失败建议升级到至少 4GB 并检查面板日志。镜像仓库可在面板配置中切换。

## 目录结构

```
.
├─ setup.sh              # 唯一入口
├─ panel/                # Flask 面板（容器运行，读取 games/*/meta.json）
│  ├─ app.py
│  ├─ assets/            # 通用原创占位封面
│  └─ Dockerfile
└─ games/
   ├─ tf2/                # TF2 游戏模板
   └─ project-zomboid/    # 独立的 PZ Compose、配置声明与封面
      ├─ meta.json         # 面板展示和配置字段声明
      ├─ cover.svg         # 原创游戏卡片封面
      ├─ compose.yml       # PZ 服务定义
      └─ .env              # 服务端设置和端口
```

## 配置与新增游戏

面板提供通用的元数据驱动配置表单：游戏在 `meta.json` 的 `settings` 声明字段、类型、默认值、分组和校验范围；通用代码负责展示、校验和安全写入 `.env`。游戏专属逻辑（例如 PZ 的 SteamCMD 下载就绪标志和容器数据目录 UID）由该游戏的 Compose 配置与 `meta.json` 声明，不把特例塞进通用表单。封面使用游戏目录内的原创 SVG；没有封面时显示通用封面。

配置通常需要先停止服务器，再保存并重新启动。密码字段不会回显到页面；留空会保留已保存的密码。启动是后台操作，不会在首次下载时阻塞网页请求；状态和构建/下载日志会持续显示。

```bash
mkdir -p games/<新游戏>
# 添加 meta.json、cover.svg（可选）、compose.yml 和 .env
# meta.json 可声明 settings、ports、dataOwnership 和 readyLogMarker
# 面板通用逻辑负责配置 UI；仅特殊运行行为才需要添加该游戏专属实现
```

约定：游戏数据持久化到模板下的专属目录；端口与服务端设置写进 `.env`，面板据此展示当前端口并提供统一备份路径。

## 备份（建议，竞价实例必做）

游戏数据在 `/srv/games/<slug>/` 下的持久化目录（TF2 使用 `data/`；PZ 使用 `ZomboidConfig/` 和 `ZomboidDedicatedServer/`），把对应目录定期同步到 COS 即可：

```bash
# /usr/local/bin/backup-games.sh
#!/usr/bin/env bash
for d in /srv/games/*/data; do
  [ -d "$d" ] || continue
  slug=$(basename "$(dirname "$d")")
  tar czf "/tmp/$slug-$(date +%F-%H).tar.gz" -C "$(dirname "$d")" data
  coscmd upload "/tmp/$slug-$(date +%F-%H).tar.gz" "/backup/$slug/"
done
```

`crontab -e` 加 `0 */2 * * * /usr/local/bin/backup-games.sh`。

## 常见问题

**拉镜像超时**（例如 `registry-1.docker.io` 连接超时）

先确认服务器能访问所配置的镜像仓库；镜像加速地址的可用性因网络环境而异。若 `/etc/docker/daemon.json` 不存在，可创建并配置一个可用的 registry mirror：

```bash
mkdir -p /etc/docker
cat >/etc/docker/daemon.json <<'JSON'
{ "registry-mirrors": ["https://docker.m.daocloud.io"] }
JSON
systemctl restart docker
docker pull docker:27-cli
```

如果该文件已存在，不要直接覆盖；先备份并将 `registry-mirrors` 合并到现有 JSON 配置。确认 `docker pull` 成功后，重新运行 `bash /opt/quickstart/setup.sh`。构建过程会输出详细进度，失败时以上方 Docker 错误为准。

**PZ 容器目录权限**：模板会在首次启动前创建存档目录，并将新目录属主设为容器要求的 UID/GID `1000:1000`。已有目录不会自动递归修改属主；若是旧部署产生的目录，请先备份，再按镜像文档检查权限。

**面板打不开**：确认安全组已放行 `PANEL_PORT`，且 `docker ps` 里 `quickstart-panel` 为 Up。

**首次启动很久**：TF2 服务端约 15GB，下载时间取决于带宽；`docker logs -f game-tf2` 可看进度。

**改端口**：改 `games/<slug>/.env` 后点「重启」，并同步更新安全组。

## 安全

- 面板默认只暴露一个端口，务必限制来源 IP，并改强密码。
- 面板挂载了 `/var/run/docker.sock`，等价于宿主机高权限，不要对公网无鉴权开放。
- 游戏进程用容器隔离，不直接在宿主机装服务端；`data/` 之外的改动重启即丢失。
