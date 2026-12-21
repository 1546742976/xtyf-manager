"""Asset queries. The registration function only receives a GET callback."""

from typing import Annotated, Literal

import httpx
from mcp.types import ToolAnnotations
from pydantic import Field

Id = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
Page = Annotated[int, Field(strict=True, ge=1, le=1000000)]
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
ITEM = "id name specification category unit kind tracking active"
UNIT = "id item_id item_name serial campus_id campus_name location keeper_id keeper_name object_id object_name position health lifecycle opened_at"
LOAN = "id item_id name specification unit member_id member_name quantity outstanding campus_id campus_name created_at"
EVENT = "id action item_id item_name item_unit campus_id campus_name quantity reason actor_id actor_name member_id member_name created_at correction_id"


def fields(obj, names):
    return {k: obj[k] for k in names.split() if k in obj}


def stock(obj, tracking):
    if tracking == "status":
        return (
            fields(obj, "supply_status")
            if "supply_status" in obj
            else {"supplies": [fields(c, "id name active supply_status") for c in obj["supplies"]]}
        )
    keys = "available borrowed consumed"
    if tracking == "unit":
        keys += " lendable unavailable"
    return fields(obj, keys)


def activity_row(event):
    row = fields(event, EVENT)
    details = event["details"]
    row.update(fields(details, "unit_id loan_id"))
    row["occurred_at"] = details.get("occurred_at") or event["created_at"]
    if event["action"] == "unit_return":
        row["member_id"] = (details.get("before") or {}).get("keeper_id")
        # The operator may be returning the equipment on behalf of the keeper.
        row.pop("member_name", None)
    row["corrected"] = event["correction_id"] is not None
    return row


def register_assets(server, get):
    async def query(resource, **params):
        query_string = httpx.QueryParams({k: v for k, v in params.items() if v is not None})
        return await get(f"/api/assets/{resource}?{query_string}")

    def page_info(data):
        return fields(data, "total page per_page")

    @server.tool(annotations=READ)
    async def asset_catalog() -> dict[str, object]:
        """只读查询资产校区、分类、本人编号。资产不能通过 MCP 借出、归还、消耗或修改。"""
        data = await query("catalog")
        return {
            "member_id": data["member_id"],
            "campuses": [fields(c, "id name active") for c in data["campuses"]],
            "categories": [fields(c, "id name active") for c in data["categories"]],
            "writable": False,
        }

    @server.tool(annotations=READ)
    async def list_assets(
        keyword: str = "",
        campus_id: Id | None = None,
        category: str = "",
        view: Literal["all", "equipment", "quantity", "supply", "attention"] = "all",
        page: Page = 1,
    ) -> dict[str, object]:
        """只读查资产库存。equipment 设备，quantity 计数耗材，supply 状态耗材，attention 待关注。
        单件设备看 lendable 可借数，available 包含在库但不可借设备。状态耗材仅显示各校区供应状态。
        """
        data = await query("items", q=keyword.strip(), campus_id=campus_id, category=category, view=view, page=page)
        return {**page_info(data), "items": [{**fields(i, ITEM), **stock(i, i["tracking"])} for i in data["items"]]}

    @server.tool(annotations=READ)
    async def get_asset(item_id: Id) -> dict[str, object]:
        """只读查物品规格、供应商编码、各校区库存、借出和累计净消耗。单件可借数看 lendable。"""
        data = await query(f"items/{item_id}")
        item = data["item"]
        return {
            "item": fields(item, ITEM + " supplier_codes"),
            "campuses": [{**fields(c, "id name active"), **stock(c, item["tracking"])} for c in data["campuses"]],
        }

    @server.tool(annotations=READ)
    async def list_asset_units(
        item_id: Id | None = None,
        campus_id: Id | None = None,
        keeper_id: Id | None = None,
        lifecycle: Literal["active", "lost", "retired", "destroyed"] | None = None,
        page: Page = 1,
    ) -> dict[str, object]:
        """只读查单件设备的编号、序列号、位置、保管人、健康和在册状态。"""
        data = await query(
            "units", item_id=item_id, campus_id=campus_id, keeper_id=keeper_id, lifecycle=lifecycle, page=page
        )
        return {**page_info(data), "units": [fields(u, UNIT) for u in data["units"]]}

    @server.tool(annotations=READ)
    async def list_asset_loans(
        mine: bool = True,
        item_id: Id | None = None,
        unit_page: Page = 1,
        quantity_page: Page = 1,
    ) -> dict[str, object]:
        """只读查未归还资产，默认仅本人。单件设备与数量借单独立分页，数量借单的 outstanding 为未还数量。"""
        units = await query("units", on_loan=1, item_id=item_id, mine=int(mine), page=unit_page)
        if not units.get("on_loan"):
            raise RuntimeError("请更新管理系统服务端以支持未还单件筛选")
        loans = await query("loans", item_id=item_id, mine=int(mine), page=quantity_page)
        return {
            "units": {**page_info(units), "items": [fields(u, UNIT) for u in units["units"]]},
            "quantity_loans": {**page_info(loans), "items": [fields(l, LOAN) for l in loans["loans"]]},
        }

    @server.tool(annotations=READ)
    async def list_asset_events(
        activity: Literal["borrow", "return", "consume", "all"] = "all",
        mine: bool = False,
        item_id: Id | None = None,
        campus_id: Id | None = None,
        unit_id: Id | None = None,
        page: Page = 1,
    ) -> dict[str, object]:
        """只读查询借用 borrow、归还 return、消耗 consume 历史。mine 按实际借用人或领用人筛选。
        corrected 为真表示已冲销，不计入净数。不能执行实际借还或消耗。
        """
        data = await query(
            "events",
            activity=activity,
            item_id=item_id,
            campus_id=campus_id,
            mine=int(mine),
            unit_id=unit_id,
            page=page,
        )
        if data.get("activity") != activity:
            raise RuntimeError("请更新管理系统服务端以支持借还和消耗流水筛选")
        return {**page_info(data), "events": [activity_row(e) for e in data["events"]]}
