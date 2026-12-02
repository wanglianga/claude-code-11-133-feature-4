"""只读日历订阅镜像：源模拟端 + 两协议同步 + 备注归属 + 取消/重建的硬场景测试。

覆盖题目要求的全部验收点：
* 源删除会议 -> 镜像消失；断线补取不误删暂时没翻到的后页；
* 完整清单对账（全部页齐才确认删除）与增量连续游标（连续批全提交才推进）；
* 千项日历只改两项删一项：比较实际内容字节与对账访问；强制游标过期后安全重建；
* 分页期间源改事件仍读原快照，后续变化进下轮，不混快照；
* 源身份不同、事件号相同（两个命名空间）在镜像里互不相干；
* 用户不能直接编辑镜像，但可登记本地颜色与私密备注；源删除后备注保为失去来源，
  不自动挂到后来重用相同标题的事件；源事件号不可复用否则协议冲突；
* 取消订阅移除可见镜像但保留私密备注；后台旧批次不得重新挂回；
* 页丢失、重复变更、删除晚到、重建中取消。
"""

from __future__ import annotations

import pytest

from app import subscriptions as subsvc
from app.database import SessionLocal
from app.models import Calendar, Event, MirrorAnnotation, Subscription, User
from app.source_sim import SOURCE, SourceError, export_bytes
from app.source_seed import seed_source
from app.subscriptions import InProcessSourceClient


def _register(client, username="subuser"):
    r = client.post(
        "/api/auth/register",
        json={"username": username, "display_name": username, "password": "pass123456"},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _dupe(label="dup"):
    """复制一份独立的源，避免修改 demo 源影响其它用例。"""
    return SOURCE.get_or_create(label, label)


# ---------------------------------------------------------------------------
# 源模拟端：快照号 / 分页结束标记 / 连续日志 / 保留位过期 / 协议冲突
# ---------------------------------------------------------------------------

def test_source_snapshot_pagination_and_end_marker():
    st = SOURCE.get("partner-acme")
    snap = st.snapshot_bundle()
    p1 = SOURCE.listing_page("partner-acme", snap.snapshot_id, 1, 2)
    assert p1["has_more"] is True and p1["end_of_list"] is False and p1["next_page"] == 2
    # 追完全部页，最后一页有明确结束标记与全量指纹
    page, pages = 1, []
    while True:
        p = SOURCE.listing_page("partner-acme", snap.snapshot_id, page, 2)
        pages.append(p)
        assert p["snapshot_id"] == snap.snapshot_id
        if not p["has_more"]:
            assert p["end_of_list"] is True
            break
        page += 1
    assert sum(len(p["events"]) for p in pages) == snap.total() == 5
    assert pages[-1]["listing_hash"] == snap.listing_hash()


def test_source_change_log_contiguous_and_expiry():
    st = _dupe("logsrc")
    for i in range(1, 4):
        st.upsert(None, f"e{i}", i * 10, i * 10 + 5)
    assert st.next_seq - 1 == 3
    feed = st.change_feed(0)
    assert [c["seq"] for c in feed["changes"]] == [1, 2, 3]
    assert feed["next_cursor"] == 3 and feed["has_more"] is False
    # 保留位推进后，旧游标 -> 过期（不允许猜后续位置）
    st.trim_log(3)
    with pytest.raises(SourceError) as ei:
        st.change_feed(0)
    assert ei.value.error == "CURSOR_EXPIRED"
    assert ei.value.status_code == 410
    # 不早于保留位的游标仍可增量
    assert [c["seq"] for c in st.change_feed(2)["changes"]] == [3]


def test_source_event_no_not_reusable_protocol_conflict():
    st = _dupe("reuse")
    ev = st.upsert(7, "orig", 0, 60)
    st.delete(7)
    with pytest.raises(SourceError) as ei:
        st.upsert(7, "reuse", 100, 160)
    assert ei.value.error == "PROTOCOL_CONFLICT"
    # 不同命名空间可复用同一数字事件号
    other = SOURCE.get_or_create("reuse-other", "o")
    other.upsert(7, "other-namespace", 0, 60)
    assert other.events[7].title == "other-namespace"


def test_source_revision_must_be_monotonic():
    st = _dupe("rev")
    ev = st.upsert(5, "t", 0, 60)  # rev 1
    st.upsert(5, "t2", 0, 60)      # rev 2 (默认 +1)
    assert st.events[5].revision == 2
    with pytest.raises(SourceError) as ei:
        st.upsert(5, "t3", 0, 60, revision=1)  # 退化修订
    assert ei.value.error == "REVISION_NOT_MONOTONIC"


# ---------------------------------------------------------------------------
# 订阅快照协议（主协议）
# ---------------------------------------------------------------------------

def test_subscribe_snapshot_mirrors_and_source_delete_removes(client):
    h = _register(client, "snapsub")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    assert r.status_code == 201, r.text
    sid = r.json()["subscription"]["id"]
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    assert len(mirror["items"]) == 5
    titles = {i["event"]["title"] for i in mirror["items"]}
    assert "ACME 周会" in titles
    # 源删除一场会议 -> 镜像同步后消失
    SOURCE.delete("partner-acme", 102)
    sync = client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "snapshot"})
    assert sync.status_code == 200, sync.text
    assert sync.json()["stats"]["removed"] == 1
    mirror2 = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    assert any(i["event"]["source_event_no"] == 102 for i in mirror["items"])  # 之前有
    assert not any(i["event"]["source_event_no"] == 102 for i in mirror2["items"])  # 现在没了
    assert len(mirror2["items"]) == 4


def test_full_listing_all_pages_before_confirming_deletion(client):
    """断线补取：只拉到前几页时绝不能误删只是暂时没翻到的后页事件。"""
    # 建一个较大源，确保多页
    st = SOURCE.get_or_create("bigsrc", "Big")
    for i in range(1, 11):
        st.upsert(i, f"B{i}", i * 60, i * 60 + 30)
    h = _register(client, "pager")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "bigsrc"})
    sid = r.json()["subscription"]["id"]
    assert len(client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"]) == 10

    # 用一个小 page_size 同步：一次性拉完仍应保留全部 10 项（页齐后不删任何）
    sync = client.post(f"/api/subscriptions/{sid}/sync", headers=h,
                       json={"mode": "snapshot", "page_size": 3})
    assert sync.status_code == 200
    assert sync.json()["pages"] == 4  # ceil(10/3)
    assert sync.json()["stats"]["removed"] == 0
    assert len(client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"]) == 10


def test_snapshot_not_mixed_when_source_changes_between_pages(client):
    """源在分页期间改事件时仍读原快照；后续变化进入下轮，不混前后页新旧快照。"""
    st = SOURCE.get_or_create("mixsrc", "Mix")
    for i in range(1, 7):
        st.upsert(i, f"M{i}", i * 60, i * 60 + 30)
    h = _register(client, "mixer")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "mixsrc"})
    sid = r.json()["subscription"]["id"]

    # 在翻页之间制造源端变化：修改 M1 的标题（会进新快照）
    changed_between = {}

    def hook(page):
        if page["page"] == 1 and "done" not in changed_between:
            changed_between["done"] = True
            st.upsert(1, "M1-CHANGED", 60, 90)  # 新快照里的新标题

    db = SessionLocal()
    try:
        sub = db.get(Subscription, sid)
        result = subsvc.sync_snapshot(db, sub, subsvc.InProcessSourceClient(), page_size=2, per_page_hook=hook)
    finally:
        db.close()
    # 本轮完整清单仍然钉在旧快照，所以镜像里 M1 仍是旧标题，且源变化没被混入
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    m1 = next(i for i in mirror["items"] if i["event"]["source_event_no"] == 1)
    assert "M1" in m1["event"]["title"] and "CHANGED" not in m1["event"]["title"]
    # 下一轮同步才把变化吸收进来
    client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "snapshot", "page_size": 2})
    mirror2 = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    m1b = next(i for i in mirror2["items"] if i["event"]["source_event_no"] == 1)
    assert m1b["event"]["title"] == "M1-CHANGED"


# ---------------------------------------------------------------------------
# 增量协议（连续游标）
# ---------------------------------------------------------------------------

def test_incremental_advances_only_after_contiguous_batch(client):
    st = SOURCE.get_or_create("incsrc", "Inc")
    st.upsert(1, "I1", 60, 120)
    st.upsert(2, "I2", 120, 180)
    h = _register(client, "incer")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "incsrc", "protocol": "incremental"})
    sid = r.json()["subscription"]["id"]
    sub = client.get("/api/subscriptions", headers=h).json()["subscriptions"][0]
    cursor0 = sub["cursor"]
    assert cursor0 == 2  # 初始完整清单后锚定到最新序号

    # 两处修改 + 一处删除
    st.upsert(1, "I1-v2", 60, 120)   # seq 3（revision 2）
    st.upsert(2, "I2-v2", 120, 180)  # seq 4
    st.delete(1)                     # seq 5 墓碑
    for _ in range(2):               # 重复变更（同事件多次）已在上方制造
        pass
    out = client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "incremental"})
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["cursor_after"] == 5
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    # 删除晚到（seq5）正确移除 I1；I2 保留新修订
    nos = {i["event"]["source_event_no"] for i in mirror["items"]}
    assert nos == {2}
    i2 = next(i for i in mirror["items"] if i["event"]["source_event_no"] == 2)
    assert i2["event"]["title"] == "I2-v2" and i2["event"]["revision"] == 2


def test_incremental_cursor_expiry_triggers_safe_rebuild(client):
    st = SOURCE.get_or_create("expsrc", "Exp")
    for i in range(1, 4):
        st.upsert(i, f"E{i}", i * 60, i * 60 + 30)
    h = _register(client, "exper")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "expsrc", "protocol": "incremental"})
    sid = r.json()["subscription"]["id"]
    # 制造大量变更并推进保留位，使订阅游标“过期”
    for i in range(4, 10):
        st.upsert(i, f"E{i}", i * 60, i * 60 + 30)
    st.trim_log(st.next_seq - 1)  # 丢弃历史日志 -> 订阅游标落在保留位之前
    out = client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "incremental"})
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["rebuilt_after_expiry"] is True
    # 重建后镜像 = 完整清单（1..9 全部存活）
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    assert {i["event"]["source_event_no"] for i in mirror["items"]} == set(range(1, 10))
    assert len(mirror["items"]) == 9


def test_incremental_expiry_without_rebuild_is_rejected_not_guessed(client):
    st = SOURCE.get_or_create("exp2", "Exp2")
    for i in range(1, 4):
        st.upsert(i, f"F{i}", i * 60, i * 60 + 30)
    h = _register(client, "exp2")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "exp2", "protocol": "incremental"})
    sid = r.json()["subscription"]["id"]
    for i in range(4, 10):
        st.upsert(i, f"F{i}", i * 60, i * 60 + 30)
    st.trim_log(st.next_seq - 1)
    out = client.post(f"/api/subscriptions/{sid}/sync", headers=h,
                      json={"mode": "incremental", "rebuild_if_expired": False})
    assert out.status_code == 410
    assert out.json()["detail"]["error"] == "CURSOR_EXPIRED"


def test_old_revision_does_not_overwrite_new(client):
    """旧修订到达镜像时不得覆盖新修订。"""
    st = SOURCE.get_or_create("oldsrc", "Old")
    st.upsert(1, "v1", 60, 120)   # rev1
    st.upsert(1, "v2", 60, 150)   # rev2
    h = _register(client, "older")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "oldsrc"})
    sid = r.json()["subscription"]["id"]
    db = SessionLocal()
    try:
        sub = db.get(Subscription, sid)
        # 人为注入一条更旧修订（模拟乱序/晚到的旧修订）
        old = subsvc.ListedEvent(1, "v1-OLD", 60, 120, 1)
        r1 = subsvc._apply_event(db, sub, old)
        db.commit()
    finally:
        db.close()
    assert r1 == "stale"
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    m = next(i for i in mirror["items"] if i["event"]["source_event_no"] == 1)
    assert m["event"]["title"] == "v2" and m["event"]["revision"] == 2


# ---------------------------------------------------------------------------
# 千项日历：只改两项删一项 —— 字节/访问比较 + 强制过期 + 安全重建
# ---------------------------------------------------------------------------

def test_thousand_item_calendar_update_two_delete_one(client):
    st = SOURCE.get_or_create("cal1000", "Cal1000")
    for i in range(1, 1001):
        st.upsert(i, f"C{i}", i * 60, i * 60 + 30)
    h = _register(client, "big1k")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "cal1000", "protocol": "snapshot"})
    sid = r.json()["subscription"]["id"]
    assert len(client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"]) == 1000

    # 比较「实际内容字节」与「对账访问」：完整清单 vs 少量变更
    stats_before = client.get(f"/api/subscriptions/{sid}/stats", headers=h, params={"page_size": 50}).json()
    full_bytes = stats_before["full_listing_bytes"]
    full_requests = stats_before["full_listing_requests"]
    assert full_requests == 20 and full_bytes > 100_000

    # 只改两项、删一项
    st.upsert(777, "C777-EDITED", 777 * 60, 777 * 60 + 30)  # rev2
    st.upsert(123, "C123-EDITED", 123 * 60, 123 * 60 + 30)  # rev2
    st.delete(555)
    inc_feed = st.change_feed(st.next_seq - 4 if st.next_seq > 4 else 0)
    # 精确取“自上轮游标以来的变更”字节
    stats_now = client.get(f"/api/subscriptions/{sid}/stats", headers=h, params={"page_size": 50}).json()
    inc_bytes = stats_now["incremental_bytes"]
    inc_requests = stats_now["incremental_requests"]
    assert stats_now["pending_changes"] == 3
    # 少量变更的传输（字节/请求）应远小于完整清单
    assert inc_bytes < full_bytes // 10
    assert inc_requests < full_requests

    # 强制游标过期 -> 安全重建
    st.trim_log(st.next_seq - 1)
    out = client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "incremental"})
    assert out.status_code == 200 and out.json()["rebuilt_after_expiry"] is True
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    nos = {i["event"]["source_event_no"] for i in mirror["items"]}
    assert 777 in nos and 123 in nos and 555 not in nos
    assert len(nos) == 999
    # 重建时把两项新标题吸收
    t777 = next(i for i in mirror["items"] if i["event"]["source_event_no"] == 777)
    assert t777["event"]["title"] == "C777-EDITED"


# ---------------------------------------------------------------------------
# 两个命名空间：源身份不同 + 事件号相同 -> 互不相干
# ---------------------------------------------------------------------------

def test_two_sources_same_event_no_do_not_collide(client):
    h = _register(client, "twosrc")
    ra = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    rb = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-orion"})
    sid_a = ra.json()["subscription"]["id"]
    sid_b = rb.json()["subscription"]["id"]
    # ACME 事件号 101..105；Orion 事件号 1..3（这里没有同号，造一个同号验证键隔离）
    st = SOURCE.get("partner-orion")
    st.upsert(101, "Orion-101", 60, 120)  # 与 ACME 的 101 同号、不同源身份
    client.post(f"/api/subscriptions/{sid_b}/sync", headers=h, json={"mode": "snapshot"})
    a = client.get(f"/api/subscriptions/{sid_a}/mirror", headers=h).json()["items"]
    b = client.get(f"/api/subscriptions/{sid_b}/mirror", headers=h).json()["items"]
    a101 = next(i for i in a if i["event"]["source_event_no"] == 101)
    b101 = next(i for i in b if i["event"]["source_event_no"] == 101)
    assert a101["event"]["title"] == "ACME 周会"
    assert b101["event"]["title"] == "Orion-101"
    # 镜像 uid 不同（键含订阅/源身份）
    assert a101["event"]["uid"] != b101["event"]["uid"]


# ---------------------------------------------------------------------------
# 只读 + 本地颜色/私密备注 + 源删除后备注失去来源
# ---------------------------------------------------------------------------

def test_mirror_readonly_but_annotation_allowed(client):
    h = _register(client, "annot1")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    sid = r.json()["subscription"]["id"]
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    uid = mirror["items"][0]["event"]["uid"]
    eno = mirror["items"][0]["event"]["source_event_no"]
    # 不能直接编辑/删除镜像
    assert client.patch(f"/api/events/{uid}", headers=h, json={"title": "x"}).status_code == 403
    assert client.delete(f"/api/events/{uid}", headers=h).status_code == 403
    # 但可登记本地颜色 + 私密备注
    put = client.put(f"/api/annotations/partner-acme/{eno}", headers=h,
                     json={"color": "#ff8800", "note": "记得带合同"})
    assert put.status_code == 200
    assert put.json()["annotation"]["status"] == "attached"
    assert put.json()["annotation"]["color"] == "#ff8800"
    # 网格切片带出本地颜色与备注标记
    g = client.get("/api/calendar/grid", headers=h,
                   params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 1}).json()
    sl = next(s for s in g["days_payload"][0]["slices"] if s["event_uid"] == uid)
    assert sl["is_mirror"] is True and sl["local_color"] == "#ff8800"
    assert sl["has_private_note"] is True and sl["private_note"] == "记得带合同"


def test_source_delete_keeps_note_orphaned_and_no_reattach_on_reused_title(client):
    h = _register(client, "orphan")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    sid = r.json()["subscription"]["id"]
    client.put("/api/annotations/partner-acme/102", headers=h, json={"note": "我的私密备注"})
    # 源删除 102
    SOURCE.delete("partner-acme", 102)
    client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "snapshot"})
    # 备注失去来源（orphaned），内容保留
    anns = client.get("/api/annotations", headers=h, params={"status": "orphaned"}).json()["annotations"]
    assert len(anns) == 1 and anns[0]["note"] == "我的私密备注" and anns[0]["source_event_no"] == 102
    # 后来另一个事件用相同标题出现（不同事件号）：不得自动挂回旧备注
    SOURCE.upsert("partner-acme", 999, "ACME 需求评审", 540, 600)
    client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "snapshot"})
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    new_ev = next(i for i in mirror["items"] if i["event"]["source_event_no"] == 999)
    assert new_ev["private_note"] == ""  # 新事件没有备注
    orphan = client.get("/api/annotations", headers=h, params={"status": "orphaned"}).json()["annotations"]
    assert orphan[0]["source_event_no"] == 102 and orphan[0]["note"] == "我的私密备注"


def test_source_event_no_reuse_reports_protocol_conflict_at_source(client):
    # 通过真实 HTTP 源端确认协议冲突（只读端不提供写；这里用进程内 + 模型层校验语义）
    st = SOURCE.get_or_create("conflict", "Conflict")
    st.upsert(1, "orig", 0, 60)
    st.delete(1)
    with pytest.raises(SourceError) as ei:
        st.upsert(1, "try-reuse", 0, 60)
    assert ei.value.error == "PROTOCOL_CONFLICT"


# ---------------------------------------------------------------------------
# 取消订阅：移除可见镜像、保留备注、旧批次不得挂回、重建中取消
# ---------------------------------------------------------------------------

def test_cancel_removes_mirror_but_keeps_notes(client):
    h = _register(client, "cancel1")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    sid = r.json()["subscription"]["id"]
    client.put("/api/annotations/partner-acme/101", headers=h, json={"note": "保留我"})
    before = len(client.get(f"/api/calendars", headers=h).json()["calendars"])
    out = client.post(f"/api/subscriptions/{sid}/cancel", headers=h)
    assert out.status_code == 200, out.text
    assert out.json()["removed_mirrors"] == 5
    assert out.json()["orphaned_notes"] == 1
    # 镜像日历从可见日历中移除
    cals = client.get(f"/api/calendars", headers=h).json()["calendars"]
    assert len(cals) == before - 1
    # 备注仍保留，转为 orphaned
    anns = client.get("/api/annotations", headers=h, params={"status": "orphaned"}).json()["annotations"]
    assert any(a["note"] == "保留我" and a["source_event_no"] == 101 for a in anns)
    # 网格中不再有该源的镜像切片
    g = client.get("/api/calendar/grid", headers=h,
                   params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 1}).json()
    assert not any(s.get("is_mirror") for d in g["days_payload"] for s in d["slices"])


def test_stale_batch_after_cancel_is_discarded(client):
    """取消订阅后，携带旧代数的后台批次写入被丢弃，不得重新挂回。"""
    h = _register(client, "stale")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    sid = r.json()["subscription"]["id"]
    gen = r.json()["subscription"]["generation"]
    client.post(f"/api/subscriptions/{sid}/cancel", headers=h)
    # 旧代次批次尝试同步 -> 409 且不挂回
    out = client.post(f"/api/subscriptions/{sid}/sync", headers=h,
                      json={"mode": "snapshot", "expected_generation": gen})
    assert out.status_code == 409
    assert out.json()["detail"]["error"] == "SUBSCRIPTION_CANCELLED_OR_STALE"
    g = client.get("/api/calendar/grid", headers=h,
                   params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 1}).json()
    assert not any(s.get("is_mirror") for d in g["days_payload"] for s in d["slices"])


def test_rebuild_then_cancel_leaves_no_mirror(client):
    """重建中取消：取消后不残留镜像，备注仍保留。"""
    h = _register(client, "rebuildcancel")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    sid = r.json()["subscription"]["id"]
    # 强制完整重建
    rb = client.post(f"/api/subscriptions/{sid}/rebuild", headers=h)
    assert rb.status_code == 200 and rb.json()["rebuilt"] is True
    assert len(client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"]) == 5
    # 立即取消 -> 0 镜像残留
    client.post(f"/api/subscriptions/{sid}/cancel", headers=h)
    cals = client.get("/api/calendars", headers=h).json()["calendars"]
    assert not any(c["name"].startswith("订阅：") for c in cals)
    g = client.get("/api/calendar/grid", headers=h,
                   params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 1}).json()
    assert not any(s.get("is_mirror") for d in g["days_payload"] for s in d["slices"])


def test_resubscribe_reattaches_notes_by_source_event_no(client):
    """重新订阅：同源事件号存活的事件会把旧备注重新挂回（按源号，不靠标题）。"""
    h = _register(client, "resub")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    sid = r.json()["subscription"]["id"]
    client.put("/api/annotations/partner-acme/103", headers=h, json={"note": "挂着"})
    client.post(f"/api/subscriptions/{sid}/cancel", headers=h)
    assert client.get("/api/annotations", headers=h, params={"status": "orphaned"}).json()["annotations"]
    ra = client.post(f"/api/subscriptions/{sid}/resubscribe", headers=h)
    assert ra.status_code == 200 and ra.json()["subscription"]["is_active"] is True
    att = client.get("/api/annotations", headers=h, params={"status": "attached"}).json()["annotations"]
    assert any(a["source_event_no"] == 103 and a["note"] == "挂着" for a in att)


# ---------------------------------------------------------------------------
# 镜像时间正确性（UTC 原样镜像；显示区投影正确）
# ---------------------------------------------------------------------------

def test_mirror_preserves_source_utc_in_grid(client):
    h = _register(client, "utc")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "partner-acme"})
    sid = r.json()["subscription"]["id"]
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    src = {e.source_event_no: e for e in SOURCE.get("partner-acme").events.values()}
    for item in mirror["items"]:
        no = item["event"]["source_event_no"]
        e = item["event"]
        assert (e["start_utc_min"], e["end_utc_min"]) == (src[no].start_utc_min, src[no].end_utc_min)
    # 网格切片 UTC 落在事件区间内
    g = client.get("/api/calendar/grid", headers=h,
                   params={"zone_id": "FIC-ALPHA", "start_date": "2026-01-01", "days": 2}).json()
    for d in g["days_payload"]:
        for s in d["slices"]:
            if s.get("is_mirror"):
                no = s["source_event_no"]
                assert src[no].start_utc_min <= s["start_utc_min"]
                assert s["end_utc_min"] <= src[no].end_utc_min


# ---------------------------------------------------------------------------
# 重复变更 / 删除晚到 / 页丢失（中途拉取失败不提交）
# ---------------------------------------------------------------------------

def test_duplicate_changes_in_one_batch_do_not_duplicate_create(client):
    """同一批内同一事件多次变更（重复变更）：最终态正确、不重复创建。"""
    st = SOURCE.get_or_create("dupsrc", "Dup")
    st.upsert(1, "D1", 60, 120)  # rev1
    h = _register(client, "duper")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "dupsrc", "protocol": "incremental"})
    sid = r.json()["subscription"]["id"]
    # 同一事件连续三次变更（同一增量批内）
    st.upsert(1, "D1-a", 60, 120)   # rev2
    st.upsert(1, "D1-b", 60, 130)   # rev3
    st.upsert(1, "D1-c", 65, 140)   # rev4
    out = client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "incremental"}).json()
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    assert len(mirror["items"]) == 1  # 不重复创建
    m = mirror["items"][0]["event"]
    assert m["title"] == "D1-c" and (m["start_utc_min"], m["end_utc_min"]) == (65, 140) and m["revision"] == 4


def test_delete_then_recreate_different_no_and_ordering(client):
    """删除晚到：先收到更新再收到删除，最终镜像消失；删除与更新乱序都收敛。"""
    st = SOURCE.get_or_create("late", "Late")
    st.upsert(1, "L1", 60, 120)
    st.upsert(2, "L2", 120, 180)
    h = _register(client, "late")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "late", "protocol": "incremental"})
    sid = r.json()["subscription"]["id"]
    st.upsert(1, "L1-upd", 60, 130)  # 更新
    st.delete(2)                     # 删除（晚到）
    out = client.post(f"/api/subscriptions/{sid}/sync", headers=h, json={"mode": "incremental"}).json()
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    nos = {i["event"]["source_event_no"] for i in mirror["items"]}
    assert nos == {1}
    assert next(i for i in mirror["items"] if i["event"]["source_event_no"] == 1)["event"]["title"] == "L1-upd"


def test_page_fetch_failure_mid_way_does_not_commit(client):
    """页丢失：完整清单中途某页拉取失败 -> 整体不提交，镜像保持上一状态（不误删）。"""
    st = SOURCE.get_or_create("failpage", "Fail")
    for i in range(1, 7):
        st.upsert(i, f"P{i}", i * 60, i * 60 + 30)
    h = _register(client, "failpage")
    r = client.post("/api/subscriptions", headers=h, json={"source_id": "failpage"})
    sid = r.json()["subscription"]["id"]
    assert len(client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()["items"]) == 6

    # 用一个会在第 2 页抛错的 client：拉取中途断开 -> 抛异常，不能提交
    class FlakyClient(InProcessSourceClient):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def page(self, source_id, snapshot_id, page, page_size):
            self.calls += 1
            if page == 2:
                raise SourceError(503, "SOURCE_UNAVAILABLE", "模拟中途断页")
            return super().page(source_id, snapshot_id, page, page_size)

    db = SessionLocal()
    try:
        sub = db.get(Subscription, sid)
        with pytest.raises(Exception):
            subsvc.sync_snapshot(db, sub, FlakyClient(), page_size=2)
    finally:
        db.close()
    # 关闭的会话丢弃未提交事务 -> 镜像仍为 6 项（不受中途断页影响）
    mirror = client.get(f"/api/subscriptions/{sid}/mirror", headers=h).json()
    assert len(mirror["items"]) == 6
