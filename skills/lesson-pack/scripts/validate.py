#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lesson-pack 课前单源校验器：渲染前一次性把"硬错误 + 软警告"全查出来，
给老师/AI 一份清晰报告，避免渲染到一半 KeyError 崩、或拿到时间账不平的半成品。

与档A(lesson_pack_html.py)/档B(lesson_pack_gen.py) 的校验口径一致：
  · 两条时间账（时间总表合计、环节[].分合计）都必须 = 课时
  · 必填字段不能缺/空
  · 缺顶层键(worksheet_tasks/exercises/homework) → 对应产物会被脚本跳过（合法，给提示）
  · 重难点/章节若自带"重点："/"第"前缀，脚本会自动去重，这里提前点出避免双写

用法：
  python validate.py --data 内容.json
退出码：有任何硬错误 → 1；仅警告 → 0。可接进 --strict-time 流程前做预检。
"""
import sys, json, argparse

BASE_REQUIRED = ['学科', '年级', '教材', '章节', '课题', '课型', '课时',
                 '课时标签', '教学目标', '重难点', '学情', '时间总表', '环节', '板书']
OPTIONAL_KEYS = ['worksheet_tasks', 'exercises', 'homework']
PRODUCT_MAP = {'worksheet_tasks': '学习任务单', 'exercises': '课堂分层练习', 'homework': '课后作业'}


def check_time(L):
    issues = []
    total = None
    try:
        total = sum(int(m) for _, m in L.get('时间总表') or [])
    except Exception as e:
        issues.append(f"时间总表格式异常（应为 [[环节名, 分钟], …]）：{e}")
    if total is not None:
        try:
            if total != int(L.get('课时')):
                issues.append(f"时间总表合计 {total}′ ≠ 课时 {L.get('课时')}′")
        except Exception:
            issues.append(f"课时字段缺失或非数字：{L.get('课时')!r}")
    try:
        ph_sum = sum(int(p['分']) for p in L.get('环节') or [])
        if ph_sum != int(L.get('课时')):
            issues.append(f"各环节分钟合计 {ph_sum}′ ≠ 课时 {L.get('课时')}′")
    except Exception as e:
        issues.append(f"环节分钟（环节[].分）格式异常：{e}")
    return issues


def main():
    ap = argparse.ArgumentParser(description="课前单源 JSON 校验器")
    ap.add_argument("--data", required=True, help="单源内容 JSON 路径")
    a = ap.parse_args()

    errors, warnings = [], []

    try:
        data = json.load(open(a.data, encoding="utf-8"))
    except Exception as e:
        print(f"✗ 无法读取 JSON：{e}")
        sys.exit(1)

    if 'lesson' not in data:
        print("✗ 内容 JSON 缺顶层 'lesson' 键（结构见 templates/lesson-content.schema.md）")
        sys.exit(1)
    L = data['lesson']

    # —— 必填字段 ——
    for k in BASE_REQUIRED:
        v = L.get(k)
        if v is None or (isinstance(v, (str, list, dict)) and len(v) == 0):
            errors.append(f"lesson 缺必填字段或为空：{k}")

    # —— 课时类型 ——
    if not isinstance(L.get('课时'), int):
        errors.append(f"课时应为整数（当前 {L.get('课时')!r}）")

    # —— 两条时间账 ——
    for it in check_time(L):
        errors.append(it)

    # —— 作业说明：homework 存在但缺它，档A 会直接 SystemExit ——
    if data.get('homework') and not L.get('作业说明'):
        errors.append("提供了 homework，但 lesson 缺 '作业说明'（档A 会因此报错终止）")

    # —— 重难点结构 + 前缀重复 ——
    kd = L.get('重难点')
    if kd is not None and (not isinstance(kd, (list, tuple)) or len(kd) != 3):
        errors.append("重难点应为长度为 3 的数组 [重点, 难点, 突破策略]")
    elif isinstance(kd, (list, tuple)) and len(kd) == 3:
        for label, val in (("重点", kd[0]), ("难点", kd[1]), ("突破", kd[2])):
            for pre in (label + "：", label + ":", "难点突破：", "难点突破策略："):
                if isinstance(val, str) and val.strip().startswith(pre):
                    warnings.append(f"重难点[{label}] 自带'{pre}'前缀，档A/档B 都会自动去重（不会显示重复前缀），可保留也可去掉")
                    break

    # —— 章节前缀 ——
    ch = str(L.get('章节', '')).strip()
    if ch.startswith('第'):
        warnings.append(f"章节='{ch}' 已带'第'，脚本会幂等处理（不会再叠'第'），可保留也可去掉")

    # —— 教学目标结构 ——
    if not isinstance(L.get('教学目标'), list) or not L['教学目标']:
        errors.append("教学目标应为非空数组（[类别, 条目数组]…）")

    # —— 缺顶层键 → 对应产物跳过（合法，提示）——
    for key in OPTIONAL_KEYS:
        if not data.get(key):
            warnings.append(f"未提供 '{key}'，脚本会跳过「{PRODUCT_MAP[key]}」（不回填样例，宁缺勿错）")

    # —— 题号重复（exercises / homework 全量唯一）——
    seen = {}
    dup = []
    for grp, items in (data.get('exercises') or []):
        for no, *_ in items:
            seen[no] = seen.get(no, 0) + 1
    for grp, items in (data.get('homework') or {}).items():
        for no, *_ in items:
            seen[no] = seen.get(no, 0) + 1
    for no, c in seen.items():
        if c > 1:
            dup.append(no)
    if dup:
        warnings.append("练习题号重复：" + "、".join(str(x) for x in dup) + "（建议全卷唯一，避免学生/老师混淆）")

    # —— 输出报告 ——
    print("=" * 56)
    print(f"单源校验报告：{a.data}")
    print("=" * 56)
    if errors:
        print(f"\n✗ 硬错误（{len(errors)} 项，必须修后再生成）：")
        for e in errors:
            print(f"   - {e}")
    else:
        print("\n✓ 硬错误：无")
    if warnings:
        print(f"\n⚠ 软警告（{len(warnings)} 项，建议处理但不阻断）：")
        for w in warnings:
            print(f"   - {w}")
    else:
        print("\n⚠ 软警告：无")
    print("\n" + ("结论：存在硬错误，请修订后重跑。" if errors
                 else "结论：通过（仅有提示性警告，可放心生成）。"))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
