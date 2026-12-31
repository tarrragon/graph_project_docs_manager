/// 需求：[SPEC-009 v1.16 FR-09〈選項來源與來源不可用時的行為〉] 選取元件的
/// 選項內容與可用性判定。回傳 null 代表來源不可用，畫面退回單行文字。
///
/// 不 import Graph：domain 值由呼叫端以字串清單餵入。
library;

import 'dart:convert';

import 'package:graph_project_docs_manager/edit/edit_file_port.dart';
import 'package:graph_project_docs_manager/edit/workspace_relative_path.dart';
import 'package:yaml/yaml.dart';

const String _todolistPath = 'docs/todolist.yaml';

/// SPEC domain 選項：原值去重後依字典序；[domains] 為 null（尚無完成的輪次）
/// 或零個時不可用。
List<String>? domainOptionsFrom(Iterable<String>? domains) {
  final options = {...?domains}.toList()..sort();
  return options.isEmpty ? null : options;
}

/// PROP target_version 選項：`versions[].version`，依檔案順序。
///
/// 檔案不存在、讀取或解析失敗、選項為零皆回傳 null。這些是規格定義的正常
/// 分支（不是每個專案都有 todolist），畫面以退回單行呈現，故不記日誌。
Future<List<String>?> readTargetVersionOptions(
  EditFilePort files,
  String workspaceRoot,
) async {
  final path = WorkspaceRelativePath.from(workspaceRoot, _todolistPath);
  if (path == null) return null;
  try {
    final bytes = await files.read(path.absolute);
    return _versionsOf(loadYaml(utf8.decode(bytes)));
  } on EditFileException {
    return null;
  } on FormatException {
    // 非 UTF-8 或 YAML 語法錯誤（YamlException 是 FormatException 子型別）。
    return null;
  }
}

List<String>? _versionsOf(Object? document) {
  final versions = document is Map ? document['versions'] : null;
  if (versions is! List) return null;
  final options = <String>{
    for (final entry in versions)
      if (entry is Map && entry['version'] != null) '${entry['version']}',
  }.toList();
  return options.isEmpty ? null : options;
}
