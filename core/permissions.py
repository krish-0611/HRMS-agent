"""HRMS session access helpers (leave + holiday + support + overtime + attendance + device + dashboard)."""

def can_access(access: dict | None, module: str, permission: str) -> bool:
    if not isinstance(access, dict):
        return False
    module_access = access.get(module)
    if not isinstance(module_access, dict):
        return False
    return bool(module_access.get(permission))


def can_any(access: dict | None, checks: list[tuple[str, str]]) -> bool:
    return any(can_access(access, module, permission) for module, permission in checks)


def leave_capabilities(access: dict | None) -> dict[str, bool]:
    """Flags from access only — no roleKey hardcoding."""
    return {
        "view_own": can_access(access, "employeeLeave", "viewOwnLeave"),
        "apply": can_access(access, "employeeLeave", "createLeaveRequest"),
        "update_own": can_access(access, "employeeLeave", "updateOwnLeave"),
        "cancel_own": can_access(access, "employeeLeave", "cancelOwnLeave"),
        # BE DELETE /api/leave/:id — employee updateOwnLeave or admin updateLeaveBalance
        "delete_own": can_any(
            access,
            [
                ("employeeLeave", "updateOwnLeave"),
                ("adminLeave", "updateLeaveBalance"),
            ],
        ),
        # Admin-style delete of any employee's leave (any status) — session flag only.
        "delete_others": can_access(access, "adminLeave", "updateLeaveBalance"),
        "view_leave_types": can_any(
            access,
            [
                ("employeeLeave", "createLeaveRequest"),
                ("employeeLeave", "updateOwnLeave"),
                ("leaveType", "viewLeaveType"),
                ("adminLeave", "viewLeaveRequests"),
            ],
        ),
        "add_leave_type": can_access(access, "leaveType", "addLeaveType"),
        "update_leave_type": can_access(access, "leaveType", "updateLeaveType"),
        "delete_leave_type": can_access(access, "leaveType", "deleteLeaveType"),
        "view_leave_requests": can_access(access, "adminLeave", "viewLeaveRequests"),
        "approve_leave": can_access(access, "adminLeave", "approveLeave"),
        # Admin Add Leave for another employee (HRMS AdminLeave + Add).
        "apply_for_other": can_access(access, "adminLeave", "createLeavePolicy"),
        # Leave table Delete All — same anyOf as BE /api/leave/bulk-delete.
        "bulk_delete": can_any(
            access,
            [
                ("adminLeave", "deleteAllRecords"),
                ("employeeLeave", "deleteAllRecords"),
                ("adminLeave", "updateLeaveBalance"),
                ("employeeLeave", "updateOwnLeave"),
            ],
        ),
    }

def holiday_capabilities(access: dict | None) -> dict[str, bool]:
    """Holiday flags from access only — no roleKey hardcoding."""
    return {
        "view": can_any(
            access,
            [
                ("employeeHoliday", "viewHolidays"),
                ("adminHoliday", "viewHoliday"),
            ],
        ),
        "add": can_access(access, "adminHoliday", "addHoliday"),
        "update": can_access(access, "adminHoliday", "updateHoliday"),
        "delete": can_access(access, "adminHoliday", "deleteHoliday"),
        "export": can_access(access, "adminHoliday", "exportTableRecords"),
        "bulk_delete": can_access(access, "adminHoliday", "deleteAllRecords"),
    }


def support_capabilities(access: dict | None) -> dict[str, bool]:
    """Support flags from access only — no roleKey hardcoding."""
    view_admin = can_access(access, "adminSupport", "viewAdminTickets")
    return {
        "view_own": can_access(access, "employeeSupport", "viewTickets"),
        "create": can_any(
            access,
            [
                ("employeeSupport", "createTicket"),
                ("adminSupport", "viewAdminTickets"),
            ],
        ),
        "view_admin": view_admin,
        # BE: on-behalf create uses created_by + adminSupport.viewAdminTickets
        "create_for_other": view_admin,
        "update_status": can_access(access, "adminSupport", "updateTicketStatus"),
        "update_meta": can_access(access, "adminSupport", "updateTicketMeta"),
        "delete": can_access(access, "adminSupport", "deleteTicket"),
        # Admin Support table Delete All — same as BE POST /api/support-tickets/bulk-delete.
        "bulk_delete": can_access(access, "adminSupport", "deleteAllRecords"),
        "manage_categories": can_access(access, "adminSupport", "manageCategories"),
    }


def overtime_capabilities(access: dict | None) -> dict[str, bool]:
    """Overtime flags from access only — no roleKey hardcoding."""
    return {
        "view_own": can_any(
            access,
            [
                ("employeeOvertime", "viewOvertimeLogs"),
                ("adminOvertime", "viewOvertimeLogs"),
            ],
        ),
        "view_team": can_access(access, "adminOvertime", "viewOvertimeLogs"),
        "submit": can_any(
            access,
            [
                ("employeeOvertime", "submitOvertime"),
                ("adminOvertime", "approveOvertime"),
            ],
        ),
        # BE updateOwnOvertime (employee pending own) / updateOvertimeRates (admin edit OT)
        "update": can_any(
            access,
            [
                ("employeeOvertime", "updateOwnOvertime"),
                ("adminOvertime", "updateOvertimeRates"),
            ],
        ),
        "delete": can_any(
            access,
            [
                ("employeeOvertime", "updateOwnOvertime"),
                ("adminOvertime", "deleteOvertime"),
            ],
        ),
        "approve": can_access(access, "adminOvertime", "approveOvertime"),
        # updateOvertimeRates gates admin field edit — NOT payroll pay rates
        "admin_update": can_access(access, "adminOvertime", "updateOvertimeRates"),
        "admin_delete": can_access(access, "adminOvertime", "deleteOvertime"),
        "view_analytics": can_access(
            access, "adminOvertime", "viewOvertimeAnalytics"
        ),
        # Route anyOf: deleteAllRecords | deleteOvertime | updateOwnOvertime
        "bulk_delete": can_any(
            access,
            [
                ("adminOvertime", "deleteAllRecords"),
                ("employeeOvertime", "deleteAllRecords"),
                ("adminOvertime", "deleteOvertime"),
                ("employeeOvertime", "updateOwnOvertime"),
            ],
        ),
    }


def attendance_capabilities(access: dict | None) -> dict[str, bool]:
    """Attendance flags from access only — no roleKey hardcoding."""
    return {
        "view_own": can_any(
            access,
            [
                ("attendance", "viewAttendanceLog"),
                ("adminAttendance", "viewAttendanceLog"),
            ],
        ),
        "mark": can_any(
            access,
            [
                ("attendance", "markAttendance"),
                ("adminAttendance", "markAttendance"),
            ],
        ),
        "view_team": can_any(
            access,
            [
                ("adminAttendance", "viewAttendanceLog"),
                ("dashboard", "viewTeamAttendance"),
            ],
        ),
        "view_own_reports": can_any(
            access,
            [
                ("attendance", "viewOwnReportRequests"),
                ("attendance", "submitReportRequest"),
            ],
        ),
        "submit_report": can_access(access, "attendance", "submitReportRequest"),
        "view_approvals": can_any(
            access,
            [
                ("adminAttendanceReport", "viewAttendanceApprovals"),
                ("adminAttendanceReport", "viewAttendanceAnalytics"),
            ],
        ),
        "manage_approvals": can_access(
            access, "adminAttendanceReport", "manageAttendanceApprovals"
        ),
        # Same HRMS flag as Approvals "+ Add Attendance" (manageAttendanceApprovals).
        "admin_create_report": can_access(
            access, "adminAttendanceReport", "manageAttendanceApprovals"
        ),
        # Approvals single-row delete (pending/rejected; approved → revoke).
        "delete_approval": can_access(
            access, "adminAttendanceReport", "manageAttendanceApprovals"
        ),
        # Approvals UI "Delete All" — adminAttendanceReport.deleteAllRecords.
        "bulk_delete_approvals": can_access(
            access, "adminAttendanceReport", "deleteAllRecords"
        ),
        "view_criteria": can_access(
            access, "adminAttendanceReport", "viewAttendanceCriteria"
        ),
        "view_analytics": can_access(
            access, "adminAttendanceReport", "viewAttendanceAnalytics"
        ),
        "admin_update": can_access(access, "adminAttendance", "updateShift"),
        "admin_delete": can_access(access, "adminAttendance", "regularizeEntry"),
    }


def device_capabilities(access: dict | None) -> dict[str, bool]:
    """Device flags from access only — no roleKey hardcoding.

    Matches UPFR: adminDeviceHardware.viewDevices / viewDeviceStock;
    profile.viewProfile for own allocated devices. Change Status uses viewDevices
    (no separate changeStatus flag in HRMS).
    """
    return {
        "view_own_allocated": can_access(access, "profile", "viewProfile"),
        "view_hardware": can_access(access, "adminDeviceHardware", "viewDevices"),
        "view_stock": can_access(access, "adminDeviceHardware", "viewDeviceStock"),
        # Same gate as UI Change Status (viewDevices).
        "change_status": can_access(access, "adminDeviceHardware", "viewDevices"),
    }


def hr_hub_documents_capabilities(access: dict | None) -> dict[str, bool]:
    """HR Hub Documents flags — match BE company-registry-documents routes."""
    view = can_any(
        access,
        [
            ("documents", "viewDocuments"),
            ("adminPayroll", "viewPayroll"),
        ],
    )
    manage = can_any(
        access,
        [
            ("documents", "manageCompanyDocuments"),
            ("adminPayroll", "viewPayroll"),
        ],
    )
    return {
        "view": view,
        "manage": manage,
        "bulk_delete": can_access(access, "documents", "deleteAllRecords"),
        "export": can_access(access, "documents", "exportTableRecords"),
    }


def hr_hub_employee_of_month_capabilities(access: dict | None) -> dict[str, bool]:
    """HR Hub Employee of Month flags — match BE employee-of-month routes.

    BE uses viewEmployeeOfMonth for list + create + update + single delete.
    Bulk delete uses deleteAllRecords; CSV export uses exportTableRecords.
    """
    view = can_access(access, "employeeOfMonth", "viewEmployeeOfMonth")
    return {
        "view": view,
        # Same gate as create/update/single-delete on BE routes.
        "manage": view,
        "bulk_delete": can_access(access, "employeeOfMonth", "deleteAllRecords"),
        "export": can_access(access, "employeeOfMonth", "exportTableRecords"),
    }


def hr_hub_fun_activity_capabilities(access: dict | None) -> dict[str, bool]:
    """HR Hub Fun Activity flags — match BE /api/fun-activity routes.

    BE uses viewFunActivity for list + create + update + single delete.
    Bulk delete uses deleteAllRecords; CSV export uses exportTableRecords.
    """
    view = can_access(access, "funActivity", "viewFunActivity")
    return {
        "view": view,
        "manage": view,
        "bulk_delete": can_access(access, "funActivity", "deleteAllRecords"),
        "export": can_access(access, "funActivity", "exportTableRecords"),
    }


def hr_hub_message_format_capabilities(access: dict | None) -> dict[str, bool]:
    """HR Hub Message Format flags — match BE /api/message-formats routes.

    BE uses viewMessageFormats for list + create + update + single delete + reorder.
    Bulk delete uses deleteAllRecords.
    """
    view = can_access(access, "messageFormat", "viewMessageFormats")
    return {
        "view": view,
        "manage": view,
        "bulk_delete": can_access(access, "messageFormat", "deleteAllRecords"),
    }


def hr_hub_vehicle_cards_capabilities(access: dict | None) -> dict[str, bool]:
    """HR Hub Vehicle Cards flags — match BE /api/vehicle-cards routes.

    BE uses manageVehicleCards for list-all + employees + create + update + single delete.
    GET /own (Profile Other) is auth-only — view_own is always available when logged in.
    Export uses exportTableRecords. There is no deleteAllRecords / bulk delete.
    """
    manage = can_access(access, "vehicleCard", "manageVehicleCards")
    return {
        "view": manage,
        "manage": manage,
        "view_own": True,
        "export": can_access(access, "vehicleCard", "exportTableRecords"),
        "bulk_delete": False,
    }


def hr_hub_upcoming_birthdays_capabilities(access: dict | None) -> dict[str, bool]:
    """HR Hub Upcoming Birthdays — GET /api/upcoming-birthdays (read-only page)."""
    view = can_access(access, "upcomingBirthdays", "viewUpcomingBirthdaysPage")
    return {
        "view": view,
        "manage": False,
        "bulk_delete": False,
    }


def dashboard_capabilities(access: dict | None) -> dict[str, bool]:
    """Dashboard home cards — match UPFR widgetCatalog.js (dashboard.view* + module flags)."""
    can_view_att = can_any(
        access,
        [
            ("attendance", "viewAttendanceLog"),
            ("adminAttendance", "viewAttendanceLog"),
        ],
    )
    caps = {
        "attendance_chart": can_access(access, "dashboard", "viewAttendanceChart")
        and can_view_att,
        "team_attendance": can_access(access, "dashboard", "viewTeamAttendance"),
        "hiring_pipeline": can_access(access, "dashboard", "viewHiringPipeline")
        and can_access(access, "jobApplications", "viewJobApplications"),
        "leave_request": can_access(access, "dashboard", "viewLeaveRequest")
        and can_any(
            access,
            [
                ("adminLeave", "viewLeaveRequests"),
                ("employeeLeave", "viewOwnLeave"),
            ],
        ),
        "slack_id": can_access(access, "dashboard", "viewSlackId")
        and can_access(access, "hub", "viewSlackIds"),
        "support_tickets": can_access(access, "dashboard", "viewSupportTickets"),
        "quick_links": can_access(access, "dashboard", "viewQuickLinks"),
        "hub": can_access(access, "dashboard", "viewHub"),
        "employees_on_leave": can_access(access, "dashboard", "viewEmployeesOnLeave"),
        "upcoming_birthdays": can_access(access, "dashboard", "viewUpcomingBirthdays"),
        "upcoming_holidays": can_access(access, "dashboard", "viewUpcomingHolidays"),
    }
    caps["any_card"] = any(caps.values())
    return caps