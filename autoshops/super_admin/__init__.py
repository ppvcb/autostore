# -*- coding: utf-8 -*-
"""super_admin — the SUPER ADMIN role: the business control room.

It manages every PRODUCT from one place: the packages (plans), who holds
which one, the support chat with the admins, the clients whose own bot
the Super Admin runs (tenants), and the resource monitor that meters the
quota.
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SHARED = os.path.join(_ROOT, "shared")
if os.path.isdir(_SHARED) and _SHARED not in sys.path:
    sys.path.insert(0, _SHARED)

_BOTS = os.path.join(_ROOT, "bots")
if os.path.isdir(_BOTS):
    for _name in os.listdir(_BOTS):
        _p = os.path.join(_BOTS, _name)
        if os.path.isdir(_p) and _p not in sys.path:
            sys.path.insert(0, _p)

import paths  # noqa: E402,F401  (every product's folders on sys.path)
