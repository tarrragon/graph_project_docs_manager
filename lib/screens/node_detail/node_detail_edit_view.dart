/// 節點詳情編輯模式的畫面組裝（SPEC-001 §6〈編輯模式〉；SPEC-003 §3.6）。
///
/// 只組裝既有元件：正常態的「編輯欄位」鈕與其讀取失敗說明、編輯中的
/// `FieldList`。狀態與寫入由 `NodeDetailEditNotifier` 承載。
library;

import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:graph_project_docs_manager/app/edit_providers.dart';
import 'package:graph_project_docs_manager/components/components.dart';
import 'package:graph_project_docs_manager/edit/field_domain_source.dart';
import 'package:graph_project_docs_manager/l10n/app_localizations.dart';

import 'field_input_mapping.dart';
import 'node_detail_edit_notifier.dart';
import 'node_detail_fixtures.dart';
import 'node_detail_providers.dart';
import 'node_detail_state.dart';

/// 正常態的「編輯欄位」鈕（`action-nodeDetail-edit`）與讀取失敗說明。
///
/// 唯讀降級時 disabled，原因同唯讀降級徽章文字（SPEC-001 §1）；該節點型別
/// 沒有 1.0 可編輯欄位時不渲染。
class NodeDetailEditEntry extends ConsumerWidget {
  const NodeDetailEditEntry({super.key, required this.node});

  final NodeDetailFixture node;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    if (editableFieldKeysFor(node.type).isEmpty) return const SizedBox.shrink();
    final l10n = AppLocalizations.of(context);
    final reason = ref.watch(readonlyWorkspaceReasonProvider);
    final failed = ref.watch(nodeDetailEditReadFailedProvider) == node.id;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        ButtonRow(
          children: [
            AppButton(
              label: l10n.editFieldsAction,
              variant: AppButtonVariant.secondary,
              enabled: reason == null,
              disabledReason: reason == null ? null : _reasonText(l10n, reason),
              onPressed: () => _begin(ref),
              testKey: const Key('action-nodeDetail-edit'),
            ),
          ],
        ),
        if (failed)
          Badge.tag(
            key: const Key('badge-nodeDetail-edit-read-failed'),
            label: l10n.nodeDetailEditReadFailedMessage,
          ),
      ],
    );
  }

  String _reasonText(AppLocalizations l10n, ReadonlyWorkspaceReason reason) =>
      switch (reason) {
        ReadonlyWorkspaceReason.notGit => l10n.readonlyWorkspaceNotGitBadge,
        ReadonlyWorkspaceReason.gitMissing =>
          l10n.readonlyWorkspaceGitMissingBadge,
      };

  /// 需求：[SPEC-003 §3.6 編輯欄位] 讀取成功進入編輯中；notFound 轉原始檔
  /// 已消失（不出現 SnackBar）；其他讀取失敗維持正常並顯示說明。
  Future<void> _begin(WidgetRef ref) async {
    final failedHolder = ref.read(nodeDetailEditReadFailedProvider.notifier);
    failedHolder.state = null;
    final result = await ref
        .read(nodeDetailEditProvider.notifier)
        .begin(
          nodeId: node.id,
          nodeType: node.type,
          relativePath: node.filePath,
        );
    switch (result) {
      case NodeDetailEditBeginResult.started ||
          NodeDetailEditBeginResult.unavailable:
        return;
      case NodeDetailEditBeginResult.missing:
        ref.read(nodeDetailStateProvider.notifier).state = NodeDetailMissing(
          nodeId: node.id,
          lastKnownPath: node.filePath,
        );
      case NodeDetailEditBeginResult.readFailed:
        failedHolder.state = node.id;
    }
  }
}

/// 編輯中的 `FieldList`（`panel-nodeDetail-field-list`）：取代分隔線以上
/// 整區。元件依 SPEC-009 FR-09〈選項來源與來源不可用時的行為〉：SPEC domain、
/// PROP target_version 為 `ReferencePicker`（來源不可用時退回文字輸入）、布林
/// 欄位為 `AppRadioGroup`，其餘為文字輸入（列舉值域未匯出到型別表）。
class NodeDetailEditFieldList extends ConsumerWidget {
  const NodeDetailEditFieldList({
    super.key,
    required this.edit,
    required this.filePath,
  });

  final NodeDetailEditState edit;
  final String filePath;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final l10n = AppLocalizations.of(context);
    final notifier = ref.read(nodeDetailEditProvider.notifier);
    final source = ref.watch(fieldDomainSourceProvider);
    final options = <String, List<String>?>{
      'domain': ref.watch(domainOptionsProvider),
      'target_version': ref.watch(nodeDetailTargetVersionOptionsProvider),
    };
    return FieldList(
      testKey: const Key('panel-nodeDetail-field-list'),
      banner: _banner(l10n),
      writeInProgress: edit.writeInProgress,
      isBlocked: edit.phase == NodeDetailEditPhase.blocked,
      onDiscardAndReload: () =>
          notifier.discardAndReload(lastKnownPath: filePath),
      doneButton: AppButton(
        label: l10n.editDoneAction,
        onPressed: notifier.done,
        testKey: const Key('action-nodeDetail-edit-done'),
      ),
      fields: [
        for (final key in edit.fieldKeys)
          _field(l10n, key, source, options[key], notifier),
      ],
    );
  }

  NoticeBanner? _banner(AppLocalizations l10n) {
    final blocked = edit.phase == NodeDetailEditPhase.blocked;
    if (edit.phase == NodeDetailEditPhase.editing) return null;
    return NoticeBanner(
      variant: blocked
          ? NoticeBannerVariant.negative
          : NoticeBannerVariant.warning,
      message: blocked
          ? l10n.editBannerExternallyModifiedBlocked
          : l10n.editBannerExternallyModifiedWarning,
      testKey: const Key('panel-nodeDetail-edit-banner'),
      action: AppButton(
        label: l10n.editDiscardAndReloadAction,
        variant: AppButtonVariant.secondary,
        onPressed: () {},
        testKey: FieldList.reloadActionKey,
      ),
    );
  }

  FieldBlock _field(
    AppLocalizations l10n,
    String key,
    FieldDomainSource source,
    List<String>? options,
    NodeDetailEditNotifier notifier,
  ) {
    final element = inputElementFor(edit.nodeType, key, source);
    final (value, outOfDomain) = switch (element) {
      FieldInputElement.searchableDropdown when options != null => _picker(
        key,
        options,
        notifier,
      ),
      FieldInputElement.radioGroup when isBooleanField(edit.nodeType, key) =>
        _booleanRadio(l10n, key, notifier),
      _ => (_textInput(key, element, notifier), null),
    };
    return FieldBlock.editable(
      key: ValueKey('field-$key-${edit.generation}'),
      label: key,
      value: value,
      testKey: Key('card-nodeDetail-field-$key'),
      writeState: edit.writeStates[key],
      isDirty: edit.dirty.contains(key),
      isMultiLine: element == FieldInputElement.multiLine,
      requiredEmpty: edit.requiredEmpty.contains(key),
      outOfDomainValue: outOfDomain,
    );
  }

  /// 引用下拉與「不在選項內」的原值；空值（缺鍵或 null）視為未選。
  (Widget, String?) _picker(
    String key,
    List<String> options,
    NodeDetailEditNotifier notifier,
  ) {
    final value = edit.values[key] ?? '';
    final selected = value.isEmpty ? null : value;
    final picker = ReferencePicker(
      options: [
        for (final option in options)
          ReferenceOption(value: option, label: option),
      ],
      selected: selected,
      // 首項（清空）回傳 null，以空白草稿走清空判定。
      onChanged: (next) => notifier.submit(key, next ?? ''),
      semanticLabel: key,
      allowEmpty: key == 'target_version',
      testKey: Key('action-nodeDetail-field-$key'),
    );
    final outOfDomain = selected != null && !options.contains(selected);
    return (picker, outOfDomain ? selected : null);
  }

  /// 是／否單選鈕組。以解析後的型別判定：非布林值（含字串 `"true"`）沒有
  /// 選中項並顯示原值。
  (Widget, String?) _booleanRadio(
    AppLocalizations l10n,
    String key,
    NodeDetailEditNotifier notifier,
  ) {
    final parsed = frontmatterValueOf(edit.session.baseline, key);
    final radio = AppRadioGroup(
      options: [
        RadioOption(value: 'true', label: l10n.radioYes),
        RadioOption(value: 'false', label: l10n.radioNo),
      ],
      selected: parsed is bool ? '$parsed' : null,
      onChanged: (next) => notifier.submit(key, next),
      semanticLabel: key,
      testKey: Key('card-nodeDetail-field-$key'),
    );
    final outOfDomain = parsed != null && parsed is! bool;
    return (radio, outOfDomain ? '$parsed' : null);
  }

  Widget _textInput(
    String key,
    FieldInputElement element,
    NodeDetailEditNotifier notifier,
  ) {
    final value = edit.values[key] ?? '';
    void onSubmitted(String draft) => notifier.submit(key, draft);
    void onDirty(bool dirty) => notifier.setDirty(key, dirty);
    final failed = edit.writeStates[key]?.isShownFailure ?? false;
    return element == FieldInputElement.multiLine
        ? AppTextInput.multiLine(
            value: value,
            onSubmitted: onSubmitted,
            semanticLabel: key,
            testKey: Key('input-nodeDetail-field-$key'),
            hasError: failed,
            onDirtyChanged: onDirty,
          )
        : AppTextInput.singleLine(
            value: value,
            onSubmitted: onSubmitted,
            semanticLabel: key,
            testKey: Key('input-nodeDetail-field-$key'),
            hasError: failed,
            onDirtyChanged: onDirty,
          );
  }
}
