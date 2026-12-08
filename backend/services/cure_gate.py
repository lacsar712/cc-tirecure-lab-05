# -*- coding: utf-8 -*-
"""联读门闩 · 轮胎硫化台。

Tc90 门槛是出模冷却及其下游（均匀性测、动平衡复检）的唯一事实源：
- 同批取**最新一条**硫变读点（rheometer_point.id 最大）；
- tc90_s >= TC90_GATE_SECONDS 才判“过关”，否则“未过”；
- 未过则冷却写口同事务拒写，正式台账零行，无影子/旁路可冷读轨；
- 均匀性测只读“过关且已有正式冷却行”的集合，动平衡再叠加均匀齐套。
"""
from __future__ import annotations

import os
from typing import Any

from db import connect

# Tc90 门槛（秒）。可由环境变量覆盖，默认 30s；只读物，业务写口不得抬门槛态。
TC90_GATE_SECONDS = float(os.environ.get("TIRECURE_TC90_GATE", "30"))

GATE_PASSED = "过关"
GATE_BLOCKED = "未过"


def latest_rheo(conn, batch_no: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM rheometer_point WHERE batch_no=? ORDER BY id DESC LIMIT 1",
        (batch_no,),
    ).fetchone()
    return dict(row) if row else None


def _verdict(batch_no: str, rheo: dict[str, Any] | None) -> dict[str, Any]:
    if not rheo:
        return {
            "batch_no": batch_no,
            "passed": False,
            "gate_state": GATE_BLOCKED,
            "tc90_s": None,
            "rheo_no": None,
            "reason": "无硫变仪读点，Tc90 门槛未过",
        }
    tc90 = float(rheo["tc90_s"])
    passed = tc90 >= TC90_GATE_SECONDS
    return {
        "batch_no": batch_no,
        "passed": passed,
        "gate_state": GATE_PASSED if passed else GATE_BLOCKED,
        "tc90_s": tc90,
        "rheo_no": rheo.get("rheo_no"),
        "threshold_s": TC90_GATE_SECONDS,
        "reason": (
            f"Tc90={tc90:g}s ≥ 门槛 {TC90_GATE_SECONDS:g}s"
            if passed
            else f"Tc90={tc90:g}s < 门槛 {TC90_GATE_SECONDS:g}s，硫变读点未过，禁开冷却写口"
        ),
    }


def tc90_gate_for_batch(batch_no: str) -> dict[str, Any]:
    """某批的门槛判定（只读，不落任何表）。"""
    with connect() as conn:
        return _verdict(batch_no, latest_rheo(conn, batch_no))


def all_tc90_gates() -> list[dict[str, Any]]:
    """所有出现过硫变读点的批号，逐批给最新门槛态。"""
    with connect() as conn:
        batches = [
            r["batch_no"]
            for r in conn.execute(
                "SELECT DISTINCT batch_no FROM rheometer_point ORDER BY batch_no"
            ).fetchall()
        ]
        return [_verdict(b, latest_rheo(conn, b)) for b in batches]


def _has_row(conn, table: str, batch_no: str) -> bool:
    row = conn.execute(
        f"SELECT COUNT(*) c FROM {table} WHERE batch_no=?", (batch_no,)
    ).fetchone()
    return int(row["c"]) > 0


def gate_check(conn, batch_no: str) -> dict[str, Any]:
    """供写口在**同一连接/事务**内调用的门槛判定，避免跨连接读到旧态。"""
    return _verdict(batch_no, latest_rheo(conn, batch_no))


def assert_coolable(conn, batch_no: str) -> dict[str, Any]:
    """出模冷却写口门闩：未过直接 ValueError，调用方负责整体回滚。"""
    verdict = gate_check(conn, batch_no)
    if not verdict["passed"]:
        raise ValueError(
            f"出模冷却拒写：批号 {batch_no} 硫变 Tc90 门槛未过（{verdict['reason']}）"
        )
    if _has_row(conn, "demold_cool", batch_no):
        raise ValueError(
            f"出模冷却拒写：批号 {batch_no} 已有正式冷却主行，同批禁止双出模"
        )
    return verdict


def coolable_batches() -> list[str]:
    """当前可冷集合：门槛过关且尚无正式冷却主行的批号。"""
    with connect() as conn:
        gates = [
            _verdict(b, latest_rheo(conn, b))
            for b in [
                r["batch_no"]
                for r in conn.execute(
                    "SELECT DISTINCT batch_no FROM rheometer_point"
                ).fetchall()
            ]
        ]
        return [
            g["batch_no"]
            for g in gates
            if g["passed"] and not _has_row(conn, "demold_cool", g["batch_no"])
        ]


def assert_uniformity_allowed(conn, batch_no: str) -> None:
    """均匀性测门闩：必须门槛过关且已有正式冷却主行，冷却集合不得为空。"""
    verdict = gate_check(conn, batch_no)
    if not verdict["passed"]:
        raise ValueError(
            f"均匀性测拒写：批号 {batch_no} 硫变 Tc90 门槛未过，冷却集合为空"
        )
    if not _has_row(conn, "demold_cool", batch_no):
        raise ValueError(
            f"均匀性测拒写：批号 {batch_no} 无正式出模冷却行，冷却集合为空"
        )


def assert_balance_allowed(conn, batch_no: str) -> None:
    """动平衡复检门闩：冷却与均匀齐套后才准预挂。"""
    assert_uniformity_allowed(conn, batch_no)
    if not _has_row(conn, "uniformity_check", batch_no):
        raise ValueError(
            f"动平衡复检拒挂：批号 {batch_no} 均匀性测未齐套，不准预挂"
        )


def dependency_for_batch(batch_no: str) -> dict[str, Any]:
    """均匀依赖区齐套对账：明确给可冷/可均匀/可动平衡三态与阻断文案，杜绝假绿。"""
    with connect() as conn:
        verdict = gate_check(conn, batch_no)
        cool_row = _has_row(conn, "demold_cool", batch_no)
        uni_row = _has_row(conn, "uniformity_check", batch_no)
        bal_row = _has_row(conn, "balance_recheck", batch_no)
    blockers: list[str] = []
    if not verdict["passed"]:
        blockers.append(f"硫变 Tc90 门槛未过（{verdict['reason']}），冷却徽不亮")
    coolable = bool(verdict["passed"])
    uniformity_allowed = coolable and cool_row
    if coolable and not cool_row:
        blockers.append("正式出模冷却主行缺失，均匀性测冷却集合为空")
    balance_allowed = uniformity_allowed and uni_row
    if uniformity_allowed and not uni_row:
        blockers.append("均匀性测未齐套，动平衡不准预挂")
    return {
        "batch_no": batch_no,
        "gate": verdict,
        "coolable": coolable,
        "cool_row": cool_row,
        "uniformity_allowed": uniformity_allowed,
        "uniformity_row": uni_row,
        "balance_allowed": balance_allowed,
        "balance_row": bal_row,
        "blockers": blockers,
    }


def snapshot(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        packs = {
        "greens": conn.execute("SELECT * FROM green_tire ORDER BY id DESC LIMIT 8").fetchall(),
        "batches": conn.execute("SELECT * FROM cure_batch ORDER BY id DESC LIMIT 8").fetchall(),
        "curves": conn.execute("SELECT * FROM press_curve ORDER BY id DESC LIMIT 8").fetchall(),
        "rheos": conn.execute("SELECT * FROM rheometer_point ORDER BY id DESC LIMIT 8").fetchall(),
        "cools": conn.execute("SELECT * FROM demold_cool ORDER BY id DESC LIMIT 8").fetchall(),
        "unifys": conn.execute("SELECT * FROM uniformity_check ORDER BY id DESC LIMIT 8").fetchall(),
        "balances": conn.execute("SELECT * FROM balance_recheck ORDER BY id DESC LIMIT 8").fetchall(),
        "certs": conn.execute("SELECT * FROM cure_cert ORDER BY id DESC LIMIT 8").fetchall(),
        }
        rheo_batches = [
            r["batch_no"]
            for r in conn.execute("SELECT DISTINCT batch_no FROM rheometer_point").fetchall()
        ]
        gates = [_verdict(b, latest_rheo(conn, b)) for b in rheo_batches]
    out = {k: [dict(r) for r in rows] for k, rows in packs.items()}
    checks = []
    for k, rows in out.items():
        ok = bool(rows)
        checks.append({
            "title": k,
            "ok": ok,
            "detail": ("已有记录" if ok else "尚无记录") + (f" · 引用={ref}" if ref else ""),
        })
    # 门槛门闩检查：未过批一律阻断态，联读页不允许假绿。
    for g in gates:
        checks.append({
            "title": f"tc90:{g['batch_no']}",
            "ok": bool(g["passed"]),
            "detail": f"{g['gate_state']} · {g['reason']}",
        })
    from services.rules import rules_bundle
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "gate": {
            "threshold_s": TC90_GATE_SECONDS,
            "tc90_gates": gates,
            "coolable_batches": [g["batch_no"] for g in gates if g["passed"]],
        },
        "readiness": {
            "summary_zh": "联读齐套概览（Tc90 门闩已钉：未过批冷却徽不亮、冷却集合为空）",
            "checks": checks,
        },
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            items.append({"kind": "缺册" if not c["title"].startswith("tc90:") else "门槛未过",
                          "ref": c["title"], "text": c["detail"]})
    from services.rules import all_rule_entries
    for e in all_rule_entries():
        if e.get("status") in {"草稿", "试硫", "试排", "试压", "试灰", "试酸", "失败"}:
            items.append({"kind": "规则提示", "ref": e["slug"], "text": e["hint"]})
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    t = triage()
    from services.rules import rules_bundle
    return {"title": '轮胎硫化台', "triage": t, "chain": '生胎入模 → 硫化批 → 温压曲线 → 硫变仪读点 → 出模冷却 → 均匀性测 → 动平衡复检 → 出厂硫化签', "rules": rules_bundle()}
