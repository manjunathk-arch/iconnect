from datetime import date
import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.paginator import Paginator
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from openpyxl import Workbook

from .models import (ClusterManagerProfile, CustomUser, EmployeeInactiveAuditLog,
                     EmployeeInactiveRecord, Location, Notification, StaffMovement)

REPORT_COLUMNS = ["EmployeeCode", "EmployeeName", "Designation", "Location", "ManagerReason", "Created Date", "LastWorkingDay", "InitiatedBy"]
OPEN_MOVEMENTS = ["PENDING_ACCEPTANCE", "ACCEPTED", "SCHEDULED"]


def authorized_locations(user):
    if user.role == "kitchen_manager":
        return Location.objects.filter(pk=user.location_id) if user.location_id else Location.objects.none()
    if user.role == "cluster_manager":
        try:
            return user.cluster_manager_profile.locations.all()
        except ClusterManagerProfile.DoesNotExist:
            return Location.objects.none()
    return Location.objects.none()


def is_manager(user):
    return user.is_authenticated and user.role in {"kitchen_manager", "cluster_manager"}


def process_due_inactive_records(today=None):
    today = today or timezone.localdate()
    ids = list(EmployeeInactiveRecord.objects.filter(status=EmployeeInactiveRecord.SCHEDULED, last_working_day__lte=today).values_list("id", flat=True))
    processed = 0
    for record_id in ids:
        with transaction.atomic():
            record = EmployeeInactiveRecord.objects.select_for_update().select_related("employee").filter(pk=record_id, status=EmployeeInactiveRecord.SCHEDULED, last_working_day__lte=today).first()
            if not record:
                continue
            old = {"status": record.status, "employee_is_active": record.employee.is_active}
            record.employee.is_active = False
            record.employee.save(update_fields=["is_active"])
            record.status = EmployeeInactiveRecord.INACTIVE
            record.updated_by = record.initiated_by
            record.save(update_fields=["status", "updated_by", "updated_at"])
            EmployeeInactiveAuditLog.objects.create(record=record, action="inactive_processed", old_values=old, new_values={"status": record.status, "employee_is_active": False}, changed_by=record.initiated_by)
            processed += 1
    reactivation_ids = list(EmployeeInactiveRecord.objects.filter(status=EmployeeInactiveRecord.INACTIVE, reactivation_effective_date__lte=today).values_list("id", flat=True))
    for record_id in reactivation_ids:
        with transaction.atomic():
            record = EmployeeInactiveRecord.objects.select_for_update().select_related("employee").filter(pk=record_id, status=EmployeeInactiveRecord.INACTIVE, reactivation_effective_date__lte=today).first()
            if not record:
                continue
            old = {"status": record.status, "employee_is_active": record.employee.is_active}
            record.employee.is_active = True
            record.employee.save(update_fields=["is_active"])
            record.status = EmployeeInactiveRecord.REACTIVATED
            record.updated_by = record.updated_by or record.initiated_by
            record.save(update_fields=["status", "updated_by", "updated_at"])
            EmployeeInactiveAuditLog.objects.create(record=record, action="reactivation_processed", old_values=old, new_values={"status": record.status, "employee_is_active": True, "reactivation_effective_date": record.reactivation_effective_date.isoformat()}, changed_by=record.updated_by)
            processed += 1
    return processed


@login_required
@user_passes_test(is_manager)
def employee_inactive(request):
    locations = authorized_locations(request.user)
    staff = CustomUser.objects.filter(is_active=True, role__in=["kitchen_staff", "kitchen_manager"], location__in=locations).exclude(pk=request.user.pk).select_related("location").order_by("employee_id")
    query = request.GET.get("q", "").strip()
    if query:
        staff = staff.filter(Q(employee_id__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query) | Q(username__icontains=query))
    if request.method == "POST":
        employee = staff.filter(pk=request.POST.get("employee")).first()
        reason = request.POST.get("manager_reason", "")
        try:
            last_day = date.fromisoformat(request.POST.get("last_working_day", ""))
        except ValueError:
            last_day = None
        if not employee:
            messages.error(request, "Select an active employee in your authorized locations.")
        elif reason not in dict(EmployeeInactiveRecord.REASONS):
            messages.error(request, "Select a valid inactivity reason.")
        elif not last_day:
            messages.error(request, "Enter a valid Last Working Day.")
        else:
            try:
                with transaction.atomic():
                    existing = EmployeeInactiveRecord.objects.filter(employee=employee, status__in=[EmployeeInactiveRecord.SCHEDULED, EmployeeInactiveRecord.INACTIVE]).exists()
                    if existing:
                        raise IntegrityError("An active inactive request already exists for this employee.")
                    record = EmployeeInactiveRecord.objects.create(
                        employee=employee, employee_code_snapshot=employee.employee_id,
                        employee_name_snapshot=employee.get_full_name() or employee.username,
                        designation_snapshot=employee.get_role_display(),
                        location_snapshot=employee.location.name if employee.location else "",
                        manager_reason=reason, last_working_day=last_day,
                        initiated_by=request.user, remarks=request.POST.get("remarks", "").strip(),
                        status=EmployeeInactiveRecord.SCHEDULED,
                    )
                    conflict = StaffMovement.objects.filter(employee=employee, status__in=OPEN_MOVEMENTS).exists()
                    EmployeeInactiveAuditLog.objects.create(record=record, action="request_created", new_values={"employee_code": record.employee_code_snapshot, "employee_name": record.employee_name_snapshot, "designation": record.designation_snapshot, "location": record.location_snapshot, "reason": reason, "created_at": record.created_at.isoformat(), "last_working_day": last_day.isoformat(), "status": record.status}, changed_by=request.user)
                    relevant = CustomUser.objects.filter(is_active=True, role="admin") | CustomUser.objects.filter(is_active=True, role="kitchen_manager", location=employee.location) | CustomUser.objects.filter(is_active=True, role="cluster_manager", cluster_manager_profile__locations=employee.location)
                    recipients = list(relevant.distinct())
                    Notification.objects.bulk_create([Notification(user=u, sent_by=request.user, notification_type="employee_inactive", message=f"Inactive request for {employee.employee_id} ({last_day})." + (" A movement request also needs review." if conflict else ""), link="/admin-employee-inactive/") for u in recipients])
                    cache.delete_many([f"unread_notifications:{recipient.pk}" for recipient in recipients])
                    if last_day <= timezone.localdate():
                        process_due_inactive_records(today=timezone.localdate())
                messages.success(request, "Inactive request submitted." + (" An open movement exists and needs review." if conflict else ""))
            except IntegrityError:
                messages.error(request, "An open inactive request already exists for this employee.")
        return redirect("employee_inactive")
    requests = EmployeeInactiveRecord.objects.filter(initiated_by=request.user).select_related("employee").order_by("-created_at")
    if request.user.role == "cluster_manager":
        requests = EmployeeInactiveRecord.objects.filter(employee__location__in=locations).select_related("employee", "initiated_by").order_by("-created_at")
    return render(request, "employee_inactive.html", {"employees": staff, "requests": requests, "reasons": EmployeeInactiveRecord.REASONS, "search": query})


def _admin_records(request):
    qs = EmployeeInactiveRecord.objects.select_related("initiated_by", "employee").prefetch_related("employee__staff_movements").all()
    fields = {"created_from": "created_at__date__gte", "created_to": "created_at__date__lte", "last_working_day": "last_working_day", "location": "location_snapshot", "designation": "designation_snapshot", "manager_reason": "manager_reason", "status": "status", "employee_code": "employee_code_snapshot__icontains", "employee_name": "employee_name_snapshot__icontains", "initiated_by": "initiated_by__username__icontains"}
    for key, field in fields.items():
        value = request.GET.get(key, "").strip()
        if value:
            if key in {"created_from", "created_to", "last_working_day"}:
                try:
                    value = date.fromisoformat(value).isoformat()
                except ValueError:
                    continue
            qs = qs.filter(**{field: value})
    return qs.order_by("-created_at", "-id")


def _record_row(r):
    return [r.employee_code_snapshot, r.employee_name_snapshot, r.designation_snapshot, r.location_snapshot, r.manager_reason, timezone.localtime(r.created_at), r.last_working_day, r.initiated_by.get_full_name() or r.initiated_by.username]


@login_required
@user_passes_test(lambda u: u.role == "admin")
def admin_employee_inactive(request):
    qs = _admin_records(request)
    if request.GET.get("export") in {"csv", "xlsx"}:
        fmt = request.GET["export"]
        filename = f"Employee_Inactive_Report_{timezone.localdate().isoformat()}"
        if fmt == "csv":
            response = HttpResponse(content_type="text/csv; charset=utf-8-sig")
            response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
            writer = csv.writer(response); writer.writerow(REPORT_COLUMNS)
            for row in qs.iterator(chunk_size=1000):
                values = _record_row(row); values[5] = values[5].strftime("%Y-%m-%d %H:%M:%S %Z"); values[6] = values[6].isoformat(); writer.writerow(values)
            return response
        wb = Workbook(); ws = wb.active; ws.title = "Employee Inactive"
        ws.append(REPORT_COLUMNS)
        for row in qs.iterator(chunk_size=1000):
            values = _record_row(row); values[0] = str(values[0]); values[5] = values[5].replace(tzinfo=None); ws.append(values)
            ws.cell(ws.max_row, 6).number_format = "yyyy-mm-dd hh:mm:ss"
            ws.cell(ws.max_row, 7).number_format = "yyyy-mm-dd"
            ws.cell(ws.max_row, 1).number_format = "@"
        response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
        wb.save(response); return response
    if request.method == "POST":
        record = get_object_or_404(EmployeeInactiveRecord, pk=request.POST.get("record"))
        action = request.POST.get("action")
        reason_note = request.POST.get("correction_reason", "").strip()
        if not reason_note:
            messages.error(request, "A correction reason is required."); return redirect("admin_employee_inactive")
        old = {"manager_reason": record.manager_reason, "last_working_day": record.last_working_day.isoformat(), "reactivation_effective_date": record.reactivation_effective_date.isoformat() if record.reactivation_effective_date else None, "status": record.status, "employee_is_active": record.employee.is_active}
        if action == "correct":
            reason = request.POST.get("manager_reason", "")
            try: day = date.fromisoformat(request.POST.get("last_working_day", ""))
            except ValueError: day = None
            if reason not in dict(EmployeeInactiveRecord.REASONS) or not day:
                messages.error(request, "Enter a valid reason and date."); return redirect("admin_employee_inactive")
            record.manager_reason = reason; record.last_working_day = day
            if record.status in [EmployeeInactiveRecord.SCHEDULED, EmployeeInactiveRecord.INACTIVE]:
                record.status = EmployeeInactiveRecord.SCHEDULED if day > timezone.localdate() else EmployeeInactiveRecord.INACTIVE
                record.employee.is_active = day > timezone.localdate()
                record.employee.save(update_fields=["is_active"])
            record.updated_by = request.user; record.save()
        elif action == "cancel" and record.status == EmployeeInactiveRecord.SCHEDULED:
            record.status = EmployeeInactiveRecord.CANCELLED; record.employee.is_active = True; record.employee.save(update_fields=["is_active"]); record.updated_by = request.user; record.save()
        elif action == "reactivate" and record.status == EmployeeInactiveRecord.INACTIVE:
            try: effective = date.fromisoformat(request.POST.get("reactivation_effective_date", ""))
            except ValueError: effective = None
            if not effective:
                messages.error(request, "Enter a valid reactivation effective date."); return redirect("admin_employee_inactive")
            record.reactivation_effective_date = effective
            record.updated_by = request.user
            if effective <= timezone.localdate():
                record.status = EmployeeInactiveRecord.REACTIVATED
                record.employee.is_active = True
                record.employee.save(update_fields=["is_active"])
            record.save()
        else:
            messages.error(request, "That action is not valid for this record."); return redirect("admin_employee_inactive")
        new = {"manager_reason": record.manager_reason, "last_working_day": record.last_working_day.isoformat(), "reactivation_effective_date": record.reactivation_effective_date.isoformat() if record.reactivation_effective_date else None, "status": record.status, "employee_is_active": record.employee.is_active}
        EmployeeInactiveAuditLog.objects.create(record=record, action=action, old_values=old, new_values=new, changed_by=request.user, correction_reason=reason_note)
        messages.success(request, "Employee inactive record updated.")
        return redirect("admin_employee_inactive")
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    summary_qs = qs
    summary = {"total": summary_qs.filter(status="Inactive").count(), "scheduled": summary_qs.filter(status="Scheduled").count(), "completed": summary_qs.filter(status="Inactive").count()}
    reason_counts = [(reason, label, summary_qs.filter(manager_reason=reason).count()) for reason, label in EmployeeInactiveRecord.REASONS]
    return render(request, "admin_employee_inactive.html", {"records": page, "summary": summary, "reason_counts": reason_counts, "locations": EmployeeInactiveRecord.objects.values_list("location_snapshot", flat=True).distinct(), "statuses": EmployeeInactiveRecord.STATUSES, "reasons": EmployeeInactiveRecord.REASONS})


@login_required
@user_passes_test(lambda u: u.role == "admin")
def admin_employee_inactive_history(request, record_id):
    record = get_object_or_404(EmployeeInactiveRecord.objects.prefetch_related("audit_logs__changed_by").select_related("employee", "initiated_by"), pk=record_id)
    return render(request, "employee_inactive_history.html", {"record": record})
