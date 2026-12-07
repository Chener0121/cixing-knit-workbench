"""将已复核的对称单边衣片字段写入恒强 F4 原生衣片工艺表。"""
import os
import re
import struct
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path


PROFILE = "h3_7g52_trial"
PROFILE_12 = "h3_12g52_trial"
HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "原生模板" / "H3_7G52_1x1_空转1转.CXC"


@dataclass(frozen=True)
class Machine:
    gauge: int
    template: Path
    original_idle: int

    @property
    def width(self):
        return self.gauge * 52


MACHINES = {
    PROFILE: Machine(7, TEMPLATE, 1),
    PROFILE_12: Machine(12, HERE.parent / "12针新样单" / "CXC" / "H3_12G_原生309针33转.CXC", 0),
}
NAMES = {"front": "前片", "back": "后片", "sleeve": "袖片"}
ROW = struct.Struct("<d4i")
STRIDE = 128
BODY, NECK = 612, 5732
EMPTY = (0.0, 0, 1, 0, 0)
PLAIN, COTTON, BIND, CENTER_HOLE = 0, 3, 4, 14
COMMON_LIMITS = (
    "数字试制选用原生 F4 的1×1罗纹与起底空转1转；实际机上的上梳、过渡及后续圆筒按原单另行核对。",
    "夹位套针在轮廓表用双侧夹边收针表示；纱线、密度、牵拉和速度须按实际机器及试片确定。",
)
BODY_LIMITS = (
    "停肩首笔用 F4 棉纱记号；单嘴分领及圆领表用于数字展开。夹边扭叉的针床动作仍需另制。",
)
PART_LIMITS = {
    "front": ("前领首组无边分两行收已计足针数和领深；分两行的具体移圈顺序需另制。",),
    "back": ("后领位间纱挑孔及局部标注的针位分配需另行核对。",),
    "sleeve": ("如选中挑孔，须在展开图核对袖顶最终挑孔位置。",),
}
REFERENCE_FIELDS = {
    "style": "款号", "size": "尺码", "collar_gauge": "独立领贴针号",
    "collar_cast_on": "独立领贴起针", "collar_rib_structure": "领贴罗纹",
    "collar_rib_turns": "领贴转数", "collar_spacing": "领贴间纱",
}


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _clean(value):
    return unicodedata.normalize("NFKC", str(value)).strip() if value is not None else ""


def profile_for_gauge(raw, *, allow_composite=True):
    """按衣身针号匹配数字试制档，复合针号须人工选定。"""
    gauge = re.sub(r"\s+", "", _clean(raw)).lower()
    match = re.fullmatch(r"(?:针号:?)?(7|3[./、]5[./、]7|12)(?:针|g)?", gauge)
    if match and (allow_composite or match[1] in ("7", "12")):
        return PROFILE_12 if match[1] == "12" else PROFILE
    return None


def _fabric(raw):
    return re.sub(r"\s|罗纹", "", _clean(raw).lower()).replace("x", "×")


def outline_candidate(values):
    """发现珠地坑数版式；检查完整性在用户选中该模式后进行。"""
    names = [_fabric(values.get(f"{p}_{key}")) for p in NAMES for key in ("rib_structure", "body_structure")]
    pit_evidence = any("坑" in _clean(values.get(p + "_actions_original")) for p in NAMES)
    return "1×1珠地" in names and (pit_evidence or bool(_clean(values.get("needle_per_pit"))))


def _number(raw, title, low=1, high=10000):
    raw = _clean(raw)
    _check(re.fullmatch(r"[0-9]+", raw), f"{title}须填写整数")
    num = int(raw)
    _check(low <= num <= high, f"{title}应在 {low}–{high} 之间，当前为 {num}")
    return num


def _entries(raw):
    return [entry.strip() for entry in re.split(r"[;\r\n]+", _clean(raw)) if entry.strip()]


def _steps(raw, title, max_width):
    groups = []
    for entry in _entries(raw):
        cols = [x.strip() for x in entry.split(",")]
        _check(len(cols) == 4, f"{title}每组填 间隔,每侧针数,次数,边，各组用分号分开")
        groups.append(tuple(_number(x, f"{title}第{len(groups)+1}组{lab}", low, high)
                            for x, lab, low, high in zip(cols, ("间隔", "针数", "次数", "边"),
                                                       (1, 1, 1, 0), (10000, max_width, 10000, max_width))))
    _check(groups, f"缺少{title}的工艺组")
    return groups


def _stages(raw, title, count, max_width):
    items = []
    for entry in _entries(raw):
        cols = entry.split("/")
        _check(len(cols) == 2, f"{title}每段填 转/针，各段从下到上用分号分开")
        items.append((_number(cols[0], title + "转数"), _number(cols[1], title + "针数", high=max_width)))
    _check(len(items) == count, f"{title}本版需 {count} 段，当前 {len(items)} 段")
    return items


def _action_rows(groups, first_wait, sign, first_mark=PLAIN):
    rows = []
    for i, (interval, needles, repeat, edge) in enumerate(groups):
        change = sign * needles
        if i == 0 and (first_wait != interval or first_mark != PLAIN):
            rows.append((first_wait, change, 1, edge, first_mark))
            repeat -= 1
        if repeat:
            rows.append((interval, change, repeat, edge, PLAIN))
    return rows


def _turns(rows):
    return sum(turn * repeat for turn, _, repeat, _, _ in rows)


def _side_needles(rows):
    return sum(change * repeat for _, change, repeat, _, _ in rows)


def _equal(actual, expected, title):
    _check(actual == expected, f"{title}不相符：动作计算 {actual}，复核栏 {expected}")


def _at_action(rows, ordinal):
    elapsed = 0
    for interval, _, repeats, _, _ in rows:
        if ordinal <= repeats:
            return elapsed + ordinal * interval
        elapsed += repeats * interval
        ordinal -= repeats
    raise ValueError("停肩开领序号超出停肩动作总数")


@dataclass
class Plan:
    part: str
    cast: int
    rib: int
    cast_wrap: int
    total: int
    left_top: int
    right_top: int
    center: int
    body: list
    neck: list


def _plan(values, part, machine):
    def val(suffix):
        return values.get(part + "_" + suffix)

    def num(suffix, label, low=1, high=10000):
        return _number(val(suffix), label, low, high)

    def steps(suffix, label):
        return _steps(val(suffix), label, machine.width)

    cast = num("cast_on", "开针", high=machine.width)
    rib = num("rib_turns", "罗纹转数")
    wrap = re.sub(r"\s+", "", _clean(val("cast_wrap")))
    _check(wrap in ("", "模板默认", "面1支包"), "起口包针已支持“面1支包”或“模板默认”，其他做法须另行制版")
    cast_wrap = 0 if wrap == "面1支包" else -1
    _check(_clean(val("body_structure")) == "单边", "本档仅实现单边大身组织，须按纸单核对")
    rib_structure = _fabric(val("rib_structure"))
    _check(rib_structure == "1×1", "本档仅实现 1×1 罗纹，请填写已核对的罗纹组织")
    total = num("body_turns", "身片总转数")
    stages = _stages(val("stages"), "阶段栏", 3 if part == "sleeve" else 6, machine.width)
    bind = num("bind_off", "夹位每侧套针数", high=machine.width)

    if part == "sleeve":
        plus = _action_rows(steps("increase_rows", "袖身加针"),
                            num("increase_first", "首笔加针等候转数"), 1)
        cap = _action_rows(steps("cap_rows", "袖山收针"),
                           num("cap_first", "袖山首笔收针等候转数"), -1)
        before = num("before_cap", "套针前平织转数")
        finish = num("cap_finish", "袖顶平织转数")
        width = cast + 2 * _side_needles(plus)
        tip = width - 2 * bind + 2 * _side_needles(cap)
        _equal((_turns(plus), width), stages[0], "袖身加针阶段（转、针）")
        _equal((before, width), stages[1], "套针前平织阶段（转、针）")
        _equal((_turns(cap) + finish, tip), stages[2], "袖山阶段（转、针）")
        mark = _clean(val("top_mark"))
        _check(mark in ("中挑孔", "无"), "袖顶记号须按图填写“中挑孔”或“无”")
        body = plus + [(before, -bind, 1, 0, BIND)] + cap + [(finish, 0, 1, 0, CENTER_HOLE if mark == "中挑孔" else PLAIN)]
        left, right, center, neck = tip // 2, tip - tip // 2, 0, []
    else:
        arm = _action_rows(steps("arm_rows", "夹位收针"),
                           num("arm_first", "夹位首笔收针等候转数"), -1)
        middle = num("middle_turns", "夹位上方平织转数")
        shoulder_first = num("shoulder_first", "首笔停肩等候转数")
        shoulder_end = num("shoulder_finish", "齐织转数")
        shoulders = _action_rows(steps("shoulder_rows", "停肩"),
                                 shoulder_first, -1, COTTON)
        neck_steps = steps("neck_rows", "分领收针")
        _check(all(edge == 0 for _, _, _, edge in neck_steps),
               "本试制档已核实的独立领部做法为无边收领或停针，各组边宽须为 0；有边领部须另行制版")
        neck = _action_rows(neck_steps, num("neck_first", "首笔收领等候转数"), 1)
        neck.append((num("neck_finish", "领顶平织转数"), 0, 1, 0, PLAIN))
        center = num("center", "分领中央针数", high=machine.width)
        width = cast - 2 * bind + 2 * _side_needles(arm)
        shoulder_width = -_side_needles(shoulders)
        left = num("shoulder_left", "左肩停针总数", high=machine.width)
        right = num("shoulder_right", "右肩停针总数", high=machine.width)
        _equal(cast, stages[0][1], "身片开针")
        _equal((_turns(arm), width), stages[1], "夹位收针阶段（转、针）")
        _equal((middle, width), stages[2], "夹位上方阶段（转、针）")
        _equal((shoulder_first, width), stages[3], "至首笔停肩（转、针）")
        _equal((shoulder_width, shoulder_width), (left, right), "双肩分配")
        tip = width - left - right
        _equal((_turns(shoulders) - shoulder_first + shoulder_end, tip), stages[4], "停肩阶段（转、针）")
        _equal(center + 2 * _side_needles(neck), tip, "领口中央及两侧总针数")
        _equal((_turns(neck), tip), stages[5], "并行领表（转、针）")
        _equal(_turns(neck), num("neck_turns", "领深转数"), "领深")
        split = num("neck_split_at", "身片开始分领时的累计转数")
        _equal(total - _turns(neck), split, "领部与身片顶部对齐")
        if part == "back" and _clean(val("neck_shoulder_index")):
            n = num("neck_shoulder_index", "开始分领的停肩次数")
            _equal(sum(t for t, _ in stages[:3]) + _at_action(shoulders, n), split, "按停肩序号计算开领高度")
        if part == "front" and _clean(val("neck_middle_offset")):
            elapsed = num("neck_middle_offset", "夹位后开领转数", low=0)
            _check(elapsed <= middle, "前领起点超出夹位后平织段")
            _equal(sum(t for t, _ in stages[:2]) + elapsed, split, "按夹位后平织计算开领高度")
        body = [(stages[0][0], -bind, 1, 0, BIND)] + arm + [(middle, 0, 1, 0, PLAIN)]
        body += shoulders + [(shoulder_end, 0, 1, 0, PLAIN)]
        # F4 的终端左右留针与纸单肩停针是两个独立的字段。肩针已在主体中逐笔收完。
        left = right = 0
    return Plan(part, cast, rib, cast_wrap, total, left, right, center, body, neck)


def _check_plan(plan, machine):
    _equal(_turns(plan.body), plan.total, "主体累计转数")
    _check(len(plan.body) <= 20 and len(plan.neck) <= 12, "超过恒强 F4 主体20行或领表12行容量")
    width = plan.cast
    for _, change, repeats, edge, _ in plan.body:
        end_width = width + 2 * change * repeats
        _check(1 <= end_width <= machine.width, f"累计针数越过 {machine.gauge} 针/英寸试制档的 {machine.width} 针范围")
        _check(2 * edge <= min(width, end_width), "相应针段的边宽大于工作针数")
        width = end_width


def _outline_plan(values, part, machine):
    """珠地按坑下数纸。按实录重建几何形状；本模式把主体展开为平针。"""
    def val(suffix):
        return values.get(part + "_" + suffix)

    def num(suffix, label):
        return _number(val(suffix), label)

    def rows(suffix, label):
        return _steps(val(suffix), label, machine.width)

    _check(_fabric(val("rib_structure")) == _fabric(val("body_structure")) == "1×1珠地",
           "该轮廓模式要求本片大身和脚／咀原稿均为1×1珠地")
    cast = _number(val("cast_on"), "开针", high=machine.width)
    rib = num("rib_turns", "罗纹转数")
    wrap = re.sub(r"\s+", "", _clean(val("cast_wrap")))
    _check(wrap in ("模板默认", "面1支包"), "请核实包针，填“面1支包”或明确选择“模板默认”")
    total = num("body_turns", "身片总转数")
    stages = _stages(val("stages"), "珠地纸单阶段", 3 if part == "back" else 4, machine.width)
    unit = _number(values.get("needle_per_pit"), "每坑折合针数", high=machine.width)
    bind = num("bind_off", "平套每侧折合针数")
    _equal(num("bind_pits", "原单每侧套针坑数") * unit, bind, "平套的坑数换算")
    working_edge = num("edge_pits", "原单夹边坑数") * unit
    signed_groups, neck, center = [], [], 0
    if part == "sleeve":
        inc_steps = rows("increase_rows", "袖身加针")
        cap_steps = rows("cap_rows", "袖山减针")
        signed_groups = [(1, inc_steps), (-1, cap_steps)]
        _check(all(edge == 0 for _, _, _, edge in inc_steps) and
               all(edge == working_edge for _, _, _, edge in cap_steps), "袖身或袖山边宽与纸面的坑边换算不同")
        plus = _action_rows(inc_steps, num("increase_first", "首次加针等候"), 1)
        cap = _action_rows(cap_steps, num("cap_first", "袖山首次减针等候"), -1)
        width = cast + 2 * _side_needles(plus)
        tip = width - 2 * bind + 2 * _side_needles(cap)
        before, finish = num("before_cap", "袖山前直织"), num("cap_finish", "袖顶直织")
        _equal((_turns(plus), width), stages[0], "袖加针段")
        _equal((before, width), stages[1], "平套前平织")
        # 袖山最后一次动作至狭袖顶阶段线之间，纸单允许包含若干直织转。
        after_last = stages[2][0] - _turns(cap)
        _check(0 <= after_last < finish, "袖山阶段线须在最后一笔收针后且在袖顶平织结束前")
        _equal((tip, finish - after_last, tip), (stages[2][1], *stages[3]), "袖山至袖顶转数及宽度")
        body = plus + [(before, -bind, 1, 0, BIND)] + cap + [(finish, 0, 1, 0, PLAIN)]
        left, right = tip // 2, tip - tip // 2
    else:
        arm_steps, shoulder_steps = rows("arm_rows", "夹收"), rows("shoulder_rows", "肩部动作")
        signed_groups = [(-1, arm_steps), (-1, shoulder_steps)]
        _check(all(edge == working_edge for _, _, _, edge in arm_steps) and
               all(edge == 0 for _, _, _, edge in shoulder_steps), "夹边或肩边宽与原单坑边换算不同")
        arm = _action_rows(arm_steps, num("arm_first", "首次夹收等候"), -1)
        # 首组单扒收和随后停针均只表达纸面外缘的几何减针。
        first, finish = num("shoulder_first", "首笔肩部动作前平织"), num("shoulder_finish", "肩顶平织")
        shoulder = _action_rows(shoulder_steps, first, -1)
        width = cast - 2 * bind + 2 * _side_needles(arm)
        shoulder_needles = -_side_needles(shoulder)
        _equal((shoulder_needles, shoulder_needles),
               (num("shoulder_left", "左肩针数"), num("shoulder_right", "右肩针数")), "两侧肩宽")
        tip = width - 2 * shoulder_needles
        middle = num("neck_middle_offset", "夹收后至中停平织") if part == "front" else 0
        _equal(cast, stages[0][1], "衣身开针")
        _equal((_turns(arm) + middle + first, width), stages[1], "夹收至首肩阶段")
        _equal((_turns(shoulder) - first + finish, tip), stages[2], "肩顶阶段")
        body = [(stages[0][0], -bind, 1, 0, BIND)] + arm
        if middle:
            body.append((middle, 0, 1, 0, PLAIN))
        body += shoulder + [(finish, 0, 1, 0, PLAIN)]
        if part == "front":
            neck_steps = rows("neck_rows", "前领")
            signed_groups.append((-1, neck_steps))
            _check(all(edge == 0 for _, _, _, edge in neck_steps), "当前仅支持无边的独立领部轮廓")
            neck = _action_rows(neck_steps, num("neck_first", "前领首次收针等候"), 1)
            neck.append((num("neck_finish", "前领末端平织"), 0, 1, 0, PLAIN))
            center = num("center", "中央开领针数")
            split = num("neck_split_at", "开领累计转数")
            _equal(center + 2 * _side_needles(neck), tip, "前领总宽")
            _equal((_turns(neck), tip), stages[3], "并行前领阶段")
            _equal(_turns(neck), num("neck_turns", "前领深"), "前领深")
            _equal((stages[0][0] + _turns(arm) + middle, total - _turns(neck)), (split, split), "中停高度")
            left = right = 0
        else:
            _check(not any(_clean(val(k)) for k in ("neck_rows", "center", "neck_turns")), "本模式后片为平上缘；独立后领须另行处理")
            left, right = tip // 2, tip - tip // 2
    # 分开验证纸单以「坑」写的减针和以「支」写的袖加针，不能将针数再乘一次。
    read_steps = []
    for raw in _entries(val("actions_original")):
        cleaned = re.sub(r"\s+", "", raw).replace("−", "-")
        match = re.match(r"^(\d+)([-+])(\d+)(坑)?([-+])(\d+)(?![.\d])", cleaned)
        _check(match and match[2] == match[5], f"动作原文须保留顺序、符号及坑单位：{raw}")
        sign = 1 if match[2] == "+" else -1
        read_steps.append((sign, int(match[1]), int(match[3]) * (unit if match[4] else 1), int(match[6])))
    normalized = [(sign, t, n, k) for sign, group in signed_groups for t, n, k, _ in group]
    _equal(normalized, read_steps, "原动作与按坑/按针折算的各组")
    return Plan(part, cast, rib, 0 if wrap == "面1支包" else -1, total, left, right, center, body, neck)


def _review(values, machine, mode="standard"):
    errors, plans = [], []
    profile = MACHINES.get(machine)
    if profile is None:
        return [], ["请选择并确认 H3 7针或12针、52英寸三系统无起底板数字试制档"]
    if mode not in ("standard", "outline"):
        return [], ["请选择已支持的完整单边工艺或素组织轮廓试制模式"]
    printed = profile_for_gauge(values.get("gauge_text"))
    if printed is None:
        errors.append("身片纸单针号须为已核对的 7、3.5.7 或 12，领贴针号不能作身片针号")
    elif printed != machine:
        errors.append(f"身片纸单针号与所选 {profile.gauge} 针/英寸试制档不匹配")
    for part in NAMES:
        try:
            plan = _outline_plan(values, part, profile) if mode == "outline" else _plan(values, part, profile)
            _check_plan(plan, profile)
            plans.append(plan)
        except ValueError as err:
            errors.append(NAMES[part] + "：" + str(err))
    return plans, errors


def validate_shapes(values, machine, *, mode="standard"):
    """返回阻止生成的问题列表；空列表表示数值和工艺表容量校验通过。"""
    return _review(values, machine, mode)[1]


def _blank_template(profile, override):
    original = profile.template.read_bytes()
    if override is not None:
        _check(Path(override).read_bytes() == original, "模板与本试制档实际导出的 1×1 空白工艺设置不同")
    _check(len(original) == 15726 and struct.unpack_from("<i", original)[0] == 10,
           "恒强空白模板版本或长度不符")
    _check(struct.unpack_from("<5i", original, 356) == (20, 20, 12, 12, 6), "原生模板工艺栏容量不同")
    for off, expected in ((28, 1), (32, -1), (36, 4), (44, 1), (48, 1),
                          (176, profile.original_idle), (476, 0), (484, 0)):
        _check(struct.unpack_from("<i", original, off)[0] == expected, f"原生模板的工艺初始项 {off} 不同")
    for start, count in ((BODY, 20), (BODY + 20 * STRIDE, 20), (NECK, 12), (NECK + 12 * STRIDE, 12)):
        _check(all(ROW.unpack_from(original, start + i * STRIDE) == EMPTY for i in range(count)),
               "原生模板包含既有身片或领部动作")
    return original


def _encode(plan, original):
    buf = bytearray(original)
    struct.pack_into("<4i", buf, 4, plan.cast, plan.left_top, plan.right_top, plan.center)
    struct.pack_into("<f", buf, 24, plan.rib)
    struct.pack_into("<i", buf, 32, plan.cast_wrap)
    struct.pack_into("<i", buf, 176, 1)  # 已用原生 F4 核实的试制起底空转1转。
    if plan.neck:
        # 原生圆领、单嘴、分领先后展开；右侧随对称选项生成。
        for offset, val in ((36, 3), (476, 1), (484, 1)):
            struct.pack_into("<i", buf, offset, val)
    for start, cap, rows in ((BODY, 20, plan.body), (NECK, 12, plan.neck)):
        for i, row in enumerate(rows):
            ROW.pack_into(buf, start + i * STRIDE, *row)
        _check([ROW.unpack_from(buf, start + i * STRIDE) for i in range(cap)]
               == rows + [EMPTY] * (cap - len(rows)), "输出的 F4 动作行回读不一致")
    _check(struct.unpack_from("<4i", buf, 4) == (plan.cast, plan.left_top, plan.right_top, plan.center)
           and struct.unpack_from("<f", buf, 24)[0] == plan.rib and
           struct.unpack_from("<i", buf, 32)[0] == plan.cast_wrap, "开针、罗纹、包针或留针数值回读不一致")
    return bytes(buf)


def _publish(path, payload):
    # 并发运行不覆盖既有文件；中断后可复用已写完且回读相同的件。
    if not path.exists():
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
                temp = Path(handle.name)
                handle.write(payload)
            try:
                os.link(temp, path)
            except FileExistsError:
                pass
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    if path.read_bytes() != payload:
        raise FileExistsError(f"输出中已有不同内容，请选择新的试制目录：{path}")


def _references(values, part):
    """原文独立保留；这些字符串不直接写入机器的动作栏。"""
    keys = dict(REFERENCE_FIELDS)
    for suffix, label in (("rib_slant", "斜针说明"), ("start_instruction", "上梳及过渡")):
        keys[part + "_" + suffix] = label
    if part != "sleeve":
        keys[part + "_split_cue"] = "开领原句（其数值另行参与核验）"
        keys[part + "_twist"] = "夹边扭叉"
    if part == "back":
        keys["back_neck_annotation"] = "后领间纱旁的局部针位"
    return {label: _clean(values.get(key)) for key, label in keys.items() if _clean(values.get(key))}


def write_shapes(values, output_dir, machine, template=None, *, mode="standard"):
    """由已复核的字段生成三个 CXC；返回可交给 shape_cad 的衣片与工艺说明。"""
    plans, errors = _review(values, machine, mode)
    if errors:
        raise ValueError("\n".join(errors))
    profile = MACHINES[machine]
    original = _blank_template(profile, template)
    folder = Path(output_dir).resolve()
    products = []
    for plan in plans:
        designation = "珠地纸单_素组织轮廓" if mode == "outline" else "轮廓试制"
        path = folder / f"{NAMES[plan.part]}_{plan.cast}针_{plan.total}转_{designation}.CXC"
        payload = _encode(plan, original)
        if path.exists() and path.read_bytes() != payload:
            raise FileExistsError(f"输出中已有不同内容，请选择新的试制目录：{path}")
        products.append((plan, path, payload))
    folder.mkdir(parents=True, exist_ok=True)
    result = []
    for plan, path, payload in products:
        _publish(path, payload)
        details = (f"数字试制使用 H3、{profile.gauge}针/英寸、52英寸、三系统无起底板。",)
        if mode == "outline":
            kind = {"back":"后片依纸面平上缘收至肩中央分配，不加后领表。",
                    "front":"前领按纸单中央分领与领深单嘴展开；领位间纱挑吼需另制。",
                    "sleeve":"袖山减针至肩带宽后直织到顶，具体袖肩的连接需另制。"}[plan.part]
            limitations = details + ("仅为素组织三片数字轮廓：用普通1×1罗纹和单边展示几何尺寸，未编入纸单的1×1珠地。",
                        "平套、单扒收和停针按外缘针数变化表示；真实起底、后道圆筒、纱线、密度与牵拉需另制。",
                        kind)
        else:
            limitations = details + COMMON_LIMITS + (BODY_LIMITS if plan.neck else ()) + PART_LIMITS[plan.part]
        result.append(dict(part=plan.part, cxc_path=str(path), needles=plan.cast, turns=plan.rib,
                           machine_profile=machine, fabric_mode=mode, cast_wrap="面1支包" if plan.cast_wrap==0 else "模板默认",
                           body_turns=plan.total, neck_turns=_turns(plan.neck), center=plan.center,
                           body_rows=plan.body, neck_rows=plan.neck, limitations=list(limitations),
                           reference_fields=_references(values, plan.part)))
    return result
