"""Hotline intake + safe-broadcast scenario tests (split-path 10s delay)."""

import time

import pytest
from fastapi.testclient import TestClient

from app.db import STATION_FILLER_TEXT
from app.main import create_app

DELAY = 10


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEWSROOM_DB", str(tmp_path / "hotline.db"))
    with TestClient(create_app()) as c:
        yield c


def h(token):
    return {"X-Token": token}


OP, SAFE, HOST, DIR, PROD, REP = (
    "op1-token", "safe1-token", "host-token", "dir1-token", "prod-token", "rep1-token",
)


def state(client, token=SAFE):
    return client.get("/api/state", headers=h(token)).json()["hotline"]


def register(client, name="听友老王", topic="高温作业", contact="13900001111", token=OP):
    r = client.post("/api/hotline/calls", headers=h(token),
                    json={"display_name": name, "topic": topic, "contact_real": contact})
    assert r.status_code == 200, r.text
    return r.json()["call_id"]


def consent(client, cid, ok=True, token=OP):
    r = client.post("/api/hotline/calls/consent", headers=h(token),
                    json={"call_id": cid, "consent": ok})
    assert r.status_code == 200, r.text


def connect(client, cid, token=OP):
    return client.post("/api/hotline/calls/connect", headers=h(token), json={"call_id": cid})


def caller(client, text, cid=None, token=OP):
    return client.post("/api/hotline/caller-text", headers=h(token),
                       json={"call_id": cid, "text": text})


def host_say(client, text, token=HOST):
    return client.post("/api/hotline/host-text", headers=h(token), json={"text": text})


def advance(client, seconds, token=DIR):
    r = client.post("/api/hotline/clock/advance", headers=h(token), json={"seconds": seconds})
    assert r.status_code == 200, r.text
    return r.json()["now_sec"]


def flag(client, segment_id, reason="含隐私", token=SAFE):
    return client.post("/api/hotline/flag", headers=h(token),
                       json={"segment_id": segment_id, "reason": reason})


def setup_connected(client):
    cid = register(client)
    consent(client, cid)
    assert connect(client, cid).status_code == 200
    return cid


def audience_texts(st):
    return [(x["at_sec"], x["kind"], x["text"]) for x in st["audience_path"]]


# ----------------------------------------------------------------- spec sample
def test_sample_timeline_split_delay(client):
    """题面样例：t0 来电 P(隐私)+主持合法介绍；t5 标记 P；t10 只替来电、主持介绍保留。
    正常来电 Q 在 t20 产生，主持 t30 才可听。"""
    cid = setup_connected(client)
    rp = caller(client, "P：我身份证号 110…（隐私）", cid)
    assert rp.status_code == 200
    p_id = rp.json()["segment_id"]
    assert host_say(client, "合法介绍：欢迎这位听友").status_code == 200

    # t0->t5：P 仍在观察窗，主持返听听不到
    advance(client, 5)
    st5 = state(client)
    assert st5["monitor_path"] == []
    assert [x["origin_sec"] for x in st5["raw_path"]] == [0]  # 安全岗可见原路
    # t5 释放前标记
    assert flag(client, p_id).json()["result"] == "cut_before_release"
    # 重复标记幂等
    assert flag(client, p_id).json()["result"] == "cut_before_release"

    # t5->t10
    advance(client, 5)
    st10 = state(client)
    aud = audience_texts(st10)
    assert (0, "host", "合法介绍：欢迎这位听友") in aud, "分路方式：主持介绍 t0 即时已播"
    assert (10, "filler", STATION_FILLER_TEXT) in aud, "切除秒听众只听到预批准台号"
    assert all("身份证" not in t for _, _, t in aud), "隐私原文绝不释放"
    assert st10["monitor_path"] == [], "被切除来电不会进入主持返听"
    review = st10["review"]
    assert review["caller_cut"] == 1 and review["caller_aired"] == 0
    assert review["legal_host_content_lost_sec"] == 0, "同秒主持内容不受牵连"
    assert review["filler_played"] == 1

    # 正常来电 Q 在 t20 产生
    advance(client, 10)  # now 20
    rq = caller(client, "Q：建议多设饮水点（正常）", cid)
    assert rq.json()["origin_sec"] == 20
    advance(client, 5)  # now 25：仍在 10 秒观察窗
    st25 = state(client)
    assert st25["monitor_path"] == [], "t25 主持还听不到 t20 的 Q"
    advance(client, 5)  # now 30
    st30 = state(client)
    monitor = [(x["at_sec"], x["origin_sec"], x["text"]) for x in st30["monitor_path"]]
    assert monitor == [(30, 20, "Q：建议多设饮水点（正常）")], "主持 t30 才听到 t20 的 Q"
    review = st30["review"]
    assert review["caller_aired"] == 1
    assert review["host_wait_sec"] == DELAY, "每条放行来电让主持多等 10 秒"
    assert review["program_delay_sec"] == DELAY


def test_host_never_sees_raw_path_or_contact(client):
    cid = setup_connected(client)
    caller(client, "私密内容", cid)
    op = state(client, OP)
    host = state(client, HOST)
    assert op["calls"][0]["contact_real"] == "13900001111", "接线岗可见真实联系方式"
    assert host["calls"][0]["contact_real"] is None, "主持不见真实联系方式"
    assert host["raw_path"] == [], "主持页面没有来电原路，无法偷听后即时转述"
    assert host["buffered"] == [], "主持不见观察缓冲原文"
    assert op["raw_path"] and op["buffered"], "接线/安全岗可见原路与缓冲"


# ----------------------------------------------------------------- consent / access
def test_connect_requires_consent_and_terminal_cannot_reconnect(client):
    cid = register(client)
    assert connect(client, cid).status_code == 403, "未同意不能接入（防接线员误接）"
    consent(client, cid, False)
    assert connect(client, cid).status_code == 403, "明确拒绝同意后不能接入"
    consent(client, cid, True)
    assert connect(client, cid).status_code == 200
    r = client.post("/api/hotline/calls/disconnect", headers=h(OP),
                    json={"call_id": cid, "reason": "通话结束"})
    assert r.status_code == 200
    assert connect(client, cid).status_code == 409, "已断开通话不能再次接入"


def test_consent_withdrawal_while_connected_drops_line(client):
    cid = setup_connected(client)
    caller(client, "撤回前的发言", cid)
    consent(client, cid, False)  # 撤回同意
    st = state(client)
    call = next(c for c in st["calls"] if c["id"] == cid)
    assert call["status"] == "disconnected" and call["consent_withdrawn"] == 1
    assert caller(client, "再说话", cid).status_code == 409, "撤回后不能再录入/接入"
    assert connect(client, cid).status_code == 409


def test_only_one_connected_call_at_a_time(client):
    a = setup_connected(client)
    b = register(client, name="听友老李", topic="路况")
    consent(client, b)
    assert connect(client, b).status_code == 409, "已有接入通话，不能并接第二通"
    client.post("/api/hotline/calls/disconnect", headers=h(OP),
                json={"call_id": a, "reason": "挂断"})
    assert connect(client, b).status_code == 200


# ----------------------------------------------------------------- buffering / switching
def test_call_switch_old_buffer_does_not_leak(client):
    a = setup_connected(client)
    caller(client, "A 第0秒", a)
    advance(client, 1)  # now 1
    caller_second = caller(client, "A 第1秒", a)
    assert caller_second.status_code == 200, "不同秒各可录入一条"
    # t2 断开 A：两条都还在观察窗，立即冲缓冲记未播
    advance(client, 1)
    client.post("/api/hotline/calls/disconnect", headers=h(OP),
                json={"call_id": a, "reason": "来电挂断"})
    st = state(client)
    a_items = [it for it in st["review"]["items"] if it["call_no"] == "HL-001"]
    assert all(it["disposition"] == "dropped" for it in a_items), "旧缓冲未播，不冒称播出"
    assert all("A 第" not in t for _, _, t in audience_texts(st)), "旧通话原文不泄漏到节目"

    b = register(client, name="听友老李", topic="公交")
    consent(client, b)
    assert connect(client, b).status_code == 200
    caller(client, "B 第2秒正常", b)
    advance(client, DELAY)  # 走完 B 的观察窗
    st = state(client)
    assert any("B 第2秒正常" == t for _, _, t in audience_texts(st)), "新通话正常放行"
    assert all("A 第" not in t for _, _, t in audience_texts(st))


def test_disconnect_flushes_unbroadcast_buffer(client):
    cid = setup_connected(client)
    caller(client, "还没播的内容", cid)
    advance(client, 3)
    client.post("/api/hotline/calls/disconnect", headers=h(OP),
                json={"call_id": cid, "reason": "信号中断"})
    advance(client, 20)  # 即使走过释放时刻也不能再播
    st = state(client)
    item = st["review"]["items"][0]
    assert item["disposition"] == "dropped" and item["disposition_cn"].startswith("未播")
    assert all(item["text"] != t for _, _, t in audience_texts(st))


def test_program_end_flushes_all_pending(client):
    cid = setup_connected(client)
    caller(client, "结束前1", cid)
    advance(client, 1)
    caller(client, "结束前2", cid)
    r = client.post("/api/hotline/end", headers=h(DIR))
    assert r.status_code == 200
    st = state(client)
    assert st["hotline_ended"] is True
    assert all(it["disposition"] in ("dropped", "cut") for it in st["review"]["items"])
    assert next(c for c in st["calls"] if c["id"] == cid)["status"] == "ended"
    # 结束后不能再接入或录入
    assert connect(client, cid).status_code == 409
    assert caller(client, "结束后内容", cid).status_code == 409
    assert host_say(client, "结束后主持话").status_code == 409
    # 一通新的排队来电在节目结束后同样不能接入（走结束护栏，而非终态护栏）
    fresh = register(client, name="结束后来电", topic="其他")
    consent(client, fresh)
    assert connect(client, fresh).status_code == 409


# ----------------------------------------------------------------- late exposure
def test_late_exposure_is_honest_and_holds_future(client):
    cid = setup_connected(client)
    rp = caller(client, "P：迟发现的隐私", cid)
    pid = rp.json()["segment_id"]
    advance(client, DELAY)  # t10 无人标记 -> 正常放行（已公开）
    st = state(client)
    assert st["review"]["items"][0]["disposition"] == "aired"
    advance(client, 2)  # t12 才发现
    out = flag(client, pid).json()
    assert out["result"] == "exposed_late" and out["released_sec"] == DELAY
    st = state(client)
    item = next(i for i in st["review"]["items"] if i["segment_id"] == pid)
    assert item["disposition"] == "exposed", "如实记为曾暴露，不伪造撤回/删除"
    assert st["safety_hold"] is True
    assert caller(client, "冻结期间的新内容", cid).status_code == 409, "立即停后续"
    # 编辑处置后解除冻结
    r = client.post("/api/hotline/hold/release", headers=h(SAFE),
                    json={"note": "已剪辑存档并报备，播报案情说明"})
    assert r.status_code == 200
    st = state(client)
    assert st["safety_hold"] is False
    item = next(i for i in st["review"]["items"] if i["segment_id"] == pid)
    # 暴露事实保留，只是标记已处置
    assert item["disposition"] == "exposed" and st["review"]["caller_exposed"] == 1


def test_cannot_flag_host_or_filler(client):
    setup_connected(client)
    rh = host_say(client, "主持的话")
    assert flag(client, rh.json()["segment_id"]).status_code == 409


# ----------------------------------------------------------------- safety offline
def test_safety_offline_default_block_then_resume(client):
    cid = setup_connected(client)
    assert client.post("/api/hotline/safety/offline", headers=h(SAFE)).status_code == 200
    r = caller(client, "无人观察期来电", cid)
    assert r.json()["blocked_offline"] is True
    advance(client, DELAY)
    st = state(client)
    assert st["review"]["items"][0]["disposition"] == "cut", "离线期内容默认阻断，不冒称正常播出"
    assert any(x["kind"] == "filler" for x in st["audience_path"]), "空缺播预批准台号"
    assert all("无人观察期来电" != t for _, _, t in audience_texts(st))

    # 恢复必须双确认
    bad = client.post("/api/hotline/safety/online", headers=h(SAFE), json={
        "call_id": cid, "confirm_same_call": True, "confirm_consent": False})
    assert bad.status_code == 422
    ok = client.post("/api/hotline/safety/online", headers=h(SAFE), json={
        "call_id": cid, "confirm_same_call": True, "confirm_consent": True})
    assert ok.status_code == 200
    r2 = caller(client, "恢复观察后来电", cid)
    assert r2.json()["blocked_offline"] is False
    advance(client, DELAY)
    st = state(client)
    assert any("恢复观察后来电" == t for _, _, t in audience_texts(st)), "恢复后新内容正常放行"


def test_safety_resume_requires_live_call(client):
    cid = setup_connected(client)
    client.post("/api/hotline/safety/offline", headers=h(SAFE))
    client.post("/api/hotline/calls/disconnect", headers=h(OP),
                json={"call_id": cid, "reason": "挂断"})
    r = client.post("/api/hotline/safety/online", headers=h(SAFE), json={
        "call_id": cid, "confirm_same_call": True, "confirm_consent": True})
    assert r.status_code == 409, "通话已不在接入中，不能确认恢复"


# ----------------------------------------------------------------- role guards
def test_role_guards(client):
    assert client.post("/api/hotline/calls", headers=h(HOST),
                       json={"display_name": "x"}).status_code == 403
    assert client.post("/api/hotline/flag", headers=h(OP),
                       json={"segment_id": 1}).status_code == 403
    assert client.post("/api/hotline/host-text", headers=h(REP),
                       json={"text": "x"}).status_code == 403
    assert client.post("/api/hotline/caller-text", headers=h(REP),
                       json={"text": "x"}).status_code == 403
    # 任意在岗角色都能读视图
    assert client.get("/api/hotline", headers=h(REP)).status_code == 200


# ----------------------------------------------------------------- server clock
def test_running_clock_keeps_ticking_across_requests(client):
    cid = setup_connected(client)
    assert client.post("/api/hotline/clock/start", headers=h(DIR)).status_code == 200
    t0 = state(client)["now_sec"]
    time.sleep(1.2)
    t1 = state(client)["now_sec"]
    assert t1 >= t0 + 1, "服务端时钟按真实时间走动，不依赖网页保持打开"
    caller(client, "走动中的来电", cid)  # 不报错即可


def test_clock_advance_blocked_while_running(client):
    client.post("/api/hotline/clock/start", headers=h(DIR))
    r = client.post("/api/hotline/clock/advance", headers=h(DIR), json={"seconds": 5})
    assert r.status_code == 409
    client.post("/api/hotline/clock/pause", headers=h(DIR))
    assert advance(client, 5) == 5


def test_clock_survives_client_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("NEWSROOM_DB", str(tmp_path / "restart.db"))
    with TestClient(create_app()) as c1:
        cid = setup_connected(c1)
        assert c1.post("/api/hotline/clock/start", headers=h(DIR)).status_code == 200
        connected = c1.get("/api/state", headers=h(DIR)).json()["hotline"]["connected_call_id"]
        assert connected == cid
    # 模拟进程重启：新 TestClient 连同一个库，时钟基准与接入状态都在库内
    with TestClient(create_app()) as c2:
        st = c2.get("/api/state", headers=h(DIR)).json()["hotline"]
        assert st["connected_call_id"] == cid
        assert st["clock_running"] is True


def test_review_classifies_each_source_not_generic_delete(client):
    cid = setup_connected(client)
    r_cut = caller(client, "会被切除", cid)
    advance(client, 2)
    flag(client, r_cut.json()["segment_id"])
    r_ok = caller(client, "正常播出", cid)
    advance(client, DELAY)
    st = state(client)
    disps = {it["segment_id"]: it["disposition"] for it in st["review"]["items"]}
    assert disps[r_cut.json()["segment_id"]] == "cut"
    assert disps[r_ok.json()["segment_id"]] == "aired"
    # 每条原文都能说出去向，而不是笼统显示“已删除”
    assert all(it["disposition_cn"] for it in st["review"]["items"])
