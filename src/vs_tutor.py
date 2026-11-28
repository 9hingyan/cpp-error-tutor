"""
VS 内置 C++ 报错助手 —— 无悬浮窗，分析结果直接写入 VS 的"C++ 助手"输出面板。

原理：连接 VS 的 DTE 自动化接口，轮询"生成"输出面板的编译器文本，
检测到新 error 时读取源码上下文，调用本地 Ollama 文本模型分析，
结果写入 VS Output Window 的"C++ 助手"面板。

用法：pythonw vs_tutor.py  （后台运行，无控制台窗口）
退出：在"C++ 助手"面板里输入 :q 并回车，或直接结束进程。
"""

import win32com.client
import pythoncom
import win32gui
import win32process
import requests
import re
import time
import os
import sys
import threading

from paths import CONFIG_PATH

DEFAULT_CONFIG = {
    "backend": "ollama",          # ollama | openai（OpenAI 兼容接口）
    "model": "qwen2.5-coder:7b",
    "ollama_url": "http://127.0.0.1:11434",
    "base_url": "",               # 例：https://api.deepseek.com
    "api_key_env": "",            # 例：DEEPSEEK_API_KEY（优先从环境变量读）
    "api_key": "",                # 本地模型留空即可，不建议写云端密钥
    "poll_interval": 3,
    "context_lines": 6,
}

# 纯文本格式 prompt（Output Window 不支持 Markdown）
PROMPT = """你是 C++ 编程家教，面向正在学习的学生。根据编译错误和相关代码，给出学习者能理解的分析。

严格按此纯文本格式输出（不要用 Markdown 标记，不要 ``` 代码块）：

【错在哪】第 X 行 <原文>：<报错信息>
原因：<用学生能懂的话解释这行为什么报错，紧扣本次错误，不要套用其他例子>

【怎么改】（只贴需要改动的行，每行前标行号）
  X  <改后的代码>  // <说明改动>
原理：<一两句话讲清为什么这样改>

【更优方案】
 1. <写法> —— <适用场景>
 2. <写法> —— <适用场景>
（最多 2 条，没有就只写"无"）

硬性要求：
- 报错行号就是编译器指出的行，错误根源就在这一行或之前，直接分析这一行。
- "怎么改"必须给出真正改动的代码，不能和原文相同；只贴改动的行，不要贴整段。
- 代码必须带行号，行号对齐原文档行号。
- 正文 200 字以内，学习者语气。
- 逐字抄写标识符，看不清就写"截图不清"。
- 循环依赖用"前向声明 + 指针/引用 + 类外实现"，不要简单调换类顺序。
- 没有错误时只输出：未检测到编译错误
"""

# 匹配编译器错误/警告行：file(line,col): error|warning Cxxxx: description
ERROR_RE = re.compile(
    r'(\S+\.\w+)\((\d+),\s*\d+\):\s*(error|warning)\s+(C\d+):\s*(.+)'
)

# MSBuild 会在每行输出前加 "1>"、"2>" 等项目前缀，路径需先剥掉
_MSBUILD_PREFIX_RE = re.compile(r'^\s*\d+>\s*')


def _clean_path(path):
    """去掉 MSBuild 输出前缀、引号和首尾空白。"""
    s = (path or "").strip()
    # 多项目生成时可能是 1>1> 这样的嵌套前缀，循环剥干净
    while True:
        stripped = _MSBUILD_PREFIX_RE.sub("", s, count=1)
        if stripped == s:
            break
        s = stripped
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        s = s[1:-1]
    return s

# VS Output Window 的 GUID 常量
VS_KIND_OUTPUT = "{234A1FC4-0216-4C58-BB09-1D37F57F55C5}"


def load_config():
    import json
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def _enum_dte_instances():
    """枚举 ROT 中所有 VS DTE 实例（可能有多个 devenv 同时运行）。"""
    instances = []
    pythoncom.CoInitialize()
    try:
        rot = pythoncom.GetRunningObjectTable()
        enum = rot.EnumRunning()
        seen = 0
        while seen < 500:
            monikers = enum.Next(20)
            if not monikers:
                break
            for mk in monikers:
                seen += 1
                try:
                    obj = rot.GetObject(mk)
                    obj = obj.QueryInterface(pythoncom.IID_IDispatch)
                    obj = win32com.client.Dispatch(obj)
                    if hasattr(obj, "Solution") and hasattr(obj, "Windows"):
                        instances.append(obj)
                except Exception:
                    continue
    except Exception:
        pass
    finally:
        pythoncom.CoUninitialize()
    return instances


def dte_hwnd(dte):
    """返回 DTE 对应主窗口句柄，失败返回 0。"""
    try:
        return int(dte.MainWindow.HWnd)
    except Exception:
        return 0


def dte_pid(dte):
    """返回 DTE 所属 devenv 进程 PID，失败返回 0。"""
    hwnd = dte_hwnd(dte)
    if not hwnd:
        return 0
    try:
        return win32process.GetWindowThreadProcessId(hwnd)[1]
    except Exception:
        return 0


def foreground_pid():
    """当前前台窗口所属进程 PID。"""
    try:
        hwnd = win32gui.GetForegroundWindow()
        return win32process.GetWindowThreadProcessId(hwnd)[1]
    except Exception:
        return 0


def connect_dte(retry=True):
    """连接当前正在使用的 VS 实例：优先前台实例，其次已加载解决方案的实例。"""
    instances = _enum_dte_instances()
    if not instances:
        for progid in ("VisualStudio.DTE", "VisualStudio.DTE.18.0"):
            try:
                return win32com.client.Dispatch(progid)
            except Exception:
                continue
        return None

    fg = foreground_pid()
    with_solution = None
    for dte in instances:
        if fg and dte_pid(dte) == fg:
            return dte
        if with_solution is None:
            try:
                if dte.Solution.FullName:
                    with_solution = dte
            except Exception:
                pass
    return with_solution or instances[-1]


def find_output_window(dte):
    """找到"输出"窗口，返回 (window, output_obj)。找不到时用命令打开。"""
    def _find():
        try:
            wins = dte.Windows
            for i in range(wins.Count):
                try:
                    w = wins.Item(i + 1)
                    if str(w.Caption) in ("输出", "Output"):
                        return w, w.Object
                except Exception:
                    continue
        except Exception:
            pass
        return None, None

    win, obj = _find()
    if obj:
        return win, obj

    # 输出窗口未打开 → 用 VS 命令打开它
    try:
        dte.ExecuteCommand("View.Output")
        time.sleep(1)
        win, obj = _find()
        if obj:
            return win, obj
    except Exception:
        pass
    return None, None


def get_or_create_pane(ow_obj, name="C++ 助手"):
    """获取或创建指定名称的 Output pane，返回 pane 对象。"""
    try:
        for p in ow_obj.OutputWindowPanes:
            if str(p.Name) == name:
                return p
        return ow_obj.OutputWindowPanes.Add(name)
    except Exception:
        return None


def find_build_pane(ow_obj):
    """找到"生成"/"Build" pane。"""
    try:
        for p in ow_obj.OutputWindowPanes:
            n = str(p.Name)
            if n in ("生成", "Build", "生成顺序", "Build Order"):
                return p
        # 兜底：取包含"生成"或"Build"的
        for p in ow_obj.OutputWindowPanes:
            n = str(p.Name)
            if "生成" in n or "Build" in n:
                return p
    except Exception:
        pass
    return None


def read_pane_text(pane):
    """读取 pane 的全部文本。"""
    try:
        doc = pane.TextDocument
        sel = doc.Selection
        sel.SelectAll()
        txt = sel.Text
        return txt or ""
    except Exception:
        return ""


def extract_errors(build_text):
    """从编译输出文本提取 error/warning 行，返回 [(filepath, line, code, desc, severity), ...]。"""
    errors = []
    for m in ERROR_RE.finditer(build_text):
        filepath = _clean_path(m.group(1))
        if not filepath:
            continue
        line = int(m.group(2))
        severity = m.group(3)  # "error" 或 "warning"
        code = m.group(4)
        desc = m.group(5).strip()
        errors.append((filepath, line, code, desc, severity))
    return errors


def read_source_context(filepath, target_line, context=6):
    """读取源文件报错行附近的代码，带行号返回。"""
    # filepath 可能是相对路径或带 VS 宏的路径，尝试多种
    candidates = [filepath]
    if not os.path.isabs(filepath):
        # 尝试基于解决方案目录解析
        try:
            dte = win32com.client.Dispatch("VisualStudio.DTE")
            sln_dir = os.path.dirname(dte.Solution.FullName)
            candidates.append(os.path.join(sln_dir, filepath))
            for proj in dte.Solution.Projects:
                try:
                    pj_dir = os.path.dirname(proj.FullName)
                    candidates.append(os.path.join(pj_dir, filepath))
                except Exception:
                    continue
        except Exception:
            pass

    real = None
    for c in candidates:
        if os.path.isfile(c):
            real = c
            break
    if not real:
        return None, []

    # 尝试多种编码
    lines = None
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
        try:
            with open(real, "r", encoding=enc) as f:
                lines = f.readlines()
            break
        except Exception:
            continue
    if lines is None:
        return None, []

    start = max(0, target_line - 1 - context)
    end = min(len(lines), target_line + context)
    snippet = []
    for i in range(start, end):
        ln = i + 1
        code = lines[i].rstrip("\n\r")
        marker = " <-- 报错行" if ln == target_line else ""
        snippet.append("  %d  %s%s" % (ln, code, marker))
    return real, snippet


# ===== 智能上下文：报错文件全文 + 本地 include 头文件 + 报错符号的定义文件 =====
# 返回值保持与原 read_source_context 相同的 (real, [text]) 结构，analyze() 无需改动。
_CPP_EXTS = (".h", ".hpp", ".hh", ".hxx", ".c", ".cc", ".cpp", ".cxx", ".inl")
_SKIP_DIRS = {".git", ".vs", "Debug", "Release", "x64", "x86", "ipch",
              "packages", "node_modules", "__pycache__", "build", "out"}
_INCLUDE_RE = re.compile(r'^\s*#\s*include\s*"([^"]+)"', re.M)
_QUOTED_SYM_RE = re.compile(r"'([A-Za-z_]\w*)'")
_DEF_RE = re.compile(
    r'\b(?:class|struct|enum|union|typedef|using)\s+([A-Za-z_]\w*)\b'
    r'|^\s*#\s*define\s+([A-Za-z_]\w*)\b', re.M)
_CPP_WORDS = set("""
class struct enum union typedef using namespace public private protected
virtual static const constexpr inline template typename operator return
if else for while do switch case default break continue new delete this
true false nullptr NULL void int char short long float double bool signed
unsigned auto register extern mutable friend explicit decltype noexcept
const_cast dynamic_cast reinterpret_cast static_cast sizeof try catch throw
include define ifdef ifndef endif pragma
std string wstring vector map set list deque queue stack pair make_pair
cout cin cerr endl size_t printf scanf main getline
""".split())


def _read_text(path):
    """按常见编码读取文本文件，失败返回 None。"""
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except Exception:
            continue
    return None


def _numbered(lines, start=1, mark=None):
    """给代码行加行号，mark 指定的行标注为报错行。"""
    out = []
    for i, line in enumerate(lines):
        ln = i + start
        out.append("  %d  %s%s" % (ln, line, " <-- 报错行" if ln == mark else ""))
    return out


def _resolve_path(filepath):
    """把编译器给出的相对路径解析成真实绝对路径。"""
    filepath = _clean_path(filepath)
    if os.path.isfile(filepath):
        return os.path.abspath(filepath)
    candidates = [filepath]
    if not os.path.isabs(filepath):
        # 相对路径先在常见位置找，避免无 VS 实例时白跑 COM
        base = os.getcwd()
        candidates.append(os.path.join(base, filepath))
        try:
            dte = win32com.client.Dispatch("VisualStudio.DTE")
            sln_dir = os.path.dirname(dte.Solution.FullName)
            candidates.append(os.path.join(sln_dir, filepath))
            for proj in dte.Solution.Projects:
                try:
                    candidates.append(os.path.join(os.path.dirname(proj.FullName), filepath))
                except Exception:
                    pass
        except Exception:
            pass
    for c in candidates:
        if os.path.isfile(c):
            return os.path.abspath(c)
    return None


def _project_files(seed_path, limit=400):
    """从报错文件向上找 .sln 所在的项目根，递归收集 C/C++ 源文件。"""
    root = os.path.dirname(seed_path)
    cur = root
    for _ in range(6):
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        try:
            if any(f.lower().endswith(".sln") for f in os.listdir(cur)):
                root = cur
                break
        except Exception:
            pass
        cur = parent

    files, seen = [], set()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if fn.lower().endswith(_CPP_EXTS):
                p = os.path.join(dirpath, fn)
                key = os.path.normcase(p)
                if key not in seen:
                    seen.add(key)
                    files.append(p)
            if len(files) >= limit:
                return files
    return files


def build_smart_context(filepath, target_line, errors=None, cfg=None):
    """智能收集与本次报错相关的项目代码，供模型理解跨文件问题。

    三级收集：
      1. 报错文件全文（超长时保留报错行附近）
      2. 它 #include 的本地头文件
      3. 报错描述/报错行里提到的符号，在项目中的定义位置
    总字符数受 max_context_chars 限制，防止 token 爆炸。
    """
    cfg = cfg or {}
    if not cfg.get("smart_context", True):
        return read_source_context(filepath, target_line, cfg.get("context_lines", 6))

    real = _resolve_path(filepath)
    if not real:
        return None, []
    text = _read_text(real)
    if text is None:
        return None, []

    max_chars = int(cfg.get("max_context_chars", 12000) or 12000)
    lines = text.splitlines()

    # 1) 报错文件
    if len(lines) <= 300:
        body = "\n".join(_numbered(lines, 1, target_line))
        note = "全文 %d 行" % len(lines)
    else:
        s, e = max(0, target_line - 130), min(len(lines), target_line + 130)
        body = "\n".join(_numbered(lines[s:e], s + 1, target_line))
        note = "共 %d 行，此处保留报错行附近" % len(lines)
    parts = ["【报错文件 %s（%s）】\n%s" % (os.path.basename(real), note, body)]

    files = _project_files(real)
    used = {os.path.normcase(real)}

    # 2) 本地 #include 头文件（跳过 <系统头>）
    includes = []
    for inc in _INCLUDE_RE.findall(text):
        cands = [os.path.join(os.path.dirname(real), inc)]
        cands += [f for f in files
                  if os.path.basename(f).lower() == os.path.basename(inc).lower()]
        for c in cands:
            if os.path.isfile(c) and os.path.normcase(c) not in used:
                used.add(os.path.normcase(c))
                includes.append((c, inc))
                break
        if len(includes) >= 6:
            break

    # 3) 符号 → 定义文件
    syms = []
    for fp, ln, code, desc, sev in (errors or []):
        for sym in _QUOTED_SYM_RE.findall(desc):
            if sym not in _CPP_WORDS and sym not in syms:
                syms.append(sym)
    s0, e0 = max(0, target_line - 3), min(len(lines), target_line + 2)
    for ident in re.findall(r'\b[A-Za-z_]\w*\b', "\n".join(lines[s0:e0])):
        if ident not in _CPP_WORDS and ident not in syms:
            syms.append(ident)

    defs = []
    for sym in syms[:12]:
        for f in files:
            if os.path.normcase(f) in used:
                continue
            ft = _read_text(f)
            if not ft:
                continue
            m = next((dm for dm in _DEF_RE.finditer(ft)
                      if (dm.group(1) or dm.group(2)) == sym), None)
            if m:
                fl = ft.splitlines()
                no = ft[:m.start()].count("\n") + 1
                a, b = max(0, no - 3), min(len(fl), no + 8)
                defs.append((f, sym, "\n".join(_numbered(fl[a:b], a + 1))))
                used.add(os.path.normcase(f))
                break
        if len(defs) >= 5:
            break

    for path, inc in includes:
        t = _read_text(path)
        if not t:
            continue
        fl = t.splitlines()
        show = fl[:60] if len(fl) <= 60 else fl[:45] + ["  ...（省略 %d 行）" % (len(fl) - 45)]
        parts.append("【头文件 %s（#include \"%s\"）】\n%s" % (
            os.path.basename(path), inc, "\n".join(_numbered(show))))
    for path, sym, snippet in defs:
        parts.append("【符号定义 %s - %s】\n%s" % (os.path.basename(path), sym, snippet))

    result = "\n\n".join(parts)
    while len(result) > max_chars and len(parts) > 1:
        parts.pop()
        result = "\n\n".join(parts)
    if len(result) > max_chars:
        result = result[:max_chars] + "\n（上下文已截断）"
    return real, [result]


def _build_messages(errors, source_info, is_thinking, backend):
    """把编译错误 + 源码上下文转成 messages。"""
    err_lines = []
    for fp, ln, code, desc, sev in errors:
        err_lines.append("%s(%d): %s %s: %s" % (os.path.basename(fp), ln, sev, code, desc))
    err_text = "\n".join(err_lines)

    real, snippet = source_info
    if snippet:
        src_label = os.path.basename(real) if real else "源码"
        user_msg = "【编译错误】\n%s\n\n【相关代码 - %s】\n%s" % (
            err_text, src_label, "\n".join(snippet))
    else:
        user_msg = "【编译错误】\n%s\n\n（未能读取源码文件，请基于错误信息分析）" % err_text

    # /no_think 是 Ollama 专有指令，OpenAI 兼容接口不要带
    if is_thinking and backend == "ollama":
        user_msg = "/no_think\n" + user_msg
    return [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": user_msg},
    ]


def _extract_text(msg):
    """兼容 Ollama 与 OpenAI 兼容接口的正文/思考字段。"""
    text = (msg.get("content") or "").strip()
    thinking = (msg.get("thinking") or msg.get("reasoning_content") or "").strip()
    if not text and thinking:
        idx = len(thinking)
        for marker in ("【错在哪】", "【怎么改】", "【更优方案】", "## 错在哪"):
            p = thinking.find(marker)
            if 0 <= p < idx:
                idx = p
        text = thinking[idx:] if idx < len(thinking) else thinking
    return text


def analyze(errors, source_info, cfg):
    """按配置调用模型分析。支持 ollama / openai 兼容后端。"""
    backend = cfg.get("backend", "ollama").lower()
    model = cfg["model"]
    is_thinking = any(k in model.lower() for k in (
        "qwen3", "glm4", "deepseek-r1", "deepseek-reasoner", "deepseek-v4-pro",
        "qwq", "kimi-thinking", "hy4"))
    messages = _build_messages(errors, source_info, is_thinking, backend)

    try:
        if backend in ("openai", "compatible", "openai-compatible"):
            base = (cfg.get("base_url") or "").rstrip("/")
            if not base:
                return "分析失败：backend=openai 时需要配置 base_url"
            url = base if base.endswith("/chat/completions") else base + "/chat/completions"
            key = os.environ.get(cfg.get("api_key_env") or "", "") or cfg.get("api_key", "")
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = "Bearer " + key
            payload = {
                "model": model,
                "messages": messages,
                "temperature": 0.2,
                "max_tokens": 4096 if is_thinking else 2048,
                "stream": False,
            }
            # 各家的专有参数（如 DeepSeek 关思考），原样合并进请求体
            extra = cfg.get("extra_body")
            if isinstance(extra, dict):
                payload.update(extra)
            resp = requests.post(url, json=payload, headers=headers, timeout=120)
            resp.raise_for_status()
            choices = resp.json().get("choices") or []
            msg = choices[0].get("message", {}) if choices else {}
            return _extract_text(msg) or "模型未返回内容，请检查 base_url / 模型名 / API Key。"

        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": 0.2,
                "num_ctx": 12288 if is_thinking else 8192,
                "num_predict": 4096 if is_thinking else 2048,
            },
        }
        if is_thinking:
            payload["think"] = False
        resp = requests.post(cfg["ollama_url"].rstrip("/") + "/api/chat",
                             json=payload, timeout=120)
        resp.raise_for_status()
        msg = resp.json().get("message", {})
        return _extract_text(msg) or "模型未返回内容，请检查 Ollama 是否正常运行。"
    except Exception as e:
        return "分析失败：%s" % str(e)[:200]


def write_pane(pane, text):
    """向 pane 写入文本（带时间戳）。"""
    if not pane:
        return
    try:
        ts = time.strftime("%H:%M:%S")
        pane.OutputString("\n[%s] %s\n" % (ts, "=" * 50))
        pane.OutputString(text + "\n")
        pane.Activate()
    except Exception:
        pass


def show_output_window(dte, pane_name="C++ 助手"):
    """自动显示 VS 输出窗口并切换到指定 pane。"""
    try:
        win, ow_obj = find_output_window(dte)
        if win:
            win.Visible = True
            win.Activate()
        if ow_obj:
            for p in ow_obj.OutputWindowPanes:
                if str(p.Name) == pane_name:
                    p.Activate()
                    break
    except Exception:
        pass


def main():
    cfg = load_config()
    print("VS C++ 报错助手启动，模型：%s，轮询间隔：%ds" % (cfg["model"], cfg["poll_interval"]))
    print("等待 Visual Studio 启动...")

    last_signature = ""
    last_build_len = 0
    busy = False
    wait_count = 0

    while True:
        try:
            pythoncom.CoInitialize()
            dte = connect_dte()
            if not dte:
                wait_count += 1
                if wait_count % 10 == 1:
                    print("仍在等待 VS 启动...")
                time.sleep(5)
                continue

            wait_count = 0
            out_win, ow_obj = find_output_window(dte)
            if not ow_obj:
                time.sleep(3)
                continue

            helper_pane = get_or_create_pane(ow_obj, "C++ 助手")
            build_pane = find_build_pane(ow_obj)
            if not build_pane:
                time.sleep(3)
                continue

            # 首次连接时打个招呼
            if last_signature == "" and last_build_len == 0:
                write_pane(helper_pane, "C++ 报错助手已就绪。编译报错时，分析结果会自动显示在这里。")
                show_output_window(dte)

            # 轮询检测新编译输出
            build_text = read_pane_text(build_pane)
            if len(build_text) == last_build_len:
                time.sleep(cfg["poll_interval"])
                continue

            last_build_len = len(build_text)
            errors = extract_errors(build_text)
            if not errors:
                time.sleep(cfg["poll_interval"])
                continue

            # 计算错误签名（文件名+行号+错误码）
            sig = "|".join(sorted("%s:%d:%s" % (os.path.basename(f), l, c) for f, l, c, d, s in errors))
            if sig == last_signature or busy:
                time.sleep(cfg["poll_interval"])
                continue

            last_signature = sig
            busy = True
            write_pane(helper_pane, "检测到 %d 条编译错误/警告，正在分析..." % len(errors))

            # 读第一条（主要）错误的源码上下文
            fp, ln, code, desc, sev = errors[0]
            real, snippet = read_source_context(fp, ln, cfg["context_lines"])
            source_info = (real, snippet)

            def work():
                nonlocal busy
                try:
                    result = analyze(errors, source_info, cfg)
                    pythoncom.CoInitialize()
                    write_pane(helper_pane, result)
                    show_output_window(dte)
                except Exception as e:
                    write_pane(helper_pane, "分析异常：%s" % str(e)[:200])
                finally:
                    busy = False

            t = threading.Thread(target=work, daemon=True)
            t.start()

            time.sleep(cfg["poll_interval"])

        except KeyboardInterrupt:
            print("退出")
            break
        except Exception as e:
            print("主循环异常：%s" % str(e)[:200])
            time.sleep(5)
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


if __name__ == "__main__":
    main()
