"""C' のワークフロー定義（manage_workflows の parameters）を組み立てて JSON に書く。

使い方: python -I scripts/build_cprime_workflow.py workflows/cprime-workflow.json
        python -I scripts/build_cprime_workflow.py workflows/cprime-nocap-workflow.json --no-cap
        python -I scripts/build_cprime_workflow.py workflows/cprime-details-workflow.json --no-cap --details
（--no-cap は返す行数の上限を外した版。該当行をすべて返し、truncated は常に false）
（--details は内容列 Details も返す版。ビューは AgentViewDetails（.local/workflow-config.json の viewIdDetails））

C' = 「抽出はワークフロー、処理は AI」。C（build_c_workflow.py のシンプル版）と同じ条件で
Get items 1回＋ページングで絞り込み、集計はせずに行そのものを返す。要約・分類はエージェントが行う。
- 返す列は最小限（TicketNo, Title, Category, Device, Location, Status, Priority, ReportedDate, ResolutionHours）。
- 返す行は最大 ROW_MAX 行。超えたら先頭だけ返し、truncated=true、matched（該当件数）、returned（返した件数）を付ける。
- 入力・条件の組み立ては C と同じ補助関数を使う（operation は無い）。
"""
import importlib.util
import json
import pathlib
import sys

_C_PATH = pathlib.Path(__file__).resolve().parent / "build_c_workflow.py"
_spec = importlib.util.spec_from_file_location("build_c_workflow", _C_PATH)
c = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(c)  # .local/workflow-config.json の読み込みもここで行われる

ROW_MAX = 5000
ROW_FIELDS = ["TicketNo", "Title", "Category", "Device", "Location", "Status", "Priority", "ReportedDate", "ResolutionHours"]
CHOICE_FIELDS = ["Category", "Status", "Priority", "Location"]

INPUTS = {k: v for k, v in c.INPUTS.items() if k not in ("operation", "groupBy", "topN")}

q, tin, n, p, multi, valid_date, ymd, join_and = c.q, c.tin, c.n, c.p, c.multi, c.valid_date, c.ymd, c.join_and


def build(row_max: int | None = ROW_MAX, details: bool = False) -> dict:
    fields = ROW_FIELDS + (["Details"] if details else [])
    a: dict = {}

    def add(name: str, action: dict, after: dict) -> None:
        action["metadata"] = {"nodeId": name}
        action["runAfter"] = after
        a[name] = action

    ok = lambda prev: {prev: ["Succeeded"]}  # noqa: E731

    df, dt = tin("dateFrom"), tin("dateTo")
    rh, kw = tin("minResolutionHours"), tin("titleKeywords")
    kw_norm = f"replace(replace(replace({kw}, {q('、')}, {q(',')}), {q('，')}, {q(',')}), {q(', ')}, {q(',')})"
    add("Normalize_Inputs", {
        "type": "Compose",
        "inputs": {
            "dateFrom": f"@{df}",
            "dateTo": f"@{dt}",
            "datesValid": f"@and({valid_date(df)}, {valid_date(dt)})",
            "minRH": f"@if(isFloat({rh}), {rh}, '')",
            "minRHValid": f"@or(empty({rh}), isFloat({rh}))",
            "keyMode": f"@or(not(empty({tin('ticketNo')})), not(empty({tin('assetTag')})))",
            "kws": f"@if(empty({kw}), json('[]'), take(split({kw_norm}, ','), 5))",
        },
    }, {})

    clauses = [f"@{multi(tin(k), col, 'eq', 'or')}" for k, col in c.EQ_FIELDS]
    clauses.append(f"@{multi(tin('statusNot'), 'Status', 'ne', 'and')}")
    add("Build_Clauses", {"type": "Compose", "inputs": clauses}, ok("Normalize_Inputs"))
    add("Keep_Clauses", {
        "type": "Query",
        "inputs": {"from": "@outputs('Build_Clauses')", "where": "@not(empty(item()))"},
    }, ok("Build_Clauses"))

    kws = n("kws")
    has_from = f"and({n('datesValid')}, not(empty({n('dateFrom')})))"
    has_to = f"and({n('datesValid')}, not(empty({n('dateTo')})))"
    to_next = ymd(f"addDays(if({has_to}, {n('dateTo')}, '2000-01-01'), 1)")
    add("Plan", {
        "type": "Compose",
        "inputs": {
            "F": "@join(body('Keep_Clauses'), ' and ')",
            "valid": f"@and({n('datesValid')}, {n('minRHValid')})",
            "dateClause": "@" + join_and(
                f"if({has_from}, concat('ReportedDate ge ''', {n('dateFrom')}, ''''), '')",
                f"if({has_to}, concat('ReportedDate lt ''', {to_next}, ''''), '')",
            ),
            "kwp": f"@take(union({kws}, {kws}, createArray('§1', '§2', '§3', '§4', '§5')), 5)",
        },
    }, ok("Keep_Clauses"))

    add("Query_Filter", {
        "type": "Compose",
        "inputs": (
            f"@if(not({p('valid')}), 'ID eq -1', if({n('keyMode')}, "
            f"{join_and(p('F'), p('dateClause'))}, {join_and(p('dateClause'), p('F'))}))"
        ),
    }, ok("Plan"))

    add("Get_Items", {
        "type": "OpenApiConnection",
        "inputs": {
            "host": {
                "apiId": "/providers/Microsoft.PowerApps/apis/shared_sharepointonline",
                "connectionName": "sharepoint",
                "operationId": "GetItems",
            },
            "parameters": {
                "dataset": c.SITE,
                "table": c.LIST_ID,
                "view": c._CFG["viewIdDetails"] if details else c.VIEW_ID,
                "$filter": "@outputs('Query_Filter')",
                "$top": 5000,
            },
            "retryPolicy": {"type": "fixed", "count": 1, "interval": "PT5S"},
        },
        "runtimeConfiguration": {"paginationPolicy": {"minimumItemCount": c.PAGE_LIMIT}},
    }, ok("Query_Filter"))

    rows_expr = "coalesce(body('Get_Items')?['value'], json('[]'))"
    proj = {f: f"@item()?['{f}']" for f in fields}
    for f in CHOICE_FIELDS:
        proj[f] = f"@item()?['{f}']?['Value']"
    add("Project_Rows", {"type": "Select", "inputs": {"from": f"@{rows_expr}", "select": proj}},
        {"Get_Items": ["Succeeded", "Failed", "TimedOut"]})

    need_filter = f"or(not(empty({kws})), not(empty({n('minRH')})))"
    title = "coalesce(item()?['Title'], '')"
    kwp = p("kwp")
    kw_cond = "or(empty(" + kws + "), " + ", ".join(f"contains({title}, {kwp}[{i}])" for i in range(5)) + ")"
    rh_cond = (
        f"or(empty({n('minRH')}), greaterOrEquals(float(coalesce(item()?['ResolutionHours'], -1)), "
        f"float(concat('0', {n('minRH')}))))"
    )
    add("Filter_Rows", {
        "type": "Query",
        "inputs": {
            "from": f"@if({need_filter}, body('Project_Rows'), json('[]'))",
            "where": f"@and({kw_cond}, {rh_cond})",
        },
    }, ok("Project_Rows"))

    work = f"if({need_filter}, body('Filter_Rows'), body('Project_Rows'))"
    matched = f"length({work})"
    kept = work if row_max is None else f"take({work}, {row_max})"
    rows_out = f"if(not({p('valid')}), json('[]'), {kept})"
    fetched = f"length({rows_expr})"
    post = (
        f"if(empty({kws}), '', concat('（取得後に件名で絞り込み: ', join({kws}, ' / '), '）')), "
        f"if(empty({n('minRH')}), '', concat('（取得後に解決時間 ', {n('minRH')}, ' 以上で絞り込み）'))"
    )
    filter_used = (
        f"@if(not({p('valid')}), '入力が不正です。日付は yyyy-MM-dd、minResolutionHours は数値にしてください。', "
        f"concat(if(empty(outputs('Query_Filter')), '（条件なし・全件）', outputs('Query_Filter')), {post}))"
    )
    add("Respond_To_Agent", {
        "type": "Response",
        "kind": "Skills",
        "inputs": {
            "statusCode": 200,
            "schema": {
                "type": "object",
                "properties": {
                    "rows": {"type": "string"},
                    "matched": {"type": "integer"},
                    "returned": {"type": "integer"},
                    "truncated": {"type": "boolean"},
                    "complete": {"type": "boolean"},
                    "fetched": {"type": "integer"},
                    "filterUsed": {"type": "string"},
                },
                "required": ["rows", "matched", "returned", "truncated", "complete", "fetched", "filterUsed"],
            },
            "body": {
                "rows": f"@string({rows_out})",
                "matched": f"@if(not({p('valid')}), 0, {matched})",
                "returned": f"@length({rows_out})",
                "truncated": "@false" if row_max is None else f"@and({p('valid')}, greater({matched}, {row_max}))",
                "complete": f"@and({p('valid')}, equals(actions('Get_Items')?['status'], 'Succeeded'), less({fetched}, {c.PAGE_LIMIT}))",
                "fetched": f"@{fetched}",
                "filterUsed": filter_used,
            },
        },
    }, ok("Filter_Rows"))

    return {
        "displayName": "SLB-C' HelpdeskTickets 抽出" + (
            f"（{'・'.join(t for t, on in (('上限なし', row_max is None), ('内容つき', details)) if on)}）"
            if row_max is None or details else ""
        ),
        "connections": {
            "sharepoint": {
                "api": {"name": "shared_sharepointonline"},
                "connectionName": c.CONNECTION_NAME,
                "connection": {"connectionReferenceLogicalName": c.CONNECTION_REF},
                "runtimeSource": "embedded",
            }
        },
        "definition": {
            "$schema": "https://schema.management.azure.com/providers/Microsoft.Logic/schemas/2016-06-01/workflowdefinition.json#",
            "contentVersion": "1.0.0.0",
            "parameters": {
                "$authentication": {"defaultValue": {}, "type": "SecureObject"},
                "$connections": {"defaultValue": {}, "type": "Object"},
            },
            "triggers": {
                "manual": {
                    "type": "Request",
                    "kind": "Skills",
                    "inputs": {
                        "schema": {
                            "type": "object",
                            "properties": {k: {"type": "string", "description": d} for k, d in INPUTS.items()},
                            "required": [],
                        }
                    },
                }
            },
            "actions": a,
        },
    }


if __name__ == "__main__":
    out = pathlib.Path(sys.argv[1])
    row_max = None if "--no-cap" in sys.argv[2:] else ROW_MAX
    details = "--details" in sys.argv[2:]
    out.write_text(json.dumps(build(row_max, details), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} (rows up to {row_max or 'all'}, pagination up to {c.PAGE_LIMIT})")
