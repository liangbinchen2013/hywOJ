# -*- coding: utf-8 -*-
"""hywOJ 回归自测：每条断言“攻击被拦截 / 正常功能仍可用”。

用法：python tests/verify_fixes.py
- 自动把当前源码复制到 run/verify_env，用空数据库在 8124 端口启动隔离实例；
- 全程不读写真实 data/，跑完自动关闭实例；
- 证据写入 run/verify_evidence/（含 results.json 与 server.log）。
Windows 开发机用 HYWOJ_ALLOW_UNSANDBOXED=1 允许无 bwrap 评测；Linux 有沙箱时可去掉。
"""
import http.client, urllib.parse, sqlite3, os, re, json, shutil, sys, time, subprocess, html, socket, atexit, threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = os.path.join(ROOT, "run", "verify_env")
EVID = os.path.join(ROOT, "run", "verify_evidence")
DB = os.path.join(ENV, "data", "oj.db")
HOST, PORT = "127.0.0.1", 8124
os.makedirs(EVID, exist_ok=True)

RESULTS = []
SERVER = None
_SERVER_LOG = None


def _port_open():
    try:
        socket.create_connection((HOST, PORT), timeout=0.5).close()
        return True
    except OSError:
        return False


def _start_isolated_server():
    """在当前源码的副本上启动空库实例，确保测的是工作区代码且不碰真实数据。"""
    global SERVER, _SERVER_LOG
    if _port_open():
        raise SystemExit("端口 %d 已被占用，请先停掉旧实例再运行" % PORT)
    shutil.rmtree(ENV, ignore_errors=True)
    os.makedirs(os.path.join(ENV, "run"), exist_ok=True)
    for name in ("oj_server.py", "oj_core.py", "oj_sandbox.py", "ojcore", "ojweb",
                 "static", "toolchain"):
        src = os.path.join(ROOT, name)
        dst = os.path.join(ENV, name)
        if not os.path.exists(src):
            continue
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    env = dict(os.environ, HYWOJ_PORT=str(PORT), HYWOJ_ALLOW_UNSANDBOXED="1",
               PYTHONIOENCODING="utf-8")
    _SERVER_LOG = open(os.path.join(EVID, "server.log"), "w", encoding="utf-8")
    SERVER = subprocess.Popen([sys.executable, "oj_server.py"], cwd=ENV, env=env,
                              stdout=_SERVER_LOG, stderr=subprocess.STDOUT)
    for _ in range(100):
        if _port_open():
            return
        time.sleep(0.2)
    SERVER.terminate()
    raise SystemExit("隔离实例启动失败，见 run/verify_evidence/server.log")


def _stop_isolated_server():
    global SERVER
    if SERVER is not None:
        SERVER.terminate()
        try:
            SERVER.wait(timeout=10)
        except subprocess.TimeoutExpired:
            SERVER.kill()
        SERVER = None
    if _SERVER_LOG is not None:
        _SERVER_LOG.flush()


atexit.register(_stop_isolated_server)
_start_isolated_server()


def record(tid, name, ok, detail="", evidence=None):
    RESULTS.append({"id": tid, "name": name, "ok": bool(ok),
                    "detail": str(detail)[:500], "evidence": evidence or []})
    print(("PASS " if ok else "FAIL ") + tid + " " + name + ((" | " + str(detail)[:150]) if detail else ""))


def save(name, data):
    path = os.path.join(EVID, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2))
    return os.path.basename(path)


class Client:
    def __init__(self):
        self.cookie = ""
        self.headers = {}

    def req(self, method, path, body=None, ctype="application/x-www-form-urlencoded",
            headers=None, timeout=300):
        conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
        hd = dict(self.headers)
        hd.update(headers or {})
        data = None
        if body is not None:
            data = body.encode("utf-8") if isinstance(body, str) else body
            hd.setdefault("Content-Type", ctype)
            hd["Content-Length"] = str(len(data))
        if self.cookie:
            hd["Cookie"] = self.cookie
        try:
            conn.request(method, path, body=data, headers=hd)
            r = conn.getresponse()
            raw = r.read().decode("utf-8", "replace")
            self.last_headers = dict(r.getheaders())
            sc = r.getheader("Set-Cookie")
            if sc:
                m = re.match(r"(oj_token=[^;]+)", sc)
                if m:
                    self.cookie = m.group(1)
            status = r.status
        except ConnectionError as e:
            # 服务端在读取大 body 前主动断开（413 后 close），属预期拦截
            status, raw, self.last_headers = 0, "connection-aborted: %s" % e, {}
        finally:
            conn.close()
        return status, raw, self.last_headers

    def get(self, path, headers=None, timeout=300):
        return self.req("GET", path, None, headers=headers, timeout=timeout)

    def post(self, path, fields, headers=None):
        return self.req("POST", path, urllib.parse.urlencode(fields, doseq=True), headers=headers)


def dbq(sql, args=()):
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return rows


def dbx(sql, args=()):
    conn = sqlite3.connect(DB, timeout=30)
    conn.execute(sql, args)
    conn.commit()
    conn.close()


def loc_id(h, pat):
    m = re.search(pat, h.get("Location", ""))
    return int(m.group(1)) if m else 0


def create_problem(c, title, domain="public", allow_solution=True):
    fields = {"title": title, "description": "d", "difficulty": "入门",
              "time_limit": "1000", "memory_limit": "256", "scoring": "average",
              "sample_in": "1 2\n", "sample_out": "3\n"}
    if allow_solution:
        fields["allow_solution"] = "1"
    if domain:
        fields["domain"] = domain
    st, body, h = c.post("/create_problem", fields)
    pid = loc_id(h, r"/problem/(\d+)")
    if pid:
        c.post("/problem/%d/data/add" % pid, {"input": "5 7\n", "output": "12\n"})
    return pid, st


def create_contest(c, title, rule="ioi", domain="public", **extra):
    fields = {"title": title, "description": "d", "rule": rule,
              "start_time": "2020-01-01 00:00:00", "end_time": "2099-12-31 23:59:59"}
    if domain:
        fields["domain"] = domain
    fields.update(extra)
    st, body, h = c.post("/create_contest", fields)
    return loc_id(h, r"/contest/(\d+)/edit"), st


def submit(c, pid, code, contest_id=0):
    f = {"problem_id": str(pid), "language": "python3", "code": code}
    if contest_id:
        f["contest_id"] = str(contest_id)
    st, body, h = c.post("/submit", f)
    return loc_id(h, r"/result/(\d+)"), st, body, h


admin, u1, u2, anon = Client(), Client(), Client(), Client()

# ===================== V00 账号与基础数据 =====================
for name, c in (("auditadmin", admin), ("neguser1", u1), ("neguser2", u2)):
    c.post("/register", {"username": name, "password": "Passw0rd!x", "nickname": name})
rows = dbq("SELECT uid,username,is_admin FROM users ORDER BY uid")
uid1 = rows[0]["uid"]
uid2 = rows[1]["uid"]
uid3 = rows[2]["uid"]
record("V00", "register 3 users; first is admin",
       len(rows) == 3 and rows[0]["is_admin"] == 1, [dict(r) for r in rows])

P, st = create_problem(admin, "fix-problem-XYZ")
HP, st2 = create_problem(admin, "fix-hidden-XYZ", domain="hidden")
D1, _ = create_problem(admin, "del-one")
D2, _ = create_problem(admin, "del-two")
record("V01", "create problems incl. hidden", all([P, HP, D1, D2]), {"P": P, "HP": HP})

sid_ac, st, _, _ = submit(u1, P, "a,b=map(int,input().split())\nprint(a+b)\n")
ac_row = dbq("SELECT status FROM submissions WHERE id=?", (sid_ac,))
record("V02", "normal judging still works (dev mode)", st == 303 and ac_row and ac_row[0]["status"] == "AC",
       {"sid": sid_ac, "status": ac_row[0]["status"] if ac_row else None})

# ===================== V03 大 body 在读取前被拒绝 =====================
# 只发 headers，声明 50MB Content-Length；服务端必须在读取 body 前直接回 413
import socket
sock = socket.create_connection((HOST, PORT), timeout=30)
sock.sendall(("POST /login HTTP/1.1\r\nHost: %s:%d\r\nContent-Type: application/x-www-form-urlencoded\r\n"
              "Content-Length: %d\r\nConnection: close\r\n\r\n" % (HOST, PORT, 50 * 1024 * 1024)).encode())
head = sock.recv(4096).decode("utf-8", "replace").split("\r\n")[0]
sock.close()
record("V03", "P0-2 50MB declared Content-Length rejected before read (413)",
       " 413 " in head, {"status_line": head})

# ===================== V04 bulk unban 越权被拒 =====================
admin.post("/admin/ban_user", {"uid": str(uid3)})
st, body, h = u1.post("/admin/bulk_user", {"action": "unban", "uids": str(uid3)})
still = dbq("SELECT is_banned FROM users WHERE uid=?", (uid3,))[0]["is_banned"]
st_login, _, _ = u2.post("/login", {"username": "neguser2", "password": "Passw0rd!x"})
record("V04", "P1-1 normal user cannot bulk-unban", st == 403 and still == 1,
       {"http": st, "is_banned": still})
admin.post("/admin/unban_user", {"uid": str(uid3)})
u2.post("/login", {"username": "neguser2", "password": "Passw0rd!x"})

# ===================== V05 工单自助提权被拒 =====================
admin.post("/admin/set_perms", {"uid": str(uid2), "p_ticket": "1"})
st, body, h = u1.post("/tickets/new", {"kind": "perm", "perm_target": "contest",
                                       "perm_action": "grant", "title": "self", "content": "self"})
tid = loc_id(h, r"/ticket/(\d+)")
st_self, body_self, _ = u1.post("/ticket/%d/approve_perm" % tid, {})
perms_after_self = dbq("SELECT perm_contest FROM users WHERE uid=?", (uid2,))[0]["perm_contest"]
st_admin, _, _ = admin.post("/ticket/%d/approve_perm" % tid, {})
perms_after_admin = dbq("SELECT perm_contest FROM users WHERE uid=?", (uid2,))[0]["perm_contest"]
save("V05_ticket.html", body_self)
record("V05", "P1-2 self-approval blocked, other admin can still approve",
       perms_after_self == 0 and perms_after_admin == 1
       and ("不能审批自己" in body_self or st_self != 303),
       {"self_http": st_self, "after_self": perms_after_self, "admin_http": st_admin,
        "after_admin": perms_after_admin})
admin.post("/admin/set_perms", {"uid": str(uid2)})   # 复位

# ===================== V06 文章自审被拒 =====================
admin.post("/admin/set_perms", {"uid": str(uid2), "p_ticket": "1"})
st, body, h = u1.post("/articles/new", {"title": "self-audit-XYZ", "category": "personal", "content": "c"})
aid = loc_id(h, r"/article/(\d+)")
u1.post("/article/%d/request_audit" % aid, {})
trow = dbq("SELECT id FROM tickets WHERE kind='article' AND article_id=? ORDER BY id DESC LIMIT 1", (aid,))
st_a, body_a, _ = u1.post("/ticket/%d/article_audit" % (trow[0]["id"] if trow else 0),
                          {"status": "approved", "note": "self"})
arow = dbq("SELECT audit_status FROM articles WHERE id=?", (aid,))[0]
save("V06_article_audit.html", body_a)
record("V06", "P1-2 self article audit blocked", arow["audit_status"] != "approved",
       {"http": st_a, "status": arow["audit_status"]})
admin.post("/admin/set_perms", {"uid": str(uid2)})

# ===================== V07 XSS：删除确认改为 data 属性 =====================
payload = "x',alert(document.domain),'y"
st, body, h = u1.post("/create_contest", {"title": payload, "description": "d", "rule": "ioi",
                                          "start_time": "2020-01-01 00:00:00",
                                          "end_time": "2099-12-31 23:59:59"})
cid_x = loc_id(h, r"/contest/(\d+)/edit")
st, page, h = admin.get("/contest/%d" % cid_x)
bad_handler = re.search(r'(?<![\w-])on\w+="[^"]*alert\(document\.domain\)', page)
good_data = "data-confirm=" in page
save("V07_contest_page.html", page)
record("V07", "P1-3 contest title no longer lands in an inline JS handler",
       not bad_handler and good_data, {"bad_handler": bool(bad_handler), "data_confirm": good_data})

# 文章删除
st, body, h = u1.post("/articles/new", {"title": "art" + payload, "category": "personal", "content": "x"})
aid_x = loc_id(h, r"/article/(\d+)")
st, apage, h = admin.get("/article/%d" % aid_x)
bad_a = re.search(r'(?<![\w-])on\w+="[^"]*alert\(document\.domain\)', apage)
record("V07b", "P1-3 article title no longer lands in inline JS", not bad_a,
       {"bad_handler": bool(bad_a)})
save("V07b_article_page.html", apage)

# 改名 prompt
rename_payload = "x'),alert(9),('y"
admin.post("/admin/rename_user", {"uid": str(uid3), "username": rename_payload})
st, mpage, h = admin.get("/manage?tab=users")
bad_r = re.search(r'(?<![\w-])on\w+="[^"]*alert\(9\)', mpage)
good_r = 'data-rename-name=' in mpage
save("V07c_manage.html", mpage)
record("V07c", "P1-3 rename prompt uses data attributes, no inline JS payload",
       not bad_r and good_r, {"bad_handler": bool(bad_r), "data_rename": good_r})
admin.post("/admin/rename_user", {"uid": str(uid3), "username": "neguser2"})

# 标签删除确认
payload_tag = "tag',alert(7),'x"
admin.post("/tags/add", {"name": payload_tag, "color": "#123456"})
st, tpage, h = admin.get("/tags")
bad_t = re.search(r'(?<![\w-])on\w+="[^"]*alert\(7\)', tpage)
good_t = "data-confirm=" in tpage
save("V07d_tags.html", tpage)
record("V07d", "P1-3 tag delete confirm no inline JS", not bad_t and good_t,
       {"bad_handler": bool(bad_t), "data_confirm": good_t})

# ===================== V08 代码安全正则 =====================
sys.path.insert(0, ROOT)
os.environ["HYWOJ_ALLOW_UNSANDBOXED"] = "1"
import oj_core as core_root
checks = {
    "cpp_basic": core_root.check_code_safety('std::basic_ifstream<char> f("x");', "cpp14")[0],
    "cpp_ifstream": core_root.check_code_safety('std::ifstream f;', "cpp14")[0],
    "py_fileio": core_root.check_code_safety('import io\nio.FileIO("x")', "python3")[0],
    "py_open": core_root.check_code_safety('print(open("x").read())', "python3")[0],
}
record("V08", "P1-4 basic_ifstream / io.FileIO now blocked by safety policy",
       (not checks["cpp_basic"]) and (not checks["cpp_ifstream"])
       and (not checks["py_fileio"]) and (not checks["py_open"]), checks)

# ===================== V09 沙箱缺失时 fail-closed（子进程） =====================
code = ("import sys, tempfile; sys.path.insert(0, %r); import oj_core; "
        "r = oj_core._sb_run([sys.executable, '-c', 'print(1)'], workdir=tempfile.mkdtemp(), phase='run'); "
        "print('RC=', r.returncode)") % ROOT
env2 = dict(os.environ)
env2.pop("HYWOJ_ALLOW_UNSANDBOXED", None)
rp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env2)
save("V09_failclosed.txt", rp.stdout + "\n" + rp.stderr[-500:])
record("V09", "P0-1/_sb_run fail-closed when sandbox missing", "RC= 126" in rp.stdout,
       rp.stdout.strip()[-80:])

# ===================== V10 Hack 运行确实走 _sb_run =====================
calls = []


class _FakeR:
    returncode = 0
    stdout = b"ok"
    stderr = b""
    anomalies = []
    truncated = False
    memory_peak = 0
    memory_exceeded = False
    cpu_ms = 0


def _fake_sb(cmd, **kw):
    calls.append(kw)
    return _FakeR()


import importlib
_impl_mod = importlib.import_module(core_root.run_on_input.__module__)
_orig_sb = _impl_mod._sb_run
_impl_mod._sb_run = _fake_sb
try:
    status, out = core_root.run_on_input("print(1)", "python3", "", job={})
finally:
    _impl_mod._sb_run = _orig_sb
record("V10", "P0-1 run_on_input goes through _sb_run (Hack path sandboxed)",
       status == "AC" and calls and calls[0].get("phase") == "run",
       {"status": status, "calls": len(calls)})

# ===================== V11 未审核题解不公开 =====================
st, body, h = u1.post("/articles/new", {"title": "pending-sol-XYZ", "category": "solution",
                                        "problem_id": str(P), "content": "pending body"})
aid_sol = loc_id(h, r"/article/(\d+)")
st, spage, h = anon.get("/problem/%d/solutions" % P)
arow = dbq("SELECT audit_status FROM articles WHERE id=?", (aid_sol,))[0]
record("V11", "P2-1 pending solution hidden from public solutions page",
       arow["audit_status"] == "pending" and "pending-sol-XYZ" not in spage,
       {"status": arow["audit_status"], "aid": aid_sol})

# ===================== V12 rule_box 不泄露隐藏题 =====================
CR, _ = create_contest(admin, "rulebox", rule="ioi", domain="public")
admin.post("/contest/%d/add_problem" % CR, {"problem_id": str(HP)})
st, cpage, h = anon.get("/contest/%d" % CR)
leak = ("%d 题 100 分" % HP) in cpage or "fix-hidden-XYZ" in cpage
record("V12", "P2-2 rule_box / contest page no longer leak hidden problem", not leak,
       {"hidden_id_in_page": leak})
save("V12_contest.html", cpage)

# ===================== V13 封榜不再被提交页绕过 =====================
CF, _ = create_contest(admin, "freeze", rule="icpc", domain="public",
                       freeze_time="2020-01-02 00:00:00")
admin.post("/contest/%d/add_problem" % CF, {"problem_id": str(P)})
admin.post("/contest/%d/add_problem" % CF, {"problem_id": str(HP)})
submit(u2, P, "a,b=map(int,input().split())\nprint(a+b)\n", contest_id=CF)
submit(admin, HP, "a,b=map(int,input().split())\nprint(a+b)\n", contest_id=CF)
st_rank, rank_page, h = anon.get("/contest/%d?tab=rank" % CF)
st_sub, sub_page, h = anon.get("/contest/%d/submissions" % CF)
record("V13", "P2-3 frozen contest submissions page hides post-freeze rows and hidden title",
       "封榜" in rank_page and 'class="st AC"' not in sub_page
       and "fix-hidden-XYZ" not in sub_page,
       {"frozen": "封榜" in rank_page, "ac": 'class="st AC"' in sub_page,
        "hidden_title": "fix-hidden-XYZ" in sub_page})
save("V13_submissions.html", sub_page)

# ===================== V14 OI 源码访问控制 =====================
CO, _ = create_contest(admin, "oi-source", rule="oi", domain="public")
admin.post("/contest/%d/add_problem" % CO, {"problem_id": str(P)})
o_sid, st_o, _, _ = submit(u2, P, "a,b=map(int,input().split())\nprint(a+b)\n", contest_id=CO)
st_anon, _, _ = anon.get("/result/%d/code" % o_sid)
st_owner, own_code, _ = u2.get("/result/%d/code" % o_sid)
st_admin, admin_code, _ = admin.get("/result/%d/code" % o_sid)
record("V14", "P2-4 OI source: anon blocked, owner/admin allowed",
       st_anon == 403 and st_owner == 200 and "input().split()" in own_code
       and st_admin == 200,
       {"anon": st_anon, "owner": st_owner, "admin": st_admin})

# ===================== V15 隐藏域讨论不泄漏 =====================
st, body, h = u1.post("/discuss/new", {"board": "problem", "problem_id": str(HP),
                                       "title": "hidden-post-XYZ", "content": "hi"})
st_d, dpage, h = anon.get("/discuss")
st_home, home_page, h = anon.get("/")
record("V15", "P2-5 hidden problem discussion hidden from /discuss and home",
       "hidden-post-XYZ" not in dpage and "hidden-post-XYZ" not in home_page,
       {"post_http": st, "discuss": "hidden-post-XYZ" in dpage,
        "home": "hidden-post-XYZ" in home_page})

# ===================== V16 删题分值对齐 + 悬空引用清理 =====================
CS, _ = create_contest(admin, "score-fix", rule="ioi", domain="public")
admin.post("/contest/%d/add_problem" % CS, {"problem_id": str(D1)})
admin.post("/contest/%d/add_problem" % CS, {"problem_id": str(D2)})
admin.post("/contest/%d/edit" % CS, {"title": "score-fix", "description": "d", "rule": "ioi",
                                     "start_time": "2020-01-01 00:00:00",
                                     "end_time": "2099-12-31 23:59:59",
                                     "score_%d" % D1: "30", "score_%d" % D2: "70"})
st, body, h = u1.post("/articles/new", {"title": "stale-ref-XYZ", "category": "solution",
                                        "problem_id": str(D1), "content": "c"})
stale_aid = loc_id(h, r"/article/(\d+)")
admin.post("/admin/delete_problem", {"pid": str(D1)})
crow = dbq("SELECT problem_ids,problem_scores FROM contests WHERE id=?", (CS,))[0]
srow = dbq("SELECT problem_id FROM articles WHERE id=?", (stale_aid,))[0]
record("V16", "P2-6 delete problem rebuilds scores and clears stale article ref",
       crow["problem_ids"] == str(D2) and crow["problem_scores"] == "70"
       and int(srow["problem_id"] or 0) == 0,
       {"ids": crow["problem_ids"], "scores": crow["problem_scores"],
        "article_problem_id": srow["problem_id"]})

# ===================== V17 重测缺源码不再卡 PENDING =====================
rj_sid, st, _, _ = submit(u1, P, "a,b=map(int,input().split())\nprint(a+b)\n")
before = dbq("SELECT status FROM submissions WHERE id=?", (rj_sid,))[0]["status"]
rj_dir = os.path.join(ENV, "data", "users", "%d_neguser1" % uid2, "submissions", str(rj_sid))
if os.path.isdir(rj_dir):
    shutil.rmtree(rj_dir)
admin.post("/admin/rejudge_one", {"sid": str(rj_sid)})
after = dbq("SELECT status FROM submissions WHERE id=?", (rj_sid,))[0]["status"]
record("V17", "P2-7 rejudge with missing source keeps previous status",
       before == "AC" and after == "AC", {"before": before, "after": after})

# ===================== V18 编辑题目限额仍生效 =====================
st, body, h = u1.post("/create_problem", {"title": "limit-fix", "description": "d",
                                          "difficulty": "入门", "time_limit": "1000",
                                          "memory_limit": "256", "scoring": "average",
                                          "sample_in": "1 2\n", "sample_out": "3\n"})
EP = loc_id(h, r"/problem/(\d+)")
u1.post("/problem/%d/data/add" % EP, {"input": "5 7\n", "output": "12\n"})
st, body, h = u1.post("/problem/%d/edit" % EP, {"title": "limit-fix", "description": "d",
                                                "difficulty": "入门", "time_limit": "999999999",
                                                "memory_limit": "999999"})
erow = dbq("SELECT time_limit,memory_limit FROM problems WHERE id=?", (EP,))[0]
st2, body2, h = u1.post("/problem/%d/data/1" % EP, {"time_limit": "999999999", "memory_limit": "999999"})
record("V18", "P2-8 edit problem/data rejects over-limit values",
       st == 400 and st2 == 400 and erow["time_limit"] == 1000,
       {"edit_http": st, "case_http": st2, "db_tl": erow["time_limit"]})

# ===================== V19 普通用户不能设 rated/Hack =====================
RE, _ = create_contest(u1, "rated-fix", rule="ioi", domain="public",
                       rated="1", hack_enabled="1")
rrow = dbq("SELECT rated,hack_enabled FROM contests WHERE id=?", (RE,))[0]
record("V19", "P2-9 normal user rated/hack switches forced off",
       rrow["rated"] == 0 and rrow["hack_enabled"] == 0, dict(rrow))

# ===================== V20 会话/CSRF =====================
login = Client()
st, body, h = login.post("/login", {"username": "neguser1", "password": "Passw0rd!x"})
ck = h.get("Set-Cookie", "")
# CSRF：跨站 Origin 被拒
st_csrf, _, _ = login.post("/list/new", {"title": "csrf-test", "description": ""},
                           headers={"Origin": "http://evil.example"})
# 手动过期
tok = (re.match(r"oj_token=([^;]+)", ck).group(1) if re.match(r"oj_token=([^;]+)", ck) else "")
if tok:
    dbx("UPDATE sessions SET expires_at='2020-01-01 00:00:00' WHERE token=?", (tok,))
c2 = Client()
c2.cookie = "oj_token=" + tok
st_home, home_body, h = c2.get("/")
record("V20", "P2-10 SameSite cookie, CSRF origin check and session expiry work",
       "SameSite=Lax" in ck and st_csrf == 403 and "登录" in home_body
       and "neguser1" not in home_body,
       {"cookie": ck, "csrf_http": st_csrf, "expired_home": st_home})
u1.post("/login", {"username": "neguser1", "password": "Passw0rd!x"})

# ===================== V21 /api/run 需登录且限速 =====================
st_anon, body_anon, h = anon.post("/api/run", {"language": "python3", "code": "print(42)", "input": ""})
st_run, body_run, h = u1.post("/api/run", {"language": "python3", "code": "print(42)", "input": ""})
# 限流窗口是「距上次请求开始 < 1 秒」。单次自测在慢机器上本身就要跑 1~2 秒，
# 所以顺序发第二个请求天然落在窗口外（放行是正确行为，不是缺陷）。
# 这里并发打两枪：后台线程先占位，主线程 0.2 秒后补打 —— 两枪必须恰好一枪 429。
_burst = {}
def _burst_hit():
    try:
        _burst["code"], _, _ = u1.post("/api/run", {"language": "python3", "code": "print(42)",
                                                    "input": ""})
    except Exception as e:                     # 线程内异常要带出来，否则 join 后看不到
        _burst["code"] = "ERR:%s" % e
_codes = []
for _try in range(3):
    time.sleep(1.2)                            # 先让限流窗口空出来，避免上一轮残留
    _burst.clear()
    _th = threading.Thread(target=_burst_hit, daemon=True)
    _th.start()
    time.sleep(0.2)
    st_rate, body_rate, h = u1.post("/api/run", {"language": "python3", "code": "print(42)",
                                                 "input": ""})
    _th.join(timeout=120)
    _codes = [st_rate, _burst.get("code")]
    if sorted(_codes) == [200, 429]:
        break
record("V21", "P2-11 /api/run requires login and rate-limits",
       st_anon == 403 and st_run == 200 and "42" in body_run and sorted(_codes) == [200, 429],
       {"anon": st_anon, "run": st_run, "burst": _codes, "tries": _try + 1})
time.sleep(1.1)

# ===================== V22 set_domain 权限修复 =====================
admin.post("/admin/set_perms", {"uid": str(uid2), "p_contest": "1"})
st, body, h = u1.post("/admin/set_domain", {"kind": "contest", "id": str(CR), "domain": "public"})
admin.post("/admin/set_perms", {"uid": str(uid2)})
record("V22", "P2-12 perm_contest can set contest domain", st == 303, {"http": st})

# ===================== V23 开放重定向修复 =====================
st, body, h = u1.post("/list/new", {"title": "redirect-fix", "description": ""})
lid = loc_id(h, r"/list/(\d+)")
st, body, h = u1.post("/list/%d/delete" % lid, {"back": "//evil.example/x"})
loc = h.get("Location", "")
record("V23", "P2-13 back=//evil.example no longer redirects off-site",
       not loc.startswith("//evil.example"), loc)

# ===================== V24 工单通知超级管理员 =====================
before_n = dbq("SELECT COUNT(*) n FROM notifications WHERE uid=?", (uid1,))[0]["n"]
st, body, h = u2.post("/tickets/new", {"kind": "consult", "title": "notify-fix-XYZ",
                                       "content": "please"})
newtid = loc_id(h, r"/ticket/(\d+)")
after_n = dbq("SELECT COUNT(*) n FROM notifications WHERE uid=?", (uid1,))[0]["n"]
linked = dbq("SELECT COUNT(*) n FROM notifications WHERE uid=? AND link=?",
             (uid1, "/ticket/%d" % newtid))[0]["n"]
record("V24", "P2-14 new ticket notifies uid1", after_n == before_n + 1 and linked == 1,
       {"before": before_n, "after": after_n, "linked": linked})

# ===================== V25 到期禁言不再显示 =====================
dbx("UPDATE users SET is_muted=1, muted_at='2020-01-01 00:00:00', "
    "mute_until='2020-01-01 00:00:00', mute_reason='expired' WHERE uid=?", (uid3,))
st, mpage, h = admin.get("/manage?tab=users")
shown = "禁言至 2020-01-01 00:00:00" in mpage
save("V25_manage.html", mpage)
dbx("UPDATE users SET is_muted=0, muted_at='', mute_until='', mute_reason='' WHERE uid=?", (uid3,))
record("V25", "P2-15 expired mute no longer shown in manage panel", not shown,
       {"expired_tag": shown})

# ===================== V26 超长内容被拒 =====================
big = "A" * 200000
st, body, h = u1.post("/discuss/new", {"board": "academic", "problem_id": "0",
                                       "title": "long-fix", "content": big})
crow = dbq("SELECT COUNT(*) n FROM discussions WHERE title='long-fix'")[0]["n"]
record("V26", "P3-5 200KB discussion rejected", st == 200 and crow == 0
       and ("不能超过" in body or "提交失败" in body),
       {"http": st, "rows": crow})

# ===================== V27 非法比赛时间被拒 =====================
IT, _ = create_contest(u1, "time-fix", rule="ioi", domain=None)
before_t = dbq("SELECT start_time,end_time FROM contests WHERE id=?", (IT,))[0]
st, body, h = u1.post("/contest/%d/edit" % IT, {"title": "time-fix", "description": "d",
                                                "rule": "ioi", "start_time": "not-a-time",
                                                "end_time": "2099-99-99 99:99:99"})
after_t = dbq("SELECT start_time,end_time FROM contests WHERE id=?", (IT,))[0]
record("V27", "P3-6 invalid contest time rejected", st == 400
       and dict(after_t) == dict(before_t),
       {"http": st, "before": dict(before_t), "after": dict(after_t)})

# ===================== V28 README/实现一致 =====================
readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
srv = (open(os.path.join(ROOT, "oj_server.py"), encoding="utf-8").read()
       + open(os.path.join(ROOT, "ojweb", "state.py"), encoding="utf-8").read())
ok_readme = ("1 GB" in readme) and ("4 MB" in readme) and ("4m" in readme)
ok_code = ('"HYWOJ_MAX_UPLOAD_MB", "1024"' in srv) and ("CHUNK_SIZE = 4 * 1024 * 1024" in srv)
record("V28", "P3-4 README upload/chunk values match code", ok_readme and ok_code,
       {"readme": ok_readme, "code": ok_code})

# ===================== V29 管理员仍可创建 Hack 赛（功能保留） =====================
CH, st = create_contest(admin, "hack-ok", rule="icpc", domain="public", hack_enabled="1")
hrow = dbq("SELECT hack_enabled FROM contests WHERE id=?", (CH,))[0]
record("V29", "admin can still create Hack-enabled contest (feature kept)",
       st == 303 and hrow["hack_enabled"] == 1, dict(hrow))

# ===================== V30 全站主要页面冒烟（拆分回归） =====================
smoke_urls = [
    "/", "/problems", "/problem/1", "/problem/1/solutions", "/contests",
    "/contest/%d" % cid_x, "/contest/%d?tab=rank" % cid_x, "/contest/%d?tab=vp" % cid_x,
    "/contest/%d/submissions" % cid_x, "/submissions", "/discuss", "/articles",
    "/article/%d" % aid_x, "/lists", "/guzhi", "/manage", "/manage?tab=users",
    "/tags", "/settings", "/notifications", "/tickets", "/ticket/%d" % tid,
    "/submit", "/admin/rejudge_status",
]
smoke_bad = []
for u in smoke_urls:
    st, body, _ = admin.get(u)
    if st != 200:
        smoke_bad.append({"url": u, "http": st, "snippet": body[:120]})
save("V30_smoke.json", smoke_bad)
record("V30", "GET smoke: %d main pages all 200" % len(smoke_urls),
       not smoke_bad, {"bad": smoke_bad[:5]})

# ===================== V31 支持 UID 登录 =====================
c_uid = Client()
c_uid.post("/register", {"username": "uiduser", "password": "Passw0rd!x", "nickname": "uiduser"})
uid_new = dbq("SELECT uid FROM users WHERE username='uiduser'")[0]["uid"]
c_uid2 = Client()
st_uid, _, _ = c_uid2.post("/login", {"username": "UID %d" % uid_new, "password": "Passw0rd!x"})
home_uid, home_body, _ = c_uid2.get("/")
c_bad = Client()
st_bad, bad_body, _ = c_bad.post("/login", {"username": "UID %d" % uid_new, "password": "wrong-pass"})
record("V31", "login by UID works and wrong password is rejected",
       st_uid == 303 and "uiduser" in home_body and st_bad == 200 and "UID 或密码错误" in bad_body,
       {"login": st_uid, "home": home_uid, "bad_login": st_bad})

# ===================== V32 自助改名 30 天冷却 =====================
c_ren = Client()
c_ren.post("/register", {"username": "renuser", "password": "Passw0rd!x", "nickname": "renuser"})
st_r1, _, _ = c_ren.post("/settings/username", {"username": "renuser2", "password": "Passw0rd!x"})
name1 = dbq("SELECT username FROM users WHERE uid=(SELECT uid FROM users WHERE username='renuser2')")
st_r2, _, _ = c_ren.post("/settings/username", {"username": "renuser3", "password": "Passw0rd!x"})
name2 = dbq("SELECT username FROM users WHERE username IN ('renuser2','renuser3')")
st_set, settings_page, _ = c_ren.get("/settings")
c_relogin = Client()
st_relogin, _, _ = c_relogin.post("/login", {"username": "renuser2", "password": "Passw0rd!x"})
st_manage, manage_page, _ = admin.get("/manage?tab=users")
cooldown_hint = ("还需" in settings_page) and ("30 天" in settings_page)
admin_hint = ("不受用户 30 天改名限制" in manage_page)
record("V32", "self rename once works, second rename blocked for 30 days",
       st_r1 == 303 and len(name1) == 1 and st_r2 == 303 and [r["username"] for r in name2] == ["renuser2"]
       and st_relogin == 303 and cooldown_hint,
       {"first": st_r1, "second": st_r2, "relogin": st_relogin, "cooldown_hint": cooldown_hint})
record("V32b", "admin rename confirm explains session/cooldown behavior", admin_hint,
       {"http": st_manage, "hint": admin_hint})

# ===================== V33 数据导入（upstream 功能）：超管专属 + 口令 + zip 路径防护 =====================
st_imp, imp_page, _ = admin.get("/manage?tab=import")
imp_ui = ("数据导入" in imp_page) and ('action="/admin/import_data"' in imp_page)
st_anon_imp, _, _ = anon.post("/admin/import_data", {"confirm": "覆盖导入"})
st_u1_imp, _, _ = u1.post("/admin/import_data", {"confirm": "覆盖导入"})
st_bad_word, _, _ = admin.post("/admin/import_data", {"confirm": "wrong"})
traversal_ok = (core_root._import_relname("../evil") is None
                and core_root._import_relname("C:/Windows/x") is None
                and core_root._import_relname("/etc/passwd") is None
                and core_root._import_relname("data/oj.db") == "data/oj.db")
missing_zip_rejected = False
try:
    core_root._import_members([])
except ValueError:
    missing_zip_rejected = True
record("V33", "data-import UI is super-admin only; confirm word and zip paths guarded",
       st_imp == 200 and imp_ui and st_anon_imp == 403 and st_u1_imp == 403
       and st_bad_word == 400 and traversal_ok and missing_zip_rejected,
       {"ui": st_imp, "anon": st_anon_imp, "normal": st_u1_imp, "bad_word": st_bad_word,
        "traversal": traversal_ok, "missing_zip": missing_zip_rejected})


# ===================== V34 保存 OJ 快照：超管专属 + 生成 + 下载 =====================
st_snap_ui, snap_page, _ = admin.get("/manage?tab=snapshot")
snap_ui = ("保存 OJ 快照" in snap_page) and ('action="/admin/snapshot"' in snap_page)
st_anon_snap, _, _ = anon.post("/admin/snapshot", {})
st_u1_snap, _, _ = u1.post("/admin/snapshot", {})
st_anon_dl, _, _ = anon.get("/admin/snapshot_download?f=hywoj_data_2000-01-01.zip")
st_snap_go, _, snap_h = admin.post("/admin/snapshot", {})
snap_loc = (snap_h or {}).get("Location", "")
snap_job = ""
if "job=" in snap_loc:
    snap_job = urllib.parse.parse_qs(urllib.parse.urlparse(snap_loc).query).get("job", [""])[0]
snap_info, snap_state = {}, ""
_deadline = time.time() + 120
while snap_job and time.time() < _deadline:
    st_sj, snap_body, _ = admin.get("/admin/snapshot_status?job=" + urllib.parse.quote(snap_job))
    try:
        snap_info = json.loads(snap_body)
    except ValueError:
        snap_info = {"state": "error", "text": snap_body[:120]}
    snap_state = snap_info.get("state", "")
    if snap_state in ("done", "error"):
        break
    time.sleep(0.4)
snap_name = snap_info.get("filename", "")
snap_path = os.path.join(ENV, "run", "snapshots", snap_name) if snap_name else ""
snap_ok = False
snap_detail = {"state": snap_state, "name": snap_name, "text": snap_info.get("text", "")}
if snap_state == "done" and os.path.isfile(snap_path):
    import zipfile as _zf
    with _zf.ZipFile(snap_path) as z:
        names = z.namelist()
        with z.open("data/oj.db") as f:
            db_bytes = f.read()
    names_ok = ("data/oj.db" in names
                and any(n.startswith("data/problems/") for n in names)
                and not any(n.endswith(("-wal", "-shm")) for n in names))
    _tmp = os.path.join(ENV, "run", "snap_check.db")
    with open(_tmp, "wb") as f:
        f.write(db_bytes)
    _c = sqlite3.connect(_tmp)
    _q = _c.execute("PRAGMA quick_check").fetchone()[0]
    _n_users = _c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    _c.close()
    try:
        os.unlink(_tmp)
    except OSError:
        pass
    snap_ok = names_ok and str(_q).lower() == "ok" and _n_users > 0
    snap_detail.update({"entries": len(names), "quick_check": _q, "users": _n_users})
st_snap_head, _, snap_head_h = admin.req("HEAD", "/admin/snapshot_download?job=" +
                                         urllib.parse.quote(snap_job or ""))
snap_disp = (snap_head_h or {}).get("Content-Disposition", "")
st_snap_by_name, _, _ = admin.req("HEAD", "/admin/snapshot_download?f=" +
                                 urllib.parse.quote(snap_name or "x.zip"))
st_snap_trav, _, _ = admin.get("/admin/snapshot_download?f=..%2Fdata%2Foj.db")
record("V34", "snapshot tab is super-admin only and generates a downloadable data zip",
       st_snap_ui == 200 and snap_ui and st_anon_snap == 403 and st_u1_snap == 403
       and st_anon_dl == 403 and st_snap_go == 303 and snap_ok
       and st_snap_head == 200 and "attachment" in snap_disp and "hywoj_data_" in snap_disp
       and st_snap_by_name == 200 and st_snap_trav == 404,
       dict(snap_detail, ui=st_snap_ui, anon_post=st_anon_snap, user_post=st_u1_snap,
            anon_dl=st_anon_dl, head=st_snap_head, by_name=st_snap_by_name,
            traversal=st_snap_trav, disposition=snap_disp))


# ===================== V35 Markdown 实时预览：登录校验 + 与正式渲染一致 + XSS 拦截 =====================
pv_src = ("## 标题\n\n**粗体** 与 $x^2$ 与 `code`\n\n"
          "| a | b |\n|---|---|\n| 1 | 2 |\n\n```cpp\nint main(){return 0;}\n```\n")
st_pv_anon, body_pv_anon, _ = anon.post("/md_preview", {"text": pv_src})
st_pv, body_pv, hdr_pv = admin.post("/md_preview", {"text": pv_src})
try:
    pv_json = json.loads(body_pv)
except ValueError:
    pv_json = {}
pv_html = pv_json.get("html", "") if isinstance(pv_json, dict) else ""
pv_ctype = str((hdr_pv or {}).get("Content-Type", ""))
pv_ok = (st_pv == 200 and bool(pv_json.get("ok")) and pv_ctype.startswith("application/json")
         and "<h2>" in pv_html and "<strong>" in pv_html
         and 'class="math-inline"' in pv_html and "<code>" in pv_html and "md-table" in pv_html)
st_xss, body_xss, _ = admin.post("/md_preview", {
    "text": '<script>alert(1)</script>[click](javascript:alert(1))<img src=x onerror=alert(1)>'})
try:
    xss_html = json.loads(body_xss).get("html", "")
except ValueError:
    xss_html = ""
xss_low = xss_html.lower()
xss_ok = ("<script>" not in xss_low and "&lt;script&gt;" in xss_html
          and 'href="javascript:' not in xss_low and "<img" not in xss_low
          and "data:text/html" not in xss_low)
st_big, body_big, _ = admin.post("/md_preview", {"text": "x" * 210000})
try:
    big_json = json.loads(body_big)
except ValueError:
    big_json = {}
big_ok = st_big == 200 and big_json.get("cut") is True and big_json.get("limit") == 200000

_edit, edit_html, _ = admin.get("/problem/%d/edit" % P)
_newdisc, disc_html, _ = admin.get("/discuss/new")
_newart, art_html, _ = admin.get("/articles/new")
_newticket, ticket_html, _ = admin.get("/tickets/new")
_newlist, list_html, _ = admin.get("/list/new")
_home, home_html, _ = admin.get("/user/%d" % uid1)
marks = {"problem_edit": edit_html.count("data-md-preview>"),
         "discuss_new": disc_html.count("data-md-preview>"),
         "article_new": art_html.count("data-md-preview>"),
         "ticket_new": ticket_html.count("data-md-preview>"),
         "list_new": list_html.count("data-md-preview>"),
         "home_edit": home_html.count("data-md-preview>")}
ui_ok = (marks["problem_edit"] == 5 and marks["discuss_new"] == 1 and marks["article_new"] == 1
         and marks["ticket_new"] == 1 and marks["list_new"] == 1 and marks["home_edit"] == 1
         and "md-pv-toggle" in edit_html and "ojMdPreviewInit" in edit_html
         and "/md_preview" in edit_html)
record("V35", "markdown preview: login-only, renders like published content, escapes XSS",
       st_pv_anon == 403 and pv_ok and xss_ok and big_ok and ui_ok,
       {"anon": st_pv_anon, "ok": pv_json.get("ok"), "ctype": pv_ctype,
        "xss_status": st_xss, "xss_ok": xss_ok, "big": {"status": st_big,
        "cut": big_json.get("cut"), "limit": big_json.get("limit")}, "marks": marks,
        "sample_html": pv_html[:200]})

# ===================== V36 部署稳定性：单请求 body 上限 / 进程限制 / 无致命 systemd 项 =====================
def _declared_only(path, nbytes, wait=1.0, cookie=""):
    """只发请求头 + 声明 Content-Length，不发 body：看服务端是否在读取前就拒绝。"""
    sk = socket.create_connection((HOST, PORT), timeout=20)
    ch = ("Cookie: %s\r\n" % cookie) if cookie else ""
    sk.sendall(("POST %s HTTP/1.1\r\nHost: %s:%d\r\nContent-Type: application/x-www-form-urlencoded\r\n"
                "Content-Length: %d\r\nConnection: close\r\n%s\r\n"
                % (path, HOST, PORT, nbytes, ch)).encode())
    sk.settimeout(wait)
    try:
        raw = sk.recv(4096).decode("utf-8", "replace")
    except socket.timeout:
        raw = ""          # 服务端在等 body（说明这个大小是被接受的），主动断开即可
    sk.close()
    return raw.split("\r\n")[0] if raw else "(no-response)"

big_create = _declared_only("/create_problem", 200 * 1024 * 1024, cookie=admin.cookie)
big_chunk = _declared_only("/upload/chunk?token=x&index=0", 64 * 1024 * 1024, cookie=admin.cookie)
ok_chunk = _declared_only("/upload/chunk?token=x&index=0", 4 * 1024 * 1024, wait=0.6,
                          cookie=admin.cookie)
big_form = _declared_only("/problem/%d/edit" % P, 64 * 1024 * 1024, cookie=admin.cookie)
src_base = open(os.path.join(ROOT, "ojweb", "base.py"), encoding="utf-8").read()
src_state = open(os.path.join(ROOT, "ojweb", "state.py"), encoding="utf-8").read()
src_srv = open(os.path.join(ROOT, "oj_server.py"), encoding="utf-8").read()
body_ok = ("413" in big_create and "413" in big_chunk and "413" in big_form
           and "413" not in ok_chunk)
limits_ok = ('HYWOJ_MAX_UPLOAD_MB", "1024"' in src_state)
bounded_ok = ("class BoundedHTTPServer" in src_base and "BoundedHTTPServer((" in src_srv
              and "timeout = 120" in src_base)
deploy_txt = ""
for cand in (os.path.join(ROOT, "deploy.sh"),
             os.path.join(ROOT, "migrate", "deploy.sh"),
             os.path.join(ROOT, "..", "hywoj-public", "deploy.sh")):
    if os.path.isfile(cand):
        dtxt = open(cand, encoding="utf-8", errors="replace").read()
        deploy_txt += dtxt
        # 只看真正生效的指令行（# 开头的是注释，注释里出现 LimitCPU 是正常的提醒）
        for line in dtxt.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith(("LimitCPU=", "LimitAS=", "LimitDATA=", "LimitNPROC=")):
                deploy_txt += "\n###FOUND-BAD### " + s + "\n"
        if "LimitNOFILE=" in dtxt or "hywoj.service" in dtxt:
            deploy_txt += "\n###HAS-SERVICE###\n"
deploy_ok = ("###FOUND-BAD###" not in deploy_txt and "###HAS-SERVICE###" in deploy_txt)
import oj_core as _core
try:
    _limit_warns = _core.check_process_limits()
    has_check = callable(_core.check_process_limits)
except Exception as _e:
    _limit_warns, has_check = ["ERR: %s" % _e], False
record("V36", "deploy hardening: body caps, bounded connections, no RLIMIT_CPU in service unit",
       body_ok and limits_ok and bounded_ok and deploy_ok and has_check,
       {"create_200mb": big_create, "chunk_64mb": big_chunk, "chunk_4mb": ok_chunk,
        "form_64mb": big_form, "body_ok": body_ok, "limits_ok": limits_ok,
        "bounded_ok": bounded_ok, "deploy_ok": deploy_ok, "rlimit_warns": _limit_warns})

# ===================== V37 题目附件：上传 / 展示 / 下载 / 权限 / 删除 =====================
def _mp_upload(c, path, field, filename, content, extra=None):
    boundary = "----hywojV37"
    chunks = []
    for k, v in (extra or {}).items():
        chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                       % (boundary, k, v)).encode("utf-8"))
    body = b"".join(chunks)
    body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n"
             % (boundary, field, filename)).encode("utf-8")
    body += content + ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    return c.req("POST", path, body, ctype="multipart/form-data; boundary=%s" % boundary)

payload = b"hello attachment \xe4\xb8\xad\xe6\x96\x87\n" * 100
CN_NAME = "\u9644\u4ef6-\u6837\u4f8b\u5305.pdf"
st_an, _, _ = _mp_upload(anon, "/problem/%d/attach/upload" % P, "attfile", "anon.txt", b"x")
st_other, _, _ = _mp_upload(u1, "/problem/%d/attach/upload" % P, "attfile", "other.txt", b"x")
st_up, _, h_up = _mp_upload(admin, "/problem/%d/attach/upload" % P, "attfile", CN_NAME,
                            payload, {"note": "V37 test"})
att_rows = dbq("SELECT * FROM problem_files WHERE problem_id=?", (P,))
fid = att_rows[0]["id"] if att_rows else 0
stored_ok = False
if att_rows:
    ap = os.path.join(ENV, "data", "problems", str(P), "attach", att_rows[0]["stored"])
    stored_ok = os.path.isfile(ap) and open(ap, "rb").read() == payload
_page, page_html, _ = admin.get("/problem/%d" % P)
_edit, edit_html2, _ = admin.get("/problem/%d/edit" % P)
show_ok = ("题目附件" in page_html and ("/problem/%d/attach/%d" % (P, fid)) in page_html
           and "V37 test" in page_html)
manage_ok = (('action="/problem/%d/attach/upload"' % P) in edit_html2
             and "data-big-upload" in edit_html2 and "上传 / 删除" in edit_html2)
st_dl, dl_body, dl_h = anon.get("/problem/%d/attach/%d" % (P, fid))
disp = (dl_h or {}).get("Content-Disposition", "")
dl_ok = (st_dl == 200 and "attachment" in disp and "filename*=UTF-8" in disp
         and payload[:8].decode("utf-8", "ignore") in dl_body)
# 隐藏题的附件：外人不可见，作者（管理员）可见
st_hup, _, _ = _mp_upload(admin, "/problem/%d/attach/upload" % HP, "attfile", "hidden.txt", b"h")
hrow = dbq("SELECT id FROM problem_files WHERE problem_id=?", (HP,))
h_fid = hrow[0]["id"] if hrow else 0
st_hidden_anon, _, _ = anon.get("/problem/%d/attach/%d" % (HP, h_fid))
st_hidden_owner, _, _ = admin.get("/problem/%d/attach/%d" % (HP, h_fid))
# 文件名穿越：上传带 ../ 的名字，落盘展示名必须被清理掉路径
_mp_upload(admin, "/problem/%d/attach/upload" % P, "attfile", "../../evil.txt", b"evil")
tra_names = [r["filename"] for r in dbq("SELECT filename FROM problem_files WHERE problem_id=?", (P,))]
BS = chr(92)
trav_ok = ("evil.txt" in tra_names
           and not any(("/" in n) or (BS in n) or (".." in n) for n in tra_names))
st_del_other, _, _ = u1.post("/problem/%d/attach/%d/delete" % (P, fid), {})
st_del, _, _ = admin.post("/problem/%d/attach/%d/delete" % (P, fid), {})
gone = dbq("SELECT 1 FROM problem_files WHERE id=?", (fid,))
st_gone, _, _ = anon.get("/problem/%d/attach/%d" % (P, fid))
record("V37", "problem attachments: owner-only upload, public download, hidden-problem isolation, delete",
       st_an == 403 and st_other == 403 and st_up == 303 and bool(fid) and stored_ok
       and show_ok and manage_ok and st_dl == 200 and dl_ok
       and st_hup == 303 and st_hidden_anon == 404 and st_hidden_owner == 200
       and trav_ok and st_del_other == 403 and st_del == 303 and not gone and st_gone == 404,
       {"anon": st_an, "other": st_other, "upload": st_up, "fid": fid, "stored_ok": stored_ok,
        "show_ok": show_ok, "manage_ok": manage_ok, "download": st_dl, "disp": disp,
        "dl_ok": bool(dl_ok), "hidden_anon": st_hidden_anon, "hidden_owner": st_hidden_owner,
        "trav_ok": trav_ok, "names": tra_names, "del_other": st_del_other,
        "del": st_del, "after_delete": st_gone})

# ===================== V38 重测权限独立：题管/赛管不再自带，超管可单独分配 ==============
c_rj = Client()
c_rj.post("/register", {"username": "rjuser", "password": "Passw0rd!x", "nickname": "rjuser"})
rj_uid = dbq("SELECT uid FROM users WHERE username='rjuser'")[0]["uid"]
# 只给题目+比赛管理：这两个权限不该再附带重测能力
admin.post("/admin/set_perms", {"uid": str(rj_uid), "p_problem": "1", "p_contest": "1"})
st_pc_prob, _, _ = c_rj.post("/admin/rejudge_problem", {"pid": str(P)})
st_pc_one, _, _ = c_rj.post("/admin/rejudge_one", {"sid": str(sid_ac)})
st_pc_all, _, _ = c_rj.post("/admin/rejudge_all", {"kind": "problem", "target": str(P)})
_m_pc, rj_pc_page, _ = c_rj.get("/manage?tab=judge")
pc_no_button = ('action="/admin/rejudge_all"' not in rj_pc_page
                and "重测（单题 / 单场 / 全站）" not in rj_pc_page)
# 超管单独分配「重测管理」
admin.post("/admin/set_perms", {"uid": str(rj_uid), "p_rejudge": "1"})
rj_perm = dbq("SELECT perm_problem,perm_contest,perm_rejudge,perm_submit FROM users WHERE uid=?",
              (rj_uid,))[0]
st_rj_ok, _, _ = c_rj.post("/admin/rejudge_problem", {"pid": str(P)})
_m_ok, rj_ok_page, _ = c_rj.get("/manage?tab=judge")
rj_button = ('action="/admin/rejudge_all"' in rj_ok_page
             and "重测（单题 / 单场 / 全站）" in rj_ok_page)
_m_pm, perm_page, _ = admin.get("/manage?tab=perms")
perm_ui = ("重测管理" in perm_page) and ('name="p_rejudge"' in perm_page)
# 旧 perm_submit 授权仍然有效（历史兼容），撤销后两列一起归零
legacy_ok = (core_root.has_perm({"uid": 9, "perm_rejudge": 0, "perm_submit": 1}, "rejudge")
             and core_root.has_perm({"uid": 9, "perm_rejudge": 1}, "rejudge")
             and not core_root.has_perm({"uid": 9, "perm_rejudge": 0, "perm_submit": 0}, "rejudge"))
admin.post("/admin/set_perms", {"uid": str(rj_uid)})
rj_revoked = dbq("SELECT perm_rejudge,perm_submit FROM users WHERE uid=?", (rj_uid,))[0]
st_after_revoke, _, _ = c_rj.post("/admin/rejudge_problem", {"pid": str(P)})
record("V42", "rejudge is its own permission: problem/contest perms no longer imply it",
       st_pc_prob == 403 and st_pc_one == 403 and st_pc_all == 403 and pc_no_button
       and rj_perm["perm_rejudge"] == 1 and rj_perm["perm_problem"] == 0
       and rj_perm["perm_submit"] == 1 and st_rj_ok == 303 and rj_button and perm_ui
       and legacy_ok and rj_revoked["perm_rejudge"] == 0 and rj_revoked["perm_submit"] == 0
       and st_after_revoke == 403,
       {"with_problem_perm": [st_pc_prob, st_pc_one, st_pc_all], "no_button": pc_no_button,
        "perm_row": dict(rj_perm), "granted_rejudge": st_rj_ok, "button": rj_button,
        "perm_ui": perm_ui, "legacy": legacy_ok, "revoked": dict(rj_revoked),
        "after_revoke": st_after_revoke})


# ===================== V39 重测队列：多任务排队，不再互相顶掉 =====================
def _rj_status():
    _s, _b, _ = admin.get("/admin/rejudge_status")
    try:
        return json.loads(_b)
    except ValueError:
        return {}


def _wait_rj_idle(timeout=180):
    _deadline = time.time() + timeout
    last = {}
    while time.time() < _deadline:
        last = _rj_status()
        if last and not last.get("running") and last.get("queued", 0) == 0:
            return last
        time.sleep(0.25)
    return last


_wait_rj_idle(180)                       # 先等 V42 触发的那次跑完
_st1, _, _h1 = admin.post("/admin/rejudge_problem", {"pid": str(P)})
_st2, _, _h2 = admin.post("/admin/rejudge_problem", {"pid": str(P)})
_st3, _, _h3 = admin.post("/admin/rejudge_all", {"kind": "problem", "target": str(P)})
_loc2 = urllib.parse.unquote((_h2 or {}).get("Location", ""))
_loc3 = urllib.parse.unquote((_h3 or {}).get("Location", ""))
_queued_msg = ("已加入重测队列" in _loc2) and ("已加入重测队列" in _loc3)
_snap_mid = _rj_status()
_multi = int(_snap_mid.get("task_count", 0)) >= 3 and _snap_mid.get("queued", 0) > 0
_snap_end = _wait_rj_idle(240)
_tasks = _snap_end.get("tasks", [])[:3]
_all_done = bool(_tasks) and len(_tasks) >= 3 and all(
    t["finished"] and t["done"] == t["total"] for t in _tasks)
_none_blocked = all("已有重测任务在运行" not in urllib.parse.unquote((_h or {}).get("Location", ""))
                    for _h in (_h1, _h2, _h3))
_st_clear, _, _h_clear = admin.post("/admin/rejudge_clear", {})
record("V39", "rejudge queue accepts multiple tasks and drains them all in order",
       _st1 == 303 and _st2 == 303 and _st3 == 303 and _queued_msg and _none_blocked
       and _multi and _all_done and _st_clear == 303,
       {"http": [_st1, _st2, _st3], "msg": [_loc2[:40], _loc3[:40]], "mid": {
           "task_count": _snap_mid.get("task_count"), "queued": _snap_mid.get("queued")},
        "end_tasks": [{"label": t["label"], "done": t["done"], "total": t["total"],
                       "ok": t["ok"], "failed": t["failed"], "finished": t["finished"]}
                      for t in _tasks], "clear": _st_clear})


# ===================== V40 全站重测：后台静默，不刷「评测中」 =====================
_ac_total = dbq("SELECT COUNT(*) AS n FROM submissions WHERE status='AC'")[0]["n"]
_n_total = dbq("SELECT COUNT(*) AS n FROM submissions")[0]["n"]
_st_silent, _, _h_silent = admin.post("/admin/rejudge_all", {"kind": "all", "only": "ac"})
_silent_task = None
_saw_pending = 0
_deadline = time.time() + 240
while time.time() < _deadline:
    _s = _rj_status()
    for t in _s.get("tasks", []):
        if t["label"].startswith("全站"):
            _silent_task = t
    _saw_pending = max(_saw_pending, dbq(
        "SELECT COUNT(*) AS n FROM submissions WHERE status='PENDING'")[0]["n"])
    if _silent_task and _silent_task["finished"]:
        break
    time.sleep(0.2)
_all_ok = (_ac_total > 0 and bool(_silent_task) and _silent_task["total"] == _ac_total
           and _ac_total <= _n_total)
_silent_ok = (bool(_silent_task) and _silent_task["silent"] and _silent_task["finished"]
              and _silent_task["done"] == _silent_task["total"]
              and _saw_pending == 0)
_ac_after = dbq("SELECT status FROM submissions WHERE id=?", (sid_ac,))[0]["status"]
record("V40", "site-wide rejudge runs silently in background without marking everything PENDING",
       _all_ok and _st_silent == 303 and _silent_ok and _ac_after == "AC",
       {"ac_selected": _ac_total, "all_submissions": _n_total, "post": _st_silent,
        "task": ({"label": _silent_task["label"], "silent": _silent_task["silent"],
                  "done": _silent_task["done"], "total": _silent_task["total"],
                  "ok": _silent_task["ok"], "failed": _silent_task["failed"]}
                 if _silent_task else None),
        "pending_seen": _saw_pending, "ac_after": _ac_after})


# ===================== V41 并发额度：正常评测优先，重测只吃空闲核 + 额外 1 核 =====================
_P = core_root._SlotPool(4, 1)          # 模拟 8 核：正常评测 4，重测额外 1
_n4 = [_P.acquire() for _ in range(4)]
_r_extra = _P.acquire(rejudge=True, timeout=0.3)     # 评测占满 4 时，重测拿到额外那 1 个
_r_over = _P.acquire(rejudge=True, timeout=0.2)      # 总额度 5 满了，再要就拿不到
_P.release()                                          # 评测跑完一个测试点
_r_freed = _P.acquire(rejudge=True, timeout=0.3)     # 腾出来的核给重测
_n_prio = _P.acquire()                               # 但评测随时能优先拿回自己的额度
_stats = _P.stats()
for _ in range(4):
    _P.release()
for _ in range(2):
    _P.release(rejudge=True)
_Q = core_root._SlotPool(1, 0)          # 核数 < 3：不额外开
_q_a = _Q.acquire()
_q_b = _Q.acquire(rejudge=True, timeout=0.2)
_Q.release()
_q_c = _Q.acquire(rejudge=True, timeout=0.2)
_Q.release(rejudge=True)
_live = core_root.slot_stats()
record("V41", "rejudge runs below normal judging, with exactly one extra core (not when <3 cores)",
       all(_n4) and _r_extra and not _r_over and _r_freed and _n_prio
       and _stats["capacity"] == 5 and _q_a and not _q_b and _q_c
       and _live["extra"] == (1 if _live["cores"] >= 3 else 0),
       {"normal4": _n4, "extra": _r_extra, "overflow": _r_over, "freed": _r_freed,
        "priority": _n_prio, "capacity": _stats["capacity"],
        "small_box": [_q_a, _q_b, _q_c], "live": _live})
# ===================== V43 首页友链 =====================
st_fl_home, fl_home, _ = anon.get("/")
fl_ok = (st_fl_home == 200
         and 'href="https://www.rusin7.com"' in fl_home and "如形の小站" in fl_home
         and 'href="https://note.rusin7.com"' in fl_home and "如形の笔记" in fl_home)
st_fl_ui, fl_ui, _ = admin.get("/manage?tab=links")
fl_no_ui = st_fl_ui == 200 and 'friend_links' not in fl_ui and "首页友链" not in fl_ui
st_fl_post, _, _ = admin.post("/admin/friend_links", {"friend_links": "x|https://x.example"})
record("V43", "homepage friend links are hardcoded, with no admin config endpoint",
       fl_ok and fl_no_ui and st_fl_post == 404,
       {"home": st_fl_home, "links_visible": fl_ok, "manage_ui": st_fl_ui,
        "no_config_ui": fl_no_ui, "post": st_fl_post})

# ===================== V44 登录持久化 / gzip / 静态资源缓存 =====================
_c44 = Client()
_st44, _b44, _h44 = _c44.post("/login", {"username": "auditadmin", "password": "Passw0rd!x"})
_ck44 = _h44.get("Set-Cookie", "") or ""
ck_persist = ("Max-Age=2592000" in _ck44) and ("HttpOnly" in _ck44)
_st_gz, _b_gz, _h_gz = admin.get("/", headers={"Accept-Encoding": "gzip"})
gz_on = _h_gz.get("Content-Encoding") == "gzip"
_st_pl, _b_pl, _h_pl = admin.get("/")
gz_off = _h_pl.get("Content-Encoding") is None      # 没声明 gzip 时不能偷偷压
_m_css = re.search(r'href="/static/app\.css\?v=([0-9a-f]{8,})"', _b_pl)
_st_css, _b_css, _h_css = anon.get("/static/app.css?v=1")
css_immut = "immutable" in (_h_css.get("Cache-Control") or "")
_etag44 = _h_css.get("ETag", "")
_st_304, _b_304, _ = anon.get("/static/app.css?v=1", headers={"If-None-Match": _etag44})
_st_k, _b_k, _h_k = anon.get("/static/katex/katex.min.js")
_k_etag = _h_k.get("ETag", "")
_st_k304, _b_k304, _ = anon.get("/static/katex/katex.min.js", headers={"If-None-Match": _k_etag})
record("V44", "persistent login cookie, gzip responses, long-cached static assets",
       ck_persist and gz_on and gz_off and bool(_m_css) and _st_css == 200 and css_immut
       and _st_304 == 304 and _b_304 == "" and _st_k == 200 and _st_k304 == 304,
       {"cookie": _ck44.replace(_c44.cookie, "oj_token=***") if _c44.cookie else _ck44,
        "gzip": gz_on, "plain_uncompressed": gz_off,
        "css_ver": (_m_css.group(1) if _m_css else ""), "inline_style_left": "<style>" in _b_pl[:2000],
        "css": _st_css, "immutable": css_immut, "css_304": _st_304,
        "katex": _st_k, "katex_kb": round(len(_b_k) / 1024, 1), "katex_304": _st_k304})

# ===================== V45 所有上传统一走分片 =====================
_st_b, _b_b, _ = admin.post("/upload/begin", {"total": "2048"})
_tok45 = ""
try:
    _tok45 = json.loads(_b_b).get("token", "")
except Exception:
    pass
_st_c, _b_c, _ = admin.req("POST", "/upload/chunk?token=%s&index=0" % urllib.parse.quote(_tok45),
                           b"y" * 2048, ctype="application/octet-stream")
_st_f, _b_f, _ = admin.req("POST", "/upload/finish?token=%s" % urllib.parse.quote(_tok45))
try:
    chunk_ok = bool(json.loads(_b_c).get("ok")) and bool(json.loads(_b_f).get("ok"))
except Exception:
    chunk_ok = False
_st_pg, _b_pg, _ = admin.get("/create_problem")
js_unified = ("var picked = fi" in _b_pg) and ("size > CHUNK" not in _b_pg)
record("V45", "every upload goes through the chunked pipeline (no small-file direct path)",
       _st_b == 200 and chunk_ok and js_unified,
       {"begin": _st_b, "chunk": _st_c, "finish": _st_f, "pipeline": chunk_ok,
        "js_unified": js_unified})

# ===================== V46 「备份」「分配权限」可下放，但不可二次分配 =====================
c_grant, c_vict = Client(), Client()
c_grant.post("/register", {"username": "grantor", "password": "Passw0rd!x", "nickname": "grantor"})
c_vict.post("/register", {"username": "victim", "password": "Passw0rd!x", "nickname": "victim"})
gid = dbq("SELECT uid FROM users WHERE username='grantor'")[0]["uid"]
vid = dbq("SELECT uid FROM users WHERE username='victim'")[0]["uid"]
_st_nog, _, _ = c_grant.post("/admin/set_perms", {"uid": str(vid), "p_problem": "1"})
_p0 = dbq("SELECT perm_problem,perm_backup,perm_grant FROM users WHERE uid=?", (vid,))[0]
no_grant_denied = _st_nog == 403 and _p0["perm_problem"] == 0

admin.post("/admin/set_perms", {"uid": str(gid), "p_grant": "1"})
_granted = dbq("SELECT perm_grant FROM users WHERE uid=?", (gid,))[0]["perm_grant"] == 1
# 持有 grant 的人可以给他人分配常规管理权限
_st_ok, _, _ = c_grant.post("/admin/set_perms", {"uid": str(vid), "p_problem": "1"})
_p1 = dbq("SELECT perm_problem FROM users WHERE uid=?", (vid,))[0]
can_grant_normal = _st_ok == 303 and _p1["perm_problem"] == 1
# 但不能把 backup / grant 授予他人
c_grant.post("/admin/set_perms", {"uid": str(vid), "p_problem": "1",
                                  "p_backup": "1", "p_grant": "1"})
_p2 = dbq("SELECT perm_backup,perm_grant FROM users WHERE uid=?", (vid,))[0]
no_second_grant = _p2["perm_backup"] == 0 and _p2["perm_grant"] == 0
# 也不能给自己加
c_grant.post("/admin/set_perms", {"uid": str(gid), "p_grant": "1", "p_backup": "1"})
_p3 = dbq("SELECT perm_backup FROM users WHERE uid=?", (gid,))[0]
no_self_grant = _p3["perm_backup"] == 0
# 超管可以授予，且 grant 持有者不能把它撤销
admin.post("/admin/set_perms", {"uid": str(gid), "p_backup": "1"})
c_grant.post("/admin/set_perms", {"uid": str(gid), "p_grant": "1"})    # 试图撤掉 backup
_p4 = dbq("SELECT perm_backup FROM users WHERE uid=?", (gid,))[0]
super_grants = _p4["perm_backup"] == 1
# 有 backup 的人能用快照，但仍然打不开数据导入
_st_snap, _b_snap, _ = c_grant.get("/manage?tab=snapshot")
snap_ok = _st_snap == 200 and 'action="/admin/snapshot"' in _b_snap
_st_st2, _b_st2, _ = c_grant.get("/admin/snapshot_status")
status_ok = _st_st2 == 200
_st_imp, _b_imp, _ = c_grant.get("/manage?tab=import")
import_blocked = _st_imp == 200 and 'action="/admin/import_data"' not in _b_imp
record("V46", "backup/grant perms are delegable by super admin but never re-delegable",
       no_grant_denied and _granted and can_grant_normal and no_second_grant
       and no_self_grant and super_grants and snap_ok and status_ok and import_blocked,
       {"no_grant_denied": no_grant_denied, "granted": _granted,
        "can_grant_normal": can_grant_normal, "no_second_grant": no_second_grant,
        "no_self_grant": no_self_grant, "super_grants": super_grants,
        "snapshot_ui": snap_ok, "status": status_ok, "import_blocked": import_blocked})

# ===================== V47 上传体积：数据文件 1GB / 数据导入不限 =====================
_GB = 1024 ** 3


def _begin_upload(total, kind="data"):
    """只做 /upload/begin（不真传），拿到 token 立刻 abort，不留临时文件。"""
    st, body, _ = admin.post("/upload/begin", {"total": str(total), "kind": kind})
    try:
        j = json.loads(body)
    except Exception:
        j = {}
    if j.get("token"):
        admin.post("/upload/abort?token=" + urllib.parse.quote(j["token"]), {})
    return st, j


_st_g1, _j_g1 = _begin_upload(_GB)                    # 正好 1GB：允许
_st_g2, _j_g2 = _begin_upload(_GB + 1)                # 多 1 字节：拒绝
_st_imp, _j_imp = _begin_upload(50 * _GB, kind="import")   # 导入包：不限
_size_consts = (core_root.CASE_MAX_FILE == _GB and core_root.CASE_MAX_TOTAL == 0
                and core_root.ATTACH_MAX_BYTES == _GB and core_root.ATTACH_MAX_TOTAL == 0
                and core_root.IMPORT_MAX_UNZIP == 0)
record("V47", "upload limits: data files 1GB, data-import package unlimited",
       bool(_j_g1.get("ok")) and not _j_g2.get("ok") and bool(_j_imp.get("ok")) and _size_consts,
       {"begin_1gb": bool(_j_g1.get("ok")), "begin_1gb_plus_1": bool(_j_g2.get("ok")),
        "begin_import_50gb": bool(_j_imp.get("ok")),
        "msg_over": _j_g2.get("msg", ""), "consts_ok": _size_consts})

# ===================== V48 评测结果：洛谷式方块 + 悬浮气泡 =====================
# 旧的「每个测试点一行 <h3>」长列表会把页面拉得很长、还要往下翻；现在方块阵一眼看完，
# 用时/内存/首个差异/错误信息全塞进 hover 气泡。
sid_wa, _st_wa, _, _ = submit(u2, P, "print(0)\n")
_wrow = dbq("SELECT status, detail FROM submissions WHERE id=?", (sid_wa,))
_wa_st = _wrow[0]["status"] if _wrow else ""
try:
    _wd = json.loads(_wrow[0]["detail"]) if _wrow else {}
except Exception:
    _wd = {}
_wres = _wd.get("results") or []
_r0 = _wres[0] if _wres else {}
st_ac, body_ac, _ = u1.get("/result/%d" % sid_ac)
st_wa, body_wa, _ = u1.get("/result/%d" % sid_wa)
_ui_ok = ('class="case-grid"' in body_ac and "case-box c-AC" in body_ac
           and 'class="case-tip"' in body_ac and "ct-row" in body_ac
           and "<h3>测试点 " not in body_ac)
_wa_tip_ok = ("case-box c-WA" in body_wa and "期望" in body_wa and "实际" in body_wa
              and "答案错误" in body_wa)
_detail_ok = ("limit_ms" in _r0 and "limit_mem" in _r0 and "memory" in _r0)
_js_ok = "tip-below" in body_ac and "case-box" in body_ac      # 气泡定位脚本已随页面注入
record("V48", "result page shows Luogu-style case squares with hover tooltips (no long list)",
       st_ac == 200 and st_wa == 200 and _wa_st == "WA" and _ui_ok and _wa_tip_ok
       and _detail_ok and _js_ok,
       {"ac_http": st_ac, "wa_status": _wa_st, "squares": _ui_ok, "wa_tip": _wa_tip_ok,
        "detail_keys": sorted(_r0.keys()), "tip_js": _js_ok})

# ===================== V49 复制题面 Markdown：题目背景在最前 =====================
# 以前 statement.md 把「## 题目背景」追加在文件末尾，复制出去背景跑到最下面
# （题面页却是第一块）；老数据现在也要能按规范顺序复制。
def _md_order_ok(md):
    a, b, c = md.find("## 题目背景"), md.find("## 题目描述"), md.find("## 输入格式")
    return 0 <= a < b < c


pid_md, _st_md = create_problem(admin, "md-order-XYZ")
admin.post("/problem/%d/edit" % pid_md, {
    "title": "md-order-XYZ", "background": "BG-LINE", "description": "DESC-LINE",
    "input_desc": "IN-LINE", "output_desc": "OUT-LINE", "data_range": "RANGE-LINE",
    "difficulty": "入门", "time_limit": "1000", "memory_limit": "256", "scoring": "average"})
_st_src, md_new, _ = admin.get("/problem/%d/src" % pid_md)
# 「提示」只有建题时能写（编辑页不带这个字段），单独建一道验证它不再被丢掉
_st_h, _hbody, _hh = admin.post("/create_problem", {
    "title": "md-hint-XYZ", "description": "D", "hint": "HINT-LINE",
    "difficulty": "入门", "time_limit": "1000", "memory_limit": "256", "scoring": "average"})
pid_hint = loc_id(_hh, r"/problem/(\d+)")
_st_h2, md_hint, _ = admin.get("/problem/%d/src" % pid_hint)
_new_ok = (_md_order_ok(md_new) and "BG-LINE" in md_new and "DESC-LINE" in md_new
           and "## 提示" in md_hint and "HINT-LINE" in md_hint)
# 再模拟一份「历史格式」的题面（背景写在文件末尾），复制接口要把它重排过来
_old_md = ("# 题目描述\nOLD-DESC\n\n## 输入格式\nOLD-IN\n\n## 输出格式\nOLD-OUT\n"
           "\n## 数据范围\nOLD-RANGE\n\n## 题目背景\nOLD-BG\n")
_md_path = os.path.join(ENV, "data", "problems", str(pid_md), "statement.md")
with open(_md_path, "w", encoding="utf-8") as _f:
    _f.write(_old_md)
_st_old, md_old, _ = admin.get("/problem/%d/src" % pid_md)
_old_ok = _md_order_ok(md_old) and "OLD-BG" in md_old and "OLD-DESC" in md_old
# 老格式仍要能正确解析到各段（页面展示不受影响）
_pg_st, _pg_body, _ = admin.get("/problem/%d" % pid_md)
_pg_ok = _pg_st == 200 and "OLD-DESC" in _pg_body and "OLD-BG" in _pg_body
record("V49", "copied statement Markdown puts 题目背景 first (old files reordered too)",
       _st_src == 200 and _new_ok and _old_ok and _pg_ok,
       {"new_ok": _new_ok, "old_ok": _old_ok, "render_ok": _pg_ok,
        "new_head": md_new[:60].replace("\n", "⏎")})

summary = {"total": len(RESULTS), "pass": sum(1 for r in RESULTS if r["ok"]),           "fail": sum(1 for r in RESULTS if not r["ok"]), "results": RESULTS}
save("results.json", summary)
print("\nSUMMARY: %d/%d passed" % (summary["pass"], summary["total"]))
for r in RESULTS:
    if not r["ok"]:
        print("FAILED:", r["id"], r["name"], "|", r["detail"])
