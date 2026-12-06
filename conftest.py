# -*- coding: utf-8 -*-
"""保证从仓库根目录运行 pytest 时可以导入 backend 下的框架无关模块。"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
