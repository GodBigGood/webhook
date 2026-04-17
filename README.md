# Squad Webhook Showcase

这是一个用于成果演示的脱敏版本，目录位于 `squadco_api/webhook_shower/`。

## 目标

- 保留原项目的接口形态、核心流程和页面结构
- 去掉真实数据库、真实密码、真实 API Key、真实外部地址
- 使用本地演示数据展示 webhook、漏单补录、虚拟账户创建与查询流程
- 默认对日志里的签名、密码、账号和标识做遮罩处理

## 与原项目的差异

- `config.py` 只保留演示占位配置，不含真实环境信息
- `db.py` 改为内存数据仓库，启动时加载演示样例
- `squad.py` 和 `zerocloud.py` 改为本地模拟服务，不访问外网
- `logger.py` 增加脱敏逻辑，避免日志泄露口令、签名和账号
- `new_account.py` 保留上传、确认、创建、查询页面，但写入的是演示数据

## 运行方式

在 `squadco_api/webhook_shower` 目录下执行：

```bash
python -m uvicorn webhook_squad:app --host 0.0.0.0 --port 8010
```

或使用：

```bash
python install_dependencies.py
python launcher.py
```

## 演示入口

- 日志页：`http://localhost:8010/log`
- 新建虚拟账户页：`http://localhost:8010/new_account?pwd=showcase2026`
- 虚拟账户列表页：`http://localhost:8010/accounts?pwd=showcase2026`

## 演示说明

- 漏单补录仍按“已有虚拟账户映射对应的有效 key”范围扫描
- webhook 验签仍按虚拟账户动态解析演示 `api_sk`
- BPM 成功判定仍要求业务响应 `success=true`
- 如有手续费，仍要求工作流成功且手续费日记账成功后才回写 `is_ts=1`
- `new_account` 仍要求确认页人工确认 `beneficiary_account`
