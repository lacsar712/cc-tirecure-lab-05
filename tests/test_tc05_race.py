# -*- coding: utf-8 -*-
"""tc05 · 争用：Tc90 门槛处同批双出模并发抢写，只准一路成。

纪律：本文件在实现前必须连续见红。
门闩必须在同事务内完成“判门槛 → 占批 → 写主行/挂靠边”，靠唯一约束兜底。
"""
from __future__ import annotations

import threading

import pytest

from db import connect
from services import cools_svc, rheos_svc
from services import cure_gate


def _rheo(batch_no: str, tc90: float):
    rheos_svc.create_item(
        {"rheo_no": f"RHEO-{batch_no}", "batch_no": batch_no, "tc90_s": tc90,
         "status": "未记", "note": "tc05-race"},
        "dispatcher",
    )


def _cool(batch_no: str, seq: str):
    return {
        "cool_no": f"COOL-{batch_no}-{seq}", "batch_no": batch_no, "exit_c": 77.0,
        "status": "降温中", "note": f"race-{seq}",
    }


def _run_concurrent(batch_no: str, workers: int):
    barrier = threading.Barrier(workers)
    outcomes: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker(seq: str):
        barrier.wait()
        try:
            cools_svc.create_item(_cool(batch_no, seq), "dispatcher")
            with lock:
                outcomes.append(("ok", seq))
        except ValueError:
            with lock:
                outcomes.append(("rej", seq))

    threads = [threading.Thread(target=worker, args=(str(i),)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return outcomes


def test_double_demold_race_only_one_wins():
    """双会话同批抢出模：恰一条正式主行，另一路带因被拒。"""
    _rheo("BATC-RACE-1", cure_gate.TC90_GATE_SECONDS + 1.0)
    outcomes = _run_concurrent("BATC-RACE-1", 2)
    assert len(outcomes) == 2
    assert sorted(s for s, _ in outcomes) == ["ok", "rej"]
    with connect() as conn:
        rows = conn.execute(
            "SELECT cool_no, gate_state, rheo_no FROM demold_cool WHERE batch_no=?",
            ("BATC-RACE-1",),
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["gate_state"] == "过关"
    assert rows[0]["rheo_no"] == "RHEO-BATC-RACE-1"


def test_five_way_demold_race_still_one_row():
    """加压：五路同抢，唯一约束兜底仍只成一路。"""
    _rheo("BATC-RACE-2", cure_gate.TC90_GATE_SECONDS + 2.0)
    outcomes = _run_concurrent("BATC-RACE-2", 5)
    assert sum(1 for s, _ in outcomes if s == "ok") == 1
    assert sum(1 for s, _ in outcomes if s == "rej") == 4
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM demold_cool WHERE batch_no=?", ("BATC-RACE-2",)
        ).fetchone()["c"]
    assert n == 1


def test_race_below_threshold_none_wins():
    """门槛未过批并发抢出模：两路全拒，台账零行，门槛态不抬。"""
    _rheo("BATC-RACE-3", 6.0)
    outcomes = _run_concurrent("BATC-RACE-3", 2)
    assert all(s == "rej" for s, _ in outcomes)
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM demold_cool WHERE batch_no=?", ("BATC-RACE-3",)
        ).fetchone()["c"]
    assert n == 0
    assert cure_gate.tc90_gate_for_batch("BATC-RACE-3")["gate_state"] == "未过"


def test_race_distinct_batches_both_succeed():
    """不同批并发互不误伤：各成一路。"""
    _rheo("BATC-RACE-4A", cure_gate.TC90_GATE_SECONDS + 1.0)
    _rheo("BATC-RACE-4B", cure_gate.TC90_GATE_SECONDS + 1.0)
    barrier = threading.Barrier(2)
    errors: list[Exception] = []

    def worker(batch_no: str):
        barrier.wait()
        try:
            cools_svc.create_item(_cool(batch_no, "X"), "dispatcher")
        except ValueError as e:  # pragma: no cover - 失败路径
            errors.append(e)

    t1 = threading.Thread(target=worker, args=("BATC-RACE-4A",))
    t2 = threading.Thread(target=worker, args=("BATC-RACE-4B",))
    t1.start(); t2.start()
    t1.join(); t2.join()
    assert errors == []
    with connect() as conn:
        for b in ("BATC-RACE-4A", "BATC-RACE-4B"):
            n = conn.execute(
                "SELECT COUNT(*) c FROM demold_cool WHERE batch_no=?", (b,)
            ).fetchone()["c"]
            assert n == 1, b


def test_unique_batch_index_exists():
    """库表写口须有 demold_cool(batch_no) 唯一索引兜底争用。"""
    with connect() as conn:
        indexes = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='demold_cool'"
        ).fetchall()
    assert indexes, "demold_cool 缺少索引"
    joined = " ".join((r["sql"] or "").upper() for r in indexes)
    assert "UNIQUE" in joined and "BATCH_NO" in joined
