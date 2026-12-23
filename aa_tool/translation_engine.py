import re
import unicodedata
from typing import TYPE_CHECKING

from .bubble_alignment import _MARKUP_RE, _make_padding
from .constants import BORDER_CHARS, DEFAULT_SYMBOL_REGEX
from .text_extraction import _BIDI_CONTROL_RE, _local_aa_density, aa_noise_ratio

if TYPE_CHECKING:
    from .font_measure import FontMeasurer


def _disp_width(text: str) -> int:
    """字串在 MS PGothic 等寬 AA 基準下的顯示寬度（半形=1、全形=2）。

    補空白對齊右側 AA 圖時必須以「顯示寬度」而非「字元數」計算 —— AA 圖
    周圍常混用半形空白(寬1)與全形空白(寬2)，半形片假名、ASCII 也是寬1；
    以字元數計會在這些字元上累積誤差，使右側 AA 圖填得歪掉。
    """
    return sum(2 if unicodedata.east_asian_width(c) in ('F', 'W') else 1
               for c in text)


def _make_pad(width: int) -> str:
    """組出剛好 `width` 個半形寬度的填白：全形空白(2) ＋ 視需要一個半形空白(1)。"""
    if width <= 0:
        return ''
    return '　' * (width // 2) + (' ' if width % 2 else '')


# 用 backtick 作為「保留外圍空白」的分隔符。選 backtick 是因為：
#   1) 鍵盤可直接打（左上角／Shift+@）
#   2) CJK 內文與一般日中翻譯內容幾乎不會出現
#   3) 與雙引號 `"` 比，內文中誤觸機率更低（少數作品會用半形 `"`）
_GLOSSARY_QUOTE = '`'

# 拆分標記：術語行中的 \X（X 為任意字元）表示「以 X 為分隔符拆成多條子條目」。
# 例：ライザリン\・シュタウト=萊莎琳\・斯托特 → ライザリン=萊莎琳、シュタウト=斯托特
_SPLIT_MARKER_RE = re.compile(r'\\(.)')


def decode_glossary_term(s: str) -> str:
    """解析術語表的單一 key 或 value。

    - 預設：剝除外圍空白（兼容舊行為；例如 `Hello = World` 會被解為 `Hello` 與 `World`）。
    - 若用 backtick 包覆（`` `...` ``），其內的空白完全保留，backtick 本身會被剝除。
      用於需要把前後空白也納入比對/取代的場合，例：

        ``` ` は？`=` 蛤？` ```        → key=` は？`, value=` 蛤？`
        ``` ` Trooper `=Trooper ```   → key=` Trooper `, value=`Trooper`

    - 內部空白不論有沒有包 backtick 都會保留（`Hello World=哈囉 世界` 一直都正常）。
    """
    s = s.strip()
    if len(s) >= 2 and s[0] == _GLOSSARY_QUOTE and s[-1] == _GLOSSARY_QUOTE:
        return s[1:-1]
    return s


def encode_glossary_term(s: str) -> str:
    """把術語 key 或 value 寫回術語表字串時使用。

    若字串外圍有空白（或為空字串），用 backtick 包覆以利下次正確解析回原值；
    否則原樣回傳，避免不必要的視覺雜訊。
    """
    if s == '' or s != s.strip():
        return f'{_GLOSSARY_QUOTE}{s}{_GLOSSARY_QUOTE}'
    return s


def expand_glossary_entry(key: str, value: str) -> list[tuple[str, str]]:
    """若 key 含 \\X 標記，以 X 為分隔符將 key/value 各自切割並配對成多條子條目。

    兩側切割數量必須相等，否則視為普通單條條目回傳。
    例：('ライザリン\\・シュタウト', '萊莎琳\\・斯托特')
        → [('ライザリン', '萊莎琳'), ('シュタウト', '斯托特')]
    """
    m = _SPLIT_MARKER_RE.search(key)
    if not m:
        return [(key, value)]
    marker = '\\' + m.group(1)
    key_parts = [p.strip() for p in key.split(marker)]
    val_parts = [p.strip() for p in value.split(marker)]
    if len(key_parts) != len(val_parts) or len(key_parts) < 2:
        return [(key, value)]
    return [(k, v) for k, v in zip(key_parts, val_parts) if k]


# 平假名 (U+3041..U+3096) 與片假名 (U+30A1..U+30F6) 在 Unicode 中一一對應，
# 差距固定為 0x60；長音符號 ー(U+30FC) 等不在此範圍內者原樣保留。
_HIRA_LO, _HIRA_HI = 0x3041, 0x3096
_KATA_LO, _KATA_HI = 0x30A1, 0x30F6
_KANA_OFFSET = _KATA_LO - _HIRA_LO  # 0x60


def _to_katakana(text: str) -> str:
    """把字串中的平假名轉成片假名，其餘字元（片假名、漢字、長音 ー、英數等）原樣保留。

    例：'らいざ' → 'ライザ'（'ライザ' 則原樣不動）。

    **只做平假名→片假名單向**：假名折疊若反向生成平假名 key（`キョウ` → `きょう`），
    在日文句子裡碰撞率極高 —— `きょう` 會咬到 `はんきょう`（反響）的尾巴，而平假名
    是助詞與送り仮名的組成字元、沒有可靠詞界可供防守（片假名連續串本身就是詞界，
    故正向安全，另有 `_is_kana_fragment_hit` 把關）。原文真的把名字寫成平假名
    時，請在術語表另加一條明確條目。
    """
    out = []
    for ch in text:
        code = ord(ch)
        if _HIRA_LO <= code <= _HIRA_HI:
            out.append(chr(code + _KANA_OFFSET))
        else:
            out.append(ch)
    return ''.join(out)


def parse_glossary(glossary_str: str, *, kana_fold: bool = False) -> dict[str, str]:
    """將 '日文=中文' 格式的術語表字串解析為 dict。

    Key 與 value 透過 `decode_glossary_term` 處理：預設剝外圍空白，
    若用 `"..."` 包覆則完整保留外圍空白（內部空白一律保留）。

    `kana_fold=True` 時，對每條術語額外產生「key 的平假名轉成片假名」的變體
    （例：`らいざ=萊莎` 會同時產生 `ライザ=萊莎`），使原文寫成片假名時也能命中
    同一個替換。**只做平假名→片假名單向**，理由見 `_to_katakana`。
    變體只在不與既有明確條目衝突時加入（明確條目優先）。
    """
    glossary: dict[str, str] = {}
    for line in glossary_str.split('\n'):
        parts = line.split('=', 1)
        if len(parts) == 2:
            key = decode_glossary_term(parts[0])
            if key:
                val = decode_glossary_term(parts[1])
                for k, v in expand_glossary_entry(key, val):
                    if k:
                        glossary[k] = v
    if kana_fold:
        for k, v in list(glossary.items()):
            folded = _to_katakana(k)
            if folded != k and folded not in glossary:
                glossary[folded] = v
    return glossary


# 「右側 AA 圖偵測」判定門檻：被替換原文右側剩餘字串（已剝掉緊接的收尾括號與
# 空白）去空白後，AA 噪聲字元佔比 >= 此值即視為「右側擋著 AA 圖」需要補空白
# （沿用實驗提取演算法的 AA 噪聲定義，見 text_extraction.aa_noise_ratio）。
_RIGHT_AA_NOISE_THRESHOLD = 0.34
# 緊接在被替換文字之後的「對話／括號收尾」字元 — 屬於文字本身的尾巴而非右側
# 的 AA 圖（否則「　　「こんにちは」」這種以 `」` 結尾的對話行會被誤判）。
_TRAILING_CLOSERS = set('」』）)】〕〉》｝}］]｣')

# 純橫線字元（分隔線／表格線）。一整段非空白內容若只由這些字元組成，是排版
# 用的分隔線而非 AA 圖，不應觸發右側補空白（例：`─── `）。
_HORIZONTAL_RULE_CHARS = set('─━═╌╍┄┅┈┉╴╶╾╼-－‐‑‒–—―')

# 右側殘留「假名文字」判定允許夾雜的括號（擬聲詞常加括號，如「（ﾅﾃﾞﾅﾃﾞ）」）。
_KANA_TAIL_BRACKETS = set('（）()「」『』【】〈〉《》｛｝{}［］[]｢｣')
# 疊字符號在 AA 圖裡幾乎都是筆畫（如 `ヽ`、`ゝ`），不當假名文字。
_KANA_ITERATION_MARKS = set('ヽヾゝゞ')


def _tail_is_kana_text(tail: str) -> bool:
    """右側殘留 `tail` 是否整段都是「假名文字」（可能含括號／空白）。

    用於把擬聲詞等右側文字（如「（ﾅﾃﾞﾅﾃﾞ」「（ﾆﾔﾘ）」）與 AA 圖區分開：每個非空白
    字元都是平假名／片假名／半形片假名（可夾雜括號）即視為文字而非 AA —— 即使
    其中某些半形片假名（如 `ﾘ`/`ﾊ`/`ｿ`）同時被列在 AA 裝飾符號集，全為假名時仍
    當文字。至少含一個假名才成立（純括號不算）。
    """
    seen_kana = False
    for ch in tail:
        if ch in (' ', '　') or ch in _KANA_TAIL_BRACKETS:
            continue
        if ch in _KANA_ITERATION_MARKS:
            return False
        cp = ord(ch)
        is_kana = (0x3040 <= cp <= 0x309F      # 平假名（含小書假名）
                   or 0x30A0 <= cp <= 0x30FF   # 片假名（含小書、長音 ー、・）
                   or 0xFF66 <= cp <= 0xFF9F)  # 半形片假名（含濁點 ﾞ ﾟ）
        if not is_kana:
            return False
        seen_kana = True
    return seen_kana


def _right_side_has_aa(
    rest: str,
    pad_right_aa: bool,
    symbol_regex: 're.Pattern | None',
) -> bool:
    """判斷某行被替換原文右側的剩餘字串 `rest` 是否「擋著 AA 圖」需要補空白。

    - 一律：`rest` 含對話框邊框字元（`BORDER_CHARS`）→ True（向後相容既有行為，
      無論實驗開關是否開啟）。
    - 額外（`pad_right_aa=True` 且提供 `symbol_regex` 時）：先跳過緊接的收尾
      括號（`_TRAILING_CLOSERS`）與空白，剩下的內容以 `aa_noise_ratio` 評估，
      去空白後 AA 噪聲比例 >= `_RIGHT_AA_NOISE_THRESHOLD` → True。
    """
    if any(c in rest for c in BORDER_CHARS):
        return True
    if not pad_right_aa or symbol_regex is None:
        return False
    i = 0
    n = len(rest)
    while i < n and (rest[i] in _TRAILING_CLOSERS or rest[i] in (' ', '　')):
        i += 1
    tail = rest[i:]
    if not tail:
        return False
    # 純橫線分隔線（如 `─── `）不算 AA 圖：去空白後若只剩橫線字元，不補空白。
    tail_nospace = [c for c in tail if c not in (' ', '　')]
    if tail_nospace and all(c in _HORIZONTAL_RULE_CHARS for c in tail_nospace):
        return False
    # 右側若整段都是假名文字（擬聲詞等，可能含括號，如「（ﾅﾃﾞﾅﾃﾞ」）→ 視為文字
    # 而非 AA，不補空白。
    if _tail_is_kana_text(tail):
        return False
    return aa_noise_ratio(tail, symbol_regex) >= _RIGHT_AA_NOISE_THRESHOLD


def _replace_with_padding(
    line: str,
    original: str,
    translated: str,
    padded_translated: str,
    pad_right_aa: bool = False,
    symbol_regex: 're.Pattern | None' = None,
    width_diff: int = 0,
) -> str:
    """在一行中執行替換，依右側是否擋著 AA 圖判斷補空白或消空白。

    `width_diff` 為「原文顯示寬度 − 譯文顯示寬度」（半形=1、全形=2）：
    - `width_diff > 0`（譯文較窄）：右側擋著 AA 圖時，於譯文後補等寬空白
      （用 `padded_translated`），把右側 AA 圖推回原欄位。
    - `width_diff < 0`（譯文較寬，且 `pad_right_aa=True`）：右側擋著 AA 圖時，
      跳過並保留緊接的收尾括號後，依「顯示寬度」吃掉右側空白共 `-width_diff`
      寬；若最後吃到全形空白而吃過頭，補回多吃的半形寬度，使 AA 圖維持原欄位。
    """
    if original not in line:
        return line
    try:
        pattern = re.compile(re.escape(original))
        result: list[str] = []
        pos = 0
        for m in pattern.finditer(line):
            result.append(line[pos:m.start()])
            rest = line[m.end():]
            has_aa = _right_side_has_aa(rest, pad_right_aa, symbol_regex)
            if has_aa and width_diff > 0:
                # 譯文較窄：補等寬空白
                result.append(padded_translated)
                pos = m.end()
            elif has_aa and width_diff < 0 and pad_right_aa:
                # 譯文較寬：依顯示寬度吃掉右側空白（實驗性，僅 pad_right_aa 啟用時）
                result.append(translated)
                k = m.end()
                # 先保留緊接的收尾括號（屬於文字尾巴，不可吃）
                while k < len(line) and line[k] in _TRAILING_CLOSERS:
                    k += 1
                result.append(line[m.end():k])
                # 依顯示寬度吃掉右側空白共 -width_diff 寬（全形記 2、半形記 1）
                want = -width_diff
                eaten = 0
                while eaten < want and k < len(line) and line[k] in ('　', ' '):
                    eaten += 2 if line[k] == '　' else 1
                    k += 1
                # 吃過頭（最後吃到全形空白）→ 補回多吃的半形寬度
                if eaten > want:
                    result.append(_make_pad(eaten - want))
                pos = k
            else:
                result.append(translated)
                pos = m.end()
        result.append(line[pos:])
        return ''.join(result)
    except Exception:
        return line.replace(original, translated)


# ════════════════════════════════════════════════════════════════
#  右側 AA 對齊（像素版）：pad_right_aa 開啟且有量測器時使用
# ════════════════════════════════════════════════════════════════
#
# 以存檔字型（MS PGothic 16px）的實際像素寬重排空白：全形空白 11px、半形 5px、
# 漢字 16px、假名 11～15px，用「全形=2、半形=1」估算會讓每行差上數 px 到十幾 px。
#
# 一行切成「段落（被翻譯的文字）＋段落之間的間隔」。間隔裡若有可見內容且與段落
# 隔著空白，就是「錨點」（多半是 AA 圖或喊叫框的邊），重排後必須留在原本的 x：
#   1. 只改錨點前那段空白的寬度，讓錨點回到原位。
#   2. 譯文太長、空白吃到只剩 `min(原空白, 一個全形空白)` 仍不夠 → 把文字往左移，
#      吃掉文字左邊的空白。同一段對話（相鄰行、起點 x 相近）一起移同樣的量，
#      台詞左緣才不會參差。
#   3. 左移也不夠 → 錨點前空白再吃到 0；仍不夠時錨點只好往右偏。

_SPACE_CHARS = ' 　'
# 段落之後仍屬「文字尾巴」的字元：收尾括號，以及提取沒帶進段落的句末驚嘆／問號、刪節號。
_TEXT_TAIL_CHARS = _TRAILING_CLOSERS | set('!?！？…‥･・')
# 段落之前仍屬「文字開頭」的字元：開頭括號（提取常不把它帶進段落）。左移時跟著文字走。
_TEXT_HEAD_CHARS = set('「『（(【〔〈《｛{［[｢')
# 同一段對話的相鄰行，文字起點的 x 容許差距（以全形空白寬為單位；續行常縮排一個「或全形空白）
_BLOCK_X_TOLERANCE = 1.5
# 同一段對話中間最多可夾幾行「文字所在區域全空白」的 AA 行（台詞閃避 AA 圖時常見）
_BLOCK_MAX_SKIP = 2


def _visible(text: str) -> str:
    """去掉上色／隱藏標記後實際顯示的文字。"""
    return _MARKUP_RE.sub('', text) if '<' in text else text


def _split_after_segment(gap: str) -> tuple[str, str, str]:
    """把段落右側的間隔切成 (lead, ws, rest)。

    lead＝緊接的文字尾巴（收尾括號、句末符號）與標記；ws＝之後的連續空白（可夾標記）；
    rest＝其餘（錨點內容，直到下一段落或行尾）。
    """
    i, n = 0, len(gap)
    while i < n:
        tag = _MARKUP_RE.match(gap, i)
        if tag:
            i = tag.end()
        elif gap[i] in _TEXT_TAIL_CHARS:
            i += 1
        else:
            break
    j = i
    while j < n:
        tag = _MARKUP_RE.match(gap, j)
        if tag:
            j = tag.end()
        elif gap[j] in _SPACE_CHARS:
            j += 1
        else:
            break
    return gap[:i], gap[i:j], gap[j:]


def _split_trailing_space(piece: str) -> tuple[str, str, str]:
    """段落左邊的 `piece` → (head, trailing, opener)。

    opener＝緊貼段落的開頭括號（屬於文字）；trailing＝其前的連續空白（可夾標記），
    即文字左移時可以吃的部分；head＝其餘（行首內容或左側 AA）。
    """
    marks: list[tuple[int, int, str]] = []  # 可見字元 (起點, 終點, 字元)
    i, n = 0, len(piece)
    while i < n:
        tag = _MARKUP_RE.match(piece, i)
        if tag:
            i = tag.end()
            continue
        marks.append((i, i + 1, piece[i]))
        i += 1
    k = len(marks)
    while k and marks[k - 1][2] in _TEXT_HEAD_CHARS:
        k -= 1
    open_at = marks[k][0] if k < len(marks) else n
    j = k
    while j and marks[j - 1][2] in _SPACE_CHARS:
        j -= 1
    cut = marks[j - 1][1] if j else 0
    return piece[:cut], piece[cut:open_at], piece[open_at:]


def _respace(region: str, pad: str) -> str:
    """把只含空白與標記的 `region` 中的空白換成 `pad`；標記原樣保留，
    `pad` 放在第一個空白原本的位置（沒有空白就放最後）。"""
    out: list[str] = []
    placed = False
    i, n = 0, len(region)
    while i < n:
        tag = _MARKUP_RE.match(region, i)
        if tag:
            out.append(tag.group())
            i = tag.end()
            continue
        if not placed:
            out.append(pad)
            placed = True
        i += 1
    if not placed:
        out.append(pad)
    return ''.join(out)


def _make_left_padding(width: float, minimum: float, m: 'FontMeasurer') -> str:
    """文字左移後左邊的填白：不超過 `width` 的最寬組合，且不產生相鄰半形空白
    （貼到留言板會被壓成一格）。寬度不必精確——右側錨點的填白會補回差距；
    湊不到 `minimum` 以上時改用最接近 `width` 的組合。"""
    full, half = m.measure('　'), m.measure(' ')
    best = (-1.0, 0, 0)
    for n_half in range(11):
        n_full = int((width - n_half * half) // full)
        if n_full < n_half:
            break
        w = n_full * full + n_half * half
        if w > best[0]:
            best = (w, n_full, n_half)
    w, n_full, n_half = best
    if w < minimum:
        return _make_padding(width, m)
    return '　 ' * n_half + '　' * (n_full - n_half)


def _is_layout_anchor(ws: str, rest: str,
                      symbol_regex: 're.Pattern | None') -> bool:
    """段落右側的 `rest` 是否要固定在原本的 x（見本節說明）。

    - 含對話框邊框字元（`BORDER_CHARS`）→ 是。
    - 純橫線分隔線、整段假名文字（擬聲詞）→ 否。
    - 與段落隔著空白 → 是（AA 圖、喊叫框的邊、擬聲詞以外的旁白都留在原位）。
    - 緊貼段落 → 只有像 AA 圖（`aa_noise_ratio` 達門檻）才是；否則多半是被切開
      的同一句話（如 `」`、`!?」`）。
    """
    vis = _visible(rest)
    if not vis.strip(_SPACE_CHARS):
        return False
    if any(c in vis for c in BORDER_CHARS):
        return True
    nospace = [c for c in vis if c not in _SPACE_CHARS]
    if all(c in _HORIZONTAL_RULE_CHARS for c in nospace):
        return False
    if _tail_is_kana_text(vis):
        return False
    if _visible(ws):
        return True
    return (symbol_regex is not None
            and aa_noise_ratio(vis, symbol_regex) >= _RIGHT_AA_NOISE_THRESHOLD)


def _plan_line_layout(line: str, items: list[tuple[str, str]], width,
                      full: float, symbol_regex: 're.Pattern | None'):
    """規劃一行的重排。`items` 為依 segment 順序的 (原文, 譯文)。

    回傳 dict（gaps、譯文、各 run 的錨點與所需左移量），段落無法依序定位時回傳 None。
    run＝兩個錨點之間的一組段落；每個 run 的文字可以吃左邊的空白往左移。
    """
    spans: list[tuple[int, int]] = []
    pos = 0
    for orig, _ in items:
        k = line.find(orig, pos)
        if k < 0:
            return None
        spans.append((k, k + len(orig)))
        pos = k + len(orig)
    n = len(items)
    gaps = ([line[:spans[0][0]]]
            + [line[spans[i][1]:spans[i + 1][0]] for i in range(n - 1)]
            + [line[spans[-1][1]:]])
    trans = [t for _, t in items]

    runs: list[dict] = []
    start = 0
    for i in range(n):
        lead, ws, rest = _split_after_segment(gaps[i + 1])
        anchored = _is_layout_anchor(ws, rest, symbol_regex)
        if not anchored and i < n - 1:
            continue
        run: dict = {'a': start, 'b': i, 'anchor': None, 'need': 0.0}
        # 文字左邊可吃的空白：行首的空白可吃光；左邊有 AA／前一個錨點時至少留
        # min(原空白, 一個全形空白)，避免文字貼上去。
        before = gaps[0] if start == 0 else runs[-1]['anchor'][2]
        head, trailing, _opener = _split_trailing_space(before)
        trailing_w = width(trailing)
        keep = (min(trailing_w, full)
                if _visible(head).strip(_SPACE_CHARS) else 0.0)
        run['slack'] = trailing_w - keep
        run['keep'] = keep
        run['x'] = width(line[:spans[start][0]])
        if anchored:
            run['anchor'] = (lead, ws, rest)
            run['x_anchor'] = width(line[:spans[i][1]] + lead + ws)
            body = ''.join(trans[k] + (gaps[k + 1] if k < i else '')
                           for k in range(start, i + 1))
            room = run['x_anchor'] - width(lead) - run['x'] - width(body)
            run['need'] = max(0.0, min(width(ws), full) - room)
        runs.append(run)
        start = i + 1
    return {'gaps': gaps, 'trans': trans, 'runs': runs}


def _render_line_layout(plan: dict, shifts: list[float], width,
                        m: 'FontMeasurer') -> str:
    """依 `_plan_line_layout` 的規劃與各 run 的左移量組出新的一行。"""
    gaps, trans, runs = plan['gaps'], plan['trans'], plan['runs']
    out = ''
    before = gaps[0]
    for run, shift in zip(runs, shifts):
        if shift > 0:
            head, trailing, opener = _split_trailing_space(before)
            pad = _make_left_padding(width(trailing) - shift, run['keep'], m)
            before = head + _respace(trailing, pad) + opener
        out += before
        a, b = run['a'], run['b']
        for k in range(a, b + 1):
            out += trans[k]
            if k < b:
                out += gaps[k + 1]
        if run['anchor'] is None:
            out += gaps[b + 1]
            before = ''
            continue
        lead, ws, rest = run['anchor']
        out += lead
        target = run['x_anchor'] - width(out)
        out += _respace(ws, _make_padding(target, m) if target > 0 else '')
        before = rest
    return out + before


def _layout_translated_lines(
    source_lines: list[str],
    orig_map: dict[str, str],
    final_map: dict[str, str],
    m: 'FontMeasurer',
    symbol_regex: 're.Pattern | None',
) -> set[int]:
    """以像素寬重排有譯文的每一行（直接改寫 `source_lines`），回傳處理過的行索引。

    段落無法依序定位的行不處理，由呼叫端走逐條替換。
    """
    def width(text: str) -> float:
        return m.measure(_visible(text))

    full = m.measure('　')
    by_line: dict[int, list[tuple[int, str]]] = {}
    for k, orig in orig_map.items():
        if not orig:
            continue
        try:
            ln_s, sg_s = k.split('-', 1)
            idx, sg = int(ln_s) - 1, int(sg_s)
        except (ValueError, IndexError):
            continue
        if 0 <= idx < len(source_lines):
            by_line.setdefault(idx, []).append((sg, k))

    plans: dict[int, dict] = {}
    for idx, segs in by_line.items():
        if not any(k in final_map for _, k in segs):
            continue
        segs.sort()
        items = [(orig_map[k], final_map.get(k, orig_map[k])) for _, k in segs]
        plan = _plan_line_layout(source_lines[idx], items, width, full,
                                 symbol_regex)
        if plan is not None:
            plans[idx] = plan

    # 每行第一個 run 的左移量以「同一段對話」為單位決定：相鄰行、文字起點相近。
    # 全段一起移「最需要的那行」的量（受全段最小可移量限制），不夠的行再各自多移。
    first_shift: dict[int, float] = {}
    block: list[int] = []

    def flush() -> None:
        if not block:
            return
        heads = [plans[i]['runs'][0] for i in block]
        common = min(max(r['need'] for r in heads),
                     min(r['slack'] for r in heads))
        for i, r in zip(block, heads):
            first_shift[i] = max(common, min(r['need'], r['slack']))
        block.clear()

    def same_block(prev: int, idx: int) -> bool:
        x_prev = plans[prev]['runs'][0]['x']
        x = plans[idx]['runs'][0]['x']
        if abs(x - x_prev) > full * _BLOCK_X_TOLERANCE:
            return False
        if idx - prev - 1 > _BLOCK_MAX_SKIP:
            return False
        # 中間夾的行：沒有提取段落、有可見內容，且文字所在的區域是空白
        for j in range(prev + 1, idx):
            line = _visible(source_lines[j])
            body = line.lstrip(_SPACE_CHARS)
            if j in by_line or not body:
                return False
            if width(line[:len(line) - len(body)]) < min(x, x_prev) - full:
                return False
        return True

    for idx in sorted(plans):
        if block and not same_block(block[-1], idx):
            flush()
        block.append(idx)
    flush()

    for idx, plan in plans.items():
        shifts = [first_shift.get(idx, 0.0)] + [
            min(r['need'], r['slack']) for r in plan['runs'][1:]]
        source_lines[idx] = _render_line_layout(plan, shifts, width, m)
    return set(plans)


# 全形＋半形片假名（含長音 ー）；用於 glossary_avoid_aa 的「緊鄰片假名」判定。
_KATAKANA_RE = re.compile(r'[ァ-ヺ・ー゠ｦ-ﾟ]')
# 片假名分隔符（中黑點 U+30FB、雙連字號 U+30A0）。判定「緊鄰片假名碎片」時，相鄰字
# 若是分隔符須看其「外側」那個字：
#   * 外側也是片假名 → 分隔符是**複合名連接符**（如 `ジオン・ズム・ダイクン`），命中段
#     是長片假名複合名的碎片 → 算碎片證據、保留原文不替換。
#   * 外側非片假名／行首行尾 → 分隔符是**項目符號**（如 `・オーガス`），後面是完整詞
#     → 不算碎片、應正常替換。
# 長音 `ー` 屬詞內字元、不列入分隔符（前/後接 `ー` 一律算碎片證據）。
_KATAKANA_SEPARATORS = frozenset('・゠')
# 平假名（長音 `ー` 屬 `_KATAKANA_RE`，不重複列入）。
_HIRAGANA_RE = re.compile(r'[ぁ-ゖ]')
# 整條 key 是否「全部由假名構成」（平／片假名、長音、分隔符）。只有全假名 key 才做
# 「同類假名緊鄰」的碎片判定：含漢字／英數的 key（`やる夫`、`怒り`）本身已是可靠
# 詞單位，其邊界與相鄰假名之間是文字種類的交界，不該當成硬切碎片。
_ALL_KANA_RE = re.compile(r'^[ぁ-ゖァ-ヺ・ー゠ｦ-ﾟ]+$')
# 假名形式的敬稱 — 名字後接這些時不算「誤切更長假名詞」，不應排除套用。
_KANA_HONORIFICS = ('サン', 'チャン', 'クン', 'サマ', 'タン', 'ニキ', 'ネキ',
                    'さん', 'ちゃん', 'くん', 'さま', 'たん', 'にき', 'ねき')
# glossary_avoid_aa：命中位置左右視窗 AA 噪聲密度 >= 此值 → 視為落在 AA 圖上。
_GLOSSARY_AA_DENSITY_TH = 0.5
# glossary_avoid_aa 規則 C：命中緊鄰「相同裝飾標點」連續 >= 此長度的 run → 視為 AA。
_GLOSSARY_DECO_RUN_MIN = 3
# 可正當連續重複、不應視為 AA 裝飾的文字標點（省略號／破折號／長音／句讀點／
# 對話括號等）。這些之外、非假名漢字英數的標點若連成 run，才當作 AA 裝飾線。
_GLOSSARY_DECO_RUN_EXCLUDE = set('…‥―—–－‐ー・〜～。、，,．.！!？?「」『』（）()')


def _is_deco_run_char(ch: str) -> bool:
    """判斷 `ch` 是否屬「AA 裝飾標點」：非文字本體（假名／漢字／英數）、非空白，
    且不在 `_GLOSSARY_DECO_RUN_EXCLUDE`（可正當重複的句讀／破折號等）內。

    典型如半形/全形分號 `;`／`；`、底線 `_` 等 —— 這些不在 symbol_regex 與
    AA 標點集內，連續重複時是 AA 裝飾線，卻會稀釋 `_local_aa_density` 的密度。
    """
    if ch.isalnum() or ch.isspace():
        return False
    return ch not in _GLOSSARY_DECO_RUN_EXCLUDE


def _glossary_hit_flanked_by_deco_run(line: str, start: int, end: int) -> bool:
    """命中位置左側或右側是否緊鄰 `>= _GLOSSARY_DECO_RUN_MIN` 個相同裝飾標點。

    例：`;;;;;;ノイ` 中 `ノイ` 左鄰 6 個 `;` → True（分號是 AA 裝飾線，但不被
    `_local_aa_density` 計入噪聲，會把密度稀釋到門檻以下而漏判）。
    """
    if start > 0 and _is_deco_run_char(line[start - 1]):
        ch = line[start - 1]
        cnt = 0
        i = start - 1
        while i >= 0 and line[i] == ch:
            cnt += 1
            i -= 1
        if cnt >= _GLOSSARY_DECO_RUN_MIN:
            return True
    if end < len(line) and _is_deco_run_char(line[end]):
        ch = line[end]
        cnt = 0
        i = end
        while i < len(line) and line[i] == ch:
            cnt += 1
            i += 1
        if cnt >= _GLOSSARY_DECO_RUN_MIN:
            return True
    return False


def _kana_class(ch: str) -> 'str | None':
    """字元的假名種類：`'H'`＝平假名、`'K'`＝片假名（含長音 `ー`、半形片假名、
    分隔符 `・゠`），其餘（漢字／英數／標點／空白）為 `None`。
    """
    if _HIRAGANA_RE.match(ch):
        return 'H'
    if _KATAKANA_RE.match(ch):
        return 'K'
    return None


def _is_kana_fragment_hit(
        line: str, start: int, end: int, key: str,
        covered: 'frozenset[int] | None' = None) -> bool:
    """判斷術語表這次命中是否疑似「把更長的假名詞硬切成術語碎片」。

    判定對象與比對的假名種類：
      * **全假名 key**（`_ALL_KANA_RE`，如 `エリ`／`えり`）：拿 key **自身該側邊界
        字元的假名種類**去比對緊鄰字 —— 左鄰與 key 第一字同類、或右鄰與 key 最後
        一字同類 → 視為碎片（如 `ちゅうがえり` 中的 `えり`，左鄰 `が` 同為平假名；
        `エリクサー` 中的 `エリ`，右鄰 `ク` 同為片假名）。
      * **含漢字／英數的混合 key**（如 `ポケモン図鑑`）：沿用舊行為，只在 key 含片
        假名時、以片假名比對兩側。`やる夫`／`怒り` 這類無片假名的混合 key 不判定 ——
        它們本身已是可靠詞單位，`やる夫が` 的 `夫`→`が` 是文字種類交界而非詞中切斷。

    例外（不算碎片、應正常替換）：
      * 後方緊接假名敬稱（`_KANA_HONORIFICS`：`サン`／`さん`／`ちゃん` 等）。
      * 左鄰恰為屬格助詞 `の` 且 `の` 之前不是平假名（見 `_left_flank_is_genitive_no`）
        —— AA 故事的招式格式 `【アリスのはなふぶき！！】` 屬此類。
      * 相鄰字是分隔符 `・゠`（`_KATAKANA_SEPARATORS`）而其外側非同類假名（項目符號
        `・オーガス`；外側同類時才是複合名連接符，如 `ジオン・ズム・ダイクン`）。
      * `covered` 有值且整段同類假名 run 被本輪術語蓋滿（見 `_kana_run_fully_covered`）。

    `covered`：本行所有術語命中範圍的字元位置集合（由呼叫端預先算好）。
    """
    if _ALL_KANA_RE.match(key):
        cls_left, cls_right = _kana_class(key[0]), _kana_class(key[-1])
    elif _KATAKANA_RE.search(key):
        cls_left = cls_right = 'K'
    else:
        return False
    if covered is not None and _kana_run_fully_covered(
            line, start, end, covered, cls_left, cls_right):
        return False
    if (_kana_flank_is_fragment(line, start - 1, -1, cls_left)
            and not _left_flank_is_genitive_no(line, start)):
        return True
    # 後方緊接假名敬稱（`タロウサン`／`ささらさん` 等）屬「名字＋敬稱」，不算碎片。
    tail = line[end:end + 4]
    if any(tail.startswith(h) for h in _KANA_HONORIFICS):
        return False
    return _kana_flank_is_fragment(line, end, +1, cls_right)


def _left_flank_is_genitive_no(line: str, start: int) -> bool:
    """命中左鄰是否為「屬格助詞 `の`」：該字為 `の`，且其再左邊不是平假名。

    `の` 前面是漢字／片假名／標點／行首時，`の` 是把前後接成「A 的 B」的助詞，
    命中段自成一詞 —— AA 故事的招式行 `【アリスのはなふぶき！！】`、
    `【篠ノ之束のみきり！！】` 皆屬此類，應正常替換。
    反之 `の` 前面也是平假名時（`へそのいわ`、`きのこのほうし`），整串是一個平假名
    複合詞，命中段仍是碎片。
    """
    if start < 1 or line[start - 1] != 'の':
        return False
    return start < 2 or _kana_class(line[start - 2]) != 'H'


def _kana_run_fully_covered(
        line: str, start: int, end: int, covered: 'frozenset[int]',
        cls_left: 'str | None', cls_right: 'str | None') -> bool:
    """命中 `[start, end)` 兩側「與該側同類的連續假名」是否都被本行同輪的術語
    命中（`covered`）覆蓋。

    只看緊鄰一格並不足夠：`『エリクサー』` 裡 `エリ`（`えり=繪里` 的假名折疊
    變體）右鄰的 `ク` 雖然屬於另一術語 `クサ` 的命中，但整段 `エリクサー` 還
    剩 `ー` 沒有任何術語覆蓋 —— 這種「半覆蓋」不是兩術語合起來蓋滿一個假名
    詞，仍屬硬切碎片，應保留原文。
    分隔符 `・゠` 是連接符號、不要求被術語覆蓋（`ハクタイ・ジム` 仍算完整覆蓋）。
    """
    i = start - 1
    while i >= 0 and (_kana_class(line[i]) == cls_left
                      or line[i] in _KATAKANA_SEPARATORS):
        if i not in covered and line[i] not in _KATAKANA_SEPARATORS:
            return False
        i -= 1
    j = end
    while j < len(line) and (_kana_class(line[j]) == cls_right
                             or line[j] in _KATAKANA_SEPARATORS):
        if j not in covered and line[j] not in _KATAKANA_SEPARATORS:
            return False
        j += 1
    return True


def _kana_flank_is_fragment(line: str, pos: int, step: int,
                            cls: 'str | None') -> bool:
    """命中某一側緊鄰字（位於 `pos`，往 `step`＝-1 左／+1 右方向）是否構成
    「假名碎片」證據：該字與 `cls`（key 該側邊界字元的假名種類）同類即成立。
    分隔符 `・゠` 須看再往外一格（`pos + step`）是否為同類假名（複合名連接符才算
    碎片；項目符號的行首行尾外側則不算）。
    """
    if cls is None or pos < 0 or pos >= len(line):
        return False
    ch = line[pos]
    if ch in _KATAKANA_SEPARATORS:
        outer_pos = pos + step
        if outer_pos < 0 or outer_pos >= len(line):
            return False
        outer = line[outer_pos]
        return (outer not in _KATAKANA_SEPARATORS
                and _kana_class(outer) == cls)
    return _kana_class(ch) == cls


def _glossary_hit_on_aa(line: str, start: int, end: int, key: str,
                        symbol_regex: 're.Pattern',
                        covered: 'frozenset[int] | None' = None) -> bool:
    """判斷術語表的這次命中位置是否疑似落在 AA 圖上（experimental）。

    規則 A — 周圍 AA 噪聲密度：命中位置左右視窗（`_local_aa_density`）的 AA
      噪聲密度 >= `_GLOSSARY_AA_DENSITY_TH` → 視為 AA 圖（例：`::::アム::::`
      中的 `アム`，周圍全是 `:` 等 AA 字元）。
    規則 B — 緊鄰同類假名：見 `_is_kana_fragment_hit`（疑似把更長的假名詞硬切
      成術語碎片；平／片假名皆判定，以 key 該側邊界字元的假名種類比對）。
      `covered` 為本行所有命中範圍的位置集合，整段同類假名 run 若被蓋滿則不觸發。
    規則 C — 緊鄰裝飾標點 run：見 `_glossary_hit_flanked_by_deco_run`（命中左/右
      緊鄰 `;;;;` 這類連續重複裝飾標點，屬 AA 裝飾線但不被密度規則計入）。
    """
    if _local_aa_density(line, start, end, symbol_regex) >= _GLOSSARY_AA_DENSITY_TH:
        return True
    if _glossary_hit_flanked_by_deco_run(line, start, end):
        return True
    return _is_kana_fragment_hit(line, start, end, key, covered)


def apply_glossary_to_text(text: str, glossary: dict[str, str], *,
                           avoid_aa: bool = False,
                           symbol_regex: 're.Pattern | None' = None,
                           spans: 'list[tuple[int, int, str]] | None' = None) -> str:
    """對任意文本套用術語表（含 Auto-Padding 與邊框判定）。

    使用單輪掃描：把所有術語組成一條交替正則（長度遞減），
    re.sub 一次跑完，避免多輪替換時「短 LHS 命中長 LHS 替換結果」
    造成後續規則覆蓋前面成果的問題。

    `avoid_aa=True`（實驗性）時，略過 `_glossary_hit_on_aa` 判定為「疑似落在
    AA 圖上」的命中，保留原文不替換；`symbol_regex` 供該判定使用，None 時退回
    `DEFAULT_SYMBOL_REGEX`。

    `spans` 傳入 list 時，會附上每個替換片段 (起, 迄, 新文字)（*text* 中的索引），
    供編輯器只改寫命中處、保留顏色。
    """
    if not glossary:
        return text

    sorted_items = sorted(glossary.items(), key=lambda x: len(x[0]), reverse=True)
    term_map = {k: v for k, v in sorted_items}
    pattern = re.compile('|'.join(re.escape(k) for k, _ in sorted_items))

    sym: 're.Pattern | None' = None
    if avoid_aa:
        sym = symbol_regex or re.compile(DEFAULT_SYMBOL_REGEX)

    lines = text.split('\n')
    base = 0  # 目前這行在 text 中的起點
    for i, line in enumerate(lines):
        # avoid_aa 時預先蒐集本行所有術語命中範圍，供 Rule B 判定
        # 「相鄰片假名是否也被同輪另一術語覆蓋」（如 ハクタイ＋ジム 連排）。
        covered: 'frozenset[int] | None' = None
        if avoid_aa:
            covered_set: set[int] = set()
            for m in pattern.finditer(line):
                covered_set.update(range(m.start(), m.end()))
            covered = frozenset(covered_set)

        def repl(m, _line=line, _covered=covered, _base=base):
            jp = m.group(0)
            tw = term_map[jp]
            if avoid_aa and _glossary_hit_on_aa(
                    _line, m.start(), m.end(), jp, sym, _covered):
                return jp  # 疑似 AA 圖，保留原文不套用
            len_diff = len(jp) - len(tw)
            rest = _line[m.end():]
            out = tw
            if len_diff > 0 and any(c in rest for c in BORDER_CHARS):
                out += '　' * len_diff
            if spans is not None:
                spans.append((_base + m.start(), _base + m.end(), out))
            return out
        lines[i] = pattern.sub(repl, line)
        base += len(line) + 1

    return '\n'.join(lines)


def apply_reverse_glossary_to_text(
        text: str, glossary: dict[str, str], *,
        spans: 'list[tuple[int, int, str]] | None' = None) -> str:
    """對任意文本套用反向術語表：把「替代文字」還原為「原文」。

    與 apply_glossary_to_text 互為反向操作。為抵銷 Auto-Padding 的全形空白，
    匹配後若緊接 '\u3000' 會吃掉最多 (len(原文) - len(替代文字)) 個。

    同一個替代文字若對應多個原文（反向 map 會衝突），以最長原文為優先。
    `spans` 同 apply_glossary_to_text。
    """
    if not glossary:
        return text

    # 建立反向 map：repl -> orig；衝突時以最長 orig 為優先
    reverse_map: dict[str, str] = {}
    for orig, repl in glossary.items():
        if not repl:
            continue
        if repl not in reverse_map or len(orig) > len(reverse_map[repl]):
            reverse_map[repl] = orig

    if not reverse_map:
        return text

    sorted_items = sorted(reverse_map.items(), key=lambda x: len(x[0]), reverse=True)
    pattern = re.compile('|'.join(re.escape(k) for k, _ in sorted_items))

    lines = text.split('\n')
    base = 0  # 目前這行在 text 中的起點
    for i, line in enumerate(lines):
        result_parts: list[str] = []
        pos = 0
        for m in pattern.finditer(line):
            result_parts.append(line[pos:m.start()])
            repl = m.group(0)
            orig = reverse_map[repl]
            len_diff = len(orig) - len(repl)
            # 吃掉尾端最多 len_diff 個全形空白（抵銷 Auto-Padding）
            eat = 0
            end = m.end()
            if len_diff > 0:
                while eat < len_diff and end + eat < len(line) and line[end + eat] == '\u3000':
                    eat += 1
            result_parts.append(orig)
            pos = end + eat
            if spans is not None:
                spans.append((base + m.start(), base + pos, orig))
        result_parts.append(line[pos:])
        lines[i] = ''.join(result_parts)
        base += len(line) + 1

    return '\n'.join(lines)


def _apply_glossary_to_segment(text: str, sorted_glossary: list) -> str:
    """對單段譯文套用術語表（單輪掃描）。

    與全域覆蓋 `apply_glossary_to_text` 不同：此處只負責替換、不做 Auto-Padding
    （補空白由後續 `_replace_with_padding` 統一處理）。會略過
    `_is_kana_fragment_hit` 判定為「硬切假名碎片」的命中（如 AI 譯文保留的
    `レオリオ` 中的 `リオ`、`ちゅうがえり` 中的 `えり` → 保留原文不替換）。

    採單輪掃描（`sorted_glossary` 已依 key 長度遞減排序，最長者優先匹配），
    避免多輪 `str.replace()` 時「短 key 命中前一輪長 key 替換結果」的問題，
    也讓緊鄰假名的判定能在未被前一輪改寫的原始字串上正確進行。
    與全域覆蓋一致，先蒐集本段所有命中範圍當 `covered` 傳入，讓「兩術語合起來
    蓋滿整個假名詞」的情形（`ゴブリン`＋`オーク`）正常替換而非被判為碎片。
    """
    if not sorted_glossary:
        return text
    term_map = {k: v for k, v in sorted_glossary}
    pattern = re.compile('|'.join(re.escape(k) for k, _ in sorted_glossary))
    covered = frozenset(
        i for m in pattern.finditer(text) for i in range(m.start(), m.end()))

    def repl(m):
        jp = m.group(0)
        if _is_kana_fragment_hit(text, m.start(), m.end(), jp, covered):
            return jp
        return term_map[jp]

    return pattern.sub(repl, text)


_ID_HEAD_RE = re.compile(r'^(\d+)-(\d+)$')


def repair_translation_ids(
    extracted: str, translated: str,
) -> 'tuple[str, list[tuple[str, str]]]':
    """嘗試修正譯文中「流水號寫錯」的 ID，回傳 (修正後譯文, [(錯誤 ID, 正確 ID), ...])。

    AI 偶爾會把 `564-1` 回成 `564-4`；`apply_translation` 只認得原文有的 ID，
    這種行會被整行丟掉。此處只在下列條件**全部成立**時才改寫（寧可不修也不修錯）：

    1. 譯文的 ID 不在原文裡，但行號在原文裡，且原文該行號**只有一個** ID。
    2. 譯文裡沒有那個正確 ID（否則是 AI 把一句拆成兩行，多出來的那行不能改）。
    3. 譯文裡該行號的錯誤 ID **剛好一行**（兩行以上無法判斷哪個才對）。
    4. 順序吻合：譯文中前／後最近的「正確 ID」行，行號要分別小於／大於這一行
       （擋掉「其實是行號打錯」的情況）；前後都沒有正確 ID 可對照時，只有原文
       本來就只有一個 ID 才修。

    行號以整數比對，所以 `47-1`（少了補零）在符合上述條件時也會修成 `047-1`。
    行號本身寫錯、原文同一行有多個 ID 的情況一律不處理。
    """
    orig_ids: set[str] = set()
    ids_of_line: dict[int, list[str]] = {}
    for line in extracted.split('\n'):
        if '|' not in line:
            continue
        _id = line.split('|', 1)[0].strip()
        m = _ID_HEAD_RE.match(_id)
        if not m or _id in orig_ids:
            continue
        orig_ids.add(_id)
        ids_of_line.setdefault(int(m.group(1)), []).append(_id)

    lines = translated.split('\n')
    # (譯文第幾列, ID, 行號, 是否為原文有的 ID)
    rows: list[tuple[int, str, int, bool]] = []
    for i, line in enumerate(lines):
        if '|' not in line:
            continue
        _id = line.split('|', 1)[0].strip()
        m = _ID_HEAD_RE.match(_id)
        if m:
            rows.append((i, _id, int(m.group(1)), _id in orig_ids))

    present = {r[1] for r in rows}
    wrong_count: dict[int, int] = {}
    for _i, _id, ln, ok in rows:
        if not ok:
            wrong_count[ln] = wrong_count.get(ln, 0) + 1

    fixes: list[tuple[str, str]] = []
    for pos, (i, _id, ln, ok) in enumerate(rows):
        if ok or wrong_count.get(ln) != 1:
            continue
        candidates = ids_of_line.get(ln)
        if not candidates or len(candidates) != 1 or candidates[0] in present:
            continue
        prev_ln = next((r[2] for r in reversed(rows[:pos]) if r[3]), None)
        next_ln = next((r[2] for r in rows[pos + 1:] if r[3]), None)
        if prev_ln is None and next_ln is None and len(orig_ids) != 1:
            continue
        if (prev_ln is not None and prev_ln >= ln) or (
                next_ln is not None and next_ln <= ln):
            continue
        lines[i] = candidates[0] + '|' + lines[i].split('|', 1)[1]
        fixes.append((_id, candidates[0]))

    return ('\n'.join(lines) if fixes else translated), fixes


def format_id_fixes(fixes: 'list[tuple[str, str]]') -> str:
    """把 `repair_translation_ids` 的修正清單寫成一行提示（最多列 3 筆）。"""
    shown = '、'.join(f'{a}→{b}' for a, b in fixes[:3])
    more = f' 等' if len(fixes) > 3 else ''
    return f'已修正 {len(fixes)} 個譯文 ID：{shown}{more}'


def apply_translation(
    source: str,
    extracted: str,
    translated: str,
    glossary: dict[str, str],
    append_mode: bool = False,
    translation_only: bool = False,
    pad_right_aa: bool = False,
    symbol_regex_str: 'str | None' = None,
    glossary_avoid_aa: bool = False,
    measurer: 'FontMeasurer | None' = None,
) -> str:
    """執行翻譯替換：將提取的原文替換為翻譯文，套用術語表並自動補全形空白。

    Args:
        source: 帶有 AA 圖的原始全文
        extracted: 提取結果（'ID|原文' 格式，每行一條）
        translated: AI 翻譯結果（'ID|翻譯文' 格式，每行一條）
        glossary: 術語表 dict
        append_mode: 為 True 時，將翻譯文「附加在原文之後」而非取代原文。
            此模式下不補全形空白（替換結果一定比原文長）。
        translation_only: 為 True 時，術語表「只套用於譯文部分」；
            跳過最後對整份 source 的全域 glossary 覆蓋（AA 圖等未提取區域不變）。
        pad_right_aa: 為 True 時讓譯文右側的 AA 圖維持原位置。有 `measurer` 時
            以存檔字型的像素寬重排每行空白（見 `_layout_translated_lines`）；
            沒有時退回以「全形=2、半形=1」估算的逐條補／消空白
            （`_replace_with_padding`）。
        symbol_regex_str: AA 符號正則字串（通常為主程式的 `symbol_regex`）；
            在 `pad_right_aa=True` 或 `glossary_avoid_aa=True` 時使用，
            None / 編譯失敗時退回 `DEFAULT_SYMBOL_REGEX`。
        glossary_avoid_aa: 實驗性。為 True 時，全域術語覆蓋階段會略過「疑似落在
            AA 圖上」的命中（見 `_glossary_hit_on_aa`），避免術語表把 AA 圖中
            剛好等於某術語 key 的片假名碎片誤替換掉。
        measurer: 存檔字型（MS PGothic 16px）的字寬量測器；`pad_right_aa` 用。

    Returns:
        替換後的完整文本
    """
    # AA 圖偵測用的 symbol regex（pad_right_aa 或 glossary_avoid_aa 啟用時編譯）
    symbol_regex: 're.Pattern | None' = None
    if pad_right_aa or glossary_avoid_aa:
        try:
            symbol_regex = re.compile(symbol_regex_str or DEFAULT_SYMBOL_REGEX)
        except re.error:
            symbol_regex = re.compile(DEFAULT_SYMBOL_REGEX)
    # 提取階段會整份移除 Unicode 雙向控制字元，故 `extracted` 的原文不含這些
    # 隱形字元；但 `source` 仍保有它們，會夾在句中（如 `…かっ‬た。`）使
    # `original not in line` 失配而無法替換。替換前先把 source 同步清除。
    source = _BIDI_CONTROL_RE.sub('', source)

    # 解析映射表
    orig_map: dict[str, str] = {}
    for line in extracted.split('\n'):
        if '|' in line:
            parts = line.split('|', 1)
            orig_map[parts[0].strip()] = parts[1].strip()

    trans_map: dict[str, str] = {}
    for line in translated.split('\n'):
        if '|' in line:
            parts = line.split('|', 1)
            trans_map[parts[0].strip()] = parts[1].strip()

    # 長度優先排序（最長原文先替換，防止短字串先命中造成巢狀問題）
    valid_ids = [k for k in trans_map.keys() if k in orig_map]
    valid_ids.sort(key=lambda k: len(orig_map[k]), reverse=True)

    # 每行的最後一個 segment 序號：同一行有多句被翻譯時，只有最後一段的右側
    # 才可能是 AA 圖，非最後段右側緊接的是同行其他翻譯句，補空白只會在句子
    # 之間塞入多餘全形空白。由 orig_map（所有提取段）算出每行最大 segment。
    last_seg_of_line: dict[int, int] = {}
    for k in orig_map:
        try:
            _ln_s, _sg_s = k.split('-', 1)
            _ln_i, _sg_i = int(_ln_s), int(_sg_s)
        except (ValueError, IndexError):
            continue
        if _sg_i > last_seg_of_line.get(_ln_i, -1):
            last_seg_of_line[_ln_i] = _sg_i

    sorted_glossary = sorted(glossary.items(), key=lambda x: len(x[0]), reverse=True)

    # 預先切割行（整個替換過程只切割一次）
    source_lines = source.split('\n')

    # 對翻譯文套用術語表（單輪掃描；略過「key 含片假名且緊鄰片假名」的硬切
    # 碎片命中，如 AI 譯文保留的 `レオリオ` 中的 `リオ`，見 _apply_glossary_to_segment）
    final_map = {_id: _apply_glossary_to_segment(trans_map[_id], sorted_glossary)
                 for _id in valid_ids}

    # 像素重排：整行一次處理（段落依序定位、錨點回原位、必要時整段台詞左移）
    laid_out: set[int] = set()
    if pad_right_aa and measurer is not None and not append_mode:
        laid_out = _layout_translated_lines(
            source_lines, orig_map, final_map, measurer, symbol_regex)

    # 逐條替換，嚴格限定在 ID 指定的行號
    for _id in valid_ids:
        original = orig_map[_id]
        final_translated = final_map[_id]

        if append_mode:
            # 附加模式：以「原文 + 半形空白 + 翻譯文」取代原文位置；不補/不消空白
            final_translated = original + ' ' + final_translated
            padded = final_translated
            width_diff = 0
        else:
            # 以「顯示寬度」(半形=1/全形=2) 而非字元數計算差距，否則 AA 圖
            # 周圍的半形空白／半形假名會造成累積誤差、右側 AA 填得歪掉。
            width_diff = _disp_width(original) - _disp_width(final_translated)
            padded = final_translated + (
                _make_pad(width_diff) if width_diff > 0 else '')
            # 非該行最後一段：右側是同行的其他翻譯句而非 AA 圖，一律不補/不消
            # 空白，避免在句子之間塞入多餘全形空白（只有最後一段需要對齊 AA）。
            try:
                _ln_s, _sg_s = _id.split('-', 1)
                if last_seg_of_line.get(int(_ln_s), -1) != int(_sg_s):
                    width_diff = 0
                    padded = final_translated
            except (ValueError, IndexError):
                pass

        # 從 ID 解析行號（格式 NNN-S，NNN 為 1-indexed 行號）
        try:
            line_idx = int(_id.split('-')[0]) - 1
        except (ValueError, IndexError):
            line_idx = -1

        if line_idx in laid_out:
            continue
        if 0 <= line_idx < len(source_lines):
            source_lines[line_idx] = _replace_with_padding(
                source_lines[line_idx], original, final_translated, padded,
                pad_right_aa, symbol_regex, width_diff,
            )
        else:
            # ID 無法解析時退回全行掃描（保護性 fallback）
            for i in range(len(source_lines)):
                source_lines[i] = _replace_with_padding(
                    source_lines[i], original, final_translated, padded,
                    pad_right_aa, symbol_regex, width_diff,
                )

    source = '\n'.join(source_lines)

    # 全域術語覆蓋：未被提取的原文部分也套用術語表
    # translation_only=True 時跳過此步，僅譯文部分套用術語表
    if not translation_only:
        source = apply_glossary_to_text(
            source, glossary,
            avoid_aa=glossary_avoid_aa, symbol_regex=symbol_regex)

    return source
