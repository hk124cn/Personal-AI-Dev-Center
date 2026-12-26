# -*- coding: utf-8 -*-
"""卡片悬停「选择特效」统一回归（v1.4.48）。

覆盖：
  1. 各页卡片（server / project / domain / agent / kb）hover 规则都包含
     上浮 translateY(-2px)、强调色描边 var(--accent)、阴影
  2. 与首页 .dash-mon-card:hover 的效果参数完全一致（同一套「选择特效」）
  3. 新规则位于 <style> 之内、在旧规则之后（同权重才能覆盖旧的 -1px / border-hover）
  4. 首页列表视图 .dash-mon-row:hover 同步上浮
  5. <style> 标注配平、版本号 1.4.48

用法：python tools/test_card_hover.py
"""
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


def rule_for(css, selector):
    """取 selector 的规则体（最后一次出现，即级联后生效的那条）。

    支持逗号分组选择器（如 `.server-card,.project-card{...}`），按组内精确匹配。
    """
    return (rule_hits(css, selector) or [""])[-1]


def rule_hits(css, selector):
    """某选择器命中的全部规则体（CSS 注释会粘在组选择器开头，先剥掉）。"""
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        grp = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
        sels = [s.strip() for s in grp.split(",")]
        if selector in sels:
            out.append(m.group(2))
    return out


def main():
    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    styles = re.findall(r"<style>(.*?)</style>", html, re.S)
    check("<style> 块配平", len(styles) == 2 and html.count("<style>") == html.count("</style>"))

    # CSS = 两个 style 块合并（后块覆盖前块），按出现顺序拼接
    css = "\n".join(styles)
    # 粗略花括号配平（style 内，不含 JS 模板串）
    check("style 内花括号配平", css.count("{") == css.count("}"))

    home = rule_for(css, ".dash-mon-card:hover")
    check("首页卡片 hover 有上浮/强调色/阴影",
          "translateY(-2px)" in home and "var(--accent)" in home and "box-shadow" in home, home[:120])

    card_selectors = [".server-card", ".project-card", ".domain-card", ".agent-card", ".kb-card", ".kb-doc"]
    for sel in card_selectors:
        body = rule_for(css, sel + ":hover")
        ok = ("translateY(-2px)" in body and "border-color:var(--accent)" in body
              and "box-shadow:0 8px 24px rgba(0,0,0,.14)" in body)
        check(f"{sel}:hover 对齐首页特效", ok, body[:140])
        # 过渡必须包含 transform，否则上浮是瞬跳
        trs = rule_hits(css, sel)
        ok_tr = any("transition:" in x and "transform" in x for x in trs)
        check(f"{sel} 过渡包含 transform", ok_tr, trs[-1][:80] if trs else "")

    # 覆盖顺序：统一规则在旧规则之后（匹配最后一条即已覆盖，额外断言块存在）
    blk = css.find("v1.4.47 卡片悬停")
    check("统一块存在且在 style 内", blk > 0 and blk > css.find(".kb-doc:hover"))
    check("统一块是最后一条 .kb-doc:hover（覆盖旧规则）",
          css.rfind(".kb-doc:hover") >= blk > css.find(".kb-doc:hover"))

    # 首页列表行同步
    row = rule_for(css, ".dash-mon-row:hover")
    check("首页列表行 hover 同步上浮", "translateY(-2px)" in row and "var(--accent)" in row, row[:120])
    row_base = rule_hits(css, ".dash-mon-row")
    check("列表行过渡包含 transform", any("transition:" in x and "transform" in x for x in row_base),
          row_base[0][:80] if row_base else "")

    # 非卡片不应误伤：.dash-mon-card 原规则仍在
    check("首页 .dash-mon-card 原规则未被破坏", "translateY(-2px)" in home)

    # 版本
    pkg = json.loads(io.open(os.path.join(ROOT, "package.json"), encoding="utf-8").read())
    _ver = str(pkg.get("version") or "")
    check("APP_VERSION 与 package.json 一致", f"const APP_VERSION = '{_ver}';" in html, _ver)
    check("package 版本号为三段式", _ver.count(".") == 2 and all(p.isdigit() for p in _ver.split(".")), _ver)

    ok_n = sum(1 for o, _ in results if o)
    print("\n".join(f"{'PASS' if o else 'FAIL'}  {m}" for o, m in results))
    print(f"\n合计 {len(results)} 项，通过 {ok_n} 项，失败 {len(results) - ok_n} 项")
    return 0 if ok_n == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
