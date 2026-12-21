"""OpenAI／Anthropic 相容的 API 翻譯後端。

與 :class:`aa_tool.gemini_api.GeminiApiSession` 及
:class:`aa_tool.gemini_web.GeminiWebSession` 介面對齊（``open`` / ``translate``
/ ``close`` / ``start_new_session`` 與同一組例外），讓 ``aa_auto_translate`` 的
協調器能在多種後端間直接抽換。

一支類別 :class:`ChatApiSession` 以 ``scheme`` 切換兩種請求／回應格式：

* ``"openai"``    → ``POST {base_url}/chat/completions``，``Authorization: Bearer``，
  body ``{model, messages}``，回應取 ``choices[0].message.content``。
  涵蓋 **OpenAI(GPT)／DeepSeek／GLM／自定義（OpenAI 相容端點）**——四者只差
  ``base_url`` 與 ``model``。
* ``"anthropic"`` → ``POST {base_url}/messages``，``x-api-key`` + ``anthropic-version``，
  body ``{model, max_tokens, system?, messages}``，回應取 ``content[].text``。
  對應 **Claude**。

多把金鑰以 round-robin 輪換；429 依 ``Retry-After`` 設定短冷卻後換下一把，
全部冷卻中則等待或丟 :class:`GeminiQuotaExceeded`；5xx 視為伺服器暫時性錯誤，
等待後重試整輪。與 Gemini 後端不同，這裡不處理「每日配額(RPD)固定重置時刻」
——OpenAI／Anthropic 的額度多為滾動視窗，交由伺服器的 ``Retry-After`` 主導。

只用標準庫 urllib，不引入任何第三方 SDK。
"""
from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request

from . import net_proxy
from typing import Callable

from .gemini_web import (
    GeminiAborted, GeminiBusyRetriesExhausted, GeminiContentBlocked,
    GeminiQuotaExceeded, GeminiResponseTruncated, GeminiWebError,
    policy_error, resolve_error_policy,
)

# ── 供應商註冊表 ──
# scheme：請求／回應格式；base_url：預設端點（custom 由使用者填）；
# models：下拉建議值（可自行輸入其他 model id，故清單非窮舉）。
# 註：gemini 走 aa_tool.gemini_api.GeminiApiSession（另一組配額邏輯），此處僅列於
# API_PROVIDERS 供 UI 一致呈現，實際建立 session 由協調器依 scheme 分派。
API_PROVIDERS: dict[str, dict] = {
    "gemini": {
        "label": "Gemini (Google)",
        "scheme": "gemini",
        "base_url": "",
        "models": [],  # 見 aa_tool.gemini_api.API_MODELS
        # 思考程度建議值（v3.16，見下方「思考程度」註解）；空白＝不送、用模型預設
        "thinking": ["minimal", "low", "medium", "high", "xhigh"],   # xhigh：gemini-helium／gemini-4-hydrogen
    },
    "openai": {
        "label": "OpenAI (GPT)",
        "scheme": "openai",
        "base_url": "https://api.openai.com/v1",
        # GPT-5.6 家族：terra（智慧/成本平衡，翻譯量大預設）、sol（旗艦）、luna（省成本）
        "models": ["gpt-5.6-terra", "gpt-5.6-sol", "gpt-5.6-luna"],
        "thinking": ["none", "low", "medium", "high", "xhigh"],
    },
    "claude": {
        "label": "Claude (Anthropic)",
        "scheme": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        # 2026-10 現行型號：sonnet（速度／品質平衡，預設）、opus、haiku（最便宜）、fable（最強最貴）
        "models": ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5", "claude-fable-5-1"],
        "thinking": ["low", "medium", "high", "xhigh", "max"],
        "switch": True,
    },
    "deepseek": {
        "label": "DeepSeek",
        "scheme": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-v4-flash", "deepseek-v4-pro"],
        "thinking": ["low", "high", "max"],
        "switch": True,
    },
    "glm": {
        "label": "GLM (智譜 Z.ai)",
        "scheme": "openai",
        # 國際版 Z.ai；中國大陸 open.bigmodel.cn 的金鑰不通用，請改用「自定義」填
        # https://open.bigmodel.cn/api/paas/v4
        "base_url": "https://api.z.ai/api/paas/v4",
        "models": ["glm-5.3", "glm-5.2", "glm-5.1"],
        "thinking": ["low", "high", "max"],
        "switch": True,
    },
    "custom": {
        "label": "自定義 (OpenAI 相容)",
        "scheme": "openai",
        "base_url": "",
        "models": [],
        "thinking": ["low", "medium", "high"],
        "switch": True,
    },
}

# 思考程度（v3.16，連線設定「思考程度」欄，各供應商分開記住；空白＝不送、用模型預設）
# 依 scheme 送到不同欄位（2026-10 查官方文件）：
#   gemini    → generationConfig.thinkingConfig.thinkingLevel（gemini_api）
#   openai    → reasoning_effort（OpenAI；DeepSeek low／high／max；GLM 5.3 low／high／max）
#   anthropic → output_config.effort（Claude 4.5 Opus 以後；Haiku 4.5 不支援 effort）
# 值原樣送出、不檢查：各模型接受的值不同（例：gemini-3.8-flash 不收 minimal），
# 送了不支援的值 API 會回 400，Log 會顯示錯誤訊息。
#
# 思考開關（v3.17，"switch": True 的供應商才有；空白＝不送、用模型預設）：
#   openai scheme（DeepSeek／GLM／自定義）→ thinking: {type: enabled|disabled}
#   anthropic → thinking: {type: adaptive|disabled}
# 有些模型不能關（GLM-5.3、Claude Sonnet 5.5／Opus 5.5／Fable 5.1），送「關」會回 400 或被忽略。
# OpenAI、Gemini 沒有獨立開關：OpenAI 用程度 none 關閉，Gemini 3 系列最低 minimal／low。
#
# 自定義額外參數（v3.17，僅 custom）：JSON 物件，最後合併進請求 body（同名覆蓋），
# 給用其他欄位名稱的 OpenAI 相容端點（例：{"enable_thinking": false}）。
THINKING_SWITCH_VALUES = {
    "openai": {"on": "enabled", "off": "disabled"},
    "anthropic": {"on": "adaptive", "off": "disabled"},
}


def provider_has_thinking_switch(provider: str) -> bool:
    """供應商是否有獨立的思考開關欄位。"""
    return bool(API_PROVIDERS.get(provider, {}).get("switch"))


def parse_extra_body(text: str) -> dict:
    """解析自定義額外參數；空白回 {}，不是 JSON 物件丟 ValueError。"""
    text = (text or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"額外參數不是有效的 JSON：{e}") from None
    if not isinstance(data, dict):
        raise ValueError("額外參數必須是 JSON 物件（用 { } 包起來）")
    return data


def provider_thinking_levels(provider: str) -> list[str]:
    """回傳供應商的思考程度建議值（下拉用，可自行輸入其他值）。"""
    return list(API_PROVIDERS.get(provider, {}).get("thinking", []))

# 單次 API 請求的讀取逾時（秒）。此為未設定時的預設值；使用者可在「連線設定」
# 調整（cache.api_timeout），慢速／長輸出的模型（如 LongCat 這類大型模型跑
# 數百行 AA 翻譯）常需要更長時間；逾時會比照 5xx 等待後重試（v2.29），
# 但若這一話太長而每次都逾時，重試達上限就會被暫時跳過，須調高此值。
_TIMEOUT = 600
_ANTHROPIC_VERSION = "2023-06-01"
_ANTHROPIC_MAX_TOKENS = 32000  # Anthropic 必填的輸出上限（避免長章節被截斷）

# 額度冷卻參數（與 gemini_api 對齊語意，但無 RPD 每日重置）
_RPM_COOLDOWN = 60.0
_ALL_COOLDOWN_MAX_WAIT = 120.0
_MAX_WAIT_ROUNDS = 3

# 伺服器暫時性錯誤（5xx）與請求逾時：等待後重試整輪，不視為金鑰問題、不進冷卻
_TRANSIENT_HTTP = {500, 502, 503, 504}
_BUSY_RETRY_WAIT = 90.0
# 與 gemini_api 對齊：每滿 N 次多等一段長時間；重試超過 _BUSY_MAX_RETRIES 次丟
# GeminiBusyRetriesExhausted，協調器暫時跳過該話、下一次翻譯成功後補翻。
_BUSY_LONG_WAIT = 600.0
_BUSY_LONG_WAIT_EVERY = 5
_BUSY_MAX_RETRIES = 10


class _ServerBusy(GeminiWebError):
    """伺服器暫時無法服務（HTTP 5xx）或請求逾時——可等待後重試（僅內部使用）。"""


def provider_scheme(provider: str) -> str:
    """回傳供應商的請求格式（gemini／openai／anthropic）；未知則視為 openai。"""
    return API_PROVIDERS.get(provider, {}).get("scheme", "openai")


def default_model(provider: str) -> str:
    """回傳供應商的建議預設模型（清單第一項）；無則空字串。"""
    models = API_PROVIDERS.get(provider, {}).get("models", [])
    return models[0] if models else ""


class ChatApiSession:
    """以 OpenAI／Anthropic 相容 API 進行翻譯，多金鑰輪換。"""

    def __init__(
        self,
        api_keys: list[str],
        model: str,
        *,
        scheme: str = "openai",
        base_url: str = "",
        system_prompt: str = "",
        log: Callable[[str], None] | None = None,
        stop_event=None,
        timeout: int = 0,
        proxy: str = "",
        error_policy: dict | None = None,
        thinking_level: str = "",
        thinking_switch: str = "",
        extra_body: str = "",
    ) -> None:
        self._keys = [k.strip() for k in (api_keys or []) if k.strip()]
        self._model = (model or "").strip()
        # 思考程度／開關（空白＝不送，見模組上方「思考程度」註解）
        self._thinking_level = (thinking_level or "").strip()
        self._thinking_switch = thinking_switch if thinking_switch in ("on", "off") else ""
        self._extra_body_text = extra_body or ""
        self._extra_body: dict = {}
        # 進階設定：各種錯誤要中斷或重試（見 gemini_web.ERROR_POLICY_DEFAULTS）
        self._policy = resolve_error_policy(error_policy)
        self._timeout = int(timeout) if timeout and int(timeout) > 0 else _TIMEOUT
        self._proxy = net_proxy.normalize(proxy)
        self._scheme = scheme if scheme in ("openai", "anthropic") else "openai"
        self._base_url = (base_url or "").strip().rstrip("/")
        self._system_prompt = system_prompt or ""
        self._log = log or (lambda m: print(f"[openai_api] {m}"))
        self._stop_event = stop_event
        self._idx = 0  # round-robin 游標
        self._cooldown_until = [0.0] * len(self._keys)
        # 本批是否已成功翻譯過：之後的連線失敗／中途斷線／非 JSON 回應才視為暫時
        # 斷線（等待重試），見 _connection_error
        self._had_success = False

    # ── 生命週期（對齊其他後端介面） ──

    def open(self, *_a, **_kw) -> None:
        if not self._keys:
            raise GeminiWebError("API 模式但未設定任何 API 金鑰")
        if not self._base_url:
            raise GeminiWebError("未設定 API 端點（base_url）")
        if not self._model:
            raise GeminiWebError("未設定 API 模型")
        try:
            self._extra_body = parse_extra_body(self._extra_body_text)
        except ValueError as e:
            raise GeminiWebError(f"自定義{e}") from None
        self._log(f"API 後端就緒：{self._scheme} @ {self._base_url}，"
                  f"模型 {self._model}，共 {len(self._keys)} 把金鑰輪換，"
                  f"逾時 {self._timeout}s"
                  + (f"，代理 {self._proxy}" if self._proxy else ""))

    def close(self) -> None:
        pass

    def start_new_session(self) -> None:
        """API 無對話狀態（每次請求獨立、金鑰已輪換），無需重開；保留同名介面。"""
        return

    def __enter__(self) -> "ChatApiSession":
        self.open()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # ── 翻譯 ──

    def translate(self, prompt_text: str) -> str:
        """送一次請求並回傳譯文。

        金鑰輪換並跳過冷卻中的金鑰；遇 429 依 Retry-After 冷卻後換下一把。
        所有金鑰皆冷卻時：最近解除在可接受範圍→等待後重試；否則丟
        :class:`GeminiQuotaExceeded`。5xx 由伺服器暫時性錯誤流程等待重試。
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
                    cd = getattr(e, "retry_after", None) or _RPM_COOLDOWN
                    self._cooldown_until[i] = self._now() + cd
                    self._log(f"  金鑰 #{i + 1} 達速率上限(429)，"
                              f"冷卻約 {int(cd)}s，換下一把…")
                    continue
                except _ServerBusy as e:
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
                    break
            if busy_wait:
                continue
            # 這一圈沒有任何金鑰可用（全部冷卻中）
            soonest = min(self._cooldown_until)
            wait = soonest - self._now()
            if wait > _ALL_COOLDOWN_MAX_WAIT or waits >= _MAX_WAIT_ROUNDS:
                raise GeminiQuotaExceeded(
                    f"所有 {n} 把金鑰反覆達速率上限，終止（{last_quota}）")
            wait = max(1.0, wait) + 0.5
            self._log(f"  所有金鑰暫時冷卻中，等待約 {int(wait)}s 後重試…")
            if not self._sleep_with_stop(wait):
                raise GeminiAborted("等待金鑰冷卻時收到停止指令")
            waits += 1

    # ── 請求組裝／送出 ──

    def _request(self, key: str, prompt_text: str) -> str:
        url, headers, body = self._build_request(key, prompt_text)
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with net_proxy.urlopen(req, timeout=self._timeout,
                                   proxy=self._proxy) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise self._connection_error(f"API 回應不是 JSON：{e}") from e
        except TimeoutError as e:
            # socket 讀取逾時（"The read operation timed out"）。多半是伺服器高負載時
            # 排隊變慢 → 比照 5xx 等待後重試，不中斷整批。原訊息看不出可調整，
            # 這裡明說目前值與調整位置：若這一話太長而每次都逾時，要調高設定。
            raise self._policy_error(
                "api_timeout",
                f"API 回應逾時（超過 {self._timeout} 秒未收到完整回覆；"
                f"若每次都逾時，可到「連線設定 → API 逾時」調高）") from e
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            if e.code == 429:
                exc = GeminiQuotaExceeded("HTTP 429（額度/速率上限）")
                exc.retry_after = self._parse_retry_after(e)  # type: ignore[attr-defined]
                raise exc from e
            if e.code in _TRANSIENT_HTTP:
                raise self._policy_error(
                    "api_5xx",
                    f"HTTP {e.code}（伺服器忙碌/暫時無法服務）：{err_body[:200]}") from e
            raise self._policy_error(
                "api_4xx", f"API 錯誤 HTTP {e.code}：{err_body[:300]}") from e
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
        """依進階設定：重試 → _ServerBusy（等待重試）；中斷 → GeminiWebError。"""
        return policy_error(self._policy, key, msg, busy_cls=_ServerBusy,
                            default_note=default_note)

    def _connection_error(self, msg: str) -> GeminiWebError:
        """連線失敗／中途斷線／非 JSON 回應 → 依本批是否成功翻譯過分成兩個設定項目。

        成功過（預設重試）→ 多半是網路一時中斷，比照 5xx 等待重試、達上限後暫時
        跳過並補翻。還沒成功過（預設中斷）→ 多半是設定問題（Proxy／端點網址／
        網路），讓協調器中斷整批（見 gemini_api 同名方法）。
        """
        if self._had_success:
            return self._policy_error(
                "api_conn_after_ok", msg, "（先前已成功翻譯過，視為暫時斷線）")
        return self._policy_error(
            "api_conn_first", msg,
            "；本批還沒成功翻譯過，多半是網路、Proxy 或端點網址設定問題，先中斷")

    def _build_request(self, key: str, prompt_text: str) -> tuple[str, dict, dict]:
        """依 scheme 組出 (url, headers, body)。"""
        if self._scheme == "anthropic":
            url = f"{self._base_url}/messages"
            headers = {
                "Content-Type": "application/json",
                "User-Agent": net_proxy.USER_AGENT,
                "x-api-key": key,
                "anthropic-version": _ANTHROPIC_VERSION,
            }
            body: dict = {
                "model": self._model,
                "max_tokens": _ANTHROPIC_MAX_TOKENS,
                "messages": [{"role": "user", "content": prompt_text}],
            }
            if self._system_prompt.strip():
                body["system"] = self._system_prompt
            if self._thinking_level:
                body["output_config"] = {"effort": self._thinking_level}
            if self._thinking_switch:
                body["thinking"] = {
                    "type": THINKING_SWITCH_VALUES["anthropic"][self._thinking_switch]}
            return url, headers, body
        # openai（含 DeepSeek／GLM／自定義）
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": net_proxy.USER_AGENT,
            "Authorization": f"Bearer {key}",
        }
        messages = []
        if self._system_prompt.strip():
            messages.append({"role": "system", "content": self._system_prompt})
        messages.append({"role": "user", "content": prompt_text})
        body = {"model": self._model, "messages": messages}
        if self._thinking_level:
            body["reasoning_effort"] = self._thinking_level
        if self._thinking_switch:
            body["thinking"] = {
                "type": THINKING_SWITCH_VALUES["openai"][self._thinking_switch]}
        body.update(self._extra_body)
        return url, headers, body

    def _extract_text(self, payload: dict) -> str:
        """依 scheme 從回應取出譯文；取不到／被拒則丟 GeminiWebError。"""
        if self._scheme == "anthropic":
            stop = payload.get("stop_reason", "")
            if stop == "max_tokens":
                # 輸出達上限被截斷：即使有部分文字也不收（否則半套翻譯會被當成功存檔）
                raise GeminiResponseTruncated(
                    "API 輸出達上限被截斷（stop_reason=max_tokens），這一話內容太長")
            blocks = payload.get("content", []) or []
            text = "".join(
                b.get("text", "") for b in blocks
                if isinstance(b, dict) and b.get("type", "text") == "text").strip()
            if not text:
                if stop == "refusal":
                    # 模型依安全政策拒答 → 視同被審查
                    raise GeminiContentBlocked(f"API 拒絕回應（stop_reason={stop}）")
                raise GeminiWebError(f"API 回應為空（stop_reason={stop}）")
            return text
        # openai
        choices = payload.get("choices", []) or []
        if not choices:
            raise GeminiWebError(f"API 無回應內容：{str(payload)[:200]}")
        finish = choices[0].get("finish_reason", "")
        if finish == "length":
            # 輸出達上限被截斷：即使有部分文字也不收（否則半套翻譯會被當成功存檔）
            raise GeminiResponseTruncated(
                "API 輸出達上限被截斷（finish_reason=length），這一話內容太長")
        msg = choices[0].get("message", {}) or {}
        text = (msg.get("content") or "").strip()
        if not text:
            if finish in ("content_filter", "sensitive"):
                # 供應商的內容過濾擋下回應 → 視同被審查（GLM 用 sensitive）
                raise GeminiContentBlocked(
                    f"API 回應被內容過濾擋下（finish_reason={finish}）")
            raise GeminiWebError(f"API 回應為空（finish_reason={finish}）")
        return text

    @staticmethod
    def _parse_retry_after(err: urllib.error.HTTPError) -> float | None:
        """從 429 的 ``Retry-After`` 標頭抽秒數（純數字）；無則 None。"""
        try:
            ra = err.headers.get("Retry-After") if err.headers else None
            if ra and ra.strip().replace(".", "", 1).isdigit():
                return float(ra.strip())
        except Exception:
            pass
        return None

    # ── 輔助 ──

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
