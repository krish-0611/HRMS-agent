import httpx

from core.config import settings
from tools.leave_client import HrmsApiError

VEHICLE_CARD_TYPES = ("Car", "Bike")
VEHICLE_CARD_STATUSES = ("Active", "Lost", "Archive")


class HrHubVehicleCardsClient:
    """HR Hub Vehicle Cards — /api/vehicle-cards."""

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
        """GET /api/vehicle-cards"""
        return self._request("GET", "/api/vehicle-cards", params=params)

    def list_employees(self):
        """GET /api/vehicle-cards/employees"""
        return self._request("GET", "/api/vehicle-cards/employees")

    def get_own(self):
        """GET /api/vehicle-cards/own"""
        return self._request("GET", "/api/vehicle-cards/own")

    def create_record(self, payload: dict):
        """POST /api/vehicle-cards"""
        return self._request("POST", "/api/vehicle-cards", json=payload)

    def update_record(self, record_id: str, payload: dict):
        """PUT /api/vehicle-cards/:id"""
        rid = str(record_id).strip()
        return self._request("PUT", f"/api/vehicle-cards/{rid}", json=payload)

    def delete_record(self, record_id: str):
        """DELETE /api/vehicle-cards/:id (soft delete)"""
        rid = str(record_id).strip()
        return self._request("DELETE", f"/api/vehicle-cards/{rid}")
