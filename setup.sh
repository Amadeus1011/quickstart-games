#!/usr/bin/env bash
# QuickStart 一键部署：安装 Docker -> 安装游戏模板 -> 启动网页面板
# 用法：bash <(curl -fsSL https://cdn.jsdelivr.net/gh/Amadeus1011/quickstart-games@main/setup.sh)
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/Amadeus1011/quickstart-games.git}"
REPO_REF="${REPO_REF:-main}"
INSTALL_DIR="${INSTALL_DIR:-/opt/quickstart}"
GAMES_DIR="${GAMES_DIR:-/srv/games}"
PANEL_PORT="${PANEL_PORT:-8080}"
PANEL_PASSWORD="${PANEL_PASSWORD:-}"
PANEL_BASE_IMAGE="${PANEL_BASE_IMAGE:-docker.m.daocloud.io/library/docker:27-cli}"
IS_TENCENT_CVM=false

say()  { printf '\033[1;32m[quickstart]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[quickstart]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[quickstart]\033[0m %s\n' "$*" >&2; exit 1; }

# 进程替换方式运行时需要 root
if [ -z "${QUICKSTART_ROOT_OK:-}" ] && [ "$(id -u)" -ne 0 ]; then
  die "请用 root 运行：sudo bash setup.sh"
fi

install_pkgs() {
  if command -v dnf >/dev/null 2>&1; then
    dnf install -y "$@"
  elif command -v yum >/dev/null 2>&1; then
    yum install -y "$@"
  elif command -v apt-get >/dev/null 2>&1; then
    apt-get update -y >/dev/null && DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
  else
    die "无法识别的系统，请手动安装 Docker 后重试"
  fi
}

ensure_commands() {
  local missing=()
  local command_name
  for command_name in "$@"; do
    command -v "$command_name" >/dev/null 2>&1 || missing+=("$command_name")
  done
  if [ "${#missing[@]}" -gt 0 ]; then
    install_pkgs "${missing[@]}"
  fi
}

is_tencentos4() {
  [ -r /etc/os-release ] || return 1
  . /etc/os-release
  [ "${VERSION_ID%%.*}" = "4" ] && {
    [ "${ID:-}" = "tencentos" ] || [[ "${PRETTY_NAME:-}" == *TencentOS* ]]
  }
}

configure_docker_repo() {
  if is_tencentos4; then
    say "检测到 TencentOS 4，使用腾讯云镜像站的 CentOS 9 Docker CE 软件源"
    repo_file=/etc/yum.repos.d/docker-ce.repo
    if [ -f "$repo_file" ] && ! grep -Eq 'download\.docker\.com/linux/centos|mirrors\.cloud\.tencent\.com/docker-ce/linux/centos' "$repo_file"; then
      die "检测到自定义 Docker 软件源 $repo_file。为避免覆盖配置，请检查或备份该文件，再运行安装脚本。"
    fi
    cat > "$repo_file" <<'EOF'
[docker-ce-stable]
name=Docker CE Stable - $basearch
baseurl=https://mirrors.cloud.tencent.com/docker-ce/linux/centos/9/$basearch/stable
enabled=1
gpgcheck=1
gpgkey=https://mirrors.cloud.tencent.com/docker-ce/linux/centos/gpg
EOF
  elif command -v dnf >/dev/null 2>&1; then
    dnf config-manager --add-repo https://mirrors.cloud.tencent.com/docker-ce/linux/centos/docker-ce.repo
  else
    yum-config-manager --add-repo https://mirrors.cloud.tencent.com/docker-ce/linux/centos/docker-ce.repo
  fi
}

# ---------- 1. Docker ----------
if ! command -v docker >/dev/null 2>&1; then
  say "安装 Docker（国内走腾讯云镜像源）"
  # 必须先写好仓库地址再执行任何 dnf 操作：dnf 会刷新全部仓库，
  # 旧的 docker-ce.repo 会让 dnf-plugins-core 安装阶段就直接失败。
  configure_docker_repo
  if command -v dnf >/dev/null 2>&1; then
    dnf install -y dnf-plugins-core
    dnf install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
  elif command -v yum >/dev/null 2>&1; then
    yum install -y yum-utils
    yum install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
  else
    curl -fsSL https://get.docker.com | sh
  fi
else
  say "Docker 已安装，跳过"
fi

systemctl enable --now docker >/dev/null 2>&1 || warn "docker 服务启动可能失败，请检查 systemctl status docker"

if ! docker compose version >/dev/null 2>&1; then
  say "安装 docker compose 插件"
  if command -v dnf >/dev/null 2>&1; then
    dnf install -y docker-compose-plugin
  elif command -v yum >/dev/null 2>&1; then
    yum install -y docker-compose-plugin
  else
    curl -fsSL https://get.docker.com | sh
  fi
fi

# 镜像加速：腾讯云 CVM 可直接使用内网 mirror.ccs.tencentyun.com，
# 无需账号且不受公网 Docker Hub 访问限制影响。
if curl -fsS --max-time 3 http://metadata.tencentyun.com/latest/meta-data/instance-id >/dev/null 2>&1; then
  IS_TENCENT_CVM=true
fi

if [ -f /etc/docker/daemon.json ]; then
  say "已存在 /etc/docker/daemon.json，保留现有镜像配置"
elif [ "$IS_TENCENT_CVM" = true ]; then
  say "检测到腾讯云 CVM，配置内网镜像加速 mirror.ccs.tencentyun.com"
  mkdir -p /etc/docker
  printf '%s\n' '{"registry-mirrors":["https://mirror.ccs.tencentyun.com"]}' > /etc/docker/daemon.json
  systemctl restart docker >/dev/null 2>&1 || warn "docker 重启失败，请检查 systemctl status docker"
else
  warn "未检测到腾讯云内网元数据；如拉取镜像超时，可自行配置 registry-mirrors"
fi

say "面板构建基础镜像：$PANEL_BASE_IMAGE"

# ---------- 2. 脚本仓库 ----------
ensure_commands git curl

SRC=""
SELF="${BASH_SOURCE[0]:-}"
if [ -n "$SELF" ] && [ -f "$SELF" ]; then
  CANDIDATE="$(cd "$(dirname "$SELF")" && pwd)"
  if [ -d "$CANDIDATE/games" ] && [ -d "$CANDIDATE/panel" ]; then
    SRC="$CANDIDATE"
    say "使用本地脚本目录：$SRC"
  fi
fi

if [ -z "$SRC" ]; then
  mkdir -p "$INSTALL_DIR"
  if [ -d "$INSTALL_DIR/.git" ]; then
    say "更新脚本仓库"
    git -C "$INSTALL_DIR" fetch --depth 1 origin "$REPO_REF"
    git -C "$INSTALL_DIR" reset --hard FETCH_HEAD
  else
    say "克隆脚本仓库：$REPO_URL"
    if ! git clone --depth 1 -b "$REPO_REF" "$REPO_URL" "$INSTALL_DIR"; then
      die "克隆失败。请设置 REPO_URL / REPO_REF 指向你自己的仓库，或使用 Gitee 镜像"
    fi
  fi
  SRC="$INSTALL_DIR"
fi

# ---------- 3. 游戏模板 ----------
mkdir -p "$GAMES_DIR"
for game_path in "$SRC"/games/*/; do
  [ -d "$game_path" ] || continue
  slug="$(basename "$game_path")"
  target="$GAMES_DIR/$slug"
  if [ -d "$target" ]; then
    say "游戏已存在，更新模板元数据：$slug"
    if ! cp -f "$game_path/meta.json" "$target/meta.json"; then
      warn "无法更新 $target/meta.json；请检查权限"
    fi
    if [ -f "$game_path/cover.svg" ]; then
      if ! cp -f "$game_path/cover.svg" "$target/cover.svg"; then
        warn "无法更新 $target/cover.svg；请检查权限"
      fi
    fi
    if [ -f "$game_path/compose.yml" ] && [ ! -f "$target/compose.yml" ]; then
      cp -a "$game_path/compose.yml" "$target/compose.yml"
    fi
    if [ -f "$game_path/.env" ] && [ ! -f "$target/.env" ]; then
      cp -a "$game_path/.env" "$target/.env"
    fi
    for template_file in compose.yml Dockerfile entrypoint.sh; do
      if [ -f "$game_path/$template_file" ] && [ ! -f "$target/$template_file" ]; then
        cp -a "$game_path/$template_file" "$target/$template_file"
      fi
    done
  else
    say "安装游戏模板：$slug"
    cp -a "$game_path" "$target"
  fi
done

# ---------- 4. 面板 ----------
mkdir -p "$INSTALL_DIR"
PASSWORD_FILE="$INSTALL_DIR/panel-password.txt"
if [ -z "$PANEL_PASSWORD" ] && [ -f "$PASSWORD_FILE" ]; then
  PANEL_PASSWORD="$(cat "$PASSWORD_FILE")"
  say "复用已有面板密码（$PASSWORD_FILE）"
fi
if [ -z "$PANEL_PASSWORD" ]; then
  PANEL_PASSWORD="$(tr -dc 'A-Za-z0-9' </dev/urandom 2>/dev/null | head -c 12 || true)"
  printf '%s\n' "$PANEL_PASSWORD" > "$PASSWORD_FILE"
  chmod 600 "$PASSWORD_FILE"
fi

SECRET_FILE="$INSTALL_DIR/panel-secret.txt"
if [ -f "$SECRET_FILE" ]; then
  PANEL_SECRET="$(cat "$SECRET_FILE")"
else
  PANEL_SECRET="$(tr -dc 'a-f0-9' </dev/urandom 2>/dev/null | head -c 32 || true)"
  printf '%s\n' "$PANEL_SECRET" > "$SECRET_FILE"
  chmod 600 "$SECRET_FILE"
fi

say "构建面板镜像（会显示拉取基础镜像和构建进度）"
if ! docker build --progress=plain \
  --build-arg "PANEL_BASE_IMAGE=$PANEL_BASE_IMAGE" \
  -t quickstart-panel:latest "$SRC/panel"; then
  die "面板镜像构建失败。请根据上方 Docker 错误检查服务器磁盘空间、DNS、出站 HTTPS 和基础镜像仓库连通性。
若配置镜像加速，请先备份并合并已有 /etc/docker/daemon.json，不要直接覆盖现有配置；修改后运行：
  systemctl restart docker
  docker pull \"$PANEL_BASE_IMAGE\"
拉取成功后重新运行本脚本即可。也可设置 PANEL_BASE_IMAGE 指向可访问的镜像仓库。"
fi

say "启动面板容器"
docker rm -f quickstart-panel >/dev/null 2>&1 || true
docker run -d --name quickstart-panel --restart unless-stopped \
  -p "${PANEL_PORT}:8080" \
  -e PANEL_PASSWORD="$PANEL_PASSWORD" \
  -e PANEL_SECRET="$PANEL_SECRET" \
  -e GAMES_DIR="$GAMES_DIR" \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$GAMES_DIR":"$GAMES_DIR" \
  quickstart-panel:latest >/dev/null

# ---------- 5. 输出 ----------
PUBLIC_IP="$(curl -fsS --max-time 5 http://metadata.tencentyun.com/latest/meta-data/public-ipv4 2>/dev/null \
  || curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null \
  || echo '服务器公网IP')"

cat <<EOF

============================================================
 部署完成

 面板地址： http://$PUBLIC_IP:$PANEL_PORT
 面板密码： $PANEL_PASSWORD   （已保存到 $INSTALL_DIR/panel-password.txt）
 游戏目录： $GAMES_DIR

 下一步：
   1. 安全组放行 TCP $PANEL_PORT（建议只对自己的 IP 开放）
   2. 打开面板，点对应游戏的「启动」，首次会自动下载镜像与服务端
   3. 游戏端口见面板卡片上的提示，需同时在安全组放行

 管理命令：
   docker logs -f quickstart-panel      # 面板日志
   docker restart quickstart-panel      # 重启面板
============================================================
EOF
