# C++ 报错助手（CppTutor）

一个监视 Visual Studio 编译报错的小工具：自动读取报错和项目里的关联代码，交给在线大模型，按「错在哪 / 怎么改 / 更优方案」的学习者格式给出简明解释。

> 只支持 **Windows + Visual Studio**。需要联网调用大模型 API（需自备 API Key，也有免费模型可选）。

![platform](https://img.shields.io/badge/platform-Windows%2010%2F11-blue.svg)
![python](https://img.shields.io/badge/python-3.12-yellowgreen.svg)

---

## 它能做什么

- **自动分析**：连上 VS 后，编译时出现 error / warning 会自动分析，结果同时显示在悬浮窗和 VS 的「输出 → C++ 助手」面板，不用手动触发。
- **看得懂跨文件问题**：报错时会读取报错文件全文、它 `#include` 的项目内头文件、以及报错涉及符号在项目里的定义位置。像循环依赖、类型未定义这类根源不在报错行的错误也能查。
- **两个手动按钮**：
  - **分析代码**：读取 VS 当前报错文件和项目关联代码走文本模型。
  - **截屏**：截取 VS 窗口交给视觉模型，适合红色波浪线、错误列表这类界面上的报错。
- **悬浮窗**：可拖动、强制置顶、隐藏到托盘、一键复制结果。
- **多模型切换**：DeepSeek、智谱 GLM、通义千问、Kimi、豆包、腾讯混元。Key 只存在使用者本机，首次运行弹窗引导填写。

---

## 安装步骤

### 1. 装 Python（注意版本）

**必须装 Python 3.12**，别装 3.13——3.13 的部分安装包不带 tkinter，程序起不来。

- 去 [python.org](https://www.python.org/downloads/release/python-31210/) 下载 Windows installer（64 位）
- 安装时**勾选 `Add python.exe to PATH`**（很重要，不然后面命令跑不了）
- 装完打开 PowerShell，验证：

```powershell
python --version
```

应显示 `Python 3.12.x`。

### 2. 下载本项目

点仓库右上角的绿色 `Code` → `Download ZIP`，解压到一个固定目录，比如 `C:\CppTutor`。

或者用 git clone：

```powershell
git clone https://github.com/9hingyan/cpp-error-tutor.git
cd cpp-error-tutor
```

### 3. 装依赖

在 PowerShell 里进入 `src` 目录，执行：

```powershell
cd src
pip install requests pywin32 mss pillow pystray
```

各依赖的作用：

| 包 | 用途 |
|---|---|
| `requests` | 调用大模型 API |
| `pywin32` | 连接 VS、读输出面板、控制窗口 |
| `mss` | 截屏 |
| `pillow` | 图片处理（截屏 / 托盘图标） |
| `pystray` | 右下角托盘图标 |

> 网络慢的话可以加国内镜像：`pip install -i https://pypi.tuna.tsinghua.edu.cn/simple requests pywin32 mss pillow pystray`

### 4. 启动

```powershell
python app.py
```

首次运行会弹一个窗口让你填 API Key（见下一步）。之后程序缩到右下角托盘，双击桌面/托盘图标就能呼出悬浮窗。

> 也可以直接用 `pythonw app.py` 启动，不显示控制台窗口。

### 5. 配置 API Key

程序第一次启动会弹出「需要 API Key」窗口：

1. 选一个模型（默认 DeepSeek，付费但便宜；没 Key 推荐切到**智谱 GLM**，永久免费）
2. 点「打开官网获取 Key」去注册并复制 Key
3. 粘贴进输入框，点确定

Key 会写到**你自己的用户环境变量**里（比如 `DEEPSEEK_API_KEY`），不会写进项目文件，也不会上传到任何地方。以后切换模型时，缺哪个 Key 就会弹窗让你填哪个。

不想每次弹窗，也可以自己手动设环境变量：

```powershell
setx DEEPSEEK_API_KEY "你的Key"
```

各模型的环境变量名：

| 模型 | 环境变量名 | 申请地址 |
|---|---|---|
| DeepSeek | `DEEPSEEK_API_KEY` | https://platform.deepseek.com/api_keys |
| 智谱 GLM | `ZHIPU_API_KEY` | https://open.bigmodel.cn/usercenter/apikeys |
| 通义千问 | `DASHSCOPE_API_KEY` | https://bailian.console.aliyun.com |
| Kimi | `MOONSHOT_API_KEY` | https://platform.moonshot.cn/console/api-keys |
| 豆包 | `ARK_API_KEY` | https://console.volcengine.com/ark |
| 腾讯混元 | `HUNYUAN_API_KEY` | https://console.cloud.tencent.com/hunyuan/api-key |

---

## 怎么用

1. 打开 Visual Studio，打开你的 C++ 项目，**先手动编译一次**（F7 或生成一个解决方案）
2. 启动本程序（如果没启动），它会连上 VS 并在「输出」窗口创建一个「C++ 助手」面板
3. 之后每次编译报错，分析结果会自动出现在悬浮窗和那个面板里
4. 想手动分析：在悬浮窗点「分析代码」（读源码）或「截屏」（识别界面报错）
5. 隐藏窗口：点悬浮窗「隐藏」，缩到右下角托盘；**退出**：右键托盘图标 → 退出

> 常见问题：如果悬浮窗显示「未找到 Visual Studio」，先确认 VS 已打开；如果显示「找不到报错源文件」，先编译一次让 VS 生成输出。

---

## 目录结构

```
cpp-error-tutor/
├── src/
│   ├── app.py              # 单进程入口（Tk 主线程 + 后台监视线程）
│   ├── paths.py            # 路径 / 配置 / 模型预设
│   ├── vs_tutor.py         # DTE 连接、报错提取、智能上下文收集、模型调用
│   ├── vs_service.py       # 后台监视服务
│   ├── vs_float.py         # 悬浮窗 UI
│   ├── screen_analyze.py   # VS 窗口截图 + 视觉模型分析
│   └── app.ico             # 图标
├── .gitignore
└── README.md
```

配置、日志、结果文件运行时写在 `%APPDATA%\CppTutor\`，不污染项目目录。想改上下文大小等高级选项，编辑那个目录下的 `vs_tutor_config.json`（`smart_context` 关掉可退回只看报错行附近）。

---

## 隐私说明

- 本仓库不包含任何 API Key，也没有预置账号信息。
- 你填写的 Key 只保存在本机用户环境变量和配置目录。
- 「分析代码」只读取你本机项目文件，相关代码随请求发送给你所选的大模型服务商；「截屏」只截取 VS 窗口区域发给视觉模型。

## License

MIT
