"""Router-authored, bounded collaboration plans. No child inherits the lead's tools."""
import json
import re

from brain.workers.spec import WorkerSpec

SCHEMA = {
    "type": "array", "minItems": 2, "maxItems": 6,
    "description": "可并行的复合任务一次派发。每项分配 Worker、独立目标、数据授权和直接依赖。不要同时传 consultant。",
    "items": {"type": "object", "additionalProperties": False,
              "properties": {
                  "id": {"type": "string", "description": "简短英文标识"},
                  "worker_slug": {"type": "string"},
                  "goal": {"type": "string", "description": "子目标、所需数据与可核验标准"},
                  "depends_on": {"type": "array", "items": {"type": "string"}},
                  "access": {"type": "string", "enum": ["brief", "request"],
                             "description": "brief 仅子目标及直接前置结果；request 另附本轮任务原文"},
                  "reviewer": {"type": "string", "description": "可选，不同于执行者的交叉复核助手"},
                  "fallback": {"type": "string", "description": "可选，失败时替补，不得是复核者"},
                  "python_cases": {"type": "array", "description": "仅当本分支自身交付 solve(data) 时填写独立样本。expected 按子目标计算，分析或复核分支省略本字段。",
                                   "items": {"type": "object", "properties": {"input": {}, "expected": {}},
                                             "required": ["input", "expected"]}},
              }, "required": ["id", "worker_slug", "goal", "depends_on", "access"]},
}

GUIDE = (
    "无需用户指定并行。先判断哪些业务结果能独立核验，哪些依赖上游；同一份交付也可能含多个独立口径。"
    "当需求有多个可独立交付的部分时，主动用一次 task_dispatch 的 subtasks 拆分，"
    "至少两项互不依赖的工作指派给不同的可用 Worker（不同 worker_slug），后续任务仅列真正需要的 depends_on。"
    "按最小授权选择 access；每项会由不同角色复核，通过后才给下游使用，主责最终综合。"
    "子任务不得外部读写，只做推理或明确获准的隔离纯函数验收。默认各分支返回分析，最终代码由主责交付。只有分支目标明确写出纯函数输入和返回值时才带 python_cases，按分支自身口径独立推导期望，不能套用主任务期望。"
    "可指定不同于复核者的 fallback，为重规划预授权替补。简单任务不拆分。仅需一位顾问用 consultant，与 subtasks 互斥。"
)


def freeze(nodes, lead, store, delivery, redact):
    from brain.worker_stages.delivery_check import freeze_delivery

    if not isinstance(nodes, list) or not 2 <= len(nodes) <= 6:
        raise ValueError("协作需要 2 至 6 个子任务")
    if len(json.dumps(nodes, ensure_ascii=False, allow_nan=False)) > 18000:
        raise ValueError("协作计划过长")
    specs, graph = {}, {}

    def role(slug):
        if not isinstance(slug, str) or not slug.strip():
            raise ValueError("需要有效的 Worker")
        if slug not in specs:
            try:
                spec = (WorkerSpec(identity={"slug": "general", "name": "通用助手"})
                        if slug == "general" else store.get(slug))
            except (KeyError, ValueError, OSError):
                raise ValueError("协作助手不存在") from None
            if not spec.identity.enabled or spec.slug != slug or spec.verifier.require_source_urls:
                raise ValueError("子任务需启用且可独立推理的助手")
            specs[slug] = spec.to_yaml_dict()
        return slug

    for raw in nodes:
        if not isinstance(raw, dict) or set(raw) - SCHEMA["items"]["properties"].keys():
            raise ValueError("子任务包含未授权字段")
        key, goal, deps = raw.get("id"), raw.get("goal"), raw.get("depends_on")
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,31}", key) or key in graph:
            raise ValueError("子任务标识无效或重复")
        if not isinstance(goal, str) or not 0 < len(goal.strip()) <= 1200:
            raise ValueError("需要明确的子目标")
        if (not isinstance(deps, list) or not all(isinstance(d, str) for d in deps)
                or len(deps) != len(set(deps)) or raw.get("access") not in ("brief", "request")):
            raise ValueError("子任务依赖或数据授权无效")
        node = dict(raw, worker_slug=role(raw.get("worker_slug")), goal=redact(goal.strip()))
        if "python_cases" in node:
            if not isinstance(delivery, dict) or delivery.get("kind") != "python":
                raise ValueError("子任务缺少 Python 隔离回放授权")
            node["python_cases"] = freeze_delivery({"kind":"python", "cases":node["python_cases"]})["cases"]
        graph[key] = node

    roots = [n for n in graph.values() if not n["depends_on"]]
    if len({n["worker_slug"] for n in roots}) < 2:
        raise ValueError("至少两位不同助手可从无依赖分支开始")
    done = set()
    while len(done) < len(graph):
        ready = {k for k,n in graph.items() if set(n["depends_on"]) <= done} - done
        if not ready:
            raise ValueError("子任务存在循环或未知依赖")
        done.update(ready)
    for node in graph.values():
        author = node["worker_slug"]
        alternate = role(node["fallback"]) if node.get("fallback") else author
        if not node.get("reviewer"):
            node["reviewer"] = next((s for s in specs if s not in (author, alternate)), lead)
        if role(node["reviewer"]) in (author, alternate):
            raise ValueError("交叉复核不能由执行者或替补自评")
    return {"nodes": graph, "specs": specs}


def bind_roles(schema, cards):
    """Constrain generation to this turn's available roles without mutating the registry."""
    from copy import deepcopy

    if not cards:
        return schema
    result = list(schema)
    roles = [slug for slug, card in cards.items() if not card.get("needs_url")]
    for i, tool in enumerate(schema):
        if tool.get("function", {}).get("name") != "task_dispatch":
            continue
        result[i] = deepcopy(tool)
        props = result[i]["function"].get("parameters", {}).get("properties", {})
        if "worker_slug" in props:
            props["worker_slug"]["enum"] = list(cards)
        if len(roles) < 2:
            props.pop("subtasks", None)
        elif "subtasks" in props:
            fields = props["subtasks"]["items"]["properties"]
            for key in ("worker_slug", "reviewer", "fallback"):
                fields[key]["enum"] = roles
    return result


def planning_prompt(roles):
    return (
        "\n你同时是任务调度 Router。结合下列可用角色决定是否拆分，自主判断，不需要用户提出。"
        "逐项分析信息依赖。共享原始数据不构成依赖，同一份报告也不代表只能单人处理。各角色均可纯推理，不需要工具。"
        "两项以上有实质工作量且不必等待彼此的结果应分配不同角色。主责负责最终比较和汇总，不用再建汇总分支。简单、强依赖或用户要求独自完成时单人。"
        "在原计划 JSON 顶层增加 subtasks 数组。单人填 []；团队填 2–4 项，每项仅含 "
        "id（英文）、worker_slug（从下列角色选）、goal（子目标与核验要求）、depends_on（前置 id 数组，无依赖填 []）。"
        "至少两个无依赖项使用不同角色。可选填 fallback 作为不同于复核者的替补。分支自动得到本轮任务原文，只写分工，不复述隐私、历史资料或验收答案。"
        "分支只能分析推理，无外部操作权限，由系统安排独立复核，主责完成最终交付。角色数据如下\n"
        + json.dumps(roles, ensure_ascii=False)
    )


def adopt_plan(route, proposal, store, redact):
    """Only admit a planner suggestion within the original foreground roster."""
    roles = route.get("planning_roles")
    if not roles or "team" in route or route.get("consultant") or not proposal:
        return route
    if not isinstance(proposal, list) or not 2 <= len(proposal) <= 4:
        raise ValueError("无效的自动分工")
    nodes = []
    for item in proposal:
        if (not isinstance(item, dict) or set(item) - {"fallback"} != {"id", "goal", "worker_slug", "depends_on"}
                or not isinstance(item["worker_slug"], str) or item["worker_slug"] not in roles
                or ("fallback" in item and (not isinstance(item["fallback"], str) or item["fallback"] not in roles))):
            raise ValueError("自动分工超出原授权")
        nodes.append(dict(item, access="request"))
    team = freeze(nodes, route["lead"], store, None, redact)
    return dict(route, team=team, source="planner")
