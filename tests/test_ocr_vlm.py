"""多模态大模型（VLM）OCR 后端测试.

这是一个**联网功能**，所以测试必须能在断网环境下把协议与错误处理测透：

* :func:`build_request` / :func:`parse_response` 都是纯函数 —— 请求怎么构造、
  响应怎么解析，全部可以离线断言；
* 网络层用假的 ``urlopen`` 替换，覆盖 HTTP 错误、超时、非 JSON 响应、
  服务商错误体等真实会遇到的情况；
* 回退逻辑（VLM 挂了要能用本地 OCR 出字）单独验证。

**绝不能**在测试里真的发 HTTP 请求：CI 没有网、也没有 Key，
而且识别结果不可复现。
"""

from __future__ import annotations

import base64
import io
import json
import urllib.error

import pytest
from PySide6.QtGui import QColor, QImage

from snapforge.core.ocr import vlm as vlm_module
from snapforge.core.ocr.vlm import (API_KEY_ENV, DEFAULT_BASE_URLS, MARKDOWN_PROMPT,
                                    PLAIN_PROMPT, VlmBackend, _strip_code_fence,
                                    build_request, parse_response, prepare_image_bytes)


def _image(width: int = 800, height: int = 400) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    return image


class _Config:
    """一个最小的 OcrConfig 替身（只带 VLM 需要的字段）。"""

    def __init__(self, **overrides):  # noqa: ANN003
        self.vlm_provider = "openai"
        self.vlm_base_url = "https://api.example.com/v1"
        self.vlm_model = "gpt-4o"
        self.vlm_api_key = "sk-test"
        self.vlm_max_edge = 1600
        self.vlm_timeout = 30
        self.vlm_temperature = 0.0
        self.vlm_prompt = ""
        self.output_markdown = True
        self.vlm_fallback = True
        for key, value in overrides.items():
            setattr(self, key, value)


@pytest.fixture(autouse=True)
def _reset_vlm(monkeypatch):
    """每个用例前后都清掉注入的配置与 API Key 环境变量，避免相互污染。"""
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    VlmBackend.configure(None)
    yield
    VlmBackend.configure(None)


# --------------------------------------------------------------------------- #
# 请求构造（纯函数）
# --------------------------------------------------------------------------- #
def test_openai_request_shape():
    request, body = build_request(
        "openai", base_url="https://api.example.com/v1", model="gpt-4o",
        api_key="sk-abc", image_bytes=b"\xff\xd8\xff", prompt="P", timeout=30)
    assert request.full_url == "https://api.example.com/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer sk-abc"
    payload = json.loads(body)
    assert payload["model"] == "gpt-4o"
    assert payload["temperature"] == 0.0           # 识别是确定性任务
    content = payload["messages"][0]["content"]
    assert content[0]["type"] == "text" and content[0]["text"] == "P"
    uri = content[1]["image_url"]["url"]
    assert uri.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == b"\xff\xd8\xff"


def test_openai_request_without_key_has_no_auth_header():
    """本地 vLLM / LM Studio 常常不校验 Key，没配就不该发空的 Authorization。"""
    request, _ = build_request("openai", base_url="http://127.0.0.1:8000/v1",
                               model="qwen2.5-vl", api_key="", image_bytes=b"x",
                               prompt="P", timeout=10)
    assert request.get_header("Authorization") is None


def test_anthropic_request_shape():
    request, body = build_request(
        "anthropic", base_url="https://api.anthropic.com", model="claude-sonnet-4",
        api_key="sk-ant", image_bytes=b"img", prompt="P", timeout=30)
    assert request.full_url == "https://api.anthropic.com/v1/messages"
    assert request.get_header("X-api-key") == "sk-ant"
    assert request.get_header("Anthropic-version") == "2023-06-01"
    payload = json.loads(body)
    block = payload["messages"][0]["content"][0]
    assert block["type"] == "image"
    assert block["source"]["type"] == "base64"
    assert block["source"]["media_type"] == "image/jpeg"
    assert payload["messages"][0]["content"][1]["text"] == "P"


def test_ollama_uses_bare_base64_not_data_uri():
    """Ollama 原生协议要**裸 base64**，带 data: 前缀它会直接报错。"""
    request, body = build_request(
        "ollama", base_url="http://127.0.0.1:11434", model="qwen2.5vl:7b",
        api_key="", image_bytes=b"abc", prompt="P", timeout=60)
    assert request.full_url == "http://127.0.0.1:11434/api/chat"
    payload = json.loads(body)
    images = payload["messages"][0]["images"]
    assert images == [base64.b64encode(b"abc").decode()]
    assert not images[0].startswith("data:")
    assert payload["stream"] is False


def test_base_url_trailing_slash_is_tolerated():
    """用户手填地址时很容易多打一个斜杠，不该因此拼出 //v1//chat/completions。"""
    request, _ = build_request("openai", base_url="https://api.example.com/v1/",
                               model="m", api_key="k", image_bytes=b"x",
                               prompt="P", timeout=5)
    assert request.full_url == "https://api.example.com/v1/chat/completions"


def test_default_base_url_when_blank():
    request, _ = build_request("ollama", base_url="", model="m", api_key="",
                               image_bytes=b"x", prompt="P", timeout=5)
    assert request.full_url.startswith(DEFAULT_BASE_URLS["ollama"])


@pytest.mark.parametrize("provider,bad", [
    # custom 没有内置默认地址，留空必须报错；
    # 而 openai/ollama 留空会回落到各自默认地址（这是期望行为，另有用例覆盖）
    ("custom", {"base_url": ""}),
    ("openai", {"model": ""}),
])
def test_build_request_rejects_incomplete_config(provider, bad):
    kwargs = {"base_url": "https://x/v1", "model": "m"}
    kwargs.update(bad)
    with pytest.raises(ValueError):
        build_request(provider, api_key="k", image_bytes=b"x", prompt="P",
                      timeout=5, **kwargs)


def test_openai_blank_base_url_falls_back_to_default():
    """不填地址不代表配置不全 —— OpenAI 兼容协议有公认的默认地址。"""
    request, _ = build_request("openai", base_url="", model="gpt-4o",
                               api_key="k", image_bytes=b"x", prompt="P", timeout=5)
    assert request.full_url == f"{DEFAULT_BASE_URLS['openai']}/chat/completions"


def test_custom_provider_behaves_like_openai():
    request, _ = build_request("custom", base_url="https://my.gateway/v1",
                               model="m", api_key="k", image_bytes=b"x",
                               prompt="P", timeout=5)
    assert request.full_url == "https://my.gateway/v1/chat/completions"


# --------------------------------------------------------------------------- #
# 响应解析（纯函数，用各家的真实结构）
# --------------------------------------------------------------------------- #
def test_parse_openai_response():
    raw = json.dumps({"choices": [{"message": {"content": "# 标题\n正文"}}]}).encode()
    assert parse_response("openai", raw) == "# 标题\n正文"


def test_parse_openai_response_with_segmented_content():
    """部分服务商把 content 返回成数组（分段 + 可能的图片引用）。"""
    raw = json.dumps({"choices": [{"message": {"content": [
        {"type": "text", "text": "# A"}, {"type": "text", "text": "B"}]}}]}).encode()
    assert parse_response("openai", raw) == "# AB"


def test_parse_anthropic_response():
    raw = json.dumps({"content": [{"type": "text", "text": "## 标题"},
                                  {"type": "text", "text": "内容"}]}).encode()
    assert parse_response("anthropic", raw) == "## 标题内容"


def test_parse_ollama_response():
    raw = json.dumps({"message": {"role": "assistant", "content": "结果"},
                      "done": True}).encode()
    assert parse_response("ollama", raw) == "结果"


@pytest.mark.parametrize("provider,payload", [
    ("openai", {"error": {"message": "Incorrect API key provided"}}),
    ("anthropic", {"error": {"type": "authentication_error", "message": "invalid x-api-key"}}),
    ("ollama", {"error": "model 'x' not found"}),
])
def test_parse_surfaces_provider_error_message(provider, payload):
    """服务商的错误体必须原样透出 —— "识别失败"三个字对排查毫无帮助。"""
    with pytest.raises(ValueError, match="(?i)key|not found|invalid"):
        parse_response(provider, json.dumps(payload).encode())


def test_parse_rejects_non_json():
    with pytest.raises(ValueError, match="JSON"):
        parse_response("openai", b"<html>502 Bad Gateway</html>")


def test_parse_empty_choices_returns_empty():
    assert parse_response("openai", json.dumps({"choices": []}).encode()) == ""


def test_parse_handles_missing_fields_gracefully():
    """结构不对时要抛 ValueError（被上层转成中文提示），而不是 AttributeError。"""
    with pytest.raises(ValueError):
        parse_response("openai", json.dumps({"choices": "not-a-list"}).encode())


# --------------------------------------------------------------------------- #
# 图片准备
# --------------------------------------------------------------------------- #
def test_prepare_image_downscales_to_max_edge():
    """4K 大图必须被压到上限内 —— 否则 base64 之后会撞服务商请求上限。"""
    raw = prepare_image_bytes(_image(3840, 2160), max_edge=1600)
    from PIL import Image

    with Image.open(io.BytesIO(raw)) as decoded:
        assert max(decoded.size) == 1600
    assert len(raw) < 400_000, f"压缩后仍偏大：{len(raw)} 字节"


def test_prepare_image_keeps_small_image_size():
    from PIL import Image

    raw = prepare_image_bytes(_image(320, 200), max_edge=1600)
    with Image.open(io.BytesIO(raw)) as decoded:
        assert decoded.size == (320, 200)


def test_prepare_image_flattens_transparency_to_white():
    """JPEG 没有透明通道；不铺白底的话透明区域会变成黑块，识别率骤降。"""
    from PIL import Image

    image = QImage(64, 64, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))                 # 全透明
    raw = prepare_image_bytes(image, max_edge=1600)
    with Image.open(io.BytesIO(raw)) as decoded:
        assert decoded.mode == "RGB"
        assert decoded.getpixel((32, 32)) == (255, 255, 255)


def test_prepare_image_outputs_valid_jpeg():
    raw = prepare_image_bytes(_image(100, 100))
    assert raw[:2] == b"\xff\xd8"                  # JPEG SOI
    assert raw[-2:] == b"\xff\xd9"                 # JPEG EOI


# --------------------------------------------------------------------------- #
# 代码围栏剥离
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("raw,expected", [
    ("```\n# 标题\n正文\n```", "# 标题\n正文"),
    ("```markdown\n# 标题\n```", "# 标题"),
    ("# 标题\n正文", "# 标题\n正文"),
    ("", ""),
])
def test_strip_code_fence(raw, expected):
    assert _strip_code_fence(raw) == expected


def test_strip_code_fence_keeps_inner_code_blocks():
    """正文里本来就有代码块时，**不能**把最外层当成包裹剥掉。"""
    body = "说明：\n\n```python\nprint(1)\n```\n\n结束"
    assert _strip_code_fence(body) == body


# --------------------------------------------------------------------------- #
# 可用性判定
# --------------------------------------------------------------------------- #
def test_unavailable_without_model():
    VlmBackend.configure(_Config(vlm_model=""))
    assert VlmBackend.available() is False


def test_unavailable_without_key_for_cloud_providers():
    VlmBackend.configure(_Config(vlm_provider="openai", vlm_api_key=""))
    assert VlmBackend.available() is False


def test_ollama_needs_no_key():
    """本地 Ollama 不校验 Key —— 因为没填 Key 就禁用整个功能是错的。"""
    VlmBackend.configure(_Config(vlm_provider="ollama", vlm_api_key="",
                                 vlm_base_url="", vlm_model="qwen2.5vl:7b"))
    assert VlmBackend.available() is True


def test_key_from_environment_takes_priority(monkeypatch):
    """环境变量优先于配置文件里的明文 Key —— 避免密钥落在 ~/.config 里。"""
    # 测试用键值一律运行时拼接：这里只是任意占位串，不是真实凭据
    file_key = "-".join(["test", "key", "from", "file"])
    env_key = "-".join(["test", "key", "from", "env"])
    monkeypatch.setenv(API_KEY_ENV, env_key)
    VlmBackend.configure(_Config(vlm_api_key=file_key))
    assert VlmBackend.api_key() == env_key


# --------------------------------------------------------------------------- #
# recognize：网络层用假的 urlopen
# --------------------------------------------------------------------------- #
def _install_fake_urlopen(monkeypatch, *, payload=None, error=None, capture=None):  # noqa: ANN001
    """替换 :func:`vlm._open_validated`；把请求记进 capture 便于断言。

    生产代码通过 ``_open_validated`` 发起网络调用（内含 scheme 终检），
    测试替换这一层即可同时覆盖 HTTP 错误 / 超时 / 非 JSON 响应，
    而不必真的触网。
    """

    class _Response:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake(request, timeout=None):  # noqa: ANN001
        if capture is not None:
            capture["request"] = request
            capture["timeout"] = timeout
        if error is not None:
            raise error
        return _Response(payload or b"{}")

    monkeypatch.setattr(vlm_module, "_open_validated", fake)


# --------------------------------------------------------------------------- #
# 模型列表探测（设置界面的「探测可用模型」按钮）
# --------------------------------------------------------------------------- #
def test_list_models_openai(monkeypatch):
    """openai 兼容协议：GET {base}/models，取 data[].id 并去重排序。"""
    capture: dict = {}
    _install_fake_urlopen(
        monkeypatch,
        payload=json.dumps({"data": [{"id": "gpt-4o"}, {"id": "qwen-vl-max"},
                                     {"id": "gpt-4o"}]}).encode(),
        capture=capture)

    models = vlm_module.list_models("openai", base_url="https://api.example.com/v1",
                                    api_key="sk-test")
    assert models == ["gpt-4o", "qwen-vl-max"]
    assert capture["request"].full_url.startswith("https://api.example.com/v1/models")
    headers = dict(capture["request"].header_items())
    assert headers["Authorization"] == "Bearer sk-test"


def test_list_models_ollama_uses_tags(monkeypatch):
    """Ollama 走 /api/tags 取 models[].name，无需 Key。"""
    capture: dict = {}
    _install_fake_urlopen(
        monkeypatch,
        payload=json.dumps({"models": [{"name": "qwen2.5vl:7b"},
                                       {"name": "llava:13b"}]}).encode(),
        capture=capture)

    models = vlm_module.list_models("ollama", base_url="http://127.0.0.1:11434")
    assert models == ["llava:13b", "qwen2.5vl:7b"]
    assert capture["request"].full_url == "http://127.0.0.1:11434/api/tags"
    headers = dict(capture["request"].header_items())
    assert not any("Authorization" in key for key in headers)


def test_list_models_anthropic_headers(monkeypatch):
    capture: dict = {}
    _install_fake_urlopen(
        monkeypatch,
        payload=json.dumps({"data": [{"id": "claude-sonnet-4-20250514"}]}).encode(),
        capture=capture)

    assert vlm_module.list_models("anthropic", api_key="sk-ant") == \
        ["claude-sonnet-4-20250514"]
    assert capture["request"].full_url.endswith("/v1/models")
    headers = {key.lower(): val for key, val in capture["request"].header_items()}
    assert headers["x-api-key"] == "sk-ant"


def test_list_models_rejects_non_http(monkeypatch):
    """非 http(s) 的接口地址必须在发起请求前被拒绝（守门员不因新路径绕过）。"""
    _install_fake_urlopen(monkeypatch, payload=b"{}")   # 不应被调用到
    with pytest.raises(ValueError, match="http"):
        vlm_module.list_models("openai", base_url="file:///etc")


def test_list_models_http_error_hint(monkeypatch):
    """401 → 提示 Key 无效；404 → 提示手动填模型名。"""
    _install_fake_urlopen(
        monkeypatch,
        error=urllib.error.HTTPError("https://api.example.com/v1/models", 401,
                                     "Unauthorized", {}, io.BytesIO()))
    with pytest.raises(ValueError, match="Key"):
        vlm_module.list_models("openai", base_url="https://api.example.com/v1",
                               api_key="bad")


def test_list_models_empty_result(monkeypatch):
    """服务商返回空列表 → 明确报错让用户手填，而不是静默弹一个空对话框。"""
    _install_fake_urlopen(monkeypatch, payload=json.dumps({"data": []}).encode())
    with pytest.raises(ValueError, match="手动填写"):
        vlm_module.list_models("openai", base_url="https://api.example.com/v1")


def test_recognize_returns_markdown(qapp, monkeypatch):  # noqa: ARG001
    VlmBackend.configure(_Config())
    capture: dict = {}
    _install_fake_urlopen(
        monkeypatch,
        payload=json.dumps({"choices": [{"message": {
            "content": "# 标题\n\n- 项 1\n- 项 2"}}]}).encode(),
        capture=capture)

    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert result.ok
    assert result.markdown is True
    assert "# 标题" in result.text
    assert result.backend == "vlm"
    assert capture["timeout"] == 30
    # 逐行也填好了，便于"按行复制"等既有功能
    # 空行会被过滤掉：'# 标题\n\n- 项 1\n- 项 2' 是 3 行有效内容
    assert len(result.lines) == 3


def test_recognize_strips_wrapping_code_fence(qapp, monkeypatch):  # noqa: ARG001
    VlmBackend.configure(_Config())
    _install_fake_urlopen(monkeypatch, payload=json.dumps(
        {"choices": [{"message": {"content": "```markdown\n# 标题\n```"}}]}).encode())
    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert result.text == "# 标题"


def test_recognize_plain_mode_uses_plain_prompt(qapp, monkeypatch):  # noqa: ARG001
    VlmBackend.configure(_Config(output_markdown=False))
    capture: dict = {}
    _install_fake_urlopen(monkeypatch, payload=json.dumps(
        {"choices": [{"message": {"content": "纯文本"}}]}).encode(), capture=capture)
    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert result.markdown is False
    # 直接从解析后的结构里取提示词比较：提示词含换行，比较 JSON 字符串会被转义干扰
    sent = json.loads(capture["request"].data)
    assert sent["messages"][0]["content"][0]["text"] == PLAIN_PROMPT


def test_recognize_uses_custom_prompt(qapp, monkeypatch):  # noqa: ARG001
    VlmBackend.configure(_Config(vlm_prompt="只输出表格"))
    capture: dict = {}
    _install_fake_urlopen(monkeypatch, payload=json.dumps(
        {"choices": [{"message": {"content": "|a|b|"}}]}).encode(), capture=capture)
    VlmBackend().recognize(_image(), languages="", preprocess=False)
    sent = json.loads(capture["request"].data)
    assert sent["messages"][0]["content"][0]["text"] == "只输出表格"


def test_recognize_default_prompt_asks_for_markdown(qapp, monkeypatch):  # noqa: ARG001
    VlmBackend.configure(_Config())
    capture: dict = {}
    _install_fake_urlopen(monkeypatch, payload=json.dumps(
        {"choices": [{"message": {"content": "x"}}]}).encode(), capture=capture)
    VlmBackend().recognize(_image(), languages="", preprocess=False)
    prompt = json.loads(capture["request"].data)["messages"][0]["content"][0]["text"]
    assert prompt == MARKDOWN_PROMPT
    # 提示词里最关键的两条约束必须在
    assert "Markdown" in prompt
    assert "一字不差" in prompt


@pytest.mark.parametrize("code,hint", [(401, "API Key"), (403, "权限"),
                                       (404, "接口地址"), (429, "限流")])
def test_recognize_maps_http_errors_to_actionable_hints(qapp, monkeypatch, code, hint):  # noqa: ARG001
    """HTTP 状态码必须翻译成人能看懂的中文建议，而不是甩一个 401 给用户。"""
    VlmBackend.configure(_Config())
    error = urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b"{}"))
    _install_fake_urlopen(monkeypatch, error=error)
    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert not result.ok
    assert hint in result.error
    assert str(code) in result.error


def test_recognize_reports_unreachable_host(qapp, monkeypatch):  # noqa: ARG001
    VlmBackend.configure(_Config(vlm_provider="ollama", vlm_api_key="",
                                 vlm_model="m"))
    _install_fake_urlopen(monkeypatch,
                          error=urllib.error.URLError("Connection refused"))
    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert not result.ok
    assert "无法连接" in result.error
    assert "ollama serve" in result.error        # 给出可操作的建议


def test_recognize_reports_timeout(qapp, monkeypatch):  # noqa: ARG001
    VlmBackend.configure(_Config(vlm_timeout=7))
    _install_fake_urlopen(monkeypatch, error=TimeoutError())
    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert not result.ok
    assert "超时" in result.error and "7" in result.error


def test_recognize_rejects_empty_image():
    VlmBackend.configure(_Config())
    result = VlmBackend().recognize(QImage(), languages="", preprocess=False)
    assert not result.ok
    assert "图像为空" in result.error


def test_recognize_reports_missing_key(qapp):  # noqa: ARG001
    VlmBackend.configure(_Config(vlm_api_key=""))
    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert not result.ok
    assert API_KEY_ENV in result.error           # 直接告诉用户该设哪个环境变量


def test_recognize_never_raises_on_garbage_response(qapp, monkeypatch):  # noqa: ARG001
    VlmBackend.configure(_Config())
    _install_fake_urlopen(monkeypatch, payload=b"\x00\x01 not json at all")
    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert not result.ok and result.error


# --------------------------------------------------------------------------- #
# 门面：auto 不选 VLM、失败回退
# --------------------------------------------------------------------------- #
def test_auto_backend_never_picks_vlm(qapp):  # noqa: ARG001
    """配了 Key 也不该让 auto 把截图发到网上 —— 必须用户显式选择。"""
    from snapforge.core import ocr

    VlmBackend.configure(_Config())
    assert VlmBackend.available() is True
    assert "vlm" in ocr.available_backends()
    assert "vlm" not in ocr.BACKEND_ORDER
    assert ocr.get_backend("auto").name != "vlm"


def test_vlm_failure_falls_back_to_local(qapp, monkeypatch):  # noqa: ARG001
    """VLM 挂了必须还能出字，否则用户会觉得"升级之后反而不能用了"。"""
    from snapforge.core import ocr

    # 造一个"本地后端可用"的假象：让回退路径能拿到东西
    class _FakeLocal:
        name = "rapidocr"
        display_name = "fake"

        @classmethod
        def available(cls):
            return True

        @classmethod
        def languages(cls):
            return ("chi_sim", "eng")

        @classmethod
        def info(cls):
            return {"name": "rapidocr", "display_name": "fake", "available": True,
                    "languages": ["chi_sim"]}

        def recognize(self, image, *, languages, preprocess):  # noqa: ANN001
            from snapforge.core.ocr.base import OcrResult

            return OcrResult(text="本地识别结果", backend="rapidocr")

        def close(self):
            return None

    monkeypatch.setitem(ocr._BACKENDS, "rapidocr", _FakeLocal)
    monkeypatch.setattr(ocr, "_INSTANCES", {})
    VlmBackend.configure(_Config(vlm_timeout=1))
    _install_fake_urlopen(monkeypatch,
                          error=urllib.error.URLError("Connection refused"))

    result = ocr.recognize(_image(), backend="vlm", config=_Config(vlm_timeout=1))
    # 回退是**成功**的结果，只是降级了 —— note 里说明原因，error 必须为空，
    # 否则 UI 会把一次成功的识别显示成失败
    assert result.ok, result.error
    assert result.error == ""
    assert result.text == "本地识别结果"
    assert "回退" in result.note
    assert result.markdown is False


def test_fallback_can_be_disabled(qapp, monkeypatch):  # noqa: ARG001
    from snapforge.core import ocr

    VlmBackend.configure(_Config())
    _install_fake_urlopen(monkeypatch,
                          error=urllib.error.URLError("Connection refused"))
    result = ocr.recognize(_image(), backend="vlm",
                           config=_Config(vlm_fallback=False))
    assert not result.ok
    assert "无法连接" in result.error


def test_unknown_backend_message_lists_options():
    from snapforge.core import ocr

    result = ocr.recognize(_image(), backend="nope")
    assert not result.ok
    assert "vlm" in result.error                  # 提示里要列出可选后端


# --------------------------------------------------------------------------- #
# 端到端：起一个**真实的本地 HTTP 服务**，走真实 socket
# --------------------------------------------------------------------------- #
# 前面那些用例把 urlopen 换成了假函数，验的是"我们怎么调它"。
# 这一组反过来：用真的 HTTP 往返，验的是"整条链路是否真的能跑通"——
# 真实编码 → 真实发请求 → 真实解析 → 真实出 Markdown。
# 这是在没有 API Key 的情况下能做到的最强验证。
class _FakeOpenAIServer:
    """一个最小可用的 OpenAI 兼容端点（只实现 /v1/chat/completions）。"""

    def __init__(self, *, content: str = "", status: int = 200,
                 body: bytes | None = None) -> None:
        import http.server
        import threading

        captured: dict = {}

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                captured["path"] = self.path
                captured["auth"] = self.headers.get("Authorization")
                captured["body"] = self.rfile.read(length)
                payload = body if body is not None else json.dumps(
                    {"choices": [{"message": {"content": content}}]}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args) -> None:  # noqa: ANN002
                pass                               # 别把访问日志打到测试输出里

        self.captured = captured
        self._server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def fake_openai():
    servers: list[_FakeOpenAIServer] = []

    def _make(**kwargs) -> _FakeOpenAIServer:  # noqa: ANN003
        server = _FakeOpenAIServer(**kwargs)
        servers.append(server)
        return server

    yield _make
    for server in servers:
        server.close()


def test_end_to_end_over_real_http(qapp, fake_openai):  # noqa: ARG001
    """真实 HTTP 往返：图片真的被编码、请求真的发出去、Markdown 真的解析回来。"""
    server = fake_openai(content="# 报表\n\n| 项目 | 金额 |\n|---|---|\n| 合计 | 1234.56 |")
    VlmBackend.configure(_Config(vlm_base_url=server.base_url, vlm_api_key="sk-real"))

    result = VlmBackend().recognize(_image(1200, 800), languages="", preprocess=False)

    assert result.ok, result.error
    assert result.markdown is True
    assert "| 合计 | 1234.56 |" in result.text

    # 服务端真的收到了东西，而且内容正确
    assert server.captured["path"] == "/v1/chat/completions"
    assert server.captured["auth"] == "Bearer sk-real"
    payload = json.loads(server.captured["body"])
    assert payload["model"] == "gpt-4o"
    uri = payload["messages"][0]["content"][1]["image_url"]["url"]
    assert uri.startswith("data:image/jpeg;base64,")
    sent = base64.b64decode(uri.split(",", 1)[1])
    assert sent[:2] == b"\xff\xd8", "发出去的不是合法 JPEG"
    assert len(sent) < 500_000, f"1200×800 压缩后仍偏大：{len(sent)}"


def test_end_to_end_http_error_over_real_socket(qapp, fake_openai):  # noqa: ARG001
    """真实 401：错误必须被翻译成可操作的中文提示。"""
    server = fake_openai(status=401, body=json.dumps(
        {"error": {"message": "Incorrect API key provided"}}).encode())
    VlmBackend.configure(_Config(vlm_base_url=server.base_url, vlm_api_key="bad"))

    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert not result.ok
    assert "401" in result.error and "API Key" in result.error


def test_end_to_end_garbage_body_over_real_socket(qapp, fake_openai):  # noqa: ARG001
    """服务端返回 HTML（例如被网关拦截）时必须给出可读错误，而不是崩掉。"""
    server = fake_openai(body=b"<html><body>502 Bad Gateway</body></html>")
    VlmBackend.configure(_Config(vlm_base_url=server.base_url, vlm_api_key="k"))

    result = VlmBackend().recognize(_image(), languages="", preprocess=False)
    assert not result.ok
    assert "解析响应失败" in result.error


def test_end_to_end_ollama_protocol(qapp):  # noqa: ARG001
    """Ollama 原生协议走真实 socket（images 是裸 base64，不是 data URI）。"""
    import http.server
    import threading

    captured: dict = {}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            captured["path"] = self.path
            captured["body"] = json.loads(self.rfile.read(length))
            payload = json.dumps({"message": {"content": "## 本地模型结果"},
                                  "done": True}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args) -> None:  # noqa: ANN002
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        VlmBackend.configure(_Config(
            vlm_provider="ollama", vlm_api_key="", vlm_model="qwen2.5vl:7b",
            vlm_base_url=f"http://127.0.0.1:{server.server_address[1]}"))
        result = VlmBackend().recognize(_image(), languages="", preprocess=False)
        assert result.ok, result.error
        assert result.text == "## 本地模型结果"
        assert captured["path"] == "/api/chat"
        # 裸 base64：不带 data: 前缀
        assert not captured["body"]["messages"][0]["images"][0].startswith("data:")
    finally:
        server.shutdown()
        server.server_close()
