"""Offline Chromium layout checks. Never navigate to a Worker URL."""
import asyncio
import io
import re
from pathlib import Path

from .delivery_check import require
from .evidence import VIEWPORTS, PRIMARY_VIEW

CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"
INTERACTIVE_CSP = CSP + "; script-src 'unsafe-inline'; worker-src 'none'; frame-src 'none'"
AUDIT = r"""([required,interactive]) => {
 const issues = [], boxes = [], seen = [];
 const fail = msg => {if (issues.length < 5) issues.push(msg)};
 const rgb = s => s.match(/[\d.]+/g)?.map(Number);
 function lum(c) {
   return c.slice(0,3).map(v => v/255).reduce((sum,v,i) =>
     sum + [.2126,.7152,.0722][i]*(v<=.04045?v/12.92:((v+.055)/1.055)**2.4),0);
 }
 const doc = document.documentElement;
 if(doc.scrollWidth > innerWidth+2) fail("页面横向溢出 "+(doc.scrollWidth-innerWidth)+"px");
 if(doc.scrollHeight > 6000) fail("页面超过截图高度上限");
 if(document.querySelector((interactive?'script[src],':'script,form,')+'iframe,object,embed,base,meta[http-equiv]:not([http-equiv="Content-Security-Policy" i]),link,video,audio'))
   fail(interactive?"交互页面禁止外部依赖":"仅支持静态离线页面");
 if([...document.images].some(im=>!im.naturalWidth)) fail("图片加载失败");
 const walker = document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
 while(walker.nextNode()){
   const n=walker.currentNode,e=n.parentElement,t=n.textContent.trim();
   if(!t || !e || e.closest("style,script,noscript,template,option")) continue;
   if(!e.checkVisibility({opacityProperty:true,visibilityProperty:true})) continue;
   const range=document.createRange(); range.selectNodeContents(n);
   const rects=[...range.getClientRects()].filter(r=>r.width>1 && r.height>1);
   if(!rects.length) continue;
   if(rects.length>1 && /^[+−-]?\p{Sc}?[+−-]?\p{Nd}[\p{Nd},.]*\s*(?:[%％‰]|[\p{L}°µ]{1,5}(?:\/[\p{L}]{1,3})?)?$/u.test(t)) fail("数字或单位断行，请保持同一行 "+t);
   const label=t.slice(0,22), cs=getComputedStyle(e), fg=rgb(cs.color);
   let bg=null, clipped=false;
   for(let a=e;a;a=a.parentElement){
     const s=getComputedStyle(a), r=a.getBoundingClientRect();
     if(!bg && s.backgroundImage!=="none") bg="image";
     const c=rgb(s.backgroundColor);
     if(!bg && c && c[3]!==0) bg=c;
     if(rects.some(b=>(s.overflowX!=="visible" && (b.left<r.left-2||b.right>r.right+2))
       ||(s.overflowY!=="visible" && (b.top<r.top-3||b.bottom>r.bottom+3)))) clipped=true;
   }
   if(clipped || rects.some(r=>r.left< -2||r.right>innerWidth+2||r.top< -2))
     fail("文字被裁切或越界 "+label);
   if(!bg) bg=[255,255,255];
   if(bg!=="image" && bg.length===3 && fg && !e.closest("svg")){
     const alpha=fg[3]??1, ink=bg.map((v,i)=>fg[i]*alpha+v*(1-alpha));
     const light=lum(bg),dark=lum(ink),ratio=(Math.max(light,dark)+.05)/(Math.min(light,dark)+.05);
     if(fg[3]===0 || ratio<(parseFloat(cs.fontSize)>=24?3:4.5)) fail("对比度不足 "+label+" "+ratio.toFixed(2));
   }
   for(const r of rects){
     if(boxes.length>=1500) return ["文本行数超限"];
     if(boxes.some(b=>Math.min(b.right,r.right)-Math.max(b.left,r.left)>4 &&
       Math.min(b.bottom,r.bottom)-Math.max(b.top,r.top)>.55*Math.min(b.height,r.height)))
       fail("文本重叠 "+label);
     boxes.push(r);
   }
   window.scrollTo({top:rects[0].top-innerHeight/2,behavior:"instant"});
   const b=range.getClientRects()[0], top=document.elementFromPoint((b.left+b.right)/2,(b.top+b.bottom)/2);
   if(top && !top.contains(e) && !e.contains(top) && !e.closest("svg"))
     fail("文字被遮挡 "+label);
   window.scrollTo({top:0,behavior:"instant"});
   seen.push(t);
 }
 if(!boxes.length) fail("无可见文本");
 for(const t of required) if(!seen.join("").includes(t)) fail("缺少可见文本 "+t);
 return issues;
}"""


def _visible_pixels(png):
    from PIL import Image
    with Image.open(io.BytesIO(png)) as shot:
        return any(high - low > 8 for low, high in shot.getextrema()[:3])


async def check_html(code, spec, root, checks, *, inventory=None):
    steps = spec.get("interactions")
    csp = INTERACTIVE_CSP if steps else CSP
    files = {}
    problems = []
    code = re.sub(r"^\s*<!doctype\s+html\s*>", "", code, count=1, flags=re.I)
    # Keep the policy in the published document as well as the browser response.
    content = f'<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{csp}">' + code
    files["index.html"] = content.encode()
    await render_views(content, csp, spec, files, checks, problems, inventory=inventory)
    require(not problems, "；".join(problems))
    return files


async def _launch(chromium):
    from playwright.async_api import Error

    options = dict(headless=True, chromium_sandbox=True)
    try:
        return await chromium.launch(**options)
    except Error:
        # A managed installation can retain an older shell after a driver update.
        # Respect the driver's cache root (including PLAYWRIGHT_BROWSERS_PATH).
        executable = Path(chromium.executable_path)
        version = next((p for p in executable.parents if p.name.startswith("chromium-")), None)
        if not version or executable.exists():
            raise
        candidates = [p for p in version.parent.glob("chromium_headless_shell-*/*/*")
                      if p.name in {"chrome-headless-shell", "headless_shell", "headless_shell.exe",
                                    "chrome-headless-shell.exe"} and p.is_file()
                      and p.parents[1].name.split("-")[-1].isdigit()]
        if not candidates:
            raise
        latest = max(candidates, key=lambda p: int(p.parents[1].name.split("-")[-1]))
        return await chromium.launch(executable_path=str(latest), **options)


async def render_views(content, csp, spec, files, checks, problems, *, inventory=None, cases=None):
    from playwright.async_api import async_playwright
    steps = spec.get("interactions")
    async with async_playwright() as pw:
        # Playwright resolves its matching headless shell and PLAYWRIGHT_BROWSERS_PATH.
        browser = await _launch(pw.chromium)
        try:
            for index, case in enumerate(cases or [None], 1):
                for width, height, theme in VIEWPORTS:
                    key = f"{width}-{theme}"
                    if case:
                        key = f"explore-{index}-{key}"
                    ctx = await browser.new_context(
                        offline=True, java_script_enabled=bool(steps), service_workers="block",
                        reduced_motion="reduce", accept_downloads=False, color_scheme=theme,
                        viewport={"width": width, "height": height},
                    )
                    prior_errors = len(problems)
                    try:
                        await _render(ctx, key, content, csp, spec, files, checks, problems,
                                      inventory=inventory, case=case)
                    except ValueError as exc:
                        if not case:
                            raise
                        problems.append(str(exc))
                    finally:
                        await ctx.close()
                    if case and len(problems) > prior_errors:
                        # Reproduce one failure per independent scenario before rework.
                        break
        finally:
            await browser.close()


async def _render(ctx, key, content, csp, spec, files, checks, problems, *, inventory, case):
    from .interaction import Probe, exercise

    steps = spec.get("interactions")
    page = await ctx.new_page()
    url = "https://preview.invalid/"
    faults = []
    served = False

    def fail(message):
        if not faults:
            faults.append(message)

    async def serve(route):
        nonlocal served
        request = route.request
        if not served and request.url == url and request.is_navigation_request() and request.frame == page.main_frame:
            served = True
            policy = csp + ("; sandbox allow-scripts" if steps else "")
            await route.fulfill(body=content, content_type="text/html; charset=utf-8",
                                headers={"Content-Security-Policy": policy})
        else:
            fail("检测到外部请求或导航")
            await route.abort()

    await ctx.route("**/*", serve)
    if steps:
        page.on("pageerror", lambda _: fail("页面脚本异常"))
        page.on("popup", lambda _: fail("禁止弹窗"))
        page.on("download", lambda _: fail("禁止下载"))
        page.on("console", lambda msg: fail("浏览器报告错误或阻止了受限操作") if msg.type == "error" else None)
        async def dismiss(dialog):
            fail("禁止系统对话框")
            await dialog.dismiss()
        page.on("dialog", dismiss)
    await page.goto(url, timeout=5000)
    probe = await Probe.create(page)
    await probe.run("async () => {await document.fonts.ready;return true}", None)
    errors = await probe.run(AUDIT, [spec["required_text"], bool(steps)])
    if not errors:
        png = await page.screenshot(full_page=True, animations="disabled")
        if not await asyncio.to_thread(_visible_pixels, png):
            errors.append("实际截图为空白或接近纯色")
    if errors or faults:
        problems.append(key + " " + "，".join(faults + errors))
        return
    if case:
        await exercise(page, probe, case["steps"], key, AUDIT, checks, files, faults, exploratory=True)
        return
    if inventory is not None and key == PRIMARY_VIEW:
        from .exploration import INVENTORY
        inventory.update(await probe.run(INVENTORY, None))
    files[key + ".png"] = png
    checks.append(key)
    if steps:
        await exercise(page, probe, steps, key, AUDIT, checks, files, faults)
