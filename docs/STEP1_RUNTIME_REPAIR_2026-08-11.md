# Step 1 runtime repair · 2026-08-11

## Scope

This release repairs the issues found in the five-turn live trace.

1. **Chinese persona labels**
   - Known `obsession_belief_key` values are rendered through `belief_label()`.
   - The prompt now shows Chinese labels such as `民心为重` and `财政稳健`, not raw keys such as `stability_priority` or `fiscal_stability`.
   - Regression coverage iterates over every registered belief key.

2. **Correct degraded-stock provenance**
   - A minister who is sick still produces an advisory fallback from the current turn's facts.
   - The renderer now states: `本回合 UPKEEP 结算后真实存量回退`.
   - It no longer claims that the value is a possibly inaccurate estimate from the prior turn.
   - The decision orchestrator applies scheduled events and UPKEEP before compiling the facts used by the court, so this wording matches the source of truth.

3. **Accurate timeout diagnostics**
   - A pre-response terminal failure (no gateway, prompt-budget failure, or transport failure) now ends directly as `SICK`.
   - It no longer attempts to parse an empty response and overwrite the primary cause with `NO_MEMO_BLOCK`.
   - A timeout is recorded as `validation_code=MINISTER_TRANSPORT`, while the detailed trace retains `MINISTER_TRANSPORT: LlmTimeout: ...`.
   - This release originally used `0` minister transport retries. The current 2026-08-11 timeout-policy update supersedes that choice: ministers now inherit the active gateway's configured total transport retries. After those attempts are exhausted, the same isolated sick-seat fallback applies; no memo is fabricated.

## Verification performed

- Targeted regression: `test_seat_prompt_renderer.py` and `test_court_decision_service.py` — **32 passed, 0 failed**.
- Full backend suite: **857 passed, 0 failed, 3 skipped**.
  - The three skips are optional modules whose packages are absent in this sandbox (`fastapi` / `hypothesis`), not test failures.
- Python compilation for the changed agent and engine modules passed.

## Deployment acceptance steps

1. Replace the running project with this release and restart the backend process.
2. Start a fresh simulation with court mode enabled.
3. Export AI replies and diagnostics, then verify:
   - No known raw persona key appears in a minister prompt.
   - A sick finance/interior fallback says `本回合 UPKEEP 结算后真实存量回退` and never says `据上回合存量推算，可能不准`.
   - If a minister has a transport timeout, diagnostics use `MINISTER_TRANSPORT`, not `NO_MEMO_BLOCK`, as the primary code.
4. Keep the existing failure-isolation behavior: an isolated sick minister must not stop the other seats or the monarch from completing the turn.

## Environment limitation deliberately not hidden

The sandbox does not contain the frontend's declared `vitest`, `@types/node`, or `@playwright/test` packages. An offline installation probe confirmed that `@playwright/test` is not cached. Therefore frontend typecheck/unit/e2e were not falsely marked green here. Install the frontend dependencies in the release environment and run:

```bash
cd frontend
npm install
npm run typecheck
npm test -- --run
npm run test:e2e
```

The required controlled, same-world real-model persona-swap smoke test also requires the deployment's configured model gateway; it must be performed after this release is deployed.
