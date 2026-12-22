## 2. 核心目標與工作流程 (Core Workflow)
主要目標為協助使用者翻譯帶有 ASCII Art (AA) 圖像的漫畫文本，並**在替換成中文翻譯時，自動計算字元差異並補上全形空白**，以避免 AA 圖案因語系字元長度差異而引發的排版崩壞。
*   **Step 1**: 貼上或從網址讀取包含 AA 圖與日文原文的原始文本至「原始文本」區塊。
*   **Step 2**: 點擊「提取日文」，系統將基於規則與正則表達式，提取出需要翻譯的純文字片段，附加三位數行號流水號 ID (`001-1|text`)。
*   **Step 3**: 將提取出的列表交由外部（如 ChatGPT 或 Claude）翻譯後，將對應的翻譯結果貼回「翻譯結果」區塊。
*   **Step 4**: 點擊「替換翻譯並編輯」，系統執行精準的文本替換、術語替換（包含全文術語覆蓋）與自動補全形空白的機制。
*   **Step 5**: 進入全螢幕或內嵌預覽視窗，在最終文本上進行微調（自動對話框、選區上色、對齊等），完成後點擊儲存匯出為 `.html`。

## 3. 主要模式 (Application Modes)
主視窗以 `QStackedWidget`（v2.83 起為子類別 `_CurrentPageStack`：`sizeHint`／`minimumSizeHint` 只看目前這一頁，換頁時 `updateGeometry`——原生的取所有頁面最大值，開過自動翻譯頁後每頁都被撐高）管理五個面板；`MainWindow` 另以 `setMinimumSize(800, 480)` 固定視窗最小尺寸，使版面最小尺寸隨換頁改變時不再改動視窗（Windows 上的 Qt 在最小尺寸改變時會重設最大化視窗的大小，算錯就超出螢幕、底部被工作列蓋住）。由 `MainWindow` 以 `show_translate_panel()` / `show_edit_panel()` / `show_batch_panel()` / `open_url_fetch_qt()` / `show_auto_translate_panel()` 切換：
*   **index 0 — `TranslatePanel`**（翻譯主面板，預設）
*   **index 1 — `EditWindow`**（HTML 編輯，來自 `aa_edit_qt.py`，內嵌）
*   **index 2 — `BatchSearchWindow`**（批次搜尋，來自 `aa_batch_search_qt.py`，內嵌）
*   **index 3 — `UrlFetchWindow`**（網址讀取，來自 `aa_url_fetch_qt.py`，內嵌）
*   **index 4 — `AutoTranslatePanel`**（自動翻譯，來自 `aa_auto_translate_qt.py`，內嵌）

進入批次搜尋、網址讀取、自動翻譯面板時會顯示頂部 `_nav_bar` 返回列（編輯面板不顯示，用編輯器自己的「返回」鈕）；所有面板均為 in-process，不開獨立視窗（詳見 4.5）。

主視窗工具列（`TranslatePanel._build_toolbar`）在「批次搜尋」按鈕右側另提供「編輯模式」按鈕，對應 `MainWindow.resume_edit_panel()`：若目前有開啟中的 `EditWindow`，會直接切回編輯面板，避免從編輯模式誤按返回後需要重新走流程。

主視窗標題「AA 創作翻譯輔助小工具」右側提供 **⚙ 設定按鈕**，對應 `MainWindow.toggle_settings_panel()`，以浮層面板開合呈現（詳見 §4.12）。

主視窗右上工具列亦提供 **📂 檔案列表按鈕**（位於 🧪 實驗性功能左側），對應 `MainWindow.toggle_file_list_panel()`：以子 widget 浮層方式疊在內容區右上角（`_position_file_list_panel`），深灰底（`#343a40`）配深色清單，與工具列風格一致；header 含標題、檔案計數、**「上一話／下一話」鈕（v2.88）**與「✕」關閉鈕，Esc 亦可關閉。上一話／下一話 → `_open_adjacent_file(delta)`：以 `_refresh_file_list_panel()` 記下的 `_file_list_current_pos`（目前檔案在清單中的列號，不在清單為 -1）往前／後找**第一個有 `<pre>` 的檔**（v3.45：index.html 等不可編輯的檔一律跳過，找不到回傳 False）交給 `_on_file_list_item_activated`，行為與點清單項目完全相同（關閉浮層、走 `_open_html_path`）；目前檔案是第一／最後一個或不在清單時對應的鈕停用。
*   `_position_file_list_panel` 的寬度下限改取 `minimumSizeHint().width()`，避免 header 變寬後面板被 Qt 撐出內容區右緣。浮層以 `Qt.WindowType.Popup` 旗標建立（top-level，Qt 內建「點面板外即自動關閉」並攔下該次點擊，避免穿透回工具列按鈕造成重新開啟）；座標走 `central.mapToGlobal()` 轉成螢幕全域座標。列出 `_last_opened_file` 所在資料夾的**全部** `.html` / `.htm` 檔（依檔名**自然排序**：連續數字當整數比較，「第6話」排在「第69話」之前），目前檔案置中（`scrollToItem(..., PositionAtCenter)`）並粗體標示，整份列表可上下捲動。清單項目顯示不含副檔名的檔名、靠左對齊（`AlignLeft`），tooltip 為完整檔名；檔名超過 30 字時先手動中間省略（前 14 字 + `...` + 後 13 字），`QListWidget` 另設 `TextElideMode.ElideMiddle`、關閉水平捲軸，面板寬度仍不足時由 Qt 再做一次中間省略，開頭的作品名與結尾的話數都看得到。
*   雙擊／Enter → `_on_file_list_item_activated` → `_open_html_path(file)`（與 `import_html` 共用：讀 `<pre>`、套用 `_load_cache_entry_for_file` 還原暫存原文／提取／翻譯，再呼叫 `show_edit_panel`）。記錄寫入發生在 `show_edit_panel` 入口：`is_temp_file=False` 時把 `file_path` 存入 `_last_opened_file`，並持久化於 `aa_settings_cache.json` 的 `last_opened_file`；開啟中的浮層會同步重新整理。`EditWindow` 工具列亦放置「📂 檔案列表」按鈕（位於「💾 儲存」右側、「← 返回」左側；同步移除舊有「📕 用語集」按鈕，Alt+5 快捷鍵與用語集側面板仍保留），透過建構參數 `on_open_file_list=MainWindow.toggle_file_list_panel` 觸發同一浮層。
*   **右鍵點該按鈕直接開啟下一話（v2.91）**：`EditWindow._open_next_file()` → 建構參數 `on_next_file=MainWindow.open_next_file`；後者不顯示浮層，先 `_build_file_list_panel()` + `_refresh_file_list_panel()` 取得最新清單與目前位置，有下一話就走 `_open_adjacent_file(1)`（與浮層的「下一話」鈕同一條路徑）並回傳 True，沒有則回傳 False，由編輯器狀態列顯示「⚠️ 沒有下一話」。基準同浮層，是 `_last_opened_file`（編輯器正開著未存檔的暫存內容時，指的是最後一次開啟的實體檔）。主畫面工具列的「📂 檔案列表」按鈕沒有右鍵行為。
