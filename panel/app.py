import hmac
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template_string, request, send_file, session, url_for

GAMES_DIR = Path(os.environ.get("GAMES_DIR", "/srv/games"))
PANEL_PASSWORD = os.environ.get("PANEL_PASSWORD", "")

app = Flask(__name__)
app.secret_key = os.environ.get("PANEL_SECRET") or os.urandom(32).hex()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

ACTIONS = {"start": ["up", "-d"], "stop": ["down"], "restart": ["restart"]}
OPERATIONS = {}
OPERATIONS_LOCK = threading.RLock()
READY_CHECK_TIMES = {}
READY_GAMES = set()


def load_games():
    games = []
    if not GAMES_DIR.is_dir():
        return games
    for path in sorted(GAMES_DIR.iterdir()):
        meta_file = path / "meta.json"
        if not (path.is_dir() and meta_file.is_file()):
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        meta["slug"] = path.name
        games.append(meta)
    return games


def get_game(slug):
    return next((g for g in load_games() if g["slug"] == slug), None)


def load_env(slug):
    values = {}
    env_file = GAMES_DIR / slug / ".env"
    if not env_file.is_file():
        return values
    for line in env_file.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key.strip()):
            continue
        value = value.strip()
        if value.startswith('"'):
            try:
                value = json.loads(value).replace("$$", "$")
            except json.JSONDecodeError:
                pass
        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1].replace("\\'", "'")
        values[key.strip()] = value
    return values


def get_missing_required_settings(game):
    values = load_env(game["slug"])
    missing = []
    for setting in game.get("settings", []):
        value = values.get(setting["key"], str(setting.get("default", "")))
        invalid_length = len(value) < setting.get("minLength", 0)
        if setting.get("required") and (not value.strip() or invalid_length) and not setting.get("allowEmpty"):
            missing.append(setting["label"])
    return missing


def configured_ports(game):
    values = load_env(game["slug"])
    mappings = game.get("portSettings", [])
    if not mappings:
        return game.get("ports", [])
    ports = []
    for mapping in mappings:
        value = values.get(mapping["key"], str(mapping.get("default", "")))
        try:
            port = int(value)
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 65535:
            ports.append(f"{port}/{mapping['protocol']}")
    return ports


def save_env(slug, updates):
    env_file = GAMES_DIR / slug / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    output = []
    seen = set()
    for line in lines:
        key, separator, _ = line.partition("=")
        key = key.strip()
        if separator and key in updates:
            value = json.dumps(updates[key], ensure_ascii=False).replace("$", "$$")
            output.append(f"{key}={value}")
            seen.add(key)
        else:
            output.append(line)
    for key, value in updates.items():
        if key in seen:
            continue
        encoded = json.dumps(value, ensure_ascii=False).replace("$", "$$")
        output.append(f"{key}={encoded}")

    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=env_file.parent, delete=False
        ) as temporary:
            temporary.write("\n".join(output) + "\n")
            temporary_path = temporary.name
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, env_file)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def run_compose(slug, *args, timeout=1800):
    return subprocess.run(
        ["docker", "compose", "-p", f"game-{slug}", *args],
        cwd=str(GAMES_DIR / slug),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def container_status(slug):
    try:
        containers = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project=game-{slug}"],
            capture_output=True,
            text=True,
        )
    except OSError as error:
        raise RuntimeError(f"无法执行 Docker：{error}") from error
    if containers.returncode != 0:
        raise RuntimeError((containers.stderr or "无法读取 Docker 容器状态").strip())
    container_ids = containers.stdout.split()
    if not container_ids:
        return "stopped"
    try:
        result = subprocess.run(
            ["docker", "inspect", "--format={{.State.Status}}", *container_ids],
            capture_output=True,
            text=True,
        )
    except OSError as error:
        raise RuntimeError(f"无法检查 Docker 容器：{error}") from error
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "无法检查 Docker 容器").strip())
    states = set(result.stdout.split())
    if "running" in states:
        return "running"
    if "restarting" in states:
        return "restarting"
    if "created" in states or "paused" in states:
        return "starting"
    return "error"


def game_state(game, operation=None):
    state = container_status(game["slug"])
    ready_marker = game.get("readyLogMarker")
    if state != "running":
        with OPERATIONS_LOCK:
            READY_CHECK_TIMES.pop(game["slug"], None)
            READY_GAMES.discard(game["slug"])
    elif game["slug"] in READY_GAMES:
        return "running"
    if state == "running" and ready_marker:
        if operation is None:
            operation = operation_snapshot(game["slug"])
        if operation and operation.get("ready"):
            return "running"
        if operation and operation.get("status") in {"queued", "running"}:
            return "starting"
        now = time.monotonic()
        with OPERATIONS_LOCK:
            last_check = READY_CHECK_TIMES.get(game["slug"], 0)
            if now - last_check < 15:
                return "starting"
            READY_CHECK_TIMES[game["slug"]] = now
        try:
            containers = subprocess.run(
                [
                    "docker", "ps", "-q",
                    "--filter", f"label=com.docker.compose.project=game-{game['slug']}",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if containers.returncode != 0:
                raise RuntimeError((containers.stderr or "无法检查启动容器").strip())
            container_ids = containers.stdout.split()
            if not container_ids:
                return "starting"
            result = subprocess.run(
                ["docker", "logs", "--tail", "300", container_ids[0]],
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"无法读取启动日志：{error}") from error
        if result.returncode != 0:
            raise RuntimeError((result.stderr or "无法读取启动日志").strip())
        if ready_marker not in result.stdout + result.stderr:
            return "starting"
        with OPERATIONS_LOCK:
            READY_GAMES.add(game["slug"])
            operation = OPERATIONS.get(game["slug"])
            if operation:
                operation["ready"] = True
    return state


def operation_snapshot(slug):
    with OPERATIONS_LOCK:
        operation = OPERATIONS.get(slug)
        if not operation:
            return None
        return dict(operation)


def run_action_background(slug, action):
    timeout = 6 * 60 * 60 if action == "start" else 30 * 60
    process = None
    try:
        process = subprocess.Popen(
            ["docker", "compose", "-p", f"game-{slug}", *ACTIONS[action]],
            cwd=str(GAMES_DIR / slug),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        output_queue = queue.Queue()

        def read_output():
            try:
                for line in process.stdout:
                    output_queue.put(line)
            finally:
                output_queue.put(None)

        threading.Thread(target=read_output, daemon=True).start()
        deadline = time.monotonic() + timeout
        reader_finished = False
        while not reader_finished or process.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                process.wait()
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                line = output_queue.get(timeout=min(1, remaining))
            except queue.Empty:
                continue
            if line is None:
                reader_finished = True
                continue
            with OPERATIONS_LOCK:
                operation = OPERATIONS.get(slug)
                if operation:
                    operation["output"] = (operation["output"] + line)[-20000:]
        status = "succeeded" if process.returncode == 0 else "failed"
        output = ""
    except subprocess.TimeoutExpired as error:
        output = f"\n操作超过时间限制（{error.timeout} 秒），请查看容器日志。"
        status = "failed"
    except OSError as error:
        output = f"\n无法执行 Docker Compose：{error}"
        status = "failed"
    with OPERATIONS_LOCK:
        operation = OPERATIONS.get(slug)
        if operation:
            operation.update(status=status)
            if output:
                operation["output"] = (operation["output"] + output)[-20000:]


def validate_setting(setting, raw_value):
    value = str(raw_value).lower() if isinstance(raw_value, bool) else str(raw_value).strip()
    if setting.get("type") == "textarea":
        # 多行输入按行拆成游戏要求的分号分隔格式
        value = ";".join(part.strip() for part in re.split(r"[\r\n]+", value) if part.strip())
    if any(character in value for character in ("\n", "\r", "\x00")):
        raise ValueError("不能包含换行符或空字符")
    if setting.get("required") and not value.strip() and not setting.get("allowEmpty"):
        raise ValueError("此项为必填")
    if len(value) > setting.get("maxLength", 256):
        raise ValueError(f"最多 {setting.get('maxLength', 256)} 个字符")
    if len(value) < setting.get("minLength", 0):
        raise ValueError(f"至少 {setting['minLength']} 个字符")
    if not value and not setting.get("required"):
        return value
    if setting.get("type") == "number":
        try:
            number = int(value)
        except ValueError as error:
            raise ValueError("请输入整数") from error
        if number < setting.get("min", number) or number > setting.get("max", number):
            raise ValueError(f"请输入 {setting.get('min')} 到 {setting.get('max')} 之间的数值")
    if setting.get("type") == "select":
        options = setting.get("options", [])
        allowed = [str(option.get("value") if isinstance(option, dict) else option) for option in options]
        if value not in allowed:
            raise ValueError("请选择列表中的选项")
    if setting.get("type") == "boolean" and value not in {"true", "false"}:
        raise ValueError("请选择是或否")
    if setting.get("pattern") and not re.fullmatch(setting["pattern"], value):
        raise ValueError(setting.get("patternMessage", "格式不正确"))
    return value


def prepare_game_directories(game):
    game_root = (GAMES_DIR / game["slug"]).resolve()
    ownership = game.get("dataOwnership", {})
    uid = ownership.get("uid")
    gid = ownership.get("gid")
    if uid is None or gid is None:
        return
    for relative_path in ownership.get("paths", []):
        directory = (game_root / relative_path).resolve()
        if not directory.is_relative_to(game_root):
            raise ValueError(f"游戏数据目录超出模板目录：{relative_path}")
        existed = directory.exists()
        directory.mkdir(parents=True, exist_ok=True)
        if not existed:
            os.chown(directory, int(uid), int(gid))


COVER_FILENAMES = ("cover.svg", "cover.png", "cover.jpg", "cover.webp")


def get_game_cover(game):
    game_root = (GAMES_DIR / game["slug"]).resolve()
    candidates = [game["cover"]] if game.get("cover") else list(COVER_FILENAMES)
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate or Path(candidate).name != candidate:
            continue
        cover_path = (game_root / candidate).resolve()
        if cover_path.is_relative_to(game_root) and cover_path.is_file():
            return url_for("game_cover", slug=game["slug"], filename=candidate)
    return None


def authed():
    return bool(session.get("ok"))


@app.post("/login")
def login():
    password = request.form.get("password", "")
    if PANEL_PASSWORD and hmac.compare_digest(password.encode(), PANEL_PASSWORD.encode()):
        session["ok"] = True
        return redirect(url_for("index"))
    return render_template_string(LOGIN_HTML, error="密码错误"), 401


@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.get("/")
def index():
    if not authed():
        return render_template_string(LOGIN_HTML, error=None)
    return render_template_string(DASHBOARD_HTML)


@app.get("/covers/<slug>/<filename>")
def game_cover(slug, filename):
    if not authed():
        return "unauthorized", 401
    if Path(filename).name != filename:
        return "not found", 404
    game = get_game(slug)
    if game is None:
        return "not found", 404
    allowed = [game["cover"]] if game.get("cover") else list(COVER_FILENAMES)
    if filename not in allowed:
        return "not found", 404
    cover_path = (GAMES_DIR / slug / filename).resolve()
    game_root = (GAMES_DIR / slug).resolve()
    if not cover_path.is_relative_to(game_root) or not cover_path.is_file():
        return "not found", 404
    return send_file(cover_path)


@app.get("/assets/<filename>")
def panel_asset(filename):
    if not authed():
        return "unauthorized", 401
    if Path(filename).name != filename:
        return "not found", 404
    return send_file(Path(__file__).parent / "assets" / filename)


@app.get("/api/games")
def api_games():
    if not authed():
        return jsonify(error="unauthorized"), 401
    games = []
    for game in load_games():
        try:
            state = game_state(game)
            status_error = None
        except RuntimeError as error:
            state = "unknown"
            status_error = str(error)
        operation = operation_snapshot(game["slug"])
        busy = bool(operation and operation["status"] in {"queued", "running"})
        public_operation = None
        if operation:
            public_operation = {
                "action": operation["action"],
                "status": operation["status"],
                "ready": operation.get("ready", False),
            }
        games.append({
            **game,
            "ports": configured_ports(game),
            "coverUrl": get_game_cover(game),
            "state": "starting" if busy else state,
            "running": state == "running",
            "operation": public_operation,
            "statusError": status_error,
            "missingSettings": get_missing_required_settings(game),
        })
    return jsonify(games)


@app.post("/api/games/<slug>/<action>")
def api_action(slug, action):
    if not authed():
        return jsonify(error="unauthorized"), 401
    if get_game(slug) is None:
        return jsonify(error="not found"), 404
    if action not in ACTIONS:
        return jsonify(error="bad action"), 400
    game = get_game(slug)
    missing = get_missing_required_settings(game) if action == "start" else []
    if missing:
        return jsonify(ok=False, error="请先配置必填项：" + "、".join(missing)), 400
    with OPERATIONS_LOCK:
        previous = OPERATIONS.get(slug)
        if previous and previous["status"] in {"queued", "running"}:
            return jsonify(ok=False, error="该游戏正在处理中，请稍候。"), 409
        OPERATIONS[slug] = {"action": action, "status": "queued", "output": "", "ready": False}
        READY_GAMES.discard(slug)
        READY_CHECK_TIMES.pop(slug, None)
    try:
        if action in {"start", "restart"}:
            try:
                prepare_game_directories(game)
            except PermissionError as error:
                with OPERATIONS_LOCK:
                    OPERATIONS[slug].update(status="failed", output=str(error))
                return jsonify(error=f"无法准备游戏存档目录权限：{error}"), 500
        with OPERATIONS_LOCK:
            OPERATIONS[slug]["status"] = "running"
        worker = threading.Thread(target=run_action_background, args=(slug, action), daemon=True)
        worker.start()
    except (OSError, ValueError, RuntimeError) as error:
        with OPERATIONS_LOCK:
            OPERATIONS[slug].update(status="failed", output=str(error))
        return jsonify(ok=False, error=str(error)), 500
    return jsonify(ok=True, status="running", output="操作已提交。首次启动可能需要下载服务端，请查看日志。"), 202


@app.route("/api/games/<slug>/settings", methods=["GET", "POST"])
def api_game_settings(slug):
    if not authed():
        return jsonify(error="unauthorized"), 401
    game = get_game(slug)
    if game is None:
        return jsonify(error="not found"), 404
    settings = game.get("settings", [])
    current = load_env(slug)
    if request.method == "GET":
        fields = []
        for setting in settings:
            field = dict(setting)
            value = current.get(setting["key"], setting.get("default", ""))
            if setting.get("secret"):
                field["configured"] = bool(value)
                value = ""
            field["value"] = value
            fields.append(field)
        return jsonify(settings=fields)
    if not request.is_json:
        return jsonify(error="请求必须使用 JSON 格式"), 400
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get("values"), dict):
        return jsonify(error="配置数据格式不正确"), 400
    definitions = {setting["key"]: setting for setting in settings}
    unknown = set(data["values"]) - definitions.keys()
    if unknown:
        return jsonify(error="包含未声明的配置项"), 400
    updates = {}
    try:
        for key, raw_value in data["values"].items():
            setting = definitions[key]
            if setting.get("secret") and not str(raw_value) and current.get(key):
                continue
            if setting.get("secret") and not str(raw_value) and setting.get("allowEmpty"):
                updates[key] = ""
                continue
            updates[key] = validate_setting(setting, raw_value)
        merged = {**current, **updates}
        missing = [
            setting["label"]
            for setting in settings
            if setting.get("required")
            and not merged.get(setting["key"], "").strip()
            and not setting.get("allowEmpty")
        ]
        invalid = [
            setting["label"]
            for setting in settings
            if setting.get("required")
            and len(merged.get(setting["key"], "")) < setting.get("minLength", 0)
        ]
        if missing:
            return jsonify(error="请填写必填项：" + "、".join(missing)), 400
        if invalid:
            return jsonify(error="配置长度不符合要求：" + "、".join(invalid)), 400
        used_ports = set()
        for port_setting in game.get("portSettings", []):
            raw_port = merged.get(port_setting["key"], str(port_setting.get("default", "")))
            try:
                port = int(raw_port)
            except (TypeError, ValueError):
                continue
            endpoint = (port_setting["protocol"], port)
            if endpoint in used_ports:
                return jsonify(error=f"端口 {port}/{port_setting['protocol']} 重复，请调整端口配置。"), 400
            used_ports.add(endpoint)
        with OPERATIONS_LOCK:
            operation = OPERATIONS.get(slug)
            if operation and operation["status"] in {"queued", "running"}:
                return jsonify(error="游戏操作进行中，请稍后修改配置。"), 409
            try:
                if game_state(game, operation) in {"running", "restarting", "starting"}:
                    return jsonify(error="请先停止游戏服务器，再修改配置。"), 409
            except RuntimeError as error:
                return jsonify(error=str(error)), 503
            save_env(slug, updates)
    except (OSError, ValueError) as error:
        return jsonify(error=str(error)), 400
    try:
        restart_required = game_state(game) == "running"
    except RuntimeError:
        restart_required = False
    return jsonify(ok=True, restartRequired=restart_required)


@app.get("/api/games/<slug>/logs")
def api_logs(slug):
    if not authed():
        return jsonify(error="unauthorized"), 401
    if get_game(slug) is None:
        return jsonify(error="not found"), 404
    try:
        result = run_compose(slug, "logs", "--tail", "200", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        return jsonify(error=f"无法读取日志：{error}"), 500
    operation = operation_snapshot(slug)
    operation_output = operation["output"] if operation else ""
    return jsonify(output=(operation_output + "\n" + result.stdout + result.stderr)[-20000:])


LOGIN_HTML = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QuickStart 登录</title>
<style>
body{margin:0;height:100vh;display:grid;place-items:center;background:#0f172a;
     font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:#e2e8f0}
form{background:#1e293b;padding:32px;border-radius:12px;width:280px;box-shadow:0 10px 30px #0006}
h1{font-size:18px;margin:0 0 20px}
input{width:100%;box-sizing:border-box;padding:10px;margin-bottom:12px;border-radius:8px;
      border:1px solid #334155;background:#0f172a;color:#e2e8f0}
button{width:100%;padding:10px;border:0;border-radius:8px;background:#2563eb;color:#fff;
       font-size:15px;cursor:pointer}
button:hover{background:#1d4ed8}
.err{color:#f87171;font-size:13px;margin-bottom:10px}
</style></head><body>
<form method="post" action="/login">
  <h1>QuickStart 开服面板</h1>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  <input type="password" name="password" placeholder="面板密码" autofocus required>
  <button type="submit">登录</button>
</form>
</body></html>"""

DASHBOARD_HTML = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QuickStart 开服面板</title>
<style>
:root{--bg:#0b1120;--card:#151f32;--line:#29364d;--txt:#e8eef8;--dim:#a1aec2;--blue:#477cff}
*{box-sizing:border-box}
body{margin:0;padding:28px;background:radial-gradient(ellipse at 50% -25%,#203154,var(--bg) 60%);color:var(--txt);
     font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
header{display:flex;align-items:center;justify-content:space-between;margin:0 auto 24px;max-width:1180px}
h1{font-size:20px;margin:0}
a{color:var(--dim);text-decoration:none;font-size:14px}
.grid{display:grid;gap:18px;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));max-width:1180px;margin:auto}
.card{background:linear-gradient(145deg,#19253a,var(--card));border:1px solid var(--line);border-radius:14px;overflow:hidden;box-shadow:0 12px 30px #0002}
.cover{width:100%;height:166px;display:block;object-fit:cover;background:#202b3e;border-bottom:1px solid var(--line)}
.content{padding:16px}
.row{display:flex;align-items:center;justify-content:space-between;gap:8px}
.name{font-size:17px;font-weight:600}
.pill{font-size:12px;padding:3px 10px;border-radius:999px;background:#334155;color:var(--dim)}
.pill.on{background:#065f46;color:#a7f3d0}.pill.busy{background:#784b12;color:#ffe0a6}.pill.error{background:#7f1d1d;color:#fecaca}
.desc{color:var(--dim);font-size:14px;margin:8px 0 4px}
.ports{color:var(--dim);font-size:13px;margin-bottom:12px}
.btns{display:flex;gap:8px;flex-wrap:wrap}
button{padding:7px 14px;border:0;border-radius:8px;cursor:pointer;font-size:14px;
       background:#334155;color:var(--txt)}
button:hover{filter:brightness(1.2)}
button.primary{background:var(--blue);color:#fff}
button.danger{background:#7f1d1d;color:#fecaca}
button:disabled{opacity:.45;cursor:not-allowed}
pre{background:#020617;border:1px solid var(--line);border-radius:8px;padding:10px;
    font-size:12px;max-height:280px;overflow:auto;white-space:pre-wrap;margin:18px auto 0;max-width:1180px}
.empty{color:var(--dim);grid-column:1/-1}
.modal-backdrop{position:fixed;inset:0;background:#020617cc;display:grid;place-items:center;padding:16px;z-index:5}
.modal{width:min(560px,100%);max-height:90vh;overflow:auto;background:#151f32;border:1px solid var(--line);border-radius:14px;padding:20px;box-shadow:0 25px 80px #0008}
.modal h2{margin:0 0 8px;font-size:19px}.modal p{color:var(--dim);font-size:13px}
.field{display:grid;gap:7px;margin:14px 0}.field label{font-size:14px}
.field input,.field select,.field textarea{width:100%;padding:10px;border:1px solid var(--line);border-radius:8px;background:#0d1525;color:var(--txt);font:inherit}
.field textarea{resize:vertical;min-height:76px;font-family:ui-monospace,Consolas,monospace;font-size:13px}
.hint{color:var(--dim);font-size:12px}.field-link{color:#7aa7ff;text-decoration:underline;margin-left:4px}
.mod-group{margin-top:20px;padding:14px;border:1px solid var(--line);border-radius:10px;background:#101a2b}
.mod-group h3{margin:0 0 4px;font-size:15px}
.mod-group .field{margin:12px 0}
.mod-empty{color:var(--dim);font-size:13px}
.mod-list{margin:0;padding-left:18px;color:var(--dim);font-size:12px}
.modal-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:18px}
</style></head><body>
<header>
  <h1>QuickStart 开服面板</h1>
  <a href="/logout">退出</a>
</header>
<div id="grid" class="grid"></div>
<pre id="log" hidden></pre>
<div id="modal-root"></div>
<script>
const grid = document.getElementById('grid');
const log = document.getElementById('log');
const modalRoot = document.getElementById('modal-root');
const activeActions = new Set();
const gameCache = new Map();

function esc(s){const d=document.createElement('div');d.textContent=s??'';return d.innerHTML;}
function statusInfo(g){
  if(g.operation?.status==='running'||g.operation?.status==='queued'){
    const labels={start:'启动中',restart:'重启中',stop:'停止中'};
    return {text:labels[g.operation.action]||'处理中',kind:'busy'};
  }
  if(g.operation?.status==='failed')return {text:'操作失败',kind:'error'};
  const states={running:{text:'容器运行中',kind:'on'},starting:{text:'启动中：正在下载或初始化',kind:'busy'},restarting:{text:'重启中',kind:'busy'},stopped:{text:'已停止',kind:''},error:{text:'异常退出',kind:'error'},unknown:{text:'状态不可用',kind:'error'}};
  return states[g.state]||states.unknown;
}
function renderField(field){
  const required=field.required&&!field.configured?' required':'';
  const value=field.type==='password'?'':esc(field.value??'');
  let input='';
  if(field.type==='textarea'){
    const rows=field.rows||3;
    const placeholder=field.placeholder?` placeholder="${esc(field.placeholder)}"`:'';
    input=`<textarea name="${esc(field.key)}" rows="${rows}"${placeholder}${required}>${value}</textarea>`;
  }else if(field.type==='select'){
    const options=(field.options||[]).map(option=>{
      const item=typeof option==='string'?{value:option,label:option}:option;
      return `<option value="${esc(item.value)}" ${String(field.value)===String(item.value)?'selected':''}>${esc(item.label||item.value)}</option>`;
    }).join('');
    input=`<select name="${esc(field.key)}"${required}>${options}</select>`;
  }else if(field.type==='boolean'){
    input=`<select name="${esc(field.key)}"><option value="true" ${String(field.value)==='true'?'selected':''}>是</option><option value="false" ${String(field.value)==='false'?'selected':''}>否</option></select>`;
  }else{
    const type=field.type==='number'?'number':field.type==='password'?'password':'text';
    const min=field.min!==undefined?` min="${field.min}"`:'';
    const max=field.max!==undefined?` max="${field.max}"`:'';
    const maxLength=field.maxLength?` maxlength="${field.maxLength}"`:'';
    const minLength=field.minLength?` minlength="${field.minLength}"`:'';
    const placeholder=field.secret&&field.configured?'已设置（留空则保持不变）':'';
    input=`<input name="${esc(field.key)}" type="${type}" value="${value}"${min}${max}${maxLength}${minLength} placeholder="${placeholder}"${required}>`;
  }
  const link=field.hintLink?` <a class="field-link" href="${esc(field.hintLink)}" target="_blank" rel="noreferrer">打开创意工坊</a>`:'';
  return `<div class="field"><label>${esc(field.label)}${field.required?' *':''}</label>${input}${field.hint?`<span class="hint">${esc(field.hint)}${link}</span>`:''}</div>`;
}

function parseModList(value){
  return String(value??'').split(/[;\\r\\n]/).map(item=>item.trim()).filter(Boolean);
}
function renderModSection(slug,fields){
  const names=parseModList(fields.find(f=>f.key==='MOD_NAMES')?.value);
  const ids=parseModList(fields.find(f=>f.key==='MOD_WORKSHOP_IDS')?.value);
  const count=Math.max(names.length,ids.length);
  let summary='<p class="mod-empty">当前未启用 Mod。</p>';
  if(count){
    const rows=Array.from({length:count},(_,i)=>{
      const name=names[i]||'（缺少 Mod 名称）';
      const id=ids[i]||'缺少 ID';
      return `<li>${esc(name)} <span class="hint">#${esc(id)}</span></li>`;
    }).join('');
    summary=`<ul class="mod-list">${rows}</ul>`;
  }
  const mismatch=count>0&&names.length!==ids.length;
  const warn=mismatch?'<p class="hint" style="color:#ffd28a">Mod 名称与 Workshop ID 数量不一致，请成对填写。</p>':'';
  return `<div class="mod-group"><h3>创意工坊 Mod</h3><p class="hint">订阅 Mod 后，把名称与对应 Workshop ID 成对填入；每行一个，保存时会自动转换为游戏要求的分号格式。</p>${summary}${warn}${fields.map(renderField).join('')}</div>`;
}

async function openSettings(slug){
  modalRoot.innerHTML='<div class="modal-backdrop"><section class="modal"><p>正在读取配置…</p></section></div>';
  let response,data;
  try{
    response=await fetch(`/api/games/${encodeURIComponent(slug)}/settings`);
    data=await response.json();
  }catch(e){modalRoot.innerHTML='';showMessage(`读取配置失败：${e.message}`);return;}
  if(!response.ok){modalRoot.innerHTML='';showMessage(data.error||'读取配置失败');return;}
  const game=gameCache.get(slug);
  const fields=data.settings||[];
  const modFields=fields.filter(f=>f.section==='mods');
  const baseFields=fields.filter(f=>f.section!=='mods');
  const groups=[...new Set(baseFields.map(f=>f.group||'服务器设置'))];
  const form=groups.map(group=>`<h3>${esc(group)}</h3>${baseFields.filter(f=>(f.group||'服务器设置')===group).map(renderField).join('')}`).join('');
  const modSection=modFields.length?renderModSection(slug,modFields):'';
  modalRoot.innerHTML=`<div class="modal-backdrop"><section class="modal" role="dialog" aria-modal="true"><h2>配置 ${esc(game?.name||slug)}</h2><p>修改配置后需要先停止服务器；保存后再启动使设置生效。</p><form id="settings-form" data-slug="${esc(slug)}">${form}${modSection}<div id="form-error" class="hint"></div><div class="modal-actions"><button type="button" data-close>取消</button><button type="submit" class="primary">保存配置</button></div></form></section></div>`;
  modalRoot.querySelector('[data-close]').addEventListener('click',()=>modalRoot.innerHTML='');
  modalRoot.querySelector('.modal-backdrop').addEventListener('click',ev=>{if(ev.target===ev.currentTarget)modalRoot.innerHTML='';});
  modalRoot.querySelector('#settings-form').addEventListener('submit',saveSettings);
}

async function saveSettings(ev){
  ev.preventDefault();
  const form=ev.currentTarget, slug=form.dataset.slug, submit=form.querySelector('button[type="submit"]');
  const values=Object.fromEntries(new FormData(form).entries());
  submit.disabled=true;submit.textContent='保存中…';
  try{
    const response=await fetch(`/api/games/${encodeURIComponent(slug)}/settings`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({values})});
    const data=await response.json();
    if(!response.ok){form.querySelector('#form-error').textContent=data.error||'保存失败';submit.disabled=false;submit.textContent='保存配置';return;}
    modalRoot.innerHTML='';showMessage('配置已保存。下次启动时生效。');await refresh();
  }catch(e){form.querySelector('#form-error').textContent=`保存失败：${e.message}`;submit.disabled=false;submit.textContent='保存配置';}
}

function showMessage(message){log.hidden=false;log.textContent=message;}

async function refresh(){
  let games;
  try{
    const r = await fetch('/api/games');
    if(r.status===401){location.reload();return;}
    games = await r.json();
  }catch(e){
    grid.innerHTML = '<div class="empty">无法读取游戏列表</div>';
    return;
  }
  if(!games.length){
    grid.innerHTML = '<div class="empty">/srv/games 下还没有游戏，放入一个游戏目录后刷新。</div>';
    return;
  }
  games.forEach(g=>gameCache.set(g.slug,g));
  grid.innerHTML = games.map(g=>{
    const status=statusInfo(g), busy=status.kind==='busy';
    const startDisabled=busy||g.running||g.state==='starting'||g.state==='restarting';
    return `
    <div class="card">
      <img class="cover" src="${esc(g.coverUrl||'/assets/default-cover.svg')}" alt="${esc(g.name||g.slug)}" onerror="this.onerror=null;this.src='/assets/default-cover.svg'">
      <div class="content"><div class="row">
        <span class="name">${esc(g.name||g.slug)}</span>
        <span class="pill ${status.kind}">${esc(status.text)}</span>
      </div>
      <div class="desc">${esc(g.description||'')}</div>
      <div class="ports">端口：${esc((g.ports||[]).join(', ')||'-')}</div>
      ${g.missingSettings.length?`<div class="hint">启动前请配置：${esc(g.missingSettings.join('、'))}</div>`:''}
      ${g.statusError?`<div class="hint">状态读取失败：${esc(g.statusError)}</div>`:''}
      <div class="btns">
        <button class="primary" data-act="start" data-slug="${esc(g.slug)}" ${startDisabled?'disabled':''}>${g.missingSettings.length?'先配置':'启动'}</button>
        <button data-act="restart" data-slug="${esc(g.slug)}" ${!g.running||busy?'disabled':''}>重启</button>
        <button class="danger" data-act="stop" data-slug="${esc(g.slug)}" ${(!g.running&&g.state!=='starting')||busy?'disabled':''}>停止</button>
        <button data-act="settings" data-slug="${esc(g.slug)}" ${busy?'disabled':''}>配置</button>
        <button data-act="logs" data-slug="${esc(g.slug)}">日志</button>
      </div>
      </div>
    </div>`;
  }).join('');
}

grid.addEventListener('click', async ev=>{
  const btn = ev.target.closest('button[data-act]');
  if(!btn) return;
  const {act, slug} = btn.dataset;
  if(act==='settings'){await openSettings(slug);return;}
  if(act==='start'&&gameCache.get(slug)?.missingSettings?.length){await openSettings(slug);return;}
  if(act==='logs'){
    log.hidden = false;
    log.textContent = '加载日志…';
    const r = await fetch(`/api/games/${encodeURIComponent(slug)}/logs`);
    const d = await r.json();
    log.textContent = d.output || d.error || '(空)';
    return;
  }
  if(activeActions.has(slug)) return;
  activeActions.add(slug);
  btn.disabled = true;
  log.hidden = true;
  try{
    const r = await fetch(`/api/games/${encodeURIComponent(slug)}/${act}`, {method:'POST'});
    const d = await r.json();
    if(!r.ok||!d.ok)showMessage(`失败：${d.error||d.output||'操作未完成'}`);
    else showMessage(`${act==='start'?'启动':act==='stop'?'停止':'重启'}操作已开始；过程日志会持续显示在这里。`);
    await refresh();
    if(r.ok&&d.ok&&(act==='start'||act==='restart'))watchStartup(slug);
    if(act==='start'||act==='restart'){
      const g=gameCache.get(slug);
      if(g?.missingSettings?.length)await openSettings(slug);
    }
  }catch(e){showMessage(`请求失败：${e.message}`);}
  finally{activeActions.delete(slug);}
});

async function watchStartup(slug){
  for(let attempt=0;attempt<3600;attempt++){
    await new Promise(resolve=>setTimeout(resolve,3000));
    try{
      const [gameResponse,logResponse]=await Promise.all([
        fetch('/api/games'),
        fetch(`/api/games/${encodeURIComponent(slug)}/logs`)
      ]);
      if(gameResponse.status===401)return;
      const games=await gameResponse.json();games.forEach(g=>gameCache.set(g.slug,g));
      const game=gameCache.get(slug),logData=await logResponse.json();
      if(logData.output)showMessage(logData.output);
      await refresh();
      if(!game)return;
      if(game.state==='running'&&!game.operation?.status?.match(/^(queued|running)$/)){
        showMessage(`容器已运行。请确认日志出现游戏服务器就绪信息后再连接。\n${logData.output||''}`);return;
      }
      if(['error','stopped','unknown'].includes(game.state)&&!game.operation?.status?.match(/^(queued|running)$/)){
        showMessage(`启动未完成，请检查日志。\n${logData.output||game.statusError||''}`);return;
      }
    }catch(e){showMessage(`读取启动状态失败：${e.message}`);return;}
  }
  showMessage('仍未检测到服务器就绪。启动/更新可能耗时较长，请查看最后日志。');
}

refresh();
setInterval(refresh, 5000);
</script>
</body></html>"""


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PANEL_PORT", "8080")),
        threaded=True,
    )
