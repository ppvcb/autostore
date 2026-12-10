# -*- coding: utf-8 -*-
"""user — the USER role: the Telegram user panel and the mini-app web."""
import os
import sys

_PRODUCT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(os.path.dirname(_PRODUCT_DIR))

for _d in ("core", "admin", "user"):
    _p = os.path.join(_PRODUCT_DIR, _d)
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)
if _PRODUCT_DIR not in sys.path:
    sys.path.insert(0, _PRODUCT_DIR)
