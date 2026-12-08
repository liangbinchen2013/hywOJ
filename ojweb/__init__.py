# -*- coding: utf-8 -*-
"""hywOJ Web 层：对外接口与拆分前完全一致（由 oj_server.py 再导出）。"""
import types as _types

from . import (state, assets, jobs, base, helpers, uploads, dataimport, snapshot, routes_get, routes_post,
               routes_site, routes_content, routes_user, routes_problem, routes_contest, routes_admin)

from .base import HandlerBase
from .helpers import HelperMixin
from .uploads import UploadMixin
from .routes_get import GetRoutesMixin
from .routes_site import GetSiteRoutesMixin
from .routes_content import GetContentRoutesMixin
from .routes_user import GetUserRoutesMixin
from .routes_problem import GetProblemRoutesMixin
from .routes_contest import GetContestRoutesMixin
from .routes_admin import GetAdminRoutesMixin
from .routes_post import PostRoutesMixin


class Handler(GetRoutesMixin, GetSiteRoutesMixin, GetContentRoutesMixin, GetUserRoutesMixin,
             GetProblemRoutesMixin, GetContestRoutesMixin, GetAdminRoutesMixin,
             PostRoutesMixin, UploadMixin, HelperMixin, HandlerBase):
    pass


for _m in (state, assets, jobs, base, helpers, uploads, dataimport, snapshot, routes_get, routes_post,
           routes_site, routes_content, routes_user, routes_problem, routes_contest, routes_admin):
    for _n in dir(_m):
        if _n.startswith("__") or _n == "Handler":
            continue
        _v = getattr(_m, _n)
        if isinstance(_v, _types.ModuleType):
            continue
        globals()[_n] = _v
del _m, _n, _v, _types
