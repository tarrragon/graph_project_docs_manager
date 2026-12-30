"""`ticket create` 發新格式根票號 `<標籤>-<流水號>` 的 CLI 端到端測試。

一律在暫存 git repo 以子行程執行 ticket CLI；標籤取暫存 repo 的 `ticket.idTag`。
"""

import pytest

from tests.test_id_format_end_to_end import NEXT_VERSION, VERSION, Repo

TAG = "K7M"


def _new(seq: int) -> str:
    # 由片段組裝，避免原始碼出現完整的新格式票號
    return "-".join([TAG, f"{seq:04d}"])


def _old(seq: str) -> str:
    return "-".join([VERSION, "W1", seq])


@pytest.fixture
def repo(tmp_path) -> Repo:
    repo = Repo(tmp_path)
    repo.git("config", "--local", "ticket.idTag", TAG)
    return repo


def _create(repo: Repo, *args: str):
    return repo.ticket(
        "create", "--action", "實作", "--target", "票號", "--who", "thyme-python-developer",
        "--what", "w", "--why", "y", "--when", "n", "--where-files", "docs/a.md",
        "--where-layer", "Application", "--how-type", "Implementation",
        "--how-strategy", "s", "--type", "IMP", "--priority", "P2", "--no-topic",
        "--allow-duplicate", "--acceptance", "a", "--decision-tree-entry", "e",
        "--decision-tree-decision", "d", "--decision-tree-rationale", "r", *args,
    )


def _ticket_files(repo: Repo) -> list:
    return sorted((repo.root / "docs" / "work-logs").rglob("*.md"))


def _assert_created(result) -> None:
    assert result.returncode == 0, result.stdout + result.stderr


def test_root_sequence_continues_across_versions(repo):
    _assert_created(_create(repo, "--version", VERSION, "--wave", "1"))
    _assert_created(_create(repo, "--version", NEXT_VERSION, "--wave", "2"))

    assert _ticket_files(repo) == [repo.path(_new(1)), repo.path(_new(2), NEXT_VERSION)]
    assert repo.field(_new(1), "version") == VERSION
    assert repo.field(_new(2), "version", NEXT_VERSION) == NEXT_VERSION
    assert repo.field(_new(2), "wave", NEXT_VERSION) == 2


@pytest.mark.parametrize("parent", [_new(7), _old("007")], ids=["new", "legacy"])
def test_child_keeps_parent_format(repo, parent):
    repo.put(parent)
    _assert_created(_create(repo, "--version", VERSION, "--parent", parent))
    assert repo.path(f"{parent}.1").exists()


@pytest.mark.parametrize("holder", ["other_version", "previous_ids"])
def test_explicit_seq_in_use_is_rejected(repo, holder):
    if holder == "other_version":
        _assert_created(_create(repo, "--version", VERSION, "--wave", "1", "--seq", "42"))
    else:
        repo.put(_new(1))
        path = repo.path(_new(1))
        path.write_text(
            path.read_text(encoding="utf-8").replace(
                "---\n", f"---\nprevious_ids:\n- {_new(42)}\n", 1
            ),
            encoding="utf-8",
        )
    before = _ticket_files(repo)

    result = _create(repo, "--version", NEXT_VERSION, "--wave", "1", "--seq", "42")

    assert result.returncode == 1
    assert "TICKET_ID_ALREADY_EXISTS" in result.stdout
    assert _ticket_files(repo) == before


def test_backlog_without_active_version(repo):
    (repo.root / "docs" / "todolist.yaml").write_text(
        f"versions:\n- version: {VERSION}\n  status: completed\n", encoding="utf-8"
    )
    repo.commit()

    _assert_created(_create(repo, "--version", "backlog", "--wave", "1"))

    backlog = repo.root / "docs" / "work-logs" / "backlog" / "tickets"
    assert [p.name for p in backlog.glob("*.md")] == [f"{_new(1)}.md"]


def test_dry_run_previews_real_id_and_writes_tag(repo):
    repo.git("config", "--local", "--unset", "ticket.idTag")

    result = _create(repo, "--version", VERSION, "--wave", "1", "--dry-run")

    _assert_created(result)
    tag = repo.git("config", "--local", "--get", "ticket.idTag").strip()
    assert "-".join([tag, "0001"]) in result.stdout
    assert _ticket_files(repo) == []


def test_non_git_root_ticket_is_rejected_but_child_is_not(tmp_path):
    repo = Repo(tmp_path)
    parent = _old("007")
    repo.put(parent)
    (repo.root / ".git").rename(tmp_path / "moved-git")
    repo.env["GIT_CEILING_DIRECTORIES"] = str(tmp_path)

    root = _create(repo, "--version", VERSION, "--wave", "1")

    assert root.returncode == 1
    assert "TICKET_TAG_UNAVAILABLE" in root.stdout
    assert _ticket_files(repo) == [repo.path(parent)]

    _assert_created(_create(repo, "--version", VERSION, "--parent", parent))
    assert repo.path(f"{parent}.1").exists()
