"""
Acceptance Checkers - acceptance-gate-hook 的模組化檢查器

每個 checker 負責單一檢查職責，由 orchestrator (acceptance-gate-hook.py) 協調呼叫。

套件匯入不執行任何 checker，單一模組缺失只影響取用它的呼叫端。
"""

import importlib

# 匯出名稱 -> 子模組名；取用時才匯入
_EXPORTS = {
    "extract_children_from_frontmatter": "ticket_parser",
    "get_ticket_status": "ticket_parser",
    "get_ticket_type": "ticket_parser",
    "is_doc_type": "ticket_parser",
    "is_ana_type": "ticket_parser",
    "check_children_completed": "children_checker",
    "check_children_completed_from_frontmatter": "children_checker",
    "collect_incomplete_descendants_from_frontmatter": "children_checker",
    "has_acceptance_record": "acceptance_checker",
    "verify_acceptance_record": "acceptance_checker",
    "check_error_pattern_conflicts": "error_pattern_checker",
    "filter_error_patterns_by_ticket_scope": "error_pattern_attribution",
    "check_5w1h_completeness": "five_w1h_checker",
    "check_execution_log_filled": "execution_log_checker",
    "check_custom_h2_sections": "custom_h2_checker",
    "find_custom_h2_sections": "custom_h2_checker",
    "check_self_check_visibility": "self_check_visibility_checker",
    "extract_spawned_tickets_from_frontmatter": "ana_spawned_checker",
    "check_ana_has_spawned_tickets": "ana_spawned_checker",
    "check_ana_spawn_consistency": "ana_spawn_consistency_checker",
    "collect_reverse_lineage_ids": "ana_spawn_consistency_checker",
    "find_pending_sibling_tickets": "sibling_checker",
    "rank_sibling_tickets": "sibling_checker",
    "check_multi_view_status": "multi_view_checker",
    "check_spawn_requests": "spawn_request_checker",
    "check_phase4_review_evidence": "phase4_review_checker",
    "check_god_ticket_scale": "god_ticket_scale_checker",
    "check_file_scope_diversity": "responsibility_scope_checker",
    "check_hook_protection_acceptance": "hook_protection_acceptance_checker",
    "touches_hook_protection_scope": "hook_protection_acceptance_checker",
    "check_experiment_artifact_residual": "experiment_artifact_checker",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    # 匯入失敗原樣拋出，由取用端決定如何處理
    module = importlib.import_module(f"{__name__}.{_EXPORTS[name]}")
    value = getattr(module, name)
    globals()[name] = value
    return value
