# hywOJ 安全审计报告（全量静态 + 动态）

| 项目 | 内容 |
|---|---|
| 审计对象 | `C:\Users\ALIENWARE\Desktop\hywOJ`（commit `2f3e67d`） |
| 审计日期 | 2026-12-06 |
| 审计方式 | 全部源码逐行静态审计 + 隔离实例真实 HTTP/SQLite 动态验证 |
| 代码规模 | `oj_server.py` 6066 行、`oj_core.py` 5838 行、`oj_sandbox.py` 875 行、`toolchain/ojruns.c` 113 行，另含 `toolchain/++g_linux.cpp`、`deploy.sh`、`README.md` |
| 动态环境 | 源码 1:1 复制到 `run/audit_env`，端口 8124，空数据库；Windows 开发机 `oj_sandbox.ENABLED=False`（无 bwrap） |
| 测试套件 | `run/full_audit.py`（32 项检查）、`run/supplement_audit.py`（补充证据） |
| 结果 | **32/32 检查通过**（“通过”= 漏洞/缺陷成功复现） |
| 发现总数 | **28 项**：P0 × 2、P1 × 4、P2 × 15、P3 × 7 |
| 验证方式 | 动态复现 23 项，静态确认 5 项，另更正上一轮 1 项误报 |
| 证据目录 | `run/evidence/`（逐项 JSON/HTML/TXT，索引见第 8 节） |

---

## 1. 执行摘要

本报告是上一轮对话审计结论的**修正与实证版**。全部结论均以文件/行号 + 可复现实验 + 落盘证据为准；上一轮报告中“`init_db` 咕值初始化必失败”一项经复核为误报（见第 5 节），已删除；P0-1 的利用前提也做了精确限定。

### 1.1 最危险的三条链

1. **Hack 功能在宿主机裸跑任意代码（P0-1，已端到端复现）**
   任意参赛者（仅需普通账号）在公开的、启用 Hack 的比赛中，用自己的两份 AC 提交即可让 `perform_hack → run_on_input → subprocess.run` 在**无沙箱**状态下执行攻击者代码。实测通过 `/contest/2/hack` 读出了 `data/oj.db` 的 SQLite 文件头并写入 `static/hack_proof.txt`，随后用 HTTP 取回 `PWNED:SQLite format 3\x00`。可直接读取密码哈希、会话令牌、他人源码，或以 OJ 服务身份写文件/出网。
2. **未登录 50MB 请求体即造成内存暴涨（P0-2，已复现）**
   所有 POST 在鉴权之前按 `Content-Length` 全量读入内存（上限 512MB）。未登录向 `/login` 发送 50MB 请求体：HTTP 200，服务 RSS 从 56.9MB 涨到 177.5MB（+120.7MB），服务仍存活。并发数个请求即可打爆单进程服务。
3. **存储型 XSS 接管管理员（P1-3，已在 Node 中语义执行渲染后的内联处理器）**
   文章/比赛的删除按钮、管理面板改名按钮把用户可控文本拼进内联 `onsubmit/onclick`。`esc()` 只做 HTML 转义，浏览器在编译内联事件前会先解码实体，因此标题 `x',alert(document.domain),'y` 会真正执行。全站无 CSRF token，管理员一旦打开页面，XSS 可以其身份调用任意管理接口。

### 1.2 修复优先级建议

| 优先级 | 事项 | 预估工作量 |
|---|---|---|
| 立即（P0） | Hack 运行改走 `_sb_run(..., guard=True)`；沙箱不可用时拒绝评测（fail-closed）；请求体按路由分级限流、先鉴权后读 body | 0.5–1 天 |
| 高（P1） | `bulk_user` 权限补全；禁止工单自审/自授；内联事件去用户数据 + CSP；代码安全检查改白名单 | 1–2 天 |
| 中（P2） | 未审核题解、隐藏域三处泄漏、封榜/OI 源码、删题数据重建、重测状态机、编辑限额、会话与 Cookie、`/api/run`、重定向 | 2–4 天 |
| 低（P3） | seccomp 架构回退、死代码、采样边界、README/UI 文案、字段长度、时间校验、咕值刷新异步化 | 1–2 天 |

---

## 2. 审计范围与方法

### 2.1 静态审计

对下列文件**逐行通读**，并对权限、路由、HTML 拼接、`subprocess`、SQL 拼接、文件路径、日志与错误处理做交叉引用检索：

- `oj_server.py`：HTTP 解析、路由分发、鉴权、模板拼接、上传、管理接口、比赛/工单/专栏/讨论。
- `oj_core.py`：SQLite 数据层、用户/权限/会话、评测引擎、题目文件存储、比赛计分、Rating、咕值、Hack。
- `oj_sandbox.py`：bubblewrap 参数、rlimit、seccomp 执行器、进程树监控、内存/CPU 看门狗、异常取证。
- `toolchain/ojruns.c`：rlimit 设置与 seccomp BPF 规则。
- `toolchain/++g_linux.cpp`：`system("gcc ...")` 的路径来源（未发现用户内容注入）。
- `deploy.sh`、`start_oj.bat`、`README.md`：部署假设、依赖、文档与实现一致性。

### 2.2 动态审计环境

- 项目源码复制到 `run/audit_env/`（不含原 `data/`），在 `HYWOJ_PORT=8124` 启动独立实例；**原始 `data/oj.db` 全程未被修改**。
- 初始数据库为空：第一个注册用户 `auditadmin` 成为 uid=1 超级管理员；`audituser1`=uid2、`audituser2`=uid3。
- Windows 开发机无 bubblewrap，启动日志明确记录：

  ```
  [sandbox] backend=none-windows enabled=False runner=-
  hywOJ v2 running on http://0.0.0.0:8124
  ```

  这既暴露了“沙箱缺失/部署错配”的真实风险，也用于验证 P0-1 的裸跑路径。
- 所有请求使用原生 `http.client`，携带真实 Cookie 会话；判题、Hack、管理操作均为真实 HTTP 调用。
- XSS 证据分两层：
  1. 抓取服务端渲染出的 `onsubmit/onclick` 原文；
  2. 对 HTML 实体解码后，在 Node.js 中作为函数体真实执行，捕获 `alert/confirm` 调用（`T05_xss_node_output.txt`）。

### 2.3 复现方法

```bash
# 1) 准备隔离实例（源码副本，空库）
mkdir -p run/audit_env run/evidence
cp oj_server.py oj_core.py oj_sandbox.py run/audit_env/
cp -r static toolchain run/audit_env/
rm -rf run/audit_env/data run/audit_env/run && rm -rf run/evidence/*

# 2) 启动（Windows 开发机；Linux 上有 bwrap 时行为不同，见各条适用性说明）
cd run/audit_env && HYWOJ_PORT=8124 python oj_server.py

# 3) 全量测试（另开终端，回到项目根目录）
python run/full_audit.py        # 32 项检查，输出 run/evidence/full_audit_stdout.txt
python run/supplement_audit.py  # 补充：可打印的跨用户源码读取证据 + Hack 证明文件归档
```

### 2.4 测试数据

- 题目：`P=1`（正常题）、`HP=2`（隐藏题）、`DP1=3/DP2=4`（删题测试）。
- 比赛：Hack 公开赛 #2、rule_box 泄漏 #3、封榜 #4、OI #5、分值错位 #6、普通用户 rated #7、非法时间 #8。
- 提交：基线 AC、越权读取、Hack 目标/评委、各赛制提交等，详见 `run/evidence/T01_problem_ids.json` 与各测试证据。

---

## 3. 全量测试结果矩阵

> “通过”表示脚本断言成立：即该缺陷**被成功复现**。完整输出见 `run/evidence/full_audit_stdout.txt`，结构化结果见 `run/evidence/results.json`。

| ID | 对应发现 | 实测结果（摘要） | 证据文件 |
|---|---|---|---|
| T00 | 环境准备 | 3 个账号注册成功，uid1 为超级管理员 | `T00_users.json` |
| T01 | 环境准备 | 4 道题创建成功（含 1 道隐藏题） | `T01_problem_ids.json` |
| T01b | 基线 | Python 提交判 AC | — |
| T02 | **P0-2** | 未登录 50MB body：HTTP 200，RSS +120.7MB，服务存活 | `T02_body_dos.json` |
| T03 | **P1-1** | 普通用户批量解封被封用户，HTTP 303，`is_banned` 0 | `T03_bulk_unban.json` |
| T04 | **P1-2** | 仅持 `perm_ticket` 的用户自批工单，自授 `perm_contest=1` | `T04_perm_selfgrant.json` |
| T04b | **P1-2** | 同一用户自审自己的文章，`audit_status=approved`、`audit_uid=2` | `T04b_article_selfaudit.json` |
| T05 | **P1-3** | Node 执行渲染后的比赛删除 handler：`["ALERT:127.0.0.1","CONFIRM:删除比赛《x"]` | `T05_xss_node_output.txt`、`T05_contest_xss.html` |
| T05b | **P1-3** | 文章删除 confirm 中含同样的可执行 payload | `T05b_article_xss.html` |
| T05c | **P1-3** | 管理面板改名 prompt 渲染出 `x'),alert(9),('y`（实体解码后可执行） | `T05c_rename_xss.html` |
| T06 | **P1-4** | 判题进程读取 `data/oj.db`（输出 `LEAKDB:SQLite format`） | `T06_judge_file_read.html` |
| T06b | **P1-4** | 补充证据：WA 详情包含 `DBHEX:53514c69746520666f726d6174203300\|CODE:a,b=map(int,input().` | `T06b_judge_file_read_clean.json` |
| T07 | **P0-1** | Hack 端到端：目标代码在宿主机运行，写出 `PWNED:SQLite format 3\x00`，`/static/hack_proof.txt` 可取回 | `T07_hack_rce.json`、`T07_hack_proof.bin` |
| T08 | **P2-1** | `audit_status=''` 的题解出现在公开题解页 | `T08_unaudited_solution.html` |
| T09 | **P2-2** | 公开 IOI 比赛页含隐藏题 `2 题 100 分` | `T09_rulebox.html` |
| T10 | **P2-3** | 榜单显示“封榜”，但本赛提交页仍展示封榜后 AC 与隐藏题标题 | `T10_rank_frozen.html`、`T10_submissions.html` |
| T11 | **P2-4** | OI 比赛进行中，匿名读取完整源码；结果页却显示“赛后统一公布” | `T11_oi_code.txt` |
| T12 | **P2-5** | 绑定隐藏题的讨论出现在公开 `/discuss`；隐藏题页本身 404 | `T12_discuss.html` |
| T13 | **P2-6** | 删除题 3 后：`problem_ids="4"` 但 `problem_scores="30,70"`；文章仍引用题 3 | `T13_delete_misalign.json` |
| T14 | **P2-7** | 代码目录缺失时重测，提交永久 `PENDING` | `T14_rejudge_pending.json` |
| T15 | **P2-8** | 编辑题目写入 `time_limit=999999999`、`memory_limit=999999 MiB` | `T15_edit_limits.json` |
| T16 | **P2-9** | 普通用户创建 `rated=1` 比赛 | `T16_normal_rated.json` |
| T17 | **P2-10** | Cookie 仅 `Path=/; HttpOnly`；sessions 表无过期字段；创建时间改到 2020 年仍有效 | `T17_session.json` |
| T18 | **P2-11** | 匿名 `/api/run` 执行代码并返回 `42` | `T18_api_run.json` |
| T19 | **P2-12** | 仅 `perm_contest` 的用户设置比赛域被 403 | `T19_set_domain.json` |
| T20 | **P2-13** | `back=//evil.example/x` → `Location: //evil.example/x?msg=...` | `T20_open_redirect.json` |
| T21 | **P2-14** | 新建工单后 uid1 通知数 0→0，无该工单通知 | `T21_ticket_notify.json` |
| T22 | **P2-15** | `core.is_muted()` 返回 False，管理面板仍显示“禁言至 2020-01-01”与“解除禁言”按钮 | `T22_mute_expiry.html` |
| T23 | **P3-5** | 讨论正文 200,000 字节原样入库 | `T23_long_content.json` |
| T24 | **P3-6** | 编辑比赛存入 `not-a-time` / `2099-99-99 99:99:99` | `T24_invalid_time.json` |
| T25 | **P1-4** | 安全正则：`basic_ifstream` 放行、`ifstream` 拦截、`io.FileIO` 放行、`open(` 拦截 | `T25_code_safety.json` |
| T26 | 误报复核 | `sqlite3.Cursor.connection` 合法 → 上一轮 P2-16 不成立 | `T26_cursor_connection.json` |
| T27 | 静态归档 | 91 行关键代码引用落盘 | `S01`–`S06` |

---

## 4. 漏洞详情

### P0-1 Hack 评测链在宿主机裸跑任意代码（远程代码执行）

- **等级**：P0（可导致服务器完全失守）
- **位置**：
  - `oj_core.py:4995-5018` `run_on_input`，关键行 `5007-5009` 直接 `subprocess.run`
  - `oj_core.py:5081-5151` `perform_hack`，调用点 `5133`（评委代码）、`5136`（目标代码）
  - `oj_server.py:5858-5887` `POST /contest/<cid>/hack`
- **根因**：
  - `run_on_input` 只做 `check_code_safety` 黑名单检查，然后用裸 `subprocess.run(...)` 执行；**没有经过 `_sb_run`/bubblewrap/命名空间/seccomp**，只有 `preexec_fn=_limits_preexec` 设置 rlimit。
  - 对比：普通评测的单测试点执行走 `_sb_run`（`oj_core.py:1231-1233`），编译也走 `_sb_run`（`oj_core.py:1037-1040`）。Hack 的运行阶段是唯一脱管环节。
  - 评委代码与目标代码**都会**经 `run_on_input` 执行；评委代码由攻击者自己的 AC 提交充当，因此攻击者甚至不需要控制“受害者”的代码。
- **前置条件（已精确核对）**：
  - 需要一个**公开且启用 Hack** 的比赛（Hack 功能的目标使用场景），任意注册用户可参赛并 Hack 他人提交。
  - 不能 Hack 自己的提交（`oj_core.py:5097-5098`），因此攻击者需要两个免费账号（一个提交目标/评委，一个发起 Hack）。
  - 普通用户自建的比赛会被强制设为 `hidden`（`oj_server.py:5952`），所以“自建公开 Hack 赛”需要 `perm_contest`；但线上正常运营的公开 Hack 比赛已满足攻击条件。
- **实测（T07，真实路由端到端）**：
  1. 管理员创建公开 ICPC 比赛 `#2`，`hack_enabled=1`，开放 Hack 阶段；
  2. `audituser1`（uid2）提交目标代码：仅在输入为 `31337 1` 时读取 `data/oj.db` 前 16 字节，写入 `static/hack_proof.txt`，否则正常求和 → 判 AC（sid=3）；
  3. `audituser2`（uid3）提交正常求和代码作为评委（sid=4，AC）；
  4. uid3 `POST /contest/2/hack`，`sid=3&input_data=31337 1` → HTTP 200；
  5. 证据：
     - `run/evidence/T07_hack_proof.bin` 内容：`PWNED:SQLite format 3\x00`
     - `GET /static/hack_proof.txt` → HTTP 200，返回同一内容
     - `hacks` 表记录：`verdict=fail, jury_status=AC, target_status=AC`（目标代码确实被执行；verdict 仅表示输出与评委一致）
- **补充实测（T06/T06b，普通判题在无沙箱环境）**：
  - 判题 WA 详情：`DBHEX:53514c69746520666f726d6174203300|CODE:a,b=map(int,input().`，同时证明读取了 `data/oj.db` 与另一用户 `code.py` 的前 20 字节。
- **正则绕过（T25）**：`check_code_safety`（`oj_core.py:3746-3815`）为黑名单：
  - C++ 规则 `\b(?:if|of)stream\b`（`3767`）匹配不到 `std::basic_ifstream<char>`（`_` 是单词字符，无单词边界）→ 放行；
  - Python 只禁 `open(`（`3801`），`import io; io.FileIO(...)` → 放行；
  - 单元结果：`basic_ifstream`=safe、`ifstream`=blocked、`io.FileIO`=safe、`open(`=blocked。
- **影响**：
  - 读取 `data/oj.db`：全部 `password_hash`/`salt`/`sessions` → 全站账号接管；
  - 读取他人提交源码与题目隐藏数据；
  - 写入 `static/` 挂马、修改站点文件、以服务账号发起网络连接；
  - 可进一步写入 `~/.ssh/authorized_keys`、定时任务等（取决于运行用户权限）。
- **修复**：
  1. `run_on_input` 改为 `_sb_run(run_cmd, workdir=wd, ..., guard=True, phase="run")`，与普通评测同一沙箱入口；
  2. 删除所有裸 `subprocess.run` 的评测执行路径（Hack、自测、重测）；
  3. 沙箱不可用（`ENABLED=False` 或自检失败）时**拒绝评测**，不要回退到裸跑；
  4. `check_code_safety` 改为白名单（允许的 include/模块/符号），或编译期 AST/符号表检查；
  5. 对 Hack 的输入与执行加审计日志与频率限制。

---

### P0-2 未登录大请求体导致内存耗尽（DoS）

- **等级**：P0（无需账号的拒绝服务）
- **位置**：`oj_server.py:15`（默认 512MB）、`oj_server.py:1186-1193`、`1216-1218`
- **根因**：
  - `params()` 在所有鉴权与业务校验之前，按 `Content-Length` 执行 `rfile.read(n)`，随后 `decode` + `parse_qs`；`MAX_UPLOAD_BYTES` 只限制“超过 512MB 才拒绝”，不限制 512MB 以内的内存占用。
  - `/login`、`/register` 等未登录路由天然会走到 `params()`。
- **实测（T02）**：
  - 未登录 `POST /login`，body 为 `a=` 加 50MB；
  - HTTP 200（服务尝试解析登录表单）；
  - 服务 RSS：56.9MB → 177.5MB（峰值，+120.7MB）；
  - 请求结束后服务仍可访问首页。
  - 证据：`run/evidence/T02_body_dos.json`。
- **影响**：攻击者无需账号，并发少量 100–512MB 请求即可触发 OOM/卡死；与上传接口叠加时风险更高。
- **修复**：
  1. 按路由设置 body 上限（登录/注册 64KB，普通表单 2MB，上传走独立流式处理）；
  2. 非上传路由先鉴权再读 body；
  3. 超过上限立即返回 413，并按块丢弃读取，不进入 `parse_qs`；
  4. 上传落临时文件流式解析 multipart，避免整包进内存。

---

### P1-1 `/admin/bulk_user` 的“解封”分支没有权限校验

- **等级**：P1（越权）
- **位置**：`oj_server.py:5511-5545`，`_NEED` 映射 `oj_server.py:5372`
- **根因**：`/admin/bulk_user` 在外层权限表中为 `None`；`action=delete` 自带 uid1 判断，`action=ban` 自带 `perm_user` 判断，但 `action=unban` 分支没有任何权限检查。
- **实测（T03）**：管理员封禁 uid3 后，普通用户 uid2 `POST /admin/bulk_user action=unban&uids=3` → HTTP 303，`users.is_banned` 从 1 变 0。证据：`T03_bulk_unban.json`。
- **影响**：封禁体系形同虚设；任意登录用户可解封任意账号（包括作弊者、恶意账号）。
- **修复**：`bulk_user` 各 action 统一映射到权限（`unban` 需要 `perm_user`），并在分支内部再次校验目标合法性。

---

### P1-2 权限工单可自助审批 → 任意提权

- **等级**：P1（垂直提权）
- **位置**：
  - `oj_core.py:4462-4503` `approve_perm_ticket`
  - `oj_server.py:4840-4849` `POST /ticket/<tid>/approve_perm`（仅检查 `can_manage_tickets`）
  - `oj_server.py:4822-4838` `POST /ticket/<tid>/article_audit`
- **根因**：
  - 审批时没有校验“操作者 ≠ 申请人”；
  - 没有校验工单状态（已关闭/已完成可重复审批）；
  - 没有校验审批人是否有权授予目标权限（`perm_ticket` 用户可以给自己授予任意 `PERM_TARGETS`，包括 `contest`、`problem`、`user`）；
  - 文章审核同样允许作者自审，且不要求 `perm_solution`。
- **实测（T04/T04b）**：
  - 管理员仅授予 uid2 `p_ticket=1`；
  - uid2 提交“申请 `contest` 权限”的工单并自行 `POST /ticket/<tid>/approve_perm` → `perm_contest=1`；
  - uid2 创建文章、发起审核工单并自行 `POST /ticket/<tid>/article_audit` → `audit_status=approved`、`audit_uid=2`，文章出现在公开专栏区。
  - 证据：`T04_perm_selfgrant.json`、`T04b_article_selfaudit.json`。
- **影响**：`perm_ticket` 实际等于全权限；`perm_ticket + 自审` 可绕过题解审核。与 P0-1 组合时，可先自授 `perm_contest` 创建公开 Hack 比赛，形成完整接管链。
- **修复**：
  1. 禁止 `actor.uid == ticket.uid`；
  2. 仅允许 `pending → approved` 一次，其余状态直接拒绝；
  3. 授予权限要求 `uid==1` 或操作者已拥有目标权限；
  4. 文章审核要求 `perm_solution` 且作者 ≠ 审核人；
  5. 记录审批审计日志（操作者、目标、IP、时间）。

---

### P1-3 存储型 XSS（管理员点击即执行）

- **等级**：P1（管理员会话接管）
- **位置**：
  - `oj_server.py:2009`：文章删除按钮 `onsubmit="return confirm('删除文章《{esc(a['title'])}》？')"`
  - `oj_server.py:3251`：比赛删除按钮同样式
  - `oj_server.py:3898-3905`：管理面板改名按钮 `onclick="...prompt('把 UID ... 改名为 ...：','{esc(u["username"])}')..."`
- **根因**：`esc()` 只把 `'` 等字符转成 HTML 实体；浏览器在编译内联事件处理器前会先解码实体，所以 `x',alert(...),'y` 仍会进入 JS 语法。`validate_admin_username`（`oj_core.py:568-579`）只禁止路径/Filename 危险字符，允许引号与括号，因此改名路径也可注入。
- **实测**：
  - T05：uid1 创建标题为 `x',alert(document.domain),'y` 的比赛；管理员访问 `/contest/1`，抓取渲染后的 handler：
    `return confirm('删除比赛《x',alert(document.domain),'y》？该操作不可恢复。')`
    对 handler 做 `html.unescape` 后在 Node 中执行，输出：
    `["ALERT:127.0.0.1","CONFIRM:删除比赛《x"]`
  - T05b：文章标题同样进入删除 confirm。
  - T05c：管理员把 uid3 改名为 `x'),alert(9),('y` 后，`/manage?tab=users` 的改名 prompt 中出现该 payload；浏览器解码实体后会形成 `prompt(...,'x'),alert(9),('y')`。
  - 证据：`T05_contest_handler.txt`、`T05_xss_node_output.txt`、`T05_contest_xss.html`、`T05b_article_xss.html`、`T05c_rename_xss.html`。
- **影响**：管理员/题管打开管理页即被以管理员身份执行任意操作（改权限、授予管理员、删除数据、读取敏感信息）；即使 Cookie 是 HttpOnly，也可同源 `fetch` 调用管理接口。全站无 CSRF token，进一步放大。
- **修复**：
  1. 内联事件中不拼任何用户数据：标题放 `data-*`（`esc` 足够），用 `addEventListener` 读取；
  2. 必须拼接时先 `JSON.stringify` 再做 JS 字符串转义（不要只做 HTML 转义）；
  3. 增加 CSP：禁止内联脚本（`script-src 'self'`）；
  4. 管理员改名额外禁止引号/反斜杠/换行等可执行字符。

---

### P1-4 判题执行者可读全站文件（沙箱缺失/降级 + 黑名单绕过）

- **等级**：P1（部署错配/开发环境风险；与 P0-1 叠加为完整 RCE）
- **位置**：
  - `oj_core.py:3746-3815` 代码安全黑名单（`3767` C++ `ifstream`、`3801` Python `open(`）
  - `oj_sandbox.py:36-37` `ENABLED`/`BACKEND`；`oj_sandbox.py:449` `wrap()` 在 `ENABLED=False` 时直接返回原命令
- **根因**：
  - 沙箱是否启用取决于 `IS_LINUX and BWRAP`；缺失时自动“退化为直接运行”，而不是拒绝评测（fail-open）；
  - 安全正则可被 `std::basic_ifstream<char>`、`io.FileIO` 绕过。
- **实测（T06/T06b/T25）**：
  - 无沙箱 Windows 实例中，普通提交读取 `data/oj.db` 前 16 字节与另一用户 `code.py` 前 20 字节，WA 详情：
    `DBHEX:53514c69746520666f726d6174203300|CODE:a,b=map(int,input().`
  - 正则单元：`basic_ifstream`/`io.FileIO` 放行，`ifstream`/`open(` 拦截。
- **适用性说明**：
  - Linux 且 bwrap 正常时，普通判题被限制在 `/box`，读不到宿主机文件；
  - 但 **Hack 路径在任何平台都不走沙箱**（P0-1），所以此条在 Linux 生产环境仍以 P0-1 形式成立；
  - Linux 上若 bwrap 缺失/安装失败，普通判题同样直接裸跑。
- **修复**：与 P0-1 同源——fail-closed + 白名单 + 启动自检（`/admin/sandbox_test` 失败拒绝启动或拒绝评测）。

---

### P2-1 未审核题解公开可见

- **等级**：P2（内容审核绕过）
- **位置**：`oj_core.py:4026-4041`（`list_solutions` 条件 `audit_status='approved' OR IS NULL OR ''`），`oj_server.py:3354-3393`（题解页渲染）
- **根因**：新文章 `audit_status=''`（`oj_core.py:3917-3935`）；编辑文章又重置为 `''`（`oj_core.py:3948-3950`）；题解列表把 `''` 当作已通过。启动迁移还会把空状态题解批量改为 `approved`（`oj_core.py:425-426`）。
- **实测（T08）**：uid2 创建题解（`audit_status=''`），匿名访问 `/problem/1/solutions` 即可看到标题与正文。证据：`T08_unaudited_solution.html`。
- **影响**：作者可发布任意内容（含广告、错误题解、恶意链接）而完全绕过审核；被驳回后编辑一次即可重新公开。
- **修复**：新题解默认 `pending`；题解页仅展示 `approved`；驳回状态只有作者本人可见；迁移逻辑改为一次性标记，不持续放行空状态。

---

### P2-2 比赛页 `rule_box` 泄漏隐藏题号与分值

- **等级**：P2（隐藏域信息泄漏）
- **位置**：`oj_server.py:1399-1404`（`rule_box`），调用点 `3223`、`3273`
- **根因**：对非 ICPC 赛制生成 `"满分：" + ", ".join(f"{pid} 题 {full} 分" ...)`，未过滤隐藏题。
- **实测（T09）**：公开 IOI 比赛只添加了隐藏题 `#2`，匿名访问比赛页即出现 `2 题 100 分`。证据：`T09_rulebox.html`。
- **影响**：暴露隐藏题数量、题号与分值，可推断题目布局/难度分布；与 P2-3 结合可进一步关联隐藏题提交。
- **修复**：按 `can_see_row` 过滤隐藏题；对 IOI/ICPC 使用字母编号且不展示隐藏题分值；非管理视角只显示可见题的统计。

---

### P2-3 封榜绕过 + 隐藏题标题泄漏

- **等级**：P2（比赛公平性/信息泄漏）
- **位置**：`oj_server.py:3206-3231` `/contest/<cid>/submissions`
- **根因**：该页直接查询 `submissions WHERE contest_id=?`，既不看 `freeze_time`，也不过滤题目可见性；而榜单页 `contest_board_mode` 会进入 `frozen`。
- **实测（T10）**：公开 ICPC 比赛封榜后，匿名访问 `/contest/4?tab=rank` 显示“封榜”，但 `/contest/4/submissions` 显示封榜后的 AC 与隐藏题标题 `hidden-problem-XYZ`。证据：`T10_rank_frozen.html`、`T10_submissions.html`。
- **影响**：封榜机制失效，参赛者可实时看到他人过题情况；隐藏题标题泄漏。
- **修复**：与榜单共享封榜/可见性逻辑：封榜后隐藏封榜时刻之后的提交状态（管理员除外）；按 `can_see_row` 过滤题目。

---

### P2-4 OI 比赛期间匿名可读源码

- **等级**：P2（比赛公平性/源码泄漏）
- **位置**：`oj_server.py:3459-3467` `/result/<sid>/code`
- **根因**：仅校验 `visible(user, "problem", s["problem_id"])`，没有检查比赛阶段/分数可见性；结果页则会隐藏 OI 详情。
- **实测（T11）**：公开 OI 比赛进行中，匿名 `GET /result/<sid>/code` 返回 HTTP 200 与完整源码；`GET /result/<sid>` 显示“赛后统一公布”。证据：`T11_oi_code.txt`。
- **影响**：OI/IOI 严格赛制下可直接抄袭他人代码；与“比赛期间禁止题解”的保护目标相悖。
- **修复**：`/result/<sid>/code` 在比赛进行中且赛制为 OI/IOI 严格时，仅允许本人与管理员；封榜场景同理。

---

### P2-5 隐藏域讨论泄漏

- **等级**：P2（隐藏域信息泄漏）
- **位置**：`oj_server.py:1668-1695` `/discuss`；`oj_core.py:3819-3837` `create_post`；`oj_core.py:3840-3852` `list_posts`
- **根因**：讨论列表不关联题目域做可见性过滤；发帖时也不校验题目存在/可见。
- **实测（T12）**：uid2 在隐藏题 `#2` 下发帖，匿名 `/discuss` 出现标题；隐藏题页面本身 404。证据：`T12_discuss.html`。
- **影响**：隐藏题的存在、题号与讨论内容泄漏；可被用于对隐藏题进行社会工程或剧透。
- **修复**：列表查询 JOIN problems 并按 `can_see_row` 过滤；发帖时校验题目存在且可见。

---

### P2-6 删题后比赛分值错位与悬空引用

- **等级**：P2（数据完整性）
- **位置**：`oj_core.py:2721-2751` `delete_problem`；`oj_core.py:4608-4621` `contest_scores_map`（按位置对齐）；`oj_core.py:480-502` `align_sequences`（启动时下调 AUTOINCREMENT）
- **根因**：
  - 删除题目只更新 `contests.problem_ids`，不重建 `problem_scores`；
  - `problem_scores` 是“按题号顺序”的位置化字符串，删题后整体错位；
  - 文章/工单/讨论/题单中的 `problem_id` 未级联处理；
  - `align_sequences` 会把 `sqlite_sequence` 下调到当前最大 ID，删除最大 ID 后重启可能复用编号，旧引用会指向新对象。
- **实测（T13）**：
  - 比赛赛题 `"3,4"`、分值 `"30,70"`；
  - 删除题 3 后：`problem_ids="4"`，`problem_scores="30,70"` → 题 4 从 70 分错变为 30 分；
  - 题解文章仍保留 `problem_id=3`（悬空引用）。
  - 证据：`T13_delete_misalign.json`。
- **影响**：比赛计分错误、Rating 结算异常；页面出现指向已删题的死链；ID 复用可能造成历史数据串号。
- **修复**：删题时在同一事务内重建 `problem_scores`、清理/置空关联引用；不要在启动时下调 `sqlite_sequence`（或采用不复用的稳定 ID）。

---

### P2-7 重测失败后提交永久 `PENDING`

- **等级**：P2（状态机缺陷）
- **位置**：`oj_core.py:3256-3280` `rejudge_one`（`3263` 先置 PENDING，`3264-3269` 才校验代码/题目）
- **根因**：先 `mark_submissions_pending([sid])`，再检查源码与题目；任一失败直接 `return False`，不恢复原状态。
- **实测（T14）**：删除某 AC 提交的代码目录后调用 `/admin/rejudge_one`，数据库状态变为 `PENDING` 且不再变化。证据：`T14_rejudge_pending.json`。
- **影响**：用户看到永久“评测中”；统计、榜单与重测任务均被污染。
- **修复**：先校验源码/题目/数据，确认可测后再置 PENDING；失败时保留原状态并返回原因；为 PENDING 增加超时回收。

---

### P2-8 编辑题目/测试数据绕过时限与内存限额

- **等级**：P2（资源滥用）
- **位置**：`oj_server.py:5107-5108`（题目编辑）、`oj_server.py:5128-5154`（单测试点编辑）；创建路径的限制在 `5271-5275`（≤60s、≤1GiB，仅普通用户）
- **根因**：创建路径有校验，编辑路径完全没有；单测试点编辑同样直接写入。
- **实测（T15）**：普通用户把自己题目的 `time_limit` 改为 `999999999` ms、`memory_limit` 改为 `999999` MiB，数据库原样保存（`1048574951424` 字节）。证据：`T15_edit_limits.json`。
- **影响**：恶意题主可让评测长时间占用 CPU/内存，拖垮评测队列；与并行评测叠加影响更大。
- **修复**：抽公共校验函数，创建/编辑/测试点/zip 导入全部复用；对非 `perm_problem` 强制 60s/1GiB。

---

### P2-9 普通用户可创建 `rated`（计入 Rating）比赛

- **等级**：P2（竞赛完整性/权限边界）
- **位置**：`oj_core.py:4678-4711` `parse_contest_form`（`4710` 读取 `rated`）；`oj_server.py:5941-5969` `create_contest`
- **根因**：`rated`、`hack_enabled` 等赛制字段对所有创建者开放；普通用户域被强制 `hidden`，但 `rated=1` 仍会入库，结算逻辑仍可能处理。
- **实测（T16）**：uid2 创建比赛 `rated=1`，数据库记录 `owner_uid=2, domain=hidden, rated=1`。证据：`T16_normal_rated.json`。
- **影响**：Rating 体系可被普通用户自建比赛影响；与 P0-1 的 Hack 字段配合扩大攻击面。
- **修复**：`rated`、`hack_enabled`、封榜等竞赛关键字段仅 `perm_contest` 可写；普通用户只能创建练习赛/隐藏赛。

---

### P2-10 会话永不过期 + Cookie 缺少安全属性 + 无 CSRF 防护

- **等级**：P2（会话安全）
- **位置**：`oj_core.py:210-214`（sessions 只有 token/uid/created_at）、`oj_core.py:638-647`（`get_session` 不检查时间）；`oj_server.py:4687/4947/4956`（`Set-Cookie` 仅 `Path=/; HttpOnly`）
- **根因**：
  - 会话无 TTL/绝对过期/空闲过期，服务端也不轮换；
  - Cookie 无 `SameSite`、无 `Secure`；
  - 全站状态变更 POST 无 CSRF token，完全依赖 Cookie。
- **实测（T17）**：
  - 登录响应：`oj_token=...; Path=/; HttpOnly`；
  - `PRAGMA table_info(sessions)`：`token, uid, created_at`；
  - 把该会话的 `created_at` 改到 `2020-01-01` 后仍可登录（首页 HTTP 200，仍显示用户名）。
  - 证据：`T17_session.json`。
- **影响**：Cookie 一旦泄漏（XSS、日志、备份、共享设备）可永久使用；无 SameSite/CSRF 使跨站请求伪造管理操作更容易。
- **修复**：会话增加过期与轮换（登录/改密/提权时重新签发）；Cookie 加 `SameSite=Lax/Strict`、HTTPS 下加 `Secure`；所有状态变更 POST 加 CSRF token 或校验 `Origin/Referer`。

---

### P2-11 `/api/run` 匿名可用 + 公网模式仅信任请求头

- **等级**：P2（资源滥用/防护绕过）
- **位置**：`oj_server.py:4958-5001`；`oj_server.py:1286-1288` `is_public()`
- **根因**：
  - 非公网模式下 `/api/run` 允许未登录用户编译/运行代码，无速率限制；
  - 公网模式判断为 `PUBLIC_MODE and header X-Hywoj-Public == "1"`；**不带头**时 `is_public()` 为 False，反而绕过“公网需登录”的限制（只要请求能直达 OJ 端口）。
- **实测（T18）**：匿名 `POST /api/run` 执行 `print(6*7)`，返回 `42`。证据：`T18_api_run.json`。
- **影响**：免费算力/编译资源滥用；公网部署若 OJ 端口可直达（或反代未强制覆写头），匿名执行限制失效。
- **修复**：`/api/run` 一律要求登录并按用户/IP 限速；公网模式改为“白名单来源 + 强制登录”，不要只信任客户端可伪造的头；部署层仅监听回环并强制由反代覆写。

---

### P2-12 `set_domain` 权限判断写死为 `problem`

- **等级**：P2（功能/权限缺陷）
- **位置**：`oj_server.py:5380-5384`、`5391-5394`
- **根因**：外层 `kind_guess = "problem" if path == "/admin/set_domain" else None`，先要求 `perm_problem`；内层才按 `kind` 判断。
- **实测（T19）**：仅持 `perm_contest` 的用户对比赛执行 `set_domain` → HTTP 403。证据：`T19_set_domain.json`。
- **影响**：拥有比赛管理权限的用户无法设置比赛域（应为 200/303）；权限模型表现不一致。
- **修复**：外层跳过 `set_domain`，统一在内层按 `kind` 校验；或先解析 `kind` 再检查对应权限。

---

### P2-13 开放重定向（`back` 参数）

- **等级**：P2（钓鱼/信任滥用）
- **位置**：`oj_server.py:4619-4624`、`5567-5575`、`5579-5587`、`5607-5629`
- **根因**：仅校验 `back.startswith("/")`，接受协议相对 URL `//evil.example/...`。
- **实测（T20）**：uid2 删除题单时传 `back=//evil.example/x`，响应 `Location: //evil.example/x?msg=...`。证据：`T20_open_redirect.json`。
- **影响**：站内链接可把用户引导到外部钓鱼站，且跳转来自可信域名。
- **修复**：要求 `startswith("/") and not startswith("//")`；解析后确认 host 为空且路径为单斜杠开头；必要时使用白名单前缀。

---

### P2-14 新工单不通知超级管理员（uid1）

- **等级**：P2（运维/管理缺陷）
- **位置**：`oj_core.py:4369-4377`
- **根因**：通知接收人查询为 `SELECT uid FROM users WHERE perm_ticket=1 ...`；uid1 的 `perm_ticket` 列默认 0（其权限由 `has_perm` 对 `is_admin/uid==1` 特判），因此不会收到通知。
- **实测（T21）**：uid1 通知数在新建工单前后均为 0，且不存在指向该工单的通知。证据：`T21_ticket_notify.json`。
- **影响**：超级管理员漏看工单，处理延迟；若站点只有 uid1 管理，等于无通知。
- **修复**：接收人查询改为 `perm_ticket=1 OR uid=1 OR is_admin=1`，或统一走 `has_perm` 逻辑生成收件人集合。

---

### P2-15 禁言到期状态在管理面板不一致

- **等级**：P2（状态一致性/管理误判）
- **位置**：`oj_server.py:3829-3835`（`muted = bool(u["is_muted"])`、显示 `mute_until`）、`3858-3861`（显示解除禁言）；`oj_core.py:3458-3465`（`is_muted()` 到期自动失效）
- **根因**：业务逻辑用 `core.is_muted()`（会判断 `mute_until`），管理面板直接用原始列 `is_muted`。
- **实测（T22）**：把 uid3 的 `is_muted=1`、`mute_until=2020-01-01`（已过期）后：
  - `core.is_muted()` 返回 `False`；
  - `/manage?tab=users` 仍显示“禁言至 2020-01-01 00:00:00”和“解除禁言”按钮。
  - 证据：`T22_mute_expiry.html`。
- **影响**：管理员误以为用户仍被禁言（或反之），工单/处罚状态判断不一致；与咕值扣分恢复逻辑叠加时表现混乱。
- **修复**：UI 使用 `core.is_muted(dict(u))`；到期时清理 `is_muted/mute_until` 或统一由计算字段驱动。

---

### P3-1 seccomp 架构回退与 x32 缺口

- **等级**：P3（纵深防御）
- **位置**：`toolchain/ojruns.c:86-95`
- **静态事实**：BPF 先比较 `AUDIT_ARCH_X86_64`，不匹配则直接 `SECCOMP_RET_ALLOW`；拦截列表只覆盖 `__NR_clone/fork/vfork/clone3`。x32 ABI（带 `__X32_SYSCALL_BIT`）未单独检查。
- **影响**：非 x86_64 部署或 x32 调用可能绕过“禁止 fork/clone”的过滤器；依赖 PID namespace/bwrap 兜底。
- **修复**：未知架构直接拒绝（`SECCOMP_RET_KILL`）而非放行；使用 libseccomp 并覆盖 x32；对 `clone` 参数做进一步限制。
- **证据**：`S05_ojruns_citations.txt`。

---

### P3-2 残留进程检测基本是死代码

- **等级**：P3（检测可靠性）
- **位置**：`oj_sandbox.py:685`、`699`（先 `proc.wait`），`717`（之后再读 `_tree(proc.pid)`），`761-764`（记录 leftover）
- **静态事实**：正常情况下父进程已退出，其 `/proc/<pid>` 不再存在，`_tree` 返回空；仅在 `wait` 超时失败等异常路径可能偶尔生效。真正的清理依赖 PID namespace 与 `session_end`（`oj_sandbox.py:778+`）。
- **影响**：`leftover` 异常日志几乎不会触发，降低取证可信度。
- **修复**：在等待前/杀进程后立即读取进程树；或依赖 cgroup/PID namespace 的残留检查；删除无效分支。

---

### P3-3 MLE/OLE 采样边界

- **等级**：P3（判定边界）
- **位置**：`oj_sandbox.py:471`（`MEM_INTERVAL=0.015`）、`509`（采样循环）、`73`（`OUTPUT_CAP=128MB`）
- **静态事实**：内存超限依赖 15ms 一次的 `VmHWM` 采样；极短峰值可能漏采。`RLIMIT_AS` 只是兜底，程序可能先拿到 `bad_alloc`/`SIGSEGV`，被判 RE 而非 MLE。stdout 超过 128MB 判 OLE 并截断。
- **影响**：个别内存炸弹可能被误判为 RE；超大输出处理依赖截断逻辑。
- **修复**：使用 cgroup v2 `memory.events/memory.peak` 或更细粒度采样；将 `RLIMIT_AS` 与看门狗阈值解耦；补充 MLE 边界测试。

---

### P3-4 README 与实现不一致

- **等级**：P3（文档）
- **位置/证据**：
  - `README.md:48-51`：默认上传上限 256MB、超过 8MB 切成 8MB 分片；
  - `oj_server.py:15`：默认 `MAX_UPLOAD_MB=512`；
  - `oj_server.py:20`、`:828`：`CHUNK_SIZE = 4 * 1024 * 1024`（4MB）；
  - `oj_server.py:2977`、`:3740`：页面文案仍写“超过 8 MB 会自动分片”。
  - 证据：`S01_readme_mismatch.txt`、`S02_server_citations.txt`。
- **影响**：运维按 README 配置 nginx `client_max_body_size` 或调参时可能与实际行为不符；用户对分片阈值理解错误。
- **修复**：统一文档与 UI 文案；把分片阈值做成单一常量并同时用于前端/后端/文档。

---

### P3-5 讨论等文本字段无长度上限

- **等级**：P3（存储/渲染滥用）
- **位置**：`oj_core.py:3819-3837` `create_post`（无长度校验）；文章/工单同类代码
- **实测（T23）**：uid2 发布 200,000 字节的讨论正文，HTTP 303，数据库 `length(content)=200000`。证据：`T23_long_content.json`。
- **影响**：可堆大内容拖慢列表/搜索/备份；与 P0-2 叠加可放大内存压力。
- **修复**：为标题/正文/回复设置合理上限（如标题 200、正文 100KB），超限拒绝并提示。

---

### P3-6 比赛编辑不校验时间格式

- **等级**：P3（数据健壮性）
- **位置**：`oj_server.py:5679-5682`（编辑时直接取 `start_time/end_time`）、`oj_core.py:2389-2405`（`update_contest` 原样写库）；创建路径使用 `normalize_contest_time`（`oj_server.py:5960-5961`）
- **实测（T24）**：编辑比赛写入 `start_time="not-a-time"`、`end_time="2099-99-99 99:99:99"`，数据库原样保存；`contest_phase`（`oj_core.py:4714-4723`）按字符串比较，会产生“未开始/已结束”的异常判断。证据：`T24_invalid_time.json`。
- **影响**：比赛阶段、封榜、Rating 结算可能进入不一致状态；页面显示异常。
- **修复**：创建与编辑共用时间规范化/校验函数；非法输入直接 400。

---

### P3-7 咕值榜请求线程内同步全量重算

- **等级**：P3（性能）
- **位置**：`oj_core.py:5507-5521` `refresh_all_guzhi`；`oj_server.py:2267` 请求内调用
- **静态事实**：首次/过期后遍历全部用户逐个 `calc_guzhi`，在请求线程内同步执行；用户量大时首屏可能超时。
- **影响**：咕值榜首屏卡顿，严重时触发反代超时；重算期间数据库写入压力上升。
- **修复**：改为后台任务/定时任务，页面只读缓存；分页增量刷新。

---

## 5. 误报与口径更正

### 5.1 误报：`init_db` 咕值初始化“必抛 AttributeError”

- 上一轮记录：`oj_core.py` 启动时 `calc_guzhi(_r[0], conn=c.connection, ...)`，认为 `sqlite3.Connection` 没有 `.connection` 属性，异常被 `except` 吞掉。
- **复核结论：误报。** 这里的 `c` 是 `sqlite3.Cursor`，而 `Cursor.connection` 是 Python 官方文档属性，指向所属连接。实测（T26）：

  ```python
  >>> import sqlite3
  >>> c = sqlite3.connect(':memory:')
  >>> cur = c.cursor()
  >>> cur.connection is c
  True
  ```

- 因此该项从漏洞清单中删除；证据：`T26_cursor_connection.json`。

### 5.2 P0-1 利用前提的精确化

上一轮表述为“任意注册用户可创建比赛并开启 Hack”。实测核对后修正为：

- 任意注册用户可创建比赛，但**普通用户创建的比赛域被强制为 `hidden`**（`oj_server.py:5952`），其他账号无法访问；
- Hack 执行本身只要求“登录 + 能看到该比赛”；
- 因此实际攻击条件是：**站内存在公开的、启用 Hack 的比赛**（Hack 功能的正常使用方式），或攻击者已拥有 `perm_contest`；
- 攻击者需要两个免费账号（不能 Hack 自己的提交），不需要任何管理权限。

这不降低 P0 定级：只要站点使用公开 Hack 赛（该功能的设计目的），任意参赛者即可触发宿主机代码执行。

---

## 6. 未动态验证项与限制

以下结论为静态确认（已给出文件/行号与证据文件），未在真实 Linux + bwrap 环境执行：

| 项 | 原因 |
|---|---|
| P3-1 seccomp 架构/x32 | 需要 Linux 内核与 `ojruns` 二进制；当前为 Windows 开发机 |
| P3-2 残留进程检测 | 需要 bwrap/PID namespace 生命周期 |
| P3-3 MLE/OLE 采样边界 | 需要 Linux `/proc` 与内存压力场景 |
| P3-7 咕值全量重算性能 | 需要大用户量数据 |
| Linux 下 bwrap 判题隔离效果 | 未在 Linux VM 实测；按代码与 bwrap 参数静态判断 `/box` 外不可见 |

其他限制：

- 本机 MSYS2 g++ 对 `std::ifstream` 系列程序存在环境性崩溃（普通程序也崩溃），因此 C++ 文件读取只做了**正则层单元验证**，实际跨用户读取用 Python `io.FileIO` 动态完成；
- 未做 Markdown 渲染器的完整 sanitizer 审计（本轮 XSS 结论来自已定位的内联事件 sink，已实证）；
- 未做全站压力测试（仅验证 50MB 单请求的内存增长）；未对原始 `data/oj.db` 做任何破坏性测试。

---

## 7. 修复方案与路线图

### 7.1 立即（P0，建议当天）

1. `oj_core.py`: `run_on_input` 全部改走 `_sb_run(..., guard=True)`；`perform_hack` 不得直接调用 `subprocess`。
2. `oj_sandbox.py`: `ENABLED=False` 时让 `judge`/`_sb_run` 返回“沙箱不可用，拒绝评测”，禁止裸跑；启动时自检失败拒绝服务或至少拒绝评测。
3. `oj_server.py`: 请求体分级上限；登录/注册 64KB；上传独立流式；先鉴权后读 body；超限 413。
4. 对 Hack 路由增加登录、频率限制与审计日志。

### 7.2 高（P1，1–2 天）

1. `bulk_user` 全分支权限校验。
2. 工单审批：禁止自审、状态机、授予权限校验、审计日志；文章审核要求 `perm_solution`。
3. XSS：内联事件去用户数据（`data-*` + `addEventListener`）；CSP；改名/标题字符策略。
4. 代码安全：白名单或 AST；移除可绕过的黑名单规则。
5. 沙箱：启动自检 `sandbox_test` 作为评测前置条件。

### 7.3 中（P2，2–4 天）

1. 题解审核状态与展示规则；迁移只做一次。
2. 隐藏域统一过滤：比赛页、提交页、讨论页、源码接口。
3. 封榜与 OI 源码访问控制。
4. 删题事务：重建分值、清理引用、停止下调 `sqlite_sequence`。
5. 重测状态机：先校验后置 PENDING。
6. 编辑题目/测试点的限额校验。
7. `rated/hack` 字段仅 `perm_contest`。
8. 会话过期、Cookie 安全属性、CSRF token。
9. `/api/run` 登录 + 限速；公网模式不信任客户端头。
10. `set_domain` 权限判断、开放重定向、工单通知收件人、禁言状态一致性。

### 7.4 低（P3，1–2 天）

seccomp 架构处理、残留检测、MLE/OLE 边界、README/UI 文案、字段长度、比赛时间校验、咕值异步刷新。

---

## 8. 证据索引与残留说明

### 8.1 证据文件

| 文件 | 内容 |
|---|---|
| `run/evidence/full_audit_stdout.txt` | 全量测试完整控制台输出（32/32） |
| `run/evidence/results.json` | 结构化测试结果 |
| `run/evidence/T00_users.json` | 测试账号与权限初始状态 |
| `run/evidence/T02_body_dos.json` | 50MB 未登录请求与 RSS 测量 |
| `run/evidence/T03_bulk_unban.json` | 越权解封 |
| `run/evidence/T04_perm_selfgrant.json`、`T04b_article_selfaudit.json` | 工单自助提权/自审 |
| `run/evidence/T05_contest_xss.html`、`T05_contest_handler.txt`、`T05_xss_run.js`、`T05_xss_node_output.txt`、`T05b_article_xss.html`、`T05c_rename_xss.html` | 存储型 XSS 三层证据 |
| `run/evidence/T06_judge_file_read.html`、`T06b_judge_file_read_clean.json` | 判题读取 DB/他人源码 |
| `run/evidence/T07_hack_rce.json`、`T07_hack_proof.bin` | Hack 端到端 RCE 与证明文件 |
| `run/evidence/T08`–`T22` | 各 P2 复现证据（见第 3 节矩阵） |
| `run/evidence/T23_long_content.json`、`T24_invalid_time.json` | P3 动态证据 |
| `run/evidence/T25_code_safety.json` | 安全正则绕过单元证据 |
| `run/evidence/T26_cursor_connection.json` | 误报复核 |
| `run/evidence/S01`–`S06` | 静态代码引用（README、server、core、sandbox、ojruns） |
| `run/full_audit.py`、`run/supplement_audit.py` | 可复现测试脚本 |

### 8.2 环境残留

- 审计服务已停止（端口 8124 已释放）；原始 `data/oj.db` 未被修改。
- 测试数据仅存在于 `run/audit_env/data/oj.db`（`auditadmin`/`audituser1`/`audituser2` 及测试题目/比赛/提交），**不要将该数据库用于生产**。
- `run/audit_env/` 是源码副本；`run/evidence/` 是本次证据；如不需要可整体删除。
- 复跑全量测试前需清空：`rm -rf run/audit_env/data run/audit_env/run run/evidence/*`，然后重新启动实例。
- 早前 browser-use 的浏览器标签仍被原生 `confirm` 对话框卡住，需要手动关闭该标签。

---

## 附录 A：关键复现请求示例

```http
# P0-2：未登录 50MB body
POST /login HTTP/1.1
Content-Type: application/x-www-form-urlencoded
Content-Length: 52428803

a=bbbb...（50MB）

# P1-1：普通用户批量解封
POST /admin/bulk_user HTTP/1.1
Cookie: oj_token=<normal-user>
Content-Type: application/x-www-form-urlencoded

action=unban&uids=3

# P0-1：Hack 触发（目标 sid=3，输入为攻击者构造）
POST /contest/2/hack HTTP/1.1
Cookie: oj_token=<hacker>
Content-Type: application/x-www-form-urlencoded

sid=3&input_data=31337+1

# P2-4：OI 赛时匿名读源码
GET /result/8/code HTTP/1.1
（无 Cookie）

# P2-13：开放重定向
POST /list/1/delete HTTP/1.1
Content-Type: application/x-www-form-urlencoded

back=//evil.example/x
```

## 附录 B：关键代码引用速查

| 主题 | 位置 |
|---|---|
| Hack 裸跑 | `oj_core.py:4995-5018`（`5007`）、`5081-5151`（`5133/5136`） |
| 普通评测沙箱 | `oj_core.py:1231-1233`（运行）、`1037-1040`（编译） |
| 代码安全黑名单 | `oj_core.py:3746-3815` |
| 请求体读取 | `oj_server.py:1186-1193`、`1216-1218` |
| 批量解封 | `oj_server.py:5511-5545` |
| 工单审批 | `oj_core.py:4462-4503`；`oj_server.py:4822-4849` |
| XSS sink | `oj_server.py:2009`、`3251`、`3898-3905` |
| 未审核题解 | `oj_core.py:4026-4041`；`oj_server.py:3354-3393` |
| `rule_box` | `oj_server.py:1399-1404` |
| 封榜绕过 | `oj_server.py:3206-3231` |
| OI 源码 | `oj_server.py:3459-3467` |
| 讨论泄漏 | `oj_server.py:1668-1695`；`oj_core.py:3819-3852` |
| 删题错位 | `oj_core.py:2721-2751`、`4608-4621`、`480-502` |
| 重测 PENDING | `oj_core.py:3256-3280` |
| 编辑限额 | `oj_server.py:5107-5108`、`5128-5154`、`5271-5275` |
| 会话/Cookie | `oj_core.py:210-214`、`638-647`；`oj_server.py:4687/4947/4956` |
| `/api/run` | `oj_server.py:4958-5001`、`1286-1288` |
| seccomp | `toolchain/ojruns.c:86-95` |
| 残留检测 | `oj_sandbox.py:685/699/717/761` |
| 沙箱开关 | `oj_sandbox.py:36-37`、`449` |
| 咕值刷新 | `oj_core.py:5507-5521`；`oj_server.py:2267` |

---

*报告结束。全部动态结论均可在 `run/audit_env` + `run/evidence` 中复现；如需，我可以按第 7 节优先级直接开始修复。*
