#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tc90 门槛并发双请求：双会话同批抢出模，验收“只成一路”。

用法（对运行中的轮胎硫化台打真实 HTTP）：
    python3 scripts/race_tc05_tc90_cool.py --base http://127.0.0.1:14400 \
        --batch BATC-RACE-HTTP --tc90 33

不传 --base 时走进程内直连（CI/无服务环境可用，TIRECURE_DATA 指向测试库）。
两会话各自登录 dispatcher，屏障对齐后同时 POST /api/cools。
预期：恰好一个 200，另一个 400（门槛未过则两个都 400，台账零行）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.request
import urllib.error
from dataclasses import dataclass, field

# 脚本位于 <repo>/scripts，后端在 <repo>/backend；-I 隔离模式下自行注入路径。
_BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _post_json(url: str, body: dict, cookie: str | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if cookie:
        req.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _login(base: str) -> str:
    st, body = _post_json(
        base + "/api/login", {"username": "dispatcher", "password": "tirecure"}
    )
    if st != 200:
        raise RuntimeError(f"登录失败 {st}: {body}")
    return "tirecure_session=" + body["token"]


def _seed_rheo(base: str, cookie: str, batch: str, tc90: float) -> None:
    st, body = _post_json(
        base + "/api/rheos",
        {"rheo_no": f"RHEO-{batch}", "batch_no": batch,
         "tc90_s": tc90, "status": "未记", "note": "race-seed"},
        cookie,
    )
    if st != 200:
        raise RuntimeError(f"硫变读点预置失败 {st}: {body}")


@dataclass
class RaceResult:
    statuses: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def run_http_race(base: str, batch: str, tc90: float, workers: int) -> RaceResult:
    cookie = _login(base)
    _seed_rheo(base, cookie, batch, tc90)
    sessions = [_login(base) for _ in range(workers)]
    barrier = threading.Barrier(workers)
    result = RaceResult()
    lock = threading.Lock()

    def worker(idx: int, sess_cookie: str):
        barrier.wait()
        st, body = _post_json(
            base + "/api/cools",
            {"cool_no": f"COOL-{batch}-{idx}", "batch_no": batch,
             "exit_c": 80.0, "status": "降温中", "note": f"race-{idx}"},
            sess_cookie,
        )
        with lock:
            result.statuses.append(st)
            if st != 200:
                result.errors.append(str(body.get("error")))

    threads = [
        threading.Thread(target=worker, args=(i, c))
        for i, c in enumerate(sessions)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return result


def run_inprocess(batch: str, tc90: float, workers: int) -> RaceResult:
    """无 HTTP 服务时的进程内版本，直接打服务层门闩。"""
    from db import ensure_db
    from seed import seed_data
    from services import cools_svc, rheos_svc

    ensure_db()
    seed_data()
    rheos_svc.create_item(
        {"rheo_no": f"RHEO-{batch}", "batch_no": batch, "tc90_s": tc90,
         "status": "未记", "note": "race-seed"},
        "dispatcher",
    )
    barrier = threading.Barrier(workers)
    result = RaceResult()
    lock = threading.Lock()

    def worker(idx: int):
        barrier.wait()
        try:
            cools_svc.create_item(
                {"cool_no": f"COOL-{batch}-{idx}", "batch_no": batch,
                 "exit_c": 80.0, "status": "降温中", "note": f"race-{idx}"},
                "dispatcher",
            )
            with lock:
                result.statuses.append(200)
        except ValueError as e:
            with lock:
                result.statuses.append(400)
                result.errors.append(str(e))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="", help="服务地址，留空走进程内直连")
    ap.add_argument("--batch", default="BATC-RACE-TC05")
    ap.add_argument("--tc90", type=float, default=33.0)
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()

    if args.base:
        result = run_http_race(args.base.rstrip("/"), args.batch, args.tc90, args.workers)
    else:
        result = run_inprocess(args.batch, args.tc90, args.workers)

    wins = sum(1 for s in result.statuses if s == 200)
    print("statuses:", sorted(result.statuses))
    print("wins:", wins)
    for e in result.errors:
        print("reject:", e)

    if args.base:
        # HTTP 模式：经只读 API 对账远端正式冷却台账。
        req = urllib.request.Request(args.base.rstrip("/") + "/api/cools")
        req.add_header("Cookie", _login(args.base.rstrip("/")))
        with urllib.request.urlopen(req, timeout=15) as resp:
            items = json.loads(resp.read().decode("utf-8")).get("items", [])
        rows = [i for i in items if i.get("batch_no") == args.batch]
        n = len(rows)
        gates = [{"gate_state": i.get("gate_state"), "rheo_no": i.get("rheo_no")} for i in rows]
        from services.cure_gate import TC90_GATE_SECONDS
    else:
        from db import connect
        from services.cure_gate import TC90_GATE_SECONDS

        with connect() as conn:
            n = conn.execute(
                "SELECT COUNT(*) c FROM demold_cool WHERE batch_no=?", (args.batch,)
            ).fetchone()["c"]
            gates = conn.execute(
                "SELECT gate_state, rheo_no FROM demold_cool WHERE batch_no=?", (args.batch,)
            ).fetchall()
            gates = [dict(g) for g in gates]
    print("formal_cool_rows:", n, "gates:", gates)

    if args.tc90 >= TC90_GATE_SECONDS:
        ok = wins == 1 and n == 1
    else:
        ok = wins == 0 and n == 0
    print("RACE_RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
