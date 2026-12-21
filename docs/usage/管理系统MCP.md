# 用 MCP 管理任务和查询资产

支持造车任务和日常项目。两类编号相互独立，例如造车任务 42 和日常项目 42 可以同时存在。操作时请说明类型。

在运行 AI 助手的电脑上启动 [MCP 服务](../../integrations/manager_mcp/server.py)。助手通过标准输入输出（stdio）调用它，它用你的账号访问管理系统，沿用网页的权限、操作记录和版本检查。服务不监听端口。每个用户单独运行一个进程。

## 接入

先在网页确认能登录，首次登录要完成改密。只连接你信任的 AI 客户端，查询结果会包含团队成员姓名和任务内容。

在仓库根目录用 Python 3.13 安装一次。本机已有这个虚拟环境时跳过。

```powershell
python -m venv integrations/manager_mcp/.venv
integrations/manager_mcp/.venv/Scripts/python.exe -m pip install -r integrations/manager_mcp/requirements.txt
```

在 MCP 客户端中添加 stdio 服务。以下为通用 JSON 示例，按实际仓库位置修改两个绝对路径。Linux 和 macOS 使用虚拟环境下的 `bin/python`。

```json
{
  "mcpServers": {
    "xtyf-manager": {
      "command": "F:/大学/巡天御风/xtyf-manager/integrations/manager_mcp/.venv/Scripts/python.exe",
      "args": ["-X", "utf8", "F:/大学/巡天御风/xtyf-manager/integrations/manager_mcp/server.py"],
      "env": {
        "XTYF_URL": "http://127.0.0.1:8520",
        "XTYF_ALLOW_WRITE": "1"
      }
    }
  }
}
```

- 通过客户端的私密变量设置向子进程传入 `XTYF_USERNAME` 和 `XTYF_PASSWORD`。不要把密码粘贴到对话或仓库。账号按实际工作需要分配权限。
- 示例连接本机已启动的管理系统。连接战队服务器时，填管理员确认的 HTTPS 根地址，不带路径。服务不跟随重定向。
- 删除 `XTYF_ALLOW_WRITE` 或设为 `0` 后重启连接，只会列出 12 个查询工具。设为 `1` 后共 20 个工具，建议在客户端开启写入前确认。这个开关只影响造车任务和日常项目。资产始终只读。
- 已接入旧版的用户请重启 MCP 连接。日常项目评论、按成员 ID 和详情筛选需要管理系统服务端同步更新，无需改数据库结构。
- 连接后试问“我参与的进行中任务有哪些？列出编号和截止日期”。能返回结果说明登录和查询成功。

## 造车任务和共用目录

| 工具 | 用途 |
| --- | --- |
| `task_catalog` | 查本人、成员、组别、项目 ID 和状态选项 |
| `list_tasks` | 按关键词、成员、项目、状态筛选，默认 20 条，最多 50 条，用 offset 翻页 |
| `get_task` | 查看详情和 version，默认展示最近 10 条日志，最多 100 条 |
| `create_task` | 创建任务，支持优先级、日期、负责人和参与人。指定参与人时必须有负责人 |
| `set_task_status` | 阻塞时填原因和下一步，解除时填处理结果。取消或重开需说明原因，重开还需填低于 100 的进度 |
| `update_task_progress` | 写入整数百分比和进度备注，达到 100 自动完成 |
| `comment_task` | 在任务日志追加评论，不发到讨论区。已完成或已取消的任务需先重开 |

例如“把任务 42 的进度改为 65%，备注装配完成”，助手应先查询任务 42，核对标题，再用查到的 version 登记进度。每次修改后使用最新版本。单独评论不会递增任务版本。

## 日常项目

| 工具 | 用途 |
| --- | --- |
| `list_daily_projects` | 按标题或详情、状态和负责人筛选，`mine=true` 查本人负责的项目，每页 20 条 |
| `get_daily_project` | 查项目版本、组版本、各组负责人和最新进度，默认显示最近 10 条修改记录和评论，最多 50 条 |
| `daily_group_history` | 查单组进度历史和备注，下一页将返回的 `next_before` 传给 `before` |
| `create_daily_project` | 创建项目，至少启用一个组，每组至少指定一名负责人 |
| `set_daily_status` | 改状态、登记和解除阻塞、取消或重开。手动完成会将所有启用组设为 100% |
| `update_daily_progress` | 只更新指定组的整数进度和备注，所有启用组达到 100% 后自动完成 |
| `comment_daily_project` | 追加评论，可在网页的“任务修改记录”查看，不改版本和进度 |

例如“把日常项目 42 的电控组进度改为 65%，备注电源测试通过”。

1. 先用 `get_daily_project` 核对项目和电控组，取项目的 `version`、该组的 `stage` 和组版本。以项目返回的标识为准。
2. 调用 `update_daily_progress`，把项目版本填入 `version`，组版本填入 `group_version`。其他组不受影响。项目总进度按启用组平均计算。
3. 再次修改时使用最新版本。仅组进度变化时，项目版本可以保持不变。

新建项目时用 `task_catalog` 查 `daily_stages` 和成员编号。例如 `groups={"group-5":[2,3]}` 表示专业组 5 由成员 2、3 负责。历史组标识有 `mechanical`（机械）、`electrical`（电控）和 `vision`（视觉）。

普通负责人只能更新自己负责的组，可登记阻塞、解除阻塞、取消和重开。阻塞时填原因和下一步，解除时填处理结果。取消或重开要在 `note` 说明原因。重开选“进行中”，传全部 `group_versions` 和至少一组实际进度，例如 `reopen_progress={"vision":80}`。普通负责人只能重开自己负责的组。管理人员手动完成前也需核对并提交全部组版本。

管理人员、创建者和启用组负责人可以评论。已结束项目须先重开才能评论。

遇到 403 检查账号权限，遇到 409 重新读取并核对变更。连接中断时先看列表和日志，避免重复创建或评论。

## 资产查询

资产工具只读取当前账号有权查看的内容。即使使用管理员账号并开启任务写入，也不能通过 MCP 借出设备、归还物品、消耗库存、编辑资产或冲销流水。请在管理系统网页完成这些登记。

| 工具 | 用途 |
| --- | --- |
| `asset_catalog` | 获取校区 ID、分类名称和当前成员编号 |
| `list_assets` | 按关键词、校区和分类查询库存。用 `view` 筛选设备、计数耗材、状态耗材或待关注物品 |
| `get_asset` | 按物品编号查看规格、供应商编码和各校区库存 |
| `list_asset_units` | 按物品、校区、保管人或在册状态查单件编号、序列号、位置和设备状况 |
| `list_asset_loans` | 默认查询本人未还资产，`mine=false` 查全部。单件设备和数量借单分别用 `unit_page`、`quantity_page` 翻页 |
| `list_asset_events` | 查借用、归还和消耗历史，支持按物品、校区和单件编号筛选。传 `mine=true` 只查本人的记录 |

可以直接问以下问题。

- “我还有哪些设备没还？”查看单件设备清单及数量借单的 `outstanding`。待接收的交接不算接收人已借用。
- “这个校区还有几台电机能借？”查 `lendable`，在库数 `available` 包含待检或故障设备。
- “这件设备谁借过、何时归还？”用单件编号 `unit_id` 查 `activity=borrow` 和 `activity=return`。代还时，`actor_id` 是操作人，`member_id` 是原保管人。
- “螺丝消耗了多少？”用 `get_asset` 查各校区净消耗 `consumed`，用 `activity=consume` 查明细。已冲销的记录标有 `corrected=true`，汇总时跳过。状态耗材只显示供应状态。

未还单件筛选和流水分类需要更新服务端的查询接口。旧服务端不支持时，工具会提示更新，避免把全部库存当成未还资产。无需新增数据库表。

## 开发验证

在独立测试环境中同时安装根目录 `requirements-dev.txt` 和 [MCP 依赖](../../integrations/manager_mcp/requirements.txt)，从仓库根目录执行以下命令。测试使用临时数据库、回环端口和真实 MCP 子进程。

```text
python -m unittest integrations.manager_mcp.test_server -v
```
