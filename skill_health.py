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
  ~/.codex/config.toml                           只取插件和 skill 的开关、模型名，和清单额度有关的几项设置
  ~/.codex/models_cache.json                     只取模型的上下文大小（用来算清单额度）
  skill 文件夹里的 agents/openai.yaml              只看它是不是“点名才用”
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

VERSION = "1.2.0"
DOWNLOAD_URL = "https://ai798lab.com/tools/skillmini"
REPORT_LINK_PARAM = "?from=report"
PAGE_URL = "https://ai798lab.com/tools/skill-health"

# 和 Skill Mini 的 HealthCheck.swift 同一套口径
CLAUDE_BUDGET = 8000       # 字符
PER_ENTRY_CAP = 1536       # Claude Code 单条描述截断上限
LONG_THRESHOLD = 1024
# Codex 按 token 算（1 token ≈ 4 字节）。依据：learn.chatgpt.com/docs/build-skills 和 Codex 0.179.0 源码
CODEX_BUDGET_UNKNOWN = 2000    # 不知道模型上下文多大时
CODEX_BUDGET_MAX_SETTING = 10000
CODEX_DESC_CAP = 1024
CODEX_HEADER_BYTES = 355
CODEX_REMOTE = "openai-curated-remote"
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


def codex_settings(text):
    """只取这里用得到的几项简单设置，键写成「段名.键名」"""
    out, section = {}, ""
    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith("["):
            section = "[[" if line.startswith("[[") else line[1:].split("]", 1)[0].strip()
            continue
        if line.startswith("#") or section == "[[" or "=" not in line:
            continue
        key, value = (x.strip() for x in line.split("=", 1))
        if value[:1] in ('"', "'"):
            value = value[1:].split(value[0], 1)[0]
        else:
            value = value.split("#", 1)[0].strip().replace("_", "")
        out[section + "." + key if section else key] = value
    return out


def _positive_int(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def codex_listing():
    """Codex 的清单带不带描述、最多放多少 token。
    0.176.0 起默认只列名字和位置。可靠的版本号只写在对话记录里，这个测试不读对话记录，
    所以一律按新版算，除非你在 config.toml 里改过。"""
    cfg = codex_settings(codex_config_text())
    cache = load_json(os.path.join(HOME, ".codex", "models_cache.json"))
    cache = cache if isinstance(cache, dict) else {}
    describes, budget = False, CODEX_BUDGET_UNKNOWN

    omit = cfg.get("features.omit_skill_descriptions")
    if omit is not None:
        describes = omit == "false"

    custom = _positive_int(cfg.get("skills.max_context_tokens"))
    if custom:
        budget = min(custom, CODEX_BUDGET_MAX_SETTING)
    else:
        models = cache.get("models") if isinstance(cache.get("models"), list) else []
        models = [m for m in models if isinstance(m, dict)]
        if "model" in cfg:
            model = next((m for m in models if m.get("slug") == cfg["model"]), {})
        else:
            model = models[0] if models else {}
        window = _positive_int(cfg.get("model_context_window")) or _positive_int(model.get("context_window"))
        if window:
            budget = max(1, window * 2 // 100)
    return dict(describes=describes, budget=budget)


def codex_named_only(d):
    """agents/openai.yaml 里写了 allow_implicit_invocation: false 的，不进清单"""
    t = read_text(os.path.join(d, "agents", "openai.yaml")) or ""
    return re.search(r"(?m)^\s*allow_implicit_invocation:\s*false\b", t) is not None


def codex_loaded_plugins(text):
    """桌面版从云端装的插件不写进 config.toml，以缓存文件夹为准；有云端插件时，旧商店那批不再载入"""
    remote = children(os.path.join(HOME, ".codex", "plugins", "cache", CODEX_REMOTE))
    local = codex_plugins(text)
    if remote:
        replaced = {n + "@openai-bundled" for n in ("sites", "visualize") if n in remote}
        local = [(k, v) for k, v in local
                 if not k.endswith("@openai-curated") and not k.endswith("@" + CODEX_REMOTE) and k not in replaced]
    return local + [(n + "@" + CODEX_REMOTE, True) for n in remote]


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
    for key, on in codex_loaded_plugins(cfg):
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

    for it in out:
        it["listed"] = not (it["tool"] == "codex" and codex_named_only(it["path"]))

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


def listing_cost(s, codex, shortest=False):
    """一条 skill 占多少：Claude 按字符，Codex 按 token"""
    if s["tool"] != "codex":
        return len(s["name"]) + min(len(s["desc"]), PER_ENTRY_CAP) + 4
    if not s["listed"]:
        return 0
    # 真实的一行：「- 插件:名字: 描述 (file: r1/文件夹/SKILL.md)」
    prefix = s["plugin"].split("@", 1)[0] + ":" if s["plugin"] else ""
    name = s["name"] if s["name"].startswith(prefix) else prefix + s["name"]
    n = utf8_len(name) + utf8_len(s["dirName"]) + 25
    if codex["describes"] and not shortest and s["desc"]:
        n += utf8_len(s["desc"][:CODEX_DESC_CAP]) + 1
    return (n + 3) // 4


def utf8_len(t):
    return len(t.encode("utf-8", errors="replace"))


def loaded_once(tool, lst):
    """Codex 里原文件和指向它的快捷方式只加载一次，占用只算一份（留原文件）"""
    if tool != "codex":
        return lst
    seen = {s["realPath"] for s in lst if not s["isSymlink"]}
    out = []
    for s in lst:
        if s["isSymlink"]:
            if s["realPath"] in seen:
                continue
            seen.add(s["realPath"])
        out.append(s)
    return out


def listing_overhead(tool, lst):
    """除了每条 skill，Codex 的清单里还有开头说明，和每个所在文件夹的完整路径"""
    roots = {os.path.dirname(s["path"]) for s in lst if s["listed"]}
    if tool != "codex" or not roots:
        return 0
    return (CODEX_HEADER_BYTES + sum(utf8_len(x) + 13 for x in roots) + 3) // 4


def swift_round(x):
    # Swift 的 .rounded() 是四舍五入（远离 0），Python 的 round 是银行家舍入
    return int(x + 0.5) if x >= 0 else -int(-x + 0.5)


def check(skills, codex):
    active = [s for s in skills if s["active"]]

    def reads_desc(s):
        # AI 开对话时读不到描述的，不谈描述长短
        return s["tool"] != "codex" or (codex["describes"] and s["listed"])

    def too_long(s):
        return reads_desc(s) and len(s["desc"]) > LONG_THRESHOLD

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
        # 原文件和指向它的快捷方式，两个工具都只加载一次，不算重复
        copies = len({x["realPath"] for x in g})
        if copies < 2:
            continue
        k = keeper(g)
        findings.append(dict(kind="duplicate", sub="same", tool=tool, names=[x["name"] for x in g],
                             count=copies, keep=k["name"], paths=[x["path"] for x in g]))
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
        # Codex 把插件里的 skill 显示成「插件:名字」，不同插件之间不算重名
        if tool == "codex" and all(x["plugin"] for x in g) and len({x["plugin"] for x in g}) == len(g):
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
        if too_long(s):
            findings.append(dict(kind="tooLong", tool=s["tool"], names=[s["name"]], chars=n,
                                 cut=(n > PER_ENTRY_CAP and s["tool"] == "claude"), paths=[s["path"]]))

    # 额度 + 灯阵（一颗灯 = 一个 skill，按 AI 读清单的顺序：放得下的在前，放不下的在后，最后是已停用）
    budgets = []
    installed_tools = {s["tool"] for s in skills}
    dup_names = set()
    for f in findings:
        if f["kind"] == "duplicate":
            dup_names.update((f["tool"], n) for n in f["names"])
    for tool in ("claude", "codex"):
        lst = [s for s in active if s["tool"] == tool]
        budget = codex["budget"] if tool == "codex" else CLAUDE_BUDGET
        once = loaded_once(tool, lst)
        overhead = listing_overhead(tool, once)
        used = overhead + sum(listing_cost(s, codex) for s in once)
        room = budget - overhead
        inside, outside = [], []
        # Codex：自带的在前，其余按名字；放不下时先缩短描述，名字和位置都放不下才整条挤掉
        for s in sorted((s for s in once if s["listed"]),
                        key=lambda s: (tool == "codex" and s["source"] != "system", s["name"])):
            c = listing_cost(s, codex, shortest=True)
            if c <= room:
                room -= c
                inside.append(s)
            else:
                outside.append(s)

        def lamp(s, out=False):
            if out:
                k = "out"
            elif (tool, s["name"]) in dup_names:
                k = "dup"
            elif too_long(s):
                k = "long"
            else:
                k = "ok"
            return dict(n=s["name"], k=k)

        lamps = [lamp(s) for s in inside] + [lamp(s, True) for s in outside]
        lamps += [dict(n=s["name"], k="off") for s in skills if s["tool"] == tool and not s["active"]]
        budgets.append(dict(tool=tool, installed=tool in installed_tools, used=used, budget=budget,
                            unit="token" if tool == "codex" else "char",
                            active=len(lst), total=len([s for s in skills if s["tool"] == tool]),
                            squeezed=len(outside) if used > budget else 0,
                            cut=len(inside) if outside else -1, lamps=lamps))

    # 总分（照 HealthScore.compute）
    inst = [b for b in budgets if b["installed"]]
    parts = [min(max(b["used"] / max(b["budget"], 1) - 1, 0), 1) * QUOTA_W for b in inst]
    quota = swift_round(sum(parts) / len(parts)) if parts else 0
    dup_groups = len([f for f in findings if f["kind"] == "duplicate"])
    lens = [len(s["desc"]) for s in active if reads_desc(s)]
    long_count = len([n for n in lens if LONG_THRESHOLD < n <= PER_ENTRY_CAP])
    trunc_count = len([n for n in lens if n > PER_ENTRY_CAP])
    dup_ded = min(dup_groups * 5, DUP_W)
    long_ded = min(long_count * 2 + trunc_count * 4, LONG_W)
    total = max(0, 100 - quota - dup_ded - long_ded)
    grade = "clean" if total >= 90 else "crowded" if total >= 70 else "overloaded" if total >= 50 else "maxed"
    healthy = len([s for s in active if s["id"] not in grouped and not too_long(s) and s["desc"]])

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
                s += "，大约 %d 个 skill 放不下，AI 不一定想得起它们" % r["score"]["squeezed"]
            return s + "。"
        if r["score"]["duplicateGroups"] or r["score"]["longCount"] or r["score"]["truncatedCount"]:
            return "清单额度还够用，不过有几处可以收拾一下。"
        return "清单额度够用，没发现明显问题。"
    if over:
        b = max(over, key=pct_over)
        s = "Your %s skill listing is %d%% over budget" % (TOOL[b["tool"]], pct_over(b))
        if r["score"]["squeezed"]:
            s += "; about %d skills don't fit, so the AI may not think to use them" % r["score"]["squeezed"]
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
            L.append("  %-12s 启用 %d 个，清单 %s / %s %s（%s）" % (TOOL[b["tool"]], b["active"], format(b["used"], ","), format(b["budget"], ","), "token" if b["unit"] == "token" else "字符", state))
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
            L.append("  %-12s %d active, listing %s / %s %s (%s)" % (TOOL[b["tool"]], b["active"], format(b["used"], ","), format(b["budget"], ","), "tokens" if b["unit"] == "token" else "chars", state))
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
:root{
  --chassis:#E6E3DC;--tray:#DCD9D2;--cap:#FAF9F6;--cap2:#ECEAE4;--capEdge:#C3BFB6;
  --ink:#1C1B19;--ink2:#4B4843;--ink3:#625E57;--ink4:#B4B0A7;--line:rgba(28,27,25,.09);
  --lcd:#0E0E0F;--lcdInk:#EEEBE5;--lcdDim:#8A867E;--lcdOff:#1E1D1C;--lcdText:#CFCBC3;--lcdLine:#232325;
  --org:#F26A1B;--orgLit:#FF8A3D;--orgDeep:#B84A0C;--red:#E8452C;--amb:#F2A413;--grn:#2DB665;--redInk:#B03A27;--ambInk:#7A5A12;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --ui:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Segoe UI",Roboto,sans-serif;
}
*{box-sizing:border-box}
html{background:var(--chassis)}
body{margin:0;color:var(--ink);font:14px/1.6 var(--ui);-webkit-font-smoothing:antialiased}
.wrap{max-width:1080px;margin:0 auto;padding:28px 24px 64px}
.top{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap;margin-bottom:18px}
.top h1{font-size:20px;margin:0;font-weight:700;letter-spacing:.01em}
.sub{font-size:12px;color:var(--ink3)}
.brand{font:600 11px var(--mono);letter-spacing:.12em;color:var(--ink3)}
.mono{font-family:var(--mono)}
.lbl{font:500 11px var(--ui);letter-spacing:.2px;color:var(--lcdDim);white-space:nowrap}
.lbl.num{font:600 10px var(--mono);letter-spacing:1.4px;text-transform:uppercase}

/* LCD 主面板 */
.lcdtray{padding:4px;border-radius:14px;background:#1D1D20;box-shadow:inset 0 2px 2px rgba(0,0,0,.55),0 0 0 .5px rgba(0,0,0,.05),0 1px 0 rgba(255,255,255,.05)}
.lcd{background:var(--lcd);border-radius:10px;color:var(--lcdText);display:grid;grid-template-columns:auto minmax(200px,1fr) minmax(280px,1.5fr);position:relative;overflow:hidden}
.lcd::after{content:"";position:absolute;inset:0;pointer-events:none;border-radius:inherit;box-shadow:inset 0 0 0 1px rgba(0,0,0,.6);
  background:linear-gradient(to bottom right,rgba(255,255,255,.065) 0,rgba(255,255,255,0) 32%),repeating-linear-gradient(180deg,rgba(255,255,255,.022) 0 1px,transparent 1px 3px)}
.lcd>section{padding:18px 22px;border-left:1px solid var(--lcdLine);display:flex;flex-direction:column;min-width:0}
.lcd>section:first-child{border-left:0}
.grade{display:flex;align-items:center;gap:8px;margin-top:14px;font-size:24px;font-weight:700;letter-spacing:5px;color:#FF8A3D;text-shadow:0 0 7px rgba(255,138,61,.75);white-space:nowrap}
.grade.latin{letter-spacing:1.5px}
.led{width:7px;height:7px;border-radius:50%;flex:none;display:inline-block}
.say{font-size:13px;line-height:20px;color:var(--lcdText);margin:12px 0 14px}
.say mark{background:rgba(232,69,44,.28);color:#fff;padding:0 2px;border-radius:2px}
.ded{margin-top:auto;display:flex;gap:16px;flex-wrap:wrap;font-size:12px;color:#BDB8AF}
.ded b{font:700 12px var(--mono);color:#fff;margin-left:4px}.ded b.z{color:var(--lcdDim)}
.ded i{font:500 10px var(--mono);color:var(--lcdDim);font-style:normal}
.fh{display:flex;align-items:baseline;gap:8px;margin:12px 0 8px;white-space:nowrap;overflow:hidden}
.fh:first-of-type{margin-top:10px}
.fh .t{font-size:12px;font-weight:600;color:var(--lcdInk)}
.fh .m{font:500 11px var(--mono);color:var(--lcdDim)}
.fh .o{font-size:11px;font-weight:700;color:var(--red)}
.lamps{display:flex;flex-wrap:wrap;gap:4px}
.lp{width:11px;height:11px;border-radius:3px;flex:none}
.lp.ok,.lp.long{background:#E9E5DD;box-shadow:0 0 4px rgba(233,229,221,.35)}
.lp.long{box-shadow:inset 0 0 0 2.5px var(--amb)}
.lp.dup{background:var(--amb);box-shadow:0 0 5px rgba(242,164,19,.55)}
.lp.out{background:rgba(232,69,44,.4);box-shadow:inset 0 0 0 1px rgba(232,69,44,.9)}
.lp.off{box-shadow:inset 0 0 0 1px #4A4844}
.lp.cut{width:2px;margin:-2px 1px;height:15px;border-radius:1px;background:#fff;box-shadow:0 0 5px rgba(255,255,255,.8)}
.legend{display:flex;gap:12px;flex-wrap:wrap;margin-top:auto;padding-top:14px;font-size:11px;color:var(--lcdDim)}
.legend span{display:flex;align-items:center;gap:5px}
.legend .lp{width:10px;height:10px}

/* 四张键帽卡 */
.keys{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:18px 0 6px}
.cap{background:linear-gradient(var(--cap),var(--cap2));border-radius:10px;box-shadow:0 1.5px 0 var(--capEdge),0 3px 4px rgba(0,0,0,.10),inset 0 1px 0 #fff}
.key{padding:10px 14px 11px;position:relative}
.key.hot{background:linear-gradient(rgba(0,0,0,.05),rgba(0,0,0,.05)),linear-gradient(var(--cap2),var(--cap));box-shadow:inset 0 0 0 2px var(--org),0 .5px .5px rgba(0,0,0,.03);transform:translateY(1.5px)}
.key .n{font-size:13px;font-weight:600;color:var(--ink2);line-height:17px;display:block}
.key .led{position:absolute;right:14px;top:15px}
.key .v{font:800 30px/1 var(--mono);letter-spacing:-.02em;margin-top:5px}
.key .v small{font:600 12px var(--ui);margin-left:3px;color:var(--ink2)}
.key .c{font-size:11px;line-height:15px;color:var(--ink3);margin-top:3px}

/* 明细 */
h2{font-size:15px;margin:28px 0 10px;display:flex;align-items:center;gap:8px}
h2 .cnt{font:700 12px var(--mono);color:var(--ink3);background:rgba(28,27,25,.07);border-radius:6px;padding:0 7px}
.tray{background:var(--tray);border-radius:14px;padding:8px;box-shadow:inset 0 2px 2px rgba(0,0,0,.13),0 0 0 .5px rgba(0,0,0,.05),0 1px 0 rgba(255,255,255,.8)}
.row,.thead{display:grid;grid-template-columns:34px minmax(140px,240px) 1fr auto auto;gap:12px;align-items:center;padding:10px 14px;margin:6px 0}
.thead{padding:4px 14px 2px;margin:0}
.thead .lbl{color:var(--ink3)}
.row{border-radius:9px;background:linear-gradient(var(--cap),var(--cap2));box-shadow:inset 0 1px 0 rgba(255,255,255,.7),0 1px 1.5px rgba(0,0,0,.08)}
.row:first-child{margin-top:0}.row:last-child{margin-bottom:0}
.row .i{font:600 11px var(--mono);color:var(--ink3)}
.row .nm{font:700 13px var(--mono);overflow-wrap:anywhere}
.row .why{font-size:13px;color:var(--ink2)}
.row .why .bad{color:var(--redInk);font-weight:600}
.row .more{grid-column:2/-1;margin-top:-2px}
/* 7 展开键：小键帽 + chevron */
.mini{display:inline-flex;align-items:center;gap:5px;font:600 11px var(--ui);color:var(--ink2);height:22px;padding:0 8px;border:0;border-radius:6px;cursor:pointer;white-space:nowrap;
  background:linear-gradient(var(--cap),var(--cap2));box-shadow:0 1.5px 0 var(--capEdge),0 2px 3px rgba(0,0,0,.08),inset 0 1px 0 #fff}
.mini svg{transition:transform .15s}
.mini[aria-expanded="true"]{background:linear-gradient(rgba(0,0,0,.05),rgba(0,0,0,.05)),linear-gradient(var(--cap2),var(--cap));box-shadow:0 .5px .5px rgba(0,0,0,.05);transform:translateY(1.5px)}
.mini[aria-expanded="true"] svg{transform:rotate(180deg)}
.more[hidden]{display:none}
code{font:11px var(--mono);color:var(--ink3);word-break:break-all}
.tag{font:600 10px var(--mono);letter-spacing:.04em;color:var(--ink3);border:1px solid var(--capEdge);border-radius:5px;padding:1px 6px;white-space:nowrap}
.empty{color:var(--ink3);font-size:13px;margin:0}

/* 锁住的卡 */
.lockwrap{margin-top:28px}
.lock{display:flex !important;gap:22px;align-items:center;padding:18px 20px}
.lock .txt b{color:var(--lcdInk);font-size:14px}
.lock .txt p{margin:6px 0 0;font-size:13px;line-height:20px;color:var(--lcdText)}

/* 下一步 */
.cta{display:flex;align-items:center;justify-content:center;gap:8px;text-decoration:none;color:#1E1206;font-weight:600;font-size:14px;height:44px;border-radius:10px;margin:12px 0 10px;
  background:linear-gradient(#FF8E45,#F0621A);box-shadow:0 1.5px 0 var(--orgDeep),0 3px 6px rgba(242,101,29,.32),inset 0 1px 0 rgba(255,255,255,.35)}
.cta:hover{filter:brightness(1.03)}
.cta:active{transform:translateY(1.5px);box-shadow:0 .5px .5px rgba(242,101,29,.1),inset 0 0 0 100px rgba(0,0,0,.10)}
.note{font-size:12px;color:var(--ink3)}
.guide{padding:16px 20px}.guide ol{margin:8px 0 6px;padding-left:20px}.guide li{margin:6px 0;color:var(--ink2)}
.guide code{color:var(--ink)}

/* 分享卡片 */
.cards{display:flex;gap:16px;flex-wrap:wrap;align-items:flex-start}
.cards figure{margin:0;flex:1;min-width:240px}
.cards figure:first-child{flex:0.75}
.cards canvas{width:100%;height:auto;display:block;border-radius:12px;box-shadow:0 1px 0 var(--capEdge),0 4px 14px rgba(0,0,0,.12)}
.btn{font:600 13px var(--ui);color:var(--ink);height:32px;padding:0 12px;border-radius:8px;border:0;cursor:pointer;margin-top:12px;
  background:linear-gradient(var(--cap),var(--cap2));box-shadow:0 1.5px 0 var(--capEdge),0 3px 4px rgba(0,0,0,.10),inset 0 1px 0 #fff}
.btn:active{transform:translateY(1.5px);background:linear-gradient(rgba(0,0,0,.05),rgba(0,0,0,.05)),linear-gradient(var(--cap2),var(--cap));box-shadow:0 .5px .5px rgba(0,0,0,.03)}
.how{margin-top:12px}.how .more p{font-size:12px;color:var(--ink3);margin:8px 0 0;max-width:820px}
.foot{margin-top:44px;font:11px var(--mono);color:var(--ink3);display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}

@media (max-width:900px){
  .lcd{grid-template-columns:auto 1fr}
  .lcd>section:nth-child(3){grid-column:1/-1;border-left:0;border-top:1px solid var(--lcdLine)}
  .keys{grid-template-columns:repeat(2,1fr)}
}
@media (max-width:560px){
  .wrap{padding:20px 14px 48px}
  .lcd{grid-template-columns:1fr}
  .lcd>section{border-left:0;border-top:1px solid var(--lcdLine);padding:16px}
  .lcd>section:first-child{border-top:0;flex-direction:row;align-items:center;justify-content:space-between}
  .lcd>section:first-child{flex-wrap:wrap}
  .lcd>section:first-child .lbl{flex-basis:100%;margin-bottom:10px}
  .lcd>section:first-child>div[style]{margin-top:0 !important}
  .lcd>section:first-child .grade{margin-top:0}
  .keys{gap:10px}.key{padding:10px 12px}.key .v{font-size:28px}
  .row{grid-template-columns:28px 1fr auto;gap:4px 10px}
  .thead{display:none}
  .row .nm{grid-column:2}.row .why{grid-column:2/-1}.row .tag{grid-column:2;justify-self:start}.row .mini{grid-column:3;grid-row:1}
  .row .more{grid-column:2/-1}
  .lock{flex-direction:column;align-items:flex-start}
  .cards figure:first-child{flex:1}
}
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
const C = {org:"#FF8A3D", red:"#E8452C", amb:"#F2A413", grn:"#2DB665", off:"#1E1D1C", white:"#E9E5DD", lcd:"#0E0E0F", dim:"#8A867E", text:"#CFCBC3", ink:"#EEEBE5", chassis:"#E6E3DC"};
const LED = g => g === "clean" ? C.grn : g === "maxed" ? C.red : C.amb;
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt = n => n.toLocaleString("en-US");
const K = n => n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, "") + "K" : String(n);
const pad2 = n => String(n).padStart(2, "0");
const short = p => p.startsWith(D.home) ? "~" + p.slice(D.home.length) : p;
const S = D.score;
const inst = D.budgets.filter(b => b.installed);
const isCJK = t => /[\u3000-\u9fff\uff00-\uffef]/.test(t);
const L = t => `<div class="lbl${isCJK(t) ? "" : " num"}">${t}</div>`;
const ledCss = c => `background:${c};box-shadow:0 0 0 2px ${c}38,0 0 3.5px ${c}e6`;
const CHEV = '<svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 3.5 5 6.5 8 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
let uid = 0;
const toggle = (label, body, cls) => { const id = "m" + (++uid); return `<button class="mini" type="button" aria-expanded="false" aria-controls="${id}">${label}${CHEV}</button><div class="more${cls ? " " + cls : ""}" id="${id}" hidden>${body}</div>`; };
const pct = b => Math.round(b.used / Math.max(b.budget, 1) * 100);

// ---------- 5×7 点阵数字（和 Skill Mini 同一套字形） ----------
const GLYPH = {
  "0":["01110","10001","10011","10101","11001","10001","01110"],"1":["00100","01100","00100","00100","00100","00100","01110"],
  "2":["01110","10001","00001","00010","00100","01000","11111"],"3":["11111","00010","00100","00010","00001","10001","01110"],
  "4":["00010","00110","01010","10010","11111","00010","00010"],"5":["11111","10000","11110","00001","00001","10001","01110"],
  "6":["00110","01000","10000","11110","10001","10001","01110"],"7":["11111","00001","00010","00100","01000","01000","01000"],
  "8":["01110","10001","10001","01110","10001","10001","01110"],"9":["01110","10001","10001","01111","00001","00010","01100"],
  "?":["01110","10001","00001","00010","00100","00000","00100"]
};
function dmSize(text, dot){ const gap = Math.max(1.5, dot * .26), cell = dot + gap, cw = 5 * cell + cell * .8; return {gap, cell, cw, w: text.length * cw - cell * .8 - gap, h: 7 * cell - gap}; }
function dmSVG(text, dot, on = C.org, off = C.off){
  const m = dmSize(text, dot); let lit = "", dark = "";
  [...text].forEach((ch, k) => { const g = GLYPH[ch]; if (!g) return;
    for (let r = 0; r < 7; r++) for (let c = 0; c < 5; c++){
      const x = (k * m.cw + c * m.cell).toFixed(2), y = (r * m.cell).toFixed(2), rect = `<rect x="${x}" y="${y}" width="${dot}" height="${dot}" rx="${(dot * .24).toFixed(2)}"/>`;
      if (g[r][c] === "1") lit += rect; else dark += rect; } });
  const id = "g" + Math.random().toString(36).slice(2, 8);
  return `<svg width="${m.w.toFixed(1)}" height="${m.h.toFixed(1)}" viewBox="-${dot} -${dot} ${(m.w + 2 * dot).toFixed(1)} ${(m.h + 2 * dot).toFixed(1)}" style="margin:-${dot}px;max-width:calc(100% + ${2 * dot}px)" role="img" aria-label="${esc(text)}">
    <defs><filter id="${id}" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="${(dot * .4).toFixed(1)}" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>
    <g fill="${off}">${dark}</g><g fill="${on}" filter="url(#${id})">${lit}</g></svg>`;
}
function dmCanvas(ctx, text, x, y, dot, on = C.org, off = C.off){
  const m = dmSize(text, dot);
  [...text].forEach((ch, k) => { const g = GLYPH[ch]; if (!g) return;
    for (let r = 0; r < 7; r++) for (let c = 0; c < 5; c++){
      const lit = g[r][c] === "1";
      ctx.save(); ctx.fillStyle = lit ? on : off;
      if (lit){ ctx.shadowColor = "rgba(255,138,61,.75)"; ctx.shadowBlur = dot * .9; }
      rr(ctx, x + k * m.cw + c * m.cell, y + r * m.cell, dot, dot, dot * .24); ctx.fill(); ctx.restore(); } });
  return m;
}
function rr(ctx, x, y, w, h, r){ ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r); ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath(); }

// ---------- 文案 ----------
function say(){
  if (!D.counts.total) return esc(T("这台电脑上没找到 Claude Code 或 Codex 的 Skill。", "No Claude Code or Codex skills found on this computer."));
  const mk = s => `<mark>${esc(s)}</mark>`;
  if (S.quotaDeduction > 0){
    const r = Math.max(...inst.map(b => b.used / Math.max(b.budget, 1)));
    const p = Math.round((r - 1) * 100);
    let s;
    if (S.squeezed) s = r >= 2 ? T(`AI 已经看不全你的 Skill：额度超了一倍多，约${mk(S.squeezed + " 个")}放不下。`, `The AI can no longer see all your skills: the listing is more than double its budget, and about ${mk(S.squeezed)} skills don't fit.`)
                           : T(`AI 已经看不全你的 Skill：额度超了 ${p}%，约${mk(S.squeezed + " 个")}放不下。`, `The AI can no longer see all your skills: the listing is ${p}% over budget, and about ${mk(S.squeezed)} skills don't fit.`);
    else s = T(`AI 已经看不全你的 Skill：额度超了 ${p}%。`, `The AI can no longer see all your skills: the listing is ${p}% over budget.`);
    return s + " " + esc(T("具体挤掉的是哪几个、哪些从没用过，Skill Mini 能告诉你。", "Skill Mini can show which ones are dropped and which you never use."));
  }
  if (S.duplicateDeduction > 0) return T(`额度够用，但有${mk(S.duplicateGroups + " 组")}Skill 互相重复，AI 会在它们之间犹豫。`, `Your listing fits, but ${mk(S.duplicateGroups + " groups")} of skills overlap, so the AI may hesitate between them.`);
  if (S.longDeduction > 0) return T(`额度够用，但有${mk((S.longCount + S.truncatedCount) + " 个")}描述太长，每次开对话都要多读一遍。`, `Your listing fits, but ${mk(S.longCount + S.truncatedCount)} descriptions are too long and get re-read in every conversation.`);
  return esc(T("很清爽：AI 能看全你的每一个 Skill，没有重复，描述长度也合适。", "Clean: the AI can see every skill, with no duplicates and sensible descriptions."));
}

function fieldHead(b){
  const out = b.squeezed;
  return `<div class="fh"><span class="t">${TOOL[b.tool]}</span><span class="m">${T(`${b.active} 个 · 用了 ${K(b.used)} / ${K(b.budget)}`, `${b.active} · ${K(b.used)} / ${K(b.budget)} used`)}</span>${out
    ? `<span class="o">${T(`${out} 个被挤掉`, `${out} dropped`)}</span>`
    : (pct(b) < 100 ? `<span class="m">${T(`还有 ${100 - pct(b)}% 空位`, `${100 - pct(b)}% free`)}</span>` : "")}</div>`;
}
const SAYK = {ok: T("AI 看得全", "visible to the AI"), out: T("放不下，AI 不一定想得起它", "dropped from the listing"), dup: T("和别的 Skill 互相重复", "overlaps another skill"), long: T("描述太长", "description too long"), off: T("已停用", "disabled")};
function lampsHTML(b){
  return `<div class="lamps">${b.lamps.map((l, i) => (i === b.cut ? `<i class="lp cut" title="${esc(T("额度到这里用完，后面的被挤掉", "Budget runs out here"))}"></i>` : "") +
    `<i class="lp ${l.k}" title="${esc(l.n)}：${esc(SAYK[l.k])}"></i>`).join("")}</div>`;
}
const legend = () => `<div class="legend">${[["ok", T("看得全", "Visible")], ["out", T("被挤掉", "Dropped")], ["dup", T("互相重复", "Duplicate")], ["long", T("描述太长", "Too long")], ["off", T("已停用", "Disabled")]]
  .map(([k, t]) => `<span><i class="lp ${k}"></i>${t}</span>`).join("")}</div>`;

// ---------- 明细 ----------
const dups = D.findings.filter(f => f.kind === "duplicate");
const longs = D.findings.filter(f => f.kind === "tooLong").sort((a, b) => b.chars - a.chars);
const rms = D.findings.filter(f => f.kind === "removable");
const locs = ps => toggle(T("位置", "Location"), ps.map(p => `<code>${esc(short(p))}</code>`).join("<br>"));
function dupRow(f, i){
  const why = f.sub === "same" ? T(`装了 ${f.count} 份一模一样的，都会被加载，白占额度。`, `${f.count} identical copies; all are loaded and waste budget.`)
    : f.sub === "name" ? T(`${f.count} 个同名但内容不同的版本，AI 可能调到旧的。`, `${f.count} different versions with the same name; the AI may pick an old one.`)
    : T(`两个描述的用词重合约 ${f.similarity}%，可能是同一件事的两个版本。`, `The descriptions overlap about ${f.similarity}%; possibly two versions of the same thing.`);
  return `<div class="row"><span class="i">${pad2(i + 1)}</span><span class="nm">${esc(f.sub === "same" ? f.names[0] : f.names.join(" / "))}</span><span class="why">${why}</span><span class="tag">${TOOL[f.tool]}</span>${locs(f.paths)}</div>`;
}
function longRow(f, i){
  return `<div class="row"><span class="i">${pad2(i + 1)}</span><span class="nm">${esc(f.names[0])}</span><span class="why">${f.cut
    ? `<span class="bad">${T(`描述 ${fmt(f.chars)} 字符，超过 1,536 上限，后半段会被截掉。`, `${fmt(f.chars)} characters, over the 1,536 cap; the rest is cut off.`)}</span>`
    : T(`描述 ${fmt(f.chars)} 字符，偏长，每次对话都要占清单额度。`, `${fmt(f.chars)} characters; long, and it takes listing space in every conversation.`)}</span><span class="tag">${TOOL[f.tool]}</span>${locs(f.paths)}</div>`;
}
function rmRow(f, i){
  return `<div class="row"><span class="i">${pad2(i + 1)}</span><span class="nm">${esc(f.names[0])}</span><span class="why">${f.sub === "broken"
    ? T("快捷方式指向的文件夹已经不存在了，留着没用。", "A shortcut whose target folder no longer exists.")
    : T("SKILL.md 里没写描述，AI 不知道什么时候该用它。", "No description in SKILL.md, so the AI never knows when to use it.")}</span><span class="tag">${TOOL[f.tool]}</span>${locs(f.paths)}</div>`;
}
const thead = `<div class="thead">${L("#")}${L(T("名称", "Name"))}${L(T("为什么", "Why"))}${L(T("工具", "Tool"))}<span></span></div>`;
const block = (title, list, render, empty) => `<h2>${title}<span class="cnt">${list.length}</span></h2>${list.length ? `<div class="tray">${thead}${list.map(render).join("")}</div>` : `<p class="empty">${empty}</p>`}`;

// ---------- 四张键帽 ----------
const keys = [
  {n: T("可以停用", "Can disable"), v: rms.length, u: T("个", ""), c: T("断链或没写描述", "Broken or no description"), d: C.red},
  {n: T("互相重复", "Duplicates"), v: S.duplicateGroups, u: T("组", "groups"), c: T("留一个就够", "Keep one of each"), d: C.amb},
  {n: T("描述太长", "Too long"), v: S.longCount + S.truncatedCount, u: T("个", ""), c: T("超 1,024 字符", "Over 1,024 chars"), d: "#A7A39B"},
  {n: T("建议保留", "Healthy"), v: D.healthy, u: T("个", ""), c: T("本身没问题", "No issues of their own"), d: C.grn},
];
const hot = keys.findIndex((k, i) => i < 3 && k.v > 0);

document.getElementById("app").innerHTML = `
<div class="top"><div><div class="brand">ai798 Lab · Skill ${T("健康度测试", "Health Check")}</div><h1>${T("体检报告", "Health report")}</h1>
<div class="sub">${T(`扫描于 ${D.generated} · 共 ${D.counts.total} 个，启用 ${D.counts.active} 个 · 本机运行，不上传`, `Scanned ${D.generated} · ${D.counts.total} skills, ${D.counts.active} active · ran locally, nothing uploaded`)}</div></div></div>

<div class="lcdtray"><div class="lcd">
  <section>${L(T("总分", "Score"))}<div style="margin-top:14px">${dmSVG(pad2(S.total), 12)}</div>
    <div class="grade${zh ? "" : " latin"}"><span class="led" style="${ledCss(LED(S.grade))}"></span>${GRADE[S.grade]}</div></section>
  <section>${L(T("现在怎么样", "Where you are"))}<p class="say">${say()}</p>
    <div class="ded">${[[T("额度", "Budget"), S.quotaDeduction, 55], [T("重复", "Duplicates"), S.duplicateDeduction, 25], [T("描述太长", "Too long"), S.longDeduction, 20]]
      .map(([n, v, m]) => `<span>${n}<b class="${v ? "" : "z"}">−${v}</b><i>/${m}</i></span>`).join("")}</div></section>
  <section>${L(T("AI 看得到的 Skill", "Skills the AI can see"))}
    ${inst.length ? inst.map(b => fieldHead(b) + lampsHTML(b)).join("") : `<p class="say" style="color:var(--lcdDim)">${T("还没有 Skill", "No skills yet")}</p>`}
    ${legend()}</section>
</div></div>

<div class="keys">${keys.map((k, i) => `<div class="key cap${i === hot ? " hot" : ""}"><span class="n">${k.n}</span><span class="led" style="${ledCss(k.d)}"></span>
  <div class="v">${pad2(k.v)}<small>${k.u}</small></div><div class="c">${k.c}</div></div>`).join("")}</div>
<div class="how">${toggle(T("分数怎么算", "How the score works"), `<p>${T(
  "满分 100，只扣分。额度最多扣 55：Claude Code 约 8,000 字符，Codex 约为模型上下文的 2%（按 token 估算），不超不扣，超出部分按比例扣，超出一倍扣满，两个工具都装了取平均。重复最多扣 25：每组扣 5。描述太长最多扣 20：超过 1,024 字符每条扣 2，超过 1,536 每条扣 4；新版 Codex 默认不给 AI 看描述，不扣这项（测试一律按新版算）。90 分以上清爽，70~89 有点挤，50~69 超载，50 以下爆仓。Claude Code 放不下时先挤掉调用最少的，测试不读调用记录，所以灯阵按名字排序，只作示意。额度是估算值，可能随官方版本调整。",
  "Starts at 100 and only deducts. Budget, up to 55: about 8,000 characters for Claude Code and about 2% of the model’s context for Codex (estimated in tokens); nothing if it fits, proportional beyond that, full 55 at double (averaged if both tools are installed). Duplicates, up to 25: 5 per group. Long descriptions, up to 20: 2 each over 1,024 characters, 4 each over 1,536; recent Codex versions don’t show descriptions to the AI by default, so they aren’t counted there (this test assumes a recent version). 90+ Clean, 70-89 Crowded, 50-69 Overloaded, below 50 Maxed out. Claude Code drops the least-used skills first; this test doesn't read usage, so the lamps are sorted by name for illustration. Budgets are estimates and may change.")}</p>`)}</div>

${block(T("互相重复", "Duplicates"), dups, dupRow, T("没发现重复。", "No duplicates found."))}
${block(T("描述太长", "Long descriptions"), longs, longRow, T("没有超过 1,024 字符的描述。", "No description is over 1,024 characters."))}
${block(T("可以停用", "Can disable"), rms, rmRow, T("没发现断掉的快捷方式或没写描述的 Skill。", "No broken shortcuts or skills without a description."))}

<div class="lcdtray lockwrap"><div class="lcd lock">
  <div>${dmSVG("??", 7, "#7a4a2a", C.off)}</div>
  <div class="txt"><b>${T("哪些装了从来没用过？", "Which ones have you never used?")}</b><p>${T(
    "为了隐私，这个测试不读你的对话记录，所以看不出调用次数，也看不出被挤掉的具体是哪几个。Skill Mini 在你电脑上本地统计，能告诉你，并一键停用、随时恢复。",
    "To protect your privacy this test doesn't read your chat history, so it can't see usage or which exact skills get dropped. Skill Mini counts usage locally, shows you, and disables them in one click (undo anytime).")}</p></div>
</div></div>

<h2>${T("下一步", "Next step")}</h2>
${D.isMac
  ? `<a class="cta" href="${D.download}" target="_blank" rel="noopener">${T("用 Skill Mini 一键处理（免费、开源）", "Fix it in one click with Skill Mini (free, open source)")}</a>
     <p class="note">${T("停用走 Claude Code 和 Codex 的官方开关，删除先进 30 天回收站，所有操作都能撤销。", "Uses the official on/off switches in Claude Code and Codex; deletions go to a 30-day trash; everything can be undone.")}</p>`
  : `<div class="cap guide"><b>${T("Skill Mini 目前只有 Mac 版，手动也能处理：", "Skill Mini is macOS-only for now. To fix things by hand:")}</b><ol>
     <li>${T('停用 Claude Code 的 Skill：在 <code>~/.claude/settings.json</code> 里加 <code>"skillOverrides": {"skill 名": "off"}</code>。', 'Disable a Claude Code skill: add <code>"skillOverrides": {"skill-name": "off"}</code> to <code>~/.claude/settings.json</code>.')}</li>
     <li>${T('停用 Codex 的 Skill：在 <code>~/.codex/config.toml</code> 里加一段 <code>[[skills.config]]</code>，写上 <code>path = "SKILL.md 的完整路径"</code> 和 <code>enabled = false</code>。', 'Disable a Codex skill: add a <code>[[skills.config]]</code> block to <code>~/.codex/config.toml</code> with <code>path = "/full/path/to/SKILL.md"</code> and <code>enabled = false</code>.')}</li>
     <li>${T("重复的只留一份：插件和内置的那份优先保留，其余的停用或挪走。", "Keep one copy of each duplicate, preferring the plugin or built-in one.")}</li>
     <li>${T("描述太长的：把 SKILL.md 开头的 description 压到 300 字以内，细节挪进正文。", "For long descriptions, trim the description in SKILL.md to a few sentences and move details into the body.")}</li>
     <li>${T("改之前先备份这两个配置文件。", "Back up both config files before editing.")}</li></ol>
     <p class="note">${T("想要 Windows 版？", "Want a Windows version?")} <a href="${D.download}" target="_blank" rel="noopener">${T("告诉我们", "Let us know")}</a></p></div>`}

<h2>${T("分享卡片", "Share card")}</h2>
<p class="note" style="margin-top:-4px">${T("卡片里只有分数和灯阵，不含任何 Skill 名字和路径。", "Cards show only your score and lamps, never skill names or paths.")}</p>
<div class="cards">
  <figure><canvas id="c34" width="1080" height="1440"></canvas><button class="btn" data-c="c34">${T("保存竖版（小红书 / 朋友圈）", "Save portrait (3:4)")}</button></figure>
  <figure><canvas id="c169" width="1200" height="675"></canvas><button class="btn" data-c="c169">${T("保存横版（X）", "Save landscape (16:9)")}</button></figure>
</div>

<div class="foot"><span>skill_health.py v${D.version} · ${T("本机生成，没有上传任何数据", "generated locally, nothing uploaded")}</span><span>ai798 Lab · ${esc(D.page.replace("https://", ""))}</span></div>`;

// ---------- 分享卡片 ----------
const UI = '-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Segoe UI",sans-serif';
const MONO = 'ui-monospace,SFMono-Regular,Menlo,Consolas,monospace';
function lampFace(ctx, k, x, y, s){
  const r = Math.max(1, s * .25);
  ctx.save();
  if (k === "ok" || k === "long"){ ctx.fillStyle = C.white; ctx.shadowColor = "rgba(233,229,221,.4)"; ctx.shadowBlur = s * .5; rr(ctx, x, y, s, s, r); ctx.fill();
    if (k === "long"){ ctx.shadowBlur = 0; ctx.strokeStyle = C.amb; ctx.lineWidth = Math.max(1.5, s * .22); rr(ctx, x + ctx.lineWidth / 2, y + ctx.lineWidth / 2, s - ctx.lineWidth, s - ctx.lineWidth, r); ctx.stroke(); } }
  else if (k === "dup"){ ctx.fillStyle = C.amb; ctx.shadowColor = "rgba(242,164,19,.6)"; ctx.shadowBlur = s * .6; rr(ctx, x, y, s, s, r); ctx.fill(); }
  else if (k === "out"){ ctx.fillStyle = "rgba(232,69,44,.4)"; rr(ctx, x, y, s, s, r); ctx.fill(); ctx.strokeStyle = "rgba(232,69,44,.9)"; ctx.lineWidth = 1.5; rr(ctx, x + .75, y + .75, s - 1.5, s - 1.5, r); ctx.stroke(); }
  else { ctx.strokeStyle = "#4A4844"; ctx.lineWidth = 1.5; rr(ctx, x + .75, y + .75, s - 1.5, s - 1.5, r); ctx.stroke(); }
  ctx.restore();
}
function fitLamps(counts, w, h, headH){
  for (const [s, g] of [[30, 8], [26, 7], [22, 6], [18, 5], [16, 5], [14, 4], [12, 4], [10, 3], [8, 3], [6, 2]]){
    const per = Math.max(1, Math.floor((w + g) / (s + g)));
    const need = counts.reduce((a, n) => a + headH + Math.ceil(n / per) * (s + g) - g, 0) + (counts.length - 1) * 22;
    if (need <= h) return {s, g, per};
  }
  return {s: 6, g: 2, per: Math.max(1, Math.floor((w + 2) / 8))};
}
function drawField(ctx, x, y, w, h, big){
  const headH = big ? 54 : 40;
  const m = fitLamps(inst.map(b => b.lamps.length + (b.cut >= 0 ? 1 : 0)), w, h, headH);
  for (const b of inst){
    ctx.font = `600 ${big ? 30 : 22}px ${UI}`; ctx.fillStyle = C.ink; ctx.textAlign = "left";
    ctx.fillText(TOOL[b.tool], x, y + (big ? 30 : 22));
    const st = b.used > b.budget ? T(`超额 ${pct(b) - 100}%${b.squeezed ? ` · ${b.squeezed} 个被挤掉` : ""}`, `${pct(b) - 100}% over${b.squeezed ? ` · ${b.squeezed} dropped` : ""}`) : T(`用了 ${pct(b)}%`, `${pct(b)}% used`);
    ctx.font = `700 ${big ? 26 : 19}px ${UI}`; ctx.fillStyle = b.used > b.budget ? C.red : C.dim; ctx.textAlign = "right";
    ctx.fillText(st, x + w, y + (big ? 30 : 22)); ctx.textAlign = "left";
    let cy = y + headH, cx = x, n = 0;
    const items = []; b.lamps.forEach((l, i) => { if (i === b.cut) items.push("cut"); items.push(l.k); });
    for (const k of items){
      if (n === m.per){ n = 0; cx = x; cy += m.s + m.g; }
      if (k === "cut"){ ctx.save(); ctx.fillStyle = "#fff"; ctx.shadowColor = "rgba(255,255,255,.9)"; ctx.shadowBlur = 8; ctx.fillRect(cx + m.s / 2 - 1.5, cy - 3, 3, m.s + 6); ctx.restore(); }
      else lampFace(ctx, k, cx, cy, m.s);
      cx += m.s + m.g; n++;
    }
    y = cy + m.s + 22;
  }
}
function legendCanvas(ctx, x, y, size){
  ctx.font = `500 ${size}px ${UI}`;
  for (const [k, t] of [["ok", T("看得全", "Visible")], ["out", T("被挤掉", "Dropped")], ["dup", T("重复", "Duplicate")], ["long", T("太长", "Too long")]]){
    lampFace(ctx, k, x, y - size * .8, size * .85); ctx.fillStyle = C.dim; ctx.fillText(t, x + size * 1.25, y); x += ctx.measureText(t).width + size * 2.6;
  }
}
function lcdPanel(ctx, x, y, w, h, r, k){
  k = k || 2; const t = 4 * k, ir = r - t;
  // 托盘：底下 1px 白色反光 + 深色槽 + 内阴影
  ctx.save(); ctx.fillStyle = "rgba(255,255,255,.55)"; rr(ctx, x, y + k, w, h, r); ctx.fill(); ctx.restore();
  ctx.save(); ctx.fillStyle = "#1D1D20"; rr(ctx, x, y, w, h, r); ctx.fill();
  rr(ctx, x, y, w, h, r); ctx.clip(); ctx.strokeStyle = "rgba(0,0,0,.55)"; ctx.lineWidth = 2 * k; ctx.shadowColor = "rgba(0,0,0,.55)"; ctx.shadowBlur = 2 * k; ctx.shadowOffsetY = 2 * k;
  rr(ctx, x - k, y - k, w + 2 * k, h + 2 * k, r + k); ctx.stroke(); ctx.restore();
  // 屏
  const sx = x + t, sy = y + t, sw = w - 2 * t, sh = h - 2 * t;
  ctx.save(); rr(ctx, sx, sy, sw, sh, ir); ctx.clip(); ctx.fillStyle = C.lcd; ctx.fillRect(sx, sy, sw, sh);
  ctx.fillStyle = "rgba(255,255,255,.022)"; for (let yy = sy; yy < sy + sh; yy += 3 * k) ctx.fillRect(sx, yy, sw, k);
  const g = ctx.createLinearGradient(sx, sy, sx + sw, sy + sh); g.addColorStop(0, "rgba(255,255,255,.065)"); g.addColorStop(.32, "rgba(255,255,255,0)"); ctx.fillStyle = g; ctx.fillRect(sx, sy, sw, sh);
  ctx.restore();
  ctx.save(); ctx.strokeStyle = "rgba(0,0,0,.6)"; ctx.lineWidth = k; rr(ctx, sx + k / 2, sy + k / 2, sw - k, sh - k, ir); ctx.stroke(); ctx.restore();
}
// App 的指示灯：实心点 + 同色 22% 圈 + 光晕
function ledDot(ctx, cx, cy, d, c){
  ctx.save(); ctx.strokeStyle = c + "38"; ctx.lineWidth = d * 2 / 7; ctx.beginPath(); ctx.arc(cx, cy, d / 2 + d / 7, 0, Math.PI * 2); ctx.stroke();
  ctx.fillStyle = c; ctx.shadowColor = c + "e6"; ctx.shadowBlur = d / 2; ctx.beginPath(); ctx.arc(cx, cy, d / 2, 0, Math.PI * 2); ctx.fill(); ctx.restore();
}
// 带字距的文字（不依赖 ctx.letterSpacing）
function spaced(ctx, text, x, y, sp){ for (const ch of text){ ctx.fillText(ch, x, y); x += ctx.measureText(ch).width + sp; } return x - sp; }
// 小标题：中文用界面字体 medium，英文数字用等宽字体加字距
function label(ctx, text, x, y, size){
  ctx.fillStyle = C.dim;
  if (isCJK(text)){ ctx.font = `500 ${size}px ${UI}`; spaced(ctx, text, x, y, size * .02); }
  else { ctx.font = `600 ${size * .91}px ${MONO}`; spaced(ctx, text.toUpperCase(), x, y, size * .14); }
}
function grade(ctx, x, y, size){
  // App：24px bold、字距 5、#FF8A3D、7px 光晕；这里按 size/24 等比放大
  const k = size / 24;
  ledDot(ctx, x + 3.5 * k, y - size * .36, 7 * k, LED(S.grade));
  ctx.save(); ctx.font = `700 ${size}px ${UI}`; ctx.fillStyle = C.org; ctx.shadowColor = "rgba(255,138,61,.75)"; ctx.shadowBlur = 7 * k;
  spaced(ctx, GRADE[S.grade], x + 15 * k, y, (zh ? 5 : 1.5) * k); ctx.restore();
}
function footer(ctx, x, y, w, size, light){
  ctx.fillStyle = light ? "#625E57" : C.dim; ctx.font = `500 ${size}px ${UI}`; ctx.textAlign = "left";
  ctx.fillText(T("全本地测试 · ai798 Lab Skill 健康度测试", "Tested locally · ai798 Lab Skill Health Check"), x, y);
  ctx.fillStyle = light ? "#1C1B19" : C.ink; ctx.font = `700 ${size}px ${MONO}`; ctx.textAlign = "right";
  ctx.fillText(D.page.replace("https://", ""), x + w, y); ctx.textAlign = "left";
}
function fitText(ctx, text, x, y, maxW, size, weight, family){
  let s = size; do { ctx.font = `${weight} ${s}px ${family}`; s -= 1; } while (ctx.measureText(text).width > maxW && s > 10);
  ctx.fillText(text, x, y);
}
function card34(){
  const cv = document.getElementById("c34"), ctx = cv.getContext("2d"), W = 1080, H = 1440, P = 64;
  ctx.fillStyle = C.chassis; ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = "#625E57"; ctx.font = `700 26px ${MONO}`; ctx.fillText("ai798 Lab · Skill " + T("健康度测试", "Health Check"), P, 92);
  const py = 124, ph = 930; lcdPanel(ctx, P - 16, py, W - 2 * P + 32, ph, 36);
  const ix = P + 34, iw = W - 2 * P - 36;
  label(ctx, T("我的 Skill 健康分", "My skill health score"), ix, py + 72, 26);
  const m = dmCanvas(ctx, pad2(S.total), ix, py + 110, 30);
  grade(ctx, ix + m.w + 50, py + 110 + m.h * .62, 72);
  ctx.fillStyle = C.text;
  const line = S.squeezed ? T(`AI 看不到其中约 ${S.squeezed} 个 Skill`, `The AI can't see about ${S.squeezed} of my skills`) : (S.duplicateGroups ? T(`${S.duplicateGroups} 组 Skill 互相重复`, `${S.duplicateGroups} duplicate groups`) : T("AI 能看全我的每一个 Skill", "The AI can see every one of my skills"));
  fitText(ctx, line, ix + m.w + 50, py + 110 + m.h * .62 + 64, iw - m.w - 50, 30, 500, UI);
  ctx.fillStyle = "#232325"; ctx.fillRect(ix, py + 420, iw, 2);
  label(ctx, T("AI 看得到的 Skill · 一格一个", "Skills the AI can see · one per lamp"), ix, py + 470, 24);
  drawField(ctx, ix, py + 500, iw, ph - 500 - 90, true);
  legendCanvas(ctx, ix, py + ph - 44, 24);
  // 三颗键帽
  const ky = py + ph + 34, kw = (W - 2 * P - 2 * 24) / 3, kh = 120;
  [[T("挤掉", "Dropped"), S.squeezed, C.red], [T("重复", "Duplicates"), S.duplicateGroups, C.amb], [T("太长", "Too long"), S.longCount + S.truncatedCount, "#A7A39B"]].forEach(([n, v, dc], i) => {
    const x = P + i * (kw + 24);
    ctx.save(); ctx.shadowColor = "rgba(0,0,0,.12)"; ctx.shadowBlur = 8; ctx.shadowOffsetY = 6; ctx.fillStyle = "#C3BFB6"; rr(ctx, x, ky + 3, kw, kh, 18); ctx.fill(); ctx.restore();
    ctx.save(); const g = ctx.createLinearGradient(0, ky, 0, ky + kh); g.addColorStop(0, "#FAF9F6"); g.addColorStop(1, "#ECEAE4"); ctx.fillStyle = g; rr(ctx, x, ky, kw, kh, 18); ctx.fill();
    const hl = ctx.createLinearGradient(0, ky, 0, ky + kh / 2); hl.addColorStop(0, "rgba(255,255,255,1)"); hl.addColorStop(1, "rgba(255,255,255,0)"); ctx.strokeStyle = hl; ctx.lineWidth = 2; rr(ctx, x + 1, ky + 1, kw - 2, kh - 2, 17); ctx.stroke(); ctx.restore();
    ctx.fillStyle = "#4B4843"; ctx.font = `600 26px ${UI}`; ctx.fillText(n, x + 24, ky + 44);
    ledDot(ctx, x + kw - 32, ky + 36, 14, dc);
    ctx.fillStyle = "#1C1B19"; ctx.font = `800 52px ${MONO}`; ctx.fillText(pad2(v), x + 22, ky + 100);
  });
  ctx.fillStyle = "#1C1B19"; ctx.font = `800 40px ${UI}`; ctx.fillText(T("你装的 Skill 健康吗？测一下", "How healthy are your skills?"), P, H - 100);
  footer(ctx, P, H - 44, W - 2 * P, 24, true);
}
function card169(){
  const cv = document.getElementById("c169"), ctx = cv.getContext("2d"), W = 1200, H = 675, P = 40;
  ctx.fillStyle = C.chassis; ctx.fillRect(0, 0, W, H);
  lcdPanel(ctx, P, P, W - 2 * P, H - 2 * P - 56, 26);
  const ix = P + 36;
  label(ctx, T("我的 Skill 健康分", "My skill health score"), ix, P + 50, 19);
  const m = dmCanvas(ctx, pad2(S.total), ix, P + 80, 21);
  grade(ctx, ix, P + 80 + m.h + 76, 50);
  ctx.fillStyle = C.text;
  const line = S.squeezed ? T(`AI 看不到其中约 ${S.squeezed} 个 Skill`, `The AI can't see ~${S.squeezed} of my skills`) : (S.duplicateGroups ? T(`${S.duplicateGroups} 组 Skill 互相重复`, `${S.duplicateGroups} duplicate groups`) : T("AI 能看全每一个 Skill", "The AI can see every skill"));
  fitText(ctx, line, ix, P + 80 + m.h + 122, 400, 21, 500, UI);
  const fx = P + 470; ctx.fillStyle = "#232325"; ctx.fillRect(fx - 30, P + 26, 2, H - 2 * P - 56 - 52);
  label(ctx, T("AI 看得到的 Skill", "Skills the AI can see"), fx, P + 50, 17);
  drawField(ctx, fx, P + 70, W - P - 36 - fx, H - 2 * P - 56 - 70 - 60, false);
  legendCanvas(ctx, fx, H - P - 56 - 28, 18);
  ctx.fillStyle = "#1C1B19"; ctx.font = `800 22px ${UI}`; ctx.fillText(T("你装的 Skill 健康吗？测一下", "How healthy are your skills?"), P + 4, H - 26);
  ctx.fillStyle = "#1C1B19"; ctx.font = `700 20px ${MONO}`; ctx.textAlign = "right"; ctx.fillText(D.page.replace("https://", ""), W - P - 4, H - 26); ctx.textAlign = "left";
  ctx.fillStyle = "#625E57"; ctx.font = `500 16px ${UI}`; ctx.textAlign = "right"; ctx.fillText(T("全本地测试 · ai798 Lab", "Tested locally · ai798 Lab"), W - P - 4, H - 52); ctx.textAlign = "left";
}
card34(); card169();
document.addEventListener("click", e => { const b = e.target.closest(".mini"); if (!b) return; const open = b.getAttribute("aria-expanded") !== "true"; b.setAttribute("aria-expanded", open); document.getElementById(b.getAttribute("aria-controls")).hidden = !open; });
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
    r = check(skills, codex_listing())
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
