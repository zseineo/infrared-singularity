## 6. 給後續開發維護 AI 的系統提示 (For AI Agents)
1.  **確保對齊機制的字體計算**: **所有會把補白寫進檔案的對齊功能（Alt+Q、對話框(全)、對齊上一行）一律以「存檔 HTML 在瀏覽器中的字寬」量測**：`EditWindow._measurer = QtFontMeasurer(_saved_html_qfont())`＝MS PGothic 16px＋`PreferFullHinting`（整數字寬：全形空白 11、半形 5、點 3）。**不可改用編輯器目前的字體**（v3.41 以前如此，看稿字體會改變存檔內容：MS PGothic 約 50% 的框在瀏覽器歪掉），也**不可拿掉 hinting 或改用 pt**。代價是用其他字體看稿時修好的框在編輯器裡可能略歪，屬預期行為，以存檔為準。若修改 `html_io` 樣板的字型或字級，須同步改 `_saved_html_qfont()`／`SAVED_HTML_FONT_PX`。另存時內嵌字型、或原檔自訂 `<head>` 用了別的字型時不另外換算。**切勿改變預設字體設定**（`DEFAULT_EDITOR_FONT`）。
2.  **效能考量**: 處理長文本時 `re.sub` 或大量 `QTextEdit` 修改 (`setPlainText`, 逐行 insert) 會造成一定延遲。必要時請以 string method 替代，或一次性取出大量 list 再 `'\n'.join()` 放回，減少 GUI 卡頓。
3.  **保持替換長度優先排序規矩**: 修改 `apply_translation()` 邏輯時，必須延續「由原文長度遞減排序 (`valid_ids.sort`) 後再 replace」，否則疊加翻譯文將互相破壞（如先替「あ」再替「あはは」）。
4.  **術語表有兩張（臨時 UI 已隱藏）**: 一般術語表 (`glossary_text`) 與臨時術語表 (`glossary_text_temp`)。臨時術語表的 UI 在主視窗已被隱藏（不加入 layout、無 tab 切換），但物件保留供 cache / `AA_Settings.json` I/O 使用；資料載入後仍會合併到 `get_combined_glossary()`。所有需要套用術語的地方仍應呼叫 `get_combined_glossary()` 合併後使用。
5.  **術語表重複偵測**: 貼上術語時，系統會自動掃描**一般術語表**中等號左邊的原文是否重複（臨時 UI 已隱藏，不再參與檢查）。若偵測到重複，會在術語表標題旁顯示警告，並出現「跳到重複」按鈕，可循環跳躍至每個重複項目。對應 Function: `_check_glossary_duplicates()`、`_jump_to_glossary_dup()`。

    **Key/Value 含空白的處理**：所有術語表處理路徑（`parse_glossary` / `_check_glossary_duplicates` / `merge_glossary_diff` / 編輯器全文替換 `_replace_all` / 存入術語 `_save_glossary_entry`）共用 `decode_glossary_term()` 與 `encode_glossary_term()`（位於 `aa_tool/translation_engine.py`）。規則：
    - **預設**：剝除外圍空白、保留內部空白。`Hello World = 哈囉 世界` → `key="Hello World"`、`value="哈囉 世界"`；`term=val` 與 `term = val` 視為同一條規則。
    - **保留外圍空白**：以半形 backtick `` `...` `` 包覆 key 或 value，backtick 內的空白完整保留，backtick 本身被剝除。選 backtick 的原因：1) 鍵盤可直接打、2) CJK 內文與一般日中翻譯內容幾乎不會出現、3) 比 ASCII 雙引號 `"` 更不易誤觸（少數作品會用半形雙引號）。例：
        - `` ` は？`=` 蛤？` `` → key=` は？`、value=` 蛤？`（用於日文標點前的視覺空白也要納入比對）
        - `` ` Trooper `=Trooper `` → key=` Trooper `、value=`Trooper`（消除英文詞兩側的空白）
    - 兩側可獨立決定要不要包 backtick（`` ` 帶空白 `=不帶空白 `` 合法）。`re.escape` 處理 key 中的空白/符號，regex 單輪掃描照常匹配。
    - **重複偵測與 merge**：`` ` Trooper `=… `` 與 `Trooper=…` 因 decode 後 key 不同（前者含空白），會被當作**不同條目**保留而非互相覆蓋。
    - **編輯器全文替換輸入框**也支援同樣語法：在「原文」欄輸入 `` ` Trooper ` ``、「翻譯」欄輸入 `Trooper`，會精確比對含空白的字串。
    - **存入術語**會用 `encode_glossary_term()` 自動處理：若值有外圍空白會用 backtick 包好寫入術語表，下次解析可正確還原；無空白則原樣寫入避免雜訊。
    - **拆分標記 `\X`**：術語行中若在某個分隔字元前加上反斜線 `\`，該條目會被展開成多條子條目。規則：偵測 key 中最前面的 `\X`（X 為任意字元），以 `\X` 為標記將 key 與 value 各自切割，切割數量須一致才展開，否則視為普通條目。對應 Function: `expand_glossary_entry(key, value)` in `aa_tool/translation_engine.py`。作用範圍：`parse_glossary`（術語表）、編輯器全文替換 `_replace_all`、批次搜尋快捷搜尋 `_parse_glossary_entries`。例：
        - `ライザリン\・シュタウト=萊莎琳\・斯托特` → `ライザリン=萊莎琳`、`シュタウト=斯托特`
        - 拆分後各部分執行 `strip()` 去除外圍空白。
5.  **批次操作的行號偏移**: `batch_replace_all()` 採用「由下而上」或「由行尾至行首」逐筆替換策略，以避免替換後行號/字元位置偏移。新增類似功能時請維持此慣例（`adjust_all_bubbles()` 例外：不增減行數，且並排框必須由左到右）。
6.  **URL 讀取功能**: `parse_page_html()`（於 `aa_tool/url_fetcher.py`）以 `_DOMAIN_PARSERS` 對應表分派到各網域專屬解析器 (`_parse_default` / `_parse_himanatokiniyaruo` / `_parse_fc2blog` / `_parse_yaruobook`)。新增網站支援時，需撰寫新的 `_parse_XXX` 函式並註冊至該對應表；若作者標頭格式不同，亦需擴充 `_is_author_post()` 的匹配規則。**未知網域**會自動依序嘗試所有解析器（預設優先），回傳第一個非空內文的結果；因此新網站若與既有格式類似，即使尚未註冊也可能直接可用。
