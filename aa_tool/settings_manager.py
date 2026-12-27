import json
import os
import time
from dataclasses import dataclass, field

from .constants import (
    DEFAULT_BASE_REGEX, DEFAULT_INVALID_REGEX, DEFAULT_SYMBOL_REGEX,
    DEFAULT_BG_COLOR, DEFAULT_FG_COLOR,
)
from .file_lock import locked_file

# _atomic_write_json：os.replace 遇到「存取被拒」的重試次數與間隔（秒）
_REPLACE_RETRIES = 10
_REPLACE_RETRY_WAIT = 0.15


def merge_glossary_diff(existing: str, current: str) -> str:
    """以等號左側為 key 合併兩段術語表文字。

    - 檔案中已有的 key：若 current 也有 → 用 current 的整行覆蓋；否則保留檔上行。
    - current 中的新 key（不在 existing 內）：依出現順序 prepend 到**最上面**
      （新加入的用語顯示在頂端，配合 `_save_glossary_entry` 的置頂行為）。
    - 空行 / 不含等號的行：原樣保留（existing 在前，current 新增的接在末端）。

    Key 比對與 `parse_glossary()` / `_check_glossary_duplicates()` 一致：
    走 `decode_glossary_term`（無引號 → strip；`"..."` → 保留外圍空白）。
    所以 `term=val` 和 `term = val`、` term=val ` 都會被視為同一條規則；
    `" Trooper "=…` 與 `Trooper=…` 則視為**不同** key（前者保留外圍空白）。
    """
    from .translation_engine import decode_glossary_term

    def parse_lines(text: str):
        for raw in (text or "").splitlines():
            line = raw.rstrip('\r')
            if '=' in line:
                key = decode_glossary_term(line.split('=', 1)[0])
                yield key, line, True
            else:
                yield None, line, False

    cur_map: dict[str, str] = {}
    cur_keys_order: list[str] = []
    cur_extra_lines: list[str] = []
    for key, line, has_eq in parse_lines(current):
        if has_eq:
            if key not in cur_map:
                cur_keys_order.append(key)
            cur_map[key] = line
        else:
            cur_extra_lines.append(line)

    existing_keys: set[str] = set()
    existing_out: list[str] = []
    seen_extra: set[str] = set()
    for key, line, has_eq in parse_lines(existing):
        if has_eq:
            existing_keys.add(key)
            existing_out.append(cur_map[key] if key in cur_map else line)
        else:
            existing_out.append(line)
            seen_extra.add(line)

    # current 中的新 key 置頂；existing 既有行維持原順序接在後面
    new_keys_out = [cur_map[key] for key in cur_keys_order
                    if key not in existing_keys]
    extra_out: list[str] = []
    for line in cur_extra_lines:
        if line not in seen_extra:
            extra_out.append(line)
            seen_extra.add(line)

    return "\n".join(new_keys_out + existing_out + extra_out)


def merge_filter_diff(existing: str, current: str) -> str:
    """以整行為 key 合併自訂過濾規則。檔上行先保留，current 中的新行 append。"""
    out_lines: list[str] = []
    seen: set[str] = set()
    for raw in (existing or "").splitlines():
        line = raw.rstrip('\r')
        out_lines.append(line)
        seen.add(line)
    for raw in (current or "").splitlines():
        line = raw.rstrip('\r')
        if line not in seen:
            out_lines.append(line)
            seen.add(line)
    return "\n".join(out_lines)


@dataclass
class AppSettings:
    """AA_Settings.json 對應的資料結構。"""
    base_regex: str = DEFAULT_BASE_REGEX
    invalid_regex: str = DEFAULT_INVALID_REGEX
    symbol_regex: str = DEFAULT_SYMBOL_REGEX
    filter_text: str = ""
    glossary: str = ""
    glossary_temp: str = ""


@dataclass
class AppCache:
    """aa_settings_cache.json 對應的資料結構。"""
    source_text: str = ""
    filter_text: str = ""
    glossary_text: str = ""
    glossary_text_temp: str = ""
    doc_title: str = ""
    doc_num: str = "1"
    bg_color: str = DEFAULT_BG_COLOR
    fg_color: str = DEFAULT_FG_COLOR
    preview_text: str = ""
    url_history: list = field(default_factory=list)
    url_related_links: list = field(default_factory=list)
    current_url: str = ""
    auto_copy: bool = False
    batch_folder: str = ""
    batch_include_subfolders: bool = False   # 批次搜尋「含子資料夾」（v3.53）
    batch_one_per_file: bool = False   # 批次搜尋「每檔一筆」（v3.54）
    ai_proofread_out_dir: str = ""   # AI 校稿素材匯出位置（v3.55）
    author_name: str = ""
    author_only: bool = False
    keep_dice_posts: bool = False   # 忽略留言時保留含骰子的留言（v3.51）
    work_history: list = field(default_factory=list)
    editor_font_family: str = "MS PGothic"
    editor_font_size: int = 12
    editor_line_height: int = 120
    last_open_dir: str = ""
    # 最後在編輯器中開啟過的 HTML 檔案絕對路徑；首頁「📂 檔案列表」浮層
    # 以此檔的所在資料夾列出相鄰檔案（依檔名排序、前後各 10 個）。
    last_opened_file: str = ""
    editor_bg_color: str = "#ffffff"
    work_history_limit: int = 10
    fetch_history_limit: int = 50
    original_cache_limit: int = 5000
    # 原文暫存是否已換成「一筆一檔」的新儲存區（v2.51）。False＝這份設定還是
    # 舊格式時代的，載入時會把 original_cache_limit 從舊上限（最多 1000，為了
    # 控制單一 JSON 整包重寫的成本）提升為新預設，之後就尊重使用者的設定。
    orig_cache_store_v2: bool = False
    glossary_auto_search: bool = True
    glossary_translation_only: bool = False
    diff_save_mode: bool = False
    editor_default_wysiwyg: bool = False
    # 編輯器內按複製（Ctrl+C／右鍵）時，是否自動把複製內容填入全文替換的原文框
    editor_copy_to_replace: bool = False
    # 開啟檔案時原文暫存沒有這一話 → 自動執行一次編輯器「🔎 重找原文」
    editor_auto_refind_original: bool = False
    # Debug 模式（開發用）：編輯器 F1 與右鍵選單「加入漏抓／誤抓／誤嵌」才作用，
    # 把失敗案例寫入 testcase/failcase.txt。預設關閉。
    debug_mode: bool = False
    # 編輯器全文替換勾選「存入術語」時，是否同步加入批次搜尋的「快速替換」面板
    glossary_sync_to_batch_quick: bool = False
    # 另存新檔時是否把字型 Base64 內嵌到 <head>（離線手機可正確顯示，
    # 代價是檔案會增大約 1MB+）；覆蓋舊檔（Ctrl+S、批次搜尋）時不寫入。
    embed_font_in_html: bool = False
    embed_font_name: str = "monapo"
    # 編輯器右側「局部重套用」面板（Alt+4）的持久化狀態：
    # - side_panel_width：面板寬度（px）；0 表示沿用預設 splitter 比例
    # - side_auto_scroll：「自動捲動」勾選框狀態
    side_panel_width: int = 0
    side_auto_scroll: bool = False
    # 編輯器「用語集」面板（Alt+5）寬度（px）；0 表示沿用預設 splitter 比例
    glossary_panel_width: int = 0
    # 韓文提取模式：開啟後 base_regex 改用 DEFAULT_BASE_REGEX_KO
    korean_mode: bool = False
    # 實驗性日文提取演算法：錨點掃描 + 邊界擴展 + 分數制過濾。
    # 目的：減少 AA 圖中夾雜少量合法字元時的誤提取。預設關閉，由設定 dialog 切換。
    experimental_extraction: bool = False
    # 實驗性：替換翻譯時，若被替換原文的「右側」殘留內容像 AA 圖（沿用實驗提取
    # 演算法的 AA 噪聲判定）且譯文較短，則於譯文後補等量全形空白。預設關閉。
    pad_right_aa: bool = False
    # 實驗性：套用術語表時，略過疑似落在 AA 圖上的命中，避免術語表把 AA 圖中
    # 剛好等於某術語 key 的片假名碎片誤替換掉。預設關閉。
    glossary_avoid_aa: bool = False
    # 套用術語表時，原文 key 的平假名↔片假名互換變體也一併套用（例：術語
    # `ライザ=萊莎` 同時等同 `らいざ=萊莎`）。預設關閉。
    glossary_kana_fold: bool = False
    # 套用翻譯前，嘗試修正譯文中「流水號寫錯」的 ID（AI 把 564-1 回成 564-4）。
    # 只在嚴格條件下才改，見 translation_engine.repair_translation_ids。預設關閉。
    fix_translation_ids: bool = False
    # 提取日文後，若提取出的文字與術語表中某條術語的「原文」完全相同（含空白
    # 一字不差），則從提取結果中剔除——避免把已會被全文替換的術語再列出來翻譯。
    # 影響：主畫面提取、自動翻譯 _extract、單字假名提取 三條路徑。預設關閉。
    glossary_skip_extract: bool = False
    # 「存入術語」（編輯器全文替換、批次搜尋加入術語等）後，是否自動把一般術語表
    # 永久寫入 AA_Settings.json（依「僅儲存差異」設定合併/覆蓋）。預設關閉。
    glossary_auto_persist: bool = False
    # 「補空白」按鈕在每個字元之間插入的全形空白數量（1~3）。
    pad_space_count: int = 2
    # 網址讀取成功且有正確辨識標題時，自動把標題填入作品名稱框。
    fetch_auto_fill_title: bool = False
    # 代理伺服器（空＝直連／沿用系統設定）。抓網頁與 API 翻譯**分開設定**：
    # 被封鎖的通常是來源站台（實例：中國大陸連 FC2），API 端點多半直連更快。
    # 格式如 http://127.0.0.1:7890（Clash 預設）或 127.0.0.1:10809（v2rayN）。
    fetch_proxy_url: str = ""
    api_proxy_url: str = ""
    # 手機遠端控制自動翻譯（v3.29，aa_tool/remote_control.py）：預設關閉；
    # remote_token 為存取密鑰（第一次啟用時產生，「重設密鑰」可換）
    remote_enabled: bool = False
    remote_port: int = 8765
    remote_token: str = ""
    # 追更清單（v3.46，aa_tool/watch_list.py）：[{url, title, new, checked_at, error}]；
    # watch_checked_date＝最後一次自動檢查的日期（YYYY-MM-DD），每天第一次開程式才自動檢查
    watch_list: list = field(default_factory=list)
    watch_checked_date: str = ""
    # 主畫面「填入翻譯」旁的核取框：讀取新的一話（上一話／下一話／網址讀取）
    # 成功後自動清空「填入翻譯」欄，避免舊譯文殘留被誤用。預設關閉。
    fetch_clear_ai_text: bool = False
    # ── 自動翻譯（aa_auto_translate.py / gemini_web.py）──
    # gemini_gem_url：使用者固定用來翻譯 AA 的 Gemini Gem 網址。
    # gemini_profile_dir：Playwright 持久化瀏覽器 profile 目錄（空 = 用 %TEMP% 預設）。
    # gemini_max_per_session：同一對話 session 最多翻譯幾次，超過自動開新對話。
    # gemini_selectors：DOM 選擇器覆寫（Gemini 改版時可在此手動修正）。
    # auto_translate_out_dir：自動翻譯輸出資料夾（記住上次選擇）。
    gemini_gem_url: str = ""
    gemini_profile_dir: str = ""
    gemini_max_per_session: int = 3
    # gemini_input_method：填入輸入框的方式 fill／quill／clipboard（見 gemini_web.INPUT_METHODS）。
    gemini_input_method: str = "fill"
    # 擬人操作的滑鼠直接移動（v3.21）：不在頁面閒晃、移動較快
    gemini_human_direct: bool = False
    # gemini_thinking_level：瀏覽器模式每個新對話把思考程度調成 low／medium／high；
    # 空字串＝不調整（v3.07；取代 v3.05 的 gemini_extended_thinking 開關）。
    gemini_thinking_level: str = ""
    # gemini_send_method：按送出的方式 program／human（見 gemini_web.SEND_METHODS）。
    gemini_send_method: str = "program"
    gemini_selectors: dict = field(default_factory=dict)
    auto_translate_out_dir: str = ""
    auto_translate_count: int = 5
    auto_translate_until_last: bool = False
    # auto_translate_url_list：手動網址清單（原始文字，一行一個網址）。非空時自動
    # 翻譯整批照清單順序跑、不依關聯記事找下一話——供關聯記事尚未支援的站台使用。
    auto_translate_url_list: str = ""
    # auto_translate_author_picks：作者頁模式的作品選擇 {作者編號: {"on": [作品編號],
    # "off": [作品編號]}}（on＝勾選、off＝沒勾；同時記下每部作品選了哪個站的版本）。
    auto_translate_author_picks: dict = field(default_factory=dict)
    # auto_translate_skip_existing：翻譯前若輸出資料夾已有同名檔則跳過該話
    # （重跑批次時略過已完成的話、省 API 額度）。預設關閉。
    auto_translate_skip_existing: bool = False
    # auto_translate_append_mode：對應主畫面「加入翻譯」（True，保留原文、翻譯附在
    # 原文之後）／「替換翻譯」（False，以翻譯取代原文）。自動翻譯一律直接存檔、不進
    # 編輯器。預設 False（替換）。
    auto_translate_append_mode: bool = False
    # auto_translate_mask_words：送給 AI 前把「過濾詞清單」裡的關鍵字換成 ○（每字
    # 一個），降低被審查擋下的機率；清單為原始文字，一行一個詞（非正則）。預設關閉。
    auto_translate_mask_words: bool = False
    auto_translate_mask_word_list: str = ""
    # auto_translate_output_kw：譯文關鍵字檢查——譯文出現關鍵字時依各詞設定暫停／
    # 停止／跳過。規則為 [{"word": 詞, "action": "pause"|"stop"|"skip"}]（直接比對
    # 文字，非正則）。預設關閉。
    auto_translate_output_kw: bool = False
    auto_translate_output_kw_rules: list = field(default_factory=list)
    # auto_translate_loop：循環翻譯——新的話都跑完後，重翻本批因翻譯失敗而跳過的話，
    # 直到「成功話數 ÷ 本批話數」≥ auto_translate_loop_ratio（%）。預設關閉。
    auto_translate_loop: bool = False
    auto_translate_loop_ratio: int = 100
    # 循環翻譯連續幾輪沒有任何一話翻成功就停止（0＝不限，達標才停）。
    auto_translate_loop_idle_rounds: int = 3
    # 標題過濾「讀取網址時自動帶入」：起始網址一換就帶入作品名。預設關閉。
    auto_translate_title_auto: bool = False
    # 自動翻譯「產生 Debug Log」：每次執行在 debug_logs/ 寫詳細記錄檔。預設關閉。
    auto_translate_debug_log: bool = False
    # 自動翻譯面板分隔線位置（拖過就記住）：左右＝[設定區, Log]、上下＝[設定, 進度一覽]。
    # 空＝用預設比例。
    auto_translate_split_h: list = field(default_factory=list)
    auto_translate_split_v: list = field(default_factory=list)
    # auto_translate_error_policy：連線設定「進階設定」——各種錯誤要中斷或重試，
    # {項目: "stop"|"retry"}（項目見 gemini_web.ERROR_POLICY_DEFAULTS）。面板只存
    # 與預設不同的項目；缺的項目用預設（＝v2.40 以前的固定行為）。
    auto_translate_error_policy: dict = field(default_factory=dict)
    # auto_translate_group_by_series：在輸出資料夾下依作品名開一層子資料夾存放
    # （整批共用同一個、已存在就沿用）。資料夾名本身刻意**不持久化**——它由起始
    # 網址／作品名稱欄位決定，記住舊值會在換作品時把新作品存進舊資料夾。
    auto_translate_group_by_series: bool = False
    # auto_translate_auto_number：自動產生編號（結束後依投稿日期替作品資料夾檔名編號）
    auto_translate_auto_number: bool = False
    # 翻譯後端：'browser'（操控網頁版 Gemini）或 'api'（呼叫供應商 API）。
    translate_backend: str = "browser"
    # API 供應商：gemini / openai / claude / deepseek / glm / custom（見
    # aa_tool.openai_api.API_PROVIDERS）。gemini 走 GeminiApiSession，其餘走
    # ChatApiSession（OpenAI／Anthropic 相容）。
    api_provider: str = "gemini"
    # 單次 API 請求的讀取逾時（秒）。慢速／長輸出的模型（大型模型翻數百行 AA）
    # 常會超過預設值而逾時（逾時會等待後重試，每次都逾時就得調高）；
    # 由「連線設定 → API 逾時」調整。
    # 0 或缺值時各後端沿用自己的預設（openai_api/gemini_api 的 _TIMEOUT）。
    api_timeout: int = 600
    # 內文行數下限：讀到的非空行數低於它就當作沒讀成功（網址讀取不顯示、自動翻譯跳過
    # 該話）。由「連線設定 → 內文行數下限」調整，見 url_fetcher.set_min_content_lines。
    min_content_lines: int = 100
    # API 模式用的 Gemini 模型 id（見 aa_tool.gemini_api.API_MODELS）。
    # 保留原欄位：gemini 供應商仍讀此欄，維持既有配額邏輯不變。
    gemini_api_model: str = "gemini-3.8-flash"
    # 非 Gemini 供應商各自選定的模型 id：{供應商: model_id}。
    api_models: dict = field(default_factory=dict)
    # API 思考程度（v3.16）：{供應商: 值}，空白／沒有＝不送、用模型預設
    api_thinking_levels: dict = field(default_factory=dict)
    # API 思考開關（v3.17）：{供應商: "on"|"off"}，沒有＝不送；只有 DeepSeek／GLM／
    # Claude／自定義有獨立開關（見 openai_api「思考開關」註解）
    api_thinking_switches: dict = field(default_factory=dict)
    # 自定義供應商的額外請求參數（v3.17）：JSON 物件字串，合併進請求 body
    api_custom_extra_body: str = ""
    # 自定義（custom）供應商的 OpenAI 相容端點 base_url（含 /v1）。
    api_custom_base_url: str = ""
    # API 模式的系統指令（翻譯人設／要求）；金鑰另存於加密檔 aa_api_keys.dat。
    # 兩段 prompt 的差異（v1.69）：
    #   gemini_api_only_prompt   → 僅 API 模式送出（瀏覽器模式一律不送）
    #   gemini_api_system_prompt → API 模式送出；瀏覽器模式於 browser_use_gem=False 時也送
    gemini_api_only_prompt: str = ""
    gemini_api_system_prompt: str = ""
    # 瀏覽器模式是否使用 Gem（內建人設）：True 時瀏覽器模式「不送出」翻譯 Prompt
    # （只控制 gemini_api_system_prompt 那一段；gemini_api_only_prompt 在瀏覽器模式一律不送）。
    # 預設 True（多數使用者用 Gem）。
    browser_use_gem: bool = True
    # 要求的 Gemini 模型：neon / helium / any（v3.24 起 hydrogen 取代 flash、
    # v3.35 起 neon 取代 pro、v3.62 起 helium 取代 hydrogen 與 flash-lite）。
    # 翻譯中若偵測到模型與此不符，整批自動中止（讀不到模型字串時不阻擋，會在 Log 警告）。
    gemini_required_model: str = "neon"


# 已廢除的 Gemini API 型號（v3.07：3.5／3.7 系列）。設定檔存著它們時讀取改成預設型號，
# 免得一送出就回「模型不存在」。
RETIRED_API_MODELS = {"gemini-3.5-flash", "gemini-3.7-flash", "gemini-3.5-flash-lite"}
DEFAULT_GEMINI_API_MODEL = "gemini-3.8-flash"


class SettingsManager:
    """管理 AA_Settings.json 與 aa_settings_cache.json 的讀寫。

    純 I/O 層，不碰任何 UI widget。
    """

    def __init__(self, base_dir: str):
        self._base_dir = base_dir

    def get_settings_file(self) -> str:
        return os.path.join(self._base_dir, 'AA_Settings.json')

    def get_cache_file(self) -> str:
        return os.path.join(self._base_dir, 'aa_settings_cache.json')

    # ── AA_Settings.json ──

    def load_settings(self) -> AppSettings:
        """讀取 AA_Settings.json，回傳 AppSettings。找不到時回傳預設值。"""
        settings_file = self.get_settings_file()
        settings = AppSettings()
        if not os.path.exists(settings_file):
            return settings
        try:
            with open(settings_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            settings.base_regex = data.get('base_regex', settings.base_regex)
            settings.invalid_regex = data.get('invalid_regex', settings.invalid_regex)
            settings.symbol_regex = data.get('symbol_regex', settings.symbol_regex)
            settings.filter_text = data.get('filter', '')
            settings.glossary = data.get('glossary', '')
            settings.glossary_temp = data.get('glossary_temp', '')
        except Exception as e:
            print("AA_Settings.json load failed:", e)
        return settings

    def save_settings(self, settings: AppSettings) -> None:
        """將 AppSettings 寫入 AA_Settings.json。"""
        data = {
            'base_regex': settings.base_regex,
            'invalid_regex': settings.invalid_regex,
            'symbol_regex': settings.symbol_regex,
            'filter': settings.filter_text,
            'glossary': settings.glossary,
            'glossary_temp': settings.glossary_temp,
        }
        try:
            with open(self.get_settings_file(), 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print("AA_Settings.json save failed:", e)

    def save_regex_to_settings(self, base: str, invalid: str, symbol: str) -> None:
        """僅更新 AA_Settings.json 中的三條正則表達式，保留其他欄位。

        為維持「三條 regex 在前、filter/glossary 在後」的固定順序，
        這裡用全新 dict 重建後寫入；其他未知欄位則 append 在尾端，避免被丟棄。
        """
        settings_file = self.get_settings_file()
        existing: dict = {}
        if os.path.exists(settings_file):
            try:
                with open(settings_file, 'r', encoding='utf-8') as f:
                    existing = json.load(f)
            except Exception:
                pass
        ordered = {
            'base_regex': base,
            'invalid_regex': invalid,
            'symbol_regex': symbol,
            'filter': existing.get('filter', ''),
            'glossary': existing.get('glossary', ''),
            'glossary_temp': existing.get('glossary_temp', ''),
        }
        for k, v in existing.items():
            if k not in ordered:
                ordered[k] = v
        try:
            with open(settings_file, 'w', encoding='utf-8') as f:
                json.dump(ordered, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print("AA_Settings.json regex save failed:", e)

    # ── aa_settings_cache.json ──

    def load_cache(self) -> AppCache:
        """讀取 aa_settings_cache.json，回傳 AppCache。找不到時回傳預設值。"""
        cache_file = self.get_cache_file()
        cache = AppCache()
        if not os.path.exists(cache_file):
            return cache
        try:
            # 讀檔也拿同一把鎖：Windows 上檔案開著時另一個執行緒的 os.replace
            # 會被拒（自動翻譯背景執行緒讀設定時，主程式剛好在存檔）
            with locked_file(cache_file + '.lock'):
                with open(cache_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            cache.source_text = data.get('source_text', '').rstrip('\n')
            cache.filter_text = data.get('filter_text', '').rstrip('\n')
            cache.glossary_text = data.get('glossary_text', '').rstrip('\n')
            cache.glossary_text_temp = data.get('glossary_text_temp', '').rstrip('\n')
            cache.doc_title = data.get('doc_title', '')
            cache.doc_num = data.get('doc_num', '1')
            cache.bg_color = data.get('bg_color', DEFAULT_BG_COLOR)
            cache.fg_color = data.get('fg_color', DEFAULT_FG_COLOR)
            cache.preview_text = data.get('preview_text', '')
            cache.url_history = data.get('url_history', [])
            cache.current_url = data.get('current_url', '')
            raw_rel = data.get('url_related_links', [])
            if isinstance(raw_rel, dict):
                cache.url_related_links = list(raw_rel.get(cache.current_url, []))
            elif isinstance(raw_rel, list):
                # 舊格式：平鋪 list 即為目前 current_url 的連結
                cache.url_related_links = raw_rel
            else:
                cache.url_related_links = []
            cache.auto_copy = bool(data.get('auto_copy', False))
            cache.batch_folder = data.get('batch_folder', '')
            cache.batch_include_subfolders = bool(data.get('batch_include_subfolders', False))
            cache.batch_one_per_file = bool(data.get('batch_one_per_file', False))
            cache.ai_proofread_out_dir = str(data.get('ai_proofread_out_dir', '') or '')
            cache.author_name = data.get('author_name', '')
            cache.author_only = bool(data.get('author_only', False))
            cache.keep_dice_posts = bool(data.get('keep_dice_posts', False))
            cache.work_history = data.get('work_history', []) or []
            cache.editor_font_family = data.get(
                'editor_font_family', cache.editor_font_family)
            try:
                cache.editor_font_size = int(data.get(
                    'editor_font_size', cache.editor_font_size))
            except (TypeError, ValueError):
                pass
            try:
                cache.editor_line_height = int(data.get(
                    'editor_line_height', cache.editor_line_height))
            except (TypeError, ValueError):
                pass
            cache.last_open_dir = data.get('last_open_dir', '')
            cache.last_opened_file = data.get('last_opened_file', '')
            cache.editor_bg_color = data.get(
                'editor_bg_color', cache.editor_bg_color)
            try:
                cache.work_history_limit = int(data.get(
                    'work_history_limit', cache.work_history_limit))
            except (TypeError, ValueError):
                pass
            try:
                cache.fetch_history_limit = int(data.get(
                    'fetch_history_limit', cache.fetch_history_limit))
            except (TypeError, ValueError):
                pass
            try:
                # 舊版只有 fetch_history_limit 共用；若新欄位缺失則沿用舊值
                cache.original_cache_limit = int(data.get(
                    'original_cache_limit', cache.fetch_history_limit))
            except (TypeError, ValueError):
                pass
            cache.orig_cache_store_v2 = bool(data.get(
                'orig_cache_store_v2', cache.orig_cache_store_v2))
            cache.glossary_auto_search = bool(data.get(
                'glossary_auto_search', cache.glossary_auto_search))
            cache.glossary_translation_only = bool(data.get(
                'glossary_translation_only', cache.glossary_translation_only))
            cache.diff_save_mode = bool(data.get(
                'diff_save_mode', cache.diff_save_mode))
            cache.embed_font_in_html = bool(data.get(
                'embed_font_in_html', cache.embed_font_in_html))
            cache.editor_default_wysiwyg = bool(data.get(
                'editor_default_wysiwyg', cache.editor_default_wysiwyg))
            cache.editor_copy_to_replace = bool(data.get(
                'editor_copy_to_replace', cache.editor_copy_to_replace))
            cache.editor_auto_refind_original = bool(data.get(
                'editor_auto_refind_original', cache.editor_auto_refind_original))
            cache.debug_mode = bool(data.get(
                'debug_mode', cache.debug_mode))
            cache.glossary_sync_to_batch_quick = bool(data.get(
                'glossary_sync_to_batch_quick',
                cache.glossary_sync_to_batch_quick))
            cache.embed_font_name = str(data.get(
                'embed_font_name', cache.embed_font_name))
            try:
                cache.side_panel_width = int(data.get(
                    'side_panel_width', cache.side_panel_width) or 0)
            except (TypeError, ValueError):
                pass
            cache.side_auto_scroll = bool(data.get(
                'side_auto_scroll', cache.side_auto_scroll))
            try:
                cache.glossary_panel_width = int(data.get(
                    'glossary_panel_width', cache.glossary_panel_width) or 0)
            except (TypeError, ValueError):
                pass
            cache.korean_mode = bool(data.get(
                'korean_mode', cache.korean_mode))
            cache.experimental_extraction = bool(data.get(
                'experimental_extraction', cache.experimental_extraction))
            cache.pad_right_aa = bool(data.get(
                'pad_right_aa', cache.pad_right_aa))
            cache.glossary_avoid_aa = bool(data.get(
                'glossary_avoid_aa', cache.glossary_avoid_aa))
            cache.glossary_kana_fold = bool(data.get(
                'glossary_kana_fold', cache.glossary_kana_fold))
            cache.fix_translation_ids = bool(data.get(
                'fix_translation_ids', cache.fix_translation_ids))
            cache.glossary_skip_extract = bool(data.get(
                'glossary_skip_extract', cache.glossary_skip_extract))
            cache.glossary_auto_persist = bool(data.get(
                'glossary_auto_persist', cache.glossary_auto_persist))
            cache.fetch_auto_fill_title = bool(data.get(
                'fetch_auto_fill_title', cache.fetch_auto_fill_title))
            cache.fetch_clear_ai_text = bool(data.get(
                'fetch_clear_ai_text', cache.fetch_clear_ai_text))
            cache.fetch_proxy_url = str(data.get(
                'fetch_proxy_url', cache.fetch_proxy_url))
            cache.api_proxy_url = str(data.get(
                'api_proxy_url', cache.api_proxy_url))
            cache.remote_enabled = bool(data.get('remote_enabled', cache.remote_enabled))
            try:
                cache.remote_port = min(65535, max(1024, int(
                    data.get('remote_port', cache.remote_port))))
            except (TypeError, ValueError):
                pass
            cache.remote_token = str(data.get('remote_token', cache.remote_token) or "")
            wl = data.get('watch_list', cache.watch_list)
            cache.watch_list = [e for e in wl if isinstance(e, dict) and e.get('url')] \
                if isinstance(wl, list) else []
            cache.watch_checked_date = str(data.get('watch_checked_date', '') or '')
            try:
                cache.api_timeout = max(0, int(data.get(
                    'api_timeout', cache.api_timeout)))
            except (TypeError, ValueError):
                pass
            try:
                cache.min_content_lines = max(1, int(data.get(
                    'min_content_lines', cache.min_content_lines)))
            except (TypeError, ValueError):
                pass
            cache.gemini_gem_url = str(data.get(
                'gemini_gem_url', cache.gemini_gem_url))
            cache.gemini_profile_dir = str(data.get(
                'gemini_profile_dir', cache.gemini_profile_dir))
            try:
                cache.gemini_max_per_session = int(data.get(
                    'gemini_max_per_session', cache.gemini_max_per_session))
            except (TypeError, ValueError):
                pass
            cache.gemini_input_method = str(data.get(
                'gemini_input_method', cache.gemini_input_method) or "fill")
            cache.gemini_human_direct = bool(data.get(
                'gemini_human_direct', cache.gemini_human_direct))
            if 'gemini_thinking_level' in data:
                cache.gemini_thinking_level = str(data.get('gemini_thinking_level') or "")
            elif data.get('gemini_extended_thinking'):
                cache.gemini_thinking_level = "high"   # 舊「延伸思考」開＝最接近「高點」
            if cache.gemini_thinking_level not in ("", "low", "medium", "high"):
                cache.gemini_thinking_level = ""
            if cache.gemini_input_method == "os_paste":   # v2.99 實驗，v3.02 移除（程式送出要全背景）
                cache.gemini_input_method = "clipboard"
            cache.gemini_send_method = str(data.get(
                'gemini_send_method', cache.gemini_send_method) or "program")
            if cache.gemini_send_method == "os_click_once":   # v2.92 實驗選項，v2.93 移除
                cache.gemini_send_method = "os_click"
            if cache.gemini_send_method in ("os_click_input", "os_click"):
                # v2.99「點框＋送出」v3.00 併入擬人操作；「滑鼠點擊」v3.01 移除（實測仍會被擋）
                cache.gemini_send_method = "human"
            sel = data.get('gemini_selectors', cache.gemini_selectors)
            cache.gemini_selectors = sel if isinstance(sel, dict) else {}
            cache.auto_translate_out_dir = str(data.get(
                'auto_translate_out_dir', cache.auto_translate_out_dir))
            cache.auto_translate_url_list = str(data.get(
                'auto_translate_url_list', cache.auto_translate_url_list))
            picks = data.get('auto_translate_author_picks', {})
            if isinstance(picks, dict):
                cache.auto_translate_author_picks = {
                    str(k): {s: [str(c) for c in (v.get(s) or [])]
                             for s in ('on', 'off')}
                    for k, v in picks.items() if isinstance(v, dict)}
            try:
                cache.auto_translate_count = max(1, int(data.get(
                    'auto_translate_count', cache.auto_translate_count)))
            except (TypeError, ValueError):
                pass
            cache.auto_translate_until_last = bool(data.get(
                'auto_translate_until_last', cache.auto_translate_until_last))
            cache.auto_translate_skip_existing = bool(data.get(
                'auto_translate_skip_existing',
                cache.auto_translate_skip_existing))
            cache.auto_translate_append_mode = bool(data.get(
                'auto_translate_append_mode',
                cache.auto_translate_append_mode))
            cache.auto_translate_mask_words = bool(data.get(
                'auto_translate_mask_words', cache.auto_translate_mask_words))
            cache.auto_translate_mask_word_list = str(data.get(
                'auto_translate_mask_word_list',
                cache.auto_translate_mask_word_list))
            cache.auto_translate_output_kw = bool(data.get(
                'auto_translate_output_kw', cache.auto_translate_output_kw))
            raw_kw = data.get('auto_translate_output_kw_rules', [])
            if isinstance(raw_kw, list):
                cache.auto_translate_output_kw_rules = [
                    {'word': str(r.get('word', '')),
                     'action': str(r.get('action', 'pause'))}
                    for r in raw_kw
                    if isinstance(r, dict) and str(r.get('word', '')).strip()]
            cache.auto_translate_loop = bool(data.get(
                'auto_translate_loop', cache.auto_translate_loop))
            try:
                cache.auto_translate_loop_ratio = min(100, max(1, int(data.get(
                    'auto_translate_loop_ratio', cache.auto_translate_loop_ratio))))
            except (TypeError, ValueError):
                pass
            try:
                cache.auto_translate_loop_idle_rounds = min(99, max(0, int(data.get(
                    'auto_translate_loop_idle_rounds',
                    cache.auto_translate_loop_idle_rounds))))
            except (TypeError, ValueError):
                pass
            cache.auto_translate_title_auto = bool(data.get(
                'auto_translate_title_auto', cache.auto_translate_title_auto))
            cache.auto_translate_debug_log = bool(data.get(
                'auto_translate_debug_log', cache.auto_translate_debug_log))
            for key in ('auto_translate_split_h', 'auto_translate_split_v'):
                val = data.get(key)
                if (isinstance(val, list) and len(val) == 2
                        and all(isinstance(x, int) and x > 0 for x in val)):
                    setattr(cache, key, val)
            raw_policy = data.get('auto_translate_error_policy', {})
            if isinstance(raw_policy, dict):
                cache.auto_translate_error_policy = {
                    str(k): v for k, v in raw_policy.items()
                    if v in ('stop', 'retry')}
            cache.auto_translate_group_by_series = bool(data.get(
                'auto_translate_group_by_series',
                cache.auto_translate_group_by_series))
            cache.auto_translate_auto_number = bool(data.get(
                'auto_translate_auto_number',
                cache.auto_translate_auto_number))
            cache.gemini_required_model = str(data.get(
                'gemini_required_model', cache.gemini_required_model) or "neon")
            # v3.24：4 Hydrogen 取代 3.6 Flash；v3.62：Helium 取代 Hydrogen，選單也沒有 Flash-Lite 了
            if cache.gemini_required_model in ("flash", "hydrogen", "flash-lite"):
                cache.gemini_required_model = "helium"
            if cache.gemini_required_model == "pro":     # v3.35：Gemini 以 4 Neon 取代 3.1 Pro
                cache.gemini_required_model = "neon"
            cache.translate_backend = str(data.get(
                'translate_backend', cache.translate_backend) or "browser")
            cache.api_provider = str(data.get(
                'api_provider', cache.api_provider) or "gemini")
            cache.gemini_api_model = str(data.get(
                'gemini_api_model', cache.gemini_api_model)
                or DEFAULT_GEMINI_API_MODEL)
            if cache.gemini_api_model in RETIRED_API_MODELS:
                cache.gemini_api_model = DEFAULT_GEMINI_API_MODEL
            am = data.get('api_models', cache.api_models)
            cache.api_models = {str(k): str(v) for k, v in am.items()} \
                if isinstance(am, dict) else {}
            if cache.api_models.get("gemini") in RETIRED_API_MODELS:
                cache.api_models["gemini"] = DEFAULT_GEMINI_API_MODEL
            cache.api_custom_base_url = str(data.get(
                'api_custom_base_url', cache.api_custom_base_url) or "")
            tl = data.get('api_thinking_levels', cache.api_thinking_levels)
            cache.api_thinking_levels = {
                str(k): str(v).strip() for k, v in tl.items() if str(v).strip()} \
                if isinstance(tl, dict) else {}
            ts = data.get('api_thinking_switches', cache.api_thinking_switches)
            cache.api_thinking_switches = {
                str(k): v for k, v in ts.items() if v in ("on", "off")}                 if isinstance(ts, dict) else {}
            cache.api_custom_extra_body = str(data.get(
                'api_custom_extra_body', cache.api_custom_extra_body) or "")
            cache.gemini_api_only_prompt = str(data.get(
                'gemini_api_only_prompt', cache.gemini_api_only_prompt))
            cache.gemini_api_system_prompt = str(data.get(
                'gemini_api_system_prompt', cache.gemini_api_system_prompt))
            cache.browser_use_gem = bool(data.get(
                'browser_use_gem', cache.browser_use_gem))
            try:
                v = int(data.get('pad_space_count', cache.pad_space_count))
                if v in (1, 2, 3):
                    cache.pad_space_count = v
            except (TypeError, ValueError):
                pass
        except Exception as e:
            print("Cache load failed:", e)
        return cache

    def save_cache(self, cache: AppCache) -> None:
        """將 AppCache 寫入 aa_settings_cache.json。

        多程序安全：使用 sidecar 鎖 + 原子寫（temp + os.replace）。
        - url_history / work_history：由 append_url_history / append_work_history
          在事件觸發時直接 append，這裡**保留檔上值**，不讓 in-memory 可能過時
          的版本覆蓋其他程序的新增。
        - url_related_links：以 dict[url → links] 儲存；僅更新 current_url 對
          應的 entry，其他 URL 的連結原樣保留。
        """
        cache_file = self.get_cache_file()
        with locked_file(cache_file + '.lock'):
            existing = self._read_cache_raw()

            # 歷史類：保留檔上值
            url_hist = existing.get('url_history', []) or []
            work_hist = existing.get('work_history', []) or []

            # url_related_links：維持 dict 格式
            rel_map = existing.get('url_related_links', {})
            if isinstance(rel_map, list):
                # 舊格式遷移：視為既有 current_url 的連結
                old_cur = existing.get('current_url', '')
                rel_map = {old_cur: rel_map} if (old_cur and rel_map) else {}
            elif not isinstance(rel_map, dict):
                rel_map = {}
            if cache.current_url and cache.url_related_links:
                rel_map[cache.current_url] = list(cache.url_related_links)

            data = {
                'source_text': cache.source_text,
                'filter_text': cache.filter_text,
                'glossary_text': cache.glossary_text,
                'glossary_text_temp': cache.glossary_text_temp,
                'doc_title': cache.doc_title,
                'doc_num': cache.doc_num,
                'bg_color': cache.bg_color,
                'fg_color': cache.fg_color,
                'preview_text': cache.preview_text,
                'url_history': url_hist,
                'url_related_links': rel_map,
                'current_url': cache.current_url,
                'auto_copy': cache.auto_copy,
                'batch_folder': cache.batch_folder,
                'batch_include_subfolders': cache.batch_include_subfolders,
                'batch_one_per_file': cache.batch_one_per_file,
                'ai_proofread_out_dir': cache.ai_proofread_out_dir,
                'author_name': cache.author_name,
                'author_only': cache.author_only,
                'keep_dice_posts': cache.keep_dice_posts,
                'work_history': work_hist,
                'editor_font_family': cache.editor_font_family,
                'editor_font_size': cache.editor_font_size,
                'editor_line_height': cache.editor_line_height,
                'last_open_dir': cache.last_open_dir,
                'last_opened_file': cache.last_opened_file,
                'editor_bg_color': cache.editor_bg_color,
                'work_history_limit': cache.work_history_limit,
                'fetch_history_limit': cache.fetch_history_limit,
                'original_cache_limit': cache.original_cache_limit,
                'orig_cache_store_v2': cache.orig_cache_store_v2,
                'glossary_auto_search': cache.glossary_auto_search,
                'glossary_translation_only': cache.glossary_translation_only,
                'diff_save_mode': cache.diff_save_mode,
                'embed_font_in_html': cache.embed_font_in_html,
                'editor_default_wysiwyg': cache.editor_default_wysiwyg,
                'editor_copy_to_replace': cache.editor_copy_to_replace,
                'editor_auto_refind_original': cache.editor_auto_refind_original,
                'debug_mode': cache.debug_mode,
                'glossary_sync_to_batch_quick':
                    cache.glossary_sync_to_batch_quick,
                'embed_font_name': cache.embed_font_name,
                'side_panel_width': cache.side_panel_width,
                'side_auto_scroll': cache.side_auto_scroll,
                'glossary_panel_width': cache.glossary_panel_width,
                'korean_mode': cache.korean_mode,
                'experimental_extraction': cache.experimental_extraction,
                'pad_right_aa': cache.pad_right_aa,
                'glossary_avoid_aa': cache.glossary_avoid_aa,
                'glossary_kana_fold': cache.glossary_kana_fold,
                'fix_translation_ids': cache.fix_translation_ids,
                'glossary_skip_extract': cache.glossary_skip_extract,
                'glossary_auto_persist': cache.glossary_auto_persist,
                'pad_space_count': cache.pad_space_count,
                'fetch_auto_fill_title': cache.fetch_auto_fill_title,
                'fetch_clear_ai_text': cache.fetch_clear_ai_text,
                'fetch_proxy_url': cache.fetch_proxy_url,
                'api_proxy_url': cache.api_proxy_url,
                'remote_enabled': cache.remote_enabled,
                'remote_port': cache.remote_port,
                'remote_token': cache.remote_token,
                'watch_list': cache.watch_list,
                'watch_checked_date': cache.watch_checked_date,
                'api_timeout': cache.api_timeout,
                'min_content_lines': cache.min_content_lines,
                'gemini_gem_url': cache.gemini_gem_url,
                'gemini_profile_dir': cache.gemini_profile_dir,
                'gemini_max_per_session': cache.gemini_max_per_session,
                'gemini_input_method': cache.gemini_input_method,
                'gemini_human_direct': cache.gemini_human_direct,
                'gemini_thinking_level': cache.gemini_thinking_level,
                'gemini_send_method': cache.gemini_send_method,
                'gemini_selectors': cache.gemini_selectors,
                'auto_translate_out_dir': cache.auto_translate_out_dir,
                'auto_translate_url_list': cache.auto_translate_url_list,
                'auto_translate_author_picks': cache.auto_translate_author_picks,
                'auto_translate_count': cache.auto_translate_count,
                'auto_translate_until_last': cache.auto_translate_until_last,
                'auto_translate_skip_existing': cache.auto_translate_skip_existing,
                'auto_translate_append_mode': cache.auto_translate_append_mode,
                'auto_translate_mask_words': cache.auto_translate_mask_words,
                'auto_translate_mask_word_list':
                    cache.auto_translate_mask_word_list,
                'auto_translate_output_kw': cache.auto_translate_output_kw,
                'auto_translate_output_kw_rules':
                    cache.auto_translate_output_kw_rules,
                'auto_translate_error_policy':
                    cache.auto_translate_error_policy,
                'auto_translate_loop': cache.auto_translate_loop,
                'auto_translate_loop_ratio': cache.auto_translate_loop_ratio,
                'auto_translate_loop_idle_rounds':
                    cache.auto_translate_loop_idle_rounds,
                'auto_translate_title_auto': cache.auto_translate_title_auto,
                'auto_translate_debug_log': cache.auto_translate_debug_log,
                'auto_translate_split_h': cache.auto_translate_split_h,
                'auto_translate_split_v': cache.auto_translate_split_v,
                'auto_translate_group_by_series':
                    cache.auto_translate_group_by_series,
                'auto_translate_auto_number':
                    cache.auto_translate_auto_number,
                'gemini_required_model': cache.gemini_required_model,
                'translate_backend': cache.translate_backend,
                'api_provider': cache.api_provider,
                'gemini_api_model': cache.gemini_api_model,
                'api_models': cache.api_models,
                'api_thinking_levels': cache.api_thinking_levels,
                'api_thinking_switches': cache.api_thinking_switches,
                'api_custom_extra_body': cache.api_custom_extra_body,
                'api_custom_base_url': cache.api_custom_base_url,
                'gemini_api_only_prompt': cache.gemini_api_only_prompt,
                'gemini_api_system_prompt': cache.gemini_api_system_prompt,
                'browser_use_gem': cache.browser_use_gem,
            }
            self._atomic_write_json(cache_file, data)

    # ── 細粒度更新 helpers（多程序安全，不動非目標欄位）──

    def _read_cache_raw(self) -> dict:
        """讀原始 JSON；檔案不存在或損毀回傳空 dict。呼叫端需自行持有鎖。"""
        cache_file = self.get_cache_file()
        if not os.path.exists(cache_file):
            return {}
        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                obj = json.load(f)
            return obj if isinstance(obj, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _atomic_write_json(self, path: str, data: dict) -> None:
        tmp = path + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False)
            # Windows：目標檔正被別人開著（防毒掃描、索引、其他執行緒讀檔）時
            # os.replace 會丟 WinError 5「存取被拒」→ 短暫重試（最多約 1.5 秒）
            for attempt in range(_REPLACE_RETRIES):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == _REPLACE_RETRIES - 1:
                        raise
                    time.sleep(_REPLACE_RETRY_WAIT)
        except OSError as e:
            print("Cache atomic write failed:", e)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass

    def append_url_history(self, entry: dict) -> None:
        """新增一筆 URL 歷史（讀檔 → 以 url 去重 → append 於末端 → 寫回）。

        採 newest-last 慣例，與 aa_url_fetch_qt.py 既有 `reversed(url_history)` 顯示一致。
        紀錄無上限；清除時才依設定保留最近 N 筆。
        """
        url = (entry or {}).get('url', '')
        if not url:
            return
        cache_file = self.get_cache_file()
        with locked_file(cache_file + '.lock'):
            data = self._read_cache_raw()
            hist = data.get('url_history', []) or []
            # 保留舊條目戳印的 work_title / author（由另存新檔/翻譯並儲存時寫入），
            # 若新 entry 未提供則沿用，避免重抓同一 URL 把戳印洗掉。
            new_entry = dict(entry)
            for h in hist:
                if isinstance(h, dict) and h.get('url') == url:
                    if 'work_title' not in new_entry and h.get('work_title'):
                        new_entry['work_title'] = h['work_title']
                    if 'author' not in new_entry and h.get('author'):
                        new_entry['author'] = h['author']
                    if 'fingerprint' not in new_entry and h.get('fingerprint'):
                        new_entry['fingerprint'] = h['fingerprint']
                    break
            hist = [h for h in hist
                    if isinstance(h, dict) and h.get('url') != url]
            hist.append(new_entry)
            data['url_history'] = hist
            self._atomic_write_json(cache_file, data)

    def stamp_url_history_meta(self, url: str, work_title: str,
                               author: str) -> None:
        """就地更新 url_history 中對應 url 條目的 work_title / author 欄位。

        - 不改順序、不新增、不去重；找不到對應 url 則略過。
        - 觸發點：EditWindow 另存新檔成功、apply_translation_and_save 成功時。
        - 覆寫策略：直接覆蓋既有戳印值。
        """
        if not url:
            return
        cache_file = self.get_cache_file()
        with locked_file(cache_file + '.lock'):
            data = self._read_cache_raw()
            hist = data.get('url_history', []) or []
            changed = False
            for h in hist:
                if isinstance(h, dict) and h.get('url') == url:
                    h['work_title'] = work_title or ''
                    h['author'] = author or ''
                    changed = True
                    break
            if changed:
                data['url_history'] = hist
                self._atomic_write_json(cache_file, data)

    def append_work_history(self, entry: dict, max_items: int = 10) -> None:
        """新增一筆作品/作者歷史（以 (title, author) 去重 prepend）。"""
        title = (entry or {}).get('title', '')
        author = (entry or {}).get('author', '')
        if not title and not author:
            return
        cache_file = self.get_cache_file()
        with locked_file(cache_file + '.lock'):
            data = self._read_cache_raw()
            hist = data.get('work_history', []) or []
            hist = [h for h in hist if isinstance(h, dict)
                    and not (h.get('title', '') == title
                             and h.get('author', '') == author)]
            hist.insert(0, dict(entry))
            data['work_history'] = hist[:max_items]
            self._atomic_write_json(cache_file, data)

    def update_url_related_links(self, url: str, links: list) -> None:
        """更新指定 URL 的相關連結。不同 URL 的連結各自保留。"""
        if not url:
            return
        cache_file = self.get_cache_file()
        with locked_file(cache_file + '.lock'):
            data = self._read_cache_raw()
            rel = data.get('url_related_links', {})
            if isinstance(rel, list):
                old_cur = data.get('current_url', '')
                rel = {old_cur: rel} if (old_cur and rel) else {}
            elif not isinstance(rel, dict):
                rel = {}
            rel[url] = list(links) if links else []
            data['url_related_links'] = rel
            self._atomic_write_json(cache_file, data)

    def peek_shared_state(self, current_url: str = '') -> dict:
        """輕量讀取多程序共享欄位。用於 mtime 觸發的即時刷新。

        不取鎖：原子寫入保證讀到的不會是半截檔案，且只回傳要刷新的欄位，
        不會覆蓋編輯器中正在編輯的文字。
        """
        data = self._read_cache_raw()
        rel = data.get('url_related_links', {})
        if isinstance(rel, dict):
            rel_links = list(rel.get(current_url, [])) if current_url else []
        elif isinstance(rel, list):
            # 舊格式：當 current_url 與檔上一致才用
            rel_links = (rel if current_url
                         and current_url == data.get('current_url', '') else [])
        else:
            rel_links = []
        return {
            'url_history': data.get('url_history', []) or [],
            'work_history': data.get('work_history', []) or [],
            'url_related_links': rel_links,
        }

    def clear_url_history(self) -> None:
        """清空 URL 歷史（保留其他欄位）。"""
        cache_file = self.get_cache_file()
        with locked_file(cache_file + '.lock'):
            data = self._read_cache_raw()
            data['url_history'] = []
            self._atomic_write_json(cache_file, data)

    def clear_url_history_keep_n(self, keep_n: int) -> int:
        """清除 URL 歷史，保留最近 keep_n 筆（keep_n=0 表示全清）。回傳清除後的筆數。"""
        cache_file = self.get_cache_file()
        with locked_file(cache_file + '.lock'):
            data = self._read_cache_raw()
            hist = data.get('url_history', []) or []
            if keep_n > 0:
                hist = hist[-keep_n:]
            else:
                hist = []
            data['url_history'] = hist
            self._atomic_write_json(cache_file, data)
            return len(hist)
