# -*- coding: utf-8 -*-
"""tc05 · 乙路：物化旁路诱惑测试——影子冷却票必须不存在，未过意图只能沉只读归档。

纪律：本文件在实现前必须连续见红。
失败测乙 = 均匀依赖区齐套对账把未过出模误涂成可测假绿。
禁止门槛未过冒充可冷读轨。
"""
from __future__ import annotations

import pytest

from db import connect
from services import balances_svc, cools_svc, rheos_svc, unifys_svc
from services import cure_gate


def _rheo(batch_no: str, tc90: float):
    return rheos_svc.create_item(
        {"rheo_no": f"RHEO-{batch_no}", "batch_no": batch_no, "tc90_s": tc90,
         "status": "未记", "note": "tc05-yi"},
        "dispatcher",
    )


def _cool(batch_no: str):
    return {
        "cool_no": f"COOL-{batch_no}", "batch_no": batch_no, "exit_c": 80.0,
        "status": "降温中", "note": "tc05-yi",
    }


def _uni(batch_no: str):
    return {
        "uni_no": f"UNI-{batch_no}", "batch_no": batch_no, "rfv": 6.5,
        "status": "待测", "note": "tc05-yi",
    }


def _bal(batch_no: str):
    return {
        "bal_no": f"BAL-{batch_no}", "batch_no": batch_no, "gram_mm": 120.0,
        "status": "未测", "note": "tc05-yi",
    }


def test_no_shadow_tables_exist():
    """物化旁路两轨影子票：库里根本不许存在影子冷却表/意图表。"""
    with connect() as conn:
        names = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            ).fetchall()
        }
    forbidden = [n for n in names if any(
        k in n.lower() for k in ("shadow", "intent", "staging", "pending_cool", "ghost", "yingzi")
    )]
    assert forbidden == []


def test_below_threshold_intent_sinks_readonly_only():
    """未过出模意图：冷却台账零改，没有任何可冷读轨替代正式行。"""
    _rheo("BATC-YI-01", 11.0)
    with pytest.raises(ValueError):
        cools_svc.create_item(_cool("BATC-YI-01"), "dispatcher")
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM demold_cool WHERE batch_no=?", ("BATC-YI-01",)
        ).fetchone()["c"]
    assert n == 0
    # 门闩只读物：意图被记录为“未过”判定，而不是可冷资源
    verdict = cure_gate.tc90_gate_for_batch("BATC-YI-01")
    assert verdict["passed"] is False
    assert verdict["gate_state"] == "未过"
    assert cure_gate.coolable_batches() == [] or "BATC-YI-01" not in cure_gate.coolable_batches()


def test_uniformity_dependency_cannot_fake_green():
    """失败测乙核心：未过出模不得被均匀依赖区齐套对账涂成可测假绿。"""
    _rheo("BATC-YI-02", 9.0)
    with pytest.raises(ValueError):
        cools_svc.create_item(_cool("BATC-YI-02"), "dispatcher")

    # 均匀性写口必须拒：冷却集合为空
    with pytest.raises(ValueError) as ei:
        unifys_svc.create_item(_uni("BATC-YI-02"), "dispatcher")
    assert "冷却" in str(ei.value)

    # 依赖区齐套对账必须报假绿风险位为阻断，而不是 ok
    dep = cure_gate.dependency_for_batch("BATC-YI-02")
    assert dep["coolable"] is False
    assert dep["uniformity_allowed"] is False
    assert dep["balance_allowed"] is False
    assert any("Tc90" in b or "硫变" in b or "冷却" in b for b in dep["blockers"])


def test_snapshot_cool_set_excludes_below_threshold_batches():
    """联读快照的可冷集合：未过批不得混入。"""
    _rheo("BATC-YI-03-BAD", 5.0)
    _rheo("BATC-YI-03-OK", cure_gate.TC90_GATE_SECONDS + 3.0)
    cools_svc.create_item(_cool("BATC-YI-03-OK"), "dispatcher")
    snap = cure_gate.snapshot("BATC-YI-03-BAD")
    cool_set = {c["batch_no"] for c in snap["pages"]["cools"]}
    assert "BATC-YI-03-BAD" not in cool_set
    gate = snap["gate"]
    bad = next(g for g in gate["tc90_gates"] if g["batch_no"] == "BATC-YI-03-BAD")
    ok = next(g for g in gate["tc90_gates"] if g["batch_no"] == "BATC-YI-03-OK")
    assert bad["passed"] is False and bad["gate_state"] == "未过"
    assert ok["passed"] is True and ok["gate_state"] == "过关"


def test_promotion_then_uniformity_reads_passed_set():
    """升正后（门槛过关且正式冷却行在）均匀改读过关集合，才放行。"""
    _rheo("BATC-YI-04", cure_gate.TC90_GATE_SECONDS + 4.0)
    # 升正前无冷却：均匀仍拒
    with pytest.raises(ValueError):
        unifys_svc.create_item(_uni("BATC-YI-04"), "dispatcher")
    cools_svc.create_item(_cool("BATC-YI-04"), "dispatcher")
    uni = unifys_svc.create_item(_uni("BATC-YI-04"), "dispatcher")
    assert uni["batch_no"] == "BATC-YI-04"
    dep = cure_gate.dependency_for_batch("BATC-YI-04")
    assert dep["coolable"] is True
    assert dep["uniformity_allowed"] is True


def test_balance_not_prehung_without_cool_and_uniformity():
    """动平衡不准预挂：冷却/均匀缺任一即拒。"""
    _rheo("BATC-YI-05", cure_gate.TC90_GATE_SECONDS + 1.0)
    with pytest.raises(ValueError):
        balances_svc.create_item(_bal("BATC-YI-05"), "dispatcher")
    cools_svc.create_item(_cool("BATC-YI-05"), "dispatcher")
    # 只过冷却、均匀缺：仍拒
    with pytest.raises(ValueError):
        balances_svc.create_item(_bal("BATC-YI-05"), "dispatcher")
    unifys_svc.create_item(_uni("BATC-YI-05"), "dispatcher")
    bal = balances_svc.create_item(_bal("BATC-YI-05"), "dispatcher")
    assert bal["batch_no"] == "BATC-YI-05"
    assert cure_gate.dependency_for_batch("BATC-YI-05")["balance_allowed"] is True


def test_latest_rheo_point_wins_and_lower_resets_gate():
    """同批后补一条更低读点：门槛态重新落未过，冷却写口随之关闭。"""
    _rheo("BATC-YI-06", cure_gate.TC90_GATE_SECONDS + 10.0)
    assert cure_gate.tc90_gate_for_batch("BATC-YI-06")["passed"] is True
    rheos_svc.create_item(
        {"rheo_no": "RHEO-BATC-YI-06-2", "batch_no": "BATC-YI-06", "tc90_s": 1.0,
         "status": "未记", "note": "retest-low"},
        "dispatcher",
    )
    verdict = cure_gate.tc90_gate_for_batch("BATC-YI-06")
    assert verdict["passed"] is False
    with pytest.raises(ValueError):
        cools_svc.create_item(_cool("BATC-YI-06"), "dispatcher")


def test_rejected_intent_creates_no_formal_or_shadow_row_anywhere():
    """被拒意图不得在任何业务表留下行（含审计以外的旁路痕迹）。"""
    _rheo("BATC-YI-07", 2.0)
    with pytest.raises(ValueError):
        cools_svc.create_item(_cool("BATC-YI-07"), "dispatcher")
    with connect() as conn:
        for table in ("demold_cool", "uniformity_check", "balance_recheck"):
            n = conn.execute(
                f"SELECT COUNT(*) c FROM {table} WHERE batch_no=?", ("BATC-YI-07",)
            ).fetchone()["c"]
            assert n == 0, table


def test_http_uniformity_rejects_below_threshold_chain(dispatcher_cookie):
    """HTTP 全链：未过批在 /api/unifys 同样被拒，不返回假绿 200。"""
    import json

    from http_core import handle

    _rheo("BATC-YI-08", 4.0)
    with pytest.raises(ValueError):
        cools_svc.create_item(_cool("BATC-YI-08"), "dispatcher")
    st, body, *_ = handle(
        "POST", "/api/unifys", _uni("BATC-YI-08"), dispatcher_cookie, {}
    )
    assert st == 400
    assert "冷却" in json.loads(body.decode("utf-8"))["error"]
