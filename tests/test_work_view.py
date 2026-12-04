"""My work tab: folding memory, opening when something is due soon, ignoring, to-dos under jobs."""

import os
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from heylisten.config import ClickUpConfig, Config
from heylisten.core.clickup import Job, JobCatalog
from heylisten.core.work import Project, Work, WorkBoard, WorkItem, WorkState, urgent
from heylisten.core.wrapup import Todo, TodoList


def test_fold_memory_and_urgent_override(tmp_path):
    s = WorkState(tmp_path / "ui.json")
    assert s.should_open("j:1", urgent=False) is False          # folded by default
    assert s.should_open("j:1", urgent=True) is True            # never looked at, due soon: open it
    s.set_folded("j:1", True)                                    # you folded it just now
    assert s.should_open("j:1", urgent=True) is False           # respected for a day
    s.seen["j:1"] = (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")
    assert s.should_open("j:1", urgent=True) is True            # not looked at lately: open again
    s.set_folded("j:2", False)
    assert WorkState(tmp_path / "ui.json").should_open("j:2", urgent=False)   # remembered
    s.ignore("t1")
    assert "t1" in WorkState(tmp_path / "ui.json").ignored
    today = date.today()
    assert urgent((today + timedelta(days=2)).isoformat(), today) and not urgent((today + timedelta(days=3)).isoformat(), today)


def test_tree_client_job_task_and_todos(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from heylisten.ui.work_view import WorkView

    app = QApplication.instance() or QApplication([])   # noqa: F841
    today = date.today()
    cat = JobCatalog(ClickUpConfig(), tmp_path)
    cat.jobs = [Job("1001", "ACM101", "Lobby Video Wall", "Acme Medical", url="u1"),
                Job("1002", "ACM102", "Pump Explainer", "Acme Medical", url="u2")]
    todos = TodoList(tmp_path / "todos.json")
    todos.add_many([Todo(0, "Check the bevel", "Me", True, job="ACM102 - Pump Explainer", job_id="1002",
                         due=(today + timedelta(days=5)).isoformat())])
    work = SimpleNamespace(board=WorkBoard(
        assigned=[WorkItem("a1", "Lighting", due=(today + timedelta(days=1)).isoformat(), list_id="1001", mine=True)],
        projects=[Project("ACM101", "ACM101 - Lobby Video Wall", "Acme Medical", "u1", ["Lead"], list_id="1001",
                          next=[WorkItem("s1", "Look Dev", due=(today - timedelta(days=4)).isoformat(), list_id="1001"),
                                WorkItem("a1", "Lighting", due=(today + timedelta(days=1)).isoformat(), list_id="1001")])],
        leads=[WorkItem("l1", "RF Wire Animation", status="waiting")], synced="2026-12-04T14:00:00"))
    cfg = Config(data_dir=str(tmp_path))
    tray = SimpleNamespace(config=cfg, catalog=cat, todos=todos, work=work, todos_changed=lambda: None,
                           sync_jobs=lambda force=False: None)
    v = WorkView(tray)
    late = v.refresh()
    assert late == 1
    client = v.tree.topLevelItem(0)
    assert client.text(0) == "Acme Medical" and client.isExpanded()
    jobs = [client.child(i).text(0) for i in range(client.childCount())]
    assert jobs == ["ACM101 - Lobby Video Wall", "ACM102 - Pump Explainer"]
    acm101 = client.child(0)
    assert acm101.isExpanded()                                  # something due soon: opened
    assert [acm101.child(i).text(0).split("   ")[0] for i in range(acm101.childCount())] == ["Look Dev", "Lighting"]
    acm102 = client.child(1)
    mytodos = acm102.child(0)
    assert mytodos.text(0) == "My to-dos (1)" and not mytodos.isExpanded()      # folded
    assert v.tree.topLevelItem(1).text(0) == "Sales leads (1)"
    # Ignore the late one: no longer late.
    v.state.ignore("s1")
    assert v.refresh() == 0
    # Drag the to-do onto ACM101's job row = make it a ClickUp task there (asks first);
    # onto another job's My to-dos = re-file it here.
    acm101 = v.tree.topLevelItem(0).child(0)                   # the tree was rebuilt
    assert v.drop_target(acm101) == ("clickup", "1001")
    v.dropped([1], v.tree.topLevelItem(0).child(1).child(0))   # its own My to-dos: stays
    assert todos.get(1).job_id == "1002"
