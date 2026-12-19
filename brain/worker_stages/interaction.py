"""Bounded browser actions against an offline Worker document, never a live tab."""
import asyncio
import json
import re

from .delivery_check import require
from .evidence import PRIMARY_VIEW

FORMAT = (
    "一个 html 围栏，完整单文件交互 HTML。使用内联 CSS 和普通内联 script，禁止联网、跳转、外链、"
    "弹窗、存储和外部工具。适配手机/桌面明暗主题。interactions 是从同一初始页面依次执行的真实操作，"
    "target 和 expect 的键均为 HTML 元素 id（不带 #），select 按 option.value，press 为按键。"
    "expect 是操作后输出元素完整可见文字，null 表示隐藏或移除。注意异常提示、恢复、联动和连续操作。"
    "按业务逻辑实现，勿硬编码验收步骤。"
)


def validate_steps(steps, *, exploratory=False):
    def identifier(key):
        return isinstance(key, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", key)

    require(isinstance(steps, list) and 1 <= len(steps) <= 12, "需要 1–12 步交互")
    for index, step in enumerate(steps):
        require(isinstance(step, dict) and set(step) <= {"action", "target", "value", "expect"},
                "仅允许 action、target、value 和 expect")
        action, target = step.get("action"), step.get("target")
        require(action in ("click", "fill", "select", "press") and identifier(target), "操作或元素 id 无效")
        value = step.get("value")
        if action == "click":
            require("value" not in step, "点击无需参数")
        else:
            require(isinstance(value, str) and len(value) <= 160, "需要短文本 value")
            if action == "press":
                require(value in ("Enter", "Escape", "Space", "ArrowUp", "ArrowDown", "Tab",
                                  "Backspace", "Delete", "Home", "End", "ArrowLeft", "ArrowRight"), "不支持此按键")
        expected = step.get("expect")
        if expected is None and "expect" not in step and action in ("fill", "select") and index < len(steps) - 1:
            continue
        require(isinstance(expected, dict) and 1 <= len(expected) <= 8 and all(
            identifier(key) and (v is None or isinstance(v, str) and (v.strip() or exploratory and v == "") and len(v) <= 180)
            for key, v in expected.items()), "expect 需要输出 id 与完整可见文字或 null")


# Evaluate trusted probes in a separate JS world. Guest scripts cannot replace the
# verifier's DOM methods. Only element identifiers, never assertions, enter the page.
READ = r"""keys => Object.fromEntries(keys.map(key => {
 const nodes = document.querySelectorAll('#'+key);
 if(nodes.length > 1) return [key,{error:'重复 id'}];
 const e = nodes[0];
 if(!e || !e.getClientRects().length ||
    !e.checkVisibility({opacityProperty:true,visibilityProperty:true})) return [key,null];
 const r=e.getBoundingClientRect();
 if(r.width<1||r.height<1) return [key,null];
 if(typeof e.innerText!=="string") return [key,{error:'需要 HTML 文本元素'}];
 return [key,e.innerText.trim().replace(/\s+/g,' ').slice(0,240)];
}))"""


class Probe:
    def __init__(self, session, world):
        self.session, self.world = session, world

    @classmethod
    async def create(cls, page):
        session = await page.context.new_cdp_session(page)
        frame = (await session.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
        world = await session.send("Page.createIsolatedWorld", {"frameId": frame, "worldName": "audit"})
        return cls(session, world["executionContextId"])

    async def run(self, source, args):
        result = await self.session.send("Runtime.evaluate", {
            "contextId": self.world, "returnByValue": True, "awaitPromise": True,
            "expression": f"({source})({json.dumps(args)})",
        })
        if result.get("exceptionDetails") or "value" not in result["result"]:
            raise RuntimeError("不可读取页面状态")
        return result["result"]["value"]


async def _read_outputs(probe, expected, exploratory):
    observed = await probe.run(READ, list(expected))
    # A generated empty-text assertion means no visible message. An explicit
    # null remains stricter: the element itself must be absent or invisible.
    if exploratory:
        for key, value in expected.items():
            if value == "" and observed[key] is None:
                observed[key] = ""
    return observed


async def exercise(page, probe, steps, key, audit, checks, files, faults, *, exploratory=False):
    changed = False
    from playwright.async_api import Error

    for i, step in enumerate(steps, 1):
        target, action = step["target"], step["action"]
        label = f"{key} 第{i}步 {action} #{target}"
        if exploratory and "count" in step:
            label += f" ×{step['count']}"
        element = page.locator("#" + target)
        expected = {k: " ".join(v.split()) if v is not None else None
                    for k, v in step.get("expect", {}).items()}
        before = await _read_outputs(probe, expected, exploratory)
        try:
            if action == "click":
                count = step.get("count", 1) if exploratory else 1
                await element.click(timeout=1200, click_count=count)
            elif action == "select":
                await element.select_option(value=step["value"], timeout=1200)
            elif action == "fill":
                await element.fill(step["value"], timeout=1200)
            else:
                await element.press(step["value"], timeout=1200)
        except Error:
            raise ValueError(label + " 无法操作，请检查控件是否存在、可见、可用且唯一") from None

        deadline = asyncio.get_running_loop().time() + 1.2
        while True:
            await asyncio.sleep(.075)
            require(not faults, label + " " + (faults[0] if faults else ""))
            observed = await _read_outputs(probe, expected, exploratory)
            if observed == expected:
                await asyncio.sleep(.08)
                observed = await _read_outputs(probe, expected, exploratory)
                if observed == expected:
                    break
            if asyncio.get_running_loop().time() >= deadline:
                bad = next(k for k in expected if observed[k] != expected[k])
                actual = observed[bad]
                if isinstance(actual, dict):
                    raise ValueError(f"{label} #{bad} {actual['error']}")
                raise ValueError(f"{label} #{bad} 预期 {expected[bad]!r}，实际 {actual!r}（null 表示不可见）")
        if expected:
            transitioned = any(before[k] != observed[k] for k in expected)
            changed |= transitioned
            if not exploratory:
                require(transitioned, label + " 输出在操作前已满足，缺少状态变化证据")
        errors = await probe.run(audit, [[], True])
        require(not errors, label + " " + "，".join(errors))
        if key.endswith(PRIMARY_VIEW) or i == len(steps):
            from .delivery_html import _visible_pixels
            png = await page.screenshot(full_page=True, animations="disabled")
            require(await asyncio.to_thread(_visible_pixels, png), label + " 操作后画面空白")
            files[f"{key}-step-{i}.png"] = png
        if expected:
            final = await _read_outputs(probe, expected, exploratory)
            require(final == expected, label + " 操作结果未保持，可能被异步更新覆盖")
        require(not faults, label + " " + (faults[0] if faults else ""))
        checks.append(label)
    if exploratory and not changed:
        # No transition cannot prove the page broken, nor count as an exercised case.
        raise RuntimeError("探索场景缺少有效状态变化")
