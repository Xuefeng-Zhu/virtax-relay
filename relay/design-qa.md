# Relay 软件工厂 · 方案 1 验收

2026-12-30 本机 Chrome。下列路径以 `relay/output/relay-studio/` 为基准。截图与测试输出只保存在本机，未纳入源码发布。

## 画面对照

- 原稿为 `screens/option-1.png`，实现为 `screens/final/compare1487.png`。状态为 Atlas Owner 正在审阅 vercel/ms，B 已通过但尚未选中。原稿位图与实现截图均为 1487 × 1058 px。设计图按 1× 解释，浏览器窗口为 1487 × 1058 CSS px，DPR 1，无缩放或浏览器边框。
- `screens/final-comparison.png` 左为原稿，右为实际页面。`screens/review-detail.png` 对比双方同一位置的标题、标签页、通过状态、选择按钮、验收表和补丁。保留浅色侧栏、橙色选中线、白色审查区和绿色通过列。标题与表格分别使用本地 Geist 和 IBM Plex Mono。图标用矢量渲染。
- 角色、待办数量、实时测试和 diff 取自当前工作区。演示中没有虚构的已完成事项，行号与示例图片不同。保留 Templates 和 Evidence 入口。手机折叠导航，表格和代码在各自区域滚动。

## 迭代和复测

1. 初版 `screens/audit1/compare390.png` 和 `checks/audit1.log` 显示页面在 390 和 320 px 下分别超宽 64 和 134 px。限制列的最小宽度，收紧移动端间距，局部处理长表和代码。项目页运行计划改用更深的正文色。复测见 `screens/audit2/compare390.png`、`screens/audit2/projects1440.png` 和 `screens/comparison-pass2.png`。
2. 首页原来只计算普通任务。改为与审查队列共享最新版本的待办状态，区分加载失败、没有待办和已选择。复查 `screens/final/fleet1440.png`、`screens/final/approvals1440.png` 和实际审查详情。GitHub 入口的可访问名称与可见标题一致。
3. `checks/visual.log` 与 `screens/final/` 覆盖 43 个页面与宽度组合，含 320、390、900、1080、1180、1280、1440、1487 px。未发现整页横向溢出或页面异常。另见 `screens/factory2/01-landing-1440.png` 和 `screens/factory2/01-landing-390.png`。移动菜单 Escape 返回焦点，方向键切换标签，筛选和深链接可用。

## 组件与行为

- `web/src/ui.tsx` 提供按钮、页头、状态、空状态、验收表和检查结果。`ViewTabs.tsx` 基于 Radix Tabs，供首页和审查详情共用。`RelayRail.tsx` 提供工作区导航。`WorkIndex.tsx` 统一任务、授权和审查入口。八项 Vibe 5 Flash 实现任务的费用与状态摘要见 `checks/vibe.json`，未记录凭据或提示内容。
- 前端 122 项，相关后端 153 项。浏览器工作流分别通过工作流审查 55 项、项目 52 项、首次使用 35 项、操作员 21 项。另测 GitHub 目录和公开仓库的默认关闭路径。记录见 `checks/web4.log`、`checks/server2.log`、`checks/ws3.log`、`checks/factory2.log`、`checks/journey2.log`、`checks/operator2.log`。
- 在独立本地账本中验证失败分支不可选、版本重审、下载前需选中、断开后保留下载、角色和工作区隔离。离线核验 `screens/ws3/draft.zip` 通过三次补丁应用和 20 个附加用例。审查数据来自历史代码候选和本地进程的重新测试。未复测真实云主机、GitHub 在线读取、实时生成或发布。

final result: passed
