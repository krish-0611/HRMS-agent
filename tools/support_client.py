import httpx

from core.config import settings
from tools.leave_client import HrmsApiError


class SupportClient:
    """HRMS Support Ticket APIs (employee + admin). JSON body (not multipart)."""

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

    def list_active_categories(self):
        """GET /api/support-ticket-categories/active"""
        return self._request("GET", "/api/support-ticket-categories/active")

    def list_admin_categories(self):
        """GET /api/support-ticket-categories/admin"""
        return self._request("GET", "/api/support-ticket-categories/admin")

    def create_category(self, payload: dict):
        """POST /api/support-ticket-categories"""
        return self._request("POST", "/api/support-ticket-categories", json=payload)

    def update_category(self, category_id: str, payload: dict):
        """PATCH /api/support-ticket-categories/:id"""
        return self._request(
            "PATCH",
            f"/api/support-ticket-categories/{category_id}",
            json=payload,
        )

    def delete_category(self, category_id: str):
        """DELETE /api/support-ticket-categories/:id"""
        return self._request("DELETE", f"/api/support-ticket-categories/{category_id}")

    def create_subcategory(self, category_id: str, payload: dict):
        """POST /api/support-ticket-categories/:id/subcategories"""
        return self._request(
            "POST",
            f"/api/support-ticket-categories/{category_id}/subcategories",
            json=payload,
        )

    def update_subcategory(self, subcategory_id: str, payload: dict):
        """PATCH /api/support-ticket-categories/subcategories/:id"""
        return self._request(
            "PATCH",
            f"/api/support-ticket-categories/subcategories/{subcategory_id}",
            json=payload,
        )

    def delete_subcategory(self, subcategory_id: str):
        """DELETE /api/support-ticket-categories/subcategories/:id"""
        return self._request(
            "DELETE",
            f"/api/support-ticket-categories/subcategories/{subcategory_id}",
        )

    def get_admin_stats(self):
        """GET /api/support-tickets/admin/stats"""
        return self._request("GET", "/api/support-tickets/admin/stats")

    def list_my_tickets(self, params: dict | None = None):
        """GET /api/support-tickets/my"""
        return self._request("GET", "/api/support-tickets/my", params=params)

    def list_admin_tickets(self, params: dict | None = None):
        """GET /api/support-tickets/admin/list"""
        return self._request("GET", "/api/support-tickets/admin/list", params=params)

    def get_ticket(self, ticket_id: str):
        """GET /api/support-tickets/:id"""
        return self._request("GET", f"/api/support-tickets/{ticket_id}")

    def create_ticket(self, payload: dict):
        """POST /api/support-tickets — optional created_by (User Mongo _id) for on-behalf."""
        return self._request("POST", "/api/support-tickets", json=payload)

    def list_employees(self, params: dict | None = None):
        """GET /api/employees — search employees (name/email/code). Paginate when page/limit set."""
        return self._request("GET", "/api/employees", params=params)

    def update_status(self, ticket_id: str, status: str):
        """PATCH /api/support-tickets/:id/status"""
        return self._request(
            "PATCH",
            f"/api/support-tickets/{ticket_id}/status",
            json={"status": status},
        )

    def update_meta(self, ticket_id: str, payload: dict):
        """PATCH /api/support-tickets/:id/meta"""
        return self._request(
            "PATCH",
            f"/api/support-tickets/{ticket_id}/meta",
            json=payload,
        )

    def add_note(self, ticket_id: str, note: str):
        """POST /api/support-tickets/:id/notes"""
        return self._request(
            "POST",
            f"/api/support-tickets/{ticket_id}/notes",
            json={"note": note},
        )

    def delete_ticket(self, ticket_id: str):
        """DELETE /api/support-tickets/:id — HRMS UI Cancel uses this same delete."""
        return self._request("DELETE", f"/api/support-tickets/{ticket_id}")

    def bulk_delete_tickets(self, ids: list[str]):
        """POST /api/support-tickets/bulk-delete — body { ids: [...] } soft delete.
        Requires adminSupport.deleteAllRecords (same as UI Delete All).
        """
        return self._request(
            "POST",
            "/api/support-tickets/bulk-delete",
            json={"ids": ids},
        )