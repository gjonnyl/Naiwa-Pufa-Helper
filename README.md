# Naiwa Assistant

Naiwa Assistant 是面向 Windows x64 的 Python 3.11 与 PySide6 桌面客户端。左侧内嵌广西普法网并持久化登录 Cookie，右侧提供自动答题、单题查询、答题延迟和运行日志。

## 使用客户端

1. 运行 `NaiwaAssistant_Setup.exe`，选择安装目录，可选创建桌面快捷方式。
2. 打开应用并输入卡密与 HTTPS 答题服务地址。也可通过环境变量 `NAIWA_API_BASE_URL` 提供初始地址。卡密在首次发送 `/ask` 请求时校验。
3. 在左侧浏览器登录广西普法网，进入「学法考试 → 我的考试 → 答题页」。当前选择器适配 `/exam/wdks/details` 上的单选、多选和判断题。
4. 点击「开始答题」即可逐题填选，已作答的题会保留原选项并翻到下一题。最后一题完成后，请在网页检查并提交。点击「单题查询」会在日志中显示当前题的选项编号。
5. 延迟滑块范围为 0.5–5.0 秒。收到 HTTP 429 时，客户端等待至少 10 秒，遵守更长的 `Retry-After`，随后以至少 2 秒的间隔继续。收到 HTTP 403 时，客户端停止答题并弹窗显示鉴权结果。

Windows 下的配置、浏览器数据和异常日志保存在 `%APPDATA%\NaiwaAssistant`。卡密以 JSON 明文保存在本机配置中。Linux 下使用系统临时目录中的用户专属应用目录。

## 配置答题服务

部署时请提供实现下列协议的 HTTPS 服务。题目和可见选项会发送至该服务。

- 客户端向配置地址下的 `/ask` 发送 `POST`，例如 `https://api.example.com/v1/ask`。
- 请求包含 `X-License-Key`、`X-Device-Id`、`X-Timestamp` 和 `X-Sign`。时间戳为十进制 Unix 秒，签名为对 `timestamp + device_id + license_key` 的 UTF-8 字节执行 HMAC-SHA256 后得到的小写十六进制字符串。
- 请求示例

  ```json
  {
    "question": "题干",
    "type": "single",
    "options": [{"id": "A", "text": "选项甲"}, {"id": "B", "text": "选项乙"}]
  }
  ```

  `type` 支持 `single`、`multiple`、`judgment`。判断题使用网页显示的「对」或「错」作为选项 ID。

- HTTP 200 返回选项 ID 列表，例如 `{"answer":["A"]}`。单个选项也可以返回 `{"answer":"A"}`。
- HTTP 403 可返回 `{"code":"LICENSE_EXPIRED"}`，支持 `INVALID_LICENSE`、`LICENSE_EXPIRED` 和 `DEVICE_LIMIT`。
- HTTP 429 可附带 `Retry-After`，接受秒数和标准 HTTP 日期格式。

源码运行时可用环境变量 `NAIWA_SIGNING_KEY` 设置签名密钥。打包时提供同名 GitHub Actions Secret 可将密钥分段并做 XOR 混淆后嵌入安装包。若构建时未提供密钥，安装后的客户端从运行环境读取该变量。客户端内嵌密钥可被逆向提取。卡密有效期、设备绑定、签名时间窗和限流应由服务端校验。

## 用 GitHub Actions 构建并下载安装包

1. 把项目文件提交到 GitHub，包含 `.github/workflows/build-windows.yml`。需要在安装包中内置签名密钥时，在 **Settings → Secrets and variables → Actions → New repository secret** 添加 `NAIWA_SIGNING_KEY`。
2. 在 GitHub 打开 **Actions → Build Windows installer → Run workflow**，选择包含工作流的分支，再点击 **Run workflow**。手动运行要求工作流文件已存在于默认分支。推送 `v*` 标签也会自动触发。
3. 构建成功后，打开这次运行，在 **Artifacts** 下载 **NaiwaAssistant-Windows-x64**，解压后运行 `NaiwaAssistant_Setup.exe`。

工作流使用 Windows x64 和 Python 3.11，先执行离线测试，再用 Nuitka 生成 `dist\main.dist` 并用 Inno Setup 打包。安装程序位于 `dist\installer\NaiwaAssistant_Setup.exe`，带标准卸载入口。若需要自定义图标，将 `app.ico` 放入 `assets`。

## 开发与测试

Linux 无头环境只需安装 pytest 即可运行核心测试，测试使用模拟 HTTP 响应。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install pytest
python -m pytest
```

从源码启动 GUI 前，安装 `requirements.txt` 并运行 `python main.py`。Windows 本地打包还需 Visual Studio C++ 构建工具和 Inno Setup。安装 `nuitka zstandard ordered-set` 后执行 `build_nuitka.bat`，再执行 `iscc installer.iss`。

网站 DOM 变化时，在 `core/selectors.py` 更新路由、选择器和页面适配脚本。
