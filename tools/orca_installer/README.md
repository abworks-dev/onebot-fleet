# Orca 安装器开发与验收

通用插件源码在 [orca_plugin_onebot_fleet](../../orca_plugin_onebot_fleet/README.md)。src/install.ts 负责位置探测、互斥安装、包来源与哈希校验。provision.py 仅在独立嵌入式解释器中展开依赖和运行时。src/payload.ts 由源码自动生成，内容为许可文本、通用 .py 与 .cjs 文件的确定性压缩包，以及固定轮子清单。没有账号、工作区、Bot、令牌、聊天记录或本机程序路径。

在仓库根目录运行以下开发命令。开发工具不属于最终用户依赖。

```powershell
py -3.12 -I -B tools/orca_installer/build.py
py -3.12 -I -B tools/orca_installer/build.py --check
py -3.12 -I -B tools/orca_installer/test_login.py
& .\.venv\Scripts\python.exe -I -B tools/orca_installer/test_receipt.py
& .\.venv\Scripts\python.exe -I -B tools/orca_installer/test_stability.py
py -3.12 -I -B tools/orca_installer/package.py dist
```

打包输出一个 zip 和一个校验文件，采用白名单收集文件，不覆盖已有发行包。解压后按 Orca 文件夹插件安装。变更运行时、锁文件或版本后重新生成载荷并一并审查。更新 NapCat 版本时需核实发布来源、压缩包和关键程序哈希，重新执行全套验证。

## 独立测试

在 Windows x64 上用新的本地临时目录测试。测试目录不得设成任何真实用户的 OneBotFleet 根目录。测试运行器会保留独立目录用于核验。先确认可接受 README 中所列第三方归档来源。联网测试会下载归档。离线测试在运行前将 downloads.json 中列出的安装包放在测试目录的 packages 子目录。测试需要 Node.js 24，界面测试另外需要 Playwright 与 Chromium。

```powershell
node tools/orca_installer/test_install.mjs "D:/Fleet-QA-Empty"
node tools/orca_installer/test_recovery.mjs "D:/Fleet-QA-Empty"
$runtime = Get-ChildItem "D:/Fleet-QA-Empty/versions" -Directory | Where-Object { $_.Name -match '^[a-f0-9]{16}$' } | Select-Object -First 1
& (Join-Path $runtime.FullName 'python/python.exe') -I -B tools/orca_installer/test_gateway.py
node tools/orca_installer/test_panel.mjs orca_plugin_onebot_fleet
```

脚本会检查空账号、未继承授权、版本一致性、异常状态拒绝覆盖、老登记保留、同意门槛、篡改包拒绝、模拟 OneBot 和模拟 Bot 的实际网关交互、陌生人拦截、幂等回执、四种宽度的界面及授权操作。模拟测试不能替代本人扫码和手机收到回复。真实运行验收须另用未被其他进程接入的 QQ 账号，仅向已授权的本人私聊回复。
