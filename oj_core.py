# -*- coding: utf-8 -*-
"""hywOJ 核心模块 v2（兼容入口）。

实际实现已拆分到 ojcore/ 包：common / users / problems / judge / content / contests / admin。
本文件仅把所有名字原样再导出，`import oj_core as core` 的用法保持不变。
"""
import types as _types

import ojcore as _impl

for _n in dir(_impl):
    if _n.startswith("__"):
        continue
    _v = getattr(_impl, _n)
    if isinstance(_v, _types.ModuleType):
        continue
    globals()[_n] = _v
del _n, _v, _types, _impl


if __name__ == "__main__":
    init_db()
    seed_demo()
    print("数据库初始化完成:", DB_PATH)
    print("运行配置:", PORTABLE_CONFIG)
