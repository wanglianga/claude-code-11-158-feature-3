"""End-to-end walkthrough that drives the real HTTP API on fresh demo databases.

Each scenario boots its own uvicorn process against a throwaway SQLite file, so
the walkthrough is deterministic and leaves the demo database untouched.

    .venv/bin/python e2e_demo.py
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HARD = 12 * 3600 + 12 * 60
PASS, FAIL = 0, 0
PY = sys.executable


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL += 1
        print(f"  ✗ {label} {extra}")


class Server:
    def __init__(self, port):
        self.port = port
        self.tmp = tempfile.mkdtemp(prefix="newsroom-e2e-")
        self.db = os.path.join(self.tmp, "e2e.db")
        self.proc = None

    def start(self):
        env = dict(os.environ, NEWSROOM_DB=self.db)
        self.proc = subprocess.Popen(
            [PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(120):
            try:
                self.call("GET", "/api/users")
                return self
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("server did not start")

    def restart(self):
        self.proc.terminate()
        self.proc.wait(timeout=10)
        self.start()

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)

    def call(self, method, path, token=None, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Token"] = token
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}" + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")

    def state(self, token="prod-token"):
        return self.call("GET", "/api/state", token)[1]

    # helpers ------------------------------------------------------------
    def prepare(self):
        self.call("POST", "/api/segments/S10/script", "rep2-token",
                  {"content": "高温橙色预警，电网启动有序用电。"})
        self.call("POST", "/api/segments/S10/audio", "rep2-token", {"ready": True})
        self.call("POST", "/api/segments/S11/audio", "rep1-token", {"ready": True})
        self.call("POST", "/api/segments/S09/outline/confirm", "host-token",
                  {"text": "压缩版提纲", "points": [
                      {"key": "p2", "label": "补水与休息点", "sec": 60},
                      {"key": "p3", "label": "市民参与方式", "sec": 60}]})
        self.call("POST", "/api/segments/S10/outline/confirm", "host-token",
                  {"text": "压缩版提纲", "points": [
                      {"key": "p1", "label": "预警信息", "sec": 60},
                      {"key": "p2", "label": "电网保供", "sec": 60}]})


def scenario_compress_and_live():
    print("\n== 场景 A：压缩 2/2/2/2、开播门禁、并发开始、迟交稿、暂停、重开续播")
    s = Server(8111).start()
    try:
        st = s.state()
        check("时钟 12:04、距硬点 8:00", st["program"]["now_sec"] == HARD - 480)
        check("8 条已播事实不可改", len(st["facts"]) == 8)
        check("下一条 S09 未就绪（提纲未确认）", st["next"]["id"] == "S09" and not st["next"]["readiness"]["ready"])
        check("截止差额 2:00", st["recovery"]["gap_sec"] == 120)
        p = st["recovery"]["proposal"]
        durs = {i["id"]: (i["from_sec"], i["to_sec"]) for i in p["items"]}
        check("压缩建议 2/2/2/2（四栏目都在场）",
              durs["S09"] == (180, 120) and durs["S10"] == (180, 120)
              and durs["S11"] == (120, 120) and durs["S12"] == (120, 120), durs)
        check("提纲需改 2 处", p["outline_change_count"] == 2)
        check("开场门禁：S09 未确认不能开", s.call("POST", "/api/director/start", "dir1-token",
                                                    {"segment_id": "S09"})[0] == 409)
        check("不能跳过 S09 先开 S11", s.call("POST", "/api/director/start", "dir1-token",
                                               {"segment_id": "S11"})[0] == 409)

        code, _ = s.call("POST", "/api/recovery/approve", "prod-token", {"mode": "compress"})
        check("批准压缩成功", code == 200)
        st = s.state()
        s09 = next(x for x in st["segments"] if x["id"] == "S09")
        check("S09 缩到 2:00 且需主持重新确认",
              s09["duration_sec"] == 120 and s09["outline_status"] == "needs_reconfirm")
        check("提纲 diff 已给出改动位置", len(s09["outline_diff"]) == 1)
        code, _ = s.call("POST", "/api/segments/S09/outline/confirm", "host-token",
                         {"text": "旧提纲", "points": [
                             {"key": "p1", "label": "a", "sec": 60},
                             {"key": "p2", "label": "b", "sec": 60},
                             {"key": "p3", "label": "c", "sec": 60}]})
        check("按旧 3:00 提纲确认被拒", code == 409)
        s.prepare()
        st = s.state()
        check("补稿/音源/新提纲后 S09 可播", st["next"]["readiness"]["ready"] is True)

        results = []
        barrier = threading.Barrier(3)

        def fire(token):
            barrier.wait()
            results.append(s.call("POST", "/api/director/start", token, {"segment_id": "S09"}))

        threads = [threading.Thread(target=fire, args=(t,)) for t in ("dir1-token", "dir2-token")]
        [t.start() for t in threads]
        barrier.wait()
        [t.join() for t in threads]
        codes = sorted(c for c, _ in results)
        check("两导播同时点开始：一成功一冲突", codes == [200, 409], codes)
        st = s.state("dir1-token")
        check("只有 S09 一个正式在播段", st["current"]["id"] == "S09")
        check("只有一条未结束事实", len([f for f in st["facts"] if f["actual_end_sec"] is None]) == 1)
        check("开播时钟自动恢复走动", st["program"]["clock_running"] is True)

        snap = next(f for f in st["facts"] if f["segment_id"] == "S09")["script_snapshot"]
        code, _ = s.call("POST", "/api/segments/S09/script", "rep1-token",
                         {"content": "迟交的新访谈稿，增加一个必问问题。"})
        st = s.state()
        fact = next(f for f in st["facts"] if f["segment_id"] == "S09")
        check("旧稿迟交到已开播段：快照不变", code == 200 and fact["script_snapshot"] == snap)
        check("记录 late_script 事件", any(e["type"] == "late_script" and e["segment_id"] == "S09"
                                            for e in st["events"]))
        code, _ = s.call("POST", "/api/segments/S02/script", "rep2-token",
                         {"content": "要闻补充稿（已播段迟交）"})
        st = s.state()
        check("已播段迟交只归档，不改过去事实",
              code == 200 and next(f for f in st["facts"] if f["segment_id"] == "S02")["script_snapshot"]
              != "要闻补充稿（已播段迟交）")

        check("调整顺序不能移动在播段",
              s.call("POST", "/api/plan/reorder", "prod-token",
                     {"ordered_ids": ["S10", "S11", "S12", "S09"]})[0] == 409)
        check("调整剩余顺序成功",
              s.call("POST", "/api/plan/reorder", "prod-token",
                     {"ordered_ids": ["S11", "S10", "S12"]})[0] == 200)
        st = s.state()
        check("在播段仍为 S09", st["current"]["id"] == "S09")

        code, _ = s.call("POST", "/api/clock/pause", "dir1-token", {"note": "等主持调整"})
        check("导播暂停时钟", code == 200 and s.state()["program"]["clock_running"] is False)
        now_frozen = s.state()["program"]["now_sec"]
        time.sleep(1.5)
        check("暂停期间时钟冻结", s.state()["program"]["now_sec"] == now_frozen)

        s.restart()
        st = s.state("dir2-token")
        check("重开应用后继续当前节目（S09 仍在播）", st["current"] and st["current"]["id"] == "S09")
        check("重开后时钟仍暂停", st["program"]["clock_running"] is False)
        check("重开后事实仍为一条未结束", len([f for f in st["facts"] if f["actual_end_sec"] is None]) == 1)

        code, r = s.call("POST", "/api/director/stop", "dir2-token", {})
        check("结束本段记录实际时间", code == 200 and r["actual_sec"] > 0)
        st = s.state()
        check("S09 转已播且事实封口",
              next(x for x in st["segments"] if x["id"] == "S09")["status"] == "aired"
              and next(f for f in st["facts"] if f["segment_id"] == "S09")["actual_end_sec"] is not None)
        check("暂停期间结束，实际结束时间不晚于暂停时刻",
              next(f for f in st["facts"] if f["segment_id"] == "S09")["actual_end_sec"] <= now_frozen + 1e-6)
    finally:
        s.stop()


def scenario_withdraw():
    print("\n== 场景 B：整段撤出 3/3/2，撤段后仍到达准备消息")
    s = Server(8112).start()
    try:
        st = s.state()
        check("撤出前差额 2:00", st["recovery"]["gap_sec"] == 120)
        check("必播 S12 不可撤", s.call("POST", "/api/recovery/approve", "prod-token",
                                         {"mode": "withdraw", "withdraw_ids": ["S12"]})[0] == 409)
        check("撤出两个非必播段超时也会被拒",
              s.call("POST", "/api/recovery/approve", "prod-token",
                     {"mode": "withdraw", "withdraw_ids": ["S09", "S11"]})[0] == 409)
        code, _ = s.call("POST", "/api/recovery/approve", "prod-token",
                         {"mode": "withdraw", "withdraw_ids": ["S11"]})
        check("撤出服务资讯 S11 成功", code == 200)
        st = s.state()
        planned = [x for x in st["segments"] if x["status"] == "planned"]
        check("撤出后 3/3/2（S09 3:00、S10 3:00、S12 2:00）",
              [(x["id"], x["duration_sec"]) for x in planned]
              == [("S09", 180), ("S10", 180), ("S12", 120)])
        check("撤出后差额归零", st["recovery"]["gap_sec"] == 0)
        s11 = next(x for x in st["segments"] if x["id"] == "S11")
        check("撤段有未播去向与原因", s11["unplayed_reason"] and s11["status"] == "withdrawn")
        check("撤段稿件保留归档", s11["script_version"] >= 1)
        s.call("POST", "/api/segments/S11/script", "rep1-token", {"content": "撤后补交稿"})
        s.call("POST", "/api/segments/S11/audio", "rep1-token", {"ready": True})
        st = s.state()
        check("撤段后仍到达的稿件/音源消息不改排出安排",
              next(x for x in st["segments"] if x["id"] == "S11")["status"] == "withdrawn")
        check("记录 prep_after_withdraw 事件",
              any(e["type"] == "prep_after_withdraw" for e in st["events"]))
        check("撤段后计划合计仍等于剩余时间",
              st["recovery"]["total_sec"] == st["recovery"]["remaining_sec"])
    finally:
        s.stop()


def scenario_late_show_unrecoverable():
    print("\n== 场景 C：前段拖时、无法恢复、导播申请临时处置")
    s = Server(8113).start()
    try:
        s.call("POST", "/api/clock/pause", "dir1-token", {"note": "演示暂停"})
        s.call("POST", "/api/clock/advance", "dir1-token", {"seconds": 180, "note": "采访多拖一分钟"})
        st = s.state()
        check("推进 3:00 后剩余约 5:00", abs(st["program"]["remaining_sec"] - 300) <= 3)
        check("差额增至 5:00", st["recovery"]["gap_sec"] == 300)
        check("仅压缩 2:00 不足，建议标为不可行", st["recovery"]["proposal"]["feasible"] is False)
        check("撤 S11 后仍超时，被拒",
              s.call("POST", "/api/recovery/approve", "prod-token",
                     {"mode": "withdraw", "withdraw_ids": ["S11"]})[0] == 409)
        check("时钟运行时不能演示推进",
              (s.call("POST", "/api/clock/resume", "dir1-token", {})[0] == 200
               and s.call("POST", "/api/clock/advance", "dir1-token", {"seconds": 60})[0] == 409))
        s.call("POST", "/api/clock/pause", "dir1-token", {})
        s.call("POST", "/api/clock/advance", "dir1-token", {"seconds": 185})
        st = s.state()
        check("剩余已低于必播最短 2:00 → 无法恢复",
              st["recovery"]["unrecoverable"] is True,
              f"remaining={st['recovery']['remaining_sec']} must={st['recovery']['must_min_sec']}")
        check("无法恢复时禁止自动批准方案",
              s.call("POST", "/api/recovery/approve", "prod-token", {"mode": "compress"})[0] == 409)
        check("应用不自动删必播：S12 仍在计划内",
              any(x["id"] == "S12" for x in st["segments"] if x["status"] == "planned"))
        check("导播可申请临时处置",
              s.call("POST", "/api/override/request", "dir1-token",
                     {"reason": "必播台号最短 2:00 超过剩余时间，申请临时处置"})[0] == 200)
        check("申请已登记",
              s.state()["program"]["override_requested"] == 1)
        check("制片人受理",
              s.call("POST", "/api/override/ack", "prod-token")[0] == 200)
        check("受理后清除申请标记", s.state()["program"]["override_requested"] == 0)
    finally:
        s.stop()


def _hl_state(s, token="safe1-token"):
    return s.call("GET", "/api/state", token)[1]["hotline"]


def _hl_register(s, name, topic, contact="13900001111"):
    code, r = s.call("POST", "/api/hotline/calls", "op1-token",
                     {"display_name": name, "topic": topic, "contact_real": contact})
    assert code == 200, r
    return r["call_id"], r["call_no"]


def _hl_consent_connect(s, cid):
    assert s.call("POST", "/api/hotline/calls/consent", "op1-token",
                  {"call_id": cid, "consent": True})[0] == 200
    assert s.call("POST", "/api/hotline/calls/connect", "op1-token",
                  {"call_id": cid})[0] == 200


def scenario_hotline_sample_and_guards():
    print("\n== 场景 D：热线分路延时样例时间线 + 同意/单通/角色门禁")
    s = Server(8114).start()
    try:
        cid, no = _hl_register(s, "听友老王", "高温作业")
        check("未同意不能接入（防误接）",
              s.call("POST", "/api/hotline/calls/connect", "op1-token", {"call_id": cid})[0] == 403)
        _hl_consent_connect(s, cid)

        code, rp = s.call("POST", "/api/hotline/caller-text", "op1-token",
                          {"call_id": cid, "text": "P：我身份证号 110…（隐私）"})
        check("t0 录入隐私来电 P，进入 10 秒观察", code == 200 and rp["release_at_sec"] == 10)
        check("主持 t0 发言即时上听众支路",
              s.call("POST", "/api/hotline/host-text", "host-token",
                     {"text": "合法介绍：欢迎这位听友"})[0] == 200)
        s.call("POST", "/api/hotline/clock/pause", "dir1-token", {})
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 5})
        check("t5 释放前标记即阻断",
              s.call("POST", "/api/hotline/flag", "safe1-token",
                     {"segment_id": rp["segment_id"], "reason": "含身份证号"})[1]["result"]
              == "cut_before_release")
        check("重复标记幂等不报错",
              s.call("POST", "/api/hotline/flag", "safe1-token",
                     {"segment_id": rp["segment_id"], "reason": "再标一次"})[0] == 200)
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 5})  # now 10
        st = _hl_state(s)
        aud = [(x["at_sec"], x["kind"], x["text"]) for x in st["audience_path"]]
        check("t10 听众听到主持介绍（保留同秒合法主持内容）",
              (0, "host", "合法介绍：欢迎这位听友") in aud)
        check("t10 隐私秒被替换为预批准台号填充",
              any(k == "filler" and t == st["filler_text"] for _, k, t in aud))
        check("隐私原文从未进入任何一路播出",
              all("身份证" not in t for _, _, t in aud) and st["monitor_path"] == [])
        check("复盘：切除 1、放行 0、合法主持内容损失 0",
              st["review"]["caller_cut"] == 1 and st["review"]["caller_aired"] == 0
              and st["review"]["legal_host_content_lost_sec"] == 0)

        cid2, _ = _hl_register(s, "听友老李", "路况")
        assert s.call("POST", "/api/hotline/calls/consent", "op1-token",
                      {"call_id": cid2, "consent": True})[0] == 200
        check("同一时刻只能接通一通（已同意的第二通仍被拒）",
              s.call("POST", "/api/hotline/calls/connect", "op1-token",
                     {"call_id": cid2})[0] == 409)
        cid3, _ = _hl_register(s, "未同意听众", "投诉")
        check("接线员误接未同意人被拒",
              s.call("POST", "/api/hotline/calls/connect", "op1-token",
                     {"call_id": cid3})[0] == 403)

        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 10})  # now 20
        code, rq = s.call("POST", "/api/hotline/caller-text", "op1-token",
                          {"call_id": cid, "text": "Q：建议多设饮水点（正常）"})
        check("正常来电 Q 在 t20 产生", code == 200 and rq["origin_sec"] == 20)
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 5})  # now 25
        check("t25 主持仍听不到 t20 的 Q（10 秒观察窗）", _hl_state(s)["monitor_path"] == [])
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 5})  # now 30
        st = _hl_state(s)
        check("主持 t30 才听到 t20 的 Q",
              [(x["at_sec"], x["origin_sec"]) for x in st["monitor_path"]] == [(30, 20)])
        check("复盘量化：主持等待 10s、节目来电延时 10s、台号填充 1 次",
              st["review"]["host_wait_sec"] == 10 and st["review"]["program_delay_sec"] == 10
              and st["review"]["filler_played"] == 1)

        host_view = _hl_state(s, "host-token")
        op_view = _hl_state(s, "op1-token")
        check("主持看不到来电原路（无法偷听转述）", host_view["raw_path"] == [])
        check("主持看不到真实联系方式", all(c["contact_real"] is None for c in host_view["calls"]))
        check("接线岗可见真实联系方式", op_view["calls"][0]["contact_real"] == "13900001111")
    finally:
        s.stop()


def scenario_hotline_exposure_and_end():
    print("\n== 场景 E：迟发现暴露、安全员离线默认阻断、断开/结束冲缓冲与复盘去向")
    s = Server(8115).start()
    try:
        s.call("POST", "/api/hotline/clock/pause", "dir1-token", {})
        cid, no = _hl_register(s, "听友老赵", "社保")
        _hl_consent_connect(s, cid)
        code, rx = s.call("POST", "/api/hotline/caller-text", "op1-token",
                          {"call_id": cid, "text": "X：迟发现的隐私"})
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 10})  # now10 已播
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 2})   # now12 才发现
        code, flag = s.call("POST", "/api/hotline/flag", "safe1-token",
                            {"segment_id": rx["segment_id"], "reason": "第12秒才发现"})
        check("第12秒迟发现：如实记 exposed，不伪造撤回",
              code == 200 and flag["result"] == "exposed_late" and flag["released_sec"] == 10)
        st = _hl_state(s)
        check("立即安全冻结并停后续", st["safety_hold"] is True
              and s.call("POST", "/api/hotline/caller-text", "op1-token",
                         {"call_id": cid, "text": "冻结期内容"})[0] == 409)
        check("编辑处置后解除冻结",
              s.call("POST", "/api/hotline/hold/release", "safe1-token",
                     {"note": "已剪辑存档并播报案情"})[0] == 200)

        check("安全员置离线", s.call("POST", "/api/hotline/safety/offline", "safe1-token", {})[0] == 200)
        code, ry = s.call("POST", "/api/hotline/caller-text", "op1-token",
                          {"call_id": cid, "text": "Y：无人观察期内容"})
        check("离线期录入即默认拒绝标记", code == 200 and ry["blocked_offline"] is True)
        check("恢复缺双确认被拒",
              s.call("POST", "/api/hotline/safety/online", "safe1-token",
                     {"call_id": cid, "confirm_same_call": True,
                      "confirm_consent": False})[0] == 422)
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 10})
        st = _hl_state(s)
        check("离线期内容未冒称正常播出（cut + 台号）",
              any(it["text"].startswith("Y") and it["disposition"] == "cut"
                  for it in st["review"]["items"])
              and any(x["kind"] == "filler" for x in st["audience_path"]))
        check("双确认后恢复观察",
              s.call("POST", "/api/hotline/safety/online", "safe1-token",
                     {"call_id": cid, "confirm_same_call": True,
                      "confirm_consent": True})[0] == 200)
        code, rz = s.call("POST", "/api/hotline/caller-text", "op1-token",
                          {"call_id": cid, "text": "Z：恢复观察后正常"})
        check("恢复后新内容不再默认阻断", code == 200 and rz["blocked_offline"] is False)
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 10})
        st = _hl_state(s)
        check("恢复后内容正常放行",
              any(x["kind"] == "caller" and x["text"].startswith("Z") for x in st["audience_path"]))

        # 切换通话：旧通话断开，未播缓冲冲掉
        assert s.call("POST", "/api/hotline/calls/disconnect", "op1-token",
                      {"call_id": cid, "reason": "老赵挂断"})[0] == 200
        cid2, no2 = _hl_register(s, "听友小钱", "公交")
        _hl_consent_connect(s, cid2)
        code, rw = s.call("POST", "/api/hotline/caller-text", "op1-token",
                          {"call_id": cid2, "text": "W：还没播就断线"})
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 3})
        s.call("POST", "/api/hotline/calls/disconnect", "op1-token",
               {"call_id": cid2, "reason": "信号中断"})
        s.call("POST", "/api/hotline/clock/advance", "dir1-token", {"seconds": 20})
        st = _hl_state(s)
        w_item = next(it for it in st["review"]["items"] if it["text"].startswith("W"))
        check("断线时未播缓冲如实记 dropped，不冒称播出",
              w_item["disposition"] == "dropped"
              and all(x["text"] != w_item["text"] for x in st["audience_path"]))
        check("已断开通话不能再次接入",
              s.call("POST", "/api/hotline/calls/connect", "op1-token",
                     {"call_id": cid2})[0] == 409)

        code, review = s.call("POST", "/api/hotline/end", "dir1-token", {})
        check("节目结束返回复盘", code == 200)
        st = _hl_state(s)
        check("节目结束标记置位且无遗留 pending",
              st["hotline_ended"] is True
              and all(it["disposition"] != "pending" for it in st["review"]["items"]))
        check("每条原文都有明确去向（未播/已播/切除/暴露），而非笼统已删除",
              all(it["disposition_cn"] for it in st["review"]["items"])
              and {it["disposition"] for it in st["review"]["items"]}
              <= {"aired", "cut", "exposed", "dropped"})
    finally:
        s.stop()


def main():
    for fn in (scenario_compress_and_live, scenario_withdraw, scenario_late_show_unrecoverable,
               scenario_hotline_sample_and_guards, scenario_hotline_exposure_and_end):
        fn()
    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
