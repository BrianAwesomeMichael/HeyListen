"""My work: Client ▸ Job ▸ tasks from ClickUp (jobs you lead, tasks assigned to you), with
your own to-dos folded under each job, and your sales leads.

- Folding is remembered. A folded job opens again when something in it is due within
  3 days and you haven't looked at it in the last day.
- ✕ ignores a task here (late on paper, but not really). ClickUp isn't changed.
- Drag one of your to-dos onto another job's "My to-dos" to re-file it, or onto a job
  itself to make it a real task in that job's ClickUp list.
"""

from __future__ import annotations

import threading
from datetime import date

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from ..core.clickup import code_in, working_days_after
from ..core.work import WorkState, due_in, urgent
from . import theme

TODO_COLOR = "#C4A7F5"     # your own to-dos: violet, apart from the ClickUp tasks
MINE_COLOR = theme.ACCENT_TEXT
KIND = Qt.UserRole
KEY = Qt.UserRole + 1


def due_color(due: str, today: date) -> str:
    if not due:
        return theme.TEXT_MUTED
    n = (date.fromisoformat(due) - today).days
    return theme.ERROR if n < 0 else theme.TERM if n < 3 else theme.TEXT_MUTED


class _Done(QObject):
    done = Signal(str)


class WorkTree(QTreeWidget):
    def __init__(self, view: "WorkView"):
        super().__init__()
        self.view = view
        self.setHeaderHidden(True)
        self.setColumnCount(3)
        self.setRootIsDecorated(True)
        self.setIndentation(18)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setUniformRowHeights(False)
        self.setStyleSheet(
            f"QTreeWidget{{background:transparent;border:0;color:{theme.TEXT_BODY};font-size:13px;}}"
            f"QTreeWidget::item{{padding:4px 2px;}}"
            f"QTreeWidget::item:selected{{background:{theme.PILL};color:{theme.TEXT};}}"
            f"QTreeWidget::item:hover{{background:{theme.SURFACE};}}")

    def dragEnterEvent(self, e):
        if e.source() is self:
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        target = self.itemAt(e.position().toPoint())
        if target is not None and self.view.drop_target(target) is not None:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        target = self.itemAt(e.position().toPoint())
        todos = [int(i.data(0, KEY)) for i in self.selectedItems() if i.data(0, KIND) == "todo"]
        e.ignore()                     # the tree is rebuilt from the data; don't let Qt move rows
        if target is not None and todos:
            QTimer.singleShot(0, lambda: self.view.dropped(todos, target))


class WorkView(QWidget):
    """The My work tab."""

    def __init__(self, tray):
        super().__init__(objectName="Clear")
        self.tray = tray
        self.state = WorkState(tray.config.data_path / "work_ui.json")
        self.show_ignored = False
        self.jobs: dict[str, dict] = {}      # job key -> {"client", "name", "url", "list_id"}
        self._done = _Done()
        self._done.done.connect(self._moved)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.tree = WorkTree(self)
        self.tree.itemExpanded.connect(lambda i: self._folded(i, False))
        self.tree.itemCollapsed.connect(lambda i: self._folded(i, True))
        self.tree.itemDoubleClicked.connect(self._open)
        self.tree.itemChanged.connect(self._changed)
        lay.addWidget(self.tree, 1)
        foot = QHBoxLayout()
        self.status = QLabel("", objectName="Subtitle", wordWrap=True)
        foot.addWidget(self.status, 1)
        self.ignored_box = QCheckBox("Show ignored")
        self.ignored_box.toggled.connect(self._toggle_ignored)
        foot.addWidget(self.ignored_box)
        refresh = QPushButton("Refresh", objectName="SmallButton")
        refresh.clicked.connect(lambda: tray.sync_jobs(force=True))
        foot.addWidget(refresh)
        lay.addLayout(foot)
        self._building = False

    # ---- building the tree -----------------------------------------------------------------
    def refresh(self) -> int:
        """Rebuild. Returns how many visible ClickUp tasks are late."""
        tray = self.tray
        board = tray.work.board
        today = date.today()
        cat = tray.catalog
        by_list = {j.id: j for j in cat.jobs}
        ign = self.state.ignored
        hidden = lambda t: t.id in ign and not self.show_ignored    # noqa: E731

        # job key -> tasks; key is the ClickUp list id (or "nojob" / a list name for other lists)
        jobs: dict[str, dict] = {}

        def job(key: str, name: str, client: str, url: str = "", roles=(), health: str = "") -> dict:
            j = jobs.setdefault(key, {"name": name, "client": client or "Other", "url": url, "list_id": key,
                                      "roles": list(roles), "health": health, "tasks": {}, "todos": []})
            return j

        for p in board.projects:
            j = job(p.list_id or p.code, p.name, p.client, p.url, p.roles, p.health)
            for s in p.next:
                j["tasks"][s.id] = s
        for a in board.assigned:
            known = by_list.get(a.list_id)
            j = jobs.get(a.list_id) or job(a.list_id or a.job, known.name if known else a.job,
                                          known.client if known else "Other", known.url if known else "")
            j["tasks"][a.id] = a if a.id not in j["tasks"] else j["tasks"][a.id]
            j["tasks"][a.id].mine = True
        for t in tray.todos.open_mine():
            k = t.job_id or (cat.find(t.job).id if t.job and cat.find(t.job) else "")
            known = by_list.get(k)
            if k:
                j = jobs.get(k) or job(k, known.name if known else t.job, known.client if known else t.client,
                                       known.url if known else "")
            else:
                j = jobs.get("nojob") or job("nojob", "No job", "Other")
            j["todos"].append(t)
        self.jobs = jobs

        clients: dict[str, list[str]] = {}
        for k, j in jobs.items():
            clients.setdefault(j["client"], []).append(k)

        def soonest(j) -> str:
            dues = [s.due for s in j["tasks"].values() if s.due and not hidden(s)] + [t.due for t in j["todos"] if t.due]
            return min(dues) if dues else "9999"

        self._building = True
        self.tree.blockSignals(True)
        self.tree.clear()
        late_total = 0
        bold = QFont()
        bold.setBold(True)
        for client in sorted(clients, key=lambda c: (c == "Other", min(soonest(jobs[k]) for k in clients[c]), c)):
            keys = sorted(clients[client], key=lambda k: (soonest(jobs[k]), jobs[k]["name"]))
            citem = QTreeWidgetItem([client, "", ""])
            citem.setFont(0, bold)
            citem.setData(0, KIND, "client")
            citem.setData(0, KEY, f"c:{client}")
            citem.setFlags(Qt.ItemIsEnabled)
            self.tree.addTopLevelItem(citem)
            client_open = not self.state.is_folded(f"c:{client}", default=False)
            for k in keys:
                j = jobs[k]
                tasks = sorted((s for s in j["tasks"].values() if not hidden(s)), key=lambda s: (s.due or "9999", s.name))
                late = sum(1 for s in tasks if s.due and s.due < today.isoformat() and s.id not in ign)
                late_total += late
                hot = any(urgent(s.due, today) for s in tasks if s.id not in ign) or \
                    any(urgent(t.due, today) for t in j["todos"])
                tags = " · ".join(x for x in ("/".join(j["roles"]), j["health"], f"{late} late" if late else "") if x)
                jitem = QTreeWidgetItem(citem, [j["name"], tags, ""])
                jitem.setFont(0, bold)
                jitem.setData(0, KIND, "job")
                jitem.setData(0, KEY, k)
                jitem.setFlags(Qt.ItemIsEnabled | Qt.ItemIsDropEnabled | Qt.ItemIsSelectable)
                jitem.setToolTip(0, "Double-click to open in ClickUp · drop one of your to-dos here to make it a "
                                    "task in this job")
                if late:
                    jitem.setForeground(1, QBrush(QColor(theme.ERROR)))
                for s in tasks:
                    name = s.name + (f"   ({s.who})" if s.who else "") + (f"   · {s.status}" if s.status else "")
                    sitem = QTreeWidgetItem(jitem, [name, due_in(s.due, today) if s.due else "", ""])
                    sitem.setData(0, KIND, "task")
                    sitem.setData(0, KEY, s.url)
                    sitem.setFlags(Qt.ItemIsEnabled | Qt.ItemIsDropEnabled | Qt.ItemIsSelectable)
                    sitem.setForeground(1, QBrush(QColor(due_color(s.due, today) if s.id not in ign else theme.TEXT_MUTED)))
                    if s.mine:
                        sitem.setForeground(0, QBrush(QColor(MINE_COLOR)))
                        sitem.setToolTip(0, "Assigned to you · double-click to open in ClickUp")
                    else:
                        sitem.setToolTip(0, "Double-click to open in ClickUp")
                    self._ignore_button(sitem, s.id, s.id in ign)
                if j["todos"]:
                    titem = QTreeWidgetItem(jitem, [f"My to-dos ({len(j['todos'])})", "", ""])
                    titem.setData(0, KIND, "todos")
                    titem.setData(0, KEY, k)
                    titem.setForeground(0, QBrush(QColor(TODO_COLOR)))
                    titem.setFlags(Qt.ItemIsEnabled | Qt.ItemIsDropEnabled)
                    titem.setToolTip(0, "Your own to-dos for this job. Tick when done; drag one to another job")
                    for t in sorted(j["todos"], key=lambda t: (t.due or "9999", t.id)):
                        it = QTreeWidgetItem(titem, [t.text, due_in(t.due, today) if t.due else "", ""])
                        it.setData(0, KIND, "todo")
                        it.setData(0, KEY, t.id)
                        it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable | Qt.ItemIsDragEnabled)
                        it.setCheckState(0, Qt.Unchecked)
                        it.setForeground(0, QBrush(QColor(TODO_COLOR)))
                        it.setForeground(1, QBrush(QColor(due_color(t.due, today))))
                        it.setToolTip(0, "Your to-do" + (f" from {t.meeting}" if t.meeting else "") +
                                      ". Drag onto a job to make it a ClickUp task there, or onto another job's "
                                      "My to-dos to move it.")
                    titem.setExpanded(not self.state.is_folded(f"t:{k}", default=True)
                                      or any(urgent(t.due, today) for t in j["todos"]) and
                                      not self.state.recently_seen(f"t:{k}"))
                jkey = f"j:{k}"
                open_job = self.state.should_open(jkey, hot)
                if open_job and self.state.is_folded(jkey):
                    self.state.set_folded(jkey, False)        # opened for you: something's due soon
                jitem.setExpanded(open_job)
                if open_job:
                    client_open = True
            citem.setExpanded(client_open)

        if board.leads:
            litem = QTreeWidgetItem([f"Sales leads ({len(board.leads)})", "", ""])
            litem.setFont(0, bold)
            litem.setData(0, KIND, "leads")
            litem.setData(0, KEY, "leads")
            litem.setFlags(Qt.ItemIsEnabled)
            self.tree.addTopLevelItem(litem)
            for s in board.leads:
                if hidden(s):
                    continue
                li = QTreeWidgetItem(litem, [s.name + (f"   · {s.status}" if s.status else ""),
                                             due_in(s.due, today) if s.due else "", ""])
                li.setData(0, KIND, "task")
                li.setData(0, KEY, s.url)
                li.setForeground(1, QBrush(QColor(due_color(s.due, today))))
                li.setToolTip(0, "Double-click to open in ClickUp")
                self._ignore_button(li, s.id, s.id in ign)
            litem.setExpanded(not self.state.is_folded("leads", default=False))

        self.tree.blockSignals(False)
        self._building = False
        self.tree.resizeColumnToContents(1)
        self.tree.setColumnWidth(2, 30)
        self.tree.header().setStretchLastSection(False)
        from PySide6.QtWidgets import QHeaderView
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        when = board.synced.replace("T", " ")[:16]
        n_ign = len(ign)
        self.status.setText((f"From ClickUp, {when}" if when else "Not loaded yet")
                            + (f"  ·  {n_ign} ignored" if n_ign else "")
                            + (f"  ·  {board.error}" if board.error else "")
                            + "  ·  double-click to open · drag your to-dos onto a job")
        if not cat.connected:
            self.status.setText("Connect ClickUp in Settings to see your tasks and the projects you lead here.")
        return late_total

    def _ignore_button(self, item: QTreeWidgetItem, task_id: str, ignored: bool) -> None:
        b = QPushButton("↩" if ignored else "✕", objectName="IconButton")
        b.setToolTip("Show it again" if ignored else "Ignore: hide this here (late on paper, but not really). "
                                                     "ClickUp isn't changed.")
        b.clicked.connect(lambda: (self.state.ignore(task_id, not ignored), self.refresh()))
        self.tree.setItemWidget(item, 2, b)

    # ---- folding, opening, ticking ------------------------------------------------------------------
    def _key(self, item: QTreeWidgetItem) -> str:
        kind = item.data(0, KIND)
        k = item.data(0, KEY)
        return {"client": str(k), "job": f"j:{k}", "todos": f"t:{k}", "leads": "leads"}.get(kind, "")

    def _folded(self, item: QTreeWidgetItem, folded: bool) -> None:
        if self._building:
            return
        key = self._key(item)
        if key:
            self.state.set_folded(key, folded)

    def _open(self, item: QTreeWidgetItem, _col: int) -> None:
        kind = item.data(0, KIND)
        url = item.data(0, KEY) if kind == "task" else self.jobs.get(item.data(0, KEY), {}).get("url") \
            if kind == "job" else ""
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _changed(self, item: QTreeWidgetItem, col: int) -> None:
        if self._building or item.data(0, KIND) != "todo" or col != 0:
            return
        if item.checkState(0) == Qt.Checked:
            self.tray.todos.set_done(int(item.data(0, KEY)), True)
            QTimer.singleShot(600, self.tray.todos_changed)

    def _toggle_ignored(self, on: bool) -> None:
        self.show_ignored = on
        self.refresh()

    # ---- drag and drop -------------------------------------------------------------------------------
    def drop_target(self, item: QTreeWidgetItem):
        """("refile", job key) for a job's My to-dos; ("clickup", job key) for the job or its tasks."""
        kind = item.data(0, KIND)
        if kind in ("todos", "todo"):
            parent = item if kind == "todos" else item.parent()
            return "refile", parent.data(0, KEY)
        if kind == "job":
            return "clickup", item.data(0, KEY)
        if kind == "task" and item.parent() is not None and item.parent().data(0, KIND) == "job":
            return "clickup", item.parent().data(0, KEY)
        return None

    def dropped(self, todo_ids: list[int], target: QTreeWidgetItem) -> None:
        where = self.drop_target(target)
        if where is None:
            return
        action, key = where
        j = self.jobs.get(key)
        if j is None:
            return
        tray = self.tray
        found = tray.catalog.find(j["name"]) if key != "nojob" else None
        if action == "refile" or key == "nojob" or not j.get("list_id") or key == "nojob":
            for tid in todo_ids:
                tray.todos.update(tid, job="" if key == "nojob" else j["name"], job_id="" if key == "nojob" else key,
                                  client="" if key == "nojob" else j["client"])
            self.status.setText(f"Moved {len(todo_ids)} to-do{'s' if len(todo_ids) != 1 else ''} to {j['name']}")
            tray.todos_changed()
            return
        todos = [t for t in (tray.todos.get(i) for i in todo_ids) if t is not None]
        names = "\n".join(f"• {t.text}" for t in todos)
        box = QMessageBox(QMessageBox.Question, "Make it a task in the job?",
                          f"Add to {j['name']} in ClickUp as your task (with its due date)?\n\n{names}\n\n"
                          "It comes off your to-do list here" +
                          (", and its copy in your personal list is removed." if any(t.clickup_id for t in todos)
                           else "."), QMessageBox.Cancel, self)
        box.setStyleSheet(theme.STYLESHEET)
        yes = box.addButton("Add to the job", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        self.status.setText("Adding to ClickUp…")
        cat = tray.catalog
        list_id = j["list_id"]
        job_code = found.code if found else code_in(j["name"])

        def work():
            done = 0
            try:
                c = cat.client()
                uid = cat.user.get("id")
                for t in todos:
                    name = t.text if not job_code or t.text.upper().startswith(job_code) else f"{job_code}: {t.text}"
                    due = t.due or working_days_after(date.today(), 1).isoformat()
                    new = c.create_task(list_id, name, f"From the meeting \"{t.meeting}\".\nAdded by HeyListen."
                                        if t.meeting else "Added by HeyListen.", due, [int(uid)] if uid else None)
                    if t.clickup_id:
                        try:
                            c.delete_task(t.clickup_id)       # the personal-list copy
                        except Exception:
                            pass
                    tray.todos.update(t.id, done=True, clickup_id=str(new.get("id", "")),
                                      clickup_url=new.get("url", ""), job=j["name"], job_id=list_id)
                    done += 1
                msg = f"Added {done} to {j['name']} in ClickUp"
            except Exception as exc:
                from ..core.clickup import friendly
                msg = friendly(exc)
            self._done.done.emit(msg)

        threading.Thread(target=work, name="clickup-move", daemon=True).start()

    def _moved(self, msg: str) -> None:
        self.status.setText(msg)
        self.tray.todos_changed()
        self.tray.sync_jobs(force=True)          # the new task shows up under the job
