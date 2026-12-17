import httpx

from core.config import settings
from tools.leave_client import HrmsApiError


class HrHubUpcomingBirthdaysClient:
    """HR Hub Upcoming Birthdays — GET /api/upcoming-birthdays."""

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

    def list_records(self, params: dict | None = None):
        """GET /api/upcoming-birthdays"""
        url = f"{self.base_url}/api/upcoming-birthdays"
        with httpx.Client(timeout=30.0) as client:
            response = client.request(
                "GET",
                url,
                headers=self._headers(),
                params=params,
            )
        return self._parse(response)
