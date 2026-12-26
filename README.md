# qiuzhen-skills · 求真实用 AI 技能合集（开箱即用 · 100% 纯本地可验）

一套面向**科研人、高校/中小学老师、效率工作者与一人公司**的标准化 `SKILL.md` 工具箱。每个 Skill 都自带清晰流程、硬性边界或可运行 Python 脚本，零玄学提示词。

## 📦 已上架 6 个高频开源技能

| 技能名 | 解决什么痛点 | 适用人群 |
|---|---|---|
| `collect-to-asset` | 看完好文章就吃灰？自动提炼摘要/金句/待追问问题并关联入库 | 知识工作者 / 自媒体 |
| `real-literature-search-openalex-free` | AI 写综述爱编假论文？免密钥免费跑 OpenAlex 真题录检索与 PRISMA 统计 | 硕博研究生 / 科研人员 |
| `doe-designer` | 实验排表靠拍脑袋？一键生成 Box-Behnken / CCD / 全因子随机化 `runs.csv` | 实验科学 / 工程研发 |
| `lesson-pack` | 备课耗时太长？输入学科/年级/课时长，严格按分钟生成教案+任务单+练习 | 中小学教师 |
| `meeting-to-actions` | 开完会没人动？自动拆解责任人/截止日，并专门抓出「无人认领的悬空坑」 | 团队管理者 / 一人公司 |
| `plain-talk` | 方案报告满篇黑话看不懂？强制先答三问并按行清除空话 | 产品 / 咨询 / 汇报 |

---

## ⚡ 方式一：给新手的「邪修一句话安装法」（不用背任何命令行）

如果你用的是 **WorkBuddy / Antigravity / Claude Code / Codex / Cursor** 等 AI 助手，直接把下面整段话复制发给它：

```text
我拿到了一个开源技能仓库：<填入你的GitHub仓库网址，例如 https://github.com/12040103/qiuzhen-skills>
请按顺序帮我装进本地：
1. 先读取仓库里的 README.md 和我要的那个 SKILL.md，用 3 句人话告诉我它能干嘛、需要什么前提、会不会覆盖我原有文件。
2. 确认没有冲突后，帮我下载并安装到我的本地技能目录（如 ~/.workbuddy/skills/ 或当前项目的 .agents/skills/）。
3. 只用仓库自带的公开 demo_materials/ 演示文件试跑一次，把结果和生成的文件路径发给我看；如果报错，直接告诉我怎么一步修好。
注意：我是新手，别让我背命令，不要乱删我电脑文件，不要上传我的私人资料。
```

## 🛠️ 方式二：开发者标准安装（兼容 `vercel-labs/skills` 规范）

```bash
# 克隆仓库并按需复制技能到当前项目的 .agents/skills/
git clone https://github.com/12040103/qiuzhen-skills.git
cp -r qiuzhen-skills/skills/* .agents/skills/

# 或使用 skills CLI（上线 GitHub 后即可使用）
npx skills add 12040103/qiuzhen-skills
```

## 🔄 后续更新与交流
- 更多实战拆解与视频演示：公众号「求真本分」
- 本仓库仅包含通用工具与公开演示样例，严格遵循 MIT 协议开源。
