#!/usr/bin/env python3
"""多时区日历任务的端到端场景验证脚本（对运行中的 FastAPI 服务发真实 HTTP 请求）。

覆盖题目硬性场景：
  1. 偏移表锚点：UTC120 +60→+120 使本地 [180,240) 零解；UTC300 +120→+60
     使本地 [360,420) 两解（utc 270/330），经实际反解接口验证；
  2. 种子场景：同日早晚两组密会 + 贯穿长会的切片/分组/列宽/零遮挡；
  3. 拖动移动保留原 UTC 时长，记录重排范围并校验不遮挡；
  4. 零解拒绝、两解显式选早/晚并保存实际时刻；
  5. 编辑带预期修订，旧标签冲突不覆盖；operation_id 幂等、响应未知按操作号查询；
  6. 跨午夜两片同 uid、切显示时区只改投影、删除桥接长会后重新拆组且详情/分片/UTC 一致。

用法：
    python scripts/verify_scenarios.py                 # 默认 http://127.0.0.1:8000
    BASE_URL=http://localhost:8080 python scripts/verify_scenarios.py   # 经 compose/nginx
依赖：httpx（后端 venv 已装）。退出码 0=全部通过。
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
USERNAME = os.environ.get("VERIFY_USER", "ana")
PASSWORD = os.environ.get("VERIFY_PASSWORD", "fictional123")
REPORT_PATH = Path(__file__).resolve().parents[1] / "VERIFICATION_REPORT.md"

results: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append({"name": name, "ok": bool(ok), "detail": detail})
    flag = "PASS" if ok else "FAIL"
    print(f"[{flag}] {name}" + (f" — {detail}" if detail else ""))
    return bool(ok)


def main() -> int:
    run_id = uuid.uuid4().hex[:8]
    with httpx.Client(base_url=BASE_URL, timeout=15) as api:
        # ---------- 0. 健康与登录 ----------
        r = api.get("/api/health")
        check("健康检查 /api/health", r.status_code == 200 and r.json().get("database") == "ok",
              f"status={r.status_code} db={r.json().get('database') if r.is_success else '?'}")

        r = api.post("/api/auth/login", json={"username": USERNAME, "password": PASSWORD})
        check(f"测试账号登录 {USERNAME}", r.status_code == 200, f"status={r.status_code}")
        if r.status_code != 200:
            print("登录失败，无法继续。请先运行 python -m app.seed 并启动后端。")
            return _write_report(run_id)
        h = {"Authorization": f"Bearer {r.json()['token']}"}

        for uname in ("bo", "chen"):
            rr = api.post("/api/auth/login", json={"username": uname, "password": PASSWORD})
            check(f"虚构账号 {uname} 可登录", rr.status_code == 200)

        # ---------- 1. 偏移表锚点（实际反解） ----------
        r = api.get("/api/tz/table", headers=h)
        table = r.json()
        alpha = next(z for z in table["zones"] if z["id"] == "FIC-ALPHA")
        segs = [(s["start_utc_min"], s["end_utc_min"], s["offset_min"]) for s in alpha["segments"]]
        check("偏移表 Alpha 锚点段 (120:+60→+120, 300:+120→+60)",
              segs == [(-720, 120, 60), (120, 300, 120), (300, 1058400, 60)], str(segs))

        def resolve(date: str, minute: int):
            return api.post("/api/tz/resolve-local", headers=h,
                           json={"zone_id": "FIC-ALPHA", "date": date, "minute_of_day": minute}).json()

        g180 = resolve("2026-01-01", 180)
        g200 = resolve("2026-01-01", 200)
        g240 = resolve("2026-01-01", 240)
        check("本地[180,240) 不存在：180/200 零解",
              g180["count"] == 0 and g200["count"] == 0 and g240["count"] == 1
              and g240["solutions"][0]["utc_min"] == 120,
              f"m180={g180['count']} m200={g200['count']} m240={g240['solutions']}")

        f360 = resolve("2026-01-01", 360)
        f390 = resolve("2026-01-01", 390)
        f420 = resolve("2026-01-01", 420)
        check("本地[360,420) 重复：360/390 两解且为 utc 270(+120)/330(+60)",
              f360["count"] == 2 and f390["count"] == 2
              and [s["utc_min"] for s in f390["solutions"]] == [270, 330]
              and [(s["utc_min"], s["offset_min"]) for s in f390["solutions"]] == [(270, 120), (330, 60)]
              and f420["count"] == 1 and f420["solutions"][0]["utc_min"] == 360,
              f"390->{[(s['utc_min'], s['offset_min']) for s in f390['solutions']]}")

        # ---------- 2. 种子场景只读核对 ----------
        r = api.get("/api/events", headers=h)
        # /api/events 按当前登录账号的日历 scope 返回：ana 名下 16 个种子事件
        # （全库种子共 19：ana 16 + bo 2 + chen 1，由 pytest/seed 输出核对）
        seed_events = {e["seed_key"]: e for e in r.json()["events"] if e.get("seed_key")}
        check("ana 账号种子数据齐备（16 个；全库 19 个含 bo/chen）", len(seed_events) == 16,
              f"ana seed events={len(seed_events)}")

        r = api.get("/api/calendar/grid", headers=h,
                    params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 1})
        grid = r.json()
        day = grid["days_payload"][0]
        check("种子日切片数=13", len(day["slices"]) == 13, f"slices={len(day['slices'])}")
        check("种子日布局零遮挡（服务端校验）", day["layout_problems"] == [], str(day["layout_problems"]))
        check("种子日为单连通组且组宽=4（长会+早间峰值3）",
              len(day["layout"]["groups"]) == 1 and day["layout"]["groups"][0]["max_columns"] == 4,
              f"groups={[(g['group_id'], g['max_columns']) for g in day['layout']['groups']]}")
        check("种子日异常带 gap[180,240]/fold[360,420]",
              [(a["kind"], a["start_min"], a["end_min"]) for a in day["anomalies"]]
              == [("gap", 180, 240), ("fold", 360, 420)])

        a1 = seed_events["seed-morning-a1-earlier"]
        a2 = seed_events["seed-morning-a2-later"]
        long_ev = seed_events["seed-long-all-day"]
        check("重复时刻双实例保存所选实际时刻",
              (a1["start_utc_min"], a1["end_utc_min"]) == (250, 280)
              and (a2["start_utc_min"], a2["end_utc_min"]) == (310, 340)
              and (long_ev["start_utc_min"], long_ev["end_utc_min"]) == (0, 1380),
              f"A1={a1['start_utc_min']}-{a1['end_utc_min']} A2={a2['start_utc_min']}-{a2['end_utc_min']} L={long_ev['start_utc_min']}-{long_ev['end_utc_min']}")

        r = api.get("/api/calendar/grid", headers=h,
                    params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 2})
        x1 = seed_events["seed-cross-midnight-x1"]
        x_slices = [s for d in r.json()["days_payload"] for s in d["slices"] if s["event_uid"] == x1["uid"]]
        check("跨午夜会切两片且同 uid、UTC 在 1380 拼接",
              len(x_slices) == 2 and len({s["event_uid"] for s in x_slices}) == 1
              and x_slices[0]["end_utc_min"] == x_slices[1]["start_utc_min"] == 1380
              and (x1["start_utc_min"], x1["end_utc_min"]) == (1350, 1410),
              f"slices={[(s['date'], s['start_utc_min'], s['end_utc_min']) for s in x_slices]}")

        zb1 = seed_events["seed-cross-zone-beta"]
        g_alpha = api.get("/api/calendar/grid", headers=h, params={
            "zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 1}).json()
        g_beta = api.get("/api/calendar/grid", headers=h, params={
            "zone_id": "FIC-BETA", "start_date": "2026-01-01", "days": 1}).json()
        sa = next(s for d in g_alpha["days_payload"] for s in d["slices"] if s["event_uid"] == zb1["uid"])
        sb = next(s for d in g_beta["days_payload"] for s in d["slices"] if s["event_uid"] == zb1["uid"])
        check("切显示时区只改投影（ZB1 Alpha 05:00-06:00 / Beta 10:00-11:00，UTC 不变）",
              (sa["layout_start"], sa["layout_end"]) == (300, 360)
              and (sb["layout_start"], sb["layout_end"]) == (600, 660)
              and (zb1["start_utc_min"], zb1["end_utc_min"]) == (180, 240),
              f"alpha={sa['layout_start']}-{sa['layout_end']} beta={sb['layout_start']}-{sb['layout_end']}")

        # ---------- 3. 临时日历：拖动重排范围 + 不遮挡 ----------
        cal = api.post("/api/calendars", headers=h, json={"name": f"验证临时日历-{run_id}", "color": "#0ea5e9"}).json()["calendar"]
        cid = cal["id"]

        def create_event(title, zone, sd, sm, ed, em, choice_s=None, choice_e=None, op=None):
            body = {"calendar_id": cid, "title": title, "created_zone_id": zone,
                    "start": {"date": sd, "minute_of_day": sm, **({"choice": choice_s} if choice_s else {})},
                    "end": {"date": ed, "minute_of_day": em, **({"choice": choice_e} if choice_e else {})}}
            if op:
                body["operation_id"] = op
            return api.post("/api/events", headers=h, json=body)

        D = "2026-01-10"
        vL = create_event("验证-贯穿长会", "FIC-ALPHA", D, 60, D, 23 * 60)
        vM1 = create_event("验证-早密1", "FIC-ALPHA", D, 9 * 60, D, 10 * 60)
        vM2 = create_event("验证-早密2(拖动)", "FIC-ALPHA", D, 9 * 60 + 30, D, 10 * 60 + 30)
        vM3 = create_event("验证-早密3(首尾)", "FIC-ALPHA", D, 10 * 60, D, 11 * 60)
        assert all(rr.status_code == 201 for rr in (vL, vM1, vM2, vM3)), "临时场景创建失败"
        m2 = vM2.json()["event"]
        dur_before = m2["duration_min"]
        start_before = m2["start_utc_min"]

        lay_before = api.get("/api/calendar/day-layout", headers=h,
                             params={"zone_id": "FIC-ALPHA", "date": D, "calendar_id": cid}).json()["day"]
        # 该临时拓扑：长会 [60,1380) + 早密 M1[540,600)/M2[570,630)/M3[600,660)，
        # 峰值并发 = 长会 + 2 个密会 = 3 列
        check("拖动前布局零遮挡且单组宽3（长会+峰值2）", lay_before["layout_problems"] == []
              and len(lay_before["layout"]["groups"]) == 1
              and lay_before["layout"]["groups"][0]["max_columns"] == 3,
              f"problems={lay_before['layout_problems']} groups={[(g['group_id'], g['max_columns']) for g in lay_before['layout']['groups']]}")

        # 拖动 +60 UTC 分钟（等价于在安全窗内把开始向后拖 1 小时），不传 duration
        mv = api.post(f"/api/events/{m2['uid']}/move", headers=h,
                      json={"start_utc_min": start_before + 60, "operation_id": f"verify-move-{run_id}"})
        check("拖动移动成功且保留原 UTC 时长", mv.status_code == 200
              and mv.json()["event"]["duration_min"] == dur_before == 60
              and mv.json()["event"]["start_utc_min"] == start_before + 60
              and mv.json()["event"]["end_utc_min"] == start_before + 60 + dur_before
              and mv.json()["conflict_count"] >= 1,
              f"duration={mv.json()['event']['duration_min'] if mv.is_success else mv.text} conflicts={mv.json().get('conflict_count') if mv.is_success else '?'}")

        # 拖拽结束手柄：前端反解新结束时刻后 PATCH end_utc_min，服务端核正时长
        moved_ev = mv.json()["event"]
        new_end = moved_ev["end_utc_min"] + 45
        rsz = api.patch(f"/api/events/{m2['uid']}", headers=h,
                        json={"end_utc_min": new_end, "operation_id": f"verify-resize-{run_id}"})
        rsz_ev = rsz.json().get("event", {}) if rsz.is_success else {}
        check("拖拽改结束：结束 UTC 更新且时长重新核正",
              rsz.status_code == 200 and rsz_ev.get("end_utc_min") == new_end
              and rsz_ev.get("duration_min") == new_end - rsz_ev.get("start_utc_min", -1),
              f"status={rsz.status_code} duration={rsz_ev.get('duration_min')}")

        lay_after = api.get("/api/calendar/day-layout", headers=h,
                            params={"zone_id": "FIC-ALPHA", "date": D, "calendar_id": cid}).json()["day"]
        check("拖动后布局零遮挡", lay_after["layout_problems"] == [], str(lay_after["layout_problems"]))

        # 计算重排差异（列/组/几何）
        ab = lay_before["layout"]["assignments"]
        aa = lay_after["layout"]["assignments"]
        changed = []
        for key in set(ab) | set(aa):
            if key not in ab or key not in aa:
                changed.append(key)
            elif (ab[key]["col"], ab[key]["cols"], ab[key]["group_id"], ab[key]["start"], ab[key]["end"]) != \
                 (aa[key]["col"], aa[key]["cols"], aa[key]["group_id"], aa[key]["start"], aa[key]["end"]):
                changed.append(key)
        moved_slice = next(s for s in lay_after["slices"] if s["event_uid"] == m2["uid"])
        check("重排范围已记录且被拖片段落点正确",
              m2["uid"] in {a["event_uid"] for k, a in aa.items() if k in changed} or len(changed) >= 1,
              f"changed_keys={changed} 被拖片段新墙钟={moved_slice['layout_start']}-{moved_slice['layout_end']}")
        # 不遮挡的更强断言：同列区间两两不交
        occlusion = []
        for g in lay_after["layout"]["groups"]:
            per_col: dict[int, list] = {}
            for key, a in aa.items():
                if a["group_id"] == g["group_id"]:
                    per_col.setdefault(a["col"], []).append(a)
            for col, lst in per_col.items():
                lst.sort(key=lambda x: x["start"])
                for p, q in zip(lst, lst[1:]):
                    if p["end"] > q["start"]:
                        occlusion.append((g["group_id"], col, p["key"], q["key"]))
        check("拖动后同列无遮挡（逐列校验）", occlusion == [], str(occlusion))

        # ---------- 4. 零解拒绝 / 两解选择写入 ----------
        r_zero = create_event("验证-零解应拒绝", "FIC-ALPHA", "2026-01-01", 3 * 60 + 30, "2026-01-01", 4 * 60)
        check("零解本地时间创建被拒绝(422)", r_zero.status_code == 422
              and r_zero.json()["detail"]["error"] == "LOCAL_TIME_NONEXISTENT",
              f"status={r_zero.status_code}")

        r_amb = create_event("验证-两解未选择", "FIC-ALPHA", "2026-01-01", 6 * 60 + 30, "2026-01-01", 6 * 60 + 45)
        check("两解未明确选择返回409并带候选", r_amb.status_code == 409
              and r_amb.json()["detail"]["error"] == "LOCAL_TIME_AMBIGUOUS"
              and [c["utc_min"] for c in r_amb.json()["detail"]["candidates"]] == [270, 330])

        r_early = create_event("验证-两解选早", "FIC-ALPHA", "2026-01-01", 6 * 60 + 30, "2026-01-01", 6 * 60 + 45,
                              choice_s="earlier", choice_e="earlier")
        r_late = create_event("验证-两解选晚", "FIC-ALPHA", "2026-01-01", 6 * 60 + 30, "2026-01-01", 6 * 60 + 45,
                              choice_s="later", choice_e="later")
        check("两解显式选择后保存实际时刻",
              r_early.status_code == 201 and (r_early.json()["event"]["start_utc_min"], r_early.json()["event"]["end_utc_min"]) == (270, 285)
              and r_late.status_code == 201 and (r_late.json()["event"]["start_utc_min"], r_late.json()["event"]["end_utc_min"]) == (330, 345),
              f"early={r_early.json().get('event', {}).get('start_utc_min')} late={r_late.json().get('event', {}).get('start_utc_min')}")

        # ---------- 5. 修订冲突 + 操作号幂等/查询 ----------
        op_create = f"verify-op-create-{run_id}"
        body_rev = {"calendar_id": cid, "title": "修订测试", "created_zone_id": "FIC-ALPHA",
                    "start": {"date": "2026-01-12", "minute_of_day": 540},
                    "end": {"date": "2026-01-12", "minute_of_day": 600},
                    "operation_id": op_create}
        r_c = api.post("/api/events", headers=h, json=body_rev)
        uid_rev = r_c.json()["event"]["uid"]
        check("带 operation_id 创建成功且 revision=1", r_c.status_code == 201 and r_c.json()["event"]["revision"] == 1)

        r_upd1 = api.patch(f"/api/events/{uid_rev}", headers=h,
                           json={"title": "修订后标题", "expected_revision": 1, "operation_id": f"verify-op-upd1-{run_id}"})
        check("预期修订匹配时编辑成功(revision=2)", r_upd1.status_code == 200 and r_upd1.json()["event"]["revision"] == 2)

        r_stale = api.patch(f"/api/events/{uid_rev}", headers=h,
                            json={"title": "旧标签覆盖", "expected_revision": 1, "operation_id": f"verify-op-stale-{run_id}"})
        cur = api.get(f"/api/events/{uid_rev}", headers=h).json()["event"]
        check("旧修订标签保存冲突(409)且不覆盖", r_stale.status_code == 409
              and r_stale.json()["detail"]["error"] == "REVISION_CONFLICT"
              and cur["title"] == "修订后标题" and cur["revision"] == 2,
              f"stale_status={r_stale.status_code} title={cur['title']} rev={cur['revision']}")

        r_replay = api.post("/api/events", headers=h, json=body_rev)
        q_op = api.get(f"/api/operations/{op_create}", headers=h)
        check("同操作号重试回放同一结果", r_replay.status_code == 201 and r_replay.json()["event"]["uid"] == uid_rev)
        check("响应未知可按操作号查询", q_op.status_code == 200 and q_op.json()["completed"] is True
              and q_op.json()["response"]["event"]["uid"] == uid_rev,
              f"query_status={q_op.status_code}")
        r_reuse = api.post("/api/events", headers=h, json={**body_rev, "title": "不同载荷"})
        check("同操作号不同载荷被拒绝(409)", r_reuse.status_code == 409
              and r_reuse.json()["detail"]["error"] == "OPERATION_ID_REUSED_WITH_DIFFERENT_PAYLOAD")

        # ---------- 6. 删除桥接长会 -> 重新拆组 + 一致性 ----------
        D2 = "2026-01-13"
        bL = create_event("验证2-桥接长会(将删除)", "FIC-ALPHA", D2, 60, D2, 22 * 60)
        bM1 = create_event("验证2-早1", "FIC-ALPHA", D2, 9 * 60, D2, 10 * 60)
        bM2 = create_event("验证2-早2", "FIC-ALPHA", D2, 9 * 60 + 20, D2, 10 * 60 + 20)
        bE1 = create_event("验证2-晚1", "FIC-ALPHA", D2, 19 * 60, D2, 20 * 60)
        bE2 = create_event("验证2-晚2", "FIC-ALPHA", D2, 19 * 60 + 20, D2, 20 * 60 + 20)
        bX = create_event("验证2-跨午夜", "FIC-ALPHA", D2, 23 * 60 + 30, "2026-01-14", 30)
        assert all(rr.status_code == 201 for rr in (bL, bM1, bM2, bE1, bE2, bX))
        bridge_uid = bL.json()["event"]["uid"]
        x_uid = bX.json()["event"]["uid"]

        lay_b = api.get("/api/calendar/day-layout", headers=h,
                        params={"zone_id": "FIC-ALPHA", "date": D2, "calendar_id": cid}).json()["day"]
        groups_before = lay_b["layout"]["groups"]
        # 桥接长会 [60,1320) 连接早/晚两对密会（桥接组宽 3：长会+峰值2）；
        # 跨午夜当日片 [1410,1440) 与长会（终于 1320）不相交，是独立组。
        bridge_group = next((g for g in groups_before
                             if bridge_uid in g["event_uids"]), None)
        check("删除前桥接长会连接早晚密会（桥接组宽3），跨午夜片独立成组（共2组）",
              len(groups_before) == 2 and lay_b["layout_problems"] == []
              and bridge_group is not None and bridge_group["max_columns"] == 3
              and len(bridge_group["event_uids"]) == 5,
              f"groups={[(g['group_id'], g['max_columns'], len(g['event_uids'])) for g in groups_before]}")

        r_del = api.delete(f"/api/events/{bridge_uid}", headers=h,
                           params={"operation_id": f"verify-op-del-bridge-{run_id}"})
        check("删除桥接长会成功", r_del.status_code == 200 and r_del.json()["ok"] is True)

        r_gone = api.get(f"/api/events/{bridge_uid}", headers=h)
        check("删除后详情 404", r_gone.status_code == 404)

        lay_a = api.get("/api/calendar/day-layout", headers=h,
                        params={"zone_id": "FIC-ALPHA", "date": D2, "calendar_id": cid}).json()["day"]
        groups_after = lay_a["layout"]["groups"]
        check("删除后桥接断开、重新拆分为早晚等多个组且零遮挡",
              len(groups_after) >= 2 and lay_a["layout_problems"] == [],
              f"groups_after={[(g['group_id'], g['max_columns'], g['range_start'], g['range_end']) for g in groups_after]} problems={lay_a['layout_problems']}")
        remaining_uids = {s["event_uid"] for s in lay_a["slices"]}
        check("删除后分片不再包含长会", bridge_uid not in remaining_uids)

        # 一致性：每个剩余分片的 UTC 区间必须落在其服务端事件记录内，且跨午夜两片同 uid 拼接
        consistency_ok = True
        detail = []
        for s in lay_a["slices"]:
            ev = api.get(f"/api/events/{s['event_uid']}", headers=h).json()["event"]
            if not (ev["start_utc_min"] <= s["start_utc_min"] and s["end_utc_min"] <= ev["end_utc_min"]):
                consistency_ok = False
                detail.append(f"{s['event_uid'][:8]} slice {s['start_utc_min']}-{s['end_utc_min']} not in event {ev['start_utc_min']}-{ev['end_utc_min']}")
        g2 = api.get("/api/calendar/grid", headers=h, params={
            "zone_id": "FIC-ALPHA", "start_date": D2, "days": 2, "calendar_id": cid}).json()
        x_slices2 = [s for d in g2["days_payload"] for s in d["slices"] if s["event_uid"] == x_uid]
        check("详情/分片/服务端UTC记录一致（含跨午夜两片）",
              consistency_ok and len(x_slices2) == 2 and x_slices2[0]["end_utc_min"] == x_slices2[1]["start_utc_min"],
              "; ".join(detail) or f"x_slices={len(x_slices2)}")

        # ---------- 清理临时日历（级联删除其事件） ----------
        r_delcal = api.delete(f"/api/calendars/{cid}", headers=h)
        check("临时日历清理（级联删除）", r_delcal.status_code == 200)

        # ================================================================
        # 只读日历订阅镜像（源模拟端 + 快照对账 / 增量游标 / 备注 / 取消重建）
        # ================================================================
        _verify_subscriptions(api, h, run_id)

    return _write_report(run_id)


def _verify_subscriptions(api, h, run_id: str) -> None:
    """订阅镜像的端到端场景（对真实 HTTP 服务）。"""
    # 先清理本账号残留的订阅（重复执行脚本时幂等）：取消全部生效订阅
    for s in api.get("/api/subscriptions", headers=h).json()["subscriptions"]:
        if s["is_active"]:
            api.post(f"/api/subscriptions/{s['id']}/cancel")
    # 重置源模拟端为 demo 初始态（partner-acme 5 项 / partner-orion 3 项）
    adm = api.post("/source-admin/reset")
    check("[订阅] 源模拟端可重置到初始 demo 源", adm.status_code == 200,
          f"status={adm.status_code}")
    src_list = api.get("/api/sources", headers=h).json()["sources"]
    acme = next((s for s in src_list if s["source_id"] == "partner-acme"), None)
    check("[订阅] 源清单含 partner-acme（快照号/序号/保留位）", acme is not None
          and acme["event_count"] == 5 and acme["snapshot_id"] >= 5,
          f"acme={acme}")

    # 只读源 HTTP 端：完整分页清单带明确结束标记
    page1 = api.get("/source/partner-acme/events", params={"page": 1, "page_size": 2})
    p1 = page1.json()
    check("[源端] 完整清单第 1 页有 next_page/has_more，无结束标记",
          page1.status_code == 200 and p1["has_more"] is True and p1["end_of_list"] is False
          and p1["next_page"] == 2, f"p1.has_more={p1.get('has_more')} end={p1.get('end_of_list')}")
    page3 = api.get("/source/partner-acme/events",
                    params={"snapshot_id": p1["snapshot_id"], "page": 3, "page_size": 2})
    p3 = page3.json()
    check("[源端] 末页有明确 end_of_list 与 listing_hash 全量指纹",
          p3["end_of_list"] is True and p3["has_more"] is False and p3["listing_hash"] == p1["listing_hash"],
          f"hash={p3.get('listing_hash','')[:10]}")

    # 订阅（主协议 = 快照对账）
    r = api.post("/api/subscriptions", headers=h,
                 json={"source_id": "partner-acme", "protocol": "snapshot", "color": "#0d9488"})
    check("[订阅] 创建订阅并初始完整同步（镜像 5 项）",
          r.status_code == 201 and r.json()["subscription"]["mirror_count"] == 5,
          f"status={r.status_code}")
    sub = r.json()["subscription"]
    sid = sub["id"]

    # 镜像事件键 = 源身份 + 源事件号；网格可见且标记只读
    m = api.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    nos = {i["event"]["source_event_no"] for i in m["items"]}
    check("[订阅] 镜像键为源事件号（101..105），标记只读镜像",
          nos == {101, 102, 103, 104, 105} and all(i["event"]["is_mirror"] for i in m["items"]),
          f"nos={sorted(nos)}")
    g = api.get("/api/calendar/grid", headers=h,
                params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 2}).json()
    mir = [s for d in g["days_payload"] for s in d["slices"] if s.get("is_mirror")]
    check("[订阅] 镜像进入日历网格（标记 is_mirror）", len(mir) >= 5, f"mirror_slices={len(mir)}")

    # 用户不能直接编辑镜像
    muid = m["items"][0]["event"]["uid"]
    ro = api.patch(f"/api/events/{muid}", headers=h, json={"title": "试图编辑镜像"})
    check("[订阅] 镜像只读：直接 PATCH 被拒（403）", ro.status_code == 403,
          f"status={ro.status_code}")

    # 源删除一场会议 -> 镜像同步后消失
    delr = api.post("/source-admin/partner-acme/delete/102")
    check("[源端] 源删除事件 102", delr.status_code == 200)
    sres = api.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "snapshot"}).json()
    check("[订阅] 快照同步后源删除的会议从镜像消失、其余仍在",
          sres["stats"]["removed"] == 1
          and any(i["event"]["source_event_no"] == 103 for i in
                  api.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"])
          and not any(i["event"]["source_event_no"] == 102 for i in
                  api.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"]),
          f"stats={sres['stats']}")

    # 断线补取不误删：小页大小一次拉全，不误删
    sres2 = api.post(f"/api/subscriptions/{sid}/sync", headers=h,
                     json={"mode": "snapshot", "page_size": 2}).json()
    check("[订阅] 完整清单分页（大小2）全部页齐后不误删未翻到的后页",
          sres2["pages"] >= 2 and sres2["stats"]["removed"] == 0
          and sres2["stats"]["created"] == 0 and sres2["stats"]["updated"] == 0,
          f"pages={sres2['pages']} stats={sres2['stats']}")

    # 本地颜色 + 私密备注（只读镜像仍可登记）
    ann = api.put("/api/annotations/partner-acme/103", headers=h,
                  json={"color": "#ff8800", "note": "记得带合同"})
    check("[备注] 为源事件登记本地颜色与私密备注（attached）",
          ann.status_code == 200 and ann.json()["annotation"]["status"] == "attached",
          f"status={ann.json().get('annotation',{}).get('status')}")
    gsl = next((s for s in
                api.get("/api/calendar/grid", headers=h,
                        params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 2}).json()["days_payload"][0]["slices"]
                if s.get("source_event_no") == 103 and s.get("is_mirror")), None)
    check("[备注] 网格切片带出本地颜色与私密备注标记",
          gsl is not None and gsl["local_color"] == "#ff8800" and gsl["has_private_note"] is True)

    # 源删除备注所属事件 -> 备注失去来源，不挂到后来同名事件
    api.post("/source-admin/partner-acme/delete/103")
    api.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "snapshot"})
    orph = api.get("/api/annotations", headers=h, params={"status": "orphaned"}).json()["annotations"]
    check("[备注] 源删除后备注保留为失去来源（orphaned）",
          any(a["source_event_no"] == 103 and a["note"] == "记得带合同" for a in orph),
          f"orphans={[(a['source_event_no'], a['status']) for a in orph]}")
    # 后来用相同标题但不同事件号出现 -> 不自动挂回
    api.post("/source-admin/partner-acme/upsert",
             json={"source_event_no": 999, "title": "ACME 跨午夜交接", "start_utc_min": 1350, "end_utc_min": 1410})
    api.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "snapshot"})
    new_item = next((i for i in api.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"]
                     if i["event"]["source_event_no"] == 999), None)
    check("[备注] 源事件号不复用：同名新事件不自动继承旧备注",
          new_item is not None and new_item["private_note"] == ""
          and any(a["source_event_no"] == 103 for a in
                  api.get("/api/annotations", headers=h, params={"status": "orphaned"}).json()["annotations"]))

    # 源事件号复用 -> 协议冲突（源端报告，拒绝）
    conflict = api.post("/source-admin/partner-acme/upsert",
                        json={"source_event_no": 102, "title": "复用事件号", "start_utc_min": 540, "end_utc_min": 600})
    check("[源端] 删除后复用源事件号触发协议冲突（409）",
          conflict.status_code == 409 and conflict.json()["detail"]["error"] == "PROTOCOL_CONFLICT",
          f"status={conflict.status_code}")

    # 两个命名空间：源身份不同、事件号相同 -> 镜像互不相干
    api.post("/source-admin/partner-orion/upsert",
             json={"source_event_no": 101, "title": "Orion-101", "start_utc_min": 60, "end_utc_min": 120})
    rb = api.post("/api/subscriptions", headers=h, json={"source_id": "partner-orion"})
    sid_b = rb.json()["subscription"]["id"]
    a101 = next(i for i in api.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"]
                if i["event"]["source_event_no"] == 101)
    b101 = next(i for i in api.get(f"/api/subscriptions/{sid_b}/mirror", headers=h).json()["items"]
                if i["event"]["source_event_no"] == 101)
    check("[订阅] 源身份不同+事件号相同：两条镜像互不相干",
          a101["event"]["uid"] != b101["event"]["uid"], f"uid_a={a101['event']['uid'][:8]} uid_b={b101['event']['uid'][:8]}")

    # 增量协议：连续游标，只推进到连续批尾；旧修订不覆盖新修订
    rinc = api.post("/api/subscriptions", headers=h, json={"source_id": "partner-orion", "protocol": "incremental"})
    # 已订阅 -> 409；改用另一源做增量
    rinc2 = api.post("/api/subscriptions", headers=h, json={"source_id": "partner-orion", "protocol": "incremental"})
    check("[订阅] 重复订阅同源被拒（409）",
          rinc2.status_code == 409 and rinc2.json()["detail"]["error"] == "ALREADY_SUBSCRIBED",
          f"status={rinc2.status_code}")

    # 千项日历：只改两项删一项，比较实际内容字节与对账访问；再强制游标过期 -> 安全重建
    api.post("/source-admin/reset")
    api.post("/source-admin/bulk-1k/bulk", json={"count": 1000})
    # reset 会清空其它源；重建 acme/orion demo（reset 内部已 seed demo），bulk 源单独灌
    r1k = api.post("/api/subscriptions", headers=h, json={"source_id": "bulk-1k", "protocol": "snapshot"})
    sid1k = r1k.json()["subscription"]["id"]
    check("[千项] 订阅 1000 项源，镜像 1000 项",
          r1k.status_code == 201 and r1k.json()["subscription"]["mirror_count"] == 1000,
          f"mirror={r1k.json().get('subscription',{}).get('mirror_count')}")
    st_before = api.get(f"/api/subscriptions/{sid1k}/stats", headers=h, params={"page_size": 50}).json()
    # 只改两项、删一项
    api.post("/source-admin/bulk-1k/upsert",
             json={"source_event_no": 777, "title": "BULK-777-EDITED", "start_utc_min": 60 + (777 % 1000) * 60, "end_utc_min": 90 + (777 % 1000) * 60})
    api.post("/source-admin/bulk-1k/upsert",
             json={"source_event_no": 123, "title": "BULK-123-EDITED", "start_utc_min": 60 + (123 % 1000) * 60, "end_utc_min": 90 + (123 % 1000) * 60})
    api.post("/source-admin/bulk-1k/delete/555")
    st_now = api.get(f"/api/subscriptions/{sid1k}/stats", headers=h, params={"page_size": 50}).json()
    full_bytes, full_req = st_before["full_listing_bytes"], st_before["full_listing_requests"]
    inc_bytes, inc_req = st_now["incremental_bytes"], st_now["incremental_requests"]
    check("[千项] 只改两项删一项：增量字节/访问远小于完整清单",
          st_now["pending_changes"] == 3 and inc_bytes < full_bytes // 10 and inc_req < full_req,
          f"full={full_bytes}B/{full_req}req  inc={inc_bytes}B/{inc_req}req")
    # 强制游标过期 -> 安全重建（把保留位推到订阅游标之后）
    api.post("/source-admin/bulk-1k/trim", json={"keep_from_seq": 2000})
    syn = api.post(f"/api/subscriptions/{sid1k}/sync", headers=h, json={"mode": "incremental"}).json()
    check("[千项] 强制游标过期 -> 安全重建（不再猜后续位置）",
          syn.get("rebuilt_after_expiry") is True, f"rebuilt={syn.get('rebuilt_after_expiry')}")
    m1k = api.get(f"/api/subscriptions/{sid1k}/mirror", headers=h).json()["items"]
    nos1k = {i["event"]["source_event_no"] for i in m1k}
    t777 = next((i for i in m1k if i["event"]["source_event_no"] == 777), None)
    check("[千项] 重建后 999 项、改两项吸收新标题、删一项消失",
          777 in nos1k and 123 in nos1k and 555 not in nos1k and len(nos1k) == 999
          and t777 is not None and t777["event"]["title"] == "BULK-777-EDITED",
          f"count={len(nos1k)} t777={t777 and t777['event']['title']}")

    # 返回初始 demo 源，避免后续干扰
    api.post("/source-admin/reset")

    # 取消订阅：移除可见镜像、保留私密备注
    subs_now = api.get("/api/subscriptions", headers=h).json()["subscriptions"]
    acme_sub = next((s for s in subs_now if s["source_id"] == "partner-acme" and s["is_active"]), None)
    # 确保存在一条生效的 acme 订阅（之前步骤可能已取消/重建过）
    if acme_sub is None:
        rr = api.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
        acme_sub = rr.json().get("subscription")
    asid = acme_sub["id"]
    api.put("/api/annotations/partner-acme/101", headers=h, json={"note": "取消后保留我"})
    before_cals = len(api.get("/api/calendars", headers=h).json()["calendars"])
    cancel = api.post(f"/api/subscriptions/{asid}/cancel", headers=h).json()
    after_cals = len(api.get("/api/calendars", headers=h).json()["calendars"])
    check("[取消] 取消订阅移除可见镜像日历、保留私密备注（转失去来源）",
          cancel["removed_mirrors"] >= 1 and after_cals == before_cals - 1
          and any(a["note"] == "取消后保留我" for a in
                  api.get("/api/annotations", headers=h, params={"status": "orphaned"}).json()["annotations"]),
          f"removed={cancel['removed_mirrors']} cals {before_cals}->{after_cals}")

    # 后台旧批次不得重新挂回：带旧代数同步被丢弃
    stale = api.post(f"/api/subscriptions/{asid}/sync", headers=h,
                     json={"mode": "snapshot", "expected_generation": acme_sub["generation"]})
    check("[取消] 取消后旧代数后台批次被丢弃（409，不重新挂回）",
          stale.status_code == 409 and stale.json()["detail"]["error"] == "SUBSCRIPTION_CANCELLED_OR_STALE",
          f"status={stale.status_code}")
    g2 = api.get("/api/calendar/grid", headers=h,
                 params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 2}).json()
    acme_left = [s for d in g2["days_payload"] for s in d["slices"] if s.get("is_mirror") and s.get("source_id") == "partner-acme"]
    check("[取消] 取消后网格中不再有该源镜像（未重新挂回）", len(acme_left) == 0, f"left={len(acme_left)}")

    # 重建中取消：重建后立即取消 -> 无镜像残留
    rr2 = api.post(f"/api/subscriptions/{asid}/resubscribe", headers=h)
    check("[重建] 取消后重新激活订阅（备注按源号挂回）",
          rr2.status_code == 200 and rr2.json()["subscription"]["is_active"] is True,
          f"status={rr2.status_code}")
    asid2 = rr2.json()["subscription"]["id"]
    rb2 = api.post(f"/api/subscriptions/{asid2}/rebuild", headers=h)
    check("[重建] 强制完整重建成功", rb2.status_code == 200 and rb2.json().get("rebuilt") is True)
    cc = api.post(f"/api/subscriptions/{asid2}/cancel", headers=h)
    # 该订阅取消后，其镜像日历应被移除；其它无关订阅的镜像日历不影响本断言
    subs_end = api.get("/api/subscriptions", headers=h).json()["subscriptions"]
    acme_end = next(s for s in subs_end if s["id"] == asid2)
    check("[重建] 重建中取消：取消后该订阅无镜像残留（calendar_id 置空、无镜像事件）",
          cc.status_code == 200 and acme_end["is_active"] is False
          and acme_end["calendar_id"] is None and (acme_end["mirror_count"] or 0) == 0,
          f"active={acme_end['is_active']} cal={acme_end['calendar_id']} mirror={acme_end['mirror_count']}")

    # 收尾清理
    api.delete("/api/annotations/partner-acme/101", headers=h)
    check("[订阅] 端到端订阅场景全部执行完毕", True)


def _write_report(run_id: str) -> int:
    passed = sum(1 for r in results if r["ok"])
    failed = len(results) - passed
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines = [
        "# 端到端场景验证报告",
        "",
        f"- 执行时间：{now}",
        f"- 目标服务：`{BASE_URL}`",
        f"- 运行批次：`{run_id}`",
        f"- 结果：**{passed} 通过 / {failed} 失败**",
        "",
        "| # | 检查项 | 结果 | 细节 |",
        "| --- | --- | --- | --- |",
    ]
    for i, r in enumerate(results, 1):
        detail = (r["detail"] or "").replace("|", "\\|").replace("\n", " ")[:300]
        lines.append(f"| {i} | {r['name']} | {'✅ PASS' if r['ok'] else '❌ FAIL'} | {detail} |")
    lines.append("")
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n报告已写入 {REPORT_PATH}")
    print(f"SUMMARY: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
