#!/usr/bin/env python3
"""忘忧农场 v2 —— 纯 Python 标准库实现，零依赖。

运行: python3 server.py   (环境变量 PORT 默认 3000, FARM_DB 默认 farm.db)
"""
import base64
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("FARM_DB", os.path.join(BASE_DIR, "farm.db"))
PORT = int(os.environ.get("PORT", "3000"))
LAND_COUNT = 12
START_GOLD = 3000
TOKEN_TTL = 7 * 24 * 3600

# 作物数据照抄原版 database/init.sql: (名称, 分类, 买价, 卖价, 生长秒数, 经验)
# 原版卖价是一茬的总价; v2 每茬产量约 6-12 个, 仓库按个卖,
# 单价 = round(卖价/10), 保证整茬收益与原版大致一致。
CROPS = [
    ("白菜", "蔬菜", 10, 20, 300, 10), ("萝卜", "蔬菜", 15, 30, 360, 12),
    ("番茄", "蔬菜", 20, 40, 480, 15), ("黄瓜", "蔬菜", 25, 50, 540, 18),
    ("茄子", "蔬菜", 30, 60, 600, 20), ("辣椒", "蔬菜", 35, 70, 660, 22),
    ("土豆", "蔬菜", 40, 80, 720, 25), ("玉米", "蔬菜", 45, 90, 780, 28),
    ("南瓜", "蔬菜", 50, 100, 840, 30), ("豆角", "蔬菜", 55, 110, 900, 35),
    ("苹果", "水果", 60, 120, 900, 35), ("香蕉", "水果", 70, 140, 960, 38),
    ("橙子", "水果", 80, 160, 1020, 40), ("葡萄", "水果", 90, 180, 1080, 42),
    ("草莓", "水果", 100, 200, 720, 45), ("西瓜", "水果", 120, 240, 1200, 50),
    ("桃子", "水果", 110, 220, 1100, 48), ("梨", "水果", 85, 170, 1000, 40),
    ("樱桃", "水果", 130, 260, 1300, 55), ("芒果", "水果", 150, 300, 1500, 60),
    ("小麦", "粮食", 20, 40, 480, 15), ("水稻", "粮食", 25, 50, 540, 18),
    ("大豆", "粮食", 30, 60, 600, 20), ("高粱", "粮食", 35, 70, 660, 22),
    ("燕麦", "粮食", 40, 80, 720, 25), ("绿豆", "粮食", 45, 90, 780, 28),
    ("花生", "粮食", 50, 100, 840, 30), ("芝麻", "粮食", 55, 110, 900, 35),
    ("玫瑰", "花卉", 80, 160, 1000, 40), ("向日葵", "花卉", 90, 180, 1100, 45),
    ("郁金香", "花卉", 100, 200, 1200, 50), ("百合", "花卉", 110, 220, 1300, 55),
    ("菊花", "花卉", 70, 140, 900, 35), ("牡丹", "花卉", 130, 260, 1500, 65),
    ("紫罗兰", "花卉", 120, 240, 1400, 60), ("康乃馨", "花卉", 100, 200, 1100, 50),
    ("人参", "药材", 200, 400, 1800, 75), ("枸杞", "药材", 150, 300, 1500, 60),
    ("灵芝", "药材", 250, 500, 2400, 90), ("黄芪", "药材", 180, 360, 1600, 70),
    ("当归", "药材", 160, 320, 1500, 65), ("金银花", "药材", 120, 240, 1200, 50),
    ("三七", "药材", 300, 600, 3000, 100), ("藏红花", "药材", 350, 700, 3600, 100),
    ("仙人掌", "特殊", 100, 200, 1800, 50), ("含羞草", "特殊", 80, 160, 1200, 40),
    ("薰衣草", "特殊", 120, 240, 1500, 55), ("薄荷", "特殊", 90, 180, 900, 45),
    ("迷迭香", "特殊", 110, 220, 1200, 50),
]


def crop_dict(i, c):
    name, cat, buy, sell, growth, exp = c
    y = 12 if buy <= 50 else 10 if buy <= 100 else 8 if buy <= 200 else 6
    return {"id": i + 1, "name": name, "category": cat, "buy_price": buy,
            "sell_price": max(1, round(sell / 10)), "growth_time": growth,
            "experience": exp, "yield": y}


CROP_MAP = {d["id"]: d for d in (crop_dict(i, c) for i, c in enumerate(CROPS))}


def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      username TEXT UNIQUE NOT NULL, nickname TEXT UNIQUE NOT NULL,
      pw_hash TEXT NOT NULL, gold INTEGER NOT NULL DEFAULT 3000,
      experience INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS lands(
      user_id INTEGER NOT NULL, land_index INTEGER NOT NULL,
      crop_id INTEGER, planted_at INTEGER, watered INTEGER NOT NULL DEFAULT 0,
      yield_total INTEGER NOT NULL DEFAULT 0, yield_left INTEGER NOT NULL DEFAULT 0,
      generation INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(user_id, land_index));
    CREATE TABLE IF NOT EXISTS bag(
      user_id INTEGER NOT NULL, crop_id INTEGER NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(user_id, crop_id));
    CREATE TABLE IF NOT EXISTS warehouse(
      user_id INTEGER NOT NULL, crop_id INTEGER NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(user_id, crop_id));
    CREATE TABLE IF NOT EXISTS friends(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      requester_id INTEGER NOT NULL, addressee_id INTEGER NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL,
      UNIQUE(requester_id, addressee_id));
    CREATE TABLE IF NOT EXISTS steal_records(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      thief_id INTEGER NOT NULL, victim_id INTEGER NOT NULL,
      land_index INTEGER NOT NULL, generation INTEGER NOT NULL,
      amount INTEGER NOT NULL, created_at INTEGER NOT NULL,
      UNIQUE(thief_id, victim_id, land_index, generation));
    CREATE TABLE IF NOT EXISTS notifications(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      user_id INTEGER NOT NULL, text TEXT NOT NULL,
      is_read INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
    """)
    if not conn.execute("SELECT v FROM meta WHERE k='secret'").fetchone():
        conn.execute("INSERT INTO meta(k,v) VALUES('secret',?)",
                     (os.environ.get("FARM_SECRET") or secrets.token_hex(32),))
    conn.commit()
    conn.close()


def secret():
    conn = db()
    row = conn.execute("SELECT v FROM meta WHERE k='secret'").fetchone()
    conn.close()
    return row["v"].encode()


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 120_000)
    return f"{salt}${dk.hex()}"


def check_pw(pw, stored):
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_pw(pw, salt), stored)


def make_token(uid):
    payload = f"{uid}.{int(time.time()) + TOKEN_TTL}"
    sig = hmac.new(secret(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(payload.encode()).decode() + "." + sig


def parse_token(token):
    try:
        payload = base64.urlsafe_b64decode(token.split(".")[0].encode()).decode()
        sig = token.split(".", 1)[1]
        expect = hmac.new(secret(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expect):
            return None
        uid, exp = payload.split(".")
        return int(uid) if int(exp) > time.time() else None
    except Exception:
        return None


class ApiError(Exception):
    def __init__(self, msg, code=400):
        self.msg, self.code = msg, code


def level_of(exp):
    return 1 + exp // 200


def user_public(u):
    return {"id": u["id"], "username": u["username"], "nickname": u["nickname"],
            "gold": u["gold"], "experience": u["experience"],
            "level": level_of(u["experience"]),
            "exp_next": level_of(u["experience"]) * 200}


def land_view(row, now):
    d = {"land_index": row["land_index"], "crop_id": row["crop_id"],
         "watered": bool(row["watered"]), "yield_left": row["yield_left"],
         "yield_total": row["yield_total"], "generation": row["generation"]}
    if row["crop_id"]:
        crop = CROP_MAP[row["crop_id"]]
        dur = crop["growth_time"] * (0.7 if row["watered"] else 1.0)
        mature_at = row["planted_at"] + dur
        d.update(crop_name=crop["name"], category=crop["category"],
                 planted_at=row["planted_at"], mature_at=mature_at,
                 progress=min(1.0, max(0.0, (now - row["planted_at"]) / dur)),
                 mature=now >= mature_at)
    else:
        d.update(mature=False, progress=0)
    return d


def get_lands(conn, uid, now):
    rows = conn.execute(
        "SELECT * FROM lands WHERE user_id=? ORDER BY land_index", (uid,)).fetchall()
    return [land_view(r, now) for r in rows]


def get_items(conn, table, uid):
    rows = conn.execute(
        f"SELECT crop_id, quantity FROM {table} WHERE user_id=? AND quantity>0",
        (uid,)).fetchall()
    return [{"crop_id": r["crop_id"], "name": CROP_MAP[r["crop_id"]]["name"],
             "category": CROP_MAP[r["crop_id"]]["category"],
             "quantity": r["quantity"],
             "sell_price": CROP_MAP[r["crop_id"]]["sell_price"]} for r in rows]


def add_item(conn, table, uid, crop_id, qty):
    conn.execute(
        f"INSERT INTO {table}(user_id,crop_id,quantity) VALUES(?,?,?) "
        "ON CONFLICT(user_id,crop_id) DO UPDATE SET quantity=quantity+excluded.quantity",
        (uid, crop_id, qty))


def are_friends(conn, a, b):
    return conn.execute(
        "SELECT 1 FROM friends WHERE status='accepted' AND "
        "((requester_id=? AND addressee_id=?) OR (requester_id=? AND addressee_id=?))",
        (a, b, b, a)).fetchone() is not None


def notify(conn, uid, text):
    conn.execute("INSERT INTO notifications(user_id,text,created_at) VALUES(?,?,?)",
                 (uid, text, int(time.time())))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            raise ApiError("请求过大", 413)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode() or "{}")
        except Exception:
            raise ApiError("请求格式错误")

    def auth_uid(self):
        h = self.headers.get("Authorization", "")
        uid = parse_token(h[7:]) if h.startswith("Bearer ") else None
        if not uid:
            raise ApiError("未登录或登录已过期", 401)
        return uid

    def do_GET(self):
        try:
            self.route("GET")
        except ApiError as e:
            self.send_json({"error": e.msg}, e.code)
        except Exception as e:
            self.send_json({"error": f"服务器错误: {e}"}, 500)

    def do_POST(self):
        try:
            self.route("POST")
        except ApiError as e:
            self.send_json({"error": e.msg}, e.code)
        except Exception as e:
            self.send_json({"error": f"服务器错误: {e}"}, 500)

    def route(self, method):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        now = int(time.time())
        if method == "GET" and path in ("/", "/index.html"):
            with open(os.path.join(BASE_DIR, "index.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if method == "GET" and path == "/api/health":
            return self.send_json({"ok": True, "time": now})
        if method == "GET" and path == "/api/crops":
            return self.send_json({"crops": list(CROP_MAP.values())})

        conn = db()
        try:
            data = self.read_json() if method == "POST" else {}

            if method == "POST" and path == "/api/register":
                username = str(data.get("username", "")).strip()
                nickname = str(data.get("nickname", "")).strip() or username
                pw = str(data.get("password", ""))
                if not re.fullmatch(r"[A-Za-z0-9_]{3,32}", username):
                    raise ApiError("账号需为 3-32 位字母、数字或下划线")
                if len(pw) < 6:
                    raise ApiError("密码至少 6 位")
                if not (1 <= len(nickname) <= 16):
                    raise ApiError("昵称需为 1-16 个字符")
                try:
                    cur = conn.execute(
                        "INSERT INTO users(username,nickname,pw_hash,gold,created_at) "
                        "VALUES(?,?,?,?,?)",
                        (username, nickname, hash_pw(pw), START_GOLD, now))
                except sqlite3.IntegrityError:
                    raise ApiError("账号或昵称已被占用")
                uid = cur.lastrowid
                conn.executemany(
                    "INSERT INTO lands(user_id,land_index) VALUES(?,?)",
                    [(uid, i) for i in range(LAND_COUNT)])
                notify(conn, uid, "欢迎来到忘忧农场，已赠送 3000 金币，先去商店买点种子吧。")
                conn.commit()
                u = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
                return self.send_json({"token": make_token(uid), "user": user_public(u)})

            if method == "POST" and path == "/api/login":
                u = conn.execute("SELECT * FROM users WHERE username=?",
                                 (str(data.get("username", "")).strip(),)).fetchone()
                if not u or not check_pw(str(data.get("password", "")), u["pw_hash"]):
                    raise ApiError("账号或密码不正确", 401)
                return self.send_json({"token": make_token(u["id"]),
                                       "user": user_public(u)})

            uid = self.auth_uid()
            me = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if not me:
                raise ApiError("用户不存在", 401)

            if method == "GET" and path == "/api/me":
                unread = conn.execute(
                    "SELECT COUNT(*) c FROM notifications WHERE user_id=? AND is_read=0",
                    (uid,)).fetchone()["c"]
                return self.send_json({
                    "user": user_public(me), "lands": get_lands(conn, uid, now),
                    "bag": get_items(conn, "bag", uid),
                    "warehouse": get_items(conn, "warehouse", uid),
                    "unread": unread, "time": now})

            if method == "POST" and path == "/api/shop/buy":
                crop = CROP_MAP.get(int(data.get("crop_id") or 0))
                qty = int(data.get("quantity") or 1)
                if not crop or not (1 <= qty <= 999):
                    raise ApiError("参数不正确")
                cost = crop["buy_price"] * qty
                if me["gold"] < cost:
                    raise ApiError("金币不足")
                conn.execute("UPDATE users SET gold=gold-? WHERE id=?", (cost, uid))
                add_item(conn, "bag", uid, crop["id"], qty)
                conn.commit()
                return self.send_json({"ok": True, "gold": me["gold"] - cost})

            if method == "POST" and path in ("/api/plant", "/api/water",
                                             "/api/harvest", "/api/remove"):
                idx = data.get("land_index")
                if idx is None or not (0 <= int(idx) < LAND_COUNT):
                    raise ApiError("地块编号不正确")
                idx = int(idx)
                land = conn.execute(
                    "SELECT * FROM lands WHERE user_id=? AND land_index=?",
                    (uid, idx)).fetchone()
                if path == "/api/plant":
                    crop = CROP_MAP.get(int(data.get("crop_id") or 0))
                    if not crop:
                        raise ApiError("作物不存在")
                    if land["crop_id"]:
                        raise ApiError("这块地已经种了作物")
                    bag = conn.execute(
                        "SELECT quantity FROM bag WHERE user_id=? AND crop_id=?",
                        (uid, crop["id"])).fetchone()
                    if not bag or bag["quantity"] < 1:
                        raise ApiError("背包里没有这种种子")
                    conn.execute(
                        "UPDATE bag SET quantity=quantity-1 WHERE user_id=? AND crop_id=?",
                        (uid, crop["id"]))
                    conn.execute(
                        "UPDATE lands SET crop_id=?, planted_at=?, watered=0, "
                        "yield_total=?, yield_left=?, generation=generation+1 "
                        "WHERE user_id=? AND land_index=?",
                        (crop["id"], now, crop["yield"], crop["yield"], uid, idx))
                elif path == "/api/water":
                    if not land["crop_id"]:
                        raise ApiError("空地不用浇水")
                    if land["watered"]:
                        raise ApiError("这茬已经浇过水了")
                    if land_view(land, now)["mature"]:
                        raise ApiError("已经成熟了，直接收获吧")
                    conn.execute(
                        "UPDATE lands SET watered=1 WHERE user_id=? AND land_index=?",
                        (uid, idx))
                elif path == "/api/harvest":
                    if not land["crop_id"]:
                        raise ApiError("这块地是空的")
                    if not land_view(land, now)["mature"]:
                        raise ApiError("还没成熟")
                    crop = CROP_MAP[land["crop_id"]]
                    amount = land["yield_left"]
                    if amount > 0:
                        add_item(conn, "warehouse", uid, crop["id"], amount)
                    conn.execute(
                        "UPDATE users SET experience=experience+? WHERE id=?",
                        (crop["experience"], uid))
                    conn.execute(
                        "UPDATE lands SET crop_id=NULL, planted_at=NULL, watered=0, "
                        "yield_total=0, yield_left=0 WHERE user_id=? AND land_index=?",
                        (uid, idx))
                    conn.commit()
                    return self.send_json({"ok": True, "amount": amount,
                                           "crop_name": crop["name"],
                                           "experience": crop["experience"]})
                else:  # remove
                    if not land["crop_id"]:
                        raise ApiError("这块地是空的")
                    conn.execute(
                        "UPDATE lands SET crop_id=NULL, planted_at=NULL, watered=0, "
                        "yield_total=0, yield_left=0 WHERE user_id=? AND land_index=?",
                        (uid, idx))
                conn.commit()
                return self.send_json({"ok": True})

            if method == "POST" and path == "/api/sell":
                crop = CROP_MAP.get(int(data.get("crop_id") or 0))
                if not crop:
                    raise ApiError("作物不存在")
                row = conn.execute(
                    "SELECT quantity FROM warehouse WHERE user_id=? AND crop_id=?",
                    (uid, crop["id"])).fetchone()
                have = row["quantity"] if row else 0
                qty = int(data.get("quantity") or have)
                if qty < 1 or qty > have:
                    raise ApiError("仓库里没有这么多")
                gain = qty * crop["sell_price"]
                conn.execute(
                    "UPDATE warehouse SET quantity=quantity-? WHERE user_id=? AND crop_id=?",
                    (qty, uid, crop["id"]))
                conn.execute("UPDATE users SET gold=gold+? WHERE id=?", (gain, uid))
                conn.commit()
                return self.send_json({"ok": True, "gain": gain,
                                       "gold": me["gold"] + gain})

            if method == "GET" and path == "/api/users/search":
                q = (qs.get("q") or [""])[0].strip()
                if not q:
                    return self.send_json({"users": []})
                rows = conn.execute(
                    "SELECT id,username,nickname,experience FROM users "
                    "WHERE id<>? AND (username LIKE ? OR nickname LIKE ?) LIMIT 20",
                    (uid, f"%{q}%", f"%{q}%")).fetchall()
                out = []
                for r in rows:
                    rel = conn.execute(
                        "SELECT status, requester_id FROM friends WHERE "
                        "(requester_id=? AND addressee_id=?) OR "
                        "(requester_id=? AND addressee_id=?)",
                        (uid, r["id"], r["id"], uid)).fetchone()
                    state = "none"
                    if rel:
                        state = "friends" if rel["status"] == "accepted" else (
                            "sent" if rel["requester_id"] == uid else "received")
                    out.append({"id": r["id"], "username": r["username"],
                                "nickname": r["nickname"],
                                "level": level_of(r["experience"]), "relation": state})
                return self.send_json({"users": out})

            if method == "GET" and path == "/api/friends":
                def brief(other_id, req_id=None):
                    u = conn.execute(
                        "SELECT id,username,nickname,experience FROM users WHERE id=?",
                        (other_id,)).fetchone()
                    d = {"id": u["id"], "username": u["username"],
                         "nickname": u["nickname"], "level": level_of(u["experience"])}
                    if req_id:
                        d["request_id"] = req_id
                    return d
                friends, incoming, outgoing = [], [], []
                for r in conn.execute(
                        "SELECT * FROM friends WHERE requester_id=? OR addressee_id=?",
                        (uid, uid)).fetchall():
                    other = r["addressee_id"] if r["requester_id"] == uid else r["requester_id"]
                    if r["status"] == "accepted":
                        friends.append(brief(other))
                    elif r["addressee_id"] == uid:
                        incoming.append(brief(other, r["id"]))
                    else:
                        outgoing.append(brief(other, r["id"]))
                return self.send_json({"friends": friends, "incoming": incoming,
                                       "outgoing": outgoing})

            if method == "POST" and path == "/api/friends/request":
                target_id = data.get("user_id")
                if target_id is None and data.get("username"):
                    t = conn.execute("SELECT id FROM users WHERE username=? OR nickname=?",
                                     (data["username"], data["username"])).fetchone()
                    target_id = t["id"] if t else None
                if not target_id or int(target_id) == uid:
                    raise ApiError("不能添加自己或用户不存在")
                target_id = int(target_id)
                if not conn.execute("SELECT 1 FROM users WHERE id=?",
                                    (target_id,)).fetchone():
                    raise ApiError("用户不存在")
                if are_friends(conn, uid, target_id):
                    raise ApiError("已经是好友了")
                exist = conn.execute(
                    "SELECT * FROM friends WHERE (requester_id=? AND addressee_id=?) "
                    "OR (requester_id=? AND addressee_id=?)",
                    (uid, target_id, target_id, uid)).fetchone()
                if exist:
                    raise ApiError("好友请求已存在")
                conn.execute(
                    "INSERT INTO friends(requester_id,addressee_id,created_at) VALUES(?,?,?)",
                    (uid, target_id, now))
                notify(conn, target_id, f"{me['nickname']} 想加你为好友。")
                conn.commit()
                return self.send_json({"ok": True})

            if method == "POST" and path == "/api/friends/respond":
                req = conn.execute(
                    "SELECT * FROM friends WHERE id=? AND addressee_id=? AND status='pending'",
                    (int(data.get("request_id") or 0), uid)).fetchone()
                if not req:
                    raise ApiError("请求不存在")
                if data.get("accept"):
                    conn.execute("UPDATE friends SET status='accepted' WHERE id=?",
                                 (req["id"],))
                    notify(conn, req["requester_id"],
                           f"{me['nickname']} 接受了你的好友请求。")
                else:
                    conn.execute("DELETE FROM friends WHERE id=?", (req["id"],))
                conn.commit()
                return self.send_json({"ok": True})

            if method == "POST" and path == "/api/friends/delete":
                other = int(data.get("user_id") or 0)
                conn.execute(
                    "DELETE FROM friends WHERE (requester_id=? AND addressee_id=?) "
                    "OR (requester_id=? AND addressee_id=?)", (uid, other, other, uid))
                conn.commit()
                return self.send_json({"ok": True})

            m = re.fullmatch(r"/api/friends/(\d+)/farm", path)
            if method == "GET" and m:
                fid = int(m.group(1))
                if not are_friends(conn, uid, fid):
                    raise ApiError("只能访问好友的农场", 403)
                fu = conn.execute("SELECT * FROM users WHERE id=?", (fid,)).fetchone()
                lands = get_lands(conn, fid, now)
                for l in lands:
                    l["stolen_by_me"] = conn.execute(
                        "SELECT 1 FROM steal_records WHERE thief_id=? AND victim_id=? "
                        "AND land_index=? AND generation=?",
                        (uid, fid, l["land_index"], l["generation"])).fetchone() is not None
                return self.send_json({"user": user_public(fu), "lands": lands,
                                       "time": now})

            if method == "POST" and path == "/api/steal":
                fid = int(data.get("friend_id") or 0)
                idx = data.get("land_index")
                if idx is None or not (0 <= int(idx) < LAND_COUNT):
                    raise ApiError("地块编号不正确")
                idx = int(idx)
                if fid == uid or not are_friends(conn, uid, fid):
                    raise ApiError("只能偷好友的菜", 403)
                land = conn.execute(
                    "SELECT * FROM lands WHERE user_id=? AND land_index=?",
                    (fid, idx)).fetchone()
                if not land or not land["crop_id"]:
                    raise ApiError("这块地是空的")
                if not land_view(land, now)["mature"]:
                    raise ApiError("还没成熟，偷不了")
                if land["yield_left"] <= 0:
                    raise ApiError("已经被偷光了")
                already = conn.execute(
                    "SELECT 1 FROM steal_records WHERE thief_id=? AND victim_id=? "
                    "AND land_index=? AND generation=?",
                    (uid, fid, idx, land["generation"])).fetchone()
                if already:
                    raise ApiError("这一茬你已经偷过了")
                amount = min(random.randint(1, 5), land["yield_left"])
                crop = CROP_MAP[land["crop_id"]]
                conn.execute(
                    "UPDATE lands SET yield_left=yield_left-? "
                    "WHERE user_id=? AND land_index=?", (amount, fid, idx))
                conn.execute(
                    "INSERT INTO steal_records(thief_id,victim_id,land_index,generation,"
                    "amount,created_at) VALUES(?,?,?,?,?,?)",
                    (uid, fid, idx, land["generation"], amount, now))
                add_item(conn, "warehouse", uid, crop["id"], amount)
                notify(conn, fid,
                       f"{me['nickname']} 偷走了你 {amount} 个{crop['name']}。")
                conn.commit()
                return self.send_json({"ok": True, "amount": amount,
                                       "crop_name": crop["name"]})

            if method == "GET" and path == "/api/notifications":
                rows = conn.execute(
                    "SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 50",
                    (uid,)).fetchall()
                return self.send_json({"notifications": [
                    {"id": r["id"], "text": r["text"], "is_read": bool(r["is_read"]),
                     "created_at": r["created_at"]} for r in rows]})

            if method == "POST" and path == "/api/notifications/read":
                conn.execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (uid,))
                conn.commit()
                return self.send_json({"ok": True})

            raise ApiError("接口不存在", 404)
        finally:
            conn.close()


def main():
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"忘忧农场 v2 已启动: http://0.0.0.0:{PORT}  数据库: {DB_PATH}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
