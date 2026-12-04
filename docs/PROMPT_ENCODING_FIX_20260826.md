# 提示词乱码彻底修复与第二步专项审计（2026-08-26）

## 根因

真实运行导出的 AI 请求中，所有乱码都来自四臣提示词的上一回合标题。源代码中该标题被错误保存为：

```text
\uFFFD\uFFFD\uFFFD上一回合】
```

正确文字应为：

```text
【上一回合】
```

原始运行日志共包含 **324 个 U+FFFD 替代字符**，分布在 **108 行**同一标题中；每行恰好 3 个。日志中未发现 `Ã`、`Â`、`â€`、`ðŸ` 或 `锟斤拷` 等其他常见误解码签名，因此本轮可确认的运行时根因只有这一处损坏字面量。

## 修复

1. 将 `_readback_lines()` 的标题改为 `【上一回合】`。
2. 清理交付仓库内其余文档、注释和测试说明中的 U+FFFD；仓库总数由 **58** 降为 **0**。
3. 在四臣与君主主提示词渲染出口增加字符检查。
4. 在最终模型网关增加第二道发送前检查，覆盖主提示、修复提示和以后新增的所有调用路径。
5. 若发现 U+FFFD、正文 BOM、Unicode 代理项/非字符、C0/C1 控制字符，或常见二次误解码签名，将在网络传输前拒绝发送，并记录 `PROMPT_ENCODING_ERROR`；不会再把乱码交给模型。

## 第二大步新增提示词审计

专项审计覆盖：

- `classical` 规则包及提示词生产源码；
- 四臣兼容模式与完整文明模式提示词；
- 君主提示词与 `COURT_MEMOS`；
- 内政文明层 13 行协议；
- `BUDGET_REQUEST: gold_works=... | gold_research=...`；
- `PROPOSED_WORKS`；
- `RESEARCH_FOCUS`；
- 科技与时代、营造、贸易与封锁、国策、朝愿、历史账相关投影文本。

实测结果：

- 严格 UTF-8 扫描：**0 个非法文件**；
- 全仓 U+FFFD：**0**；
- 异常控制字符：**0**；
- 提示词相关生产文件：**29 个，全部通过**；
- 实际渲染提示词：**12 份，全部通过**；
- 渲染结果中的替代字符：**0**。

## 自动化回归

- 乱码专项测试：`75 pass / 0 fail / 0 skip`；
- 新增编码防线测试：6 项；
- 后端完整回归：`1229 pass / 0 fail / 3 dependency skips`；
- 前端回归：`95 pass / 0 fail`；
- 第二步发行门禁：`GO，13/13 PASS`；
- 五席正式提示词 smoke：PASS，君主提示词未裁剪，文明层余量 1212 tokens。

可重复执行：

```bash
export PYTHONPATH="$PWD:$PWD/backend"
python backend/tools/audit_prompt_encoding.py
python backend/tools/smoke_seat_prompt.py
python backend/tools/run_tests.py prompt_encoding interior_civ_prompt llm_gateway prompt_guardrails seat_prompt_renderer
```


## D-220 复验

后续 150 份真实模型请求/回复中 U+FFFD、常见 mojibake 与非法控制字符继续全部为 0，证明本修复在真实运行中生效。该日志同时暴露的文明 UPKEEP 滞后、设施菜单缺失与商路席位投影缺口已在 D-220…D-222 修复，详见 `RUNTIME_AUDIT_D220_20260826.md`。
