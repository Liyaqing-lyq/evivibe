# EviVibe 真实缺陷检出报告

数据集：`data/gitbench`

## 汇总

| 指标 | 数值 |
|---|---|
| 样本数 | 6 |
| 文件级检出 | 4/6 (66.7%) |
| 平均行级召回 | 0.0% |
| 平均评测分 | 72.88 |
| 总缺陷条目 | 67 |

## 逐样本

| 项目 | 提交 | 风险 | 检出 | 文件召回 | 行召回 | 分数 | 说明 |
|---|---|---|---|---|---|---|---|
| psf/requests | e511bc72 | 0 | ✓ | 1.00 | 0.00 | 72.41 | Fix mutability issues with headers input types ( |
| pallets/flask | d086db85 | 0 | ✗ | 0.00 | 0.00 | 74.89 | fix typing |
| pallets/flask | 329c32b9 | 2 | ✓ | 1.00 | 0.00 | 73.45 | fix dev |
| aio-libs/aiohttp | bf68d01e | 1 | ✓ | 1.00 | 0.00 | 71.01 | Fix Python parser ignoring close followed by whi |
| sqlalchemy/sqlalchemy | c6b4ee65 | 1 | ✓ | 1.00 | 0.00 | 71.57 | Fix filter_by() raising AmbiguousColumnError for |
| sqlalchemy/sqlalchemy | ce47abb4 | 0 | ✗ | 0.00 | 0.00 | 73.93 | Fix update_query_pairs with repeated key and seq |
