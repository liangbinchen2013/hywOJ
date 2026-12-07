/*
 * ojruns —— hywOJ 评测执行器
 *
 * 用法：ojruns <程序> [参数...]
 *
 * 两件事都在 exec 目标程序之前完成：
 *   1) 按环境变量设置 rlimit（由 bwrap --setenv 传进来，不依赖 Python 的
 *      preexec_fn —— preexec_fn 会让并行评测的 fork 串行化，拖慢速度）
 *        HYWOJ_RL_AS_MB     地址空间上限（MB）
 *        HYWOJ_RL_CPU       CPU 时间上限（秒，硬限制 +1）
 *        HYWOJ_RL_NPROC     进程数上限（按宿主 uid 统计）
 *        HYWOJ_RL_FSIZE_MB  单文件写入上限（MB）
 *   2) 装 seccomp 过滤器，拒绝 fork / vfork / clone / clone3（编译阶段用
 *      HYWOJ_NO_SECCOMP=1 跳过，因为 g++ 自己会 fork cc1plus）。
 *
 * 之后程序只要尝试创建任何新进程（或线程），内核会立刻向它发 SIGSYS 把它打死，
 * 于是 OJ 侧就能拿到确定的「-SIGSYS」退出状态，记录下来并判 RE；
 * 不会再出现「毫秒级 fork 后立刻退出、采样抓不到」的漏判。
 *
 * 编译：gcc -O2 -o toolchain/ojruns toolchain/ojruns.c
 */
#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <linux/audit.h>

#ifndef SECCOMP_RET_KILL_PROCESS
#define SECCOMP_RET_KILL_PROCESS SECCOMP_RET_KILL
#endif

/* x32 ABI 的系统调用号带这一位；只比对 __NR_clone 等会漏掉 x32 变体 */
#define X32_SYSCALL_BIT 0x40000000u

static long long env_ll(const char *name) {
    const char *s = getenv(name);
    if (!s || !*s) return 0;
    return atoll(s);
}

static void limit_mb(const char *name, int res, int add) {
    long long n = env_ll(name);
    if (n <= 0) return;
    rlim_t v = (rlim_t)n * 1024 * 1024;
    struct rlimit rl;
    rl.rlim_cur = v;
    rl.rlim_max = v + (rlim_t)add;
    setrlimit(res, &rl);
}

static void limit_n(const char *name, int res, int add) {
    long long n = env_ll(name);
    if (n <= 0) return;
    struct rlimit rl;
    rl.rlim_cur = (rlim_t)n;
    rl.rlim_max = (rlim_t)(n + add);
    setrlimit(res, &rl);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: ojruns <program> [args...]\n");
        return 127;
    }

    /* 1) rlimit：先设限制，再装 seccomp，最后 exec */
    limit_mb("HYWOJ_RL_AS_MB", RLIMIT_AS, 0);
    limit_n("HYWOJ_RL_CPU", RLIMIT_CPU, 1);
    limit_n("HYWOJ_RL_NPROC", RLIMIT_NPROC, 0);
    limit_mb("HYWOJ_RL_FSIZE_MB", RLIMIT_FSIZE, 0);
    {
        struct rlimit core = {0, 0};
        setrlimit(RLIMIT_CORE, &core);
    }

    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        fprintf(stderr, "ojruns: PR_SET_NO_NEW_PRIVS failed: %s\n", strerror(errno));
        return 126;
    }

    /* 2) seccomp：编译阶段跳过（编译器需要 fork） */
    if (!getenv("HYWOJ_NO_SECCOMP")) {
        struct sock_filter filter[] = {
            /* 0 */ BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
            /* 1 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
            /* 2 */ BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),  /* 非 x86_64 直接杀 */
            /* 3 */ BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
            /* 4 */ BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, X32_SYSCALL_BIT, 5, 0),
            /* 5 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone, 4, 0),
            /* 6 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_fork, 3, 0),
            /* 7 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_vfork, 2, 0),
            /* 8 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone3, 1, 0),
            /* 9 */ BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
            /* 10 */ BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_TRAP),   /* 命中：SIGSYS（含 x32） */
        };
        struct sock_fprog prog = {
            .len = (unsigned short)(sizeof(filter) / sizeof(filter[0])),
            .filter = filter,
        };
#ifdef SYS_seccomp
        if (syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, 0, &prog) != 0) {
#else
        if (prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog) != 0) {
#endif
            fprintf(stderr, "ojruns: seccomp filter failed: %s\n", strerror(errno));
            return 126;
        }
    }

    execv(argv[1], &argv[1]);
    fprintf(stderr, "ojruns: execv %s failed: %s\n", argv[1], strerror(errno));
    return 127;
}
