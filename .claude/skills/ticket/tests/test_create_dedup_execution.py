"""create 以所附 --dedup-keywords 實際執行 dedup 並把結果寫入〈查重紀錄〉。

分層：
- A：dedup_runner（解析報告、失敗降級），runner 可注入，不打 gh／網路
- B：_build_and_save_ticket 把 config 的 dedup_outcome 寫入票面
  （查重執行時機與次數見 ticket_system/tests/test_create_dedup_outside_lock.py）
E1 對照：同一 config 在有／無關鍵字下產物不同；E2 正向：失敗輸入確實產生『查重未完成』。
"""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

from ticket_system.commands import create as create_mod
from ticket_system.lib import dedup_runner
from ticket_system.lib.dedup_runner import DedupOutcome

# 模組載入時先取真實函式：conftest 的 autouse 會把 run_dedup 換成 mock
_REAL_RUN_DEDUP = dedup_runner.run_dedup

REPORT = """[framework-issue] 查重關鍵字集合（1 組）：['閘門 dedup']

## 關鍵字「閘門 dedup」（2 則命中）
  - #102 [open] 查重閘門缺口
    https://example/102
    命中詞：閘門｜命中位置：title
  - #105 [closed] dedup 範本
    https://example/105
    命中詞：dedup｜命中位置：body

命中不等於重複
查詢失敗略過的 token 數：0
"""


def _fake_runner(stdout="", returncode=0, stderr="", exc=None):
    def runner(cmd, **kwargs):
        if exc:
            raise exc
        return SimpleNamespace(stdout=stdout, returncode=returncode, stderr=stderr)

    return runner


class TestRunDedup:
    def test_parses_hits_number_and_title(self):
        out = _REAL_RUN_DEDUP(["閘門 dedup"], runner=_fake_runner(REPORT))
        assert out.hits == [(102, "查重閘門缺口"), (105, "dedup 範本")]
        assert out.error is None

    def test_cmd_uses_dedup_subcommand_with_keywords(self):
        seen = {}

        def runner(cmd, **kwargs):
            seen["cmd"] = cmd
            return SimpleNamespace(stdout="", returncode=0, stderr="")

        _REAL_RUN_DEDUP(["a", "b c"], runner=runner)
        assert seen["cmd"][-4:] == ["dedup", "--keywords", "a", "b c"]

    def test_timeout_becomes_error_and_warns(self, capsys):
        exc = subprocess.TimeoutExpired(cmd="x", timeout=1)
        out = _REAL_RUN_DEDUP(["k"], runner=_fake_runner(exc=exc))
        assert out.hits == [] and "TimeoutExpired" in out.error
        assert "查重未完成" in capsys.readouterr().err

    def test_nonzero_exit_becomes_error(self, capsys):
        out = _REAL_RUN_DEDUP(
            ["k"], runner=_fake_runner(returncode=1, stderr="gh: offline")
        )
        assert "exit 1" in out.error and "gh: offline" in out.error
        assert "查重未完成" in capsys.readouterr().err

    def test_skipped_tokens_reported_as_error_with_hits_kept(self, capsys):
        report = REPORT.replace("略過的 token 數：0", "略過的 token 數：2")
        out = _REAL_RUN_DEDUP(["k"], runner=_fake_runner(report))
        assert len(out.hits) == 2 and "2 個" in out.error
        assert out.partial is True
        assert "查重部分未完成" in capsys.readouterr().err

    def test_partial_exit_with_report_keeps_hits(self, capsys):
        """dedup 有 token 被略過時 exit 3、報告完整：照舊解析為 partial，不丟命中。"""
        report = REPORT.replace("略過的 token 數：0", "略過的 token 數：1")
        out = _REAL_RUN_DEDUP(["k"], runner=_fake_runner(report, returncode=3))
        assert out.hits == [(102, "查重閘門缺口"), (105, "dedup 範本")]
        assert out.partial is True and "1 個" in out.error
        assert "查重部分未完成" in capsys.readouterr().err

    def test_partial_exit_without_report_is_full_failure(self, capsys):
        """對照：同為 exit 3 但 stdout 無報告末行（如前置檢查失敗），仍走全失敗。"""
        out = _REAL_RUN_DEDUP(
            ["k"], runner=_fake_runner("", returncode=3, stderr="無法執行：gh 未登入")
        )
        assert out.hits == [] and out.partial is False
        assert "exit 3" in out.error and "gh 未登入" in out.error

    def test_partial_exit_with_zero_skipped_still_partial(self):
        """結束碼宣告涵蓋不完整而末行略過數為 0：不得當作完整查重。"""
        out = _REAL_RUN_DEDUP(["k"], runner=_fake_runner(REPORT, returncode=3))
        assert len(out.hits) == 2
        assert out.partial is True and "exit 3" in out.error

    def test_other_nonzero_exit_with_report_is_full_failure(self):
        """非 3 的非 0 結束碼即使 stdout 有報告也不解析，維持全失敗。"""
        out = _REAL_RUN_DEDUP(["k"], runner=_fake_runner(REPORT, returncode=1))
        assert out.hits == [] and "exit 1" in out.error

    def test_failure_also_logged(self, caplog):
        exc = subprocess.TimeoutExpired(cmd="x", timeout=1)
        with caplog.at_level("WARNING"):
            _REAL_RUN_DEDUP(["k"], runner=_fake_runner(exc=exc))
        assert any("查重未完成" in r.getMessage() for r in caplog.records)

    def test_partial_label_differs_from_full_failure(self, monkeypatch, tmp_path):
        partial = DedupOutcome(hits=[(1, "x")], error="2 個", partial=True)
        full = DedupOutcome(error="boom")
        body_p = _build(monkeypatch, tmp_path, ["k"], partial)
        (tmp_path / "f").mkdir()
        body_f = _build(monkeypatch, tmp_path / "f", ["k"], full)
        assert "查重部分未完成：2 個" in body_p
        assert "查重部分未完成" not in body_f and "查重未完成：boom" in body_f


def _config():
    return {
        "type": "IMP",
        "title": "t",
        "what": "t",
        "who": "thyme-python-developer",
        "ticket_type": "IMP",
        "priority": "P2",
        "when": "w",
        "where_layer": "x",
        "where_files": [".claude/hooks/a.py"],
        "why": "w",
        "how_task_type": "Implementation",
        "how_strategy": "s",
        "acceptance": ["a"],
        "version": "0.1.0",
        "wave": 1,
        "ticket_id": "0.1.0-W1-001",
    }


def _build(monkeypatch, tmp_path, dedup_keywords, outcome):
    path = tmp_path / "0.1.0-W1-001.md"
    saved = {}
    monkeypatch.setattr(create_mod, "get_tickets_dir", lambda v: tmp_path)
    monkeypatch.setattr(create_mod, "get_ticket_path", lambda v, t: path)

    def save(ticket, p):
        saved["body"] = ticket["_body"]
        p.write_text("x", encoding="utf-8")

    monkeypatch.setattr(create_mod, "save_ticket", save)
    cfg = _config()
    cfg["dedup_keywords"] = dedup_keywords
    cfg["dedup_outcome"] = outcome
    create_mod._build_and_save_ticket("0.1.0", "0.1.0-W1-001", cfg)
    return saved["body"]


class TestCreateWiring:
    def test_hits_written_to_record(self, monkeypatch, tmp_path):
        outcome = DedupOutcome(hits=[(102, "查重閘門缺口")])
        body = _build(monkeypatch, tmp_path, ["閘門"], outcome)
        assert "### 查重紀錄" in body
        assert "- 僅列出：#102 查重閘門缺口" in body

    def test_failure_does_not_block_and_records_incomplete(self, monkeypatch, tmp_path):
        outcome = DedupOutcome(error="TimeoutExpired: 90s")
        body = _build(monkeypatch, tmp_path, ["閘門"], outcome)
        assert "查重未完成：TimeoutExpired: 90s" in body

    def test_no_keywords_skips_record(self, monkeypatch, tmp_path):
        body = _build(monkeypatch, tmp_path, None, DedupOutcome())
        assert "### 查重紀錄" not in body


def _group(keyword, *issues):
    """issues 為 (號碼, 命中詞字串)；命中詞為 None 表示該筆沒有命中詞行。"""
    lines = [f"## 關鍵字「{keyword}」（{len(issues)} 則命中）"]
    for num, tokens in issues:
        lines += [f"  - #{num} [open] t{num}", f"    https://example/{num}"]
        if tokens is not None:
            lines.append(f"    命中詞：{tokens}｜命中位置：body")
    return "\n".join(lines) + "\n\n"


class TestHitOrder:
    def test_orders_by_distinct_token_count_across_groups_then_number(self):
        report = _group("a", (1, "甲"), (7, "甲、乙"), (9, "甲")) + _group(
            "b", (1, "甲"), (3, None), (9, "丙、丁"), (5, "（無）")
        )
        out = dedup_runner.parse_dedup_report(report)
        # 命中詞數：#9=3（跨組聯集）、#7=2、#1=1（同詞兩組只計一次）、#3=#5=0
        assert [num for num, _ in out.hits] == [9, 7, 1, 3, 5]


def _hits(count):
    return DedupOutcome(hits=[(n, f"標題{n}") for n in range(101, 101 + count)])


def _listed(count):
    return "\n".join(f"- 僅列出：#{n} 標題{n}" for n in range(101, 101 + count))


class TestHitListLimit:
    def test_ten_hits_output_unchanged(self, monkeypatch, tmp_path):
        body = _build(monkeypatch, tmp_path, ["k"], _hits(10))
        header = "dedup 命中 issue（請覆核關係：重複／切分／引用）：\n\n"
        assert f"{header}{_listed(10)}\n\n" in body
        assert "其餘" not in body

    def test_eleven_hits_lists_rest_by_number_only(self, monkeypatch, tmp_path):
        body = _build(monkeypatch, tmp_path, ["k"], _hits(11))
        expected = (
            "dedup 命中 issue 共 11 則，依命中的關鍵字數排序，前 10 則附標題"
            "（請覆核關係：重複／切分／引用）：\n\n"
            f"{_listed(10)}\n"
            "- 其餘 1 則只列號碼（標題以上列關鍵字重跑 section_comment.py dedup 查看）：#111\n\n"
        )
        assert expected in body
        assert "標題111" not in body

    def test_rest_numbers_all_present_in_order(self, monkeypatch, tmp_path):
        body = _build(monkeypatch, tmp_path, ["k"], _hits(13))
        assert "共 13 則" in body
        assert "其餘 3 則只列號碼" in body and "：#111、#112、#113\n" in body
