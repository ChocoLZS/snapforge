"""多模态大模型（VLM）后端：把截图**还原成 Markdown**，而不只是识别文字.

## 与本地 OCR 的本质区别

RapidOCR / Tesseract 做的是「检测文本框 → 逐个识别字符」，输出是一堆**没有结构的行**。
你不知道哪一行是标题、哪些行是一个表格、哪几行属于同一个列表项。

VLM 看的是**整张图**，能同时理解文字与版面，因此可以还原出：
标题层级、有序/无序列表、表格、代码块、引用、加粗/斜体、分隔线、阅读顺序
（多栏排版也能正确串起来）。

## 只依赖标准库

用 ``urllib.request`` 直接发 HTTP，不引入 ``requests`` / ``openai`` / ``anthropic``
这些包 —— 截图工具的主依赖已经够重了，为了一个可选功能再拉三个 SDK 不划算，
而且它们的版本演进比 HTTP 协议本身快得多。

## 三种协议覆盖绝大多数服务

============  ==========================================================
``openai``    ``POST {base}/chat/completions``，``image_url`` 传 data URI。
              **OpenAI、Azure、DeepSeek、通义千问、智谱、Moonshot、vLLM、
              LM Studio、Ollama 的 /v1 兼容口**都走这个协议 —— 一个实现
              覆盖了市面上绝大部分选择。
``anthropic`` ``POST {base}/v1/messages``，``source.data`` 传 base64。
``ollama``    ``POST {base}/api/chat``，``images`` 数组传裸 base64。
              本地跑 qwen2.5vl / llava / minicpm-v 用它，**数据不出本机**。
============  ==========================================================

## 三条硬约束

1. **必须显式配置才会启用** —— ``available()`` 要求填了地址与模型。默认后端顺序
   仍是 ``rapidocr → tesseract``，VLM 不会偷偷把截图发到网上。
2. **失败一定回退** —— 网络不通 / Key 失效 / 服务商限流时，除非用户明确关掉
   ``vlm_fallback``，否则自动用本地 OCR 出结果，并在提示里说明。
3. **绝不抛异常** —— 与其它后端同一契约：所有失败都转成中文 ``error``。
"""

from __future__ import annotations

import base64
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from PySide6.QtGui import QImage

from ..log import get_logger
from .base import OcrBackend, OcrLine, OcrResult, empty_result, error_result

log = get_logger(__name__)

__all__ = ["VlmBackend", "PROVIDERS", "DEFAULT_BASE_URLS", "DEFAULT_MODELS",
           "MARKDOWN_PROMPT", "PLAIN_PROMPT", "build_request", "parse_response",
           "prepare_image_bytes", "list_models"]

#: 服务商标识 → 中文说明（设置界面直接用）
PROVIDERS: dict[str, str] = {
    "openai": "OpenAI 兼容（OpenAI / DeepSeek / 通义千问 / 智谱 / Moonshot / vLLM / LM Studio）",
    "anthropic": "Anthropic Claude",
    "ollama": "Ollama（本地模型，数据不出本机）",
    "custom": "自定义（OpenAI 兼容协议）",
}

#: 各服务商的默认接口地址
DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "ollama": "http://127.0.0.1:11434",
    "custom": "",
}

#: 常见模型名（只是候选提示，用户可以手填任意模型）
DEFAULT_MODELS: dict[str, tuple[str, ...]] = {
    "openai": ("gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini"),
    "anthropic": ("claude-sonnet-4-20250514", "claude-opus-4-20250514"),
    "ollama": ("qwen2.5vl:7b", "llava:13b", "minicpm-v:8b", "llama3.2-vision:11b"),
    "custom": (),
}

#: 环境变量名（优先于配置文件里的明文 Key）
API_KEY_ENV = "SNAPFORGE_VLM_API_KEY"

# --------------------------------------------------------------------------- #
# 提示词
# --------------------------------------------------------------------------- #
MARKDOWN_PROMPT = """你是一个精确的截图转 Markdown 引擎。请把图片里的内容**忠实**还原成 Markdown。

必须遵守：

1. **逐字转录**，不要翻译、不要改写、不要总结、不要补充图片里没有的内容。
2. **保留版面结构**：
   - 标题按层级用 `#` `##` `###`（依据字号与粗细判断）
   - 列表用 `-` 或 `1.`，嵌套用两个空格缩进
   - 表格用 Markdown 表格语法，保留表头分隔行
   - 代码、命令行、配置、路径用 ``` 代码块（尽量标注语言）
   - 引用用 `>`；分隔线用 `---`
   - 按钮、菜单项、字段名等界面元素可用 `反引号`
3. **数字与标识符必须一字不差**：金额、订单号、版本号、IP、路径、时间戳、
   错误码、变量名。这是最关键的一条 —— 认错一个字符这张图就白截了。
4. **阅读顺序**：多栏排版按人的阅读顺序串成一条流，不要把两栏交错输出。
5. 图片里的图标、按钮若没有文字，用 `[图标: 描述]` 标注；纯装饰元素忽略。
6. 如果某处文字看不清，写 `[?]`，**不要猜**。
7. **只输出 Markdown 本身**，不要任何前言、解释或总结，不要用 ``` 包裹整个回答。

直接开始输出 Markdown。"""

PLAIN_PROMPT = """请把图片中的所有文字**逐字**转录出来，保持原有的换行与顺序。

必须遵守：

1. 不要翻译、不要改写、不要总结、不要添加图片里没有的内容。
2. 数字与标识符（金额、编号、路径、版本号、错误码）必须一字不差。
3. 看不清的地方写 `[?]`，不要猜。
4. 只输出文字本身，不要任何前言或解释。"""


def _strip_code_fence(text: str) -> str:
    """去掉模型有时会自作主张加的整段 ``` 包裹。

    提示词里明确要求不要包裹，但模型仍会偶发地把整个回答放进一个代码块里 ——
    那就成了「Markdown 里套 Markdown」，渲染出来是一大坨灰底。这里剥掉最外层的
    围栏，但**只在整段确实被一个围栏包住时**才动手，避免误删正文里的代码块。
    """
    body = text.strip()
    if not body.startswith("```"):
        return text
    lines = body.splitlines()
    if len(lines) < 3 or not lines[-1].strip().startswith("```"):
        return text
    # 第一行 ```lang 之后到最后一个 ``` 之间就是内容
    inner = lines[1:-1]
    # 只有当围栏内**没有**同级的 ``` 时才认为它是包裹（否则是正文里的代码块）
    if any(line.strip().startswith("```") for line in inner):
        return text
    return "\n".join(inner).strip()


# --------------------------------------------------------------------------- #
# 图片准备
# --------------------------------------------------------------------------- #
def prepare_image_bytes(image: QImage, *, max_edge: int = 1600, quality: int = 88,
                        fmt: str = "JPEG") -> bytes:
    """把 QImage 压成适合上传的字节。

    为什么必须压缩：一张 4K 截图的 PNG 可能有 8~15MB，base64 之后还要再涨 33%，
    很容易撞上服务商 10MB / 20MB 的请求上限，而且传输慢得离谱。
    压到长边 1600 + JPEG 之后通常只有 150~400KB，识别质量几乎无损
    （VLM 的视觉编码器本来也会把图缩到千级像素）。
    """
    from ..capture.imageutils import qimage_to_pil

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter

    target = image
    # 先把 alpha 合成到白底上，**必须**在 QImage 阶段做：
    # ``qimage_to_pil`` 内部转 RGB 时会丢 alpha，透明像素直接变成纯黑 ——
    # 带透明的截图（贴图、去背景过的图）发出去就是"白字压黑底"，
    # 识别率会明显下降。
    if image.hasAlphaChannel():
        flattened = QImage(image.size(), QImage.Format.Format_RGB32)
        flattened.fill(Qt.GlobalColor.white)
        painter = QPainter(flattened)
        painter.drawImage(0, 0, image)
        painter.end()
        target = flattened

    longest = max(target.width(), target.height())
    if max_edge > 0 and longest > max_edge:
        ratio = max_edge / float(longest)
        target = target.scaled(
            max(1, int(target.width() * ratio)),
            max(1, int(target.height() * ratio)),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
    pil_image = qimage_to_pil(target)
    if fmt.upper() == "JPEG" and pil_image.mode not in ("RGB", "L"):
        # JPEG 不支持透明通道：铺白底，避免透明区域变黑
        from PIL import Image as _Image

        background = _Image.new("RGB", pil_image.size, (255, 255, 255))
        if pil_image.mode == "RGBA":
            background.paste(pil_image, mask=pil_image.split()[-1])
        else:
            background.paste(pil_image.convert("RGB"))
        pil_image = background
    buffer = io.BytesIO()
    pil_image.save(buffer, format=fmt.upper(), quality=quality, optimize=True)
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# 请求构造（与网络分离，便于单测）
# --------------------------------------------------------------------------- #
def _open_validated(request: urllib.request.Request, timeout: float):
    """发起 HTTP 请求前的**最后一道校验**。

    ``build_request`` 已经拒绝过非 http(s) 的接口地址，但那是纯函数层面的
    约束；这里是网络调用的守门员 —— 无论上游怎么改，真正发起连接前都再查
    一次 scheme，杜绝 file:// / ftp:// 之类协议经任何路径流到网络层。
    请求的目标是用户在设置里自己填的 VLM 端点（含本机 Ollama），这既是
    产品的功能本身，也是必须守住的安全边界。
    """
    if urllib.parse.urlparse(request.full_url).scheme.lower() not in ("http", "https"):
        raise ValueError("接口地址必须以 http:// 或 https:// 开头")
    opener = urllib.request.build_opener()
    return opener.open(request, timeout=timeout)


def build_request(provider: str, *, base_url: str, model: str, api_key: str,
                  image_bytes: bytes, prompt: str, timeout: int,
                  temperature: float = 0.0, mime: str = "image/jpeg",
                  ) -> tuple[urllib.request.Request, bytes]:
    """构造 HTTP 请求。**纯函数**：不联网，便于把协议细节测透。"""
    key = (provider or "openai").strip().lower()
    base = (base_url or DEFAULT_BASE_URLS.get(key, "")).rstrip("/")
    if not base:
        raise ValueError("未配置接口地址（base_url）")
    # 只放行 http(s)。接口地址是用户在设置里填的，但 urlopen 并不限于
    # HTTP —— file:// / ftp:// 等协议若被填进来会被同样发起，必须在
    # 构造请求前就挡掉，而不是等到网络层。
    if urllib.parse.urlparse(base).scheme.lower() not in ("http", "https"):
        raise ValueError("接口地址必须以 http:// 或 https:// 开头")
    if not model:
        raise ValueError("未配置模型名")

    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_uri = f"data:{mime};base64,{b64}"

    if key == "ollama":
        # Ollama 原生协议：images 是**裸 base64 数组**（不带 data URI 前缀）
        url = f"{base}/api/chat"
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt, "images": [b64]}],
            "stream": False,
            "options": {"temperature": float(temperature)},
        }
        headers = {"Content-Type": "application/json"}
    elif key == "anthropic":
        url = f"{base}/v1/messages"
        payload = {
            "model": model,
            "max_tokens": 4096,
            "temperature": float(temperature),
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64",
                                                 "media_type": mime, "data": b64}},
                    {"type": "text", "text": prompt},
                ],
            }],
        }
        headers = {"Content-Type": "application/json",
                   "x-api-key": api_key,
                   "anthropic-version": "2023-06-01"}
    else:
        # openai 与 custom 都走 OpenAI 兼容协议
        url = f"{base}/chat/completions"
        payload = {
            "model": model,
            "temperature": float(temperature),
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }],
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    return request, body


def list_models(provider: str, *, base_url: str = "", api_key: str = "",
                timeout: int = 15) -> list[str]:
    """探测服务商当前可用的模型列表（HTTP GET，失败抛 ``ValueError``，中文说明）。

    * ``openai``/``custom`` → ``GET {base}/models``
    * ``anthropic``         → ``GET {base}/v1/models``
    * ``ollama``            → ``GET {base}/api/tags``（本地无需 Key）

    仅供设置界面的「探测可用模型」按钮使用：模型名靠用户手填很容易拼错
    （``qwen-vl-max-latest`` 少个后缀就是 404），列一次表让用户直接选。
    只允许 http(s)（复用 :func:`_open_validated` 守门）。
    """
    key = (provider or "openai").strip().lower()
    base = (base_url or DEFAULT_BASE_URLS.get(key, "")).rstrip("/")
    if not base:
        raise ValueError("未配置接口地址（base_url）")
    if urllib.parse.urlparse(base).scheme.lower() not in ("http", "https"):
        raise ValueError("接口地址必须以 http:// 或 https:// 开头")

    if key == "ollama":
        url = f"{base}/api/tags"
        headers: dict[str, str] = {}
    elif key == "anthropic":
        url = f"{base}/v1/models"
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    else:
        url = f"{base}/models"
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _open_validated(request, timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        hint = {401: "API Key 无效或未填", 403: "没有该接口的访问权限",
                404: "服务商不支持模型列表接口，请手动填写模型名",
                429: "触发限流，稍后再试"}.get(exc.code, "")
        raise ValueError(f"探测失败：HTTP {exc.code}。{hint}".strip()) from exc
    except urllib.error.URLError as exc:
        raise ValueError(
            f"无法连接 {base_url or base}：{exc.reason}"
            + ("（Ollama 需要先启动：ollama serve）" if key == "ollama" else "")) from exc
    except TimeoutError as exc:
        raise ValueError(f"探测超时（{timeout}s）。") from exc

    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise ValueError("服务端返回的不是 JSON。") from exc
    if isinstance(data, dict) and data.get("error"):
        err = data["error"]
        raise ValueError(str(err.get("message") if isinstance(err, dict) else err))

    if key == "ollama":
        entries = [m.get("name") or m.get("model") for m in (data.get("models") or [])
                   if isinstance(m, dict)]
    else:
        entries = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict)]
    models = sorted({str(entry).strip() for entry in entries if entry})
    if not models:
        raise ValueError("服务商没有返回任何模型，请手动填写模型名。")
    return models


def parse_response(provider: str, raw: bytes) -> str:
    """从各家响应里取出正文。**纯函数**，便于用真实响应样本做测试。"""
    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"服务端返回的不是 JSON：{text[:200]}") from exc

    if isinstance(data, dict) and data.get("error"):
        # OpenAI / Anthropic / Ollama 的错误结构不同，但都有可读消息
        err = data["error"]
        message = err.get("message") if isinstance(err, dict) else str(err)
        raise ValueError(str(message or err))

    key = (provider or "openai").strip().lower()
    try:
        if key == "ollama":
            return str((data.get("message") or {}).get("content") or "").strip()
        if key == "anthropic":
            blocks = data.get("content") or []
            return "".join(str(b.get("text") or "") for b in blocks
                           if isinstance(b, dict)).strip()
        choices = data.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):        # 少数服务商返回分段内容
            return "".join(str(part.get("text") or "") for part in content
                           if isinstance(part, dict)).strip()
        return str(content or "").strip()
    except (AttributeError, IndexError, TypeError) as exc:
        raise ValueError(f"无法解析服务端响应结构：{text[:200]}") from exc


# --------------------------------------------------------------------------- #
# 后端
# --------------------------------------------------------------------------- #
class VlmBackend(OcrBackend):
    """多模态大模型后端（把截图还原成 Markdown）。"""

    name = "vlm"
    display_name = "多模态大模型（理解版面，输出 Markdown）"

    #: 运行期配置（由门面在调用前注入；配置对象本身就是 Settings 里的 OcrConfig）
    _config: Any = None

    @classmethod
    def configure(cls, config: Any) -> None:  # noqa: ANN401
        """注入配置。校验与识别都会读它。"""
        cls._config = config

    # ------------------------------------------------------------------ #
    @classmethod
    def _settings(cls) -> Any:  # noqa: ANN401
        if cls._config is not None:
            return cls._config
        try:                                  # 没注入时退回全局配置
            from ..config import Settings

            return Settings().load().ocr
        except Exception:  # noqa: BLE001
            return None

    @classmethod
    def api_key(cls) -> str:
        """取 API Key：**环境变量优先**，避免明文 Key 落在配置文件里。"""
        from_env = os.environ.get(API_KEY_ENV, "").strip()
        if from_env:
            return from_env
        config = cls._settings()
        return str(getattr(config, "vlm_api_key", "") or "").strip()

    @classmethod
    def available(cls) -> bool:
        """是否**已配置**到可以用的程度。

        注意这里**不检查网络**：探测网络会让「设置界面打开时卡一下」，
        而且服务商临时不通不代表没配置。真正的失败在 :meth:`recognize` 里处理，
        并且会回退到本地 OCR。
        """
        try:
            config = cls._settings()
            if config is None:
                return False
            provider = str(getattr(config, "vlm_provider", "openai") or "openai").lower()
            model = str(getattr(config, "vlm_model", "") or "").strip()
            base = str(getattr(config, "vlm_base_url", "") or "").strip() \
                or DEFAULT_BASE_URLS.get(provider, "")
            if not model or not base:
                return False
            # 本地 Ollama 不需要 Key；云端服务没有 Key 直接判不可用，省得白跑一趟
            if provider in ("openai", "anthropic") and not cls.api_key():
                return False
            return True
        except Exception as exc:  # noqa: BLE001
            log.debug("探测 VLM 后端失败：%s", exc)
            return False

    @classmethod
    def languages(cls) -> tuple[str, ...]:
        """VLM 不限语言（取决于模型能力），这里只声明默认组合。"""
        return ("chi_sim", "eng")

    @classmethod
    def info(cls) -> dict[str, Any]:  # type: ignore[override]
        data = super().info()
        config = cls._settings()
        provider = str(getattr(config, "vlm_provider", "openai") or "openai").lower()
        data["provider"] = provider
        data["model"] = str(getattr(config, "vlm_model", "") or "")
        data["base_url"] = (str(getattr(config, "vlm_base_url", "") or "")
                            or DEFAULT_BASE_URLS.get(provider, ""))
        data["markdown"] = True               # 这个后端能真正还原版面
        data["local"] = provider == "ollama"  # 是否数据不出本机
        return data

    # ------------------------------------------------------------------ #
    def recognize(self, image: QImage, *, languages: str, preprocess: bool) -> OcrResult:
        """把截图交给 VLM，返回 Markdown。

        ``languages`` / ``preprocess`` 在这里**不适用**：VLM 不需要语言包，
        也不需要灰度增强（它期望看到原图的样子）。参数保留是为了接口统一。
        """
        del languages, preprocess
        started = time.perf_counter()

        if image is None or image.isNull() or image.width() <= 0 or image.height() <= 0:
            return error_result(self.name, "图像为空，无法识别。")

        config = self._settings()
        if config is None:
            return error_result(self.name, "读取 VLM 配置失败。")

        provider = str(getattr(config, "vlm_provider", "openai") or "openai").lower()
        model = str(getattr(config, "vlm_model", "") or "").strip()
        base_url = (str(getattr(config, "vlm_base_url", "") or "").strip()
                    or DEFAULT_BASE_URLS.get(provider, ""))
        want_markdown = bool(getattr(config, "output_markdown", True))
        prompt = str(getattr(config, "vlm_prompt", "") or "").strip() \
            or (MARKDOWN_PROMPT if want_markdown else PLAIN_PROMPT)
        timeout = int(getattr(config, "vlm_timeout", 120) or 120)
        temperature = float(getattr(config, "vlm_temperature", 0.0) or 0.0)
        max_edge = int(getattr(config, "vlm_max_edge", 1600) or 1600)

        if not model:
            return error_result(self.name, "未配置模型名（设置 → 文字识别 → 多模态大模型）。")
        if not base_url:
            return error_result(self.name, "未配置接口地址（设置 → 文字识别 → 多模态大模型）。")
        if provider in ("openai", "anthropic") and not self.api_key():
            return error_result(
                self.name,
                f"未配置 API Key。推荐用环境变量：export {API_KEY_ENV}=你的密钥")

        try:
            payload = prepare_image_bytes(image, max_edge=max_edge)
        except Exception as exc:  # noqa: BLE001 - 编码失败（缺 PIL 等）
            return error_result(self.name, f"图片编码失败：{exc}")

        try:
            request, _body = build_request(
                provider, base_url=base_url, model=model, api_key=self.api_key(),
                image_bytes=payload, prompt=prompt, timeout=timeout,
                temperature=temperature)
        except ValueError as exc:
            return error_result(self.name, str(exc))

        log.info("VLM 请求：provider=%s model=%s 图片 %d KB（长边 ≤%d）",
                 provider, model, len(payload) // 1024, max_edge)

        try:
            with _open_validated(request, timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            hint = {
                401: "API Key 无效或已过期",
                403: "没有该模型的访问权限",
                404: "接口地址或模型名不对",
                429: "触发限流，稍后再试或换模型",
            }.get(exc.code, "")
            return error_result(
                self.name, f"服务端返回 HTTP {exc.code}。{hint} {detail}".strip())
        except urllib.error.URLError as exc:
            return error_result(
                self.name,
                f"无法连接 {base_url}：{exc.reason}。"
                + ("（Ollama 需要先启动：ollama serve）" if provider == "ollama" else ""))
        except TimeoutError:
            return error_result(self.name, f"请求超时（{timeout}s）。可在设置里调大超时。")
        except Exception as exc:  # noqa: BLE001 - 网络层兜底
            return error_result(self.name, f"请求失败：{exc}")

        try:
            text = parse_response(provider, raw)
        except ValueError as exc:
            return error_result(self.name, f"解析响应失败：{exc}")

        if want_markdown:
            text = _strip_code_fence(text)

        elapsed = time.perf_counter() - started
        if not text:
            return empty_result(self.name, elapsed=elapsed)

        # VLM 不返回逐行坐标，但把每行也填进 lines，方便「按行复制」等既有功能
        lines = [OcrLine(text=line, box=None, confidence=1.0)
                 for line in text.splitlines() if line.strip()]
        log.info("VLM 识别完成：%d 字符 / %d 行，耗时 %.2fs",
                 len(text), len(lines), elapsed)
        return OcrResult(text=text, lines=lines, backend=self.name,
                         elapsed=elapsed, error="", markdown=want_markdown)
