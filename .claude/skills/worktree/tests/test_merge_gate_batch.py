"""
合併閘門自動批次測試（3.3.1-W1-001.1）

分三層：merge_cas 的批次鏈（假檢查）、MergeGate 的候選組成與 follower 判定（真名額目錄）、
worktree_manager 的成功與逾時路徑。E1 以 N=1 與 N=4 各跑一次斷言產物不同；E2 放已知重疊的分支，
斷言它被判為衝突不併。
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / ".claude"))

import merge_cas as mc  # noqa: E402
import merge_gate as mg  # noqa: E402
import worktree_manager as wm  # noqa: E402
from lib import slot_gate  # noqa: E402


def git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def commit_file(repo, name, text, msg):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-m", msg)


def make_branch(repo, name, files):
    git(repo, "checkout", "-b", name, "main")
    for fname in files:
        commit_file(repo, fname, f"{name}\n", f"{name} {fname}")
    git(repo, "checkout", "main")


def sha_of(repo, branch):
    return git(repo, "rev-parse", f"refs/heads/{branch}")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "_sleep", lambda _s: None)
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-b", "main")
    git(r, "config", "user.email", "t@example.com")
    git(r, "config", "user.name", "t")
    commit_file(r, "pubspec.yaml", "name: app\n", "base pubspec")
    for i in range(1, 6):
        commit_file(r, f"lib/f{i}.txt", "base\n", f"base f{i}")
    slots = tmp_path / "slots"
    slots.mkdir(mode=0o700)
    monkeypatch.setenv("CLAUDE_SLOT_LOCK_DIR", str(slots))
    monkeypatch.chdir(r)
    monkeypatch.setattr(wm, "get_project_root", lambda: str(r))
    return r


@pytest.fixture
def sleepers():
    procs = []
    yield procs
    for p in procs:
        p.kill()
        p.wait()


def hooks_for(repo, names, alive=None, refused=None, dropped=None):
    """follower 為 names 的假掛點；alive 預設全存活。"""
    items = [mc.BatchItem(n, sha_of(repo, n), f"Merge {n} (T-{n})") for n in names]
    return mc.BatchHooks(
        collect=lambda: items,
        alive=alive or (lambda _i: True),
        on_refused=lambda i, r: refused.append((i.branch, r.reason)) if refused is not None else None,
        on_dropped=lambda i: dropped.append(i.branch) if dropped is not None else None,
    )


def counting_check(calls, red_files=()):
    """檢查：合併 commit 的 tree 中 red_files 任一檔內容已非 base（壞票內容在樹中）即紅燈。"""
    def check(commit, ref, old, attempt):
        calls.append(commit)
        for f in red_files:
            shown = subprocess.run(["git", "show", f"{commit}:{f}"], capture_output=True, text=True).stdout
            if shown.strip() != "base":  # 該檔已被某分支改動 = 壞票的內容在樹中
                return mc.CheckResult(False, f"[flutter] 全套件紅燈（exit 1），失敗項：{f}")
        return mc.CheckResult(True)
    return check


def merge_subjects(repo):
    return git(repo, "log", "--merges", "--format=%s", "main").splitlines()


class TestBatchChain:
    def test_each_unit_keeps_own_merge_commit_and_one_check(self, repo):
        for i in (1, 2, 3, 4):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        calls = []
        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=counting_check(calls),
                                  message="Merge feat/t1 (T-feat/t1)",
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"]))
        assert out.ok and len(calls) == 1  # 整批只測一次鏈尾
        assert sorted(merge_subjects(repo)) == sorted(f"Merge feat/t{i} (T-feat/t{i})" for i in (1, 2, 3, 4))
        assert out.commit_sha == git(repo, "log", "--merges", "--format=%H", "--grep=feat/t1", "main")

    def test_e1_solo_versus_batch_differ(self, repo):
        """E1：同批 fixture，單票（N=1 等價，不給 batch）與批次各跑一次，產物不同。"""
        for i in (1, 2, 3, 4):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        base = git(repo, "rev-parse", "main")
        solo_calls = []
        for i in (1, 2, 3, 4):
            assert mc.merge_branch_cas(f"feat/t{i}", repo=str(repo), pre_merge_check=counting_check(solo_calls)).ok
        git(repo, "update-ref", "refs/heads/main", base)
        git(repo, "reset", "-q", "--hard")
        batch_calls = []
        assert mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=counting_check(batch_calls),
                                   batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"])).ok
        assert len(solo_calls) == 4 and len(batch_calls) == 1

    def test_red_third_only_third_refused(self, repo):
        for i in (1, 2, 3, 4):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        calls, refused = [], []
        out = mc.merge_branch_cas("feat/t1", repo=str(repo),
                                  pre_merge_check=counting_check(calls, red_files=["lib/f3.txt"]),
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"], refused=refused))
        assert out.ok
        assert [b for b, _ in refused] == ["feat/t3"] and "全套件紅燈" in refused[0][1]
        assert git(repo, "show", "main:lib/f3.txt") == "base"  # 紅燈票未寫入
        assert git(repo, "show", "main:lib/f4.txt") == "feat/t4"
        assert len(calls) == 4  # 鏈尾、前綴 m2、前綴 m3（定位）、重建後的 t4

    def test_red_leader_followers_still_written(self, repo):
        for i in (1, 2, 3):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        out = mc.merge_branch_cas("feat/t1", repo=str(repo),
                                  pre_merge_check=counting_check([], red_files=["lib/f1.txt"]),
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3"]))
        assert not out.ok and "全套件紅燈" in out.error
        assert git(repo, "show", "main:lib/f1.txt") == "base"
        assert git(repo, "show", "main:lib/f3.txt") == "feat/t3"

    def test_follower_gone_before_write_is_dropped_not_written(self, repo):
        """修訂 High 1：入選者排隊檔在 CAS 前消失，自鏈中剔除並重建，不寫入它。"""
        for i in (1, 2, 3):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        dropped = []
        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=counting_check([]),
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3"],
                                                  alive=lambda i: i.branch != "feat/t2", dropped=dropped))
        assert out.ok and dropped == ["feat/t2"]
        assert git(repo, "show", "main:lib/f2.txt") == "base"
        assert git(repo, "show", "main:lib/f3.txt") == "feat/t3"

    def test_follower_conflict_dropped_leader_unaffected(self, repo):
        make_branch(repo, "feat/t1", ["lib/f1.txt"])
        make_branch(repo, "feat/t2", ["lib/f1.txt"])  # 與領導者同檔：鏈中衝突
        dropped = []
        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=counting_check([]),
                                  batch=hooks_for(repo, ["feat/t2"], dropped=dropped))
        assert out.ok and dropped == ["feat/t2"]


class TestBatchStatePollution:
    HOOK_TEST = ".claude/hooks/tests/test_h.py"
    FOO_TEST = ".claude/skills/foo/tests/test_foo.py"

    def test_bisect_rejects_polluter_and_lands_innocent(self, repo):
        """鏈尾因狀態污染判紅後對半：污染票被退、無辜票合入（真 MergeGate，假套件執行器）。"""
        ini = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
        for rel, text in ((".claude/hooks/pyproject.toml", ini), (self.HOOK_TEST, "base\n"),
                          (".claude/skills/foo/pyproject.toml", ini), (self.FOO_TEST, "base\n")):
            commit_file(repo, rel, text, f"base {rel}")
        make_branch(repo, "feat/polluter", [self.HOOK_TEST])
        make_branch(repo, "feat/innocent", [self.FOO_TEST])
        writes = []

        def run(argv, cwd):
            is_foo = any(".claude/skills/foo" in part for part in argv)
            if not is_foo and (Path(cwd) / self.HOOK_TEST).read_text() == "feat/polluter\n":
                writes.append(cwd)
                state = repo / ".claude/state/polluted.json"
                state.parent.mkdir(parents=True, exist_ok=True)
                state.write_text(json.dumps({"run": len(writes)}))  # 每次內容不同，重跑仍看得出變動
            return 0, "1 passed in 0.1s"

        refused = []
        out = mc.merge_branch_cas("feat/polluter", repo=str(repo),
                                  pre_merge_check=mg.MergeGate(str(repo), run, periodic=None),
                                  batch=hooks_for(repo, ["feat/innocent"], refused=refused))
        landed = {rel: git(repo, "show", f"main:{rel}") for rel in (self.HOOK_TEST, self.FOO_TEST)}
        assert landed == {self.HOOK_TEST: "base", self.FOO_TEST: "feat/innocent"}, (out, refused)
        assert not out.ok and "polluted.json" in out.error
        assert refused == []


def add_waiter(slots, seq, pid, branch, sha, repo, **over):
    info = {"pid": pid, "command": ["merge-gate", branch], "estimate": 10.0, "arrived": "x",
            "repo": str(repo.resolve()), "branch": branch, "branch_sha": sha, "target": "main",
            "message": f"Merge {branch}"}
    info.update(over)
    (Path(slots) / f"queue-{seq:012d}-{pid}.json").write_text(json.dumps(info))


def sleeper(sleepers):
    p = subprocess.Popen(["sleep", "60"])
    sleepers.append(p)
    return p.pid


def gate_for(repo):
    return mg.MergeGate(str(repo), lambda a, c: (0, "ok"))


class TestCollect:
    def setup_branches(self, repo):
        make_branch(repo, "feat/3.3.1-W1-213.8", ["lib/f1.txt"])  # 領導者
        make_branch(repo, "feat/3.3.1-W1-overlap", ["lib/f1.txt"])  # 與領導者重疊
        make_branch(repo, "feat/3.3.1-W1-214", ["lib/f2.txt"])
        make_branch(repo, "feat/3.3.1-W1-215", ["lib/f3.txt"])

    def collect(self, repo, sleepers, slots, extra=None):
        self.setup_branches(repo)
        gate = gate_for(repo)
        names = ["feat/3.3.1-W1-overlap", "feat/3.3.1-W1-214", "feat/3.3.1-W1-215"]
        with gate.hold("feat/3.3.1-W1-213.8", "main"):
            for n, name in enumerate(names):
                add_waiter(slots, 900 + n, sleeper(sleepers), name, sha_of(repo, name), repo, **(extra or {}))
            items = gate.collect_batch("feat/3.3.1-W1-213.8", "main")
            # 離開名額區段時沒有結果的認領會撤除，須在區段內讀
            self.claims = {p.name: json.loads(p.read_text()) for p in Path(slots).glob("claim-*")}
            return gate, items

    def test_overlapping_branch_is_judged_conflict_e2(self, repo, sleepers, tmp_path):
        gate, items = self.collect(repo, sleepers, tmp_path / "slots")
        assert [i.branch for i in items] == ["feat/3.3.1-W1-214", "feat/3.3.1-W1-215"]
        assert "feat/3.3.1-W1-overlap" not in [i.branch for i in items]
        assert gate.batch_id.startswith("b")

    def test_claims_written_only_for_included(self, repo, sleepers, tmp_path):
        slots = tmp_path / "slots"
        gate, items = self.collect(repo, sleepers, slots)
        assert len(self.claims) == 2
        for i in items:
            assert self.claims[f"claim-{i.ref['pid']}-{i.ref['key']}.json"]["batch"] == gate.batch_id

    def test_e1_batch_max_one_disables(self, repo, sleepers, tmp_path, monkeypatch):
        monkeypatch.setenv(mg.BATCH_MAX_ENV, "1")
        _, items = self.collect(repo, sleepers, tmp_path / "slots")
        assert items == []

    def test_batch_max_caps_followers(self, repo, sleepers, tmp_path, monkeypatch):
        monkeypatch.setenv(mg.BATCH_MAX_ENV, "2")
        _, items = self.collect(repo, sleepers, tmp_path / "slots")
        assert [i.branch for i in items] == ["feat/3.3.1-W1-214"]

    def test_stale_sha_and_old_format_not_batched(self, repo, sleepers, tmp_path):
        slots = tmp_path / "slots"
        self.setup_branches(repo)
        gate = gate_for(repo)
        with gate.hold("feat/3.3.1-W1-213.8", "main"):
            add_waiter(slots, 900, sleeper(sleepers), "feat/3.3.1-W1-214", "0" * 40, repo)
            (slots / f"queue-{901:012d}-{sleeper(sleepers)}.json").write_text(
                json.dumps({"command": ["merge-gate", "x"], "estimate": 1}))  # 舊格式無欄位
            assert gate.collect_batch("feat/3.3.1-W1-213.8", "main") == []

    def test_declaration_change_not_batched(self, repo, sleepers, tmp_path):
        slots = tmp_path / "slots"
        make_branch(repo, "feat/lead", ["lib/f1.txt"])
        make_branch(repo, "feat/decl", [mg.DECLARATION_PATH])
        gate = gate_for(repo)
        with gate.hold("feat/lead", "main"):
            add_waiter(slots, 900, sleeper(sleepers), "feat/decl", sha_of(repo, "feat/decl"), repo)
            assert gate.collect_batch("feat/lead", "main") == []

    def test_holder_estimate_updated_for_union(self, repo, sleepers, tmp_path):
        slots = tmp_path / "slots"
        self.setup_branches(repo)
        gate = gate_for(repo)
        with gate.hold("feat/3.3.1-W1-213.8", "main"):
            add_waiter(slots, 900, sleeper(sleepers), "feat/3.3.1-W1-214", sha_of(repo, "feat/3.3.1-W1-214"), repo)
            gate.collect_batch("feat/3.3.1-W1-213.8", "main")
            info = json.loads((slots / "heavy-slot-0.holder.json").read_text())
            assert info["estimate"] == mg.suite_estimate_seconds([mg.SUITE_FLUTTER], str(repo))


class TestFollowerSide:
    def own_key(self, gate, branch):
        gate.queue_extra(branch, "main", None)
        return gate._own

    def test_verdict_is_reported_as_refusal(self, repo, tmp_path):
        import os
        slots = tmp_path / "slots"
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/f", "main"):
            key, _ = self.own_key(gate, "feat/f")
            slot_gate.write_sidecar(str(slots), "verdict", os.getpid(), key,
                                    {"batch": "b1", "result": "拒絕", "reason": "[flutter] 全套件紅燈（exit 1）"})
            out = gate.followed_outcome("feat/f", "main")
        assert out is not None and not out.ok and out.via == "批次 b1"
        assert mg.gate_result_label(out.kind) == mg.GATE_RED  # 沒有 kind 的裁決檔（舊行程寫的）視為紅燈

    def land(self, repo, branch):
        git(repo, "merge", "--no-ff", "-m", f"Merge {branch}", branch)

    def claim(self, gate, slots, branch):
        import os
        key, _ = self.own_key(gate, branch)
        slot_gate.write_sidecar(str(slots), "claim", os.getpid(), key, {"batch": "b9"})

    def test_claim_and_ancestor_is_success_with_source(self, repo, tmp_path):
        slots = tmp_path / "slots"
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/f", "main"):
            self.claim(gate, slots, "feat/f")
            self.land(repo, "feat/f")
            out = gate.followed_outcome("feat/f", "main")
        assert out.ok and out.via == "批次 b9" and out.commit_sha == git(repo, "rev-parse", "main")

    def test_claim_without_landing_runs_solo(self, repo, tmp_path):
        slots = tmp_path / "slots"
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/f", "main"):
            self.claim(gate, slots, "feat/f")
            assert gate.followed_outcome("feat/f", "main") is None
        assert list(slots.glob("claim-*")) == []

    def test_ancestor_without_claim_keeps_existing_behavior(self, repo, tmp_path):
        """PM 裁定：無認領檔而已是祖先視為閘門外合併，維持既有「已包含」錯誤路徑。"""
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/f", "main"):
            self.land(repo, "feat/f")
            assert gate.followed_outcome("feat/f", "main") is None
        landed = gate.landed_outcome("main", require_claim=False)
        assert landed.via == "未經本閘門"


class TestManagerPaths:
    def test_follower_success_skips_sync_and_three_planes(self, monkeypatch, capsys):
        def boom(*a, **k):
            raise AssertionError("follower 成功路徑不得核對三平面")
        monkeypatch.setattr(wm, "split_mismatched", boom)
        rc = wm._print_merge_outcome(mc.MergeOutcome(True, commit_sha="abc123", via="批次 b9"), "T")
        out = capsys.readouterr().out
        assert rc == 0 and "批次 b9" in out and "abc123" in out

    def run_timeout(self, repo, monkeypatch, land):
        from contextlib import contextmanager
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        if land:
            git(repo, "merge", "--no-ff", "-m", "Merge feat/f", "feat/f")
        gate = gate_for(repo)

        @contextmanager
        def timed_out(self_, branch, base):
            self_.queue_extra(branch, base, None)
            raise mg.SlotWaitRefused(125)
            yield

        monkeypatch.setattr(mg.MergeGate, "hold", timed_out)
        return wm._merge_through_gate(gate, "feat/f", "feat/f", None)

    def test_timeout_after_leader_wrote_reports_success(self, repo, monkeypatch, capsys):
        assert self.run_timeout(repo, monkeypatch, land=True) == 0
        assert "未經本閘門" in capsys.readouterr().out

    def test_timeout_without_landing_still_refused(self, repo, monkeypatch):
        assert self.run_timeout(repo, monkeypatch, land=False) == 125


class TestLandedCommitLocation:
    """3.9.0-W1-054：回報的合併 commit 為本票的 merge commit，找不到標未定位而非 tip。"""

    def test_reports_own_merge_commit_not_tip(self, repo):
        make_branch(repo, "feat/a", ["lib/f1.txt"])
        make_branch(repo, "feat/b", ["lib/f2.txt"])
        git(repo, "merge", "--no-ff", "-m", "Merge feat/a", "feat/a")
        own = git(repo, "rev-parse", "HEAD")
        git(repo, "merge", "--no-ff", "-m", "Merge feat/b", "feat/b")
        gate = gate_for(repo)
        found = gate._merge_commit_of(sha_of(repo, "feat/a"), "main")
        assert found == own and found != git(repo, "rev-parse", "main")

    def test_unlocatable_is_marked_not_tip(self, repo):
        make_branch(repo, "feat/a", ["lib/f1.txt"])
        git(repo, "merge", "--ff-only", "feat/a")  # fast-forward：無 merge commit 可定位
        gate = gate_for(repo)
        assert gate._merge_commit_of(sha_of(repo, "feat/a"), "main") == mg.COMMIT_UNLOCATED


class TestSyncRangePerSegment:
    def external_commit(self, repo):
        import os
        env = {**os.environ, "GIT_INDEX_FILE": str(repo / ".git" / "ext-index")}

        def run(*args, **kw):
            return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True,
                                  text=True, **kw).stdout.strip()

        run("read-tree", "main")
        blob = run("hash-object", "-w", "--stdin", input="ext\n")
        run("update-index", "--add", "--cacheinfo", f"100644,{blob},ext/x.txt")
        commit = run("commit-tree", run("write-tree"), "-p", "main", "-m", "external")
        git(repo, "update-ref", "refs/heads/main", commit)

    def test_external_commit_between_writes_not_synced(self, repo, monkeypatch):
        for i in (1, 2, 3, 4):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        base = git(repo, "rev-parse", "main")
        state = {"injected": False}

        def check(commit, ref, old, attempt):
            if git(repo, "rev-parse", "main") != base and not state["injected"]:
                state["injected"] = True  # 前綴已寫入後、下一次寫入前插入外部 commit
                self.external_commit(repo)
            shown = subprocess.run(["git", "show", f"{commit}:lib/f2.txt"],
                                   capture_output=True, text=True).stdout
            return mc.CheckResult(False, "紅燈 f2") if shown.strip() != "base" else mc.CheckResult(True)

        calls = []
        real = mc._sync_shared_checkout
        monkeypatch.setattr(mc, "_sync_shared_checkout",
                            lambda r, b, o, n, *rest: calls.append((o, n)) or real(r, b, o, n, *rest))
        mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=check,
                            message="Merge feat/t1 (T-feat/t1)",
                            batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"]))
        assert state["injected"] and len(calls) >= 2
        for old, new in calls:  # 每段範圍都不含外部 commit 的檔
            changed = git(repo, "diff-tree", "-r", "--name-only", old, new).splitlines()
            assert "ext/x.txt" not in changed


# ---------- 未判定：卡住與總時長逾時不是紅燈，不對半、不歸咎任何一張票 ----------

def undetermined_check(calls, undetermined_from=1, red_files=()):
    """第 undetermined_from 次檢查起回未判定；之前依 red_files 判紅或綠。"""
    def check(commit, ref, old, attempt):
        calls.append(commit)
        if len(calls) >= undetermined_from:
            return mc.CheckResult(False, f"{mc.UNDETERMINED_MARKER} [hooks] 無輸出卡住", mc.KIND_UNDETERMINED)
        for f in red_files:
            shown = subprocess.run(["git", "show", f"{commit}:{f}"], capture_output=True, text=True).stdout
            if shown.strip() != "base":
                return mc.CheckResult(False, f"[hooks] 全套件紅燈（exit 1），失敗項：{f}")
        return mc.CheckResult(True)
    return check


def four_branches(repo):
    for i in (1, 2, 3, 4):
        make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])


class TestUndeterminedBatch:
    def test_hung_batch_is_not_bisected_and_nobody_is_refused_or_written(self, repo):
        four_branches(repo)
        calls, refused = [], []
        before = git(repo, "rev-parse", "main")
        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=undetermined_check(calls),
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"], refused=refused))
        assert not out.ok and out.error.startswith(mc.UNDETERMINED_MARKER)
        assert len(calls) == 1  # 套件只跑一次，沒有對半重跑
        assert git(repo, "rev-parse", "main") == before
        assert [b for b, _ in refused] == ["feat/t2", "feat/t3", "feat/t4"]
        assert all(r.startswith(mc.UNDETERMINED_MARKER) for _, r in refused)

    def test_contrast_red_chain_is_still_bisected(self, repo):
        """對照：同情境改為紅燈，仍對半（檢查次數多於 1）並只拒絕壞票。"""
        four_branches(repo)
        calls, refused = [], []
        out = mc.merge_branch_cas("feat/t1", repo=str(repo),
                                  pre_merge_check=counting_check(calls, red_files=["lib/f3.txt"]),
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"], refused=refused))
        assert out.ok and len(calls) > 1
        assert [b for b, _ in refused] == ["feat/t3"]

    def test_hang_during_bisect_keeps_written_prefix_and_leaves_rest_undetermined(self, repo):
        four_branches(repo)
        calls, refused = [], []
        # 第 1 次（鏈尾）紅燈、第 2 次（前綴 t1+t2）綠燈寫入、第 3 次卡住
        state = {"n": 0}

        def check(commit, ref, old, attempt):
            state["n"] += 1
            calls.append(commit)
            if state["n"] == 1:
                return mc.CheckResult(False, "[hooks] 全套件紅燈（exit 1），失敗項：x")
            if state["n"] == 2:
                return mc.CheckResult(True)
            return mc.CheckResult(False, f"{mc.UNDETERMINED_MARKER} [hooks] 無輸出卡住", mc.KIND_UNDETERMINED)

        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=check,
                                  message="Merge feat/t1 (T-feat/t1)",
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"], refused=refused))
        assert out.ok and state["n"] == 3
        assert sorted(merge_subjects(repo)) == ["Merge feat/t1 (T-feat/t1)", "Merge feat/t2 (T-feat/t2)"]
        assert [b for b, _ in refused] == ["feat/t3", "feat/t4"]
        assert all(r.startswith(mc.UNDETERMINED_MARKER) for _, r in refused)

    def test_leader_hang_alone_is_undetermined_without_retry(self, repo):
        make_branch(repo, "feat/t1", ["lib/f1.txt"])
        calls = []
        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=undetermined_check(calls))
        assert not out.ok and out.error.startswith(mc.UNDETERMINED_MARKER)
        assert len(calls) == 1 and out.attempts == 1

    @pytest.mark.parametrize("kind,expected", [("", "aborted"), ("undetermined", "undetermined")])
    def test_outcome_kind_follows_check_result(self, repo, kind, expected):
        make_branch(repo, "feat/t1", ["lib/f1.txt"])
        out = mc.merge_branch_cas("feat/t1", repo=str(repo),
                                  pre_merge_check=lambda *_a: mc.CheckResult(False, "卡住了", kind))
        assert out.kind == expected and out.error == "卡住了"

    def test_result_labels(self):
        labels = {k: mg.gate_result_label(k) for k in
                  (mc.KIND_UNDETERMINED, mc.KIND_NOT_EXECUTED, mc.KIND_RED, mc.KIND_ABORTED)}
        assert labels == {"undetermined": "未判定", "not_executed": "逾時", "red": "紅燈", "aborted": "中止"}


HOOK_TEST = ".claude/hooks/tests/test_h.py"


def hook_repo(repo):
    ini = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
    for rel, text in ((".claude/hooks/pyproject.toml", ini), (HOOK_TEST, "base\n")):
        commit_file(repo, rel, text, f"base {rel}")


def hung_outcome(text="a/t.py::test_slow "):
    outcome = mg.SuiteOutcome(mg.HANG_RC, text, 301.0)
    outcome.hung, outcome.process_snapshot = True, "pid ppid pgid"
    return outcome


class TestUndeterminedThroughGate:
    @pytest.fixture(autouse=True)
    def clean_env(self, monkeypatch):
        monkeypatch.delenv(mg.SILENCE_ENV, raising=False)
        monkeypatch.delenv(mg.BATCH_MAX_ENV, raising=False)

    def merge(self, repo, gate, branch="feat/hung", **kw):
        gate.batch_hooks(branch, "main")  # 登記分支名，供理由附單獨重送指令
        return mc.merge_branch_cas(branch, repo=str(repo), pre_merge_check=gate, **kw)

    def test_hung_suite_gives_undetermined_with_resend_command(self, repo):
        hook_repo(repo)
        make_branch(repo, "feat/hung", [HOOK_TEST])
        calls = []
        gate = mg.MergeGate(str(repo), lambda a, c: calls.append(a) or hung_outcome(), periodic=None)
        out = self.merge(repo, gate)
        assert not out.ok and out.error.startswith(mc.UNDETERMINED_MARKER)
        assert "以原參數重送：MERGE_GATE_BATCH_MAX=1 worktree merge <原參數>" in out.error
        assert "--branch" not in out.error  # 改用 --branch 會略過票狀態檢查並丟掉 --pre-acceptance 與 --message
        assert len(calls) == 1
        assert mg.gate_result_label(out.kind) == mg.GATE_UNDETERMINED

    def test_gate_returns_flag_not_just_text(self, repo):
        hook_repo(repo)
        make_branch(repo, "feat/hung", [HOOK_TEST])
        gate = mg.MergeGate(str(repo), lambda a, c: hung_outcome(), periodic=None)
        branch_sha = sha_of(repo, "feat/hung")
        commit = git(repo, "commit-tree", f"{branch_sha}^{{tree}}", "-p", "main", "-p", branch_sha, "-m", "m")
        result = gate(commit, "refs/heads/main", git(repo, "rev-parse", "main"), 1)
        assert result.passed is False and result.kind == mc.KIND_UNDETERMINED

    def test_total_timeout_124_is_undetermined_too(self, repo):
        hook_repo(repo)
        make_branch(repo, "feat/slow", [HOOK_TEST])
        gate = mg.MergeGate(str(repo), lambda a, c: (124, "step 9\n"), periodic=None)
        out = self.merge(repo, gate, "feat/slow")
        assert out.error.startswith(mc.UNDETERMINED_MARKER) and "step 9" in out.error
        assert mg.gate_result_label(out.kind) == mg.GATE_UNDETERMINED

    def test_red_and_slot_timeout_are_not_undetermined(self, repo):
        hook_repo(repo)
        make_branch(repo, "feat/red", [HOOK_TEST])
        red = self.merge(repo, mg.MergeGate(str(repo), lambda a, c: (1, "FAILED x::y\n1 failed"), periodic=None),
                         "feat/red")
        assert mg.gate_result_label(red.kind) == mg.GATE_RED
        wait = self.merge(repo, mg.MergeGate(str(repo), lambda a, c: refused_outcome(), periodic=None), "feat/red")
        assert mg.gate_result_label(wait.kind) == mg.GATE_TIMEOUT

    def test_state_pollution_with_hang_is_red_not_undetermined(self, repo):
        hook_repo(repo)
        make_branch(repo, "feat/polluter", [HOOK_TEST])

        def run(argv, cwd):
            state = repo / ".claude/state/polluted.json"
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text("{}")
            return hung_outcome()

        gate = mg.MergeGate(str(repo), run, periodic=None)
        gate.batch_hooks("feat/polluter", "main")
        sha = sha_of(repo, "feat/polluter")
        commit = git(repo, "commit-tree", f"{sha}^{{tree}}", "-p", "main", "-p", sha, "-m", "m")
        result = gate(commit, "refs/heads/main", git(repo, "rev-parse", "main"), 1)
        assert result.passed is False and result.kind == mc.KIND_ABORTED
        assert "polluted.json" in result.reason

    def test_leader_already_written_gets_no_count_and_no_note(self, repo):
        """對半途中才未判定、領導者已在綠燈前綴寫入：不替已合入的分支累加次數或寫處置段。"""
        hook_repo(repo)
        make_branch(repo, "feat/hung", [HOOK_TEST])
        git(repo, "merge", "--no-ff", "-m", "Merge feat/hung", "feat/hung")  # 領導者已寫入
        git(repo, "checkout", "-b", "feat/other", "main")
        commit_file(repo, ".claude/hooks/tests/test_h2.py", "x\n", "other")
        git(repo, "checkout", "main")
        gate = mg.MergeGate(str(repo), lambda a, c: hung_outcome(), periodic=None)
        gate.batch_hooks("feat/hung", "main")
        sha = sha_of(repo, "feat/other")
        commit = git(repo, "commit-tree", f"{sha}^{{tree}}", "-p", "main", "-p", sha, "-m", "m")
        result = gate(commit, "refs/heads/main", git(repo, "rev-parse", "main"), 1)
        assert result.kind == mc.KIND_UNDETERMINED and mg.UNDETERMINED_NOTE_HEAD.strip() not in result.reason
        counts = repo / mg.UNDETERMINED_BRANCH_FILE
        assert not counts.exists() or "feat/hung" not in counts.read_text()

    def test_check_exception_text_with_marker_line_is_not_undetermined(self, repo):
        make_branch(repo, "feat/t1", ["lib/f1.txt"])

        def boom(*_a):
            raise RuntimeError(f"壞掉了\n{mc.UNDETERMINED_MARKER} 偽造")
        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=boom)
        assert not out.ok and out.kind == mc.KIND_ABORTED

    def test_batch_follower_gets_undetermined_verdict_not_refusal(self, repo, tmp_path):
        """領導者的批次未判定：跟隨者的裁決檔寫入未判定理由，不寫成被拒的紅燈。"""
        import os
        slots = tmp_path / "slots"
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        leader = mg.MergeGate(str(repo), lambda a, c: (0, "ok"), periodic=None)
        item = mc.BatchItem("feat/f", sha_of(repo, "feat/f"), "m", {"pid": os.getpid(), "key": "k1"})
        leader.batch_id = "b1"
        leader._refuse(item, undetermined_verdict())
        verdict =slot_gate.read_sidecar(str(slots), "verdict", os.getpid(), "k1")
        assert verdict["reason"].startswith(mc.UNDETERMINED_MARKER)
        assert verdict["result"] == mg.GATE_UNDETERMINED


class TestResendAndConsecutive:
    @pytest.fixture(autouse=True)
    def clean_env(self, monkeypatch):
        monkeypatch.delenv(mg.BATCH_MAX_ENV, raising=False)
        monkeypatch.delenv(mg.SILENCE_ENV, raising=False)

    def test_batch_max_one_waiter_registers_no_batch_fields(self, repo, monkeypatch):
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        gate = gate_for(repo)
        assert gate.queue_extra("feat/f", "main", None)["branch"] == "feat/f"  # 對照：未設時登錄
        monkeypatch.setenv(mg.BATCH_MAX_ENV, "1")
        solo = gate_for(repo)
        assert solo.queue_extra("feat/f", "main", None) is None
        assert solo._own is not None  # 自己的已落地偵測不受影響

    def test_waiter_with_batch_fields_is_collected(self, repo, sleepers, tmp_path):
        """對照：未設 MERGE_GATE_BATCH_MAX 的排隊者欄位齊全，會被領導者收入。"""
        make_branch(repo, "feat/lead", ["lib/f1.txt"])
        make_branch(repo, "feat/w", ["lib/f2.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/lead", "main"):
            add_waiter(tmp_path / "slots", 900, sleeper(sleepers), "feat/w", sha_of(repo, "feat/w"), repo)
            assert [i.branch for i in gate.collect_batch("feat/lead", "main")] == ["feat/w"]

    def test_waiter_without_batch_fields_is_not_collected(self, repo, sleepers, tmp_path):
        """MERGE_GATE_BATCH_MAX=1 者的排隊檔沒有批次欄位（queue_extra 回 None），不被領導者收入。"""
        make_branch(repo, "feat/lead", ["lib/f1.txt"])
        make_branch(repo, "feat/w", ["lib/f2.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/lead", "main"):
            pid = sleeper(sleepers)
            (tmp_path / "slots" / f"queue-{900:012d}-{pid}.json").write_text(
                json.dumps({"pid": pid, "command": ["merge-gate", "feat/w"], "estimate": 10.0, "arrived": "x"}))
            assert gate.collect_batch("feat/lead", "main") == []

    def refuse(self, repo, branch="feat/x", sha=None, tmp_pid=4242):
        gate = gate_for(repo)
        item = mc.BatchItem(branch, sha or sha_of(repo, "feat/x"), "m", {"pid": tmp_pid, "key": "k"})
        gate.batch_id = "b1"
        gate._refuse(item, undetermined_verdict())
        return slot_gate.read_sidecar(slot_gate.slot_dir(), "verdict", tmp_pid, "k")["reason"]

    def test_second_consecutive_undetermined_suggests_checking_the_branch(self, repo):
        make_branch(repo, "feat/x", ["lib/f1.txt"])
        first = self.refuse(repo)
        second = self.refuse(repo)
        assert "MERGE_GATE_BATCH_MAX=1" in first and "建議查該分支" not in first
        assert "連續 2 次" in second and "建議查該分支" in second and "feat/x" in second

    def test_new_commit_on_branch_restarts_the_count(self, repo):
        make_branch(repo, "feat/x", ["lib/f1.txt"])
        self.refuse(repo)
        git(repo, "checkout", "feat/x")
        commit_file(repo, "lib/f1.txt", "again\n", "more")
        git(repo, "checkout", "main")
        assert "建議查該分支" not in self.refuse(repo, sha=sha_of(repo, "feat/x"))

    def test_red_result_clears_the_count(self, repo):
        make_branch(repo, "feat/x", ["lib/f1.txt"])
        self.refuse(repo)
        gate = gate_for(repo)
        item = mc.BatchItem("feat/x", sha_of(repo, "feat/x"), "m", {"pid": 4242, "key": "k"})
        gate._refuse(item, mc.SuiteVerdict(mc.KIND_RED, "[hooks] 全套件紅燈（exit 1）"))  # 紅燈：清除
        assert "建議查該分支" not in self.refuse(repo)

    def test_not_executed_keeps_the_count(self, repo):
        make_branch(repo, "feat/x", ["lib/f1.txt"])
        self.refuse(repo)
        item = mc.BatchItem("feat/x", sha_of(repo, "feat/x"), "m", {"pid": 4242, "key": "k"})
        gate_for(repo)._refuse(item, mc.SuiteVerdict(mc.KIND_NOT_EXECUTED, SLOT_WAIT))
        assert "建議查該分支" in self.refuse(repo)

    @pytest.mark.parametrize("middle,suggests", [("refused", True), ("red", False), ("green", False)])
    def test_own_count_across_124_x_124(self, repo, middle, suggests):
        hook_repo(repo)
        make_branch(repo, "feat/x", [HOOK_TEST])
        outcomes = {"refused": refused_outcome(), "red": (1, "FAILED x::y\n"), "green": (0, "1 passed")}
        sha = sha_of(repo, "feat/x")
        commit = git(repo, "commit-tree", f"{sha}^{{tree}}", "-p", "main", "-p", sha, "-m", "m")
        for step in ((124, ""), outcomes[middle], (124, "")):
            gate = mg.MergeGate(str(repo), lambda a, c, s=step: s, periodic=None)
            gate.batch_hooks("feat/x", "main")
            result = gate(commit, "refs/heads/main", git(repo, "rev-parse", "main"), 1)
        assert ("建議查該分支" in result.reason) is suggests


# ---------- 名額等待逾時（125，測試未執行）：不對半、不歸咎任何一張票（3.11.0-W1-495） ----------

SLOT_WAIT = "[hooks] 等待本機名額逾時，全套件未執行"


def slot_wait_result():
    return mc.CheckResult(False, SLOT_WAIT, mc.KIND_NOT_EXECUTED)


def refused_outcome():
    """名額閘門放棄等待的執行結果。"""
    outcome = mg.SuiteOutcome(125, "", 0.0)
    outcome.slot_refused = True
    return outcome


def undetermined_verdict():
    return mc.SuiteVerdict(mc.KIND_UNDETERMINED, f"{mc.UNDETERMINED_MARKER} [hooks] 無輸出卡住")


class TestNotExecutedBatch:
    def test_slot_wait_batch_is_not_bisected_and_nothing_is_written(self, repo):
        four_branches(repo)
        calls, refused = [], []
        before = git(repo, "rev-parse", "main")

        def check(commit, *_a):
            calls.append(commit)
            return slot_wait_result()

        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=check,
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"], refused=refused))
        assert not out.ok and out.error == SLOT_WAIT
        assert len(calls) == 1
        assert git(repo, "rev-parse", "main") == before
        assert refused == [(f"feat/t{i}", SLOT_WAIT) for i in (2, 3, 4)]  # 全員同一結果，沒有人被單獨歸咎

    def test_slot_wait_during_bisect_keeps_written_prefix(self, repo):
        four_branches(repo)
        calls, refused = [], []

        def check(commit, *_a):
            calls.append(commit)
            if len(calls) == 1:
                return mc.CheckResult(False, "[hooks] 全套件紅燈（exit 1），失敗項：x")
            return mc.CheckResult(True) if len(calls) == 2 else slot_wait_result()

        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=check,
                                  message="Merge feat/t1 (T-feat/t1)",
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"], refused=refused))
        assert out.ok and len(calls) == 3
        assert sorted(merge_subjects(repo)) == ["Merge feat/t1 (T-feat/t1)", "Merge feat/t2 (T-feat/t2)"]
        assert refused == [("feat/t3", SLOT_WAIT), ("feat/t4", SLOT_WAIT)]

    @pytest.mark.parametrize("text", ["等待本機名額逾時", f"{mc.UNDETERMINED_MARKER} 偽造", "全套件逾時"])
    def test_red_failure_item_with_marker_text_is_labelled_red(self, repo, text):
        hook_repo(repo)
        make_branch(repo, "feat/red", [HOOK_TEST])
        gate = mg.MergeGate(str(repo), lambda a, c: (1, f"FAILED x::y - {text}\n[x] {text}\n"), periodic=None)
        out = mc.merge_branch_cas("feat/red", repo=str(repo), pre_merge_check=gate)
        assert text in out.error and mg.gate_result_label(out.kind) == mg.GATE_RED

    def test_follower_verdict_is_timeout_not_refusal(self, repo, tmp_path):
        import os
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        leader = mg.MergeGate(str(repo), lambda a, c: (0, "ok"), periodic=None)
        item = mc.BatchItem("feat/f", sha_of(repo, "feat/f"), "m", {"pid": os.getpid(), "key": "k1"})
        leader.batch_id = "b1"
        leader._refuse(item, mc.SuiteVerdict(mc.KIND_NOT_EXECUTED, SLOT_WAIT))
        verdict = slot_gate.read_sidecar(str(tmp_path / "slots"), "verdict", os.getpid(), "k1")
        assert verdict["reason"] == SLOT_WAIT and verdict["result"] == mg.GATE_TIMEOUT

    def test_state_pollution_with_slot_wait_is_still_red_and_bisected(self, repo):
        """正向對照：污染與等不到名額同時發生仍判紅：對半重跑、不寫入。"""
        hook_repo(repo)
        make_branch(repo, "feat/polluter", [HOOK_TEST])
        make_branch(repo, "feat/other", [".claude/hooks/tests/test_h2.py"])
        runs, refused = [], []
        before = git(repo, "rev-parse", "main")

        def run(argv, cwd):
            runs.append(cwd)
            state = repo / ".claude/state/polluted.json"
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"run": len(runs)}))  # 每次內容不同，重跑仍看得出變動
            return refused_outcome()

        out = mc.merge_branch_cas("feat/polluter", repo=str(repo),
                                  pre_merge_check=mg.MergeGate(str(repo), run, periodic=None),
                                  batch=hooks_for(repo, ["feat/other"], refused=refused))
        assert not out.ok and "polluted.json" in out.error
        assert len(runs) > 1  # 判紅：有對半重跑
        assert git(repo, "rev-parse", "main") == before
        assert out.kind == mc.KIND_ABORTED and mg.gate_result_label(out.kind) == "中止"


# ---------- 環境錯誤：批次不對半；類別與中止原因隨裁決帶給跟隨者 ----------

class TestEnvErrorBatch:
    def test_env_error_batch_is_not_bisected(self, repo):
        four_branches(repo)
        calls, refused = [], []
        before = git(repo, "rev-parse", "main")

        def check(commit, ref, old, attempt):
            calls.append(commit)
            return mc.CheckResult(False, "[hooks] 環境錯誤", mc.KIND_ENV_ERROR)

        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=check,
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3"], refused=refused))
        assert not out.ok and out.kind == mc.KIND_ENV_ERROR and len(calls) == 1
        assert git(repo, "rev-parse", "main") == before
        assert [b for b, _ in refused] == ["feat/t2", "feat/t3"]

    @pytest.mark.parametrize("kind,cause,label", [
        ("env_error", "other", "環境錯誤"), ("aborted", "state_pollution", "拒絕"),
    ])
    def test_follower_verdict_keeps_kind_and_cause(self, repo, monkeypatch, kind, cause, label):
        written, counted = {}, []
        monkeypatch.setattr(slot_gate, "write_sidecar", lambda d, k, pid, key, data: written.update(data))
        monkeypatch.setattr(mg, "_update_branch_counts", lambda *a: counted.append(a))
        gate = gate_for(repo)
        item = mc.BatchItem("feat/x", "0" * 40, "m", ref={"pid": 1, "key": "k"})
        gate._refuse(item, mc.SuiteVerdict(kind, "r", cause))
        assert written["kind"] == kind and written["cause"] == cause and written["result"] == label
        assert bool(counted) is (kind != "env_error")  # 環境錯誤不更動連續次數
        monkeypatch.setattr(slot_gate, "read_sidecar", lambda *a: dict(written))
        monkeypatch.setattr(slot_gate, "remove_sidecar", lambda *a: None)
        gate._held, gate._own = object(), ("k", "0" * 40)
        out = gate.followed_outcome("feat/x", "main")
        assert out.kind == kind and out.cause == cause


# ---------- 未執行中的沿用不跨批次組合（4.0.0-W1-986） ----------

class TestNotExecutedReuseAcrossCombinations:
    """flutter 套件記為未執行：拆批對半與剔除成員後的組合都與上次驗過的 commit 不同，須實跑。"""

    def run_batch(self, repo, alive=None, red=None):
        for i in (1, 2, 3, 4):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        state = repo / mg.PERIODIC_STATE_FILE
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"not_executed": {"flutter": {"head": "h", "at": "x"}}}))
        runs, checked = [], []

        def run(argv, cwd):
            if "pub" in argv:
                art = Path(cwd) / ".dart_tool" / "package_config.json"
                art.parent.mkdir(exist_ok=True)
                art.write_text("{}")
                return 0, ""
            runs.append(git(Path(cwd), "rev-parse", "HEAD"))
            broken = red is not None and (Path(cwd) / red).read_text() != "base\n"
            return (1, "1 failed") if broken else (0, "1 passed")

        periodic = mg.PeriodicSuite(str(repo), runner=run, slot_idle=lambda: False, launcher=lambda r: None)
        gate = mg.MergeGate(str(repo), run, periodic=periodic)

        def check(commit, ref, old, attempt):
            checked.append(commit)
            return gate(commit, ref, old, attempt)

        dropped, refused = [], []
        out = mc.merge_branch_cas(
            "feat/t1", repo=str(repo), pre_merge_check=check, exempt_paths=mg.is_reuse_exempt,
            batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"], alive=alive,
                            dropped=dropped, refused=refused))
        assert out.ok, out.error
        return runs, checked, dropped, refused

    def test_bisected_batch_runs_every_combination(self, repo):
        runs, checked, _dropped, refused = self.run_batch(repo, red="lib/f3.txt")
        assert [b for b, _ in refused] == ["feat/t3"]
        assert len(checked) == 4 and runs == checked

    def test_removed_member_reruns_the_new_combination(self, repo):
        seen = {"n": 0}

        def alive(item):
            if item.branch != "feat/t2":
                return True
            seen["n"] += 1
            return seen["n"] == 1  # 成鏈時在，寫入前已離場

        runs, checked, dropped, _refused = self.run_batch(repo, alive=alive)
        assert dropped == ["feat/t2"]
        assert len(checked) == 2 and runs == checked

    def test_bisect_prefix_retried_after_ticket_commit_is_reused(self, repo, capsys):
        """鏈尾紅、前綴綠、寫入被票務提交搶先、跟隨者離場：重試的組合與已綠前綴相同，沿用。"""
        for i in (1, 2):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        runs, checked = [], []

        def run(argv, cwd):
            if "pub" in argv:
                art = Path(cwd) / ".dart_tool" / "package_config.json"
                art.parent.mkdir(exist_ok=True)
                art.write_text("{}")
                return 0, ""
            runs.append(git(Path(cwd), "rev-parse", "HEAD"))
            return (1, "1 failed") if len(runs) == 1 else (0, "1 passed")

        periodic = mg.PeriodicSuite(str(repo), runner=run, slot_idle=lambda: False, launcher=lambda r: None)
        gate = mg.MergeGate(str(repo), run, periodic=periodic)

        def check(commit, ref, old, attempt):
            result = gate(commit, ref, old, attempt)
            checked.append(commit)
            if len(checked) == 2:
                state = repo / mg.PERIODIC_STATE_FILE
                state.parent.mkdir(parents=True, exist_ok=True)
                state.write_text(json.dumps({"not_executed": {"flutter": {"head": "h", "at": "x"}}}))
                commit_file(repo, "docs/work-logs/v1/tickets/1.0.0-W1-001.md", "x\n", "ticket")
            return result

        out = mc.merge_branch_cas(
            "feat/t1", repo=str(repo), pre_merge_check=check, exempt_paths=mg.is_reuse_exempt,
            batch=hooks_for(repo, ["feat/t2"], alive=lambda _i: len(checked) < 2))
        assert out.ok, out.error
        assert len(checked) == 3 and runs == checked[:2]
        assert f"沿用 {checked[1][:12]} 的驗證結果（全套件；套件未執行中" in capsys.readouterr().out


# ---------- 整鏈綠燈的沿用要求成員與順序相同（4.0.0-W1-986） ----------

class TestChainGreenReuseRequiresSameMembers:
    """整鏈綠燈後寫入被票務提交搶先；重試時成員離場，剩下的組合沒測過，須重新檢查。"""

    def run_batch(self, repo, leaves=None, red_without_t2=False):
        """leaves：None 成員不變；"dead" 重試前 t2 程序消失；"seize" 重試時搶不到 t2 的認領。"""
        for i in (1, 2, 3):
            make_branch(repo, f"feat/t{i}", [f"lib/f{i}.txt"])
        checked, seizes = [], []

        def check(commit, ref, old, attempt):
            checked.append(commit)
            if len(checked) == 1:
                commit_file(repo, "docs/work-logs/v1/tickets/1.0.0-W1-001.md", "x\n", "ticket")
            files = git(repo, "ls-tree", "-r", "--name-only", commit, "lib")
            content = {f: git(repo, "show", f"{commit}:{f}") for f in files.splitlines()}
            if red_without_t2 and content["lib/f2.txt"] == "base" and content["lib/f3.txt"] != "base":
                return mc.CheckResult(False, "[flutter] 紅燈")
            return mc.CheckResult(True)

        def seize(item):
            if item.branch != "feat/t2":
                return True
            seizes.append(1)
            return not (leaves == "seize" and len(seizes) >= 2)

        hooks = hooks_for(repo, ["feat/t2", "feat/t3"], refused=[], dropped=[],
                          alive=lambda i: not (leaves == "dead" and checked and i.branch == "feat/t2"
                                               and len(seizes) >= 1))
        hooks.seize = seize
        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=check,
                                  exempt_paths=mg.is_reuse_exempt, batch=hooks)
        assert out.ok, out.error
        return checked

    @staticmethod
    def lib_tree(repo, rev):
        return git(repo, "rev-parse", f"{rev}:lib")

    @pytest.mark.parametrize("leaves", ["dead", "seize"])
    def test_departure_rechecks_the_remaining_combination(self, repo, leaves):
        checked = self.run_batch(repo, leaves=leaves)
        assert len(checked) == 2
        assert self.lib_tree(repo, "main") == self.lib_tree(repo, checked[1])
        assert git(repo, "show", "main:lib/f2.txt") == "base"

    @pytest.mark.parametrize("leaves", ["dead", "seize"])
    def test_red_remaining_combination_is_not_written(self, repo, leaves):
        self.run_batch(repo, leaves=leaves, red_without_t2=True)
        assert git(repo, "show", "main:lib/f3.txt") == "base"
        assert git(repo, "show", "main:lib/f1.txt") == "feat/t1"

    def test_unchanged_members_still_reuse(self, repo):
        checked = self.run_batch(repo)
        assert len(checked) == 1
        assert self.lib_tree(repo, "main") == self.lib_tree(repo, checked[0])


class TestLeaderGone:
    """帶隊行程結束後，隊員的認領與裁決如何處理。"""

    @staticmethod
    def dead_pid():
        proc = subprocess.Popen(["true"])
        proc.wait()
        return proc.pid

    def collect(self, repo, slots, sleepers, leader_pid, verdict=None):
        make_branch(repo, "feat/lead", ["lib/f1.txt"])
        make_branch(repo, "feat/m", ["lib/f2.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/lead", "main"):
            pid, sha = sleeper(sleepers), sha_of(repo, "feat/m")
            add_waiter(slots, 900, pid, "feat/m", sha, repo)
            key = gate._content_key("feat/m", sha)
            slot_gate.write_sidecar(str(slots), "claim", pid, key, {"batch": "b-old", "leader_pid": leader_pid})
            if verdict:
                slot_gate.write_sidecar(str(slots), "verdict", pid, key, {"batch": "b-old", "kind": verdict})
            items = gate.collect_batch("feat/lead", "main")
            return [i.branch for i in items], slot_gate.read_sidecar(str(slots), "claim", pid, key)

    def test_claim_of_dead_leader_is_taken_over(self, repo, sleepers, tmp_path):
        import os
        got, claim = self.collect(repo, tmp_path / "slots", sleepers, self.dead_pid())
        assert got == ["feat/m"] and claim["leader_pid"] == os.getpid()
        assert "重新併入" in (repo / ".claude/logs/worktree-merge.log").read_text()

    def test_claim_of_live_leader_is_skipped(self, repo, sleepers, tmp_path):
        got, claim = self.collect(repo, tmp_path / "slots", sleepers, sleeper(sleepers))
        assert got == [] and claim["batch"] == "b-old"

    @pytest.mark.parametrize("kind", [mc.KIND_RED, mc.KIND_UNDETERMINED])
    def test_member_with_unread_verdict_is_not_taken_over(self, repo, sleepers, tmp_path, kind):
        got, claim = self.collect(repo, tmp_path / "slots", sleepers, self.dead_pid(), verdict=kind)
        assert got == [] and claim["batch"] == "b-old"

    @pytest.mark.parametrize("sidecar", ["claim", "committing"])
    @pytest.mark.parametrize("landed", [False, True])
    def test_member_merges_exactly_once_after_leader_died(self, repo, tmp_path, sidecar, landed):
        import os
        slots = tmp_path / "slots"
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/f", "main"):
            gate.queue_extra("feat/f", "main", None)
            slot_gate.write_sidecar(str(slots), sidecar, os.getpid(), gate._own[0],
                                    {"batch": "b-old", "leader_pid": self.dead_pid()})
            if landed:
                git(repo, "merge", "--no-ff", "-m", "Merge feat/f", "feat/f")
            out = mc.merge_branch_cas("feat/f", repo=str(repo), batch=gate.batch_hooks("feat/f", "main"))
        assert out.ok, out.error
        assert out.via == ("批次 b-old" if landed else "")
        assert len(merge_subjects(repo)) == 1
        assert list(slots.glob("claim-*")) + list(slots.glob("committing-*")) == []

    def test_verdict_clears_committing(self, repo, tmp_path):
        import os
        slots = tmp_path / "slots"
        make_branch(repo, "feat/f", ["lib/f1.txt"])
        gate = gate_for(repo)
        with gate.hold("feat/f", "main"):
            gate.queue_extra("feat/f", "main", None)
            for kind in ("verdict", "committing"):
                slot_gate.write_sidecar(str(slots), kind, os.getpid(), gate._own[0], {"batch": "b1", "reason": "紅燈"})
            assert not gate.followed_outcome("feat/f", "main").ok
        assert list(slots.glob("committing-*")) == []


class TestClaimsWithdrawnBeforeRelease:
    """中止時先釋放名額、之後才退出：沒有結果的認領須在釋放前撤除。"""

    def interrupted(self, repo, sleepers, slots, prepare=lambda gate, items: None):
        for name, path in (("feat/lead", "lib/f1.txt"), ("feat/a", "lib/f2.txt"), ("feat/b", "lib/f3.txt")):
            make_branch(repo, name, [path])
        gate, seen = gate_for(repo), {}
        gate.on_event = lambda name: seen.setdefault(name, sorted(p.name.split("-")[0] for p in slots.glob("*-*-*.json")
                                                                 if not p.name.startswith("queue")))
        with pytest.raises(KeyboardInterrupt):
            with gate.hold("feat/lead", "main"):
                for n, name in enumerate(("feat/a", "feat/b")):
                    add_waiter(slots, 900 + n, sleeper(sleepers), name, sha_of(repo, name), repo)
                items = gate.collect_batch("feat/lead", "main")
                assert len(items) == 2
                prepare(gate, items)
                raise KeyboardInterrupt("收到 SIGTERM")
        return items, seen["slot_released"]

    def test_unsettled_claims_are_gone_when_slot_is_released(self, repo, sleepers, tmp_path):
        assert self.interrupted(repo, sleepers, tmp_path / "slots")[1] == []

    def test_landed_member_keeps_claim(self, repo, sleepers, tmp_path):
        slots = tmp_path / "slots"
        items, left = self.interrupted(
            repo, sleepers, slots, lambda gate, items: git(repo, "merge", "--no-ff", "-m", "Merge feat/a", "feat/a"))
        assert left == ["claim"]
        assert slot_gate.read_sidecar(str(slots), "claim", items[0].ref["pid"], items[0].ref["key"])["batch"]

    def test_verdict_and_committing_are_left_alone(self, repo, sleepers, tmp_path):
        def prepare(gate, items):
            gate._refuse(items[0], mc.SuiteVerdict(mc.KIND_RED, "紅燈"))
            assert gate._seize(items[1])

        assert self.interrupted(repo, sleepers, tmp_path / "slots", prepare)[1] == ["claim", "committing", "verdict"]


class TestSyncRightAfterEachWrite:
    """拆批後先寫入的段立即同步，不等整批結束。"""

    def run_batch(self, repo, files=("lib/f1.txt", "lib/f2.txt", "lib/f3.txt", "lib/f4.txt"), before=None, during=None):
        """四票批次，第四票紅燈而拆批；回傳 (結果, 前段寫入後每次續測當下的 git status)。"""
        for i, path in enumerate(files, 1):
            make_branch(repo, f"feat/t{i}", [path])
        if before:
            before()
        base, seen = git(repo, "rev-parse", "main"), []

        def check(commit, ref, old, attempt):
            if git(repo, "rev-parse", "main") != base:
                seen.append(git(repo, "status", "--porcelain", "-uno"))
                if during:
                    during(len(seen))
            shown = subprocess.run(["git", "show", f"{commit}:{files[3]}"], capture_output=True, text=True).stdout
            return mc.CheckResult("feat/t4" not in shown, "紅燈 t4")

        out = mc.merge_branch_cas("feat/t1", repo=str(repo), pre_merge_check=check,
                                  batch=hooks_for(repo, ["feat/t2", "feat/t3", "feat/t4"]))
        return out, seen

    def test_shared_checkout_is_clean_while_the_rest_is_checked(self, repo):
        out, seen = self.run_batch(repo)
        assert out.ok and seen[0] == ""
        assert out.synced == ["lib/f1.txt", "lib/f2.txt", "lib/f3.txt"] and out.mismatched == []

    @pytest.mark.parametrize("staged", [False, True])
    def test_edit_by_others_is_kept(self, repo, staged):
        def edit():
            (repo / "lib/f2.txt").write_text("mine\n")
            if staged:
                git(repo, "add", "lib/f2.txt")

        out, _ = self.run_batch(repo, before=edit)
        assert (repo / "lib/f2.txt").read_text() == "mine\n" and out.skipped == ["lib/f2.txt"]
        assert git(repo, "show", ":lib/f2.txt") == ("mine" if staged else "base")

    @pytest.mark.parametrize("path", mc.GATE_RUNTIME_PATHS)
    def test_segment_with_gate_runtime_is_synced_at_the_end(self, repo, path):
        path += "x.py" if path.endswith("/") else ""
        commit_file(repo, path, "base\n", "runtime")
        out, seen = self.run_batch(repo, files=(path, "lib/f2.txt", "lib/f3.txt", "lib/f4.txt"))
        assert all(path in status for status in seen) and seen
        assert out.synced == sorted([path, "lib/f2.txt", "lib/f3.txt"], key=[path, "lib/f2.txt", "lib/f3.txt"].index)
        assert git(repo, "status", "--porcelain", "-uno") == ""

    def test_lib_tests_do_not_defer(self, repo):
        commit_file(repo, ".claude/lib/tests/test_x.py", "base\n", "lib tests")
        out, seen = self.run_batch(
            repo, files=(".claude/lib/tests/test_x.py", "lib/f2.txt", "lib/f3.txt", "lib/f4.txt"))
        assert out.ok and seen[0] == ""

    def test_change_list_timeout_defers_and_keeps_the_result(self, repo, monkeypatch):
        """寫入後查改動清單逾時：合併照樣回報成功，延到整批結束才同步。"""
        real, base = mc._git_raw, []

        def flaky(args, cwd, input_bytes=None):
            if base and args[:3] == ["diff-tree", "-r", "--name-only"] and git(repo, "rev-parse", "main") != base[0]:
                raise subprocess.TimeoutExpired("git", 60)
            return real(args, cwd, input_bytes)

        monkeypatch.setattr(mc, "_git_raw", flaky)
        out, seen = self.run_batch(repo, before=lambda: base.append(git(repo, "rev-parse", "main")))
        assert out.ok and len(merge_subjects(repo)) == 3 and seen[0] != ""
        assert git(repo, "status", "--porcelain", "-uno") == ""

    def test_interrupt_while_syncing_is_completed_before_leaving(self, repo, monkeypatch):
        real, lock = mc._git_raw, repo / ".git" / "index.lock"

        def locked(args, cwd, input_bytes=None):
            proc = real(args, cwd, input_bytes)
            if args[0] == "update-ref":
                lock.write_text("")
            return proc

        def interrupt(_seconds):
            lock.unlink()
            raise KeyboardInterrupt("收到 SIGTERM")

        monkeypatch.setattr(mc, "_git_raw", locked)
        monkeypatch.setattr(mc, "_sleep", interrupt)
        with pytest.raises(KeyboardInterrupt):
            self.run_batch(repo)
        assert len(merge_subjects(repo)) == 2 and git(repo, "status", "--porcelain", "-uno") == ""

    def test_deferred_segment_is_synced_when_interrupted(self, repo):
        commit_file(repo, ".claude/lib/x.py", "base\n", "runtime")

        def interrupt(_count):
            raise KeyboardInterrupt("收到 SIGTERM")

        with pytest.raises(KeyboardInterrupt):
            self.run_batch(repo, files=(".claude/lib/x.py", "lib/f2.txt", "lib/f3.txt", "lib/f4.txt"), during=interrupt)
        assert git(repo, "status", "--porcelain", "-uno") == ""

    @pytest.mark.parametrize("staged", [False, True])
    def test_later_edit_is_not_reported_as_mismatch(self, repo, staged, capsys):
        def edit(count):
            if count == 1:
                (repo / "lib/f1.txt").write_text("next work\n")
                if staged:
                    git(repo, "add", "lib/f1.txt")

        out, _ = self.run_batch(repo, during=edit)
        wm._print_merge_outcome(out, "T")
        assert "三平面核對不一致：0 檔" in capsys.readouterr().out
        assert (repo / "lib/f1.txt").read_text() == "next work\n"

    def test_sync_exception_does_not_stop_the_batch(self, repo, monkeypatch):
        real, calls = mc._sync_shared_checkout, []

        def flaky(*args):
            calls.append(args)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired("git", 60)
            return real(*args)

        monkeypatch.setattr(mc, "_sync_shared_checkout", flaky)
        out, _ = self.run_batch(repo)
        assert out.ok and len(merge_subjects(repo)) == 3 and len(calls) >= 2
