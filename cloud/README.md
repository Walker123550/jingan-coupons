# 静安体育云端运行版

阿里云函数计算 Python 3.10；单账号执行，80 元券优先，目标为至少领取一张。
仓库只包含源码、模拟测试和部署模板。登录 Token、真实定位、证书、抓包、
云端环境变量及运行结果均不入库。公开版不包含生产资源标识。

## 当前策略

| 环节 | 行为 |
| --- | --- |
| 启动 | 北京时间 10:57，提前预检与准备 |
| 首次提交 | 官方目标时间加 10 毫秒，先 80 元券（规则 5） |
| 后续提交 | 前一个响应结束后至少间隔 1.1 秒，一次只发一个请求 |
| 切换 | 售罄或未知业务拒绝转 60 元券（规则 4） |
| 成功 | 成功一张停止整个账号 |
| 重试 | 明确可恢复错误才有限重试，每券最多 3 次 |
| 限流 | 最多恢复 2 次；优先遵循服务端提示，否则退避 2/4 秒加抖动 |
| 截止 | 目标时间后 15 秒停止新提交；保活至目标时间后 120 秒 |

1.1 秒间隔是当前配置，不代表平台公布的限流阈值。10 毫秒偏移也不能保证与
服务端时钟完全一致。未知网络结果停止提交并标为待确认，不盲目重发。
登录失效需要用户重新登录刷新；无自动续期能力。规则 ID/金额会通过实时列表核对。

## 模拟测试

在本目录运行，避免与仓库根目录旧版同名模块混用：

```sh
cd cloud
python -m pip install -r requirements.txt pytest
python -m pytest -q test_cloud.py test_refresh_capture.py tests
```

测试使用模拟响应，不发送真实领券请求。

## 部署

Windows 执行 `python build_package.py` 仅生成源码归档。
在 Linux x86_64、Python 3.10 环境执行 `python build_package.py --linux`，
生成带 Linux 依赖的 `dist/function.zip`，入口 `cloud_handler.handler`。
不要上传 Windows 原生依赖到 Linux 函数。

`s.yaml`、`fc-settings.json` 是安全的初始模板，定时器默认禁用、测试模式为
`preflight`。与生产配置可能不同；不要直接覆盖已部署函数的环境变量和执行角色。
生产定时器如需每天 10:57 北京时间启动，对应 UTC CRON `0 57 2 * * *`，
正式消息为 `{"mode":"claim"}`。先完成只读预检及存储防重验证，再启用发送。

使用 `prepare_config.py --project PATH_TO_LOCAL_PROJECT` 从本人本地私有配置生成
`private/cloud-env.json`，其中发送默认关闭。由用户在函数控制台导入，切勿提交 Git。
写入角色只授予状态前缀的 OSS PutObject；并发实例限制、防重复预约和异步不重试
必须一并配置。完整机制见 `cloud_handler.py` 和 `SERIAL-SCHEDULING.md`。

## 登录刷新（Windows）

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\cloud\Start-SessionRefresh.ps1 -SourceProject 'PATH_TO_LOCAL_PROJECT'
```

源项目需已有 `.venv-win` 中的 mitmproxy 和本人的抓包 CA；云端目录需已有
私有环境配置。脚本临时配置代理及当前用户证书，结束自动清理；有代理守护程序
时先暂停它的系统代理接管。不要把证书私钥或抓包文件上传。

## 结果通知

独立只读报告函数入口 `report_handler.handler`，需要安装相同依赖。
配置 `REPORT_STATE_BUCKET`、`REPORT_STATE_PREFIX`（`jingan-runs/账号哈希/`）
及 `REPORT_ACCESS_KEY`。只读角色的资源范围必须与这两个环境变量一致。
缺配置时拒绝读取，不回退到任何真实生产资源。
定时器北京时间 11:03（UTC `0 3 3 * * *`）发送
`{"mode":"emit_mail_report"}`，只读取当天 OSS 结果并输出脱敏报告。
SLS 邮件和可选 ChatGPT 通知见 [报告方案](CLOUD-REPORT-PLAN.md)。

本仓库上传操作不会自动部署或修改现有阿里云函数。
