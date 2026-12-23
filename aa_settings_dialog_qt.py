"""全域設定 Dialog — 集中管理自動複製、歷史上限、原文暫存。"""
from __future__ import annotations

import json
import os
from typing import Callable

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)


def _ui_font(size: int = 12, bold: bool = False) -> QFont:
    f = QFont("Microsoft JhengHei", size)
    if bold:
        f.setBold(True)
    return f


def _make_btn(text: str, color: str, hover: str, *, width: int = 0,
              font: QFont | None = None) -> QPushButton:
    btn = QPushButton(text)
    btn.setStyleSheet(
        f"QPushButton {{ background:{color}; color:white;"
        f" padding:4px 10px; border:none; border-radius:4px; }}"
        f"QPushButton:hover {{ background:{hover}; }}"
    )
    if width:
        btn.setMinimumWidth(width)
    if font:
        btn.setFont(font)
    return btn


def _format_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


class SettingsDialog(QWidget):
    """全域設定面板（嵌入式浮層）。

    點擊「確定」時呼叫 on_apply(values) 後再呼叫 on_close()；「取消」只呼叫
    on_close()。由主視窗以浮層方式 show/hide（見 MainWindow.toggle_settings_panel），
    不再是獨立 modal 視窗。
    """

    def __init__(
        self,
        parent: QWidget | None,
        *,
        auto_copy: bool,
        work_history_limit: int,
        fetch_history_limit: int,
        fetch_history_count: int,
        original_cache_limit: int,
        glossary_auto_search: bool,
        diff_save_mode: bool,
        embed_font_in_html: bool,
        embed_font_name: str,
        editor_default_wysiwyg: bool,
        editor_copy_to_replace: bool,
        editor_auto_refind_original: bool,
        debug_mode: bool,
        glossary_sync_to_batch_quick: bool,
        korean_mode: bool,
        experimental_extraction: bool,
        pad_right_aa: bool,
        glossary_avoid_aa: bool,
        glossary_kana_fold: bool,
        fix_translation_ids: bool,
        glossary_skip_extract: bool,
        glossary_auto_persist: bool,
        glossary_translation_only: bool,
        fetch_auto_fill_title: bool,
        fetch_proxy_url: str,
        api_proxy_url: str,
        orig_cache_base_dir: str,
        data_dir: str,
        on_apply: Callable[[dict], None],
        on_clear_url_history: Callable[[int], int],
        on_import_settings: Callable[[str], tuple[str | None, list[str]]],
        on_close: Callable[[], None] | None = None,
        app_version: str = "",
        on_check_update: Callable[[], None] | None = None,
        remote_enabled: bool = False,
        remote_port: int = 8765,
        remote_links: list[tuple[str, str]] | None = None,
        on_reset_remote_token: Callable[[], list[str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._app_version = app_version
        self._on_check_update = on_check_update
        self._remote_enabled = remote_enabled
        self._remote_port = remote_port
        self._remote_links = list(remote_links or [])
        self._on_reset_remote_token = on_reset_remote_token
        self._orig_cache_base_dir = orig_cache_base_dir
        self._data_dir = data_dir
        self._on_import_settings = on_import_settings
        self._on_apply = on_apply
        self._on_clear_url_history = on_clear_url_history
        self._on_close = on_close
        self._build_ui(auto_copy, work_history_limit, fetch_history_limit,
                       fetch_history_count, original_cache_limit,
                       glossary_auto_search, diff_save_mode, embed_font_in_html,
                       embed_font_name, editor_default_wysiwyg,
                       editor_copy_to_replace, editor_auto_refind_original,
                       debug_mode,
                       glossary_sync_to_batch_quick, korean_mode,
                       experimental_extraction, pad_right_aa,
                       glossary_avoid_aa, glossary_kana_fold,
                       fix_translation_ids,
                       glossary_skip_extract,
                       glossary_auto_persist,
                       glossary_translation_only, fetch_auto_fill_title,
                       fetch_proxy_url, api_proxy_url)
        self._refresh_cache_size()

    def _build_ui(self, auto_copy: bool, wh_limit: int, fh_limit: int,
                  fh_count: int, oc_limit: int, glossary_auto_search: bool,
                  diff_save_mode: bool, embed_font_in_html: bool,
                  embed_font_name: str, editor_default_wysiwyg: bool,
                  editor_copy_to_replace: bool,
                  editor_auto_refind_original: bool, debug_mode: bool,
                  glossary_sync_to_batch_quick: bool,
                  korean_mode: bool, experimental_extraction: bool,
                  pad_right_aa: bool, glossary_avoid_aa: bool,
                  glossary_kana_fold: bool,
                  fix_translation_ids: bool,
                  glossary_skip_extract: bool,
                  glossary_auto_persist: bool,
                  glossary_translation_only: bool,
                  fetch_auto_fill_title: bool,
                  fetch_proxy_url: str, api_proxy_url: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # ── 自動複製 ──
        self.auto_copy_cb = QCheckBox("提取日文後自動複製到剪貼簿")
        self.auto_copy_cb.setFont(_ui_font(12))
        self.auto_copy_cb.setChecked(auto_copy)
        root.addWidget(self.auto_copy_cb)

        self.korean_mode_cb = QCheckBox("韓文提取模式（改用韓文字元集）")
        self.korean_mode_cb.setFont(_ui_font(12))
        self.korean_mode_cb.setChecked(korean_mode)
        self.korean_mode_cb.setToolTip(
            "開啟後，「提取」與「提取分析」會改用韓文字元集（Hangul 가-힣＋相容字母 ㄱ-ㅎㅏ-ㅣ）；\n"
            "AA_Settings.json 中的 base_regex（日文版）將被略過，其他流程不變。")
        root.addWidget(self.korean_mode_cb)

        self.experimental_extraction_cb = QCheckBox(
            "🧪 實驗性日文提取演算法（錨點掃描＋分數制過濾）")
        self.experimental_extraction_cb.setFont(_ui_font(12))
        self.experimental_extraction_cb.setChecked(experimental_extraction)
        self.experimental_extraction_cb.setToolTip(
            "實驗性功能：以「連續假名／助詞」為錨點向兩側擴展取出候選，\n"
            "再依「日文文本可能性分數」（連續假名 / 助詞 / 局部 AA 噪聲密度）過濾。\n"
            "目的：減少 AA 圖中夾雜少量合法字元時被誤提取的情況（如 rf7父く三）。\n"
            "關閉時走原有 chunk-by-2-spaces + base_regex 路徑（韓文模式不受此選項影響）。")
        root.addWidget(self.experimental_extraction_cb)

        self.pad_right_aa_cb = QCheckBox(
            "🧪 替換翻譯時：讓文字右側的 AA 圖維持原位置")
        self.pad_right_aa_cb.setFont(_ui_font(12))
        self.pad_right_aa_cb.setChecked(pad_right_aa)
        self.pad_right_aa_cb.setToolTip(
            "替換翻譯時，台詞右側隔著空白的 AA 圖、喊叫框的邊等內容，\n"
            "依存檔字型（MS PGothic 16px）的實際寬度重排空白，讓它們留在原本的位置：\n"
            "  • 譯文比原文短 → 補空白。\n"
            "  • 譯文比原文長 → 先吃右側空白（至少留一個全形空白的間隔）；\n"
            "    不夠時把台詞往左移，同一段對話的各行一起移、左緣保持對齊；\n"
            "    左邊也沒空間（如框內台詞）時，右側內容只好往右偏。\n"
            "右側整段是假名擬聲詞（如「（ﾆﾔﾘ）」）或純橫線時不調整。\n"
            "關閉時（預設）僅當右側出現對話框邊框字元（| │ ｜ ┃）才補空白、且不吃空白。")
        root.addWidget(self.pad_right_aa_cb)

        self.glossary_avoid_aa_cb = QCheckBox(
            "🧪 套用術語表時：避免套用到 AA 圖")
        self.glossary_avoid_aa_cb.setFont(_ui_font(12))
        self.glossary_avoid_aa_cb.setChecked(glossary_avoid_aa)
        self.glossary_avoid_aa_cb.setToolTip(
            "實驗性功能：全域套用術語表時，略過疑似落在 AA 圖上的命中，避免術語表\n"
            "把 AA 圖中剛好等於某術語 key 的片假名碎片誤替換掉。判定方式：\n"
            "  • 命中位置左右的 AA 噪聲密度偏高 → 視為 AA 圖（如 ::::アム:::: 中的 アム）。\n"
            "  • 命中的左右緊鄰是「同一種假名」→ 疑似切到更長的假名詞而保留原文\n"
            "    （エリクサー 的 エリ、ちゅうがえり 的 えり）。敬稱（さん/サン 等）、\n"
            "    「〇〇の招式名」的 の、以及兩術語合起來蓋滿整串的情形除外。\n"
            "只影響全域術語覆蓋；提取出的譯文部分仍照常套用術語表。")
        root.addWidget(self.glossary_avoid_aa_cb)

        self.glossary_kana_fold_cb = QCheckBox(
            "套用術語表時：平假名術語也命中片假名寫法")
        self.glossary_kana_fold_cb.setFont(_ui_font(12))
        self.glossary_kana_fold_cb.setChecked(glossary_kana_fold)
        self.glossary_kana_fold_cb.setToolTip(
            "開啟後，術語原文（等號左側）裡的平假名會額外產生一份片假名寫法：\n"
            "  • 術語「らいざ=萊莎」會同時等同「ライザ=萊莎」。\n"
            "  • 只做「平假名→片假名」單向。反向（キョウ→きょう）產生的平假名\n"
            "    術語在日文句子裡碰撞率極高（きょう 會咬到 はんきょう 的尾巴），\n"
            "    且平假名沒有可靠詞界可防守，故不再自動產生；原文若真的把名字\n"
            "    寫成平假名，請自行在術語表加一條明確條目。\n"
            "  • 變體只在不與既有術語條目衝突時自動加入（明確寫的條目優先）。\n"
            "  • 漢字、長音符號 ー、英數等非假名字元維持原樣。\n"
            "影響所有術語套用路徑（替換翻譯、重套術語、自動翻譯等）。")
        root.addWidget(self.glossary_kana_fold_cb)

        self.fix_translation_ids_cb = QCheckBox(
            "套用翻譯時：嘗試修正譯文的錯誤 ID")
        self.fix_translation_ids_cb.setFont(_ui_font(12))
        self.fix_translation_ids_cb.setChecked(fix_translation_ids)
        self.fix_translation_ids_cb.setToolTip(
            "AI 偶爾會把 ID 的流水號寫錯（例：原文 564-1，譯文回成 564-4），\n"
            "這種行原本會因為 ID 對不上而整行不被套用。開啟後，下列條件全部成立時\n"
            "會把它改回正確的 ID：\n"
            "  • 原文那一行只有一個 ID。\n"
            "  • 譯文裡沒有那個正確的 ID（否則是 AI 把一句拆成兩行）。\n"
            "  • 譯文裡同一行號的錯誤 ID 只有一行。\n"
            "  • 譯文中前後的行號順序吻合（擋掉其實是行號打錯的情況）。\n"
            "行號本身寫錯、原文同一行有多個 ID 的情況不處理。\n"
            "修正後會直接改寫「填入翻譯」的內容並提示修了哪些；自動翻譯則寫在 Log。\n"
            "影響：替換／加入翻譯、Alt+4 局部重套用、自動翻譯。")
        root.addWidget(self.fix_translation_ids_cb)

        self.glossary_skip_extract_cb = QCheckBox(
            "提取日文時：跳過與術語原文完全相同的字串")
        self.glossary_skip_extract_cb.setFont(_ui_font(12))
        self.glossary_skip_extract_cb.setChecked(glossary_skip_extract)
        self.glossary_skip_extract_cb.setToolTip(
            "開啟後，「提取日文」結束時，若某條提取結果與術語表中某條術語的\n"
            "「原文」（等號左側）一字不差完全相同，會從提取結果中剔除，\n"
            "避免把已會被全文替換掉的術語再列出來翻譯。\n"
            "影響：主畫面提取、自動翻譯提取、單字假名提取 三條路徑；\n"
            "比對範圍：一般＋臨時術語表合併（含 kana fold 變體）。")
        root.addWidget(self.glossary_skip_extract_cb)

        self.glossary_auto_persist_cb = QCheckBox(
            "存入術語後自動儲存到設定檔")
        self.glossary_auto_persist_cb.setFont(_ui_font(12))
        self.glossary_auto_persist_cb.setChecked(glossary_auto_persist)
        self.glossary_auto_persist_cb.setToolTip(
            "開啟後，凡是「存入術語」（編輯器全文替換勾選『存入術語』、批次搜尋\n"
            "『加入術語』等）把術語加進主術語表時，會自動把一般術語表永久寫入\n"
            "AA_Settings.json（依「儲存設定時僅合併差異」設定決定合併或覆蓋），\n"
            "不必再另外按「儲存設定／儲存用語」。\n"
            "關閉時（預設）只更新主畫面術語表與暫存，正式設定檔需手動儲存。")
        root.addWidget(self.glossary_auto_persist_cb)

        self.fetch_auto_fill_title_cb = QCheckBox(
            "網址讀取成功時，自動填入作品名稱框")
        self.fetch_auto_fill_title_cb.setFont(_ui_font(12))
        self.fetch_auto_fill_title_cb.setChecked(fetch_auto_fill_title)
        self.fetch_auto_fill_title_cb.setToolTip(
            "開啟後，網址讀取成功且頁面有可辨識的標題時，\n"
            "會自動把解析出的作品名稱填入首頁「標題」欄位。\n"
            "若該 URL 已有手動戳印的作品名稱，戳印值仍會優先覆蓋。")
        root.addWidget(self.fetch_auto_fill_title_cb)

        self.glossary_auto_search_cb = QCheckBox("批次搜尋：點擊術語按鈕時自動搜尋")
        self.glossary_auto_search_cb.setFont(_ui_font(12))
        self.glossary_auto_search_cb.setChecked(glossary_auto_search)
        root.addWidget(self.glossary_auto_search_cb)

        self.glossary_translation_only_cb = QCheckBox(
            "套用翻譯時：術語表只套用於譯文部分")
        self.glossary_translation_only_cb.setFont(_ui_font(12))
        self.glossary_translation_only_cb.setChecked(glossary_translation_only)
        self.glossary_translation_only_cb.setToolTip(
            "開啟後，「替換翻譯／加入翻譯」執行時，術語表僅套用於 AI 翻譯文部分；\n"
            "原文中未被提取出的區域（AA 圖、空行等）不會再被全域掃描替換。\n"
            "關閉時（預設）會於整份文本最後再做一輪全域 glossary 套用。")
        root.addWidget(self.glossary_translation_only_cb)

        self.diff_save_mode_cb = QCheckBox("儲存設定時僅合併差異")
        self.diff_save_mode_cb.setFont(_ui_font(12))
        self.diff_save_mode_cb.setChecked(diff_save_mode)
        self.diff_save_mode_cb.setToolTip(
            "開啟後，按「儲存設定」時：\n"
            "  • 術語表（一般+臨時）以等號左側為 key 比對\n"
            "  • 自訂過濾規則以整行為 key\n"
            "檔案中既有、UI 沒有的條目會被保留；UI 中的條目會覆蓋同 key 或追加")
        root.addWidget(self.diff_save_mode_cb)

        self.editor_default_wysiwyg_cb = QCheckBox(
            "進入編輯器時預設開啟「所見即所得」模式")
        self.editor_default_wysiwyg_cb.setFont(_ui_font(12))
        self.editor_default_wysiwyg_cb.setChecked(editor_default_wysiwyg)
        self.editor_default_wysiwyg_cb.setToolTip(
            "開啟後，每次切換到編輯面板（替換翻譯、開啟 HTML、批次開檔等）\n"
            "都會自動進入 Alt+3 所見即所得模式。")
        root.addWidget(self.editor_default_wysiwyg_cb)

        self.editor_copy_to_replace_cb = QCheckBox(
            "編輯器內複製時：自動填入「全文替換」原文框")
        self.editor_copy_to_replace_cb.setFont(_ui_font(12))
        self.editor_copy_to_replace_cb.setChecked(editor_copy_to_replace)
        self.editor_copy_to_replace_cb.setToolTip(
            "開啟後，在編輯器（編輯模式與「所見即所得」模式皆可）按複製（Ctrl+C\n"
            "或右鍵選單「複製」）時，會把複製的內容自動填入工具列「全文替換」的\n"
            "原文框；若原文框已有內容會先清空再填入。")
        root.addWidget(self.editor_copy_to_replace_cb)

        self.editor_auto_refind_original_cb = QCheckBox("自動重找原文")
        self.editor_auto_refind_original_cb.setFont(_ui_font(12))
        self.editor_auto_refind_original_cb.setChecked(editor_auto_refind_original)
        self.editor_auto_refind_original_cb.setToolTip(
            "開啟後，開啟 HTML 檔進編輯器時（開啟檔案、檔案列表、下一話、批次搜尋開檔），\n"
            "若原文暫存裡沒有這一話的原文，會自動執行一次編輯器的「🔎 重找原文」：\n"
            "依投稿指紋查網址讀取紀錄，有對應網址就重新抓網頁重建原文並寫回暫存\n"
            "（需要上網時會花幾秒）。")
        root.addWidget(self.editor_auto_refind_original_cb)

        self.glossary_sync_to_batch_quick_cb = QCheckBox(
            "編輯器全文替換存入術語時：同步加入批次搜尋「快速替換」")
        self.glossary_sync_to_batch_quick_cb.setFont(_ui_font(12))
        self.glossary_sync_to_batch_quick_cb.setChecked(
            glossary_sync_to_batch_quick)
        self.glossary_sync_to_batch_quick_cb.setToolTip(
            "開啟後，在編輯器「全文替換」勾選「存入術語」執行替換時，該術語除了\n"
            "存入主術語表，也會同步加入「批次搜尋」面板右上的「快速替換」清單最上面。\n"
            "（批次搜尋面板尚未開啟時略過同步。）")
        root.addWidget(self.glossary_sync_to_batch_quick_cb)

        font_row = QHBoxLayout()
        self.embed_font_in_html_cb = QCheckBox("另存新檔時內嵌字型：")
        self.embed_font_in_html_cb.setFont(_ui_font(12))
        self.embed_font_in_html_cb.setChecked(embed_font_in_html)
        self.embed_font_in_html_cb.setToolTip(
            "開啟後，另存新檔時會把選定字型以 Base64 內嵌到 <head> 的 @font-face；\n"
            "產出的單一檔案不需任何外部依賴，下載到手機本地直接打開亦能正確顯示 AA。\n"
            "代價：每個 HTML 檔會依字型大小增大（詳見右側下拉選單的說明）。\n"
            "啟用此選項時另存的檔案會覆寫原有的自訂 <head>。\n"
            "注意：Ctrl+S 覆蓋現有檔案時不寫入內嵌字型，Head 設定維持原狀。")
        font_row.addWidget(self.embed_font_in_html_cb)
        _FONT_CHOICES = [
            ("Monapo",    "monapo",    "+3.5 MB"),
            ("Saitamaar", "Saitamaar", "+2.7 MB"),
            ("textar",    "textar",    "+4.3 MB"),
        ]
        self.embed_font_combo = QComboBox()
        self.embed_font_combo.setFont(_ui_font(11))
        for label, key, _ in _FONT_CHOICES:
            self.embed_font_combo.addItem(label, key)
        key_to_idx = {key: i for i, (_, key, _) in enumerate(_FONT_CHOICES)}
        self.embed_font_combo.setCurrentIndex(key_to_idx.get(embed_font_name, 0))
        self.embed_font_combo.setEnabled(embed_font_in_html)
        self.embed_font_combo.setToolTip(
            "選擇要內嵌的 AA 字型（內嵌後的檔案大小增量）：\n"
            "  Monapo    — +3.5 MB\n"
            "  Saitamaar — +2.7 MB\n"
            "  textar    — +4.3 MB")
        self.embed_font_in_html_cb.toggled.connect(self.embed_font_combo.setEnabled)
        font_row.addWidget(self.embed_font_combo)
        font_row.addStretch()
        root.addLayout(font_row)

        # ── 作者歷史 ──
        row1 = QHBoxLayout()
        lbl1 = QLabel("作者名稱歷史記錄數量：")
        lbl1.setFont(_ui_font(12))
        row1.addWidget(lbl1)
        self.work_spin = QSpinBox()
        self.work_spin.setRange(1, 200)
        self.work_spin.setValue(max(1, int(wh_limit)))
        self.work_spin.setFont(_ui_font(11))
        row1.addWidget(self.work_spin)
        row1.addStretch()
        root.addLayout(row1)

        # ── 網址讀取紀錄 ──
        row2 = QHBoxLayout()
        lbl2 = QLabel("清除網址紀錄時保留筆數：")
        lbl2.setFont(_ui_font(12))
        row2.addWidget(lbl2)
        self.fetch_spin = QSpinBox()
        self.fetch_spin.setRange(0, 9999)
        self.fetch_spin.setValue(max(0, int(fh_limit)))
        self.fetch_spin.setFont(_ui_font(11))
        row2.addWidget(self.fetch_spin)
        clear_url_btn = _make_btn("清除紀錄", "#dc3545", "#c82333",
                                  font=_ui_font(11), width=80)
        clear_url_btn.clicked.connect(self._on_clear_url_btn)
        row2.addWidget(clear_url_btn)
        self.fetch_count_lbl = QLabel(f"（目前共 {fh_count} 筆）")
        self.fetch_count_lbl.setFont(_ui_font(11))
        self.fetch_count_lbl.setStyleSheet("color:#888;")
        row2.addWidget(self.fetch_count_lbl)
        row2.addStretch()
        root.addLayout(row2)

        # ── 代理伺服器（抓網頁／API 翻譯分開）──
        # 動機：使用者在有網路封鎖的環境（實例：中國大陸連 FC2）抓網頁失敗，
        # 但瀏覽器打得開——代理只掛在瀏覽器上，本程式走直連。兩個欄位分開是因為
        # 被封鎖的通常是來源站台，API 端點多半直連更快。
        for attr, label, tip in (
            ("fetch_proxy_edit", "抓網頁 Proxy：",
             "抓取 AA 故事網頁（含自動翻譯抓下一話、網址讀取）時使用的代理。\n"
             "留空＝直連（沿用 Windows 系統設定）。\n"
             "格式：http://127.0.0.1:7890（Clash 預設）或 127.0.0.1:10809（v2rayN）。\n"
             "用途：來源站台被網路封鎖時（瀏覽器有掛代理所以開得起來、\n"
             "本程式卻抓不到）填入代理位址即可正常抓取。"),
            ("api_proxy_edit", "API 翻譯 Proxy：",
             "自動翻譯 API 模式呼叫供應商端點時使用的代理。\n"
             "留空＝直連（沿用 Windows 系統設定）。\n"
             "與上面的抓網頁代理分開：API 端點若本來就連得上，\n"
             "直連通常比走代理快。"),
        ):
            prow = QHBoxLayout()
            plbl = QLabel(label)
            plbl.setFont(_ui_font(12))
            prow.addWidget(plbl)
            edit = QLineEdit()
            edit.setFont(_ui_font(11))
            edit.setPlaceholderText("留空＝不使用代理（例：http://127.0.0.1:7890）")
            edit.setMinimumWidth(150)
            edit.setMaximumWidth(260)
            edit.setToolTip(tip)
            setattr(self, attr, edit)
            prow.addWidget(edit, 1)
            prow.addStretch()
            root.addLayout(prow)
        self.fetch_proxy_edit.setText(fetch_proxy_url or "")
        self.api_proxy_edit.setText(api_proxy_url or "")

        # ── 原文暫存上限 ──
        row3 = QHBoxLayout()
        lbl3 = QLabel("原文暫存儲存數量：")
        lbl3.setFont(_ui_font(12))
        row3.addWidget(lbl3)
        self.orig_spin = QSpinBox()
        # v2.51 起是「一筆一檔」的儲存區（%APPDATA%\AATool\originals），存檔
        # 只寫自己那一個小檔（約 30～40 KB），不再整包重寫，所以上限可以放很大。
        self.orig_spin.setRange(0, 100000)
        self.orig_spin.setSpecialValueText("不限制")
        self.orig_spin.setToolTip(
            "保留最新 N 筆原文暫存（原文＋提取結果＋填入翻譯），0＝不限制。\n"
            "開啟已存檔的 HTML 時會依投稿標頭指紋對回這裡，還原比對原文與\n"
            "Alt+4 的兩個欄位；超過上限時刪掉最舊的。\n"
            "一筆約 30～70 KB（實測平均），5000 筆約 200～350 MB。")
        self.orig_spin.setValue(max(0, int(oc_limit)))
        self.orig_spin.setFont(_ui_font(11))
        row3.addWidget(self.orig_spin)
        btn_clear = _make_btn("清除暫存", "#dc3545", "#c82333",
                              font=_ui_font(11), width=80)
        btn_clear.clicked.connect(self._on_clear_cache)
        row3.addWidget(btn_clear)
        self.size_label = QLabel("（—）")
        self.size_label.setFont(_ui_font(11))
        self.size_label.setStyleSheet("color:#888;")
        row3.addWidget(self.size_label)
        row3.addStretch()
        root.addLayout(row3)

        # ── 設定資料夾 ──
        # 所有設定／暫存／金鑰都集中在這個資料夾（預設 %APPDATA%\AATool），
        # 更新程式不會動到；要換電腦或備份，複製這一個資料夾即可。
        row4 = QHBoxLayout()
        lbl4 = QLabel("設定資料夾：")
        lbl4.setFont(_ui_font(12))
        row4.addWidget(lbl4)
        self.data_dir_edit = QLineEdit(self._data_dir)
        self.data_dir_edit.setFont(_ui_font(10))
        self.data_dir_edit.setReadOnly(True)
        self.data_dir_edit.setMinimumWidth(150)
        self.data_dir_edit.setMaximumWidth(320)
        self.data_dir_edit.setCursorPosition(0)
        self.data_dir_edit.setToolTip(
            "設定、暫存、API 金鑰都存放在這裡。\n"
            "更新程式（覆蓋 exe／重新解壓）不會動到這個資料夾；\n"
            "要備份或換電腦，複製整個資料夾過去即可。")
        row4.addWidget(self.data_dir_edit, 1)
        btn_open_dir = _make_btn("開啟", "#17a2b8", "#138496",
                                 font=_ui_font(11), width=56)
        btn_open_dir.setToolTip("用檔案總管開啟設定資料夾")
        btn_open_dir.clicked.connect(self._on_open_data_dir)
        row4.addWidget(btn_open_dir)
        btn_import = _make_btn("匯入舊版設定", "#6f42c1", "#5a32a3",
                               font=_ui_font(11), width=110)
        btn_import.setToolTip(
            "從舊版程式繼承設定：選擇舊版的程式資料夾（設定就在裡面的根目錄），\n"
            "或另一台電腦備份下來的 AATool 資料夾。\n"
            "會覆蓋目前設定，覆蓋前自動留一份 .before-import 備份。")
        btn_import.clicked.connect(self._on_import_old)
        row4.addWidget(btn_import)
        row4.addStretch()
        root.addLayout(row4)

        # ── 程式版本／檢查更新（v3.28）──
        if self._on_check_update is not None:
            row_ver = QHBoxLayout()
            lbl_ver = QLabel(f"程式版本：v{self._app_version}")
            lbl_ver.setFont(_ui_font(12))
            row_ver.addWidget(lbl_ver)
            btn_update = _make_btn("檢查更新", "#28a745", "#218838",
                                   font=_ui_font(11), width=90)
            btn_update.setToolTip(
                "到 GitHub 查有沒有新版。有新版時會顯示更新說明，確認後才下載；\n"
                "下載完會核對 SHA256，通過才關閉程式換成新版，完成後自動重新開啟。\n"
                "設定資料夾不受影響。")
            btn_update.clicked.connect(self._on_check_update)
            row_ver.addWidget(btn_update)
            row_ver.addStretch()
            root.addLayout(row_ver)

        # ── 手機遠端控制（v3.29）──
        if self._on_reset_remote_token is not None:
            self._build_remote_section(root)

        # ── Debug 模式（開發用）──
        self.debug_mode_cb = QCheckBox(
            "Debug 模式：編輯器 F1／右鍵選單可收集漏抓／誤抓／誤嵌")
        self.debug_mode_cb.setFont(_ui_font(12))
        self.debug_mode_cb.setChecked(debug_mode)
        self.debug_mode_cb.setToolTip(
            "開發用：收集提取演算法／術語表的失敗案例，寫入 testcase/failcase.txt\n"
            "（僅原始碼環境可用）。\n"
            "  • Alt+4 面板：在某一行按右鍵（或選取後按 F1）→「加入誤抓」\n"
            "  • 編輯器主頁面：選取文字後按右鍵 →「加入漏抓」／「加入誤嵌」\n"
            "  • 編輯器主頁面：選取文字後按 F1 → 自動判斷漏抓／誤抓\n"
            "會一併記錄來源網址、行號與該行原文。")
        root.addWidget(self.debug_mode_cb)

        root.addStretch()

        # ── 底部按鈕（確定在左、取消在右）──
        btm = QHBoxLayout()
        btm.addStretch()
        btn_ok = _make_btn("確定", "#28a745", "#218838",
                           font=_ui_font(11, bold=True), width=80)
        btn_ok.clicked.connect(self._on_ok)
        btm.addWidget(btn_ok)
        btn_cancel = _make_btn("取消", "#6c757d", "#5a6268",
                               font=_ui_font(11), width=80)
        btn_cancel.clicked.connect(self._handle_close)
        btm.addWidget(btn_cancel)
        root.addLayout(btm)

    def _refresh_cache_size(self) -> None:
        from aa_tool import original_cache
        count, size = original_cache.store_stats(self._orig_cache_base_dir)
        if not count and not size:
            self.size_label.setText("（尚無暫存）")
        else:
            self.size_label.setText(f"（{count} 筆，{_format_size(size)}）")

    def _on_clear_cache(self) -> None:
        ret = QMessageBox.question(
            self, "清除原文暫存",
            "確定要清除所有原文暫存嗎？此動作無法復原。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        from aa_tool import original_cache
        try:
            original_cache.clear_store(self._orig_cache_base_dir)
        except OSError as e:
            QMessageBox.warning(self, "清除失敗", f"無法清除暫存：{e}")
            return
        self._refresh_cache_size()
        QMessageBox.information(self, "清除完成", "原文暫存已清空。")

    def _on_open_data_dir(self) -> None:
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(self._data_dir)):
            QMessageBox.warning(self, "開啟失敗",
                                f"無法開啟資料夾：\n{self._data_dir}")

    def _on_import_old(self) -> None:
        """從舊版資料夾繼承設定。

        使用者挑的可能是舊版程式資料夾（設定在其根目錄）或備份的 AATool
        資料夾，實際定位交給 `app_paths.detect_settings_dir`（由主視窗的
        callback 呼叫），這裡只負責挑資料夾、確認與回報結果。
        """
        folder = QFileDialog.getExistingDirectory(
            self, "選擇舊版程式資料夾（或備份的 AATool 資料夾）")
        if not folder:
            return
        ret = QMessageBox.question(
            self, "匯入舊版設定",
            f"要從這個資料夾匯入設定嗎？\n{folder}\n\n"
            "目前的設定會被覆蓋（覆蓋前自動備份成 .before-import），\n"
            "匯入後立即套用。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        src, copied = self._on_import_settings(folder)
        if not src:
            QMessageBox.warning(
                self, "找不到設定檔",
                "這個資料夾（及其下的 AATool 子資料夾）裡沒有任何設定檔。\n"
                "請選擇舊版程式所在的資料夾，或備份下來的 AATool 資料夾。")
            return
        if not copied:
            QMessageBox.information(self, "沒有匯入任何檔案",
                                    f"來源：{src}\n沒有檔案被複製過來。")
            return
        QMessageBox.information(
            self, "匯入完成",
            "來源：" + src + "\n\n已匯入：\n  " + "\n  ".join(copied)
            + "\n\n設定已重新載入，本面板將關閉；要檢視新設定請重新開啟 ⚙。")
        # 必須關閉：面板上的欄位仍是匯入前的舊值，若留著讓使用者按「確定」，
        # 會把剛匯入的設定又蓋回去。面板每次開啟都會以當前狀態重建。
        self._handle_close()

    def _on_clear_url_btn(self) -> None:
        keep_n = int(self.fetch_spin.value())
        msg = (f"清除後將保留最新的 {keep_n} 筆紀錄。"
               if keep_n > 0 else "所有網址紀錄都會被刪除。")
        ret = QMessageBox.question(
            self, "清除網址紀錄",
            f"確定要清除網址紀錄嗎？\n{msg}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        new_count = self._on_clear_url_history(keep_n)
        self.fetch_count_lbl.setText(f"（目前共 {new_count} 筆）")

    def _build_remote_section(self, root) -> None:
        row = QHBoxLayout()
        self.remote_cb = QCheckBox("手機遠端控制自動翻譯")
        self.remote_cb.setFont(_ui_font(12))
        self.remote_cb.setChecked(self._remote_enabled)
        self.remote_cb.setToolTip(
            "電腦開著本程式時，手機瀏覽器開下方連結即可查看自動翻譯的進度與 Log，\n"
            "並開始／停止／強制停止／繼續。按「確定」後生效。\n"
            "・手機與電腦要在同一個網路；在外面請兩邊都裝 Tailscale（免費）連回來，\n"
            "  連結選「Tailscale」那幾項（裝了 Tailscale 會自動列在最前面）。不要在路由器開 port 對外。\n"
            "・第一次啟用時 Windows 防火牆會詢問，請允許「私人網路」。")
        row.addWidget(self.remote_cb)
        row.addWidget(QLabel("埠："))
        self.remote_port_spin = QSpinBox()
        self.remote_port_spin.setRange(1024, 65535)
        self.remote_port_spin.setValue(self._remote_port)
        self.remote_port_spin.setFont(_ui_font(11))
        row.addWidget(self.remote_port_spin)
        row.addStretch()
        root.addLayout(row)

        row2 = QHBoxLayout()
        self.remote_link_combo = QComboBox()
        self.remote_link_combo.setFont(_ui_font(10))
        self.remote_link_combo.setMinimumWidth(150)
        self.remote_link_combo.setToolTip(
            "在手機瀏覽器開這個連結（含存取密鑰，別給別人）。下拉可選其他位址：\n"
            "・Tailscale：手機也開著 Tailscale 時，在家在外都能用（建議）\n"
            "・同一個 Wi-Fi／區網：手機跟電腦連同一個網路時才能用\n"
            "改了埠要按「確定」後再複製。手機上可以「加到主畫面」當成 App 用。")
        self._fill_remote_links(self._remote_links)
        row2.addWidget(self.remote_link_combo, 1)
        btn_copy = _make_btn("複製", "#17a2b8", "#138496", font=_ui_font(11), width=56)
        btn_copy.clicked.connect(self._copy_remote_link)
        row2.addWidget(btn_copy)
        btn_reset = _make_btn("重設密鑰", "#6c757d", "#5a6268", font=_ui_font(11), width=80)
        btn_reset.setToolTip("換一組新密鑰：之前給出去的連結全部失效（手機要重新開新連結）")
        btn_reset.clicked.connect(self._reset_remote_token)
        row2.addWidget(btn_reset)
        root.addLayout(row2)

    def _fill_remote_links(self, links: list[tuple[str, str]]) -> None:
        self.remote_link_combo.clear()
        for label, url in links:
            self.remote_link_combo.addItem(f"{label}：{url}", url)

    def _copy_remote_link(self) -> None:
        from PyQt6.QtWidgets import QApplication
        link = self.remote_link_combo.currentData()
        if link:
            QApplication.clipboard().setText(link)

    def _reset_remote_token(self) -> None:
        if QMessageBox.question(
                self, "重設密鑰", "換一組新密鑰？之前的連結會全部失效。"
        ) != QMessageBox.StandardButton.Yes:
            return
        self._fill_remote_links(self._on_reset_remote_token())

    def _on_ok(self) -> None:
        values = {
            'auto_copy': self.auto_copy_cb.isChecked(),
            'work_history_limit': int(self.work_spin.value()),
            'fetch_history_limit': int(self.fetch_spin.value()),
            'original_cache_limit': int(self.orig_spin.value()),
            'glossary_auto_search': self.glossary_auto_search_cb.isChecked(),
            'diff_save_mode': self.diff_save_mode_cb.isChecked(),
            'embed_font_in_html': self.embed_font_in_html_cb.isChecked(),
            'embed_font_name': self.embed_font_combo.currentData() or "monapo",
            'editor_default_wysiwyg':
                self.editor_default_wysiwyg_cb.isChecked(),
            'editor_copy_to_replace':
                self.editor_copy_to_replace_cb.isChecked(),
            'editor_auto_refind_original':
                self.editor_auto_refind_original_cb.isChecked(),
            'debug_mode': self.debug_mode_cb.isChecked(),
            'glossary_sync_to_batch_quick':
                self.glossary_sync_to_batch_quick_cb.isChecked(),
            'korean_mode': self.korean_mode_cb.isChecked(),
            'experimental_extraction':
                self.experimental_extraction_cb.isChecked(),
            'pad_right_aa': self.pad_right_aa_cb.isChecked(),
            'glossary_avoid_aa': self.glossary_avoid_aa_cb.isChecked(),
            'glossary_kana_fold': self.glossary_kana_fold_cb.isChecked(),
            'fix_translation_ids': self.fix_translation_ids_cb.isChecked(),
            'glossary_skip_extract':
                self.glossary_skip_extract_cb.isChecked(),
            'glossary_auto_persist':
                self.glossary_auto_persist_cb.isChecked(),
            'glossary_translation_only':
                self.glossary_translation_only_cb.isChecked(),
            'fetch_auto_fill_title': self.fetch_auto_fill_title_cb.isChecked(),
            'fetch_proxy_url': self.fetch_proxy_edit.text().strip(),
            'api_proxy_url': self.api_proxy_edit.text().strip(),
        }
        if hasattr(self, "remote_cb"):
            values['remote_enabled'] = self.remote_cb.isChecked()
            values['remote_port'] = int(self.remote_port_spin.value())
        try:
            self._on_apply(values)
        except Exception as e:
            QMessageBox.warning(self, "套用失敗", str(e))
            return
        self._handle_close()

    def _handle_close(self) -> None:
        """收起設定浮層（「取消」與「確定」套用後都呼叫）。"""
        if self._on_close is not None:
            self._on_close()
