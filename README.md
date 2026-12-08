# hywOJ

一个自制的在线评测系统（Online Judge），纯 Python 标准库实现，零第三方依赖。  
包含题库、比赛（7 种赛制）、Rating、讨论区、专栏题解、工单、私信与拉黑、通知、管理面板等功能，  
并在 Linux 上把每一次评测都关进 **bubblewrap 沙箱**运行。

> 本仓库是**纯净版**：不含任何用户、题目、比赛等数据，数据库在首次启动时自动创建。  
> 第一个注册的账号即获得 `uid=1`，自动成为**超级管理员**。



---

## 功能一览

| 模块     | 说明                                                                           |
| ------ | ---------------------------------------------------------------------------- |
| 题库     | 题目文件化存储（`data/problems/<id>/`），支持标签库（标签内可含单个空格）、难度八档、公开/隐藏域（作者与题管同样可见）、题目背景、多组样例（题面左右并排）、创建后上传 zip 覆盖测试数据、**题目附件**（PDF/大样例包/图片，每题 20 个、单个 1 GB、总量不限，随题面展示并可下载，自动分片上传） |
| 评测     | C++14 / Python 3 / ++C(cqq)；按测试点并行（核数一半）、每点独立容器；重测优先级低于选手评测，只在有重测任务时额外多开 1 个核；AC/WA/TLE/**MLE**/OLE/CE/RE，CE 返回编译器报错、RE 返回信号诊断 |
| 沙箱     | 编译与运行都在 bubblewrap 容器内：独立 namespace、无网络、无特权、只读系统盘；内存看门狗（VmHWM 采样）判 MLE |
| 比赛     | IOI / OI / ICPC / 洛谷 / AtCoder / Codeforces / IOI 严格 共 7 种赛制，实时榜单、封榜、Hack、VP |
| Rating | 赛后自动按 Elo 结算，无需人工审批 |
| 半屏 IDE | 左侧完整题面（含数据范围与样例）+ 右侧编辑器，括号自动配对，可快速自测 |
| 社区     | 讨论区（站务/学术/题目）、专栏（题解、游记…）、工单（可删除）、`@` 通知、禁言、处罚（棕名） |
| 私信     | 登录用户互发私信、会话列表与消息记录（仅参与双方可见、未读角标）；可拉黑/解除拉黑指定用户，被拉黑者发信在写库前拒绝（不写入、不通知、不展示，历史记录保留） |
| 友链     | 首页固定展示「如形の小站」「如形の笔记」 |
| 管理     | 细粒度权限（题目/比赛/讨论/工单&用户/题解审核/**重测**/***备份服务器数据***/***分配权限***，后两者可下放但受分配者不能二次分配）、重测队列（多任务排队、单题/单场/**全站静默**重测）、批量封禁/删除、域控制、登录 IP 与 IP 封禁（仅超管）、评测暂停/强制停止 |

## 目录结构

```
oj_server.py      HTTP 服务、路由、页面渲染
oj_core.py        数据层（SQLite + 题目文件）、评测引擎、Markdown 渲染
oj_sandbox.py     评测沙箱（bubblewrap）
static/           CodeMirror、KaTeX 等前端资源
toolchain/        ++C(cqq) 编译器源码（Linux 下由 deploy.sh 编译）
data/             运行时数据（数据库、题目、用户），已在 .gitignore 中忽略
run/              评测临时工作目录
```

## 快速开始

### Linux（推荐）

```bash
bash deploy.sh          # 安装 g++ / python3 / bubblewrap，编译 ++C，自检三种语言与沙箱
python3 oj_server.py    # 默认监听 0.0.0.0:8000，可用 HYWOJ_PORT=9000 改端口
```

题目数据 zip 默认单次上传上限 **1 GB**（`HYWOJ_MAX_UPLOAD_MB` 可调），zip 内单个文件 ≤ 1 GB、
解压后总量**不设上限**（按服务器磁盘剩余空间，`HYWOJ_CASE_TOTAL_MAX_MB` 可收紧）。
**所有文件上传（题目数据、附件、数据导入包）都走同一套 4 MB 分片**
（`/upload/begin|chunk|finish`），不再区分大小文件，所以即使前面挂了 nginx 或 Cloudflare
这类有单请求体积上限的网关，也能传上百 MB 的数据包；nginx 的 `client_max_body_size`
设成不小于 4m 即可正常分片。

单请求的 body 上限很小（普通表单 2 MB、分片 5 MB、未分片的文件直传 32 MB 仅作无 JS 兜底），
因为服务端会把整个请求体一次性读进内存；否则任何未登录请求都能用 `Content-Length`
把进程撑爆（小内存机器会直接 OOM）。题目附件（`data/problems/<pid>/attach/`）默认单个 1 GB、
每题 20 个、**总量不限**（`HYWOJ_ATTACH_MAX_MB` / `HYWOJ_ATTACH_MAX_COUNT` /
`HYWOJ_ATTACH_TOTAL_MAX_MB` 可调）。

**数据导入（整站快照包）不限制大小**：包多大取决于服务器上原有数据量，写死上限只会让
「自己的数据导不回去」；需要限制时用 `HYWOJ_IMPORT_MAX_MB`（上传包）与
`HYWOJ_IMPORT_MAX_GB`（解压后总量）收紧。分片文件直接以路径交给解压逻辑，
1 GB 级的数据包和附件也不会被整体读进内存。

### 访问速度

- 登录 Cookie 带 `Max-Age=30 days`（与 `sessions.expires_at` 一致），重开浏览器/重启服务都不用重新登录。
- 文本响应（HTML/CSS/JS/JSON）按 `Accept-Encoding` 自动 gzip，页面体积一般只剩 1/6。
- 全局样式表外链为 `/static/app.css?v=<内容哈希>`，按「一年 + immutable」缓存；
  `/static/` 下第三方资源（katex、CodeMirror）带 `ETag`，二次访问直接命中 `304`。
- SQLite 开启 `synchronous=NORMAL`、8 MB 页缓存与 256 MB mmap；数据库连接、静态文件内容都在进程内复用。

`deploy.sh` 也可以生成 systemd 单元，方便常驻：

```bash
sudo cp hywoj.service /etc/systemd/system/ && sudo systemctl enable --now hywoj
```

> **不要给这个服务设 `LimitCPU=` / `LimitAS=` / `LimitNPROC=`。** `LimitCPU` 是
> 「进程累计 CPU 秒数」而不是单次任务限时，常驻服务几分钟就会被 `SIGXCPU` 杀掉，
> 配合 `Restart=always` 表现为「部署完服务反复重启、整机负载飙升」——这是最常见的
> 「部署后服务器就炸了」事故。`LimitAS` 还会让 g++ / bubblewrap 拿不到虚拟地址。
> 评测进程的 CPU / 内存 / 进程数由 `oj_sandbox.py` 在容器内用 rlimit 单独限制。
> 服务启动时也会自检并打印醒目警告。

### Windows

```bat
:: 需要 Python 3.10+ 与 MinGW-w64 g++（支持 __int128 的 64 位目标）
start_oj.bat
```

或直接 `python oj_server.py`。Windows 下没有 bubblewrap，默认会**拒绝评测**（fail-closed）；  
`start_oj.bat` 会为本地开发设置 `HYWOJ_ALLOW_UNSANDBOXED=1` 临时允许无沙箱运行。  
**不要把这样的实例暴露到公网**；生产 Linux 不要设置该变量。

### 首次登录

打开 <http://127.0.0.1:8000/> → 注册。**第一个注册的账号就是超级管理员**，  
之后可在「管理面板 → 权限分配」给其他人授予题目/比赛/讨论/工单&用户/题解/**重测**等权限。  
还可以单独授予**「备份服务器数据」**（生成并下载全站快照）和**「分配权限」**（让他人也能分配管理权限）——
这两项只有超管能授予或撤销，拿到「分配权限」的人不能再把它们转手给别人。
重测是独立权限：只有被单独授予「重测管理」的账号才能重测提交，题目/比赛管理员不再自动具备。

## 评测沙箱

每个测试点的编译与运行都在独立的 bubblewrap 容器里执行：

- `--unshare-all`：user / pid / net / ipc / uts / cgroup / mount 全部隔离
- 容器内只挂载题目工作目录（编译可写、运行只读）与只读的系统目录，  
  **看不到 OJ 源码、数据库、其它用户数据**
- `no_new_privs`：setuid、sudo 等提权手段全部失效
- 无网络（独立 network namespace），fork 出来的进程随容器一起被内核回收
- rlimit 限制地址空间、CPU 时间、进程数、单文件大小

安装与自检：

```bash
sudo apt install -y bubblewrap
python3 oj_sandbox.py     # 打印后端信息并跑一次自检
```

### 异常取证

沙箱不只是隔离，还会盯着里面的行为：

- `toolchain/ojruns`（seccomp，`deploy.sh` 自动编译）会在 exec 提交程序前装一个过滤器，
  拒绝 `fork`/`vfork`/`clone`/`clone3`，所以「自己拉进程/开线程」必然触发 `SIGSYS`；
- 运行期还会采样容器内进程树，捕捉执行外部程序、执行 setuid 程序（提权尝试）等情况；
- 命中下列任一情况，该次评测**自动判 RE**，并写入 `data/sandbox_anomalies.log`
  （JSONL，含时间、提交号、uid、用户名、语言、详情）：
  提权尝试、创建额外进程、容器被强行终止、容器启动/运行失败、评测结束后残留进程；
- 每个测试点都是全新容器，整题评测结束还会再做一次收尾核验（清理残留并计时），
  不会把状态带到下一份提交。管理面板底部有「评测沙箱」卡片，可看最近异常、跑自检、
  测量容器启动开销（实测 30~70ms/次）。

管理面板底部也有「评测沙箱」卡片，可一键运行自检。若后端显示「未启用」，  
说明系统缺少 bubblewrap（或不允许非 root 创建 user namespace）；此时评测默认**直接拒绝**，
不会再退化为无沙箱裸跑。只有显式设置 `HYWOJ_ALLOW_UNSANDBOXED=1`（仅限本地开发）才允许裸跑。

## 数据与备份

所有运行数据都在 `data/`：`oj.db`（SQLite）、`problems/<id>/`（题面与测试数据）、  
`users/<uid>_<name>/`（提交代码）。备份 = 直接打包 `data/`；清空 = 删除 `oj.db` 后重启。

首次启动会自动建好空库，并写入 10 个预设标签（动态规划、贪心、数学…），  
可在「题库 → 标签管理」里自由增删；题目、比赛、用户等数据一律为空。

## 开发与 PR

- 纯标准库，无依赖安装步骤；改完直接重启 `oj_server.py` 即可生效（首页那两条友链也就是 `ojcore/common.py` 里，顺手改一下即可）。
- 代码按功能拆成三个入口 + 两个包（`oj_server.py` / `oj_core.py` 仍是兼容入口，只做再导出）：
  - `ojweb/`：Web 层。`state.py`（常量/上传）、`assets.py`（CSS/JS、`page()`）、
    `base.py`（Handler 基类）、`helpers.py`、`routes_get.py`、`routes_post.py`、
    `routes_messages.py`（私信/拉黑）、`uploads.py`；
  - `ojcore/`：数据与评测。`common.py`（数据库/权限/通知）、`users.py`、`problems.py`、
    `judge.py`、`content.py`（讨论/文章/工单/题单）、`contests.py`（赛制/Hack/Rating）、
    `messages.py`（私信/会话/拉黑）、`admin.py`；
  - `oj_sandbox.py`：bubblewrap 沙箱；编译工具链在 `toolchain/`。
- 提交 PR 前请：
  ```bash
  python3 -m py_compile oj_server.py oj_core.py oj_sandbox.py ojweb/*.py ojcore/*.py
  python3 oj_sandbox.py          # 确认沙箱自检通过
  python3 tests/verify_fixes.py     # 隔离实例回归（43/43），不读写真实 data/
  python3 tests/verify_messages.py  # 私信/拉黑回归（21/21），端口 8125
  ```
- 回归脚本会自动把当前源码复制到 `run/verify_env/`（`verify_messages.py` 用
  `run/verify_messages_env/`）、用空库启动实例，结束后自动关闭；证据在 `run/verify_evidence/`
  与 `run/verify_messages_results.json`。
- 涉数据库结构变更请用**幂等迁移**（`CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info` + `ALTER TABLE`），  
  不要破坏已有数据。

## 安全提醒

OJ 执行的是任意用户代码。请务必：

- 在虚拟机 / 容器 / 独立主机上运行，不要放个人资料；
- 生产环境只暴露反向代理端口（如 nginx → 127.0.0.1:8000），不要直接暴露 8000；
- 保持 bubblewrap 可用，并定期 `apt upgrade`；
- 生产环境**不要**设置 `HYWOJ_ALLOW_UNSANDBOXED`；沙箱缺失时评测会 fail-closed；
- Hack、自测（`/api/run`）与正式评测都走同一个沙箱入口，不再有绕开沙箱的执行路径。

## License / 许可协议

本项目采用 **知识共享 署名-非商业性使用-相同方式共享 3.0（CC BY-NC-SA 3.0）** 协议发布，
与界面设计所参考的洛谷保存站保持一致（本站 UI 借鉴了洛谷 / 洛谷保存站的界面布局与配色）。

- 署名：转载或二次使用时请保留原作者与项目地址；
- 非商业性使用：不得直接用于商业用途；
- 相同方式共享：修改后的作品需以相同协议发布。

协议全文见 [LICENSE](LICENSE)，或访问
<https://creativecommons.org/licenses/by-nc-sa/3.0/deed.zh>。
