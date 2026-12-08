# -*- coding: utf-8 -*-
"""hywOJ core package: 对外接口与拆分前完全一致（由 oj_core.py 再导出）。"""
import types as _types

from . import common, users, problems, judge, content, contests, admin, dataio, messages

for _m in (common, users, problems, judge, content, contests, admin, dataio, messages):
    for _n in dir(_m):
        if _n.startswith("__"):
            continue
        _v = getattr(_m, _n)
        if isinstance(_v, _types.ModuleType):
            continue
        globals()[_n] = _v
del _m, _n, _v, _types
