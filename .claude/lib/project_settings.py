"""共用模組：把專案的受版控共用設定併入 `.claude/settings.local.json`。

只在 session 啟動時併入（project-hook-registry-sync-hook）；框架拉取與安裝不併入。
理由：安裝命令在使用者開 Claude Code、確認信任資料夾之前執行，而
settings.local.json 的 `permissions.allow` 不用等信任就生效，安裝時併入會讓來源檔的
允許清單繞過該確認。

來源：`.claude/project-integration/project-settings.json`，內容是與 settings.json
同結構的 JSON 物件。只收下列鍵：
  - `env`：物件，值須為字串。
  - `permissions.allow`、`permissions.deny`、`permissions.ask`、
    `permissions.additionalDirectories`：字串清單。
出現其他鍵或形狀不符（含非字串的值與項目）時整份不寫：settings.local.json 另有
使用者的權限與 hook 註冊，型別不合的值可能讓平台略過整個檔。只收列舉的鍵，是因為有些鍵寫在受版控的
settings.json 不生效、寫在 settings.local.json 會生效，不能讓一筆提交帶入。
`hooks` 寫在同目錄的 `hook-registry.yaml`，由 project_hook_registry 產生註冊。

合併規則：
  - 物件：遞迴。
  - 清單：聯集，來源的項目接在本機項目之後，順序照來源。
  - 其他值：本機沒有該鍵、或本機值等於上次由本工具寫入的值時才寫；否則保留本機值
    並列入報告。本機的 `env`、`permissions` 或其清單型別不符時同樣保留並回報。
  - 本工具實際加入的清單項與寫入的值記在 hook 日誌目錄。來源移除某項（或來源檔
    刪除）時只移除紀錄內的；本機原本就有的不記錄，因此不會被移除。
  - 紀錄讀不到或損壞：視為空紀錄，只加不移除。
  - 來源檔或 settings.local.json 無法使用：兩者與紀錄都不改，報告寫明原因。

寫入 settings.local.json 時先寫同目錄暫存檔再置換，保留原檔權限；本機檔是符號
連結時寫到連結指向的檔。

路徑一律以鍵的陣列表示（鍵本身可含斜線），斜線串接只用於報告顯示。
"""

import copy
import json
import os
import stat
import tempfile
from pathlib import Path

from lib.hook_logging import get_hook_log_dir
from lib.project_hook_registry import LOCAL_SETTINGS_RELATIVE, _root_digest, load_json

HOOK_NAME = "project-settings-sync"
SOURCE_RELATIVE = Path(".claude") / "project-integration" / "project-settings.json"
ENV_KEY = "env"
PERMISSIONS_KEY = "permissions"
ACCEPTED_TOP_KEYS = (ENV_KEY, PERMISSIONS_KEY)
ACCEPTED_PERMISSION_KEYS = ("allow", "deny", "ask", "additionalDirectories")


def record_path(root: Path) -> Path:
    """本工具寫入紀錄的位置；依 root 區分，理由同 hook 清冊的產生紀錄。"""
    return get_hook_log_dir(HOOK_NAME) / "generated-{}.json".format(_root_digest(root))


def _key(value) -> str:
    """值的比對鍵。JSON 字串化使 true 與 1、1 與 1.0 視為不同值。"""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _lookup(tree, path: list):
    """回傳 (是否存在, 值)。"""
    for part in path:
        if not isinstance(tree, dict) or part not in tree:
            return False, None
        tree = tree[part]
    return True, tree


class _Merger:
    """對 settings 的副本套用來源，同時維護紀錄、變更清單與衝突清單。"""

    def __init__(self, local: dict, source: dict, record: dict):
        self.settings = copy.deepcopy(local)
        self.source = source
        # 以比對鍵索引，避免同一項重複記錄
        self.items = {_key(e): e for e in record["items"]}
        self.values = {_key(e[0]): e for e in record["values"]}
        self.changed: list = []
        self.conflicts: list = []

    def run(self) -> None:
        self._remove_items()
        self._remove_values()
        self._merge(self.source, self.settings, [])

    def record(self) -> dict:
        return {"items": list(self.items.values()), "values": list(self.values.values())}

    def _note(self, bucket: list, path: list) -> None:
        name = "/".join(path)
        if name not in bucket:
            bucket.append(name)

    def _remove_items(self) -> None:
        for key, (path, item) in list(self.items.items()):
            in_source, wanted = _lookup(self.source, path)
            if in_source and isinstance(wanted, list) and _key(item) in map(_key, wanted):
                continue
            del self.items[key]
            _found, current = _lookup(self.settings, path)
            if not isinstance(current, list):
                continue
            for index, existing in enumerate(current):
                if _key(existing) == _key(item):
                    del current[index]
                    self._note(self.changed, path)
                    break

    def _remove_values(self) -> None:
        for key, (path, value) in list(self.values.items()):
            if _lookup(self.source, path)[0]:
                continue
            del self.values[key]
            found, current = _lookup(self.settings, path)
            if found and _key(current) == _key(value):
                del _lookup(self.settings, path[:-1])[1][path[-1]]
                self._note(self.changed, path)

    def _merge(self, source: dict, target: dict, prefix: list) -> None:
        for name, wanted in source.items():
            path = prefix + [name]
            if not isinstance(wanted, (dict, list)):
                self._set_value(target, name, wanted, path)
                continue
            if name not in target:
                target[name] = type(wanted)()
                self._note(self.changed, path)
            if type(target[name]) is not type(wanted):
                self._note(self.conflicts, path)
            elif isinstance(wanted, dict):
                self._merge(wanted, target[name], path)
            else:
                self._union(wanted, target[name], path)

    def _union(self, wanted: list, current: list, path: list) -> None:
        present = {_key(item) for item in current}
        for item in wanted:
            if _key(item) in present:
                continue
            current.append(copy.deepcopy(item))
            present.add(_key(item))
            self.items[_key([path, item])] = [path, item]
            self._note(self.changed, path)

    def _set_value(self, target: dict, name: str, wanted, path: list) -> None:
        if name in target and _key(target[name]) == _key(wanted):
            entry = self.values.get(_key(path))
            if entry is not None and _key(entry[1]) != _key(wanted):
                del self.values[_key(path)]  # 用戶自己改成同值，之後不再視為本工具寫入
            return
        entry = self.values.get(_key(path))
        if name in target and (entry is None or _key(entry[1]) != _key(target[name])):
            self._note(self.conflicts, path)
            return
        target[name] = copy.deepcopy(wanted)
        self.values[_key(path)] = [path, wanted]
        self._note(self.changed, path)


def _is_record(data) -> bool:
    if not isinstance(data, dict):
        return False
    for field in ("items", "values"):
        entries = data.get(field)
        if not isinstance(entries, list):
            return False
        for entry in entries:
            if not (isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], list)
                    and entry[0] and all(isinstance(part, str) for part in entry[0])):
                return False
    return True


def _load_record(path: Path, logger) -> dict:
    empty = {"items": [], "values": []}
    if not path.exists():
        return empty
    try:
        data = load_json(path)
    except (OSError, ValueError) as e:
        logger.warning("讀取寫入紀錄失敗，本次只加不移除：{}".format(e))
        return empty
    if not _is_record(data):
        logger.warning("寫入紀錄格式不符，本次只加不移除：{}".format(path))
        return empty
    return data


def _save_record(path: Path, record: dict, has_source: bool, logger) -> str:
    """內容有變才寫；來源已刪除且紀錄清空時刪除紀錄檔。失敗回傳原因。"""
    try:
        if not has_source and not record["items"] and not record["values"]:
            if path.exists():
                path.unlink()
            return ""
        text = json.dumps(record, ensure_ascii=False) + "\n"
        if not path.is_file() or path.read_bytes() != text.encode("utf-8"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return ""
    except OSError as e:
        logger.warning("寫入紀錄失敗（下次無法辨識本次加入的項目）：{}".format(e))
        return str(e)


def _read_object(path: Path) -> dict:
    """讀 JSON 物件；頂層不是物件即拋 ValueError。檔案不存在拋 FileNotFoundError。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("頂層須為 JSON 物件")
    return data


def _is_string_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _rejected_keys(source: dict) -> list:
    """來源中不收的鍵（含形狀不符者），以顯示名稱列出。"""
    rejected = [name for name in source if name not in ACCEPTED_TOP_KEYS]
    env = source.get(ENV_KEY, {})
    if not isinstance(env, dict):
        rejected.append(ENV_KEY)
    else:
        rejected.extend("{}.{}".format(ENV_KEY, name) for name, value in env.items()
                        if not isinstance(value, str))
    permissions = source.get(PERMISSIONS_KEY, {})
    if not isinstance(permissions, dict):
        rejected.append(PERMISSIONS_KEY)
    else:
        rejected.extend("{}.{}".format(PERMISSIONS_KEY, name) for name, value in permissions.items()
                        if name not in ACCEPTED_PERMISSION_KEYS or not _is_string_list(value))
    return rejected


def _rejection_reason(source: dict) -> str:
    """來源可併入時回傳空字串。"""
    rejected = _rejected_keys(source)
    if not rejected:
        return ""
    reason = "不收的鍵或形狀不符：{}（只收 {} 物件與 {}.{} 清單，值與項目須為字串）".format(
        "、".join(rejected), ENV_KEY, PERMISSIONS_KEY, "/".join(ACCEPTED_PERMISSION_KEYS))
    if "hooks" in rejected:
        reason += "；專案 hook 請寫在同目錄的 hook-registry.yaml"
    return reason


def _write_atomic(path: Path, text: str) -> None:
    """寫同目錄暫存檔後置換；失敗時原檔不變、暫存檔刪除。新檔權限為 0600。"""
    target = path.resolve()  # 符號連結寫到指向的檔，連結保留
    handle, temp = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if target.exists():
            os.chmod(temp, stat.S_IMODE(target.stat().st_mode))
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _failure(rel: Path, reason) -> str:
    return "[{}] 未改動 settings.local.json：{}：{}".format(HOOK_NAME, rel.as_posix(), reason)


def _format_report(changed: list, conflicts: list) -> list:
    lines = []
    if changed:
        lines.append("[{}] 已依 {} 更新 settings.local.json：{}。重新啟動 session 後生效。".format(
            HOOK_NAME, SOURCE_RELATIVE.as_posix(), "、".join(changed)))
    if conflicts:
        lines.append("[{}] 本機值與 {} 不同，保留本機值：{}".format(
            HOOK_NAME, SOURCE_RELATIVE.as_posix(), "、".join(conflicts)))
    return lines


def sync_project_settings(root: Path, logger) -> str:
    """併入專案共用設定，回傳報告字串（無事可報為空字串）。"""
    root = Path(root)
    state = record_path(root)
    has_source = True
    try:
        source = _read_object(root / SOURCE_RELATIVE)
    except FileNotFoundError:
        if not state.exists():
            return ""
        source, has_source = {}, False
    except (OSError, ValueError) as e:
        return _failure(SOURCE_RELATIVE, e)
    reason = _rejection_reason(source)
    if reason:
        return _failure(SOURCE_RELATIVE, reason)
    return _apply(root, source, has_source, state, logger)


def _apply(root: Path, source: dict, has_source: bool, state: Path, logger) -> str:
    local_path = root / LOCAL_SETTINGS_RELATIVE
    try:
        local = _read_object(local_path)
    except FileNotFoundError:
        local = {}
    except (OSError, ValueError) as e:
        return _failure(LOCAL_SETTINGS_RELATIVE, e)
    merger = _Merger(local, source, _load_record(state, logger))
    merger.run()
    if _key(merger.settings) != _key(local):
        try:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(merger.settings, indent=2, ensure_ascii=False) + "\n"
            _write_atomic(local_path, text)
        except OSError as e:
            return _failure(LOCAL_SETTINGS_RELATIVE, "寫入失敗：{}".format(e))
        logger.info("settings.local.json 已併入專案共用設定：{}".format("、".join(merger.changed)))
    lines = _format_report(merger.changed, merger.conflicts)
    error = _save_record(state, merger.record(), has_source, logger)
    if error:
        lines.append("[{}] 寫入紀錄失敗，來源日後移除的項目不會自動移除：{}".format(HOOK_NAME, error))
    return "\n".join(lines)
