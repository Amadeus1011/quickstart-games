# QuickStart Games

一条命令在一台 TencentOS / CentOS 系云服务器上部署「网页面板 + 可插拔游戏服」。

部署完成后，打开浏览器点按钮即可开服，首次启动自动拉镜像并下载游戏服务端。

## 一键部署

仓库为私有，服务器上需要带上 GitHub Token（`repo` 权限即可）：

```bash
# 把 $GH_TOKEN 换成你的 PAT
bash <(curl -fsSL -H "Authorization: token $GH_TOKEN" \
  https://raw.githubusercontent.com/Amadeus1011/quickstart-games/main/setup.sh)
```

若把仓库改为公开，可以直接用 jsDelivr（国内更快）：

```bash
bash <(curl -fsSL https://cdn.jsdelivr.net/gh/Amadeus1011/quickstart-games@main/setup.sh)
```

也可以先下载再执行（更安全，可以先看脚本内容）：

```bash
curl -fsSLO https://raw.githubusercontent.com/Amadeus1011/quickstart-games/main/setup.sh
less setup.sh
sudo bash setup.sh
```

> 私有仓库时，脚本内部 `git clone` 也需要凭证：
> `REPO_URL=https://<PAT>@github.com/Amadeus1011/quickstart-games.git bash setup.sh`

### 用 Release 资产（推荐，版本固定）

每个版本都有一条固定的下载地址，不随 `main` 变动：

```bash
# 下载 v1.0.0 的 setup.sh（私有仓库需要 token）
curl -fL -H "Authorization: token $GH_TOKEN" -o setup.sh \
  https://github.com/Amadeus1011/quickstart-games/releases/download/v1.0.0/setup.sh

sudo REPO_URL="https://<PAT>@github.com/Amadeus1011/quickstart-games.git" \
     REPO_REF=v1.0.0 bash setup.sh
```

用 `gh` 更省事（自动带凭证）：

```bash
gh release download v1.0.0 -R Amadeus1011/quickstart-games -p setup.sh -O setup.sh --clobber
```

发布新版本：

```bash
git tag -a v1.0.1 -m "v1.0.1" && git push origin v1.0.1
gh release create v1.0.1 setup.sh --title "v1.0.1" --notes "更新说明"
```

脚本做的事：安装 Docker 与 compose 插件 → 克隆本仓库到 `/opt/quickstart` → 把 `games/*` 复制到 `/srv/games`（已存在则跳过）→ 构建并启动面板容器 → 打印访问地址与随机密码。

可用环境变量覆盖：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PANEL_PORT` | `8080` | 面板端口 |
| `PANEL_PASSWORD` | 随机生成 | 面板登录密码 |
| `GAMES_DIR` | `/srv/games` | 游戏目录（绝对路径；容器内使用相同路径，脚本自动处理） |
| `INSTALL_DIR` | `/opt/quickstart` | 脚本仓库与密码文件位置 |
| `REPO_URL` / `REPO_REF` | 见脚本头 | 用于非本人仓库或私有 fork |

## 使用

1. 安全组放行面板端口（建议只对自己的 IP 开放）。
2. 浏览器打开 `http://<公网IP>:8080`，用部署结束打印的密码登录。
3. 点「启动」，首次会拉镜像并下载服务端，面板显示日志进度；完成后点「日志」可看实时输出。
4. 按卡片上列出的端口在安全组放行 TCP/UDP（`meta.json` 的 `ports`）。
5. 游戏客户端连接 `服务器IP:端口`。

## 内置游戏

| 目录 | 游戏 | 服务端 | 端口 | 备注 |
|---|---|---|---|---|
| `games/tf2` | Team Fortress 2 | SteamCMD app `232250` | 27015 UDP/TCP、27020 UDP | 免费游戏，约 1GB 内存、15GB 磁盘 |

## 目录结构

```
.
├─ setup.sh              # 唯一入口
├─ panel/                # Flask 面板（容器运行，读取 games/*/meta.json）
│  ├─ app.py
│  └─ Dockerfile
└─ games/
   └─ tf2/               # 一个游戏 = 一个目录
      ├─ meta.json       # 面板展示：名称、描述、端口
      ├─ compose.yml     # 服务定义（数据挂 ./data）
      ├─ .env            # 端口、镜像参数
      ├─ Dockerfile
      └─ entrypoint.sh
```

## 新增游戏（不用改面板代码）

```bash
cp -r games/tf2 games/<新游戏>   # 1. 复制样板
# 2. 改 meta.json（名称/端口）、compose.yml（镜像/环境变量）、.env（端口）
# 3. 面板点「启动」即可
```

约定：数据一律挂在 `./data`，端口写进 `.env`，这样备份与端口登记都能统一处理。

## 备份（建议，竞价实例必做）

数据在 `/srv/games/<slug>/data`，把该目录定期同步到 COS 即可：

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

**拉镜像超时**（Docker Hub 国内受限）

```bash
cat >/etc/docker/daemon.json <<'JSON'
{ "registry-mirrors": ["https://docker.m.daocloud.io"] }
JSON
systemctl restart docker
```

**面板打不开**：确认安全组已放行 `PANEL_PORT`，且 `docker ps` 里 `quickstart-panel` 为 Up。

**首次启动很久**：TF2 服务端约 15GB，下载时间取决于带宽；`docker logs -f game-tf2` 可看进度。

**改端口**：改 `games/<slug>/.env` 后点「重启」，并同步更新安全组。

## 安全

- 面板默认只暴露一个端口，务必限制来源 IP，并改强密码。
- 面板挂载了 `/var/run/docker.sock`，等价于宿主机高权限，不要对公网无鉴权开放。
- 游戏进程用容器隔离，不直接在宿主机装服务端；`data/` 之外的改动重启即丢失。
