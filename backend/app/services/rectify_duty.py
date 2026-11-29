"""整改责任档案：贷后检查下发整改后发布的整改凭据与责任状态。

业务规则：
- 同一风险事项（关联合同）同一时间只允许存在一份"有效"整改责任；
  上一轮责任仍在处理交接时，本轮下发必须被拒绝，不能生成第二份有效责任。
- 已发布的整改凭据与原整改结论只增不改，确认/解除都另记状态，
  旧凭据永远留在档案里供旧抽查回访查阅。
- 发布、确认都经过同一把锁，并发确认同一风险事项也只能办理一次有效状态变更。
"""
from __future__ import annotations

import datetime as _dt
import threading
from typing import Any

import app.store as _store_mod

TABLE = "_rectify_duty"

# 发布 / 确认 / 认领核验共用的互斥锁，保证"检查-变更"是原子操作。
LOCK = threading.RLock()

_batch_counter = 0


def _store():
    return _store_mod.store


def _rows() -> list[dict[str, Any]]:
    return _store().rows(TABLE)


def _today() -> str:
    return _dt.date.today().isoformat()


def next_batch_no() -> str:
    """生成下发批次号：同批高风险事项共享一个批次，便于稽核按批抽查。"""
    global _batch_counter
    with LOCK:
        _batch_counter += 1
        return f"B{_dt.date.today():%Y%m%d}-{_batch_counter:03d}"


def all_duties() -> list[dict[str, Any]]:
    return list(_rows())


def history(risk_item: str) -> list[dict[str, Any]]:
    """某风险事项的全部整改凭据（含已确认/已解除的旧凭据），按发布先后排列。"""
    return [row for row in _rows() if row.get("风险事项") == risk_item]


def effective_duty(risk_item: str) -> dict[str, Any] | None:
    """当前唯一有效（可执行）的整改责任；没有则返回 None。"""
    for row in _rows():
        if row.get("风险事项") == risk_item and row.get("状态") == "有效":
            return row
    return None


def find_by_credential(credential: str) -> dict[str, Any] | None:
    for row in _rows():
        if row.get("整改凭据") == credential:
            return row
    return None


def published(risk_item: str) -> list[dict[str, Any]]:
    """实际发布过的凭据（有效或已确认），稽核员认领时据此核验范围。"""
    return [
        row for row in _rows()
        if row.get("风险事项") == risk_item and row.get("状态") in ("有效", "已确认")
    ]


def publish(review_entry: dict[str, Any], batch_no: str) -> tuple[dict[str, Any] | None, str]:
    """为已审核的高风险检查单发布一份整改责任（整改凭据）。

    同一风险事项已有有效责任时拒绝发布，返回冲突说明；
    成功时返回新建的责任记录。旧凭据与原整改结论不做任何改动。
    """
    risk_item = str(review_entry.get("关联合同", "")).strip()
    with LOCK:
        old = effective_duty(risk_item)
        if old is not None:
            return None, (
                f"合同{risk_item}上一轮整改责任{old['整改凭据']}仍在处理交接，"
                f"同一风险事项不能同时生成两份有效整改责任，本次下发被拒绝"
            )
        rows = _rows()
        duty = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "风险事项": risk_item,
            "来源检查单": review_entry.get("id"),
            "整改凭据": f"RECT-{_dt.date.today():%Y}-{len(rows) + 1:04d}",
            "整改结论": str(review_entry.get("整改要求", "")).strip() or "限期整改",
            "整改要求": str(review_entry.get("整改要求", "")).strip(),
            "状态": "有效",
            "下发批次": batch_no,
            "发布时间": _today(),
            "确认时间": "",
            "抽查待办": None,
        }
        rows.append(duty)
        return duty, f"整改凭据{duty['整改凭据']}已发布"


def confirm(duty: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """确认整改：有效责任转为已确认。并发/重复确认只生效一次。"""
    with LOCK:
        if duty.get("状态") != "有效":
            return None, f"整改责任{duty.get('整改凭据')}已确认或已解除，请勿重复办理"
        duty["状态"] = "已确认"
        duty["确认时间"] = _today()
        return duty, f"整改责任{duty['整改凭据']}已确认"
