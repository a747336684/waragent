"""全局注册入口：六个 provider、设施解锁门、两层可见性表。

**A 独占，A1 交付后对双方冻结**（施工文档 A §12）。B 添加自己的 provider 实现、
可见性条目、科技门时，都只改自己的文件（``modifier_providers_court.py`` /
``visibility_court.py``），**不需要也不得改本文件**——它从两边的表里取东西。

一个接口张力及其处理（**自行决断 D-126** 的一半）：
文档 A §12 要求 ``bootstrap_registries()`` 幂等——「连调三次，``PROVIDERS`` 仍恰好
六个 source」；而 ``register_provider()`` 遇重复 source 就抛 ``ValueError``，
``register_facility_gate()`` 则相反——直接 append，不去重。两者都不能直接满足幂等，
所以幂等判断全部集中在本文件：注册前先查登记表。这也是为何两侧导出的是
**表**（``WORLD_PROVIDERS`` / ``COURT_PROVIDERS``）而不是各自的 ``register_*()`` 函数。
"""
from __future__ import annotations

from app.domain.modifiers import (
    PROVIDERS,
    ModifierProvider,
    ModifierSource,
    register_facility_gate,
    register_provider,
    reset_registries,
)

# 故意引用私有表。理由：``reset_registries()`` 会把它清空（测试 fixture 每个用例都调），
# 而 ``register_facility_gate()`` 不去重、也不提供只读视图。若在本模块用一个本地
# ``_bootstrapped`` 布尔标记代替，它就会在 reset 后与真实登记表失同步：
# 标记说「已注册」，表里却是空的，于是自那一刻起所有用例都跑在无门状态下而全绿。
# 幂等必须对着**真实状态**判，不能对着自己的记忆判。
from app.domain.modifiers import _FACILITY_GATES  # noqa: E402
from app.domain.visibility import register_world_layer_visibility  # noqa: E402
from app.domain.visibility_court import register_court_layer_visibility  # noqa: E402
from app.engine.modifier_providers_court import COURT_PROVIDERS  # noqa: E402
from app.engine.modifier_providers_world import (  # noqa: E402
    WORLD_FACILITY_GATES,
    WORLD_PROVIDERS,
)


def bootstrap_registries() -> None:
    """把两层的 provider、解锁门、可见性条目全部挂上全局登记表。**幂等**。

    在 UPKEEP ① 采集修正栈之前的一行调用（而不是在模块导入时自动执行），
    因为导入副作用会让登记顺序取决于 import 顺序，而 import 顺序不在任何人控制下。

    六个 source 一个不能少（§2.1）：世界层两个 + 朝廷层四个。朝廷层 A1 阶段是空桩，
    但**源必须已经注册**——否则「六源汇总」的真实路径要到 B2 才第一次被跑到。
    """
    providers: dict[ModifierSource, ModifierProvider] = {
        **WORLD_PROVIDERS,
        **COURT_PROVIDERS,
    }
    for source, provider in providers.items():
        if source not in PROVIDERS:
            register_provider(source, provider)

    for gate in WORLD_FACILITY_GATES:
        # 按身份（``is``，不是 ``==``）查：门是普通函数，只有同一个对象才算重复。
        if not any(existing is gate for existing in _FACILITY_GATES):
            register_facility_gate(gate)

    # 两层可见性：同一张表，两半各自填（§4.5）。两个函数自身幂等。
    register_world_layer_visibility()
    register_court_layer_visibility()


# 重导出（**自行决断 D-126** 的另一半）：§2.5 要求 ``reset_registries`` 与
# ``bootstrap_registries`` 「同住」，而 §2.1 又把 ``reset_registries`` 定在 ``modifiers.py``。
# 两处文本相冲，此处取其意图：定义留在 ``modifiers.py``（它才拥有那两张表），
# 本模块重导出一份，使「装与拆」在同一个 import 行里可见。不新建第二个实现：
# 两个 reset 函数是未来「清了但没清干净」类 bug 的温床。
__all__ = ["bootstrap_registries", "reset_registries"]
