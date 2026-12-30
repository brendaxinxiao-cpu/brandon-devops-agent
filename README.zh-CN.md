# Brandon DevOps Agent V1

[English](README.md)

Brandon 是一款在本机运行的 CI/CD 运维助手。你可以通过同一个 FastAPI 接口查询 GitHub Actions 和 GitLab CI 的运行状态、查看失败日志、诊断故障，并在确认提交版本后触发测试部署。

推送代码后，CI 平台会自动构建和测试，即使 Agent 没有启动也能运行。**V1 只支持隔离的测试环境。** GitHub 已完成真实验收，GitLab 已通过模拟测试，仍待真实仓库验证。

## 快速启动

准备 Python 3.12 和 Bash，在项目根目录运行以下命令。已有 `config.json` 时会保留原配置。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n config.example.json config.json
read -rsp '请设置本地 API 密钥（使用密码管理器生成的随机值）：' AGENT_KEY
export AGENT_KEY
echo
read -rsp '请输入 GitHub 只读令牌：' GH_READ_TOKEN
export GH_READ_TOKEN
echo
python -m uvicorn app.api:app --host 127.0.0.1 --port 8000 --no-access-log
```

如果只想浏览公开仓库的分支和运行记录，可以先将配置中的 `"read": "GH_READ_TOKEN"` 改为 `"read": "PUBLIC"`，跳过只读令牌输入。读取日志可能仍需认证。

打开 [Swagger UI](http://127.0.0.1:8000/docs)，点击 **Authorize**，填入本地生成的 `AGENT_KEY`。请使用刚才设置的本地密钥，切勿向 Swagger UI 提交 GitHub 或 GitLab 令牌。

### 第一次查询

1. 在 Swagger UI 中展开 `GET /projects`，点击 **Try it out → Execute**。示例项目别名为 `brandon`。
2. 在 `GET /{project}/runs` 中填写项目别名和分支 `main`，查看运行编号 `id`、提交 `sha` 和状态 `status`。
3. 选取失败的运行编号，调用 `GET /{project}/runs/{run_id}/diagnosis`。查看 `jobs` 区分成功和失败阶段，再从 `findings` 查看失败任务、日志证据、可能原因、修复建议、置信度及是否需要人工处理。

若当前终端也已设置相同的 `AGENT_KEY`，可以直接用 curl 查询。

```bash
curl -H "X-Agent-Key: $AGENT_KEY" 'http://127.0.0.1:8000/brandon/runs?ref=main'
```

## 架构与诊断流程

```mermaid
flowchart LR
  Push[推送代码] --> CI[GitHub Actions 或 GitLab CI]
  User[本地操作者] --> API[FastAPI]
  API --> Graph[LangGraph 查询状态、提取证据、生成报告]
  Graph --> Read[CIProvider 只读查询]
  Read --> CI
  Graph -. 可选的证据筛选 .-> Model[OpenAI]
  API --> Plan[预览部署并确认 SHA]
  Plan --> DB[(SQLite 审计)]
  Plan --> Gate[复核分支、提交及测试结果]
  Gate --> Native[触发预定义工作流或手动任务]
  Native --> CI
```

LangGraph 只读取失败任务的日志，支持识别测试失败、构建失败和部署超时。流水线运行中会提示等待，日志证据不足时返回“不足以诊断”。

默认使用本地规则。配置 `OPENAI_API_KEY` 后，每个失败任务最多向 OpenAI 发送 12 行脱敏候选证据，每行最多 400 个字符。模型仅选择证据编号，本地规则根据阶段和证据生成原因及建议。模型不可用或输出无效时自动回退。可通过 `DIAG_MODEL` 更换默认模型 `gpt-4.1-mini`。

日志脱敏无法覆盖所有敏感信息。仅在允许向外部服务发送这些片段时启用模型。避免在 CI 中打印密钥，并关闭 HTTP 调试日志和外部追踪。诊断流程不会执行日志或模型提供的命令。

## 配置与权限

默认配置文件为 [config.example.json](config.example.json) 的本地副本 `config.json`，可通过 `AGENT_CONFIG` 指定路径。修改配置或环境变量后重启服务。

| 配置项 | 用途 |
|---|---|
| `projects` | 按别名登记允许访问的仓库和工作流 |
| `targets` | 独立配置可部署的项目，例如 `{"brandon":["test"]}`。移除项目条目即可禁用该项目的部署 |
| `read`、`write` | 分别指定只读和部署令牌的环境变量名，两个令牌必须不同 |
| `AGENT_KEY` | 本地 API 访问密钥，拥有全部已配置操作权限 |
| `AGENT_DB` | SQLite 审计文件路径，默认为 `agent.db` |

**GitHub** 使用 `owner/repo` 格式的仓库名和 `ci.yml` 工作流。为 `GH_READ_TOKEN` 授予目标仓库的 Actions 和 Contents 读取权限。需要部署时，另外设置具有 Actions 写入权限的 `GH_DEPLOY_TOKEN`。

**GitLab** 需要显式指定 HTTPS 实例地址。可将下列对象中的 `lab` 条目加入 `projects`，如需部署再将 `"lab": ["test"]` 加入 `targets`。

```json
{
  "lab": {
    "platform": "gitlab",
    "base": "https://gitlab.example.org",
    "repo": "group/repo",
    "workflow": ".gitlab-ci.yml",
    "read": "GL_READ_TOKEN",
    "write": "GL_DEPLOY_TOKEN"
  }
}
```

GitLab 查询令牌需要 `read_api`，部署令牌需要 `api` 和执行手动任务的权限。使用默认的 `.gitlab-ci.yml` 路径和隔离的 Runner。

仅接入可信测试仓库，保护默认分支和 CI 配置。平台上能直接触发任务的人员可以绕过本地审批，应同步限制其权限。请勿连接生产网络、生产密钥或特权 Runner。服务仅适用于可信单用户机器，审计记录使用服务进程的本地账户。妥善保护配置及数据库，令牌值不要写进 JSON、命令行参数、CI 脚本或 Git。

## API 速查

业务接口均要求请求头 `X-Agent-Key`。统一模型与 `CIProvider` 接口定义见 [app/models.py](app/models.py)。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/projects` | 已配置的仓库与部署环境 |
| GET | `/{project}/branches` | 分支名称和完整 SHA |
| GET | `/{project}/runs` | 最近 100 次运行，可用 `ref` 筛选分支 |
| GET | `/{project}/runs/{run_id}` | 运行详情和任务列表 |
| GET | `/{project}/runs/{run_id}/jobs/{job_id}/logs` | 脱敏日志末尾最多 60,000 个字符，或等待中、不可用状态 |
| GET | `/{project}/runs/{run_id}/diagnosis` | 包含原始证据的结构化报告 |
| POST | `/{project}/deployments/preview` | 生成部署预览 |
| POST | `/deployments/{key}/confirm` | 确认并触发部署 |
| GET | `/deployments/{key}` | 刷新部署结果，返回审计信息、运行链接和失败诊断 |

统一状态包括 `queued`、`running`、`success`、`failed`、`cancelled`、`skipped` 和 `unknown`。字段 `raw` 保留平台状态，例如 GitLab 等待手动执行的任务会保留 `manual`。

## 手动部署到 test

1. 调用部署预览接口，请求体为 `{"ref":"main","environment":"test"}`。这一步不会触发 CI。
2. 核对返回的仓库、分支、工作流、目标环境、预期操作和 `plan.branch.sha`。将返回的 `approval` 用作路径参数 `{key}`。
3. 在 **10 分钟内**调用确认接口，提交 `{"confirm":true,"sha":"替换为预览里的完整 SHA"}`。服务会重新核对分支最新提交及其 push 流水线，要求构建和测试均通过。分支和任务列表各最多扫描 1,000 条，缺少必要记录时会阻止操作。
4. 使用同一个 `{key}` 查询部署结果，直到任务结束。服务在查询时刷新状态，失败后自动进入诊断流程。

GitHub 从配置的默认分支触发工作流，构建和测试通过 `release_sha` 检出已确认的提交。平台显示的运行 SHA 属于工作流所在分支，部署目标 SHA 另存于审批记录。GitLab 会执行已确认流水线中的 `deploy-test` 手动任务。

模拟部署在 Runner 本机临时启动 HTTP 服务，读取并核对发布标识中的 SHA，随后关闭服务。整个过程不会留下长期运行的应用。

## 异常处理

| 现象 | 建议 |
|---|---|
| 401 或 403 | 检查本地密钥、平台令牌和授权范围 |
| 404 | 核对项目别名、运行编号和任务编号 |
| 409 | 检查审批是否过期、重复提交、分支变化或测试未通过 |
| 429 | 检查平台配额并等待限流解除 |
| 504、`unknown` 或长时间停留在 `submitting` | 先对照平台运行历史和本地审计记录确认请求是否已生效 |

**不要自动重试部署。** SQLite 在发出请求前以条件更新锁定审批，防止同一计划重复执行。数据库仅保存审批与运行元数据，不保存完整日志。

## 测试与验收

在已激活虚拟环境的仓库根目录执行以下命令。

```bash
bash ci/build.sh
bash ci/test.sh
RELEASE_SHA="$(git rev-parse HEAD)" python ci/smoke.py
```

默认测试通过 MockTransport 模拟两个平台的 API。真实只读验收需要一次成功运行和另一次故意让 pytest 断言失败的运行。配置只读令牌后，可使用本项目的历史记录复测。日志过期时请替换为新的运行编号和对应的成功提交 SHA。

```bash
LIVE_PROJECT=brandon LIVE_SUCCESS=52707460105 LIVE_FAILURE=52707465387 \
LIVE_SHA=486636ee3e2de7f7984d58afb07c16ae5a3bb042 python -m pytest -q tests/test_live.py
```

GitLab 接入后，将项目别名和编号换成对应的 GitLab 项目及流水线 ID。写入验收只在授权测试仓库执行，按预览、确认、查询的顺序完成一次部署，再验证重复确认返回 409，失败分支无法通过预览。
