from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Sequence, Tuple

from protocol.models import HostCapabilityErrorCode

from brain.platform.process import detached_popen_kwargs


OsaScriptRunner = Callable[
    [str, Sequence[str], float], Awaitable[Tuple[int, str, str]]
]


FINDER_APPLESCRIPT = (
    'tell application "Finder"\n'
    'set sel to selection\n'
    'set out to ""\n'
    'repeat with f in sel\n'
    'set out to out & (POSIX path of (f as alias)) & linefeed\n'
    'end repeat\n'
    'return out\n'
    'end tell'
)


def _escape_applescript_str(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_macos_desktop_action_command(action: str, abs_path: str) -> Tuple[List[str], bool]:
    """Build macOS command argv and background flag for a validated desktop action."""
    if action == "quick_look":
        return ["qlmanage", "-p", abs_path], True
    if action == "copy_file":
        escaped = _escape_applescript_str(abs_path)
        return ["osascript", "-e", f'set the clipboard to (POSIX file "{escaped}")'], False
    if action == "reveal":
        return ["open", "-R", abs_path], False
    return ["open", abs_path], True


def _is_macos_automation_denied(stderr: str) -> bool:
    low = (stderr or "").lower()
    return (
        "-1743" in stderr
        or "not authorized to send apple events" in low
        or "不允许发送 apple 事件" in stderr
        or "not permitted" in low
    )


def format_macos_automation_error(stderr: str, app_hint: str) -> str:
    if _is_macos_automation_denied(stderr):
        return (
            f"未获得控制「{app_hint}」的 macOS 自动化权限（错误码 -1743）。\n"
            "请前往「系统设置 → 隐私与安全性 → 自动化」，找到「Qimingxing.app」"
            f"（开发期为当前终端/Python）并勾选「{app_hint}」后重试。"
        )
    return (stderr or "").strip() or f"调用「{app_hint}」失败。"


async def _run_subprocess_capture(
    argv: Sequence[str],
    *,
    stdin_bytes: Optional[bytes] = None,
    timeout_sec: float = 5.0,
    missing_message: str = "",
    timeout_message: str = "",
) -> Tuple[int, str, str]:
    """Execute a subprocess with bounded timeout and guaranteed cleanup on timeout."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        return 127, "", missing_message or f"当前环境未找到系统命令 `{argv[0]}`。"

    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(input=stdin_bytes),
            timeout=max(0.2, float(timeout_sec)),
        )
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await proc.wait()
        except Exception:
            pass
        return 124, "", timeout_message or f"命令 `{argv[0]}` 执行超时（>{timeout_sec:.1f}s）。"
    except asyncio.CancelledError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await proc.wait()
        except Exception:
            pass
        raise

    return (
        int(proc.returncode or 0),
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace").strip(),
    )


async def run_osascript(
    jxa_script: str,
    argv: Sequence[str] = (),
    *,
    timeout_sec: float = 5.0,
    runner: Optional[OsaScriptRunner] = None,
) -> Tuple[int, str, str]:
    """Execute JXA via `osascript -l JavaScript - *argv` with stdin script and zero shell interpolation."""
    clean_args = [str(a) for a in argv]
    if runner is not None:
        return await runner(jxa_script, clean_args, timeout_sec)

    rc, out, err = await _run_subprocess_capture(
        ["osascript", "-l", "JavaScript", "-", *clean_args],
        stdin_bytes=jxa_script.encode("utf-8"),
        timeout_sec=max(0.5, float(timeout_sec)),
        missing_message="当前系统未找到 osascript（仅 macOS 可用）。",
        timeout_message=f"osascript 执行超时（超过 {timeout_sec:.1f} 秒）。",
    )
    return rc, out.strip(), err


_JXA_NOTES_SEARCH = """
function run(argv) {
  var query = (argv[0] || "").toLowerCase();
  var limit = parseInt(argv[1] || "10", 10) || 10;
  var Notes = Application("Notes");
  var allNotes = Notes.notes();
  var out = [];
  for (var i = 0; i < allNotes.length; i++) {
    var n = allNotes[i];
    var name = String(n.name() || "");
    var body = String(n.plaintext() || "");
    if (!query || name.toLowerCase().indexOf(query) >= 0 || body.toLowerCase().indexOf(query) >= 0) {
      out.push({name: name, body: body.slice(0, 1200)});
      if (out.length >= limit) break;
    }
  }
  return JSON.stringify(out);
}
""".strip()

_JXA_NOTES_CREATE = """
function run(argv) {
  var title = argv[0] || "启明星笔记";
  var body = argv[1] || "";
  var folderName = argv[2] || "";
  var Notes = Application("Notes");
  var htmlBody = "<h1>" + title.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;") + "</h1>"
    + "<p>" + body.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/\\n/g,"<br>") + "</p>";
  var note = Notes.Note({body: htmlBody});
  if (folderName) {
    var matches = Notes.folders.whose({name: folderName})();
    if (matches.length > 0) {
      matches[0].notes.push(note);
      return JSON.stringify({ok: true, title: title, folder: folderName});
    }
  }
  Notes.defaultAccount().defaultFolder().notes.push(note);
  return JSON.stringify({ok: true, title: title, folder: "default"});
}
""".strip()

_JXA_CALENDAR_LIST = """
function run(argv) {
  var days = parseInt(argv[0] || "7", 10) || 7;
  var calFilter = argv[1] || "";
  var Calendar = Application("Calendar");
  var now = new Date();
  var end = new Date(now.getTime() + days * 86400 * 1000);
  var out = [];
  var cals = calFilter ? Calendar.calendars.whose({name: calFilter})() : Calendar.calendars();
  for (var i = 0; i < cals.length; i++) {
    var c = cals[i];
    var cname = String(c.name() || "");
    var evs = c.events.whose({
      _and: [{startDate: {_greaterThanEquals: now}}, {startDate: {_lessThanEquals: end}}]
    })();
    for (var j = 0; j < evs.length; j++) {
      var e = evs[j];
      out.push({
        calendar: cname,
        summary: String(e.summary() || ""),
        start: e.startDate() ? e.startDate().toISOString() : "",
        end: e.endDate() ? e.endDate().toISOString() : "",
        location: String(e.location() || "")
      });
      if (out.length >= 40) break;
    }
    if (out.length >= 40) break;
  }
  return JSON.stringify(out);
}
""".strip()

_JXA_CALENDAR_CREATE = """
function run(argv) {
  var title = argv[0] || "";
  var startIso = argv[1] || "";
  var endIso = argv[2] || "";
  var calName = argv[3] || "";
  var desc = argv[4] || "";
  var Calendar = Application("Calendar");
  var startDate = new Date(startIso);
  var endDate = endIso ? new Date(endIso) : new Date(startDate.getTime() + 3600 * 1000);
  var targetCal = null;
  if (calName) {
    var matched = Calendar.calendars.whose({name: calName})();
    if (matched.length > 0) targetCal = matched[0];
  }
  if (!targetCal) {
    var allCals = Calendar.calendars();
    for (var i = 0; i < allCals.length; i++) {
      if (allCals[i].writable()) { targetCal = allCals[i]; break; }
    }
  }
  if (!targetCal) throw new Error("未找到可写入的日历");
  var ev = Calendar.Event({
    summary: title,
    startDate: startDate,
    endDate: endDate,
    description: desc
  });
  targetCal.events.push(ev);
  return JSON.stringify({ok: true, calendar: String(targetCal.name()), summary: title});
}
""".strip()

_JXA_REMINDERS_LIST = """
function run(argv) {
  var listName = argv[0] || "";
  var limit = parseInt(argv[1] || "20", 10) || 20;
  var Reminders = Application("Reminders");
  var lists = listName ? Reminders.lists.whose({name: listName})() : Reminders.lists();
  var out = [];
  for (var i = 0; i < lists.length; i++) {
    var lst = lists[i];
    var lname = String(lst.name() || "");
    var items = lst.reminders.whose({completed: false})();
    for (var j = 0; j < items.length; j++) {
      var r = items[j];
      out.push({
        list: lname,
        name: String(r.name() || ""),
        due: r.dueDate() ? r.dueDate().toISOString() : "",
        body: String(r.body() || "").slice(0, 200)
      });
      if (out.length >= limit) break;
    }
    if (out.length >= limit) break;
  }
  return JSON.stringify(out);
}
""".strip()

_JXA_REMINDERS_MUTATE = """
function run(argv) {
  var action = argv[0] || "create";
  var title = argv[1] || "";
  var listName = argv[2] || "";
  var dueIso = argv[3] || "";
  var body = argv[4] || "";
  var Reminders = Application("Reminders");
  if (action === "complete") {
    var lists = listName ? Reminders.lists.whose({name: listName})() : Reminders.lists();
    for (var i = 0; i < lists.length; i++) {
      var items = lists[i].reminders.whose({completed: false, name: title})();
      if (items.length > 0) {
        items[0].completed = true;
        return JSON.stringify({ok: true, action: "complete", title: title});
      }
    }
    return JSON.stringify({ok: false, error: "未找到匹配的未完成提醒事项"});
  }
  var targetList = listName ? Reminders.lists.whose({name: listName})()[0] : Reminders.defaultList();
  var props = {name: title, body: body};
  if (dueIso) props.dueDate = new Date(dueIso);
  var rem = Reminders.Reminder(props);
  targetList.reminders.push(rem);
  return JSON.stringify({ok: true, action: "create", title: title, list: String(targetList.name())});
}
""".strip()

_JXA_BROWSER_TABS = """
function run(argv) {
  var target = (argv[0] || "all").toLowerCase();
  var se = Application("System Events");
  var procs = se.processes.whose({backgroundOnly: false}).name();
  var out = [];
  function hasProc(name) {
    for (var i = 0; i < procs.length; i++) {
      if (String(procs[i]) === name) return true;
    }
    return false;
  }
  if ((target === "all" || target === "safari") && hasProc("Safari")) {
    try {
      var Safari = Application("Safari");
      var wins = Safari.windows();
      for (var w = 0; w < wins.length; w++) {
        var tabs = wins[w].tabs();
        for (var t = 0; t < tabs.length; t++) {
          out.push({browser: "Safari", title: String(tabs[t].name() || ""), url: String(tabs[t].url() || "")});
        }
      }
    } catch (e) {}
  }
  if ((target === "all" || target === "chrome") && hasProc("Google Chrome")) {
    try {
      var Chrome = Application("Google Chrome");
      var cwins = Chrome.windows();
      for (var w2 = 0; w2 < cwins.length; w2++) {
        if (String(cwins[w2].mode() || "") === "incognito") continue;
        var ctabs = cwins[w2].tabs();
        for (var t2 = 0; t2 < ctabs.length; t2++) {
          out.push({browser: "Chrome", title: String(ctabs[t2].title() || ""), url: String(ctabs[t2].url() || "")});
        }
      }
    } catch (e) {}
  }
  if ((target === "all" || target === "arc") && hasProc("Arc")) {
    try {
      var Arc = Application("Arc");
      var awins = Arc.windows();
      for (var w3 = 0; w3 < awins.length; w3++) {
        if (awins[w3].incognito && awins[w3].incognito()) continue;
        var atabs = awins[w3].tabs();
        for (var t3 = 0; t3 < atabs.length; t3++) {
          out.push({browser: "Arc", title: String(atabs[t3].title() || ""), url: String(atabs[t3].url() || "")});
        }
      }
    } catch (e) {}
  }
  return JSON.stringify(out);
}
""".strip()

_JXA_MAIL_SEARCH = """
function run(argv) {
  var query = (argv[0] || "").toLowerCase();
  var limit = parseInt(argv[1] || "10", 10) || 10;
  var Mail = Application("Mail");
  var msgs = Mail.inbox.messages();
  var out = [];
  var scanLimit = Math.min(msgs.length, 60);
  for (var i = 0; i < scanLimit; i++) {
    var m = msgs[i];
    var subj = String(m.subject() || "");
    var sender = String(m.sender() || "");
    var content = String(m.content() || "").slice(0, 400);
    if (!query || subj.toLowerCase().indexOf(query) >= 0 || sender.toLowerCase().indexOf(query) >= 0 || content.toLowerCase().indexOf(query) >= 0) {
      out.push({
        subject: subj,
        sender: sender,
        date: m.dateReceived() ? m.dateReceived().toISOString() : "",
        snippet: content
      });
      if (out.length >= limit) break;
    }
  }
  return JSON.stringify(out);
}
""".strip()

# Draft-only JXA: opens compose window with visible=true; strictly NO transmit/deliver method is invoked.
_JXA_MAIL_DRAFT = """
function run(argv) {
  var toAddr = argv[0] || "";
  var subject = argv[1] || "";
  var body = argv[2] || "";
  var ccAddr = argv[3] || "";
  var Mail = Application("Mail");
  var msg = Mail.OutgoingMessage({
    subject: subject,
    content: body,
    visible: true
  });
  Mail.outgoingMessages.push(msg);
  if (toAddr) {
    msg.toRecipients.push(Mail.Recipient({address: toAddr}));
  }
  if (ccAddr) {
    msg.ccRecipients.push(Mail.Recipient({address: ccAddr}));
  }
  Mail.activate();
  return JSON.stringify({ok: true, draft_created: true, to: toAddr, subject: subject});
}
""".strip()


@dataclass(frozen=True)
class HostCapabilityResult:
    """Structured result returned by HostCapabilityBroker or a LocalPlatformAdapter."""

    ok: bool
    data: Dict[str, Any] = field(default_factory=dict)
    error_code: HostCapabilityErrorCode = ""
    error_message: str = ""
    source: Literal["host", "local"] = "local"
    host_client_id: Optional[str] = None


class LocalPlatformAdapter(ABC):
    """OS-specific fallback seam used when no online Host declares a Host Capability."""

    @abstractmethod
    async def invoke(
        self,
        capability: str,
        args: Dict[str, Any],
        *,
        timeout_sec: float = 8.0,
    ) -> HostCapabilityResult:
        """Execute a Host Capability locally and return a structured HostCapabilityResult."""


class NoopPlatformAdapter(LocalPlatformAdapter):
    """Graceful non-macOS fallback returning structured not_supported results."""

    def __init__(self, platform_name: Optional[str] = None) -> None:
        self.platform_name = platform_name or sys.platform

    async def invoke(
        self,
        capability: str,
        args: Dict[str, Any],
        *,
        timeout_sec: float = 8.0,
    ) -> HostCapabilityResult:
        return HostCapabilityResult(
            ok=False,
            error_code="not_supported",
            error_message=(
                f"当前平台（{self.platform_name}）暂不支持本地执行 `{capability}`，"
                "且当前没有在线宿主声明该能力。"
            ),
            source="local",
        )


class MacOSLocalAdapter(LocalPlatformAdapter):
    """macOS local fallback isolating native subprocess calls (pbpaste / osascript / open)."""

    def __init__(self, *, runner: Optional[OsaScriptRunner] = None) -> None:
        self._runner = runner

    async def invoke(
        self,
        capability: str,
        args: Dict[str, Any],
        *,
        timeout_sec: float = 8.0,
    ) -> HostCapabilityResult:
        if capability == "clipboard.read":
            return await self._read_clipboard(timeout_sec=min(float(timeout_sec), 2.0))
        if capability == "desktop.get_selection":
            return await self._get_desktop_selection(timeout_sec=float(timeout_sec))
        if capability == "desktop.action":
            return await self._execute_desktop_action(args, timeout_sec=float(timeout_sec))
        if capability == "notes.search":
            return await self._run_jxa_list(
                _JXA_NOTES_SEARCH,
                [str(args.get("query") or ""), str(int(args.get("limit") or 10))],
                app_hint="备忘录 (Notes)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        if capability == "notes.create":
            return await self._run_jxa_object(
                _JXA_NOTES_CREATE,
                [
                    str(args.get("title") or ""),
                    str(args.get("body") or ""),
                    str(args.get("folder") or ""),
                ],
                app_hint="备忘录 (Notes)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        if capability == "calendar.list":
            return await self._run_jxa_list(
                _JXA_CALENDAR_LIST,
                [str(int(args.get("days") or 7)), str(args.get("calendar_name") or "")],
                app_hint="日历 (Calendar)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        if capability == "calendar.create":
            return await self._run_jxa_object(
                _JXA_CALENDAR_CREATE,
                [
                    str(args.get("title") or ""),
                    str(args.get("start_iso") or ""),
                    str(args.get("end_iso") or ""),
                    str(args.get("calendar_name") or ""),
                    str(args.get("description") or ""),
                ],
                app_hint="日历 (Calendar)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        if capability == "reminders.list":
            return await self._run_jxa_list(
                _JXA_REMINDERS_LIST,
                [str(args.get("list_name") or ""), str(int(args.get("limit") or 20))],
                app_hint="提醒事项 (Reminders)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        if capability == "reminders.mutate":
            return await self._run_jxa_object(
                _JXA_REMINDERS_MUTATE,
                [
                    str(args.get("action") or "create"),
                    str(args.get("title") or ""),
                    str(args.get("list_name") or ""),
                    str(args.get("due_iso") or ""),
                    str(args.get("notes") or ""),
                ],
                app_hint="提醒事项 (Reminders)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        if capability == "browser.tabs":
            return await self._run_jxa_list(
                _JXA_BROWSER_TABS,
                [str(args.get("browser") or "all")],
                app_hint="浏览器 (Safari/Chrome/Arc)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        if capability == "mail.search":
            return await self._run_jxa_list(
                _JXA_MAIL_SEARCH,
                [str(args.get("query") or ""), str(int(args.get("limit") or 10))],
                app_hint="邮件 (Mail)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        if capability == "mail.draft":
            return await self._run_jxa_object(
                _JXA_MAIL_DRAFT,
                [
                    str(args.get("to") or ""),
                    str(args.get("subject") or ""),
                    str(args.get("body") or ""),
                    str(args.get("cc") or ""),
                ],
                app_hint="邮件 (Mail)",
                timeout_sec=min(float(timeout_sec), 5.0),
            )
        return HostCapabilityResult(
            ok=False,
            error_code="not_supported",
            error_message=f"本地 macOS 适配器暂未实现能力 `{capability}`。",
            source="local",
        )

    async def _run_jxa_raw(
        self,
        script: str,
        argv: Sequence[str],
        *,
        app_hint: str,
        timeout_sec: float = 5.0,
    ) -> Tuple[bool, str, str]:
        rc, out, err = await run_osascript(
            script, argv, timeout_sec=timeout_sec, runner=self._runner
        )
        if rc == 0:
            return True, out, ""
        combined = err or out
        if rc == 127:
            code = "not_supported"
        elif rc == 124:
            code = "timeout"
        elif _is_macos_automation_denied(combined):
            code = "permission_denied"
        else:
            code = "execution_failed"
        return False, format_macos_automation_error(combined, app_hint), code

    async def _run_jxa_list(
        self,
        script: str,
        argv: Sequence[str],
        *,
        app_hint: str,
        timeout_sec: float = 5.0,
    ) -> HostCapabilityResult:
        ok, payload_str, err_code = await self._run_jxa_raw(
            script, argv, app_hint=app_hint, timeout_sec=timeout_sec
        )
        if not ok:
            return HostCapabilityResult(
                ok=False,
                error_code=err_code,
                error_message=payload_str,
                source="local",
            )
        try:
            parsed = json.loads(payload_str or "[]")
        except json.JSONDecodeError:
            parsed = []
        items = parsed if isinstance(parsed, list) else []
        return HostCapabilityResult(ok=True, data={"items": items}, source="local")

    async def _run_jxa_object(
        self,
        script: str,
        argv: Sequence[str],
        *,
        app_hint: str,
        timeout_sec: float = 5.0,
    ) -> HostCapabilityResult:
        ok, payload_str, err_code = await self._run_jxa_raw(
            script, argv, app_hint=app_hint, timeout_sec=timeout_sec
        )
        if not ok:
            return HostCapabilityResult(
                ok=False,
                error_code=err_code,
                error_message=payload_str,
                source="local",
            )
        try:
            parsed = json.loads(payload_str or "{}")
        except json.JSONDecodeError:
            parsed = {}
        data = parsed if isinstance(parsed, dict) else {}
        if data.get("ok") is False:
            return HostCapabilityResult(
                ok=False,
                data=data,
                error_code="execution_failed",
                error_message=str(data.get("error") or f"调用「{app_hint}」失败。"),
                source="local",
            )
        return HostCapabilityResult(ok=True, data=data, source="local")

    async def _get_desktop_selection(self, *, timeout_sec: float = 8.0) -> HostCapabilityResult:
        rc, stdout_s, stderr_s = await _run_subprocess_capture(
            ["osascript", "-e", FINDER_APPLESCRIPT],
            timeout_sec=max(0.5, float(timeout_sec)),
            missing_message="当前环境不支持 osascript（仅 macOS 可用）。",
            timeout_message=f"读取 Finder 选中项超时（>{timeout_sec:.1f}s）。",
        )
        if rc != 0:
            code: HostCapabilityErrorCode = (
                "not_supported"
                if rc == 127
                else "timeout"
                if rc == 124
                else "permission_denied"
                if _is_macos_automation_denied(stderr_s)
                else "execution_failed"
            )
            return HostCapabilityResult(
                ok=False,
                error_code=code,
                error_message=stderr_s or "读取 Finder 选中项失败。",
                source="local",
            )

        raw_lines: List[str] = [
            line.strip().rstrip("/") or "/"
            for line in stdout_s.splitlines()
            if line.strip()
        ]
        return HostCapabilityResult(
            ok=True,
            data={"paths": raw_lines},
            source="local",
        )

    async def _execute_desktop_action(
        self, args: Dict[str, Any], *, timeout_sec: float = 8.0
    ) -> HostCapabilityResult:
        act = str(args.get("action") or "").strip().lower()
        abs_str = str(args.get("path") or "").strip()
        if act not in ("quick_look", "copy_file", "reveal", "open_external") or not abs_str:
            return HostCapabilityResult(
                ok=False,
                error_code="invalid_args",
                error_message=f"非法的桌面动作参数: action={act!r}",
                source="local",
            )

        argv, background = build_macos_desktop_action_command(act, abs_str)
        if background:
            try:
                subprocess.Popen(
                    argv,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **detached_popen_kwargs(platform="darwin"),
                )
            except FileNotFoundError:
                return HostCapabilityResult(
                    ok=False,
                    error_code="not_supported",
                    error_message=f"当前环境未找到系统命令 `{argv[0]}`。",
                    source="local",
                )
            except Exception as exc:
                return HostCapabilityResult(
                    ok=False,
                    error_code="execution_failed",
                    error_message=f"{type(exc).__name__}: {exc}",
                    source="local",
                )
            return HostCapabilityResult(
                ok=True,
                data={"status": "ok", "action": act, "path": abs_str},
                source="local",
            )

        rc, _, err_s = await _run_subprocess_capture(
            argv,
            timeout_sec=max(0.5, float(timeout_sec)),
            missing_message=f"当前环境未找到系统命令 `{argv[0]}`。",
            timeout_message=f"执行桌面动作 `{act}` 超时（>{timeout_sec:.1f}s）。",
        )
        if rc != 0:
            code: HostCapabilityErrorCode = (
                "not_supported"
                if rc == 127
                else "timeout"
                if rc == 124
                else "permission_denied"
                if _is_macos_automation_denied(err_s)
                else "execution_failed"
            )
            return HostCapabilityResult(
                ok=False,
                error_code=code,
                error_message=err_s or f"执行桌面动作 `{act}` 失败。",
                source="local",
            )
        return HostCapabilityResult(
            ok=True,
            data={"status": "ok", "action": act, "path": abs_str},
            source="local",
        )

    async def _read_clipboard(self, *, timeout_sec: float = 2.0) -> HostCapabilityResult:
        rc, out_s, err_s = await _run_subprocess_capture(
            ["pbpaste"],
            timeout_sec=max(0.2, float(timeout_sec)),
            missing_message="当前环境未找到 pbpaste（仅 macOS 可用）。",
            timeout_message=f"读取系统剪贴板超时 (>{timeout_sec:.1f}s)",
        )
        if rc != 0:
            code: HostCapabilityErrorCode = (
                "not_supported"
                if rc == 127
                else "timeout"
                if rc == 124
                else "execution_failed"
            )
            return HostCapabilityResult(
                ok=False,
                error_code=code,
                error_message=err_s if rc in (124, 127) else f"pbpaste 失败: {err_s[:120]}",
                source="local",
            )
        return HostCapabilityResult(
            ok=True,
            data={"text": out_s},
            source="local",
        )


def build_desktop_action_command(
    action: str,
    abs_path: str,
    *,
    platform: Optional[str] = None,
) -> Tuple[List[str], bool]:
    """Build OS-specific command argv and background flag for a validated desktop action."""
    target = (platform or sys.platform).strip().lower()
    if target in ("darwin", "macos"):
        return build_macos_desktop_action_command(action, abs_path)
    if target.startswith("win") or target == "nt":
        from brain.platform.windows_adapter import build_windows_desktop_action_command

        return build_windows_desktop_action_command(action, abs_path)
    if action == "reveal":
        from pathlib import Path

        parent = str(Path(abs_path).parent)
        return ["xdg-open", parent], True
    return ["xdg-open", abs_path], True


def build_default_local_adapter(platform: Optional[str] = None) -> LocalPlatformAdapter:
    target = (platform or sys.platform).strip().lower()
    if target in ("darwin", "macos"):
        return MacOSLocalAdapter()
    if target.startswith("win") or target == "nt":
        from brain.platform.windows_adapter import WindowsLocalAdapter

        return WindowsLocalAdapter()
    return NoopPlatformAdapter(platform_name=target)
