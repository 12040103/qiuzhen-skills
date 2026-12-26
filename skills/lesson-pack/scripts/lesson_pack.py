#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lesson-pack 一键总入口：一份单源 JSON → 档A(自包含 HTML) + 档B(5 个真实 Office 文件) 一次出齐。
内部复用 lesson_pack_html.py 与 lesson_pack_gen.py，不再让老师跑两条命令。
默认先跑一遍 validate.py 做预检（仅展示报告，不阻断）；加 --strict-time 时，
预检或任一档不通过都会以非 0 退出码终止。

用法：
  python lesson_pack.py --data 内容.json --out ./教学包 [--theme 语文] [--strict-time]
产物：
  ./教学包/教学包.html            （档A，浏览器看/转PDF）
  ./教学包/教学设计.docx 等 5 个   （档B，可编辑/打印/上交）
"""
import os, sys, argparse, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))


def _run(script, args):
    cmd = [sys.executable, os.path.join(HERE, script)] + args
    return subprocess.run(cmd).returncode


def main():
    ap = argparse.ArgumentParser(description="lesson-pack 一键出档A+档B 全套")
    ap.add_argument("--data", required=True, help="单源内容 JSON 路径")
    ap.add_argument("--out", default="./教学包", help="输出目录（档A HTML 与档B 文件都落这里）")
    ap.add_argument("--theme", default="数学",
                    help="档B 主色主题：学科预设名 或 '#hex' 自定义主色")
    ap.add_argument("--html-name", default="教学包.html", help="档A HTML 文件名")
    ap.add_argument("--strict-time", action="store_true",
                    help="时间账不平即终止（预检或任一档不通过都非 0 退出）")
    ap.add_argument("--no-validate", action="store_true", help="跳过课前校验预检")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    html_out = os.path.join(a.out, a.html_name)
    st = ["--strict-time"] if a.strict_time else []

    print("─── 课前校验预检 ───")
    if a.no_validate:
        print("  （已用 --no-validate 跳过）")
    else:
        rc_v = _run("validate.py", ["--data", a.data])
        if a.strict_time and rc_v != 0:
            print("✗ --strict-time：校验未通过，终止生成。")
            sys.exit(1)

    print("\n─── 档A：自包含 HTML 教学包 ───")
    rc_a = _run("lesson_pack_html.py", ["--data", a.data, "--out", html_out] + st)

    print("\n─── 档B：真实 Office 文件包 ───")
    rc_b = _run("lesson_pack_gen.py", ["--out", a.out, "--data", a.data,
                                       "--theme", a.theme] + st)

    print("\n" + "=" * 50)
    if rc_a == 0 and rc_b == 0:
        print("✓ 全套生成完成：")
        print("  档A HTML：" + html_out)
        print("  档B 目录：" + os.path.abspath(a.out))
    else:
        print("✗ 生成中存在失败（档A rc=%d，档B rc=%d），详情见上方各段输出。" % (rc_a, rc_b))
        sys.exit(1)


if __name__ == "__main__":
    main()
