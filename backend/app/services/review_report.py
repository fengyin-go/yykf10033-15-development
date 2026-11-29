"""贷后检查领域服务：审核联动报表，高风险事项可单笔/批量下发整改到内审稽核。

下发整改会发布整改凭据（整改责任档案）并生成内审抽查待办；
确认整改把结果回写到对应的内审抽查待办，供稽核员验收。
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

import app.store as _store_mod
from app.services import rectify_duty
from app.services.base import BaseModuleService


def _store():
    return _store_mod.store


def _today() -> str:
    return _dt.date.today().isoformat()


class ReviewReportService(BaseModuleService):
    MODULE = "review_report"
    ENTITY = "检查单"
    OPERATION_TERM = "审核检查"
    LIST_FIELDS = ["关联合同", "检查类型", "检查结论", "风险变化", "检查日期", "检查人员", "整改要求", "备注说明"]
    REQUIRED_FIELDS = ["关联合同", "检查类型", "检查结论"]
    STATUS_ORDER = ["草稿", "待审核", "已审核", "整改中", "已整改"]
    ACTION_RULES = {"审核检查": "已审核", "下发整改": "整改中", "确认整改": "已整改"}
    NEGATIVE_ACTIONS = []
    BATCH_ACTIONS = ["下发整改"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "下发整改":
            return self._issue_rectification(entry_id, batch_no=None)
        if action == "确认整改":
            return self._confirm_rectification(entry_id)
        result = super().run_action(entry_id, action)
        entry, msg = result
        if entry is not None and action == "审核检查":
            from app.services.data_flow import run_flow_for_action
            run_flow_for_action(self.MODULE, entry_id, entry.get("status", ""))
        return result

    def run_batch_action(self, entry_ids: list[int], action: str) -> list[dict[str, Any]]:
        """多选下发整改：同批共享一个批次号，逐条给出复核结果（成功/冲突/不适用）。"""
        if action != "下发整改":
            return super().run_batch_action(entry_ids, action)
        batch_no = rectify_duty.next_batch_no()
        results: list[dict[str, Any]] = []
        for entry_id in entry_ids:
            entry, message = self._issue_rectification(entry_id, batch_no)
            results.append({"id": entry_id, "ok": entry is not None, "message": message})
        return results

    # ------------------------------------------------------------------
    # 下发整改：发布整改凭据 + 生成内审抽查待办
    # ------------------------------------------------------------------
    def _issue_rectification(
        self, entry_id: int, batch_no: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        entry = _store().find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") != "已审核":
            return None, f"检查单#{entry_id}当前状态为「{entry.get('status')}」，仅已审核的检查单可下发整改"
        if "高" not in str(entry.get("风险变化", "")):
            return None, f"检查单#{entry_id}非高风险事项，无需下发整改"
        requirement = str(entry.get("整改要求", "")).strip()
        if requirement in ("", "无", "—"):
            return None, f"检查单#{entry_id}没有整改要求，不能下发整改"
        if batch_no is None:
            batch_no = rectify_duty.next_batch_no()
        duty, message = rectify_duty.publish(entry, batch_no)
        if duty is None:
            return None, f"检查单#{entry_id}下发失败：{message}"
        entry["status"] = "整改中"
        entry["pending"] = True
        todo = self._create_audit_todo(entry, duty)
        duty["抽查待办"] = todo["id"]
        return entry, (
            f"检查单#{entry_id}已下发整改：整改凭据{duty['整改凭据']}（批次{batch_no}），"
            f"已交内审稽核抽查待办#{todo['id']}"
        )

    def _create_audit_todo(self, entry: dict[str, Any], duty: dict[str, Any]) -> dict[str, Any]:
        """把本次真正生效的整改范围登记为内审稽核的抽查待办。"""
        rows = _store().rows("internal_audit")
        risk_item = duty["风险事项"]
        todo = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "status": "待确认",
            "pending": True,
            "abnormal": False,
            "审计范围": f"贷后高风险整改抽查-{risk_item}",
            "审计日期": _today(),
            "抽样笔数": "1",
            "问题笔数": "1",
            "审计结论": "待抽查",
            "审计人员": "待认领",
            "整改期限": "—",
            "备注说明": (
                f"贷后检查#{entry.get('id')}批次{duty['下发批次']}下发，"
                f"整改凭据{duty['整改凭据']}"
            ),
            "关联凭据": duty["整改凭据"],
            "风险事项": risk_item,
            "下发批次": duty["下发批次"],
            "整改回写": "",
        }
        rows.append(todo)
        return todo

    # ------------------------------------------------------------------
    # 确认整改：责任转为已确认，结果回写内审抽查待办
    # ------------------------------------------------------------------
    def _confirm_rectification(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        entry = _store().find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") != "整改中":
            return None, f"检查单#{entry_id}当前状态为「{entry.get('status')}」，仅整改中的检查单可确认整改"
        risk_item = str(entry.get("关联合同", "")).strip()
        duty = rectify_duty.effective_duty(risk_item)
        if duty is None:
            return None, f"合同{risk_item}没有可执行的整改责任，不能确认整改"
        confirmed, message = rectify_duty.confirm(duty)
        if confirmed is None:
            return None, message
        entry["status"] = "已整改"
        entry["pending"] = False
        writeback = self._writeback_audit_todo(confirmed)
        return entry, f"检查单#{entry_id}已确认整改，{message}，{writeback}"

    def _writeback_audit_todo(self, duty: dict[str, Any]) -> str:
        """把整改确认结果回写到内审抽查待办（只写回写字段，不动凭据与原结论）。"""
        for row in _store().rows("internal_audit"):
            if row.get("关联凭据") == duty["整改凭据"]:
                row["整改回写"] = f"已确认@{duty['确认时间']}"
                return f"结果已回写内审抽查待办#{row['id']}"
        return "未找到对应内审抽查待办"
