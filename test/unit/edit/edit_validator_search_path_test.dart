// SPEC-009 測試設計 V-28、V-29：驗證子行程的搜尋路徑（FR-05 v1.17）。
// 真實暫存目錄與真實行程；家目錄與環境變數由參數注入。
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:graph_project_docs_manager/edit/edit_validator_port.dart';
import 'package:graph_project_docs_manager/edit/edit_validator_search_path.dart';
import 'package:graph_project_docs_manager/edit/validation_baseline.dart';
import 'package:graph_project_docs_manager/edit/write_result.dart';

const String _guiPath = '/usr/bin:/bin:/usr/sbin:/sbin';
const EditValidatorInvocation _invocation = EditValidatorInvocation(
  tool: ValidatorTool.docValidate,
  target: 'UC-01',
);

Future<void> _script(String path, String body, {bool executable = true}) async {
  final file = File(path)..createSync(recursive: true);
  file.writeAsStringSync('#!/bin/sh\n$body\n');
  if (!executable) return;
  final chmod = await Process.run('chmod', ['755', path]);
  expect(chmod.exitCode, 0);
}

Future<EditValidatorResult> _run(String root, String home, String path) async {
  final port = IoEditValidatorPort(
    workingDirectory: root,
    environment: {'PATH': path, 'HOME': home},
  );
  final call = await port.start(_invocation);
  return call.result;
}

void main() {
  late Directory root;
  late String home;
  late String localBin;

  setUp(() {
    root = Directory.systemTemp.createTempSync('spec009_search_path_');
    home = '${root.path}/home';
    localBin = '$home/.local/bin';
    Directory(localBin).createSync(recursive: true);
  });
  tearDown(() => root.deleteSync(recursive: true));

  test('V-28 GUI 的 PATH：找到使用者目錄的 doc，doc 再以名稱找到 uv', () async {
    await _script('$localBin/doc', 'exec uv "\$@"');
    await _script('$localBin/uv', 'echo "fake uv \$*"\nexit 1');

    final result = await _run(root.path, home, _guiPath);

    expect(result.exitCode, 1);
    expect(result.stdout.trim(), 'fake uv validate UC-01');
  });

  test('V-28 正向對照：使用者目錄沒有 doc 時擲啟動例外、executableMissing', () async {
    await _script('$localBin/uv', 'exit 0');
    final port = IoEditValidatorPort(
      workingDirectory: root.path,
      environment: {'PATH': _guiPath, 'HOME': home},
    );

    await expectLater(
      port.start(_invocation),
      throwsA(isA<EditValidatorLaunchException>()),
    );
    final outcome = await EditValidatorRunner(
      port: port,
      timer: (_) => Future<void>.delayed(const Duration(seconds: 10)),
    ).run(ValidatorTool.docValidate, 'UC-01');
    expect(
      outcome,
      isA<ToolUnavailable>().having(
        (o) => o.reason,
        'reason',
        UnavailableReason.executableMissing,
      ),
    );
  });

  test('V-28 沒有執行權限的同名檔不算找到，改用後面目錄的 doc', () async {
    final front = '${root.path}/front';
    await _script('$front/doc', 'echo front', executable: false);
    await _script('$localBin/doc', 'echo user');

    final result = await _run(root.path, home, '$front:$_guiPath');

    expect(result.stdout.trim(), 'user');
  });

  test('V-29 App 的 PATH 上的 doc 優先於使用者目錄的 doc', () async {
    final front = '${root.path}/front';
    await _script('$front/doc', 'echo app');
    await _script('$localBin/doc', 'echo user');

    final result = await _run(root.path, home, '$front:$_guiPath');

    expect(result.stdout.trim(), 'app');
  });

  test('V-29 PATH 已含使用者目錄時不重複加入，原順序在前', () {
    final path = validatorSearchPath(
      environment: {'PATH': '$localBin:/usr/bin'},
      homeDirectory: home,
    );

    expect(path, [
      localBin,
      '/usr/bin',
      '$home/.cargo/bin',
      '/opt/homebrew/bin',
      '/usr/local/bin',
    ]);
  });

  test('V-29 沒有家目錄時只加系統層級的安裝目錄', () {
    final path = validatorSearchPath(
      environment: {'PATH': '/usr/bin::/bin'},
      homeDirectory: null,
    );

    expect(path, ['/usr/bin', '/bin', '/opt/homebrew/bin', '/usr/local/bin']);
  });
}
