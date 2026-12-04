# B5 Prompt Audit

- Ruleset: `classical`; turn 1; country `asteria`

| Prompt | Characters | Tokens |
|---|---:|---:|
| WAR_MINISTER | 4910 | 2482 |
| FINANCE_MINISTER | 4434 | 2369 |
| FOREIGN_MINISTER | 5078 | 2583 |
| INTERIOR_MINISTER | 5846 | 3095 |
| COURT_MEMOS_BLOCK | 1664 | 1073 |
| MONARCH | 9097 | 4987 |

- Monarch headroom: **1013 tokens** (required ≥ 400).
- Trimmed sections: `[]`.
- X-A-2 score facts rendered for all five seats: **PASS**.
- X-A-3 projected food rendered for finance and monarch: **PASS**.
- Compatibility smoke remains separately covered by `tools/smoke_seat_prompt.py`.
