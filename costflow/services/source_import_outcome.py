"""Describe committed import receipts without claiming publication or repaint."""
from collections import Counter

from .i18n import current_language

_REASONS = {
    "physical_key_owned_by_another_parent": ("记录标识已属于另一流程", "Record identity belongs to another workflow"),
    "source_version_ambiguous": ("来源存在无法排序的不同版本", "Source versions cannot be ordered"),
    "cross_source_parent_requires_mapping": ("跨来源流程需要身份映射", "Cross-source workflow needs an identity mapping"),
    "deleted_parent_requires_review": ("已删除且有人工引用的流程需要复核", "Deleted workflow with manual references needs review"),
    "multiple_protected_parents": ("多个父记录存在人工引用", "Multiple parents have manual references"),
    "stale_or_unordered_source_version": ("来源版本过旧或时间不足以判定先后", "Source version is older or cannot be ordered"),
    "protected_snapshot_removal": ("来源缺失记录仍有受保护引用", "Missing source record still has protected references"),
}


def conflict_reasons(conflicts):
    language = 0 if current_language() == "zh" else 1
    counts = Counter(str(item.get("reason") or "unknown") for item in conflicts if isinstance(item, dict))
    return "; ".join(f"{_REASONS.get(reason, ('需复核的来源冲突', 'Source conflict requiring review'))[language]} ({reason}): {count}"
                     for reason, count in sorted(counts.items()))


def format_source_import_receipt(receipt):
    """Only call for a successful authoritative commit/result response."""
    zh = current_language() == "zh"
    conflicts = receipt.get("source_conflicts") or []
    changed = receipt.get("business_changed")
    if conflicts:
        title = (("部分更新已提交；冲突流程已保留" if changed is True else "来源冲突流程已保留；变更范围以回执为准") if zh else
                 ("Partial update committed; conflicting workflows retained" if changed is True else "Conflicting workflows retained; consult receipt for change scope"))
    elif changed is False:
        title = "导入检查完成；无业务变化" if zh else "Import checked; no business changes"
    else:
        title = "导入已提交；未报告来源冲突" if zh else "Import committed; no source conflicts reported"
    lines = [title]
    accepted = receipt.get("rows_imported")
    if type(accepted) is int and accepted >= 0:
        lines.append(f"接受源记录：{accepted}（包含未变化记录，不等于更新行数）" if zh else
                      f"Accepted source records: {accepted} (includes unchanged records; not an updated-row count)")
    if conflicts:
        lines.append(conflict_reasons(conflicts))
        numbers = sorted({str(item.get("request_no") or "") for item in conflicts if isinstance(item, dict)} - {""})
        if numbers:
            lines.append(("保留流程：" if zh else "Retained workflows: ") + ", ".join(numbers[:20])
                         + (" …" if len(numbers) > 20 else ""))
    if changed is not False:
        pending = any(isinstance(job, dict) and job.get("status") in {"queued", "running", "leased"}
                      for job in receipt.get("queued_jobs") or [])
        lines.append(("回执显示计算/发布任务待完成；尚未确认客户端显示完成" if pending else
                      "尚未确认投影发布和客户端显示完成") if zh else
                     ("Receipt reports pending compute/publication work; client display is not confirmed" if pending else
                      "Projection publication and client display completion are not confirmed"))
    return "\n".join(lines)


def source_timestamp_explanation():
    return ("时间为上次无来源冲突的导入记录时间；不代表本次所有数据已显示。冲突时保留旧时间，其他记录可能已提交。"
            if current_language() == "zh" else
            "Time records the last import without source conflicts, not completion of the current display. Conflicts retain the previous time; other records may have committed.")
