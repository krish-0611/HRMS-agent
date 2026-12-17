import httpx

from core.config import settings
from tools.leave_client import HrmsApiError


class HolidayClient:
    """HRMS Holiday APIs (view + admin write). Image upload not used by agent."""

    def __init__(self, token: str):
        self.token = token
        self.base_url = settings.HRMS_BASE_URL.rstrip("/")

    def _auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def _json_headers(self) -> dict:
        return {
            **self._auth_headers(),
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

    def _request(self, method: str, path: str, params: dict | None = None):
        url = f"{self.base_url}{path}"
        with httpx.Client(timeout=30.0) as client:
            response = client.request(
                method,
                url,
                headers=self._json_headers(),
                params=params,
            )
        return self._parse(response)

    def _request_form(self, method: str, path: str, form: dict):
        """POST/PUT as multipart form fields (BE uses multer; no image from agent)."""
        url = f"{self.base_url}{path}"
        # httpx sets multipart Content-Type; do not force application/json
        data = {k: str(v) for k, v in form.items() if v is not None and str(v) != ""}
        with httpx.Client(timeout=30.0) as client:
            response = client.request(
                method,
                url,
                headers=self._auth_headers(),
                data=data,
            )
        return self._parse(response)

    def list_upcoming(self):
        """GET /api/holiday/upcoming — next ~30 days."""
        return self._request("GET", "/api/holiday/upcoming")

    def list_by_year(self, year: int, search: str = ""):
        """GET /api/holiday/:year?search="""
        params = {}
        if search and str(search).strip():
            params["search"] = str(search).strip()
        return self._request("GET", f"/api/holiday/{int(year)}", params=params or None)

    def create_holiday(self, name: str, date: str, year: int):
        """POST /api/holiday — form: name, date (YYYY-MM-DD), year."""
        return self._request_form(
            "POST",
            "/api/holiday",
            {"name": name, "date": date, "year": int(year)},
        )

    def update_holiday(self, holiday_id: str, name: str, date: str, year: int):
        """PUT /api/holiday/:id — form includes _id (Joi required)."""
        return self._request_form(
            "PUT",
            f"/api/holiday/{holiday_id}",
            {
                "_id": holiday_id,
                "name": name,
                "date": date,
                "year": int(year),
            },
        )

    def delete_holiday(self, holiday_id: str):
        """DELETE /api/holiday/:id — soft delete."""
        return self._request("DELETE", f"/api/holiday/{holiday_id}")