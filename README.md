# Skill 健康度测试 · Skill Health Check

ai798 Lab 出品。一分钟测一下你给 Claude Code 和 Codex 装的 skill 健不健康：清单额度够不够、有没有重复、描述是不是太长。全程在你电脑上跑，不上传任何数据。

[English](#english)

## 怎么测

最简单：把 [PROMPT.md](PROMPT.md) 里的那段话复制给 Claude Code 或 Codex，它会先替你读一遍脚本、确认安全，再运行。

自己跑也行（需要 Python 3.8 以上）：

```bash
python3 skill_health.py --lang zh
```

跑完终端里有总结，“下载”文件夹里多一份网页报告，里面有健康分、额度条、问题清单和可以存图的分享卡片。

## 它读什么、不做什么

只读：

- `~/.claude/skills`、`~/.codex/skills`、`~/.agents/skills` 里每个 skill 的 `SKILL.md`
- 两个工具的插件目录里的 `SKILL.md`
- `~/.claude/settings.json`、`~/.claude/plugins/installed_plugins.json`、`~/.codex/config.toml`，用来判断哪些 skill 和插件已经停用，以及 Codex 的清单额度
- `~/.codex/models_cache.json`，只取模型的上下文大小
- skill 文件夹里的 `agents/openai.yaml`，只看它是不是“点名才用”

不做：

- 没有任何联网代码
- 不读对话记录
- 不修改、不停用、不删除任何 skill 或配置

唯一写入的是那份报告。“下载”文件夹写不进去时，改存到系统临时目录。

## 分数怎么算

满分 100，只扣分：

| 项目 | 最多扣 | 规则 |
|---|---|---|
| 清单额度 | 55 | Claude Code 约 8,000 字符；Codex 约为模型上下文的 2%，按 token 估算。不超不扣，超出部分按比例扣，超出一倍扣满；两个工具都装了取平均 |
| 互相重复 | 25 | 一模一样装了几份、同名不同版本、描述高度相似，每组扣 5 |
| 描述太长 | 20 | 超过 1,024 字符每条扣 2，超过 1,536（Claude Code 会截断）每条扣 4。新版 Codex 默认只给 AI 看名字和位置，不扣这项（测试不读对话记录，看不出版本，一律按新版算） |

90 分以上清爽，70~89 有点挤，50~69 超载，50 以下爆仓。

口径和 [Skill Mini](https://ai798lab.com/tools/skillmini) 一致。额度数字是按官方文档估算的，可能随版本调整。

测试为了隐私不读对话记录，所以看不出哪些 skill 从来没用过、被挤掉的具体是哪几个。这些 Skill Mini 可以在本机统计出来，并一键停用、随时恢复（目前仅 Mac）。

## 许可证

MIT

---

## English

A one-minute check of the skills you've installed for Claude Code and Codex: listing budget, duplicates, and overly long descriptions. It runs on your computer and uploads nothing.

**Run it:** paste the English prompt from [PROMPT.md](PROMPT.md) into Claude Code or Codex, or run `python3 skill_health.py --lang en` yourself (Python 3.8+). You get a terminal summary and an HTML report in your Downloads folder with a score, budget bars, a list of issues, and shareable cards.

**Reads only** each skill's `SKILL.md` under `~/.claude/skills`, `~/.codex/skills`, `~/.agents/skills` and the plugin folders, plus `~/.claude/settings.json`, `~/.claude/plugins/installed_plugins.json` and `~/.codex/config.toml` to tell which skills are disabled. For the Codex budget it also reads the model's context size in `~/.codex/models_cache.json`, and checks each skill's `agents/openai.yaml` for whether it is listed at all. **No network code, no chat history, no changes** to any skill or config. The report is the only file it writes (falls back to the temp folder if Downloads isn't writable).

**Score:** starts at 100. Budget up to -55 (about 8,000 characters for Claude Code, about 2% of the model's context for Codex, estimated in tokens; proportional beyond that, full deduction at double), duplicates up to -25 (5 per group), long descriptions up to -20 (2 each over 1,024 chars, 4 each over 1,536; not counted for recent Codex versions, which show the AI only names and locations by default). 90+ Clean, 70-89 Crowded, 50-69 Overloaded, below 50 Maxed out. Same rules as [Skill Mini](https://ai798lab.com/tools/skillmini), which can also show usage counts locally and fix things in one click (macOS).

License: MIT
