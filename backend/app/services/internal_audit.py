"""内审稽核领域服务：稽核员认领抽查待办、确认审计、验收整改。

抽查待办由贷后检查批量下发整改时生成。稽核员认领时核验实际发布的
整改范围（凭据真实存在且已发布），同一风险事项并发认领只生效一次；
没有可执行整改责任的高风险事项不能验收为已完成抽查。
"""
from __future__ import annotations

from typing import Any

import app.store as _store_mod
from app.services import rectify_duty
from app.services.base import BaseModuleService


def _store():
    return _store_mod.store


class InternalAuditService(BaseModuleService):
    MODULE = "internal_audit"
    ENTITY = "审计单"
    OPERATION_TERM = "确认审计"
    LIST_FIELDS = ["审计范围", "审计日期", "抽样笔数", "问题笔数", "审计结论", "审计人员", "整改期限", "备注说明"]
    REQUIRED_FIELDS = ["审计范围", "审计日期", "抽样笔数"]
    STATUS_ORDER = ["草稿", "待确认", "已认领", "已确认", "已整改"]
    ACTION_RULES = {"认领抽查": "已认领", "确认审计": "已确认", "下发整改": "待确认", "验收整改": "已整改"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "认领抽查":
            return self._claim(entry_id)
        if action == "确认审计":
            return self._confirm_audit(entry_id)
        if action == "验收整改":
            return self._accept(entry_id)
        return super().run_action(entry_id, action)

    # ------------------------------------------------------------------
    # 凭据档案：该待办风险事项的全部已发布整改凭据（含旧凭据与原整改结论）
    # ------------------------------------------------------------------
    def rectify_archive(self, entry_id: int) -> list[dict[str, Any]]:
        """旧抽查回访用：按发布时间列出该风险事项的全部整改凭据，只读不改。"""
        entry = _store().find(self.MODULE, entry_id)
        if entry is None:
            return []
        risk_item = str(entry.get("风险事项", "")).strip()
        if not risk_item:
            return []
        return rectify_duty.history(risk_item)

    # ------------------------------------------------------------------
    # 认领抽查：核验实际发布的整改范围，同一风险事项只认一次有效认领
    # ------------------------------------------------------------------
    def _claim(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        with rectify_duty.LOCK:
            entry = _store().find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if entry.get("status") != "待确认":
                return None, f"抽查待办#{entry_id}当前状态为「{entry.get('status')}」，已被认领或不待认领"
            credential = str(entry.get("关联凭据", "")).strip()
            if credential:
                duty = rectify_duty.find_by_credential(credential)
                if duty is None or duty.get("状态") not in ("有效", "已确认"):
                    return None, (
                        f"抽查待办#{entry_id}的整改凭据{credential}未实际发布，"
                        f"不在本次生效的整改范围内，不能认领"
                    )
                risk_item = duty["风险事项"]
                for row in _store().rows(self.MODULE):
                    if (
                        row is not entry
                        and row.get("风险事项") == risk_item
                        and row.get("status") == "已认领"
                    ):
                        return None, (
                            f"合同{risk_item}的抽查已由待办#{row['id']}认领，"
                            f"同一风险事项只能办理一次有效认领"
                        )
            entry["status"] = "已认领"
            entry["pending"] = True
            entry["审计人员"] = "稽核员"
            return entry, f"抽查待办#{entry_id}已认领，核验范围：整改凭据{credential or '无'}已实际发布"

    # ------------------------------------------------------------------
    # 确认审计：抽查待办须先认领，保证领取动作核验过发布范围
    # ------------------------------------------------------------------
    def _confirm_audit(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        entry = _store().find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if str(entry.get("关联凭据", "")).strip() and entry.get("status") != "已认领":
            return None, f"抽查待办#{entry_id}需先由稽核员认领，再确认审计"
        return super().run_action(entry_id, "确认审计")

    # ------------------------------------------------------------------
    # 验收整改：没有可执行整改责任的高风险事项不能算作已完成抽查
    # ------------------------------------------------------------------
    def _accept(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        entry = _store().find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        credential = str(entry.get("关联凭据", "")).strip()
        if credential:
            duty = rectify_duty.find_by_credential(credential)
            if duty is None or duty.get("状态") != "已确认" or not entry.get("整改回写"):
                return None, (
                    f"抽查待办#{entry_id}对应的高风险事项没有已确认的整改责任，"
                    f"不能算作已完成的抽查，仍保留在待复核列表"
                )
        return super().run_action(entry_id, "验收整改")
