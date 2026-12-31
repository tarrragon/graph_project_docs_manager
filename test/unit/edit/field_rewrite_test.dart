import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:graph_project_docs_manager/corpus/frontmatter_classifier.dart';
import 'package:graph_project_docs_manager/corpus/parse_outcome.dart';
import 'package:graph_project_docs_manager/edit/field_rewrite.dart';
import 'package:graph_project_docs_manager/edit/write_result.dart';

import '../../helpers/spec009/edit_gate_harness.dart';
import '../../helpers/spec009/frontmatter_fixtures.dart';

/// 需求：[SPEC-009 FR-03] 局部改寫與改寫隔離檢查（test-design §3 R-1～R-8、
/// R-13～R-16）。時鐘固定為 2026-11-10。
final DateTime _today = DateTime(2026, 11, 10);
const String _newTitle = '"新標題"';
const Set<String> _titleAllowed = {'title', 'updated'};
const Set<String> _clearAllowed = {'target_version', 'updated'};
const String _boolKey = 'has_functional_requirements';

FieldRewriteResult _tryRewriteBool(String text, String? value) =>
    rewriteFrontmatterField(
      original: fixtureBytes(text),
      field: _boolKey,
      newValue: value,
      today: _today,
      booleanField: true,
    );

/// 預期的改寫結果：只有布林值與 `updated` 兩處改變。
String _expectedBool(String literal) => docBoolText
    .replaceFirst('$_boolKey: true', '$_boolKey: $literal')
    .replaceFirst('2026-11-02', '2026-11-10');

Map<String, dynamic> _parse(Uint8List bytes) {
  final outcome = classifyFrontmatter(bytes);
  expect(outcome, isA<Available>());
  return (outcome as Available).frontmatter;
}

FieldRewriteResult _tryRewrite(String text, String field, String? value) =>
    rewriteFrontmatterField(
      original: fixtureBytes(text),
      field: field,
      newValue: value,
      today: _today,
    );

Uint8List _rewrite(String text, String field, String? value) {
  final result = _tryRewrite(text, field, value);
  expect(result, isA<FieldRewritten>());
  return (result as FieldRewritten).bytes;
}

RewriteIsolationVerdict _check(
  String before,
  Uint8List after,
  Set<String> allowed,
) => checkRewriteIsolation(
  before: fixtureBytes(before),
  after: after,
  allowedKeys: allowed,
);

/// 把值範圍換成佔位後比較：範圍以外必須逐位元組相同。
String _mask(String text, List<String> spans) =>
    spans.fold(text, (acc, span) => acc.replaceFirst(span, '\u0000'));

void main() {
  test('R-1 doc_plain 只改 title 與 updated 範圍', () {
    final after = utf8.decode(_rewrite(docPlainText, 'title', '新標題'));
    final expected = docPlainText
        .replaceFirst('"原標題"', _newTitle)
        .replaceFirst('2026-11-02', '2026-11-10');
    expect(after, expected);
    expect(
      _mask(after, [_newTitle, '2026-11-10']),
      _mask(docPlainText, ['"原標題"', '2026-11-02']),
    );
    expect(after.endsWith('內文第二段'), isTrue);
  });

  test('R-2 doc_crlf 行尾仍全為 CRLF', () {
    final after = utf8.decode(_rewrite(docCrlfText, 'title', '新標題'));
    expect(RegExp(r'(?<!\r)\n').hasMatch(after), isFalse);
    expect(
      after,
      docCrlfText
          .replaceFirst('"原標題"', _newTitle)
          .replaceFirst('2026-11-02', '2026-11-10'),
    );
  });

  test('R-3 id、created、version 位元組不變', () {
    final after = utf8.decode(_rewrite(docPlainText, 'title', '新標題'));
    for (final line in [
      'id: PROP-900\n',
      'created: 2026-11-01\n',
      'version: 1.0\n',
    ]) {
      expect(after, contains(line));
    }
  });

  test('R-4 無 updated 時改寫後仍無 updated 鍵', () {
    final after = _rewrite(docNoUpdatedText, 'title', '新標題');
    expect(_parse(after).containsKey('updated'), isFalse);
    expect(
      utf8.decode(after),
      docNoUpdatedText.replaceFirst('"原標題"', _newTitle),
    );
  });

  group('R-5 anchor、alias、block scalar 一律 rewriteNotIsolated', () {
    final cases = {
      'anchor': docAnchorText,
      'block literal': docBlockLiteralText,
      'block folded': docBlockFoldedText,
    };
    for (final entry in cases.entries) {
      test(entry.key, () {
        expect(
          _tryRewrite(entry.value, 'title', '新標題'),
          isA<FieldRewriteNotIsolated>(),
        );
      });
    }
    test('正向對照：doc_plain 可改寫', () {
      expect(_tryRewrite(docPlainText, 'title', '新標題'), isA<FieldRewritten>());
    });
  });

  group('R-6 解析層：多一個鍵不通過', () {
    test('加 extra: 1 判 parseLayerFailed', () {
      final after = docPlainText.replaceFirst(
        'version: 1.0\n',
        'version: 1.0\nextra: 1\n',
      );
      expect(
        _check(docPlainText, fixtureBytes(after), _titleAllowed),
        RewriteIsolationVerdict.parseLayerFailed,
      );
    });
    test('正向對照：只改 title 值通過', () {
      final after = docPlainText.replaceFirst('"原標題"', _newTitle);
      expect(
        _check(docPlainText, fixtureBytes(after), _titleAllowed),
        RewriteIsolationVerdict.isolated,
      );
    });
  });

  test('R-7 只改註解一字：解析層過、位元組層不過', () {
    final after = docPlainText.replaceFirst('# note', '# nota');
    expect(
      _check(docPlainText, fixtureBytes(after), _titleAllowed),
      RewriteIsolationVerdict.byteLayerFailed,
    );
  });

  test('R-8 含換行與冒號的輸入不得改變 status', () {
    final result = _tryRewrite(docPlainText, 'title', 'x\nstatus: hacked');
    switch (result) {
      case FieldRewritten(:final bytes):
        final parsed = _parse(bytes);
        expect(parsed['status'], 'draft');
        expect(parsed['title'], 'x\nstatus: hacked');
      case FieldRewriteNotIsolated():
        break;
    }
  });

  test('R-13 清空 target_version：鍵在、值 null、差異僅限兩個值範圍', () {
    final after = _rewrite(docPlainText, 'target_version', null);
    final parsed = _parse(after);
    expect(parsed.containsKey('target_version'), isTrue);
    expect(parsed['target_version'], isNull);
    expect(parsed['updated'], '2026-11-10');
    expect(
      _mask(utf8.decode(after), ['null', '2026-11-10']),
      _mask(docPlainText, ['"1.0.0"', '2026-11-02']),
    );
  });

  group('R-14 移除鍵不得當作清空', () {
    test('刪去整行判 parseLayerFailed', () {
      final removed = docPlainText.replaceFirst(
        'target_version: "1.0.0"\n',
        '',
      );
      expect(
        _check(docPlainText, fixtureBytes(removed), _clearAllowed),
        RewriteIsolationVerdict.parseLayerFailed,
      );
    });
    test('正向對照：R-13 的改寫後位元組通過', () {
      final after = _rewrite(docPlainText, 'target_version', null);
      expect(
        _check(docPlainText, after, _clearAllowed),
        RewriteIsolationVerdict.isolated,
      );
    });
  });

  group('R-15 布林欄位寫入不加引號的 true、false', () {
    test('改為 false 再改回 true，字面與型別皆為布林，註解保留', () {
      final first = _tryRewriteBool(docBoolText, 'false');
      expect(first, isA<FieldRewritten>());
      final off = (first as FieldRewritten).bytes;
      expect(utf8.decode(off), _expectedBool('false'));
      expect(_parse(off)[_boolKey], isFalse);

      final second = _tryRewriteBool(utf8.decode(off), 'true');
      expect(second, isA<FieldRewritten>());
      final on = (second as FieldRewritten).bytes;
      expect(utf8.decode(on), _expectedBool('true'));
      expect(_parse(on)[_boolKey], isTrue);
    });

    test('原值是加引號的字串 "true" 時，寫入後改正為布林', () {
      final quoted = docBoolText.replaceFirst(
        '$_boolKey: true',
        '$_boolKey: "true"',
      );
      final result = _tryRewriteBool(quoted, 'true');
      expect(result, isA<FieldRewritten>());
      expect(_parse((result as FieldRewritten).bytes)[_boolKey], isTrue);
    });

    for (final literal in ['true', 'false']) {
      test('正向對照：未標明布林的欄位寫入 $literal 仍是字串', () {
        final after = _rewrite(docBoolText, 'owner', literal);
        expect(utf8.decode(after), contains('owner: "$literal"\n'));
        expect(_parse(after)['owner'], literal);
      });
    }
  });

  group('R-16 布林欄位收到 true、false 以外的值不寫入', () {
    for (final value in ['yes', 'True', '', null]) {
      test('值為 ${value == null ? 'null' : '"$value"'}', () {
        expect(
          _tryRewriteBool(docBoolText, value),
          isA<FieldRewriteNotIsolated>(),
        );
      });
    }
  });

  group('writeField 把布林標明傳到改寫函式', () {
    test('booleanField 為 true 時目標檔寫入不加引號的 false', () async {
      final h = await EditHarness.create(content: docBoolText);
      final session = await h.begin();
      final result = await session.writeField(
        field: _boolKey,
        newValue: 'false',
        booleanField: true,
      );
      expect(result, isA<Written>());
      expect(_parse(h.target!)[_boolKey], isFalse);
    });

    test('不合法值回 blocked(rewriteNotIsolated)，目標檔不變', () async {
      final h = await EditHarness.create(content: docBoolText);
      final session = await h.begin();
      final result = await session.writeField(
        field: _boolKey,
        newValue: 'yes',
        booleanField: true,
      );
      expect(result, isA<Blocked>());
      expect((result as Blocked).reason, BlockedReason.rewriteNotIsolated);
      expect(h.target, fixtureBytes(docBoolText));
    });
  });
}
