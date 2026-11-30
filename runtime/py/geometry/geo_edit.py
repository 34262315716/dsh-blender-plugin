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
    # 名字先存下来：delete_cutter 会把 cutter 对象从 bpy.data 里移除，
    # 之后访问 c.name 会抛 StructRNA of type Object has been removed
    t_name, c_name = t.name, c.name
    before = _tris([t, c])
    _GEO["boolean"](t, c, op=str(op).upper(), delete_cutter=not bool(keep_cutter), verify=bool(verify))
    survivors = [t_name] + ([c_name] if keep_cutter else [])
    return _j({"ok": True, "op": "boolean", "target": t_name, "cutter": c_name,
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


# ══════════════════════════════════════════════════════════════════════
# 编辑模式那几把刀：挤出 / 内插 / 环切 / 切刀 / 桥接
# 全部走 bmesh，不碰 bpy.ops 的交互上下文（无头也能跑）。
# 选区一律用**可序列化的口径**表达，不让调用方给 Blender 内部指针：
#   faces="all" | [索引…] | normal="+Z"（按法线筛）| box=[[min],[max]]（按面心筛）
# ══════════════════════════════════════════════════════════════════════
_AXIS = {"+X": (1.0, 0.0, 0.0), "-X": (-1.0, 0.0, 0.0),
         "+Y": (0.0, 1.0, 0.0), "-Y": (0.0, -1.0, 0.0),
         "+Z": (0.0, 0.0, 1.0), "-Z": (0.0, 0.0, -1.0)}


def _bm(ob):
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return bm


def _flush(ob, bm):
    bm.to_mesh(ob.data)
    bm.free()
    ob.data.update()


def _pick_faces(bm, faces=None, normal=None, box=None):
    """按"全选 / 索引 / 法线 / 包围盒"挑面；挑不到直接报错（不静默全选）。"""
    allf = list(bm.faces)
    if not allf:
        raise ValueError("geo_edit: 对象没有面，无法做面级编辑")
    # 口径优先级：normal / box 先于 faces —— 传了 normal 就该按法线筛，别被 faces="all" 盖掉
    if normal or box:
        faces = None
    if isinstance(faces, str) and faces.strip().lower() == "all":
        return allf
    if isinstance(faces, (list, tuple)) and len(faces):
        out = []
        for i in faces:
            k = int(i)
            if k < 0 or k >= len(allf):
                raise ValueError("geo_edit: 面索引 %d 越界（共 %d 面）" % (k, len(allf)))
            out.append(allf[k])
        return out
    if normal:
        key = str(normal).upper().strip()
        if key not in _AXIS:
            raise ValueError("geo_edit: normal 只能是 +X/-X/+Y/-Y/+Z/-Z")
        nv = Vector(_AXIS[key])
        hit = [f for f in allf if f.normal.dot(nv) > 0.99]
        if not hit:
            raise ValueError("geo_edit: 没有法线朝 %s 的面" % key)
        return hit
    if box:
        lo = Vector([_mm(v) for v in box[0]])
        hi = Vector([_mm(v) for v in box[1]])
        hit = [f for f in allf if all(lo[i] <= f.calc_center_median()[i] <= hi[i] for i in range(3))]
        if not hit:
            raise ValueError("geo_edit: box 范围内没有面")
        return hit
    return allf


def _avg_normal(faces):
    v = Vector((0.0, 0.0, 0.0))
    for f in faces:
        v += f.normal
    return v.normalized() if v.length > 1e-9 else Vector((0.0, 0.0, 1.0))


def extrude(object, faces="all", amount_mm=10.0, direction=None, normal=None, box=None):
    """挤出：把选中的面拉出来 amount_mm（默认沿这些面的平均法线，可显式给方向）。"""
    ob = _one(object)
    before = _tris([ob])
    bm = _bm(ob)
    sel = _pick_faces(bm, faces=faces, normal=normal, box=box)
    vec = Vector([_mm(v) for v in direction]) if direction else _avg_normal(sel) * _mm(amount_mm)
    ret = bmesh_extrude(bm, sel, vec)
    _flush(ob, bm)
    return _j({"ok": True, "op": "extrude", "target": ob.name, "faces": len(sel),
               "amount_mm": float(amount_mm), "moved": ret,
               "tri_before": before, "tri_after": _tris([ob])})


def bmesh_extrude(bm, sel, vec):
    import bmesh
    ret = bmesh.ops.extrude_face_region(bm, geom=sel)
    verts = [e for e in ret["geom"] if isinstance(e, bmesh.types.BMVert)]
    bmesh.ops.translate(bm, verts=verts, vec=vec)
    bmesh.ops.delete(bm, geom=sel, context="FACES")
    return len(verts)


def inset(object, faces="all", thickness_mm=2.0, depth_mm=0.0, normal=None, box=None):
    """内插面：在选中面里再套一圈（厚度往里收 thickness_mm，深度上下沉 depth_mm）。"""
    ob = _one(object)
    before = _tris([ob])
    bm = _bm(ob)
    sel = _pick_faces(bm, faces=faces, normal=normal, box=box)
    import bmesh
    ret = bmesh.ops.inset_region(bm, faces=sel, thickness=_mm(thickness_mm),
                                 depth=_mm(depth_mm), use_even_offset=True)
    _flush(ob, bm)
    return _j({"ok": True, "op": "inset", "target": ob.name, "faces": len(sel),
               "thickness_mm": float(thickness_mm), "depth_mm": float(depth_mm),
               "new_faces": len(ret.get("faces", [])),
               "tri_before": before, "tri_after": _tris([ob])})


def loop_cut(object, axis="Z", positions_mm=None, at_mm=0.0):
    """环切：沿某轴在若干位置切一整圈（bisect 实现，不看鼠标位置，无头可用）。"""
    ob = _one(object)
    before = _tris([ob])
    positions = positions_mm if isinstance(positions_mm, (list, tuple)) and len(positions_mm) else [at_mm]
    key = str(axis).upper().strip()
    if key not in ("X", "Y", "Z"):
        raise ValueError("geo_edit: axis 只能是 X/Y/Z")
    nv = Vector(_AXIS["+" + key])
    bm = _bm(ob)
    import bmesh
    cuts = 0
    for p in positions:
        co = nv * _mm(p)
        res = bmesh.ops.bisect_plane(bm, geom=list(bm.verts) + list(bm.edges) + list(bm.faces),
                                     plane_co=co, plane_no=nv, clear_inner=False, clear_outer=False)
        cuts += len(res.get("geom_cut", []))
    _flush(ob, bm)
    return _j({"ok": True, "op": "loop_cut", "target": ob.name, "axis": key,
               "positions_mm": [float(p) for p in positions], "cut_edges": cuts,
               "tri_before": before, "tri_after": _tris([ob])})


def _sel_verts(sel):
    """选区面的顶点（按索引去重）。"""
    seen = {}
    for face in sel:
        for v in face.verts:
            seen[v.index] = v
    return list(seen.values())


def move_verts(object, offset_mm=(0, 0, 0), faces=None, normal=None, box=None):
    """移动顶点：把选中面的顶点整体平移 offset_mm —— 用于压车顶、收窄、拉斜车厢。"""
    ob = _one(object)
    before = _tris([ob])
    bm = _bm(ob)
    sel = _pick_faces(bm, faces=faces, normal=normal, box=box)
    verts = _sel_verts(sel)
    delta = Vector([_mm(v) for v in offset_mm])
    for v in verts:
        v.co += delta
    _flush(ob, bm)
    return _j({"ok": True, "op": "move_verts", "target": ob.name,
               "faces": len(sel), "verts": len(verts),
               "offset_mm": [float(v) for v in offset_mm],
               "tri_before": before, "tri_after": _tris([ob])})


def scale_faces(object, factor=0.8, faces=None, normal=None, box=None, center=None):
    """缩放选区：以选区中心（或显式 center_mm）为原点把选中面的顶点乘 factor。"""
    ob = _one(object)
    before = _tris([ob])
    bm = _bm(ob)
    sel = _pick_faces(bm, faces=faces, normal=normal, box=box)
    verts = _sel_verts(sel)
    if center is None:
        c = Vector((0.0, 0.0, 0.0))
        for v in verts:
            c += v.co
        c /= max(1, len(verts))
    else:
        c = Vector([_mm(v) for v in center])
    k = float(factor)
    for v in verts:
        v.co = c + (v.co - c) * k
    _flush(ob, bm)
    return _j({"ok": True, "op": "scale_faces", "target": ob.name,
               "faces": len(sel), "verts": len(verts), "factor": k,
               "center_mm": [round(x * 1000.0, 2) for x in c],
               "tri_before": before, "tri_after": _tris([ob])})


def knife(object, point_mm=None, normal="+Z", offset_mm=0.0, clear="none"):
    """切刀：用一个平面把件切开（clear=none/outer/inner 决定切完留哪一半）。"""
    ob = _one(object)
    before = _tris([ob])
    if isinstance(normal, (list, tuple)) and len(normal) == 3:
        nv = Vector([float(x) for x in normal])
        if nv.length < 1e-9:
            raise ValueError("geo_edit: normal 向量不能是零向量")
        nv = nv.normalized()
        key = "custom"
    else:
        key = str(normal).upper().strip()
        if key not in _AXIS:
            raise ValueError("geo_edit: normal 只能是 +X/-X/+Y/-Y/+Z/-Z 或 [x,y,z] 向量")
        nv = Vector(_AXIS[key])
    co = Vector([_mm(v) for v in point_mm]) if point_mm else nv * _mm(offset_mm)
    mode = str(clear).lower()
    if mode not in ("none", "inner", "outer"):
        raise ValueError("geo_edit: clear 只能是 none/inner/outer")
    bm = _bm(ob)
    import bmesh
    res = bmesh.ops.bisect_plane(
        bm, geom=list(bm.verts) + list(bm.edges) + list(bm.faces),
        plane_co=co, plane_no=nv,
        clear_inner=(mode == "inner"), clear_outer=(mode == "outer"))
    _flush(ob, bm)
    return _j({"ok": True, "op": "knife", "target": ob.name, "normal": key,
               "cut_edges": len(res.get("geom_cut", [])), "clear": mode,
               "tri_before": before, "tri_after": _tris([ob])})


def _ring_edges(bm, ring, edges=None):
    """取一圈边：给索引就用索引；给包围盒就取盒内的**边界边**（开口边缘）。"""
    bm.edges.ensure_lookup_table()
    if isinstance(edges, (list, tuple)) and len(edges):
        out = []
        for i in edges:
            k = int(i)
            if k < 0 or k >= len(bm.edges):
                raise ValueError("geo_edit: 边索引 %d 越界（共 %d 边）" % (k, len(bm.edges)))
            out.append(bm.edges[k])
        return out
    if not ring:
        raise ValueError("geo_edit: 桥接每一侧要么给 edges 索引，要么给 ring 包围盒")
    lo = Vector([_mm(v) for v in ring[0]])
    hi = Vector([_mm(v) for v in ring[1]])
    hit = []
    for e in bm.edges:
        if len(e.link_faces) != 1:
            continue
        c = (e.verts[0].co + e.verts[1].co) * 0.5
        if all(lo[i] <= c[i] <= hi[i] for i in range(3)):
            hit.append(e)
    if not hit:
        raise ValueError("geo_edit: ring 范围内没有边界边（要先让件开口）")
    return hit


def bridge(object, ring_a=None, ring_b=None, edges_a=None, edges_b=None):
    """桥接：把两圈边连起来（各侧给 edges 索引，或给 ring 包围盒取该处的开口边界边）。"""
    ob = _one(object)
    before = _tris([ob])
    bm = _bm(ob)
    ea = _ring_edges(bm, ring_a, edges_a)
    eb = _ring_edges(bm, ring_b, edges_b)
    if len(ea) != len(eb):
        raise ValueError("geo_edit: 桥接要求两边边数相同（A=%d, B=%d）" % (len(ea), len(eb)))
    import bmesh
    ret = bmesh.ops.bridge_loops(bm, edges=ea + eb, use_pairs=True, use_cyclic=True)
    _flush(ob, bm)
    return _j({"ok": True, "op": "bridge", "target": ob.name,
               "edges_a": len(ea), "edges_b": len(eb), "new_faces": len(ret.get("faces", [])),
               "tri_before": before, "tri_after": _tris([ob])})


def geo_edit_help():
    """速查：本层只做局部编辑，几何实现在 geo.py。"""
    return _j({
        "api": "dsh_geo_edit_api",
        "version": GEO_EDIT_VERSION,
        "ops": ["bevel", "boolean", "hole_cut", "slots_cut", "mirror", "linear_array", "join",
                "extrude", "inset", "loop_cut", "knife", "bridge",
                "move_verts", "scale_faces"],
        "faces": "选区一律可序列化：\"all\" | [面索引…] | normal=\"+Z\" | box=[[min],[max]]",
        "unit": "所有 *_mm 参数按毫米解释，内部按场景单位换算（B 默认 1 unit = 1 m）",
        "receipt": "每个 op 回 tri_before / tri_after，改完面数必变才算改到了东西",
        "not_here": ["形体还原 → shape_*/vehicle_*", "网格治疗 → fix_*", "雕刻 → sculpt_*",
                     "基本体/放样 → 仍走 geo.py 的 box/cyl/tube/prism/loft（暂无 op 包装）"],
    })


# 注册：dispatch key 必须写成字面量字典 —— scripts/catalog_dispatch_keys.py 用 ast 解析这里，
# 指向变量的间接写法会在契约放行测试里报 "literal ops dict not found"。
_KIT.register("geo_edit", GEO_EDIT_VERSION, {
    "bevel": bevel, "boolean": boolean, "hole_cut": hole_cut, "slots_cut": slots_cut,
    "mirror": mirror, "linear_array": linear_array, "join": join,
    "extrude": extrude, "inset": inset, "loop_cut": loop_cut, "knife": knife, "bridge": bridge,
    "move_verts": move_verts, "scale_faces": scale_faces,
    "help": geo_edit_help,
}, extra={"help_text": geo_edit_help})
