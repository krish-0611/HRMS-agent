import httpx

from core.config import settings
from tools.leave_client import HrmsApiError


class AttendanceClient:
    """HRMS Attendance APIs (employee + admin). JSON body. Clock + logs + report/edit requests."""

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

    def create_action(self, payload: dict):
        """POST /api/attendance/create — type work|break|clockout (+ late/early reasons)."""
        return self._request("POST", "/api/attendance/create", json=payload)

    def get_today(self, params: dict | None = None):
        """GET /api/attendance/today — requires user_id query."""
        return self._request("GET", "/api/attendance/today", params=params)

    def list_attendance(self, params: dict | None = None):
        """GET /api/attendance/attendance — user_id + optional date range/status."""
        return self._request("GET", "/api/attendance/attendance", params=params)

    def list_all_users(self, params: dict | None = None):
        """GET /api/attendance/all-users — team/admin attendance grid."""
        return self._request("GET", "/api/attendance/all-users", params=params)

    def list_my_report_requests(self, params: dict | None = None):
        """GET /api/attendance-report-requests/me"""
        return self._request("GET", "/api/attendance-report-requests/me", params=params)

    def create_report_request(self, payload: dict):
        """POST /api/attendance-report-requests"""
        return self._request("POST", "/api/attendance-report-requests", json=payload)

    def create_admin_report_request(self, payload: dict):
        """POST /api/attendance-report-requests/admin — Add Attendance for an employee."""
        return self._request(
            "POST", "/api/attendance-report-requests/admin", json=payload
        )

    def get_admin_day_context(self, params: dict | None = None):
        """GET /api/attendance-report-requests/admin/day-context — employee + date snapshot."""
        return self._request(
            "GET",
            "/api/attendance-report-requests/admin/day-context",
            params=params,
        )

    def list_employees(self, params: dict | None = None):
        """GET /api/employees — resolve Employee _id for admin Add Attendance."""
        return self._request("GET", "/api/employees", params=params)

    def list_admin_report_requests(self, params: dict | None = None):
        """GET /api/attendance-report-requests/admin"""
        return self._request(
            "GET", "/api/attendance-report-requests/admin", params=params
        )

    def get_admin_report_request(self, request_id: str):
        """GET /api/attendance-report-requests/admin/:id — detail for approve entries."""
        return self._request(
            "GET", f"/api/attendance-report-requests/admin/{request_id}"
        )

    def update_report_request_status(self, request_id: str, payload: dict):
        """PATCH /api/attendance-report-requests/:id/status — approve/reject."""
        return self._request(
            "PATCH",
            f"/api/attendance-report-requests/{request_id}/status",
            json=payload,
        )

    def delete_admin_report_request(self, request_id: str):
        """DELETE /api/attendance-report-requests/admin/:id — Approvals row delete.
        Pending/rejected: hard delete. Approved: revoke path (BE marks rejected).
        """
        return self._request(
            "DELETE", f"/api/attendance-report-requests/admin/{request_id}"
        )

    def bulk_delete_admin_report_requests(self, ids: list[str]):
        """POST /api/attendance-report-requests/admin/bulk-delete — body { ids }."""
        return self._request(
            "POST",
            "/api/attendance-report-requests/admin/bulk-delete",
            json={"ids": ids},
        )

    def get_criteria(self, params: dict | None = None):
        """GET /api/attendance/criteria — month=YYYY-MM."""
        return self._request("GET", "/api/attendance/criteria", params=params)

    def analytics_dashboard(self, params: dict | None = None):
        """GET /api/attendance/analytics-dashboard — monthly KPIs."""
        return self._request(
            "GET", "/api/attendance/analytics-dashboard", params=params
        )

    def analytics_daily_attendance(self, params: dict | None = None):
        """GET /api/attendance/analytics-daily-attendance — month=YYYY-MM."""
        return self._request(
            "GET", "/api/attendance/analytics-daily-attendance", params=params
        )

    def analytics_daily_time_exceptions(self, params: dict | None = None):
        """GET /api/attendance/analytics-daily-time-exceptions — month=YYYY-MM."""
        return self._request(
            "GET",
            "/api/attendance/analytics-daily-time-exceptions",
            params=params,
        )

    def admin_update_attendance(self, attendance_id: str, payload: dict):
        """PUT /api/attendance/admin/:attendanceId — admin direct day edit."""
        return self._request(
            "PUT",
            f"/api/attendance/admin/{attendance_id}",
            json=payload,
        )

    def admin_delete_attendance(self, attendance_id: str):
        """DELETE /api/attendance/admin/:attendanceId — admin delete day record."""
        return self._request(
            "DELETE", f"/api/attendance/admin/{attendance_id}"
        )
