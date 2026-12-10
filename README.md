# 占南弦创作的奶蛙普法小助手

占南弦创作的奶蛙普法小助手是面向 Windows x64 的 Python 3.11 与 PySide6 桌面客户端。左侧内嵌广西普法网并持久化登录 Cookie，右侧提供自动答题、单题查询、答题延迟和运行日志。

## 使用客户端

1. 运行 `占南弦创作的奶蛙普法小助手.exe`，选择安装目录，可选创建桌面快捷方式。
2. 打开应用并输入卡密与 HTTPS 答题服务地址。也可通过环境变量 `NAIWA_API_BASE_URL` 提供初始地址。卡密在首次发送 `/ask` 请求时校验。
3. 在左侧浏览器登录广西普法网，进入「学法考试 → 我的考试 → 答题页」。当前选择器适配 `/exam/wdks/details` 上的单选、多选和判断题。
4. 点击「开始答题」即可逐题填选，已作答的题会保留原选项并翻到下一题。答题卡完成后停止自动答题，自动交卷在剩余时间达到配置阈值时触发。点击「单题查询」会在日志中显示当前题的选项编号。
5. 答题延时和无解跳过延时范围为 0.1–10.0 秒，自动交卷阈值范围为 1–150 分钟。收到 HTTP 429 时，客户端等待至少 10 秒，遵守更长的 `Retry-After`，随后以至少 2 秒的间隔继续。收到 HTTP 403 时，客户端停止答题并弹窗显示鉴权结果。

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

## 账号绑定、维护与更新

- `/ask` 同时发送 `X-Account-Id`，值为当前考试站账号标识的 SHA-256 十六进制摘要。服务端可用 HTTP 403 和 `ACCOUNT_MISMATCH` 报告卡密与账号不匹配。
- 测试授权端点为 `POST /api/admin/verify-test-mode`，请求体为 `{"code":"授权码"}`，并带 `X-Device-Id`、`X-Timestamp`、`X-Sign`。签名原文使用「时间戳 + 设备 ID + 授权码」。HTTP 200 必须返回 `{"authorized":true}`。可选 `token` 或 `session_token` 字段使后续维护请求使用 Bearer 令牌，并将令牌用于相同规则的 HMAC。若只返回授权布尔值，维护请求继续携带授权码和 HMAC。
- `POST /api/admin/bank/reload` 重载题库。`POST /api/admin/bank/sync` 接收 `{"questions":[...]}`，记录字段为 `type`、`question`、`options` 和 `answer`。录题 CSV 使用 UTF-8 BOM 和 `题型,题目,选项,参考答案` 表头。
- `GET /api/version` 返回 `version`、`download_url` 和可选的 `changelog`。发现更新时应用显示更新说明，并由用户决定是否打开 HTTPS 下载链接。

## 用 GitHub Actions 构建并下载安装包

1. 把项目文件提交到 GitHub，包含 `.github/workflows/build-windows.yml`。需要在安装包中内置签名密钥时，在 **Settings → Secrets and variables → Actions → New repository secret** 添加 `NAIWA_SIGNING_KEY`。
2. 在 GitHub 打开 **Actions → Build Windows installer → Run workflow**，选择包含工作流的分支，再点击 **Run workflow**。手动运行要求工作流文件已存在于默认分支。推送 `v*` 标签也会自动触发。
3. 构建成功后，打开这次运行，在 **Artifacts** 下载 **NaiwaAssistant-Windows-x64**，解压后运行 `占南弦创作的奶蛙普法小助手.exe`。

工作流使用 Windows x64 和 Python 3.11，先执行离线测试，再用 Nuitka 生成 `dist\main.dist` 并用 Inno Setup 打包。安装程序位于 `dist\installer\占南弦创作的奶蛙普法小助手.exe`，带标准卸载入口。构建使用 Pillow 把 `assets/support_mascot.png` 转换为 16、32、48、64、128 和 256 像素的 Windows 图标。带 `v` 前缀的版本标签构建成功后，安装包和 `SHA256SUMS.txt` 会自动附到 GitHub Release。

## 开发与测试

Linux 无头环境安装 pytest 可运行核心测试。安装 `requirements.txt` 后还可执行 Qt 界面测试。HTTP 测试使用模拟响应。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install pytest
python -m pytest
```

从源码启动 GUI 前，安装 `requirements.txt` 并运行 `python main.py`。Windows 本地打包还需 Visual Studio C++ 构建工具和 Inno Setup。安装 `nuitka zstandard ordered-set Pillow` 后执行 `build_nuitka.bat`，再执行 `iscc installer.iss`。

网站 DOM 变化时，在 `core/selectors.py` 更新路由、选择器和页面适配脚本。
