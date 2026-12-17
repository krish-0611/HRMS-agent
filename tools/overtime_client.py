import httpx

from core.config import settings
from tools.leave_client import HrmsApiError


class OvertimeClient:
    """HRMS Overtime APIs (employee + admin). JSON body. CRUD + analytics + bulk delete."""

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

    def list_by_user(self, user_id: str, params: dict | None = None):
        """GET /api/overtime/:userId — path userId is User Mongo _id (not Employee)."""
        return self._request("GET", f"/api/overtime/{user_id}", params=params)

    def list_all(self, params: dict | None = None):
        """GET /api/overtime — admin/team list (+ optional include_counts)."""
        return self._request("GET", "/api/overtime", params=params)

    def create(self, payload: dict):
        """POST /api/overtime — creates pending OT."""
        return self._request("POST", "/api/overtime", json=payload)

    def create_admin_approved(self, payload: dict):
        """POST /api/overtime/admin-approved — create already-approved OT."""
        return self._request("POST", "/api/overtime/admin-approved", json=payload)

    def update(self, overtime_id: str, payload: dict):
        """PUT /api/overtime/:id"""
        return self._request("PUT", f"/api/overtime/{overtime_id}", json=payload)

    def update_status(self, overtime_id: str, payload: dict):
        """PUT /api/overtime/:id/status"""
        return self._request("PUT", f"/api/overtime/{overtime_id}/status", json=payload)

    def delete(self, overtime_id: str):
        """DELETE /api/overtime/:id — soft delete."""
        return self._request("DELETE", f"/api/overtime/{overtime_id}")

    def bulk_delete(self, ids: list[str]):
        """POST /api/overtime/bulk-delete — body { ids: [...] } soft delete."""
        return self._request("POST", "/api/overtime/bulk-delete", json={"ids": ids})

    def analytics_dashboard(self, params: dict | None = None):
        """GET /api/overtime/analytics-dashboard — year + optional month."""
        return self._request("GET", "/api/overtime/analytics-dashboard", params=params)

    def analytics_hours_by_month(self, params: dict | None = None):
        """GET /api/overtime/analytics/hours-by-month — year."""
        return self._request(
            "GET", "/api/overtime/analytics/hours-by-month", params=params
        )

    def analytics_hours_by_department(self, params: dict | None = None):
        """GET /api/overtime/analytics/hours-by-department — year + optional month."""
        return self._request(
            "GET", "/api/overtime/analytics/hours-by-department", params=params
        )

    def analytics_top_employees(self, params: dict | None = None):
        """GET /api/overtime/analytics/top-employees — year + optional month."""
        return self._request(
            "GET", "/api/overtime/analytics/top-employees", params=params
        )

    def list_employees(self, params: dict | None = None):
        """GET /api/employees — resolve User id for admin-approved create."""
        return self._request("GET", "/api/employees", params=params)
