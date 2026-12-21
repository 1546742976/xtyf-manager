"""Read-only ledger, reimbursement and invoice tools using the website's scoped APIs."""

from typing import Annotated, Literal

import httpx
from mcp.types import ToolAnnotations
from pydantic import Field

Id = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
Page = Annotated[int, Field(strict=True, ge=1, le=1000000)]
Size = Annotated[int, Field(strict=True, ge=1, le=50)]
Progress = Literal["待补票", "待审核", "待付款", "已个人报销", "未个人报销"]
Archive = Literal["未报销", "正在报销", "已报销"]
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
RECORD_FIELDS = (
    "id record_date record_type category source_dest amount applicant_id applicant handler "
    "review_status reviewed_by reviewed_at invoice_count self_funded personal_status personal_paid_at"
)
INVOICE_FIELDS = "invoice_number date month vendor category submitter_id submitter ownership_unresolved"


def fields(row, names):
    return {key: row[key] for key in names.split() if key in row}


def yuan(cents):
    value = int(cents)
    whole, fraction = divmod(abs(value), 100)
    return f"{'-' if value < 0 else ''}{whole}.{fraction:02d}"


def record(row):
    result = fields(row, RECORD_FIELDS)
    result["amount"] = yuan(row["amount_cents"])
    if "invoice_difference_cents" in row:
        result["invoice_difference"] = yuan(row["invoice_difference_cents"])
    return result


def invoice(row, mine):
    result = fields(row, INVOICE_FIELDS)
    result["amount"] = yuan(row["amount_cents"])
    if mine:
        result.update(fields(row, "archive_status personal_progress"))
        result["personal_status"] = row["status"]
    else:
        result["archive_status"] = row["status"]
        result["reimbursed_date"] = row.get("reimbursed_date")
    return result


def paged(rows, page, per_page):
    offset = (page - 1) * per_page
    return {
        "total": len(rows),
        "page": page,
        "per_page": per_page,
        "currency": "CNY",
        "records": [record(row) for row in rows[offset : offset + per_page]],
    }


def params(**values):
    return str(httpx.QueryParams({k: v for k, v in values.items() if v is not None and v != ""}))


def dates(date_from, date_to):
    if date_from and date_to and date_from > date_to:
        raise ValueError("开始日期不能晚于结束日期")
    return {"date_from": date_from, "date_to": date_to}


def register_finance(server, get, identity):
    @server.tool(annotations=READ)
    async def get_fund_summary() -> dict[str, object]:
        """查全账本总收入、总支出、已审核和待审核支出、结余，单位元。结余只扣已审核支出。"""
        data = (await get("/funds/api/stats"))["data"]
        return {
            "currency": "CNY",
            "record_count": data["record_count"],
            **{
                key: yuan(data[key + "_cents"])
                for key in ("total_in", "total_out", "approved_out", "unapproved_out", "balance")
            },
        }

    @server.tool(annotations=READ)
    async def list_fund_records(
        keyword: str = "",
        record_type: Literal["进", "出"] | None = None,
        category: str = "",
        review_status: Literal["pending", "reviewed"] | None = None,
        date_from: str = "",
        date_to: str = "",
        amount_min: str = "",
        amount_max: str = "",
        page: Page = 1,
        per_page: Size = 20,
    ) -> dict[str, object]:
        """查资金流水，日期 YYYY-MM-DD，金额为元。关键词匹配来源去向、申请人、经手人或备注。
        pending 和 reviewed 沿用网页待审核和已审核筛选。审核状态不代表已付款。
        """
        query = params(
            keyword=keyword,
            record_type=record_type,
            category=category,
            review_status=review_status,
            amount_min=amount_min,
            amount_max=amount_max,
            **dates(date_from, date_to),
        )
        data = await get(f"/funds/api/records?{query}")
        return paged(data["data"], page, per_page)

    @server.tool(annotations=READ)
    async def get_fund_record(record_id: Id) -> dict[str, object]:
        """按流水 ID 查看详情、备注、审核、发票缺口和个人付款时间，金额单位元。"""
        row = (await get(f"/funds/api/records/{record_id}"))["data"]
        return {"currency": "CNY", "record": {**record(row), **fields(row, "notes created_at")}}

    @server.tool(annotations=READ)
    async def list_reimbursements(
        mine: bool = True,
        status: Progress | None = None,
        keyword: str = "",
        date_from: str = "",
        date_to: str = "",
        page: Page = 1,
        per_page: Size = 20,
    ) -> dict[str, object]:
        """查自费报销进度，默认本人。mine=false 查有权查看的全部自费支出。按记账日期筛选。
        personal_status 以系统为准，invoice_difference 为待补金额（元）。旧记录可能只显示未个人报销。
        """
        owner = (await identity())["user"]["id"] if mine else None
        query = params(record_type="出", keyword=keyword, **dates(date_from, date_to))
        data = await get(f"/funds/api/records?{query}")
        rows = [
            r
            for r in data["data"]
            if r["self_funded"]
            and (not mine or r["applicant_id"] == owner)
            and (not status or r["personal_status"] == status)
        ]
        return paged(rows, page, per_page)

    @server.tool(annotations=READ)
    async def get_reimbursement_history(record_id: Id, page: Page = 1, per_page: Size = 20) -> dict[str, object]:
        """仅有核对权限的指定审核人可查个人报销付款、补录、纠错和撤销历史。普通成员请用 list_reimbursements。"""
        data = (await get(f"/funds/api/records/{record_id}/personal-reimbursement/history"))["data"]
        offset = (page - 1) * per_page
        events = []
        for event in data[offset : offset + per_page]:
            events.append(
                {
                    **fields(event, "operation actor_name occurred_at reason"),
                    "previous_paid_at": event["before"].get("paid_at"),
                    "paid_at": event["after"].get("paid_at"),
                }
            )
        return {"events": events, "page": page, "per_page": per_page, "total": len(data)}

    @server.tool(annotations=READ)
    async def list_invoices(
        keyword: str = "",
        mine: bool = True,
        status: Archive | Literal["已个人报销", "未个人报销"] | None = None,
        submitter_id: Id | None = None,
        category: str = "",
        date_from: str = "",
        date_to: str = "",
        amount_min: str = "",
        amount_max: str = "",
        page: Page = 1,
        per_page: Size = 20,
    ) -> dict[str, object]:
        """按发票号码、商家等关键词查发票，金额单位元，日期 YYYY-MM-DD。
        默认本人，可筛已个人报销、未个人报销。mine=false 按服务端权限查归档，可筛未报销、正在报销、已报销。
        archive_status 是归档状态，personal_progress 是申请进度。快照非 current 时数据可能不完整。
        """
        if status and mine != (status in ("已个人报销", "未个人报销")):
            raise ValueError("个人报销状态请用 mine=true，归档状态请用 mine=false")
        query = params(
            scope="mine" if mine else None,
            search=keyword,
            status=status,
            category=category,
            submitter_id=submitter_id,
            min_amount=amount_min,
            max_amount=amount_max,
            page=page,
            per_page=per_page,
            **dates(date_from, date_to),
        )
        data = await get(f"/invoices/api/invoices?{query}")
        return {
            **fields(data, "page per_page total snapshot_state snapshot_updated_at"),
            "currency": "CNY",
            "scope": "mine" if mine else "visible",
            "invoices": [invoice(row, mine) for row in data["data"]],
        }
