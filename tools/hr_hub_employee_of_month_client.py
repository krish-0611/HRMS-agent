import httpx

from core.config import settings
from tools.leave_client import HrmsApiError

MONTH_NAMES = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


class HrHubEmployeeOfMonthClient:
    """HR Hub Employee of the Month — /api/employees/employee-of-month."""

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
        """GET /api/employees/employee-of-month"""
        return self._request("GET", "/api/employees/employee-of-month", params=params)

    def get_by_employee(self, employee_id: str):
        """GET /api/employees/employee-of-month/:employeeId"""
        eid = str(employee_id).strip()
        return self._request("GET", f"/api/employees/employee-of-month/{eid}")

    def create_record(self, payload: dict):
        """POST /api/employees/employee-of-month"""
        return self._request("POST", "/api/employees/employee-of-month", json=payload)

    def update_record(self, record_id: str, payload: dict):
        """PUT /api/employees/employee-of-month/:id"""
        rid = str(record_id).strip()
        return self._request(
            "PUT",
            f"/api/employees/employee-of-month/{rid}",
            json=payload,
        )

    def delete_record(self, record_id: str):
        """DELETE /api/employees/employee-of-month/:id"""
        rid = str(record_id).strip()
        return self._request("DELETE", f"/api/employees/employee-of-month/{rid}")

    def bulk_delete(self, ids: list[str]):
        """DELETE /api/employees/employee-of-month/bulk — body { ids }"""
        return self._request(
            "DELETE",
            "/api/employees/employee-of-month/bulk",
            json={"ids": ids},
        )

    def list_employees_for_eom(self, params: dict | None = None):
        """GET /api/employees — Name picker (Employee Mongo _id)."""
        return self._request("GET", "/api/employees", params=params)
