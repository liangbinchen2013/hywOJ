# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：数据快照导入（整体覆写 data/）。

来自 upstream 的「管理面板 · 数据导入」功能，仅超管可用：上传本站导出的 zip 快照，
解压校验后整体替换 data/ 目录；旧数据移到 data_backup_<时间>。
"""
import os, re, sqlite3, threading, time, zipfile, shutil
from pathlib import Path

from .common import *
from .judge import fail_stale_pending
from .users import invalidate_banned_cache, invalidate_ip_ban_cache
from . import contests as _contests

# ===================== 数据快照导入（整体覆写 data/） =====================
# 管理面板「数据导入」用：上传一份 .zip 快照（data/oj.db + data/problems/ + data/users/，
# 即「导出数据」得到的同款包），解压并校验通过后，整个 data/ 目录被直接换掉——
# 数据库、题目数据、用户目录一次到位，旧数据整体移到 data_backup_<时间> 备份。
# 导入期间 IMPORT_FLAG 置位，服务端会临时挡掉其它请求，避免读到半套数据。
IMPORT_FLAG = threading.Event()
IMPORT_MAX_UNZIP = int(os.environ.get("HYWOJ_IMPORT_MAX_GB", "20") or 20) * GB   # 解压后总量上限
IMPORT_MAX_FILES = int(os.environ.get("HYWOJ_IMPORT_MAX_FILES", "300000") or 300000)
IMPORT_REQUIRED_TABLES = ("users", "problems", "submissions")
IMPORT_KEEP_BACKUPS = 1          # 保留几份旧的 data_backup_*（0 = 不保留）


def _import_relname(name):
    """zip 成员名 → 规范化相对路径；绝对路径 / 盘符 / 上跳 / NUL 一律拒绝（返回 None）。"""
    raw = (name or "").replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or "\x00" in p for p in parts):
        return None
    return "/".join(parts)


def _import_members(infos):
    """挑出快照包里的数据文件，返回 [(zipinfo, 相对 data/ 的路径)]。

    兼容两种打包习惯：包里带 data/ 前缀（本项目的导出包），或直接把
    oj.db / problems / users 放在压缩包根目录。
    """
    rels = []
    for info in infos:
        rel = _import_relname(info.filename)
        if rel:
            rels.append((info, rel))
    prefix = None
    for _, rel in rels:
        if rel == "oj.db":
            prefix = ""
            break
        if rel.endswith("/oj.db"):
            prefix = rel[: -len("oj.db")]
            break
    if prefix is None:
        raise ValueError("压缩包里没有 oj.db，不像是本站导出的数据快照包")
    members, skipped = [], []
    for info, rel in rels:
        if prefix:
            if not rel.startswith(prefix):
                continue                      # 前缀外的内容（如 README、外层目录名）忽略
            rel = rel[len(prefix):]
        if not rel:
            continue
        top = rel.split("/")[0]
        if rel.count("/") <= 1 and (top in ("run", "static", "__pycache__") or top.endswith(".py")):
            skipped.append(rel)               # 代码/评测临时目录不属于数据
            continue
        members.append((info, rel))
    return members, skipped


def _validate_snapshot_db(db_file):
    """校验包内数据库：完整性 + 关键表是否齐全。返回各表行数。"""
    conn = sqlite3.connect(str(db_file))
    try:
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
        except sqlite3.DatabaseError as e:
            raise ValueError(f"包内 oj.db 无法读取：{e}")
        if not row or str(row[0]).lower() != "ok":
            raise ValueError(f"包内 oj.db 完整性校验失败：{row[0] if row else '无返回'}")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in IMPORT_REQUIRED_TABLES if t not in tables]
        if missing:
            raise ValueError("包内 oj.db 缺少关键表：" + "、".join(missing))
        counts = {}
        for t in ("users", "problems", "submissions", "problem_lists", "tickets",
                  "discussions", "articles", "contests", "private_conversations",
                  "private_messages", "user_blocks"):
            if t in tables:
                try:
                    counts[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                except sqlite3.DatabaseError:
                    counts[t] = -1
        return counts
    finally:
        conn.close()


def _reset_caches_after_import():
    """换库之后把进程内的短缓存清掉，否则封禁/咕值等还按旧库算。"""
    invalidate_banned_cache()
    invalidate_ip_ban_cache()
    _contests._GUZHI_REFRESH_TS = 0
    fail_stale_pending()          # 快照里若有「评测中」的提交，这次导入后永远不会再跑


def import_data_package(zip_path, progress=None):
    """用快照 zip 整体覆写 data/。成功返回统计 dict，失败抛 ValueError 且不动现有数据。

    progress(pct, text) 可选，用于管理面板显示进度。整个过程中只会出现两种状态：
    旧数据完好，或者新数据完好；中途失败会回滚到旧目录。
    """
    def say(pct, text):
        if progress:
            try:
                progress(int(pct), str(text))
            except Exception:
                pass

    zpath = Path(zip_path)
    if not zpath.exists() or zpath.stat().st_size <= 0:
        raise ValueError("没有收到有效的压缩包")
    ts = time.strftime("%Y%m%d_%H%M%S")
    staging_root = BASE / (".import_" + ts)
    staging = staging_root / "data"
    backup = BASE / ("data_backup_" + ts)
    say(2, "读取压缩包…")
    try:
        zf = zipfile.ZipFile(zpath)
    except zipfile.BadZipFile:
        raise ValueError("压缩包已损坏或不是 zip 格式（请上传导出的 .zip 原件）")
    try:
        members, skipped = _import_members(zf.infolist())
        if not members:
            raise ValueError("压缩包里没有任何数据文件")
        total = sum(i.file_size for i, _ in members)
        if total > IMPORT_MAX_UNZIP:
            raise ValueError(f"解压后约 {total / GB:.2f} GB，超过上限 {IMPORT_MAX_UNZIP / GB:.0f} GB")
        if len(members) > IMPORT_MAX_FILES:
            raise ValueError(f"文件数 {len(members)} 超过上限 {IMPORT_MAX_FILES}")
        say(4, f"解压 {len(members)} 个文件（{total / 1048576:.0f} MB）…")
        staging.mkdir(parents=True, exist_ok=True)
        got = 0
        for idx, (info, rel) in enumerate(members, 1):
            target = staging / rel
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            got += info.file_size
            if idx == len(members) or idx % 25 == 0:
                say(4 + 66 * (got / total if total else 1), f"解压中 {idx}/{len(members)}")
    except Exception:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise
    finally:
        zf.close()

    try:
        say(72, "校验包内数据库…")
        db_file = staging / "oj.db"
        if not db_file.is_file():
            raise ValueError("压缩包里缺少 oj.db")
        counts = _validate_snapshot_db(db_file)
        if not (staging / "problems").exists():
            raise ValueError("压缩包里缺少 problems/ 目录（题目与测试数据）")
        say(80, "替换现有数据…")
        moved = False
        if DATA.exists():
            try:
                os.replace(str(DATA), str(backup))
            except OSError as e:
                raise ValueError(f"旧数据无法移走（可能有进程占用）：{e}")
            moved = True
        try:
            os.replace(str(staging), str(DATA))
        except OSError as e:
            if moved:
                try:
                    os.replace(str(backup), str(DATA))   # 回滚，保持旧数据可用
                except OSError:
                    pass
            raise ValueError(f"新数据替换失败，已回滚：{e}")
        say(90, "迁移数据库结构…")
        try:
            # 快照可能来自旧版本：补齐本分支新增的列/表（幂等），失败不否定本次导入
            init_db()
        except Exception as e:
            print("[warn] 导入后数据库迁移失败:", e)
        say(92, "清理缓存…")
        try:                # 数据已经换好，缓存清理失败不该把这次导入报成失败
            _reset_caches_after_import()
        except Exception as e:
            print("[warn] 导入后清理缓存失败:", e)
        try:                                   # 只保留最近 N 份备份
            olds = sorted([p for p in BASE.glob("data_backup_*") if p.is_dir()])
            for old in olds[: max(0, len(olds) - IMPORT_KEEP_BACKUPS)]:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
        shutil.rmtree(staging_root, ignore_errors=True)
        try:
            zip_mb = zpath.stat().st_size / 1048576
        except OSError:
            zip_mb = 0
        say(100, "导入完成")
        return {"counts": counts, "files": len(members), "skipped": skipped,
                "unzip_mb": total / 1048576, "zip_mb": zip_mb,
                "backup": str(backup) if moved else ""}
    except Exception:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise
