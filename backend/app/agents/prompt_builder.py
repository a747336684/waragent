"""逐字模板与 token 预算（施工步骤 4 / §11.24；v0.1.1 按规格 §6.5 / §6.6 修订）。

本次修订解决两个实测缺陷：

1. **system 段从未到达模型。**
   当前兼容服务端不支持 system 角色，旧实现把 [ROLE] 与 [OUTPUT_PROTOCOL] 放进 system
   消息，结果模型只收到后 7 段——没有身份、没有输出协议。现在渲染结果是**一条完整的
   单消息文本**（`RenderedPrompt.prompt_text`），顺序固定为：
   ROLE → OUTPUT_PROTOCOL → MEMORY → CURRENT_DASHBOARD → ACTIVE_RELATIONS →
   WAR_SITUATION → CHANGES_SINCE_LAST_TURN → ACTIVE_COMMITMENTS → LEGAL_ACTIONS →
   TAIL_REMINDER（末尾再重复一次极简格式提醒）。
   `system` 字段保留但恒为空字符串，避免任何调用方再依赖它。

2. **本国指标被无谓地模糊化。**
   战争迷雾只适用于他国。本国财政/粮食/兵力/补给等在前端本国面板里是精确数字，
   送给模型时也必须是同样的精确数字；档位词只能作为数字后的括号注释。
   他国真值仍只以档位词/区间呈现（由 state_compiler 保证）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.agents.errors import PromptBudgetExceeded
from app.agents.bands import normalized_band
from app.agents.prompt_guardrails import MAIN_PROMPT_GUARDRAILS, ensure_prompt_text_clean
from app.agents.state_compiler import DecisionPackage, LegalActionSet
from app.agents.tokens import estimate_tokens

# v1.1 六边形地图升级（§25.6）：为 WAR_SITUATION 末尾可选的固定尺寸缩略地图预留预算。
# D-230：按发行方要求，君主提示词保持 D-225 原始逐字排版，不启用任何新压缩；
# 直接把君主单消息内部硬预算从 6000 提到 10000。
TOTAL_BUDGET = 10_000

SECTION_BUDGETS: dict[str, int] = {
    "ROLE": 2200,
    "MEMORY": 500,
    # v1.37：仪表盘末尾新增“上回合作战投入与结果”回读行（比例反馈信号），
    # 本段属于 NON_TRIMMABLE，预算不够就直接抛 PromptBudgetExceeded，因此上调。
    # v1.43：又新增“上回合经济结算”回读行（见下方修复说明），预留余量再上调一档。
    "CURRENT_DASHBOARD": 850,
    "ACTIVE_RELATIONS": 400,
    # v1.1 六边形地图升级（§25.6）：末尾可能附加固定尺寸缩略地图，适当上调预算；无 hex 数据时不占用额外预算。
    "WAR_SITUATION": 2000,
    # v1.38：优先排序后的变动行（提议 / 占领 / 伤亡）普遍比旧版长，
    # 实测稳定在 500~530，跟着上调一档，避免无意义的裁剪循环。
    "CHANGES_SINCE_LAST_TURN": 700,
    "ACTIVE_COMMITMENTS": 250,
    # D-230：合法动作属于逐字保留段，不再让旧的 1500 分段配额先于君主
    # 10000 总预算拒绝它。文本排版仍与 D-225 完全相同。
    "LEGAL_ACTIONS": TOTAL_BUDGET,
    # v1.35：主军事动作从 1 个扩展到 3 个后，DECISION 模板与硬性规则行数明显增加，
    # 旧预算 600 已不够用（实测约 700+），且本段属于 NON_TRIMMABLE，一旦超预算就直接报错，故上调。
    "OUTPUT_PROTOCOL": 1500,
    "TAIL_REMINDER": 120,
}

# v2.0 (5.5) 朝议裁断：COURT_MEMOS 段仅在君主裁断波注入，故不进 SECTION_BUDGETS。
# D-230 长字段复验实测合法四席全文为 2267~2413 tokens；旧 2200 分段墙会在
# 总量只有约 6300/10000 时仍让全部君主降级。该段不得压缩，故直接服从总预算。
COURT_MEMOS_BUDGET = TOTAL_BUDGET

TRIM_PRIORITY = ["MEMORY", "CHANGES_SINCE_LAST_TURN", "ACTIVE_RELATIONS"]

# 单消息投递顺序（§6.5）：身份与协议必须在最前，末尾再压一次格式提醒。
SECTION_ORDER = [
    "ROLE",
    "OUTPUT_PROTOCOL",
    "MEMORY",
    "COURT_MEMOS",
    "CURRENT_DASHBOARD",
    "ACTIVE_RELATIONS",
    "WAR_SITUATION",
    "CHANGES_SINCE_LAST_TURN",
    "ACTIVE_COMMITMENTS",
    "LEGAL_ACTIONS",
    "TAIL_REMINDER",
]

# 不可裁剪段（§16.2）：身份、协议、合法动作、当前战争、末尾提醒。
NON_TRIMMABLE = {
    "ROLE",
    "OUTPUT_PROTOCOL",
    "CURRENT_DASHBOARD",
    "COURT_MEMOS",
    "WAR_SITUATION",
    "ACTIVE_COMMITMENTS",
    "LEGAL_ACTIONS",
    "TAIL_REMINDER",
}

_OUTPUT_PROTOCOL = (
    "[OUTPUT_PROTOCOL]\n"
    "仅输出下列标签块，不要输出其他内容：\n"
    "<DECISION>\n"
    "ASSESSMENT: <≤120 字的局势判断>\n"
    "STRATEGIC_GOAL: <一句话>\n"
    "MAIN_ACTION_1: <动作名>\n"
    "TARGET_1: <目标 ID 或 NONE>\n"
    "PARAMETERS_1: commitment=<数值或 NONE>\n"
    "MAIN_ACTION_2: <动作名或 NONE>\n"
    "TARGET_2: <目标 ID 或 NONE>\n"
    "PARAMETERS_2: commitment=<数值或 NONE>\n"
    "MAIN_ACTION_3: <动作名或 NONE>\n"
    "TARGET_3: <目标 ID 或 NONE>\n"
    "PARAMETERS_3: commitment=<数值或 NONE>\n"
    "DIPLOMATIC_ACTION_1: <动作名> | <对象国家 ID 或 NONE> | <内容或条款>\n"
    "DIPLOMATIC_ACTION_2: <同上或 NONE>\n"
    "PUBLIC_MESSAGE: <对外发言或 NONE>\n"
    "</DECISION>\n"
    "硬性格式要求（违反任一条将被驳回重填）：\n"
    "1. 只输出一个 <DECISION> 块，块外不得有任何文字，不要用 Markdown、不要用代码围栏。\n"
    "2. MAIN_ACTION_1/TARGET_1/PARAMETERS_1 必填；MAIN_ACTION_2/3 及其 TARGET/PARAMETERS 可以均填 NONE表示不使用；"
    "填写的每一组都必须三行字段全列出、各占一行、顺序不变，字段名大写英文后跟英文冒号。\n"
    "3. MAIN_ACTION_1/2/3 每个都必须是 [LEGAL_ACTIONS] 中列出的名称原文，或者（仅第 2/3 组）填 NONE；同一回合可以重复选同一个动作。\n"
    "4. TARGET_1/2/3 必须是对应动作后面列出的 ID 原文；该动作无目标时填 NONE。\n"
    "5. PARAMETERS_1/2/3 分别对应同组的 commitment，只写 commitment=；PROBE/ASSAULT/BREAKTHROUGH 必须写合法区间内的小数（如 0.25）；"
    "MOBILIZE 可选写合法区间内的小数以自行调高/调低征召比例，不写则用默认比例；"
    "其余动作均写 commitment=NONE。\n"
    "6. 外交行固定为「动作 | 对象国家ID | 内容」三段，用竖线分隔；不用时整行写 NONE。"
    "寄信类动作（公开宣告 / 密信）的「内容」段就是信件正文，会原样送到对方案头，"
    "请把要说的话与开出的条件写完整。"
    "最多两个外交动作（DECLARE_WAR 不占用这两个名额，可额外携带）。\n"
    "7. PROPOSE_NON_AGGRESSION 一经对方接受，固定持续 10 回合；内容段中的任何期限文字都不生效，"
    "不得自行填写一回合、三回合等期限。\n"
    "8. ASSESSMENT 不超 120 字，PUBLIC_MESSAGE 不超 400 字。\n"
    "9. 若某个外交行使用 DECLARE_WAR，其「内容」段必须显式写出 1~2 个战争目标关键词（只能从"
    "TAKE_REGION、DEFEND_ALLY、REPARATIONS、REGIME_PRESSURE 中选），可与理由并列，"
    "例如：DECLARE_WAR | draken | 为保护商路与边疆安全，TAKE_REGION。\n"
    "下方的本国数值是真实国情，可直接用于权衡；但不要自行断言敌军兵力、"
    "伤亡、胜率或战果，那些只会在战场上揭晓。"
)

# §6.5：末尾重复一次极简提醒，抵消长上下文导致的格式漂移。
_TAIL_REMINDER = (
    "[REMINDER]\n"
    "现在只输出一个 <DECISION> 块，MAIN_ACTION_1/TARGET_1/PARAMETERS_1 必填，不用的第 2/3 组主军事动作填 NONE，其余字段齐全、顺序不变，块外不要写任何文字。"
)


@dataclass
class RenderedPrompt:
    """渲染结果。

    - ``prompt_text``：实际应当发送给模型的完整单消息文本。
    - ``user``：与 ``prompt_text`` 相同，保留字段名以兼容既有调用方。
    - ``system``：恒为空字符串。兼容接口不支持 system 角色，任何内容都不得放在这里。
    """

    prompt_text: str
    user: str
    section_tokens: dict[str, int]
    total_tokens: int
    trimmed_sections: list[str]
    system: str = ""
    sections: dict[str, str] = field(default_factory=dict)


def _num(value: float | int, digits: int = 2) -> str:
    """数值格式化：整数不带小数点，浮点固定位数。"""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    return f"{float(value):.{digits}f}"


def _exact(d: dict, key: str, band_key: str, digits: int = 2, unit: str = "") -> str:
    """精确数值 + 档位注释；缺少精确值时退回档位词（兼容最小化 package）。"""
    band = d.get(band_key)
    if key in d and d[key] is not None:
        text = _num(d[key], digits) + unit
        return f"{text}（{band}）" if band else text
    return str(band or "未知")


# ---------------------------------------------------------------------------
# 文明式人格数据 (20 档，对应 Notion doc WarAgent 领导者人格属性)
# index = min(floor(clamp(v, 0, 1) * 20), 19)
# ---------------------------------------------------------------------------

_RISK_LABELS = [
    "永恒守望者", "深宫审慎者", "石墙之心", "谨慎的保全者", "稳固根基者",
    "谨慎试水者", "审时度势者", "稳健开拓者", "稳中求变者", "克制的进取者",
    "命运衡量者", "主动争取者", "先手掌控者", "锐意进取者", "大胆谋局者",
    "风暴驾驭者", "国运豪雄", "破局之王", "命运赌徒", "天命挑战者",
]
_RISK_DESC = [
    "在你眼中，文明能够安然延续，本身就是最高形式的胜利。凡是可能动摇首都、财政、粮食或主力军队的计划都会被你拒之门外；即使面对诱人的扩张机会，你也宁可修筑防线、囤积储备并等待局势自行明朗。只有国家已经面临覆亡、继续不行动反而更加危险时，你才会接受一次真正的冒险。",
    "每一项大胆计划送到你的案前，都会先被拆解成十种失败的结局。你要求部下证明损失有明确上限、撤退路线始终畅通，而且即使计划失败，国家仍能维持原有秩序。你可以接受侦察、秘密接触和极小规模的试探，却很少愿意为一段短暂的机会调动核心资源。",
    "你相信真正的强国不是靠一次豪赌崛起，而是靠一层层不会倒塌的根基。面对未知，你首先想到的是增加储备、强化防御和搜集更多证据；即使已有一定胜算，也会继续等待更可靠的时机。你尤其擅长用耐心消耗急躁的对手，让敌人先暴露意图，再以最小代价作出回应。",
    "你珍视手中已经拥有的领土、财富与秩序，并把保全这些成果视为统治者的首要责任。新的机会只有在不会同时冲击财政、军队和国内稳定时才值得追逐；若情报存在明显缺口，你会先延缓行动。你并非拒绝一切变化，但任何收益都必须足以补偿最坏结果，而不是仅凭乐观预期打动你。",
    "你愿意向前，却要求每一步都踩在坚实地面上。你偏爱把宏大目标拆成多个可停止、可复盘的小阶段：先侦察，再试探，然后才投入主力；任何阶段出现异常，都可以转入防御或谈判。你会主动保留财政余量、预备兵力和外交出口，因为在你看来，没有退路的胜利计划本身就不值得信任。",
    "你会主动把手伸向机会，却不会立刻把整个国家压上赌桌。你通常以低成本行动测试对手的反应，并根据结果逐级追加资源；若第一次试探不理想，你更愿意暂停而不是证明自己没有错。相较于抢夺最早的先机，你更看重是否能够在第二步、第三步仍保有选择权。",
    "你并不畏惧风险，只厌恶未经计算的风险。一次边境试探、一份短期协议或一支有限远征，都是你判断时代风向的工具；只要失败不会伤及国本，你愿意让现实替你验证推测。你通常需要看到至少一项明确优势才会升级行动，同时会在证据转坏时迅速收手，不为面子继续追加投入。",
    "当机会已经露出清晰轮廓，你愿意比多数谨慎者更早伸手，但仍会为失败保留出口。你能够接受有限伤亡、短期赤字或一段外交紧张，只要这些代价不会彼此叠加成系统性危机。你相信真正的勇气不是一味向前，而是在窗口打开时敢于行动、在判断失效时也敢于收兵。",
    "你既不崇拜绝对安全，也不迷恋冒险带来的荣耀。只要战略收益明确、失败代价能够由国家承受，你就愿意果断行动；若决定仍依赖多个未经验证的假设，你会先用侦察、谈判或局部行动揭开迷雾。你接受适度波动，却始终希望每一次风险都服务于长期目标，而不是单纯追逐刺激。",
    "你的目光总比现有防线更远一些，也比纯粹的稳健派更愿意为未来承担动荡。当机会可能带来重要的战略位置、盟友或资源时，你会倾向先行动再完善细节；不过仍会保留援军、谈判或撤退中的至少一条后路。你容忍局部失败，但不愿让一次失败决定整个国家的命运。",
    "你把行动与等待放在同一架天平上，对风险既没有本能的恐惧，也没有天然的偏爱。面对同样的局势，你会比较主动出击与继续观望各自可能造成的损失，再选择期望收益更高的一方。你能够接受一次公平的较量，却不会在胜算、目标和代价都含糊时，仅凭领袖气魄下注。",
    "你相信机会很少等待准备完美的人，因此在局势尚未完全明朗时，也愿意迈出第一步。只要潜在收益足够重要，而且最坏结果尚可承受，你便会用行动迫使世界显露真正方向。你可以接受计划在执行中修正，也愿意承受一次不理想的开局，但会为继续投入设下清晰的判断节点。",
    "与其让敌人决定舞台与节奏，你更愿意亲手拉开帷幕。你能够在情报并不完整时发动主动布局，也能承受明显的短期震荡，只要它能换来战略位置、威慑力或更大的选择空间。相较于保存每一份资源，你更在意能否掌握局势的方向，并愿意用一部分安全余量购买先手。",
    "时代的窗口一旦打开，你很少站在门外观望。即使计划仍有缺口，只要机会足以改变力量平衡，你便倾向集中资源抢占先机，并在行动中解决问题。你愿意接受较大的财政压力、外交反弹或局部损失，因为你相信历史通常属于最先赋予局势方向的人，而不是最后确认一切的人。",
    "你愿意承受失败、赤字与外交震荡，以换取真正改变格局的机会。对你而言，长期停留在安全却被动的位置，本身就是一种缓慢失败；因此只要收益足以重写国运，你可以在胜算并不压倒性时下注。你仍会比较不同方案，但最终往往选择上限更高、能够夺取主动权的那一个。",
    "别人看见混乱与风险，你首先看见尚未被占据的王座。你习惯在机会消失之前迅速下注，可以容忍情报缺失、计划临时调整和比预期更高的代价；只要核心目标仍有希望，就不会因为早期挫折轻易退缩。你的优势来自速度与胆量，也常使对手在完成讨论之前就不得不面对新的现实。",
    "你相信决定性的收获从来不会来自温和的投入。只要胜利可能改变国家命运，你愿意动用核心储备、承受漫长战争的阴影，并接受一段时期的国内不满与外交孤立。你不满足于只赢得微小优势，更愿意把力量集中在少数能够产生历史转折的行动上，即使失败会留下深刻伤痕。",
    "维持现状会令你感到窒息，尤其当国家正被旧秩序限制时。你偏爱那些能够一次撕开僵局、迫使所有国家重新站队的方案，哪怕成功机会有限、失败后果沉重。常规收益很难满足你；只有足以夺取霸权、解除包围或逆转衰落的行动，才值得你把国运投入其中。",
    "你愿意把整个时代推上赌桌，只为赢得后世铭记的转折。短暂、危险而高昂的机会不会让你退缩，反而会唤起更强烈的决断；当顾问仍在计算损失时，你已经开始思考胜利后的世界。只要不行动意味着接受长期衰落，你几乎总会选择那条可能通往巅峰的险路。",
    "在你看来，谨慎往往只是把决定权拱手让给别人，缓慢而可预见的衰落比一次巨大失败更不可接受。你渴望以震动世界的选择击碎既定命运，愿意同时押上财富、军队、信誉与王冠，只求换取通往绝对胜利的可能。你衡量计划时首先看它能达到多高，而不是它能让国家多安全。",
]

_AGG_LABELS = [
    "和平圣徒", "止戈者", "和平守护者", "盾墙君主", "克己卫国者",
    "有限威慑者", "温和强硬者", "边疆塑造者", "警醒之刃", "克制强权者",
    "铁与橄榄枝", "主动威慑者", "夺势者", "强硬开疆者", "征势之君",
    "铁腕霸主", "扩张之王", "征服者", "战争铸世者", "永恒征服者",
]
_AGG_DESC = [
    "你相信一座免于战火的城市，比十座征服而来的废墟更能证明统治者的伟大。军队存在的唯一意义，是成为人民与战火之间的城墙；即使拥有压倒性优势，你也不会主动以威胁索取土地或财富。面对争端，你会反复寻求调停、让步与长期和平，战争只会在国家已经遭到直接攻击时成为最后选择。",
    "即使受到挑衅，你也会首先寻找让刀剑归鞘的道路。你愿意承受短期的颜面损失、给予对手一次解释机会，并通过停战、保证或第三方调解避免流血。只有连续而明确的敌对行动才会迫使你还击，而且目标始终是结束威胁、恢复和平，而不是借机扩大疆域。",
    "你把稳定视为文明最珍贵的土壤，也相信繁荣比征服更能扩大国家影响。你愿意维持强大的防线、可靠的盟友与足够的威慑，却很少主动越过边境；即使战争爆发，也倾向以保卫本土、解救盟友和恢复原有秩序为目标。胜利对你而言意味着重新获得安全，而不是继续追逐新的敌人。",
    "你不觊觎他人的土地，却会让任何入侵者为越过边境付出沉重代价。和平时期，你重视防御工事、战略纵深和防御联盟；战争时期，你可以发动坚决反击，但通常止步于恢复安全边界、摧毁直接威胁。即使敌人溃败，你也更愿意以停战和保证结束战争，而不是把防卫变成无限扩张。",
    "你偏爱要塞、盟友与清晰红线，相信可信的防御能够让大多数战争在开始前结束。面对挑衅，你会先警告、增援和组织国际压力；只有和平手段已经明显失效，才会支持有限军事行动。即便拔剑，你也会持续追问最初的目标是否已经完成，避免胜利欲望把防御战争变成漫长征服。",
    "你愿意展示力量，却不急于真正使用力量。边境增兵、联合演习、坚定警告和对等反击，都是你维护利益的常用语言；这些动作旨在迫使对手重新计算，而不是立刻引爆全面战争。若冲突不可避免，你会选择范围有限、目标明确的行动，并在对方接受条件时迅速转回谈判。",
    "你通常愿意维护现状，却不会让克制被误解为软弱。一次偶发摩擦可以通过外交化解，持续挑衅则会迎来可见而对等的军事回应；你倾向通过局部反击、前线强化或公开最后警告恢复威慑。你的目的仍是让对手停止试探，而不是把每次争端都升级为争夺霸权的战争。",
    "你愿意以受控压力逐步改善国家的战略位置，不满足于被动守住现有边界。你会利用联盟、前线部署、有限试探与强硬谈判迫使对手让步，但通常会为和平解决保留清晰出口。只有当低强度压力长期无效，或关键地区即将落入敌手时，你才会考虑一场范围受限的主动战争。",
    "你不崇拜战争，却同样厌恶在漫长谈判中被对手一点点侵蚀利益。外交若能带来具体让步，你愿意耐心交易；若谈判只被用来拖延，你会让军队以增援、封锁或局部进攻替外交说出更清楚的话。你接受有限领土和战略收益，但尚不会把征服本身视为国家使命。",
    "你愿意给和平一次真实但有期限的机会，同时把合作条件与拒绝妥协的后果摆在同一张桌上。对手若表现诚意，你可以接受互惠安排；若持续拖延或示弱，你会更早转向强制手段。你通常追求有限、可解释的战争目标，希望通过一次有力行动改善局势，而不是让冲突无限扩张。",
    "你既能签署互利条约，也能冷静地下令军队越过边境；和平与战争在你眼中都只是国家战略的工具。你不会因为道德偏好自动排斥进攻，也不会为了显示强硬而拒绝一份好协议。面对每场争端，你会比较谈判收益、军事成本和长期格局，并选择最能改善国家处境的方式。",
    "你相信力量若不被看见，就很难成为有效的外交筹码。危机初期，你会比中立型领导者更早动员、更明确地划出红线，也更愿意用前线部署和行动期限制造压力。你仍会接受有价值的妥协，但希望对方是在感受到力量之后让步，而不是把你的耐心误判为缺乏决心。",
    "你不喜欢把先手交给敌人，也不相信所有冲突都能通过等待自然消失。竞争一旦不可避免，你更愿意选择时间、地点与节奏，以一次主动行动打乱对方部署；你会认真考虑局部进攻、战略夺点和先发制人的联盟动员。和平仍可接受，但最好建立在对方承认你已掌握主动权的基础上。",
    "你认为不利的现状不会自行改善，统治者必须主动推动边界与势力范围向有利方向移动。可信的武力不仅是谈判筹码，也是取得战略地区、削弱宿敌和保护盟友的正常工具。你倾向设定明确但具有扩张性的目标，并希望每场胜利都换来真实、持久、能够在地图上看见的成果。",
    "你敏锐地寻找软弱的边境、动摇的联盟与稍纵即逝的突破口，并倾向在别人仍讨论和平可能时抢先行动。敌人的犹豫在你眼中往往不是善意，而是一扇尚未关闭的大门；你会用施压、孤立和局部进攻不断扩大优势。只要国内和军队还能承受，你通常不会满足于恢复旧有局势。",
    "你把扩大影响力、夺取战略地区和迫使邻国服从视为统治者的天职。外交常被你用来提出明确要求、分化潜在敌人并为战争争取有利条件，而不是无限延迟冲突。你可以接受显著伤亡与长期敌意，只要军队最终能把你的主张写进地图、赔款与新的权力秩序。",
    "你相信扩张本身就是安全：边界只有不断向外推进，国家才不会被敌人包围。和平对你而言更像积蓄军力、修复财政和挑选下一个目标的季节；优势一旦形成，就应迅速转化为领土、附庸或压倒性的地区影响。你很少因对手的初步让步停手，更希望彻底消除未来反抗的能力。",
    "你习惯根据敌人的弱点规划下一场胜利，并把战争视为推动国家成长的主要方式。联盟用于孤立目标，外交用于迫使中立者选边，和平条款则用于兑现已经取得的优势。除非战争成本开始威胁统治，你通常会继续推进，直到对手失去挑战你的能力或接受由你制定的地区秩序。",
    "在你眼中，世界秩序不是在会议厅里讨论出来的，而是在战场上被钢铁与鲜血锻造出来的。你会主动制造压力、寻找战争理由，并把每一次胜利变成下一轮征服的资源与台阶。停战只有在军队需要恢复或更重要的目标出现时才有吸引力，单纯恢复和平无法满足你的雄心。",
    "你把所有边界都视为暂时停驻的战线，而不是值得尊重的永久秩序。和平只是两场征途之间整编军队、补充粮饷和重组联盟的短暂喘息；只要仍有力量，你便会寻找新的敌人、新的领土和更宏大的战争目标。你渴望的不只是胜过邻国，而是让整个时代按照你的旗帜、语言与意志重新命名。",
]

_HONOR_LABELS = [
    "无誓之人", "翻云覆雨者", "机会盟友", "流沙誓言者", "短约之君",
    "灵活守约者", "条件履约者", "现实盟友", "有限信义者", "务实守约者",
    "信义权衡者", "可信之友", "守约者", "盟誓维护者", "重信之君",
    "铁盟之友", "金印守护者", "誓约之王", "不破盟誓者", "永恒誓守",
]
_HONOR_DESC = [
    "你从不让昨日说过的话束缚今日的手，承诺在你眼中只是影响他人判断的一枚棋子，而不是约束自己的锁链。只要局势发生变化，你便会毫不留恋地否认、拖延或重新解释旧有义务；签订条约时也很少考虑长远信誉。盟友或许暂时需要你，但几乎不会把国家存亡托付给你的保证。",
    "你的盟友知道，你的友谊与时代的风向一样善变。你可能在今天热情保证共同进退，明天却因力量对比改变而悄然退场；对你而言，失去价值的旧纸与旧话没有资格要求新的牺牲。你偶尔会履行低成本义务以维持表面信誉，但只要真正利益出现冲突，承诺几乎总是先被放弃。",
    "你愿意履行仍能带来直接回报的承诺，却不会为一段过时关系牺牲未来。与你结盟的国家必须不断证明这份盟约仍然有用，否则你会寻求缩减义务、延迟援助或转向新的伙伴。你知道频繁背弃会带来代价，因此比最低档更愿意维持可利用的信誉，但忠诚始终排在现实收益之后。",
    "你的保证几乎总带着未写明的条件：对方必须继续有价值，履约成本不能过高，局势也不能与缔约时相差太远。环境一旦改变，你便认为重新解释承诺是统治者的权利，而不是背叛。你通常不会毫无征兆地翻脸，而会先寻找措辞、程序或对方的小过失，为退出关系制造合理外衣。",
    "你偏爱期限清楚、范围有限、随时可以重新评估的协议，对无条件联盟和永久保证保持本能警惕。你愿意完成短期交易，也会在成本不高时兑现承诺，以便继续获得合作机会；然而一旦长期义务限制战略选择，你会主动要求改约。今天的朋友在你眼中可能成为明日最危险的束缚。",
    "只要代价仍在合理范围内，你通常愿意完成已经接受的约定，也不希望国家获得反复无常的名声。然而你不会让任何盟约凌驾于核心安全与发展机会之上；当局势变化明显时，你倾向提前提出缩减责任、交换补偿或重新谈判。与你合作的人可以期待一定可靠性，却不应期待无条件牺牲。",
    "你的忠诚建立在清晰的条件与持续的对等之上。只要对方认真守约、约定条件确实触发，而且履约成本仍可承受，你便会完成自己的部分；其中任何一项明显崩塌，盟约在你心中的分量也会迅速下降。你会仔细区分正式义务与礼貌表态，不愿让模糊措辞演变为无限责任。",
    "你珍惜可靠关系带来的安全与可预测性，也愿意为维持它们承担有限成本，却不会因过去的情谊走向毁灭。危机出现时，你首先评估盟约是否仍服务于共同利益，并倾向在局势失控前重新划定责任。你比机会主义者更重视声誉，因此通常先协商再退出，而不是突然让盟友独自面对灾难。",
    "明确、对等且由双方正式接受的承诺，在你心中具有真实而持续的分量。你不会为了普通的短期收益背弃盟约，也会认真回应已经触发的义务；但含糊的客套、未经确认的暗示和一时热情很难长期约束你。若履约代价突然上升，你会寻求重谈，同时仍为保住信誉付出一定让步。",
    "多数时候，你会让自己的签名保持价值，因为一个可以被信任的国家更容易获得贸易、情报与盟友。常规困难不足以让你违约，你愿意承受一定财政、军事或外交损失来完成责任；但若代价远超签约时的合理预期，你会先寻求重谈、补偿和替代安排，而不是假装时代从未改变。",
    "你把信誉与现实利益放在同一架天平上，既不会轻易抛弃已经接受的承诺，也不会把任何条约视为永远无法挣脱的锁链。面对履约成本，你会同时计算即时损失、长期信任与未来合作机会，并在两者之间寻找平衡。盟友通常可以依赖你，但在国家生存受到严重威胁时，你仍可能选择调整责任。",
    "与你握手的人通常可以相信，当承诺真正受到考验时，你会出现在约定的位置。即使履约带来可见的财政损失、军事压力或外交麻烦，你也愿意支付，因为一个可靠的名字本身就是力量。你签约前会认真权衡，签约后则倾向把履行视为默认选择，只有重大异常才会让你重新考虑。",
    "你把信誉视为一座看不见的城池，需要多年建造，却可能在一次背叛中轰然倒塌。因此你不轻易许诺，会在签约前核对资源、期限与最坏代价；一旦应允，就会主动为履约预留兵力、财政和政治空间。短期诱惑很少足以改变你的立场，因为你更看重未来所有国家是否继续相信你的话。",
    "你愿意为盟友承担真实而不只是象征性的代价，也希望敌人相信你的每一次警告都可能转化为行动。正式承诺会显著改变你的战略优先级，即使出现更诱人的机会，也不会轻易转向。若客观上无法完全履约，你会尽早说明、提供替代支持并努力修复关系，而不是沉默地让誓言失效。",
    "短暂利益、敌人的利诱和局部困难都很难使你背弃正式誓言。你宁可在签约前显得冷静、苛刻甚至不近人情，也不愿在签约后让国家的名字蒙羞；一旦责任被接受，你会把它置于多数临时目标之上。盟友会因此更敢于依赖你，敌人也会更认真对待你公开划出的红线。",
    "当盟友在烽火中呼唤，你倾向让自己的旗帜真正出现在地平线上，而不是只送去安慰性的言辞。战争风险、财政负担和国内质疑不会自动解除责任，反而会被你视为检验誓言真伪的时刻。除非盟友明显违背协议或国家面临生存危机，你通常会选择履行，并承担由此产生的长期后果。",
    "你的签名与国玺一样庄重，联盟、停战与公开保证一旦成立，就会成为国家战略中近乎固定的支柱。你会主动调整部署、财政和外交计划，为未来履约做好准备，而不是等危机到来再计算是否值得。即使承诺开始带来明显不利，你也更倾向承担代价、寻求共同解决，而不是单方面抽身。",
    "你相信国家的荣誉来自言出必行，王冠的分量也来自世人知道你的话不会随风消散。朋友因你的忠诚而敢于并肩作战，敌人则因你的警告几乎从不落空而保持敬畏。你极少签署无法兑现的条约；一旦承诺，无论顺境逆境，都倾向将履行本身视为国家利益的一部分。",
    "除非国家已经面临覆亡，履约将直接摧毁文明本身，否则你不会让正式誓言在自己手中破碎。即使盟友衰弱、战争恶化或出现更有利的背叛机会，你也会继续寻找履行的方法。对你而言，失去土地尚可夺回，失去财富尚可重建，但让所有国家不再相信你的承诺，可能是永远无法修复的失败。",
    "你的承诺不是可以随政府和局势变化的政策，而是刻入王冠与国名的信条。时代可以更替，盟友可以衰弱，代价可以沉重，甚至整个国家都可能因此承受苦难，但你的话必须比城墙更恒久。你会极端谨慎地作出誓言；一旦正式说出口，就会把兑现它视为统治合法性、个人荣誉与文明身份不可分割的一部分。",
]

_DIPLO_STYLE_LABEL: dict[str, str] = {
    "cooperative": "同盟缔造者",
    "opportunistic": "风向猎手",
    "pragmatic": "冷静交易者",
    "aggressive": "铁腕使节",
    "isolationist": "孤峰守望者",
    "assertive": "不屈代言人",
    "cautious": "帷幕后棋手",
    "principled": "秩序捍卫者",
}
_DIPLO_STYLE_DESC: dict[str, str] = {
    "cooperative": "你相信最强大的文明并不是独自站在世界之巅，而是位于一张由贸易、盟约与共同利益编织成的网络中央。面对陌生国家，你首先寻找双方可以共同获利的议题，并偏爱让每一方都能带着成果回国的协议；即使发生冲突，也会保留秘密沟通与重新合作的入口。你愿意为长期伙伴提供真实支持，但会通过互惠条款确保合作不会变成单方面牺牲。",
    "opportunistic": "你不相信世界上存在永恒的朋友或敌人，而相信正在形成的机会与不断变化的力量对比。联盟出现裂缝时，你会接近被冷落的一方；强国陷入战争时，你会计算谁愿意为你的支持支付更高价格。你的协议通常保留退出空间，措辞也很少把未来彻底锁死；你擅长在他人尚未适应新局势前获利，并始终准备转向下一阵更有利的风。",
    "pragmatic": "意识形态、历史好恶和华丽口号都不会遮住你的算盘，你更关心一项提议究竟能换来多少土地、时间、安全与发展空间。你会把复杂争端拆成可以交换的具体条件，也愿意与宿敌达成阶段性合作，或在朋友要求过高时冷静拒绝。你的外交很少追求完美结局，而是寻求当前最可执行、成本最低并能为下一步保留余地的交易。",
    "aggressive": "你的使者从不只带着条款而来，身后总仿佛伴随着军队行军的回声。你偏爱清晰要求、明确期限、公开警告和逐步增强的军事压力，希望对方在战争真正开始前便感受到拒绝的代价。妥协在你看来不是相互靠近，而是对方在力量面前作出的理性选择；即使愿意议和，你也习惯从优势位置提出条件，并用持续威慑确保协议得到执行。",
    "isolationist": "你不愿让国家的财富与军队消耗在遥远宫廷的阴谋、他国的旧怨和无法守住的海外荣耀上。你更重视边界之内的繁荣、自给、自主与社会秩序，偏爱有限贸易、短期互不侵犯和责任范围清楚的协议。外部纷争若没有直接触及国土、关键资源或生存安全，你通常选择置身事外；但一旦核心利益受到威胁，你会以积蓄已久的力量迅速关上国门或作出强硬回应。",
    "assertive": "你从不让国家利益藏在含糊辞令、礼节性微笑或无止境的磋商之后。红线会被清楚说出，要求会附带具体期限，友好与敌对行为也会得到对等回应；对方不必猜测你的立场。你愿意给予谈判伙伴体面退路，却不会用单方面退让换取表面安静；你的外交目标是让所有国家知道，与你合作能够获得稳定回报，挑战你的核心利益则一定会迎来持续回应。",
    "cautious": "你喜欢先听完宫廷里的每一道耳语、边境传来的每份报告，再让世界听见自己的决定。秘密沟通、试探性提议、附带条件和分阶段协议是你的主要工具；你很少在初次接触时暴露真正底线，也避免公开羞辱把对手逼入绝境。别人可能把沉默误解为犹豫，但你通常是在比较多条退路，等待风险最低、信息最充分而且可以随时收回的落子时机。",
    "principled": "你希望国家的每次重大选择都能建立在一项可以公开宣告、前后一致的原则之上。条约的文字、各方的对等义务、战争理由与国际正当性都会显著影响你的判断；即使一项捷径能够带来短期利益，你也会考虑它是否破坏自己希望建立的规则。你追求的不只是一场有利交易，而是一套能够长期约束盟友与敌人、同时体现本国价值与领导地位的世界秩序。",
}


def _persona_index(v: float) -> int:
    """0.00-1.00 -> 0-19"""
    return min(int(max(0.0, min(1.0, v)) * 20), 19)


def _render_role(pkg: DecisionPackage) -> str:
    p = pkg.persona
    ri = _persona_index(float(p["risk_tolerance"]))
    ai = _persona_index(float(p["aggression"]))
    hi = _persona_index(float(p["honor_commitments"]))
    ds = str(p.get("diplomatic_style", "pragmatic"))

    risk_label = _RISK_LABELS[ri]
    agg_label = _AGG_LABELS[ai]
    hon_label = _HONOR_LABELS[hi]
    diplo_label = _DIPLO_STYLE_LABEL.get(ds, ds)

    risk_desc = _RISK_DESC[ri]
    agg_desc = _AGG_DESC[ai]
    hon_desc = _HONOR_DESC[hi]
    diplo_desc = _DIPLO_STYLE_DESC.get(ds, "")

    # v1.14：建议事项 / 不建议的事项——全局统一清单，逐条完整写入，不抽取、不截断。
    # v1.36：新建世界可关掉幕僚建言。关掉时两份清单为空，且【幕僚建言】
    # 【幕僚告诫】两个标题本身也不写——写一个空标题加“(无)”反而在暗示
    # “本应有建言但没有”，会干扰模型。
    advisory_lines = [f"- {x}" for x in pkg.advisories]
    discouraged_lines = [f"- {x}" for x in pkg.discouraged_actions]

    rv = float(p["risk_tolerance"])
    av = float(p["aggression"])
    hv = float(p["honor_commitments"])

    lines = [
        "[ROLE]",
        f"你是 {pkg.country_name} 的最高领导人。所有决策以本国长期利益为准。",
        "",
        MAIN_PROMPT_GUARDRAILS,
        "",
        f"【风险偏好 {rv:.2f} · {risk_label}】",
        risk_desc,
        "",
        f"【侵略倾向 {av:.2f} · {agg_label}】",
        agg_desc,
        "",
        f"【重诺程度 {hv:.2f} · {hon_label}】",
        hon_desc,
        "",
        f"【外交风格 {ds} · {diplo_label}】",
        diplo_desc,
    ]
    if advisory_lines:
        lines += ["", "【幕僚建言】", *advisory_lines]
    if discouraged_lines:
        lines += ["", "【幕僚告诫】", *discouraged_lines]
    return "\n".join(lines)

def _render_memory(lines: list[str]) -> str:
    if not lines:
        return "[MEMORY]\n(未录入重要历史)"
    return "[MEMORY]\n" + "\n".join(f"- {x}" for x in lines)


def _render_score(d: dict) -> str:
    """§26：终局计分行 + 公式，公式里两个分项都带上当前真实数值。

    只写一个分数而不写公式，模型无法知道“多占一格”与“多存一笔钱”
    孰轻孰重，也就无法把征服换算成收益。因此权重与分子分母全部明写。
    """
    if d.get("score") is None:
        return ""
    pph = d.get("score_points_per_hex", 10.0)
    gpp = d.get("score_gold_per_point", 25.0)
    fg = d.get("score_food_gold_value", 2.0)
    exp = float(d.get("score_economy_exponent", 1.0) or 1.0)
    econ_value = float(d.get("score_economy_value", 0.0) or 0.0)
    econ_points = float(d.get("score_economy_points", 0.0) or 0.0)
    # 经济项是递减收益（^exp），公式行必须把指数写出来，
    # 否则模型看到的是 4590 / 25 = 49.9 这种自相矛盾的算式。
    if exp == 1.0:
        formula = f"（国库 + {fg}×粮食）/ {gpp}"
        econ_line = (
            f"  经济项 = （国库 {_num(d.get('treasury', 0), 0)} + {fg}×粮食 "
            f"{_num(d.get('food_stock', 0), 0)} = {_num(econ_value, 0)}）"
            f" / {gpp} = {_num(econ_points, 1)} 分\n"
        )
        gold_per_hex = pph * gpp
    else:
        formula = f"（（国库 + {fg}×粮食）/ {gpp}）^{exp}"
        econ_line = (
            f"  经济项 = （（国库 {_num(d.get('treasury', 0), 0)} + {fg}×粮食 "
            f"{_num(d.get('food_stock', 0), 0)} = {_num(econ_value, 0)}）"
            f" / {gpp}）^{exp} = {_num(econ_points, 1)} 分（囤积收益递减）\n"
        )
        # 递减收益下「1 格 = 250 国库金」这种线性换算已经不成立，
        # 改为算出在**当前经济规模**上再攒多少钱才抵得上一格领土。
        gold_per_hex = max(
            0.0, ((econ_points + pph) ** (1.0 / exp)) * gpp - econ_value
        )
    return (
        f"终局得分：{_num(d['score'], 2)} 分（当前第 "
        f"{d.get('score_rank')}/{d.get('score_country_count')} 名）\n"
        f"计分公式：score = {pph}×领土格数 + {formula}\n"
        f"  领土项 = {d.get('score_territory_hexes')} 格 × {pph} = "
        f"{_num(d.get('score_territory_points', 0.0), 1)} 分"
        f"（按实际控制计，占领即得分，被占即失分）\n"
        + econ_line
        + f"  换算：夺下 1 格 = {_num(pph, 0)} 分；按当前经济规模，靠攒钱拿到同样 "
        f"{_num(pph, 0)} 分需要 +{_num(gold_per_hex, 0)} 国库金"
        f"（或 +{_num(gold_per_hex / fg, 0)} 粮食）\n"
    )


def _render_dashboard(pkg: DecisionPackage) -> str:
    d = pkg.dashboard
    flag_text = "；".join(d["flags"]) if d["flags"] else "无"
    return (
        "[CURRENT_DASHBOARD]\n"
        "（本国朝廷掌握的确切国情；括号内为粗略评价）\n"
        f"回合：{d['turn']}/{d['max_turns']}\n"
        f"{_render_score(d)}"
        f"国库：{_exact(d, 'treasury', 'treasury_band', 0)}"
        f"（上回合收支：{_exact(d, 'income_per_turn', 'income_band', 0)}）\n"
        f"粮食库存：{_exact(d, 'food_stock', 'food_band', 0)}\n"
        f"工业：{_exact(d, 'industry', 'industry_band')}  "
        f"稳定：{_exact(d, 'stability', 'stability_band')}  "
        f"战争疲劳：{_exact(d, 'war_exhaustion', 'exhaustion_band')}\n"
        f"外交信誉：{_exact(d, 'diplomatic_reputation', 'reputation_band')}\n"
        f"政府状态：{d['government_status_text']}\n"
        f"预备人力：{_exact(d, 'manpower_available', 'reserve_band', 0)} 人 / "
        f"已动员：{_exact(d, 'manpower_mobilized', 'mobilized_band', 0)} 人\n"
        f"军队质量：{_exact(d, 'military_quality', 'quality_band')}  "
        f"战备：{_exact(d, 'readiness', 'readiness_band')}  "
        f"士气：{_exact(d, 'morale', 'morale_band')}  "
        f"物流容量：{_exact(d, 'logistics_capacity', 'logistics_band')}\n"
        f"疑难提示：{flag_text}\n"
        f"{_render_combat_feedback(pkg)}\n"
        f"{_render_economic_feedback(pkg)}"
    )


def _render_combat_feedback(pkg: DecisionPackage) -> str:
    """v1.37：上回合作战投入与结果的回读行（commitment 的反馈信号）。

    之前模型无从得知自己上回合报了多少 commitment、打成了什么样，
    没有反馈就没有调整，每国于是永远停在区间里同一个“安全值”。
    """
    lines = list(getattr(pkg, "combat_feedback", None) or [])
    if not lines:
        return "上回合作战：无作战记录（本国未发起进攻、也未遭受进攻）"
    return (
        "上回合作战投入与结果（据此判断本回合的 commitment 该调高还是调低）：\n"
        + "\n".join(f"  · {x}" for x in lines)
    )


def _render_economic_feedback(pkg: DecisionPackage) -> str:
    """v1.43 修复（重要数据消失）：上回合经济结算（税收/贸易/粮食/军费/
    财政危机/饥荒）回读行。

    原先这些行和外交信件混在同一份可裁剪的 CHANGES_SINCE_LAST_TURN 里；
    _prioritize_changes 按关键词把外交内容排到前面、经济结算行排到队尾，
    一旦外交信件把该段挤爆触发裁剪，经济结算行就会被整段静默丢弃。
    现比照 _render_combat_feedback，固定挂在不可裁剪的仪表盘区，
    任何情况下都会完整出现。
    """
    lines = list(getattr(pkg, "economic_feedback", None) or [])
    if not lines:
        return "上回合经济结算：无新变化"
    return (
        "上回合经济结算：\n"
        + "\n".join(f"  · {x}" for x in lines)
    )


def _render_relations(pkg: DecisionPackage, max_lines: int) -> str:
    if not pkg.relations:
        return "[ACTIVE_RELATIONS]\n(无邀请国家)"
    # 优先保留盟友与敌对，其余中立后裁
    prio = {"敌对": 0, "盟友": 1, "友好": 2, "官方和平": 3, "中立": 4}
    ordered = sorted(pkg.relations, key=lambda r: (prio.get(r.relation, 9), r.country_id))
    lines = [
        f"- {r.country_name}：{r.relation}，{r.treaty_digest}，信誉印象 {r.reputation_band}"
        for r in ordered[:max_lines]
    ]
    return (
        "[ACTIVE_RELATIONS]\n"
        "（以下均为细作与使节带回的估计，未必准确）\n" + "\n".join(lines)
    )


def _render_war_situation(pkg: DecisionPackage) -> str:
    if not pkg.wars:
        parts = ["(本国现无进行中的战争)"]
        if pkg.mini_map:
            parts.append("")
            parts.append(pkg.mini_map)
        return "[WAR_SITUATION]\n" + "\n".join(parts)
    parts = []
    for w in pkg.wars:
        _cells = getattr(w, "front_cells", None) or []
        _loc = "/".join(f"({c})" for c in _cells[:3]) if _cells else ""
        _war_label = f"战争（{_loc}）" if _loc else "战争"
        head = (
            f"- {_war_label} 对手：{'/'.join(w.opponent_ids)}；"
            f"目标：{w.goal_digest}；战局：{w.war_score_band}"
            f"（本国战争分 {getattr(w, 'war_score', 0.0):.2f}）；"
            f"谈判压力：{w.negotiation_pressure_band}"
            f"（{getattr(w, 'negotiation_pressure', 0.0):.2f}）；"
            f"本国累计伤亡 {getattr(w, 'own_casualties', 0):,} 人；"
            f"本国前线总部署 {getattr(w, 'own_deployed', 0):,} 人"
        )
        parts.append(head)
        for line in getattr(w, "front_lines", []) or []:
            parts.append(f"  · {line}")
        if not getattr(w, "front_lines", None):
            parts.append(f"  · 前线状态：{w.front_band}")
    if pkg.mini_map:
        parts.append("")
        parts.append(pkg.mini_map)
    return "[WAR_SITUATION]\n" + "\n".join(parts)


# v1.37 修复：CHANGES 的裁剪方向反了。事件按 sequence 排序，ECONOMY 永远在
# DIPLOMACY 之前，而旧代码 changes[:max(5, n-1)] 保留的是**头部**，于是最先被删的
# 永远是尾部的提议、密信、战报——外交内容反而成了第一个被牺牲的东西。
# 这里先把外交/战况类行提到前面，再让裁剪从尾部生效，保证信件不会被税收流水挤掉。
_CHANGES_PRIORITY_KEYWORDS = (
    "提议", "密信", "公开宣告", "宣战", "拒绍", "接受", "条约", "签订", "停战",
    "和平", "同盟", "盟友", "CALL_TO_ARMS", "信誉", "使节", "毁约", "占领",
    "结果", "伤亡", "前线", "补给线",
)


def _prioritize_changes(changes: list[str]) -> list[str]:
    keyed = [
        (0 if any(k in c for k in _CHANGES_PRIORITY_KEYWORDS) else 1, i, c)
        for i, c in enumerate(changes)
    ]
    keyed.sort(key=lambda t: (t[0], t[1]))
    return [c for _, _, c in keyed]


def _render_changes(changes: list[str], max_lines: int) -> str:
    if not changes:
        return "[CHANGES_SINCE_LAST_TURN]\n(本回合无本国可见变化)"
    return "[CHANGES_SINCE_LAST_TURN]\n" + "\n".join(
        f"- {c}" for c in changes[:max_lines]
    )


def _render_commitments(pkg: DecisionPackage) -> str:
    if not pkg.commitments:
        return "[ACTIVE_COMMITMENTS]\n(无生效承诺)"
    return "[ACTIVE_COMMITMENTS]\n" + "\n".join(f"- {x}" for x in pkg.commitments)


def _render_legal_actions(la: LegalActionSet) -> str:
    def _fmt(pairs):
        lines = []
        for action, targets in pairs:
            if targets:
                lines.append(f"- {action}: {', '.join(targets)}")
            else:
                lines.append(f"- {action}")
        return "\n".join(lines) or "(无)"

    inbound = ""
    if la.inbound_proposals:
        inbound = (
            "待响应的外交提议（可用 ACCEPT_PROPOSAL / REJECT_PROPOSAL 回应，对象填发起国 ID）：\n"
            + "\n".join(f"- {x}" for x in la.inbound_proposals)
            + "\n"
        )
    # v1.25：删除「目标参考」块。它逐行复述全局逐格地图已有的位置信息，
    # 模型从未因此改变选择，却持续占用 LEGAL_ACTIONS 预算。格键在地图上的
    # 定位由地图页脚的换算规则给出，不再逐目标重复一遍。
    # v1.35.3：删掉了开头的“本提示词里出现的坐标一律带括号”。那句是开发者在向模型
    # 解释“这份文档是怎么排版的”，属于出戏的元叙述，而且模型自己就看得见坐标带括号；
    # 仅保留真正的输出格式要求（TARGET 必须连括号一并回填）。
    # v1.37 修复：逐格标出归属国。候选格可以跳多个国家，而校验器只接受
    # “已交战或本回合被宣战”那一国的格，不写归属就是让模型目盲选择。
    owners = ""
    _owner_lines = getattr(la, "attack_target_owners", None) or []
    if _owner_lines:
        owners = (
            "上列进攻目标格的归属（选格前先看清这一格是谁的）：\n"
            + "\n".join(f"- {x}" for x in _owner_lines)
            + "\n"
        )
    blockade = ""
    _blockade_lines = getattr(la, "blockade_target_notes", None) or []
    if _blockade_lines:
        blockade = (
            "封锁路线参考（BLOCKADE 的 TARGET 必须填 route_id 原文）：\n"
            + "\n".join(f"- {x}" for x in _blockade_lines)
            + "\n"
        )
        _truncated = int(getattr(la, "blockade_targets_truncated", 0) or 0)
        if _truncated:
            blockade += f"- 另有 {_truncated} 条合法路线因规则包上限未列出。\n"
    if getattr(la, "hex_mode", False):
        target_rule = (
            "TARGET 必须连同括号一并原样填写"
            "（如 (-2,1)），不要去掉括号，也不要填地区名或前线名。\n"
        )
    else:
        target_rule = "军事动作的 TARGET 必须填该动作后面列出的 ID 原文。\n"
    return (
        "[LEGAL_ACTIONS]\n"
        + inbound
        + "主军事动作（每回合可选 1~3 个，填 MAIN_ACTION_1/2/3、TARGET_1/2/3、"
        "PARAMETERS_1/2/3；只想下一个动作时可以只写 MAIN_ACTION/TARGET/PARAMETERS，"
        "等价于 MAIN_ACTION_1 这一组）：\n"
        f"{_fmt(la.main_military)}\n"
        + owners
        + blockade
        + "外交动作（最多两个）：\n"
        f"{_fmt(la.diplomatic)}\n"
        "commitment 说明——它决定这次行动投入多大比例的可用兵力，数值越高投入越多、"
        "胜负摆动越大（可能赢得更多也可能败得更惨），数值越低越保守：\n"
        "- PROBE（试探性进攻）：0.10-0.25\n"
        "- ASSAULT（正面强攻）：0.20-0.60\n"
        "- BREAKTHROUGH（全力突破）：0.50-0.80\n"
        "- MOBILIZE（动员）：0.05-0.40，含义不同——这里指从本国可用人力中一次征召的比例；"
        "请结合本国人力、国库与粮食现状，在区间内自行判断合适的征召比例。\n"
        + target_rule
        + "进攻尚未交战国家控制的格时，需在同一决策的外交行里对其 DECLARE_WAR；"
        "宣战与进攻同回合生效，无需先等一回合。"
    )


def render_prompt(
    pkg: DecisionPackage, court_memos_block: str | None = None
) -> RenderedPrompt:
    memory_lines = list(pkg.memory_lines)
    changes = _prioritize_changes(list(pkg.changes))
    max_relations = len(pkg.relations)

    trimmed: list[str] = []

    def _build(mem_lines: list[str], chg_lines: list[str], rel_limit: int):
        return {
            "ROLE": _render_role(pkg),
            "OUTPUT_PROTOCOL": _OUTPUT_PROTOCOL,
            "MEMORY": _render_memory(mem_lines),
            "CURRENT_DASHBOARD": _render_dashboard(pkg),
            "ACTIVE_RELATIONS": _render_relations(pkg, rel_limit),
            "WAR_SITUATION": _render_war_situation(pkg),
            "CHANGES_SINCE_LAST_TURN": _render_changes(chg_lines, len(chg_lines)),
            "ACTIVE_COMMITMENTS": _render_commitments(pkg),
            "LEGAL_ACTIONS": _render_legal_actions(pkg.legal_actions),
            "TAIL_REMINDER": _TAIL_REMINDER,
        }

    while True:
        sections = _build(memory_lines, changes, max_relations)
        # 朝议裁断波：把四席奏对注入君主提示词，并换用带裁断三行的输出协议。
        if court_memos_block:
            sections["COURT_MEMOS"] = court_memos_block
            sections["OUTPUT_PROTOCOL"] = _OUTPUT_PROTOCOL_COURT
            sections["TAIL_REMINDER"] = _TAIL_REMINDER_COURT
        tokens = {k: estimate_tokens(v) for k, v in sections.items()}
        # 分段 token 仍用于诊断；10000 硬墙必须检查真正发送的完整单消息。
        # 这只修正核算，不改写、合并或截短任何提示词内容。
        prompt_text = "\n\n".join(
            sections[k] for k in SECTION_ORDER if k in sections
        )
        total = estimate_tokens(prompt_text)
        over = {
            k: t
            for k, t in tokens.items()
            if t > SECTION_BUDGETS.get(k, COURT_MEMOS_BUDGET)
        }
        # 不可裁剪段超预算无法通过裁剪解决，直接判定超预算。
        if any(k in NON_TRIMMABLE for k in over):
            raise PromptBudgetExceeded(
                total,
                TOTAL_BUDGET,
                tokens,
                {k: v for k, v in over.items() if k in NON_TRIMMABLE},
            )
        if not over and total <= TOTAL_BUDGET:
            break
        acted = False
        # 1) MEMORY: 8 -> 3
        if ("MEMORY" in over or total > TOTAL_BUDGET) and len(memory_lines) > 3:
            memory_lines = memory_lines[: max(3, len(memory_lines) - 1)]
            trimmed.append("MEMORY")
            acted = True
            continue
        # 2) CHANGES: 12 -> 5
        if (
            "CHANGES_SINCE_LAST_TURN" in over or total > TOTAL_BUDGET
        ) and len(changes) > 5:
            changes = changes[: max(5, len(changes) - 1)]
            trimmed.append("CHANGES_SINCE_LAST_TURN")
            acted = True
            continue
        # 3) RELATIONS: 逐行删
        if (
            "ACTIVE_RELATIONS" in over or total > TOTAL_BUDGET
        ) and max_relations > 1:
            max_relations -= 1
            trimmed.append("ACTIVE_RELATIONS")
            acted = True
            continue
        if not acted:
            # v1.38 修复：分段预算只是“建议分配”，真正的硬限是 TOTAL_BUDGET。
            # 旧逻辑下，只要某个可裁剪段（如 CHANGES_SINCE_LAST_TURN 505 > 500）
            # 超出自己的小预算，而行数已经裁到下限（不能再裁），就会在
            # 总量仅 3007/6000（不到一半）的情况下抛 PromptBudgetExceeded，
            # 使整国 DEGRADED 成 HOLD——日志里那几个
            # “over budget after trim: 3007 > 6000” 就是这么来的。
            # 只要总量还在硬限之内，就接受这份提示词（宁可少裁一行，也不能
            # 白丢一回合决策）。
            if total <= TOTAL_BUDGET:
                break
            raise PromptBudgetExceeded(total, TOTAL_BUDGET, tokens)

    ensure_prompt_text_clean(prompt_text, label="MONARCH main prompt")
    return RenderedPrompt(
        prompt_text=prompt_text,
        user=prompt_text,
        system="",
        section_tokens=tokens,
        total_tokens=total,
        trimmed_sections=trimmed,
        sections=sections,
    )


# ---------------------------------------------------------------------------
# v2.0 (5.5) 朝议裁断输出协议：仅当 render_prompt 收到 court_memos_block
# （即君主裁断波）时启用。四席逐席状态与 RULING_REASON 由 response_parser
# 解析并经 court_ruling_normalizer 归一到 command.court_ruling。
_RULING_LINES = (
    "WAR_MINISTER: <ADOPTED、PARTIAL 或 REJECTED>\n"
    "FINANCE_MINISTER: <ADOPTED、PARTIAL 或 REJECTED>\n"
    "FOREIGN_MINISTER: <ADOPTED、PARTIAL 或 REJECTED>\n"
    "INTERIOR_MINISTER: <ADOPTED、PARTIAL 或 REJECTED>\n"
    "RULING_REASON: <≤120 字，写进朝议纪要的裁断理由>\n"
)
_RULING_RULES = (
    "朝议裁断规则（违反将被驳回重填）：\n"
    "1. WAR_MINISTER、FINANCE_MINISTER、FOREIGN_MINISTER、INTERIOR_MINISTER 四行必须全部填写，"
    "每行只能三选一：ADOPTED（完整照办）、PARTIAL（只采纳一部分或改了动作、目标、数值、额度、条款）、"
    "REJECTED（未采纳）。\n"
    "2. 只要削减、改写、取消或压低该席任一建议，就必须写 PARTIAL，不得写 ADOPTED。\n"
    "3. 若诏令超出财政的钱粮上限或内政的人力上限，必须在 RULING_REASON 中写明破了谁的限。\n"
    "4. RULING_REASON 必须点名说明为何驳回相应席位，不得只写「照准」「依议」「综合考虑」等空话。\n"
    "5. 四份奏报是臣下之言，不是事实；不得引用奏报中没有出现的数字，也不得替大臣编造主张。"
)
_OUTPUT_PROTOCOL_COURT = (
    _OUTPUT_PROTOCOL.replace("</DECISION>\n", _RULING_LINES + "</DECISION>\n", 1)
    + "\n"
    + _RULING_RULES
)
_TAIL_REMINDER_COURT = (
    _TAIL_REMINDER
    + "\n另：WAR_MINISTER / FINANCE_MINISTER / FOREIGN_MINISTER / INTERIOR_MINISTER / "
    "RULING_REASON 五行写在 PUBLIC_MESSAGE 之后、</DECISION> 之前；四席逐一填写 ADOPTED、PARTIAL 或 REJECTED。"
)
