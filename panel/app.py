import hmac
import json
import os
import subprocess
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template_string, request, session, url_for

GAMES_DIR = Path(os.environ.get("GAMES_DIR", "/srv/games"))
PANEL_PASSWORD = os.environ.get("PANEL_PASSWORD", "")

app = Flask(__name__)
app.secret_key = os.environ.get("PANEL_SECRET") or os.urandom(32).hex()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

ACTIONS = {"start": ["up", "-d"], "stop": ["down"], "restart": ["restart"]}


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


def run_compose(slug, *args, timeout=1800):
    return subprocess.run(
        ["docker", "compose", "-p", f"game-{slug}", *args],
        cwd=str(GAMES_DIR / slug),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def is_running(slug):
    result = subprocess.run(
        ["docker", "ps", "-q",
         "--filter", f"label=com.docker.compose.project=game-{slug}"],
        capture_output=True,
        text=True,
    )
    return bool(result.stdout.strip())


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


@app.get("/api/games")
def api_games():
    if not authed():
        return jsonify(error="unauthorized"), 401
    return jsonify([{**g, "running": is_running(g["slug"])} for g in load_games()])


@app.post("/api/games/<slug>/<action>")
def api_action(slug, action):
    if not authed():
        return jsonify(error="unauthorized"), 401
    if get_game(slug) is None:
        return jsonify(error="not found"), 404
    if action not in ACTIONS:
        return jsonify(error="bad action"), 400
    try:
        result = run_compose(slug, *ACTIONS[action])
    except subprocess.TimeoutExpired:
        return jsonify(ok=False, output="操作超时，请查看 docker logs"), 504
    output = (result.stdout + result.stderr).strip()
    return jsonify(ok=result.returncode == 0, output=output[-4000:])


@app.get("/api/games/<slug>/logs")
def api_logs(slug):
    if not authed():
        return jsonify(error="unauthorized"), 401
    if get_game(slug) is None:
        return jsonify(error="not found"), 404
    result = run_compose(slug, "logs", "--tail", "200", timeout=60)
    return jsonify(output=(result.stdout + result.stderr)[-20000:])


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
:root{--bg:#0f172a;--card:#1e293b;--line:#334155;--txt:#e2e8f0;--dim:#94a3b8}
*{box-sizing:border-box}
body{margin:0;padding:24px;background:var(--bg);color:var(--txt);
     font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
header{display:flex;align-items:center;justify-content:space-between;margin-bottom:20px}
h1{font-size:20px;margin:0}
a{color:var(--dim);text-decoration:none;font-size:14px}
.grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(320px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
.row{display:flex;align-items:center;justify-content:space-between;gap:8px}
.name{font-size:17px;font-weight:600}
.pill{font-size:12px;padding:3px 10px;border-radius:999px;background:#334155;color:var(--dim)}
.pill.on{background:#065f46;color:#a7f3d0}
.desc{color:var(--dim);font-size:14px;margin:8px 0 4px}
.ports{color:var(--dim);font-size:13px;margin-bottom:12px}
.btns{display:flex;gap:8px;flex-wrap:wrap}
button{padding:7px 14px;border:0;border-radius:8px;cursor:pointer;font-size:14px;
       background:#334155;color:var(--txt)}
button:hover{filter:brightness(1.2)}
button.primary{background:#2563eb;color:#fff}
button.danger{background:#7f1d1d;color:#fecaca}
button:disabled{opacity:.45;cursor:not-allowed}
pre{background:#020617;border:1px solid var(--line);border-radius:8px;padding:10px;
    font-size:12px;max-height:240px;overflow:auto;white-space:pre-wrap;margin:12px 0 0}
.empty{color:var(--dim)}
</style></head><body>
<header>
  <h1>QuickStart 开服面板</h1>
  <a href="/logout">退出</a>
</header>
<div id="grid" class="grid"></div>
<pre id="log" hidden></pre>
<script>
const grid = document.getElementById('grid');
const log = document.getElementById('log');

function esc(s){const d=document.createElement('div');d.textContent=s??'';return d.innerHTML;}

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
  grid.innerHTML = games.map(g=>`
    <div class="card">
      <div class="row">
        <span class="name">${esc(g.name||g.slug)}</span>
        <span class="pill ${g.running?'on':''}">${g.running?'运行中':'已停止'}</span>
      </div>
      <div class="desc">${esc(g.description||'')}</div>
      <div class="ports">端口：${esc((g.ports||[]).join(', ')||'-')}</div>
      <div class="btns">
        <button class="primary" data-act="start" data-slug="${esc(g.slug)}" ${g.running?'disabled':''}>启动</button>
        <button data-act="restart" data-slug="${esc(g.slug)}" ${g.running?'':'disabled'}>重启</button>
        <button class="danger" data-act="stop" data-slug="${esc(g.slug)}" ${g.running?'':'disabled'}>停止</button>
        <button data-act="logs" data-slug="${esc(g.slug)}">日志</button>
      </div>
    </div>`).join('');
}

grid.addEventListener('click', async ev=>{
  const btn = ev.target.closest('button[data-act]');
  if(!btn) return;
  const {act, slug} = btn.dataset;
  if(act==='logs'){
    log.hidden = false;
    log.textContent = '加载日志…';
    const r = await fetch(`/api/games/${slug}/logs`);
    const d = await r.json();
    log.textContent = d.output || d.error || '(空)';
    return;
  }
  btn.disabled = true;
  const label = btn.textContent;
  btn.textContent = '处理中…';
  log.hidden = true;
  const r = await fetch(`/api/games/${slug}/${act}`, {method:'POST'});
  const d = await r.json();
  log.hidden = false;
  log.textContent = (d.ok ? '成功\\n' : '失败\\n') + (d.output || d.error || '');
  await refresh();
});

refresh();
setInterval(refresh, 5000);
</script>
</body></html>"""


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PANEL_PORT", "8080")))
