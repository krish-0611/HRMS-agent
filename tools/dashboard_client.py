import httpx

from core.config import settings
from tools.leave_client import HrmsApiError


class DashboardClient:
    """HRMS Dashboard read APIs (layout cards data). No clock/layout writes."""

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

    def upcoming_birthdays(self, params: dict | None = None):
        """GET /api/dashboard/upcoming-birthdays"""
        return self._request("GET", "/api/dashboard/upcoming-birthdays", params=params)

    def employees_on_leave(self, params: dict | None = None):
        """GET /api/dashboard/employees-on-leave"""
        return self._request("GET", "/api/dashboard/employees-on-leave", params=params)

    def list_job_applications(self, params: dict | None = None):
        """GET /api/job-applications — Dashboard Recent Interviews source."""
        return self._request("GET", "/api/job-applications", params=params)

    def list_slack_ids(self, params: dict | None = None):
        """GET /api/hub/slack-ids"""
        return self._request("GET", "/api/hub/slack-ids", params=params)
