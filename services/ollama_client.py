# -*- coding: utf-8 -*-
"""本地 Ollama 客户端：health / list_models / recognize_image。

不含业务规则；不猜、不降级编造。识别不到返回空字符串由上层处理。
"""
import base64
import json
import re
import urllib.request

OLLAMA_HOST = "http://127.0.0.1:11434"
VISION_MODEL = "qwen2.5vl:7b"   # Ollama 仓库正式 tag（无连字符；qwen2.5-vl:7b 会 404）
TIMEOUT = 120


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
    m = re.search(r"\[[\s\S]*\]", raw)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except Exception:
        return []
    return data if isinstance(data, list) else []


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
    }
    req = urllib.request.Request(
        OLLAMA_HOST + "/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = json.loads(r.read().decode("utf-8"))
    return parse_model_json(body.get("response", ""))
