import json

from langchain_core.tools import tool

from core.permissions import can_access
from tools.device_client import DeviceClient
from tools.leave_client import HrmsApiError

CATEGORY_SLUGS = (
    "cpu",
    "monitor",
    "keyboard",
    "mouse",
    "mouse-pad",
    "headphones",
    "chair",
    "pendrive",
    "other-devices",
)

_CATEGORY_ALIASES = {
    "cpu": "cpu",
    "cpus": "cpu",
    "desktop": "cpu",
    "desktops": "cpu",
    "pc": "cpu",
    "monitor": "monitor",
    "monitors": "monitor",
    "display": "monitor",
    "displays": "monitor",
    "monitor/display": "monitor",
    "monitor / display": "monitor",
    "keyboard": "keyboard",
    "keyboards": "keyboard",
    "mouse": "mouse",
    "mice": "mouse",
    "mouse pad": "mouse-pad",
    "mousepad": "mouse-pad",
    "mouse-pad": "mouse-pad",
    "headphones": "headphones",
    "headphone": "headphones",
    "chair": "chair",
    "chairs": "chair",
    "pendrive": "pendrive",
    "pen drive": "pendrive",
    "usb": "pendrive",
    "other": "other-devices",
    "other devices": "other-devices",
    "other-devices": "other-devices",
}


def _as_text(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _error_text(exc: HrmsApiError) -> str:
    return _as_text(
        {
            "success": False,
            "message": exc.message,
            "status_code": exc.status_code,
        }
    )


def _normalize_category(value: str) -> str | None:
    text = " ".join(str(value or "").strip().lower().split())
    if not text:
        return None
    if text in CATEGORY_SLUGS:
        return text
    return _CATEGORY_ALIASES.get(text)


def _item_id(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    return str(item.get("id") or item.get("_id") or "").strip()


def _status_label(is_functional) -> str:
    return "Non-Functional" if is_functional is False else "Functional"


def _slim_hardware_item(item):
    if not isinstance(item, dict):
        return item
    row = {}
    for key in (
        "id",
        "_id",
        "categorySlug",
        "categoryLabel",
        "companyId",
        "name",
        "serialNumber",
        "billSerialNumber",
        "purchaseDate",
        "employeeId",
        "employeeName",
        "placeId",
        "notes",
        "specs",
        "isFunctional",
        "nonFunctionalReason",
    ):
        if key in item and item[key] is not None:
            row[key] = item[key]
    if "id" not in row and row.get("_id"):
        row["id"] = row["_id"]
    if "isFunctional" in item or "isFunctional" in row:
        row["status"] = _status_label(item.get("isFunctional", row.get("isFunctional")))
    return row


def _slim_allocated_item(item):
    if not isinstance(item, dict):
        return item
    row = {}
    for key in (
        "id",
        "_id",
        "categorySlug",
        "categoryLabel",
        "companyId",
        "name",
        "serialNumber",
        "specs",
    ):
        if key in item and item[key] is not None:
            row[key] = item[key]
    if "id" not in row and row.get("_id"):
        row["id"] = row["_id"]
    return row


def _slim_stock_item(item):
    if not isinstance(item, dict):
        return item
    row = {}
    for key in ("id", "_id", "deviceName", "arcbizzNumber", "quantity", "notes"):
        if key in item and item[key] is not None:
            row[key] = item[key]
    if "id" not in row and row.get("_id"):
        row["id"] = row["_id"]
    return row


def _unwrap_data(payload):
    if not isinstance(payload, dict):
        return payload
    return payload.get("data", payload)


def _slim_list_payload(payload, slim_fn):
    if not isinstance(payload, dict):
        return payload
    out = {
        "success": payload.get("success"),
        "message": payload.get("message"),
    }
    data = payload.get("data")
    if isinstance(data, dict):
        slim_data = {}
        items = data.get("items")
        if isinstance(items, list):
            slim_data["items"] = [slim_fn(x) for x in items if isinstance(x, dict)]
            slim_data["total"] = data.get("total", len(slim_data["items"]))
        if "pagination" in data:
            slim_data["pagination"] = data.get("pagination")
        if "counts" in data:
            slim_data["counts"] = data.get("counts")
        for key, value in data.items():
            if key not in slim_data and key not in ("items", "pagination", "counts", "total"):
                # Keep summary-style maps without inventing.
                if isinstance(value, (dict, list, str, int, float, bool)) or value is None:
                    slim_data[key] = value
        out["data"] = slim_data
    elif isinstance(data, list):
        out["data"] = [slim_fn(x) for x in data if isinstance(x, dict)]
    elif data is not None:
        out["data"] = slim_fn(data) if isinstance(data, dict) else data
    return out


def _parse_functional(value) -> bool | None:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower().replace("_", "-").replace(" ", "-")
    if text in ("true", "1", "yes", "functional"):
        return True
    if text in ("false", "0", "no", "non-functional", "nonfunctional", "broken"):
        return False
    return None


def _build_status_body(raw: dict, is_functional: bool, reason: str) -> dict:
    """Mirror UPFR buildStatusUpdateBodyFromRaw — preserve fields; only flip status."""
    body = {
        "companyId": raw.get("companyId"),
        "specs": raw.get("specs") if isinstance(raw.get("specs"), dict) else {},
        "isFunctional": bool(is_functional),
        "nonFunctionalReason": "" if is_functional else str(reason or "").strip(),
        "employeeId": raw.get("employeeId") if raw.get("employeeId") is not None else None,
    }
    for key in ("serialNumber", "billSerialNumber", "purchaseDate", "notes"):
        if raw.get(key) not in (None, ""):
            body[key] = raw.get(key)
    if raw.get("name") not in (None, ""):
        body["name"] = raw.get("name")
    return body


def build_device_tools(token: str, session: dict) -> list:
    """Device tools gated by session access when access_loaded is true."""
    client = DeviceClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    def _allowed(module: str, permission: str) -> bool:
        if not access_loaded:
            return True
        return can_access(access, module, permission)

    def _can_view_allocated() -> bool:
        return (not access_loaded) or _allowed("profile", "viewProfile")

    def _can_view_hardware() -> bool:
        return (not access_loaded) or _allowed("adminDeviceHardware", "viewDevices")

    def _can_view_stock() -> bool:
        return (not access_loaded) or _allowed(
            "adminDeviceHardware", "viewDeviceStock"
        )

    def _can_change_status() -> bool:
        return _can_view_hardware()

    def _deny(action: str) -> str:
        return _as_text(
            {
                "success": False,
                "message": (
                    f"You do not have permission to {action}. "
                    "Do not retry this action."
                ),
            }
        )

    def _need_confirm() -> str | None:
        if session.get("allow_write"):
            return None
        return _as_text(
            {
                "success": False,
                "message": (
                    "User has not confirmed yet. "
                    "Show a short confirmation and wait for a clear yes. "
                    "Do not call this write tool again until the user says yes. "
                    "Do not invent success."
                ),
            }
        )

    tools = []

    if _can_view_allocated():

        @tool
        def list_my_allocated_devices() -> str:
            """List devices allocated to the logged-in user's own profile.
            Use for: my devices, allocated devices, devices on my profile.
            Reply only from this tool result. Do not invent devices or Arcbizz numbers.
            Employees without hardware/stock admin flags should use this tool only.
            """
            if access_loaded and not _allowed("profile", "viewProfile"):
                return _deny("view allocated devices")
            try:
                payload = client.list_profile_allocated()
                return _as_text(_slim_list_payload(payload, _slim_allocated_item))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_my_allocated_devices)

    if _can_view_hardware():

        @tool
        def list_device_hardware_summary(employee_id: str = "") -> str:
            """Device & Hardware category counts (admin inventory summary).
            Optional employee_id filters to one employee's hardware (Employee Mongo _id
            from a prior live tool only — never invent).
            Reply only from this tool. Do not invent counts.
            """
            if access_loaded and not _allowed("adminDeviceHardware", "viewDevices"):
                return _deny("view device hardware")
            try:
                payload = client.hardware_summary(employee_id or "")
                return _as_text(_slim_list_payload(payload, _slim_hardware_item))
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def list_device_hardware(
            category: str,
            search: str = "",
            status: str = "",
            page: int = 1,
            limit: int = 20,
            employee_id: str = "",
        ) -> str:
            """List Device & Hardware rows for one category (admin inventory).
            category: cpu, monitor, keyboard, mouse, mouse-pad, headphones, chair,
            pendrive, other-devices (aliases like 'Monitor / Display' OK).
            search: optional text filter.
            status: optional Functional / Non-Functional (maps to isFunctional).
            employee_id: optional Employee Mongo _id filter from a live tool only.
            Use before change_device_hardware_status to get item id + categorySlug.
            Reply only from this tool. Do not invent rows or ids.
            """
            if access_loaded and not _allowed("adminDeviceHardware", "viewDevices"):
                return _deny("view device hardware")
            slug = _normalize_category(category)
            if not slug:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Unknown device category. Use one of: "
                            + ", ".join(CATEGORY_SLUGS)
                        ),
                        "categories": list(CATEGORY_SLUGS),
                    }
                )
            params: dict = {
                "page": max(int(page or 1), 1),
                "limit": min(max(int(limit or 20), 1), 100),
            }
            if search and str(search).strip():
                params["search"] = str(search).strip()
            functional = _parse_functional(status) if str(status or "").strip() else None
            if functional is not None:
                params["isFunctional"] = "true" if functional else "false"
            eid = str(employee_id or "").strip()
            if eid:
                params["employeeId"] = eid
            try:
                payload = client.list_hardware(slug, params=params)
                slim = _slim_list_payload(payload, _slim_hardware_item)
                if isinstance(slim, dict):
                    slim["categorySlug"] = slug
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_device_hardware_item(category: str, item_id: str) -> str:
            """Get one Device & Hardware item by category + id (admin).
            category slug as in list_device_hardware.
            item_id: id/_id from the latest list_device_hardware (never invent).
            Reply only from this tool.
            """
            if access_loaded and not _allowed("adminDeviceHardware", "viewDevices"):
                return _deny("view device hardware")
            slug = _normalize_category(category)
            oid = str(item_id or "").strip()
            if not slug or not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "category and item_id are required from the latest list.",
                    }
                )
            try:
                payload = client.get_hardware_item(slug, oid)
                return _as_text(_slim_list_payload(payload, _slim_hardware_item))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                list_device_hardware_summary,
                list_device_hardware,
                get_device_hardware_item,
            ]
        )

    if _can_view_stock():

        @tool
        def list_device_stock(
            search: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List Device Stock rows (admin stock page — name, Arcbizz number, quantity).
            Call AGAIN for every device-stock / show-stock question in the same chat,
            even if an earlier turn said stock was empty or listed older rows.
            Reply ONLY from this latest tool result (data.items). Never reuse chat history.
            search: optional. Do not invent stock rows.
            Device Stock has no Functional/Non-Functional status.
            """
            if access_loaded and not _allowed(
                "adminDeviceHardware", "viewDeviceStock"
            ):
                return _deny("view device stock")
            params: dict = {
                "page": max(int(page or 1), 1),
                "limit": min(max(int(limit or 20), 1), 100),
            }
            if search and str(search).strip():
                params["search"] = str(search).strip()
            try:
                payload = client.list_stock(params=params)
                slim = _slim_list_payload(payload, _slim_stock_item)
                if isinstance(slim, dict):
                    data = slim.get("data") if isinstance(slim.get("data"), dict) else {}
                    items = data.get("items") if isinstance(data, dict) else None
                    count = len(items) if isinstance(items, list) else 0
                    slim["item_count"] = count
                    slim["freshness"] = (
                        "LIVE_FROM_HRMS — reply only from this result; "
                        "do not reuse an earlier stock list from chat"
                    )
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_device_stock)

    if _can_change_status():

        @tool
        def change_device_hardware_status(
            category: str,
            item_id: str,
            status: str,
            non_functional_reason: str = "",
        ) -> str:
            """Change Device & Hardware status only: Functional <-> Non-Functional.
            Same as HRMS Change Status (not create/edit/delete).
            category + item_id from the latest list_device_hardware / get_device_hardware_item.
            status: Functional or Non-Functional.
            non_functional_reason: required when setting Non-Functional (min 5 chars).
            Requires user confirmation (yes) before calling.
            Never invent item_id. Do not use this to edit specs, employee, or other fields.
            """
            if access_loaded and not _allowed("adminDeviceHardware", "viewDevices"):
                return _deny("change device status")
            blocked = _need_confirm()
            if blocked:
                return blocked
            slug = _normalize_category(category)
            oid = str(item_id or "").strip()
            if not slug or not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "category and item_id are required from the latest "
                            "device hardware list. Never invent an id."
                        ),
                    }
                )
            functional = _parse_functional(status)
            if functional is None:
                return _as_text(
                    {
                        "success": False,
                        "message": "status must be Functional or Non-Functional.",
                    }
                )
            reason = " ".join(str(non_functional_reason or "").split())
            if not functional and len(reason) < 5:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "non_functional_reason is required (min 5 characters) "
                            "when status is Non-Functional."
                        ),
                    }
                )
            try:
                current = client.get_hardware_item(slug, oid)
            except HrmsApiError as exc:
                return _error_text(exc)
            data = _unwrap_data(current)
            raw = data if isinstance(data, dict) else {}
            if not raw or not _item_id(raw):
                return _as_text(
                    {
                        "success": False,
                        "message": "Device not found. Re-list hardware and use a live id.",
                    }
                )
            body = _build_status_body(raw, functional, reason)
            if not body.get("companyId"):
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Device record is missing companyId/Arcbizz No. "
                            "Cannot change status."
                        ),
                    }
                )
            try:
                payload = client.update_hardware_item(slug, oid, body)
                slim = _slim_list_payload(payload, _slim_hardware_item)
                if isinstance(slim, dict):
                    slim["categorySlug"] = slug
                    slim["action"] = "change_status"
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(change_device_hardware_status)

    return tools
