# 用 MCP 管理任务

当前接入任务中心的造车任务。日常项目使用另一套接口，未接入本版。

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
- 删除 `XTYF_ALLOW_WRITE` 或设为 `0` 后重启连接，只会列出三个查询工具。设为 `1` 时建议在客户端开启写入前确认。
- 连接后试问“我参与的进行中任务有哪些？列出编号和截止日期”。能返回结果说明登录和查询成功。

## 工具与用法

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

遇到 403 检查账号权限，遇到 409 重新读取任务并核对变更。连接中断时先看任务列表和日志，避免重复创建或评论。查询复用网页的完整任务看板接口，在本地筛选和分页。

## 开发验证

在独立测试环境中同时安装根目录 `requirements-dev.txt` 和 [MCP 依赖](../../integrations/manager_mcp/requirements.txt)，从仓库根目录执行以下命令。测试使用临时数据库、回环端口和真实 MCP 子进程。

```text
python -m unittest integrations.manager_mcp.test_server -v
```
