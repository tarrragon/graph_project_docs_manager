"""0.5.0-W1-277：分派層故障（預算用盡、逾時、registry 讀取失敗、分派例外）不得整批放行守衛。

每種故障各有正向對照：已知應被擋下的輸入，仍被擋下（exit 2）。
"""

import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = HOOKS_DIR.parent.parent
sys.path.insert(0, str(HOOKS_DIR))

_spec = importlib.util.spec_from_file_location("hook_dispatcher_module_fc", HOOKS_DIR / "hook-dispatcher.py")
disp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(disp)

GUARD_BODY = (
    "import json, sys\n"
    "# run_hook_safely(main, 'x', fail_closed=True)\n"
    "cmd = json.load(sys.stdin).get('tool_input', {}).get('command', '')\n"
    "if 'danger' in cmd:\n"
    "    sys.stderr.write('guard blocked')\n"
    "    sys.exit(2)\n"
)
BLOCK_PAYLOAD = json.dumps({"tool_name": "Bash", "tool_input": {"command": "danger"}})
PASS_PAYLOAD = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
HANG = "import time\ntime.sleep(10)\n"
CLOSED_MARK = "# run_hook_safely(main, 'g', fail_closed=True)\n"


def _write_hook(tmp_path, name, body):
    p = tmp_path / (name + ".py")
    p.write_text(body, encoding="utf-8")
    return {"path": p.name}


class _Clock:
    """第一次呼叫（起點）回 0，之後回固定值，模擬預算已耗盡或仍充裕"""

    def __init__(self, later):
        self.later = later
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return 0.0 if self.calls == 1 else self.later


EXHAUSTED = 10 ** 6


class TestBudgetExhaustedDoesNotSkipGuards:
    def test_exhausted_budget_still_blocks_with_trailing_guard(self, tmp_path):
        entries = [_write_hook(tmp_path, "first", "pass\n"), _write_hook(tmp_path, "guard", GUARD_BODY)]
        results = disp.dispatch(entries, BLOCK_PAYLOAD, tmp_path, 100, clock=_Clock(EXHAUSTED))
        assert [r.name for r in results] == ["first", "guard"]
        assert results[1].code == 2 and "guard blocked" in results[1].stderr
        assert not any("未執行" in r.error for r in results)
        assert disp.merge_results(results)[0] == 2

    def test_benign_command_passes_when_budget_exhausted(self, tmp_path):
        results = disp.dispatch([_write_hook(tmp_path, "guard", GUARD_BODY)], PASS_PAYLOAD, tmp_path, 100,
                                clock=_Clock(EXHAUSTED))
        assert disp.merge_results(results)[0] == 0

    def test_tail_hook_gets_full_own_timeout(self, tmp_path):
        slow = _write_hook(tmp_path, "slowguard", "import time\ntime.sleep(2)\nimport sys\nsys.exit(2)\n")
        slow["timeout"] = 30  # 剩餘預算為負，仍須拿到完整自身逾時
        results = disp.dispatch([slow], "{}", tmp_path, 100, clock=_Clock(EXHAUSTED))
        assert results[0].code == 2 and not results[0].error

    def test_ample_budget_stays_serial_in_process(self, tmp_path, monkeypatch):
        called = []
        monkeypatch.setattr(disp, "_run_tail", lambda *a, **k: called.append(1))
        results = disp.dispatch([_write_hook(tmp_path, "guard", GUARD_BODY)], BLOCK_PAYLOAD, tmp_path, 100,
                                clock=_Clock(1.0))
        assert not called and results[0].code == 2

    def test_hook_whose_timeout_exceeds_remaining_budget_goes_to_tail_not_shortened(self, tmp_path, monkeypatch):
        seen = []
        monkeypatch.setattr(disp, "_run_one", lambda path, payload, timeout, inprocess, logger, **_:
                            seen.append((timeout, inprocess)) or disp.HookResult(path.stem, 0))
        heavy = _write_hook(tmp_path, "heavy", "pass\n")
        heavy["timeout"] = 595
        disp.dispatch([heavy], "{}", tmp_path, 380, clock=_Clock(10.0))
        assert seen == [(595.0, False)]

    def test_tail_results_keep_registry_order(self, tmp_path):
        entries = [_write_hook(tmp_path, n, "pass\n") for n in ("a", "b", "c")]
        results = disp.dispatch(entries, "{}", tmp_path, 100, clock=_Clock(EXHAUSTED))
        assert [r.name for r in results] == ["a", "b", "c"]


LOAD_FAIL = "import no_such_module\n"
MISSING_PARTS = ("gone.py", "本次操作沒有經過它檢查", "/sync-pull")


def _tail(entries, tmp_path, payload="{}"):
    """預算耗盡：全部 hook 走尾段子程序"""
    return disp.dispatch(entries, payload, tmp_path, 100, clock=_Clock(EXHAUSTED))


def _run_missing_path(how, tmp_path, monkeypatch, name):
    """依路徑執行一支名為 name 的 hook，回傳 (結束碼, stderr)"""
    entry = {"path": name}
    if how == "serial":
        merged = disp.merge_results(disp.dispatch([entry], "{}", tmp_path, 100))
    elif how == "tail":
        first = _write_hook(tmp_path, "first", "pass\n")
        first["timeout"] = 200  # 超過預算：它與其後全部進尾段
        merged = disp.merge_results(disp.dispatch([first, entry], "{}", tmp_path, 100))
    else:
        monkeypatch.setattr(disp, "FALLBACK_FAIL_CLOSED_GUARDS", {"G:Bash": [name]})
        merged = disp.run_fallback_guards("G:Bash", "{}", root=tmp_path)
    return merged[0], merged[2]


def _tail_under_big5(tmp_path, payload=None):
    """在 LC_ALL=zh_TW.Big5、PYTHONUTF8=0 的分派器行程以尾段執行 g.py，回傳 (結束碼, stdout, stderr)"""
    driver = (
        "import importlib.util, json, locale, sys\n"
        "from pathlib import Path\n"
        "if 'big5' not in locale.getencoding().lower(): sys.exit(77)\n"
        "spec = importlib.util.spec_from_file_location('d', sys.argv[1])\n"
        "d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)\n"
        "payload = json.dumps(json.loads(sys.argv[3]), ensure_ascii=False)\n"
        "code, out, err = d.merge_results(d.dispatch([{'path': 'g.py'}], payload, Path(sys.argv[2]), 0))\n"
        "sys.stdout.buffer.write(out.encode('utf-8')); sys.stderr.buffer.write(err.encode('utf-8'))\n"
        "sys.exit(code)\n"
    )
    env = dict(os.environ, LC_ALL="zh_TW.Big5", PYTHONUTF8="0")
    env.pop("PYTHONIOENCODING", None)
    p = subprocess.run(
        [sys.executable, "-c", driver, str(HOOKS_DIR / "hook-dispatcher.py"), str(tmp_path), json.dumps(payload or {})],
        capture_output=True, env=env, timeout=60)
    if p.returncode == 77:
        pytest.skip("平台沒有 zh_TW.Big5 locale")
    return (p.returncode, p.stdout.decode("utf-8", errors="replace"), p.stderr.decode("utf-8", errors="replace"))


class TestSubprocessPathKeepsGuardSemantics:
    def test_tail_load_failure_blocks_only_fail_closed(self, tmp_path):
        closed = _write_hook(tmp_path, "bc", LOAD_FAIL + CLOSED_MARK)
        opened = _write_hook(tmp_path, "bo", LOAD_FAIL)
        rc, ro = _tail([closed, opened], tmp_path)
        assert rc.code == 2 and ro.code == 1

    @pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="平台沒有 SIGKILL")
    def test_tail_sigkill_blocks_fail_closed(self, tmp_path):
        body = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n" + CLOSED_MARK
        assert _tail([_write_hook(tmp_path, "g", body)], tmp_path)[0].code == 2

    def test_tail_undecodable_output_keeps_exit_2(self, tmp_path):
        body = 'import sys\nsys.stderr.buffer.write("擋下".encode("cp950"))\nsys.exit(2)\n'
        assert _tail([_write_hook(tmp_path, "g", body)], tmp_path)[0].code == 2

    def test_tail_utf8_output_under_big5_locale(self, tmp_path):
        _write_hook(tmp_path, "g", 'import sys\nsys.stderr.buffer.write("擋下".encode("utf-8"))\nsys.exit(2)\n')
        code, _, err = _tail_under_big5(tmp_path)
        assert code == 2 and "擋下" in err, err

    def test_tail_printed_deny_json_under_big5_locale(self, tmp_path):
        # 「許」的 Big5 第二位元組是 0x5C：父子端編碼不一致時 JSON 解析失敗
        _write_hook(tmp_path, "g", (
            "import json\n"
            "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', "
            "'permissionDecision': 'deny', 'permissionDecisionReason': '\\u8a31'}}, ensure_ascii=False))\n"))
        code, out, err = _tail_under_big5(tmp_path)
        assert code == 0, err
        assert json.loads(out)["hookSpecificOutput"].get("permissionDecision") == "deny", out

    def test_tail_non_ascii_payload_under_big5_locale(self, tmp_path):
        _write_hook(tmp_path, "g", (
            "import json, sys\n"
            "if json.load(sys.stdin)['x'] == '\\u4e2d\\u6587':\n"
            "    sys.exit(2)\n"))
        code, _, err = _tail_under_big5(tmp_path, {"x": "中文"})
        assert code == 2, err

    def test_tail_child_env_has_no_encoding_overrides(self, tmp_path, monkeypatch):
        # 環境變數會傳給孫程序：分派器不得新增編碼覆寫
        for key in ("PYTHONIOENCODING", "PYTHONUTF8"):
            monkeypatch.delenv(key, raising=False)
        body = ("import os, sys\n"
                "sys.stderr.write(','.join(k for k in ('PYTHONIOENCODING', 'PYTHONUTF8') if k in os.environ))\n")
        result = _tail([_write_hook(tmp_path, "g", body)], tmp_path)[0]
        assert result.code == 0 and result.stderr == ""

    def test_tail_output_newlines_are_normalized(self, tmp_path):
        body = "import sys\nsys.stdout.buffer.write(b'a\\r\\nb\\rc')\nsys.stderr.buffer.write(b'd\\r\\ne')\n"
        result = _tail([_write_hook(tmp_path, "g", body)], tmp_path)[0]
        assert (result.stdout, result.stderr) == ("a\nb\nc", "d\ne")

    @pytest.mark.parametrize("mark,expected", [(CLOSED_MARK, 2), ("", 1)])
    def test_launch_failure_affects_only_that_hook(self, tmp_path, monkeypatch, mark, expected):
        entries = [_write_hook(tmp_path, "nolaunch", "pass\n" + mark), _write_hook(tmp_path, "other", "pass\n")]
        real_run = disp.subprocess.run

        def fake_run(args, **kwargs):
            if args[1].endswith("nolaunch.py"):
                raise OSError("無法啟動")
            return real_run(args, **kwargs)

        monkeypatch.setattr(disp.subprocess, "run", fake_run)
        failed, other = _tail(entries, tmp_path)
        assert failed.code == expected and "OSError" in failed.error
        assert other.code == 0

    @pytest.mark.parametrize("how", ["serial", "tail", "fallback"])
    def test_missing_file_names_guard_and_recovery(self, tmp_path, monkeypatch, how):
        code, err = _run_missing_path(how, tmp_path, monkeypatch, "gone.py")
        assert code == 1
        assert [part for part in MISSING_PARTS if part not in err] == []

    @pytest.mark.parametrize("how", ["serial", "tail", "fallback"])
    def test_existing_file_has_no_missing_message(self, tmp_path, monkeypatch, how):
        _write_hook(tmp_path, "gone", "pass\n")
        code, err = _run_missing_path(how, tmp_path, monkeypatch, "gone.py")
        assert code == 0 and "本次操作沒有經過它檢查" not in err

    @pytest.mark.parametrize("score,expected", [(False, 1), (True, 2)])
    def test_lib_unavailable_does_not_score(self, tmp_path, monkeypatch, score, expected):
        guard = _write_hook(tmp_path, "g", LOAD_FAIL + CLOSED_MARK)
        # dispatch 以 inprocess 決定是否計分（main 在 lib 無法匯入時傳 False）
        serial = disp.dispatch([guard], "{}", tmp_path, 100, inprocess=score)
        tail = disp.dispatch([guard], "{}", tmp_path, 100, inprocess=score, clock=_Clock(EXHAUSTED))
        monkeypatch.setattr(disp, "FALLBACK_FAIL_CLOSED_GUARDS", {"G:Bash": [guard["path"]]})
        fallback = disp.run_fallback_guards("G:Bash", "{}", root=tmp_path, score=score)
        assert [serial[0].code, tail[0].code, fallback[0]] == [expected] * 3


class TestTimeoutRespectsFailClosed:
    def test_fail_closed_guard_timeout_blocks(self, tmp_path):
        guard = _write_hook(tmp_path, "g", HANG + CLOSED_MARK)
        guard["timeout"] = 1
        r = disp.dispatch([guard], "{}", tmp_path, 100)[0]
        assert r.code == 2 and "逾時" in r.error

    def test_fail_open_hook_timeout_stays_visible_exit_1(self, tmp_path):
        hook = _write_hook(tmp_path, "o", HANG)
        hook["timeout"] = 1
        r = disp.dispatch([hook], "{}", tmp_path, 100)[0]
        assert r.code == 1 and "逾時" in r.error

    def test_fail_closed_guard_timeout_in_tail_subprocess_blocks(self, tmp_path):
        guard = _write_hook(tmp_path, "g", HANG + CLOSED_MARK)
        guard["timeout"] = 1
        r = disp.dispatch([guard], "{}", tmp_path, 100, clock=_Clock(EXHAUSTED))[0]
        assert r.code == 2 and "逾時" in r.error

    def test_fail_closed_guard_load_error_blocks_but_open_hook_does_not(self, tmp_path):
        broken_closed = _write_hook(tmp_path, "bc", "def (:\n" + CLOSED_MARK)
        broken_open = _write_hook(tmp_path, "bo", "def (:\n")
        rc, ro = disp.dispatch([broken_closed, broken_open], "{}", tmp_path, 100)
        assert rc.code == 2 and ro.code == 1

    def test_default_timeout_not_below_claude_code_default(self):
        assert disp.DEFAULT_HOOK_TIMEOUT >= 60


class TestDispatchLayerFailureStillRunsFailClosedGuards:
    def _run_main(self, tmp_path, monkeypatch, capsys, payload, break_how):
        guard = _write_hook(tmp_path, "guard", GUARD_BODY)
        monkeypatch.setattr(disp, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(disp, "FALLBACK_FAIL_CLOSED_GUARDS", {"G:Bash": [guard["path"]]})
        if break_how == "registry":
            def unreadable(*a, **k):
                raise OSError("registry 讀取失敗")
            monkeypatch.setattr(disp, "load_group", unreadable)
        else:
            def boom(*a, **k):
                raise RuntimeError("分派層例外")
            monkeypatch.setattr(disp, "run_group", boom)
        monkeypatch.setattr(sys, "argv", ["hook-dispatcher.py", "--group", "G:Bash"])
        monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
        code = disp.main()
        return code, capsys.readouterr()

    @pytest.mark.parametrize("how", ["registry", "run_group"])
    def test_blocked_command_still_blocked(self, tmp_path, monkeypatch, capsys, how):
        code, cap = self._run_main(tmp_path, monkeypatch, capsys, BLOCK_PAYLOAD, how)
        assert code == 2
        assert "guard blocked" in cap.err and "分派失敗" in cap.err

    @pytest.mark.parametrize("how", ["registry", "run_group"])
    def test_benign_command_is_visible_exit_1_not_locked_out(self, tmp_path, monkeypatch, capsys, how):
        code, cap = self._run_main(tmp_path, monkeypatch, capsys, PASS_PAYLOAD, how)
        assert code == 1 and "分派失敗" in cap.err

    @pytest.mark.parametrize("body,expected", [
        ("sys.exit(run_hook_safely(main, 'g', fail_closed=True))\n", True),
        ("sys.exit(run_hook_safely(\n    main,\n    'g',\n    fail_closed=True,\n))\n", True),
        ("sys.exit(run_hook_safely(main, 'g'))\n", False),
        # 正向對照（3.3.0-W1-204.4.4）：內部函式的同名引數不是入口宣告
        ("msg = build_message(target, fail_closed=True)\n"
         "sys.exit(run_hook_safely(main, 'g'))\n", False),
        ("def f(fail_closed: bool = False):\n    return f(fail_closed=True)\n"
         "sys.exit(run_hook_safely(main, 'g'))\n", False),
    ])
    def test_is_fail_closed_reads_run_hook_safely_argument_only(self, tmp_path, body, expected):
        path = tmp_path / "h.py"
        path.write_text(body, encoding="utf-8")
        assert disp.is_fail_closed(path) is expected

    def test_fallback_list_matches_declared_fail_closed_guards(self):
        reg = json.loads((HOOKS_DIR / "hook-dispatch-registry.json").read_text(encoding="utf-8"))["groups"]
        for group, cfg in reg.items():
            declared = sorted(e["path"] for e in cfg["hooks"] if disp.is_fail_closed(PROJECT_ROOT / e["path"]))
            assert sorted(disp.FALLBACK_FAIL_CLOSED_GUARDS.get(group, [])) == declared, group


class TestSettingsTimeoutCoversWorstCase:
    def test_settings_timeout_covers_serial_budget_plus_tail_and_stays_below_unit_guard(self):
        reg = json.loads((HOOKS_DIR / "hook-dispatch-registry.json").read_text(encoding="utf-8"))["groups"]
        hooks = json.loads((PROJECT_ROOT / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
        for event, matcher, group in (("PreToolUse", "Bash", "PreToolUse:Bash"),
                                      ("PostToolUse", "Bash", "PostToolUse:Bash"),
                                      ("UserPromptSubmit", None, "UserPromptSubmit")):
            tmax = max([float(e.get("timeout", disp.DEFAULT_HOOK_TIMEOUT)) for e in reg[group]["hooks"]]
                       + [float(disp.DEFAULT_HOOK_TIMEOUT)])
            entry = [g for g in hooks[event] if g.get("matcher") == matcher][0]
            assert reg[group]["budget"] + tmax + 20 <= entry["hooks"][0]["timeout"] < 1000
