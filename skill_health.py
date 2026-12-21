#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Skill 健康度测试 / Skill Health Check  ·  by ai798 Lab
https://github.com/ai798-Lab/skill-health-check

它做什么 / What it does
  检查你给 Claude Code 和 Codex 装的 skill：清单额度够不够、有没有重复、描述是不是太长，
  打一个 0~100 的健康分，并在本机生成一份网页报告。
  Checks the skills installed for Claude Code and Codex (listing budget, duplicates,
  overly long descriptions), scores them 0-100 and writes a local HTML report.

只读这些 / Reads only (never writes to them)
  ~/.claude/skills/*/SKILL.md                    Claude Code 个人 skill
  ~/.claude/settings.json                        只取 enabledPlugins 和 skillOverrides（看哪些已停用）
  ~/.claude/plugins/installed_plugins.json       插件装在哪
  <插件目录>/skills/*/SKILL.md                    插件自带的 skill
  ~/.codex/skills/*/SKILL.md、~/.codex/skills/.system/*/SKILL.md、~/.agents/skills/*/SKILL.md
  ~/.codex/config.toml                           只取 [plugins."..."] 和 [[skills.config]]
  ~/.codex/plugins/cache/<市场>/<插件>/<版本>/skills/*/SKILL.md

不做这些 / Never
  不联网（没有任何网络代码）、不读对话记录、不修改、不停用、不删除任何东西。
  No network code, no chat history, no changes to any skill or config.

唯一写入 / The only file it writes
  一份报告：skill-health-report-<时间>.html，放在“下载”文件夹（没有或写不进去就放系统临时目录）。

用法 / Usage
  python3 skill_health.py            # 自动选中文或英文
  python3 skill_health.py --lang en  # English
  python3 skill_health.py --json     # 只打印 JSON 结果，不写报告
只用 Python 3.8+ 标准库。Standard library only.
"""

import argparse
import datetime as _dt
import hashlib
import json
import locale
import os
import platform
import re
import sys
import tempfile

VERSION = "1.0.0"
DOWNLOAD_URL = "https://ai798lab.com/tools/skillmini"
REPORT_LINK_PARAM = "?from=report"
PAGE_URL = "https://ai798lab.com/tools/skill-health"

# 和 Skill Mini 的 HealthCheck.swift 同一套口径
BUDGET_CHARS = {"claude": 8000, "codex": 8000}
PER_ENTRY_CAP = 1536       # Claude Code 单条描述截断上限
LONG_THRESHOLD = 1024
QUOTA_W, DUP_W, LONG_W = 55, 25, 20
SIM_THRESHOLD = 0.6

HOME = os.path.expanduser("~")


# ---------------------------------------------------------------- 读文件

def read_text(p):
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        return None


def read_bytes(p):
    try:
        with open(p, "rb") as f:
            return f.read()
    except Exception:
        return None


def children(d):
    try:
        return sorted(c for c in os.listdir(d) if not c.startswith("."))
    except Exception:
        return []


def load_json(p):
    t = read_text(p)
    if t is None:
        return None
    try:
        return json.loads(t)
    except Exception:
        return None


# ---------------------------------------------------------------- frontmatter（照 Frontmatter.swift）

_TOP_KEY = re.compile(r"^[A-Za-z_][\w-]*\s*:")


def _unquote(s):
    v = s.strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        v = v[1:-1].replace('\\"', '"').replace("''", "'")
    return v


def parse_frontmatter(text):
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None, None
    body = []
    for l in lines[1:]:
        if l.strip() == "---":
            break
        body.append(l)

    def is_top(l):
        return bool(l) and l[0] not in (" ", "\t", "#") and bool(_TOP_KEY.match(l))

    name = desc = None
    i = 0
    while i < len(body):
        l = body[i]
        if is_top(l):
            key, _, rest = l.partition(":")
            key, rest = key.strip(), rest.strip()
            j = i + 1
            cont = []
            while j < len(body) and not is_top(body[j]):
                cont.append(body[j].strip())
                j += 1
            if rest in ("|", ">", "|-", ">-", "|+", ">+"):
                rest = ""
            value = _unquote(" ".join(x for x in [rest] + cont if x))
            if key == "name":
                name = value
            elif key == "description":
                desc = value
            i = j
        else:
            i += 1
    return (name or None), (desc or None)


# ---------------------------------------------------------------- 扫描（照 Scanner.swift，不含项目级 skill）

def make_item(d, tool, source, plugin=None, enabled=True):
    link = os.path.islink(d)
    dir_name = os.path.basename(d)
    real = os.path.realpath(d)
    if link and not os.path.exists(d):
        return dict(tool=tool, source=source, name=dir_name, dirName=dir_name, path=d, realPath=real,
                    isSymlink=True, broken=True, plugin=plugin, active=enabled, desc="", hash="")
    if not os.path.isdir(d):
        return None
    data = read_bytes(os.path.join(d, "SKILL.md"))
    if data is None:
        return None
    text = data.decode("utf-8", errors="replace")
    name, desc = parse_frontmatter(text)
    return dict(tool=tool, source=source, name=name or dir_name, dirName=dir_name, path=d, realPath=real,
                isSymlink=link, broken=False, plugin=plugin, active=enabled, desc=desc or "",
                hash=hashlib.sha256(data).hexdigest()[:16])


def claude_settings():
    j = load_json(os.path.join(HOME, ".claude", "settings.json"))
    return j if isinstance(j, dict) else {}


def codex_config_text():
    return read_text(os.path.join(HOME, ".codex", "config.toml")) or ""


def codex_plugins(text):
    out = []
    cur = None
    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith("["):
            cur = None
            m = re.match(r'^\[plugins\."([^"]+)"\]$', line)
            if m:
                cur = m.group(1)
                out.append([cur, True])
        elif cur is not None and line.startswith("enabled"):
            v = line.split("=", 1)[-1].strip()
            out[-1][1] = (v == "true")
    return [(k, v) for k, v in out]


def _toml_value(line, key):
    if not line.startswith(key):
        return None
    parts = line.split("=", 1)
    if len(parts) != 2 or parts[0].strip() != key:
        return None
    v = parts[1].strip()
    if " #" in v:
        v = v[:v.index(" #")].strip()
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        v = v[1:-1].replace("\\\\", "\\").replace('\\"', '"')
    return v


def codex_rules(text):
    lines = text.split("\n")
    rules = []
    i = 0
    while i < len(lines):
        if lines[i].strip() == "[[skills.config]]":
            j = i + 1
            r = {"path": None, "name": None, "enabled": True}
            while j < len(lines) and not lines[j].strip().startswith("["):
                l = lines[j].strip()
                for k in ("path", "name"):
                    v = _toml_value(l, k)
                    if v is not None:
                        r[k] = v
                v = _toml_value(l, "enabled")
                if v is not None:
                    r["enabled"] = (v == "true")
                j += 1
            rules.append(r)
            i = j
        else:
            i += 1
    return rules


def codex_plugin_dir(key):
    parts = key.split("@", 1)
    if len(parts) != 2:
        return None
    base = os.path.join(HOME, ".codex", "plugins", "cache", parts[1], parts[0])
    vers = children(base)
    if not vers:
        return None
    vers.sort(key=lambda v: os.path.getmtime(os.path.join(base, v)) if os.path.exists(os.path.join(base, v)) else 0)
    return os.path.join(base, vers[-1])


def scan():
    out = []

    def add_dir(root, tool, source):
        for c in children(root):
            it = make_item(os.path.join(root, c), tool, source)
            if it:
                out.append(it)

    add_dir(os.path.join(HOME, ".claude", "skills"), "claude", "personal")
    add_dir(os.path.join(HOME, ".codex", "skills"), "codex", "personal")
    add_dir(os.path.join(HOME, ".codex", "skills", ".system"), "codex", "system")
    add_dir(os.path.join(HOME, ".agents", "skills"), "codex", "agents")

    settings = claude_settings()
    enabled_plugins = settings.get("enabledPlugins") if isinstance(settings.get("enabledPlugins"), dict) else {}
    ip = load_json(os.path.join(HOME, ".claude", "plugins", "installed_plugins.json"))
    plugins = ip.get("plugins") if isinstance(ip, dict) and isinstance(ip.get("plugins"), dict) else {}
    for key in sorted(plugins):
        arr = plugins[key]
        if not isinstance(arr, list) or not arr or not isinstance(arr[-1], dict):
            continue
        path = arr[-1].get("installPath")
        if not isinstance(path, str):
            continue
        on = enabled_plugins.get(key) is True
        sd = os.path.join(path, "skills")
        for c in children(sd):
            it = make_item(os.path.join(sd, c), "claude", "plugin", plugin=key, enabled=on)
            if it:
                out.append(it)

    cfg = codex_config_text()
    for key, on in codex_plugins(cfg):
        d = codex_plugin_dir(key)
        if not d:
            continue
        sd = os.path.join(d, "skills")
        for c in children(sd):
            it = make_item(os.path.join(sd, c), "codex", "plugin", plugin=key, enabled=on)
            if it:
                out.append(it)

    # 官方停用开关
    overrides = settings.get("skillOverrides") if isinstance(settings.get("skillOverrides"), dict) else {}
    rules = codex_rules(cfg)
    for it in out:
        if it["source"] == "plugin":
            continue
        if it["tool"] == "claude":
            v = overrides.get(it["name"], overrides.get(it["dirName"]))
            if v in ("off", "user-invocable-only"):
                it["active"] = False
        else:
            md = os.path.join(it["path"], "SKILL.md")
            en = True
            for r in rules:
                if r["path"] == md or r["name"] == it["name"]:
                    en = r["enabled"]
            if not en:
                it["active"] = False

    out.sort(key=lambda s: (s["name"].lower(), s["tool"]))
    for n, it in enumerate(out):
        it["id"] = n
    return out


# ---------------------------------------------------------------- 体检（照 HealthCheck.swift）

STOP = set("the and for with use this that when from into your you are skill skills user users using used any "
           "not only also can will then its their what which".split())


def tokens(s):
    out = set()
    word = []
    cjk = []

    def flush_word():
        w = "".join(word)
        if len(w) >= 3 and w not in STOP:
            out.add(w)
        del word[:]

    def flush_cjk():
        if len(cjk) > 1:
            for i in range(len(cjk) - 1):
                out.add(cjk[i] + cjk[i + 1])
        del cjk[:]

    for ch in s.lower():
        if ord(ch) < 128 and (ch.isalpha() or ch.isdigit() or ch == "-"):
            flush_cjk()
            if not word and not ch.isalpha():
                continue
            word.append(ch)
        elif 0x4E00 <= ord(ch) <= 0x9FFF:
            flush_word()
            cjk.append(ch)
        else:
            flush_word()
            flush_cjk()
    flush_word()
    flush_cjk()
    return out


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def listing_cost(s):
    return len(s["name"]) + min(len(s["desc"]), PER_ENTRY_CAP) + 4


def swift_round(x):
    # Swift 的 .rounded() 是四舍五入（远离 0），Python 的 round 是银行家舍入
    return int(x + 0.5) if x >= 0 else -int(-x + 0.5)


def check(skills):
    active = [s for s in skills if s["active"]]
    findings = []
    grouped = set()

    def keeper(g):
        # 测试不读调用次数：插件/内置优先（不能单独删），其次个人目录
        rank = {"plugin": 1002, "system": 1000, "personal": 3, "agents": 1}
        return max(g, key=lambda s: rank.get(s["source"], 0))

    # a. 同一工具里内容完全相同的多份
    by_hash = {}
    for s in active:
        if s["hash"]:
            by_hash.setdefault((s["tool"], s["hash"]), []).append(s)
    for (tool, _), g in sorted(by_hash.items(), key=lambda kv: kv[1][0]["name"].lower()):
        if len(g) < 2:
            continue
        if tool == "claude" and len({x["realPath"] for x in g}) == 1 and all(x["isSymlink"] for x in g):
            continue
        k = keeper(g)
        findings.append(dict(kind="duplicate", sub="same", tool=tool, names=[x["name"] for x in g],
                             count=len(g), keep=k["name"], paths=[x["path"] for x in g]))
        grouped.update(x["id"] for x in g)

    # b. 同一工具里同名不同内容
    by_name = {}
    for s in active:
        by_name.setdefault((s["tool"], s["name"].lower()), []).append(s)
    for (tool, _), g in sorted(by_name.items(), key=lambda kv: kv[0][1]):
        if len(g) < 2 or len({x["hash"] for x in g}) < 2:
            continue
        if all(x["id"] in grouped for x in g):
            continue
        findings.append(dict(kind="duplicate", sub="name", tool=tool, names=[x["name"] for x in g],
                             count=len(g), keep=keeper(g)["name"], paths=[x["path"] for x in g]))
        grouped.update(x["id"] for x in g)

    # d. 描述高度相似：互为最像且 ≥ 60%
    for tool in ("claude", "codex"):
        pool = [s for s in active if s["tool"] == tool and s["id"] not in grouped and len(s["desc"]) > 40]
        toks = [tokens(s["desc"]) for s in pool]
        best = {}
        for i in range(len(pool)):
            for j in range(len(pool)):
                if i == j or pool[i]["name"] == pool[j]["name"]:
                    continue
                sim = jaccard(toks[i], toks[j])
                if sim > best.get(i, (0, -1))[0]:
                    best[i] = (sim, j)
        done = set()
        for i in sorted(best):
            sim, j = best[i]
            if sim < SIM_THRESHOLD or best.get(j, (0, -1))[1] != i or i in done:
                continue
            done.update((i, j))
            if pool[i]["plugin"] and pool[i]["plugin"] == pool[j]["plugin"]:
                continue
            findings.append(dict(kind="duplicate", sub="similar", tool=tool,
                                 names=[pool[i]["name"], pool[j]["name"]], count=2,
                                 similarity=int(round(sim * 100)), keep=None,
                                 paths=[pool[i]["path"], pool[j]["path"]]))
            grouped.update((pool[i]["id"], pool[j]["id"]))

    # 可以删（测试能判断的部分：断掉的快捷方式、没写描述）
    for s in skills:
        if s["broken"]:
            findings.append(dict(kind="removable", sub="broken", tool=s["tool"], names=[s["name"]], paths=[s["path"]]))
            continue
        if s["active"] and s["id"] not in grouped and s["source"] != "plugin" and not s["desc"]:
            findings.append(dict(kind="removable", sub="nodesc", tool=s["tool"], names=[s["name"]], paths=[s["path"]]))

    # 描述太长
    for s in active:
        n = len(s["desc"])
        if n > LONG_THRESHOLD:
            findings.append(dict(kind="tooLong", tool=s["tool"], names=[s["name"]], chars=n,
                                 cut=(n > PER_ENTRY_CAP and s["tool"] == "claude"), paths=[s["path"]]))

    # 额度
    budgets = []
    installed_tools = {s["tool"] for s in skills}
    for tool in ("claude", "codex"):
        lst = [s for s in active if s["tool"] == tool]
        used = sum(listing_cost(s) for s in lst)
        room = BUDGET_CHARS[tool]
        fits = 0
        for s in sorted(lst, key=lambda s: s["name"]):
            c = listing_cost(s)
            if c <= room:
                room -= c
                fits += 1
        budgets.append(dict(tool=tool, installed=tool in installed_tools, used=used, budget=BUDGET_CHARS[tool],
                            active=len(lst), total=len([s for s in skills if s["tool"] == tool]),
                            squeezed=(len(lst) - fits) if used > BUDGET_CHARS[tool] else 0))

    # 总分（照 HealthScore.compute）
    inst = [b for b in budgets if b["installed"]]
    parts = [min(max(b["used"] / max(b["budget"], 1) - 1, 0), 1) * QUOTA_W for b in inst]
    quota = swift_round(sum(parts) / len(parts)) if parts else 0
    dup_groups = len([f for f in findings if f["kind"] == "duplicate"])
    lens = [len(s["desc"]) for s in active]
    long_count = len([n for n in lens if LONG_THRESHOLD < n <= PER_ENTRY_CAP])
    trunc_count = len([n for n in lens if n > PER_ENTRY_CAP])
    dup_ded = min(dup_groups * 5, DUP_W)
    long_ded = min(long_count * 2 + trunc_count * 4, LONG_W)
    total = max(0, 100 - quota - dup_ded - long_ded)
    grade = "clean" if total >= 90 else "crowded" if total >= 70 else "overloaded" if total >= 50 else "maxed"
    healthy = len([s for s in active if s["id"] not in grouped and len(s["desc"]) <= LONG_THRESHOLD and s["desc"]])

    return dict(
        score=dict(total=total, grade=grade, quotaDeduction=quota, duplicateDeduction=dup_ded,
                   longDeduction=long_ded, duplicateGroups=dup_groups, longCount=long_count,
                   truncatedCount=trunc_count, squeezed=sum(b["squeezed"] for b in budgets)),
        budgets=budgets, findings=findings, healthy=healthy,
        counts=dict(total=len(skills), active=len(active)),
    )


# ---------------------------------------------------------------- 文案

GRADE = {
    "zh": {"clean": "清爽", "crowded": "有点挤", "overloaded": "超载", "maxed": "爆仓"},
    "en": {"clean": "Clean", "crowded": "Crowded", "overloaded": "Overloaded", "maxed": "Maxed out"},
}
TOOL = {"claude": "Claude Code", "codex": "Codex"}


def detect_lang():
    for k in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        v = os.environ.get(k, "")
        if v:
            return "zh" if v.lower().startswith("zh") else "en"
    try:
        loc = locale.getlocale()[0] or ""
    except Exception:
        loc = ""
    return "zh" if loc.lower().startswith(("zh", "chinese")) else "en"


def pct_over(b):
    return int(round((b["used"] / b["budget"] - 1) * 100))


def headline(r, lang):
    if r["counts"]["total"] == 0:
        return "没找到 Claude Code 或 Codex 的 skill。" if lang == "zh" else "No Claude Code or Codex skills found."
    over = [b for b in r["budgets"] if b["installed"] and b["used"] > b["budget"]]
    if lang == "zh":
        if over:
            b = max(over, key=pct_over)
            s = "你的 %s 清单超额 %d%%" % (TOOL[b["tool"]], pct_over(b))
            if r["score"]["squeezed"]:
                s += "，大约 %d 个 skill 的描述挤不进去，AI 看不到它们" % r["score"]["squeezed"]
            return s + "。"
        if r["score"]["duplicateGroups"] or r["score"]["longCount"] or r["score"]["truncatedCount"]:
            return "清单额度还够用，不过有几处可以收拾一下。"
        return "清单额度够用，没发现明显问题。"
    if over:
        b = max(over, key=pct_over)
        s = "Your %s skill listing is %d%% over budget" % (TOOL[b["tool"]], pct_over(b))
        if r["score"]["squeezed"]:
            s += "; about %d skills don't fit, so the AI never sees them" % r["score"]["squeezed"]
        return s + "."
    if r["score"]["duplicateGroups"] or r["score"]["longCount"] or r["score"]["truncatedCount"]:
        return "Your listing fits, but a few things could be tidied up."
    return "Your listing fits and nothing obvious stands out."


def is_mac():
    return platform.system() == "Darwin"


def terminal_summary(r, lang, report_path):
    sc = r["score"]
    L = []
    if lang == "zh":
        L.append("Skill 健康度测试 · ai798 Lab（v%s，全程本地运行，未上传任何数据）" % VERSION)
        L.append("")
        L.append("健康分：%d / 100  · %s" % (sc["total"], GRADE[lang][sc["grade"]]))
        L.append(headline(r, lang))
        L.append("")
        for b in r["budgets"]:
            if not b["installed"]:
                continue
            state = "超额 %d%%" % pct_over(b) if b["used"] > b["budget"] else "占用 %d%%" % int(round(b["used"] * 100 / b["budget"]))
            L.append("  %-12s 启用 %d 个，清单 %s / %s 字符（%s）" % (TOOL[b["tool"]], b["active"], format(b["used"], ","), format(b["budget"], ","), state))
        L.append("  重复 %d 组 · 描述偏长 %d 条 · 超长会被截断 %d 条" % (sc["duplicateGroups"], sc["longCount"], sc["truncatedCount"]))
        L.append("  扣分：额度 -%d，重复 -%d，描述太长 -%d" % (sc["quotaDeduction"], sc["duplicateDeduction"], sc["longDeduction"]))
        L.append("")
        if report_path:
            L.append("完整报告（含分享卡片）：%s" % report_path)
        L.append("想知道是哪几个被挤掉、哪些装了从没用过，并一键处理：")
        if is_mac():
            L.append("下载 Skill Mini（免费、开源，Mac）：%s%s" % (DOWNLOAD_URL, REPORT_LINK_PARAM))
        else:
            L.append("Skill Mini 目前只有 Mac 版：%s%s ，报告里有手动处理办法。" % (DOWNLOAD_URL, REPORT_LINK_PARAM))
    else:
        L.append("Skill Health Check · ai798 Lab (v%s, ran locally, nothing uploaded)" % VERSION)
        L.append("")
        L.append("Health score: %d / 100  · %s" % (sc["total"], GRADE[lang][sc["grade"]]))
        L.append(headline(r, lang))
        L.append("")
        for b in r["budgets"]:
            if not b["installed"]:
                continue
            state = "%d%% over" % pct_over(b) if b["used"] > b["budget"] else "%d%% used" % int(round(b["used"] * 100 / b["budget"]))
            L.append("  %-12s %d active, listing %s / %s chars (%s)" % (TOOL[b["tool"]], b["active"], format(b["used"], ","), format(b["budget"], ","), state))
        L.append("  %d duplicate groups · %d long descriptions · %d truncated" % (sc["duplicateGroups"], sc["longCount"], sc["truncatedCount"]))
        L.append("  Deductions: budget -%d, duplicates -%d, long descriptions -%d" % (sc["quotaDeduction"], sc["duplicateDeduction"], sc["longDeduction"]))
        L.append("")
        if report_path:
            L.append("Full report (with share card): %s" % report_path)
        L.append("See which skills get dropped, which you never use, and fix them in one click:")
        if is_mac():
            L.append("Get Skill Mini (free, open source, macOS): %s%s" % (DOWNLOAD_URL, REPORT_LINK_PARAM))
        else:
            L.append("Skill Mini is macOS-only for now: %s%s . The report shows how to fix things by hand." % (DOWNLOAD_URL, REPORT_LINK_PARAM))
    return "\n".join(L)


# ---------------------------------------------------------------- 报告

def report_dir():
    d = os.path.join(HOME, "Downloads")
    return d if os.path.isdir(d) and os.access(d, os.W_OK) else tempfile.gettempdir()


def render_report(r, lang):
    data = dict(r)
    data["lang"] = lang
    data["version"] = VERSION
    data["generated"] = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    data["isMac"] = is_mac()
    data["download"] = DOWNLOAD_URL + REPORT_LINK_PARAM
    data["page"] = PAGE_URL
    data["home"] = HOME
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return REPORT_HTML.replace("__LANG__", "zh-CN" if lang == "zh" else "en").replace("__DATA__", blob)


REPORT_HTML = r"""<!doctype html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Skill 健康度报告 · ai798 Lab</title>
<style>
:root{--fg:#111;--muted:#6b6b6b;--line:#e6e6e6;--bg:#fff;--soft:#f6f6f6;--bad:#d4380d;--warn:#d48806;--ok:#389e0d;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:760px;margin:0 auto;padding:32px 20px 64px}
.brand{font-size:13px;color:var(--muted);letter-spacing:.02em}
h1{font-size:15px;font-weight:600;margin:4px 0 24px}
.hero{display:flex;gap:24px;align-items:center;flex-wrap:wrap;padding:24px;border:1px solid var(--line);border-radius:14px}
.score{font-size:72px;font-weight:700;line-height:1;font-variant-numeric:tabular-nums}
.score small{font-size:18px;color:var(--muted);font-weight:500}
.grade{display:inline-block;margin-top:8px;padding:2px 10px;border-radius:999px;font-size:14px;font-weight:600;border:1px solid currentColor}
.hero p{margin:0;font-size:17px;flex:1;min-width:220px}
h2{font-size:17px;margin:40px 0 12px}
.card{border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:10px 0}
.bar{height:12px;background:var(--soft);border-radius:6px;overflow:hidden;position:relative;margin:10px 0 6px}
.bar i{position:absolute;left:0;top:0;bottom:0;background:var(--fg);border-radius:6px}
.bar b{position:absolute;top:0;bottom:0;background:var(--bad)}
.bar u{position:absolute;top:-3px;bottom:-3px;width:2px;background:var(--fg)}
.row{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}
.muted{color:var(--muted);font-size:13px}
.bad{color:var(--bad)}.warn{color:var(--warn)}.ok{color:var(--ok)}
details{margin-top:6px}summary{cursor:pointer;color:var(--muted);font-size:13px}
ul.items{list-style:none;padding:0;margin:0}
ul.items li{padding:10px 0;border-top:1px solid var(--line)}
ul.items li:first-child{border-top:0}
.tag{font-size:12px;color:var(--muted);border:1px solid var(--line);border-radius:6px;padding:0 6px;margin-left:6px;white-space:nowrap}
code{font:12px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--muted);word-break:break-all}
.lock{background:var(--soft);border-style:dashed}
.cta{display:block;text-align:center;background:var(--fg);color:#fff;text-decoration:none;font-weight:600;padding:14px;border-radius:12px;margin:12px 0}
.cards{display:flex;gap:12px;flex-wrap:wrap}
.cards figure{margin:0;flex:1;min-width:240px}
.cards canvas{width:100%;height:auto;border:1px solid var(--line);border-radius:10px;display:block}
button{font:inherit;font-size:14px;padding:8px 14px;border-radius:8px;border:1px solid var(--fg);background:#fff;cursor:pointer;margin-top:8px}
ol{padding-left:20px}ol li{margin:6px 0}
.foot{margin-top:48px;color:var(--muted);font-size:12px}
@media (max-width:480px){.score{font-size:56px}.hero{padding:18px}}
</style>
</head>
<body>
<div class="wrap" id="app"></div>
<script>
const D = __DATA__;
const zh = D.lang === "zh";
const T = (a, b) => zh ? a : b;
const TOOL = {claude: "Claude Code", codex: "Codex"};
const GRADE = zh ? {clean:"清爽",crowded:"有点挤",overloaded:"超载",maxed:"爆仓"} : {clean:"Clean",crowded:"Crowded",overloaded:"Overloaded",maxed:"Maxed out"};
const GCOLOR = {clean:"#389e0d",crowded:"#d48806",overloaded:"#d4380d",maxed:"#a8071a"};
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt = n => n.toLocaleString("en-US");
const short = p => p.startsWith(D.home) ? "~" + p.slice(D.home.length) : p;
const S = D.score;
const inst = D.budgets.filter(b => b.installed);
const over = b => Math.round((b.used / b.budget - 1) * 100);

function headline(){
  if (!D.counts.total) return T("没找到 Claude Code 或 Codex 的 skill。", "No Claude Code or Codex skills found.");
  const ov = inst.filter(b => b.used > b.budget).sort((a,b) => over(b) - over(a));
  if (ov.length){
    const b = ov[0];
    let s = T(`你的 ${TOOL[b.tool]} 清单超额 ${over(b)}%`, `Your ${TOOL[b.tool]} skill listing is ${over(b)}% over budget`);
    if (S.squeezed) s += T(`，大约 ${S.squeezed} 个 skill 的描述挤不进去，AI 看不到它们`, `; about ${S.squeezed} skills don't fit, so the AI never sees them`);
    return s + T("。", ".");
  }
  if (S.duplicateGroups || S.longCount || S.truncatedCount) return T("清单额度还够用，不过有几处可以收拾一下。", "Your listing fits, but a few things could be tidied up.");
  return T("清单额度够用，没发现明显问题。", "Your listing fits and nothing obvious stands out.");
}

function budgetCard(b){
  const max = Math.max(b.used, b.budget);
  const usedW = Math.min(b.used, b.budget) / max * 100;
  const overW = b.used > b.budget ? (b.used - b.budget) / max * 100 : 0;
  const limit = b.budget / max * 100;
  const state = b.used > b.budget
    ? `<span class="bad">${T("超额 " + over(b) + "%", over(b) + "% over")}</span>`
    : `<span class="ok">${T("占用 ", "")}${Math.round(b.used * 100 / b.budget)}%${T("", " used")}</span>`;
  return `<div class="card"><div class="row"><b>${TOOL[b.tool]}</b>${state}</div>
  <div class="bar"><i style="width:${usedW}%"></i>${overW ? `<b style="left:${usedW}%;width:${overW}%"></b>` : ""}<u style="left:calc(${limit}% - 1px)"></u></div>
  <div class="row muted"><span>${T("清单", "Listing")} ${fmt(b.used)} / ${fmt(b.budget)} ${T("字符", "chars")}</span><span>${T("启用", "Active")} ${b.active} / ${T("共", "total")} ${b.total}</span></div>
  ${b.squeezed ? `<p style="margin:10px 0 0">${T(`大约 <b class="bad">${b.squeezed}</b> 个 skill 的描述放不进清单。`, `About <b class="bad">${b.squeezed}</b> skills don't fit in the listing.`)}</p>` : ""}
  <details><summary>${T("这条额度是怎么回事", "What is this budget?")}</summary><p class="muted">${b.tool === "claude"
    ? T("Claude Code 每次对话只留一小块地方（约 8,000 字符）放 skill 清单，AI 靠这份清单决定什么时候用哪个 skill。放不下时，调用最少的 skill 先被挤掉；单条描述超过 1,536 字符的后半段会被截掉。这里是估算，数字可能随官方版本调整。",
        "Claude Code reserves a small slice of each conversation (about 8,000 characters) for the skill listing the AI uses to decide which skill to call. When it overflows, the least-used skills are dropped first, and any description over 1,536 characters is cut off. This is an estimate and may change with official releases.")
    : T("Codex 每次对话也只留一小块地方放 skill 清单（这里按 8,000 字符估算）。放不下时先缩短描述，再整条省略。",
        "Codex also reserves a small slice of each conversation for the skill listing (estimated here at 8,000 characters). When it overflows, descriptions are shortened first, then whole entries are left out.")}</p></details></div>`;
}

function dupItem(f){
  const names = f.names.map(esc).join(" / ");
  let why;
  if (f.sub === "same") why = T(`在 ${TOOL[f.tool]} 里装了 ${f.count} 份一模一样的，都会被加载，白占额度。`, `${f.count} identical copies in ${TOOL[f.tool]}; all are loaded and waste budget.`);
  else if (f.sub === "name") why = T(`在 ${TOOL[f.tool]} 里有 ${f.count} 个同名但内容不同的版本，AI 可能调到旧的。`, `${f.count} different versions with the same name in ${TOOL[f.tool]}; the AI may pick an old one.`);
  else why = T(`两个描述的用词重合约 ${f.similarity}%，可能是同一件事的两个版本。`, `The two descriptions overlap about ${f.similarity}%; possibly two versions of the same thing.`);
  return `<li><b>${f.sub === "same" ? esc(f.names[0]) : names}</b><span class="tag">${TOOL[f.tool]}</span><div>${why}</div>
  <details><summary>${T("位置", "Locations")}</summary>${f.paths.map(p => `<code>${esc(short(p))}</code>`).join("<br>")}</details></li>`;
}

function longItem(f){
  return `<li><b>${esc(f.names[0])}</b><span class="tag">${TOOL[f.tool]}</span><div>${f.cut
    ? `<span class="bad">${T(`描述 ${fmt(f.chars)} 字符，超过 1,536 上限，后半段会被截掉。`, `${fmt(f.chars)}-char description, over the 1,536 cap; the rest is cut off.`)}</span>`
    : T(`描述 ${fmt(f.chars)} 字符，偏长，每次对话都要占清单额度。`, `${fmt(f.chars)}-char description; long, and it takes listing space in every conversation.`)}</div></li>`;
}

function rmItem(f){
  return `<li><b>${esc(f.names[0])}</b><span class="tag">${TOOL[f.tool]}</span><div>${f.sub === "broken"
    ? T("快捷方式指向的文件夹已经不存在了，留着没用。", "A shortcut whose target folder no longer exists.")
    : T("SKILL.md 里没写描述，AI 不知道什么时候该用它。", "No description in SKILL.md, so the AI never knows when to use it.")}</div>
  <details><summary>${T("位置", "Location")}</summary><code>${esc(short(f.paths[0]))}</code></details></li>`;
}

function section(title, list, render, empty){
  return `<h2>${title} <span class="muted">${list.length}</span></h2>${list.length
    ? `<div class="card"><ul class="items">${list.map(render).join("")}</ul></div>`
    : `<p class="muted">${empty}</p>`}`;
}

const dups = D.findings.filter(f => f.kind === "duplicate");
const longs = D.findings.filter(f => f.kind === "tooLong").sort((a,b) => b.chars - a.chars);
const rms = D.findings.filter(f => f.kind === "removable");

document.getElementById("app").innerHTML = `
<div class="brand">ai798 Lab · Skill ${T("健康度测试", "Health Check")}</div>
<h1>${T("你的 Skill 健康度报告", "Your skill health report")} <span class="muted">· ${D.generated}</span></h1>
<div class="hero">
  <div><div class="score">${S.total}<small> / 100</small></div><span class="grade" style="color:${GCOLOR[S.grade]}">${GRADE[S.grade]}</span></div>
  <p>${esc(headline())}</p>
</div>
<p class="muted">${T(`共扫描 ${D.counts.total} 个 skill，正在启用 ${D.counts.active} 个。扣分：额度 -${S.quotaDeduction}，重复 -${S.duplicateDeduction}，描述太长 -${S.longDeduction}。`,
  `Scanned ${D.counts.total} skills, ${D.counts.active} active. Deductions: budget -${S.quotaDeduction}, duplicates -${S.duplicateDeduction}, long descriptions -${S.longDeduction}.`)}</p>
<details><summary>${T("分数怎么算", "How the score works")}</summary><p class="muted">${T(
  "满分 100，只扣分。额度最多扣 55：不超不扣，超出部分按比例扣，超出一倍扣满，两个工具都装了取平均。重复最多扣 25：每组扣 5。描述太长最多扣 20：超过 1,024 字符每条扣 2，超过 1,536 每条扣 4。90 分以上清爽，70~89 有点挤，50~69 超载，50 以下爆仓。",
  "Starts at 100 and only deducts. Budget, up to 55: nothing if it fits, proportional beyond that, full 55 at double the budget (averaged if both tools are installed). Duplicates, up to 25: 5 per group. Long descriptions, up to 20: 2 each over 1,024 chars, 4 each over 1,536. 90+ Clean, 70-89 Crowded, 50-69 Overloaded, below 50 Maxed out.")}</p></details>

<h2>${T("清单额度", "Listing budget")}</h2>
${inst.length ? inst.map(budgetCard).join("") : `<p class="muted">${T("没找到 Claude Code 或 Codex 的 skill。", "No Claude Code or Codex skills found.")}</p>`}

${section(T("互相重复", "Duplicates"), dups, dupItem, T("没发现重复。", "No duplicates found."))}
${section(T("描述太长", "Long descriptions"), longs, longItem, T("没有超过 1,024 字符的描述。", "No description is over 1,024 characters."))}
${section(T("可以删", "Removable"), rms, rmItem, T("没发现断掉的快捷方式或没写描述的 skill。", "No broken shortcuts or skills without a description."))}
<div class="card lock"><b>${T("哪些装了从来没用过？", "Which ones have you never used?")}</b><p class="muted" style="margin:4px 0 0">${T(
  "这个测试为了隐私不读你的对话记录，所以看不出调用次数，也看不出被挤掉的具体是哪几个。Skill Mini 在你电脑上本地统计，能告诉你，并一键停用、随时恢复。",
  "To protect your privacy this test doesn't read your chat history, so it can't see usage or which exact skills get dropped. Skill Mini counts usage locally, shows you, and disables them in one click (undo anytime).")}</p></div>

<h2>${T("建议保留", "Healthy")} <span class="muted">${D.healthy}</span></h2>
<p class="muted">${T(`其余 ${D.healthy} 个启用中的 skill 本身没发现问题。`, `The other ${D.healthy} active skills have no problems of their own.`)}${S.squeezed ? T(`不过清单超额时，它们当中也有一部分会被挤掉，AI 照样看不到。`, ` But while the listing is over budget, some of them still get dropped and the AI won't see them.`) : ""}</p>

<h2>${T("下一步", "Next step")}</h2>
${D.isMac
  ? `<a class="cta" href="${D.download}" target="_blank" rel="noopener">${T("用 Skill Mini 一键处理（免费、开源）", "Fix it in one click with Skill Mini (free, open source)")}</a>
     <p class="muted">${T("停用走 Claude Code 和 Codex 的官方开关，删除先进 30 天回收站，所有操作可撤销。", "Uses the official on/off switches in Claude Code and Codex; deletions go to a 30-day trash; everything can be undone.")}</p>`
  : `<div class="card"><b>${T("Skill Mini 目前只有 Mac 版，手动也能处理：", "Skill Mini is macOS-only for now. To fix things by hand:")}</b><ol>
     <li>${T('停用 Claude Code 的 skill：在 <code>~/.claude/settings.json</code> 里加 <code>"skillOverrides": {"skill 名": "off"}</code>。', 'Disable a Claude Code skill: add <code>"skillOverrides": {"skill-name": "off"}</code> to <code>~/.claude/settings.json</code>.')}</li>
     <li>${T('停用 Codex 的 skill：在 <code>~/.codex/config.toml</code> 里加一段 <code>[[skills.config]]</code>，写上 <code>path = "SKILL.md 的完整路径"</code> 和 <code>enabled = false</code>。', 'Disable a Codex skill: add a <code>[[skills.config]]</code> block to <code>~/.codex/config.toml</code> with <code>path = "/full/path/to/SKILL.md"</code> and <code>enabled = false</code>.')}</li>
     <li>${T("重复的只留一份：插件和内置的那份优先保留，其余的停用或挪走。", "Keep one copy of each duplicate, preferring the plugin or built-in one.")}</li>
     <li>${T("描述太长的：把 SKILL.md 开头的 description 压到 300 字以内，细节挪进正文。", "For long descriptions, trim the description in SKILL.md to a few sentences and move details into the body.")}</li>
     <li>${T("改之前先备份这两个配置文件。", "Back up both config files before editing.")}</li></ol>
     <p class="muted">${T("想要 Windows 版？", "Want a Windows version?")} <a href="${D.download}" target="_blank" rel="noopener">${T("告诉我们", "Let us know")}</a></p></div>`}

<h2>${T("分享卡片", "Share card")}</h2>
<p class="muted">${T("卡片里只有分数和额度，不含任何 skill 名字和路径。", "Cards show only your score and budget, never skill names or paths.")}</p>
<div class="cards">
  <figure><canvas id="c34" width="1080" height="1440"></canvas><button data-c="c34">${T("保存竖版（小红书 / 朋友圈）", "Save portrait (3:4)")}</button></figure>
  <figure><canvas id="c169" width="1200" height="675"></canvas><button data-c="c169">${T("保存横版（X）", "Save landscape (16:9)")}</button></figure>
</div>

<div class="foot">${T(`本报告由 skill_health.py v${D.version} 在你电脑上生成，没有上传任何数据。`, `Generated on your computer by skill_health.py v${D.version}. Nothing was uploaded.`)}
${T("测试页", "Test page")}: ${esc(D.page)} · ai798 Lab</div>`;

// ---------- 分享卡片 ----------
const FONT = '-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Segoe UI",sans-serif';
function rr(ctx, x, y, w, h, r){ ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r); ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath(); }
function bar(ctx, x, y, w, h, b){
  const max = Math.max(b.used, b.budget);
  ctx.fillStyle = "#f0f0f0"; rr(ctx, x, y, w, h, h / 2); ctx.fill();
  const uw = Math.min(b.used, b.budget) / max * w;
  ctx.fillStyle = "#111"; rr(ctx, x, y, Math.max(uw, h), h, h / 2); ctx.fill();
  if (b.used > b.budget){ ctx.fillStyle = "#d4380d"; ctx.fillRect(x + uw, y, w - uw, h); rr(ctx, x + w - h, y, h, h, h / 2); ctx.fill(); }
  ctx.fillStyle = "#111"; ctx.fillRect(x + b.budget / max * w - 2, y - 8, 4, h + 16);
}
function card(id){
  const cv = document.getElementById(id), ctx = cv.getContext("2d"), W = cv.width, H = cv.height, portrait = H > W;
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, W, H);
  const P = portrait ? 90 : 70;
  ctx.textBaseline = "alphabetic"; ctx.fillStyle = "#6b6b6b";
  ctx.font = `500 ${portrait ? 34 : 26}px ${FONT}`;
  ctx.fillText(T("我的 Skill 健康度", "My Skill Health"), P, P + (portrait ? 40 : 30));
  ctx.fillStyle = "#111"; ctx.font = `700 ${portrait ? 260 : 170}px ${FONT}`;
  const sy = portrait ? 420 : 270;
  ctx.fillText(String(S.total), P - 8, sy);
  const sw = ctx.measureText(String(S.total)).width;
  ctx.font = `500 ${portrait ? 48 : 34}px ${FONT}`; ctx.fillStyle = "#6b6b6b";
  ctx.fillText("/ 100", P + sw + 14, sy);
  ctx.font = `700 ${portrait ? 64 : 46}px ${FONT}`; ctx.fillStyle = GCOLOR[S.grade];
  ctx.fillText(GRADE[S.grade], P, sy + (portrait ? 100 : 72));
  let y = portrait ? 680 : 120;
  const bx = portrait ? P : 620, bw = portrait ? W - 2 * P : W - bx - P;
  const list = inst.length ? inst : [];
  for (const b of list){
    ctx.font = `600 ${portrait ? 38 : 28}px ${FONT}`; ctx.fillStyle = "#111";
    ctx.fillText(TOOL[b.tool], bx, y);
    const st = b.used > b.budget ? T(`超额 ${over(b)}%`, `${over(b)}% over`) : T(`占用 ${Math.round(b.used * 100 / b.budget)}%`, `${Math.round(b.used * 100 / b.budget)}% used`);
    ctx.fillStyle = b.used > b.budget ? "#d4380d" : "#389e0d"; ctx.textAlign = "right";
    ctx.fillText(st, bx + bw, y); ctx.textAlign = "left";
    bar(ctx, bx, y + (portrait ? 28 : 20), bw, portrait ? 26 : 18, b);
    y += portrait ? 150 : 110;
  }
  ctx.fillStyle = "#111"; ctx.font = `500 ${portrait ? 36 : 26}px ${FONT}`;
  const facts = [];
  if (S.squeezed) facts.push(T(`约 ${S.squeezed} 个 skill 挤不进清单`, `~${S.squeezed} skills don't fit`));
  facts.push(T(`重复 ${S.duplicateGroups} 组 · 描述太长 ${S.longCount + S.truncatedCount} 条`, `${S.duplicateGroups} duplicate groups · ${S.longCount + S.truncatedCount} long descriptions`));
  for (const f of facts){ ctx.fillText(f, bx, y); y += portrait ? 60 : 44; }
  if (portrait){ ctx.fillStyle = "#111"; ctx.font = `700 46px ${FONT}`; ctx.fillText(T("你装的 skill 健康吗？测一下", "How healthy are your skills?"), P, H - 230); }
  ctx.fillStyle = "#e6e6e6"; ctx.fillRect(P, H - (portrait ? 170 : 110), W - 2 * P, 2);
  ctx.fillStyle = "#6b6b6b"; ctx.font = `500 ${portrait ? 30 : 22}px ${FONT}`;
  ctx.fillText(T("全本地测试 · ai798 Lab Skill 健康度测试", "Tested locally · ai798 Lab Skill Health Check"), P, H - (portrait ? 105 : 62));
  ctx.fillStyle = "#111"; ctx.font = `600 ${portrait ? 30 : 22}px ${FONT}`;
  ctx.fillText(D.page.replace("https://", ""), P, H - (portrait ? 60 : 30));
}
card("c34"); card("c169");
document.querySelectorAll("button[data-c]").forEach(btn => btn.addEventListener("click", () => {
  const a = document.createElement("a");
  a.download = `skill-health-${S.total}-${btn.dataset.c === "c34" ? "3x4" : "16x9"}.png`;
  a.href = document.getElementById(btn.dataset.c).toDataURL("image/png");
  a.click();
}));
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="Skill Health Check by ai798 Lab (read-only, offline)")
    ap.add_argument("--lang", choices=["zh", "en"], help="report language (default: auto)")
    ap.add_argument("--json", action="store_true", help="print JSON result only, write no report")
    ap.add_argument("--out", help="folder for the report (default: Downloads)")
    a = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    lang = a.lang or detect_lang()
    skills = scan()
    r = check(skills)
    if a.json:
        print(json.dumps(dict(version=VERSION, **r), ensure_ascii=False, indent=1))
        return
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    page = render_report(r, lang)
    dirs = [os.path.abspath(os.path.expanduser(a.out))] if a.out else [report_dir(), tempfile.gettempdir()]
    path, err = None, None
    for d in dirs:
        cand = os.path.join(d, "skill-health-report-%s.html" % stamp)
        n = 2
        while os.path.exists(cand):
            cand = os.path.join(d, "skill-health-report-%s-%d.html" % (stamp, n))
            n += 1
        try:
            with open(cand, "w", encoding="utf-8") as f:
                f.write(page)
            path = cand
            break
        except Exception as e:   # 比如沙箱不让写“下载”文件夹，就换系统临时目录
            err = e
    if path is None:
        print("(report not written: %s)" % err)
    print(terminal_summary(r, lang, path))


if __name__ == "__main__":
    main()
