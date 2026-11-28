"""
截屏纠错分析：截取 Visual Studio 窗口，交给当前配置的在线视觉模型分析报错。

供悬浮窗的"开始分析"按钮调用。纯函数 analyze_screen() 返回结果文本。
"""

import os
import io
import base64
import time

import requests

try:
    import win32gui
    import win32process
    import win32api
    import win32con
except Exception:
    win32gui = None

try:
    import mss
    from PIL import Image, ImageDraw
except Exception:
    mss = None


from paths import CONFIG_PATH
FLOAT_TITLE = "C++ 助手 - 解析结果"

VISION_PROMPT = """你是 C++ 编程家教，面向正在学习的学生。仔细看这张 Visual Studio 截图，找出屏幕上的编译错误或 IntelliSense 红色波浪线报错。

严格按纯文本格式输出（不要 Markdown，不要 ```）：

【错在哪】第 X 行 <原文>：<报错信息>
原因：<用学生能懂的话解释为什么错，紧扣截图里的实际代码，不要套用例子>

【怎么改】（只贴需要改动的行，每行前标行号）
  X  <改后的代码>  // <说明>
原理：<一两句话讲清为什么这样改>

【更优方案】
 1. <写法> —— <适用场景>
 2. <写法> —— <适用场景>
（最多 2 条，没有就写"无"）

硬性要求：
- 逐字抄写代码，重点是红色波浪线或错误列表指出的那一行。
- 代码必须带行号，对齐截图里的真实行号。
- "怎么改"必须给出真正改动，不能和原文相同。
- 正文 200 字以内，学习者语气。
- 如果截图里没有报错，只输出：未检测到报错
"""


def _load_cfg():
    import json
    cfg = {
        "vision_model_online": "deepseek-v4-flash-vision-exp",
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "extra_body": {"thinking": {"type": "disabled"}},
    }
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def _screen_rect():
    try:
        return win32api.GetMonitorInfo(win32api.MonitorFromPoint((0, 0)))["Monitor"]
    except Exception:
        return (0, 0, 1920, 1080)


def find_vs_window():
    """找到 Visual Studio 主窗口句柄。"""
    if not win32gui:
        return None
    found = []

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd)
        cls = win32gui.GetClassName(hwnd)
        if not title or cls in ("#32770", "Windows.UI.Core.CoreWindow"):
            return
        if "visual studio" in title.lower() or "devenv" in title.lower():
            l, t, r, b = win32gui.GetWindowRect(hwnd)
            if r - l > 300 and b - t > 200:
                found.append(((r - l) * (b - t), hwnd))

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        return None
    if not found:
        return None
    found.sort(reverse=True)
    return found[0][1]


def bring_vs_front(hwnd):
    """把 VS 窗口提到前台。"""
    if not hwnd or not win32gui:
        return
    try:
        win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


def capture_vs(hwnd=None):
    """截取 VS 窗口区域，返回 PIL Image。"""
    if mss is None:
        return None
    vx, vy, vw, vh = _screen_rect()
    if hwnd and win32gui and win32gui.IsWindow(hwnd):
        l, t, r, b = win32gui.GetWindowRect(hwnd)
    else:
        l, t, r, b = vx, vy, vx + vw, vy + vh
    l, t = max(l, vx), max(t, vy)
    r, b = min(r, vx + vw), min(b, vy + vh)
    if r - l < 100 or b - t < 100:
        l, t, r, b = vx, vy, vx + vw, vy + vh
    with mss.mss() as sct:
        raw = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    # 遮掉悬浮窗自身，避免干扰识别
    try:
        self_hwnd = win32gui.FindWindow(None, FLOAT_TITLE)
        if self_hwnd and win32gui.IsWindowVisible(self_hwnd):
            sl, st, sr, sb = win32gui.GetWindowRect(self_hwnd)
            x0, y0 = max(0, sl - l), max(0, st - t)
            x1, y1 = min(img.width, sr - l), min(img.height, sb - t)
            if x1 > x0 and y1 > y0:
                ImageDraw.Draw(img).rectangle([x0, y0, x1, y1], fill=(30, 30, 30))
    except Exception:
        pass
    if img.width > 1600 or img.height > 1000:
        img.thumbnail((1600, 1000), Image.LANCZOS)
    return img


def _img_to_b64(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _get_api_key(cfg):
    """按优先级读取当前模型的 Key：进程环境变量 → 配置 → 用户环境变量。"""
    env_name = cfg.get("api_key_env", "")
    key = os.environ.get(env_name, "") if env_name else ""
    if not key:
        key = cfg.get("api_key", "")
    if not key and env_name:
        # pythonw 进程可能没继承到新设的用户环境变量，直接读注册表
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                key = winreg.QueryValueEx(k, env_name)[0] or ""
        except Exception:
            key = ""
    return key


def analyze_with_vision(img, cfg=None):
    """调用在线 DeepSeek 视觉模型分析截图（纯在线，不依赖本地模型）。"""
    cfg = cfg or _load_cfg()
    env_name = cfg.get("api_key_env", "") or "DEEPSEEK_API_KEY"
    key = _get_api_key(cfg)
    if not key:
        return ("未找到 %s 的 API Key。请在浮窗顶部模型下拉里切换模型并填写自己的 Key。"
                % env_name)

    model = cfg.get("vision_model_online", "deepseek-v4-flash-vision-exp")
    base = cfg.get("base_url", "https://api.deepseek.com").rstrip("/")
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": VISION_PROMPT},
                {"type": "image_url",
                 "image_url": {"url": "data:image/png;base64," + _img_to_b64(img)}},
            ],
        }],
        "stream": False,
    }
    # 各模型专有参数（如 DeepSeek 关思考）由配置决定，不要写死
    extra = cfg.get("extra_body")
    if isinstance(extra, dict):
        payload.update(extra)
    try:
        resp = requests.post(base + "/chat/completions", json=payload,
                             headers={"Authorization": "Bearer " + key}, timeout=120)
        resp.raise_for_status()
        msg = resp.json()["choices"][0]["message"]
        text = (msg.get("content") or "").strip()
        if text:
            return text
        thinking = (msg.get("reasoning_content") or "").strip()
        for marker in ("【错在哪】", "【怎么改】", "【更优方案】"):
            p = thinking.find(marker)
            if p >= 0:
                return thinking[p:]
        return "模型未返回内容，请稍后重试。"
    except Exception as e:
        return "在线分析失败：%s（请检查网络或 API Key 余额）" % str(e)[:160]


def analyze_screen():
    """完整流程：找 VS → 提前台 → 截图 → 视觉分析。返回结果文本。"""
    hwnd = find_vs_window()
    if not hwnd:
        return "未找到 Visual Studio 窗口，请先打开 VS。"
    bring_vs_front(hwnd)
    time.sleep(0.8)
    img = capture_vs(hwnd)
    if img is None:
        return "截屏失败：缺少 mss 或 Pillow 库。"
    return analyze_with_vision(img)
