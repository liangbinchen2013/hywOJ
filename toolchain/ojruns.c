/*
 * ojruns —— hywOJ 评测执行器（seccomp 进程创建拦截）
 *
 * 用法：ojruns <程序> [参数...]
 *
 * 在 exec 目标程序之前装一个 seccomp 过滤器：拒绝 fork / vfork / clone / clone3。
 * 之后程序只要尝试创建任何新进程（或线程），内核会立刻向它发 SIGSYS 把它打死，
 * 于是 OJ 侧就能拿到确定的「-SIGSYS」退出状态，记录下来并判 RE；
 * 不会再出现「毫秒级 fork 后立刻退出、采样抓不到」的漏判。
 *
 * 传输/编译：
 *   gcc -O2 -o toolchain/ojruns toolchain/ojruns.c
 * （没有可执行文件时 oj_sandbox 会自动退回「只采样、不拦截」模式）
 */
#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <linux/audit.h>

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: ojruns <program> [args...]\n");
        return 127;
    }

    struct sock_filter filter[] = {
        /* 0 */ BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        /* 1 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        /* 2 */ BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),   /* 非 x86_64 直接放行 */
        /* 3 */ BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        /* 4 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone, 4, 0),
        /* 5 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_fork, 3, 0),
        /* 6 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_vfork, 2, 0),
        /* 7 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone3, 1, 0),
        /* 8 */ BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
        /* 9 */ BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_TRAP),    /* 命中：SIGSYS */
    };
    struct sock_fprog prog = {
        .len = (unsigned short)(sizeof(filter) / sizeof(filter[0])),
        .filter = filter,
    };

    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        fprintf(stderr, "ojruns: PR_SET_NO_NEW_PRIVS failed: %s\n", strerror(errno));
        return 126;
    }
#ifdef SYS_seccomp
    if (syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, 0, &prog) != 0) {
#else
    if (prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog) != 0) {
#endif
        fprintf(stderr, "ojruns: seccomp filter failed: %s\n", strerror(errno));
        return 126;
    }

    execv(argv[1], &argv[1]);
    fprintf(stderr, "ojruns: execv %s failed: %s\n", argv[1], strerror(errno));
    return 127;
}
