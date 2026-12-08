# -*- coding: utf-8 -*-
"""tc05 · 甲路：Tc90 门槛未过，同事务拒写出模冷却主行与硫变挂靠边。

纪律：本文件在实现前必须连续见红。
失败测甲 = 冷却主行在而 Tc90 仍未过、硫变挂靠边键仍停在未过档。
"""
from __future__ import annotations

import pytest

from db import connect
from services import cools_svc, rheos_svc
from services import cure_gate


def _rheo(batch_no: str, tc90: float, rheo_no: str | None = None):
    return rheos_svc.create_item(
        {
            "rheo_no": rheo_no or f"RHEO-{batch_no}",
            "batch_no": batch_no,
            "tc90_s": tc90,
            "status": "未记",
            "note": "tc05-jia",
        },
        "dispatcher",
    )


def _cool_payload(batch_no: str, cool_no: str | None = None):
    return {
        "cool_no": cool_no or f"COOL-{batch_no}",
        "batch_no": batch_no,
        "exit_c": 88.0,
        "status": "降温中",
        "note": "tc05-jia",
    }


def test_below_threshold_rejects_cool_write():
    """门槛未过：冷却写口必须 ValueError 拒写，正式台账零增。"""
    _rheo("BATC-JIA-01", cure_gate.TC90_GATE_SECONDS - 0.1)
    before = len(cools_svc.list_items(500))
    with pytest.raises(ValueError) as ei:
        cools_svc.create_item(_cool_payload("BATC-JIA-01"), "dispatcher")
    msg = str(ei.value)
    # 拒因须落在硫变详情：带门槛/硫变/Tc90 字样与批号
    assert "Tc90" in msg or "tc90" in msg
    assert "BATC-JIA-01" in msg
    assert len(cools_svc.list_items(500)) == before


def test_below_threshold_keeps_rheo_gate_unraised():
    """拒写后门槛态不得被抬升，硫变挂靠边仍停在未过档。"""
    r = _rheo("BATC-JIA-02", 10.0)
    with pytest.raises(ValueError):
        cools_svc.create_item(_cool_payload("BATC-JIA-02"), "dispatcher")
    again = rheos_svc.get_item(r["id"])
    assert again["status"] == "未记"
    verdict = cure_gate.tc90_gate_for_batch("BATC-JIA-02")
    assert verdict["passed"] is False
    assert verdict["gate_state"] == "未过"
    assert verdict["tc90_s"] == 10.0


def test_passing_threshold_writes_cool_with_link_edge():
    """门槛过关：同事务写主行 + 硫变挂靠边（rheo_no/gate_state 双写）。"""
    r = _rheo("BATC-JIA-03", cure_gate.TC90_GATE_SECONDS + 5.0)
    item = cools_svc.create_item(_cool_payload("BATC-JIA-03"), "dispatcher")
    assert item["batch_no"] == "BATC-JIA-03"
    assert item["gate_state"] == "过关"
    assert item["rheo_no"] == r["rheo_no"]
    verdict = cure_gate.tc90_gate_for_batch("BATC-JIA-03")
    assert verdict["passed"] is True
    assert verdict["gate_state"] == "过关"


def test_missing_rheo_point_is_rejected():
    """完全没有硫变读点的批号同样禁开冷却写口。"""
    with pytest.raises(ValueError) as ei:
        cools_svc.create_item(_cool_payload("BATC-JIA-NO-RHEO"), "dispatcher")
    assert "硫变" in str(ei.value)


def test_http_layer_rejects_with_reason_and_400(dispatcher_cookie):
    """HTTP 同拒：POST /api/cools 门槛未过回 400，拒因随包返回。"""
    from http_core import handle

    _rheo("BATC-JIA-04", 12.0)
    st, body, ct, *_ = handle(
        "POST", "/api/cools", _cool_payload("BATC-JIA-04"), dispatcher_cookie, {}
    )
    assert st == 400
    import json

    err = json.loads(body.decode("utf-8"))["error"]
    assert "Tc90" in err or "tc90" in err
    # 台账零改
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM demold_cool WHERE batch_no=?", ("BATC-JIA-04",)
        ).fetchone()["c"]
    assert n == 0


def test_http_layer_allows_passing(dispatcher_cookie):
    from http_core import handle

    _rheo("BATC-JIA-05", cure_gate.TC90_GATE_SECONDS + 1.0)
    st, body, ct, *_ = handle(
        "POST", "/api/cools", _cool_payload("BATC-JIA-05"), dispatcher_cookie, {}
    )
    assert st == 200
    import json

    item = json.loads(body.decode("utf-8"))["item"]
    assert item["gate_state"] == "过关"


def test_cross_table_double_write_reconciles():
    """门槛主表（rheometer_point）与冷却边（demold_cool）跨表双写账实对账。"""
    _rheo("BATC-JIA-06", cure_gate.TC90_GATE_SECONDS + 2.0, rheo_no="RHEO-LINK-06")
    cools_svc.create_item(_cool_payload("BATC-JIA-06", cool_no="COOL-LINK-06"), "dispatcher")
    with connect() as conn:
        row = conn.execute(
            """
            SELECT c.batch_no, c.rheo_no, c.gate_state, r.tc90_s, r.rheo_no AS r_no
              FROM demold_cool c
              JOIN rheometer_point r ON r.batch_no = c.batch_no
             WHERE c.batch_no = ?
            """,
            ("BATC-JIA-06",),
        ).fetchone()
    assert row is not None
    assert row["gate_state"] == "过关"
    assert row["rheo_no"] == row["r_no"] == "RHEO-LINK-06"
    assert row["tc90_s"] >= cure_gate.TC90_GATE_SECONDS


def test_second_demold_same_batch_rejected_single_thread():
    """同批双出模：第二路即使门槛已过也拒（一批只准一条正式冷却主行）。"""
    _rheo("BATC-JIA-07", cure_gate.TC90_GATE_SECONDS + 1.0)
    cools_svc.create_item(_cool_payload("BATC-JIA-07", cool_no="COOL-A"), "dispatcher")
    with pytest.raises(ValueError):
        cools_svc.create_item(_cool_payload("BATC-JIA-07", cool_no="COOL-B"), "dispatcher")
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM demold_cool WHERE batch_no=?", ("BATC-JIA-07",)
        ).fetchone()["c"]
    assert n == 1


def test_rollback_leaves_no_partial_edge_rows():
    """拒写事务回滚：不得留下挂靠边/审计等半行。"""
    _rheo("BATC-JIA-08", 3.0)
    with pytest.raises(ValueError):
        cools_svc.create_item(_cool_payload("BATC-JIA-08"), "dispatcher")
    with connect() as conn:
        cool_n = conn.execute(
            "SELECT COUNT(*) c FROM demold_cool WHERE batch_no=?", ("BATC-JIA-08",)
        ).fetchone()["c"]
        audit_n = conn.execute(
            "SELECT COUNT(*) c FROM audit_log WHERE table_name='demold_cool' AND detail LIKE '%BATC-JIA-08%'"
        ).fetchone()["c"]
    assert cool_n == 0
    assert audit_n == 0
