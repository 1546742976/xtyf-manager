# 巡天御风管理系统

面向 RoboMaster 战队的内部管理工作台，基于 **Flask + SQLite + 原生 HTML/CSS/JavaScript**，包含任务协作、成员与组别管理、资金台账、发票归档及本地话题协作。

> **代码状态与线上状态不同**：本文说明仓库 `main` 分支已经实现的功能，不代表生产服务器已部署同一提交。生产版本应由维护者核对部署记录；本仓库不会自动升级线上数据库。

推荐使用 **[HTTPS 网页](https://manager.skywalker-rm.online/)**。可在 Chrome / Edge 安装为 PWA，或在 iOS Safari 添加到主屏幕。支持本机草稿、断网扫码和离线收藏。旧 Windows / Linux / Android 客户端继续保留。见[网页与 PWA 使用说明](docs/usage/网页与PWA.md)和[迁移、部署与回滚](docs/technical/PWA迁移与运维.md)。

支持通过 [MCP 连接 AI 助手](docs/usage/管理系统MCP.md)查询造车任务、日常项目和成员。开启写入后，两类事项都能创建、修改状态、登记进度和发表评论。日常项目按组跟踪进度。

MCP 通过无头 Chromium 登录，每位用户独立连接并沿用本人权限。资产、资金和发票始终只读，可查询库存、借还和消耗记录、资金流水、报销进度及发票信息。实际登记、审核和付款仍在网页完成。

## 快速开始

需要 Python 3.13（CI 验证版本；其他 Python 版本以实际兼容性为准）。

    python -m venv .venv
    # Linux/macOS
    source .venv/bin/activate
    # Windows PowerShell: .venv\Scripts\Activate.ps1
    python -m pip install -r requirements.txt
    python app.py

访问 **http://127.0.0.1:8520**（可通过 `PORT` 修改本地端口）。首次创建空库时会创建 `admin` 账户：使用 `PROGRESS_INITIAL_ADMIN_PASSWORD` 指定独立初始密码，或者从仅当前系统账户可读写的 `initial-admin-password.txt` 获取随机初始凭据（可用 `PROGRESS_INITIAL_CREDENTIALS_PATH` 指定路径）。首次登录必须改密，交付并改密后应删除该文件。已有数据库和账户不会因此重置。

Windows 双击 **`start.bat`** 可同时启动 HTTP 服务和手机扫码用的 HTTPS 入口，默认端口分别为 `8520`、`8521`。启动器自动选择物理网卡的局域网 IPv4，也可运行 `start.bat --ip <电脑局域网IPv4>` 显式指定。手机首次使用需按[资产管理的手机扫码设置](docs/usage/资产管理.md#手机通过局域网调试摄像头)安装本地公开证书。在启动窗口按 `Ctrl+C` 会同时停止两处入口，原有数据库环境变量继续生效。若 HTTP 服务已由其他终端启动，则只运行 `python deploy/local_https.py --ip <电脑局域网IPv4>` 添加 HTTPS 入口，不再重复运行 `start.bat`。

**不要将真实 `data.db`、`data/`、`secret.key`、发票或成员密码提交至 Git。**

## 已实现功能（以 main 源码为准）

| 工作区 | 主要能力 | 页面 |
| --- | --- | --- |
| 工作台 / 任务中心 | 任务统计、按人/状态/树展示、筛选搜索、CSV 导出 | `/`、`/tasks` |
| 任务管理 | 一个总负责人和多个参与者；任务树、前置依赖、版本冲突、字段修订与撤销、受控截图上传、逻辑删除 | `/manage` |
| 成员管理 | 新建/导入、资料编辑、角色、停用与恢复、随机初始密码、两套组别字典 | `/members` |
| 账户设置 | 修改自己的用户名、专业组、造车组别和密码；真实姓名由管理员维护 | `/account` |
| 资金台账 | 收支、统计、CSV、受授权的审核人审批 | `/funds/` |
| 发票中心 | PDF 上传/确认、归属控制、查重、报销状态、归档、统计与导出 | `/invoices/` |
| 权限与审计 | 管理员按成员 ID 配置资金审核/发票管理权限，分页查看业务操作记录 | `/admin/security` |
| 协作 | 本地话题、回复、任意格式附件、撤回及未读提醒 | `/discussions` |

**组别定义**：专业组（如视觉、电控、机械、硬件、宣传、运营）表示人员技能；造车组别（如步兵、哨兵、重装、飞镖，以及自定义细分）表示实际任务归属。成员可同时属于多个专业组和多个造车组别；**每个任务只选一个造车组别**，不自动继承负责人专业组。

## 项目布局

    app.py               Flask 应用、登录、页面及基础成员接口
    common.py            SQLite 请求连接、会话和权限
    modules/             任务、字典、资料、资金、发票与附件模块
    templates/           服务器端页面模板
    static/              各工作区样式和原生 JavaScript
    deploy/              树莓派部署、备份、systemd 模板及演练
    tests/               unittest 回归测试
    docs/usage/          面向成员和管理员的操作手册
    docs/technical/      架构、开发、配置、运维与恢复

## 验证

2026-10-14 修复增加资金审核版本校验、发票安全事件及元数据校验/保留、草稿选择保留、Windows 连接关闭和只读历史诊断。实现及验收边界见[全项目审查修复](docs/technical/全项目审查修复.md)。资金审核旧页面必须刷新，旧脚本必须携带记录 `version`。

邮件服务首次部署与后续升级均自动安装 systemd 模板与共享环境配置，默认不启用发信；在服务器设置 `/etc/xtyf-manager/mail.env` 后自行启用邮件 timer，见[邮件服务配置](docs/technical/日常项目与邮件服务.md)。

本仓库使用 GitHub Actions 在指向 `main` 的 PR 创建或更新时自动执行
Python 单元/API 回归测试、前端 JavaScript 单元测试、语法检查与分支覆盖率统计。
覆盖率报告见 Actions Summary 和 python-coverage Artifact。

    python -m pip install -r requirements-dev.txt
    coverage run --branch --source=app,common,modules,deploy -m unittest discover -s tests -v
    coverage report -m
    node --test tests/js/*.test.cjs

测试使用隔离的临时 SQLite 与文件目录，不会读写生产数据。
完整功能覆盖矩阵、运行命令与不包括的浏览器 E2E 范围，见
[测试与 GitHub Actions](docs/technical/测试与CI.md)。

## 更新公告与发布日志

登录后的顶部显示“网站已更新”公告，点击可进入 `/updates` 时间轴查看构建时缓存的最近 200 条 Git Commit 记录；成员也可通过侧栏随时打开更新日志。公告按用户和浏览器记录已读的部署 commit，并在页面保持打开时每分钟检查一次新版本。服务器无须访问 GitHub 或保留 `.git`；当发布包由 `deploy/package_release.py` 生成时自动写入 `site-release.json`。更多信息见 [更新公告与发布日志](docs/technical/更新公告与发布日志.md)。

## 部署与数据安全

已有服务器升级可使用无参数流程：本地运行 `python deploy/package_release.py` 打包当前 commit，手动上传并解压后，在服务器解压目录运行 `sudo python3 deploy/update_release.py`。更新脚本会停服备份、在副本上迁移、切换部署并检查启动；失败时尝试恢复旧运行目录。详见[打包与服务器更新](docs/technical/打包与服务器更新.md)。

现有部署脚本适用于树莓派 systemd + Gunicorn，`deploy/deploy.sh` 从源码目录同步至运行目录，默认 **1 worker / 8 threads**。发票任务保存到主库，文件读改写使用同机跨进程锁；`deploy/gunicorn.conf.py` 在 worker 启动后接续队列。默认 worker 数量保持不变，多进程上线仍须验收。

`deploy/backup.sh` 可以分别备份进度库、资金库，并在周日打包发票，但**不包含任务截图和密钥组成的同一恢复点**。生产升级之前应暂停写入，对所有数据库、附件、发票和密钥制作一致性备份并先演练恢复。详见[发布检查与数据恢复](docs/technical/发布检查与数据恢复.md)。

后端 Gunicorn 可继续使用内部 HTTP；正式浏览器入口推荐同源 HTTPS。手机摄像头本地调试可使用上述 HTTPS 入口。生产证书、入口跳转、代理及 Secure Cookie 需由部署方验收，本地调试代理不承担生产部署。

## 文档导航

从 **[文档中心](docs/README.md)** 开始。

- [成员使用手册](docs/usage/成员使用手册.md) · [管理员操作手册](docs/usage/管理员操作手册.md)
- [系统架构](docs/technical/系统架构与技术说明.md) · [源码导读](docs/technical/source-guide.md) · [开发指南](docs/technical/开发与优化指南.md)
- [配置与权限参考](docs/technical/配置与权限参考.md) · [服务器运维](docs/technical/服务器运维手册.md) · [发布检查与数据恢复](docs/technical/发布检查与数据恢复.md)
- [Windows / Android / Linux 客户端与版本交付](clients/README.md)：先确认是否生成安装包及目标版本号，再通过 `python clients/release.py` 生成 Windows EXE、Android APK、Ubuntu 22.04 ARM64 DEB、Fedora 44/45 共用 x86_64 RPM，四个产物全部成功后才清理旧安装包。
- [当前待办](TODO.md) · [设计规范](DESIGN.md)

详细实现与数据迁移行为以当前代码和测试为准，历史重构记录不再作为现行功能说明。


### 任务进度、依赖图与本地协作

任务中心支持百分比进度、备注和图片历史及前置依赖图。协作页提供团队内部话题、回复和文件，不再连接 GitHub。参见 [本地协作](docs/technical/本地协作.md)。

本轮全项目修复、隔离验证与回滚边界见 [2026-10-22 审查修复记录](docs/technical/全项目审查修复-2026-10-22.md)。依赖升级须同步修改 `requirements*.txt` 的固定版本并重新验证；部署不另行安装未固定的 Gunicorn。

## 冒险家协会

网页统一从 `/login` 登录。超级管理员在「权限与审计」中为内部成员或项管勾选「协会管理」并保存后，对方可从「团队协作 → 冒险家协会」进入管理页。超级管理员自动拥有全部权限。外部账号仅能使用酒馆。

协会数据默认保存在 Manager 主数据库旁的 `data/association/guild.sqlite3`，也可以用 `ASSOCIATION_DATA_DIR` 指定目录。从独立版迁入时，先停止旧服务，备份旧数据库，再把备份恢复到新目录后启动 Manager。协会账号、现有委托、交付材料与兑换记录都在这个数据库内。审核通过时固定该成员实发的铜币。首次升级会优先按可匹配的审核通过记录回填，缺少可匹配记录的旧结案按升级时该委托的赏金固定。后续调整赏金只影响尚未结算的交付。
