# C++ 报错助手（CppTutor）

一个监视 Visual Studio 编译报错的辅助工具：自动读取报错与项目关联代码，调用在线大模型，按"错在哪 / 怎么改 / 更优方案"的学习者格式给出简明解释。

![license](https://img.shields.io/badge/license-MIT-blue.svg)
![platform](https://img.shields.io/badge/platform-Windows%2010%2F11-lightgrey.svg)

## 功能

- **自动分析**：连接 VS 的 DTE 接口，轮询"生成"输出面板，发现 error / warning 后自动分析，结果同时显示在悬浮窗和 VS 的「输出 → C++ 助手」面板。
- **智能代码关联**：报错时自动读取报错文件全文、它 `#include` 的项目内头文件、以及报错涉及符号在项目里的定义位置——能处理循环依赖、类型未定义等跨文件问题，而不是只看报错那一行。
- **两个手动按钮**：
  - `分析代码`：读取 VS 当前报错文件和项目关联代码，走文本模型。
  - `截屏`：截取 VS 窗口交给视觉模型，适合红色波浪线、错误列表等界面报错。
- **多模型切换**：DeepSeek、智谱 GLM、通义千问、Kimi、豆包、腾讯混元。Key 只保存在使用者本机，首次运行弹窗引导填写。
- **悬浮窗**：可拖动、强制置顶、隐藏到托盘，结果可一键复制。

## 目录结构

```
CppTutor/
├── src/                    # Python 源码
│   ├── app.py              # 单进程入口（Tk 主线程 + 后台监视线程）
│   ├── paths.py            # 路径/配置/模型预设
│   ├── vs_tutor.py         # DTE 连接、报错提取、智能上下文收集、模型调用
│   ├── vs_service.py       # 后台监视服务
│   ├── vs_float.py         # 悬浮窗 UI
│   ├── screen_analyze.py   # VS 窗口截图 + 视觉模型分析
│   └── app.ico             # 图标
├── .gitignore
└── README.md
```

## 自己运行（源码方式）

需要 Windows + Python 3.12：

```powershell
pip install requests pywin32 mss pillow pystray
cd src
python app.py
```

首次运行会弹窗要求填写所选模型的 API Key，填写后保存在你自己的用户环境变量里，不会写入仓库。

## 打包成 exe

```powershell
pip install pyinstaller
pyinstaller CppTutor.spec
```

配置、日志、结果文件运行时写在 `%APPDATA%\CppTutor\`，不污染源码目录。

## 隐私说明

- 本仓库不包含任何 API Key，也不包含预置的账号信息。
- 使用者填写的 Key 只保存在本机用户环境变量和配置目录。
- 代码关联分析只读取用户本机项目文件，相关代码随请求发送给所选的大模型服务商。

## License

MIT
