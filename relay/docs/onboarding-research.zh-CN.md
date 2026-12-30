# 从一台 VM 到首个可验证任务

以下比较依据九家产品的公开官方文档，未注册账号或实际部署。以下记录了设计取舍、已实现的首次使用路径和后续验收标准。用户带来的是可运行 Virtax 的主机，已有 VM 的磁盘和运行中进程不在导入范围内。

## 九种接入体验

| 产品 | 用户操作与完成信号 | Relay 的取舍 |
| --- | --- | --- |
| [GitHub Actions](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/add-runners) | 在仓库或组织选系统、架构，在目标机按指令用一小时有效的令牌注册。终端监听任务，网页显示 [Idle](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/monitor-and-troubleshoot)。 | 每条命令标出执行位置和成功信号，区分离线与空闲。 |
| [GitLab Runner](https://docs.gitlab.com/ci/runners/runners_scope/) | 先选项目、组或实例范围及任务标签，再到主机注册。认证令牌限时展示，注册后保存在主机。[verify](https://docs.gitlab.com/runner/commands/#gitlab-runner-verify) 只能确认连通。 | 分开显示从未连接、失联和可调度。用指定节点完成首单来验收。 |
| [Coolify](https://coolify.io/docs/core/infrastructure/servers/add-server) | 在主机授权公钥，网页填写地址、选择私钥并验证。验证可能安装 Docker 或重启服务。 | 借鉴逐项检查和复查入口。Relay 的只读检查不应收集私钥或改动主机。 |
| [Azure Arc](https://learn.microsoft.com/en-us/azure/azure-arc/servers/onboard-portal) | 选择资源组、系统和连接方式，核对摘要，下载脚本到目标机安装代理，回门户确认连接。 | 在浏览器和主机之间切换时保留步骤。特权安装由主机管理员另行处理。 |
| [Portainer Edge Agent](https://docs.portainer.io/advanced/edge-agent) | 命名环境，确认服务地址，在远端部署专属代理。代理主动轮询，按需建立隧道。 | 显示最近联系时间和连接方向。当前沿用私有转发，不引入通用远程管理。 |
| [Northflank BYOK](https://northflank.com/docs/v1/application/bring-your-own-cloud/import-an-existing-cluster-byok) | 上传管理员级集群配置，检测存储、映射节点池，安装组件后进入 Ready。基础设施仍由用户负责。 | 借鉴显式资源选择和责任说明。只允许用户选中的工作机接单，不接收集群管理员凭据。 |
| [Daytona BYOC](https://www.daytona.io/docs/bring-your-own-compute) | 将自有运行节点挂到自定义区域，区域与任务分别管理。 | Compute 展示节点、授权和容量。任务记录单独保留。 |
| [E2B](https://docs.e2b.dev/changelog) | 无沙箱时给出创建首个沙箱的引导。[BYOC](https://e2b.dev/byoc) 说明了快照和日志的数据边界。 | 空工作区直接展示可做的下一步，先说明实际运行位置。 |
| [Docker Desktop Builds](https://docs.docker.com/desktop/use-desktop/builds/) | 分开查看运行中的构建和历史记录，点进单次构建查看详情。 | 历史 AWS 记录可读且无法用于派单。选定文件、可选审批与释放资源分别显示。 |

## Relay 首次使用

从 `./demo --cloud --port 8744` 进入。首次访问展示三条路径。真实工作负载需要先接入并授权算力。样例可直接进入 Atlas，历史证据无需接入。

- **Set up a VM** 打开准备指南。主机管理员自行安装 Virtax 并建立私有连接。只有单独启动所有者网关，才具备读取真实工作机的能力。单节点与双节点共享存储需要不同拓扑。
- **Try sample** 进入模拟工作区，按[首个文件流程](cloud.md#first-file)选择节点并授权。首个任务只需核对任务和池。用户重新打开页面时，后端记录决定下一步。连接、许可、空闲容量分别判断。
- **Explore recorded runs** 查看以往实测数据。历史节点不能被选中。新的本机浏览器验收只使用模拟工作机。

完成标准是用户能下载与所选分支哈希一致的文件，知道哪些资源仍在运行，并能主动释放。未实现自动安装、主机主动注册、托管登录或自动关闭云主机。

## 建议旅程与验收

1. **浏览器选场景。** 询问用户有裸 Linux 主机还是已安装 Virtax 的环境。单机首单和双机共享存储恢复分开说明。标明本地模拟、历史记录和实时连接。
2. **主机做检查。** 从 Relay 目录按[兼容性说明](compute-check.md)运行只读检查。列出内核、KVM、模块及控制服务各自的结果、修复责任人和复查方式。缺少模块时停在准备阶段。
3. **本机建立连接。** 按[私有连接说明](fleet-links.md)核验主机身份并建立转发。页面显示目标节点和检查时间。连通后仍需所有者确认节点、用途和额度，确认前不得创建客户机。
4. **运行首单。** 用户主动提交一个固定测试。显示运行 ID、实际落点、测试结果和可核对的文件摘要。断线后保留最后状态，过期授权需重新确认，结果不明时先查原任务。
5. **退出并核账。** 分别确认停止派单、释放客户机和 Point、解除授权。单列云主机及磁盘的回收责任，提醒用户关闭网页不会停止云计费。
