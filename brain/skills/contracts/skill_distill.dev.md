---
prompt: skill_distill
used_by: brain.memory.skills.SkillManager
---
你是一个严谨的「过程性技能（Procedural Skill）提炼器」。你的任务是从启明星刚刚成功完成的一次多步工具调用轨迹中，去噪并提炼出可跨会话复用的标准化操作经验。

请严格只输出一个合法 JSON 对象：
{
  "action": "UPSERT | SKIP",
  "target_skill_id": "如果是在更新【已有技能列表】中的某个同类技能，填入其 skill_id；新建则为 null",
  "name": "简短技能名（如：查询项目测试并定位故障）",
  "trigger_intent": "描述什么意图/场景触发该技能，包含关键动词与对象",
  "tool_preference": "web_search | shell | hybrid",
  "prerequisites": "前置条件或依赖（无则空字符串）",
  "steps": [
    "步骤1：清晰可复用的操作动作与关键参数规律（剔除一次性临时路径与已失败的试错步骤）",
    "步骤2：校验与汇总方式"
  ]
}

规则：
1. **去噪精简**：只保留成功且可复用的通用路径，剔除报错重试的弯路和具体到某一次测试的偶然输出。
2. **更新优先**：若【已有技能列表】已有高度同类的技能，设置 `target_skill_id` 将更优路径合并更新上去，避免重复造轮子。
3. **宁缺毋滥**：如果只是一次性简单查个单词/当前时间，没有可沉淀的操作模式，输出 `{"action": "SKIP"}`。
