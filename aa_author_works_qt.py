"""自動翻譯「作者頁」模式的作品清單視窗（起始網址貼 rss.r401.net 作者頁、按開始時跳出）。

列出作者頁第一頁的所有作品，同名的只留一個版本（完結 → 話數多 → 日期新），讓使用者
勾選要翻哪幾部、必要時改選別的站的版本。話數與完結標籤要逐一讀各作品頁才知道，
所以先把作品列出來，再在背景補上並更新預選的版本。解析與挑選規則在
``aa_tool/r401_index.py``，逐部翻譯在 ``aa_auto_translate.run_author_works``。
"""
from __future__ import annotations

import os
import threading

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
    QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from aa_tool import r401_index, url_fetcher

_LOAD_THREADS = 3      # 同時讀幾個作品頁（個人經營的小站，不要開太多）
_COL_TITLE, _COL_VERSION, _COL_FILES, _COL_NOTE = range(4)


def _version_text(v: r401_index.Version) -> str:
    if v.error:
        count = "讀取失敗"
    elif v.count is None:
        count = "…"
    else:
        count = f"{v.count} 話" + ("・完結" if v.complete else "")
    return f"{count}｜{v.site}｜{v.date}"


class AuthorWorksDialog(QDialog):
    # 背景執行緒 → 主執行緒：(種類, 內容)；種類為 list／info／error
    _loaded = pyqtSignal(str, object)

    def __init__(self, parent, url: str, *, out_dir: str, count: int,
                 until_last: bool, skip_existing: bool, picks: dict | None = None,
                 fetch=url_fetcher.fetch_url) -> None:
        """picks：這位作者上次的選擇 {"on": [作品編號], "off": [作品編號]}。"""
        super().__init__(parent)
        self.author_name = ""
        self._url = url
        self._out_dir = out_dir
        self._limit = 0 if until_last else max(1, count)   # 每部最多翻幾話；0＝不限
        self._picks_on = set((picks or {}).get("on") or [])
        self._picks_off = set((picks or {}).get("off") or [])
        self._fetch = fetch
        self._cancel = threading.Event()
        self._works: list[r401_index.Work] = []
        self._chosen: list[r401_index.Version] = []   # 各列目前選的版本
        self._fixed_version: set[int] = set()   # 版本是使用者選的（或上次選的）→ 不自動換
        self._fixed_check: set[int] = set()     # 勾選狀態是使用者決定的 → 不自動改
        self._folders: list[str] = []
        self._pending = 0          # 還有幾個版本沒讀到話數
        self._total = 0

        self.setWindowTitle("選擇要翻譯的作品")
        self.resize(1080, 640)
        v = QVBoxLayout(self)
        self.head = QLabel("⏳ 讀取作者頁中…")
        f = QFont("Microsoft JhengHei", 12)
        f.setBold(True)
        self.head.setFont(f)
        v.addWidget(self.head)
        limit = f"每部最多翻 {self._limit} 話" if self._limit else "每部都翻到最後一話"
        hint = QLabel(
            "同名作品只留一個版本：有「完結」標籤優先，其次話數多，再其次日期新；"
            "有多個版本的可以用下拉改選。\n"
            f"{limit}（依面板的「連續話數」設定），每部作品各存一個資料夾。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#adb5bd;")
        v.addWidget(hint)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["作品", "版本", "已有檔案", "備註"])
        # 深色主題沒有表頭規則 → 明確指定配色（同自動翻譯關鍵字表）
        self.table.setStyleSheet(
            "QTableWidget { background:#343638; color:#dce4ee; gridline-color:#555555; }"
            "QHeaderView::section { background:#3c3f41; color:#dce4ee;"
            " font-weight:bold; padding:4px; border:none;"
            " border-right:1px solid #555555; border-bottom:1px solid #555555; }")
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        h.setStretchLastSection(True)
        for col, w in ((_COL_TITLE, 430), (_COL_VERSION, 330), (_COL_FILES, 80)):
            self.table.setColumnWidth(col, w)
        v.addWidget(self.table, 1)

        self.status = QLabel("")
        v.addWidget(self.status)

        row = QHBoxLayout()
        self.btn_all = QPushButton("全選")
        self.btn_all.clicked.connect(lambda: self._check_all(True))
        self.btn_none = QPushButton("全不選")
        self.btn_none.clicked.connect(lambda: self._check_all(False))
        self.skip_cb = QCheckBox("已存在同名檔則跳過")
        self.skip_cb.setToolTip("已經翻好的話不重翻，也不佔每部的話數；接續上次沒翻完的作品時請勾選")
        self.skip_cb.setChecked(skip_existing)
        row.addWidget(self.btn_all)
        row.addWidget(self.btn_none)
        row.addSpacing(12)
        row.addWidget(self.skip_cb)
        row.addStretch()
        box = QDialogButtonBox()
        self.btn_ok = box.addButton("▶ 開始翻譯", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        row.addWidget(box)
        v.addLayout(row)
        self._refresh_status()

        self.finished.connect(lambda _r: self._cancel.set())
        self._loaded.connect(self._on_loaded)
        threading.Thread(target=self._load, daemon=True).start()

    # ── 背景讀取 ──

    def _emit(self, kind: str, data) -> None:
        if self._cancel.is_set():
            return
        try:
            self._loaded.emit(kind, data)
        except RuntimeError:
            pass   # 視窗已經銷毀

    def _load(self) -> None:
        try:
            name, items = r401_index.fetch_author(self._url, self._fetch)
            works = r401_index.group_works(items)
        except Exception as e:  # noqa: BLE001 — 顯示在視窗裡
            self._emit("error", str(e).split("\n")[0] or type(e).__name__)
            return
        self._emit("list", (name, works))
        # 有多個版本的先讀：預選哪一個要看話數與完結
        order = sorted(works, key=lambda w: len(w.versions) == 1)
        todo = iter([v for w in order for v in w.versions])
        lock = threading.Lock()

        def _worker() -> None:
            while not self._cancel.is_set():
                with lock:
                    v = next(todo, None)
                if v is None:
                    return
                r401_index.load_version_info(v, self._fetch)
                self._emit("info", v)

        for _ in range(_LOAD_THREADS):
            threading.Thread(target=_worker, daemon=True).start()

    def _on_loaded(self, kind: str, data) -> None:
        if kind == "error":
            self.head.setText(f"❌ 讀取作者頁失敗：{data}")
        elif kind == "list":
            self.author_name, self._works = data
            self._fill_table()
        else:
            self._pending -= 1
            self._update_row(next(i for i, w in enumerate(self._works)
                                  if any(v is data for v in w.versions)))
        self._refresh_status()

    # ── 表格 ──

    def _fill_table(self) -> None:
        self._total = self._pending = sum(len(w.versions) for w in self._works)
        self.head.setText(f"{self.author_name}：{self._total} 項 → {len(self._works)} 部作品")
        self.table.setRowCount(len(self._works))
        known = self._picks_on | self._picks_off
        for r, w in enumerate(self._works):
            # 上次選過的作品：沿用當時的版本與勾選（換站會換檔名，已翻的話就對不上）
            old = next((v for v in w.versions if v.cat_id in known), None)
            self._chosen.append(old or r401_index.best_version(w))
            if old is not None:
                self._fixed_version.add(r)
                self._fixed_check.add(r)
            # 勾選框直接放標題文字；& 要跳脫，否則會變成快捷鍵底線
            cb = QCheckBox(self._chosen[r].title.replace("&", "&&"))
            cb.setChecked(old.cat_id in self._picks_on if old is not None
                          else not w.collection)
            cb.clicked.connect(lambda _c, i=r: self._fixed_check.add(i))
            cb.toggled.connect(lambda _c: self._refresh_status())
            self.table.setCellWidget(r, _COL_TITLE, cb)
            if len(w.versions) > 1:
                combo = QComboBox()
                combo.addItems([_version_text(v) for v in w.versions])
                combo.activated.connect(lambda i, k=r: self._on_version_picked(k, i))
                self.table.setCellWidget(r, _COL_VERSION, combo)
            else:
                self.table.setItem(r, _COL_VERSION, self._cell(""))
            self.table.setItem(r, _COL_FILES, self._cell(""))
            self.table.setItem(r, _COL_NOTE, self._cell(""))
        self._assign_folders()
        has_files = False
        for r in range(len(self._works)):
            self._update_row(r)
            has_files |= bool(self.table.item(r, _COL_FILES).text())
        if has_files:   # 有翻過的作品：不勾會整部重翻一份 -2
            self.skip_cb.setChecked(True)
        self.table.resizeRowsToContents()

    @staticmethod
    def _cell(text: str) -> QTableWidgetItem:
        it = QTableWidgetItem(text)
        it.setFlags(Qt.ItemFlag.ItemIsEnabled)
        return it

    def _assign_folders(self) -> None:
        """每部作品的資料夾名。各站標題寫法略有不同，輸出資料夾裡已有其中一種就沿用
        （改選版本後才不會另開一個資料夾）；不同作品算出同名時用完整標題區分。"""
        from aa_auto_translate import _sanitize, author_work_folder
        used: set[str] = set()
        for w, chosen in zip(self._works, self._chosen):
            names = [author_work_folder(v.title)
                     for v in [chosen, *w.versions]]
            name = next((n for n in names
                         if os.path.isdir(os.path.join(self._out_dir, n))), names[0])
            if name.casefold() in used:
                name = _sanitize(chosen.title)
            if name.casefold() in used:
                name = f"{name}_{chosen.cat_id}"
            used.add(name.casefold())
            self._folders.append(name)

    def _update_row(self, r: int) -> None:
        w = self._works[r]
        if r not in self._fixed_version:
            self._chosen[r] = r401_index.best_version(w)
        v = self._chosen[r]
        cb = self.table.cellWidget(r, _COL_TITLE)
        cb.setText(v.title.replace("&", "&&"))
        cb.setToolTip(f"{v.title}\n{r401_index.category_url(v.cat_id)}\n"
                      f"資料夾：{self._folders[r]}")
        combo = self.table.cellWidget(r, _COL_VERSION)
        if combo is not None:
            for i, x in enumerate(w.versions):
                combo.setItemText(i, _version_text(x))
            combo.setCurrentIndex(next(i for i, x in enumerate(w.versions) if x is v))
        else:
            self.table.item(r, _COL_VERSION).setText(_version_text(v))
        try:
            n = sum(f.lower().endswith((".html", ".htm")) for f in os.listdir(
                os.path.join(self._out_dir, self._folders[r])))
        except OSError:
            n = 0
        self.table.item(r, _COL_FILES).setText(f"📂 {n} 檔" if n else "")
        notes = []
        if v.error:
            notes.append(f"⚠ 讀不到話數：{v.error}")
        elif v.count == 0:
            notes.append("索引站上沒有任何一話")
            if r not in self._fixed_check:
                cb.setChecked(False)
        if w.collection:
            notes.append("合集，內容可能與其他作品重複")
        if w.similar:
            notes.append("⚠ 標題相近，可能是同一部：" + "、".join(w.similar))
        note = self.table.item(r, _COL_NOTE)
        note.setText("；".join(notes))
        note.setToolTip(note.text())

    def _on_version_picked(self, r: int, i: int) -> None:
        self._fixed_version.add(r)
        self._chosen[r] = self._works[r].versions[i]
        self._update_row(r)
        self._refresh_status()

    def _check_all(self, checked: bool) -> None:
        for r in range(len(self._works)):
            self._fixed_check.add(r)
            self.table.cellWidget(r, _COL_TITLE).setChecked(checked)

    def _checked_rows(self) -> list[int]:
        return [r for r in range(self.table.rowCount())
                if self.table.cellWidget(r, _COL_TITLE) is not None
                and self.table.cellWidget(r, _COL_TITLE).isChecked()]

    def _refresh_status(self) -> None:
        rows = self._checked_rows()
        self.btn_ok.setEnabled(bool(rows) and self._pending == 0)
        for b in (self.btn_all, self.btn_none):
            b.setEnabled(bool(self._works))
        if not self._works:
            self.status.setText("")
            return
        if self._pending:
            self.status.setText(
                f"⏳ 讀取各作品的話數 {self._total - self._pending}/{self._total}…"
                "（讀完才能確定同名作品要用哪個版本）")
            return
        n = sum(min(self._chosen[r].count or 0, self._limit or 10 ** 9) for r in rows)
        self.status.setText(f"已選 {len(rows)} 部，最多共 {n} 話")

    # ── 結果 ──

    def selected_works(self) -> list[dict]:
        """勾選的作品，格式見 ``run_author_works`` 的 works。"""
        return [{"cat_id": self._chosen[r].cat_id, "title": self._chosen[r].title,
                 "folder": self._folders[r]} for r in self._checked_rows()]

    def picks(self) -> dict:
        """這次的選擇（給下次開啟時沿用）。"""
        on = set(self._checked_rows())
        return {"on": [v.cat_id for r, v in enumerate(self._chosen) if r in on],
                "off": [v.cat_id for r, v in enumerate(self._chosen) if r not in on]}
