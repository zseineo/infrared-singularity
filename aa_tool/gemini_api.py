"""Google Gemini API 翻譯後端。

與 :class:`aa_tool.gemini_web.GeminiWebSession` 介面對齊（``open`` / ``translate``
/ ``close`` 與同一組例外），讓 ``aa_auto_translate`` 的協調器能在「瀏覽器操控」
與「API」兩種後端間直接抽換。

多把 API 金鑰以 round-robin 輪換：每送一次請求就換下一把，把用量平均分散。

額度（429）處理採「冷卻 + RPD 偵測」：
  * 某把金鑰回 429 → 解析回應分辨「每分鐘速率上限(RPM)」與「每日配額(RPD)」，
    為該金鑰設定一段「冷卻時間」並換下一把；冷卻中的金鑰在輪換時跳過，
    避免每個 chunk 都重複試探已用盡的金鑰。
      - RPM：短冷卻（優先用伺服器建議的 retryDelay／Retry-After，否則 60 秒），
        稍後自動歸隊。
      - RPD：冷卻到下一個每日重置時刻（GMT+8 每天 15:00），log 顯示重置時間而非倒數；
        並把該金鑰的重置時間持久化，**索引為（金鑰指紋, 模型）**（不存明文金鑰）。
        下次開啟（新 session）載入時，已過重置時間者自動視為可用、未過者沿用剩餘冷卻。
        **每日配額是各模型分開計的**（官方 Rate limits 文件：「Rate limits are per
        model, not per key」「Limits vary depending on the specific model being
        used」），所以持久化必須連模型一起記——只記金鑰的話，某把金鑰在
        gemini-3.5-flash 用完，換到 gemini-3.7-flash 時會被誤判為仍在冷卻而整把
        跳過，白白浪費另一個模型的獨立額度。
  * 當所有金鑰都在冷卻中：若最近解除時間在可接受範圍內（多為 RPM）→ stop-aware
    等待後重試；若是長冷卻（RPD）或反覆全滿 → 丟 GeminiQuotaExceeded（協調器中止整批）。

只用標準庫 urllib，不引入第三方 SDK。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request

from . import net_proxy
from datetime import datetime, timedelta, timezone
from typing import Callable

from .gemini_web import (
    GeminiAborted, GeminiBusyRetriesExhausted, GeminiContentBlocked,
    GeminiQuotaExceeded, GeminiResponseTruncated, GeminiWebError,
    policy_error, resolve_error_policy,
)

# 可選模型（依使用者指定）。下拉選單與此清單一致，第一個為預設。
# v3.07：3.5／3.7 系列（含 3.5 flash-lite）已廢除，Flash 只剩 3.6 與 3.8；
# 設定檔存著已廢除的型號時，讀取時改成預設（settings_manager.RETIRED_API_MODELS）。
# v3.27：加入 gemini-4-hydrogen（2026-11 GA，Google 文件的 model code；thinkingLevel 收
# low／medium／high（預設）／xhigh，不收 minimal；最大輸出預設 65,536 tokens）。
# v3.62：加入 gemini-helium（2026-12-18 上線，取代 Hydrogen；型號不再帶世代數字「4」；
# thinkingLevel 收 minimal／low／medium／high（預設）／xhigh）。
API_MODELS = [
    "gemini-3.8-flash",
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.6-flash",
    "gemini-3.1-pro",
    "gemini-2.5-pro",
    "gemini-3-flash",
]
DEFAULT_API_MODEL = API_MODELS[0]

# thinking level：預設**不送** generationConfig.thinkingConfig，用模型自己的預設（3.8 Flash
# 為 MEDIUM）。v1.57～v3.10 曾對特定 flash 強制送 high；v3.16 起使用者可在連線設定
# 「思考程度」自行填寫（minimal／low／medium／high，各模型接受的值不同）。

_ENDPOINT = ("https://generativelanguage.googleapis.com/v1beta/"
             "models/{model}:generateContent")
# 單次 API 請求的讀取逾時（秒）；未設定時的預設值，使用者可於「連線設定」調整
# （cache.api_timeout）。與 openai_api 共用同一個設定欄位。
_TIMEOUT = 600

# 額度冷卻參數
_RPM_COOLDOWN = 60.0          # 每分鐘速率上限的預設冷卻（無伺服器建議時）
# 所有金鑰皆冷卻時，最近解除時間若 ≤ 此秒數就等待後重試（多為 RPM）；超過則終止
_ALL_COOLDOWN_MAX_WAIT = 120.0
_MAX_WAIT_ROUNDS = 3          # 「全部冷卻→等待→重試」最多幾輪，避免反覆 ping-pong

# 伺服器暫時性錯誤（5xx，如 503 高負載）與請求逾時：等待後重試，不視為金鑰問題、不進冷卻
_TRANSIENT_HTTP = {500, 502, 503, 504}
_BUSY_RETRY_WAIT = 90.0      # 503 等暫時性錯誤的重試間隔（1.5 分鐘）
# 每累積 _BUSY_LONG_WAIT_EVERY 次就多等 _BUSY_LONG_WAIT，避免長時間高負載時
# 每 90s 空敲一次。等待中可按停止（`_sleep_with_stop` 每 0.5s 檢查 stop_event）。
_BUSY_LONG_WAIT = 600.0      # 每滿 N 次重試後額外等待（10 分鐘）
_BUSY_LONG_WAIT_EVERY = 5    # 每幾次重試觸發一次上面的額外等待
# 同一次請求最多重試幾次；再失敗就丟 GeminiBusyRetriesExhausted，協調器把該話
# 暫時跳過、放進待補翻列表，等下一次翻譯成功（伺服器恢復）後再補翻（v2.30）。
_BUSY_MAX_RETRIES = 10

# 候選回覆因安全政策被擋時的 finishReason（此時 parts 為空）→ 視同被審查
_BLOCKED_FINISH_REASONS = frozenset({"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"})

# 從 retryDelay（"30s" / "1.5s"）抽秒數
_DURATION_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*s", re.IGNORECASE)

# 每日配額（RPD）重置時間：GMT+8 每天 15:00。冷卻長度＝距下一個重置時刻。
_RESET_TZ = timezone(timedelta(hours=8))
_RESET_HOUR = 15
# RPD 冷卻狀態持久化檔。格式：{金鑰雜湊: {模型: 重置時間 ISO}}——不存明文金鑰，
# 且**每個模型分開記**（每日配額各模型獨立，見模組 docstring）。
# 舊版為扁平的 {金鑰雜湊: 重置時間 ISO}（沒記模型），載入時捨棄，見 _normalize_quota。
_QUOTA_STATE_FILENAME = "aa_api_quota.json"


def _next_rpd_reset(now: datetime | None = None) -> datetime:
    """回傳下一個 RPD 重置時刻（GMT+8 15:00）。now 之後最近的那一個。"""
    now = (now or datetime.now(_RESET_TZ)).astimezone(_RESET_TZ)
    reset = now.replace(hour=_RESET_HOUR, minute=0, second=0, microsecond=0)
    if now >= reset:
        reset += timedelta(days=1)
    return reset


def _key_fingerprint(key: str) -> str:
    """金鑰指紋（sha256 前 16 碼），作為持久化索引；不外洩明文金鑰。"""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _normalize_quota(raw) -> dict[str, dict[str, str]]:
    """把讀進來的 JSON 正規化成 {金鑰指紋: {模型: ISO 時間}}。

    **舊版扁平格式 `{指紋: ISO}` 一律捨棄**：那時沒記模型，無從判斷是哪個模型
    用完的，硬套到任一模型都可能誤擋一整把金鑰。捨棄後最壞情況只是多送一次
    請求、拿到 429 再重新冷卻（會立刻以正確的模型記回去），代價遠小於誤擋。
    """
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for fp, v in raw.items():
        if isinstance(v, dict):
            per_model = {str(m): str(t) for m, t in v.items() if t}
            if per_model:
                out[str(fp)] = per_model
    return out


def _prune_quota(data: dict[str, dict[str, str]],
                 now: datetime) -> dict[str, dict[str, str]]:
    """去掉已過重置時間或無法解析的項目（含其他模型／其他金鑰的）。"""
    out: dict[str, dict[str, str]] = {}
    for fp, per_model in data.items():
        alive = {}
        for model, iso in per_model.items():
            try:
                if (datetime.fromisoformat(iso) - now).total_seconds() > 0:
                    alive[model] = iso
            except (TypeError, ValueError):
                continue
        if alive:
            out[fp] = alive
    return out


class GeminiServerBusy(GeminiWebError):
    """伺服器暫時無法服務（HTTP 5xx，如 503 高負載）或請求逾時——可等待後重試。"""


class GeminiApiSession:
    """以 Google Gemini API 進行翻譯，多金鑰輪換。"""

    def __init__(
        self,
        api_keys: list[str],
        model: str,
        *,
        system_prompt: str = "",
        log: Callable[[str], None] | None = None,
        stop_event=None,
        base_dir: str | None = None,
        timeout: int = 0,
        proxy: str = "",
        error_policy: dict | None = None,
        thinking_level: str = "",
    ) -> None:
        self._keys = [k.strip() for k in (api_keys or []) if k.strip()]
        self._model = (model or DEFAULT_API_MODEL).strip()
        self._thinking_level = (thinking_level or "").strip()  # 空白＝不送
        # 進階設定：各種錯誤要中斷或重試（見 gemini_web.ERROR_POLICY_DEFAULTS）
        self._policy = resolve_error_policy(error_policy)
        self._timeout = int(timeout) if timeout and int(timeout) > 0 else _TIMEOUT
        self._proxy = net_proxy.normalize(proxy)
        self._system_prompt = system_prompt or ""
        self._log = log or (lambda m: print(f"[gemini_api] {m}"))
        self._stop_event = stop_event
        self._base_dir = base_dir
        self._idx = 0  # round-robin 游標
        # 每把金鑰的「冷卻到期」單調時鐘值（0 = 可用）；輪換時跳過未到期者
        self._cooldown_until = [0.0] * len(self._keys)
        # 每把金鑰的 RPD（每日配額）重置時刻（datetime，None=非 RPD 冷卻）；
        # 供 log 顯示與跨程式持久化用
        self._rpd_reset: list[datetime | None] = [None] * len(self._keys)
        # 本批是否已成功翻譯過：之後的連線失敗／中途斷線／非 JSON 回應才視為暫時
        # 斷線（等待重試），見 _connection_error
        self._had_success = False

    # ── 生命週期（對齊 GeminiWebSession 介面） ──

    def open(self, *_a, **_kw) -> None:
        if not self._keys:
            raise GeminiWebError("API 模式但未設定任何 API 金鑰")
        self._load_quota_state()  # 載入上次未過重置時間的 RPD 冷卻；過期者自動清除
        self._log(f"API 後端就緒：模型 {self._model}，"
                  f"共 {len(self._keys)} 把金鑰輪換，逾時 {self._timeout}s"
                  + (f"，代理 {self._proxy}" if self._proxy else ""))

    def close(self) -> None:
        pass

    def start_new_session(self) -> None:
        """API 無對話狀態（每次請求獨立、金鑰已輪換），無需重開；保留同名介面。"""
        return

    def __enter__(self) -> "GeminiApiSession":
        self.open()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # ── 翻譯 ──

    def translate(self, prompt_text: str) -> str:
        """送一次請求並回傳譯文。

        金鑰輪換並跳過冷卻中的金鑰；遇 429 依 RPM/RPD 設定冷卻後換下一把。
        所有金鑰皆冷卻時：最近解除在可接受範圍（多為 RPM）→ 等待後重試；
        否則（RPD／反覆全滿）→ 丟 GeminiQuotaExceeded。
        """
        if not prompt_text.strip():
            return ""
        if not self._keys:
            raise GeminiWebError("API 模式但未設定任何 API 金鑰")
        n = len(self._keys)
        last_quota: Exception | None = None
        waits = 0
        busy_retries = 0
        while True:
            busy_wait = False
            # 繞一圈，只試「目前未冷卻」的金鑰
            for _ in range(n):
                i = self._idx % n
                self._idx += 1
                if self._cooldown_until[i] > self._now():
                    continue  # 冷卻中，跳過
                self._log(f"API 送出（金鑰 #{i + 1}/{n}，模型 {self._model}）")
                try:
                    text = self._request(self._keys[i], prompt_text)
                    self._had_success = True
                    return text
                except GeminiQuotaExceeded as e:
                    last_quota = e
                    cooldown, reset_dt = self._cooldown_for(e)
                    self._cooldown_until[i] = self._now() + cooldown
                    if reset_dt is not None:
                        # RPD（每日配額）：顯示重置時間、持久化，本次執行不再用此金鑰
                        self._rpd_reset[i] = reset_dt
                        self._save_quota_state()
                        self._log(
                            f"  金鑰 #{i + 1} 已達每日配額(RPD)，額度將於 "
                            f"{reset_dt:%m/%d %H:%M}（GMT+8）重置，換下一把…")
                    else:
                        self._log(
                            f"  金鑰 #{i + 1} 達速率上限(RPM)，"
                            f"冷卻約 {int(cooldown)}s，換下一把…")
                    continue
                except GeminiServerBusy as e:
                    # 503 等暫時性錯誤／請求逾時：伺服器高負載，非金鑰問題、不進冷卻。
                    # 每滿 _BUSY_LONG_WAIT_EVERY 次多等一段長時間；重試超過
                    # _BUSY_MAX_RETRIES 次就放棄這次請求（協調器暫時跳過該話）。
                    # 要中止就按停止（等待期間會檢查 stop_event）。
                    busy_retries += 1
                    if busy_retries > _BUSY_MAX_RETRIES:
                        # 同一次請求重試達上限 → 交給協調器暫時跳過該話、之後再補翻
                        raise GeminiBusyRetriesExhausted(
                            f"已重試 {_BUSY_MAX_RETRIES} 次仍失敗（{e}）") from e
                    long_wait = busy_retries % _BUSY_LONG_WAIT_EVERY == 0
                    wait = _BUSY_RETRY_WAIT + (_BUSY_LONG_WAIT if long_wait else 0.0)
                    extra = (f"，已連續 {busy_retries} 次 → 多等 "
                             f"{int(_BUSY_LONG_WAIT / 60)} 分鐘" if long_wait else "")
                    self._log(
                        f"  {e} → {int(wait)}s 後重試（第 {busy_retries} 次{extra}）…")
                    if not self._sleep_with_stop(wait):
                        raise GeminiAborted("等待伺服器恢復(5xx／逾時)時收到停止指令")
                    busy_wait = True
                    break  # 跳出 for，重新繞一圈重試
            if busy_wait:
                continue  # 已等待暫時性錯誤，重試整輪（不進入「全部冷卻」判斷）
            # 這一圈沒有任何金鑰可用（全部冷卻中）
            soonest = min(self._cooldown_until)
            wait = soonest - self._now()
            if wait > _ALL_COOLDOWN_MAX_WAIT or waits >= _MAX_WAIT_ROUNDS:
                if wait > _ALL_COOLDOWN_MAX_WAIT:
                    resets = [r for r in self._rpd_reset if r is not None]
                    when = (f"，最快將於 {min(resets):%m/%d %H:%M}（GMT+8）重置"
                            if resets else "")
                    raise GeminiQuotaExceeded(
                        f"所有 {n} 把金鑰皆達額度上限（含每日配額 RPD）{when}，終止")
                raise GeminiQuotaExceeded(
                    f"所有 {n} 把金鑰反覆達速率上限，終止（{last_quota}）")
            wait = max(1.0, wait) + 0.5
            self._log(f"  所有金鑰暫時冷卻中，等待約 {int(wait)}s 後重試…")
            if not self._sleep_with_stop(wait):
                raise GeminiAborted("等待金鑰冷卻時收到停止指令")
            waits += 1

    def _request(self, key: str, prompt_text: str) -> str:
        body: dict = {"contents": [{"parts": [{"text": prompt_text}]}]}
        if self._system_prompt.strip():
            body["systemInstruction"] = {
                "parts": [{"text": self._system_prompt}]}
        if self._thinking_level:
            body["generationConfig"] = {
                "thinkingConfig": {"thinkingLevel": self._thinking_level}}
        url = _ENDPOINT.format(model=self._model) + f"?key={key}"
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json",
                                     "User-Agent": net_proxy.USER_AGENT})
        try:
            with net_proxy.urlopen(req, timeout=self._timeout,
                                   proxy=self._proxy) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise self._connection_error(f"API 回應不是 JSON：{e}") from e
        except TimeoutError as e:
            # 讀取逾時：多半是伺服器高負載時排隊變慢 → 比照 5xx 等待後重試，
            # 不中斷整批。訊息保留調整位置：若這一話太長而每次都逾時，要調高設定。
            raise self._policy_error(
                "api_timeout",
                f"API 回應逾時（超過 {self._timeout} 秒未收到完整回覆；"
                f"若每次都逾時，可到「連線設定 → API 逾時」調高）") from e
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            if e.code == 429:
                retry_after, is_daily = self._parse_quota_error(e, body)
                exc = GeminiQuotaExceeded("HTTP 429（額度上限）")
                # 供 _cooldown_for 判斷冷卻長度（RPM 用 retry_after，RPD 用長冷卻）
                exc.retry_after = retry_after  # type: ignore[attr-defined]
                exc.is_daily = is_daily        # type: ignore[attr-defined]
                raise exc from e
            if e.code in _TRANSIENT_HTTP:
                raise self._policy_error(
                    "api_5xx",
                    f"HTTP {e.code}（伺服器忙碌/暫時無法服務）：{body[:200]}") from e
            raise self._policy_error(
                "api_4xx", f"API 錯誤 HTTP {e.code}：{body[:300]}") from e
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                # 連線／TLS 握手逾時（urllib 包成 URLError）→ 同上，等待後重試
                raise self._policy_error(
                    "api_timeout", f"API 連線逾時：{e.reason}") from e
            raise self._connection_error(f"API 連線失敗：{e}") from e
        except (http.client.HTTPException, ConnectionError) as e:
            # 伺服器中途斷線（RemoteDisconnected／IncompleteRead／連線被重設）：
            # urllib 只包裝送出請求時的錯誤，讀回應時的斷線會原樣拋出
            raise self._connection_error(f"API 連線中途中斷：{e!r}") from e
        try:
            return self._extract_text(payload)
        except (GeminiContentBlocked, GeminiResponseTruncated):
            raise
        except GeminiWebError as e:  # 空回應（非安全過濾、非截斷）
            raise self._policy_error("api_empty", str(e)) from e

    def _policy_error(self, key: str, msg: str,
                      default_note: str = "") -> GeminiWebError:
        """依進階設定：重試 → GeminiServerBusy（等待重試）；中斷 → GeminiWebError。"""
        return policy_error(self._policy, key, msg, busy_cls=GeminiServerBusy,
                            default_note=default_note)

    def _connection_error(self, msg: str) -> GeminiWebError:
        """連線失敗／中途斷線／非 JSON 回應 → 依本批是否成功翻譯過分成兩個設定項目。

        成功過（預設重試）→ 設定沒問題，多半是網路一時中斷（Wi-Fi、睡眠喚醒、VPN
        重連），比照 5xx 等待重試、達上限後暫時跳過並補翻。
        還沒成功過（預設中斷）→ 多半是設定問題（Proxy／網路），讓協調器中斷整批，
        否則每話都要空等整輪重試才看得出來。
        """
        if self._had_success:
            return self._policy_error(
                "api_conn_after_ok", msg, "（先前已成功翻譯過，視為暫時斷線）")
        return self._policy_error(
            "api_conn_first", msg,
            "；本批還沒成功翻譯過，多半是網路或 Proxy 設定問題，先中斷")

    # ── 額度冷卻輔助 ──

    @staticmethod
    def _now() -> float:
        return time.monotonic()

    def _sleep_with_stop(self, seconds: float) -> bool:
        """睡 ``seconds`` 秒，期間每 0.5s 檢查 stop_event。回傳 True=睡滿、False=被停止。"""
        if self._stop_event is None:
            time.sleep(max(0.0, seconds))
            return True
        end = self._now() + seconds
        while True:
            remaining = end - self._now()
            if remaining <= 0:
                return True
            if self._stop_event.is_set():
                return False
            time.sleep(min(0.5, remaining))

    def _cooldown_for(self, exc: Exception) -> tuple[float, datetime | None]:
        """依 429 例外決定（冷卻秒數, RPD 重置時刻｜None）。

        RPD：冷卻到下一個 GMT+8 15:00 重置時刻（回傳該 datetime 供 log／持久化）；
        RPM：短冷卻（伺服器建議的 retryDelay，否則 60s），回傳 None。
        """
        if getattr(exc, "is_daily", False):
            reset_dt = _next_rpd_reset()
            secs = max(1.0, (reset_dt - datetime.now(_RESET_TZ)).total_seconds())
            return secs, reset_dt
        retry_after = getattr(exc, "retry_after", None)
        cd = retry_after if (retry_after and retry_after > 0) else _RPM_COOLDOWN
        return float(cd), None

    @staticmethod
    def _parse_quota_error(
        err: urllib.error.HTTPError, body: str) -> tuple[float | None, bool]:
        """解析 429 回應，回傳 (建議重試秒數 or None, 是否為每日配額 RPD)。

        判斷依據（任一命中即可，全程容錯，解析失敗回 (None, False)）：
          * `error.details[].QuotaFailure.violations[].quotaId/quotaMetric` 含 "PerDay" → RPD
          * `error.details[].RetryInfo.retryDelay`（如 "30s"）→ 建議重試秒數
          * HTTP `Retry-After` 標頭（秒）→ 建議重試秒數（次要）
        """
        retry_after: float | None = None
        is_daily = False
        # HTTP Retry-After 標頭（純秒數）
        try:
            ra = err.headers.get("Retry-After") if err.headers else None
            if ra and ra.strip().isdigit():
                retry_after = float(ra.strip())
        except Exception:
            pass
        try:
            data = json.loads(body) if body else {}
            details = (data.get("error", {}) or {}).get("details", []) or []
            for d in details:
                if not isinstance(d, dict):
                    continue
                dtype = str(d.get("@type", ""))
                if dtype.endswith("QuotaFailure"):
                    for v in d.get("violations", []) or []:
                        ident = (str(v.get("quotaId", ""))
                                 + " " + str(v.get("quotaMetric", ""))).lower()
                        if "perday" in ident or "per_day" in ident:
                            is_daily = True
                elif dtype.endswith("RetryInfo"):
                    m = _DURATION_RE.search(str(d.get("retryDelay", "")))
                    if m:
                        retry_after = float(m.group(1))
            # 部分回應只在 message 提到 per day
            msg = str((data.get("error", {}) or {}).get("message", "")).lower()
            if "per day" in msg or "perday" in msg or "daily" in msg:
                is_daily = True
        except Exception:
            pass
        return retry_after, is_daily

    # ── RPD 冷卻持久化（跨程式記住每日配額狀態，過了重置時間自動失效） ──

    def _quota_state_path(self) -> str | None:
        if not self._base_dir:
            return None
        return os.path.join(self._base_dir, _QUOTA_STATE_FILENAME)

    def _model_key(self) -> str:
        """持久化用的模型索引（小寫）。"""
        return self._model.strip().lower()

    def _read_quota_raw(self):
        """讀回檔案原始 JSON（讀不到／壞掉回 None，呼叫端視為沒有紀錄）。"""
        path = self._quota_state_path()
        if not path or not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001 — 壞檔不該讓翻譯開不起來
            return None

    def _load_quota_state(self) -> None:
        """載入上次存的 RPD 冷卻：只取「本 session 這個模型」的紀錄。

        重置時間「未過」→ 設回冷卻（換算成單調時鐘剩餘秒數）；「已過」→ 視為可用
        （自動重算），不載入。**其他模型的紀錄一律不套用**——每日配額各模型獨立。
        """
        raw = self._read_quota_raw()
        if raw is None:
            return
        data = _normalize_quota(raw)
        now = datetime.now(_RESET_TZ)
        model = self._model_key()
        for i, key in enumerate(self._keys):
            iso = data.get(_key_fingerprint(key), {}).get(model)
            if not iso:
                continue
            try:
                reset_dt = datetime.fromisoformat(iso)
            except (TypeError, ValueError):
                continue
            remaining = (reset_dt - now).total_seconds()
            if remaining > 0:  # 尚未到重置時間 → 仍在 RPD 冷卻
                self._cooldown_until[i] = self._now() + remaining
                self._rpd_reset[i] = reset_dt
                self._log(f"  金鑰 #{i + 1} 在模型 {self._model} 仍在每日配額冷卻中，"
                          f"額度將於 {reset_dt:%m/%d %H:%M}（GMT+8）重置")
            # remaining <= 0：已過重置時間 → 自動重算為可用，不載入
        # 檔案含過期項目或舊版扁平格式 → 順手清乾淨（比對正規化＋裁切後的結果）
        pruned = _prune_quota(data, now)
        if pruned != raw:
            self._write_quota_state(pruned)

    def _save_quota_state(self) -> None:
        """把本 session 的 RPD 冷卻寫回檔案（只動自己那格）。

        **必須與檔案現有內容合併**：檔上可能還有別的模型、或這次沒載入的其他金鑰
        的有效冷卻，直接覆寫會把它們清掉，那些金鑰／模型下次就會被誤判為可用。
        """
        now = datetime.now(_RESET_TZ)
        model = self._model_key()
        data = _normalize_quota(self._read_quota_raw())
        for i, reset_dt in enumerate(self._rpd_reset):
            per_model = data.setdefault(_key_fingerprint(self._keys[i]), {})
            if reset_dt is not None and (reset_dt - now).total_seconds() > 0:
                per_model[model] = reset_dt.isoformat()
            else:
                per_model.pop(model, None)  # 本模型已解除 → 移除該格
        self._write_quota_state(_prune_quota(data, now))

    def _write_quota_state(self, state: dict) -> None:
        """寫入 RPD 狀態；空則刪檔。失敗只記 log，不影響翻譯。"""
        path = self._quota_state_path()
        if not path:
            return
        try:
            if state:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(state, f, ensure_ascii=False, indent=2)
            elif os.path.exists(path):
                os.remove(path)
        except Exception as e:  # noqa: BLE001 — 持久化失敗不影響翻譯
            self._log(f"  （RPD 冷卻狀態寫入失敗，不影響翻譯：{e}）")

    @staticmethod
    def _extract_text(payload: dict) -> str:
        cands = payload.get("candidates", [])
        if not cands:
            fb = payload.get("promptFeedback", {})
            if fb.get("blockReason"):
                # 請求本身被安全過濾擋下（如 PROHIBITED_CONTENT）→ 視同被審查
                raise GeminiContentBlocked(f"API 無回應內容（可能被安全過濾：{fb}）")
            raise GeminiWebError(f"API 無回應內容（可能被安全過濾：{fb}）")
        cand = cands[0]
        finish = cand.get("finishReason", "")
        if finish == "MAX_TOKENS":
            # 輸出達上限被截斷：即使有部分文字也不收（否則半套翻譯會被當成功存檔）
            raise GeminiResponseTruncated(
                "API 輸出達上限被截斷（finishReason=MAX_TOKENS），這一話內容太長")
        parts = cand.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts).strip()
        if not text:
            if finish in _BLOCKED_FINISH_REASONS:
                # 回應在輸出階段被安全過濾擋下 → 視同被審查
                raise GeminiContentBlocked(
                    f"API 回應被安全過濾擋下（finishReason={finish}）")
            raise GeminiWebError("API 回應為空")
        return text
