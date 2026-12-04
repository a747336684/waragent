# A6 Final Agent A Audit

## Verdict

Agent A's A6 scope is complete and releasable. The release satisfies the hard gameplay probe, population/construction/trade calibration anchors, determinism, snapshot/performance budgets, generated-scenario drift guard, compatibility path, and file-ownership boundary.

## Requirement matrix

| Requirement | Evidence | Result |
|---|---|---|
| A-side release ruleset has no null values | Recursive YAML scan of `manifest.yaml` and `world.yaml` | PASS |
| Peaceful development > 0 and ≥2× conquest | 70 vs 10 = 7.0× | PASS |
| Peaceful total score is 70%–130% of conquest | 423.062336 / 540.829316 = 0.782247 | PASS |
| Peaceful controlled-cell change is zero | 21 → 21 | PASS |
| One-to-two population doublings per reign | 47,000 → 96,759 = 2.058702× | PASS |
| End population/capacity is 0.60–0.85 | 0.673809 | PASS |
| Four-to-eight completed facilities | 7 | PASS |
| Trade is 10%–30% of gross fiscal income | 0.191489 | PASS |
| Blockade fiscal shock is 10%–20% | 0.124468 | PASS |
| Same-seed fresh-container replay | Canonical JSON byte-identical | PASS |
| Classical 50-turn snapshot budget | 176,453 → 178,969 bytes | PASS |
| `modern_min` 200-turn snapshot curve | 176,428 → 176,940 bytes | PASS |
| 1,000+ cell UPKEEP budget | 1,024 cells in 3.377379s; budget 5s | PASS |
| Generated default-world mirror | Byte-identical; SHA-256 `634450c11d132458af95bcf3b698e241e4152b074f18f0b2c6d69f00e725cc09` | PASS |
| Empty-ruleset compatibility | Existing compatibility suite remains green | PASS |
| Full available Python suite | 1,035 pass / 0 fail / 3 environment skips | PASS |
| Frozen/B ownership boundary | Frozen hashes unchanged; forbidden source directories unchanged | PASS |

## Deterministic artifacts

- Probe report: `docs/CIV_PROBE_A6.json`
- Human-readable probe: `docs/CIV_PROBE_A6.md`
- Stress measurements: `docs/CIV_STRESS_A6.json`
- Balance ledger: `docs/BALANCE_LEDGER.md`
- Final canonical world SHA-256: `7e48f4fd0ca9b16c13c57cd976e027f6e3e324fadd2cfd41034cdbf15974669c`

## Environment limitation

The sandbox does not contain `ruff`, the full pytest dependency set, or frontend `node_modules`; network access is disabled, so those dependencies could not be installed. The repository's own test runner, Python compilation, deterministic probes, structural scans, and boundary hashes all pass. Frontend source is byte-for-byte unchanged from A5.
