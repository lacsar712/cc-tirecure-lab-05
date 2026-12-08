# -*- coding: utf-8 -*-
"""tc05 公共夹具：每个用例一个全新临时目录与 sqlite 库，彻底隔离 WAL 旁路文件。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

# 前端目录仅 html_bytes 用，测试不触网；给个默认值即可。
import os  # noqa: E402

os.environ.setdefault(
    "LAB_FRONTEND", str(Path(__file__).resolve().parents[1] / "frontend")
)


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path, monkeypatch):
    # 每用例独立数据目录：主库与 -wal/-shm 同生共死，杜绝跨用例锁残留。
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("TIRECURE_DATA", str(data_dir))

    import auth
    import db as db_mod

    # db 模块在 import 时已固化 DB_PATH，这里按新环境变量重绑。
    monkeypatch.setattr(db_mod, "DB_PATH", data_dir / "tirecure.sqlite3")
    monkeypatch.setattr(db_mod, "DATA", data_dir)

    auth._SESSIONS.clear()
    db_mod.ensure_db()
    from seed import seed_data

    seed_data()
    yield
    auth._SESSIONS.clear()


@pytest.fixture()
def dispatcher_cookie():
    import auth
    from session_util import COOKIE

    token = auth.login("dispatcher", "tirecure")
    assert token
    return {COOKIE: token}
