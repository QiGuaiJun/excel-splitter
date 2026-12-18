# -*- coding: utf-8 -*-
"""本地 Ollama 客户端：health / list_models / recognize_image。

不含业务规则；不猜、不降级编造。识别不到返回空字符串由上层处理。
"""
import base64
import json
import re
import urllib.request

OLLAMA_HOST = "http://127.0.0.1:11434"
VISION_MODEL = "qwen3-vl:2b"   # Ollama 仓库正式 tag；本机纯 CPU 推理，选 2b 兼顾速度与内存
TIMEOUT = 300                  # 纯 CPU 跑视觉模型：本机实测单张约 112s，留足余量


def health():
    try:
        with urllib.request.urlopen(OLLAMA_HOST + "/api/tags", timeout=5) as r:
            return (r.status == 200, "")
    except Exception as e:
        return (False, str(e)[:200])


def list_models():
    ok, err = health()
    if not ok:
        return []
    with urllib.request.urlopen(OLLAMA_HOST + "/api/tags", timeout=5) as r:
        data = json.loads(r.read().decode("utf-8"))
    return [m.get("name", "") for m in data.get("models", [])]


def build_prompt():
    return (
        "你是人员信息录入助手。请从图片中提取所有人员信息，只输出 JSON 数组，"
        "不要任何解释文字。每个对象字段固定：姓名、手机号、部门、市场、岗位、"
        "在职状态、入职时间、离职时间。识别不到的字段为空字符串，严禁编造。"
        '示例：[{"姓名":"张三","手机号":"13800138000","部门":"","市场":"","岗位":"",'
        '"在职状态":"","入职时间":"","离职时间":""}]'
    )


def parse_model_json(raw):
    if not raw:
        return []
    raw = raw.strip()
    # 模型偶尔套 markdown 代码块围栏，先剥掉
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    # 依次尝试：整段、数组片段、对象片段。Qwen3-VL 在 format:json 下
    # 常返回单个对象 {...} 而非数组，旧逻辑只认数组会解析成空。
    candidates = [raw]
    m = re.search(r"\[[\s\S]*\]", raw)
    if m:
        candidates.append(m.group(0))
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        candidates.append(m.group(0))
    for c in candidates:
        try:
            data = json.loads(c)
        except Exception:
            continue
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return [data]
    return []


def recognize_image(path, prompt=None):
    ok, err = health()
    if not ok:
        raise RuntimeError("Ollama 未启动：" + err)
    models = list_models()
    if not any(VISION_MODEL in x for x in models):
        raise RuntimeError("缺少视觉模型 " + VISION_MODEL + "，请先拉取")
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    payload = {
        "model": VISION_MODEL,
        "prompt": prompt or build_prompt(),
        "images": [b64],
        "stream": False,
        "format": "json",      # 强制合法 JSON，减少模型自作主张改字段/夹解释文字
        # Qwen3 系列默认开 thinking，会把 num_predict token 全花在思考上，
        # 导致 response 为空。关掉思考并给足输出预算（thinking 仍会占约 1600 token）。
        "think": False,
        "options": {"temperature": 0, "num_predict": 3072},
    }
    req = urllib.request.Request(
        OLLAMA_HOST + "/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = json.loads(r.read().decode("utf-8"))
    return parse_model_json(body.get("response", ""))
