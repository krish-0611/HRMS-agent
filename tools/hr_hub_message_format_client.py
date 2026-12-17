import httpx

from core.config import settings
from tools.leave_client import HrmsApiError


class HrHubMessageFormatClient:
    """HR Hub Message Format — /api/message-formats."""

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
        """GET /api/message-formats"""
        return self._request("GET", "/api/message-formats", params=params)

    def list_categories(self):
        """GET /api/message-formats/categories"""
        return self._request("GET", "/api/message-formats/categories")

    def get_record(self, record_id: str):
        """GET /api/message-formats/:id"""
        rid = str(record_id).strip()
        return self._request("GET", f"/api/message-formats/{rid}")

    def create_record(self, payload: dict):
        """POST /api/message-formats"""
        return self._request("POST", "/api/message-formats", json=payload)

    def update_record(self, record_id: str, payload: dict):
        """PUT /api/message-formats/:id"""
        rid = str(record_id).strip()
        return self._request("PUT", f"/api/message-formats/{rid}", json=payload)

    def delete_record(self, record_id: str):
        """DELETE /api/message-formats/:id (soft delete)"""
        rid = str(record_id).strip()
        return self._request("DELETE", f"/api/message-formats/{rid}")

    def bulk_delete(self, ids: list[str]):
        """POST /api/message-formats/bulk-delete — body { ids }"""
        return self._request(
            "POST",
            "/api/message-formats/bulk-delete",
            json={"ids": ids},
        )
