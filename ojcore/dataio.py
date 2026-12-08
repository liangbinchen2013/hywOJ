# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：数据快照导入 / 导出（整份 data/ 的 zip 包）。

导入：来自 upstream 的「管理面板 · 数据导入」功能，仅超管可用：上传本站导出的 zip 快照，
解压校验后整体替换 data/ 目录；旧数据移到 data_backup_<时间>。
导出：管理面板「保存 OJ 快照」，把 data/ 打成 hywoj_data_YYYY-MM-DD.zip（结构与导入包一致）。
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
# 解压后总量上限（GB），0 = 不限制：整站数据包有多大取决于服务器上原有数据量，
# 写死上限只会让「自己的数据导不回去」。需要收紧时设 HYWOJ_IMPORT_MAX_GB。
IMPORT_MAX_UNZIP = int(os.environ.get("HYWOJ_IMPORT_MAX_GB", "0") or 0) * GB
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
        if IMPORT_MAX_UNZIP and total > IMPORT_MAX_UNZIP:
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


# ===================== 数据快照导出（打包 data/ 供下载） =====================
# 管理面板「保存 OJ 快照」用：把 data/ 打成 hywoj_data_YYYY-MM-DD.zip，包内结构
# 与「数据导入」完全一致（data/oj.db + data/problems/ + data/users/…），
# 因此同一份包既能在别的服务器上导入，也能直接解压查看。
SNAPSHOT_DIR = RUN_DIR / "snapshots"
SNAPSHOT_KEEP = 3                       # 服务器上最多保留几份快照（只保留最近生成的）
_SQLITE_SIDE = ("oj.db-wal", "oj.db-shm", "oj.db-journal")
_WIN_BAD = set('<>:"|?*')
_WIN_RESERVED = ({"con", "prn", "aux", "nul"}
                 | {"com%d" % i for i in range(1, 10)}
                 | {"lpt%d" % i for i in range(1, 10)})


def snapshot_filename(when=None):
    """快照文件名：hywoj_data_YYYY-MM-DD.zip（按本地日期）。"""
    return "hywoj_data_" + time.strftime("%Y-%m-%d", time.localtime(when or time.time())) + ".zip"


def _zip_part_ok(name):
    """单个路径片段能否安全解压到 Windows（用户常把包下载到本地）。"""
    if not name or name in (".", ".."):
        return False
    if any((c in _WIN_BAD) or ord(c) < 32 for c in name):
        return False
    if name[-1] in ". ":
        return False
    return name.split(".")[0].lower() not in _WIN_RESERVED


def _snapshot_entries():
    """列出要打包的 (磁盘路径, zip 内相对路径, 大小)，顺带记录被跳过的条目。

    目录也会作为条目返回（大小为 0），这样空的 problems/、users/ 以及空的
    题目/用户子目录都能在包里保留下来 —— 导入端要求 problems/ 必须存在。
    数据库本体不走普通文件复制（WAL 下直接拷 oj.db 可能少掉已提交事务），
    由 _backup_db() 用 SQLite 在线备份生成一致副本后单独写进包里。
    """
    entries, skipped = [], []
    if not DATA.exists():
        return entries, skipped
    live_db = (DATA / "oj.db").resolve()
    for root, dirs, files in os.walk(DATA):
        rootp = Path(root)
        keep_dirs = []
        for d in sorted(dirs):
            if _zip_part_ok(d):
                keep_dirs.append(d)
                entries.append((rootp / d, (rootp / d).relative_to(DATA).as_posix() + "/", 0))
            else:
                skipped.append((rootp / d).relative_to(DATA).as_posix() + "/")
        dirs[:] = keep_dirs
        for fn in sorted(files):
            p = rootp / fn
            rel = p.relative_to(DATA).as_posix()
            if (not _zip_part_ok(fn)) or rel in _SQLITE_SIDE or fn.endswith(".part"):
                skipped.append(rel)
                continue
            try:
                if p.resolve() == live_db:
                    continue          # 由在线备份替代，不算跳过
                sz = p.stat().st_size
            except OSError:
                skipped.append(rel)
                continue
            entries.append((p, rel, sz))
    return entries, skipped


def _backup_db(dest):
    """把 data/oj.db 用 SQLite 在线备份成一致副本（可安全覆盖正在写入的库）。"""
    src_path = DATA / "oj.db"
    if not src_path.is_file():
        return 0
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        dest.unlink()
    except OSError:
        pass
    src = sqlite3.connect(str(src_path), timeout=30)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()
    return dest.stat().st_size


def build_data_snapshot(zip_path, progress=None):
    """把 data/ 打包成快照 zip。返回统计 dict；失败抛异常并清掉半成品。"""
    def say(pct, text):
        if progress:
            try:
                progress(int(pct), str(text))
            except Exception:
                pass

    zpath = Path(zip_path)
    zpath.parent.mkdir(parents=True, exist_ok=True)
    tmp = zpath.with_name(zpath.name + ".part")
    try:
        tmp.unlink()
    except OSError:
        pass

    say(2, "准备快照…")
    entries, skipped = _snapshot_entries()
    total = sum(sz for _, _, sz in entries)
    db_tmp = SNAPSHOT_DIR / ".oj.db.snapshot"
    say(5, "备份数据库（在线备份，不影响正常使用）…")
    try:
        db_size = _backup_db(db_tmp)
    except Exception as e:
        raise ValueError("数据库备份失败：%s" % e)

    done = 0
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            if db_size:
                zf.write(db_tmp, "data/oj.db")
            say(8, "打包数据文件…")
            for idx, (p, rel, sz) in enumerate(entries, 1):
                zf.write(p, "data/" + rel)
                done += sz
                if idx == len(entries) or idx % 20 == 0:
                    say(8 + 88 * (done / total if total else 1),
                        "打包中 %d/%d（%.0f MB）" % (idx, len(entries), done / 1048576))
        os.replace(str(tmp), str(zpath))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    finally:
        try:
            db_tmp.unlink()
        except OSError:
            pass

    say(98, "整理快照目录…")
    prune_snapshots()
    zip_size = zpath.stat().st_size
    say(100, "快照已生成")
    n_dirs = sum(1 for _, rel, _ in entries if rel.endswith("/"))
    return {"zip_path": str(zpath), "filename": zpath.name,
            "zip_mb": zip_size / 1048576, "raw_mb": total / 1048576,
            "db_mb": db_size / 1048576,
            "files": len(entries) - n_dirs + (1 if db_size else 0),
            "dirs": n_dirs, "skipped": skipped}


def prune_snapshots(keep=SNAPSHOT_KEEP):
    """只保留最近生成的 N 份快照；顺手清掉超过一天没动过的 .part 残留。"""
    try:
        if not SNAPSHOT_DIR.exists():
            return
        now = time.time()
        for p in SNAPSHOT_DIR.iterdir():
            if p.name.endswith(".part") and now - p.stat().st_mtime > 86400:
                try:
                    p.unlink()
                except OSError:
                    pass
        zips = sorted([p for p in SNAPSHOT_DIR.glob("hywoj_data_*.zip") if p.is_file()],
                      key=lambda x: x.stat().st_mtime, reverse=True)
        for old in zips[max(0, int(keep)):]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass
