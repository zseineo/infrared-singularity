"""自動翻譯面板（嵌入主視窗 QStackedWidget）。

對應使用者流程：在主畫面工具列按「⚡ 自動翻譯」→ 切換到本面板（index 4）。
面板分上下兩部分：
  上：設定欄位（起始網址、話數＋翻譯到最後一話、檔名（含作品名稱）、輸出資料夾）。
  下：左＝執行 Log（即時顯示 :func:`aa_auto_translate.run_auto_translate` 的進度）；
      右＝本批進度一覽（當前正在翻譯／已完成／已跳過），由協調器 ``on_event`` 驅動。

「連線設定」（翻譯方式／Gemini 網址／要求模型／換新對話次數／API 金鑰與 Prompt）改以
浮層面板呈現，由主視窗導覽列「⚙ 連線設定」鈕（返回首頁鈕右側）開合，作法比照
網址讀取頁的「展開標題按鈕面板」。

執行緒生命週期、stop_event、橫幅由 ``MainWindow`` 統籌；本面板只負責收集
參數、顯示 Log，並提供 Start / Stop 按鈕，避免狀態散落兩處。
"""
from __future__ import annotations

import os
import re
import threading

from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtGui import QFont, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QScrollArea, QSpinBox, QSplitter,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from aa_tool.gemini_api import API_MODELS
from aa_tool.openai_api import (
    API_PROVIDERS, parse_extra_body, provider_has_thinking_switch,
    provider_thinking_levels)
from aa_tool import app_paths, r401_index, secure_store

# 翻譯後端選項：(顯示文字, 內部值)
_BACKEND_OPTIONS: list[tuple[str, str]] = [
    ("瀏覽器", "browser"),
    ("API", "api"),
    # v3.34：瀏覽器優先，瀏覽器額度用完改用 API，到了恢復時間切回（aa_tool/hybrid_session）
    ("瀏覽器＋API", "hybrid"),
]

# 連線設定「進階設定」的項目：(分組, [(項目 key, 顯示文字, 說明), ...])。
# key 與預設值見 aa_tool.gemini_web.ERROR_POLICY_DEFAULTS；兩個選項的顯示文字
# 預設是「重試／中斷」，語意不同的項目在 gemini_web.ERROR_POLICY_CHOICE_LABELS 改寫。
_ERROR_POLICY_UI: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("API 模式", [
        ("api_5xx", "伺服器忙碌（HTTP 5xx）",
         "API 回 500／502／503／504，多半是伺服器高負載。"),
        ("api_timeout", "回應逾時／連線逾時",
         "超過「API 逾時」秒數沒收到完整回覆，或連線握手逾時。\n"
         "每次都逾時代表這一話太長，請調高「API 逾時」。"),
        ("api_conn_after_ok", "連線中斷（這批已成功翻譯過）",
         "連不上、伺服器中途斷線、回應不是 JSON——且這批已經成功翻譯過，\n"
         "設定沒問題，多半是網路一時中斷（Wi-Fi、睡眠喚醒、VPN 重連）。"),
        ("api_conn_first", "連線失敗（這批還沒成功翻譯過）",
         "同上，但第一次送出就失敗——多半是網路、Proxy 或端點網址設定有問題。\n"
         "改成重試的話，設定錯誤時每一話都要空等整輪重試才看得出來。"),
        ("api_4xx", "HTTP 4xx 錯誤（429 除外）",
         "例如 400 請求格式錯、401／403 金鑰無效、404 模型不存在。\n"
         "額度上限（429）另有金鑰冷卻邏輯，不受此項影響。"),
        ("api_empty", "空回應",
         "API 回應成功但沒有內容，且不是被安全過濾擋下、也不是輸出被截斷。"),
    ]),
    ("瀏覽器模式", [
        ("web_stuck", "Gemini 卡住",
         "送出後超過 10 分鐘沒有回應，開新對話重送一次仍沒有回應。\n"
         "重試＝暫時跳過這一話、放進待補翻列表，下一話翻譯成功後再補翻。"),
        ("web_censored", "回覆被換成拒絕語",
         "生成到一半，整段回覆被伺服器換成「大規模言語モデルとして…対応できません」\n"
         "之類的罐頭拒絕語或極短回覆。送出的內容本身正常也會隨機發生——\n"
         "這是 Google 端的輸出過濾，程式端無法關閉。\n"
         "跳過這一話＝原本的行為：記入失敗清單，直接翻下一話。\n"
         "稍後重試＝這一話不存檔、開新對話，加入待補翻列表之後再重翻；\n"
         "同一話補翻 3 次仍被擋就照「跳過這一話」處理。"),
    ]),
    ("兩種模式", [
        ("reply_format", "回覆格式不符",
         "AI 不理會 prompt，回來的不是「ID|譯文」而是別的東西——最常見的是\n"
         "整篇內容摘要（「やる夫スレのログデータですね。登場人物…」）。\n"
         "這種回覆一行也替換不到，會存出一份沒翻譯的檔案，所以一律不存檔。\n"
         "判定：回覆中符合「ID|譯文」的行數不到一半。\n"
         "稍後重試＝排進待補翻列表，等下一話翻譯成功後再補翻這一話（預設）。\n"
         "跳過這一話＝記入失敗清單，直接翻下一話。"),
        ("reply_lines", "譯文行數少太多",
         "格式對，但 AI 只翻了一部分——送出 100 行、回來只有 60 行之類。\n"
         "沒回來的那些行會留著原文，所以同樣視為翻譯失敗、不存檔。\n"
         "判定：譯文的 ID 行數不到送出行數的 80%。\n"
         "稍後重試＝排進待補翻列表，等下一話翻譯成功後再補翻這一話（預設）。\n"
         "跳過這一話＝記入失敗清單，直接翻下一話。"),
        ("reply_japanese", "譯文殘留大量日文／英文",
         "格式、行數都對，但有一部分行 AI 沒翻、原樣留著日文；或 AI 整段翻成了英文。\n"
         "判定：譯文中平假名佔文字的比例超過 30%（正常譯文通常在 8% 以下，大約一半的行\n"
         "沒翻才會超過）。只看平假名，刻意保留的片假名角色名、招式名不算。\n"
         "英文：譯文中英文字母佔文字的比例超過 40%（正常譯文最高約 36%，整段英文接近 100%）。\n"
         "寧可漏抓也不誤擋，漏掉的請手動重翻。\n"
         "稍後重試＝排進待補翻列表，等下一話翻譯成功後再補翻這一話（預設）。\n"
         "跳過這一話＝記入失敗清單，直接翻下一話。"),
        ("reply_ids", "譯文行號對不上",
         "Gemini 偶爾把「上一段」的譯文再回一次：整段換成上一段的譯文，或上一段接在\n"
         "這段前面。行數看起來正常，但替換後會存出套錯話的檔案。\n"
         "判定：送出的行號只有不到 80% 出現在譯文裡，或譯文有超過 30% 的行不屬於這段\n"
         "（原文沒有或重複的行號）。\n"
         "稍後重試＝排進待補翻列表，等下一話翻譯成功後再補翻這一話（預設）。\n"
         "跳過這一話＝記入失敗清單，直接翻下一話。"),
        ("fetch_fail", "抓取網頁失敗",
         "讀取作品網頁時連線失敗或 HTTP 錯誤（解析失敗、找不到內文不在此列）。\n"
         "重試＝每 90 秒重抓一次，最多 10 次；仍失敗才中斷（不知道下一話，無法跳過）。"),
    ]),
]

# API 供應商選項：(顯示文字, 內部值)；順序沿用 API_PROVIDERS 宣告順序。
_PROVIDER_OPTIONS: list[tuple[str, str]] = [
    (meta["label"], pid) for pid, meta in API_PROVIDERS.items()
]


def _provider_models(provider: str) -> list[str]:
    """回傳供應商的模型建議清單；gemini 用 gemini_api.API_MODELS。"""
    if provider == "gemini":
        return list(API_MODELS)
    return list(API_PROVIDERS.get(provider, {}).get("models", []))

# 自動產生、不能手動修改的欄位（自動模式的檔名、作品資料夾）：刻意挑可辨識的
# 中灰底色與可編輯欄位（白底）作視覺區隔，避免誤以為可以編輯。
_READONLY_FIELD_QSS = (
    "QLineEdit { background:#d6d8db; color:#343a40; border:1px solid #adb5bd; }"
    "QLineEdit:disabled { background:#e9ecef; color:#adb5bd;"
    " border:1px solid #dee2e6; }")

# 起始網址等欄位變動後，等使用者停手這麼久才重算檔名／作品資料夾（毫秒）。
_REFRESH_DEBOUNCE_MS = 600

# 翻譯方式切換鈕樣式：選中（藍底）／未選中（灰底）
_BACKEND_BTN_SEL = (
    "QPushButton { background:#0d6efd; color:white; padding:6px 16px;"
    " border:none; border-radius:4px; }"
    "QPushButton:disabled { background:#6c757d; color:#ced4da; }")
_BACKEND_BTN_UNSEL = (
    "QPushButton { background:#e9ecef; color:#495057; padding:6px 16px;"
    " border:1px solid #ced4da; border-radius:4px; }"
    "QPushButton:hover { background:#dee2e6; }"
    "QPushButton:disabled { background:#f1f3f5; color:#adb5bd; }")


# (顯示文字, 內部值)；內部值需與 aa_tool.gemini_web.model_matches 一致。
_MODEL_OPTIONS: list[tuple[str, str]] = [
    ("Neon", "neon"),           # v3.35 取代 Pro（Gemini 選單的 3.1 Pro 換成 4 Neon／Deeper analysis）
    ("Helium（氦）", "helium"),  # v3.62 取代 Hydrogen（選單「全天候貼心協助／氦」）；Flash-Lite 已從選單消失
    ("不檢查（任何模型都接受）", "any"),
]


def _font(size: int = 12, bold: bool = False) -> QFont:
    f = QFont("Microsoft JhengHei", size)
    if bold:
        f.setBold(True)
    return f


def _btn(text: str, color: str, hover: str, *, width: int = 0) -> QPushButton:
    b = QPushButton(text)
    b.setStyleSheet(
        f"QPushButton {{ background:{color}; color:white;"
        f" padding:6px 14px; border:none; border-radius:4px; }}"
        f"QPushButton:hover {{ background:{hover}; }}"
        f"QPushButton:disabled {{ background:#6c757d; color:#ced4da; }}"
    )
    if width:
        b.setMinimumWidth(width)
    b.setFont(_font(12, bold=True))
    return b


class AutoTranslatePanel(QWidget):
    """連續多話自動翻譯設定＋Log 面板。"""

    def __init__(self, main_window) -> None:
        super().__init__()
        self._main = main_window
        self._running = False
        self._manual_stop: threading.Event | None = None  # 手動測試瀏覽器開著時的關閉訊號
        self._loading = False   # _load_from_main 設值中：不要把半套值寫回主視窗
        self._build_ui()
        self._load_from_main()
        self._connect_persist()
        # ESC：連線設定浮層開著→關浮層；否則→返回首頁。
        # 用 WidgetWithChildren context，子欄位（QLineEdit / QPlainTextEdit）
        # 有焦點時 ESC 也能觸發。
        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self._on_escape)

    def _on_escape(self) -> None:
        if self._conn_panel.isVisible():
            self._conn_panel.hide()
        else:
            self._main.show_translate_panel()

    # ── UI ──

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        # 左 2/3：上＝設定、下＝進度一覽；右 1/3：執行 Log（佔滿整個高度）
        main_split = QSplitter(Qt.Orientation.Horizontal)
        main_split.setChildrenCollapsible(False)
        root.addWidget(main_split, 1)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        main_split.addWidget(splitter)

        # ── 上半：設定 ──
        top = QWidget()
        form = QFormLayout(top)
        form.setContentsMargins(4, 4, 4, 4)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)

        url_row = QWidget()
        url_hl = QHBoxLayout(url_row)
        url_hl.setContentsMargins(0, 0, 0, 0)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("起始話的網址（也可貼 rss.r401.net 的作者頁）")
        url_hl.addWidget(self.url_edit, 1)
        # 手動網址清單：關聯記事尚未支援的站台，可自行貼上整批網址（一行一個）。
        # 清單非空時整批完全照清單跑，本欄位（起始網址）本次忽略。
        self._url_list_text = ""
        self.btn_url_list = QPushButton("📋 網址清單")
        self.btn_url_list.setToolTip(
            "手動指定每一話的網址（一行一個）。" + chr(10) +
            "填了之後就不依關聯記事找下一話，改照清單順序跑，" + chr(10) +
            "適合關聯記事尚未支援的站台。清空即恢復原本行為。")
        self.btn_url_list.clicked.connect(self._open_url_list_dialog)
        url_hl.addWidget(self.btn_url_list)
        form.addRow("起始網址：", url_row)
        # 作者頁模式提示（起始網址是 rss.r401.net 作者頁時才顯示）
        self.author_hint = QLabel(
            "ℹ 作者頁：按開始後選擇作品，同名作品只留一個版本；"
            "作品名稱與標題過濾不使用，每部作品各存一個資料夾")
        self.author_hint.setWordWrap(True)
        self.author_hint.setStyleSheet("color:#6ea8fe;")
        self.author_hint.hide()
        form.addRow("", self.author_hint)
        self.url_edit.textChanged.connect(lambda _t: self._update_author_hint())

        count_row = QWidget()
        count_hl = QHBoxLayout(count_row)
        count_hl.setContentsMargins(0, 0, 0, 0)
        # 數字欄只放數字，單位／說明放欄位外（使用者要求：欄內夾文字不好改值）
        self.count_spin = QSpinBox()
        self.count_spin.setRange(1, 999)
        self.until_last = QCheckBox("翻譯到最後一話")
        self.until_last.toggled.connect(
            lambda chk: self.count_spin.setEnabled(not chk))
        count_hl.addWidget(self.count_spin)
        count_hl.addWidget(QLabel("話"))
        # 常用話數快捷鈕：設定話數並取消「翻譯到最後一話」（否則話數不會生效）
        self._count_quick_btns: list[QPushButton] = []
        for n in (1, 10):
            b = QPushButton(f"{n} 話")
            b.setToolTip(f"連續話數設為 {n} 話")
            b.clicked.connect(lambda _=False, v=n: self._set_count_quick(v))
            count_hl.addWidget(b)
            self._count_quick_btns.append(b)
        count_hl.addSpacing(8)
        count_hl.addWidget(self.until_last)
        count_hl.addStretch()
        form.addRow("連續話數：", count_row)

        # 標題過濾：讀到的頁面標題不含這段文字就跳過該話、讀下一話（不計話數）。
        # 不持久化——換作品時沿用舊值會把整批都跳過。
        self.title_filter_edit = QLineEdit()
        self.title_filter_edit.setPlaceholderText(
            "留空＝不過濾；填入後只翻標題含此文字的話")
        self.title_filter_edit.setToolTip(
            "讀取網址時讀到的標題若不含這段文字（不分大小寫），就跳過該話、讀下一話。\n"
            "・跳過的話不計入「連續話數」，也不存檔\n"
            "・連續多話（50 話）都不符就不再往下讀（先跑完補翻與循環翻譯），避免過濾文字打錯時一路抓到最後\n"
            "・直接比對文字，不是正則")
        # 「⤵ 作品名」：用與「作品資料夾」同一套規則（頁面標題去掉話數後的作品名
        # 主體）填進過濾欄——同一個作品的每一話標題都含作品名，拿它當過濾字最準，
        # 使用者不必自己從標題挑字。預設是按鈕（自動帶會讓「本來不想過濾」的批次
        # 突然被過濾）；要自動帶入另勾右邊的 title_auto_cb。
        self.btn_title_from_series = QPushButton("⤵ 作品名")
        self.btn_title_from_series.setToolTip(
            "用起始網址的頁面標題算出作品名稱（與「作品資料夾」同一套規則：\n"
            "去掉話數／第N話等尾碼後的主體），填進左邊的過濾欄。\n"
            "算不出來時會在狀態列提示。")
        self.btn_title_from_series.clicked.connect(self._fill_title_filter_from_series)
        title_row = QWidget()
        title_hl = QHBoxLayout(title_row)
        title_hl.setContentsMargins(0, 0, 0, 0)
        title_hl.setSpacing(6)
        title_hl.addWidget(self.title_filter_edit, 1)
        title_hl.addWidget(self.btn_title_from_series)
        self.title_auto_cb = QCheckBox("讀取網址時自動帶入")
        self.title_auto_cb.setToolTip(
            "勾選後，起始網址（或網址清單第一行）一換——例如從「網址讀取」讀了新的一話——\n"
            "就自動做一次「⤵ 作品名」，把作品名稱填進標題過濾欄。\n"
            "只在網址改變時帶入；改輸出資料夾等其他欄位不會蓋掉你手動改過的過濾文字。\n"
            "自動翻譯執行中不會變動。")
        self._title_auto_url = ""   # 上次自動帶入時的網址（同一個網址不重帶）
        title_hl.addWidget(self.title_auto_cb)
        # 勾上當下就對目前的網址帶一次（不必等網址再換）
        self.title_auto_cb.toggled.connect(
            lambda chk: chk and self._auto_fill_title_filter(self._current_start_url()))
        form.addRow("標題過濾：", title_row)

        # 檔名：作品名稱與檔名預覽共用一列，依「自動填入作品名稱」設定切換
        # （_apply_title_mode）。手動模式＝可編輯的作品名稱＋右側灰字尾碼
        # （話數／同名序號／副檔名）；自動模式＝整個檔名由頁面標題產生，改顯示
        # 唯讀欄位。起始網址／清單／輸出資料夾／作品名稱變動時自動重算
        # （_schedule_refresh），不必另外按鈕。
        name_row = QWidget()
        name_hl = QHBoxLayout(name_row)
        name_hl.setContentsMargins(0, 0, 0, 0)
        name_hl.setSpacing(4)
        self.doc_title_edit = QLineEdit()
        self.doc_title_edit.setPlaceholderText("作品名稱（必填，作為檔名前綴）")
        self.doc_title_edit.setToolTip(
            "檔名＝{作品名稱}_{偵測到的話數}.html，右側灰字為起始網址這一話\n"
            "實際會接上的部分（同名衝突時自動加 -2、-3 等序號）。")
        self.doc_title_edit.textChanged.connect(self._on_doc_title_changed)
        self.filename_suffix = QLabel("")
        self.filename_suffix.setStyleSheet("color:#6c757d;")
        self.filename_preview = QLineEdit()
        self.filename_preview.setReadOnly(True)
        self.filename_preview.setStyleSheet(_READONLY_FIELD_QSS)
        self.filename_preview.setToolTip(
            "已開啟「自動填入作品名稱」設定：檔名取自每話的頁面標題，不能手動修改。\n"
            "這裡顯示起始網址這一話實際會寫入的檔名（同名衝突時自動加 -2、-3 等序號）。")
        name_hl.addWidget(self.doc_title_edit, 1)
        name_hl.addWidget(self.filename_suffix)
        name_hl.addWidget(self.filename_preview, 1)
        # 自動產生編號：整批結束後依投稿日期替作品資料夾的檔名加上閱讀順序編號
        # （reading_order，與首頁「整理順序」同一套），番外／幕間也排在正確位置。
        self.auto_number_cb = QCheckBox("自動產生編號")
        self.auto_number_cb.setToolTip(
            "整批結束後，依每個檔案內文第一個投稿標頭的日期（作者發表順序），\n"
            "替作品資料夾裡的檔名加上 001_、002_… 編號，沒有話數的番外／幕間也會排在正確位置。\n"
            "・只在有勾「依照標題過濾建立資料夾」、實際存進作品資料夾時才編號\n"
            "  （輸出資料夾本身可能混著別的作品）\n"
            "・已編號的檔案仍算「已存在同名檔」，不會重翻\n"
            "・與首頁「整理順序」相同，之後新增的話會重新編號")
        name_hl.addWidget(self.auto_number_cb)
        # 手動整理順序（與自動產生編號同一套）：對已翻好的作品資料夾補編號用
        self.btn_reorder = QPushButton("整理順序…")
        self.btn_reorder.setToolTip(
            "選一個作品資料夾，依每個檔案內文第一個投稿標頭的日期（作者發表順序）\n"
            "替檔名加上 001_、002_… 編號，沒有話數的番外／幕間也會排在正確位置。\n"
            "改名前會先列出新順序確認；重跑會先去掉舊編號再重編。")
        self.btn_reorder.clicked.connect(self._on_reorder_clicked)
        name_hl.addWidget(self.btn_reorder)
        form.addRow("檔名：", name_row)

        out_row = QWidget()
        out_hl = QHBoxLayout(out_row)
        out_hl.setContentsMargins(0, 0, 0, 0)
        self.out_edit = QLineEdit()
        self.out_edit.setPlaceholderText("輸出 HTML 的資料夾")
        # 輸出資料夾即時持久化：手動輸入完成（失焦／Enter）也記住，不必等按「開始」。
        self.out_edit.editingFinished.connect(self._persist_out_dir)
        # 同名序號（-2／-3）看輸出資料夾裡有沒有同名檔，換資料夾要重算
        self.out_edit.textChanged.connect(lambda _t: self._schedule_refresh())
        # 作品資料夾「已存在」提示看的是輸出資料夾底下，換資料夾立即重判
        self.out_edit.textChanged.connect(lambda _t: self._update_series_exists())
        btn_browse = QPushButton("瀏覽…")
        btn_browse.clicked.connect(self._browse_out_dir)
        self.btn_browse_out = btn_browse   # 手機遠端控制台改用手機上的資料夾瀏覽
        out_hl.addWidget(self.out_edit, 1)
        out_hl.addWidget(btn_browse)
        form.addRow("輸出資料夾：", out_row)

        # 依標題過濾分資料夾：勾選後在輸出資料夾底下開一層子資料夾，名稱＝標題過濾
        # 文字（同一作品各話標題都含它）；過濾留空時退回舊規則（頁面標題去掉話數／
        # 手動模式的作品名稱）。名稱整批只算一次，故不會一話一個資料夾。
        self.group_by_series_cb = QCheckBox("依照標題過濾建立資料夾")
        self.group_by_series_cb.setToolTip(
            "勾選後在輸出資料夾底下開一層子資料夾，本批各話都存進去。\n"
            "・資料夾名＝上面「標題過濾」的文字，改過濾文字右邊預覽立即跟著變\n"
            "・標題過濾留空時 → 自動填入作品名稱模式用頁面標題去掉話數後的作品名，\n"
            "  手動模式用檔名欄的作品名稱\n"
            "・資料夾名整批只決定一次，不會每話開一個資料夾\n"
            "・同名資料夾已存在就直接放進去，不另外建新的")
        self.group_by_series_cb.toggled.connect(
            lambda _c: self._set_series_row_enabled(not self._running))
        # 勾選與否決定存進輸出資料夾還是作品子資料夾，同名序號要重算
        self.group_by_series_cb.toggled.connect(lambda _c: self._schedule_refresh())

        # 作品資料夾名預覽（唯讀，放在勾選框右邊；沒勾時不建資料夾，整個隱藏）
        self.series_folder_edit = QLineEdit()
        self.series_folder_edit.setReadOnly(True)
        self.series_folder_edit.setStyleSheet(_READONLY_FIELD_QSS)
        self.series_folder_edit.setToolTip(
            "本批實際會使用的作品資料夾名稱（輸出資料夾底下的一層），不能手動修改。\n"
            "・有標題過濾 → 等於標題過濾文字\n"
            "・標題過濾留空 → 手動模式等於作品名稱；自動填入作品名稱模式為頁面標題去掉話數後的作品名")
        self._series_folder_value = ""  # 開始時帶給協調器的有效名稱（_apply_series_folder）
        # 不看標題過濾時的名稱與顯示文字（頁面標題推算／手動模式作品名稱）
        self._computed_series: tuple[str, str | None] = ("", None)
        # 右側提示：輸出資料夾底下是否已有同名資料夾（已存在就直接放進去）
        self.series_exists_label = QLabel("")
        series_row = QWidget()
        series_hl = QHBoxLayout(series_row)
        series_hl.setContentsMargins(0, 0, 0, 0)
        series_hl.setSpacing(6)
        series_hl.addWidget(self.group_by_series_cb)
        series_hl.addWidget(self.series_folder_edit, 1)
        series_hl.addWidget(self.series_exists_label)
        form.addRow("", series_row)
        # 改標題過濾 → 資料夾名立即跟著變；同名序號（看子資料夾）延遲重算
        self.title_filter_edit.textChanged.connect(lambda _t: self._apply_series_folder())
        self.title_filter_edit.textChanged.connect(
            lambda _t: self.group_by_series_cb.isChecked() and self._schedule_refresh())

        # 起始網址等欄位變動後延遲一下再重算檔名／作品資料夾（連續輸入只算一次）
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(_REFRESH_DEBOUNCE_MS)
        self._refresh_timer.timeout.connect(self._refresh_previews)
        self._preview_gen = 0      # 重算世代；背景結果回來時不是最新一次就丟掉
        self._title_auto = False   # 目前是否為「自動填入作品名稱」模式（_apply_title_mode）
        self._previewed_url = ""  # 最近一次成功算出檔名的網址（換網址才顯示讀取中）
        self.url_edit.textChanged.connect(lambda _t: self._schedule_refresh())

        self.skip_existing_cb = QCheckBox("已存在同名檔則跳過（重跑時略過已完成的話）")
        self.skip_existing_cb.setToolTip(
            "翻譯前先算好這一話的檔名，若輸出資料夾已有同名檔（不計 -2／-3 序號）\n"
            "就跳過該話、直接翻下一話。適合批次中斷後重跑、略過已翻好的話並省 API 額度。\n"
            "關閉時維持原行為：同名一律加 -2／-3 序號另存新檔。")
        form.addRow("", self.skip_existing_cb)

        # 加入翻譯 ↔ 替換翻譯：對應主畫面兩顆按鈕（自動翻譯一律直接存檔、不進編輯器）
        self.append_mode_cb = QCheckBox("加入翻譯（保留原文，翻譯附在原文之後）")
        self.append_mode_cb.setToolTip(
            "對應主畫面兩顆按鈕：\n"
            "  勾選 → 「加入翻譯」：保留原文，翻譯附加在原文之後。\n"
            "  取消 → 「替換翻譯」：以翻譯取代原文（預設，維持原行為）。\n"
            "兩種都直接存檔、不進編輯器。")
        form.addRow("", self.append_mode_cb)

        # 翻譯方式（瀏覽器／API）——兩顆切換鈕，被選中的以顏色提示；常用切換放主頁
        self._backend = "browser"
        self._backend_btns: dict[str, QPushButton] = {}
        bk_row = QWidget()
        bk_hl = QHBoxLayout(bk_row)
        bk_hl.setContentsMargins(0, 0, 0, 0)
        bk_hl.setSpacing(6)
        for label, value in _BACKEND_OPTIONS:
            b = QPushButton(label)
            b.setMinimumWidth(84)
            b.setFont(_font(11, bold=True))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, v=value: self._on_backend_clicked(v))
            if value == "hybrid":
                b.setToolTip(
                    "優先用瀏覽器翻譯；瀏覽器要求的模型額度用完時，改用連線設定裡的 API 繼續翻。\n"
                    "瀏覽器的模型選單會寫幾點恢復——記下那個時間，到了就開新對話切回瀏覽器\n"
                    "（讀不到時間就每 20 分鐘試一次）。API 也用完時，等到瀏覽器恢復再接著翻。\n"
                    "需要 Gemini 網址與 API 金鑰都設定好。")
            self._backend_btns[value] = b
            bk_hl.addWidget(b)
        # 送出方式（只在瀏覽器模式顯示）：某些時段 Gemini 會擋「程式產生的點擊／按鍵」，
        # 實測只把點擊換成真實滑鼠仍會被擋（v3.01 移除「滑鼠點擊」），擬人操作不會。
        # 常需要切換，所以放主頁、用按鈕。
        self._send_method = "program"
        self._send_btns: dict[str, QPushButton] = {}
        self._send_row = QWidget()
        sd_hl = QHBoxLayout(self._send_row)
        sd_hl.setContentsMargins(16, 0, 0, 0)
        sd_hl.setSpacing(6)
        sd_hl.addWidget(QLabel("送出："))
        send_tip = (
            "按送出鈕的方式（只有瀏覽器模式有）：\n"
            "・程式送出：原本的做法，完全不影響你使用電腦。某些時段 Gemini 會把程式送出的\n"
            "  訊息一律回「我是語言模型，幫不上忙」，這時改用擬人操作\n"
            "・擬人操作：點輸入框、貼上、點送出全部用真實滑鼠／鍵盤，並比照真人：\n"
            "  滑鼠沿曲線移動、停一下再按，各步之間隨機停頓，新對話載入後與上一則回覆後\n"
            "  都會先等幾秒（等待時不佔用滑鼠）。整段做完才把原本的視窗還原。\n"
            "  每次送出會佔用滑鼠與前景約 4～7 秒（新對話第一則再多幾秒），這段時間別用電腦；\n"
            "  不論「填入方式」選什麼，都用系統鍵盤貼上（失敗才改逐字填入）。")
        for label, value in (("程式送出", "program"), ("擬人操作", "human")):
            b = QPushButton(label)
            b.setMinimumWidth(84)
            b.setFont(_font(11, bold=True))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(send_tip)
            b.clicked.connect(lambda _=False, v=value: self._on_send_method_clicked(v))
            self._send_btns[value] = b
            sd_hl.addWidget(b)
        bk_hl.addWidget(self._send_row)
        bk_hl.addStretch()
        form.addRow("翻譯方式：", bk_row)

        # 循環翻譯：新的話都跑完後，把本批「翻譯失敗而跳過」的話重翻，直到成功比率達標
        loop_row = QWidget()
        loop_hl = QHBoxLayout(loop_row)
        loop_hl.setContentsMargins(0, 0, 0, 0)
        self.loop_cb = QCheckBox("循環翻譯：成功率")
        self.loop_cb.setToolTip(
            "勾選後，這批新的話都跑完時，把過程中因翻譯失敗而跳過的話\n"
            "（疑似被審查、疑似未翻譯、回覆無法使用、檔案過小、譯文關鍵字「跳過」）\n"
            "重新翻譯，一輪輪循環，直到「成功話數 ÷ 本批話數」達到右邊的比率。\n"
            "・已存在同名檔而跳過的話算成功\n"
            "・標題過濾跳過的話、沒有可翻文字（純 AA）的話、API 回應被截斷的話不會重翻\n"
            "・連續右邊設定的輪數都沒有任何一話翻成功就停止循環（0＝不限，達標才停）\n"
            "・會中斷整批的狀況（額度上限、按停止、未預期錯誤…）照樣中斷")
        loop_hl.addWidget(self.loop_cb)
        self.loop_ratio_spin = QSpinBox()
        self.loop_ratio_spin.setRange(1, 100)
        self.loop_ratio_spin.setValue(100)
        self.loop_ratio_spin.setToolTip("成功話數 ÷ 本批話數（已存在同名檔而跳過的也算成功）")
        self.loop_cb.toggled.connect(self.loop_ratio_spin.setEnabled)
        loop_hl.addWidget(self.loop_ratio_spin)
        loop_hl.addWidget(QLabel("%，連續"))
        # 某一話每次都被擋時，沒有這個上限會一直重送到按停止（放著跑會白燒額度）
        idle_tip = ("一輪＝把跳過的話全部重翻一次。連續這麼多輪都沒有任何一話翻成功，\n"
                    "就停止循環（剩下的話記為失敗）。設 0＝不限，一直循環到成功率達標或按停止。")
        self.loop_idle_spin = QSpinBox()
        self.loop_idle_spin.setRange(0, 99)
        self.loop_idle_spin.setValue(3)
        self.loop_idle_spin.setToolTip(idle_tip)
        self.loop_cb.toggled.connect(self.loop_idle_spin.setEnabled)
        loop_hl.addWidget(self.loop_idle_spin)
        idle_lbl = QLabel("輪無進展就停")
        idle_lbl.setToolTip(idle_tip)
        loop_hl.addWidget(idle_lbl)
        loop_hl.addStretch()
        form.addRow("", loop_row)

        # 替換過濾詞：送給 AI 前把清單裡的詞換成 ○（兩種翻譯方式都適用）
        mask_row = QWidget()
        mask_hl = QHBoxLayout(mask_row)
        mask_hl.setContentsMargins(0, 0, 0, 0)
        self.mask_words_cb = QCheckBox("替換過濾詞（送出前把關鍵字換成 ○）")
        self.mask_words_cb.setToolTip(
            "勾選後，提取結果送給 AI 前，會把「過濾詞清單」裡的詞換成 ○（每個字一個 ○），\n"
            "降低整段被 AI 審查擋下的機率。\n"
            "・只影響送給 AI 的文字；存檔的譯文中，這些詞會以 ○ 呈現\n"
            "・清單一行一個詞（直接比對文字，不是正則）")
        mask_hl.addWidget(self.mask_words_cb)
        self._mask_word_list_text = ""
        self.btn_mask_list = QPushButton("📝 過濾詞清單")
        self.btn_mask_list.setToolTip("編輯要換成 ○ 的關鍵字（一行一個）")
        self.btn_mask_list.clicked.connect(self._open_mask_list_dialog)
        mask_hl.addWidget(self.btn_mask_list)
        mask_hl.addStretch()
        form.addRow("", mask_row)

        # 譯文關鍵字檢查：譯文出現關鍵字時，依各詞設定暫停／停止／跳過（兩種翻譯方式都適用）
        kw_row = QWidget()
        kw_hl = QHBoxLayout(kw_row)
        kw_hl.setContentsMargins(0, 0, 0, 0)
        self.output_kw_cb = QCheckBox("譯文關鍵字檢查（出現時暫停／停止／跳過）")
        self.output_kw_cb.setToolTip(
            "勾選後，每一話翻譯回來的譯文若出現「關鍵字設定」裡的詞，依該詞設定的動作處理：\n"
            "・暫停：照常存檔後原地暫停，按上方橫幅的「▶ 繼續」才翻下一話\n"
            "・停止：這一話不存檔，結束整批（起始網址會回填這一話）\n"
            "・跳過：這一話不存檔，列入失敗清單，繼續翻下一話\n"
            "同一話同時命中多種動作時：停止 > 跳過 > 暫停。直接比對文字，不是正則。")
        kw_hl.addWidget(self.output_kw_cb)
        self._output_kw_rules: list[dict] = []
        self.btn_output_kw = QPushButton("📝 關鍵字設定")
        self.btn_output_kw.setToolTip("設定要檢查的關鍵字，以及各自要暫停／停止／跳過")
        self.btn_output_kw.clicked.connect(self._open_output_kw_dialog)
        kw_hl.addWidget(self.btn_output_kw)
        kw_hl.addStretch()
        form.addRow("", kw_row)

        # 動作按鈕列
        btn_row = QWidget()
        btn_hl = QHBoxLayout(btn_row)
        btn_hl.setContentsMargins(0, 4, 0, 0)
        self.btn_start = _btn("▶ 開始自動翻譯", "#d63384", "#b02a6f", width=140)
        self.btn_start.clicked.connect(self._on_start)
        btn_hl.addWidget(self.btn_start)
        self.btn_stop = _btn("■ 停止", "#dc3545", "#b02a37", width=80)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._on_stop)
        btn_hl.addWidget(self.btn_stop)
        self.btn_force_stop = _btn("⏏ 強制停止", "#6c1a2c", "#4d1320", width=100)
        self.btn_force_stop.setToolTip(
            "不等當前動作，立即結束自動翻譯：正在翻的這一話直接捨棄（不存檔），"
            "已完成的話不受影響")
        self.btn_force_stop.setEnabled(False)
        self.btn_force_stop.clicked.connect(self._on_force_stop)
        btn_hl.addWidget(self.btn_force_stop)
        # 手機遠端控制台（aa_remote_mirror_qt）有自己的開始／停止鈕與 Log，不重複鏡像
        for _b in (self.btn_start, self.btn_stop, self.btn_force_stop):
            _b.setProperty("remoteSkip", True)
        btn_clear = _btn("清空 Log", "#6c757d", "#5a6268", width=80)
        btn_clear.clicked.connect(self._clear_log)
        btn_hl.addWidget(btn_clear)
        # Debug Log：回報「瀏覽器卡住／逾時」這類開發端重現不出來的問題用
        btn_hl.addSpacing(12)
        self.debug_log_cb = QCheckBox("產生 Debug Log")
        self.debug_log_cb.setToolTip(
            "勾選後，每次執行會在設定資料夾的 debug_logs 產生一份詳細記錄檔，\n"
            "回報問題時把它（和同名的截圖）附上：\n"
            "・每一步的時間點與耗時（開 Gemini 頁面、填字、送出、等回覆…）\n"
            "・頁面健康度（回應延遲、元素數量、記憶體）與系統可用記憶體\n"
            "・瀏覽器崩潰、頁面錯誤、被導向等事件\n"
            "・錯誤的完整訊息與當下畫面截圖\n"
            "不含 API 金鑰，也不含原文／譯文全文（只記行數與長度）。只保留最新 20 份。")
        btn_hl.addWidget(self.debug_log_cb)
        btn_debug_dir = QPushButton("📂")
        btn_debug_dir.setToolTip("開啟 Debug Log 資料夾")
        btn_debug_dir.setFixedWidth(32)
        btn_debug_dir.clicked.connect(self._open_debug_dir)
        btn_hl.addWidget(btn_debug_dir)
        # 手動測試瀏覽器（勾 Debug Log 才顯示）：用與自動翻譯相同的 profile／啟動參數
        # 開 Gemini 網址，讓使用者在同一個瀏覽器手動送訊息，對照被擋是瀏覽器還是自動操作的問題。
        self.btn_manual_browser = QPushButton("🧪 開啟測試瀏覽器")
        self.btn_manual_browser.setToolTip(
            "用與自動翻譯完全相同的瀏覽器（同一個登入資料、同樣的啟動參數）開啟 Gemini 網址，\n"
            "程式不做任何操作，讓你手動貼上、送出做對照：\n"
            "・手動送也會被擋 → 問題在瀏覽器本身\n"
            "・手動送不會被擋 → 問題在自動化的操作方式\n"
            "關掉瀏覽器視窗即結束。開著時不能開始自動翻譯（兩者共用登入資料，不能同時開）。")
        self.btn_manual_browser.clicked.connect(self._open_manual_browser)
        self.btn_manual_browser.setVisible(False)
        self.debug_log_cb.toggled.connect(self.btn_manual_browser.setVisible)
        btn_hl.addWidget(self.btn_manual_browser)
        btn_hl.addStretch()
        form.addRow(btn_row)

        splitter.addWidget(top)

        # ── 左下：本批進度一覽（當前／已完成／已跳過），由協調器的 on_event
        # 結構化事件驅動（MainWindow._start_auto_translate → on_translate_event）。
        # Log 是逐行流水帳，一長就看不出「翻到哪、哪幾話沒翻」，這裡一眼看完。
        status_col = self._build_status_column()
        status_col.setProperty("remoteSkip", True)   # 手機控制台另有狀態區
        splitter.addWidget(status_col)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([240, 480])

        # ── 右：執行 Log ──
        log_col = QWidget()
        log_col.setProperty("remoteSkip", True)
        lv = QVBoxLayout(log_col)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(4)
        log_head = QHBoxLayout()
        lbl = QLabel("執行 Log")
        lbl.setFont(_font(12, bold=True))
        log_head.addWidget(lbl)
        log_head.addStretch()
        btn_full_log = QPushButton("⤢ 完整 Log")
        btn_full_log.setToolTip("另開視窗顯示完整 Log（檔案寫出完整路徑，視窗較寬）")
        btn_full_log.clicked.connect(self._open_full_log)
        log_head.addWidget(btn_full_log)
        lv.addLayout(log_head)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QFont("Consolas", 10))
        self.log_view.setStyleSheet(
            "QPlainTextEdit { background:#1e1e1e; color:#dcdcdc;"
            " border:1px solid #3c3c3c; }")
        lv.addWidget(self.log_view, 1)
        main_split.addWidget(log_col)
        main_split.setStretchFactor(0, 2)
        main_split.setStretchFactor(1, 1)
        m = self._main
        main_split.setSizes(getattr(m, "_auto_translate_split_h", None) or [1200, 600])
        if getattr(m, "_auto_translate_split_v", None):
            splitter.setSizes(m._auto_translate_split_v)
        # 拖過分隔線就記住（只在使用者拖曳時觸發，視窗縮放不會）
        main_split.splitterMoved.connect(
            lambda *_: self._persist_split("_auto_translate_split_h", main_split))
        splitter.splitterMoved.connect(
            lambda *_: self._persist_split("_auto_translate_split_v", splitter))
        self._log_full: list[str] = []      # 完整 Log（含完整路徑），給「完整 Log」視窗
        self._full_log_view: QPlainTextEdit | None = None

        self._build_conn_panel()

    def _build_conn_panel(self) -> None:
        """連線設定浮層：翻譯方式／Gemini 網址／要求模型／換新對話次數／API 金鑰、模型、Prompt。

        作法比照網址讀取頁的「展開標題按鈕面板」——`self` 的浮層子元件，預設隱藏，
        由主視窗導覽列「⚙ 連線設定」鈕呼叫 :meth:`toggle_conn_panel` 開合。
        """
        self._conn_panel = QWidget(self)
        self._conn_panel.setObjectName("autoConnPanel")
        self._conn_panel.setStyleSheet(
            "#autoConnPanel { background:#f1f3f5; border:1px solid #adb5bd;"
            " border-radius:6px; }")
        self._conn_panel.hide()
        outer = QVBoxLayout(self._conn_panel)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border:none; background:transparent; }")
        outer.addWidget(scroll, 1)

        inner = QWidget()
        self._conn_inner = inner  # 供 _position_conn_panel 依內容高度收掉底部空白
        scroll.setWidget(inner)
        v = QVBoxLayout(inner)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(8)

        title = QLabel("連線設定")
        title.setFont(_font(15, bold=True))
        v.addWidget(title)

        form = QFormLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        v.addLayout(form)

        self.gem_edit = QLineEdit()
        self.gem_edit.setPlaceholderText("https://gemini.google.com/app（也可填 Gem 網址）")
        # v3.62：Gemini 網頁版已沒有 Gem（改用 Skill 等），欄位改名「Gemini 網址」；設定鍵仍是 gemini_gem_url
        form.addRow("Gemini 網址：", self.gem_edit)

        # v3.62：原名「瀏覽器模式使用 Gem（不發送 Prompt 2）」；網頁版已沒有 Gem，只改文字、行為不變
        # （設定鍵仍是 browser_use_gem，勾選＝不送 Prompt 2）
        self.use_gem_cb = QCheckBox("瀏覽器模式不發送 Prompt 2")
        self.use_gem_cb.setToolTip(
            "本核取框只影響「翻譯 Prompt 2」在瀏覽器模式是否送出：\n"
            "  勾選 → 不送出 Prompt 2（翻譯指令已設定在 Gemini 網頁端，例如 Skill、Gem 時勾選）。\n"
            "  取消勾選 → 附加 Prompt 2 在每個新對話第一則訊息的開頭。\n"
            "「翻譯 Prompt 1」在瀏覽器模式『一律不送』，不受此選項影響。\n"
            "API 模式一律會送出 Prompt 1＋Prompt 2，不受此選項影響。")
        form.addRow("", self.use_gem_cb)

        self.model_combo = QComboBox()
        for label, value in _MODEL_OPTIONS:
            self.model_combo.addItem(label, value)
        self.model_combo.setToolTip(
            "若偵測到 Gemini 目前使用的模型與此不符，整批自動中止。\n"
            "讀不到模型字串時不會阻擋（會在 Log 顯示警告，請自行於瀏覽器確認）。")
        form.addRow("要求模型：", self.model_combo)

        # 延伸思考（模型選單裡的開關）：每個新對話依勾選與否開／關
        from aa_tool.gemini_web import THINKING_LEVELS
        self.thinking_combo = QComboBox()
        self.thinking_combo.addItem("不調整（維持 Gemini 目前設定）", "")
        for value, label in THINKING_LEVELS.items():
            self.thinking_combo.addItem(label, value)
        self.thinking_combo.setToolTip(
            "瀏覽器模式：每次開新對話時，把 Gemini 模型選單裡的思考程度\n"
            "（低／中等／高）調成這裡選的值。程度越高回覆越慢、也越耗額度。\n"
            "目前模型沒有這個選項或切換失敗時，只在 Log 提醒、不中斷翻譯。")
        form.addRow("思考程度：", self.thinking_combo)

        self.max_session_spin = QSpinBox()
        self.max_session_spin.setRange(1, 99)
        self.max_session_spin.setSuffix(" 次")
        self.max_session_spin.setToolTip(
            "同一對話內最多送幾次給 Gemini，達上限自動開新對話。\n"
            "目的：避免單一對話累積太多上下文使翻譯品質下降。")
        form.addRow("每 N 次送出後換新對話：", self.max_session_spin)

        # 填入方式：逐字填入在「已有回覆的對話頁」長文會很慢（實測 20～26 秒，慢機器逾時）
        from aa_tool.gemini_web import INPUT_METHODS
        self.input_method_combo = QComboBox()
        for value, label in INPUT_METHODS.items():
            self.input_method_combo.addItem(label, value)
        self.input_method_combo.setToolTip(
            "把原文放進 Gemini 輸入框的方式：\n"
            "・逐字填入：原本的做法。長文在已有回覆的對話裡很慢，電腦慢時可能逾時\n"
            "  （Log 出現 Locator.fill: Timeout 30000ms exceeded）\n"
            "・直接寫入編輯器：幾乎瞬間完成，不碰剪貼簿；Gemini 改版失效時自動改回逐字填入\n"
            "・剪貼簿貼上：幾乎瞬間完成；會先備份剪貼簿、貼完立刻還原\n"
            "  （剪貼簿原本是圖片等非文字內容時無法還原；貼上當下別同時複製東西）\n"
            "快速方式填完都會核對內容，不一致就改用逐字填入。\n"
            "只用於「程式送出」（全程在背景，不會把瀏覽器叫到前面）；\n"
            "「擬人操作」一律用系統鍵盤貼上，不看這個設定。")
        form.addRow("填入方式：", self.input_method_combo)

        # 擬人操作的滑鼠直接移動（v3.21）
        self.human_direct_cb = QCheckBox("滑鼠直接移動（不閒晃、移動較快）")
        self.human_direct_cb.setToolTip(
            "只影響「擬人操作」送出方式：\n"
            "・不勾：新對話第一則送出前，滑鼠會先在頁面隨意晃兩三下；每段移動約 0.2～0.9 秒\n"
            "・勾選：不閒晃，直接滑到輸入框、再滑到送出鈕點擊；每段移動約 0.15～0.5 秒\n"
            "移動仍是微彎的曲線、頭尾慢中間快，點擊前的停頓不變。")
        form.addRow("擬人操作：", self.human_direct_cb)

        self.min_lines_spin = QSpinBox()
        self.min_lines_spin.setRange(1, 9999)
        self.min_lines_spin.setSingleStep(10)
        self.min_lines_spin.setSuffix(" 行")
        self.min_lines_spin.setToolTip(
            "讀到的內文少於這麼多行（不算空行）就當作沒讀成功（預設 100 行）：\n"
            "自動翻譯跳過該話、列入失敗清單；網址讀取不填入原文，只顯示提示。\n"
            "用來擋下網站不支援、只抓到片段的情況。小話、短篇被擋下時請調低；\n"
            "設成 1 等於不檢查（只擋完全沒有內文的）。\n"
            "瀏覽器與 API 模式都適用，翻譯執行中儲存的話，從下一話開始生效。")
        form.addRow("內文行數下限：", self.min_lines_spin)

        # 分隔線：上方為通用／瀏覽器設定，下方為 API 專屬設定
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        sep.setStyleSheet("color:#adb5bd;")
        form.addRow(sep)

        self._conn_form = form  # 供切換供應商時隱藏「自定義端點」列
        # 每供應商在本次面板開啟期間的暫存（切供應商即互換，儲存時一併寫入）
        self._provider_keys: dict[str, list[str]] = {}
        self._provider_models: dict[str, str] = {}
        self._provider_thinking: dict[str, str] = {}
        self._provider_switch: dict[str, str] = {}
        self._cur_provider = "gemini"

        self.api_provider_combo = QComboBox()
        for label, value in _PROVIDER_OPTIONS:
            self.api_provider_combo.addItem(label, value)
        self.api_provider_combo.setToolTip(
            "選擇 API 供應商。各供應商的金鑰、模型分開記住，切換不互相覆蓋。\n"
            "OpenAI／DeepSeek／GLM／自定義走 OpenAI 相容端點；Claude 走 Anthropic 端點。")
        self.api_provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form.addRow("API 供應商：", self.api_provider_combo)

        self.api_model_combo = QComboBox()
        self.api_model_combo.setEditable(True)  # 允許自行輸入其他 model id
        self.api_model_combo.setToolTip(
            "下拉為常見建議值，亦可直接輸入其他 model id（如新推出的型號）。")
        form.addRow("API 模型：", self.api_model_combo)

        # 思考程度（v3.16）：可自行輸入；空白＝不送、用模型預設。各供應商分開記住。
        self.api_thinking_combo = QComboBox()
        self.api_thinking_combo.setEditable(True)
        self.api_thinking_combo.lineEdit().setPlaceholderText("留空＝模型預設")
        self.api_thinking_combo.setToolTip(
            "API 的思考程度，留空＝不送、用模型自己的預設。下拉為該供應商常見的值，\n"
            "也可直接輸入其他值（原樣送出）。各供應商分開記住。\n"
            "  • Gemini：thinkingLevel（minimal／low／medium／high／xhigh；\n"
            "    各型號不同，例：gemini-3.8-flash 不收 minimal；\n"
            "    gemini-helium 收 minimal／low／medium／high（預設）／xhigh；\n"
            "    gemini-4-hydrogen 收 low／medium／high（預設）／xhigh、不收 minimal）\n"
            "  • OpenAI：reasoning_effort（none＝不推理／low／medium／high／xhigh）\n"
            "  • Claude：effort（low／medium／high／xhigh／max；Haiku 4.5 不支援）\n"
            "  • DeepSeek：reasoning_effort（low／high／max）\n"
            "  • GLM：reasoning_effort（glm-5.3 只收 low／high／max，預設 max）\n"
            "  • 自定義：reasoning_effort\n"
            "填了該模型不支援的值，API 會回錯誤，Log 會顯示錯誤訊息。")
        form.addRow("思考程度：", self.api_thinking_combo)

        # 思考開關（v3.17）：只有開關是獨立欄位的供應商可用，各供應商分開記住
        self.api_thinking_switch_combo = QComboBox()
        self.api_thinking_switch_combo.addItem("不指定（模型預設）", "")
        self.api_thinking_switch_combo.addItem("開", "on")
        self.api_thinking_switch_combo.addItem("關", "off")
        self.api_thinking_switch_combo.setToolTip(
            "思考的開關，跟「思考程度」是分開送的欄位。不指定＝不送、用模型預設（多半是開）。\n"
            "  • DeepSeek／GLM／自定義：thinking.type＝enabled／disabled\n"
            "  • Claude：thinking.type＝adaptive／disabled\n"
            "有些模型不能關（glm-5.3、Claude Sonnet 5.5／Opus 5.5／Fable 5.1），選「關」會回錯誤；\n"
            "Claude Haiku 5.5、Opus 5 在 effort 為 xhigh／max 時也不能關。\n"
            "OpenAI、Gemini 沒有獨立開關：OpenAI 在思考程度填 none 即關閉，\n"
            "Gemini 3 系列不能完全關閉（最低 minimal／low）。")
        form.addRow("思考開關：", self.api_thinking_switch_combo)

        self.api_base_url_edit = QLineEdit()
        self.api_base_url_edit.setPlaceholderText(
            "自定義 OpenAI 相容端點，例：https://openrouter.ai/api/v1")
        self.api_base_url_edit.setToolTip(
            "僅「自定義」供應商需填；需為 OpenAI 相容端點（會呼叫 {base_url}/chat/completions）。")
        form.addRow("自定義端點：", self.api_base_url_edit)

        # 自定義額外參數（v3.17）：給欄位名稱和 OpenAI／DeepSeek 不同的相容端點
        self.api_extra_body_edit = QLineEdit()
        self.api_extra_body_edit.setPlaceholderText(
            '選填，JSON 物件，例：{"enable_thinking": false}')
        self.api_extra_body_edit.setToolTip(
            "僅「自定義」供應商使用：JSON 物件，會合併進每次請求的 body（同名欄位以這裡為準）。\n"
            "端點的思考參數名稱不是 reasoning_effort／thinking.type 時填在這裡，例如：\n"
            '  {"enable_thinking": false}\n'
            '  {"chat_template_kwargs": {"enable_thinking": false}}\n'
            "格式錯誤時開始翻譯會直接中斷並顯示原因。")
        form.addRow("額外參數：", self.api_extra_body_edit)

        self.api_keys_edit = QPlainTextEdit()
        self.api_keys_edit.setProperty("remoteSkip", True)   # 金鑰一律不經手機遠端控制台
        self.api_keys_edit.setPlaceholderText(
            "每行一把 API 金鑰；多把會輪流送出請求（各供應商分開記住）")
        self.api_keys_edit.setFixedHeight(90)
        # 金鑰加密與儲存說明改放此欄位的浮動提示（滑過顯示）
        self.api_keys_edit.setToolTip(
            "🔒 金鑰以 Windows DPAPI 加密存於 aa_api_keys.dat" if secure_store.is_real_encryption()
            else "⚠️ 非 Windows：金鑰僅 base64 混淆儲存，安全性較低")
        form.addRow("API 金鑰：", self.api_keys_edit)

        self.api_timeout_spin = QSpinBox()
        self.api_timeout_spin.setRange(30, 3600)
        self.api_timeout_spin.setSingleStep(30)
        self.api_timeout_spin.setSuffix(" 秒")
        self.api_timeout_spin.setToolTip(
            "單次 API 請求最多等多久才判定失敗（預設 600 秒）。\n"
            "逾時會自動等待後重試（與伺服器忙碌相同）；但若 Log 每次都出現\n"
            "「API 回應逾時」→ 代表這一話太長、模型跑不完，請把此值調高。\n"
            "慢速／長輸出的模型翻長篇 AA 時可能需要 1200 秒以上。")
        form.addRow("API 逾時：", self.api_timeout_spin)

        # 翻譯 Prompt（兩段）——區塊 1：僅 API 送出；區塊 2：API 送，瀏覽器於
        # 「瀏覽器模式不發送 Prompt 2」核取框未勾選時也送。
        self.api_only_prompt_edit = QPlainTextEdit()
        self.api_only_prompt_edit.setPlaceholderText(
            "（區塊 1）僅 API 模式送出。瀏覽器模式『永遠不送』此區塊。\n"
            "適合放：翻譯指令／角色設定（瀏覽器模式的這部分放在 Gemini 網頁端的 Skill 等設定裡）。")
        self.api_only_prompt_edit.setFixedHeight(120)
        form.addRow("翻譯 Prompt 1：", self.api_only_prompt_edit)

        self.api_prompt_edit = QPlainTextEdit()
        self.api_prompt_edit.setPlaceholderText(
            "（區塊 2）API 模式一律送出；瀏覽器模式僅在『瀏覽器模式不發送 Prompt 2』\n"
            "未勾選時送出（會附加在每個新對話的第一則訊息開頭）。\n"
            "適合放：兩種模式共用的補充指令／格式要求。")
        self.api_prompt_edit.setFixedHeight(120)
        form.addRow("翻譯 Prompt 2：", self.api_prompt_edit)

        # 進階設定：各種錯誤要中斷或重試（預設收合）
        self._build_error_policy_section(v)

        # 動作列
        btn_row = QWidget()
        bh = QHBoxLayout(btn_row)
        bh.setContentsMargins(0, 4, 0, 0)
        btn_save = _btn("💾 儲存連線設定", "#28a745", "#218838", width=140)
        btn_save.clicked.connect(self._save_conn_settings)
        bh.addWidget(btn_save)
        btn_close = _btn("← 關閉", "#6c757d", "#5a6268", width=80)
        btn_close.clicked.connect(self._conn_panel.hide)
        bh.addWidget(btn_close)
        bh.addStretch()
        v.addWidget(btn_row)

    def _build_error_policy_section(self, v: QVBoxLayout) -> None:
        """連線設定浮層底部的「進階設定」：每種中斷／重試狀況一個下拉（重試／中斷）。

        預設收合；展開後重新計算浮層高度。選項值存 `self._policy_combos`
        （{項目: QComboBox}，data 為 "retry"／"stop"），儲存時只記與預設不同的項目。
        """
        from aa_tool.gemini_web import (ERROR_POLICY_DEFAULTS,
                                        policy_choice_label)
        self.btn_policy_toggle = QPushButton("▸ 進階設定：遇到錯誤要中斷或重試")
        self.btn_policy_toggle.setCheckable(True)
        self.btn_policy_toggle.setFlat(True)
        # 與周圍 UI 同底色（透明、無邊框）＋主題白字；只在滑過時淡灰提示可點。
        # hover 規則放最後，展開（checked）時滑過也有提示。
        self.btn_policy_toggle.setStyleSheet(
            "QPushButton { text-align:left; font-weight:bold; background:transparent;"
            " border:none; padding:4px 2px; }"
            "QPushButton:pressed, QPushButton:checked { background:transparent; }"
            "QPushButton:hover { background:#3c3f41; }")
        v.addWidget(self.btn_policy_toggle)

        box = QFrame()
        box.setObjectName("policyBox")
        box.setStyleSheet("#policyBox { border:1px solid #ced4da; border-radius:4px; }")
        bv = QVBoxLayout(box)
        bv.setContentsMargins(10, 8, 10, 8)
        bv.setSpacing(6)
        hint = QLabel(
            "「重試」：API 錯誤每 90 秒重試一次（每 5 次多等 10 分鐘），同一次請求重試 10 次"
            "仍失敗就暫時跳過、放進待補翻列表；瀏覽器 Gemini 卡住直接放進待補翻列表；"
            "抓取網頁每 90 秒重抓，最多 10 次，仍失敗才中斷。" + chr(10) +
            "「中斷」：第一次遇到就停止整批，起始網址會回填這一話。" + chr(10) +
            "找不到頁面元素、登入逾時、存檔失敗等重試也沒用的錯誤一律中斷；"
            "額度上限（429）另有冷卻與暫停邏輯，不在此列。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#6c757d;")
        bv.addWidget(hint)

        pf = QFormLayout()
        pf.setHorizontalSpacing(10)
        pf.setVerticalSpacing(4)
        bv.addLayout(pf)
        self._policy_combos: dict[str, QComboBox] = {}
        for group, items in _ERROR_POLICY_UI:
            head = QLabel(group)
            head.setStyleSheet("font-weight:bold;")  # 字色沿用主題
            pf.addRow(head)
            for key, label, tip in items:
                combo = QComboBox()
                default = ERROR_POLICY_DEFAULTS[key]
                for val in ("retry", "stop"):
                    text = policy_choice_label(key, val)
                    combo.addItem(text + ("（預設）" if val == default else ""), val)
                combo.setToolTip(tip)
                lbl = QLabel(label + "：")
                lbl.setToolTip(tip)
                pf.addRow(lbl, combo)
                self._policy_combos[key] = combo

        btn_reset = QPushButton("恢復預設")
        btn_reset.clicked.connect(lambda: self._apply_error_policy({}))
        rh = QHBoxLayout()
        rh.addWidget(btn_reset)
        rh.addStretch()
        bv.addLayout(rh)
        box.hide()
        v.addWidget(box)
        self._policy_box = box

        def _toggle(checked: bool) -> None:
            box.setVisible(checked)
            self.btn_policy_toggle.setText(
                ("▾" if checked else "▸") + " 進階設定：遇到錯誤要中斷或重試")
            # 內容高度變了 → 重新計算浮層高度（等版面更新後）
            QTimer.singleShot(0, self._position_conn_panel)
        self.btn_policy_toggle.toggled.connect(_toggle)

    def _apply_error_policy(self, policy: dict) -> None:
        """把設定值（缺的補預設）套到進階設定的各個下拉。"""
        from aa_tool.gemini_web import resolve_error_policy
        for key, val in resolve_error_policy(policy).items():
            combo = self._policy_combos.get(key)
            if combo is not None:
                combo.setCurrentIndex(max(0, combo.findData(val)))

    def _collect_error_policy(self) -> dict:
        """目前下拉的選擇中，與預設不同的項目 → {項目: 值}。"""
        from aa_tool.gemini_web import ERROR_POLICY_DEFAULTS
        return {k: c.currentData() for k, c in self._policy_combos.items()
                if c.currentData() != ERROR_POLICY_DEFAULTS[k]}

    def toggle_conn_panel(self) -> None:
        """開合連線設定浮層（由主視窗導覽列「⚙ 連線設定」鈕呼叫）。"""
        if self._conn_panel.isVisible():
            self._conn_panel.hide()
            return
        self._load_conn_from_main()
        self._position_conn_panel()
        self._conn_panel.show()
        self._conn_panel.raise_()
        # 把焦點移進浮層，讓 ESC（WidgetWithChildren context）一打開就能關閉
        # （「⚙ 連線設定」鈕位於主視窗導覽列、在本面板子樹之外）。
        self.gem_edit.setFocus()

    def _position_conn_panel(self) -> None:
        """把浮層放在面板左上角；寬度固定上限、高度依內容收緊（不留底部空白）。"""
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        # 寬度：較先前上限再寬約 10%（600 → 660）
        pw = min(660, max(360, w - 16))
        # 高度依內容實際所需，避免「儲存設定」鈕下方出現過大空白；
        # 內容超過可用高度時才由 QScrollArea 捲動（上限 h-16）。
        content_h = self._conn_inner.sizeHint().height() + 16
        ph = min(max(300, content_h), h - 16)
        self._conn_panel.setGeometry(8, 8, pw, ph)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        if (getattr(self, "_conn_panel", None) is not None
                and self._conn_panel.isVisible()):
            self._position_conn_panel()

    def _set_backend(self, value: str) -> None:
        """切換翻譯方式並重繪兩顆鈕（選中上色）；連動 API 欄位啟用狀態。"""
        self._backend = value if value in ("browser", "api", "hybrid") else "browser"
        for v, b in self._backend_btns.items():
            b.setStyleSheet(_BACKEND_BTN_SEL if v == self._backend
                            else _BACKEND_BTN_UNSEL)
        self._send_row.setVisible(self._backend != "api")  # 送出方式只有用到瀏覽器時有
        self._on_backend_changed()

    def _set_send_method(self, value: str) -> None:
        """切換送出方式並重繪兩顆鈕（選中上色）。"""
        self._send_method = value if value in self._send_btns else "program"
        for v, b in self._send_btns.items():
            b.setStyleSheet(_BACKEND_BTN_SEL if v == self._send_method
                            else _BACKEND_BTN_UNSEL)

    def _on_send_method_clicked(self, value: str) -> None:
        """使用者按送出方式鈕：切換並即時寫回主視窗存檔（同翻譯方式鈕）。"""
        self._set_send_method(value)
        m = self._main
        if getattr(m, "_gemini_send_method", "program") == self._send_method:
            return
        m._gemini_send_method = self._send_method
        m.save_cache()

    def _on_backend_clicked(self, value: str) -> None:
        """使用者按翻譯方式鈕：切換並即時寫回主視窗存檔（比照輸出資料夾）。

        不能等按「開始」或儲存連線設定才寫回——切到網址讀取／首頁再回來時，
        `refresh_from_main` 會以主視窗的舊值重設，切換就被蓋掉。
        """
        self._set_backend(value)
        m = self._main
        if getattr(m, "_translate_backend", "browser") == self._backend:
            return
        m._translate_backend = self._backend
        m.save_cache()

    def _on_backend_changed(self) -> None:
        """連線設定的 API 欄位不受翻譯方式影響——兩種方式下皆可先行編輯供應商／模型／
        金鑰／Prompt（之後再切換使用）。自定義端點列的顯示由 `_set_base_url_visible` 依
        供應商決定，此處不干涉。"""
        for w in (self.api_provider_combo, self.api_model_combo,
                  self.api_thinking_combo, self.api_keys_edit, self.api_prompt_edit):
            w.setEnabled(True)
        self.api_thinking_switch_combo.setEnabled(
            provider_has_thinking_switch(self._cur_provider))

    # ── API 供應商切換 ──

    def _set_base_url_visible(self, visible: bool) -> None:
        """自定義端點／額外參數列僅在「自定義」供應商顯示（不支援 setRowVisible 時退回啟用切換）。"""
        form = self._conn_form
        for w in (self.api_base_url_edit, self.api_extra_body_edit):
            if hasattr(form, "setRowVisible"):
                try:
                    form.setRowVisible(w, visible)
                    continue
                except Exception:
                    pass
            w.setEnabled(visible)

    def _apply_provider_to_fields(self, provider: str) -> None:
        """把指定供應商的暫存模型／金鑰填入欄位，並依供應商切換模型建議與端點列。"""
        suggestions = _provider_models(provider)
        default_model = suggestions[0] if suggestions else ""
        model = self._provider_models.get(provider) or default_model
        self.api_model_combo.blockSignals(True)
        self.api_model_combo.clear()
        self.api_model_combo.addItems(suggestions)
        self.api_model_combo.setEditText(model)
        self.api_model_combo.blockSignals(False)
        self.api_thinking_combo.blockSignals(True)
        self.api_thinking_combo.clear()
        self.api_thinking_combo.addItems([""] + provider_thinking_levels(provider))
        self.api_thinking_combo.setEditText(self._provider_thinking.get(provider, ""))
        self.api_thinking_combo.blockSignals(False)
        has_switch = provider_has_thinking_switch(provider)
        self.api_thinking_switch_combo.setCurrentIndex(max(0, self.api_thinking_switch_combo.findData(
            self._provider_switch.get(provider, "") if has_switch else "")))
        self.api_thinking_switch_combo.setEnabled(has_switch)
        keys = self._provider_keys.get(provider, [])
        self.api_keys_edit.blockSignals(True)
        self.api_keys_edit.setPlainText("\n".join(keys))
        self.api_keys_edit.blockSignals(False)
        self._set_base_url_visible(provider == "custom")

    def _flush_current_provider(self) -> None:
        """把目前欄位的模型／金鑰暫存回目前供應商（切換或儲存前呼叫）。"""
        p = self._cur_provider
        self._provider_models[p] = self.api_model_combo.currentText().strip()
        self._provider_thinking[p] = self.api_thinking_combo.currentText().strip()
        if provider_has_thinking_switch(p):
            self._provider_switch[p] = self.api_thinking_switch_combo.currentData() or ""
        self._provider_keys[p] = [
            l.strip() for l in self.api_keys_edit.toPlainText().splitlines()
            if l.strip()]

    def _on_provider_changed(self) -> None:
        """供應商下拉改變：先暫存舊供應商欄位，再載入新供應商欄位。"""
        self._flush_current_provider()
        provider = self.api_provider_combo.currentData() or "gemini"
        self._cur_provider = provider
        self._apply_provider_to_fields(provider)

    # ── 與 MainWindow 同步狀態 ──

    # 主頁上「改了就記住」的欄位：(元件, 主視窗屬性, 讀值)。寫回時機見 _persist_fields。
    def _persist_specs(self) -> list:
        return [
            (self.count_spin, "_auto_translate_count", self.count_spin.value),
            (self.until_last, "_auto_translate_until_last", self.until_last.isChecked),
            (self.skip_existing_cb, "_auto_translate_skip_existing",
             self.skip_existing_cb.isChecked),
            (self.append_mode_cb, "_auto_translate_append_mode",
             self.append_mode_cb.isChecked),
            (self.mask_words_cb, "_auto_translate_mask_words",
             self.mask_words_cb.isChecked),
            (self.output_kw_cb, "_auto_translate_output_kw", self.output_kw_cb.isChecked),
            (self.group_by_series_cb, "_auto_translate_group_by_series",
             self.group_by_series_cb.isChecked),
            (self.auto_number_cb, "_auto_translate_auto_number",
             self.auto_number_cb.isChecked),
            (self.loop_cb, "_auto_translate_loop", self.loop_cb.isChecked),
            (self.loop_ratio_spin, "_auto_translate_loop_ratio",
             self.loop_ratio_spin.value),
            (self.loop_idle_spin, "_auto_translate_loop_idle_rounds",
             self.loop_idle_spin.value),
            (self.title_auto_cb, "_auto_translate_title_auto",
             self.title_auto_cb.isChecked),
            (self.debug_log_cb, "_auto_translate_debug_log",
             self.debug_log_cb.isChecked),
        ]

    def _on_reorder_clicked(self) -> None:
        """「整理順序…」：選資料夾對話框從目前的作品資料夾開始（存在時）。"""
        out_dir = self.out_edit.text().strip()
        start = out_dir
        if out_dir and self._series_folder_value:
            sub = os.path.join(out_dir, self._series_folder_value)
            if os.path.isdir(sub):
                start = sub
        self._main.reorder_folder_files(start)

    def _open_manual_browser(self) -> None:
        """「🧪 開啟測試瀏覽器」：背景執行緒開瀏覽器（Playwright sync API 要留在同一執行緒）。"""
        if self._running:
            self._main.show_status("⚠️ 自動翻譯執行中，不能另開測試瀏覽器", "#f39c12")
            return
        if self._manual_stop is not None:
            self._main.show_status("ℹ️ 測試瀏覽器已經開著", "#3498db")
            return
        gem = self.gem_edit.text().strip() or getattr(self._main, "_gemini_gem_url", "")
        if not gem:
            self._main.show_status("⚠️ 請先在連線設定填入 Gemini Gem 網址", "#f39c12")
            return
        import tempfile
        profile = (getattr(self._main, "_gemini_profile_dir", "")
                   or os.path.join(tempfile.gettempdir(), "aa_gemini_profile"))
        stop = threading.Event()
        self._manual_stop = stop
        self.btn_manual_browser.setText("🧪 測試瀏覽器開啟中…")
        self.btn_manual_browser.setEnabled(False)
        self.append_log("🧪 開啟測試瀏覽器（與自動翻譯相同的瀏覽器與登入資料），關掉視窗即結束。")

        def _bg() -> None:
            from aa_tool.gemini_web import GeminiWebSession
            err = ""
            try:
                GeminiWebSession(gem, profile).open_for_manual_test(stop)
            except Exception as e:  # noqa: BLE001 — 只是測試工具，失敗顯示即可
                err = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__

            def _done() -> None:
                self._manual_stop = None
                self.btn_manual_browser.setText("🧪 開啟測試瀏覽器")
                self.btn_manual_browser.setEnabled(not self._running)
                self.append_log(f"❌ 測試瀏覽器開啟失敗：{err}" if err
                                else "🧪 測試瀏覽器已關閉。")
            self._main._invoke_on_main.emit(_done)

        threading.Thread(target=_bg, daemon=True).start()

    def _open_debug_dir(self) -> None:
        from aa_tool import debug_log
        base_dir = getattr(self._main, "_settings_base_dir", None) \
            or app_paths.data_dir()
        folder = debug_log.debug_dir(base_dir)
        os.makedirs(folder, exist_ok=True)
        os.startfile(folder)  # noqa: S606 — Windows 專用工具

    def _set_count_quick(self, n: int) -> None:
        """「1 話／10 話」快捷鈕（寫回主視窗走 _persist_fields 的訊號）。"""
        self.until_last.setChecked(False)
        self.count_spin.setValue(n)

    def _connect_persist(self) -> None:
        for w, _attr, _get in self._persist_specs():
            sig = w.valueChanged if isinstance(w, QSpinBox) else w.toggled
            sig.connect(lambda *_: self._persist_fields())

    def _persist_fields(self) -> None:
        """主頁欄位一改就寫回主視窗並排程存檔（比照輸出資料夾）。

        原本只在按「開始」時寫回，切到網址讀取／首頁再回來時 `refresh_from_main`
        會以主視窗的舊值把剛改的蓋掉。用 schedule_save（延遲合併）而非 save_cache：
        話數欄連按上下鍵時不必每一下都寫一次設定檔。
        """
        if self._loading:
            return
        m = self._main
        changed = False
        for _w, attr, get in self._persist_specs():
            val = get()
            if getattr(m, attr, None) != val:
                setattr(m, attr, val)
                changed = True
        if changed:
            m.schedule_save()

    def _load_from_main(self) -> None:
        self._loading = True
        try:
            self._load_from_main_inner()
        finally:
            self._loading = False

    def _load_from_main_inner(self) -> None:
        m = self._main
        # 填著作者頁時，除非主視窗又讀了別的網址，否則切換面板回來仍保留
        cur = getattr(m, "current_url", "") or ""
        if not (r401_index.is_author_url(self.url_edit.text())
                and cur == getattr(self, "_loaded_url", None)):
            self.url_edit.setText(cur)
        self._loaded_url = cur
        self.count_spin.setValue(int(getattr(m, "_auto_translate_count", 5) or 5))
        self.until_last.setChecked(bool(
            getattr(m, "_auto_translate_until_last", False)))
        self.count_spin.setEnabled(not self.until_last.isChecked())
        self.gem_edit.setText(getattr(m, "_gemini_gem_url", "") or "")
        required = (getattr(m, "_gemini_required_model", "neon") or "neon").lower()
        idx = next((i for i, (_, v) in enumerate(_MODEL_OPTIONS) if v == required),
                   0)
        self.model_combo.setCurrentIndex(idx)
        self.max_session_spin.setValue(int(
            getattr(m, "_gemini_max_per_session", 3) or 3))
        self.thinking_combo.setCurrentIndex(max(0, self.thinking_combo.findData(
            getattr(m, "_gemini_thinking_level", "") or "")))
        idx = self.input_method_combo.findData(
            getattr(m, "_gemini_input_method", "fill") or "fill")
        self.input_method_combo.setCurrentIndex(max(0, idx))
        self.human_direct_cb.setChecked(bool(getattr(m, "_gemini_human_direct", False)))
        self._set_send_method(getattr(m, "_gemini_send_method", "program") or "program")
        # 翻譯方式現於主頁，須在開啟面板時就反映已存後端（不必先開連線設定）
        backend = (getattr(m, "_translate_backend", "browser") or "browser")
        self._set_backend(backend)
        self.out_edit.setText(getattr(m, "_auto_translate_out_dir", "")
                              or getattr(m, "_last_dir", "") or "")
        self._url_list_text = str(
            getattr(m, "_auto_translate_url_list", "") or "")
        self._update_url_list_btn()
        self.skip_existing_cb.setChecked(bool(
            getattr(m, "_auto_translate_skip_existing", False)))
        self.append_mode_cb.setChecked(bool(
            getattr(m, "_auto_translate_append_mode", False)))
        self.mask_words_cb.setChecked(bool(
            getattr(m, "_auto_translate_mask_words", False)))
        self._mask_word_list_text = str(
            getattr(m, "_auto_translate_mask_word_list", "") or "")
        self._update_mask_list_btn()
        self.output_kw_cb.setChecked(bool(
            getattr(m, "_auto_translate_output_kw", False)))
        self._output_kw_rules = [dict(r) for r in (
            getattr(m, "_auto_translate_output_kw_rules", []) or [])]
        self._update_output_kw_btn()
        group_series = bool(getattr(m, "_auto_translate_group_by_series", False))
        self.group_by_series_cb.setChecked(group_series)
        self._set_series_row_enabled(not self._running)
        self.auto_number_cb.setChecked(bool(
            getattr(m, "_auto_translate_auto_number", False)))
        self.loop_cb.setChecked(bool(getattr(m, "_auto_translate_loop", False)))
        self.loop_ratio_spin.setValue(int(
            getattr(m, "_auto_translate_loop_ratio", 100) or 100))
        self.loop_idle_spin.setValue(int(
            getattr(m, "_auto_translate_loop_idle_rounds", 3)))
        self.title_auto_cb.setChecked(bool(
            getattr(m, "_auto_translate_title_auto", False)))
        self.btn_manual_browser.setVisible(bool(
            getattr(m, "_auto_translate_debug_log", False)))
        self.debug_log_cb.setChecked(bool(
            getattr(m, "_auto_translate_debug_log", False)))
        self.loop_ratio_spin.setEnabled(self.loop_cb.isChecked() and not self._running)
        self.loop_idle_spin.setEnabled(self.loop_cb.isChecked() and not self._running)
        # 「自動填入作品名稱」設定決定檔名欄是可編輯的作品名稱還是唯讀檔名
        self._apply_title_mode(bool(getattr(m, "_fetch_auto_fill_title", False)))
        # 作品名稱：與首頁同步——優先用首頁 doc_title，沒有就空
        try:
            home_title = m._translate_panel.get_doc_title().strip()
        except Exception:
            home_title = ""
        self.doc_title_edit.setText(home_title)
        # 資料夾名不持久化（換作品時記住舊值反而會存錯地方），每次開面板重算。
        # 上面 setText 觸發的延遲重算改為立即執行一次（值沒變時也要算）。
        self._refresh_previews()

    def refresh_from_main(self) -> None:
        """從主視窗目前狀態重整欄位（每次 show_auto_translate_panel 都呼叫）。"""
        self._load_from_main()

    def set_start_url(self, url: str) -> None:
        """把（停止／暫停／中止時）最後一次未完成的網址回填到起始網址欄，方便直接接續。"""
        if not url:
            return
        self.url_edit.setText(url)
        # 網址沒變時 textChanged 不會觸發，但剛跑完一批、輸出資料夾多了檔案，
        # 同名序號可能不同 → 一律重算
        self._schedule_refresh()

    def _load_conn_from_main(self) -> None:
        """把主視窗的連線設定載入浮層欄位（翻譯方式在主頁，見 _load_from_main）。"""
        m = self._main
        self.use_gem_cb.setChecked(bool(getattr(m, "_browser_use_gem", True)))
        self.api_only_prompt_edit.setPlainText(
            getattr(m, "_gemini_api_only_prompt", "") or "")
        self.api_prompt_edit.setPlainText(
            getattr(m, "_gemini_api_system_prompt", "") or "")
        self.api_base_url_edit.setText(getattr(m, "_api_custom_base_url", "") or "")
        self.api_extra_body_edit.setText(getattr(m, "_api_custom_extra_body", "") or "")
        self.api_timeout_spin.setValue(
            max(30, int(getattr(m, "_api_timeout", 600) or 600)))
        self.min_lines_spin.setValue(int(getattr(m, "_min_content_lines", 100)))
        # 各供應商金鑰／模型載入暫存 dict（切換供應商時互換，儲存時一併寫入）。
        # base_dir 必須與主程式一致（統一為設定資料夾），否則讀不到已存金鑰。
        base_dir = getattr(m, "_settings_base_dir", None) \
            or app_paths.data_dir()
        self._provider_keys = {
            p: list(ks) for p, ks in secure_store.load_all_keys(base_dir).items()}
        models = dict(getattr(m, "_api_models", {}) or {})
        models.setdefault("gemini",
                          getattr(m, "_gemini_api_model", "") or API_MODELS[0])
        self._provider_models = models
        self._provider_thinking = dict(getattr(m, "_api_thinking_levels", {}) or {})
        self._provider_switch = dict(getattr(m, "_api_thinking_switches", {}) or {})
        provider = (getattr(m, "_api_provider", "gemini") or "gemini")
        self._cur_provider = provider
        self.api_provider_combo.blockSignals(True)
        pidx = next((i for i, (_, v) in enumerate(_PROVIDER_OPTIONS)
                     if v == provider), 0)
        self.api_provider_combo.setCurrentIndex(pidx)
        self.api_provider_combo.blockSignals(False)
        self._apply_provider_to_fields(provider)
        self._on_backend_changed()
        self._apply_error_policy(getattr(m, "_auto_translate_error_policy", {}) or {})

    def _save_conn_settings(self) -> None:
        self._flush_current_provider()  # 存回目前顯示中的供應商欄位
        provider = self._cur_provider
        provider_keys = {p: ks for p, ks in self._provider_keys.items() if ks}
        # gemini 的模型存回舊欄位（維持配額邏輯不變）；其餘進 api_models
        gemini_model = self._provider_models.get("gemini") or API_MODELS[0]
        api_models = {p: mdl for p, mdl in self._provider_models.items()
                      if p != "gemini" and mdl}
        params = {
            "backend": self._backend,
            "browser_use_gem": self.use_gem_cb.isChecked(),
            "api_provider": provider,
            "api_model": gemini_model,
            "api_models": api_models,
            "api_thinking_levels": {p: v for p, v in self._provider_thinking.items() if v},
            "api_thinking_switches": {p: v for p, v in self._provider_switch.items() if v},
            "api_custom_base_url": self.api_base_url_edit.text().strip(),
            "api_custom_extra_body": self.api_extra_body_edit.text().strip(),
            "api_timeout": self.api_timeout_spin.value(),
            "min_content_lines": self.min_lines_spin.value(),
            "api_only_prompt": self.api_only_prompt_edit.toPlainText(),
            "api_system_prompt": self.api_prompt_edit.toPlainText(),
            "provider_keys": provider_keys,
            # 隨連線設定一併持久化的瀏覽器後端參數（已從主頁移入本浮層）
            "gem_url": self.gem_edit.text().strip(),
            "required_model": self.model_combo.currentData(),
            "max_per_session": self.max_session_spin.value(),
            "input_method": self.input_method_combo.currentData(),
            "human_direct": self.human_direct_cb.isChecked(),
            "thinking_level": self.thinking_combo.currentData(),
            # 進階設定：只記與預設不同的項目（預設日後調整時，未改過的項目跟著走）
            "error_policy": self._collect_error_policy(),
        }
        self._main.save_connection_settings(params)
        kn = len(provider_keys.get(provider, []))
        label = {v: l for l, v in _PROVIDER_OPTIONS}.get(provider, provider)
        if params["backend"] in ("api", "hybrid") and kn == 0:
            self._main.show_status(
                f"⚠️ 已儲存，但「{label}」尚未輸入任何金鑰", "#f39c12")
        else:
            self._main.show_status(
                f"✅ 連線設定已儲存（{label}：{kn} 把金鑰）", "#28a745")

    def collect_params(self) -> dict | None:
        """收集表單參數；任一必填欄位空缺則彈 toast 並回 None。"""
        url = self.url_edit.text().strip()
        gem = self.gem_edit.text().strip()
        out_dir = self.out_edit.text().strip()
        backend = self._backend
        url_list = self._url_list_lines()
        if url_list:
            url = url_list[0]  # 清單模式：第一行即第一話（協調器亦同此規則）
        if not url:
            self._main.show_status("⚠️ 請填入起始網址（或設定手動網址清單）", "#f39c12")
            return None
        # Gemini 網址僅用到瀏覽器時必填；API 模式不需要
        if backend in ("browser", "hybrid") and not gem:
            self._main.show_status("⚠️ 請填入 Gemini 網址", "#f39c12")
            return None
        if not out_dir:
            self._main.show_status("⚠️ 請選擇輸出資料夾", "#f39c12")
            return None
        group_by_series = self.group_by_series_cb.isChecked()
        # 只帶「目前起始網址」算出的有效名稱；還在讀取或讀取失敗時是空的
        series_folder = self._series_folder_value
        if group_by_series and not series_folder and not self.is_author_mode():
            # 名稱留空不擋開始：協調器會在抓到第一話後自行推算（推不出則存回輸出資料夾）
            self._main.show_status(
                "ℹ️ 作品資料夾尚未算出，將依第一話標題自動判斷", "#3498db")
        return {
            "start_url": url,
            "count": self.count_spin.value(),
            "until_last": self.until_last.isChecked(),
            "title_filter": self.title_filter_edit.text().strip(),
            "backend": backend,
            "gem_url": gem,
            "required_model": self.model_combo.currentData(),
            "max_per_session": self.max_session_spin.value(),
            "doc_title": self.doc_title_edit.text().strip(),
            "out_dir": out_dir,
            "skip_existing": self.skip_existing_cb.isChecked(),
            "group_by_series": group_by_series,
            "series_folder": series_folder,
            "append_mode": self.append_mode_cb.isChecked(),
            "mask_words": self.mask_words_cb.isChecked(),
            "output_kw": self.output_kw_cb.isChecked(),
            "loop": self.loop_cb.isChecked(),
            "loop_ratio": self.loop_ratio_spin.value(),
            "loop_idle_rounds": self.loop_idle_spin.value(),
            "url_list": url_list,
        }

    # ── 檔名／作品資料夾（隨欄位變動自動重算） ──

    def _apply_title_mode(self, auto_fill: bool) -> None:
        """檔名欄依「自動填入作品名稱」設定切換，作品資料夾的來源也跟著切換。

        手動模式：可編輯的作品名稱＋右側灰字尾碼；作品資料夾＝作品名稱。
        自動模式：唯讀的完整檔名；作品資料夾＝頁面標題去掉話數。
        """
        self._title_auto = auto_fill
        self.doc_title_edit.setVisible(not auto_fill)
        self.filename_suffix.setVisible(not auto_fill)
        self.filename_preview.setVisible(auto_fill)
        self.series_folder_edit.setPlaceholderText(
            "（標題過濾留空 → 依起始網址的頁面標題自動產生）" if auto_fill
            else "（標題過濾留空 → 等於作品名稱）")
        self._previewed_url = ""

    def _set_series_row_enabled(self, enabled: bool) -> None:
        """作品資料夾預覽只在勾選「依照標題過濾建立資料夾」時顯示；enabled＝非執行中。"""
        shown = self.group_by_series_cb.isChecked()
        self.series_folder_edit.setVisible(shown)
        self.series_exists_label.setVisible(shown)  # 沒勾選時不建資料夾，不必提示
        self.series_folder_edit.setEnabled(enabled)

    def _set_series_folder(self, value: str, display: str | None = None) -> None:
        """設定不看標題過濾時的作品資料夾：value 為名稱，display 為欄位顯示文字。"""
        self._computed_series = (value, display)
        self._apply_series_folder()

    def _filter_series_folder(self) -> str:
        """標題過濾文字清理成資料夾名（與協調器同一套清理規則）；過濾留空回空字串。"""
        import aa_auto_translate as a
        return a.compute_series_folder_name(
            doc_title=self.title_filter_edit.text(), fetch_auto_fill_title=False,
            page_title="")

    def _apply_series_folder(self) -> None:
        """有效作品資料夾：有標題過濾就用它，否則用推算的名稱。"""
        name = self._filter_series_folder()
        if self.is_author_mode():
            self._series_folder_value = ""
            self.series_folder_edit.setText("（作者頁：每部作品各一個資料夾）")
        elif name:
            self._series_folder_value = name
            self.series_folder_edit.setText(name)
        else:
            value, display = self._computed_series
            self._series_folder_value = value
            self.series_folder_edit.setText(value if display is None else display)
        self._update_series_exists()

    def _update_series_exists(self) -> None:
        """依目前資料夾名與輸出資料夾，提示該作品資料夾是否已存在。"""
        name = self._series_folder_value
        out_dir = self.out_edit.text().strip()
        if not name or not out_dir:
            self.series_exists_label.setText("")
            self.series_exists_label.setToolTip("")
        elif os.path.isdir(os.path.join(out_dir, name)):
            self.series_exists_label.setText("📂 已存在，直接放進去")
            self.series_exists_label.setStyleSheet("color:#0d6efd; font-weight:bold;")
            self.series_exists_label.setToolTip(
                f"輸出資料夾底下已有「{name}」資料夾，本批會直接存進去（不另建新的）。")
        else:
            self.series_exists_label.setText("🆕 將新建")
            self.series_exists_label.setStyleSheet("color:#6c757d;")
            self.series_exists_label.setToolTip(
                f"輸出資料夾底下還沒有「{name}」資料夾，開始翻譯時會建立。")

    def _on_doc_title_changed(self, _text: str) -> None:
        """手動模式的作品名稱：資料夾名立即同步；檔名尾碼（同名序號）延遲重算。"""
        if self._title_auto:
            return  # 自動模式不看作品名稱（欄位隱藏，只由首頁同步帶入）
        self._sync_manual_series_folder()
        self._schedule_refresh()

    def _sync_manual_series_folder(self) -> None:
        """手動模式：作品資料夾＝作品名稱（與協調器同一套清理規則），不必讀網址。"""
        import aa_auto_translate as a
        self._set_series_folder(a.compute_series_folder_name(
            doc_title=self.doc_title_edit.text(), fetch_auto_fill_title=False,
            page_title=""))

    def _schedule_refresh(self) -> None:
        """欄位變動 → 延遲重算（連續輸入只算一次）。

        先作廢進行中的重算，並清掉自動模式下舊網址算出的資料夾名：延遲期間
        按開始，才不會把上一個網址的資料夾名帶給協調器。
        """
        self._preview_gen += 1
        if self._title_auto:
            self._computed_series = ("", self._computed_series[1])
            self._apply_series_folder()
        self._refresh_timer.start()

    def _refresh_previews(self) -> None:
        """依目前起始網址算出實際檔名與作品資料夾（背景執行緒）。

        一律允許上網：抓過的網址會進本地快取，之後只改作品名稱／輸出資料夾時
        直接讀快取，不會重抓；正式翻譯第一話也會讀到同一份快取。
        """
        self._refresh_timer.stop()
        self._preview_gen += 1
        gen = self._preview_gen
        auto_fill = self._title_auto
        doc_title = self.doc_title_edit.text().strip()
        lines = self._url_list_lines()
        url = lines[0] if lines else self.url_edit.text().strip()
        if self.is_author_mode():   # 作者頁不是一話，不能拿去抓內文算檔名
            self._previewed_url = ""
            self.filename_suffix.setText("（作者頁：不使用，改用各作品的標題）")
            self.filename_suffix.setToolTip("")
            self.filename_preview.setText("（作者頁：依各話的頁面標題）")
            self._apply_series_folder()
            return
        self._auto_fill_title_filter(url)
        if not auto_fill:
            self._sync_manual_series_folder()  # 從自動模式切回來時要補算
        if not url:
            self._previewed_url = ""
            self.filename_suffix.setText("_<話數>.html")
            self.filename_suffix.setToolTip("")
            self.filename_preview.clear()
            self.filename_preview.setPlaceholderText("（填入起始網址後自動顯示）")
            if auto_fill:
                self._set_series_folder("")
            return
        if url != self._previewed_url:
            # 換了網址才顯示讀取中；只改作品名稱／輸出資料夾時讀快取很快，不閃爍
            self.filename_suffix.setText("⏳ 讀取網址中…")
            self.filename_preview.setText("⏳ 讀取網址中…")
            if auto_fill:
                self._set_series_folder("", "⏳ 讀取網址中…")
        out_dir = self.out_edit.text().strip()
        group = self.group_by_series_cb.isChecked()
        manual_folder = self._computed_series[0] if not auto_fill else ""
        filter_folder = self._filter_series_folder()
        # 與主程式一致（統一為設定資料夾），讓預覽讀到正確設定
        base_dir = getattr(self._main, "_settings_base_dir", None) \
            or app_paths.data_dir()

        def _bg() -> None:
            import aa_auto_translate as a
            name = folder = None
            prefix = err = ""
            try:
                name = a.preview_first_filename(
                    out_dir, url, base_dir=base_dir, doc_title=doc_title,
                    fetch_auto_fill_title=auto_fill, allow_network=True)
                if name and auto_fill:
                    # 上面已把網頁寫進快取，這裡不會再上網
                    folder = a.preview_series_folder(
                        url, base_dir=base_dir, doc_title=doc_title,
                        fetch_auto_fill_title=True, allow_network=False)
                sub = filter_folder or (folder if auto_fill else manual_folder)
                if name and group and sub and out_dir:
                    # 依作品名稱建立資料夾時實際存進子資料夾，同名序號要看那裡
                    # （算不出資料夾名時協調器存回輸出資料夾，上面的結果即正確）
                    name = a.preview_first_filename(
                        os.path.join(out_dir, sub), url, base_dir=base_dir,
                        doc_title=doc_title, fetch_auto_fill_title=auto_fill,
                        allow_network=False) or name
                # 手動模式檔名＝{作品名稱清理後}{尾碼}；不給原文就只剩名稱部分
                prefix = a.compute_chapter_name_base(
                    doc_title=doc_title, fetch_auto_fill_title=False,
                    source="", page_title="", fallback_index=1)
            except Exception as e:  # noqa: BLE001 — 預覽失敗只顯示，不影響流程
                err = str(e) or type(e).__name__

            def _apply() -> None:
                if gen != self._preview_gen:
                    return  # 之後又有欄位變動，這份結果已過期
                self._apply_preview(url, auto_fill, name, folder, prefix, err)
            self._main._invoke_on_main.emit(_apply)

        threading.Thread(target=_bg, daemon=True).start()

    def _apply_preview(self, url: str, auto_fill: bool, name: str | None,
                       folder: str | None, prefix: str, err: str) -> None:
        """把背景算出的檔名／資料夾名填回欄位（主執行緒）。"""
        if not name:
            self._previewed_url = ""
            msg = (f"⚠️ 讀取失敗：{err}" if err
                   else "⚠️ 無法讀取此網址（抓取或解析失敗）")
            self.filename_suffix.setText("_<話數>.html  ⚠️ 無法讀取網址")
            self.filename_suffix.setToolTip(msg)
            self.filename_preview.setText(msg)
            if auto_fill:
                self._set_series_folder("", msg)
            return
        self._previewed_url = url
        self.filename_preview.setText(name)
        suffix = name[len(prefix):] if prefix and name.startswith(prefix) else name
        self.filename_suffix.setText(suffix)
        self.filename_suffix.setToolTip(f"實際檔名：{name}")
        if auto_fill:
            if folder:
                self._set_series_folder(folder)
            else:
                self._set_series_folder(
                    "", "⚠️ 無法從標題判斷作品名稱（將直接存進輸出資料夾）")

    # ── Slots ──

    def _browse_out_dir(self) -> None:
        cur = self.out_edit.text().strip() or os.getcwd()
        d = QFileDialog.getExistingDirectory(self, "選擇輸出資料夾", cur)
        if d:
            self.out_edit.setText(d)
            self._persist_out_dir()

    # ── 手動網址清單 ──

    def _url_list_lines(self) -> list[str]:
        """目前清單的有效網址（去空行、去頭尾空白）。"""
        return [ln.strip() for ln in self._url_list_text.splitlines() if ln.strip()]

    def is_author_mode(self) -> bool:
        """起始網址是 rss.r401.net 作者頁（手動網址清單有內容時仍以清單優先）。"""
        return (not self._url_list_lines()
                and r401_index.is_author_url(self.url_edit.text()))

    def _update_author_hint(self) -> None:
        self.author_hint.setVisible(self.is_author_mode())

    def _current_start_url(self) -> str:
        lines = self._url_list_lines()
        return lines[0] if lines else self.url_edit.text().strip()

    def _auto_fill_title_filter(self, url: str) -> None:
        """勾「讀取網址時自動帶入」時，起始網址換了就帶一次作品名（執行中不動）。"""
        if (not self.title_auto_cb.isChecked() or self._running or not url
                or self.is_author_mode() or url == self._title_auto_url):
            return
        self._title_auto_url = url
        self._fill_title_filter_from_series(quiet=True)

    def _fill_title_filter_from_series(self, quiet: bool = False) -> None:
        """「⤵ 作品名」：把起始網址算出的作品名稱填進標題過濾欄。

        用的是與「作品資料夾」完全相同的規則（`preview_series_folder`
        → `compute_series_folder_name` → `extract_work_title`），差別只在這裡
        **一律以頁面標題為準**（`fetch_auto_fill_title=True`）——手動模式的作品
        資料夾等於使用者自己打的作品名稱，拿來當過濾字不一定對得上頁面標題。
        自動模式下若剛好已經算好了就直接沿用，不必再跑一次。

        quiet：自動帶入時用——算不出來／讀取失敗不跳警告（使用者沒按按鈕），
        背景結果回來時起始網址已經又換了就丟掉。
        """
        lines = self._url_list_lines()
        url = lines[0] if lines else self.url_edit.text().strip()
        if not url:
            if not quiet:
                self._main.show_status("⚠️ 請先填入起始網址（或手動網址清單）", "#f39c12")
            return
        if self.is_author_mode():
            self._main.show_status("ℹ️ 作者頁不使用標題過濾，按開始後直接選作品", "#3498db")
            return
        if self._title_auto and self._computed_series[0]:
            # 用推算的名稱（_series_folder_value 可能就是目前的過濾文字本身）
            self._set_title_filter(self._computed_series[0])
            return
        doc_title = self.doc_title_edit.text().strip()
        base_dir = getattr(self._main, "_settings_base_dir", None) \
            or app_paths.data_dir()
        self.btn_title_from_series.setEnabled(False)
        self._main.show_status("⏳ 讀取網址中…", "#17a2b8")

        def _bg() -> None:
            import aa_auto_translate as a
            name = err = ""
            try:
                name = a.preview_series_folder(
                    url, base_dir=base_dir, doc_title=doc_title,
                    fetch_auto_fill_title=True, allow_network=True) or ""
            except Exception as e:  # noqa: BLE001 — 只是帶入輔助，不影響流程
                err = str(e) or type(e).__name__

            def _apply() -> None:
                self.btn_title_from_series.setEnabled(not self._running)
                if quiet:
                    cur = self._url_list_lines()
                    cur = cur[0] if cur else self.url_edit.text().strip()
                    if self._running or cur != url:
                        return  # 已開始翻譯或網址又換了：這個結果作廢
                    if name:
                        self._set_title_filter(name)
                    return
                if name:
                    self._set_title_filter(name)
                elif err:
                    self._main.show_status(f"⚠️ 讀取失敗：{err}", "#f39c12")
                else:
                    self._main.show_status(
                        "⚠️ 無法從頁面標題判斷作品名稱", "#f39c12")
            self._main._invoke_on_main.emit(_apply)

        threading.Thread(target=_bg, daemon=True).start()

    def _set_title_filter(self, name: str) -> None:
        self.title_filter_edit.setText(name)
        self._main.show_status(f"✅ 標題過濾已帶入「{name}」", "#0f0")

    def _update_url_list_btn(self) -> None:
        """按鈕文字帶出清單筆數，讓使用者一眼看出清單正在生效。"""
        n = len(self._url_list_lines())
        self.btn_url_list.setText(f"📋 網址清單 ({n})" if n else "📋 網址清單")
        self.url_edit.setEnabled(n == 0)
        self.url_edit.setPlaceholderText(
            "（已改用網址清單，本欄位本次忽略）" if n
            else "起始話的網址（也可貼 rss.r401.net 的作者頁）")
        self._update_author_hint()

    def _open_url_list_dialog(self) -> None:
        """開啟清單編輯對話框；確定後即時寫回主視窗並存檔。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("手動網址清單")
        dlg.resize(560, 420)
        v = QVBoxLayout(dlg)
        hint = QLabel(
            "一行一個網址，自動翻譯會照這個順序逐話翻譯。" + chr(10) +
            "・第一行就是第一話；上方「起始網址」欄位本次會被忽略" + chr(10) +
            "・「連續話數」仍然有效（只跑前 N 個）；勾「翻譯到最後一話」則跑完整份清單" + chr(10) +
            "・清空內容即恢復原本依關聯記事找下一話的行為")
        hint.setWordWrap(True)
        v.addWidget(hint)
        edit = QPlainTextEdit()
        edit.setPlaceholderText("https://example.com/?p=1" + chr(10) +
                                "https://example.com/?p=2")
        edit.setPlainText(self._url_list_text)
        v.addWidget(edit, 1)
        count_lbl = QLabel("")
        v.addWidget(count_lbl)

        def _update_count() -> None:
            n = len([ln for ln in edit.toPlainText().splitlines() if ln.strip()])
            count_lbl.setText(f"目前 {n} 個網址" if n
                              else "目前沒有網址（＝停用清單，依關聯記事找下一話）")
        edit.textChanged.connect(_update_count)
        _update_count()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        clear_btn = buttons.addButton("清空", QDialogButtonBox.ButtonRole.ResetRole)
        clear_btn.clicked.connect(edit.clear)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        v.addWidget(buttons)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._url_list_text = edit.toPlainText().strip()
        self._update_url_list_btn()
        self._persist_url_list()
        self._schedule_refresh()  # 清單第一行＝第一話，檔名／資料夾跟著重算
        n = len(self._url_list_lines())
        self._main.show_status(
            f"✅ 已設定 {n} 個網址的手動清單" if n else "✅ 已清空手動網址清單", "#0f0")

    # ── 過濾詞清單 ──

    def _update_mask_list_btn(self) -> None:
        """按鈕文字帶出詞數，一眼看出清單有沒有內容。"""
        import aa_auto_translate as a
        n = len(a.parse_mask_words(self._mask_word_list_text))
        self.btn_mask_list.setText(f"📝 過濾詞清單 ({n})" if n else "📝 過濾詞清單")

    def _open_mask_list_dialog(self) -> None:
        """開啟過濾詞清單編輯對話框；確定後即時寫回主視窗並存檔。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("過濾詞清單")
        dlg.resize(420, 420)
        v = QVBoxLayout(dlg)
        hint = QLabel(
            "一行一個詞。勾選「替換過濾詞」時，送給 AI 前會把這些詞換成 ○" + chr(10) +
            "（每個字一個 ○，例如「殺す」→「○○」），降低被審查擋下的機率。" + chr(10) +
            "・直接比對文字，不是正則；較長的詞優先替換" + chr(10) +
            "・只影響送給 AI 的文字，存檔的譯文中這些詞會以 ○ 呈現")
        hint.setWordWrap(True)
        v.addWidget(hint)
        edit = QPlainTextEdit()
        edit.setPlainText(self._mask_word_list_text)
        v.addWidget(edit, 1)
        count_lbl = QLabel("")
        v.addWidget(count_lbl)

        def _update_count() -> None:
            n = len({ln.strip() for ln in edit.toPlainText().splitlines() if ln.strip()})
            count_lbl.setText(f"目前 {n} 個詞" if n else "目前沒有詞")
        edit.textChanged.connect(_update_count)
        _update_count()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        clear_btn = buttons.addButton("清空", QDialogButtonBox.ButtonRole.ResetRole)
        clear_btn.clicked.connect(edit.clear)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        v.addWidget(buttons)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._mask_word_list_text = edit.toPlainText().strip()
        self._update_mask_list_btn()
        m = self._main
        if getattr(m, "_auto_translate_mask_word_list", "") != self._mask_word_list_text:
            m._auto_translate_mask_word_list = self._mask_word_list_text
            m.save_cache()
        self._main.show_status("✅ 已更新過濾詞清單", "#0f0")

    # ── 譯文關鍵字設定 ──

    def _update_output_kw_btn(self) -> None:
        """按鈕文字帶出關鍵字數。"""
        import aa_auto_translate as a
        n = len(a.parse_output_keyword_rules(self._output_kw_rules))
        self.btn_output_kw.setText(f"📝 關鍵字設定 ({n})" if n else "📝 關鍵字設定")

    def _open_output_kw_dialog(self) -> None:
        """開啟譯文關鍵字設定（表格：關鍵字＋動作）；確定後即時寫回主視窗並存檔。"""
        import aa_auto_translate as a
        actions = list(a.OUTPUT_KEYWORD_ACTIONS.items())  # [(值, 顯示文字), ...]
        action_desc = {
            "pause": "暫停（存檔後等我按繼續）",
            "stop": "停止（不存檔，結束整批）",
            "skip": "跳過（不存檔，續下一話）",
            "retry": "補翻（不存檔，之後開新對話重翻，最多 3 次）",
        }
        dlg = QDialog(self)
        dlg.setWindowTitle("譯文關鍵字設定")
        dlg.resize(600, 440)
        v = QVBoxLayout(dlg)
        hint = QLabel(
            "勾選「譯文關鍵字檢查」時，每一話翻譯回來的譯文若出現下列關鍵字，"
            "依設定的動作處理（直接比對文字，不是正則）：" + chr(10) +
            "・暫停：照常存檔後原地暫停，按上方橫幅的「▶ 繼續」才翻下一話" + chr(10) +
            "・停止：這一話不存檔，結束整批（起始網址會回填這一話）" + chr(10) +
            "・跳過：這一話不存檔，列入失敗清單，繼續翻下一話" + chr(10) +
            "・補翻：這一話不存檔，加入待補翻列表，之後開新對話重翻；" + chr(10) +
            "　同一話補翻 3 次仍出現關鍵字就照「跳過」處理" + chr(10) +
            "同一話命中多種動作時：停止 > 跳過 > 補翻 > 暫停。" + chr(10) +
            "原文裡本來就有的關鍵字不算（那是作品內容，不是翻譯出了問題）。")
        hint.setWordWrap(True)
        v.addWidget(hint)

        def _make_combo(action: str = "pause") -> QComboBox:
            combo = QComboBox()
            for val, _label in actions:
                combo.addItem(action_desc[val], val)
            idx = combo.findData(action)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            return combo

        table = QTableWidget(0, 2)
        table.setHorizontalHeaderLabels(["關鍵字", "動作"])
        # 深色主題（dark_theme.qss）沒有表頭規則，原生表頭會變成淺藍底＋淺色字
        # 看不清 → 這裡明確指定表格與表頭配色（沿用主題的深灰底、淺色字）。
        table.setStyleSheet(
            "QTableWidget { background:#343638; color:#dce4ee;"
            " gridline-color:#555555; }"
            "QHeaderView::section { background:#3c3f41; color:#dce4ee;"
            " font-weight:bold; padding:4px; border:none;"
            " border-right:1px solid #555555; border-bottom:1px solid #555555; }")
        # 動作欄：下拉放在儲存格裡，ResizeToContents 只看文字、不會算進下拉寬度
        # → 用一個樣本下拉的 sizeHint 固定欄寬與列高，選項文字才完整顯示。
        probe = _make_combo()
        probe.ensurePolished()  # 套上主題樣式後再量，寬度才含實際字型與內距
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(1, probe.sizeHint().width() + 12)
        table.verticalHeader().setDefaultSectionSize(
            max(table.verticalHeader().defaultSectionSize(),
                probe.sizeHint().height() + 6))
        probe.deleteLater()
        table.verticalHeader().setVisible(False)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        v.addWidget(table, 1)

        def _add_row(word: str = "", action: str = "pause") -> None:
            r = table.rowCount()
            table.insertRow(r)
            table.setItem(r, 0, QTableWidgetItem(word))
            table.setCellWidget(r, 1, _make_combo(action))

        for word, action in a.parse_output_keyword_rules(self._output_kw_rules):
            _add_row(word, action)

        row_btns = QHBoxLayout()
        btn_add = QPushButton("＋ 新增")

        def _on_add() -> None:
            _add_row()
            r = table.rowCount() - 1
            table.setCurrentCell(r, 0)
            table.editItem(table.item(r, 0))
        btn_add.clicked.connect(_on_add)
        row_btns.addWidget(btn_add)
        btn_del = QPushButton("－ 刪除選取")

        def _on_del() -> None:
            rows = {i.row() for i in table.selectedIndexes()}
            if not rows and table.currentRow() >= 0:
                rows = {table.currentRow()}
            for r in sorted(rows, reverse=True):
                table.removeRow(r)
        btn_del.clicked.connect(_on_del)
        row_btns.addWidget(btn_del)
        row_btns.addStretch()
        v.addLayout(row_btns)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        v.addWidget(buttons)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        rules: list[dict] = []
        for r in range(table.rowCount()):
            item = table.item(r, 0)
            word = item.text().strip() if item is not None else ""
            if not word:
                continue
            combo = table.cellWidget(r, 1)
            action = combo.currentData() if combo is not None else "pause"
            rules.append({"word": word, "action": action})
        # 同詞重複時以後面的為準（與協調器 parse_output_keyword_rules 一致）
        self._output_kw_rules = [{"word": w, "action": act}
                                 for w, act in a.parse_output_keyword_rules(rules)]
        self._update_output_kw_btn()
        m = self._main
        if getattr(m, "_auto_translate_output_kw_rules", []) != self._output_kw_rules:
            m._auto_translate_output_kw_rules = [dict(r) for r in self._output_kw_rules]
            m.save_cache()
        self._main.show_status("✅ 已更新譯文關鍵字設定", "#0f0")

    def _persist_url_list(self) -> None:
        """把清單即時寫回主視窗並存檔（比照輸出資料夾，不必等按「開始」）。"""
        m = self._main
        if getattr(m, "_auto_translate_url_list", "") == self._url_list_text:
            return
        m._auto_translate_url_list = self._url_list_text
        m.save_cache()

    def _persist_out_dir(self) -> None:
        """把目前輸出資料夾即時寫回主視窗並存檔，讓選擇不必按「開始」也能持久化。"""
        out_dir = self.out_edit.text().strip()
        m = self._main
        if getattr(m, "_auto_translate_out_dir", "") == out_dir:
            return
        m._auto_translate_out_dir = out_dir
        m.save_cache()

    def _on_start(self) -> None:
        if self._manual_stop is not None:
            self._main.show_status(
                "⚠️ 請先關閉測試瀏覽器（與自動翻譯共用登入資料，不能同時開）", "#f39c12")
            return
        params = self.collect_params()
        if params is None:
            return
        if self.is_author_mode() and not self._pick_author_works(params):
            return
        self._main.start_auto_translate_from_panel(params)

    def _pick_author_works(self, params: dict) -> bool:
        """作者頁模式：跳出作品清單，把選好的作品放進 params；取消時回 False。"""
        from aa_author_works_qt import AuthorWorksDialog
        saved = self._main._auto_translate_author_picks
        aid = r401_index.author_id(params["start_url"])
        dlg = AuthorWorksDialog(
            self, params["start_url"], out_dir=params["out_dir"],
            count=params["count"], until_last=params["until_last"],
            skip_existing=params["skip_existing"], picks=saved.get(aid))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        saved[aid] = dlg.picks()   # 接續時沿用；隨 start_auto_translate_from_panel 存檔
        params["works"] = dlg.selected_works()
        params["author_name"] = dlg.author_name
        params["skip_existing"] = dlg.skip_cb.isChecked()
        self.skip_existing_cb.setChecked(params["skip_existing"])
        return True

    def _on_stop(self) -> None:
        self._main._stop_auto_translate()

    def _on_force_stop(self) -> None:
        self._main._force_stop_auto_translate()

    def _clear_log(self) -> None:
        self.log_view.clear()
        self._log_full.clear()
        if self._full_log_view is not None:
            self._full_log_view.clear()

    # ── 由 MainWindow 主執行緒呼叫 ──

    # ── Log 右側的進度狀態欄 ──

    _STATUS_LIST_QSS = (
        "QListWidget { background:#1e1e1e; color:#dcdcdc;"
        " border:1px solid #3c3c3c; }")

    def _build_status_column(self) -> QWidget:
        """當前正在翻譯／已完成／已跳過 三區。"""
        col = QWidget()
        v = QVBoxLayout(col)
        v.setContentsMargins(0, 6, 0, 0)
        v.setSpacing(4)

        def _head(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setFont(_font(11, bold=True))
            return lbl

        v.addWidget(_head("▶ 當前正在翻譯"))
        cur_box = QFrame()
        cur_box.setStyleSheet(
            "QFrame { background:#1e1e1e; border:1px solid #3c3c3c; }"
            " QLabel { border:none; background:transparent; }")
        cv = QVBoxLayout(cur_box)
        cv.setContentsMargins(6, 4, 6, 4)
        cv.setSpacing(2)
        # 只顯示「哪一話」（頁面標題；讀到標題前先顯示網址）。標題常很長會折行，
        # 而折行 QLabel 放在這種版面裡高度常只算一行、第二行被切掉 → 由
        # _fit_cur_title() 依實際寬度算需要幾行、設定最小高度（寬度變了也重算）。
        self.cur_title_label = QLabel("")
        self.cur_title_label.setWordWrap(True)
        self.cur_title_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.cur_title_label.setStyleSheet("color:#ffffff; font-weight:bold;")
        self.cur_title_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cur_title_label.installEventFilter(self)
        cv.addWidget(self.cur_title_label)
        v.addWidget(cur_box)

        lists = QVBoxLayout()   # 已完成在上、已跳過在下（左右並排時標題太長被切掉）
        lists.setSpacing(4)
        v.addLayout(lists, 1)
        done_col = QVBoxLayout()
        self.done_head = _head("")
        done_col.addWidget(self.done_head)
        self.done_list = QListWidget()
        self.done_list.setStyleSheet(self._STATUS_LIST_QSS)
        done_col.addWidget(self.done_list, 1)
        lists.addLayout(done_col, 1)

        skip_col = QVBoxLayout()
        self.skip_head = _head("")
        skip_col.addWidget(self.skip_head)
        self.skip_list = QListWidget()
        self.skip_list.setStyleSheet(self._STATUS_LIST_QSS)
        skip_col.addWidget(self.skip_list, 1)
        lists.addLayout(skip_col, 1)

        self._cur_url = ""
        self._skip_items: dict[str, QListWidgetItem] = {}   # url → 已跳過清單項
        self.reset_status()
        return col

    def reset_status(self) -> None:
        """新的一批開始前清空狀態欄。"""
        self.done_list.clear()
        self.skip_list.clear()
        self._skip_items.clear()
        self._rate_text = ""
        self._cur_url = ""
        self._set_cur_title("（尚未開始）")
        self._update_status_heads()

    def _update_status_heads(self) -> None:
        # 完成率只在循環翻譯開啟時由協調器送來（rate 事件），沒送就不顯示
        rate = getattr(self, "_rate_text", "")
        self.done_head.setText(f"✅ 已完成（{self.done_list.count()}）"
                               + (f"　{rate}" if rate else ""))
        self.skip_head.setText(f"⏭️ 已跳過（{self.skip_list.count()}）")

    @staticmethod
    def _status_name(url: str, title: str) -> str:
        """清單顯示名：頁面標題去掉網站名（「站名 | 作品 第N話」取最長的一段）。

        站名放前面的站（やる夫スレ本棚…）一長，窄欄裡話數與標題就被切掉；
        完整標題仍在 tooltip 的網址旁可查。
        """
        if not title:
            return url
        parts = [p.strip() for p in re.split(r"\s[|｜]\s", title) if p.strip()]
        return max(parts, key=len) if parts else title

    def on_translate_event(self, kind: str, url: str, title: str,
                           detail: str) -> None:
        """協調器 on_event 的結構化進度（主執行緒呼叫）。"""
        if kind == "rate":
            try:
                ok, n, target = (int(x) for x in detail.split("/"))
            except ValueError:
                return
            if n > 0:
                self._rate_text = f"完成率 {ok * 100 // n}%（{ok}/{n}，目標 {target}%）"
                self.done_head.setToolTip("成功話數 ÷ 本批話數（已存在同名檔而跳過的算成功）")
                self._update_status_heads()
            return
        name = self._status_name(url, title)
        head = f"{title}\n{url}" if title else url   # tooltip 放完整標題＋網址
        tip = f"{head}\n{detail}" if detail else head
        if kind == "current":
            self._cur_url = url
            self._set_cur_title(name, head)
            return
        if kind == "done":
            # 補翻成功：從「已跳過」移除（它原本是暫時跳過）
            old = self._skip_items.pop(url, None)
            if old is not None:
                self.skip_list.takeItem(self.skip_list.row(old))
            item = QListWidgetItem(name)
            item.setToolTip(f"{head}\n已存檔：{detail}" if detail else head)
            self.done_list.addItem(item)
            self.done_list.scrollToBottom()
        elif kind in ("skipped", "deferred"):
            text = (f"⏳ {name}（待補翻）" if kind == "deferred"
                    else f"{name} — {detail}" if detail else name)
            item = self._skip_items.get(url)
            if item is None:
                item = QListWidgetItem(text)
                self.skip_list.addItem(item)
                self._skip_items[url] = item
            else:
                item.setText(text)   # 待補翻 → 最終沒補成：更新成最後的原因
            item.setToolTip(tip)
            self.skip_list.scrollToBottom()
        else:
            return
        if url == self._cur_url:
            self._cur_url = ""
            self._set_cur_title("（等待下一話…）")
        self._update_status_heads()

    def finish_status(self) -> None:
        """這一批結束：清掉「當前」。"""
        self._cur_url = ""
        self._set_cur_title("（已結束）")

    def _set_cur_title(self, text: str, tooltip: str = "") -> None:
        self.cur_title_label.setText(text)
        self.cur_title_label.setToolTip(tooltip)
        self._fit_cur_title()

    def _fit_cur_title(self) -> None:
        """依標籤目前寬度算出折行後需要的高度，設為最小高度（避免第二行被切掉）。"""
        lbl = self.cur_title_label
        w = lbl.width()
        if w <= 0:
            return
        rect = lbl.fontMetrics().boundingRect(
            0, 0, w, 10000, int(Qt.TextFlag.TextWordWrap), lbl.text())
        lbl.setMinimumHeight(rect.height())

    def eventFilter(self, obj, event):  # noqa: N802 — Qt 介面名稱
        if obj is getattr(self, "cur_title_label", None) \
                and event.type() == QEvent.Type.Resize:
            self._fit_cur_title()
        return super().eventFilter(obj, event)

    # 絕對路徑（C:\…\x.html、E:/…/x.html）→ 只留檔名；Log 欄只有畫面的 1/3 寬
    _PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\n]*?[\\/]([^\\/\n]+\.html?)")

    def append_log(self, msg: str) -> None:
        self._log_full.append(msg)
        self.log_view.appendPlainText(self._PATH_RE.sub(r"\1", msg))
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())
        if self._full_log_view is not None:
            self._full_log_view.appendPlainText(msg)

    def _persist_split(self, attr: str, split: QSplitter) -> None:
        setattr(self._main, attr, list(split.sizes()))
        self._main.schedule_save()

    def _open_full_log(self) -> None:
        """「⤢ 完整 Log」：另開非模態視窗，內容含完整路徑，執行中會持續更新。"""
        if self._full_log_view is not None:
            win = self._full_log_view.window()
            win.raise_()
            win.activateWindow()
            return
        from PyQt6.QtWidgets import QDialog
        dlg = QDialog(self)
        dlg.setWindowTitle("完整 Log")
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        v = QVBoxLayout(dlg)
        view = QPlainTextEdit("\n".join(self._log_full))
        view.setReadOnly(True)
        view.setFont(QFont("Consolas", 10))
        view.setStyleSheet(self.log_view.styleSheet())
        v.addWidget(view)
        self._full_log_view = view
        dlg.destroyed.connect(lambda *_: setattr(self, "_full_log_view", None))
        avail = self.screen().availableGeometry()
        dlg.resize(int(avail.width() * 0.8), int(avail.height() * 0.8))
        view.verticalScrollBar().setValue(view.verticalScrollBar().maximum())
        dlg.show()

    def set_running(self, running: bool) -> None:
        self._running = running
        self.btn_start.setEnabled(not running)
        self.btn_stop.setEnabled(running)
        self.btn_force_stop.setEnabled(running)
        # 執行中鎖住設定欄位，避免使用者中途改值造成混亂
        for w in (self.url_edit, self.count_spin, self.until_last,
                  self.title_filter_edit, self.btn_title_from_series,
                  self.title_auto_cb, self.debug_log_cb,
                  self.gem_edit, self.model_combo, self.thinking_combo, self.max_session_spin,
                  self.input_method_combo, self.human_direct_cb, *self._send_btns.values(),
                  self.doc_title_edit, self.out_edit, self.skip_existing_cb,
                  self.btn_url_list, self.group_by_series_cb, self.auto_number_cb,
                  self.btn_reorder,
                  self.mask_words_cb, self.btn_mask_list,
                  self.output_kw_cb, self.btn_output_kw, self.loop_cb,
                  *self._backend_btns.values(), *self._count_quick_btns):
            w.setEnabled(not running)
        self.loop_ratio_spin.setEnabled((not running) and self.loop_cb.isChecked())
        self.loop_idle_spin.setEnabled((not running) and self.loop_cb.isChecked())
        # 作品資料夾欄位：執行中一律鎖；結束後回到「依勾選狀態」
        self._set_series_row_enabled(
            (not running) and self.group_by_series_cb.isChecked())
        # until_last 勾選時保持 count 灰
        if not running:
            self.count_spin.setEnabled(not self.until_last.isChecked())
            # 手動清單生效時，起始網址欄位仍要維持停用（本次不會被使用）
            self._update_url_list_btn()
