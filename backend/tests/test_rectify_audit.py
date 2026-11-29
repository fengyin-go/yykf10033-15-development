"""贷后检查批量下发整改 + 内审稽核认领抽查 场景测试。

场景：整组提交三项高风险检查（两项可立即下发，一项与上一轮整改责任冲突），
批量下发后稽核员认领抽查范围，处理旧待办后查阅当时的抽查记录。

直接 import 服务层而不起 FastAPI 服务，保证测试快速且可重复。
"""
from __future__ import annotations

import sys
import os
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import importlib
import app.seed as seed_mod
import app.store as store_mod


def _reload_store():
    importlib.reload(seed_mod)
    importlib.reload(store_mod)
    from app.store import store
    return store


def _run_tests():
    results = {"pass": 0, "fail": 0, "errors": []}

    def check(condition, msg):
        if condition:
            results["pass"] += 1
        else:
            results["fail"] += 1
            results["errors"].append(msg)
            print(f"  FAIL: {msg}")

    # ---------- 1. 种子场景：两个可立即下发 + 一个关联上一轮整改 ----------
    print("\n=== 场景1: 种子数据就绪 ===")
    store = _reload_store()
    from app.services import service_for
    from app.services import rectify_duty

    review_svc = service_for("review_report")
    audit_svc = service_for("internal_audit")

    r7 = store.find("review_report", 7)
    r8 = store.find("review_report", 8)
    r9 = store.find("review_report", 9)
    check(r7["status"] == "已审核" and "高" in r7["风险变化"], "场景1: 检查单#7 应已审核且高危，可立即下发")
    check(r8["status"] == "已审核" and "高" in r8["风险变化"], "场景1: 检查单#8 应已审核且高危，可立即下发")
    check(r9["关联合同"] == "CONT-0001", "场景1: 检查单#9 应关联高风险合同 CONT-0001")
    old_duty = rectify_duty.effective_duty("CONT-0001")
    check(old_duty is not None and old_duty["整改凭据"] == "RECT-2026-0001",
          "场景1: CONT-0001 应有上一轮有效整改责任 RECT-2026-0001")
    old_todo = store.find("internal_audit", 5)
    check(old_todo["status"] == "待确认" and old_todo["关联凭据"] == "RECT-2026-0001",
          "场景1: 上一轮抽查待办#5 应待认领")

    # ---------- 2. 批量下发：两成一冲突，逐条复核结果 ----------
    print("\n=== 场景2: 批量下发整改（整组三项） ===")
    duty_before = len(rectify_duty.all_duties())
    todo_before = len(store.rows("internal_audit"))
    batch = review_svc.run_batch_action([7, 8, 9], "下发整改")
    check(len(batch) == 3, f"场景2: 应返回3条逐条复核结果 (got {len(batch)})")
    by_id = {item["id"]: item for item in batch}
    check(by_id[7]["ok"] and "RECT-" in by_id[7]["message"], f"场景2: #7 应下发成功 (got {by_id[7]})")
    check(by_id[8]["ok"], f"场景2: #8 应下发成功 (got {by_id[8]})")
    check(not by_id[9]["ok"] and "RECT-2026-0001" in by_id[9]["message"] and "交接" in by_id[9]["message"],
          f"场景2: #9 应因上一轮责任交接中而冲突 (got {by_id[9]['message']})")
    check(len(rectify_duty.all_duties()) == duty_before + 2, "场景2: 整改责任档案应只新增2条有效责任")
    check(len(store.rows("internal_audit")) == todo_before + 2, "场景2: 内审应只新增2条抽查待办")
    check(store.find("review_report", 7)["status"] == "整改中", "场景2: #7 状态应为整改中")
    check(store.find("review_report", 9)["status"] == "已审核", "场景2: 冲突的#9 状态应保持已审核")

    # 同一风险事项不能同时存在两份有效整改责任
    check(rectify_duty.effective_duty("CONT-0001")["整改凭据"] == "RECT-2026-0001",
          "场景2: CONT-0001 有效责任仍应是旧凭据 RECT-2026-0001")
    again = review_svc.run_batch_action([7], "下发整改")
    check(not again[0]["ok"], "场景2: 整改中的#7 重复下发应被拒绝")
    check(sum(1 for d in rectify_duty.all_duties() if d["风险事项"] == "CONT-0002" and d["状态"] == "有效") == 1,
          "场景2: CONT-0002 应只有一份有效责任")

    # 同一合同新一轮已审核检查单下发，仍被唯一性拦截
    new_entry, _ = review_svc.create_entry({
        "关联合同": "CONT-0002", "检查类型": "逾期复查", "检查结论": "仍未回收",
        "风险变化": "高危", "检查日期": "2026-11-29", "检查人员": "风控专员A",
        "整改要求": "继续限期回收", "备注说明": "同合同复查",
    })
    review_svc.run_action(new_entry["id"], "审核检查")
    conflict = review_svc.run_batch_action([new_entry["id"]], "下发整改")
    check(not conflict[0]["ok"] and "两份有效整改责任" in conflict[0]["message"],
          f"场景2: 同合同新检查单下发应被唯一性拦截 (got {conflict[0]['message']})")

    # 新待办已生成且凭据属于本次批次
    new_todos = [row for row in store.rows("internal_audit") if row["id"] > 5]
    check(len(new_todos) == 2 and all(t["status"] == "待确认" for t in new_todos),
          "场景2: 应生成2条待认领的新抽查待办")
    check(len({t["下发批次"] for t in new_todos}) == 1, "场景2: 同批下发的待办应共享批次号")
    todo7 = next(t for t in new_todos if t["风险事项"] == "CONT-0002")
    todo8 = next(t for t in new_todos if t["风险事项"] == "CONT-0003")

    # ---------- 3. 稽核员认领：核验发布范围 + 并发唯一 ----------
    print("\n=== 场景3: 稽核员认领抽查范围 ===")
    # 并发认领同一待办：恰好一次有效
    outcomes: list[tuple[bool, str]] = []
    barrier = threading.Barrier(2)

    def _claim():
        barrier.wait()
        e, m = audit_svc.run_action(todo7["id"], "认领抽查")
        outcomes.append((e is not None, m))

    threads = [threading.Thread(target=_claim) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check(sum(1 for ok, _ in outcomes if ok) == 1,
          f"场景3: 并发认领同一风险事项应只成功一次 (got {outcomes})")
    check(store.find("internal_audit", todo7["id"])["status"] == "已认领",
          "场景3: 待办应处于已认领")

    dup, dup_msg = audit_svc.run_action(todo7["id"], "认领抽查")
    check(dup is None and "已认领" in dup_msg, f"场景3: 重复认领应被拒绝 (msg={dup_msg})")

    # 凭据未实际发布的待办不能认领（核验实际发布的范围）
    ghost = {
        "id": 900, "status": "待确认", "pending": True, "abnormal": False,
        "审计范围": "贷后高风险整改抽查-CONT-9999", "审计日期": "2026-11-29",
        "抽样笔数": "1", "问题笔数": "1", "审计结论": "待抽查", "审计人员": "待认领",
        "整改期限": "—", "备注说明": "伪造待办", "关联凭据": "RECT-2026-9999",
        "风险事项": "CONT-9999", "下发批次": "B20261129-999", "整改回写": "",
    }
    store.rows("internal_audit").append(ghost)
    g_entry, g_msg = audit_svc.run_action(900, "认领抽查")
    check(g_entry is None and "未实际发布" in g_msg, f"场景3: 未发布凭据的待办不能认领 (msg={g_msg})")
    check(store.find("internal_audit", 900)["pending"] is True,
          "场景3: 认领失败的待办不能漏出待复核列表")

    # ---------- 4. 确认整改回写内审抽查待办 ----------
    print("\n=== 场景4: 整改确认回写内审抽查待办 ===")
    entry, msg = review_svc.run_action(8, "确认整改")
    check(entry is not None and entry["status"] == "已整改", f"场景4: #8 确认整改应成功 (msg={msg})")
    check("回写" in msg, f"场景4: 结果应说明已回写 (msg={msg})")
    duty8 = next(d for d in rectify_duty.all_duties() if d["风险事项"] == "CONT-0003")
    check(duty8["状态"] == "已确认" and duty8["确认时间"], "场景4: CONT-0003 责任应已确认")
    check(store.find("internal_audit", todo8["id"])["整改回写"].startswith("已确认@"),
          "场景4: 抽查待办应收到整改回写")

    # 重复确认只生效一次
    again_entry, again_msg = review_svc.run_action(8, "确认整改")
    check(again_entry is None, f"场景4: 重复确认应被拒绝 (msg={again_msg})")

    # 已确认凭据属于实际发布范围，待办仍可认领；验收后算作已完成抽查
    a_entry, a_msg = audit_svc.run_action(todo8["id"], "认领抽查")
    check(a_entry is not None, f"场景4: 已确认凭据的待办应仍可认领 (msg={a_msg})")
    v_entry, v_msg = audit_svc.run_action(todo8["id"], "验收整改")
    check(v_entry is not None and v_entry["status"] == "已整改", f"场景4: 验收整改应成功 (msg={v_msg})")

    # 没有可执行整改责任的高风险事项不能算作已完成抽查
    bad_entry, bad_msg = audit_svc.run_action(900, "验收整改")
    check(bad_entry is None and "不能算作已完成的抽查" in bad_msg,
          f"场景4: 无整改责任的待办不能验收 (msg={bad_msg})")
    check(store.find("internal_audit", 900)["status"] == "待确认"
          and store.find("internal_audit", 900)["pending"] is True,
          "场景4: 验收失败后待办仍在待复核列表")

    # ---------- 5. 处理旧待办，旧凭据与原结论留档 ----------
    print("\n=== 场景5: 处理上一轮旧待办 ===")
    o_entry, o_msg = audit_svc.run_action(5, "认领抽查")
    check(o_entry is not None and o_entry["status"] == "已认领", f"场景5: 旧待办#5 应可认领 (msg={o_msg})")
    c_entry, c_msg = review_svc.run_action(4, "确认整改")
    check(c_entry is not None, f"场景5: 上一轮检查单#4 确认整改应成功 (msg={c_msg})")
    old = rectify_duty.find_by_credential("RECT-2026-0001")
    check(old["状态"] == "已确认", "场景5: 旧责任应转为已确认")
    check(old["整改结论"] == "限期启动催收并周报回款进度",
          "场景5: 原整改结论必须原样留档供旧抽查回访")
    check(store.find("internal_audit", 5)["整改回写"].startswith("已确认@"),
          "场景5: 旧待办应收到回写")
    v5, v5_msg = audit_svc.run_action(5, "验收整改")
    check(v5 is not None and v5["status"] == "已整改", f"场景5: 旧待办验收应成功 (msg={v5_msg})")

    # 旧责任确认后，同一合同才允许新一轮下发；旧凭据仍然保留
    new_round = review_svc.run_batch_action([9], "下发整改")
    check(new_round[0]["ok"], f"场景5: 旧责任确认后#9 应可下发 (got {new_round[0]['message']})")
    cont1_history = rectify_duty.history("CONT-0001")
    check(len(cont1_history) == 2, "场景5: CONT-0001 应有两份凭据档案（旧+新）")
    check(cont1_history[0]["整改凭据"] == "RECT-2026-0001" and cont1_history[0]["状态"] == "已确认",
          "场景5: 旧凭据 RECT-2026-0001 应保留在档案中")
    check(sum(1 for d in cont1_history if d["状态"] == "有效") == 1,
          "场景5: CONT-0001 仍只有一份有效责任")

    # ---------- 6. 普通审计单流程不回归 ----------
    print("\n=== 场景6: 普通审计单兼容 ===")
    store6 = _reload_store()
    e, m = service_for("internal_audit").run_action(3, "确认审计")
    check(e is not None and e["status"] == "已确认", f"场景6: 无凭据审计单确认审计不受影响 (msg={m})")
    e, m = service_for("internal_audit").run_action(3, "下发整改")
    check(e is not None and e["status"] == "待确认", f"场景6: 无凭据审计单下发整改不受影响 (msg={m})")

    # ---------- 汇总 ----------
    print(f"\n{'='*50}")
    print(f"批量下发与内审抽查测试结果: {results['pass']} 通过, {results['fail']} 失败")
    if results["errors"]:
        for e in results["errors"]:
            print(f"  - {e}")
    return results


if __name__ == "__main__":
    results = _run_tests()
    if results["fail"]:
        sys.exit(1)
    print("所有批量下发与内审抽查测试通过！")
    sys.exit(0)
