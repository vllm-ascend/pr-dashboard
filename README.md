# vLLM Ascend PR看板

<https://vllm-ascend.github.io/pr-dashboard/>

vllm-ascend 的 PR 积压、每个 PR 待谁批准，codeowner 和 maintainer 的响应情况，以及 issue 的积压和响应情况。
只统计 open、非 draft、无合并冲突、创建不超过 90 天的 PR；owner 批准情况按仓库合并门禁的规则计算。

`collector/` 每 2 小时从 GitHub 采集一次，结果写到 `data` 分支，再由 GitHub Pages 发布；采集和发布是两个独立的工作流。
`site/` 是静态页面，不需要登录。判定规则见 `collector/model.py`。月度数量来自 GitHub 搜索接口的计数，按 UTC 月份。

```bash
python3 -m unittest discover -s collector/tests -t .          # 单元测试，不需要网络
GH_TOKEN=$(gh auth token) python3 -m collector.collect --state .state --out site/data --only-counted
python3 -m collector.collect --state .state --out site/data --offline   # 用已保存的状态重建，不访问 GitHub
python3 -m http.server 8000 --directory site                  # 预览
```

`collector/codeowners.py` 改编自 vllm-ascend 的合并门禁脚本（Apache-2.0，许可证见该仓库的 `LICENSE`）。
