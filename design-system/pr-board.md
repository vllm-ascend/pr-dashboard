---
name: pr-board
---

# PR 评审看板设计系统

以 Vercel 的中性灰阶为底（design 技能内置 `vercel` 系统的裁剪），加四个仅用于状态点的语义色。字体不加载外部字库，用系统字体栈。

## Colors

| Token | Value | Use |
|---|---|---|
| `--bg` | `#ffffff` | 页面底色、表格单元格底色 |
| `--surface` | `#fafafa` | 表头、悬停行、骨架屏、提示条底色 |
| `--fg` | `#171717` | 主文字、标题、强调数字、柱状图主色 |
| `--fg-2` | `#4d4d4d` | 次要文字、未激活控件文字 |
| `--fg-3` | `#666666` | 说明文字、坐标轴、占位性数值 |
| `--fg-disabled` | `#808080` | 禁用与占位符，不用于需要阅读的文字 |
| `--border` | `#ebebeb` | 分隔线、描边、条形图底槽 |
| `--accent` | `#0072f5` | 唯一强调色：当前标签下划线 |
| `--focus` | `hsla(212, 100%, 48%, 1)` | 键盘焦点环 |
| `--success` | `#1a7f37` | 状态点：待合并；流量图：合并 |
| `--warn` | `#9a6700` | 状态点：等 owner 审（待首审、已审未批） |
| `--danger` | `#cf222e` | 状态点：CI 未过；过期提示点 |
| `--info` | `#0068d6` | 状态点：CI 环节（待触发、进行中） |
| `--badge-bg` | `#ebf5ff` | “maintainer”身份标签底色 |
| `--badge-fg` | `#0068d6` | “maintainer”身份标签文字 |
| `--shadow-border` | `rgba(0, 0, 0, 0.08)` | 阴影描边 |

## Fonts

| Token | Value | Use |
|---|---|---|
| `--font-sans` | `"Helvetica Neue", -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif` | 全部界面文字与正文 |
| `--font-mono` | `ui-monospace, "SF Mono", SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace` | GitHub 账号、PR 号、文件路径、标签名 |

## Spacing

| Token | Value | Use |
|---|---|---|
| `--s-0` | `1px` | 发丝线、标签内边距 |
| `--s-1` | `2px` | 段间细缝 |
| `--s-2` | `4px` | 紧凑间距 |
| `--s-3` | `6px` | 标签与芯片内边距 |
| `--s-4` | `8px` | 单元格纵向、控件内边距 |
| `--s-5` | `12px` | 单元格横向、组内间距 |
| `--s-6` | `16px` | 控件间距、区块内边距 |
| `--s-7` | `24px` | 区块间距、页面左右留白 |
| `--s-8` | `32px` | 分组间距 |
| `--s-9` | `48px` | 页面底部留白 |

## Radii

| Token | Value | Use |
|---|---|---|
| `--r-xs` | `2px` | 条形图 |
| `--r-sm` | `4px` | 范围条、骨架块 |
| `--r-md` | `6px` | 按钮、输入框、分段控件 |
| `--r-lg` | `8px` | 表格容器、状态框 |
| `--r-pill` | `9999px` | 标签、owner 芯片 |

## Usage

- 强调色每屏只用一处：当前标签。链接用主文字色加下划线，不占强调色。
- 颜色只做辅助：每个状态先有文字，状态点只是辅助识别。不要只靠颜色传达状态。
- 三个字重：400 阅读，500 界面与表格主值，600 标题与当前项。
- 数字一律等宽（`font-variant-numeric: tabular-nums`），数量列右对齐。
- 不用卡片阴影、渐变和装饰图形；区块之间只靠 1px 分隔线和间距区分。
