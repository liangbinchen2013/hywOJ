#!/usr/bin/env bash
# =========================================================================
#  hywOJ 一键部署（Linux）
#
#  做四件事：
#    1) 安装 g++ / python3 / bubblewrap（评测沙箱）
#    2) 编译 ++C(cqq) 编译器到 toolchain/++g
#    3) 三种语言 + 沙箱自检
#    4) 生成 start_oj.sh 与 systemd 单元 hywoj.service
#
#  启动：  python3 oj_server.py      或   bash start_oj.sh
#  常驻：  sudo cp hywoj.service /etc/systemd/system/
#          sudo systemctl daemon-reload && sudo systemctl enable --now hywoj
# =========================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

echo "==> [1/4] 检查环境"
need=0
for c in g++ gcc python3; do
  command -v "$c" >/dev/null 2>&1 || need=1
done
if [ "$need" -eq 1 ]; then
  echo "    安装 build-essential / python3（需要 sudo）"
  sudo apt-get update -y
  sudo apt-get install -y build-essential python3
fi
if ! command -v bwrap >/dev/null 2>&1; then
  echo "    安装评测沙箱 bubblewrap（需要 sudo）"
  sudo apt-get update -y
  sudo apt-get install -y bubblewrap
fi
bwrap --version
# 允许非 root 创建 user namespace（bwrap 必需；部分发行版默认关闭）
if [ -w /proc/sys/kernel/unprivileged_userns_clone ]; then
  echo 1 | sudo -n tee /proc/sys/kernel/unprivileged_userns_clone >/dev/null 2>&1 || true
fi
sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 >/dev/null 2>&1 || true
g++ --version | head -1
python3 --version

echo "==> [2/4] 编译 ++C 编译器"
mkdir -p toolchain
g++ -std=c++14 -O2 -o toolchain/++g toolchain/++g_linux.cpp
chmod +x toolchain/++g
echo "    已生成 toolchain/++g"
if [ -f toolchain/ojruns.c ]; then
  gcc -O2 -o toolchain/ojruns toolchain/ojruns.c
  chmod +x toolchain/ojruns
  echo "    已生成 toolchain/ojruns（seccomp 执行器，拦截一切 fork/clone）"
fi

echo "==> [3/4] 自检（三种语言 + 沙箱）"
mkdir -p run data/problems data/users
python3 - <<'PY'
import sys, shutil
from pathlib import Path
sys.path.insert(0, '.')
import oj_core as c
c.RUN_DIR.mkdir(parents=True, exist_ok=True)
tests = [
    ("cpp14",   "#include <bits/stdc++.h>\nint main(){long long a,b;std::cin>>a>>b;__int128 s=(__int128)a+b;std::cout<<(long long)s;}"),
    ("python3", "a,b=map(int,input().split())\nprint(a+b)"),
    ("plusc",   "int main(){ return 0; }"),
]
bad = 0
for lang, code in tests:
    wd = c.RUN_DIR / ("selftest_" + lang)
    shutil.rmtree(wd, ignore_errors=True); wd.mkdir(parents=True)
    ok, msg, _ = c.compile_code(lang, code, wd)
    print(f"    {lang:8s} {'OK' if ok else 'FAIL'} {'' if ok else msg[:180]}")
    bad += (not ok)
    shutil.rmtree(wd, ignore_errors=True)
import oj_sandbox as s
r = s.selftest()
print(f"    sandbox  {'OK' if r.get('ok') else 'FAIL'} {r.get('backend')} {r.get('err', '')[:150]}")
bad += (not r.get("ok"))
sys.exit(1 if bad else 0)
PY

echo "==> [4/4] 生成启动脚本"
cat > start_oj.sh <<EOF
#!/usr/bin/env bash
cd "$ROOT"
exec python3 oj_server.py
EOF
chmod +x start_oj.sh

cat > hywoj.service <<EOF
[Unit]
Description=hywOJ Online Judge
After=network.target

[Service]
Type=simple
WorkingDirectory=$ROOT
ExecStart=$(command -v python3) $ROOT/oj_server.py
Restart=always
RestartSec=3
User=$(id -un)
Environment=NO_COLOR=1
# 注意：这里绝对不要写 LimitCPU / LimitAS / LimitNPROC！
#   LimitCPU=N 给的是 RLIMIT_CPU：累计 CPU 用满 N 秒就 SIGXCPU 杀进程。本服务是
#   7x24 常驻的，几分钟就会用满 120 秒，结果就是「部署后服务反复重启、机器被
#   Restart=always 的复活循环拖死」——这是历史上最容易被误判成「代码把服务器炸了」的坑。
#   LimitAS 会把 g++/bubblewrap 的虚拟地址空间一起限掉，编译稍大的题就直接失败。
#   评测子进程的 CPU/内存/进程数已由 oj_sandbox.py 用 rlimit 在容器内单独限制。
LimitNOFILE=65535
# 内存兜底：按机器内存的比例设，OOM 时只杀本服务而不拖垮整机（可自行调大）。
# MemoryMax=80%

[Install]
WantedBy=multi-user.target
EOF

cat <<EOF

完成。下一步：
  python3 oj_server.py          前台启动（默认 0.0.0.0:8000，HYWOJ_PORT 可改）
  sudo cp hywoj.service /etc/systemd/system/ && sudo systemctl enable --now hywoj

首次打开首页后注册：第一个注册的账号即超级管理员（uid=1）。
EOF
