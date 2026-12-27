"""AA 創作翻譯輔助小工具 — PyQt6 批次搜尋。

`BatchSearchWindow` 由 `aa_main_qt.py` 直接嵌入 `QStackedWidget`；
亦支援以 subprocess 方式啟動，透過 JSON 命令檔（IPC）與主程式溝通「開啟」操作。

用法：
    python aa_batch_search_qt.py --folder <path> --cmd-file <path>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QFontMetrics, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from aa_tool.html_io import read_html_head, read_html_pre_content, write_html_file
from aa_tool.text_merge import map_lines, map_span, revert_changes
from aa_tool.qt_helpers import make_button, show_toast
from aa_tool.translation_engine import expand_glossary_entry

# 讀檔的同時開檔數。資料夾在傳統硬碟（HDD）上時，第一次搜尋慢的是冷讀取
# （實測 359 檔 107 MB 依序讀 7.9 秒，第二次有系統快取 0.04 秒）；同時多開幾個讀取，
# 硬碟能自己排序讀取位置，冷讀取約快一倍。
_READ_WORKERS = 8
# 同一個資料夾預讀過後，這段時間內再顯示面板不重複預讀（秒）
_PREFETCH_TTL = 120


def _read_pre_safe(path: str) -> str | None:
    """read_html_pre_content；讀不到（被刪、權限、編碼）回 None，不讓搜尋整個中斷。"""
    try:
        return read_html_pre_content(path)
    except (OSError, UnicodeDecodeError):
        return None


def _list_html(folder: str, recursive: bool) -> list[str]:
    """資料夾裡的 .html（相對 folder 的路徑，排序過）。recursive＝連子資料夾一起找。"""
    if not recursive:
        return sorted(f for f in os.listdir(folder) if f.lower().endswith('.html'))
    out = []
    for root, _dirs, files in os.walk(folder):
        rel = os.path.relpath(root, folder)
        out.extend(f if rel == '.' else os.path.join(rel, f)
                   for f in files if f.lower().endswith('.html'))
    return sorted(out)


def _warm_file(path: str) -> None:
    """把檔案讀過一次（內容丟掉），讓作業系統快取住，之後真正搜尋時直接從記憶體讀。"""
    try:
        with open(path, 'rb') as f:
            while f.read(1 << 20):
                pass
    except OSError:
        pass


# ════════════════════════════════════════════════════════════════
#  QSS 載入
# ════════════════════════════════════════════════════════════════

def _load_qss() -> str:
    qss_path = os.path.join(os.path.dirname(__file__), "aa_tool", "dark_theme.qss")
    if os.path.exists(qss_path):
        with open(qss_path, "r", encoding="utf-8") as f:
            return f.read()
    return ""


# ════════════════════════════════════════════════════════════════
#  主視窗
# ════════════════════════════════════════════════════════════════

class BatchSearchWindow(QMainWindow):
    # 背景執行緒 → 主執行緒的信號
    _sig_progress = pyqtSignal(str)
    _sig_done = pyqtSignal(object, int)  # 不可用 list：Qt 會深複製每筆命中（含檔案全文）

    def __init__(self, *, folder: str = "", cmd_file: str = "",
                 reverse_cmd_file: str = "",
                 on_open_file=None,       # (file_path, line, folder) -> None
                 on_folder_change=None,   # (folder) -> None
                 on_add_to_glossary=None, # (a, b) -> None
                 on_back=None,            # () -> None，ESC 返回首頁
                 on_files_renamed=None,   # ({舊路徑: 新路徑}) -> None，附註檔名後通知主程式
                 glossary_auto_search: bool = True,
                 include_subfolders: bool = False,
                 on_subfolders_change=None,   # (bool) -> None，「含子資料夾」切換時存設定
                 one_per_file: bool = False,
                 on_one_per_file_change=None):  # (bool) -> None，「每檔一筆」切換時存設定
        super().__init__()
        self.setWindowTitle("AA 批次搜尋")
        self.resize(1280, 700)

        self._on_open_file = on_open_file
        self._on_folder_change = on_folder_change
        self._on_add_to_glossary = on_add_to_glossary
        self._on_back = on_back
        self._on_files_renamed = on_files_renamed
        self._cmd_file = cmd_file
        self._reverse_cmd_file = reverse_cmd_file
        self.glossary_auto_search: bool = glossary_auto_search
        self._include_subfolders = include_subfolders
        self._on_subfolders_change = on_subfolders_change
        self._one_per_file = one_per_file
        self._on_one_per_file_change = on_one_per_file_change
        self._searched_one_per_file = False   # 上次搜尋時的「每檔一筆」狀態（狀態列文字用）

        # 連接信號
        self._sig_progress.connect(self._on_progress)
        self._sig_done.connect(self._search_done)

        # 字體
        self.ui_font = QFont("Microsoft JhengHei", 14, QFont.Weight.Bold)
        self.ui_small_font = QFont("Microsoft JhengHei", 12)

        self.batch_matches: list[dict] = []
        # 背景預讀（v3.36）：面板顯示／換資料夾時先把 HTML 讀進系統快取
        self._prefetch_gen = 0
        self._prefetched: tuple[str, float] = ("", 0.0)
        # 復原用：{file_path: (沒有替換的內容, 有替換的內容, 替換進去的文字)}，
        # 復原時只撤銷兩者的差異，之後在別處做的修改會保留（見 text_merge）
        self._undo_backups: dict[str, tuple[str, str, frozenset[str]]] = {}
        self._undo_items: list[dict] = []
        # 本次搜尋的所有命中（含已排除、已替換）。它們的行、欄一律相對於 `_known` 裡
        # 該檔最後已知的內容：寫入前先 `_sync_positions` 追上別處的修改，寫入後跟著平移。
        # ⚠️ 不可改成靠「行內容／上下行」猜位置：AA 常有一模一樣的行，會改到別筆命中。
        self._results: list[dict] = []
        self._known: dict[str, str] = {}
        # 本次「全部替換」快照（僅保留最近一次）
        self._batch_undo: dict | None = None
        # 操作互斥鎖：避免替換/復原過程中快速連點造成 widget 存取崩潰
        self._busy: bool = False

        self._build_ui()

        if self._on_back:
            esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
            esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            esc.activated.connect(self._on_back)

        if folder:
            self.folder_entry.setText(folder)
            self._start_prefetch()

        # 輪詢反向命令檔（主程式 → 批次搜尋）
        if self._reverse_cmd_file:
            self._reverse_timer = QTimer(self)
            self._reverse_timer.timeout.connect(self._poll_reverse_commands)
            self._reverse_timer.start(500)

    # ────────────────────────────────────────────────────────
    #  UI 建構
    # ────────────────────────────────────────────────────────

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        left_panel = QWidget()
        layout = QVBoxLayout(left_panel)
        layout.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(left_panel, 3)
        self._glossary_panel = self._build_glossary_panel()
        outer.addWidget(self._glossary_panel, 1)

        # 資料夾選擇
        folder_row = QHBoxLayout()
        lbl_folder = QLabel("資料夾:")
        lbl_folder.setFont(self.ui_font)
        folder_row.addWidget(lbl_folder)

        self.folder_entry = QLineEdit()
        self.folder_entry.setFont(self.ui_small_font)
        self.folder_entry.editingFinished.connect(self._on_folder_edited)
        folder_row.addWidget(self.folder_entry, 1)

        btn_browse = make_button("瀏覽…", color="#6c757d", hover="#5a6268",
                                 font=self.ui_small_font, width=80)
        btn_browse.clicked.connect(self._browse_folder)
        folder_row.addWidget(btn_browse)
        layout.addLayout(folder_row)

        # 搜尋 / 替換列
        search_row = QHBoxLayout()
        lbl_search = QLabel("搜尋:")
        lbl_search.setFont(self.ui_font)
        search_row.addWidget(lbl_search)

        self.search_entry = QLineEdit()
        self.search_entry.setFont(self.ui_small_font)
        # 寬度足夠時維持原本的 250，窄視窗時可縮到 120：搜尋列若整列壓不下去，
        # 會把整個面板（連帶主視窗）的最小寬度撐大，在高 DPI 小邏輯寬度的螢幕
        # 上導致視窗比畫面寬、右側元件跑出螢幕（見 SPEC §4.14）。
        self.search_entry.setMinimumWidth(120)
        self.search_entry.setMaximumWidth(250)
        self.search_entry.returnPressed.connect(self._do_search)
        search_row.addWidget(self.search_entry, 1)

        self.regex_switch = QCheckBox("正則")
        self.regex_switch.setFont(self.ui_small_font)
        search_row.addWidget(self.regex_switch)

        self.subfolder_switch = QCheckBox("含子資料夾")
        self.subfolder_switch.setFont(self.ui_small_font)
        self.subfolder_switch.setToolTip(
            "勾選後連同資料夾底下所有子資料夾裡的 HTML 一起搜尋；\n"
            "結果的檔名欄會顯示「子資料夾\\檔名」。")
        self.subfolder_switch.setChecked(self._include_subfolders)
        self.subfolder_switch.toggled.connect(self._on_subfolder_toggled)
        search_row.addWidget(self.subfolder_switch)

        self.onefile_switch = QCheckBox("每檔一筆")
        self.onefile_switch.setFont(self.ui_small_font)
        self.onefile_switch.setToolTip(
            "勾選後每個檔案只列出找到的第一筆，就換下一個檔案。\n"
            "「全部替換」也只會替換列出來的那一筆；同一檔其他地方要再搜尋一次。")
        self.onefile_switch.setChecked(self._one_per_file)
        self.onefile_switch.toggled.connect(self._on_onefile_toggled)
        search_row.addWidget(self.onefile_switch)

        lbl_replace = QLabel("替換:")
        lbl_replace.setFont(self.ui_font)
        search_row.addWidget(lbl_replace)

        self.replace_entry = QLineEdit()
        self.replace_entry.setFont(self.ui_small_font)
        self.replace_entry.setMinimumWidth(120)
        self.replace_entry.setMaximumWidth(250)
        search_row.addWidget(self.replace_entry, 1)

        self.search_btn = make_button("搜尋", color="#007bff", hover="#0069d9",
                                      font=self.ui_font, width=90)
        self.search_btn.clicked.connect(self._do_search)
        search_row.addWidget(self.search_btn)

        btn_replace_all = make_button("全部替換", color="#dc3545", hover="#c82333",
                                      font=self.ui_font, width=100)
        btn_replace_all.clicked.connect(self._replace_all)
        search_row.addWidget(btn_replace_all)

        btn_suffix = make_button("附註檔名", color="#6f42c1", hover="#5a32a3",
                                 font=self.ui_font, width=100)
        btn_suffix.setToolTip(
            "把這次搜尋到的所有檔案，檔名（副檔名前）後面加上「替換」欄的文字。\n"
            "例：替換欄填 [測試] → 「作品 第1話.html」變成「作品 第1話[測試].html」。\n"
            "檔名已經以這段文字結尾的不重複加；新檔名已有同名檔的跳過。")
        btn_suffix.clicked.connect(self._append_filename_suffix)
        search_row.addWidget(btn_suffix)

        self.btn_undo_all = make_button("全部復原", color="#f39c12", hover="#d68910",
                                        font=self.ui_font, width=100)
        self.btn_undo_all.clicked.connect(self._undo_all_batch)
        self.btn_undo_all.hide()
        search_row.addWidget(self.btn_undo_all)

        search_row.addStretch()
        layout.addLayout(search_row)

        # 視窗太窄時，「替換」這組整個移到第二行（見 _update_search_row_wrap）
        self._search_row = search_row
        self._search_row2 = QHBoxLayout()
        self._search_row2.addStretch()
        layout.addLayout(self._search_row2)
        self._replace_group = (lbl_replace, self.replace_entry, self.search_btn,
                               btn_replace_all, btn_suffix, self.btn_undo_all)
        self._search_row_wrapped = False

        # 狀態
        self.status_label = QLabel("")
        self.status_label.setFont(self.ui_small_font)
        self.status_label.setStyleSheet("color: #888888;")
        layout.addWidget(self.status_label)

        # 表頭 — 使用與資料列相同的 margin/spacing/寬度，確保欄位對齊
        header = QHBoxLayout()
        self._init_row_layout(header, margin_v=0)
        lbl_h_name = QLabel("檔名")
        lbl_h_name.setFont(self.ui_small_font)
        lbl_h_name.setFixedWidth(self._NAME_COL_WIDTH)
        header.addWidget(lbl_h_name)

        lbl_h_op = QLabel("操作")
        lbl_h_op.setFont(self.ui_small_font)
        lbl_h_op.setFixedWidth(self._op_col_width())
        header.addWidget(lbl_h_op)

        lbl_h_ctx = QLabel("搜尋結果")
        lbl_h_ctx.setFont(self.ui_small_font)
        header.addWidget(lbl_h_ctx, 1)
        layout.addLayout(header)

        # 結果捲動區域
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        self._results_container = QWidget()
        self._results_layout = QVBoxLayout(self._results_container)
        self._results_layout.setContentsMargins(0, 0, 0, 0)
        self._results_layout.setSpacing(1)
        self._results_layout.addStretch()
        scroll_area.setWidget(self._results_container)
        layout.addWidget(scroll_area, 1)

    def _set_undo_all_visible(self, visible: bool) -> None:
        self.btn_undo_all.setVisible(visible)
        self._update_search_row_wrap()   # 多一顆按鈕可能就放不下了

    def _update_search_row_wrap(self) -> None:
        """搜尋列排不進一行時把「替換」那組移到第二行，放得下時移回來。

        面板嵌在主視窗裡，可以被縮到比自己的最小寬度還窄，此時 Qt 會把元件疊在一起、
        切掉右端按鈕。門檻用「排成一行時整個面板的最小寬度」，與目前是否換行無關，
        所以不會來回跳動。
        """
        row, row2 = self._search_row, self._search_row2
        row.invalidate()
        row2.invalidate()
        need = row.minimumSize().width()
        if self._search_row_wrapped:
            need += row.spacing() + row2.minimumSize().width()
        outer = self.centralWidget().layout()
        margins = outer.contentsMargins()
        need += (margins.left() + margins.right() + outer.spacing()
                 + self._glossary_panel.minimumSizeHint().width())
        wrap = self.width() < need
        if wrap == self._search_row_wrapped:
            return
        self._search_row_wrapped = wrap
        src, dst = (row, row2) if wrap else (row2, row)
        for w in self._replace_group:
            src.removeWidget(w)
            # 插在結尾的 stretch 前面
            dst.insertWidget(dst.count() - 1, w, 1 if w is self.replace_entry else 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_search_row_wrap()

    # ────────────────────────────────────────────────────────
    #  術語快捷面板
    # ────────────────────────────────────────────────────────

    def _build_glossary_panel(self) -> QWidget:
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)
        v = QVBoxLayout(panel)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(4)

        lbl = QLabel("快速替換（每行 A=B）")
        lbl.setFont(self.ui_small_font)
        v.addWidget(lbl)

        self._glossary_edit = QPlainTextEdit()
        self._glossary_edit.setFont(self.ui_small_font)
        self._glossary_edit.setPlaceholderText("例：\nやる夫=亞魯夫\nやらない夫=亞拉奈伊夫")
        self._glossary_edit.setToolTip("下方清單每一列可按兩下加入主術語表（一般）")
        self._glossary_edit.setMaximumHeight(160)
        self._glossary_edit.textChanged.connect(self._refresh_glossary_list)
        v.addWidget(self._glossary_edit)

        list_scroll = QScrollArea()
        list_scroll.setWidgetResizable(True)
        self._glossary_list_container = QWidget()
        self._glossary_list_layout = QVBoxLayout(self._glossary_list_container)
        self._glossary_list_layout.setContentsMargins(0, 0, 0, 0)
        self._glossary_list_layout.setSpacing(2)
        self._glossary_list_layout.addStretch()
        list_scroll.setWidget(self._glossary_list_container)
        v.addWidget(list_scroll, 1)

        return panel

    def _parse_glossary_entries(self, text: str) -> list[tuple[str, str]]:
        entries: list[tuple[str, str]] = []
        for raw in text.split('\n'):
            line = raw.strip()
            if not line:
                continue
            sep_idx = -1
            for ch in ('=', '＝'):
                i = line.find(ch)
                if i >= 0 and (sep_idx < 0 or i < sep_idx):
                    sep_idx = i
            if sep_idx <= 0:
                continue
            a = line[:sep_idx].strip()
            b = line[sep_idx + 1:].strip()
            if not a:
                continue
            entries.extend(expand_glossary_entry(a, b))
        return entries

    def _refresh_glossary_list(self):
        layout = self._glossary_list_layout
        while layout.count() > 1:
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # 術語按鈕重建後，先前記錄的 pressed button 已失效，需重置
        self._last_glossary_btn = None

        entries = self._parse_glossary_entries(self._glossary_edit.toPlainText())
        for a, b in entries:
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(4)

            btn = make_button("→", color="#17a2b8", hover="#138496",
                              font=self.ui_small_font, width=30)
            btn.setFixedHeight(24)
            btn.clicked.connect(
                lambda checked=False, sa=a, sb=b, sbtn=btn:
                self._apply_glossary_entry(sa, sb, sbtn))
            row_layout.addWidget(btn)

            display = f"{a} → {b}" if b else f"{a} →（刪除）"
            lbl = QLabel(display)
            lbl.setFont(self.ui_small_font)
            lbl.setStyleSheet("color: #cfcfcf;")
            lbl.setToolTip("按兩下加入主術語表（一般）")
            lbl.mouseDoubleClickEvent = (
                lambda ev, sa=a, sb=b: self._add_entry_to_main_glossary(sa, sb))
            row_layout.addWidget(lbl, 1)

            layout.insertWidget(layout.count() - 1, row)

    _GLOSSARY_BTN_DEFAULT = ("#17a2b8", "#138496")
    _GLOSSARY_BTN_PRESSED = ("#6f42c1", "#5a32a3")  # 紫色：標示上次點擊

    def _style_glossary_btn(self, btn: QPushButton, color: str, hover: str) -> None:
        btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {color};
                color: white;
                border: none;
                border-radius: 4px;
                padding: 4px 10px;
            }}
            QPushButton:hover {{
                background-color: {hover};
            }}
        """)

    def add_glossary_quick_entry(self, a: str, b: str) -> None:
        """由主程式呼叫，把一條術語（A=B）加到「快速替換」面板最上面。

        供「編輯器存入術語時同步加入批次快速替換」設定使用。若該行已存在
        （忽略前後空白）則不重複加入；新條目置頂，與主術語表的置頂行為一致。
        """
        a = (a or "").strip()
        b = (b or "").strip()
        if not a or not b:
            return
        entry = f"{a}={b}"
        existing = self._glossary_edit.toPlainText()
        lines = [ln.strip() for ln in existing.split('\n') if ln.strip()]
        if entry in lines:
            return
        new_text = f"{entry}\n{existing}" if existing.strip() else entry
        self._glossary_edit.setPlainText(new_text)

    def _add_entry_to_main_glossary(self, a: str, b: str) -> None:
        """將快速替換的一列加入主術語表（一般）。透過 callback 由主程式處理。"""
        if self._on_add_to_glossary is None:
            self._toast("無法加入主術語表（未連接主程式）", color="#dc3545")
            return
        if not a or not b:
            self._toast("空白或刪除規則無法加入術語表", color="#f39c12")
            return
        try:
            self._on_add_to_glossary(a, b)
        except Exception as e:
            self._toast(f"加入失敗: {e}", color="#dc3545")
            return
        # 成功提示由 callback (MainWindow._save_glossary_entry) 自行 toast，避免重複。

    def _apply_glossary_entry(self, a: str, b: str,
                              btn: QPushButton | None = None):
        self.search_entry.setText(a)
        self.replace_entry.setText(b)
        self.regex_switch.setChecked(False)
        # 標示上次點擊的按鈕，復原前一顆
        prev = getattr(self, '_last_glossary_btn', None)
        if prev is not None and prev is not btn:
            try:
                self._style_glossary_btn(prev, *self._GLOSSARY_BTN_DEFAULT)
            except RuntimeError:
                pass  # 前次按鈕已被 deleteLater
        if btn is not None:
            self._style_glossary_btn(btn, *self._GLOSSARY_BTN_PRESSED)
            self._last_glossary_btn = btn
        if self.glossary_auto_search:
            self._do_search()

    # ────────────────────────────────────────────────────────
    #  資料夾瀏覽
    # ────────────────────────────────────────────────────────

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "選取 HTML 檔案所在的資料夾")
        if folder:
            self.folder_entry.setText(folder)
            self._on_folder_edited()

    def _on_folder_edited(self) -> None:
        self.sync_folder()
        self._start_prefetch()

    def sync_folder(self) -> None:
        """把目前的資料夾回報給主程式記住；空白或不存在的路徑不回報，保留上次的。"""
        folder = self.folder_entry.text().strip()
        if self._on_folder_change is not None and folder and os.path.isdir(folder):
            self._on_folder_change(folder)

    def _on_subfolder_toggled(self, checked: bool) -> None:
        if self._on_subfolders_change is not None:
            self._on_subfolders_change(checked)
        self._start_prefetch()

    def _on_onefile_toggled(self, checked: bool) -> None:
        if self._on_one_per_file_change is not None:
            self._on_one_per_file_change(checked)

    def showEvent(self, event):
        super().showEvent(event)
        self._start_prefetch()

    def _start_prefetch(self) -> None:
        """背景把資料夾裡的 HTML 讀進系統快取（v3.36）。

        第一次搜尋慢的是硬碟冷讀取；面板一顯示就先讀，通常輸入完關鍵字時已讀完。
        換資料夾或再次預讀時，舊的預讀會自己停掉（世代編號）。
        """
        folder = self.folder_entry.text().strip()
        if not folder or not os.path.isdir(folder):
            return
        recursive = self.subfolder_switch.isChecked()
        key = f"{folder}|{int(recursive)}"
        last_key, last_at = self._prefetched
        if key == last_key and time.time() - last_at < _PREFETCH_TTL:
            return
        self._prefetched = (key, time.time())
        self._prefetch_gen += 1
        gen = self._prefetch_gen

        def _run() -> None:
            try:
                paths = [os.path.join(folder, f)
                         for f in _list_html(folder, recursive)]
            except OSError:
                return

            def _one(p: str) -> None:
                if self._prefetch_gen == gen:   # 換了資料夾就不再讀
                    _warm_file(p)

            with ThreadPoolExecutor(_READ_WORKERS) as ex:
                list(ex.map(_one, paths))

        threading.Thread(target=_run, daemon=True).start()

    # ────────────────────────────────────────────────────────
    #  Toast
    # ────────────────────────────────────────────────────────

    def _toast(self, msg: str, color: str = "#28a745", duration: int = 3000):
        show_toast(self, msg, color=color, duration=duration)

    # ────────────────────────────────────────────────────────
    #  搜尋
    # ────────────────────────────────────────────────────────

    def _do_search(self):
        folder = self.folder_entry.text().strip()
        if not folder or not os.path.isdir(folder):
            self._toast("請先選擇有效的資料夾", color="#f39c12")
            return

        query = self.search_entry.text()
        if not query:
            self._toast("請輸入搜尋內容", color="#f39c12")
            return

        use_regex = self.regex_switch.isChecked()
        if use_regex:
            try:
                pattern = re.compile(query)
            except re.error as e:
                self._toast(f"正則語法錯誤: {e}", color="#dc3545")
                return
        else:
            pattern = re.compile(re.escape(query))

        self._clear_results()
        self.batch_matches.clear()
        # 舊結果列已不在畫面上，復原時不可再放回「待替換」（否則全部替換會改到看不見的項目）。
        # 各檔的復原備份照留。
        self._undo_items.clear()
        self._results = []
        self._known = {}
        # 新搜尋：隱藏上一次的「全部復原」按鈕
        self._batch_undo = None
        self._set_undo_all_visible(False)

        try:
            html_files = _list_html(folder, self.subfolder_switch.isChecked())
        except OSError as e:
            self._toast(f"讀取資料夾失敗: {e}", color="#dc3545")
            return
        file_count = len(html_files)
        # 「每檔一筆」：每個檔案找到第一筆就換下一個檔案
        one_per_file = self._searched_one_per_file = self.onefile_switch.isChecked()

        self.search_btn.setEnabled(False)
        self.status_label.setText(f"搜尋中... (0 / {file_count} 個檔案)")
        self.status_label.setStyleSheet("color: #888888;")

        def _search():
            matches: list[dict] = []
            # 多開幾個讀取（map 依原順序取回結果）；找滿 500 筆提早結束時取消其餘讀取
            ex = ThreadPoolExecutor(_READ_WORKERS)
            texts = ex.map(_read_pre_safe,
                           [os.path.join(folder, f) for f in html_files])
            for i, (fname, text) in enumerate(zip(html_files, texts)):
                fpath = os.path.join(folder, fname)
                if text is None:
                    continue

                lines = text.split('\n')
                for line_idx, line in enumerate(lines):
                    for m in pattern.finditer(line):
                        match_start = m.start()
                        match_end = m.end()
                        matched_text = m.group(0)

                        ctx_start = max(0, match_start - 10)
                        ctx_end = min(len(line), match_end + 10)
                        before = line[ctx_start:match_start]
                        after = line[match_end:ctx_end]

                        stem = os.path.splitext(fname)[0]

                        matches.append({
                            'file_path': fpath,
                            'file_text': text,  # 交給 _search_done 放進 _known
                            'origin': (line, match_start),
                            'stale': False,
                            'file_name': os.path.basename(fname),
                            'line_idx': line_idx,
                            'match_start': match_start,
                            'match_end': match_end,
                            'matched_text': matched_text,
                            'ctx_before': ("…" + before) if ctx_start > 0 else before,
                            'ctx_after': (after + "…") if ctx_end < len(line) else after,
                            'stem': stem,
                        })
                        if one_per_file or len(matches) >= 500:
                            break
                    if len(matches) >= 500 or (
                            one_per_file and matches and matches[-1]['file_path'] == fpath):
                        break
                if len(matches) >= 500:
                    break

                if (i + 1) % 10 == 0 or i + 1 == file_count:
                    self._sig_progress.emit(
                        f"搜尋中... ({i + 1} / {file_count} 個檔案)")

            ex.shutdown(wait=False, cancel_futures=True)
            self._sig_done.emit(matches, file_count)

        threading.Thread(target=_search, daemon=True).start()

    def _on_progress(self, text: str):
        self.status_label.setText(text)

    def _clear_results(self):
        layout = self._results_layout
        while layout.count() > 1:  # keep the stretch
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _search_done(self, matches: list[dict], file_count: int):
        self.batch_matches = matches
        self._results = list(matches)
        self._known = {mi['file_path']: mi.pop('file_text') for mi in matches}
        self.search_btn.setEnabled(True)
        total = len(matches)

        if total == 0:
            self.status_label.setText("找不到符合結果")
            self.status_label.setStyleSheet("color: #f39c12;")
            return

        capped = total >= 500
        status_text = (
            (f"找到 {total} 個檔案（每檔只列第一筆）" if self._searched_one_per_file
             else f"找到 {total} 筆結果")
            + ("（已達上限 500 筆）" if capped else "")
            + f"，共掃描 {file_count} 個檔案"
        )
        self.status_label.setText(f"{status_text}，渲染中...")
        self.status_label.setStyleSheet("color: #888888;")
        self._render_batch(0, total, status_text)

    def _render_batch(self, start: int, total: int, status_text: str,
                      batch_size: int = 30):
        end = min(start + batch_size, total)
        for mi in self.batch_matches[start:end]:
            self._build_result_row(mi)
        if end < total:
            self.status_label.setText(f"{status_text}，渲染中 {end}/{total}...")
            QTimer.singleShot(0, lambda: self._render_batch(end, total, status_text, batch_size))
        else:
            self.status_label.setText(status_text)
            self.status_label.setStyleSheet("color: #28a745;")

    # ────────────────────────────────────────────────────────
    #  結果行
    # ────────────────────────────────────────────────────────

    # 結果列欄位的固定寬度與 layout 參數，集中定義以便表頭與各狀態 row
    # 共用，確保替換前後、表頭與資料列皆對齊。
    _NAME_COL_WIDTH = 180
    _LEADING_COL_WIDTH = 55
    _BTN_COL_WIDTH = 55
    _ROW_MARGIN_H = 5
    _ROW_SPACING = 6

    @classmethod
    def _op_col_width(cls) -> int:
        """操作欄總寬 = leading + 2 個按鈕 + 之間的 spacing。"""
        return (cls._LEADING_COL_WIDTH + cls._BTN_COL_WIDTH * 2
                + cls._ROW_SPACING * 2)

    def _init_row_layout(self, layout: QHBoxLayout,
                         margin_v: int = 1) -> None:
        layout.setContentsMargins(
            self._ROW_MARGIN_H, margin_v, self._ROW_MARGIN_H, margin_v)
        layout.setSpacing(self._ROW_SPACING)

    def _make_name_label(self, stem: str) -> QLabel:
        metrics = QFontMetrics(self.ui_small_font)
        # 預留 4px 內距，避免最後一個字被邊界裁掉
        elided = metrics.elidedText(
            stem, Qt.TextElideMode.ElideLeft, self._NAME_COL_WIDTH - 4)
        lbl = QLabel(elided)
        lbl.setFont(self.ui_small_font)
        lbl.setFixedWidth(self._NAME_COL_WIDTH)
        lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lbl.setStyleSheet("color: #6f42c1;")
        lbl.setToolTip(stem)
        return lbl

    def _build_result_row(self, mi: dict):
        row = QWidget()
        row_layout = QHBoxLayout(row)
        self._init_row_layout(row_layout)

        mi['_row'] = row

        row_layout.addWidget(self._make_name_label(mi['stem']))

        btn_dismiss = make_button("✕", color="#6c757d", hover="#5a6268",
                                   font=self.ui_small_font,
                                   width=self._LEADING_COL_WIDTH)
        btn_dismiss.setFixedHeight(26)
        btn_dismiss.clicked.connect(lambda checked=False, m=mi: self._dismiss_match(m))
        row_layout.addWidget(btn_dismiss)

        btn_replace = make_button("替換", color="#dc3545", hover="#c82333",
                                  font=self.ui_small_font,
                                  width=self._BTN_COL_WIDTH)
        btn_replace.setFixedHeight(26)
        btn_replace.clicked.connect(lambda checked=False, m=mi: self._replace_single(m))
        row_layout.addWidget(btn_replace)

        btn_open = make_button("開啟", color="#007bff", hover="#0069d9",
                               font=self.ui_small_font,
                               width=self._BTN_COL_WIDTH)
        btn_open.setFixedHeight(26)
        btn_open.clicked.connect(lambda checked=False, m=mi: self._open_file(m))
        row_layout.addWidget(btn_open)

        lbl_before = QLabel(mi['ctx_before'])
        lbl_before.setFont(self.ui_small_font)
        lbl_before.setStyleSheet("color: #888888;")
        row_layout.addWidget(lbl_before)

        lbl_match = QLabel(mi['matched_text'])
        lbl_match.setFont(QFont("Microsoft JhengHei", 12, QFont.Weight.Bold))
        lbl_match.setStyleSheet("color: #ff6b6b;")
        row_layout.addWidget(lbl_match)

        lbl_after = QLabel(mi['ctx_after'])
        lbl_after.setFont(self.ui_small_font)
        lbl_after.setStyleSheet("color: #888888;")
        row_layout.addWidget(lbl_after)

        row_layout.addStretch()

        self._results_layout.insertWidget(self._results_layout.count() - 1, row)

    def _rebuild_row_as_replaced(self, row: QWidget, mi: dict, replacement: str):
        layout = row.layout()
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        layout.addWidget(self._make_name_label(mi['stem']))

        lbl_done = QLabel("已替換")
        lbl_done.setFont(self.ui_small_font)
        # 寬度固定等於原本 ✕ 按鈕的位置，避免右側欄位位移
        lbl_done.setFixedWidth(self._LEADING_COL_WIDTH)
        lbl_done.setAlignment(
            Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        lbl_done.setStyleSheet("color: #28a745;")
        layout.addWidget(lbl_done)

        btn_undo = make_button("復原", color="#f39c12", hover="#d68910",
                               font=self.ui_small_font,
                               width=self._BTN_COL_WIDTH)
        btn_undo.setFixedHeight(26)
        btn_undo.clicked.connect(lambda checked=False, m=mi: self._undo_single(m))
        layout.addWidget(btn_undo)

        btn_open = make_button("開啟", color="#007bff", hover="#0069d9",
                               font=self.ui_small_font,
                               width=self._BTN_COL_WIDTH)
        btn_open.setFixedHeight(26)
        btn_open.clicked.connect(lambda checked=False, m=mi: self._open_file(m))
        layout.addWidget(btn_open)

        lbl_before = QLabel(mi['ctx_before'])
        lbl_before.setFont(self.ui_small_font)
        lbl_before.setStyleSheet("color: #888888;")
        layout.addWidget(lbl_before)

        lbl_replaced = QLabel(replacement if replacement else "（刪除）")
        lbl_replaced.setFont(QFont("Microsoft JhengHei", 12, QFont.Weight.Bold))
        lbl_replaced.setStyleSheet("color: #28a745;")
        layout.addWidget(lbl_replaced)

        lbl_after = QLabel(mi['ctx_after'])
        lbl_after.setFont(self.ui_small_font)
        lbl_after.setStyleSheet("color: #888888;")
        layout.addWidget(lbl_after)

        layout.addStretch()

    # ────────────────────────────────────────────────────────
    #  開啟（IPC 命令）
    # ────────────────────────────────────────────────────────

    # ────────────────────────────────────────────────────────
    #  關閉時同步資料夾
    # ────────────────────────────────────────────────────────

    def closeEvent(self, event):
        """關閉視窗時，同步資料夾。"""
        folder = self.folder_entry.text().strip()
        if folder:
            if self._on_folder_change is not None:
                self._on_folder_change(folder)
            elif self._cmd_file:
                cmd = {"action": "sync_folder", "folder": folder}
                try:
                    with open(self._cmd_file, 'w', encoding='utf-8') as f:
                        json.dump(cmd, f, ensure_ascii=False)
                except OSError:
                    pass
        event.accept()

    # ────────────────────────────────────────────────────────
    #  排除（不替換此筆）
    # ────────────────────────────────────────────────────────

    def _dismiss_match(self, mi: dict):
        """將此筆結果從替換範圍中移除，並在 UI 標示為已排除。"""
        if self._busy:
            return
        self._busy = True
        try:
            self.batch_matches = [m for m in self.batch_matches if m is not mi]
            row = mi.get('_row')
            if row:
                # 延後重建：當前是由該 row 內的 ✕ 按鈕 clicked 信號
                # 觸發，若立即 deleteLater 該按鈕會在信號分派中崩潰。
                QTimer.singleShot(
                    0, lambda r=row, m=mi: self._render_row_as_dismissed(r, m))
        finally:
            self._busy = False

    def _render_row_as_dismissed(self, row: QWidget, mi: dict,
                                 status: str = "已排除",
                                 restorable: bool = True) -> None:
        """將 row 重建為灰色的「不會被替換」狀態（實際 widget 操作）。

        已排除可以恢復；復原時有修改被保留的列（「需重搜」）不可恢復。
        """
        row_layout = row.layout()
        while row_layout.count():
            item = row_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        lbl_name = self._make_name_label(mi['stem'])
        lbl_name.setStyleSheet("color: #6c757d;")
        row_layout.addWidget(lbl_name)

        lbl_status = QLabel(status)
        lbl_status.setFont(self.ui_small_font)
        lbl_status.setFixedWidth(self._LEADING_COL_WIDTH)
        lbl_status.setAlignment(
            Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        lbl_status.setStyleSheet("color: #6c757d;")
        row_layout.addWidget(lbl_status)

        btn_restore = make_button("恢復", color="#17a2b8", hover="#138496",
                                  font=self.ui_small_font,
                                  width=self._BTN_COL_WIDTH)
        btn_restore.setFixedHeight(26)
        btn_restore.clicked.connect(
            lambda checked=False, m=mi: self._restore_dismissed(m))
        btn_restore.setEnabled(restorable)
        row_layout.addWidget(btn_restore)
        # 已排除狀態沒有第二顆按鈕；用空 placeholder 填滿第三欄，
        # 讓「搜尋結果」內文欄起點與其他狀態一致。
        spacer = QWidget()
        spacer.setFixedWidth(self._BTN_COL_WIDTH)
        row_layout.addWidget(spacer)

        lbl_ctx = QLabel(
            f"{mi['ctx_before']}{mi['matched_text']}{mi['ctx_after']}")
        lbl_ctx.setFont(self.ui_small_font)
        lbl_ctx.setStyleSheet("color: #6c757d;")
        row_layout.addWidget(lbl_ctx)

        row_layout.addStretch()

    def _restore_dismissed(self, mi: dict):
        """恢復已排除的結果。"""
        if self._busy:
            return
        self._busy = True
        try:
            self.batch_matches.append(mi)
            row = mi.get('_row')
            if row:
                # 延後重建：sender 為該 row 內的「恢復」按鈕，自我刪除會崩。
                QTimer.singleShot(
                    0, lambda r=row, m=mi: self._rebuild_row_as_active(r, m))
        finally:
            self._busy = False

    # ────────────────────────────────────────────────────────
    #  反向 IPC（主程式 → 批次搜尋）
    # ────────────────────────────────────────────────────────

    def _poll_reverse_commands(self):
        """輪詢反向命令檔，處理主程式傳來的指令。"""
        if not self._reverse_cmd_file or not os.path.exists(self._reverse_cmd_file):
            return
        try:
            with open(self._reverse_cmd_file, 'r', encoding='utf-8') as f:
                cmd = json.load(f)
            os.remove(self._reverse_cmd_file)

            if cmd.get('action') == 'restore':
                self.showNormal()
                self.activateWindow()
                self.raise_()
        except (json.JSONDecodeError, OSError):
            pass

    def _open_file(self, mi: dict):
        """通知主程式開啟檔案並跳到該行。支援 callback（embedded）與 IPC（subprocess）兩種模式。"""
        folder = self.folder_entry.text().strip()
        if self._on_open_file is not None:
            self._on_open_file(mi['file_path'], mi['line_idx'] + 1, folder)
            return
        if not self._cmd_file:
            self._toast("未指定命令檔路徑，無法開啟", color="#dc3545")
            return
        cmd = {
            "action": "open",
            "file_path": mi['file_path'],
            "line": mi['line_idx'] + 1,
            "raise": True,
            "folder": folder,
        }
        try:
            with open(self._cmd_file, 'w', encoding='utf-8') as f:
                json.dump(cmd, f, ensure_ascii=False)
            self.showMinimized()
        except Exception as e:
            self._toast(f"寫入命令檔失敗: {e}", color="#dc3545")

    # ────────────────────────────────────────────────────────
    #  單筆替換
    # ────────────────────────────────────────────────────────

    def _sync_positions(self, fpath: str, current: str) -> None:
        """讀到檔案目前內容時呼叫：把命中位置從最後已知內容平移過來。

        對不回去（該行被刪、命中的字被改掉）的標成 `stale`，不再替換。
        """
        known = self._known.get(fpath)
        if known is None or known == current:
            return
        old, new = known.split('\n'), current.split('\n')
        new_index = {i: j for j, i in map_lines(old, new).items()}
        replaced = {id(m) for m in self._undo_items}
        for mi in self._results:
            if mi['file_path'] != fpath or mi['stale']:
                continue
            li = mi['line_idx']
            j = new_index.get(li)
            if j is None:
                mi['stale'] = True
                continue
            if id(mi) not in replaced:  # 已替換的只需追行號
                start, end = mi['match_start'], mi['match_end']
                col = map_span(old[li], new[j], start, end)
                if col is None:
                    mi['stale'] = True
                    continue
                mi.update(match_start=col, match_end=col + (end - start))
            mi['line_idx'] = j
        self._known[fpath] = current

    def _shift_after_replace(self, fpath: str, hit: tuple[int, int, int],
                             length: int) -> None:
        """一筆替換寫入後，平移同一行其他待替換命中的欄位。"""
        li, start, end = hit
        replaced = {id(m) for m in self._undo_items}
        for mi in self._results:
            if (mi['file_path'] != fpath or mi['line_idx'] != li or mi['stale']
                    or id(mi) in replaced):
                continue
            if mi['match_start'] >= end:
                delta = length - (end - start)
                mi['match_start'] += delta
                mi['match_end'] += delta
            elif mi['match_end'] > start:
                mi['stale'] = True  # 與被替換的範圍重疊

    def _restore_positions(self, fpath: str, result: str,
                           saved: dict[int, tuple[str, int]]) -> None:
        """撤銷替換後，把未替換命中的欄位換回 *saved* 那時的位置（行號不變）。

        saved：{id(命中): (當時整行, 當時起點)}。不用「復原前 → 復原後」逐字比對，
        因為同一行有重複的字時會對到另一筆。
        """
        lines = result.split('\n')
        replaced = {id(m) for m in self._undo_items}
        for mi in self._results:
            if (mi['file_path'] != fpath or mi['stale'] or id(mi) in replaced
                    or id(mi) not in saved):
                continue
            line, start = saved[id(mi)]
            length = mi['match_end'] - mi['match_start']
            col = map_span(line, lines[mi['line_idx']], start, start + length)
            if col is None:
                mi['stale'] = True
            else:
                mi.update(match_start=col, match_end=col + length)
        if fpath in self._known:
            self._known[fpath] = result

    def _record_replacement(self, fpath: str, before: str, after: str,
                            replacement: str) -> None:
        """記下一次已寫入的替換，供單檔復原。"""
        words = frozenset([replacement] if replacement else [])
        backup = self._undo_backups.get(fpath)
        if backup is None:
            self._undo_backups[fpath] = (before, after, words)
            return
        base, last, old_words = backup
        # 上次替換之後在別處做的修改併入備份，復原時才不會消失
        base, _ = revert_changes(base, last, before, old_words)
        self._undo_backups[fpath] = (base, after, old_words | words)

    def _replace_single(self, mi: dict):
        if self._busy:
            return
        self._busy = True
        try:
            replacement = self.replace_entry.text()
            fpath = mi['file_path']

            text = _read_pre_safe(fpath)
            if text is None:
                self._toast("無法讀取檔案", color="#dc3545")
                return

            self._sync_positions(fpath, text)
            if mi['stale']:
                self._toast("這一筆在搜尋之後被改過，請重新搜尋", color="#f39c12")
                return
            lines = text.split('\n')
            hit = li, start, end = mi['line_idx'], mi['match_start'], mi['match_end']
            new_lines = list(lines)
            new_lines[li] = lines[li][:start] + replacement + lines[li][end:]
            new_text = '\n'.join(new_lines)
            try:
                write_html_file(fpath, new_text,
                                head_html=read_html_head(fpath))
            except Exception as e:
                self._toast(f"儲存失敗: {e}", color="#dc3545")
                return

            # 寫入成功才記錄
            self._record_replacement(fpath, text, new_text, replacement)
            self._undo_items.append(mi)
            self._shift_after_replace(fpath, hit, len(replacement))
            self._known[fpath] = new_text
            self.batch_matches = [m for m in self.batch_matches if m is not mi]

            old_row = mi.get('_row')
            if old_row:
                # 延後重建：當前是由該 row 內的「替換」按鈕 clicked 信號
                # 觸發進來，若同步刪除該按鈕 Qt 會在信號分派中崩潰。
                QTimer.singleShot(
                    0, lambda r=old_row, m=mi, repl=replacement:
                    self._rebuild_row_as_replaced(r, m, repl))

            self._toast("已替換並儲存")
        finally:
            self._busy = False

    # ────────────────────────────────────────────────────────
    #  全部替換
    # ────────────────────────────────────────────────────────

    def _replace_all(self):
        if self._busy:
            return
        if not self.batch_matches:
            self._toast("沒有可替換的結果", color="#f39c12")
            return
        self._busy = True
        try:
            self._replace_all_impl()
        finally:
            self._busy = False

    def _replace_all_impl(self):
        replacement = self.replace_entry.text()

        by_file: dict[str, list[dict]] = {}
        for mi in self.batch_matches:
            by_file.setdefault(mi['file_path'], []).append(mi)

        # 本批次快照：用於「全部復原」（只撤銷本次替換）
        batch_files: dict[str, tuple[str, str, frozenset[str]]] = {}
        batch_items: list[dict] = []
        positions: dict[int, tuple[str, int]] = {}
        for fpath, matches in by_file.items():
            text = _read_pre_safe(fpath)
            if text is None:
                continue

            self._sync_positions(fpath, text)
            lines = text.split('\n')
            hits = [((mi['line_idx'], mi['match_start'], mi['match_end']), mi)
                    for mi in matches if not mi['stale']]
            # 替換前的位置：「全部復原」後照這份放回去
            before_positions = {
                id(mi): (lines[mi['line_idx']], mi['match_start'])
                for mi in self._results
                if mi['file_path'] == fpath and not mi['stale']}
            # 同一行由右往左改，左邊命中的位置才不會位移
            hits.sort(key=lambda h: h[0], reverse=True)
            new_lines = list(lines)
            done: list[dict] = []
            written: list[tuple[int, int, int]] = []
            last: tuple[int, int, int] | None = None
            for found, mi in hits:
                li, start, end = found
                if last and li == last[0] and (found == last or end > last[1]):
                    continue  # 與右邊那筆重疊
                line = new_lines[li]
                new_lines[li] = line[:start] + replacement + line[end:]
                done.append(mi)
                written.append(found)
                last = found
            if not done:
                continue

            new_text = '\n'.join(new_lines)
            try:
                write_html_file(fpath, new_text,
                                head_html=read_html_head(fpath))
            except Exception:
                continue
            batch_files[fpath] = (
                text, new_text, frozenset([replacement] if replacement else []))
            self._record_replacement(fpath, text, new_text, replacement)
            self._undo_items.extend(done)
            for hit in written:  # 已是由右往左
                self._shift_after_replace(fpath, hit, len(replacement))
            self._known[fpath] = new_text
            positions.update(before_positions)
            batch_items.extend(done)

        for mi in batch_items:
            old_row = mi.get('_row')
            if old_row:
                self._rebuild_row_as_replaced(old_row, mi, replacement)

        if batch_items:
            self._batch_undo = {'backups': batch_files, 'items': batch_items,
                                'positions': positions}
            self._set_undo_all_visible(True)

        done_ids = {id(mi) for mi in batch_items}
        self.batch_matches = [m for m in self.batch_matches if id(m) not in done_ids]
        status = f"已替換 {len(batch_items)} 筆，涉及 {len(batch_files)} 個檔案"
        if self.batch_matches:
            status += f"；{len(self.batch_matches)} 筆未替換（檔案已被改過或無法寫入，請重新搜尋）"
        self.status_label.setText(status)

    _INVALID_FN_CHARS = set('\\/:*?"<>|')

    def _append_filename_suffix(self):
        """「附註檔名」：搜尋到的所有檔案，檔名（副檔名前）後面加上替換欄的文字。"""
        if self._busy:
            return
        suffix = self.replace_entry.text()
        if not suffix.strip():
            self._toast("請在「替換」欄填入要加在檔名後面的文字", color="#f39c12")
            return
        bad = sorted(set(suffix) & self._INVALID_FN_CHARS)
        if bad:
            self._toast(f"檔名不能含有：{' '.join(bad)}", color="#dc3545")
            return
        paths = list(dict.fromkeys(mi['file_path'] for mi in self.batch_matches))
        if not paths:
            self._toast("沒有搜尋結果，請先搜尋", color="#f39c12")
            return
        plan, already, clash = [], 0, 0
        for old in paths:
            stem, ext = os.path.splitext(os.path.basename(old))
            if stem.endswith(suffix):
                already += 1
                continue
            new = os.path.join(os.path.dirname(old), stem + suffix + ext)
            if os.path.exists(new):
                clash += 1
                continue
            plan.append((old, new))
        if not plan:
            self._toast("沒有需要改名的檔案（都已附註過，或新檔名已存在）", color="#f39c12")
            return
        sample = os.path.basename(plan[0][1])
        msg = (f"要把 {len(plan)} 個檔案的檔名後面加上「{suffix}」嗎？\n"
               f"例：{sample}")
        if already or clash:
            msg += f"\n（{already} 個已附註過、{clash} 個新檔名已存在，這些會略過）"
        if QMessageBox.question(self, "附註檔名", msg) != QMessageBox.StandardButton.Yes:
            return
        self._busy = True
        renamed: dict[str, str] = {}
        failed = 0
        try:
            for old, new in plan:
                try:
                    os.rename(old, new)
                    renamed[old] = new
                except OSError:
                    failed += 1
            self._remap_paths(renamed)
        finally:
            self._busy = False
        if renamed and self._on_files_renamed:
            try:
                self._on_files_renamed(renamed)
            except Exception:
                pass
        text = f"已附註 {len(renamed)} 個檔名"
        if failed:
            text += f"，{failed} 個改名失敗（檔案可能正被其他程式開著）"
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #28a745;" if not failed else "color: #f39c12;")
        self._toast(text, color="#28a745" if not failed else "#f39c12")
        # 重新搜尋，讓結果列顯示新檔名、開啟時指向新路徑
        if renamed and self.search_entry.text():
            self._do_search()

    def _remap_paths(self, renamed: dict[str, str]) -> None:
        """改名後把搜尋結果與復原備份裡的舊路徑換成新路徑（復原才寫得回正確的檔案）。"""
        if not renamed:
            return
        for mi in self._results + self.batch_matches + self._undo_items:
            new = renamed.get(mi.get('file_path'))
            if new:
                mi['file_path'] = new
                mi['file_name'] = os.path.basename(new)
                # 含子資料夾搜尋時 stem 前面帶相對路徑（「子資料夾\檔名」），保留它
                mi['stem'] = os.path.join(os.path.dirname(mi['stem']),
                                          os.path.splitext(mi['file_name'])[0])
        self._undo_backups = {renamed.get(k, k): v for k, v in self._undo_backups.items()}
        self._known = {renamed.get(k, k): v for k, v in self._known.items()}
        if self._batch_undo:
            b = self._batch_undo
            b['backups'] = {renamed.get(k, k): v for k, v in b['backups'].items()}

    # ────────────────────────────────────────────────────────
    #  復原
    # ────────────────────────────────────────────────────────

    def _undo_single(self, mi: dict):
        """復原這個檔案的所有替換；之後在別處做的修改保留。"""
        if self._busy:
            return
        self._busy = True
        try:
            fpath = mi['file_path']
            backup = self._undo_backups.get(fpath)
            if backup is None:
                self._toast("無備份可復原", color="#dc3545")
                return
            current = _read_pre_safe(fpath)
            if current is None:
                self._toast("無法讀取檔案，未復原", color="#dc3545")
                return

            base, after, words = backup
            result, kept = revert_changes(base, after, current, words)
            try:
                if result != current:
                    write_html_file(fpath, result,
                                    head_html=read_html_head(fpath))
            except Exception as e:
                self._toast(f"復原失敗: {e}", color="#dc3545")
                return

            self._sync_positions(fpath, current)
            # 移除此檔案所有相關的 undo 項目並恢復成可操作狀態
            restored = [item for item in self._undo_items if item['file_path'] == fpath]
            self._undo_items = [item for item in self._undo_items if item['file_path'] != fpath]
            del self._undo_backups[fpath]
            # 這個檔的替換全部撤銷了 → 各命中回到搜尋當時那一行裡的位置
            self._restore_positions(fpath, result, {
                id(m): m['origin'] for m in self._results if m['file_path'] == fpath})

            for item in restored:
                row = item.get('_row')
                if row:
                    # 延後到下一個事件迴圈再重建 row：當前是由該 row 內
                    # 的「復原」按鈕的 clicked 信號觸發進來的，若立即
                    # 刪除該按鈕，Qt 會在信號分派過程中訪問已被釋放的
                    # widget 而崩潰。
                    QTimer.singleShot(
                        0, lambda r=row, it=item, k=kept: self._rebuild_row_after_undo(r, it, k))
                if not kept:
                    self.batch_matches.append(item)

            # 單筆復原已動過此檔案，使批次快照失效
            if self._batch_undo and fpath in self._batch_undo['backups']:
                self._batch_undo = None
                self._set_undo_all_visible(False)

            name = os.path.basename(fpath)
            if kept:
                self._toast(f"已復原（{name}）；{kept} 行在替換後又被改過，保留現狀",
                            color="#f39c12", duration=6000)
            else:
                self._toast(f"已復原替換，其他修改保留（{name}）")
        finally:
            self._busy = False

    def _rebuild_row_after_undo(self, row: QWidget, mi: dict, kept: int) -> None:
        if kept:
            # 有替換留在檔案裡，這個檔的命中不再可靠，不放回「待替換」
            self._render_row_as_dismissed(row, mi, status="需重搜", restorable=False)
        else:
            self._rebuild_row_as_active(row, mi)

    def _undo_all_batch(self):
        """復原最近一次「全部替換」：將所有相關檔案還原至替換前狀態。"""
        if self._busy:
            return
        if not self._batch_undo:
            self._toast("沒有可復原的批次替換", color="#f39c12")
            return
        self._busy = True
        try:
            self._undo_all_batch_impl()
        finally:
            self._busy = False

    def _undo_all_batch_impl(self):
        """撤銷最近一次「全部替換」；之後在別處做的修改、其他次的替換都保留。"""
        backups: dict[str, tuple[str, str, frozenset[str]]] = self._batch_undo['backups']
        items: list[dict] = self._batch_undo['items']
        positions: dict[int, tuple[str, int]] = self._batch_undo['positions']

        failed: dict[str, tuple[str, str, frozenset[str]]] = {}
        kept_by_file: dict[str, int] = {}
        for fpath, (before, after, words) in backups.items():
            current = _read_pre_safe(fpath)
            if current is None:
                failed[fpath] = (before, after, words)
                continue
            result, kept = revert_changes(before, after, current, words)
            try:
                if result != current:
                    write_html_file(fpath, result,
                                    head_html=read_html_head(fpath))
            except Exception:
                failed[fpath] = (before, after, words)
                continue
            kept_by_file[fpath] = kept
            self._sync_positions(fpath, current)
            # 從單筆 undo 追蹤中移除已撤銷的項目
            undone_ids = {id(m) for m in items if m['file_path'] == fpath}
            self._undo_items = [m for m in self._undo_items if id(m) not in undone_ids]
            self._restore_positions(fpath, result, positions)
            # 單檔備份扣掉本次替換；已沒有替換可復原就移除
            if fpath in self._undo_backups:
                base, last, all_words = self._undo_backups[fpath]
                base, _ = revert_changes(base, last, current, all_words)
                if base == result:
                    del self._undo_backups[fpath]
                else:
                    self._undo_backups[fpath] = (base, result, all_words)

        undone = [m for m in items if m['file_path'] in kept_by_file]

        for mi in undone:
            kept = kept_by_file[mi['file_path']]
            row = mi.get('_row')
            if row:
                self._rebuild_row_after_undo(row, mi, kept)
            if not kept:
                self.batch_matches.append(mi)

        if failed:
            # 寫不進去的檔留著，之後可以再按一次
            self._batch_undo = {'backups': failed, 'positions': positions,
                                'items': [m for m in items if m['file_path'] in failed]}
        else:
            self._batch_undo = None
            self._set_undo_all_visible(False)

        text = f"已復原本次全部替換（{len(undone)} 筆，{len(kept_by_file)} 個檔案）"
        kept_total = sum(kept_by_file.values())
        if kept_total:
            text += f"；{kept_total} 行在替換後又被改過，保留現狀"
        if failed:
            text += f"；{len(failed)} 個檔案無法讀寫，可再按一次"
        warn = bool(kept_total or failed)
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #f39c12;" if warn else "color: #17a2b8;")
        self._toast(text, color="#f39c12" if warn else "#28a745")

    def _rebuild_row_as_active(self, row: QWidget, mi: dict):
        """將已替換的行恢復為可操作狀態（替換＋開啟按鈕）。"""
        layout = row.layout()
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        layout.addWidget(self._make_name_label(mi['stem']))

        # 與初次建立的 row 一致：復原 / 恢復後都要能再次排除。
        btn_dismiss = make_button("✕", color="#6c757d", hover="#5a6268",
                                   font=self.ui_small_font,
                                   width=self._LEADING_COL_WIDTH)
        btn_dismiss.setFixedHeight(26)
        btn_dismiss.clicked.connect(lambda checked=False, m=mi: self._dismiss_match(m))
        layout.addWidget(btn_dismiss)

        btn_replace = make_button("替換", color="#dc3545", hover="#c82333",
                                  font=self.ui_small_font,
                                  width=self._BTN_COL_WIDTH)
        btn_replace.setFixedHeight(26)
        btn_replace.clicked.connect(lambda checked=False, m=mi: self._replace_single(m))
        layout.addWidget(btn_replace)

        btn_open = make_button("開啟", color="#007bff", hover="#0069d9",
                               font=self.ui_small_font,
                               width=self._BTN_COL_WIDTH)
        btn_open.setFixedHeight(26)
        btn_open.clicked.connect(lambda checked=False, m=mi: self._open_file(m))
        layout.addWidget(btn_open)

        lbl_before = QLabel(mi['ctx_before'])
        lbl_before.setFont(self.ui_small_font)
        lbl_before.setStyleSheet("color: #888888;")
        layout.addWidget(lbl_before)

        lbl_match = QLabel(mi['matched_text'])
        lbl_match.setFont(QFont("Microsoft JhengHei", 12, QFont.Weight.Bold))
        lbl_match.setStyleSheet("color: #ff6b6b;")
        layout.addWidget(lbl_match)

        lbl_after = QLabel(mi['ctx_after'])
        lbl_after.setFont(self.ui_small_font)
        lbl_after.setStyleSheet("color: #888888;")
        layout.addWidget(lbl_after)

        layout.addStretch()


# ════════════════════════════════════════════════════════════════
#  入口
# ════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="AA 批次搜尋（PyQt6）")
    parser.add_argument("--folder", default="", help="預設資料夾路徑")
    parser.add_argument("--cmd-file", default="", help="IPC 命令檔路徑")
    parser.add_argument("--reverse-cmd-file", default="", help="反向 IPC 命令檔路徑")
    args = parser.parse_args()

    app = QApplication(sys.argv)
    app.setStyleSheet(_load_qss())

    win = BatchSearchWindow(folder=args.folder, cmd_file=args.cmd_file,
                            reverse_cmd_file=args.reverse_cmd_file)
    win.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
