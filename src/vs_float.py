"""
C++ 助手 —— 独立悬浮显示窗（配合 vs_service.py 使用）。

后台服务把分析结果写到 result.json，本窗口轮询该文件：
有新结果就显示、置顶提醒。窗口可拖动、可切换置顶、可隐藏到托盘。

用法：pythonw vs_float.py   （或双击 start_float.bat）
退出：托盘图标右键 → 退出
"""

import os
import sys
import json
import time
import datetime
import threading
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# pythonw 下无控制台，把崩溃原因写进日志便于排查
from paths import FLOAT_LOG as LOG_PATH, RESULT_PATH, STATE_PATH
def flog(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass

try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import tkinter as tk
from tkinter import scrolledtext

try:
    from PIL import Image, ImageDraw
    import pystray
except Exception:
    pystray = None


def load_result():
    try:
        with open(RESULT_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def screen_rect():
    try:
        import win32api
        return win32api.GetMonitorInfo(win32api.MonitorFromPoint((0, 0)))["Monitor"]
    except Exception:
        return (0, 0, 1920, 1080)


def make_tray_image():
    im = Image.new("RGB", (64, 64), "#1d4ed8")
    d = ImageDraw.Draw(im)
    d.ellipse((8, 8, 56, 56), fill="white")
    d.text((21, 22), "C+", fill="#1d4ed8")
    return im


def ask_api_key(parent, model_name, env_name, key_url):
    """弹出输入框让用户粘贴该模型的 API Key。返回 key 或空串。"""
    result = {"key": ""}
    win = tk.Toplevel(parent)
    win.title("需要 API Key")
    win.geometry("440x210")
    win.resizable(False, False)
    win.attributes("-topmost", True)
    win.configure(bg="#ffffff")
    tk.Label(win, text="使用 %s 需要它自己的 API Key" % model_name,
             fg="#1e293b", font=("Microsoft YaHei UI", 11, "bold"), bg="#ffffff").pack(anchor="w", padx=18, pady=(16, 4))
    tk.Label(win, text="Key 只保存在你本机；没有可点官网注册，或在下拉里切换免费模型。",
             fg="#64748b", font=("Microsoft YaHei UI", 9), bg="#ffffff").pack(anchor="w", padx=18)
    entry = tk.Entry(win, width=52, font=("Consolas", 10), relief="groove")
    entry.pack(padx=18, pady=10)
    entry.focus_set()

    def open_site():
        try:
            import webbrowser
            webbrowser.open(key_url)
        except Exception:
            pass

    def confirm():
        result["key"] = entry.get().strip()
        win.destroy()

    bar = tk.Frame(win, bg="#ffffff")
    bar.pack(fill="x", padx=18)
    if key_url:
        tk.Button(bar, text="打开官网获取 Key", command=open_site, relief="groove",
                  bg="#ffffff", fg="#2563eb", font=("Microsoft YaHei UI", 9), padx=8).pack(side="left")
    tk.Button(bar, text="确定", command=confirm, relief="groove", bg="#2563eb", fg="#ffffff",
              font=("Microsoft YaHei UI", 9, "bold"), padx=14).pack(side="right")
    entry.bind("<Return>", lambda e: confirm())
    # 居中并等待关闭
    try:
        win.transient(parent)
        parent.wait_window(win)
    except Exception:
        pass
    return result["key"]


class FloatApp:
    def __init__(self, root, cfg=None, on_model_change=None):
        self.root = root
        self.cfg = cfg
        self.on_model_change = on_model_change
        self.last_id = ""
        # 窗口显示优先级最高：启动即强制置顶，不被 VS / 浏览器遮挡
        self.pinned = True

        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                st = json.load(f)
            geo = st.get("geometry")
        except Exception:
            geo = None

        vx, vy, vw, vh = screen_rect()
        width, height = 560, 520
        if geo and len(geo) == 4:
            try:
                x, y, w, h = geo
                # 只接受合理坐标，避免显示器变化后飞出屏幕
                if -100 < x < vw and -100 < y < vh and 200 <= w <= 3000 and 200 <= h <= 3000:
                    width, height = w, h
                    root.geometry("%dx%d+%d+%d" % (w, h, x, y))
                else:
                    raise ValueError
            except Exception:
                root.geometry("%dx%d+%d+%d" % (width, height, vx + vw - width - 24, vy + vh - height - 84))
        else:
            root.geometry("%dx%d+%d+%d" % (width, height, vx + vw - width - 24, vy + vh - height - 84))

        root.title("C++ 助手 - 解析结果")
        root.attributes("-topmost", self.pinned)
        root.attributes("-alpha", 0.97)
        root.configure(bg="#f5f7fa")
        root.protocol("WM_DELETE_WINDOW", self.hide)

        top = tk.Frame(root, bg="#ffffff", height=44)
        top.pack(fill="x", side="top")
        self.dot = tk.Label(top, text="●", fg="#16a34a", font=("Segoe UI", 11), bg="#ffffff")
        self.dot.pack(side="left", padx=(12, 4))
        self.status = tk.Label(top, text="等待编译报错…", fg="#334155",
                               font=("Microsoft YaHei UI", 10), bg="#ffffff")
        self.status.pack(side="left")
        tk.Button(top, text="置顶", command=self.toggle_pin, relief="flat", bg="#ffffff",
                  fg="#2563eb", font=("Microsoft YaHei UI", 9), padx=6).pack(side="right", padx=2)
        tk.Button(top, text="隐藏", command=self.hide, relief="flat", bg="#ffffff",
                  fg="#2563eb", font=("Microsoft YaHei UI", 9), padx=6).pack(side="right", padx=2)

        # 模型切换下拉（红框位置）
        try:
            from tkinter import ttk
            self.model_names = list(self._presets().keys())
            self.model_var = tk.StringVar(value=self._current_model_name())
            self.model_combo = ttk.Combobox(
                top, textvariable=self.model_var, values=self.model_names,
                state="readonly", width=16, font=("Microsoft YaHei UI", 8))
            self.model_combo.pack(side="right", padx=2)
            self.model_combo.bind("<<ComboboxSelected>>", self._on_model_selected)
        except Exception:
            self.model_combo = None
        self.analyze_btn = tk.Button(
            top, text="▶ 分析代码", command=self.request_manual, relief="groove",
            bg="#2563eb", fg="#ffffff", font=("Microsoft YaHei UI", 9, "bold"), padx=10,
            activebackground="#1d4ed8", activeforeground="#ffffff",
        )
        self.analyze_btn.pack(side="right", padx=(4, 2))
        tk.Button(top, text="截屏", command=self.request_screenshot, relief="groove",
                  bg="#ffffff", fg="#2563eb", font=("Microsoft YaHei UI", 9), padx=6).pack(
            side="right", padx=2)

        body = tk.Frame(root, bg="#f5f7fa")
        body.pack(fill="both", expand=True, padx=8, pady=(6, 0))
        self.text = scrolledtext.ScrolledText(
            body, wrap="word", bg="#ffffff", fg="#1e293b", relief="flat",
            font=("Microsoft YaHei UI", 10), padx=10, pady=8,
        )
        self.text.pack(fill="both", expand=True)
        self.text.tag_config("head", foreground="#1d4ed8", font=("Microsoft YaHei UI", 10, "bold"), spacing1=8)
        self.text.tag_config("code", foreground="#0f766e", font=("Consolas", 10))
        self.render("等待编译报错…\n\n编译产生 error / warning 后，分析结果会自动出现在这里，\n同时也会写入 VS 底部「输出 → C++ 助手」面板。\n\n点「分析代码」可随时读取项目源码分析；点「截屏」分析界面上的报错。")

        bottom = tk.Frame(root, bg="#ffffff", height=40)
        bottom.pack(fill="x", side="bottom")
        tk.Button(bottom, text="复制", command=self.copy, relief="groove", bg="#ffffff",
                  fg="#0f172a", font=("Microsoft YaHei UI", 9), padx=10, pady=2).pack(side="right", padx=6, pady=6)
        self.time_lbl = tk.Label(bottom, text="", fg="#64748b", font=("Microsoft YaHei UI", 9), bg="#ffffff")
        self.time_lbl.pack(side="left", padx=12)

        self.icon = {"obj": None}
        # 强制写回置顶状态，避免下次启动被旧状态关掉
        self.save_state()
        self.keep_top()
        self.poll()

    def _presets(self):
        try:
            import paths
            return paths.MODEL_PRESETS
        except Exception:
            return {}

    def _current_model_name(self):
        """从当前配置反查预设名。"""
        presets = self._presets()
        cur = (self.cfg or {}).get("model", "")
        for name, p in presets.items():
            if p.get("model") == cur:
                return name
        return next(iter(presets), "")

    def _on_model_selected(self, event=None):
        name = self.model_var.get()
        if not name or name == self._current_model_name():
            return
        if self.on_model_change:
            ok, msg = self.on_model_change(name)
        else:
            ok, msg = False, "未接入模型切换回调"
        if not ok:
            # 切换失败（如缺 key）→ 还原下拉显示
            self.model_var.set(self._current_model_name())
        self.status.config(text=msg, fg="#dc2626" if not ok else "#16a34a")

    def toggle_pin(self):
        self.pinned = not self.pinned
        self.root.attributes("-topmost", self.pinned)
        self.status.config(text="已取消置顶" if not self.pinned else "已置顶")
        self.save_state()

    def save_state(self):
        try:
            parts = self.root.winfo_geometry().split("+")
            g = [int(parts[0].split("x")[0]), int(parts[0].split("x")[1]), int(parts[1]), int(parts[2])]
            # 忽略未初始化/销毁时的 0 尺寸，避免下次启动位置异常
            if g[2] <= 0 or g[3] <= 0 or g[0] < 200 or g[1] < 200:
                g = None
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump({"pinned": self.pinned, "geometry": g}, f)
        except Exception:
            pass

    def render(self, text):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        for line in text.splitlines():
            if line.startswith("【"):
                self.text.insert("end", line + "\n", "head")
            else:
                tag = "code" if line.lstrip()[:2].rstrip().isdigit() else None
                self.text.insert("end", line + "\n", tag)
        self.text.configure(state="disabled")
        self.text.see("1.0")

    def keep_top(self):
        """周期性把窗口压回置顶层，防止被其它置顶窗口抢到前面。"""
        try:
            if self.pinned:
                import win32gui
                import win32con
                hwnd = int(self.root.frame(), 16)
                if win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd):
                    win32gui.SetWindowPos(
                        hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE |
                        win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
                    )
        except Exception:
            pass
        # 窗口销毁后 after 会抛异常，捕获后自然停止
        try:
            self.root.after(1200, self.keep_top)
        except Exception:
            pass

    def show(self):
        self.root.deiconify()
        self.root.attributes("-topmost", self.pinned)
        self.root.lift()
        try:
            import win32gui
            import win32con
            hwnd = int(self.root.frame(), 16)
            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST if self.pinned else win32con.HWND_NOTOPMOST,
                                  0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)
        except Exception:
            pass

    def hide(self):
        self.root.withdraw()
        self.save_state()
        if self.icon["obj"]:
            try:
                self.icon["obj"].notify("C++ 助手已隐藏到托盘，后台仍在工作")
            except Exception:
                pass

    def copy(self):
        text = self.text.get("1.0", "end").strip()
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status.config(text="已复制到剪贴板")

    def request_manual(self):
        """点「分析代码」：读 VS 当前活动的报错文件 + 项目关联代码，走文本模型。"""
        self._start_manual("code")

    def request_screenshot(self):
        """点「截屏」：截 VS 窗口，走视觉模型（保留给界面报错/波浪线场景）。"""
        self._start_manual("screen")

    def _start_manual(self, mode):
        if getattr(self, "analyzing", False):
            return
        self.analyzing = True
        self.analyze_btn.config(state="disabled", text="分析中…")
        self.status.config(text="正在读取项目代码…" if mode == "code" else "正在截屏并分析…",
                           fg="#2563eb")
        self.dot.config(fg="#2563eb")
        threading.Thread(target=self._manual_job, args=(mode,), daemon=True).start()

    def _analyze_code(self):
        """通过 DTE 拿 VS 当前文档与生成面板报错，调用智能关联分析。"""
        import pythoncom
        import vs_tutor as v
        pythoncom.CoInitialize()
        try:
            dte = v.connect_dte()
            if not dte:
                return "未找到正在运行的 Visual Studio，请先打开 VS 并编译一次。"

            # 优先用生成面板的真实编译错误；没有则分析当前活动文档
            errors = []
            try:
                _, ow = v.find_output_window(dte)
                build_pane = v.find_build_pane(ow) if ow else None
                if build_pane:
                    errors = v.extract_errors(v.read_pane_text(build_pane))
            except Exception:
                pass

            if errors:
                fp, ln = errors[0][0], errors[0][1]
            else:
                try:
                    doc = dte.ActiveDocument
                    fp, ln = doc.FullName, 1
                except Exception:
                    return "VS 里没有活动的代码文件，也没有编译错误可分析。"
                errors = [(fp, 1, "", "请检查此文件中的 C++ 错误", "error")]

            source_info = v.build_smart_context(fp, ln, errors, self.cfg)
            if not source_info[0]:
                return "找不到报错源文件：%s（可先手动编译一次，或用「截屏」分析）" % fp
            return v.analyze(errors, source_info, self.cfg)
        except Exception as e:
            return "代码分析失败：%s" % str(e)[:200]
        finally:
            pythoncom.CoUninitialize()

    def _manual_job(self, mode="code"):
        try:
            if mode == "code":
                result = self._analyze_code()
            else:
                import screen_analyze
                result = screen_analyze.analyze_screen()
            # 显示到浮窗
            self.root.after(0, self._show_manual_result, result, mode)
            # 同时写入 result.json，让 VS 的"C++ 助手"面板也显示
            import json
            data = {
                "id": "%d-manual" % int(time.time() * 1000),
                "time": time.strftime("%H:%M:%S"),
                "severity": "manual",
                "result": result,
            }
            self.last_id = data["id"]  # 先标记，避免 poll 抢跑重复渲染
            tmp = RESULT_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, RESULT_PATH)
        except Exception as e:
            msg = "分析失败：%s" % str(e)[:200]
            self.root.after(0, self._show_manual_result, msg, mode)
        finally:
            self.analyzing = False
            self.root.after(0, lambda: self.analyze_btn.config(state="normal", text="▶ 分析代码"))

    def _show_manual_result(self, result, mode="code"):
        self.render(result)
        self.status.config(text="代码分析完成" if mode == "code" else "截屏分析完成",
                           fg="#16a34a")
        self.dot.config(fg="#16a34a")
        self.time_lbl.config(text="更新于 " + time.strftime("%H:%M:%S"))
        self.show()

    def poll(self):
        data = load_result()
        if data and data.get("id") and data["id"] != self.last_id:
            self.last_id = data["id"]
            result = data.get("result", "")
            self.render(result)
            sev = data.get("severity", "error")
            ts = data.get("time", "")
            self.status.config(text="分析完成 · %s" % sev, fg="#dc2626" if sev == "error" else "#d97706")
            self.dot.config(fg="#dc2626" if sev == "error" else "#d97706")
            self.time_lbl.config(text="更新于 " + ts)
            self.show()
        elif data and self.last_id == "" and data.get("id"):
            # 启动时已有结果，直接显示但不强制弹窗打断
            self.last_id = data["id"]
            self.render(data.get("result", ""))
            self.time_lbl.config(text="更新于 " + data.get("time", ""))
        self.root.after(1000, self.poll)


def main():
    root = tk.Tk()
    app = FloatApp(root)

    if pystray:
        def toggle():
            root.after(0, app.show if root.state() == "withdrawn" else app.hide)

        def quit_app():
            app.save_state()
            root.after(0, root.destroy)

        menu = pystray.Menu(
            pystray.MenuItem("显示 / 隐藏", toggle),
            pystray.MenuItem("退出", quit_app),
        )
        app.icon["obj"] = pystray.Icon("cpp_tutor_float", make_tray_image(), "C++ 助手", menu)
        threading.Thread(target=app.icon["obj"].run, daemon=True).start()

    try:
        root.mainloop()
    finally:
        app.save_state()
        if app.icon["obj"]:
            try:
                app.icon["obj"].stop()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        flog("悬浮窗启动")
        main()
    except Exception as e:
        flog("崩溃: %s" % str(e)[:300])
        flog(traceback.format_exc()[:1200])
        raise
