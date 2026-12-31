/// 驗證子行程的搜尋路徑（SPEC-009 FR-05〈驗證子行程的搜尋路徑〉）。
///
/// 從 Finder 或 Dock 開啟的 App，`PATH` 只有系統目錄，裝在使用者目錄的
/// `doc` 與 `uv` 找不到，因此在 App 的 `PATH` 之後補上常見的安裝目錄。
library;

import 'dart:io';

/// 家目錄底下的安裝目錄，依搜尋順序。
const List<String> _homeInstallDirectories = ['.local/bin', '.cargo/bin'];

/// 系統層級的安裝目錄，排在家目錄的之後。
const List<String> _systemInstallDirectories = [
  '/opt/homebrew/bin',
  '/usr/local/bin',
];

/// `st_mode` 的三個執行位元（`0111`）。
const int _anyExecuteBits = 0x49; // magic-exempt

/// 需求：[SPEC-009 FR-05] [environment] 的 `PATH` 在前，其後接安裝目錄；
/// 重複者只保留第一次出現。[homeDirectory] 為 null 時不加家目錄底下的目錄。
/// 空白項目代表目前目錄，一併略去。
List<String> validatorSearchPath({
  required Map<String, String> environment,
  required String? homeDirectory,
}) {
  final directories = <String>{
    ...?environment['PATH']?.split(':'),
    if (homeDirectory != null && homeDirectory.isNotEmpty)
      for (final relative in _homeInstallDirectories)
        '$homeDirectory/$relative',
    ..._systemInstallDirectories,
  };
  return [
    for (final directory in directories)
      if (directory.isNotEmpty) directory,
  ];
}

/// 將 [name] 依 [searchPath] 解析成可執行檔的絕對路徑，找不到時回 null。
/// 含 `/` 的 [name] 已指明位置，原樣回傳；相對目錄不參與搜尋。
String? resolveExecutable(String name, List<String> searchPath) {
  if (name.contains('/')) return name;
  for (final directory in searchPath) {
    if (!directory.startsWith('/')) continue;
    final candidate = '$directory/$name';
    if (_isExecutableFile(candidate)) return candidate;
  }
  return null;
}

bool _isExecutableFile(String path) {
  final stat = FileStat.statSync(path);
  return stat.type == FileSystemEntityType.file &&
      stat.mode & _anyExecuteBits != 0;
}
