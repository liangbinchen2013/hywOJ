# -*- coding: utf-8 -*-
"""hywOJ 私信/拉黑回归自测。

用法：python tests/verify_messages.py
- 复制当前源码到 run/verify_messages_env，空库启动隔离实例（端口 8125），不碰真实 data/；
- 覆盖：发送/回信/会话列表/未读、会话访问控制、拉黑拒发（零写入零通知）、
  解除拉黑恢复、输入校验、匿名拦截、账号注销清理。
"""
import atexit, http.client, json, os, re, shutil, socket, sqlite3, subprocess, sys, time, urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = os.path.join(ROOT, "run", "verify_messages_env")
DB = os.path.join(ENV, "data", "oj.db")
HOST, PORT = "127.0.0.1", 8125
RESULTS, SERVER, LOG = [], None, None


def _port_open():
    try:
        socket.create_connection((HOST, PORT), timeout=0.5).close()
        return True
    except OSError:
        return False


def _start():
    global SERVER, LOG
    if _port_open():
        raise SystemExit("端口 %d 已被占用，请先停掉旧实例" % PORT)
    shutil.rmtree(ENV, ignore_errors=True)
    os.makedirs(os.path.join(ENV, "run"), exist_ok=True)
    for name in ("oj_server.py", "oj_core.py", "oj_sandbox.py", "ojcore", "ojweb", "static", "toolchain"):
        src, dst = os.path.join(ROOT, name), os.path.join(ENV, name)
        if not os.path.exists(src):
            continue
        shutil.copytree(src, dst) if os.path.isdir(src) else shutil.copy2(src, dst)
    env = dict(os.environ, HYWOJ_PORT=str(PORT), HYWOJ_ALLOW_UNSANDBOXED="1", PYTHONIOENCODING="utf-8")
    LOG = open(os.path.join(ENV, "server.log"), "w", encoding="utf-8")
    SERVER = subprocess.Popen([sys.executable, "oj_server.py"], cwd=ENV, env=env,
                              stdout=LOG, stderr=subprocess.STDOUT)
    for _ in range(100):
        if _port_open():
            return
        time.sleep(0.2)
    raise SystemExit("隔离实例启动失败，见 %s" % (LOG.name if LOG else "server.log"))


def _stop():
    global SERVER
    if SERVER:
        SERVER.terminate()
        try:
            SERVER.wait(timeout=10)
        except subprocess.TimeoutExpired:
            SERVER.kill()
        SERVER = None
    if LOG:
        LOG.flush()


atexit.register(_stop)
_start()


def ok(tid, name, cond, detail=""):
    RESULTS.append({"id": tid, "name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + tid + " " + name + ((" | " + str(detail)[:180]) if detail else ""))


class Client:
    def __init__(self):
        self.cookie = ""

    def req(self, method, path, fields=None):
        conn = http.client.HTTPConnection(HOST, PORT, timeout=30)
        body = urllib.parse.urlencode(fields, doseq=True).encode() if fields is not None else None
        hd = {}
        if self.cookie:
            hd["Cookie"] = self.cookie
        if body is not None:
            hd["Content-Type"] = "application/x-www-form-urlencoded"
            hd["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=hd)
        r = conn.getresponse()
        raw = r.read().decode("utf-8", "replace")
        sc = r.getheader("Set-Cookie")
        if sc:
            m = re.match(r"(oj_token=[^;]+)", sc)
            if m:
                self.cookie = m.group(1)
        out = (r.status, raw, dict(r.getheaders()))
        conn.close()
        return out

    def get(self, path):
        return self.req("GET", path)

    def post(self, path, fields):
        return self.req("POST", path, fields)


def dbq(sql, args=()):
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
    conn.close()
    return rows


def cid_of(headers):
    m = re.search(r"/messages/(\d+)", headers.get("Location", ""))
    return int(m.group(1)) if m else 0


a, b, c, anon = Client(), Client(), Client(), Client()
for name, cl in (("msgalice", a), ("msgbob", b), ("msgcarol", c)):
    st, _, _ = cl.post("/register", {"username": name, "password": "Passw0rd!x", "nickname": name})
uids = {r["username"]: r["uid"] for r in dbq("SELECT uid,username FROM users")}
A, B, C = uids["msgalice"], uids["msgbob"], uids["msgcarol"]

tables = {r["name"] for r in dbq("SELECT name FROM sqlite_master WHERE type='table'")}
ok("M00", "schema: conversations/messages/blocks tables",
   {"private_conversations", "private_messages", "user_blocks"} <= tables, sorted(tables)[-5:])

# ---------- 发送与会话 ----------
st, _, h = a.post("/messages/new", {"uid": str(B), "content": "你好 Bob，这是一条私信"})
CID = cid_of(h)
rows = dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,))
notif = dbq("SELECT * FROM notifications WHERE uid=? AND kind='message'", (B,))
ok("M01", "send first message creates conversation + delivery notification",
   st == 303 and CID > 0 and len(rows) == 1 and rows[0]["sender_uid"] == A
   and rows[0]["content"] == "你好 Bob，这是一条私信" and len(notif) == 1
   and str(CID) in notif[0]["link"], {"st": st, "cid": CID, "msg": rows, "n": notif})

st, body, _ = b.get("/messages/%d" % CID)
ok("M02", "recipient can read history; heading links to peer UID with styled name",
   st == 200 and "你好 Bob" in body
   and bool(re.search(r'<a href="/user/%d">.*?msgalice.*?</a>' % A, body)), st)

st, _, h = b.post("/messages/%d/send" % CID, {"content": "收到，我是 Bob"})
conv_rows = dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,))
ok("M03", "recipient can reply in same conversation",
   st == 303 and len(conv_rows) == 2 and conv_rows[1]["sender_uid"] == B, st)

st, body, _ = a.get("/messages")
ok("M04", "conversation list shows peer, preview and unread",
   st == 200 and "/messages/%d" % CID in body and "收到，我是 Bob" in body
   and "未读" in body, st)
st, _, _ = a.get("/messages/%d" % CID)
unread_after = dbq("SELECT COUNT(*) AS n FROM private_messages WHERE receiver_uid=? AND is_read=0", (A,))[0]["n"]
ok("M05", "opening conversation marks incoming messages read", unread_after == 0, unread_after)

# ---------- 会话隔离 ----------
st, _, _ = c.get("/messages/%d" % CID)
before = len(dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,)))
st2, _, _ = c.post("/messages/%d/send" % CID, {"content": "偷看并插话"})
after = len(dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,)))
ok("M06", "third party cannot view or write conversation (404, no DB write)",
   st == 404 and st2 == 404 and before == after, {"get": st, "post": st2, "before": before, "after": after})
st, _, _ = anon.get("/messages/%d" % CID)
st2, _, h2 = anon.post("/messages/%d/send" % CID, {"content": "匿名"})
ok("M07", "anonymous needs login for messages",
   st == 303 and st2 == 303 and "/login" in h2.get("Location", ""), (st, st2))

# ---------- 拉黑：拒发、零写入、零通知 ----------
st, _, h = b.post("/blocks/block", {"uid": str(A)})
blocked = dbq("SELECT * FROM user_blocks WHERE uid=? AND blocked_uid=?", (B, A))
ok("M08", "block user persisted", st == 303 and len(blocked) == 1, (st, blocked))

msg_n = len(dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,)))
notif_n = len(dbq("SELECT * FROM notifications WHERE uid=? AND kind='message'", (B,)))
st, body, _ = a.post("/messages/%d/send" % CID, {"content": "被拉黑后发出的消息"})
msg_n2 = len(dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,)))
notif_n2 = len(dbq("SELECT * FROM notifications WHERE uid=? AND kind='message'", (B,)))
ok("M09", "blocked sender rejected: no write, no delivery, no notification, clear prompt",
   st == 403 and msg_n == msg_n2 and notif_n == notif_n2
   and "对方已拉黑你" in body and "未写入" in body and "被拉黑后发出的消息" not in body,
   {"st": st, "msg": (msg_n, msg_n2), "notif": (notif_n, notif_n2)})

st, body, _ = a.post("/messages/new", {"uid": str(B), "content": "换入口再发一次"})
msg_n3 = len(dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,)))
ok("M10", "block also enforced on new-conversation send path",
   st == 403 and msg_n3 == msg_n2 and "对方已拉黑你" in body, st)

st, body, _ = a.get("/messages/%d" % CID)
ok("M11", "blocked user still sees retained history but no send form",
   st == 200 and "收到，我是 Bob" in body and "对方已拉黑你" in body
   and 'action="/messages/%d/send"' % CID not in body, st)

st, body, _ = b.get("/messages/%d" % CID)
ok("M12", "blocker sees history plus explicit blocking notice",
   st == 200 and "你好 Bob" in body and "已拉黑对方" in body, st)

st, body, _ = b.post("/messages/%d/send" % CID, {"content": "反向发送"})
msg_n4 = len(dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,)))
ok("M13", "blocker cannot send either until unblocked (no silent one-way messages)",
   st == 403 and msg_n4 == msg_n3 and "解除拉黑" in body, st)

st, body, _ = b.get("/blocks")
ok("M14", "block list page shows peer and unblock action",
   st == 200 and "msgalice" in body and 'action="/blocks/unblock"' in body, st)

# ---------- 解除拉黑 ----------
st, _, h = b.post("/blocks/unblock", {"uid": str(A)})
st2, _, h2 = a.post("/messages/%d/send" % CID, {"content": "解除后再次发送"})
final = dbq("SELECT * FROM private_messages WHERE conversation_id=?", (CID,))
ok("M15", "unblock restores sending and message is recorded",
   st == 303 and st2 == 303 and len(final) == msg_n3 + 1
   and final[-1]["content"] == "解除后再次发送", (st, st2, len(final)))

# ---------- 校验与权限 ----------
cases = [
    ("self", a.post("/messages/new", {"uid": str(A), "content": "x"}), "不能给自己"),
    ("empty", a.post("/messages/new", {"uid": str(B), "content": "   "}), "内容不能为空"),
    ("missing", a.post("/messages/new", {"uid": "999999", "content": "x"}), "用户不存在"),
    ("baduid", a.post("/messages/new", {"uid": "1 OR 1=1", "content": "x"}), "UID 无效"),
    ("long", a.post("/messages/new", {"uid": str(C), "content": "x" * 2100}), "不能超过"),
]
all_ok = all(st in (400, 403) and txt in body for _, (st, body, _), txt in cases)
ok("M16", "input validation: self/empty/missing/bad uid/overlong", all_ok,
   [(n, x[0]) for n, x, _ in cases])

st, _, h = a.post("/blocks/block", {"uid": str(A)})
st2, _, h2 = anon.post("/blocks/block", {"uid": str(B)})
self_blocks = dbq("SELECT * FROM user_blocks WHERE uid=? AND blocked_uid=?", (A, A))
ok("M17", "cannot block self; anonymous cannot block",
   st == 303 and "err=" in h.get("Location", "") and not self_blocks
   and st2 == 303 and "/login" in h2.get("Location", ""), (st, st2))

st, body, _ = a.get("/user/%d" % B)
ok("M18", "peer profile exposes message + block actions",
   st == 200 and 'href="/messages/new?uid=%d"' % B in body
   and 'action="/blocks/block"' in body, st)
st, body, _ = a.get("/messages")
ok("M19", "main navigation links to messages", st == 200 and 'href="/messages"' in body, st)

# ---------- 注销账号时清理会话与拉黑 ----------
st, _, _ = a.post("/admin/bulk_user", {"uids": [str(C)], "action": "delete"})
left = dbq("SELECT * FROM private_conversations WHERE user_a=? OR user_b=?", (C, C))
ok("M20", "purge user removes related conversations/blocks",
   st == 303 and not left and not dbq("SELECT * FROM user_blocks WHERE uid=? OR blocked_uid=?", (C, C)), st)

failed = [r for r in RESULTS if not r["ok"]]
path = os.path.join(ROOT, "run", "verify_messages_results.json")
with open(path, "w", encoding="utf-8") as f:
    json.dump({"cases": RESULTS, "failed": [r["id"] for r in failed]}, f, ensure_ascii=False, indent=2)
print("\n%d/%d passed; evidence: %s" % (len(RESULTS) - len(failed), len(RESULTS), path))
sys.exit(1 if failed else 0)
