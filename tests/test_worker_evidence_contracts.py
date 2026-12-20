"""Cross-stage evidence stays independent of UI strings and local machine paths."""
import json

import pytest

from brain.memory.experience_evolution import artifact_digest
from brain.worker_stages import experience, exploration
from brain.worker_stages.delivery_check import check_delivery
from brain.worker_stages.delivery_excel import _formula
from brain.worker_stages.evidence import case_checks, json_body
from brain.worker_stages.interaction import validate_steps
from tests.test_worker_delivery_check import PYTHON, HTML, PAGE, fence, need_engine
from tests.test_worker_experience import LESSON
from tests.test_worker_exploration import CASE, CONTROLS, STEPS


@pytest.mark.parametrize("path", [
    "/home/worker/report", "/tmp/file", "/etc/hosts", "/var/db", "/private", "~/file",
    r"C:\docs\report", "D:/project", r"\\server\share", "／Users／name", "file:///data",
])
def test_no_local_paths_in_learned_methods(path):
    assert not experience.clean(dict(LESSON, test="检查"+path), str)
    assert experience.clean(dict(LESSON, test="检查 I/O 和 3/4 比例"), str)


def test_dynamic_case_ids_disambiguate_identical_display_names():
    case = dict(CASE, experience="method-19")
    exploration.validate_cases([case], STEPS, CONTROLS, {"method-19"})
    with pytest.raises(ValueError):
        exploration.validate_cases([case], STEPS, CONTROLS, {"method-20"})
    cases = [dict(case, experience="method-20"), case]
    final = dict(exploration=dict(cases=cases), checks=["arbitrary label"], case_checks=case_checks(cases))

    def matches(check):
        opinion = dict(ref="method-19", action="confirm", reason="verified", check=check)
        return list(experience.reviews([opinion], {"method-19": "S"}, final, [], {"S"}, "interactive_html", str))

    assert matches("case-2") and not matches("case-1")
    final["case_checks"][1]["ref"] = "method-20"
    assert not matches("case-2")


@pytest.mark.parametrize("lang", ["", "Json", "JSON", " json"])
def test_fenced_json_is_a_single_document(lang):
    body = f'```{lang}\r\n{{"value": 42}}\r\n```'
    assert json.loads(json_body(body)) == {"value": 42}
    with pytest.raises(ValueError):
        json.loads(json_body(body+"\n"+body))


def test_screenshots_do_not_count_as_delivery_variants():
    assert artifact_digest({"image.JPG":"a", "sample.WebP":"b", "index.html":"c"}) == "c"
    assert artifact_digest({"image.jpeg":"a"}) is None


@pytest.mark.parametrize("key", ["Backspace", "Delete", "Home", "End", "ArrowLeft", "ArrowRight"])
def test_local_editing_keys(key):
    validate_steps([dict(action="press", target="input", value=key, expect={"output": "ok"})])


@pytest.mark.parametrize("formula", ["=XLOOKUP(A1,B1:B9,C1:C9)", "=DATE(2026,1,1)",
                                    '=TEXT(A1,"0.00")', "=MEDIAN(A1:A3)", "=LEFT(A1,LEN(B1))"])
def test_pure_excel_functions(formula):
    _formula(formula)


@pytest.mark.asyncio
async def test_code_exception_returns_a_structured_failure():
    need_engine(PYTHON)
    result = await check_delivery(fence(PYTHON, "def solve(data): return 1/0"), PYTHON)
    assert result["status"]=="rejected" and "ZeroDivisionError" in result["issue"]


@pytest.mark.asyncio
async def test_localized_units_cannot_wrap():
    need_engine(HTML)
    body = PAGE + '<style>span{display:block;width:10px;overflow-wrap:anywhere}</style><span>£12</span><span>32kg</span>'
    result = await check_delivery(fence(HTML, body), HTML)
    assert result["status"]=="rejected" and "单位断行" in result["issue"], result


@pytest.mark.asyncio
async def test_future_excel_functions_recalculate_in_published_workbook():
    from tests.test_worker_delivery_check import EXCEL
    need_engine(EXCEL)
    spec = {"kind": "excel", "expected": {
        "Data!C1": 17, "Data!C2": 12, "Data!C3": "2026-01-05", "Data!C4": "ab",
    }}
    book = {"sheets": {"Data": {
        "A1": 1, "A2": 2, "B1": 7, "B2": 17, "C1": "=XLOOKUP(2,A1:A2,B1:B2)",
        "C2": "=MEDIAN(B1:B2)", "C3": '=TEXT(DATE(2026,1,5),"YYYY-MM-DD")',
        "C4": '=LEFT("abcd",LEN("xy"))',
    }}}
    result = await check_delivery(fence(EXCEL, json.dumps(book)), spec)
    assert result["status"] == "passed" and len(result["checks"]) == len(spec["expected"]), result.get("issue")
