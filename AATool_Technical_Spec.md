# AA 創作翻譯輔助小工具 - AI 技術規格書（索引）

內文依章節拆在 [docs/spec/](docs/spec/)，節號沿用拆檔前的編號，程式註解與文件裡的「SPEC §4.x」查下表即可。

**查法**：先用下表找到檔案；知道 function 或設定鍵名稱時，直接在 `docs/spec/` 用 Grep（`output_mode: content` 加 `-o`）取得檔名與行號，再用 Read 的 offset／limit 讀命中處前後。

**寫法**：改到哪個功能就改該檔對應的條目。只寫現行行為與「為什麼這樣做、哪些做法試過不行」；版本沿革寫在 [CHANGELOG.md](CHANGELOG.md) 與 commit message，被取代的舊行為直接改掉或刪掉，不要留「以下為舊作法」。單一段落超過約 1,500 bytes 就拆成子項目。新增章節時在下表補一列。

| 節 | 內容 | 主要程式 | 檔案 |
|---|---|---|---|
| 1 | 檔案組成、技術棧、設定／暫存檔與設定鍵、字體設計 | 全部、`settings_manager`、`app_paths` | [1-architecture](docs/spec/1-architecture.md) |
| 2、3 | 核心工作流程、主要模式 | `aa_main_qt.py` | [2-3-workflow-modes](docs/spec/2-3-workflow-modes.md) |
| 4.1 | 文本提取：過濾、後處理、去重、單字特別提取、輸出排序 | `text_extraction` | [4.1-extraction](docs/spec/4.1-extraction.md) |
| 4.1 | 實驗性日文提取演算法（錨點、評分、名牌救援、右端對話區） | `text_extraction` | [4.1-extraction-experimental](docs/spec/4.1-extraction-experimental.md) |
| 4.2 | 加入自訂過濾器、分割複製、指定範圍複製 | `aa_main_qt.py` | [4.2-copy-filter](docs/spec/4.2-copy-filter.md) |
| 4.3 | 替換翻譯、補空白、錯誤 ID 修正、術語表套用（避開 AA、平假名／片假名） | `translation_engine` | [4.3-apply-translation](docs/spec/4.3-apply-translation.md) |
| 4.4 | 編輯器：全文替換、上色、補／消空白、對話框對齊、行高、復原、儲存鈕 | `aa_edit_qt.py`、`bubble_alignment` | [4.4-editor-editing](docs/spec/4.4-editor-editing.md) |
| 4.4 | 編輯器：檢視模式（Alt+1～5）、所見即所得、原文比對、側欄面板、失敗案例收集、返回與未儲存保護 | `aa_edit_qt.py` | [4.4-editor-views](docs/spec/4.4-editor-views.md) |
| 4.5 | 網址讀取：面板、讀取紀錄、忽略留言、暫存、章節號碼 | `aa_url_fetch_qt.py`、`aa_main_qt.py` | [4.5-url-fetch-ui](docs/spec/4.5-url-fetch-ui.md) |
| 4.5 | 網址讀取：網域分派與各站解析器 | `url_fetcher` | [4.5-url-fetch-sites](docs/spec/4.5-url-fetch-sites.md) |
| 4.5 | 網址讀取：空行、顏色標籤、作者標頭格式、骰子留言、編碼 | `url_fetcher` | [4.5-url-fetch-posts](docs/spec/4.5-url-fetch-posts.md) |
| 4.5 | 網址讀取：https、重試、連線診斷、代理、年齡閘門 | `url_fetcher`、`net_proxy` | [4.5-url-fetch-network](docs/spec/4.5-url-fetch-network.md) |
| 4.6 | 批次搜尋 | `aa_batch_search_qt.py`、`text_merge` | [4.6-batch-search](docs/spec/4.6-batch-search.md) |
| 4.7 | 狀態讀寫、裝載、HTML 匯出入 | `settings_manager`、`html_io` | [4.7-state-io](docs/spec/4.7-state-io.md) |
| 4.8 | UI 通知 | `qt_helpers` | [4.8-notifications](docs/spec/4.8-notifications.md) |
| 4.9 | Wiki 角色日中對照抓取 | `wiki_name_fetcher`、`aa_wiki_name_dialog_qt.py` | [4.9-wiki-names](docs/spec/4.9-wiki-names.md) |
| 4.12 | 全域設定面板各項設定 | `aa_settings_dialog_qt.py` | [4.12-settings-dialog](docs/spec/4.12-settings-dialog.md) |
| 4.13 | 自動翻譯：主流程、審查／未翻譯／格式偵測、錯誤處置、補翻、循環、檔名與資料夾 | `aa_auto_translate.py` | [4.13-auto-translate-flow](docs/spec/4.13-auto-translate-flow.md) |
| 4.13 | 自動翻譯：瀏覽器後端（登入、送出、擬人操作、模型切換、額度等待、Debug Log） | `gemini_web` | [4.13-auto-translate-browser](docs/spec/4.13-auto-translate-browser.md) |
| 4.13 | 自動翻譯：面板欄位、手動網址清單、作者頁模式 | `aa_auto_translate_qt.py`、`aa_author_works_qt.py`、`r401_index` | [4.13-auto-translate-gui](docs/spec/4.13-auto-translate-gui.md) |
| 4.13 | 自動翻譯：後端切換、API 後端、瀏覽器＋API、金鑰、Prompt、API 重試 | `gemini_api`、`openai_api`、`hybrid_session`、`secure_store` | [4.13-auto-translate-api](docs/spec/4.13-auto-translate-api.md) |
| 4.14 | 解析度／高 DPI 適配 | `qt_helpers`、`check_ui_layout.py` | [4.14-ui-scaling](docs/spec/4.14-ui-scaling.md) |
| 4.15 | 閱讀順序編號 | `reading_order` | [4.15-reading-order](docs/spec/4.15-reading-order.md) |
| 4.16 | 自動更新與發佈附件 | `updater`、`release_assets.py` | [4.16-auto-update](docs/spec/4.16-auto-update.md) |
| 4.17 | 手機遠端控制 | `remote_control`、`aa_remote_mirror_qt.py` | [4.17-remote-control](docs/spec/4.17-remote-control.md) |
| 4.18 | 追更清單 | `watch_list`、`aa_watch_list_qt.py` | [4.18-watch-list](docs/spec/4.18-watch-list.md) |
| 4.19 | AI 校稿素材匯出 | `proofread_export`、`aa_proofread_qt.py` | [4.19-proofread-export](docs/spec/4.19-proofread-export.md) |
| 5 | UI 介面關聯變數 | `aa_main_qt.py` | [5-ui-variables](docs/spec/5-ui-variables.md) |
| 6 | 開發注意事項（字寬量測、長度優先替換、術語表語法、行號偏移） | 全部 | [6-dev-notes](docs/spec/6-dev-notes.md) |

主程式類別為 `MainWindow(QMainWindow)`（`aa_main_qt.py`），翻譯面板為 `TranslatePanel(QWidget)`；沒寫副檔名的模組都在 `aa_tool/`。
