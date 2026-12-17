import httpx

from core.config import settings
from tools.leave_client import HrmsApiError


class DeviceClient:
    """HRMS Device Stock + Device & Hardware APIs (JSON). Agent: read + status only."""

    def __init__(self, token: str):
        self.token = token
        self.base_url = settings.HRMS_BASE_URL.rstrip("/")

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def _parse(self, response: httpx.Response):
        try:
            body = response.json()
        except Exception:
            body = {"message": response.text}

        if response.status_code >= 400:
            message = body.get("message") if isinstance(body, dict) else "HRMS request failed"
            raise HrmsApiError(response.status_code, message or "HRMS request failed", body)

        return body

    def _request(
        self,
        method: str,
        path: str,
        json: dict | None = None,
        params: dict | None = None,
    ):
        url = f"{self.base_url}{path}"
        with httpx.Client(timeout=30.0) as client:
            response = client.request(
                method,
                url,
                headers=self._headers(),
                json=json,
                params=params,
            )
        return self._parse(response)

    def list_profile_allocated(self):
        """GET /api/users/profile/device-hardware — own allocated devices."""
        return self._request("GET", "/api/users/profile/device-hardware")

    def hardware_summary(self, employee_id: str = ""):
        """GET /api/device-hardware/summary — optional ?employeeId=."""
        params = {}
        eid = str(employee_id or "").strip()
        if eid:
            params["employeeId"] = eid
        return self._request(
            "GET",
            "/api/device-hardware/summary",
            params=params or None,
        )

    def list_hardware(self, category_slug: str, params: dict | None = None):
        """GET /api/device-hardware/:categorySlug"""
        slug = str(category_slug or "").strip().strip("/")
        return self._request(
            "GET",
            f"/api/device-hardware/{slug}",
            params=params,
        )

    def get_hardware_item(self, category_slug: str, item_id: str):
        """GET /api/device-hardware/:categorySlug/:itemId"""
        slug = str(category_slug or "").strip().strip("/")
        oid = str(item_id or "").strip()
        return self._request("GET", f"/api/device-hardware/{slug}/{oid}")

    def update_hardware_item(self, category_slug: str, item_id: str, body: dict):
        """PUT /api/device-hardware/:categorySlug/:itemId — used for Change Status only."""
        slug = str(category_slug or "").strip().strip("/")
        oid = str(item_id or "").strip()
        return self._request(
            "PUT",
            f"/api/device-hardware/{slug}/{oid}",
            json=body or {},
        )

    def list_stock(self, params: dict | None = None):
        """GET /api/device-stock"""
        return self._request("GET", "/api/device-stock", params=params)
