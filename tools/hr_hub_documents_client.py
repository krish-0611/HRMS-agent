import httpx

from core.config import settings
from tools.leave_client import HrmsApiError

# Keep in sync with UPFR-HRMS-BE utils/companyDocumentKinds.js
COMPANY_DOCUMENT_KINDS = [
    "Agreement",
    "Welcome letter",
    "NDA",
    "Increment Letter",
    "Offer letter",
    "Internship Certificate",
    "Salary Hold Clause",
    "Probation confirmation letter",
    "Experience letter",
    "Relieving letter",
    "Exit Clearance & Confidentiality Declaration",
    "Other",
]

DOCUMENT_MEDIUMS = ("Soft", "Physical", "Both")


class HrHubDocumentsClient:
    """HR Hub company registry documents — /api/company-registry-documents."""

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

    def list_documents(self, params: dict | None = None):
        """GET /api/company-registry-documents"""
        return self._request("GET", "/api/company-registry-documents", params=params)

    def get_document(self, doc_id: str):
        """GET /api/company-registry-documents/:id"""
        return self._request(
            "GET", f"/api/company-registry-documents/{str(doc_id).strip()}"
        )

    def create_document(self, payload: dict):
        """POST /api/company-registry-documents"""
        return self._request("POST", "/api/company-registry-documents", json=payload)

    def update_document(self, doc_id: str, payload: dict):
        """PUT /api/company-registry-documents/:id"""
        return self._request(
            "PUT",
            f"/api/company-registry-documents/{str(doc_id).strip()}",
            json=payload,
        )

    def delete_document(self, doc_id: str):
        """DELETE /api/company-registry-documents/:id"""
        return self._request(
            "DELETE", f"/api/company-registry-documents/{str(doc_id).strip()}"
        )

    def bulk_delete(self, ids: list[str]):
        """POST /api/company-registry-documents/bulk-delete — body { ids }"""
        return self._request(
            "POST",
            "/api/company-registry-documents/bulk-delete",
            json={"ids": ids},
        )

    def list_employees_for_documents(self, params: dict | None = None):
        """GET /api/employees — Name picker (Employee Mongo _id)."""
        return self._request("GET", "/api/employees", params=params)
