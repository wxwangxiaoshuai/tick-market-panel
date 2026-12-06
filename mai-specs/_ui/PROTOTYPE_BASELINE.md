# 项目静态原型基线（Tick Stock Panel）

- **公共样式**：`mai-specs/_ui/base.css`；Feature 原型置于 `mai-specs/NNN-<slug>/spec/prototype/index.html`，通过 `<link rel="stylesheet" href="../../../_ui/base.css">` 引入（单文件外发时内联）。
- **已核验宿主参考**：
  - Token / 主题：`frontend/src/index.css`（`html.dark` 为默认暗色，`:root` 为亮色；主色 `--accent` `#3B82F6`，红涨 `--bull`，绿跌 `--bear`，警告 `--warning`，报错 `--danger`，等宽数字 `.mono`）
  - 设置页外壳：`frontend/src/pages/Settings.tsx`（顶部 `PageHeader` + 左侧竖向 Tab 导航 + 右侧主区）
  - 代表性页面：`frontend/src/pages/settings/DataSources.tsx`（能力路由卡、插件先探后存凭据区）、`frontend/src/pages/settings/ImportCenter.tsx`（三步导入 Stepper：`选择文件 → 预览确认 → 处理结果`）

## 复用骨架片段

```html
<!doctype html>
<html lang="zh-CN" class="dark">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>原型标题 — Tick Stock Panel</title>
  <link rel="stylesheet" href="../../../_ui/base.css" />
</head>
<body>
  <header class="tsp-header"><h1>设置</h1><p>副标题</p></header>
  <div class="tsp-settings-wrap">
    <nav class="tsp-settings-nav" aria-label="设置分类">
      <button class="tsp-nav-item active">数据源</button>
    </nav>
    <main class="tsp-settings-main"><!-- 业务卡片 --></main>
  </div>
  <div class="proto-bar" role="region" aria-label="原型状态切换">
    <span class="proto-bar-tag">静态原型</span>
    <button class="proto-btn active" data-state="default">默认态</button>
  </div>
</body>
</html>
```

## 减法守则与宿主术语

- 严禁渐变 Hero 横幅、毛玻璃发光、Emoji 装饰、凑数 KPI 卡及“欢迎使用”式废话；仅保留非显而易见的格式边界、免费版限制与不可逆操作约束。
- 按钮使用「动词 + 对象」（如「保存并检测」「开始预检」「确认导入」「恢复默认」）；错误提示写明原因与恢复动作。
- 能力层中立：通用能力路由卡不出现 TickFlow 套餐/档位词，仅展示提供方名称与可用态。
- 期货代码统一内部格式（如 `RB2610.SHFE`、`MA2609.CZCE`、`RB888.SHFE`），成交量/持仓量单位为「手」。
