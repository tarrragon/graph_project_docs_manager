// 需求：1.0.0-W3-553.17。寫入清單讀取端 provider：清單列隨 Edit domain 的
// 寫入與驗證結果重建；失敗計數只計 `failed`／`unavailable`（SPEC-001 §12）。
library;

import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:graph_project_docs_manager/edit/edit_file_port.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:graph_project_docs_manager/app/edit_providers.dart';
import 'package:graph_project_docs_manager/app/write_list_providers.dart';
import 'package:graph_project_docs_manager/edit/edit_session.dart';
import 'package:graph_project_docs_manager/edit/edit_workspace.dart';
import 'package:graph_project_docs_manager/edit/session_write_list.dart';
import 'package:graph_project_docs_manager/edit/workspace_relative_path.dart';
import 'package:graph_project_docs_manager/edit/write_result.dart';
import 'package:graph_project_docs_manager/workspace/current_workspace_provider.dart';
import 'package:graph_project_docs_manager/workspace/workspace_types.dart';

import '../../helpers/spec009/edit_gate_harness.dart';
import '../../helpers/spec009/fake_edit_file_port.dart';
import '../../helpers/spec009/fake_edit_git_port.dart';
import '../../helpers/spec009/fake_validator_port.dart';
import '../../helpers/spec009/frontmatter_fixtures.dart';

/// 兩個專案根與真實 `editWorkspaceProvider`：只替換 port 與工作區狀態，
/// 切換專案會實際重建 EditWorkspace。
class _TwoProjects {
  _TwoProjects._(this.container, this.files, this.rootA, this.rootB);

  final ProviderContainer container;
  final FakeEditFilePort files;
  final String rootA;
  final String rootB;

  static _TwoProjects create() {
    String newRoot() {
      final dir = Directory.systemTemp.createTempSync('write_list_switch_');
      addTearDown(() => dir.deleteSync(recursive: true));
      return dir.resolveSymbolicLinksSync();
    }

    final rootA = newRoot();
    final rootB = newRoot();
    final files = FakeEditFilePort();
    for (final root in [rootA, rootB]) {
      Directory('$root/docs/spec/x').createSync(recursive: true);
      files.files['$root/$targetRelative'] = fixtureBytes(docPlainText);
    }
    final container = ProviderContainer(
      overrides: [
        editGitPortProvider.overrideWithValue(
          FakeEditGitPort.repo(head: fixtureBytes(docPlainText)),
        ),
        editFilePortProvider.overrideWithValue(files),
        editValidatorPortProvider.overrideWithValue(FakeValidatorPort()),
      ],
    );
    addTearDown(container.dispose);
    return _TwoProjects._(container, files, rootA, rootB);
  }

  Future<EditWorkspace> switchTo(String root) async {
    container.read(currentWorkspaceStateProvider.notifier).state =
        WorkspaceReady(root);
    final workspace = await container.read(editWorkspaceProvider.future);
    return workspace!;
  }

  Future<EditSession> begin(String root) async {
    final workspace = await switchTo(root);
    final path = WorkspaceRelativePath.from(root, targetRelative)!;
    return ((await workspace.beginEditing(path)) as EditingStarted).session;
  }

  Future<void> write(String root, String field) async {
    final session = await begin(root);
    await session.writeField(field: field, newValue: 'v-$field');
    await session.validationIdle;
  }

  List<WriteListEntry> get rows => container.read(writeListEntriesProvider);
}

Future<(ProviderContainer, EditSession)> _setup(
  FakeValidatorPort validator,
) async {
  final h = await EditHarness.create(validator: validator);
  final session = await h.begin();
  final container = ProviderContainer(
    overrides: [
      editWorkspaceProvider.overrideWith((ref) async => h.workspace),
      sessionWriteListProvider.overrideWithValue(h.workspace.writeList),
    ],
  );
  addTearDown(container.dispose);
  await container.read(editWorkspaceProvider.future);
  return (container, session);
}

void main() {
  group('切換專案後清單保留（SPEC-001 §12〈切換專案〉）', () {
    test('A 切到 B：A 的列仍在、附所屬專案、順序不變，B 的寫入照常成列', () async {
      final p = _TwoProjects.create();
      final rows = p.container.listen(writeListEntriesProvider, (_, _) {});
      await p.write(p.rootA, 'title');
      await p.write(p.rootA, 'status');

      await p.switchTo(p.rootB);
      expect(rows.read().map((e) => (e.workspaceRoot, e.field)), [
        (p.rootA, 'title'),
        (p.rootA, 'status'),
      ]);

      await p.write(p.rootB, 'title');
      expect(rows.read().map((e) => (e.workspaceRoot, e.field)), [
        (p.rootA, 'title'),
        (p.rootA, 'status'),
        (p.rootB, 'title'),
      ]);
      expect(rows.read().last.result, isA<Written>());
    });

    test('切換當下仍在寫入與驗證的 A 列，結局更新到同一列', () async {
      final p = _TwoProjects.create();
      p.container.listen(writeListEntriesProvider, (_, _) {});
      final session = await p.begin(p.rootA);
      final gate = Completer<Uint8List>();
      p.files.resetCounters();
      p.files.readScript[1] = gate.future;
      final pending = session.writeField(field: 'title', newValue: 'a');
      final row = p.rows.single;

      await p.switchTo(p.rootB);
      expect(p.rows.single, same(row));
      expect(p.rows.single.result, isNull);

      gate.complete(fixtureBytes(docPlainText));
      await pending;
      await session.validationIdle;

      expect(p.rows.single, same(row));
      expect(p.rows.single.result, isA<Written>());
      expect(p.rows.single.validationStatus, isA<ValidationPassed>());
    });

    test('切回 A：清單不重複、不遺失', () async {
      final p = _TwoProjects.create();
      p.container.listen(writeListEntriesProvider, (_, _) {});
      await p.write(p.rootA, 'title');
      await p.write(p.rootB, 'title');
      final before = p.rows;

      await p.switchTo(p.rootA);

      expect(p.rows, orderedEquals(before));
      expect(p.rows.map((e) => e.workspaceRoot), [p.rootA, p.rootB]);
    });
  });

  test('工作區未就緒：清單為空、計數 0', () async {
    final container = ProviderContainer();
    addTearDown(container.dispose);
    container.read(currentWorkspaceStateProvider.notifier).state =
        const WorkspaceUnset();

    expect(container.read(writeListEntriesProvider), isEmpty);
    expect(container.read(writeListFailureCountProvider), 0);
  });

  test('寫入受理後清單新增一列；驗證通過不計入失敗', () async {
    final (container, session) = await _setup(FakeValidatorPort());
    final entries = container.listen(writeListEntriesProvider, (_, _) {});
    expect(entries.read(), isEmpty);

    await session.writeField(field: 'title', newValue: 'a');
    await session.validationIdle;

    expect(entries.read().map((e) => (e.relativePath, e.field)), [
      (targetRelative, 'title'),
    ]);
    expect(container.read(writeListFailureCountProvider), 0);
  });

  test('驗證 failed 回來時計數立即加 1，並通知監聽者（不論面板是否開啟）', () async {
    final (container, session) = await _setup(
      FakeValidatorPort(
        ucVerify: [
          validatorOk,
          ValidatorExit(1, ucViolationOutput(unregisteredUc, 1)),
        ],
      ),
    );
    final counts = <int>[];
    container.listen<int>(
      writeListFailureCountProvider,
      (_, next) => counts.add(next),
    );
    expect(container.read(writeListFailureCountProvider), 0);

    await session.baselineIdle;
    await session.writeField(field: 'title', newValue: 'a');
    await session.validationIdle;

    expect(container.read(writeListFailureCountProvider), 1);
    expect(counts.last, 1);
  });

  test('驗證 unavailable 同樣計入（無法驗證不得視為通過）', () async {
    final (container, session) = await _setup(
      FakeValidatorPort(validate: [const ValidatorLaunchFail()]),
    );
    container.listen<int>(writeListFailureCountProvider, (_, _) {});

    await session.writeField(field: 'title', newValue: 'a');
    await session.validationIdle;

    expect(container.read(writeListFailureCountProvider), 1);
  });

  test('blocked、ioFailed 的寫入成列並計入失敗（written 未失敗不計，寫入中不計）', () async {
    final h = await EditHarness.create(validator: FakeValidatorPort());
    final session = await h.begin();
    final container = ProviderContainer(
      overrides: [
        editWorkspaceProvider.overrideWith((ref) async => h.workspace),
        sessionWriteListProvider.overrideWithValue(h.workspace.writeList),
      ],
    );
    addTearDown(container.dispose);
    await container.read(editWorkspaceProvider.future);
    final entries = container.listen(writeListEntriesProvider, (_, _) {});
    container.listen<int>(writeListFailureCountProvider, (_, _) {});

    await session.writeField(field: 'title', newValue: 'a');
    await session.validationIdle;
    expect(container.read(writeListFailureCountProvider), 0);

    h.files.resetCounters();
    h.files.readScript[1] = const EditFileException(errorCode: 13);
    await session.writeField(field: 'title', newValue: 'b');
    expect(container.read(writeListFailureCountProvider), 1);

    h.files.resetCounters();
    h.files.readScript[1] = Uint8List.fromList([1]);
    await session.writeField(field: 'title', newValue: 'c');
    expect(container.read(writeListFailureCountProvider), 2);
    expect(entries.read().length, 3);
  });

  test('節點表：建圖不可用或尚無輪次時為空', () {
    final container = ProviderContainer();
    addTearDown(container.dispose);

    expect(container.read(writeListNodeIdByPathProvider), isEmpty);
  });
}
