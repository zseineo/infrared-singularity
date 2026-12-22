import re
from functools import lru_cache

from .constants import DEFAULT_BASE_REGEX, DEFAULT_INVALID_REGEX, DEFAULT_SYMBOL_REGEX


def _compile_regex(pattern: str, default: str) -> re.Pattern:
    """嘗試編譯正則，失敗時使用預設值。"""
    try:
        return re.compile(pattern)
    except re.error:
        return re.compile(default)


def _compile_custom_filters(filter_str: str) -> list[re.Pattern]:
    """將使用者輸入的過濾規則（每行一條正則）編譯為 list。"""
    regexes = []
    for line in filter_str.split('\n'):
        line = line.strip()
        if line:
            try:
                regexes.append(re.compile(line))
            except re.error:
                pass
    return regexes


def _postprocess_text(text: str, korean_mode: bool = False,
                      experimental: bool = False) -> str:
    """提取後的字串後處理（去除非內文字元）。

    - 一般（日文）模式：移除開頭非平假名/片假名/漢字/英文/數字的部分。
    - 韓文模式：跳過該開頭剝除步驟（Hangul 不在白名單內，會被誤判為非內文）。
    - **實驗性模式（experimental=True）**：也跳過該步驟 — anchor + boundary
      expansion 已精準定位候選邊界，不再用「剝除非內文開頭」做兜底；保留
      邊界擴展選到的字元（含 `（` `,` `.` 等），讓 `_complete_brackets` 等
      後處理直接作用於原始候選。
    """
    # 若被邊框符號 │ 或 | 包起來，則只取邊框內的文字
    match = re.search(r'[│\|](.*)[│\|]', text)
    if match:
        text = match.group(1).strip(' \t　.')

    if not korean_mode and not experimental:
        # 移除開頭非平假名、片假名、漢字、英文、數字的部分。
        # 韓文模式跳過此步驟，否則 Hangul 不在白名單內會把整段砍掉。
        text = re.sub(
        r'^([^\u2190-\u2193\u25CB\u3007\u2026\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFFa-zA-ZＡ-Ｚａ-ｚ0-9０-９]+)',
        '', text
    ).strip()

    # 移除開頭的「(可選 AA noise 標點)+數字＋點」格式（全形半形皆可）。
    # 容許 `[、,，.．]*` 前綴是為了實驗性模式（無 strip-head 兜底）下，
    # 邊界擴展把 AA 圖中的 `.２．` `..４．` `、..８．` 等 AA-flavored
    # 前綴吃進候選；這裡一併剝除才能還原成乾淨的 `２．→ ""` 結果。
    text = re.sub(r'^[、,，.．]*[0-9０-９]+[.．]', '', text).strip()
    # 若句尾包含特定符號，則將其刪除
    text = text.rstrip('|｜(（').strip()

    return text


# Unicode 雙向控制 / 隱形格式字元（LRM/RLM/LRE/RLE/PDF/LRO/RLO/LRI/RLI/FSI/PDI）。
# 部分來源（如某些網站複製貼上）會夾帶這些不可見字元，夾在句中時會把候選
# 邊界擴展硬生生切斷（例：`…特化してい‬る。` 中的 U+202C 把 `る。` 隔開）。
# 提取前一律整份移除，不影響可見文字。
_BIDI_CONTROL_RE = re.compile('[‎‏‪-‮⁦-⁩]')

# 上色標記：工具內部用來保存原文顏色的字面標籤，不是可翻譯內容。
_COLOR_MARKUP_RE = re.compile(r'<span\s+style="color:[^"]*">|</span>')


def _mask_color_markup(text: str) -> str:
    """把上色標記換成等長半形空白，避免標籤被當成可翻譯文字提取。

    網址讀取結果會把顏色以字面 `<span style="color:...">…</span>` 留在原文中。
    若不遮蔽，標籤本身會被提取成候選（如 `color`、`ff0000"`、`(255,`），更糟的
    是候選邊界會把結尾的 `</span>` 一起吃進去（`…廃業</span>`）——替換譯文時
    整段連同結束標籤被覆寫，該顏色就從此處一路蔓延到後文，直到下一個
    `</span>` 為止。

    以「等長空白」而非直接刪除取代：行數與欄位偏移都不變，實驗管線回頭用
    `cand_s/_e` 索引原行時才不會錯位；空白同時是天然的候選邊界，可讓標籤
    前後的文字各自成段。
    """
    return _COLOR_MARKUP_RE.sub(lambda m: ' ' * (m.end() - m.start()), text)


# 2ch/5ch 發文者行：形如「4402 ： ◆GESU1/dEaE ： 2021/05/06(木) 23:19:36 ID:nGcM5Umt」
# 特徵：含 ID:xxxxxx（trip code），這組標記對發文者行幾乎是唯一判別
_POSTER_LINE_RE = re.compile(r'ID:[A-Za-z0-9+/.]{6,}')

# 骰子格式 【NDN:N】（如 【1D10:10】）：句中出現時，內部的半形 `:` 不在
# DEFAULT_BASE_REGEX 字元集中，會把整句切成兩段提取。
# 解法：提取前先把骰子內的 `:` 改成全形 `：`（base regex 字元集已含 `：`），
# 提取後再 `_DICE_NOTATION_FW_RE` 把它換回半形，使最終輸出維持原始的半形冒號。
_DICE_NOTATION_RE = re.compile(r'(【\d+D\d+):(\d+】)')
_DICE_NOTATION_FW_RE = re.compile(r'(【\d+D\d+)：(\d+】)')
# 整項只有一個骰值（可帶加減值）：「【1D5:2】」「【1D6:5】+6」
_DICE_ONLY_RE = re.compile(r'【\d+[DdＤｄ]\d+[:：]\d+(?:\([^)]*\))?】[+\-＋－\d]*')
# 候選後方 1~2 個空白接骰子（評分用的強脈絡，見 `_score_candidate`）
# 數字比較選項（骰值結果表「50<= 配慮ナシ」）：只認帶等號的比較號、且後面隔著
# 空白 — 單獨的 <> 在 AA 與「>>854」錨點裡太常見，≦≧ 是 AA 筆畫（「7≦三三」）
_COMPARE_OPTION_RE = re.compile(
    r'[0-9０-９]+[ 　]*(?:<=|>=|＜＝|＞＝)[ 　]+(\S+)')
_COMPARE_OPTION_PREFIX_RE = re.compile(
    r'[0-9０-９]+[ 　]*(?:<=|>=|＜＝|＞＝)[ 　]+$')
_DICE_SUFFIX_RE = re.compile(r'[ 　]{1,2}【\d+[DdＤｄ]\d+[:：]')


# ────────────────────────────────────────────────────────────────────────────
# 實驗性提取演算法（experimental=True）
#
# 核心想法：
#   現有 chunk-by-2-spaces + base_regex 對「AA 圖中夾雜少量合法字元」的情境
#   過於寬鬆（例：`,ｘf〔 ア亥ｱｱ,､rf7父く三}h` 會被切成一個 chunk，
#   AA 符號比例 < 50%，base_regex 抓出 `rf7父く三`、`ムV心` 等碎片）。
#
# 新演算法：
#   1. 錨點掃描：找「≥2 連續平/片假名」或「漢字 + 助詞」（真實日文文本
#      幾乎必然出現，AA 圖幾乎不會湊出的特徵）
#   2. 邊界擴展：從錨點向兩側貪心擴張到 valid char set，碰 AA 噪聲字元
#      / 連續空白即停
#   3. 分數過濾：對 candidate 算「日文文本可能性分數」
#        +3 含 ≥2 連續假名
#        +2 含日文助詞
#        +1 長度 ≥ 5
#        -4 局部 AA 噪聲密度（左右各 8 字元視窗）> 0.6
#        -2 字元類別跳轉率 > 0.5
#      門檻：score >= 2
#
# 韓文模式不走此路徑（韓文無假名錨點概念）。
# ────────────────────────────────────────────────────────────────────────────

# 假名疊字標記：ゝ(U+309D) ゞ(U+309E) ヽ(U+30FD) ヾ(U+30FE)。雖屬合法假名範圍，
# 但 AA 圖中常被借作裝飾元素（如「ゝゝゝ」「ヾミミ」），作為 anchor 觸發信號太弱。
# 解法：anchor regex 排除這四個字元；但 `_VALID_CHAR_RE` 仍保留它們（合法日文
# 邊界擴展時不應切斷，例如「く＼，」式的疊字寫法）。
# 連續 ≥2 平假名 anchor（平假名出現於 AA 圖機率低，2 char 仍是強信號）。
# 允許 `ー`（U+30FC 長音符號）、`～`(U+FF5E)、`〜`(U+301C) 夾於平假名之間，
# 捕捉「だーかーらー」「で～も～ね～」這類拉長口吻。排除 ゝゞ 疊字標記。
# **要求 ≥2 個真平假名**（首尾皆為真平假名，`ー～〜` 只能夾在中間不計數）—
# 避免「へーー三」這類「1 個真平假名 + 多個長音符號」被誤判為平假名 run。
_HIRAGANA_RUN_RE = re.compile(
    r'[ぁ-゜ゟ][ぁ-゜ゟー～〜]*[ぁ-゜ゟ]')
# ≥5 連續「真平假名」run — 強對話信號。AA 圖幾乎湊不出 5 個連續真平假名；
# 用於 strong_jp，讓被 AA 裝飾夾住、局部密度高的對話（如「三　なるほどなー　三」
# 密度 1.0）豁免密度懲罰。同字重複（如「あああああ」）雖也命中，但由
# `_REPEAT_HIRA_RE` -3 另行擋下（該懲罰不受 strong_jp 豁免）。
_LONG_HIRA_RUN_RE = re.compile(r'[ぁ-ゖ]{5,}')
# 連續 ≥3 片假名 anchor（片假名常出現於 AA 圖作為視覺元素，2 char run 如
# `トミ`、`ニヽ`、`トー` 在 AA 中假陽性多；真實日文片假名詞幾乎都 ≥3 char：
# `コスト`、`ヒーロー`、`コンピューター`、`チョロ`、`カット`）。需要 2-char
# 片假名片段時可改由 `_SHORT_UTT_RE`（含日文句末標點）涵蓋。
# 排除 ヽヾ 疊字標記（保留 ー 長音符號 U+30FC）。
_KATAKANA_RUN_RE = re.compile(r'[゠-ーヿ]{3,}')
# 漢字 + 平假名 anchor（廣義 kanji+okurigana 模式）：捕捉「物が」「奪う」「私だ」
# 「行く」「歳ね」「だと」這類動詞活用／助詞／形容詞活用。漢字部分允許 `々`。
# **排除 ゝゞ 疊字標記**（與 `_HIRAGANA_RUN_RE` 一致）— 「佳三ゞ」這類片段
# 包含 ゞ 但不該被視為合法 kanji+okurigana 模式。
_KANJI_HIRA_RE = re.compile(
    r'[一-鿿々][ぁ-゜ゟ]')
# 送り仮名 anchor：漢字 + 1 個平假名 + 漢字（如「張れ御」「歩いて行」），
# 涵蓋「頑張れ御貴族様」這類「動詞活用形 + 後接漢字」的常見構造。
# 中間平假名同樣排除 ゝゞ 疊字標記。
_OKURIGANA_RE = re.compile(
    r'[一-鿿々][ぁ-゜ゟ][一-鿿々]')
# 片假名 + 日文助詞 anchor：捕捉「ダメで」「メだ」「ノで」「タの」這類
# 「片假名單字+助詞」的對話模式（如「ダメで元々」「ダメだ」「ノルで」）。
# AA 圖極少湊出「kata+ 真正助詞」組合（AA 多用 kata+小字假名/標點 ぃぅゝヾ
# 等裝飾），假陽性風險低。第二字僅限 `_PARTICLES` 集合，更具區辨力。
_KATA_PARTICLE_RE = re.compile(
    r'[゠-ーヿ][のはをにがでとへやかもだねよわ]')
# 漢字字元集（用於「短候選含漢字 = 強短信號」判斷）
_KANJI_RE = re.compile(r'[一-鿿々]')

# 對話框邊框字元（左/右）：用於 `_is_dialogue_box_bounded` 偵測候選是否
# 位於 ｜…| / ＜…│ / │…＞ 等對話框內。命中即列入 strong_jp（免疫密度懲罰）
# 並 +2 分，讓對話框內的合法日文不會因為鄰近邊框導致密度過高被誤殺。
_DIALOGUE_LEFT_MARKERS = set('＜<│|｜┃')
_DIALOGUE_RIGHT_MARKERS = set('＞>│|｜┃')
# 豎線類邊框字元。連續兩個（`||`／`｜｜`）通常是 AA 裝飾而非乾淨的對話框單豎線
# 邊框，不應觸發 `_is_dialogue_box_bounded`（見該函式）。
_PIPE_MARKERS = set('│|｜┃')

# 名牌（speaker tag）前綴：候選前方為「【說話者】」名牌（後可接破折號連接號），
# 是強烈的對話信號（如「【響】───だってさ」）。命中時 +2 並列入 strong_jp，
# 讓名牌後的對話不因破折號 `───` 被計入局部 AA 密度而誤殺。
_NAME_TAG_PREFIX_RE = re.compile(
    r'【[^【】]{1,16}】[\s　─━―ー\-‐—–−〜~]*$')

# 提取結果開頭的「【說話者】」名牌前綴：名牌為不含句末標點／冒號的短字串
# （≤8 char），且 】 後仍有對話內容。用於從提取結果剝除說話者名牌
# （「【カズマ】おのれ…」→「おのれ…」）。排除內容型【…】 —— 含 ！？。：…、 者
# （如「【流石に酷過ぎない？】：…」）不算名牌、不剝除。
_SPEAKER_TAG_PREFIX_RE = re.compile(r'^【[^【】！？。：…、，]{1,8}】(?=.)')


def _strip_speaker_tag(text: str) -> str:
    """剝除開頭的「【說話者】」名牌前綴（後仍有內容時）。見 `_SPEAKER_TAG_PREFIX_RE`。"""
    m = _SPEAKER_TAG_PREFIX_RE.match(text)
    if not m:
        return text
    # 名牌後的連接橫線（「【響】───だってさ」）一併剝除，但不可剝到空
    rest = text[m.end():]
    return rest.lstrip('─━') or rest

# 半形片假名 — AA 圖最大宗的噪聲來源
_HALFWIDTH_KANA_CHARS = set(chr(c) for c in range(0xFF66, 0xFFA0))
# 額外的 AA 慣用標點（base_regex 字元集外但常出現於 AA 圖）。
# 注意：不可放入 `々`（漢字疊字標記，常見於「後々／人々／日々」等合法日文）、
# 不可放入 `〆`（締め，合法日文用法）；放入會把它們視為邊界，
# 導致 `主導権を取り返せないから、後々響くんですよ` 這類句子在 `々` 處被切斷。
_AA_PUNCT_CHARS = set('〔〕㌻㍉〟〝丶ヽヾ')

# 日文句末標點（用於 anchor 與 scoring）
_JP_END_PUNCT = set('！？。、…')

# 短句 anchor：假名 run + 日文句末標點。分兩種強度：
# - **強標點**（**全形** `！？`）：≥1 假名（含 ≥1 平假名）即可，如「え！？」「ま！」。
# - **弱標點**（`、。…`）：需 ≥2 假名（含 ≥1 平假名），如「いや、」「はあ…」。
#   排除「へ、」這類「單 1 平假名 + 弱標點」的 AA 易混淆模式。
# **半形 `!?` 不算強標點**：AA 圖中半形驚嘆/問號常被借作裝飾（如「く!」「ンへ!」
# 「く!.」），不可單憑半形 `!` 把短碎片當成短句 anchor。半形 `!?` 在 scoring
# 仍給較低 bonus（見 `_score_candidate`）。
# lookahead 確保整段 kana run 含 ≥1 平假名（排除純片假名短語如「メヘ、」與
# ゝゞ 疊字標記）。
_SHORT_UTT_RE = re.compile(
    r'(?=[ぁ-゜ゟ゠-ーヿ]*[ぁ-゜ゟ])'
    r'(?:[ぁ-゜ゟ゠-ーヿ]+[…]*[！？]'
    r'|[ぁ-゜ゟ゠-ーヿ]{2,}[、。…])')

# 純片假名短句 anchor：≥2 片假名 + 全形 `！？`（如「クソ！」「ヤダ！」）。
# `_SHORT_UTT_RE` 因 lookahead 要求含真平假名而排除純片假名短句，但括號內的
# 連續喊叫（如「（クソ！　クソ！　クソッタレッ！！）」）應被逐段提取。
# 為避免放掉 AA 圖中的純片假名碎片：恰好 2 片假名 + 標點的最短型（`_SHORT_KATA_UTT_RE`）
# 須位於括號區間內才保留（見 `_extract_experimental_line` 的 bracket 閘）。
_KATA_UTT_RE = re.compile(r'[゠-ーヿ]{2,}[！？]')
_HIRA_ELLIPSIS_RE = re.compile(r'(?<![ぁ-ゖァ-ヺ一-鿿])[ぁ-ゖ]…{2,}')
_KANA2_SEG_RE = re.compile(r'(?<![^ 　┃║])([ぁ-ゖァ-ヺ]{2})(?=[ 　]|$)')
_SHORT_KATA_UTT_RE = re.compile(r'^[゠-ーヿ]{2}[！？]+$')

# 平假名 + 真片假名（非 ー）+ 平假名 — 「こンっ」這類片假名單字夾在平假名間。
# 真實日文罕見此模式（片假名詞會整串寫，不會單字夾入平假名）；AA 圖則常見。
# `゠-ヺ`(U+30A0-30FA) 排除 `ー`(U+30FC 長音符號) — 避免「だーか」這類拉長口吻誤判。
_HIRA_KATA_HIRA_RE = re.compile(r'[ぁ-゜ゟ][゠-ヺ][ぁ-゜ゟ]')
# 片假名夾真平假名（kata-hira-kata，如 AA 圖的「モもト」）— 與 _HIRA_KATA_HIRA_RE
# 對稱。真實日文罕見單一平假名夾在兩片假名間（片假名詞不會這樣插平假名），多為
# AA 圖把不同腳本字元拼在一起的碎片。
_KATA_HIRA_KATA_RE = re.compile(r'[゠-ヺ][ぁ-゜ゟ][゠-ヺ]')

# 漢字 + 句末標點 anchor：純漢字片語 + 日文標點（如「自分？」「諸君！」「認…」）。
# 純漢字短語在 AA 圖中極少出現（AA 用半形片假名／符號），通常是省略平假名的
# 對話寫法。此 anchor 補足 _KANJI_HIRA_RE 漏掉的「漢字直接接句末標點」情境。
_KANJI_END_PUNCT_RE = re.compile(r'[一-鿿々][！？。、…]')

# 數字 + 平假名計數詞 + 漢字 anchor：捕捉「1か月」「2つ目」「3か所」這類
# 「數字 + ひらがな助数詞 + 漢字」結構（か月 / つ目 / か所 等）。AA 圖中
# 「數字緊接平假名再接漢字」極為罕見（AA 多用 `1.:.:` 點線結構），假陽性風險低。
_COUNTER_RE = re.compile(r'[0-9０-９]+[ぁ-゜ゟ][一-鿿]')

# 片假名 stutter anchor：片假名（可帶 `、`）至少重複 3 次，捕捉「パ、パパ」
# 「マ、ママ」這類結巴／呼喊式對話。`_KATAKANA_RUN_RE` 已涵蓋無 `、` 的
# 3+ 連續片假名；此 anchor 補足 `、` 夾雜的情況。注意：全同字（如「ニ、ニニ」）
# 仍可能命中，但後續 score 過濾與密度檢查會擋下純 AA 裝飾。
_KATA_STUTTER_RE = re.compile(r'(?:[゠-ーヿ]、?){3,}')

# 「拉長念法」spaced-out anchor：CJK 字元 + 全形空白（**1~2 個**）至少重複 3 次，
# 最後再接 CJK 字元 + 可選的（空白 + 句末標點）。
# 限制 inter-char 空白為 1~2 個（`　{1,2}`）— 使用者觀察「一般對話空格不會超過
# 2 格」，3+ 連續空白應視為 chunk 邊界（AA 圖與對話的分隔），不該被拉長念法
# 偵測橋接。例如「ミ　　　　　何　　故　　脱　　ぐ」應只抓「何　　故　　脱　　ぐ」，
# 不該把孤立的「ミ」也拉進來。
# 例：「シ　ロ　ウ　殿　は　勇　者　で　す　な！」、
#     「な　ん　と　痛　ま　し　　い　事　件　な　の　で　し　ょ　う」、
#     「何　　故　　脱　　ぐ　　。」
_SPACED_OUT_RE = re.compile(
    r'(?:[ぁ-ゟ゠-ヿ一-鿿]　{1,2}){3,}[ぁ-ゟ゠-ヿ一-鿿]'
    r'(?:[　 ]*[！？。!?]+)?')

# 全形片假名整句（角色全程以片假名講話的特殊情況，如「ホウシシュゾク　ハ　イシガ
# 　ナイカギリ」）：≥2 個由「全形片假名／長音／中黑點／英字」構成的詞、以單一全形
# 空白分隔，可結尾 `。`。AA 圖裝飾多為**半形**片假名（ｦ-ﾟ）；整句**全形**片假名
# 加全形空白分詞，在 AA 圖中極罕見，是可信的對話信號。為避免「ニニ　ニニ」這類
# 重複裝飾，於 `_find_kata_sentence` 另要求全形片假名數 ≥5 且相異片假名 ≥3。
_KATA_SENTENCE_RE = re.compile(
    r'[A-Za-z゠-ヿ々]+(?:　[A-Za-z゠-ヿ々]+)+。?')
# 片假名整句命中區間的鄰接字元若為平假名／漢字，代表只是混寫句子的中段切片
_KATA_SENTENCE_NEIGHBOR_RE = re.compile(r'[ぁ-ゟ一-鿿]')

# 數字選項 anchor：數字（可帶範圍 `～`）+ **全形**「：」/「．」分隔。
# 例：「１：」、「１０：」、「１～３：」、「1．」。
# 用途：捕捉「１０：ご主人様」「１～３：ママぁ」這類短內容的選項列。
# 使用者觀察：「數字選項後通常不會接 AA 圖」，故對命中此 anchor 的候選給予較強信號。
# 限制分隔符為全形 `：．`（不含半形 `:.`）— AA 圖中半形 `:` 與 `.` 大量出現於
# `::::` 邊框與 `..:.:` 點線，會把 `0:i`、`7:.`、`ii7:` 這類碎片誤判為選項格式。
# 真實日文安価/投票格式幾乎都用全形分隔符。
_NUMBER_OPTION_RE = re.compile(
    r'[0-9０-９①-⑳]+(?:[～~][0-9０-９①-⑳]+)?[：．]')

# 數字範圍前綴：候選以「數字～數字」開頭、無分隔符（如「⑦～⑨出来る」）。
# 安価/投票格式偶爾以圈號數字（①-⑳）標多選項合併（⑦⑧⑨皆導向同一結果）。
# 命中時與 `_NUMBER_OPTION_RE` 同等視為數字選項信號（+3 並列入 strong_jp）。
_NUMBER_RANGE_RE = re.compile(
    r'^[0-9０-９①-⑳]+[～~][0-9０-９①-⑳]+')

# 連續 ≥3 個相同小字假名（ぁぃぅぇぉっゃゅょゎゕゖ）— AA 圖裝飾特徵（如「ぃぃぃ」）。
# 真實日文罕用 3+ 連續小字假名；普通字假名（如「ねええ」的 え）排除在此規則外。
_REPEAT_SMALL_HIRA_RE = re.compile(
    r'([ぁぃぅぇぉっゃゅょゎゕゖ])\1{2,}')

# AA 風格雜訊標點前綴：以 `、,，.．\-` 等「日文非起始字元」開頭（如「-へ!.」
# 「,..へ！-」「.込り!」）。真實日文對話幾乎不會以這些字元開頭（會用 ←、…、
# 全形括號或直接內容）；boundary expansion 把 AA 圖中的雜訊標點吃進候選時
# 是強 AA 信號。對命中此模式的候選 -4 分。
# 注意：實驗模式停用 strip-head（讓 AA flavor 留在輸出）後，這個前綴會出現
# 在候選裡 — 此規則就是用「前綴存在」當證據判斷候選是 AA 碎片並剔除。
_AA_PUNCT_PREFIX_RE = re.compile(r'^[、,，.．\-]+')

# AA 風格 latin 前綴：以半形 latin 字母（含大小寫）開頭、後接（可選）更多
# 字母/數字、最後接 CJK 字元（如「jニ」「j爻」「rf7父」「i7从V」「jI斗ぅ示」）。
# 真實日文句子幾乎不會以 latin 字母開頭直接接 CJK；AA 圖則常用此模式作裝飾。
# 即使是合法縮寫（如「LV5の魔法」「iPhone6を買った」），這類句子通常更長
# 且有更多日文信號（連續假名、助詞、長度 ≥ 8），即使被 -3 也能通過總分門檻；
# 短的 AA 碎片則會直接被擋下。
_AA_LATIN_PREFIX_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9]*[぀-ヿ一-鿿]')

# AA 風格小字片假名前綴：以 ァィゥェォャュョッヮヶ 開頭。
# 真實日文罕見以小字片假名開頭（通常作為前一個片假名的修飾，如「ティ」「ファ」）；
# AA 圖則常借小字片假名作裝飾起頭（如「ィｆ芥ぅ」「ィ7从V」）。
_AA_SMALL_KATA_PREFIX_RE = re.compile(r'^[ァィゥェォャュョッヮヶ]')

# AA 風格 latin 尾綴：CJK 字元後接孤立的 1-2 個半形字母（大小寫皆可）、可再接一個
# 全形字母、可再接一個尾標點（如「行灯な心マi」結尾的 `マi`、「怎うぅx,」結尾的
# `ぅx,`、「灯うぅxｘ」結尾的 `ぅxｘ`——半形 `x` 後接全形 `ｘ`）。真實日文句子罕見
# 以 CJK 後直接接 latin 字母結尾；AA 圖則常用此模式（單字母當視覺裝飾）。對命中此
# 模式的候選 -3 分。尾綴**必含至少一個半形字母**——AA 雜湊常混用半／全形 latin
# （`xｘ`），但單獨的全形字母（如「死ｎ」把 `ん` 寫成全形 `ｎ` 的合法對話）不算。
_AA_LATIN_SUFFIX_RE = re.compile(r'[぀-ヿ一-鿿][a-zA-Z]{1,2}[Ａ-Ｚａ-ｚ]?[、,，.．]?$')

# 連續 ≥3 個相同平假名 — AA 圖裝飾特徵（如「んんんんんん」「あああ」）。
# 真實日文擬聲詞如「あはは」「ふふふ」3 同字至多 3 個；若 ≥4 個連續，幾乎肯定是
# AA 裝飾。為兼顧「ふふふ」「あはは」這類笑聲，仍只罰 3+，但在 right_edge
# 時豁免（與 `_REPEAT_KATAKANA_RE` 一致）。
_REPEAT_HIRA_RE = re.compile(r'([ぁ-゜ゟ])\1{2,}')

# 邊界擴展用的 valid char set（與 base_regex 字元集對齊，但排除半形片假名與 AA 標點）
# 含半形單引號 `'`：有作者把 `''`（兩個半形單引號）當雙引號用（如
# 「な''気配''と''匂い''が」），不納入會在每個 `''` 處切斷句子。
# 含 `《》` 書名號：隊名/作品名常以書名號包夾（如「《教会ストリングス》vs
# 《園生クインビーズ》」），不納入會在書名號處切斷句子、丟失內容。
# 含 `〚〛` 白方括號：少數作者用來包技能名（如「一致技の〚ついばむ〛を連打」），
# 不納入會在括號處把句子切成三段、譯文易錯。
_VALID_CHAR_RE = re.compile(
    r'[：＋+a-zA-ZＡ-Ｚａ-ｚ0-9０-９①-⑳'
    r'぀-ゟ゠-ヿ一-鿿'
    r'々〆〤○〇★☆※←→↑↓＆【】（）「」『』《》〚〛！？、。…，．？！,.\-―ーッ%％"“”‘’～〜'
    r"'"
    r']')

_PARTICLES = set('のはをにがでとへやかもだねよわ')


def _is_all_particles(text: str) -> bool:
    """text 是否「整段都是助詞」（每個字元都在 `_PARTICLES`、且非空）。

    多重助詞之所以是強對話信號，是因為助詞通常附著在實詞上（如「私には」的
    に＋は，有實詞「私」）。但整段都是助詞、無任何實詞的短候選（如 AA 圖裡
    `r､にへﾉ∧` 中的「にへ」）並非真實語句，不應享有「多重助詞」的分數加成
    與局部密度豁免。注意：`でも`/`のに` 等合法全助詞詞與此同型，靠「低 AA
    密度脈絡」「同行長伴隨」「行尾位置」等其他信號成立，而非多助詞信號。
    """
    return bool(text) and all(ch in _PARTICLES for ch in text)

# 連續 ≥3 個相同片假名 — AA 圖邊框/裝飾的強烈特徵（如「ニニニ」「ンンン」）。
# 真實日文片假名詞幾乎不會有 3 個連續相同字元；少數擬聲詞如「ガガガ！」會
# 帶句末標點觸發 +2 分補償。
# 排除 `・`(U+30FB 中黑點)：「そんな・・・」這類三連中黑點是日文省略號變體（等價於 `…`），
# 屬合法日文標點而非 AA 裝飾，不應被罰分。
_REPEAT_KATAKANA_RE = re.compile(r'([゠-ヺー-ヿ])\1{2,}')


# ── janome 形態素解析訊號（選用依賴，未安裝時整個機制停用、行為不變）──
# 「這段字串是不是真日文」的語言學訊號：真日文幾乎全由詞典已知詞構成、
# 且含 ≥2 字實詞；AA 碎片則全是未知詞（彡7ぅこ）或單字元已知詞拼湊（にんり）。
# 僅在候選分數落於「邊界帶」時查詢（見 _score_candidate 尾端），把 regex 規則
# 難以裁決的 borderline 案例交給詞典裁決，同時最小化對既有行為的擾動。
_JANOME_TOKENIZER = None
_JANOME_FAILED = False


def _get_janome():
    """惰性初始化 janome Tokenizer；未安裝時回傳 None（機制靜默停用）。"""
    global _JANOME_TOKENIZER, _JANOME_FAILED
    if _JANOME_TOKENIZER is None and not _JANOME_FAILED:
        try:
            from janome.tokenizer import Tokenizer
            _JANOME_TOKENIZER = Tokenizer()
        except Exception:
            _JANOME_FAILED = True
    return _JANOME_TOKENIZER


def _is_cjk_char(ch: str) -> bool:
    cp = ord(ch)
    return (0x3041 <= cp <= 0x30FF or 0x4E00 <= cp <= 0x9FFF
            or ch in '々ー')


# 口語詞補充表：對話中高頻、但 IPADIC 詞典不收（janome 判為未知詞或拆成單字元）
# 的短詞 — 多為「把平假名詞寫成片假名」的口語寫法與俚語。用途：
# - `_janome_signal`：整段等於表中詞 → 強日文；未知 token 在表中 → 視為已知詞。
# - `_allows_len2`：右端對話區內的 2 字詞放行（如行尾單獨一句「ヤダ」）。
# 收錄原則：實測 janome 判不出來（signal ≤ 0）才收；**不收同字重複**
# （ハハ／ミミ 與 AA 筆畫無法區分）。
_COLLOQUIAL_WORDS = frozenset((
    # 指示詞／人稱的片假名寫法
    'コレ', 'ソレ', 'アレ', 'ドレ', 'ソコ', 'ドコ', 'ナニ', 'ナゼ', 'ダレ',
    'コイツ', 'ソイツ', 'ヤツ', 'アンタ', 'オマエ', 'テメエ', 'キサマ', 'アタシ',
    # 感嘆／應答
    'ヤダ', 'やだ', 'ホラ', 'オイ', 'アラ', 'ネエ', 'ウム', 'フム', 'ホウ', 'ヘエ',
    'マア', 'サア', 'ナア', 'ヤア', 'オウ', 'ウワ', 'ウヘ', 'ゲッ', 'チッ', 'ケッ',
    'ムウ',
    # 俚語／形容詞語幹
    'ヤバ', 'ヤベ', 'スゴ', 'ウザ', 'ドヤ', 'ガチ', 'ヤメ', 'マテ', 'ヨセ', 'イケ',
    'ムズ',
))


@lru_cache(maxsize=4096)
def _janome_signal(core: str) -> int:
    """以形態素解析判定 core 的「日文性」：+2 強日文／-2 強雜訊／0 不確定。

    規則（見探測紀錄 testcase/corpus/review/）：
    - 已知詞（reading != '*'）字元數／CJK 總字元數 = known ratio。
    - 未知的**片假名**詞（相異字 ≥2、長 ≥3）視為已知 — 創作角色名
      （パーヴァンシー、デルタスターミー）必然不在詞典。
    - 未知的**同字重複假名**詞（ぇぇぇぇ 拉長）不列入分母（中性）。
    - ratio ≥0.95 且有 ≥2 字已知實詞 → +2；
      ratio <0.5 **或**最長已知詞僅 1 字（にんり、杙ん汐 型拼湊）→ -2。
    含半形片假名時不判定（janome 解不動，交回其他規則）。
    口語詞補充表（`_COLLOQUIAL_WORDS`）：整段等於表中詞 → +2；未知 token 在
    表中 → 視為已知詞。
    """
    tk = _get_janome()
    if tk is None or len(core) < 2:
        return 0
    if core in _COLLOQUIAL_WORDS:
        return 2
    if any(ch in _HALFWIDTH_KANA_CHARS for ch in core):
        return 0
    if len(set(core)) <= 1:
        return 0  # 同字重複（「しししし」拉長/裝飾）：しし=獅子 等詞典巧合
                  # 會誤判為強日文，一律中性交回 _REPEAT_* 懲罰處理
    total = known = 0
    max_known_len = 0
    known_kanji_tokens = 0
    try:
        tokens = list(tk.tokenize(core))
    except Exception:
        return 0
    for t in tokens:
        surf = t.surface
        if t.part_of_speech.split(',')[0] == '記号':
            continue
        if not any(_is_cjk_char(c) for c in surf):
            continue  # 純數字/latin token 不計
        if t.reading != '*' or surf in _COLLOQUIAL_WORDS:
            total += len(surf)
            known += len(surf)
            max_known_len = max(max_known_len, len(surf))
            if _KANJI_RE.search(surf):
                known_kanji_tokens += 1
            continue
        # 未知詞
        if len(set(surf)) == 1:
            continue  # 同字重複（拉長ぇぇぇぇ）不列入分母
        if (len(surf) >= 3
                and all(0x30A0 <= ord(c) <= 0x30FF for c in surf)):
            total += len(surf)
            known += len(surf)  # 片假名專名視為合法內容（不計入 max_known —
            continue            # 未知片假名 run 不足以單獨證明是日文，見 +2 條件）
        total += len(surf)
    if total < 2:
        return 0
    ratio = known / total
    if ratio >= 0.95 and max_known_len >= 2:
        return 2
    # 全是已知詞、且其中 ≥2 個是漢字詞：單一漢字本身就是完整語素（「半/人/半/獣
    # /の/王」「二/撃/決/殺」「急/に/何/す」），不是「にんり」那種假名單字拼湊。
    # 門檻取 3：AA 的「杙ん汐」「灯芥ぅ」也湊得出 2 個生僻漢字詞。含數字的
    # 不適用（「性能値：06」數值格維持原判定）。
    if (ratio >= 0.95 and known_kanji_tokens >= 3
            and not any(ch.isdigit() for ch in core)):
        return 0
    if ratio < 0.5 or max_known_len <= 1:
        # 吃音（片假名+讀點+同片假名，「ヤ、ヤバい」）是強對話特徵，
        # 俚語（ヤバい）常不在詞典，不可因未知詞比例誤殺。
        if _KATA_STUTTER_RE.search(core):
            return 0
        return -2
    return 0


# 成對術語括號（【…】《…》〔…〕『…』〚…〛）：名牌／標籤／技能名／狀態欄常見型
# （如「【質問】」「【フリーナ】」「《頭砕》」「〔砲剣〕」「〚ついばむ〛」）。內容不可含空白或
# 巢狀括號；「」（） 不納入 — AA 圖常借 「（ 作裝飾筆畫，成對誤命中率高。
_BRACKET_TERM_RE = re.compile(
    r'[【《〔『〚][^\s　【】《》〔〕『』〚〛]{1,12}'
    r'(?:[ 　][^\s　【】《》〔〕『』〚〛]{1,12})?[】》〕』〛]')
# 連續 ≥3 漢字：純漢字名詞（「主人公」「難易度」「王国元老院」）。只在
# 「文字區塊」內作為錨點 — AA 圖大量借用裝飾漢字（淡上丕旦丑…），
# 無區塊脈絡時此錨點假陽性過高。
_KANJI_RUN3_RE = re.compile(r'[一-鿿々]{3,}')
# 連續 ≥4 個相同非空白字元：AA 牆／表格框線／量表（ニニニニ、工工工、■■■■）
# 的行級特徵。行級分類用；與候選級的 _REPEAT_*_RE（≥3）門檻不同 — 行級容忍
# 「あああ」「………」等 3 連合法重複。
_SAME_CHAR_RUN4_RE = re.compile(r'(\S)\1{3,}')
# 半形片假名（含濁點半濁點）run ≥3 — 文字區塊限定錨點用
_HALFWIDTH_KANA_RUN3_RE = re.compile(r'[ｦ-ﾟ]{3,}')
# 行級「文字行」訊號：連續 ≥3 個真平假名（AA 圖散落的 して/いう/にへ 至多
# 2 連；真對話/說明文幾乎必有 3 連，如「でした」「ということ」）。
# 同字重複（んんん）另以 distinct ≥2 過濾。
_LINE_HIRA_RUN3_RE = re.compile(r'[ぁ-ゖ]{3,}')
# 行級「結構化行」（'S'）訊號用：狀態表／對話框行的框線前導字元（重線框、
# 雙線框；AA 筆畫慣用的是細線 │ 與半形 |，不在此列）與 ■□ 量表字元。
# 框線／量表／半形 | 是結構標記而非 AA 筆畫 — 計算 'S' 噪聲比時從分子
# 分母同時剔除（┏┓┣┫━ 等都在 DEFAULT_SYMBOL_REGEX 裡，不剔除的話
# 狀態表行會因框線與量表被誤標成 'A'）。
_BOX_LEAD_CHARS = set('┃┏┓┗┛┣┫┠┨┝┥║╔╗╚╝╠╣')
_GAUGE_CHARS = set('■□')


def _line_block_signal(line: str, symbol_regex: re.Pattern) -> str:
    """單行的區塊訊號：'T'（文字行）/ 'S'（結構化行）/ 'A'（AA 行）/ '-'（不確定）。

    - 'T'：含「連續 ≥3 個真平假名、且 ≥2 相異」的 run，**且**行級噪聲比 <0.3。
      AA 圖的散落平假名（して/いう/ぃじ）至多 2 連、裝飾重複（んんん）同字 —
      都不命中；對話與說明文幾乎必有此 run。噪聲比條件排除「左 AA 圖＋右對話」
      的混合行 — 那種行的對話靠右端/對話框機制保護即可，整行當文字行反而會
      讓左側 AA 牆碎片（ニニ…）搭上文字區塊加分。
    - 'S'：結構化行 — RPG 狀態表／對話框的框內內容列（「┃〔ＳTＲ〕 09 ■■」
      「┃バラン」「　||　敵陣：デルタスターミー」）。判定：行首（去空白）為
      框線字元（`_BOX_LEAD_CHARS`）或 `||`，且剔除框線／量表／`|` 後
      噪聲比 <0.3、並含 ≥2 個假名漢字實字**或**成對術語括號（【ＨＰ】型全形
      英數標籤也算）。映為 'struct'：文字區塊特權與 'T' 相同，
      另外豁免 janome 擊殺帶（見 `_classify_blocks`）。
    - 'A'：平假名 ≤1、實體字元 ≥6，且「AA 噪聲字元 ∪ 同字 4 連 run」佔比 ≥ 0.5。
      同字 run 涵蓋 symbol_regex 未收錄的 AA 牆用字（全形 ニ、二、工、■…）。
    - '-'：字太少或訊號不明，交由 `_classify_blocks` 的鄰行填補決定。

    「左 AA 圖＋右對話」混合行：若行有右端對話區（`_dialogue_region`，有寬
    間隔），且間隔左側有實體內容、「像 AA 的字元」佔比 ≥0.3，則**只以左側**
    判定本行訊號。右側對話夠長時會把整行噪聲比稀釋到 <0.3 而被標成 'T'，左側
    AA 跟著享有文字區塊特權（半形片假名錨點、+2）→ 誤抓「ｸﾞｯ」「ｰzゃく」這類
    AA 內的狀聲字／碎片。右側對話不需要文字區塊特權 — 由對話區的行尾加分保護。
    「像 AA 的字元」＝ AA 噪聲（`aa_noise_ratio` 的定義）**或**非合法內文字元：
    `= / _ { } ^` 等常見筆畫不在 symbol_regex 裡，只算噪聲會把
    「《==|ぃぃ　＿_ぃぃ《==》ノ/」這種左側 AA 低估成 0.19。
    """
    full_line = line
    reg = _dialogue_region(line)
    if reg is not None and reg[2]:
        left = line[:reg[0]]
        body = [ch for ch in left if not ch.isspace()]
        aa_like = sum(1 for ch in body
                      if (ch in _HALFWIDTH_KANA_CHARS or ch in _AA_PUNCT_CHARS
                          or symbol_regex.match(ch) or not _is_valid_char(ch)))
        if len(body) >= 3 and aa_like / len(body) >= 0.3:
            line = left
    non_space = 0
    hira = 0
    marked = [False] * len(line)
    for i, ch in enumerate(line):
        if ch.isspace():
            continue
        non_space += 1
        if 0x3041 <= ord(ch) <= 0x3096:  # 真平假名（排除 ゝゞ 疊字標記）
            hira += 1
        if (ch in _HALFWIDTH_KANA_CHARS or ch in _AA_PUNCT_CHARS
                or symbol_regex.match(ch)):
            marked[i] = True
    for m in _SAME_CHAR_RUN4_RE.finditer(line):
        for i in range(m.start(), m.end()):
            marked[i] = True
    noise = sum(1 for i, ch in enumerate(line)
                if marked[i] and not ch.isspace())
    ratio = noise / non_space if non_space else 0.0
    # 另以「非合法內文字元」佔比把關：`; ' = { }` 等不在 symbol_regex 裡的筆畫
    # 佔多數的行（「にんり`ﾉ＼/-ヽjI斗-＝ﾆ　…,ィ升;';';';」）不是文字行。
    invalid = sum(1 for ch in line
                  if not ch.isspace() and not _is_valid_char(ch)
                  and ch not in _TEXT_BLOCK_EXTRA_CHARS)
    if (non_space and ratio < 0.3 and invalid / non_space < 0.3
            and any(len(set(m.group(0))) >= 2
                    for m in _LINE_HIRA_RUN3_RE.finditer(line))):
        return 'T'
    # 漢字密集的說明文行（如 RPG 技能描述「攻撃力に+(SL/2)を加算した[斬]攻撃
    # を行う。」）常無 3 連平假名 run，但有多個散落平假名且幾乎零 AA 噪聲。
    # 額外要求整行無半形片假名 — 低噪聲但含 ﾆﾆ 等半形片假名的行仍是 AA。
    if (hira >= 4 and non_space >= 8 and ratio < 0.15
            and not any(ch in _HALFWIDTH_KANA_CHARS for ch in line)):
        return 'T'
    # 'S'：框線前導的結構化行。狀態表數值列（「┃〔ＳTＲ〕 09 ■■■■」）平假名
    # 少、框線量表又命中噪聲字元集，若不特判會被誤標 'A' 或落成 '-'（技能描述
    # 「┃　TP1<腕> ：遠隔・槍/攻撃力に+(SL/2)した…」散落平假名 <4 不滿足規則二）
    # → 擴展字元不放行 → 在 /() 處切碎。框線／量表／半形 | 是結構標記，從噪聲
    # 比的分子分母同時剔除後再判。
    # 整行乾淨文字：整行（去頭尾空白）就是一個對話區、左側沒有任何東西，且含
    # ≥3 個相異的非筆畫實字 → 文字行。原本的 'T' 需要連續平假名，純片假名／
    # 漢字假名混寫的獨立短行（「先発　ピカチュウ」「デスメイカー感」
    # 「ビンゴォ・・・」）因此落成中性、被無平假名懲罰擋掉。AA 行幾乎必含非合法
    # 內文字元；整行只有「して」「へへ」這種 2 字的不算。
    # 半形括號在這裡視同全形（「魔王軍　竜の軍団　隊長　ゴール(ブラックドラゴン)」）。
    # 文字區塊擴展字元（量表 ■□、＜＞ 等）在這裡視同中黑點（合法內文、非實字；
    # 「スシヌ　：　■■■＜MAX＞」）。
    creg = reg if reg is not None else _dialogue_region(
        ''.join('・' if ch in _TEXT_BLOCK_EXTRA_CHARS or ch in '△▲' else ch
                for ch in full_line.replace('(', '（').replace(')', '）')))
    if (creg is not None and not full_line[:creg[0]].strip()
            and not _AA_WALL_RUN_RE.search(full_line)):
        distinct = {ch for ch in _LETTER_RE.findall(full_line[creg[0]:creg[1]])
                    if not symbol_regex.match(ch)}
        # 須含 ≥2 個相異假名：純漢字的獨立行（「○武装魔法」「通常強化」）依政策不抓
        if len(distinct) >= 3 and sum(
                1 for ch in distinct if _KANA_LETTER_RE.match(ch)) >= 2:
            return 'T'
    stripped = line.lstrip(' 　')
    if stripped and (stripped[0] in _BOX_LEAD_CHARS
                     or stripped.startswith('||')):
        # 頭尾都是重框線（「┃　ティアマト　　ｴﾝｼｪﾝﾄ　┃」）：框內的半形片假名是
        # 表格內容，不算噪聲
        closed = stripped.rstrip()[-1:] in _BOX_LEAD_CHARS
        s_non_space = s_noise = content = 0
        for i, ch in enumerate(line):
            if (ch.isspace() or ch in _BOX_LEAD_CHARS
                    or ch in _GAUGE_CHARS or ch == '|'):
                continue
            s_non_space += 1
            if marked[i] and not (closed and ch in _HALFWIDTH_KANA_CHARS):
                s_noise += 1
            cp = ord(ch)
            if 0x3041 <= cp <= 0x30FF or 0x4E00 <= cp <= 0x9FFF or ch == '々':
                content += 1
        if (s_non_space and s_noise / s_non_space < 0.3
                and (content >= 2 or _BRACKET_TERM_RE.search(line))):
            return 'S'
    if hira <= 1 and non_space >= 6 and noise / non_space >= 0.5:
        return 'A'
    return '-'


def _classify_blocks(lines: list[str], symbol_regex: re.Pattern) -> list[str]:
    """全文前置掃描：把每行分類為 'text' / 'struct' / 'aa' / 'neutral' 區塊。

    步驟：逐行算 `_line_block_signal` → 夾在**同標籤**行之間、長度 ≤2 的
    '-' 縫隙以該標籤填補（run-length 平滑）→ 'T'→'text'、'S'→'struct'、
    'A'→'aa'、其餘 neutral。'struct' 享有與 'text' 相同的文字區塊特權
    （錨點／擴展字元／孤立過濾豁免／評分），**唯一差異**是 janome 擊殺帶
    只對 'struct' 豁免 — 'T' 涵蓋「左 AA＋右對話」混合行，AA 半邊的生僻
    漢字串（「奚从杙鈊、」）仍需擊殺；'S' 是框線引導的名牌／表格行，
    未知專名（「カルラ」「〕Rank4/ヒーターシールド」）先驗上是內容。

    輸入 <5 行時一律回傳 neutral：單行／小片段（如 failcase 驗證、
    extraction-testcase-maintenance skill 的逐行呼叫）無垂直脈絡可言，
    必須與無區塊機制時的行為完全一致。
    """
    n = len(lines)
    if n < 5:
        return ['neutral'] * n
    raw = [_line_block_signal(line, symbol_regex) for line in lines]
    # 縫隙填補：'-' run（長度 ≤2）兩側緊鄰的非 '-' 標籤相同 → 填為該標籤
    i = 0
    while i < n:
        if raw[i] != '-':
            i += 1
            continue
        j = i
        while j < n and raw[j] == '-':
            j += 1
        if (j - i) <= 2 and i > 0 and j < n and raw[i - 1] == raw[j]:
            for k in range(i, j):
                raw[k] = raw[i - 1]
        i = j
    mapping = {'T': 'text', 'S': 'struct', 'A': 'aa', '-': 'neutral'}
    return [mapping[r] for r in raw]


def _find_anchors(line: str, in_text_block: bool = False) -> list[tuple[int, int]]:
    """掃描行內所有錨點 [start, end) 區間，依起點排序。

    `in_text_block=True`（行位於文字區塊）時額外啟用「連續 ≥3 漢字」錨點，
    捕捉純漢字名詞（狀態表欄位、名牌）；AA 區塊／中性行不啟用（假陽性高）。
    """
    anchors: list[tuple[int, int]] = []
    for m in _HIRAGANA_RUN_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _KATAKANA_RUN_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _KANJI_HIRA_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _OKURIGANA_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _SHORT_UTT_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _NUMBER_OPTION_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _KANJI_END_PUNCT_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _COUNTER_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _KATA_STUTTER_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _KATA_PARTICLE_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    for m in _KATA_UTT_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    # 數字比較選項（「50<= 配慮ナシ」）：比較號後面那一段是選項內容
    for m in _COMPARE_OPTION_RE.finditer(line):
        if _LETTER_RE.search(m.group(1)):
            anchors.append((m.start(1), m.end(1)))
    # 單一平假名＋刪節號（「…ですわ だ……」的「だ……」）：語尾被空白隔開的一拍。
    # 刪節號 `…` AA 不用；能否保留仍看分數與同側伴隨。
    for m in _HIRA_ELLIPSIS_RE.finditer(line):
        anchors.append((m.start(), m.end()))
    # 框線開頭的表格列（「┃　ネギ　　…」）：2 個相異假名的段是名稱欄
    if line.lstrip(' 　')[:1] in _BOX_LEAD_CHARS:
        for m in _KANA2_SEG_RE.finditer(line):
            if m.group(1)[0] != m.group(1)[1]:
                anchors.append((m.start(1), m.end(1)))
    # 重框線之間的半形片假名詞（「┃　ヘラクレス　　ﾓﾝｽﾀｰ　┃」）
    for m in _HALFWIDTH_KANA_RUN3_RE.finditer(line):
        if (any(c in '┃║' for c in line[:m.start()])
                and any(c in '┃║' for c in line[m.end():])):
            anchors.append((m.start(), m.end()))
    # 成對術語括號錨點（不限區塊）：內容需含 CJK 實字（漢字／假名）才算，
    # 排除「【1D100:38】」這類純骰子（另有 _DICE 處理）以外的純英數雜訊。
    for m in _BRACKET_TERM_RE.finditer(line):
        inner = m.group(0)[1:-1]
        if any(0x3041 <= ord(c) <= 0x30FF or 0x4E00 <= ord(c) <= 0x9FFF
               or c == '々' for c in inner):
            anchors.append((m.start(), m.end()))
        elif (in_text_block and all(c.isalnum() for c in inner)
                and any(c.isalpha() for c in inner)):
            # 文字區塊限定：全形／半形英數標籤（「【ＨＰ】」「〔ＳTＲ〕」）。
            # 需含字母 — 純數字（「【123】」）非標籤；「【1D100:38】」的 `:`
            # 使 isalnum 不成立，仍被排除（骰子另有 _DICE 處理）。
            anchors.append((m.start(), m.end()))
    if in_text_block:
        for m in _KANJI_RUN3_RE.finditer(line):
            anchors.append((m.start(), m.end()))
        # 半形片假名 run ≥3：文字行中的半形片假名詞（「ﾓﾝｽﾀｰ」「ｴﾝｼｪﾝﾄ」）。
        # AA 區塊／中性行不啟用 — 半形片假名正是 AA 最大宗噪聲。
        for m in _HALFWIDTH_KANA_RUN3_RE.finditer(line):
            anchors.append((m.start(), m.end()))
    # 右端對話區的「詞典佐證段」錨點：區內以空白分開的每一段，若上面的錨點
    # 規則都沒命中（純漢字「対応完了」「非難轟々」、片假名 2 字「ヤダ」、
    # 片假名＋平假名「ウケる」），只要詞典判定為強日文（含口語詞補充表）就整段
    # 當錨點。必須有詞典佐證 — AA 右緣的「ニ二ニ」「从乂」同樣是乾淨的合法字元。
    # 不含假名的段（純漢字）另須「寬間隔左側有內容」（真的是左圖右文）且非框線
    # 開頭的狀態表列：獨立成行的純漢字標題（「　　○忍術」）與數值格
    # （「┃[形態]　　討伐」）依政策不抓 — 中文讀者看得懂，或交給術語表。
    reg = _dialogue_region(line)
    if reg is not None and reg[2]:
        kanji_ok = (bool(line[:reg[0]].strip())
                    and line.lstrip(' 　')[:1] not in _BOX_LEAD_CHARS)
        for m in re.finditer(r'\S+', line[reg[0]:reg[1]]):
            s, e = reg[0] + m.start(), reg[0] + m.end()
            if any(a_s < e and s < a_e for a_s, a_e in anchors):
                continue
            # 錨點只取去掉行尾標誌（」）❤ 等）後的本體
            while s < e and line[s] in _RIGHT_EDGE_CLOSERS:
                s += 1
            while e > s and line[e - 1] in _RIGHT_EDGE_CLOSERS:
                e -= 1
            seg = line[s:e]
            if ((kanji_ok or _KANA_LETTER_RE.search(seg))
                    and _LETTER_RE.search(seg) and _janome_signal(seg) > 0):
                anchors.append((s, e))
    anchors.sort()
    return anchors


def _is_valid_char(ch: str) -> bool:
    """是否屬於可擴展的 valid char（非 AA 噪聲）。"""
    if ch in _HALFWIDTH_KANA_CHARS:
        return False
    if ch in _AA_PUNCT_CHARS:
        return False
    return bool(_VALID_CHAR_RE.match(ch))


# 文字區塊限定的擴展字元：`/()[]<>=` 等在 AA 圖中是線條筆畫（故不在
# `_VALID_CHAR_RE`），但在文章／狀態表行中是內容的一部分（「TP2<腕>：白兵・
# 砲剣/攻撃力に+((SL/2)+7)を加算した[斬]攻撃」「初手､10まんボルト」「◆参加
# メンバー」「お見事───」）。只在行屬於文字區塊時放行，避免把句子切碎。
# 不含 `│|｜┃`（對話框／表格欄邊界，跨欄合併會把不同欄位黏在一起）。
# `÷×` 是狀態表算式用字（「(遠隔攻撃の達成値÷10)」）；`〔〕` 讓「〔盾　〕
# Rank4/ヒーターシールド」這類「內含空白的括號標籤＋接續內容」段落，
# 從右側錨點左擴時能把段內的 `〕` 一併收進（gold 粒度即為 `〕Rank4/…`）。
_TEXT_BLOCK_EXTRA_CHARS = set('/()[]<>＜＞=＝｡､・◆◇■□─━÷×〔〕')


_TRAILING_HW_WORD_RE = re.compile(r'[ｦ-ﾟ]{4,}(?=[ 　]|$)')


def _expand_boundary(line: str, start: int, end: int,
                     block: str = 'neutral') -> tuple[int, int]:
    """從錨點 [start, end) 向兩側擴張到非 valid char / 連續空白邊界。

    `block` 為 'text'／'struct' 時額外放行 `_TEXT_BLOCK_EXTRA_CHARS` 與
    半形片假名 — 文字行中的半形片假名是內容（「ﾓﾝｽﾀｰ」「ｹﾞﾌﾝｹﾞﾌﾝ」）
    而非 AA 噪聲。右端對話區（`_dialogue_region`，有寬間隔）內另放行向右的
    框線破折號 `─━` — 句尾拉長線（「急に何す──」），與文字區塊的
    「お見事───」一致。
    """
    def ok(ch: str) -> bool:
        if block in ('text', 'struct') and (ch in _TEXT_BLOCK_EXTRA_CHARS
                                            or ch in _HALFWIDTH_KANA_CHARS):
            return True
        return _is_valid_char(ch)

    def fraction_slash(i: int) -> bool:
        # 夾在兩個數字中間的斜線是分數（「1/10を容易く」「体力が1/3以下」）
        return (line[i] in '/／' and 0 < i < len(line) - 1
                and line[i - 1].isdigit() and line[i + 1].isdigit())

    in_region = _in_dialogue_region(line, start, end)
    # 向左
    while start > 0:
        ch = line[start - 1]
        if ch in (' ', '　'):
            # 只要遇到空白就停（連續空白 / AA padding 邊界）
            break
        if not (ok(ch) or (in_region and ch in '()')
                or fraction_slash(start - 1)):
            break
        start -= 1
    # 向右
    while end < len(line):
        ch = line[end]
        if ch in (' ', '　'):
            break
        if not (ok(ch) or (in_region and ch in '─━()')
                or fraction_slash(end)):
            break
        end += 1
    # 句子後面緊接（無空白）一整段半形片假名、且該段一路到空白或行尾：那是台詞的
    # 一部分（「…イカれたメンバー、ｹﾞﾌﾝｹﾞﾌﾝ」的咳嗽聲），不是 AA。前面須已是含
    # 平假名的 ≥5 字句子，半形段須 ≥4 字。
    m = _TRAILING_HW_WORD_RE.match(line, end)
    if (m and end - start >= 5
            and any(0x3041 <= ord(c) <= 0x3096 for c in line[start:end])):
        end = m.end()
    return start, end


def _merge_overlapping(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """合併重疊或相鄰的區間。"""
    if not spans:
        return []
    spans = sorted(spans)
    merged: list[tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _local_aa_density(line: str, start: int, end: int,
                      symbol_regex: re.Pattern, window: int = 8) -> float:
    """計算 match 左右各 `window` 字元視窗內的 AA 噪聲密度。

    AA 噪聲 = 半形片假名 ∪ AA 慣用標點 ∪ symbol_regex 命中字元。
    **分母為「非空白字元數」** — AA 圖的 padding 大多為空白，若以總字元數為
    分母，會把噪聲密度稀釋（如 `:.:.:rﾏー-=彡` 周圍若混入大量空白）。改以
    非空白字元為分母，可正確反映「實際有實體字元的區域中 AA 噪聲佔比」。
    """
    left_start = max(0, start - window)
    right_end = min(len(line), end + window)
    context = line[left_start:start] + line[end:right_end]
    if not context:
        return 0.0
    noise = 0
    non_space = 0
    for ch in context:
        if ch in (' ', '　'):
            continue
        non_space += 1
        if (ch in _HALFWIDTH_KANA_CHARS
                or ch in _AA_PUNCT_CHARS
                or symbol_regex.match(ch)):
            noise += 1
    if non_space == 0:
        return 0.0
    return noise / non_space


def aa_noise_ratio(text: str, symbol_regex: re.Pattern) -> float:
    """`text` 中「AA 噪聲字元」佔「非空白字元」的比例（0.0 ~ 1.0）。

    AA 噪聲的定義與 `_local_aa_density` 一致：半形片假名 ∪ AA 慣用標點
    (`_AA_PUNCT_CHARS`) ∪ `symbol_regex` 命中字元。無非空白字元時回 0.0。

    用途：替換翻譯時判斷「某行被替換原文的右側殘留內容」是否像 AA 圖
    （見 `translation_engine._right_side_has_aa`）。
    """
    noise = 0
    non_space = 0
    for ch in text:
        if ch in (' ', '　'):
            continue
        non_space += 1
        if (ch in _HALFWIDTH_KANA_CHARS
                or ch in _AA_PUNCT_CHARS
                or symbol_regex.match(ch)):
            noise += 1
    return noise / non_space if non_space else 0.0


def _class_transitions(text: str) -> int:
    """字元類別跳轉次數（hira/kata/kanji/latin/digit/punct/other 之間）。"""
    def cls(ch: str) -> str:
        cp = ord(ch)
        if 0x3040 <= cp <= 0x309F:
            return 'h'
        if 0x30A0 <= cp <= 0x30FF:
            return 'k'
        if 0x4E00 <= cp <= 0x9FFF:
            return 'c'
        if ('a' <= ch.lower() <= 'z') or 0xFF21 <= cp <= 0xFF5A:
            return 'l'
        if ch.isdigit():
            return 'd'
        return 'p'
    if len(text) < 2:
        return 0
    last = cls(text[0])
    n = 0
    for ch in text[1:]:
        c = cls(ch)
        if c != last:
            n += 1
        last = c
    return n


# ── 方案 D：規則權重表 ──────────────────────────────────────────
# `_score_candidate` 的每條規則是一個「特徵」；權重集中於此表（現值＝人工調校版，
# testcase/corpus/fit_weights.py 可用語料離線擬合後改寫此表）。分數門檻與 janome
# 邊界帶皆以 `_SCORE_THRESHOLD` 為基準（見各呼叫端）。
_SCORE_THRESHOLD = 2
_SCORE_WEIGHTS = {
    'kana_run': 3,          # ≥2 連續平/片假名
    'particle': 2,          # 含 ≥1 助詞
    'multi_particle': 2,    # 助詞 count ≥2 且非整段助詞
    'len5': 1,              # 長度 ≥5
    'okurigana': 3,         # 漢字+平假名+漢字
    'kanji_hira': 2,        # 漢字+平假名（與 okurigana 互斥）
    'num_option': 3,        # 數字選項/範圍
    'fw_exclaim': 2,        # 全形 ！？（與下兩者互斥）
    'hw_exclaim': 1,        # 半形 !?
    'jp_punct': 1,          # 。、…
    'right_edge': 2,        # 行尾對話
    'box_bounded': 2,       # 對話框內
    'name_tag': 2,          # 名牌前綴
    'bracket_term': 2,      # 成對術語括號
    'density_no_strong': -4,   # 局部密度 >0.4 且非 strong_jp
    'density_strong': -1,      # 局部密度 >0.4 但 strong_jp
    'self_noise': -5,          # 自身噪聲 >0.4（非文字區塊）
    'class_trans': -2,         # 類別跳轉率 ≥0.5
    'repeat_kata': -3,         # 連續同片假名
    'repeat_small_hira': -3,   # 連續同小字假名
    'repeat_hira': -3,         # 連續同平假名
    'latin_prefix': -6,        # AA latin 前綴
    'latin_suffix': -3,        # AA latin 尾綴
    'small_kata_prefix': -3,   # 小字片假名前綴
    'punct_prefix': -4,        # 雜訊標點前綴
    'hira_kata_hira': -3,      # 平假名夾片假名
    'kata_hira_kata': -3,      # 片假名夾平假名
    'no_hira': -3,             # len≥4 無平假名非 strong（非文字區塊）
    'block_text': 2,           # 文字區塊
    'block_aa': -2,            # AA 區塊（無平假名、無豁免）
}
# fit_weights.py 收集特徵用：設為 callable(text, fired_features: dict) 時，
# 每次評分都會回呼一次（在 janome 仲裁之前）。正常執行時為 None。
_FEATURE_HOOK = None


def _score_candidate(text: str, line: str, start: int, end: int,
                     symbol_regex: re.Pattern,
                     block: str = 'neutral') -> int:
    fired: dict[str, int] = {}

    def w(name: str) -> int:
        fired[name] = 1
        return _SCORE_WEIGHTS[name]

    s = 0
    has_run = bool(_HIRAGANA_RUN_RE.search(text)
                   or _KATAKANA_RUN_RE.search(text))
    if has_run:
        s += w('kana_run')
    particle_count = sum(1 for ch in text if ch in _PARTICLES)
    distinct_particles = len({ch for ch in text if ch in _PARTICLES})
    all_particles = _is_all_particles(text)
    if particle_count >= 1:
        s += w('particle')
    if particle_count >= 2 and not all_particles:
        s += w('multi_particle')  # 多重助詞 = 強烈日文對話信號（容忍局部 AA 噪聲）；
                                  # 整段都是助詞、無實詞（如 AA 裡的「にへ」）不算
    if len(text) >= 5:
        s += w('len5')
    # 送り仮名 pattern（漢字+1平假名+漢字）— 動詞活用形 + 後接漢字的強日文信號，
    # 涵蓋「頑張れ御貴族様」「歩いて行く」這類 kanji-heavy、無連續假名、無格助詞的情況。
    # 給 +3 較高分數補償「不再列入 strong_jp」的影響（見 `strong_jp` 註解）。
    if _OKURIGANA_RE.search(text):
        s += w('okurigana')
    # 漢字+平假名 pattern — 動詞活用 / 形容詞活用 / 名詞+助詞 的強日文信號。
    # 涵蓋「奪う」「私だ」「行く」這類短而標準的日文。AA 圖極少湊出此 pattern。
    elif _KANJI_HIRA_RE.search(text):
        s += w('kanji_hira')
    # 數字選項 pattern — 安価/投票格式（「１０：ご主人様」「１～３：ママぁ」）。
    # 使用者觀察：選項後通常不接 AA 圖，是強對話信號，給較高 bonus。
    has_num_option = bool(_NUMBER_OPTION_RE.search(text)
                          or _NUMBER_RANGE_RE.match(text))
    if has_num_option:
        s += w('num_option')
    # 句末標點 bonus。全形 `！？` 是強口語/對話信號（+2）；半形 `!?` 在 AA 圖
    # 中常被借作裝飾，信號較弱（+1）；`。、…` 一般日文標點（+1）。
    if any(ch in text for ch in '！？'):
        s += w('fw_exclaim')
    elif any(ch in text for ch in '!?'):
        s += w('hw_exclaim')
    elif any(ch in text for ch in '。、…'):
        s += w('jp_punct')
    # 行尾對話 bonus + 多重懲罰豁免：典型 AA 排版（左圖右文），右側候選
    # 且左側有寬空白間隔時，幾乎肯定是對話。免疫局部密度／類別跳轉／
    # 連續同片假名（涵蓋「ハハハ」笑聲）／連續小字假名等懲罰。
    is_right_edge = _is_right_edge_dialogue(line, start, end)
    if is_right_edge:
        s += w('right_edge')
    # 對話框內 bonus + 密度豁免：候選兩側被 ｜| / ＜＞ / │ 包夾時。
    # 對話框內的合法日文（如「│一旦止め―――│」）因 │ 邊框會把局部 AA 密度
    # 拉高被誤殺；偵測到對話框邊界時，把它視為強日文信號豁免密度懲罰。
    is_box_bounded = _is_dialogue_box_bounded(line, start, end)
    if is_box_bounded:
        s += w('box_bounded')
    # 名牌前綴 bonus + 密度豁免：候選前方為「【說話者】───」名牌時，
    # 名牌後的對話常被破折號 `───`（屬 symbol_regex）拉高局部密度而誤殺。
    # 候選後方緊接骰子（「尚シュナイゼル　【1D2:2】」「ゴブの躍進　【1D100:2】」）
    # 同樣是強脈絡：骰子前面的就是判定項目名。
    has_name_tag = bool(_NAME_TAG_PREFIX_RE.search(line[:start])
                        or _DICE_SUFFIX_RE.match(line[end:])
                        or _COMPARE_OPTION_PREFIX_RE.search(line[:start]))
    if has_name_tag:
        s += w('name_tag')
    # 成對術語括號 bonus + 密度/無平假名豁免：候選整體是「【…】《…》〔…〕『…』」
    # 成對括號術語（名牌/標籤/技能名，如「【質問】」「【フリーナ】」「《頭砕》」）。
    # AA 圖幾乎不會湊出「成對全形術語括號＋內含 CJK 實字」，視為強日文信號 —
    # 否則純漢字/純片假名術語會被「無平假名 -3」誤殺（「【２年後】」「【戦闘準備】」）。
    # 首尾的半形點點串（`..【２年後】`「大将赤犬が.....」）是本站台常見的
    # 裝飾性省略點，不影響候選本體的判定 — 括號術語比對與自身噪聲計算
    # 都以剝除首尾點點後的核心為準（候選文字本身保留點點）。
    core = text.strip('.．')
    is_bracket_term = bool(_BRACKET_TERM_RE.fullmatch(core)) and any(
        0x3041 <= ord(c) <= 0x30FF or 0x4E00 <= ord(c) <= 0x9FFF or c == '々'
        for c in core[1:-1])
    if is_bracket_term:
        s += w('bracket_term')
    # AA 噪聲懲罰：在「強日文信號」缺席時才嚴罰。
    # 注意：`_OKURIGANA_RE` 與 `_KANJI_HIRA_RE` 雖然有分數 bonus，但不列入
    # strong_jp — AA 圖中「kanji+hira」「kanji-hira-kanji」三字偶然碰撞時
    # （如「灯な心」「彡く弍」）若也豁免局部 AA 密度懲罰，會放掉大量假陽性。
    any_hira = any(0x3041 <= ord(c) <= 0x309F for c in text)
    # 註：曾把「`has_run` 且 len≥7 且含平假名」也列入 strong_jp（讓長對話豁免局部
    # 密度懲罰），但這會讓 AA 雜湊（如「にう--ｒぅ.」局部密度 1.0、含 `--` 與全形
    # latin）逃過懲罰；真實長對話幾乎都另含 ≥2 助詞或 `！？。`，已由其他 strong_jp
    # 條件涵蓋，故移除此弱豁免（base 無任何條目單靠它成立）。
    # strong_jp 的句末標點只認**全形** `！？。` — 半形 `!?` 信號不足以豁免
    # 局部 AA 密度懲罰（避免「ンへ!」這類含半形 `!` 的 AA 碎片被放行）。
    # strong_jp（密度豁免）用「相異」助詞數，不用 count —— 同一助詞重複（如 rへへハ
    # 的 へへ）不算多種對話信號，count=2 但 distinct=1 不豁免；distinct≥2 才豁免。
    # 但 `+2 多重助詞 bonus` 仍用 count（保留對「まだだ」這類 count=2/distinct=1
    # 的合法日文的支援，靠 bonus 加分跨過 score≥2 門檻而不靠密度豁免）。
    strong_jp = ((distinct_particles >= 2 and not all_particles)
                 or any(ch in text for ch in '！？。')
                 or has_num_option
                 or is_right_edge
                 or is_box_bounded
                 or has_name_tag
                 or is_bracket_term
                 or bool(_LONG_HIRA_RUN_RE.search(text)))
    # 注意：分母改為「非空白字元數」後（見 `_local_aa_density`），閾值
    # 從原本 0.6 降到 0.4，否則 AA padding 大量空白會把比例壓低逃避懲罰。
    density = _local_aa_density(line, start, end, symbol_regex, 8)
    if density > 0.4 and not strong_jp:
        s += w('density_no_strong')
    elif density > 0.4:
        s += w('density_strong')
    # 候選「自身」AA 噪聲密度懲罰：候選文字本身含過多 AA 噪聲字元（symbol_regex
    # 命中 / 半形片假名 / AA 標點）時，即使有 has_run 等強信號也幾乎肯定是 AA
    # 碎片（如「丈ｒうっ.o.,.」這類錨點假名混入點線雜訊）。此懲罰不受 strong_jp
    # 豁免 — strong_jp 豁免的是「鄰近」AA 噪聲，候選自身內部噪聲是更直接的證據。
    # 文字行豁免：半形片假名詞（「ﾓﾝｽﾀｰ」）在文字行是內容非噪聲。
    # 以 core（剝除首尾點點）計算 — 「大将赤犬が.....」的裝飾點點
    # 會把噪聲比拉過 0.4，但候選本體是乾淨的日文。
    # 重框線表格內的純半形片假名詞（「ﾓﾝｽﾀｰ」）是內容，同樣豁免。
    if (len(text) >= 4 and block not in ('text', 'struct')
            and not (is_box_bounded
                     and all(ch in _HALFWIDTH_KANA_CHARS for ch in text)
                     and any(c in '┃║' for c in line[:start]))
            and aa_noise_ratio(core, symbol_regex) > 0.4):
        s += w('self_noise')
    # 註：曾評估「整行 AA 比例懲罰」，但實測無效 — AA 圖常用 content-class 字元
    # （latin `i`/`l`、漢字 `彡`/`从`）當裝飾「柱子」，會把整行比例稀釋（如
    # `|i:i:i|` 中的 `i` 算 content），導致純 AA 行的比例反而比合法短句行還低。
    # 改善「AA 圖中碰巧像日文的碎片」（如 `怎うぅx,`）的正解是補強
    # DEFAULT_SYMBOL_REGEX（用 scan_aa_symbols.py 找高頻裝飾字元），讓
    # `_local_aa_density` 的判定更準。
    # 類別跳轉率懲罰：只在較長文字、且無強日文信號時才套用。
    # 門檻從 5 升到 6 — 避免「お腹痛い）」這類 5-char 日文短句（漢字-平假名
    # -漢字-平假名-閉括號，類別頻繁跳轉但合法）被誤殺。
    if (len(text) >= 6 and _class_transitions(text) / len(text) >= 0.5
            and not strong_jp):
        s += w('class_trans')
    # 連續相同片假名懲罰：AA 圖邊框/裝飾特徵；行尾對話豁免（涵蓋「ハハハ」笑聲）
    # 對話框內同樣豁免（「|　ハハハハハ　|」）
    # （兩側都緊貼豎線的不算 —「|ニ|ヨヨヨヨヨ|ニ|」是 AA 牆；「＜ガキィィィィン！！＞」
    # 這種緊貼 ＜＞ 的狀聲字照樣豁免）
    box_text = is_box_bounded and not (
        line[start - 1:start] in _PIPE_MARKERS
        and line[end:end + 1] in _PIPE_MARKERS)
    if _REPEAT_KATAKANA_RE.search(text) and not (is_right_edge or box_text):
        s += w('repeat_kata')
    # 連續相同小字假名懲罰：「ぃぃぃ」這類 AA 裝飾
    if _REPEAT_SMALL_HIRA_RE.search(text) and not is_right_edge:
        s += w('repeat_small_hira')
    # 連續相同平假名懲罰：「んんんんん」這類 AA 裝飾；行尾豁免（涵蓋「ふふふ」笑聲）
    if _REPEAT_HIRA_RE.search(text) and not is_right_edge:
        s += w('repeat_hira')
    # AA latin 前綴懲罰：「jニ二スミー」「j爻そ」「jI斗ぅ示」這類片段。真實日文
    # 不會以單個 latin 字母開始 CJK 詞，是強 AA 信號；給 -6 以壓過「has_run +3」「
    # 多重助詞 +2」等加成（如「rへへハ」count=2 へへ 取得 +2 bonus，但同助詞重複
    # 非真實對話信號）。base 中唯一命中此規則的「Anリュウシ ニヨッテ…」走
    # `_find_kata_sentence` 旁路、不經評分，故不受影響。
    if _AA_LATIN_PREFIX_RE.match(text):
        s += w('latin_prefix')
    # AA latin 尾綴懲罰：「行灯な心マi」這類片段
    if _AA_LATIN_SUFFIX_RE.search(text):
        s += w('latin_suffix')
    # AA 小字片假名前綴懲罰：「ィｆ芥ぅ」這類片段
    if _AA_SMALL_KATA_PREFIX_RE.match(text):
        s += w('small_kata_prefix')
    # AA 雜訊標點前綴懲罰：「-へ!.」「,..へ！-」「.込り!」這類片段
    if _AA_PUNCT_PREFIX_RE.match(text):
        s += w('punct_prefix')
    # 平假名夾真片假名懲罰：「とつこンっ」的「こンっ」這類片假名單字夾在平假名間。
    if _HIRA_KATA_HIRA_RE.search(text):
        s += w('hira_kata_hira')
    # 片假名夾真平假名懲罰（kata-hira-kata，如「モもト」）— 對稱的 AA 碎片特徵
    if _KATA_HIRA_KATA_RE.search(text):
        s += w('kata_hira_kata')
    # 無平假名候選（純片假名＋裝飾，無平假名）懲罰：「ニニー―――ニ」「ニニァ-」
    # 這類片段。真實日文 ≥4 char 內容幾乎都含平假名（即使片假名為主的詞也常接
    # 助詞 の/だ 等）；right_edge / box_bounded / spaced-out 等強信號可豁免（涵蓋
    # 「ハハハハッ」笑聲在行尾、「（クソ！」含全形 `！` 等情況）。門檻取 ≥4 以擋下
    # 「ニニァ-」這類 4 字純片假名＋小字＋標點碎片。
    # 文字區塊豁免：純漢字/片假名名詞（「常時効果：…」「『熟達狙撃指令』…」）
    # 在文章／狀態表行中是常態而非 AA 碎片信號。
    if (len(text) >= 4 and not any_hira and not strong_jp
            and block not in ('text', 'struct')):
        s += w('no_hira')
    # 區塊脈絡（見 `_classify_blocks`）：
    # - 文字區塊 +2：段落／狀態表／留言區的候選幾乎必為真文字，補償
    #   「無平假名 -3」對純漢字/片假名名詞（「常時効果：…」「アリス」）的誤殺。
    # - AA 區塊 -2：AA 圖深處「無平假名」的候選（「二二ニニニ」「小、」型碎片）
    #   額外扣分。含平假名的候選不罰 — AA 行右側常嵌真對話（「えぇ」「そして」
    #   「だから……」），它們未必符合右端/對話框判定，但幾乎都含平假名；
    #   而 AA 牆/框線碎片幾乎都無平假名。
    #   豁免：右端對話／名牌／成對術語括號／全形 ！？（喊叫，AA 借用的是半形
    #   !?）／骰子・選項格式（「【1D100:13】」無假名但是合法內容）。
    if block in ('text', 'struct') and not (
            len(set(text)) == 1 and len(text) >= 3 and not is_right_edge):
        s += w('block_text')
    elif block == 'aa' and not (any_hira or box_text
                                or is_right_edge or has_name_tag
                                or is_bracket_term or has_num_option
                                or any(ch in text for ch in '！？')):
        s += w('block_aa')
    # 特徵收集回呼（fit_weights.py 離線擬合用）— 在 janome 仲裁前回報
    if _FEATURE_HOOK is not None:
        _FEATURE_HOOK(text, fired)
    # janome 形態素解析仲裁（僅邊界帶，選用依賴，未安裝時無作用）：
    # - 救援：差 1 分及格的候選（0~1 分）若詞典判定為強日文（j>0）→ +2 救回
    #   （「ナザリック地下大墳墓」：無平假名 -3 後卡在 1 分，但全為已知詞）。
    #   僅限「完整空白段」候選（兩側緊鄰空白或行界）— 部分段救援會製造
    #   「ターン目」「攻撃力に+」這類切半碎片，也會放行「^笊うぅｘ＼」中段雜湊。
    # - 擊殺：2~6 分的候選若詞典判定為強雜訊（j<0）→ 硬否決壓到 1 分
    #   （「にんり」假名 run＋助詞 bonus 湊到 6 分，但全是單字元拼湊）。
    #   含全形 ！？ 的候選不殺 — 擬聲/俚語喊叫（「ぐぬぬ！」）常不在詞典。
    # 高分（≥7）與深負分不查詢 — 規則信號已足夠明確，也省 tokenize 成本。
    t = _SCORE_THRESHOLD
    if t - 2 <= s <= t - 1:
        is_whole_segment = ((start == 0 or line[start - 1] in ' 　')
                            and (end >= len(line) or line[end] in ' 　'))
        if is_whole_segment and _janome_signal(core) > 0:
            s += 2
    elif (t <= s <= t + 4 and len(core) >= 3 and block != 'struct'
          and not any(ch in text for ch in '！？…')):
        # 含刪節號「…」者不殺（「怖っ……」「え、えぇ――……」）：AA 不用這個字。
        # 長度 ≥3 才殺：「私だ」「君は」這類 2 字真句每個 token 都是單字元，
        # 與「にんり」型拼湊無法用詞典區分，交回既有規則。
        # 'struct'（框線引導的名牌／表格行）不殺：未知專名（「カルラ」
        # 「〕Rank4/ヒーターシールド」）max_known_len=0 必被 -2 誤殺。
        # 'text' 仍殺 — 'T' 涵蓋「左 AA＋右對話」混合行，AA 半邊的生僻
        # 漢字串（「奚从杙鈊、」）需要擊殺帶擋下。
        # 兩種情況不殺（詞典的已知盲點，且位置／字形證據已足夠）：
        # - 多段式右端對話區內的候選：同一區有其他段作伴（「もう！　急に何す」
        #   「おお、凄いじゃん　１個上だ」），而詞典會因「斷出來全是單字元詞」
        #   （急/に/何/す、１/個/上/だ）給出強雜訊判定。
        # - 含 ≥5 連續真平假名且相異 ≥4：擬態語開頭的口語句（「ぎゅってして
        #   あげるから」）會被整段當成一個未知詞；AA 圖湊不出這種 run。
        reg = _dialogue_region(line)
        in_multi_seg_region = (
            reg is not None and reg[2] and reg[0] <= start and end <= reg[1]
            and any(ch.isspace() for ch in line[reg[0]:reg[1]]))
        # 相異小字母音相連（「ぷぅぃぷぴく」的 ぅぃ）不是正常的書寫，不給豁免
        long_hira = any(len(set(m.group(0))) >= 4
                        and not _MIXED_SMALL_VOWELS_RE.search(m.group(0))
                        for m in _LONG_HIRA_RUN_RE.finditer(text))
        # 成對術語括號也不殺（「【２年後】」：２/年/後 全是單字元詞）
        # 對話框內也不殺（「|　蟀谷を　|」「＜ちゅっ＞」：罕用詞與狀聲詞不在詞典，
        # 而位置已是強證據）
        if (not in_multi_seg_region and not long_hira and not is_box_bounded
                and not is_bracket_term and _janome_signal(core) < 0):
            s = t - 1
    return s


def _find_spaced_out(line: str) -> list[tuple[str, int, int]]:
    """偵測「拉長念法」（CJK＋全形空白重複）並回傳「**保留空白**」的原始字串。

    例：「シ　ロ　ウ　殿　は　勇　者　で　す　な！」
        → 提取為「シ　ロ　ウ　殿　は　勇　者　で　す　な！」（含空白）

    為何保留空白：`apply_translation` 用 `original not in line` 做 substring 比對
    寫回譯文；若提取時把空白移除（如「シロウ殿は勇者ですな！」），會與原行
    （含空白）不匹配導致替換失敗，AI 翻譯也無從保留排版空格。
    判斷長度時仍以「去除空白後 ≥ 3 char」為準，避免太短的 candidate。

    Returns: [(raw_text_with_spaces, original_start, original_end), ...]
    """
    out: list[tuple[str, int, int]] = []
    for m in _SPACED_OUT_RE.finditer(line):
        raw = m.group(0)
        merged = raw.replace('　', '').replace(' ', '')
        # 排除「同一字重複」的拉長型（如「ソ　ソ　ソ　ソ」）— 屬 AA 裝飾，非真實
        # 拉長念法（「シ　ロ　ウ　殿」字元有變化）。以非標點字元的相異度判定。
        letters = [c for c in merged if c not in '！？。!?']
        if len(merged) >= 3 and len(set(letters)) >= 2:
            out.append((raw, m.start(), m.end()))
    return out


def _find_kata_sentence(line: str) -> list[tuple[str, int, int]]:
    """偵測「全形片假名整句」（角色全程以片假名講話）並回傳「**保留空白**」字串。

    例：「ホウシシュゾク　ハ　イシガ　ナイカギリ」、「ニンゲンノ　シタイ　ニナル。」
    判斷條件（見 `_KATA_SENTENCE_RE` 註解）：≥2 詞、全形片假名數 ≥5、相異片假名
    ≥3，藉「整句全形片假名 + 全形空白分詞」這個 AA 圖罕見特徵與裝飾區隔。
    保留內部空白的理由同 `_find_spaced_out`。

    兩個排除條件（誤抓「これは・・・　マフィンかな？」中段的「・・・　マフィン」）：
    - 中黑點 `・` 不計入片假名數 — 它落在片假名 Unicode 區段，但「・・・」是省略號
      變體而非片假名字。
    - 命中區間前後緊鄰平假名／漢字時不算 — 那只是一般混寫句子的中段切片，不是
      「整句片假名」；交回一般錨點流程（依全形空白切成前後兩句）。
    """
    out: list[tuple[str, int, int]] = []
    for m in _KATA_SENTENCE_RE.finditer(line):
        raw = m.group(0)
        if any(_KATA_SENTENCE_NEIGHBOR_RE.match(ch) for ch in (
                line[m.start() - 1:m.start()], line[m.end():m.end() + 1])):
            continue
        kata = [c for c in raw if 0x30A0 <= ord(c) <= 0x30FF and c != '・']
        if len(kata) >= 5 and len(set(kata)) >= 3:
            out.append((raw, m.start(), m.end()))
    return out


# AA 專用漢字：只被拿來當眼睛／頭髮／衣褶筆畫、正常台詞不會用的字。
# 64 篇約 1.7 萬筆提取實測：含這些字的提取項全是 AA 碎片（「'沁う》」「仡う沁,、」
# 「つてこ乂」），沒有任何正常台詞。刻意不收 芥／灯／斧／示／込／寸／升／汐
# 這些 AA 也常用、但正常日文同樣會出現的字。
_AA_ONLY_KANJI_RE = re.compile(r'[沁仡笊弋抒辷圦爻癶廴从乂彡杙]')
_LEAD_DOTS_RE = re.compile(r'[.．]{1,2}(?![.．])')
# 「有內容」的字元：實字、英數，以及會被翻譯保留的語氣標點（刪節號、驚嘆問號、破折號）
_CONTENT_RE = re.compile(r'[ぁ-ゖァ-ヺ一-鿿々0-9０-９A-Za-zＡ-Ｚａ-ｚ…・！？!?―]')


def _trim_candidate(text: str, s: int, e: int) -> 'tuple[str, int, int]':
    """剝除邊界擴展從 AA／排版吃進來的首尾字元，回傳 (text, s, e)。

    - 開頭的疊字記號 ゝゞ：疊字記號重複「前一個」假名，不可能出現在詞首
      （「ゝYこぅ」→「Yこぅ」，再由 AA latin 前綴懲罰擋下）。
    - 首尾落單的 `''`：半形雙撇號當引號用時必成對（「''気配''」）；落單的是 AA
      筆畫（「芯ぅ''」）。
    - 開頭 1~2 個半形／全形點點：對齊用的填充（「..ヴィーシャ大佐」
      「.【ヴィーシャ准将」「.ギガデイン！！」）。3 個以上是刪節號
      （「...そして」），保留。
    - 開頭落單的右括號（「】※被った場合」）：前一個括號組的尾巴。〔〕 除外 —
      狀態表的「〔盾　〕Rank4/…」以「〕」開頭是既定粒度。
    """
    while text and text[0] in 'ゝゞ】」』）)》〛':
        text = text[1:]
        s += 1
    if text.count("''") % 2 == 1 and "'''" not in text:
        if text.endswith("''"):
            text = text[:-2]
            e -= 2
        elif text.startswith("''"):
            text = text[2:]
            s += 2
    m = _LEAD_DOTS_RE.match(text)
    if m and m.end() < len(text):
        text = text[m.end():]
        s += m.end()
    # 開頭的框線橫線（文字區塊的擴展字元）：「───だってさ」「━前回より数カ月後━」
    # 的橫線是裝飾框；開頭有才連帶剝掉結尾對稱的那段。句尾拉長線（「お見事───」）
    # 只出現在結尾，不受影響。
    # 結尾是完整的成對術語括號、而括號前只有符號（「-)：【安価】」）：只留括號
    m = None
    for m in _BRACKET_TERM_RE.finditer(text):
        pass
    if (m is not None and m.end() == len(text) and m.start() > 0
            and not _CONTENT_RE.search(text[:m.start()])):
        s += m.start()
        text = text[m.start():]
    lead = len(text) - len(text.lstrip('─━'))
    if lead and lead < len(text):
        text = text[lead:]
        s += lead
        tail = len(text) - len(text.rstrip('─━'))
        if tail and tail < len(text):
            text = text[:-tail]
            e -= tail
    return text, s, e


def _aa_eye_glued(text: str, line: str, start: int) -> bool:
    """候選緊貼在半形片假名之後、實字 ≤4、且含小字母音（ぁぃぅぇぉ）：AA 眼睛
    （「ｨうてぅ」「ｨぅ示」）。64 篇原文中這種形狀 129 處，看到的全是 AA；
    台詞緊貼半形片假名的（「ﾗﾄﾃｯﾌﾟやで（小声）」）不含小字母音。
    """
    return (start > 0 and line[start - 1] in _HALFWIDTH_KANA_CHARS
            and len(_LETTER_RE.findall(text)) <= 4
            and bool(_SMALL_VOWEL_RE.search(text)))


def _aa_veto(text: str) -> 'str | None':
    """候選是否為「正常日文不會出現的形狀」；是則回傳原因（硬否決），否則 None。"""
    if _AA_WALL_RUN_RE.search(text):
        return '含 AA 牆（牆面用字同字連續 ≥3）'
    if _AA_EYE_MOTIF_RE.search(text):
        return '含 AA 眼睛筆畫「うぅ」（前接漢字／片假名或後接 ミ／x 等）'
    if _AA_HAND_RE.fullmatch(text):
        return 'AA 的手（と…つ）'
    if _AA_ONLY_KANJI_RE.search(text):
        return '含 AA 專用漢字（沁仡笊弋… 這類只當筆畫用的字）'
    # 結尾落單的半形撇號（「くしし'」「人し'」「込、ゞ'」）：台詞的撇號成對出現
    if (text.endswith("'") and text.count("'") == 1
            and len(_LETTER_RE.findall(text)) <= 5):
        return "短句結尾是落單的「'」（AA 筆畫）"
    # 「丶」落在漢字區段但是 AA 筆畫，不算實字
    letters = [c for c in _LETTER_RE.findall(text) if c != '丶']
    # 同一個漢字重複且沒有別的實字（「丁丁！」「人人」）：日文的疊字寫「々」
    if (len(letters) >= 2 and len(set(letters)) == 1
            and '一' <= letters[0] <= '鿿'):
        return '同一漢字重複（日文疊字用「々」）'
    if re.search(r'([一-鿿])\1\1', text):
        return '同一漢字連續 ≥3（「圭圭圭圭」）'
    # 沒有任何實字／英數／半形片假名，也不是沉默或驚訝的「・・・」「……」
    # 「？？？」「！！！！」：只剩括號標點（「）」」「<丶、」「：」「。」）
    if not letters and not re.search(
            r'[0-9０-９A-Za-zＡ-Ｚａ-ｚ①-⑳ｦ-ﾟ・…！？!?]', text):
        return '只有括號／標點，沒有內容'
    return None


def _allows_len2(text: str, line: str, start: int, end: int) -> bool:
    """長度 2 的候選是否特別放行（一般候選需 ≥ 3 char）。

    - `_SHORT_UTT_RE` 匹配（假名+句末標點，如「ま！」「あ？」）
    - `_HIRAGANA_RUN_RE` 匹配（純平假名 run，如「さぁ」「はい」）
    以下三項**必須位於行尾對話**（`_is_right_edge_dialogue`）— 短碎片只在
    「左圖右文」的右端才信賴，避免「二つ」「メヘ」在 AA 中段被誤抓：
    - `_KANJI_HIRA_RE` 匹配（如行尾的「奪う」「私だ」「怖い」）
    - `_KANJI_END_PUNCT_RE` 匹配（如行尾的「何？」「諸君！」）
    - 詞典判定為強日文（`_janome_signal` > 0，含口語詞補充表；如行尾的
      「ヤダ」「了解」「ダメ」）
    """
    if _SHORT_UTT_RE.fullmatch(text) or _HIRAGANA_RUN_RE.fullmatch(text):
        return True
    # 框線開頭的表格列裡的 2 字假名名稱（「┃　ネギ」）
    if (line.lstrip(' 　')[:1] in _BOX_LEAD_CHARS
            and _KANA2_SEG_RE.match(line, start) and end - start == 2
            and text[0] != text[1]):
        return True
    # 整行就只有這 2 個字的「漢字＋平假名」（「餌か」）也放行
    if (_KANJI_HIRA_RE.fullmatch(text)
            and _in_dialogue_region(line, start, end, require_gap=False)):
        return True
    if not _is_right_edge_dialogue(line, start, end):
        return False
    # 單一漢字＋讀點（「小、」）不放行 — 讀點不是句末，AA 右緣常見這種碎片
    return bool(_KANJI_HIRA_RE.fullmatch(text)
                or (_KANJI_END_PUNCT_RE.fullmatch(text)
                    and not text.endswith('、'))
                or _janome_signal(text) > 0)


def _is_strong_short_candidate(text: str) -> bool:
    """短候選（≤ 3 char）是否具備「強日文信號」可獨立成立。

    具備以下任一即可獨立保留：
    - 含**全形** `！？` **且長度 ≥ 3**（如「え！？」「だっ！？」）。長度 2 含
      `！？` 的情況（如「ま！」）信號不足，需要靠同行伴隨候選或行尾位置才保留。
      **半形 `!?` 不算** — AA 圖中半形驚嘆/問號常被借作裝飾。
    - 命中 `_OKURIGANA_RE`（漢字+平假名+漢字）
    - 含 ≥2 種不同助詞（不計重複出現）
    - 命中 `_NUMBER_OPTION_RE`（數字選項格式）
    """
    if any(c in text for c in '！？') and len(text) >= 3:
        return True
    if _OKURIGANA_RE.search(text):
        return True
    # 計算「不同種」助詞數量（不重複）：避免「へへ」這類同字假名重複
    # 因 `へ` 是助詞被 count=2 觸發，把 AA 裝飾誤判為強短信號。
    # 並排除「整段都是助詞」（無實詞，如「にへ」）— 多助詞信號需附著實詞才成立。
    if not _is_all_particles(text) and len({c for c in text if c in _PARTICLES}) >= 2:
        return True
    if _NUMBER_OPTION_RE.search(text):
        return True
    # 純平假名 run（整段為 ≥3 個真平假名，如「まだだ」「そうだ」）— AA 圖極少
    # 湊出 3 個連續真平假名，視為可獨立成立的強短信號（同字重複如「んんん」
    # 雖也命中，但會被分數階段的 `_REPEAT_HIRA_RE` -3 罰分擋下）。
    if len(text) >= 3 and _HIRAGANA_RUN_RE.fullmatch(text):
        return True
    return False


# 行尾標誌：對話框收尾符號、破折號（含框線字 `─━`，常被當句尾拉長線用，如
# 「急に何す──」），以及句尾裝飾符號（「今度は私❤」）。不視為內容。
_RIGHT_EDGE_CLOSERS = set('＞」』）〕]>―‐—–─━❤♥♡♪♫')
# 「實字」：真平假名／真片假名（不含 ・ー 等符號）／漢字。
_LETTER_RE = re.compile(r'[ぁ-ゖァ-ヺ一-鿿々]')
_KANA_LETTER_RE = re.compile(r'[ぁ-ゖァ-ヺ]')
# AA 牆：牆面／框線用字同字連續 ≥3（「イニニニ」「寸ニニニニ」「三三三」
# 「爻爻爻」）。正常日文不存在這種組合 — 笑聲（ハハハ／ふふふ）與拉長音
# （あああ／ぉぉぉ）用的是別的字。含此組合的候選整個否決，不看分數、
# 不受行尾／文字區塊豁免（47 篇實測：含此組合的 28 筆提取全是 AA 碎片）。
_AA_WALL_RUN_RE = re.compile(r'([ニ二三ミ彡爻从乂工ﾆﾐソノ])\1\1')
_SMALL_VOWEL_RE = re.compile(r'[ぁぃぅぇぉ]')
_MIXED_SMALL_VOWELS_RE = re.compile(r'([ぁぃぅぇぉ])(?!\1)[ぁぃぅぇぉ]')
# AA 眼睛／睫毛的「うぅ」筆畫：前接漢字／片假名／⌒／橫線（「灯示うぅ」「芥うぅx」
# 「⌒うぅミ」「ニニ-うぅ」），或後接 ミ／彡／x／㍉；以及鏡像的「ぅう」（「ｨぅう笊」
# 「xぅう笊」）。真實台詞的「うぅ」前面是平假名或句首（「ううぅ・・・」「ちゃうぅっ」
# 「うぅ、もういやー」）。57 篇原文實測：符合此形狀的 46 處全是 AA。
_AA_EYE_MOTIF_RE = re.compile(
    r'[一-鿿々ァ-ヺｦ-ﾟ⌒\-‐]うぅ|うぅ[ミﾐ彡xｘ㍉]|ぅう[一-鿿々]|[xｘ]ぅう')
# やる夫系 AA 的手（「と＿＿つ」「とエェェエエつ」）：と…つ 包住一段不含平假名／漢字
# 的字串。正常日文不會這樣開頭結尾。
_AA_HAND_RE = re.compile(r'[と⊂][^ぁ-ゖ一-鿿々]+[つ⊃]')
# 只由 1~2 個英文字母（可帶標點）構成的段：AA 右緣的筆畫字母
_LONE_LATIN_SEG_RE = re.compile(
    r'[、,，.．\-]*[A-Za-zＡ-Ｚａ-ｚ]{1,2}[、,，.．\-]*')


@lru_cache(maxsize=4096)
def _dialogue_region(line: str) -> 'tuple[int, int, bool] | None':
    """行的「右端對話區」[start, end)＋是否有寬間隔；不成立回傳 None。

    典型 AA 排版是「左側 AA 圖、寬空白、右側對話」，而右側對話常是以 1~2 個
    空白分開的數段（「やだ　見てたい」「対応完了　帰還するぞ」）。舊的行尾判定
    只認「候選本身在行尾且左側緊鄰 ≥3 空白」— 兩段式對話的前段不在行尾、
    後段左側只有 1 個空白，兩段都不成立。此函式改以**區域**為單位：

    - 由行尾往左，找到最近的寬間隔（≥3 個連續空白字元，`str.isspace()`）；
      間隔右側到行尾即對話區。找不到寬間隔 → 整行（去頭尾空白）為對話區，
      `has_gap=False`（只代表「整行是乾淨文字」，沒有 AA 隔開的位置證據）。
    - 區首若是單一豎線邊框＋空白（「|　　嫌よ」— 只有左框的對話框），剝掉邊框。
    - 區內所有非空白字元必須是合法內文字元（`_is_valid_char`）或行尾標誌，
      且至少含 1 個實字。含任何 AA 噪聲字元（半形片假名、符號）即不成立 —
      寧可不成立退回既有規則，也不把 AA 右緣誤認成對話。
    - 區內不可有「只由 1~2 個英文字母構成」的段 — AA 右緣常以單一字母當筆畫
      （「Ｕ につ」「l.　‐ニニニ‐」「,ニニニ,　i」），對話不會這樣寫。
    """
    end = len(line.rstrip())
    if end == 0:
        return None
    start = None
    run = 0
    for i in range(end - 1, -1, -1):
        if line[i].isspace():
            run += 1
            if run >= 3:
                start = i + run
                break
        else:
            run = 0
    has_gap = start is not None
    if start is None:
        start = len(line) - len(line.lstrip())
    if start < end and line[start] in '＜<':
        # 「＜ナザリック地下大墳墓　第十階層『玉座』＞」：開頭的對話框記號不算內容
        start += 1
        while start < end and line[start].isspace():
            start += 1
    elif (has_gap and line[start] in _PIPE_MARKERS and start + 1 < end
          and line[start + 1].isspace()):
        start += 1
        while start < end and line[start].isspace():
            start += 1
    # 成對的半形括號（「…ステータスは21(+2)だろう。」）視為內文；落單的是 AA 筆畫
    body = line[start:end]
    parens_ok = (body.count('(') == body.count(')')
                 and body.find('(') <= body.find(')'))
    for ch in body:
        if not (ch.isspace() or _is_valid_char(ch)
                or ch in _RIGHT_EDGE_CLOSERS
                or (parens_ok and ch in '()')):
            return None
    segs = line[start:end].split()
    if any(_LONE_LATIN_SEG_RE.fullmatch(seg) for seg in segs):
        return None
    if not _LETTER_RE.search(line[start:end]):
        return None
    return start, end, has_gap


# 點線泡泡框的一列（「　　: :追撃して　 : : .　　／」）：左右邊框都是「: :」，左框前面
# 是行首或 ≥2 個空白、右框後面是空白或行尾。框內不含半形冒號。
_DOT_BOX_RE = re.compile(
    r'(?:^|(?<=\s\s)):\s:(?!:)([^:]+):\s:(?=\s|$)')


# 框內首尾的填充點點（「: :. 　（海軍を…）　: :」）：與內容隔著空白的 1~2 個點
_DOT_BOX_LEAD_PAD_RE = re.compile(r'\s*(?:[.．]{1,2}\s+)?')
_DOT_BOX_TAIL_PAD_RE = re.compile(r'(?:\s+[.．]{1,2})?\s*$')


@lru_cache(maxsize=4096)
def _dot_boxes(line: str) -> tuple:
    """行內每個點線泡泡框的內容區間（去頭尾空白與填充點點）。

    「: :」本身在 AA 圖裡到處都是，靠內容把關：非空白字元必須全是合法內文字元或
    半形片假名、且至少有 1 個假名。原文中符合框形而內容是 AA 的，不是含 `/|_{` 這類
    筆畫就是沒有假名。
    """
    out = []
    for m in _DOT_BOX_RE.finditer(line):
        inner = m.group(1)
        lead = _DOT_BOX_LEAD_PAD_RE.match(inner).end()
        text = inner[lead:_DOT_BOX_TAIL_PAD_RE.search(inner, lead).start()]
        if (_KANA_LETTER_RE.search(text)
                and all(c.isspace() or _is_valid_char(c)
                        or c in _HALFWIDTH_KANA_CHARS for c in text)):
            s = m.start(1) + lead
            out.append((s, s + len(text)))
    return tuple(out)


def _dot_box_at(line: str, start: int, end: int) -> 'tuple[int, int] | None':
    """候選 [start, end) 所在的點線泡泡框內容區間；不在框內回傳 None。"""
    for s, e in _dot_boxes(line):
        if s <= start and end <= e:
            return s, e
    return None


# symbol_regex 未收錄、但確定是 AA 筆畫的字元（`_embedded_in_aa` 用）
_AA_STROKE_CHARS = set('`´^{}=_/\\~¨\'"-‐')


def _embedded_in_aa(line: str, start: int, end: int,
                    symbol_regex: re.Pattern) -> bool:
    """候選 [start, end) 是否左右**都**緊貼 AA 筆畫（中間沒有空白）。

    AA 筆畫＝AA 噪聲（半形片假名／AA 標點／symbol_regex 命中）或
    `_AA_STROKE_CHARS`；對話框記號不算。刻意採正面表列 — 台詞常被 ♥♪×＝
    這類符號夾住（「♥あっ♥」「×２だよ、閣下❤」），那不是 AA。
    緊貼點線泡泡框的邊框（「: :言うの！？: :」）也不算。
    """
    if _dot_box_at(line, start, end) is not None:
        return False

    def aa(ch: str) -> bool:
        return (ch not in _DIALOGUE_LEFT_MARKERS
                and ch not in _DIALOGUE_RIGHT_MARKERS
                and (ch in _HALFWIDTH_KANA_CHARS or ch in _AA_PUNCT_CHARS
                     or ch in _AA_STROKE_CHARS
                     or bool(symbol_regex.match(ch))))
    return (start > 0 and aa(line[start - 1])
            and end < len(line) and aa(line[end]))


def _in_clean_cluster(line: str, start: int, end: int) -> bool:
    """候選 [start, end) 所在的「空白團」是否全是合法內文字元。

    空白團＝向兩側延伸、直到遇到 ≥3 個連續空白字元（或行界）為止的區間 —
    與 `_dialogue_region` 的寬間隔同一標準。團內非空白字元全為合法內文字元
    （`_is_valid_char`）或行尾標誌才算乾淨，代表這是一段文字而非 AA 圖的一部分。
    """
    cs, run = start, 0
    while cs > 0:
        if line[cs - 1].isspace():
            run += 1
            if run >= 3:
                cs += run - 1
                break
        else:
            run = 0
        cs -= 1
    ce, run = end, 0
    while ce < len(line):
        if line[ce].isspace():
            run += 1
            if run >= 3:
                ce -= run - 1
                break
        else:
            run = 0
        ce += 1
    return all(ch.isspace() or _is_valid_char(ch) or ch in _RIGHT_EDGE_CLOSERS
               for ch in line[cs:ce])


def _in_dialogue_region(line: str, start: int, end: int,
                        require_gap: bool = True) -> bool:
    """候選 [start, end) 是否落在 `_dialogue_region` 內。

    候選的實字若是同一個字重複（「ニニニニ」— AA 牆與笑聲無法區分）不算：
    這類候選只認 `_is_right_edge_dialogue` 的嚴格行尾判定。
    """
    reg = _dialogue_region(line)
    if reg is None or (require_gap and not reg[2]):
        return False
    if not (reg[0] <= start and end <= reg[1]):
        return False
    letters = _LETTER_RE.findall(line[start:end])
    return not (len(letters) >= 2 and len(set(letters)) == 1)


def _is_dialogue_box_bounded(line: str, start: int, end: int) -> bool:
    """候選位於對話框 ｜…| / ＜…│ / │…＞ 等內部 → 強烈日文對話信號。

    判定：跳過候選兩側空白後，緊鄰的非空白字元是對話框邊框字元
    （左側 `＜<│|｜`，右側 `＞>│|｜`）。命中時：
    - 列入 `strong_jp`（免疫局部 AA 密度懲罰）
    - 額外 +2 分
    用途：捕捉「│一旦止め―――│」「＜起きた.│」「｜（…………あ、ダメだ）|」
    這類對話框內的合法日文 — 候選因鄰近 `│|｜` 邊框會被 `_local_aa_density`
    判定為高 AA 密度而誤殺，此機制把這種「自帶 AA 邊界」情境視為強信號。
    點線泡泡框（`_dot_boxes`）同樣算對話框。
    """
    if _dot_box_at(line, start, end) is not None:
        return True
    # 重框線表格列（「┃　ヘラクレス　　ﾓﾝｽﾀｰ　┃」）：候選左右各有一條重框線即算
    # 框內 — AA 筆畫不用 ┃║，同一列有多欄時候選不會緊鄰邊框。
    if (any(c in '┃║' for c in line[:start])
            and any(c in '┃║' for c in line[end:])):
        return True
    # 空白判定用 `str.isspace()`：框內常混用窄空白（U+2005／U+2009 等）微調寬度；
    # 半形點點是框內的對齊填充（「|　..ヴィーシャ大佐　.....|」），一併跳過。
    i = start - 1
    while i >= 0 and (line[i].isspace() or line[i] in '.．'):
        i -= 1
    if not (i >= 0 and line[i] in _DIALOGUE_LEFT_MARKERS):
        return False
    # 同字雙豎線 `||`／`｜｜`（AA 裝飾）不算乾淨的對話框邊框：邊框外側若是「相同」
    # 豎線字則排除（例「||しし||」的 `||`）。但「不同豎線字相鄰」（如 AA 牆 `|` 緊鄰
    # box 邊框 `┃`，即「|┃その時┃」）仍算合法邊框，不排除。
    if line[i] in _PIPE_MARKERS and i - 1 >= 0 and line[i - 1] == line[i]:
        return False
    # 豎線外側緊貼半形片假名（「,ｲ|　　寸ん.　|」的 `ｲ|`）：那條豎線是 AA 筆畫的
    # 一部分，不是對話框邊框。
    if (line[i] in _PIPE_MARKERS and i - 1 >= 0
            and line[i - 1] in _HALFWIDTH_KANA_CHARS):
        return False
    j = end
    while j < len(line) and (line[j].isspace() or line[j] in '.．'):
        j += 1
    if not (j < len(line) and line[j] in _DIALOGUE_RIGHT_MARKERS):
        return False
    if line[j] in _PIPE_MARKERS and j + 1 < len(line) and line[j + 1] == line[j]:
        return False
    if (line[j] in _PIPE_MARKERS and j + 1 < len(line)
            and line[j + 1] in _HALFWIDTH_KANA_CHARS):
        return False
    return True


def _is_right_edge_dialogue(line: str, start: int, end: int) -> bool:
    """候選位於行尾 + 左側有寬空白間隔 → 強烈日文對話信號。

    使用者領域知識：典型 AA 排版是「左側 AA 圖、右側對話」，當候選位於
    一行的右端且左側有 ≥ 3 個連續空白與 AA 圖區隔，幾乎肯定是對話文字。
    這是比 `_local_aa_density` 更強的位置信號 — 8 字元視窗的局部密度
    無法捕捉「AA 圖在 10+ 字元外但整行 AA 比例高」這類情境。

    判定條件：
    - 右側：候選 end 之後到行尾僅含空白與「行尾標誌」（如 `＞」』）` 等
      對話框收尾符號，不視為內容）
    - 左側：候選 start 之前 ≥ 3 個連續空白（與 AA 圖隔開）。空白判定用
      `str.isspace()`，涵蓋半形 ` `、全形 `　`，以及 AA 作者偶爾插入的窄空白
      （如 thin space ` `、nbsp ` `）— 否則這類字元會中斷空白 run
      使右端對話被誤判為非右端（例「…{,　　　　　　 あ、みっけ」漏抓）。
    """
    # 以上為「候選自身」的嚴格判定；不成立時再看候選是否落在有寬間隔的
    # 「右端對話區」（`_dialogue_region`）內 — 涵蓋以 1~2 個空白分段的多段對話。
    rest = line[end:].rstrip()
    while rest and rest[-1] in _RIGHT_EDGE_CLOSERS:
        rest = rest[:-1].rstrip()
    if rest == '':
        space_count = 0
        i = start - 1
        while i >= 0 and line[i].isspace():
            space_count += 1
            i -= 1
        if space_count >= 3:
            return True
    if _in_dialogue_region(line, start, end):
        return True
    # 整行都是乾淨文字（沒有寬間隔、左側也沒有 AA）且候選有 ≥3 個相異實字：
    # 該行就是一句話（「あたれぇぇぇぇぇぇぇぇ」「ビンゴォ・・・」），等同行尾對話。
    return (_in_dialogue_region(line, start, end, require_gap=False)
            and len(set(_LETTER_RE.findall(line[start:end]))) >= 3)


def _in_bracket_region(line: str, start: int, end: int) -> bool:
    """候選 [start, end) 是否落在某對括號（【「『（( 等）之內。

    判定：`line[:start]` 中最後一個「尚未閉合」的開括號存在，且其對應閉括號
    出現在 `line[end:]`。用於 `_SHORT_KATA_UTT_RE` 短純片假名喊叫的括號閘。
    """
    pending = None
    for ch in line[:start]:
        if ch in _OPEN_BRACKETS:
            pending = ch
        elif ch in _CLOSE_BRACKETS:
            pending = None
    if pending is None:
        return False
    return _BRACKET_PAIRS.get(pending, '') in line[end:]


_LEAD_HW_RUN_RE = re.compile(r'[ｦ-ﾟ]{2,}$')
_HIRA_OR_KANJI_RE = re.compile(r'[ぁ-ゖ一-鿿々]')


def _box_marker_at(line: str, i: int, step: int, markers: set) -> bool:
    """從 i 往 step 方向跳過空白與半形點點後，下一個字元是否為對話框記號。"""
    while 0 <= i < len(line) and (line[i].isspace() or line[i] in '.．'):
        i += step
    return 0 <= i < len(line) and line[i] in markers


def _extend_to_neighbors(line: str, s: int, e: int,
                         symbol_regex: re.Pattern) -> 'tuple[int, int, list[str]]':
    """已通過篩選的候選，把它旁邊「本身不成立、但跟它是同一句」的段併進來。

    單獨看都太短或分數不夠，靠候選本身作保：
    - **句首半形片假名名字**（「　ﾋﾟｸ師妹もいなくなってしまったお・・・」）：
      候選左邊緊貼 ≥2 個半形片假名、該段左邊是空白或行首，且候選 ≥5 字、含平假名
      — 與句尾的「ｹﾞﾌﾝｹﾞﾌﾝ」（`_expand_boundary`）對稱。AA 裡緊貼文字的半形段
      （「ﾏﾆﾆし_」「ﾋｭﾉっ|」）後面接不出 ≥5 字的平假名句子。
    - **對話框內的其他段**（「│オニの　ぶっ潰し！！　│」的「オニの」）：隔 1~2 個
      空白、全是合法內文字元、含實字，且併入後整段左右緊貼對話框記號。
    - **右端對話區開頭的單字段**（「唐　トモカズですよ」「私　実際の…」「母 美森と…」）：
      對話區（有寬間隔）的第一段只有 1 個平假名或漢字、與候選隔 1~2 個空白。AA 右緣
      的單字筆畫（「ノ　ノ」「つ　.＞」）後面接不出通過篩選的候選；單一片假名不收
      （「ハ　　『回復量…』」的 ハ 是 AA 筆畫），AA 用字也排除。

    - **點線泡泡框**（「: :ﾋﾟｸ師妹が : : .」）：框內沒有寬間隔時整段併入。

    回傳 (s, e, 併入原因清單)。
    """
    why: list[str] = []
    box = _dot_box_at(line, s, e)
    if box is not None:
        # 框內已確認全是台詞；中間有寬間隔（≥3 空白）的才維持分開
        if box != (s, e) and not re.search(r'\s{3,}', line[box[0]:box[1]]):
            return box[0], box[1], ['點線泡泡框內整段']
        return s, e, why
    m = _LEAD_HW_RUN_RE.search(line, 0, s)
    if (m and (m.start() == 0 or line[m.start() - 1].isspace())
            and len(set(m.group(0))) >= 2
            and e - s >= 5
            and any(0x3041 <= ord(c) <= 0x3096 for c in line[s:e])):
        s = m.start()
        why.append('句首半形片假名')

    def seg_ok(seg: str) -> bool:
        return (bool(seg) and all(_is_valid_char(c) for c in seg)
                and bool(_LETTER_RE.search(seg))
                and not all(symbol_regex.match(c) for c in seg))

    changed = True
    while changed:
        changed = False
        # 左
        i = s
        while i > 0 and line[i - 1].isspace() and s - i < 3:
            i -= 1
        j = i
        while j > 0 and _is_valid_char(line[j - 1]):
            j -= 1
        while j < i and line[j] in '.．':
            # 段首的半形點點是框內對齊填充（「│　 .……しかし」）
            j += 1
        if (1 <= s - i <= 2 and seg_ok(line[j:i])
                and _box_marker_at(line, j - 1, -1, _DIALOGUE_LEFT_MARKERS)
                and _box_marker_at(line, e, 1, _DIALOGUE_RIGHT_MARKERS)
                and _is_dialogue_box_bounded(line, j, e)):
            s = j
            changed = True
            why.append('對話框內前段')
            continue
        # 右
        i = e
        while i < len(line) and line[i].isspace() and i - e < 3:
            i += 1
        j = i
        while j < len(line) and _is_valid_char(line[j]):
            j += 1
        if (1 <= i - e <= 2 and seg_ok(line[i:j])
                and _box_marker_at(line, s - 1, -1, _DIALOGUE_LEFT_MARKERS)
                and _box_marker_at(line, j, 1, _DIALOGUE_RIGHT_MARKERS)
                and _is_dialogue_box_bounded(line, s, j)):
            e = j
            changed = True
            why.append('對話框內後段')

    reg = _dialogue_region(line)
    if reg is not None and reg[2] and reg[0] < s:
        head = line[reg[0]]
        gap = line[reg[0] + 1:s]
        if (_HIRA_OR_KANJI_RE.match(head) and 1 <= len(gap) <= 2
                and gap.isspace() and not symbol_regex.match(head)
                and not _AA_ONLY_KANJI_RE.match(head)
                and head not in _AA_PUNCT_CHARS):
            s = reg[0]
            why.append('對話區開頭單字')
    return s, e, why


def _extract_experimental_line(
    line: str,
    invalid_regex: re.Pattern,
    symbol_regex: re.Pattern,
    block: str = 'neutral',
    rejected_sink: list | None = None,
    extend_sink: list | None = None,
) -> list[tuple[str, int, int]]:
    """對單行執行錨點掃描 → 邊界擴展 → 分數過濾。

    `block`：本行所屬區塊（'text'/'struct'/'aa'/'neutral'，見 `_classify_blocks`）。
    預設 'neutral' — 單行呼叫（failcase 驗證）無區塊脈絡，行為與舊版一致。
    `rejected_sink`：非 None 時，把「有錨點、通過 min_len／invalid_regex，
    但被**分數**或**孤立過濾**剔除」的候選文字 append 進去（方案 H 文件級
    名牌辭典的落選候選收集用）。預設 None，行為與未收集時完全一致。
    `extend_sink`：非 None 時，把 `_extend_to_neighbors` 併入相鄰段的紀錄
    (原文字, 併入後文字, 原因清單) append 進去（`analyze_extraction` 報告用）。

    Returns: [(text, start, end), ...] 已通過分數過濾，但尚未經過後處理。
    """
    out: list[tuple[str, int, int]] = []

    # 先處理「拉長念法」與「全形片假名整句」：直接回傳保留空白字串，不走邊界擴展與分數過濾
    covered_ranges: list[tuple[int, int]] = []
    spaced = _find_spaced_out(line)
    for text, s, e in spaced:
        covered_ranges.append((s, e))
        if invalid_regex.match(text):
            continue
        out.append((text, s, e))
    for text, s, e in _find_kata_sentence(line):
        if any(ss <= s and e <= ee for ss, ee in covered_ranges):
            continue
        covered_ranges.append((s, e))
        if invalid_regex.match(text):
            continue
        out.append((text, s, e))

    anchors = _find_anchors(line, in_text_block=block in ('text', 'struct'))
    if not anchors:
        return out
    expanded = [_expand_boundary(line, s, e, block) for s, e in anchors]
    expanded = _merge_overlapping(expanded)

    for s, e in expanded:
        # 跳過已被「拉長念法／全形片假名整句」覆蓋的區間
        if any(ss <= s and e <= ee for ss, ee in covered_ranges):
            continue
        text = line[s:e].strip()
        # 邊界擴展可能把結尾的「孤立 AA 筆畫片假名」（ノ/ミ/ヽ 等命中 symbol_regex
        # 者）一起吃進來（如「弋でりノ」的 ノ）；剝除之讓候選回到真實邊界（剝除後
        # 若縮短到 ≤3 char，會被後續短候選孤立過濾擋下）。前一字仍是片假名時不剝
        # （屬片假名詞的一部分，如「メモ」）。
        while (len(text) >= 2
               and 0x30A0 <= ord(text[-1]) <= 0x30FF
               and symbol_regex.match(text[-1])
               and not (0x30A0 <= ord(text[-2]) <= 0x30FF)):
            text = text[:-1]
            e -= 1
        text, s, e = _trim_candidate(text, s, e)
        # 一般候選需 ≥ 3 char；長度 2 的特殊放行見 `_allows_len2`。
        # 注意：通過 min_len 不等於最終保留，後續的 score 過濾與孤立過濾還會
        # 進一步把可疑短候選擋下。
        min_len = 2 if _allows_len2(text, line, s, e) else 3
        if len(text) < min_len:
            continue
        # AA 形狀硬否決（不進落選收集 — 名牌救援不該把它們救回來）
        if _aa_veto(text) is not None or _aa_eye_glued(text, line, s):
            continue
        if invalid_regex.match(text):
            continue
        if _score_candidate(text, line, s, e, symbol_regex,
                            block) < _SCORE_THRESHOLD:
            if rejected_sink is not None:
                rejected_sink.append(text)
            continue
        # 短純片假名喊叫閘：恰好「2 片假名 + 標點」的最短型（如「クソ！」）
        # 僅在括號區間內保留 — 括號外的同型碎片多為 AA 圖裝飾。
        if _SHORT_KATA_UTT_RE.match(text) and not _in_bracket_region(line, s, e):
            continue
        out.append((text, s, e))
    out.sort(key=lambda x: x[1])

    # 短候選孤立過濾：≤ 3 char 的候選若無「強短信號」（含 ！？／送り仮名／2+助詞／
    # 數字選項），必須同行有 ≥ 5 char 的伴隨候選才保留。AA 圖中常見孤立的「へ、」
    # 「して」「んん」「ーへ、」等短碎片，靠局部 AA 密度檢查無法區分（碎片周圍是
    # 空白而非 AA 噪聲）；改以「同行是否有實質日文對話」作為信賴指標。
    # 例：「さぁ 燃料をくべましょう」中的「さぁ」(len 2) 因有 9-char 伴隨而保留；
    #     「／／／ ｨへ、ヾ　 ｀＞、」中的「へ、」因孤立而剔除。
    # 文字區塊內不套用孤立過濾：段落／狀態表行的短候選（「アリス」「くさ」）
    # 本就可獨立成立，「同行長伴隨」的信賴指標只在 AA 混雜脈絡下才需要。
    # 整行都是乾淨文字（無寬間隔的對話區）的短候選，若詞典判定為強日文（整行
    # 只有一句「困るな」「翌朝」）或帶句末標點（旁白「朝。」「はい。」）同樣保留
    # — 該行沒有任何 AA 噪聲字元，「AA 混雜脈絡」的前提不成立。需要這層佐證：
    # 整行只有「して」「へへ」「ーへ、」的仍是 AA 碎片行。
    # 伴隨候選原則上要在**同一側**：行有右端對話區（有寬間隔）時，間隔左側
    # （AA 圖）與右側（對話）各自算 — 右側的長台詞不能替左側 AA 裡的「ぅて」
    # 「たぅ」「へへ」「しし」作保。例外：候選所在的「空白團」（以 ≥3 空白為界）
    # 全是合法內文字元時，它是夾在行中的另一段台詞（「１ほど　へたくそ」），
    # 仍可由另一側的長台詞作保。沒有對話區的行全行同一側，行為與舊版相同。
    reg = _dialogue_region(line)
    split_at = reg[0] if reg is not None and reg[2] else None

    def side(pos: int) -> bool:
        return split_at is not None and pos >= split_at

    # 「長度 ≥4 即保留」的例外：去掉首尾半形點點後不足 4 字、且本體被詞典判定
    # 為強雜訊者（「にう......」— 長度是裝飾點點撐出來的）仍視為短候選。
    # 「...そして」（本體是已知詞）與「……ふふ.」（全形刪節號不算裝飾）不受影響。
    # 另外，實字 ≤4 且左右都緊貼 AA 筆畫的候選（`_embedded_in_aa`，如
    # 「ﾆくつく`」的「くつく」）是嵌在圖裡的筆畫，不論其他條件一律剔除。
    def long_enough(t: str) -> bool:
        core = t.strip('.．')
        return len(t) >= 4 and not (len(core) < 4
                                    and _janome_signal(core) < 0)

    companion_sides = {side(s) for t, s, _ in out
                       if len(t) >= 5 and long_enough(t)}
    if block not in ('text', 'struct'):
        kept = []
        for t, s, e in out:
            if (len(_LETTER_RE.findall(t)) <= 4
                    and _embedded_in_aa(line, s, e, symbol_regex)):
                if rejected_sink is not None:
                    rejected_sink.append(t)
                continue
            if (side(s) in companion_sides
                    or (companion_sides and _in_clean_cluster(line, s, e))
                    or long_enough(t)
                    or _is_strong_short_candidate(t)
                    or _is_right_edge_dialogue(line, s, e)
                    or (_in_dialogue_region(line, s, e, require_gap=False)
                        and (_janome_signal(t) > 0
                             or any(ch in t for ch in '。！？…')))
                    or _is_dialogue_box_bounded(line, s, e)):
                kept.append((t, s, e))
            elif rejected_sink is not None:
                rejected_sink.append(t)
        out = kept
    # 把旁邊不成立、但屬於同一句的段併進來（見 `_extend_to_neighbors`）；
    # 被併入範圍涵蓋的其他項移除（框內兩段互相併入時範圍相同，只留一項）
    if out:
        grown = []
        for t, s, e in out:
            ns, ne, why = _extend_to_neighbors(line, s, e, symbol_regex)
            grown.append((line[ns:ne] if why else t, ns, ne))
            if why and extend_sink is not None:
                extend_sink.append((t, line[ns:ne], why))
        out = []
        for k, x in enumerate(grown):
            if any((y[1] <= x[1] and x[2] <= y[2])
                   and ((y[1], y[2]) != (x[1], x[2]) or m < k)
                   for m, y in enumerate(grown) if m != k):
                continue
            out.append(x)
    return out


# 方案 H：文件級名牌辭典的救援候選字元集 — 純假名／漢字（含 々），
# 不含任何標點、半形片假名、拉丁與疊字標記（ゝゞヽヾ 另行排除）。
# AA 裝飾串（「ﾆﾆﾆ/」「<丶、」）全數擋在字元集外。
_RESCUE_TEXT_RE = re.compile(r'[ぁ-ゖ゠-ヿ一-鿿々]{3,}')


def _collect_document_rescues(
    lines: list[str],
    blocks: list[str],
    invalid_regex: re.Pattern,
    symbol_regex: re.Pattern,
) -> dict[str, list[int]]:
    """方案 H：文件級名牌辭典（`extract_text` 與 `analyze_extraction` 共用）。

    第一遍對全文跑候選管線，收集「倖存文字」與「落選候選」；
    落選字串同時滿足下列全部條件者入選救援辭典：
    1. 純假名漢字、長度 ≥3、相異字元 ≥2、無疊字標記（`_RESCUE_TEXT_RE`）；
    2. 於 **≥2 個不同行**落選 — AA 圖旁名牌（「バラン」×26、「カルラ」）
       逐字重複出現，AA 裝飾極少以「純假名漢字＋多行逐字相同」重複；
    3. 該字串是某個**已提取文字**的子字串 — 名字出現在正文對話／狀態表中，
       佐證其為真實內容（人類判讀名牌的文件級訊號）。

    Returns: {text: [line_num, ...]}（僅含入選字串的落選行號，升冪）。
    呼叫端限制：僅在 `len(lines) >= 5` 時呼叫（單行相容防線與區塊分類一致）。
    """
    survivor_texts: set[str] = set()
    rejected: dict[str, set[int]] = {}
    for line_num, line in enumerate(lines, 1):
        if _POSTER_LINE_RE.search(line):
            continue
        proc_line = _DICE_NOTATION_RE.sub(r'\1：\2', line)
        sink: list[str] = []
        for t, _s, _e in _extract_experimental_line(
                proc_line, invalid_regex, symbol_regex,
                block=blocks[line_num - 1], rejected_sink=sink):
            survivor_texts.add(t)
        for t in sink:
            if (_RESCUE_TEXT_RE.fullmatch(t) and len(set(t)) >= 2
                    and not any(c in 'ゝゞヽヾ' for c in t)):
                rejected.setdefault(t, set()).add(line_num)
    out: dict[str, list[int]] = {}
    for t, lns in rejected.items():
        if len(lns) >= 2 and any(t in s for s in survivor_texts):
            out[t] = sorted(lns)
    return out


_BRACKET_PAIRS = {
    '【': '】', '】': '【',
    '「': '」', '」': '「',
    '\u201c': '\u201d', '\u201d': '\u201c',  # ""
    '\u2018': '\u2019', '\u2019': '\u2018',  # ''
    '『': '』', '』': '『',
    '《': '》', '》': '《',
    '〚': '〛', '〛': '〚',
    '（': '）', '）': '（',
    '(': ')', ')': '(',
}
_OPEN_BRACKETS = set('【「\u201c\u2018『《〚（(')
_CLOSE_BRACKETS = set('】」\u201d\u2019』》〛）)')


def _complete_brackets(text: str, source_line: str,
                       hint_pos: int = -1) -> str:
    """檢查 text 中的括號是否成對，視需要補上缺少的括號。

    對每個未配對的括號，在原始行中定位 text 的位置，
    再檢查緊鄰的相鄰字元是否恰好是該缺少的括號：
    - 缺少左括號（有未配對的右括號）→ 檢查 text 前一個字元
    - 缺少右括號（有未配對的左括號）→ 檢查 text 後一個字元
    有就補上，沒有則維持原樣。

    `hint_pos`：呼叫端提供的「候選在 source_line 中的起始位置」hint。
    用於處理同一 text 在 source_line 中出現多次的情境（如：
    `「俺だって！　俺だって！…` 中兩個 `俺だって！`，第二個如果用
    `find(text)` 會抓到第一個位置 → 誤補 `「` 前綴）。
    """
    # 用 stack 找未配對的括號
    stack: list[tuple[str, int]] = []  # (bracket_char, index)
    for i, ch in enumerate(text):
        if ch in _OPEN_BRACKETS:
            stack.append((ch, i))
        elif ch in _CLOSE_BRACKETS:
            expected_open = _BRACKET_PAIRS[ch]
            if stack and stack[-1][0] == expected_open:
                stack.pop()
            else:
                stack.append((ch, i))

    # 在 source_line 中定位 text。hint_pos ≥ 0 時，從 hint_pos 起搜尋，
    # 確保拿到「該候選實際所在位置」而非 source_line 中的第一個 occurrence。
    if hint_pos >= 0:
        pos = source_line.find(text, hint_pos)
        if pos < 0:
            # 找不到（postprocess 改變字串）→ 退回原 hint_pos
            pos = hint_pos
    else:
        pos = source_line.find(text)
    if pos < 0:
        return text  # 無法定位，維持原樣

    result = text
    for bracket, _idx in stack:
        if bracket in _CLOSE_BRACKETS:
            # 有未配對的右括號 → 缺少左括號 → 檢查 text 前一個字元
            if pos > 0 and source_line[pos - 1] == _BRACKET_PAIRS[bracket]:
                result = _BRACKET_PAIRS[bracket] + result
                pos -= 1  # 補上後 result 在 source_line 中的起始位置前移
        else:
            # 有未配對的左括號 → 缺少右括號 → 檢查 text 後一個字元
            end = pos + len(result)
            if end < len(source_line) and source_line[end] == _BRACKET_PAIRS[bracket]:
                result = result + _BRACKET_PAIRS[bracket]

    # 額外處理：整個括號在 text 外（提取時被丟掉）的情況
    # 檢查 source_line 中緊鄰 text 的前/後字元是否為括號，有就補回
    if pos > 0:
        prev = source_line[pos - 1]
        if prev in _OPEN_BRACKETS and not result.startswith(prev):
            result = prev + result
            pos -= 1
    end = pos + len(result)
    if end < len(source_line):
        nxt = source_line[end]
        if nxt in _CLOSE_BRACKETS and not result.endswith(nxt):
            result = result + nxt

    return result


def extract_text(
    source: str,
    base_regex_str: str,
    invalid_regex_str: str,
    symbol_regex_str: str,
    filter_str: str,
    skip_title: str = "",
    author_name: str = "",
    korean_mode: bool = False,
    experimental: bool = False,
    work_title: str = "",
) -> list[tuple[str, int]]:
    """從原始文本中提取日文文字片段。

    Args:
        skip_title: URL 讀取來源的標題文字；若 source 的第一個非空行內容**完全等於**
            此字串，整行跳過（不提取）。空字串表示不套用此規則。
        author_name: 作者名稱；提取結果中若有文字等於此名稱則剔除。
            空字串表示不套用此規則。
        experimental: 啟用實驗性日文提取演算法（錨點掃描＋分數制過濾）。
            僅在非韓文模式下生效。
        work_title: 作品標題（來自 UI「作品」欄位）；若 source 的第一個非空行
            **包含**此字串（substring 比對），整行跳過。與 `skip_title` 的差異
            是這裡用 substring，因為作品欄位的文字常被包在頁面標題的更長字串中。
            空字串表示不套用此規則。

    Returns:
        list[tuple[str, int]]: [(提取文字, 來源行號), ...]，不去重（同一行內出現
        多次的相同文字也會全部保留，依匹配順序排列）。實驗管線最後會把同一行
        「原文只隔 1~2 個空白」的相鄰項合併為一項（見 `_merge_space_adjacent`）。
    """
    base_regex = _compile_regex(base_regex_str, DEFAULT_BASE_REGEX)
    invalid_regex = _compile_regex(invalid_regex_str, DEFAULT_INVALID_REGEX)
    symbol_regex = _compile_regex(symbol_regex_str, DEFAULT_SYMBOL_REGEX)
    custom_regexes = _compile_custom_filters(filter_str)

    # 移除 Unicode 雙向控制/隱形格式字元（不影響可見文字、不改變行數）
    source = _BIDI_CONTROL_RE.sub('', source)
    # 遮蔽前的行：空白相鄰合併（`_merge_space_adjacent`）取合併文字用 — 必須是
    # `apply_translation` 看到的原文（只去 BIDI、未遮蔽上色標記）的子字串
    raw_lines = source.split('\n')
    # 遮蔽上色標記，避免標籤本身被當成可翻譯文字提取（見 _mask_color_markup）
    source = _mask_color_markup(source)
    lines = source.split('\n')
    extracted: list[tuple[str, int]] = []

    # 定位「第一個非空行」的行號（供 skip_title 完全比對 / work_title substring 比對用）
    title_line_num = 0
    skip_target = skip_title.strip()
    work_target = work_title.strip()
    if skip_target or work_target:
        for idx, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped:
                if (skip_target and stripped == skip_target) or (
                        work_target and work_target in stripped):
                    title_line_num = idx
                break

    # 作者名稱通常含開頭符號（如「◆Hr94QM5gdI」），而提取後處理會去掉符號
    # 只剩英數字 trip code。因此從作者名稱抽出最長的英數字串（長度 ≥ 6）作為
    # 過濾鍵；找不到則退回原字串完全比對。
    author_target = author_name.strip()
    author_tripcode = ""
    if author_target:
        runs = re.findall(r'[A-Za-z0-9]{6,}', author_target)
        if runs:
            author_tripcode = max(runs, key=len)

    use_experimental = experimental and not korean_mode
    # 區塊分類前置掃描（僅實驗管線使用）：整份文本逐行分類為
    # text/struct/aa/neutral，提供垂直（跨行）脈絡給評分機制。
    # 輸入 <5 行時全為 neutral（單行相容）。
    blocks = (_classify_blocks(lines, symbol_regex)
              if use_experimental else [])
    # 方案 H：文件級名牌辭典（兩遍掃描）。第一遍收集全文落選候選與已提取
    # 文字，建救援辭典（見 `_collect_document_rescues`）；主迴圈後第二遍
    # 把入選字串的落選出現補回。<5 行時停用 — 與區塊分類同一道單行相容防線。
    rescues: dict[str, list[int]] = {}
    if use_experimental and len(lines) >= 5:
        rescues = _collect_document_rescues(
            lines, blocks, invalid_regex, symbol_regex)

    for line_num, line in enumerate(lines, 1):
        if line_num == title_line_num:
            continue
        if _POSTER_LINE_RE.search(line):
            continue
        # 骰子格式內的半形 `:` 暫時改全形 `：`，避免句子在骰子處被 base regex 切開
        proc_line = _DICE_NOTATION_RE.sub(r'\1：\2', line)

        if use_experimental:
            for raw_text, cand_s, _e in _extract_experimental_line(
                    proc_line, invalid_regex, symbol_regex,
                    block=blocks[line_num - 1]):
                # 把骰子內的全形 `：` 還原為半形 `:`
                text = _DICE_NOTATION_FW_RE.sub(r'\1:\2', raw_text)
                text = _postprocess_text(text, korean_mode=False,
                                          experimental=True)
                # 短句允許長度 2 的條件：見 `_allows_len2`。
                # 此處走 postprocess 之後再過一次 min_len 防剝離後過短。
                allow_short = _allows_len2(text, line, cand_s, _e)
                min_len = 2 if allow_short else 3
                if len(text) < min_len:
                    continue
                if author_target:
                    stripped = text.strip()
                    if stripped == author_target or (
                            author_tripcode
                            and stripped == author_tripcode):
                        continue
                text = _complete_brackets(text, line, hint_pos=cand_s)
                text = _strip_speaker_tag(text)
                if any(reg.search(text) for reg in custom_regexes):
                    # 純骰值項先保留：它可能是句子的一部分（「【1D5:2】 0人は
                    # 倒したはず……」），等空白相鄰合併之後仍單獨存在才剔除
                    if _DICE_ONLY_RE.fullmatch(text):
                        extracted.append((text, line_num))
                    continue
                # 剝除名牌後只剩括號／標點（「【白黒双子】「「」」」→「「「」」」、
                # 「【難易度】：」→「：」）不是可翻譯內容
                if text and _aa_veto(text) is None:
                    extracted.append((text, line_num))
            continue

        chunks = re.split(r'[ 　]{2,}', proc_line)

        for chunk in chunks:
            if not chunk.strip():
                continue

            chunk_str = str(chunk)
            symbol_count = len(symbol_regex.findall(chunk_str))
            if symbol_count > len(chunk_str) * 0.5:
                continue

            matches = base_regex.findall(chunk)
            for text in matches:
                text = text.strip()
                if len(text) < 3:
                    continue

                # 把骰子內的全形 `：` 還原為半形 `:`，使後續規則（結尾骰子移除等）
                # 維持原行為，最終輸出也保留原始的半形冒號。
                text = _DICE_NOTATION_FW_RE.sub(r'\1:\2', text)

                if invalid_regex.match(text):
                    continue

                text = _postprocess_text(text, korean_mode=korean_mode)

                if len(text) <= 2:
                    continue

                if author_target:
                    stripped = text.strip()
                    if stripped == author_target or (
                        author_tripcode and stripped == author_tripcode
                    ):
                        continue

                text = _complete_brackets(text, line)

                # 自訂過濾規則：在提取流程結束後對最終結果做過濾
                if any(reg.search(text) for reg in custom_regexes):
                    continue

                if text:
                    extracted.append((text, line_num))

    # 方案 H 第二遍：救援辭典入選字串的落選出現補回。走與主迴圈相同的
    # 後段管線（postprocess／作者過濾／自訂濾網）；救援字串為純假名漢字，
    # 骰子還原與括號補完必為 no-op，不重複套用。同 (text, line) 已提取
    # 者不重複補；`format_extraction_output` 的穩定排序會把補回項歸位。
    if rescues:
        seen = set(extracted)
        for text, line_nums in sorted(rescues.items()):
            for ln in line_nums:
                if ln == title_line_num:
                    continue
                out_t = _postprocess_text(text, korean_mode=False,
                                          experimental=True)
                if len(out_t) < 3:
                    continue
                if author_target:
                    stripped = out_t.strip()
                    if stripped == author_target or (
                            author_tripcode
                            and stripped == author_tripcode):
                        continue
                out_t = _strip_speaker_tag(out_t)
                if any(reg.search(out_t) for reg in custom_regexes):
                    continue
                if out_t and (out_t, ln) not in seen:
                    extracted.append((out_t, ln))
                    seen.add((out_t, ln))

    if use_experimental:
        extracted = _merge_space_adjacent(extracted, lines, raw_lines)
        # 合併後再套一次自訂規則：暫留的純骰值沒併進句子的（或只跟別的骰值
        # 併在一起的）在這裡剔除
        if custom_regexes:
            extracted = [(t, n) for t, n in extracted
                         if not any(reg.search(t) for reg in custom_regexes)]
    return extracted


def _merge_line_items(texts: list[str], line: str,
                      raw_line: str) -> list[str]:
    """同一行的提取文字中，原文裡只隔 1~2 個空白的相鄰項合併成一項（保留中間空白）。

    依序在 `line`（已遮蔽上色標記）中定位每項；定位不到（後處理改過字）的項
    維持原樣、不參與合併。合併文字取自 `raw_line`（未遮蔽）的同一區間，且只在
    該區間未含上色標記（遮蔽前後相同）時才合併，確保結果是 `apply_translation`
    看到的原文的子字串。
    """
    spans: list[tuple[int, int] | None] = []
    pos = 0
    for t in texts:
        k = line.find(t, pos)
        if k < 0:
            spans.append(None)
            continue
        spans.append((k, k + len(t)))
        pos = k + len(t)
    out: list[str] = []
    cur: tuple[int, int] | None = None
    for t, sp in zip(texts, spans):
        if sp is None:
            if cur is not None:
                out.append(raw_line[cur[0]:cur[1]])
                cur = None
            out.append(t)
            continue
        if cur is not None:
            gap = line[cur[1]:sp[0]]
            if (1 <= len(gap) <= 2 and gap.isspace()
                    and raw_line[cur[0]:sp[1]] == line[cur[0]:sp[1]]):
                cur = (cur[0], sp[1])
                continue
            out.append(raw_line[cur[0]:cur[1]])
        cur = sp
    if cur is not None:
        out.append(raw_line[cur[0]:cur[1]])
    return out


def _merge_space_adjacent(extracted: list[tuple[str, int]], lines: list[str],
                          raw_lines: list[str]) -> list[tuple[str, int]]:
    """空白相鄰合併（實驗管線最後一步）：同一行裡原文只隔 1~2 個空白的相鄰
    提取項合併成一個 ID。

    AA 漫畫常以空白分段（「…やや低い　を指揮します】」「やだ　見てたい」）。
    分成多個 ID 送翻譯時，AI 常把上下文相連的兩段譯成一句、只回傳一個 ID，
    另一個 ID 就漏翻。合併後一句一 ID，且兩段本來就有上下文關係。

    只合併「兩個都已被提取」的項、中間只有空白 — 不會把任何新字元（AA 圖）
    捲進替換範圍。隔 ≥3 個空白（選項「はい　　　いいえ」、表格欄位）或中間夾
    其他內容的維持分開。同一行的項依原文出現位置排序後再合併。
    """
    by_line: dict[int, list[str]] = {}
    order: list[int] = []
    for t, n in extracted:
        if n not in by_line:
            by_line[n] = []
            order.append(n)
        by_line[n].append(t)
    out: list[tuple[str, int]] = []
    for n in order:
        texts = by_line[n]
        if len(texts) >= 2 and 1 <= n <= len(lines):
            line = lines[n - 1]
            # 方案 H 補回的項附在最後，先依原文位置排序（找不到的排最後、保持相對順序）
            texts = sorted(texts, key=lambda t: (line.find(t) < 0, line.find(t)))
            texts = _merge_line_items(texts, line, raw_lines[n - 1])
        out += [(t, n) for t in texts]
    return out


def format_extraction_output(extracted: list[tuple[str, int]]) -> str:
    """將提取結果格式化為 '001-1|text' 格式，依來源行號排序輸出。

    依行號**穩定排序**：主提取本就是行號遞增（對其為 no-op），但呼叫端常把
    額外單字提取（`extract_single_kana`）的結果「後 append」到主提取之後；
    若不排序，這些項目即使行號很小也會排在輸出末尾。穩定排序把它們插回正確
    行號位置，同時保證同一行內主提取項目仍排在額外單字項目之前、sub-index 連號。
    """
    extracted = sorted(extracted, key=lambda item: item[1])
    line_sub_index: dict[int, int] = {}
    output = ""
    for text, ln in extracted:
        sub = line_sub_index.get(ln, 1)
        line_sub_index[ln] = sub + 1
        output += f"{ln:03d}-{sub}|{text}\n"
    return output


def analyze_extraction(
    text: str,
    base_regex_str: str,
    invalid_regex_str: str,
    symbol_regex_str: str,
    filter_str: str,
    korean_mode: bool = False,
    experimental: bool = False,
) -> str:
    """對輸入文字逐步分析提取流程，回傳分析報告字串。"""
    base_regex = _compile_regex(base_regex_str, DEFAULT_BASE_REGEX)
    invalid_regex = _compile_regex(invalid_regex_str, DEFAULT_INVALID_REGEX)
    symbol_regex = _compile_regex(symbol_regex_str, DEFAULT_SYMBOL_REGEX)
    custom_regexes = _compile_custom_filters(filter_str)
    use_experimental = experimental and not korean_mode

    report: list[str] = []
    text = _BIDI_CONTROL_RE.sub('', text)
    lines = text.split('\n')
    blocks = (_classify_blocks(lines, symbol_regex)
              if use_experimental else [])
    # 方案 H 鏡射：與 extract_text 相同的救援辭典（<5 行時停用）
    rescue_map: dict[str, list[int]] = {}
    if use_experimental and len(lines) >= 5:
        rescue_map = _collect_document_rescues(
            lines, blocks, invalid_regex, symbol_regex)
    if use_experimental:
        report.append("【實驗性日文提取演算法啟用】錨點掃描＋分數制過濾")
        report.append("")

    for line_idx, line in enumerate(lines, 1):
        if not line.strip():
            continue
        block = blocks[line_idx - 1] if use_experimental else 'neutral'
        report.append(f"--- 開始分析字串 (第 {line_idx} 行) ---")
        report.append(f"原始字串: '{line}'")
        if use_experimental:
            report.append(f"[區塊分類] {block}"
                          "（text=文字區塊 +2／struct=結構化區塊 +2 且豁免"
                          " janome 擊殺／aa=AA 區塊 -2／neutral=中性）")

        if _POSTER_LINE_RE.search(line):
            report.append("  -> ❌ 整行剔除：判定為發文者行（含 ID:xxxxxx trip code）。")
            report.append("\n" + "=" * 40 + "\n")
            continue

        # 骰子格式內的半形 `:` 暫時改全形 `：`（與 extract_text 一致），避免被切開
        proc_line = _DICE_NOTATION_RE.sub(r'\1：\2', line)
        if proc_line != line:
            report.append(
                "[骰子格式預處理] 將句中 【NDN:N】 內的半形 `:` 暫換為 `：` 以維持整句連續匹配")

        if use_experimental:
            # 完整鏡射 extract_text 的實驗性管線（保持結論一致）：
            #   步驟 0 拉長念法／全形片假名整句（保留空白、不走邊界擴展與分數過濾）
            #   步驟 1-2 錨點掃描 → 邊界擴展與合併
            #   候選階段 allow_short 長度放行 → invalid → 分數 → 短純片假名括號閘
            #   步驟 3 短候選孤立過濾
            #   步驟 4 後處理 → allow_short 重檢 → 括號補完 → 自訂濾網
            # 步驟 3 的倖存清單與步驟 4 的最終結果，皆取自與 extract_text 相同的
            # `_extract_experimental_line()`，確保報告不會與實際提取分歧。
            covered: list[tuple[int, int]] = []
            spaced = _find_spaced_out(proc_line)
            kata = _find_kata_sentence(proc_line)
            if spaced or kata:
                report.append(
                    "[步驟 0] 拉長念法／全形片假名整句（保留空白，不走分數過濾）：")
                for t, s, e in spaced:
                    covered.append((s, e))
                    mark = "剔除(invalid)" if invalid_regex.match(t) else "保留"
                    report.append(f"  拉長念法 '{t}' (pos {s}-{e}) -> {mark}")
                for t, s, e in kata:
                    if any(ss <= s and e <= ee for ss, ee in covered):
                        report.append(
                            f"  片假名整句 '{t}' (pos {s}-{e}) -> 已被覆蓋，略過")
                        continue
                    covered.append((s, e))
                    mark = "剔除(invalid)" if invalid_regex.match(t) else "保留"
                    report.append(f"  片假名整句 '{t}' (pos {s}-{e}) -> {mark}")

            anchors = _find_anchors(proc_line,
                                    in_text_block=block in ('text', 'struct'))
            report.append(f"[步驟 1] 錨點掃描：找到 {len(anchors)} 個錨點")
            for ai, (s, e) in enumerate(anchors):
                report.append(
                    f"  錨點 {ai+1}: ({s}, {e}) -> '{proc_line[s:e]}'")
            if not anchors and not (spaced or kata):
                report.append("  -> ❌ 整行無錨點、無拉長念法／片假名整句，剔除。")
                report.append("\n" + "=" * 40 + "\n")
                continue
            expanded = _merge_overlapping(
                [_expand_boundary(proc_line, s, e, block) for s, e in anchors]
            ) if anchors else []
            report.append(f"[步驟 2] 邊界擴展與合併：得到 {len(expanded)} 個 candidate")
            for ci, (s, e) in enumerate(expanded):
                raw = proc_line[s:e]
                report.append(f"\n  >> Candidate {ci+1} '{raw}' (pos {s}-{e})")
                if any(ss <= s and e <= ee for ss, ee in covered):
                    report.append("    -> ❌ 剔除：已被拉長念法／片假名整句覆蓋。")
                    continue
                t = raw.strip()
                # 與 _extract_experimental_line 一致的候選修剪
                t0 = t
                t, s, e = _trim_candidate(t, s, e)
                if t != t0:
                    report.append(f"    [修剪首尾 AA 筆畫] '{t0}' => '{t}'")
                # 與 _extract_experimental_line 一致的「長度 2 特殊放行」
                allow_short = _allows_len2(t, proc_line, s, e)
                min_len = 2 if allow_short else 3
                if len(t) < min_len:
                    report.append(
                        f"    -> ❌ 剔除：長度 {len(t)} < {min_len}"
                        f"（allow_short={allow_short}）。")
                    continue
                veto = _aa_veto(t)
                if veto is None and _aa_eye_glued(t, proc_line, s):
                    veto = '緊貼半形片假名、含小字母音的短平假名段（AA 眼睛「ｨうてぅ」）'
                if veto is not None:
                    report.append(f"    -> ❌ 剔除：{veto}，硬否決。")
                    continue
                if invalid_regex.match(t):
                    report.append("    -> ❌ 剔除：全句符合 invalid_regex。")
                    continue
                if _is_right_edge_dialogue(proc_line, s, e):
                    report.append("    [位置] 行尾對話（嚴格行尾或右端對話區內）")
                density = _local_aa_density(
                    proc_line, s, e, symbol_regex, 8)
                trans = _class_transitions(t)
                trans_ratio = trans / len(t) if len(t) > 0 else 0
                score = _score_candidate(t, proc_line, s, e, symbol_regex,
                                         block)
                report.append(
                    f"    [分數] 局部AA密度={density:.2f}, "
                    f"類別跳轉率={trans_ratio:.2f}, score={score}")
                if score < _SCORE_THRESHOLD:
                    report.append(
                        f"    -> ❌ 剔除：score < {_SCORE_THRESHOLD}。")
                    continue
                if (_SHORT_KATA_UTT_RE.match(t)
                        and not _in_bracket_region(proc_line, s, e)):
                    report.append(
                        "    -> ❌ 剔除：短純片假名喊叫（2 片假名＋標點）在括號外，"
                        "視為 AA 裝飾。")
                    continue
                report.append("    -> ☑ 通過候選階段（待短候選孤立過濾）。")

            # 步驟 3：短候選孤立過濾。survivors 取自與 extract_text 相同的函式，
            # 確保「倖存清單」「最終結果」與實際提取完全一致。
            extensions: list = []
            survivors = _extract_experimental_line(
                proc_line, invalid_regex, symbol_regex, block=block,
                extend_sink=extensions)
            survivor_spans = {(s, e) for _t, s, e in survivors}
            has_companion = any(len(t) >= 5 for t, _s, _e in survivors)
            report.append(
                f"\n[步驟 3] 短候選孤立過濾 → 倖存 {len(survivors)} 個候選"
                f"（同行有 ≥5 char 伴隨={has_companion}）")
            for s, e in expanded:
                if (s, e) not in survivor_spans and not any(
                        ss <= s and e <= ee for ss, ee in covered) and not any(
                        ss <= s and e <= ee for _t, ss, ee in survivors):
                    t = proc_line[s:e].strip()
                    if t and _score_candidate(
                            t, proc_line, s, e, symbol_regex) >= 2:
                        report.append(
                            f"  - '{proc_line[s:e]}' 通過候選階段但被孤立過濾剔除"
                            "（短候選且無強短信號／同一側無長伴隨（右端對話區的"
                            "台詞不替左側 AA 作保）／非行尾／非對話框）。")
            for old_t, new_t, why in extensions:
                report.append(
                    f"  + '{old_t}' 併入相鄰段 → '{new_t}'（{'、'.join(why)}）")

            report.append(
                "\n[步驟 4] 對倖存候選做後處理／allow_short 重檢／括號補完／自訂濾網：")
            finals: list[str] = []
            for raw_text, cand_s, cand_e in survivors:
                text = _DICE_NOTATION_FW_RE.sub(r'\1:\2', raw_text)
                original = text
                text = _postprocess_text(
                    text, korean_mode=False, experimental=True)
                report.append(f"\n  >> '{raw_text}' (pos {cand_s}-{cand_e})")
                if original != text:
                    report.append(f"    [後處理] '{original}' => '{text}'")
                allow_short = _allows_len2(text, line, cand_s, cand_e)
                min_len = 2 if allow_short else 3
                if len(text) < min_len:
                    report.append(
                        f"    -> ❌ 剔除：後處理後長度 {len(text)} < {min_len}"
                        f"（allow_short={bool(allow_short)}）。")
                    continue
                text = _complete_brackets(text, line, hint_pos=cand_s)
                pre_strip = text
                text = _strip_speaker_tag(text)
                if text != pre_strip:
                    report.append(f"    [剝除說話者名牌] '{pre_strip}' => '{text}'")
                hit = next(
                    (reg.pattern for reg in custom_regexes if reg.search(text)),
                    None)
                if hit:
                    if _DICE_ONLY_RE.fullmatch(text):
                        report.append(
                            f"    -> ⏸ 命中自訂濾網 ({hit})，但為純骰值：暫留，"
                            "併進相鄰句子才保留（見步驟 6）。")
                        finals.append(text)
                        continue
                    report.append(f"    -> ❌ 剔除：命中自訂濾網 ({hit})。")
                    continue
                if text and _aa_veto(text) is not None:
                    report.append(f"    -> ❌ 剔除：{_aa_veto(text)}。")
                    continue
                if text:
                    report.append(f"    -> ✅ 成功提取最終文字: '{text}'")
                    finals.append(text)
            # 步驟 5：方案 H 文件級名牌救援（與 extract_text 的第二遍一致）
            rescue_hits = [(t, lns) for t, lns in sorted(rescue_map.items())
                           if line_idx in lns]
            if rescue_hits:
                report.append("\n[步驟 5] 文件級名牌救援（方案 H）：")
                for t, lns in rescue_hits:
                    report.append(
                        f"  - '{t}'：同字串於全文 {len(lns)} 行落選、"
                        "且見於正文提取內容 → ✅ 救回")
                    finals.append(t)
            # 步驟 6：空白相鄰合併（與 extract_text 的 `_merge_space_adjacent` 一致）
            # 合併後再套一次自訂濾網（暫留的純骰值沒併進句子的在這裡剔除）
            if finals:
                ordered = sorted(finals, key=lambda t: (line.find(t) < 0,
                                                        line.find(t)))
                merged = _merge_line_items(ordered, line, line)
                kept = [t for t in merged
                        if not any(reg.search(t) for reg in custom_regexes)]
                if len(merged) < len(ordered) or len(kept) < len(merged):
                    report.append(
                        "\n[步驟 6] 空白相鄰合併（原文只隔 1~2 個空白的相鄰項"
                        "合併為一個 ID；合併後再套一次自訂濾網）：")
                    for t in merged:
                        mark = '✅' if t in kept else '❌（命中自訂濾網）'
                        report.append(f"  -> {mark} '{t}'")
            report.append("\n" + "=" * 40 + "\n")
            continue

        chunks = re.split(r'[ 　]{2,}', proc_line)
        report.append(f"[步驟 1] 藉由連續兩個以上空白進行分割，分割出 {len(chunks)} 個區塊:")
        for i, chunk in enumerate(chunks):
            report.append(f"  區塊 {i+1}: '{chunk}'")

        for i, chunk in enumerate(chunks):
            if not chunk.strip():
                report.append(f"\n[區塊 {i+1} 分析] '{chunk}'")
                report.append("  -> ❌ 剔除：區塊為空字串或純空白。")
                continue

            report.append(f"\n[區塊 {i+1} 分析] '{chunk}'")
            chunk_str = str(chunk)

            symbol_count = len(symbol_regex.findall(chunk_str))
            symbol_ratio = symbol_count / len(chunk_str) if len(chunk_str) > 0 else 0
            report.append(
                f"  [步驟 2] 判斷 AA 符號比例 "
                f"(符號數: {symbol_count}, 總字元數: {len(chunk_str)}, 比例: {symbol_ratio:.2f})"
            )

            if symbol_ratio > 0.5:
                report.append("  -> ❌ 剔除：符號比例超過 50%，判定為 AA 圖案。")
                continue

            matches = base_regex.findall(chunk)
            report.append(f"  [步驟 3] 執行 Base Regex 匹配: 找到 {len(matches)} 個可能詞彙")
            if not matches:
                report.append("  -> ❌ 剔除：無法匹配出任何文字。")
                continue

            for j, match_text in enumerate(matches):
                report.append(f"\n  >> 對 [結果 {j+1}] '{match_text}' 進行進階檢驗:")
                t = match_text.strip()
                # 還原骰子格式的全形 `：` → 半形 `:`（與 extract_text 一致）
                t_restored = _DICE_NOTATION_FW_RE.sub(r'\1:\2', t)
                if t_restored != t:
                    report.append(f"    [骰子格式還原] '{t}' => '{t_restored}'")
                t = t_restored

                if len(t) < 3:
                    report.append("    -> ❌ 剔除：去除前後空白後，長度小於 3 字元。")
                    continue
                else:
                    report.append(f"    - 長度檢驗通過 (長度: {len(t)})")

                if invalid_regex.match(t):
                    report.append("    -> ❌ 剔除：全句符合無意義符號組合正則 (Invalid Regex)。")
                    continue
                else:
                    report.append("    - 無意義符號組合檢驗通過")

                original_t = t
                t = _postprocess_text(t, korean_mode=korean_mode)
                report.append(f"    [步驟 4] 後處理解析 (去除非內文字元): '{original_t}' => '{t}'")

                if len(t) <= 2:
                    report.append("    -> ❌ 剔除：經過後處理後，剩餘文字長度 <= 2 字元。")
                    continue
                else:
                    report.append(f"    - 最終長度檢驗通過 (長度: {len(t)})")

                filtered_by_custom = False
                for reg in custom_regexes:
                    if reg.search(t):
                        report.append(f"    -> ❌ 剔除：命中自訂濾網正則表達式 ({reg.pattern})（對最終提取結果過濾）。")
                        filtered_by_custom = True
                        break
                if filtered_by_custom:
                    continue
                else:
                    report.append("    - 自訂過濾清單檢驗通過（對最終提取結果）")

                report.append(f"    -> ✅ 成功提取最終文字: '{t}'")
        report.append("\n" + "=" * 40 + "\n")

    return "\n".join(report)


# ────────────────────────────────────────────────────────────────────────────
# 特別提取：單個假名字符夾在特定邊界符號之間
# 第一字元：空白、點、破折號、長音符號、省略號（半形/全形皆可）
# 第二字元：任意平假名或片假名
# 第三字元：句號（。）或問號（? / ？）或驚嘆號（！ / !）
# ────────────────────────────────────────────────────────────────────────────
_SINGLE_KANA_RE = re.compile(
    r'[ 　.．\-－‐—―ーｰ…]'   # pos 1
    r'([アあハはンんオおで])'    # pos 2（捕捉）：限定 ア/あ ハ/は ン/ん オ/お で
    r'[。？！]'                   # pos 3：**全形**句號／問號／驚嘆號（不含空白）
)


def extract_single_kana(
    source: str,
    filter_str: str,
) -> list[tuple[str, int]]:
    """特別提取：單個假名字符夾在特定邊界符號之間的單字。

    連續三字元條件：
    - 第一字元：空白（ / 　）、點（. / ．）、破折號（- / － / ‐ / — / ―）
                、長音符號（ー / ｰ）或省略號（…），半形/全形皆可
    - 第二字元：ア/あ、ハ/は、ン/ん、オ/お（平假名或片假名，各四種）
    - 第三字元：**全形**句號（。）／問號（？）／驚嘆號（！）；不含空白與半形
      `?` `!`（AA 圖常以半形驚嘆/問號作裝飾，如「 ン!」會誤判）

    完全獨立於 base_regex / invalid_regex / symbol_regex；
    只受自訂過濾規則（filter_str）影響。

    Returns:
        list[tuple[str, int]]: [(提取文字, 來源行號), ...]，不去重（同一行內出現
        多次的相同文字也會全部保留）。
    """
    custom_regexes = _compile_custom_filters(filter_str)
    lines = source.split('\n')
    extracted: list[tuple[str, int]] = []

    for line_num, line in enumerate(lines, 1):
        for match in _SINGLE_KANA_RE.finditer(line):
            text = match.group(0)
            if any(reg.search(text) for reg in custom_regexes):
                continue
            if text:
                extracted.append((text, line_num))

    return extracted


def validate_ai_text(ai_content: str) -> list[str]:
    """驗證 AI 翻譯結果格式，回傳警告訊息列表（空 = 格式正確）。"""
    if not ai_content.strip():
        return []

    ai_lines = [l for l in ai_content.split('\n') if l.strip()]
    warnings: list[str] = []

    id_pattern = re.compile(r'\d{2,5}-\d+\|')
    multi_id_lines = []
    for i, line in enumerate(ai_lines, 1):
        ids_found = id_pattern.findall(line)
        if len(ids_found) >= 2:
            multi_id_lines.append(str(i))
    if multi_id_lines:
        warnings.append(f"⚠ 第 {','.join(multi_id_lines)} 行含有多個ID")

    return warnings


_KANJI_DIGITS = {
    '〇': 0, '零': 0, '一': 1, '二': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
    '百': 100, '千': 1000,
}


def _kanji_to_int(text: str) -> int | None:
    """將漢數字字串轉為整數。支援「八」「十二」「百二十三」等格式。"""
    if not text:
        return None
    # 先嘗試直接轉阿拉伯數字
    if text.isdigit():
        return int(text)

    result = 0
    current = 0
    for ch in text:
        val = _KANJI_DIGITS.get(ch)
        if val is None:
            return None
        if val >= 10:
            # 十百千 — 乘算單位
            if current == 0:
                current = 1
            result += current * val
            current = 0
        else:
            current = val
    result += current
    return result if result > 0 or text == '〇' or text == '零' else None


def check_chapter_number(text_first_lines: str) -> str | None:
    """掃描文字的前幾行，尋找話數格式，回傳章節號碼字串。

    支援格式：第N話、番外編N、その N（阿拉伯數字＋漢數字＋全角數字）。

    Returns:
        章節號碼字串或 None。
    """
    result = get_chapter_display(text_first_lines)
    if result:
        return result[0]
    return None


def get_chapter_display(text_first_lines: str) -> tuple[str, str] | None:
    """掃描文字的前幾行，尋找話數格式。

    Returns:
        (number_str, display_label) 元組，例如 ("8", "第8話")、("3", "番外編3")、
        ("216", "その216")，或 None。
    """
    # 第N-N話 — 複合話數（如「第5-2話」），完整保留分節編號
    match = re.search(
        r'第\s*([０-９\d]+)\s*[-－ー−ｰ]\s*([０-９\d]+)\s*話', text_first_lines)
    if match:
        trans = str.maketrans('０１２３４５６７８９', '0123456789')
        a = str(int(match.group(1).translate(trans)))
        b = str(int(match.group(2).translate(trans)))
        n = f"{a}-{b}"
        return (n, f"第{n}話")

    # 第N話 … そのZ — 話＋分篇複合（如「第28話 … その２」→ 28-2）
    _trans_fw = str.maketrans('０１２３４５６７８９', '0123456789')
    match = re.search(
        r'第\s*([０-９\d]+)\s*話.*?その\s*([０-９\d]+)', text_first_lines)
    if match:
        a = str(int(match.group(1).translate(_trans_fw)))
        b = str(int(match.group(2).translate(_trans_fw)))
        n = f"{a}-{b}"
        return (n, f"第{n}話その{b}")

    # 第N話 前編／後編 — 兩部分篇（如「第32話 後編」→ 32-2、「第7話 前編」→ 7-1）。
    # 同行內「第N話」之後出現「前編」或「後編」即視為分篇，前=1、後=2。
    match = re.search(
        r'第\s*([０-９\d]+)\s*話[^\n]*?(前|後)編', text_first_lines)
    if match:
        a = str(int(match.group(1).translate(_trans_fw)))
        b = '1' if match.group(2) == '前' else '2'
        n = f"{a}-{b}"
        return (n, f"第{n}話{match.group(2)}編")

    # 第N話 — 阿拉伯數字
    match = re.search(r'第\s*(\d+)\s*話', text_first_lines)
    if match:
        n = str(int(match.group(1)))
        return (n, f"第{n}話")

    # 第N話 — 漢數字
    match = re.search(r'第\s*([〇零一二三四五六七八九十百千]+)\s*話', text_first_lines)
    if match:
        num = _kanji_to_int(match.group(1))
        if num is not None:
            return (str(num), f"第{num}話")

    # 番外編 N
    match = re.search(r'番外編\s*(\d+)', text_first_lines)
    if not match:
        match = re.search(r'番外編\s*([〇零一二三四五六七八九十百千]+)', text_first_lines)
    if match:
        num = _kanji_to_int(match.group(1))
        if num is not None:
            return (str(num), f"番外編{num}")

    # 後日談 N（阿拉伯／全形／漢數字）— 例：「エージェントやる夫の日常茶飯事　後日談3」
    match = re.search(r'後日談\s*([０-９\d]+)', text_first_lines)
    if match:
        num_str = match.group(1).translate(str.maketrans('０１２３４５６７８９', '0123456789'))
        n = str(int(num_str))
        return (n, f"後日談{n}")
    match = re.search(r'後日談\s*([〇零一二三四五六七八九十百千]+)', text_first_lines)
    if match:
        num = _kanji_to_int(match.group(1))
        if num is not None:
            return (str(num), f"後日談{num}")

    # その N（全角・半角数字）— FC2 Blog タイトル形式
    match = re.search(r'その\s*([０-９\d]+)', text_first_lines)
    if match:
        num_str = match.group(1).translate(str.maketrans('０１２３４５６７８９', '0123456789'))
        n = str(int(num_str))
        return (n, f"その{n}")

    # 裸 N話（無「第」前綴）— 限定第一行，避免內文中的「N話」誤命中。
    # 例：「やる夫の淫らな日々　2話　きっと掌の上だった日…」
    first_line = text_first_lines.split('\n', 1)[0]
    match = re.search(r'(?<![第そ])(?<!\d)([０-９\d]+)\s*話', first_line)
    if match:
        num_str = match.group(1).translate(str.maketrans('０１２３４５６７８９', '0123456789'))
        n = str(int(num_str))
        return (n, f"第{n}話")

    # 裸漢數字話（無「第」前綴）— 例：「三話」「十二話」，同樣限定第一行
    match = re.search(r'([〇零一二三四五六七八九十百千]+)\s*話', first_line)
    if match:
        num = _kanji_to_int(match.group(1))
        if num is not None:
            return (str(num), f"第{num}話")

    return None


# 已知站名與標籤 — 新增直接加入此列表即可：
#   - 一般站名：出現在標題開頭（前綴）或末尾（後綴）會被去除。
#   - 【...】 形式的標籤（如【安価】【R-18】）：出現在標題任何位置都會被去除。
_SITE_NAMES = [
    '安価でやるお！',
    'やる夫達のいる日常',
    'やる夫まとめくす',
    'やる夫短編集',
    'やる夫スレ本棚  | ',
    'RPG系AA物語まとめるお',
    '| 隣のAA',
    '－ やらない夫オンリーブログ',
    'やる夫スレ本棚2号館  |  ',
    'やる夫短編集モララーのビデオ棚　(,,`д`)＜とっても！地獄編 ',
    'やる夫スレ本棚別館 | ',
    '俺得やる夫やらまとめ',
    '| やる夫広場',
    '【あんこ】',
    '【R-18】',
    '【安価】',
    'やるやらちゃんねる',
    '｜やる夫ＡＧＥ',
]

# 【...】 形式的標籤在標題任何位置都會被去除；其餘為站名，僅去前綴／後綴。
_TITLE_TAGS = [s for s in _SITE_NAMES if s.startswith('【') and s.endswith('】')]
_SITE_ONLY = [s for s in _SITE_NAMES if s not in _TITLE_TAGS]
# 以管線（半形 `|` 或全形 `｜`）開頭的站名：管線本身已是分隔符，標題尾端常與
# 前文黏在一起（如「…２｜やる夫ＡＧＥ」），故獨立一條不強制前置空白的後綴正則。
_SITE_PIPE_SUFFIX = [s for s in _SITE_ONLY if s.startswith(('|', '｜'))]
_SITE_NON_PIPE = [s for s in _SITE_ONLY if s not in _SITE_PIPE_SUFFIX]

_SITE_PREFIX_RE = re.compile(
    r'^(?:' + '|'.join(re.escape(s) for s in _SITE_ONLY) + r')[\s　]*'
)
# 一般站名後綴：要求至少一個前置空白（避免誤吃像「日々」結尾的合法標題）。
_SITE_SUFFIX_RE = re.compile(
    r'[\s　]+(?:' + '|'.join(re.escape(s) for s in _SITE_NON_PIPE) + r')$'
)
# 管線分隔站名後綴：前置空白可有可無（管線即分隔符）。
_SITE_PIPE_SUFFIX_RE = re.compile(
    r'[\s　]*(?:' + '|'.join(re.escape(s) for s in _SITE_PIPE_SUFFIX) + r')$'
)
# dash 系尾綴：「 - 站名」「 — 站名」等形式
_SITE_DASH_SUFFIX_RE = re.compile(r'[\s　]+[-—–][\s　]+.+$')
# 標籤：標題任何位置出現都去除
_TITLE_TAG_RE = re.compile(
    '(?:' + '|'.join(re.escape(s) for s in _TITLE_TAGS) + ')'
)


def extract_work_title(title: str) -> str:
    """從頁面標題中去除已知站名（前綴／後綴／管線分隔）、dash 尾綴與已知【...】標籤（任何位置），回傳作品名稱部分。"""
    t = _SITE_DASH_SUFFIX_RE.sub('', title)
    t = _SITE_PREFIX_RE.sub('', t)
    t = _SITE_SUFFIX_RE.sub('', t)
    t = _SITE_PIPE_SUFFIX_RE.sub('', t)
    t = _TITLE_TAG_RE.sub('', t)
    return t.strip(' 　\t')


# ── 作品名主體（去話數）──
# 話數模式：標題出現這些字樣即代表其後是「第幾話」而非作品名的一部分，
# 在最早出現處截斷即得作品名主體。網址讀取面板的標題按鈕（aa_url_fetch_qt
# 的 _normalize_title_for_filter）與自動翻譯的作品資料夾名共用此清單，
# 避免兩處的話數判定各自演化而走鐘。
TITLE_CHAPTER_RES = [
    re.compile(r'第\s*[0-9０-９〇零一二三四五六七八九十百千]+\s*話'),
    re.compile(r'その\s*[0-9０-９〇零一二三四五六七八九十百千]+'),
    re.compile(r'番外編\s*[0-9０-９〇零一二三四五六七八九十百千]*'),
    re.compile(r'後日談\s*[0-9０-９〇零一二三四五六七八九十百千]*'),
    re.compile(r'[0-9０-９]+\s*話'),
    # 尾端獨立數字：「作品名【原作】 1」——前面隔著空白或括號的尾數多半是話數
    #（極少數才是第幾部），黏在字後的不算（「ドラクエ3」是作品名的一部分）
    re.compile(r'(?<=[\s　】\]）)])[0-9０-９]+[\s　]*$'),
    # 序章：本身就是一話（「作品名　プロローグ」），作品名只到它前面
    re.compile(r'プロローグ'),
]
# 標題開頭／尾端的 tag 群（【...】／[...]）
_TITLE_LEAD_TAGS_RE = re.compile(r'^(?:[【\[][^】\]]*[】\]][\s　]*)+')
_TITLE_TAIL_TAGS_RE = re.compile(r'(?:[\s　]*[【\[][^】\]]*[】\]])+\s*$')
# 話數截斷後殘留在尾端的分隔符號（含全形）。刻意不含「？！」等語氣符號，
# 那是作品名的一部分（例：「ご注文はうさぎですか？」）。
# 長音「ー」只在前有空白時才算分隔符，否則是字的一部分（「ポケモンマスター」）。
_TITLE_TAIL_SEP_RE = re.compile(r'(?:[\s　\t\-–—・~〜:：,、。．,]|(?<=[\s　])ー)+$')
# 支線標記：話數截斷後殘留在尾端的「IF／外伝／番外編…」。
# **必須前有空白分隔**才視為標記，避免誤砍作品名內含這些字的情形
# （例：「やる夫の番外地」不該被砍成「やる夫の」）。
_SERIES_BRANCH_TAIL_RE = re.compile(
    r'[\s　]+(?:IF|If|if|ＩＦ|外伝|外編|番外編|番外|後日談|幕間|短編|SS|ＳＳ'
    r'|前編|後編|中編|続編|続)$'
)


def extract_series_folder_name(title: str) -> str:
    """把頁面標題收斂成「作品名主體」，供自動翻譯的作品資料夾名使用。

    與 ``extract_work_title`` 的差別：後者只去站名與標籤、**保留話數**，
    因此每話結果都不同（「…　第13話」「…　第14話」），不能拿來當資料夾名，
    否則一話一個資料夾。本函式在話數處截斷，使同作品各話收斂到同一個名字。

    處理順序：
      1. ``extract_work_title``（去站名／dash 尾綴／已知【...】標籤）
      2. 去開頭的 【...】／[...] tag 群
      3. 在第一個話數模式處截斷（第N話／そのN／番外編N／後日談N／N話／プロローグ）
      4. 去尾端的 tag 群與殘留分隔符號
      5. 去尾端支線標記（IF／外伝／番外編…，需前有空白分隔）——
         使 IF／番外編等支線與本篇歸入同一個資料夾
      6. 去前後空白（含全形）

    算不出名字（例如標題本身就只有話數）時回傳空字串，由呼叫端決定 fallback。

    >>> extract_series_folder_name('戦車は女の嗜み【ガルパン】 第1話 許せねぇ')
    '戦車は女の嗜み'
    >>> extract_series_folder_name('乙女ゲー世界はモブに厳しい世界です　IF　第13話')
    '乙女ゲー世界はモブに厳しい世界です'
    """
    if not title:
        return ''
    t = extract_work_title(title)
    t = _TITLE_LEAD_TAGS_RE.sub('', t)
    earliest = len(t)
    for pat in TITLE_CHAPTER_RES:
        m = pat.search(t)
        if m and m.start() < earliest:
            earliest = m.start()
    if earliest < len(t):
        t = t[:earliest]
    t = _TITLE_TAIL_TAGS_RE.sub('', t)
    t = _TITLE_TAIL_SEP_RE.sub('', t)
    # 支線標記可能連續出現（例：「…　IF　番外」），砍到不再變動為止
    while True:
        stripped = _SERIES_BRANCH_TAIL_RE.sub('', t)
        stripped = _TITLE_TAIL_SEP_RE.sub('', stripped)
        if stripped == t:
            break
        t = stripped
    return t.strip(' 　\t')


# ── 本篇話數（「從資料夾」找缺話用）──
_NUM_CLS = r'[0-9０-９]+'
_KANJI_NUM_CLS = r'[〇零一二三四五六七八九十百千]+'
# 這些字樣後面的編號不是本篇話數（「小話その１」「番外編3」「エピローグ2」「第2.5話」）
_SIDE_STORY_RE = re.compile(r'番外|外伝|後日談|小話|小ネタ|埋めネタ|短編|幕間|エピローグ|アフター|過去編|過去話'
                            r'|第\s*[0-9０-９]+[.．][0-9０-９]+\s*話')  # 第2.5話＝插話
# 依序嘗試，第一個命中者為準；最後兩條對應自動翻譯的檔名格式
# （手動模式「作品名_8」、同名衝突「作品名_4-2」，以及標題尾端「作品名 1」）
_MAIN_CHAPTER_RES = [
    re.compile(r'第\s*(' + _NUM_CLS + r')\s*話'),
    re.compile(r'第\s*(' + _KANJI_NUM_CLS + r')\s*話'),
    re.compile(r'[#＃]\s*(' + _NUM_CLS + r')'),
    re.compile(r'(?<![第0-9０-９])(' + _NUM_CLS + r')\s*話'),
    re.compile(r'その\s*(' + _NUM_CLS + r')'),
    re.compile(r'_(' + _NUM_CLS + r')(?:-\d+)?$'),
    re.compile(r'(?<=[\s　】\]）)])(' + _NUM_CLS + r')[\s　]*'
               r'(?:[（(【\[][^）)】\]]*[）)】\]][\s　]*)?$'),  # 「44 (完)」
]


def main_chapter_number(name: str) -> int | None:
    """從標題或檔名（不含副檔名）讀出本篇話數，番外／小話等支線與讀不到時回 None。

    >>> main_chapter_number('みんなで始める、ポケモンマスター　第１０話')
    10
    >>> main_chapter_number('やるやらは偽りの太陽に祈るようです_4-2')
    4
    >>> main_chapter_number('やる夫が異世界で前を向いて生きるようです　小話その１') is None
    True
    """
    if not name or _SIDE_STORY_RE.search(name):
        return None
    for pat in _MAIN_CHAPTER_RES:
        m = pat.search(name)
        if not m:
            continue
        s = m.group(1)
        if s[0] in '〇零一二三四五六七八九十百千':
            return _kanji_to_int(s)
        return int(s.translate(str.maketrans('０１２３４５６７８９', '0123456789')))
    return None
