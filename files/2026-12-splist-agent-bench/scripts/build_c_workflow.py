"""C のワークフロー定義（manage_workflows の parameters）を組み立てて JSON に書く。

使い方: python -I scripts/build_c_workflow.py workflows/c-workflow.json

設計は docs/C-workflow設計.md。シンプル版: Get items を1回だけ呼び、ページング（PAGE_LIMIT 件まで）で全件をたどる。
月ごとに分けて7本の枝で並行に取る旧版は scripts/build_c_workflow_branches.py（比較用に残す）。
実装上の制約（results/c-probe.md で確認）:
- Code ノードは使えない。絞り込みも集計も式で書く。
- 式はどちらの分岐も評価される前提で書く（if の中でも例外を起こす式を置かない）。
"""
import json
import pathlib
import sys

DATA_FROM = "2024-01-01"
DATA_TO = "2026-11-30"
LIST_MAX = 200
PAGE_LIMIT = 100000  # ページングでたどる上限件数。これに達したら打ち切りとみなす

# テナント固有の値（サイトURL・リスト/ビューのID・接続）は commit しない。.local/workflow-config.json から読む。
_CFG_PATH = pathlib.Path(__file__).resolve().parent.parent / ".local" / "workflow-config.json"
if not _CFG_PATH.exists():
    sys.exit(f"{_CFG_PATH} がありません。site, listId, viewId, connectionName, connectionReference を書いた JSON を置いてください。")
_CFG = json.loads(_CFG_PATH.read_text(encoding="utf-8"))
SITE = _CFG["site"]
LIST_ID = _CFG["listId"]
VIEW_ID = _CFG["viewId"]
CONNECTION_NAME = _CFG["connectionName"]
CONNECTION_REF = _CFG["connectionReference"]

OPS = ["list", "lookup", "count", "avg", "max", "group", "latest"]
GROUP_FIELDS = ["Category", "Location", "Department", "Status", "Priority"]
CHOICE_FIELDS = ["Category", "Status", "Priority", "Location", "Department"]
# 入力名 -> 列の内部名（キー列を先に置く。SharePoint は先頭のインデックス列で絞るため）
EQ_FIELDS = [
    ("ticketNo", "TicketNo"),
    ("assetTag", "AssetTag"),
    ("category", "Category"),
    ("status", "Status"),
    ("priority", "Priority"),
    ("location", "Location"),
    ("department", "Department"),
    ("device", "Device"),
    ("assignee", "Assignee"),
]

INPUTS = {
    "operation": "求める答えの種類。list=該当チケットの一覧（最大200件）、lookup=番号などで特定したチケットの内容、count=件数、avg=平均解決時間、max=最長解決時間とその件数、group=項目ごとの件数（多い順）、latest=報告日が新しい順の上位",
    "ticketNo": "チケット番号（INC-000123 形式）。複数はカンマ区切り",
    "assetTag": "資産番号（PC-12345 形式）。複数はカンマ区切り",
    "category": "カテゴリ（PC, ネットワーク, アカウント, 印刷, 電話, ソフトウェア, 施設）。複数はカンマ区切り（どれか）",
    "status": "状態（新規, 対応中, 保留, 解決済み, クローズ）。「未解決」は 新規,対応中,保留",
    "statusNot": "除外する状態（例: クローズ）。複数はカンマ区切り（どれでもない）",
    "priority": "優先度（高, 中, 低）",
    "location": "拠点（東京本社, 大阪支社, 名古屋営業所, 福岡営業所, 札幌営業所）",
    "department": "部署名",
    "device": "機器（VPN, 複合機, 会議室のカメラ など）",
    "assignee": "担当者（HD001〜HD024）",
    "titleKeywords": "件名に含む語。カンマ区切りで最大5語、どれかを含めば該当",
    "dateFrom": "報告日の開始（yyyy-MM-dd、この日を含む）",
    "dateTo": "報告日の終了（yyyy-MM-dd、この日を含む）",
    "minResolutionHours": "解決時間の下限（時間、この値以上）",
    "groupBy": "group のときの集計項目（Category, Location, Department, Status, Priority）",
    "topN": "group・latest のときに返す件数",
}


def q(s: str) -> str:
    """Python の文字列を式の文字列リテラルにする。"""
    return "'" + s.replace("'", "''") + "'"


def tin(name: str) -> str:
    return f"trim(coalesce(triggerBody()?[{q(name)}], ''))"


N = "outputs('Normalize_Inputs')"
P = "outputs('Plan')"


def n(key: str) -> str:
    return f"{N}?[{q(key)}]"


def p(key: str) -> str:
    return f"{P}?[{q(key)}]"


def multi(t: str, col: str, op: str, joiner: str) -> str:
    """カンマ区切りの値 t を (col op 'a' joiner col op 'b') にする。空なら ''。"""
    escaped = f"replace({t}, {q(chr(39))}, {q(chr(39) * 2)})"
    normalized = f"replace(replace(replace({escaped}, {q('、')}, {q(',')}), {q('，')}, {q(',')}), {q(', ')}, {q(',')})"
    body = f"replace({normalized}, {q(',')}, {q(chr(39) + ' ' + joiner + ' ' + col + ' ' + op + ' ' + chr(39))})"
    return f"if(empty({t}), '', concat({q('(' + col + ' ' + op + ' ' + chr(39))}, {body}, {q(chr(39) + ')')}))"


def valid_date(t: str) -> str:
    pad = f"concat({t}, '__________')"
    return (
        f"or(empty({t}), and(equals(length({t}), 10), equals(substring({pad}, 4, 1), '-'), "
        f"equals(substring({pad}, 7, 1), '-'), isInt(substring({pad}, 0, 4)), "
        f"isInt(substring({pad}, 5, 2)), isInt(substring({pad}, 8, 2))))"
    )


def ymd(expr: str) -> str:
    return f"formatDateTime({expr}, 'yyyy-MM-dd')"


def join_and(a: str, b: str) -> str:
    """空でない方だけを ' and ' でつなぐ式。"""
    return f"concat({a}, if(and(not(empty({a})), not(empty({b}))), ' and ', ''), {b})"


def build() -> dict:
    a: dict = {}

    def add(name: str, action: dict, after: dict) -> None:
        action["metadata"] = {"nodeId": name}
        action["runAfter"] = after
        a[name] = action

    ok = lambda prev: {prev: ["Succeeded"]}  # noqa: E731

    df, dt = tin("dateFrom"), tin("dateTo")
    rh, topn, kw = tin("minResolutionHours"), tin("topN"), tin("titleKeywords")
    op_raw = f"toLower({tin('operation')})"
    kw_norm = f"replace(replace(replace({kw}, {q('、')}, {q(',')}), {q('，')}, {q(',')}), {q(', ')}, {q(',')})"
    add("Normalize_Inputs", {
        "type": "Compose",
        "inputs": {
            "op": f"@if(equals({op_raw}, 'lookup'), 'list', {op_raw})",
            "opValid": f"@contains(createArray({', '.join(q(o) for o in OPS)}), {op_raw})",
            "dateFrom": f"@{df}",
            "dateTo": f"@{dt}",
            "datesValid": f"@and({valid_date(df)}, {valid_date(dt)})",
            "minRH": f"@if(isFloat({rh}), {rh}, '')",
            "minRHValid": f"@or(empty({rh}), isFloat({rh}))",
            "keyMode": f"@or(not(empty({tin('ticketNo')})), not(empty({tin('assetTag')})))",
            "groupBy": f"@{tin('groupBy')}",
            "topN": f"@int(if(isInt({topn}), {topn}, if(equals({op_raw}, 'latest'), '10', '100')))",
            "kws": f"@if(empty({kw}), json('[]'), take(split({kw_norm}, ','), 5))",
        },
    }, {})

    clauses = [f"@{multi(tin(k), col, 'eq', 'or')}" for k, col in EQ_FIELDS]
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
            "valid": (
                f"@and({n('opValid')}, {n('datesValid')}, {n('minRHValid')}, "
                f"or(not(equals({n('op')}, 'group')), contains(createArray({', '.join(q(g) for g in GROUP_FIELDS)}), {n('groupBy')})))"
            ),
            "dateClause": "@" + join_and(
                f"if({has_from}, concat('ReportedDate ge ''', {n('dateFrom')}, ''''), '')",
                f"if({has_to}, concat('ReportedDate lt ''', {to_next}, ''''), '')",
            ),
            "kwp": f"@take(union({kws}, {kws}, createArray('§1', '§2', '§3', '§4', '§5')), 5)",
        },
    }, ok("Keep_Clauses"))

    # 番号指定のときはキー列を先頭に、それ以外は日付（インデックス列）を先頭に置く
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
                "dataset": SITE,
                "table": LIST_ID,
                "view": VIEW_ID,
                "$filter": "@outputs('Query_Filter')",
                "$top": 5000,
            },
            "retryPolicy": {"type": "fixed", "count": 1, "interval": "PT5S"},
        },
        "runtimeConfiguration": {"paginationPolicy": {"minimumItemCount": PAGE_LIMIT}},
    }, ok("Query_Filter"))

    rows_expr = "coalesce(body('Get_Items')?['value'], json('[]'))"
    op = n("op")
    is_op = lambda *ops: f"contains(createArray({', '.join(q(o) for o in ops)}), {op})"  # noqa: E731
    # 100秒の上限に収めるため、操作に必要な処理だけ動かす（5万件では列の整理と絞り込みで計25秒前後かかる）
    need_project = is_op("list", "group", "latest")  # 選択肢の Value 取り出しと並べ替えキーが要る操作
    need_filter = f"or(not(empty({kws})), not(empty({n('minRH')})))"  # 取得後の絞り込みが要るとき
    base = f"if({need_project}, body('Project_Rows'), {rows_expr})"
    work = f"if({need_filter}, body('Filter_Rows'), {base})"  # 以降の集計が使う行

    proj = {
        "ID": "@item()?['ID']",
        "TicketNo": "@item()?['TicketNo']",
        "Title": "@item()?['Title']",
        "Device": "@item()?['Device']",
        "Assignee": "@item()?['Assignee']",
        "AssetTag": "@item()?['AssetTag']",
        "ReportedDate": "@item()?['ReportedDate']",
        "ResolutionHours": "@item()?['ResolutionHours']",
        "SortKey": "@concat(coalesce(item()?['ReportedDate'], ''), '#', formatNumber(coalesce(item()?['ID'], 0), '0000000'))",
    }
    for c in CHOICE_FIELDS:
        proj[c] = f"@item()?['{c}']?['Value']"
    add("Project_Rows", {"type": "Select", "inputs": {"from": f"@if({need_project}, {rows_expr}, json('[]'))", "select": proj}},
        {"Get_Items": ["Succeeded", "Failed", "TimedOut"]})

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
            "from": f"@if({need_filter}, {base}, json('[]'))",
            "where": f"@and(not(equals(item()?['ID'], null)), {kw_cond}, {rh_cond})",
        },
    }, ok("Project_Rows"))

    add("Rows_With_Hours", {
        "type": "Query",
        "inputs": {
            "from": f"@if({is_op('avg', 'max')}, {work}, json('[]'))",
            "where": "@not(equals(item()?['ResolutionHours'], null))",
        },
    }, ok("Filter_Rows"))
    add("Hour_Values", {
        "type": "Select",
        "inputs": {"from": "@body('Rows_With_Hours')", "select": "@item()?['ResolutionHours']"},
    }, ok("Rows_With_Hours"))
    hv = "body('Hour_Values')"
    add("Hours_Xml", {
        "type": "Compose",
        "inputs": f"@xml(json(concat('{{\"r\":{{\"v\":', if(empty({hv}), '[0]', concat('[0,', substring(string({hv}), 1))), '}}}}')))",
    }, ok("Hour_Values"))
    hx = "outputs('Hours_Xml')"
    hmax = f"max(union({hv}, createArray(-1)))"
    add("Hour_Stats", {
        "type": "Compose",
        "inputs": {
            "n": f"@length({hv})",
            "sum": f"@xpath({hx}, 'sum(/r/v)')",
            "max": f"@{hmax}",
            "maxCount": f"@xpath({hx}, concat('count(/r/v[. = ', string({hmax}), '])'))",
        },
    }, ok("Hours_Xml"))

    add("Group_Values", {
        "type": "Select",
        "inputs": {
            "from": f"@if(equals({op}, 'group'), {work}, json('[]'))",
            "select": f"@coalesce(item()?[{n('groupBy')}], '(空)')",
        },
    }, ok("Hour_Stats"))
    gv = "body('Group_Values')"
    add("Group_Counts", {
        "type": "Select",
        "inputs": {
            "from": f"@union({gv}, {gv})",
            "select": {
                "key": "@item()",
                "count": f"@sub(length(split(concat('|', join({gv}, '||'), '|'), concat('|', item(), '|'))), 1)",
            },
        },
    }, ok("Group_Values"))

    add("Latest_Top", {
        "type": "Select",
        "inputs": {
            "from": f"@take(reverse(sort(if(equals({op}, 'latest'), {work}, json('[]')), 'SortKey')), {n('topN')})",
            "select": {"TicketNo": "@item()?['TicketNo']", "ReportedDate": "@item()?['ReportedDate']"},
        },
    }, ok("Group_Counts"))

    fr = work
    list_fields = ["TicketNo", "Title", "Category", "Status", "Priority", "Location", "Department",
                   "Device", "Assignee", "AssetTag", "ReportedDate", "ResolutionHours"]
    add("List_Rows", {
        "type": "Select",
        "inputs": {
            "from": f"@if(and(equals({op}, 'list'), lessOrEquals(length({fr}), {LIST_MAX})), {fr}, json('[]'))",
            "select": {f: f"@item()?['{f}']" for f in list_fields},
        },
    }, ok("Latest_Top"))

    hs = "outputs('Hour_Stats')"
    cnt = f"length({fr})"
    obj = lambda *kv: "".join("addProperty(" for _ in kv) + "json('{}')" + "".join(f", {q(k)}, {v})" for k, v in kv)  # noqa: E731
    r_error = obj(("error", q(
        "入力が不正です。operation は list/lookup/count/avg/max/group/latest、日付は yyyy-MM-dd、"
        "minResolutionHours は数値、group のときの groupBy は Category/Location/Department/Status/Priority にしてください。")))
    r_list = (f"if(lessOrEquals({cnt}, {LIST_MAX}), {obj(('count', cnt), ('tickets', 'body(' + q('List_Rows') + ')'))}, "
              f"{obj(('count', cnt), ('note', q(f'{LIST_MAX}件を超えるため一覧は省略')))})")
    r_count = obj(("count", cnt))
    r_avg = obj(
        ("avg", f"div(float({hs}?['sum']), max({hs}?['n'], 1))"),
        ("avgRounded", f"formatNumber(div(float({hs}?['sum']), max({hs}?['n'], 1)), '0.0')"),
        ("n", f"{hs}?['n']"),
    )
    r_max = obj(("max", f"if(greater({hs}?['n'], 0), {hs}?['max'], null)"),
                ("count", f"if(greater({hs}?['n'], 0), {hs}?['maxCount'], 0)"))
    r_group = obj(("groups", f"take(reverse(sort(body('Group_Counts'), 'count')), {n('topN')})"),
                  ("total", cnt))
    r_latest = obj(("latest", "body('Latest_Top')"), ("total", cnt))
    result = (
        f"@if(not({p('valid')}), {r_error}, "
        f"if(equals({op}, 'list'), {r_list}, "
        f"if(equals({op}, 'count'), {r_count}, "
        f"if(equals({op}, 'avg'), {r_avg}, "
        f"if(equals({op}, 'max'), {r_max}, "
        f"if(equals({op}, 'group'), {r_group}, {r_latest}))))))"
    )
    add("Build_Result", {"type": "Compose", "inputs": result}, ok("List_Rows"))

    fetched = f"length({rows_expr})"
    post = (
        f"if(empty({kws}), '', concat('（取得後に件名で絞り込み: ', join({kws}, ' / '), '）')), "
        f"if(empty({n('minRH')}), '', concat('（取得後に解決時間 ', {n('minRH')}, ' 以上で絞り込み）'))"
    )
    filter_used = (
        f"@if(not({p('valid')}), '', concat(if(empty(outputs('Query_Filter')), '（条件なし・全件）', outputs('Query_Filter')), {post}))"
    )
    add("Respond_To_Agent", {
        "type": "Response",
        "kind": "Skills",
        "inputs": {
            "statusCode": 200,
            "schema": {
                "type": "object",
                "properties": {
                    "result": {"type": "string"},
                    "complete": {"type": "boolean"},
                    "fetched": {"type": "integer"},
                    "filterUsed": {"type": "string"},
                },
                "required": ["result", "complete", "fetched", "filterUsed"],
            },
            "body": {
                "result": "@string(outputs('Build_Result'))",
                "complete": f"@and({p('valid')}, equals(actions('Get_Items')?['status'], 'Succeeded'), less({fetched}, {PAGE_LIMIT}))",
                "fetched": f"@{fetched}",
                "filterUsed": filter_used,
            },
        },
    }, ok("Build_Result"))

    return {
        "displayName": "SLB-C HelpdeskTickets 集計 (シンプル)",
        "connections": {
            "sharepoint": {
                "api": {"name": "shared_sharepointonline"},
                "connectionName": CONNECTION_NAME,
                "connection": {"connectionReferenceLogicalName": CONNECTION_REF},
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
                            "required": ["operation"],
                        }
                    },
                }
            },
            "actions": a,
        },
    }


if __name__ == "__main__":
    out = pathlib.Path(sys.argv[1])
    out.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} (single Get items, pagination up to {PAGE_LIMIT})")
