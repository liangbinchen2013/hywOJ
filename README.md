# hywOJ v3

一个完整的在线评测系统（OJ）。**后端是 Node.js 22 LTS，前端是 Vite + React 单页应用**，前后端分离但单端口部署，页面切换带淡入 / 滑动 / 模糊转场动画。

系统包含：题库与测试数据、7 种比赛赛制、Virtual Participant（VP）、Hack、Rating 与咕值、讨论区、专栏与题解审核、工单体系、团队、全局搜索、私信与拉黑、通知、完整管理面板（站点设置与友情链接可后台配置）、评测沙箱、数据快照导入导出、在线更新与重启、编号前移，以及基于 ikapb 的「❄ 冬日绘版」像素画板等完整功能。

---

## 1. 一键安装与启动

### Windows

```bat
install.cmd
start.cmd
```

浏览器打开 <http://127.0.0.1:8000/>。

`install.cmd` 和 `start.cmd` 保存时请**保持** ANSI/GBK 编码，别存成 UTF-8，否则中文提示会错乱。 ——如形

> 系统里同时装有其它版本的 Node.js 时，两个脚本都会优先使用 `install.cmd` 装在项目本地 `.node/` 中的 Node 22；若本地版本缺失且系统 Node 不是 22，`start.cmd` 会提示先运行 `install.cmd`。

> **`install.cmd` 只需执行一次**，它依次完成：下载 Node.js 22 到 `.node/` → `web/` `npm install --include=dev` 并 `npm run build` → `server/` `npm install --ignore-scripts` → 用 `prebuild-install` 取 `better-sqlite3` 预编译模块（无需 VS 生成工具）。
>
> 之后 `start.cmd` 只负责启动（`node server\src\index.js`），不再联网安装依赖、也不重复构建。`git pull` 后要刷新前端产物时运行 `start.cmd --build`；冬日绘版由 Node 实现，随主进程启动、无需单独编译。

### Linux / macOS

```bash
bash install.sh
bash start.sh
```

`install.*` 会：

1. 在项目本地 `.node/` 安装 **Node.js 22 LTS**（无需管理员权限，不改系统 Node）；
2. 在 `server/` 与 `web/` 执行 `npm install`；
3. 构建前端到 `web/dist/`；
4. 在启用 systemd 的 Linux 上覆盖写入 `/etc/systemd/system/hywoj.service`，执行 `daemon-reload`、`enable` 并 `restart`，使 OJ 开机自启、异常退出自动拉起。服务单元**直接启动 Node 运行 `server/src/index.js`**（不经过 `start.sh` 的构建步骤，避免重启时重复构建），并自动清理旧版大小写混用的 `hywOJ.service` 单元。无 root/sudo 时改为把单元写到项目根目录的 `hywoj.service` 并提示手动安装。日常更新依赖与构建仍用 `bash start.sh` 手动执行。

冬日绘版已由 Node.js 实现，运行在 OJ 主进程内，无需 Rust 工具链或独立端口。

**下载镜像**：`install.cmd` 默认使用国内镜像加速（Node/npm 与 `better-sqlite3` 预编译包走 npmmirror）；`start.cmd` 不联网，因此镜像参数只对 `install.cmd` 有意义。Linux / macOS 脚本（`install.sh`、`start.sh`）默认走官方源。Windows 如需改用官方源，运行时加 `--official` 参数或设置环境变量 `HYWOJ_MIRROR=0`：

```bat
install.cmd --official
```

Linux / macOS 脚本如需镜像，可用环境变量单独或组合覆盖某个源：`HYWOJ_NODE_DIST`、`HYWOJ_NPM_REGISTRY`，例如：

```bash
HYWOJ_NPM_REGISTRY=https://registry.npmmirror.com bash install.sh
```

`start.*` 启动 Node 服务；冬日绘版随主进程加载，后台开关只控制接口是否开放。`npm run dev` 可用于开发模式。

> 首次注册的账号（UID 1）自动成为超级管理员，存储掩码为 `1`（bit0），无需标记其余权限位即拥有全部管理权限。

---

## 2. 技术架构

```
浏览器 ──HTTP──> Node.js 22 (server/src/index.js)
                    ├── /api/* JSON API（自建 Router，无框架依赖）
                    ├── /paint-api/* 冬日绘版（进程内，PNG 图片 + 二进制 WS）
                    ├── better-sqlite3（沿用既有 data/oj.db schema）
                    ├── bubblewrap 沙箱（server/src/sandbox.js）
                    └── 静态托管 web/dist（React SPA）

冬日绘版由 Node 在主进程内实现（server/src/core/paintboard.js），
默认图/快照存放于 data/paintboard/，getboard 以压缩 PNG 返回画布，
无需 Rust 工具链或独立端口。
```

| 目录 | 职责 |
| --- | --- |
| `server/src/` | Node 后端入口、数据库、会话、路由、业务核心 |
| `server/src/core/` | 用户、题目、评测、比赛、内容、私信、咕值/Rating、维护模块 |
| `server/src/routes/` | 按功能分组的 `/api/*` 路由 |
| `server/src/permissions.js` | **2^n 位掩码权限定义** |
| `web/src/` | Vite + React 19 SPA、Framer Motion 转场 |
| `web/src/pages/Paintboard.jsx` | ❄ 冬日绘版前端（Canvas + WebSocket + Access Key） |
| `web/src/pages/PaintAdmin.jsx` | ❄ 绘版管理工具组件（嵌入管理面板绘版页签：无冷却绘制、批量获取 Key） |
| `server/src/core/ownership.js` | 内容所有者白名单配置与查询/转移归属逻辑（仅超管，管理面板「内容归属」页签） |
| `server/src/core/paintboard.js` | Node 画板实现（画布、PNG 编解码、Token、二进制 WS、快照） |
| `server/src/core/png.js` | 无依赖的 PNG 编解码（画布快照转 PNG、初始图案解码） |
| `server/assets/default-logo.png` | 画板初始图案（500 × 100，等比缩放铺满画布并居中） |
| `server/src/routes/paint.js` | Access Key 签发、画板启用 / 关闭 / 清零 / 状态接口 |
| `toolchain/` | 评测用的 ++C 编译器源码与预编译 exe、ojruns 沙箱入口 |
| `static/` | 兼容旧链接的 CodeMirror / KaTeX 静态资源 |
| `data/` | 运行时数据（SQLite、题目、用户目录），不进仓库 |
| `run/` | 评测临时目录、分片上传、快照，不进仓库 |

单端口部署：非 `/api/` 请求一律返回 SPA 的 `index.html`；`/api/` 返回 JSON；`/healthz` 返回健康检查。

---

## 3. 权限系统：2^n 位掩码

权限不再是分散的 `perm_*` 布尔列，而是用户表中的一个整数 `perm_mask`。每个权限独占一个二进制位，判定用按位与：

```js
(user.perm_mask & PERM_BITS.problem) !== 0
```

| 位 | 数值 | 权限 | 说明 |
| --- | --- | --- | --- |
| 0 | 1 | 超级管理员 | 隐式拥有全部管理权限，**只需这一位，后面的位无需标记** |
| 1 | 2 | 题目管理 | 建题 / 改题 / 删题 / 测试数据 / 题目域 |
| 2 | 4 | 比赛管理 | 创建 / 修改 / 删除比赛、比赛域与榜单 |
| 3 | 8 | 讨论管理 | 站务公告、删帖、置顶、改版 |
| 4 | 16 | 工单&用户管理 | 处理工单、封禁、禁言、处罚 |
| 5 | 32 | 题解审核 | 审核通过 / 驳回题解 |
| 6 | 64 | 重测管理 | 单条 / 批量重测、暂停与强制停止 |
| 7 | 128 | 提交管理 | 删除提交记录 |
| 8 | 256 | 备份权限 | 生成 / 下载全站快照 |
| 9 | 512 | 分配权限 | 分配普通管理权限 |
| 10 | 1024 | 高级管理 | 管理链加权、导入数据与彻底删号（仅超管可授） |
| 11 | 2048 | 绘版管理 | 冬日绘版开关、无冷却绘制、清零与 Access Key 管理 |
| 12 | 4096 | 文档管理 | 编辑底栏静态页（帮助/协议/隐私）与本站公告 |

- `bit0`（值 `1`）是超级管理员位：置位后 `hasPerm()` 对所有权限返回真，`effectiveMask()` 返回全掩码 `8191`，但数据库里**只需存 `1`**，其余位保持 0 也可以。
- 首个注册的账号自动写入 `perm_mask = 1`，即超级管理员；不需要把 13 个位全部标上。
- `1 / 256 / 512 / 1024` 只能由超级管理员授予或撤销；其他管理员改动会被静默忽略。UID 1 的掩码本身不可修改。
- 有效掩码 = 超管时为 `8191`（`2^13 - 1`），否则为存储掩码；管理链排位由 `popcount(有效掩码 & 1022)` 与高级管理位共同决定。
- 旧数据自动迁移：首次启动按标记文件做一次性迁移，把改造前的位整体左移一位（`1→2`、`2→4`…），并给 UID 1 / `is_admin` 账号补上超级管理员位；旧 `perm_*` 列继续作为兼容镜像同步。
- API：`GET /api/permissions`、`GET /api/admin/users/:uid/perms`（返回 `mask` 有效值与 `stored_mask` 存储值）、`POST /api/admin/users/:uid/perms`（可提交 `{mask: 1}` 或布尔键）。
- 管理面板的权限弹窗按 `2^n` 显示每一位；超管只需勾选「超级管理员」，掩码显示以 `stored_mask` 为准。

---

## 4. 功能清单

### 4.1 用户与权限

- 注册 / 登录 / 会话 / Cookie / IP 与 UID 段封禁 / 注册开关
- 用户名校验、密码修改、昵称与主页文本、30 天冷却自助改名（同步所有署名与磁盘目录）
- 自助注销申请（生成工单，不直接删数据）
- 管理链、权限位掩码、高级管理、处罚与信用分、封禁显示名
- 批量 UID 操作（封禁 / 解封 / 彻底删除）、批量改名、重置密码、查询同 IP 用户

### 4.2 题目与评测

- 题目 CRUD、题面 Markdown + KaTeX、标签（可搜索选择/手动输入）、难度、域名（public / link / private）
- 测试数据：逐个编辑、ZIP 批量导入、样例与评分配置、时限 / 内存 / 单题分值；普通用户受「整题总时限 ≤ 60s」约束（管理员不受限）
- 提交代码长度 10 ~ 65536 字符，最短防误提、最长防拖慢评测队列
- 题面附件上传 / 下载 / 计数、题目锁、题解通道开关
- 提交、判题队列、多线程 Worker、暂停 / 强制停止 / 取消单条
- C++14 / Python 3 / ++C 三种语言，编译安全校验、代码落地到用户目录
- bubblewrap 沙箱：CPU 计时、VmHWM 内存采样、异常取证日志、fail-closed（无沙箱默认拒绝评测）
- 沙箱自检、异常列表、批量重测任务（按全站 / 题目 / 比赛 / 用户 / 状态）

### 4.3 比赛

- 七种赛制：IOI、OI、ICPC、乐多、AtCoder、Codeforces、IOI（严格）
- 实时 / 隐藏 / 封榜榜单、罚时、递减计分、CF 分值衰减、逐测试点最高分
- 比赛域名、题目分值、VP 虚拟参赛与重置、Hack 与增减分
- Rating Elo 结算、评级标题 / 颜色、历史记录、自动结算
- 咕值五项指标（信用 / 社区 / 比赛 / 练习 / 成就）与排名、用户名颜色
- 比赛期间题解保护（含进行中的 VP）
- 参赛报名：比赛可设「必须报名才能参赛」，未报名提交会被拦下并引导去报名；赛前可取消报名
- 邀请赛：创建时随机生成 4 位小写邀请码，报名需输入正确邀请码；举办者可在比赛页重新生成（不影响已报名者）
- 比赛管理组：举办者按用户名 / UID 添加或移除（被加入者收到通知）；管理组成员不能报名或提交比赛代码，加入时自动撤销已有报名，但可查看选手提交、查看完整排行榜（封榜 / 隐藏赛制也可见）、按赛题重测
- 记作弊（只支持 -1）：写入赛场成绩并自动棕名（原因「比赛作弊」），排行榜总分强制 -1 并排到最底，可撤销 -1（不自动撤棕名）；管理组无全局管理权限时处罚以系统名义记账

### 4.4 内容社区

- 讨论区：学术版 / 题目版 / 站务版；站务版仅管理员可发帖、默认不置顶、需手动置顶；作者可删自己的帖子与评论，讨论管理员可删任意帖子/评论并改版（改到题目版填题号），操作后留在管理面板
- `@用户名` 通知：正文中提及的用户按等级 / Rating 上色并链接到个人主页
- `?[type](id)` 站内快捷链接：type 为 problem / user / ticket / record / discuss / article / list / contest，自动取目标标题渲染成蓝色链接（如「题目 #1 A+B 问题」），目标不存在则整段消失；结果进程内缓存（上限 800 条）
- 专栏：题解 / 游记 / 其他，审核状态、访问统计、域名控制；列表长文预览在截断处渐隐并给出「查看完整文章」
- 工单：权限变更（可一次多项）、题目完善、公开申请、文章审核、自请禁言、注销、母/子工单；母工单列出全部子工单、子工单回链母工单；状态只向下同步——结束 / 变更母工单连带所有层级子工单，处理子工单不改动母工单；关单留言写到自己与所有子工单，关联/解除时双方作者收到提醒；发布者每天可修改自己工单的标题/正文一次（管理员改状态/回复不占额度）
- 站务版帖子可由高级管理 / 超级管理员编辑（普通管理员不可改，避免低级别改写高级公告）；高级管理 / 超级管理员删评论不受管理链限制
- 权限工单审批直接写入位掩码；公开工单审批把题目转为 public
- 题单：创建 / 修改 / 删除 / 条目增删与排序 / 公开或私有
- 团队：每个用户最多创建一个，开放加入或仅限邀请；团长 / 团队管理员维护成员（设为管理员 / 移除），关联团队题库、题单、比赛；团队比赛可一键提交工单申请成为公开赛，关联资源与题目/比赛各自的三档可见性保持一致
- 全局搜索：按用户名 / 昵称 / UID、专栏标题与正文、题号 / 标题 / 标签、比赛、讨论关键字检索，结果按可见性过滤
- 私信：会话、未读数、拉黑关系、发送权限校验、通知；新消息通过 `WS /api/ws` 用 `oj_token` Cookie 鉴权后实时推送给在线接收方，前端全站共用一条连接并自动重连；账号设置可开启「不接收私信」（普通用户被拒收且不写库 / 不通知，超管与管理员仍可送达）
- 实时通知：所有通知（回复 / 提及 / 工单 / 审核 / 比赛 / 系统等）写入后经同一条 `WS /api/ws` 以 `notification` 事件推送给在线用户；`message` 与 `notification` 事件的 payload 均携带接收方最新未读数，顶栏通知 / 私信角标直接用该数据更新；通知中心收到推送后立即把新通知插入列表顶部（按 id 去重），不再轮询。连接建立时（含断线自动重连后）服务端立即推送 `sync` 事件带上最新未读数快照，前端据此即时同步，离线期间错过的消息也能在重连瞬间补齐
- 按钮防连点：全站按钮与链接按钮 1 秒内只触发一次，表单 1 秒内不重复提交，冷却中有视觉反馈（`data-nothrottle` 可豁免）

### 4.5 界面主题

- 顶栏调色板按钮打开换肤面板：8 套配色预设（默认 / 现代 / 追忆 / 洛谷仓库 / 书卷 / 青松 / 绯樱 / 极夜，移植自 [rusin-dev/lgs-blog](https://github.com/rusin-dev/lgs-blog) 的 luogu.me 风格）与三种显示模式（跟随系统 / 浅色 / 深色）
- 每套预设含亮暗两套完整语义色板，通过 `--ui-*` 变量映射到全站 CSS（含状态标签、代码块、表格、弹窗的暗色适配）；偏好保存在浏览器 localStorage，刷新后自动生效
- 换肤面板的「名人名言偏好」可让每位访客选择首页横幅展示哪类一言：金句 / 梗（偏好同样存本机，默认金句）；管理员在管理面板「站点文案」页签可为每条一言设置类型（金句 / 梗，新建默认为金句），首页按访客所选类型随机取一条，未配置该类型时任意取一条

### 4.6 管理与运维

- 管理面板：概览、用户、提交与重测、讨论管理（置顶 / 改版 / 删除）、题解审核、沙箱、快照、更新、编号前移、站点设置
- **Cap 人机验证**（超管专属，默认关闭）：管理面板「人机验证」页签配置本机 Cap 服务地址（默认 `http://127.0.0.1:3000`）、站点密钥与密钥后可开启全站访问验证。开启前会探测 3000 端口：检测不到 Cap 服务时禁止开启。开启后所有访客访问任一页面先看到全屏 Cloudflare 风格验证页（底部标注「Cap 人机验证」），由 Cap 的无感 PoW 完成校验，通过后写入 HttpOnly 通行证 Cookie，**1 小时**内不再验证；已登录管理员免验证，避免配置错误把自己锁在门外；若运行期间 Cap 服务宕机，验证门暂时放行以保证站点可用。由于 3000 端口不对公网开放，widget 的 `challenge` / `redeem` 与 `siteverify` 全部由 OJ 后端同源转发（`/cap-api/*`），widget 脚本与 wasm 本地自托管（`/static/cap/*`），不依赖 CDN
- **内容归属管理**（仅超级管理员）：管理面板「内容归属」页签可把题目、比赛、工单、讨论、专栏、题单、团队、回复、提交等内容的所属者转给任意已注册用户（输入 UID 或用户名查找）。表名与列名由后端白名单固定，不接受前端传入的任意表名；转移归属属于超管专属，持有其他权限位的管理员无法调用
- 提交管理（独立权限）与重测解耦：结果页「删除此提交」、管理面板批量删提交，同时容错清理代码目录；「重测」只看重测权限，两者互不附带，提交管理无权干涉讨论区
- 数据快照：后台打包 `data/` 为 `hywoj_data_YYYY-MM-DD.zip`；支持本地分片上传导入与服务器快照就地导入，导入前后校验 + 旧数据模块级替换
- 在线更新：`git fetch` + `reset --hard`，强制对齐远端；同步后先跑冒烟检查（`node --check` 全部后端源码 + 核心模块导入），任一失败自动回滚到更新前提交且不重载，避免把站点拉死；通过后自动原地重载（无需 sudo / systemctl）
- 重启服务：独立入口，带口令确认
- 全站编号前移：用户 / 题目 / 比赛 / 提交 / 讨论 / 文章 / 工单 / 标签 / 题单 ID 压紧为 1..N，并同步引用与磁盘目录
- 沙箱基准与自检、评测队列状态、异常日志
- 分片上传（4 MB/片）、Markdown 预览接口
- 每 IP 令牌桶限流：默认 10 请求/秒，超出返回 429 与 `Retry-After: 1`；静态资源、健康检查、上传、绘版代理与人机验证代理（`/cap-api/*`、`/api/cap/*`）不计入。可用 `HYWOJ_RATE_LIMIT`（0 关闭）与 `HYWOJ_RATE_BURST` 调整

### 4.6 ❄ 冬日绘版（Node 像素画板）

侧边栏「❄ 冬日绘版」进入，是由 Node.js 在主进程内实现的像素画板，兼容原 ikapb 二进制协议：

- 画布尺寸 **2500 × 500**（横版），全新初始化时把 `server/assets/default-logo.png` 等比缩放铺满画布、水平与垂直居中绘制；该图案只是初始像素，任何人都可以在上面覆盖绘画。恢复已有快照时**不会**重绘初始图案，避免覆盖用户作品。
- **取图用压缩 PNG**：`GET /paint-api/api/paintboard/getboard` 返回标准 PNG（8 位真彩色 RGB、非隔行），体积从原始 3.75 MB RGB24 降到通常几十 KB；支持 `ETag` / `If-None-Match` 条件请求（未变更返回 304）。浏览器用 `createImageBitmap` 解码。
- 二进制协议实时同步：点击像素后由 WebSocket 广播给所有在线用户；前端支持调色板、自定义颜色、缩放（8% ~ 1200%）、平移模式（触屏可用）与 Shift + 拖拽平移。**单条 WebSocket 消息上限 128 KB**，超限连接以 1009 关闭。
- **数据持久化**：画布以 RGB24 快照持久化到独立目录 `data/paintboard/`（每 10 秒一次，保留最近 8 份），Token 存于同目录 `tokens.db`，与主库 `data/oj.db` 隔离。默认**关闭**，由超级管理员在管理面板 → 「冬日绘版 → 运行状态」中启用 / 关闭 / 清零：
  - **启用**：立即开放接口；画布在主进程启动时已从最新快照恢复到内存，无需等待子进程。
  - **关闭**：仅关闭接口，**不删除任何数据**；再次启用时内存画布仍在（服务重启则从快照恢复）。
  - **清零**：二次确认后清空 `data/paintboard/`、重置画布并重绘初始图案；若清零前处于启用状态会继续开放。
  - 侧边栏入口与画板页提示会根据启用状态显示；未启用时访问会提示联系管理员。
- 绘版管理是**一种普通权限位**（`bit11 = 2048`，名称「绘版管理」），拥有该权限的管理员即可管理绘版；超级管理员隐式拥有。管理面板的「冬日绘版」页签、用户菜单与画板页的「管理台」入口均按此权限显示。
- Access Key 为**本地签发**，不再依赖洛谷接口，格式统一为 **UUID**；早期库中的 base64url Key 在服务启动时**自动作废并换发 UUID**（旧 Key 立即失效）：
  - 普通用户：在画板页点击「我的 Access Key」申请，**每人仅一个**，同一 UID 重复申请返回原值；前端自动复制到剪贴板。
  - 绘版管理员：管理面板 → 「冬日绘版」分页可为任意 UID 签发**多个** Access Key，签发后自动复制到剪贴板，并支持撤销 / 复制。
  - 管理面板「冬日绘版」页签还提供画板开关与清零、**无冷却/免 Token 绘制**（走管理接口 `/api/admin/paint/pixels`，不受 1 秒冷却限制）、以及按 UID **批量获取/签发 Access Key**（最多 200 个，已有 Key 复用）。入口在用户菜单「绘版管理」及画板页「管理台」，均指向管理面板绘版页签。
  - Node 后端直接用 Access Key 查询主库 `data/oj.db` 的 `paint_access_keys` 表校验 UID，无需内部回环调用或共享令牌。协议帧与状态码见画板页「协议文档」弹窗。

#### 内存占用估算

| 部分 | 计算 | 大小 |
| --- | --- | --- |
| 服务端 RGB24 画布缓冲 | 2500 × 500 × 3 B | ≈ 3.6 MiB |
| 取图 PNG 临时缓冲 / 缓存 | 画布压缩后通常几十 KB | 视内容而定 |
| 浏览器 RGB24 工作缓冲 | 2500 × 500 × 3 B | ≈ 3.6 MiB |
| 浏览器 ImageData / 画布 | 2500 × 500 × 4 B | ≈ 4.8 MiB |
| 浏览器每个标签页合计 | 上面两项 | **约 9 MiB** |
| 磁盘快照 | 8 份 × 3.6 MiB | ≈ 29 MiB（tokens.db 另计） |

实际数值可在管理面板「运行状态」卡片实时查看（`GET /api/admin/paint/status`）。

---

## 5. 主要 API

所有接口以 `/api` 为前缀，JSON 请求 / 响应，会话使用 `HttpOnly` Cookie `oj_token`。

| 分组 | 示例 |
| --- | --- |
| 站点与账号 | `GET /api/site`、`POST /api/auth/register|login|logout`、`GET/PUT /api/me` |
| 权限 | `GET /api/permissions`、`GET/POST /api/admin/users/:uid/perms` |
| 题目 | `GET/POST /api/problems`、`GET/PUT/DELETE /api/problems/:pid`、测试点与附件接口 |
| 提交与评测 | `POST /api/submit`、`GET /api/submissions/:sid`、`POST /api/admin/rejudge/*` |
| 比赛 | `GET/POST /api/contests`、`/:cid/standings`、VP、Hack、`/:cid/{signup,unsignup,signups,managers,invite-code,cheat,clear-cheat,rejudge-problem}` |
| 内容 | `/api/discussions`、`/api/articles`、`/api/tickets`、`/api/problem-lists` |
| 团队 | `GET/POST /api/teams`、`/api/teams/:id/{join,leave,members,problems,lists,contests}`、`/api/teams/:id/contests/:cid/apply-public` |
| 搜索 | `GET /api/search?q=关键字` |
| 私信 / 通知 | `/api/messages`、`/api/blocks`、`/api/notifications*`、`POST /api/me/pm`、`WS /api/ws`（`sync` / `message` / `notification` 事件） |
| 快捷链接 | `GET /api/quicklink?type=&id=` |
| 维护 | `/api/admin/snapshots*`、`/api/admin/update*`、`/api/admin/shift-ids`、`/api/admin/sandbox*` |
| 新增功能 | `/api/me/guzhi`、`/api/guzhi`、`/api/me/rating-history`、`/api/admin/users/uid-bulk` |

健康检查：`GET /healthz`。

---

## 6. 配置

环境变量（均可不设）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HYWOJ_HOST` | `0.0.0.0` | 监听地址（放在 nginx 后面时设为 `127.0.0.1`） |
| `HYWOJ_PORT` | `8000` | 监听端口 |
| `HYWOJ_TRUST_PROXY` | 空 | 可信反向代理 IP / IPv4 CIDR（逗号分隔）；默认不信任 `X-Forwarded-For` / `X-Real-IP` |
| `HYWOJ_PUBLIC` | `0` | 公共模式 |
| `HYWOJ_ALLOW_UNSANDBOXED` | `0` | 无沙箱评测（仅本地开发，勿用于公网） |
| `HYWOJ_JUDGE_WORKERS` | CPU 核数一半 | 评测并发数 |
| `HYWOJ_SUBMIT_GAP` | `5` | 两次提交最小间隔（秒） |
| `HYWOJ_MAX_UPLOAD_MB` | `1024` | 单片上传上限 |
| `HYWOJ_IMPORT_MAX_MB` | `0` | 快照上传上限（0 = 不限） |
| `HYWOJ_UPDATE_REPO` | 本仓库 | 在线更新仓库 |
| `HYWOJ_UPDATE_BRANCH` | `main` | 在线更新分支 |
| `HYWOJ_RESTART_CMD` | 空 | 外部重启命令；空则用 Node 原地重启 |
| `HYWOJ_UPDATE_AUTORELOAD` | `1` | 更新后是否自动重载 |
| `paint_enabled`（settings 表） | `0` | 画板启用开关，由管理面板控制；不再使用环境变量、也不再需要独立端口 |
| `HYWOJ_CAP_ENDPOINT` | `http://127.0.0.1:3000` | 本机 Cap 服务地址（仅允许 loopback）；也可在管理面板配置 |
| `HYWOJ_CAP_SITE_KEY` / `HYWOJ_CAP_SECRET` | 空 | Cap 站点密钥与密钥的初始值；实际以管理面板保存的设置为准 |

画板由 Node 在主进程内实现，无独立配置文件；初始图案为 `server/assets/default-logo.png`，画布/令牌数据位于 `data/paintboard/`。Access Key 由 Node 直接查询主库校验，无需环境变量或内部回环接口。

Cap 人机验证的开关与密钥存于 `settings` 表（`cap_gate_enabled` / `cap_endpoint` / `cap_site_key` / `cap_secret` / `cap_gate_secret`），全部由管理面板「人机验证」页签维护，默认关闭。widget 脚本与 wasm 位于 `static/cap/`，随仓库分发。

服务端本身只需 Node.js 22，无 Python 依赖。评测语言工具链另需 `g++`（C++14 提交）、`python3`（Python 3 提交）与 `bubblewrap`（Linux 沙箱），并执行 `toolchain/build_cqq.sh` 生成 `++g` 与 `ojruns`；细节见 [`toolchain/README.md`](toolchain/README.md)。Windows 下沙箱默认拒绝评测，本地开发可设 `HYWOJ_ALLOW_UNSANDBOXED=1`，但不要对外暴露。

### 远程评测节点（可选）

评测可以拆到多台只跑评测的服务器上：主站（管理后台「评测与沙箱 → 远程评测节点」）维护节点列表，提交/重测时先探测节点健康状态，优先派发到健康节点，失败自动换下一台，全部不可用时回退本机评测。评测节点只需要 Node.js 22 与评测工具链，**不需要数据库、前端或 `npm install`**。

评测节点准备（Ubuntu / Debian 示例）。节点直接拉取 GitHub 上的公开仓库即可，**不需要从主站传文件**，也不需要 `npm install`、前端或数据库：

```sh
# 1. 系统依赖 + Node.js 22（NodeSource 安装到 /usr/bin/node）
sudo apt update && sudo apt install -y bubblewrap g++ gcc python3 git curl
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
node -v   # 应为 v22.x

# 2. 从 GitHub 拉取代码（仓库中已包含 server/ 与 toolchain/ 源码；
#    data/、run/、node_modules/、web/dist/ 被 .gitignore 排除，不会拉取）
git clone --depth 1 https://github.com/traveler-end-future/hywOJ.git /home/ubuntu/hywOJ

# 3. 首次在节点机上构建评测辅助程序（仓库只带源码，不带 Linux 二进制）
cd /home/ubuntu/hywOJ
gcc -O2 -o toolchain/ojruns toolchain/ojruns.c
sh toolchain/build_cqq.sh

# 4. 前台试跑（令牌自定，至少 8 位）
HYWOJ_JUDGE_TOKEN='替换为至少8位的随机令牌' \
HYWOJ_JUDGE_PORT=8100 \
HYWOJ_JUDGE_NAME=node1 \
node server/src/judge-node.js
```

> 如果节点机无法直接访问 GitHub，也可以用 `https://github.com/traveler-end-future/hywOJ/archive/refs/heads/main.tar.gz` 下载源码包（或在任意能访问 GitHub 的机器上 `git archive` / `git clone` 后把 `server/` 与 `toolchain/` 打包拷过来）；不要从主站拷 `data/`、`run/`、`node_modules/`。
>
> 更新节点：`cd /home/ubuntu/hywOJ && git pull --ff-only && sudo systemctl restart hywoj-judge`。只有 `toolchain/` 源码变化时才需要重新执行 `gcc` / `sh toolchain/build_cqq.sh`。

另开终端验证（应返回 `"service":"hywoj-judge","ready":true`）：

```sh
curl -H 'x-judge-token: 替换为同一令牌' http://127.0.0.1:8100/api/judge/health
```

systemd 服务（`/etc/systemd/system/hywoj-judge.service`）：

```ini
[Unit]
Description=hywOJ Remote Judge Node
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/hywOJ
Environment=HYWOJ_JUDGE_HOST=0.0.0.0
Environment=HYWOJ_JUDGE_PORT=8100
Environment=HYWOJ_JUDGE_TOKEN=替换为同一令牌
Environment=HYWOJ_JUDGE_NAME=node1
Environment=HYWOJ_JUDGE_JOBS=1
ExecStart=/usr/bin/node server/src/judge-node.js
Restart=always
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload && sudo systemctl enable --now hywoj-judge.service
```

注意：**不要**给该服务加 `LimitCPU=` / `LimitAS=` / `LimitNPROC=`（会让评测子进程被错误限制）。安全组/防火墙只需放行主站访问节点的 `8100` 端口，建议只允许主站 IP（例如 `sudo ufw allow from 主站IP to any port 8100 proto tcp`）；令牌在请求头 `x-judge-token` 中校验，不要把端口暴露给公网任意来源。

评测节点环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HYWOJ_JUDGE_TOKEN` | 必填 | 节点访问令牌，至少 8 位，与管理面板填写的令牌一致 |
| `HYWOJ_JUDGE_PORT` | `8100` | 节点监听端口 |
| `HYWOJ_JUDGE_HOST` | `0.0.0.0` | 节点监听地址 |
| `HYWOJ_JUDGE_NAME` | 主机名 | 节点名称（显示在健康检查与日志里） |
| `HYWOJ_JUDGE_JOBS` | CPU 核数 | 节点同时评测的提交数（每个提交内部再按 CPU 均分测试点并发） |
| `HYWOJ_JUDGE_MAX_BODY_MB` | `512` | 单个评测请求体上限（含测试点数据，超限返回 413） |

在主站 `https://<站点>/admin?tab=sandbox` →「远程评测节点」填写节点地址（如 `http://节点IP:8100`）和令牌即可添加，点「检测」可立即测试连通性与沙箱状态。测试点数据随任务经 HTTPS/HTTP 传给节点（超过 64KB 自动 gzip）；增加节点只需在管理面板添加，不需要重启主站。

---

## 7. 数据与兼容性

- 数据库路径 `data/oj.db`，由 `better-sqlite3` 直接读写；新增列通过幂等迁移补齐，既有库可直接沿用。
- `perm_mask` 是权限权威列；旧 `perm_*` 列镜像保留，历史数据首次启动自动折算。
- 快照包结构固定为 `data/oj.db` + `data/problems/` + `data/users/`。
- 导入前会校验 ZIP 路径安全与 SQLite 完整性；失败时保持现有数据不变。
- `data/`、`run/`、`node_modules/`、`web/dist/`、`.node/` 均在 `.gitignore` 中。

---

## 8. 安全约定

- 所有管理接口按位掩码校验，超管专属位不可被二次分配。
- 管理链要求严格高于目标用户；UID 1 不可被任何非超管操作。
- 跨站 POST 检查 `Origin`；Cookie `HttpOnly` + `SameSite=Lax`，HTTPS 反代下加 `Secure`。
- 在线更新只接受 `https://` / `ssh://` / `git@` / 本地绝对路径，拒绝以 `-` 开头的参数。
- 快照导入与在线更新均需中文口令确认。
- 评测在 Linux 下强制走 bubblewrap，异常会写入 `data/sandbox_anomalies.log`。

---

## 9. 开发

```bash
cd server && npm install && npm start   # 后端，默认 8000
cd web && npm install && npm run dev    # 前端开发服务器，代理 /api
```

提交前检查：

```bash
for f in $(find server/src -name '*.js'); do node --check "$f"; done
cd web && npm run build
```

运行、部署与 PR 均以 Node.js + React 版本为准。
