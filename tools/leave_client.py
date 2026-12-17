import httpx

from core.config import settings


class HrmsApiError(Exception):
    def __init__(self, status_code: int, message: str, data=None):
        self.status_code = status_code
        self.message = message
        self.data = data
        super().__init__(message)


class LeaveClient:
    def __init__(self, token: str):
        self.token = token
        self.base_url = settings.HRMS_BASE_URL.rstrip("/")

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def _request(self, method: str, path: str, json: dict | None = None, params: dict | None = None):
        url = f"{self.base_url}{path}"
        with httpx.Client(timeout=30.0) as client:
            response = client.request(
                method,
                url,
                headers=self._headers(),
                json=json,
                params=params,
            )

        try:
            body = response.json()
        except Exception:
            body = {"message": response.text}

        if response.status_code >= 400:
            message = body.get("message") if isinstance(body, dict) else "HRMS request failed"
            raise HrmsApiError(response.status_code, message or "HRMS request failed", body)

        return body

    def get_leave_types(self):
        return self._request("GET", "/api/leave-types")

    def create_leave_type(self, payload: dict):
        """POST /api/leave-types — body: leave_name (required); order/flags optional."""
        return self._request("POST", "/api/leave-types", json=payload)

    def update_leave_type(self, leave_type_id: str, payload: dict):
        """PUT /api/leave-types/:id — BE update currently applies leave_name."""
        return self._request("PUT", f"/api/leave-types/{leave_type_id}", json=payload)

    def delete_leave_type(self, leave_type_id: str):
        """DELETE /api/leave-types/:id — soft delete leave type."""
        return self._request("DELETE", f"/api/leave-types/{leave_type_id}")

    def get_profile(self):
        return self._request("GET", "/api/users/profile")

    def get_user_session(self):
        """Current login roleKey / roleId (and access)."""
        return self._request("GET", "/api/users/session")

    def get_shift_options(self):
        return self._request("GET", "/api/shifts/options")

    def list_my_leaves(self, user_id: str, params: dict | None = None):
        return self._request("GET", f"/api/leave/{user_id}", params=params)

    def list_leave_requests(self, params: dict | None = None):
        """Admin/team leave list — GET /api/leave (permission-gated on BE)."""
        return self._request("GET", "/api/leave", params=params)

    def apply_leave(self, payload: dict):
        return self._request("POST", "/api/leave", json=payload)

    def update_leave(self, leave_id: str, payload: dict):
        return self._request("PUT", f"/api/leave/{leave_id}", json=payload)

    def update_leave_status(self, leave_id: str, payload: dict):
        """Approve / reject / etc. — PUT /api/leave/:id/status."""
        return self._request("PUT", f"/api/leave/{leave_id}/status", json=payload)

    def cancel_leave(self, leave_id: str):
        return self._request("PUT", f"/api/leave/{leave_id}/cancel")

    def delete_leave(self, leave_id: str):
        """Hard/soft delete leave — DELETE /api/leave/:id."""
        return self._request("DELETE", f"/api/leave/{leave_id}")

    def bulk_delete_leaves(self, ids: list[str]):
        """POST /api/leave/bulk-delete — body { ids: [...] } soft delete."""
        return self._request("POST", "/api/leave/bulk-delete", json={"ids": ids})

    def list_employees(self, params: dict | None = None):
        """GET /api/employees — resolve User id for admin apply-for-other."""
        return self._request("GET", "/api/employees", params=params)

    def get_employee(self, employee_id: str):
        """GET /api/employees/:id — load shift for admin apply-for-other clocks."""
        return self._request("GET", f"/api/employees/{employee_id}")