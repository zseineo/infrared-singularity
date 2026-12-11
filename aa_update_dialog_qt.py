"""自動更新的下載視窗（v3.60）：顯示步驟、進度、速度、剩餘時間與錯誤原因。

v3.59 以前下載進度只用右上角 Toast 顯示（每 1% 才更新一次、3 秒就消失）：網路慢時
Toast 在兩次更新之間就消失了，看起來像什麼都沒發生；下載卡住也看不出來。

背景執行緒只寫共用的 ``_state``，視窗用 200ms 計時器讀取重畫（不必每個 chunk 都
跨執行緒發訊號）。下載完成後由使用者按「關閉程式並更新」才回傳新版資料夾
（``pkg_root``），之後的換檔流程仍由 MainWindow 處理。
"""
from __future__ import annotations

import html
import threading
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout,
)

from aa_tool import updater

RELEASES_URL = f"https://github.com/{updater.REPO}/releases/latest"
# 超過這麼多秒沒收到資料就顯示「停滯」提示（連線本身 60 秒沒資料才會逾時報錯）
_STALL_HINT_SECONDS = 5


def _mb(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def _eta(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60} 分 {s % 60:02d} 秒" if s >= 60 else f"{s} 秒"


class UpdateDownloadDialog(QDialog):
    def __init__(self, parent, info, current_version: str) -> None:
        super().__init__(parent)
        self._info = info
        self.pkg_root = ""          # 下載驗證成功且使用者按「關閉程式並更新」才有值
        self._state: dict = {}
        self._cancel = threading.Event()
        self.setWindowTitle(f"更新到 v{info.version}")
        self.setMinimumWidth(520)

        v = QVBoxLayout(self)
        v.addWidget(QLabel(f"目前 v{current_version} → 新版 v{info.version}"))
        self.step_lbl = QLabel()
        self.step_lbl.setStyleSheet("font-weight:bold;")
        v.addWidget(self.step_lbl)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        v.addWidget(self.bar)
        self.detail_lbl = QLabel()
        self.detail_lbl.setStyleSheet("color:#adb5bd;")
        v.addWidget(self.detail_lbl)
        self.msg_lbl = QLabel()
        self.msg_lbl.setWordWrap(True)
        self.msg_lbl.setOpenExternalLinks(True)
        self.msg_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction)
        self.msg_lbl.hide()
        v.addWidget(self.msg_lbl)

        row = QHBoxLayout()
        row.addStretch()
        self.btn_retry = QPushButton("重試")
        self.btn_retry.clicked.connect(self._start)
        self.btn_apply = QPushButton("關閉程式並更新")
        self.btn_apply.clicked.connect(self._on_apply)
        self.btn_cancel = QPushButton("取消下載")
        self.btn_cancel.clicked.connect(self._on_cancel)
        self.btn_close = QPushButton("關閉")
        self.btn_close.clicked.connect(self.reject)
        for b in (self.btn_retry, self.btn_apply, self.btn_cancel, self.btn_close):
            row.addWidget(b)
        v.addLayout(row)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._start()

    # ── 背景下載 ──

    def _start(self) -> None:
        self._cancel = threading.Event()
        now = time.time()
        st = {"step": "連線中…", "got": 0, "total": self._info.zip_size or 0,
              "t0": now, "last_data": now, "done": False, "err": "", "pkg": ""}
        self._state = st
        self.msg_lbl.hide()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self._set_buttons(running=True)

        def _progress(got: int, total: int) -> None:
            st["got"], st["last_data"] = got, time.time()
            if total:
                st["total"] = total

        def _step(s: str) -> None:
            st["step"] = s
            if s.startswith("下載安裝檔"):
                # 速度從開始下載安裝檔算起（不含連線、下載 SHA256 的時間）
                st["t0"] = st["last_data"] = time.time()

        def _bg() -> None:
            try:
                st["pkg"] = updater.prepare_update(
                    self._info, _progress, self._cancel.is_set, on_step=_step)
            except updater.UpdateError as e:
                st["err"] = str(e)
            except Exception as e:  # noqa: BLE001
                st["err"] = f"更新失敗：{e}"
            st["done"] = True

        threading.Thread(target=_bg, daemon=True).start()
        self._timer.start(200)
        self._tick()

    def _tick(self) -> None:
        st = self._state
        got, total = st["got"], st["total"]
        self.step_lbl.setText(st["step"])
        if total:
            self.bar.setValue(min(100, int(got * 100 / total)))
        if got:
            elapsed = max(0.1, time.time() - st["t0"])
            speed = got / elapsed
            text = f"已下載 {_mb(got)}" + (f"／{_mb(total)}" if total else "")
            text += f"　速度 {speed / 1024:.0f} KB/s"
            if total and speed > 0 and got < total:
                text += f"　約剩 {_eta((total - got) / speed)}"
            self.detail_lbl.setText(text)
        idle = time.time() - st["last_data"]
        if not st["done"] and st["step"].startswith("下載安裝檔") and idle >= _STALL_HINT_SECONDS:
            self.detail_lbl.setText(
                self.detail_lbl.text() + f"\n⚠️ 已經 {int(idle)} 秒沒有收到資料"
                "（網路慢或連線卡住；60 秒沒資料會自動判定失敗）")
        if st["done"]:
            self._timer.stop()
            self._finish()

    def _finish(self) -> None:
        st = self._state
        got, total = st["got"], st["total"]
        # 結束後不再顯示速度／剩餘時間（停在最後一刻的數字會誤導）
        self.detail_lbl.setText(
            (f"已下載 {_mb(got)}" + (f"／{_mb(total)}" if total else "")) if got else "")
        if st["err"] and self._cancel.is_set():
            self.step_lbl.setText("已取消下載")
            self.msg_lbl.hide()
            self._set_buttons(failed=True)
            return
        if st["err"]:
            self.step_lbl.setText("❌ 更新失敗")
            self.msg_lbl.setStyleSheet("color:#ff6b6b;")
            self.msg_lbl.setText(
                f"{html.escape(st['err'])}<br><br>可以按「重試」，或到 "
                f'<a href="{RELEASES_URL}">GitHub Releases</a> 手動下載 '
                f"{self._info.zip_name} 解壓覆蓋。".replace("\n", "<br>"))
            self.msg_lbl.show()
            self._set_buttons(failed=True)
            return
        self.bar.setRange(0, 100)
        self.bar.setValue(100)
        self.step_lbl.setText(f"✅ v{self._info.version} 已下載並通過 SHA256 驗證")
        self.msg_lbl.setStyleSheet("")
        self.msg_lbl.setText(
            "按「關閉程式並更新」後程式會關閉並換成新版，完成後自動重新開啟"
            "（有未儲存的術語表等內容時會先詢問）。\n"
            "按「關閉」則這次不更新（下次檢查更新會重新下載）。")
        self.msg_lbl.show()
        self._set_buttons(ready=True)

    def _set_buttons(self, *, running=False, failed=False, ready=False) -> None:
        self.btn_cancel.setVisible(running)
        self.btn_retry.setVisible(failed)
        self.btn_apply.setVisible(ready)
        self.btn_close.setVisible(not running)
        if ready:
            self.btn_apply.setDefault(True)

    # ── 按鈕 ──

    def _on_cancel(self) -> None:
        self._cancel.set()
        self._state["step"] = "取消中…"

    def _on_apply(self) -> None:
        self.pkg_root = self._state.get("pkg", "")
        self.accept()

    def reject(self) -> None:
        # 下載中關視窗（Esc／右上角 X）＝取消下載；背景執行緒讀到旗標會自己結束
        self._cancel.set()
        self._timer.stop()
        super().reject()

    def closeEvent(self, event) -> None:
        self._cancel.set()
        self._timer.stop()
        super().closeEvent(event)
