/// IT-E8 真實 App 改布林欄位（SPEC-009 FR-03〈純量值的寫法〉、FR-09；測試設計
/// §2.8）。
///
/// pump 真實 app root，由畫面操作，不直接呼叫寫入函式：驗的是畫面到寫入層有
/// 把欄位標明為布林。只以替身提供工作資料夾（不讀寫使用者的系統偏好設定）；
/// 掃描、git、檔案系統與 doc CLI 皆為真實實作。
///
/// 單獨執行：`fvm flutter test integration_test/edit_boolean_field_test.dart
/// -d macos`
library;

import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:graph_project_docs_manager/app/jump_targets.dart';
import 'package:graph_project_docs_manager/assembly/shell.dart';
import 'package:graph_project_docs_manager/corpus/frontmatter_classifier.dart';
import 'package:graph_project_docs_manager/corpus/parse_outcome.dart';
import 'package:graph_project_docs_manager/main.dart';
import 'package:graph_project_docs_manager/workspace/workspace_repository.dart';
import 'package:graph_project_docs_manager/workspace/workspace_types.dart';

import '../test/helpers/spec009/frontmatter_fixtures.dart';
import 'domain_view_v050.dart' show ensureItBinding;
import 'helpers/edit_fixture_repo.dart';

const Timeout _timeout = Timeout(Duration(seconds: 90));
const String _boolField = 'has_functional_requirements';

/// 回傳固定工作資料夾的替身。
class _FixedWorkspaceRepository implements WorkspaceRepository {
  _FixedWorkspaceRepository(String path) : _state = WorkspaceReady(path);

  final WorkspaceState _state;

  @override
  Future<WorkspaceState> restore() async => _state;

  @override
  Future<ChooseFolderResult> chooseFolder() async =>
      ChooseFolderSelected(_state);

  @override
  Future<ChooseFolderResult> openPath(String path) async =>
      ChooseFolderSelected(_state);

  @override
  Future<List<RecentProject>> loadRecentProjects() async => const [];

  @override
  Future<bool> addRecentProject(String path) async => true;

  @override
  Future<RecentProjectAvailability> probeRecentProject(String path) async =>
      const RecentProjectAvailable();

  @override
  Future<bool> saveRecentProjectCounts(
    String path,
    RecentProjectCounts counts,
  ) async => false;
}

/// 掃描、讀寫檔與 git 是真實非同步：輪詢到 [done] 成立，逾時指名步驟。
Future<void> _pumpUntil(
  WidgetTester tester,
  String step,
  bool Function() done,
) async {
  for (var i = 0; i < 300; i++) {
    await tester.pump(const Duration(milliseconds: 100));
    if (done()) return;
  }
  throw TestFailure('[$step] 30 秒內未達成');
}

Future<void> _tapWhenShown(WidgetTester tester, String key) async {
  final finder = find.byKey(Key(key));
  await _pumpUntil(tester, '等待 $key', () => finder.evaluate().isNotEmpty);
  await tester.ensureVisible(finder);
  await tester.pump(const Duration(milliseconds: 300));
  await tester.tap(finder);
  await tester.pump();
}

/// 啟動 App、開啟 fixture 工作區、進入 SPEC-900 的編輯模式。
Future<EditFixtureRepo> _openEditing(WidgetTester tester) async {
  final repo = (await tester.runAsync(EditFixtureRepo.r0Bool))!;
  addTearDown(repo.dispose);
  await tester.pumpWidget(
    ProviderScope(
      key: UniqueKey(),
      child: DocsManagerApp(
        locale: const Locale('zh'),
        repository: _FixedWorkspaceRepository(repo.workspaceRoot),
      ),
    ),
  );
  await _pumpUntil(
    tester,
    '導覽殼掛載',
    () => find.byType(AppShell).evaluate().isNotEmpty,
  );
  final container = ProviderScope.containerOf(
    tester.element(find.byType(AppShell)),
  );
  jumpToNodeDetail(container.read, 'SPEC-900');
  await _tapWhenShown(tester, 'action-nodeDetail-edit');
  await _pumpUntil(
    tester,
    '進入編輯模式',
    () => find
        .byKey(const Key('panel-nodeDetail-field-list'))
        .evaluate()
        .isNotEmpty,
  );
  return repo;
}

String _textOf(EditFixtureRepo repo) =>
    utf8.decode(repo.read(editTargetRelative));

Object? _parsed(EditFixtureRepo repo, String field) {
  final outcome = classifyFrontmatter(repo.read(editTargetRelative));
  return (outcome as Available).frontmatter[field];
}

/// 寫入前的全文只換掉目標行與 `updated` 行後，應與寫入後逐位元組相同。
void _expectOnlyChanged(String after, String oldValue, String newValue) {
  final updated = RegExp(r'^updated: .*$', multiLine: true);
  final expected = docBoolText.replaceFirst(oldValue, newValue);
  expect(after.replaceFirst(updated, ''), expected.replaceFirst(updated, ''));
}

void main() {
  ensureItBinding();

  testWidgets('IT-E8-1 單選鈕組選「否」：磁碟為不加引號的布林 false', (tester) async {
    final repo = await _openEditing(tester);
    expect(_parsed(repo, _boolField), isTrue);

    await _tapWhenShown(tester, 'option-nodeDetail-field-$_boolField-false');
    await _pumpUntil(tester, '寫入落檔', () => _textOf(repo) != docBoolText);

    expect(_textOf(repo), contains('$_boolField: false  # 行內註解\n'));
    expect(_parsed(repo, _boolField), isFalse);
    _expectOnlyChanged(
      _textOf(repo),
      '$_boolField: true',
      '$_boolField: false',
    );
  }, timeout: _timeout);

  testWidgets('IT-E8-2（正向對照）owner 單行改為 false：磁碟為字串 "false"', (tester) async {
    final repo = await _openEditing(tester);
    final input = find.descendant(
      of: find.byKey(const Key('input-nodeDetail-field-owner')),
      matching: find.byType(EditableText),
    );
    await tester.ensureVisible(input);
    await tester.enterText(input, 'false');
    await tester.pump();
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await _pumpUntil(tester, '寫入落檔', () => _textOf(repo) != docBoolText);

    expect(_textOf(repo), contains('owner: "false"\n'));
    expect(_parsed(repo, 'owner'), 'false');
    _expectOnlyChanged(_textOf(repo), 'owner: someone', 'owner: "false"');
  }, timeout: _timeout);
}
