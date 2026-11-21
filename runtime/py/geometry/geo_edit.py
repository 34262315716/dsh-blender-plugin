# -*- coding: utf-8 -*-
"""几何编辑 op 层（geo_*）：把 K.dsh_geo_api 的机制层函数包装成可 dispatch 的编辑操作。

**为什么需要这一层**：geo.py 是机制层，所有函数收的是 bpy 对象（如 `bevel(ob, ...)`）。
plan 通道从模型收到的只有 JSON（字符串/数字），传不了对象，所以这里补的是
「名字 → 对象解析」+ 统一回执，几何行为一律交给 geo.py，本模块不复制任何几何实现。

定位边界：本模块只做**局部编辑**（倒角/布尔/开孔/开槽/镜像/阵列/合并），
不做形体还原（shape_*/vehicle_*）、不做网格治疗（fix_*）、不做雕刻（sculpt_*）。

所有 op 回执带 tri_before / tri_after，便于"改完面数变了多少"这类可复算证据。
"""
import sys

import bpy
from mathutils import Vector

GEO_EDIT_VERSION = 1

_K = sys.modules.get("dsh_rt_kernel")
_KIT = getattr(_K, "dsh_kit", None)
if _KIT is None:
    raise RuntimeError("geo_edit.py 需要共享内核 K.dsh_kit（由 KERNEL_BOOTSTRAP 注入）")
_GEO = getattr(_K, "dsh_geo_api", None)
if _GEO is None:
    raise RuntimeError("geo_edit.py 需要 K.dsh_geo_api（geo.py 机制层，由 KERNEL_BOOTSTRAP 保证在场）")
_j = _KIT.j
_err = _KIT.err
_units = _KIT.units


def _objs(names, what="objects"):
    """名字（单个或列表）→ 网格对象；缺失或非网格直接报错，不静默跳过。"""
    if isinstance(names, str):
        names = [names]
    if not names:
        raise ValueError("geo_edit: %s 不能为空" % what)
    out = []
    missing = []
    for n in names:
        ob = bpy.data.objects.get(str(n))
        if ob is None or ob.type != "MESH":
            missing.append(str(n))
        else:
            out.append(ob)
    if missing:
        raise ValueError("geo_edit: 找不到网格对象 %s（%s）" % (missing, what))
    return out


def _one(name):
    return _objs([name], "object")[0]


def _tris(objs):
    return _GEO["tri_count"](objs)


def _mm(v):
    return float(v) / (_units() or 1000.0)


def bevel(objects, width_mm=0.5, segments=2, angle_deg=40.0):
    """倒角：对一批对象加 Bevel 并就地应用（开孔/切槽后收边最常用）。"""
    obs = _objs(objects)
    before = _tris(obs)
    for ob in obs:
        _GEO["bevel"](ob, width_mm=float(width_mm), segments=int(segments), angle_deg=float(angle_deg))
    return _j({"ok": True, "op": "bevel", "objects": [o.name for o in obs],
               "width_mm": float(width_mm), "segments": int(segments), "angle_deg": float(angle_deg),
               "tri_before": before, "tri_after": _tris(obs)})


def boolean(target, cutter, op="DIFFERENCE", keep_cutter=True, verify=True):
    """布尔：差分/并集/交集。默认保留切具副本（keep_cutter），可复算、可回退。"""
    t = _one(target)
    c = _one(cutter)
    before = _tris([t, c])
    _GEO["boolean"](t, c, op=str(op).upper(), delete_cutter=not bool(keep_cutter), verify=bool(verify))
    survivors = [t.name] + ([c.name] if keep_cutter else [])
    return _j({"ok": True, "op": "boolean", "target": t.name, "cutter": c.name,
               "operation": str(op).upper(), "keep_cutter": bool(keep_cutter),
               "objects": survivors, "tri_before": before, "tri_after": _tris([t])})


def hole_cut(target, holes, verify=True):
    """批量开孔（一次布尔）：holes 每项 {center:[x,y,z], axis:"X|Y|Z", r:mm, length:mm} 或 [[x,y,z],[x,y,z],r]。"""
    t = _one(target)
    holes = holes or []
    if not holes:
        raise ValueError("geo_edit: holes 不能为空")
    before = _tris([t])
    norm = []
    for h in holes:
        if isinstance(h, dict):
            norm.append({"center": [_mm(x) for x in h.get("center", (0.0, 0.0, 0.0))],
                         "axis": str(h.get("axis", "X")).upper(),
                         "r": _mm(h["r"]), "length": _mm(h["length"])})
        else:
            norm.append([[_mm(p) for p in h[0]], [_mm(p) for p in h[1]], _mm(h[2])])
    _GEO["hole_cut"](t, norm, verify=bool(verify))
    return _j({"ok": True, "op": "hole_cut", "target": t.name, "holes": len(norm),
               "objects": [t.name], "tri_before": before, "tri_after": _tris([t])})


def slots_cut(target, slots, verify=True):
    """批量开槽（一次布尔）：slots 每项 = [[x0,x1],[y0,y1],[z0,z1]]（mm）。"""
    t = _one(target)
    slots = slots or []
    if not slots:
        raise ValueError("geo_edit: slots 不能为空")
    before = _tris([t])
    norm = [[[_mm(v) for v in axis] for axis in s] for s in slots]
    _GEO["slots_cut"](t, norm, verify=bool(verify))
    return _j({"ok": True, "op": "slots_cut", "target": t.name, "slots": len(norm),
               "objects": [t.name], "tri_before": before, "tri_after": _tris([t])})


def mirror(object, axis="Y", name=None):
    """镜像：复制一份并沿轴翻转（负缩放就地落地、法线已翻转）。"""
    ob = _one(object)
    dup = _GEO["mirror"](ob, axis=str(axis).upper(), name=name)
    return _j({"ok": True, "op": "mirror", "source": ob.name, "object": dup.name,
               "axis": str(axis).upper(), "objects": [dup.name], "tri_after": _tris([dup])})


def linear_array(object, count, offset_mm, name=None):
    """直线阵列：offset_mm 是相邻两件之间沿 [x,y,z] 的位移（毫米）。"""
    ob = _one(object)
    n = int(count)
    if n < 1:
        raise ValueError("geo_edit: count 必须 >= 1")
    if len(offset_mm) != 3:
        raise ValueError("geo_edit: offset_mm 必须是 [x,y,z] 三个数")
    off = Vector([_mm(v) for v in offset_mm])
    made = _GEO["linear_array"](ob, n, off, name=name)
    names = [o.name for o in made]
    return _j({"ok": True, "op": "linear_array", "source": ob.name, "object": names[0],
               "objects": names, "count": len(names),
               "offset_mm": [float(v) for v in offset_mm], "tri_after": _tris(made)})


def join(objects, name=None):
    """合并：把多个网格并成一个（布尔前把切具合成一个可以少跑几次）。"""
    obs = _objs(objects)
    if len(obs) < 2:
        raise ValueError("geo_edit: join 至少需要两个对象")
    before = _tris(obs)
    # 名字必须先取：join 会把除基件以外的对象删掉，事后再读 .name 会拿到已移除的 StructRNA。
    source_names = [o.name for o in obs]
    out = _GEO["join"](obs, name=name)
    return _j({"ok": True, "op": "join", "sources": source_names,
               "object": out.name, "objects": [out.name],
               "tri_before": before, "tri_after": _tris([out])})


def geo_edit_help():
    """速查：本层只做局部编辑，几何实现在 geo.py。"""
    return _j({
        "api": "dsh_geo_edit_api",
        "version": GEO_EDIT_VERSION,
        "ops": ["bevel", "boolean", "hole_cut", "slots_cut", "mirror", "linear_array", "join"],
        "unit": "所有 *_mm 参数按毫米解释，内部按场景单位换算（B 默认 1 unit = 1 m）",
        "receipt": "每个 op 回 tri_before / tri_after，改完面数必变才算改到了东西",
        "not_here": ["形体还原 → shape_*/vehicle_*", "网格治疗 → fix_*", "雕刻 → sculpt_*",
                     "基本体/放样 → 仍走 geo.py 的 box/cyl/tube/prism/loft（暂无 op 包装）"],
    })


# 注册：dispatch key 必须写成字面量字典 —— scripts/catalog_dispatch_keys.py 用 ast 解析这里，
# 指向变量的间接写法会在契约放行测试里报 "literal ops dict not found"。
_KIT.register("geo_edit", GEO_EDIT_VERSION, {
    "bevel": bevel, "boolean": boolean, "hole_cut": hole_cut, "slots_cut": slots_cut,
    "mirror": mirror, "linear_array": linear_array, "join": join, "help": geo_edit_help,
}, extra={"help_text": geo_edit_help})
