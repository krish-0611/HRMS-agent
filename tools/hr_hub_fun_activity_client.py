import httpx

from core.config import settings
from tools.leave_client import HrmsApiError

# Keep in sync with UPFR-HRMS-BE funActivityValidationSchema.js
FUN_ACTIVITY_TYPES = (
    "Festival",
    "Game",
    "Trip",
    "Outing",
    "Presentation",
    "Party",
    "Other",
)
FUN_ACTIVITY_DAYS = ("Saturday", "Festival", "Other")
FUN_TRIP_DURATION_TYPES = ("oneDay", "multipleDay")


class HrHubFunActivityClient:
    """HR Hub Fun Activity — /api/fun-activity."""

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

    def list_records(self, params: dict | None = None):
        """GET /api/fun-activity"""
        return self._request("GET", "/api/fun-activity", params=params)

    def get_record(self, record_id: str):
        """GET /api/fun-activity/:id"""
        rid = str(record_id).strip()
        return self._request("GET", f"/api/fun-activity/{rid}")

    def create_record(self, payload: dict):
        """POST /api/fun-activity"""
        return self._request("POST", "/api/fun-activity", json=payload)

    def update_record(self, record_id: str, payload: dict):
        """PUT /api/fun-activity/:id"""
        rid = str(record_id).strip()
        return self._request("PUT", f"/api/fun-activity/{rid}", json=payload)

    def delete_record(self, record_id: str):
        """DELETE /api/fun-activity/:id"""
        rid = str(record_id).strip()
        return self._request("DELETE", f"/api/fun-activity/{rid}")

    def bulk_delete(self, ids: list[str]):
        """DELETE /api/fun-activity/bulk — body { ids }"""
        return self._request(
            "DELETE",
            "/api/fun-activity/bulk",
            json={"ids": ids},
        )
