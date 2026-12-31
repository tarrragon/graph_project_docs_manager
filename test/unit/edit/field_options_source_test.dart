// SPEC-009 FR-09〈選項來源與來源不可用時的行為〉：選項內容、順序與可用性判定
// （測試設計 F-12～F-14）。不 import lib/graph：domain 值以字串清單餵入。
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:graph_project_docs_manager/edit/edit_file_port.dart';
import 'package:graph_project_docs_manager/edit/field_options_source.dart';

import '../../helpers/spec009/fake_edit_file_port.dart';

void main() {
  group('F-12 domain 選項', () {
    test('去重、字典序、原值', () {
      expect(domainOptionsFrom(['ui', 'edit', 'ui', 'corpus']), [
        'corpus',
        'edit',
        'ui',
      ]);
    });
    test('F-14(e)(f)：零個或尚無輪次為不可用', () {
      expect(domainOptionsFrom(const []), isNull);
      expect(domainOptionsFrom(null), isNull);
    });
  });

  group('target_version 選項', () {
    late Directory dir;
    late String root;
    late FakeEditFilePort files;

    setUp(() {
      dir = Directory.systemTemp.createTempSync('field_options_');
      root = dir.resolveSymbolicLinksSync();
      Directory('$root/docs').createSync();
      files = FakeEditFilePort();
    });
    tearDown(() => dir.deleteSync(recursive: true));

    void write(String text) => files.files['$root/docs/todolist.yaml'] =
        Uint8List.fromList(utf8.encode(text));

    Future<List<String>?> read() => readTargetVersionOptions(files, root);

    test('F-13 依檔案順序、不排序，讀取一次', () async {
      write(
        'versions:\n'
        '  - version: 0.2.0\n'
        '  - version: 0.10.0\n'
        '    status: active\n'
        '  - version: "0.1.0"\n',
      );
      expect(await read(), ['0.2.0', '0.10.0', '0.1.0']);
      expect(files.kinds, ['read']);
    });

    test('重複版本只列一次，保留首次出現順序', () async {
      write('versions:\n  - version: b\n  - version: a\n  - version: b\n');
      expect(await read(), ['b', 'a']);
    });

    test('F-14(a) 檔案不存在', () async => expect(await read(), isNull));

    test('F-14(b) 讀取拋出例外', () async {
      write('versions:\n  - version: 1.0.0\n');
      files.readScript[1] = const EditFileException(errorCode: 5);
      expect(await read(), isNull);
    });

    for (final (name, text) in [
      ('(c) 不是合法 YAML', 'versions: [\n'),
      ('(c) 頂層不是 map', '- a\n'),
      ('(c) versions 不是清單', 'versions: 1\n'),
      ('(d) versions 為空清單', 'versions: []\n'),
      ('沒有任何 version 值', 'versions:\n  - status: active\n'),
    ]) {
      test('F-14 $name', () async {
        write(text);
        expect(await read(), isNull);
      });
    }

    test('F-14(c) 非 UTF-8', () async {
      files.files['$root/docs/todolist.yaml'] = Uint8List.fromList([
        0xff,
        0xfe,
      ]);
      expect(await read(), isNull);
    });
  });
}
