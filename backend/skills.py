"""内置技能：把常见任务的可靠套路固化进系统提示词，减少模型试错与幻觉。"""
import json

import store

SKILLS = [
    {
        "name": "每日高星日报",
        "trigger": "日报 / 收录 / 今天有什么新项目",
        "steps": "1) 调 latest_report 读最新报告；2) 用 3-5 条要点总结趋势；"
                 "3) 用户要文件时用 write_file 保存到桌面或 Documents。",
    },
    {
        "name": "窗口与控件排障",
        "trigger": "看不到窗口 / 点不到按钮 / 应用没反应",
        "steps": "1) list_windows 找目标窗口；2) activate_window 并确认 foreground=true；"
                 "3) ui_snapshot 读控件；4) ui_click 按名称点击；5) 再 ui_snapshot 验证变化。",
    },
    {
        "name": "批量文件整理",
        "trigger": "整理 / 归类 / 重命名 / 清理文件",
        "steps": "1) list_dir 盘点；2) 先给出分类方案；3) 用 run_shell 建目录或 write_file 写文件；"
                 "4) 删除前必须列清单并二次确认。",
    },
    {
        "name": "网页与文档摘要",
        "trigger": "总结网页 / 文章 / 文档 / 链接",
        "steps": "1) 优先用 MCP 的抓取类工具；2) 否则 open_target 打开后 ui_snapshot 取正文；"
                 "3) 输出中文要点并标注来源。",
    },
    {
        "name": "数据图表（matplotlib）",
        "trigger": "画图表 / 数据可视化 / 统计图",
        "steps": "0) 用户要真实图片（人物/风景/动物/场景/艺术图）时必须改用 generate_image 工具，本技能只画数据图表；"
                 "1) 用 run_python 一次写完，开头 plt.switch_backend('Agg')；"
                 "2) imshow/pcolormesh 的数据必须直接传二维数组（如 np.random.rand(10,10)），禁止 for 循环逐行 imshow；"
                 "3) 一律用 plt.savefig(r'E:/ziwokongjian/xxx.png', dpi=150, bbox_inches='tight') 保存，禁止 plt.show()（子进程无界面会卡死）；"
                 "4) 有中文先设 plt.rcParams['font.sans-serif']=['Microsoft YaHei'] 和 plt.rcParams['axes.unicode_minus']=False；"
                 "5) print 保存后的绝对路径作为证据；报错必须按 stderr 改代码逻辑再重试，禁止原样重发。",
    },
    {
        "name": "定时收录设置",
        "trigger": "每天几点自动收录 / 改定时",
        "steps": "1) 说明在设置页修改 daily_time 与 auto_daily；2) 不要用 run_shell 改注册表或计划任务。",
    },
]


def dynamic():
    """自我学习得到的技能（每天分析高星项目后自动补充）。"""
    try:
        items = json.loads(store.get_setting("agent_skills") or "[]")
    except Exception:
        items = []
    return [i for i in items if isinstance(i, dict) and i.get("name")][:8]


def prompt_block():
    lines = ["可用技能（任务匹配时按步骤执行，不必逐字照搬）："]
    for s in SKILLS:
        lines.append(f"- {s['name']}（触发：{s['trigger']}）：{s['steps']}")
    learned = dynamic()
    if learned:
        lines.append("自我学习技能（从历史日报蒸馏，按需使用）：")
        for s in learned:
            lines.append(f"- {s['name']}（触发：{s.get('trigger') or '相关任务'}）：{s.get('steps')}")
    return "\n".join(lines)
