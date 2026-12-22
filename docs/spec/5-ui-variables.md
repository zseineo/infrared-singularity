## 5. UI 介面關聯變數
UI widget 屬於 `TranslatePanel`（除特別註明外）：
*   `self.source_text`: 原文輸入區 `QTextEdit`（含 AA 圖）
*   `self.filter_text`: RegExp 過濾規則 `QTextEdit`
*   `self.glossary_text`: 一般術語表 `GlossaryTextEdit`（`QTextEdit` 子類別；`日文=中文` 格式；已 `setAcceptRichText(False)`，貼上時一律視為純文字，避免外部 rich text 格式污染顯示字體/顏色）。`GlossaryTextEdit.contextMenuEvent` 在 `createStandardContextMenu()` 之上額外加入「刪除整筆條目」選項（僅在有選取時顯示）：呼叫 `_delete_selected_lines()` 把選取範圍涉及的整行（含行尾換行）一次刪除；textChanged 觸發既有 `schedule_save`，連帶從 `AA_Settings.json` 移除。標準 copy/paste 等行為保留。
*   `self.glossary_text_temp`: 臨時術語表 `QTextEdit`（**UI 已隱藏**：不再加入 layout，無 tab 切換按鈕；物件本身保留以維持 cache / `AA_Settings.json` I/O 與 `get_combined_glossary()` 不需大改。資料仍會被讀寫，但使用者目前無法在主視窗直接編輯。）
*   術語表搜尋列：`self._gloss_search` (`QLineEdit`) + `_gloss_search_status` 顯示「找不到 / 已從頭開始」+ 「下一個」按鈕。`textChanged` 從文件開頭重新搜尋；`Enter` / 「下一個」呼叫 `_search_glossary_next()`，搜不到時自動回頭從頂部再找一次。底層用 `QTextEdit.find()`。取代了原本的「一般 / 臨時」tab。
*   `self.extracted_text`: 提取結果 `QTextEdit`
*   `self.ai_text`: AI 翻譯結果 `QTextEdit`
*   `self.doc_title`: 標題輸入欄（用於 HTML 檔名）
*   `self.doc_num`: 話數輸入欄（支援 +/- 按鈕；貼上/讀取時自動偵測）
*   `self.btn_work_history` / `self.work_history`: 🕘 小圖示按鈕 + 歷史清單（`{title, author}`，上限為設定的 `work_history_limit`，預設 10；清單在 `MainWindow.work_history`），點擊按鈕以 QMenu 顯示。只有在替換翻譯（三顆按鈕共用的 `_prepare_translation()`）時才透過 `_record_work_history()` 新增記錄（去重後置於最前），選單項 callback 走 `_apply_work_history()` 填回兩個欄位。`apply_translation` 產生的暫存 HTML 以 `{title}_第{num}話.html` 命名，讓 EditWindow 的 `display_title` 能正確顯示於主視窗標題列與另存新檔預設檔名
*   `MainWindow._auto_copy`: 提取後自動複製（設定面板）
*   `MainWindow._batch_folder`: 批次搜尋資料夾路徑（批次搜尋面板以 callback 回寫）
*   `MainWindow._editor_bg_color`: 編輯器背景色（持久化為 `editor_bg_color`）
*   `MainWindow.url_history`: URL 讀取歷史（無上限）。每筆條目 `{url, title, [work_title], [author]}`：`work_title` / `author` 是戳印欄位，僅在「另存新檔」（編輯器 `_save_as`，含暫存檔首次落地）或「替換翻譯並儲存」（`apply_translation_and_save`）成功時，由 `stamp_url_history_meta` 寫入當下的作品標題與作者；點該筆歷史重抓時，主程式 `_apply_url_history_meta` 會把 `work_title` 套回 `doc_title`、`author` 套回 `MainWindow._author_name` 並呼叫 `UrlFetchWindow.on_author_updated()` 同步面板的作者欄位。Ctrl+S 覆寫既有檔案**不觸發**戳印。
*   `MainWindow.url_related_links`: 當前頁面的關聯記事連結清單
*   `MainWindow.current_url`: 當前讀取的網址
*   `EditWindow.editor` (`aa_edit_qt.py`): 編輯器主要 `QTextEdit`，所有後處理動作（對齊、上色、搜尋等）皆作用於此。
