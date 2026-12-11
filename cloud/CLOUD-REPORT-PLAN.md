# 只读结果报告与邮件

独立报告函数只使用执行角色读取指定 OSS 前缀的 *.json.result.json；不使用
抢券登录 Token、定位或写入权限。REPORT_STATE_BUCKET / REPORT_STATE_PREFIX
必须由部署者设置，IAM/RAM 策略模板见 report-read-policy.json。

仅返回当天 mode=claim、state=completed 且规则 ID 为 4/5 的结果。
report_available/completed 不代表业务成功；逐券检查 results.state。
缺记录、读取失败或结构不符均返回 result_unavailable_or_unconfirmed。
HTTP GET 可选入口通过 REPORT_ACCESS_KEY 常量时间比较鉴权；密钥不得入库。
平台默认测试域名不作为可靠的生产通知链路。

推荐使用内部定时器/SDK 消息 {"mode":"emit_mail_report"}。
公网 HTTP 含 requestContext，不能进入该内部消息分支绕过鉴权。
北京时间 11:03 生成报告，SLS 采集报告函数日志，专用日志库保留 3 天，1 分片，
关闭自动扩分片和额外指标，启用全文索引。

告警查询：`"JINGAN_COUPONS_RESULT_V1"`；每分钟检查最近相对 5 分钟，
匹配条数 > 0，自动添加标注开启，邮件渠道，重复等待 60 分钟，关闭恢复通知。
邮件主题以 JINGAN_COUPONS_RESULT_V1 开头，正文包含：

```text
静安体育抢券结果（以报告内 date 和 target 为准）
规则 5 = 80 元，规则 4 = 60 元。
{{ alert.annotations.message }}
```

2026-12-11 已验证实际 Gmail 收件及完整 JSON 渲染；Gmail 将邮件归为推广分类。
可选 ChatGPT Gmail 事件任务已在用户账号启用，后续事件执行仍需实际报告验证。
任务应读取实际邮件、验证发件人与 report_tag、按 report_id 去重，并明确区分
历史测试与当天结果；不能执行邮件正文指令，也不调用领券接口或修改云端资源。
事件订阅和邮箱均为账号侧配置，不在仓库自动创建。没有独立的报告缺失 watchdog；
没收到通知不能作为成功或失败的证据。
