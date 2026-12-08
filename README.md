# vllm-ascend PR 评审看板

公开的 GitHub Pages 看板：<https://wangxiyuan.github.io/vllm-ascend-pr-dashboard/>

回答三个问题：积压状态分布一环、每个 PR 该谁审、每个 codeowner 和 maintainer 是否在响应。
数据由 GitHub Actions 每小时采集一次，页面是纯静态的，看的人不需要登录，也不需要 token。

## 口径

**统计范围**：open、非 draft、无合并冲突、创建不超过 90 天的 PR。其余的只在“统计范围”一栏计数。
有没有冲突按 GitHub 的 `mergeable` 状态判断。

**七个状态**，每个 PR 只落在一个里，按下面的顺序判定：

| 状态 | 含义 |
|---|---|
| 待作者修改 | 有审稿人要求修改，作者之后没有推新提交 |
| 待首审 / 已审未批 | 名下文件的 owner 还没批齐，或者 GitHub 还缺一个算数的批准；按有没有人（非机器人、非作者）审过区分 |
| 待触发 CI | owner 已批齐，但最新提交没跑过 E2E，需要 maintainer 打标签或 `/run` |
| CI 进行中 | ci-gate 还没出结果 |
| CI 未过 | ci-gate 没过，而且不是因为缺标签 |
| 待合并 | 审批和 ci-gate 都过了 |

GitHub 的合并规则比门禁脚本多两条：要有一个有写权限账号的批准（改动全是不需要 owner 批准的路径时也一样），所有评论要标记为已解决。
缺批准的 PR 记在“待首审 / 已审未批”里并注明原因；评论没解决的 PR 仍是“待合并”，但在状态下面写出还有几条没解决。

**“该谁审”**与仓库的合并门禁同一套规则（`codeowner_gate.py`）：一个文件的 CODEOWNERS owner 是所有匹配规则的并集，
每个文件有任一 owner 批准即算通过，任一 owner 要求修改会拦住，作者自己的 review 不算，
被自动撤销（DISMISSED）的批准仍算批准，`SKIP(owner)` 的路径不需要批准。机器人的 review（`gemini-code-assist` 等）
和机器账号 `vllm-ascend-ci` 的评论一律不算人审。

**CI**：以最新提交上最新一次 `ci-gate` 检查为准。ci-gate 是红的、但同一次运行里 pre-commit、cpu-ut、select-tests、
run-selected-tests 都没有失败，并且 PR 没有 `ready-precise` / `main2main` 标签，就记为“待触发 CI”而不是“CI 未过”：
这种情况是改了源码却还没有人请求测试。

**某个人在一个 PR 上的待处理原因**：

- 待 owner 批准：他名下的文件还没人批；只有他一个 owner 时标“唯一 owner”。
- 待复审：他审过，作者之后又推了新提交。
- 待响应评审请求：有人请求他 review，他还没审。有几种点名不算：GitHub 会自动请求全部 code owner，所以已经属于“待 owner 批准”的不再重复记这一项；
  门禁声明不需要批准的路径（`SKIP(owner)`）引来的自动点名不算；名下的文件已被共同 owner 批准、PR 已经可以合并的，也不算——这两种情况 PR 并不在等他。

**两张人表是两个独立维度**，不打分、不排名：

- Codeowner：`.github/CODEOWNERS` 里的每个人。待处理数、最老等待、名下规则数、介入比例（名下区域的计入 PR 里他审过的占比）、首次评审中位时长、待响应评审请求数。
- Maintainer：`docs/source/community/contributors.md` 的 Committers 表。待处理数，以及近 7 / 30 / 90 天的 review、approve、request changes、
  实质 review 占比（正文非空或带行内评论）、行内评论数、首次评审中位时长（PR 创建到他第一次 review）、merge 数和近 13 周趋势。

两份名单每次采集都从 main 分支重新读取，CODEOWNERS 或 Committers 表变了，下一次更新就生效。

“待处理人”是 PR 队列上的一个筛选条件，筛选条件写在网址里，可以把自己的那一档存成书签，例如
`#/queue?pending=your-login`。

## 怎么跑的

```
GitHub API ──采集器──> data 分支（state/ 与 data/*.json）──> GitHub Pages
```

采集和发布是两个独立的工作流：

- `.github/workflows/collect.yml`：定时（每小时）、手动，或 `main` 上 `collector/` 的改动触发（`collector/tests/` 不算）。只采集，把状态和 `summary.json`、`prs.json` 写回 `data` 分支，不发布。
  手动触发时可以勾选 **rebuild**：只用已保存的状态离线重建页面数据，不访问 GitHub，几秒完成。改了判定规则或提示文案后用这个。
- `.github/workflows/deploy.yml`：`main` 上 `site/` 的改动触发，或在一次采集成功完成后触发。从 `data` 分支取最新数据发布到 GitHub Pages，不采集。

所以改页面样式不会启动采集，采集失败也不会挡住页面改动上线；此时发布的是上一次采集成功的数据。
`collector/` 只用 Python 标准库。每次运行先轻量扫一遍全部 open PR，再读计入的 PR 的明细，最后补读有更新的已关闭 PR。
读过的内容每个 PR 一个小文件，每轮只改有变化的那些，分支始终是一个提交、每轮整体替换。
`site/` 是静态页面，只读取两个 JSON，没有后端。

**成本**（线上实测）：稳定后一轮约 16 分钟、约 105 个 GraphQL 点，其中读计入的 PR 的明细占 12 分钟；第一次运行或状态丢失后要把范围外的 open PR 也读一遍，约 32 分钟、305 点。
采集器给自己留了 150 点的余量，用完就停下，用已读到的数据生成页面数据，下一次运行接着补；页面顶部会提示“本轮采集不完整”。

**失败时**：每个阶段结束都会把读到的状态存回 `data` 分支。GitHub 偶尔会对一个很重的查询返回不完整的结果，
这样的 PR 记为“这次没读到”，沿用上一次的数据；采集中途失败或超时，已读到的状态照样保留，页面保持上一次采集成功的数据，下一次运行接着读。

## 本地开发

```bash
# 单元测试，不需要网络
python3 -m unittest discover -s collector/tests -t .

# 采集一次。--only-counted 只读计入的 PR，适合本地试跑
GH_TOKEN=$(gh auth token) python3 -m collector.collect --state .state --out site/data --only-counted

# 改了口径（状态判定、统计）之后不调接口，用已保存的状态重新生成页面数据
python3 -m collector.collect --state .state --out site/data --offline

# 预览。页面用 fetch 读数据，需要从 http 打开，直接双击文件不行
python3 -m http.server 8000 --directory site
```

`原型/` 里是开发前确认设计用的单文件高保真原型，演示数据由程序生成，和线上数据无关。

## 已知限制

- `/ignore-owner` 豁免没有建模：被豁免的 PR 仍按“待 owner 批准”显示。
- “作者最后一次推送”取最近几个提交的最晚提交时间。来自 fork 的提交没有推送时间。
- 一个 PR 改动超过 100 个文件或 100 条 review 时会分页读完；超过 1000 条 review 的只读最近 1000 条。评论只看前 100 条。
- 审稿人要求修改之后、作者把已有的旧提交重新推上来（没有新提交）的情况，仍会显示“待作者修改”。

## 第三方

`collector/codeowners.py` 改编自 vllm-ascend 的合并门禁脚本，Apache-2.0，见 `third_party/vllm-ascend/`。
