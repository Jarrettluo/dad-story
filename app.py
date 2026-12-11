#!/usr/bin/env python3
"""
爸爸讲故事 —— 上传自己的音色，用爸爸的声音讲绘本故事。

- 多用户账号（SQLite + scrypt 密码 + 签名 Cookie 会话）
- 上传 3~30 秒录音 → MOSS 音色克隆 → 得到该用户专属 voice_id
- 故事库复用早教项目（童话 3512 篇 + 百科 585 条）
- TTS 合成带磁盘缓存，按用户每日字符配额限流
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
import uuid
from datetime import datetime, timedelta

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DAD_DATA_DIR") or os.path.join(BASE_DIR, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
DB_PATH = os.path.join(DATA_DIR, "dad-story.db")
# 故事数据目录：需包含 storybook/story-index.json 与 kids-encyclopedia/stories_*.json
STORY_ROOT = os.environ.get("DAD_STORY_ROOT") or os.path.join(BASE_DIR, "stories")
os.makedirs(CACHE_DIR, exist_ok=True)


# ---------------- 配置 ----------------
def load_env():
    cfg = {}
    paths = [os.path.join(BASE_DIR, ".env")]
    extra = os.environ.get("DAD_ENV_FILE")
    if extra:
        paths.append(extra)
    for path in paths:
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    cfg.setdefault(k.strip(), v.strip())
    return cfg


CFG = load_env()
MOSS_API_KEY = os.environ.get("MOSS_API_KEY") or CFG.get("MOSS_API_KEY", "")
MOSS_BASE = (CFG.get("MOSS_BASE") or "https://api.mosi.cn").rstrip("/")
MOSS_MODEL = CFG.get("MOSS_MODEL") or "moss-tts-2.0-flash-preview"
MOSS_LANGUAGE = CFG.get("MOSS_LANGUAGE") or "Chinese"

SECRET = os.environ.get("DAD_STORY_SECRET") or ""
if not SECRET:
    secret_file = os.path.join(DATA_DIR, "session.secret")
    if os.path.exists(secret_file):
        SECRET = open(secret_file).read().strip()
    else:
        SECRET = secrets.token_urlsafe(48)
        open(secret_file, "w").write(SECRET)
        os.chmod(secret_file, 0o600)

signer = URLSafeTimedSerializer(SECRET, salt="dad-story-session")
COOKIE = "ds_session"
SESSION_DAYS = 30
MAX_UPLOAD_MB = 20
DAILY_CHAR_CAP = int(os.environ.get("DAD_DAILY_CHAR_CAP") or 120000)

app = FastAPI(title="爸爸讲故事")


# ---------------- 数据库 ----------------
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            pass_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS voices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            voice_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS usage (
            user_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            chars INTEGER DEFAULT 0,
            PRIMARY KEY(user_id, day)
        );
        CREATE TABLE IF NOT EXISTS seen (
            user_id INTEGER NOT NULL,
            story_key TEXT NOT NULL,
            title TEXT NOT NULL,
            seen_at TEXT NOT NULL,
            chunk INTEGER DEFAULT 0,
            scroll REAL DEFAULT 0,
            done INTEGER DEFAULT 0,
            PRIMARY KEY(user_id, story_key)
        );
        """
    )
    # 老库迁移：补上阅读位置字段
    cols = {r[1] for r in conn.execute("PRAGMA table_info(seen)").fetchall()}
    for name, decl in (("chunk", "INTEGER DEFAULT 0"),
                       ("scroll", "REAL DEFAULT 0"),
                       ("done", "INTEGER DEFAULT 0")):
        if name not in cols:
            conn.execute("ALTER TABLE seen ADD COLUMN %s %s" % (name, decl))
    conn.commit()
    conn.close()


init_db()


# ---------------- 密码 / 会话 ----------------
def hash_password(pw: str, salt: str = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt.encode(), n=2 ** 14, r=8, p=1, dklen=32)
    return f"{salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return secrets.compare_digest(hash_password(pw, salt), stored)


def set_session(resp: Response, user_id: int):
    token = signer.dumps({"uid": user_id, "t": int(time.time())})
    resp.set_cookie(
        COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", path="/dad-story"
    )


def current_user(request: Request):
    raw = request.cookies.get(COOKIE)
    if not raw:
        return None
    try:
        payload = signer.loads(raw, max_age=SESSION_DAYS * 86400)
    except BadSignature:
        return None
    conn = db()
    row = conn.execute("SELECT id, username FROM users WHERE id=?", (payload.get("uid"),)).fetchone()
    conn.close()
    return dict(row) if row else None


def require_user(request: Request):
    user = current_user(request)
    if not user:
        raise HTTPException(401, "请先登录")
    return user


# ---------------- 故事库 ----------------
_index_cache = {"data": None, "ts": 0}


def story_index():
    now = time.time()
    if _index_cache["data"] and now - _index_cache["ts"] < 300:
        return _index_cache["data"]
    p = os.path.join(STORY_ROOT, "storybook", "story-index.json")
    data = json.load(open(p, encoding="utf-8"))
    items = []
    for e in data["stories"]:
        items.append({"key": f"s{e['f']}-{e['i']}", "t": e["t"], "n": e["n"], "f": e["f"], "i": e["i"]})
    for e in data["encyclopedia"]:
        items.append({"key": f"e0-{e['i']}", "t": e["t"], "n": e["n"], "f": 0, "i": e["i"], "c": e.get("c", "")})
    _index_cache["data"] = items
    _index_cache["ts"] = now
    return items


_file_cache = {}


def story_file(f):
    if f not in _file_cache:
        name = "stories_0.json" if f in (0, None) else f"stories_{f}.json"
        _file_cache[f] = json.load(
            open(os.path.join(STORY_ROOT, "kids-encyclopedia", name), encoding="utf-8")
        )
    return _file_cache[f]


# ---------------- 课文库（小学语文 1-6 年级） ----------------
TEXTBOOK_DIR = os.environ.get("DAD_TEXTBOOK_DIR") or os.path.join(BASE_DIR, "textbook")
_tb_cache = {"index": None, "ts": 0}
_tb_lessons = {"data": None}


def textbook_index():
    """返回 {"items": [...], "grades": [...]}"""
    now = time.time()
    if _tb_cache["index"] is not None and now - _tb_cache["ts"] < 300:
        return _tb_cache["index"]
    p = os.path.join(TEXTBOOK_DIR, "textbook-index.json")
    if not os.path.exists(p):
        _tb_cache["index"] = {"items": [], "grades": []}
        _tb_cache["ts"] = now
        return _tb_cache["index"]
    data = json.load(open(p, encoding="utf-8"))
    items = []
    for e in data.get("lessons", []):
        items.append({"key": e["key"], "t": e["t"], "n": e["n"],
                      "g": e["g"], "i": e["i"], "tb": True})
    _tb_cache["index"] = {"items": items, "grades": data.get("grades", [])}
    _tb_cache["ts"] = now
    return _tb_cache["index"]


def textbook_lessons():
    if _tb_lessons["data"] is None:
        p = os.path.join(TEXTBOOK_DIR, "lessons.json")
        _tb_lessons["data"] = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []
    return _tb_lessons["data"]


def find_story(key):
    if key.startswith("tb"):
        for it in textbook_index()["items"]:
            if it["key"] == key:
                return it
        return None
    for it in story_index():
        if it["key"] == key:
            return it
    return None


# ---------------- MOSS ----------------
PAUSE_RE = re.compile(r"\[pause\s+[\d.]+s\]", re.I)


def edge_safe(text: str) -> str:
    return PAUSE_RE.sub("，", text)


async def moss_clone(file_path: str, name: str):
    boundary = "----DadStory" + uuid.uuid4().hex
    audio = open(file_path, "rb").read()
    parts = [
        ("--" + boundary).encode(),
        b'Content-Disposition: form-data; name="name"',
        b"",
        name.encode("utf-8"),
        ("--" + boundary).encode(),
        f'Content-Disposition: form-data; name="audio_sample"; filename="{os.path.basename(file_path)}"'.encode(),
        b"Content-Type: audio/mpeg",
        b"",
        audio,
        ("--" + boundary + "--").encode(),
    ]
    body = b"\r\n".join(parts)
    async with httpx.AsyncClient(timeout=180) as c:
        r = await c.post(
            f"{MOSS_BASE}/v1/audio/voices",
            content=body,
            headers={
                "Authorization": f"Bearer {MOSS_API_KEY}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
        )
    if r.status_code != 200:
        raise HTTPException(502, f"音色注册失败: {r.status_code} {r.text[:200]}")
    data = r.json()
    vid = data.get("id")
    if not vid:
        raise HTTPException(502, f"音色注册返回异常: {str(data)[:200]}")
    return vid


async def moss_speech(text: str, voice_id: str):
    payload = {
        "model": MOSS_MODEL,
        "input": text,
        "voice_id": voice_id,
        "language": MOSS_LANGUAGE,
        "response_format": "mp3",
        "delivery_method": "audio",
    }
    async with httpx.AsyncClient(timeout=180) as c:
        r = await c.post(
            f"{MOSS_BASE}/v1/audio/speech",
            json=payload,
            headers={"Authorization": f"Bearer {MOSS_API_KEY}", "Content-Type": "application/json"},
        )
    if r.status_code != 200:
        raise HTTPException(502, f"语音合成失败: {r.status_code} {r.text[:200]}")
    return r.content


async def edge_speech(text: str):
    """MOSS 不可用时回退 Edge 女声（不消耗 MOSS 额度）。"""
    out = os.path.join(CACHE_DIR, "edge_%s.mp3" % uuid.uuid4().hex)
    proc = await asyncio.create_subprocess_exec(
        "python3", "-c",
        "import asyncio,edge_tts,sys\n"
        "async def m():\n"
        "    c=edge_tts.Communicate(sys.argv[1],'zh-CN-XiaoxiaoNeural')\n"
        "    await c.save(sys.argv[2])\n"
        "asyncio.run(m())\n",
        edge_safe(text), out,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    if proc.returncode != 0 or not os.path.exists(out):
        raise HTTPException(502, "合成失败")
    data = open(out, "rb").read()
    os.unlink(out)
    return data


# ---------------- 鉴权接口 ----------------
@app.post("/api/register")
async def api_register(payload: dict, response: Response):
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    if not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fa5]{2,20}", username):
        raise HTTPException(400, "用户名需 2-20 位（中文/字母/数字/下划线）")
    if len(password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    conn = db()
    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        conn.close()
        raise HTTPException(400, "用户名已被使用")
    cur = conn.execute(
        "INSERT INTO users (username, pass_hash, created_at) VALUES (?,?,?)",
        (username, hash_password(password), datetime.now().isoformat(timespec="seconds")),
    )
    uid = cur.lastrowid
    conn.commit()
    conn.close()
    set_session(response, uid)
    return {"ok": True, "username": username}


@app.post("/api/login")
async def api_login(payload: dict, response: Response):
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    conn = db()
    row = conn.execute("SELECT id, pass_hash FROM users WHERE username=?", (username,)).fetchone()
    conn.close()
    if not row or not verify_password(password, row["pass_hash"]):
        raise HTTPException(401, "用户名或密码错误")
    set_session(response, row["id"])
    return {"ok": True, "username": username}


@app.post("/api/logout")
async def api_logout(response: Response):
    response.delete_cookie(COOKIE, path="/dad-story")
    return {"ok": True}


@app.get("/api/me")
async def api_me(request: Request):
    user = current_user(request)
    if not user:
        return {"logged_in": False}
    conn = db()
    voices = [
        dict(r)
        for r in conn.execute(
            "SELECT id, name, created_at FROM voices WHERE user_id=? ORDER BY id", (user["id"],)
        ).fetchall()
    ]
    conn.close()
    return {"logged_in": True, "username": user["username"], "voices": voices}


# ---------------- 音色接口 ----------------
@app.post("/api/voices")
async def api_create_voice(request: Request, file: UploadFile = File(...), name: str = Form("")):
    user = require_user(request)
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"文件太大（上限 {MAX_UPLOAD_MB}MB）")
    if len(raw) < 20 * 1024:
        raise HTTPException(400, "录音太短了，请录 3 秒以上")

    tmp_in = os.path.join("/tmp", "ds_in_%s" % uuid.uuid4().hex)
    tmp_out = os.path.join("/tmp", "ds_out_%s.mp3" % uuid.uuid4().hex)
    open(tmp_in, "wb").write(raw)

    # 规范化：单声道 16k、限长 28 秒、轻度降噪归一
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-i", tmp_in, "-t", "28", "-ac", "1", "-ar", "16000", "-b:a", "64k",
        "-af", "highpass=f=80,lowpass=f=8000,dynaudnorm", tmp_out,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    if proc.returncode != 0 or not os.path.exists(tmp_out):
        raise HTTPException(400, "无法识别这段音频，请换个格式试试")
    dur = float(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", tmp_out],
            capture_output=True, text=True,
        ).stdout.strip() or 0
    )
    if dur < 2.5:
        raise HTTPException(400, "录音太短（至少 3 秒）")

    display = (name or "").strip() or f"我的声音{user['username'][:4]}"
    try:
        vid = await moss_clone(tmp_out, display)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"音色注册失败: {e}")
    finally:
        for p in (tmp_in, tmp_out):
            if os.path.exists(p):
                os.unlink(p)

    conn = db()
    cur = conn.execute(
        "INSERT INTO voices (user_id, name, voice_id, created_at) VALUES (?,?,?,?)",
        (user["id"], display, vid, datetime.now().isoformat(timespec="seconds")),
    )
    new_id = cur.lastrowid
    conn.commit()
    conn.close()
    return {"ok": True, "id": new_id, "name": display, "duration": round(dur, 1)}


@app.delete("/api/voices/{voice_id}")
async def api_delete_voice(voice_id: int, request: Request):
    user = require_user(request)
    conn = db()
    conn.execute("DELETE FROM voices WHERE id=? AND user_id=?", (voice_id, user["id"]))
    conn.commit()
    conn.close()
    return {"ok": True}


# ---------------- 故事接口 ----------------
@app.get("/api/stories")
async def api_stories(q: str = "", page: int = 1, size: int = 40, tab: str = "stories", grade: str = ""):
    if tab == "textbook":
        tb = textbook_index()
        items = tb["items"]
        grades = tb["grades"]
        if grade:
            items = [x for x in items if x["g"] == grade]
    else:
        items = story_index()
        grades = []
        if tab == "stories":
            items = [x for x in items if "c" not in x]
        elif tab == "encyclopedia":
            items = [x for x in items if "c" in x]
    if q:
        ql = q.lower()
        items = [x for x in items if ql in x["t"].lower()]
    total = len(items)
    start = max((page - 1) * size, 0)
    return {"total": total, "page": page, "size": size,
            "items": items[start:start + size], "grades": grades}


@app.get("/api/story/{key}")
async def api_story(key: str, request: Request):
    it = find_story(key)
    if not it:
        raise HTTPException(404, "故事不存在")
    if it.get("tb"):
        lessons = textbook_lessons()
        if it["i"] >= len(lessons):
            raise HTTPException(404, "课文不存在")
        title = lessons[it["i"]].get("title") or it["t"]
        content = (lessons[it["i"]].get("content") or "").strip()
    else:
        data = story_file(it["f"])
        if it["i"] >= len(data):
            raise HTTPException(404, "故事不存在")
        title = it["t"]
        content = (data[it["i"]].get("content") or "").strip()
    if not content:
        raise HTTPException(404, "内容为空")

    progress = None
    user = current_user(request)
    if user:
        conn = db()
        row = conn.execute(
            "SELECT chunk, scroll, done FROM seen WHERE user_id=? AND story_key=?",
            (user["id"], key),
        ).fetchone()
        if row:
            progress = {"chunk": row["chunk"] or 0,
                        "scroll": row["scroll"] or 0,
                        "done": bool(row["done"])}
        conn.execute(
            "INSERT INTO seen (user_id, story_key, title, seen_at, chunk, scroll, done) "
            "VALUES (?,?,?,?,?,?,0) "
            "ON CONFLICT(user_id, story_key) DO UPDATE SET "
            "title=excluded.title, seen_at=excluded.seen_at",
            (user["id"], key, title, datetime.now().isoformat(timespec="seconds"),
             (progress or {}).get("chunk", 0), (progress or {}).get("scroll", 0)),
        )
        conn.commit()
        conn.close()
    return {"title": title, "content": content, "n": it["n"],
            "grade": it.get("g", ""), "progress": progress}


@app.get("/api/history")
async def api_history(request: Request):
    user = require_user(request)
    conn = db()
    rows = conn.execute(
        "SELECT story_key, title, seen_at, chunk, scroll, done FROM seen "
        "WHERE user_id=? ORDER BY seen_at DESC LIMIT 30",
        (user["id"],),
    ).fetchall()
    conn.close()
    return {"items": [dict(r) for r in rows]}


@app.post("/api/progress")
async def api_progress(request: Request):
    """保存阅读位置：故事 key + 段落序号 + 滚动比例 + 是否读完"""
    user = require_user(request)
    p = await request.json()
    key = (p.get("key") or "").strip()
    if not key:
        raise HTTPException(400, "缺少 key")
    it = find_story(key)
    if not it:
        raise HTTPException(404, "故事不存在")
    chunk = max(0, int(p.get("chunk") or 0))
    scroll = min(1.0, max(0.0, float(p.get("scroll") or 0)))
    done = 1 if p.get("done") else 0
    conn = db()
    conn.execute(
        "INSERT INTO seen (user_id, story_key, title, seen_at, chunk, scroll, done) "
        "VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(user_id, story_key) DO UPDATE SET "
        "title=excluded.title, seen_at=excluded.seen_at, chunk=excluded.chunk, "
        "scroll=excluded.scroll, done=excluded.done",
        (user["id"], key, it["t"], datetime.now().isoformat(timespec="seconds"),
         chunk, scroll, done),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/progress/{key}")
async def api_get_progress(key: str, request: Request):
    user = require_user(request)
    conn = db()
    row = conn.execute(
        "SELECT chunk, scroll, done FROM seen WHERE user_id=? AND story_key=?",
        (user["id"], key),
    ).fetchone()
    conn.close()
    if not row:
        return {"exists": False}
    return {"exists": True, "chunk": row["chunk"] or 0,
            "scroll": row["scroll"] or 0, "done": bool(row["done"])}


# ---------------- TTS ----------------
def bump_usage(user_id: int, chars: int):
    today = datetime.now().strftime("%Y-%m-%d")
    conn = db()
    conn.execute(
        "INSERT INTO usage (user_id, day, chars) VALUES (?,?,?) "
        "ON CONFLICT(user_id, day) DO UPDATE SET chars=chars+?",
        (user_id, today, chars, chars),
    )
    conn.commit()
    conn.close()


def get_usage(user_id: int):
    today = datetime.now().strftime("%Y-%m-%d")
    conn = db()
    row = conn.execute("SELECT chars FROM usage WHERE user_id=? AND day=?", (user_id, today)).fetchone()
    conn.close()
    return row["chars"] if row else 0


@app.post("/api/tts")
async def api_tts(payload: dict, request: Request):
    user = require_user(request)
    text = (payload.get("text") or "").replace("\u3000", " ").strip()
    voice_row_id = payload.get("voice_id")
    if not text:
        raise HTTPException(400, "缺少文本")
    if len(text) > 2000:
        raise HTTPException(413, "单次文本过长")

    used = get_usage(user["id"])
    if used + len(text) > DAILY_CHAR_CAP:
        raise HTTPException(429, f"今日额度已用完（{DAILY_CHAR_CAP} 字），明天再来吧")

    conn = db()
    row = conn.execute(
        "SELECT voice_id FROM voices WHERE id=? AND user_id=?", (voice_row_id, user["id"])
    ).fetchone()
    conn.close()
    if not row:
        raise HTTPException(400, "请先上传音色")

    vid = row["voice_id"]
    key = hashlib.sha256(f"{vid}|{text}".encode()).hexdigest()
    path = os.path.join(CACHE_DIR, key + ".mp3")

    if os.path.exists(path):
        return FileResponse(path, media_type="audio/mpeg", headers={"X-Cache": "HIT"})

    engine = "moss"
    try:
        audio = await moss_speech(text, vid)
    except Exception as e:
        print(f"[tts] moss failed: {e}", flush=True)
        audio = await edge_speech(text)
        engine = "edge"

    tmp = path + ".tmp"
    open(tmp, "wb").write(audio)
    os.replace(tmp, path)
    bump_usage(user["id"], len(text))
    return FileResponse(path, media_type="audio/mpeg", headers={"X-Cache": "MISS", "X-Engine": engine})


@app.get("/api/health")
async def api_health():
    return {
        "ok": True,
        "moss_configured": bool(MOSS_API_KEY),
        "users": db().execute("SELECT COUNT(*) c FROM users").fetchone()["c"],
    }


# ---------------- 静态页 ----------------
app.mount("/", StaticFiles(directory=os.path.join(BASE_DIR, "static"), html=True), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=6011, root_path="/dad-story")