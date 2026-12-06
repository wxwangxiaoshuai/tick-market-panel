# UI / UX 审查报告：期货三源协同 — 设置 → 数据源（Feature 998）

> Feature：`998-futures-data-sources` | 首评：2026-12-06 15:15 | 复测：2026-12-06 15:21 | 评审模式：真实浏览器实测（1440×900 + 390×844）+ 源码根因核验

[返回需求简报](../BRIEF.md) · [查看 PRD](../spec/PRD.md) · [查看代码评审](code_review.md)

---

## 1. 总体结论

- **复测结论（第 2 轮 + P2 收口）**：**建议交付（全部 P0 / P1 / P2 发现已清零关闭）**
- **复测核验结果（2026-12-06 15:21–15:24）**：
  - 首轮全部 **2 项 P1（P1-1、P1-2）** 与 **3 项 P2（P2-1、P2-2、P2-3）** 均已完成修复与验证：
    - **[P1-1 已关闭]**：`390×844` 窄屏下，标题 `期货离线历史数据导入`、副标 `CSV / Parquet · 两阶段原子写入` 与 3 个 Stepper 胶囊均保持完整不折字；Step 2 `交易日范围` 按完整 ISO 日期自然分行（`2026-10-12 ~` / `2026-10-12`），全页零横向溢出（`scrollWidth === 390`）。
    - **[P1-2 已关闭]**：`1440×900` 桌面端 Step 1 在 `期货日K` 下呈等宽 2 列铺满（各 `448px`，总宽 `908px`），切换 `期货分钟K` 自动切为等宽 3 列（各 `294.67px`），无不对称留白。
    - **[P2-1 已关闭]**：[DataSources.tsx:213-217](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/DataSources.tsx#L213-L217) 已改为客观边界文案「当前仅保存路由配置，盘中/夜盘实时行情订阅暂未开放」。
    - **[P2-2 已关闭]**：[DataSources.tsx:1275-1281, 1368-1371](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/DataSources.tsx#L1275-L1281) 纯期货插件详情能力适配表仅展示 4 项期货能力，不再夹杂 7 行无关 A 股能力。
    - **[P2-3 已关闭]**：[DataSources.tsx:1331](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/DataSources.tsx#L1331) 已补充 `key={plugin.name}`。
- **核心判断**：桌面与窄屏视觉秩序、交互流畅度、状态反馈与响应式表现均达到交付标准。

---

## 2. 审查范围与证据边界

- **审查对象**：
  - 运行地址：`http://127.0.0.1:18765/settings?tab=data-sources`（使用隔离 `DATA_DIR` 启动后端并托管最新 `frontend/dist`）
  - 关联源码：[DataSources.tsx](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/DataSources.tsx)、[FuturesOfflineImportCard.tsx](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/FuturesOfflineImportCard.tsx)
- **参考规范**：
  - 项目基线：[PROTOTYPE_BASELINE.md](file:///d:/dev/tick-market-panel/mai-specs/_ui/PROTOTYPE_BASELINE.md)、[PRD.md §5 / §8](../spec/PRD.md)、`CONTRIBUTING.md §7`
  - 通用审查维度：`my-review-ux/references/review-dimensions.md`
- **审查模式**：**浏览器实测**（标准桌面 `1440×900` 与窄屏移动端 `390×844`；`html` / `body` / `main` 均无横向溢出 `scrollWidth === 390`）。
- **覆盖路径与状态**：
  - 「能力路由」双分组（「A股 / 权益能力（7）」与「中国期货能力（4）」）、「未配置」/「能力不可用」态与能力层中立校验；
  - 「数据源」网格切换至 **天勤量化 (TqSdk 免费版)**（表单必填禁用态、密码显隐切换、空依赖探测失败红条）与 **AkShare 期货**（依赖状态与「检测可用性」按钮 Toast 反馈）；
  - 「期货离线历史数据导入」完整 3 步路径（切换 `期货分钟K` 显隐周期下拉、上传 `sample_rb_daily.csv` 触发 `inspect` 进入 Step 2、核对缺列告警与 7 列预览表、点击「确认导入」进入 Step 3 并「继续导入」重置）。
- **未覆盖与限制**：
  - 亮色主题（`:root`）与已登录有效 TqSdk 凭据后的「脱敏回显 + 清除凭据」态、以及「已配置但源不可用」期货能力卡态因测试环境未装 `tqsdk`/`akshare` 未实测；
  - 离线导入预检报错拦截态（`can_apply = false`）仅在单测覆盖，本次浏览器未上传坏行样本复测。

---

## 3. 关键发现（按 P0 → P1 → P2 排序）

### P0（阻断体验）

无。

### P1（重要体验/视觉瑕疵）

#### [P1-1 已关闭] 窄屏（390px）下「期货离线历史数据导入」标题、3 步 Stepper 与交易日范围出现断词折行

- **类别**：响应式 / 视觉美观
- **位置与证据**：`390×844` 实测 `/settings?tab=data-sources` 底部「期货离线历史数据导入」卡：
  - 卡片标题与副标互相挤压，折为 `期货离线历史数据导 / 入` 与 `CSV / Parquet · 两阶段原子写 / 入`；
  - 3 步 Stepper 挤在单行内被等宽压缩，出现 `1. 选择文件与类 / 型`、`2. 预览与映射确 / 认`、`3. 导入结 / 果`；
  - Step 2 摘要卡 `交易日范围` 于日期中间折行（`2026-10-12 ~ 2026- / 10-12`）。
  - 关联源码：[FuturesOfflineImportCard.tsx:199-203](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/FuturesOfflineImportCard.tsx#L199-L203)、[L220-L239](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/FuturesOfflineImportCard.tsx#L220-L239)、[L358-L362](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/FuturesOfflineImportCard.tsx#L358-L362)。
- **问题与影响**：窄屏下中文词尾与 ISO 日期被硬切断，明显拉低界面精致度与可读性，不符合 `NFR-04` 窄屏无错位截断要求。
- **最小改进方案**：
  1. 标题容器改为 `flex flex-wrap items-center gap-x-2.5 gap-y-1 min-w-0`，`h2` 加 `whitespace-nowrap`；
  2. Stepper 容器加 `flex-wrap`，步骤胶囊加 `whitespace-nowrap`；
  3. Step 2 `交易日范围` 拆为两个 `whitespace-nowrap` 日期 span 并以 `flex flex-wrap items-center gap-x-1` 包裹，窄屏在 `~` 处自然折行而非切断年份。
- **是否阻断**：否（建议合并前顺带修复）。

#### [P1-2 已关闭] 桌面端 Step 1 选择「期货日K / 主连换月表」时顶部表单右侧留出 1/3 空白

- **类别**：视觉美观 / 排版对齐
- **位置与证据**：`1440×900` 实测截图可见，仅渲染「数据类型」与「格式预设」两项下拉框，但外层固定为 3 列网格，右侧整列悬空，与下方全宽拖拽区视觉不对称。关联源码：[FuturesOfflineImportCard.tsx:251](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/FuturesOfflineImportCard.tsx#L251)（`grid grid-cols-1 sm:grid-cols-3 gap-3`）。
- **问题与影响**：作为默认初始态（`datasetType === 'daily'`）进入即见 1/3 空洞，像缺失了一个控件。
- **最小改进方案**：改为 `datasetType === 'minute' ? 'sm:grid-cols-3' : 'sm:grid-cols-2'`，使 2 列与 3 列状态均与下方上传区左右齐平。
- **是否阻断**：否（建议合并前顺带修复）。

### P2（锦上添花）

#### [P2-1 已关闭] `futures_realtime` 能力卡提示含内部阶段词「将于后续看盘阶段启用」

- **类别**：产品文案
- **位置与证据**：[DataSources.tsx:213-217](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/DataSources.tsx#L213-L217)（`盘中/夜盘实时轮询将于后续看盘阶段启用`）。
- **问题与影响**：虽来自 PRD `FR-08` 要求，但“后续看盘阶段”偏内部开发里程碑口吻；改为面向用户的客观能力边界说明（如「当前仅保存路由配置，盘中/夜盘实时行情订阅暂未开放」）更贴近生产级文案。
- **是否阻断**：否。

#### [P2-2 已关闭] 期货插件详情右侧能力适配表先展示 7 行全为 `—` 的 A 股能力

- **类别**：视觉美观 / 信息聚焦
- **位置与证据**：`1440×900` 与 `390×844` 实测「天勤量化」与「AkShare 期货」详情面板，右侧 11 行能力表前 7 行均为不相关的 A 股能力（全为 `—`），目标期货能力排在最底部。关联源码：[DataSources.tsx:1272-1365](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/DataSources.tsx#L1272-L1365)（`PluginDetail`）。
- **最小改进方案**：对仅声明单一市场能力的插件，将已声明能力置顶或仅展示同市场能力行，减少视觉噪音与窄屏无效滚动。
- **是否阻断**：否。

#### [P2-3 已关闭] `PluginCredentialsConfig` 建议补充 `key={plugin.name}`

- **类别**：交互路径 / 表单隔离
- **位置与证据**：[DataSources.tsx:1325](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/DataSources.tsx#L1325)。当前仅 `tqsdk` 使用多字段凭据表单；补充 `key={plugin.name}` 可避免未来接入第二个多字段凭据插件时切换卡片残留草稿与错误提示态。
- **是否阻断**：否。

> 宿主既有观察（非 Feature 998 引入）：`390×844` 滚动页面时，宿主全局左上角固定悬浮按钮（`打开菜单`）会压住滚动卡片左上角内容，属公共 `Layout` 既有问题，不在本需求范围内。

---

## 4. 亮点与可保持项

1. **能力路由双分组清晰中立**：`A股 / 权益能力（7）` 与 `中国期货能力（4）` 视觉分隔自然，能力路由区 0 处 TickFlow 套餐词泄漏，「未配置」与「能力不可用」语义区分直观。
2. **先探后存反馈诚实明确**：TqSdk 凭据表单必填未齐时自动禁用主按钮，点击「保存并检测」探测失败后以高对比度红条写明原因并明确提示「凭据未保存」，不清空用户已填内容。
3. **离线导入 3 步闭环顺畅**：上传 `sample_rb_daily.csv` 一次走通 `inspect → preview → apply → reset`，缺列告警、归一化代码预览（`RB2610.SHFE` / `MA2609.CZCE`）与写入分区统计展示清晰，窄屏下 7 列预览表保持容器内局部横向滚动而不撑破整页。

---

## 5. 待实测事项

- 如需全态覆盖，建议在安装 `tqsdk` / `akshare` 依赖的本地环境中，补充走查亮色主题、TqSdk 凭据保存成功后的脱敏回显与「清除凭据」、以及离线导入坏行拦截态（`can_apply = false`）的错误行展示。
