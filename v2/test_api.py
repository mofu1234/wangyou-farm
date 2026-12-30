#!/usr/bin/env python3
"""忘忧农场 v2 冒烟测试: 注册→买种→播种→浇水→成熟→好友→偷菜→收获→卖出"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

PORT = 18765
BASE = f"http://127.0.0.1:{PORT}"
HERE = os.path.dirname(os.path.abspath(__file__))


def call(path, body=None, token=None, expect_fail=False):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})},
        method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if expect_fail:
            return {"_status": e.code, **json.loads(e.read())}
        raise AssertionError(f"{path} 失败 {e.code}: {e.read().decode()}")


def main():
    tmp = tempfile.mkdtemp()
    db_path = os.path.join(tmp, "farm.db")
    env = {**os.environ, "PORT": str(PORT), "FARM_DB": db_path}
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(50):
            try:
                if call("/api/health").get("ok"):
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise AssertionError("服务未启动")

        crops = call("/api/crops")["crops"]
        assert len(crops) == 49, len(crops)

        a = call("/api/register", {"username": "alice", "nickname": "小爱", "password": "secret1"})
        b = call("/api/register", {"username": "bob", "nickname": "老鲍", "password": "secret2"})
        ta, tb = a["token"], b["token"]
        assert a["user"]["gold"] == 3000
        me = call("/api/me", token=ta)
        assert len(me["lands"]) == 12

        # 买白菜种子 x2, 种在 0 号地(原版 landIndex=0 的 bug 不能再犯)
        call("/api/shop/buy", {"crop_id": 1, "quantity": 2}, ta)
        call("/api/plant", {"land_index": 0, "crop_id": 1}, ta)
        call("/api/plant", {"land_index": 1, "crop_id": 1}, ta)
        call("/api/water", {"land_index": 1}, ta)
        # 未成熟不能收获
        assert call("/api/harvest", {"land_index": 0}, ta, expect_fail=True)["_status"] == 400

        # 直接改数据库播种时间, 模拟成熟
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE lands SET planted_at=? WHERE user_id=?",
                     (int(time.time()) - 10000, a["user"]["id"]))
        conn.commit(); conn.close()
        me = call("/api/me", token=ta)
        assert me["lands"][0]["mature"] and me["lands"][0]["yield_left"] == 12

        # 好友: bob 申请, alice 接受
        call("/api/friends/request", {"username": "alice"}, tb)
        reqs = call("/api/friends", token=ta)["incoming"]
        assert len(reqs) == 1
        call("/api/friends/respond", {"request_id": reqs[0]["request_id"], "accept": True}, ta)
        assert len(call("/api/friends", token=tb)["friends"]) == 1

        # bob 串门偷菜
        farm = call(f"/api/friends/{a['user']['id']}/farm", token=tb)
        assert farm["lands"][0]["mature"] and not farm["lands"][0]["stolen_by_me"]
        stolen = call("/api/steal", {"friend_id": a["user"]["id"], "land_index": 0}, tb)
        assert 1 <= stolen["amount"] <= 5, stolen
        # 同一茬不能再偷
        assert call("/api/steal", {"friend_id": a["user"]["id"], "land_index": 0},
                    tb, expect_fail=True)["_status"] == 400
        # 受害者产量被扣
        me = call("/api/me", token=ta)
        assert me["lands"][0]["yield_left"] == 12 - stolen["amount"]
        # 受害者收到通知
        notes = call("/api/notifications", token=ta)["notifications"]
        assert any("偷走" in n["text"] for n in notes), notes

        # alice 收获(被偷后剩余) + 卖出
        harv = call("/api/harvest", {"land_index": 0}, ta)
        assert harv["amount"] == 12 - stolen["amount"]
        gold_before = call("/api/me", token=ta)["user"]["gold"]
        sold = call("/api/sell", {"crop_id": 1}, ta)
        assert sold["gain"] == harv["amount"] * 2  # 白菜单价 2 金币
        assert call("/api/me", token=ta)["user"]["gold"] == gold_before + sold["gain"]

        # 重新播种后同一好友可以再偷新的一茬
        call("/api/shop/buy", {"crop_id": 1, "quantity": 1}, ta)
        call("/api/plant", {"land_index": 0, "crop_id": 1}, ta)
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE lands SET planted_at=? WHERE user_id=? AND land_index=0",
                     (int(time.time()) - 10000, a["user"]["id"]))
        conn.commit(); conn.close()
        again = call("/api/steal", {"friend_id": a["user"]["id"], "land_index": 0}, tb)
        assert again["amount"] >= 1

        # 登录校验
        assert call("/api/login", {"username": "alice", "password": "wrong"},
                    expect_fail=True)["_status"] == 401
        assert call("/api/login", {"username": "alice", "password": "secret1"})["token"]

        print("PASS")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
