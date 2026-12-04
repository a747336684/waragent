"""种子 YAML 与 seat_persona_text 双向核对。

用法（在 backend/ 下）：
    PYTHONPATH=. python3 tools/check_persona_coverage.py

成功时打印 ``OK: 严格一致`` 并以 0 退出；任一方多一个键则打印差异并以 1 退出。
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.agents import seat_persona_text as spt  # noqa: E402

SCENARIO = ROOT / "scenarios" / "default_world.yaml"


def collect_persona_keys(doc: object) -> tuple[set[str], set[str], int]:
    beliefs: set[str] = set()
    tags: set[str] = set()
    count = 0

    def walk(node: object) -> None:
        nonlocal count
        if isinstance(node, dict):
            persona = node.get("persona")
            if isinstance(persona, dict) and "beliefs" in persona:
                count += 1
                for item in persona.get("beliefs") or []:
                    if isinstance(item, dict) and item.get("key"):
                        beliefs.add(str(item["key"]))
                tags.update(str(tag) for tag in (persona.get("temperament_tags") or []))
                if persona.get("obsession_belief_key"):
                    beliefs.add(str(persona["obsession_belief_key"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(doc)
    return beliefs, tags, count


def main() -> int:
    with SCENARIO.open(encoding="utf-8") as handle:
        doc = yaml.safe_load(handle)

    yaml_beliefs, yaml_tags, persona_count = collect_persona_keys(doc)
    mod_beliefs = set(spt.BELIEF_TEXT)
    mod_tags = set(spt.TEMPERAMENT_TEXT)

    diffs = [
        ("信念: YAML 有而模块缺", yaml_beliefs - mod_beliefs),
        ("信念: 模块有而 YAML 未用", mod_beliefs - yaml_beliefs),
        ("性情: YAML 有而模块缺", yaml_tags - mod_tags),
        ("性情: 模块有而 YAML 未用", mod_tags - yaml_tags),
    ]
    print(f"人格数: {persona_count}")
    print(f"模块信念键 {len(mod_beliefs)} / YAML 用到 {len(yaml_beliefs)}")
    print(f"模块性情标签 {len(mod_tags)} / YAML 用到 {len(yaml_tags)}")
    ok = True
    for label, extra in diffs:
        if extra:
            ok = False
            print(f"!! {label}: {sorted(extra)}")
        else:
            print(f"OK {label}: 无差异")
    if ok:
        print("OK: 严格一致")
        return 0
    print("不一致")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
