# 脱敏真实运行样本说明（`samples/`）

本目录包含从本地运行库（`14` 局真实推演、`210` 个回合、`2,193` 次 `gpt-5.4` 调用）中抽样导出的 **3 份脱敏 JSON 档案**（已剥离连接地址与密钥字段），供技术负责人核验实机行为与数据口径：

1. **[`sanitized-14-runs-summary.json`](./sanitized-14-runs-summary.json)**：
   - 汇总全部 14 局实跑的状态分布、调用数、修复次数与校验错码；
   - 包含终版 `063b5d4c`（4 国 35 回合 `700 / 700` 一次通过、0 修复、0 降级）与调优前 `d30cabc4`（23 次预算墙撞击 + 16 次资源修复）的直接对照。
2. **[`sanitized-run14-t4-borealis-court.json`](./sanitized-run14-t4-borealis-court.json)**：
   - 展示终版第 4 回合 `borealis` 五席三波朝议的真实结构化记录（财政点名削减军务 180 金、内政限征 180 人、君主折中裁断将动员由 `0.12` 砍至 `0.08`，以及回合末 `FINANCE_GOLD: OVER +208.0` 账本审计）；
   - 同时收录 `RESEARCH_FOCUS` 因 `memo_validator.py:705` 大小写转换触发 `UNKNOWN_TECH` 并被静默归零的原始实证载荷。
3. **[`sanitized-persona-ab-asteria-t1-t3.json`](./sanitized-persona-ab-asteria-t1-t3.json)**：
   - 同随机种子 `20260728`、同世界状态下，仅将 `Asteria` 财政大臣由“财政稳健”替换为“通商为本”后连续 3 回合的真实财政上限（T2 拉开 `+63.6%`）与君主征兵裁断对比记录。
