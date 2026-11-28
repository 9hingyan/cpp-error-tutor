"""
VS C++ 报错助手 —— 纯后台服务版（无 UI）。

完全后台运行，通过 VS 的 DTE 接口自动检测编译输出：
- 发现编译 error 时，自动读取源码上下文 + 调本地模型分析
- 结果写入 VS Output Window 的"C++ 助手"面板
- 运行日志写入 vs_tutor.log

用法：pythonw vs_service.py  （无控制台窗口，后台运行）
停止：任务管理器结束 pythonw.exe 进程，或运行 stop_service.bat
"""

import os
import sys
import time
import threading
import datetime

try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vs_tutor as v
import pythoncom

from paths import TUTOR_LOG as LOG_PATH, RESULT_PATH


def log(msg):
    """写日志文件。"""
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    line = "[%s] %s" % (ts, msg)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


class Service:
    """后台编译错误监视服务。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.stop_evt = threading.Event()
        self.last_sig = ""
        self.last_len = 0
        self.busy = False
        self.greeted = False
        self.cur_hwnd = 0

    def run(self):
        """启动后台监视循环。"""
        log("=" * 50)
        log("C++ 报错助手后台服务启动")
        backend = self.cfg.get("backend", "ollama").lower()
        log("后端: %s，模型: %s" % (backend, self.cfg["model"]))
        if backend in ("openai", "compatible", "openai-compatible"):
            log("接口: %s" % self.cfg.get("base_url", ""))
        else:
            log("Ollama: %s" % self.cfg["ollama_url"])
        log("等待 Visual Studio 打开...")

        # 后台监视线程
        mon = threading.Thread(target=self._monitor, daemon=True)
        mon.start()

        # 主线程等待停止信号
        while not self.stop_evt.is_set():
            time.sleep(1)

        log("服务已停止")

    def _monitor(self):
        """后台监视：轮询 VS 编译输出，发现新 error 自动分析。"""
        pythoncom.CoInitialize()
        try:
            while not self.stop_evt.is_set():
                if self.busy:
                    time.sleep(2)
                    continue
                try:
                    dte = v.connect_dte()
                    if not dte:
                        time.sleep(5)
                        continue

                    # VS 实例切换（例如重新打开解决方案）时，重置状态并在新实例重建面板
                    hwnd = v.dte_hwnd(dte)
                    if hwnd and hwnd != self.cur_hwnd:
                        self.cur_hwnd = hwnd
                        self.greeted = False
                        self.last_len = 0
                        self.last_sig = ""
                        log("已连接到 VS 实例 HWND=%d，正在创建助手面板" % hwnd)

                    out_win, ow = v.find_output_window(dte)
                    if not ow:
                        time.sleep(3)
                        continue

                    build_pane = v.find_build_pane(ow)
                    if not build_pane:
                        time.sleep(3)
                        continue

                    # 首次连接：创建助手面板并显示
                    if not self.greeted:
                        helper_pane = v.get_or_create_pane(ow, "C++ 助手")
                        v.write_pane(helper_pane,
                            "C++ 报错助手已就绪。\n编译报错后，分析结果会自动显示在这个面板。\n（当前在错误列表标签时，请点底部的「输出」标签查看本面板）")
                        v.show_output_window(dte)
                        # 忽略连接前已有的旧编译输出，避免分析过时的报错
                        self.last_len = len(v.read_pane_text(build_pane))
                        self.greeted = True
                        log("已创建并显示 C++ 助手面板（已忽略旧输出）")

                    build_text = v.read_pane_text(build_pane)
                    if len(build_text) == self.last_len:
                        time.sleep(self.cfg.get("poll_interval", 3))
                        continue

                    self.last_len = len(build_text)
                    errors = v.extract_errors(build_text)
                    if not errors:
                        time.sleep(self.cfg.get("poll_interval", 3))
                        continue

                    # 有新 error，检查是否和上次相同
                    sig = "|".join(sorted(
                        "%s:%d:%s" % (os.path.basename(f), l, c)
                        for f, l, c, d, s in errors
                    ))
                    if sig != self.last_sig:
                        self.last_sig = sig
                        log("检测到 %d 条编译错误/警告: %s" % (len(errors), sig))
                        self._do_analyze(dte, ow, errors)

                    time.sleep(self.cfg.get("poll_interval", 3))
                except Exception as e:
                    log("监视异常: %s" % str(e)[:200])
                    time.sleep(5)
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    def _publish_result(self, result, errors):
        """把分析结果写到 result.json，供独立悬浮窗读取。"""
        try:
            import json
            sev = errors[0][4] if errors else "error"
            data = {
                "id": "%d-%d" % (int(time.time() * 1000), threading.get_ident()),
                "time": datetime.datetime.now().strftime("%H:%M:%S"),
                "severity": sev,
                "result": result,
            }
            tmp = RESULT_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, RESULT_PATH)
        except Exception as e:
            log("写悬浮窗结果失败: %s" % str(e)[:120])

    def _do_analyze(self, dte, ow, errors):
        """执行分析：读源码 → 调模型 → 写 VS pane。"""
        self.busy = True
        t0 = time.time()
        try:
            helper_pane = v.get_or_create_pane(ow, "C++ 助手")
            v.write_pane(helper_pane, "检测到 %d 条编译错误/警告，正在分析..." % len(errors))

            fp, ln, code, desc, sev = errors[0]
            source_info = v.build_smart_context(fp, ln, errors, self.cfg)

            result = v.analyze(errors, source_info, self.cfg)
            v.write_pane(helper_pane, result)
            v.show_output_window(dte)
            self._publish_result(result, errors)
            log("分析完成，耗时 %.1f 秒" % (time.time() - t0))
        except Exception as e:
            log("分析失败: %s" % str(e)[:200])
            try:
                helper_pane = v.get_or_create_pane(ow, "C++ 助手")
                v.write_pane(helper_pane, "分析异常：%s" % str(e)[:200])
            except Exception:
                pass
        finally:
            self.busy = False


def main():
    cfg = v.load_config()
    svc = Service(cfg)
    svc.run()


if __name__ == "__main__":
    main()
