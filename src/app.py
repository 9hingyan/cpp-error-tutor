"""
C++ 报错助手 —— 单进程应用入口（打包成 exe 后双击即运行）。

一个进程里同时做两件事：
  1. 后台线程：连接 VS DTE，轮询编译输出，自动分析 error/warning
  2. 主线程：悬浮窗显示结果（可拖动、强制置顶、截屏分析按钮、托盘）

退出：托盘图标右键 → 退出，后台线程随进程结束。
"""
import os
import sys
import time
import threading

# 打包后资源/依赖路径
if getattr(sys, "frozen", False):
    _bundle = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    sys.path.insert(0, _bundle)
else:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import tkinter as tk
import vs_tutor as v
import vs_service
import vs_float

import paths
from paths import FLOAT_LOG as LOG_PATH

def flog(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass

import time


def _read_key(env_name, cfg):
    """按优先级读取 Key：进程环境变量 → 配置 → 用户级环境变量。"""
    key = os.environ.get(env_name, "") or (cfg or {}).get("api_key", "")
    if key:
        return key
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return winreg.QueryValueEx(k, env_name)[0] or ""
    except Exception:
        return ""


def _save_key(env_name, key, cfg):
    """把 Key 写入当前进程、用户环境变量和本地配置。"""
    os.environ[env_name] = key
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, env_name, 0, winreg.REG_SZ, key)
    except Exception as e:
        flog("写用户环境变量失败: %s" % str(e)[:120])
    cfg["api_key"] = key
    paths.save_config(cfg)


def ensure_api_key(root, cfg):
    """首次运行引导：当前模型缺 Key 时，弹窗让用户填写自己的 Key。

    分发给别人时本机没有 Key，这一步保证对方开箱即用；
    自己本机已有 Key，检测通过后直接返回，不会有任何打扰。
    """
    env_name = cfg.get("api_key_env") or "DEEPSEEK_API_KEY"
    if _read_key(env_name, cfg):
        return True
    name = next((n for n, p in paths.MODEL_PRESETS.items()
                 if p.get("api_key_env") == env_name), env_name)
    preset = paths.MODEL_PRESETS.get(name, {})
    flog("首次运行缺少 %s，弹出 Key 配置窗口" % env_name)
    got = vs_float.ask_api_key(root, name, env_name, preset.get("key_url", ""))
    if not got:
        flog("用户未填写 Key，稍后可在模型下拉里切换并配置")
        return False
    _save_key(env_name, got, cfg)
    flog("已配置 %s 的 Key" % name)
    return True


def main():
    flog("=" * 40)
    flog("C++ 助手 App 启动")
    paths.ensure_config()   # 首次运行生成默认 DeepSeek 配置到 exe 同目录
    flog("配置就绪: %s" % paths.CONFIG_PATH)
    cfg = v.load_config()
    svc = vs_service.Service(cfg)
    flog("Service 已建")

    # 后台监视线程（内部自带 CoInitialize / CoUninitialize）
    mon = threading.Thread(target=svc._monitor, daemon=True)
    mon.start()
    flog("监视线程已启动")

    # 主线程跑悬浮窗；托盘退出时通知服务停止
    flog("创建 Tk...")
    root = tk.Tk()
    root.update_idletasks()
    flog("Tk 已建，检查 API Key...")
    ensure_api_key(root, cfg)
    flog("创建 FloatApp...")

    def handle_model_change(name):
        """切换模型：更新内存 cfg（后台线程共享同一对象）+ 落盘 + 校验 key。"""
        preset = paths.MODEL_PRESETS.get(name)
        if not preset:
            return False, "未知模型"
        env_name = preset["api_key_env"]
        if not _read_key(env_name, cfg):
            # 缺 key：提示并打开申请页，让用户在弹窗里粘贴
            flog("切换 %s 缺少 key（%s）" % (name, env_name))
            got = vs_float.ask_api_key(root, name, env_name, preset.get("key_url", ""))
            if not got:
                return False, "未输入 Key，已取消切换"
            _save_key(env_name, got, cfg)

        # 原地更新 cfg（保留 poll_interval 等无关项）
        for field in ("model", "base_url", "api_key_env", "vision_model_online"):
            if field in preset:
                cfg[field] = preset[field]
        cfg["backend"] = "openai"
        cfg["extra_body"] = preset.get("extra_body", {})
        paths.save_config(cfg)
        flog("已切换模型: %s (%s)" % (name, cfg["model"]))
        return True, "已切换到 %s" % name

    app = vs_float.FloatApp(root, cfg=cfg, on_model_change=handle_model_change)
    flog("FloatApp 已建")

    if vs_float.pystray:
        def toggle():
            root.after(0, app.show if root.state() == "withdrawn" else app.hide)

        def open_config():
            try:
                os.startfile(paths.BASE)  # 打开数据目录（配置/日志都在这）
            except Exception:
                pass

        def quit_app():
            svc.stop_evt.set()          # 停后台监视
            app.save_state()
            root.after(0, root.destroy) # 关窗口 → 结束进程

        menu = vs_float.pystray.Menu(
            vs_float.pystray.MenuItem("显示 / 隐藏", toggle),
            vs_float.pystray.MenuItem("打开配置/日志文件夹", open_config),
            vs_float.pystray.MenuItem("退出", quit_app),
        )
        app.icon["obj"] = vs_float.pystray.Icon(
            "cpp_tutor_app", vs_float.make_tray_image(), "C++ 助手", menu)
        threading.Thread(target=app.icon["obj"].run, daemon=True).start()

    try:
        root.mainloop()
    finally:
        svc.stop_evt.set()
        app.save_state()
        if app.icon["obj"]:
            try:
                app.icon["obj"].stop()
            except Exception:
                pass
        flog("C++ 助手 App 退出")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        flog("App 崩溃: %s" % str(e)[:300])
        raise
