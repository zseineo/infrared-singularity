"""網頁抓取與 HTML 解析 — 純 I/O 與純邏輯，不依賴任何 UI 框架。

支援的網域：
  - 預設格式（article div + relate_dl；含無 dt/dd 的平面 <br> 變體，例 man001.blog.2nt.com。
    平面變體的換行完全比照瀏覽器：只有 <br>/<hr> 換行、字面換行折成空白，**作者刻意留的
    連續空行原樣保留**）
  - yaruo-manyoshu.com（預設格式的平面變體：AA 每一行包成 <div>，`</div><div>` 大量出現時區塊邊界＝換行）
  - himanatokiniyaruo.com（dt / dd 結構 + related-entries；舊 <dt id="N"> 與新 <dt><span>N</span> 兩種模板）
  - blog.fc2.com（ently_text / entry_text / mainEntryBody div + relate_dl，含 web.archive.org 封存版、
    res_h/res_b 變體、yarucha 類 <a name/num> + <dd> 無容器模板、無容器直接 dt/dd 模板
    （yaruout、2025 後的 yarucha；` <br> ` 分隔的行首行尾半形空白逐行剝除）；
    yaruplus 用 mainEntryBody＋mainEntryMore；関連記事標題沒日期時改看文章編號判斷順序）
  - blog105.fc2.com（textar-aa div + relate_dl，FC2 舊版模板，含不帶引號 font color）
  - blog134.fc2.com（yarupon；ently_text 內 `<a name="N">N</a>` 是貼文編號要保留、`<p> ` 後的空白剝除；
    頁面有兩個 relate_dl 時取含目前這話〔relate_li_nolink〕的那個）
  - blog136.fc2.com（entryblock / AA div + relate_dl，FC2 舊版模板）
  - yaruonichijou.com（獨立網域的 FC2 blog，模板同 blog.fc2.com；須註冊 primary parser，
    否則頁面唯一的 <dt class="relate_dt">関連記事</dt> 會被 _parse_himanatokiniyaruo 搶走）
  - yaruobook.jp（author-res-dt / author-res 結構 + relatedPostsWrap）
  - yaruohiroba.com（dt/dd 結構 + related-list 關聯清單）
  - yaruobook.net / yaruobook.com（entry-content div + dt/dd + relatedPostsWrap，早期文章含 HTML 數字字元引用）
  - yaruo-matome.com（entry-content div + nexe-prev-post ul；dd 內以 <p> 分段，
    `<p> &nbsp;</p>` 是作者排版用的空行，</p> 須當換行處理）
  - blog.livedoor.jp（textar-aa / span.aa，無關聯記事、尾端嵌入下一話連結）
  - asitayaruo.com（entry-content + dt/dd，dd 內 <p> 分段＝空一行；無 dt/dd 的文章改以
    「標頭行開頭的 <p>」分貼文（標頭無樓層號）；關聯記事取頁面上的 ym-nav／ym-nx，
    最多 10 話、不另發 HTTP；頁面上沒有時才退回分類頁 ?cat=N&paged=K）
  - yomuaa.r401.net（Nuxt SSR；article.aa > dl.aa-article 的 dt=コマ編號 + dd=內文，
    dd 內無 <br>、換行為字面換行字元；本身無關聯記事，改由作品頁 /series/N?page=K 取得）
  - touhouyaruosure.com（東方やる夫スレ纏め；HonoX SSR，內文由前端 JS 另從
    /api/chapters/N/content 載入 → `fetch_url` 抓頁面後順手抓 API 並嵌進 #c-chapter-content，
    暫存的就是完整頁面；內文為 dl.thread 的 dt/dd；關聯記事取頁面「目次」ul（已是舊→新））
  - moremoreyaruo.blog.fc2.com（_parse_fc2blog：無常見容器時以 <div class="aa"> 為容器；
    上下話取內文前 <div class="entry-more"> 的話次清單，目前這話為純文字）
  - yanchor.blog.fc2.com 封存頁（_parse_fc2blog：封存頁缺関連記事時，用 <link rel="prev/next">
    湊前後一話，只留標題開頭與本頁相同的同系列項目）
  - yaruocheck.jp（FC2 獨立網域；內文走 _parse_fc2blog。頁面上的「カテゴリ[…] 内一覧」由
    前端 JS 讀分類 RSS（/?xml&category=N）產生，HTML 裡是空的 → 從頁面腳本取 catno 與
    yrmcategoryGroup（同一作品的多個分類），逐一抓 RSS 組成關聯記事，跨分類接續）
  - yaruyomi.com（Laravel＋Vue；`<div v-pre>` 內每則貼文一個 `<p id="resN">`，轉成 dt/dd
    走 _extract_dt_dd_posts。話次清單是 Vue 元件，另抓 /apis/episodes?work_id=N 的 JSON）
  - seesaa.net（daikaihou.seesaa.net；div.t_h 標頭＋div.t_b 內文轉 dt/dd。上下一篇取 div.navi，
    另抓前後文章頁核對分類編號，丟掉跨到別部作品的）
  - naitomeazirou.fc2.net（走預設 article div 解析；模板無 relate_dl，關聯記事改由全記事一覽
    archives.html サイトマップ 依分類編號篩出同系列，見 `_fetch_fc2_sitemap_nav`）

抓網頁可指定**代理伺服器**（`set_fetch_proxy()`；與 API 翻譯的代理分開設定，
見 `aa_tool/net_proxy.py`），供來源站台被網路封鎖的環境使用。

`http://` 網址一律先試 `https://`（只連一次、8 秒、不診斷），不通才用 http；
每個主機的結果在本次執行期間記住（`_HTTPS_OK`）。

連線層（`_fetch_raw`）對 TLS 握手逾時／連線重置等**暫時性錯誤自動重試 2 次**、
逾時逐次放寬；`HTTPError`（伺服器已回應）不重試。三次皆失敗會換成附排查方向的
中文訊息。單機連不上但瀏覽器正常時，用 `check_url_fetch.py` 逐層診斷。

顏色標籤一律輸出為 `<span style="color:#rrggbb">`；來源的 `rgb(R, G, B)` 形式
（yaruobook.com / .jp、himanatokiniyaruo.com 等）會正規化為 `#rrggbb`，
標籤內不留空白與逗號（見 `_canon_color_value`）。
"""
from __future__ import annotations

import contextvars
import gzip
import html
import json
import re
import errno
import socket
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlparse

from . import net_proxy
from .html_io import is_safe_color_value

# ════════════════════════════════════════════════════════════════
#  HTTP 請求
# ════════════════════════════════════════════════════════════════

_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Accept-Encoding': 'gzip, deflate',
}

# 抓網頁用的代理（空＝直連／沿用系統設定）。由主程式在載入設定與套用設定時
# 呼叫 `set_fetch_proxy()` 寫入；與 API 翻譯用的代理**分開設定**，因為被封鎖的
# 通常是來源站台，API 端點多半直連即可（見 aa_tool/net_proxy.py）。
_fetch_proxy: str = ''


def set_fetch_proxy(proxy: str) -> str:
    """設定抓網頁用的代理，回傳正規化後的值（空字串＝不使用代理）。"""
    global _fetch_proxy
    _fetch_proxy = net_proxy.normalize(proxy)
    return _fetch_proxy


def get_fetch_proxy() -> str:
    """目前抓網頁使用的代理（空字串＝直連）。"""
    return _fetch_proxy


# 連線層暫時性失敗的重試次數與間隔（秒）。
# 起因：使用者回報 `_ssl.c:983: The handshake operation timed out`——TCP 已連上
# 但 TLS 握手沒完成（同一網址在瀏覽器與其他機器都正常）。這類卡在中間盒的狀況
# （防毒的 HTTPS 掃描、公司/學校的透明 Proxy、VPN、線路不穩）多半重試就過，
# 且逾時值逐次放寬以涵蓋「單純很慢」的線路。只重試連線層錯誤：伺服器已回應
# （HTTPError，如 403/404）代表連線本身沒問題，重試無意義。
_FETCH_RETRIES = 2
_FETCH_RETRY_WAIT = (2.0, 5.0)
# 每次嘗試的逾時倍率（搭配 fetch_url 的 timeout 參數）
_FETCH_TIMEOUT_SCALE = (1.0, 1.5, 2.25)

# euc_jis_2004 為 euc-jp 的超集，涵蓋 JIS X 0213 機種依存文字（如 Ⅵ、①），
# 置於 euc-jp 之前；標準 euc-jp 頁面以它解碼結果一致。
_ENCODINGS = ['utf-8', 'cp932', 'euc_jis_2004', 'euc-jp', 'shift_jis']

_META_CHARSET_RE = re.compile(rb'charset=["\']?([\w-]+)', re.IGNORECASE)


def _decode_bytes(page_bytes: bytes, declared_charset: str | None = None) -> str:
    """將位元組解碼為字串，優先採用宣告的編碼。

    候選順序：HTTP header 宣告 → HTML <meta charset> → 常見日文編碼清單。
    先逐一嘗試嚴格解碼；全部失敗時（頁面含少量非法位元組）改以**第一順位
    候選**（通常為 HTTP header 宣告的編碼）寬鬆解碼——可正確處理「宣告
    euc-jp 但夾雜壞位元組」的 livedoor 等頁面（嚴格解 euc-jp 會因 1~2 個壞
    位元組失敗，若不指定編碼則所有編碼皆失敗而退回 utf-8 亂碼）。
    寬鬆解碼不採「替代字元最少」啟發式：cp932 等寬鬆 codec 會把錯誤位元組
    解成半形片假名而非 U+FFFD，反而騙過該啟發式，故一律信任宣告編碼。
    """
    head = page_bytes[:2048]
    meta_m = _META_CHARSET_RE.search(head)
    meta_charset = meta_m.group(1).decode('ascii', 'ignore').lower() if meta_m else None

    candidates: list[str] = []
    for c in (declared_charset, meta_charset):
        if c and c.lower() not in candidates:
            candidates.append(c.lower())
    for c in _ENCODINGS:
        if c not in candidates:
            candidates.append(c)

    for enc in candidates:
        try:
            return page_bytes.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue

    # 全部嚴格失敗 → 以第一順位候選寬鬆解碼
    for enc in candidates:
        try:
            return page_bytes.decode(enc, errors='replace')
        except LookupError:
            continue
    return page_bytes.decode('utf-8', errors='replace')


# 憑證簽發者含這些字樣 ＝ 連線被本機防毒或網路上的資安設備解密重簽（TLS 攔截）
_MITM_ISSUER_HINTS = (
    'eset', 'kaspersky', 'avast', 'avg ', 'bitdefender', 'norton', 'symantec',
    'mcafee', 'trend micro', 'sophos', 'f-secure', 'dr.web', 'zscaler',
    'fortinet', 'fortigate', 'palo alto', 'bluecoat', 'netskope', 'sslsplit',
    'mitmproxy', 'charles', 'fiddler', 'proxy', 'firewall', 'antivirus',
)

# 診斷用的對照站台：用來分辨「只有這個站連不上」還是「整條連線都有問題」
_CONTROL_HOST = 'www.microsoft.com'

# 「該網域被針對性阻斷」時的共用提示。實例：中國大陸的網路封鎖 FC2 等日本站台，
# 使用者的瀏覽器裝了代理擴充功能／PAC 所以開得起來，但本程式（urllib 只讀 Windows
# 登錄檔的系統代理、不支援 PAC）走直連就被擋——症狀正是 TLS 握手逾時與連線被
# 拒絕（WinError 10061）交替出現。
_BLOCKED_HINT = (
    "。常見於中國大陸等有網路封鎖的環境（FC2 等日本站台）或校園／公司網路。"
    "瀏覽器打得開通常是因為代理只掛在瀏覽器上（擴充功能或 PAC），"
    "而本程式走直連——請把代理工具改成系統代理／全域（TUN）模式讓所有程式"
    "都走得到，或改用能連上該站的網路")

# 診斷結果快取（host → (時間, 診斷行)）。整批自動翻譯若每話都連線失敗，
# 沒有快取就會每話重測一次（最壞每次數十秒），對判斷結果也沒有幫助。
_DIAG_TTL = 120.0
_diag_cache: dict[str, tuple[float, list[str]]] = {}


def _probe_tls(host: str, port: int, timeout: float) -> dict:
    """量測單一主機的 TCP／TLS，回傳診斷用的原始數據（不丟例外）。"""
    info: dict = {'tcp': False, 'tls': False, 'issuer': '', 'proto': '',
                  'error': '', 'tcp_sec': 0.0, 'tls_sec': 0.0, 'refused': False}
    sock = None
    try:
        t0 = time.time()
        sock = socket.create_connection((host, port), timeout=timeout)
        info['tcp'] = True
        info['tcp_sec'] = time.time() - t0
        if port != 443:
            return info
        t1 = time.time()
        with ssl.create_default_context().wrap_socket(
                sock, server_hostname=host) as ss:
            info['tls'] = True
            info['tls_sec'] = time.time() - t1
            info['proto'] = ss.version() or ''
            cert = ss.getpeercert() or {}
            try:
                fields = dict(x[0] for x in cert.get('issuer', ()))
            except Exception:  # noqa: BLE001 — 憑證異常不該讓診斷中斷
                fields = {}
            info['issuer'] = (fields.get('organizationName')
                              or fields.get('commonName') or '')
        sock = None  # wrap_socket 的 with 已關閉
    except Exception as e:  # noqa: BLE001 — 診斷本身不該再丟例外
        info['error'] = f"{type(e).__name__}: {e}"
        # 連線被「主動拒絕」＝ 對方或中間設備回了 RST（WinError 10061 /
        # ECONNREFUSED）。網站正常運作時不會這樣，是連線被阻斷的典型特徵。
        info['refused'] = (getattr(e, 'winerror', None) == 10061
                           or getattr(e, 'errno', None) == errno.ECONNREFUSED
                           or isinstance(e, ConnectionRefusedError))
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    return info


def diagnose_connection(url: str, *, timeout: float = 8.0) -> list[str]:
    """抓取失敗時逐層探測連線，回傳可直接印進 Log 的診斷（**第一行為結論**）。

    分層：DNS → TCP → TLS（含憑證簽發者）→ 對照站台 → 系統 Proxy。
    設計目的是讓回報者不必自行執行任何指令——程式失敗時就把原因印出來。
    判定重點：

    * 憑證簽發者不是公開 CA（命中 `_MITM_ISSUER_HINTS`）→ 連線正被 TLS 攔截，
      幾乎都是防毒的 HTTPS 掃描或公司資安設備。
    * TCP 通、TLS 不通 → 連線被中間環節接走；再看對照站台是否也失敗，
      分辨「本機／整條網路的問題」還是「只有這個站台」。
    """
    host = urlparse(url).hostname or url
    port = urlparse(url).port or (443 if urlparse(url).scheme != 'http' else 80)
    cached = _diag_cache.get(host)
    if cached and time.time() - cached[0] < _DIAG_TTL:
        return cached[1]
    lines: list[str] = []

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addrs = sorted({i[4][0] for i in infos})
        lines.append(f"  DNS  ✅ {host} → {', '.join(addrs[:3])}")
    except Exception as e:  # noqa: BLE001
        result = [f"🔍 診斷結論：DNS 解析失敗（{type(e).__name__}: {e}）"
                  f"→ 網路未連線、DNS 設定有問題，或該網域已失效",
                  f"  DNS  ❌ {host} 無法解析"]
        _diag_cache[host] = (time.time(), result)
        return result

    got = _probe_tls(host, port, timeout)
    if got['tcp']:
        lines.append(f"  TCP  ✅ 連得上（{got['tcp_sec']:.1f} 秒）")
    else:
        lines.append(f"  TCP  ❌ 連不上：{got['error']}")
    if got['tcp'] and got['tls']:
        lines.append(f"  TLS  ✅ 握手完成（{got['tls_sec']:.1f} 秒，{got['proto']}）")
        lines.append(f"  憑證 {'⚠️' if _is_mitm(got['issuer']) else '✅'} "
                     f"簽發者「{got['issuer'] or '未知'}」")
    elif got['tcp']:
        lines.append(f"  TLS  ❌ 握手失敗／逾時：{got['error']}")

    # 對照站台：分辨「只有這站」還是「整條連線」
    ctrl = _probe_tls(_CONTROL_HOST, 443, timeout)
    lines.append(f"  對照 {'✅' if ctrl['tls'] else '❌'} {_CONTROL_HOST}"
                 + (f"（簽發者「{ctrl['issuer']}」）" if ctrl['tls']
                    else f"：{ctrl['error']}"))
    proxies = urllib.request.getproxies()
    lines.append("  Proxy "
                 + (f"抓網頁＝{_fetch_proxy}" if _fetch_proxy else "（未設定）")
                 + (f"，系統＝{proxies}" if proxies else ""))

    issuer = got['issuer'] or ctrl['issuer']
    if _fetch_proxy:
        blocked_hint = ""  # 已指定代理 → 改由下方的「注意」說明
    else:
        blocked_hint = _BLOCKED_HINT
    if _is_mitm(issuer):
        verdict = (f"連線正被 TLS 攔截（憑證簽發者「{issuer}」不是公開 CA）"
                   f"→ 請暫時關閉防毒／資安軟體的「HTTPS（SSL）掃描」再試")
    elif got['tls']:
        verdict = ("診斷當下連線正常（DNS／TCP／TLS 都通、憑證未被攔截）"
                   "→ 若剛才確實抓取失敗，多半是暫時性的線路不穩或塞車；"
                   "程式已自動重試 3 次，可稍後再試或換網路（如手機熱點）")
    elif got['tcp'] and not ctrl['tls']:
        verdict = ("TCP 連得上但 TLS 握手不成功，且連對照站台也一樣 "
                   "→ 問題在本機或整條網路：防毒的 HTTPS 掃描、公司／學校 Proxy、"
                   "VPN 最常見（瀏覽器走不同的 TLS 實作，故可能只有瀏覽器正常）")
    elif got['tcp']:
        verdict = (f"TCP 連得上但 TLS 握手不成功，對照站台正常 "
                   f"→ 問題僅出在連往 {host} 的路徑，這是「該網域被針對性阻斷」"
                   f"的典型特徵（防火牆看到連線目標才切斷）" + blocked_hint)
    elif ctrl['tls'] and got['refused']:
        verdict = (f"連往 {host} 的連線被「主動拒絕」（收到 RST），對照站台正常"
                   f" → 該網域被針對性阻斷（網站正常運作時不會拒絕連線）"
                   + blocked_hint)
    elif ctrl['tls']:
        verdict = (f"連 TCP 都連不上，但對照站台正常 → {host} 可能暫時掛掉，"
                   f"或被防火牆／ISP 擋掉" + blocked_hint)
    else:
        verdict = "連對照站台都連不上 → 這台電腦目前沒有可用的網路連線"
    if _fetch_proxy:
        # 上面的探測一律直連，但實際抓取會走代理 → 結論要據此修正，
        # 否則使用者會被「被阻斷」的字樣誤導成代理沒設好。
        verdict += (f"。注意：以上為直連測試，本程式抓網頁已設定代理"
                    f" {_fetch_proxy}，實際抓取走該代理；若抓取仍失敗，"
                    f"請確認代理位址正確、代理程式正在執行")
    elif proxies:
        verdict += f"（另偵測到系統 Proxy 設定：{proxies}）"
    result = [f"🔍 診斷結論：{verdict}"] + lines
    _diag_cache[host] = (time.time(), result)
    return result


def _is_mitm(issuer: str) -> bool:
    low = (issuer or '').lower()
    return bool(low) and any(h in low for h in _MITM_ISSUER_HINTS)


def _connection_error(url: str, err: Exception) -> Exception:
    """把連線層錯誤換成看得懂的訊息，並附上自動診斷結果。

    診斷（`diagnose_connection`）只在**三次嘗試都失敗**後才跑，成功路徑不受影響。
    回傳的例外帶有 `diagnosis` 屬性（list[str]），呼叫端可把它印進 Log；
    訊息本身刻意維持單行短句，避免撐大狀態列 QLabel 的寬度。
    """
    text = str(err)
    try:
        diagnosis = diagnose_connection(url)
    except Exception as diag_err:  # noqa: BLE001 — 診斷失敗不該蓋掉原始錯誤
        diagnosis = [f"🔍 診斷本身失敗：{type(diag_err).__name__}: {diag_err}"]
    if 'handshake' in text or 'timed out' in text or isinstance(err, TimeoutError):
        new_err: Exception = TimeoutError(
            f"連線逾時或 TLS 握手未完成（已重試 {_FETCH_RETRIES} 次）：{text}")
    else:
        new_err = err
    new_err.diagnosis = diagnosis  # type: ignore[attr-defined]
    return new_err


def _fetch_raw(url: str, *, timeout: int,
               extra_headers: dict | None = None,
               retries: int = _FETCH_RETRIES,
               diagnose: bool = True) -> tuple[bytes, str | None]:
    """發送請求，回傳 (解壓後的位元組, HTTP header 宣告的 charset 或 None)。

    連線層錯誤（TLS 握手逾時、連線被重置等）會重試 `retries` 次，
    每次放寬逾時；伺服器已回應的 HTTPError 不重試（見 `_FETCH_RETRIES` 註解）。
    `diagnose=False`：最後失敗時直接丟原始錯誤，不跑連線診斷（試探 https 用）。
    """
    headers = dict(_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        scale = _FETCH_TIMEOUT_SCALE[min(attempt, len(_FETCH_TIMEOUT_SCALE) - 1)]
        try:
            with net_proxy.urlopen(req, timeout=timeout * scale,
                                   proxy=_fetch_proxy) as resp:
                raw = resp.read()
                data = (gzip.decompress(raw)
                        if resp.headers.get('Content-Encoding') == 'gzip' else raw)
                cm = re.search(r'charset=([\w-]+)',
                               resp.headers.get('Content-Type', ''), re.IGNORECASE)
                return data, (cm.group(1) if cm else None)
        except urllib.error.HTTPError:
            raise  # 伺服器有回應（403/404/5xx）→ 連線沒問題，重試無意義
        except (urllib.error.URLError, ssl.SSLError, TimeoutError,
                ConnectionError, OSError) as e:
            last_err = e
            if attempt >= retries:
                break
            time.sleep(_FETCH_RETRY_WAIT[min(attempt,
                                             len(_FETCH_RETRY_WAIT) - 1)])
    if not diagnose:
        raise last_err
    raise _connection_error(url, last_err) from last_err


# http:// 網址先試 https（避免內容在傳輸途中被竄改／被看到在讀什麼）。
# 記住每個主機的結果（本次執行期間）：成功的之後直接走 https，失敗的之後直接走 http，
# 不會每頁都多等一次。試探只連一次、逾時 `_HTTPS_PROBE_TIMEOUT` 秒、不跑連線診斷。
_HTTPS_OK: dict[str, bool] = {}
_HTTPS_PROBE_TIMEOUT = 8


def _fetch_prefer_https(url: str, *, timeout: int,
                        extra_headers: dict | None = None) -> tuple[bytes, str | None, str]:
    """`_fetch_raw` 的 http→https 升級版，回傳 (位元組, charset, 實際使用的網址)。

    https 失敗（沒開 443、憑證不符、HTTP 錯誤…）就退回原本的 http 網址照常抓。
    """
    if not url.lower().startswith('http://'):
        return (*_fetch_raw(url, timeout=timeout, extra_headers=extra_headers), url)
    host = urlparse(url).netloc.lower()
    https_url = 'https://' + url[len('http://'):]
    known = _HTTPS_OK.get(host)
    if known is not False:
        try:
            if known:
                data = _fetch_raw(https_url, timeout=timeout, extra_headers=extra_headers)
            else:
                data = _fetch_raw(https_url, timeout=min(timeout, _HTTPS_PROBE_TIMEOUT),
                                  extra_headers=extra_headers, retries=0, diagnose=False)
            _HTTPS_OK[host] = True
            return (*data, https_url)
        except Exception:
            if known:
                raise   # 之前 https 可用 → 這次是站台本身的問題，退回 http 也沒用
            _HTTPS_OK[host] = False
    return (*_fetch_raw(url, timeout=timeout, extra_headers=extra_headers), url)


def fetch_url(url: str, *, timeout: int = 20) -> str:
    """發送 HTTP GET 請求，回傳解碼後的 HTML 字串。

    `http://` 網址會先試 `https://`，不通才用 http（見 `_fetch_prefer_https`）。
    自動處理 gzip 壓縮與日文常見編碼（優先採用 HTTP header／<meta> 宣告的
    charset，再退回 utf-8 → cp932 → euc_jis_2004 → euc-jp → shift_jis）。
    FC2 R-18 年齡閘門（`class="age_verify_box_form"`）偵測到時，
    自動帶 Cookie: age_check=1 重試以取得真實內容。
    """
    raw, charset, used_url = _fetch_prefer_https(url, timeout=timeout)
    page_html = _decode_bytes(raw, charset)

    if 'age_verify_box_form' in page_html:
        raw, charset = _fetch_raw(used_url, timeout=timeout,
                                  extra_headers={'Cookie': 'age_check=1'})
        page_html = _decode_bytes(raw, charset)

    return _inject_touhou_content(url, page_html, timeout)


_TOUHOU_API_RE = re.compile(r'href="(/api/chapters/\d+/content)"')
_TOUHOU_ANCHOR_RE = re.compile(r'<div\s+id="c-chapter-content"[^>]*>')


def _inject_touhou_content(url: str, page_html: str, timeout: int) -> str:
    """touhouyaruosure.com：內文不在頁面 HTML 裡，由前端 JS 另抓 ``/api/chapters/N/content``。

    抓頁面時順手抓 API，把回傳的 ``<dl class="thread">`` 插進 ``#c-chapter-content``
    開頭——解析器照一般頁面處理，本機網頁暫存存的也是含內文的完整頁面。
    其他網域、或頁面上找不到 API 連結／容器時原樣回傳；API 抓取失敗照常丟出例外。
    """
    if 'touhouyaruosure.com' not in _resolve_domain(url):
        return page_html
    api_m = _TOUHOU_API_RE.search(page_html)
    anchor = _TOUHOU_ANCHOR_RE.search(page_html)
    if not api_m or not anchor or '<dl class="thread"' in page_html:
        return page_html
    raw, charset = _fetch_raw(urljoin(url, api_m.group(1)), timeout=timeout)
    content = _decode_bytes(raw, charset)
    return page_html[:anchor.end()] + content + page_html[anchor.end():]


# ════════════════════════════════════════════════════════════════
#  共用輔助
# ════════════════════════════════════════════════════════════════

# `rgb(R, G, B)` / `rgba(R, G, B, A)` 形式的顏色值（大小寫不拘、容許空白）
_RGB_FUNC_RE = re.compile(
    r'rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*'
    r'(?:,\s*[\d.]+\s*)?\)',
    re.IGNORECASE,
)


def _canon_color_value(value: str) -> str:
    """把 `rgb()/rgba()` 形式的顏色值正規化為 `#rrggbb`。

    部分站台（例：yaruobook.com）的 inline style 用 `color: rgb(255, 0, 0)`。
    這種寫法夾帶空白與逗號，與工具其他地方一律使用的 `#rrggbb` 不一致，會讓
    下游把標籤內的 `color`、`(255,` 等片段誤認成可翻譯文字。統一成 `#rrggbb`
    後標籤內不再有空白與逗號。非 rgb 形式（`#ff0000`、`red` 等）原樣回傳。
    """
    value = re.sub(r'\s*!important$', '', value.strip(), flags=re.IGNORECASE)
    m = _RGB_FUNC_RE.fullmatch(value)
    if not m:
        return value
    r, g, b = (min(255, int(x)) for x in m.groups())
    return f'#{r:02x}{g:02x}{b:02x}'


def _normalize_color_tags(text: str) -> str:
    """將各種顏色標籤統一為 <span style="color:VALUE"> 格式。

    支援：
    - <span style="...color:VALUE..."> （含混合屬性）
    - <font color="VALUE"> / </font>

    顏色值一律經 `_canon_color_value` 正規化（`rgb()` → `#rrggbb`）；正規化後不在存檔
    白名單（`html_io.is_safe_color_value`）的整個開標籤丟掉，跟沒有 color 的 span 一樣
    ——留著的話存檔時會被跳脫成看得見的 `<span …>` 文字。
    """
    def _span(value: str) -> str:
        value = _canon_color_value(value)
        return f'<span style="color:{value}">' if is_safe_color_value(value) else ''

    # <font color="VALUE"> / <font color=VALUE> → <span style="color:VALUE">
    # 支援帶引號與不帶引號兩種格式（舊式 FC2 模板如 blog105.fc2.com 使用不帶引號）
    text = re.sub(
        r'<font\s+color=(?:"([^"]+)"|([^"\s>]+))[^>]*>',
        lambda m: _span(m.group(1) or m.group(2)),
        text,
    )
    text = text.replace('</font>', '</span>')

    # <span style="...color:VALUE..."> → <span style="color:VALUE">
    def _repl(m: re.Match) -> str:
        style = m.group(1)
        cm = re.search(r'color\s*:\s*([^;"]+)', style)
        if cm:
            return _span(cm.group(1))
        return ''
    # span 可帶其他屬性（himanatokiniyaruo 的骰子結果：
    # `<span style="color:red" data-dice-color="1">`）；只認 style 不正規化的話，
    # 它的 </span> 會在 _cleanup_unmatched_spans 被當成多餘刪掉，紅色延伸到行尾。
    text = re.sub(r'<span\b[^>]*?\sstyle="([^"]*color[^"]*)"[^>]*>', _repl, text)

    return text


_BLACK_SPAN_RE = re.compile(
    r'<span\s+style="color:\s*(?:#0{3,6}|black)\s*">(.*?)</span>',
    re.DOTALL,
)

# 雙向文字控制字元（LRM/RLM、LRE~RLO、LRI~PDI）。部分站點（例：
# yaruobook.com）會在每行 AA 外包 <U+202D>…<U+202C> 以強制左到右排版，
# 這些字元不屬 AA 內容、為不可見控制碼，抽取時一律移除。
_BIDI_RE = re.compile('[\u200e\u200f\u202a-\u202e\u2066-\u2069]')


def _strip_tags_keep_color(text: str) -> str:
    """移除 HTML 標籤，但保留 <span style="color:..."> 和 </span>。

    黑色（#000, #000000, black）的 span 會被移除（只保留內文）。
    同時移除雙向文字控制字元（非 AA 內容的不可見控制碼）。
    """
    text = _normalize_color_tags(text)
    text = _BLACK_SPAN_RE.sub(r'\1', text)
    text = _drop_plain_span_closes(text)
    text = re.sub(r'<(?!span\s+style="color:|/span>)[^>]+>', '', text)
    text = _collapse_same_color_nest(text)
    return _BIDI_RE.sub('', text)


# 同色 span 直接包同色 span：`<span 藍><span 藍>X</span></span>`（中間沒有其他文字）。
_SAME_COLOR_NEST_RE = re.compile(
    r'<span style="color:([^"]*)">\s*<span style="color:\1">'
    r'((?:(?!<span\b|</span>).)*)</span>\s*</span>', re.DOTALL)


def _collapse_same_color_nest(text: str) -> str:
    """同色重複巢狀合併成一層（yaruobook.com ?p=75223：安價引用 `>>9429` 被包三層同色藍）。

    編輯器上色預覽只認單層 span（一個開頭配到第一個結尾），三層巢狀會讓裡面的開頭與
    多出來的結尾當成文字露出來。內層不是同色或中間夾著其他文字的不動（上色意義不同）。
    """
    while True:
        new = _SAME_COLOR_NEST_RE.sub(r'<span style="color:\1">\2</span>', text)
        if new == text:
            return text
        text = new


def _drop_plain_span_closes(text: str) -> str:
    """移除「無顏色 span」對應的 </span>（開標籤稍後由通用規則剝掉）。

    例：yaruobook.com 的 `<span 紅>…<span><span 藍>&gt;&gt;1</span></span>…</span>`，
    若只剝掉中間的 `<span>` 卻留下它的 `</span>`，外層紅色會提早結束。
    找不到對應開標籤的 </span>（開標籤在片段外）照舊保留，交給 _cleanup_unmatched_spans。
    """
    out: list[str] = []
    stack: list[bool] = []  # True = 顏色 span
    last = 0
    for m in re.finditer(r'<span\b[^>]*>|</span>', text):
        tag = m.group(0)
        if tag == '</span>':
            keep = stack.pop() if stack else True
        else:
            keep = True  # 開標籤一律留給後續處理
            stack.append(tag.startswith('<span style="color:'))
        out.append(text[last:m.start()])
        if keep:
            out.append(tag)
        last = m.end()
    out.append(text[last:])
    return ''.join(out)


def _strip_all_tags(text: str) -> str:
    """移除所有 HTML 標籤（不保留任何 span）與雙向文字控制字元。"""
    return _BIDI_RE.sub('', re.sub(r'<[^>]+>', '', text))


_OPEN_COLOR_RE = re.compile(r'<span\s+style="color:[^"]*">')
_CLOSE_COLOR_RE = re.compile(r'</span>')


def _cleanup_unmatched_spans(text: str) -> str:
    """移除不配對的 color span 開/閉標籤。

    處理跨 dt/dd 邊界的 span：
    - 開標籤在作者 dd 中，閉標籤在下一個 dt 中被移除 → 孤兒開標籤
    - 閉標籤在 dd 中，開標籤在 dt 中被移除 → 孤兒閉標籤
    """
    opens = list(_OPEN_COLOR_RE.finditer(text))
    closes = list(_CLOSE_COLOR_RE.finditer(text))

    # 從左到右配對，找出孤兒
    events: list[tuple[int, int, str]] = []  # (pos, end, kind)
    for m in opens:
        events.append((m.start(), m.end(), 'open'))
    for m in closes:
        events.append((m.start(), m.end(), 'close'))
    events.sort(key=lambda e: e[0])

    remove_ranges: list[tuple[int, int]] = []
    stack: list[tuple[int, int]] = []  # open tag (start, end)

    for pos, end, kind in events:
        if kind == 'open':
            stack.append((pos, end))
        else:
            if stack:
                stack.pop()
            else:
                # 孤兒 </span>
                remove_ranges.append((pos, end))

    # 剩餘未關閉的 <span>
    for pos, end in stack:
        remove_ranges.append((pos, end))

    if not remove_ranges:
        return text

    # 從後往前移除
    result = list(text)
    for start, end in sorted(remove_ranges, reverse=True):
        result[start:end] = []
    return ''.join(result)


# 貼文標頭行 — 用於在非 dt/dd 結構中分割貼文
# 支援四種格式：
#   1.「N 名前：NAME[...]」(5ch / FC2 / himana)
#   2.「N ： NAME ： YYYY/MM/DD(...)」(yaruobook / yaruok 等 FC2 變體)
#   3.「N ： NAME  YYYY/MM/DD(...)」(yaruyarach.blog.fc2.com 等 — 名稱與日期間僅空白)
#   4.「N NAME DATE HH:MM:SS ID:XXX」(yaranaioblog.blog.fc2.com 等 — 數字後無 `：`/`名前`)
# 第 2、3 種共用 regex：名稱與日期之間的分隔符 `(?:[：:]|\[[^\]]*\])` 為可選。
# 第 4 種無 `：` 錨點，故以「日期＋時間＋ID:」三段連續結構錨定以降低誤判
# （日期容許 2~4 位年份、`(曜)` 可選；時間 HH:MM:SS、`.ms` 可選）。
_POST_HEADER_RE = re.compile(
    r'^\s*\d+\s*(?:'
    r'(?:名前|Name|自分)\s*[：:]'
    r'|[：:]\s*.+?\s*(?:[：:]|\[[^\]]*\])?\s*\d{4}[/年]'
    r'|\s+\S[^\n]*?\s+\d{1,4}/\d{1,2}/\d{1,2}(?:\([^)]*\))?\s+'
    r'\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\s+ID[：:]'
    r')'
)
_COLOR_SPAN_RE = re.compile(r'<span\s+style="color:[^"]*">|</span>')

# 從標頭提取投稿者名稱：「N 名前：NAME[...]」→ NAME
# `自分`：YomuAA（yomuaa.r401.net）這類「自己まとめ」站台把**作者本人**的貼文
# 標成「N 自分：NAME [] 投稿日：…」，留言則仍是「名前：」；不認得 `自分` 會讓
# 作者自動偵測抓到留言者（名無しさん）、「忽略留言」模式反而把作者整批濾掉。
# 名稱結束於：mail 欄「[…]」、「投稿日」、「E-mail:」欄（yaruocheck.jp「名前： NAME  E-mail:sage ：日期」），
# 或「：日期」——後兩種 v3.07 補上：原本一路吃到行尾，日期與 ID 被併進名稱，
# 每篇都成了不同作者，「忽略留言」只剩第一篇。
_POSTER_NAME_RE = re.compile(
    r'(?:名前|Name|自分)\s*[：:]\s*(.+?)'
    r'(?:\[|投稿日|\s+E-?mail\s*[：:]|\s*[：:]\s*\d{4}[/年]|$)')

# 替代格式 → NAME。名稱與日期之間的分隔符為 `：` / `[...]`（mail 欄，如
# `[sage]`）/ 空白的**任意連續組合**（zero 個以上）：
#   「N ： NAME ： YYYY/MM/DD...」 (yaruobook.jp，冒號分隔)
#   「N : NAME [] YYYY/MM/DD...」 (yarucha，方括號分隔)
#   「N ： NAME  YYYY/MM/DD...」 (yaruyarach，僅空白分隔)
#   「N ： NAME [saga]：YYYY/MM/DD...」 (oreyaruoavalon.blog.2nt.com，mail 欄＋冒號)
# 若僅允許單一可選分隔符，mail 欄會被併入名稱，使同作者因 mail 欄不同
# （[saga] ↔ [sage]）而比對失配、在「忽略留言」模式下被誤跳過。
_POSTER_NAME_RE_ALT = re.compile(
    r'^\s*\d+\s*[：:]\s*(.+?)\s*(?:(?:[：:]|\[[^\]]*\])\s*)*\d{4}[/年]'
)

# 第 4 種格式（數字後無 `：`，名稱與日期僅以空白分隔）→ NAME
_POSTER_NAME_RE_ALT2 = re.compile(
    r'^\s*\d+\s+(\S[^\n]*?)\s+\d{1,4}/\d{1,2}/\d{1,2}(?:\([^)]*\))?\s+'
    r'\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\s+ID[：:]'
)


def _extract_poster_name(header_text: str) -> str:
    """從標頭抽出投稿者名稱（三種格式依序嘗試，失敗回傳空字串）。"""
    m = _POSTER_NAME_RE.search(header_text)
    if not m:
        m = _POSTER_NAME_RE_ALT.search(header_text)
    if not m:
        m = _POSTER_NAME_RE_ALT2.search(header_text)
    if not m:
        return ""
    return re.sub(r'\s+', ' ', m.group(1).strip())


_POST_ID_RE = re.compile(r'ID[：:]\s*([A-Za-z0-9+/.]{4,})')


def _pick_main_author(headers: list[str]) -> str:
    """從依序的投稿標頭判斷主要作者（「忽略留言」未填作者名稱時的自動偵測）。

    1. 基本規則：第一個不含「名無」的名稱（多數站的留言者預設名含「名無」）；
       全是匿名就用第一個名稱。含「名無」的名稱一律不當作者候選。
    2. 防呆（v3.09）：用投稿 ID 分辨「一個人」與「一群人」——作者在一頁裡的貼文
       只橫跨幾天（ID ≤ 5 個、平均每個 ID ≥ 2 篇），留言者預設名是很多人共用（ID
       幾十上百個）。出現下列情況就改用「最像一個人、貼文最多」的其他名稱：
       - 開頭那個名稱只貼了少數幾篇，另一個像同一人的名稱貼文 ≥ 它的 3 倍
         （作者第一篇用錯名稱／打錯 trip，例：「携帯女衒」→「ゆで女衒 ◆E8kwFGHptY」）；
       - 開頭那個名稱本身像一群人（ID ≥ 5 個、幾乎每篇都換 ID），也就是站方的
         留言預設名不含「名無」（例：「yournet.ne.jpで規制だお」）。
       大部分貼文讀不到 ID 的網站維持基本規則。
    快取 3010 頁實測：18 頁改變（全為上述兩種），其餘不變。
    """
    posts = []
    for h in headers:
        name = _extract_poster_name(h)
        if name:
            m = _POST_ID_RE.search(h)
            posts.append((re.sub(r'\s+', ' ', name), m.group(1) if m else None))
    if not posts:
        return ""
    cur = next((n for n, _ in posts if '名無' not in n), posts[0][0])
    if '名無' in cur or sum(1 for _, i in posts if i) < len(posts) * 0.8:
        return cur
    ids: dict[str, list] = {}
    for n, i in posts:
        ids.setdefault(n, []).append(i)

    def _stat(n: str) -> tuple[int, int, float]:
        v = ids[n]
        k = len(set(v))
        return len(v), k, len(v) / k

    cur_n, cur_ids, cur_ratio = _stat(cur)
    crowd = cur_ids >= 5 and cur_ratio < 1.5
    cands = []
    for n in ids:
        if n == cur or '名無' in n:
            continue
        c, k, r = _stat(n)
        if c >= 3 and k <= 5 and r >= 2:
            cands.append((r, c, n))
    if cands:
        _r, c, n = max(cands)
        if c >= 3 * cur_n or crowd:
            return n
    return cur


def _detect_main_author_from_dt(container_html: str) -> str:
    """掃描 dt 區塊的投稿標頭判斷主要作者（規則見 `_pick_main_author`）。

    此偵測僅在自動偵測（未指定 author_name）時使用。
    """
    headers = []
    for post in re.finditer(r'<dt(?:\s[^>]*)?>(.+?)</dt>', container_html, re.DOTALL):
        dt_text = re.sub(r'<[^>]+>', '', post.group(1))
        headers.append(html.unescape(dt_text).strip())
    return _pick_main_author(headers)


def _detect_main_author_from_lines(text_content: str) -> str:
    """掃描以「N 名前：…」行分段的內文判斷主要作者（規則見 `_pick_main_author`）。"""
    headers = []
    for line in text_content.split('\n'):
        clean_line = _COLOR_SPAN_RE.sub('', line)
        if _POST_HEADER_RE.search(clean_line):
            headers.append(clean_line)
    return _pick_main_author(headers)


_NAME_TRAIL_RE = re.compile(r'[\s.．。・,，、]+$')
# trip 碼（◆ 後 8 碼以上）。有些作者每篇換名稱欄、只有 trip 不變（v3.52）。
_TRIP_RE = re.compile(r'◆([A-Za-z0-9./+]{8,})')


def _is_author_post(header_text: str, author_name: str) -> bool:
    """判斷貼文標頭是否屬於指定作者。

    依序嘗試兩種標頭格式提取投稿者名稱：
    1.「N 名前：POSTER_NAME[...]」（5ch 類型）
    2.「N ： POSTER_NAME ： YYYY/MM/DD...」（yaruobook.jp 類型）
    名稱比對時會將連續空白正規化為單一空白，避免 HTML 多空白差異造成失配；
    並會去除名稱尾端常見標點（`.`/`。`/`、` 等），以容許作者在不同貼文偶爾在
    名稱後加 dot 的情況（如 yaruobookshelf 上 `三流 ◆WiAEg3iQI` ↔
    `三流 ◆WiAEg3iQI.`，trip 碼與 ID 相同確認為同一人）。
    作者名稱帶 trip 時，名稱欄不同但 trip 相同也算作者（v3.52；yaruobook.jp
    有作者每篇把名稱欄當標語用、只有 `◆Hr94QM5gdI` 不變）。
    """
    if not author_name:
        return False
    poster_name = _extract_poster_name(header_text)
    if not poster_name:
        return author_name in header_text  # fallback
    target = re.sub(r'\s+', ' ', author_name.strip())
    if poster_name == target:
        return True
    if _NAME_TRAIL_RE.sub('', poster_name) == _NAME_TRAIL_RE.sub('', target):
        return True
    trip = _TRIP_RE.search(target)
    return bool(trip) and trip.group(1) in _TRIP_RE.findall(poster_name)


# 「忽略留言」時保留含骰子的非作者貼文（v3.51；安價的擲骰結果常由讀者貼出）。
# 由 parse_page_html(keep_dice_posts=) 設定；用 ContextVar 而不是逐一加參數到十幾個
# 解析器，各執行緒（網址讀取／自動翻譯同時跑）各自獨立。
_KEEP_DICE_POSTS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    'keep_dice_posts', default=False)
# 骰子格式：【1D10:7】、【2D6:9(4+5)】（語料庫實際只出現這兩種）
_DICE_RE = re.compile(r'【\d+[DdＤｄ]\d+[:：]\d+')


def _has_dice(text: str) -> bool:
    """這則非作者貼文是否因含骰子而保留（開關沒開一律 False）。"""
    return _KEEP_DICE_POSTS.get() and bool(_DICE_RE.search(text))


def _filter_color_by_author(text: str, author_name: str, *, author_only: bool = False) -> str:
    """在無 dt/dd 結構的文字中，僅保留作者貼文的顏色標記。

    以「N 名前：」行作為貼文分界，判斷該貼文是否為指定作者。
    若 author_only=True，則完全跳過非作者的貼文。
    若 author_only=True 但 author_name 為空，會自動以出現次數最多的作者為準。
    """
    if author_only and not author_name:
        author_name = _detect_main_author_from_lines(text)

    lines = text.split('\n')
    clean = [_COLOR_SPAN_RE.sub('', ln) for ln in lines]
    is_header = [bool(_POST_HEADER_RE.search(c)) for c in clean]
    result: list[str] = []
    is_author_block = False
    skip_block = author_only   # 第一個標頭之前的內容：忽略留言時不留

    for i, line in enumerate(lines):
        # 先移除 span 標籤再判斷標頭（標頭行可能被 color span 包住）
        clean_line = clean[i]
        if is_header[i]:
            is_author_block = _is_author_post(clean_line, author_name)
            skip_block = author_only and not is_author_block
            if skip_block and _KEEP_DICE_POSTS.get():
                j = i + 1
                while j < len(lines) and not is_header[j]:
                    j += 1
                skip_block = not _has_dice('\n'.join(clean[i:j]))
            if skip_block:
                continue
            # 標頭行本身不保留顏色
            result.append(clean_line)
        elif is_author_block:
            result.append(line)
        elif not skip_block:
            result.append(clean_line)

    return _cleanup_unmatched_spans('\n'.join(result))


def _extract_dt_dd_posts(
    container_html: str,
    author_name: str = "",
    author_only: bool = False,
) -> list[str]:
    """從含有 <dt>/<dd> 的 HTML 片段提取貼文列表。

    回傳格式：['dt文字\n內文行1\n內文行2', ...]

    若指定 author_name，僅保留該作者貼文的顏色標記；
    其他貼文的 HTML 標籤全部移除。
    若 author_only=True 且指定 author_name，則完全跳過非作者貼文。
    若 author_only=True 但未指定 author_name，會自動以出現次數最多的作者為準。
    """
    if author_only and not author_name:
        author_name = _detect_main_author_from_dt(container_html)

    posts = re.finditer(
        r'<dt(?:\s[^>]*)?>(.+?)</dt>\s*<dd(?:\s[^>]*)?>(.*?)(?=<dt|</dl>|</dd>|$)',
        container_html, re.DOTALL,
    )

    lines_out: list[str] = []
    for post in posts:
        dt_content = post.group(1)
        dt_text = re.sub(r'<[^>]+>', '', dt_content)
        dt_text = html.unescape(dt_text).strip()

        # 判斷是否為指定作者的貼文
        is_author = _is_author_post(dt_text, author_name)

        # 忽略非作者貼文（開了「保留骰子留言」且內含骰子的照留，當一般留言處理）
        if author_only and author_name and not is_author and not _has_dice(
                dt_text + '\n' + html.unescape(re.sub(r'<[^>]+>', '', post.group(2)))):
            continue

        dd_content = post.group(2)
        # 來源 HTML 的字面換行屬排版（瀏覽器在一般流中折疊為空白），AA 真正
        # 的換行一律由 <br> 表示。先把 \r\n 折成單一空白，避免長 AA 行在
        # 來源換行處被誤斷成兩行（例：yaruobook.com 來源把過長行折行）。
        dd_content = re.sub(r'[\r\n]+', ' ', dd_content)
        dd_text = re.sub(r'<br\s*/?>', '\n', dd_content)
        if is_author:
            dd_text = _strip_tags_keep_color(dd_text)
            dd_text = _cleanup_unmatched_spans(dd_text)
        else:
            dd_text = _strip_all_tags(dd_text)
        dd_text = html.unescape(dd_text)
        dd_lines = dd_text.split('\n')
        # 只 trim 尾端空行（避免貼文之間多出空白），保留開頭空行 —
        # 作者貼文中「作者行」與實際內容之間的空行屬於排版，必須保留。
        while dd_lines and not dd_lines[-1].strip():
            dd_lines.pop()
        if dd_lines:
            lines_out.append(dt_text + '\n' + '\n'.join(dd_lines))

    return lines_out


_NAV_DATE_RE = re.compile(r'\((\d{4})/(\d{1,2})/(\d{1,2})\)')


def _is_nav_ascending_by_date(items: list[dict]) -> bool:
    """偵測關聯清單是否已是「舊 → 新」時間順序。

    從每個 item 標題尾端的 `(YYYY/MM/DD)` 抽日期，比較相鄰配對：
    遞增多於遞減即視為已是時間順序。無日期或全相同則回傳 False
    （退回呼叫端既有的 reverse 預設行為）。
    """
    dates: list[tuple[int, int, int]] = []
    for it in items:
        m = _NAV_DATE_RE.search(it.get('title', ''))
        if m:
            dates.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    if len(dates) < 2:
        return False
    asc = sum(1 for i in range(len(dates) - 1) if dates[i] < dates[i + 1])
    desc = sum(1 for i in range(len(dates) - 1) if dates[i] > dates[i + 1])
    return asc > desc


_ENTRY_NO_RE = re.compile(r'blog-entry-(\d+)\.html')


def _is_nav_ascending_by_entry_no(items: list[dict]) -> bool:
    """依網址裡的 FC2 文章編號（`blog-entry-N.html`，發文越晚越大）判斷清單是否已是「舊 → 新」。

    遞增多於遞減才回 True；編號少於 3 個回 False（退回呼叫端既有的 reverse 預設行為）。
    """
    nums = [int(m.group(1)) for it in items
            if (m := _ENTRY_NO_RE.search(it.get('url') or ''))]
    if len(nums) < 3:
        return False
    asc = sum(1 for i in range(len(nums) - 1) if nums[i] < nums[i + 1])
    desc = sum(1 for i in range(len(nums) - 1) if nums[i] > nums[i + 1])
    return asc > desc


# ════════════════════════════════════════════════════════════════
#  解析器：預設格式
# ════════════════════════════════════════════════════════════════

def _parse_default(page_html: str, base_url: str, *, author_name: str = "", author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析預設格式：<div class="article"> + <dl class="relate_dl">。"""
    articles = list(re.finditer(r'<div\s+class="article">', page_html))
    if not articles:
        return None, [], ""

    # relate_dl 之後的 <div class="article"> 屬留言／引用區塊，非內文 → 排除
    m_relate = re.search(r'<dl\s+class="relate_dl[^"]*">', page_html)
    relate_pos = m_relate.start() if m_relate else len(page_html)
    content_articles = [a for a in articles if a.start() < relate_pos] or articles

    def _extract_article(article_html: str) -> str:
        # dt/dd 結構
        lines_out = _extract_dt_dd_posts(
            article_html, author_name=author_name, author_only=author_only)
        if lines_out:
            return '\n\n'.join(lines_out)
        # ── 平面 <span class="aa"> 變體 fallback（無 dt/dd 結構）──
        # 例：burakio002.blog97.fc2.com — 內文塞在多個 <span class="aa"> 內，
        # 以 <br> 分行、貼文之間以 <hr> + 新的 span 分隔；標頭「N 名前：…」
        # 直接寫在內文中。
        flat = article_html
        flat = re.sub(r'<script\b.*?</script>', '', flat, flags=re.DOTALL | re.IGNORECASE)
        flat = re.sub(r'<table\b.*?</table>', '', flat, flags=re.DOTALL | re.IGNORECASE)
        flat = re.sub(r'<a\s[^>]*>.*?</a>', '', flat, flags=re.DOTALL | re.IGNORECASE)
        # 註解整段（含裡面的換行）不算內容——留著會讓後面的折行把註解裡的排版
        # 換行折成空白，內文第一行開頭多一個半形空格（man001 的容器開頭就有一段
        # 【R-18】註解）。
        flat = re.sub(r'<!--.*?-->', '', flat, flags=re.DOTALL)
        # 換行完全比照瀏覽器：**只有 <br> / <hr> 產生換行**，來源 HTML 的字面
        # 換行一律折成空白（瀏覽器在一般流中就是這樣折疊）。先把兩種標籤換成
        # 佔位符，折掉所有字面換行後再還原，才不會把排版用的縮排換行算進去。
        # 這樣連續 <br> 有幾個就留幾行空白——**作者刻意空出來的畫面留白必須
        # 原樣保留**，不能用「連續 N 行以上就壓掉」這種規則猜（v2.53；v2.52 前
        # 以 `\n{3,}→\n\n` 壓掉，man001.blog.2nt.com 一話就少了 900 多行空白）。
        _NL = '\x00'
        # 每行一個 <div>（yaruo-manyoshu.com：AA 每一行包成 `<div>…</div>`，段落間的空行
        # 是 `</div><br><div>`，整頁幾乎不用 <br> 分行）。只看 <br> 會把整張 AA 串成一行。
        # 比照瀏覽器：區塊邊界＝換行（已在行首就不再換）、區塊內最後的 <br> 不另起一行、
        # 區塊頭尾的半形空白／字面換行是排版縮排（不是 U+3000，不能用 \s）。
        # 只在大量出現 `</div><div>` 時啟用，其他站的外框 <div> 不受影響。
        _BLK = '\x01'
        blocky = len(re.findall(r'</div>[ \t\r\n]*<div>', flat)) >= 20
        if blocky:
            flat = re.sub(r'<br\s*/?>[ \t\r\n]*</div>', '</div>', flat)
            flat = re.sub(r'[ \t\r\n]*</?div\b[^>]*>[ \t\r\n]*', _BLK, flat)
        flat = re.sub(r'<hr\b[^>]*/?>', _NL, flat, flags=re.IGNORECASE)
        flat = re.sub(r'<br\s*/?>', _NL, flat)
        # 緊貼換行標籤的字面換行是排版用的（`LINE<br>\r\n`），直接丟掉——折成
        # 空白會讓每行開頭多一個半形空格，AA 的對齊就跑掉半格。夾在行中間的
        # 字面換行才是來源把過長行軟換行，折成空白（等同瀏覽器）。
        flat = re.sub(r'[\r\n]*' + _NL + r'[\r\n]*', _NL, flat)
        flat = re.sub(r'[\r\n]+', ' ', flat)
        flat = flat.replace(_NL, '\n')
        if blocky:
            flat = re.sub('(^|\n)' + _BLK + '+', r'\1', flat)   # 已在行首：不再換行
            flat = re.sub(_BLK + '+', '\n', flat)
        flat = _strip_tags_keep_color(flat)
        flat = html.unescape(flat)
        if author_name or author_only:
            flat = _filter_color_by_author(flat, author_name, author_only=author_only)
        else:
            flat = re.sub(r'<span\s+style="color:[^"]*">|</span>', '', flat)
        out_lines = flat.split('\n')
        while out_lines and not out_lines[0].strip():
            out_lines.pop(0)
        while out_lines and not out_lines[-1].strip():
            out_lines.pop()
        # 安全閥：確認存在貼文標頭行才採用，避免把 cruft 當內文
        if out_lines and any(_POST_HEADER_RE.search(_COLOR_SPAN_RE.sub('', ln))
                             for ln in out_lines):
            return '\n'.join(out_lines)
        return ""

    # 逐一掃描 article 容器：首個常為 iframe 廣告等 cruft（例：
    # oreyaruoavalon.blog.2nt.com 在內文前另有一個 <div class="article">
    # 廣告區塊），取第一個能抽出內文者。
    text_content = ""
    for i, a in enumerate(content_articles):
        end = relate_pos
        if i + 1 < len(content_articles):
            end = min(end, content_articles[i + 1].start())
        text_content = _extract_article(page_html[a.start():end])
        if text_content:
            break

    # 頁面標題
    title_m = re.search(r'<title>([^<]+)</title>', page_html)
    page_title = html.unescape(title_m.group(1)).strip() if title_m else ""
    page_title = re.sub(r'^.*?まとめ\S*\s+', '', page_title)

    # 關聯連結（允許 class 帶額外字樣，如 "relate_dl fc2relate_entry_thumbnail_off"）
    nav_links: list[dict] = []
    relate_m = re.search(r'<dl\s+class="relate_dl[^"]*">(.*?)</dl>', page_html, re.DOTALL)
    if relate_m:
        relate_html = relate_m.group(1)
        for li in re.finditer(
            r'<li\s+class="(relate_li(?:_nolink)?)"[^>]*>(.*?)</li>',
            relate_html, re.DOTALL,
        ):
            li_class = li.group(1)
            li_inner = li.group(2)
            if li_class == 'relate_li':
                a_m = re.search(r'<a\s+href="([^"]+)"[^>]*>([^<]+)</a>', li_inner)
                if a_m:
                    href = urljoin(base_url, a_m.group(1))
                    title = html.unescape(a_m.group(2)).strip()
                    nav_links.append({'title': title, 'url': href, 'is_current': False})
            else:
                title = html.unescape(re.sub(r'<[^>]+>', '', li_inner)).strip()
                nav_links.append({'title': title, 'url': None, 'is_current': True})
        # 多數模板的 relate_dl 是「新 → 舊」→ 反轉；yaruo-manyoshu.com 本來就是
        # 「舊 → 新」，再反轉會讓「下一話」走到上一話（標題沒日期，改看文章編號）
        if not (_is_nav_ascending_by_date(nav_links)
                or _is_nav_ascending_by_entry_no(nav_links)):
            nav_links.reverse()

    # 無 relate_dl（部分 FC2 模板未掛「関連記事」外掛）→ 改由全記事一覽
    # （archives.html サイトマップ）取同分類文章清單當關聯記事。
    if text_content and not nav_links:
        nav_links = _fetch_fc2_sitemap_nav(page_html, base_url)

    return text_content or None, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：himanatokiniyaruo.com
# ════════════════════════════════════════════════════════════════

def _parse_himanatokiniyaruo(page_html: str, base_url: str, *, author_name: str = "", author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 himanatokiniyaruo.com 格式。

    內文：<dt ...> ... </dt><dd> ... </dd> 結構
          （舊模板 <dt id="N">；新模板 <dt><span>N</span> ： 作者 ： …）
    標題：<h2><a class="kjax" ...>TITLE</a></h2>
    關聯：<div class="related-entries"> ... </div>
    """
    # ── 標題 ──
    title_m = re.search(
        r'<h2[^>]*>\s*<a[^>]+class="kjax"[^>]*>([^<]+)</a>\s*</h2>',
        page_html,
    )
    if not title_m:
        # 2026-11 新模板：<h2 class="entry-title"><a href="…" id="entryN">TITLE</a></h2>
        title_m = re.search(
            r'<h2[^>]*class="entry-title"[^>]*>\s*<a[^>]*>([^<]+)</a>\s*</h2>',
            page_html,
        )
    if title_m:
        page_title = html.unescape(title_m.group(1)).strip()
    else:
        # fallback: <title> タグ
        t_m = re.search(r'<title>([^<]+)</title>', page_html)
        page_title = html.unescape(t_m.group(1)).strip() if t_m else ""

    # ── 內文：找第一個 <dt ...> 的所在區段 ──
    # 舊模板用 <dt id="數字">，新模板改為 <dt><span>N</span> ： … 結構，
    # 兩者都以泛用 <dt> 錨定（頁面僅單一 <dl>，無留言區 dt/dd 干擾）。
    first_dt = re.search(r'<dt(?:\s[^>]*)?>', page_html)
    if not first_dt:
        return None, [], page_title

    # 往前找最近的開標籤容器（最多往前 2000 字元）
    search_start = max(0, first_dt.start() - 2000)
    prefix = page_html[search_start:first_dt.start()]

    # 找內文區塊結束點：related div 或 related-entries
    end_m = re.search(
        r'<div\s+class="related[^"]*"',
        page_html[first_dt.start():],
    )
    content_end = first_dt.start() + end_m.start() if end_m else len(page_html)
    content_html = page_html[first_dt.start():content_end]

    # 安全閥：本解析器假設「<dt> 就是貼文標頭」，但它同時是 fallback 串中最泛用
    # 的一個（只靠 <dt> 錨定），未註冊網域的頁面只要有任何 <dt> 就會被它接手。
    # 因此要求「至少一個 <dt> 是貼文標頭」（`_POST_HEADER_RE`），否則回傳 None
    # 交回 dispatcher。本站台自身的 dt 全部命中此條件，不受影響。已知會被擋下的
    # 誤接：
    #   - yomuaa.r401.net：`<dt><span id="koma-N">N</span></dt>` 只是コマ編號，
    #     其 <dd> 的換行是字面換行字元，被 `_extract_dt_dd_posts` 折成空白會
    #     毀掉整篇 AA。
    #   - yaruonichijou.com 等 FC2 站：全頁唯一的 <dt> 是關聯記事區塊的
    #     `<dt class="relate_dt">関連記事</dt>`，接手後只會抽到「関連記事」
    #     四個字加關聯標題清單，把真正的內文（`_parse_fc2blog` 才抓得到）蓋掉。
    dt_texts = [
        html.unescape(re.sub(r'<[^>]+>', '', m.group(1))).strip()
        for m in re.finditer(r'<dt(?:\s[^>]*)?>(.*?)</dt>', content_html, re.DOTALL)
    ]
    if not any(_POST_HEADER_RE.search(t) for t in dt_texts):
        return None, [], page_title

    lines_out = _extract_dt_dd_posts(content_html, author_name=author_name, author_only=author_only)
    text_content = '\n\n'.join(lines_out) if lines_out else None

    # ── 關聯連結 ──
    # 以 <br /> 分段：有 <a> 的段落 → 連結條目；純文字段落 → 當前話（無連結）
    def _parse_related_segments(fragment: str) -> list[dict]:
        items: list[dict] = []
        for seg in re.split(r'<br\s*/?>', fragment):
            a_m = re.search(r'<a\s[^>]*?href="([^"]+)"[^>]*>(.*?)</a>', seg, re.DOTALL)
            if a_m:
                href = urljoin(base_url, a_m.group(1))
                title = html.unescape(re.sub(r'<[^>]+>', '', a_m.group(2))).strip()
                if not title:
                    continue
                is_current = href.rstrip('/') == base_url.rstrip('/')
                items.append({'title': title, 'url': href, 'is_current': is_current})
            else:
                title = html.unescape(re.sub(r'<[^>]+>', '', seg)).strip()
                if title:
                    items.append({'title': title, 'url': None, 'is_current': True})
        return items

    nav_links: list[dict] = []
    related_m = re.search(
        r'<div\s+class="related-entries">(.*?)</div>',
        page_html, re.DOTALL,
    )
    if related_m:
        nav_links.extend(_parse_related_segments(related_m.group(1)))

    # ── 巢狀 div fallback：若原始 regex 未取到連結，改用平衡 div 深度抓取 ──
    if not nav_links:
        start_m = re.search(
            r'<div\s+class="related-entries">', page_html, re.DOTALL,
        )
        if start_m:
            inner_start = start_m.end()
            depth = 1
            pos = inner_start
            while depth > 0 and pos < len(page_html):
                next_open = re.search(r'<div[\s>]', page_html[pos:])
                next_close = re.search(r'</div>', page_html[pos:])
                if next_close is None:
                    break
                if next_open and next_open.start() < next_close.start():
                    depth += 1
                    pos += next_open.start() + 1
                else:
                    depth -= 1
                    if depth == 0:
                        related_html_full = page_html[inner_start:pos + next_close.start()]
                        nav_links.extend(_parse_related_segments(related_html_full))
                    pos += next_close.start() + len('</div>')

    # ── 2026-11 新模板：<ol class="related-entries" id="related-entries"> 每話一個 <li>，
    #    當前話為 <li class="now">（無連結）；同樣是「新 → 舊」 ──
    if not nav_links:
        list_m = re.search(
            r'<(ol|ul)\s[^>]*class="related-entries"[^>]*>(.*?)</\1>',
            page_html, re.DOTALL,
        )
        if list_m:
            for li in re.finditer(r'<li\b([^>]*)>(.*?)</li>', list_m.group(2), re.DOTALL):
                items = _parse_related_segments(li.group(2))
                cls = re.search(r'class="([^"]*)"', li.group(1))
                if cls and 'now' in cls.group(1).split():
                    for it in items:
                        it['is_current'] = True
                nav_links.extend(items)

    # 原始清單為「新 → 舊」（第 N 話 → 第 1 話）；反轉為時間順序，
    # 讓「下一話」按鈕可以 current_idx + 1 正確取得下一集。
    nav_links.reverse()

    return text_content, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：FC2 Blog
# ════════════════════════════════════════════════════════════════

# 部分 FC2 站台的模板未掛「関連記事」外掛（頁面完全沒有 relate_dl），
# 只在 <head> 留下 `<link rel="index" href=".../archives.html">` 的全記事一覽
# （サイトマップ）。該頁以「新 → 舊」列出全站文章、每頁 1000 筆、`?p=N` 分頁，
# 且每筆的 `<li name="CAT_ID" id="CAT_ID">` 帶分類編號 —— 可據此篩出同系列文章
# 當作關聯記事（例：naitomeazirou.fc2.net）。
_FC2_SITEMAP_LINK_RE = re.compile(
    r'<link\s+rel="index"\s+href="([^"]*archives\.html)"', re.IGNORECASE)
_FC2_SITEMAP_ITEM_RE = re.compile(
    r'<li\s+name="(\d+)"\s+id="\d+"\s*>\s*<a\s+href="([^"]+)"[^>]*>(.*?)</a>',
    re.DOTALL | re.IGNORECASE)
_FC2_SITEMAP_MAX_PAGES = 30
# 「目次」頁面（`目次`／`目次２`／`【安価】…　目次６` 等，標題結尾為「目次」＋
# 可選編號）只是連結索引、頁面內沒有任何貼文，解析器抓不到內文；留在關聯記事
# 清單裡會讓使用者（與「下一話」按鈕）停在空白頁 → 一律排除。
# 注意只比對「結尾」且「目次」前為行首或空白，避免誤殺標題含該詞的正常話次。
_FC2_SITEMAP_INDEX_TITLE_RE = re.compile(r'(?:^|[\s　])目次[0-9０-９]*$')


def _fetch_fc2_sitemap_nav(page_html: str, base_url: str) -> list[dict]:
    """（無 relate_dl 的 FC2 站台）改由全記事一覽 archives.html 組出關聯記事。

    逐頁抓取サイトマップ（`archives.html`、`archives.html?p=N`），取出每筆
    `<li name="CAT_ID">` 的分類編號、連結與標題；找出當前文章所屬分類後，
    只保留同分類項目（並排除無內文的「目次」索引頁），並反轉為「舊 → 新」
    時間順序（讓「下一話」可取 `current_idx + 1`）。當前文章
    `is_current=True`、`url=None`。

    找不到 `<link rel="index">`、跨網域、或清單中沒有當前文章時回傳空清單
    （呼叫端維持原本「無關聯記事」的行為）。
    """
    if 'web.archive.org' in base_url:
        return []
    link_m = _FC2_SITEMAP_LINK_RE.search(page_html)
    if not link_m:
        return []
    sitemap_url = urljoin(base_url, html.unescape(link_m.group(1)))
    if urlparse(sitemap_url).netloc != urlparse(base_url).netloc:
        return []

    cur_norm = base_url.split('#')[0].rstrip('/')
    items: list[tuple[str, str, str]] = []   # (分類編號, URL, 標題)
    seen: set[str] = set()
    cur_cat: str | None = None
    for page_num in range(1, _FC2_SITEMAP_MAX_PAGES + 1):
        page_url = sitemap_url if page_num == 1 else f"{sitemap_url}?p={page_num}"
        try:
            sm_html = fetch_url(page_url)
        except Exception:
            break
        added = 0
        for m in _FC2_SITEMAP_ITEM_RE.finditer(sm_html):
            href = urljoin(sitemap_url, html.unescape(m.group(2)))
            if href in seen:
                continue
            seen.add(href)
            title = html.unescape(re.sub(r'<[^>]+>', '', m.group(3))).strip()
            items.append((m.group(1), href, title))
            if href.split('#')[0].rstrip('/') == cur_norm:
                cur_cat = m.group(1)
            added += 1
        # 沒有新項目、或找不到下一頁連結 → 結束
        if added == 0 or not re.search(
                rf'archives\.html\?p={page_num + 1}(?![0-9])', sm_html):
            break

    if cur_cat is None:
        return []

    nav_links: list[dict] = []
    for cat_id, href, title in items:
        if cat_id != cur_cat or _FC2_SITEMAP_INDEX_TITLE_RE.search(title):
            continue
        is_current = href.split('#')[0].rstrip('/') == cur_norm
        nav_links.append({
            'title': title,
            'url': None if is_current else href,
            'is_current': is_current,
        })
    # 來源為「新 → 舊」→ 反轉成時間順序
    nav_links.reverse()
    return nav_links


def _extract_entry_more_nav(page_html: str, base_url: str) -> list[dict]:
    """`<div class="entry-more">` 開頭的話次清單（moremoreyaruo.blog.fc2.com）。

    內文 `<div class="aa">` 之前列出同系列各話：`<a>` 連結以 `<br>` 分隔，目前這一話是
    沒有連結的純文字，清單結束於 `<hr>`。沒有找到「目前這一話」就回空清單。
    """
    m = re.search(r'<div\s+class="entry-more">(.*?)(?:<hr\b|<div\s+class="aa")',
                  page_html, re.DOTALL)
    if not m:
        return []
    items: list[dict] = []
    for seg in re.split(r'<br\s*/?>', m.group(1)):
        a_m = re.search(r'<a\s[^>]*?href="([^"]+)"[^>]*>(.*?)</a>', seg, re.DOTALL)
        if a_m:
            title = html.unescape(re.sub(r'<[^>]+>', '', a_m.group(2))).strip()
            if title:
                items.append({'title': title, 'url': urljoin(base_url, a_m.group(1)),
                              'is_current': False})
        else:
            title = html.unescape(re.sub(r'<[^>]+>', '', seg)).strip()
            if title:
                items.append({'title': title, 'url': None, 'is_current': True})
    if not any(x['is_current'] for x in items) or len(items) < 2:
        return []
    if _is_nav_ascending_by_entry_no(items) or _is_nav_ascending_by_date(items):
        return items
    return items[::-1] if len([x for x in items if x['url']]) >= 3 else items


def _extract_link_rel_nav(page_html: str, base_url: str, page_title: str) -> list[dict]:
    """沒有関連記事清單時，用 `<head>` 的 `<link rel="prev/next">` 湊出前後一話。

    FC2 的 rel="prev" 是**較新**的一篇、rel="next" 是較舊的一篇，而且照全站發文順序，
    會跨到別的作品（yanchor.blog.fc2.com 封存頁的 next 是另一部作品）→ 只保留標題前
    6 個字出現在本頁標題裡的（同系列標題開頭相同）。
    """
    def _link(rel: str) -> dict | None:
        m = re.search(r'<link\s+rel="' + rel + r'"\s+href="([^"]+)"\s+title="([^"]*)"',
                      page_html)
        if not m:
            return None
        title = html.unescape(m.group(2)).strip()
        key = re.sub(r'\s+', '', title)[:6]
        if not key or key not in re.sub(r'\s+', '', page_title):
            return None
        return {'title': title, 'url': urljoin(base_url, m.group(1)), 'is_current': False}

    older, newer = _link('next'), _link('prev')
    if older is None and newer is None:
        return []
    items = [x for x in (older,) if x]
    items.append({'title': page_title, 'url': None, 'is_current': True})
    items += [x for x in (newer,) if x]
    return items


def _fc2_nav(page_html: str, base_url: str, page_title: str) -> list[dict]:
    """FC2 的上下話：関連記事 → entry-more 話次清單 → <link rel="prev/next">，取第一個有的。"""
    return (_extract_fc2_relate_nav(page_html, base_url)
            or _extract_entry_more_nav(page_html, base_url)
            or _extract_link_rel_nav(page_html, base_url, page_title))


def _extract_fc2_relate_nav(page_html: str, base_url: str) -> list[dict]:
    """抽取 FC2 `<dl class="relate_dl">` 關聯記事清單。

    僅匹配 class 恰為 `relate_dl`（可帶空白分隔的額外字樣），排除
    `relate_dl2`（部分站點如 yaranaioblog 的「前後エントリー」區塊，
    內文之前、僅含上下一話），改取真正的「関連記事」清單。
    """
    nav_links: list[dict] = []
    # 同頁可能有好幾個 relate_dl：yarupon.blog134.fc2.com 在真正的「関連記事」前面
    # 另有一個手寫的「一覧」（只連到まとめ頁）→ 優先取含「目前這一話」（relate_li_nolink）的
    blocks = list(re.finditer(r'<dl\s+class="relate_dl(?:\s[^"]*)?">(.*?)</dl>',
                              page_html, re.DOTALL))
    relate_m = next((b for b in blocks if 'relate_li_nolink' in b.group(1)),
                    blocks[0] if blocks else None)
    if relate_m:
        relate_html = relate_m.group(1)
        for li in re.finditer(
            r'<li\s+class="(relate_li(?:_nolink)?)"[^>]*>(.*?)</li>',
            relate_html, re.DOTALL,
        ):
            li_class = li.group(1)
            li_inner = li.group(2)
            # 移除縮圖／視覺連結 span（如 yaranaioblog 的 `<span class="vislin">`
            # 內含一個只寫著「v」的 <a>），避免後面誤取它而非真正的標題連結。
            li_inner = re.sub(
                r'<span\s+class="vislin">.*?</span>', '', li_inner, flags=re.DOTALL)
            if li_class == 'relate_li':
                a_m = re.search(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', li_inner, re.DOTALL)
                if a_m:
                    href = urljoin(base_url, a_m.group(1))
                    title = html.unescape(re.sub(r'<[^>]+>', '', a_m.group(2))).strip()
                    nav_links.append({'title': title, 'url': href, 'is_current': False})
            else:
                title = html.unescape(re.sub(r'<[^>]+>', '', li_inner)).strip()
                nav_links.append({'title': title, 'url': None, 'is_current': True})
        # FC2 各站的 relate_dl 排序不一致：多數為「新 → 舊」需 reverse 取得時間順序，
        # 但部分站點（例：yaruosippu.blog.fc2.com）原始 HTML 已是「舊 → 新」時間順序，
        # 此時 reverse 反而會讓「下一話」按鈕變成上一集。
        # 偵測方式：從標題尾端 `(YYYY/MM/DD)` 抽日期，多數相鄰配對為遞增 → 不 reverse；
        # 無日期或日期皆同 → 再看文章編號（yaruout.blog.fc2.com 標題沒日期、清單已是
        # 「舊 → 新」）→ 都判斷不出來才退回既有「reverse」慣例。
        if not (_is_nav_ascending_by_date(nav_links)
                or _is_nav_ascending_by_entry_no(nav_links)):
            nav_links.reverse()
    return nav_links


def _extract_fc2_num_dd_posts(
    page_html: str, *, author_name: str = "", author_only: bool = False,
) -> str | None:
    """抽取 yarucha.blog.fc2.com 類 FC2 模板的貼文內文。

    此模板無 ently_text/entry_text 等容器；內文置於 `<div class="article">`
    內的 `<span class="aa">`，每則貼文結構為：
        <div><a name="N" class="num">N</a> ： <span class="name"><b>作者</b></span>
             [mail] YYYY/MM/DD(曜) HH:MM:SS.SS ID:XXX<dd>…內文（<br> 分行）…</dd></div>
    合成標準 `<dt>N 標頭</dt><dd>內文</dd>` 後複用 ``_extract_dt_dd_posts``，
    以共用作者過濾／顏色保留邏輯。標頭格式（`N : NAME [] 日期 ID`）由
    ``_POSTER_NAME_RE_ALT`` 涵蓋。
    """
    # 內文邊界：relate_dl（関連記事）之前 —— 其後的 <div class="article"> 為留言區。
    rel = re.search(r'<dl\s+class="relate_dl', page_html)
    region = page_html[:rel.start()] if rel else page_html
    frag = ''.join(
        '<dt>{}{}</dt><dd>{}</dd>'.format(m.group(1), m.group(2), m.group(3))
        for m in re.finditer(
            r'<div><a name="\d+"\s+class="num">(\d+)</a>(.*?)<dd>(.*?)</dd>\s*</div>',
            region, re.DOTALL,
        )
    )
    if not frag:
        return None
    lines_out = _extract_dt_dd_posts(
        '<dl>' + frag + '</dl>', author_name=author_name, author_only=author_only)
    return '\n\n'.join(lines_out) if lines_out else None


def _extract_fc2_plain_dl_posts(
    page_html: str, *, author_name: str = "", author_only: bool = False,
) -> str | None:
    """沒有 ently_text 等容器、內文直接是 dt/dd 的 FC2 模板。

    - yaruout.blog.fc2.com：`<div class="main_body"><dl><br><dt><span>1</span> ： <span style=color>名前</span> ：
      <span>日期</span> <span>ID:…</span></dt><dd> 行1 <br> 行2 <br>…</dd><br><dt …>…</dl>`
      （非作者貼文的 dt/dd 帶 `class="comment_cut"`）。
    - yarucha.blog.fc2.com（2025 年後的模板）：`<div class="aa"><font><dt><a name="N" class="num">N</a> :
      <span class="name">…</span> [] 日期 ID:…</dt><dd> 行 <br> …</dd>`——以前走 `<div class="aa">`
      平面流程，dt 不換行，標頭和第一行 AA 黏在一起。
    範圍取到 fc2button-clap／relate_dl 之前，從第一個命中 `_POST_HEADER_RE` 的 `<dt>` 開始。

    `<br>` 前後各一個半形空白是 2ch dat 的分隔格式（` <br> `），瀏覽器會把行首行尾的
    空白折掉 → 逐行剝除行首行尾 ASCII 空白（AA 對齊用全形空白 U+3000，不受影響）。
    """
    end = re.search(r'<div\s+class="fc2button-clap|<dl\s+class="relate_dl', page_html)
    region = page_html[:end.start()] if end else page_html
    dt_m = None
    for m in re.finditer(r'<dt\b[^>]*>(.*?)</dt>', region, re.DOTALL):
        head = html.unescape(re.sub(r'<[^>]+>', '', m.group(1)))
        if _POST_HEADER_RE.search(head):
            dt_m = m
            break
    if dt_m is None:
        return None
    lines_out = _extract_dt_dd_posts(
        '<dl>' + region[dt_m.start():], author_name=author_name, author_only=author_only)
    if not lines_out:
        return None
    text = '\n\n'.join(lines_out)
    return '\n'.join(ln.strip(' ') for ln in text.split('\n'))


def _parse_fc2blog(page_html: str, base_url: str, *, author_name: str = "", author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 FC2 Blog 格式（含 web.archive.org 封存版）。

    內文：<div class="ently_text">、<div class="entry_text">、<div class="entry_body">、
          <div class="eBody"> 或 <div class="entryblock">（tonarinoaa.blog136.fc2.com
          等 FC2 舊版模板），截止於 fc2button-clap div 或 relate_dl。
    標題：<title>...</title>
    關聯：<dl class="relate_dl ..."> 中的 <li class="relate_li">
    """
    # ── 標題 ──
    title_m = re.search(r'<title>([^<]+)</title>', page_html)
    page_title = html.unescape(title_m.group(1)).strip() if title_m else ""

    # ── 內文 ──（支援多種 FC2 模板：ently_text / entry_text / entry_body / eBody）
    # eBody 變體（例：chronoyaruo.blog.fc2.com）以多個 <div class="aa"> 容納內文、
    # <br> 分行，且續篇貼文另置於 <div class="eBody" id="more"> —— 兩段之間沒有
    # 邊界標記，會一併被 fc2button-clap / relate_dl 終止點涵蓋進來。
    # 另：長期未更新的 FC2 blog 會在文章前插入「スポンサーサイト」廣告區塊，
    # 它同樣是 <div class="ently_text">（內含 sita_rss / counter script 等 cruft），
    # 因此逐一掃描所有容器，取第一個內文含貼文標頭的；都沒有則退回第一個。
    _end_re = re.compile(
        r'<div\s+class="fc2button-clap[^"]*"'
        r'|<dl\s+class="relate_dl'
        r'|<!--/ently_text-->'
        r'|<!--/entry_body-->'
        r'|<!--/entry_text-->'
        r'|<!--/eBody-->'
    )

    # res_h/res_b 結構（例：yaranaioblog.blog.fc2.com）：每則貼文為
    # <div class="res_h">標頭</div><div class="res_b">內文</div>，來源 HTML 帶
    # <br>\r\n + 縮排空白。此結構下換行一律由 <br> 與 <div> 邊界決定，
    # 來源的 \r\n 純屬排版，須移除以免產生空行；行首 ASCII 縮排另於主流程剝除。
    _res_struct = 'class="res_h"' in page_html

    def _extract_body(start_idx: int, max_end: int | None = None) -> str:
        rest = page_html[start_idx:]
        em = _end_re.search(rest)
        body_end = em.start() if em else len(rest)
        # 若有下一個容器的起點，以兩者較小值為實際邊界，避免當前容器的終止點
        # 越過下一個容器（兩容器共享同一 fc2button-clap 終點時會發生）。
        if max_end is not None:
            body_end = min(body_end, max_end - start_idx)
        raw = rest[:body_end]
        # 移除非內文元素：<script>（FC2 計數器/blogroll）、<a>...</a>（導覽連結）
        raw = re.sub(r'<script\b.*?</script>', '', raw, flags=re.DOTALL | re.IGNORECASE)
        # 貼文編號錨點 `<a name="1">1</a>`（yarupon.blog134.fc2.com）不是導覽連結，
        # 保留編號——刪掉的話標頭只剩「 ： ◆trip：日期」，作者判定與「僅作者」全失效。
        # 被安価選中的編號外面另包 `<strong><span style=color>`，一併拿掉只留數字
        raw = re.sub(r'<a\s+name="(\d+)"[^>]*>(?:<[^>]+>)*\1(?:<[^>]+>)*</a>', r'\1', raw)
        raw = re.sub(r'<a\s[^>]*>.*?</a>', '', raw, flags=re.DOTALL)
        # 貼文內文包在 `<p> 內文…</p>`（yarupon）：<p> 後的半形空白在瀏覽器裡會被折掉，
        # 留著就變成行首多一格
        raw = re.sub(r'(<p\b[^>]*>)[ \t]+', r'\1', raw)
        if _res_struct:
            # <br> 與 <div> 開標籤皆視為換行；移除所有來源 \r\n 後再還原，
            # 確保只有 <br>/<div> 邊界產生換行（res_h、res_b 不會黏成同一行）。
            raw = re.sub(r'<br\s*/?>', '\x00', raw)
            raw = re.sub(r'<div\b[^>]*>', '\x00', raw)
            raw = raw.replace('\r', '').replace('\n', '')
            txt = _strip_tags_keep_color(raw).replace('\x00', '\n')
        else:
            txt = re.sub(r'<br\s*/?>', '\n', raw)
            txt = _strip_tags_keep_color(txt)
        return html.unescape(txt)

    def _has_post_header(txt: str) -> bool:
        return any(_POST_HEADER_RE.search(_COLOR_SPAN_RE.sub('', ln))
                   for ln in txt.split('\n'))

    containers = list(re.finditer(
        r'<div\s+class="(?:ently_text|entry_text|entry_body|eBody|entryblock|textar-aa'
        r'|mainEntryBody)"[^>]*>', page_html))
    if not containers:
        # yarucha.blog.fc2.com 類模板無上述容器，內文改用
        # <div class="article"><span class="aa"> 內的 <a name/num> + <dd> 結構。
        text_content = _extract_fc2_num_dd_posts(
            page_html, author_name=author_name, author_only=author_only)
        # yaruout／新版 yarucha：內文直接是 dt/dd（見 _extract_fc2_plain_dl_posts）
        if not text_content:
            text_content = _extract_fc2_plain_dl_posts(
                page_html, author_name=author_name, author_only=author_only)
        # moremoreyaruo.blog.fc2.com：也沒有上述容器，內文是 entry-more 話次清單之後的
        # <div class="aa">（<br> 分行、內含「N 名前：」標頭）→ 改用它當容器走下面的流程
        aa_divs = ([] if text_content else
                   list(re.finditer(r'<div\s+class="aa"[^>]*>', page_html)))
        if not aa_divs:
            return text_content, _fc2_nav(page_html, base_url, page_title), page_title
        containers = aa_divs

    # 兩步策略：
    # Step 1. 以「下一個容器起點」為上限 bounded 掃描，找出第一個含貼文標頭的容器
    #         （避免被廣告/スポンサーサイト 區塊騙到：廣告區塊與正文共享同一
    #          fc2button-clap 終止點，若不設上限，廣告容器的範圍會一路延伸到
    #          正文，讓 _has_post_header 在廣告容器中誤命中正文的標頭）。
    # Step 2. 找到正確起點後，改以 **無上限** 抽取，讓終止點自然延伸到
    #         fc2button-clap / relate_dl，自動涵蓋 eBody id="more" 等連續區段。
    fallback_text: str | None = None
    first_real_cm = None
    for i, cm in enumerate(containers):
        next_start = containers[i + 1].start() if i + 1 < len(containers) else None
        bounded = _extract_body(cm.end(), max_end=next_start)
        if fallback_text is None:
            fallback_text = bounded
        if _has_post_header(bounded):
            first_real_cm = cm
            break

    if first_real_cm is not None:
        content_text = _extract_body(first_real_cm.end())  # unbounded，涵蓋連續區段
    else:
        content_text = fallback_text or _extract_body(containers[0].end())

    # 依作者名稱過濾顏色：非作者貼文移除 color span（或完全跳過）
    # 若勾了忽略留言但未指定作者，交由 _filter_color_by_author 自動偵測
    # 未指定作者時：保留所有 color span（讓站方的作者標色等原色顯示），
    # 但仍需呼叫 _cleanup_unmatched_spans 清除 <span class="aa"> 等外層
    # span 被 _strip_tags_keep_color 剝掉開標籤後殘留的孤兒 </span>。
    if author_name or author_only:
        content_text = _filter_color_by_author(content_text, author_name, author_only=author_only)
    else:
        content_text = _cleanup_unmatched_spans(content_text)

    # HTML 縮排的 tab 字元在 strip tags 後殘留；AA 藝術用全形空格（U+3000）而非 tab，
    # 可以安全移除所有 ASCII tab。需在 _cleanup_unmatched_spans 之後執行，否則
    # 孤兒 </span> 可能擋在 tab 前面導致 "^\t+" 行首匹配失效。
    content_text = content_text.replace('\t', '')

    # res_h/res_b 結構：行首 ASCII 空白為 HTML 來源縮排（AA 對齊用全形空格
    # U+3000，不受影響），逐行剝除；<div>/<br> 邊界堆出的多餘空行壓回一行。
    if _res_struct:
        # 先逐行剝除行首 ASCII 空白（空白-only 行因此變為真正空行），
        # 再把 <div>/<br> 邊界堆出的多餘空行壓回最多一行。
        content_text = '\n'.join(ln.lstrip(' ') for ln in content_text.split('\n'))
        content_text = re.sub(r'\n{3,}', '\n\n', content_text)

    lines = content_text.split('\n')
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    text_content = '\n'.join(lines) if lines else None

    # ── 關聯連結 ──
    nav_links = _fc2_nav(page_html, base_url, page_title)

    return text_content or None, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：yaruobook.jp
# ════════════════════════════════════════════════════════════════

def _parse_yaruobook(page_html: str, base_url: str, *, author_name: str = "", author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 yaruobook.jp 格式（亦涵蓋 yaruohiroba.com 等共用 dt/dd 結構的站點）。

    內文：<dt class="author-res-dt"> ... </dt><dd class="author-res"> ... </dd>
    標頭格式：「N ： AUTHOR ： YYYY/MM/DD(曜) HH:MM:SS.SS ID:XXX」
    標題：<title>...</title>
    關聯：<ul class="relatedPostsWrap relatedPostsPrev/Next">，<li class="currentPost"> 標記當前話；
          若無此結構，改解析 <ul class="related-list">（yaruohiroba.com，
          <li class="related-current"> 標記當前話、清單已為時間順序）。
    """
    # ── 標題 ──
    title_m = re.search(r'<title>([^<]+)</title>', page_html)
    page_title = html.unescape(title_m.group(1)).strip() if title_m else ""
    # 去除常見站名後綴
    page_title = re.sub(r'\s*[\|｜\-－–—]\s*やる夫ブック.*$', '', page_title)

    # ── 內文區塊 ──
    first_m = re.search(r'<dt\s+[^>]*class="[^"]*author-res-dt', page_html)
    if not first_m:
        # 備援機制：針對無特定 class 標籤或早期文章，尋找包含「<dt>...數字...：...年份」的標準安價發言
        # 容許數字與冒號之間存在 HTML 標籤 (例如：<span>2175</span> ：)
        first_m = re.search(r'<dt[^>]*>(?:\s|<[^>]+>)*\d+(?:\s|<[^>]+>)*[：:].*?\d{4}[/年]', page_html)
        if not first_m:
            return None, [], page_title

    end_m = re.search(
        r'<div\s+[^>]*class="[^"]*widget-single-content-bottom'
        r'|<ul\s+[^>]*class="[^"]*relatedPostsWrap'
        r'|<div\s+[^>]*class="[^"]*related-section',
        page_html[first_m.start():],
    )
    content_end = first_m.start() + end_m.start() if end_m else len(page_html)
    content_html = page_html[first_m.start():content_end]

    lines_out = _extract_dt_dd_posts(content_html, author_name=author_name, author_only=author_only)
    text_content = '\n\n'.join(lines_out) if lines_out else None

    # ── 關聯連結 ──
    def _parse_related_ul(ul_html: str) -> list[dict]:
        items: list[dict] = []
        for li in re.finditer(
            r'<li(?:\s+[^>]*class="([^"]*)")?[^>]*>(.*?)</li>',
            ul_html, re.DOTALL,
        ):
            li_class = li.group(1) or ""
            li_inner = li.group(2)
            is_current = 'currentPost' in li_class
            a_m = re.search(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', li_inner, re.DOTALL)
            if a_m:
                href = urljoin(base_url, a_m.group(1))
                title = html.unescape(re.sub(r'<[^>]+>', '', a_m.group(2))).strip()
                if title:
                    items.append({'title': title, 'url': href, 'is_current': is_current})
            else:
                title = html.unescape(re.sub(r'<[^>]+>', '', li_inner)).strip()
                if title:
                    items.append({'title': title, 'url': None, 'is_current': is_current})
        return items

    nav_links: list[dict] = []
    prev_m = re.search(
        r'<ul\s+[^>]*class="[^"]*relatedPostsWrap\s+relatedPostsPrev[^"]*"[^>]*>(.*?)</ul>',
        page_html, re.DOTALL,
    )
    next_m = re.search(
        r'<ul\s+[^>]*class="[^"]*relatedPostsWrap\s+relatedPostsNext[^"]*"[^>]*>(.*?)</ul>',
        page_html, re.DOTALL,
    )
    # Prev 區塊原始順序為 [currentPost, 前一話, 前前話, ...]（當前最前，舊話倒序）；
    # 反轉後變 [..., 前前話, 前一話, currentPost]，再接 Next 即為時間順序，
    # 讓「下一話」按鈕可正確以 current_idx + 1 取得下一集。
    if prev_m:
        nav_links.extend(reversed(_parse_related_ul(prev_m.group(1))))
    if next_m:
        nav_links.extend(_parse_related_ul(next_m.group(1)))

    # ── related-list 變體（例：yaruohiroba.com）──
    # 無 relatedPostsWrap 時，改解析 <ul class="related-list">：
    #   <li class=""><a href="URL">TITLE</a></li>          → 其他話
    #   <li class="related-current"><strong>TITLE</strong> → 當前話（無連結）
    # 清單原始順序已是「舊 → 新」時間順序，不需反轉。
    if not nav_links:
        rl_m = re.search(
            r'<ul\s+class="related-list">(.*?)</ul>', page_html, re.DOTALL)
        if rl_m:
            for li in re.finditer(
                r'<li\s+class="([^"]*)"[^>]*>(.*?)</li>', rl_m.group(1), re.DOTALL):
                li_class = li.group(1)
                li_inner = li.group(2)
                is_current = 'related-current' in li_class
                a_m = re.search(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', li_inner, re.DOTALL)
                if a_m:
                    href = urljoin(base_url, a_m.group(1))
                    title = html.unescape(re.sub(r'<[^>]+>', '', a_m.group(2))).strip()
                    if title:
                        nav_links.append({'title': title, 'url': href, 'is_current': is_current})
                else:
                    title = html.unescape(re.sub(r'<[^>]+>', '', li_inner)).strip()
                    if title:
                        nav_links.append({'title': title, 'url': None, 'is_current': is_current})

    return text_content, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：yaruobook.net（早期 HTML 數字字元引用版本）
# ════════════════════════════════════════════════════════════════

def _parse_yaruobook_net(page_html: str, base_url: str, *,
                         author_name: str = "",
                         author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 yaruobook.net 格式（含早期以 HTML 數字字元引用編碼的文章）。

    內文：<div id="entry-content" class="entry-content ..."> 內的 <dl>/<dt>/<dd>。
    早期文章中「：」等符號以 `&#65306;` 等 numeric character reference 呈現，
    由 `_extract_dt_dd_posts` 內部的 `html.unescape` 正規化後即可用現有
    `_POST_HEADER_RE` / `_POSTER_NAME_RE_ALT` 處理。
    關聯：沿用 `yaruobook.jp` 的 `<ul class="relatedPostsWrap relatedPostsPrev/Next">` 結構。
    """
    # ── 標題 ──
    title_m = re.search(r'<title>([^<]+)</title>', page_html)
    page_title = html.unescape(title_m.group(1)).strip() if title_m else ""
    page_title = re.sub(r'\s*[\|｜\-－–—]\s*やる夫ブック.*$', '', page_title)

    # ── 內文區塊 ──
    start_m = re.search(r'<div\s+id="entry-content"[^>]*>', page_html)
    if not start_m:
        return None, [], page_title

    end_m = re.search(
        r'<div\s+id="custom_html-'
        r'|<div\s+[^>]*class="[^"]*widget-single-content-bottom'
        r'|<ul\s+[^>]*class="[^"]*relatedPostsWrap',
        page_html[start_m.end():],
    )
    content_end = start_m.end() + end_m.start() if end_m else len(page_html)
    content_html = page_html[start_m.end():content_end]

    lines_out = _extract_dt_dd_posts(
        content_html, author_name=author_name, author_only=author_only)
    text_content = '\n\n'.join(lines_out) if lines_out else None

    # ── 關聯連結 ──
    def _parse_related_ul(ul_html: str) -> list[dict]:
        items: list[dict] = []
        for li in re.finditer(
            r'<li(?:\s+[^>]*class="([^"]*)")?[^>]*>(.*?)</li>',
            ul_html, re.DOTALL,
        ):
            li_class = li.group(1) or ""
            li_inner = li.group(2)
            is_current = 'currentPost' in li_class
            a_m = re.search(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', li_inner, re.DOTALL)
            if a_m:
                href = urljoin(base_url, a_m.group(1))
                title = html.unescape(re.sub(r'<[^>]+>', '', a_m.group(2))).strip()
                if title:
                    items.append({'title': title, 'url': href, 'is_current': is_current})
            else:
                title = html.unescape(re.sub(r'<[^>]+>', '', li_inner)).strip()
                if title:
                    items.append({'title': title, 'url': None, 'is_current': is_current})
        return items

    nav_links: list[dict] = []
    prev_m = re.search(
        r'<ul\s+[^>]*class="[^"]*relatedPostsWrap\s+relatedPostsPrev[^"]*"[^>]*>(.*?)</ul>',
        page_html, re.DOTALL,
    )
    next_m = re.search(
        r'<ul\s+[^>]*class="[^"]*relatedPostsWrap\s+relatedPostsNext[^"]*"[^>]*>(.*?)</ul>',
        page_html, re.DOTALL,
    )
    # Prev 結構與 yaruobook.jp 相同：[currentPost, 前一話, 前前話, ...]；
    # 反轉後變 [..., 前前話, 前一話, currentPost]，再接 Next 即為時間順序。
    if prev_m:
        nav_links.extend(reversed(_parse_related_ul(prev_m.group(1))))
    if next_m:
        nav_links.extend(_parse_related_ul(next_m.group(1)))

    return text_content, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：yaruo-matome.com
# ════════════════════════════════════════════════════════════════

def _parse_yaruo_matome(page_html: str, base_url: str, *,
                        author_name: str = "",
                        author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 yaruo-matome.com 格式。

    內文：<div id="entry-content" class="entry-content"> 內的 <dt>/<dd>。
    標頭格式：「N ：<font color="green">NAME</font>：YYYY/MM/DD(曜) HH:MM:SS ID:XXX」
    （<font color> 標籤由 _strip_tags_keep_color 轉換為 color span）
    關聯：<ul class="nexe-prev-post"> — <li><a> 為其他話，<li><span> 為當前話（無連結）。
    清單原始順序為「最新話 → 舊話 → 當前話」，反轉後即為時間順序。
    """
    # ── 標題 ──
    title_m = re.search(r'<title>([^<]+)</title>', page_html)
    page_title = html.unescape(title_m.group(1)).strip() if title_m else ""
    # 去除常見站名後綴（「タイトル - やる夫まとめ」等）
    page_title = re.sub(r'\s*[\|｜\-－–—]\s*.{0,20}まとめ.*$', '', page_title)

    # ── 內文區塊：找 <div ... id="entry-content" ...> ──
    start_m = re.search(r'<div\b[^>]*\bid="entry-content"[^>]*>', page_html)
    if not start_m:
        return None, [], page_title

    # 截止點：關聯記事列表或其他常見頁尾區塊
    end_m = re.search(
        r'<ul\b[^>]*\bclass="[^"]*nexe-prev-post'
        r'|<div\b[^>]*\bclass="[^"]*wp-block-related'
        r'|<div\b[^>]*\bid="comments"',
        page_html[start_m.end():],
    )
    content_end = start_m.end() + end_m.start() if end_m else len(page_html)
    content_html = page_html[start_m.end():content_end]

    # WordPress が <br /> の直後に source HTML の改行を挿入するため、
    # <br />\n が後で \n\n（空行）になるのを防ぐ。
    content_html = re.sub(r'<br\s*/?>[ \t]*\n', '<br />', content_html)
    # WordPress 會把 <dd> 內容切成一堆 <p>，**排版用的空行是 `<p> &nbsp;</p>`**
    # （瀏覽器裡每個 <p> 各佔一行，只有 &nbsp; 的那幾個就是作者刻意空的行）。
    # `_extract_dt_dd_posts` 只把 <br> 當換行、去標籤時 </p> 邊界會整個消失，
    # 那些空行就被併進前一行的文字裡不見了 → 先把 </p> 也當成換行。
    # 只在本 parser 做這個轉換：`_extract_dt_dd_posts` 是多站共用的。
    content_html = re.sub(r'</p\s*>', '<br />', content_html, flags=re.IGNORECASE)

    lines_out = _extract_dt_dd_posts(
        content_html, author_name=author_name, author_only=author_only)
    text_content = '\n\n'.join(lines_out) if lines_out else None

    # ── 平面 <p>...<br/>... 變體 fallback（無 dt/dd 結構）──
    # 例：yaruo-matome.com/archives/21514 — 整批貼文塞在一個 <p> 內，
    # 每行前綴 `.` 是防瀏覽器壓縮空行的占位符。標頭格式為
    # 「.N ： AUTHOR ： YYYY/MM/DD(曜) HH:MM:SS.ms ID:XXX」（dot 前綴）。
    # 僅在 dt/dd 抽取失敗時啟用，避免影響既有正常頁面。
    if not text_content:
        flat = content_html
        # 移除非內文元素（書籤按鈕、收藏連結 span）
        flat = re.sub(r'<button\b[^>]*>.*?</button>', '', flat, flags=re.DOTALL)
        flat = re.sub(
            r"<span\b[^>]*\bclass=['\"][^'\"]*wpfp[^'\"]*['\"][^>]*>.*?</span>",
            '', flat, flags=re.DOTALL,
        )
        flat = re.sub(r'<br\s*/?>', '\n', flat)
        flat = _strip_tags_keep_color(flat)
        flat = html.unescape(flat)
        # 每行去除首字 `.`（防壓縮占位）。第一行常被 <p> 的 HTML 縮排塞入
        # 行首 tab／空白（如 `\t\t\t.3825 ：…`），需連同其前的 ASCII 空白一併
        # 吸收，否則占位點殘留會使該樓標頭 `_POST_HEADER_RE` 失配、在「忽略
        # 留言」模式下被整段跳過（AA 對齊用全形 U+3000，行首 ASCII 空白屬縮排可去）。
        flat_lines = [re.sub(r'^[ \t]*\.', '', ln) for ln in flat.split('\n')]
        flat = '\n'.join(flat_lines)
        if author_name or author_only:
            flat = _filter_color_by_author(
                flat, author_name, author_only=author_only)
        else:
            flat = re.sub(r'<span\s+style="color:[^"]*">|</span>', '', flat)
        out_lines = flat.split('\n')
        while out_lines and not out_lines[0].strip():
            out_lines.pop(0)
        while out_lines and not out_lines[-1].strip():
            out_lines.pop()
        # 確認真的取到貼文（標頭行存在）才採用，避免把純 cruft 當內文
        if out_lines and any(_POST_HEADER_RE.search(_COLOR_SPAN_RE.sub('', ln))
                             for ln in out_lines):
            text_content = '\n'.join(out_lines)

    # ── 關聯連結 ──
    nav_links: list[dict] = []
    ul_m = re.search(
        r'<ul\b[^>]*\bclass="[^"]*nexe-prev-post[^"]*"[^>]*>(.*?)</ul>',
        page_html, re.DOTALL,
    )
    if ul_m:
        for li in re.finditer(r'<li[^>]*>(.*?)</li>', ul_m.group(1), re.DOTALL):
            li_inner = li.group(1)
            a_m = re.search(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', li_inner, re.DOTALL)
            if a_m:
                href = urljoin(base_url, a_m.group(1))
                title = html.unescape(re.sub(r'<[^>]+>', '', a_m.group(2))).strip()
                if title:
                    nav_links.append({'title': title, 'url': href, 'is_current': False})
            else:
                # <span> のみ（リンクなし）→ 当前話
                title = html.unescape(re.sub(r'<[^>]+>', '', li_inner)).strip()
                if title:
                    nav_links.append({'title': title, 'url': None, 'is_current': True})
        # 原始清單為「最新話 → … → 當前話」；反轉為時間順序，
        # 讓「下一話」按鈕可以 current_idx + 1 正確取得下一集。
        nav_links.reverse()

    return text_content, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：livedoor Blog
# ════════════════════════════════════════════════════════════════

def _parse_livedoor(page_html: str, base_url: str, *,
                    author_name: str = "",
                    author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 livedoor Blog（blog.livedoor.jp）格式。

    內文：<div class="textar-aa"><span class="aa"> … </span>，以 <br> 分行，
          截止於 <br clear="all">。
    標題：<h3 class="title"> 內文字（去除 <span class="s"> 分類連結）。
    關聯：此站無「關聯記事」區塊，僅在最後一則貼文尾端嵌入下一話的
          <a href=".../archives/N.html">；僅取內文**尾段**的 archives 連結
          （內文開頭常另有「同作者さんの作品」推薦區塊，須排除），置於
          當前話之後。
    """
    _TAIL_WINDOW = 5000  # 內文尾段範圍：尾端話次連結必落於此，開頭推薦區塊則否
    # ── 標題 ──
    title_m = re.search(r'<h3\s+class="title">(.*?)</h3>', page_html, re.DOTALL)
    if title_m:
        t = re.sub(r'<span\s+class="s">.*?</span>', '', title_m.group(1), flags=re.DOTALL)
        page_title = html.unescape(re.sub(r'<[^>]+>', '', t)).strip()
    else:
        tm = re.search(r'<title>([^<]+)</title>', page_html)
        page_title = html.unescape(tm.group(1)).strip() if tm else ""

    # ── 內文容器 ──
    cm = re.search(r'<div\s+class="textar-aa">', page_html)
    if not cm:
        return None, [], page_title
    rest = page_html[cm.end():]
    em = re.search(r'<br\s+clear="all"', rest)
    body_html = rest[:em.start()] if em else rest

    # ── 關聯連結（內文尾段的 archives 連結 = 後續話次）──
    nav_links: list[dict] = []
    tail_start = len(body_html) - _TAIL_WINDOW
    for a in re.finditer(
        r'<a\s+href="([^"]*/archives/\d+\.html)"[^>]*>(.*?)</a>',
        body_html, re.DOTALL,
    ):
        if a.start() < tail_start:
            continue  # 開頭「同作者さんの作品」推薦區塊，非後續話次
        href = urljoin(base_url, a.group(1))
        if href.rstrip('/') == base_url.rstrip('/'):
            continue
        a_title = html.unescape(re.sub(r'<[^>]+>', '', a.group(2))).strip()
        if a_title:
            nav_links.append({'title': a_title, 'url': href, 'is_current': False})
    if nav_links:
        nav_links.insert(0, {'title': page_title, 'url': None, 'is_current': True})

    # ── 內文抽取（flat：<br>→\n、保留 color span）──
    raw = re.sub(r'<script\b.*?</script>', '', body_html, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r'<a\s[^>]*>.*?</a>', '', raw, flags=re.DOTALL)
    raw = raw.replace('\r', '')
    # 來源 HTML 每行為 `LINE<br>\n`：<br> 才是真正換行，其後的排版換行須一併
    # 吸收，否則每行會多出一個空行。<br><br> 等連續換行仍各自保留為空行。
    txt = re.sub(r'<br\s*/?>[ \t]*\n?', '\n', raw)
    txt = _strip_tags_keep_color(txt)
    txt = html.unescape(txt)
    if author_name or author_only:
        txt = _filter_color_by_author(txt, author_name, author_only=author_only)
    else:
        txt = _cleanup_unmatched_spans(txt)
    txt = txt.replace('\t', '')

    lines = txt.split('\n')
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    text_content = '\n'.join(lines) if lines else None

    return text_content, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：asitayaruo.com
# ════════════════════════════════════════════════════════════════

# 關聯記事最多顯示幾話（見 _parse_asitayaruo docstring「關聯」）
_ASITAYARUO_NAV_MAX = 10

# 無 dt/dd 的平面變體（例 ?p=2030）標頭：「NAME ◆trip YYYY/MM/DD(曜) HH:MM:SS ID:XXX」，
# **沒有樓層號**。行首必須是非空白字元（AA 行以全形空格開頭，不會誤中）。
_ASITAYARUO_FLAT_HEADER_RE = re.compile(
    r'^\S[^\n]*?\s+\d{2,4}/\d{1,2}/\d{1,2}(?:\([^)]*\))?\s+'
    r'\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\s+ID[：:]')


def _asitayaruo_flat_posts(content_html: str, author_name: str,
                           author_only: bool) -> list[str]:
    """asitayaruo.com 無 dt/dd 的平面變體：一則貼文＝標頭行開頭的 `<p>`，
    之後不以標頭開頭的 `<p>` 是同一則的續段（段落之間＝空一行）。

    只取純 `<p>` 段落，內文後的廣告區塊（`<div id="asita-…" aria-label="広告">`）
    自然排除。分組後組成 dt/dd 交給 `_extract_dt_dd_posts`，作者判斷、顏色、
    忽略留言與 dt/dd 版一致；標頭沒有樓層號，共用的名稱抽取 regex 認不得，
    故 dt 前面暫時補「0 」（符合第 4 種標頭格式），輸出前再去掉。
    找不到任何標頭時回傳空列表（安全閥）。
    """
    posts: list[list[str]] = []  # [標頭 HTML, 內文 HTML…]
    preface: list[str] = []
    for para in re.findall(r'<p>(.*?)</p>', content_html, re.DOTALL):
        # 換行比照瀏覽器：緊貼 <br> 的字面換行丟掉，其餘字面換行折成空白
        para = re.sub(r'[\r\n]*<br\s*/?>[\r\n]*', '<br />', para)
        para = re.sub(r'[\r\n]+', ' ', para)
        first, _sep, rest = para.partition('<br />')
        first_text = html.unescape(re.sub(r'<[^>]+>', '', first)).strip()
        if _ASITAYARUO_FLAT_HEADER_RE.match(first_text):
            posts.append([first, rest])
        elif posts:
            posts[-1].append(para)
        else:
            preface.append(para)
    if not posts:
        return []
    dl = ''.join(f'<dt>0 {p[0]}</dt><dd>{"<br /><br />".join(p[1:])}</dd>'
                 for p in posts)
    out = [p[2:] if p.startswith('0 ') else p
           for p in _extract_dt_dd_posts('<dl>' + dl + '</dl>',
                                         author_name=author_name,
                                         author_only=author_only)]
    if preface and not author_only:
        text = html.unescape(_strip_all_tags(
            '<br /><br />'.join(preface).replace('<br />', '\n'))).strip('\n')
        if text.strip():
            out.insert(0, text)
    return out


def _fetch_asitayaruo_category(cat_url: str, current_url: str) -> list[dict]:
    """逐頁抓取 asitayaruo.com 分類頁的所有貼文清單，回傳「舊 → 新」時間順序的 nav。

    分類頁分頁形式為 `?cat=N&paged=K`，支援兩種條目樣式：
    - 現行（2026-09 改版後）：`<ol class="ym-al-list"><li><a href="?p=N" title="TITLE">`，
      站方已「第1話から順」排列（每頁約 100 篇，第 1 頁最舊），不需反轉。
    - 舊版：`<h3><a href="?p=N">TITLE</a></h3>`，每頁 50 篇、最新→最舊，需反轉。
    當前 URL 對應條目 `is_current=True`、`url=None`。
    """
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    ascending = False
    page_num = 1
    while page_num <= 50:  # 安全閥
        page_url = cat_url if page_num == 1 else f"{cat_url}&paged={page_num}"
        try:
            cat_html = fetch_url(page_url)
        except Exception:
            break
        found: list[tuple[str, str]] = []
        list_m = re.search(
            r'<ol\s+class="ym-al-list"[^>]*>(.*?)</ol>', cat_html, re.DOTALL)
        if list_m:
            ascending = True
            for m in re.finditer(
                r'<li><a\s+href="([^"]+)"\s+title="([^"]*)"', list_m.group(1),
            ):
                found.append((m.group(1), m.group(2)))
        else:
            for m in re.finditer(
                r'<h3><a\s+href="([^"]+)"[^>]*>\s*(.*?)\s*</a></h3>',
                cat_html, re.DOTALL,
            ):
                found.append((m.group(1), m.group(2)))
        page_added = 0
        for raw_href, raw_title in found:
            href = html.unescape(raw_href)
            title = html.unescape(re.sub(r'\s+', ' ', raw_title)).strip()
            if not title or href in seen:
                continue
            seen.add(href)
            items.append((href, title))
            page_added += 1
        if page_added == 0:
            break
        # 是否還有下一頁：尋找 `paged=K+1` 連結
        if not re.search(rf'paged=(?:0*){page_num + 1}\b', cat_html):
            break
        page_num += 1

    # 舊版來源為「新 → 舊」；反轉為時間順序，讓「下一話」按鈕可以
    # current_idx + 1 正確取得下一集。現行版已是「舊 → 新」。
    if not ascending:
        items.reverse()

    cur_norm = current_url.split('#')[0].rstrip('/')
    nav: list[dict] = []
    for href, title in items:
        is_current = href.split('#')[0].rstrip('/') == cur_norm
        nav.append({
            'title': title,
            'url': None if is_current else href,
            'is_current': is_current,
        })
    return nav


def _parse_asitayaruo(page_html: str, base_url: str, *,
                      author_name: str = "",
                      author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 asitayaruo.com 格式（明日やる夫は馬鹿やる夫）。

    內文：<div class="entry-content"> 內的 <dt>/<dd>，標頭格式為
          「<span>N</span> ： <span ...>AUTHOR</span> ： <span>YYYY/MM/DD(曜) HH:MM:SS</span>
           <span style="color:#ff0000">ID:XXX</span>」。
    標題：<title>...</title>（去除站名後綴「- 明日やる夫は馬鹿やる夫」／「| 明日やる夫」）。
    內文換行：2026-09 改版（Cocoon 主題）後 `<dd>` 內以 `<p>` 分段（WordPress 把原帖的
          空行轉成段落），`.article p` 有 `margin-bottom:1.8em`，瀏覽器上段落間呈現為
          一個空行 → 抽取前把 `</p><p>` 換成兩個 `<br />`；段內換行仍是 `<br />`。
          容器 class 也改為 `entry-content cf`，故容器 regex 容許附加 class。
    平面變體：部分文章（例 ?p=2030）沒有 dt/dd，貼文直接是 `<p>標頭<br />內文…</p>`，
          標頭「NAME ◆trip 日期 時間 ID:」無樓層號；一則貼文中間的空行同樣切成多個
          `<p>`。dt/dd 抽不到時改走 `_asitayaruo_flat_posts`。
    關聯：最多 `_ASITAYARUO_NAV_MAX`（10）話，**不讀整部作品**（長篇動輒數百話、
          分類頁要讀好幾頁，每話都讀會很慢）。優先用頁面本身的 `a.ym-nav-prev`
          （前の話）＋ 當前 ＋ `a.ym-nav-next`（次の話），不另發 HTTP；`ol.ym-nx-list`
          第一項＝次の話時為「この作品の続き」（之後 6 話）→ 取代次の話；
          第一項＝前の話時為最終話附近的「この作品の他の話」（之前的話，新→舊）
          → 反轉後取代前の話。
          頁面上完全沒有前後話時才退回抓分類頁（`?cat=N`，分頁 `?cat=N&paged=K`），
          只保留「前 1 話＋當前＋之後」共 10 話。分類 URL 依序取自舊版
          `<p class="tagst">`、現行 `<div class="entry-categories">` 的 `cat-link`、
          「…の話をすべて見る」（`p.ym-nx-more`）；**不用麵包屑**（第一個 `?cat=`
          是作者分類）。
    """
    # ── 標題 ──
    title_m = re.search(r'<title>([^<]+)</title>', page_html)
    page_title = html.unescape(title_m.group(1)).strip() if title_m else ""
    page_title = re.sub(r'\s*[\|｜\-－–—]\s*明日やる夫.*$', '', page_title)

    # ── 內文 ──
    start_m = re.search(
        r'<div\s+class="entry-content(?:\s[^"]*)?"[^>]*>', page_html)
    if not start_m:
        return None, [], page_title

    # entry-content 之後到分類列（舊版 `<p class="tagst">`／現行 `<footer>`）為止為純內文範圍
    end_m = re.search(r'<p\s+class="tagst"|<footer\b', page_html[start_m.end():])
    content_end = start_m.end() + end_m.start() if end_m else len(page_html)
    raw_content_html = page_html[start_m.end():content_end]
    # 段落分隔 → 空一行（見 docstring「內文換行」）
    content_html = re.sub(
        r'</p>\s*<p(?:\s[^>]*)?>', '<br /><br />', raw_content_html)

    lines_out = _extract_dt_dd_posts(
        content_html, author_name=author_name, author_only=author_only)
    if not lines_out:
        # 無 dt/dd 的平面變體（見 docstring「平面變體」）
        lines_out = _asitayaruo_flat_posts(
            raw_content_html, author_name, author_only)
    text_content = '\n\n'.join(lines_out) if lines_out else None

    # ── 關聯記事：優先用頁面本身的前後話（不另發 HTTP） ──
    # ym-nx-list 的內容依位置而變：一般為「この作品の続き」（之後 6 話，舊→新）；
    # 接近最終話時是「剩下的後續話＋往前補的話（新→舊）」混排；最終話則全是
    # 「この作品の他の話」（之前的話，新→舊）。不看標題文字，改以站方的
    # ym-nav-next／ym-nav-prev 判斷方向：第一項＝次の話 → 往後取，遇到前の話或
    # 發表時間倒退即停；第一項＝前の話 → 往前取，遇到次の話或時間前進即停。
    prev_m = re.search(
        r'<a\s+class="ym-nav-prev"\s+href="([^"]+)"\s+title="([^"]*)"',
        page_html)
    next_m = re.search(
        r'<a\s+class="ym-nav-next"\s+href="([^"]+)"\s+title="([^"]*)"',
        page_html)
    nx_m = re.search(r'<ol\s+class="ym-nx-list"[^>]*>(.*?)</ol>',
                     page_html, re.DOTALL)
    nx_items: list[tuple[str, str, str]] = []  # (href, title, datetime)
    for li in re.findall(r'<li>(.*?)</li>', nx_m.group(1) if nx_m else '',
                         re.DOTALL):
        a_m = re.search(r'<a\s+href="([^"]+)"\s+title="([^"]*)"', li)
        if a_m:
            dt_m = re.search(r'datetime="([^"]*)"', li)
            nx_items.append((a_m.group(1), a_m.group(2),
                             dt_m.group(1) if dt_m else ''))
    prev_href = prev_m.group(1) if prev_m else None
    next_href = next_m.group(1) if next_m else None
    preceding = [prev_m.groups()] if prev_m else []
    following = [next_m.groups()] if next_m else []
    last_dt = ''
    if nx_items and next_href and nx_items[0][0] == next_href:
        following = []
        for href, title, dt in nx_items:
            if href == prev_href or (following and dt and dt < last_dt):
                break
            following.append((href, title))
            last_dt = dt
    elif nx_items and prev_href and nx_items[0][0] == prev_href:
        preceding = []
        for href, title, dt in nx_items:
            if href == next_href or (preceding and dt and dt > last_dt):
                break
            preceding.append((href, title))
            last_dt = dt
        preceding.reverse()
    nav_links: list[dict] = []
    if preceding or following:
        for href, title in preceding:
            nav_links.append({'title': html.unescape(title),
                              'url': html.unescape(href),
                              'is_current': False})
        nav_links.append({'title': page_title, 'url': None,
                          'is_current': True})
        for href, title in following:
            nav_links.append({'title': html.unescape(title),
                              'url': html.unescape(href),
                              'is_current': False})
    else:
        # 退回：頁面上沒有前後話 → 取分類 URL，HTTP 抓分類頁（整部作品清單）
        cat_href = None
        for block_re in (r'<p\s+class="tagst"[^>]*>(.*?)</p>',
                         r'<div\s+class="entry-categories"[^>]*>(.*?)</div>',
                         r'<p\s+class="ym-nx-more"[^>]*>(.*?)</p>'):
            block_m = re.search(block_re, page_html, re.DOTALL)
            if not block_m:
                continue
            cat_a = re.search(r'href="([^"]*\?cat=\d+)"', block_m.group(1))
            if cat_a:
                cat_href = cat_a.group(1)
                break
        if cat_href:
            cat_url = urljoin(base_url, html.unescape(cat_href))
            try:
                nav_links = _fetch_asitayaruo_category(cat_url, base_url)
            except Exception:
                nav_links = []

    # 只留當前話附近：前 1 話＋當前＋之後，共最多 _ASITAYARUO_NAV_MAX 話
    # （靠近結尾時往前補滿）
    cur_idx = next((i for i, x in enumerate(nav_links) if x['is_current']), None)
    if cur_idx is not None:
        start = max(0, min(cur_idx - 1, len(nav_links) - _ASITAYARUO_NAV_MAX))
        nav_links = nav_links[start:start + _ASITAYARUO_NAV_MAX]
    else:
        nav_links = nav_links[:_ASITAYARUO_NAV_MAX]

    return text_content, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：yomuaa.r401.net（YomuAA）
# ════════════════════════════════════════════════════════════════

# 作品頁（/series/N）的話次條目：`<div class="item-name"><a href="/episode/M">TITLE</a>`
_YOMUAA_ITEM_RE = re.compile(
    r'<div\s+class="item-name"[^>]*>\s*<a\s+href="(/episode/\d+)"[^>]*>(.*?)</a>',
    re.DOTALL)
_YOMUAA_DD_RE = re.compile(r'<dd>(.*?)</dd>', re.DOTALL)
_YOMUAA_MAX_PAGES = 50


def _norm_episode_url(url: str) -> str:
    """比對用的話次 URL 正規化（去 fragment／query／結尾斜線）。"""
    return url.split('#')[0].split('?')[0].rstrip('/')


def _fetch_yomuaa_series(series_url: str, current_url: str) -> list[dict]:
    """逐頁抓取 YomuAA 作品頁的話次清單，回傳「舊 → 新」順序的關聯記事。

    作品頁分頁形式為 `/series/N?page=K`（每頁 100 話；站方本身即以
    「舊 → 新」排列，**不需 reverse**），逐頁抓到某頁沒有新條目為止。
    當前話 `is_current=True`、`url=None`。
    """
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for page_num in range(1, _YOMUAA_MAX_PAGES + 1):
        page_url = series_url if page_num == 1 else f"{series_url}?page={page_num}"
        try:
            series_html = fetch_url(page_url)
        except Exception:
            break
        added = 0
        for m in _YOMUAA_ITEM_RE.finditer(series_html):
            href = urljoin(series_url, m.group(1))
            if href in seen:
                continue
            seen.add(href)
            title = html.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip()
            items.append((href, title))
            added += 1
        if added == 0:
            break

    cur_norm = _norm_episode_url(current_url)
    nav_links: list[dict] = []
    for href, title in items:
        is_current = _norm_episode_url(href) == cur_norm
        nav_links.append({
            'title': title,
            'url': None if is_current else href,
            'is_current': is_current,
        })
    return nav_links


def _parse_yomuaa(page_html: str, base_url: str, *,
                  author_name: str = "",
                  author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 yomuaa.r401.net（YomuAA／読むアスキーアート）格式 —— Nuxt SSR 頁面。

    內文：`<article class="aa">` 內的 `<dl class="aa-article">`，每個「コマ」為
          `<dt><span id="koma-N">N</span></dt><dd>…</dd>`。
          **與其他站台相反：`<dd>` 內完全沒有 `<br>`，換行就是原始碼裡的字面
          換行字元（LF），頁面以 white-space: pre 呈現** —— 所以絕對不可把它
          折成空白（那是其他站台「AA 行被軟換行切斷」的處理，套在這裡會毀掉
          整篇排版）。各 `<dd>` 直接依序串接即可：每個 `<dd>` 都以換行結尾，
          不會黏行，串接後的空行數即為原文的排版。
          `<dt>` 只是コマ編號、不是貼文標頭，故不走 `_extract_dt_dd_posts`。
          `<dd>` 內的 `<a href="…">URL</a>` 是作者貼在文中的連結，**保留其文字**
          （不像 livedoor 的導覽連結要整段移除）。
    標題：`<article class="outline">` 的 `<h1>`，退回 `<title>`（去掉「 | YomuAA」）。
    關聯：話次頁**沒有**關聯記事區塊，只有「作品目錄」與「次の話」兩個按鈕；
          目錄按鈕的 `<a href="/series/N">` 指向作品頁，需另發 HTTP 逐頁抓取
          （見 `_fetch_yomuaa_series`）取得完整話次清單。
    註：`<dl>` 以外的 `<div class="ps">`（作者前書き／後書き）不是 AA 內文，
        以 `<dl class="aa-article">` 為界自然排除。
    """
    # ── 標題 ──
    page_title = ""
    h1_m = re.search(
        r'<article\s+class="outline">\s*<h1>(.*?)</h1>', page_html, re.DOTALL)
    if h1_m:
        page_title = html.unescape(re.sub(r'<[^>]+>', '', h1_m.group(1))).strip()
    if not page_title:
        t_m = re.search(r'<title>([^<]+)</title>', page_html)
        page_title = html.unescape(t_m.group(1)).strip() if t_m else ""
    page_title = re.sub(r'\s*\|\s*YomuAA\s*$', '', page_title)

    # ── 內文 ──
    dl_m = re.search(r'<dl\s+class="aa-article"[^>]*>', page_html)
    if not dl_m:
        return None, [], page_title
    dl_end = page_html.find('</dl>', dl_m.end())
    dl_html = page_html[dl_m.end():dl_end if dl_end >= 0 else len(page_html)]

    chunks: list[str] = []
    for m in _YOMUAA_DD_RE.finditer(dl_html):
        seg = m.group(1).replace('\r\n', '\n').replace('\r', '\n')
        chunks.append(html.unescape(_strip_tags_keep_color(seg)))
    if not chunks:
        return None, [], page_title

    txt = ''.join(chunks)
    if author_name or author_only:
        txt = _filter_color_by_author(txt, author_name, author_only=author_only)
    else:
        txt = _cleanup_unmatched_spans(txt)
    lines = txt.split('\n')
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    text_content = '\n'.join(lines) if lines else None

    # ── 關聯記事：目錄按鈕 → 作品頁 ──
    nav_links: list[dict] = []
    series_m = re.search(r'<a\s+href="(/series/\d+)"', page_html)
    if series_m:
        try:
            nav_links = _fetch_yomuaa_series(
                urljoin(base_url, series_m.group(1)), base_url)
        except Exception:
            nav_links = []

    return text_content, nav_links, page_title


_TOUHOU_TOC_RE = re.compile(r'<ul\s+class="divide-y divide-line">(.*?)</ul>', re.DOTALL)
_TOUHOU_ITEM_RE = re.compile(
    r'<a\s+href="(/chapters/\d+)"[^>]*>.*?<h4[^>]*>(.*?)</h4>', re.DOTALL)
_TOUHOU_PROPS_RE = re.compile(
    r'component-export="ReaderEnhancements"\s+data-serialized-props="([^"]*)"')


def _parse_touhouyaruosure(page_html: str, base_url: str, *,
                           author_name: str = "",
                           author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 touhouyaruosure.com（東方やる夫スレ纏め）——HonoX SSR 頁面。

    內文：頁面本身只有載入中的骨架，內文由 `fetch_url` 從 `/api/chapters/N/content`
          抓來嵌進 `#c-chapter-content`（見 `_inject_touhou_content`），為
          `<dl class="thread">` 的標準 dt/dd（dt＝`514 ： ◆trip：日期 ID:xxx`），
          走 `_extract_dt_dd_posts`，貼文間空一行（同 `_parse_default`）。
    標題：`ReaderEnhancements` island 的 props 有 seriesTitle／chapterTitle，組成
          「作品名　話名」（作品名在前，與其他站一致）；沒有時退回 `<title>` 去站名。
    關聯：頁面上的「目次 全N話」`<ul class="divide-y divide-line">`，伺服器端輸出即為
          「1話から」的舊→新順序（章節 ID 不連號，**不可依 ID 排序**）。
    """
    # ── 標題 ──
    page_title = ""
    props_m = _TOUHOU_PROPS_RE.search(page_html)
    if props_m:
        try:
            props = json.loads(html.unescape(props_m.group(1)))
            series = (props.get('seriesTitle') or '').strip()
            chapter = (props.get('chapterTitle') or '').strip()
            page_title = '\u3000'.join(x for x in (series, chapter) if x)
        except (ValueError, AttributeError):
            page_title = ""
    if not page_title:
        t_m = re.search(r'<title>([^<]+)</title>', page_html)
        page_title = html.unescape(t_m.group(1)).strip() if t_m else ""
        page_title = re.sub(r'\s*\|\s*東方やる夫スレ纏め.*$', '', page_title)

    # ── 內文 ──
    text_content = None
    dl_m = re.search(r'<dl\s+class="thread"[^>]*>(.*?)</dl>', page_html, re.DOTALL)
    if dl_m:
        posts = _extract_dt_dd_posts(dl_m.group(1) + '</dl>', author_name, author_only)
        if posts:
            text_content = '\n\n'.join(posts)

    # ── 關聯記事：目次 ──
    nav_links: list[dict] = []
    toc_m = _TOUHOU_TOC_RE.search(page_html)
    if toc_m:
        cur = _norm_episode_url(base_url)
        for m in _TOUHOU_ITEM_RE.finditer(toc_m.group(1)):
            href = urljoin(base_url, m.group(1))
            title = html.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip()
            is_current = _norm_episode_url(href) == cur
            nav_links.append({'title': title, 'url': None if is_current else href,
                              'is_current': is_current})

    return text_content, nav_links, page_title


# 讀到的內文少於這麼多行（不算空行）就當作沒讀成功：不寫網頁暫存、不顯示讀取成功、
# 自動翻譯跳過該話（v3.07；v3.08 起由 50 行提高到 200 行；v3.22 依使用者要求降為 100 行，
# 短篇／小ネタ一話不到 200 行也是正常的）。只剩這麼少多半是網站不支援（只抓到片段）
# 或「忽略留言」把作者貼文篩光了。使用者可在自動翻譯「連線設定」改，載入設定時由
# `set_min_content_lines()` 寫入；判斷時一律讀這個模組變數，不要 from … import 複製一份。
DEFAULT_MIN_CONTENT_LINES = 100
MIN_CONTENT_LINES = DEFAULT_MIN_CONTENT_LINES


def set_min_content_lines(n) -> int:
    """設定內文行數下限並回傳實際採用的值；最小 1（只擋完全沒有內文的），讀不懂用預設。"""
    global MIN_CONTENT_LINES
    try:
        MIN_CONTENT_LINES = max(1, int(n))
    except (TypeError, ValueError):
        MIN_CONTENT_LINES = DEFAULT_MIN_CONTENT_LINES
    return MIN_CONTENT_LINES


def content_line_count(text: str | None) -> int:
    """內文的非空行數（`MIN_CONTENT_LINES` 防呆用）。"""
    return sum(1 for ln in (text or "").split("\n") if ln.strip())


def too_short_message(n_lines: int) -> str:
    """內文太短時給使用者的提示（網址讀取與自動翻譯共用）。"""
    return (f"只讀到 {n_lines} 行（少於 {MIN_CONTENT_LINES} 行），這個網站可能目前不支援；"
            "若有勾「忽略留言」，請取消後再試；"
            "若這一話本來就短，可到自動翻譯的「連線設定」調低「內文行數下限」")


# 編輯器上色預覽（aa_edit_qt `_COLOR_SPAN_RUN_RE`）的配對方式：一個開頭配到「第一個」
# 結尾，不認巢狀。配不到的標籤會以字面文字露在畫面上。
_PREVIEW_SPAN_RUN_RE = re.compile(r'<span style="color:[^"]+">(.*?)</span>', re.DOTALL)
_ANY_COLOR_TAG_RE = re.compile(r'<span\s+style="color:[^"]*">|</span>')


def leaked_color_tag_lines(text: str | None) -> list[int]:
    """上色標籤會外露的行號（1 起算、不重複、遞增）。

    照編輯器上色預覽的配對方式掃一遍：配對成功的 run 內文裡還有標籤（巢狀），或 run
    之外落單的開頭／結尾，都會被當成文字顯示（例：yaruobook 三層同色巢狀露出
    `<span…>>>9429</span></span>`）。網址讀取／自動翻譯讀完後提示用，不改內文。
    """
    if not text or '<span' not in text and '</span>' not in text:
        return []
    leaked: list[int] = []   # 外露標籤在 text 中的位置

    def _scan(seg_start: int, seg: str) -> None:
        leaked.extend(seg_start + m.start() for m in _ANY_COLOR_TAG_RE.finditer(seg))

    pos = 0
    for m in _PREVIEW_SPAN_RUN_RE.finditer(text):
        _scan(pos, text[pos:m.start()])
        _scan(m.start(1), m.group(1))
        pos = m.end()
    _scan(pos, text[pos:])
    return sorted({text.count('\n', 0, p) + 1 for p in leaked})


def leaked_color_tag_message(lines: list[int]) -> str:
    """外露提示文字（網址讀取浮動提示與自動翻譯 Log 共用）。"""
    shown = "、".join(str(n) for n in lines[:5]) + ("…" if len(lines) > 5 else "")
    return (f"有 {len(lines)} 行的上色標籤會外露成文字（第 {shown} 行），"
            "請檢查顏色是否正確")


_YC_CATNO_RE = re.compile(r"var\s+catno\s*=\s*'(\d+)'")
_YC_GROUP_RE = re.compile(r"yrmcategoryGroup\[\d+\]\s*=\s*new\s+Array\(([^)]*)\)")
_YC_ITEM_RE = re.compile(
    r'<item\s+rdf:about="([^"]+)"[^>]*>.*?<title>(.*?)</title>', re.DOTALL)


def _fetch_yaruocheck_nav(page_html: str, base_url: str) -> list[dict]:
    """yaruocheck.jp 的「カテゴリ[…] 内一覧」：分類 RSS 組成的關聯記事（舊 → 新）。

    頁面腳本有 `var catno= '118';` 與 `yrmcategoryGroup[i] = new Array('118','125',…);`
    （同一作品拆成多個分類時，依作者排的順序列在同一組）。依組內順序逐一抓
    `/?xml&category=N`（RSS 1.0，每個分類的全部記事、新的在前），各自反轉成舊→新後
    串接，所以一個分類的最後一話之後接得上下一個分類。抓不到的分類略過。
    """
    m = _YC_CATNO_RE.search(page_html)
    if not m:
        return []
    catno = m.group(1)
    cats = [catno]
    for g in _YC_GROUP_RE.finditer(page_html):
        ids = re.findall(r"'(\d+)'", g.group(1))
        if catno in ids:
            cats = ids
            break
    root = urljoin(base_url, '/')
    cur = _norm_episode_url(base_url).split('://', 1)[-1]
    nav_links: list[dict] = []
    seen: set[str] = set()
    for cat in cats:
        try:
            rss = fetch_url(f"{root}?xml&category={cat}")
        except Exception:
            continue
        # RSS 的標題有時被跳脫兩次（「&amp;amp;」），解兩次才是頁面上看到的字
        items = [(href, html.unescape(html.unescape(title)).strip())
                 for href, title in _YC_ITEM_RE.findall(rss)]
        for href, title in reversed(items):
            key = _norm_episode_url(href).split('://', 1)[-1]
            if key in seen:
                continue
            seen.add(key)
            is_current = key == cur
            nav_links.append({'title': title, 'url': None if is_current else href,
                              'is_current': is_current})
    return nav_links


def _parse_yaruocheck(page_html: str, base_url: str, *,
                      author_name: str = "",
                      author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """yaruocheck.jp：內文同 FC2（`_parse_fc2blog`），關聯記事改由分類 RSS 取得
    （見 `_fetch_yaruocheck_nav`；頁面上的一覽是 JS 產生的，HTML 裡是空的）。"""
    text, nav, title = _parse_fc2blog(page_html, base_url, author_name=author_name,
                                      author_only=author_only)
    if text and not nav:
        try:
            nav = _fetch_yaruocheck_nav(page_html, base_url)
        except Exception:
            nav = []
    return text, nav, title


_YY_RES_RE = re.compile(r'<p\s+id="res\d+"[^>]*>(.*?)</p>', re.DOTALL)
_YY_HIDDEN_RE = r'<input[^>]*\bid="{}"[^>]*\bvalue="([^"]*)"'


def _fetch_yaruyomi_nav(page_html: str, base_url: str) -> list[dict]:
    """yaruyomi.com 的話次清單：頁面上的 `<episode-list>` 是 Vue 元件，資料由前端
    另抓 `/apis/episodes?work_id=N`（JSON：``{"groups": [...], "episodes": ...}``）。

    沒分組時 ``episodes`` 是「一個清單的清單」（`episodes[0]`）；有分組時前端以
    `episodes[group_id]` 取各組，依 `groups` 的順序串接。每組內依 `episode_order`
    排序；網址＝隱藏欄位 `thread_url` ＋ "/" ＋ `episode_filename`。
    """
    wid = re.search(_YY_HIDDEN_RE.format('work_id'), page_html)
    if not wid:
        return []
    turl = re.search(_YY_HIDDEN_RE.format('thread_url'), page_html)
    thread_url = (html.unescape(turl.group(1)) if turl
                  else urljoin(base_url, '/thread')).rstrip('/')
    data = json.loads(fetch_url(urljoin(base_url, f'/apis/episodes?work_id={wid.group(1)}')))
    eps = data.get('episodes') or []
    groups = data.get('groups') or []

    def _group(key):
        if isinstance(eps, dict):
            return eps.get(str(key)) or eps.get(key) or []
        return eps[key] if isinstance(key, int) and 0 <= key < len(eps) else []

    if groups:
        lists = [_group(g.get('group_id')) for g in groups]
    else:
        lists = [eps[0] if isinstance(eps, list) and eps
                 else next(iter(eps.values()), []) if isinstance(eps, dict) else []]
    cur = _norm_episode_url(base_url).split('://', 1)[-1]
    nav_links: list[dict] = []
    for lst in lists:
        for ep in sorted(lst, key=lambda e: e.get('episode_order') or 0):
            fn = ep.get('episode_filename')
            if not fn:
                continue
            href = f"{thread_url}/{fn}"
            is_current = _norm_episode_url(href).split('://', 1)[-1] == cur
            nav_links.append({'title': (ep.get('episode_title') or fn).strip(),
                              'url': None if is_current else href,
                              'is_current': is_current})
    return nav_links


def _parse_yaruyomi(page_html: str, base_url: str, *,
                    author_name: str = "",
                    author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 yaruyomi.com（Yaruyomi）——Laravel＋Vue 頁面。

    內文：`<div v-pre>` 裡依序是 `<h1>話名</h1>`、來源掲示板網址一行、每則貼文一個
          `<p id="resN">`。貼文第一個 `<br />` 之前是標頭
          （`1 名前：<span class="name">名前 ◆trip</span>[sage] 投稿日：日期 <span class="id">ID:</span>xxx`），
          之後是內文（`<br />` 換行＋字面換行）。轉成 `<dt>標頭</dt><dd>內文</dd>` 交給
          `_extract_dt_dd_posts`（作者篩選、顏色、字面換行折疊都共用），貼文間空一行。
    標題：`<div v-pre>` 的 `<h1>`，退回 `<title>` 去掉「 - Yaruyomi」。
    關聯：見 `_fetch_yaruyomi_nav`（話次清單由 API 取得）。
    """
    page_title = ""
    h1_m = re.search(r'<div\s+v-pre>\s*<h1>(.*?)</h1>', page_html, re.DOTALL)
    if h1_m:
        page_title = html.unescape(re.sub(r'<[^>]+>', '', h1_m.group(1))).strip()
    if not page_title:
        t_m = re.search(r'<title>([^<]+)</title>', page_html)
        page_title = html.unescape(t_m.group(1)).strip() if t_m else ""
        page_title = re.sub(r'\s*-\s*Yaruyomi\s*$', '', page_title)

    text_content = None
    dl_parts: list[str] = []
    for m in _YY_RES_RE.finditer(page_html):
        head, _sep, body = m.group(1).partition('<br />')
        # 來源是「行<br />＋字面換行」：字面換行會被 `_extract_dt_dd_posts` 折成空白，
        # 每行開頭多一個半形空白 → 先吃掉 <br> 後緊接的換行（行首真正的空白不受影響）
        body = re.sub(r'(<br\s*/?>)\r?\n', r'\1', body.lstrip('\r\n'))
        dl_parts.append(f'<dt>{head}</dt><dd>{body}</dd>')
    if dl_parts:
        posts = _extract_dt_dd_posts(''.join(dl_parts) + '</dl>', author_name, author_only)
        if posts:
            text_content = '\n\n'.join(posts)

    nav_links: list[dict] = []
    if text_content:
        try:
            nav_links = _fetch_yaruyomi_nav(page_html, base_url)
        except Exception:
            nav_links = []
    return text_content, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  解析器：seesaa.net（daikaihou.seesaa.net 等）
# ════════════════════════════════════════════════════════════════

_SEESAA_POST_RE = re.compile(
    r'<div\s+class="t_h"[^>]*>(.*?)</div>\s*(?:<br\s*/?>\s*)*'
    r'<div\s+class="t_b"[^>]*>(.*?)</div>', re.DOTALL)
_SEESAA_ARTICLE_NO_RE = re.compile(r'/article/(\d+)\.html')


def _seesaa_category(page_html: str) -> str | None:
    """文章頁 `<div class="posted">` 裡的分類編號（`/category/N-1.html` 的 N）。"""
    m = re.search(r'<div\s+class="posted">(.*?)</div>', page_html, re.DOTALL)
    c = re.search(r'/category/(\d+)-', m.group(1)) if m else None
    return c.group(1) if c else None


def _seesaa_nav(page_html: str, base_url: str, page_title: str) -> list[dict]:
    """Seesaa 的上下一篇：內文上方 `<div class="navi">` 的前後文章連結。

    分類頁一頁只放 3 篇全文、整部作品要翻幾十頁，不拿來組清單；`navi` 是全站發文順序，
    作品交界會跨到別部作品 → 抓前後文章頁核對分類編號，不同分類的丟掉
    （抓不到就保留，下一話本身也會抓失敗，不會默默跨作品）。依文章編號排「舊 → 新」。
    """
    m = re.search(r'<div\s+class="navi">(.*?)</div>', page_html, re.DOTALL)
    cur_m = _SEESAA_ARTICLE_NO_RE.search(base_url)
    if not m or not cur_m:
        return []
    cur_no = int(cur_m.group(1))
    cur_cat = _seesaa_category(page_html)
    found: dict[int, dict] = {}
    for a in re.finditer(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', m.group(1), re.DOTALL):
        href = urljoin(base_url, html.unescape(a.group(1)))
        no_m = _SEESAA_ARTICLE_NO_RE.search(href)
        title = html.unescape(re.sub(r'<[^>]+>', '', a.group(2))).strip()
        if not no_m or title in ('<<', '>>') or int(no_m.group(1)) == cur_no:
            continue
        found.setdefault(int(no_m.group(1)), {'title': title, 'url': href, 'is_current': False})
    older: list[dict] = []
    newer: list[dict] = []
    for no in sorted(found):
        item = found[no]
        if cur_cat:
            try:
                if _seesaa_category(fetch_url(item['url'], timeout=10)) not in (cur_cat, None):
                    continue
            except Exception:
                pass
        (older if no < cur_no else newer).append(item)
    if not older and not newer:
        return []
    return older + [{'title': page_title, 'url': None, 'is_current': True}] + newer


def _parse_seesaa(page_html: str, base_url: str, *,
                  author_name: str = "",
                  author_only: bool = False) -> tuple[str | None, list[dict], str]:
    """解析 Seesaa ブログ（daikaihou.seesaa.net）。

    內文：`<div class="blogbody">` → `<div class="text">`，每則貼文是
          `<div class="t_h">1: <span style=color>◆trip</span> <span style=gray>日期 ID:</span></div><br />`
          `<div class="t_b" style=…> 行1 <br /> 行2 <br /> …</div>`，轉成 dt/dd 交給
          `_extract_dt_dd_posts`。`<br />` 前後各一個半形空白是 dat 格式分隔，逐行剝除。
          範圍止於 `<div id="article-ad"`（其前的「転載元」連結不在 t_h/t_b 內，不會被抓進來）。
    標題：`<h3 class="title">` 文章名，退回 `<title>`。
    關聯：見 `_seesaa_nav`。
    """
    t_m = re.search(r'<h3\s+class="title">(.*?)</h3>', page_html, re.DOTALL)
    page_title = html.unescape(re.sub(r'<[^>]+>', '', t_m.group(1))).strip() if t_m else ""
    if not page_title:
        t_m = re.search(r'<title>([^<]+)</title>', page_html)
        page_title = html.unescape(t_m.group(1)).strip() if t_m else ""

    start = page_html.find('<div class="blogbody">')
    if start < 0:
        return None, [], page_title
    end = page_html.find('<div id="article-ad"', start)
    region = page_html[start:end if end > 0 else len(page_html)]
    dl_parts: list[str] = []
    for m in _SEESAA_POST_RE.finditer(region):
        head = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', m.group(1)))).strip()
        dl_parts.append(f'<dt>{html.escape(head, quote=False)}</dt><dd>{m.group(2)}</dd>')
    text_content = None
    if dl_parts:
        posts = _extract_dt_dd_posts('<dl>' + ''.join(dl_parts) + '</dl>',
                                     author_name, author_only)
        if posts:
            text = '\n\n'.join(posts)
            text_content = '\n'.join(ln.strip(' ') for ln in text.split('\n'))

    nav_links: list[dict] = []
    if text_content:
        try:
            nav_links = _seesaa_nav(page_html, base_url, page_title)
        except Exception:
            nav_links = []
    return text_content, nav_links, page_title


# ════════════════════════════════════════════════════════════════
#  公開入口
# ════════════════════════════════════════════════════════════════

# 網域 → 解析函式的對應表
_DOMAIN_PARSERS: dict[str, callable] = {
    'himanatokiniyaruo.com': _parse_himanatokiniyaruo,
    'blog.livedoor.jp': _parse_livedoor,
    'blog.fc2.com': _parse_fc2blog,
    'blog105.fc2.com': _parse_fc2blog,
    'blog134.fc2.com': _parse_fc2blog,
    'blog136.fc2.com': _parse_fc2blog,
    'yaruonichijou.com': _parse_fc2blog,
    'yaruobook.jp': _parse_yaruobook,
    'yaruohiroba.com': _parse_yaruobook,
    'yaruobook.net': _parse_yaruobook_net,
    'yaruobook.com': _parse_yaruobook_net,
    'yaruo-matome.com': _parse_yaruo_matome,
    'asitayaruo.com': _parse_asitayaruo,
    'yomuaa.r401.net': _parse_yomuaa,
    'touhouyaruosure.com': _parse_touhouyaruosure,
    'yaruocheck.jp': _parse_yaruocheck,
    'yaruyomi.com': _parse_yaruyomi,
    'seesaa.net': _parse_seesaa,
}


def _resolve_domain(base_url: str) -> str:
    """從 URL 提取有效網域（自動處理 web.archive.org 封存 URL）。"""
    domain = urlparse(base_url).netloc.lower()
    domain = re.sub(r'^www\.', '', domain)

    # web.archive.org 封存網址 → 從路徑提取原始網域
    if domain == 'web.archive.org':
        orig_m = re.search(r'/web/\d+/(https?://[^/\s]+)', base_url)
        if orig_m:
            orig_domain = urlparse(orig_m.group(1)).netloc.lower()
            return re.sub(r'^www\.', '', orig_domain)

    return domain


def parse_page_html(
    page_html: str,
    base_url: str,
    *,
    author_name: str = "",
    author_only: bool = False,
    keep_dice_posts: bool = False,
) -> tuple[str | None, list[dict], str]:
    """解析頁面 HTML，回傳 (文本內容, 關聯連結列表, 頁面標題)。

    keep_dice_posts：「忽略留言」時仍保留含骰子（【1D10:7】）的非作者貼文。
    """
    token = _KEEP_DICE_POSTS.set(bool(keep_dice_posts))
    try:
        return _parse_page_html_impl(page_html, base_url, author_name=author_name,
                                     author_only=author_only)
    finally:
        _KEEP_DICE_POSTS.reset(token)


def _parse_page_html_impl(
    page_html: str,
    base_url: str,
    *,
    author_name: str = "",
    author_only: bool = False,
) -> tuple[str | None, list[dict], str]:
    """parse_page_html 的本體。

    分派策略：
    1. **已知網域**（見 ``_DOMAIN_PARSERS``）→ 直接使用指定解析器。
    2. **未知網域** → 依序嘗試 ``_parse_default`` 與所有網域專屬解析器，
       回傳第一個成功取到內文的結果；全部失敗時回傳最後一次嘗試的結果。

    支援 web.archive.org 封存 URL 的網域識別。
    若指定 author_name，僅保留該作者貼文的顏色標記。
    若 author_only=True 且指定 author_name，則完全排除非作者貼文。

    - 文本內容：提取的純文字，找不到時為 ``None``
    - 關聯連結：``[{'title': ..., 'url': ... or None, 'is_current': bool}, ...]``
    - 頁面標題：清理後的標題字串
    """
    domain = _resolve_domain(base_url)

    # 網域匹配到的解析器優先嘗試；若取不到內文（子站模板不同等），
    # 再 fallback 到其他解析器。多數 FC2 子站的模板差異已在 `_parse_fc2blog`
    # 內部涵蓋（例：`yarucha.blog.fc2.com` 用 `<a name/num>` + `<dd>` 結構，
    # 由該解析器的無容器分支處理），仍取不到內文時才走 fallback。
    primary_parser = None
    for key, parser in _DOMAIN_PARSERS.items():
        if key in domain:
            primary_parser = parser
            break

    last_result: tuple[str | None, list[dict], str] = (None, [], "")
    if primary_parser is not None:
        try:
            result = primary_parser(
                page_html, base_url,
                author_name=author_name, author_only=author_only,
            )
            if result[0] and result[0].strip():
                return result
            last_result = result
        except Exception:
            pass

    # fallback：依序嘗試所有解析器（預設優先，因為最通用）
    parsers: list = [_parse_default, *_DOMAIN_PARSERS.values()]
    for parser in parsers:
        if parser is primary_parser:
            continue  # 已試過
        try:
            result = parser(
                page_html, base_url,
                author_name=author_name, author_only=author_only,
            )
        except Exception:
            continue
        text_content = result[0]
        if text_content and text_content.strip():
            return result
        if not last_result[0]:
            last_result = result
    return last_result
